"""London Drugs (www.londondrugs.com): product, category and search pages of its Next.js storefront.

London Drugs is a Next.js (app router) site over Kibo Commerce (images on ``cdn-tp2.mozu.com``)
behind DataDome. Measured 2026-12-07 with plain wafer, no challenge, from the macOS client:

- **Product** ``/products/<slug>/p/<code>``: the React Server Components payload
  (``self.__next_f.push``) carries the whole product -- ``upc``, ``price``/``salePrice``/``listPrice``,
  ``volumePrice`` tiers, ``specifications``, ``fullDescription``, stock. A slug the site does not use
  is answered with a 307 to the product's own (followed; 2026-12-10).
- **Category** ``/category/<slug>/c/<code>`` and **search** ``/search?q=``: the first 16 products are
  in the page's payload. ``?page=N`` is ignored by the server (page 1 comes back whatever N is); the
  site pages by infinite scroll, calling a **Next server action** (``Next-Action`` header, body
  ``[categoryId | query, {pageSize: "16", startIndex}]``) that answers an RSC stream with
  ``productsSearchResult`` (category) or ``searchResult`` (search). Action ids change with each
  deployment; the ones below were read from the 2026-12-07 build and are re-read from the bundle
  (``_discover_*``) when the site answers an action with its page instead of a result.
- DataDome gates a cold POST (403 challenge) but not a GET: any GET in the session (``/robots.txt``
  is the cheapest) issues the cookie a POST then rides on.
- Given a solver, its session sends every request, the first included, so the site meets one identity. On a Linux
  server that identity is Chrome OS, which DataDome passed in the browser 29 of 29 times, and Linux 8 of 14 (wafer's
  measurement, 2026-12-24).

Traps, each of which fails by rendering something plausible:

- A search can be a **redirect**: "kettle chips" renders the Kettle Chips *category*, and the search
  action answers 0 items with ``searchRedirect: "category/kettle-chips/c/1417"``. Reported as such,
  and the rows are the category's.
- A redirect **off the page** is an error naming its target (``hop_check``): on 2026-12-11 a product page
  answered 307 to ``/scheduled-maintenance``, which, followed, read as a page without the product.
- Listing rows carry no UPC (only the product page does) and no slug; their links build the slug from
  the name as the site does ("&" is "and", as in its canonical links).
- Nutrition Facts are never in the product data, and the page says so. An "Ingredients" specification is the
  ingredient list only when it reads as one: Triscuit's (2026-12-06) held "Cracked Pepper & Olive Oil", the flavour in
  its name, which is shown as the specification it is and never as the list.
"""

from __future__ import annotations

import html
import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlsplit

from ... import ratelimit
from .._base import MIN_REQUEST_BUDGET, SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import site_code
from ._http import Transport
from ._rsc import Resolver, resolve, rsc_rows, rsc_text

HOSTS = ("www.londondrugs.com", "londondrugs.com")
ORIGIN = "https://www.londondrugs.com"
PAGE_SIZE = 16
STORE = (
    "London Drugs online (the site's one price for ship-to-home and store pickup; no store selected, "
    "so in-store prices and store stock are not read)"
)

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
# Script chunks read to re-find a paging action: the last few are kept (a chunk is up to a few hundred KB), and
# dropped with the sessions.
_scanned_chunks: OrderedDict[str, str] = OrderedDict()
MAX_CHUNKS = 6
transport = Transport("London Drugs", limiter, on_close=_scanned_chunks.clear, solver_first=True)

# Next server-action ids of the 2026-12-07 build (W4Io9A_swmLHWapghyco7); refreshed when stale.
_actions = {
    "category": "8c99eeaf91a4c6c6f7c332f4eb9e6273b26228ec",
    "search": "5e9a3a8fbd758154077a3453bbfd0c3a5339c1bc",
}

_PRODUCT = re.compile(r"^/products/(?P<slug>[^/]+)/p/(?P<code>[A-Za-z0-9]+)/?$")
_CATEGORY = re.compile(r"^/category/(?P<slug>[^/]+)/c/(?P<code>[A-Za-z0-9]+)/?$")
_SEARCH = re.compile(r"^/search/?$")


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "search" | "unserved"
    slug: str = ""
    code: str = ""
    query: str = ""
    page: int = 1
    problem: str | None = None


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    found_product, found_category, found_search = _PRODUCT.match(path), _CATEGORY.match(path), _SEARCH.match(path)
    if not (found_product or found_category or found_search):
        return None
    if found_product:
        return Target("product", slug=found_product["slug"], code=found_product["code"])
    page = 1
    raw_page = (qs.get("page") or [""])[0]
    if raw_page:
        if not raw_page.isdecimal() or int(raw_page) < 1:
            return Target("unserved", problem=f"page={raw_page!r} is not a page number; pages count from 1")
        page = int(raw_page)
    if found_category:
        return Target("category", slug=found_category["slug"], code=found_category["code"], page=page)
    query = " ".join((qs.get("q") or [""])[0].split())
    if not query:
        return Target("unserved", problem="a London Drugs search needs a query (/search?q=...)")
    return Target("search", query=query, page=page)


def matches(url: str) -> bool:
    return parse_url(url) is not None


# A redirect a read follows: a product's or category's to its own code (the site corrects a slug), a search's to a
# search or category page (read as the category, and said).
_FOLLOWED = {"product": ("product",), "category": ("category",), "search": ("search", "category")}
# The site's maintenance page, matched exactly: a product or category slug may hold the word.
_MAINTENANCE_PATH = "/scheduled-maintenance"


def hop_check(what: str, kind: str | None = None, code: str = ""):
    """``Transport.get``'s ``refuse`` for a read of ``what``: a redirect to the site's maintenance page (a product
    page answered 307 to ``/scheduled-maintenance``, 2026-12-11) or, for a page of ``kind``, anywhere but that page
    is an error naming the target, never read as the page."""
    def refuse(url: str, target: str) -> str | None:
        if kind is not None:
            found = parse_url(target)
            if found is not None and found.kind in _FOLLOWED[kind] and (not code or found.code.casefold() == code.casefold()):
                return None
        if urlsplit(target).path.rstrip("/").lower() == _MAINTENANCE_PATH:
            return (f"London Drugs redirected {url} to {target} (its scheduled-maintenance page), so {what} could not "
                    "be read; try again later")
        if kind is None:
            return None
        expected = f"{kind} {code}'s page" if code else "a search or category page"
        return f"London Drugs redirected {url} to {target}, which is not {expected}, so {what} could not be read"
    return refuse


# ---------------------------------------------------------------- RSC payload (sites/_rsc.py)


def _val(value):
    """None for RSC's "$undefined" (``resolve`` drops it; a value read before resolving may still carry it)."""
    return None if value == "$undefined" else value


_DECODER = json.JSONDecoder()
MAX_LISTING_CANDIDATES = 20


def _decode_at(text: str, start: int):
    try:
        return _DECODER.raw_decode(text, start)[0]  # in place: a copy of the rest of the page per candidate grew
    except ValueError:
        return None


# ---------------------------------------------------------------- items


def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _money(value: float | None) -> str | None:
    return None if value is None else f"${value:.2f}"


def slugify(name: str) -> str:
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9]+", "-", name.lower().replace("&", " and "))).strip("-")


def current_price(item: dict) -> tuple[float | None, float | None]:
    """(price now, regular price when a sale price is below it). ``listPrice`` is not a was-price: a list
    price above the price with no sale is not a sale."""
    price = item.get("price") if isinstance(item.get("price"), dict) else {}
    sale, regular = _num(price.get("salePrice")), _num(price.get("price"))
    if sale is not None and regular is not None and sale < regular:
        return sale, regular
    return (regular if regular is not None else sale), None


def _plain(value: str) -> str:
    """A specification value as text. The site writes some as HTML: Materna Prenatal's "Ingredients" (2026-12-10)
    is lines split by ``<br />``, its parts by two of them, with ``&nbsp;`` and ``&amp;`` in the text."""
    text = re.sub(r"(?i)<br\s*/?>|</(?:p|li|div)\s*>", "\n", value)
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", text)
    lines = [" ".join(line.split()) for line in html.unescape(text).split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def spec_values(item: dict) -> list[tuple[str, str]]:
    """(name, value) of each shown specification, the value as text (``_plain``)."""
    out = []
    for spec in item.get("specifications") or []:
        if not isinstance(spec, dict) or spec.get("isHidden"):
            continue
        name = spec.get("name")
        if isinstance(spec.get("values"), list):
            value = ", ".join(str(v.get("name")) for v in spec["values"] if isinstance(v, dict) and v.get("name"))
        elif isinstance(spec.get("value"), dict):
            value = str(spec["value"].get("name") or "")
        else:
            value = ""
        value = _plain(value)
        if name and value:
            out.append((str(name), value))
    return out


def _ingredient_list(value: str, name: str) -> bool:
    """Whether the site's "Ingredients" specification (as text) reads as an ingredient list: not part of the
    product's name (Triscuit's held its flavour) and listing something (a comma, semicolon, bar or line break)."""
    if not value or value.lower() in html.unescape(name).lower():
        return False
    return bool(re.search(r"[,;|\n]", value))


def _size(item: dict) -> str | None:
    for name, value in spec_values(item):
        if name.lower() == "size":
            return value
    found = re.search(r"\s-\s*((?:\d+\s*[x\u00d7]\s*)?\d[\d.,]*\s*(?:kg|g|ml|l|oz|lbs?|pk|pack|ct)\b[^-]*)$", html.unescape(str(item.get("productName") or "")), re.I)
    return found.group(1).strip() if found else None


def _availability(item: dict) -> str | None:
    available = item.get("isAvailable")
    if available is None:
        return None
    text = "Available online" if available else "Not available online"
    inventory = item.get("inventory")
    stock = inventory.get("onlineStockLevel") if isinstance(inventory, dict) else None
    if isinstance(stock, int) and not isinstance(stock, bool):
        text += f" (online stock {stock})"
    return text


def listing_row(item: dict) -> ListingRow:
    """One grid row (a search's query-word marks are the listing's)."""
    name = item.get("productName") or item.get("productShortDescription")
    name = html.unescape(name) if isinstance(name, str) else name  # the feed sends "PB&amp;Me"
    code = item.get("productCode")
    now, was = current_price(item)
    brand = item.get("brand")
    notes = [f"item {code}"] if code else []
    variants = item.get("variants")
    if isinstance(variants, list) and len(variants) > 1:
        notes.append(f"{len(variants)} variants")
    return ListingRow(
        name=name or "-",
        url=f"{ORIGIN}/products/{slugify(name)}/p/{code}" if name and code else None,
        price=_money(now), was_price=_money(was), size=_size(item),
        brand=brand.get("name") if isinstance(brand, dict) and brand.get("name") else None,
        upc=None, availability=_availability(item), notes=notes,
    )


# ---------------------------------------------------------------- product page


class PageError(Exception):
    pass


def read_product_object(page_html: str, code: str) -> dict:
    rows = rsc_rows(rsc_text(page_html))
    for rid, (kind, body) in rows.items():
        if kind != "J" or not body.startswith("{") or f'"productCode":"{code}"' not in body or '"productName"' not in body:
            continue
        try:
            obj = json.loads(body)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("productCode") == code and ("upc" in obj or "fullDescription" in obj):
            return resolve(rows, f"${rid}")  # by its row, so a reference back to it is a cycle from the start
    raise PageError(f"the page carries no product record for {code}")


def render_product_page(page_html: str, target: Target, url: str) -> str:
    item = read_product_object(page_html, target.code)
    name = _val(item.get("productName"))
    if not name:
        raise PageError("the product record carries no name")
    name = html.unescape(name)
    now, was = current_price(item)
    brand = item.get("brand") if isinstance(item.get("brand"), dict) else {}
    raw_upc = str(item["upc"]).strip() if item.get("upc") not in (None, "", "$undefined") else ""
    code = site_code(raw_upc)
    upc = code.upc
    specs = spec_values(item)
    field = next(((n, v) for n, v in specs if n.lower().startswith("ingredient")), None)
    ingredients = field[1] if field and _ingredient_list(field[1], name) else None
    shown = [(n, v) for n, v in specs if not (ingredients and n.lower().startswith("ingredient"))]

    notes = []
    for tier in item.get("volumePrice") or []:
        if not isinstance(tier, dict):
            continue
        minimum, tier_now = tier.get("minQuantity"), _num(tier.get("salePrice"))
        if isinstance(minimum, int) and minimum > 1 and tier_now is not None:
            notes.append(f"Buy {minimum}+: {_money(tier_now)} each.")
    fulfilment = item.get("supportedFulfilmentTypes")
    avail = _availability(item) or "-"
    if isinstance(fulfilment, list) and fulfilment:
        avail += f"; fulfilment: {', '.join(str(f) for f in fulfilment)}"
    if item.get("isInStorePickupOnly"):
        avail += "; in-store pickup only"
    offer = Offer(price=_money(now), was_price=_money(was), store=STORE, availability=avail, notes=notes)

    tree = item.get("categoryTree")
    crumbs = " > ".join(
        c.get("name") for c in (tree if isinstance(tree, list) else []) if isinstance(c, dict) and c.get("name")
    )
    details = {
        **({} if upc else {"UPC": f"- ({code.note})" if code.note else "-"}),
        **({"Barcode note": code.note} if upc and code.note else {}),
        "Product code": str(item.get("productCode")),
        "Category": crumbs or "-",
    }
    rating = _val(item.get("bvRating"))
    if rating:
        details["Rating"] = f"{rating} ({_val(item.get('bvReviewCount')) or 0} reviews)"
    description = _val(item.get("fullDescription")) or _val(item.get("shortDescription"))
    if description and description.strip() == name.strip():
        description = None  # the page repeats the name as its description
    # A value of several lines is one bullet: its lines joined.
    sections = ({"Specifications": "\n".join(f"- {n}: " + "; ".join(x for x in v.split("\n") if x)
                                             for n, v in shown)} if shown else {})
    sections["Label"] = (
        "London Drugs gives no Nutrition Facts as text for this item"
        + ("" if ingredients else " and no ingredient list")
        + ": its page carries a description and specifications only; any label on the product photos is an image and is not read."
    )
    if field and not ingredients:
        why = ("repeats part of the product's name" if field[1].lower() in name.lower()
               else "lists nothing (no commas or other separators)")
        sections["Label"] += (
            f' Its "{field[0]}" specification ({field[1]}) {why}, so it is shown as a '
            "specification and is not taken for the ingredient list."
        )
    return render_product(
        None, url=url, name=name, brand=brand.get("name") or None, size=_size(item), upc=upc,
        ingredients=ingredients, offer=offer, description=description, details=details,
        extra_sections=sections, source="London Drugs",
    )


async def read_product(target: Target, *, deadline: float, browser_solver) -> dict:
    url = f"{ORIGIN}/products/{quote(target.slug)}/p/{target.code}"
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where="London Drugs product page",
                               refuse=hop_check(f"product {target.code}", "product", target.code))
    if resp.status_code == 404:
        return {"error": f"London Drugs has no product {target.code} (HTTP 404)"}
    if resp.status_code >= 400:
        return {"error": f"London Drugs answered HTTP {resp.status_code} for the product page {url}"}
    try:
        return {"content": render_product_page(resp.text or "", target, url)}
    except PageError as exc:
        return {"error": f"London Drugs product page {url}: {exc}"}


# ---------------------------------------------------------------- listing pages


def _count(value) -> int:
    """A count the payload gives as a number or a numeric string; SourceError for anything else."""
    if value in (None, "", "$undefined"):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        raise SourceError(f"London Drugs gives a count that is not a number ({value!r})") from None


@dataclass
class PageListing:
    kind: str  # "category" | "search"
    items: list[dict]
    total: int
    page_count: int
    page_size: int
    category_id: str | None = None
    category_name: str | None = None
    category_code: str | None = None
    query: str | None = None


def read_page_listing(page_html: str) -> PageListing | None:
    """The product grid of a category or search page, from its RSC payload. None: no grid."""
    text = rsc_text(page_html)
    page = Resolver(rsc_rows(text))  # one budget for the page, however many candidates it holds
    for n, found in enumerate(re.finditer(r'\{"products":"\$', text)):
        if n >= MAX_LISTING_CANDIDATES:
            break  # a real page carries one or two; each decode of a malformed one costs a scan of the page
        props = _decode_at(text, found.start())
        if not isinstance(props, dict) or "totalCount" not in props:
            continue
        if not props.get("categoryId") and "query" not in props:
            continue  # neither a category's grid nor a search's: its products are never read
        items = page.resolve(props.get("products"))
        items = items if isinstance(items, list) else []
        total, count = _count(props.get("totalCount")), _count(props.get("pageCount"))
        size = _count(props.get("pageSize")) or PAGE_SIZE
        if props.get("categoryId"):
            cid = re.escape(str(props["categoryId"]))
            named = re.search(rf'"categoryId":"{cid}","code":"([^"]+)"[^{{}}]*?"name":"([^"]*)"', text)
            return PageListing(
                "category", items, total, count, size, category_id=str(props["categoryId"]),
                category_name=named.group(2) if named else None, category_code=named.group(1) if named else None,
            )
        if "query" in props:
            return PageListing("search", items, total, count, size, query=str(props.get("query") or ""))
    return None


def action_result(text: str, field: str) -> dict:
    """The ``data[field]`` object of a server-action RSC answer; PageError when it is not one."""
    rows = rsc_rows(text)
    kind, body = rows.get("1", (None, ""))
    if kind != "J":
        raise PageError("the action answer carries no result row")
    try:
        json.loads(body)
    except ValueError:
        raise PageError("the action answer's result row is not JSON") from None
    answer = resolve(rows, "$1")  # by its row, so a reference back to it is a cycle from the start
    if not isinstance(answer, dict) or not answer.get("isSuccess"):
        raise PageError("the site reports the action failed")
    result = (answer.get("data") or {}).get(field)
    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        raise PageError(f"the action answer has no {field} items")
    return result


class StaleActionError(Exception):
    """The site answered an action with its page: the action id is from another deployment."""


async def _post_action(kind: str, action_id: str, referer: str, args: list, *, deadline: float, browser_solver) -> str:
    resp = await transport.request(
        "POST", referer, deadline=deadline, browser_solver=browser_solver, where="London Drugs listing action",
        headers={
            "Next-Action": action_id, "Accept": "text/x-component", "Content-Type": "text/plain;charset=UTF-8",
            "Origin": ORIGIN, "Referer": referer,
        },
        body=json.dumps(args, separators=(",", ":")),
    )
    ctype = next((v for k, v in (resp.headers or {}).items() if k.lower() == "content-type"), "")
    if resp.status_code >= 400:
        raise SourceError(f"London Drugs answered HTTP {resp.status_code} to its {kind} paging action")
    if "text/x-component" not in ctype:
        raise StaleActionError(kind)
    return resp.text or ""


# ---- action-id discovery (only when the known id is stale)

_HEX = r"[0-9a-f]{40}"


def _binding(name: str) -> str:
    """Pattern for ``name=(0,<loader>.$)("<action id>")``, the loader inline ``r(1234).$`` or a variable."""
    return r"(?<![\w$])" + re.escape(name) + r"=\(0,[\w$]+(?:\(\d+\))?\.\$\)\(\"(" + _HEX + r")\"\)"

def _chunk_paths(text: str, marker: str) -> list[str]:
    """Chunk files of the client component whose import row names ``marker``."""
    for found in re.finditer(r'(?m)^[0-9a-f]+:I\[\d+,\[(.*?)\],"([^"]+)"\]', text):
        paths = re.findall(r'"(static/chunks/[^"]*)"', found.group(1))
        if any(marker in p for p in paths):
            return paths
    return []


def action_id_from_category_chunk(js: str) -> str | None:
    """The id bound to the function the category grid awaits before reading ``productsSearchResult``."""
    index = js.find("productsSearchResult")
    if index < 0:
        return None
    caller = None
    for caller in re.finditer(r"await\s+([\w$]+)\(", js[max(0, index - 800):index]):
        pass
    if caller is None:
        return None
    bound = re.search(_binding(caller.group(1)), js)
    return bound.group(1) if bound else None


def search_action_module(js: str) -> tuple[str, str] | None:
    """(webpack module number, export name) of the function the search grid awaits before ``searchResult``."""
    index = js.find(".searchResult")
    if index < 0:
        return None
    call = None
    for call in re.finditer(r"await\s*\(0,\s*([\w$]+)\.([\w$]+)\)\(", js[max(0, index - 1500):index]):
        pass
    if call is None:
        return None
    before = js[:max(0, index - 1500) + call.start()]
    module = None
    for module in re.finditer(r"(?<![\w$])" + re.escape(call.group(1)) + r"=\w\((\d+)\)", before):
        pass  # the binding nearest before the call is the one in its own module scope
    return (module.group(1), call.group(2)) if module else None


def action_id_from_module(js: str, module: str, export: str) -> str | None:
    start = js.find(f"{module}:function(")
    if start < 0:
        return None
    body = js[start:start + 3000]
    alias = re.search(re.escape(export) + r":function\(\)\{return ([\w$]+)\}", body)
    if not alias:
        return None
    bound = re.search(_binding(alias.group(1)), body)
    return bound.group(1) if bound else None


async def _chunk(path: str, *, deadline: float, browser_solver, referer: str | None = None) -> str:
    """One of the page's script chunks, loaded as the page (``referer``) loads it."""
    if path in _scanned_chunks:
        _scanned_chunks.move_to_end(path)
        return _scanned_chunks[path]
    resp = await transport.get(f"{ORIGIN}/_next/{path}", deadline=deadline, browser_solver=browser_solver,
                               where="London Drugs script chunk", referer=referer,
                               refuse=hop_check("the script holding the paging action"))
    if resp.status_code != 200:
        raise SourceError(f"London Drugs answered HTTP {resp.status_code} for its script {path}")
    _scanned_chunks[path] = text = resp.text or ""
    while len(_scanned_chunks) > MAX_CHUNKS:
        _scanned_chunks.popitem(last=False)
    return text


async def discover_action(kind: str, page_html: str, *, deadline: float, browser_solver,
                          referer: str | None = None) -> str:
    """Re-read a paging action's id from the page's own bundle. SourceError says how far it got."""
    text = rsc_text(page_html)
    if kind == "category":
        paths = _chunk_paths(text, "/category/")
        page_chunks = [p for p in paths if "/page-" in p and "/category/" in p]
        for path in page_chunks:
            found = action_id_from_category_chunk(await _chunk(path, deadline=deadline, browser_solver=browser_solver, referer=referer))
            if found:
                return found
        raise SourceError("London Drugs' category paging action could not be located in its bundle (the site changed)")
    paths = _chunk_paths(text, "/search/page-")
    page_chunks = [p for p in paths if "/search/page-" in p]
    located = None
    for path in page_chunks:
        located = search_action_module(await _chunk(path, deadline=deadline, browser_solver=browser_solver, referer=referer))
        if located:
            break
    if not located:
        raise SourceError("London Drugs' search paging action could not be located in its bundle (the site changed)")
    for path in paths:
        if path in page_chunks:
            continue
        found = action_id_from_module(await _chunk(path, deadline=deadline, browser_solver=browser_solver, referer=referer), *located)
        if found:
            return found
    raise SourceError("London Drugs' search paging action could not be located in its bundle (the site changed)")


# ---- pages

def _page_url(path: str, query: dict[str, str], page: int) -> str:
    params = dict(query)
    if page > 1:
        params["page"] = str(page)
    qs = "&".join(f"{k}={quote(v)}" for k, v in params.items())
    return f"{ORIGIN}{path}" + (f"?{qs}" if qs else "")


def _rows(items: list[dict]) -> list[ListingRow]:
    return [listing_row(i) for i in items if isinstance(i, dict) and i.get("productCode")]


def _listing_notes(paging: str) -> list[str]:
    return [
        f"{PAGE_SIZE} rows per page, the site's own page size. {paging}",
        "Listing rows carry no UPC; fetch a row's link for the UPC, specifications and description.",
        "Row links build the slug from the product name as the site does; a slug it does not use is redirected "
        "to its own.",
    ]


async def _listing_via_action(kind: str, args: list, referer: str, field: str, page_html: str | None, *,
                              deadline: float, browser_solver, refuse) -> dict:
    """Run a paging action; when the site answers with its page (a stale id), re-read the id from the
    page's bundle once and run it again. ``refuse``: the page's ``hop_check``, for reading it again."""
    for attempt in (0, 1):
        try:
            text = await _post_action(kind, _actions[kind], referer, args, deadline=deadline, browser_solver=browser_solver)
            return action_result(text, field)
        except StaleActionError:
            if attempt:
                raise SourceError(
                    "London Drugs answered its paging action with a page twice; the action id could not be refreshed"
                ) from None
            if page_html is None:
                page_html = await _fetch_page(referer, deadline=deadline, browser_solver=browser_solver, refuse=refuse)
            _actions[kind] = await discover_action(kind, page_html, deadline=deadline, browser_solver=browser_solver,
                                                   referer=referer)
        except PageError as exc:
            raise SourceError(f"London Drugs' {kind} paging answer was unreadable: {exc}") from None
    raise SourceError("unreachable")  # pragma: no cover


_WARM_SECONDS = 600.0
_warm_until = 0.0  # DataDome's cookie, issued to the session by any GET, is what a POST rides on


async def _warm(what: str, *, deadline: float, browser_solver) -> None:
    if time.monotonic() < _warm_until and transport.sessions:
        return
    await _fetch_page(f"{ORIGIN}/robots.txt", deadline=deadline, browser_solver=browser_solver, refuse=hop_check(what))


async def _fetch_page(url: str, *, deadline: float, browser_solver, refuse) -> str:
    global _warm_until
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where="London Drugs page",
                               refuse=refuse)
    if resp.status_code < 400:
        _warm_until = time.monotonic() + _WARM_SECONDS
    if resp.status_code == 404:
        raise SourceError(f"London Drugs has no page {url} (HTTP 404)")
    if resp.status_code >= 400:
        raise SourceError(f"London Drugs answered HTTP {resp.status_code} for {url}")
    return resp.text or ""


_categories: dict[str, tuple[str, str | None]] = {}  # category code -> (category id, name), from a page read


def _no_grid(url: str) -> dict:
    return {"error": (
        f"London Drugs category page {url} has no product grid (a content page, or its layout changed); "
        "fetchaller does not render it as an empty category"
    )}


async def read_category(target: Target, *, deadline: float, browser_solver) -> dict:
    url = f"{ORIGIN}/category/{quote(target.slug)}/c/{target.code}"
    page = target.page
    html = None
    refuse = hop_check(f"category {target.slug!r}", "category", target.code)
    cached = _categories.get(target.code)
    if page == 1 or cached is None:
        html = await _fetch_page(url, deadline=deadline, browser_solver=browser_solver, refuse=refuse)
        grid = read_page_listing(html)
        if grid is None or grid.kind != "category" or not grid.category_id:
            return _no_grid(url)
        _categories[target.code] = (grid.category_id, grid.category_name)
        category_id, name, items, total, pages = grid.category_id, grid.category_name, grid.items, grid.total, grid.page_count
    else:
        await _warm(f"category {target.slug!r}", deadline=deadline, browser_solver=browser_solver)
        category_id, name = cached
        items, total, pages = [], 0, 0
    if page > 1:
        if pages and page > pages:
            return {"error": f"London Drugs category {target.slug!r} has {pages} pages ({total} products); there is no page {page}"}
        result = await _listing_via_action(
            "category", [category_id, {"pageSize": str(PAGE_SIZE), "startIndex": str((page - 1) * PAGE_SIZE)}],
            url, "productsSearchResult", html, deadline=deadline, browser_solver=browser_solver, refuse=refuse,
        )
        items, total, pages = result["items"], _count(result.get("totalCount")), _count(result.get("pageCount"))
        if pages and page > pages:
            return {"error": f"London Drugs category {target.slug!r} has {pages} pages ({total} products); there is no page {page}"}
        if not items:
            return {"error": f"London Drugs counts {total} products in {target.slug!r} but page {page} came back empty"}
    if not items and total == 0:
        return {"error": f"London Drugs lists no products in category {target.slug!r}; an empty category is not a result"}
    if not items:
        return {"error": f"London Drugs counts {total} products in {target.slug!r} but returned none"}
    path = f"/category/{quote(target.slug)}/c/{target.code}"
    notes = _listing_notes("The page parameter is fetchaller's: the site's server ignores it and pages by scrolling.")
    listing = Listing(
        title=f"London Drugs category: {name or target.slug}",
        kind="category", source="London Drugs (Next.js page payload; paging by its Next server action)",
        store=STORE, rows=_rows(items), total=total, page=page, page_size=PAGE_SIZE,
        first_row=(page - 1) * PAGE_SIZE + 1,
        next_url=_page_url(path, {}, page + 1) if page < pages else None, notes=notes,
    )
    return {"content": render_listing(listing)}


async def read_search(target: Target, *, deadline: float, browser_solver) -> dict:
    page, query = target.page, target.query
    url = f"{ORIGIN}/search?q={quote(query)}"
    refuse = hop_check(f"the search {query!r}", "search")
    if page == 1:
        html = await _fetch_page(url, deadline=deadline, browser_solver=browser_solver, refuse=refuse)
        grid = read_page_listing(html)
        if grid is None:
            return {"error": (
                f"London Drugs search page {url} has no product grid and no 'no results' answer fetchaller can read "
                "(its layout changed, or the page was not the search page)"
            )}
        if grid.kind == "category":
            if not grid.category_code:
                return {"error": (
                    f"London Drugs redirected the search {query!r} to the category {grid.category_name!r}, whose "
                    "code the page does not give; fetch that category from the site's menu"
                )}
            sub = Target("category", slug=slugify(grid.category_name or "category"), code=grid.category_code or "", page=1)
            return await _redirected(sub, grid, query)
        items, total, pages = grid.items, grid.total, grid.page_count
        if total > 0 and not items:
            return {"error": f"London Drugs counts {total} results for {query!r} but its page carries none of them"}
    else:
        await _warm(f"the search {query!r}", deadline=deadline, browser_solver=browser_solver)
        result = await _listing_via_action(
            "search", [query, {"q": query, "pageSize": str(PAGE_SIZE), "startIndex": str((page - 1) * PAGE_SIZE)}],
            url, "searchResult", None, deadline=deadline, browser_solver=browser_solver, refuse=refuse,
        )
        redirect = result.get("searchRedirect")
        if redirect:
            return {"error": (
                f"London Drugs redirects the search {query!r} to {ORIGIN}/{str(redirect).lstrip('/')}; "
                f"a redirect has no page {page}. Fetch that category instead"
            )}
        items, total, pages = result["items"], _count(result.get("totalCount")), _count(result.get("pageCount"))
        if not items:
            return {"error": f"London Drugs counts {total} results for {query!r} but page {page} came back empty"}
    notes = _listing_notes("The page parameter is fetchaller's: the site's server ignores it and pages by scrolling.")
    notes.insert(0, "Rows are in the site's own search order; it can match a product on fields other than its name.")
    if total == 0:
        notes.append("London Drugs' catalogue holds nothing matching this query.")
    listing = Listing(
        title=f"London Drugs search: {query}", kind="search",
        source="London Drugs (Next.js page payload; paging by its Next server action)",
        store=STORE, rows=_rows(items), total=total, page=page, page_size=PAGE_SIZE,
        first_row=(page - 1) * PAGE_SIZE + 1,
        next_url=_page_url("/search", {"q": query}, page + 1) if page < pages else None, notes=notes, query=query,
    )
    return {"content": render_listing(listing)}


async def _redirected(sub: Target, grid: PageListing, query: str) -> dict:
    """A search that the site redirects to a category: the page already is that category's first page."""
    path = f"/category/{quote(sub.slug)}/c/{sub.code}"
    notes = _listing_notes("The next page is the category's.")
    notes.insert(0, (
        f"London Drugs redirected the search {query!r} to its category {grid.category_name!r} "
        f"({ORIGIN}{path}); these are that category's products, not a text search."
    ))
    listing = Listing(
        title=f"London Drugs search: {query} (redirected to category {grid.category_name or sub.slug})",
        kind="search", source="London Drugs (Next.js page payload)", store=STORE,
        rows=_rows(grid.items), total=grid.total, page=1, page_size=PAGE_SIZE, first_row=1,
        next_url=_page_url(path, {}, 2) if grid.page_count > 1 else None, notes=notes,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    if deadline - time.monotonic() < MIN_REQUEST_BUDGET:
        return {"error": "London Drugs: the timeout leaves no time for a request"}
    try:
        if target.kind == "unserved":
            return {"error": f"London Drugs: {target.problem}"}
        if target.kind == "product":
            return await read_product(target, deadline=deadline, browser_solver=browser_solver)
        if target.kind == "category":
            return await read_category(target, deadline=deadline, browser_solver=browser_solver)
        return await read_search(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"londondrugs {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("londondrugs", frozenset(HOSTS), matches, handle, cold_solve=True))
