"""Dempster's (dempsters.ca, Canada Bread / Grupo Bimbo): product pages, the product range and its search.

Measured 2026-12-07 with plain wafer, no challenge. ``www.dempsters.ca`` 301s to ``dempsters.ca``. A Drupal 11
site; a brand site that sells nothing, so there is no price and no store.

- **Product** ``/products/<category>/<slug>[/<size>]``: schema.org Product JSON-LD (name, brand, ``gtin12``)
  plus server-rendered Ingredients and Nutrition Facts (a nested ``ul`` of items). One GET.
- **Range** ``/products``: the page is a shell; its script reads ``/rest/products`` (``data-url``) with the URL's
  query (``bread_type``, ``tags``, ``sort_by``, ``items_per_page`` of 6/12/18/24, ``page`` counted from 0) and
  renders a "View More" button; the call names that ``/products`` page as its Referer. The answer lists name, link and flag per product and carries the exact total.
  A region (named in the response) filters the range; the URL cannot choose it. The site's region selector keeps
  a visitor's choice in the ``currentProvince``/``currentRegion`` cookies, which are never sent here, so the range
  is the site's own default, ``drupalSettings.defaultRegion`` 3 (Ontario); the page varies only on Cookie and
  Origin (2026-12-09), so that default is not the visitor's location.
- **Search** ``/search-results?term=<q>``: server-rendered Products and Recipes views, 12 products a page, the
  next one at ``&page=,<n>,0`` (Drupal's per-view pager slot).

Traps, each of which fails by rendering something plausible:

- **An unknown filter value is ignored**, not refused: ``bread_type=zzzz`` answers the whole range. Filter values
  are checked against the options the answer itself lists and an unknown one is an error.
- **A page past the end** answers 200 with no rows and a clamped ``page_current``: reported, never an empty page.
- The range gives no UPC, size or label (open a row for them); the product page's size is its own text.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote, unquote_plus, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport
from ._maker import NO_PRICE, NO_STORE, calories_of, canonical

HOSTS = ("dempsters.ca", "www.dempsters.ca")
ORIGIN = "https://dempsters.ca"
DEFAULT_PER_PAGE = 24  # the largest the site's own selector offers (6, 12, 18, 24)
SEARCH_PAGE_SIZE = 12  # the search view's page
SOURCE = "Dempster's"
BRAND = "Dempster’s"  # as every product page's JSON-LD names it; the site lists no other brand
REGION_NOTE = (
    "The site assigns the region that filters this range (named above); it cannot be chosen in the URL, and a "
    "product listed for another region does not appear here."
)

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Dempster's", limiter)

_PRODUCT = re.compile(r"^/products/[^/]+(?:/[^/]+){0,2}$")
_FILTERS = ("bread_type", "tags")
_PASS = {"bread_type", "tags", "sort_by", "items_per_page", "page"}


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "range" | "search"
    path: str
    params: tuple[tuple[str, str], ...] = ()
    term: str = ""
    page: int = 0  # range: the site's 0-based page; search: the products view's 0-based page
    notes: tuple[str, ...] = ()


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path.rstrip("/") or "/"
    if path == "/products":
        kept = tuple((k, v) for k, v in pairs if k in _PASS)
        ignored = sorted({k for k, _ in pairs if k not in _PASS})
        notes = (f"The URL's {', '.join(ignored)} parameter(s) are not part of the site's range query and are not "
                 "applied.",) if ignored else ()
        page = next((v for k, v in kept if k == "page"), "0")
        return Target("range", path, kept, page=int(page) if page.isdecimal() else -1, notes=notes)
    if path == "/search-results":
        term = " ".join(next((v for k, v in pairs if k == "term"), "").split())
        slot = next((v for k, v in pairs if k == "page"), "")
        fields = slot.split(",")
        products_page = fields[1] if len(fields) > 1 else ""
        return Target("search", path, term=term, page=int(products_page) if products_page.isdecimal() else 0)
    if _PRODUCT.match(path):
        return Target("product", path)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


_text = _maker.text


def _plain(markup: str) -> str:
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", markup or "")).split())


# ---------------------------------------------------------------- product


def _item_label(item) -> tuple[str, str, str]:
    """(label, value, percent) of one Nutrition Facts item."""
    label_box = item.find(class_="nutrition-facts__item__label", recursive=False)
    if label_box is None:
        return "", "", ""
    value = label_box.find(class_="nutrition-facts__item__val1")
    label = " ".join("".join(label_box.find_all(string=True, recursive=False)).split())
    box = item.find(class_="nutrition-facts__item__val2", recursive=False)
    percent = box.find(class_="percent") if box is not None else None
    pct = ""
    if percent is not None:
        for hidden in percent.find_all(class_="sr-only"):
            hidden.extract()
        pct = _text(percent)
    return label, _text(value), pct


def parse_nutrition(soup) -> tuple[str | None, float | None, list[Nutrient], list[str]] | None:
    """(serving, calories, nutrients, notes), or None when the page prints no Nutrition Facts list."""
    facts = soup.select_one("ul.nutritional-facts-list")
    if facts is None:
        return None
    serving = None
    calories = None
    nutrients: list[Nutrient] = []
    notes: list[str] = []
    for item in facts.find_all("li"):
        classes = item.get("class") or []
        label, value, pct = _item_label(item)
        if "nutrition-facts__serving_size" in classes:
            serving = " ".join(f"{value} {pct}".split()) or None
            continue
        if not label:
            continue
        if "nutrition-facts__calories" in classes:
            calories = calories_of(value)
            if calories is None:
                notes.append(f"Calories are given as {value!r}.")
            continue
        if not value.strip() and not pct.strip():
            continue  # a row the label names with no figure at all
        nutrients.append(_maker.nutrient(canonical(label), value, pct, sign=True))
    return serving, calories, nutrients, notes


def render_product_page(page_html: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    root = soup.select_one(".products--full")
    h1 = _text(root.find("h1")) if root is not None else ""
    ld = _maker.json_ld_product(soup)
    if root is None or not h1:
        raise SourceError(
            "Dempster's page has no product block (.products--full with a title); the layout may have changed, so "
            "nothing is rendered rather than a blank product"
        )
    name = " ".join(html_lib.unescape(str(ld.get("name") or h1)).split())
    size_node = root.select_one("p.text-gray_light")
    size = _text(size_node) or None
    brand = (ld.get("brand") or {}).get("name") if isinstance(ld.get("brand"), dict) else None
    intro = _text(root.select_one(".field--name-field-intro-text"))
    ingredient_box = root.select_one("#ingredients .field--name-field-ingredients")
    ingredients = None
    if ingredient_box is not None:
        for br in ingredient_box.find_all("br"):
            br.replace_with(" ")
        ingredients = _text(ingredient_box) or None
    allergens = _maker.allergens_from(ingredients, None)
    nutrition = parse_nutrition(soup)
    details: dict[str, str] = {"Sold here": NO_PRICE}
    if ld.get("category"):
        details["Category"] = html_lib.unescape(str(ld["category"]))
    tags = [_text(t) for t in root.select(".products--full__tags .badge") if _text(t)]
    if tags:
        details["Tags"] = ", ".join(tags)
    notes: list[str] = []
    serving = calories = None
    nutrients: list[Nutrient] = []
    if nutrition is not None:
        serving, calories, nutrients, notes = nutrition
    gtin = str(ld.get("gtin12") or ld.get("gtin13") or "")
    code = _maker.barcode(gtin) if gtin else None
    sku = str(ld.get("sku") or "")
    record = _maker.label_record(
        name=name, brand=brand, size=size, code=code, serving=serving, calories=calories, nutrients=nutrients,
        ingredients=ingredients, allergens=allergens, source=SOURCE,
        via="dempsters.ca product page (JSON-LD Product and its Nutrition Facts list)", notes=notes,
        ids={"code": sku} if sku else None,
    ) if nutrition is not None else None
    _maker.code_details(details, code, absent="the page gives none for this item")
    description = _text(root.select_one("#description")) or intro or None
    unreadable = None
    if record is None and root.select_one("#nutritional-facts") is not None:
        unreadable = ("its Nutrition Facts tab is in a layout this reader does not know, so it is not shown "
                      "rather than said to be absent")
    elif ingredients is None and root.select_one("#ingredients") is not None:
        details["Ingredients"] = ("the page has an Ingredients tab in a layout this reader does not know, so none "
                                  "are shown")
    return render_product(
        record, url=url, name=name, brand=brand, size=size, upc=code.upc if code else None, ingredients=ingredients,
        allergens=allergens, description=description, details=details, source=SOURCE, label_unreadable=unreadable,
        priced=False,
    )


# ---------------------------------------------------------------- range


def _valid_values(options: dict, key: str) -> dict[str, str]:
    """Every value the answer offers for a filter: normalised spelling -> its label."""
    found: dict[str, str] = {}

    def add(item: dict) -> None:
        label = str(item.get("label") or "")
        found[unquote_plus(str(item.get("value") or "")).lower()] = label
        found[label.lower()] = label
        for child in item.get("children") or []:
            add(child)

    for item in (options.get(key) or {}).get("options") or []:
        add(item)
    return found


def validate_filters(target: Target, options: dict) -> str | None:
    for key, raw in target.params:
        if key in _FILTERS and raw:
            known = _valid_values(options, key)
            for value in (v.strip() for v in raw.split(",") if v.strip()):
                if value.lower() not in known:
                    sample = ", ".join(sorted({label for label in known.values() if label})[:12])
                    return (f"Dempster's has no {key} value {value!r}. The site ignores an unknown value and would "
                            f"list the whole range, so nothing is rendered. Known {key} values include: {sample}")
        if key == "sort_by" and raw:
            offered = {k for k, v in (options.get("sorting") or {}).items() if (v or {}).get("exposed")}
            if raw not in offered:
                return f"Dempster's has no sort_by {raw!r}; it offers: {', '.join(sorted(offered))}"
    return None


def _range_query(target: Target) -> list[tuple[str, str]]:
    query = [(k, v) for k, v in target.params if k != "page"]
    if not any(k == "items_per_page" for k, _ in query):
        query.append(("items_per_page", str(DEFAULT_PER_PAGE)))
    query.append(("page", str(target.page)))
    return query


def _row(entry: dict) -> ListingRow:
    title = str(entry.get("title") or "")
    link = re.search(r'href="([^"]+)"', title)
    path = html_lib.unescape(link.group(1)) if link else ""
    entity = str(entry.get("rendered_entity") or "")
    flag = re.search(r'product-related__flag__inner">\s*([^<]+?)\s*<', entity)
    return ListingRow(
        name=_plain(title) or "-", url=urljoin(ORIGIN + "/", path) if path else None, brand=BRAND,
        notes=[f"flag: {html_lib.unescape(flag.group(1))}"] if flag else [],
    )


def _next_range_url(target: Target, query: list[tuple[str, str]], page: int) -> str:
    kept = [(k, v) for k, v in query if k != "page"] + [("page", str(page))]
    return f"{ORIGIN}/products?" + urlencode(kept, safe=",", quote_via=quote)


def render_range(data: dict, target: Target) -> dict:
    paging = data.get("paging") or {}
    rows_data = data.get("data")
    if not isinstance(rows_data, list) or "rows_total" not in paging:
        return {"error": "Dempster's /rest/products answered without its paging block or rows; the service may "
                         "have changed, so nothing is rendered rather than an empty range"}
    if error := validate_filters(target, data.get("options") or {}):
        return {"error": error}
    query = _range_query(target)
    per_page = int(paging.get("rows_per_page") or 0)
    asked = next((int(v) for k, v in query if k == "items_per_page" and v.isdecimal()), None)
    if asked is not None and per_page and asked != per_page:
        return {"error": f"Dempster's answered {per_page} rows a page for items_per_page={asked}: the site accepts "
                         "6, 12, 18 or 24"}
    total = int(paging["rows_total"])
    pages = int(paging.get("page_total") or 0)
    current = int(paging.get("page_current") or 0)
    if not rows_data and target.page > 0:
        return {"error": f"Dempster's has no page {target.page} of this range: it has {pages} page(s) (page=0 is "
                         f"the first) and answered the last one, empty, for {total} product(s)"}
    region = ", ".join(str(v) for v in (data.get("region") or {}).values()) or "not named"
    rows = [_row(e) for e in rows_data]
    notes = [
        f"{per_page} rows per page (items_per_page); page numbers in URLs count from 0.",
        "The range lists name and link only; open a row for size, UPC, ingredients and Nutrition Facts.",
        REGION_NOTE,
        *target.notes,
    ]
    active = [f"{k}={v}" for k, v in target.params if k in _FILTERS and v]
    if active:
        notes.append("Filters applied: " + ", ".join(active) + ".")
    if not rows:
        empty = _plain((data.get("empty") or {}).get("value") if isinstance(data.get("empty"), dict) else "")
        notes.append(empty or "The range is empty for this selection.")
    next_url = _next_range_url(target, query, current + 1) if rows and current + 1 < pages else None
    listing = Listing(
        title="Dempster's products" + (f" ({', '.join(active)})" if active else ""),
        kind="category", source="Dempster's (dempsters.ca /rest/products)",
        store=f"{NO_STORE}; range for the region the site assigned: {region}",
        rows=rows, total=total, page=current + 1, page_size=per_page, next_url=next_url, notes=notes, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- search


def render_search(page_html: str, target: Target) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    view = soup.select_one(".view-search-products")
    if view is None:
        return {"error": "Dempster's search page has no Products view; the layout may have changed, so nothing is "
                         "rendered rather than an empty result"}
    count_text = _text(view.select_one(".view-header span"))
    match = re.match(r"(\d+)\s+products?", count_text)
    total = int(match.group(1)) if match else None
    rows: list[ListingRow] = []
    for entry in view.select(".views-row"):
        link = entry.select_one("a.stretched-link") or entry.find("a", href=True)
        name = _text(entry.select_one(".search__title")) or (html_lib.unescape(str(link.get("title") or "")) if link else "")
        if link is None or not name:
            continue
        notes = []
        flag = _text(entry.select_one(".search__flag"))
        if flag:
            notes.append(f"flag: {flag}")
        rows.append(ListingRow(name=name, url=urljoin(ORIGIN + "/", str(link["href"])), brand=BRAND, notes=notes))
    if total is None and not rows:
        form = view.select_one("input[name=term]")
        if form is None:
            return {"error": "Dempster's search page has no result count and no search form; the layout may have "
                             "changed, so nothing is rendered rather than an empty result"}
        if target.page > 0:  # a page past the end draws the form and no count: it says nothing of the total
            return {"error": f"Dempster's has no page {target.page + 1} of this search (the page draws no results "
                             f"and no count). Page 1: {ORIGIN}/search-results?term={quote(target.term)}"}
        total = 0
    if not rows and target.page > 0:
        return {"error": f"Dempster's has no page {target.page + 1} of this search ({total} product(s))"}
    nxt = view.select_one("ul.js-pager__items a[rel=next]")
    next_url = urljoin(ORIGIN + "/search-results", html_lib.unescape(str(nxt["href"]))) if nxt is not None else None
    notes = [
        f"{SEARCH_PAGE_SIZE} rows per page (the site's search view), which matches names, descriptions and tags.",
        "Recipes and pages that match are the site's other tabs and are not listed. Search is not limited to the "
        "range's region: it listed products (for example Holsum bread) that the region-filtered range omits.",
    ]
    if total == 0:
        notes.append(f"Dempster's catalogue holds no product matching {target.term!r}.")
    listing = Listing(
        title=f"Dempster's search: {target.term}", kind="search", source="Dempster's (dempsters.ca search-results)",
        store=NO_STORE, rows=rows, total=total, page=target.page + 1,
        page_size=SEARCH_PAGE_SIZE, next_url=next_url, notes=notes, query=target.term, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "product":
            request_url = ORIGIN + quote(target.path, safe="/-_.~%")
            resp = await _maker.get_same_page(
                transport, request_url, hosts=HOSTS, label="Dempster's", where="Dempster's product page",
                deadline=deadline, browser_solver=browser_solver)
            if resp.status_code == 404:
                return {"error": f"Dempster's has no product at {request_url} (HTTP 404)"}
            if resp.status_code >= 400:
                return {"error": f"Dempster's answered HTTP {resp.status_code} for {request_url}"}
            return {"content": render_product_page(resp.text or "", request_url)}
        if target.kind == "range":
            if target.page < 0:
                return {"error": "Dempster's page numbers are whole numbers counted from 0"}
            query = _range_query(target)
            request_url = f"{ORIGIN}/rest/products?" + urlencode(query, safe=",", quote_via=quote)
            # the /products page's own script makes this call: that page, as asked for, is the Referer
            page_url = f"{ORIGIN}/products" + (f"?{urlsplit(url).query}" if urlsplit(url).query else "")
            resp = await transport.get(request_url, deadline=deadline, browser_solver=browser_solver,
                                       where="Dempster's product range", headers={"Accept": "application/json"},
                                       referer=page_url)
            if resp.status_code >= 400:
                return {"error": f"Dempster's range service answered HTTP {resp.status_code} for {request_url}"}
            try:
                data = json.loads(resp.text or "")
            except ValueError:
                return {"error": "Dempster's range service did not answer JSON; nothing is rendered"}
            return render_range(data if isinstance(data, dict) else {}, target)
        if not target.term:
            return {"error": "Dempster's search needs a term: /search-results?term=<words>"}
        slot = f"&page=,{target.page},0" if target.page else ""
        request_url = f"{ORIGIN}/search-results?term={quote(target.term)}{slot}"
        resp = await transport.get(request_url, deadline=deadline, browser_solver=browser_solver,
                                   where="Dempster's search")
        if resp.status_code >= 400:
            return {"error": f"Dempster's search answered HTTP {resp.status_code} for {request_url}"}
        return render_search(resp.text or "", target)
    except SourceError as exc:
        log(f"dempsters {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("dempsters", frozenset(HOSTS), matches, handle))
