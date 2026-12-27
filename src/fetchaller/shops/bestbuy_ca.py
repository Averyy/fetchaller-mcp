"""Best Buy Canada (bestbuy.ca): search, category and product pages from the site's own JSON feeds.

Listings read ``/api/v2/json/search`` plus one ``/ecomm-api/availability/products`` call for the page's SKUs;
products read ``/api/v2/json/product/<sku>``. Prices are for Ontario, the region the site's own code uses when
none is chosen. Traps: the feed ignores an unknown category id and answers the whole catalogue, so every row must
carry the id; a redirected keyword answers ``redirectUrl`` and no products; search rows have no stock status and no
``sellerId`` (the availability service gives it); the product feed's ``isPurchasable`` stays true on a sold-out item,
its rating is null (so the rating comes from a search for the SKU) and its ``SaleEndDate`` is a UTC-7 clock; the
feed puts a few products above the rows of a price sort, unflagged; matching is loose; marketplace sellers are mixed in; spec labels and groups are the site's own (its "Weight" can be
a shipping weight).
"""

from __future__ import annotations

import html
import json
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit

from .. import ratelimit
from ..food._base import SourceError, log, store_date, without_query
from ..food.listing import Listing, ListingRow, render_listing
from ..food.page import SiteHandler, register
from ..food.sites._http import Transport
from ..food.upc import site_code
from ..food.words import visible

SITE = "https://www.bestbuy.ca"
HOSTS = frozenset({"www.bestbuy.ca", "bestbuy.ca"})
SEARCH_FEED = f"{SITE}/api/v2/json/search"
PRODUCT_FEED = f"{SITE}/api/v2/json/product/"
AVAILABILITY = f"{SITE}/ecomm-api/availability/products"
AVAILABILITY_TYPE = "application/vnd.bestbuy.standardproduct.v1+json"
REGION = "ON"
STORE = "Ontario (ON), the region the site uses when none is chosen; prices in Canadian dollars"
PAGE_SIZE = 24
OWN_SELLER = "bbyca"
ZONE = "America/Toronto"
PRODUCT_CLOCK = timezone(timedelta(hours=-7))
DESCRIPTION_LIMIT = 3000
SORTS = {
    "bestMatch": None,
    "priceLowToHigh": ("price", "asc"),
    "priceHighToLow": ("price", "desc"),
    "highestRated": ("rating", "desc"),
}
STOCK = {
    "InStock": "In stock online",
    "InStockOnlineOnly": "In stock online (not sold in stores)",
    "SoldOutOnline": "Sold out online",
}
IGNORED_QUIETLY = frozenset({"icmp", "intl", "gclid", "gbraid", "wbraid", "fbclid", "msclkid"})

_SEARCH = re.compile(r"^/(?:en-ca/search|fr-ca/(?:chercher|search))/?$", re.I)
_CATEGORY = re.compile(r"^/(?:en-ca/category|fr-ca/categorie)/([^/]+)/([A-Za-z0-9_]+)/?$", re.I)
_PRODUCT = re.compile(r"^/(?:en-ca/product|fr-ca/produit)/(?:[^/]+/)?(\d+)/?$", re.I)

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Best Buy Canada", limiter)


@dataclass(frozen=True)
class Target:
    kind: str
    french: bool
    url: str
    sku: str = ""
    query: str = ""
    path: str = ""
    category: str = ""
    slug: str = ""
    sort: str = ""
    page: int = 1
    notes: tuple[str, ...] = ()
    problem: str = ""
    followed: bool = False


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or host not in HOSTS:
        return None
    french = parts.path.lower().startswith("/fr-ca/")
    if found := _PRODUCT.match(parts.path):
        return Target("product", french, url, sku=found[1])
    category = _CATEGORY.match(parts.path)
    if not category and not _SEARCH.match(parts.path):
        return None
    params = dict(parse_qsl(parts.query))
    query = "" if category else " ".join(params.get("search", "").split())
    path = params.get("path", "")
    if not category and not query and not path:
        return None
    raw_page = params.get("page", "1")
    if not re.fullmatch(r"[1-9]\d{0,5}", raw_page):
        return Target("unserved", french, url, problem=f"page={raw_page!r} is not a page number; pages count from 1")
    notes = []
    sort = params.get("sort", "")
    if sort and sort not in SORTS:
        notes.append(f"sort={sort} is not one of the site's sorts ({', '.join(SORTS)}) and was not applied.")
        sort = ""
    known = {"page", "path", "sort"} | (set() if category else {"search"})
    ignored = sorted(k for k in params if k not in known and k not in IGNORED_QUIETLY and not k.startswith("utm_"))
    if ignored:
        notes.append(f"URL parameters not applied: {', '.join(ignored)}.")
    return Target(
        "category" if category else "search", french, url, query=query, path=path, sort=sort, page=int(raw_page),
        slug=category[1] if category else "", category=category[2] if category else "", notes=tuple(notes),
    )


def matches(url: str) -> bool:
    return parse_url(url) is not None


def _money(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return f"${value:,.2f}"


def _was(item: dict) -> str | None:
    regular, sale = item.get("regularPrice"), item.get("salePrice")
    if isinstance(regular, (int, float)) and isinstance(sale, (int, float)) and regular > sale > 0:
        return _money(regular)
    return None


def _seller_id(item: dict, service_id: str | None = None) -> str | None:
    seller = item.get("seller")
    found = item.get("sellerId") or (seller.get("id") if isinstance(seller, dict) else None) or service_id
    return str(found) if found else None


def _seller(item: dict, service_id: str | None = None) -> str | None:
    seller = item.get("seller")
    if isinstance(seller, dict) and seller.get("name"):
        return seller["name"]
    found = _seller_id(item, service_id)
    if found is None:
        return None
    return "Best Buy" if found == OWN_SELLER else f"Marketplace seller {found}"


def _sale_end(item: dict) -> str | None:
    value = item.get("SaleEndDate", item.get("saleEndDate"))
    if not value or item.get("hideSaleEndDate"):
        return None
    instant = value
    if isinstance(value, str):
        try:
            instant = datetime.strptime(value, "%Y-%m-%d %I:%M:%S %p").replace(tzinfo=PRODUCT_CLOCK).isoformat()
        except ValueError:
            pass
    day = store_date(instant, ZONE)
    return f"{day} (Toronto date)" if day else f"{value} (as the site writes it)"


def _text(fragment) -> str:
    if not isinstance(fragment, str):
        return ""
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</ul>|</h\d>", "\n", fragment)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    lines = (visible(line) for line in text.split("\n"))
    return "\n".join(line for line in lines if line and line != "-")


def _name(item: dict) -> str:
    return visible(html.unescape(str(item.get("name") or ""))) or "-"


def _link(sku: str, french: bool) -> str:
    return f"{SITE}/{'fr-ca/produit' if french else 'en-ca/product'}/{sku}"


async def _call(url: str, *, deadline: float, browser_solver, referer: str, where: str,
                missing: str | None = None) -> dict:
    resp = await transport.request("GET", url, deadline=deadline, browser_solver=browser_solver, where=where,
                                   referer=referer)
    if resp.status_code == 404 and missing:
        raise SourceError(missing)
    if resp.status_code != 200:
        raise SourceError(f"{where} answered HTTP {resp.status_code}")
    try:
        data = json.loads(resp.text.lstrip("\ufeff"))
    except ValueError:
        raise SourceError(f"{where} answered something that is not JSON") from None
    if not isinstance(data, dict):
        raise SourceError(f"{where} answered JSON of an unexpected shape")
    return data


async def _search_feed(params: dict, french: bool, **call) -> dict:
    query = {"lang": "fr-CA" if french else "en-CA", "currentRegion": REGION, **params}
    data = await _call(f"{SEARCH_FEED}?{urlencode(query)}", **call)
    if not isinstance(data.get("products"), list) or not isinstance(data.get("total"), int):
        raise SourceError(f"{call['where']} answered without a product list and total")
    return data


async def _stock(skus: list[str], **call) -> tuple[dict[str, str], dict[str, str]]:
    query = urlencode({"accept": AVAILABILITY_TYPE, "skus": "|".join(skus)})
    data = await _call(f"{AVAILABILITY}?{query}", **call)
    stock, sellers = {}, {}
    for entry in data.get("availabilities") or []:
        if not isinstance(entry, dict):
            continue
        sku, shipping = str(entry.get("sku")), entry.get("shipping")
        if entry.get("sellerId"):
            sellers[sku] = str(entry["sellerId"])
        if isinstance(shipping, dict) and (status := shipping.get("status")):
            stock[sku] = STOCK.get(status, f"Site status: {status}")
    if not stock:
        raise SourceError(f"{call['where']} answered with no stock status for these SKUs")
    return stock, sellers


def _row(item: dict, french: bool, stock: dict[str, str], sellers: dict[str, str]) -> ListingRow:
    sku = str(item.get("sku") or "")
    notes = []
    was = _was(item)
    if was and (ends := _sale_end(item)):
        notes.append(f"sale ends {ends}")
    if ehf := item.get("ehf"):
        notes.append(f"plus {_money(ehf)} environmental handling fee")
    for flag, label in (("isPreorderable", "pre-order"), ("isClearance", "clearance"),
                        ("isInStoreOnly", "in-store only")):
        if item.get(flag):
            notes.append(label)
    return ListingRow(
        name=_name(item), url=_link(sku, french) if sku else None, price=_money(item.get("salePrice")),
        was_price=was, sku=sku or None, query_text=sku or None, seller=_seller(item, sellers.get(sku)),
        availability=stock.get(sku), notes=notes,
    )


def _next_url(target: Target) -> str:
    given = {"search": target.query, "path": target.path, "sort": target.sort, "page": str(target.page + 1)}
    return f"{SITE}{urlsplit(target.url).path}?{urlencode({k: v for k, v in given.items() if v})}"


async def _follow(target: Target, location: str, *, deadline: float, browser_solver) -> tuple[str, bool]:
    url = urljoin(SITE, location)
    led = parse_url(url)
    said = f'Best Buy Canada redirects the search "{target.query}" to {url}'
    if target.followed or led is None or led.kind == "unserved":
        raise SourceError(f"{said}, which is not followed here; fetch that address")
    if led.kind == "product":
        content, partial = await read_product(led, deadline=deadline, browser_solver=browser_solver)
        return f"{said}; that product is shown.\n\n{content}", partial
    notes = [*target.notes, f"{said}; that page is shown."]
    if target.path:
        notes.append(f"The search's own filter was not applied to it (path={target.path}); add it to that address.")
    notes += [note.replace("URL parameters", "Parameters of that address") for note in led.notes]
    led = replace(led, page=target.page, sort=target.sort or led.sort, followed=True, notes=tuple(notes))
    return await read_listing(led, deadline=deadline, browser_solver=browser_solver)


async def read_listing(target: Target, *, deadline: float, browser_solver) -> tuple[str, bool]:
    what = "category" if target.kind == "category" else "search"
    call = {"deadline": deadline, "browser_solver": browser_solver, "referer": target.url.split("#", 1)[0]}
    params: dict = {"pageSize": PAGE_SIZE, "page": target.page}
    if target.category:
        params["categoryid"] = target.category
    if target.query:
        params["query"] = target.query
    if target.path:
        params["path"] = target.path
    if order := SORTS.get(target.sort):
        params["sortBy"], params["sortDir"] = order
    params |= {"include": "facets, redirects", "noProductOnRedirect": "true"}
    data = await _search_feed(params, target.french, where=f"Best Buy Canada {what} feed", **call)
    if target.query and (location := data.get("redirectUrl")):
        return await _follow(target, str(location), deadline=deadline, browser_solver=browser_solver)
    items = [p for p in data["products"] if isinstance(p, dict)]
    total = data["total"]
    notes = list(target.notes)

    if target.category:
        if any(target.category not in (p.get("categoryIds") or []) for p in items):
            raise SourceError(
                f"Best Buy Canada has no category {target.category}: its feed ignored the id and answered "
                f"{total:,} products from outside it"
            )
        if not total and not target.path:
            raise SourceError(f"Best Buy Canada's feed lists nothing under category id {target.category}")
        name = next((p.get("categoryName") for p in items
                     if p.get("primaryParentCategoryId") == target.category and p.get("categoryName")), None)
        title = f"Best Buy Canada category: {name or unquote(target.slug).replace('-', ' ')}"
        if not total:
            notes.append(f"The feed returned nothing, so whether category {target.category} exists could not be "
                         "confirmed: an unknown id shows only in the rows the feed answers.")
        notes.append("Each colour or configuration is its own row and counted; the site's own category page "
                     "groups some of them into one card, so its count and page numbers can differ.")
    else:
        title = f'Best Buy Canada search: "{target.query}"' if target.query else "Best Buy Canada filtered list"
    notes.append("The feed's ranking and total move between requests, so another page of this list can repeat "
                 "rows from this one and give a different total.")

    if target.path:
        notes.append(f"The URL's filter was sent to the feed: path={target.path}")
        if not total:
            notes.append("The filtered list is empty. A filter value the site does not know also matches nothing.")
    if order:
        notes.append(f"Sorted by the site: {target.sort}.")
        if target.sort == "highestRated":
            notes.append("The site's rating order is not strictly by average rating.")

    stock: dict[str, str] = {}
    sellers: dict[str, str] = {}
    partial = False
    if skus := [str(p["sku"]) for p in items if p.get("sku")]:
        try:
            stock, sellers = await _stock(skus, where="Best Buy Canada availability service", **call)
            notes.append("Availability is online (shipped) stock; stores are not checked.")
            if missing := sum(1 for sku in skus if sku not in stock):
                partial = True
                log(f"Best Buy Canada availability service left out {missing} of {len(skus)} SKUs")
                notes.append(f"The availability service gave no stock status for {missing} of {len(skus)} rows; "
                             "each product page gives it.")
        except SourceError as exc:
            partial = True
            log(without_query(str(exc), target.query))
            notes.append(f"Stock could not be read ({exc}); each product page gives it. Sellers the search feed "
                         'does not name show "-".')

    content = render_listing(Listing(
        title=title, kind=what, source="Best Buy Canada (the site's search feed)", store=STORE,
        rows=[_row(p, target.french, stock, sellers) for p in items], total=total, page=target.page, page_size=PAGE_SIZE,
        next_url=_next_url(target) if items and target.page < (data.get("totalPages") or 0) else None,
        notes=notes, query=target.query or None, query_every=True, query_fields=("SKU",), shop=True,
        price_order=order[1] if order and order[0] == "price" else None,
    ))
    return content, partial


async def _rating(sku: str, french: bool, **call) -> tuple[str, bool]:
    try:
        data = await _search_feed({"pageSize": 8, "page": 1, "query": sku}, french,
                                  where="Best Buy Canada search feed", **call)
    except SourceError as exc:
        log(str(exc))
        return f"- (could not be read: {exc})", True
    row = next((p for p in data["products"] if isinstance(p, dict) and str(p.get("sku")) == sku), None)
    if row is None:
        return "-", False
    count, score = row.get("customerRatingCount"), row.get("customerRating")
    if count == 0:
        return "no ratings yet", False
    if not count or score is None:
        return "-", False
    return f"{score:g} out of 5 ({count:,} rating{'s' if count != 1 else ''})", False


def _online(availability: dict) -> tuple[str, bool | None]:
    status = availability.get("onlineAvailability")
    orderable = availability.get("isAvailableOnline")
    if status == "SoldOut":
        return "Sold out online", False
    if orderable is True:
        words = {"InStock": "In stock online", "OnlineOnly": "In stock online (not sold in stores)"}
        return words.get(status, f"Can be ordered online (site status: {status or '-'})"), True
    if orderable is False:
        return f"Cannot be ordered online (site status: {status or '-'})", False
    return "-", None


def _specifications(specs) -> list[str]:
    groups: dict[str, list[str]] = {}
    for spec in specs or []:
        if not isinstance(spec, dict):
            continue
        name, value = visible(html.unescape(str(spec.get("name") or ""))), _text(str(spec.get("value") or ""))
        if name and value != "Header":
            groups.setdefault(visible(spec.get("group") or ""), []).append(f"- {name}: {value or '-'}".replace("\n", " "))
    lines = []
    for group, entries in groups.items():
        lines += ["", f"### {group or 'General'}", *entries]
    return ["", "## Specifications", *lines] if lines else []


def render_product(data: dict, rating: str, french: bool) -> str:
    sku = str(data.get("sku"))
    availability = data.get("availability") if isinstance(data.get("availability"), dict) else {}
    stock, orderable = _online(availability)
    price = _money(data.get("salePrice")) or "-"
    was = _was(data)
    if orderable is False:
        price += f" - {stock.upper()}: this price cannot be ordered online now"
    lines = [f"# {_name(data)}", "", f"- **Price:** {price}"]
    if was:
        lines.append(f"- **Was:** {was}")
        if ends := _sale_end(data):
            lines.append(f"- **Sale ends:** {ends}")
    if ehf := data.get("ehf"):
        lines.append(f"- **Environmental handling fee:** {_money(ehf)} extra")
    seller = _seller(data)
    seller_id = _seller_id(data)
    named = seller is not None and not seller.startswith("Marketplace seller ")
    marketplace = named and (data.get("isMarketplace") or seller_id not in (None, OWN_SELLER))
    code = site_code(data.get("upcNumber"))
    barcode = (code.upc or "-") + (f" ({code.note})" if code.note else "")
    lines += [
        f"- **Online availability:** {stock}",
        f"- **Sold by:** {visible(seller) or '-'}{' (marketplace seller)' if marketplace else ''}",
        f"- **Brand:** {visible(data.get('brandName')) or '-'}",
        f"- **Model:** {visible(data.get('modelNumber')) or '-'}",
        f"- **SKU:** {sku}",
        f"- **UPC:** {barcode}",
        f"- **Rating:** {rating}",
        f"- **Region:** {STORE}",
        "- **Source:** Best Buy Canada's product feed",
        f"- **URL:** {data.get('productUrl') or _link(sku, french)}",
    ]
    description = "\n\n".join(filter(None, (_text(data.get("shortDescription")), _text(data.get("longDescription")))))
    if description:
        if len(description) > DESCRIPTION_LIMIT:
            description = description[:DESCRIPTION_LIMIT].rsplit(" ", 1)[0] + " [description cut here]"
        lines += ["", "## Description", "", description]
    lines += _specifications(data.get("specs"))
    box = data.get("whatsInTheBox")
    if isinstance(box, list) and box:
        items = html.unescape(";".join(str(b) for b in box)).split(";")
        lines += ["", "## In the box", "", *(f"- {visible(item)}" for item in items if visible(item))]
    return "\n".join(lines) + "\n"


async def read_product(target: Target, *, deadline: float, browser_solver) -> tuple[str, bool]:
    call = {"deadline": deadline, "browser_solver": browser_solver, "referer": target.url.split("#", 1)[0]}
    query = urlencode({"lang": "fr-CA" if target.french else "en-CA", "currentRegion": REGION})
    data = await _call(
        f"{PRODUCT_FEED}{target.sku}?{query}", where="Best Buy Canada product feed",
        missing=f"Best Buy Canada has no product with SKU {target.sku} (its product feed answered HTTP 404)", **call,
    )
    if str(data.get("sku")) != target.sku or not data.get("name"):
        raise SourceError(f"Best Buy Canada product feed did not answer with product {target.sku}")
    rating, partial = await _rating(target.sku, target.french, **call)
    return render_product(data, rating, target.french), partial


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.kind == "unserved":
        return {"error": f"Best Buy Canada: {target.problem}."}
    deadline = time.monotonic() + timeout
    read = read_product if target.kind == "product" else read_listing
    try:
        content, partial = await read(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(without_query(str(exc), target.query))
        return {"error": str(exc)}
    return {"content": content, "partial": True} if partial else {"content": content}


register(SiteHandler(name="bestbuy_ca", hosts=HOSTS, matches=matches, handler=handle))
