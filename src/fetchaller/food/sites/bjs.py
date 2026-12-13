"""BJ's Wholesale Club (www.bjs.com): product pages, category and search listings, in USD.

Measured 2026-12-07. The site is Akamai-protected (``sec-if-cpt`` on its pages, a ``cpr_chlge`` 429
on api.bjs.com) and a client-rendered micro-frontend app. What each page type draws on:

- **Product** ``/product/<slug>/<19-digit id>/``: the page is server-rendered and carries the whole
  product as JSON in ``<script id="__CSR_DATA__">`` (``pageData.pdpData.productDetailsData``): name,
  manufacturer, UPC and ingredients (as descriptive attributes), specifications, long description, and
  the **standard price with no club selected**. Reading it needs the server's browser solver (plain
  wafer is challenged; 3-4 s cold). A missing product answers HTTP 404. The page's header block
  (``pageData.header.originalUrl``) is a different, stale page: the product is validated by
  ``pdpData.pathName`` instead. With ``?clubId=<4 digits>`` added (not a site URL parameter: this client's
  own), the club's price comes from ``GET api.bjs.com/digital/live/api/v1.0/product/price/10201`` in the
  same cleared session (the page's own call); it names the club.
- **Category** ``/category/<a>/<b>/...`` and **search** ``/search/<query>``: the pages draw their rows from
  Constructor (``ac.cnstrc.com``) with the public client key the site ships to every browser
  (``CNSTRC_API_KEY``): ``/browse/group_id/<a>%3E<b>%3E...`` and ``/search/<query>``. Constructor is not
  behind Akamai, so listings need no solver. Rows carry name, link, rating count, coupon text and the
  **minimum and maximum price across clubs**; a club's own price, sale price and stock come from the
  ``fmt_options[hidden_fields]=prices.<club>`` fields the site adds for its club (``?clubId=``).

Traps, each of which fails by rendering something plausible:

- Prices are per club. The site picks a club from the visitor's IP; fetchaller does not, so a price is
  "no club selected" (a product page's standard price, a listing's range) unless the URL has ``clubId``.
  The store line says which: a range is never called the standard price. Constructor gives a club's prices
  by number only, so a listing names the club number; a product page names the club (api.bjs.com's
  ``clubDetail.clubName``).
- A search that finds no keyword match still answers 20 rows: Constructor fills with its embeddings
  nearest items (a nonsense query answers toy cars). Rows with no ``matched_terms`` are those fills and
  are marked "Not a keyword match" (the site's own signal, beside the listing's query-word marks); the total
  counts them.
- Referer: the page's calls to Constructor and ``api.bjs.com`` are cross-origin, so they carry the site's origin.
- An unknown category group answers HTTP 200 with zero results: reported as an error.
- The nutrition panel (``#nutrition-information``) is empty in the served page and stays empty in a
  real browser for the packaged goods read here: no Nutrition Facts text is available, and that is said.
- The listing has no UPC; the product page has one.
- **Collections** (the nav's ``/search/?facet=collection_id:<id>``, such as ``grocery-deals``) are read from
  Constructor's ``/browse/collection_id/<id>``; an unknown id answers HTTP 404 (an error naming it). ``/deals/``
  and ``/brands/`` pages are client-rendered shells and are reported, never fetched.
- A product page's no-club price is BJ's standard price, which matched the *highest* club price on the two
  items compared; the across-club range comes from Constructor (a search by the product id), and the
  price line gives the range, or the one price when every club charges it.
- The ingredients attribute can hold a placeholder ("See Packaging for Complete Ingredient List"): that is
  no ingredients, said as such. "Allergen Risk(s)" is the allergens when the label text has no "Contains:".
- A weighed item (meat by the pack: the page's ``productUOM`` is ``LB``, Constructor's ``weighted_item`` ``Y``) is
  priced per lb, in the range, the club's price and listing rows alike, and its standard price is 0: shown as package
  prices they read as a 5 lb pack for $2.19 (Wellsley Farms chicken breasts, 2026-12-10).
"""

from __future__ import annotations

import html
import json
import re
import time
from urllib.parse import parse_qs, quote, unquote_plus, urlencode, urlsplit

from ... import ratelimit
from .. import upc as upc_mod
from .._base import SourceError, log
from ..label import allergen_statement
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ._http import Transport

HOSTS = ("www.bjs.com", "bjs.com")
ORIGIN = "https://www.bjs.com"
PRICE_API = "https://api.bjs.com/digital/live/api/v1.0/product/price/10201"
CONSTRUCTOR = "https://ac.cnstrc.com"
CONSTRUCTOR_KEY = "key_2i36vP8QTs3Ati4x"  # the public key the site's own pages send
MAX_PAGE_SIZE = 8 * 1024 * 1024  # a product page runs to ~2 MB
DEFAULT_PAGE_SIZE = 40  # the site's own
MAX_PAGE_SIZE_ROWS = 100
NO_CLUB = "no club selected: BJ's standard price (clubs price differently)"
NO_CLUB_RANGE = "no club selected: the lowest-highest price across BJ's clubs"
NO_CLUB_ONE = "no club selected: the one price every BJ's club charges (its lowest and highest across clubs agree)"
NO_CLUB_ROWS = "no club selected: each row's price is its lowest-highest across BJ's clubs (one figure where they agree)"

_PRODUCT = re.compile(r"^/product/(?P<slug>[^/]+)/(?P<id>\d{4,22})/?$")
_CATEGORY = re.compile(r"^/category/(?P<path>(?:[^/]+/)*[^/]+)/?$")
_SEARCH = re.compile(r"^/search/(?P<q>[^/]+)/?$")
_CG = re.compile(r"^/cg(?:/|$)")
_DEALS_BRANDS = re.compile(r"^/(?:deals|brands)(?:/|$)")
_COLLECTION_FACET = re.compile(r"^collection_id:(?P<id>[A-Za-z0-9_-]{1,80})$")
_CLUB = re.compile(r"^\d{4}$")


class PageError(Exception):
    """The page was read but is not a usable product."""


class Target:
    def __init__(self, kind: str, **fields):
        self.kind = kind
        self.path = ""
        self.slug = ""
        self.product_id = ""
        self.query = ""
        self.group_id = ""
        self.club: str | None = None
        self.page = 1
        self.size = DEFAULT_PAGE_SIZE
        self.problem: str | None = None
        self.__dict__.update(fields)


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    qs = parse_qs(parts.query, keep_blank_values=True)
    problem = None
    club = None
    if "clubId" in qs:
        value = qs["clubId"][0].strip()
        if _CLUB.match(value):
            club = value
        else:
            problem = f"clubId={qs['clubId'][0]!r} is not a 4-digit club number such as 0211"
    if match := _PRODUCT.match(path):
        return Target("product", path=path if path.endswith("/") else path + "/", slug=match.group("slug"),
                      product_id=match.group("id"), club=club, problem=problem)
    page, size = 1, DEFAULT_PAGE_SIZE
    for name, low, high in (("page", 1, 10000), ("pageSize", 1, MAX_PAGE_SIZE_ROWS)):
        if name in qs:
            raw = qs[name][0].strip()
            if not raw.isdecimal() or not low <= int(raw) <= high:
                problem = problem or f"{name}={qs[name][0]!r} is not a whole number from {low} to {high}"
            elif name == "page":
                page = int(raw)
            else:
                size = int(raw)
    if path.rstrip("/") == "/search" and "facet" in qs:
        facet = _COLLECTION_FACET.match(qs["facet"][0].strip())
        if facet is None:
            return Target("unserved", problem=(
                f"{ORIGIN}/search/ with facet {qs['facet'][0]!r} is not a listing this client reads; only "
                "facet=collection_id:<id> collections are. Use /category/<department>/... or /search/<query>."
            ))
        return Target("collection", group_id=facet.group("id"), club=club, page=page, size=size, problem=problem)
    if match := _SEARCH.match(path):
        query = " ".join(unquote_plus(match.group("q")).split())
        return Target("search", query=query, club=club, page=page, size=size, problem=problem)
    if match := _CATEGORY.match(path):
        segments = [s for s in match.group("path").split("/") if s]
        if segments and segments[-1].isdecimal():  # the site's `/category/.../<numeric id>` form
            segments.pop()
        if not segments:
            return None
        return Target("category", group_id=">".join(unquote_plus(s) for s in segments), club=club, page=page,
                      size=size, problem=problem)
    if _DEALS_BRANDS.match(path):
        return Target("unserved", problem=(
            f"{ORIGIN}{path} is a BJ's deals or brands page, drawn client-side with no listing this client reads. "
            f"Use a collection link (/search/?facet=collection_id:<id>, from the site's menu), "
            f"{ORIGIN}/category/<department>/... or {ORIGIN}/search/<query>."
        ))
    if _CG.match(path):
        return Target("unserved", problem=(
            f"{ORIGIN}{path} is a BJ's menu landing page, not a listing this client reads. Use its "
            f"{ORIGIN}/category/<department>/... listing page or {ORIGIN}/search/<query>."
        ))
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- transport


# www.bjs.com and api.bjs.com share one transport, so the price call carries the page's cookies; Constructor
# has its own, with no cookie of the site's and never a browser.
# api.bjs.com's 429 {"cpr_chlge":"true"} is Akamai's challenge, which wafer >= 0.8.0 flags as "akamai".
_SITE = Transport("BJ's", ratelimit.bjs_site_limiter, max_size=MAX_PAGE_SIZE)
_CONSTRUCTOR = Transport("BJ's listing", ratelimit.bjs_constructor_limiter, max_size=MAX_PAGE_SIZE)



# The site's API and Constructor are other origins: under the browser's default referrer policy the page's own
# calls to them carry only the site's origin as Referer.
SITE_REFERER = f"{ORIGIN}/"


async def _get(transport: Transport, url: str, where: str, *, deadline: float, browser_solver=None,
               headers: dict[str, str] | None = None, referer: str | None = None) -> tuple[int, str]:
    """(status, body) of one paced GET; redirects are answers, not followed. SourceError for a hold, a timeout,
    a challenge the solver did not clear or a wafer error. ``referer``: the page an API call is made from."""
    resp = await transport.request("GET", url, deadline=deadline, browser_solver=browser_solver, where=where,
                                   headers=headers, referer=referer)
    return resp.status_code, resp.text or ""


# ---------------------------------------------------------------- shared pieces


def _text(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def _money(value) -> str | None:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return None


def _price(value) -> str | None:
    """A price the page gives (a number, or the page's own "$23.99"); 0 is the page's "no price", never $0.00."""
    try:
        amount = float(str(value).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return _money(amount) if amount > 0 else None


def _barcode(value: str | None) -> tuple[str | None, str | None]:
    """(UPC, note) for the page's ``upc`` attribute, by the shared rule (a PLU, a store-assigned code or one
    failing its check digit is not a UPC)."""
    code = upc_mod.site_code(value)
    return code.upc, code.note


_BR = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)
_LI = re.compile(r"<\s*li[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def _plain(value) -> str | None:
    """The site's HTML description as text: breaks and list items kept, tags dropped."""
    if not isinstance(value, str):
        return None
    text = _LI.sub("\n- ", _BR.sub("\n", value))
    text = html.unescape(_TAG.sub("", text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return re.sub(r"\n\n(?=- )", "\n", "\n".join(out).strip()) or None


# ---------------------------------------------------------------- product


def _csr_data(page: str) -> dict:
    match = re.search(r'<script id="__CSR_DATA__"[^>]*>(.*?)</script>', page, re.DOTALL)
    if match is None:
        raise SourceError("BJ's returned a page without its product data (__CSR_DATA__ is missing)")
    try:
        data = json.loads(match.group(1))
    except ValueError:
        raise SourceError("BJ's returned malformed product data") from None
    return data if isinstance(data, dict) else {}


def _attributes(details: dict) -> dict[str, str]:
    """Descriptive attributes by name (the first value wins), in the page's order."""
    out: dict[str, str] = {}
    for attr in details.get("descriptiveAttributes") or []:
        if not isinstance(attr, dict) or not isinstance(attr.get("name"), str):
            continue
        values = [_text(v.get("value")) for v in attr.get("attributeValueDataBeans") or [] if isinstance(v, dict)]
        value = "; ".join(v for v in values if v)
        if value and attr["name"] not in out:
            out[attr["name"]] = value
    return out


_FULL_INGREDIENTS = re.compile(r"(?:^|\n)Ingredients:\s*\n?(?P<text>[^\n]+)", re.IGNORECASE)
_CONTAINS = re.compile(r"\bContains:\s*(?P<what>[^.\n]+)\.?\s*$", re.IGNORECASE)


_PLACEHOLDER = re.compile(
    r"^(?:see|refer to|check)\b.{0,40}\b(?:packag\w*|label)\b|^(?:not available|n/?a|none|tbd)\.?$", re.IGNORECASE)


def _ingredients(attr: str | None, description: str | None) -> tuple[str | None, str | None]:
    """(ingredients, allergens). The ``Ingredients`` attribute can stop mid-list ("Contains 2% or Less"):
    the description's own "Ingredients:" paragraph is used when it is the longer form of the same list."""
    if attr and _PLACEHOLDER.search(attr.strip()):
        attr = None
    best = attr
    for match in _FULL_INGREDIENTS.finditer(description or ""):
        text = match.group("text").strip()
        head = (attr or "")[:40].lower()
        if text and (attr is None or (text.lower().startswith(head) and len(text) > len(attr))):
            best = text
            break
    allergens = None
    if best and (found := _CONTAINS.search(best)):
        allergens = found.group("what").strip()
    elif best:
        # a "CONTAINS MILK INGREDIENTS." inside the list (a variety pack has one per bag) is the statement too
        allergens = allergen_statement(best, None)
    return best, allergens


def render_product_page(
    target: Target, url: str, page: str, club_price: dict | None = None,
    price_range: tuple[float, float] | None = None,
) -> str:
    """Markdown for a product page. PageError for a miss; SourceError for an unreadable page."""
    data = _csr_data(page)
    pdp = ((data.get("pageData") or {}).get("pdpData")) if isinstance(data.get("pageData"), dict) else None
    if not isinstance(pdp, dict) or not isinstance(pdp.get("productDetailsData"), dict):
        raise SourceError("BJ's returned a page with no product (pdpData is missing)")
    served = pdp.get("pathName")
    if pdp.get("statusCode") not in (200, None, "200"):
        raise PageError(f"BJ's has no product at {url} (its page says status {pdp.get('statusCode')})")
    # The served path can carry a query (a recommendation's ``?recToken=``): only the path names the product.
    if not isinstance(served, str) or urlsplit(served).path.rstrip("/") != target.path.rstrip("/"):
        raise SourceError(f"BJ's page answered for {served!r}, not the requested {target.path}")
    details = pdp["productDetailsData"]
    attrs = _attributes(details)
    desc = details.get("description") if isinstance(details.get("description"), dict) else {}
    texts = details.get("productDescriptions") if isinstance(details.get("productDescriptions"), dict) else {}
    name = _text(desc.get("name")) or _text(texts.get("name"))
    if not name:
        raise PageError(f"BJ's has no product at {url} (the page has no product name)")

    upc, upc_note = _barcode(attrs.get("upc"))
    notes = [f"- {upc_note}"] if upc_note else []
    long_text = _plain(texts.get("longDescription"))
    ingredients, allergens = _ingredients(attrs.get("Ingredients"), long_text)
    placeholder = bool(attrs.get("Ingredients")) and ingredients is None
    if placeholder:
        notes.append(f"- BJ's gives no ingredient list on the page: the field says {attrs['Ingredients']!r}.")
    if allergens is None and attrs.get("Allergen Risk(s)"):
        allergens = attrs["Allergen Risk(s)"]

    # Price: the page's standard price, or the club's when ?clubId= was given. A weighed item (sold by the pound,
    # ``productUOM`` LB) has a standard price of 0 and every club and range price is per lb.
    item_id = details.get("defaultClubItemId")
    standard = _price(((details.get("itemPrices") or {}).get(item_id) or {}).get("offerPrice"))
    if standard is None:
        standard = _price(details.get("minItemPrice"))
    uom = details.get("productUOM") if isinstance(details.get("productUOM"), dict) else {}
    per = "/lb" if str(uom.get(item_id) or "").upper() == "LB" else ""
    unit = details.get("unitPrice")
    unit_price = f"${float(unit):.2f}/{details.get('unitOfMeasure') or 'unit'}" if isinstance(unit, (int, float)) and unit else None
    price_notes: list[str] = []
    if per:
        size = attrs.get("Quantity") or attrs.get("Net Weight")
        price_notes.append("Sold by weight: BJ's prices it per lb, so a package costs that times its weight"
                           + (f" ({size})." if size else "."))
    store = NO_CLUB
    price, was = (standard + per if standard else None), None
    standard_said = f"the page's standard price is {standard}{per}" if standard else "the page gives no standard price"
    if club_price is not None:
        product = (club_price.get("bjsClubProduct") or [{}])[0]
        club = club_price.get("clubDetail") if isinstance(club_price.get("clubDetail"), dict) else {}
        offer = _money((product.get("inClubOfferPrice") or {}).get("amount"))
        if offer is None:
            raise SourceError(f"BJ's gave no price for club {target.club}")
        store = f"{club.get('clubName') or 'club'} (club {product.get('clubId') or target.club})"
        price = offer + per
        original = product.get("originalPrice")
        try:
            if original and float(original) > 0 and _money(original) != offer:
                was = _money(original) + per
        except ValueError:
            pass
        club_unit = product.get("unitPrice")
        if isinstance(club_unit, (int, float)) and club_unit:
            unit_price = f"${float(club_unit):.2f}/{product.get('unitOfMeasure') or 'unit'}"
        if standard and standard != offer:
            price_notes.append(f"The page's standard price with no club selected is {standard}{per}.")
    else:
        price_notes.append(
            "Prices are per club and the page prices none until one is chosen; add ?clubId=<4 digits> (such as "
            "0211) to the URL for a club's price."
        )
        if price_range is not None and price_range[0] != price_range[1]:
            price = f"{_money(price_range[0])}-{_money(price_range[1])}{per}"
            store = NO_CLUB_RANGE
            if unit_price:  # the page's unit price is its standard price's, not the range's
                price_notes.append(f"The page's unit price, {unit_price}, is at its standard price.")
                unit_price = None
            price_notes.append(
                f"Range across clubs from BJ's search service; {standard_said}"
                + (", the highest club price." if standard and standard == _money(price_range[1]) else ".")
            )
        elif price_range is not None:
            price, store = _money(price_range[0]) + per, NO_CLUB_ONE
            if standard != _money(price_range[0]):
                if unit_price:  # the page's unit price is its standard price's
                    price_notes.append(f"The page's unit price, {unit_price}, is at its standard price.")
                    unit_price = None
                price_notes.append(f"{standard_said[0].upper()}{standard_said[1:]}.")
        elif standard:
            price_notes.append(
                "The page's standard price is not one club's price: it has matched the highest club price, and "
                "clubs can charge less."
            )
    avail = details.get("itemAvailDetails") if isinstance(details.get("itemAvailDetails"), dict) else {}
    first = next(iter(avail.values()), {}) if avail else {}
    availability = None
    if isinstance(first, dict) and first:
        availability = (
            f"online: {first.get('itemAvailableOnline') or '-'}; sold in clubs: {first.get('itemAvailableInClub') or '-'}"
            " (stock is per club)"
        )
    if club_price is not None and product.get("showInClubInventory"):
        availability = f"in club {club.get('clubName') or target.club}: {product['showInClubInventory']}"
    offer_obj = Offer(price=price, was_price=was, unit_price=unit_price, store=store, currency="USD",
                      notes=price_notes, availability=availability)

    info: dict[str, str] = {}
    if details.get("partNumber"):
        info["Item"] = str(details["partNumber"])
    if attrs.get("Model Number"):
        info["Model"] = attrs["Model Number"]
    crumb = details.get("breadCrumbDetail")
    if isinstance(crumb, list) and crumb and isinstance(crumb[0], dict):
        parts = [v.split("|")[0] for k, v in sorted(crumb[0].items()) if isinstance(v, str) and v]
        if parts:
            info["Category"] = " > ".join(parts)
    if attrs.get("Serving Size"):
        info["Serving size"] = attrs["Serving Size"]
    rating = details.get("bjsrating") if isinstance(details.get("bjsrating"), dict) else {}
    if rating.get("avgOvrlRating") is not None:
        info["Rating"] = f"{rating.get('avgOvrlRating')} of 5 ({rating.get('fullReviews', '-')} reviews)"

    extra: dict[str, str] = {}
    if notes:
        extra["Notes"] = "\n".join(notes)
    skip = {"upc", "Ingredients", "Serving Size", "Model Number", "Allergen Risk(s)"}
    facts = [f"- **{k}:** {v}" for k, v in attrs.items() if k not in skip]
    if facts:
        extra["Specifications"] = "\n".join(facts)
    summary = _plain(texts.get("smartSummary"))
    if summary:
        extra["Summary"] = summary
    extra["Nutrition note"] = (
        "BJ's serves no Nutrition Facts text for this item: the page's nutrition panel is empty in what the "
        "server sends and is filled client-side, and the one item opened in a real browser (Cheerios) showed none. "
        + ("Serving size and ingredients above are what the page gives." if ingredients else "")
    ).strip()
    out = render_product(
        None,
        url=url,
        name=name,
        brand=_text(details.get("manufacturerName")),
        size=attrs.get("Quantity") or attrs.get("Net Weight"),
        upc=upc,
        ingredients=ingredients,
        allergens=allergens,
        offer=offer_obj,
        description=long_text,
        details=info,
        extra_sections=extra,
        source="BJ's",
    )
    return out


async def _price_range(product_id: str, deadline: float) -> tuple[float, float] | None:
    """(lowest, highest) club price from Constructor for one product id; None when it cannot say."""
    url = (f"{CONSTRUCTOR}/search/{quote(product_id, safe='')}?"
           + urlencode([("key", CONSTRUCTOR_KEY), ("num_results_per_page", "5")]))
    try:
        status, body = await _get(_CONSTRUCTOR, url, "BJ's price range", deadline=deadline, referer=SITE_REFERER)
        if status != 200:
            return None
        for result in json.loads(body)["response"]["results"]:
            data = result.get("data") or {}
            if f"/{product_id}/" in (data.get("url") or ""):
                lo, hi = _facet(data, "min_price"), _facet(data, "max_price")
                if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                    return float(lo), float(hi)
    except (SourceError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


async def read_product(target: Target, url: str, *, deadline: float, browser_solver) -> dict:
    page_url = f"{ORIGIN}{target.path}"
    try:
        status, body = await _get(_SITE, page_url, "BJ's product page", deadline=deadline,
                                  browser_solver=browser_solver)
    except SourceError as exc:
        if browser_solver is None and "challenge" in str(exc):
            raise SourceError(f"{exc}; BJ's pages and club prices need the server's browser solver, which is not "
                              "available") from None
        raise
    if status == 404:
        return {"error": f"BJ's has no product page at {url} (HTTP 404)"}
    if status != 200:
        raise SourceError(f"BJ's product page answered HTTP {status}")
    club_price = None
    if target.club:
        api_url = f"{PRICE_API}?productId={target.product_id}&pageName=PDP&clubId={target.club}"
        status, text = await _get(
            _SITE, api_url, "BJ's club price", deadline=deadline, browser_solver=browser_solver,
            headers={"Accept": "application/json"}, referer=SITE_REFERER,
        )
        if status != 200:
            return {"error": f"BJ's has no price for club {target.club} (HTTP {status})"}
        try:
            club_price = json.loads(text)
        except ValueError:
            raise SourceError("BJ's club price answered something that is not JSON") from None
        if not isinstance(club_price, dict) or not club_price.get("bjsClubProduct"):
            return {"error": f"BJ's gave no price for club {target.club}: it may not exist or not stock this item"}
    price_range = None
    if not target.club:
        price_range = await _price_range(target.product_id, deadline)
    try:
        return {"content": render_product_page(target, url, body, club_price, price_range)}
    except PageError as exc:
        return {"error": str(exc)}


# ---------------------------------------------------------------- listings


def _facet(item_data: dict, name: str):
    for facet in item_data.get("facets") or []:
        if isinstance(facet, dict) and facet.get("name") == name and facet.get("values"):
            return facet["values"][0]
    return None


def _club_value(result: dict, field: str, club: str):
    """``data.<field>.<club>.value`` of a Constructor row (prices, original_price), or None."""
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    block = data.get(field) if isinstance(data.get(field), dict) else {}
    entry = block.get(club)
    return entry.get("value") if isinstance(entry, dict) else None


def listing_row(result: dict, target: Target) -> ListingRow:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    link = data.get("url")
    club = target.club
    notes: list[str] = []
    lo, hi = _facet(data, "min_price"), _facet(data, "max_price")
    price = was = None
    availability = None
    # A weighed item (meat by the pack) is priced per lb, in Constructor's range and each club's price alike.
    per = "/lb" if _facet(data, "weighted_item") == "Y" else ""
    if per:
        attr = data.get("attr") if isinstance(data.get("attr"), dict) else {}
        pack = (f" (a pack weighs {attr['minpackweight']}-{attr['maxpackweight']} lb)"
                if attr.get("minpackweight") and attr.get("maxpackweight") else "")
        notes.append(f"Sold by weight: the price is per lb{pack}")
    if club:
        club_price = _club_value(result, "prices", club)
        sale = (data.get("sale_prices") or {}).get(club) if isinstance(data.get("sale_prices"), dict) else None
        sale = sale if isinstance(sale, dict) else {}
        original = _club_value(result, "original_price", club)
        price = _money(club_price)
        if sale.get("salePrice"):
            was, price = price, _money(sale["salePrice"])
            notes.append(f"Sale {sale.get('saleStart', '?')[:10]} to {sale.get('saleEnd', '?')[:10]}")
        elif original and _money(original) != price:
            was = _money(original)
        price, was = (price + per if price else None), (was + per if was else None)
        stock = (data.get("inventory") or {}).get(club, {}).get("available")
        availability = {True: "Available", False: "Not available"}.get(stock)
        if price is None:
            notes.append(f"No price for club {club} (not sold there)")
    else:
        if lo is not None and hi is not None:
            price = (_money(lo) if lo == hi else f"{_money(lo)}-{_money(hi)}") + per
            if lo != hi:
                notes.append("Price range across clubs; add ?clubId=<4 digits> for one club's")
        availability = (
            f"online: {data.get('avail_online') or '-'}; in club: {data.get('avail_in_club') or '-'}"
        )
        if data.get("out_of_stock") == "Y":
            notes.append("Marked out of stock")
    if data.get("coupon"):
        notes.append(f"Coupon: {data['coupon']}")
    if target.kind == "search" and not result.get("matched_terms"):
        notes.append("Not a keyword match: Constructor's nearest-item fill")
    return ListingRow(
        name=_text(result.get("value")) or "-",
        url=f"{ORIGIN}{link}" if isinstance(link, str) and link.startswith("/") else None,
        price=price,
        was_price=was,
        upc=None,
        availability=availability,
        notes=notes,
    )


def _constructor_url(target: Target) -> str:
    base = (
        f"{CONSTRUCTOR}/search/{quote(target.query, safe='')}" if target.kind == "search"
        else f"{CONSTRUCTOR}/browse/collection_id/{quote(target.group_id, safe='')}" if target.kind == "collection"
        else f"{CONSTRUCTOR}/browse/group_id/{quote(target.group_id, safe='')}"
    )
    pairs = [("key", CONSTRUCTOR_KEY), ("page", str(target.page)), ("num_results_per_page", str(target.size))]
    if target.club:
        pairs += [("fmt_options[hidden_fields]", f"{n}.{target.club}")
                  for n in ("prices", "sale_prices", "original_price", "eligibility", "inventory")]
    return f"{base}?{urlencode(pairs)}"


def _next_url(target: Target, page: int) -> str:
    path = f"/search/{quote(target.query, safe='')}" if target.kind == "search" else (
        "/search/" if target.kind == "collection" else
        "/category/" + "/".join(quote(s, safe="") for s in target.group_id.split(">")) + "/")
    pairs = [("facet", f"collection_id:{target.group_id}")] if target.kind == "collection" else []
    pairs.append(("page", str(page)))
    if target.size != DEFAULT_PAGE_SIZE:
        pairs.append(("pageSize", str(target.size)))
    if target.club:
        pairs.append(("clubId", target.club))
    return f"{ORIGIN}{path}?{urlencode(pairs)}"


def render_listing_page(target: Target, data: dict) -> str:
    response = data["response"]
    results = [r for r in response["results"] if isinstance(r, dict)]
    total = response["total_num_results"]
    search = target.kind == "search"
    # Constructor's rows carry a club's prices by number only; its name comes from a product page read with it.
    where = (f"club {target.club} (named by the URL's clubId; BJ's listing service gives no club names, a product "
             "page read with the same clubId names it)" if target.club else NO_CLUB_ROWS)
    collection = target.kind == "collection"
    title = (f'BJ\'s search: "{target.query}"' if search
             else f"BJ's collection: {target.group_id}" if collection
             else "BJ's: " + " > ".join(target.group_id.split(">")))
    notes = [
        (f"Prices, sales and stock are club {target.club}'s; BJ's prices are per club." if target.club else
         "BJ's prices are per club; add ?clubId=<4 digits> (such as 0211) for one club's price, sale price and stock."),
        "Rows come from Constructor, the search service BJ's own pages call. It gives no UPC or size column: "
        "fetch a row's link for the UPC, ingredients and specifications.",
        f"{target.size} rows per page; the next-page link pages with `page`.",
    ]
    if search:
        keyword = sum(1 for r in results if r.get("matched_terms"))
        notes.append(
            f"By Constructor's own count (matched_terms), {keyword} of the {len(results)} rows here match the query "
            "words; the rest are its semantic nearest-item fill, marked as such in Notes. The total counts both."
        )
        if results and keyword == 0:
            notes.append(f"No row matches {target.query!r} by keyword: BJ's has no such product, and these are guesses.")
    if total == 0:
        notes.append("BJ's finds no products here.")
    first = (target.page - 1) * target.size + 1
    has_next = target.page * target.size < total
    listing = Listing(
        title=title,
        kind="search" if search else "category",
        source="BJ's Wholesale Club (Constructor, ac.cnstrc.com)",
        store=where,
        rows=[listing_row(r, target) for r in results],
        total=total,
        page=target.page,
        page_size=target.size,
        first_row=first,
        next_url=_next_url(target, target.page + 1) if has_next else None,
        notes=notes,
        query=target.query if search else None,
    )
    return render_listing(listing)


async def read_listing(target: Target, url: str, *, deadline: float, browser_solver) -> dict:
    status, body = await _get(_CONSTRUCTOR, _constructor_url(target), "BJ's listing", deadline=deadline,
                              referer=SITE_REFERER)
    if status == 404 and target.kind == "collection":  # Constructor's answer to an unknown collection id
        return {"error": (f"BJ's has no collection {target.group_id} (its listing service answered HTTP 404); take the "
                          "id from a collection link on the site")}
    if status != 200:
        return {"error": f"BJ's listing service answered HTTP {status}"}
    try:
        data = json.loads(body)
        response = data["response"]
        total, results = response["total_num_results"], response["results"]
    except (ValueError, KeyError, TypeError):
        return {"error": "BJ's listing service answered without a result count or rows"}
    if not isinstance(total, int) or isinstance(total, bool) or not isinstance(results, list):
        return {"error": "BJ's listing service answered without a result count or rows"}
    if total == 0 and target.kind == "collection":
        return {"error": (
            f"BJ's lists no products in collection {target.group_id}: it may have ended; take the id from a "
            "collection link on the site"
        )}
    if total == 0 and target.kind == "category":
        return {"error": (
            f"BJ's lists no products for category {target.group_id.replace('>', '/')}. An unknown category answers "
            "200 with nothing, so a wrong or retired one looks like this; take the path from a category link on the site"
        )}
    if total > 0 and not results:
        return {"error": f"BJ's counts {total} products but returned none for page {target.page}"}
    if target.club and not any(_club_value(r, "prices", target.club) for r in results if isinstance(r, dict)):
        return {"error": (
            f"BJ's gives no price for club {target.club} on any of the {len(results)} rows: no club {target.club} "
            "is known to its search service, or it sells none of them. Take the club number from the site's club "
            "finder (0211 is Northborough, MA)"
        )}
    return {"content": render_listing_page(target, data)}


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
            return await read_product(target, url, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, url, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"bjs {target.kind}: {exc}")
        return {"error": str(exc)}


register(SiteHandler("bjs", frozenset(HOSTS), matches, handle, cold_solve=True))
