"""Kroger and its sister banners (US): product, search and category pages.

One platform, nineteen storefronts. Every banner serves the same pages and the same server-rendered
``window.__INITIAL_STATE__`` (see ``food/kroger.py``, which parses it and the label). Measured 2026-12-07:

- **Product** ``/p/<slug>/<13-digit id>`` (the slug is ignored): ``calypso.domains.products[<id>].data`` holds the
  item, its label, its price and its pickup/delivery availability for one store. Plain wafer reads it.
- **Search** ``/search?query=...&page=N`` and ``/q/<slug>``, **category** ``/pl/<slug>/<id>[?brandName=...]``:
  the page's ``search.searchAll.response`` lists the page's products (``products``: ``upc``, and a
  ``placementId`` on a sponsored one) and every one of them is in ``calypso.domains.products`` with the same
  full record as a product page, label included. No API call is needed: each page is one GET. Akamai
  challenges these pages (200 with an interstitial) when no browser has cleared them, so they take the
  server's browser solver; once cleared, the session's cookies read the next pages in about a second.
- **Department** ``/d/<slug>`` is a landing page of category tiles with no product list: its ``/pl/`` links are
  reported.

Traps, each of which fails by rendering something plausible:

- Prices and stock are for one store, named in ``modalityPreferences.storeDetails``. With none selected the site
  picks one from the caller's IP, so where ``PINNED_STORES`` has a store for the banner, every request carries it in
  the site's own store cookie (``x-active-modality``, which the site sets to the store it picked) and the page
  prices for that store. The output names the store beside every price, and says when the site did not take it.
  Harris Teeter lists no fulfilment option (and no price) for an item its store does not carry: said as "does not
  offer", never shown as free.
- A page is 24 catalogue slots (``ceil(totalCount / 24)`` pages; page 3 of a 34-product category is empty and is
  an error, never an empty listing), each
  with a ``searchEngineRank``: page N's ranks are ``(N-1)*24+1 .. N*24``. Rows are numbered by rank. A sponsored
  placement with a rank holds a slot (numbered, named "(Sponsored)"); rank 0 ones are extras and are not
  numbered. A page whose ranks fall before its own is a degraded repeat of an earlier page: an error, never rows.
  (A missing facet block is not that sign: QFC's page 1 has none and is correct.)
- A sale price is the price. A buy-one-get-one promotion (``defaultDescription`` "BUY 1 GET 1 FREE", no money in
  it) is not a markdown: the price stays the regular one and the offer is a note. A price for several ("4 For
  $5.00", ``nfor`` 4), regular or on sale, is shown as worded with how many it takes. A unit price is the site's string,
  else its structured ``equivalizedUnitPrice`` formatted (cents to dollars).
- Nav URLs: ``/search?keyword=X&query=X&searchType=mktg attribute&monet=curated`` is a curated collection and
  ``/search?monet=false&brandName=X`` a brand list; both are lists, not ranked searches (no query-word marks).
- ``totalCount`` counts out-of-stock products (``availableCount`` does not): rows say whether the store has
  them for pickup.
- Search RANKS: "cheerios" counts 273 products, most of them other cereals. The listing marks rows whose name and
  brand carry none of the query words.
- Sale and offer end dates are instants in UTC (``2026-12-16T04:59:59Z`` ends the 15th in Missouri): they are
  given as the store's own calendar date, in the time zone of the store's state (New York's when the page names
  no state, said).
- An unknown category id answers 200 with ``totalCount`` 0; with no filter that is an error, not an empty shelf.
- A URL's ``pzn`` (sort) is not applied by the page (its request variables carry no sort): said. Filters it
  does carry (``brandName=``) are echoed from the page's own request variables, and a URL parameter the page
  does not echo is reported as not applied.
- A produce item's 13-digit id is its PLU padded with zeros, which the site gives a computed check digit:
  that is not a barcode and is shown as ``PLU 4011`` (a short id outside the produce ranges as ``store code``).
- ``/pb/...`` brand-in-category pages carry no product list; reported, not rendered as empty.
"""

from __future__ import annotations

import html as html_lib
import json
import math
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

import wafer

from ... import ratelimit
from .. import kroger as core
from .._base import (
    MIN_REQUEST_BUDGET,
    SourceError,
    log,
    raise_timeout,
    request_timeout,
    store_date,
    timed_out,
    wait_for_slot,
)
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import short_code_kind, short_code_label

PAGE_SIZE = 24  # catalogue slots per page
REQUEST_TIMEOUT = 30
SOLVER_TIMEOUT = 90  # one request, including an Akamai solve; bounded by the caller's deadline

_EXTRA = (
    ("smithsfoodanddrug", "https://www.smithsfoodanddrug.com", "Smith's"),
    ("frysfood", "https://www.frysfood.com", "Fry's"),
    ("qfc", "https://www.qfc.com", "QFC"),
    ("dillons", "https://www.dillons.com", "Dillons"),
    ("marianos", "https://www.marianos.com", "Mariano's"),
    ("picknsave", "https://www.picknsave.com", "Pick 'n Save"),
    ("metromarket", "https://www.metromarket.net", "Metro Market"),
    ("citymarket", "https://www.citymarket.com", "City Market"),
    ("bakersplus", "https://www.bakersplus.com", "Baker's"),
    ("gerbes", "https://www.gerbes.com", "Gerbes"),
    ("jaycfoods", "https://www.jaycfoods.com", "Jay C Food Stores"),
    ("foodsco", "https://www.foodsco.net", "Foods Co"),
    ("payless", "https://www.pay-less.com", "Pay Less"),
    ("food4less", "https://www.food4less.com", "Food 4 Less"),
)

# Every banner, by key. The first five are food/kroger.py's (and share its limiters); the rest are the same
# platform and host pattern. Pages read live: kroger, Fred Meyer, Harris Teeter and King Soopers (all but King
# Soopers captured as test fixtures); the others are unverified.
BANNERS: dict[str, core.Banner] = dict(core.BANNERS)
for _key, _origin, _label in _EXTRA:
    BANNERS[_key] = core.Banner(
        _key, _origin, _label, "US", True, ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
    )

# The store a banner's pages are read for: one in the banner's head-office city, so prices never follow the
# caller's IP (the site has no store of its own to fall back on; it geolocates). Banners not listed keep the
# store the site picks.
PINNED_STORES: dict[str, tuple[str, str]] = {
    "kroger": ("01400465", "Cincinnati, OH"),  # Oakley Marketplace
    "harristeeter": ("09700147", "Matthews, NC"),  # Plantation Market
    "kingsoopers": ("62000150", "Denver, CO"),  # Virginia Village
}

_HOSTS: dict[str, str] = {}
for _key, _banner in BANNERS.items():
    _HOSTS[_banner.host] = _key
    _HOSTS[_banner.host.removeprefix("www.")] = _key

_ID = re.compile(r"\d{13}")
_CATEGORY = re.compile(r"/pl/(?P<slug>[^/]+)/(?P<id>[0-9A-Za-z]+)/?$")
_SEARCH_SLUG = re.compile(r"/q/(?P<slug>[^/]+)/?$")
_PRODUCT = re.compile(r"/p/(?P<slug>[^/]+)/(?P<id>[^/]+)/?$")
_DEPARTMENT = re.compile(r"/d/(?P<slug>[^/]+)/?$")
_BRAND_PAGE = re.compile(r"/pb/[^/]+/[^/]+/[^/]+/?$")
_IGNORED_PARAMS = {"page", "query", "searchtype", "taxonomyid", "pzn", "fulfillment", "keyword"}
_ECHOED_AS = {"monet": "monetization"}  # URL parameters the page's request variables rename
_NOT_FILTERS = {"page", "locationId", "activeModalityType", "fulfillment", "query", "taxonomyId", "keyword", "monetization"}
_UNITS = {
    "PER OUNCE": "oz", "PER COUNT": "ct", "PER POUND": "lb", "PER EACH": "ea", "PER FLUID OUNCE": "fl oz",
    "PER GALLON": "gal", "PER QUART": "qt", "PER PINT": "pt", "PER LITER": "L", "PER GRAM": "g",
}
_MODALITIES = {"PICKUP": "Pickup", "DELIVERY": "Delivery", "IN_STORE": "In store", "SHIP": "Ship"}


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "search" | "category" | "department" | "unserved"
    banner: str = "kroger"
    id: str = ""
    path: str = ""
    params: tuple[tuple[str, str], ...] = ()  # the URL's own query, page excluded
    page: int = 1
    query: str | None = None
    mode: str = ""  # a search URL's flavour: "search" (ranked by query) | "collection" (curated list) | "brand"
    problem: str | None = None

    @property
    def banner_info(self) -> core.Banner:
        return BANNERS[self.banner]


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        params = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host not in _HOSTS:
        return None
    banner = _HOSTS[host]
    path = parts.path or "/"
    rest = tuple((k, v) for k, v in params if k != "page")
    page_values = [v for k, v in params if k == "page"]
    if found := _PRODUCT.fullmatch(path):
        if not _ID.fullmatch(found["id"]):
            return Target(
                "unserved", banner, path=path,
                problem=(
                    f"{found['id']!r} is not a Kroger product id: it is 13 digits (the barcode without its check "
                    f"digit, zero-padded), as in {BANNERS[banner].origin}/p/x/0001600027526"
                ),
            )
        return Target("product", banner, id=found["id"], path=path)
    listing = path == "/search" or _SEARCH_SLUG.fullmatch(path) or _CATEGORY.fullmatch(path)
    if listing:
        page = 1
        if page_values:
            if not page_values[-1].isdecimal() or int(page_values[-1]) < 1:
                return Target("unserved", banner, path=path, problem=f"page must be a positive integer, not {page_values[-1]!r}")
            page = int(page_values[-1])
    if path == "/search":
        first = {}
        for k, v in params:
            if v.strip():
                first.setdefault(k.lower(), v.strip())
        query, keyword = first.get("query"), first.get("keyword")
        if "mktg" in first.get("searchtype", "").lower() or first.get("monet") == "curated":
            if not (keyword or query):
                return Target("unserved", banner, path=path, problem="a Kroger collection URL needs a keyword")
            return Target("search", banner, path=path, params=rest, page=page, query=keyword or query, mode="collection")
        if query is not None:
            return Target("search", banner, path=path, params=rest, page=page, query=query, mode="search")
        if "brandname" in first or keyword:
            return Target("search", banner, path=path, params=rest, page=page, query=keyword, mode="brand")
        return Target(
            "unserved", banner, path=path,
            problem="a Kroger search URL needs a query or a brand: /search?query=<words> or /search?brandName=<brand>",
        )
    if _SEARCH_SLUG.fullmatch(path):
        return Target("search", banner, path=path, params=rest, page=page, mode="search")
    if found := _CATEGORY.fullmatch(path):
        return Target("category", banner, id=found["id"], path=path, params=rest, page=page)
    if _DEPARTMENT.fullmatch(path):
        return Target("department", banner, path=path)
    if _BRAND_PAGE.fullmatch(path):
        return Target(
            "unserved", banner, path=path,
            problem=(
                "Kroger's /pb/ brand-in-category pages carry no product list in the page. Use the category "
                "page with a brand filter instead: /pl/<slug>/<id>?brandName=<brand>"
            ),
        )
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- transport


async def _get(t: Target, *, deadline: float, browser_solver, what: str) -> str:
    """One paced GET of the target's page, through the banner's own session (and cookie cache)."""
    b = t.banner_info
    where = f"{b.label} {what}"
    path_query = t.path
    pairs = list(t.params) + ([("page", str(t.page))] if t.page > 1 else [])
    if pairs:
        path_query += "?" + urlencode(pairs, quote_via=quote)
    url = b.origin + path_query
    try:
        await wait_for_slot(b.limiter, deadline, where)
    except ratelimit.BackoffActive as exc:
        raise SourceError(f"{where} is on hold after HTTP 429. Retry in {exc.remaining:.0f}s") from None
    per_request = SOLVER_TIMEOUT if browser_solver is not None else REQUEST_TIMEOUT
    if deadline - time.monotonic() < MIN_REQUEST_BUDGET:
        raise SourceError(f"{where} ran out of time before sending the request; "
                          f"{raise_timeout(browser_solver is not None)}")
    timeout = request_timeout(per_request, deadline, where, solving=browser_solver is not None)
    session = await core._get_solver_session(t.banner, browser_solver)
    if pinned := PINNED_STORES.get(t.banner):
        # Before every request: a rotated or retired session starts with an empty jar.
        session.add_cookie(_store_cookie(b, pinned[0]), b.origin + "/")
    try:
        # Every read here is a page: a typed address sends no Referer, where wafer would send the last URL it read.
        resp = await session.get(url, timeout=timeout, headers={"Referer": ""})
    except wafer.WaferTimeout as exc:
        raise timed_out(where, exc, timeout, per_request, solving=browser_solver is not None) from None
    except wafer.RateLimited as exc:
        raise core._rate_limited(b, exc.retry_after) from None
    except wafer.ChallengeDetected as exc:
        raise _challenged(where, exc.challenge_type, exc.status_code, browser_solver,
                          getattr(exc, "browser_outcome", None), given=timeout, cap=per_request) from None
    except wafer.WaferError as exc:
        raise SourceError(f"{where} failed: {exc}") from None
    status = resp.status_code
    if getattr(resp, "challenge_type", None):  # wafer returns (max_rotations=0) a challenge its solve did not clear
        raise _challenged(where, resp.challenge_type, status, browser_solver, getattr(resp, "browser_outcome", None),
                          given=timeout, cap=per_request)
    if status == 429:
        raise core._rate_limited(b, resp.retry_after)
    if 300 <= status < 400:
        raise SourceError(f"{where} redirected (HTTP {status}) to {resp.headers.get('location') or 'another page'}; not followed")
    if status != 200:
        raise SourceError(f"{where} answered HTTP {status}")
    text = resp.text or ""
    if "sec-if-cpt-container" in text and core._STATE_MARKER.search(text) is None:
        raise _challenged(where, "akamai", status, browser_solver, None)
    return text


def _store_cookie(b: core.Banner, location_id: str) -> str:
    """The site's own store cookie naming ``location_id``, in the form the site sets it for the store it picks."""
    value = json.dumps({"type": "PICKUP", "locationId": location_id, "source": "DEFAULT_MODALITY_UNKNOWN",
                        "createdDate": int(time.time() * 1000)}, separators=(",", ":"))
    return f"x-active-modality={value}; Domain=.{b.host.removeprefix('www.')}; Path=/; Secure"


def _challenged(where: str, kind: str, status: int, browser_solver, outcome: str | None, *,
                given: float | None = None, cap: float = SOLVER_TIMEOUT) -> SourceError:
    if browser_solver is None:
        return SourceError(
            f"{where} received a {kind} challenge (HTTP {status}); this page type needs the server's browser "
            "solver, which is not available"
        )
    return core._challenge_error(where, kind, status, solved_banner=True, browser_outcome=outcome, given=given,
                                 cap=cap)


# ---------------------------------------------------------------- reading the state


def _clean(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def _html_text(raw: str) -> str:
    text = re.sub(r"(?i)</p>|<br\s*/?>|</li>", "\n", raw)
    text = html_lib.unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ")
    return "\n".join(line for line in (" ".join(x.split()) for x in text.split("\n")) if line)


def _money(raw) -> str | None:
    """'USD 4.29' -> '$4.29'; anything else the site words is kept as it is."""
    text = _clean(raw)
    if text is None:
        return None
    found = re.fullmatch(r"USD\s+(\d+(?:\.\d+)?)", text)
    return f"${found.group(1)}" if found else text


def _store(state: dict, b: core.Banner) -> tuple[str | None, str | None]:
    """(a line naming the store the page prices for, its id)."""
    prefs = ((state.get("calypso") or {}).get("domains") or {}).get("modalityPreferences")
    details = (prefs or {}).get("storeDetails") if isinstance(prefs, dict) else None
    if not details or not isinstance(details[0], dict):
        return None, None
    store = details[0]
    address = (store.get("address") or {}).get("address") or {}
    street = ", ".join(a for a in address.get("addressLines") or [] if isinstance(a, str))
    place = ", ".join(x for x in (street, address.get("cityTown")) if x)
    state_zip = " ".join(x for x in (address.get("stateProvince"), address.get("postalCode")) if x)
    where = ", ".join(x for x in (place, state_zip) if x)
    name = _clean(store.get("vanityName")) or _clean(address.get("name")) or ""
    loc = _clean(store.get("locationId"))
    source = next(
        (m.get("source") for m in (prefs.get("modalities") or []) if isinstance(m, dict) and m.get("source")), None
    )
    pinned = PINNED_STORES.get(b.key)
    if pinned and loc == pinned[0]:
        chosen = f"fetchaller's default store for {b.label}, in its head-office city ({pinned[1]})"
    elif pinned:
        chosen = f"the store the site picked: it did not take fetchaller's default ({pinned[0]}, {pinned[1]})"
    elif isinstance(source, str) and (source.startswith("DEFAULT") or source == "FALLBACK_ACTIVE_MODALITY_COOKIE"):
        chosen = "the store the site assigns when none is selected"
    else:
        chosen = "the store this page prices for"
    line = f"{b.label} {name}".strip() + (f", {where}" if where else "") + (f" (store {loc})" if loc else "") + f"; {chosen}"
    return line, loc


def _modality(state: dict) -> str:
    prefs = ((state.get("calypso") or {}).get("domains") or {}).get("modalityPreferences") or {}
    active = prefs.get("activeModality") if isinstance(prefs, dict) else None
    return active if isinstance(active, str) and active else "PICKUP"


# A state's time zone: the one most of it keeps (a store in a split state's other part is a day out only for a
# sale ending within that hour). Kroger's banners trade in about half of these.
_STATE_ZONES = {
    **dict.fromkeys(("CT", "DC", "DE", "FL", "GA", "KY", "MA", "MD", "ME", "NC", "NH", "NJ", "NY", "OH", "PA", "RI",
                     "SC", "VA", "VT", "WV"), "America/New_York"),
    "IN": "America/Indiana/Indianapolis", "MI": "America/Detroit",
    **dict.fromkeys(("AL", "AR", "IA", "IL", "KS", "LA", "MN", "MO", "MS", "ND", "NE", "OK", "SD", "TN", "TX", "WI"),
                    "America/Chicago"),
    **dict.fromkeys(("CO", "MT", "NM", "UT", "WY"), "America/Denver"), "ID": "America/Boise", "AZ": "America/Phoenix",
    **dict.fromkeys(("CA", "NV", "OR", "WA"), "America/Los_Angeles"),
    "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
}
_DEFAULT_ZONE = ("America/New_York", "America/New_York, as the store's state is not given")


def _zone(state: dict) -> tuple[str, str]:
    """(time zone, how the output names it) of the store the page prices for, from its state."""
    prefs = ((state.get("calypso") or {}).get("domains") or {}).get("modalityPreferences")
    details = (prefs or {}).get("storeDetails") if isinstance(prefs, dict) else None
    store = details[0] if isinstance(details, list) and details and isinstance(details[0], dict) else {}
    region = str(((store.get("address") or {}).get("address") or {}).get("stateProvince") or "").strip().upper()
    tz = _STATE_ZONES.get(region)
    return (tz, tz) if tz else _DEFAULT_ZONE


def _until(block: dict | None, tz: str) -> str | None:
    """The store's calendar date a promotion ends on (the site gives a UTC instant)."""
    value = ((block or {}).get("expirationDate") or {}).get("value")
    if not isinstance(value, str) or value.startswith("9999"):
        return None
    return store_date(value, tz)


def _unit_price(block) -> str | None:
    """The unit price the site words, else its structured ``equivalizedUnitPrice`` formatted ('24.92 CENT PER COUNT'
    -> '$0.25/ct')."""
    if not isinstance(block, dict):
        return None
    if text := _clean(block.get("equivalizedUnitPriceString")):
        return text
    eq = block.get("equivalizedUnitPrice")
    if not isinstance(eq, dict):
        return None
    try:
        amount = float(eq.get("amount"))
    except (TypeError, ValueError):
        return None
    denom, unit = str(eq.get("denomination") or "").upper(), _clean(eq.get("unit"))
    if denom not in ("CENT", "DOLLAR") or not unit:
        return None
    dollars = amount / 100 if denom == "CENT" else amount
    label = _UNITS.get(unit.upper()) or unit.lower().removeprefix("per ")
    return f"${dollars:.2f}/{label}"


def _offer_text(promo: dict) -> str | None:
    """A promotion worded as an offer ('BUY 1 GET 1 FREE'), not as a price: None when the site words a price."""
    text = _clean(promo.get("defaultDescription"))
    if not text or "$" in text:
        return None
    each = _money(promo.get("price"))
    found = re.search(r"(?i)buy\s+(\d+)\s+get\s+(\d+)", text)
    if each and found:
        return f"{text}: {each} each when {int(found[1]) + int(found[2])} are bought"
    return f"{text}" + (f" (the site's effective price: {each} each)" if each else "")


def _prices(data: dict, zone: tuple[str, str] = _DEFAULT_ZONE) -> tuple[str | None, str | None, str | None, list[str]]:
    """(price, was, unit price, notes) at the page's store. A sale price is the price; the regular price is
    'was' only when a sale exists. A value the page does not give is None. ``zone`` (``_zone``) dates a sale's end."""
    price_block = data.get("price")
    store_prices = price_block.get("storePrices") if isinstance(price_block, dict) else None
    if not isinstance(store_prices, dict) or not store_prices:
        return None, None, None, []
    regular, promo = store_prices.get("regular"), store_prices.get("promo")
    notes: list[str] = []

    def multi_buy(block) -> None:  # "4 For $5.00" is the price of 4, regular or on sale
        count = block.get("nfor") if isinstance(block, dict) else None
        if isinstance(count, int) and not isinstance(count, bool) and count > 1:
            notes.append(f"Multi-buy: the price applies when {count} are bought.")

    if isinstance(promo, dict):
        end = _until(promo, zone[0])
        offer = _offer_text(promo)
        if offer:
            # Buy-one-get-one and the like: one item still costs its regular price, so nothing is marked down.
            # With no regular price the offer's words are not a price: there is none.
            regular = regular if isinstance(regular, dict) else {}
            price = _clean(regular.get("defaultDescription")) or _money(regular.get("price"))
            was, unit = None, _unit_price(regular)
            multi_buy(regular)
            notes.append(f"Offer: {offer}" + (f"; ends {end} ({zone[1]})" if end else "") + ".")
        else:
            price = _clean(promo.get("defaultDescription")) or _money(promo.get("price"))
            was = _money((regular or {}).get("price")) if isinstance(regular, dict) else None
            unit = _unit_price(promo)
            multi_buy(promo)
            notes.append("Sale price" + (f", ends {end} ({zone[1]})" if end else "") + ".")
    elif isinstance(regular, dict):
        price = _clean(regular.get("defaultDescription")) or _money(regular.get("price"))
        was, unit = None, _unit_price(regular)
        multi_buy(regular)
    else:
        return None, None, None, []
    if unit is None:
        for summary in data.get("fulfillmentSummaries") or []:
            per = _clean(((summary or {}).get("regular") or {}).get("pricePerUnitString"))
            if per and per.startswith("$"):
                unit = per
                break
    if (price_block or {}).get("sellBy") == "Weight":
        notes.append("Sold by weight.")
    return price, was, unit, notes


def _no_price(data: dict, where: str) -> str:
    """Why there is no price: a store with no fulfilment option for the item does not offer it."""
    if not data.get("fulfillmentSummaries") and not (data.get("price") or {}).get("storePrices"):
        return f"{where} does not offer this item: the page lists no price and no fulfilment option for it"
    return f"the page gives no price for this item at {where}"


def _availability(data: dict, active: str) -> str | None:
    summaries = [s for s in data.get("fulfillmentSummaries") or [] if isinstance(s, dict)]
    if not summaries:
        return None
    first = next((s for s in summaries if s.get("type") == active), None)
    parts: list[str] = []

    def state_of(summary: dict) -> str:
        avail = summary.get("availability") or {}
        if avail.get("sellable"):
            level = _clean(avail.get("inventoryLevel"))
            return "available" + (f" ({level.lower()} stock)" if level else "")
        return _clean(avail.get("unavailabilityMessage")) or "unavailable"

    if first is not None:
        parts.append(f"{_MODALITIES.get(active, active)}: {state_of(first)}")
    extra = [
        _MODALITIES.get(s.get("type"), s.get("type")) for s in summaries
        if s is not first and (s.get("availability") or {}).get("sellable")
    ]
    if extra:
        parts.append("also available: " + ", ".join(extra))
    return "; ".join(parts) or None


def _upc(item: dict) -> tuple[str | None, str | None]:
    """(what the UPC cell shows, a note). A PLU or the store's own item code, and a store-assigned code, are no
    manufacturer's: none is shown as a UPC."""
    kid = item.get("upc") if isinstance(item.get("upc"), str) else ""
    if found := core.PLU_ID.fullmatch(kid):
        return short_code_label(found.group(1)), None
    try:
        code = core.item_code(item)
    except SourceError:
        return None, None
    return code.upc, code.note


def _product_url(b: core.Banner, item: dict, pid: str) -> str:
    link = item.get("shareLink") if isinstance(item, dict) else None
    if isinstance(link, str):
        path = urlsplit(link).path
        if _PRODUCT.fullmatch(path):
            return b.origin + path
    return f"{b.origin}/p/x/{pid}"


def _rank(entry: dict) -> int:
    rank = entry.get("searchEngineRank")
    return rank if isinstance(rank, int) and not isinstance(rank, bool) and rank > 0 else 0


def _row(entry: dict, products: dict, b: core.Banner, active: str, zone: tuple[str, str]) -> ListingRow:
    """One row. A sponsored placement that holds a catalogue slot (rank above 0) is numbered like any row and
    named "(Sponsored)"; only the rank-0 extras are unnumbered ``sponsored`` rows."""
    row = _row_plain(entry, products, b, active, zone)
    if "placementId" in entry:
        if _rank(entry):
            row.name += " (Sponsored)"
            row.sponsored = False
        else:
            row.sponsored = True
    return row


def _row_plain(entry: dict, products: dict, b: core.Banner, active: str, zone: tuple[str, str]) -> ListingRow:
    pid = entry.get("upc") if isinstance(entry.get("upc"), str) else ""
    data = (products.get(pid) or {}).get("data") if isinstance(products.get(pid), dict) else None
    sponsored = False
    item = data.get("item") if isinstance(data, dict) else None
    if not isinstance(item, dict):
        name = _clean(entry.get("description")) or pid or "-"
        return ListingRow(
            name=name, url=f"{b.origin}/p/x/{pid}" if pid else None, sponsored=sponsored,
            notes=["the page gives no record for this product, so only the search index's name is shown"],
        )
    name = _clean(item.get("description")) or pid
    brand_obj = item.get("brand")
    brand = _clean(brand_obj.get("name")) if isinstance(brand_obj, dict) else None
    brand = brand or _clean(item.get("omniChannelBrandName"))
    price, was, unit, price_notes = _prices(data, zone)
    upc, upc_note = _upc(item)
    notes = list(price_notes)
    if upc_note:
        notes.append(upc_note)
    if price is None:
        notes.append(_no_price(data, "this store"))
    return ListingRow(
        name=name, url=_product_url(b, item, pid), price=price, was_price=was, unit_price=unit,
        size=core._package_size(item, b.label), brand=brand, upc=upc, sponsored=sponsored,
        availability=_availability(data, active), notes=notes,
    )


def _search_state(state: dict, label: str, want_page: int) -> tuple[dict, dict, dict, int]:
    """(searchAll, response, products by id, totalCount) for a page that really lists products."""
    search = state.get("search")
    all_ = search.get("searchAll") if isinstance(search, dict) else None
    if not isinstance(all_, dict) or not all_.get("loaded") or not isinstance(all_.get("response"), dict):
        raise SourceError(f"{label} returned a page with no product list (it is not a search or category page)")
    if all_.get("hasError"):
        raise SourceError(f"{label}'s search reported an error: {all_.get('error') or 'no reason given'}")
    response = all_["response"]
    info = response.get("productsInfo")
    total = info.get("totalCount") if isinstance(info, dict) else None
    entries = response.get("products")
    if not isinstance(total, int) or isinstance(total, bool) or not isinstance(entries, list):
        raise SourceError(f"{label}'s product list has no count or no products")
    got = (all_.get("requestVars") or {}).get("page")
    if got != want_page:
        raise SourceError(f"{label} answered page {got} where page {want_page} was asked for")
    ranks = [_rank(e) for e in entries if isinstance(e, dict)]
    if want_page > 1 and any(0 < r <= (want_page - 1) * PAGE_SIZE for r in ranks):
        raise SourceError(
            f"{label} answered page {want_page} in a degraded form: its ranks ({min(r for r in ranks if r)}-{max(ranks)}) "
            f"fall before this page's ({(want_page - 1) * PAGE_SIZE + 1}-{want_page * PAGE_SIZE}), so its rows repeat an "
            "earlier page and none are shown. Retry later"
        )
    products = ((state.get("calypso") or {}).get("domains") or {}).get("products")
    return all_, response, products if isinstance(products, dict) else {}, total


def _h1(html: str) -> str | None:
    found = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.IGNORECASE | re.DOTALL)
    return _clean(html_lib.unescape(re.sub(r"<[^>]+>", "", found.group(1)))) if found else None


def _next_url(t: Target, page: int) -> str:
    pairs = list(t.params) + [("page", str(page))]
    return f"{t.banner_info.origin}{t.path}?{urlencode(pairs, quote_via=quote)}"


async def read_listing(t: Target, *, deadline: float, browser_solver) -> dict:
    b = t.banner_info
    html = await _get(t, deadline=deadline, browser_solver=browser_solver, what="search page" if t.kind == "search" else "category page")
    state = core.extract_state(html, b.label)
    vars_, response, products, total = _search_state(state, b.label, t.page)
    request = vars_.get("requestVars") or {}
    filters = {
        k: v for k, v in request.items()
        if v not in ([], "", None) and k not in _NOT_FILTERS
    }
    if t.kind == "category" and total == 0 and not filters:
        return {"error": f"{b.label} has no category {t.id}: it answered 200 with no products"}
    if total == 0 and (t.kind == "category" or t.mode in ("brand", "collection")):
        what = {"brand": "brand list", "collection": f"collection {t.query!r}"}.get(t.mode, f"category {t.id}")
        applied = ", ".join(f"{k}={'|'.join(v) if isinstance(v, list) else v}" for k, v in filters.items())
        return {"error": (
            f"{b.label}'s {what} has no products" + (f" with {applied}" if applied else "")
            + ": the filter matched nothing, and the " + ("collection" if t.mode == "collection" else "category or brand")
            + " may not exist. Take it from a link on the site"
        )}
    query = t.query or (request.get("query") if isinstance(request.get("query"), str) else None)
    ranked_search = t.kind == "search" and t.mode == "search"
    store, _ = _store(state, b)
    zone = _zone(state)
    active = _modality(state)
    entries = [e for e in response["products"] if isinstance(e, dict) and isinstance(e.get("upc"), str)]
    if entries and not any(isinstance((products.get(e["upc"]) or {}).get("data"), dict) for e in entries):
        raise SourceError(
            f"{b.label} answered page {t.page} without any product record: the page's own product request failed, so "
            f"it lists {len(entries)} bare ids with no name or price and none are shown. Retry"
        )
    seen: dict[str, int] = {}
    placed: list[tuple[int, ListingRow]] = []  # (the site's rank, row); rank 0 is an extra sponsored placement
    dropped = 0
    for entry in response["products"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("upc"), str):
            continue
        row, rank = _row(entry, products, b, active, zone), _rank(entry)
        pid = entry["upc"]
        if pid in seen:
            dropped += 1
            if rank and not placed[seen[pid]][0]:  # a row holding a slot wins over an extra placement of it
                placed[seen[pid]] = (rank, row)
            continue
        seen[pid] = len(placed)
        placed.append((rank, row))
    placed.sort(key=lambda x: x[0] or 10**9)  # by the site's rank; the extras last
    rows = [r for _, r in placed]
    ranks = [rank for rank, _ in placed if rank]
    first = (t.page - 1) * PAGE_SIZE + 1
    if ranks and ranks != list(range(first, first + len(ranks))):
        gap_note = (
            f"Row numbers count the rows shown; the site's ranks on this page run {ranks[0]}-{ranks[-1]} with "
            f"{ranks[-1] - ranks[0] + 1 - len(ranks)} slot(s) it did not return."
        )
    else:
        gap_note = None
    pages = math.ceil(total / PAGE_SIZE) if total else 0
    notes: list[str] = []
    if ranked_search:
        if total == 0:
            notes.append(f"{b.label} lists no products for this query at this store.")
    elif t.mode == "collection":
        notes.append(f"A curated collection of {b.label}'s own: its {total} products are the list, not search matches.")
    elif t.mode == "brand":
        notes.append(f"A brand product list: the {total} products carry the brand filter below, not search matches.")
    if filters:
        notes.append("Filters applied by the site: " + ", ".join(f"{k}={'|'.join(v) if isinstance(v, list) else v}" for k, v in filters.items()) + ".")
    echoed = {k.lower() for k in request}
    unapplied = [
        k for k, v in t.params
        if _ECHOED_AS.get(k.lower(), k.lower()) not in echoed and k.lower() not in _IGNORED_PARAMS
    ] + [k for k, v in t.params if k.lower() == "pzn" and v != "relevance"]
    if unapplied:
        notes.append(
            "Not applied: the URL parameter(s) " + ", ".join(sorted(set(unapplied)))
            + " do not reach the page's own request, so rows are in the site's default order and unfiltered by them."
        )
    notes.append(
        f"Each page is {PAGE_SIZE} catalogue slots, numbered by the site's rank. A sponsored placement that holds a "
        "slot is numbered and named (Sponsored); extra sponsored placements (rank 0) are not numbered and may repeat "
        "on other pages."
    )
    if gap_note:
        notes.append(gap_note)
    notes.append(
        f"The count includes products the store has no stock of for {_MODALITIES.get(active, active).lower()}; each row "
        "says. Delivery and In store are named only where available."
    )
    if dropped:
        notes.append(f"{dropped} repeated placement(s) of a product already on this page were left out.")
    if rows and all(r.price is None for r in rows):
        notes.append("The page gives no price for any row at this store.")
    if ranked_search:
        title = f'Search: "{query}"'
    elif t.mode == "collection":
        title = f"Collection: {query}"
    elif t.mode == "brand":
        brands = request.get("brandName")
        names = [x for x in brands if isinstance(x, str)] if isinstance(brands, list) else []
        title = "Brand: " + ", ".join(n.replace("|", " / ") for n in names) if names else f"{b.label} list: {query or '-'}"
    else:
        title = _h1(html) or f"{b.label} category {t.id}"
    listing = Listing(
        title=title,
        kind="search" if ranked_search else "category",
        source=f"{b.label} ({b.host})",
        store=store,
        rows=rows,
        total=total,
        page=t.page,
        page_size=PAGE_SIZE,
        first_row=first,
        next_url=_next_url(t, t.page + 1) if t.page < pages else None,
        notes=notes,
        query=query if ranked_search else None,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- product page


def _details(item: dict, data: dict) -> dict[str, str]:
    details: dict[str, str] = {}
    taxonomies = item.get("taxonomies")
    if isinstance(taxonomies, list) and taxonomies and isinstance(taxonomies[0], dict):
        names = [
            _clean((taxonomies[0].get(level) or {}).get("name")) for level in ("department", "commodity", "subCommodity")
        ]
        if path := " > ".join(n for n in names if n):
            details["Category"] = path
    diet = item.get("dietaryInformation")
    if isinstance(diet, list) and diet:
        details["Dietary"] = ", ".join(str(x) for x in diet)
    if isinstance(item.get("snapEligible"), bool):
        details["SNAP EBT eligible"] = "yes" if item["snapEligible"] else "no"
    rating = item.get("ratingsAndReviewsAggregate")
    if isinstance(rating, dict) and isinstance(rating.get("averageRating"), (int, float)):
        count = rating.get("numberOfReviews")
        details["Rating"] = f"{rating['averageRating']:g}/5" + (f" ({count} reviews)" if isinstance(count, int) else "")
    if isinstance(item.get("temperatureIndicatorName"), str):
        details["Storage"] = item["temperatureIndicatorName"]
    return details


def _servings(raw) -> str | None:
    """'14.0' -> '14'; '8.0 About' -> 'about 8' (the site's words, in reading order)."""
    text = _clean(raw)
    found = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([A-Za-z]+)?", text or "")
    if not found:
        return text
    number = core.fmt_number(float(found.group(1)))
    return f"{found.group(2).lower()} {number}" if found.group(2) else number


def _label_extras(data: dict, label: str) -> tuple[dict[str, str], dict[str, str]]:
    """(details, sections) the label gives that food/kroger.py's record leaves out: servings per container, and
    the Nutrition Facts of every other preparation state (as sold / prepared with milk)."""
    nutrition = data.get("nutrition")
    comps = nutrition.get("components") if isinstance(nutrition, dict) else None
    states = comps[0].get("preparationStates") if comps and isinstance(comps[0], dict) else None
    if not isinstance(states, list) or not states or not all(isinstance(s, dict) for s in states):
        return {}, {}
    chosen, others = core._select_prep_state(states)
    details: dict[str, str] = {}
    if per := _servings(chosen.get("servingsPerContainer")):
        details["Servings per container"] = per
    sections: dict[str, str] = {}
    for state in others:
        facts = state.get("nutriFacts")
        if not isinstance(facts, list) or not facts:
            continue
        calories, nutrients, _ = core._parse_facts(facts, label)
        lines = [f"Per {core._text(state.get('servingSize')) or 'serving (not given)'}.", "",
                 "| Nutrient | Amount | % Daily Value |", "| --- | --- | --- |"]
        lines.append(f"| Calories | {core.fmt_number(calories) if calories is not None else '-'} | - |")
        for n in nutrients:
            amount = f"{core.fmt_number(n.amount)} {n.unit}".strip() if n.amount is not None else "-"
            dv = f"{core.fmt_number(n.percent_dv)}%" if n.percent_dv is not None else "-"
            lines.append(f"| {n.name} | {amount} | {dv} |")
        sections[f"Nutrition Facts ({core._text(state.get('description')) or 'other state'})"] = "\n".join(lines)
    return details, sections


async def read_product(t: Target, *, deadline: float, browser_solver) -> dict:
    b = t.banner_info
    url = f"{b.origin}{t.path}"
    html = await _get(t, deadline=deadline, browser_solver=browser_solver, what="product page")
    state = core.extract_state(html, b.label)
    data = core.product_from_state(state, t.id, b.label)
    store, store_id = _store(state, b)
    if data is None:
        where = f" for {store}" if store else ""
        return {"error": (
            f"{b.label} has no product {t.id}{where}: the page answered 200 without product data (no such item, "
            "or the store the site picked does not carry it)"
        )}
    record = core.record_from_product(data, None, b)
    record.source = b.label
    item = data["item"]
    plu = core.PLU_ID.fullmatch(t.id)
    details = _details(item, data)
    if plu:
        key, code = short_code_label(plu.group(1)).rsplit(" ", 1)
        details = {key[0].upper() + key[1:]: f"{code} ({short_code_kind(code)}, not a UPC)", **details}
    record.notes = [n for n in record.notes if not n.startswith("Price and stock are per store")]
    price, was, unit, notes = _prices(data, _zone(state))
    price_store = ((data.get("price") or {}).get("storePrices") or {}).get("sourceLocationId")
    if price_store and store_id and price_store != store_id:
        notes.append(f"The price is for store {price_store}, not the store named above.")
    offer = Offer(
        price=price, was_price=was, unit_price=unit,
        store=store or (f"store {price_store}" if price_store else "not named by the page"),
        availability=_availability(data, _modality(state)), currency="USD", notes=notes,
    )
    if price is None:
        offer.notes.append(_no_price(data, store or b.label) + "; this is the page's data, not a free item.")
    extra_details, sections = _label_extras(data, b.label)
    details.update(extra_details)
    description = item.get("romanceDescription")
    if isinstance(description, str) and (text := _html_text(description)):
        sections["Description"] = text
    text = render_product(
        record, url=url, name=record.name, brand=record.brand, size=record.size, upc=record.upc or None,
        offer=offer, details=details, extra_sections=sections, source=b.label,
    )
    return {"content": text}


# ---------------------------------------------------------------- department page


async def read_department(t: Target, *, deadline: float, browser_solver) -> dict:
    b = t.banner_info
    html = await _get(t, deadline=deadline, browser_solver=browser_solver, what="department page")
    links: dict[str, str] = {}
    for found in re.finditer(r'<a\b[^>]*?\btitle="([^"]*)"[^>]*?\bhref="(/pl/[^"?#]+)"', html):
        links.setdefault(found.group(2), html_lib.unescape(found.group(1)).strip())
    if not links:
        return {"error": f"{b.label}'s department page lists no category links; it is not a product list"}
    title = _h1(html) or unquote(t.path.rsplit("/", 1)[-1])
    lines = [
        f"# {title} ({b.label} department)", "",
        "A department page is a set of category tiles, not a product list. Fetch a category:", "",
    ]
    lines += [f"- {name or path}: {b.origin}{path}" for path, name in links.items()]
    return {"content": "\n".join(lines) + "\n"}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    deadline = time.monotonic() + timeout
    target = parse_url(url)
    if target is None:
        return None
    try:
        if target.problem:
            return {"error": target.problem}
        if target.kind == "product":
            return await read_product(target, deadline=deadline, browser_solver=browser_solver)
        if target.kind == "department":
            return await read_department(target, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"kroger {target.kind}: {exc}")
        return {"error": str(exc)}


SITE = register(SiteHandler("kroger", frozenset(_HOSTS), matches, handle, cold_solve=True, location_by_caller=True))
