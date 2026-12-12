"""McCain Canada (mccain.ca, the retail site): product pages, the range, its categories and search.

Measured 2026-12-07 with plain wafer, no challenge. ``www.mccain.ca`` 301s to ``mccain.ca``. An Umbraco site; a
brand site that sells nothing, so there is no price and no store. Every page is server-rendered, one GET each:

- **Product** ``/products/<line>/<slug>/``: schema.org Product JSON-LD (``gtin12``, ``sku``, ``weight``) and a
  Nutrition Facts table whose labels are printed in English and French ("Fat / Lipides"), then Ingredients. A
  pack size is its own page (``crinkle-cut-fries`` 650g, ``crinkle-cut-fries-15kg`` 1.5kg), linked from the page.
- **Range** ``/products/`` and **line** ``/products/<line>/``: product cards, the whole set on one page (51 cards
  in 10 lines on 2026-12-07; no paging). The cards show the main pack of each product only; other sizes are
  reached from a product page.
- **Search** ``/search/?s=<q>`` (three characters or more): products and recipes, grouped, no paging, no count.

Traps, each of which fails by rendering something plausible:

- **The search parameter is ``s``**: the page's own footer form echoes ``?q=``, which the site answers with an
  empty search. ``q`` is read as ``s`` and said so.
- **The Nutrition Facts "Saturated + Trans" row is one row** with two amounts and one % Daily Value, which covers
  both; it is split into two nutrients and the percentage is kept on saturated fat, with a note.
- **French pages** (``/fr/``) are not read; the English page carries the same label in both languages.
"""

from __future__ import annotations

import html as html_lib
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urljoin, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport
from ._maker import NO_PRICE, NO_STORE, allergens_from, calories_of, canonical, percent_of

HOSTS = ("mccain.ca", "www.mccain.ca")
ORIGIN = "https://mccain.ca"
SOURCE = "McCain Canada"
BRAND = "McCain"  # every product of the site, on its page and in every list
MIN_SEARCH = 3  # the site's own search script does nothing below three characters

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("McCain Canada", limiter)

_PRODUCT = re.compile(r"^/products/(?P<line>[^/]+)/(?P<slug>[^/]+)$")
_LINE = re.compile(r"^/products/(?P<line>[^/]+)$")


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "line" | "range" | "search" | "french"
    path: str
    term: str = ""
    notes: tuple[str, ...] = ()


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path.rstrip("/") or "/"
    if path == "/fr" or path.startswith("/fr/"):
        return Target("french", path)
    if path == "/search":
        term = " ".join((qs.get("s") or qs.get("q") or [""])[0].split())
        notes = ()
        if not qs.get("s") and qs.get("q"):
            notes = ("The URL's q= was read as s=: the site's search takes s (it answers q with no results).",)
        return Target("search", "/search/", term, notes)
    if path == "/products":
        return Target("range", "/products/")
    if _PRODUCT.match(path):
        return Target("product", path + "/")
    if _LINE.match(path):
        return Target("line", path + "/")
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


_text = _maker.text
_english = _maker.english


# ---------------------------------------------------------------- product


def _json_ld(soup) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for data in _maker.json_ld_nodes(soup):
        if data.get("@type"):
            found.setdefault(str(data["@type"]), data)
            if data["@type"] == "HowTo":
                found.setdefault("HowTo:" + str(data.get("name")), data)
    return found


def _cell_lines(cell) -> list[str]:
    for br in cell.find_all("br"):
        br.replace_with("\n")
    return [" ".join(line.split()) for line in cell.get_text().split("\n") if line.strip()]


def parse_nutrition(soup) -> tuple[str | None, float | None, list[Nutrient], list[str]] | None:
    box = soup.select_one(".nutrition-table")
    if box is None or box.find("tbody") is None:
        return None
    serving = _english(_text(box.select_one(".title span"))) or None
    calories = None
    nutrients: list[Nutrient] = []
    notes: list[str] = []
    for row in box.find("tbody").find_all("tr"):
        cells = row.find_all("td")
        if len(cells) < 2:
            continue
        labels = [_english(line) for line in _cell_lines(cells[0])]
        values = _cell_lines(cells[1])
        pct_text = _text(cells[2]) if len(cells) > 2 else ""
        if not labels:
            continue
        if labels[0].lower() == "calories":
            calories = calories_of(values[0] if values else None)
            if calories is None:
                notes.append(f"Calories are given as {' '.join(values)!r}.")
            continue
        if len(labels) != len(values):
            notes.append(f"{' + '.join(labels)} is given as {' + '.join(values)!r}, which could not be split.")
            continue
        # "Saturated + Trans" is one row with two amounts and one % Daily Value: the % stays on the first, which
        # is how every maker site's label gives it (and label_record says so once)
        for index, (label, value) in enumerate(zip(labels, values, strict=True)):
            nutrients.append(_maker.nutrient(canonical(label), value, pct_text if index == 0 else "", sign=True))
        pct = percent_of(pct_text, sign=True)
        if len(labels) > 1 and pct is not None and not any("trans" in label.lower() for label in labels):
            names = [canonical(label).lower() for label in labels]
            notes.append(f"The % Daily Value ({pct:g}%) is the site's one figure for {' and '.join(names)} together.")
    return serving, calories, nutrients, notes


def _ingredients(soup) -> tuple[str | None, str | None]:
    """(ingredients, the page's Contains statement) from the Ingredients accordion item."""
    title = soup.find("h2", attrs={"aria-labelledby": "Ingredients"})
    body = title.find_next_sibling(class_="info") if title is not None else None
    if body is None:
        return None, None
    items = [_text(li) for li in body.select("ul > li")]
    statement = [_text(p) for p in body.find_all("p", recursive=False) if _text(p)]
    ingredients = ", ".join(i for i in items if i) or None
    return ingredients, " ".join(statement) or None


def render_product_page(page_html: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    ld = _json_ld(soup)
    product = ld.get("Product") or {}
    title = _text(soup.find("title"))
    if not product or not title:
        raise SourceError(
            "McCain page has no schema.org Product block or title; the layout may have changed, so nothing is "
            "rendered rather than a blank product"
        )
    name = re.sub(r"\s*-\s*McCain Canada Retail\s*$", "", html_lib.unescape(title)).strip()
    line = html_lib.unescape(str((ld.get("Brand") or {}).get("name") or "")) or None
    weight = product.get("weight") if isinstance(product.get("weight"), dict) else {}
    size = str(weight.get("value") or "") or None
    ingredients, statement = _ingredients(soup)
    allergens = allergens_from(ingredients, statement)
    nutrition = parse_nutrition(soup)
    serving = calories = None
    nutrients: list[Nutrient] = []
    notes: list[str] = []
    if nutrition is not None:
        serving, calories, nutrients, notes = nutrition
    gtin = str(product.get("gtin12") or product.get("gtin13") or "") or None
    details: dict[str, str] = {"Sold here": NO_PRICE}
    if line:
        details["Product line"] = line
    variants = [
        f"{_text(a)} ({urljoin(ORIGIN + '/', str(a['href']))})"
        for a in soup.select(".product-variants a.item:not(.selected)") if a.get("href")
    ]
    if variants:
        details["Other sizes (their own pages)"] = "; ".join(variants)
    code = _maker.barcode(gtin) if gtin else None
    sku = str(product.get("sku") or "")
    record = _maker.label_record(
        name=name, brand=BRAND, size=size, code=code, serving=serving, calories=calories,
        nutrients=nutrients, ingredients=ingredients, allergens=allergens, source=SOURCE,
        via="mccain.ca product page (JSON-LD Product and its Nutrition Facts table)", notes=notes,
        ids={"code": sku} if sku else None,
    ) if nutrition is not None else None
    _maker.code_details(details, code, absent="the page gives none for this item")
    description = " ".join(html_lib.unescape(str(product.get("description") or "")).replace("​", "").split())
    sections: dict[str, str] = {}
    steps = []
    for key, how in ld.items():
        if key.startswith("HowTo:"):
            lines = [str(s.get("text") or "") for s in how.get("step") or [] if isinstance(s, dict)]
            if lines:
                steps.append(f"**{how.get('name') or 'Cooking'}**\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(lines, 1)))
    if steps:
        sections["Cooking instructions"] = "\n\n".join(steps)
    unreadable = None
    if record is None and soup.find("h2", attrs={"aria-labelledby": "Nutritional Facts"}) is not None:
        unreadable = ("its Nutritional Facts section is in a layout this reader does not know, so it is not shown "
                      "rather than said to be absent")
    elif ingredients is None and soup.find("h2", attrs={"aria-labelledby": "Ingredients"}) is not None:
        details["Ingredients"] = ("the page has an Ingredients section in a layout this reader does not know, so "
                                  "none are shown")
    return render_product(
        record, url=url, name=name, brand=BRAND, size=size, upc=code.upc if code else None,
        ingredients=ingredients, allergens=allergens, description=description or None,
        details=details, extra_sections=sections, source=SOURCE, label_unreadable=unreadable,
        priced=False,
    )


# ---------------------------------------------------------------- listings


def render_cards(page_html: str, target: Target) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    main = soup.select_one("#main-content") or soup
    heading = _text(main.select_one(".page-top--title h1"))
    rows: list[ListingRow] = []
    seen: set[str] = set()
    for card in main.select("a.product-item[href]"):
        path = urlsplit(str(card["href"])).path
        found = _PRODUCT.match(path.rstrip("/"))
        if not found or path in seen:
            continue
        seen.add(path)
        name = _text(card.select_one(".name"))
        if not name and card.find("img") is not None:
            name = html_lib.unescape(str(card.find("img").get("alt") or "")).strip()
        notes = [f"line: {found['line']}"] if target.kind == "range" else []
        rows.append(ListingRow(name=name or "-", url=urljoin(ORIGIN + "/", path), brand=BRAND, notes=notes))
    if not rows:
        return {"error": f"McCain {'line' if target.kind == 'line' else 'range'} page {target.path} has no product "
                         "cards; the layout may have changed or the line is empty, so nothing is rendered rather "
                         "than an empty list"}
    title = "McCain Canada products" if target.kind == "range" else f"McCain Canada: {heading or target.path}"
    listing = Listing(
        title=title, kind="category", source="McCain Canada (mccain.ca " + target.path + ")",
        store=NO_STORE, rows=rows, total=len(rows), page=1,
        page_size=len(rows), next_url=None, priced=False,
        notes=[
            "The site lists every product of this page at once (no paging) and gives no count; the total is the "
            "rows shown. Cards show each product's main pack only: other pack sizes are separate pages, linked "
            "from the product page.",
            "The page lists name and link only; open a row for size, UPC, ingredients and Nutrition Facts.",
        ],
    )
    return {"content": render_listing(listing)}


def render_search(page_html: str, target: Target) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    root = soup.select_one("#retail-page-search")
    if root is None:
        return {"error": "McCain search page has no search block (#retail-page-search); the layout may have "
                         "changed, so nothing is rendered rather than an empty result"}
    rows: list[ListingRow] = []
    others: list[str] = []
    holder = root.select_one("[data-search-results] .results-holder")
    if holder is not None:
        for group in holder.select(".result--col"):
            kind = _text(group.select_one(".type-name"))
            items = group.select("a.item[href]")
            if kind.lower() != "products":
                others.append(f"{len(items)} {kind.lower() or 'other'}")
                continue
            for item in items:
                path = urlsplit(str(item["href"])).path
                name = _text(item.select_one(".name"))
                rows.append(ListingRow(name=name or "-", url=urljoin(ORIGIN + "/", path), brand=BRAND))
    else:
        field = root.select_one("input[name=s]")
        if field is None or (field.get("value") or "").strip() != target.term:
            return {"error": "McCain search page neither lists results nor echoes the term searched; the layout may "
                             "have changed, so nothing is rendered rather than an empty result"}
    notes = [
        "The site gives no result count and no paging; this is the one page it answers. Its search matches "
        "names, lines and descriptions.",
        "The page lists name and link only; open a row for size, UPC, ingredients and Nutrition Facts.",
        *target.notes,
    ]
    if others:
        notes.append("Also matched and not listed here: " + ", ".join(others) + ".")
    if not rows:
        notes.append(f"McCain's catalogue holds no product matching {target.term!r}.")
    listing = Listing(
        title=f"McCain Canada search: {target.term}", kind="search", source="McCain Canada (mccain.ca /search/)",
        store=NO_STORE, rows=rows, total=None, page=1, page_size=len(rows),
        next_url=None, notes=notes, query=target.term, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.kind == "french":
        return {"error": "McCain's French pages (/fr/) are not read here. Open the English page at "
                         f"{ORIGIN}/products/...: its Nutrition Facts are printed in both languages."}
    if target.kind == "search":
        if not target.term:
            return {"error": "McCain search needs a term: /search/?s=<three or more characters>"}
        if len(target.term) < MIN_SEARCH:
            return {"error": f"McCain's search needs at least {MIN_SEARCH} characters; {target.term!r} is too short"}
    deadline = time.monotonic() + timeout
    request_url = ORIGIN + quote(target.path, safe="/-_.~%")
    if target.kind == "search":
        request_url += f"?s={quote(target.term)}"
    try:
        resp = await _maker.get_same_page(
            transport, request_url, hosts=HOSTS, label="McCain Canada", where="McCain Canada", deadline=deadline,
            browser_solver=browser_solver)
        if resp.status_code == 404:
            what = {"product": "product", "line": "product line"}.get(target.kind, "page")
            return {"error": f"McCain has no {what} at {request_url} (HTTP 404)"}
        if resp.status_code >= 400:
            return {"error": f"McCain answered HTTP {resp.status_code} for {request_url}"}
        if target.kind == "product":
            return {"content": render_product_page(resp.text or "", request_url)}
        if target.kind == "search":
            return render_search(resp.text or "", target)
        return render_cards(resp.text or "", target)
    except SourceError as exc:
        log(f"mccain {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("mccain", frozenset(HOSTS), matches, handle))
