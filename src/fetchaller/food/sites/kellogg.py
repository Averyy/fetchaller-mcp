"""WK Kellogg Co Canada (www.wkkellogg.ca): product, brand, brand-index and search pages of its cereal site.

wkkellogg.ca is an AEM Edge Delivery site; its HTML carries no product data at all. Measured 2026-12-07 with
plain wafer, no challenge. The page's own scripts (``scripts/fetch.js``, the ``product-listing-block`` and the
Yext search bundle) read three public Yext services with client keys shipped to every browser:

- **Product** ``/en/products/<slug>`` (``/fr/produits/<slug>``): the page is an empty template (HTTP 200, title
  "Product", no content) that its script fills from the Yext Content API ``products`` entity looked up by
  ``c_SEOName`` and ``c_locale``. fetchaller reads that entity, then the en-CA (fr-CA on French pages) label from the
  ``smartLabel`` entity by GTIN through ``food/kellogg.py``.
- **Brand** ``/en/our-foods/our-brands/<slug>`` (``/fr/nos-aliments/nos-marques/<slug>``): the page's
  ``<meta name="brand">`` is the ``c_consumerBrandIDs`` value its ``product-listing-block`` passes to the same
  ``products`` entity (``c_webVisibility__neq=HIDDEN``, sorted by ``c_webOrder``, limit 50). The page is read for that
  meta; the rows are the entity's.
- **Brand index** ``/en/our-foods/our-brands`` (``/fr/nos-aliments/nos-marques``): logo cards linking each brand page.
  The cards carry no names (logos only), so a brand's name is its URL slug.
- **Search** ``/en/search-results?q=<text>`` (``/fr/search-results``): Yext Search, experience ``wkkc_en_ca``
  (``wkkc_fr_ca``), vertical ``products``.

Traps, each of which fails by rendering something plausible:

- The site draws a product only when it has ``c_webProductName``, ``c_SEOName``, ``c_primaryImage``,
  ``c_consumerBrandIDs`` and is not ``Hidden``. Most of the 545 en_CA entities do not (internal, US-only), so a
  brand's ``count`` and a search's ``resultsCount`` include rows the site never draws. Those rows are dropped here
  as the site drops them, and the listing says how many.
- ``c_gTINs`` lists US and Canadian items alike: only ``targetMarket`` CA with no ``culledDate`` is a current
  Canadian item, and it is keyed on ``gTIN`` (``itemID`` is shifted by one entry on some products). A product the
  site still lists can have none (Special K Fruit & Yogurt): it is said so, with no label.
- One smartLabel record covers all of a product's pack sizes; the label is read from the first GTIN that has one
  (Kellogg's flags ``smartLabelComplete`` ``No`` for many, which are tried last).
- The site carries Kashi and Bear Naked beside Kellogg's: a product's brand is the ``brandName`` its GS1 items
  give (current Canadian ones first; GS1 writes the house brand ``KELLOGG``, ``KELLOGG'S`` or ``Kellogg's``), never
  the site's name. ``c_consumerBrandIDs`` are the site's brand lines (Froot Loops, Kashi GO), shown as such.
- ``/en/products`` and ``/fr/produits`` are empty templates (HTTP 200): reported, never rendered as an empty shelf.
- Search ranks over everything (``cereal`` matches all 551 entities) rather than filters; the listing marks rows
  lacking the query words.
- The Yext calls are cross-origin from the site's pages, so they carry the site's origin as Referer (all a browser
  sends cross-origin by default), never a previous API URL.
- ``offset`` (search) and ``pageToken`` (brand; Yext's content API has no offset) on a URL are fetchaller's own
  paging parameters (50 rows); the site pages client-side.

kellanova.ca (Pringles, Cheez-It, Pop-Tarts ...) carries no UPC and no label and is not served.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .. import kellogg as label_reader
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import render_product
from ..upc import parse_barcode
from ..words import visible
from . import _maker
from ._http import Transport

HOSTS = ("www.wkkellogg.ca", "wkkellogg.ca")
ORIGIN = "https://www.wkkellogg.ca"
PRODUCTS_API = "https://cdn.yextapis.com/v2/accounts/me/content/products"
SEARCH_API = "https://prod-cdn.us.yextapis.com/v2/accounts/me/search/vertical/query"
CONTENT_VERSION = "20250103"
SEARCH_VERSION = "20220511"
# Public keys shipped to every browser: scripts/fetch.js (content API) and the search-results bundle.
CONTENT_KEY = label_reader.YEXT_PUBLIC_API_KEY
SEARCH_KEY = "a2098ef417a2cb24d842ce5d72eaa506"
PAGE_SIZE = 50
MAX_LABEL_TRIES = 3
SOURCE = "WK Kellogg Co Canada (Yext content API behind www.wkkellogg.ca)"
HOUSE_BRAND = "Kellogg's"  # the site's own spelling of the brand GS1 writes KELLOGG, KELLOGG'S or Kellogg's
STORE = _maker.NO_STORE

page_limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
search_limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
page_transport = Transport("wkkellogg.ca", page_limiter, timeout=20)
api_transport = Transport("Kellogg's product API (Yext)", ratelimit.yext_limiter, timeout=20)
search_transport = Transport("Kellogg's search (Yext)", search_limiter, timeout=20)

_API_HEADERS = {"Accept": "application/json", "Origin": ORIGIN, "Referer": ORIGIN + "/"}

_LANGS = {
    "en": {"ycode": "en_CA", "label": "en-CA", "products": "/en/products", "brands": "/en/our-foods/our-brands",
           "search": "/en/search-results", "exp": "wkkc_en_ca"},
    "fr": {"ycode": "fr_CA", "label": "fr-CA", "products": "/fr/produits", "brands": "/fr/nos-aliments/nos-marques",
           "search": "/fr/search-results", "exp": "wkkc_fr_ca"},
}
_SLUG = r"[A-Za-z0-9_-]+"
_PRODUCT = re.compile(rf"^/(?P<lang>en)/products/(?P<slug>{_SLUG})$|^/(?P<lang2>fr)/produits/(?P<slug2>{_SLUG})$")
_BRAND = re.compile(
    rf"^/en/our-foods/our-brands/(?P<slug>{_SLUG})$|^/fr/nos-aliments/nos-marques/(?P<slug2>{_SLUG})$"
)


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "brand" | "brands" | "search" | "unserved"
    lang: str = "en"
    path: str = ""
    slug: str = ""
    query: str = ""
    offset: int = 0  # a search's row offset
    token: str = ""  # a brand list's Yext pageToken
    problem: str | None = None


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path.rstrip("/") or "/"
    offset_raw = (qs.get("offset") or ["0"])[0]
    offset = int(offset_raw) if offset_raw.isdecimal() else 0
    token = (qs.get("pageToken") or [""])[0]
    if token and not re.fullmatch(r"[A-Za-z0-9_=+/-]{1,200}", token):
        token = ""
    if found := _PRODUCT.match(path):
        lang = found["lang"] or found["lang2"]
        return Target("product", lang, path, found["slug"] or found["slug2"])
    if found := _BRAND.match(path):
        lang = "en" if path.startswith("/en/") else "fr"
        return Target("brand", lang, path, found["slug"] or found["slug2"], token=token)
    for lang, cfg in _LANGS.items():
        if path == cfg["brands"]:
            return Target("brands", lang, path)
        if path == cfg["products"]:
            return Target(
                "unserved", lang, path,
                problem=(
                    f"{ORIGIN}{path} is an empty template: the site draws no products there (HTTP 200, no content). "
                    f"Use a brand page ({ORIGIN}{cfg['brands']}/<brand>, brands listed at {ORIGIN}{cfg['brands']}) "
                    f"or a search ({ORIGIN}{cfg['search']}?q=<text>)"
                ),
            )
        if path == cfg["search"]:
            query = " ".join((qs.get("q") or [""])[0].split())
            vertical = (qs.get("verticalKey") or ["products"])[0] or "products"
            if vertical != "products":
                return Target(
                    "unserved", lang, path,
                    problem=(
                        f"wkkellogg.ca search vertical {vertical!r} (recipes, articles) is not read here; only "
                        "products are: add verticalKey=products or drop the parameter"
                    ),
                )
            if not query:
                return Target(
                    "unserved", lang, path,
                    problem=f"A wkkellogg.ca search needs a query: {ORIGIN}{path}?q=<text>",
                )
            return Target("search", lang, path, query=query, offset=offset)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- Yext


def _error_detail(data) -> str:
    meta = data.get("meta") if isinstance(data, dict) else None
    errors = meta.get("errors") if isinstance(meta, dict) else None
    if isinstance(errors, list) and errors:
        first = errors[0]
        message = first.get("message") if isinstance(first, dict) else first
        if isinstance(message, str) and message.strip():
            return f" ({' '.join(message.split())[:200]})"
    return ""


def _json(resp, where: str) -> dict:
    status = resp.status_code
    try:
        data = json.loads(resp.text or "")
    except ValueError:
        data = None
    detail = _error_detail(data)
    if status in (401, 403):
        raise SourceError(
            f"{where} refused the request (HTTP {status}{detail}). The public client key read from wkkellogg.ca's "
            "scripts may have rotated"
        )
    if status != 200:
        raise SourceError(f"{where} answered HTTP {status}{detail}")
    if not isinstance(data, dict):
        raise SourceError(f"{where} answered HTTP 200 with a body that is not a JSON object")
    if detail or (isinstance(data.get("meta"), dict) and data["meta"].get("errors")):
        raise SourceError(f"{where} returned an API error{detail}")
    if not isinstance(data.get("response"), dict):
        raise SourceError(f"{where} answered HTTP 200 without a response object")
    return data["response"]


def _count(value, where: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SourceError(f"{where} returned a malformed count")
    return value


async def _products(query: str, *, deadline: float, browser_solver, where: str) -> tuple[list[dict], int, str | None]:
    url = f"{PRODUCTS_API}?api_key={CONTENT_KEY}&v={CONTENT_VERSION}&{query}"
    resp = await api_transport.request(
        "GET", url, deadline=deadline, browser_solver=None, where=where, headers=_API_HEADERS
    )
    body = _json(resp, where)
    docs, count = body.get("docs"), _count(body.get("count"), where)
    if docs is None and count == 0:
        return [], 0, None  # Yext's real miss: {"docs": null, "count": 0}
    if docs is None and count and "pageToken=" in query:
        # A token past the last entry: Yext counts the entries and sends none (2026-12-10). The empty page is
        # render_listing's to refuse as a page past the end, never a malformed answer.
        return [], count, None
    if not isinstance(docs, list) or not all(isinstance(d, dict) for d in docs):
        raise SourceError(f"{where} answered HTTP 200 without a list of docs")
    if not docs and count:
        raise SourceError(f"{where} reported count {count} with no docs")
    token = body.get("nextPageToken")
    return docs, count if count is not None else len(docs), token if isinstance(token, str) and token else None


def displayed(doc: dict) -> bool:
    """The site's own test (product-listing-block, search card) for drawing a product."""
    return bool(
        doc.get("c_webProductName") and doc.get("c_SEOName") and doc.get("c_primaryImage")
        and doc.get("c_consumerBrandIDs") and str(doc.get("c_webVisibility") or "").lower() != "hidden"
    )


@dataclass(frozen=True)
class Gtin:
    gtin: str
    upc: str | None  # None: the catalogue's code is not a usable UPC (``note`` says why)
    size: str | None
    label_state: str | None
    note: str | None = None


def active_ca_gtins(doc: dict) -> list[Gtin]:
    """Current Canadian items: targetMarket CA, no culledDate, keyed on gTIN (never itemID)."""
    out: list[Gtin] = []
    seen: set[str] = set()
    for item in doc.get("c_gTINs") or []:
        if not isinstance(item, dict) or not isinstance(item.get("gTIN"), str):
            continue
        markets = item.get("targetMarket")
        markets = markets if isinstance(markets, list) else [markets]
        if "CA" not in [str(m).strip().upper() for m in markets] or item.get("culledDate"):
            continue
        raw = item["gTIN"].strip()
        if raw in seen:
            continue
        seen.add(raw)
        size = str(item.get("netContent") or item.get("netWeight") or "").strip() or None
        code = _maker.barcode(raw)
        out.append(Gtin(raw, code.upc, size, item.get("smartLabelComplete"), code.note))
    return out


_NOT_A_BRAND = {"retail"}  # the brandName on some culled items


def _brand_key(text: str) -> str:
    text = re.sub(r"[®™*]", "", text).replace("\u2019", "'").casefold()
    return " ".join(re.sub(r"'s\b", "", text).split())


def product_brand(doc: dict) -> str | None:
    """The brand the product's GS1 items name (``c_gTINs[].brandName``), current Canadian items first, spelled as
    the site spells it (the house brand, or a matching brand line: ``KASHI`` is "Kashi"). With no item naming one,
    the house brand when the product's name opens with it; else None."""
    items = [g for g in doc.get("c_gTINs") or [] if isinstance(g, dict)]
    current = {g.gtin for g in active_ca_gtins(doc)}
    for pool in ([g for g in items if str(g.get("gTIN") or "").strip() in current], items):
        names = [n.strip() for g in pool if isinstance(n := g.get("brandName"), str)]
        names = [n for n in names if _brand_key(n) not in ("", *_NOT_A_BRAND)]
        if not names:
            continue
        keys = [_brand_key(n) for n in names]
        key = max(dict.fromkeys(keys), key=keys.count)  # the most items' brand; the first on a tie
        if key == _brand_key(HOUSE_BRAND):
            return HOUSE_BRAND
        lines = [re.sub(r"[®™*]", "", b).strip() for b in doc.get("c_consumerBrandIDs") or [] if isinstance(b, str)]
        same = [n for n in names if _brand_key(n) == key]
        return next((b for b in lines if _brand_key(b) == key), None) or next(
            (n for n in same if not n.isupper()), same[0])
    name = re.sub(r"[®™*]", "", str(doc.get("c_webProductName") or doc.get("name") or "")).split()
    return HOUSE_BRAND if name and _brand_key(name[0]) == _brand_key(HOUSE_BRAND) else None


def _label_order(gtin: Gtin) -> int:
    state = (gtin.label_state or "").strip().lower()
    if gtin.upc is None:
        return 3
    if state.startswith("smartlabel") or state == "yes":
        return 0
    return 2 if state == "no" else 1


def _gtin_text(gtins: list[Gtin]) -> tuple[str | None, str | None]:
    sizes = [g.size for g in gtins if g.size]
    return (", ".join(dict.fromkeys(sizes)) or None), (", ".join(g.upc for g in gtins if g.upc) or None)


def _gtin_label(g: Gtin) -> str:
    """A pack size's code as the header names it: its UPC, or why the catalogue's code is none."""
    if g.upc:
        return f"UPC {g.upc}" + (f"; {g.note}" if g.note else "")
    return g.note or f"code {g.gtin}, not a usable UPC"


# ---------------------------------------------------------------- product


def _clean(value) -> str | None:
    """Text with its whitespace collapsed and the invisible format characters (U+200B) the catalogue leaves in
    some names dropped."""
    return visible(html_lib.unescape(str(value or ""))) or None


async def render_product_page(target: Target, *, deadline: float, browser_solver) -> dict:
    cfg = _LANGS[target.lang]
    url = ORIGIN + target.path
    docs, _, _ = await _products(
        f"c_SEOName={quote(target.slug)}&c_locale={cfg['ycode']}", deadline=deadline, browser_solver=browser_solver,
        where="Kellogg's product API (Yext)",
    )
    doc = next((d for d in docs if d.get("c_SEOName") == target.slug), None)
    if doc is None:
        return {"error": (
            f"wkkellogg.ca has no product {target.slug!r} ({cfg['ycode']}): its Yext catalogue answers none, and the "
            "site's own page for an unknown name is an empty template (HTTP 200) that this does not render"
        )}
    if str(doc.get("c_webVisibility") or "").lower() == "hidden" or not doc.get("id"):
        return {"error": f"wkkellogg.ca marks product {target.slug!r} hidden: the site draws no page for it"}
    name = _clean(doc.get("c_webProductName")) or _clean(doc.get("c_webProductFullName")) or _clean(doc.get("name"))
    gtins = active_ca_gtins(doc)
    size, upc = _gtin_text(gtins)
    brand = product_brand(doc)
    details: dict[str, str] = {"Sold here": _maker.NO_PRICE}
    if len(gtins) > 1:
        details["Pack sizes (current Canadian GTINs)"] = "; ".join(f"{g.size or '-'} ({_gtin_label(g)})" for g in gtins)
    elif gtins and gtins[0].note:
        details["Barcode field"] = gtins[0].note
        if gtins[0].upc is None:
            details["UPC"] = "none: the catalogue's code is not a usable UPC (see Barcode field)"
    brands = [b for b in doc.get("c_consumerBrandIDs") or [] if isinstance(b, str)]
    if brands:
        details["Brand lines"] = ", ".join(brands)
    if doc.get("c_primaryImage"):
        details["Image"] = str(doc["c_primaryImage"])
    record, unreadable, label_note = None, None, None
    if not gtins:
        label_note = ("The catalogue lists no current Canadian item for this product (no GTIN with targetMarket CA "
                      "and no culledDate): it is discontinued or sold elsewhere, and no label is published for it.")
    else:
        tried: list[str] = []
        problem: SourceError | None = None
        for gtin in sorted(gtins, key=_label_order)[:MAX_LABEL_TRIES]:
            if gtin.upc is None:
                continue
            try:
                record = await label_reader.find_record(
                    parse_barcode(gtin.gtin), deadline=deadline, locale=cfg["label"], brand=brand
                )
            except SourceError as exc:
                problem = exc
                break
            tried.append(gtin.upc)
            if record is not None:
                break
        if record is None and problem is not None:
            unreadable = f"it could not be fetched ({problem})"
        elif record is None:
            label_note = (f"Kellogg's smartLabel has no label for {', '.join(tried) or 'any current Canadian GTIN'} "
                          f"({len(gtins)} current Canadian item{'s' if len(gtins) != 1 else ''}).")
    if label_note:
        details["Label"] = label_note
    content = render_product(
        record, url=url, name=name, brand=brand, size=size if len(gtins) == 1 else None, upc=upc,
        description=_clean_description(doc.get("description")), details=details,
        source="Kellogg's", label_unreadable=unreadable, priced=False,
    )
    return {"content": content}


def _clean_description(value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return "\n\n".join(p for p in (" ".join(chunk.split()) for chunk in value.split("\n\n")) if p) or None


# ---------------------------------------------------------------- listings


def _row(doc: dict, lang: str) -> ListingRow:
    cfg = _LANGS[lang]
    gtins = active_ca_gtins(doc)
    size, upc = _gtin_text(gtins)
    name = _clean(doc.get("c_webProductName")) or "-"
    notes = []
    if not gtins:
        notes.append("no current Canadian item (GTIN) in the catalogue: discontinued or sold elsewhere")
    notes += [f"{g.gtin}: {g.note}" for g in gtins if g.note]
    return ListingRow(
        name=name, url=f"{ORIGIN}{cfg['products']}/{doc['c_SEOName']}", brand=product_brand(doc), size=size,
        upc=upc,
        notes=notes,
    )


def _next_url(target: Target, seen: int, total: int, token: str | None) -> str | None:
    if seen <= 0:
        return None
    if target.kind == "search":
        if target.offset + seen >= total:
            return None
        return f"{ORIGIN}{target.path}?q={quote(target.query)}&verticalKey=products&offset={target.offset + seen}"
    return f"{ORIGIN}{target.path}?pageToken={quote(token)}" if token else None


def _listing(
    target: Target, *, title: str, kind: str, docs: list[dict], count: int, extra_notes: list[str],
    token: str | None = None,
) -> Listing:
    shown = [d for d in docs if displayed(d)]
    dropped = len(docs) - len(shown)
    rows = [_row(d, target.lang) for d in shown]
    nxt = _next_url(target, len(docs), count, token)
    first = not (target.offset or target.token)
    notes = [
        "UPCs and sizes are the product's current Canadian GTINs "
        "(targetMarket CA, not culled); a product sold in several pack sizes lists each. Open a row for its label.",
        f"Up to {PAGE_SIZE} catalogue entries per page; `offset` and `pageToken` are fetchaller's own paging "
        "parameters, the site pages client-side.",
        *extra_notes,
    ]
    total = count
    if first and nxt is None:
        total = len(rows)  # every entry was seen: the exact number of products the site draws
        if dropped:
            notes.append(
                f"{dropped} of the {len(docs)} catalogue entries are not drawn by the site (hidden, or no web name, "
                "page name or image) and are left out, as the site leaves them out."
            )
    else:
        notes.append(
            f"The total counts catalogue entries, including ones the site does not draw (hidden, or no web name, "
            f"page name or image) and that are left out here ({dropped} of this page's {len(docs)})."
        )
    return Listing(
        title=title, kind=kind, source=SOURCE, store=STORE, rows=rows, total=total,
        page=1 if first else None, page_size=PAGE_SIZE, next_url=nxt, notes=notes,
        query=target.query if kind == "search" else None, priced=False,
    )


def _brand_title(soup: BeautifulSoup) -> str:
    og = soup.find("meta", attrs={"property": "og:title"})
    raw = (og.get("content") if og is not None else None) or (soup.title.get_text() if soup.title else "")
    # the French pages space their titles with U+00A0 ("WK\xa0Kellogg\xa0Co®"): collapse before matching
    title = " ".join(html_lib.unescape(str(raw)).split())
    return re.sub(r"\s*[-–—]\s*Canada\s*[-–—]\s*WK Kellogg Co.*$", "", title).strip()


def _meta(soup: BeautifulSoup, name: str) -> str | None:
    tag = soup.find("meta", attrs={"name": name})
    value = tag.get("content") if tag is not None else None
    return html_lib.unescape(str(value)).strip() if value else None


async def render_brand_page(target: Target, *, deadline: float, browser_solver) -> dict:
    cfg = _LANGS[target.lang]
    url = ORIGIN + target.path
    resp = await _maker.get_same_page(page_transport, url, hosts=HOSTS, label="wkkellogg.ca", where="wkkellogg.ca",
                                      deadline=deadline, browser_solver=browser_solver)
    if resp.status_code == 404:
        return {"error": f"wkkellogg.ca has no brand page at {url} (HTTP 404); brands are listed at {ORIGIN}{cfg['brands']}"}
    if resp.status_code >= 400:
        return {"error": f"wkkellogg.ca answered HTTP {resp.status_code} for {url}"}
    soup = BeautifulSoup(resp.text or "", "lxml")
    brand = _meta(soup, "brand")
    if soup.select_one(".product-listing-block") is None or not brand:
        return {"error": (
            f"{url} is not a brand page with a product list (no product-listing-block and brand meta), so nothing is "
            "rendered rather than an empty shelf"
        )}
    docs, count, token = await _products(
        f"c_consumerBrandIDs={quote(brand)}&c_locale={cfg['ycode']}&c_webVisibility__neq=HIDDEN"
        f"&$sortBy__asc=c_webOrder&limit={PAGE_SIZE}" + (f"&pageToken={quote(target.token)}" if target.token else ""),
        deadline=deadline, browser_solver=browser_solver, where="Kellogg's product API (Yext)",
    )
    title = _brand_title(soup) or brand
    description = _meta(soup, "description")
    listing = _listing(
        target, title=f"{title}: products (wkkellogg.ca)", kind="category", docs=docs, count=count,
        extra_notes=[f"Brand line {brand!r}" + (f": {description}" if description else "")], token=token,
    )
    if not docs:
        listing.notes.append("The catalogue has no products for this brand line in this language.")
    return {"content": render_listing(listing)}


async def render_brand_index(target: Target, *, deadline: float, browser_solver) -> dict:
    cfg = _LANGS[target.lang]
    url = ORIGIN + target.path
    resp = await page_transport.get(url, deadline=deadline, browser_solver=browser_solver, where="wkkellogg.ca")
    if resp.status_code >= 400:
        return {"error": f"wkkellogg.ca answered HTTP {resp.status_code} for {url}"}
    soup = BeautifulSoup(resp.text or "", "lxml")
    rows: list[ListingRow] = []
    seen: set[str] = set()
    prefix = cfg["brands"] + "/"
    for a in soup.select("a[href]"):
        path = urlsplit(str(a["href"])).path.rstrip("/")
        slug = path[len(prefix):] if path.startswith(prefix) else ""
        if not re.fullmatch(_SLUG, slug) or slug in seen:
            continue
        seen.add(slug)
        rows.append(ListingRow(name=slug.replace("-", " ").title(), url=ORIGIN + path, notes=["brand page"]))
    if not rows:
        return {"error": f"{url} lists no brand pages; the layout may have changed, so nothing is rendered"}
    listing = Listing(
        title="Kellogg's Canada brands (wkkellogg.ca)", kind="category", source="wkkellogg.ca brand index", store=STORE,
        rows=rows, total=len(rows), page=1, next_url=None, priced=False,
        notes=[
            "This page lists brands, not products: each row is a brand page (open it for its products and UPCs). "
            "The page shows logos only, so each name here is its URL slug.",
        ],
    )
    return {"content": render_listing(listing)}


async def render_search(target: Target, *, deadline: float, browser_solver) -> dict:
    cfg = _LANGS[target.lang]
    where = "Kellogg's search (Yext)"
    url = (
        f"{SEARCH_API}?api_key={SEARCH_KEY}&v={SEARCH_VERSION}&version=PRODUCTION&experienceKey={cfg['exp']}"
        f"&locale={cfg['ycode']}&verticalKey=products&input={quote(target.query)}&limit={PAGE_SIZE}"
        f"&offset={target.offset}"
    )
    resp = await search_transport.request("GET", url, deadline=deadline, where=where, headers=_API_HEADERS)
    body = _json(resp, where)
    results, count = body.get("results"), _count(body.get("resultsCount"), where)
    if not isinstance(results, list) or count is None:
        raise SourceError(f"{where} answered HTTP 200 without results and a resultsCount")
    docs = [r.get("data") for r in results if isinstance(r, dict) and isinstance(r.get("data"), dict)]
    if len(docs) != len(results):
        raise SourceError(f"{where} returned a result with no data")
    if not docs and count and target.offset == 0:
        raise SourceError(f"{where} reported {count} results and returned none")
    listing = _listing(
        target, title=f"wkkellogg.ca search: {target.query}", kind="search", docs=docs, count=count,
        extra_notes=[
            "The search is Yext's own, over every catalogue entry, in the site's order.",
            "Products only; the site's recipes and articles tabs are not read.",
        ],
    )
    if not docs and count and target.offset >= count:
        raise SourceError(
            f"{where}: offset {target.offset} is past the end of {count} results; "
            f"the last valid offset is {((count - 1) // PAGE_SIZE) * PAGE_SIZE}"
        )
    if count == 0:
        listing.notes.append("The site's search matched nothing for this query.")
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.kind == "unserved":
        return {"error": target.problem}
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "product":
            return await render_product_page(target, deadline=deadline, browser_solver=browser_solver)
        if target.kind == "brand":
            return await render_brand_page(target, deadline=deadline, browser_solver=browser_solver)
        if target.kind == "brands":
            return await render_brand_index(target, deadline=deadline, browser_solver=browser_solver)
        return await render_search(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"kellogg {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("kellogg", frozenset(HOSTS), matches, handle))
