"""Bulk Barn (www.bulkbarn.ca): product, category and search pages of its Kentico site.

Measured 2026-12-07 with plain wafer, no challenge. Everything is in the first answer; no JavaScript is needed:

- **Product** ``/[en|fr/]Products/All/<slug>``: the page ships the whole category's products as a script
  (``bbp = new Object(); bbp.n = ...; bbtmpProdArray.push(bbp)``, one object per product, ~50 on a page),
  and ``var prodid`` names the one the page is for. The object carries name, type, PLU, ingredients,
  allergens, directions, serving size and every Nutrition Facts figure. The page's own display template
  fixes the units (cholesterol mg: the offscreen server-rendered copy prints "g", the template mg).
- **Category** ``/[en|fr/]Products/Categories/<name>``: the same script holds every product of the category
  (442 for Candy, 1.5 MB): the site has no paging, its grid is client-side filtering over that array.
- **Search**: the site's search box calls ``/cmspages/bulkbarn/search.aspx?kw=<q>&lang=<en|fr>`` and gets XML
  with one ``<item>`` per match (``type`` ``p`` product or ``c`` category; name, type, url, photo). One answer
  holds every match, in name order, with no count and no paging; it filters, it does not rank.

Traps, each of which fails by rendering something plausible:

- **No prices.** ``bbp.price`` is empty on every product and the pages draw no price. The only prices the
  site holds are a hard-coded table of three items for Nunavut and Yukon in the product page's price script
  (stamped "Last updated 4/1/19"); it is quoted for those items and labelled, never for another province.
- **The ``upc`` field is rarely a UPC as given.** It is the PLU without its leading zeros ("1546") for in-store
  items, a short in-store code, or "0" for none; for packaged goods it holds the barcode of 10-12 digits
  without its check digit (Airheads' ``07339001646``, Haribo's ``842661700344``). It goes through the shared
  rule (``upc.site_code`` with ``stems``): a stem is completed and marked, a PLU or short code is never a UPC.
- **Province.** Pages and search carry the province the server assigned. ``?prov=`` on a page URL changes
  nothing, so it is reported as not applied. The page holds no default of its own: the server sets a region cookie
  from the caller's address and a province beside it (Ontario on every read of 2026-12-09 and 2026-12-10).
- **Firewall.** Some keywords draw the site firewall's "You have been blocked" page (HTTP 404 for a lone "'"):
  reported as the keyword being refused, never as a missing page.
- **Sugar alcohol is "0" on most products**: the page's script hides that row unless it is above 0, so a 0
  is the template's default and is not printed as a label row.
- **Deals** is a flyer of images: an explicit error, not a read page. A 404 is a real "no such page".
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from ... import ratelimit
from .._base import SourceError, log
from ..label import serving_grams
from ..listing import Listing, ListingRow, render_listing
from ..models import MACROS, FoodRecord, Nutrient, label_is_complete
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ..upc import SiteCode, site_code
from ._http import Transport

HOSTS = ("www.bulkbarn.ca", "bulkbarn.ca")
ORIGIN = "https://www.bulkbarn.ca"
SOURCE = "bulkbarn"

# 2s between requests; a category page is ~1.5 MB, inside the transport's 8 MB body limit.
limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Bulk Barn", limiter)

PROVINCES = {
    "1": "British Columbia", "2": "Alberta", "3": "Saskatchewan", "4": "Manitoba", "5": "Ontario", "6": "Quebec",
    "7": "New Brunswick", "8": "Nova Scotia", "9": "Prince Edward Island", "10": "Newfoundland",
    "11": "Yukon Territory", "12": "Northwest Territories", "13": "Nunavut",
}
NO_PRICE = "Bulk Barn publishes no price on its website (its price field is empty on every product)"
_BLOCKED = 'id="title">You have been blocked<'  # the site firewall's block page heading

_LANG = r"(?:/(?P<lang>en|fr))?"
_PRODUCT = re.compile(rf"^{_LANG}/products/all/(?P<slug>[^/]+)/?$", re.I)
_CATEGORY = re.compile(rf"^{_LANG}/products/categories/(?P<slug>[^/]+)/?$", re.I)
_INDEX = re.compile(rf"^{_LANG}/products/?$", re.I)
_DEALS = re.compile(rf"^{_LANG}/(?:deals|coupons)(?:/.*)?$", re.I)
_SEARCH = re.compile(r"^/cmspages/bulkbarn/search\.aspx$", re.I)


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "index" | "search" | "unserved"
    slug: str = ""
    query: str = ""
    lang: str = "en"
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
    path = parts.path or "/"
    notes: list[str] = []
    if "prov" in qs:
        notes.append("The URL's prov parameter is not applied: the site ignores it and serves its assigned province.")
    if _SEARCH.match(path):
        query = " ".join((qs.get("kw") or [""])[0].split())
        lang = (qs.get("lang") or ["en"])[0].lower()
        lang = lang if lang in ("en", "fr") else "en"
        if not query:
            return Target("unserved", problem="the site's search needs a keyword (/cmspages/bulkbarn/search.aspx?kw=...)")
        return Target("search", query=query, lang=lang)
    lang_q = (qs.get("language") or [""])[0].lower()
    if found := _PRODUCT.match(path):
        lang = (found["lang"] or lang_q or "en").lower()
        return Target("product", slug=unquote(found["slug"]), lang=lang if lang in ("en", "fr") else "en", notes=tuple(notes))
    if found := _CATEGORY.match(path):
        lang = (found["lang"] or lang_q or "en").lower()
        return Target("category", slug=unquote(found["slug"]), lang=lang if lang in ("en", "fr") else "en", notes=tuple(notes))
    if found := _INDEX.match(path):
        return Target("index", lang=(found["lang"] or "en").lower())
    if _DEALS.match(path):
        return Target("unserved", problem=(
            "the Deals and Coupons pages are the weekly flyer as page images with no text and no prices, so there "
            "is nothing to read; fetchaller does not read the images"
        ))
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- page data


class PageError(Exception):
    pass


_FIELD = re.compile(r'\bbbp\.(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"\s*;')


def _js_string(raw: str) -> str:
    try:
        raw = json.loads(f'"{raw}"')
    except ValueError:
        raw = raw.replace('\\"', '"')
    return html_lib.unescape(raw).replace("\xa0", " ").strip()


def products_in(page: str) -> list[dict[str, str]]:
    """Every ``bbp`` object of the page's script, in order."""
    out = []
    for block in page.split("bbp = new Object();")[1:]:
        block = block.split("bbtmpProdArray.push(bbp)", 1)[0]
        fields = {k: _js_string(v) for k, v in _FIELD.findall(block)}
        if fields.get("n"):
            out.append(fields)
    return out


def province_of(page: str) -> str | None:
    found = re.search(r'<option[^>]*value="[^"]*[?&]prov=(\d+)"[^>]*\bselected\b[^>]*>([^<]*)', page)
    if not found:
        return None
    return PROVINCES.get(found[1]) or html_lib.unescape(found[2]).strip() or None


def _store(page: str) -> str:
    province = province_of(page)
    return f"Bulk Barn, {province} (the province the site assigned)" if province else "Bulk Barn (province not named by the site)"


def _num(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def barcode(p: dict[str, str]) -> SiteCode | None:
    """The page's ``upc`` field through the shared rule (``stems``: a packaged good's code drops its check digit);
    None when it holds nothing ("0", blank) or the PLU again."""
    code = (p.get("upc") or "").strip()
    plu = (p.get("bbPLU") or "").strip()
    if not code.strip("0"):
        return None
    if code.isdecimal() and plu.isdecimal() and int(code) == int(plu):
        return None  # the PLU again
    if not code.isdecimal() or (len(code) in (6, 7, 9) and len(code.lstrip("0")) > 5):
        # No barcode has this many digits (site_code would say only that it fails the check digit).
        return SiteCode(None, None, f"site code {code} (not a barcode: a short in-store code)")
    return site_code(code, stems=True)


def product_type(value: str | None) -> str | None:
    """The site's product type ("Almonds", "extract"), or None for a blank or a bare number ("0", a
    placeholder some items carry instead of a type)."""
    text = (value or "").replace("\xa0", " ").strip()
    return text if text and not text.isdecimal() else None


def plu_text(p: dict[str, str]) -> str | None:
    plu = (p.get("bbPLU") or "").strip()
    return f"PLU {plu} (the store's own item code, not a UPC)" if plu else None


def _nutrients(p: dict[str, str]) -> list[Nutrient]:
    def n(name, amount_key, unit, pct_key=None):
        return Nutrient(name, _num(p.get(amount_key)) if amount_key else None, unit, _num(p.get(pct_key)) if pct_key else None)

    rows = [
        n("Fat", "fat", "g", "fatP"),
        n("Saturated Fat", "satFat", "g", "totalFatP"),
        n("Trans Fat", "tranFat", "g"),
        n("Cholesterol", "chol", "mg", "cholP"),
        n("Sodium", "sodium", "mg", "sodiumP"),
        n("Carbohydrate", "carbs", "g", "carbsP"),
        n("Fibre", "fibre", "g", "fibreP"),
        n("Sugars", "sugar", "g", "sugar_percent"),
        n("Sugar Alcohol", "sugarA", "g"),
        n("Protein", "protein", "g"),
        n("Vitamin A", None, "", "vitAP"),
        n("Vitamin C", None, "", "vitCP"),
        n("Potassium", "potassium", "mg", "potassium_percent"),
        n("Calcium", "calcium_mg", "mg", "calciumP"),
        n("Iron", "iron_amt", "mg", "ironP"),
    ]
    # A row the site gives no value for at all is dropped, not printed as zero; a macro stays as a "-" row,
    # so the label says which one it lacks. The page's script hides Sugar Alcohol unless it is above 0 (the
    # field is "0" on most products): a 0 there is the template's default, not a label row.
    return [r for r in rows if (r.amount is not None or r.percent_dv is not None or r.name in MACROS)
            and not (r.name == "Sugar Alcohol" and not r.amount)]


def food_record(p: dict[str, str]) -> FoodRecord | None:
    """None when the page gives no Nutrition Facts for the item. A label has a serving size: records
    without one hold zero-filled placeholders (calories "0", every nutrient "0"), which are not a label."""
    cal, serving = _num(p.get("cal")), p.get("servingsize") or None
    if serving is None:
        return None
    nutrients = _nutrients(p)
    notes = []
    if p.get("totalFatP") not in (None, ""):
        notes.append("Saturated Fat's % Daily Value is the site's figure for saturated and trans fat together.")
    notes.append("Vitamin A and Vitamin C are given as % Daily Value only.")
    code = barcode(p)
    return FoodRecord(
        upc=code.upc or "" if code else "", gtin14=code.gtin14 or "" if code else "", name=p["n"], brand=None,
        size=None, serving_size=serving,
        serving_grams=serving_grams(serving),
        calories=cal, nutrients=nutrients, ingredients=p.get("ing") or None, allergens_text=p.get("algn") or None,
        source=SOURCE, source_ids={"code": p.get("bbPLU") or p.get("id", "")},
        fetched_via="bulkbarn.ca product page (embedded product data)",
        label_complete=label_is_complete(serving, cal, nutrients),
        notes=notes,
    )


_PRICE_ROW = re.compile(
    r'\{itemNo:"(?P<item>\d+)",regLB:"(?P<reg>[^"]*)",reg100g:"(?P<reg100>[^"]*)",'
    r'saleLB:"(?P<sale>[^"]*)",sale100g:"(?P<sale100>[^"]*)",prov:"(?P<prov>[A-Z]+)"\}'
)
_PROV_NAMES = {"NN": "Nunavut", "YK": "Yukon"}


def price_table_notes(page: str, plu: str | None) -> list[str]:
    """The page's hard-coded Nunavut/Yukon rows for this item, labelled; empty for any other item."""
    if not plu or not plu.isdecimal():
        return []
    notes = []
    for row in _PRICE_ROW.finditer(page):
        if int(row["item"]) != int(plu):
            continue
        name = _PROV_NAMES.get(row["prov"], row["prov"])
        notes.append(
            f"The page's own price table lists this item for {name} only: regular ${row['reg']}/lb "
            f"(${row['reg100']}/100 g), sale ${row['sale']}/lb (${row['sale100']}/100 g). The table is stamped "
            "\"Last updated 4/1/19\" and the site shows it only to Nunavut and Yukon visitors."
        )
    return notes


def _paragraphs(value: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>", "\n", value)
    text = re.sub(r"<[^>]+>", "", text)
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def render_product_page(page: str, url: str) -> str:
    found = re.search(r"var\s+prodid\s*=\s*(\d+)", page)
    if not found:
        raise PageError("the page names no product (no product id in its script)")
    items = products_in(page)
    p = next((x for x in items if x.get("id") == found[1]), None)
    if p is None:
        raise PageError(f"the page's product data has no record for its product id {found[1]}")
    details: dict[str, str] = {}
    if ptype := product_type(p.get("ptype")):
        details["Type"] = ptype
    details["PLU"] = (p.get("bbPLU") or "").strip() or "-"
    code = barcode(p)
    if code and code.note:
        details["Site code"] = code.note
    if not (code and code.upc):
        details["Barcode (UPC)"] = "- (the site gives no UPC)"
    if p.get("keys"):
        details["Site tags"] = ", ".join(k for k in p["keys"].split("|") if k)
    offer = Offer(
        store=_store(page), availability="not given (the site shows no stock)",
        notes=[NO_PRICE + "."] + price_table_notes(page, p.get("bbPLU")),
    )
    sections: dict[str, str] = {}
    for heading, key in (("Directions", "dir"), ("Usage tips", "use"), ("Additional product information", "store"),
                         ("Points of interest", "poi"), ("Other", "other")):
        if p.get(key):
            sections[heading] = _paragraphs(p[key])
    record = food_record(p)
    if record is None and any(_num(p.get(k)) is not None for k in ("cal", "fat", "carbs", "protein")):
        details["Label data"] = (
            "the page's record has no serving size and every figure is 0 or empty: placeholder values, not a "
            "Nutrition Facts panel, so none is shown"
        )
    return render_product(
        record, url=url, name=p["n"], brand=None, size=None, upc=code.upc if code else None,
        ingredients=p.get("ing") or None,
        allergens=p.get("algn") or None, offer=offer, description=None, details=details,
        extra_sections=sections, source="Bulk Barn",
    )


async def read_product(target: Target, *, deadline: float, browser_solver) -> dict:
    url = f"{ORIGIN}/{target.lang}/Products/All/{quote(target.slug)}"
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where="Bulk Barn product page")
    if resp.status_code == 404:
        return {"error": f"Bulk Barn has no product {target.slug!r} (HTTP 404)"}
    if resp.status_code >= 400:
        return {"error": f"Bulk Barn answered HTTP {resp.status_code} for the product page {url}"}
    try:
        content = render_product_page(resp.text or "", url)
    except PageError as exc:
        return {"error": f"Bulk Barn product page {url}: {exc}"}
    if target.notes:
        content += "\n" + "\n".join(f"- {n}" for n in target.notes) + "\n"
    return {"content": content}


# ---------------------------------------------------------------- listings


def row_for(p: dict[str, str]) -> ListingRow:
    code = barcode(p)
    notes = [x for x in (plu_text(p), code.note if code else None) if x]
    if ptype := product_type(p.get("ptype")):
        notes.insert(0, f"type {ptype}")
    if p.get("servingsize"):
        notes.append(f"serving {p['servingsize']}")
    link = p.get("url") or ""
    return ListingRow(name=p["n"], url=urljoin(ORIGIN, link) if link else None, upc=code.upc if code else None,
                      notes=notes)


def _heading(page: str) -> str | None:
    found = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    return html_lib.unescape(re.sub(r"<[^>]+>", "", found[1])).strip() if found else None


async def read_category(target: Target, *, deadline: float, browser_solver) -> dict:
    url = f"{ORIGIN}/{target.lang}/Products/Categories/{quote(target.slug, safe=',')}"
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where="Bulk Barn category page")
    if resp.status_code == 404:
        return {"error": f"Bulk Barn has no category {target.slug!r} (HTTP 404)"}
    if resp.status_code >= 400:
        return {"error": f"Bulk Barn answered HTTP {resp.status_code} for the category page {url}"}
    page = resp.text or ""
    items = products_in(page)
    grid = len(re.findall(r'<li id="product_\d+"', page))
    title = _heading(page) or target.slug
    if not items:
        return {"error": (
            f"Bulk Barn category page {url} carries no product data. An empty page is not an empty "
            "category; nothing was read."
        )}
    notes = [
        f"The site has no paging: this one page holds every product of the category ({len(items)} rows); "
        "its count is not given by the site and is the number of rows read.",
        NO_PRICE + ", and no package size or brand in a listing. PLU is the in-store item code; a UPC is the page's "
        "own `upc` field completed with its check digit (said per row), and is - where that field is no barcode.",
        "Open a product link for ingredients, allergens and Nutrition Facts.",
    ]
    if grid != len(items):
        notes.append(
            f"The page's grid shows {grid} products but its product data holds {len(items)}; "
            "the rows are the product data's."
        )
    notes += target.notes
    listing = Listing(
        title=f"Bulk Barn: {title}", kind="category", source="Bulk Barn (embedded product data of the category page)",
        store=_store(page), rows=[row_for(p) for p in items], total=len(items), page=1, notes=notes, priced=False,
    )
    return {"content": render_listing(listing)}


async def read_index(target: Target, *, deadline: float, browser_solver) -> dict:
    url = f"{ORIGIN}/{target.lang}/Products"
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where="Bulk Barn products page")
    if resp.status_code >= 400:
        return {"error": f"Bulk Barn answered HTTP {resp.status_code} for {url}"}
    seen: dict[str, str] = {}
    for m in re.finditer(r'<a[^>]*href="(/(?:en|fr)/Products/Categories/[^"]+)"[^>]*>(.*?)</a>', resp.text or "", re.S | re.I):
        text = html_lib.unescape(re.sub(r"<[^>]+>", "", m[2])).strip()
        seen.setdefault(m[1], text)
    if not seen:
        return {"error": f"Bulk Barn products page {url} lists no categories; nothing was read"}
    lines = [f"# Bulk Barn product categories ({len(seen)})", "", f"- **Store:** {_store(resp.text or '')}", ""]
    lines += [f"- {text or path.rsplit('/', 1)[-1]}: {ORIGIN}{path}" for path, text in seen.items()]
    return {"content": "\n".join(lines) + "\n"}


async def read_search(target: Target, *, deadline: float, browser_solver) -> dict:
    url = f"{ORIGIN}/cmspages/bulkbarn/search.aspx?kw={quote(target.query)}&lang={target.lang}"
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where="Bulk Barn search")
    if _BLOCKED in (resp.text or ""):
        # The site's web firewall refuses some keywords outright (a lone "'" answered 404 with its block page,
        # 2026-12-10); a browser is refused alike, so it is the keyword, not this client.
        return {"error": (
            f'Bulk Barn\'s web firewall blocked the search "{target.query}" (HTTP {resp.status_code}, "You have been '
            'blocked"): its page says a word or phrase, a SQL command or malformed data triggers it, so this keyword '
            "cannot be searched there. Try it without punctuation."
        )}
    if resp.status_code >= 400:
        return {"error": f"Bulk Barn answered HTTP {resp.status_code} for the search {url}"}
    text = resp.text or ""
    try:
        root = ET.fromstring(text.strip())
    except ET.ParseError:
        return {"error": "Bulk Barn's search did not answer with XML (the page may have changed); nothing was read"}
    if root.tag != "search":
        return {"error": f"Bulk Barn's search answered a <{root.tag}> document, not its result list; nothing was read"}
    region = PROVINCES.get(root.get("region") or "")
    rows: list[ListingRow] = []
    for item in root.findall("item"):
        kind, name = item.get("type"), (item.findtext("n") or "").strip()
        path = (item.findtext("url") or "").strip()
        ptype = product_type(html_lib.unescape(item.findtext("desc") or ""))
        notes = []
        if kind == "c":
            notes.append("a category, not a product")
        elif kind != "p":
            notes.append(f"result type {kind!r}")
        elif item.get("id"):
            # Often the PLU without its leading zeros ("120" for PLU 000120), but not always ("012714"): only
            # what it is for certain is said.
            notes.append(f"item no. {item.get('id')} (the site's item number)")
        if ptype:
            notes.insert(0, f"type {ptype}")
        rows.append(ListingRow(
            name=html_lib.unescape(name) or "-", url=urljoin(ORIGIN, path) if path else None, notes=notes,
            query_text=ptype or None,  # the site searches the product type too, and shows it
        ))
    notes = [
        "The site's search answers every match in one list (name order, no count, no paging).",
        NO_PRICE + ", and no package size, brand or UPC in search results; open a product link for the label.",
    ]
    if not rows:
        notes.append("Bulk Barn's search found nothing for this keyword.")
    listing = Listing(
        title=f"Bulk Barn search: {target.query}", kind="search", source="Bulk Barn (site search, XML)",
        store=f"Bulk Barn, {region} (the province the site assigned)" if region else "Bulk Barn (province not named by the site)",
        rows=rows, total=len(rows), page=1, notes=notes,
        query=target.query, query_fields=("type",), query_count_exact=True, priced=False,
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
            return {"error": f"Bulk Barn: {target.problem}"}
        if target.kind == "product":
            return await read_product(target, deadline=deadline, browser_solver=browser_solver)
        if target.kind == "category":
            return await read_category(target, deadline=deadline, browser_solver=browser_solver)
        if target.kind == "index":
            return await read_index(target, deadline=deadline, browser_solver=browser_solver)
        return await read_search(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"bulkbarn {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("bulkbarn", frozenset(HOSTS), matches, handle, location_by_caller=True))
