"""realtor.ca client — api2 search + SSR listing detail.

All search data comes from the ``api2.realtor.ca`` XHR endpoints (the public
map page is a CSR shell). Since 2026-09 the whole ``realtor.ca`` zone sits
behind Cloudflare, and the two hosts answer a cold client differently:
``www.realtor.ca`` serves a managed challenge, which wafer's ``browser_solver``
clears, while ``api2.realtor.ca`` serves a WAF *block* page (403, "Sorry, you
have been blocked") that nothing can solve in place. A browser never sees that
block because it only ever reaches api2 after loading the site, carrying the
``.realtor.ca`` clearance the front page minted. So this module reproduces the
browser's order: every api2 call first makes sure the front page has been
loaded on the shared session (:func:`_clear_origin`), and a block mid-session
re-clears once and replays, because the clearance is time-bound. Measured
2026-09-07: api2 direct -> 403 block; front page then api2 on one jar -> 200.
wafer owns the solve; fetchaller owns the request order.

Endpoints used:
- ``Location.svc/SubAreaSearch``        — geocode a place to a viewport + GEOId
- ``Listing.svc/AsyncPropertySearch_Post`` — the search (list view = Results,
                                          map view = Pins), POST form-encoded
Individual listing pages (``www.realtor.ca/real-estate/{id}/{slug}``) are
server-rendered HTML and are parsed directly; "similar listings" are lazy-loaded
on the site, so we reconstruct them from a geo-bounded PropertySearch around the
listing's coordinates and price.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import sys
import unicodedata
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, unquote, urlparse

import wafer
from bs4 import BeautifulSoup

from ..config import get_wafer_cache_dir
from ..content._bounded import bounded
from ..security.xss import safe_log_text

API = "https://api2.realtor.ca"
SITE = "https://www.realtor.ca"
_API_HEADERS = {"Origin": SITE, "Referer": SITE + "/"}
_COMMON = {"ApplicationId": "1", "CultureId": "1", "Version": "7.0"}

# api2 caps a search at 600 records (50 pages of 12) regardless of TotalRecords.
MAX_API_RECORDS = 600

# ---------------------------------------------------------------------------
# Filter vocabularies (human-friendly -> realtor.ca codes). All verified live.
# ---------------------------------------------------------------------------

TRANSACTION = {"sale": "2", "rent": "3"}

# PropertySearchTypeId
PROPERTY_TYPE = {
    "any": "0", "residential": "1", "recreational": "2", "condo": "3",
    "agriculture": "4", "parking": "5", "vacant-land": "6", "multi-family": "8",
}

# BuildingTypeId
BUILDING_TYPE = {
    "house": "1", "duplex": "2", "triplex": "3",
    "townhouse": "16", "apartment": "17", "other": "19",
}

# Sort codes
SORT = {"newest": "6-D", "oldest": "6-A", "price-asc": "1-A", "price-desc": "1-D"}

# OwnershipTypeGroupId
OWNERSHIP = {"freehold": "1", "condo": "2"}

# Used to label property-group; 1 = residential (home search).
RESIDENTIAL_GROUP = "1"


# ---------------------------------------------------------------------------
# Shared session
# ---------------------------------------------------------------------------

_session: wafer.AsyncSession | None = None
_session_lock = asyncio.Lock()

# True once www.realtor.ca has been loaded on ``_session`` — the step that
# leaves Cloudflare's ``.realtor.ca`` clearance in the jar for api2 to ride on.
_origin_cleared = False
_origin_lock = asyncio.Lock()


async def _get_session(browser_solver=None) -> wafer.AsyncSession:
    """Shared session for all realtor traffic.

    One session so www.realtor.ca and api2.realtor.ca share a cookie jar: the
    Cloudflare clearance is ``Domain=.realtor.ca``, minted on the front page and
    required by the API host. ``browser_solver`` is what clears the front
    page's managed challenge; without one, realtor is unreachable and the
    front-page fetch raises ``ChallengeDetected("cloudflare")``, which is the
    accurate error. rate_limit spaces the two hosts independently
    (per-hostname).
    """
    global _session
    if _session is None:
        async with _session_lock:
            if _session is None:
                _session = wafer.AsyncSession(
                    browser_solver=browser_solver,
                    timeout=timedelta(seconds=60),
                    rate_limit=1.5,
                    rate_jitter=0.5,
                    cache_dir=get_wafer_cache_dir(),
                    max_response_size=10 * 1024 * 1024,
                )
    return _session


async def _clear_origin(s: wafer.AsyncSession, *, force: bool = False) -> None:
    """Load the front page on ``s`` so api2 sees Cloudflare's clearance.

    Runs once per session (``force=True`` re-runs it, for a clearance that
    expired mid-session). Concurrent first callers wait on one load rather
    than each solving the challenge. A ``ChallengeDetected`` from the front
    page propagates: it means there is no browser to solve with, and the
    caller's error should say "cloudflare", not the api2 block it would hit
    next.
    """
    global _origin_cleared
    if _origin_cleared and not force:
        return
    async with _origin_lock:
        if _origin_cleared and not force:
            return
        await s.get(SITE + "/", headers={"Referer": SITE + "/"})
        _origin_cleared = True


async def _api(s: wafer.AsyncSession, method: str, url: str, **kw):
    """One api2 request in the order a browser makes it.

    Clears the origin first, then sends. api2 answers a missing or expired
    clearance with a Cloudflare WAF block page — a 403 wafer classifies as
    ``generic_js`` and cannot solve in place, because there is nothing to
    solve: the fix is the front page. wafer can also hand that 403 back as a
    plain response (seen in CI, 2026-12-12), which gets the same treatment.
    So one block here re-clears the origin once and replays; a second block
    is reported. The refused body is logged, as the 403 alone does not say
    which refusal it was.
    """
    await _clear_origin(s)
    send = getattr(s, method)
    try:
        r = await send(url, **kw)
    except wafer.ChallengeDetected as e:
        _log(f"api2 {e.challenge_type} {e.status_code} on {_path(url)}; re-clearing once")
    else:
        if r.status_code != 403:
            return r
        _log(f"api2 403 on {_path(url)}; re-clearing once. Body: {_excerpt(r)}")
    await _clear_origin(s, force=True)
    r = await send(url, **kw)
    if r.status_code == 403:
        _log(f"api2 403 again on {_path(url)} after re-clearing. Body: {_excerpt(r)}")
    return r


def _log(msg: str) -> None:
    print(f"[{datetime.now(UTC).isoformat()}] realtor: {safe_log_text(msg)}", file=sys.stderr)


def _path(url: str) -> str:
    """The endpoint without its query, which carries the caller's search."""
    return urlparse(url).path


# Not inside a longer dotted number ("1.192.0.2.1" is no address); after any other dot it is one ("IP.192.0.2.1")
_IPV4 = re.compile(r"(?<![0-9])(?<![0-9]\.)(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])")
# two colons among hex digits and dots, spaces allowed around them (an address a control character split)
_COLON_RUN = re.compile(r"[0-9A-Fa-f.<>ip]*(?: *: *[0-9A-Fa-f.<>ip]*){2,}")
_SPLIT_DOTTED = re.compile(r"(?<![0-9])[0-9]{1,3}(?:[ \t]*\.[ \t]*[0-9]{1,3}){2,3}(?![0-9])"
                           r"|(?<![0-9])[0-9]{1,3}(?:[ \t]*\.[ \t]*[0-9]{1,3}){2}[ \t]*\.")
_CLOCK = re.compile(r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?")


def mask_ips(text: str) -> str:
    """``text`` with every IP address replaced by ``<ip>``. An IPv4 address is matched wherever it stands (after
    "IP:", before a port or a full stop); an IPv6 one cannot be told from the hex letters of a word beside it,
    so any run of hex digits, dots and colons holding two colons is masked whole, a clock time aside."""

    def v4(m: re.Match) -> str:
        try:
            ipaddress.IPv4Address(m.group(0))
        except ValueError:
            return m.group(0)
        return "<ip>"

    def v6(m: re.Match) -> str:
        run = m.group(0)
        return run if _CLOCK.fullmatch(run.strip(".")) else "<ip>"

    # Control characters become spaces (a log deletes them, joining what they split), and the first three parts
    # of an address split after them are masked too
    # Invisible format characters (a zero-width space) go, as a reader never sees them; every other control
    # and Unicode space a log may turn into a space (or delete) becomes one here first
    text = "".join(
        "" if unicodedata.category(c) == "Cf" else " " if c.isspace() or unicodedata.category(c)[0] in "CZ" else c
        for c in text
    )
    text = _IPV4.sub(v4, text)
    text = _SPLIT_DOTTED.sub("<ip>", text)  # an address with spaces in it, where a control character split it
    return _COLON_RUN.sub(v6, text)


def _excerpt(r) -> str:
    """The refusal page's title and first text, enough to tell one block from another."""
    try:
        text = BeautifulSoup((r.text or "")[:20000], "html.parser").get_text(" ", strip=True)
    except Exception:  # noqa: BLE001 - a log line must never fail the read
        return "(unreadable)"
    # A block page can show the visitor's IP (Cloudflare's "Your IP"): never log an address. Masked before the
    # cut, over a bounded stretch, so an address is never left half-shown at the end.
    return scrub_excerpt(text[:1000])[:300] or "(empty)"


def scrub_excerpt(text: str) -> str:
    """A refusal page's text for the log: addresses masked, then every digit left replaced by ``#``. Telling one
    block page from another needs its words, never its numbers, and an address split inside an octet (a tab,
    an invisible joiner) cannot always be recognised as one."""
    return re.sub(r"[0-9]", "#", mask_ips(text))


async def close_session() -> None:
    """Release the shared session (shutdown cleanup)."""
    global _session, _origin_cleared
    _session = None
    _origin_cleared = False


# ---------------------------------------------------------------------------
# URL detection
# ---------------------------------------------------------------------------

_HOSTS = ("realtor.ca", "www.realtor.ca")
# /real-estate/{id}/{slug} (en) or /immobilier/{id}/{slug} (fr)
_LISTING_RE = re.compile(r"^/(?:real-estate|immobilier)/(\d+)(?:/|$)")
# SEO search pages end in /real-estate (with a location prefix), plus /map.
_SEARCH_TAIL_RE = re.compile(r"/(?:real-estate|immobilier)/?$")


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def is_realtor(url: str) -> bool:
    return _host(url) in _HOSTS


def is_realtor_listing(url: str) -> bool:
    if _host(url) not in _HOSTS:
        return False
    return bool(_LISTING_RE.match(urlparse(url).path))


def is_realtor_search(url: str) -> bool:
    """SEO location pages (``/on/ottawa/real-estate``) and the map app."""
    if _host(url) not in _HOSTS:
        return False
    path = urlparse(url).path
    if _LISTING_RE.match(path):
        return False
    if path.rstrip("/") == "/map":
        return True
    return bool(_SEARCH_TAIL_RE.search(path))


def extract_listing_id(url: str) -> str | None:
    m = _LISTING_RE.match(urlparse(url).path)
    return m.group(1) if m else None


def _full(url: str) -> str:
    if url.startswith("http"):
        return url
    return SITE + (url if url.startswith("/") else "/" + url)


# ---------------------------------------------------------------------------
# Geocoding
# ---------------------------------------------------------------------------


async def geocode(area: str, browser_solver=None) -> dict | None:
    """Resolve a place name to a viewport bbox + GEOId via SubAreaSearch."""
    s = await _get_session(browser_solver)
    r = await _api(
        s, "get",
        f"{API}/Location.svc/SubAreaSearch",
        params={"Area": area, "CurrentPage": "1", **_COMMON},
        headers=_API_HEADERS,
    )
    r.raise_for_status()
    subs = r.json().get("SubArea") or []
    if not subs:
        return None
    sa = subs[0]
    vp = sa.get("Viewport") or {}
    ne, sw = vp.get("NorthEast") or {}, vp.get("SouthWest") or {}
    bbox = None
    if ne.get("Latitude") and sw.get("Latitude"):
        bbox = {
            "LatitudeMax": ne["Latitude"], "LongitudeMax": ne["Longitude"],
            "LatitudeMin": sw["Latitude"], "LongitudeMin": sw["Longitude"],
        }
    return {"location": sa.get("Location") or area, "geoid": sa.get("GEOId") or "", "bbox": bbox}


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def _range(minimum: int | None) -> str | None:
    """A 'N or more' range in realtor.ca's ``min-max`` form (0 = unbounded)."""
    if not minimum or minimum < 1:
        return None
    return f"{minimum}-0"


async def property_search(
    *,
    bbox: dict | None = None,
    geoids: str = "",
    transaction: str = "sale",
    property_type: str = "any",
    building_type: str | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    min_beds: int | None = None,
    min_baths: int | None = None,
    ownership: str | None = None,
    sort: str = "newest",
    page: int = 1,
    records_per_page: int = 20,
    browser_solver=None,
) -> dict:
    """Run a PropertySearch_Post. Needs ``bbox`` and/or ``geoids`` for scope."""
    body: dict[str, str] = {
        "PropertyTypeGroupID": RESIDENTIAL_GROUP,
        "TransactionTypeId": TRANSACTION.get(transaction, "2"),
        "PropertySearchTypeId": PROPERTY_TYPE.get(property_type, "0"),
        "Sort": SORT.get(sort, "6-D"),
        "Currency": "CAD",
        "IncludeHiddenListings": "false",
        "RecordsPerPage": str(records_per_page),
        "CurrentPage": str(max(1, page)),
        **_COMMON,
    }
    if bbox:
        body.update({k: str(v) for k, v in bbox.items()})
    if geoids:
        body["GeoIds"] = geoids
    if building_type and building_type in BUILDING_TYPE:
        body["BuildingTypeId"] = BUILDING_TYPE[building_type]
    # Rent uses Rent{Min,Max}; sale uses Price{Min,Max}.
    if transaction == "rent":
        if min_price:
            body["RentMin"] = str(min_price)
        if max_price:
            body["RentMax"] = str(max_price)
    else:
        if min_price:
            body["PriceMin"] = str(min_price)
        if max_price:
            body["PriceMax"] = str(max_price)
    bed = _range(min_beds)
    if bed:
        body["BedRange"] = bed
    bath = _range(min_baths)
    if bath:
        body["BathRange"] = bath
    if ownership and ownership in OWNERSHIP:
        body["OwnershipTypeGroupId"] = OWNERSHIP[ownership]

    s = await _get_session(browser_solver)
    # ENDPOINT MOVED (verified live 2026-08-16 by reading realtor.ca's own network log):
    # the site now calls AsyncPropertySearch_Post. PropertySearch_Post answers 403, which
    # surfaces here as a generic_js challenge that never clears.
    r = await _api(s, "post", f"{API}/Listing.svc/AsyncPropertySearch_Post", form=body,
                   headers=_API_HEADERS)
    r.raise_for_status()
    return r.json()


# ---------------------------------------------------------------------------
# Listing detail (SSR HTML)
# ---------------------------------------------------------------------------

_COORD_RE = re.compile(r"destination=([\d.\-]+)(?:%2c|%2C|,)([\d.\-]+)")
_GEOID_RE = re.compile(r"\bg[0-9]0_[a-z0-9]+\b")
# The price's number, digit groups and all: "$924,900" on the English page, "924 900 $" (no-break space) on the
# French one, where a comma is the decimal mark ("6 373,44 $").
_PRICE_NUMBER_RE = re.compile(r"\d[\d,.\s\xa0\u202f]*")
_MLS_RE = re.compile(r"MLS\W{0,5}Number\W{0,4}([A-Z0-9]{5,})")
_MLS_VALUE_RE = re.compile(r"^[A-Z0-9]{5,}$")


def _price_value(price: str) -> int | None:
    """Whole dollars from a listing's displayed price, in either language's number format."""
    match = _PRICE_NUMBER_RE.search(price or "")
    if not match:
        return None
    number = re.sub(r"[\s\xa0\u202f]", "", match.group(0)).rstrip(",.")
    # A separator followed by one or two final digits is a decimal mark; any other one groups thousands.
    whole = re.split(r"[.,](?=\d{1,2}$)", number)[0]
    digits = re.sub(r"\D", "", whole)
    return int(digits) if digits else None


def _extract_mls(soup: BeautifulSoup) -> str:
    """The listing's MLS number.

    Both languages carry it in ``#MLNumberVal``; the label around it is 'MLS® Number:' in English and
    'Numéro MLS® :' in French, so the label pattern is only the fallback.
    """
    value = soup.select_one("#MLNumberVal")
    if value is not None:
        text = value.get_text(strip=True)
        if _MLS_VALUE_RE.match(text):
            return text
    for el in soup.select("[id*=MLS], [id*=Mls]"):
        m = _MLS_RE.search(el.get_text(" ", strip=True))
        if m:
            return m.group(1)
    return ""


def _extract_rooms(soup: BeautifulSoup) -> list[tuple[str, str]]:
    """Room-by-room breakdown (name/level + metric dimensions) from the Rooms section."""
    rooms: list[tuple[str, str]] = []
    for rc in soup.select(".listingDetailsRoomDetailsCon"):
        dims_con = rc.select_one(".listingDetailsRoomDetails_DimensionsCon")
        metric_el = rc.select_one(".listingDetailsRoomDetails_Dimensions.Metric")
        metric = ""
        if metric_el:
            metric = metric_el.get_text(" ", strip=True)
        elif dims_con:
            metric = dims_con.get_text(" ", strip=True)
        full = rc.get_text(" ", strip=True)
        label = full.replace(dims_con.get_text(" ", strip=True), "").strip() if dims_con else full
        if label:
            rooms.append((label, metric))
    return rooms


def _extract_location_desc(soup: BeautifulSoup) -> str:
    """The 'Location Description' block (cross-streets / directions), if present."""
    el = soup.select_one("#LocationDescription, [id*=LocationDescription]")
    if not el:
        return ""
    return re.sub(r"^\s*Location Description\s*", "", el.get_text(" ", strip=True)).strip()


_BROKERAGE_KW = ("Brokerage", "Bureau de courtage")  # EN, FR
# Office card text after the brokerage name is the street address: a "#unit" or a
# multi-digit civic number. Used to trim when no brokerage keyword is present.
_OFFICE_ADDR_RE = re.compile(r"\s+(?:#\d|\d{2,}[\s-])")


def _extract_agent(soup: BeautifulSoup) -> tuple[str, str]:
    """Listing agent name + brokerage (both SSR-present on the detail page).

    The office card is ``<name> <Brokerage|Bureau de courtage> <address> <phone>``;
    keep through the brokerage keyword (EN or FR), else trim at the street address.
    """
    name_el = soup.select_one(".realtorCardName")
    agent = name_el.get_text(" ", strip=True) if name_el else ""
    brokerage = ""
    office_el = soup.select_one("[id^=OfficeCard], [id*=Office]")
    if office_el:
        txt = office_el.get_text(" ", strip=True)
        for kw in _BROKERAGE_KW:
            if kw in txt:
                brokerage = txt.split(kw, 1)[0].strip() + " " + kw
                break
        else:
            kept, marker = bounded(_OFFICE_ADDR_RE.split(txt, 1)[0].strip(), 80)
            brokerage = kept + marker
    return agent, brokerage


def _text(soup: BeautifulSoup, selector: str) -> str:
    el = soup.select_one(selector)
    return el.get_text(" ", strip=True) if el else ""


def parse_listing_html(html: str, url: str) -> dict:
    """Pull the listing fields out of the SSR detail page."""
    soup = BeautifulSoup(html, "lxml")

    price = _text(soup, "#listingPriceValue")
    address = _text(soup, "#listingAddress")
    beds = _text(soup, "#galleryBeds")
    baths = _text(soup, "#galleryBaths")
    description = _text(soup, "#propertyDescriptionCon")

    # Property detail label/value pairs (dedup, preserve order).
    labels = soup.select(".propertyDetailsSectionContentLabel")
    values = soup.select(".propertyDetailsSectionContentValue")
    details: list[tuple[str, str]] = []
    seen: set[str] = set()
    for lab, val in zip(labels, values):
        key = lab.get_text(" ", strip=True)
        value = val.get_text(" ", strip=True)
        if not key or not value:
            continue
        dedup = f"{key}={value}"
        if dedup in seen:
            continue
        seen.add(dedup)
        details.append((key, value))

    # Coordinates (from the "directions" link) for similar-listings lookup.
    coords = None
    cm = _COORD_RE.search(html)
    if cm:
        try:
            coords = (float(cm.group(1)), float(cm.group(2)))
        except ValueError:
            coords = None

    mls = _extract_mls(soup)
    rooms = _extract_rooms(soup)
    location_description = _extract_location_desc(soup)
    agent, brokerage = _extract_agent(soup)

    price_value = _price_value(price)

    # Detail URLs do not encode sale vs rent, but the SSR document does.  Prefer
    # the site's own numeric transaction id and use visible rent cadence/text as
    # a fallback for older page shapes.  This value is required when rebuilding
    # the lazy-loaded "similar listings" request: rental details must use
    # RentMin/RentMax, not compare the unit against for-sale homes.
    transaction = "sale"
    if (
        re.search(r'["\']?TransactionTypeId["\']?\s*[:=]\s*["\']?3\b', html, re.I)
        or re.search(r"\b(?:for\s+rent|for\s+lease|à\s+louer)\b", html, re.I)
        or re.search(
            r"(?:/\s*|\bper\s+)(?:mo(?:nth)?|month|mensuel)\b",
            price,
            re.I,
        )
    ):
        transaction = "rent"

    return {
        "url": _full(url),
        "id": extract_listing_id(url),
        "transaction": transaction,
        "price": price,
        "price_value": price_value,
        "address": address,
        "beds": beds,
        "baths": baths,
        "description": description,
        "location_description": location_description,
        "details": details,
        "rooms": rooms,
        "coords": coords,
        "mls": mls,
        "agent": agent,
        "brokerage": brokerage,
    }


async def get_listing_detail(url: str, browser_solver=None) -> dict:
    """Fetch + parse an individual listing page."""
    s = await _get_session(browser_solver)
    r = await s.get(_full(url), headers={"Referer": SITE + "/"})
    r.raise_for_status()
    return parse_listing_html(r.text, url)


async def get_similar_listings(parsed: dict, browser_solver=None, limit: int = 6) -> list[dict]:
    """Reconstruct nearby listings with the same transaction and similar price."""
    coords = parsed.get("coords")
    if not coords:
        return []
    lat, lng = coords
    pad_lat, pad_lng = 0.05, 0.07  # ~5-8km box
    bbox = {
        "LatitudeMax": f"{lat + pad_lat:.6f}", "LongitudeMax": f"{lng + pad_lng:.6f}",
        "LatitudeMin": f"{lat - pad_lat:.6f}", "LongitudeMin": f"{lng - pad_lng:.6f}",
    }
    pv = parsed.get("price_value")
    min_price = int(pv * 0.6) if pv else None
    max_price = int(pv * 1.5) if pv else None
    transaction = "rent" if parsed.get("transaction") == "rent" else "sale"
    try:
        data = await property_search(
            bbox=bbox, transaction=transaction, sort="newest",
            min_price=min_price, max_price=max_price,
            records_per_page=limit + 4, browser_solver=browser_solver,
        )
    except wafer.WaferError:
        return []
    own_id = str(parsed.get("id") or "")
    out: list[dict] = []
    for res in data.get("Results") or []:
        if str(res.get("Id")) == own_id:
            continue
        out.append(res)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# Search-URL handling (SEO pages + /map)
# ---------------------------------------------------------------------------

_BBOX_KEYS = ("LatitudeMax", "LongitudeMax", "LatitudeMin", "LongitudeMin")


def _map_kwargs(url: str) -> dict:
    """Parse a /map URL's query+hash params into ``property_search`` kwargs."""
    parsed = urlparse(url)
    raw: dict[str, str] = {}
    for blob in (parsed.query, parsed.fragment):
        if not blob:
            continue
        for k, vals in parse_qs(blob, keep_blank_values=False).items():
            if vals:
                raw[k] = unquote(vals[0])

    bbox = {k: raw[k] for k in _BBOX_KEYS if raw.get(k)}
    transaction = {"3": "rent"}.get(raw.get("TransactionTypeId", ""), "sale")
    kwargs: dict = {
        "bbox": bbox or None,
        "geoids": raw.get("GeoIds", ""),
        "transaction": transaction,
        "property_type": _invert(PROPERTY_TYPE, raw.get("PropertySearchTypeId"), "any"),
        "building_type": _invert(BUILDING_TYPE, raw.get("BuildingTypeId"), None),
        "ownership": _invert(OWNERSHIP, raw.get("OwnershipTypeGroupId"), None),
        "sort": _invert(SORT, raw.get("Sort"), "newest"),
        "page": int(raw.get("CurrentPage", "1") or "1"),
    }
    price_min = raw.get("RentMin") if transaction == "rent" else raw.get("PriceMin")
    price_max = raw.get("RentMax") if transaction == "rent" else raw.get("PriceMax")
    kwargs["min_price"] = int(price_min) if price_min and price_min.isdigit() else None
    kwargs["max_price"] = int(price_max) if price_max and price_max.isdigit() else None
    kwargs["min_beds"] = _range_min(raw.get("BedRange"))
    kwargs["min_baths"] = _range_min(raw.get("BathRange"))
    return {"kwargs": kwargs, "geoname": raw.get("GeoName", "")}


def _range_min(rng: str | None) -> int | None:
    """Inverse of ``_range``: ``'3-0'`` -> 3."""
    if not rng or "-" not in rng:
        return None
    head = rng.split("-", 1)[0]
    return int(head) if head.isdigit() and int(head) > 0 else None


async def search_from_url(url: str, browser_solver=None) -> dict:
    """Resolve a realtor.ca search/SEO/map URL to a PropertySearch result.

    Returns ``{"data":..., "location":..., "transaction":..., "page":...}``.
    """
    path = urlparse(url).path
    transaction = "rent" if re.search(r"for-rent|/rent\b|location-immobiliere", url, re.I) else "sale"

    # /map URL: bbox + GeoIds + filters live in the query/hash fragment.
    if path.rstrip("/") == "/map":
        mp = _map_kwargs(url)
        kwargs = mp["kwargs"]
        data = await property_search(browser_solver=browser_solver, **kwargs)
        return {
            "data": data,
            "location": mp["geoname"] or "map area",
            "transaction": kwargs["transaction"],
            "page": kwargs["page"],
        }

    # SEO page: fetch it to read the embedded GeoIds + place name, then search.
    s = await _get_session(browser_solver)
    r = await s.get(_full(url), headers={"Referer": SITE + "/"})
    r.raise_for_status()
    html = r.text
    # The page's own area GeoId is the dominant one; pick the most frequent.
    geoids = ""
    gmatches = _GEOID_RE.findall(html)
    if gmatches:
        geoids = max(set(gmatches), key=gmatches.count)
    soup = BeautifulSoup(html, "lxml")
    h1 = soup.find("h1")
    place = h1.get_text(" ", strip=True) if h1 else ""
    place = re.sub(r"\s*Real Estate.*$|\s*Homes.*$|\s*Properties.*$", "", place, flags=re.I).strip()

    bbox = None
    if not geoids:
        # No embedded GeoId — geocode the place name from the slug/H1.
        area = place or _place_from_slug(path)
        geo = await geocode(area, browser_solver)
        if geo:
            geoids = geo["geoid"]
            bbox = geo["bbox"]
            place = geo["location"]
    data = await property_search(bbox=bbox, geoids=geoids, transaction=transaction,
                                 sort="newest", browser_solver=browser_solver)
    return {"data": data, "location": place or "search area", "transaction": transaction, "page": 1}


def _invert(mapping: dict, code: str | None, default: str) -> str:
    if not code:
        return default
    for k, v in mapping.items():
        if v == code:
            return k
    return default


def _place_from_slug(path: str) -> str:
    """Turn ``/on/ottawa/orleans/real-estate`` into ``orleans, ottawa``."""
    parts = [p for p in path.split("/") if p and p not in ("real-estate", "immobilier")]
    # Drop a leading 2-letter province code.
    if parts and len(parts[0]) == 2:
        parts = parts[1:]
    parts = [p.replace("-", " ") for p in parts]
    parts.reverse()
    return ", ".join(parts[:2])
