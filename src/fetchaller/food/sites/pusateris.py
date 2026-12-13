"""Pusateri's Fine Foods (www.pusateris.com): product, category, all-products and search pages of its Odoo shop.

Measured 2026-12-07 with plain wafer, no challenge. ``pusateris.com`` (no ``www``) answers a one-frame
wrapper around ``www.pusateris.com``; both hosts are read from ``www``. The shop is Odoo's website_sale, all
server-rendered HTML, one GET per page:

- **Product** ``/shop/<slug>-<id>``: name, a short description, price, and a "Barcode:" line (plus an
  "Ingredients:" line on some food). There is **no Nutrition Facts**, so a label is never rendered.
- **Listing** ``/shop`` (all, 215 pages), ``/shop/page/N``, ``/shop/category/<slug>-<id>[/page/N]`` and
  ``?search=<q>``: 32 cards a page (name, price, link, a "New!" ribbon), no barcode. The site gives **no
  result count**; its pager is a window of five page links. The exact total is only known on the last page
  (``(last - 1) * 32 + rows``).

Traps, each of which fails by rendering something plausible:

- **A page past the end is clamped, not an error**: ``/shop/page/999`` answers 200 with the last page's
  rows and that page highlighted in the pager. The highlighted page is compared with the one asked for.
- **A barcode is whatever the store typed**: usually the GTIN with its check digit dropped (11 digits for a
  UPC-A, 12 for an EAN-13), which is completed and marked; a 12-digit code that already passes is kept but
  called unconfirmed. PLUs and ``2xxxxx00000`` weight codes are store codes: shown as given, never as a UPC.
- **The unit price is partly zero**: the markup carries ``$0.00 / 100 g`` for items sold each; the site's JS
  hides figures that are 0, so zero is never printed as a price.
- **A weighed item's price is per lb**: "$40.99" for a "0.45lb" cheese is its price per LB (base unit LB,
  base price = price). The product price says "/ lb" plus an estimate from the name's weight; the grid card
  carries no unit at all, so a listing says its prices may be per lb rather than marking rows it cannot tell.
- An unknown category or product is a real 404; a search with no match is a 200 "No results" page, reported as
  a search that matched nothing. A category id is redirected to its own slug (followed); a redirect anywhere else
  (``/shop/category/2218`` answered 302 to the home page) is an error, never the listing read off another page.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urljoin, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import check_digit, complete_stem, site_code
from ._http import Transport

HOSTS = ("www.pusateris.com", "pusateris.com")
ORIGIN = "https://www.pusateris.com"
PAGE_SIZE = 32  # the shop grid's data-ppg
STORE = "Pusateri's Fine Foods, 1539 Avenue Road, Toronto (its only store; the shop's Default price list)"

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Pusateri's", limiter)

_PRODUCT = re.compile(r"^/shop/(?P<slug>[^/]+-\d+)$")
_CATEGORY = re.compile(r"^/shop/category/(?P<slug>(?:[^/]*-)?\d+)(?:/page/(?P<page>\d+))?$")
_ALL = re.compile(r"^/shop(?:/page/(?P<page>\d+))?$")


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "all" | "search"
    path: str  # the site path to request, without query
    query: str = ""
    page: int = 1
    notes: tuple[str, ...] = ()


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path.rstrip("/") or "/"
    query = " ".join((qs.get("search") or [""])[0].split())
    ignored = sorted(k for k in qs if k not in ("search", "category"))
    notes = ()
    if ignored:
        notes = (f"The URL's {', '.join(ignored)} parameter{'s' if len(ignored) > 1 else ''} (sort, filter or page "
                 f"size) {'are' if len(ignored) > 1 else 'is'} not applied.",)
    if found := _CATEGORY.match(path):
        return Target("category", path, query, int(found["page"] or 1), notes)
    if found := _ALL.match(path):
        page = int(found["page"] or 1)
        category = " ".join((qs.get("category") or [""])[0].split())
        if category.isdecimal():
            # /shop?category=N: the shop's own category route is /shop/category/N (the query is not sent)
            cat_path = f"/shop/category/{category}" + (f"/page/{page}" if page > 1 else "")
            note = f"The URL's category={category} was read as the category page {cat_path}."
            return Target("category", cat_path, query, page, notes + (note,))
        if category:
            notes += (f"The URL's category={category!r} is not a category id and is not applied; this is the whole shop.",)
        return Target("search" if query else "all", path, query, page, notes)
    if found := _PRODUCT.match(path):
        return Target("product", path)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


def _text(node) -> str:
    return " ".join(node.get_text(" ").split()) if node is not None else ""


def _money(value) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _fmt(value: float | None) -> str | None:
    return None if value is None else f"${value:.2f}"


def _title(soup) -> str:
    title = _text(soup.find("title"))
    return re.sub(r"\s*\|\s*Pusateri.s\s*$", "", html_lib.unescape(title)).strip()


# ---------------------------------------------------------------- product


def describe_barcode(raw: str) -> tuple[str | None, str]:
    """(UPC or None, how the barcode line reads).

    The shop's barcode field is usually the GTIN with its check digit dropped and leading zeros kept: eleven
    digits are a UPC-A stem and twelve an EAN-13 stem, completed by ``site_code``. A twelve-digit code that
    already passes the UPC-A check may be a full UPC-A, so it is kept but called unconfirmed. PLUs and
    store-assigned (2...) codes are never a UPC."""
    code = re.sub(r"[\s-]+", "", raw)
    if len(code) == 12 and code.isdecimal() and check_digit(code[:-1]) == int(code[-1]) \
            and not code.startswith(("3", "80", "81", "82", "83")):
        judged = site_code(code)
        if judged.upc is None:
            return None, f"{raw} ({judged.note})"
        # a 12-digit stem passes the UPC-A check by chance about 1 time in 10: kept, but not called confirmed
        return judged.upc, (f"{raw} (passes the UPC-A check, but the shop usually drops check digits, so it may be "
                            f"the stem of EAN-13 {complete_stem(code)[0]}; unconfirmed)")
    judged = site_code(code, stems=True)
    return judged.upc, f"{raw} ({judged.note})" if judged.note else raw


_GRAMS = {"lb": 453.59237, "lbs": 453.59237, "kg": 1000.0, "g": 1.0}
_WEIGHT = re.compile(r"(\d+(?:\.\d+)?)\s*(lbs?|kg|g)\b", re.I)


def by_weight(price: float, base: float | None, base_unit: str, name: str
              ) -> tuple[str, tuple[float, str] | None] | None:
    """(the weight unit the price is for, (the piece's estimated price, its weight as named) or None), or None
    for an item sold each.

    A weighed item's base unit is a weight ("LB") and its base unit price is the price itself: the shop's
    price is per that unit ("$40.99 ($40.99 / LB · $9.04 / 100 g)" for a 0.45 lb cheese). A packaged item
    priced each carries "EACH", or a base price that differs from its price."""
    found = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*)?(lbs?|kg|g)", base_unit.strip(), re.I)
    if found is None or base is None or abs(base - price) > 0.005:
        return None
    unit = f"{found[1]} {found[2].lower()}" if found[1] else found[2].lower().rstrip("s")
    unit_grams = float(found[1] or 1) * _GRAMS[found[2].lower()]
    named = _WEIGHT.findall(name)
    if not named:
        return unit, None
    figure, name_unit = named[-1]
    grams = float(figure) * _GRAMS[name_unit.lower()]
    return unit, (price * grams / unit_grams, f"{figure} {name_unit.lower().rstrip('s')}")


def render_product_page(page_html: str, slug: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    root = soup.select_one("#product_detail")
    name = _text(root.select_one("h1[itemprop=name]")) if root is not None else ""
    if root is None or not name:
        raise SourceError(
            f"Pusateri's page for {slug!r} has no product block (#product_detail with a title); the layout may have "
            "changed, so nothing is rendered rather than a blank product"
        )
    description = ""
    for block in root.select("#product_details > div.oe_structure"):
        if str(block.get("placeholder", "")).startswith("A detailed") and _text(block):
            description = "\n".join(_text(p) for p in (block.find_all("p") or [block]) if _text(p))
            break
    price = _money(_text(root.select_one("[itemprop=offers] span[itemprop=price]")))
    list_price = _money(_text(root.select_one("[itemprop=offers] [itemprop=listPrice] .oe_currency_value")))
    units = []
    base = _money(_text(root.select_one(".o_base_unit_price .oe_currency_value")))
    base_unit = _text(root.select_one(".oe_custom_base_unit"))
    if base:  # the site's JS shows a figure only when it is above 0
        units.append(f"{_fmt(base)} / {base_unit or 'unit'}")
    per_100g = _money(_text(root.select_one(".pus-weight-reference .oe_currency_value")))
    if per_100g:
        units.append(f"{_fmt(per_100g)} / 100 g")
    notes: list[str] = []
    if not price:
        notes.append("The shop shows no price for this item and asks the customer to contact the store to order it.")
    shown, was = _fmt(price) if price else None, _fmt(list_price) if price and list_price and list_price > price else None
    if price and (weighed := by_weight(price, base, base_unit, name)) is not None:
        unit, piece = weighed
        shown, was = f"{shown} / {unit}", was and f"{was} / {unit}"
        if piece is not None:
            shown += f", about {_fmt(piece[0])} for {piece[1]}"
            notes.append(f"Sold by weight: the shop's price is per {unit}; the piece's price is estimated from the "
                         f"{piece[1]} in its name.")
        else:
            notes.append(f"Sold by weight: the shop's price is per {unit}; the name gives no weight, so the price "
                         "of a piece is not known.")
    offer = Offer(
        price=shown, was_price=was,
        unit_price="; ".join(units) if price and units else None, store=STORE, notes=notes,
    )
    fields: dict[str, str] = {}
    for label in root.select("p.text-muted > b"):
        value = label.find_next_sibling("span")
        key = _text(label).rstrip(": ").strip()
        if key and value is not None:
            fields[key.lower()] = _text(value)
    upc = None
    details: dict[str, str] = {}
    if fields.get("barcode"):
        upc, shown = describe_barcode(fields["barcode"])
        if upc is None or shown != upc:
            details["Barcode field"] = shown
    else:
        details["Barcode field"] = "the shop gives none for this item"
    tracking = {}
    try:
        tracking = json.loads(str(root.get("data-product-tracking-info") or "{}"))
    except ValueError:
        pass
    if tracking.get("item_category"):
        details["Category"] = html_lib.unescape(str(tracking["item_category"]))
    tags = [_text(t) for t in root.select(".o_product_tags .small") if _text(t)]
    if tags:
        details["Fulfilment"] = ", ".join(tags)
    return render_product(
        None, url=url, name=name, upc=upc, ingredients=fields.get("ingredients") or None, offer=offer,
        description=description or None, details=details, source="Pusateri's",
    )


# ---------------------------------------------------------------- listings


def parse_rows(soup) -> list[ListingRow]:
    rows = []
    for card in soup.select(".oe_product"):
        link = card.select_one("a[itemprop=name]") or card.select_one(".o_wsale_products_item_title a")
        if link is None or not link.get("href"):
            continue
        name = html_lib.unescape(str(link.get("content") or _text(link))).strip()
        path = urlsplit(str(link["href"])).path
        notes = []
        ribbon = _text(card.select_one(".o_ribbon"))
        if ribbon:
            notes.append(f"ribbon: {ribbon}")
        rows.append(ListingRow(
            name=name or "-", url=ORIGIN + path, price=_fmt(_money(_text(card.select_one("span[itemprop=price]")))),
            notes=notes,
        ))
    return rows


def parse_pager(soup) -> tuple[int | None, str | None]:
    """(highlighted page, the site's own link to the next page)."""
    pager = soup.select_one(".products_pager")
    if pager is None:
        return None, None
    active = pager.select_one("li.page-item.active")
    current = int(_text(active)) if active is not None and _text(active).isdecimal() else None
    arrow = pager.find("span", attrs={"aria-label": "Next"})
    item = arrow.find_parent("li") if arrow is not None else None
    link = item.find("a", href=True) if item is not None and "disabled" not in (item.get("class") or []) else None
    return current, urljoin(ORIGIN + "/", str(link["href"])) if link is not None else None


def render_listing_page(page_html: str, target: Target) -> dict:
    soup = BeautifulSoup(page_html, "lxml")
    rows = parse_rows(soup)
    current, next_url = parse_pager(soup)
    no_results = "No results" in _text(soup.select_one("h3"))
    if not rows and not no_results:
        return {"error": "Pusateri's listing page has no product cards and no 'No results' message; "
                         "the layout may have changed, so nothing is rendered rather than an empty list"}
    if current is None and target.page > 1:
        # One page has no pager, and the shop still clamps: these would be page 1's rows under page N.
        return {"error": f"Pusateri's has no page {target.page} here: the listing has a single page "
                         f"({len(rows)} products), which the shop serves for any page number"}
    if current is not None and current != target.page:
        return {"error": f"Pusateri's has no page {target.page} here: it clamps the request to its last page, "
                         f"page {current} ({(current - 1) * PAGE_SIZE + len(rows)} products)"}
    notes = [
        f"{PAGE_SIZE} rows per page (the shop's own grid). The shop gives no result count, so the total is known "
        "only on the last page. The listing shows no barcode (open a row for it).",
        *target.notes,
    ]
    if rows:  # the card carries no unit block or marker (2026-12-09: the per-lb cheese's card is a packaged item's)
        notes.insert(1, "The grid shows one price per item and not its unit: an item sold by weight shows its "
                        "price per lb here, not the price of a piece (open the row: its page names the unit).")
    if target.query:
        notes.append("The shop's own search runs over names, descriptions and item codes.")
    if not rows:
        notes.append("Pusateri's catalogue holds nothing matching this query.")
    total = None
    if next_url is None:
        total = (target.page - 1) * PAGE_SIZE + len(rows)
    name = html_lib.unescape(_text(soup.find("h1"))) or _title(soup)
    if target.kind == "search":
        title, kind = f"Pusateri's search: {target.query}", "search"
    elif target.kind == "category":
        # a search inside a category is a search: it ranks like one
        title = f"Pusateri's category: {name or target.path}" + (f" (search: {target.query})" if target.query else "")
        kind = "search" if target.query else "category"
    else:
        title, kind = "Pusateri's online shop: all products", "category"
    listing = Listing(
        title=title, kind=kind, source="Pusateri's (Odoo website_sale shop, www.pusateris.com)", store=STORE,
        rows=rows, total=total, page=target.page, page_size=PAGE_SIZE, next_url=next_url, notes=notes,
        query=target.query or None,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


def _request_url(target: Target) -> str:
    return ORIGIN + quote(target.path, safe="/-_.~%") + (f"?search={quote(target.query)}" if target.query else "")


_PAGE_ID = re.compile(r"(\d+)$")


def _page_id(target: Target) -> str | None:
    """The id a product or category path ends in ("sushi-2213" and "2213" are one category)."""
    path = re.sub(r"/page/\d+$", "", target.path)
    found = _PAGE_ID.search(path)
    return found.group(1) if found and target.kind in ("product", "category") else None


async def _get(target: Target, request_url: str, *, deadline: float, browser_solver):
    """GET following the shop's redirects only to the same page under its own slug (/shop/category/2213 ->
    /shop/category/sushi-2213). One anywhere else is an error naming it: /shop/category/2218 answered 302 to the
    home page (2026-12-10), whose missing cards read as a changed layout."""
    url = request_url
    for _ in range(4):
        resp = await transport.request("GET", url, deadline=deadline, browser_solver=browser_solver,
                                       where="Pusateri's shop")
        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp
        location = next((v for k, v in (resp.headers or {}).items() if k.lower() == "location"), "") or ""
        moved = parse_url(urljoin(url, location))
        if moved is None or moved.kind != target.kind or _page_id(moved) != _page_id(target):
            where = " (its home page)" if urlsplit(urljoin(url, location)).path in ("", "/") else ""
            raise SourceError(
                f"Pusateri's redirected {urlsplit(request_url).path} to {location or 'another page'}{where} "
                f"(HTTP {resp.status_code}): it is not this {target.kind}, so there is no such {target.kind}; "
                "nothing was read")
        url = _request_url(moved)
    raise SourceError(f"Pusateri's redirected {request_url} more than three times; nothing was read")


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    request_url = _request_url(target)
    try:
        resp = await _get(target, request_url, deadline=deadline, browser_solver=browser_solver)
        if resp.status_code == 404:
            what = {"product": "product", "category": "category"}.get(target.kind, "page")
            return {"error": f"Pusateri's has no {what} at {request_url} (HTTP 404)"}
        if resp.status_code >= 400:
            return {"error": f"Pusateri's answered HTTP {resp.status_code} for {request_url}"}
        if target.kind == "product":
            return {"content": render_product_page(resp.text or "", target.path.rsplit("/", 1)[-1], request_url)}
        return render_listing_page(resp.text or "", target)
    except SourceError as exc:
        log(f"pusateris {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("pusateris", frozenset(HOSTS), matches, handle))
