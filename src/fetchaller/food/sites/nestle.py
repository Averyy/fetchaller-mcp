"""Nestle Canada (www.madewithnestle.ca, French twin www.faitavecnestle.ca): product, brand-range and search pages.

Measured 2026-12-07 with plain wafer, no challenge. An Adobe Experience Manager site whose pages are fully
server-rendered, so every read is one GET:

- **Product** (template ``nestle-product-page``, ``/<brand>/products/<slug>.html`` and some shorter paths): name
  (``h1``), pack size, description, a Features tab, the Nutrition Information table (serving line in an ``h4``) and
  the Ingredients tab. The page has **no UPC field**; the "Buy now" button's PriceSpider ``ps-sku`` is the 12-digit
  UPC-A (the check digit validates, and the site's own search finds the product by it), so it is shown as the UPC
  with that said. The slider below the product holds *other* products' ``ps-sku``s and is never read.
- **Brand range** (template ``nestle-brand-page``, ``/<brand>/products.html`` and sub-ranges): ``nestle-listing``
  cards, each with the product link and its ``ps-sku``; every card is on the page (81 for KitKat, no paging), and
  the same product can appear in two sections, so rows are de-duplicated by link.
- **Search** ``/search.html?q=``: server-rendered, 10 results per page, ``page=N``, ``sort=title``, the exact
  ``data-search-count``. It matches title, description and the ``ps-sku``, so a UPC finds its product. Cards carry
  title and description only (no UPC, size or price). It ranks: the listing marks rows whose title and description
  lack the query words, except for a UPC query, whose product carries the code only in its SKU.
- No card names its brand: a row's brand is the brand menu every page carries, matched on the first segment of
  the row's address (``/kit-kat/...`` is "Kit Kat"). A product's is its breadcrumb's brand step, or the menu's
  when a shorter path (``/kit-kat/<slug>.html``) leaves the breadcrumb without one.
- faitavecnestle.ca writes a % Daily Value sign first ("% 15"); ``_maker`` reads it as a percent.

Nestle's brand sites sell nothing: no price, no store. A page of another template (brand landing pages and the
like) is rendered by the ordinary page reader from the response already read, so it is never fetched twice;
recipes, help and promotions are not matched at all. A brand-range template with no cards it can read is an
error when anything marks it a range (listing markup, a "Buy now" ``ps-sku`` button, or a ``products.html`` /
``produits.html`` address); one with none of those is a brand content page (``/nescafe/80degrees.html``),
rendered as a page like any other template.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport

HOSTS = ("www.madewithnestle.ca", "madewithnestle.ca", "www.faitavecnestle.ca", "faitavecnestle.ca")
SEARCH_PAGE_SIZE = 10
SOURCE = "Nestle Canada"

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Nestle Canada", limiter)

_NOT_PAGES = {"help", "aide", "errors", "content", "etc.clientlibs", "bin", "libs", "apps"}
# Pages under a brand that are never a product or a range: recipes, promotions, contests (read by the page reader).
_NOT_PRODUCT_SEGMENTS = {"recipes", "recettes"}
_NOT_PRODUCT_LEAVES = {"promotions.html", "promotion.html", "contests.html", "contest.html", "concours.html",
                       "contact-us.html", "nous-joindre.html"}
_RANGE_LEAVES = {"products.html", "produits.html"}  # a brand's range address (English and French sites)


@dataclass(frozen=True)
class Target:
    host: str
    kind: str  # "page" (product or range, by template) | "search" | "unserved"
    path: str = ""
    query: str = ""
    page: int = 1
    sort: str = ""
    problem: str | None = None
    notes: tuple[str, ...] = ()

    @property
    def origin(self) -> str:
        return f"https://{self.host}"


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host not in HOSTS:
        return None
    host = "www." + host.removeprefix("www.")
    path = parts.path or "/"
    segs = [s for s in path.split("/") if s]
    if path.rstrip("/") == "/search.html":
        query = " ".join((qs.get("q") or [""])[0].split())
        page_raw = (qs.get("page") or ["1"])[0] or "1"
        sort = (qs.get("sort") or [""])[0]
        if not query:
            return Target(host, "unserved", problem="/search.html needs a query (?q=...)")
        if not page_raw.isdecimal() or int(page_raw) < 1:
            return Target(host, "unserved", problem=f"page={page_raw!r} is not a page number; pages count from 1")
        if sort not in ("", "title"):
            return Target(host, "unserved", problem=f"sort={sort!r} is not one the site offers (relevance by default, or title)")
        ignored = sorted(k for k in qs if k not in ("q", "page", "sort"))
        notes = (f"The URL's {', '.join(ignored)} parameter(s) are not applied.",) if ignored else ()
        return Target(host, "search", query=query, page=int(page_raw), sort=sort, notes=notes)
    if len(segs) >= 2 and segs[-1].endswith(".html") and segs[0] not in _NOT_PAGES \
            and not _NOT_PRODUCT_SEGMENTS.intersection(s.lower() for s in segs) \
            and segs[-1].lower() not in _NOT_PRODUCT_LEAVES:
        return Target(host, "page", path="/" + "/".join(quote(s, safe="%") for s in segs))
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


_text = _maker.text


def _template(soup: BeautifulSoup) -> str:
    meta = soup.find("meta", attrs={"name": "template"})
    return str(meta.get("content") or "") if meta is not None else ""


def _clean_title(title: str) -> str:
    return re.sub(r"\s*\|\s*Nestl[ée]\s*(?:CA|Canada)\s*$", "", title or "").strip()


# ---------------------------------------------------------------- product


def parse_label(soup: BeautifulSoup) -> tuple[str | None, float | None, list[Nutrient]]:
    """(serving line, calories, nutrients) of the Nutrition Information table, or (None, None, []) with none."""
    table = soup.select_one("table.product-tabs__table")
    if table is None:
        return None, None, []
    heading = table.find_previous("h4")
    serving = _text(heading) or None
    calories = None
    nutrients: list[Nutrient] = []
    for row in table.select("tbody tr"):
        cells = row.find_all("td")
        if not cells:
            continue
        name = _text(cells[0])
        amount = _text(cells[1]) if len(cells) > 1 else ""
        dv = _text(cells[2]) if len(cells) > 2 else ""
        if not name:
            continue
        if name.lower() in ("calories", "calorie"):
            value = _maker.calories_of(amount)
            if value is not None:
                calories = value
                continue
        child = "product-tabs__table__child" in (cells[0].get("class") or [])
        nutrients.append(_maker.nutrient(f"↳ {name}" if child else name, amount, dv))
    return serving, calories, nutrients


def render_product_page(page_html: str, url: str, host_label: str) -> str | None:
    """Markdown of a product page, or None when the page is not a product template. SourceError when it is
    one but has no name (the layout changed): nothing is rendered rather than a blank product."""
    soup = BeautifulSoup(page_html, "lxml")
    if _template(soup) != "nestle-product-page":
        return None
    desc = soup.select_one(".nestle-product-description")
    name = _text(desc.select_one("h1")) if desc is not None else ""
    if desc is None or not name:
        raise SourceError(
            f"{host_label}'s product page {url} has no product block (.nestle-product-description with a title); "
            "the layout may have changed, so nothing is rendered rather than a blank product"
        )
    size = _text(desc.select_one(".nestle-product-description__weight")) or None
    crumbs = [_text(a) for a in soup.select(".nestle-breadcrumb__link")]
    # home > brand > product; a product at /<brand>/<slug>.html has no brand crumb, and the page's brand menu
    # names its first path segment, as for a listing's cards
    parts = urlsplit(url)
    brand = crumbs[1] if len(crumbs) >= 3 else brand_of(url, brand_menu(soup, f"{parts.scheme}://{parts.netloc}"))
    sku_node = desc.select_one("[ps-sku]")
    sku = str(sku_node.get("ps-sku") or "").strip() if sku_node is not None else ""
    code = _maker.barcode(sku) if sku else None
    upc = code.upc if code else None
    description = _text(desc.select_one(".nestle-product-description__description")) or None
    tags = [_text(li) for li in desc.select(".nestle-product-description__tags li") if _text(li)]

    ingredients = allergens = None
    ing = soup.select_one(".product-tabs__ingredient")
    if ing is not None:
        paragraphs = ["\n".join(s.strip() for s in p.get_text("\n").split("\n") if s.strip()) for p in ing.find_all("p")]
        text = "\n".join(p for p in paragraphs if p)
        main, allergens = _maker.split_allergens(" ".join(text.split()))
        ingredients = main or None
    serving, calories, nutrients = parse_label(soup)
    notes = []
    if any(n.name.startswith("↳") for n in nutrients):
        notes.append("↳ marks a row the site indents under the row above it.")
    record = _maker.label_record(
        name=name, brand=brand, size=size, code=code, serving=serving, calories=calories, nutrients=nutrients,
        ingredients=ingredients, allergens=allergens, source=SOURCE, ids={"ps-sku": sku} if sku else {},
        via=f"{host_label} product page (HTML)", notes=notes,
    )
    features = None
    panel = soup.select_one("#tabpanel-1")
    if panel is not None and _text(panel):
        features = "\n".join(f"- {_text(li)}" for li in panel.find_all("li") if _text(li)) or _text(panel)
    details = {"Sold here": _maker.NO_PRICE}
    if upc:
        details["UPC source"] = "the page's 'Buy now' (PriceSpider) SKU, a 12-digit UPC-A; the page has no UPC field"
    _maker.code_details(details, code, absent="not given by the page")
    unreadable = None
    if record is None and soup.select_one("table.product-tabs__table") is not None:
        unreadable = "its Nutrition Information table could not be read (it is not in the layout this reader knows)"
    if tags:
        details["Tags"] = ", ".join(tags)
    return render_product(
        record, url=url, name=name, brand=brand, size=size, upc=upc, ingredients=ingredients, allergens=allergens,
        description=description, details=details, source=host_label, label_unreadable=unreadable,
        extra_sections={"Features and benefits": features} if features else None, priced=False,
    )


# ---------------------------------------------------------------- range listings


def brand_menu(soup: BeautifulSoup, origin: str) -> dict[str, str]:
    """The brand menu every page of the site carries: a brand's path segment -> its name as the menu writes it
    ("kit-kat" -> "Kit Kat"). Cards carry no brand; a product's address starts with its brand's segment. An
    entry several brands share (Big Turk, Crunch and Mirage on one page) names none of them."""
    host = urlsplit(origin).hostname
    names: dict[str, set[str]] = {}
    for link in soup.select("div.submenu a.submenu-group__item[href]"):
        parts = urlsplit(urljoin(origin + "/", str(link["href"])))
        found = re.fullmatch(r"/([^/]+)\.html", parts.path)
        name = _text(link.select_one(".submenu-group__item--title")) or _text(link)
        if found and name and (parts.hostname or "").lower() == host:
            names.setdefault(found.group(1).lower(), set()).add(name)
    return {segment: next(iter(found)) for segment, found in names.items() if len(found) == 1}


def brand_of(url: str, menu: dict[str, str]) -> str | None:
    segments = [s for s in urlsplit(url).path.split("/") if s]
    return menu.get(segments[0].lower()) if len(segments) >= 2 else None


def parse_range(soup: BeautifulSoup, origin: str) -> list[ListingRow]:
    rows: list[ListingRow] = []
    seen: set[str] = set()
    menu = brand_menu(soup, origin)
    for card in soup.select("a.nestle-listing__card"):
        href = str(card.get("href") or "")
        if not href or href in seen:
            continue
        seen.add(href)
        name = _text(card.select_one(".nestle-listing__name")) or str(card.get("aria-label") or "").removeprefix("View details for ")
        button = card.select_one("[ps-sku]")
        raw = str(button.get("ps-sku") or "") if button is not None else ""
        code = _maker.barcode(raw) if raw else None
        link = href if href.startswith("http") else origin + href
        rows.append(ListingRow(name=name or "-", url=link, brand=brand_of(link, menu), upc=code.upc if code else None,
                               notes=[code.note] if code and code.note else []))
    return rows


def render_range_page(page_html: str, url: str, target: Target, host_label: str) -> str | None:
    """Markdown of a brand range, None when the page is not one; SourceError for a range with no cards it can
    read (a layout this reader does not know, never prose rendered in its place). The template also serves brand
    content pages (/nescafe/80degrees.html), and a page is taken for one only when nothing marks it a range: no
    listing markup, no "Buy now" (``ps-sku``) button, and not the brand's range address (products.html,
    produits.html). Sub-ranges have no fixed address (/nescafe/espresso-concentrates.html), but carry the buttons."""
    soup = BeautifulSoup(page_html, "lxml")
    if _template(soup) != "nestle-brand-page":
        return None
    rows = parse_range(soup, target.origin)
    if not rows and target.path.rsplit("/", 1)[-1].lower() not in _RANGE_LEAVES \
            and soup.select_one("section.nestle-listing, a.nestle-listing__card, [ps-sku]") is None:
        return None
    if not rows:
        raise SourceError(f"{host_label}'s range page {url} has no product cards (a.nestle-listing__card); the "
                          "layout may have changed, so nothing is rendered rather than an empty range")
    heading = _text(soup.select_one("h1"))
    title = _clean_title(heading or _text(soup.title)) or target.path
    listing = Listing(
        title=f"{host_label}: {title}", kind="category", source=f"{host_label} brand page (HTML)",
        store=_maker.NO_STORE,
        rows=rows, total=None, page=1, next_url=None, priced=False,
        notes=[
            "Every product card on the page is listed (the site pages nothing and gives no count); a product linked "
            "from two sections is shown once. The UPC is each card's 'Buy now' (PriceSpider) SKU, a 12-digit UPC-A.",
            "Size is not on the card; open a row for its size, ingredients and Nutrition Facts. The brand is the "
            "site's brand menu entry for the start of the row's address.",
        ],
    )
    return render_listing(listing)


# ---------------------------------------------------------------- search


def _search_url(target: Target, page: int) -> str:
    params = {"q": target.query}
    if target.sort:
        params["sort"] = target.sort
    if page > 1:
        params["page"] = str(page)
    return f"{target.origin}/search.html?{urlencode(params)}"


def render_search(page_html: str, target: Target, host_label: str) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    root = soup.select_one("[data-nestle-search-results-page]")
    if root is None:
        raise SourceError(
            f"{host_label}'s search page has no results block (data-nestle-search-results-page); "
            "the layout may have changed, so no results are claimed"
        )
    count_raw = str(root.get("data-search-count") or "")
    if not count_raw.isdecimal():
        raise SourceError(f"{host_label}'s search page gave no result count (data-search-count={count_raw!r})")
    total = int(count_raw)
    digits_query = target.query.replace(" ", "").isdecimal() and len(target.query.replace(" ", "")) >= 8
    rows: list[ListingRow] = []
    menu = brand_menu(soup, target.origin)
    for item in root.select("a.nestle-search-results__card"):
        href = str(item.get("href") or "")
        title = _clean_title(_text(item.select_one(".nestle-search-results__card-title"))) or "-"
        desc = _text(item.select_one(".nestle-search-results__card-desc"))
        rows.append(ListingRow(name=title, url=href or None, brand=brand_of(href, menu), query_text=desc or None))
    notes = [
        f"{SEARCH_PAGE_SIZE} results per page (the site's own). Search cards give the title only (the brand is the "
        "site's brand menu entry for the start of the row's address); open a row for "
        "its UPC, size, ingredients and Nutrition Facts.",
        "The site orders by relevance (or title with sort=title) over titles, descriptions and the product SKU, "
        "and its results include pages that are not products.",
        *target.notes,
    ]
    if digits_query:
        notes.append("A UPC finds its product because the site indexes the product's 'Buy now' SKU, which is its UPC-A "
                     "(so no row is marked for lacking the code in its title).")
    if total == 0:
        notes.append("The site found nothing for this query.")
    elif not rows:
        last = -(-total // SEARCH_PAGE_SIZE)
        return {"error": f"{host_label} counts {total} results for {target.query!r} on {last} pages; there is no page {target.page}"}
    listing = Listing(
        title=f"{host_label} search: {target.query}", kind="search", source=f"{host_label} search page (HTML)",
        store=_maker.NO_STORE, rows=rows, total=total,
        page=target.page, page_size=SEARCH_PAGE_SIZE,
        next_url=_search_url(target, target.page + 1) if target.page * SEARCH_PAGE_SIZE < total else None,
        notes=notes, query=None if digits_query else target.query, query_fields=("description",), priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


def _label(target: Target) -> str:
    return "Nestle Canada" if target.host.endswith("madewithnestle.ca") else "Nestle Canada (French site)"


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    label = _label(target)
    try:
        if target.kind == "unserved":
            return {"error": f"{label}: {target.problem}"}
        if target.kind == "search":
            resp = await transport.get(_search_url(target, target.page), deadline=deadline,
                                       browser_solver=browser_solver, where=f"{label} search")
            if resp.status_code >= 400:
                return {"error": f"{label} search answered HTTP {resp.status_code}"}
            return render_search(resp.text or "", target, label)
        page_url = target.origin + target.path
        resp = await _maker.get_same_page(
            transport, page_url, hosts=HOSTS, label=label, where=f"{label} page", deadline=deadline,
            browser_solver=browser_solver)
        if resp.status_code == 404:
            return {"error": f"{label} has no page at {page_url} (HTTP 404)"}
        if resp.status_code >= 400:
            return {"error": f"{label} answered HTTP {resp.status_code} for {page_url}"}
        body = resp.text or ""
        content = render_product_page(body, url, label)
        if content is None:
            content = render_range_page(body, url, target, label)
        if content is None:  # another template: rendered from this one request, never fetched again
            return await _maker.page_as_markdown(body, page_url)
        return {"content": content}
    except SourceError as exc:
        log(f"nestle {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("nestle", frozenset(HOSTS), matches, handle))
