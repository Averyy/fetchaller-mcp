"""The Ahold Delhaize US banners: Stop & Shop, Giant Food, Food Lion, Hannaford and The GIANT Company.

Five sites, one Vue app (``project-newman-user``) over one products API (``/api/v5.0/products``),
all behind DataDome. The transport (the server's browser solver clears DataDome once through the
home page, then plain reads from the banner's own cookie cache) is ``food/ahold.py``; this module
maps the site's pages onto that API the way the app's own code does (read from its bundle on
2026-12-07):

- **Product** ``/product/<slug>/<prodId>`` (the slug is optional): ``/api/v5.0/products/info/...``
  with ``extendedInfo``, ``nutrition`` and ``flags``: price, UPC, ingredients, full label.
- **Search** ``/product-search/<keywords>``: ``/api/v5.0/products/<user>/<serviceLocationId>?keywords=``,
  40 rows per page from ``start``. A search with no hit that carries ``suggestedKeywords`` is read again
  for the suggestion, as the site does.
- **Category** ``/browse-aisles/categories/1/categories/<treeId>-<slug>``: the same call with
  ``catTreeId`` (the last id in the path), 40 rows per page.

Prices and stock are per service location: the one the profile assigns with none selected, named
in every output with its store number and town. Out-of-stock items are returned and marked. Every
banner trades in the US Eastern time zone, so a sale or coupon end the API gives as an instant is
shown as that zone's calendar date.
Everything the site's savings, article and group pages draw comes from services this module does
not read; those URLs are reported, not rendered from the app shell.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from urllib.parse import parse_qs, quote, quote_plus, unquote, urlencode, urlsplit, urlunsplit

from .. import ahold as core
from .._base import SourceError, log, store_date
from ..label import number
from ..listing import Listing, ListingRow, render_listing
from ..models import FoodRecord
from ..page import SiteHandler, register
from ..product import Offer, render_product

# host -> banner key; every banner answers on its bare domain and on www.
_HOSTS: dict[str, str] = {}
for _key, _banner in core.BANNERS.items():
    _HOSTS[_banner.host] = _key
    _HOSTS[f"www.{_banner.host}"] = _key

PAGE_ROWS = 40  # what the API serves per page; the response's own ``rows`` decides
# The API accepts any sort string and silently ignores one it does not know, so only values
# checked against the live site are passed through; anything else is an error.
SORTS = frozenset({"bestMatch asc", "price asc", "price desc", "name asc", "name desc", "unitPrice asc",
                   "unitPrice desc"})
_FILTER = re.compile(r"^brands:\d+(?:,\d+)*$")

_PRODUCT_PATH = re.compile(r"^/product/(?:[^/]+/)?(\d+)/?$")
_UNSERVED = {
    "/savings": "weekly-ad and coupon pages",
    "/savings-search": "coupon search",
    "/article-search": "article search",
    "/new-search": "the semantic search page",
    "/product-groups": "product groups",
    "/product-eci": "coupon item pages",
    "/pages": "marketing pages",
}


@dataclass(frozen=True)
class Target:
    banner: str
    kind: str  # "product" | "search" | "category" | "unserved"
    prod_id: str | None = None
    keywords: str | None = None
    cat_id: str | None = None
    start: str | None = None  # the raw start= parameter, validated by the handler
    sort: str | None = None
    filter: str | None = None
    why: str | None = None  # kind "unserved": what the URL is


def parse_url(url: str) -> Target | None:
    """The page type of a banner URL, or None for anything this module does not serve."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    banner = _HOSTS.get((parts.hostname or "").lower())
    if banner is None:
        return None
    qs = parse_qs(parts.query, keep_blank_values=True)
    common = {
        "start": (qs.get("start") or [None])[0],
        "sort": (qs.get("sort") or [None])[0],
        "filter": (qs.get("filter") or [None])[0],
    }
    path = parts.path or "/"
    if path == "/product" or path.startswith("/product/"):
        match = _PRODUCT_PATH.match(path)
        return Target(banner, "product", prod_id=match.group(1) if match else None)
    if path == "/product-search" or path.startswith("/product-search/"):
        raw = unquote(path[len("/product-search/"):]).strip("/") if path != "/product-search" else ""
        return Target(banner, "search", keywords=" ".join(raw.split()), **common)
    if path == "/browse-aisles" or path.startswith("/browse-aisles/"):
        segments = [unquote(s) for s in path.split("/")[2:] if s]
        last = re.match(r"^(\d+)(?:-.*)?$", segments[-1]) if segments else None
        if "categories" in segments[:-1] and last and segments[-1] != "1":
            return Target(banner, "category", cat_id=last.group(1), **common)
        return Target(banner, "unserved", why="the browse-aisles home or a content page rather than a category")
    for prefix, why in _UNSERVED.items():
        if path == prefix or path.startswith(prefix + "/"):
            return Target(banner, "unserved", why=why)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- values


def _text(value) -> str | None:
    return " ".join(value.split()) or None if isinstance(value, str) else None


def _money(value) -> str | None:
    amount = number(value)
    return f"${amount:,.2f}" if amount is not None and amount >= 0 else None


def _unit_price(product: dict) -> str | None:
    unit = _money(product.get("unitPrice"))
    measure = _text(product.get("unitMeasure"))
    return f"{unit} / {measure}" if unit and measure else None


def _flags(product: dict) -> dict:
    flags = product.get("flags")
    return flags if isinstance(flags, dict) else {}


def _availability(product: dict) -> str | None:
    flags = _flags(product)
    if flags.get("outOfStock") is True:
        return "Out of stock"
    if flags.get("longTermOutOfStock") is True and flags.get("active") is False:
        return "Unavailable (out of stock long term)"
    if product.get("purchaseDisabled") is True:
        return "Not available to order online"
    if flags.get("active") is False:
        return "Inactive"
    return "Available" if flags else None


ZONE = "America/New_York"  # every Ahold banner's stores (New England to the Carolinas)


def _until(value) -> str | None:
    """A sale or coupon end as the store's calendar date; text that is no date is kept as the site wrote it."""
    text = _text(value)
    if not text:
        return None
    day = store_date(text, ZONE)
    return f"{day} ({ZONE})" if day else text


def _price_notes(product: dict, *, brief: bool = False) -> list[str]:
    notes: list[str] = []
    price, regular = number(product.get("price")), number(product.get("regularPrice"))
    if price is not None and regular is not None and price < regular:
        until = _until(product.get("saleExpiration"))
        notes.append("On sale" + (f" until {until}" if until else ""))
    tiers = product.get("bmsmTiers")
    if product.get("bmsm") is True:
        first = tiers[0] if isinstance(tiers, list) and tiers and isinstance(tiers[0], dict) else {}
        notes.append("Multi-buy: " + (_text(first.get("description")) or "offer not described by the site"))
    coupon = product.get("coupon")
    if isinstance(coupon, dict) and (_text(coupon.get("title")) or _text(coupon.get("description"))):
        bits = [_text(coupon.get("title")), None if brief else _text(coupon.get("description"))]
        until = _until(coupon.get("endDate"))
        clip = " (clip required, not in the price)" if coupon.get("clippingRequired") else " (not in the price)"
        notes.append("Coupon: " + " - ".join(b for b in bits if b).rstrip(". ") + (f", until {until}" if until else "") + clip)
    if product.get("variableWeight") is True:
        notes.append("Sold by weight: the final cost depends on the weight")
    return notes


def _barcode(product: dict) -> tuple[str | None, list[str]]:
    """(the UPC a row shows, a note when there is none): the site's code completed by the reader's rule."""
    code = core.site_upc(product.get("upc"))
    return code.upc, ([code.note] if code.note and not code.upc else [])


def _slug(name: str) -> str:
    return re.sub(r"[^\w ]| [&-]", "", name).replace(" ", "-").lower()


def _category_path(product: dict, origin: str) -> str | None:
    cats = product.get("categories")
    if not isinstance(cats, list):
        return None
    parts = []
    for cat in cats:
        if not isinstance(cat, dict) or cat.get("categoryTreeId") == 1:
            continue
        name, tree = _text(cat.get("categoryName")), cat.get("categoryTreeId")
        if name and isinstance(tree, int):
            parts.append(f"{name} ({origin}/browse-aisles/categories/1/categories/{tree}-{quote(_slug(name))})")
    return " > ".join(parts) or None


# ---------------------------------------------------------------- API reads


class _Reader:
    """One page read: the banner's warm session, with its single re-warm shared by every call."""

    def __init__(self, banner: str, solver, deadline: float):
        self.banner = banner
        self.solver = solver
        self.deadline = deadline
        self.user_id = ""
        self.location = ""
        self.gen = 0
        self.retried = False

    async def warm(self) -> None:
        self.user_id, self.location, self.gen = await core._ensure_ready(
            self.banner, self.solver, deadline=self.deadline
        )

    async def get(self, make_url, where: str, page: str) -> dict:
        """One API call made from ``page``, the URL being read, which a browser sends as its Referer."""
        data, self.user_id, self.location, self.gen, retried = await core._api_call(
            self.banner, make_url, where,
            user_id=self.user_id, service_loc=self.location, ready_gen=self.gen,
            browser_solver=self.solver, deadline=self.deadline, allow_retry=not self.retried,
            page=_referer(page, self.banner),
        )
        self.retried = self.retried or retried
        return data

    @property
    def store(self) -> str:
        return core.service_store(self.banner, self.location)


def _referer(url: str, banner: str) -> str:
    """The page a browser reading ``url`` is on, on the banner's own origin: no fragment, and without the ``start``
    offset, which is fetchaller's (the site's pages scroll)."""
    parts = urlsplit(url)
    query = "&".join(p for p in parts.query.split("&") if p and not p.startswith("start="))
    return urlunsplit((*urlsplit(core.BANNERS[banner].origin)[:2], parts.path, query, ""))


def _response(data: dict, where: str) -> dict:
    resp = data.get("response")
    if not isinstance(resp, dict):
        raise SourceError(f"{where} returned a response with no body")
    return resp


def listing_url(banner: str, user_id: str, location: str, *, keywords: str | None, cat_id: str | None,
                start: int, sort: str, filter_: str) -> str:
    b = core.BANNERS[banner]
    params = [("sort", sort), ("filter", filter_), ("start", str(start)), ("nutrition", "false"),
              ("flags", "true"), ("substitute", "false"), ("extendedInfo", "false"),
              ("facetExcludeFilter", "true")]
    if keywords is not None:
        params.append(("keywords", keywords))
    if cat_id is not None:
        params.append(("catTreeId", cat_id))
    return f"{b.origin}/api/v5.0/products/{user_id}/{location}?{urlencode(params, quote_via=quote_plus)}"


# ---------------------------------------------------------------- product page


def _label_record(product: dict, banner: str, location: str) -> FoodRecord:
    record = core.record_from_product(product, None, banner, service_location=location, require_upc=False)
    # The price is on the page; the reader's "left out" note is for UPC lookups. The page's Brand line and
    # "Brand field" detail already say what the store-brand note says.
    site_brand = _text(product.get("brand"))
    brand_note = core.store_brand_note(banner, site_brand) if site_brand else None
    return replace(record, notes=[n for n in record.notes if not n.startswith("Price and stock") and n != brand_note])


def render_product_page(banner: str, product: dict, url: str, store: str, location: str) -> str:
    b = core.BANNERS[banner]
    record = _label_record(product, banner, location)  # its notes say what was made of the site's code
    price = _money(product.get("price"))
    regular = _money(product.get("regularPrice"))
    was = regular if regular and price and number(product.get("regularPrice")) > number(product.get("price")) else None
    offer = Offer(
        price=price,
        was_price=was,
        unit_price=_unit_price(product),
        store=store + "; the service location the site assigns when none is selected",
        availability=_availability(product),
        currency="USD",
        notes=_price_notes(product) + ["Price as the site returns it with no account; coupons are not applied."],
    )
    ext = product.get("extendedInfo") if isinstance(product.get("extendedInfo"), dict) else {}
    details: dict[str, str] = {"Product ID": str(product.get("prodId") or "-")}
    if path := _category_path(product, b.origin):
        details["Category"] = path
    if aisle := _text(product.get("aisle")):
        details["Aisle"] = aisle
    if maker := _text(ext.get("manufacturerName")):
        details["Manufacturer"] = maker
    site_brand = _text(product.get("brand"))
    brand = core.brand_of(product, banner, site_brand)
    if site_brand and brand != site_brand:
        details["Brand field"] = f'"{site_brand}", the site\'s name for its own label'
    stars = product.get("guidingStars")
    if isinstance(stars, int) and not isinstance(stars, bool) and stars >= 0:
        details["Guiding Stars"] = f"{stars} of 3"
    labels = []
    flags = _flags(product)
    for key, label in (("organic", "Organic"), ("privateLabel", "Store brand"), ("newArrival", "New arrival"),
                       ("bogo", "Buy one get one"), ("lowPriceEveryday", "Low price every day")):
        if flags.get(key) is True:
            labels.append(label)
    if product.get("ebtEligible") is True:
        labels.append("EBT eligible")
    if labels:
        details["Tags"] = ", ".join(labels)
    serving_count = _text((product.get("nutrition") or {}).get("servingsPerContainer"))
    if serving_count:
        details["Servings per container"] = serving_count
    extra: dict[str, str] = {}
    if directions := _text(ext.get("directions")):
        extra["Directions"] = directions
    if warnings := _text(ext.get("warnings")):
        extra["Warnings"] = warnings
    return render_product(
        record,
        url=url,
        name=_text(product.get("name")),
        brand=brand,
        size=_text(product.get("size")),
        upc=record.upc or None,
        offer=offer,
        description=_text(ext.get("detail")),
        details=details,
        extra_sections=extra,
        source=b.label,
    )


async def read_product(target: Target, url: str, reader: _Reader) -> dict:
    b = core.BANNERS[target.banner]
    if target.prod_id is None:
        return {"error": f"{b.label} product URLs end in a numeric product id (/product/<slug>/<id>); {url} does not"}
    where = f"{b.label} product {target.prod_id}"
    data = await reader.get(lambda uid, loc: core.product_info_url(target.banner, target.prod_id, loc, uid), where, url)
    resp = _response(data, where)
    products = resp.get("products")
    if not isinstance(products, list):
        raise SourceError(f"{where} returned a response without products")
    if not products:
        return {"error": f"{b.label} has no product {target.prod_id} at {reader.store} (HTTP 200 with no products): {url}"}
    product = products[0]
    # The API reads the id as a number: /product/01179 is product 1179, on the site's own page too.
    if not isinstance(product, dict) or core._parse_id(product.get("prodId")) != target.prod_id.lstrip("0"):
        raise SourceError(f"{where} answered with product {product.get('prodId') if isinstance(product, dict) else '?'}")
    if not _text(product.get("name")):
        raise SourceError(f"{where} has no name")
    return {"content": render_product_page(target.banner, product, url, reader.store, reader.location)}


# ---------------------------------------------------------------- listings


def _paging_url(url: str, start: int, *, keywords: str | None = None) -> str:
    """``url`` with fetchaller's own ``start`` offset set (the sites' pages ignore it), and a search's path keywords
    replaced by ``keywords`` when given: the suggestion the site read for an empty first page, which it never
    reads in place of a search asked at an offset."""
    parts = urlsplit(url)
    path = f"/product-search/{quote(keywords, safe='')}" if keywords else parts.path
    qs = [(k, v) for k, values in parse_qs(parts.query, keep_blank_values=True).items() if k != "start" for v in values]
    qs.append(("start", str(start)))
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(qs, quote_via=quote), ""))


def _row(banner: str, product: dict) -> ListingRow:
    b = core.BANNERS[banner]
    prod_id = product.get("prodId")
    name = _text(product.get("name")) or "-"
    upc, notes = _barcode(product)
    price = _money(product.get("price"))
    regular = _money(product.get("regularPrice"))
    was = regular if regular and price and number(product.get("regularPrice")) > number(product.get("price")) else None
    notes = list(notes) + _price_notes(product, brief=True)
    return ListingRow(
        name=name,
        url=f"{b.origin}/product/{prod_id}" if isinstance(prod_id, int) and not isinstance(prod_id, bool) else None,
        price=price,
        was_price=was,
        unit_price=_unit_price(product),
        size=_text(product.get("size")),
        brand=core.brand_of(product, banner, _text(product.get("brand")), short=True),
        upc=upc,
        sponsored=bool(product.get("sponsoredProductInfo")),
        availability=_availability(product),
        notes=notes,
    )


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _validate(target: Target, b: core.Banner) -> tuple[int, str, str] | dict:
    """(start, sort, filter) from the URL, or an error for a value the API would silently ignore."""
    start = 0
    if target.start is not None:
        if not (target.start.isascii() and target.start.isdecimal()):
            return {"error": f"start={target.start!r} is not an offset; offsets count rows from 0"}
        start = int(target.start)
    sort = target.sort or "bestMatch asc"
    if sort not in SORTS:
        return {"error": (f"{b.label}'s products API ignores a sort it does not know, so only "
                          f"{', '.join(repr(s) for s in sorted(SORTS))} are passed; got {sort!r}")}
    filter_ = target.filter or ""
    if filter_ and not _FILTER.match(filter_):
        return {"error": f"filter={filter_!r} is not read; only brands:<id>[,<id>] (brand ids from the site's own Brand filter) is"}
    return start, sort, filter_


async def read_listing(target: Target, url: str, reader: _Reader) -> dict:
    b = core.BANNERS[target.banner]
    checked = _validate(target, b)
    if isinstance(checked, dict):
        return checked
    start, sort, filter_ = checked
    keywords = target.keywords
    if target.kind == "search" and not keywords:
        return {"error": f"{b.label} search URLs carry the query in the path (/product-search/<keywords>); this one has none"}
    what = f"search {keywords!r}" if target.kind == "search" else f"category {target.cat_id}"
    where = f"{b.label} {what}"
    searched = keywords
    suggestion: str | None = None
    for attempt in range(2):
        try:
            data = await reader.get(
                lambda uid, loc: listing_url(target.banner, uid, loc, keywords=searched, cat_id=target.cat_id,
                                             start=start, sort=sort, filter_=filter_),
                where,
                url,
            )
        except core.NoContentError:
            return {"error": f"{b.label} has no rows at offset {start} for {what} (HTTP 204): that is past the end of its results"}
        resp = _response(data, where)
        products = resp.get("products")
        pagination = resp.get("pagination") if isinstance(resp.get("pagination"), dict) else {}
        if not isinstance(products, list):
            raise SourceError(f"{where} returned a response without products")
        suggested = _text(resp.get("suggestedKeywords"))
        if (not products and start == 0 and not filter_ and target.kind == "search"
                and suggested and suggested.lower() != (searched or "").lower() and attempt == 0):
            suggestion, searched = searched, suggested  # the site reads its own suggestion when a search is empty
            continue
        break
    total = _int(pagination.get("total"))
    rows_per_page = _int(pagination.get("rows")) or PAGE_ROWS
    if start > 0 and not products:
        return {"error": (f"{b.label} has no rows at offset {start} for {what}: it answers an offset past the end of its "
                          f"results with no products and a count of {total if total is not None else 'none'}")}
    category = resp.get("category") if isinstance(resp.get("category"), dict) else None
    if filter_ and total == 0:
        return {"error": (f"{b.label}'s {what} has no products with filter {filter_!r}: the filter matched nothing, and "
                          "the brand id may not exist" + (" in this category" if target.kind == "category" else "")
                          + ". Brand ids come from the site's own Brand filter")}
    if target.kind == "category" and (not category or total == 0):
        return {"error": (f"{b.label} has no category with tree id {target.cat_id} (it answered {total or 0} products and no "
                          f"category): {url}. Category ids come from the site's own browse-aisles links")}
    if total is None:
        raise SourceError(f"{where} answered without a product count")
    if total > 0 and not products:
        return {"error": f"{b.label} counts {total} products for {what} but returned none at offset {start}"}
    if target.kind == "category":
        title = f"{b.label}: {_text(category.get('categoryName')) or 'category ' + str(target.cat_id)}"
    else:
        title = f'{b.label} search: "{searched}"'
    notes = [
        f"Prices are for {reader.store}, the service location {b.label} assigns when none is selected; they and "
        "stock differ by store. Prices are USD, as the site returns them with no account (coupons not applied).",
        "Out-of-stock items are included and marked in Availability. The rows carry no label: fetch a row's link for "
        "ingredients and Nutrition Facts.",
        "The UPCs are the site's codes with their leading zeros and check digit restored.",
        f"{rows_per_page} rows per page; the start parameter in the next-page link is fetchaller's, the site ignores it.",
    ]
    if sort != "bestMatch asc":
        notes.append(f"Sorted by {sort!r}.")
    elif target.kind == "search":
        notes.append("Rows are in the site's relevance order (best match).")
    else:
        notes.append("Rows are in the site's default order (best match) and include the category's subcategories.")
    if filter_:
        notes.append(f"Filtered to {filter_!r}.")
    if suggestion:
        notes.append(f"{b.label} found nothing for {suggestion!r} and suggested {searched!r}; as the site does, the "
                     "results shown are for the suggestion.")
    elif target.kind == "search" and total == 0:
        notes.append(f"{b.label}'s catalogue holds no product matching this query at this store, and it suggested no other term.")
    next_start = start + rows_per_page
    has_next = next_start < total
    if has_next and len(products) != rows_per_page:
        notes.append(f"This page holds {len(products)} rows where the site counts {rows_per_page}; rows may be missing.")
    listing = Listing(
        title=title,
        kind=target.kind,  # type: ignore[arg-type]
        source=f"{b.label} products API ({b.host})",
        store=reader.store,
        rows=[_row(target.banner, p) for p in products if isinstance(p, dict)],
        total=total,
        page=start // rows_per_page + 1 if start % rows_per_page == 0 else None,
        page_size=rows_per_page,
        first_row=start + 1,
        next_url=_paging_url(url, next_start, keywords=searched if suggestion else None) if has_next else None,
        notes=notes,
        query=searched if target.kind == "search" else None,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    b = core.BANNERS[target.banner]
    if target.kind == "unserved":
        return {"error": (f"{b.label}'s {target.why} is not read: that page draws from services fetchaller does not read, "
                          "and its HTML is an app shell with no data. Fetch a product, a /product-search/<keywords> "
                          "or a /browse-aisles/categories/1/categories/<id>-<name> URL")}
    if browser_solver is None:
        return {"error": (f"{b.label} ({b.host}) is behind DataDome bot protection, which only the server's browser solver "
                          "(BrowserSolver) can clear, and no solver is available here, so the page cannot be read")}
    deadline = time.monotonic() + timeout
    reader = _Reader(target.banner, browser_solver, deadline)
    try:
        await reader.warm()
        if target.kind == "product":
            return await read_product(target, url, reader)
        return await read_listing(target, url, reader)
    except SourceError as exc:
        log(f"{target.banner} {target.kind}: {exc}")
        return {"error": str(exc)}


register(SiteHandler("ahold", frozenset(_HOSTS), matches, handle, cold_solve=True))
