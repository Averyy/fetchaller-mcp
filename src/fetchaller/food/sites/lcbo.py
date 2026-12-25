"""LCBO (www.lcbo.com): product, search and category pages, from the page and the site's own Coveo index.

A product is its HTML page (price, sale and end date, size, the labelled details, description) plus one index
query for the UPC and the stock; a search is the index alone (the HTML holds no results); a category is the page
(its breadcrumb names the category path, and it carries the key) then the index. Traps, each of which reads as a
fact: the page's own stock block is a static placeholder; ``ec_overall_price`` is the price times the packs in a
case; a sugar of 0.0 in the index stands beside no sugar row on the page; calories are only prose, per a serving
that can be smaller than the pack; paging, sorting, filters and the search words are in the URL fragment (the
site ignores ``?q=``); a wrong source name answers 200 with no results. Store stock is that of store 217, the
site's configured default.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from ... import ratelimit
from .._base import SourceError, log, store_date, without_query
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import site_code
from ._http import Transport

HOSTS = ("www.lcbo.com", "lcbo.com")
ORIGIN = "https://www.lcbo.com"
INDEX = "https://platform.cloud.coveo.com/rest/search/v2"
ORGANIZATION = "lcboproductionx2kwygnc"
API_KEY = "xx4463273b-5193-4f66-acb9-2ea70d470b79"
STORE_ID = "217"
STORE = f"Queens Quay & Cooper St, Toronto (store {STORE_ID}), the site's configured default"
STORE_TZ = "America/Toronto"
PAGE_SIZE = 48
SORTS = {"relevancy": "Featured", "@ec_final_price ascending": "Price (Low-High)",
         "@ec_final_price descending": "Price (High-Low)"}

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("LCBO", limiter, timeout=30)

_PRODUCT = re.compile(r"^/(?P<lang>en|fr)/[^/]+-(?P<number>\d{1,9})/?$")
_SEARCH = re.compile(r"^/(?P<lang>en|fr)/catalogsearch/result/?$")
_CATEGORY = re.compile(r"^/(?P<lang>en(?=/products)|fr(?=/produits))/(?:products|produits)(?:/[^?#]+?)?/?$")
_CONFIG = re.compile(r'configureCloudV2Endpoint\(\s*"([\w-]+)"\s*,\s*"([\w-]+)"')
_QUIET = {"t", "layout", "icid", "gclid", "fbclid", "dclid", "cmpid"}
_ROUNDED = re.compile(r"^\s*\d+(?:\.\d+)?[eE]\+?\d+\s*$")
_NO_SIZE = re.compile(r"^0 ?ml\b")
_OTHER_TABS = {"Recipes", "Content"}
SEARCH_OPTIONS = {
    "tab": "Products", "isGuestUser": False, "excerptLength": 200, "enableDidYouMean": True, "queryFunctions": [],
    "rankingFunctions": [], "retrieveFirstSentences": True, "timezone": STORE_TZ, "enableQuerySyntax": False,
    "enableDuplicateFiltering": False, "enableCollaborativeRating": False, "allowQueriesWithoutKeywords": True,
}
_CALORIES = re.compile(r"(?i)\d\s*(?:k?cal\b|calories?\b)|calories?\s*:?\s*\d")


@dataclass(frozen=True)
class Target:
    kind: str
    lang: str
    path: str
    number: str = ""
    query: str = ""
    first: int = 0
    sort: str = "relevancy"
    notes: tuple[str, ...] = ()
    problem: str | None = None


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path
    if found := _PRODUCT.match(path):
        return Target("product", found["lang"], path.rstrip("/"), number=found["number"])
    search = _SEARCH.match(path)
    found = search or _CATEGORY.match(path)
    if not found:
        return None
    lang = found["lang"]
    path = path if search else path.rstrip("/")
    query_pairs = parse_qsl(parts.query)
    fragment = [(unquote(k), unquote(v)) for k, _, v in (p.partition("=") for p in parts.fragment.split("&") if p)]
    asked = dict(fragment)
    query = " ".join((asked.get("q") or dict(query_pairs).get("q") or "").split()) if search else ""
    notes: list[str] = []
    if search and not asked.get("q") and query:
        notes.append("The URL carries the words as ?q=, which the site's own scripts ignore (its search box writes "
                     "#q=); fetchaller searched for them.")
    raw_first = asked.get("first", "0") or "0"
    problem = None
    if not raw_first.isdecimal():
        problem = f"first={raw_first!r} is not a row offset; LCBO pages with #first=48, #first=96 and so on"
    elif asked.get("t") in _OTHER_TABS:
        problem = (f"the URL names the site's {asked['t']} tab; fetchaller reads only the products of an LCBO "
                   "search or category")
    elif search and not query:
        problem = "an LCBO search needs words (/en/catalogsearch/result/#q=...)"
    sort = asked.get("sort") or "relevancy"
    if sort not in SORTS:
        notes.append(f"Not applied: sort={sort!r}. Only Featured (relevancy) and the two price orders are applied.")
        sort = "relevancy"
    applied = {"first", "sort"} | ({"q"} if search else set())
    in_query = [(k, v) for k, v in query_pairs if not (search and k == "q" and " ".join(v.split()) == query)]
    in_fragment = [(k, v) for k, v in fragment if k not in applied]
    ignored = [f"{k}={v}" for k, v in [*in_query, *in_fragment] if k not in _QUIET and not k.startswith("utm_")]
    if ignored:
        notes.append(f"Not applied, so the rows are not filtered or changed by it: {', '.join(ignored)}.")
    return Target("search" if search else "category", lang, path, query=query,
                  first=0 if problem else int(raw_first), sort=sort, notes=tuple(notes), problem=problem)


def matches(url: str) -> bool:
    return parse_url(url) is not None


def _text(markup: str) -> str:
    markup = re.sub(r"<!--.*?-->", " ", markup, flags=re.S)
    markup = re.sub(r"(?i)<br\s*/?>|</p>", "\n", markup)
    lines = [" ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", line)).replace("\u2022", "-").split())
             for line in markup.split("\n")]
    return "\n".join(line for line in lines if line)


def _first(pattern: str, text: str) -> str | None:
    found = re.search(pattern, text, re.S)
    return (_text(found.group(1)) or None) if found else None


def _money(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return f"${value:,.2f}"


async def _page(url: str, *, deadline: float, browser_solver):
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where="LCBO page")
    if resp.status_code == 404:
        raise SourceError(f"LCBO has no page {url} (HTTP 404)")
    if resp.status_code != 200:
        raise SourceError(f"LCBO answered HTTP {resp.status_code} for {url}")
    return resp.text or ""


async def _post(body: dict, config: tuple[str, str], *, deadline: float, referer: str):
    organization, key = config
    return await transport.request(
        "POST", f"{INDEX}?organizationId={quote(organization)}", deadline=deadline, where="LCBO's search service",
        headers={"Authorization": f"Bearer {key}", "Origin": ORIGIN}, json=body, referer=referer,
    )


async def _index(body: dict, *, deadline: float, referer: str, config: tuple[str, str] | None = None) -> dict:
    """The index's answer. ``config`` is the organization and key read from a page already fetched; without one
    the module's are used, and a refusal is retried once with the ones a page carries now."""
    used = config or (ORGANIZATION, API_KEY)
    resp = await _post(body, used, deadline=deadline, referer=referer)
    if resp.status_code in (401, 403) and config is None:
        page = await _page(f"{ORIGIN}/en/catalogsearch/result/", deadline=deadline, browser_solver=None)
        found = _CONFIG.search(page)
        if found and found.groups() != used:
            resp = await _post(body, found.groups(), deadline=deadline, referer=referer)
    if resp.status_code in (401, 403):
        raise SourceError(f"LCBO's search service refused the site's public key (HTTP {resp.status_code})")
    if resp.status_code != 200:
        log(f"lcbo index: HTTP {resp.status_code}: {(resp.text or '')[:200]!r}")
        raise SourceError(f"LCBO's search service answered HTTP {resp.status_code}")
    try:
        data = json.loads(resp.text or "")
    except ValueError:
        raise SourceError("LCBO's search service answered something other than JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("results"), list) or not isinstance(
            data.get("totalCount"), int):
        raise SourceError("LCBO's search service answered without results and a count")
    return data


def _body(lang: str, *, q: str = "", cq: str = "", aq: str = "", hub: str = "Web_Main_Search", first: int = 0,
          rows: int = PAGE_SIZE, sort: str = "relevancy") -> dict:
    body = {
        "q": q, "aq": aq, "searchHub": f"{hub}_{lang.upper()}", "locale": lang, "numberOfResults": rows,
        "firstResult": first, "sortCriteria": sort,
        "dictionaryFieldContext": {"stores_stock": "", "stores_inventory": STORE_ID,
                                   "stores_stock_combined": STORE_ID, "stores_low_stock_combined": STORE_ID},
    }
    if cq:
        body.update(cq=cq, wildcards=True)
    return body


def _source(lang: str) -> str:
    return f"@source=='Products{lang.upper()}' AND @enabled=='true'"


def _raw(result) -> dict:
    raw = result.get("raw") if isinstance(result, dict) else None
    return raw if isinstance(raw, dict) else {}


def _stock(value) -> str:
    """A stock figure as the index gives it: no field, false and 0 are three different answers."""
    if value is None or value == "":
        return "- (the site gives no figure)"
    text = str(value).lower()
    if text in ("false", "true"):
        return f'"{text}" (a flag, not a count)'
    return f"{value} units"


def _short_stock(value) -> str:
    if value is None or value == "":
        return "-"
    return str(value).lower()


def _upc(raw: dict) -> tuple[str | None, str | None]:
    given = str(raw.get("upc_number") or "")
    if _ROUNDED.match(given):
        return None, f"The site's index gives the barcode rounded ({given.strip()}), so no UPC is shown."
    judged = site_code(raw.get("upc_number"))
    return judged.upc, judged.note


def _details(page: str) -> dict[str, str]:
    block = re.search(r'id="moredetail">.*?<ul>(.*?)</ul>', page, re.S)
    rows = re.findall(r'<div class="label">(.*?)</div>\s*<div class="value"[^>]*>(.*?)</div>',
                      block.group(1) if block else "", re.S)
    return {_text(label): _text(value) for label, value in rows}


def _take(found: dict[str, str], *labels: str) -> str:
    values = [found.pop(label) for label in labels if label in found]
    return values[0] if values else "-"


def render_product_page(page: str, target: Target, url: str, raw: dict | None, index_error: str | None) -> str:
    number = _first(r'itemprop="sku">(.*?)</div>', page)
    name = _first(r'itemprop="name">(.*?)</span>', page)
    price_block = re.search(r'<div class="product-info-price">(.*?)<div class="product-info-stock-sku">', page, re.S)
    if not name or not price_block:
        raise SourceError(f"LCBO's page for {target.number} carries no product name or price block")
    amounts = {kind: float(amount) for amount, kind in re.findall(
        r'data-price-amount="\s*([\d.]+)"[^>]*data-price-type="(finalPrice|oldPrice)"', price_block.group(1))}
    now, was = amounts.get("finalPrice"), amounts.get("oldPrice")
    notes: list[str] = []
    if "special-price" in price_block.group(1):
        said = _first(r'class="limited-text">(.*?)</span>', price_block.group(1))
        end = store_date(_first(r'"specialToDate":"([^"]+)"', page), STORE_TZ)
        if end:
            notes.append(f"Sale ends {end} ({STORE_TZ}, Ontario; the page's data names no zone)"
                         + (f'; the page says "{said}".' if said else "."))
        elif said:
            notes.append(f'The page says "{said}".')
    deposit = re.search(r"[^.<>:]*(?:container deposit|consigne)[^.<>]*\.", page)
    if deposit:
        notes.append(f'The page says: "{_text(deposit.group(0))}"')

    size = _first(r'class="lcbo-product-size">\s*<p>(.*?)</p>', page)
    if size and _NO_SIZE.match(size):
        size = None
    found = _details(page)
    label = _first(r'<p class="type">(.*?)</p>', page)
    details = {"LCBO number": number + (f" (the page labels it {label.rstrip(':').strip()})" if label else "")}
    upc = None
    if raw is None:
        details["UPC"] = f"- (not read: {index_error})"
    else:
        upc, code_note = _upc(raw)
        if not upc:
            details["UPC"] = f"- ({code_note})" if code_note else "- (the site gives none)"
    unread = "- (not read)"
    container = unread if raw is None else raw.get("lcbo_selling_package_name")
    details.update({
        "Container": container or "-",
        "Alcohol": _take(found, "Alcohol/Vol", "Degré d’alcool"),
        "Sugar": _take(found, "Sugar Content", "Teneur en sucre"),
        "Style": _take(found, "Style"),
        "Country": unread if raw is None else raw.get("country_of_manufacture") or "-",
        "Made in (region, country)": _take(found, "Made In", "Origine"),
        "Producer": _take(found, "By", "Par"),
    })
    rating = (raw or {}).get("ec_rating")
    if raw is None:
        details["Rating"] = "- (not read)"
    elif rating is None:
        details["Rating"] = "-"
    else:
        details["Rating"] = f"{rating} (reviews: {raw.get('avg_reviews', '-')})"
    score = re.search(r'class="lcbo-score">\s*<p>(.*?)</p>\s*<p>(.*?)</p>', page, re.S)
    if score:
        details["Critic score"] = f"{_text(score.group(1))} ({_text(score.group(2))})"
    details.update(found)
    description = _first(r'class="prod-descp">(.*?)</div>\s*<p class="PD_Read_more"', page)
    calories = [s for s in re.split(r"(?<=[.!?])\s+", description or "") if _CALORIES.search(s)]
    if calories:
        details["Calories (a sentence of the product description, not a Nutrition Facts panel)"] = (
            '"' + " ".join(calories) + '"')

    if raw is None:
        availability = f"Store stock and online stock could not be read: {index_error}"
    else:
        availability = (f"At store {STORE_ID}: {_stock(raw.get('stores_inventory'))}. "
                        f"Online: {_stock(raw.get('online_inventory'))}.")
        if str(raw.get("is_buyable")).lower() == "false":
            availability += " The site marks it not buyable."
    offer = Offer(price=_money(now), was_price=_money(was), store=STORE, availability=availability, notes=notes)
    return render_product(
        None, url=url, name=name, brand=unread if raw is None else raw.get("ec_brand"), size=size, upc=upc, offer=offer,
        description=description, details=details, source="LCBO",
    )


async def read_product(target: Target, *, deadline: float, browser_solver) -> dict | None:
    url = ORIGIN + target.path
    page = await _page(url, deadline=deadline, browser_solver=browser_solver)
    number = _first(r'itemprop="sku">(.*?)</div>', page)
    if number is None:
        if "catalog-product-view" in page:
            return {"error": f"LCBO's product page {url} carries no product number (layout changed?)"}
        return None
    if number != target.number:
        return {"error": f"LCBO answered product {number} for the address of product {target.number} ({url})"}
    found = _CONFIG.search(page)
    raw, index_error, unread_index = None, None, False
    try:
        data = await _index(
            _body(target.lang, aq=f"{_source(target.lang)} @permanentid=='{number}' @cp_browsing_category_deny<>0",
                  rows=1),
            deadline=deadline, referer=url, config=found.groups() if found else None,
        )
        if not data["results"]:
            index_error = f"the site's search index has no record of {number}"
        else:
            raw = _raw(data["results"][0])
    except SourceError as exc:
        index_error, unread_index = str(exc), True
        log(f"lcbo: index not read for {number}: {index_error}")
    if raw is not None and str(raw.get("permanentid")) != number:
        return {"error": f"LCBO's search index answered product {raw.get('permanentid')} for product {number}"}
    content = render_product_page(page, target, url, raw, index_error)
    return {"content": content, "partial": True} if unread_index else {"content": content}


def _row(result: dict) -> ListingRow:
    raw = _raw(result)
    link = result.get("clickUri")
    price, regular = raw.get("ec_final_price"), raw.get("ec_price")
    reduced = isinstance(price, (int, float)) and isinstance(regular, (int, float)) and regular > price
    volume, container = raw.get("lcbo_unit_volume"), raw.get("lcbo_selling_package_name")
    size = " ".join(filter(None, [f"{volume} ml" if volume else None, container])) or None
    if size and _NO_SIZE.match(size):
        size = None
    upc, code_note = _upc(raw)
    notes = [f"LCBO# {raw.get('permanentid', '-')}"]
    if raw.get("lcbo_alcohol_percent") is not None:
        notes.append(f"{raw['lcbo_alcohol_percent']:g}% alc/vol")
    offers = raw.get("lcbo_current_offer")
    if offers:
        notes.append("offer: " + ", ".join(str(o) for o in offers))
    if code_note:
        notes.append(code_note)
    return ListingRow(
        name=str(result.get("title") or "").strip() or "-",
        url=link if isinstance(link, str) and link.startswith(ORIGIN + "/") else None,
        price=_money(price), was_price=_money(regular) if reduced else None, size=size,
        brand=raw.get("ec_brand"), upc=upc,
        availability=(f"store: {_short_stock(raw.get('stores_inventory'))}, "
                      f"online: {_short_stock(raw.get('online_inventory'))}"),
        notes=notes,
    )


def _listing_url(target: Target, first: int) -> str:
    pairs = [("q", target.query)] if target.kind == "search" else []
    pairs.append(("first", str(first)))
    if target.sort != "relevancy":
        pairs.append(("sort", target.sort))
    return f"{ORIGIN}{target.path}#" + "&".join(f"{k}={quote(v, safe='')}" for k, v in pairs)


def _category_path(page: str) -> list[str]:
    """The breadcrumb names after Home, each word capitalised: the path the site's own page filters by."""
    crumbs = re.search(r'<div class="breadcrumbs">.*?<ul[^>]*>(.*?)</ul>', page, re.S)
    names = [_text(item) for item in re.findall(r"<li[^>]*>(.*?)</li>", crumbs.group(1), re.S)] if crumbs else []
    return [" ".join(w[:1].upper() + w[1:] for w in name.split()) for name in names[1:]]


async def read_listing(target: Target, *, deadline: float, browser_solver) -> dict | None:
    url = ORIGIN + target.path
    config, heading = None, target.query
    if target.kind == "search":
        source = f"@source=='Products{target.lang.upper()}' AND @enabled == 'true'"
        body = _body(target.lang, q=target.query, first=target.first, sort=target.sort,
                     cq=f"{source}(@ec_visibility==(3,4)) (@cp_browsing_category_deny <>0)")
        body.update(SEARCH_OPTIONS)
    else:
        page = await _page(url, deadline=deadline, browser_solver=browser_solver)
        if 'id="search-interface"' not in page:
            return None
        path, found = _category_path(page), _CONFIG.search(page)
        if not path or not found:
            return {"error": f"LCBO's category page {url} carries no category path or search key (layout changed?)"}
        config, heading = found.groups(), " > ".join(path)
        category = "|".join(path).replace("\\", "\\\\").replace("'", "\\'")
        body = _body(
            target.lang, hub="Web_Listing", first=target.first, sort=target.sort, cq=_source(target.lang),
            aq=f"@ec_category=='{category}' @ec_visibility==(2,4) @cp_browsing_category_deny<>0",
        )
    data = await _index(body, deadline=deadline, referer=url, config=config)
    total, results = data["totalCount"], data["results"]
    if not total:
        if target.kind == "search":
            return {"error": f"LCBO's search returned no products for {target.query!r}"}
        return {"error": f"LCBO's search index lists no products in {heading!r}, the category {url} names"}
    notes = list(target.notes)
    if target.sort != "relevancy":
        notes.insert(0, f"Sort applied: {SORTS[target.sort]} (by the price now, sale prices included).")
    else:
        notes.insert(0, "Rows are in the search index's own relevance order, which may differ from the page's.")
    notes.append("Store stock is that store's; online stock is the site's own figure.")
    next_first = target.first + PAGE_SIZE
    listing = Listing(
        title=f"LCBO {target.kind}: {heading}", kind=target.kind, source="LCBO (its Coveo search index)",
        store=STORE, rows=[_row(r) for r in results], total=total,
        page=target.first // PAGE_SIZE + 1 if target.first % PAGE_SIZE == 0 else None,
        page_size=PAGE_SIZE, first_row=target.first + 1,
        next_url=_listing_url(target, next_first) if results and next_first < total else None,
        notes=notes, query=target.query or None,
    )
    return {"content": render_listing(listing)}


async def handle(url: str, *, timeout: float = 30, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.problem:
        return {"error": target.problem}
    deadline = time.monotonic() + timeout
    read = read_product if target.kind == "product" else read_listing
    try:
        return await read(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(without_query(str(exc), target.query or None))
        return {"error": str(exc)}


register(SiteHandler("lcbo", HOSTS, matches, handle))
