"""Kroger family (US) product pages: server-rendered ``window.__INITIAL_STATE__``.

Every banner answers ``GET https://<host>/p/x/<13-digit id>`` (slug ignored; the
13-digit id is the barcode without its check digit, zero-padded on the left,
i.e. ``gtin14[:-1]``). The page embeds state as
``window.__INITIAL_STATE__ = JSON.parse('<escaped JSON>')``. A miss is HTTP 200
where ``calypso.domains.products[<id>]`` has only ``metadata`` and no ``data``.

``kroger`` (www.kroger.com) answers plain wafer with no browser. Sibling banners
(``fredmeyer``, ``harristeeter``, ``ralphs``, ``kingsoopers``) sit behind Akamai's
``sec-if-cpt-container`` challenge and require the server's audited browser
solver with an isolated per-banner cookie cache. Explicit US sources only (not
in Canadian ``auto``).
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import wafer

from ..config import get_wafer_cache_dir
from ..ratelimit import (
    BackoffActive,
    DomainRateLimiter,
    fredmeyer_limiter,
    harristeeter_limiter,
    kingsoopers_limiter,
    kroger_limiter,
    ralphs_limiter,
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
from .label import number, serving_grams
from .models import MACROS, FoodRecord, Nutrient, fmt_number, label_is_complete
from .upc import Barcode, SiteCode, check_digit, short_code_note, site_code

KROGER_ORIGIN = "https://www.kroger.com"
REQUEST_TIMEOUT = 20
SOLVER_REQUEST_TIMEOUT = 90  # Per-request cap including Akamai solve; bounded by remaining lookup deadline.
MAX_RESPONSE_SIZE = 5 * 1024 * 1024


@dataclass(frozen=True)
class Banner:
    key: str
    origin: str
    label: str
    country: str
    needs_solver: bool
    limiter: DomainRateLimiter = field(compare=False, repr=False)

    @property
    def host(self) -> str:
        return self.origin.removeprefix("https://").removeprefix("http://")


BANNERS: dict[str, Banner] = {
    "kroger": Banner("kroger", KROGER_ORIGIN, "Kroger", "US", False, kroger_limiter),
    "fredmeyer": Banner("fredmeyer", "https://www.fredmeyer.com", "Fred Meyer", "US", True, fredmeyer_limiter),
    "harristeeter": Banner(
        "harristeeter", "https://www.harristeeter.com", "Harris Teeter", "US", True, harristeeter_limiter
    ),
    "ralphs": Banner("ralphs", "https://www.ralphs.com", "Ralphs", "US", True, ralphs_limiter),
    "kingsoopers": Banner(
        "kingsoopers", "https://www.kingsoopers.com", "King Soopers", "US", True, kingsoopers_limiter
    ),
}
SOLVER_BANNERS: frozenset[str] = frozenset(k for k, b in BANNERS.items() if b.needs_solver)

PLU_ID = re.compile(r"0{8}(\d{4,5})")  # a 13-digit id that is a PLU (or the store's own code) padded with zeros
_STATE_MARKER = re.compile(r"window\.__INITIAL_STATE__\s*=\s*JSON\.parse\(\s*(['\"])")

_JS_SIMPLE_ESCAPES = {
    "'": "'",
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "0": "\0",
}

_UNITS = {
    "g": "g",
    "mg": "mg",
    "µg": "µg",
    "\u03bcg": "µg",
    "ug": "µg",
    "mcg": "µg",
    "kcal": "kcal",
    "cal": "kcal",
}

_SIZE_UNITS = {
    "OUNCES": "oz",
    "OUNCE": "oz",
    "FLUID OUNCES": "fl oz",
    "GRAMS": "g",
    "GRAM": "g",
    "KILOGRAMS": "kg",
    "MILLILITERS": "mL",
    "LITERS": "L",
    "POUNDS": "lb",
    "POUND": "lb",
    "COUNT": "ct",
    "EACH": "each",
}

_PREFERRED_STATES = ("unprepared", "as packaged", "as sold")

_NUTRIENT_ORDER: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Fat", ("total fat",)),
    ("Saturated fat", ("saturated fat", "saturated")),
    ("Trans fat", ("trans fat", "trans")),
    ("Polyunsaturated fat", ("polyunsaturated fat",)),
    ("Monounsaturated fat", ("monounsaturated fat",)),
    ("Cholesterol", ("cholesterol",)),
    ("Sodium", ("sodium",)),
    ("Carbohydrate", ("total carbohydrate",)),
    ("Fibre", ("dietary fiber", "dietary fibre")),
    ("Soluble fibre", ("fiber, water soluble", "soluble fiber", "soluble fibre")),
    ("Insoluble fibre", ("fiber, water insoluble", "insoluble fiber", "insoluble fibre")),
    ("Sugars", ("sugar", "sugars", "total sugars")),
    ("Added sugars", ("added sugar", "added sugars")),
    ("Sugar alcohols", ("sugar alcohol", "sugar alcohols")),
    ("Protein", ("protein",)),
    ("Vitamin D", ("vitamin d",)),
    ("Calcium", ("calcium",)),
    ("Iron", ("iron",)),
    ("Potassium", ("potassium",)),
    ("Vitamin A", ("vitamin a",)),
    ("Vitamin C", ("vitamin c",)),
    ("Vitamin E", ("vitamin e",)),
    ("Vitamin K", ("vitamin k",)),
    ("Thiamin", ("thiamin", "thiamine")),
    ("Riboflavin", ("riboflavin",)),
    ("Niacin", ("niacin",)),
    ("Vitamin B6", ("vitamin b6",)),
    ("Folate", ("folate",)),
    ("Folic acid", ("folic acid",)),
    ("Vitamin B12", ("vitamin b12",)),
    ("Biotin", ("biotin",)),
    ("Pantothenic acid", ("pantothenic acid",)),
    ("Phosphorus", ("phosphorus", "phosphorous")),
    ("Magnesium", ("magnesium",)),
    ("Zinc", ("zinc",)),
)
_KNOWN_KEYS = {alias for _, aliases in _NUTRIENT_ORDER for alias in aliases} | {"calories"}


def kroger_id(barcode: Barcode) -> str:
    """13-digit Kroger product ID: barcode without its check digit, left-padded."""
    return barcode.gtin14[:-1]


def product_url(barcode: Barcode, banner: str = "kroger") -> str:
    return f"{BANNERS[banner].origin}/p/x/{kroger_id(barcode)}"


def _send(url: str, timeout: float = REQUEST_TIMEOUT):
    # A SyncSession belongs to one worker thread. Close it there on every exit.
    with wafer.SyncSession(
        max_retries=0,
        max_rotations=0,
        timeout=timeout,
        max_response_size=MAX_RESPONSE_SIZE,
        follow_redirects=False,
    ) as session:
        return session.get(url, headers={"Referer": ""})  # a typed address: see _fetch_page


_sessions: dict[str, wafer.AsyncSession] = {}
_session_solvers: dict[str, object] = {}
_session_cache_dirs: dict[str, str | None] = {}
_session_lock = asyncio.Lock()


def _banner_cache_dir(banner: str) -> str | None:
    """Dedicated per-banner cookie cache dir under wafer's cache dir, or None."""
    base = get_wafer_cache_dir()
    if not base:
        return None
    return str(Path(base) / "kroger" / banner)


async def _get_solver_session(banner: str, browser_solver) -> wafer.AsyncSession:
    """One persistent wafer session per solver banner with an isolated cookie cache."""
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
        session = _sessions[banner]
    return session


@close_at_shutdown
async def close_session() -> None:
    """Release cached sibling-banner sessions (the server owns the borrowed solver)."""
    async with _session_lock:
        _sessions.clear()
        _session_solvers.clear()
        _session_cache_dirs.clear()


def _rate_limited(b: Banner, retry_after: float | None) -> SourceError:
    wait = min(retry_after, 3600.0) if retry_after and retry_after > 0 else 60.0
    b.limiter.defer(wait)
    return SourceError(
        f"{b.label} product page is rate limited (HTTP 429). Retry in {b.limiter.remaining_backoff:.0f}s"
    )


def _challenge_error(
    where: str,
    challenge_type: str,
    status: int,
    *,
    solved_banner: bool,
    browser_outcome: str | None = None,
    given: float | None = None,
    cap: float = SOLVER_REQUEST_TIMEOUT,
) -> SourceError:
    if given is not None and solve_ran_out(given, cap, browser_outcome):
        return SourceError(
            f"{where}: the {challenge_type} solve had {given:.1f}s of the timeout, too little to clear it; "
            f"{raise_timeout(True)}"
        )
    if browser_outcome is not None:
        return SourceError(
            f"{where} received an unresolved {challenge_type} challenge "
            f"(HTTP {status}, browser outcome: {browser_outcome})"
        )
    if solved_banner:
        return SourceError(
            f"{where}: the browser solve did not clear the {challenge_type} challenge (HTTP {status})"
        )
    return SourceError(f"{where} received a {challenge_type} challenge (HTTP {status})")


async def _fetch_page(
    banner: str,
    url: str,
    *,
    browser_solver=None,
    deadline: float | None = None,
) -> str:
    b = BANNERS[banner]
    where = f"{b.label} product page"
    if b.needs_solver and browser_solver is None:
        raise SourceError(
            f"{b.label} ({b.host}) requires a browser solve to pass Akamai bot protection, "
            'but no browser solver is available. Use source="kroger" (www.kroger.com), '
            "which works without a browser."
        )
    per_request = SOLVER_REQUEST_TIMEOUT if b.needs_solver else REQUEST_TIMEOUT
    request_timeout(per_request, deadline, where, solving=b.needs_solver)
    try:
        await wait_for_slot(b.limiter, deadline, where)
    except BackoffActive as exc:
        raise SourceError(f"{where} is on hold after HTTP 429. Retry in {exc.remaining:.0f}s") from None
    timeout = request_timeout(per_request, deadline, where, solving=b.needs_solver)
    try:
        if b.needs_solver:
            session = await _get_solver_session(banner, browser_solver)
            # A product page is a typed address: no Referer, where wafer would send the last URL it read on the host.
            resp = await session.get(url, timeout=timeout, headers={"Referer": ""})
        else:
            resp = await asyncio.to_thread(_send, url, timeout)
    except wafer.WaferTimeout as exc:
        raise timed_out(where, exc, timeout, per_request, solving=b.needs_solver) from None
    except wafer.RateLimited as exc:
        raise _rate_limited(b, exc.retry_after) from None
    except wafer.ChallengeDetected as exc:
        raise _challenge_error(
            where,
            exc.challenge_type,
            exc.status_code,
            solved_banner=b.needs_solver,
            browser_outcome=getattr(exc, "browser_outcome", None),
            given=timeout,
            cap=per_request,
        ) from None
    except wafer.WaferError as exc:
        raise SourceError(f"{where} failed: {exc}") from None

    status = resp.status_code
    if getattr(resp, "challenge_type", None):
        raise _challenge_error(
            where,
            resp.challenge_type,
            status,
            solved_banner=b.needs_solver,
            browser_outcome=getattr(resp, "browser_outcome", None),
            given=timeout if b.needs_solver else None,
            cap=per_request,
        )
    if status == 429:
        raise _rate_limited(b, resp.retry_after)
    if status != 200:
        raise SourceError(f"{where} answered HTTP {status}")
    text = resp.text or ""
    if "sec-if-cpt-container" in text and _STATE_MARKER.search(text) is None:
        raise _challenge_error(
            where,
            "akamai",
            status,
            solved_banner=b.needs_solver,
        )
    return text


def decode_js_string(raw: str, label: str = "Kroger") -> str:
    """Decode the body of a JavaScript single- or double-quoted string literal."""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= n:
            raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (dangling escape)")
        esc = raw[i]
        i += 1
        if esc in _JS_SIMPLE_ESCAPES:
            out.append(_JS_SIMPLE_ESCAPES[esc])
        elif esc == "x":
            if i + 2 > n:
                raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (truncated \\x escape)")
            try:
                out.append(chr(int(raw[i:i + 2], 16)))
            except ValueError:
                raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (invalid \\x escape)") from None
            i += 2
        elif esc == "u":
            if i < n and raw[i] == "{":
                end = raw.find("}", i + 1)
                if end == -1:
                    raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (unterminated \\u{{}} escape)")
                try:
                    out.append(chr(int(raw[i + 1:end], 16)))
                except ValueError:
                    raise SourceError(
                        f"{label} returned malformed window.__INITIAL_STATE__ (invalid \\u{{}} escape)"
                    ) from None
                i = end + 1
            elif i + 4 <= n:
                try:
                    code = int(raw[i:i + 4], 16)
                except ValueError:
                    raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (invalid \\u escape)") from None
                i += 4
                # Combine UTF-16 surrogate pairs when adjacent.
                if 0xD800 <= code <= 0xDBFF and i + 6 <= n and raw[i:i + 2] == "\\u":
                    try:
                        low = int(raw[i + 2:i + 6], 16)
                    except ValueError:
                        low = 0
                    if 0xDC00 <= low <= 0xDFFF:
                        code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                        i += 6
                out.append(chr(code))
            else:
                raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (truncated \\u escape)")
        elif esc in ("\n", "\u2028", "\u2029"):
            continue  # JS line continuation
        elif esc == "\r":
            if i < n and raw[i] == "\n":
                i += 1
        else:
            out.append(esc)
    return "".join(out)


def extract_state(html: str, label: str = "Kroger") -> dict:
    """Extract and parse ``window.__INITIAL_STATE__ = JSON.parse('...')``."""
    match = _STATE_MARKER.search(html)
    if match is None:
        raise SourceError(f"{label} returned a non-product page (missing window.__INITIAL_STATE__)")
    quote = match.group(1)
    start = match.end()
    i = start
    n = len(html)
    while i < n:
        ch = html[i]
        if ch == "\\":
            if i + 1 >= n:
                raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (unterminated string)")
            if html[i + 1] == "\r" and i + 2 < n and html[i + 2] == "\n":
                i += 3
            else:
                i += 2
            continue
        if ch == quote:
            break
        if ch in ("\n", "\r"):
            raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (unescaped newline)")
        i += 1
    else:
        raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (unterminated string)")

    j = i + 1
    while j < n and html[j].isspace():
        j += 1
    if j >= n or html[j] != ")":
        raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__ (missing closing parenthesis)")

    decoded = decode_js_string(html[start:i], label)
    try:
        state = json.loads(decoded)
    except json.JSONDecodeError:
        raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__") from None
    if not isinstance(state, dict):
        raise SourceError(f"{label} returned malformed window.__INITIAL_STATE__")
    return state


def product_from_state(state: dict, pid: str, label: str = "Kroger") -> dict | None:
    """Return ``calypso.domains.products[pid]['data']``, None on a clean miss, or SourceError."""
    calypso = state.get("calypso")
    domains = calypso.get("domains") if isinstance(calypso, dict) else None
    products = domains.get("products") if isinstance(domains, dict) else None
    if not isinstance(products, dict):
        raise SourceError(f"{label} returned a non-product page (missing calypso product state)")
    if pid not in products:
        raise SourceError(f"{label} returned a non-product page (missing product entry for {pid})")
    entry = products[pid]
    if not isinstance(entry, dict):
        raise SourceError(f"{label} returned malformed product state")
    if "data" not in entry or entry["data"] is None:
        return None
    data = entry["data"]
    if not isinstance(data, dict):
        raise SourceError(f"{label} returned malformed product data")
    item = data.get("item")
    if item is None:
        return None
    if not isinstance(item, dict):
        raise SourceError(f"{label} returned malformed product item")
    return data


def _text(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def _opt_str(value, field: str, label: str = "Kroger") -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SourceError(f"{label} product has malformed {field}")
    return _text(value)


def _normalize_unit(raw) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    token = raw.strip()
    return _UNITS.get(token.lower(), token)


def _package_size(item: dict, label: str = "Kroger") -> str | None:
    size = _opt_str(item.get("customerFacingSize"), "item.customerFacingSize", label)
    if size:
        return size
    qty = number(item.get("pidSizeQuantity"))
    unit_raw = _opt_str(item.get("pidSizeUnitOfMeasureName"), "item.pidSizeUnitOfMeasureName", label)
    if qty is not None and qty > 0 and unit_raw:
        unit = _SIZE_UNITS.get(unit_raw.upper(), unit_raw.lower())
        return f"{fmt_number(qty)} {unit}"
    return None


def _select_prep_state(states: list[dict]) -> tuple[dict, list[dict]]:
    for idx, st in enumerate(states):
        desc = (st.get("description") or "").strip().lower() if isinstance(st.get("description"), str) else ""
        if desc in _PREFERRED_STATES:
            return st, states[:idx] + states[idx + 1:]
    return states[0], states[1:]


def _state_summary(state: dict) -> str:
    desc = _text(state.get("description")) or "unnamed state"
    serving = _text(state.get("servingSize"))
    return f"{desc} ({serving})" if serving else desc


def _parse_facts(facts: list[dict], label: str = "Kroger") -> tuple[float | None, list[Nutrient], list[str]]:
    by_lower: dict[str, tuple[str, dict]] = {}
    for row in facts:
        if not isinstance(row, dict):
            raise SourceError(f"{label} product has malformed nutriFacts entry")
        raw_name = row.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise SourceError(f"{label} product has a nutriFacts entry without a name")
        by_lower[raw_name.strip().lower()] = (raw_name.strip(), row)

    def opt_fact_number(raw, desc: str) -> float | None:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None
        parsed = number(raw)
        if parsed is None:
            raise SourceError(f"{label} product has malformed {desc}: {raw!r}")
        return parsed

    calories: float | None = None
    if "calories" in by_lower:
        _, cal_row = by_lower["calories"]
        cal_unit = _normalize_unit(cal_row.get("abbreviation"))
        if cal_unit and cal_unit != "kcal":
            raise SourceError(f"{label} product has unexpected calorie unit {cal_unit!r}")
        calories = opt_fact_number(cal_row.get("value"), "Calories value")

    nutrients: list[Nutrient] = []
    precision_notes: list[str] = []

    def add_nutrient(canonical: str, raw_name: str, row: dict) -> None:
        amount = opt_fact_number(row.get("value"), f"{raw_name} value")
        percent = opt_fact_number(row.get("dailyValue"), f"{raw_name} dailyValue")
        unit = _normalize_unit(row.get("abbreviation"))
        nutrients.append(Nutrient(canonical, amount, unit, percent))
        prec = row.get("precision")
        if isinstance(prec, str) and prec.strip().lower() == "less than" and amount is not None:
            unit_str = f" {unit}" if unit else ""
            precision_notes.append(f"{label} reports {canonical} as less than {fmt_number(amount)}{unit_str}.")

    for canonical, aliases in _NUTRIENT_ORDER:
        match = next((by_lower[a] for a in aliases if a in by_lower), None)
        if match is None:
            if canonical in MACROS:
                nutrients.append(Nutrient(canonical, None, "", None))
            continue
        raw_name, row = match
        add_nutrient(canonical, raw_name, row)

    for key_lower, (raw_name, row) in by_lower.items():
        if key_lower in _KNOWN_KEYS:
            continue
        add_nutrient(raw_name, raw_name, row)

    return calories, nutrients, precision_notes


def _resolve_gtin14(item: dict, label: str = "Kroger") -> str:
    raw_gtin = item.get("gtin14")
    if isinstance(raw_gtin, str) and raw_gtin.strip():
        gtin = raw_gtin.strip()
        if not (gtin.isascii() and gtin.isdecimal()):
            raise SourceError(f"{label} product has invalid gtin14 {raw_gtin!r}")
        return gtin
    raw_upc = item.get("upc")
    if isinstance(raw_upc, str):
        upc13 = raw_upc.strip()
        if upc13.isascii() and upc13.isdecimal() and len(upc13) == 13:
            return upc13 + str(check_digit(upc13))
    raise SourceError(f"{label} product is missing its gtin14 and upc")


def item_code(item: dict, label: str = "Kroger") -> SiteCode:
    """What to show for an item's code. A produce item's 13-digit id is its PLU padded with zeros (the site
    gives it a computed check digit, so its GTIN would read as PLU 40116): a PLU, or the store's own item code
    outside the produce ranges (``upc.short_code_kind``). Anything else is its GTIN-14 held to the shared rule
    (PLUs and store-assigned codes are not UPCs)."""
    kid = item.get("upc") if isinstance(item.get("upc"), str) else ""
    if found := PLU_ID.fullmatch(kid.strip()):
        plu = found.group(1).lstrip("0")
        return SiteCode(None, None, short_code_note(kid.strip(), f"{label}'s code"), plu)
    return site_code(_resolve_gtin14(item, label))


def record_from_product(data: dict, barcode: Barcode | None = None, banner: str | Banner = "kroger") -> FoodRecord:
    b = banner if isinstance(banner, Banner) else BANNERS[banner]
    label = b.label

    item = data.get("item")
    if not isinstance(item, dict):
        raise SourceError(f"{label} product is missing its item object")

    name = _opt_str(item.get("description"), "item.description", label)
    if not name:
        raise SourceError(f"{label} product is missing its description")

    gtin14 = _resolve_gtin14(item, label)
    if barcode is not None:
        if gtin14 != barcode.gtin14:
            raise SourceError(f"{label} product GTIN {gtin14!r} does not match requested GTIN {barcode.gtin14}")
        upc, notes = barcode.code, list(barcode.notes)
    else:
        code = item_code(item, label)
        upc, gtin14 = code.upc or "", code.gtin14 or ""
        notes = [code.note] if code.note else []

    brand_obj = item.get("brand")
    if brand_obj is not None and not isinstance(brand_obj, dict):
        raise SourceError(f"{label} product has malformed item.brand")
    brand = _opt_str(brand_obj.get("name") if brand_obj else None, "item.brand.name", label)
    if not brand:
        brand = _opt_str(item.get("omniChannelBrandName"), "item.omniChannelBrandName", label)

    size = _package_size(item, label)

    nutrition = data.get("nutrition")
    if nutrition is not None and not isinstance(nutrition, dict):
        raise SourceError(f"{label} product has malformed nutrition")

    allergens = _opt_str(nutrition.get("allergens"), "nutrition.allergens", label) if nutrition else None
    components = nutrition.get("components") if nutrition else None
    if components is not None and (not isinstance(components, list) or (components and not isinstance(components[0], dict))):
        raise SourceError(f"{label} product has malformed nutrition.components")

    comp = components[0] if components else None
    ingredients = _opt_str(comp.get("ingredients"), "nutrition.ingredients", label) if comp else None

    prep_states = comp.get("preparationStates") if comp else None
    if prep_states is not None and (not isinstance(prep_states, list) or not all(isinstance(s, dict) for s in prep_states)):
        raise SourceError(f"{label} product has malformed preparationStates")

    serving: str | None = None
    calories: float | None = None
    nutrients: list[Nutrient] = [Nutrient(m, None, "", None) for m in MACROS]
    other_states: list[dict] = []
    chosen_state: dict | None = None
    precision_notes: list[str] = []

    if prep_states:
        chosen_state, other_states = _select_prep_state(prep_states)
        serving = _opt_str(chosen_state.get("servingSize"), "preparationState.servingSize", label)
        facts = chosen_state.get("nutriFacts")
        if facts is not None:
            if not isinstance(facts, list):
                raise SourceError(f"{label} product has malformed nutriFacts")
            if facts:
                calories, nutrients, precision_notes = _parse_facts(facts, label)

    notes.append("Price and stock are per store and left out; this is a US product label.")
    if chosen_state is not None and other_states:
        others = ", ".join(_state_summary(s) for s in other_states)
        notes.append(f"Nutrition Facts shown for {_state_summary(chosen_state)}; other preparation states on the label: {others}.")
    if components and len(components) > 1:
        notes.append(f"{label} lists {len(components)} nutrition components; showing the first.")
    notes.extend(precision_notes)

    has_nutrition = calories is not None or any(
        n.amount is not None or n.percent_dv is not None for n in nutrients
    )
    if not has_nutrition:
        notes.append(f"{label} gives no Nutrition Facts for this item.")
    if not ingredients:
        notes.append(f"{label} gives no ingredients for this item.")

    ids: dict[str, str] = {}
    kid = data.get("id") or item.get("upc")
    if isinstance(kid, str) and kid.strip():
        ids["kroger_id"] = kid.strip()
    items_v1 = data.get("itemsV1")
    v1_prod = items_v1.get("product") if isinstance(items_v1, dict) else None
    if isinstance(v1_prod, dict) and isinstance(v1_prod.get("id"), str) and v1_prod["id"].strip():
        ids["product_id"] = v1_prod["id"].strip()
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
        source=b.key,
        source_ids=ids,
        fetched_via=f"{label} product page ({b.host})",
        label_complete=complete,
        notes=notes,
    )


async def find_record(
    barcode: Barcode,
    banner: str = "kroger",
    *,
    browser_solver=None,
    deadline: float | None = None,
) -> FoodRecord | None:
    """Return the Kroger-family US product record for ``barcode``, or None on a clean miss."""
    b = BANNERS[banner]
    html = await _fetch_page(
        banner,
        product_url(barcode, banner),
        browser_solver=browser_solver if b.needs_solver else None,
        deadline=deadline,
    )
    state = extract_state(html, b.label)
    data = product_from_state(state, kroger_id(barcode), b.label)
    if data is None:
        return None
    return record_from_product(data, barcode, banner)
