"""Activia Canada (www.activia.com/en-ca/, also activia.ca): product pages and category lists.

Measured 2026-12-07 with plain wafer, no challenge. Danone's Adobe Experience Manager site; activia.ca redirects
to ``www.activia.com/en-ca/``. Every read is one GET of a fully server-rendered page:

- **Product** ``/en-ca/all-products/<category>[/<sub>]/product/<key>/``: a content fragment ``article[code]`` carries
  the product's 12-digit ``code`` (the UPC-A; the check digit validates and the JSON-LD ``sku`` is the same), pack
  ``quantity`` and weight, the description, and ``nutritionalvalues`` (JSON, English / French names). The page's
  Nutrition Facts popover and Ingredients popover hold the label per **flavour**: a multi-flavour pack (12 x 100 g
  of four flavours) has one pack UPC and a label for each flavour, never one for the pack, so each is shown under
  its flavour. The data rows can hold nutrients the popover does not draw (vitamins A and D); they are shown.
  The serving line is the site's own ("Per 1 container (100 g)", also on a 650 g tub).
- **Category / all products** ``/en-ca/all-products/[<category>[/<sub>]/]``: ``section.cmp-contentfragmentlist`` has
  ``data-totalresults`` and one article per product (name, code, key, pack, link), all on the one page. The page's
  mega-menu repeats other products and the header search is a separate Algolia widget; neither is read.
  The site has no search page of its own.

The site sells nothing: no price, no store.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from bs4 import BeautifulSoup

from ... import ratelimit
from .._base import SourceError, log
from ..listing import Listing, ListingRow, render_listing
from ..models import Nutrient
from ..page import SiteHandler, register
from ..product import render_product
from . import _maker
from ._http import Transport

HOSTS = ("www.activia.com", "activia.com", "www.activia.ca", "activia.ca")
ORIGIN = "https://www.activia.com"
SOURCE = "Activia Canada"

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
transport = Transport("Activia Canada", limiter, max_size=6 * 1024 * 1024)

_CHILDREN = {"saturated fat", "trans fat", "fibre", "sugars"}


@dataclass(frozen=True)
class Target:
    kind: str  # "product" | "category" | "unserved"
    path: str = ""
    key: str = ""
    redirected: bool = False
    problem: str | None = None


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host not in HOSTS:
        return None
    segs = [s for s in parts.path.split("/") if s]
    redirected = host.endswith("activia.ca")
    if redirected and segs and segs[0].lower() in ("en", "fr"):
        # activia.ca's own addresses are /en/... and /fr/..., which it sends to /en-ca/ and /fr-ca/ on activia.com
        # (its /en-ca/ form is sent to a broken /en-ca-ca/).
        segs = [segs[0].lower() + "-ca", *segs[1:]]
    if len(segs) >= 2 and segs[0].lower() == "fr-ca" and "produit" in segs[1].lower():
        return Target("unserved", problem=(
            "the French (fr-ca) pages are not read; the same products are under "
            f"{ORIGIN}/en-ca/all-products/ (a product's key is the same in both languages' addresses)"))
    if len(segs) < 2 or segs[0].lower() != "en-ca" or segs[1] != "all-products":
        return None
    rest = segs[2:]
    if "product" in rest:
        at = rest.index("product")
        if at == len(rest) - 2 and at >= 1:
            return Target("product", path="/en-ca/all-products/" + "/".join(quote(s) for s in rest) + "/",
                          key=rest[-1], redirected=redirected)
        return None
    if len(rest) > 2:
        return None
    return Target("category", path="/en-ca/all-products/" + "".join(quote(s) + "/" for s in rest), redirected=redirected)


def matches(url: str) -> bool:
    return parse_url(url) is not None


_text = _maker.text


def _html_text(fragment: str | None) -> str:
    return " ".join(BeautifulSoup(html_lib.unescape(fragment or ""), "lxml").get_text(" ").split())


def _pack(quantity: str | None, weight: str | None) -> str | None:
    weight = (weight or "").replace("-", " ").strip()
    if not weight:
        return None
    try:
        count = float(quantity or "1")
    except ValueError:
        return weight
    return f"{int(count)} x {weight}" if count > 1 else weight


def _english(name: str) -> str:
    """"Fat / Lipides" -> "Fat"; "+ Trans fat / Trans" -> "Trans fat"; "Vitamin D /Vitamine D" (the shot's data
    spaces the slash on one side only) -> "Vitamin D"."""
    first = re.split(r"\s+/|/\s+", name.strip())[0]
    return re.sub(r"^\+\s*", "", " ".join(first.split())).strip()


def _same_nutrient(name: str) -> str:
    """A row's name for matching the page's data to its drawn label: "↳ Saturated" and "Saturated fat" alike."""
    name = re.sub(r"^[↳+\s]+", "", name.lower()).strip()
    name = re.sub(r"^total\s+|\s+fat$", "", name)
    return re.sub(r"(?<=[a-z]{3})s$", "", name)  # "Carbohydrates" / "Carbohydrate", "Sugars" / "Sugar"


def _data_blocks(values: dict) -> list[tuple[float | None, list[Nutrient]]]:
    """The page data's rows, one block per Calories row: (calories, nutrients). English names; no hierarchy."""
    blocks: list[tuple[float | None, list[Nutrient]]] = []
    for row in values.get("nutritionFacts") or []:
        if not isinstance(row, dict):
            continue
        name = _english(str(row.get("nutrient") or ""))
        if not name:
            continue
        amount = row.get("amount")
        value = float(amount) if isinstance(amount, (int, float)) and not isinstance(amount, bool) else None
        if name.lower() == "calories":
            blocks.append((value, []))
            continue
        if not blocks:
            blocks.append((None, []))
        unit = str(row.get("unit") or "")
        blocks[-1][1].append(Nutrient(name, value, "µg" if unit == "ug" else unit,
                                      _maker.percent_of(str(row.get("dailyValue") or ""))))
    return blocks


def _drawn_label(comp) -> tuple[str | None, float | None, list[Nutrient]]:
    """(serving line, calories, nutrients) of one flavour's Nutrition Facts as the page draws it. A % Daily
    Value cell that spans two rows (Saturated + Trans) is kept on the first, as every maker site's label gives it,
    and ``label_record`` says it covers both."""
    found = re.search(r"(Per\s.+?)\s*Calories", _text(comp))
    serving = found.group(1).strip() if found else None
    calories = None
    nutrients: list[Nutrient] = []
    for tr in comp.select("table tr"):
        cells = tr.find_all("td", recursive=False)
        if not cells:
            continue
        head = re.match(r"Calories\s+(\d+(?:[.,]\d+)?)", _text(cells[0]))
        if head:
            calories = float(head.group(1).replace(",", "."))
            continue
        spans = [_text(sp) for sp in cells[0].find_all("span")]
        if not spans or not spans[0]:
            continue
        name = re.sub(r"^\+\s*", "", spans[0])
        pct = _text(cells[1]) if len(cells) > 1 else ""
        pad = re.search(r"padding:\s*0 0 0 ([\d.]+)", str(cells[0].get("style") or ""))
        child = bool(pad and float(pad.group(1)) > 0)
        nutrients.append(_maker.nutrient(("↳ " if child else "") + name, spans[1] if len(spans) > 1 else "", pct))
    return serving, calories, nutrients


def _add_shared_rows(labels: list[tuple[str | None, str | None, float | None, list[Nutrient]]],
                     blocks: list[tuple[float | None, list[Nutrient]]]) -> list[str]:
    """Rows of the page's data that no flavour's drawn label has (vitamins A and D), added to every flavour when
    every data block gives them the same figures: the blocks carry no flavour names, so none is tied to a label,
    and a row they disagree on is named but not shown. Returns the notes that say so."""
    drawn = {_same_nutrient(n.name) for *_, rows in labels for n in rows}
    undrawn: dict[str, list[Nutrient]] = {}
    for _, rows in blocks:
        for n in rows:
            if _same_nutrient(n.name) not in drawn:
                undrawn.setdefault(_same_nutrient(n.name), []).append(n)
    shared = [rows[0] for rows in undrawn.values()
              if len(rows) == len(blocks) and len({(r.amount, r.unit, r.percent_dv) for r in rows}) == 1]
    differing = [rows[0].name for rows in undrawn.values() if rows[0] not in shared]
    for *_, rows in labels:
        rows.extend(shared)
    notes = []
    if len(blocks) != len(labels):
        notes.append(f"The page's data holds {len(blocks)} nutrition blocks against {len(labels)} labels drawn, with "
                     "no flavour names, so no block is tied to a flavour: each flavour's label is the one drawn.")
    if shared:
        notes.append(", ".join(n.name for n in shared) + " are in the page's data but not drawn on its labels; every "
                     "block gives the same figures, so they are added to each flavour.")
    if differing:
        notes.append(", ".join(differing) + " are in the page's data but not drawn on its labels, and its blocks "
                     "differ on them, so they are not shown (no block is tied to a flavour).")
    return notes


def render_product_page(page_html: str, target: Target, url: str) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    article = next((a for a in soup.select("article[code]") if a.get("key") == target.key), None)
    header = soup.select_one(".cmp-product-header")
    name = _text(header.select_one("h1")) if header is not None else ""
    if article is None or not name:
        raise SourceError(
            f"Activia's page for {target.key!r} has no product block (.cmp-product-header with a title and its "
            "content fragment); the layout may have changed, so nothing is rendered rather than a blank product"
        )
    raw_code = str(article.get("code") or "")
    code = _maker.barcode(raw_code) if raw_code else None
    upc = code.upc if code else None
    size = _pack(str(article.get("quantity") or ""), str(article.get("tagnameweight") or ""))
    brand = str(article.get("tagfilterbrand") or "") or "Activia"
    description = _html_text(str(article.get("description") or "")) or None
    try:
        values = json.loads(str(article.get("nutritionalvalues") or "") or "{}")
    except ValueError:
        values = {}
    blocks = _data_blocks(values if isinstance(values, dict) else {})

    # One drawn label per flavour, each under the flavour's own name (the data's blocks carry no names).
    labels: list[tuple[str | None, str | None, float | None, list[Nutrient]]] = []
    pop = soup.select_one(".cmp-product-header__nutrition-popover")
    for comp in (pop.select("div.analytical-composition-flavor") if pop is not None else []):
        title = comp.find_previous_sibling("div", class_="flavor-title")
        serving, calories, nutrients = _drawn_label(comp)
        labels.append((_text(title) or None, serving, calories, nutrients))
    ing_by_flavour: list[tuple[str | None, str]] = []
    ing_pop = soup.select_one(".cmp-product-header__ingredients-popover")
    for block in (ing_pop.select("div.ingredients-flavor") if ing_pop is not None else []):
        title = block.find_previous_sibling("div", class_="flavor-title")
        ing_by_flavour.append((_text(title) or None, re.sub(r"^Ingredients\s*:\s*", "", _text(block), flags=re.I)))

    notes: list[str] = []
    details = {"Sold here": _maker.NO_PRICE}
    _maker.code_details(details, code, absent="not given by this page")
    if article.get("tagcategory"):
        details["Category"] = str(article["tagcategory"])
    multi = len(labels) > 1 or len(ing_by_flavour) > 1
    if not labels and len(blocks) == 1:  # no label drawn: the page's own data is the only source
        labels = [(None, None, blocks[0][0], blocks[0][1])]
        notes.append("The label is read from the page's data (the page draws no Nutrition Facts); no serving line is given.")
    elif len(labels) == 1 and len(blocks) == 1:
        drawn = {_same_nutrient(n.name) for n in labels[0][3]}
        extra_rows = [n for n in blocks[0][1] if _same_nutrient(n.name) not in drawn]
        if extra_rows:
            labels[0][3].extend(extra_rows)
            notes.append(", ".join(n.name for n in extra_rows) + " are in the page's data but not drawn on its label.")
    elif len(labels) > 1 and blocks:
        notes += _add_shared_rows(labels, blocks)
    if any(n.name.startswith("↳") for _, _, _, ns in labels for n in ns):
        notes.append("↳ marks a row the site indents under the row above it.")
    extra: dict[str, str] = {}
    record = None
    ingredients = allergens = None
    unreadable = None
    ids = {"code": str(article.get("code") or "")}
    via = "activia.com product page (HTML)"
    if not multi:
        ingredients, allergens = _maker.split_allergens(ing_by_flavour[0][1] if ing_by_flavour else None)
        _flavour, serving, calories, nutrients = labels[0] if labels else (None, None, None, [])
        record = _maker.label_record(
            name=name, brand=brand, size=size, code=code, serving=serving, calories=calories, nutrients=nutrients,
            ingredients=ingredients, allergens=allergens, source=SOURCE, ids=ids, via=via, notes=notes)
    else:
        ingredients = "Different for each flavour; each flavour's ingredients and Nutrition Facts follow."
        unreadable = "gives it for each flavour (below), not one label for the pack"
        for i in range(max(len(labels), len(ing_by_flavour))):
            flavour = (labels[i][0] if i < len(labels) else None) or (ing_by_flavour[i][0] if i < len(ing_by_flavour) else None) \
                or f"Flavour {i + 1}"
            ing = next((t for n, t in ing_by_flavour if n and n.lower() == flavour.lower()),
                       ing_by_flavour[i][1] if i < len(ing_by_flavour) else None)
            ing_text, allergen = _maker.split_allergens(ing)
            _f, serving, calories, nutrients = labels[i] if i < len(labels) else (None, None, None, [])
            sub = _maker.label_record(
                name=f"{name}: {flavour}", brand=brand, size=size, code=code, serving=serving, calories=calories,
                nutrients=nutrients, ingredients=ing_text, allergens=allergen, source=SOURCE, ids=ids, via=via)
            extra[f"{flavour}: label"] = _maker.label_body(sub) if sub is not None else (
                f"**Ingredients:** {ing_text or '-'}\n\n**Allergens:** {_maker.allergens_from(ing_text, allergen) or '-'}"
                "\n\nThe site draws no Nutrition Facts for this flavour.")
        if notes:
            extra["Notes"] = "\n".join(f"- {n}" for n in notes)
    if multi and upc:
        details["UPC note"] = "the pack's, shared by all its flavours"
    return render_product(
        record, url=url, name=name, brand=brand, size=size, upc=upc, ingredients=ingredients, allergens=allergens,
        description=description, details=details, source="Activia", label_unreadable=unreadable,
        extra_sections=extra or None, priced=False,
    )


def render_category_page(page_html: str, target: Target, label_url: str, moved_to: str | None = None) -> str:
    soup = BeautifulSoup(page_html, "lxml")
    sections = soup.select("section.cmp-contentfragmentlist")
    counts = [str(sec.get("data-totalresults") or "") for sec in sections]
    if not sections or not all(c.isdecimal() for c in counts):
        raise SourceError(
            f"Activia's page {label_url} has no product list (section.cmp-contentfragmentlist with "
            "data-totalresults); it is not a product category or the layout changed, so no products are claimed"
        )
    total = sum(int(c) for c in counts)
    rows: list[ListingRow] = []
    seen: set[str] = set()
    cards = 0
    for sec in sections:
        for article in sec.select("article"):
            link = article.select_one("a.cmp-product-teaser__link")
            href = str(link.get("href") or "") if link is not None else ""
            if not href:
                continue
            cards += 1
            if href in seen:
                continue
            seen.add(href)
            raw_code = str(article.get("code") or "")
            code = _maker.barcode(raw_code) if raw_code else None
            upc = code.upc if code else None
            notes = [code.note] if code and code.note else []
            category = str(article.get("data-categorytagtitle") or "")
            flavour = str(article.get("data-milkcategorytagtitle") or "")
            if category:
                notes.append(f"Category: {category}")
            if flavour:
                notes.append(f"Flavour: {flavour}")
            rows.append(ListingRow(
                name=str(article.get("name") or "").strip() or "-",
                url=href if href.startswith("http") else ORIGIN + href, brand="Activia",
                size=_pack(str(article.get("quantity") or ""), str(article.get("tagnameweight") or "")),
                upc=upc, notes=notes))
    heading = re.sub(r"\s*\|\s*Activia.*$", "", _text(soup.title)) or _text(soup.select_one("h1")) or target.path
    notes = [
        "Every product of the page is listed at once (the site pages nothing); a multi-flavour pack has one UPC for "
        "all its flavours. The site has no search page of its own; open a row for its ingredients and Nutrition Facts.",
    ]
    if moved_to:
        notes.insert(0, f"The site answered {ORIGIN + target.path} with a redirect to {moved_to}, so this is that page, "
                        "not a list of the requested category alone (each row names its category).")
    if any(r.upc is None for r in rows):
        notes.append("The cards on this page carry no UPC (some category pages' cards do); open a row for it.")
    if cards > len(rows):
        repeats = cards - len(rows)
        notes.append(f"The page draws {cards} product cards and {repeats} {'repeats' if repeats == 1 else 'repeat'} a "
                     f"product already listed, so {len(rows)} distinct products are shown (the site counts {total}).")
    listing = Listing(
        title=f"Activia Canada: {heading}", kind="category", source="Activia Canada category page (HTML)",
        store=_maker.NO_STORE, rows=rows, total=len(rows) if cards == total else total, page=1,
        next_url=None,
        unreachable_reason=(f"the page draws {cards} cards for the {total} the site counts" if cards != total else None),
        notes=notes, priced=False,
    )
    return render_listing(listing)

_READ_HOSTS = ("www.activia.com", "activia.com")


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "unserved":
            return {"error": f"Activia Canada: {target.problem}"}
        page_url = ORIGIN + target.path
        moved = None
        if target.kind == "product":
            resp = await _maker.get_same_page(
                transport, page_url, hosts=_READ_HOSTS, label="Activia Canada", where="Activia page",
                deadline=deadline, browser_solver=browser_solver)
        else:  # a category the site moves is read where it went, and that is said at the top of the list
            resp, final_url = await _maker.get_following(
                transport, page_url, hosts=_READ_HOSTS, label="Activia Canada", where="Activia page",
                deadline=deadline, browser_solver=browser_solver)
            moved = final_url if final_url.rstrip("/") != page_url.rstrip("/") else None
        if resp.status_code == 404:
            return {"error": f"Activia Canada has no page at {page_url} (HTTP 404)"}
        if resp.status_code >= 400:
            return {"error": f"Activia Canada answered HTTP {resp.status_code} for {page_url}"}
        shown = page_url if target.redirected else url
        if target.kind == "product":
            content = render_product_page(resp.text or "", target, shown)
        else:
            content = render_category_page(resp.text or "", target, page_url, moved)
        if target.redirected:
            content += "\nactivia.ca redirects to www.activia.com/en-ca/; the page was read from there.\n"
        return {"content": content}
    except SourceError as exc:
        log(f"activia {target.kind}: {exc}")
        return {"error": str(exc)}



register(SiteHandler("activia", frozenset(HOSTS), matches, handle))
