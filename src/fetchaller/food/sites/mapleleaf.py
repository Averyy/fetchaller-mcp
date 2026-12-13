"""Maple Leaf Foods consumer site (www.mapleleaf.ca): product pages and the product list.

A brand site: it sells nothing (its "Where to buy" button is a retailer-locator widget), so there is no price,
store or stock, and **no UPC**. The page's ``sku`` (JSON-LD, ``data-bv-product-id`` on every card) is a
11-digit site code that is **not** presented as a UPC. Measured 2026-12-07 with plain wafer, no challenge.
WordPress with a ``mlf_product`` post type and FacetWP; English at ``/products/``, French at ``/fr/produits/``.

- **Product** ``/products/<slug>/``: server-rendered. ``h1.entry-title``, tags (protein type and brand), pack
  sizes (``Available in packs of``), ingredients as a list, and a **text** bilingual Nutrition Facts label
  (``.wp-nutrition-label``: ``Fat / Lipides 20 g`` with its % Daily Value beside it). Some products (fresh
  chicken) carry no ingredients or label at all and say so.
  French pages (``/fr/produits/<slug>/``) differ: ingredients are a plain list in the first tab (an item
  "Contient: ..." or "Peut contenir ..." is the allergen statement, kept as worded) and the Nutrition Facts tab
  is an image, which is named
  with its URL, not read. Some English pages write that first tab as paragraphs instead (a breading, a stuffing,
  then "Contains: ..."), read the same way, without their italic "Refer to the package" line. ``/?mlf_product=<slug>`` and ``/fr/?mlf_product=<slug>`` serve the same product.
- **Listing** ``/products/`` with FacetWP's own URL parameters: ``?fwp_mlf_protein_type=bacon``,
  ``fwp_mlf_brand_type=``, ``fwp_search=`` and ``fwp_paged=N``. The first page is server-rendered cards and the
  page's ``FWP_JSON`` gives the exact count (``pager.total_rows``).

Traps, each of which renders something plausible:

- **The default paging skips two products.** The default page shows 7 then 9 per page, but ``fwp_paged=N``
  offsets by ``9 * (N - 1)``: positions 8-9 are on no default page. The site's own ``fwp_per_page`` (options
  10, 25, 50, 100, in ``FWP_JSON``) has no such gap, so every request sends ``fwp_per_page=100`` (or the
  caller's valid value) and rows are numbered ``(page - 1) * per_page + 1`` from the pager's own ``per_page``.
- A filter value the site does not have answers 200 "No results found" with the real count beside it; it is
  checked against the page's own facet values and reported as unknown, never as an empty category.
- A page past the end answers 200 with no rows and ``total_pages`` 0: reported.
"""

from __future__ import annotations

import html as html_lib
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport
from ._maker import NO_PRICE, NO_STORE

HOSTS = ("www.mapleleaf.ca", "mapleleaf.ca")
ORIGIN = "https://www.mapleleaf.ca"
# Every product of the site is Maple Leaf's; a product page names its sub-brands (Prime, Natural Selections)
# from its own tags, which a list card does not carry.
BRAND = "Maple Leaf"
PER_PAGE_OPTIONS = (10, 25, 50, 100)  # FWP_JSON per_page_options; the default 7/9 paging loses positions 8-9
DEFAULT_PER_PAGE = 100
FACETS = ("mlf_protein_type", "mlf_brand_type")

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Maple Leaf", limiter)

_PRODUCT = re.compile(r"^(?P<fr>/fr)?/(?:products|produits)/(?P<slug>[^/]+)/?$")
_LIST = re.compile(r"^(?P<fr>/fr)?/(?:products|produits)/?$")


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "list"
    path: str
    french: bool = False
    page: int = 1
    search: str = ""
    facets: tuple[tuple[str, str], ...] = ()
    ignored: tuple[str, ...] = ()
    per_page: int = DEFAULT_PER_PAGE


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = parts.path or "/"
    if path in ("/", "/fr", "/fr/"):  # the site's language-switch link: /fr/?mlf_product=<slug>
        slug = next((v.strip() for k, v in qs if k == "mlf_product" and re.fullmatch(r"[\w-]+", v.strip())), "")
        if slug:
            french = path.startswith("/fr")
            return Target("product", f"/{'fr/produits' if french else 'products'}/{slug}/", french)
        return None
    if found := _PRODUCT.match(path):
        return Target("product", path.rstrip("/") + "/", bool(found["fr"]))
    if found := _LIST.match(path):
        page, search, facets, ignored, per_page = 1, "", [], [], DEFAULT_PER_PAGE
        for key, value in qs:
            if key == "fwp_paged":
                page = int(value) if value.isdecimal() and int(value) > 0 else 1
            elif key == "fwp_per_page":
                if value.isdecimal() and int(value) in PER_PAGE_OPTIONS:
                    per_page = int(value)
                else:
                    ignored.append(f"fwp_per_page={value} (the site offers {', '.join(map(str, PER_PAGE_OPTIONS))}; "
                                   f"{DEFAULT_PER_PAGE} is used)")
            elif key == "fwp_search":
                search = " ".join(value.split())
            elif key.startswith("fwp_") and key[4:] in FACETS:
                if value.strip():
                    facets.append((key, ",".join(v.strip() for v in value.split(",") if v.strip())))
            elif key.startswith("fwp_"):
                ignored.append(f"{key} (the site has no such facet)")
        return Target("list", path.rstrip("/") + "/", bool(found["fr"]), page, search, tuple(facets), tuple(ignored), per_page)
    return None


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- shared helpers


_text = _maker.text


def _tidy(text: str) -> str:
    text = re.sub(r"\s+([®™’'.,:;)])", r"\1", text)
    text = re.sub(r"([’'(])\s+", r"\1", text)
    return html_lib.unescape(text).replace("\xa0", " ").strip()


# ---------------------------------------------------------------- product

# the French template's allergen items: "Contient: lait", and a may-contain line with or without its colon
_ALLERGEN = re.compile(r"(?i)^(?:(?:contient|contains)\s*:|(?:peut contenir|may contain)\b)")
# "Fat / Lipides 20 g", "Fat / Lipides <0.5 g": the name, then the amount as printed (read strictly later)
_ROW = re.compile(r"^(?P<name>.+?)\s+(?P<amount>[<≤]?\s*\d[\d.,]*\s*[a-zA-Zµ]*)$")


def parse_label(label) -> tuple[str | None, float | None, list[Nutrient], list[str]]:
    """(serving size, calories, nutrients, notes) of ``.wp-nutrition-label``, English names only."""
    serving = None
    for div in label.find_all("div", recursive=False):
        text = _text(div)
        if re.match(r"(?i)per\b", text):
            serving = text
            break
    calories = None
    calorie_note = None
    nutrients: list[Nutrient] = []
    seen: set[Nutrient] = set()
    duplicates: list[str] = []
    for row in label.find_all("div", class_="cf"):
        if row.find_parent("div", class_="small") is not None or "small" in (row.get("class") or []):
            continue
        sub = row.select_one(".subhead")
        if sub is not None:
            found = re.match(r"(?i)calories\s+(.*)$", _text(sub))
            if found:
                calories = _maker.calories_of(found.group(1))
                if calories is None and found.group(1).strip():
                    calorie_note = f"Calories are given as {found.group(1).strip()!r}, which is not a plain amount."
            continue
        left = row.select_one("span.f-left") or row.find("span")
        text = _text(left).lstrip("+ ").strip()
        if not text:
            continue
        dv_text = _text(row.select_one("span.f-right"))
        found = _ROW.match(text)
        name, amount_text = (found["name"], found["amount"]) if found else (text, "")
        row_ = _maker.nutrient(_maker.english(name), amount_text, dv_text, sign=True)
        if row_ in seen:
            duplicates.append(row_.name)
            continue
        seen.add(row_)
        nutrients.append(row_)
    notes = ["The label is bilingual; English names are shown."]
    if calorie_note:
        notes.append(calorie_note)
    if duplicates:
        notes.append("The site's label lists " + ", ".join(dict.fromkeys(duplicates)) + " twice, identically; shown once.")
    return serving, calories, nutrients, notes


def _ld_sku(soup) -> str | None:
    sku = str(_maker.json_ld_product(soup).get("sku") or "").strip()  # one page writes " 63100426788"
    return sku or None


def _ingredient_paragraphs(article) -> str | None:
    """The paragraphs of the tab its button calls "Ingredients" (some English pages: the main item, then "In a
    breading of: ...", "Stuffed with: ... Contains: soy, milk, wheat."), without the page's italic "Refer to the
    package" disclaimer."""
    for item in article.select("li.mlf-tab__item[data-tab-id]"):
        if re.match(r"(?i)ingr[eé]dients?\b", _text(item)):
            tab = article.select_one(f'.wp-block-mlf-tab-content[data-tab-id="{item["data-tab-id"]}"]')
            if tab is None:
                return None
            parts = []
            for p in tab.select("p.wp-block-paragraph"):
                em = p.find("em")
                if em is not None and _text(em) == _text(p):
                    continue
                if _tidy(_text(p)):
                    parts.append(_tidy(_text(p)))
            return " ".join(parts) or None
    return None


def _label_image(article) -> str | None:
    """URL of the Nutrition Facts image in a tab that holds one (the French template), else None."""
    for tab in article.select(".wp-block-mlf-tab-content"):
        for img in tab.find_all("img"):
            srcset = str(img.get("data-srcset") or img.get("srcset") or "").split(",")[0].split()
            url = srcset[0] if srcset else str(img.get("data-src") or img.get("src") or "")
            if url.startswith("http"):
                return html_lib.unescape(url)
    return None


def render_product_page(page_html: str, slug: str, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    article = soup.select_one("article.mlf_product")
    h1 = article.select_one("h1.entry-title") if article is not None else None
    name = _tidy(_text(h1))
    if article is None or not name:
        raise SourceError(
            f"Maple Leaf's page for {slug!r} has no product block (article.mlf_product with a title); the layout "
            "may have changed, so nothing is rendered rather than a blank product"
        )
    brands, types = [], []
    for a in article.select(".product-header__tags a[href]"):
        label = _text(a)
        if "fwp_mlf_brand_type" in a["href"]:
            brands.append(label)
        elif "fwp_mlf_protein_type" in a["href"]:
            types.append(label)
    sizes = [_text(s) for s in article.select(".wp-block-mlf-pack-numbers-single span") if _text(s)]
    size = ", ".join(sizes) or None
    sku = _ld_sku(soup)
    paragraphs = [_tidy(_text(p)) for p in article.select(".entry-content > p.wp-block-paragraph") if _text(p)]
    claims = [_text(s) for s in article.select(".standards-block__item:not(.standards-block__item--pack-number)") if _text(s)]
    ingredient_list = article.select_one(".wp-block-tk-product-ingredients-block")
    ingredients = None
    allergens = None
    if ingredient_list is not None:
        parts = [_text(li) for li in ingredient_list.select("li li")]
        ingredients = ", ".join(p.strip(" ,") for p in parts if p.strip(" ,")) or None
    else:  # the French template: a plain list in the first tab
        items = [_tidy(_text(li)) for li in article.select(".wp-block-mlf-tab-content ul.wp-block-list li")]
        allergen_items = [i for i in items if _ALLERGEN.match(i)]
        # kept as the label words it: a bare "lait" would not say whether it is a Contains or a May contain
        allergens = ". ".join(i.rstrip(". ") for i in allergen_items) + "." if allergen_items else None
        ingredients = ", ".join(i.strip(" ,") for i in items if i.strip(" ,") and i not in allergen_items) or None
        if not items:  # an English page whose Ingredients tab is paragraphs, its Contains statement among them
            ingredients = _ingredient_paragraphs(article)
    details = {"Sold here": NO_PRICE, "UPC": "not given by mapleleaf.ca (its SKU below is a site code, not a UPC)"}
    if sku:
        details["Site SKU (not a UPC)"] = sku
    if types:
        details["Category"] = ", ".join(types)
    if claims:
        details["Claims"] = ", ".join(dict.fromkeys(claims))
    labels = article.select(".wp-nutrition-label")
    record = None
    unreadable = None
    if labels:
        serving, calories, nutrients, notes = parse_label(labels[0])
        if len(labels) > 1:
            notes.append(f"The page carries {len(labels)} labels; the first is shown.")
        record = _maker.label_record(
            name=name, brand=", ".join(brands) or None, size=size, code=None, serving=serving, calories=calories,
            nutrients=nutrients, ingredients=ingredients, allergens=allergens, source="Maple Leaf",
            via="mapleleaf.ca product page (HTML)", ids={"slug": slug}, notes=notes,
        )
        if record is None:
            unreadable = "its Nutrition Facts label could not be read (no calories or nutrient rows)"
    if not labels:
        image_url = _label_image(article)
        if image_url:
            unreadable = (f"publishes its Nutrition Facts only as an image ({image_url}), which carries no text and "
                          "is not read here")
    if record is None and ingredients is None and allergens is None and unreadable is None:
        details["Label"] = "this product's page carries no ingredients or Nutrition Facts"
    return render_product(
        record, url=url, name=name, brand=", ".join(brands) or None, size=size, ingredients=ingredients,
        allergens=_maker.allergens_from(ingredients, allergens), description="\n\n".join(paragraphs) or None,
        details=details,
        source="Maple Leaf", label_unreadable=unreadable, priced=False,
    )


# ---------------------------------------------------------------- listing


def _fwp_json(page_html: str) -> dict | None:
    return _maker.inline_json(page_html, "window.FWP_JSON = ")


def _facet_values(data: dict) -> dict[str, set[str]]:
    out = {}
    facets = (data.get("preload_data") or {}).get("facets") or {}
    for name in FACETS:
        out[name] = set(re.findall(r'data-value="([^"]*)"', str(facets.get(name) or "")))
    return out


def _page_url(target: Target, page: int) -> str:
    query = [f"{key}={quote(value, safe=',')}" for key, value in target.facets]
    if target.search:
        query.append(f"fwp_search={quote(target.search)}")
    query.append(f"fwp_per_page={target.per_page}")
    query.append(f"fwp_paged={page}")
    return f"{ORIGIN}{target.path}?" + "&".join(query)


def _request_url(target: Target) -> str:
    query = [f"{key}={quote(value, safe=',')}" for key, value in target.facets]
    if target.search:
        query.append(f"fwp_search={quote(target.search)}")
    query.append(f"fwp_per_page={target.per_page}")
    if target.page > 1:
        query.append(f"fwp_paged={target.page}")
    return f"{ORIGIN}{target.path}?" + "&".join(query)


def render_list_page(page_html: str, target: Target) -> dict:
    data = _fwp_json(page_html)
    pager = ((data or {}).get("preload_data") or {}).get("settings", {}).get("pager") if data else None
    if not isinstance(pager, dict) or not isinstance(pager.get("total_rows"), int):
        return {"error": "Maple Leaf's product list gives no FacetWP pager (window.FWP_JSON.preload_data.settings.pager); "
                         "the layout may have changed, so nothing is rendered rather than an empty list"}
    soup = BeautifulSoup(page_html, "lxml")
    total = pager["total_rows"]
    known = _facet_values(data)
    for key, value in target.facets:
        name = key[4:]
        wanted = [v for v in value.split(",") if v]
        unknown = [v for v in wanted if known.get(name) and v not in known[name]]
        if unknown:
            valid = ", ".join(sorted(known[name]))
            return {"error": f"Maple Leaf has no {name.replace('mlf_', '').replace('_', ' ')} value "
                             f"{', '.join(repr(u) for u in unknown)} (the site would answer 'No results found'). "
                             f"Its values: {valid}"}
    rows: list[ListingRow] = []
    for card in soup.select(".search-list .product-card"):
        link = card.select_one("a.cover-link") or card.select_one("h5 a")
        if link is None or not link.get("href"):
            continue
        name = _tidy(_text(card.select_one("h5 a")) or str(link.get("aria-label") or ""))
        notes = []
        sku = card.select_one("[data-bv-product-id]")
        if sku is not None and sku.get("data-bv-product-id"):
            notes.append(f"site SKU {str(sku['data-bv-product-id']).strip()} (not a UPC)")
        rows.append(ListingRow(name=name or "-", url=str(link["href"]), brand=BRAND, notes=notes))
    page = target.page
    shown_page = pager.get("page")
    if isinstance(shown_page, int) and shown_page != page and rows:
        return {"error": f"Maple Leaf answered page {shown_page} for the page {page} asked; not rendering it as page {page}"}
    if rows and pager.get("per_page") != target.per_page:
        return {"error": f"Maple Leaf answered pages of {pager.get('per_page')} rows for fwp_per_page={target.per_page}; "
                         "the site's paging has changed, so the row numbers would be wrong"}
    if len(rows) > target.per_page:
        return {"error": f"Maple Leaf returned {len(rows)} rows for pages of {target.per_page}"}
    if not rows:
        if page > 1:  # past the end the site answers 200 with no cards and a total of 0
            return {"error": f"Maple Leaf has no page {page} of this list (it answers 200 with no products and a "
                             f"count of {total}, which is not an empty list). Page 1: {_page_url(target, 1)}"}
        note = "No product matches this search." if target.search else "No product matches this filter."
        first_row, next_url = 1, None
    else:
        note = None
        first_row = (page - 1) * target.per_page + 1
        next_url = _page_url(target, page + 1) if first_row + len(rows) - 1 < total else None
    notes = ["The listing gives no UPC; each card's site SKU is a site code, not a UPC."]
    if target.search:
        notes.append("Search is the site's own (FacetWP, relevance order).")
    if target.ignored:
        notes.append("Not applied: " + "; ".join(target.ignored) + ".")
    if note:
        notes.append(note)
    title = "Maple Leaf products" + (f": search {target.search}" if target.search else "")
    for key, value in target.facets:
        title += f" ({key[4:].replace('mlf_', '').replace('_', ' ')}: {value})"
    listing = Listing(
        title=title, kind="search" if target.search else "category",
        source="Maple Leaf Foods (mapleleaf.ca product list, FacetWP)", store=NO_STORE, rows=rows, total=total,
        page=page, first_row=first_row, next_url=next_url, notes=notes, query=target.search or None, priced=False,
    )
    return {"content": render_listing(listing)}


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    request_url = ORIGIN + quote(target.path, safe="/-_.~%") if target.kind == "product" else _request_url(target)
    try:
        # WordPress answers an unknown product slug with a 301 to its guess: an error naming it, never read
        resp = await _maker.get_same_page(
            transport, request_url, hosts=HOSTS, label="Maple Leaf", where="Maple Leaf", deadline=deadline,
            browser_solver=browser_solver)
        if resp.status_code == 404:
            return {"error": f"Maple Leaf has no {'product' if target.kind == 'product' else 'page'} at {request_url} (HTTP 404)"}
        if resp.status_code >= 400:
            return {"error": f"Maple Leaf answered HTTP {resp.status_code} for {request_url}"}
        if target.kind == "product":
            return {"content": render_product_page(resp.text or "", target.path.strip("/").rsplit("/", 1)[-1], request_url)}
        return render_list_page(resp.text or "", target)
    except SourceError as exc:
        log(f"mapleleaf {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("mapleleaf", frozenset(HOSTS), matches, handle))
