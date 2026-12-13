"""Dollarama: category, search and product pages of its store at shop.dollarama.com.

shop.dollarama.com is Dollarama's own storefront (the Shop button on its landing page), a
DoorDash white-label storefront for one store at a time: ``/convenience/store/<id>/...``. Measured
2026-12-07 with plain wafer, no challenge:

- **Category** ``/convenience/store/<id>/category/<slug>[/sub-category/<slug>]`` and **search**
  ``/convenience/store/<id>/search/<query>``: a cold GET of the page gives the session's cookies and
  names the store (``<title>``); rows come from ``POST /graphql/categorySearch`` and
  ``POST /graphql/convenienceSearchQuery``, paged by the answer's ``pageInfo.cursor`` (category 50
  rows, search 30). The cursor is opaque and carries its row offset. The queries here are the page's
  own operations cut to the fields read; the page's full documents are 21 KB.
- **Product** ``<category or search page>?product_id=<item id>`` (``/item/<id>/store/<id>`` is not a page
  the site serves: it answers 404 and is left to the generic path):
  ``POST /unified-gateway/retail/v1/pdp`` with the store and item id and ``dd-ids`` taken from the
  session's ``dd_device_id``/``dd_session_id`` cookies. ``item_msid`` is the full barcode with its
  check digit, only without its leading zeros (73 rows of one category read 2026-12-07: none flagged invalid once padded).

Traps, each of which fails by rendering something plausible:

- A category id that is not in the store's nav (``pantry-9``) answers the *page* 200 with a
  collections layout and no feed; the GraphQL answers "category / subcategory not found". Reported.
- Search RANKS, it does not filter: a query with many matches (or none: nonsense included) answers
  ``totalCount`` 500 with a next page, one with few answers its real count ("peanut butter": 18), and
  rows past the real matches are unrelated products. 500 is a cap; the listing marks rows whose name and
  brand carry none of the query's words (plural or singular).
- ``totalItemCount`` on a cursor page is not always the category's total: the last page of a category
  reports only its own row count. A last page's total is the rows walked.
- The URL's language prefix (``/fr-CA/``) is sent as ``accept-language`` and the answer is French.
- Store, price and stock are the store in the URL's. With none, the site picks one by IP.

Dollarama's own www shop pages (``www.dollarama.com/en-ca/category|search|product/...``) are retired:
they answer 404, or 301 to the home page, which the generic path would render as though it were the
result. Those URL shapes are asked once, never followed, and answer with an error naming the shop host.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import MACROS, FoodRecord, Nutrient, label_is_complete
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import SiteCode, site_code
from ..words import has_query_word, query_words
from ._http import Transport

SHOP_HOST = "shop.dollarama.com"
SHOP = f"https://{SHOP_HOST}"
WWW_ORIGIN = "https://www.dollarama.com"
WWW_HOSTS = ("www.dollarama.com", "dollarama.com")
PAGE_TIMEOUT = 30
MAX_PAGE_SIZE = 8 * 1024 * 1024  # a shop page runs to ~3.4 MB
WARM_SECONDS = 300.0  # how long the cookies from a page GET are trusted for the POSTs
CATEGORY_LIMIT = 50
SEARCH_LIMIT = 30
SEARCH_CAP = 500  # every search answers this count, relevant or not

# 2s: a walk through fetch must fit its default timeout.
limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
www_limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
# A bare 403 is the site refusing the session: retried once through the solver like a challenge, except on a
# POST riding on cookies from an earlier page GET, where it means those cookies went stale (see ``_send``).
transport = Transport("Dollarama", limiter, timeout=PAGE_TIMEOUT, max_size=MAX_PAGE_SIZE, challenge_statuses=(403,),
                      on_close=lambda: _warm_until.clear())  # the cookies a page GET set go with the session
www_transport = Transport("Dollarama (www)", www_limiter, timeout=PAGE_TIMEOUT, max_size=MAX_PAGE_SIZE,
                          challenge_statuses=(403,))

_LANG = r"(?P<lang>/[a-z]{2}(?:-[A-Za-z]{2})?)?"  # the site's own optional language prefix, e.g. /fr-CA
_STORE = _LANG + r"/convenience/store/(?P<store>\d+)"
_CATEGORY = re.compile(_STORE + r"/category/(?P<cat>[^/]+)(?:/sub-category/(?P<sub>[^/]+))?/?$")
_SEARCH = re.compile(_STORE + r"/search/(?P<q>[^/]+)/?$")
_COLLECTION = re.compile(_STORE + r"/collection/[^/]+/?$")
_STORE_HOME = re.compile(_STORE + r"/?$")
_WWW_SHOP_PATH = re.compile(
    r"^/(?:en|fr)-ca/(?:category|categorie|categories|search|rechercher?|recherche|product|produit|p)(?:/|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Target:
    kind: str  # "category" | "search" | "product" | "unserved"
    store: str = ""
    category: str | None = None
    sub: str | None = None
    query: str | None = None
    item: str | None = None
    cursor: str = ""
    path: str = ""  # the page's path, which is also where product rows link
    lang: str = "en-CA"  # the URL's language prefix, as accept-language
    problem: str | None = None


def _language(prefix: str | None) -> str:
    """accept-language for the URL's language prefix (/fr-CA, /fr); none is the site's English."""
    code = (prefix or "").strip("/")
    if not code:
        return "en-CA"
    return code if "-" in code else f"{code}-CA"


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() != SHOP_HOST:
        return None
    path = parts.path or "/"
    if path == "/":
        return Target("root", path=path)
    cursor = (qs.get("cursor") or [""])[0]
    item = next((v for v in qs.get("product_id", []) if v), None)
    if item is not None and not item.isdecimal():
        return Target("unserved", problem=f"Dollarama's product_id must be digits, not {item!r}")
    if found := _CATEGORY.match(path):
        lang = _language(found["lang"])
        if item:
            return Target("product", store=found["store"], item=item, path=path, lang=lang)
        return Target(
            "category", store=found["store"], category=unquote(found["cat"]),
            sub=unquote(found["sub"]) if found["sub"] else None, cursor=cursor, path=path, lang=lang,
        )
    if found := _SEARCH.match(path):
        lang = _language(found["lang"])
        if item:
            return Target("product", store=found["store"], item=item, path=path, lang=lang)
        return Target("search", store=found["store"], query=unquote(found["q"]), cursor=cursor, path=path, lang=lang)
    if _COLLECTION.match(path):
        return Target(
            "unserved", path=path,
            problem=(
                "Dollarama collection pages are not read (they are curated shelves with no product feed of their "
                f"own). Use a category page: {SHOP}/convenience/store/<store id>/category/<slug>"
            ),
        )
    if _STORE_HOME.match(path):
        return Target(
            "unserved", path=path,
            problem=(
                "A Dollarama store's home page is a set of shelves, not a product list. Use a category page "
                f"({SHOP}/convenience/store/<store id>/category/<slug>, e.g. snacks-758) or a search page "
                f"({SHOP}/convenience/store/<store id>/search/<query>)"
            ),
        )
    return None


def _is_www_shop(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and (parts.hostname or "").lower() in WWW_HOSTS
        and bool(_WWW_SHOP_PATH.match(parts.path or "/"))
    )


def matches(url: str) -> bool:
    return parse_url(url) is not None or _is_www_shop(url)


# ---------------------------------------------------------------- transport

_warm_until: dict[object, float] = {}
_store_names: dict[str, str] = {}



def _dd_ids(session, url: str) -> dict[str, str]:
    """The ``dd-ids`` header the pdp call carries, from the sending session's own DoorDash cookies."""
    device = session.get_cookie("dd_device_id", url)
    sess = session.get_cookie("dd_session_id", url)
    if device and sess:
        return {"dd-ids": json.dumps({"dd_device_id": device, "dd_session_id": sess}, separators=(",", ":"))}
    return {}


async def _send(
    method: str, url: str, *, deadline: float, browser_solver, where: str, www: bool = False,
    headers: dict | None = None, json_body: dict | None = None, dd_ids: bool = False, stale_retry: bool = False,
):
    """One paced request: (status, response). SourceError for a hold, timeout, challenge or wafer error.
    ``stale_retry``: the request rides on cookies trusted from an earlier page GET, so a bare 403 (no
    challenge named) is the stale session: returned for the caller to warm again, not taken as a block."""
    resp = await (www_transport if www else transport).request(
        method, url, deadline=deadline, browser_solver=browser_solver, where=where, headers=headers,
        json=json_body, headers_for=_dd_ids if dd_ids else None, challenge_statuses=() if stale_retry else None,
    )
    return resp.status_code, resp


def _store_from_title(html: str) -> str | None:
    found = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.IGNORECASE | re.DOTALL)
    title = re.sub(r"\s+", " ", found.group(1)).strip() if found else ""
    return title if title.lower().startswith("dollarama") else None


class _StaleError(Exception):
    """A POST made on cookies trusted from an earlier page GET was refused: warm again and retry once."""


async def _warm(target: Target, page_url: str, *, deadline: float, browser_solver, force: bool = False) -> bool:
    """GET the store's page once in a while: it sets the session's cookies and names the store.
    True when a GET was made."""
    key = browser_solver
    if not force and _warm_until.get(key, 0.0) > time.monotonic() and target.store in _store_names:
        return False
    status, resp = await _send("GET", page_url, deadline=deadline, browser_solver=browser_solver, where="Dollarama page")
    if status == 404:
        raise SourceError(f"Dollarama has no page at {page_url} (HTTP 404)")
    if status != 200:
        raise SourceError(f"Dollarama page answered HTTP {status}")
    name = _store_from_title(resp.text)
    if name is None:
        raise SourceError(f"Dollarama's page for store {target.store} did not name a store: it is not the store page that was asked for")
    _store_names[target.store] = name
    _warm_until[key] = time.monotonic() + WARM_SECONDS
    return True


def _store_line(store: str) -> str:
    name = _store_names.get(store)
    return f"{name} (store {store})" if name else f"store {store}"


# ---------------------------------------------------------------- GraphQL

_CATEGORY_QUERY = """query categorySearch($storeId: ID!, $categoryId: ID!, $subCategoryId: ID, $limit: Int, $cursor: String, $filterKeysList: [String!], $sortBysList: [RetailSortByOption!]!, $filterQuery: String) {
  retailStoreCategoryFeed(storeId: $storeId, l1CategoryId: $categoryId, l2CategoryId: $subCategoryId, limit: $limit, cursor: $cursor, filterKeysList: $filterKeysList, sortBysList: $sortBysList, filterQuery: $filterQuery) {
    id categoryId urlSlug name totalItemCount
    l2Categories { subCategoryId urlSlug name }
    pageInfo { hasNextPage cursor }
    legoRetailItems { id custom }
  }
}"""
_SEARCH_QUERY = """query convenienceSearchQuery($input: RetailSearchInput!) {
  retailSearch(input: $input) {
    query
    searchSummary { searchedForKeyword suggestedSearchKeyword totalCount }
    pageInfo { hasNextPage cursor }
    legoRetailItems { id custom }
  }
}"""


def _gql_headers(referer: str, lang: str = "en-CA") -> dict[str, str]:
    return {
        "accept-language": lang,
        "content-type": "application/json",
        "accept": "*/*",
        "origin": SHOP,
        "x-experience-id": "storefront",
        "x-channel-id": "marketplace",
        "apollographql-client-name": "@doordash/app-consumer-production-ssr-client",
        "apollographql-client-version": "3.0",
        "referer": referer,
    }


def _category_body(target: Target) -> dict:
    return {
        "operationName": "categorySearch",
        "variables": {
            "storeId": target.store, "categoryId": target.category, "subCategoryId": target.sub,
            "sortBysList": ["UNSPECIFIED"], "cursor": target.cursor, "limit": CATEGORY_LIMIT,
            "filterQuery": "", "filterKeysList": [],
        },
        "query": _CATEGORY_QUERY,
    }


def _search_body(target: Target) -> dict:
    return {
        "operationName": "convenienceSearchQuery",
        "variables": {"input": {
            "query": target.query, "storeId": target.store, "disableSpellCheck": False, "limit": SEARCH_LIMIT,
            "origin": "RETAIL_SEARCH", "filterQuery": "", "cursor": target.cursor,
        }},
        "query": _SEARCH_QUERY,
    }


def _page_url(target: Target) -> str:
    return f"{SHOP}{target.path}"


# ---------------------------------------------------------------- shared pieces


def _text(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _amount(price) -> tuple[str | None, str]:
    """("3.50", currency) from the site's minor-unit price, scaled by the price's own decimal places."""
    currency = (_text(price.get("currency")) if isinstance(price, dict) else None) or "CAD"
    if not isinstance(price, dict):
        return None, currency
    amount, places = price.get("unit_amount"), price.get("decimal_places", 2)
    if isinstance(amount, bool) or not isinstance(amount, int | str) or not isinstance(places, int):
        return None, currency
    try:
        value = Decimal(amount) / (Decimal(10) ** places)
    except (InvalidOperation, ValueError):
        return None, currency
    return f"{value:.{places}f}", currency


def _money(price) -> str | None:
    """"$3.50" for a CAD price, "3.50 USD" for any other: a listing row has no currency column."""
    text, currency = _amount(price)
    if text is None:
        return None
    return f"${text}" if currency == "CAD" else f"{text} {currency}"


_SIZE = re.compile(r"\(([^()]*\d[^()]*)\)\s*$")


def _size(name: str | None) -> str | None:
    found = _SIZE.search(name or "")
    return found.group(1).strip() if found else None


def _barcode(msid: str | None) -> tuple[SiteCode | None, str | None]:
    """item_msid is the barcode with its check digit but without leading zeros: (code, note). The code is
    None for a PLU, a store-assigned code or one failing its check digit, and the note says which."""
    if not msid:
        return None, None
    code = site_code(msid)
    if code.upc is None:
        return None, f"item code {msid}: {code.note or 'not a barcode'}"
    return code, None


def _badge_text(entries) -> str | None:
    texts = []
    for entry in entries if isinstance(entries, list) else []:
        text = _text(entry.get("badgeText")) if isinstance(entry, dict) else None
        if text and text not in texts:
            texts.append(text)
    return ", ".join(texts) or None


def _card(entry) -> dict:
    """A legoRetailItems card's data: ``custom`` is JSON text."""
    custom = entry.get("custom") if isinstance(entry, dict) else None
    try:
        data = json.loads(custom) if isinstance(custom, str) else custom
    except ValueError:
        raise SourceError("Dollarama answered a product card that is not JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("item_data"), dict):
        raise SourceError("Dollarama answered a product card without item data")
    return data


def listing_row(card: dict, target: Target) -> ListingRow:
    data, logging = card["item_data"], card.get("logging") if isinstance(card.get("logging"), dict) else {}
    item_id = _text(data.get("item_id"))
    name = _text(data.get("item_name")) or "-"
    barcode, note = _barcode(_text(data.get("item_msid")))
    notes: list[str] = []
    if note:
        notes.append(note.rstrip("."))
    if logging.get("has_strike_through_price"):
        notes.append("the site marks a struck-through price; the listing data gives no was-price")
    if data.get("has_conditional_loyalty_pricing"):
        notes.append("the site marks conditional loyalty pricing")
    price_info = card.get("price_name_info") if isinstance(card.get("price_name_info"), dict) else {}
    unit = _text(((price_info.get("default") or {}).get("base") or {}).get("unit")) if price_info else None
    link = f"{SHOP}{target.path}?product_id={item_id}" if item_id else None
    return ListingRow(
        name=name,
        url=link,
        price=_money(data.get("price")),
        unit_price=unit,
        size=_size(name),
        upc=barcode.upc if barcode is not None else None,
        sponsored=bool(logging.get("is_boosted")),
        availability=_badge_text(logging.get("badge_entries")),
        notes=notes,
    )


def _offset(cursor: str) -> int | None:
    """The row offset the opaque cursor carries (None when it does not decode)."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode()))
        offset = value.get("offset") if isinstance(value, dict) else None
    except (ValueError, TypeError):
        return None
    return offset if isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0 else None


def _next_url(target: Target, cursor: str) -> str:
    return f"{SHOP}{target.path}?cursor={quote(cursor, safe='')}"


async def _graphql(
    target: Target, operation: str, body: dict, *, deadline: float, browser_solver, where: str, warmed: bool
) -> dict:
    url = f"{SHOP}/graphql/{operation}?operation={operation}"
    page = _page_url(target)
    headers = _gql_headers(page, target.lang)
    status, resp = await _send(
        "POST", url, deadline=deadline, browser_solver=browser_solver, where=where,
        headers=headers, json_body=body, stale_retry=warmed is False,
    )
    if status != 200:
        if warmed is False:
            raise _StaleError
        raise SourceError(f"{where} answered HTTP {status}")
    try:
        return resp.json()
    except ValueError:
        raise SourceError(f"{where} answered HTTP 200 with something that is not JSON") from None


def _gql_error(answer: dict, field: str, target: Target) -> str | None:
    errors = answer.get("errors") if isinstance(answer, dict) else None
    if errors:
        message = _text(errors[0].get("message")) if isinstance(errors[0], dict) else None
        if message and "not found" in message.lower() and target.kind == "search":
            return f"Dollarama's search at store {target.store} answered: {message}"
        if message and "not found" in message.lower():
            what = f"category {target.category}" + (f" / sub-category {target.sub}" if target.sub else "")
            return (
                f"Dollarama's store {target.store} has no {what} ({message}). Take the slug from a category link "
                "in the store's navigation: an unknown slug still loads a page, with no products on it"
            )
        return f"Dollarama's {field} answered an error: {message or 'unspecified'}"
    return None


# ---------------------------------------------------------------- listings


def _subcategory_note(feed: dict, target: Target) -> str | None:
    subs = [s for s in feed.get("l2Categories") or [] if isinstance(s, dict) and _text(s.get("urlSlug"))]
    if not subs:
        return None
    base = f"{SHOP}/convenience/store/{target.store}/category/{target.category}"
    shown = "; ".join(f"{_text(s.get('name')) or s['urlSlug']}: {base}/sub-category/{quote(s['urlSlug'], safe='')}" for s in subs)
    return f"Sub-categories: {shown}"


async def read_listing(target: Target, *, deadline: float, browser_solver) -> dict:
    page = _page_url(target)
    warmed = await _warm(target, page, deadline=deadline, browser_solver=browser_solver)
    is_search = target.kind == "search"
    operation = "convenienceSearchQuery" if is_search else "categorySearch"
    body = _search_body(target) if is_search else _category_body(target)
    where = "Dollarama search" if is_search else "Dollarama category"
    try:
        answer = await _graphql(
            target, operation, body, deadline=deadline, browser_solver=browser_solver, where=where, warmed=warmed,
        )
    except _StaleError:
        await _warm(target, page, deadline=deadline, browser_solver=browser_solver, force=True)
        answer = await _graphql(
            target, operation, body, deadline=deadline, browser_solver=browser_solver, where=where, warmed=True,
        )
    field = "retailSearch" if is_search else "retailStoreCategoryFeed"
    if problem := _gql_error(answer, field, target):
        return {"error": problem}
    feed = (answer.get("data") or {}).get(field) if isinstance(answer, dict) else None
    if not isinstance(feed, dict) or not isinstance(feed.get("legoRetailItems"), list):
        return {"error": f"Dollarama's {field} answered without a product list"}
    page_info = feed.get("pageInfo") if isinstance(feed.get("pageInfo"), dict) else {}
    next_cursor = _text(page_info.get("cursor")) if page_info.get("hasNextPage") else None
    if is_search:
        summary = feed.get("searchSummary") if isinstance(feed.get("searchSummary"), dict) else {}
        total = summary.get("totalCount")
    else:
        summary = {}
        total = feed.get("totalItemCount")
    if not isinstance(total, int) or isinstance(total, bool):
        return {"error": f"Dollarama's {field} answered without a product count"}
    subs = [s for s in feed.get("l2Categories") or [] if isinstance(s, dict) and _text(s.get("urlSlug"))]
    if target.sub and subs and all(s["urlSlug"] != target.sub for s in subs):
        valid = ", ".join(s["urlSlug"] for s in subs)
        return {"error": (
            f"Dollarama's category {target.category} at store {target.store} has no sub-category {target.sub}. "
            f"Its sub-categories: {valid}"
        )}
    cards = [_card(entry) for entry in feed["legoRetailItems"]]
    store = _store_line(target.store)
    if not cards:
        if total > 0:
            return {"error": f"Dollarama counts {total} products at {store} but returned none for this page"}
        if not is_search:
            return {"error": f"Dollarama lists no products for category {target.category} at {store}"}
    offset = _offset(target.cursor) if target.cursor else 0
    total_note = None
    if target.cursor:
        # On a cursor page the site's count is not the whole list's: the last page reports only its own rows.
        if offset is None:
            total, total_note = None, "The site's count is left out: this page's cursor does not say where it starts."
        elif not next_cursor:
            if total != offset + len(cards):
                total_note = (
                    f"The site's count on this last page ({total}) covers only its own rows; the total is the "
                    f"{offset + len(cards)} rows walked."
                )
            total = offset + len(cards)
        elif offset + len(cards) > total:
            total = None
            total_note = "The site's count on this page covers only the rows that remain, so no total is shown."
    words = query_words(target.query or "") if is_search else []
    rows = [listing_row(card, target) for card in cards]
    notes: list[str] = []
    title = _text(feed.get("name")) if not is_search else None
    if is_search:
        title = f'Search: "{target.query}"'
        suggested = _text(summary.get("suggestedSearchKeyword"))
        if suggested and suggested.casefold() != (target.query or "").casefold():
            notes.append(f'The site searched for "{suggested}" instead of "{target.query}".')
        cap = (
            f" A count of {SEARCH_CAP} is a cap, not a number of matches." if total is not None and total >= SEARCH_CAP else ""
        )
        notes.append(f"The site pads a search with other products after the real matches.{cap}")
        if rows and words and not any(has_query_word(words, f"{r.name} {r.brand or ''}") for r in rows):
            # Where on the walk a page with no match sits says what it is (the marks themselves are the listing's).
            notes.append("This is the first page, so the query most likely matches nothing in the store; the rows "
                         "are the site's filler." if offset == 0 else "These rows are past the matches.")
    else:
        title = title or target.category or "Dollarama category"
        if target.sub:
            match = next((s for s in feed.get("l2Categories") or [] if isinstance(s, dict) and s.get("urlSlug") == target.sub), None)
            title = f"{title} > {(match or {}).get('name') or target.sub}"
        if sub_note := _subcategory_note(feed, target):
            if not target.sub:
                notes.append(sub_note)
    if total_note:
        notes.append(total_note)
    if offset is None:
        notes.append("Row numbers are not shown: this page's cursor does not say where it starts.")
    limit = SEARCH_LIMIT if is_search else CATEGORY_LIMIT
    floor = is_search and total is not None and total >= SEARCH_CAP and next_cursor is not None
    listing = Listing(
        title=title or "Dollarama",
        kind="search" if is_search else "category",
        source="Dollarama (shop.dollarama.com)",
        store=store,
        rows=rows,
        total=total,
        page=(offset // limit + 1) if offset is not None else None,
        page_size=None if offset is None else limit,
        first_row=None if offset is None else offset + 1,
        next_url=_next_url(target, next_cursor) if next_cursor else None,
        notes=notes,
        total_is_floor=floor,
        query=target.query if is_search else None,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- product


class PageError(Exception):
    """The store has no such item: reported as the answer."""


def _parse_amount(text) -> tuple[float | None, str, str | None]:
    """(amount, unit, unparsed) of a label value like "8g", "150", "210 mg", "<1g"."""
    raw = _text(text)
    if raw is None:
        return None, "", None
    found = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?)\s*([A-Za-zµμ%]*)", raw)
    if not found:
        return None, "", raw
    return float(found.group(1).replace(",", ".")), found.group(2).replace("μ", "µ"), None


def _percent(text) -> float | None:
    raw = _text(text)
    found = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?)\s*%", raw or "")
    return float(found.group(1).replace(",", ".")) if found else None


_MACRO_NAMES = {
    "total fat": "Fat", "total carbohydrate": "Carbohydrate", "protein": "Protein",
    "lipides": "Fat", "glucides": "Carbohydrate", "protéines": "Protein", "proteines": "Protein",
}
# section headers, English and French (the language follows the URL's prefix)
_DETAILS, _INGREDIENTS = ("details", "détails"), ("ingredients", "ingrédients")
_NUTRITION = ("nutrition", "valeur nutritive", "valeurs nutritives", "valeur nutritionnelle")
_TAGS = ("dietary tags", "étiquettes alimentaires")
_CONTAINS = ("contains", "may contain", "contient", "peut contenir")


def _flatten(rows, out: list, notes: list[str]) -> None:
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not _text(row.get("label")):
            continue
        label = row["label"].strip()
        amount, unit, unparsed = _parse_amount(row.get("total"))
        if unparsed:
            notes.append(f"{label}: {unparsed} (as given)")
        out.append((label, amount, unit, _percent(row.get("pct_daily_value"))))
        _flatten(row.get("subcategories"), out, notes)


def label_from_nutrition(info: dict, *, name: str, brand: str | None, size: str | None, barcode: SiteCode | None,
                         item_id: str, ingredients: str | None, allergens: str | None) -> FoodRecord:
    rows: list = []
    notes: list[str] = []
    _flatten(info.get("nutrients"), rows, notes)
    calories = next((a for (n, a, _u, _p) in rows if n.casefold() == "calories"), None)
    nutrients = [
        Nutrient(_MACRO_NAMES.get(n.casefold(), n), a, u, p) for (n, a, u, p) in rows if n.casefold() != "calories"
    ]
    for macro in MACROS:
        if macro not in {n.name for n in nutrients}:
            nutrients.append(Nutrient(macro, None, "", None))
    serving = _text(info.get("serving_size"))
    grams = re.search(r"\(\s*([0-9]+(?:\.[0-9]+)?)\s*g\s*\)", serving or "") or re.fullmatch(
        r"\s*([0-9]+(?:\.[0-9]+)?)\s*g\s*", serving or ""
    )
    per_container = _text(info.get("servings_per_container"))
    if per_container:
        notes.append(f"Servings per container: {per_container}")
    disclaimer = _text(info.get("disclaimer"))
    if disclaimer:
        notes.append(disclaimer.split(". ")[0].rstrip(".") + " (Dollarama's own disclaimer).")
    return FoodRecord(
        upc=(barcode.upc or "") if barcode else "",
        gtin14=(barcode.gtin14 or "") if barcode else "",
        name=name,
        brand=brand,
        size=size,
        serving_size=serving,
        serving_grams=float(grams.group(1)) if grams else None,
        calories=calories,
        nutrients=nutrients,
        ingredients=ingredients,
        allergens_text=allergens,
        source="Dollarama",
        source_ids={"sku": item_id},
        fetched_via="shop.dollarama.com unified-gateway pdp",
        label_complete=label_is_complete(serving, calories, nutrients),
        notes=notes,
    )


def _section_text(content: dict) -> tuple[str | None, str | None]:
    """(markdown, unknown type) of one section body."""
    kind = content.get("_type")
    if kind == "plain_text":
        return _text(content.get("text")), None
    if kind == "markdown_text":
        return _text(content.get("markdown_text")), None
    if kind == "table":
        lines = [f"- **{_text(e.get('key')) or '-'}:** {_text(e.get('value')) or '-'}" for e in content.get("entries") or []
                 if isinstance(e, dict)]
        return "\n".join(lines) or None, None
    return None, str(kind)


def _components(product_page: dict) -> tuple[str | None, list[tuple[str, dict]]]:
    brand = None
    sections: list[tuple[str, dict]] = []
    for comp in product_page.get("components") or []:
        value = comp.get("value") if isinstance(comp, dict) else None
        if not isinstance(value, dict):
            continue
        if value.get("_type") == "brand":
            brand = brand or _text(value.get("display_name"))
        elif value.get("_type") == "collapsible_sections":
            for section in value.get("sections") or []:
                header = _text(section.get("header")) if isinstance(section, dict) else None
                for body in (section.get("section_body_item") or []) if isinstance(section, dict) else []:
                    content = body.get("content") if isinstance(body, dict) else None
                    if header and isinstance(content, dict):
                        sections.append((header, content))
    return brand, sections


def render_product_page(answer: dict, target: Target, url: str) -> str:
    pages = answer.get("product_page") if isinstance(answer, dict) else None
    page = pages[0] if isinstance(pages, list) and pages and isinstance(pages[0], dict) else None
    product = page.get("product") if page else None
    if not isinstance(product, dict):
        raise SourceError("Dollarama's product answer has no product")
    item_id = _text(product.get("id"))
    if item_id != target.item:
        raise SourceError(f"Dollarama answered for item {item_id!r}, not the requested {target.item}")
    name = _text(product.get("name")) or "-"
    brand, sections = _components(page)
    barcode, barcode_note = _barcode(_text(product.get("item_msid")))
    size = _size(name)

    description = ingredients = allergens = None
    nutrition: dict | None = None
    extra: dict[str, str] = {}
    unknown: list[str] = []
    for header, content in sections:
        kind = content.get("_type")
        if kind == "nutrition_content":
            info = content.get("nutrition_info")
            if isinstance(info, dict) and header.casefold().startswith(_NUTRITION):
                nutrition = info
                continue
        body, odd = _section_text(content)
        if odd:
            unknown.append(f"{header} ({odd})")
            continue
        if body is None:
            continue
        key = header.casefold()
        if key in _DETAILS:
            description = body
        elif key in _INGREDIENTS:
            ingredients = body
        else:
            extra[header] = body
            if key in _TAGS:
                tags = [t.strip() for t in body.split(",") if t.strip().casefold().startswith(_CONTAINS)]
                allergens = ", ".join(tags) or None
    if unknown:
        extra["Not shown"] = "The page has sections this client does not read: " + "; ".join(unknown)

    prices, raw_prices = {}, {}
    for entry in product.get("price_list") or []:
        if isinstance(entry, dict) and _text(entry.get("price_type")):
            prices.setdefault(entry["price_type"], _money(entry.get("price")))
            raw_prices.setdefault(entry["price_type"], entry.get("price"))
    lead = next((k for k in ("PRICE_TYPE_PRICE", "PRICE_TYPE_IN_FEED_PRICE", "PRICE_TYPE_ATC_PRICE") if prices.get(k)), None)
    # The Offer carries the currency; the price is the bare figure, "$" only for CAD.
    amount, currency = _amount(raw_prices.get(lead)) if lead else (None, "CAD")
    price = (f"${amount}" if currency == "CAD" else amount) if amount else None
    notes = []
    known = {"PRICE_TYPE_PRICE", "PRICE_TYPE_IN_FEED_PRICE", "PRICE_TYPE_ATC_PRICE"}
    for kind, value in prices.items():
        if kind not in known and value:
            notes.append(f"Other price on the page ({kind.removeprefix('PRICE_TYPE_').replace('_', ' ').lower()}): {value}")
    distinct = {v for k, v in prices.items() if k in known and v}
    if len(distinct) > 1:
        notes.append("The page's price entries disagree: " + ", ".join(f"{k.removeprefix('PRICE_TYPE_').lower()} {v}" for k, v in prices.items() if v))
    if _text(product.get("estimate_pricing_description")):
        notes.append(product["estimate_pricing_description"].strip())
    logging = page.get("logging") if isinstance(page.get("logging"), dict) else {}
    offer = Offer(
        price=price, store=_store_line(target.store), notes=notes, currency=currency,
        availability=_badge_text(logging.get("badge_entries")),
    )
    notes_lines = [f"- {barcode_note}"] if barcode_note else []
    if target.lang != "en-CA" and ingredients is None and nutrition is None:
        english = re.sub(r"^(https?://[^/]+)/[a-z]{2}(?:-[A-Za-z]{2})?/", r"\1/", url, count=1)
        notes_lines.append(
            f"- This is the {target.lang} answer, which carries no Ingredients or Nutrition sections. The English page "
            f"of the same item may: {english}"
        )
    if notes_lines:
        extra = {"Notes": "\n".join(notes_lines), **extra}

    record = None
    if nutrition is not None:
        record = label_from_nutrition(
            nutrition, name=name, brand=brand, size=size, barcode=barcode, item_id=item_id,
            ingredients=ingredients, allergens=allergens,
        )
    return render_product(
        record,
        url=url,
        name=name,
        brand=brand,
        size=size,
        upc=barcode.upc if barcode else None,
        ingredients=ingredients,
        allergens=allergens,
        offer=offer,
        description=description,
        details={"Item": item_id},
        extra_sections=extra or None,
        source="Dollarama",
    )


async def read_product(target: Target, url: str, *, deadline: float, browser_solver) -> dict:
    page = _page_url(target)
    warmed = await _warm(target, page, deadline=deadline, browser_solver=browser_solver)
    body = {
        "screen_type": "SCREEN_TYPE_DESKTOP",
        "request_fields": {
            "_type": "store_request_fields", "store_id": target.store, "item_id": target.item,
            "aggregate_store_ids": [], "should_enable_navigate_to_store": False,
        },
    }
    headers = {
        "content-type": "application/json", "accept": "*/*", "origin": SHOP, "x-experience-id": "storefront",
        "x-unified-gateway-generated-source": "v1", "accept-language": target.lang, "referer": page,
    }
    async def post(stale_retry: bool):
        return await _send(
            "POST", f"{SHOP}/unified-gateway/retail/v1/pdp", deadline=deadline, browser_solver=browser_solver,
            where="Dollarama product", headers=headers, json_body=body, dd_ids=True, stale_retry=stale_retry,
        )

    status, resp = await post(warmed is False)
    if status not in (200, 404) and not warmed:
        await _warm(target, page, deadline=deadline, browser_solver=browser_solver, force=True)
        # cookies fresh from that GET: a 403 now is a refusal, taken to the solver like a challenge
        status, resp = await post(False)
    if status == 404:
        return {"error": f"Dollarama {_store_line(target.store)} has no item {target.item}"}
    if status != 200:
        return {"error": f"Dollarama product answered HTTP {status}"}
    try:
        answer = resp.json()
    except ValueError:
        return {"error": "Dollarama's product answered HTTP 200 with something that is not JSON"}
    return {"content": render_product_page(answer, target, url)}


# ---------------------------------------------------------------- store chooser (the root)


_ROOT_STORE = re.compile(r"/convenience/store/(\d+)")


async def read_root(*, deadline: float, browser_solver) -> dict:
    """The root has no products: it redirects, by the caller's location, to one store's home. Ask once,
    never follow, and say which store it chose."""
    status, resp = await _send("GET", f"{SHOP}/", deadline=deadline, browser_solver=browser_solver, where="Dollarama page")
    headers = getattr(resp, "headers", None) or {}
    where = headers.get("location") if hasattr(headers, "get") else None
    chosen = _ROOT_STORE.search(where or "") if 300 <= status < 400 else None
    store = chosen.group(1) if chosen else "<store id>"
    pick = (
        f"The site assigned store {store} by location (prices and stock are per store; a store is chosen by address on the site). "
        if chosen else "The site chooses a store by location. "
    )
    return {"error": (
        f"{SHOP}/ is a store chooser, not a product list. {pick}Use a category page "
        f"({SHOP}/convenience/store/{store}/category/snacks-758) or a search page ({SHOP}/convenience/store/{store}/search/<query>)."
    )}


# ---------------------------------------------------------------- www (retired shop pages)


def www_closure_message(url: str, how: str) -> str:
    return (
        f"Dollarama's own www shop pages are retired ({url} {how}). Its store is {SHOP}/, which fetch reads: "
        f"category pages ({SHOP}/convenience/store/<store id>/category/<slug>), search pages "
        f"(.../store/<store id>/search/<query>) and products (a category or search URL with ?product_id=<item id>)."
    )


async def read_www(url: str, *, deadline: float, browser_solver) -> dict | None:
    """Ask the www URL itself, once and never followed. 404 or any redirect is the retired shop; a plain
    200 that is not a redirect falls through to the ordinary page path."""
    status, resp = await _send(
        "GET", url.split("#")[0], deadline=deadline, browser_solver=browser_solver, where="Dollarama (www)", www=True,
    )
    if status == 404:
        return {"error": www_closure_message(url, "answers HTTP 404")}
    if 300 <= status < 400:
        headers = getattr(resp, "headers", None) or {}
        where = headers.get("location") if hasattr(headers, "get") else None
        return {"error": www_closure_message(url, f"redirects (HTTP {status}) to {where or 'another page'}")}
    if status >= 400:
        return {"error": f"Dollarama (www) answered HTTP {status} for {url}"}
    return None


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    deadline = time.monotonic() + timeout
    target = parse_url(url)
    try:
        if target is None:
            return await read_www(url, deadline=deadline, browser_solver=browser_solver)
        if target.problem:
            return {"error": target.problem}
        if target.kind == "root":
            return await read_root(deadline=deadline, browser_solver=browser_solver)
        if target.kind == "product":
            return await read_product(target, url, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"dollarama {target.kind if target else 'www'}: {exc}")
        return {"error": str(exc)}


SITE = register(SiteHandler("dollarama", frozenset((SHOP_HOST, *WWW_HOSTS)), matches, handle))
