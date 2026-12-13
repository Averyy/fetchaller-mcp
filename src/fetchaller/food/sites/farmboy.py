"""Farm Boy (www.farmboy.ca): private-label product pages, category and search listings.

Measured 2026-12-07 with plain wafer, no challenge. farmboy.ca is a WordPress site (Astra theme, WP Grid
Builder, ElasticPress); it takes no online grocery orders (that is voila.ca) and prints **no price and no
UPC** on its product pages. What it does publish is the label as text.

- **Product** ``/products/<slug>/`` (post type ``farmboy_products``, 1,600 of them): one GET. The page has the
  name, a description, tags (Gluten Free, ...), a "Nutritional Facts" list (serving line with calories, then
  amount and %DV rows) and English plus French ingredients with a "Contains:/May Contain:" tail. About a third
  of the catalogue (fresh produce) has no label block at all; that is reported, not blanked.
- **Seasonal meals** ``/shop/<slug>/`` are WooCommerce products with a price (JSON-LD ``Product``) and no label.
- **Category and search listings** are not in the HTML. ``/fb-products/<slug>/`` and ``/products/`` render a
  grid whose server-side first page is cut short and whose count line ("Showing 1 - 20 of 1600") is the
  catalogue's whatever the category, so neither is read. The grid fetches its cards from WP Grid Builder's own
  REST endpoint (``POST /wp-json/wpgb/v2/filter/?action=refresh``, JSON body of the grid's settings; the
  category goes in ``main_query``, the page is ``_products_pagination=N`` and the search ``_search=q``), which
  answers the exact ``total`` and 20 cards a page. WordPress's own REST list cannot filter by category
  (the ``fb_products`` taxonomy is not exposed there) and is not used.

Traps: a page past the last one answers 200 with "no products found" and the true total, so that is an error
naming the page count; an unknown category answers the same empty grid, so an empty category is confirmed
against the category's own page (404 when it does not exist); the search ranks (WordPress/ElasticPress, name and
description) rather than filtering, so rows without a query word in the name are marked.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import MACROS, FoodRecord, Nutrient, label_is_complete, macro_of
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ._http import Transport
from ._maker import get_same_page, nutrient

HOSTS = ("www.farmboy.ca", "farmboy.ca")
ORIGIN = "https://www.farmboy.ca"
PAGE_SIZE = 20  # WP Grid Builder's cards per page on the products grid
GRID_ID = 2
GRID_FACETS = [1, 10, 22, 7, 8]  # the facets the products grid carries (categories, search, pagination, ...)
REST_URL = f"{ORIGIN}/wp-json/wpgb/v2/filter/"
# The product grid and product pages carry no price (the /shop/ pages do, and quote theirs).
NO_PRICES = "none: farmboy.ca lists no price for these products; prices are set per store"

# 2s between requests; a walk through fetch must fit its default timeout.
limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Farm Boy", limiter)

_RESERVED = {"page", "feed"}


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "shop_product" | "category" | "all" | "search" | "unserved"
    slug: str = ""
    query: str = ""
    page: int = 1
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
    segs = [s for s in parts.path.split("/") if s]
    if not segs or segs[0] not in ("products", "fb-products", "shop"):
        return None
    if segs[-1].endswith((".json", ".xml", ".txt")):
        return None
    root, rest = segs[0], segs[1:]
    page_raw = (qs.get("_products_pagination") or [""])[0]
    page, notes = 1, []
    if page_raw:
        if not page_raw.isdecimal() or int(page_raw) < 1:
            return Target("unserved", problem=f"_products_pagination={page_raw!r} is not a page number; pages count from 1")
        page = int(page_raw)
    query = " ".join((qs.get("_search") or [""])[0].split())
    ignored = sorted(k for k in qs if k not in ("_products_pagination", "_search"))
    if ignored:
        notes.append(f"The URL's {', '.join(ignored)} parameter{'s' if len(ignored) > 1 else ''} "
                     f"{'are' if len(ignored) > 1 else 'is'} not applied.")
    if root == "shop":
        if len(rest) == 1 and rest[0] not in _RESERVED:
            return Target("shop_product", slug=rest[0])
        return Target("unserved", problem=(
            "farmboy.ca/shop lists seasonal prepared meals (WooCommerce); only a product page "
            "(/shop/<slug>/) is read. Grocery products are under /products/."))
    if root == "products":
        if not rest:
            return Target("search" if query else "all", query=query, page=page, notes=tuple(notes))
        if rest[0] == "page":
            return Target("unserved", problem=(
                "/products/page/N/ is WordPress's own archive paging, which is not the products grid; "
                "use /products/?_products_pagination=N"))
        if len(rest) == 1:
            return Target("product", slug=rest[0])
        return None
    # /fb-products/<slug>[/<child>...][/page/N]
    if len(rest) >= 2 and rest[-2] == "page" and rest[-1].isdecimal():
        if page_raw:
            return Target("unserved", problem="the URL gives its page twice (/page/N/ and _products_pagination)")
        page, rest = int(rest[-1]), rest[:-2]
        if page < 1:
            return Target("unserved", problem="pages count from 1")
    if not rest:
        return Target("unserved", problem="/fb-products/ needs a category slug (/fb-products/<category>/)")
    return Target("category", slug=rest[-1], query=query, page=page, notes=tuple(notes))


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- text helpers


def _text(node) -> str:
    return " ".join(node.get_text(" ").split()) if node is not None else ""


def _size_from_name(name: str) -> str | None:
    found = re.search(r"\(([^()]*\d[^()]*)\)\s*$", name)
    return found.group(1).strip() if found else None


def _brand(name: str) -> str | None:
    return "Farm Boy" if re.match(r"(?i)farm boy\b", name) else None


def _grams(serving: str | None) -> float | None:
    found = re.search(r"\((\d+(?:[.,]\d+)?)\s*g\)", serving or "")
    return float(found.group(1).replace(",", ".")) if found else None


# A row's label is its name then its amount ("Fibre 2g", "Vitamin B12 2 µg", "Sodium < 5 mg"); the amount starts
# at a word that begins with a digit or a comparison sign, so a name's own digits ("B12") stay in the name.
_ROW = re.compile(r"^(?P<name>.+?)\s+(?P<amount>[<>~≤≥]?\s*\d\S*(?:\s+[A-Za-zµμ%]+)?)$")
_ALLERGEN_TAIL = re.compile(r"\s*\b(Contains|May Contain)\s*:", re.I)


def parse_nutrition(block) -> tuple[str | None, float | None, list[Nutrient]]:
    """(serving size, calories, nutrients) of a ``product_extras-nutritionals`` block."""
    serving = None
    calories = None
    head = block.find("p")
    if head is not None:
        line = _text(head)
        found = re.search(r"Calories\s*(\d+(?:[.,]\d+)?)", line, re.I)
        if found:
            calories = float(found.group(1).replace(",", "."))
        before = re.split(r",?\s*Calories\b", line, maxsplit=1, flags=re.I)[0]
        english = before.split(" / ")[0].strip(" ,")
        serving = english or None
    nutrients: list[Nutrient] = []
    for li in block.find_all("li"):
        if "head" in (li.get("class") or []) and "Amount per Serving" in _text(li):
            continue
        cells = li.find_all("div", recursive=False)
        if not cells:
            continue
        span = cells[0].find("span")
        label = _text(cells[0])
        dv = _text(cells[1]) if len(cells) > 1 else None
        if span is not None and _text(span) and label.startswith(_text(span)):
            name, amount = _text(span), label[len(_text(span)):].strip()
        elif found := _ROW.match(label):
            name, amount = found["name"], found["amount"]
        else:
            name, amount = label, ""
        if name:
            # Only a plain figure is read as a number; "< 5 mg" or "<1 %" is kept, as written, in the row name.
            nutrients.append(nutrient(name, amount, dv))
    present = {macro_of(n.name) for n in nutrients}
    nutrients += [Nutrient(m, None, "", None) for m in MACROS if m not in present]
    return serving, calories, nutrients


def split_ingredients(text: str) -> tuple[str, str | None]:
    """(ingredients, allergen statement) of the English ingredients paragraph."""
    found = _ALLERGEN_TAIL.search(text)
    if not found:
        return text.strip(), None
    return text[:found.start()].strip().rstrip("."), text[found.start():].strip()


def render_product_page(page_html: str, slug: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    root = soup.select_one(".fb-single-product")
    name = _text(root.find("h1")) if root is not None else ""
    if root is None or not name:
        raise SourceError(
            f"Farm Boy's page for {slug!r} has no product block (.fb-single-product with a title); "
            "the page layout may have changed, so nothing is rendered rather than a blank product"
        )
    crumbs = [_text(s) for s in root.select(".fb-single-product__breadcrumbs span[property=name]")]
    category = " > ".join(crumbs[1:-1]) if len(crumbs) > 2 else None
    description = "\n\n".join(_text(p) for p in root.select(".fb-single-product__description p") if _text(p))
    tags = [_text(t) for t in root.select(".fb-product-tags .tag span") if _text(t)]
    size = _size_from_name(name)
    brand = _brand(name)

    nutrition_block = root.select_one("[class*=product_extras-nutritionals]")
    ingredients = allergens = None
    ing_block = root.select_one(".product_extras-ingredients")
    if ing_block is not None:
        para = ing_block.find("p", id="En-Ingred") or next(
            (p for p in ing_block.find_all("p") if p.get("id") != "Fre-Ingred"), None)
        if para is not None and _text(para):
            ingredients, allergens = split_ingredients(_text(para))
            ingredients = ingredients or None

    record = None
    unreadable = None
    if nutrition_block is not None:
        serving, calories, nutrients = parse_nutrition(nutrition_block)
        if calories is None and not any(n.amount is not None or n.percent_dv is not None for n in nutrients):
            unreadable = "its Nutritional Facts block could not be read (no calories or nutrient rows)"
        else:
            record = FoodRecord(
                upc="", gtin14="", name=name, brand=brand, size=size, serving_size=serving,
                serving_grams=_grams(serving), calories=calories, nutrients=nutrients, ingredients=ingredients,
                allergens_text=allergens, source="Farm Boy", source_ids={"slug": slug},
                fetched_via="farmboy.ca product page (HTML)",
                label_complete=label_is_complete(serving, calories, nutrients),
            )
    details = {"UPC": "not given by farmboy.ca"}
    if category:
        details["Category"] = category
    if tags:
        details["Tags"] = ", ".join(tags)
    # Said once, here: the page draws no Price section.
    details["Store"] = "none: this page lists no price; prices are set per store (online grocery orders go through voila.ca)"
    return render_product(
        record, url=url, name=name, brand=brand, size=size, ingredients=ingredients, allergens=allergens,
        description=description or None, details=details, source="Farm Boy", label_unreadable=unreadable,
        priced=False,
    )


def _as_list(value) -> list[dict]:
    items = value if isinstance(value, list) else [value]
    return [x for x in items if isinstance(x, dict)]


def render_shop_page(page_html: str, slug: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    product = None
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        for node in data.get("@graph", [data]) if isinstance(data, dict) else []:
            if isinstance(node, dict) and node.get("@type") in ("Product", "ProductGroup"):
                product = node
    if product is None or not product.get("name"):
        raise SourceError(f"Farm Boy's page for /shop/{slug}/ carries no Product data; nothing was rendered")
    # A variable product is a ProductGroup whose prices sit on its variants' offers.
    variants = [v for v in (product.get("hasVariant") or []) if isinstance(v, dict)]
    offers = [o for v in variants for o in _as_list(v.get("offers"))] or _as_list(product.get("offers"))
    prices: list[float] = []
    availabilities: set[str] = set()
    notes = []
    for offer in offers:
        for spec in _as_list(offer.get("priceSpecification")):
            try:
                prices.append(float(spec["price"]))
            except (KeyError, TypeError, ValueError):
                continue
            if spec.get("valueAddedTaxIncluded") is False and "The price is given without tax." not in notes:
                notes.append("The price is given without tax.")
        stock = str(offer.get("availability") or "").rsplit("/", 1)[-1]
        if stock:
            availabilities.add(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stock).capitalize())
    price = None
    if prices:
        price = f"${min(prices):.2f}" if len(set(prices)) == 1 else f"from ${min(prices):.2f}"
        if len(set(prices)) > 1:
            notes.append(f"The {len(variants)} variants are priced ${min(prices):.2f} to ${max(prices):.2f}.")
    availability = availabilities.pop() if len(availabilities) == 1 else None
    details = {"UPC": "not given by farmboy.ca"}
    if product.get("sku"):
        details["Item number (SKU)"] = f"{product['sku']} (Farm Boy's own, not a UPC)"
    if variants:
        lines = []
        for v in variants:
            vp = [float(sp["price"]) for o in _as_list(v.get("offers")) for sp in _as_list(o.get("priceSpecification"))
                  if str(sp.get("price") or "").replace(".", "", 1).isdecimal()]
            sku = f", item {v['sku']}" if v.get("sku") else ""
            lines.append(f"{v.get('name') or '-'}: {f'${vp[0]:.2f}' if vp else '-'}{sku}")
        details[f"Variants ({len(variants)})"] = "; ".join(lines)
    return render_product(
        None, url=url, name=str(product["name"]), offer=Offer(
            price=price, store="Farm Boy; the pickup location is chosen at checkout", availability=availability,
            notes=notes),
        description=html_lib.unescape(str(product.get("description") or "")) or None, details=details,
        source="Farm Boy",
    )


# ---------------------------------------------------------------- listings


def _page_url(target: Target, page: int) -> str:
    path = f"/fb-products/{quote(target.slug)}/" if target.kind == "category" else "/products/"
    params = {}
    if target.query:
        params["_search"] = target.query
    if page > 1:
        params["_products_pagination"] = str(page)
    return ORIGIN + path + (f"?{urlencode(params)}" if params else "")


def parse_cards(posts_html: str) -> list[ListingRow]:
    soup = BeautifulSoup(posts_html or "", "lxml")
    rows, seen = [], set()
    for card in soup.select("article.wpgb-card"):
        link = card.select_one("h3 a[href]") or card.select_one("a[href]")
        if link is None:
            continue
        href = str(link["href"])
        if href in seen:
            continue
        seen.add(href)
        name = html_lib.unescape(_text(link)) or "-"
        rows.append(ListingRow(name=name, url=href, size=_size_from_name(name), brand=_brand(name)))
    return rows


def _category_names(facets: dict) -> dict[str, str]:
    html = (facets.get("1") or {}).get("html") if isinstance(facets, dict) else None
    out: dict[str, str] = {}
    for item in BeautifulSoup(html or "", "lxml").select(".wpgb-checkbox"):
        field = item.find("input", attrs={"name": "product_categories[]"})
        label = item.select_one(".wpgb-checkbox-label")
        if field is not None and label is not None:
            out[str(field.get("value"))] = re.sub(r"\s*\(\d+\)\s*$", "", html_lib.unescape(_text(label).replace("\xa0", " ")))
    return out


async def _refresh(target: Target, *, deadline: float, browser_solver) -> dict:
    main_query = {"fb_products": target.slug} if target.kind == "category" else {"post_type": "farmboy_products"}
    permalink = f"{ORIGIN}/fb-products/{quote(target.slug)}/" if target.kind == "category" else f"{ORIGIN}/products/"
    params = {"action": "refresh"}
    if target.query:
        params["_search"] = target.query
    if target.page > 1:
        params["_products_pagination"] = str(target.page)
    body = {"is_main_query": True, "main_query": main_query, "permalink": permalink,
            "facets": GRID_FACETS, "lang": "", "id": GRID_ID}
    resp = await transport.request(
        "POST", f"{REST_URL}?{urlencode(params)}", deadline=deadline, browser_solver=browser_solver,
        where="Farm Boy product grid", headers={"Content-Type": "application/json;charset=UTF-8"},
        body=json.dumps(body), referer=_page_url(target, target.page),  # the grid page's own call
    )
    if resp.status_code >= 400:
        raise SourceError(f"Farm Boy's product grid answered HTTP {resp.status_code}")
    try:
        data = json.loads(resp.text or "")
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("posts"), str) or not isinstance(data.get("total"), int) \
            or isinstance(data.get("total"), bool):
        raise SourceError("Farm Boy's product grid did not answer with posts and a total (the endpoint may have changed)")
    return data


async def read_listing(target: Target, *, deadline: float, browser_solver) -> dict:
    data = await _refresh(target, deadline=deadline, browser_solver=browser_solver)
    total, page = data["total"], target.page
    rows = parse_cards(data["posts"]) if total else []
    notes = [
        f"{PAGE_SIZE} rows per page (the site's own grid). farmboy.ca gives no UPC for its products (shown as -); "
        "open a row for its label.",
        *target.notes,
    ]
    if target.query:
        notes.append("The site's search (WordPress/ElasticPress) runs over names and descriptions.")
    if total == 0:
        if target.kind == "category" and not target.query:
            resp = await transport.get(f"{ORIGIN}/fb-products/{quote(target.slug)}/", deadline=deadline,
                                       browser_solver=browser_solver, where="Farm Boy category page")
            if resp.status_code == 404:
                return {"error": f"Farm Boy has no product category {target.slug!r} (HTTP 404); "
                                 "an unknown category is not an empty one"}
            if resp.status_code >= 400:
                return {"error": f"Farm Boy answered HTTP {resp.status_code} for the category page"}
            notes.append("The category exists and holds no products.")
        else:
            notes.append("Farm Boy's catalogue holds nothing matching this query.")
    elif not rows:
        last = -(-total // PAGE_SIZE)
        if page > last:
            return {"error": f"Farm Boy's {'category ' + repr(target.slug) if target.kind == 'category' else 'product list'} "
                             f"has {total} products on {last} pages; there is no page {page}"}
        return {"error": f"Farm Boy counts {total} products but page {page} came back with no cards"}
    if target.kind == "category":
        title_name = _category_names(data.get("facets") or {}).get(target.slug) or target.slug
        title = f"Farm Boy category: {title_name}"
        kind = "search" if target.query else "category"  # a search inside a category ranks like any search
    else:
        title = f"Farm Boy product search: {target.query}" if target.query else "Farm Boy private-label products"
        kind = "search" if target.query else "category"
    if target.kind == "category" and target.query:
        title += f" (search: {target.query})"
    listing = Listing(
        title=title, kind=kind,
        source="Farm Boy (WP Grid Builder product grid, farmboy.ca)",
        store=NO_PRICES,
        rows=rows, total=total, page=page, page_size=PAGE_SIZE,
        next_url=_page_url(target, page + 1) if page * PAGE_SIZE < total and rows else None,
        notes=notes, query=target.query or None,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def read_product(target: Target, *, deadline: float, browser_solver) -> dict:
    kind_path = "shop" if target.kind == "shop_product" else "products"
    url = f"{ORIGIN}/{kind_path}/{quote(target.slug)}/"
    # WordPress answers an unknown slug with a 301 to the post it guesses was meant: an error, never read.
    resp = await get_same_page(transport, url, hosts=HOSTS, label="Farm Boy", where="Farm Boy product page",
                               deadline=deadline, browser_solver=browser_solver)
    if resp.status_code == 404:
        return {"error": f"Farm Boy has no page at {url} (HTTP 404)"}
    if resp.status_code >= 400:
        return {"error": f"Farm Boy answered HTTP {resp.status_code} for {url}"}
    render = render_shop_page if target.kind == "shop_product" else render_product_page
    return {"content": render(resp.text or "", target.slug, url)}


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "unserved":
            return {"error": f"Farm Boy: {target.problem}"}
        if target.kind in ("product", "shop_product"):
            return await read_product(target, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"farmboy {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("farmboy", frozenset(HOSTS), matches, handle))
