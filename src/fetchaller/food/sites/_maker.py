"""Helpers shared by every manufacturer (brand) site: Activia, Campbell's, Dairyland, Danone Canada, Dempster's,
WK Kellogg Co (wkkellogg.ca), Kraft Heinz, Maple Leaf, McCain Canada, Nestle, Oikos and Tasty Rewards.

A manufacturer's site sells nothing, so its products carry no price and no store: a product page says so once, in
its header (``details["Sold here"] = NO_PRICE``, with ``priced=False`` so no Price section repeats it), and a
listing names ``NO_STORE`` as its store. What these sites
publish is the label, and every label goes through one path here: ``nutrient`` / ``amount_of`` / ``percent_of``
read a row strictly (a "<1 g" is never read as 1), ``label_record`` builds the record (one completeness rule,
``models.label_is_complete``; the serving's grams; the allergen statement; the Saturated + Trans note), and
``barcode`` applies ``upc.site_code`` to whatever the site calls its UPC.
"""

from __future__ import annotations

import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from .._base import SourceError
from ..label import allergen_statement, serving_grams
from ..models import FoodRecord, Nutrient, canonical_nutrient, fmt_number, french_label, label_is_complete
from ..product import _label_block
from ..upc import SiteCode, site_code

NO_PRICE = "none: this is the manufacturer's site and sells nothing (prices are the retailers')"
NO_STORE = "none: the manufacturer's site sells nothing, so there are no prices"  # said once: never again in notes
SAT_TRANS_NOTE = ("The % Daily Value on saturated fat is the label's one figure for saturated and trans fat "
                  "together.")

# ---------------------------------------------------------------- page text


def text(node) -> str:
    return " ".join(node.get_text(" ").split()) if node is not None else ""


def english(label: str) -> str:
    """The English half of a bilingual label ("Fat / Lipides" -> "Fat")."""
    return " ".join(re.split(r"\s+/\s+", label.strip())[0].split())


def inline_json(page_html: str, marker: str) -> dict | None:
    """The JSON object a page's script assigns after ``marker`` ("var x = ", "window.FWP_JSON = "), or None."""
    i = page_html.find(marker)
    if i < 0:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(page_html[i + len(marker):])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def json_ld_nodes(soup) -> list[dict]:
    """Every schema.org node of the page's JSON-LD blocks (``@graph`` and lists flattened)."""
    out: list[dict] = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        nodes = data.get("@graph", [data]) if isinstance(data, dict) else data
        out += [n for n in (nodes if isinstance(nodes, list) else []) if isinstance(n, dict)]
    return out


def json_ld_product(soup) -> dict:
    return next((n for n in json_ld_nodes(soup) if n.get("@type") == "Product"), {})


# ---------------------------------------------------------------- label rows

_NUMBER = r"\d+(?:[.,]\d+)?|[.,]\d+"  # "0.2", "0,2" and the ".2" some labels print
_AMOUNT = re.compile(rf"^\s*(?P<num>{_NUMBER})\s*(?P<unit>[^\d\s]\S*)?\s*$")
_PERCENT = re.compile(rf"^\s*(?P<lead>%)?\s*(?P<num>{_NUMBER})\s*(?P<sign>%)?\s*$")
_UNITS = {"g": "g", "mg": "mg", "µg": "µg", "μg": "µg", "mcg": "µg", "ug": "µg", "kcal": "kcal", "cal": "kcal"}
_DASHES = re.compile(r"[—–\-]+\s*[A-Za-zµμ]*\s*")


def amount_of(value: str | None) -> tuple[float | None, str]:
    """("13 g" -> (13.0, "g"), "0.3g", "105mg", a bare "0"); (None, "") for anything else ("<1 g", "-"), which
    the caller keeps as written rather than reading as a number."""
    found = _AMOUNT.match((value or "").replace("\xa0", " "))
    if not found:
        return None, ""
    unit = found["unit"] or ""
    return float(found["num"].replace(",", ".")), _UNITS.get(unit.lower(), unit)


def percent_of(value: str | None, *, sign: bool = False) -> float | None:
    """"13%" -> 13.0, and "% 13" as faitavecnestle.ca writes it; a bare "13" too unless ``sign`` (a site whose
    Daily Value column also holds figures that are not percentages). "<1 %" and "%13%" are None."""
    found = _PERCENT.match((value or "").replace("\xa0", " "))
    if not found or (found["lead"] and found["sign"]) or (sign and not (found["lead"] or found["sign"])):
        return None
    return float(found["num"].replace(",", "."))


def calories_of(value: str | None) -> float | None:
    amount, unit = amount_of(value)
    return amount if unit in ("", "kcal") else None


def _given(raw: str) -> bool:
    """A cell that says something: not empty and not a dash ("-", "— g")."""
    return bool(raw) and not _DASHES.fullmatch(raw)


def nutrient(name: str, amount_text: str | None, percent_text: str | None, *, sign: bool = False) -> Nutrient:
    """One label row. An amount or % Daily Value the site writes as something other than a number ("<1 g")
    is kept in the row's name rather than dropped, shown as "-" or read as a number."""
    amount, unit = amount_of(amount_text)
    raw = " ".join((amount_text or "").split())
    if amount is None and _given(raw):
        name = f"{name} ({raw})"
    percent = percent_of(percent_text, sign=sign)
    raw_pct = " ".join((percent_text or "").split())
    if percent is None and _given(raw_pct) and "%" in raw_pct:
        name = f"{name} (% Daily Value {raw_pct})"
    return Nutrient(name, amount, unit, percent)


# The label's own words, as the sites print them, onto one name each.
CANON = {
    "total fat": "Fat",
    "lipides": "Fat",
    "saturated": "Saturated fat",
    "saturated fat": "Saturated fat",
    "trans": "Trans fat",
    "+ trans": "Trans fat",
    "trans fat": "Trans fat",
    "total carbohydrate": "Carbohydrate",
    "carbohydrates": "Carbohydrate",
    "protein": "Protein",
}


def canonical(label: str) -> str:
    text_ = " ".join(label.split())
    return CANON.get(text_.lower(), text_)


def _plain_name(n: Nutrient) -> str:
    return n.name.lstrip("↳ ").lstrip("+ ").lower()


def sat_trans_note(nutrients: list[Nutrient]) -> str | None:
    """A Canadian label prints one % Daily Value for saturated and trans fat together, on the saturated row.
    Said once, the same way on every site, where the site gives it that way and has no combined row of its own."""
    names = [_plain_name(n) for n in nutrients]
    if any("saturated" in n and "trans" in n for n in names):
        return None
    saturated = next((n for n in nutrients if "saturated" in _plain_name(n) and "trans" not in _plain_name(n)
                      and not _plain_name(n).startswith(("poly", "mono"))), None)
    trans = next((n for n in nutrients if _plain_name(n).startswith("trans")), None)
    if saturated is not None and saturated.percent_dv is not None and trans is not None and trans.percent_dv is None:
        return SAT_TRANS_NOTE
    return None


# ---------------------------------------------------------------- allergens

_ALLERGEN_SENTENCE = re.compile(r"^(?:contains|may contain|contient|peut contenir)\b", re.I)
_FRENCH_STATEMENT = re.compile(r"(?:^|[.;!])\s*(contient|peut contenir)\s*:?\s*([^.]+)", re.I)


def split_allergens(value: str | None) -> tuple[str | None, str | None]:
    """(ingredients, allergen statement): trailing "Contains ..." / "May contain ..." sentences are the
    allergen statement. "Contains 2% or less of:" is an ingredient list, never an allergen statement."""
    value = " ".join((value or "").split())
    if not value:
        return None, None
    sentences = re.split(r"(?<=[.!])\s+(?=[A-Z])", value)
    tail: list[str] = []
    while len(sentences) > 1 and _ALLERGEN_SENTENCE.match(sentences[-1]) \
            and not re.search(r"\d|or less|ou moins|:\s*$", sentences[-1]):
        tail.insert(0, sentences.pop())
    if not tail:
        return value, None
    return " ".join(sentences), " ".join(tail)


def statement_and_claims(line: str | None) -> tuple[str | None, str | None]:
    """(its Contains / May contain sentences, its other sentences) of a page's allergen line: "Contains Milk
    Ingredients. Gluten-Free." is an allergen statement and a claim, and only the first is an allergen statement."""
    sentences = [s for s in re.split(r"(?<=[.!])\s+", " ".join((line or "").split())) if s]
    statement = " ".join(s for s in sentences if _ALLERGEN_SENTENCE.match(s))
    claims = " ".join(s for s in sentences if not _ALLERGEN_SENTENCE.match(s))
    return statement or None, claims or None


def allergens_from(ingredients: str | None, statement: str | None) -> str | None:
    """The label's own Contains / May contain statements: the page's allergen line when it has one, else what
    the ingredient text says (English or French)."""
    if statement:
        return " ".join(statement.split())
    found = allergen_statement(ingredients, None)
    if found or not ingredients:
        return found
    parts = [f"{m.group(1).capitalize()} : {m.group(2).strip()}" for m in _FRENCH_STATEMENT.finditer(ingredients)
             if not re.match(r"\s*(?:\d|moins)", m.group(2))]
    return ". ".join(parts) + "." if parts else None


# ---------------------------------------------------------------- barcode


def barcode(raw: str | int | None) -> SiteCode:
    """``upc.site_code`` for a code the site calls its UPC. Manufacturer sites print whole codes, so a code
    failing the check digit is never completed as a stem: it is no UPC, and the note says so."""
    return site_code(raw, stems=False)


def code_details(details: dict[str, str], code: SiteCode | None, *, absent: str) -> None:
    """The header lines for a site's code: its note whenever there is one, and what the UPC is when the code is
    none. A code that is not a UPC is never shown under "UPC"."""
    if code is not None and code.note:
        details["Barcode field"] = code.note
    if code is None or code.upc is None:
        details["UPC"] = ("none: the site's code is not a usable UPC (see Barcode field)"
                          if code is not None and code.note else absent)


# ---------------------------------------------------------------- records


def label_record(
    *, name: str, brand: str | None, size: str | None, code: SiteCode | None, serving: str | None,
    calories: float | None, nutrients: list[Nutrient], ingredients: str | None, allergens: str | None, source: str,
    via: str, ids: dict[str, str] | None = None, notes: list[str] | None = None,
) -> FoodRecord | None:
    """A FoodRecord when the site gave any nutrition figure at all, else None (no label is not a zero label).
    The allergen statement falls back to what the ingredients say; the Saturated + Trans note is added here."""
    if calories is None and not any(n.amount is not None or n.percent_dv is not None for n in nutrients):
        return None
    notes = list(notes or [])
    if (note := sat_trans_note(nutrients)) and note not in notes:
        notes.append(note)
    return FoodRecord(
        upc=(code.upc if code else None) or "", gtin14=(code.gtin14 if code else None) or "", name=name, brand=brand,
        size=size, serving_size=serving, serving_grams=serving_grams(serving), calories=calories, nutrients=nutrients,
        ingredients=ingredients, allergens_text=allergens_from(ingredients, allergens), source=source,
        source_ids=dict(ids or {}), fetched_via=via, label_complete=label_is_complete(serving, calories, nutrients),
        notes=notes,
    )


def label_body(record: FoodRecord) -> str:
    """A record's label (facts, ingredients, nutrition table) without a title, for a section of its own: its
    headings one level down, so they sit under that section."""
    lines = _label_block(record)
    while lines and not lines[0].strip():
        lines.pop(0)
    kept = [("#" + ln if ln.startswith("## ") else ln) for ln in lines
            if not ln.startswith(("- **Source:**", "- **Fetched via:**", "- **Record:**"))]
    return "\n".join(kept).strip()


def nutrition_table(serving: str | None, calories: float | None, nutrients: list[Nutrient]) -> str:
    """A Nutrition Facts table as markdown, for a label shown inside a section of its own."""
    from ..render import _amount, _percent
    lines = [f'{serving or "Serving size not given"}. "-" means the source gives no value.', "",
             "| Nutrient | Amount | % Daily Value |", "| --- | --- | --- |",
             f"| Calories | {fmt_number(calories) if calories is not None else '-'} | - |"]
    french = french_label(nutrients)  # a French-only label keeps its words, as a record's does
    lines += [f"| {canonical_nutrient(n.name, french=french)} | {_amount(n)} | {_percent(n.percent_dv)} |"
              for n in nutrients]
    if note := sat_trans_note(nutrients):
        lines += ["", note]
    return "\n".join(lines)


# ---------------------------------------------------------------- requests


def on_origin(origin: str, url: str) -> str:
    """The page ``url`` names, as the site serves it on ``origin`` (no fragment): the Referer of its API calls."""
    parts = urlsplit(url)
    return origin + (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _same_page(a: str, b: str) -> bool:
    return unquote(urlsplit(a).path).rstrip("/").lower() == unquote(urlsplit(b).path).rstrip("/").lower()


def _location(resp) -> str:
    return next((v for k, v in (resp.headers or {}).items() if k.lower() == "location"), "")


async def get_same_page(transport, page_url: str, *, hosts: tuple[str, ...], label: str, where: str, deadline: float,
                        browser_solver, not_found=None, referer: str | None = None):
    """GET following a redirect only when it lands on the same page (trailing slash, case) on one of ``hosts``.
    A CMS answers an unknown slug with a 301 to the page it guesses is meant: a different product, never the one
    asked for, so that is an error naming the guess rather than a page rendered under the address that was asked.
    ``not_found(target)`` marks a redirect that is the site's own not-found page. Every hop sends ``referer``."""
    url = page_url
    for _ in range(3):
        resp = await transport.request("GET", url, deadline=deadline, browser_solver=browser_solver, where=where,
                                       referer=referer)
        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp
        target = urljoin(url, _location(resp))
        if (urlsplit(target).hostname or "").lower() not in hosts:
            raise SourceError(f"{label} redirected {page_url} to another host ({target}); not followed")
        if not_found is not None and not_found(target):
            raise SourceError(f"{label} has no page at {page_url} (it redirects to its not-found page)")
        if not _same_page(target, page_url):
            raise SourceError(
                f"{label} has no page at {page_url}: its site redirected to a different page ({target}), a guess at "
                "what was meant, and that page is not read in its place. Ask for that address if it is the one wanted")
        url = target
    raise SourceError(f"{label} redirected {page_url} more than 3 times")


async def get_following(transport, page_url: str, *, hosts: tuple[str, ...], label: str, where: str,
                        deadline: float, browser_solver, referer: str | None = None):
    """GET following redirects within ``hosts``: (response, the URL read). For a listing whose redirect the
    caller discloses with the URL read; a product page uses ``get_same_page``. Every hop sends ``referer``."""
    url = page_url
    for _ in range(4):
        resp = await transport.request("GET", url, deadline=deadline, browser_solver=browser_solver, where=where,
                                       referer=referer)
        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp, url
        target = urljoin(url, _location(resp))
        if (urlsplit(target).hostname or "").lower() not in hosts:
            raise SourceError(f"{label} redirected {url} to another host ({target}); not followed")
        url = target
    raise SourceError(f"{label} redirected {page_url} more than 4 times")


async def page_as_markdown(page_html: str, url: str) -> dict:
    """A page this reader does not structure, already fetched, as the ordinary page reader renders it: handing
    it back as None would make ``fetch`` request the same page a second time."""
    from ...content.html import HtmlProcessingError, html_to_markdown
    try:
        markdown, _ = await html_to_markdown(page_html, url=url)
    except HtmlProcessingError as exc:
        return {"error": str(exc)}
    return {"content": markdown}
