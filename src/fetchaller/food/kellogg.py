"""Kellogg's Canada cereal labels from wkkellogg.ca's Yext smartLabel API.

Queries ``cdn.yextapis.com/v2/accounts/me/content/smartLabel`` by 14-digit GTIN.
Yext returns up to three locale records per label (``fr-CA``, ``en-US``,
``en-CA``) sharing one id; this module selects ``en-CA`` (falling back to
``fr-CA`` if absent) and ignores ``en-US``. One label covers all pack sizes of
a product, so the record has no package size.
"""

from __future__ import annotations

import asyncio
import html
import json
import re

import wafer

from ..ratelimit import BackoffActive, yext_limiter
from ._base import SourceError, request_timeout, timed_out, wait_for_slot
from .label import allergen_statement, number, serving_grams
from .models import MACROS, FoodRecord, Nutrient, label_is_complete
from .sites._maker import sat_trans_note
from .upc import Barcode

SMARTLABEL_URL = "https://cdn.yextapis.com/v2/accounts/me/content/smartLabel"
YEXT_API_VERSION = "20250103"
# Public client key shipped in wkkellogg.ca's scripts/fetch.js (line ~138,
# productEndpoint) to every browser. It may rotate.
YEXT_PUBLIC_API_KEY = "ebb4ac611dd26217320c751b4b519276"

REQUEST_TIMEOUT = 20
MAX_RESPONSE_SIZE = 2 * 1024 * 1024

_HEADERS = {
    "Accept": "application/json",
    "Origin": "https://www.wkkellogg.ca",
    "Referer": "https://www.wkkellogg.ca/",
}

_BLOCK_TAG_RE = re.compile(r"<(?:br\s*/?|/?(?:p|div|li)\b[^>]*)>", re.I)
_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
_LABEL_WORD = re.compile(r"^\s*ingr[eé]dients\s*:\s*", re.I)
# smartLabel writes "<" and ">" as the empty tags <lt/> and <gt/>: Apple Jacks' protein is "<lt/>1 g" (2026-12-10).
_SIGN_TAG_RE = re.compile(r"<\s*(lt|gt)\s*/\s*>", re.I)
_SIGNS = {"lt": "<", "gt": ">"}
# A bound the label prints rather than a figure ("<1 g", "<5"): kept as written, never read as its number.
_BOUND_RE = re.compile(r"^[<>]\s*\d+(?:\.\d+)?\s*[^\d\s]*$")
_QUANTITY_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([A-Za-zµ\u03bc%]+)?\s*$")

_UNITS = {
    "g": "g",
    "mg": "mg",
    "µg": "µg",
    "\u03bcg": "µg",
    "ug": "µg",
    "mcg": "µg",
    "cal": "kcal",
    "kcal": "kcal",
}

# (canonical name, amount keys in priority order, %DV keys in priority order)
# Note: a Canadian label has no %DV for carbohydrate, added sugars or protein; a record that gives one holds a
# US-format label (``_US_ONLY_DV``). Calcium/Iron use _CA_ keys; Niacin uses NiacinEq for amount and Niacin for %DV.
_NUTRIENT_SPECS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("Fat", ("c_nL_Total_Fat_Serving_Size",), ("c_nL_Total_Fat_PCT_DV_Serving_Size",)),
    ("Saturated fat", ("c_nL_Saturated_Fat_Serving_Size",), ("c_nL_Saturated_Fat_PCT_DV_Serving_Size",)),
    ("Trans fat", ("c_nL_Trans_Fat_Serving_Size",), ()),
    ("Polyunsaturated fat", ("c_nL_Polyunsaturated_Fat_Serving_Size",), ()),
    ("Monounsaturated fat", ("c_nL_Monounsaturated_Fat_Serving_Size",), ()),
    ("Cholesterol", ("c_nL_Cholesterol_Serving_Size",), ("c_nL_Cholesterol_PCT_DV_Serving_Size",)),
    ("Sodium", ("c_nL_Sodium_Serving_Size",), ("c_nL_Sodium_PCT_DV_Serving_Size",)),
    ("Carbohydrate", ("c_nL_Total_Carbohydrate_Serving_Size",), ("c_nL_Total_Carbohydrate_PCT_DV_SS",)),
    ("Fibre", ("c_nL_Dietary_Fiber_Serving_Size",), ("c_nL_Dietary_Fiber_PCT_DV_Serving_Size",)),
    ("Soluble fibre", ("c_nL_Soluble_Fiber_Serving_Size",), ()),
    ("Insoluble fibre", ("c_nL_Insoluble_Fiber_Serving_Size",), ()),
    ("Sugars", ("c_nL_Sugars_Serving_Size",), ("c_nL_Sugars_PCT_DV_Serving_Size",)),
    ("Added sugars", ("c_nL_Added_Sugars_Serving_Size",), ("c_nL_Added_Sugars_PCT_DV_Serving_Size",)),
    ("Sugar alcohols", ("c_nL_Sugar_Alcohol_Serving_Size",), ()),
    ("Protein", ("c_nL_Protein_Serving_Size",), ("c_nL_Protein_PCT_DV_Serving_Size",)),
    ("Potassium", ("c_nL_Potassium_Serving_Size",), ("c_nL_Potassium_PCT_DV_Serving_Size",)),
    ("Calcium", ("c_nL_CA_Calcium_mg_per_serving", "c_nL_Calcium_Serving_Size"), ("c_nL_Calcium_PCT_DV_Serving_Size",)),
    ("Iron", ("c_nL_CA_Iron_mg_per_serving", "c_nL_Iron_Serving_Size"), ("c_nL_Iron_PCT_DV_Serving_Size",)),
    ("Vitamin D", ("c_nL_Vitamin_D_Serving_Size",), ("c_nL_Vitamin_D_PCT_DV_Serving_Size",)),
    ("Vitamin A", ("c_nL_Vitamin_A_Serving_Size",), ("c_nL_Vitamin_A_PCT_DV_Serving_Size",)),
    ("Vitamin E", ("c_nL_Vitamin_E_Serving_Size",), ("c_nL_Vitamin_E_PCT_DV_Serving_Size",)),
    ("Vitamin C", ("c_nL_Vitamin_C_Serving_Size",), ("c_nL_Vitamin_C_PCT_DV_Serving_Size",)),
    ("Thiamin", ("c_nL_Thiamin_Serving_Size",), ("c_nL_Thiamin_PCT_DV_Serving_Size",)),
    ("Riboflavin", ("c_nL_Riboflavin_Serving_Size",), ("c_nL_Riboflavin_PCT_DV_Serving_Size",)),
    ("Niacin", ("c_nL_NiacinEq_Serving_Size", "c_nL_Niacin_Serving_Size"), ("c_nL_Niacin_PCT_DV_Serving_Size",)),
    ("Vitamin B6", ("c_nL_Vitamin_B6_Serving_Size",), ("c_nL_Vitamin_B6_PCT_DV_Serving_Size",)),
    ("Folate", ("c_nL_Folate_Serving_Size",), ("c_nL_Folate_PCT_DV_Serving_Size",)),
    ("Folic acid", ("c_nL_Folic_Acid_Serving_Size",), ("c_nL_Folic_Acid_PCT_DV_Serving_Size",)),
    ("Vitamin B12", ("c_nL_Vitamin_B12_Serving_Size",), ("c_nL_Vitamin_B12_PCT_DV_Serving_Size",)),
    ("Pantothenic acid", ("c_nL_Pantothenic_Acid_Serving_Size",), ("c_nL_Pantothenic_Acid_PCT_DV_Serving_Size",)),
    ("Phosphorus", ("c_nL_Phosphorus_Serving_Size",), ("c_nL_Phosphorus_PCT_DV_Serving_Size",)),
    ("Magnesium", ("c_nL_Magnesium_Serving_Size",), ("c_nL_Magnesium_PCT_DV_Serving_Size",)),
    ("Zinc", ("c_nL_Zinc_Serving_Size",), ("c_nL_Zinc_PCT_DV_Serving_Size",)),
    ("Manganese", ("c_nL_Manganese_mg_Serving_Size",), ("c_nL_Manganese_PCT_DV_Serving_Size",)),
    ("Selenium", ("c_nL_Selenium_Serving_Size",), ("c_nL_Selenium_PCT_DV_Serving_Size",)),
)

# % Daily Values only a US label prints. Some Canadian records hold one (Kashi GO, Bear Naked; 2026-12-10): no
# product name or ingredients, no sugars %DV, and a saturated fat %DV for saturated fat alone.
_US_ONLY_DV = (
    ("carbohydrate", "c_nL_Total_Carbohydrate_PCT_DV_SS"),
    ("added sugars", "c_nL_Added_Sugars_PCT_DV_Serving_Size"),
    ("protein", "c_nL_Protein_PCT_DV_Serving_Size"),
)
# A field of the label's per-serving column. The with-milk column (``_Secondary``) is not read.
_PER_SERVING_KEY = re.compile(r"^c_nL_\w+_(?:Serving_Size|SS|per_serving)$")


def smartlabel_url(barcode: Barcode) -> str:
    return (
        f"{SMARTLABEL_URL}?api_key={YEXT_PUBLIC_API_KEY}"
        f"&v={YEXT_API_VERSION}&c_GTINListContent={barcode.gtin14}"
    )


def _send(url: str, timeout: float = REQUEST_TIMEOUT):
    # A SyncSession belongs to one worker thread. Close it there on every exit.
    with wafer.SyncSession(
        max_retries=0,
        max_rotations=0,
        timeout=timeout,
        max_response_size=MAX_RESPONSE_SIZE,
        follow_redirects=False,
    ) as session:
        return session.get(url, headers=_HEADERS)


def _rate_limited(retry_after: float | None) -> SourceError:
    wait = min(retry_after, 3600.0) if retry_after and retry_after > 0 else 60.0
    yext_limiter.defer(wait)
    return SourceError(
        f"Kellogg's smartLabel is rate limited (HTTP 429). Retry in {yext_limiter.remaining_backoff:.0f}s"
    )


def _yext_error(data) -> str:
    meta = data.get("meta") if isinstance(data, dict) else None
    errors = meta.get("errors") if isinstance(meta, dict) else None
    if not isinstance(errors, list) or not errors:
        return ""
    first = errors[0]
    message = first.get("message") if isinstance(first, dict) else first
    if isinstance(message, str) and message.strip():
        return f" ({' '.join(message.split())[:200]})"
    return ""


async def _fetch_docs(barcode: Barcode, *, deadline: float | None = None) -> list[dict]:
    where = "Kellogg's smartLabel"
    request_timeout(REQUEST_TIMEOUT, deadline, where)
    try:
        await wait_for_slot(yext_limiter, deadline, where)
    except BackoffActive as exc:
        raise SourceError(f"{where} is on hold after HTTP 429. Retry in {exc.remaining:.0f}s") from None
    timeout = request_timeout(REQUEST_TIMEOUT, deadline, where)
    url = smartlabel_url(barcode)
    try:
        resp = await asyncio.to_thread(_send, url, timeout)
    except wafer.WaferTimeout as exc:
        raise timed_out(where, exc, timeout, REQUEST_TIMEOUT) from None
    except wafer.RateLimited as exc:
        raise _rate_limited(exc.retry_after) from None
    except wafer.ChallengeDetected as exc:
        raise SourceError(f"{where} received a {exc.challenge_type} challenge (HTTP {exc.status_code})") from None
    except wafer.WaferError as exc:
        raise SourceError(f"{where} failed: {exc}") from None

    status = resp.status_code
    if status == 429:
        raise _rate_limited(resp.retry_after)
    if getattr(resp, "challenge_type", None):
        raise SourceError(f"{where} received a {resp.challenge_type} challenge (HTTP {status})")

    try:
        data = json.loads(resp.text or "")
    except ValueError:
        data = None
        if status == 200:
            raise SourceError(f"{where} answered HTTP 200 with a body that is not JSON") from None

    detail = _yext_error(data)
    if status in (401, 403):
        raise SourceError(
            f"{where} refused the request (HTTP {status}{detail}). The public client key in "
            "food/kellogg.py (from wkkellogg.ca's scripts/fetch.js) may have rotated"
        )
    if status != 200:
        raise SourceError(f"{where} answered HTTP {status}{detail}")
    if not isinstance(data, dict):
        raise SourceError(f"{where} returned a malformed response")
    if detail:
        raise SourceError(f"{where} returned an API error{detail}")
    meta = data.get("meta")
    if isinstance(meta, dict) and meta.get("errors"):
        raise SourceError(f"{where} returned an API error")

    body = data.get("response")
    if not isinstance(body, dict):
        raise SourceError(f"{where} answered HTTP 200 without a response object")
    docs = body.get("docs")
    count = body.get("count")
    if docs is None and type(count) is int and count == 0:
        return []  # Yext's real miss: {"response": {"docs": null, "count": 0}}
    if not isinstance(docs, list) or not all(isinstance(doc, dict) for doc in docs):
        raise SourceError(f"{where} answered HTTP 200 without a list of docs")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
        raise SourceError(f"{where} returned a malformed count")
    if not docs and count:
        raise SourceError(f"{where} reported count {count} with no docs")
    return docs


def select_doc(docs: list[dict], prefer: str = "en-CA") -> tuple[dict, str]:
    """Select the Canadian locale doc (``prefer``, else the other of ``en-CA``/``fr-CA``); never ``en-US``."""
    found: dict[str, dict] = {}
    for doc in docs:
        key = doc.get("$key")
        locale = key.get("locale") if isinstance(key, dict) else None
        if not isinstance(locale, str) or not locale.strip():
            raise SourceError("Kellogg's smartLabel doc is missing $key.locale")
        if locale in ("en-CA", "fr-CA"):
            found.setdefault(locale, doc)
    other = "fr-CA" if prefer == "en-CA" else "en-CA"
    for locale in (prefer, other):
        if locale in found:
            return found[locale], locale
    raise SourceError(f"Kellogg's smartLabel returned no Canadian ({prefer}) locale doc")


def _signs(value: str) -> str:
    """smartLabel's <lt/> and <gt/> as the signs they stand for."""
    return _SIGN_TAG_RE.sub(lambda m: _SIGNS[m.group(1).lower()], value)


def strip_html(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SourceError(f"Kellogg's smartLabel has malformed text value: {value!r}")
    # <lt/> and <gt/> are signs, not markup: escaped here, so the tag strip below keeps them and unescape restores them
    text = _SIGN_TAG_RE.sub(lambda m: f"&{m.group(1).lower()};", value)
    text = _BLOCK_TAG_RE.sub(" ", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    return " ".join(text.split()) or None


def _parse_quantity(value, field: str) -> tuple[float | None, str, str | None]:
    """(amount, unit, as written): a bound ("<1 g") has no amount and is returned as the label writes it."""
    if value is None:
        return None, "", None
    if not isinstance(value, str):
        raise SourceError(f"Kellogg's smartLabel has malformed {field}: {value!r}")
    cleaned = " ".join(_signs(value).split())
    if not cleaned:
        return None, "", None
    match = _QUANTITY_RE.match(cleaned)
    if not match:
        if _BOUND_RE.match(cleaned):
            return None, "", cleaned
        raise SourceError(f"Kellogg's smartLabel has malformed {field}: {value!r}")
    amount = number(match.group(1))
    if amount is None:
        raise SourceError(f"Kellogg's smartLabel has malformed {field}: {value!r}")
    raw_unit = match.group(2) or ""
    unit = _UNITS.get(raw_unit.lower(), raw_unit) if raw_unit else ""
    return amount, unit, None


def _parse_percent(value, field: str) -> tuple[float | None, str | None]:
    """(% Daily Value, as written): a bound ("<1") has no figure and is returned as the label writes it ("<1%")."""
    if value is None:
        return None, None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        parsed = number(value)
        if parsed is None:
            raise SourceError(f"Kellogg's smartLabel has malformed {field}: {value!r}")
        return parsed, None
    if not isinstance(value, str):
        raise SourceError(f"Kellogg's smartLabel has malformed {field}: {value!r}")
    cleaned = " ".join(_signs(value).split()).rstrip("%").strip()
    if not cleaned:
        return None, None
    if _BOUND_RE.match(cleaned):
        return None, f"{cleaned}%"
    parsed = number(cleaned)
    if parsed is None:
        raise SourceError(f"Kellogg's smartLabel has malformed {field}: {value!r}")
    return parsed, None


def _first_present(doc: dict, keys: tuple[str, ...]) -> tuple[str | None, object]:
    for key in keys:
        if key not in doc or doc[key] is None:
            continue
        val = doc[key]
        if isinstance(val, str) and not val.strip():
            continue
        return key, val
    return None, None


_KNOWN_EXTRA = {"c_nL_Calories_Serving_Size", "c_nL_Serving_Size_g", "c_nL_Serving_Size_Description"}


def _unmapped_nutrient_keys(doc: dict) -> list[str]:
    """Non-empty per-serving ``c_nL_*`` keys (``_Serving_Size``, ``_SS``, ``_per_serving``) no spec reads, so a new
    nutrient shows up instead of vanishing."""
    mapped = {k for _, a, d in _NUTRIENT_SPECS for k in (*a, *d)} | _KNOWN_EXTRA
    out = []
    for key, val in sorted(doc.items()):
        if not _PER_SERVING_KEY.match(key) or key in mapped:
            continue
        if val is None or (isinstance(val, str) and not val.strip()):
            continue
        out.append(key)
    return out


def _parse_nutrients(doc: dict) -> list[Nutrient]:
    # Yext pairs c_nL_Folate_Serving_Size with c_nL_Folic_Acid_PCT_DV_Serving_Size
    # when there is no separate c_nL_Folic_Acid_Serving_Size field.
    raw_folic = doc.get("c_nL_Folic_Acid_Serving_Size")
    has_separate_folic_acid = (
        bool(raw_folic.strip()) if isinstance(raw_folic, str) else raw_folic is not None
    )
    nutrients: list[Nutrient] = []
    for canonical, amount_keys, dv_keys in _NUTRIENT_SPECS:
        if canonical == "Folate" and not has_separate_folic_acid:
            dv_keys = (*dv_keys, "c_nL_Folic_Acid_PCT_DV_Serving_Size")
        elif canonical == "Folic acid" and not has_separate_folic_acid:
            continue

        amt_key, raw_amt = _first_present(doc, amount_keys)
        dv_key, raw_dv = _first_present(doc, dv_keys)
        if amt_key is None and dv_key is None:
            if canonical in MACROS:
                nutrients.append(Nutrient(canonical, None, "", None))
            continue
        amount, unit, amount_written = _parse_quantity(raw_amt, amt_key or canonical)
        percent, percent_written = _parse_percent(raw_dv, dv_key or canonical)
        # A bound ("<1 g") stays in the row's name as written, as on every maker's label (``_maker.nutrient``)
        name = canonical + (f" ({amount_written})" if amount_written else "")
        name += f" (% Daily Value {percent_written})" if percent_written else ""
        if amount is not None or percent is not None or name != canonical or canonical in MACROS:
            nutrients.append(Nutrient(name, amount, unit, percent))
    return nutrients


def record_from_doc(
    doc: dict, barcode: Barcode, locale: str = "en-CA", wanted: str = "en-CA", brand: str | None = "Kellogg's"
) -> FoodRecord:
    """``brand``: smartLabel names only the brand line (``c_consumerBrands``), so the brand is the caller's (the
    site's catalogue names Kashi and Bear Naked too); a bare UPC lookup assumes Kellogg's."""
    gtins = doc.get("c_GTINListContent")
    if not isinstance(gtins, list) or not all(isinstance(g, str) for g in gtins):
        raise SourceError("Kellogg's smartLabel doc is missing c_GTINListContent")
    if barcode.gtin14 not in gtins:
        raise SourceError(
            f"Kellogg's smartLabel doc does not list requested GTIN {barcode.gtin14}"
        )

    raw_name = strip_html(doc.get("c_productName"))
    name = raw_name.rstrip("*").strip() if raw_name else None
    notes = list(barcode.notes)
    if not name:
        maker = brand or "Kellogg's"  # the caller's brand: a Kashi item is no "Kellogg's product"
        name = f"{maker} product (name not provided by smartLabel)"
        notes.append("Kellogg's smartLabel did not provide a product name.")
    if locale != wanted:
        notes.append(f"Only the {locale} smartLabel record was returned (no {wanted} doc).")

    serving_desc = strip_html(doc.get("c_nL_Serving_Size_Description"))
    serving_g = strip_html(doc.get("c_nL_Serving_Size_g"))
    if serving_desc and serving_g:
        serving = (
            serving_desc
            if serving_g.lower() in serving_desc.lower()
            else f"{serving_desc} ({serving_g})"
        )
    else:
        serving = serving_desc or serving_g

    grams = serving_grams(serving_g) if serving_g else serving_grams(serving)

    raw_calories = doc.get("c_nL_Calories_Serving_Size")
    calories: float | None = None
    if raw_calories is not None:
        if isinstance(raw_calories, (int, float)) and not isinstance(raw_calories, bool):
            calories = number(raw_calories)
            if calories is None:
                raise SourceError(f"Kellogg's smartLabel has malformed calories: {raw_calories!r}")
        else:
            calories, cal_unit, calories_written = _parse_quantity(raw_calories, "c_nL_Calories_Serving_Size")
            if cal_unit and cal_unit != "kcal":
                raise SourceError(f"Kellogg's smartLabel has unexpected calorie unit {cal_unit!r}")
            if calories_written:  # a bound is no figure: said, never read as one
                notes.append(f'Kellogg\'s smartLabel gives calories as "{calories_written}", not a figure.')

    nutrients = _parse_nutrients(doc)
    unmapped = _unmapped_nutrient_keys(doc)
    if unmapped:
        notes.append("smartLabel gives nutrient fields this reader does not map: " + ", ".join(unmapped) + ".")
    # A Canadian label's one %DV on the saturated row covers trans fat too (every maker's note); a US label's does not
    us_only = [name for name, key in _US_ONLY_DV if _first_present(doc, (key,))[0]]
    if us_only:
        rows = us_only[0] if len(us_only) == 1 else ", ".join(us_only[:-1]) + " and " + us_only[-1]
        # the row's name can carry a bound as written ("Saturated fat (<1 g)")
        saturated = next((n for n in nutrients if n.name.split(" (")[0] == "Saturated fat"), None)
        alone = (", so its saturated fat % Daily Value is for saturated fat alone"
                 if saturated is not None and saturated.percent_dv is not None else "")
        notes.append(
            f"This {locale} smartLabel record is a US-format label: it gives a % Daily Value for {rows}, which a "
            f"Canadian label does not print{alone}."
        )
    elif sat_trans := sat_trans_note(nutrients):
        notes.append(sat_trans)
    # The field opens with the label's own bold "Ingredients:" ("Ingrédients :"), which is not an ingredient.
    ingredients = _LABEL_WORD.sub("", strip_html(doc.get("c_nL_Ingredients_Portal")) or "") or None
    allergens = strip_html(doc.get("c_nL_Allergen_Information_Complete"))
    if not allergens:
        allergens = allergen_statement(ingredients, None)

    # The record's size stays None (shown "-"): smartLabel has no package size. Saying so in a note contradicted
    # the size the site's product page shows from its catalogue.
    if len(gtins) > 1:
        notes.append(f"Kellogg's smartLabel shares one label across {len(gtins)} pack sizes (GTINs).")

    updated = strip_html(doc.get("c_lastUpdatedDate"))
    if updated:
        notes.append(f"Label last updated {updated}.")

    has_nutrition = calories is not None or any(
        n.amount is not None or n.percent_dv is not None for n in nutrients
    )
    if not has_nutrition:
        notes.append("Kellogg's gives no Nutrition Facts for this item.")
    if not ingredients:
        notes.append("Kellogg's gives no ingredients for this item.")

    ids: dict[str, str] = {}
    if isinstance(doc.get("id"), str) and doc["id"].strip():
        ids["smartlabel_id"] = doc["id"].strip()
    if isinstance(doc.get("c_nL_Nutrition_Label_Control_NBR"), str) and doc["c_nL_Nutrition_Label_Control_NBR"].strip():
        ids["nli"] = doc["c_nL_Nutrition_Label_Control_NBR"].strip()
    key = doc.get("$key")
    if isinstance(key, dict) and isinstance(key.get("primary_key"), str) and key["primary_key"].strip():
        ids["primary_key"] = key["primary_key"].strip()

    complete = label_is_complete(serving, calories, nutrients)

    return FoodRecord(
        upc=barcode.code,
        gtin14=barcode.gtin14,
        name=name,
        brand=brand,
        size=None,
        serving_size=serving,
        serving_grams=grams,
        calories=calories,
        nutrients=nutrients,
        ingredients=ingredients,
        allergens_text=allergens,
        source="kellogg",
        source_ids=ids,
        fetched_via="Kellogg's Canada smartLabel (cdn.yextapis.com)",
        label_complete=complete,
        notes=notes,
    )


async def find_record(
    barcode: Barcode, *, deadline: float | None = None, locale: str = "en-CA", brand: str | None = "Kellogg's"
) -> FoodRecord | None:
    """Return Kellogg's Canada label for ``barcode``, or None on a clean miss. ``brand`` as in ``record_from_doc``."""
    docs = await _fetch_docs(barcode, deadline=deadline)
    if not docs:
        return None
    doc, chosen = select_doc(docs, locale)
    return record_from_doc(doc, barcode, locale=chosen, wanted=locale, brand=brand)
