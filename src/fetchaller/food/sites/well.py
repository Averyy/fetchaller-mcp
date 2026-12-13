"""Well.ca (well.ca): product, category, brand and search pages of its own server-rendered store.

Measured 2026-12-07 with plain wafer, no challenge (the AWS WAF script in the page is never executed). The
platform is custom PHP (``index.php?main_page=...``, ``ajax_index.php``); pages are HTML with the data in
the markup and a few inline scripts. English and French (``/fr/``, with ``/fr/produits/`` for products).

- **Product** ``/products/<slug>_<id>.html``: price in the Offer microdata (``itemprop="price"`` /
  ``availability``), size and subtitle in ``.product-info__subtitle``, brand link, tab panes (Description, Features,
  Ingredients, Shipping & Returns) and the Nutrition Facts as an inline ``nutritionLabel({...})`` jQuery
  plugin call (values, units, daily-value bases and ``show*`` flags). There is no UPC anywhere in the page
  (no gtin/upc/barcode in the JSON-LD or the markup), so it is printed as "-". Supplements carry their
  medicinal ingredients as the Ingredients pane text and no Nutrition Facts.
- **Category** ``/categories/<slug>_<id>.html`` (the slug is ignored, the id decides), **brand**
  ``/brand/<slug>.html`` and **search** ``/searchresult.html?keyword=`` (also the site's
  ``/index.php?main_page=advanced_search_result&keyword=``): 32 rows a page, the grid in
  ``#categories_main_content`` with the site's own ``data-total``.

Traps, each of which fails by rendering something plausible:

- **``?page=N`` is ignored by a plain GET.** Page 2 of a category or search answered page 1's rows (32 of
  32 the same; search ranking even reshuffled 4), because the site's infinite scroll loads later pages from
  ``/ajax_index.php?main_page=<category_leaf|brands|search>&action=update_product_grid&page=N`` (JSON
  ``{"body": "<grid html>"}``). That endpoint is read for page 2 and up. ``last_level_category`` comes from
  the page's own ``#panelCategoryFilter`` test (0 when the panel has any content, even a leaf's hidden
  button; 1 when it is empty): a wrong value, or none, answers an empty grid, so a category page past
  page 1 first reads page 1. A brand's ``brand_id`` comes from its page the same way.
- **An unknown category id answers 200** with the home page's canonical and ``data-total="0"``; an unknown
  product 301s to ``error404``. Both are errors. A page past the end answers an empty grid.
- **Search ranks and is fuzzy** ("cheerios" returns Care Bears "Cheer"): the listing marks rows with none of
  the query words. Each page is its own ranking, so rows can repeat across pages.
- **Rows with options** ("Select Size") show the lead option's price, or a range across them ("$29.97 -
  $29.99"), which is said; a **sold-out** row is marked.
- **The subtitle has two slots**, a descriptor and the size ("Healthy Grains Bars" + "5 Count", "Ages 3+" +
  "25 Count", "8 Inches" + nothing). Reading only the first lost the size and showed "Healthy Grains Bars" as
  one. Only an amount with a weight or volume unit, or a count, is the size; other text is the subtitle.
- **Nutrition daily values are bases**, not percentages (``useBaseValueFor2018LabelAndNotDVPercentage``):
  % = value / (base * calories / 2000). A base of 0 draws "0%" on the site whatever the value, so a
  percentage is given only for a positive base (or a zero value) and otherwise "-".
- Prices are national, one price in CAD (ships from Guelph and Calgary); no store is selected.
"""

from __future__ import annotations

import html as html_lib
import json
import math
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import FoodRecord, Nutrient, label_is_complete, macro_of, missing_macros
from ..page import SiteHandler, register
from ..product import Offer, render_product
from ._http import Transport

HOSTS = ("well.ca", "www.well.ca")
ORIGIN = "https://well.ca"
PAGE_SIZE = 32  # rows in the site's grid page
SORTS = ("name_asc", "name_desc", "price_asc", "price_desc", "popularity_desc", "rating_desc", "date_desc",
         "date_asc")
STORE = "Well.ca online: one national price in CAD, shipped from Guelph and Calgary (no store is selected)"

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Well.ca", limiter)

_PRODUCT = re.compile(r"^/(?P<fr>fr/)?(?:products|produits)/(?:[^/]*_)?(?P<id>\d+)\.html$")
_CATEGORY = re.compile(r"^/(?P<fr>fr/)?categories/(?:(?P<slug>[^/]*?)_)?(?P<id>\d+)\.html$")
_BRAND = re.compile(r"^/(?P<fr>fr/)?brand/(?P<slug>[^/]+)\.html$")
_SEARCH = re.compile(r"^/(?P<fr>fr/)?(?:searchresult\.html|index\.php)$")


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "brand" | "search" | "unserved"
    ident: str = ""  # product id, category id, brand slug
    slug: str = ""
    query: str = ""
    page: int = 1
    sort: str = ""
    french: bool = False
    problem: str | None = None
    notes: tuple[str, ...] = ()

    @property
    def site(self) -> str:
        return ORIGIN + ("/fr" if self.french else "")


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        qs = parse_qs(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in HOSTS:
        return None
    path = unquote(parts.path or "/")
    notes: list[str] = []
    if found := _PRODUCT.match(path):
        return Target("product", ident=found["id"], slug=path, french=bool(found["fr"]))
    search = _SEARCH.match(path)
    if search and path.endswith("index.php") and (qs.get("main_page") or [""])[0] != "advanced_search_result":
        return None
    found = None if search else (_CATEGORY.match(path) or _BRAND.match(path))
    if not (search or found):
        return None
    page = 1
    raw_page = (qs.get("page") or [""])[0]
    if raw_page:
        if not raw_page.isdecimal():
            return Target("unserved", problem=f"page={raw_page!r} is not a page number; pages count from 1")
        page = max(int(raw_page), 1)  # the site's own "First" link is page=0
    sort = (qs.get("sort") or [""])[0]
    if sort and sort not in SORTS:
        notes.append(f"sort={sort!r} is not one of the site's sorts ({', '.join(SORTS)}) and is not applied.")
        sort = ""
    keep = {"page", "sort", "keyword", "search_flag", "main_page"}
    ignored = sorted(k for k in qs if k not in keep)
    if ignored:
        notes.append(f"The URL's {', '.join(ignored)} parameter{'s' if len(ignored) > 1 else ''} (filter) "
                     f"{'are' if len(ignored) > 1 else 'is'} not applied.")
    french = bool((search or found)["fr"])
    if search:
        query = " ".join(((qs.get("keyword") or [""])[0]).split())
        if not query:
            return Target("unserved", problem="a Well.ca search needs a keyword (/searchresult.html?keyword=...)")
        return Target("search", query=query, page=page, sort=sort, french=french, notes=tuple(notes))
    if _CATEGORY.match(path):
        return Target("category", ident=found["id"], slug=found["slug"] or "", page=page, sort=sort,
                      french=french, notes=tuple(notes))
    return Target("brand", ident=found["slug"], slug=found["slug"], page=page, sort=sort, french=french,
                  notes=tuple(notes))


def matches(url: str) -> bool:
    return parse_url(url) is not None


# ---------------------------------------------------------------- transport


async def _page(url: str, *, deadline: float, browser_solver, where: str, referer: str | None = None,
                ajax: bool = False) -> str:
    headers = None
    if ajax:
        headers = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/javascript, */*; q=0.01",
                   "Referer": referer or ORIGIN + "/"}
    resp = await transport.get(url, deadline=deadline, browser_solver=browser_solver, where=where, headers=headers)
    if resp.status_code == 404:
        raise NotFoundError(url)
    if resp.status_code >= 400:
        raise SourceError(f"{where} answered HTTP {resp.status_code} for {url}")
    return resp.text or ""


class NotFoundError(SourceError):
    pass


# ---------------------------------------------------------------- text helpers


def _clean(text: str | None) -> str:
    return " ".join(html_lib.unescape(text or "").replace("\xa0", " ").split())


def _money(value) -> str | None:
    """"$3.99" from a number or a price text: "3.9900", "$1,299.99" (thousands) or "12,99 $" (French decimal)."""
    text = re.sub(r"[^\d.,]", "", str(value if value is not None else ""))
    if "," in text and "." in text:
        text = text.replace(",", "")
    elif re.search(r",\d{2}$", text):
        text = text.replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        return f"${float(text):.2f}"
    except ValueError:
        return None


_NOISE = {"Click here for more information", "Cliquez ici pour plus d'informations"}

# A package size: an amount with a weight or volume unit ("5 x 30 g", "2x50 g", "473 mL") or a count
# ("12 Count", "180 Capsules", "60 Veggie Capsules"). The subtitle slot also holds ages ("Ages 3+"), a toy's
# height ("8 Inches"), clothing sizes and product-line names ("Healthy Grains Bars"), which are not sizes.
_AMOUNT = r"\d+(?:[.,]\d+)?"
_SIZE = re.compile(
    rf"(?:{_AMOUNT}\s*[x×]\s*)?{_AMOUNT}\s*(?:k?g|mg|mcg|µg|lbs?|oz|fl\.?\s?oz|[mcd]?l)"
    rf"|(?:{_AMOUNT}\s*[x×]\s*)?\d+\s+(?:[a-zé-]+\s+)?(?:count|ct|pack|pk|pcs|pieces?|capsules?|caps|vcaps|"
    r"softgels?|tablets?|tabs|caplets?|gummies|chews|lozenges|bars?|bags?|sachets?|packets?|pouches|pods?|"
    r"cups?|cans?|bottles?|sticks?|servings?|units?|rolls?|sheets?|wipes|comprimés|gélules|unités)",
    re.I,
)


def _size(slots) -> tuple[str | None, str | None]:
    """(size, subtitle) of the site's subtitle slots: a product page has two spans, a descriptor then the size
    (either may be empty: "8 Inches" + "", "" + "12 Count", "Healthy Grains Bars" + "5 Count"); a grid row
    has a div for each filled one, the first ending in a " |" separator when both are. The size is the slot
    that reads as one; the other text is the subtitle."""
    texts = [t for t in (_clean(s).strip("| ").strip() for s in slots) if t]
    size = next((t for t in reversed(texts) if _SIZE.fullmatch(t)), None)
    return size, "; ".join(t for t in texts if t != size) or None


def _pane_text(pane) -> str:
    for tag in pane.select("script, style, #nutrition"):
        tag.decompose()
    lines = [line for line in (_clean(raw) for raw in pane.get_text("\n").split("\n")) if line]
    # the pane's own list items read as a list
    items = {_clean(li.get_text(" ")) for li in pane.select("li")}
    lines = [line for line in lines if line not in _NOISE]
    out = [f"- {line}" if line in items else line for line in lines]
    return "\n".join(out)


# ---------------------------------------------------------------- nutrition label (the page's nutritionLabel plugin)

# name, value key, default unit, daily-value base key, plugin default for show<N>, default for showDaily<N>
_NUTRIENTS = (
    ("Total Fat", "TotalFat", "g", "dailyValueTotalFat", True, True),
    ("Saturated Fat", "SatFat", "g", "dailyValueSatFat", True, True),
    ("Trans Fat", "TransFat", "g", "dailyValueTransFat", True, True),
    ("Polyunsaturated Fat", "PolyFat", "g", None, False, False),
    ("Monounsaturated Fat", "MonoFat", "g", None, False, False),
    ("Cholesterol", "Cholesterol", "mg", "dailyValueCholesterol", True, True),
    ("Sodium", "Sodium", "mg", "dailyValueSodium", True, True),
    ("Total Carbohydrate", "TotalCarb", "g", "dailyValueCarb", True, True),
    ("Fibre", "Fibers", "g", "dailyValueFiber", True, True),
    ("Sugars", "Sugars", "g", "dailyValueSugar", True, False),
    ("Sugar Alcohol", "SugarAlcohol", "g", None, False, False),
    ("Added Sugars", "AddedSugars", "g", "dailyValueAddedSugars", True, True),
    ("Protein", "Proteins", "g", "dailyValueProtein", True, True),
    ("Vitamin D", "VitaminD", "mcg", "dailyValueVitaminD", True, True),
    ("Calcium", "Calcium", "mg", "dailyValueCalcium", True, True),
    ("Iron", "Iron", "mg", "dailyValueIron", True, True),
    ("Potassium", "Potassium_2018", "mg", "dailyValuePotassium_2018", True, True),
    ("Vitamin A", "VitaminA", "mcg", "dailyValueVitaminA", True, True),
    ("Vitamin C", "VitaminC", "mg", "dailyValueVitaminC", True, True),
    ("Folate", "Folate", "mg", "dailyValueFolate", True, True),
    ("Magnesium", "Magnesium", "mg", "dailyValueMagnesium", True, True),
    ("Niacin", "Niacin", "mg", "dailyValueNiacin", True, True),
    ("Phosphorus", "Phosphorus", "mg", "dailyValuePhosphorus", True, True),
    ("Riboflavin", "Riboflavin", "mg", "dailyValueRiboflavin", True, True),
    ("Selenium", "Selenium", "mcg", "dailyValueSelenium", True, True),
    ("Thiamine", "Thiamine", "mg", "dailyValueThiamine", True, True),
    ("Vitamin B12", "VitaminB12", "mcg", "dailyValueVitaminB12", True, True),
    ("Vitamin B6", "VitaminB6", "mg", "dailyValueVitaminB6", True, True),
    ("Vitamin E", "VitaminE", "mg", "dailyValueVitaminE", True, True),
    ("Zinc", "Zinc", "mg", "dailyValueZinc", True, True),
    ("Caffeine", "Caffeine", "mg", None, True, False),
)
# a vitamin or mineral's unit is read from ``unit<N>_base`` in the plugin; the macros from ``unit<N>``
_BASE_UNITS = {"VitaminD", "Calcium", "Iron", "Potassium_2018", "VitaminA", "VitaminC", "Folate", "Magnesium",
               "Niacin", "Phosphorus", "Riboflavin", "Selenium", "Thiamine", "VitaminB12", "VitaminB6", "VitaminE",
               "Zinc"}


def _unit(raw, default: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return default
    first = re.search(r"<span[^>]*>([^<]*)</span>", raw)
    text = first.group(1) if first else re.sub(r"<[^>]+>", "", raw)
    text = html_lib.unescape(text).strip()
    return {"μg": "mcg", "µg": "mcg", "ug": "mcg"}.get(text, text) or default


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def read_label(page_html: str) -> dict | None:
    """The nutritionLabel({...}) settings object, or None when the page has none."""
    found = re.search(r"nutritionLabel\(\s*\{", page_html)
    if not found:
        return None
    # the French page marks translated strings with /*<sl:translate>*/ comments, which JSON does not allow
    text = re.sub(r"/\*.*?\*/", "", page_html[found.end() - 1:found.end() + 30000], flags=re.S)
    try:
        obj, _ = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def label_record(settings: dict, *, name: str, brand: str | None, size: str | None, sku: str,
                 ingredients: str | None, allergens: str | None, notes: list[str]) -> FoodRecord | None:
    calories = _num(settings.get("valueCalories"))
    serving_text = _clean(re.sub(r"<[^>]+>", "", re.sub(r"(?s)<span class=\"sr-only\">.*?</span>", "",
                                                       str(settings.get("textServingSize") or ""))))
    serving_text = re.sub(r"^(Serving size|Portion)\s*:\s*", "", serving_text, flags=re.I)
    if not serving_text and settings.get("valueServingSizeUnit"):
        serving_text = _clean(f"{settings.get('valueServingSize') or ''} {settings['valueServingSizeUnit']}")
    grams = re.search(r"(\d+(?:\.\d+)?)\s*(?:g|gr|grams?)\b", serving_text, re.I)
    intake = _num(settings.get("calorieIntake")) or 2000.0
    base_mode = settings.get("useBaseValueFor2018LabelAndNotDVPercentage") is True
    nutrients: list[Nutrient] = []
    for label, key, default_unit, dv_key, show_default, daily_default in _NUTRIENTS:
        shown = settings.get(f"show{key}", show_default)
        value = _num(settings.get(f"value{key}"))
        if shown is not True or value is None:
            continue
        raw_unit = settings.get(f"unit{key.split('_')[0]}_base") if key in _BASE_UNITS else None
        raw_unit = raw_unit or settings.get(f"unit{key.split('_')[0]}")
        unit = _unit(raw_unit, default_unit)
        percent = None
        daily = settings.get(f"showDaily{'Protein' if key == 'Proteins' else key}", daily_default)
        base = _num(settings.get(dv_key)) if dv_key else None
        if daily is True and base_mode and base is not None:
            if base > 0:
                percent = float(round(value / (base * intake / 2000.0) * 100))
            elif value == 0:
                percent = 0.0
        label = _clean(settings.get("textFibers")) if key == "Fibers" and settings.get("textFibers") else label
        nutrients.append(Nutrient(name=label, amount=value, unit=unit, percent_dv=percent))
    if calories is None and not nutrients and not serving_text:
        return None
    # A macro the plugin does not show is a "-" row, so the label says which one it lacks.
    given = {macro_of(n.name) for n in nutrients}
    nutrients += [Nutrient(m, None, "", None) for m in missing_macros(nutrients) if m not in given]
    if not base_mode and any(settings.get(k) for k in ("dailyValueSodium", "dailyValueCalcium")):
        notes.append("This label's daily values are in a mode this reader does not convert; % Daily Value is not given.")
    return FoodRecord(
        upc="", gtin14="", name=name, brand=brand, size=size, serving_size=serving_text or None,
        serving_grams=float(grams.group(1)) if grams else None, calories=calories, nutrients=nutrients,
        ingredients=ingredients, allergens_text=allergens, source="Well.ca", source_ids={"sku": sku},
        fetched_via="well.ca product page (nutritionLabel settings)",
        label_complete=label_is_complete(serving_text or None, calories, nutrients),
        notes=notes,
    )


# ---------------------------------------------------------------- product page


_CONTAINS = re.compile(r"(?im)^\s*((?:contains|may contain|contient|peut contenir)\b.*)$")


def split_ingredients(text: str) -> tuple[str | None, str | None]:
    """(ingredients, allergen statements) of the Ingredients pane."""
    lines = [line for line in text.split("\n") if line.strip()]
    ing = [line for line in lines if not _CONTAINS.match(line.lstrip("- "))]
    allergens = [line.lstrip("- ") for line in lines if _CONTAINS.match(line.lstrip("- "))]
    return (" ".join(ing) or None), (" ".join(allergens) or None)


def parse_product(page_html: str, target: Target, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    title_el = soup.select_one("h1.product-info__title")
    if title_el is None:
        raise SourceError(f"Well.ca product page {url} carries no product title (not a product page, or the layout changed)")
    name = _clean(title_el.get_text())
    brand_el = soup.select_one("a.product-info__brand")
    brand = _clean(brand_el.get_text()) if brand_el else None
    size, not_size = _size(x.get_text() for x in soup.select(".product-info__subtitle span"))

    price_box = soup.select_one(".product-info__price")
    price = was = None
    if price_box is not None:
        new = price_box.select_one(".new_price")
        old = price_box.select_one(".old_price")
        plain = price_box.select_one(".price")
        micro = price_box.select_one('[itemprop="price"]') or soup.select_one('[itemprop="price"]')
        price = _money(micro.get_text()) if micro else _clean((new or plain).get_text() if (new or plain) else "")
        if new and old:
            was = _money(old.get_text())
    availability_raw = soup.select_one('[itemprop="availability"]')
    avail = (availability_raw.get("content") if availability_raw else None) or ""
    availability = {"InStock": "In stock", "SoldOut": "Sold out", "OutOfStock": "Out of stock",
                    "PreOrder": "Pre-order", "BackOrder": "Back-order"}.get(avail.rsplit("/", 1)[-1], avail or None)
    currency_el = soup.select_one('[itemprop="priceCurrency"]')
    currency = (currency_el.get("content") if currency_el else None) or "CAD"
    offer = Offer(price=price, was_price=was, store=STORE, availability=availability, currency=currency)

    sku_match = re.search(r"_(\d+)\.html", url)
    sku = sku_match.group(1) if sku_match else target.ident
    details = {"UPC": "-", "Item number (SKU)": sku}
    if not_size:
        details["Subtitle"] = not_size  # the slot that holds the size, here holding something else
    ld = soup.select_one('script[type="application/ld+json"]')
    rating = None
    if ld:
        try:
            data = json.loads(ld.string or "")
            agg = data.get("aggregateRating") if isinstance(data, dict) else None
            if isinstance(agg, dict) and agg.get("ratingCount"):
                rating = f"{round(float(agg['ratingValue']), 1)} from {agg['ratingCount']} review(s)"
        except (ValueError, TypeError):
            rating = None
    if rating:
        details["Rating"] = rating
    cats = re.findall(r"&quot;category\d?&quot;:&quot;([^&]*(?:&amp;[^&]*)*?)&quot;", page_html)
    cats = [html_lib.unescape(c) for c in cats if c]
    if cats:
        details["Category"] = " > ".join(dict.fromkeys(cats))

    tab_names = {}
    for a in soup.select("ul.product-info__tabs a"):
        tab_names[(a.get("href") or "").lstrip("#")] = _clean(a.get_text())
    ingredients_text = allergens = None
    description = features = None
    extra: dict[str, str] = {}
    for pane in soup.select("div.tab-pane"):
        pid = (pane.get("id") or "").removeprefix("pills-")
        heading = tab_names.get(pid) or pid.title()
        if pid == "description":
            highlights = [_clean(i.get("title") or i.get("alt")) for i in pane.select("img.img-highlight")]
            for img in pane.select("img"):
                img.decompose()
            text = _pane_text(pane)
            text = "\n".join(line for line in text.split("\n") if line not in ("Highlights", "Points forts"))
            description = text or None
            if highlights:
                extra["Highlights"] = ", ".join(h for h in highlights if h)
        elif pid == "ingredients":
            ingredients_text, allergens = split_ingredients(_pane_text(pane))
        elif pid == "features":
            features = _pane_text(pane)
        else:
            text = _pane_text(pane)
            if text:
                extra[heading] = text
    notes: list[str] = []
    settings = read_label(page_html)
    record = None
    unreadable = None
    if settings is None:
        pass
    elif not settings:
        unreadable = "its Nutrition Facts data could not be parsed"
    else:
        record = label_record(settings, name=name, brand=brand, size=size, sku=sku, ingredients=ingredients_text,
                              allergens=allergens, notes=notes)
        if record is None:
            unreadable = "its Nutrition Facts data holds no values"
    sections: dict[str, str] = {}
    if features:
        sections["Features"] = features
    sections.update(extra)
    if target.french:
        details["Language"] = "French page (labels and tab names are the site's French text)"
    out = render_product(
        record, url=url, name=name, brand=brand, size=size, upc=None, ingredients=ingredients_text,
        allergens=allergens, offer=offer, description=description, details=details,
        extra_sections=sections, source="Well.ca", label_unreadable=unreadable,
    )
    return out


async def read_product(target: Target, *, deadline: float, browser_solver) -> dict:
    url = f"{ORIGIN}{target.slug}" if target.slug.startswith("/") else f"{ORIGIN}/products/_{target.ident}.html"
    try:
        text = await _page(url, deadline=deadline, browser_solver=browser_solver, where="Well.ca product page")
    except NotFoundError:
        return {"error": f"Well.ca has no product {target.ident} at {url} (HTTP 404; an unknown product is not an "
                         "empty page)"}
    try:
        return {"content": parse_product(text, target, url)}
    except SourceError as exc:
        return {"error": str(exc)}


# ---------------------------------------------------------------- listings


def _row_json(item) -> dict:
    """The ``productList.add({...})`` object the row's script carries (brand, category, price)."""
    for script in item.select("script"):
        found = re.search(r"productList\.add\(\s*\{", script.string or "")
        if found:
            try:
                obj, _ = json.JSONDecoder().raw_decode((script.string or "")[found.end() - 1:])
                return obj if isinstance(obj, dict) else {}
            except ValueError:
                return {}
    return {}


def parse_grid(markup: str) -> tuple[list[ListingRow], int | None, bool]:
    """(rows, the site's own total or None, whether the grid exists)."""
    soup = BeautifulSoup(markup, "lxml")
    grid = soup.select_one("#categories_main_content")
    if grid is None:
        return [], None, False
    total_raw = grid.get("data-total")
    total = int(total_raw) if isinstance(total_raw, str) and total_raw.isdecimal() else None
    rows: list[ListingRow] = []
    for item in grid.select("div.grid__item"):
        product = item.select_one("div.product-item")
        if product is None:
            continue
        link = product.select_one("a.product_grid_link")
        name_el = product.select_one(".product_grid_info_top_text_container")
        name = _clean(name_el.get_text()) if name_el else _clean((link or {}).get("aria-label", ""))
        price_box = product.select_one(".product_grid_price")
        price = was = None
        if price_box is not None:
            new, old = price_box.select_one(".product_grid_new_price"), price_box.select_one(".product_grid_original_price")
            if new and old:
                price, was = _clean(new.get_text()), _clean(old.get_text())
            else:
                price = _clean(price_box.get_text())
        action_el = product.select_one(".product-item-action")
        action = _clean(action_el.get_text()) if action_el else ""
        data = _row_json(item)
        notes: list[str] = []
        availability = None
        low = action.lower()
        if low in ("add to cart", "ajouter au panier"):
            availability = "Available (add to cart)"
        elif "sold out" in low or "épuisé" in low:
            availability = "Sold out"
        elif "coming soon" in low or "bientôt" in low:
            availability = "Coming soon"
        elif action:
            availability = action
            if low.startswith(("select", "choose", "choisir", "sélectionner")):
                # one figure is the lead option's; "$29.97 - $29.99" is the range across the options
                spread = price and re.search(r"\d\s*[-–]\s*\$?\s*\d", price)
                notes.append("has options (the price is the range across them)" if spread
                             else "has options (the price is the lead option's)")
        if data.get("id"):
            notes.append(f"id {data['id']}")
        size, not_size = _size(s.get_text() for s in product.select(".product_grid_info_subtitle"))
        if not_size:
            notes.append(f"subtitle: {not_size}")
        rows.append(ListingRow(
            name=name or "-", url=link.get("href") if link else None, price=price or None, was_price=was,
            size=size, brand=_clean(data.get("brand")) or None,
            availability=availability, notes=notes,
        ))
    return rows, total, True


def _query(params: dict[str, str]) -> str:
    return urlencode(params, quote_via=quote)


def page_url(target: Target, page: int) -> str:
    """A fetchable URL of ``page`` for this listing, in the form fetchaller reads."""
    params: dict[str, str] = {}
    if target.kind == "search":
        base = f"{target.site}/searchresult.html"
        params = {"keyword": target.query, "search_flag": "1"}
    elif target.kind == "category":
        base = f"{target.site}/categories/{target.slug + '_' if target.slug else ''}{target.ident}.html"
    else:
        base = f"{target.site}/brand/{target.ident}.html"
    if target.sort:
        params["sort"] = target.sort
    if page > 1:
        params["page"] = str(page)
    return base + (f"?{_query(params)}" if params else "")


def _title(markup: str, target: Target) -> str:
    h1 = BeautifulSoup(markup, "lxml").select_one("h1")
    name = _clean(h1.get_text()) if h1 else ""
    if target.kind == "search":
        return f"Well.ca search: {target.query}"
    return f"Well.ca {target.kind}: {name or target.slug or target.ident}"


def _unknown(markup: str, target: Target, total: int | None, rows: list) -> bool:
    """The soft 404: an unknown category or brand answers 200 with the home page's canonical and no products."""
    canonical = re.search(r'<link rel="canonical" href="([^"]*)"', markup)
    return not rows and (total in (0, None)) and bool(canonical) and canonical.group(1).rstrip("/").endswith(
        ("well.ca", "index.html", "index.php"))


def _build(rows: list[ListingRow], total: int | None, target: Target, *, title: str, source: str,
           notes: list[str]) -> dict:
    last = math.ceil(total / PAGE_SIZE) if total else None
    has_next = last is not None and target.page < last
    listing = Listing(
        title=title, kind="search" if target.kind == "search" else "category", source=source, store=STORE,
        rows=rows, total=total, page=target.page, page_size=PAGE_SIZE,
        next_url=page_url(target, target.page + 1) if has_next else None,
        notes=notes + list(target.notes), query=target.query if target.kind == "search" else None,
    )
    return {"content": render_listing(listing)}


def _lead_notes(target: Target) -> list[str]:
    notes = [
        f"{PAGE_SIZE} rows per page, the site's own page size.",
        "Well.ca gives no UPC for its products (shown as -). Prices are CAD; sale prices are shown as Was.",
    ]
    if target.sort:
        notes.append(f"Sorted by {target.sort}, the site's own sort.")
    else:
        notes.append("Rows are in the site's default order.")
    if target.kind == "search":
        notes.insert(0, "The search uses fuzzy matching, and each page is ranked afresh, so a row can repeat on "
                        "another page.")
    return notes


def _ajax_url(target: Target, page: int, extra: dict) -> str:
    if target.kind == "search":
        params = {"main_page": "search", "action": "update_product_grid", "keyword": target.query,
                  "page": str(page), "next_page": str(page)}
    elif target.kind == "category":
        params = {"main_page": "category_leaf", "action": "update_product_grid",
                  "current_category_id": target.ident, "page": str(page)}
    else:
        params = {"main_page": "brands", "action": "update_product_grid", "brand": target.ident,
                  "current_category_id": "0", "category": "0", "depth": "1", "page": str(page)}
    params.update(extra)
    if target.sort:
        params["sort"] = target.sort
    return f"{ORIGIN}/ajax_index.php?{_query(params)}"


def _referer(target: Target) -> str:
    if target.kind == "search":
        return f"{target.site}/searchresult.html?{_query({'keyword': target.query, 'search_flag': '1'})}"
    return page_url(Target(target.kind, ident=target.ident, slug=target.slug, french=target.french), 1)


async def read_listing(target: Target, *, deadline: float, browser_solver) -> dict:
    what = {"category": "category", "brand": "brand", "search": "search"}[target.kind]
    where = f"Well.ca {what} page"
    first_url = page_url(target, 1)
    extra: dict = {}
    first_markup = None
    first_rows: list[ListingRow] = []
    first_total = None
    need_first = target.page == 1 or target.kind in ("category", "brand")
    if need_first:
        try:
            first_markup = await _page(first_url, deadline=deadline, browser_solver=browser_solver, where=where)
        except NotFoundError:
            return {"error": f"Well.ca has no {what} at {first_url} (HTTP 404)"}
        first_rows, first_total, has_grid = parse_grid(first_markup)
        if not has_grid:
            if target.kind == "search" and "did not match any products" in first_markup:
                return _build([], 0, target, title=_title(first_markup, target),
                              source="Well.ca (searchresult page)",
                              notes=_lead_notes(target) + ["Well.ca's catalogue holds nothing matching this query."])
            return {"error": f"Well.ca {first_url} carries no product grid (not a listing page, or the layout changed)"}
        if _unknown(first_markup, target, first_total, first_rows):
            return {"error": f"Well.ca has no {what} at {first_url}: the site answers an unknown one with its home page "
                             "(HTTP 200), which is not an empty listing"}
        if target.kind == "category":
            panel = BeautifulSoup(first_markup, "lxml").select_one("#panelCategoryFilter")
            # the page's own test: $('#panelCategoryFilter').html().length > 0 ? 0 : 1 (a leaf category's panel
            # still holds a hidden button, so only an empty or absent panel gives 1)
            extra["last_level_category"] = "0" if panel is not None and panel.decode_contents() else "1"
        if target.kind == "brand":
            brand_id = re.search(r"brand_id:\s*(\d+)", first_markup)
            if brand_id:
                extra["brand_id"] = brand_id.group(1)
            elif target.page > 1:
                return {"error": f"Well.ca brand page {first_url} carries no brand_id, so its later pages cannot be read"}
    title = _title(first_markup, target) if first_markup else f"Well.ca search: {target.query}"
    source = {
        "category": "Well.ca (category page; later pages from ajax_index.php category_leaf)",
        "brand": "Well.ca (brand page; later pages from ajax_index.php brands)",
        "search": "Well.ca (searchresult page; later pages from ajax_index.php search)",
    }[target.kind]
    if target.page == 1:
        rows, total = first_rows, first_total
    else:
        last = math.ceil(first_total / PAGE_SIZE) if first_total else None
        if last is not None and target.page > last:
            return {"error": f"Well.ca's {what} {first_url} has no page {target.page}: {first_total} products on "
                             f"{last} pages of {PAGE_SIZE}"}
        raw = await _page(_ajax_url(target, target.page, extra), deadline=deadline, browser_solver=browser_solver,
                          where=f"Well.ca {what} page {target.page}", referer=_referer(target), ajax=True)
        try:
            body = json.loads(raw)["body"]
            if not isinstance(body, str):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise SourceError(f"Well.ca's grid feed for {what} page {target.page} did not answer with its JSON body") \
                from None
        rows, total, has_grid = parse_grid(body)
        if not has_grid or not rows:
            tail = f" ({first_total} products on {last} pages)" if first_total else ""
            return {"error": f"Well.ca's {what} {first_url} has no rows on page {target.page}{tail}; "
                             "past the last page the site answers an empty grid"}
        if first_total is not None:
            total = first_total
    if total is None:
        return {"error": f"Well.ca {first_url} gave rows but no total; not rendered as a complete listing"}
    return _build(rows, total, target, title=title, source=source, notes=_lead_notes(target))


# ---------------------------------------------------------------- entry point


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "unserved":
            return {"error": f"Well.ca: {target.problem}"}
        if target.kind == "product":
            return await read_product(target, deadline=deadline, browser_solver=browser_solver)
        return await read_listing(target, deadline=deadline, browser_solver=browser_solver)
    except SourceError as exc:
        log(f"well {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("well", frozenset(HOSTS), matches, handle))
