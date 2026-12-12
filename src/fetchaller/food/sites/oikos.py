"""Oikos Canada (www.oikos.ca, Danone): product pages and product-range lists, English (/en) and French (/fr).

Measured 2026-12-07 with plain wafer, no challenge. A WordPress/Elementor site (WPML for the two languages), every
page server-rendered, one GET each:

- **Product** ``/en/<range>/<slug>`` (also a few at ``/en/<slug>``): ``h1``, the description paragraphs, the pack
  sizes on offer (``li.option``: "4 x 100 G, 12 x 100 G, 750 G", all one product and one label), the ingredients
  list (``.oik-ingredients-container``) and the Nutrition Facts table (``.nutritional-table``). **No UPC anywhere**:
  Oikos publishes none, so the UPC is not given. A variety pack's table has one column pair (amount, % DV) per
  flavour, headed "PER 1 CONTAINER VANILLA (100 G)"; each flavour is shown under that heading. The site's own
  ingredient lines for a variety pack are kept as it writes them.
- **Product lists** ``/en/products`` (every range) and ``/en/<range>`` (one range, grouped by pack size): the page
  holds every product card of the list (``.products-item``: name, link); the site pages nothing and gives no count.
  The cards carry no size, UPC or price; a card's pack size is the group heading when the heading is a size.

The site sells nothing: no price, no store. Recipes, about and FAQ are not matched; any other page that is neither
a product nor a list (an article) is rendered by the ordinary page reader from the response already read, never
fetched twice.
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

HOSTS = ("www.oikos.ca", "oikos.ca")
ORIGIN = "https://www.oikos.ca"
SOURCE = "Oikos Canada"

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Oikos Canada", limiter)

_INDEX = {"en": "products", "fr": "produits"}
# Content pages of the site that are never product pages (checked for the first path segment under /en or /fr).
_CONTENT = {
    "recipe", "recette", "lifestyle", "mode-de-vie", "about-us", "a-propos", "contact-us", "nous-contacter", "faq",
    "the-oikos-connection", "la-connexion-oikos", "functions-of-protein", "role-des-proteines", "skyr-vs-greek-yogurt",
    "skyr-vs-yogourt-grec", "feed", "comments", "home", "sample-page", "wp-json", "terms", "privacy",
}
_SIZE = re.compile(r"^\d+(?:[.,]\d+)?\s*(?:x\s*\d+(?:[.,]\d+)?\s*)?(?:g|kg|ml|l)\b", re.I)


@dataclass(frozen=True)
class Target:
    kind: str  # "page" (product or list, by what the page holds)
    lang: str
    path: str


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2 or len(segs) > 3 or segs[0] not in ("en", "fr"):
        return None
    if segs[1].lower() in _CONTENT or segs[1].startswith("wp-") or segs[-1].endswith((".xml", ".json", ".php", ".txt")):
        return None
    return Target("page", segs[0], "/" + "/".join(quote(s, safe="%") for s in segs))


def matches(url: str) -> bool:
    return parse_url(url) is not None


_text = _maker.text


def _unit_case(text: str) -> str:
    text = re.sub(r"(?<=\d)\s*X\s*(?=\d)", " x ", text)
    return re.sub(r"\b(KG|ML|G|L)\b", lambda m: {"KG": "kg", "ML": "mL", "G": "g", "L": "L"}[m.group(1)], text)


# ---------------------------------------------------------------- product


def parse_tables(soup: BeautifulSoup) -> list[tuple[str | None, float | None, list[Nutrient]]]:
    """Every label of every Nutrition Facts table: one per (amount, % DV) column pair, headed as the site does."""
    labels: list[tuple[str | None, float | None, list[Nutrient]]] = []
    for table in soup.select(".nutritional-table table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        heads = [_text(th) for th in rows[0].find_all("th")]
        pairs = [i for i in range(1, len(heads)) if heads[i] and not heads[i].upper().startswith("% ")]
        groups = [(heads[i], i) for i in pairs] or [(None, 1)]
        built: list[tuple[str | None, float | None, list[Nutrient]]] = [(h, None, []) for h, _ in groups]
        for row in rows[1:]:
            cells = [_text(td) for td in row.find_all("td")]
            if not cells or not cells[0]:
                continue
            for g, (_head, col) in enumerate(groups):
                amount = cells[col] if col < len(cells) else ""
                pct = cells[col + 1] if col + 1 < len(cells) else ""
                if amount.endswith("%") and not pct:  # the PRO tables put a %DV-only row's figure in the amount column
                    amount, pct = "", amount
                if cells[0].lower() == "calories":
                    value = _maker.calories_of(amount)
                    if value is not None:
                        built[g] = (built[g][0], value, built[g][2])
                        continue
                built[g][2].append(_maker.nutrient(cells[0], amount, pct))
        labels += built
    return labels


def render_product_page(page_html: str, url: str) -> str | None:
    """Markdown of a product page, or None when the page is not one (an article, a list)."""
    soup = BeautifulSoup(page_html, "lxml")
    h1 = soup.select_one("h1")
    if h1 is None or not (soup.select_one(".nutritional-table, .oik-ingredients-container") or soup.select_one("li.option")):
        return None
    name = _text(h1)
    if not name:
        raise SourceError(f"Oikos's product page {url} has an empty title; nothing is rendered rather than a blank product")
    sizes = [_unit_case(_text(li)) for li in soup.select("li.option") if _text(li)]
    size = ", ".join(sizes) or None
    wrap = h1.find_parent(class_="elementor-widget-wrap")
    description = "\n\n".join(_text(p) for p in (wrap.find_all("p") if wrap is not None else []) if _text(p)) or None
    lines = ["; ".join(_text(li) for li in ul.find_all("li") if _text(li)) for ul in soup.select(".oik-ingredients-container")]
    ingredient_lines = [ln for ln in lines if ln]
    labels = parse_tables(soup)
    notes = []
    if sizes and len(sizes) > 1:
        notes.append(f"The page offers {len(sizes)} pack sizes ({size}) with one label, and gives no UPC for any of them.")
    if any(n.name.startswith("↳") for _, _, ns in labels for n in ns):
        notes.append("↳ marks a row the site indents under the row above it.")
    details = {"Sold here": _maker.NO_PRICE, "UPC": "not given by oikos.ca (it publishes none)"}
    extra: dict[str, str] = {}
    record = None
    ingredients = "\n".join(ingredient_lines) or None
    allergens = None
    unreadable = None
    if len(labels) <= 1:
        ingredients, allergens = _maker.split_allergens(" ".join(ingredient_lines)) if ingredient_lines else (None, None)
        head, calories, nutrients = labels[0] if labels else (None, None, [])
        record = _maker.label_record(
            name=name, brand="Oikos", size=size, code=None, serving=head, calories=calories, nutrients=nutrients,
            ingredients=ingredients, allergens=allergens, source=SOURCE, via="oikos.ca product page (HTML)",
            notes=notes)
        if record is None and soup.select_one(".nutritional-table") is not None:
            unreadable = "its Nutrition Facts table could not be read (it is not in the layout this reader knows)"
    else:
        unreadable = "gives it for each flavour (below), not one label for the pack"
        for head, calories, nutrients in labels:
            extra[f"Nutrition Facts: {head or 'label'}"] = _maker.nutrition_table(head, calories, nutrients)
        extra["Notes"] = "\n".join(f"- {n}" for n in notes) if notes else ""
        extra = {k: v for k, v in extra.items() if v}
    return render_product(
        record, url=url, name=name, brand="Oikos", size=size, ingredients=ingredients, allergens=allergens,
        description=description, details=details, source="Oikos", label_unreadable=unreadable,
        extra_sections=extra or None, priced=False,
    )


# ---------------------------------------------------------------- lists


def render_list_page(page_html: str, target: Target) -> str | None:
    soup = BeautifulSoup(page_html, "lxml")
    groups = soup.select(".oik-arcproducts-item")
    rows: list[ListingRow] = []
    by_link: dict[str, ListingRow] = {}
    for group in groups:
        heading = _text(group.find("h2"))
        is_size = bool(_SIZE.match(heading))
        size = _unit_case(heading) if is_size else None
        note = f"Range: {heading}" if heading and not is_size else None
        for card in group.select(".products-item"):
            link = card.select_one("a.link-overlay[href], a[href]")
            href = str(link.get("href") or "") if link is not None else ""
            if not href:
                continue
            row = by_link.get(href)
            if row is None:
                row = by_link[href] = ListingRow(
                    name=_text(card.find("h3")) or "-", url=href if href.startswith("http") else ORIGIN + href,
                    brand="Oikos", size=size, notes=[note] if note else [])
                rows.append(row)
                continue
            # The page lists a product under each pack-size heading it comes in: one row, every one of its sizes.
            if size and size not in (row.size or "").split(", "):
                row.size = f"{row.size}, {size}" if row.size else size
            if note and note not in row.notes:
                row.notes.append(note)
    if not rows:
        return None
    heading = _text(soup.select_one("h1")) or target.path
    listing = Listing(
        title=f"Oikos Canada: {heading}", kind="category", source="Oikos Canada range page (HTML)",
        store=_maker.NO_STORE, rows=rows, total=None, page=1,
        next_url=None, priced=False,
        notes=[
            "Every card on the page is listed (the site pages nothing and gives no count). Cards carry a name and "
            "link only; oikos.ca publishes no UPC, so UPC is always -. Size is every pack-size heading the card "
            "sits under, where the page groups by size (a product under several is one row).",
            "Open a row for its pack sizes, ingredients and Nutrition Facts.",
        ],
    )
    return render_listing(listing)


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    page_url = ORIGIN + target.path
    try:
        resp = await _maker.get_same_page(
            transport, page_url, hosts=HOSTS, label="Oikos Canada", where="Oikos page", deadline=deadline,
            browser_solver=browser_solver)
        if resp.status_code == 404:
            return {"error": f"Oikos Canada has no page at {page_url} (HTTP 404)"}
        if resp.status_code >= 400:
            return {"error": f"Oikos Canada answered HTTP {resp.status_code} for {page_url}"}
        body = resp.text or ""
        content = render_product_page(body, url)
        if content is None:
            content = render_list_page(body, target)
        if content is None:  # an article or another page: rendered from this one request, never fetched again
            return await _maker.page_as_markdown(body, page_url)
        return {"content": content}
    except SourceError as exc:
        log(f"oikos page: {exc}")
        return {"error": str(exc)}



register(SiteHandler("oikos", frozenset(HOSTS), matches, handle))
