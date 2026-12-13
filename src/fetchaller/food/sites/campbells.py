"""Campbell Company of Canada (www.campbellsoup.ca): product, brand, all-products and search pages.

A brand site: it sells nothing, so there is no price, store or stock, and it publishes **no UPC**.
Measured 2026-12-07 with plain wafer (Cloudflare in front, no challenge). WordPress with a ``product`` post
type; English at ``/``, French under ``/fr/`` (``/fr/product/...``, ``/fr/nos-marques/...``,
``/fr/tous-les-produits/``). ``campbells.ca`` is not the brand site (it answers 404 from another server).

- **Product** ``/product/<slug>[/<format-slug>]/``: the page is server-rendered. Brand
  ``.single-product__category``, name ``h1``, description, **Nutrition Facts as a real table**
  (``table.product-nutrition-table``: serving in the header, one row per nutrient with amount and % Daily
  Value) and the ingredients, which the head's ``cscDynamicProductData`` also carries (language-neutral, so
  it is read from there). No size field: the name sometimes ends in one ("(284 mL)"), and the "Formats" list
  of a product with several packs marks the active one. A product with variants links them as child posts.
- **Brand / dietary page** ``/our-brands/<group>/<brand>/`` (and ``/our-brands/dietary-alternatives/<x>/``):
  the page ships **every product of the brand inline** as ``productTileData`` (41 for Condensed Soups) and
  its "Load More" only reveals 12 more of them client-side, so one GET is the whole listing and there is no
  next page. ``/our-brands/`` and ``/our-brands/<group>/`` are indexes of brands, not products: said, with
  the brand pages they link to.
- **All products** ``/all-products/`` is an empty Vue shell; its rows are the WordPress REST collection
  ``/wp-json/wp/v2/product`` (``per_page=15``, ``order``, ``post_parent=0``, taxonomy ids as the site's own
  ``?filter-product-brand=ID,ID`` ... ``&filter-order=asc|desc&filter-page=N`` URL parameters). The count is
  the ``X-WP-Total`` header. A page past the end is HTTP 400 from WordPress, reported.
- A product or brand URL the site redirects to another page (WordPress's guess for an unknown slug, a retired
  product's brand page) is an error naming that page, never that page read under the address asked for. A
  brand's own marketing page (no product list) is rendered by the ordinary page reader from the same response.
- **Search** ``/?s=<q>``: the site's own page mixes products, recipes and articles (496 hits for "chicken");
  here it is the product collection's ``search=`` (relevance order, 15 a page, ``&paged=N``), disclosed. The
  REST search matches descriptions too, so it ranks: the listing marks rows lacking the query words. Each
  service call names the page that makes it (all-products or search) as its Referer.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, quote, unquote, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport
from ._maker import NO_PRICE, NO_STORE

HOSTS = ("www.campbellsoup.ca", "campbellsoup.ca")
ORIGIN = "https://www.campbellsoup.ca"
PAGE_SIZE = 15  # the site's own all-products page size
FILTERS = ("product-category", "product-brand", "product-main-ingredient", "product-dietary-alternative")
REST_FIELDS = "id,slug,link,title,product-brand,product-dietary-alternative"

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Campbell's", limiter)

_LANG = r"(?P<fr>/fr)?"
_PRODUCT = re.compile(_LANG + r"/product/(?P<slug>[^/]+(?:/[^/]+)?)/?$")
_BRANDS = re.compile(_LANG + r"/(?:our-brands|nos-marques)(?P<rest>(?:/[^/]+){0,3})/?$")
_ALL = re.compile(_LANG + r"/(?:all-products|tous-les-produits)/?$")
_HOME = re.compile(_LANG + r"/?$")


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "brand" | "all" | "search"
    path: str  # the site path to request
    french: bool = False
    query: str = ""
    page: int = 1
    order: str = "asc"
    filters: tuple[tuple[str, str], ...] = ()
    notes: tuple[str, ...] = field(default=())


def _int(value: str | None, default: int = 1) -> int:
    return int(value) if value and value.isdecimal() and int(value) > 0 else default


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    if found := _PRODUCT.match(path):
        return Target("product", path.rstrip("/") + "/", bool(found["fr"]))
    if found := _BRANDS.match(path):
        return Target("brand", path.rstrip("/") + "/", bool(found["fr"]))
    if found := _ALL.match(path):
        filters = []
        notes = []
        for name in FILTERS:
            raw = (qs.get(f"filter-{name}") or [""])[0].replace(" ", "")
            if not raw:
                continue
            if not re.fullmatch(r"\d+(?:,\d+)*", raw):
                notes.append(f"The URL's filter-{name}={raw!r} is not a list of term ids and is not applied.")
                continue
            filters.append((name, raw))
        order = (qs.get("filter-order") or ["asc"])[0].lower()
        if order not in ("asc", "desc"):
            notes.append(f"The URL's filter-order={order!r} is not asc or desc; asc is used.")
            order = "asc"
        return Target("all", path.rstrip("/") + "/", bool(found["fr"]), "", _int((qs.get("filter-page") or [""])[0]),
                      order, tuple(filters), tuple(notes))
    if _HOME.match(path):
        query = " ".join((qs.get("s") or [""])[0].split())
        if "s" in qs:
            fr = path.startswith("/fr")
            notes = ()
            if not query:
                return Target("search", path, fr, "", 1, "asc", (), ())
            return Target("search", path, fr, query, _int((qs.get("paged") or [""])[0]), "asc", (), notes)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- shared helpers


_text = _maker.text


def _plain(markup: str | None) -> str:
    """A title as the site stores it: entities and ``<em>``/``<sup>`` markup removed."""
    if not markup:
        return ""
    return " ".join(BeautifulSoup(html_lib.unescape(markup), "html.parser").get_text(" ").split())


def _tidy(text: str) -> str:
    """BeautifulSoup joined with spaces: "Campbell ’ s ® Condensed" -> "Campbell’s® Condensed"."""
    text = re.sub(r"\s+([®™’'.,:;)])", r"\1", text)
    text = re.sub(r"([’'(])\s+", r"\1", text)
    return text.replace("\xa0", " ").strip()


def clean_title(markup: str | None) -> str:
    return _tidy(_plain(markup))


_UNIT = r"\d+(?:[.,]\d+)?\s?(?:mL|ml|ML|L|g|G|kg|KG|oz|OZ)\b"
# a trailing "(...)" made only of sizes, counts and separators: "(1.89 L / 950 mL)", "(12 x 284 mL)", "(284 mL)"
_SIZE_PAREN = re.compile(rf"\(\s*((?:\d+\s?[xX×]\s?)?{_UNIT}(?:\s*(?:/|,|-|\+|&|and|or|x|X|×)\s*(?:\d+\s?[xX×]\s?)?{_UNIT})*)\s*\)\s*$")
_SIZE_TAIL = re.compile(rf"\(?\b({_UNIT})\)?\s*$")


def size_from_name(name: str) -> str | None:
    """The size a name ends in; a parenthetical that gives several sizes ("1.89 L / 950 mL") is kept whole,
    because the product is sold in each of them."""
    found = _SIZE_PAREN.search(name) or _SIZE_TAIL.search(name)
    return re.sub(r"\s+", " ", found.group(1)).strip() if found else None


# ---------------------------------------------------------------- product


def parse_nutrition(table) -> tuple[str | None, float | None, list[Nutrient], list[str]]:
    """(serving size, calories, nutrients, notes) of ``table.product-nutrition-table``. A Daily Value cell is a
    percent only with its "%" sign; a bare figure (``0``, ``100``) is left out and named in the notes. "— g" is
    no figure; "<1 g" is kept as written, never read as a number."""
    head = table.select_one("th.-nutrient")
    serving = _text(head) or None
    calories = None
    nutrients: list[Nutrient] = []
    bare: list[str] = []
    notes = []
    for row in table.select("tbody tr"):
        cells = [_text(td) for td in row.find_all("td")]
        if len(cells) < 2 or not cells[0]:
            continue
        name, amount_text = cells[0], cells[1]
        dv_text = cells[2] if len(cells) > 2 else ""
        if dv_text.strip("—-– \xa0") and "%" not in dv_text:
            bare.append(f"{name} {dv_text}")
        if "-calories" in (row.get("class") or []) or name.lower() == "calories":
            calories = _maker.calories_of(amount_text)
            if calories is None and amount_text.strip("—-– \xa0"):
                notes.append(f"Calories are given as {amount_text!r}, which is not a plain amount.")
            continue
        nutrients.append(_maker.nutrient(name, amount_text, dv_text, sign=True))
    if bare:
        notes.append("The Daily Value column gives a figure without a % sign for " + ", ".join(bare)
                     + "; it is not shown as a percent.")
    return serving, calories, nutrients, notes


def _head_json(page_html: str, var: str) -> dict:
    return _maker.inline_json(page_html, f"var {var} = ") or {}


def _ingredients(soup, head: dict) -> str | None:
    text = " ".join(html_lib.unescape(str(head.get("product_ingredients") or "")).split())
    if text:
        return text
    table = soup.select_one("table.product-nutrition-table")
    block = table.find_parent(class_="accordion-content") if table is not None else None
    follower = block.find_next_sibling(class_="accordion-content") if block is not None else None
    para = follower.find("p") if follower is not None else None
    return _text(para) or None


def render_product_page(page_html: str, slug: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    h1 = soup.select_one("h1.single-product__title")
    name = clean_title(str(h1)) if h1 is not None else ""
    if not name:
        raise SourceError(
            f"Campbell's page for {slug!r} has no product block (h1.single-product__title); the layout may have "
            "changed, so nothing is rendered rather than a blank product"
        )
    brand = _tidy(_text(soup.select_one(".single-product__category"))) or None
    description = "\n\n".join(_tidy(_text(p)) for p in soup.select(
        ".single-product__description p, .single-product__description li") if _text(p))
    head = _head_json(page_html, "cscDynamicProductData")
    ingredients = _ingredients(soup, head)
    formats = []
    size = size_from_name(name)
    for li in soup.select("ul.product-formats li"):
        link = li.find("a")
        if link is None:
            continue
        label = _text(link)
        active = "active" in (li.get("class") or [])
        formats.append(f"{label} (this page)" if active else f"{label}: {link.get('href')}")
        if active and not size:
            size = label
    details = {"Sold here": NO_PRICE, "UPC": "not given by campbellsoup.ca"}
    diet = [_text(d).split(":", 1)[-1].strip() for d in soup.select(".single-product-container .screen-reader-text")
            if _text(d).startswith(("Dietary Alternative", "Autre régime", "Régime"))]
    if diet:
        details["Dietary alternatives"] = ", ".join(dict.fromkeys(diet))
    if formats:
        details["Formats"] = "; ".join(formats)
    record = None
    unreadable = None
    table = soup.select_one("table.product-nutrition-table")
    if table is not None:
        serving, calories, nutrients, table_notes = parse_nutrition(table)
        record = _maker.label_record(
            name=name, brand=brand, size=size, code=None, serving=serving, calories=calories, nutrients=nutrients,
            ingredients=ingredients, allergens=None, source="Campbell's", via="campbellsoup.ca product page (HTML)",
            ids={"slug": slug},
            notes=["The site says its nutrition information is based on its current data and may not match "
                   "the label on the shelf.", *table_notes],
        )
        if record is None:
            unreadable = "its Nutrition Facts table could not be read (no calories or nutrient rows)"
    return render_product(
        record, url=url, name=name, brand=brand, size=size, ingredients=ingredients,
        allergens=_maker.allergens_from(ingredients, None), description=description or None, details=details,
        source="Campbell's", label_unreadable=unreadable, priced=False,
    )


# ---------------------------------------------------------------- listings


def _tile_row(tile: dict) -> ListingRow:
    name = clean_title(tile.get("title"))
    brands = ", ".join(_tidy(_plain(b.get("name"))) for b in tile.get("product-brand") or [] if isinstance(b, dict))
    diet = ", ".join(_plain(d.get("name")) for d in tile.get("product-dietary-alternative") or [] if isinstance(d, dict))
    return ListingRow(
        name=name or "-", url=tile.get("link"), brand=brands or None, size=size_from_name(name),
        notes=[f"dietary: {diet}"] if diet else [],
    )


def _rest_row(item: dict) -> ListingRow:
    title = item.get("title")
    name = clean_title(title.get("rendered") if isinstance(title, dict) else title)
    brands = ", ".join(_tidy(_plain(b.get("name"))) for b in item.get("product-brand") or [] if isinstance(b, dict))
    return ListingRow(name=name or "-", url=item.get("link"), brand=brands or None, size=size_from_name(name))


def _header(headers, name: str) -> str | None:
    return next((v for k, v in (headers or {}).items() if k.lower() == name), None)


def _tiles(page_html: str) -> list[dict] | None:
    data = _tile_json(page_html)
    products = data.get("products") if isinstance(data, dict) else None
    return products if isinstance(products, list) else None


def _tile_json(page_html: str) -> dict:
    return _maker.inline_json(page_html, "const productTileData = ") or {}


def render_brand_page(page_html: str, target: Target, url: str) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    title = _tidy(_text(soup.find("h1"))) or _tidy(_text(soup.find("title")).split(" - ")[0]) or target.path
    tiles = _tiles(page_html)
    if tiles is None:
        # an index of brands: its tiles link to the brand pages that hold the products
        base = "/fr/nos-marques/" if target.french else "/our-brands/"
        # the menu's links work; the page's own brand tiles (inside <main>) point at slugs that answer 404
        for main in soup.select("main"):
            main.decompose()
        links = []
        for a in soup.find_all("a", href=True):
            path = urlsplit(a["href"]).path
            if path.startswith(base) and path.rstrip("/") != target.path.rstrip("/") and path not in links:
                links.append(path)
        deeper = [p for p in links if p.startswith(target.path) and p != target.path]
        if not deeper:
            if "family-landing-container" in page_html:  # the product-list template with its data gone
                return {"error": f"Campbell's page {url} is a product-list page with no product data (no "
                                 "productTileData); the layout may have changed, so nothing is rendered"}
            return {"page": True}  # a brand's own marketing page (Goldfish, Pace, ...): ordinary server-rendered content
        listing = "; ".join(ORIGIN + p for p in deeper)
        return {"error": f"{url} is an index of Campbell's brands, not a product list. Its brand pages hold the "
                         f"products: {listing}. All products: {ORIGIN}{'/fr/tous-les-produits/' if target.french else '/all-products/'}"}
    rows = [_tile_row(t) for t in tiles if isinstance(t, dict)]
    if not rows:
        return {"error": f"Campbell's page {url} lists no products (an empty productTileData)"}
    listing = Listing(
        title=f"Campbell's: {title}", kind="category", source="Campbell Company of Canada (campbellsoup.ca brand page)",
        store=NO_STORE, rows=rows, total=len(rows), page=1, next_url=None, priced=False,
        notes=[
            "The listing gives no UPC or size field; a size shown is the one in the name.",
            "The page ships every product of this brand at once (its Load More button only reveals them 12 at a "
            "time), so this is the whole list.",
        ],
    )
    return {"content": render_listing(listing)}


def _rest_url(target: Target) -> str:
    params = [f"per_page={PAGE_SIZE}", f"page={target.page}", f"lang={'fr' if target.french else 'en'}",
              f"_fields={REST_FIELDS}"]
    if target.kind == "search":
        params.append(f"search={quote(target.query, safe='')}")
    else:
        params += [f"order={target.order}", "orderby=title", "post_parent=0"]
        params += [f"{name}={ids}" for name, ids in target.filters]
    return f"{ORIGIN}/wp-json/wp/v2/product?" + "&".join(params)


def _page_url(target: Target, page: int) -> str:
    if target.kind == "search":
        return f"{ORIGIN}{'/fr' if target.french else ''}/?s={quote(target.query)}&paged={page}"
    parts = [f"filter-{name}={ids}" for name, ids in target.filters]
    parts += [f"filter-order={target.order}", f"filter-page={page}"]
    return f"{ORIGIN}{target.path}?" + "&".join(parts)


def render_rest_page(resp_text: str, headers, target: Target) -> dict:
    try:
        items = json.loads(resp_text or "")
    except ValueError:
        return {"error": "Campbell's product service did not answer JSON; the service may have changed, so "
                         "nothing is rendered"}
    if not isinstance(items, list):
        return {"error": f"Campbell's product service answered {str(items)[:160]}"}
    total_raw, pages_raw = _header(headers, "x-wp-total"), _header(headers, "x-wp-totalpages")
    if total_raw is None or not total_raw.isdecimal():
        return {"error": "Campbell's product service gave no X-WP-Total; the total is unknown, so nothing is rendered"}
    total, pages = int(total_raw), int(pages_raw or 0) if (pages_raw or "").isdecimal() else 0
    rows = [_rest_row(i) for i in items if isinstance(i, dict)]
    if len(rows) > PAGE_SIZE:
        return {"error": f"Campbell's product service returned {len(rows)} rows for a page of {PAGE_SIZE}"}
    notes = [
        "The listing gives no UPC; a size shown is the one in the name.",
        f"{PAGE_SIZE} rows per page (the site's own page size); the total is the service's X-WP-Total.",
        *target.notes,
    ]
    if target.kind == "search":
        notes.append("The site's own search page also lists recipes and articles; this lists products only "
                     "(its product search service, relevance order, which also matches descriptions). Child "
                     "products (other pack sizes) are included.")
        if not rows:
            notes.append("No product matches this query.")
        title = f"Campbell's product search: {target.query}"
    else:
        notes.append("The site's own all-products page lists top-level products only (a pack-size variant is "
                     "listed under its parent) and sorts by name.")
        if target.filters:
            notes.append("Filters are the site's term ids (brand, category, main ingredient, dietary alternative); "
                         "an id that is not a term matches nothing.")
        if not rows:
            notes.append("No product matches these filters.")
        title = "Campbell's: all products" + ("" if not target.filters else " (filtered)")
    next_url = _page_url(target, target.page + 1) if target.page < pages else None
    listing = Listing(
        title=title, kind="search" if target.kind == "search" else "category",
        source="Campbell Company of Canada (campbellsoup.ca product service)", store=NO_STORE, rows=rows, total=total,
        page=target.page, page_size=PAGE_SIZE, next_url=next_url, notes=notes,
        query=target.query if target.kind == "search" else None, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    if target.kind == "search" and not target.query:
        return {"error": "Campbell's search needs a query: ?s=<words>"}
    request_url = ORIGIN + quote(unquote(target.path), safe="/-_.~%") if target.kind in ("product", "brand") else _rest_url(target)
    headers = {"Accept": "application/json"} if target.kind in ("all", "search") else None
    try:
        if target.kind in ("product", "brand"):
            # WordPress answers an unknown or retired slug with a 301 to a guess (another product, a brand page):
            # an error naming it, never that page read under the address asked for
            resp = await _maker.get_same_page(
                transport, request_url, hosts=HOSTS, label="Campbell's", where="Campbell's", deadline=deadline,
                browser_solver=browser_solver)
        else:
            # the all-products or search page asked for makes this call: it is the Referer
            resp = await transport.get(request_url, deadline=deadline, browser_solver=browser_solver,
                                       where="Campbell's", headers=headers, referer=_maker.on_origin(ORIGIN, url))
        if resp.status_code == 404:
            what = {"product": "product", "brand": "brand page"}.get(target.kind, "page")
            return {"error": f"Campbell's has no {what} at {request_url} (HTTP 404)"}
        if resp.status_code == 400 and target.kind in ("all", "search"):
            return {"error": f"Campbell's has no page {target.page} of this list (HTTP 400 from its product "
                             f"service: past the last page). Page 1: {_page_url(target, 1)}"}
        if resp.status_code >= 400:
            return {"error": f"Campbell's answered HTTP {resp.status_code} for {request_url}"}
        if target.kind == "product":
            return {"content": render_product_page(resp.text or "", target.path.strip("/").split("/", 1)[-1], request_url)}
        if target.kind == "brand":
            result = render_brand_page(resp.text or "", target, request_url)
            if result.get("page"):
                return await _maker.page_as_markdown(resp.text or "", request_url)
            return result
        return render_rest_page(resp.text or "", resp.headers, target)
    except SourceError as exc:
        log(f"campbells {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("campbells", frozenset(HOSTS), matches, handle))
