"""Kraft Heinz Canada (www.kraftheinz.com/en-CA): product pages, brand product lists and search.

Measured 2026-12-07 with plain wafer, no challenge. One Next.js app over Contentful, with its product search in
Algolia (index ``brands-prd-products-en-CA``, 598 Canadian products, 58 brand keys). kraftcanada.com and the
"What's Cooking" brand sites now redirect here.

- **Product** ``/en-CA/<brand>/products/<gtin14>-<slug>``: one GET; ``__NEXT_DATA__`` carries the whole Contentful
  product: name, description, benefits, pack size (``unitSize``), the GTIN-14 and its UPC forms, ingredients, the
  allergen statement and Nutrition Facts as items keyed by ``externalId`` (``F_NUTRSRV1_*``) with the label's own
  grouping rules (which row is indented under which). The page carries no price: it is the maker's site.
- **Brand list** ``/en-CA/<brand>/products``: the page draws its first 12 products server-side and the rest in the
  browser from Algolia with the filter in its section data (``brand.key:<brand>``). Both are read from Algolia with
  that filter (the public search-only key the site ships to every browser), 40 hits per page, ``page=N`` ours. A few
  hubs' URL slug is not the brand key (``kraft-jetpuffed`` filters ``kraft-jet-puffed``), so a slug that finds
  nothing is checked against its page, whose own ``searchParameters.filters`` decide.
- **Search** ``/en-CA/search?query=`` (the site's own parameter; ``q`` is accepted too, and ``brand=<brand key>``
  scopes it): drawn only in the browser, from the same index; read from Algolia with the query. It ranks
  (typo-tolerant, over descriptions too); the listing marks rows lacking the query words. The Algolia call is
  cross-origin from the site's pages, so it carries the site's origin as Referer, as a browser does by default.

A product hit carries name, brand, GTIN and a link but no size, so listing rows show size ``-`` and say so.
``/fr-CA/...`` pages are the same catalogue in French (index ``-fr-CA``): not read, an explicit error.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport

HOSTS = ("www.kraftheinz.com", "kraftheinz.com")
ORIGIN = "https://www.kraftheinz.com"
SOURCE = "Kraft Heinz Canada"
INDEX = "brands-prd-products-en-CA"
# The public search-only Algolia key the site's own bundle sends from every browser (read 2026-12-07).
ALGOLIA_APP = "VFJ5KLREZP"
ALGOLIA_KEY = "70b2e8b06727227cbe934ba25d7541d0"
ALGOLIA_URL = (
    f"https://{ALGOLIA_APP.lower()}-dsn.algolia.net/1/indexes/*/queries"
    f"?x-algolia-api-key={ALGOLIA_KEY}&x-algolia-application-id={ALGOLIA_APP}"
)
ALGOLIA_HEADERS = {"Content-Type": "text/plain", "Origin": ORIGIN, "Referer": ORIGIN + "/"}
PAGE_SIZE = 40

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
algolia_limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Kraft Heinz Canada", limiter, max_size=6 * 1024 * 1024)
algolia = Transport("Kraft Heinz Canada search", algolia_limiter)

_SKIP = {"recipes", "brands", "search", "privacy-policy", "terms-of-use", "product-locator", "api", "_next"}
_NAME_BY_CODE = {
    "F_NUTRSRV1_CAL": "Calories", "F_NUTRSRV1_FAT": "Fat", "F_NUTRSRV1_FASAT": "Saturated fat",
    "F_NUTRSRV1_FATRN": "Trans fat", "F_NUTRSRV1_SATFAT": "Saturated + trans fat", "F_NUTRSRV1_CHOL": "Cholesterol",
    "F_NUTRSRV1_NA": "Sodium", "F_NUTRSRV1_CHO": "Carbohydrate", "F_NUTRSRV1_DIFCA": "Fibre",
    "F_NUTRSRV1_FIBTSW": "Fibre", "F_NUTRSRV1_SUGAR": "Sugars", "F_NUTRSRV1_PRO": "Protein",
    "F_NUTRSRV1_K": "Potassium", "F_NUTRSRV1_CA": "Calcium", "F_NUTRSRV1_FE": "Iron",
}
# The data and its grouping rules name fibre with different codes (DIFCA vs FIBTSW): the same row.
_ALIASES = {"F_NUTRSRV1_FIBTSW": "F_NUTRSRV1_DIFCA", "F_NUTRSRV1_DIFCA": "F_NUTRSRV1_FIBTSW"}
_UNITS = {"GR": "g", "G": "g", "KG": "kg", "ML": "mL", "L": "L"}


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "brand" | "search" | "unserved"
    brand: str = ""
    gtin: str = ""
    slug: str = ""
    query: str = ""
    page: int = 1
    problem: str | None = None
    notes: tuple[str, ...] = ()


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    segs = [s for s in parts.path.split("/") if s]
    if not segs:
        return None
    locale = segs[0].lower()
    rest = segs[1:]
    if locale == "fr-ca":
        if (len(rest) >= 2 and rest[1] == "produits") or rest[:1] == ["recherche"]:
            return Target("unserved", problem=(
                "the French (fr-CA) pages are not read; the same catalogue is at "
                f"{ORIGIN}/en-CA/<brand>/products (a product's English page has the same GTIN in its address)"))
        return None
    if locale != "en-ca" or not rest:
        return None
    page_raw = (qs.get("page") or [""])[0]
    page, notes = 1, []
    if page_raw:
        if not page_raw.isdecimal() or int(page_raw) < 1:
            return Target("unserved", problem=f"page={page_raw!r} is not a page number; pages count from 1")
        page = int(page_raw)
    if rest[0] == "search" and len(rest) == 1:
        # The site's own parameter is ``query`` (its SearchAction); ``q`` is accepted as an alias.
        query = " ".join(((qs.get("query") or qs.get("q") or [""])[0]).split())
        if not query:
            return Target("unserved", problem="/en-CA/search needs a query (?query=...)")
        brand = " ".join((qs.get("brand") or [""])[0].split())
        if brand and not re.fullmatch(r"[a-z0-9][a-z0-9-]*", brand):
            # it goes into an Algolia filter: anything but a brand key would change what the filter means
            return Target("unserved", problem=f"brand={brand!r} is not a brand key (lower-case letters, digits and "
                                              "hyphens, as in /en-CA/<brand key>/products)")
        if any(k not in ("query", "q", "brand", "page") for k in qs):
            notes.append("Parameters other than query, brand and page are not applied.")
        return Target("search", query=query, brand=brand, page=page, notes=tuple(notes))
    if rest[0] in _SKIP:
        return None
    if len(rest) == 2 and rest[1] == "products":
        if any(k != "page" for k in qs):
            notes.append("The URL's own filter and sort parameters (the site's InstantSearch state) are not applied.")
        return Target("brand", brand=rest[0], page=page, notes=tuple(notes))
    if len(rest) == 3 and rest[1] == "products":
        found = re.match(r"^(\d{8,14})(?:-(.*))?$", rest[2])
        if found:
            return Target("product", brand=rest[0], gtin=found.group(1), slug=found.group(2) or "")
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- helpers


def _next_data(page_html: str) -> dict | None:
    found = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page_html, re.S)
    if not found:
        return None
    try:
        data = json.loads(found.group(1))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _fields(entry) -> dict:
    return entry.get("fields") if isinstance(entry, dict) and isinstance(entry.get("fields"), dict) else {}


def _upc12(gtin: str) -> str:
    """The UPC-A a GTIN-14 stands for, for naming a sibling item; the code as given when it is not one."""
    return _maker.barcode(gtin).upc or gtin if gtin else gtin


def _code_label(gtin: str) -> str:
    upc = _maker.barcode(gtin).upc
    return f"UPC {upc}" if upc else f"GTIN {gtin}, not a valid UPC"


def _size(unit_size: str | None) -> str | None:
    found = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*([A-Za-z]+)\s*", unit_size or "")
    if not found:
        return (unit_size or "").strip() or None
    unit = _UNITS.get(found.group(2).upper())
    return f"{found.group(1)} {unit}" if unit else unit_size.strip()


def _nutrition(info: dict, product_title: str) -> tuple[str | None, float | None, list[Nutrient]]:
    """(serving size, calories, nutrients) in the label's own order: the grouping rules put each row where the
    site draws it (children indented); rows the data holds that the rules omit follow, so none is dropped."""
    fields = _fields(info)
    items: dict[str, dict] = {}
    titles: dict[str, str] = {}
    for item in fields.get("items") or []:
        f = _fields(item)
        code = str(f.get("externalId") or "")
        if code:
            items[code] = f
            tail = str(f.get("entryTitle") or "")
            prefix = product_title + "-"
            titles[code] = (tail[len(prefix):] if tail.startswith(prefix) else tail).replace("-", " ").strip().capitalize()
    order: list[tuple[str, int]] = []

    def walk(rules, depth: int) -> None:
        for rule in rules or []:
            if isinstance(rule, dict):
                for code, children in rule.items():
                    if code not in items and _ALIASES.get(code) in items:
                        code = _ALIASES[code]
                    order.append((code, depth))
                    walk(children, depth + 1)

    walk(_fields(fields.get("config")).get("groupingRules"), 0)
    seen = {code for code, _ in order}
    order = [(c, d) for c, d in order if c in items] + [(c, 0) for c in items if c not in seen]
    calories = None
    nutrients: list[Nutrient] = []
    for code, depth in order:
        f = items[code]
        if code == "F_NUTRSRV1_CAL":
            calories = _maker.calories_of(str(f.get("amount") or ""))
            if calories is not None:
                continue
        name = _NAME_BY_CODE.get(code) or titles.get(code) or code
        nutrients.append(_maker.nutrient(f"↳ {name}" if depth else name, str(f.get("amount") or ""),
                                         str(f.get("dailyPercent") or "")))
    return (str(fields.get("servingSize") or "").strip() or None), calories, nutrients


def render_product_page(page_html: str, target: Target, url: str) -> str:
    data = _next_data(page_html)
    template = (((data or {}).get("props") or {}).get("pageProps") or {}).get("template")
    refs = ((template or {}).get("product") or {}).get("references") if isinstance(template, dict) else None
    entry = refs[0].get("entry") if isinstance(refs, list) and refs and isinstance(refs[0], dict) else None
    f = _fields(entry)
    if not f or not isinstance(f.get("skus"), list):
        raise SourceError(
            f"Kraft Heinz Canada's page for {target.gtin} has no product data (__NEXT_DATA__ template.product); "
            "the layout may have changed, so nothing is rendered rather than a blank product"
        )
    gtin = str(template.get("gtin") or target.gtin)
    if gtin.lstrip("0") != target.gtin.lstrip("0"):
        raise SourceError(
            f"Kraft Heinz Canada's page for GTIN {target.gtin} is the page of GTIN {gtin}; it is not read as the "
            "product asked for")
    skus = [_fields(s) for s in f["skus"]]
    sku = next((s for s in skus if str(s.get("gtin") or "").lstrip("0") == gtin.lstrip("0")), None)
    if sku is None:
        raise SourceError(
            f"Kraft Heinz Canada's page for GTIN {gtin} has no SKU with that GTIN in its data; another size's "
            "data is not shown in its place")
    name = str(sku.get("name") or "").strip()
    if not name:
        raise SourceError(f"Kraft Heinz Canada's product {gtin} has no name in its data; nothing is rendered")
    brand = str(_fields(f.get("brand")).get("name") or "").strip() or None
    code = _maker.barcode(str(sku.get("upcCode12") or gtin))
    upc = code.upc
    size = _size(sku.get("unitSize"))
    ingredients = str(f.get("ingredients") or "").strip() or None
    allergens = str(f.get("allergenInformation") or "").strip() or None
    infos = f.get("nutritionalInfo") or []
    info = next((i for i in infos if str(_fields(i).get("entryTitle") or "").startswith(gtin)), None)
    sibling = None
    if info is None and infos:
        info = infos[0]
        found = re.match(r"\d{8,14}", str(_fields(info).get("entryTitle") or ""))
        sibling = found.group(0) if found else ""
    serving = calories = None
    nutrients: list[Nutrient] = []
    if info is not None:
        serving, calories, nutrients = _nutrition(info, str(f.get("entryTitle") or ""))
    notes = []
    if sibling is not None:
        other = next((s for s in skus if sibling and str(s.get("gtin")) == sibling), None)
        label_of = f"{_upc12(sibling)} ({_size(other.get('unitSize')) or '-'})" if other and sibling else "another item"
        notes.append(f"The site publishes no Nutrition Facts for {_upc12(gtin)}; this label is the one it publishes "
                     f"for {label_of}, shown as given.")
    if any(n.name.startswith("↳") for n in nutrients):
        notes.append("↳ marks a row the site indents under the row above it.")
    record = _maker.label_record(
        name=name, brand=brand, size=size, code=code, serving=serving, calories=calories, nutrients=nutrients,
        ingredients=ingredients, allergens=allergens, source=SOURCE, ids={"gtin": gtin},
        via="kraftheinz.com product page (__NEXT_DATA__)", notes=notes,
    )
    details = {"GTIN-14": gtin, "Sold here": _maker.NO_PRICE}
    _maker.code_details(details, code, absent="not given by the page")
    categories = [str(_fields(c).get("name") or "") for c in (f.get("categories") or [])]
    if any(categories):
        details["Category"] = ", ".join(c for c in categories if c)
    if sibling is not None:
        details["Label from"] = f"{_upc12(sibling) or 'another item'}, not this item (see Notes)"
    others = [s for s in skus if s is not sku and s.get("gtin")]
    if others:
        details["Other sizes"] = "; ".join(
            f"{_size(s.get('unitSize')) or '-'} ({_code_label(str(s['gtin']))})" for s in others)
    tagline = str(sku.get("tagLine") or "").strip()
    description = "\n\n".join(x for x in (tagline, str(sku.get("description") or "").strip()) if x) or None
    benefits = [str(_fields(b).get("text") or "").strip() for b in (sku.get("benefits") or [])]
    extra = {"Benefits": "\n".join(f"- {b}" for b in benefits if b)} if any(benefits) else None
    return render_product(
        record, url=url, name=name, brand=brand, size=size, upc=upc, ingredients=ingredients, allergens=allergens,
        description=description,
        details=details, source="Kraft Heinz Canada", extra_sections=extra, priced=False,
    )


# ---------------------------------------------------------------- listings


def _row(hit: dict) -> ListingRow | None:
    name = html_lib.unescape(str(hit.get("name") or "")).strip()
    slug = str(hit.get("slug") or "")
    if not name or not slug:
        return None
    gtins = [str(g) for g in (hit.get("gtins") or []) if str(g).isdecimal()]
    codes = [_maker.barcode(g) for g in gtins]
    upcs = [c.upc for c in codes if c.upc]
    brand = str(((hit.get("brand") or {}).get("name")) or "").strip() or None
    notes = []
    sizes = " ".join(str(p) for p in (hit.get("subheadParts") or []))
    if re.search(r"Available in (?!1 size)\d+ sizes?", sizes):
        notes.append(f"{sizes.strip()} (the product page lists the other GTINs)")
    notes += [c.note for c in codes if c.note]
    return ListingRow(name=name, url=ORIGIN + "/en-CA" + slug, brand=brand, upc=", ".join(upcs) or None, notes=notes)


async def _algolia(params: dict, *, deadline: float, browser_solver) -> dict:
    body = json.dumps({"requests": [{"indexName": INDEX, "params": urlencode(params)}]}, separators=(",", ":"))
    resp = await algolia.request("POST", ALGOLIA_URL, deadline=deadline, browser_solver=browser_solver,
                                 where="Kraft Heinz Canada product search", headers=ALGOLIA_HEADERS, body=body)
    if resp.status_code >= 400:
        raise SourceError(f"Kraft Heinz Canada's product search answered HTTP {resp.status_code}")
    try:
        data = json.loads(resp.text or "")
    except ValueError:
        data = None
    results = data.get("results") if isinstance(data, dict) else None
    first = results[0] if isinstance(results, list) and results and isinstance(results[0], dict) else None
    if first is None or not isinstance(first.get("hits"), list) or not isinstance(first.get("nbHits"), int):
        message = data.get("message") if isinstance(data, dict) else None
        raise SourceError(
            "Kraft Heinz Canada's product search did not answer with hits and a count"
            + (f" ({message})" if message else " (the endpoint may have changed)")
        )
    return first


def _page_url(target: Target, page: int) -> str:
    if target.kind == "search":
        params = {"query": target.query}
        if target.brand:
            params["brand"] = target.brand
        if page > 1:
            params["page"] = str(page)
        return f"{ORIGIN}/en-CA/search?{urlencode(params)}"
    return f"{ORIGIN}/en-CA/{quote(target.brand)}/products" + (f"?page={page}" if page > 1 else "")


async def _brand_filter(target: Target, *, deadline: float, browser_solver) -> tuple[str | None, str | None]:
    """(filters, brand name) the brand page itself applies, read from its section data; (None, None) for a
    page that does not exist; SourceError for a page that is not a product list."""
    resp = await transport.get(f"{ORIGIN}/en-CA/{quote(target.brand)}/products", deadline=deadline,
                               browser_solver=browser_solver, where="Kraft Heinz Canada brand page")
    if resp.status_code == 404:
        return None, None
    if resp.status_code >= 400:
        raise SourceError(f"Kraft Heinz Canada answered HTTP {resp.status_code} for the {target.brand} product page")
    page = (((_next_data(resp.text or "") or {}).get("props") or {}).get("pageProps")) or {}
    for section in page.get("sections") or []:
        params = (section.get("data") or {}).get("searchParameters") if isinstance(section, dict) else None
        if isinstance(params, dict) and isinstance(params.get("filters"), str) and params["filters"]:
            return params["filters"], str(page.get("brandName") or "") or None
    raise SourceError(f"Kraft Heinz Canada's page /en-CA/{target.brand}/products is not a product list (no search filter in its data)")


async def read_listing(target: Target, *, deadline: float, browser_solver) -> dict:
    params = {"hitsPerPage": PAGE_SIZE, "page": target.page - 1, "query": target.query}
    filters = f"brand.key:{target.brand}" if target.brand else None
    if filters:
        params["filters"] = filters
    result = await _algolia(params, deadline=deadline, browser_solver=browser_solver)
    page_brand: str | None = None
    if target.kind == "brand" and result["nbHits"] == 0:
        page_filter, page_brand = await _brand_filter(target, deadline=deadline, browser_solver=browser_solver)
        if page_filter is None:
            return {"error": f"Kraft Heinz Canada has no brand page at /en-CA/{target.brand}/products (HTTP 404); "
                             "an unknown brand is not an empty one"}
        if page_filter != filters:
            params["filters"] = page_filter
            result = await _algolia(params, deadline=deadline, browser_solver=browser_solver)
    total = result["nbHits"]
    rows = [r for r in (_row(h) for h in result["hits"] if isinstance(h, dict)) if r is not None]
    notes = [
        f"{PAGE_SIZE} rows per page (our page size over the site's own product search; the site draws 12). Search "
        "hits carry no pack size (shown -); open a row for its size, ingredients and Nutrition Facts.",
        *target.notes,
    ]
    if target.kind == "search" and target.brand:
        notes.append(f"Scoped to the brand key {target.brand!r} (the site's own brand parameter).")
    if target.kind == "search":
        notes.append("The site's search is typo-tolerant and matches descriptions too.")
    if total == 0:
        notes.append("The product search found nothing for this " + ("query." if target.kind == "search" else "brand."))
    elif not rows:
        last = -(-total // PAGE_SIZE)
        return {"error": f"Kraft Heinz Canada counts {total} products for this "
                         f"{'search' if target.kind == 'search' else 'brand'} on {last} pages; there is no page {target.page}"}
    if target.kind == "search":
        title, kind = f"Kraft Heinz Canada search: {target.query}", "search"
    else:
        name = page_brand or next((r.brand for r in rows if r.brand), None) or target.brand
        title, kind = f"Kraft Heinz Canada brand: {name}", "category"
    listing = Listing(
        title=title, kind=kind, source="Kraft Heinz Canada product search (Algolia, the site's own index)",
        store=_maker.NO_STORE, rows=rows, total=total,
        page=target.page, page_size=PAGE_SIZE,
        next_url=_page_url(target, target.page + 1) if target.page * PAGE_SIZE < total else None, notes=notes,
        query=target.query if target.kind == "search" else None, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def read_product(target: Target, url: str, *, deadline: float, browser_solver) -> dict:
    page_url = f"{ORIGIN}/en-CA/{quote(target.brand)}/products/{quote(target.gtin + ('-' + target.slug if target.slug else ''))}"
    resp = await _maker.get_same_page(
        transport, page_url, hosts=HOSTS, label="Kraft Heinz Canada", where="Kraft Heinz Canada product page",
        deadline=deadline, browser_solver=browser_solver)
    if resp.status_code == 404:
        return {"error": f"Kraft Heinz Canada has no product at {page_url} (HTTP 404)"}
    if resp.status_code >= 400:
        return {"error": f"Kraft Heinz Canada answered HTTP {resp.status_code} for {page_url}"}
    return {"content": render_product_page(resp.text or "", target, url)}


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "unserved":
            return {"error": f"Kraft Heinz Canada: {target.problem}"}
        if target.kind == "product":
            return await read_product(target, url, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"kraftheinz {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("kraftheinz", frozenset(HOSTS), matches, handle))
