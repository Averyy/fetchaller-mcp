"""Shoppers Drug Mart (www.shoppersdrugmart.ca): product, category, brand, collection and search pages.

A Loblaw company, but not on the PC Express BFF the grocery banners share: ``api.pcexpress.ca`` answers a
shoppers ``Site-Banner`` with "Invalid banner value" (measured 2026-12-07). The site is its own Next.js app
(SSR, ``__NEXT_DATA__``) over ``api.shoppersdrugmart.ca/beauty/v2``, and Akamai gates both hosts.

The two hosts are read differently. The **product API** needs no browser: it serves wafer on macOS at once, and
refuses a session that says Linux once, after which wafer's one identity change (to Safari) is served (wafer's
measurement, 2026-12-24). So products are read there first (``direct``, ``max_rotations=1``), and only a refusal
there goes to the page. That read's timeout is short (10 s) to leave the page its share of the caller's time.
**Pages** (listings, and that product fallback) go through the server's browser solver, whose solved session's
cookies also clear an API call. The server's ``sdui`` listing calls are not served by the public API (HTTP 404
``UnknownResource``, 2026-12-24), so listings have no browser-free route.

- **Product** ``/<slug>/p/<base code>?variantCode=<UPC>``: the page's ``viewDefinition`` is the answer of
  ``GET /beauty/v2/shoppersdrugmart/product/variantProduct/<UPC>/details?province=ON``: price, sale,
  description, ``ingredients`` and ``featuresBenefit``/``howToApply`` (text, on some items), stock level, images.
  ``GET .../product/baseProduct/<base code>/details`` adds breadcrumbs, the size unit and promotions. The API
  needs the public client key the site's bundle sends (``x-apikey``). Without ``variantCode``, the base record
  names the variants and the first is read. The older page's ``viewDefinition`` is that answer, key for key; the
  "modernized" page (``hybridViewDefinition``, served from 2026-12-09) carries only the product's name, brand and
  url, so on the fallback route the API is then read in the solved session. **Nutrition Facts are never
  text**: they are, at best, one of the gallery photos, so the page says so and lists the photos.
- **Category** ``/shop/categories/.../c/<id>``, **collection** ``/shop/collections/<slug>/c/<id>`` and **brand**
  ``/shop/<brand>/c/<CODE>``: the page's SSR of ``sdui/category|brands/<id>``, 36 tiles a page, ``?page=N``,
  ``?sort=``, filters as the site's own parameters. Tiles carry the UPC (``productId``), price, was-price,
  badges and rating but no size.
- **Search** ``/search?text=<q>&lang=en``. The site's own box sends ``text``; ``q`` is **silently redirected to
  the home page** by the site, so it is read as ``text`` and said so.

Traps, each of which fails by rendering something plausible:

- Search ranks, never filters: "zzqxjv" answers "500 results" (ZzzQuil and the like), and a common word counts
  499-500, the search's cap. Rows with none of the query words are marked and a count of 499+ is "at least".
- Only the API's own ``productNotFound`` means there is no such product; any other 400 or 404 is a refusal or a
  moved path, and goes to the page.
- A past-the-end ``page`` and an unknown category answer 200 with "No products available"; a missing product
  answers 200 with a null ``viewDefinition``. All three are errors here, never an empty result.
- The page's ``isLast``/``hasMore`` flags contradict each other; the page count is ``ceil(total / 36)``.
- Some search words are the site's own redirects: "flyer" answers a view definition holding only
  ``searchRedirectData`` (to ``/flyer``), which is reported as the redirect, never as a changed layout.
- A price is per store and the site shows none with no store selected: the product API is asked for Ontario
  (``province=ON``, which the page sends itself) and ``stock.stockLevel`` is whatever it reports with no store.
- Some ingredient strings arrive as double-encoded UTF-8 ("â€ " for a dagger); repaired when the round trip
  is exact, otherwise left as given.
"""

from __future__ import annotations

import html as html_lib
import json
import math
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from ... import ratelimit
from .._base import MIN_REQUEST_BUDGET, SourceError, log, store_date, without_query
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import site_code
from ._http import Transport

HOSTS = ("www.shoppersdrugmart.ca", "shoppersdrugmart.ca")
ORIGIN = "https://www.shoppersdrugmart.ca"
API = "https://api.shoppersdrugmart.ca/beauty/v2/shoppersdrugmart"
# The public client key the site's own bundle sends with every API call.
API_KEY = "r3kEMAxRsQQtyjXiIJOTFNN75vcsJFxH"
API_HEADERS = {"Accept": "application/json", "Origin": ORIGIN, "Referer": f"{ORIGIN}/", "x-apikey": API_KEY,
               "language": "en"}
PAGE_SIZE = 36
SEARCH_CAP = 500  # observed 2026-12-07: "chocolate" 499, a nonsense word 500
STORE = (
    "Shoppers Drug Mart online (Ontario, the province the site's page sends with no store selected; "
    "no store selected, so in-store prices and store stock are not read)"
)
STORE_TZ = "America/Toronto"  # the prices are Ontario's: sale dates are Ontario calendar days

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Shoppers Drug Mart", limiter, timeout=30, solver_first=True)  # Akamai refuses plain reads
direct = Transport("Shoppers Drug Mart", limiter, timeout=10, max_rotations=1)

_PRODUCT = re.compile(r"^/(?P<slug>[^/]+)/p/(?P<base>[A-Za-z0-9_-]+)/?$")
_LISTING = re.compile(r"^/shop/(?:[^?#]+/)?c/(?P<code>[^/?#]+)/?$")
_SEARCH = re.compile(r"^/search/?$")
# Parameters the page's own navigation and tracking add; they change nothing about the rows.
_IGNORED_PARAMS = {"nav", "icid", "cmpid", "dclid", "gclid", "fbclid", "lang", "variantcode"}
_RESERVED = {"page", "sort", "text", "q"}


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "collection" | "brand" | "search" | "unserved"
    slug: str = ""
    code: str = ""  # product base code or listing code
    variant: str = ""
    query: str = ""
    page: int = 1
    params: tuple[tuple[str, str], ...] = ()  # sort and filters, in order, passed to the site
    path: str = ""
    problem: str | None = None
    q_alias: bool = False


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    qs = {}
    for key, value in pairs:
        qs.setdefault(key, value)
    if found := _PRODUCT.match(path):
        if found["slug"] in ("shop", "page", "health", "search"):
            return None
        variant = (qs.get("variantCode") or "").strip()
        return Target("product", slug=found["slug"], code=found["base"], variant=variant, path=path.rstrip("/"))
    is_listing = _LISTING.match(path)
    is_search = _SEARCH.match(path)
    if not is_listing and not is_search:
        if path.startswith("/shop/") or path == "/shop":
            return Target("unserved", problem=(
                f"{path} is not a product listing: fetchaller reads /shop/.../c/<id> category, collection and "
                "brand pages, /search and product pages"
            ))
        return None
    page = 1
    raw_page = qs.get("page", "")
    if raw_page:
        if not raw_page.isdecimal() or int(raw_page) < 1:
            return Target("unserved", problem=f"page={raw_page!r} is not a page number; pages count from 1")
        page = int(raw_page)
    params = tuple(
        (k, v) for k, v in pairs
        if k.lower() not in _RESERVED and k.lower() not in _IGNORED_PARAMS and not k.lower().startswith("utm_")
    )
    sort = qs.get("sort")
    if sort:
        params = (("sort", sort), *params)
    if is_search:
        alias = "text" not in qs and "q" in qs
        query = " ".join((qs.get("text") or qs.get("q") or "").split())
        if not query:
            return Target("unserved", problem="a Shoppers Drug Mart search needs a query (/search?text=...)")
        return Target("search", query=query, page=page, params=params, path="/search", q_alias=alias)
    route = path.rstrip("/")
    kind = "collection" if route.startswith("/shop/collections/") else "category" if route.startswith("/shop/categories/") else "brand"
    return Target(kind, code=is_listing["code"], page=page, params=params, path=route)


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- helpers


def _repair(text: str) -> str:
    """Double-encoded UTF-8 ("â€ " for a dagger) back to its text when the round trip is exact."""
    if not re.search("[ÂÃâ][\u0080-¿Œ-™]", text):
        return text
    try:
        fixed = text.encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text
    return fixed


def _plain(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = re.sub(r"(?i)<br\s*/?>|</br>|</p>|</li>", "\n", value)
    text = re.sub(r"<[^>]+>", "", text)
    lines = [" ".join(html_lib.unescape(_repair(line)).replace("•", "-").split()) for line in text.split("\n")]
    return "\n\n".join(line for line in lines if line) or None


def _trim(value) -> str:
    """A size the API sends as "46.0" -> "46"."""
    return re.sub(r"\.0+$", "", str(value))


def _variant_size(option: dict) -> str:
    """A variant's size and unit, or "" when the site gives no size."""
    if option.get("size") in (None, ""):
        return ""
    return f"{_trim(option['size'])} {option.get('unit') or ''}".strip()


def _money(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return f"${value:,.2f}"


def _shown_price(value) -> str | None:
    """A tile's display price with its cents: the site writes a whole-dollar price as "$6". Text that is not a
    plain dollar figure is kept as the site wrote it."""
    text = str(value or "").strip()
    found = re.fullmatch(r"\$(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?", text)
    if not found:
        return text or None
    return _money(float(found[1].replace(",", "") + "." + (found[2] or "0")))


def _reviews(count) -> str:
    return f"{count} review{'' if count == 1 else 's'}"


def _next_data(page_html: str) -> dict:
    found = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page_html, re.S)
    if not found:
        raise SourceError("Shoppers Drug Mart answered a page with no __NEXT_DATA__ (not the storefront page)")
    try:
        data = json.loads(found.group(1))
    except ValueError:
        raise SourceError("Shoppers Drug Mart's __NEXT_DATA__ is not JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("props"), dict):
        raise SourceError("Shoppers Drug Mart's __NEXT_DATA__ has an unexpected shape")
    return data


def _page_props(data: dict) -> dict:
    props = data["props"].get("pageProps")
    if not isinstance(props, dict):
        raise SourceError("Shoppers Drug Mart's page data carries no pageProps")
    return props


async def _page(url: str, *, deadline: float, browser_solver, where: str) -> dict:
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where=where)
    if resp.status_code == 404:
        raise SourceError(f"Shoppers Drug Mart has no page {url} (HTTP 404)")
    if resp.status_code >= 400:
        raise SourceError(f"Shoppers Drug Mart answered HTTP {resp.status_code} for {url}")
    return _next_data(resp.text or "")


def _code(code) -> tuple[str | None, str | None]:
    """(UPC, note) of the site's item code: a manufacturer's barcode whose check digit holds, or None and
    what the code is instead (a PLU, a store code, or an item code that is no barcode)."""
    text = str(code or "").strip()
    if not text:
        return None, None
    if not text.isdecimal():
        return None, None
    judged = site_code(text)
    return judged.upc, judged.note


# ---------------------------------------------------------------- product page


def _gallery(images) -> list[str]:
    seen: dict[int, str] = {}
    for image in images if isinstance(images, list) else []:
        if isinstance(image, dict) and image.get("format") == "size1600" and image.get("imageType") == "GALLERY":
            index = image.get("galleryIndex")
            if isinstance(index, int) and isinstance(image.get("url"), str):
                seen.setdefault(index, image["url"])
    return [seen[i] for i in sorted(seen)]


def _date(value) -> str | None:
    """A sale or promotion instant as the Ontario calendar day it falls on (the prices are Ontario's); the
    site's 2099 end means none."""
    if isinstance(value, str) and value and not value.startswith("2099"):
        return store_date(value, STORE_TZ) or value
    return None


def render_product_page(item: dict, base: dict | None, base_note: str | None, target: Target, url: str) -> str:
    name = _plain(item.get("name"))
    if not name:
        raise SourceError("Shoppers Drug Mart's product record carries no name")
    sku = str(item.get("code") or "")
    code = sku.removeprefix("SDM_")
    upc, code_note = _code(code)
    price, effective, special = item.get("price") or {}, item.get("effectivePrice") or {}, item.get("specialPrice") or {}
    now = effective.get("value") if isinstance(effective, dict) and effective.get("value") is not None else (
        price.get("value") if isinstance(price, dict) else None)
    regular = price.get("value") if isinstance(price, dict) else None
    was = regular if isinstance(regular, (int, float)) and isinstance(now, (int, float)) and regular > now else None
    notes: list[str] = []
    end = _date(special.get("endDate") if isinstance(special, dict) else None)
    if was is not None and end:
        notes.append(f"Sale price ends {end} ({STORE_TZ}).")
    if item.get("taxInfo"):
        notes.append(f"Tax: {item['taxInfo']}.")
    points = item.get("baseOptimumPoints")
    if isinstance(points, int) and points:
        notes.append(f"PC Optimum: {points} base points.")
    if item.get("bonusOptimumPointsText"):
        notes.append(f"PC Optimum offer: {_plain(item['bonusOptimumPointsText'])}")
    for promo in (base or {}).get("promotions") or []:
        if isinstance(promo, dict) and promo.get("enabled") and promo.get("title"):
            span = (f" ({_date(promo.get('startDate')) or '-'} to {_date(promo.get('endDate')) or '-'}, {STORE_TZ})"
                    if promo.get("endDate") else "")
            notes.append(f"Promotion: {_plain(promo['title'])}{span}.")
    stock = item.get("stock") if isinstance(item.get("stock"), dict) else {}
    level = stock.get("stockLevel")
    out = item.get("isOutOfStock")
    if out is None:
        avail = "-"
    else:
        avail = "Out of stock online" if out else "In stock online"
        if isinstance(level, int) and not isinstance(level, bool):
            avail += f" (stock level {level}, no store selected)"
    badges = [b.get("name") for b in item.get("multiBadges") or item.get("badges") or [] if isinstance(b, dict) and b.get("name")]
    if badges:
        avail += "; " + ", ".join(badges)
    if item.get("purchasable") is False:
        avail += "; not purchasable"
    offer = Offer(price=_money(now), was_price=_money(was), store=STORE, availability=avail, notes=notes)

    size = None
    options = ((base or {}).get("variantsSummary") or {}).get("variantOptions") or []
    for option in options:
        if isinstance(option, dict) and str(option.get("code")) == code and option.get("size"):
            size = f"{_trim(option['size'])} {option.get('unit') or ''}".strip()
    if size is None and item.get("size"):
        size = f"{_trim(item['size'])} (unit not given)"
    crumbs = " > ".join(c["name"] for c in (base or {}).get("breadCrumbs") or [] if isinstance(c, dict) and c.get("name"))
    details = {
        **({} if upc else {"UPC": f"- (the site's item code is {code or '-'}: {code_note or 'not a valid barcode'})"}),
        "Item code": code or "-",
        "Category": crumbs or ("- (not read)" if base_note else "-"),
    }
    ratings = (base or {}).get("ratings")
    if isinstance(ratings, dict) and ratings.get("averageRating") is not None:
        details["Rating"] = f"{ratings['averageRating']} ({_reviews(ratings.get('reviewCount', 0))})"
    if base_note:
        details["Not read"] = f"category, size unit, rating, promotions and other variants ({base_note})"
    if len(options) > 1:
        details["Variants"] = ", ".join(
            f"{o.get('code')} ({_variant_size(o)})" if _variant_size(o) else str(o.get("code"))
            for o in options if isinstance(o, dict)
        )

    ingredients = _plain(item.get("ingredients"))
    if ingredients:
        ingredients = re.sub(r"(?i)^ingredients\s*:\s*", "", ingredients).replace("\n\n", " ")
    sections: dict[str, str] = {}
    features = _plain(item.get("featuresBenefit"))
    if features:
        sections["Features and benefits"] = features
    how = _plain(item.get("howToApply"))
    if how:
        sections["Directions and warnings"] = how
    photos = _gallery(item.get("images"))
    which = (f"one of its {len(photos)} product photos" if len(photos) > 1 else "its one product photo")
    label_photo = "the site gives Nutrition Facts as text for no item" + (
        f"; any label is {which}, listed under Product photos and not read" if photos
        else ", and this item has no product photo")
    if photos:
        sections["Product photos"] = "\n".join(f"- Photo {i + 1}: {u}" for i, u in enumerate(photos))
    description = _plain(item.get("description"))
    if description and description.strip() == name.strip():
        description = None
    rating = item.get("ratings")
    if isinstance(rating, dict) and "Rating" not in details and rating.get("averageRating") is not None:
        details["Rating"] = f"{rating['averageRating']} ({_reviews(rating.get('reviewCount', 0))})"
    return render_product(
        None, url=url, name=name, brand=_plain(item.get("brandName")), size=size, upc=upc,
        ingredients=ingredients, offer=offer, description=description, details=details,
        extra_sections=sections, source="Shoppers Drug Mart", label_photo=label_photo,
    )


def _has_record(item) -> bool:
    return isinstance(item, dict) and bool(item.get("code"))


def _modernized(props: dict) -> bool:
    """The site's modernized product page (``hybridViewDefinition``, live 2026-12-09): its ``viewDefinition`` only
    names the product (name, brand, url) and the browser fetches the record from the variantProduct API."""
    return isinstance(props.get("hybridViewDefinition"), dict)


async def _variant(variant: str, *, deadline: float, browser_solver) -> dict | None:
    """The variantProduct API record, which the older page carried as its ``viewDefinition``; None when the API
    has none for ``variant`` (HTTP 400 or 404)."""
    resp = await transport.get(
        f"{API}/product/variantProduct/{quote(variant)}/details?province=ON", deadline=deadline,
        browser_solver=browser_solver, where="Shoppers Drug Mart product API", headers=API_HEADERS,
    )
    if resp.status_code in (400, 404):
        log(f"shoppers variant API: HTTP {resp.status_code} for {variant}: {(resp.text or '')[:200]!r}")
        return None
    if resp.status_code != 200:
        log(f"shoppers variant API: HTTP {resp.status_code} for {variant}: {(resp.text or '')[:200]!r}")
        raise SourceError(f"Shoppers Drug Mart's product API answered HTTP {resp.status_code} for {variant}")
    try:
        parsed = json.loads(resp.text or "")
    except ValueError:
        raise SourceError(f"Shoppers Drug Mart's product API answered {variant} with something other than JSON") from None
    return parsed if isinstance(parsed, dict) else None


async def _base(code: str, *, deadline: float, browser_solver, via: Transport) -> tuple[dict | None, str | None]:
    """The base-product record (breadcrumbs, size unit, variants, promotions), or why it was not read."""
    try:
        resp = await via.get(
            f"{API}/product/baseProduct/{quote(code)}/details", deadline=deadline,
            browser_solver=browser_solver, where="Shoppers Drug Mart product API", headers=API_HEADERS,
        )
        if resp.status_code != 200:
            # The page is still rendered without this record; the log keeps the answer's start for diagnosis.
            log(f"shoppers product API: HTTP {resp.status_code} for {code}: {(resp.text or '')[:200]!r}")
            return None, f"the product API answered HTTP {resp.status_code} for {code}"
        parsed = json.loads(resp.text or "")
    except (SourceError, ValueError) as exc:
        log(f"shoppers product API: {code} not read: {exc}")
        return None, f"not read: {exc}"
    if not isinstance(parsed, dict) or "variantsSummary" not in parsed:
        log(f"shoppers product API: no base record for {code}")
        return None, "the product API answered no base record"
    return parsed, None


async def _direct(path: str, code: str, *, deadline: float) -> dict | None:
    """One product record from the API with no browser; None when the API says it has no such product. Any other
    answer is a SourceError, which sends the read to the page."""
    resp = await direct.get(
        f"{API}/product/{path}", deadline=deadline, where="Shoppers Drug Mart product API", headers=API_HEADERS,
    )
    if resp.status_code == 200:
        try:
            parsed = json.loads(resp.text or "")
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
        raise SourceError(f"Shoppers Drug Mart's product API answered {code} with something other than a JSON record")
    log(f"shoppers product API: HTTP {resp.status_code} for {code}: {(resp.text or '')[:200]!r}")
    if resp.status_code in (400, 404) and '"productNotFound"' in (resp.text or ""):
        return None
    raise SourceError(f"Shoppers Drug Mart's product API answered HTTP {resp.status_code} for {code}")


def _product_url(target: Target, variant: str) -> str:
    query = f"?variantCode={quote(variant)}" if variant else ""
    return f"{ORIGIN}/{quote(target.slug)}/p/{quote(target.code)}{query}"


def _variant_codes(base: dict | None) -> list[str]:
    options = ((base or {}).get("variantsSummary") or {}).get("variantOptions") or []
    return [str(o["code"]) for o in options if isinstance(o, dict) and o.get("code")]


def _first_variant_notice(codes: list[str]) -> str:
    return f"The URL names no variantCode; this is the first of {len(codes)} variant(s) the site lists ({codes[0]})."


def _no_product(target: Target, why: str) -> dict:
    variant = f" variant {target.variant}" if target.variant else ""
    return {"error": f"Shoppers Drug Mart has no product {target.code}{variant} ({why})"}


def _product_result(item: dict, base: dict | None, base_note: str | None, notice: str | None,
                    target: Target, url: str) -> dict:
    code = str(item["code"]).removeprefix("SDM_")
    if target.variant and code != target.variant:
        return {"error": f"Shoppers Drug Mart answered variant {code} for the requested variant {target.variant}"}
    try:
        content = render_product_page(item, base, base_note, target, url)
    except SourceError as exc:
        return {"error": str(exc)}
    if notice:
        head, _, rest = content.partition("\n\n")
        content = f"{head}\n\n> {notice}\n\n{rest}"
    return {"content": content, "partial": True} if base_note else {"content": content}


async def _product_from_api(target: Target, *, deadline: float) -> dict:
    """The product from the API alone. SourceError when the API does not give it and the page might."""
    variant, base, base_note, notice = target.variant, None, None, None
    missing = "its product API has no record of it"
    if not variant:
        base = await _direct(f"baseProduct/{quote(target.code)}/details", target.code, deadline=deadline)
        if base is None:
            return _no_product(target, missing)
        codes = _variant_codes(base)
        if not codes:
            raise SourceError(f"Shoppers Drug Mart's product API lists no variant for {target.code}")
        variant, notice = codes[0], _first_variant_notice(codes)
    item = await _direct(f"variantProduct/{quote(variant)}/details?province=ON", variant, deadline=deadline)
    if item is None:
        return _no_product(target, missing)
    if not _has_record(item):
        raise SourceError(f"Shoppers Drug Mart's product API answered {variant} with no product record")
    if base is None:
        base, base_note = await _base(target.code, deadline=deadline, browser_solver=None, via=direct)
    return _product_result(item, base, base_note, notice, target, _product_url(target, variant))


async def _product_from_page(target: Target, *, deadline: float, browser_solver) -> dict:
    url = _product_url(target, target.variant)
    data = await _page(url, deadline=deadline, browser_solver=browser_solver, where="Shoppers Drug Mart product page")
    props = _page_props(data)
    item, modernized = props.get("viewDefinition"), _modernized(props)
    base, base_note, notice = None, None, None
    if not _has_record(item) and not target.variant:
        # Without ?variantCode= the page names no product. The base record lists the variants; read the first.
        base, base_note = await _base(target.code, deadline=deadline, browser_solver=browser_solver, via=transport)
        codes = _variant_codes(base)
        if codes:
            url, notice = _product_url(target, codes[0]), _first_variant_notice(codes)
            if modernized:
                item = await _variant(codes[0], deadline=deadline, browser_solver=browser_solver)
            else:
                data = await _page(url, deadline=deadline, browser_solver=browser_solver,
                                   where="Shoppers Drug Mart product page")
                item = _page_props(data).get("viewDefinition")
    elif not _has_record(item) and modernized:
        item = await _variant(target.variant, deadline=deadline, browser_solver=browser_solver)
    if not _has_record(item):
        return _no_product(target, "its product API has no record of it" if modernized
                           else "its page answers HTTP 200 with no product record")
    if base is None:
        base, base_note = await _base(target.code, deadline=deadline, browser_solver=browser_solver, via=transport)
    return _product_result(item, base, base_note, notice, target, url)


async def read_product(target: Target, *, deadline: float, browser_solver) -> dict:
    try:
        return await _product_from_api(target, deadline=deadline)
    except SourceError as exc:
        first = str(exc)
    log(f"shoppers product: the API without a browser did not give it: {first}")
    if browser_solver is None:
        raise SourceError(f"{first}. No browser solver is configured, so the product page was not tried")
    try:
        result = await _product_from_page(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        result = {"error": str(exc)}
    if "error" in result:
        raise SourceError(f"{first}. Then the product page, through the browser solver: {result['error']}")
    return result


# ---------------------------------------------------------------- listing pages


def _sections(props: dict, target: Target | None = None) -> tuple[dict, dict]:
    result = props.get("viewDefinitionResults")
    view = result.get("viewDefinition") if isinstance(result, dict) else None
    jump = view.get("searchRedirectData") if isinstance(view, dict) else None
    if isinstance(jump, dict) and jump.get("isRedirectEnabled") and jump.get("sdmRedirectUrl"):
        # The site's search sends some words to a page of its own ("flyer" -> /flyer, 2026-12-10): no product list.
        what = f"the search {target.query!r}" if target is not None and target.kind == "search" else "this request"
        raise SourceError(f"Shoppers Drug Mart redirects {what} to {jump['sdmRedirectUrl']}, which is not a product "
                          "listing; nothing was read")
    if not isinstance(view, dict):
        redirect = result.get("redirect") if isinstance(result, dict) else None
        if isinstance(redirect, dict):
            raise SourceError(f"Shoppers Drug Mart redirected the request to {redirect.get('destination')!r} instead of answering it")
        raise SourceError("Shoppers Drug Mart's page carries no view definition (its layout changed, or this is not a listing)")
    sections = ((view.get("layout") or {}).get("sections")) if isinstance(view.get("layout"), dict) else None
    if not isinstance(sections, dict):
        raise SourceError("Shoppers Drug Mart's listing page carries no layout sections")
    return view, sections


def _components(sections: dict, name: str, component: str) -> list[dict]:
    section = sections.get(name)
    return [c for c in (section.get("components") if isinstance(section, dict) else None) or []
            if isinstance(c, dict) and c.get("componentId") == component]


def _headline(sections: dict) -> str | None:
    for comp in _components(sections, "headlineSection", "headerGroupComponent"):
        text = ((comp.get("data") or {}).get("headline") or {}).get("text")
        if isinstance(text, str) and text.strip():
            return _plain(text)
    return None


def tile_row(tile: dict) -> ListingRow:
    pricing = tile.get("pricing") if isinstance(tile.get("pricing"), dict) else {}
    title = _plain(tile.get("title")) or "-"
    brand = _plain(tile.get("brand"))
    link = tile.get("link")
    item = str(tile.get("productId") or tile.get("articleNumber") or "")
    upc, code_note = _code(item)
    notes: list[str] = []
    if item and not upc:
        notes.append(code_note or f"item {item} (not a valid barcode)")
    deal = tile.get("deal")
    if isinstance(deal, dict) and deal.get("text"):
        notes.append(str(deal["text"]))
    if tile.get("pcoDeal"):
        notes.append(f"PC Optimum: {_plain(tile['pcoDeal'])}")
    badge = tile.get("productBadge")
    if isinstance(badge, dict) and badge.get("text"):
        notes.append(str(badge["text"]))
    ratings = tile.get("ratings")
    if isinstance(ratings, dict) and ratings.get("average_rating") is not None:
        notes.append(f"rated {ratings['average_rating']} ({_reviews(ratings.get('review_count', 0))})")
    if tile.get("isVariant"):
        notes.append("has variants")
    stock = str(tile.get("textBadge") or "").strip()
    indicator = (tile.get("inventoryIndicator") or {}).get("indicatorId") if isinstance(tile.get("inventoryIndicator"), dict) else None
    availability = "Out of stock" if stock == "out-of-stock" else stock or (f"Available (inventory indicator {indicator})" if indicator else None)
    return ListingRow(
        name=title, url=f"{ORIGIN}{link}" if isinstance(link, str) and link.startswith("/") else None,
        price=_shown_price(pricing.get("displayPrice")), was_price=_shown_price(pricing.get("wasPrice")), size=None,
        brand=brand, upc=upc, sponsored=bool(tile.get("sponsored") or tile.get("isSponsored")),
        availability=availability, notes=notes,
    )


def _applied(sections: dict, params: tuple[tuple[str, str], ...]) -> list[str]:
    """Notes saying which sort and filters the page itself echoes as applied."""
    notes = []
    for comp in _components(sections, "sortsSection", "sortsComponent"):
        picked = [s for s in (comp.get("data") or {}).get("sorts") or [] if isinstance(s, dict) and s.get("selected")]
        if picked:
            notes.append(f"Sort applied by the site: {', '.join(str(s.get('name')) for s in picked)}.")
        asked_sort = next((v for k, v in params if k == "sort"), None)
        if asked_sort and asked_sort not in [s.get("code") for s in picked]:
            notes.append(f"The URL asked for sort={asked_sort!r} but the page applied a different order: these rows are not in that order.")
    selected: dict[str, list[str]] = {}
    for comp in _components(sections, "filtersSection", "filtersComponent"):
        for group in (comp.get("data") or {}).get("filterGroups") or []:
            if isinstance(group, dict):
                names = [v.get("name") for v in group.get("values") or [] if isinstance(v, dict) and v.get("selected")]
                if names:
                    selected[str(group.get("code"))] = [str(n) for n in names]
    for code, names in selected.items():
        notes.append(f"Filter applied by the site: {code} = {', '.join(names)}.")
    asked = {k for k, _ in params if k != "sort"}
    for key in sorted(asked - set(selected)):
        notes.append(f"Parameter {key!r} was sent but the page does not show it as an applied filter; the rows may be unfiltered.")
    return notes


def _page_url(target: Target, page: int) -> str:
    pairs = list(target.params)
    if target.kind == "search":
        pairs = [("text", target.query), ("lang", "en"), *pairs]
    if page > 1:
        pairs.append(("page", str(page)))
    query = urlencode(pairs, quote_via=quote)
    return f"{ORIGIN}{target.path}" + (f"?{query}" if query else "")


def render_listing_page(data: dict, target: Target) -> dict:
    props = _page_props(data)
    view, sections = _sections(props, target)
    grids = _components(sections, "mainContentCollection", "productGridComponent")
    tiles = [t for g in grids for t in (g.get("data") or {}).get("productTiles") or [] if isinstance(t, dict)]
    heading = _headline(sections)  # the page's own H1; a blank one is the site's answer for an unknown id
    what = {"category": "category", "collection": "collection", "brand": "brand", "search": "search"}[target.kind]
    label = target.query if target.kind == "search" else (heading or target.code)
    if not tiles:
        none_text = any(
            isinstance(c.get("data"), dict) and "No products" in str((c["data"].get("headline") or c["data"]).get("text", ""))
            for c in _components(sections, "mainContentCollection", "headerGroupComponent")
        )
        if target.kind != "search" and not heading:
            return {"error": f"Shoppers Drug Mart has no {what} {target.code!r}: its page answers HTTP 200 with a blank heading and 'No products available'"}
        if target.page > 1:
            return {"error": (
                f"Shoppers Drug Mart {what} {label!r} has no page {target.page} ('No products available'); "
                "fetch page 1 for the count"
            )}
        if target.kind == "search":
            return {"error": f"Shoppers Drug Mart returned no products for the search {target.query!r}"}
        return {"error": f"Shoppers Drug Mart lists no products in {what} {label!r}" + (" ('No products available')" if none_text else "")}
    pagination = (grids[0].get("data") or {}).get("pagination") if grids else None
    total = pagination.get("totalResults") if isinstance(pagination, dict) else None
    if isinstance(total, bool) or not isinstance(total, int):
        return {"error": "Shoppers Drug Mart's product grid carries no result count"}
    size = pagination.get("pageSize") if isinstance(pagination.get("pageSize"), int) else PAGE_SIZE
    shown_page = pagination.get("pageNumber")
    if isinstance(shown_page, int) and shown_page != target.page:
        return {"error": f"Shoppers Drug Mart answered page {shown_page} for the requested page {target.page}"}
    pages = max(1, math.ceil(total / size))
    floor = target.kind == "search" and total >= SEARCH_CAP - 1
    notes = _applied(sections, target.params)
    if target.kind == "search":
        notes.insert(0, "A result count of 499-500 is the search's cap, not a count of matches.")
        if target.q_alias:
            notes.append("The URL used q=; the site's own search takes text= and sends q= to its home page, so text= was read.")
    if target.kind == "brand":
        notes.append("Brand listing: every row is by this brand.")
    notes.append("Rows carry no size; prices are the site's online price with no store selected. Page URLs are fetchaller's: ?page=N.")
    listing = Listing(
        title=f"Shoppers Drug Mart {what}: {label}", kind="search" if target.kind == "search" else "category",
        source="Shoppers Drug Mart (storefront page data; Akamai-cleared by the browser solver)",
        store=STORE, rows=[tile_row(t) for t in tiles], total=total, page=target.page,
        page_size=size, first_row=(target.page - 1) * size + 1,
        next_url=_page_url(target, target.page + 1) if target.page < pages else None,
        notes=notes, total_is_floor=floor, query=target.query if target.kind == "search" else None,
    )
    return {"content": render_listing(listing)}


async def read_listing(target: Target, *, deadline: float, browser_solver) -> dict:
    url = _page_url(target, target.page)
    data = await _page(url, deadline=deadline, browser_solver=browser_solver, where=f"Shoppers Drug Mart {target.kind} page")
    return render_listing_page(data, target)


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    if deadline - time.monotonic() < MIN_REQUEST_BUDGET:
        return {"error": "Shoppers Drug Mart: the timeout leaves no time for a request"}
    if target.kind == "unserved":
        return {"error": f"Shoppers Drug Mart: {target.problem}"}
    if browser_solver is None and target.kind != "product":
        return {"error": (
            "Shoppers Drug Mart sits behind Akamai, which refuses a plain request on its pages; a listing is read "
            "through the server's browser solver, and none is configured"
        )}
    try:
        if target.kind == "product":
            return await read_product(target, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"shoppers {target.kind}: {without_query(str(exc), getattr(target, 'query', None))}")
        return {"error": str(exc)}



register(SiteHandler("shoppers", frozenset(HOSTS), matches, handle, cold_solve=True))
