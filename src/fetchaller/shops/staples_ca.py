"""Staples Canada (www.staples.ca): search and collection pages, read from the site's own Algolia app.

The pages are a Shopify theme behind a Cloudflare challenge that draw their products in the browser from
Algolia, with a public search key every page carries. That is what is read here, with no browser. Relevance
order goes through the site's Algolia "composition", its sorts through the replica indexes, both with the
filters the site's script adds for a visitor who is not signed in. Product pages take the ordinary HTML path.

Traps:

- ``inventory_available`` is true and ``inventory_quantity`` meaningless (negative on stocked items), so neither
  is read. Stock is ``fc`` (fulfilment centres; ``fc_id`` 0 is the supplier's drop-ship stock, as the site's script
  treats it) and ``store_inventory``, for all of Canada. A record without them has unknown stock, not none.
- ``named_tags`` carries only the card's two refusals: ``product_type`` "Retail Sku" is "Not sold online" and
  ``bopis_eligible`` other than "True" is "Not sold in stores". Their opposites are never stated.
- An all-digit search is a ``sku`` filter, then a plain search when no item has that number, as the site does.
- A search can redirect: a "Hard" related link first, then a rule's redirect address. A "Soft" link stops it.
- One record is one variant.
- The site's count moves by a few from page to page of the same search.
- An unknown collection and an empty one are both a count of 0.
- Prices are Canadian dollars (not Shopify's cents).
- Collection addresses page and sort with ``page`` and ``sortBy``; search addresses with ``indices[...]``.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, replace
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit

from .. import ratelimit
from ..food._base import SourceError, log
from ..food.listing import Listing, ListingRow, render_listing
from ..food.page import SiteHandler, register
from ..food.sites._http import Transport

HOSTS = ("www.staples.ca", "staples.ca")
ORIGIN = "https://www.staples.ca"
APP_ID = "H5YOVYKINU"
API_KEY = "4689de77d9aedbf48bf24a6da6cbebdd"
COMPOSITION = "comp1792435749145___shopify_products"
INDEX = "shopify_products"
SORTS = {
    INDEX: "Best Match",
    f"{INDEX}_price_asc": "Price: Low to High",
    f"{INDEX}_price_desc": "Price: High to Low",
    f"{INDEX}_ratings_desc": "Customer Rating",
    f"{INDEX}_best_sellers": "Best Sellers",
    f"{INDEX}_new_arrivals": "New Arrivals",
    f"{INDEX}_title_asc": "Name: A to Z",
}
PAGE_SIZE = 32
SITE_FILTERS = (
    'tags:"en_CA" AND NOT named_tags.channel_availability:"PCAM Only"'
    ' AND NOT "named_tags.dropship_vendor_program":"apple_for_education"'
)
STORE = "Staples Canada online prices in CAD, no postal code or store selected"

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Staples", limiter)

_COLLECTION = re.compile(r"^/collections/(?P<handle>[^/]+)/?$")
_COLLECTION_TAG = re.compile(r"^/collections/[^/]+/(?!products(?:/|$))[^/]+/?$")
_SEARCH = re.compile(r"^/search/?$")
_HANDLE = re.compile(r"[\w-]+")
_INK_FINDERS = ("ink-toner-finder", "chercheur-d-encre-et-de-toner")
_IGNORED = re.compile(r"^(?:utm_.*|mi_u|mi_ecmp|_kx|_pos|_sid|_ss|gclid|fbclid|srsltid)$")


@dataclass(frozen=True)
class Target:
    kind: str
    handle: str = ""
    query: str = ""
    page: int = 1
    sort: str = INDEX
    problem: str = ""
    notes: tuple[str, ...] = ()


def _site_context(key: str, value: str) -> bool:
    """A parameter the site's own script writes into every address, which changes nothing about the rows."""
    for prefix in (f"indices[{INDEX}][configure]", "configure"):
        if key.startswith(f"{prefix}[ruleContexts]") or (key == f"{prefix}[filters]" and value == 'tags:"en_CA"'):
            return True
    return key == "listId"


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    french = path.startswith("/fr/")
    if french:
        path = path[3:]
    search = bool(_SEARCH.match(path))
    collection = _COLLECTION.match(path)
    if collection and unquote(collection["handle"]).endswith((".json", ".atom")):
        return None
    tagged = _COLLECTION_TAG.match(path) and not path.endswith((".json", ".atom"))
    if not (search or collection or tagged):
        return None
    if french:
        english = f"{ORIGIN}{path}" + (f"?{parts.query}" if parts.query else "")
        return Target("unserved", problem=(
            "French /fr/ listing pages are not read (the French catalogue is not verified). "
            f"Fetch the English page: {english}"
        ))
    if tagged:
        return Target("unserved", problem=(
            "a tag-filtered collection path (/collections/<collection>/<tag>) is not read; "
            "fetch /collections/<collection>"
        ))

    query, pages, sorts, ignored = {}, {}, {}, []
    for key, value in pairs:
        if key in ("q", "query") and search:
            query[key] = " ".join(value.split())
        elif key in (f"indices[{INDEX}][page]", "page"):
            if value.isdecimal() and 0 < int(value) <= 10_000:
                pages[key] = int(value)
            else:
                ignored.append(f"{key}={value}")
        elif key in (f"indices[{INDEX}][sortBy]", "sortBy"):
            if value in SORTS:
                sorts[key] = value
            else:
                ignored.append(f"{key}={value}")
        elif not (_IGNORED.match(key) or _site_context(key, value)):
            ignored.append(key)
    own = (f"indices[{INDEX}][page]", f"indices[{INDEX}][sortBy]") if search else ("page", "sortBy")
    page = pages.get(own[0]) or next(iter(pages.values()), 1)
    sort = sorts.get(own[1]) or next(iter(sorts.values()), INDEX)
    notes = (f"Not applied from the URL: {', '.join(dict.fromkeys(ignored))}.",) if ignored else ()

    if search:
        words = query.get("q") or query.get("query")
        if not words:
            return Target("unserved", problem="a search needs words: /search?query=<words>")
        return Target("search", query=words, page=page, sort=sort, notes=notes)
    handle = unquote(collection["handle"])
    if handle.lower() in _INK_FINDERS:
        return Target("unserved", problem=(
            "the ink and toner finder is a form, not a product list; search for the printer or cartridge "
            f"instead: {ORIGIN}/search?query=<model>"
        ))
    if not _HANDLE.fullmatch(handle):
        return Target("unserved", problem=f"{handle!r} is not a collection handle")
    return Target("category", handle=handle, page=page, sort=sort, notes=notes)


def matches(url: str) -> bool:
    return parse_url(url) is not None


def page_url(target: Target, page: int) -> str:
    params = [("query", target.query)] if target.kind == "search" else []
    page_key, sort_key = ((f"indices[{INDEX}][page]", f"indices[{INDEX}][sortBy]") if target.kind == "search"
                          else ("page", "sortBy"))
    if page > 1:
        params.append((page_key, str(page)))
    if target.sort != INDEX:
        params.append((sort_key, target.sort))
    path = "/search" if target.kind == "search" else f"/collections/{quote(target.handle)}"
    qs = "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in params)
    return f"{ORIGIN}{path}" + (f"?{qs}" if qs else "")


def sku_filter(query: str) -> list[str]:
    """The site's item-number filter for an all-digit search, else nothing."""
    numbers = [n for n in re.split(r"[\s,]+", query) if n]
    return [f"sku:{n}" for n in numbers] if numbers and all(n.isdecimal() for n in numbers) else []


def request_params(target: Target, skus: list[str]) -> dict:
    contexts = ["logged-out", "en_CA"]
    filters = SITE_FILTERS
    if target.kind == "category":
        filters += f' AND collections:"{target.handle}"'
        contexts += ["collection", target.handle]
    params = {"query": "" if skus else target.query, "hitsPerPage": PAGE_SIZE, "page": target.page - 1,
              "filters": filters, "ruleContexts": contexts, "getRankingInfo": True}
    if skus:
        params["facetFilters"] = [skus]
    return params


async def _post(path: str, body: dict, *, deadline: float, referer: str):
    url = (f"https://{APP_ID.lower()}-dsn.algolia.net/1/{path}"
           f"?x-algolia-application-id={APP_ID}&x-algolia-api-key={API_KEY}")
    return await transport.request(
        "POST", url, deadline=deadline, where="Staples product search", referer=referer,
        headers={"Content-Type": "text/plain", "Origin": ORIGIN}, body=json.dumps(body, separators=(",", ":")),
    )


def _read_result(resp) -> dict:
    status = resp.status_code
    try:
        data = json.loads(resp.text or "")
    except ValueError:
        data = None
    if status != 200:
        said = data.get("message") if isinstance(data, dict) else None
        hint = ("; the site's public search key or app has changed and fetchaller needs updating"
                if status in (401, 403) else "")
        raise SourceError(f"Staples product search answered HTTP {status}"
                          f"{f' ({str(said)[:200]})' if said else ''}{hint}")
    results = data.get("results") if isinstance(data, dict) else None
    result = results[0] if isinstance(results, list) and results else data
    if not (isinstance(result, dict) and isinstance(result.get("hits"), list)
            and isinstance(result.get("nbHits"), int) and isinstance(result.get("nbPages"), int)):
        raise SourceError("Staples product search answered HTTP 200 without products and a count")
    return result


async def search_index(target: Target, *, deadline: float, skus: list[str]) -> tuple[dict, list[str]]:
    """The page's records, asked for the way the site asks, and any note on how that went."""
    params = request_params(target, skus)
    referer = page_url(target, target.page)
    notes: list[str] = []
    if target.sort == INDEX:
        resp = await _post(f"compositions/{COMPOSITION}/run", {"params": params}, deadline=deadline, referer=referer)
        if resp.status_code not in (400, 404):
            return _read_result(resp), notes
        notes.append(f"The site's ranking setup answered HTTP {resp.status_code}, so these come from its plain "
                     "product index (the site's script does the same): order and count may differ from the page's.")
    body = {**params, "queryType": "prefixAll", "removeWordsIfNoResults": "allOptional"}
    resp = await _post(f"indexes/{target.sort}/query", body, deadline=deadline, referer=referer)
    return _read_result(resp), notes


def _money(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return f"${value:,.2f}"


def _stock(hit: dict) -> str | None:
    """What the record's stock lists hold, "None in stock" only when both are there and empty of units."""
    centres, stores = hit.get("fc"), hit.get("store_inventory")
    held, unread = [], False
    if isinstance(centres, list):
        units = [(e.get("fc_id"), e.get("inv")) for e in centres if isinstance(e, dict)]
        unread = any(not isinstance(n, int) for _, n in units)
        stocked = {fc_id == 0 for fc_id, n in units if isinstance(n, int) and n > 0}
        held += [name for supplier, name in ((False, "warehouses"), (True, "supplier (drop-ship)"))
                 if supplier in stocked]
    if isinstance(stores, list):
        count = sum(1 for e in stores if isinstance(e, dict)
                    for n in e.values() if isinstance(n, int) and n > 0)
        if count:
            held.append(f"{count} store{'s' if count != 1 else ''}")
    if held:
        return f"In stock: {', '.join(held)}"
    if unread or not (isinstance(centres, list) and isinstance(stores, list)):
        return None
    return "None in stock"


def _availability(hit: dict, tags: dict) -> str | None:
    refused = []
    if tags.get("product_type") == "Retail Sku":
        refused.append("not sold online")
    if tags.get("bopis_eligible") not in (None, "True"):
        refused.append("not sold in stores")
    stock = _stock(hit)
    if not refused:
        return stock
    return "; ".join([stock or "stock -", *refused])


def _variant_values(title) -> str | None:
    if not isinstance(title, str) or title in ("", "Default Title"):
        return None
    return ", ".join(part.partition(":")[2] or part for part in title.split("|"))


def _sponsored(hit: dict) -> bool:
    extra = hit.get("_extra") if isinstance(hit.get("_extra"), dict) else {}
    ranking = hit.get("_rankingInfo")
    composed = ranking.get("composed") if isinstance(ranking, dict) else None
    injected = isinstance(composed, dict) and any(
        isinstance(v, dict) and v.get("injectedItemKey") for v in composed.values())
    return bool(extra.get("_injectedItemKey")) or str(extra.get("sponsored")).lower() == "true" or injected


def row(hit: dict) -> ListingRow:
    tags = hit.get("named_tags") if isinstance(hit.get("named_tags"), dict) else {}
    handle = hit.get("handle")
    url = f"{ORIGIN}/products/{quote(handle)}" if handle else None
    notes = []
    count = hit.get("variants_count")
    if isinstance(count, int) and count > 1:
        if url and str(hit.get("objectID") or "").isdecimal():
            url += f"?variant={hit['objectID']}"
        values = _variant_values(hit.get("variant_title"))
        notes.append(f"one of {count} variants{f': {values}' if values else ''}")
    if str(tags.get("clearance_sku")) == "1":
        notes.append("Clearance")
    price, compare = hit.get("price"), hit.get("compare_at_price")
    was = _money(compare) if _money(price) and _money(compare) and compare > price else None
    model = tags.get("model_num")
    return ListingRow(
        name=hit.get("title") or "-", url=url, price=_money(price), was_price=was,
        brand=tags.get("brand") or hit.get("vendor") or None, sku=str(hit.get("sku") or "") or None,
        availability=_availability(hit, tags), notes=notes, sponsored=_sponsored(hit),
        query_text=f"{hit.get('sku') or ''} {model or ''}",
    )


def _redirect(result: dict) -> str | None:
    """Where the site's script sends a search: its first related link with a text decides alone."""
    data = result.get("userData")
    entries = [e for e in (data if isinstance(data, list) else [data]) if isinstance(e, dict)]
    for entry in entries:
        for link in entry.get("relatedLinks") or []:
            if isinstance(link, dict) and link.get("redirectText"):
                hard = link.get("redirectType") in (None, "Hard")
                return str(link["url"]) if hard and link.get("url") else None
    for entry in entries:
        target = entry.get("redirect") or entry.get("redirect_url")
        if isinstance(target, str) and target.strip():
            return target.strip()
    content = result.get("renderingContent")
    redirect = content.get("redirect") if isinstance(content, dict) else None
    target = redirect.get("url") if isinstance(redirect, dict) else None
    return target if isinstance(target, str) and target else None


async def follow_redirect(target: Target, away: str, *, deadline: float) -> dict:
    there = parse_url(urljoin(ORIGIN, away))
    if there is None or there.kind != "category":
        return {"error": f"Staples' own search sends {target.query!r} to {away}, which is not a collection this "
                         "reads; nothing was read"}
    said = [f"Staples' search redirects {target.query!r} to {away}; these are that address's collection rows, not "
            "search results."]
    lost = [f"page {target.page}"] if target.page > 1 else []
    if target.sort != INDEX:
        lost.append(f"the sort {SORTS[target.sort]}")
    if lost:
        said.append(f"You asked for {' and '.join(lost)}: the redirect does not carry that, so this is page "
                    f"{there.page} in {SORTS[there.sort]} order.")
    unread = tuple(n.replace("from the URL", "from the redirect's address") for n in there.notes)
    there = replace(there, notes=(*unread, *target.notes))
    return await read_listing(there, deadline=deadline, lead=tuple(said))


async def read_listing(target: Target, *, deadline: float, lead: tuple[str, ...] = ()) -> dict:
    skus = sku_filter(target.query) if target.kind == "search" else []
    result, notes = await search_index(target, deadline=deadline, skus=skus)
    if skus and result["nbHits"] == 0:
        result, notes = await search_index(target, deadline=deadline, skus=[])
        notes.append("No item has that number as its SKU, so these are the results of a text search.")
    elif skus:
        notes.append("An all-digit search is matched as item numbers (SKUs), as the site does.")
    if target.kind == "search" and (away := _redirect(result)):
        return await follow_redirect(target, away, deadline=deadline)

    hits, total, pages = result["hits"], result["nbHits"], result["nbPages"]
    name = f"search for {target.query!r}" if target.kind == "search" else f"collection {target.handle!r}"
    if target.kind == "category" and total == 0:
        return {"error": f"Staples' product index, which its collection pages are drawn from, holds nothing under "
                         f"{name}: the handle is unknown or misspelled, or the collection has no products"}
    if total and not hits:
        return {"error": f"Staples' {name} has no page {target.page}: the site counts {total} results on "
                         f"{pages} pages"}

    rows = [row(h) for h in hits if isinstance(h, dict)]
    head = [*lead, f"Sorted by {SORTS[target.sort]}.", *notes]
    if result.get("exhaustiveNbHits") is False:
        head.append("The total is the search engine's estimate.")
    if total:
        head += [
            "Stock is the search index's, for all of Canada and not for an address or store: a store count is how "
            "many stores hold at least one. Delivery and pickup at a postal code are not read, and \"-\" or "
            "\"stock -\" means the record gives no stock.",
            "Staples names no seller in this data.",
            "The count can move by a few from one page to the next.",
        ]
    else:
        head.append("Staples' search returns nothing for these words.")
    reachable = pages * PAGE_SIZE
    listing = Listing(
        title=f"Staples {'search: ' + target.query if target.kind == 'search' else 'collection: ' + target.handle}",
        kind=target.kind, source=f"Staples Canada (Algolia app {APP_ID}, index {target.sort})", store=STORE,
        rows=rows, total=total, page=target.page, page_size=PAGE_SIZE,
        next_url=page_url(target, target.page + 1) if target.page < pages else None,
        unreachable_reason=f"its search serves only the first {reachable}" if total > reachable else None,
        notes=[*head, *target.notes], query=target.query or None, shop=True, query_fields=("sku", "model_num"),
        price_order=found[1] if (found := re.search(r"_price_(asc|desc)$", target.sort)) else None,
    )
    return {"content": render_listing(listing)}


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.kind == "unserved":
        return {"error": f"Staples: {target.problem}"}
    try:
        return await read_listing(target, deadline=time.monotonic() + timeout)
    except SourceError as exc:
        log(f"staples.ca {target.kind}: {exc}")
        return {"error": str(exc)}


register(SiteHandler("staples_ca", frozenset(HOSTS), matches, handle))
