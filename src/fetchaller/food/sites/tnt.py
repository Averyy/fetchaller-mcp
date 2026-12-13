"""T&T Supermarket (www.tntsupermarket.com): product, category and search pages of its Magento PWA.

Measured 2026-12-07 with plain wafer, no challenge. The site is a Magento PWA Studio app: every page
is an empty shell (``<div id="root">``) and the browser draws it from Magento's GraphQL endpoint,
``POST /graphql``, so the HTML is never read. The request shapes are the page bundles' own queries
(``getProductDetailForProductPage``, ``GetCategories``, ``ProductSearch``, ``storeConfigCached``).

- **Product** ``/<url_key>.html``, **category** ``/<url_path>.html`` (``/product-categories/...``,
  ``/weekly-special-er.html``) and **search** ``/search.html?query=``. One request answers a ``.html``
  path as either product or category (``products(filter: url_key)`` and ``categoryList(filters:
  url_path)`` in one document, plus ``route`` to say what an unknown path is).
- Language prefixes ``/eng`` ``/fr`` ``/chs`` ``/cht`` pick the store view (``default`` ``fr`` ``cn``
  ``cnt``, the ``store`` header the site sends).

Traps, each of which fails by rendering something plausible:

- **Prices are per store and the URL names none.** Magento answers ``X-Prefered-Store-Code`` and
  ``X-Postcode``; the same product was $17.99 for ``WS`` and $15.87 for ``UV`` and with no header.
  The bundle sends ``WS`` until ``storeConfigCached`` loads, then that config's ``default_source_code``
  (``UV``) and ``default_postcode`` (``L3T``), so those are read from the config (cached an hour), sent,
  and named in every output.
- **Sold by weight.** ``uom_type`` 2 products are priced per ``weight_uom`` (lb): ``final_price`` is the
  per-lb price and ``regularPrice`` is a placeholder (0.01), so it is never read. The title carries the
  approximate package weight, ``isShowPricePerKg`` the per-kg price.
- **No label text.** The description is images (a ``-Spec-`` image for private label), ``more_infomation``
  holds only the size, and there is no UPC, brand or ingredient field. The page says so and lists the
  image URLs; it never renders them as though read. The SKU is T&T's item number, not a barcode.
- Magento's search ranks with fuzzy matching: the listing marks rows with none of the query words. Every
  read is the page's own ``POST /graphql``, sent with that page as Referer. A listing
  serves at most 10000 results (the search window); pages past it are reported.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ._http import Transport

HOSTS = ("www.tntsupermarket.com", "tntsupermarket.com")
ORIGIN = "https://www.tntsupermarket.com"
GRAPHQL = f"{ORIGIN}/graphql"
MEDIA_BASE = f"{ORIGIN}/media/catalog/product"
SEARCH_WINDOW = 10000  # Magento's search result window: page * size may not pass it
FALLBACK_SOURCE, FALLBACK_POSTCODE, FALLBACK_PAGE_SIZE = "UV", "L3T", 35  # the 2026-12-07 config values
CONFIG_TTL = 3600.0

# store view per URL language prefix (the bundle's own hreflang prefixes and ``store`` header values)
STORE_VIEWS = {"": "default", "eng": "default", "fr": "fr", "chs": "cn", "cht": "cnt"}
LANGUAGES = {"default": "English", "fr": "French", "cn": "Simplified Chinese", "cnt": "Traditional Chinese"}

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("T&T Supermarket", limiter)

_CONFIG: dict[str, tuple[float, dict]] = {}

CONFIG_QUERY = "query TntConfig { storeConfigCached { store_code default_postcode default_source_code grid_per_page } }"

_ROW_FIELDS = """
    sku name type_id url_key url_suffix stock_status size_label uom_type weight_uom was_price
    show_price_average_weight { isShowAverageWeight isShowPricePerLb isShowPricePerKg }
    price_range { minimum_price { final_price { currency value } } }
    product_tags_v2 { auto_tags { code text } event_tag { text } }
"""
_LISTING = "items {" + _ROW_FIELDS + "} page_info { total_pages current_page } total_count"

PAGE_QUERY = """
query TntPage($key: String!, $path: String!, $url: String!, $page: Int!, $size: Int!) {
  route(url: $url) { type relative_url redirect_code }
  products(filter: { url_key: { eq: $key } }) { items {
    id sku name type_id url_key url_suffix stock_status size_label uom_type weight_uom was_price
    promotion_date use_after_sale_price is_pre_order_product availability_schedule_text
    show_price_average_weight { isShowAverageWeight isShowPricePerLb isShowPricePerKg }
    price_range { minimum_price { final_price { currency value } } }
    price_notice { fee tax }
    more_infomation { code label value }
    new_description { html list { label value type } }
    description { html } short_description { html } product_description
    media_gallery_entries { file media_type disabled }
    breadcrumbs { label url }
    review_count review { review_avg_score review_total_rating review_total_vote }
    product_tags_v2 { auto_tags { code text } event_tag { text description } }
  } }
  categoryList(filters: { url_path: { eq: $path } }) {
    id name url_path url_suffix
    children { id name url_path url_suffix }
    products(pageSize: $size, currentPage: $page) { @LISTING@ }
  }
}
""".replace("@LISTING@", _LISTING)

CMS_QUERY = """
query TntCms($id: String!) { cmsPage(identifier: $id) { identifier title content_heading content } }
"""

SEARCH_QUERY = """
query TntSearch($q: String!, $page: Int!, $size: Int!) {
  products(search: $q, pageSize: $size, currentPage: $page) { @LISTING@ }
}
""".replace("@LISTING@", _LISTING)


@dataclass(frozen=True)
class Target:
    kind: str  # "page" (a product or category) | "search" | "unserved"
    path: str = ""  # catalogue path without the language prefix or .html
    query: str = ""
    page: int = 1
    prefix: str = ""
    store_view: str = "default"
    problem: str | None = None
    notes: tuple[str, ...] = ()


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = unquote(parts.path or "/")
    prefix = ""
    found = re.match(r"^/(eng|fr|chs|cht)(?=/)", path)
    if found:
        prefix, path = found.group(1), path[len(found.group(0)):]
    if not path.endswith(".html") or path.startswith(("/customer/", "/checkout")) or path.endswith("sw_iframe.html"):
        return None
    store_view = STORE_VIEWS[prefix]
    page, notes = 1, []
    raw_page = (qs.get("page") or [""])[0]
    if raw_page:
        if not raw_page.isdecimal() or int(raw_page) < 1:
            return Target("unserved", problem=f"page={raw_page!r} is not a page number; pages count from 1")
        page = int(raw_page)
    ignored = sorted(k for k in qs if k not in ("page", "query", "q"))
    if ignored:
        notes.append(f"The URL's {', '.join(ignored)} parameter{'s' if len(ignored) > 1 else ''} (sort or filter) "
                     f"{'are' if len(ignored) > 1 else 'is'} not applied; rows are in the site's default order.")
    if path == "/search.html":
        query = " ".join(((qs.get("query") or qs.get("q") or [""])[0]).split())
        if not query:
            return Target("unserved", problem="a T&T search needs a query (/search.html?query=...)")
        return Target("search", query=query, page=page, prefix=prefix, store_view=store_view, notes=tuple(notes))
    return Target("page", path=path[1:-5], page=page, prefix=prefix, store_view=store_view, notes=tuple(notes))


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- transport


def _money(value) -> str | None:
    try:
        return f"${float(value):.2f}"
    except (TypeError, ValueError):
        return None


async def _graphql(query: str, variables: dict, *, store_view: str, source: str | None, postcode: str | None,
                   deadline: float, browser_solver, referer: str) -> dict:
    """One query, sent as the page ``referer`` sends it (every read here is that page's own call)."""
    headers = {"Content-Type": "application/json", "store": store_view}
    if source:
        headers.update({
            "X-Prefered-Store-Code": source, "X-Pickup-Store-Code": "", "X-Current-Shipping-Method": "delivery",
            "X-SID": "", "X-Postcode": postcode or "",
        })
    resp = await transport.request(
        "POST", GRAPHQL, deadline=deadline, browser_solver=browser_solver, where="T&T Supermarket GraphQL",
        headers=headers, body=json.dumps({"query": query, "variables": variables}), referer=referer,
    )
    if resp.status_code >= 400:
        raise SourceError(f"T&T Supermarket's GraphQL answered HTTP {resp.status_code}")
    try:
        body = json.loads(resp.text or "")
    except ValueError:
        raise SourceError("T&T Supermarket's GraphQL did not answer with JSON") from None
    if not isinstance(body, dict):
        raise SourceError("T&T Supermarket's GraphQL answered with something other than an object")
    return body


async def _config(store_view: str, *, deadline: float, browser_solver, referer: str) -> dict:
    """The site's own defaults (store source, postcode, rows per page), read once an hour."""
    cached = _CONFIG.get(store_view)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    try:
        body = await _graphql(CONFIG_QUERY, {}, store_view=store_view, source=None, postcode=None,
                              deadline=deadline, browser_solver=browser_solver, referer=referer)
        cfg = (body.get("data") or {}).get("storeConfigCached") or {}
        source, postcode, size = cfg.get("default_source_code"), cfg.get("default_postcode"), cfg.get("grid_per_page")
        if not (isinstance(source, str) and source and isinstance(postcode, str) and postcode):
            _check_errors(body, "store config query")
            raise SourceError("the store config carries no default store source or postcode")
        size = size if isinstance(size, int) and not isinstance(size, bool) and size > 0 else FALLBACK_PAGE_SIZE
        result = {"source": source, "postcode": postcode, "size": size, "note": None}
        _CONFIG[store_view] = (time.monotonic() + CONFIG_TTL, result)
        return result
    except SourceError as exc:
        log(f"tnt config: {exc}")
        note = (f"The site's store config could not be read ({exc}); the 2026-12-07 defaults "
                f"({FALLBACK_SOURCE}, {FALLBACK_POSTCODE}) were used.")
    return {"source": FALLBACK_SOURCE, "postcode": FALLBACK_POSTCODE, "size": FALLBACK_PAGE_SIZE, "note": note}


def store_label(cfg: dict) -> str:
    return (f"T&T online, delivery to postcode {cfg['postcode']}, store source {cfg['source']} (the site's default "
            "with none chosen); prices and stock vary by store source and postcode")


# ---------------------------------------------------------------- text helpers


def html_text(fragment) -> str:
    """Plain text of an HTML fragment; images carry no text and are dropped."""
    if not isinstance(fragment, str):
        return ""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", fragment)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>|</tr>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "- ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text).replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _size(item: dict) -> str | None:
    label = (item.get("size_label") or "").strip()
    if re.search(r"\d", label):
        return label
    tail = re.search(r"\(([^()]*\d[^()]*)\)\s*$", item.get("name") or "")
    return tail.group(1).strip() if tail else None


def _final_price(item: dict) -> float | None:
    try:
        return float(item["price_range"]["minimum_price"]["final_price"]["value"])
    except (KeyError, TypeError, ValueError):
        return None


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def price_fields(item: dict) -> tuple[str | None, str | None, str | None, list[str]]:
    """(price, was price, unit price, notes). A weight-priced item's final price is per ``weight_uom``."""
    final = _final_price(item)
    price = _money(final)
    notes: list[str] = []
    unit_price = None
    if item.get("uom_type") == 2:
        uom = (item.get("weight_uom") or "lb").strip().lower() or "lb"
        if price:
            price += f"/{uom}"
        notes.append(f"Sold by weight: the price is per {uom} and the weight in the name is approximate.")
        kg = (item.get("show_price_average_weight") or {}).get("isShowPricePerKg")
        if _number(kg) and kg:
            unit_price = f"{_money(kg)}/kg"
    was = item.get("was_price")
    was_price = _money(was) if _number(was) and final is not None and was > final else None
    if price and not _simple(item):
        # Magento's minimum_price is the cheapest option's: never one item's price.
        price, was_price = f"from {price}", None
        notes.append(f"A {item['type_id']} product with options: the price is the cheapest option's.")
    return price, was_price, unit_price, notes


def _simple(item: dict) -> bool:
    return item.get("type_id") in (None, "simple")


def _availability(item: dict) -> str | None:
    status = item.get("stock_status")
    if not isinstance(status, str):
        return None
    return {"IN_STOCK": "In stock", "OUT_OF_STOCK": "Out of stock"}.get(status, status.replace("_", " ").capitalize())


def _tags(item: dict) -> list[str]:
    tags = item.get("product_tags_v2") or {}
    out = [t["text"] for t in tags.get("auto_tags") or [] if isinstance(t, dict) and t.get("text")]
    event = tags.get("event_tag")
    if isinstance(event, dict) and event.get("text"):
        out.append(event["text"])
    return out


def _site(prefix: str) -> str:
    return ORIGIN + (f"/{prefix}" if prefix else "")


def _item_url(item: dict, prefix: str) -> str | None:
    key = item.get("url_key")
    return f"{_site(prefix)}/{quote(key)}{item.get('url_suffix') or '.html'}" if key else None


def _page_url(base: str, params: dict[str, str], page: int) -> str:
    query = dict(params)
    if page > 1:
        query["page"] = str(page)
    return base + ("?" + "&".join(f"{k}={quote(v)}" for k, v in query.items()) if query else "")


# ---------------------------------------------------------------- product


def render_product_page(item: dict, url: str, cfg: dict, target: Target) -> str:
    price, was_price, unit_price, notes = price_fields(item)
    if not _simple(item):
        notes.append(f"This is a {item['type_id']} product: its options are not itemised here.")
    if item.get("is_pre_order_product"):
        notes.append("Pre-order product.")
    if item.get("availability_schedule_text"):
        notes.append(f"Availability: {item['availability_schedule_text']}")
    tags = _tags(item)
    if tags:
        notes.append("Tags: " + ", ".join(tags))
    if cfg.get("note"):
        notes.append(cfg["note"])
    offer = Offer(price=price, was_price=was_price, unit_price=unit_price, store=store_label(cfg),
                  availability=_availability(item), notes=notes)

    details: dict[str, str] = {"UPC": "-", "Item number (SKU)": str(item.get("sku") or "-")}
    for entry in item.get("more_infomation") or []:
        if isinstance(entry, dict) and entry.get("code") != "size_label" and entry.get("value"):
            details[str(entry.get("label") or entry.get("code") or "Info")] = str(entry["value"])
    crumbs = [" ".join(c["label"].split()) for c in item.get("breadcrumbs") or []
              if isinstance(c, dict) and c.get("label")][:-1]
    if crumbs:
        details["Category"] = " > ".join(crumbs)
    if item.get("review_count"):
        details["Rating"] = f"{(item.get('review') or {}).get('review_avg_score')} from {item['review_count']} review(s)"
    if target.store_view != "default":
        details["Language"] = LANGUAGES.get(target.store_view, target.store_view) + " store view"

    new = item.get("new_description") or {}
    images = [e for e in new.get("list") or [] if isinstance(e, dict) and e.get("value")]
    prose = "\n\n".join(t for t in (
        html_text(item.get("product_description")), html_text(item.get("short_description")),
        html_text((item.get("description") or {}).get("html")), html_text(new.get("html")),
    ) if t)
    prose = "\n\n".join(dict.fromkeys(prose.split("\n\n")))
    gallery = [e for e in item.get("media_gallery_entries") or [] if isinstance(e, dict) and not e.get("disabled")]
    label = ("T&T Supermarket publishes no UPC, ingredients or Nutrition Facts as text for this item (the SKU is "
             "T&T's own item number, not a barcode)")
    sections: dict[str, str] = {}
    if images:
        specs = [e for e in images if "spec" in str(e.get("label", "")).lower()]
        label += (f"; its description is {len(images)} image(s)"
                  + (f", {len(specs)} of them a specification image" if specs else "")
                  + ", which carry the package panels and are not read.")
        sections["Description images (not read)"] = "\n".join(f"- {e['value']}" for e in images)
    elif gallery:
        label += f"; its {len(gallery)} product photo(s) may show the package panels, which are images and are not read."
        sections["Product photos (not read)"] = "\n".join(
            f"- {MEDIA_BASE}{e['file']}" for e in gallery if isinstance(e.get("file"), str))
    else:
        label += "."
    return render_product(
        None, url=url, name=item.get("name"), size=_size(item), offer=offer, description=prose or None,
        details=details, extra_sections={"Label": label, **sections}, source="T&T Supermarket",
    )


# ---------------------------------------------------------------- listings


def listing_row(item: dict, prefix: str) -> ListingRow:
    price, was_price, unit_price, price_notes = price_fields(item)
    notes = ["sold by weight"] if item.get("uom_type") == 2 else []
    if not _simple(item):
        notes += price_notes[-1:]
    if item.get("sku"):
        notes.append(f"item {item['sku']}")
    notes += _tags(item)
    name = item.get("name") or "-"
    return ListingRow(
        name=name, url=_item_url(item, prefix), price=price, was_price=was_price, unit_price=unit_price,
        size=_size(item), availability=_availability(item), notes=notes,
    )


def _check_errors(body: dict, what: str) -> None:
    """Raise Magento's own message if it answered ``errors``; called once the data the caller needs is absent.

    A data object is no sign the query was served: Magento answers a resolver error beside one whose fields are
    null (``{"errors": [...], "data": {"products": null}}``, tnt_search_past_end.json, 2026-12-09).
    """
    errors = body.get("errors")
    if errors:
        message = "; ".join(str(e.get("message")) for e in errors if isinstance(e, dict))[:200]
        raise SourceError(f"T&T Supermarket's {what} was refused: {message or 'GraphQL error'}")


def _past_the_end(body: dict, what: str, page: int, size: int) -> str | None:
    """The site's own answer for a page past the end of a listing, as an error message."""
    for err in body.get("errors") or []:
        message = str(err.get("message", "")) if isinstance(err, dict) else ""
        low = message.lower()
        if "currentpage" in low or "result window" in low or "pagination" in low:
            return f"T&T Supermarket has no page {page} of {what} at {size} rows per page (Magento: {message[:160]})"
    return None


def _build_listing(block: dict, *, title: str, kind: str, source: str, cfg: dict, base_url: str, params: dict,
                   target: Target, query: str | None, lead: list[str]) -> dict:
    items = [i for i in block.get("items") or [] if isinstance(i, dict)]
    total = block.get("total_count")
    pages = (block.get("page_info") or {}).get("total_pages")
    if not _number(total) or not _number(pages):
        return {"error": f"T&T Supermarket answered {kind} {title!r} without a count or page total"}
    size, page = cfg["size"], target.page
    if total > 0 and page > pages:
        return {"error": f"T&T Supermarket's {kind} {title!r} has no page {page}: {total} products on {pages} "
                         f"pages of {size}"}
    if total > 0 and not items:
        return {"error": f"T&T Supermarket counts {total} products but page {page} is empty"}
    notes = [
        *lead,
        f"{size} rows per page, the site's own page size.",
        "T&T gives no UPC, brand or label text for its products (shown as -); prices are CAD.",
    ]
    if kind == "search":
        notes.insert(0, "The search uses fuzzy matching.")
    if total == 0:
        notes.append("T&T's catalogue holds nothing matching this." if kind == "search"
                     else "The category lists no products.")
    if cfg.get("note"):
        notes.append(cfg["note"])
    notes += target.notes
    more = page < pages
    has_next = more and (page + 1) * size <= SEARCH_WINDOW
    unreachable = f"Magento serves only the first {SEARCH_WINDOW} results of a listing" if more and not has_next else None
    listed = (page - 1) * size + len(items)
    if not more and items and total > listed:
        # Magento can count products none of its pages lists (Chips: 260 counted, 259 on its 8 pages, 2026-12-09)
        unreachable = (f"page {page} is the last of the {pages} T&T serves: Magento counts {total} products and its "
                       f"pages list {listed}")
    listing = Listing(
        title=title, kind=kind, source=source, store=store_label(cfg),
        rows=[listing_row(i, target.prefix) for i in items],
        total=total, page=page, page_size=size,
        next_url=_page_url(base_url, params, page + 1) if has_next else None,
        notes=notes,
        unreachable_reason=unreachable,
        query=query,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry points


async def read_page(target: Target, *, deadline: float, browser_solver) -> dict:
    base = f"{_site(target.prefix)}/{quote(target.path)}.html"
    page_url = _page_url(base, {}, target.page)  # the page whose own calls these are
    cfg = await _config(target.store_view, deadline=deadline, browser_solver=browser_solver, referer=page_url)
    variables = {"key": target.path, "path": target.path, "url": f"/{target.path}.html", "page": target.page,
                 "size": cfg["size"]}
    body = await _graphql(PAGE_QUERY, variables, store_view=target.store_view, source=cfg["source"],
                          postcode=cfg["postcode"], deadline=deadline, browser_solver=browser_solver, referer=page_url)
    data = body.get("data") or {}
    items = ((data.get("products") or {}).get("items")) or []
    if items:
        return {"content": render_product_page(items[0], base, cfg, target)}
    categories = data.get("categoryList") or []
    if categories and isinstance(categories[0], dict):
        cat = categories[0]
        lead = []
        kids = [c for c in cat.get("children") or [] if isinstance(c, dict) and c.get("name")]
        if kids:
            lead.append("Subcategories: " + "; ".join(
                f"{c['name']} ({_site(target.prefix)}/{c.get('url_path')}{c.get('url_suffix') or '.html'})"
                for c in kids))
        return _build_listing(
            cat.get("products") or {}, title=f"T&T Supermarket category: {cat.get('name') or target.path}",
            kind="category", source="T&T Supermarket (Magento GraphQL categoryList)", cfg=cfg, base_url=base,
            params={}, target=target, query=None, lead=lead)
    past = _past_the_end(body, "this category", target.page, cfg["size"])
    if past:
        return {"error": past}
    route = data.get("route")
    kind = route.get("type") if isinstance(route, dict) else None
    if kind == "CMS_PAGE":
        return await read_cms(target, base, cfg, deadline=deadline, browser_solver=browser_solver)
    _check_errors(body, "page query")  # no product, category or content page: Magento's error is the answer
    if kind in ("PRODUCT", "CATEGORY") and isinstance(route, dict) and route.get("relative_url"):
        return {"error": f"T&T Supermarket resolves {base} to {route['relative_url']} but returned no data for it"}
    return {"error": f"T&T Supermarket has no product or category at {base} (an unknown path is not an empty one)"}


async def read_cms(target: Target, base: str, cfg: dict, *, deadline: float, browser_solver) -> dict:
    """A content page the route names CMS_PAGE: its title and text, through Magento's cmsPage query."""
    body = await _graphql(CMS_QUERY, {"id": target.path}, store_view=target.store_view, source=cfg["source"],
                          postcode=cfg["postcode"], deadline=deadline, browser_solver=browser_solver, referer=base)
    page = (body.get("data") or {}).get("cmsPage")
    text = html_text(page.get("content")) if isinstance(page, dict) else ""
    if not text:
        _check_errors(body, "content page query")
        return {"error": f"T&T Supermarket's {base} is a content page, but it returned no readable text "
                         "(a page that is only images or scripts is not read)"}
    title = page.get("title") or page.get("content_heading") or target.path
    return {"content": f"# {title}\n\nSource: T&T Supermarket content page ({base})\n\n{text}\n"}


async def read_search(target: Target, *, deadline: float, browser_solver) -> dict:
    page_url = _page_url(f"{_site(target.prefix)}/search.html", {"query": target.query}, target.page)
    cfg = await _config(target.store_view, deadline=deadline, browser_solver=browser_solver, referer=page_url)
    body = await _graphql(SEARCH_QUERY, {"q": target.query, "page": target.page, "size": cfg["size"]},
                          store_view=target.store_view, source=cfg["source"], postcode=cfg["postcode"],
                          deadline=deadline, browser_solver=browser_solver, referer=page_url)
    past = _past_the_end(body, f"the search for {target.query!r}", target.page, cfg["size"])
    if past:
        return {"error": past}
    block = (body.get("data") or {}).get("products")
    if not isinstance(block, dict):
        _check_errors(body, "search")
        return {"error": "T&T Supermarket's search answered without a products block"}
    return _build_listing(
        block, title=f"T&T Supermarket search: {target.query}", kind="search",
        source="T&T Supermarket (Magento GraphQL products search)", cfg=cfg,
        base_url=f"{_site(target.prefix)}/search.html", params={"query": target.query}, target=target,
        query=target.query, lead=[])


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "unserved":
            return {"error": f"T&T Supermarket: {target.problem}"}
        if target.kind == "search":
            return await read_search(target, deadline=deadline, browser_solver=browser_solver)
        return await read_page(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"tnt {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("tnt", frozenset(HOSTS), matches, handle))
