"""The Metro family: Metro (www.metro.ca), Food Basics (www.foodbasics.ca) and Super C (www.superc.ca).

One Hybris-based storefront serves all three, and its pages are server-rendered: every product, aisle
and search page carries its data in the HTML. Measured 2026-12-07 with plain wafer, no browser.

- **Product** ``<prefix>/aisles/<aisle path>/p/<code>``: schema.org microdata plus the page's own
  markup give name, brand, size, price (regular and sale), the product number (the UPC-A, or for
  produce its PLU; also the ``p/`` code), a description, "My Health My Choices" tags, ingredients as
  text and the photos.
  **Nutrition Facts are not text anywhere on the page.**
- **Aisle** ``<prefix>/aisles/<aisle path>[-page-N]`` and **search** ``<prefix>/search[-page-N]?filter=<q>``:
  one HTML page of product tiles (42 per page on an aisle) with the site's own count and pager. The
  pager's own hrefs are the next-page URLs. A search ranks rather than filters, and a page can carry
  sponsored tiles (``sponsoredTile``) beyond the count.

URL prefixes: Metro ``/en/online-grocery``, Food Basics none, Super C ``/en``. The French pages
(Metro ``/epicerie-en-ligne``, Food Basics ``/fr/``, Super C ``/allees``, ``/recherche``) are not read.

Traps, each of which renders something plausible:

- **Cloudflare rate limit.** metro.ca answers about 8-10 requests inside ~60-100 s with a 429 managed
  challenge, so the hosts are paced at 24 s. That exceeds ``fetch``'s default 10 s timeout: a second
  consecutive fetch fails at once saying so (raise the timeout), never sleeps into a bare "timed out".
  A 429 wafer flags as that challenge goes to the browser solver first; a plain 429 or a challenge left unsolved
  holds the host for 5 minutes. Food Basics and Super C share the pace
  (their own limits are untested).
- **The store.** With none selected the site picks one from the visitor's IP. Each session first
  selects the banner's fixed store with the site's own picker (``POST /stores/my-store/<id>``, what its
  "Confirm my shopping store" button sends): one the site's ``/stores?latitude=&longitude=`` lookup
  returns in the chain's head-office city (see ``BANNERS``). Prices are the store the page's footer names
  ("Your favorite store", ``/find-a-grocery/<id>``); a page priced for any other store says so.
- **A store with no online shelf answers every aisle with 0 products and every search with none**
  (Super C 98, 2026-12-10), and the page says nothing else about it. An aisle with 0 products is an error
  naming the store, and so is an empty search from a store other than the one selected (checked to list
  products), where no match cannot be told from no shelf.
- **An unknown aisle is a 404 page that still draws product tiles**, and an unknown search is a 200
  with ``emptyResults`` and no grid: status first, then the grid, never the tiles alone.
"""

from __future__ import annotations

import html as html_lib
import re
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from ... import ratelimit
from .._base import SourceError, log
from ..label import allergen_statement
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import site_code
from ._http import Transport

PAGE_INTERVAL = 24.0  # Cloudflare 429s metro.ca after ~8-10 requests in ~60-100 s; 18 s is the floor
HOLD_SECONDS = 300.0  # a 429 or an unsolved challenge: several minutes before asking again
MAX_PAGE_SIZE = 6 * 1024 * 1024  # an aisle page runs to ~0.7 MB


def _limiter() -> ratelimit.DomainRateLimiter:
    return ratelimit.DomainRateLimiter(min_interval=PAGE_INTERVAL, jitter=(0.0, 1.0))


@dataclass
class Banner:
    key: str
    label: str
    host: str
    prefix: str  # the English pages' path prefix
    french: tuple[str, ...]  # path prefixes of the French pages
    store_id: str  # the store selected on every session (see the module docstring)
    store_name: str
    limiter: ratelimit.DomainRateLimiter = field(default_factory=_limiter, repr=False)
    # The store selection rides on its own limiter, so a session's first page follows it at once (two requests,
    # once a session) instead of a full interval later; the page limiter's hold still stops it.
    picker_limiter: ratelimit.DomainRateLimiter = field(default_factory=_limiter, repr=False)
    transport: Transport = field(init=False, repr=False)
    picker: Transport = field(init=False, repr=False)
    selected: set = field(default_factory=set, repr=False)  # solver keys whose session has the store selected

    def __post_init__(self) -> None:
        self.transport = Transport(self.where, self.limiter, timeout=30, max_size=MAX_PAGE_SIZE,
                                   on_close=self.selected.clear)
        # Same limits as the page transport: whichever builds a session first, the page is read on it.
        self.picker = Transport(self.where, self.picker_limiter, timeout=30, max_size=MAX_PAGE_SIZE)
        self.picker.sessions = self.transport.sessions  # one cookie jar: the selection is the session's
        self.picker.solver_until = self.transport.solver_until

    @property
    def origin(self) -> str:
        return f"https://{self.host}"

    @property
    def where(self) -> str:
        return f"{self.host.removeprefix('www.')} (Cloudflare rate limit)"

    def reset(self, limiter: ratelimit.DomainRateLimiter | None = None) -> None:
        """Drop the sessions; a fresh limiter (the shipped pace unless one is given) clears any hold."""
        self.limiter = limiter or _limiter()
        self.picker_limiter = ratelimit.DomainRateLimiter(min_interval=self.limiter.min_interval, jitter=(0.0, 0.0))
        self.transport.reset(self.limiter)
        self.picker.reset(self.picker_limiter)
        self.selected.clear()


# The store each banner's own lookup (GET /stores?latitude=&longitude=) returned for the chain's head office: Metro
# Inc. (Montreal) for Metro, Metro Ontario (Toronto, Etobicoke) for Food Basics (2026-12-09). Super C's store there
# (98, Riviere-des-Prairies) has no online shelf, so Super C's is the lookup's store for a point in Pointe-aux-Trembles,
# the head office's own borough, checked to list products (82 in Family Cereals, 2026-12-10).
BANNERS: dict[str, Banner] = {
    b.host: b
    for b in (
        Banner("metro", "Metro", "www.metro.ca", "/en/online-grocery", ("/epicerie-en-ligne",),
               "131", "Metro Plus De La Rousselière, Montréal QC"),
        Banner("foodbasics", "Food Basics", "www.foodbasics.ca", "", ("/fr/", "/fr"),
               "100928", "Food Basics - Etobicoke, Toronto ON"),
        Banner("superc", "Super C", "www.superc.ca", "/en", ("/allees", "/recherche", "/epicerie"),
               "634", "Super C - Pointe-aux-Trembles, Montréal QC"),
    )
}
_BY_HOST = {h: b for b in BANNERS.values() for h in (b.host, b.host.removeprefix("www."))}

# A product number is the UPC-A, or for produce its PLU ("/p/4011", 2026-12-10): any digits are a product.
_PRODUCT = re.compile(r"^/aisles/(?P<aisles>.+)/p/(?P<code>\d{1,14})/?$")
_AISLE = re.compile(r"^/aisles/(?P<aisles>.+?)(?:-page-(?P<page>\d+))?/?$")
_SEARCH = re.compile(r"^/search(?:-page-(?P<page>\d+))?/?$")


@dataclass(frozen=True)
class Target:
    banner: Banner
    kind: str  # "product" | "category" | "search" | "french" | "aisle_index" | "bad_search"
    url: str
    code: str | None = None
    aisles: str | None = None
    page: int = 1
    query: str | None = None  # a search's own text, None for a facet filter
    filter: str | None = None
    problem: str | None = None


def parse_url(url: str) -> Target | None:
    """The page type of a Metro-family URL, or None for anything this module does not serve."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    banner = _BY_HOST.get((parts.hostname or "").lower())
    if banner is None:
        return None
    path = unquote(parts.path or "/")
    if any(path == f.rstrip("/") or path.startswith(f.rstrip("/") + "/") for f in banner.french):
        return Target(banner, "french", url)
    if banner.prefix:
        if path != banner.prefix and not path.startswith(banner.prefix + "/"):
            return None
        path = path[len(banner.prefix):] or "/"
    if m := _PRODUCT.match(path):
        return Target(banner, "product", url, code=m["code"], aisles=m["aisles"])
    if path.rstrip("/") == "/aisles":
        return Target(banner, "aisle_index", url)
    if m := _SEARCH.match(path):
        page = int(m["page"] or 1)
        filt = (parse_qs(parts.query, keep_blank_values=True).get("filter") or [""])[0].strip()
        if not filt:
            return Target(banner, "bad_search", url, page=page,
                          problem="the search URL has no filter= text; the site draws an empty page for it")
        query = None if filt.startswith(":") or ":relevance:" in filt else filt
        return Target(banner, "search", url, page=page, query=query, filter=filt)
    if m := _AISLE.match(path):
        return Target(banner, "category", url, aisles=m["aisles"], page=int(m["page"] or 1))
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- parsing helpers


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def _clean(text: str | None) -> str | None:
    value = re.sub(r"[\s\xa0]+", " ", html_lib.unescape(text or "")).replace("&nbsp;", " ").strip()
    return value or None


def _text(node: Tag | None) -> str | None:
    return _clean(node.get_text(" ", strip=True)) if node is not None else None


def _joined(node: Tag | None) -> str | None:
    """Text with the site's own spacing ("$0.96 /100" + "g" is "$0.96 /100g")."""
    return _clean(node.get_text("", strip=False)) if node is not None else None


def _price_text(block: Tag | None, selector: str) -> str | None:
    """The price as the site writes it: "$5.49 ea." or a multi-buy "2 / $9.00"."""
    node = block.select_one(selector) if block is not None else None
    if node is None:
        return None
    amount = " ".join(t for t in (_text(s) for s in node.select(".price-update")) if t)
    if not amount:
        amount = _text(node.select_one("span:not(.invisible-text)")) or ""
    if "$" not in amount:
        return None
    # Every unit the site writes after the amount: "ea.", or "avg. ea." for a produce item priced per average piece.
    unit = " ".join(t for t in (_text(a) for a in node.select("abbr")) if t)
    return f"{amount} {unit}" if unit else amount


def _was_text(block: Tag | None) -> str | None:
    """The regular price, whole: "$8.99 ea."."""
    node = block.select_one(".pricing__before-price") if block is not None else None
    if node is None:
        return None
    for hidden in node.select(".invisible-text"):
        hidden.extract()
    amount = _text(node)
    return amount if amount and "$" in amount else None


_ALONE = re.compile(r"^or\s+(\$.*)$")


def _secondary(block: Tag | None) -> tuple[list[str], str | None]:
    """(unit prices, one unit's price) from the secondary price block. Beside a multi-buy the site writes one unit's
    price there too ("or $6.99 ea.", then "$1.29 /100g"); per kg and per lb are separate entries."""
    node = block.select_one(".pricing__secondary-price") if block is not None else None
    if node is None:
        return [], None
    parts = [_joined(span) for span in node.find_all("span", recursive=False)] or [_joined(node)]
    alone = next((m[1] for p in parts if p and (m := _ALONE.match(p))), None)
    return [p for p in parts if p and not _ALONE.match(p)], alone


_GROUP = re.compile(r"^\d+\s*/\s*\$")  # "2 / $9.00": a price for several


def _prices(block: Tag | None, until: str | None = None) -> tuple[str | None, str | None, str | None, list[str]]:
    """(price, was, unit price, notes) of one item, from its price block and its sale's end ("On sale until ...").

    Price is one unit's, as on every other site. A multi-buy ("2 / $9.00": two price spans in the sale price) is a note:
    its per-item figure is ``data-main-price``, one unit's own price is the "or $6.99 ea." the site prints beside it, and
    the site's unit price there is at the multi-buy rate ($1.29 /100g is $4.50 for 350 g; every multi-buy read on
    2026-12-10), so it goes in the note too, never beside one unit's price."""
    price = _price_text(block, ".pricing__sale-price")
    was = _was_text(block)
    units, alone = _secondary(block)
    unit = ", ".join(units) or None
    sale = block.select_one(".pricing__sale-price") if block is not None else None
    if sale is None or len(sale.select(".price-update")) < 2:
        return price, was, unit, [until] if until else []
    holder = sale.find_parent(attrs={"data-main-price": True})
    each = _clean(holder.get("data-main-price")) if holder else None
    bits = [f"${each} each"] if each else []
    if unit:
        bits.append(f"the site's unit price at that rate is {unit}")
    if was and _GROUP.match(was):  # a regular price for several belongs to the multi-buy, not to one unit
        bits.append(f"regularly {was}")
        was = None
    note = f"Multi-buy: {price}" + (f" ({'; '.join(bits)})" if bits else "")
    if until:
        note += f", {until[:1].lower()}{until[1:]}"
    if alone is None:
        note += "; the site gives no price for one alone"
    return alone, was, None, [note]


def _average_weight(block: Tag | None) -> str | None:
    """ "priced for an average 190 g" for a produce item priced per piece ("(190 g avg.)")."""
    node = block.select_one(".pricing__unit-value") if block is not None else None
    text = (_text(node) or "").strip("() ")
    weight = re.sub(r"\s*avg\.?\s*$", "", text).strip()
    return f"priced for an average {weight}" if weight else None


def _points(node: Tag) -> str | None:
    points = _text(node.select_one(".promo-points"))
    return f"{points} Moi points with this price" if points else None


def footer_store(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    """(name, id) of the store the page is priced for: its footer's "Your favorite store"."""
    block = soup.select_one(".list-info__store")
    if block is None:
        return None, None
    paragraphs = block.find_all("p")
    name = _text(paragraphs[0]) if paragraphs else None
    link = block.find("a", href=re.compile(r"/find-a-grocery/(\d+)"))
    store_id = re.search(r"/find-a-grocery/(\d+)", link["href"]) if link else None
    return name, (store_id[1] if store_id else None)


def store_of(soup: BeautifulSoup, banner: Banner) -> str | None:
    """The store line: the footer's store, said to be the one fetchaller selects only when its id is."""
    name, store_id = footer_store(soup)
    if not name:
        return None
    if store_id == banner.store_id:
        return f"{name} (store {store_id}), the store fetchaller selects for {banner.label}"
    if store_id:
        return (f"{name} (store {store_id}); {banner.label} priced this page for that store, not the one "
                f"fetchaller selects ({banner.store_name}, store {banner.store_id})")
    return name


def _empty_error(soup: BeautifulSoup, target: Target) -> str | None:
    """The error for a listing with no product rows (see the module docstring), or None where an empty answer is the
    site's real one: a search from the selected store, or from a page that names no store."""
    banner = target.banner
    name, store_id = footer_store(soup)
    other = store_id is not None and store_id != banner.store_id
    if target.kind == "search" and not other:
        return None
    at = (f"{name or 'a store'} (store {store_id})" if store_id
          else "the store the site priced the page for (it names none)")
    if other:
        at += f", not the store fetchaller selects ({banner.store_name}, store {banner.store_id})"
    if target.kind == "search":
        return (f"{banner.label} found no products for {target.filter!r} at {at}: an empty search there cannot be "
                f"told from a store with no online shelf, so nothing was read ({target.url})")
    return (f"{banner.label} lists 0 products in this aisle at {at}: it sells none of them online there (a store "
            f"with no online shelf answers every aisle this way), so nothing was read ({target.url})")


def _barcode(code: str | None) -> tuple[str | None, str | None]:
    """(UPC, note): the product number is the UPC-A unless it is a PLU, a store's own code or fails its check."""
    found = site_code(code)
    return found.upc, found.note


def _absolute(banner: Banner, href: str | None) -> str | None:
    return urljoin(banner.origin + "/", html_lib.unescape(href)) if href else None


# ---------------------------------------------------------------- listing


def tile_row(tile: Tag, banner: Banner) -> ListingRow:
    code = tile.get("data-product-code")
    upc, note = _barcode(code)
    name = _text(tile.select_one(".head__title")) or _clean(tile.get("data-product-name")) or "-"
    brand = _text(tile.select_one(".head__brand")) or _clean(tile.get("data-product-brand"))
    link = tile.select_one("a.product-details-link")
    pricing = tile.select_one(".content__pricing")
    price, was, unit, price_notes = _prices(pricing)
    notes: list[str] = [note] if note else []
    notes += price_notes
    if weight := _average_weight(pricing):
        notes.append(weight)
    if pts := _points(tile):
        notes.append(pts)
    if tile.select_one(".show-variety"):
        notes.append("the site offers other varieties of this item")
    classes = tile.get("class") or []
    return ListingRow(
        name=name,
        url=_absolute(banner, link.get("href") if link else None),
        price=price,
        was_price=was,
        unit_price=unit,
        size=_text(tile.select_one(".head__unit-details")),
        brand=brand,
        upc=upc,
        sponsored="sponsoredTile" in classes or tile.select_one(".head__sponsored") is not None,
        notes=notes,
    )


def _page_number(soup: BeautifulSoup, target: Target) -> int:
    current = soup.select_one("a.ppn--element.current")
    digits = re.sub(r"\D", "", _text(current) or "")
    return int(digits) if digits else target.page


def parse_listing(html: str, target: Target) -> dict:
    banner = target.banner
    soup = _soup(html)
    store = store_of(soup, banner)
    grid = soup.select_one(".products-search--grid")
    empty = re.search(r"var\s+emptyResults\s*=\s*true", html) is not None
    word = target.query
    if grid is None:
        if target.kind == "search" and empty and soup.select_one(".product-not-found"):
            if error := _empty_error(soup, target):
                return {"error": error}
            listing = Listing(
                title=f"{banner.label} search: {target.filter}", kind="search",
                source=f"{banner.label} ({banner.host} search page HTML)", store=store, rows=[], total=0,
                page=target.page, notes=[f"{banner.label} reports no results for this search."], query=word,
                query_every=True,
            )
            return {"content": render_listing(listing)}
        what = "an aisle index or an empty aisle" if target.kind == "category" else "no product grid"
        return {"error": f"{banner.label} answered {target.url} without a product grid ({what}); nothing was read. "
                         "Give a product aisle URL (one that ends in a sub-aisle) or a search"}
    raw_total = grid.get("data-total-results")
    total = int(raw_total) if isinstance(raw_total, str) and raw_total.isdecimal() else None
    tiles = [t for t in grid.select("div.default-product-tile") if t.get("data-product-code")]
    if not tiles:
        if total == 0 or empty:
            note = f"{banner.label} reports no products here."
            rows: list[ListingRow] = []
        else:
            return {"error": f"{banner.label} counts {total if total is not None else '?'} results but "
                             f"{target.url} drew no product tiles; nothing was read"}
    else:
        rows = [tile_row(t, banner) for t in tiles]
        note = ""
    page = _page_number(soup, target)
    nxt = soup.select_one('a.ppn--element[aria-label="go to next page"]')
    next_url = _absolute(banner, nxt.get("href")) if nxt else None
    organic = sum(1 for r in rows if not r.sponsored)
    if organic == 0 and (not total or not rows) and (error := _empty_error(soup, target)):
        return {"error": error}
    price_for = store or f"the store {banner.label} priced it for (it names none on this page)"
    notes = [
        f"Prices are for {price_for}.",
        "Price is the sale price when the site shows a regular price too (Was).",
    ]
    if any(n.startswith("Multi-buy:") for r in rows for n in r.notes):
        notes.append("Price is one unit's; a multi-buy is in its row's notes, with the site's unit price, which is at "
                     "the multi-buy rate.")
    if note:
        notes.append(note)
    if target.kind == "search" and not word:
        notes.append(f"Filter {target.filter!r} is a facet filter, not a text search.")
    if any(r.sponsored for r in rows):
        notes.append("Sponsored tiles are paid placements the site adds beyond its count.")
    if total is not None and not next_url and page == 1 and organic != total:
        notes.append(f"The site counts {total} here but its page shows {organic} products.")
    first_row = None
    if page > 1 and not next_url and total is not None and total >= organic:
        first_row = total - organic + 1
    title = (f"{banner.label} search: {target.filter}" if target.kind == "search"
             else f"{banner.label} aisle: {_aisle_title(soup, target)}")
    listing = Listing(
        title=title,
        kind="search" if target.kind == "search" else "category",
        source=f"{banner.label} ({banner.host} page HTML; the site draws it server-side)",
        store=store,
        rows=rows,
        total=total,
        page=page,
        page_size=organic if next_url and organic else None,
        first_row=first_row,
        next_url=next_url,
        notes=notes,
        query=word if target.kind == "search" else None,
        query_every=True,  # the site ranks on every word: a row lacking one of them is marked
    )
    return {"content": render_listing(listing)}


def _aisle_title(soup: BeautifulSoup, target: Target) -> str:
    title = _text(soup.find("title")) or ""
    head = title.split("|")[0].strip()
    return f"{head} ({target.aisles})" if head else (target.aisles or "")


# ---------------------------------------------------------------- product


def parse_product(html: str, target: Target) -> dict:
    banner = target.banner
    soup = _soup(html)
    title_node = soup.select_one("h1.pi--title")
    # The schema.org block is left out of a page whose item is out of stock at the store (Super C, 2026-12-10); the
    # product number is then the page's own cart element's.
    micro = soup.select_one(".productListCode")
    cart = soup.select_one(".productPDP[data-product-code]")
    if title_node is None or (micro is None and cart is None):
        return {"error": f"{banner.label} answered {target.url} without a product record; nothing was read"}
    sku = _text(micro.select_one('[itemprop="sku"]')) if micro is not None else _clean(cart.get("data-product-code"))
    if sku and target.code and sku.lstrip("0") != target.code.lstrip("0"):
        return {"error": f"{banner.label} answered {target.url} with product {sku}, not {target.code}"}
    upc, note = _barcode(sku or target.code)
    name = _text(title_node)
    brand = _text(soup.select_one(".pi--brand"))
    size = _text(soup.select_one(".pi--weight"))
    store = store_of(soup, banner)
    prices = soup.select_one(".pi--prices")
    price, was, unit, notes = _prices(prices, _text(soup.select_one(".pricing__until-date")))
    if weight := _average_weight(prices):
        notes.append(weight)
    if pts := _points(soup.select_one(".pdpVisuals") or soup):
        notes.append(pts)
    offer = Offer(price=price, was_price=was, unit_price=unit,
                  store=store or f"not named by {banner.label}",
                  availability=_text(soup.select_one(".out-of-stock-text")), notes=notes)
    ingredients = _text(soup.select_one(".pdp-ingredients-list"))
    if micro is not None:
        description = _text(micro.select_one('[itemprop="description"]'))
    else:
        description = _text(soup.select_one(".pi--additional-info .accordion--text p:not(.pi--product-main-info__sku)"))
    tags = [_text(n) for n in soup.select(".spins-enabled-name") if _text(n) and n.find_parent("li")]
    tags = [t for t in tags if t != ingredients]
    crumbs = [_text(n) for n in soup.select(".b--list [itemprop='name']")]
    details: dict[str, str] = {}
    crumbs = [c for c in crumbs if c and c.casefold() != "aisles"]
    if crumbs:
        details["Aisle"] = " > ".join(crumbs)
    if tags:
        details["My Health My Choices"] = ", ".join(dict.fromkeys(tags))
    if note:
        details["Note"] = note
    images = list(dict.fromkeys(
        i["src"] for i in soup.select(".product-info img") if str(i.get("src", "")).startswith("https://product-images.")
    ))
    sections = {}
    if images:
        sections["Product photos"] = "\n".join(f"- {u}" for u in images)
    content = render_product(
        None, url=target.url, name=name, brand=brand, size=size, upc=upc, ingredients=ingredients,
        allergens=allergen_statement(ingredients, None),  # the page has no allergen field of its own
        offer=offer, description=description, details=details, extra_sections=sections,
        source=banner.label,
        # Only photos are known, not that one is the label: never "gives a label for this item".
        label_photo="a label, where the site shows one, is a product photo, which fetchaller does not read",
    )
    return {"content": content}


# ---------------------------------------------------------------- entry point


_FOOTER_STORE = re.compile(r'list-info__store.*?/find-a-grocery/(\d+)', re.S)


def _session_key(banner: Banner, browser_solver):
    """The session the transport will send the next request on (as ``Transport.request`` picks it)."""
    trusted = browser_solver is not None and banner.transport.solver_until.get(browser_solver, 0.0) > time.monotonic()
    return browser_solver if trusted else None


def _held(banner: Banner, exc: SourceError, held: bool) -> SourceError:
    text = str(exc)
    if not held and ("429" in text or "challenge" in text):
        banner.limiter.defer(HOLD_SECONDS)
        text += f". {banner.label} is held for {HOLD_SECONDS / 60:g} minutes"
    return SourceError(text)


async def _select_store(target: Target, *, deadline: float, browser_solver) -> None:
    """Select the banner's store on the session that will read the page, once a session, with the site's own
    picker. A refusal is the read's failure; any other answer leaves the footer check to say what was priced."""
    banner = target.banner
    key = _session_key(banner, browser_solver)
    if key in banner.selected or banner.limiter.remaining_backoff > 0:
        return  # selected already, or held: the page read reports the hold
    try:
        resp = await banner.picker.request(
            "POST", f"{banner.origin}/stores/my-store/{banner.store_id}", deadline=deadline,
            browser_solver=browser_solver, where=banner.where, body="userConfirmation=true&lang=en",
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                     "X-Requested-With": "XMLHttpRequest", "Accept": "*/*"},
            referer=target.url,
        )
    except SourceError as exc:
        raise _held(banner, exc, False) from None
    if resp.status_code >= 400:
        log(f"metro-family {banner.key}: selecting store {banner.store_id} answered HTTP {resp.status_code}")
        return
    banner.selected.add(_session_key(banner, browser_solver))


async def _read(target: Target, *, deadline: float, browser_solver) -> str:
    banner = target.banner
    held = banner.limiter.remaining_backoff > 0
    await _select_store(target, deadline=deadline, browser_solver=browser_solver)
    try:
        resp = await banner.transport.get(target.url, deadline=deadline, browser_solver=browser_solver,
                                          where=banner.where)
    except SourceError as exc:
        raise _held(banner, exc, held) from None
    footer = _FOOTER_STORE.search(resp.text or "")
    if footer and footer[1] != banner.store_id:
        # The session lost the selection (it expired, or a solver session read the page): select again next time.
        banner.selected.discard(_session_key(banner, browser_solver))
    status = resp.status_code
    if status == 404:
        what = {"product": "product", "search": "search page"}.get(target.kind, "aisle")
        raise SourceError(f"{banner.label} has no such {what}: HTTP 404 for {target.url}")
    if status >= 400:
        raise SourceError(f"{banner.label} answered HTTP {status} for {target.url}")
    return resp.text


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    banner = target.banner
    if target.kind == "french":
        return {"error": f"{banner.label}: French pages are not read; ask for the English page of {banner.host}"}
    if target.kind == "aisle_index":
        return {"error": f"{banner.label}: {url} is the list of aisles, not products; "
                         "ask for an aisle that ends in a sub-aisle, or a search (search?filter=<words>)"}
    if target.kind == "bad_search":
        return {"error": f"{banner.label}: {target.problem}"}
    deadline = time.monotonic() + timeout
    try:
        html = await _read(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"metro-family {banner.key} {target.kind}: {exc}")
        return {"error": str(exc)}
    return parse_product(html, target) if target.kind == "product" else parse_listing(html, target)



SITE = register(SiteHandler("metro", frozenset(_BY_HOST), matches, handle, cold_solve=True))
