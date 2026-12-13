"""Ahold Delhaize US banners (Stop & Shop, Giant Food, Food Lion, Hannaford).

All four banners share the same Prism API behind DataDome:

- Home page ``GET https://<host>/`` clears DataDome once through the server's
  audited browser solver and populates an isolated per-banner cookie cache.
- Profile ``GET /api/v6.0/user/2/profile`` discovers the default delivery
  ``serviceLocationId`` (falling back to the known per-banner default).
- UPC search ``GET /api/v5.0/products/<userId>/<serviceLocationId>?...&keywords=<upc>``
  searches by the 11-digit UPC-A body with all leading zeros stripped. Hits
  with 4 digits or fewer, and 5-digit produce PLUs (83000-84999, 93000-94999),
  are never a barcode and never match one.
- Product info ``GET /api/v5.0/products/info/<userId>/<serviceLocationId>/<prodId>?...``
  returns nutrition, ingredients and warnings.

Explicit US sources only (not in Canadian ``auto``).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import wafer

from ..config import get_wafer_cache_dir
from ..ratelimit import (
    BackoffActive,
    DomainRateLimiter,
    foodlion_limiter,
    giantco_limiter,
    giantfood_limiter,
    hannaford_limiter,
    stopandshop_limiter,
)
from ._base import (
    SourceError,
    close_at_shutdown,
    raise_timeout,
    request_timeout,
    solve_ran_out,
    timed_out,
    wait_for_slot,
)
from .label import allergen_statement, number, serving_grams
from .models import MACROS, FoodRecord, Nutrient, label_is_complete
from .upc import Barcode, SiteCode, is_produce_plu, site_code

DEFAULT_USER_ID = "2"
SOLVER_REQUEST_TIMEOUT = 90  # Per-request cap including DataDome solve; bounded by remaining lookup deadline.
MAX_RESPONSE_SIZE = 5 * 1024 * 1024
MIN_UPC_DIGITS = 5  # Values with 4 digits or fewer (and 5-digit produce PLUs) never match a barcode.


@dataclass(frozen=True)
class Banner:
    key: str
    origin: str
    label: str
    country: str
    default_service_location: str
    limiter: DomainRateLimiter = field(compare=False, repr=False)

    @property
    def host(self) -> str:
        return self.origin.removeprefix("https://").removeprefix("http://")


BANNERS: dict[str, Banner] = {
    "stopandshop": Banner(
        "stopandshop", "https://stopandshop.com", "Stop & Shop", "US", "50000014", stopandshop_limiter
    ),
    "giantfood": Banner(
        "giantfood", "https://giantfood.com", "Giant Food", "US", "50000351", giantfood_limiter
    ),
    "foodlion": Banner(
        "foodlion", "https://foodlion.com", "Food Lion", "US", "50002071", foodlion_limiter
    ),
    "hannaford": Banner(
        "hannaford", "https://hannaford.com", "Hannaford", "US", "50002092", hannaford_limiter
    ),
    "giantco": Banner(
        "giantco", "https://giantfoodstores.com", "The GIANT Company", "US", "50000262", giantco_limiter
    ),
}
SOLVER_BANNERS: frozenset[str] = frozenset(BANNERS)

_UNITS = {
    "g": "g",
    "mg": "mg",
    "µg": "µg",
    "\u03bcg": "µg",
    "ug": "µg",
    "mcg": "µg",
}

# (canonical name, val_key, show_key, unit_key, default_unit, pct_key, pct_show_key)
_NUTRIENT_SPECS: tuple[tuple[str, str | None, str | None, str | None, str, str | None, str | None], ...] = (
    ("Fat", "totalFat", "totalFatShow", "totalFatUnit", "g", "totalFatPct", "totalFatPctShow"),
    ("Saturated fat", "saturatedFat", "saturatedFatShow", "saturatedFatUnit", "g", "saturatedFatPct", "saturatedFatPctShow"),
    ("Trans fat", "transFat", "transFatShow", "transFatUnit", "g", None, None),
    ("Polyunsaturated fat", "polyunsaturatedFat", "polyunsaturatedFatShow", "polyunsaturatedFatUnit", "g", None, None),
    ("Monounsaturated fat", "monounsaturatedFat", "monounsaturatedFatShow", "monounsaturatedFatUnit", "g", None, None),
    ("Cholesterol", "cholesterol", "cholesterolShow", "cholesterolUnit", "mg", "cholesterolPct", "cholesterolPctShow"),
    ("Sodium", "sodium", "sodiumShow", "sodiumUnit", "mg", "sodiumPct", "sodiumPctShow"),
    ("Carbohydrate", "totalCarbs", "totalCarbsShow", "totalCarbsUnit", "g", "totalCarbsPct", "totalCarbsPctShow"),
    ("Fibre", "dietaryFiber", "dietaryFiberShow", "dietaryFiberUnit", "g", "dietaryFiberPct", "dietaryFiberPctShow"),
    ("Sugars", "sugar", "sugarShow", "sugarUnit", "g", None, None),
    ("Added sugars", "addedSugar", "addedSugarShow", "addedSugarUnit", "g", "addedSugarPct", "addedSugarPctShow"),
    ("Sugar alcohols", "sugarAlcohol", "sugarAlcoholShow", "sugarAlcoholUnit", "g", None, None),
    ("Other carbohydrate", "otherCarbs", "otherCarbsShow", "otherCarbsUnit", "g", None, None),
    ("Protein", "protein", "proteinShow", "proteinUnit", "g", None, None),
    ("Vitamin D", "vitaminD", "vitaminDShow", "vitaminDUnit", "µg", "vitaminDPct", "vitaminDPctShow"),
    ("Calcium", "calcium", "calciumShow", None, "mg", "calciumPct", "calciumPctShow"),
    ("Iron", "iron", "ironShow", None, "mg", "ironPct", "ironPctShow"),
    ("Potassium", "potassium", "potassiumShow", "potassiumUnit", "mg", "potassiumPct", "potassiumPctShow"),
    ("Vitamin A", None, None, None, "", "vitaminAPct", "vitaminAShow"),
    ("Vitamin C", None, None, None, "", "vitaminCPct", "vitaminCShow"),
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|(?<=\.)(?=[A-Z])")
_ALLERGEN_SENTENCE = re.compile(
    r"^(?:allergen(?:s|\s+information)?\s*:\s*)?"
    r"(?:contains\b(?!\s+(?:no\b|bioengineered\b|less\s+than\b))"
    r"|may\s+contain\b"
    r"|(?:made|manufactured|processed|packaged|produced)\s+(?:in|on)\b)",
    re.I,
)

_sessions: dict[str, wafer.AsyncSession] = {}
_session_solvers: dict[str, object] = {}
_session_cache_dirs: dict[str, str | None] = {}
_session_ready: set[str] = set()
_ready_gen: dict[str, int] = {}
_ready_locks: dict[str, asyncio.Lock] = {}
_service_locations: dict[str, str] = {}
_service_info: dict[str, dict] = {}  # the profile's default delivery service location, per banner
_user_ids: dict[str, str] = {}
_session_lock = asyncio.Lock()


def _is_plu(digits: str) -> bool:
    """True for a code that is no barcode stem: 4 digits or fewer (a PLU or the store's own item code), or a
    5-digit produce PLU (``upc.is_produce_plu``: 83000-84999, 93000-94999)."""
    return len(digits) < MIN_UPC_DIGITS or is_produce_plu(digits)


def upc_keyword(barcode: Barcode) -> str | None:
    """UPC-A 11-digit body with all leading zeros stripped, or None if in PLU range."""
    body = barcode.upc12[:-1] if barcode.upc12 is not None else barcode.code[:-1]
    stripped = body.lstrip("0")
    if not stripped or _is_plu(stripped):
        return None
    return stripped


def profile_url(banner: str, user_id: str = DEFAULT_USER_ID) -> str:
    return f"{BANNERS[banner].origin}/api/v6.0/user/{user_id}/profile"


def search_url(
    banner: str,
    keyword: str,
    service_location: str | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> str:
    b = BANNERS[banner]
    loc = service_location or b.default_service_location
    return (
        f"{b.origin}/api/v5.0/products/{user_id}/{loc}"
        f"?sort=bestMatch+asc&filter=&start=0&rows=20&keywords={keyword}"
        "&nutrition=false&flags=true&facetExcludeFilter=true&includeOutOfStock=false"
    )


def product_info_url(
    banner: str,
    prod_id: str | int,
    service_location: str | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> str:
    b = BANNERS[banner]
    loc = service_location or b.default_service_location
    return (
        f"{b.origin}/api/v5.0/products/info/{user_id}/{loc}/{prod_id}"
        "?extendedInfo=true&flags=true&nutrition=true&substitute=true&categoryInfo=true"
    )


def _api_headers(b: Banner, page: str | None = None) -> dict[str, str]:
    """An API call's headers. Its Referer is the page a browser would be on: ``page``, else the home page."""
    return {
        "Accept": "application/json, text/plain, */*",
        "Referer": page or f"{b.origin}/",
    }


def _banner_cache_dir(banner: str) -> str | None:
    """Dedicated per-banner cookie cache dir under wafer's cache dir, or None."""
    base = get_wafer_cache_dir()
    if not base:
        return None
    return str(Path(base) / "ahold" / banner)


async def _get_solver_session(banner: str, browser_solver) -> wafer.AsyncSession:
    """One persistent wafer session per Ahold banner with an isolated cookie cache."""
    cache_dir = _banner_cache_dir(banner)
    async with _session_lock:
        if (
            banner not in _sessions
            or _session_solvers.get(banner) is not browser_solver
            or _session_cache_dirs.get(banner) != cache_dir
        ):
            # A replaced session is dropped (wafer sessions have no close()); a request holding it still finishes.
            _sessions[banner] = wafer.AsyncSession(
                browser_solver=browser_solver,
                cache_dir=cache_dir,
                max_retries=0,
                max_rotations=0,
                timeout=SOLVER_REQUEST_TIMEOUT,
                max_response_size=MAX_RESPONSE_SIZE,
                follow_redirects=False,
            )
            _session_solvers[banner] = browser_solver
            _session_cache_dirs[banner] = cache_dir
            _session_ready.discard(banner)
            _ready_gen.pop(banner, None)
            _service_locations.pop(banner, None)
            _service_info.pop(banner, None)
            _user_ids.pop(banner, None)
        session = _sessions[banner]
    return session


@close_at_shutdown
async def close_session() -> None:
    """Release cached Ahold banner sessions (the server owns the borrowed solver)."""
    async with _session_lock:
        _sessions.clear()
        _session_solvers.clear()
        _session_cache_dirs.clear()
        _session_ready.clear()
        _ready_gen.clear()
        _ready_locks.clear()
        _service_locations.clear()
        _service_info.clear()
        _user_ids.clear()


class _SessionRejectedError(SourceError):
    """An API call was rejected by DataDome or HTTP 401/403 (cookies may have expired)."""


class NoContentError(SourceError):
    """HTTP 204: the products API's answer to a ``start`` past the end of its results."""


def _rate_limited(b: Banner, where: str, retry_after: float | None) -> SourceError:
    wait = min(retry_after, 3600.0) if retry_after and retry_after > 0 else 60.0
    b.limiter.defer(wait)
    return SourceError(f"{where} is rate limited (HTTP 429). Retry in {b.limiter.remaining_backoff:.0f}s")


def _challenge_error(
    where: str,
    challenge_type: str,
    status: int,
    *,
    browser_outcome: str | None = None,
) -> _SessionRejectedError:
    if browser_outcome is not None:
        return _SessionRejectedError(
            f"{where} received an unresolved {challenge_type} challenge "
            f"(HTTP {status}, browser outcome: {browser_outcome})"
        )
    return _SessionRejectedError(
        f"{where}: the browser solve did not clear the {challenge_type} challenge (HTTP {status})"
    )


def _looks_like_datadome(text: str) -> bool:
    if not text:
        return False
    return "captcha-delivery.com" in text or ("var dd=" in text and "Please enable JS" in text)


async def _get(
    banner: str,
    url: str,
    where: str,
    *,
    browser_solver,
    headers: dict[str, str] | None = None,
    deadline: float | None = None,
):
    b = BANNERS[banner]
    request_timeout(SOLVER_REQUEST_TIMEOUT, deadline, where, solving=True)
    try:
        await wait_for_slot(b.limiter, deadline, where)
    except BackoffActive as exc:
        raise SourceError(f"{where} is on hold after HTTP 429. Retry in {exc.remaining:.0f}s") from None
    timeout = request_timeout(SOLVER_REQUEST_TIMEOUT, deadline, where, solving=True)

    def ran_out(kind: str) -> SourceError:
        # The caller's time, not DataDome, ended it: re-warming and asking again would end the same way.
        return SourceError(f"{where}: the {kind} solve had {timeout:.1f}s of the timeout, too little to clear it; "
                           f"{raise_timeout(True)}")

    session = await _get_solver_session(banner, browser_solver)
    kwargs: dict = {"timeout": timeout}
    if headers is not None:
        kwargs["headers"] = headers
    try:
        resp = await session.get(url, **kwargs)
    except wafer.WaferTimeout as exc:
        raise timed_out(where, exc, timeout, SOLVER_REQUEST_TIMEOUT, solving=True) from None
    except wafer.RateLimited as exc:
        raise _rate_limited(b, where, exc.retry_after) from None
    except wafer.ChallengeDetected as exc:
        if solve_ran_out(timeout, SOLVER_REQUEST_TIMEOUT, getattr(exc, "browser_outcome", None)):
            raise ran_out(exc.challenge_type) from None
        raise _challenge_error(
            where,
            exc.challenge_type,
            exc.status_code,
            browser_outcome=getattr(exc, "browser_outcome", None),
        ) from None
    except wafer.WaferError as exc:
        raise SourceError(f"{where} failed: {exc}") from None

    status = resp.status_code
    if getattr(resp, "challenge_type", None):  # wafer returns (max_rotations=0) a challenge its solve did not clear
        outcome = getattr(resp, "browser_outcome", None)
        if solve_ran_out(timeout, SOLVER_REQUEST_TIMEOUT, outcome):
            raise ran_out(resp.challenge_type)
        raise _challenge_error(where, resp.challenge_type, status, browser_outcome=outcome)
    if status == 429:
        raise _rate_limited(b, where, resp.retry_after)
    text = resp.text or ""
    if _looks_like_datadome(text):
        raise _challenge_error(where, "datadome", status)
    return resp


def _parse_id(value) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value > 0:
        return str(value)
    if isinstance(value, str):
        s = value.strip()
        if s.isascii() and s.isdecimal() and int(s) > 0:
            return s
    return None


def _extract_profile_ids(data: object) -> tuple[str | None, str | None]:
    """Return ``(user_id, service_location_id)`` from a ``/api/v6.0/user/2/profile`` JSON body."""
    if not isinstance(data, dict):
        return None, None
    resp = data.get("response")
    if not isinstance(resp, dict):
        return None, None
    info = resp.get("information")
    user_id = _parse_id(info.get("userId")) if isinstance(info, dict) else None
    ref = resp.get("refData")
    loc_obj = ref.get("customerDefaultDeliveryServiceLocation") if isinstance(ref, dict) else None
    service_loc = _parse_id(loc_obj.get("serviceLocationId")) if isinstance(loc_obj, dict) else None
    return user_id, service_loc


def _extract_profile_store(data: object) -> dict | None:
    """The profile's default delivery service location (store number, city, state, ZIP), or None."""
    resp = data.get("response") if isinstance(data, dict) else None
    ref = resp.get("refData") if isinstance(resp, dict) else None
    loc = ref.get("customerDefaultDeliveryServiceLocation") if isinstance(ref, dict) else None
    return loc if isinstance(loc, dict) else None


def service_store(banner: str, service_location: str | None = None) -> str:
    """Name the store prices are for: the banner's service location and where it is."""
    b = BANNERS[banner]
    info = _service_info.get(banner) or {}
    loc = service_location or _service_locations.get(banner) or b.default_service_location
    where = ", ".join(
        str(part).strip()
        for part in (info.get("city"), " ".join(str(info.get(k) or "").strip() for k in ("state", "zip")).strip())
        if part and str(part).strip()
    )
    number_ = str(info.get("storeNumber") or "").strip()
    store = f"store {number_}" if number_ else ""
    detail = ", ".join(x for x in (store, where) if x)
    return f"{b.label} service location {loc}" + (f" ({detail})" if detail else "")


def _invalidate_ready(banner: str, seen_gen: int) -> None:
    if _ready_gen.get(banner, 0) == seen_gen:
        _session_ready.discard(banner)


async def _ensure_ready(
    banner: str,
    browser_solver,
    *,
    deadline: float | None = None,
) -> tuple[str, str, int]:
    """Warm the banner's DataDome cookies via home page + profile; return ``(user_id, service_location_id, gen)``."""
    b = BANNERS[banner]
    lock = _ready_locks.setdefault(banner, asyncio.Lock())
    async with lock:
        # Ensure session exists (and resets ready state if solver or cache_dir changed).
        await _get_solver_session(banner, browser_solver)
        if banner in _session_ready:
            return (
                _user_ids.get(banner, DEFAULT_USER_ID),
                _service_locations.get(banner, b.default_service_location),
                _ready_gen.get(banner, 0),
            )

        # First request of the session: home page clears DataDome via the browser solver.
        home_where = f"{b.label} home page"
        home_resp = await _get(
            banner, f"{b.origin}/", home_where, browser_solver=browser_solver, deadline=deadline
        )
        if home_resp.status_code != 200:
            raise SourceError(f"{home_where} answered HTTP {home_resp.status_code}")

        # Confirm/discover default delivery serviceLocationId from profile.
        # Only fall back to the banner table default when profile returns HTTP 200 without the field.
        user_id = DEFAULT_USER_ID
        service_loc = b.default_service_location
        prof_where = f"{b.label} profile"
        prof_resp = await _get(
            banner,
            profile_url(banner, DEFAULT_USER_ID),
            prof_where,
            browser_solver=browser_solver,
            headers=_api_headers(b),
            deadline=deadline,
        )
        if prof_resp.status_code != 200:
            raise SourceError(f"{prof_where} answered HTTP {prof_resp.status_code}")

        try:
            prof_data = json.loads(prof_resp.text or "")
        except ValueError:
            prof_data = None
        parsed_uid, parsed_loc = _extract_profile_ids(prof_data)
        if parsed_uid:
            user_id = parsed_uid
        if parsed_loc:
            service_loc = parsed_loc

        _user_ids[banner] = user_id
        _service_locations[banner] = service_loc
        store_info = _extract_profile_store(prof_data)
        if store_info is not None:
            _service_info[banner] = store_info
        else:
            _service_info.pop(banner, None)
        gen = _ready_gen.get(banner, 0) + 1
        _ready_gen[banner] = gen
        _session_ready.add(banner)
        return user_id, service_loc, gen


async def _get_json(
    banner: str,
    url: str,
    where: str,
    *,
    browser_solver,
    deadline: float | None = None,
    page: str | None = None,
) -> dict:
    b = BANNERS[banner]
    resp = await _get(
        banner,
        url,
        where,
        browser_solver=browser_solver,
        headers=_api_headers(b, page),
        deadline=deadline,
    )
    if resp.status_code in (401, 403):
        raise _SessionRejectedError(f"{where} answered HTTP {resp.status_code}")
    if resp.status_code == 204:
        raise NoContentError(f"{where} answered HTTP 204 (no content)")
    if resp.status_code != 200:
        raise SourceError(f"{where} answered HTTP {resp.status_code}")
    try:
        data = json.loads(resp.text or "")
    except ValueError:
        raise SourceError(f"{where} answered HTTP 200 with a body that is not JSON") from None
    if not isinstance(data, dict):
        raise SourceError(f"{where} returned a malformed JSON response")
    return data


async def _api_call(
    banner: str,
    make_url: Callable[[str, str], str],
    where: str,
    *,
    user_id: str,
    service_loc: str,
    ready_gen: int,
    browser_solver,
    deadline: float | None,
    allow_retry: bool,
    page: str | None = None,
) -> tuple[dict, str, str, int, bool]:
    """Run an API GET made from ``page`` (its Referer); on DataDome/401/403, drop ready state and retry once after
    re-warming."""
    try:
        data = await _get_json(
            banner,
            make_url(user_id, service_loc),
            where,
            browser_solver=browser_solver,
            deadline=deadline,
            page=page,
        )
        return data, user_id, service_loc, ready_gen, False
    except _SessionRejectedError:
        _invalidate_ready(banner, ready_gen)
        if not allow_retry:
            raise
        user_id, service_loc, ready_gen = await _ensure_ready(
            banner, browser_solver, deadline=deadline
        )
        try:
            data = await _get_json(
                banner,
                make_url(user_id, service_loc),
                where,
                browser_solver=browser_solver,
                deadline=deadline,
                page=page,
            )
        except _SessionRejectedError:
            _invalidate_ready(banner, ready_gen)
            raise
        return data, user_id, service_loc, ready_gen, True


def _clean_upc_str(value) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not (s.isascii() and s.isdecimal()) or _is_plu(s):
        return None
    return s


def select_matching_hit(products: list[dict], expected_upc: str, label: str = "Ahold") -> dict | None:
    """Return the first search hit whose ``upc`` equals ``expected_upc`` exactly (never matching PLUs)."""
    if not expected_upc or not (expected_upc.isascii() and expected_upc.isdecimal()) or _is_plu(expected_upc):
        return None
    for hit in products:
        if not isinstance(hit, dict):
            raise SourceError(f"{label} search returned a malformed product entry")
        hit_upc = _clean_upc_str(hit.get("upc"))
        if hit_upc == expected_upc:
            if _parse_id(hit.get("prodId")) is None:
                raise SourceError(f"{label} search returned a matching hit without a valid prodId")
            return hit
    return None


def _text(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def _opt_str(value, field: str, label: str = "Ahold") -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SourceError(f"{label} product has malformed {field}")
    return _text(value)


def _normalize_unit(raw, default: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return default
    token = raw.strip()
    return _UNITS.get(token.lower(), token)


def _extract_allergens(warnings: str | None, ingredients: str | None) -> str | None:
    """Extract allergen statements from ``extendedInfo.warnings``, skipping non-allergen warnings."""
    if warnings:
        kept: list[str] = []
        for sentence in _SENTENCE_SPLIT.split(warnings):
            part = sentence.strip()
            if part and _ALLERGEN_SENTENCE.match(part):
                kept.append(part.rstrip(". "))
        if kept:
            return ". ".join(kept) + "."
    return allergen_statement(ingredients, None)


def is_store_brand_placeholder(product: dict, brand: str | None) -> bool:
    """A private-label item's brand field holding the placeholder "Our Brand" (Giant Food's and Stop & Shop's;
    Hannaford's and Food Lion's name themselves): the site names no brand (``flags.privateLabel``)."""
    flags = product.get("flags") if isinstance(product.get("flags"), dict) else {}
    return bool(brand) and brand.strip().casefold() == "our brand" and flags.get("privateLabel") is True


def store_brand_note(banner: str, brand: str) -> str:
    return f'{BANNERS[banner].label}\'s own store brand: its brand field says "{brand.strip()}", which names no brand.'


def brand_of(product: dict, banner: str, brand: str | None, *, short: bool = False) -> str | None:
    """``brand`` as printed. For the store-brand placeholder (``is_store_brand_placeholder``) no brand is given and
    it is said to be the banner's own store brand. ``short``: the wording for a listing cell."""
    if not is_store_brand_placeholder(product, brand):
        return brand
    if short:
        return "- (store brand)"
    return f"- ({BANNERS[banner].label}'s own store brand; the site names no brand)"


def site_upc(raw) -> SiteCode:
    """What to show for a product's ``upc``. The site drops every code's leading zeros and its check digit,
    so the code is a stem: completed (never read as a full code that happens to pass), then held to the shared
    rule (PLUs and store-assigned codes are not UPCs)."""
    cleaned = raw.strip() if isinstance(raw, str) else ""
    if not (cleaned.isascii() and cleaned.isdecimal()):
        return SiteCode(None, None, f"The site's code {raw!r} is not a barcode." if cleaned else None)
    if 5 < len(cleaned) < 10:
        cleaned = cleaned.zfill(10)  # a stem that lost more leading zeros than usual
    return site_code(cleaned, stems=True)


def _parse_nutrition(nut: dict, label: str) -> tuple[str | None, float | None, list[Nutrient]]:
    if nut.get("nutritionShow") is not True:
        return None, None, [Nutrient(m, None, "", None) for m in MACROS]

    serving = _opt_str(nut.get("servingSize"), "nutrition.servingSize", label)

    calories: float | None = None
    if nut.get("totalCaloriesShow") is True:
        raw_cal = nut.get("totalCalories")
        if raw_cal is not None:
            calories = number(raw_cal)
            if calories is None:
                raise SourceError(f"{label} product has malformed totalCalories: {raw_cal!r}")

    nutrients: list[Nutrient] = []
    for canonical, val_key, show_key, unit_key, default_unit, pct_key, pct_show_key in _NUTRIENT_SPECS:
        amount: float | None = None
        if val_key is not None and nut.get(show_key) is True:
            raw_val = nut.get(val_key)
            if raw_val is not None:
                amount = number(raw_val)
                if amount is None:
                    raise SourceError(f"{label} product has malformed {val_key}: {raw_val!r}")

        percent: float | None = None
        if pct_key is not None and nut.get(pct_show_key) is True:
            raw_pct = nut.get(pct_key)
            if raw_pct is not None:
                percent = number(raw_pct)
                if percent is None:
                    raise SourceError(f"{label} product has malformed {pct_key}: {raw_pct!r}")

        unit = _normalize_unit(nut.get(unit_key), default_unit) if unit_key else default_unit
        if amount is not None or percent is not None or canonical in MACROS:
            nutrients.append(Nutrient(canonical, amount, unit, percent))

    return serving, calories, nutrients


def record_from_product(
    product: dict,
    barcode: Barcode | None = None,
    banner: str = "stopandshop",
    *,
    service_location: str | None = None,
    require_upc: bool = True,
) -> FoodRecord:
    """Convert an Ahold ``products/info`` product object into a ``FoodRecord``.

    ``require_upc=False`` (page reads) keeps an item whose ``upc`` is a produce PLU or absent:
    the record then has no UPC rather than none at all."""
    b = BANNERS[banner]
    label = b.label

    if not isinstance(product, dict):
        raise SourceError(f"{label} product payload is malformed")

    name = _opt_str(product.get("name"), "name", label)
    if not name:
        raise SourceError(f"{label} product is missing its name")

    raw_upc = product.get("upc")
    cleaned_upc = _clean_upc_str(raw_upc)
    if cleaned_upc is None and require_upc:
        raise SourceError(f"{label} product has missing or non-barcode UPC {raw_upc!r}")

    if barcode is None or cleaned_upc is None:
        code = site_upc(raw_upc)
        upc, gtin14 = code.upc or "", code.gtin14 or ""
        notes = [code.note] if code.note else []
    else:
        expected = upc_keyword(barcode)
        if expected is None or cleaned_upc != expected:
            raise SourceError(
                f"{label} product UPC {cleaned_upc!r} does not match requested UPC {barcode.code}"
            )
        upc, gtin14, notes = barcode.code, barcode.gtin14, list(barcode.notes)

    ext = product.get("extendedInfo")
    if ext is not None and not isinstance(ext, dict):
        raise SourceError(f"{label} product has malformed extendedInfo")

    brand = _opt_str(product.get("brand"), "brand", label)
    if not brand and ext:
        brand = _opt_str(ext.get("brandText"), "extendedInfo.brandText", label)
    if brand and is_store_brand_placeholder(product, brand):
        # A record's brand is what a product database stores: no brand, never the page's sentence about it.
        notes.append(store_brand_note(banner, brand))
        brand = None

    size = _opt_str(product.get("size"), "size", label)
    ingredients = _opt_str(ext.get("ingredients"), "extendedInfo.ingredients", label) if ext else None
    warnings = _opt_str(ext.get("warnings"), "extendedInfo.warnings", label) if ext else None
    allergens = _extract_allergens(warnings, ingredients)

    nut = product.get("nutrition")
    if nut is not None and not isinstance(nut, dict):
        raise SourceError(f"{label} product has malformed nutrition")

    if nut is not None:
        serving, calories, nutrients = _parse_nutrition(nut, label)
    else:
        serving, calories = None, None
        nutrients = [Nutrient(m, None, "", None) for m in MACROS]

    notes.append("Price and stock are per store and left out; this is a US product label.")
    has_nutrition = calories is not None or any(
        n.amount is not None or n.percent_dv is not None for n in nutrients
    )
    if not has_nutrition:
        notes.append(f"{label} gives no Nutrition Facts for this item.")
    if not ingredients:
        notes.append(f"{label} gives no ingredients for this item.")

    ids: dict[str, str] = {}
    if pid := _parse_id(product.get("prodId")):
        ids["prodId"] = pid
    if service_location:
        ids["serviceLocationId"] = service_location
    ids["host"] = b.host

    complete = label_is_complete(serving, calories, nutrients)

    return FoodRecord(
        upc=upc,
        gtin14=gtin14,
        name=name,
        brand=brand,
        size=size,
        serving_size=serving,
        serving_grams=serving_grams(serving),
        calories=calories,
        nutrients=nutrients,
        ingredients=ingredients,
        allergens_text=allergens,
        source=banner,
        source_ids=ids,
        fetched_via=f"{label} product API ({b.host})",
        label_complete=complete,
        notes=notes,
    )


async def find_record(
    barcode: Barcode,
    banner: str = "stopandshop",
    *,
    browser_solver=None,
    deadline: float | None = None,
) -> FoodRecord | None:
    """Return the Ahold US product record for ``barcode``, or None on a clean miss."""
    b = BANNERS[banner]
    if browser_solver is None:
        raise SourceError(
            f"{b.label} ({b.host}) requires a browser solve to pass DataDome bot protection "
            "for the Ahold banners, but no browser solver is available."
        )

    keyword = upc_keyword(barcode)
    if keyword is None:
        return None

    user_id, service_loc, ready_gen = await _ensure_ready(banner, browser_solver, deadline=deadline)

    search_where = f"{b.label} search"
    search_data, user_id, service_loc, ready_gen, retried = await _api_call(
        banner,
        lambda uid, loc: search_url(banner, keyword, loc, uid),
        search_where,
        user_id=user_id,
        service_loc=service_loc,
        ready_gen=ready_gen,
        browser_solver=browser_solver,
        deadline=deadline,
        allow_retry=True,
        page=f"{b.origin}/product-search/{keyword}",
    )
    search_resp = search_data.get("response")
    if not isinstance(search_resp, dict):
        raise SourceError(f"{search_where} returned a malformed response")
    products = search_resp.get("products")
    if products is None:
        pagination = search_resp.get("pagination")
        if isinstance(pagination, dict) and pagination.get("total") == 0:
            return None
        raise SourceError(f"{search_where} returned a response without products")
    if not isinstance(products, list):
        raise SourceError(f"{search_where} returned a malformed products list")

    hit = select_matching_hit(products, keyword, b.label)
    if hit is None:
        return None

    prod_id = _parse_id(hit.get("prodId"))
    assert prod_id is not None  # validated by select_matching_hit
    hit_upc = _clean_upc_str(hit.get("upc"))

    info_where = f"{b.label} product {prod_id}"
    info_data, user_id, service_loc, ready_gen, _ = await _api_call(
        banner,
        lambda uid, loc: product_info_url(banner, prod_id, loc, uid),
        info_where,
        user_id=user_id,
        service_loc=service_loc,
        ready_gen=ready_gen,
        browser_solver=browser_solver,
        deadline=deadline,
        allow_retry=not retried,
        page=f"{b.origin}/product/{prod_id}",
    )
    info_resp = info_data.get("response")
    if not isinstance(info_resp, dict):
        raise SourceError(f"{info_where} returned a malformed response")
    info_products = info_resp.get("products")
    if not isinstance(info_products, list):
        raise SourceError(f"{info_where} returned a response without products")
    if not info_products:
        raise SourceError(f"{info_where} returned an empty products list for matched prodId {prod_id}")
    product = info_products[0]
    if not isinstance(product, dict):
        raise SourceError(f"{info_where} returned a malformed product entry")
    info_upc = _clean_upc_str(product.get("upc"))
    if info_upc != hit_upc:
        raise SourceError(
            f"{info_where} UPC {product.get('upc')!r} does not match search hit UPC {hit_upc!r}"
        )

    return record_from_product(product, barcode, banner, service_location=service_loc)
