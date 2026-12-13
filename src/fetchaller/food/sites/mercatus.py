"""The Mercatus (Overwaitea Food Group) banners: Save-On-Foods, Urban Fare, PriceSmart Foods
and Quality Foods.

All four are one storefront app (Wynshop/Mi9) over one gateway per banner,
``storefrontgateway.<domain>/api/``, which answers plain wafer with no session.

- **Product** ``[/sm/<mode>/rsid/<store>]/product/<slug>-id-<sku>`` (the slug is ignored): the page's
  server-rendered ``window.__PRELOADED_STATE__`` carries the product (label, price, categories) and
  the store it answered for. One GET of ~1.7 MB.
- **Category** ``[/sm/<mode>/rsid/<store>]/categories/[<parent>/]<name>-id-<n>`` and **search**
  ``[/sm/<mode>/rsid/<store>]/results?q=<q>``: the page renders only its first 30 rows and leaves the
  rest to the browser, which calls ``GET stores/<store>/categories/<n>/search`` and
  ``GET stores/<store>/search``. Those are read directly (one small JSON GET per page, up to 100
  rows; ``skip`` pages, ``skip + take`` must stay under 10001).

The ``rsid`` in a URL names the store and is honoured. With none the site assigns a default
store, which its pages name and the gateway never does, so each banner's default is the site's own
``stores.defaults.retailerStoreId`` as its pages carried it (2026-12-09, no visitor location in the state)
and may change. Prices, sale prices and stock are per store.

ShopRite is the same platform (``X-Site-Host`` header; default store 3000).
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, replace
from urllib.parse import parse_qs, quote, quote_plus, urlsplit

from ... import ratelimit
from .. import mercatus as reader
from .._base import SourceError, log, store_date
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import Barcode, SiteCode
from ._http import Transport

PAGE_TIMEOUT = 30
MAX_PAGE_SIZE = 8 * 1024 * 1024  # product pages run to ~1.7 MB
MAX_TAKE = 100  # the gateway answers "Take limit is 100" above this
MAX_REACH = 10000  # "Skip + Take have to be less than 10001"
SORTS = ("relevance", "brand", "brand desc", "price", "price desc")
SITE_PAGE_SIZE = 30  # rows on the site's own page: `page=N` counts these unless the URL sets `take`
# The shopping mode the site's own gateway calls name (pickup, the mode a store page opens in). Without
# it the gateway leaves promotion prices out of listings. Delivery and planning ids are not known here.
PICKUP_MODE = "11111111-1111-1111-1111-111111111111"
# Nav pages of deals whose product widgets are not read: reported, never fetched as an empty shell.
_DEALS_PATH = re.compile(r"^/(?:weekly-specials|hot-offers|kids-picks|shopcanadian|western-family)/?$")


@dataclass(frozen=True)
class Banner:
    key: str  # the reader's (mercatus.BANNERS) key
    label: str
    host: str  # the canonical www host
    aliases: tuple[str, ...]  # other hosts that are this banner
    store_id: str  # the store the site assigns with none selected
    store_name: str
    page_limiter: ratelimit.DomainRateLimiter
    gateway_limiter: ratelimit.DomainRateLimiter
    currency: str = "CAD"
    # A banner whose default store is a corporate placeholder (placeholder address in the page state):
    # its default_store text is used, never the state's "City" / "Store address line 1".
    placeholder_store: bool = False
    search_count_exact: bool = False  # the gateway's search total counts matches (a nonsense query answers 0)
    store_name_from_page: bool = False  # the gateway never names a store: read the name from the store's page
    deals_pattern: re.Pattern | None = None  # nav pages of deals this banner has, reported rather than fetched
    tz: str = "America/Vancouver"  # the default store's time zone: a listing names no store's own

    @property
    def origin(self) -> str:
        return f"https://{self.host}"

    @property
    def gateway(self) -> str:
        return f"https://storefrontgateway.{self.host.removeprefix('www.')}/api"

    @property
    def default_store(self) -> str:
        return self.store_name if self.placeholder_store else f"{self.store_name} (store {self.store_id})"


BANNERS: dict[str, Banner] = {
    b.key: b
    for b in (
        Banner("saveon", "Save-On-Foods", "www.saveonfoods.com", (), "1982",
               "Save-on-Foods, Langley Twp, British Columbia",
               ratelimit.saveonfoods_site_limiter, ratelimit.saveonfoods_gateway_limiter),
        Banner("urbanfare", "Urban Fare", "www.urbanfare.com", (), "7615",
               "Coal Harbour, Vancouver, British Columbia",
               ratelimit.urbanfare_site_limiter, ratelimit.urbanfare_gateway_limiter),
        # pricesmartfoods.ca answers 301 to the .com host, which is the storefront.
        Banner("pricesmart", "PriceSmart Foods", "www.pricesmartfoods.com",
               ("pricesmartfoods.com", "www.pricesmartfoods.ca", "pricesmartfoods.ca"), "2274",
               "Richmond - Ackroyd, Richmond, British Columbia",
               ratelimit.pricesmartfoods_site_limiter, ratelimit.pricesmartfoods_gateway_limiter),
        Banner("qualityfoods", "Quality Foods", "www.qualityfoods.com", (), "4700",
               "Quality Foods, Errington, British Columbia",
               ratelimit.qualityfoods_site_limiter, ratelimit.qualityfoods_gateway_limiter),
        Banner("shoprite", "ShopRite", "www.shoprite.com", (), "3000",
               "ShopRite Corporate (store 3000; the site's default, a placeholder with no street address)",
               ratelimit.shoprite_site_limiter, ratelimit.shoprite_gateway_limiter, currency="USD", tz="America/New_York",
               placeholder_store=True, store_name_from_page=True, search_count_exact=True,
               deals_pattern=re.compile(
                   r"^/(?:promotions|onlinepromotions|circulars|digital-coupon|clubsizesavings|ownbrands|"
                   r"12-days-of-holiday-savings|lockedinprice|priceplusclub)/?$")),
    )
}
_BY_HOST: dict[str, Banner] = {}
for _b in BANNERS.values():
    _BY_HOST[_b.host] = _b
    _BY_HOST[_b.host.removeprefix("www.")] = _b
    for _alias in _b.aliases:
        _BY_HOST[_alias] = _b

_PREFIX = re.compile(r"^/sm/(?P<mode>[a-z]+)/rsid/(?P<rsid>\d+)(?P<rest>/.*)?$")
_PRODUCT_PATH = re.compile(r"^/product/[^/]+-id-(?P<sku>\d+)/?$")
_CATEGORY_PATH = re.compile(r"^/categories/(?:[^/]+/){0,4}[^/]+-id-(?P<id>\d+)/?$")


@dataclass(frozen=True)
class Target:
    banner: Banner
    kind: str  # "product" | "category" | "search" | "unserved"
    rsid: str | None
    mode: str | None
    sku: str | None = None
    category_id: str | None = None
    query: str | None = None
    sort: str = "relevance"
    filters: tuple[str, ...] = ()
    promotions: bool = False  # the site's "On Promotion" facet (fpromotions=True)
    take: int = MAX_TAKE
    skip: int = 0
    problem: str | None = None  # an unusable parameter: reported, never ignored
    path: str = ""  # the page's path after the store prefix

    @property
    def prefix(self) -> str:
        return f"/sm/{self.mode}/rsid/{self.rsid}" if self.rsid else ""

    @property
    def store_id(self) -> str:
        return self.rsid or self.banner.store_id


def _int_param(qs: dict, name: str, *, low: int, high: int | None = None) -> tuple[int | None, str | None]:
    values = qs.get(name)
    if not values:
        return None, None
    raw = values[0].strip()
    if not raw.isdecimal() or int(raw) < low or (high is not None and int(raw) > high):
        bound = f"{low} to {high}" if high is not None else f"{low} or more"
        return None, f"{name}={values[0]!r} is not a whole number from {bound}"
    return int(raw), None


def parse_url(url: str) -> Target | None:
    """The page type of a banner URL, or None for anything this module does not serve."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    banner = _BY_HOST.get((parts.hostname or "").lower())
    if banner is None:
        return None
    path = parts.path or "/"
    rsid = mode = None
    if match := _PREFIX.match(path):
        rsid, mode, path = match.group("rsid"), match.group("mode"), match.group("rest") or "/"
    if match := _PRODUCT_PATH.match(path):
        return Target(banner, "product", rsid, mode, sku=match.group("sku"))
    category = _CATEGORY_PATH.match(path)
    if _DEALS_PATH.match(path) or (banner.deals_pattern and banner.deals_pattern.match(path)):
        return Target(banner, "unserved", rsid, mode, problem=(
            f"{banner.label}'s deals page {banner.origin}{parts.path} is not read: its product widgets are not a "
            f"listing this client can page. Use a search or category page with the On Promotion filter, such as "
            f"{banner.origin}/results?q=cheerios&fpromotions=True."
        ))
    if not category and path.rstrip("/") != "/results":
        return None
    qs = parse_qs(parts.query, keep_blank_values=True)
    problem = None
    sort = " ".join((qs.get("sort") or ["relevance"])[0].split()).lower() or "relevance"
    if sort not in SORTS:
        problem = f"sort={sort!r} is not one of {', '.join(SORTS)}"
    take, bad = _int_param(qs, "take", low=1, high=MAX_TAKE)
    problem = problem or bad
    skip, bad = _int_param(qs, "skip", low=0)
    problem = problem or bad
    page, bad = _int_param(qs, "page", low=1)
    problem = problem or bad
    # `page` is the site's own page: `take` rows when the URL says so, else the site's 30. `skip` is the
    # exact offset (the site's rel=next carries both) and wins. Rows are always served `take` at a time.
    if skip is None:
        skip = (page - 1) * (take or SITE_PAGE_SIZE) if page else 0
    take = take or MAX_TAKE
    filters = tuple(v for v in qs.get("f", []) if v.strip())
    promotions = False
    for name, values in qs.items():
        if name.lower() == "fpromotions":
            flag = values[0].strip().lower()
            if flag in ("true", "1"):
                promotions = True
            elif flag not in ("false", "0", ""):
                problem = problem or f"fpromotions={values[0]!r} is not True or False"
    if category:
        return Target(banner, "category", rsid, mode, category_id=category.group("id"), sort=sort,
                      filters=filters, promotions=promotions, take=take, skip=skip, problem=problem,
                      path=path.rstrip("/"))
    query = " ".join((qs.get("q") or [""])[0].split())
    if not query or query == "*":
        return Target(banner, "unserved", rsid, mode, problem=(
            f"{banner.label} results pages without a search term (q=...) are not read; use a category "
            f"page ({banner.origin}/categories/...) or a search such as {banner.origin}/results?q=cheerios."
        ))
    return Target(banner, "search", rsid, mode, query=query, sort=sort, filters=filters,
                  promotions=promotions, take=take, skip=skip, problem=problem)


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- transport

# One transport per banner and role: the gateway never sees the page's cookies, and each host has its pace.
TRANSPORTS: dict[tuple[str, str], Transport] = {
    (key, role): Transport(f"{banner.label} {role}", limiter, timeout=PAGE_TIMEOUT, max_size=MAX_PAGE_SIZE,
                           challenge_statuses=(403,))
    for key, banner in BANNERS.items()
    for role, limiter in (("page", banner.page_limiter), ("gateway", banner.gateway_limiter))
}



async def _get(
    role: str, banner: Banner, url: str, where: str, *, deadline: float, browser_solver,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    """(status, body) of one paced GET. SourceError for a hold, timeout, challenge or wafer error. A page is a
    typed address (no Referer); the gateway is called by the storefront's page from another origin, so it gets
    the storefront's origin, as the browser sends it."""
    referer = None
    if role == "gateway":
        headers = {"Accept": "application/json", **(headers or {})}
        referer = f"{banner.origin}/"
    resp = await TRANSPORTS[(banner.key, role)].request(
        "GET", url, deadline=deadline, browser_solver=browser_solver, where=where, headers=headers, referer=referer)
    return resp.status_code, resp.text or ""


# ---------------------------------------------------------------- shared pieces


def _text(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def _slug(name: str | None) -> str:
    folded = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")[:80] or "x"


def _store_line(details: dict | None, fallback_id: str, banner: Banner) -> str:
    if isinstance(details, dict) and not (banner.placeholder_store and fallback_id == banner.store_id):
        bits = [_text(details.get(k)) for k in ("name", "city", "countyProvinceState")]
        label = ", ".join(b for b in bits if b)
        store_id = _text(details.get("retailerStoreId")) or fallback_id
        if label:
            return f"{label} (store {store_id})"
    return banner.default_store if fallback_id == banner.store_id else f"store {fallback_id}"


# A Mercatus brand field is the first part of the item's name ("Muesli - Basic Mix, Bulk"). On a PLU or store-coded
# item (bulk, produce) that is a product word as often as a maker ("Muesli", "Artichokes", "Huer"), and nothing in
# the data tells them apart, so no brand is given.
NO_MAKER = "the start of the item's name; a PLU or store-coded item names no maker, so no brand is given"


def _brand(product: dict, code: SiteCode) -> str | None:
    return None if code.short else _text(product.get("brand"))


_NAME_SIZE = re.compile(r"(?<![\w.])(?P<n>\d+(?:\.\d+)?)\s*(?P<u>fl\.? ?oz|oz|lb|g|kg|ml|l|ct)\b", re.IGNORECASE)


def _size(unit_of_size, unit_of_price=None, name: str | None = None) -> str | None:
    """The package size. A by-weight item's pricing unit (``$1.49/100g`` priced per 100 g) is not a package."""
    if not isinstance(unit_of_size, dict):
        return None
    qty = reader.number(unit_of_size.get("size"))
    if qty is None or qty <= 0:
        return None
    unit = _text(unit_of_size.get("abbreviation")) or (_text(unit_of_size.get("label")) or "").lower()
    if isinstance(unit_of_price, dict) and unit_of_price.get("type") not in (None, "each"):
        if unit_of_price.get("type") == unit_of_size.get("type") and reader.number(unit_of_price.get("size")) == qty:
            return None
    if unit and name and qty.is_integer():
        # The gateway rounds some sizes to a whole number (14.1 oz -> 14.0): the name's own figure wins
        # when it is the same unit and differs only by that rounding. A size that is not whole was not rounded
        # (11.2 oz beside a name saying 10.9 oz, the size its unit price is worked out from) and stands.
        for found in _NAME_SIZE.finditer(name):
            named = float(found.group("n"))
            if found.group("u").lower() == unit.lower() and named != qty and abs(named - qty) <= 0.5:
                qty = named
    return f"{reader.fmt_number(qty)} {unit}".strip() if unit else None


def _sold_by(item: dict) -> str | None:
    """How an item is sold, when that is not plain "each". ShopRite's "EachUnit" is a piece priced by weight; a
    "Unit" item priced per weight (``$1.29/100g``, bought in ``weightIncrement`` steps) is sold by weight."""
    sell_by = _text(item.get("sellBy"))
    if not sell_by or sell_by.lower() == "each":
        return None
    if sell_by.lower() == "eachunit":
        return "each piece, priced by average weight (the final cost is by weight)"
    priced_per = item.get("unitOfPrice") if isinstance(item.get("unitOfPrice"), dict) else {}
    if sell_by.lower() == "unit" and priced_per.get("type") not in (None, "each"):
        step = item.get("weightIncrement") if isinstance(item.get("weightIncrement"), dict) else {}
        size, low, high = (reader.number(step.get(k)) for k in ("size", "minSize", "maxSize"))
        unit = _text(step.get("abbreviation"))
        if size and low and high and unit:
            fmt = reader.fmt_number
            return f"weight ({fmt(size)} {unit} steps, {fmt(low)}-{fmt(high)} {unit})"
        return "weight"
    return sell_by


def _promo_entries(item: dict) -> list[dict]:
    entries = item.get("promotions")
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _on_promotion(item: dict) -> bool:
    return item.get("priceSource") == "promotion"


def _day(value, tz: str) -> str | None:
    """A promotion date as a calendar date (YYYY-MM-DD): an instant on the store's clock, the site's month-first
    "7/2/2026" reordered (its "6/30/2027" ends show the order), a plain date kept; other text as written."""
    text = _text(value)
    if text is None:
        return None
    if found := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text):
        month, day, year = (int(g) for g in found.groups())
        return f"{year:04d}-{month:02d}-{day:02d}" if 1 <= month <= 12 and 1 <= day <= 31 else text
    return store_date(text, tz) or text


def _states_quantity(text: str | None, qty: float) -> bool:
    """Whether the site's own promotion text already names the quantity (``2`` in "Buy 2 or More"), not as
    money or a percentage."""
    figure = re.escape(reader.fmt_number(qty))
    return bool(text) and re.search(rf"(?<![\d.$]){figure}(?![\d.%])", text) is not None


def _promo_price_note(item: dict, tz: str, unit: str | None = None) -> str:
    """What a promotion price needs: the site's own text, the quantity, the loyalty flag and the dates.
    ``price`` is the promotion price only when those conditions are met. ``unit`` is the promotion's unit price,
    named here when the row cannot show the single unit's. Every entry is read: the gateway can list a flyer
    label ("Hot Deals") ahead of the entry that names the quantity."""
    entries = _promo_entries(item)
    descs: list[str] = []
    for entry in entries:
        desc = next((t for f in ("description", "name") if (t := _text(entry.get(f)))), None)
        if desc and desc not in descs:
            descs.append(desc)
    bits = list(descs)
    qty = max((q for e in entries if (q := reader.number(e.get("minimumQuantity"))) is not None), default=None)
    if qty is not None and qty > 1 and not any(_states_quantity(d, qty) for d in descs):
        bits.append(f"when you buy {reader.fmt_number(qty)} or more")
    if any(e.get("loyaltyBased") for e in entries):
        bits.append("loyalty-based: the store's member card")
    dated = next((e for e in entries if e.get("startDate") or e.get("endDate")), {})
    start, end = _day(dated.get("startDate"), tz), _day(dated.get("endDate"), tz)
    if start or end:
        bits.append(f"valid {start or '?'} to {end or '?'}")
    lead = f"Promotion price {_text(item.get('price')) or '-'}" + (f", unit price {unit}" if unit else "")
    return lead + (f" ({'; '.join(bits)})" if bits else " (the site gives no conditions here)")


def _sale_price(item: dict) -> str | None:
    """One unit's price under a temporary price reduction (TPR) that runs beside a promotion: the page's
    ``tprInfo.markdown`` ("$3.49") or the gateway's active ``tprPrice`` entry (3.49). None without one."""
    info = item.get("tprInfo")
    if isinstance(info, dict) and (markdown := _text(info.get("markdown"))):
        return markdown
    entries = item.get("tprPrice")
    active = next((e for e in entries if isinstance(e, dict) and e.get("active")), None) if isinstance(entries, list) else None
    amount = reader.number(active.get("markdown")) if active else None
    return f"${amount:.2f}" if amount is not None and amount > 0 else None


def _promotion_prices(
    item: dict, price: str | None, was: str | None, unit: str | None, tz: str,
) -> tuple[str | None, str | None, str | None, str, bool]:
    """(price, was, unit price, note, single) for an item on a promotion. Its price needs the promotion's
    conditions, so when the site gives the one-unit price (``wasPrice``) that is shown, with that unit's own unit
    price: the site's ``wasUnitPrice``, or the price itself when it is already per unit (by weight). With neither,
    no unit price is shown and the promotion's is named in the note: a unit price is never shown beside a price it
    was not worked out from. A TPR running beside the promotion is what one unit costs: its price is shown, with
    the regular ``wasPrice`` as Was and no unit price (the site gives none for it)."""
    if not was:
        return price, was, unit, _promo_price_note(item, tz), False
    sale = _sale_price(item)
    if sale and sale != was:
        return sale, was, None, _promo_price_note(item, tz, unit), True
    single_unit = _text(item.get("wasUnitPrice")) or (was if unit and unit == price else None)
    note = _promo_price_note(item, tz, None if single_unit else unit)
    return was, None, single_unit, note, True


def _promotion_notes(product: dict) -> list[str]:
    notes = []
    for key, what in (("promotions", "Promotion"), ("pointsBasedPromotions", "Points promotion")):
        if key == "promotions" and _on_promotion(product):
            continue  # said once, with its conditions, by _promo_price_note
        entries = product.get(key)
        for entry in entries if isinstance(entries, list) else []:
            text = None
            if isinstance(entry, dict):
                for field in ("promotionDescription", "description", "name", "additionalInformation"):
                    text = _text(entry.get(field))
                    if text:
                        break
            notes.append(f"{what}: {text or 'the site lists one but gives it no description'}.")
    return notes


# ---------------------------------------------------------------- product

# Product attributes that are the catalogue's bookkeeping, not page content.
_ATTR_SKIP = frozenset({
    "content-origin", "eu1169Compliance", "pvid", "unitType", "_numericSize", "_unitSpecific", "_numberOfUnits",
    "_allergy_advice",  # said as Allergens beside the label
    "_standardisedBrand",  # the brand, already in the header
})


def _attr_text(value, label: str = "") -> str | None:
    """One attribute value as text: a string, a list, or the JSON object the catalogue stores as a string.
    A one-pair object whose key only repeats the attribute's name ("Type", "Net Content") is its value."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{"):
            try:
                value = json.loads(stripped)
            except ValueError:
                return " ".join(value.split()) or None
        else:
            return " ".join(value.split()) or None
    if isinstance(value, dict):
        if len(value) == 1:
            (key, only), = value.items()
            if isinstance(only, str) and (key in ("Type", "Brand") or key.lower() in label.lower()) and _text(only):
                return _text(only)
        bits = [f"{k}: {v}" for k, v in value.items() if _text(str(v))]
        return "; ".join(bits) or None
    if isinstance(value, list):
        return "; ".join(t for t in (_attr_text(v) for v in value) if t) or None
    return None


def page_content(product: dict) -> dict[str, str]:
    """The page's own prose and facts beyond the label: marketing text, feature bullets and the
    other catalogue attributes (servings per container, manufacturer, storage, claims)."""
    ext = product.get("attributes_ext")
    if not isinstance(ext, dict):
        return {}
    sections: dict[str, str] = {}
    marketing = ext.get("product_marketing")
    if isinstance(marketing, dict) and isinstance(marketing.get("value"), str) and marketing["value"].strip():
        sections["Marketing"] = marketing["value"].strip()
    features = ext.get("features")
    if isinstance(features, dict) and isinstance(features.get("value"), list):
        bullets = [f"- {t}" for t in (_text(f) for f in features["value"]) if t]
        if bullets:
            sections["Features"] = "\n".join(bullets)
    facts = []
    for key, attr in ext.items():
        if key in _ATTR_SKIP or key in ("product_marketing", "features") or not isinstance(attr, dict):
            continue
        if attr.get("type") == "boolean":
            continue  # the same claims are in Lifestyle
        label = _text(attr.get("displayName")) or key
        text = _attr_text(attr.get("value"), label)
        if text:
            facts.append(f"- **{label}:** {text}")
    if facts:
        sections["Product details"] = "\n".join(facts)
    return sections


class PageError(Exception):
    """The product page was read but is not a usable product."""


def _label(product: dict, banner: Banner, code: SiteCode):
    """(record or None, allergens, ingredients, unreadable): a full label only when the page has one.
    A label that is there but will not parse is reported as unreadable, with the rest of the page kept."""
    label = banner.label
    ingredients = _text(product.get("ingredients"))
    panel = reader._nutrition_panel(product, label)
    if not ingredients and not panel:
        return None, reader._allergens(product, None), None, None
    sku = (product.get("sku") or "").strip()
    # A UPC's record keeps the site's own SKU as its GTIN-14 (a store code's has none); what the SKU is
    # (``code.note``) is said by the page.
    given = Barcode(code.upc or "", sku)
    try:
        record = reader.record_from_product(product, banner.key, given)
    except SourceError as exc:
        return None, reader._allergens(product, None), ingredients, str(exc)
    # The reader's price note is wrong here: the price is printed beside the label.
    record = replace(record, notes=[n for n in record.notes if not n.startswith("Price is per store")])
    return record, None, None, None


def render_product_page(banner: Banner, target: Target, url: str, html: str) -> str:
    """Markdown for a banner product page. Raises SourceError for an unreadable page and PageError for a miss."""
    state = reader.extract_state(html, banner.label)
    product = reader.product_from_state(state, banner.label)
    stores = state.get("stores") if isinstance(state.get("stores"), dict) else {}
    details = stores.get("activeStoreDetails")
    where = _store_line(details, target.store_id, banner)
    # Dates are the store's calendar days: its own time zone when the page names it, else the banner's.
    tz = (_text(details.get("timeZone")) if isinstance(details, dict) else None) or banner.tz
    if product is None:
        raise PageError(f"{banner.label} has no product {target.sku} at {where}")
    sku = str(product.get("sku") or "").strip()
    if sku != target.sku:
        raise SourceError(f"{banner.label} page answered for SKU {sku!r}, not the requested {target.sku}")

    code = reader.sku_code(sku, product.get("brand"))
    record, allergens, ingredients, unreadable = _label(product, banner, code)
    if record is None:
        ingredients = _text(product.get("ingredients"))
    notes: list[str] = []
    served = _text(details.get("retailerStoreId")) if isinstance(details, dict) else None
    if target.rsid and served and served != target.rsid:
        notes.append(f"The URL names store {target.rsid} but the page answered for store {served}; the price is that store's.")
    if not target.rsid:
        notes.append(f"No store in the URL: {banner.label} assigned this one.")

    price, was, unit = _text(product.get("price")), _text(product.get("wasPrice")), _text(product.get("unitPrice"))
    if was and was == price:
        was = None  # the site fills wasPrice with the price on an item that is not on sale
    tpr = product.get("tprInfo") if isinstance(product.get("tprInfo"), dict) else None
    if product.get("priceSource") in ("tpr", "promotion") and tpr and tpr.get("effectiveUntil"):
        # on a promotion too: one unit then costs the sale price, shown below
        start = _day(tpr.get("effectiveFrom"), tz)
        span = f"from {start} " if start else ""
        notes.append(f"Sale price (temporary price reduction) {span}to {_day(tpr['effectiveUntil'], tz)} ({tz}).")
    if _on_promotion(product):
        # The price is the promotion's, which needs its conditions: one unit costs the regular (or sale) price.
        price, was, unit, note, single = _promotion_prices(product, price, was, unit, tz)
        notes.append(note + ".")
        if single:
            notes.append("Price above is for a single unit.")
    sell_by = _sold_by(product)
    if sell_by:
        notes.append(f"Sold by: {sell_by}.")
    notes += _promotion_notes(product)
    available = product.get("available")
    offer = Offer(
        price=price, was_price=was, unit_price=unit, store=where, currency=banner.currency, notes=notes,
        availability={True: "Available", False: "Not available"}.get(available),
    )

    extra: dict[str, str] = {}
    if code.note and record is not None:
        record = replace(record, notes=[*record.notes, code.note])  # one Notes section, the label's
    elif code.note:
        extra["Notes"] = f"- {code.note}"
    extra.update(page_content(product))
    categories = [c for c in product.get("categories") or [] if isinstance(c, dict)]
    crumb = max((_text(c.get("categoryBreadcrumb")) or "" for c in categories), key=len, default="")
    info = {"SKU": sku}
    brand = _brand(product, code)
    if brand is None and (site_brand := _text(product.get("brand"))):
        info["Brand field"] = f'"{site_brand}", {NO_MAKER}'
        if record is not None:
            record = replace(record, brand=None)
    if crumb:
        info["Category"] = " > ".join(p for p in crumb.split("/") if p)
    upc = code.upc
    return render_product(
        record,
        url=url,
        name=_text(product.get("name")),
        brand=brand,
        size=_size(product.get("unitOfSize") or product.get("unitsOfSize"), product.get("unitOfPrice"), _text(product.get("name"))),
        upc=upc,
        ingredients=ingredients,
        allergens=allergens,
        offer=offer,
        description=_text(product.get("description")),
        details=info,
        extra_sections=extra or None,
        source=banner.label,
        label_unreadable=unreadable,
    )


async def read_product(target: Target, url: str, *, deadline: float, browser_solver) -> dict:
    banner = target.banner
    page_url = f"{banner.origin}{target.prefix}/product/x-id-{target.sku}"
    status, body = await _get(
        "page", banner, page_url, f"{banner.label} product page", deadline=deadline,
        browser_solver=browser_solver,
    )
    if status == 404:
        return {"error": f"{banner.label} has no product page at {url} (HTTP 404)"}
    if status != 200:
        return {"error": f"{banner.label} product page answered HTTP {status}"}
    try:
        return {"content": render_product_page(banner, target, url, body)}
    except PageError as exc:
        return {"error": str(exc)}


# ---------------------------------------------------------------- listings


def _tpr_note(item: dict, tz: str) -> str | None:
    entries = item.get("tprPrice")
    active = next((e for e in entries if isinstance(e, dict) and e.get("active")), None) if isinstance(entries, list) else None
    if active is None or item.get("priceSource") == "regular":
        return None
    until = _day(active.get("effectiveUntil"), tz)
    return "Sale price" + (f" until {until} ({tz})" if until else "")


def listing_row(banner: Banner, target: Target, item: dict) -> ListingRow:
    sku = _text(item.get("sku")) or _text(item.get("productId"))
    name = _text(item.get("name")) or "-"
    code = reader.sku_code(sku, item.get("brand")) if sku else SiteCode(None, None, None)
    price, was, unit = _text(item.get("price")), _text(item.get("wasPrice")), _text(item.get("pricePerUnit"))
    if was and was == price:
        was = None  # not on sale
    notes = [_tpr_note(item, banner.tz)]
    if _on_promotion(item):
        # price is the promotion's, which has conditions: the row shows the single-unit price and its unit price.
        price, was, unit, note, _single = _promotion_prices(item, price, was, unit, banner.tz)
        notes.append(note)
    notes.append(code.note)
    notes = [n.rstrip(".") for n in notes if n]
    sell_by = _sold_by(item)
    if sell_by:
        notes.append(f"Sold by: {sell_by}")
    notes += [n.rstrip(".") for n in _promotion_notes(item)]
    return ListingRow(
        name=name,
        url=f"{banner.origin}{target.prefix}/product/{_slug(name)}-id-{sku}" if sku else None,
        price=price,
        was_price=was,
        unit_price=unit,
        size=_size(item.get("unitOfSize"), item.get("unitOfPrice"), name),
        brand=_brand(item, code),
        upc=code.upc,
        availability={True: "Available", False: "Not available"}.get(item.get("available")),
        sponsored=bool(item.get("adId")),
        notes=notes,
        # ShopRite's search also matches the description: the listing's query-word check reads it too
        query_text=_text(item.get("description")) if target.kind == "search" and banner.search_count_exact else None,
    )


def _gateway_url(target: Target) -> str:
    banner = target.banner
    pairs = []
    if target.kind == "search":
        pairs.append(("q", target.query))
    pairs += [("take", str(target.take)), ("skip", str(target.skip)), ("sort", target.sort)]
    pairs += [("f", f) for f in target.filters]
    if target.promotions:
        pairs.append(("fpromotions", "True"))
    qs = "&".join(f"{k}={quote_plus(v)}" for k, v in pairs)
    if target.kind == "category":
        return f"{banner.gateway}/stores/{target.store_id}/categories/{target.category_id}/search?{qs}"
    return f"{banner.gateway}/stores/{target.store_id}/search?{qs}"


def _next_url(target: Target, skip: int) -> str:
    banner = target.banner
    path = f"{target.prefix}{target.path}" if target.kind == "category" else f"{target.prefix}/results"
    pairs = []
    if target.kind == "search":
        pairs.append(("q", target.query))
    if target.sort != "relevance":
        pairs.append(("sort", target.sort))
    pairs += [("f", f) for f in target.filters]
    if target.promotions:
        pairs.append(("fpromotions", "True"))
    if target.take != MAX_TAKE:
        pairs.append(("take", str(target.take)))
    pairs.append(("skip", str(skip)))
    return f"{banner.origin}{path}?" + "&".join(f"{k}={quote(v, safe='')}" for k, v in pairs)


def _gateway_error(banner: Banner, target: Target, status: int, body: str) -> str:
    detail = " ".join(body.split())[:200]
    if status == 404:
        return (f"{banner.label}'s gateway does not know store {target.store_id} (HTTP 404"
                + (f": {detail}" if detail else "") + ")")
    return f"{banner.label}'s gateway answered HTTP {status}" + (f": {detail}" if detail else "")


def _loose_search_note(banner: Banner, total: int) -> str:
    """The gateway has no fallback flag, suggestions or strong-match count (2026-12-07): every query,
    a nonsense one too, answers a total of about 240-260 and the site prints that as its count."""
    return (
        f"{banner.label} says {total} results for this search, as its own page does: its search returns about "
        "250 products for any query, strong matches first."
    )


_store_names: dict[tuple[str, str], str] = {}


async def _listing_store(target: Target, *, deadline: float, browser_solver) -> str:
    """The store line for a listing. A gateway answer names no store, so a banner that wants it named
    reads the name from the store's own page, once per store; if that fails the id alone is given."""
    banner = target.banner
    fallback = _store_line(None, target.store_id, banner)
    if not banner.store_name_from_page or target.store_id == banner.store_id:
        return fallback
    key = (banner.key, target.store_id)
    if key in _store_names:
        return _store_names[key]
    try:
        status, body = await _get(
            "page", banner, f"{banner.origin}{target.prefix}", f"{banner.label} store page",
            deadline=deadline, browser_solver=browser_solver,
        )
        if status == 200:
            details = reader.extract_state(body, banner.label).get("stores", {}).get("activeStoreDetails")
            served = _text(details.get("retailerStoreId")) if isinstance(details, dict) else None
            if served == target.store_id:
                _store_names[key] = line = _store_line(details, target.store_id, banner)
                return line
    except (SourceError, AttributeError):
        pass
    return f"{fallback} (the store's name could not be read)"


def render_listing_page(banner: Banner, target: Target, data: dict, where: str | None = None) -> str:
    items = data["items"]
    total = data["total"]
    take, skip = target.take, target.skip
    category = target.kind == "category"
    name = _text(data.get("categoryName")) if category else None
    title = f"{banner.label}: {name or 'category ' + str(target.category_id)}" if category else (
        f'{banner.label} search: "{target.query}"'
    )
    next_skip = skip + take
    reachable = min(total, MAX_REACH)
    has_next = next_skip < reachable and next_skip + take <= MAX_REACH
    unreachable = None
    if total > MAX_REACH or (next_skip < total and not has_next):
        unreachable = f"the gateway pages only to row {MAX_REACH} (skip + take must stay under {MAX_REACH + 1})"
    where = where or _store_line(None, target.store_id, banner)
    notes = [
        f"Prices are for {where}"
        + (" (named by the URL's rsid)" if target.rsid else f", the store {banner.label} assigns when none is selected")
        + "; prices, sales and stock differ by store.",
        "Rows come from the call the page itself makes for its later pages (the page draws only its first 30). "
        "A sale row shows its sale price with the regular price under Was. A promotion row (2 for $7, buy 3 or "
        "more) shows the single-unit price with that unit's own unit price, and gives the promotion's price and "
        "conditions in Notes. Fetch a "
        "row's link for the label.",
        f"{take} rows per page; the next-page link pages with `skip`, the gateway's own parameter. "
        f"Sorted by {target.sort}"
        + ("; on promotion only" if target.promotions else "")
        + (f"; filters: {', '.join(target.filters)}" if target.filters else "") + ".",
    ]
    if not category and not banner.search_count_exact and not (target.filters or target.promotions):
        # an unfiltered search only: a filter narrows those results (Brand:Nobody counted 0, 2026-12-09)
        notes.append(_loose_search_note(banner, total))
    sponsored = sum(1 for i in items if isinstance(i, dict) and i.get("adId"))
    if sponsored and skip == 0:
        # "cheerios" at take=10 counted 40 here and 38 on later pages beside 4 sponsored rows (2026-12-07); a
        # category at take=100 counted 1567 and 1561 beside 6 (2026-12-09).
        notes.append(
            f"On this first page the gateway's count ({total}) includes sponsored placements; later pages count "
            f"only the ordinary matches, up to {sponsored} fewer."
        )
    if sponsored:
        # At take=10 they took page slots (8 ordinary rows, then page 2 from row 11; 2026-12-07); at take=100
        # they came on top (100 ordinary rows, then page 2 from row 101; 2026-12-09). Say which this page did.
        ordinary = sum(1 for i in items if isinstance(i, dict) and not i.get("adId"))
        if ordinary < take and next_skip < total - sponsored:  # short although ordinary rows follow
            first, last = skip + ordinary + 1, skip + take
            gap = f"number {first} is" if first == last else f"numbers {first}-{last} are"
            slots = (f"Sponsored placements fill page slots here: this page has {ordinary} numbered rows for its "
                     f"{take} slots, so {gap} skipped.")
        else:
            slots = f"The sponsored placements are marked and not numbered, beside this page's {ordinary} numbered rows."
        notes.append(
            slots + " A sponsored product can also appear in the ordinary rows of the page that holds its natural "
            "place, and one found nowhere else is a real match shown only as sponsored."
        )
    if total == 0:
        notes.append(f"{banner.label} finds no products here" + (" for these filters" if target.filters or target.promotions else "") + ".")
    records = [item for item in items if isinstance(item, dict)]
    rows = [listing_row(banner, target, item) for item in records]
    if any(row.brand is None and _text(item.get("brand")) for row, item in zip(rows, records)):
        notes.append("A row with a PLU or the store's own item code shows no brand: its brand field is the start of "
                     "the item's name, which on bulk and produce items names no maker.")
    listing = Listing(
        title=title,
        kind=target.kind,  # type: ignore[arg-type]
        source=f"{banner.label} (storefront gateway, {banner.gateway.split('/')[2]})",
        store=where,
        rows=rows,
        total=total,
        page=skip // take + 1 if skip % take == 0 else None,  # rows from the site's 30-row page N are no page of ours
        page_size=take,
        first_row=skip + 1,
        next_url=_next_url(target, next_skip) if has_next else None,
        notes=notes,
        unreachable_reason=unreachable,
        query=None if category else target.query,
        query_count_exact=banner.search_count_exact,  # ShopRite's search filters: a nonsense query counts 0
        query_fields=("description",) if banner.search_count_exact else (),
    )
    return render_listing(listing)


async def read_listing(target: Target, url: str, *, deadline: float, browser_solver) -> dict:
    banner = target.banner
    if target.skip + target.take > MAX_REACH:
        return {"error": f"skip + take is {target.skip + target.take}; {banner.label}'s gateway serves rows only up to {MAX_REACH}"}
    what = "category" if target.kind == "category" else "search"
    status, body = await _get(
        "gateway", banner, _gateway_url(target), f"{banner.label} {what} listing",
        deadline=deadline, browser_solver=browser_solver,
        # the headers the site's own gateway calls send; without the mode, promotion prices are missing
        headers={"X-Shopping-Mode": PICKUP_MODE, "X-Site-Host": banner.origin},
    )
    if status != 200:
        return {"error": _gateway_error(banner, target, status, body)}
    try:
        data = json.loads(body)
    except ValueError:
        return {"error": f"{banner.label}'s gateway answered HTTP 200 with something that is not JSON"}
    total = data.get("total") if isinstance(data, dict) else None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(total, int) or isinstance(total, bool) or not isinstance(items, list):
        return {"error": f"{banner.label}'s gateway answered without a product count or item list"}
    store = _store_line(None, target.store_id, banner)
    if total == 0 and target.kind == "category" and not target.filters and not target.promotions:
        return {"error": (
            f"{banner.label} lists no products for category {target.category_id} at {store}. "
            "An id the site does not have answers 200 with nothing, so a wrong or retired category looks like this; "
            "take the id from a category link on the site"
        )}
    if total > 0 and not items:
        if target.skip >= total:
            return {"error": f"{banner.label} counts {total} products but skip={target.skip} is past the last one"}
        return {"error": f"{banner.label} counts {total} products at {store} but returned none for skip={target.skip}"}
    where = await _listing_store(target, deadline=deadline, browser_solver=browser_solver)
    return {"content": render_listing_page(banner, target, data, where)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.problem:
        return {"error": target.problem}
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "product":
            result = await read_product(target, url, deadline=deadline, browser_solver=browser_solver)
        else:
            result = await read_listing(target, url, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"mercatus {target.banner.key} {target.kind}: {exc}")
        result = {"error": str(exc)}
    host = (urlsplit(url).hostname or "").lower()
    if host not in (target.banner.host, target.banner.host.removeprefix("www.")):
        # An alias host (pricesmartfoods.ca) is read on the banner's own: an answer or an error is that site's.
        said = f"{host} redirects to {target.banner.host}; that site was read."
        result = ({"content": f"{said}\n\n{result['content']}"} if "content" in result
                  else {"error": f"{said} {result['error']}"})
    return result


register(SiteHandler("mercatus", frozenset(_BY_HOST), matches, handle))
