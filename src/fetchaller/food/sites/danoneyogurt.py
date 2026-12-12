"""Danone Canada yogurts (www.danoneyogurt.ca): Two Good, Danino and Danone Creamy product pages and range lists.

Measured 2026-12-07 with plain wafer, no challenge. A WordPress site, every page server-rendered, one GET each:

- **Product** ``/en/product/<range>/<flavour>/``: ``h1.pro-name``, the pack size in the page title
  ("... | 4 x 95g | Two Good"), the description, the Nutrition Facts as ``nutrition-calories`` / ``nutrition-value``
  div pairs ("Fat 1.5g" | "2%") under a "Per 1 container (95 g)" line, and the ingredients. The only code is the
  page's own ``swnDataLayer.product_eans`` ("56800820621": 11 digits, no leading zero); padded to 12 it is a
  valid UPC-A, and it is shown that way with that said. A page without the field gives no UPC. The Danino and
  Danone Creamy range pages link their products as ``/en/products/<range>/[<line>/]<flavour>/``, the same
  template: their title has no size or brand ("Danino Strawberry Drinkable Yogurt | Danone"), so the brand is the
  breadcrumb's range, and Danino's label grid opens with an empty full-width cell.
- **Range list** ``/en/products/<range>/``: every card (``.cat-pro_cont``: name, link); no paging, no count,
  no size, UPC or price on a card.

The site sells nothing: no price, no store. ``/fr/`` pages are the same catalogue in French: not read, an error
that names the English address. A misspelled slug answers 404; one that starts a real slug gets WordPress's 301
to it, a guess: reported, never read.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport

HOSTS = ("www.danoneyogurt.ca", "danoneyogurt.ca")
ORIGIN = "https://www.danoneyogurt.ca"
SOURCE = "Danone Canada"

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Danone Canada", limiter)

# a name can carry digits ("Vitamin B12 0.175µg", Danino); the name is lazy, so the amount is the last figure
_ROW = re.compile(r"^(?P<name>[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9 +,'’-]*?)\s*(?P<amount>[<≤]?\s*\d+(?:[.,]\d+)?\s*(?:g|mg|mcg|µg|kg|ml|mL|L)?)$")


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "range" | "unserved"
    path: str = ""
    problem: str | None = None


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2 or segs[0] not in ("en", "fr"):
        return None
    if segs[0] == "fr":
        if segs[1] in ("produit", "produits"):
            return Target("unserved", problem=(
                "the French pages are not read; the same catalogue is at "
                f"{ORIGIN}/en/products/<range>/ and {ORIGIN}/en/product/<range>/<flavour>/"))
        return None
    path = "/en/" + "/".join(quote(s, safe="%") for s in segs[1:]) + "/"
    if segs[1] == "product" and len(segs) == 4:
        return Target("product", path=path)
    # the Danino and Danone Creamy range pages link their products under the range's own address
    if segs[1] == "products" and len(segs) in (4, 5) and segs[-1] != "feed":
        return Target("product", path=path)
    if segs[1] == "products" and len(segs) == 3 and segs[2] != "feed":
        return Target("range", path=path)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


_text = _maker.text


def _parse_label(soup: BeautifulSoup) -> tuple[str | None, float | None, list[Nutrient], bool]:
    """(serving, calories, nutrients, unreadable). Unreadable: the page has label cells that are not in the
    (label, value) pairs this reader knows, so nothing is read from them rather than a wrong pairing."""
    cells = [c for c in soup.select(".sin_product .nutrition-calories, .sin_product .nutrition-value")
             if not ("fullwidth" in (c.get("class") or []) and not _text(c))]  # Danino's empty separator row
    serving = None
    calories = None
    nutrients: list[Nutrient] = []
    kinds = ["nutrition-calories" in (c.get("class") or []) for c in cells]
    if cells and (len(cells) % 2 or kinds != [i % 2 == 0 for i in range(len(cells))]):
        return None, None, [], True
    # the cells come as (label, value) pairs; the first pair is the serving line and the % Daily Value heading
    pairs = [(cells[i], cells[i + 1]) for i in range(0, len(cells) - 1, 2)]
    for left, right in pairs:
        text = _text(left)
        if not text:
            continue
        if serving is None and text.lower().startswith(("per ", "pour ")):
            serving = text
            continue
        found = re.match(r"^Calories\s+(.+)$", text, re.I)
        if found:
            calories = _maker.calories_of(found.group(1))
            continue
        row = _ROW.match(text)
        if row is None:
            nutrients.append(_maker.nutrient(text, "", _text(right)))  # a row the site words oddly is kept whole
            continue
        indent = row["name"].strip().lower() in ("saturated fat", "trans fat", "fibre", "fiber", "sugars")
        nutrients.append(_maker.nutrient(("↳ " if indent else "") + row["name"].strip(), row["amount"].replace(" ", ""),
                                         _text(right)))
    return serving, calories, nutrients, False


def _code(page_html: str):
    found = re.search(r"product_eans\s*=\s*['\"](\d+)['\"]", page_html)
    return _maker.barcode(found.group(1)) if found else None


def render_product_page(page_html: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    h1 = soup.select_one("h1.pro-name")
    if h1 is None or not _text(h1):
        raise SourceError(
            f"Danone Canada's page {url} has no product title (h1.pro-name); the layout may have changed, so "
            "nothing is rendered rather than a blank product")
    name = _text(h1)
    title_parts = [p.strip() for p in _text(soup.find("title")).split("|")]
    size = title_parts[1] if len(title_parts) >= 3 and re.search(r"\d", title_parts[1]) else None
    size = re.sub(r"(?<=\d)(g|kg|ml|l)\b", lambda m: " " + {"g": "g", "kg": "kg", "ml": "mL", "l": "L"}[m.group(1)], size) \
        if size else None
    brand = title_parts[-1] if len(title_parts) >= 3 and title_parts[-1] else None
    if brand is None:  # "Danino Strawberry Drinkable Yogurt | Danone": the range is the breadcrumb's step
        crumb = next((a for a in soup.select(".breadcrumb a[href]")
                      if re.search(r"/en/products/[^/]+/?$", str(a["href"]))), None)
        brand = _text(crumb).title() or None if crumb is not None else None
    description = _text(soup.select_one("p.pro-dett")) or None
    box = soup.select_one(".sin_product")
    heading = box.find("h4") if box is not None else None
    ing_p = heading.find_next_sibling("p") if heading is not None and "ingredient" in _text(heading).lower() else None
    ingredients, allergens = _maker.split_allergens(_text(ing_p)) if ing_p is not None else (None, None)
    serving, calories, nutrients, unreadable_cells = _parse_label(soup)
    code = _code(page_html)
    notes = []
    if any(n.name.startswith("↳") for n in nutrients):
        notes.append("↳ marks a row the site indents under the row above it.")
    record = _maker.label_record(
        name=name, brand=brand, size=size, code=code, serving=serving, calories=calories, nutrients=nutrients,
        ingredients=ingredients, allergens=allergens, source=SOURCE, via="danoneyogurt.ca product page (HTML)",
        notes=notes)
    details = {"Sold here": _maker.NO_PRICE}
    _maker.code_details(details, code, absent="not given by this page")
    unreadable = None
    if record is None and (unreadable_cells or soup.select_one(".sin_product .nutrition-calories") is not None):
        unreadable = "its Nutrition Facts could not be read (they are not in the layout this reader knows)"
    return render_product(
        record, url=url, name=name, brand=brand, size=size, upc=code.upc if code else None, ingredients=ingredients,
        allergens=allergens, description=description, details=details, source="Danone Canada",
        label_unreadable=unreadable, priced=False)


def render_range_page(page_html: str, target: Target) -> str | None:
    soup = BeautifulSoup(page_html, "lxml")
    h1 = soup.select_one("h1.category-name")
    cards = soup.select(".cat-pro_cont")
    if h1 is None or not cards:
        return None
    rows: list[ListingRow] = []
    seen: set[str] = set()
    for card in cards:
        link = card.select_one(".pro-text a[href]") or card.select_one("a[href]")
        href = str(link.get("href") or "") if link is not None else ""
        if not href or href in seen:
            continue
        seen.add(href)
        rows.append(ListingRow(name=_text(link) or "-", url=href if href.startswith("http") else ORIGIN + href,
                               brand=_text(h1).title()))
    listing = Listing(
        title=f"Danone Canada: {_text(h1).title()}", kind="category", source="Danone Canada range page (HTML)",
        store=_maker.NO_STORE, rows=rows, total=None, page=1,
        next_url=None, priced=False,
        notes=[
            "Every card on the page is listed (the site pages nothing and gives no count). Cards carry a name and "
            "link only: size and UPC are -. Open a row for its pack size, UPC, ingredients and Nutrition Facts.",
        ],
    )
    return render_listing(listing)


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "unserved":
            return {"error": f"Danone Canada: {target.problem}"}
        page_url = ORIGIN + target.path
        resp = await _maker.get_same_page(
            transport, page_url, hosts=HOSTS, label="Danone Canada", where="Danone Canada page", deadline=deadline,
            browser_solver=browser_solver)
        if resp.status_code == 404:
            return {"error": f"Danone Canada has no page at {page_url} (HTTP 404)"}
        if resp.status_code >= 400:
            return {"error": f"Danone Canada answered HTTP {resp.status_code} for {page_url}"}
        body = resp.text or ""
        if target.kind == "product":
            return {"content": render_product_page(body, page_url)}
        content = render_range_page(body, target)
        if content is None:
            raise SourceError(
                f"Danone Canada's page {page_url} has no product cards (.cat-pro_cont under h1.category-name); "
                "nothing is rendered rather than an empty list")
        return {"content": content}
    except SourceError as exc:
        log(f"danoneyogurt {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("danoneyogurt", frozenset(HOSTS), matches, handle))
