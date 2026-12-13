"""Walmart Canada (www.walmart.ca): product, category and search pages.

One Next.js app (the walmart.com platform). Every page ships its data in ``__NEXT_DATA__``, so a read is
one GET (measured 2026-12-07 with plain wafer, no challenge, a cold session):

- **Product** ``/en|fr/ip/<slug>/<id>``: ``initialData.data.product`` (name, brand, 12-digit ``upc``, price,
  unit price, stock, store) and ``initialData.data.idml`` (ingredients text, specifications, descriptions).
  An unknown id answers HTTP 404.
- **Search** ``/en/search?q=`` (``/fr/recherche``) and **category** ``/en|fr/browse/...`` (``/cp/`` 301s to
  the browse URL, followed once on-site): ``initialData.searchResult``, ``itemStacks[].items``,
  40-odd products per page, paged with ``?page=N`` up to ``paginationV2.maxPage``. A page past the last
  answers HTTP 400.

Traps, each of which renders something plausible:

- **The label is an image.** ``idml.nutritionFacts`` is all-null on every item read (6 of 6) and most items
  carry no ingredients either; say so, never an empty Nutrition Facts table.
- Ingredients arrive with a stray leading ``"``. Names carry runs of tabs. The allergen statement is only
  the ingredients' closing "Contains ...". The specifications' "UPC check" is the UPC without its leading
  zero (dropped), and a long description can hold two lists of the same features (one is kept).
- Listing rows carry no UPC, brand or size: those are on the product page. A page holds 40 counted rows
  (``ps``), so page N starts at row 40(N-1)+1. A sponsored placement can repeat a counted row: both are shown.
- ``searchResult.aggregatedCount`` is Walmart's count of its first list: the real page count (``maxPage``) can run
  further than it implies, and a search can add a second, non-exact "other options" stack. The count can
  also run past the rows served (23 counted, 21 served, 2026-12-09): said, never implied.
- An unknown category answers HTTP 200 with zero items and an empty ``catInfo.name`` (the page is the
  home page's metadata): an error, never an empty shelf. A search with no matches is genuinely empty.
- Prices are per store: with none selected the site assigns one from the visitor's IP (``pageMetadata.location``,
  its ``locGuestData`` cookie says ``IP_SNIFFED_BY_LS``). They are online prices for that store, named. No fixed
  store is selected: the guest-location cookie is tied to the visitor id (``validateKey`` ``prod:v3:<ACID>``), and
  a request carrying one the server did not set was sent to PerimeterX's block page (2026-12-09).
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from urllib.parse import parse_qsl, urljoin, urlsplit

from ... import ratelimit
from .._base import SourceError, log
from ..label import allergen_statement
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import site_code
from ._http import Transport
from .sobeys import with_page

HOSTS = ("www.walmart.ca", "walmart.ca")
ORIGIN = "https://www.walmart.ca"
PAGE_TIMEOUT = 30
MAX_PAGE_SIZE = 8 * 1024 * 1024  # a listing page runs to ~0.8 MB
SOURCE = "Walmart.ca"
PAGE_ROWS = 40  # counted rows a listing page holds when it does not say (its ``ps``: 40 on every page read)

# 2s: consecutive fetches must fit fetch's default timeout.
limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))

_PRODUCT = re.compile(r"^/(?P<lang>en|fr)/ip/(?:(?P<slug>[^/]+)/)?(?P<id>(?=[A-Za-z0-9]*\d)[A-Za-z0-9]+)/?$")
_SEARCH = re.compile(r"^/(?P<lang>en|fr)/(?:search|recherche)/?$")
_BROWSE = re.compile(r"^/(?P<lang>en|fr)/(?:browse|parcourir)/.+")
_CP = re.compile(r"^/(?P<lang>en|fr)/cp/.+")


def _split(url: str):
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    return parts


def kind_of(url: str) -> str | None:
    """'product' | 'search' | 'browse' | 'cp' for a served URL shape, else None."""
    parts = _split(url)
    if parts is None:
        return None
    path = parts.path or "/"
    if _PRODUCT.match(path):
        return "product"
    if _SEARCH.match(path):
        return "search" if any(k == "q" and v.strip() for k, v in parse_qsl(parts.query)) else None
    if _BROWSE.match(path):
        return "browse"
    if _CP.match(path):
        return "cp"
    return None


def matches(url: str) -> bool:
    return kind_of(url) is not None


# ---------------------------------------------------------------- transport

def _px_block(resp) -> str | None:
    """PerimeterX also refuses with a redirect to its block page (``307 /blocked?url=<base64 path>&uuid=...``,
    body "blocked - redirecting", 2026-12-09): a refusal for the solver, never a redirect to read. wafer >= 0.8.0
    flags it too; this stays as a backstop."""
    if getattr(resp, "status_code", None) not in (301, 302, 303, 307, 308):
        return None
    location = next((v for k, v in (getattr(resp, "headers", None) or {}).items() if k.lower() == "location"), "")
    if isinstance(location, str) and urlsplit(urljoin(ORIGIN, location)).path.rstrip("/") == "/blocked":
        return "a PerimeterX (a redirect to /blocked)"
    return None


# PerimeterX answers a refused request 403 or 412, or redirects it to /blocked, without always being flagged by wafer.
transport = Transport(SOURCE, limiter, timeout=PAGE_TIMEOUT, max_size=MAX_PAGE_SIZE, challenge_statuses=(403, 412),
                      challenge_check=_px_block)



async def _get(url: str, *, deadline: float, browser_solver):
    """One paced GET (redirects are the caller's): (status, response)."""
    resp = await transport.request("GET", url, deadline=deadline, browser_solver=browser_solver, where=SOURCE)
    return resp.status_code, resp


_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)


def next_data(text: str) -> dict:
    found = _NEXT_DATA.search(text or "")
    if not found:
        raise SourceError("Walmart.ca answered a page with no data in it (no __NEXT_DATA__); it may be a block page")
    try:
        data = json.loads(found.group(1))
    except ValueError:
        raise SourceError("Walmart.ca's page data is not valid JSON") from None
    initial = (((data or {}).get("props") or {}).get("pageProps") or {}).get("initialData")
    if not isinstance(initial, dict):
        raise SourceError("Walmart.ca's page carries no initialData")
    return initial


# ---------------------------------------------------------------- text helpers


def _clean(value) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", html_lib.unescape(str(value)).replace("\xa0", " ")).strip()
    return text or None


def _name(value) -> str | None:
    """A product name without the lone quote the site can leave after a run of tabs ("261 g \\t\\t\\""). A quote
    right after a figure is an inch mark and stays."""
    text = _clean(value)
    if text and text.count('"') == 1:
        text = re.sub(r'^"\s*|\s+"$', "", text) or None
    return text


def _unquote_stray(text: str) -> str:
    """Ingredient strings arrive with an unbalanced leading or trailing straight quote."""
    if text.count('"') == 1:
        text = text.replace('"', "", 1)
    return text.strip()


def _html_text(value) -> str | None:
    if not value:
        return None
    text = re.sub(r"(?i)<br\s*/?>", "\n", str(value))
    text = re.sub(r"(?i)</(?:p|ul|ol|div)>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = html_lib.unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    out = "\n".join(ln for ln in lines if ln)
    return out or None


_FEATURE_LABEL = re.compile(r"^([^:]{1,40}):")


def _one_feature_list(text: str | None) -> str | None:
    """A long description can hold the brand's "•" bullets and Walmart.ca's own <li> list of the same features
    ("BREAKFAST CEREAL: ..." in each). One "-" list: a bullet whose label the other list already gave, or whose
    text repeats, is dropped."""
    if not text:
        return None
    out: list[str] = []
    labels: dict[str, str] = {}  # label -> the marker of the list that gave it
    texts: set[str] = set()
    for line in text.split("\n"):
        marker = line[:2] if line[:2] in ("• ", "- ") else None
        if marker is None:
            out.append(line)
            continue
        item = line[2:].strip()
        said = " ".join(item.split()).casefold()
        label = _FEATURE_LABEL.match(item)
        key = " ".join(label.group(1).split()).casefold() if label else None
        if said in texts or (key is not None and labels.get(key, marker) != marker):
            continue
        texts.add(said)
        if key is not None:
            labels.setdefault(key, marker)
        out.append(f"- {item}")
    return "\n".join(out)


def _store_line(location: dict | None, store_id: str | None = None) -> str:
    loc = location or {}
    ids = loc.get("storeIds") or []
    sid = store_id or loc.get("storeId") or loc.get("pickupStore") or (ids[0] if ids else None)
    place = ", ".join(x for x in (loc.get("city"), loc.get("stateOrProvinceCode")) if x)
    label = f"Walmart store {sid}" if sid else "a Walmart store"
    if place:
        label += f" ({place})"
    return f"{label}: the online price for the store the site assigns from the visitor's location"


# ---------------------------------------------------------------- product


def _spec(specs: list, name: str) -> str | None:
    for item in specs or []:
        if isinstance(item, dict) and (item.get("name") or "").strip().lower() == name.lower():
            return _clean(item.get("value"))
    return None


def _flatten(value, path: str = "") -> list[str]:
    if isinstance(value, dict):
        out: list[str] = []
        for k, v in value.items():
            out += _flatten(v, f"{path}{k}." if not isinstance(v, (str, int, float)) else f"{path}{k}")
        return out
    if isinstance(value, list):
        out = []
        for i, v in enumerate(value, 1):
            out += _flatten(v, f"{path}{i}.")
        return out
    if value is None or value == "" or isinstance(value, bool):
        return []
    return [f"- {path.rstrip('.')}: {value}"]


def _price_text(node) -> str | None:
    return _clean(node.get("priceString")) if isinstance(node, dict) else None


def render_product_page(initial: dict, item_id: str, url: str) -> dict:
    data = initial.get("data") or {}
    product = data.get("product")
    if not isinstance(product, dict) or not (product.get("usItemId") or product.get("name")):
        return {"error": f"Walmart.ca has no item {item_id}"}
    got = str(product.get("usItemId") or "")
    if got.lower() != item_id.lower():
        return {"error": f"Walmart.ca answered item {got} ({_clean(product.get('name'))}) for the id {item_id}; not rendering a different item"}
    idml = data.get("idml") or {}
    specs = idml.get("specifications") or []
    highlights = {h.get("name"): h.get("value") for h in idml.get("productHighlights") or [] if isinstance(h, dict)}
    name = _name(product.get("name"))
    brand = _clean(product.get("brand")) or _clean(highlights.get("Brand"))
    size = _spec(specs, "Size") or _clean(highlights.get("Size"))
    raw_upc = _clean(product.get("upc"))
    code = site_code(raw_upc)
    upc = code.upc

    info = product.get("priceInfo") or {}
    current = _price_text(info.get("currentPrice"))
    was = _price_text(info.get("wasPrice"))
    unit = _price_text(info.get("unitPrice"))
    # The page's saving is savingsAmount, in the site's words ("You save $2.00", as listing rows give it); savings
    # was null beside it on every page read (2026-12-10) and is read only if savingsAmount is absent.
    saving = _price_text(info.get("savingsAmount"))
    if not saving and (old := _price_text(info.get("savings"))):
        saving = f"Savings: {old}"
    rng = (info.get("priceRange") or {}).get("priceString")
    offer_notes: list[str] = []
    if saving:
        offer_notes.append(saving)
    if not current and rng:
        current = f"{_clean(rng)} (a range across variants)"
    status = product.get("availabilityStatusV2") or {}
    offer = Offer(
        price=current, was_price=was, unit_price=unit, store=_store_line(product.get("location")),
        availability=_clean(status.get("display")) or _clean(product.get("availabilityStatus")), notes=offer_notes,
    )

    ingredients = None
    ing = (idml.get("ingredients") or {}).get("ingredients") if isinstance(idml.get("ingredients"), dict) else None
    if isinstance(ing, dict) and ing.get("value"):
        ingredients = _unquote_stray(_clean(ing["value"]) or "") or None

    nutrition = idml.get("nutritionFacts")
    nutrition_lines = _flatten(nutrition) if isinstance(nutrition, dict) else []
    extra: dict[str, str] = {}
    unreadable = None
    images = ((product.get("imageInfo") or {}).get("allImages")) or []
    photo = (f"where shown, the label is one of the item's {len(images)} product images, which fetchaller "
             "does not read") if images else None
    if nutrition_lines:
        extra["Nutrition Facts (as Walmart.ca gives them)"] = "\n".join(nutrition_lines)
        unreadable = "it is in a shape this reader does not parse, so it is reproduced under its own heading as given"

    spec_lines = []
    for s in specs:
        if not isinstance(s, dict) or not s.get("name"):
            continue
        spec_name, value = s["name"].strip().lower(), _clean(s.get("value"))
        if spec_name == "ingredients":
            continue
        if spec_name == "universal product code (upc check)" and _same_digits(value, raw_upc):
            continue  # the site's UPC field again, without its leading zero: not a second code
        spec_lines.append(f"- {_clean(s['name'])}: {value or '-'}")
    if spec_lines:
        extra["Specifications"] = "\n".join(spec_lines)

    short, long = _html_text(idml.get("shortDescription")), _html_text(idml.get("longDescription"))
    description = _one_feature_list("\n\n".join(x for x in (short, long) if x)) or None

    cats = [c.get("name") for c in (product.get("category") or {}).get("path") or [] if c.get("name") and c["name"] != "Root"]
    details: dict[str, str] = {}
    if not upc:
        details["UPC"] = "-"
    if code.note:
        details["UPC note"] = code.note
    details |= {
        "Walmart item #": _spec(specs, "Walmart Item #") or "-",
        "Item id": got,
        "Category": " > ".join(cats) or "-",
        "Sold by": _clean(product.get("sellerDisplayName")) or _clean(product.get("sellerName")) or "Walmart",
    }
    if product.get("averageRating") and product.get("numberOfReviews"):
        details["Rating"] = f"{product['averageRating']} ({product['numberOfReviews']} reviews)"
    canon = product.get("canonicalUrl")
    page_url = f"{ORIGIN}{canon.split('?')[0]}" if canon else url

    content = render_product(
        None, url=page_url, name=name, brand=brand, size=size, upc=upc, ingredients=ingredients,
        allergens=allergen_statement(ingredients, None),  # the page has no allergen field of its own
        offer=offer, description=description, details=details, extra_sections=extra, source=SOURCE,
        label_unreadable=unreadable,
        # Only images are known, not that one is the label: never "gives a label for this item".
        label_photo=photo,
    )
    return {"content": content}


def _same_digits(a: str | None, b: str | None) -> bool:
    """One number written in two widths ("65633134652" and "065633134652")."""
    da, db = re.sub(r"\D", "", a or "").lstrip("0"), re.sub(r"\D", "", b or "").lstrip("0")
    return bool(da) and da == db


async def read_product(url: str, *, deadline: float, browser_solver) -> dict:
    found = _PRODUCT.match(urlsplit(url).path)
    item_id = found["id"]
    status, resp = await _get(url.split("#")[0], deadline=deadline, browser_solver=browser_solver)
    if status == 404:
        return {"error": f"Walmart.ca has no item {item_id} (HTTP 404)"}
    if status != 200:
        return {"error": f"Walmart.ca answered HTTP {status} for {url}"}
    return render_product_page(next_data(resp.text), item_id, url)


# ---------------------------------------------------------------- listings


def _row(item: dict, *, other_option: bool) -> ListingRow:
    info = item.get("priceInfo") or {}
    price = _clean(info.get("linePrice"))
    notes: list[str] = []
    if not price:
        price = _clean(info.get("priceRangeString")) or _clean(info.get("minPriceForVariant"))
        notes.append("price range across variants" if price else "no price given")
    saving = _clean(info.get("savings"))
    if saving:
        notes.append(saving)
    seller = _clean(item.get("sellerName"))
    if (item.get("sellerType") or "").upper() not in ("", "INTERNAL") and seller:
        notes.append(f"sold by {seller} (marketplace)")
    path = (item.get("canonicalUrl") or "").split("?")[0]
    status = item.get("availabilityStatusV2") or {}
    return ListingRow(
        name=_name(item.get("name")) or "-",
        url=f"{ORIGIN}{path}" if path else None,
        price=price,
        was_price=_clean(info.get("wasPrice")),
        unit_price=_clean(info.get("unitPrice")),
        brand=_clean(item.get("brand")),
        sponsored=bool(item.get("isSponsoredFlag") or item.get("sponsoredProduct")),
        availability=_clean(status.get("display")),
        notes=notes,
        aside="other option" if other_option else None,  # outside the site's count
    )


def _requested_page(url: str) -> int | None:
    values = [v for k, v in parse_qsl(urlsplit(url).query) if k == "page"]
    if not values:
        return 1
    return int(values[0]) if values[0].isdecimal() and int(values[0]) >= 1 else None


def render_listing_page(initial: dict, url: str, kind: str) -> dict:
    result = initial.get("searchResult")
    if not isinstance(result, dict):
        return {"error": "Walmart.ca's page carries no result list"}
    errors = (result.get("errorResponse") or {}).get("errors")
    if errors:
        return {"error": f"Walmart.ca's search service reported an error: {_clean(json.dumps(errors))}"}
    redirect = (result.get("searchRedirect") or {}).get("redirectUrl")
    if redirect:
        return {"error": f"Walmart.ca redirects this search to {redirect}; fetch that page instead"}
    raw_count = result.get("aggregatedCount")
    count = raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else None
    cat_name = _clean((result.get("catInfo") or {}).get("name"))
    if kind == "browse" and not count and not cat_name:
        return {"error": f"Walmart.ca has no category at {urlsplit(url).path} (it answered its home page's metadata and no products)"}
    page = _requested_page(url) or 1
    paging = result.get("paginationV2") or {}
    ps = str((paging.get("pageProperties") or {}).get("ps") or "")
    page_rows = int(ps) if ps.isdecimal() and int(ps) > 0 else PAGE_ROWS
    rows: list[ListingRow] = []
    seen: set[tuple[str, bool]] = set()
    repeats = 0
    for stack in result.get("itemStacks") or []:
        other = (stack.get("meta") or {}).get("subType") == "NON_EXACT_MATCH"
        for item in stack.get("items") or []:
            if item.get("__typename") != "Product":
                continue
            row = _row(item, other_option=other)
            # A sponsored placement can repeat a counted row: both are shown, the placement unnumbered.
            key = (str(item.get("usItemId") or item.get("id") or ""), row.sponsored)
            if key[0] and key in seen:
                repeats += not (row.sponsored or other)
                continue
            seen.add(key)
            rows.append(row)
    max_page = int(paging.get("maxPage") or 0)
    other_rows = sum(1 for row in rows if row.aside)
    total = count
    if page > 1 and not rows:
        return {"error": (
            f"Walmart.ca has no rows on page {page} of {urlsplit(url).path}"
            + (f"?q=...: its last page with rows is page {page - 1}" if kind == "search" else f": its last page with rows is page {page - 1} or earlier")
            + f" (its paging says {max_page} pages, its count is {count})"
        )}
    seo = initial.get("seoMetaData") or {}
    if kind == "search":
        title = _clean(result.get("title")) or "Walmart.ca search"
    else:
        title = _clean(seo.get("h1")) or cat_name or _clean(result.get("title")) or "Walmart.ca category"
    location = (initial.get("pageMetadata") or {}).get("location")
    notes = [
        "Walmart.ca's listing gives no UPC, brand or size per row; open a row's link for them.",
        "Prices are Walmart.ca's online prices for the store named above.",
    ]
    if kind == "search" and other_rows:
        notes.append("Rows marked (other option) are Walmart's other options, a second list outside its count; "
                     "Walmart.ca serves only some of them.")
    # A search lists its counted rows (the first list) page by page; past them pages answer empty, so
    # the paging stops there whatever maxPage says. A category has no second stack and pages to maxPage.
    more = (count is None or page * page_rows < count) if kind == "search" else True
    next_url = with_page(url, page + 1) if max_page and page < max_page and more else None
    counted = sum(1 for row in rows if not (row.sponsored or row.aside))
    last_row = (page - 1) * page_rows + counted
    unreachable = None
    if next_url is None and counted and count is not None and last_row < count:
        # The count runs past the rows served (seen: 23 counted, 21 served on the only page).
        unreachable = f"Walmart.ca serves no page past row {last_row}" + (
            f"; {repeats} counted item{'s' if repeats != 1 else ''} appeared twice on this page and "
            f"{'are' if repeats != 1 else 'is'} listed once" if repeats else "")
    listing = Listing(
        title=title,
        kind="search" if kind == "search" else "category",
        source="Walmart.ca (page data)",
        store=_store_line(location, (location or {}).get("storeId")),
        rows=rows,
        total=total,
        page=page,
        page_size=page_rows,
        next_url=next_url,
        notes=notes,
        unreachable_reason=unreachable,
        query=" ".join(v for k, v in parse_qsl(urlsplit(url).query) if k == "q") if kind == "search" else None,
    )
    return {"content": render_listing(listing)}


async def read_listing(url: str, kind: str, *, deadline: float, browser_solver) -> dict:
    if _requested_page(url) is None:
        return {"error": "Walmart.ca's page= must be a whole number from 1"}
    target = url.split("#")[0]
    status, resp = await _get(target, deadline=deadline, browser_solver=browser_solver)
    if kind == "cp" or 300 <= status < 400:
        where = (getattr(resp, "headers", None) or {}).get("location") if status >= 300 else None
        if not (300 <= status < 400 and where):
            if kind == "cp" and status == 200:
                return {"error": f"Walmart.ca's /cp/ page {urlsplit(url).path} did not redirect to a category list; fetch its /browse/ URL"}
        else:
            nxt = _resolve_redirect(url, where)
            if nxt is None or kind_of(nxt) not in ("browse", "search"):
                return {"error": f"Walmart.ca redirected {urlsplit(url).path} to {where}, which is not a category or search page"}
            kind = kind_of(nxt)
            status, resp = await _get(nxt, deadline=deadline, browser_solver=browser_solver)
            url = nxt
    if status == 400:
        return {"error": f"Walmart.ca answered HTTP 400 for {url}: the page number is past its last page"}
    if status == 404:
        return {"error": f"Walmart.ca has no page at {urlsplit(url).path} (HTTP 404)"}
    if status != 200:
        return {"error": f"Walmart.ca answered HTTP {status} for {url}"}
    return render_listing_page(next_data(resp.text), url, kind)


def _resolve_redirect(base: str, location: str) -> str | None:
    target = urljoin(base, location)
    parts = _split(target)
    return target if parts is not None else None


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    deadline = time.monotonic() + timeout
    kind = kind_of(url)
    if kind is None:
        return None
    try:
        if kind == "product":
            return await read_product(url, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(url, kind, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"walmart_ca {kind}: {exc}")
        return {"error": str(exc)}


SITE = register(SiteHandler("walmart_ca", frozenset(HOSTS), matches, handle, cold_solve=True, location_by_caller=True))
