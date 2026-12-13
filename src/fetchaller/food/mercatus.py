"""Mercatus (Wynshop/Mi9) product pages: Save-On-Foods family and ShopRite (US).

Every banner serves product pages at ``GET /product/x-id-<14-digit GTIN>``
(the slug before ``-id-`` is ignored) with Redux state inlined as
``window.__PRELOADED_STATE__={...};``. Plain wafer passes without cookies or
store selection. A miss is HTTP 200 with empty ``product.sku`` and ``name`` and
``ui.pdpModal.pdpError`` true.
"""

from __future__ import annotations

import asyncio
import json
import re

import wafer

from ..ratelimit import (
    BackoffActive,
    DomainRateLimiter,
    pricesmartfoods_limiter,
    qualityfoods_limiter,
    saveonfoods_limiter,
    shoprite_limiter,
    urbanfare_limiter,
)
from ._base import SourceError, request_timeout, timed_out
from .label import number, serving_grams
from .models import MACROS, FoodRecord, Nutrient, fmt_number, label_is_complete
from .upc import (
    Barcode,
    InvalidBarcodeError,
    SiteCode,
    check_digit,
    parse_barcode,
    short_code,
    short_code_kind,
    short_code_note,
    site_code,
)

REQUEST_TIMEOUT = 20
MAX_RESPONSE_SIZE = 5 * 1024 * 1024  # ShopRite pages are ~2.4 MB

# banner -> (origin, label, country). Adding a Mercatus banner is one entry here and in _LIMITERS.
BANNERS: dict[str, tuple[str, str, str]] = {
    "saveon": ("https://www.saveonfoods.com", "Save-On-Foods", "CA"),
    "urbanfare": ("https://www.urbanfare.com", "Urban Fare", "CA"),
    "pricesmart": ("https://www.pricesmartfoods.com", "PriceSmart Foods", "CA"),
    "qualityfoods": ("https://www.qualityfoods.com", "Quality Foods", "CA"),
    "shoprite": ("https://www.shoprite.com", "ShopRite", "US"),
}
_OVERWAITEA = frozenset({"saveon", "urbanfare", "pricesmart", "qualityfoods"})
_LIMITERS: dict[str, DomainRateLimiter] = {
    "saveon": saveonfoods_limiter,
    "urbanfare": urbanfare_limiter,
    "pricesmart": pricesmartfoods_limiter,
    "qualityfoods": qualityfoods_limiter,
    "shoprite": shoprite_limiter,
}

_STATE_MARKER = re.compile(r"window\.__PRELOADED_STATE__\s*=\s*")
_ALLERGEN_WORDS = re.compile(r"[^\W_]+")
_CONTAINS_RE = re.compile(
    r"(?:^|[.;]\s*)contains(?:\s*:|\s+)(?!\s*(?:no\b|\d|less\b|one\b|two\b|at\s+least\b))([^.]+)",
    re.I,
)
_MAY_CONTAIN_RE = re.compile(r"\bmay contain\s*:?\s*([^.]+)", re.I)

# Complete trailing words that should not trip the 10-char serving-truncation check.
_COMPLETE_SERVING_WORDS = frozenset({
    "g", "kg", "mg", "ml", "l", "oz", "lb", "fl", "qt", "pt", "gal",
    "cup", "cups", "tbsp", "tsp", "bar", "bars", "bag", "bags", "box", "can", "cans",
    "egg", "eggs", "bun", "buns", "roll", "rolls", "loaf", "pack", "pkg", "each", "ea",
    "slice", "slices", "piece", "pieces", "scoop", "pouch", "sheet", "wafer",
    "cake", "cakes", "chip", "chips", "drop", "drops", "mint", "mints",
    "link", "links", "patty", "stick", "sticks", "strip", "strips", "cube", "cubes",
})

# Canonical Nutrition Facts order; aliases map to the same canonical name.
_NUTRIENT_ORDER: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Fat", ("total fat",)),
    ("Saturated fat", ("saturated", "saturated fat")),
    ("Trans fat", ("trans", "trans fat")),
    ("Polyunsaturated fat", ("polyunsaturated fat",)),
    ("Monounsaturated fat", ("monounsaturated fat",)),
    ("Cholesterol", ("cholesterol",)),
    ("Sodium", ("sodium",)),
    ("Carbohydrate", ("total carbohydrate",)),
    ("Fibre", ("dietary fibre", "dietary fiber")),
    ("Soluble fibre", ("soluble fibre", "soluble fiber")),
    ("Insoluble fibre", ("insoluble fibre", "insoluble fiber")),
    ("Sugars", ("sugars", "total sugars")),
    ("Added sugars", ("added sugars",)),
    ("Sugar alcohols", ("sugar alcohol", "sugar alcohols")),
    ("Other carbohydrate", ("other carbohydrate",)),
    ("Starch", ("starch",)),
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
    ("Phosphorus", ("phosphorous", "phosphorus")),
    ("Iodine", ("iodine",)),
    ("Magnesium", ("magnesium",)),
    ("Zinc", ("zinc",)),
    ("Selenium", ("selenium",)),
    ("Copper", ("copper",)),
    ("Manganese", ("manganese",)),
    ("Chromium", ("chromium",)),
    ("Molybdenum", ("molybdenum",)),
    ("Chloride", ("chloride",)),
    ("Choline", ("choline",)),
    ("Fluoride", ("fluoride",)),
    ("Salt", ("salt",)),
)
_KNOWN_KEYS = {alias for _, aliases in _NUTRIENT_ORDER for alias in aliases} | {"calories"}

# The largest Daily Value Canadian (current or pre-2016) or US labels use, in mg. A "0%" beside an amount that is at
# least 1% of it is no label's figure (a label prints 0% only below 0.5%): it is the page's unfilled default.
_LARGEST_DV_MG = {
    "Fat": 78_000, "Saturated fat": 20_000, "Cholesterol": 300, "Sodium": 2_400, "Carbohydrate": 300_000,
    "Fibre": 28_000, "Sugars": 100_000, "Added sugars": 50_000, "Potassium": 4_700, "Calcium": 1_300, "Iron": 18,
}
_MG_PER = {"g": 1000.0, "mg": 1.0, "µg": 0.001}


def _zero_dv_is_default(name: str, amount: float | None, unit: str, percent: float | None) -> bool:
    """Whether a 0 %DV is contradicted by its own amount (see ``_LARGEST_DV_MG``)."""
    largest = _LARGEST_DV_MG.get(name)
    if percent != 0 or not amount or largest is None or unit not in _MG_PER:
        return False
    return amount * _MG_PER[unit] >= largest / 100

_UNITS = {
    "g": "g", "gram": "g", "grams": "g",
    "mg": "mg", "milligram": "mg", "milligrams": "mg",
    "µg": "µg", "\u03bcg": "µg", "ug": "µg", "mcg": "µg", "microgram": "µg", "micrograms": "µg",
    "cal": "kcal", "kcal": "kcal", "calorie": "kcal", "kilocalorie": "kcal",
    "%": "%",
}


# Save-On's in-store Bake Shop items ("Fresh baked in store") carry SKUs laid out 000IIIII00000C (UPC-A 0IIIII00000C):
# a five-digit item number, a zeroed price and a check digit. They pass the check digit by construction and are the
# store's own codes. An item starting 2 is written 0002IIII00000C (four of the 39 such SKUs among the 73 Bake Shop rows
# of a "bake shop muffins" search on 2026-12-10). A manufacturer's real UPC can have the same layout (its item 00000),
# so only a Bake Shop item's code is read this way, as decided. Save-On-Foods-brand in-store items (sushi, a platter)
# carry the layout too and are not covered (docs/food-sources.md, Open).
_IN_STORE_BAKERY = re.compile(r"000([0-9]{5})00000[0-9]")
_BAKE_SHOP = "bake shop"


def sku_code(sku: str, brand) -> SiteCode:
    """What a Mercatus SKU is: the one rule for the reader and the site pages. PLUs, the store's own item codes,
    in-store bakery codes and store-assigned codes are not UPCs (no UPC, and a note). ``brand`` is the item's own
    brand field: an in-store bakery code is one only on a Bake Shop item."""
    if sku.isdecimal() and len(sku) == 14 and sku.startswith("00000000"):
        # ShopRite pads a produce PLU and a check digit out to 14 digits ("00000000040112" is PLU 4011).
        plu = sku[:-1].lstrip("0")
        return SiteCode(None, None, f"SKU {sku} is {short_code_kind(plu)} ({plu}) padded to 14 digits with a check "
                                    "digit, not a UPC/GTIN.", plu)
    bakery = _IN_STORE_BAKERY.fullmatch(sku)
    bake_shop = isinstance(brand, str) and " ".join(brand.split()).casefold() == _BAKE_SHOP
    if bakery and bake_shop and check_digit(sku[:-1]) == int(sku[-1]):
        item = bakery[1]
        layout, upc_a, item = (("0002IIII00000C", "02IIII00000C", item[1:]) if item.startswith("2")
                               else ("000IIIII00000C", "0IIIII00000C", item))
        return SiteCode(None, None, f"SKU {sku} is an in-store bakery code, laid out {layout} (UPC-A {upc_a}: item "
                                    f"{item}, a zeroed price, a check digit), not a UPC.")
    return site_code(sku)


def product_url(banner: str, barcode: Barcode) -> str:
    return f"{BANNERS[banner][0]}/product/x-id-{barcode.gtin14}"


def _send(url: str, timeout: float = REQUEST_TIMEOUT):
    # A SyncSession belongs to one worker thread. Close it there on every exit.
    with wafer.SyncSession(
        max_retries=0,
        max_rotations=0,
        timeout=timeout,
        max_response_size=MAX_RESPONSE_SIZE,
        follow_redirects=False,
    ) as session:
        return session.get(url)


def _rate_limited(limiter: DomainRateLimiter, where: str, retry_after: float | None) -> SourceError:
    wait = min(retry_after, 3600.0) if retry_after and retry_after > 0 else 60.0
    limiter.defer(wait)
    return SourceError(f"{where} is rate limited (HTTP 429). Retry in {limiter.remaining_backoff:.0f}s")


async def _fetch_page(banner: str, url: str, *, deadline: float | None = None) -> str:
    label = BANNERS[banner][1]
    limiter = _LIMITERS[banner]
    where = f"{label} product page"
    request_timeout(REQUEST_TIMEOUT, deadline, where)
    try:
        await limiter.wait(fail_on_backoff=True)
    except BackoffActive as exc:
        raise SourceError(f"{where} is on hold after HTTP 429. Retry in {exc.remaining:.0f}s") from None
    timeout = request_timeout(REQUEST_TIMEOUT, deadline, where)
    try:
        resp = await asyncio.to_thread(_send, url, timeout)
    except wafer.WaferTimeout as exc:
        raise timed_out(where, exc, timeout, REQUEST_TIMEOUT) from None
    except wafer.RateLimited as exc:
        raise _rate_limited(limiter, where, exc.retry_after) from None
    except wafer.ChallengeDetected as exc:
        raise SourceError(f"{where} received a {exc.challenge_type} challenge (HTTP {exc.status_code})") from None
    except wafer.WaferError as exc:
        raise SourceError(f"{where} failed: {exc}") from None

    status = resp.status_code
    if getattr(resp, "challenge_type", None):
        raise SourceError(f"{where} received a {resp.challenge_type} challenge (HTTP {status})")
    if status == 429:
        raise _rate_limited(limiter, where, resp.retry_after)
    if status != 200:
        raise SourceError(f"{where} answered HTTP {status}")
    return resp.text or ""


def extract_state(html: str, label: str = "Mercatus") -> dict:
    """Parse ``window.__PRELOADED_STATE__`` with ``JSONDecoder.raw_decode``."""
    match = _STATE_MARKER.search(html)
    if match is None:
        raise SourceError(f"{label} returned a non-product page (missing window.__PRELOADED_STATE__)")
    try:
        state, _ = json.JSONDecoder().raw_decode(html, match.end())
    except json.JSONDecodeError:
        raise SourceError(f"{label} returned malformed window.__PRELOADED_STATE__") from None
    if not isinstance(state, dict):
        raise SourceError(f"{label} returned malformed window.__PRELOADED_STATE__")
    return state


def product_from_state(state: dict, label: str = "Mercatus") -> dict | None:
    """Return ``state['product']``, None on a clean miss, or SourceError otherwise."""
    product = state.get("product")
    if not isinstance(product, dict):
        raise SourceError(f"{label} returned a non-product page (missing product state)")
    sku = product.get("sku")
    name = product.get("name")
    if sku is not None and not isinstance(sku, str):
        raise SourceError(f"{label} returned a malformed product (invalid sku)")
    if name is not None and not isinstance(name, str):
        raise SourceError(f"{label} returned a malformed product (invalid name)")
    if not (sku or "").strip():
        if (name or "").strip():
            raise SourceError(f"{label} returned a malformed product (missing sku)")
        ui = state.get("ui")
        pdp_modal = ui.get("pdpModal") if isinstance(ui, dict) else None
        pdp_error = pdp_modal.get("pdpError") if isinstance(pdp_modal, dict) else None
        if pdp_error is not True:
            raise SourceError(f"{label} returned a non-product page (empty product state without pdpError)")
        return None
    return product


async def find_record(
    barcode: Barcode,
    banner: str = "saveon",
    *,
    deadline: float | None = None,
) -> FoodRecord | None:
    """A verified product record, or None when the banner has no product for ``barcode``."""
    label = BANNERS[banner][1]
    html = await _fetch_page(banner, product_url(banner, barcode), deadline=deadline)
    state = extract_state(html, label)
    product = product_from_state(state, label)
    if product is None:
        return None
    return record_from_product(product, banner, barcode)


def _text(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def _opt_number(value, field: str, label: str) -> float | None:
    if value is None:
        return None
    parsed = number(value)
    if parsed is None:
        raise SourceError(f"{label} product has malformed {field}: {value!r}")
    return parsed


def _normalize_unit(row: dict) -> str:
    for key in ("abbreviation", "unit"):
        raw = row.get(key)
        if isinstance(raw, str) and raw.strip():
            token = raw.strip()
            return _UNITS.get(token.lower(), token)
    return ""


def _package_size(product: dict, label: str) -> str | None:
    raw = product.get("unitOfSize")
    if raw is None:
        raw = product.get("unitsOfSize")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SourceError(f"{label} product has malformed unitOfSize")
    qty = _opt_number(raw.get("size"), "unitOfSize.size", label)
    if qty is None or qty <= 0:
        return None
    priced_per = product.get("unitOfPrice")
    if (isinstance(priced_per, dict) and priced_per.get("type") not in (None, "each")
            and priced_per.get("type") == raw.get("type") and number(priced_per.get("size")) == qty):
        return None  # a by-weight item's pricing unit ($1.29/100g, priced per 100 g) is not a package
    unit = _text(raw.get("abbreviation"))
    if not unit:
        fallback = _text(raw.get("type")) or _text(raw.get("label"))
        unit = fallback.lower() if fallback else None
    return f"{fmt_number(qty)} {unit}" if unit else None


def _looks_truncated(raw_desc: str, cleaned: str) -> bool:
    if cleaned.count("(") != cleaned.count(")"):
        return True
    if len(raw_desc) == 10 and not raw_desc[-1].isspace():
        last = cleaned.split()[-1].rstrip(".,;:)")
        if last and not last.isdecimal() and last.lower() not in _COMPLETE_SERVING_WORDS:
            return True
    return False


def _serving(product: dict, label: str) -> tuple[str | None, float | None, bool]:
    info = product.get("servingSize")
    if info is None:
        return None, None, False
    if not isinstance(info, dict):
        raise SourceError(f"{label} product has malformed servingSize")
    raw_desc = info.get("description")
    if raw_desc is not None and not isinstance(raw_desc, str):
        raise SourceError(f"{label} product has malformed servingSize.description")
    desc = _text(raw_desc)
    truncated = False
    if desc:
        if desc[:4].lower() == "per ":
            desc = "Per " + desc[4:]
        truncated = _looks_truncated(raw_desc or "", desc)
    grams = serving_grams(desc[4:] if desc and desc[:4].lower() == "per " else desc)
    if grams is None:
        stype = _text(info.get("type"))
        ssize = _opt_number(info.get("size"), "servingSize.size", label)
        if stype and stype.lower() == "gram" and ssize is not None and ssize > 0:
            grams = ssize
    return desc, grams, truncated


def _allergens(product: dict, ingredients: str | None) -> str | None:
    parts: list[str] = []

    def add(statement: str) -> None:
        words = _ALLERGEN_WORDS.findall(statement.casefold())
        if words and all(_ALLERGEN_WORDS.findall(existing.casefold()) != words for existing in parts):
            parts.append(statement)

    attrs = product.get("attributes_ext")
    advice = attrs.get("_allergy_advice") if isinstance(attrs, dict) else None
    raw_val = advice.get("value") if isinstance(advice, dict) else None
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            parsed = json.loads(raw_val)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            contains: list[str] = []
            may_contain: list[str] = []
            for allergen, relation in parsed.items():
                if not isinstance(allergen, str) or not isinstance(relation, str):
                    continue
                rel = relation.strip().lower()
                if rel == "contains":
                    contains.append(allergen.strip())
                elif rel == "may contain":
                    may_contain.append(allergen.strip())
            if contains:
                add(f"Contains: {', '.join(contains)}")
            if may_contain:
                add(f"May contain: {', '.join(may_contain)}")

    if ingredients:
        if match := _CONTAINS_RE.search(ingredients):
            add(f"Contains: {match.group(1).strip()}")
        if match := _MAY_CONTAIN_RE.search(ingredients):
            add(f"May contain: {match.group(1).strip()}")

    return ". ".join(part.rstrip(". ") for part in parts) + "." if parts else None


def _nutrition_panel(product: dict, label: str) -> dict | None:
    profiles = product.get("nutritionProfiles")
    if profiles is None:
        return None
    if not isinstance(profiles, dict):
        raise SourceError(f"{label} product has malformed nutritionProfiles")
    for key, value in profiles.items():
        if isinstance(key, str) and key.lower() == "nutrition":
            if not isinstance(value, dict):
                raise SourceError(f"{label} product has malformed nutrition profile")
            return value
    return None


def _parse_nutrients(panel: dict | None, label: str) -> tuple[float | None, list[Nutrient], list[str]]:
    """(calories, nutrients, the names whose 0 %DV was dropped as the page's default)."""
    if not panel:
        return None, [Nutrient(name, None, "", None) for name in MACROS], []

    lowered: dict[str, tuple[str, dict]] = {}
    for raw_key, row in panel.items():
        if not isinstance(raw_key, str) or not isinstance(row, dict):
            raise SourceError(f"{label} product has malformed nutrient {raw_key!r}")
        lowered[raw_key.strip().lower()] = (raw_key.strip(), row)

    calories: float | None = None
    if "calories" in lowered:
        _, cal_row = lowered["calories"]
        cal_unit = _normalize_unit(cal_row)
        if cal_unit and cal_unit != "kcal":
            raise SourceError(f"{label} product has unexpected calorie unit {cal_unit!r}")
        calories = _opt_number(cal_row.get("size"), "calories.size", label)

    nutrients: list[Nutrient] = []
    defaults: list[str] = []
    for canonical, aliases in _NUTRIENT_ORDER:
        match = next((lowered[a] for a in aliases if a in lowered), None)
        if match is None:
            if canonical in MACROS:
                nutrients.append(Nutrient(canonical, None, "", None))
            continue
        raw_key, row = match
        amount = _opt_number(row.get("size"), f"{raw_key}.size", label)
        percent = _opt_number(row.get("percentDailyValue"), f"{raw_key}.percentDailyValue", label)
        unit = _normalize_unit(row)
        if _zero_dv_is_default(canonical, amount, unit, percent):
            percent = None
            defaults.append(canonical)
        nutrients.append(Nutrient(canonical, amount, unit, percent))

    # Preserve any unexpected nutrient keys rather than silently dropping them.
    for key_lower, (raw_key, row) in lowered.items():
        if key_lower in _KNOWN_KEYS:
            continue
        amount = _opt_number(row.get("size"), f"{raw_key}.size", label)
        percent = _opt_number(row.get("percentDailyValue"), f"{raw_key}.percentDailyValue", label)
        if amount is not None or percent is not None:
            nutrients.append(Nutrient(raw_key[:1].upper() + raw_key[1:], amount, _normalize_unit(row), percent))

    return calories, nutrients, defaults


def record_from_product(product: dict, banner: str = "saveon", barcode: Barcode | None = None) -> FoodRecord:
    origin, label, _country = BANNERS[banner]
    host = origin.removeprefix("https://").removeprefix("http://")

    sku = product.get("sku")
    name = product.get("name")
    if not isinstance(sku, str) or not sku.strip():
        raise SourceError(f"{label} product is missing its sku")
    sku = sku.strip()
    if not isinstance(name, str) or not name.strip():
        raise SourceError(f"{label} product is missing its name")

    if barcode is not None:
        if sku != barcode.gtin14:
            raise SourceError(f"{label} product SKU {sku!r} does not match requested GTIN {barcode.gtin14}")
        upc, gtin14, notes = barcode.code, barcode.gtin14, list(barcode.notes)
    elif sku.isdecimal() and len(sku) < 8:
        upc, gtin14 = "", ""
        notes = [short_code_note(sku, "SKU") if short_code(sku) else f"SKU {sku} is too short for a UPC/GTIN."]
    else:
        try:
            parsed = parse_barcode(sku)
        except InvalidBarcodeError as exc:
            raise SourceError(f"{label} product has invalid SKU {sku!r}: {exc}") from None
        upc, gtin14, notes = parsed.code, parsed.gtin14, list(parsed.notes)

    brand_raw = product.get("brand")
    if brand_raw is not None and not isinstance(brand_raw, str):
        raise SourceError(f"{label} product has malformed brand")
    brand = _text(brand_raw)

    code = sku_code(sku, brand_raw)
    if code.upc is None:
        # A code that passes the check digit can still be the store's own (an in-store bakery code, a padded PLU, a
        # store-assigned code): never a UPC or a GTIN, whether it was looked up or read.
        if upc:
            notes += [code.note] if code.note else []
        upc, gtin14 = "", ""

    ingredients_raw = product.get("ingredients")
    if ingredients_raw is not None and not isinstance(ingredients_raw, str):
        raise SourceError(f"{label} product has malformed ingredients")
    ingredients = _text(ingredients_raw)

    size = _package_size(product, label)
    serving, grams, truncated = _serving(product, label)
    panel = _nutrition_panel(product, label)
    calories, nutrients, dv_defaults = _parse_nutrients(panel, label)

    if dv_defaults:
        names = ", ".join(dv_defaults[:-1]) + " and " + dv_defaults[-1] if len(dv_defaults) > 1 else dv_defaults[0]
        notes.append(f"{label} gives 0% Daily Value for {names}, which the amounts contradict (at least 1% on any "
                     "label): the page's unfilled default, shown as -.")
    if banner in _OVERWAITEA:
        notes.append("Price is per store and left out; label is the same across Overwaitea banners.")
    else:
        notes.append("Price is per store and left out; this is a US product label.")
    if truncated and serving:
        notes.append(f"{label} appears to truncate the serving size description ({serving!r}).")
    if not panel:
        notes.append(f"{label} gives no Nutrition Facts for this item.")
    if not ingredients:
        notes.append(f"{label} gives no ingredients for this item.")

    return FoodRecord(
        upc=upc,
        gtin14=gtin14,
        name=_text(name) or sku,
        brand=brand,
        size=size,
        serving_size=serving,
        serving_grams=grams,
        calories=calories,
        nutrients=nutrients,
        ingredients=ingredients,
        allergens_text=_allergens(product, ingredients),
        source=banner,
        source_ids={"sku": sku, "host": host},
        fetched_via=f"{label} product page ({host})",
        label_complete=label_is_complete(serving, calories, nutrients),
        notes=notes,
    )
