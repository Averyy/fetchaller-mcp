"""Costco.ca product pages (``/p/-/<slug>/<id>`` and ``/<slug>.product.<id>.html``), read for the label.

Measured 2026-12-07 with plain wafer, no challenge. The page is a Next.js app whose server-rendered
flight data (``self.__next_f.push``) carries ``productDetailsData``: the product, its child items
(the child holds the UPC and the label), and ``priceInfo``. Nothing else is needed, so one GET is the
whole read. Costco.ca search and category pages are not here: ``costco/search.py`` serves them.

Traps, each of which fails by rendering something plausible:

- The label is ``childCatalogData[].nutritionInfo[<lang>]`` and is ``{}`` for many food items (the
  site then shows no label text, only a picture or nothing). Said so, never guessed.
- A long string in the flight data is sent as a separate text row and the tree holds ``"$44"``: the
  ingredients of a variety pack are one. Resolved from the rows (``sites/_rsc.py``); a ``$ref`` left
  unresolved, and ``$undefined``, are dropped, never printed.
- With no language given the site serves some items in French (``<html lang="fr-ca">``, name, label and
  promotion included) although it holds English for them. ``?langId=-24`` (the page's own language switch;
  -25 is French) is sent on every read. Only a page that still comes back French after that is said to be
  French only.
- ``upc`` on the product (parent) is ``0`` or ``400000`` + the item number, a placeholder; the child's
  can be one too. A placeholder is not a barcode and is never shown as one.
- A multipack's UPC may be the case or pack code, not the unit's: noted, never asserted either way.
- ``priceInfo.displayPrice``: ``onlinePrice`` is the price before instant savings and
  ``deliveredPrice`` after (``aggregatedDiscountAmt`` is the difference); the price is the latter.
  Prices here are the online (delivery) price of the page's pricing warehouse, not a warehouse's.
- The ``ProductSchema`` JSON-LD says ``OutOfStock`` for every product: stock is read client-side, so
  availability is not reported from it.
- A missing product is HTTP 404. A 200 without product data is an error, never a blank product.
- The URL's id may be the product's or one of its item numbers: ``/p/-/<slug>/1212860`` (the granola bars' item)
  is served as product 100458150 with that item selected, and a jacket's second item as its product with that
  item selected (2026-12-10). A page whose product and items are all other ids is another product's: an error
  naming both, never a render. The item shown is always the page's selected one, because ``priceInfo`` prices
  that item (``priceInfo.id`` equals ``selectedChildItemNumber`` in every capture): a URL naming another of the
  page's items is an error, and a price is quoted only beside the item ``priceInfo.id`` names. Neither has been
  seen, nor a redirect to another id (an error too).
- A product outside the grocery categories with no label (a TV, a supplement) is still rendered from the same
  data and said to be no food item: handing it to the ordinary HTML path would fetch the page twice.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin, urlsplit

from ... import ratelimit
from .._base import SourceError, log, store_date
from ..label import serving_grams
from ..models import FoodRecord, Nutrient, label_is_complete, macro_of, missing_macros
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import site_code
from ._http import Transport
from ._rsc import resolve, rsc_rows, rsc_text

HOSTS = ("www.costco.ca", "costco.ca")
# Promotion instants fall on midnight UTC-8 (08:00Z start, 07:59Z end, Nov-Dec 2026): Costco's US Pacific day.
# British Columbia keeps UTC-7 all year from November 2026, so America/Vancouver would end a sale a day late.
PROMO_TZ = "America/Los_Angeles"
ORIGIN = "https://www.costco.ca"
ENGLISH = "?langId=-24"  # the site's own language switch; without it some items are served in French
PAGE_TIMEOUT = 30
MAX_PAGE_SIZE = 10 * 1024 * 1024  # a product page runs to ~1.9 MB

_PRODUCT_PATH = re.compile(r"^/p/(?:[^/]+/)+(?P<id>\d{4,})/?$")
_LEGACY_PATH = re.compile(r"^/[^/]+\.product\.(?P<id>\d{4,})\.html$", re.IGNORECASE)

limiter = ratelimit.costco_limiter  # shared with every other Costco read (2 s + jitter)
# A page session with no ``cache_dir`` (a Costco page's cookies must not reach the shared cache), separate from
# costco/'s catalogue and ecom-api sessions; a bare 403 is Akamai's refusal, retried once through the solver.
transport = Transport("Costco.ca", limiter, timeout=PAGE_TIMEOUT, max_size=MAX_PAGE_SIZE, challenge_statuses=(403,))
_QUANTITY = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*(.*?)\s*$")
_MULTIPACK = re.compile(r"\b\d+\s*[x×]\s*\d|\b\d+[\s-]*(?:count|pack|ct)\b|\bvariety\b|\bpack\b", re.IGNORECASE)

_SIZE_KEYS = ("container size", "package net weight", "net weight", "net volume", "poids net",
              "taille du contenant", "volume net", "poids net du paquet")
_BRAND_KEYS = ("brand", "marque")
_UNIT_WORDS = {"gram": "g", "grams": "g", "gramme": "g", "grammes": "g", "milliliter": "mL", "millilitre": "mL",
               "milliliters": "mL", "millilitres": "mL", "ml": "mL", "g": "g"}
_ENGLISH_NAMES = {"Total Fat": "Fat", "Total Carbohydrate": "Carbohydrate", "Dietary Fibre": "Fibre",
                  "Total Sugars": "Sugars"}
_FRENCH_NAMES = {"Total des lipides": "Fat", "Protéines": "Protein", "Fibres alimentaires": "Fibre"}


def parse_url(url: str) -> str | None:
    """The Costco.ca product id a URL names, or None for anything else (search, category, costco.com)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    found = _PRODUCT_PATH.match(parts.path) or _LEGACY_PATH.match(parts.path)
    return found["id"] if found else None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- transport



async def _get(url: str, *, deadline: float, browser_solver) -> tuple[int, str, str | None]:
    """(status, body, Location) of one paced GET, redirects not followed. SourceError for a hold, timeout,
    refusal or wafer error."""
    resp = await transport.request("GET", url, deadline=deadline, browser_solver=browser_solver, where="Costco.ca")
    headers = getattr(resp, "headers", None) or {}
    location = next((v for k, v in headers.items() if k.lower() == "location"), None) if hasattr(headers, "items") else None
    return resp.status_code, resp.text or "", location


# ---------------------------------------------------------------- flight data


def read_product_data(html: str) -> dict | None:
    """``productDetailsData`` of a Costco.ca product page with its ``$<id>`` references resolved (an
    unresolvable one, or ``$undefined``, is dropped), or None."""
    text = rsc_text(html)
    at = text.find('"productDetailsData":')
    if at < 0:
        return None
    try:
        details, _ = json.JSONDecoder().raw_decode(text[at + len('"productDetailsData":'):])
    except ValueError:
        return None
    if not isinstance(details, dict) or not isinstance(details.get("productData"), dict):
        return None
    return resolve(rsc_rows(text), details)


# ---------------------------------------------------------------- the record


def _lang_pick(rows, *, prefer: str = "en"):
    """The ``object`` of the row in the preferred language, else the first. ``rows`` is a list of
    ``{"languageKey": ..., "object": ...}``; returns (object, languageKey)."""
    rows = [r for r in (rows or []) if isinstance(r, dict) and "object" in r]
    for r in rows:
        if str(r.get("languageKey", "")).lower().startswith(prefer):
            return r["object"], r.get("languageKey")
    return (rows[0]["object"], rows[0].get("languageKey")) if rows else (None, None)


def _clean_html(fragment: str | None) -> str | None:
    if not fragment:
        return None
    text = re.sub(r"(?i)<br\s*/?>|</p>|</ul>|</div>", "\n", fragment)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    out = "\n".join(line for line in lines if line)
    return out or None


def _attrs(product: dict) -> list[tuple[str, str]]:
    rows, _lang = _lang_pick(product.get("productAttributes"))
    out = []
    for a in rows or []:
        if isinstance(a, dict) and a.get("isDisplayable") and a.get("key") and a.get("value") not in (None, ""):
            if a["key"] == "right_to_repair":
                continue
            out.append((str(a["key"]), str(a["value"])))
    return out


def _quantity(value) -> tuple[float | None, str, str | None]:
    """(amount, unit, raw): ``raw`` is the text when it is not a plain number with a unit."""
    if value in (None, ""):
        return None, "", None
    found = _QUANTITY.match(str(value))
    if not found:
        return None, "", str(value).strip()
    return float(found.group(1)), found.group(2), None


def _percent(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).strip().rstrip("%"))
    except ValueError:
        return None


def _serving(panel: dict) -> str | None:
    visual = (panel.get("visualServingSize") or "").strip()
    metric = (panel.get("metricServingSize") or "").strip()
    size = (panel.get("servingSize") or "").strip()
    found = _QUANTITY.match(size)
    if found:
        unit = _UNIT_WORDS.get(found.group(2).lower(), found.group(2))
        number = float(found.group(1))
        size = f"{int(number) if number == int(number) else number} {unit}".strip()
    text = " ".join(x for x in (panel.get("servingSizeDescription") or "").split())
    base = visual or text
    if base and size:
        return f"{base} ({size})" if not metric else f"{base} ({metric})"
    return base or metric or size or None


def _panel_rows(panel: dict, french: bool) -> tuple[float | None, list[Nutrient], list[str]]:
    """(calories, nutrients, notes) of one Nutrition Facts panel. Rows with neither an amount nor a
    percentage are the site's blank template lines and are dropped; every row with one is kept."""
    calories = None
    nutrients: list[Nutrient] = []
    notes: list[str] = []
    seen: set[str] = set()
    names = _FRENCH_NAMES if french else _ENGLISH_NAMES
    for row in panel.get("nutrientDetails") or []:
        if not isinstance(row, dict):
            continue
        amount, unit, raw = _quantity(row.get("quantityContained"))
        dv = _percent(row.get("dailyValueIntakePercent"))
        if amount is None and raw is None and dv is None:
            continue
        name = (row.get("nutrient") or "").strip()
        if name.lower() in ("calories", "calorie", "énergie"):
            if amount is not None:
                calories = amount
            continue
        label = names.get(name, name) or "(no name given)"
        if french and name == "Total des glucides":
            label = "Carbohydrate" if "Total des glucides" not in seen else name
        if name in seen:
            notes.append(f"The label lists {name or '(no name given)'!r} more than once; every row is shown as given.")
        seen.add(name)
        if raw is not None:
            label, amount, unit = f"{label} ({raw})", None, ""
        nutrients.append(Nutrient(label, amount, unit, dv))
    return calories, nutrients, list(dict.fromkeys(notes))


def _allergens(info: dict) -> str | None:
    statement = [s for s in (_clean_html(x) for x in info.get("allergenStatement") or []) if s]
    if statement:
        return " ".join(statement)
    levels = info.get("allergenInfo") or {}
    parts = []
    for key, title in (("contains", "Contains"), ("mayContain", "May contain")):
        values = list(dict.fromkeys(v for v in levels.get(key) or [] if isinstance(v, str) and v.strip()))
        if values:
            parts.append(f"{title}: {', '.join(values)}")
    return "; ".join(parts) or None


def _barcode(child: dict, multipack: bool) -> tuple[str, str, list[str]]:
    """(upc, gtin14, notes) of the item; ``upc`` is empty when the site's code is not a barcode."""
    raw = str(child.get("upc") or "").strip()
    item = str(child.get("id") or "").strip()
    if not raw or set(raw) == {"0"}:
        return "", "", ["Costco gives no UPC for this item."]
    if raw.startswith("400000") and raw[6:].lstrip("0") == item.lstrip("0"):
        return "", "", [f"Costco's code for this item ({raw}) is its item number padded, not a barcode: no UPC is given."]
    code = site_code(raw)
    if code.upc is None:
        return "", "", [f"Costco's code for this item: {code.note or raw}"]
    notes = [code.note] if code.note else []
    if multipack:
        notes.append(
            "This is a multipack. Costco does not say whether its code is the single unit's barcode or the "
            "case or pack code, so it may not scan for one unit."
        )
    return code.upc, code.gtin14 or "", notes


def _unit_price(price: Decimal | None, child: dict) -> str | None:
    uom = str(child.get("uom") or "").strip()
    try:
        factor = Decimal(str(child.get("factor")))
    except (InvalidOperation, TypeError):
        return None
    if price is None or factor <= 0 or not uom:
        return None
    unit = re.sub(r"(?i)\bgrams?\b", "g", uom)
    unit = re.sub(r"(?i)\bmilli?litres?\b|\bmillilit[a-z]+\b|\bml\b", "mL", unit)
    return f"${price / factor:.2f} / {unit} (the price over the page's unit factor {factor.normalize():f})"


def _money(value) -> Decimal | None:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError):
        return None


def _offer(details: dict, child: dict) -> Offer:
    info = details.get("priceInfo")
    display = (info or {}).get("displayPrice") if isinstance(info, dict) else None
    warehouse = str((display or {}).get("warehouseNumber") or details.get("warehouseNumber") or "")
    store = (
        f"Costco.ca online price, pricing location {warehouse} (Costco.ca's online pricing location, not a "
        "warehouse to visit, assigned by the site with none selected); in-warehouse prices can differ and are not on this page"
        if warehouse else "Costco.ca online price (the pricing location is not named); in-warehouse prices can differ"
    )
    offer = Offer(store=store, availability=None, notes=[
        "Stock is not in the page data (the site reads it client-side), so none is reported.",
    ])
    if not isinstance(display, dict):
        return offer
    priced = str(info.get("id") or "").strip()
    item = str(child.get("id") or "").strip()
    if priced != item:
        # ``priceInfo`` names the item it prices (the page's selected item in every capture); never quote it beside
        # another item's UPC and label.
        offer.notes.append(f"The page's price is for item {priced or '(not named)'}, not item {item}, so no price "
                           "is shown.")
        return offer
    before = _money(display.get("onlinePrice"))
    after = _money(display.get("deliveredPrice"))
    price = after if after is not None else before
    if price is None:
        return offer
    offer.price = f"${price}"
    offer.currency = str(display.get("currency") or "CAD")
    saving = _money(display.get("aggregatedDiscountAmt"))
    if saving and before is not None and before > price:
        offer.was_price = f"${before}"
        offer.notes.append(f"Instant savings of ${saving} are applied in the price above.")
        for promo in ((info.get("discounts") or {}).get("promotions") or []):
            if not isinstance(promo, dict):
                continue
            text = promo.get("text") or {}
            lines = []
            for key in ("shortText", "longText"):
                lang, _ = _lang_pick([{"languageKey": k, "object": v} for k, v in (text.get(key) or {}).items()])
                if isinstance(lang, dict) and lang.get("text"):
                    lines.append(str(lang["text"]).replace("$$", "$"))  # the template's doubled sign
            start = store_date(promo.get("promotionStartDate"), PROMO_TZ)
            end = store_date(promo.get("promotionEndDate"), PROMO_TZ)
            if lines:
                offer.notes.append("Promotion: " + " ".join(lines))
            elif start or end:
                offer.notes.append(f"Promotion: {start or '?'} to {end or '?'} ({PROMO_TZ}, where the site's "
                                   "promotions start and end at midnight)")
    offer.unit_price = _unit_price(price, child)
    return offer


def _size(product: dict, child: dict, title: str | None) -> str | None:
    for source in (child, product):
        attrs = dict((k.lower(), v) for k, v in _attrs(source))
        for key in _SIZE_KEYS:
            if key in attrs:
                return attrs[key]
    if title and "," in title:
        tail = title.rsplit(",", 1)[1].strip()
        if re.search(r"\d", tail):
            return tail
    return None


def _is_food(product: dict) -> bool:
    for row in product.get("categories") or []:
        for cat in (row.get("object") or []) if isinstance(row, dict) else []:
            if isinstance(cat, dict) and str(cat.get("uri") or "").startswith("grocery-household"):
                return True
    return False


def _panels_table(rows: list[Nutrient], calories: float | None) -> str:
    from ..models import fmt_number

    lines = ["| Nutrient | Amount | % Daily Value |", "| --- | --- | --- |"]
    lines.append(f"| Calories | {fmt_number(calories) if calories is not None else '-'} | - |")
    for n in rows:
        amount = "-" if n.amount is None else f"{fmt_number(n.amount)} {n.unit}".strip()
        pct = "-" if n.percent_dv is None else f"{fmt_number(n.percent_dv)}%"
        lines.append(f"| {n.name} | {amount} | {pct} |")
    return "\n".join(lines)


def render_page(url: str, html: str, product_id: str) -> dict:
    """The markdown for a product page, or an error for one that carries no product or another product.

    ``product_id`` is the id the caller's URL names: the product's own id or one of its item numbers (the site
    serves ``/p/-/<slug>/1212860``, the granola bars' item, as product 100458150 with that item selected)."""
    details = read_product_data(html)
    if details is None:
        return {"error": f"Costco.ca returned a page for {product_id} with no product data, so nothing was read"}
    product = details["productData"]
    children = [c for c in product.get("childCatalogData") or [] if isinstance(c, dict)]
    page_id = str(product.get("id") or "").strip()
    items = [str(c.get("id") or "").strip() for c in children]
    # The page's selected item is the one its ``priceInfo`` prices (equal in every capture), so it is the item shown.
    selected = str(details.get("selectedChildItemNumber") or "").strip()
    if product_id != page_id and product_id not in items:
        listed = ", ".join(i for i in items if i) or "none"
        return {"error": f"Costco.ca answered {product_id} with the page of product {page_id or '(no id)'} (items "
                         f"{listed}), not product or item {product_id}; nothing was read"}
    if product_id != page_id and product_id != selected:
        return {"error": f"Costco.ca answered item {product_id} with the page of product {page_id} with item "
                         f"{selected or '(none)'} selected, whose price the page carries, not item {product_id}'s; "
                         f"nothing was read"}
    child = next((c for c in children if str(c.get("id")) == selected), children[0] if children else None)
    if child is None:
        return {"error": f"Costco.ca gives product {product_id} no item, so there is no UPC, label or price to read"}

    info_by_lang = child.get("nutritionInfo") if isinstance(child.get("nutritionInfo"), dict) else {}
    lang_key = next((k for k in info_by_lang if str(k).lower().startswith("en")), next(iter(info_by_lang), None))
    label = info_by_lang.get(lang_key) if lang_key else None
    label = label if isinstance(label, dict) else {}
    panels = [p for p in label.get("nutritionInformation") or [] if isinstance(p, dict)]
    ingredients_raw = [x for x in label.get("ingredients") or [] if isinstance(x, str)]
    ingredients = "\n\n".join(t for t in (_clean_html(x) for x in ingredients_raw) if t) or None
    not_food = not panels and not ingredients and not _is_food(product)

    description, desc_lang = _lang_pick(product.get("descriptions"))
    description = description if isinstance(description, dict) else {}
    child_desc, _ = _lang_pick(child.get("descriptions"))
    child_desc = child_desc if isinstance(child_desc, dict) else {}
    title = description.get("shortDescription") or child_desc.get("shortDescription")
    if not title:
        return {"error": f"Costco.ca gives product {product_id} no name, so the page was not read as a product"}
    french = str(desc_lang or "").lower().startswith("fr")
    attrs = _attrs(product) or _attrs(child)
    brand = next((v for k, v in attrs if k.lower() in _BRAND_KEYS), None)
    size = _size(product, child, title)
    multipack = bool(_MULTIPACK.search(title)) or any(
        k.lower() in ("quantity", "quantité") and re.match(r"^\s*(\d+)", v) and int(re.match(r"^\s*(\d+)", v).group(1)) > 1
        for k, v in attrs
    )
    upc, gtin14, barcode_notes = _barcode(child, multipack)
    item = str(child.get("id") or "")

    notes = list(barcode_notes)
    if french:
        notes.append("Costco.ca gives this item's name, label and description in French only (English was asked for with langId=-24 and not served); shown as given.")
    elif lang_key and not str(lang_key).lower().startswith("en"):
        notes.append(f"The label is in {lang_key}, not English; shown as given.")

    calories, nutrients, serving = None, [], None
    extra: dict[str, str] = {}
    if panels:
        calories, nutrients, row_notes = _panel_rows(panels[0], str(lang_key).lower().startswith("fr"))
        notes += row_notes
        serving = _serving(panels[0])
        if len(panels) > 1:
            first = (panels[0].get("title") or "").strip(" :") or "first"
            notes.append(f"{len(panels)} Nutrition Facts panels (one per product in the pack); the first ({first}) is above, the rest follow.")
            for number, panel in enumerate(panels[1:], 2):
                cal, rows, _n = _panel_rows(panel, str(lang_key).lower().startswith("fr"))
                heading = (panel.get("title") or "").strip(" :") or f"panel {number}"
                text = f"Per {_serving(panel) or 'serving size not given'}.\n\n" + _panels_table(rows, cal)
                extra[f"Nutrition Facts: {heading}"] = text
        if panels[0].get("title") and len(panels) == 1:
            notes.append(f"Panel 1 is titled {panels[0]['title'].strip(' :')!r}.")
        if panels[0].get("numberOfServings"):
            notes.append(f"Servings per container: {str(panels[0]['numberOfServings']).strip()}.")
        # A macro the panel leaves out is a "-" row, so the label says which one it lacks.
        given = {macro_of(n.name) for n in nutrients}
        nutrients += [Nutrient(m, None, "", None) for m in missing_macros(nutrients)
                      if m not in given]
    complete = label_is_complete(serving, calories, nutrients)
    others = [c for c in children if c is not child]
    if others:
        # each sibling's code passes the same check as this item's: a padded item number is no UPC
        listed = "; ".join(f"item {c.get('id')} UPC {_barcode(c, multipack)[0] or '- (no valid barcode given)'}"
                           for c in others)
        notes.append(f"The product has {len(children)} items (variants); this page's is item {item}. Others: {listed}.")

    record = None
    if panels:
        record = FoodRecord(
            upc=upc, gtin14=gtin14, name=title, brand=brand, size=size, serving_size=serving,
            serving_grams=serving_grams(serving),
            calories=calories, nutrients=nutrients, ingredients=ingredients, allergens_text=_allergens(label),
            source="costco", source_ids={"sku": item, "code": str(product.get("id") or product_id)},
            fetched_via="Costco.ca product page (productDetailsData)", label_complete=complete, notes=notes,
        )
    offer = _offer(details, child)
    offer.notes.extend(notes if record is None else [])
    desc_text = _clean_html(description.get("longDescription")) or _clean_html(
        "<ul>" + "".join(f"<li>{f}</li>" for f in (description.get("features") or "").split(";") if f.strip()) + "</ul>"
    )
    category = ""
    for row in product.get("categoryHierarchy") or []:
        for cat in (row.get("object") or []) if isinstance(row, dict) else []:
            if isinstance(cat, dict) and cat.get("isPrimary") and cat.get("path"):
                category = str(cat["path"]).replace("|", " > ")
    detail_rows = {"Item number": item, "Product id": str(product.get("id") or product_id)}
    if not_food:
        detail_rows["Kind"] = "not a food item (outside Costco's grocery categories, no label)"
    if category:
        detail_rows["Category"] = category
    if attrs:
        extra["Specifications"] = "\n".join(f"- **{k}:** {v}" for k, v in attrs)
    content = render_product(
        record, url=f"{ORIGIN}{urlsplit(url).path}", name=title, brand=brand, size=size, upc=upc or None,
        ingredients=ingredients, allergens=_allergens(label), offer=offer, description=desc_text,
        details=detail_rows, extra_sections=extra, source="Costco.ca",
    )
    return {"content": content}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    """Every Costco.ca product page is answered here, food or not, from its one GET."""
    product_id = parse_url(url)
    if product_id is None:
        return None
    deadline = time.monotonic() + timeout
    page_url = f"{ORIGIN}{urlsplit(url).path}"
    asked = page_url
    for _hop in range(3):
        try:
            status, body, location = await _get(page_url + ENGLISH, deadline=deadline, browser_solver=browser_solver)
        except SourceError as exc:
            log(f"costco_ca product: {exc}")
            return {"error": str(exc)}
        if not 300 <= status < 400:
            break
        # The old ``.product.<id>.html`` URL 301s onto ``/p/-/<slug>/<id>``, the same id. Only that is followed: a
        # hop to another id (none seen) is the site's choice of another page, and one off the product paths is no
        # product page.
        target = urljoin(page_url, location or "")
        moved_to = parse_url(target)
        if moved_to is None:
            return {"error": f"Costco.ca redirected product {product_id} to {location or 'another page'} (HTTP {status}): not a product page, nothing was read"}
        if moved_to != product_id:
            return {"error": f"Costco.ca redirected product or item {product_id} to the page of {moved_to} ({location}, HTTP {status}), not {product_id}'s; nothing was read"}
        page_url = f"{ORIGIN}{urlsplit(target).path}"
    else:
        return {"error": f"Costco.ca redirected product {product_id} more than twice; nothing was read"}
    if status == 404:
        return {"error": f"Costco.ca has no product {product_id} (HTTP 404)"}
    if status >= 400:
        return {"error": f"Costco.ca answered HTTP {status} for product {product_id}"}
    result = render_page(page_url, body, product_id)
    if "content" in result and page_url != asked:
        result = {"content": f"Costco.ca redirected {urlsplit(asked).path} to {urlsplit(page_url).path}; that page was read.\n\n{result['content']}"}
    return result


register(SiteHandler("costco_ca", frozenset(HOSTS), matches, handle, cold_solve=True))
