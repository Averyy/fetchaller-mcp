"""The Sobeys-platform banners: Sobeys, Safeway, Thrifty Foods, FreshCo, Foodland and IGA.

All six sites are one Next.js app over one catalogue, the ``dxp_product_en``
Algolia index (one record per store, ``objectID`` ``<articleNumber>_EA_<storeId>``).

- **Product** ``/products/<slug>``: the page embeds the store's full Algolia hit
  (label included) in its RSC payload, next to a schema.org Product with the
  description and breadcrumb. One GET, nothing else.
- **Category** ``/products/category/<A>[/<B>[/<C>]]`` (``__`` is a space) and
  **search** ``/?query=<q>[&tab=products]``: the pages draw their results
  client-side from Algolia, so they are read from Algolia with the site's own
  filters, for the one store the site assigns when none is selected.

Each banner ships its own public search-only key (Sobeys, Safeway, Thrifty,
FreshCo, Foodland share app ACSYSHF8AU; IGA has its own app); a key answers only
its banner's Origin. A site assigns a default store with none selected, named in
every output. Keys and default stores were read from each site's own requests on
2026-12-07 and may rotate.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass, replace
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

from ... import ratelimit
from .._base import SourceError, log, province_zone, store_date
from ..algolia import IGA, INDEX, SOBEYS, AlgoliaSource, hit_upcs, record_from_hit, search_page
from ..label import allergen_statement, clean_ingredients, number
from ..listing import Listing, ListingRow, render_listing
from ..models import fmt_number
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import Barcode, SiteCode, site_code
from ._http import Transport

PAGE_TIMEOUT = 30
MAX_PAGE_SIZE = 6 * 1024 * 1024  # product pages are ~0.6 MB
HITS_PER_PAGE = 100  # the largest page size the sites' own selector offers
_ALGOLIA_APP = "ACSYSHF8AU"


@dataclass(frozen=True)
class Banner:
    key: str
    label: str
    host: str
    source: AlgoliaSource
    store_id: str  # the store the site assigns with none selected
    store_name: str
    region: str
    page_limiter: ratelimit.DomainRateLimiter

    @property
    def origin(self) -> str:
        return f"https://{self.host}"

    @property
    def store(self) -> str:
        return f"{self.store_name}, {self.region} (store {self.store_id})"

    @property
    def tz(self) -> str:
        return region_tz(self.region)


def _source(key: str, label: str, host: str, api_key: str) -> AlgoliaSource:
    return AlgoliaSource(
        key, label, label, f"https://{host}", _ALGOLIA_APP, api_key, ratelimit.sobeys_algolia_limiter
    )


BANNERS: dict[str, Banner] = {
    b.key: b
    for b in (
        Banner("sobeys", "Sobeys", "www.sobeys.com", SOBEYS, "0320", "Sobeys Torbay Road, St. John's", "NL",
               ratelimit.sobeys_site_limiter),
        Banner("safeway", "Safeway", "www.safeway.ca",
               _source("safeway", "Safeway", "www.safeway.ca", "626ed0e489d96920499cef24b4dd25d6"),
               "4905", "Safeway Westview Mall", "BC", ratelimit.safeway_site_limiter),
        Banner("thrifty", "Thrifty Foods", "www.thriftyfoods.com",
               _source("thrifty", "Thrifty Foods", "www.thriftyfoods.com", "34c3bac5247a585729ec577158f421d0"),
               "9467", "Thrifty Foods Campbell River", "BC", ratelimit.thrifty_site_limiter),
        Banner("freshco", "FreshCo", "www.freshco.com",
               _source("freshco", "FreshCo", "www.freshco.com", "425f09dfeda73e59bc3630b634257242"),
               "9679", "FreshCo Gerrard & Victoria", "ON", ratelimit.freshco_site_limiter),
        Banner("foodland", "Foodland", "www.foodland.ca",
               _source("foodland", "Foodland", "www.foodland.ca", "5a6b5490ad28db1a1e1a0821a21c30bd"),
               "3299", "Foodland Capreol", "ON", ratelimit.foodland_site_limiter),
        Banner("iga", "IGA", "www.iga.ca", IGA, "8253", "IGA Sobeys Capital inc. (Westmount)", "QC",
               ratelimit.iga_site_limiter),
    )
}
_BY_HOST = {b.host: b for b in BANNERS.values()} | {b.host.removeprefix("www."): b for b in BANNERS.values()}

_PRODUCT_PATH = re.compile(r"^/products/(?!category(?:/|$))([^/]+)/?$")
_CATEGORY_PATH = re.compile(r"^/products/category/(.+?)/?$")
# IGA is bilingual: /fr/produits/<french-slug>, /fr/produits/categorie/... and /fr/?query=...
_FR_PRODUCT_PATH = re.compile(r"^/fr/produits/(?!categorie(?:/|$))([^/]+)/?$")
_FR_CATEGORY_PATH = re.compile(r"^/fr/produits/categorie(?:/|$)")


@dataclass(frozen=True)
class Target:
    banner: Banner
    kind: str  # "product" | "category" | "search" | "fr_product" | "fr_unserved"
    slug: str | None = None
    categories: tuple[str, ...] = ()
    query: str | None = None
    page: str | None = None  # the raw page= parameter, validated by the handler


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
    qs = parse_qs(parts.query, keep_blank_values=True)
    page = (qs.get("page") or [None])[0]
    path = parts.path or "/"
    if match := _PRODUCT_PATH.match(path):
        return Target(banner, "product", slug=match.group(1))
    if banner.key == "iga":
        if match := _FR_PRODUCT_PATH.match(path):
            return Target(banner, "fr_product", slug=match.group(1))
        french_search = path in ("/fr", "/fr/") and (qs.get("query") or [""])[0].strip()
        if _FR_CATEGORY_PATH.match(path) or french_search:
            return Target(banner, "fr_unserved", query=" ".join(((qs.get("query") or [""])[0]).split()) or None)
    if match := _CATEGORY_PATH.match(path):
        names = []
        for raw in match.group(1).split("/"):
            name = " ".join(html_lib.unescape(unquote(raw)).replace("__", " ").split())
            if not name:
                return None
            names.append(name)
        return Target(banner, "category", categories=tuple(names), page=page) if len(names) <= 3 else None
    if path == "/":
        query = " ".join(((qs.get("query") or [""])[0]).split())
        tab = (qs.get("tab") or ["products"])[0]
        if query and tab == "products":
            return Target(banner, "search", query=query, page=page)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- price and label


_UNITS = {"G": "g", "KG": "kg", "ML": "mL", "L": "L", "EA": "each"}
_GC = re.compile(r"(\d+(?:\.\d+)?)\s*GC\b")
# Next's RSC references: "$undefined" and a prefix letter (or "@") plus hex ("$L7c", "$@3"). A bare
# "$5" or "$1" is text ("$1 off"), never a reference.
_REF = re.compile(r"\$(?:undefined|[A-Z@][0-9a-f]+(?::[\w:]+)?)")


def _text(value) -> str | None:
    """A string field, or None for blank, a non-string or an unresolved RSC reference."""
    if not isinstance(value, str) or _REF.fullmatch(value):
        return None
    return " ".join(value.split()) or None


def _promo_text(value) -> str | None:
    """Promotion text: only "$undefined" is a reference here, so a short "$1" survives."""
    if not isinstance(value, str) or value == "$undefined":
        return None
    return " ".join(value.split()) or None


def _money(value) -> str | None:
    amount = number(value)
    return f"${amount:,.2f}" if amount is not None and amount > 0 else None


# A promotion's dates are instants (epoch seconds); a price is the store's, so its dates are the store's days.
def region_tz(region: str | None) -> str:
    return province_zone(region, "UTC")


def _date(epoch, tz: str = "UTC") -> str:
    seconds = number(epoch)
    return (store_date(seconds, tz) or "?") if seconds is not None else "?"


def _condition_quantity(promo: dict) -> float:
    """The units a promotion needs ("QTY" condition); 1 when it states none."""
    best = 1.0
    for cond in promo.get("promotionCondition") or []:
        if not isinstance(cond, dict) or str(cond.get("conditionShortDesc") or "").upper() != "QTY":
            continue
        values = cond.get("value1Value20")
        first = values[0] if isinstance(values, list) and values and isinstance(values[0], dict) else {}
        qty = number(first.get("value_1"))
        if qty is not None and qty > best:
            best = qty
    return best


def _reward_value(reward_type, value: float | None, source) -> float | None:
    """A reward's value in the unit the site's own code reads it in. Source "CMA" stores
    cents (amount off, price) or whole percent, which the site divides by 100; any other
    source stores dollars, or a fraction for a percent (the site multiplies it by 100)."""
    if value is None:
        return None
    cma = source == "CMA"
    if reward_type in (1, 3, 4, 5):
        return value / 100 if cma else value
    if reward_type == 2:
        return value if cma else value * 100
    return value


def _other_promotion(
    reward: dict, promo: dict, value: float | None, open_to_all: bool, end, source=None, tz: str = "UTC"
) -> str:
    """A note for a reward that is not read as the price, with the site's own words and its end date."""
    rtype = reward.get("rewardType")
    code = _promo_text(reward.get("rewardShortDesc")) or f"reward type {rtype}"
    amount = _reward_value(rtype, value, source)
    if amount is None:
        shown = code
    elif rtype == 2:
        shown = f"{fmt_number(round(amount, 2))}% off"
    elif rtype == 1:
        shown = f"${amount:,.2f} off"
    elif rtype == 3:
        shown = f"${amount:,.2f} off per unit of weight"
    elif rtype in (4, 5):
        shown = f"{code}: ${amount:,.2f}"
    else:
        shown = f"{code}: {fmt_number(value)}"
    desc = _promo_text(promo.get("promotionDescription"))
    tail = (f" [{desc}]" if desc else "") + (f" (ends {_date(end, tz)})" if end is not None else "")
    return f"Promotion ({'members only' if not open_to_all else 'not read as a price'}): {shown}{tail}"


def pricing(hit: dict, now: float, *, tz: str = "UTC") -> tuple[str | None, str | None, list[str]]:
    """(price, was, notes). ``price`` is the regular shelf price unless a current
    non-member "Customer Price" promotion (reward type 4) for one unit sets a lower one,
    in which case the regular price is ``was``. A multi-unit offer ("2 for $7.00") is
    a note, never a per-item price; any other current reward is named in the notes."""
    regular = number(hit.get("price"))
    regular = regular if regular is not None and regular > 0 else None
    sales: list[tuple[float, float | None]] = []
    notes: list[str] = []
    for promo in hit.get("promotions") or []:
        if not isinstance(promo, dict) or promo.get("promotionComplianceFlag") is False:
            continue
        start, end = number(promo.get("startDate")), number(promo.get("endDate"))
        if (start is not None and now < start) or (end is not None and now > end):
            continue
        qty = _condition_quantity(promo)
        for reward in promo.get("promotionReward") or []:
            if not isinstance(reward, dict):
                continue
            values = reward.get("value1Value20")
            first = values[0] if isinstance(values, list) and values and isinstance(values[0], dict) else {}
            source = promo.get("source")
            value = number(first.get("value_1"))
            members = reward.get("membershipLevelText")
            open_to_all = not isinstance(members, str) or set(members) <= {"N"}
            price_value = _reward_value(4, value, source)
            if reward.get("rewardType") == 4 and price_value is not None and price_value > 0 and open_to_all:
                until = f" (ends {_date(end, tz)})" if end is not None else ""
                if qty > 1:
                    notes.append(f"Multi-buy: {fmt_number(qty)} for {_money(price_value)}{until}")
                    continue
                if regular is None or price_value < regular:
                    sales.append((price_value, end))
                    continue
                # A price for one unit at or above the shelf price is no sale (a meal-deal "PRICE" beside its FREE
                # ITEM, say): named like any other reward, never the price.
            notes.append(_other_promotion(reward, promo, value, open_to_all, end, source, tz))
    if not sales:
        return (_money(regular) if regular is not None else None), None, notes
    value, end = min(sales, key=lambda sale: sale[0])
    until = f" (ends {_date(end, tz)})" if end is not None else ""
    # A dearer sale that outlasts the one shown is what the price becomes next.
    later = [sale for sale in sales if sale[0] > value and sale[1] is not None and (end is not None and sale[1] > end)]
    follow = []
    if later:
        nxt = min(later, key=lambda sale: sale[0])
        follow = [f"Then {_money(nxt[0])} until {_date(nxt[1], tz)}"]
    return _money(value), (_money(regular) if regular is not None else None), [f"Sale price{until}"] + follow + notes


def _availability(hit: dict) -> str | None:
    stock = hit.get("inStock")
    return ("In stock" if stock else "Out of stock") if isinstance(stock, bool) else None


def _size(hit: dict) -> str | None:
    amount = number(hit.get("itemAmountValue"))
    unit = _text(hit.get("itemAmountUnit"))
    return f"{fmt_number(amount)} {_UNITS.get(unit.upper(), unit.lower())}" if amount and unit else None


def hit_codes(hit: dict) -> tuple[list[SiteCode], list[str]]:
    """(the hit's codes that are UPCs, each once; notes for every code that is not, or was changed). Sobeys
    files PLUs and in-store price/weight codes in the same field as the packers' barcodes."""
    upcs: list[SiteCode] = []
    notes: list[str] = []
    for raw in hit_upcs(hit):
        code = site_code(raw)
        if code.upc and all(c.gtin14 != code.gtin14 for c in upcs):
            upcs.append(code)
        if code.note:
            notes.append(code.note)
    return upcs, notes


# ---------------------------------------------------------------- product page


class PageError(Exception):
    """The page did not carry what a product page carries; the message says what it did."""


_PUSH = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)\s*</script>', re.S)
_LD = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S)
_ITEM = re.compile(r'"item":\{')


def _hit_province(hit: dict) -> str | None:
    """The province of the hit's own store, from its tax rows (one code, or None). The page's ``store`` object is
    not that store's: on 2026-12-10 sobeys.com paired store 9484's hit (taxes BC) with {"storeId":"0320",
    "storeRegion":"Newfoundland and Labrador"}, and IGA 8253's page (taxes QC) says the same region."""
    codes = {_text(t.get("provinceCode")) for t in hit.get("taxes") or [] if isinstance(t, dict)} - {None}
    return codes.pop().upper() if len(codes) == 1 else None


def _rsc_text(page_html: str) -> str:
    out = []
    for chunk in _PUSH.findall(page_html):
        try:
            out.append(json.loads(f'"{chunk}"'))
        except ValueError:
            continue
    return "".join(out)


def _decoded(slug: str) -> str:
    """A slug with its percent-encoding undone however many times it was applied: IGA's French redirect encodes an
    already-encoded slug again ("c%25C3%25A9" for "cé"), and the page it leads to is the product all the same."""
    for _ in range(3):
        once = unquote(slug)
        if once == slug:
            break
        slug = once
    return slug


def canonical_slug(slug: str) -> str:
    """The slug as the site addresses the page: encoded once."""
    return quote(_decoded(slug), safe="")


def _embedded_hit(rsc: str, slug: str) -> dict:
    """The page's own Algolia hit. Related-product rails carry other hits, so the one returned must be the
    page's slug."""
    seen: list[str] = []
    decoder = json.JSONDecoder()
    for match in _ITEM.finditer(rsc):
        try:
            hit, _ = decoder.raw_decode(rsc, match.end() - 1)
        except ValueError:
            continue
        if not isinstance(hit, dict) or "objectID" not in hit or "pageSlug" not in hit:
            continue
        found = _text(hit.get("pageSlug")) or ""
        if found.casefold() == _decoded(slug).casefold():
            return hit
        seen.append(found)
    if seen:
        raise PageError(f"the page embeds {', '.join(sorted(set(seen))[:3])}, not the requested product")
    raise PageError("the page carries no embedded product data (its format may have changed)")


def _product_ld(page_html: str) -> dict:
    for raw in _LD.findall(page_html):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Product":
            return data
    return {}


def _breadcrumb(ld: dict) -> str | None:
    crumbs = (ld.get("breadcrumb") or {}).get("itemListElement") if isinstance(ld.get("breadcrumb"), dict) else None
    names = [_text(c.get("name")) for c in crumbs if isinstance(c, dict)] if isinstance(crumbs, list) else []
    middle = [n for n in names[1:-1] if n]
    return " > ".join(middle) or None


def render_product_page(
    banner: Banner, url: str, page_html: str, slug: str, *, now: float, read_note: str | None = None
) -> str:
    """Markdown for a banner product page. Raises PageError when the page carries no product."""
    hit = _embedded_hit(_rsc_text(page_html), slug)
    ld = _product_ld(page_html)
    store_id = _text(hit.get("storeId")) or banner.store_id
    if store_id == banner.store_id:
        where, tz = banner.store, banner.tz
    else:  # the page's store is not the one this module knows by name
        region = _hit_province(hit)
        where = f"store {store_id}" + (f" ({region})" if region else "")
        tz = region_tz(region)
    price, was, notes = pricing(hit, now, tz=tz)
    uom = _text(hit.get("uom"))
    if uom and uom.upper() != "EA":
        notes.append(f"Priced per {uom}.")
    offer = Offer(price=price, was_price=was, store=where, availability=_availability(hit), notes=notes)

    info = hit.get("nutritionalInformation") if isinstance(hit.get("nutritionalInformation"), dict) else {}
    ingredients = clean_ingredients(info.get("ingredients"))
    serving = _text(info.get("servingSize"))
    allergens = allergen_statement(ingredients, _text(info.get("sobeysMayContain")))
    upcs, code_notes = hit_codes(hit)
    first = upcs[0] if upcs else None
    barcode = Barcode(first.upc, first.gtin14) if first else Barcode("", "")
    record = None
    label_notes: list[str] = list(code_notes)
    if serving:
        # Only the codes that are UPCs reach the record (its several-UPCs note lists what it is given).
        record = record_from_hit({**hit, "upc": ",".join(c.upc for c in upcs)}, banner.source, barcode,
                                 price_note=False)
        record = replace(record, fetched_via=f"{banner.label} product page (embedded product data)")
    elif info:
        # No serving size: the nutrient fields are the site's placeholders (zeros), not a label.
        label_notes.append(
            "The site's label fields carry no serving size; the nutrient values it holds are placeholders "
            "and are not shown."
        )

    details = {}
    if not barcode.code:
        details["UPC"] = "-"
    if record is None and len(upcs) > 1:  # with a label, record_from_hit carries the same note
        label_notes.append(f"{banner.label} files this item under several UPCs: {', '.join(c.upc for c in upcs)}.")
    if read_note:
        label_notes.append(read_note)
    details["Article number"] = _text(hit.get("articleNumber")) or "-"
    details["Country of origin"] = _text(hit.get("countryOfOrigin")) or "-"
    if storage := _text(hit.get("storageInstructions")):
        details["Storage"] = _GC.sub(r"\1 °C", storage)  # SAP's unit code for degrees Celsius
    if crumb := _breadcrumb(ld):
        details["Category"] = crumb
    description = _text(hit.get("description")) or _text(ld.get("description"))
    return render_product(
        record,
        url=url,
        name=_text(hit.get("name")) or _text(ld.get("name")),
        brand=_text(hit.get("brand")),
        size=_size(hit),
        upc=barcode.code or None,
        ingredients=None if record else ingredients,
        allergens=None if record else allergens,
        offer=offer,
        description=description,
        details=details,
        extra_sections={"Notes": "\n".join(f"- {n}" for n in label_notes)} if label_notes else None,
        source=banner.label,
    )


# ---------------------------------------------------------------- transport


def _transport(banner: Banner) -> Transport:
    return Transport(f"{banner.label} product page", banner.page_limiter, timeout=PAGE_TIMEOUT,
                     max_size=MAX_PAGE_SIZE, challenge_statuses=(403,))


TRANSPORTS: dict[str, Transport] = {key: _transport(banner) for key, banner in BANNERS.items()}


def _throwaway(banner: Banner) -> Transport:
    """IGA's French pages set a language cookie that makes every later English page of the same session
    redirect to French, so each is read on a transport of its own (same pace), closed after the read."""
    return _transport(banner)



async def _get_page(
    banner: Banner, url: str, *, deadline: float, browser_solver, fresh: bool = False
) -> tuple[int, str, str | None]:
    """(status, body, Location) of one paced GET; SourceError for a hold, timeout, challenge or wafer error."""
    transport = _throwaway(banner) if fresh else TRANSPORTS[banner.key]
    try:
        resp = await transport.request("GET", url, deadline=deadline, browser_solver=browser_solver,
                                       where=f"{banner.label} product page")
    finally:
        if fresh:
            await transport.close()
    location = next((v for k, v in (getattr(resp, "headers", None) or {}).items() if k.lower() == "location"), None)
    return resp.status_code, resp.text or "", location if isinstance(location, str) else None


_REDIRECTS = (301, 302, 303, 307, 308)


async def _read_page(banner: Banner, slug: str, url: str, *, deadline: float, browser_solver, now: float,
                     french: bool = False, read_note: str | None = None) -> dict:
    """One product page, English (/products/) or IGA French (/fr/produits/). A French page is read in a
    throwaway session: it sets a language cookie that makes every later English page of the same session
    redirect to French."""
    kind = "fr_product" if french else "product"
    prefix = f"{banner.origin}{'/fr/produits/' if french else '/products/'}"
    page_url = f"{prefix}{slug}"  # requested as given (a redirect's Location as the site wrote it, like a browser)
    shown = f"{prefix}{canonical_slug(slug)}"
    status, body, location = await _get_page(banner, page_url, deadline=deadline, browser_solver=browser_solver,
                                             fresh=french)
    if status in _REDIRECTS and read_note is None:
        # One hop, only onto another product page of the same banner and language, and said so.
        target = parse_url(urljoin(page_url, location)) if location else None
        if target is not None and target.kind == kind and target.banner is banner:
            note = f"{banner.label} redirected {shown} to {prefix}{canonical_slug(target.slug)}; that page is shown."
            return await _read_page(banner, target.slug, url, deadline=deadline, browser_solver=browser_solver,
                                    now=now, french=french, read_note=note)
    where = f", redirecting to {location}" if location and status in _REDIRECTS else ""
    if status == 404:
        return {"error": f"{banner.label} has no product page at {url} (HTTP 404)"}
    if status != 200:
        return {"error": f"{banner.label} product page answered HTTP {status}{where}"}
    try:
        content = render_product_page(banner, shown, body, slug, now=now, read_note=read_note)
    except PageError as exc:
        return {"error": f"{banner.label} product page read, but {exc}"}
    return {"content": content}


async def read_product(target: Target, url: str, *, deadline: float, browser_solver, now: float | None = None) -> dict:
    return await _read_page(target.banner, target.slug, url, deadline=deadline, browser_solver=browser_solver,
                            now=now if now is not None else time.time(), french=target.kind == "fr_product")


# ---------------------------------------------------------------- listings


_ATTRIBUTES = [
    "name", "brand", "price", "promotions", "pageSlug", "uom", "itemAmountValue", "itemAmountUnit",
    "upc", "articleNumber", "inStock", "storeId", "objectID", "isVisible",
]


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def listing_request(banner: Banner, target: Target, page: int) -> dict:
    filters = f"storeId:{banner.store_id} AND isVisible:true AND isMassOffers:false"
    request: dict = {
        "indexName": INDEX,
        "hitsPerPage": HITS_PER_PAGE,
        "page": page,
        "analytics": False,
        "clickAnalytics": False,
        "attributesToRetrieve": _ATTRIBUTES,
        "attributesToHighlight": [],
    }
    if target.kind == "category":
        level = len(target.categories) - 1
        filters += f" AND hierarchicalCategories.lvl0:{_quote(target.categories[0])}"
        request["facetFilters"] = [[f"hierarchicalCategories.lvl{level}:{' > '.join(target.categories)}"]]
    else:
        request["query"] = target.query
    request["filters"] = filters
    return request


def store_probe_request(banner: Banner) -> dict:
    """Every record of the banner's default store, counted and none returned."""
    return {
        "indexName": INDEX,
        "hitsPerPage": 0,
        "page": 0,
        "analytics": False,
        "clickAnalytics": False,
        "attributesToHighlight": [],
        "filters": f"storeId:{banner.store_id}",
    }


def with_page(url: str, page: int) -> str:
    """``url`` with fetchaller's own ``page`` parameter (1-based) set, every other parameter kept in order and
    the fragment dropped. Shared by the listing modules whose sites page by something else (Sobeys, Voila) or
    by ``page`` itself (Walmart.ca)."""
    parts = urlsplit(url)
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "page"]
    pairs.append(("page", str(page)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs, quote_via=quote), ""))


def listing_row(banner: Banner, hit: dict, now: float) -> ListingRow:
    price, was, notes = pricing(hit, now, tz=banner.tz)
    slug = _text(hit.get("pageSlug"))
    upcs, code_notes = hit_codes(hit)
    notes += code_notes
    uom = _text(hit.get("uom"))
    if uom and uom.upper() != "EA":
        notes.append(f"Priced per {uom}.")
    return ListingRow(
        name=_text(hit.get("name")) or "-",
        url=f"{banner.origin}/products/{quote(slug, safe='%')}" if slug else None,
        price=price,
        was_price=was,
        size=_size(hit),
        brand=_text(hit.get("brand")),
        upc=", ".join(c.upc for c in upcs) or None,
        availability=_availability(hit),
        notes=notes,
    )


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _flag_shared_links(rows: list[ListingRow]) -> list[ListingRow]:
    """Mark rows whose link another row on the page shares: the page behind it shows one product."""
    counts: dict[str, int] = {}
    for row in rows:
        if row.url:
            counts[row.url] = counts.get(row.url, 0) + 1
    for row in rows:
        if row.url and counts[row.url] > 1:
            row.notes.append(f"Link shared with {counts[row.url] - 1} other row(s) on this page; the page may show another UPC")
    return rows


def render_listing_page(banner: Banner, target: Target, url: str, result: dict, page: int, *, now: float) -> str:
    hits = result["hits"]
    total = _count(result.get("nbHits"))
    pages = _count(result.get("nbPages"))
    size = HITS_PER_PAGE
    if target.kind == "category":
        title = f"{banner.label}: {' > '.join(target.categories)}"
    else:
        title = f'{banner.label} search: "{target.query}"'
    # Algolia's own page count decides: an index can cap paging below nbHits (paginationLimitedTo).
    if pages is not None:
        has_next = page + 1 < pages
    else:
        has_next = total is not None and (page + 1) * size < total
    next_url = with_page(url, page + 2) if has_next else None
    unreachable = None
    if pages is not None and total is not None and pages * size < total:
        unreachable = f"Algolia pages through {pages * size} of the {total} products"
    notes = [
        f"Prices are for {banner.store}, the store {banner.label} assigns when none is selected; "
        "they and stock differ by store.",
        "Rows are in Algolia relevance order (the site's default sort). The rows carry no label: "
        "fetch a row's link for ingredients and Nutrition Facts. Different products can share one link "
        "(same page slug) and the page at a shared link shows only one of them, so compare a row's UPC "
        "with the UPC on the page.",
        f"{size} rows per page (a size the site offers); the page parameter in the next-page link is "
        "fetchaller's, the site ignores it.",
    ]
    if target.kind == "search" and total == 0:
        notes.append(f"{banner.label}'s catalogue holds no product matching this query at this store.")
    listing = Listing(
        title=title,
        kind=target.kind,  # type: ignore[arg-type]
        source=f"{banner.label} (Algolia index {INDEX}, app {banner.source.app_id})",
        store=banner.store,
        rows=_flag_shared_links([listing_row(banner, hit, now) for hit in hits]),
        total=total,
        page=page + 1,
        page_size=size,
        next_url=next_url,
        notes=notes,
        unreachable_reason=unreachable,
        query=target.query if target.kind == "search" else None,
    )
    return render_listing(listing)


async def read_listing(target: Target, url: str, *, deadline: float, now: float | None = None) -> dict:
    banner = target.banner
    if target.page is None:
        page = 0
    elif target.page.isdecimal() and int(target.page) >= 1:
        page = int(target.page) - 1
    else:
        return {"error": f"page={target.page!r} is not a page number; pages count from 1"}
    result = await search_page(banner.source, listing_request(banner, target, page), deadline=deadline)
    hits, total = result["hits"], result.get("nbHits")
    if not isinstance(total, int) or isinstance(total, bool):
        return {"error": f"{banner.label} search answered without a product count"}
    what = " > ".join(target.categories) if target.kind == "category" else target.query
    if total > 0 and not hits:
        pages = result.get("nbPages")
        if page > 0:
            return {"error": f"{banner.label} counts {total} products for {what!r} but page {page + 1} is empty "
                             f"(last page: {pages if isinstance(pages, int) else '?'})"}
        return {"error": f"{banner.label} counts {total} products for {what!r} at {banner.store} but returned none"}
    if total == 0:
        # Zero for a filtered query is only a result if the filter's store still has products.
        probe = await search_page(banner.source, store_probe_request(banner), deadline=deadline)
        if probe.get("nbHits") == 0:
            return {"error": (
                f"{banner.label}'s default store {banner.store} has no products in the index any more, so every "
                "listing there reads as empty; the banner's default store has changed and fetchaller's "
                "store id for it needs re-reading from the site"
            )}
    if total == 0 and target.kind == "category":
        return {"error": (
            f"{banner.label} lists no products for category {what!r} at {banner.store}. The category names "
            "must match the site's own (its category pages list them); an empty category is not a result"
        )}
    content = render_listing_page(banner, target, url, result, page, now=now if now is not None else time.time())
    return {"content": content}


# ---------------------------------------------------------------- entry point


def _french_listing_error(target: Target) -> str:
    banner = target.banner
    if target.query:
        english = f"{banner.origin}/?query={quote(target.query)}&tab=products"
        return (
            f"{banner.label}'s French search pages are not read (the French catalogue is not the English index "
            f"fetchaller queries). Fetch {english} for the English catalogue, or an English term."
        )
    return (
        f"{banner.label}'s French category pages are not read: their names are French and the index fetchaller "
        f"queries is English. Fetch the English category at {banner.origin}/products/category/<name>."
    )


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "fr_unserved":
            return {"error": _french_listing_error(target)}
        if target.kind in ("product", "fr_product"):
            return await read_product(target, url, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, url, deadline=deadline)
    except SourceError as exc:
        log(f"{target.banner.key} {target.kind}: {exc}")
        return {"error": str(exc)}


register(SiteHandler("sobeys", frozenset(_BY_HOST), matches, handle))
