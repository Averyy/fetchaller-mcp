"""The Loblaw Companies banners on the PC Express platform.

No Frills, Loblaws, Real Canadian Superstore, Atlantic Superstore, Zehrs, Fortinos,
Valu-mart, Your Independent Grocer, Provigo, Maxi, Dominion (Newfoundland Grocery
Stores), Wholesale Club and Independent City Market are one app over one BFF,
``api.pcexpress.ca/pcx-bff``, told apart by ``Site-Banner``. Their HTML sits behind
Akamai's behavioural challenge, so no page is read: every page type is the call the
page itself makes, which answers plain.

- **Product** ``[/<en|fr>]/<slug>/p/<code>`` (no language segment: the site redirects to /en/): ``GET v1/products/<code>`` (label, price,
  breadcrumbs, variants). A store that does not carry it answers 404.
- **Category** ``[/<en|fr>][/...]/c/<id>``: ``POST v2/listingPage/<id>``. A leaf category
  is a paged grid (``pagination.from`` is a 1-based page); a parent category is
  curated carousels with no paging, so its subcategories are listed beside them.
  Tiles carry no UPC.
- **Collection and deals pages** (``/collection/<slug>``, ``/deals/...``) are listings of a call this
  module has not found; they answer an explicit error rather than falling to the challenged HTML.
- **Search** ``[/<en|fr>]/search?search-bar=<q>``: ``POST v1/products/search`` (0-based
  pages). Rows carry ``upcs``, without the check digit.

Prices are per store. The site picks a store from the visitor's IP geolocation and the API has
no default of its own, so each banner reads one fixed store (named in every output), never one a
capture machine's IP picked: the site's own default, the ``defaultStoreId`` of the banner's
``site-settings-<banner>`` page config (No Frills, Loblaws, Superstore, Valu-mart, Your Independent
Grocer, Independent City Market), or the lowest-numbered shoppable store in the banner's head-office city
(Brampton for Fortinos and Wholesale Club, Kitchener for Zehrs, Montréal for Provigo and Maxi, St. John's
for Dominion, the Halifax head-office address for Atlantic Superstore). Stores checked against
``GET v1/pickup-locations`` (2026-12-07 and 2026-12-10).
"""

from __future__ import annotations

import html as html_lib
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from .. import loblaw as pcx
from .._base import SourceError, log, without_query
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import check_digit, short_code, short_code_kind, short_code_label, site_code

PAGE_SIZE = 48
COUNT_CAP = 10000  # the listing API reports no count above this (observed 2026-12-07, category 27985)


@dataclass(frozen=True)
class Banner:
    key: str  # the Site-Banner value
    label: str
    host: str
    store_name: str

    @property
    def origin(self) -> str:
        return pcx.BANNERS[self.key][0]

    @property
    def store_id(self) -> str:
        return pcx.BANNERS[self.key][1]

    @property
    def region(self) -> str:
        return pcx.BANNERS[self.key][2]

    @property
    def store(self) -> str:
        return f"{self.store_name}, {self.region} (store {self.store_id})"


BANNERS: dict[str, Banner] = {
    b.key: b
    for b in (
        Banner("nofrills", "No Frills", "www.nofrills.ca", "Chris & Tanya's NOFRILLS Renfrew"),
        Banner("loblaw", "Loblaws", "www.loblaws.ca", "Loblaws Baseline Road, Ottawa"),
        Banner("superstore", "Real Canadian Superstore", "www.realcanadiansuperstore.ca",
               "Real Canadian Superstore Gerry Fitzgerald Drive, Toronto"),
        Banner("rass", "Atlantic Superstore", "www.atlanticsuperstore.ca",
               "Atlantic Superstore Joseph Howe Drive, Halifax"),
        Banner("zehrs", "Zehrs", "www.zehrs.ca", "Zehrs Hiway Centre, Kitchener"),
        Banner("fortinos", "Fortinos", "www.fortinos.ca", "Fortinos Brampton Quarry Edge"),
        Banner("valumart", "Valu-mart", "www.valumart.ca", "Valu-mart Toronto Woodbine"),
        Banner("independent", "Your Independent Grocer", "www.yourindependentgrocer.ca",
               "Tremblett's Your Independent Grocer Ingersoll"),
        Banner("provigo", "Provigo", "www.provigo.ca", "Provigo Laurin Montreal Sherbrooke Ouest"),
        Banner("maxi", "Maxi", "www.maxi.ca", "Maxi Montreal Cote-Vertu O"),
        Banner("dominion", "Dominion", "www.newfoundlandgrocerystores.ca",
               "Dominion Stavanger Drive, St. John's"),
        Banner("wholesaleclub", "Wholesale Club", "www.wholesaleclub.ca", "Wholesale Club Brampton Steeles"),
        Banner("independentcitymarket", "Independent City Market", "www.independentcitymarket.ca",
               "Independent City Market Bloor, Toronto"),
    )
}
_BY_HOST = {b.host: b for b in BANNERS.values()} | {b.host.removeprefix("www."): b for b in BANNERS.values()}

# The language segment is optional: the site redirects a path without one to /en/.
_PRODUCT_PATH = re.compile(r"^(?:/(en|fr))?/[^/]+/p/([0-9][A-Za-z0-9_-]*)/?$")
_CATEGORY_PATH = re.compile(r"^(?:/(en|fr))?(?:/[^/]+)*/c/([0-9]+)/?$")
_SEARCH_PATH = re.compile(r"^(?:/(en|fr))?/search/?$")
_UNCOVERED_PATH = re.compile(r"^(?:/(en|fr))?/(collection|deals)(?:/[^?#]*)?$")
# Parameters the reader honours or that are only the site's own navigation and tracking.
_HARMLESS_PARAMS = {"page", "navid", "search-bar", "icid", "cmpid", "dclid", "gclid", "fbclid", "mkt_tok"}


@dataclass(frozen=True)
class Target:
    banner: Banner
    kind: str  # "product" | "category" | "search" | "collection" | "deals" | "nosearch" (the last three are errors)
    lang: str
    code: str | None = None  # product code or category id
    query: str | None = None
    page: int = 1
    ignored: tuple[str, ...] = ()  # URL parameters this reader does not apply
    path: str = ""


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
    path = parts.path or "/"
    kind = None
    if match := _PRODUCT_PATH.match(path):
        kind, lang, code = "product", match.group(1), match.group(2)
    elif match := _CATEGORY_PATH.match(path):
        kind, lang, code = "category", match.group(1), match.group(2)
    elif match := _SEARCH_PATH.match(path):
        kind, lang, code = "search", match.group(1), None
    elif match := _UNCOVERED_PATH.match(path):
        return Target(banner, match.group(2), match.group(1) or "en", path=path.rstrip("/"))
    if kind is None:
        return None
    if lang is None:
        # Links built from this target name the language explicitly.
        lang = "en"
        path = f"/en{path}"
    query = None
    if kind == "search":
        query = " ".join(((qs.get("search-bar") or [""])[0]).split())
        if not query:
            # Not left to the HTML path: the page is behind Akamai's challenge.
            return Target(banner, "nosearch", lang, path=path.rstrip("/"))
    page = 1
    if kind != "product" and "page" in qs:
        raw = qs["page"][0].strip()
        if not raw.isdecimal() or int(raw) < 1:
            return None
        page = int(raw)
    ignored = tuple(sorted(k for k in qs if k.lower() not in _HARMLESS_PARAMS and not k.lower().startswith("utm_")))
    if kind == "product":
        ignored = ()
    return Target(banner, kind, lang, code, query, page, ignored, path.rstrip("/"))


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- helpers


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(html_lib.unescape(value).split()) or None


def _plain(value) -> str | None:
    """HTML description to text: paragraph and line breaks become blank lines."""
    if not isinstance(value, str):
        return None
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>", "\n", value)
    text = re.sub(r"<[^>]+>", "", text)
    lines = [" ".join(html_lib.unescape(line).split()) for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line:
            out.append(line)
    return "\n\n".join(out) or None


def _money(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return f"${value:,.2f}"


def _price_cell(price) -> tuple[float | None, str | None]:
    """(value, unit) of a PC Express price object."""
    if not isinstance(price, dict):
        return None, None
    value = price.get("value")
    return (value if isinstance(value, (int, float)) and not isinstance(value, bool) else None), price.get("unit")


def _unit_prices(comparisons) -> str | None:
    """"$0.48/100 ml" per comparison price, as the site prints them."""
    out = []
    for c in comparisons or []:
        value, unit = _price_cell(c)
        if value is None or not isinstance(c, dict):
            continue
        qty = c.get("quantity")
        qty_text = "" if qty in (None, 1) else f"{qty:g}" if isinstance(qty, (int, float)) else ""
        out.append(f"{_money(value)}/{qty_text}{unit or ''}".rstrip("/"))
    return " ; ".join(out) or None


_EACH = (None, "ea", "ch")  # "ch" is the French record's "chaque"
_STOCK = {"OK": "In stock", "LOW": "Low stock", "OUT": "Out of stock"}
_PRICED_BY_WEIGHT = "PRICED_BY_WEIGHT"


def _expiry(value) -> str | None:
    return value[:10] if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value) else None


def offer_from_product(product: dict, banner: Banner) -> Offer | None:
    """The first offer at the banner's store, or None when the product has none."""
    offers = product.get("offers")
    if not isinstance(offers, list) or not offers or not isinstance(offers[0], dict):
        return None
    offer = offers[0]
    value, unit = _price_cell(offer.get("price"))
    was, _ = _price_cell(offer.get("wasPrice"))
    weighted = _PRICED_BY_WEIGHT in str((product.get("pricingUnits") or {}).get("type") or "")
    price = None
    notes: list[str] = []
    if value is not None:
        price = ("about " if weighted else "") + _money(value) + ("" if unit in _EACH else f" / {unit}")
        kind = (offer.get("price") or {}).get("type")
        until = _expiry((offer.get("price") or {}).get("expiryDate"))
        if kind == "SPECIAL":
            notes.append("Special price" + (f" until {until}" if until and not until.startswith("9999") else ""))
        if weighted:
            avg = product.get("averageWeight")
            notes.append("Priced by weight: the price is for the pack's average weight"
                         + (f" ({avg} kg)" if isinstance(avg, str) and avg else "") + ".")
    member, _ = _price_cell(offer.get("memberOnlyPrice"))
    if member is not None:
        notes.append(f"Member-only price: {_money(member)}")
    if deposit := _deposit_note(offer.get("deposit")):
        notes.append(deposit)
    for promo in offer.get("promotions") or []:
        text = _text(promo.get("text") or promo.get("name")) if isinstance(promo, dict) else None
        if text:
            notes.append(f"Promotion: {text}")
    badges = offer.get("badges") if isinstance(offer.get("badges"), dict) else {}
    for badge in badges.values():
        text = _text(badge.get("text")) if isinstance(badge, dict) else None
        if text:
            notes.append(f"Badge: {text}")
    if offer.get("shoppable") is False:
        notes.append("The site marks this item as not shoppable at this store.")
    return Offer(
        price=price,
        was_price=_money(was),
        unit_price=_unit_prices(offer.get("comparisonPrices")),
        store=banner.store,
        availability=_STOCK.get(str(offer.get("stockStatus")), _text(offer.get("stockStatus"))),
        notes=notes,
    )


def _query(banner: Banner, lang: str) -> dict:
    return {"lang": lang, "date": pcx.store_day(banner.key), "pickupType": "STORE",
            "storeId": banner.store_id, "banner": banner.key}


# ---------------------------------------------------------------- product


def _upc_from_gtin(gtin) -> str:
    """The UPC line for a product whose label record could not be read: the code, or what the GTIN is instead
    (the same judgement as a readable record's, ``pcx.gtin_without_upc``)."""
    if why := pcx.gtin_without_upc({"gtin": gtin}):
        return f"- ({why})"
    return site_code(gtin).upc or "-"


def render_product_page(product: dict, target: Target, url: str) -> str:
    banner = target.banner
    name = _text(product.get("name"))
    code = _text(product.get("code"))
    if not name or not code:
        raise SourceError(f"{banner.label} product answer has no name or code")
    notes: list[str] = []
    record = None
    unreadable = None  # said under Nutrition Facts, so not repeated as a note
    try:
        record = pcx.record_from_page_product(product, banner.key)
    except SourceError as exc:
        unreadable = f"it could not be read ({exc})"
    if target.lang == "fr":
        notes.append(
            "A /fr/ page is read from the site's English record: its French record has no ingredients and a "
            "0 g serving size, so a French label would read as empty."
        )
    details = {"Product code": code}
    if record is not None:
        record.fetched_via = "PC Express product details (api.pcexpress.ca)"
        # One Notes section: the page's notes join the record's, less what the page already says elsewhere
        # (the label body says a missing list or panel, the UPC line why there is no UPC).
        no_upc = pcx.gtin_without_upc(product) if not record.upc else None
        if no_upc:
            details["UPC"] = f"- ({no_upc})"
        said = {pcx.NO_INGREDIENTS, pcx.NO_NUTRITION, no_upc}
        record.notes = [n for n in record.notes if n not in said and not (
            target.lang == "fr" and "in French on the English product page" in n)] + notes
        notes = []
    else:
        details["UPC"] = _upc_from_gtin(product.get("gtin"))
    ingredients = _text(product.get("ingredients")) if record is None else None
    crumbs = product.get("breadcrumbs")
    if isinstance(crumbs, list):
        trail = " > ".join(t for c in crumbs if isinstance(c, dict) and (t := _text(c.get("name"))))
        if trail:
            details["Category"] = trail
    extra: dict[str, str] = {}
    variants = product.get("variants")
    others = [v for v in variants if isinstance(v, dict) and v.get("code") != product.get("code")] \
        if isinstance(variants, list) else []
    if others:
        extra["Variants"] = "\n".join(
            f"- {_text(v.get('name')) or '-'} ({_text(v.get('packageSize')) or '-'}): "
            f"{banner.origin}/{target.lang}{v.get('link')}" if isinstance(v.get("link"), str)
            else f"- {_text(v.get('name')) or '-'}"
            for v in others
        )
    if notes:
        extra["Notes"] = "\n".join(f"- {n}" for n in notes)
    return render_product(
        record,
        url=url,
        name=name,
        brand=_text(product.get("brand")),
        size=_text(product.get("packageSize")),
        offer=offer_from_product(product, banner),
        description=_plain(product.get("description")),
        details=details,
        extra_sections=extra,
        source=banner.label,
        ingredients=ingredients,
        label_unreadable=unreadable,
    )


async def read_product(target: Target, url: str, *, deadline: float) -> dict:
    banner = target.banner
    try:
        product = await pcx._request(
            banner.key, "GET", target.code, deadline=deadline,
            where=f"{banner.label} product {target.code}", params=_query(banner, "en"),
        )
    except SourceError as exc:
        if "not carried at this store" in str(exc):
            raise SourceError(
                f"{banner.label} product {target.code} not found at {banner.store}: the store does not carry it, "
                f"or the code does not exist ({url})") from None
        raise
    if product.get("code") != target.code:
        raise SourceError(f"{banner.label} answered product {product.get('code')!r}, not {target.code!r}")
    return {"content": render_product_page(product, target, url)}


# ---------------------------------------------------------------- listings


def _search_url(target: Target, page: int) -> str:
    return f"{target.banner.origin}/{target.lang}/search?" + urlencode({"search-bar": target.query, "page": page})


def _tile_unit_and_size(sizing) -> tuple[str | None, str | None]:
    """A tile's ``packageSizing`` is free text: "288 g, $3.47/100g", "1 l" or "$26.43/1kg $11.99/1lb"."""
    text = _text(sizing)
    if not text:
        return None, None
    size_parts, unit_parts = [], []
    for part in text.split(", "):
        (unit_parts if "$" in part else size_parts).append(part)
    return (", ".join(size_parts) or None), (", ".join(unit_parts) or None)


def _deal_text(deal) -> str | None:
    """A tile's ``deal`` or a search row's ``badges.dealBadge`` in the site's words, with the day it ends:
    "SAVE $0.99 (until 2026-12-30)", "$4.50 MIN 2 (until ...)"."""
    text = _text(deal.get("text")) if isinstance(deal, dict) else None
    if not text:
        return None
    until = _expiry(deal.get("expiryDate"))
    return text + (f" (until {until})" if until and not until.startswith("9999") else "")


def _promotion_text(promo) -> str | None:
    """A search row's promotion: its title and text ("PC Optimum Offer: PC Optimum Points"), or whichever it has."""
    if not isinstance(promo, dict):
        return None
    title, text = _text(promo.get("title")), _text(promo.get("text"))
    if title and text and text.lower() != title.lower():
        return f"{title}: {text}"
    return title or text


def tile_row(tile: dict, target: Target) -> ListingRow:
    link = tile.get("link")
    pricing = tile.get("pricing") if isinstance(tile.get("pricing"), dict) else {}
    size, unit = _tile_unit_and_size(tile.get("packageSizing"))
    stock = tile.get("inventoryIndicator")
    notes = []
    if deal := _deal_text(tile.get("deal")):
        notes.append(deal)
    badge = tile.get("productBadge")
    if isinstance(badge, dict) and _text(badge.get("text")):
        notes.append(_text(badge.get("text")))
    if member := _member_text(pricing.get("memberOnlyPrice"), pricing.get("mopDisplayPrice")):
        notes.append(f"Member price: {member}")
    for key in ("mopDeal", "pcoDeal"):
        # mopDeal is an object with its text; pcoDeal is the text itself ("1,000 PC Optimum Points").
        d = tile.get(key)
        if text := _text(d.get("text") if isinstance(d, dict) else d):
            notes.append(text)
    # A tile's pricing has no deposit field, even for juice in Newfoundland (Dominion 0913, 2026-12-10): only a
    # search row or a product's offer names a deposit.
    return ListingRow(
        name=_text(tile.get("title")) or "-",
        url=f"{target.banner.origin}/{target.lang}{link}" if isinstance(link, str) and link.startswith("/") else None,
        price=_text(pricing.get("displayPrice")),
        was_price=_text(pricing.get("wasPrice")),
        unit_price=unit,
        size=size,
        brand=_text(tile.get("brand")),
        upc=None,
        sponsored=bool(tile.get("isSponsored")),
        availability=_text(stock.get("text")) if isinstance(stock, dict) else None,
        notes=notes,
    )


def _upc_text(upcs) -> tuple[str | None, list[str]]:
    """(UPCs, notes) of a search row. The site's codes always lack the check digit (a lookup by barcode
    searches for the code without it), so GS1 mod 10 is appended to a 7, 11, 12 or 13 digit body (EAN-8,
    UPC-A, EAN-13, GTIN-14) before ``site_code`` judges it: a PLU, the store's own item code or a store-assigned
    code is a note, never a UPC."""
    out: list[str] = []
    notes: list[str] = []
    for code in upcs if isinstance(upcs, list) else []:
        if not isinstance(code, str) or not code.isdecimal():
            continue
        full = code + str(check_digit(code)) if len(code) in (7, 11, 12, 13) else code
        judged = site_code(full)
        if judged.upc:
            out.append(judged.upc)
        elif short := short_code(code):
            notes.append(f"{short_code_label(short)} ({short_code_kind(short)}, not a UPC)")
        elif judged.note:
            notes.append(f"site code {code}: {judged.note}")
    return (", ".join(out) or None), notes


def _member_text(value, display=None) -> str | None:
    """A member-only price given as a price object, a number, or a display string ("$4.49 Member Price")."""
    if isinstance(display, str) and display.strip():
        return _text(display)
    if isinstance(value, dict):
        value, _ = _price_cell(value)
    elif isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    return _money(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _deposit_note(value) -> str | None:
    amount = value.get("value") if isinstance(value, dict) else value
    if isinstance(amount, (int, float)) and not isinstance(amount, bool) and amount > 0:
        return f"Deposit: {_money(amount)}"
    return None


def search_row(row: dict, target: Target) -> ListingRow:
    prices = row.get("prices") if isinstance(row.get("prices"), dict) else {}
    value, unit = _price_cell(prices.get("price"))
    was, _ = _price_cell(prices.get("wasPrice"))
    weighted = _PRICED_BY_WEIGHT in str((row.get("pricingUnits") or {}).get("type") or "")
    price = None
    if value is not None:
        price = ("about " if weighted else "") + _money(value) + ("" if unit in _EACH else f" / {unit}")
    link = row.get("link")
    notes = []
    if (prices.get("price") or {}).get("type") == "SPECIAL" and was is None:
        notes.append("Special price")
    if row.get("shoppable") is False:
        notes.append("not shoppable at this store")
    if member := _member_text(prices.get("memberOnlyPrice")):
        notes.append(f"Member price: {member}")
    # The row's deal and offers sit where a tile's do not: badges.dealBadge ("SAVE $0.25", "$4.50 MIN 2") and
    # promotions (PC Optimum offers). memberOnlyPromotions only ever repeated them (same promo codes, 2026-12-07/10).
    badges = row.get("badges") if isinstance(row.get("badges"), dict) else {}
    if deal := _deal_text(badges.get("dealBadge")):
        notes.append(deal)
    for promo in row.get("promotions") if isinstance(row.get("promotions"), list) else []:
        if text := _promotion_text(promo):
            notes.append(text)
    if deposit := _deposit_note(prices.get("deposit")):
        notes.append(deposit)
    upc, code_notes = _upc_text(row.get("upcs"))
    notes += code_notes
    return ListingRow(
        name=_text(row.get("name")) or "-",
        url=f"{target.banner.origin}/{target.lang}{link}" if isinstance(link, str) and link.startswith("/") else None,
        price=price,
        was_price=_money(was),
        unit_price=_unit_prices(prices.get("comparisonPrices")),
        size=_text(row.get("packageSize")),
        brand=_text(row.get("brand")),
        upc=upc,
        sponsored=bool(row.get("sponsored")),
        availability=_STOCK.get(str(row.get("stockStatus")), _text(row.get("stockStatus"))),
        notes=notes,
    )


def _ignored_note(target: Target) -> list[str]:
    notes = []
    if target.lang == "fr" and target.kind != "product":
        notes.append("On /fr/ pages the names, sizes and badges are the site's English strings (observed on "
                     "maxi.ca 2026-12-07); the links are its French pages.")
    if target.ignored:
        notes.append(f"URL parameter(s) not applied by this reader: {', '.join(target.ignored)}.")
    return notes


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _component(layout: dict, section: str, component_id: str) -> list[dict]:
    sections = layout.get("sections") if isinstance(layout.get("sections"), dict) else {}
    block = sections.get(section)
    comps = block.get("components") if isinstance(block, dict) else None
    return [c for c in comps or [] if isinstance(c, dict) and c.get("componentId") == component_id]


def _category_url(target: Target, page: int) -> str:
    """The category's own URL (its path as given) at ``page``."""
    return f"{target.banner.origin}{target.path}?page={page}"


def render_category(data: dict, target: Target, url: str) -> str:
    banner = target.banner
    layout = data.get("layout")
    if not isinstance(layout, dict):
        raise SourceError(f"{banner.label} category answer has no page layout")
    title = _text(data.get("categoryDisplayName"))
    # An unknown id answers 200 with an empty page, a null name and the id echoed back.
    if not title or str(data.get("categoryId")) != target.code:
        raise SourceError(f"{banner.label} has no category {target.code} (the site answered an empty page for it)")
    notes = [f"Prices and stock are those of {banner.store}; other stores differ."]
    notes += _ignored_note(target)
    grids = _component(layout, "productListingSection", "productListingComponent")
    if grids:
        grid = (grids[0].get("data") or {}).get("productGrid")
        page_info = grid.get("pagination") if isinstance(grid, dict) else None
        tiles = grid.get("productTiles") if isinstance(grid, dict) else None
        if not isinstance(tiles, list) or not isinstance(page_info, dict):
            raise SourceError(f"{banner.label} category answer has a product grid without tiles or paging")
        total = _int(page_info.get("totalResults"))
        size = _int(page_info.get("pageSize"))
        number = _int(page_info.get("pageNumber"))
        if total is None or size is None or number is None:
            raise SourceError(f"{banner.label} category answer has malformed paging {page_info!r}")
        capped = total == COUNT_CAP
        if total > 0 and not tiles:
            raise SourceError(
                f"{banner.label} counts {total} products in {title} but page {target.page} has none "
                f"(pages hold {size})"
            )
        if total == 0:
            notes.append(
                f"The site lists no products in this category at {banner.store}. That can mean the store "
                "does not serve it online, "
                "not that the category is empty everywhere."
            )
        rows = [tile_row(t, target) for t in tiles if isinstance(t, dict)]
        if len(rows) != len(tiles):
            raise SourceError(f"{banner.label} category answer has a malformed product tile")
        # At the cap the site's count and hasMore stop describing the category: pages past it still
        # serve distinct products (page 209-210 of the 10000-count Food department, 2026-12-07).
        more = page_info.get("hasMore") is True or (capped and size > 0 and len(tiles) >= size)
        next_url = _category_url(target, number + 1) if more else None
        if capped:
            notes.append(f"The site stops counting at {COUNT_CAP}, so this category holds at least that many "
                         "products; its hasMore flag is false there but further pages still list products.")
        notes.append("Category tiles carry no UPC; open a product (or search for it) for its barcode.")
        return render_listing(Listing(
            title=f"{banner.label}: {title}", kind="category", source=f"{banner.label} (PC Express listing page)",
            store=banner.store, rows=rows, total=total, page=number, page_size=size, next_url=next_url, notes=notes,
            total_is_floor=capped,
        ))
    # A parent category: curated carousels, no paging.
    tiles = []
    for comp in _component(layout, "mainContentCollection", "productCarouselComponent"):
        for tile in (comp.get("data") or {}).get("productTiles") or []:
            if isinstance(tile, dict):
                tiles.append(tile)
    nav = _component(layout, "categoryNavigationSection", "categoryNavigationComponent")
    children = []
    if nav:
        node = ((nav[0].get("data") or {}).get("navigation") or {})
        for child in node.get("childNodes") or []:
            if isinstance(child, dict) and isinstance(child.get("url"), str):
                children.append(f"{_text(child.get('displayName')) or '-'}: {banner.origin}/{target.lang}{child['url']}")
    if not tiles:
        # A store that lists nothing under a parent gets its navigation and no carousel (Atlantic Superstore 0379,
        # Beer & Wine, 2026-12-10; its Wine leaf counted 0).
        raise SourceError(
            f"{banner.label} category {title} shows no products at {banner.store}: its page has neither a product "
            "grid nor product carousels"
            + (f". Its subcategories: {'; '.join(children)}" if children else "")
        )
    seen, rows = set(), []
    for tile in tiles:
        if tile.get("productId") in seen:
            continue
        seen.add(tile.get("productId"))
        rows.append(tile_row(tile, target))
    notes.append(
        "This is a top-level category: the site shows only curated carousels here, not every product. "
        "The rows are those carousels' products; walk the subcategories for the full range."
    )
    if children:
        notes.append("Subcategories: " + "; ".join(children))
    return render_listing(Listing(
        title=f"{banner.label}: {title}", kind="category", source=f"{banner.label} (PC Express listing page)",
        store=banner.store, rows=rows, total=None, page=1, notes=notes,
    ))


def render_search(data: dict, target: Target, url: str) -> str:
    banner = target.banner
    rows = data.get("results")
    page_info = data.get("pagination")
    if not isinstance(rows, list) or not isinstance(page_info, dict):
        raise SourceError(f"{banner.label} search answered without results or paging")
    total = _int(page_info.get("totalResults"))
    size = _int(page_info.get("pageSize"))
    number = _int(page_info.get("pageNumber"))
    if total is None or size is None or number is None or size == 0:
        raise SourceError(f"{banner.label} search answer has malformed paging {page_info!r}")
    if total > 0 and not rows:
        raise SourceError(f"{banner.label} counts {total} results for {target.query!r} but page {target.page} has none")
    if not all(isinstance(r, dict) for r in rows):
        raise SourceError(f"{banner.label} search returned a malformed result")
    notes = [f"Prices and stock are those of {banner.store}; other stores differ.",
             "UPC is the site's code with its GS1 check digit appended; a PLU, the store's own item code or a "
             "store-assigned (2...) code is named in the row's notes, never shown as a UPC."]
    if any(isinstance(r, dict) and r.get("sponsored") for r in rows):
        notes.append("Sponsored placements are extra to the numbered organic rows and take no row number; "
                     "row numbers can therefore skip.")
    notes += _ignored_note(target)
    corrected = _text(data.get("correctedQuery"))
    if corrected and corrected.lower() != (target.query or "").lower():
        notes.append(f"The site searched for {corrected!r} instead of {target.query!r}.")
    if total == 0:
        notes.append(f"The site finds no products for {target.query!r}.")
    next_url = _search_url(target, number + 2) if (number + 1) * size < total else None
    return render_listing(Listing(
        title=f"{banner.label}: search {target.query}", kind="search", source=f"{banner.label} (PC Express search)",
        store=banner.store, rows=[search_row(r, target) for r in rows], total=total, page=number + 1,
        page_size=size, next_url=next_url, notes=notes, query=target.query,
    ))


async def read_category(target: Target, url: str, *, deadline: float) -> dict:
    banner = target.banner
    body = {
        "cart": {"cartId": str(uuid4())},
        "fulfillmentInfo": {"storeId": banner.store_id, "pickupType": "STORE", "offerType": "OG",
                            "date": pcx.store_day(banner.key), "timeSlot": None},
        "listingInfo": {"filters": {}, "sort": {}, "includeFiltersInResponse": False, "includeSortInResponse": False,
                        "pagination": {"from": target.page, "size": PAGE_SIZE}},
        "banner": banner.key,
        "userData": {"domainUserId": str(uuid4()), "sessionId": str(uuid4())},
    }
    data = await pcx._request(
        banner.key, "POST", f"listingPage/{target.code}", deadline=deadline,
        where=f"{banner.label} category {target.code}", base=f"{pcx.BFF_URL}/v2", json=body,
    )
    return {"content": render_category(data, target, url)}


async def read_search(target: Target, url: str, *, deadline: float) -> dict:
    banner = target.banner
    body = {**_query(banner, target.lang), "pagination": {"from": target.page - 1, "size": PAGE_SIZE},
            "cartId": str(uuid4()), "pcId": False, "offerType": "ALL", "term": target.query}
    data = await pcx._request(
        banner.key, "POST", "search", deadline=deadline, where=f"{banner.label} search {target.query!r}", json=body,
    )
    return {"content": render_search(data, target, url)}


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "nosearch":
            raise SourceError(
                f"A {target.banner.label} search needs a query (/search?search-bar=<words>); the search page "
                "itself is behind Akamai's challenge and is not read"
            )
        if target.kind in ("collection", "deals"):
            what = "collection pages (/collection/<slug>)" if target.kind == "collection" else "deals pages (/deals/...)"
            raise SourceError(
                f"{target.banner.label} {what} are not read by fetchaller: their HTML is behind Akamai's "
                "challenge and the listing call they make has not been found. Search (/search?search-bar=...) "
                "and category (/c/<id>) pages are read."
            )
        if target.kind == "product":
            return await read_product(target, url, deadline=deadline)
        if target.kind == "category":
            return await read_category(target, url, deadline=deadline)
        return await read_search(target, url, deadline=deadline)
    except SourceError as exc:
        log(f"{target.banner.key} {target.kind}: {without_query(str(exc), getattr(target, 'query', None))}")
        return {"error": str(exc)}


register(SiteHandler("loblaw", frozenset(_BY_HOST), matches, handle))
