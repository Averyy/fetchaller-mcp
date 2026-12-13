"""Voilà (voila.ca), Sobeys' grocery delivery service on the Ocado platform.

Every page type is read from the site's own JSON service, ``/api/webproductpagews``,
which the pages' scripts call and which answers plain wafer. The pages load AWS WAF's
script but answered plain wafer too (a product page 2026-12-09, the home page
2026-12-10); only the home page is read, for the session's region (below):

- **Product** ``/products/<id>/details`` or ``/products/<slug>/<id>`` (id like
  ``192395EA``): ``GET /v5/products/bop?retailerProductId=<id>``. A 404 is either "no such
  product" or "known, but not listed in this region now" (told apart by the API's message). Voila's own label is an HTML table in ``nutritionalData`` (partial: no %DV
  on some rows, blank rows) and carries no barcode, so the UPC (and, when Voila's
  label is empty, the ingredients and Nutrition Facts) come from the Sobeys record for
  the same article: the id minus its two-letter unit suffix is Sobeys' ``articleNumber``.
  The join is verified (name, or brand and size) and said on the page; a failed join
  gives no UPC.
- **Category** ``/categories/<slugs>/<WEB id>``: ``GET /v6/product-pages?retailerCategoryId=``.
- **Search** ``/search?q=``: ``GET /v6/product-pages/search?q=``.

Listings page by an opaque ``nextPageToken`` that is bound to the wafer session that
received it (another session's cursor is answered HTTP 400; on a session with no visitor cookie yet, HTTP 401,
2026-12-10), so one module-level session is kept and the cursors seen are remembered; a cursor refused either way
restarts the walk once. A page the cache cannot reach is walked to from
page 1, in order, within the caller's timeout. ``maxProductsToDecorate`` is raised to
the page size: at the site's default of 50 the other rows come back as bare ids.

Prices are per delivery region, and the region is the session's: the server gives one to a visitor with no
address, and the API answers name no region. The page's own script reads it from the server's session data
in the page (``window.__INITIAL_STATE__``'s ``session.metadata``: ``regionName``, ``retailerRegionId``), so once a
session, after its first API call, the home page is read on the session that answered and every price is labelled
with the region it names (VoilaGTA on 2026-12-10). A page that cannot be read, or names none, leaves the region
unknown, said; never assumed. A page the site would not serve is asked for again after REGION_RETRY.
"""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import re
import time
from dataclasses import dataclass, field, replace
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlsplit, urlunsplit

from ... import ratelimit
from .._base import MIN_REQUEST_BUDGET, SourceError, log
from ..algolia import INDEX, SOBEYS, record_from_hit, search_page
from ..label import allergen_statement, clean_ingredients, number, serving_grams
from ..listing import Listing, ListingRow, render_listing
from ..models import FoodRecord, Nutrient, label_is_complete
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import Barcode
from ._http import Transport
from .sobeys import hit_codes, with_page

ORIGIN = "https://voila.ca"
API = f"{ORIGIN}/api/webproductpagews"
HOSTS = {"voila.ca", "www.voila.ca"}
PAGE_SIZE = 300  # the site's own page size (its Ic constant)
SEARCH_TERM_LIMIT = 50  # the site cuts a search term to 50 characters
REQUEST_TIMEOUT = 40  # a 300-row page is ~3 MB
MAX_RESPONSE = 16 * 1024 * 1024
CHAIN_TTL = 15 * 60  # how long a session's cursors are trusted
REGION_PAGE = f"{ORIGIN}/"  # any page carries the session's region; the home page is a visit's first
REGION_RETRY = 5 * 60  # a region page the site would not serve is asked for again after this long
SORTS = ("favorite", "pricePerAscending", "pricePerDescending", "priceAscending", "priceDescending")
# The filter keys the site's own query string carries (index bundle).
FILTER_KEYS = ("boolean", "brands", "customerRating", "dietary-lifestyle", "dietaryAndLifestyle", "fastDelivery")
_IGNORED_PARAMS = {"source", "sublocationId", "category", "sort"}

_ID = r"\d+[A-Za-z]{2,3}"
_PRODUCT_DETAILS = re.compile(rf"^/products/({_ID})/details/?$")
_PRODUCT_SLUG = re.compile(rf"^/products/[^/]+/({_ID})/?$")
_PRODUCT_BARE = re.compile(rf"^/products/({_ID})/?$")
_FILTER_GROUP = re.compile(r"^filterGroup\d+$")  # the answer's own filter ids (organic, vegan, glutenFree, ...)
_CATEGORY = re.compile(r"^/categories/(?:[^/]+/)*?(WEB\d+)/?$")
_UNSERVED = (
    (re.compile(r"^/(?:offers|promotions|campaign|content|shop-in-shop|product-range)(?:/|$)"),
     "promotion, campaign and content pages"),
    (re.compile(r"^/categories/?$"), "the all-categories index"),
    (re.compile(r"^/products/?$"), "the all-products page"),
    (re.compile(r"^/recipes(?:/|$)"), "recipe pages"),
    (re.compile(r"^/products/[^/]+(?:/[^/]+)?/?$"),
     "product URLs whose id is not a Voilà retailer product id (digits and a unit suffix, like 192395EA)"),
    (re.compile(r"^/categories/[^/]+(?:/[^/]+)*/?$"),
     "category URLs that do not end in a category id (like WEB1100606)"),
)


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "search" | "unserved"
    id: str | None = None  # retailerProductId or retailerCategoryId
    query: str | None = None
    sort: str | None = None
    filters: tuple[tuple[str, tuple[str, ...]], ...] = ()
    page: str | None = None
    extra: tuple[str, ...] = field(default=())  # query parameters read but not applied
    reason: str | None = None


def parse_url(url: str) -> Target | None:
    """The page type of a voila.ca URL, or None for anything this module does not serve."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    qs = parse_qs(parts.query, keep_blank_values=True)
    if m := _PRODUCT_DETAILS.match(path) or _PRODUCT_SLUG.match(path) or _PRODUCT_BARE.match(path):
        return Target("product", id=m.group(1).upper())
    sort = (qs.get("sortBy") or [None])[0] or None
    page = (qs.get("page") or [None])[0]
    filter_keys = [k for k in qs if k in FILTER_KEYS or _FILTER_GROUP.match(k)]
    filter_keys.sort(key=lambda k: (k not in FILTER_KEYS, FILTER_KEYS.index(k) if k in FILTER_KEYS else 0, k))
    filters = tuple((key, tuple(v for raw in qs[key] for v in raw.split(",") if v)) for key in filter_keys)
    known = {"q", "sortBy", "page", *filter_keys, *_IGNORED_PARAMS}
    extra = tuple(sorted(k for k in qs if k not in known))
    if m := _CATEGORY.match(path):
        return Target("category", id=m.group(1), sort=sort, filters=filters, page=page, extra=extra)
    if path in ("/search", "/search/", "/products/search"):
        query = " ".join((qs.get("q") or [""])[0].split())
        if query:
            return Target("search", query=query, sort=sort, filters=filters, page=page, extra=extra)
        return Target("unserved", reason="a search page with no q= term")
    for pattern, what in _UNSERVED:
        if pattern.match(path):
            return Target("unserved", reason=what)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- price


_UNIT = re.compile(r"^fop\.price\.per\.(\d*)([a-z]+)$")
_UNIT_NAMES = {"gram": "g", "kg": "kg", "ml": "mL", "litre": "L", "each": "item", "m": "m"}


def _money(value) -> str | None:
    amount = number(value.get("amount")) if isinstance(value, dict) else None
    return f"${amount:,.2f}" if amount is not None and amount > 0 else None


def _unit_price(block) -> str | None:
    """"$1.76 per 100g" from a unitPrice block; None when the unit is not one the site names."""
    if not isinstance(block, dict):
        return None
    money = _money(block.get("price"))
    match = _UNIT.match(str(block.get("unit") or ""))
    if not money or not match or match.group(2) not in _UNIT_NAMES:
        return None
    count, unit = match.groups()
    return f"{money} per {count}{_UNIT_NAMES[unit]}" if count else f"{money} per {_UNIT_NAMES[unit]}"


def _clean(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def pricing(product: dict) -> tuple[str | None, str | None, str | None, list[str]]:
    """(price, was, unit price, notes). A ``promoPrice`` backed by an OFFER promotion for one
    unit is the price and the regular price is ``was``; a multi-buy offer ("Buy 1 Get 1 Free")
    and SCENE+ points are notes, never a price."""
    regular = _money(product.get("price"))
    promos = [p for p in product.get("promotions") or [] if isinstance(p, dict)]
    offers = [p for p in promos if str(p.get("type")).upper() == "OFFER"]
    multibuy = [p for p in offers if (number(p.get("requiredProductQuantity")) or 1) > 1]
    notes = [f"Promotion: {_clean(p.get('description')) or p.get('type')}" for p in multibuy]
    notes += [
        f"Loyalty: {_clean(p.get('description'))}" for p in promos
        if str(p.get("type")).upper() == "LOYALTY" and _clean(p.get("description"))
    ]
    promo = _money(product.get("promoPrice"))
    single = [p for p in offers if p not in multibuy]
    unit = _unit_price(product.get("unitPrice"))
    if promo and single and regular and promo != regular:
        return promo, regular, _unit_price(product.get("promoUnitPrice")) or unit, notes
    if promo and not single:
        notes.append(f"The site lists a promo price of {promo} without naming an offer for it; it is not used as the price.")
    elif single and not promo:
        notes.append(
            f"Promotion: {_clean(single[0].get('description')) or 'offer'} (the site gives no sale price for it)"
        )
    return regular, None, unit, notes


# ---------------------------------------------------------------- label


_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"[\s\xa0  ﻿]+")
_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_AMOUNT = re.compile(r"^(.*?)\s+(\d[\d.,]*)\s*([A-Za-zµ%]+)?$")
_DV = re.compile(r"(\d[\d.,]*)\s*%")
_ROW_NAMES = {
    "saturated": "Saturated fat",
    "+ trans": "Trans fat",
    "trans": "Trans fat",
    "polyunsaturated": "Polyunsaturated fat",
    "monounsaturated": "Monounsaturated fat",
    "omega6": "Omega-6",
    "omega3": "Omega-3",
    "sugaralcohols": "Sugar alcohols",
}


def _plain(value: str) -> str:
    return _SPACES.sub(" ", html_lib.unescape(_TAG.sub(" ", value))).strip()


def _text_block(value) -> str | None:
    """A field's HTML as plain text, keeping its line breaks."""
    if not isinstance(value, str):
        return None
    text = re.sub(r"<\s*br\s*/?>", "\n", value, flags=re.I)
    text = html_lib.unescape(_TAG.sub("", text)).replace("﻿", "")
    lines = [_SPACES.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line) or None


def _num(text: str) -> float | None:
    return number(text.replace(",", ""))


def parse_nutrition(content) -> tuple[str | None, float | None, list[Nutrient]] | None:
    """(serving size, calories, nutrients) from Voila's ``nutritionalData`` HTML, or None when
    the table is the site's empty template (no serving and no value in any row). A row the
    site left blank is kept with no amount: "the site gives no value" is not zero."""
    if not isinstance(content, str) or "<table" not in content.lower():
        return None
    head = _plain(content.split("<table", 1)[0])
    serving = re.sub(r"^per\s+", "", head, flags=re.I).strip() or None
    calories: float | None = None
    nutrients: list[Nutrient] = []
    any_value = False
    for row in _ROW.findall(content):
        cells = [_plain(cell) for cell in _CELL.findall(row)]
        if not cells or not cells[0]:
            continue
        first = cells[0]
        dv_cell = cells[1] if len(cells) > 1 else ""
        percent = _num(m.group(1)) if (m := _DV.search(dv_cell)) and "daily value" not in dv_cell.lower() else None
        match = _AMOUNT.match(first)
        name, amount, unit = (match.group(1), _num(match.group(2)), match.group(3) or "") if match else (first, None, "")
        if name.lower() == "calories":
            calories = amount if amount is not None else calories
            any_value = any_value or amount is not None
            continue
        label = _ROW_NAMES.get(name.lower(), name)
        if label == "Sugar alcohols" and not amount and not percent:
            continue  # Sobeys' catalogue defaults this row to 0; the labels never print it
        any_value = any_value or amount is not None or percent is not None
        nutrients.append(Nutrient(label, amount, unit if amount is not None else "", percent))
        if label == "Trans fat" and percent is None and len(nutrients) > 1:
            before = nutrients[-2]
            if before.name == "Saturated fat" and before.percent_dv is not None:
                # A Canadian label's one %DV covers saturated plus trans fat together.
                nutrients[-2] = Nutrient(before.name, before.amount, before.unit, None)
                nutrients.append(Nutrient("Saturated + trans fat", None, "", before.percent_dv))
    if serving is None and not any_value:
        return None
    return serving, calories, nutrients


def label_record(product: dict, nutrition, ingredients: str | None, allergens: str | None, via: str) -> FoodRecord:
    serving, calories, nutrients = nutrition
    complete = label_is_complete(serving, calories, nutrients)
    return FoodRecord(
        upc="",
        gtin14="",
        name=_clean(product.get("name")) or "-",
        brand=_clean(product.get("brand")),
        size=_clean(product.get("packSizeDescription")),
        serving_size=serving,
        serving_grams=serving_grams(serving),
        calories=calories,
        nutrients=nutrients,
        ingredients=ingredients,
        allergens_text=allergens,
        source="Voilà",
        source_ids={"code": str(product.get("retailerProductId") or "")},
        fetched_via=via,
        label_complete=complete,
    )


# ---------------------------------------------------------------- Sobeys join


_ARTICLE = re.compile(r"^(\d+)[A-Za-z]{2,3}$")
_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)\s*$")
_BASE = {"g": ("g", 1.0), "kg": ("g", 1000.0), "ml": ("ml", 1.0), "l": ("ml", 1000.0), "ea": ("ea", 1.0),
         "each": ("ea", 1.0), "ct": ("ea", 1.0)}


def article_number(retailer_product_id: str) -> str | None:
    match = _ARTICLE.match(retailer_product_id or "")
    return match.group(1) if match else None


def _norm(value) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _measure(amount, unit) -> tuple[str, float] | None:
    n = number(amount)
    base = _BASE.get(str(unit or "").lower())
    return (base[0], round(n * base[1], 3)) if n is not None and base else None


def verify_join(product: dict, hit: dict) -> str | None:
    """None when Sobeys' record is the same item as Voila's product; otherwise why not."""
    voila_name, sobeys_name = _norm(product.get("name")), _norm(hit.get("name"))
    if voila_name and voila_name == sobeys_name:
        return None
    size = _SIZE.match(str(product.get("packSizeDescription") or ""))
    voila_measure = _measure(size.group(1), size.group(2)) if size else None
    sobeys_measure = _measure(hit.get("itemAmountValue"), hit.get("itemAmountUnit"))
    same_brand = _norm(product.get("brand")) and _norm(product.get("brand")) == _norm(hit.get("brand"))
    if same_brand and voila_measure and voila_measure == sobeys_measure:
        return None
    return f'its name is "{hit.get("name")}" (brand {hit.get("brand") or "-"}), Voilà\'s is "{product.get("name")}"'


@dataclass
class Joined:
    hit: dict | None
    note: str  # one line saying where the UPC and label came from, or why there are none


def join_request(article: str) -> dict:
    return {
        "indexName": INDEX,
        "hitsPerPage": 3,
        "page": 0,
        "analytics": False,
        "clickAnalytics": False,
        "filters": f"articleNumber:{article}",
        "attributesToHighlight": [],
    }


async def join_sobeys(product: dict, *, deadline: float) -> Joined:
    """Sobeys' record for the product's article number, verified. Never raises: a lookup that
    fails says so and the product page goes on without a UPC."""
    rid = str(product.get("retailerProductId") or "")
    article = article_number(rid)
    if article is None:
        return Joined(None, f"No UPC: Voilà id {rid} has no Sobeys article number to look up.")
    try:
        result = await search_page(SOBEYS, join_request(article), deadline=deadline)
    except SourceError as exc:
        return Joined(None, f"No UPC: the Sobeys lookup for article {article} failed ({exc}).")
    hits = result.get("hits") or []
    if not hits:
        return Joined(None, f"No UPC: Sobeys has no record for article {article}.")
    reasons = []
    for hit in hits:
        why = verify_join(product, hit)
        if why is None:
            return Joined(hit, (
                f"UPC from the Sobeys record for article {article} (Voilà {rid}); "
                "the name or the brand and size match."
            ))
        reasons.append(why)
    return Joined(None, f"No UPC: Sobeys article {article} is not the same item ({reasons[0]}), so nothing is borrowed from it.")


# ---------------------------------------------------------------- product page


_FIELD_TITLES = {
    "countryOfOrigin": "Country of origin",
    "dietaryInformation": "Product features",
    "packageType": "Storage tips",
    "storage": "Storage",
    "storageAndUsage": "Storage and usage",
    "cookingGuidelines": "Cooking and usage tips",
    "preparationAndUsage": "Preparation and usage",
    "manufacturer": "Manufacturer",
    "manufacturerMarketing": "Manufacturer marketing",
    "brandMarketing": "Brand marketing",
    "otherInformation": "Other information",
    "safetyInstructions": "Safety information",
    "precautionaryStatements": "Precautionary statements",
    "certifications": "Certifications",
    "lifestyle": "Recycling information",
    "lifestyleOther": "Lifestyle other",
    "servingSuggestions": "Quick recipe ideas",
    "contactInformation": "Contact information",
    "returnToAddress": "Return to address",
    "regionalInformation": "Regional information",
    "recipes": "Recipes",
}
_SKIP_FIELDS = {"brand", "nutritionalData", "furtherDescription", "ingredients", "allergens", "recyclingInformation"}


def _title(key: str) -> str:
    return _FIELD_TITLES.get(key) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key).capitalize()


def _availability(product: dict) -> str | None:
    value = product.get("available")
    return ("Available to order" if value else "Unavailable") if isinstance(value, bool) else None


def render_product_page(data: dict, url: str, rid: str, joined: Joined, region: Region) -> str:
    """Markdown for a product's ``bop`` answer, priced for ``region`` (the session's). Raises ValueError when it is
    not product ``rid``."""
    product = data.get("product") if isinstance(data, dict) else None
    if not isinstance(product, dict) or str(product.get("retailerProductId") or "").upper() != rid.upper():
        raise ValueError(f"the answer is not for product {rid}")
    bop = data.get("bopData") if isinstance(data.get("bopData"), dict) else {}
    fields = {f.get("title"): f.get("content") for f in bop.get("fields") or [] if isinstance(f, dict)}

    price, was, unit_price, notes = pricing(product)
    for promo in data.get("bopPromotions") or []:
        if isinstance(promo, dict) and (when := _clean(promo.get("longDescription"))):
            notes.append(f"{_clean(promo.get('description')) or 'Promotion'}: {when}")
    offer = Offer(price=price, was_price=was, unit_price=unit_price, store=region.label,
                  availability=_availability(product), notes=notes)

    ingredients = _text_block(fields.get("ingredients")) or _text_block(fields.get("furtherDescription"))
    ingredients = " ".join(ingredients.split()) if ingredients else None
    allergens = _text_block(fields.get("allergens"))
    nutrition = parse_nutrition(fields.get("nutritionalData"))
    hit = joined.hit
    barcode = Barcode("", "")
    codes: list[str] = []
    label_notes: list[str] = []
    sobeys_info = (hit.get("nutritionalInformation") if hit and isinstance(hit.get("nutritionalInformation"), dict) else {})
    code_notes: list[str] = []
    if hit:
        # Sobeys files PLUs and in-store codes beside the packers' barcodes, and one GTIN in two widths.
        upcs, code_notes = hit_codes(hit)
        codes = [c.upc for c in upcs]
        barcode = Barcode(", ".join(codes), upcs[0].gtin14 if upcs else "")
        if ingredients is None:
            borrowed = clean_ingredients(sobeys_info.get("ingredients"))
            if borrowed:
                ingredients = borrowed
                label_notes.append("Ingredients are from the Sobeys record; Voilà's page lists none.")
    if hit and ingredients is None:
        label_notes.append("Neither Voilà nor the Sobeys record lists ingredients for this item.")
    if allergens is None:
        may_contain = _clean(sobeys_info.get("sobeysMayContain")) if hit else None
        allergens = allergen_statement(ingredients, may_contain)
        if may_contain and allergens != allergen_statement(ingredients, None):
            label_notes.append("The \"May contain\" allergen statement is the Sobeys record's; Voilà gives none.")

    record = None
    if nutrition is not None:
        record = label_record(product, nutrition, ingredients, allergens, "Voilà product page data (bop)")
    elif hit and _clean(sobeys_info.get("servingSize")):
        record = replace(
            record_from_hit(hit, SOBEYS, Barcode(upcs[0].upc, upcs[0].gtin14) if upcs else Barcode("", ""),
                            price_note=False),
            fetched_via="Sobeys record for the same article (Voilà's own label is empty)",
            notes=[],
        )
        # Voilà's own ingredients and allergens win over the Sobeys record's; `ingredients` is
        # already Voilà's, or Sobeys' only where Voilà had none (and the notes said so).
        record = replace(record, ingredients=ingredients, allergens_text=allergens)
        label_notes.append("Voilà's label is empty; the Nutrition Facts are the Sobeys record's for the same article.")
    elif hit and sobeys_info:
        label_notes.append("Neither Voilà nor the Sobeys record gives Nutrition Facts for this item.")
    if len(codes) > 1:
        label_notes.append(
            f"Sobeys files this item under several barcodes (the packers' own): {', '.join(codes)}."
        )
    label_notes += [f"Sobeys record: {note}" for note in code_notes]
    label_notes.append(joined.note)

    details = {"Voilà ID": rid}
    if barcode.code:
        details["UPC source"] = f"Sobeys record, article {article_number(rid)}"
    else:
        details["UPC"] = "-"
    if path := product.get("categoryPath"):
        if isinstance(path, list) and path:
            details["Category"] = " > ".join(str(p) for p in path)
    attributes = [a.get("label") for a in product.get("iconAttributes") or [] if isinstance(a, dict) and a.get("label")]
    if attributes:
        details["Attributes"] = ", ".join(attributes)
    sections: dict[str, str] = {}
    for key, content in fields.items():
        if key in _SKIP_FIELDS:
            continue
        text = _text_block(content)
        if not text:
            continue
        if "\n" in text or len(text) > 120:
            sections[_title(key)] = text
        else:
            details[_title(key)] = text
    sections["Notes"] = "\n".join(f"- {n}" for n in label_notes)
    return render_product(
        record,
        url=url,
        name=_clean(product.get("name")),
        brand=_clean(product.get("brand")),
        size=_clean(product.get("packSizeDescription")),
        upc=barcode.code or None,
        ingredients=None if record else ingredients,
        allergens=None if record else allergens,
        offer=offer,
        description=_text_block(bop.get("detailedDescription")),
        details=details,
        extra_sections=sections,
        source="Voilà",
    )


# ---------------------------------------------------------------- transport


def _forget_sessions() -> None:
    """A cursor, and the region read for a session, die with the session."""
    _chains.clear()
    _regions.clear()


transport = Transport("Voilà", ratelimit.voila_limiter, timeout=REQUEST_TIMEOUT, max_size=MAX_RESPONSE,
                      challenge_statuses=(403,), on_close=_forget_sessions)
_lock = asyncio.Lock()  # a listing walk is a conversation with one session
_UNPINNED = object()



@dataclass
class Reply:
    status: int
    text: str
    solver: object  # the solver whose session answered (None: the plain one): a cursor is good only there


def page_referer(url: str) -> str:
    """The page a browser would be on while the site's own script calls its service: the URL read, without
    fetchaller's page= (the site pages by cursor, never by a page in its address) or a fragment."""
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "page"])
    return urlunsplit(("https", parts.netloc or "voila.ca", parts.path, query, ""))


async def _get(path_and_query: str, *, deadline: float, browser_solver, what: str, pinned=_UNPINNED,
               referer: str | None = None) -> Reply:
    """One paced GET of the API; SourceError for a hold, a timeout, a challenge or a wafer error.
    ``pinned`` is the solver whose session minted the cursor in the request (None: the plain session):
    only that session may send it, and it is not retried on another. ``referer`` is the page being read (the
    service is same-origin, so the browser sends the whole address)."""
    if pinned is not _UNPINNED:
        if pinned is not None:  # the transport picks the solver session alone while it is trusted
            until = transport.solver_until.get(pinned, 0.0)
            transport.solver_until[pinned] = max(until, time.monotonic() + MIN_REQUEST_BUDGET)
        browser_solver = pinned
    resp = await transport.request("GET", f"{API}{path_and_query}", deadline=deadline, browser_solver=browser_solver,
                                   where=what, headers={"Accept": "application/json"}, referer=referer or f"{ORIGIN}/")
    # The solver's session answered when the transport now trusts it: that is set only by a solver success,
    # and while it is set the plain session is not tried.
    solved = browser_solver is not None and transport.solver_until.get(browser_solver, 0.0) > time.monotonic()
    return Reply(resp.status_code, resp.text or "", browser_solver if solved else None)


def _json(reply: Reply, what: str) -> dict:
    try:
        data = json.loads(reply.text)
    except ValueError:
        raise SourceError(f"{what} answered HTTP {reply.status} with a body that is not JSON") from None
    if not isinstance(data, dict):
        raise SourceError(f"{what} answered HTTP {reply.status} with JSON that is not an object")
    return data


def _api_message(reply: Reply) -> str:
    try:
        message = json.loads(reply.text).get("message")
    except (ValueError, AttributeError):
        return ""
    return f' ("{" ".join(message.split())[:200]}")' if isinstance(message, str) and message.strip() else ""


# ---------------------------------------------------------------- the session's region


@dataclass(frozen=True)
class Region:
    name: str | None  # the server's regionName for the session; None when it named none or was not read
    ident: str | None = None  # its retailerRegionId
    reason: str | None = None  # why there is no name

    @property
    def label(self) -> str:
        """The store line: the region every price is for, as the server named it, or why it is not known."""
        if self.name:
            ident = f" (region {self.ident})" if self.ident else ""
            return (f"Voilà region {self.name}{ident}, the delivery region voila.ca's server gave this session (no "
                    "address set; prices and stock differ by region)")
        return (f"Voilà region unknown ({self.reason or 'not read'}): prices and stock are for the delivery region "
                "voila.ca's server gave this session, and they differ by region")

    @property
    def short(self) -> str:
        return f"region {self.name}" if self.name else "this session's delivery region (not known)"


_STATE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*")
_regions: dict[object, tuple[Region, float]] = {}  # session (solver key) -> (its region, when read)


def page_region(html: str) -> Region:
    """The region the server's session data in a page names (``session.metadata``), as the page's script reads it."""
    found = _STATE.search(html or "")
    if found is None:
        return Region(None, reason="the page carries no session data")
    try:
        state, _ = json.JSONDecoder().raw_decode(html, found.end())
    except ValueError:
        return Region(None, reason="the page's session data is not JSON")
    session = state.get("session") if isinstance(state, dict) else None
    meta = session.get("metadata") if isinstance(session, dict) else None
    if not isinstance(meta, dict):
        return Region(None, reason="the page's session data has no metadata")
    ident = meta.get("retailerRegionId")
    ident = _clean(str(ident)) if isinstance(ident, (str, int)) and not isinstance(ident, bool) else None
    name = _clean(meta.get("regionName"))
    return Region(name, ident) if name else Region(None, ident, "the page's session data names no region")


async def session_region(solver, *, deadline: float) -> Region:
    """The region of the session that answered (``solver``; None: the plain session), read once from a page on that
    session and kept with it. A page the site would not serve is asked for again after REGION_RETRY; one the timeout
    left no room for is not remembered. Never raises, and never sends the plain session to the solver: the region
    labels the read, it is not the read."""
    cached = _regions.get(solver)
    if cached is not None and (cached[0].name or time.monotonic() - cached[1] < REGION_RETRY):
        return cached[0]
    room = deadline - time.monotonic() - MIN_REQUEST_BUDGET - transport.limiter.seconds_until_slot()
    if room < MIN_REQUEST_BUDGET:
        return Region(None, reason="the timeout left no time to read the session's page; raise the timeout")
    if solver is not None:  # the solver's session answered: the page is read on it alone, as a cursor is (_get)
        transport.solver_until[solver] = max(transport.solver_until.get(solver, 0.0),
                                             time.monotonic() + MIN_REQUEST_BUDGET)
    try:
        resp = await transport.get(REGION_PAGE, deadline=deadline, browser_solver=solver, where="Voilà home page")
    except SourceError as exc:
        region = Region(None, reason=f"its page could not be read: {exc}")
    else:
        region = (page_region(resp.text or "") if resp.status_code == 200
                  else Region(None, reason=f"its page answered HTTP {resp.status_code}"))
    if region.name or deadline - time.monotonic() >= MIN_REQUEST_BUDGET:  # a read the deadline cut is not kept
        _regions[solver] = (region, time.monotonic())
    if region.name is None:
        log(f"voila region: {region.reason}")
    return region


# ---------------------------------------------------------------- product read


async def read_product(target: Target, url: str, *, deadline: float, browser_solver) -> dict:
    rid = target.id or ""
    what = "Voilà product service"
    query = urlencode({"retailerProductId": rid})
    reply = await _get(f"/v5/products/bop?{query}", deadline=deadline, browser_solver=browser_solver, what=what,
                       referer=page_referer(url))
    if reply.status == 404:
        message = _api_message(reply)
        if "decorated product cannot be found" in message.lower():
            region = await session_region(reply.solver, deadline=deadline)
            return {"error": (
                f"Voilà knows product {rid} but does not list it for {region.short} now (discontinued or not "
                f"offered in this region) (HTTP 404{message})"
            )}
        return {"error": f"Voilà has no product {rid} (HTTP 404{message})"}
    if reply.status != 200:
        return {"error": f"{what} answered HTTP {reply.status}{_api_message(reply)}"}
    data = _json(reply, what)
    if not isinstance(data.get("product"), dict):
        return {"error": f"{what} answered HTTP 200 without a product for {rid}"}
    joined = await join_sobeys(data["product"], deadline=deadline)
    region = await session_region(reply.solver, deadline=deadline)
    try:
        content = render_product_page(data, f"{ORIGIN}/products/{rid}/details", rid, joined, region)
    except ValueError as exc:
        return {"error": f"{what} read, but {exc}"}
    return {"content": content}


# ---------------------------------------------------------------- listings


@dataclass
class PageInfo:
    first_row: int
    rows: int
    next_token: str | None


@dataclass
class Chain:
    solver: object  # whose session minted the cursors (None: the plain one)
    made: float
    total: int | None
    pages: list[PageInfo] = field(default_factory=list)


_chains: dict[tuple, Chain] = {}
CHAINS_KEPT = 64  # listings whose cursors are remembered at once, oldest dropped first


def _remember(key: tuple, chain: Chain) -> None:
    """Keep ``chain`` under ``key``, dropping every expired chain (a search's words go with it) and the oldest
    past ``CHAINS_KEPT``."""
    for old in [k for k, c in _chains.items() if not _fresh(c)]:
        del _chains[old]
    _chains.pop(key, None)
    _chains[key] = chain
    while len(_chains) > CHAINS_KEPT:
        del _chains[next(iter(_chains))]


def _filters_param(target: Target) -> str | None:
    if not target.filters:
        return None
    return "&".join(f"{key}={','.join(values)}" for key, values in target.filters)


def listing_query(target: Target, token: str | None) -> str:
    params: list[tuple[str, str]] = []
    if target.kind == "category":
        params.append(("retailerCategoryId", target.id or ""))
    else:
        params.append(("q", (target.query or "")[:SEARCH_TERM_LIMIT]))
    params.append(("tag", "web"))
    if target.kind == "category":
        params.append(("tag", "category-item"))
    if target.sort:
        params.append(("sortOptionId", target.sort))
    if filters := _filters_param(target):
        params.append(("filters", filters))
    if token:
        params.append(("pageToken", token))
    else:
        params.append(("includeAdditionalPageInfo", "true"))
    params += [("maxProductsToDecorate", str(PAGE_SIZE)), ("maxPageSize", str(PAGE_SIZE))]
    path = "/v6/product-pages" if target.kind == "category" else "/v6/product-pages/search"
    return f"{path}?{urlencode(params, quote_via=quote)}"


def extract_rows(data: dict) -> tuple[list[tuple[dict, bool]], int]:
    """(product, sponsored) per distinct product in the answer's groups, and the number of
    products the site named but did not decorate (their rows would carry nothing). A product an
    ad group repeats keeps its ordinary row; one only the ad group carries is sponsored."""
    groups = [g for g in data.get("productGroups") or [] if isinstance(g, dict)]
    ordinary: dict[str, dict] = {}
    sponsored: dict[str, dict] = {}
    undecorated = 0
    for group in groups:
        if group.get("type") == "personalized":
            continue  # the site's recommendations to this shopper: neither a result nor an ad
        undecorated += len(group.get("otherProductIds") or [])
        is_ad = group.get("type") == "featured"
        for product in group.get("decoratedProducts") or []:
            if not isinstance(product, dict) or not product.get("retailerProductId"):
                continue
            (sponsored if is_ad else ordinary).setdefault(str(product["retailerProductId"]), product)
    rows = [(p, False) for p in ordinary.values()]
    rows += [(p, True) for rid, p in sponsored.items() if rid not in ordinary]
    return rows, undecorated


def recommendation_count(data: dict) -> int:
    """Products only the ``personalized`` strip carries (not in a result group or the ad group)."""
    seen: set[str] = set()
    for group in data.get("productGroups") or []:
        if isinstance(group, dict) and group.get("type") != "personalized":
            seen.update(str(p.get("retailerProductId")) for p in group.get("decoratedProducts") or [] if isinstance(p, dict))
    extra: set[str] = set()
    for group in data.get("productGroups") or []:
        if isinstance(group, dict) and group.get("type") == "personalized":
            extra.update(
                str(p.get("retailerProductId")) for p in group.get("decoratedProducts") or []
                if isinstance(p, dict) and p.get("retailerProductId")
            )
    return len(extra - seen)


def listing_row(product: dict, sponsored: bool) -> ListingRow:
    price, was, unit, notes = pricing(product)
    rid = str(product.get("retailerProductId"))
    return ListingRow(
        name=_clean(product.get("name")) or "-",
        url=f"{ORIGIN}/products/{quote(rid)}/details",
        price=price,
        was_price=was,
        unit_price=unit,
        size=_clean(product.get("packSizeDescription")),
        brand=_clean(product.get("brand")),
        upc=None,
        sponsored=sponsored,
        availability=_availability(product),
        notes=notes,
    )


def _chain_key(target: Target) -> tuple:
    return (target.kind, target.id or (target.query or "")[:SEARCH_TERM_LIMIT], target.sort, target.filters)


def _fresh(chain: Chain | None) -> bool:
    return chain is not None and time.monotonic() - chain.made < CHAIN_TTL


async def _read_one(
    target: Target, token: str | None, *, deadline: float, browser_solver, solver=None, referer: str | None = None
) -> tuple[dict, Reply]:
    what = f"Voilà {'category' if target.kind == 'category' else 'search'} service"
    reply = await _get(
        listing_query(target, token), deadline=deadline, browser_solver=browser_solver, what=what,
        pinned=solver if token else _UNPINNED, referer=referer,
    )
    if reply.status == 404 and target.kind == "category":
        raise _MissingError(f"Voilà has no category {target.id}{_api_message(reply)}")
    if reply.status in (400, 401) and token:  # the cursor is not this session's (any more): walk again
        raise _StaleTokenError()
    if reply.status != 200:
        raise SourceError(f"{what} answered HTTP {reply.status}{_api_message(reply)}")
    data = _json(reply, what)
    if not isinstance(data.get("productGroups"), list):
        raise SourceError(f"{what} answered HTTP 200 without product groups")
    return data, reply


class _MissingError(Exception):
    pass


class _StaleTokenError(Exception):
    pass


def _total(target: Target, data: dict) -> int | None:
    if target.kind != "category" or target.filters:
        return None  # search answers carry no count, and a filtered category's is the unfiltered one
    info = data.get("additionalPageInfo") if isinstance(data.get("additionalPageInfo"), dict) else {}
    current = info.get("currentCategory") if isinstance(info.get("currentCategory"), dict) else {}
    count = current.get("productCount")
    if current.get("retailerCategoryId") not in (None, target.id):
        raise SourceError(f"Voilà answered for category {current.get('retailerCategoryId')}, not {target.id}")
    return count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None


async def fetch_page(
    target: Target, index: int, *, deadline: float, browser_solver, referer: str | None = None
) -> tuple[dict, Chain, list[tuple[dict, bool]], int]:
    """Page ``index`` (0-based) of a listing: one request when the previous page's cursor is
    remembered, otherwise the pages before it are read first, in order, within the deadline."""
    key = _chain_key(target)
    restarted = False
    while True:
        chain = _chains.get(key)
        if not _fresh(chain):
            chain = None
        start = 0 if chain is None else min(index, len(chain.pages))
        while True:
            token = None
            if start > 0:
                token = chain.pages[start - 1].next_token  # type: ignore[union-attr]
                if token is None:
                    raise _NoPageError(f"the listing ends at page {start}; page {index + 1} does not exist")
            if start < index and deadline - time.monotonic() < 2 * MIN_REQUEST_BUDGET:
                raise SourceError(
                    f"Page {index + 1} can only be reached by reading pages {start + 1}-{index + 1} in order "
                    "(the site's page cursors belong to one session) and the timeout leaves room for fewer. "
                    "Fetch the pages in order, or raise the timeout"
                )
            try:
                data, reply = await _read_one(
                    target, token, deadline=deadline, browser_solver=browser_solver,
                    solver=chain.solver if chain is not None else None, referer=referer,
                )
            except _StaleTokenError:
                _chains.pop(key, None)
                if restarted:
                    raise SourceError("Voilà refused its own page cursor twice (HTTP 400 or 401); try again later") from None
                restarted = True
                break  # start over from page 1 on a fresh chain
            rows, undecorated = extract_rows(data)
            if start == 0:
                check_filters(target, data)
                chain = Chain(reply.solver, time.monotonic(), _total(target, data))
                _remember(key, chain)
            before = chain.pages[start - 1] if start > 0 else None  # type: ignore[union-attr]
            first = 1 if before is None else before.first_row + before.rows
            meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
            nxt = meta.get("nextPageToken")
            info = PageInfo(first, sum(1 for _, ad in rows if not ad), nxt if isinstance(nxt, str) and nxt else None)
            if start < len(chain.pages):  # type: ignore[union-attr]
                chain.pages[start] = info  # type: ignore[union-attr]
            else:
                chain.pages.append(info)  # type: ignore[union-attr]
            if start == index:
                return data, chain, rows, undecorated  # type: ignore[return-value]
            start += 1


class _NoPageError(Exception):
    pass


def render_listing_page(target: Target, url: str, index: int, chain: Chain, rows: list[tuple[dict, bool]],
                        undecorated: int, data: dict, region: Region) -> str:
    info = chain.pages[index]
    total = chain.total
    category = None
    if target.kind == "category":
        crumbs = (data.get("additionalPageInfo") or {}).get("currentCategory") or {}
        category = crumbs.get("name")
    title = f"Voilà: {category or target.id}" if target.kind == "category" else f'Voilà search: "{target.query}"'
    next_url = with_page(url, index + 2) if info.next_token else None
    notes = [
        f"Prices are for {region.label}.",
        "Rows are in the site's default order (sortBy=favorite) unless the URL names a sort. The rows carry no "
        "label and no UPC: fetch a row's link for ingredients, Nutrition Facts and a UPC (joined from Sobeys' "
        "record for the same article).",
        f"Up to {PAGE_SIZE} rows per page; the page parameter in the next-page link is fetchaller's, and the site "
        "pages by a cursor tied to one session, so a page is reached cheaply only after the page before it.",
    ]
    if target.kind == "search":
        notes.append("The site gives no count for a search; every product it returns is shown and the last page says so.")
        if len(target.query or "") > SEARCH_TERM_LIMIT:
            notes.append(f"The site cuts a search term to {SEARCH_TERM_LIMIT} characters; the query was shortened.")
    if target.filters:
        if target.kind == "category":
            notes.append("The site gives no count for a filtered category (its category count ignores the filter).")
        notes.append("Filters applied: "
                     + "; ".join(f"{k}={','.join(v)}" for k, v in target.filters) + ".")
    if target.sort:
        notes.append(f"Sorted by {target.sort}.")
    if target.extra:
        notes.append(f"Query parameters read but not applied: {', '.join(target.extra)}.")
    if recommended := recommendation_count(data):
        notes.append(
            f"{recommended} product(s) the site recommends to the shopper (its `personalized` strip, not "
            "search results) are not listed."
        )
    if undecorated:
        notes.append(f"The site named {undecorated} more product(s) on this page without their details; they are not listed.")
    shown_end = info.first_row + info.rows - 1
    if total is not None and next_url is None and shown_end != total:
        # The site's own pages ended here: the last page is the last page, whatever its count says.
        notes.append(
            f"The site counts {total} products in this category; its pages held {shown_end} rows in all "
            "and the site does not explain the difference."
        )
        total = shown_end
    listing = Listing(
        title=title,
        kind=target.kind,  # type: ignore[arg-type]
        source="Voilà product listing service (api/webproductpagews)",
        store=region.label,
        rows=[listing_row(p, ad) for p, ad in rows],
        total=total,
        page=index + 1,
        page_size=None,
        next_url=next_url,
        notes=notes,
        first_row=info.first_row,
        query=target.query if target.kind == "search" else None,
    )
    return render_listing(listing)


def _filter_ids(data: dict) -> set[str] | None:
    info = data.get("additionalPageInfo") if isinstance(data.get("additionalPageInfo"), dict) else {}
    groups = info.get("filters")
    if not isinstance(groups, list):
        return None
    return {str(g.get("id") or g.get("filterId")) for g in groups if isinstance(g, dict)}


def check_filters(target: Target, data: dict) -> None:
    """SourceError when the site did not apply a filter the URL asked for: its answer would be
    the unfiltered list, which must never read as a filtered one."""
    ids = _filter_ids(data)
    wanted = {(k, v) for k, values in target.filters for v in values}
    stray = [k for k in target.extra if ids is not None and k in ids]
    if stray:
        raise SourceError(
            f"The URL's {', '.join(stray)} is a Voilà filter fetchaller cannot apply from that parameter; "
            "an unfiltered list would read as a filtered one, so nothing is returned"
        )
    if not wanted:
        return
    applied = _applied_filters(data)
    if applied is None:
        raise SourceError(
            "Voilà's answer lists no filters, so the filter in the URL cannot be confirmed as applied; "
            "an unfiltered list would read as a filtered one, so nothing is returned"
        )
    missing = sorted(f"{k}={v}" for k, v in wanted if (k, v) not in applied)
    if missing:
        raise SourceError(
            f"Voilà ignored the filter {', '.join(missing)} (its answer does not mark it selected); "
            "the rows would be the unfiltered list, so nothing is returned. The site's filter ids "
            f"are: {', '.join(sorted(ids or []))}"
        )


def _applied_filters(data: dict) -> set[tuple[str, str]] | None:
    """(group id, attribute id) the answer marks selected, or None when it lists no filters."""
    info = data.get("additionalPageInfo") if isinstance(data.get("additionalPageInfo"), dict) else {}
    groups = info.get("filters")
    if not isinstance(groups, list):
        return None
    out = set()
    for group in groups:
        if not isinstance(group, dict):
            continue
        for attr in group.get("attributes") or []:
            if isinstance(attr, dict) and attr.get("selected"):
                out.add((str(group.get("id") or group.get("filterId")), str(attr.get("id") or attr.get("filterAttributeId"))))
    return out


async def read_listing(target: Target, url: str, *, deadline: float, browser_solver) -> dict:
    if target.page is None:
        index = 0
    elif target.page.isdecimal() and int(target.page) >= 1:
        index = int(target.page) - 1
    else:
        return {"error": f"page={target.page!r} is not a page number; pages count from 1"}
    if target.sort is not None and target.sort not in SORTS:
        return {"error": f"sortBy={target.sort!r} is not one of Voilà's sorts: {', '.join(SORTS)}"}
    wait = deadline - time.monotonic() - MIN_REQUEST_BUDGET
    try:
        if _lock.locked():
            await asyncio.wait_for(_lock.acquire(), max(wait, 0))
        else:
            await _lock.acquire()
    except TimeoutError:
        return {"error": (
            "Another Voilà listing read is in progress (the site's page cursors belong to one session, so "
            "listings are read one at a time); retry in a moment or raise the timeout"
        )}
    try:
        try:
            data, chain, rows, undecorated = await fetch_page(target, index, deadline=deadline, browser_solver=browser_solver,
                                                              referer=page_referer(url))
        except _MissingError as exc:
            return {"error": str(exc)}
        except _NoPageError as exc:
            return {"error": f"Voilà: {exc}"}
        what = target.id if target.kind == "category" else target.query
        if not rows and undecorated:
            return {"error": (
                f"Voilà named {undecorated} product(s) on this page but gave no details for any of them; "
                "that is not an empty result. Try again"
            )}
        if target.kind == "category" and not rows:
            if (chain.total or 0) > 0:
                return {"error": f"Voilà counts {chain.total} products in {what} but page {index + 1} returned none"}
            return {"error": f"Voilà lists no products in category {what}; an empty category is not a result"}
        region = await session_region(chain.solver, deadline=deadline)
        if target.kind == "search" and not rows and index == 0:
            return {"content": render_empty_search(target, url, data, region)}
        return {"content": render_listing_page(target, url, index, chain, rows, undecorated, data, region)}
    finally:
        _lock.release()


def render_empty_search(target: Target, url: str, data: dict, region: Region) -> str:
    listing = Listing(
        title=f'Voilà search: "{target.query}"',
        kind="search",
        source="Voilà product listing service (api/webproductpagews)",
        store=region.label,
        rows=[],
        total=0,
        page=1,
        notes=[
            f"Voilà returned no products for this term in {region.short}. The site gives no count for a search, so "
            "check the spelling or try a shorter term before treating the item as not sold.",
        ],
        query=target.query,
    )
    return render_listing(listing)


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.kind == "unserved":
        return {"error": (
            f"fetchaller does not read Voilà's {target.reason}. Fetch a product (/products/<id>/details), a category "
            "(/categories/<name>/<WEB id>) or a search (/search?q=<term>) instead."
        )}
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "product":
            return await read_product(target, url, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, url, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"voila {target.kind}: {exc}")
        return {"error": str(exc)}


register(SiteHandler("voila", frozenset(HOSTS), matches, handle, cold_solve=True, location_by_caller=True))
