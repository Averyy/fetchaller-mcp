"""Instacart-hosted Canadian storefronts: Calgary Co-op (shoponline.calgarycoop.com) and Rexall (shop.rexall.ca).

Both are one white-label Instacart storefront app (``/store/<retailer>/...``). Measured 2026-12-07 with
plain wafer, no challenge:

- **Product** ``/store/<r>/products/<id>[-<slug>]``: the page's server-rendered Apollo cache
  (``<script id="node-apollo-state">``, URL-encoded JSON) carries the item (``Items``: name, size,
  brand, price, stock, lookup code) and its detail (``ItemDetailData``: details, ingredients,
  directions, warnings, a few nutrients). One GET.
- **Collection** ``/store/<r>/collections/<slug>`` (departments ``n-...``, the flyer ``rc-weekly-flyer``,
  brand shelves) and **search** ``/store/<r>/s?k=<q>``: the pages draw nothing server-side. The browser
  calls ``GET /graphql?operationName=...&extensions={persistedQuery:{sha256Hash}}``, which answers only
  a session that has visited a page (the implicit guest the page itself creates; no account). The
  hashes are the same on both hosts and are pinned here as the first try. The app keeps them in its
  ``operation-hashes`` chunk on its static CDN, which the page's runtime script names; when the site refuses a
  hash (HTTP 400 ``PersistedQueryNotSupported``, its answer to a hash it does not hold; Apollo's usual
  ``PersistedQueryNotFound`` too), that map is read and the call is retried once with the current hash, which is
  then used for the rest of the process. The map is read at most once every ``MAP_INTERVAL``, through the
  store's limiter. ``CollectionProducts`` returns every
  item id of the shelf (it hydrates only the first 20 rows), ``SearchResultsPlacements`` every result
  id, and ``Items`` hydrates ids in batches (60 per call). Ids are sliced into pages of 60 here and
  paged with fetchaller's own ``page`` parameter: a collection scrolls and a search has no pages.
- **Storefront** ``/store/<r>/storefront``: the department tree from the page's own navigation state.

Traps, each of which fails by rendering something plausible:

- **The UPC is not a UPC.** ``retailerLookupCodeString`` ("UPC: 6563313281") drops the check digit and
  leading zeros of the real code (065633132818 for Cheerios, confirmed against Sobeys' catalogue); it is
  completed with the GS1 check digit, always (one stem in ten would pass the check as given). Four or five digits
  are PLUs or the store's own item codes (no check digit) and 2... codes are store-assigned, not UPCs. Rexall's
  items carry none.
- **Placeholder text is not a label.** Rexall's "Ingredients: Please read product label for complete
  information" is reported as no ingredients. Nutrition is only the highlights the card shows (sugar,
  sodium, protein, carbs, sometimes calories and saturated fat), with no serving size.
- **Search ranks and keeps going.** "Results for <q>" is typo-tolerant ("zzqxjvw" still returns rows) and
  the same answer continues with "Related items", which are not results and are counted (each product once, though
  their grids repeat some), not listed. Its
  "Load more" sits mid-list and hides nothing: the answer already carries every result after it (the app has no
  load-more request and the search no cursor). Result grids repeat ids (41 of 180 slots for Calgary "cereal",
  2026-12-09): each product is listed once and the repeats are counted.
- **A search's order changes from one read to the next** (Rexall "chocolate", three reads in six minutes: 259, 252
  and 254 results, ordered differently from the 7th), so a page cut from a new read can repeat or leave out rows of
  the one before. A later page slices the answer its first page was cut from (kept with the store's location for
  ``CONTEXT_TTL``); one read without it says so.
- **The postal code is the visitor's**, the one the site places a guest at (its "Shopping in" code), not the
  store's: it is named apart from the store's address.
- **A sale's end is relative** ("Sale ends in 2 days"): it is kept with the time it was read, never as a date.
- **GraphQL calls name their page.** Each persisted query is sent with the page it is made for as Referer
  (the storefront for the location, the collection, search or product page for its rows and panel).
- **Prices are per store.** The site assigns a retailer location from where it places the guest: Calgary Co-op at
  its Deer Valley store's own postal code (its default), Rexall by the caller's IP. Rexall's guest is therefore
  placed first at a Mississauga postal code, L5N 5P9 (Rexall's head-office city, not the head office's own code;
  ``Store.postal_code``), through ``UpdateUserLocation``, the site's own location picker. A placement holds only
  in the cookie jar it was made in, so a product page drawn elsewhere (read through another jar) has its guest
  placed and is read again once; still elsewhere is an error.
  Every price names the location.
- An unknown collection answers 200 with no ids and a placeholder collection (id "0", no name or slug), which is
  an error, never an empty shelf; an unknown product answers 404.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from ... import ratelimit
from .._base import MIN_REQUEST_BUDGET, SourceError, log
from ..label import allergen_statement as label_allergens
from ..listing import Listing, ListingRow, render_listing
from ..models import FoodRecord, Nutrient, label_is_complete, missing_macros
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import InvalidBarcodeError, parse_barcode, short_code_kind, short_code_label, site_code
from ._http import Transport

PAGE_SIZE = 60  # rows per page here, and ids per Items call (the site sends 1-5; 60 answers in ~1.6 s)
CONTEXT_TTL = 900.0  # seconds a store's location context (and its session cookie) is reused
MAX_BODY = 8 * 1024 * 1024
PANEL_BUDGET = 4.0  # seconds that must remain before the full nutrition panel is requested
SEARCHES_KEPT = 20  # search answers kept per store, so a later page slices the answer its first page came from
NAME_BUDGET = 8.0  # seconds that must remain before a request is spent only on naming the location
MAP_INTERVAL = 600.0  # seconds between reads of the app's operation map, per process
JITTER = (0.2, 0.6)  # seconds the store limiter adds to its 2 s interval

# Persisted-query hashes, identical on both hosts: the first try. Read from the site's own requests on 2026-12-07,
# and checked against the app's operation map (its ``operation-hashes`` chunk) on 2026-12-09, which had moved search
# and the nutrition panel to the two below (the old ones still answered, in the same shape). A refused one is
# replaced from the map (``graphql``).
HASH_ITEMS = "c508afc5ec327c479a58ec7c2b1137d421c99757a33a8f662ded27eee594fc52"
HASH_COLLECTION = "d919b46376102cdfc61a2a3e6dc6b79fff8aef79f1169edc77be5f1c0e8c7caa"
HASH_SEARCH = "b51473de9100a48f8e7078b61f6d7746a664f04a203c7c7cacf7c2eded2bb801"
HASH_NUTRITION = "f5fd637ff4bf69cda2d6b28ce1e529836a99300accf326e358a2d7aea882e6c0"  # ProductNutritionalInfo
HASH_LOCATION = "b80a5ef08c6fe88df0b9a2e78a099dd6141345b213df0f9f517803674b6eee94"
HASH_UPDATE_LOCATION = "81bb02547c0f4aafe480a766600e75210e9087516e9891e0105a5ce3a622d845"  # UpdateUserLocation


@dataclass
class Store:
    host: str
    slug: str
    label: str
    # Where the visitor is placed, when the site would otherwise place a guest by the caller's IP: a postal code
    # in the chain's head-office city, and how the output names it. None keeps the site's own placement.
    postal_code: str | None = None
    postal_place: str = ""
    limiter: ratelimit.DomainRateLimiter = field(
        default_factory=lambda: ratelimit.DomainRateLimiter(min_interval=2.0, jitter=JITTER)
    )
    transport: Transport = field(init=False)
    context: tuple[float, Context] | None = field(default=None, init=False)
    # query -> (monotonic time, location id, the answer): what page 1 was cut from, for the pages after it
    searches: dict[str, tuple[float, str, _Sections]] = field(default_factory=dict, init=False)
    # (monotonic time, URL) of the runtime script the last page read named: where the operation map is found
    runtime: tuple[float, str] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.transport = Transport(self.label, self.limiter, max_size=MAX_BODY, on_close=self._forget_context)

    def _forget_context(self) -> None:
        """The location context is read through a session: it goes when the session does, and so do the search
        answers read through it and the page it was read from."""
        self.context = None
        self.searches.clear()
        self.runtime = None

    @property
    def origin(self) -> str:
        return f"https://{self.host}"

    def url(self, path: str) -> str:
        return f"{self.origin}/store/{self.slug}{path}"


@dataclass(frozen=True)
class Context:
    shop_id: str
    zone_id: str
    postal_code: str
    location_id: str
    location: str | None  # the site's name and address for the location, when it gave one
    retailer: str
    placed: str = ""  # how the output names the postal code fetchaller placed the visitor at; "" for the site's own

    @property
    def store_line(self) -> str:
        """The store, and the visitor's postal code apart from it: that code is where the site places the shopper
        (its "Shopping in" code), not the store's address."""
        where = f"{self.location} (location {self.location_id})" if self.location else f"retailer location {self.location_id}"
        if self.placed:
            return (f"{self.retailer}, {where} -- the location the site assigns to postal code {self.postal_code} "
                    f"({self.placed}), where fetchaller places the visitor")
        return (f"{self.retailer}, {where} -- the location the site assigns with none selected to a visitor it "
                f"places at postal code {self.postal_code}")


STORES: dict[str, Store] = {
    s.host: s
    for s in (
        Store("shoponline.calgarycoop.com", "calgary-co-op", "Calgary Co-op"),
        # A Mississauga code, not the head office's own (rexall.ca lists that at L5N 0E3).
        Store("shop.rexall.ca", "rexall", "Rexall", "L5N5P9", "in Mississauga, Rexall's head-office city"),
    )
}

# Federated Co-op and other retailers sell on Instacart's own marketplace host: the same app, but the
# location and prices are the marketplace's, not a retailer's own storefront. Not read, and never rendered as
# the empty title-only shell the generic path draws for it.
MARKETPLACE_HOSTS = ("www.instacart.ca", "instacart.ca")
_MARKETPLACE = Store("www.instacart.ca", "", "Instacart marketplace")

_PRODUCT = re.compile(r"^/products/(?P<id>\d+)(?:-[^/]*)?/?$")
_COLLECTION = re.compile(r"^/collections/(?P<slug>[^/]+)/?$")
_SEARCH = re.compile(r"^/s/?$")
_STOREFRONT = re.compile(r"^/storefront/?$")


@dataclass(frozen=True)
class Target:
    store: Store
    kind: str  # "product" | "collection" | "search" | "storefront" | "unserved"
    product_id: str = ""
    slug: str = ""
    query: str = ""
    page: int = 1
    problem: str | None = None
    notes: tuple[str, ...] = ()
    path: str = ""  # the page's path after /store/<retailer>


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https"):
        return None
    if host in MARKETPLACE_HOSTS:
        if not re.match(r"^/store/[^/]+(?:/|$)", parts.path or ""):
            return None
        retailer = parts.path.split("/")[2]
        return Target(_MARKETPLACE, "unserved", problem=(
            f"{host}/store/{retailer}/ is Instacart's marketplace storefront, which is not read: its prices and "
            "delivery location are the marketplace's own and the page draws no products without the browser app. "
            "Calgary Co-op (shoponline.calgarycoop.com/store/calgary-co-op/) and Rexall (shop.rexall.ca/store/rexall/) "
            "are the Instacart storefronts served"))
    store = STORES.get(host)
    if store is None:
        return None
    m = re.match(r"^/store/(?P<slug>[^/]+)(?P<rest>/.*)?$", parts.path or "")
    if not m:
        return None
    if m["slug"] != store.slug:
        return Target(store, "unserved", problem=f"only /store/{store.slug}/ is served on {store.host}, not /store/{m['slug']}/")
    rest = m["rest"] or "/storefront"
    page = 1
    raw_page = (qs.get("page") or [""])[0]
    if raw_page:
        if not raw_page.isdecimal() or int(raw_page) < 1:
            return Target(store, "unserved", problem=f"page={raw_page!r} is not a page number; pages count from 1")
        page = int(raw_page)
    if found := _PRODUCT.match(rest):
        return Target(store, "product", product_id=found["id"], path=rest.rstrip("/"))
    if found := _COLLECTION.match(rest):
        ignored = sorted(k for k in qs if k != "page")
        notes = ()
        if ignored:
            notes = (f"The URL's {', '.join(ignored)} parameter{'s' if len(ignored) > 1 else ''} (sort or filter) "
                     f"{'are' if len(ignored) > 1 else 'is'} not applied.",)
        return Target(store, "collection", slug=unquote(found["slug"]), page=page, notes=notes)
    if _SEARCH.match(rest):
        query = " ".join((qs.get("k") or [""])[0].split())
        if not query:
            return Target(store, "unserved", problem=f"a {store.label} search needs a query (/store/{store.slug}/s?k=...)")
        ignored = sorted(k for k in qs if k not in ("k", "page"))
        notes = ()
        if ignored:
            notes = (f"The URL's {', '.join(ignored)} parameter{'s' if len(ignored) > 1 else ''} (sort or filter) "
                     f"{'are' if len(ignored) > 1 else 'is'} not applied.",)
        return Target(store, "search", query=query, page=page, notes=notes)
    if _STOREFRONT.match(rest):
        return Target(store, "storefront")
    return Target(store, "unserved", problem=(
        f"{rest} is not read (a content, account or cart page). Served: /products/<id>, /collections/<slug>, "
        f"/s?k=<query> and /storefront (the department list)"))


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- UPC


def restore_upc(raw: str | None) -> tuple[str | None, str | None, str | None]:
    """(upc, plu, note) from the site's lookup code ("UPC: 6563313281").

    The site drops every code's check digit and leading zeros, so a 10-12 digit code is a stem: completed with
    the GS1 check digit (twelve digits are an imported EAN-13's) and marked, by the shared rule, which also keeps
    store-assigned codes from being shown as UPCs. Five digits or fewer are a PLU or the store's own item code
    (``upc.short_code_kind``); 13-14 digits, and a code that kept its leading zero, are read as given."""
    text = (raw or "").strip()
    if not text:
        return None, None, None
    code = text.split(":", 1)[1].strip() if ":" in text else text
    if not code.isdecimal():
        return None, None, f"the site's lookup code {text!r} is not numeric and is not read as a UPC"
    if len(code.lstrip("0")) <= 5:
        return None, code.lstrip("0"), None
    if len(code) < 10:
        return None, None, f"the site's code {code} has an unexpected length ({len(code)} digits) and is not read as a UPC"
    # A code that still has its leading zero was not cut down by the site: read it as given.
    found = site_code(code, stems=not code.startswith("0"))
    return found.upc, None, found.note


# ---------------------------------------------------------------- page state


def _state(html: str) -> dict:
    found = re.search(r'<script id="node-apollo-state"[^>]*>(.*?)</script>', html or "", re.S)
    if not found:
        raise SourceError("the page carries no application state (not an Instacart storefront page)")
    try:
        data = json.loads(unquote(found.group(1)))
    except ValueError:
        raise SourceError("the page's application state is not readable JSON") from None
    if not isinstance(data, dict):
        raise SourceError("the page's application state has an unexpected shape")
    return data


def _entries(state: dict, op: str) -> list[dict]:
    value = state.get(op)
    return [v for v in value.values() if isinstance(v, dict)] if isinstance(value, dict) else []


def _location_label(entry: dict | None) -> str | None:
    loc = (entry or {}).get("retailerLocation") or {}
    view = loc.get("viewSection") or {}
    name = view.get("locationDisplayNameString")
    addr = view.get("address") or {}
    line = ", ".join(x for x in (addr.get("lineOneString"), addr.get("lineTwoString")) if x)
    if name and line:
        return f"{name}, {line}"
    return name or line or None


def read_context(store: Store, state: dict) -> Context:
    config = (_entries(state, "CurrentStoreConfiguration") or [{}])[0].get("currentStoreConfiguration") or {}
    user_loc = ((_entries(state, "GetLastUserLocation") or [{}])[0].get("lastUserLocation")) or {}
    shops = [
        s for e in _entries(state, "Shop") if isinstance(s := e.get("shop"), dict)
        and ((s.get("retailer") or {}).get("slug") in (None, store.slug))
    ]
    shop = next((s for s in shops if s.get("serviceType") == "delivery"), shops[0] if shops else None)
    if not shop or not user_loc.get("zoneId") or not user_loc.get("postalCode"):
        raise SourceError(f"{store.label}'s page carried no shop or location, so no prices can be read for it")
    location_id = str(shop.get("retailerLocationId") or "")
    label = _location_label((_entries(state, "GetRetailerLocationAddress") or [None])[0])
    name = (shop.get("retailer") or {}).get("name") or config.get("brandedName") or store.label
    postal = str(user_loc["postalCode"])
    placed = store.postal_place if store.postal_code and _postal(postal) == store.postal_code else ""
    return Context(str(shop["id"]), str(user_loc["zoneId"]), postal, location_id, label, name, placed)


def _postal(code: str) -> str:
    return "".join(code.split()).upper()


async def _get_page(store: Store, path: str, *, deadline: float, browser_solver, where: str):
    url = store.url(path)
    resp = await store.transport.get(url, deadline=deadline, browser_solver=browser_solver, where=where)
    if resp.status_code == 404:
        raise SourceError(f"{store.label} has no page at {url} (HTTP 404)")
    if resp.status_code >= 400:
        raise SourceError(f"{store.label} answered HTTP {resp.status_code} for {url}")
    if runtime := _runtime_url(resp.text):
        store.runtime = (time.monotonic(), runtime)
    return resp


# ---------------------------------------------------------------- the app's operation map


@dataclass
class _OperationMap:
    """The app's persisted-query hashes as last read (operation name -> hash), shared by both hosts."""

    hashes: dict[str, str] = field(default_factory=dict)
    read_at: float | None = None  # monotonic time the last read began
    failure: str | None = None  # why the last read gave no map
    reading: bool = False  # a read is under way (another request was refused meanwhile)


_OPERATIONS = _OperationMap()
_RUNTIME_SRC = re.compile(r'<script\b[^>]*\bsrc="([^"]+/runtime\.[^"/]*\.js)"')
# The app's static CDN: the only host its scripts are read from. These requests skip fetch's SSRF check, so a
# page naming any other host is refused, not followed (the one the recorded Calgary Co-op page names, 2026-12-09).
CDN_HOSTS = frozenset({"d2guulkeunn7d8.cloudfront.net"})


def _asset_url(url: str) -> str | None:
    """``url`` when it is an https address on the app's CDN (``CDN_HOSTS``), else None."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.port is not None or (parts.hostname or "") not in CDN_HOSTS:
        return None
    return url


def _runtime_url(html: str | None) -> str | None:
    """The runtime script the page names (an https address; whether its host may be read is checked on use)."""
    found = _RUNTIME_SRC.search(html or "")
    return found.group(1) if found and urlsplit(found.group(1)).scheme == "https" else None


def operation_map_url(runtime_url: str, js: str) -> str:
    """The ``operation-hashes`` chunk's address, as the app's runtime script builds it: its public path, the
    chunk's name, ``-``, its content hash and the chunk suffix. SourceError says which part is missing."""
    named = re.search(r'(\d+):"operation-hashes"', js)
    template = re.search(r'\+"-"\+\(\{([^{}]*)\}\)\[[\w$]+\]\+"([^"]*\.js)"', js)
    public = re.search(r'\.p="([^"]+)"', js)
    if not named or not template or not public:
        raise SourceError("the app's runtime script no longer names its operation-hashes chunk in the expected form")
    digest = re.search(r'(?<![\w$])' + named.group(1) + r':"([0-9a-f]+)"', template.group(1))
    if not digest:
        raise SourceError("the app's runtime script gives no content hash for its operation-hashes chunk")
    url = _asset_url(urljoin(runtime_url, public.group(1)) + f"operation-hashes-{digest.group(1)}{template.group(2)}")
    if url is None or urlsplit(url).hostname != urlsplit(runtime_url).hostname:
        raise SourceError("the app's runtime script places its operation-hashes chunk off its own CDN host")
    return url


def parse_operation_map(js: str) -> dict[str, str]:
    """Operation name -> persisted-query hash, from the ``operation-hashes`` chunk."""
    return dict(re.findall(r'"([A-Za-z_]\w*)":"([0-9a-f]{64})"', js or ""))


async def _asset(store: Store, url: str, *, deadline: float, browser_solver) -> str:
    """A script of the app, loaded as a page of the store loads it (the CDN gets the page's origin as Referer)."""
    resp = await store.transport.get(url, deadline=deadline, browser_solver=browser_solver,
                                     where=f"{store.label} app script", referer=store.url("/storefront"))
    if resp.status_code != 200:
        raise SourceError(f"{url} answered HTTP {resp.status_code}")
    return resp.text or ""


async def read_operation_map(store: Store, *, deadline: float, browser_solver) -> dict[str, str]:
    """The app's current operation map: the runtime script named by the last page read (the storefront page is
    read when there is none from this session), then the chunk it names. SourceError says how far it got."""
    runtime = store.runtime[1] if store.runtime and time.monotonic() - store.runtime[0] < CONTEXT_TTL else None
    if runtime is None:
        resp = await _get_page(store, "/storefront", deadline=deadline, browser_solver=browser_solver, where=store.label)
        runtime = _runtime_url(resp.text)
        if runtime is None:
            raise SourceError("the storefront page names no runtime script")
    if _asset_url(runtime) is None:
        raise SourceError(f"the page loads its runtime script from {urlsplit(runtime).hostname or runtime}, not the "
                          f"app's CDN ({', '.join(sorted(CDN_HOSTS))}); it is not read")
    chunk = operation_map_url(runtime, await _asset(store, runtime, deadline=deadline, browser_solver=browser_solver))
    hashes = parse_operation_map(await _asset(store, chunk, deadline=deadline, browser_solver=browser_solver))
    if not hashes:
        raise SourceError(f"{chunk} carries no operation hashes")
    log(f"instacart_stores {store.label}: read the app's operation map ({len(hashes)} operations) from {chunk}")
    return hashes


def _map_read_time(store: Store) -> float:
    """Seconds of the caller's time a map read needs at worst: its first script waits for the store limiter's next
    slot, the second for the slot after that (the first arrives within the interval: 45 KB, 0.1-0.3 s live), and the
    second must still have ``MIN_REQUEST_BUDGET`` to run."""
    limiter = store.transport.limiter
    return limiter.seconds_until_slot() + JITTER[1] + limiter.min_interval + JITTER[1] + MIN_REQUEST_BUDGET


async def _hash_after_refusal(store: Store, op: str, refused: str, *, deadline: float,
                              browser_solver) -> tuple[str | None, str]:
    """(the app's current hash for ``op``, or None and why there is none). The map is read when the last read
    began ``MAP_INTERVAL`` or longer ago, and only when the caller's time covers it: a read cut short by the deadline
    would spend the allowance for nothing; otherwise the last read's hashes are all there is."""
    ops = _OPERATIONS
    now = time.monotonic()
    if ops.read_at is None or now - ops.read_at >= MAP_INTERVAL:
        need = _map_read_time(store)
        if deadline - now < need:
            return None, (f"reading the app's operation map needs about {need:.0f}s of the timeout and "
                          f"{max(0.0, deadline - now):.0f}s is left; raise the timeout")
        ops.read_at, ops.reading = now, True
        try:
            ops.hashes, ops.failure = await read_operation_map(store, deadline=deadline, browser_solver=browser_solver), None
        except SourceError as exc:
            ops.failure = str(exc)
            log(f"instacart_stores {store.label}: the app's operation map could not be read: {exc}")
        finally:
            ops.reading = False
    current = ops.hashes.get(op)
    if current and current != refused:
        return current, ""
    if ops.reading:
        return None, "another request is reading the app's operation map; ask again shortly"
    later = f"it is read at most once every {MAP_INTERVAL / 60:.0f} minutes (next in {max(1, round((ops.read_at + MAP_INTERVAL - now) / 60))} min)"
    if ops.failure:
        return None, f"the app's operation map could not be read ({ops.failure}); {later}"
    if current:
        return None, f"the app's current operation map names that same hash; {later}"
    return None, f"the app's current operation map does not name {op}; {later}"


async def get_context(store: Store, *, deadline: float, browser_solver, force: bool = False) -> Context:
    """The store's location context. It is cached with its session (the page sets the guest cookie that
    /graphql needs), and re-read from the storefront page when stale or refused."""
    now = time.monotonic()
    if store.context and not force and now - store.context[0] < CONTEXT_TTL:
        return await _named(store, store.context[1], deadline=deadline, browser_solver=browser_solver)
    ctx, _ = await _storefront(store, deadline=deadline, browser_solver=browser_solver)
    return await _named(store, ctx, deadline=deadline, browser_solver=browser_solver)


async def _place(store: Store, *, deadline: float, browser_solver) -> None:
    """Places the guest at the store's ``postal_code``, as the site's own location picker does."""
    await graphql(store, "UpdateUserLocation", {"postalCode": store.postal_code}, HASH_UPDATE_LOCATION,
                  deadline=deadline, browser_solver=browser_solver, retry=False, referer=store.url("/storefront"),
                  mutation=True)


async def _storefront(store: Store, *, deadline: float, browser_solver) -> tuple[Context, dict]:
    """The storefront page's location context and state. A store with a ``postal_code`` whose page comes back placed
    elsewhere (the site places a new guest by the caller's IP) has its guest placed there and the page read again; a
    page still placed elsewhere is an error. The page comes first: the site refuses the placement as "Not
    Authenticated" until a page has made the session's guest (2026-12-10)."""
    for attempt in range(2):
        resp = await _get_page(store, "/storefront", deadline=deadline, browser_solver=browser_solver,
                               where=store.label)
        state = _state(resp.text)
        ctx = read_context(store, state)
        if not store.postal_code or ctx.placed:
            return ctx, state
        if attempt == 0:
            await _place(store, deadline=deadline, browser_solver=browser_solver)
    # Never name where the site kept the visitor: it picks that from the caller's IP, so it is the server's location
    raise SourceError(f"{store.label} kept the visitor at another postal code after fetchaller placed it at "
                      f"{store.postal_code} ({store.postal_place}), so its prices are not read")


async def _named(store: Store, ctx: Context, *, deadline: float, browser_solver) -> Context:
    """``ctx`` with the site's name for its location when the page did not carry it, remembered with it."""
    known = store.context[1] if store.context and store.context[1].location_id == ctx.location_id else None
    if ctx.location is None and known is not None and known.location:
        ctx = replace(ctx, location=known.location)  # named by an earlier read: no request spent on it again
    elif ctx.location is None and ctx.location_id:
        label = await _location_name(store, ctx, deadline=deadline, browser_solver=browser_solver)
        ctx = replace(ctx, location=label)
    previous = store.context[0] if store.context and store.context[1].location_id == ctx.location_id else None
    store.context = (previous if previous is not None and ctx.location is None else time.monotonic(), ctx)
    return ctx


async def _location_name(store: Store, ctx: Context, *, deadline: float, browser_solver) -> str | None:
    """The site's name for the location. It costs a request, so it is skipped (the location id still
    names the store) when too little of the caller's time is left to afford it."""
    if deadline - time.monotonic() < NAME_BUDGET:
        return None
    try:
        data = await graphql(store, "GetRetailerLocationAddress", {"id": ctx.location_id}, HASH_LOCATION,
                             deadline=deadline, browser_solver=browser_solver, retry=False,
                             referer=store.url("/storefront"))
    except SourceError:
        return None  # the name is a label; the location id still names the store
    return _location_label(data)


def _hash_refused(error: dict) -> bool:
    """An error answering a hash the server does not hold. This server says ``PersistedQueryNotSupported`` (HTTP 400,
    2026-12-09); ``PersistedQueryNotFound`` is Apollo's usual name for it."""
    code = str((error.get("extensions") or {}).get("code") or "")
    message = str(error.get("message") or "")
    return code in ("PERSISTED_QUERY_NOT_FOUND", "PERSISTED_QUERY_NOT_SUPPORTED") or message in (
        "PersistedQueryNotFound", "PersistedQueryNotSupported")


async def graphql(store: Store, op: str, variables: dict, sha: str, *, deadline: float, browser_solver,
                  retry: bool = True, referer: str | None = None, mutation: bool = False) -> dict:
    """One persisted query, made for the page ``referer``, with the app's current hash for ``op`` once its
    operation map has been read (``sha``, the pinned one, before that): a GET, or a POST for a ``mutation`` (as the
    app sends them). A refused session is re-established once from the storefront page; a refused hash is replaced
    once from the app's operation map."""
    sha = _OPERATIONS.hashes.get(op, sha)
    where = f"{store.label} {op}"
    reauthenticated = rehashed = False
    while True:
        ext = {"persistedQuery": {"version": 1, "sha256Hash": sha}}
        compact = {"separators": (",", ":")}
        try:
            if mutation:
                body = json.dumps({"operationName": op, "variables": variables, "extensions": ext}, **compact)
                resp = await store.transport.request(
                    "POST", f"{store.origin}/graphql?operationName={op}", deadline=deadline,
                    browser_solver=browser_solver, where=where, referer=referer, body=body,
                    headers={"Content-Type": "application/json", "Accept": "*/*"})
            else:
                url = (f"{store.origin}/graphql?operationName={op}"
                       f"&variables={quote(json.dumps(variables, **compact), safe='')}"
                       f"&extensions={quote(json.dumps(ext, **compact), safe='')}")
                resp = await store.transport.get(url, deadline=deadline, browser_solver=browser_solver, where=where,
                                                 referer=referer)
        except SourceError as exc:
            if rehashed:  # the map was read in this call and its hash is kept: the next call goes straight to it
                raise SourceError(f"{exc}. The app's current hash for {op} was read from its operation map and is "
                                  "kept, so asking again needs no map read") from None
            raise
        try:
            body = json.loads(resp.text or "")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise SourceError(f"{where} answered HTTP {resp.status_code} without JSON")
        errors = [e for e in body.get("errors") or [] if isinstance(e, dict)]
        messages = [str(e.get("message")) for e in errors]
        if any("Not Authenticated" in m for m in messages):
            if retry and not reauthenticated:
                reauthenticated = True
                await get_context(store, deadline=deadline, browser_solver=browser_solver, force=True)
                continue
            raise SourceError(f"{where} was refused as not authenticated, even after re-reading the storefront page")
        if any(_hash_refused(e) for e in errors):
            why = "the hash read from the app's operation map was refused too"
            if not rehashed:
                rehashed = True
                current, why = await _hash_after_refusal(store, op, sha, deadline=deadline, browser_solver=browser_solver)
                if current:
                    log(f"instacart_stores {where}: hash {sha[:12]}... refused; asking again with {current[:12]}... "
                        "from the app's operation map")
                    sha = current
                    continue
            raise SourceError(f"{store.label} no longer knows the persisted query {op} ({sha[:12]}...), and {why}")
        if messages and not body.get("data"):
            raise SourceError(f"{where} failed: {'; '.join(messages)[:300]}")
        if resp.status_code >= 400:
            raise SourceError(f"{where} answered HTTP {resp.status_code}")
        data = body.get("data")
        if not isinstance(data, dict):
            raise SourceError(f"{where} answered without data")
        return data


# ---------------------------------------------------------------- items


def _text(value) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _price_parts(item: dict) -> dict:
    price = (item.get("price") or {}).get("viewSection") or {}
    card = price.get("itemCard") or {}
    detail = price.get("itemDetails") or {}
    badge = price.get("badge") or {}
    unit = _text(detail.get("pricePerUnitString")) or _text(card.get("pricePerUnitString"))
    pricing_unit = _text(card.get("pricingUnitString")) or _text(detail.get("pricingUnitString"))
    if pricing_unit and pricing_unit.startswith("$"):
        unit = pricing_unit  # weight-priced: "$5.49 / kg" is the price; "About $1.02 each" is only the estimate
    return {
        "price": _text(card.get("priceString")) or _text(price.get("priceString")),
        "was": _text(card.get("plainFullPriceString")) or _text(detail.get("fullPriceString")) or _text(price.get("fullPriceString")),
        "unit": unit,
        "offer": _text(badge.get("offerLabelString")),
        "ends": _sale_end(_text(detail.get("saleDisclaimerString"))),
        "promotions": len(price.get("itemPromotions") or []) + len(item.get("comboPromotions") or []),
    }


def _sale_end(text: str | None) -> str | None:
    """The site's sale end. One it words relative to now ("Sale ends in 2 days") is kept with the time it was
    read, so it is never mistaken for a date."""
    if text and re.search(r"(?i)\bin\s+\d+\s*(?:min|hr|hour|day|week)", text):
        return f"{text} (as of {datetime.now(UTC).strftime('%Y-%m-%d %H:%M')} UTC)"
    return text


def _availability(item: dict) -> str | None:
    avail = item.get("availability") or {}
    label = _text((avail.get("viewSection") or {}).get("stockLevelLabelString"))
    if label:
        return label
    if avail.get("available") is True:
        return "Available (no stock level given)"
    if avail.get("available") is False:
        return "Not available"
    return None


def _product_url(store: Store, item: dict) -> str | None:
    slug = _text(item.get("evergreenUrl"))
    pid = item.get("productId")
    if slug:
        return store.url(f"/products/{slug}")
    return store.url(f"/products/{pid}") if pid else None


def item_row(store: Store, item: dict) -> ListingRow:
    parts = _price_parts(item)
    upc, plu, upc_note = restore_upc((item.get("viewSection") or {}).get("retailerLookupCodeString"))
    notes: list[str] = []
    if parts["offer"]:
        notes.append(f"Sale: {parts['offer']}")
    if parts["ends"]:
        notes.append(parts["ends"])
    if parts["price"] and "(est.)" in parts["price"]:
        notes.append("sold by weight; the price is the estimate for one piece")
    if "storeBrand" in (item.get("tags") or []):
        notes.append("store brand")
    if parts["promotions"]:
        notes.append(f"carries {parts['promotions']} promotion(s) this listing does not itemise")
    if upc_note and not upc:
        notes.append(upc_note)  # a PLU, a store-assigned code or an unreadable one: why there is no UPC
    name = _text(item.get("name")) or "-"
    brand = _text(item.get("brandName"))
    return ListingRow(
        name=name, url=_product_url(store, item), price=parts["price"], was_price=parts["was"] if parts["was"] and parts["was"] != parts["price"] else None,
        unit_price=parts["unit"], size=_text(item.get("size")), brand=brand,
        upc=upc or (short_code_label(plu) if plu else None), availability=_availability(item), notes=notes,
    )


async def hydrate(store: Store, ctx: Context, ids: list[str], *, deadline: float, browser_solver,
                  referer: str | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for start in range(0, len(ids), PAGE_SIZE):
        chunk = ids[start:start + PAGE_SIZE]
        data = await graphql(
            store, "Items", {"ids": chunk, "shopId": ctx.shop_id, "zoneId": ctx.zone_id, "postalCode": ctx.postal_code},
            HASH_ITEMS, deadline=deadline, browser_solver=browser_solver, referer=referer,
        )
        for item in data.get("items") or []:
            if isinstance(item, dict) and item.get("id"):
                out[item["id"]] = item
    return out


def _dedupe(ids) -> list[str]:
    seen: dict[str, None] = {}
    for i in ids:
        if isinstance(i, str) and i:
            seen.setdefault(i)
    return list(seen)


def _page_url(store: Store, path: str, params: dict, page: int) -> str:
    query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params.items())
    query += ("&" if query else "") + f"page={page}"
    return f"{store.url(path)}?{query}"


_FLOOR_COUNTS = {500, 1000, 2000, 2500, 5000, 10000}


def _slice(ids: list[str], page: int) -> list[str]:
    return ids[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]


def _completed(item: dict) -> bool:
    """True when the row's UPC was completed from a stem rather than given whole."""
    upc, _, note = restore_upc((item.get("viewSection") or {}).get("retailerLookupCodeString"))
    return bool(upc and note and "without its check digit" in note)


async def _rows(store: Store, ctx: Context, page_ids: list[str], *, deadline: float, browser_solver,
                referer: str) -> tuple[list[ListingRow], int, int]:
    """(rows, ids with no details, UPCs completed from a stem)."""
    items = await hydrate(store, ctx, page_ids, deadline=deadline, browser_solver=browser_solver, referer=referer)
    rows = [
        item_row(store, items[i]) if i in items
        else ListingRow(name="-", url=None, notes=[f"the site listed {i} but returned no details for it"])
        for i in page_ids
    ]
    completed = sum(1 for i in page_ids if i in items and _completed(items[i]))
    return rows, sum(1 for i in page_ids if i not in items), completed


async def read_collection(target: Target, *, deadline: float, browser_solver=None) -> dict:
    store = target.store
    ctx = await get_context(store, deadline=deadline, browser_solver=browser_solver)
    variables = {"shopId": ctx.shop_id, "postalCode": ctx.postal_code, "zoneId": ctx.zone_id, "slug": target.slug,
                 "filters": [], "first": 1, "showDebugInfo": False, "ignoreAvailability": False}
    page_url = store.url(f"/collections/{quote(target.slug)}")
    data = await graphql(store, "CollectionProducts", variables, HASH_COLLECTION, deadline=deadline,
                         browser_solver=browser_solver, referer=page_url)
    cp = data.get("collectionProducts") or {}
    collection = cp.get("collection")
    listed = [i for i in cp.get("itemIds") or [] if isinstance(i, str) and i]
    ids = _dedupe(listed)
    # An unknown slug answers 200 with a placeholder collection: id "0", no name, no slug, no ids.
    if not collection or str(collection.get("id") or "0") == "0" or not (collection.get("slug") or collection.get("name")):
        return {"error": f"{store.label} has no collection {target.slug!r} (it answered 200 with an empty placeholder)"}
    total = len(ids)
    page_ids = _slice(ids, target.page)
    if target.page > 1 and not page_ids:
        return {"error": f"{store.label}'s collection {target.slug!r} has no page {target.page} "
                         f"({total} products, {max(1, -(-total // PAGE_SIZE))} pages of {PAGE_SIZE})"}
    rows, missing, completed = await _rows(store, ctx, page_ids, deadline=deadline, browser_solver=browser_solver,
                                           referer=page_url)
    notes = [f"{PAGE_SIZE} rows per page (fetchaller's paging; the site itself scrolls)."]
    if repeats := _repeats_note("shelf lists {} ids", len(listed), total):
        notes.append(repeats)
    notes += _row_notes(store, rows, missing, completed)
    notes += list(target.notes)
    if total == 0:
        notes.append("The collection exists and holds no products.")
    listing = Listing(
        title=f"{store.label} collection: {_text(collection.get('name')) or target.slug}",
        kind="category", source=f"{store.label} (Instacart storefront GraphQL: CollectionProducts, Items)",
        store=ctx.store_line, rows=rows, total=total, page=target.page, page_size=PAGE_SIZE,
        next_url=_page_url(store, f"/collections/{quote(target.slug)}", {}, target.page + 1)
        if target.page * PAGE_SIZE < total else None,
        notes=notes, total_is_floor=total in _FLOOR_COUNTS,
    )
    return {"content": render_listing(listing)}


def _row_notes(store: Store, rows: list[ListingRow], missing: int, completed: int) -> list[str]:
    notes = []
    shown = sum(1 for r in rows if r.upc and not r.upc.startswith(("PLU", "store code")))
    if completed:
        which = "The UPCs" if completed == shown else f"{completed} of the {shown} UPCs"
        notes.append(f"{which} are completed from the site's lookup codes, which omit the check digit and leading "
                     "zeros" + ("." if completed == shown else "; the others are as the site gives them."))
    if rows and not any(r.upc for r in rows):
        notes.append(f"{store.label} gives no UPC for these items (shown as -).")
    if missing:
        notes.append(f"{missing} ids on this page were listed by the site but returned no item details; they are rows with no values.")
    return notes


def _repeats_note(what: str, slots: int, total: int) -> str | None:
    """Says how many of the site's ``slots`` ("result grids hold 180 slots") repeat a product listed once."""
    repeats = slots - total
    if repeats <= 0:
        return None
    verb = "repeats an earlier one and is" if repeats == 1 else "repeat an earlier one and are"
    return f"The site's {what.format(slots)} for {total} products: {repeats} {verb} not listed again."


@dataclass
class _Sections:
    ids: list[str]  # result ids, each once, in the site's order
    slots: int  # result grid slots, repeats included
    related: int  # "Related items" after the results
    sponsored: int  # sponsored display placements
    heading: str | None  # the heading the site put over the results
    carousel: int  # ids only in carousels among the results, not in the grid
    shown_before_more: int | None  # results above a mid-list "Load more", when results follow it


def _search_sections(placements: list) -> _Sections:
    """The answer's sections. "Load more" sits mid-list and the same answer carries every result after it
    (the app has no load-more request and the search has no cursor), so it hides nothing from this read."""
    section, heading = "results", None
    results: list[str] = []
    carousel: list[str] = []
    related: list[str] = []  # the related grids repeat products across grids, as the result grids do
    sponsored = 0
    before_more: int | None = None
    for p in placements:
        c = (p or {}).get("content") or {}
        kind = c.get("__typename") or ""
        if kind.endswith("ItemGridHeader"):
            sections = (((c.get("viewSection") or {}).get("titleFormattedAttributesString") or {}).get("sections") or [{}])
            text = (sections[0] or {}).get("text") or ""
            if text.lower().startswith("related"):
                section = "related"
            elif text:
                heading = heading or text
        elif kind.endswith("ItemGrid"):
            ids = c.get("itemIds") or []
            if section == "results":
                results += ids
            else:
                related += ids
        elif kind.endswith("Carousel") and section == "results":
            carousel += c.get("itemIds") or []
        elif kind.startswith("AdsSearch"):
            sponsored += 1
        elif kind.endswith("LoadMore") and section == "results" and before_more is None:
            before_more = len(_dedupe(results))
    ids = _dedupe(results)
    grid = set(ids)
    return _Sections(
        ids=ids, slots=len([i for i in results if isinstance(i, str) and i]), related=len(_dedupe(related)),
        sponsored=sponsored,
        heading=heading, carousel=len([i for i in _dedupe(carousel) if i not in grid]),
        shown_before_more=before_more if before_more is not None and len(ids) > before_more else None,
    )


async def read_search(target: Target, *, deadline: float, browser_solver=None) -> dict:
    store, query = target.store, target.query
    ctx = await get_context(store, deadline=deadline, browser_solver=browser_solver)
    variables = {
        "action": None, "query": query, "pageViewId": str(uuid.uuid4()), "elevatedProductId": None,
        "searchSource": "search", "filters": [], "disableReformulation": False, "disableLlm": False,
        "forceInspiration": False, "orderBy": "bestMatch", "clusterId": None, "includeDebugInfo": False,
        "clusteringStrategy": None, "contentManagementSearchParams": {"itemGridColumnCount": 5},
        "shopId": ctx.shop_id, "postalCode": ctx.postal_code, "zoneId": ctx.zone_id, "first": 4,
    }
    page_url = store.url(f"/s?k={quote(query)}")
    kept = store.searches.get(query)
    if (target.page > 1 and kept and kept[1] == ctx.location_id
            and time.monotonic() - kept[0] < CONTEXT_TTL):
        found, order_note = kept[2], (
            "Rows continue the search answer the first page was cut from: the site orders its results differently "
            "from one read to the next, so a new read could repeat or leave out rows.")
    else:
        data = await graphql(store, "SearchResultsPlacements", variables, HASH_SEARCH, deadline=deadline,
                             browser_solver=browser_solver, referer=page_url)
        placements = (data.get("searchResultsPlacements") or {}).get("placements")
        if not isinstance(placements, list):
            return {"error": f"{store.label}'s search for {query!r} answered without placements"}
        found = _search_sections(placements)
        store.searches.pop(query, None)
        store.searches[query] = (time.monotonic(), ctx.location_id, found)
        while len(store.searches) > SEARCHES_KEPT:
            store.searches.pop(next(iter(store.searches)))
        order_note = None if target.page == 1 else (
            "This page comes from a new read of the search: the site orders its results differently from one read "
            "to the next, so it can repeat or leave out rows of a page read before. Read page 1 first and the "
            f"pages after it within {CONTEXT_TTL / 60:.0f} minutes to page through one answer.")
    ids, heading = found.ids, found.heading
    total = len(ids)
    page_ids = _slice(ids, target.page)
    if target.page > 1 and not page_ids:
        return {"error": f"{store.label}'s search for {query!r} has no page {target.page} "
                         f"({total} results, {max(1, -(-total // PAGE_SIZE))} pages of {PAGE_SIZE})"}
    rows, missing, completed = await _rows(store, ctx, page_ids, deadline=deadline, browser_solver=browser_solver,
                                           referer=page_url)
    notes = [
        "The search is typo-tolerant.",
        f"{PAGE_SIZE} rows per page (fetchaller's paging; the site's search has no pages).",
    ]
    if order_note:
        notes.append(order_note)
    if heading and f'"{query.lower()}"' not in heading.lower():
        notes.append(f"The site headed these results {heading!r}, not the query as typed.")
    if found.shown_before_more is not None:
        notes.append(f"The site shows the first {found.shown_before_more} results and reveals the rest with "
                     f"\"Load more\"; its answer carries all {total}, and all are listed here.")
    if repeats := _repeats_note("result grids hold {} slots", found.slots, total):
        notes.append(repeats)
    if found.related:
        notes.append(f"The site appends {found.related} \"Related items\" after the results; they are not results and "
                     "are not listed.")
    if found.carousel:
        notes.append(f"{found.carousel} more item(s) appear only in carousels among the results (suggestions, not grid "
                     "results) and are not listed.")
    if found.sponsored:
        notes.append(f"{found.sponsored} sponsored display placement(s) are not listed.")
    if total == 0:
        notes.append(f"{store.label} has no products matching this query.")
    notes += _row_notes(store, rows, missing, completed)
    notes += list(target.notes)
    listing = Listing(
        title=f"{store.label} search: {query}", kind="search",
        source=f"{store.label} (Instacart storefront GraphQL: SearchResultsPlacements, Items)",
        store=ctx.store_line, rows=rows, total=total, page=target.page, page_size=PAGE_SIZE,
        next_url=_page_url(store, "/s", {"k": query}, target.page + 1) if target.page * PAGE_SIZE < total else None,
        notes=notes, query=query,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- product page

_PLACEHOLDER = re.compile(r"(?i)\b(?:please\s+)?(?:read|see|refer\s+to)\b[^.]{0,30}\b(?:product\s+)?(?:label|package|packaging)\b")


def _sections(view: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for sec in view.get("productDetailSections") or view.get("detailSections") or []:
        head, body = _text(sec.get("headerString")), _text(sec.get("bodyString"))
        if head and body:
            out.setdefault(head, body)
    return out


def _no_info(store: Store, body: str) -> str:
    """A section that only tells the shopper to read the package says nothing about the item."""
    if _PLACEHOLDER.search(body) and len(body) < 80:
        return f"{store.label} gives only {body!r}, which says nothing about this item."
    return body


def _nutrients(attrs) -> tuple[list[Nutrient], float | None]:
    nutrients: list[Nutrient] = []
    calories = None
    names = {"Carbs": "Carbohydrate", "Sat Fat": "Saturated fat", "Fiber": "Fibre", "Fibre": "Fibre"}
    for a in attrs or []:
        v = (a or {}).get("viewSection") or {}
        label, raw = _text(v.get("longLabelString")), _text(v.get("valueString"))
        if not label or raw is None:
            continue
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        if label == "Calories":
            calories = value
        else:
            nutrients.append(Nutrient(names.get(label, label), value, _text(v.get("unitString")) or "", None))
    return nutrients, calories


# (name, value field, unit, %DV field in viewSection); the panel behind the page's "All nutrition info" link
_PANEL = (
    ("Fat", "fat", "totalFatValueString", "totalFatPctString"),
    ("Saturated fat", "saturatedFat", "saturatedFatValueString", "saturatedFatPctString"),
    ("Trans fat", "transFat", "transFatValueString", None),
    ("Polyunsaturated fat", "polyunsaturatedFat", "polyunsaturatedFatValueString", None),
    ("Monounsaturated fat", "monounsaturatedFat", "monounsaturatedFatValueString", None),
    ("Cholesterol", "cholesterol", "cholesterolValueString", "cholesterolPctString"),
    ("Sodium", "sodium", "sodiumValueString", "sodiumPctString"),
    ("Carbohydrate", "carbohydrate", "carbohydrateValueString", "carbohydratePctString"),
    ("Fibre", "fiber", "fiberValueString", "fiberPctString"),
    ("Sugars", "sugars", "sugarsValueString", None),
    ("Added sugars", "addedSugars", "addedSugarsValueString", "addedSugarsPctString"),
    ("Protein", "protein", "proteinValueString", None),
)


def parse_panel(data: dict) -> tuple[list[Nutrient], float | None, str | None, float | None, str | None] | None:
    """(nutrients, calories, serving size, serving grams, servings per container) from a
    ``ProductNutritionalInfo`` answer, or None when it carries no panel. A null field is not given."""
    info = ((data.get("productNutritionalInfo") or {}).get("nutritionalInfo")) if isinstance(data, dict) else None
    if not isinstance(info, dict):
        return None
    view = info.get("viewSection") or {}
    nutrients: list[Nutrient] = []
    for name, key, unit_key, pct_key in _PANEL:
        value = info.get(key)
        if not isinstance(value, (int, float)):
            continue
        unit = re.sub(r"^[\d.,\s]+", "", str(view.get(unit_key) or "")).strip() or "g"
        pct = None
        if pct_key and (m := re.match(r"\s*(\d+(?:\.\d+)?)\s*%", str(view.get(pct_key) or ""))):
            pct = float(m.group(1))
        nutrients.append(Nutrient(name, float(value), unit, pct))
    calories = info.get("calories") if isinstance(info.get("calories"), (int, float)) else None
    if not nutrients and calories is None:
        return None
    nutrients += [Nutrient(m, None, "", None) for m in missing_macros(nutrients)]  # absent: "-", never dropped
    serving = _text(info.get("servingSize"))
    grams = None
    if serving and (g := re.search(r"\((\d+(?:\.\d+)?)\s*g\)", serving)):
        grams = float(g.group(1))
    per = info.get("servingsPerContainer")
    return nutrients, calories, serving, grams, (str(per) if per not in (None, "") else None)


_ALLERGEN_LINE = re.compile(
    r"(?im)^[ \t]*(?:contains|may contain)\b[^\n]*$|^[^\n]*\b(?:manufactured|made|produced|processed)\b[^\n]*"
    r"\b(?:equipment|facility|facilities|plant)\b[^\n]*\b(?:contain|process|handl)[^\n]*$"
)


def allergen_statement(*texts: str | None) -> str | None:
    """The page's own "Contains:" / "May contain" / shared-equipment lines, in order and without repeats."""
    found: dict[str, str] = {}
    for text in texts:
        for m in _ALLERGEN_LINE.finditer(text or ""):
            line = " ".join(m.group(0).split())
            found.setdefault(line.lower(), line)
    return " ".join(found.values()) or None


def _find_item(state: dict, product_id: str) -> dict | None:
    for op in ("Items", "ItemsByProductIds"):
        for entry in _entries(state, op):
            for item in entry.get("items") or entry.get("shopItems") or []:
                if isinstance(item, dict) and str(item.get("productId")) == product_id:
                    return item
    return None


def _find_detail(state: dict, product_id: str) -> dict | None:
    for key, entry in (state.get("ItemDetailData") or {}).items():
        if f'"productId":"{product_id}"' in key.replace(" ", "") and isinstance(entry, dict):
            return entry.get("itemDetail")
    return None


async def _placed_page(store: Store, path: str, *, deadline: float, browser_solver) -> dict:
    """The page's state, drawn where fetchaller places the visitor. The guest is placed in one cookie jar, and the
    transport keeps one per solver (a read goes through the solver's after a challenge), so a cached context says
    nothing about the jar this read used: a page drawn elsewhere has that jar's guest placed and is read once more."""
    for attempt in range(2):
        resp = await _get_page(store, path, deadline=deadline, browser_solver=browser_solver, where=store.label)
        state = _state(resp.text)
        drawn = read_context(store, state)
        if drawn.placed:
            return state
        if attempt == 0:
            log(f"instacart_stores {store.label}: {path} was drawn for another postal code; placing the guest again")
            await get_context(store, deadline=deadline, browser_solver=browser_solver, force=True)
    raise SourceError(f"{store.label}'s product page was drawn for another postal code, not "
                      f"{store.postal_code} ({store.postal_place}) where fetchaller placed the visitor, even after "
                      "placing it again; not read")


async def read_product(target: Target, *, deadline: float, browser_solver=None) -> dict:
    store, pid = target.store, target.product_id
    if store.postal_code:  # the page is drawn for where the visitor is placed: place it first
        await get_context(store, deadline=deadline, browser_solver=browser_solver)
        state = await _placed_page(store, target.path, deadline=deadline, browser_solver=browser_solver)
    else:
        resp = await _get_page(store, target.path, deadline=deadline, browser_solver=browser_solver, where=store.label)
        state = _state(resp.text)
    item = _find_item(state, pid)
    detail = _find_detail(state, pid)
    if item is None:
        return {"error": f"{store.label}'s page for product {pid} carried no item data (the item is not sold at this location)"}
    ctx = await _named(store, read_context(store, state), deadline=deadline, browser_solver=browser_solver)
    view = (detail or {}).get("viewSection") or {}
    sections = _sections(view)
    parts = _price_parts(item)
    upc, plu, upc_note = restore_upc((item.get("viewSection") or {}).get("retailerLookupCodeString"))
    notes = []
    if parts["offer"]:
        notes.append(f"Sale: {parts['offer']}")
    if parts["ends"]:
        notes.append(parts["ends"])
    if parts["price"] and "(est.)" in parts["price"]:
        notes.append("Sold by weight: the price is the estimate for one piece.")
    if parts["promotions"]:
        notes.append(f"The item carries {parts['promotions']} promotion(s) this page does not itemise.")
    was = parts["was"] if parts["was"] != parts["price"] else None
    offer = Offer(price=parts["price"], was_price=was, unit_price=parts["unit"], store=ctx.store_line,
                  availability=_availability(item), notes=notes)
    ingredients = sections.pop("Ingredients", None)
    page_texts = [ingredients, sections.get("Details")] + [
        _text((view.get(k) or {}).get("bodyString")) for k in ("warningSection", "prop65WarningSection")
        if isinstance(view.get(k), dict)] + list(sections.values())
    # A label's "Contains: ..." usually closes its ingredient list on the same line ("... Flavour). Contains: Milk,
    # Soy. May Contain: Peanut."), where the line rule does not look: the ingredients are read sentence by sentence.
    allergens = allergen_statement(*page_texts) or label_allergens(ingredients, None)
    unreadable = None
    if ingredients and _PLACEHOLDER.search(ingredients):
        unreadable = (f"its Ingredients field holds only {ingredients!r}, which is not an ingredient list, "
                      "and it gives no nutrients")
        ingredients = None
    description = sections.pop("Details", None)
    extra: dict[str, str] = {}
    for head, body in list(sections.items()):
        extra[head] = _no_info(store, body)
    for key, head in (("warningSection", "Warnings"), ("prop65WarningSection", "Warnings (California Prop 65)")):
        warn = view.get(key)
        body = _text(warn.get("bodyString")) if isinstance(warn, dict) else None
        title = _text(warn.get("headerString")) or head if body else head
        if body and title not in extra:
            extra[title] = _no_info(store, body)
    nutrients, calories = _nutrients(item.get("nutritionalAttributes") or (detail or {}).get("nutritionalAttributes"))
    name = _text(item.get("name")) or _text((detail or {}).get("name")) or f"Product {pid}"
    brand, size = _text(item.get("brandName")), _text(item.get("size"))
    record = None
    rec_notes: list[str] = []
    panel = None
    if deadline - time.monotonic() >= PANEL_BUDGET:
        try:
            panel = parse_panel(await graphql(store, "ProductNutritionalInfo", {"productId": pid, "shopId": ctx.shop_id},
                                              HASH_NUTRITION, deadline=deadline, browser_solver=browser_solver,
                                              retry=False, referer=store.url(target.path)))
        except SourceError as exc:
            log(f"instacart_stores {store.label} nutrition panel for {pid}: {exc}")
            rec_notes.append(f"The full Nutrition Facts panel could not be read ({exc}).")
    else:
        rec_notes.append("The full Nutrition Facts panel was not read: too little of the timeout was left.")
    serving = grams = per_container = None
    if panel:
        # The serving stays the panel's own: "(5 servings per container)" beside a bare "1.5" would pass for its unit.
        nutrients, calories, serving, grams, per_container = panel
    if nutrients or calories is not None:
        if not panel:
            rec_notes.append(
                "Only the highlight nutrients on the item card are given (the full panel gave none), with no serving "
                "size, and the site does not say what the amounts are per."
            )
        nutrients = nutrients + [Nutrient(m, None, "", None) for m in missing_macros(nutrients)]
        try:
            barcode = parse_barcode(upc) if upc else None
        except InvalidBarcodeError:
            barcode = None
        record = FoodRecord(
            upc=barcode.code if barcode else "", gtin14=barcode.gtin14 if barcode else "", name=name, brand=brand,
            size=size, serving_size=serving, serving_grams=grams, calories=calories, nutrients=nutrients,
            ingredients=ingredients, source=store.label,
            allergens_text=allergens or "no Contains or May contain line in the page's details; the package may carry one",
            source_ids={"productId": pid, "storeId": ctx.location_id},
            fetched_via=f"{store.host} product page" + (" + ProductNutritionalInfo" if panel else ""),
            label_complete=bool(panel) and label_is_complete(serving, calories, nutrients), notes=rec_notes,
        )
    details = {}
    if plu:
        key = "PLU" if short_code_label(plu).startswith("PLU") else "Store code"
        details[key] = f"{plu} ({short_code_kind(plu)}, not a UPC; it has no check digit)"
    if upc_note:
        details["UPC note"] = upc_note
    if not upc and not plu and not upc_note:
        details["UPC"] = f"{store.label} gives none for this item"
    if per_container:
        details["Servings per container"] = per_container
    text = render_product(
        record, url=resp_url(store, item, pid), name=name, brand=brand, size=size, upc=upc, ingredients=ingredients,
        allergens=allergens, offer=offer, description=description, details=details, extra_sections=extra, source=store.label,
        label_unreadable=unreadable if record is None else None,
    )
    if unreadable and record is not None:
        text += f"\n{store.label} gives no ingredients for this item: {unreadable}.\n"
    return {"content": text}


def resp_url(store: Store, item: dict, pid: str) -> str:
    return _product_url(store, item) or store.url(f"/products/{pid}")


# ---------------------------------------------------------------- storefront


def _nav_collections(state: dict) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []

    def walk(node):
        if isinstance(node, dict):
            if str(node.get("__typename", "")).endswith("NavigateToCollection") and node.get("slug"):
                text = ((node.get("viewSection") or {}).get("textString")) or node["slug"]
                found.append((text, node["slug"]))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(state.get("DesktopLayoutNavigations") or {})
    walk(state.get("StoreMenuRetailerLayout") or {})
    return list(dict.fromkeys(found))


async def read_storefront(target: Target, *, deadline: float, browser_solver=None) -> dict:
    store = target.store
    ctx, state = await _storefront(store, deadline=deadline, browser_solver=browser_solver)
    ctx = await _named(store, ctx, deadline=deadline, browser_solver=browser_solver)
    depts = []
    for entry in _entries(state, "DepartmentNavCollections"):
        depts = [d for d in entry.get("deptCollections") or [] if isinstance(d, dict)]
        if depts:
            break
    lines = [f"# {store.label} storefront", "", f"- **Store:** {ctx.store_line}", f"- **URL:** {store.url('/storefront')}", ""]
    nav = _nav_collections(state)
    if nav:
        lines += ["## Featured shelves", ""] + [f"- {t}: {store.url('/collections/' + quote(s))}" for t, s in nav]
        lines.append("")
    if depts:
        lines += ["## Departments", ""]
        for d in depts:
            lines.append(f"- **{d.get('name')}**: {store.url('/collections/' + quote(d.get('slug') or ''))}")
            for c in d.get("childCollections") or []:
                lines.append(f"  - {c.get('name')}: {store.url('/collections/' + quote(c.get('slug') or ''))}")
    else:
        lines.append("The page lists no departments.")
    lines += ["", "The storefront's own home page is placements drawn in the browser and is not read; use a department, "
              f"a collection or /store/{store.slug}/s?k=<query>."]
    return {"content": "\n".join(lines) + "\n"}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    label = target.store.label
    try:
        if target.kind == "unserved":
            return {"error": f"{label}: {target.problem}"}
        if target.kind == "product":
            return await read_product(target, deadline=deadline, browser_solver=browser_solver)
        if target.kind == "storefront":
            return await read_storefront(target, deadline=deadline, browser_solver=browser_solver)
        if target.kind == "collection":
            return await read_collection(target, deadline=deadline, browser_solver=browser_solver)
        return await read_search(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"instacart_stores {label} {target.kind}: {exc}")
        return {"error": str(exc)}


def reset_for_tests(limiter: ratelimit.DomainRateLimiter | None = None) -> None:
    for store in STORES.values():
        store.context = None
        store.searches.clear()
        store.runtime = None
        store.transport.reset(limiter)
    _OPERATIONS.hashes, _OPERATIONS.read_at, _OPERATIONS.failure, _OPERATIONS.reading = {}, None, None, False



register(SiteHandler("instacart_stores", frozenset((*STORES, *MARKETPLACE_HOSTS)), matches, handle,
                     cold_solve=True))
