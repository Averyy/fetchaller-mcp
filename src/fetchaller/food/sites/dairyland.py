"""Dairyland (www.dairyland.ca, Saputo): product, category, products-index and search pages.

A brand site: it sells nothing, so there is no price, store or stock, and it publishes **no UPC**. Sitecore,
server-rendered; English under ``/en/``, French under ``/fr-ca/`` (``produits``, ``recherche``). Measured
2026-12-07 with plain wafer (an Imperva ``_Incapsula_Resource`` script is on every page but no challenge
was served).

- **Product** ``/en/products/<category>/<slug>`` (``#productContainer``): name, description, pack sizes under
  "Available in:" (``Tub: 500 G``), and **ingredients as text**. The **Nutrition Facts table is an image**
  (a ``saputo.canto.com`` JPG/PNG in the "Nutrition Information" modal) with no text behind it, so no
  nutrient is read: the page says so and gives the image URL. Nothing is OCR'd or guessed.
- **Category** ``/en/products/<category>`` (``#itemsContainer .product-brand``) and the products **index**
  ``/en/products`` (``#itemsContainer .grid-item``, the 13 categories): one page, every row, no paging. Which
  of the three a URL is comes from the page, not the URL shape (``/en/products/regular-milk/6percent-milk`` is a
  product, ``/en/products/regular-milk`` a category).
- **Search** ``/en/search?q=<q>[&page=N][&perpage=12|24|50|100][&sort=score|az|za]``: the page is a Vue shell
  over ``POST /api/LuceneSearch/DoSearch`` (form body ``searchTerm``, ``siteId``, ``perPage``, ``page``,
  ``sortType``, ``category``; the ``sc_*`` query values and ``siteId`` are the search page's own public
  values, read from it). The index covers products, product categories **and recipes/articles**; every row
  says which. A query with no match answers 200 with zero results, so the total counts matches. The
  ``DoSearch`` call names the search page as its Referer, as the page's own script does.
"""

from __future__ import annotations

import copy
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
from ..page import SiteHandler, register
from ..product import render_product
from ..words import visible
from . import _maker
from ._http import Transport
from ._maker import NO_PRICE, NO_STORE

HOSTS = ("www.dairyland.ca", "dairyland.ca")
ORIGIN = "https://www.dairyland.ca"
BRAND = "Dairyland"
PER_PAGE_CHOICES = (12, 24, 50, 100)  # the site's own choices; its default is 12
SORTS = ("score", "az", "za")
CONFIG_TTL = 3600.0  # the search page's public site/item ids are stable

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Dairyland", limiter, on_close=lambda: _config.clear())

_PAGE = re.compile(r"^/(?P<lang>en|fr-ca)/(?P<root>products|produits)(?P<rest>(?:/[^/]+){0,2})/?$", re.IGNORECASE)
_SEARCH = re.compile(r"^/(?P<lang>en|fr-ca)/(?P<root>search|recherche)/?$", re.IGNORECASE)
_TEMPLATES = {
    "Product Details Page": "product",
    "Product Category Landing Page": "product category",
    "Recipe Details Page": "recipe",
}
_config: dict[str, tuple[float, dict]] = {}


@dataclass(frozen=True)
class Target:
    kind: str  # "page" | "search"
    lang: str  # "en" | "fr-ca"
    path: str = ""
    query: str = ""
    page: int = 1
    per_page: int = 12
    sort: str = "score"
    notes: tuple[str, ...] = ()


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    if found := _PAGE.match(path):
        # The page takes no parameters (it draws every row at once): a later page is refused, the rest named.
        raw_page = (qs.get("page") or [""])[0]
        valid = raw_page.isdecimal() and int(raw_page) > 0
        page = int(raw_page) if valid else 1
        ignored = sorted(k for k in qs if k != "page" or not valid)
        notes = (f"The URL's {', '.join(ignored)} parameter{'s' if len(ignored) > 1 else ''} "
                 f"{'are' if len(ignored) > 1 else 'is'} not applied.",) if ignored else ()
        return Target("page", found["lang"].lower(), path.rstrip("/"), page=page, notes=notes)
    if found := _SEARCH.match(path):
        notes = []
        raw_page = (qs.get("page") or [""])[0]
        page = int(raw_page) if raw_page.isdecimal() and int(raw_page) > 0 else 1
        raw_pp = (qs.get("perpage") or [""])[0]
        per_page = int(raw_pp) if raw_pp.isdecimal() and int(raw_pp) in PER_PAGE_CHOICES else 12
        if raw_pp and not (raw_pp.isdecimal() and int(raw_pp) in PER_PAGE_CHOICES):
            notes.append(f"The URL's perpage={raw_pp} is not one of {', '.join(map(str, PER_PAGE_CHOICES))}; 12 is used.")
        sort = (qs.get("sort") or ["score"])[0].lower()
        if sort not in SORTS:
            notes.append(f"The URL's sort={sort!r} is not one of {', '.join(SORTS)}; score (relevance) is used.")
            sort = "score"
        if (qs.get("category") or [""])[0]:
            notes.append("The URL's category filter is not applied.")
        return Target("search", found["lang"].lower(), found["root"].lower(), " ".join((qs.get("q") or [""])[0].split()),
                      page, per_page, sort, tuple(notes))
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


def _text(node) -> str:
    return visible(node.get_text(" ")) if node is not None else ""


def _clean(value: str | None) -> str:
    return visible(html_lib.unescape(value or ""))


# ---------------------------------------------------------------- product

# The product block's other parts: a copy of them inside the "View More" copy is not description.
_NOT_DESCRIPTION = ("h1, h2, h3, h4, button, script, style, .body-copy, .nutrition-container, .modal, "
                    "#productDescriptionText, #ingredients, #nutritionName")


def _more_copy(box, kept: list[str]) -> list[str]:
    """The "View More" copy's own paragraphs. Once (2026-12-09) it held the product block's other text too (the
    title, the description again, "Available in", the buttons, the Nutrition Information modal with the
    ingredients): those blocks, and any text already kept, are left out."""
    if box is None:
        return []
    box = copy.copy(box)  # the page's own blocks stay where they are for the reads after this one
    for node in box.select(_NOT_DESCRIPTION):
        node.decompose()
    parts = [_text(p) for p in box.find_all("p")] or [_text(box)]
    return [t for t in dict.fromkeys(parts) if t and t not in kept]


def render_product_page(page_html: str, slug: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    root = soup.select_one("#productContainer")
    h1 = root.select_one("h1") if root is not None else None
    name = _text(h1)
    if root is None or not name:
        raise SourceError(
            f"Dairyland's page for {slug!r} has no product block (#productContainer with a title); the layout may "
            "have changed, so nothing is rendered rather than a blank product"
        )
    description_parts, sizes = [], []
    box = root.select_one("#productDescriptionText")
    if box is not None:
        in_sizes = False
        for node in box.find_all(["p", "h4", "div"], recursive=True):
            if node.name == "h4":
                in_sizes = bool(re.match(r"(?i)(available in|offert en|disponible)", _text(node)))
                continue
            if node.name == "div" and in_sizes:
                sizes += [_text(p) for p in node.find_all("p") if _text(p)] or ([_text(node)] if _text(node) else [])
                in_sizes = False
            elif node.name == "p" and not in_sizes and node.find_parent("div") is box and _text(node):
                description_parts.append(_text(node))
    description_parts += _more_copy(root.select_one("#productAdditionalDescriptionText"), [name, *description_parts])
    ingredients = _text(soup.select_one("#ingredients")) or None
    image = soup.select_one("#nutritionImage img, #nutritionImage image")
    image_url = None
    if image is not None and image.get("src"):
        image_url = html_lib.unescape(html_lib.unescape(str(image["src"])))
    crumbs = [_text(a) for a in soup.select(".breadcrumb a, .breadcrumbs a, nav[aria-label*=readcrumb] a") if _text(a)]
    details = {"Sold here": NO_PRICE, "UPC": "not given by dairyland.ca"}
    if len(crumbs) > 2:
        details["Category"] = " > ".join(crumbs[1:])
    unreadable = None
    if image_url:
        unreadable = (f"publishes its Nutrition Facts table only as an image ({image_url}), which carries no text and "
                      "is not read here")
    size = "; ".join(sizes) or None
    return render_product(
        None, url=url, name=name, brand=BRAND, size=size, ingredients=ingredients,
        allergens=_maker.allergens_from(ingredients, None),
        description="\n\n".join(description_parts) or None, details=details, source="Dairyland",
        label_unreadable=unreadable, priced=False,
    )


# ---------------------------------------------------------------- category and index


def render_items_page(page_html: str, target: Target, url: str) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    items = soup.select("#itemsContainer .product-brand")
    kind = "products"
    if not items:
        items = soup.select("#itemsContainer .grid-item")
        kind = "categories"
    if not items:
        return {"error": f"Dairyland page {url} lists nothing (no #itemsContainer products or categories) and is not "
                         "a product page; the layout may have changed, so nothing is rendered"}
    if target.page > 1:
        return {"error": f"Dairyland draws every row of this page at once, so there is no page {target.page}. "
                         f"Page 1: {url}"}
    rows = []
    for item in items:
        link = item.select_one("h3 a[href]") or item.select_one("a[href]")
        if link is None:
            continue
        name = _text(link)
        sizes = _text(item.select_one(".description")) if kind == "products" else ""
        rows.append(ListingRow(
            name=name or "-", url=ORIGIN + str(link["href"]) if str(link["href"]).startswith("/") else str(link["href"]),
            brand=BRAND if kind == "products" else None, size=sizes or None,
            notes=["product category: open it for its products"] if kind == "categories" else [],
        ))
    title = _text(soup.find("h1")) or target.path
    notes = ["The listing gives no UPC; the size column is the site's \"Available in\" line (pack type and "
             "sizes)."]
    notes.append("The page lists every row at once; the site has no paging here.")
    if kind == "categories":
        notes.append("These rows are product categories, not products.")
    notes += target.notes
    listing = Listing(
        title=f"Dairyland: {title}", kind="category", source="Dairyland (dairyland.ca product pages)", store=NO_STORE,
        rows=rows, total=len(rows), page=1, next_url=None, notes=notes, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- search


def _search_page_url(target: Target) -> str:
    return f"{ORIGIN}/{target.lang}/{target.path}?q={quote(target.query)}"


def parse_search_config(page_html: str) -> dict:
    """The search page's own public values: its ``args`` block and hidden ``siteId``."""
    soup = BeautifulSoup(page_html, "lxml")
    site = soup.select_one("input#siteId")
    out = {"site_id": str(site.get("value") or "") if site is not None else ""}
    for key in ("sc_itemid", "sc_site", "sc_lang", "sc_mode"):
        found = re.search(rf'{key}\s*:\s*"([^"]*)"', page_html)
        out[key] = found.group(1) if found else ""
    if not out["site_id"] or not out["sc_itemid"] or not out["sc_site"]:
        raise SourceError("Dairyland's search page does not carry its site id and item id (siteId, args.sc_itemid, "
                          "args.sc_site); the search has changed, so nothing is rendered")
    return out


def _search_api_url(cfg: dict) -> str:
    query = urlencode({"sc_itemid": cfg["sc_itemid"], "sc_mode": cfg["sc_mode"], "sc_lang": cfg["sc_lang"],
                       "sc_site": cfg["sc_site"]})
    return f"{ORIGIN}/api/LuceneSearch/DoSearch?{query}"


def _page_url(target: Target, page: int) -> str:
    return (f"{ORIGIN}/{target.lang}/{target.path}?q={quote(target.query)}&page={page}"
            f"&perpage={target.per_page}&sort={target.sort}")


def render_search(answer: dict, target: Target) -> dict:
    results = answer.get("Results") if isinstance(answer, dict) else None
    if not isinstance(results, dict) or not isinstance(results.get("Results"), list) \
            or not isinstance(results.get("TotalItems"), int) or not isinstance(results.get("TotalPages"), int):
        return {"error": "Dairyland's search answered without Results.TotalItems/TotalPages/Results; the service may "
                         "have changed, so nothing is rendered"}
    total, pages = results["TotalItems"], results["TotalPages"]
    rows = []
    for hit in results["Results"]:
        if not isinstance(hit, dict):
            continue
        link = str(hit.get("Link") or "")
        kind = _TEMPLATES.get(str(hit.get("TemplateName") or ""), str(hit.get("TemplateName") or "page"))
        rows.append(ListingRow(
            name=_clean(hit.get("Name")) or "-", url=ORIGIN + link if link.startswith("/") else (link or None),
            brand=BRAND if kind == "product" else None, notes=[f"type: {kind}"],
        ))
    if not rows and target.page > 1 and total > 0:
        return {"error": f"Dairyland has no page {target.page} of this search ({total} results, {pages} pages of "
                         f"{target.per_page}). Page 1: {_page_url(target, 1)}"}
    notes = [
        "The listing gives no UPC or size.",
        "The site's search covers products, product categories and recipes or articles; each row's type is in "
        "its notes. Order is the site's relevance score unless sort=az or za is in the URL.",
        f"{target.per_page} rows per page (add &perpage=100 for the most per request).",
        *target.notes,
    ]
    suggestion = _clean(answer.get("Suggestion"))
    if suggestion:
        notes.append(f"The site suggests: {suggestion}.")
    if not rows:
        notes.append("No result matches this query.")
    listing = Listing(
        title=f"Dairyland search: {target.query}", kind="search", source="Dairyland (dairyland.ca site search)",
        store=NO_STORE, rows=rows, total=total, page=target.page, page_size=target.per_page,
        next_url=_page_url(target, target.page + 1) if target.page < pages else None, notes=notes,
        query=target.query, query_count_exact=True, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def _search(target: Target, page_url: str, *, deadline: float, browser_solver) -> dict:
    cached = _config.get(target.lang)
    if cached is None or cached[0] < time.monotonic():
        resp = await transport.get(_search_page_url(target), deadline=deadline, browser_solver=browser_solver,
                                   where="Dairyland search page")
        if resp.status_code >= 400:
            return {"error": f"Dairyland's search page answered HTTP {resp.status_code}"}
        cached = (time.monotonic() + CONFIG_TTL, parse_search_config(resp.text or ""))
        _config[target.lang] = cached
    cfg = cached[1]
    body = urlencode({"searchTerm": target.query, "siteId": cfg["site_id"], "perPage": target.per_page,
                      "page": target.page, "sortType": target.sort, "category": ""})
    resp = await transport.request(
        "POST", _search_api_url(cfg), deadline=deadline, browser_solver=browser_solver, where="Dairyland search",
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                 "X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/javascript, */*; q=0.01"},
        body=body, referer=page_url,  # the search page's own script makes this call
    )
    if resp.status_code >= 400:
        _config.pop(target.lang, None)
        return {"error": f"Dairyland's search service answered HTTP {resp.status_code}"}
    try:
        answer = json.loads(resp.text or "")
    except ValueError:
        _config.pop(target.lang, None)
        return {"error": "Dairyland's search service did not answer JSON; the service may have changed, so "
                         "nothing is rendered"}
    return render_search(answer, target)


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "search":
            if not target.query:
                return {"error": "Dairyland's search needs a query: /en/search?q=<words>"}
            return await _search(target, _maker.on_origin(ORIGIN, url), deadline=deadline, browser_solver=browser_solver)
        request_url = ORIGIN + quote(target.path, safe="/-_.~%")
        resp = await _maker.get_same_page(
            transport, request_url, hosts=HOSTS, label="Dairyland", where="Dairyland", deadline=deadline,
            browser_solver=browser_solver)
        if resp.status_code == 404:
            return {"error": f"Dairyland has no page at {request_url} (HTTP 404)"}
        if resp.status_code >= 400:
            return {"error": f"Dairyland answered HTTP {resp.status_code} for {request_url}"}
        text = resp.text or ""
        if 'id="productContainer"' in text:
            return {"content": render_product_page(text, target.path.rsplit("/", 1)[-1], request_url)}
        return render_items_page(text, target, request_url)
    except SourceError as exc:
        log(f"dairyland {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("dairyland", frozenset(HOSTS), matches, handle))
