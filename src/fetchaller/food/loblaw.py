"""PC Express UPC search and product labels. All banners share api.pcexpress.ca."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import wafer

from ..ratelimit import BackoffActive, pcexpress_limiter
from ._base import SourceError, province_zone, request_timeout, timed_out, wait_for_slot
from .label import allergen_statement, number, serving_grams
from .models import MACROS, FoodRecord, Nutrient, label_is_complete
from .upc import Barcode

BFF_URL = "https://api.pcexpress.ca/pcx-bff/api"
PRODUCTS_URL = f"{BFF_URL}/v1/products"
REQUEST_TIMEOUT = 20
# Public client key shipped in every Loblaw banner's JavaScript. It may rotate.
PC_EXPRESS_PUBLIC_API_KEY = "C1xujSegT5j3ap3yexJjqhOfELwGKYvz"
# Site-Banner -> (site origin, storeId, the store's province). The tool's "loblaw" source uses No Frills.
# The API has no default store (a product read without one answers HTTP 400, 2026-12-06) and the site picks one
# from the visitor's IP, so each banner reads a fixed store chosen without a location: the site's own default
# (its page config's ``site-settings-<banner>`` ``defaultStoreId``) or the lowest-numbered shoppable store in
# the banner's head-office city (docs/food-sources.md says which, and why, for each).
BANNERS = {
    "nofrills": ("https://www.nofrills.ca", "3787", "ON"),
    "loblaw": ("https://www.loblaws.ca", "1050", "ON"),
    "superstore": ("https://www.realcanadiansuperstore.ca", "1033", "ON"),
    "rass": ("https://www.atlanticsuperstore.ca", "0379", "NS"),
    # Sister banners on the same platform (api.pcexpress.ca answers each Site-Banner).
    "zehrs": ("https://www.zehrs.ca", "0515", "ON"),
    "fortinos": ("https://www.fortinos.ca", "5548", "ON"),
    "valumart": ("https://www.valumart.ca", "7975", "ON"),
    "independent": ("https://www.yourindependentgrocer.ca", "2682", "ON"),
    "provigo": ("https://www.provigo.ca", "4772", "QC"),
    "maxi": ("https://www.maxi.ca", "3911", "QC"),
    "dominion": ("https://www.newfoundlandgrocerystores.ca", "0924", "NL"),
    "wholesaleclub": ("https://www.wholesaleclub.ca", "6952", "ON"),
    "independentcitymarket": ("https://www.independentcitymarket.ca", "7522", "ON"),
}


def _now() -> datetime:
    return datetime.now(UTC)


def store_day(banner: str) -> str:
    """PC Express's ``date`` (DDMMYYYY): the calendar day at the banner's store, in its province's zone
    (America/Toronto when unknown). The server's own date is UTC's in the image: an eastern evening's tomorrow."""
    zone = ZoneInfo(province_zone(BANNERS[banner][2] if banner in BANNERS else None))
    return _now().astimezone(zone).strftime("%d%m%Y")
_HEADERS = {
    "x-apikey": PC_EXPRESS_PUBLIC_API_KEY,
    "Business-User-Agent": "PCXWEB",
    "x-loblaw-tenant-id": "ONLINE_GROCERIES",
    "Origin-Session-Header": "B",
    "x-application-type": "Web",
    "x-channel": "web",
    "x-preview": "false",
    "Accept-Language": "en",
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
}


def _send(banner: str, method: str, path: str, kwargs: dict, timeout: float = REQUEST_TIMEOUT,
          base: str = PRODUCTS_URL):
    # A SyncSession belongs to one worker thread. Close it there on every exit.
    with wafer.SyncSession(
        embed="xhr", embed_origin=BANNERS[banner][0], max_retries=0, max_rotations=0,
        timeout=timeout, max_response_size=2 * 1024 * 1024, follow_redirects=False,
    ) as session:
        return session.request(method, f"{base}/{path}", headers={**_HEADERS, "Site-Banner": banner}, **kwargs)


def _rate_limited(where: str, retry_after: float | None) -> SourceError:
    wait = min(retry_after, 3600.0) if retry_after is not None and retry_after > 0 else 60.0
    pcexpress_limiter.defer(wait)
    return SourceError(f"{where} is rate limited (HTTP 429). Retry in {pcexpress_limiter.remaining_backoff:.0f}s")


def _error_detail(data) -> str:
    errors = data.get("errors") if isinstance(data, dict) else None
    if not isinstance(errors, list) or not errors or not isinstance(errors[0], dict):
        return ""
    message = errors[0].get("message")
    if not isinstance(message, str):
        return ""
    try:
        nested = json.loads(message)
    except ValueError:
        nested = None
    if isinstance(nested, dict):
        message = nested.get("reason") or nested.get("message")
    return f" ({' '.join(message.split())[:200]})" if isinstance(message, str) and message.strip() else ""


async def _request(banner: str, method: str, path: str, *, deadline: float | None = None,
                   where: str | None = None, base: str = PRODUCTS_URL, **kwargs) -> dict:
    where = where or f"Loblaw {'search' if method == 'POST' else 'product ' + path}"
    request_timeout(REQUEST_TIMEOUT, deadline, where)
    try:
        await wait_for_slot(pcexpress_limiter, deadline, where)
    except BackoffActive as exc:
        raise SourceError(f"{where} is on hold after HTTP 429. Retry in {exc.remaining:.0f}s") from None
    timeout = request_timeout(REQUEST_TIMEOUT, deadline, where)
    try:
        resp = await asyncio.to_thread(_send, banner, method, path, kwargs, timeout, base)
    except wafer.WaferTimeout as exc:
        raise timed_out(where, exc, timeout, REQUEST_TIMEOUT) from None
    except wafer.RateLimited as exc:
        raise _rate_limited(where, exc.retry_after) from None
    except wafer.ChallengeDetected as exc:
        raise SourceError(f"{where} received a {exc.challenge_type} challenge (HTTP {exc.status_code})") from None
    except wafer.WaferError as exc:
        raise SourceError(f"{where} failed: {exc}") from None

    status = resp.status_code
    if resp.challenge_type or status == 206:
        raise SourceError(f"{where} received a {resp.challenge_type or 'partial content'} challenge (HTTP {status})")
    if status == 429:
        raise _rate_limited(where, resp.retry_after)
    try:
        data = json.loads(resp.text or "")
    except ValueError:
        data = None
        if status == 200:
            raise SourceError(f"{where} answered HTTP 200 with a body that is not JSON") from None
    if status == 404 and method == "GET":
        raise SourceError(f"{where} is not carried at this store ({BANNERS[banner][1]}, HTTP 404){_error_detail(data)}")
    if status != 200:
        raise SourceError(f"{where} answered HTTP {status}{_error_detail(data)}")
    if not isinstance(data, dict) or data.get("errors"):
        raise SourceError(f"{where} returned a malformed product or search response{_error_detail(data)}")
    return data


async def find_record(
    barcode: Barcode,
    banner: str = "nofrills",
    *,
    deadline: float | None = None,
) -> FoodRecord | None:
    """A verified product record, or None when search has no exact, unsponsored match."""
    query = {"lang": "en", "date": store_day(banner), "pickupType": "STORE",
             "storeId": BANNERS[banner][1], "banner": banner}
    term = barcode.code[:-1]
    body = {**query, "pagination": {"from": 0, "size": 48}, "cartId": str(uuid4()),
            "pcId": False, "offerType": "ALL", "term": term}
    search = await _request(banner, "POST", "search", deadline=deadline, json=body)
    rows = search.get("results")
    if not isinstance(rows, list):
        raise SourceError("Loblaw search answered without a list of results")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("sponsored"), bool):
            raise SourceError("Loblaw search returned a malformed result")
        if row["sponsored"]:
            continue
        upcs = row.get("upcs")
        if not isinstance(upcs, list) or not all(isinstance(upc, str) for upc in upcs):
            raise SourceError("Loblaw search returned a result without a list of UPCs")
        if term in upcs:
            code = row.get("code")
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", code):
                raise SourceError("Loblaw search returned a matching result without a valid product code")
            product = await _request(banner, "GET", code, deadline=deadline, params=query)
            return record_from_product(product, barcode, banner)
    return None


def _opt_str(value, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SourceError(f"Loblaw product has malformed {field}")
    return " ".join(value.split()) or None


_QUANTITY_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([A-Za-zµ\u03bc%]+)\s*$")


def _rows_by_code(rows, field: str) -> dict[str, dict]:
    if rows is None:
        return {}
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("code"), str) for r in rows):
        raise SourceError(f"Loblaw product has malformed {field}")
    return {r["code"]: r for r in rows}


def _quantity(value) -> tuple[float | None, str]:
    if value is None:
        return None, ""
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None, ""
        if (match := _QUANTITY_RE.fullmatch(cleaned)) and (amount := number(match.group(1))) is not None:
            return amount, match.group(2)
    raise SourceError(f"Loblaw product has a malformed nutrition value: {value!r}")


_NUTRIENTS = {
    "totalFat": "Fat", "saturatedFat": "Saturated fat", "transFat": "Trans fat",
    "saturatedTransFat": "Saturated + trans fat", "cholesterol": "Cholesterol",
    "sodium": "Sodium", "totalCarbohydrate": "Carbohydrate", "dietaryFiber": "Fibre",
    "sugar": "Sugars", "protein": "Protein", "potassium": "Potassium",
    "calcium": "Calcium", "iron": "Iron", "vitaminD": "Vitamin D", "vitaminA": "Vitamin A", "vitaminC": "Vitamin C",
}


# Panel keys that are not nutrients, and codes that live elsewhere on the record.
_NOT_NUTRIENTS = {"topNutrition", "calories", "disclaimer", "ingredients", "microNutrition", "subNutrients",
                  "servingSizeEN", "houseHoldServingSize"}
_EXTRA_NAMES = {"phosphorous": "Phosphorus", "pantothenate": "Pantothenic acid"}


def _humanise(code: str) -> str:
    """"monounsaturatedFat" -> "Monounsaturated fat"; "vitaminB6" -> "Vitamin B6"."""
    if code.lower() in _EXTRA_NAMES:
        return _EXTRA_NAMES[code.lower()]
    # camelCase and digits apart ("omega3FattyAcids" -> omega 3 Fatty Acids); a letter code keeps its case ("K", "B12").
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", " ", code).split()
    if not words:
        return code
    text = " ".join([words[0].capitalize()] + [w if re.fullmatch(r"[A-Z]\d*", w) else w.lower() for w in words[1:]])
    return re.sub(r"^Omega (\d)", r"Omega-\1", text)


def _nutrients(panel: dict) -> list[Nutrient]:
    rows = dict(panel)
    # Every nested list of nutrients: a parent's subNutrients (fat, carbohydrate, ...) and microNutrition.
    for parent, row in list(panel.items()):
        if parent in _NOT_NUTRIENTS - {"microNutrition"} or not isinstance(row, dict):
            continue
        sub = row.get("subNutrients")
        if sub is not None:
            rows.update(_rows_by_code(sub, f"{parent}.subNutrients"))
    if "totalFat" in panel and not isinstance(panel["totalFat"], dict):
        raise SourceError("Loblaw product has malformed totalFat")
    if "totalCarbohydrate" in panel and not isinstance(panel["totalCarbohydrate"], dict):
        raise SourceError("Loblaw product has malformed totalCarbohydrate")
    rows.update(_rows_by_code(panel.get("microNutrition"), "microNutrition"))

    def build(code: str, name: str, row: dict, *, extra: bool) -> Nutrient | None:
        amount, unit = _quantity(row.get("valueInGram"))
        percent, dv_unit = _quantity(row.get("valuePercent"))
        if dv_unit and dv_unit != "%":
            raise SourceError(f"Loblaw product has malformed {code} percent daily value")
        # PC Express copies fat %DV onto trans fat and fills absent carbohydrate %DV with zero.
        if code == "transFat" or (code == "totalCarbohydrate" and percent == 0 and amount != 0):
            percent = None
        if code in ("vitaminA", "vitaminC") and amount is None and percent == 0:
            return None
        if extra and amount is None and percent is None:
            return None
        return Nutrient(name, amount, unit, percent)

    nutrients = []
    for code, name in _NUTRIENTS.items():
        row = rows.get(code)
        if row is None:
            if name in MACROS:
                nutrients.append(Nutrient(name, None, "", None))
            continue
        if not isinstance(row, dict):
            raise SourceError(f"Loblaw product has malformed {code}")
        if (n := build(code, name, row, extra=False)) is not None:
            nutrients.append(n)
    # Whatever else the panel gives (mono- and polyunsaturated fat, B vitamins, minerals).
    for code, row in rows.items():
        if code in _NUTRIENTS or code in _NOT_NUTRIENTS or not isinstance(row, dict) or "valueInGram" not in row:
            continue
        if (n := build(code, _humanise(code), row, extra=True)) is not None:
            nutrients.append(n)
    return nutrients


# Record notes that render_record's label body also says in these words (a page shows them once).
NO_INGREDIENTS = "Loblaw gives no ingredients for this item."
NO_NUTRITION = "Loblaw gives no Nutrition Facts for this item."


def record_from_product(product: dict, barcode: Barcode | None, banner: str, *, barcode_note: str | None = None
                        ) -> FoodRecord:
    """A product's label. ``barcode`` None is a product read by its code whose own GTIN is missing or
    invalid: the label is still read and the record carries no UPC (``barcode_note`` says why)."""
    if barcode is not None and product.get("gtin") != barcode.gtin14:
        raise SourceError(f"Loblaw product GTIN {product.get('gtin')!r} does not match requested GTIN {barcode.gtin14}")
    code = _opt_str(product.get("code"), "code")
    name = _opt_str(product.get("name"), "name")
    if not code or not name:
        raise SourceError("Loblaw product is missing its code or name")
    brand = _opt_str(product.get("brand"), "brand")
    size = _opt_str(product.get("packageSize"), "packageSize")
    if "ingredients" not in product or "nutritionFacts" not in product:
        raise SourceError("Loblaw product is missing its label fields")
    panels = product["nutritionFacts"]
    if panels is not None and (not isinstance(panels, list) or (panels and not isinstance(panels[0], dict))):
        raise SourceError("Loblaw product has malformed nutritionFacts")
    panel = panels[0] if panels else {}
    top = _rows_by_code(panel.get("topNutrition"), "topNutrition")
    metric = _opt_str(top.get("servingSizeEN", {}).get("valueInGram"), "serving size")
    household = _opt_str(top.get("houseHoldServingSize", {}).get("valueInGram"), "serving size")
    serving = f"{household} ({metric})" if household and metric else household or metric or None
    grams = serving_grams(metric)
    if grams is None:
        grams = serving_grams(serving)
    energy = panel.get("calories")
    if energy is not None and not isinstance(energy, dict):
        raise SourceError("Loblaw product has malformed calories")
    calories, unit = _quantity(energy.get("valueInGram") if energy else None)
    if unit and unit.lower() not in ("cal", "kcal"):
        raise SourceError(f"Loblaw product has an unexpected calorie unit {unit!r}")
    nutrients = _nutrients(panel)
    ingredients = product["ingredients"]
    if ingredients is not None and not isinstance(ingredients, str):
        raise SourceError("Loblaw product has malformed ingredients")
    ingredients = ingredients.strip() or None if ingredients else None
    notes = list(barcode.notes) if barcode is not None else [barcode_note or "The product has no usable GTIN."]
    if not ingredients:
        notes.append(NO_INGREDIENTS)
    elif re.search(r"\b(ingrédients|lait|écrémé|farine|contient)\b", ingredients, re.I):
        notes.append("The ingredients appear to be in French on the English product page.")
    if not panels:
        notes.append(NO_NUTRITION)
    ids: dict[str, str] = {}
    for k in ("code", "articleNumber", "uom"):
        val = product.get(k)
        if val is not None and not isinstance(val, bool):
            text = str(val).strip()
            if text:
                ids[k] = text
    ids.update(storeId=BANNERS[banner][1], banner=banner)
    complete = label_is_complete(serving, calories, nutrients)
    return FoodRecord(
        upc=barcode.code if barcode is not None else "", gtin14=product["gtin"] if barcode is not None else "",
        name=name, brand=brand,
        size=size, serving_size=serving, serving_grams=grams,
        calories=calories, nutrients=nutrients, ingredients=ingredients,
        allergens_text=allergen_statement(ingredients, None), source="loblaw", source_ids=ids,
        fetched_via="Loblaw PC Express product search and product details", label_complete=complete, notes=notes,
    )


def gtin_without_upc(product: dict) -> str | None:
    """Why a product's own GTIN gives no UPC (it is missing, fails its check, or is a store code), or None
    when it is a UPC. A page shows it on its UPC line, after the "-"; the record's notes carry the same text."""
    from .upc import check_digit, short_code, short_code_kind, site_code

    gtin = product.get("gtin")
    if not isinstance(gtin, str):
        return "The site gives no GTIN."
    # The GTIN always ends in its check digit, a PLU's too: bananas are 00000000040112, PLU 4011 (2026-12-10).
    body = gtin[:-1]
    if gtin.isdecimal() and len(gtin) == 14 and check_digit(body) == int(gtin[-1]) and (short := short_code(body)):
        return f"The site's GTIN {gtin} is {short_code_kind(short)} ({short}) with its check digit, not a UPC."
    code = site_code(gtin)
    if code.upc is None:
        return code.note or f"The site's GTIN {gtin!r} is not a barcode."
    return None


def record_from_page_product(product: dict, banner: str) -> FoodRecord:
    """The label of a product read by its own code, with the barcode taken from the
    product's own GTIN (a lookup by barcode already knows it). A missing or invalid GTIN
    leaves the record without a UPC and says so; SourceError only for a malformed label."""
    from .upc import parse_barcode

    if (why := gtin_without_upc(product)) is not None:
        return record_from_product(product, None, banner, barcode_note=why)
    return record_from_product(product, parse_barcode(product["gtin"]), banner)
