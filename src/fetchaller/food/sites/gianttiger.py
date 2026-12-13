"""Giant Tiger (www.gianttiger.com): product, collection and search pages of its Shopify store.

Measured 2026-12-07 with plain wafer, no challenge:

- **Product** ``/products/<handle>``: the page ships its whole product as ``theme.product = {...}``
  (twice: a Shopify ``product`` object and a richer one with ``bullet_points``, ``specifications``,
  per-variant ``regional_pricing``, ``amount_per_unit`` and store inventory). One GET.
- **Collection** ``/collections/<handle>``: the HTML is only a Vue shell over ~30 server-side
  products; the browser replaces them with Algolia results. Rows come from Shopify's own
  ``/collections/<handle>/products.json?limit=32&page=N`` (any depth, the collection's default
  order). Algolia's ``collections:<handle>`` facet count (``hitsPerPage=0``) is quoted as a labelled note only:
  it counts variant records from another source, so the paging ends when the feed runs short. The site's
  Algolia key is public and ships in every page (``window.algoliaShopify.config``).
- **Search** ``/search?q=``: Algolia index ``shopify_products``, 32 per page, one record per variant.

Traps, each of which fails by rendering something plausible:

- **No UPC anywhere.** ``barcode`` is null or empty on the product page and in Algolia, and Shopify's
  ``products.json`` has no ``barcode`` field at all (none in 1,123 variants, 2026-12-10); the SKU is an
  internal item number. Printed as "-", never guessed from the ``gs1_<sku>`` image names. A filled
  ``barcode`` goes through ``upc.site_code`` like every site's: shown only when it passes the GS1 check
  digit, and noted otherwise.
- **Prices are regional.** The page draws the variant's base ``price`` until a store is chosen, then
  ``regional_pricing[<region>]`` (nine regions, ``r0001``-``r0009``, in cents). fetchaller selects no
  store, so the base price is quoted as the no-store price and the regional prices that differ from
  it are listed.
- **Search ranks** with typo tolerance: the listing marks rows whose name and brand carry none of the query
  words.
- Algolia stops paging at 1000 hits (``nbPages``); beyond that the listing says so.
- The label is not text: descriptions are marketing copy and bullets, an ingredients line only
  occasionally. Where it is absent the page says it gives no ingredients or Nutrition Facts.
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
from ..algolia import AlgoliaSource, search_page
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import site_code
from ._http import Transport

HOSTS = ("www.gianttiger.com", "gianttiger.com")
ORIGIN = "https://www.gianttiger.com"
PAGE_SIZE = 32  # the site's own results-per-page (products_full_results_hits_per_page)
INDEX = "shopify_products"
STORE = "Giant Tiger, no store selected (the site's base online price); prices vary by region and store"

# 2s between requests to each host; a walk through fetch must fit its default timeout.
limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
algolia_limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Giant Tiger", limiter)

ALGOLIA = AlgoliaSource(
    "gianttiger", "Giant Tiger", "Giant Tiger", ORIGIN,
    "NGMHTYXT0T", "1ec86e7ee6661988fb72e0c843badcd8", algolia_limiter,
)

_PRODUCT = re.compile(r"^(?:/collections/[^/]+)?/products/(?P<handle>[^/]+)/?$")
_COLLECTION = re.compile(r"^/collections/(?P<handle>[^/]+)/?$")
_COLLECTION_TAG = re.compile(r"^/collections/[^/]+/[^/]+/?$")
_SEARCH = re.compile(r"^/search/?$")


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "search" | "unserved"
    handle: str = ""
    query: str = ""
    page: int = 1
    french: bool = False
    variant: str | None = None  # a product URL's ?variant=<id>, the variant the page shows
    problem: str | None = None
    notes: tuple[str, ...] = ()  # what the URL asked for that is read differently or not applied


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    french = False
    if path == "/fr" or path.startswith("/fr/"):
        french, path = True, path[3:] or "/"
    page = 1
    notes: list[str] = []
    # The site's own search page writes the page as ``p`` (``page`` is what fetchaller's links use).
    key = "page" if (qs.get("page") or [""])[0] else "p"
    raw_page = (qs.get(key) or [""])[0]
    if raw_page:
        if not raw_page.isdecimal() or int(raw_page) < 1:
            return Target("unserved", problem=f"{key}={raw_page!r} is not a page number; pages count from 1")
        page = int(raw_page)
        if key == "p":
            notes.append(f"p={page} is the site's own page parameter and was read as page {page}.")
    ignored = sorted(k for k in qs if k not in ("q", "page", "p", "type", "no_scroll", "view", "variant"))
    if ignored:
        notes.append(f"The URL's {', '.join(ignored)} parameter{'s' if len(ignored) > 1 else ''} (sort or filter) {'are' if len(ignored) > 1 else 'is'} not applied.")
    notes_t = tuple(notes)
    if found := _PRODUCT.match(path):
        handle = unquote(found["handle"])
        if handle.endswith((".json", ".js", ".oembed", ".atom")):
            return None  # an explicit data URL: the generic path returns it as asked
        variant = (qs.get("variant") or [""])[0].strip() or None
        return Target("product", handle=handle, french=french, variant=variant)
    if found := _COLLECTION.match(path):
        handle = unquote(found["handle"])
        if handle.endswith((".json", ".atom", ".js")):
            return None
        return Target("category", handle=handle, page=page, french=french, notes=notes_t)
    if _COLLECTION_TAG.match(path) and not path.endswith((".json", ".atom")):
        return Target("unserved", problem=(
            "a tag-filtered collection path (/collections/<collection>/<tag>) is not read; fetch the collection "
            "itself at /collections/<collection>"
        ))
    if _SEARCH.match(path):
        query = " ".join((qs.get("q") or [""])[0].split())
        if not query:
            return Target("unserved", problem="a Giant Tiger search needs a query (/search?q=...)")
        return Target("search", query=query, page=page, french=french, notes=notes_t)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- text helpers


def _money(cents) -> str | None:
    try:
        return f"${int(round(float(cents))) / 100:.2f}"
    except (TypeError, ValueError):
        return None


def _dollars(value) -> str | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return f"${number:.2f}"


def html_text(fragment) -> str:
    """Plain text of an HTML fragment, list items kept as lines."""
    if not isinstance(fragment, str):
        return ""
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>", "\n", fragment)
    text = re.sub(r"(?i)<li[^>]*>", "- ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text).replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


_SIZE = re.compile(r"(?:,|\s-)\s*(\d[\d.,]*\s*-?\s*(?:kg|g|ml|l|oz|fl\.? ?oz|lbs?|ea|pk|pack|units?|count|ct|m|cm|mm)\b[^,]*)$", re.I)


def size_from_title(title: str | None) -> str | None:
    found = _SIZE.search(title or "")
    return found.group(1).strip() if found else None


def _tag_values(tags) -> dict[str, str]:
    out: dict[str, str] = {}
    for tag in tags or []:
        if isinstance(tag, str) and ":" in tag:
            key, _, value = tag.partition(":")
            out.setdefault(key.strip(), value.strip())
    return out


def _category(tags) -> str | None:
    values = _tag_values(tags)
    names = [values[k] for k in ("L1_category_en", "L2_category_en", "L3_category_en") if values.get(k)]
    return " > ".join(names) or None


_INGREDIENTS = re.compile(r"(?im)^(?:-\s*)?ingredients?\s*:\s*(.+)$")


_ALLERGENS = re.compile(r"(?i)^(?:-\s*)?allergens?\s*:\s*(.+)$")


def ingredients_from(text: str) -> str | None:
    found = _INGREDIENTS.search(text or "")
    return found.group(1).strip() if found else None


# ---------------------------------------------------------------- product page


class PageError(Exception):
    pass


def _theme_objects(page_html: str) -> list[dict]:
    decoder = json.JSONDecoder()
    out = []
    for found in re.finditer(r"theme\.product = ", page_html):
        try:
            obj, _ = decoder.raw_decode(page_html[found.end():])
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def read_theme_product(page_html: str) -> tuple[dict, dict]:
    """(the Shopify product object, the richer one). The second may be empty when the page lacks it."""
    objects = _theme_objects(page_html)
    if not objects:
        raise PageError("the page carries no theme.product data (not a product page, or the theme changed)")
    rich = next((o for o in objects if "bullet_points" in o or any(
        isinstance(v, dict) and "specifications" in v for v in o.get("variants") or [])), {})
    base = next((o for o in objects if o is not rich and "description" in o), objects[0])
    return base, rich


def _regional_note(variant: dict) -> list[str]:
    regional = variant.get("regional_pricing")
    if not variant.get("has_regional_pricing") or not isinstance(regional, dict) or not regional:
        return []
    base = variant.get("price")
    groups: dict[str, list[str]] = {}
    for region in sorted(regional):
        entry = regional[region]
        price = entry.get("price") if isinstance(entry, dict) else None
        groups.setdefault(_money(price) or "-", []).append(region)
    if len(groups) == 1 and _money(base) in groups:
        return [f"Regional prices: all {len(regional)} regions charge the same."]
    parts = "; ".join(f"{price}: {', '.join(regions)}" for price, regions in sorted(groups.items()))
    return [
        f"Regional prices differ ({len(regional)} regions, price: regions): {parts}. The price above is the "
        "site's base price shown when no store is chosen; the page switches to a store's region once one is picked."
    ]


def render_product_page(page_html: str, handle: str, url: str, *, french: bool = False,
                        variant_id: str | None = None) -> str:
    base, rich = read_theme_product(page_html)
    variants = [v for v in rich.get("variants") or base.get("variants") or [] if isinstance(v, dict)]
    if not variants:
        raise PageError("the product has no variants")
    if variant_id is not None:
        variant = next((v for v in variants if str(v.get("id")) == variant_id), None)
        if variant is None:
            raise PageError(f"the product has no variant {variant_id} (its variants: "
                            f"{', '.join(str(v.get('id')) for v in variants)})")
    else:
        variant = variants[0]
    title = base.get("title") or rich.get("title")
    vendor = base.get("vendor") or rich.get("vendor")
    if not title:
        raise PageError("the product data carries no title")
    price = _money(variant.get("price"))
    compare = variant.get("compare_at_price")
    was = _money(compare) if compare and price and float(compare) > float(variant["price"]) else None
    amount, unit = variant.get("amount_per_unit"), variant.get("unit_of_measure")
    size = None
    if variant.get("display_amount_per_unit") and amount and unit and unit != "ea":
        size = f"{amount:g} {unit}"
    size = size or size_from_title(title)

    available = variant.get("available")
    stock = variant.get("inventory_quantity")
    availability = "Available to order online" if available else "Not available to order online"
    if isinstance(stock, int) and not isinstance(stock, bool):
        availability += f" (site inventory {stock})"
    offer_notes = _regional_note(variant)
    if len(variants) > 1:
        listed = "; ".join(f"{v.get('title') or v.get('id')}: {_money(v.get('price')) or '-'} (variant {v.get('id')})"
                           for v in variants)
        prices = {v.get("price") for v in variants}
        if variant_id is None and len(prices) > 1:
            cheapest = min((v for v in variants if _money(v.get("price"))), key=lambda v: float(v["price"]), default=None)
            if cheapest is not None:
                variant_price = _money(cheapest.get("price"))
                price, was = f"from {variant_price}", None
        which = (f"Variant {variant_id} is shown" if variant_id is not None
                 else "The price is the cheapest variant's and the other details are the first variant's"
                 if len(prices) > 1 else "The variants share one price; the details are the first variant's")
        offer_notes.insert(0, f"{len(variants)} variants ({listed}). {which}; add ?variant=<id> to the URL for one.")
    offer = Offer(price=price, was_price=was, store=STORE, availability=availability, notes=offer_notes)

    tags = base.get("tags") or rich.get("tags") or []
    values = _tag_values(tags)
    fulfilment = []
    if values.get("in_store_only") == "true":
        fulfilment.append("in store only")
    if "bopis" in values:
        fulfilment.append("store pickup" if values["bopis"] == "true" else "no store pickup")
    if "shippable" in values:
        fulfilment.append("ships" if values["shippable"] == "true" else "does not ship")
    code = site_code(variant.get("barcode"))
    upc = code.upc
    details = {
        **({} if upc else {"UPC": "-"}),
        **({"Barcode": code.note} if code.note else {}),
        "Item number (SKU)": str(variant.get("sku") or "") or "-",
        "Category": _category(tags) or "-",
    }
    if fulfilment:
        details["Fulfilment"] = ", ".join(fulfilment)
    if french and rich.get("french_title"):
        details["French title"] = str(rich["french_title"])

    description = html_text(base.get("description"))
    bullets = html_text(rich.get("bullet_points"))
    specs = html_text(variant.get("specifications"))
    spec_lines = specs.split("\n") if specs else []
    spec_ingredients = ingredients_from(specs)
    spec_allergens = next((m.group(1).strip() for m in map(_ALLERGENS.match, spec_lines) if m), None)
    if spec_ingredients or spec_allergens:
        specs = "\n".join(
            line for line in spec_lines
            if not (spec_ingredients and _INGREDIENTS.match(line)) and not (spec_allergens and _ALLERGENS.match(line))
        )
    ingredients = spec_ingredients or ingredients_from("\n".join((description, bullets)))
    body = "\n\n".join(part for part in (description, bullets) if part)
    sections: dict[str, str] = {}
    if specs:
        sections["Specifications"] = specs
    images = base.get("images") or rich.get("images") or []
    n_images = len(images) if isinstance(images, list) else 0
    sections["Label"] = (
        ("Giant Tiger publishes no UPC for this item and " if not upc else "Giant Tiger gives ")
        + "no Nutrition Facts as text"
        + (f"; its {n_images} product photo(s) may show the package panels, which are images and are not read." if n_images else ".")
    )
    return render_product(
        None, url=url, name=title, brand=vendor, size=size, upc=upc, ingredients=ingredients,
        offer=offer, description=body or None, details=details, extra_sections=sections,
        allergens=spec_allergens, source="Giant Tiger",
    )


async def read_product(target: Target, *, deadline: float, browser_solver) -> dict:
    url = f"{ORIGIN}/products/{quote(target.handle)}"
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where="Giant Tiger product page")
    if resp.status_code == 404:
        return {"error": f"Giant Tiger has no product {target.handle!r} (HTTP 404)"}
    if resp.status_code >= 400:
        return {"error": f"Giant Tiger answered HTTP {resp.status_code} for the product page {url}"}
    try:
        content = render_product_page(resp.text or "", target.handle, url, french=target.french,
                                      variant_id=target.variant)
    except PageError as exc:
        return {"error": f"Giant Tiger product page {url}: {exc}"}
    if target.french:
        content = (
            "_French URL: Giant Tiger's product data is the same record; read from the English page "
            f"({url}) and the French title is given where the page has one._\n\n" + content
        )
    return {"content": content}


# ---------------------------------------------------------------- listings


def collection_row(product: dict) -> ListingRow:
    variants = product.get("variants") or []
    first = variants[0] if variants and isinstance(variants[0], dict) else {}
    title = product.get("title")
    price = _dollars(first.get("price"))
    compare = first.get("compare_at_price")
    was = None
    try:
        if compare and price and float(compare) > float(first["price"]):
            was = _dollars(compare)
    except (TypeError, ValueError):
        was = None
    handle = product.get("handle")
    code = site_code(first.get("barcode"))  # defensive: products.json carries no barcode field today
    notes = []
    if first.get("sku"):
        notes.append(f"item {first['sku']}")
    if code.note:
        notes.append(code.note.rstrip("."))
    if len(variants) > 1:
        notes.append(f"{len(variants)} variants (first shown)")
    return ListingRow(
        name=title or "-", url=f"{ORIGIN}/products/{quote(handle)}" if handle else None, price=price,
        was_price=was, size=size_from_title(title), brand=product.get("vendor") or None,
        upc=code.upc,
        availability=(None if first.get("available") is None
                      else ("Available to order online" if first["available"] else "Not available to order online")),
        notes=notes,
    )


def search_row(hit: dict) -> ListingRow:
    handle = hit.get("handle")
    title = hit.get("title")
    price = _dollars(hit.get("price"))
    was = None
    try:
        if hit.get("compare_at_price") and price and float(hit["compare_at_price"]) > float(hit["price"]):
            was = _dollars(hit["compare_at_price"])
    except (TypeError, ValueError):
        was = None
    code = site_code(hit.get("barcode"))
    notes = []
    if hit.get("sku"):
        notes.append(f"item {hit['sku']}")
    if code.note:
        notes.append(code.note.rstrip("."))
    avail = hit.get("inventory_available")
    return ListingRow(
        name=title or "-", url=f"{ORIGIN}/products/{quote(handle)}" if handle else None, price=price,
        was_price=was, size=size_from_title(title), brand=hit.get("vendor") or None,
        upc=code.upc,
        availability=None if avail is None else ("Available to order online" if avail else "Not available to order online"),
        notes=notes,
    )


def _upc_note(rows: list[ListingRow]) -> str:
    """No capture held a ``barcode`` (Algolia's null or empty, products.json none); one that passes is counted."""
    shown = sum(1 for row in rows if row.upc)
    if not shown:
        return "Giant Tiger gives no UPC anywhere on its site (shown as -)."
    return f"Giant Tiger gives a UPC for {shown} of these {len(rows)} rows; the rest have none (shown as -)."


def _page_url(path: str, query: dict[str, str], page: int) -> str:
    params = dict(query)
    if page > 1:
        params["page"] = str(page)
    qs = "&".join(f"{k}={quote(v)}" for k, v in params.items())
    return f"{ORIGIN}{path}" + (f"?{qs}" if qs else "")


def _french_listing_error(target: Target) -> str:
    english = (f"{ORIGIN}/search?q={quote(target.query)}" if target.kind == "search"
               else f"{ORIGIN}/collections/{quote(target.handle)}")
    return (
        "Giant Tiger's French listings are not read (the catalogue fetchaller queries is the English "
        f"index and collection feed). Fetch the English page: {english}"
    )


async def read_collection(target: Target, *, deadline: float, browser_solver, lead: tuple[str, ...] = ()) -> dict:
    handle, page = target.handle, target.page
    feed = f"{ORIGIN}/collections/{quote(handle)}/products.json?limit={PAGE_SIZE}&page={page}"
    # The feed stands in for the collection page: read as that page's own request would be.
    resp = await transport.get(feed, deadline=deadline, browser_solver=browser_solver, where="Giant Tiger collection feed",
                               referer=_page_url(f"/collections/{quote(handle)}", {}, page))
    if resp.status_code == 404:
        return {"error": f"Giant Tiger has no collection {handle!r} (HTTP 404); an unknown collection is not an empty one"}
    if resp.status_code >= 400:
        return {"error": f"Giant Tiger answered HTTP {resp.status_code} for the collection feed {feed}"}
    try:
        products = json.loads(resp.text or "")["products"]
        if not isinstance(products, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return {"error": f"Giant Tiger's collection feed {feed} did not answer with a products list"}
    rows = [collection_row(p) for p in products if isinstance(p, dict)]
    notes = [
        "Rows are Shopify's own feed for the collection, in the collection's default order; the site's "
        "sort and filter parameters are not applied.",
        f"{PAGE_SIZE} rows per page, the site's own page size.",
        _upc_note(rows),
        *target.notes, *lead,
    ]
    # The count is the search index's, a different source from the feed (one record per variant, its own idea of
    # what is listed): it is quoted, labelled, and never decides the paging, which ends when the feed runs short.
    indexed: int | None = None
    try:
        counted = await search_page(
            ALGOLIA, {"indexName": INDEX, "query": "", "hitsPerPage": 0, "facetFilters": [[f"collections:{handle}"]]},
            deadline=deadline,
        )
        count = counted.get("nbHits")
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            indexed = count
            notes.append(f"Giant Tiger's search index counts {count} records in this collection (one per variant, "
                         f"about {-(-count // PAGE_SIZE)} pages); the feed's own size is not published, so that is "
                         "not a row count.")
        else:
            notes.append("The site's search index counts no products for this collection, so no total is given.")
    except SourceError as exc:
        notes.append(f"No total: Giant Tiger's search index did not answer the count ({exc}).")
    if page > 1 and not products:
        last = (f" (its search index counts {indexed} records, about {-(-indexed // PAGE_SIZE)} pages)"
                if indexed else "")
        return {"error": f"Giant Tiger's collection {handle!r} has no page {page}{last}"}
    if not products:
        notes.append("The collection exists and holds no products.")
    has_next = len(products) == PAGE_SIZE
    listing = Listing(
        title=f"Giant Tiger collection: {handle}",
        kind="category",
        source="Giant Tiger (Shopify collection feed products.json; count from Algolia)",
        store=STORE,
        rows=rows,
        total=None, page=page, page_size=PAGE_SIZE,
        next_url=_page_url(f"/collections/{quote(handle)}", {}, page + 1) if has_next else None,
        notes=notes,
    )
    return {"content": render_listing(listing)}


def _site_redirect(result: dict) -> str | None:
    """Where the site's own search sends this query (an Algolia query rule's ``userData.redirect``)."""
    data = result.get("userData")
    for entry in data if isinstance(data, list) else [data]:
        if isinstance(entry, dict) and isinstance(entry.get("redirect"), str) and entry["redirect"].strip():
            return entry["redirect"].strip()
    return None


async def read_search(target: Target, *, deadline: float, browser_solver=None) -> dict:
    page, query = target.page, target.query
    result = await search_page(
        ALGOLIA, {"indexName": INDEX, "query": query, "hitsPerPage": PAGE_SIZE, "page": page - 1}, deadline=deadline,
    )
    redirect = _site_redirect(result)
    if redirect:
        path = urlsplit(redirect).path
        found = _COLLECTION.match(path) if urlsplit(redirect).netloc in ("", *HOSTS) else None
        if not found:
            return {"error": f"Giant Tiger's own search sends {query!r} to {redirect}, which is not a collection; nothing was read"}
        collection = Target("category", handle=unquote(found["handle"]))
        lead = (f"Giant Tiger's search redirected {query!r} to {redirect}; this is that collection, not search results.",)
        return await read_collection(collection, deadline=deadline, browser_solver=browser_solver, lead=lead)
    hits, total = result["hits"], result.get("nbHits")
    if not isinstance(total, int) or isinstance(total, bool):
        return {"error": "Giant Tiger's search answered without a result count"}
    pages = result.get("nbPages")
    if total > 0 and not hits:
        return {"error": f"Giant Tiger counts {total} results for {query!r} but page {page} is empty "
                         f"(its search has {pages if isinstance(pages, int) else '?'} pages)"}
    reachable = pages if isinstance(pages, int) and not isinstance(pages, bool) else None
    has_next = reachable is not None and page < reachable
    unreachable = None
    if reachable is not None and total > reachable * PAGE_SIZE:
        unreachable = f"Algolia serves only the first {reachable * PAGE_SIZE} results of a search"
    rows = [search_row(h) for h in hits]
    notes = [
        "The search matches with typo tolerance and word prefixes.",
        f"{PAGE_SIZE} rows per page; one row per variant record, the site's own search page size.",
        _upc_note(rows),
    ]
    if total == 0:
        notes.append("Giant Tiger's catalogue holds nothing matching this query.")
    notes += target.notes
    listing = Listing(
        title=f"Giant Tiger search: {query}",
        kind="search",
        source=f"Giant Tiger (Algolia index {INDEX}, app {ALGOLIA.app_id})",
        store=STORE,
        rows=rows,
        total=total, page=page, page_size=PAGE_SIZE,
        next_url=_page_url("/search", {"q": query}, page + 1) if has_next else None,
        notes=notes, unreachable_reason=unreachable, query=query,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "unserved":
            return {"error": f"Giant Tiger: {target.problem}"}
        if target.kind == "product":
            return await read_product(target, deadline=deadline, browser_solver=browser_solver)
        if target.french:
            return {"error": _french_listing_error(target)}
        if target.kind == "category":
            return await read_collection(target, deadline=deadline, browser_solver=browser_solver)
        return await read_search(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"gianttiger {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("gianttiger", frozenset(HOSTS), matches, handle))
