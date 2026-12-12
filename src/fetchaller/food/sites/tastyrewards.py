"""Tasty Rewards Canada (www.tastyrewards.com/en-ca): PepsiCo Canada's snack and cereal brands (Doritos, Lay's,
Ruffles, Tostitos, Miss Vickie's, Quaker, Cap'n Crunch, Pearl Milling Company and others).

Measured 2026-12-07 with plain wafer, no challenge. A Drupal site; a brand site that sells nothing, so there is no
price and no store. Every page is server-rendered, one GET each, and every brand uses the same templates under its
own class prefix (``doritos-``, ``lays-``, ``quaker-`` ...), so the readers match the class suffix:

- **Product** ``/en-ca/brands/<brand>/products/<slug>``: schema.org Product JSON-LD (name, brand, category and
  ``sku``, which is the product's GTIN-14), a Nutrition table of label rows and an Ingredients block. The page
  gives **no package size** (only a serving), so none is shown.
- **Product lines** ``/en-ca/brands/<brand>/products`` (cards for the brand's product categories),
  ``.../products-categories/<category>`` (the product cards) and Quaker's ``.../products-list/<group>``
  (one card leading to a category). The site pages none of them. A product card gives its brand only in its
  name: the trademark the name starts with ("DORITOS®"), cut to the words that spell the brand in the card's
  address ("TOSTITOS HEARTY DIPPERS™" is "TOSTITOS").
- **Brands** ``/en-ca/brands``: the brand cards.
- **Search** ``/en-ca/search?search_api_fulltext=<q>``: on 2026-12-07 the site answered HTTP 500 ("The website
  encountered an unexpected error") for every term tried; that answer is reported, never an empty result.

Traps, each of which fails by rendering something plausible:

- **The Nutrition table prints one label cell** ("Fat 13 g", "Trans Fat 0", "Iron") rather than separate amount
  cells; a nutrient the row gives only as a % Daily Value stays an amount-less row, and "+ Trans" is a row of its
  own under saturated fat, whose % Daily Value covers both.
- **The serving is the table's header cell** ("Amount per 50 g serving (21 chips)", or only "35 g"); Tostitos'
  header is two cells, "Serving Size" and the serving ("Per 1/4 cup (60 mL)"), and its ingredients sit in a
  ``#productIngredients`` collapse.
- French pages (``/fr-ca/``) are not read.
- A redirect is followed only to the same page on the site's own hosts: another host is never requested, and
  another page (a guess, the site's ``/system/404``) is an error naming it.
"""

from __future__ import annotations

import html as html_lib
import re
import time
from collections import Counter
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport
from ._maker import NO_PRICE, NO_STORE, calories_of, canonical, percent_of

HOSTS = ("www.tastyrewards.com", "tastyrewards.com")
ORIGIN = "https://www.tastyrewards.com"
SOURCE = "Tasty Rewards"
STORE = NO_STORE

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Tasty Rewards", limiter)

_BRANDS = re.compile(r"^/en-ca/brands$")
_BRAND_PRODUCTS = re.compile(r"^/en-ca/brands/(?P<brand>[^/]+)/products$")
_CATEGORY = re.compile(r"^/en-ca/brands/(?P<brand>[^/]+)/products-categories/(?P<slug>[^/]+)$")
_GROUP = re.compile(r"^/en-ca/brands/(?P<brand>[^/]+)/products-list/(?P<slug>[^/]+)$")
_PRODUCT = re.compile(r"^/en-ca/brands/(?P<brand>[^/]+)/products/(?P<slug>[^/]+)$")
_FRENCH = re.compile(r"^/fr-ca/marques(?:/|$)")
_TRADEMARK = re.compile(r"^(?P<brand>[^®™]+?)\s*[®™]")
_LABEL = re.compile(
    r"^(?P<label>.*?)\s+(?P<amount><?\s*\d[\d.,]*)\s*(?P<unit>g|mg|µg|μg|mcg|kcal)?(?P<dfe>\s*DFE)?$", re.I
)


class NotAProduct(Exception):  # noqa: N818
    """A /products/<slug> URL that is a product-type filter page (a grid of products), not a product."""


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "group" | "brand_products" | "brands" | "search" | "french"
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
    if _FRENCH.match(path):
        return Target("french", path)
    if path == "/en-ca/search":
        term = " ".join((qs.get("search_api_fulltext") or qs.get("keys") or [""])[0].split())
        notes = ()
        if not qs.get("search_api_fulltext") and qs.get("keys"):
            notes = ("The URL's keys= was read as search_api_fulltext=, the name of the site's search field.",)
        return Target("search", path, term, notes)
    for kind, pattern in (("product", _PRODUCT), ("category", _CATEGORY), ("group", _GROUP),
                          ("brand_products", _BRAND_PRODUCTS), ("brands", _BRANDS)):
        if pattern.match(path):
            return Target(kind, path)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


_text = _maker.text


def _flat(node) -> str:
    """Text with the page's own spacing, so "DORITOS<sup>®</sup> Nacho" reads "DORITOS® Nacho"."""
    return " ".join(node.get_text("").split()) if node is not None else ""


# ---------------------------------------------------------------- product


def parse_nutrition(soup) -> tuple[str | None, float | None, list[Nutrient], list[str]] | None:
    """The brand templates differ in their wrappers (a table div, ``nutrition-info``, a collapse) but share the
    label rows, so the rows are read wherever they sit. None when the page has no row at all."""
    rows = soup.select("[class*=productdetails-nutrition-row]")
    if not rows:
        return None
    header = [_text(c) for c in soup.select("[class*=productdetails-headercell]")]
    # Tostitos heads its label "Serving Size" | "Per 1/4 cup (60 mL)": the first cell is a caption, not the serving
    first = next((h for h in header if h and not h.lower().startswith("% daily")
                  and not re.fullmatch(r"(?i)serving size:?", h)), "")
    serving = re.sub(r"^Amount per\s+", "", first, flags=re.I).strip() or None
    calories = None
    nutrients: list[Nutrient] = []
    notes: list[str] = []
    pct_only: list[str] = []
    for row in rows:
        cells = row.select("[class*=productdetails-nutrition-cell]")
        text = _text(cells[0]).replace("\xa0", " ").strip() if cells else ""
        if not text:
            continue
        pct_text = _text(cells[1]) if len(cells) > 1 else ""
        found = _LABEL.match(text)
        label, raw, unit = (found["label"], found["amount"], found["unit"] or "") if found else (text, "", "")
        if label.lower() == "calories":
            calories = calories_of(raw)
            if calories is None:
                notes.append(f"Calories are given as {text!r}.")
            continue
        if not raw:  # the row names the nutrient and gives only its % Daily Value
            if percent_of(pct_text, sign=True) is None:
                continue
            pct_only.append(canonical(label))
            nutrients.append(_maker.nutrient(canonical(label), "", pct_text, sign=True))
            continue
        row_ = _maker.nutrient(canonical(label), f"{raw} {unit}".strip(), pct_text, sign=True)
        if row_.amount is not None and found and found["dfe"] and unit:
            row_ = Nutrient(row_.name, row_.amount, row_.unit + " DFE", row_.percent_dv)
        nutrients.append(row_)
    if pct_only:
        notes.append(f"{', '.join(pct_only)}: the site gives a % Daily Value only.")
    return serving, calories, nutrients, notes


def parse_ingredients(soup) -> tuple[str | None, str | None]:
    """(ingredients, the page's alert line: its Contains statement, sometimes with a claim such as "Gluten-Free.").
    The block is ``.product-ingredients`` on most brands, a ``#ingredientsTable`` /
    ``productdetails-ingredients-info`` collapse on others and a ``#productIngredients`` collapse on Tostitos'."""
    block = (soup.select_one(".product-ingredients") or soup.select_one("[class*=productdetails-ingredients-info]")
             or soup.select_one("#ingredientsTable") or soup.select_one("#productIngredients"))
    if block is None:
        return None, None
    plain, alerts = [], []
    for p in block.find_all("p"):
        if p.find_parent(class_=lambda c: c and "nutrition-icons" in c) is not None:
            continue  # badge captions ("Source of Fibre"), not ingredients
        text = _text(p).replace("\xa0", " ").strip()
        if text:
            (alerts if "product-alert" in (p.get("class") or []) else plain).append(text)
    return (" ".join(plain) or None), (" ".join(alerts) or None)


def _unread_heading(soup, word: str) -> bool:
    """The page names a section (a heading or button reading "Nutrition" / "Ingredients") whatever its markup."""
    pattern = re.compile(rf"^\s*{word}(?:\s+facts)?\s*$", re.I)
    return soup.find(["h2", "h3", "h4", "button"], string=pattern) is not None


def render_product_page(page_html: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    ld = _maker.json_ld_product(soup)
    h1 = _flat(soup.find("h1"))
    if not ld and soup.select_one("[class*=page-filter]") is not None and _collect(soup, _PRODUCT):
        raise NotAProduct()
    if not ld or not h1:
        raise SourceError(
            f"Tasty Rewards has no product at {url}: the page answered 200 with no schema.org Product block or "
            "title (for an unknown product slug the site answers its brand page, not a 404), so nothing is "
            "rendered rather than a blank product"
        )
    name = " ".join(html_lib.unescape(str(ld.get("name") or h1)).split())
    brand = html_lib.unescape(str((ld.get("brand") or {}).get("name") or "")) if isinstance(ld.get("brand"), dict) else ""
    ingredients, alert = parse_ingredients(soup)
    statement, claims = _maker.statement_and_claims(alert)  # a "Gluten-Free." claim is no allergen statement
    allergens = _maker.allergens_from(ingredients, statement)
    nutrition = parse_nutrition(soup)
    serving = calories = None
    nutrients: list[Nutrient] = []
    notes: list[str] = []
    if nutrition is not None:
        serving, calories, nutrients, notes = nutrition
    sku = str(ld.get("sku") or "") or None
    code = _maker.barcode(sku) if sku else None
    details: dict[str, str] = {"Sold here": NO_PRICE}
    if ld.get("category"):
        details["Category"] = html_lib.unescape(str(ld["category"]))
    if claims:
        details["Claims"] = claims
    if ingredients is None and _unread_heading(soup, "ingredients"):
        notes.append("The page has an Ingredients section this reader could not read, so none are shown.")
    record = _maker.label_record(
        name=name, brand=brand or None, size=None, code=code, serving=serving, calories=calories,
        nutrients=nutrients, ingredients=ingredients, allergens=allergens, source=SOURCE,
        via="tastyrewards.com product page (JSON-LD Product and its Nutrition table)", notes=notes,
        ids={"code": sku} if sku else None,
    )
    _maker.code_details(details, code, absent="the page gives none for this item")
    details["Package size"] = "the page gives none (only a serving size)"
    unreadable = None
    if record is None and (nutrition is None or not (calories is not None or nutrients)) \
            and _unread_heading(soup, "nutrition"):
        unreadable = ("its Nutrition section is in a layout this reader does not know, so it is not shown rather "
                      "than said to be absent")
    elif record is None and ingredients is None and _unread_heading(soup, "ingredients"):
        unreadable = ("its Ingredients section is in a layout this reader does not know, so it is not shown "
                      "rather than said to be absent")
    return render_product(
        record, url=url, name=name, brand=brand or None, size=None, upc=code.upc if code else None,
        ingredients=ingredients, allergens=allergens,
        description=" ".join(html_lib.unescape(str(ld.get("description") or "")).split()) or None,
        details=details, source=SOURCE, label_unreadable=unreadable, priced=False,
    )


# ---------------------------------------------------------------- listings


def _heading_of(anchor, pattern: re.Pattern) -> str:
    """The card heading around ``anchor``: the nearest ancestor that holds this card alone (one distinct link of
    this kind) and has an h2-h4. Stops at a container of several cards, whose heading belongs to none."""
    for ancestor in anchor.parents:
        if ancestor.name in ("body", "html", "[document]"):
            break
        paths = {urlsplit(str(a["href"])).path.rstrip("/") for a in ancestor.find_all("a", href=True)}
        if len({p for p in paths if pattern.match(p)}) != 1:
            break
        heading = ancestor.find(["h2", "h3", "h4"])
        if heading is not None and _flat(heading):
            return _flat(heading)
    return ""


def _group_of(anchor) -> str:
    """The product group a category card sits in (Quaker's group title above its carousel)."""
    for ancestor in anchor.parents:
        if ancestor.name in ("body", "html", "[document]"):
            break
        link = ancestor.select_one('h3 a[href*="/products-list/"]')
        if link is not None:
            return _flat(link)
    return ""


def _in_filter(anchor) -> bool:
    """A product-type filter button ("CHIPS", "DIPS"): its href is a page of its own, not a product."""
    return any(a.name == "button" or any("page-filter" in c for c in (a.get("class") or [])) for a in anchor.parents)


def _filters(soup) -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    for anchor in soup.find_all("a", href=True):
        path = urlsplit(str(anchor["href"])).path.rstrip("/")
        if _PRODUCT.match(path) and _in_filter(anchor):
            seen.setdefault(path, _flat(anchor))
    return [(text, ORIGIN + path) for path, text in seen.items()]


def _collect(soup, pattern: re.Pattern) -> list[tuple[str, str, str]]:
    """(path, name, group) per distinct link, filter buttons left out. A name is the card's heading, else a link
    text, else its title, else an image alt that is not shared with another card (the CMS repeats one placeholder
    alt); otherwise empty."""
    by_path: dict[str, list] = {}
    for anchor in soup.find_all("a", href=True):
        path = urlsplit(str(anchor["href"])).path.rstrip("/")
        if pattern.match(path) and not _in_filter(anchor):
            by_path.setdefault(path, []).append(anchor)
    alts: dict[str, int] = {}
    for anchors in by_path.values():
        for alt in {_alt(a) for a in anchors} - {""}:
            alts[alt] = alts.get(alt, 0) + 1
    found = []
    for path, anchors in by_path.items():
        name = ""
        for anchor in anchors:
            name = _heading_of(anchor, pattern)
            if name:
                break
        if not name:
            texts = [_flat(a) for a in anchors]
            name = next((t for t in texts if t and t.lower() not in ("view product", "view products", "view")), "")
        if not name:
            name = next((" ".join(str(a["title"]).split()) for a in anchors if a.get("title")), "")
        if not name:
            name = next((a for a in (_alt(x) for x in anchors) if a and alts.get(a) == 1), "")
        group = next((g for g in (_group_of(a) for a in anchors) if g), "")
        found.append((path, name, group))
    return found


def _alt(anchor) -> str:
    img = anchor.find("img")
    return " ".join(html_lib.unescape(str(img.get("alt") or "")).split()) if img is not None else ""


def _letters(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower())  # "MISS VICKIE’S" -> "missvickies"


def _brand_of(name: str, path: str) -> str | None:
    """A product card's brand, which it gives only in its name: the words before the first ® or ™ ("DORITOS®",
    "Quaker®"), taken only when they spell the brand the card's address is under (/en-ca/brands/<brand>/...).
    A product-line mark under the brand ("TOSTITOS HEARTY DIPPERS™", "LAY'S STAX®") gives its leading words
    that spell the brand ("TOSTITOS", "LAY'S"), as the product page's own brand does."""
    found, key = _TRADEMARK.match(name or ""), re.match(r"^/en-ca/brands/([^/]+)/", path)
    if not found or not key:
        return None
    mark, slug = found["brand"].strip(), _letters(key.group(1))
    letters = _letters(mark)
    if not letters or not slug:
        return None
    if slug.startswith(letters):
        return mark
    words = mark.split()
    return next((" ".join(words[:i]) for i in range(1, len(words) + 1) if _letters(" ".join(words[:i])) == slug), None)


def _product_rows(found: list[tuple[str, str, str]]) -> list[ListingRow]:
    """One row per product card. The cards spell one brand two ways ("Quaker®", "QUAKER®"): the list names it
    the way most of its cards do."""
    brands = [_brand_of(name, path) for path, name, _ in found]
    spellings: dict[str, Counter] = {}
    for brand in filter(None, brands):
        spellings.setdefault(brand.casefold(), Counter())[brand] += 1
    return [
        ListingRow(name=name or "-", url=ORIGIN + path,
                   brand=spellings[brand.casefold()].most_common(1)[0][0] if brand else None)
        for (path, name, _), brand in zip(found, brands, strict=True)
    ]


def _page_title(soup) -> str:
    return re.sub(r"\s*\|\s*Tasty Rewards\s*$", "", _flat(soup.find("title"))).strip() or "products"


def render_listing_page(page_html: str, target: Target) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    asked = target.kind
    if target.kind == "brands":
        found = _collect(soup, re.compile(r"^/en-ca/brands/[^/]+$"))
        rows = [
            ListingRow(name=re.sub(r"\s+logo$", "", name, flags=re.I) or "-", url=ORIGIN + path + "/products",
                       notes=[f"brand page: {ORIGIN + path}; this link is its product categories"])
            for path, name, _ in found
        ]
        title, what = "Tasty Rewards brands (Canada)", "brand"
    elif target.kind == "category":
        rows = _product_rows(_collect(soup, _PRODUCT))
        heading = _flat(soup.find("h1")) or target.path.rsplit("/", 1)[-1]
        title, what = f"Tasty Rewards product category: {heading}", "product"
    elif target.kind == "grid":
        rows = _product_rows(_collect(soup, _PRODUCT))
        title, what = "Tasty Rewards " + _page_title(soup), "product"
    else:  # brand_products and group: cards for categories, or (some brands) the products themselves
        group_title = _flat(soup.find("h1")) if target.kind == "group" else ""
        rows = [
            ListingRow(
                name=name or group_title or "-", url=ORIGIN + path,
                notes=["a product category: open it for its products"] + ([f"group: {group}"] if group else []),
            )
            for path, name, group in _collect(soup, _CATEGORY)
        ]
        brand = (_BRAND_PRODUCTS.match(target.path) or _GROUP.match(target.path))["brand"]
        title, what = f"Tasty Rewards {brand} products: categories", "product category"
        if not rows:  # this brand's products page is a grid of products, not of categories
            rows = _product_rows(_collect(soup, _PRODUCT))
            title, what = f"Tasty Rewards {brand} products", "product"
            target = Target("grid", target.path)
    if not rows and asked in ("brand_products", "group") and "Nutrition Facts" in _text(soup):
        # Cap'n Crunch and Pearl Milling Company: /products is one page that shows its products and their Nutrition
        # Facts inline (no product pages), so the ordinary page read is the right one
        return {"fallthrough": True}
    if not rows:
        return {"error": f"Tasty Rewards page {target.path} has no {what} cards; the layout may have changed or it "
                         "is empty, so nothing is rendered rather than an empty list"}
    notes = [
        f"The site pages none of these listings and gives no count; the total is the {len(rows)} rows shown.",
        "The page lists name and link only (a product's brand is read from the trademark its name starts with); open a "
        "product for its UPC (the page's sku), ingredients and Nutrition Facts. The site gives no package size.",
    ]
    if target.kind in ("brand_products", "group"):
        notes.append("These rows are product categories, not products: each opens to its product cards.")
    filters = _filters(soup)
    if filters and target.kind == "grid":
        notes.append(
            "The brand splits its products by type, each type its own page; this page lists the one grid it shows. "
            "Type pages: " + "; ".join(f"{text} {url}" for text, url in filters) + ". A row of another type is "
            "not here."
        )
    listing = Listing(
        title=title, kind="category", source=f"Tasty Rewards (tastyrewards.com {target.path})", store=STORE,
        rows=rows, total=len(rows), page=1, page_size=len(rows), next_url=None, notes=notes, priced=False,
    )
    return {"content": render_listing(listing)}


def render_search(page_html: str, target: Target) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    view = soup.select_one(".view-search-content")
    if view is None:
        return {"error": "Tasty Rewards search page has no results view (.view-search-content); the layout may "
                         "have changed, so nothing is rendered rather than an empty result"}
    rows = _product_rows(_collect(view, _PRODUCT))
    if not rows:
        return {"error": "Tasty Rewards search answered a page with no product links and no message; its markup "
                         "was not readable when this reader was built (the site's search errored), so nothing is "
                         "rendered rather than an empty result"}
    listing = Listing(
        title=f"Tasty Rewards search: {target.term}", kind="search", source="Tasty Rewards (tastyrewards.com /en-ca/search)",
        store=STORE, rows=rows, total=None, page=1, page_size=len(rows), next_url=None,
        notes=list(target.notes), query=target.term, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.kind == "french":
        return {"error": "Tasty Rewards' French pages (/fr-ca/) are not read here. Open the English page under "
                         f"{ORIGIN}/en-ca/brands/..."}
    if target.kind == "search" and not target.term:
        return {"error": "Tasty Rewards search needs a term: /en-ca/search?search_api_fulltext=<words>"}
    deadline = time.monotonic() + timeout
    request_url = ORIGIN + quote(target.path, safe="/-_.~%")
    if target.kind == "search":
        request_url += f"?search_api_fulltext={quote(target.term)}"
    try:
        # Only a redirect to the same page on the site's own hosts is followed: one to another host is never read,
        # and one to another page (a guess, or the site's 404 page) is an error naming it.
        resp = await _maker.get_same_page(
            transport, request_url, hosts=HOSTS, label="Tasty Rewards", where="Tasty Rewards", deadline=deadline,
            browser_solver=browser_solver, not_found=lambda target: "/system/404" in target)
        if resp.status_code == 404:
            return {"error": f"Tasty Rewards has no page at {request_url} (HTTP 404)"}
        if resp.status_code >= 400:
            extra = (" - the site's own search is failing: " + (resp.text or "").strip()[:120]) \
                if target.kind == "search" else ""
            return {"error": f"Tasty Rewards answered HTTP {resp.status_code} for {request_url}{extra}"}
        if target.kind == "product":
            try:
                return {"content": render_product_page(resp.text or "", request_url)}
            except NotAProduct:
                return render_listing_page(resp.text or "", Target("grid", target.path))
        if target.kind == "search":
            return render_search(resp.text or "", target)
        result = render_listing_page(resp.text or "", target)
        if result.get("fallthrough"):
            return await _maker.page_as_markdown(resp.text or "", request_url)
        return result
    except SourceError as exc:
        log(f"tastyrewards {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("tastyrewards", frozenset(HOSTS), matches, handle))
