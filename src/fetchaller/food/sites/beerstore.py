"""The Beer Store (thebeerstore.ca): beer product, listing and search pages, read from the site's Algolia index.

The pages are drawn in the browser; the index behind them answers plain HTTP with the public search key the site
ships. One record is one package at one store, and every read is for store 2007 (Bolton, the head-office city).
Traps: a product address answers HTTP 200 for any package, so the package is matched against the index by slug,
label and store; a search's ``nbHits`` counts weak matches the site does not show (``nbSortedHits`` is its
count); several sort indexes hold only a part of the catalogue and are not used; ``isPackup`` marks a package
the store makes up from smaller packs, so its count of 0 is not "sold out" (it says nothing about pickup);
without a search word the site hides packages with a count of 0 that are not ``isPackup``, which are listed
here; the site gives no UPC and no Nutrition Facts, only sentences in some descriptions.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

from ... import ratelimit
from .._base import SourceError, log, without_query
from ..algolia import AlgoliaSource, search_page
from ..listing import Listing, ListingRow, render_listing
from ..page import SiteHandler, register
from ..product import Offer, render_product

HOSTS = frozenset({"www.thebeerstore.ca", "thebeerstore.ca"})
ORIGIN = "https://www.thebeerstore.ca"
STORE_ID = 2007
STORE = ("The Beer Store #2007, 150 McEwen Dr. E., Bolton ON (fetchaller's default, in the head-office city; "
         "prices and stock differ by store)")
INDEX = "Ecomm_Listing_Prod_size"
SORTS = {
    "size": INDEX,
    "price_asc": "Ecomm_Listing_Prod_price_asc",
    "price_desc": "Ecomm_Listing_Prod_price_desc",
    "sale": "Ecomm_Listing_Prod_sale",
}
FILTERS = ("beerCategory", "beerType", "beerStyle", "brewer", "country", "displayName", "size", "format", "isSale",
           "isWhatsNew", "volume", "attributes", "pageSlug")
SEARCHABLE = ["searchableTags", "displayName", "label", "brewer", "country", "beerCategory", "beerType", "beerStyle",
              "attributes", "abv", "format"]
PAGE_SIZE = 40
PACKAGE_LIMIT = 100

limiter = ratelimit.DomainRateLimiter(min_interval=2.0, jitter=(0.2, 0.6))
ALGOLIA = AlgoliaSource(
    "beerstore", "The Beer Store", "The Beer Store", ORIGIN,
    "QAHT1LY72O", "15059df4edbf16c0ee2a3e505014a096", limiter,
)

_SLUG = re.compile(r"[A-Za-z0-9~-]+")
_CLAIM = re.compile(
    r"(?i)\b(?:calories?|kcals?|cal|carbs?|carbohydrates?)\b"
    r"|\b\d+(?:\.\d+)?\s?g(?:rams)?\s+(?:of\s+)?(?:sugars?|protein)\b"
    r"|\b(?:zero|no|0g?)\s+(?:added\s+)?sugars?\b"
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


@dataclass(frozen=True)
class Target:
    kind: str
    slug: str = ""
    package: str = ""
    query: str = ""
    filters: tuple[tuple[str, str], ...] = ()
    sort: str = "size"
    page: int = 1
    notes: tuple[str, ...] = ()
    problem: str = ""


def parse_url(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or host not in HOSTS:
        return None
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if not segments or segments[0].lower() != "beers" or len(segments) > 2:
        return None
    if len(segments) == 2:
        slug, _, package = segments[1].partition("_")
        if not _SLUG.fullmatch(slug):
            return Target("unserved", problem=f"{segments[1]!r} is not a beer address")
        return Target("product", slug=slug, package=package)
    return _listing_target(parts.query)


def _listing_target(query_string: str) -> Target:
    query, sort, page, filters, ignored = "", "size", 1, [], []
    given: dict[str, int] = {}
    for key, value in parse_qsl(query_string, keep_blank_values=True):
        found = re.fullmatch(r"refinementList\[(\w+)\]\[\d*\]", key)
        if key in ("query", "page", "sortBy"):
            given[key] = given.get(key, 0) + 1
        if not value.strip():
            ignored.append(f"{key} (blank)")
        elif key == "query":
            query = " ".join(value.split())
        elif key == "page":
            if not value.isdecimal() or int(value) < 1:
                return Target("unserved", problem=f"page={value!r} is not a page number; pages count from 1")
            page = int(value)
        elif key == "sortBy" and value in SORTS:
            sort = value
        elif found and found[1] in FILTERS:
            filters.append((found[1], value))
        else:
            ignored.append(f"{key}={value}" if key == "sortBy" else key)
    used = {"query": repr(query) if query else None, "page": str(page), "sortBy": sort}
    notes = [f"{key} was given {count} times; {f'{used[key]} was used' if used[key] else 'none was used'}."
             for key, count in given.items() if count > 1]
    if ignored:
        notes.append(f"Not applied: {', '.join(dict.fromkeys(ignored))}. Applied parameters are query, page, sortBy "
                     f"({', '.join(SORTS)}) and refinementList of {', '.join(FILTERS)}.")
    return Target("listing", query=query, filters=tuple(filters), sort=sort, page=page, notes=tuple(notes))


def matches(url: str) -> bool:
    return parse_url(url) is not None


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _money(value) -> str | None:
    number = _number(value)
    return f"${number:.2f}" if number and number > 0 else None


def _prices(hit: dict) -> tuple[str | None, str | None]:
    """(price, was): the current price, and the regular one only when it is higher."""
    current, regular = _number(hit.get("salePrice")), _number(hit.get("price"))
    was = _money(regular) if current and regular and regular > current > 0 else None
    return _money(current), was


def _text(value) -> str:
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) if value else "none listed"
    return " ".join(str(value).split()) if value not in (None, "") else "-"


def _percent(value) -> str:
    number = _number(value)
    return "-" if number is None else f"{number:g}% by volume"


def availability(hit: dict) -> str | None:
    missing, count = hit.get("isNotAvailableAtStore"), hit.get("inventoryLevel")
    if missing is True:
        return "Not carried at this store"
    if not isinstance(count, int) or isinstance(count, bool):
        return None
    if count > 0:
        return f"In stock: {count}"
    if hit.get("isPackup") is True:
        return "None as this package; made up from smaller packs in stock"
    return "Out of stock (count 0)" if hit.get("isPackup") is False else "Count 0"


def _package_part(hit: dict) -> str:
    label = hit.get("label")
    return label.replace(" ", "-") if isinstance(label, str) else ""


def _package_url(hit: dict) -> str | None:
    slug, package = hit.get("pageSlug"), _package_part(hit)
    return f"{ORIGIN}/beers/{quote(slug, safe='~-')}_{quote(package)}" if slug and package else None


def nutrition_claims(description: str) -> list[str]:
    return [s for s in _SENTENCE_END.split(" ".join(description.split())) if _CLAIM.search(s)]


def _package_line(hit: dict) -> str:
    price, was = _prices(hit)
    return (f"- {_text(hit.get('label'))}: {price or '-'}{f' (was {was})' if was else ''}, total "
            f"{_money(hit.get('totalPrice')) or '-'}, {availability(hit) or 'stock -'}: {_package_url(hit) or '-'}")


def _package_order(hit: dict) -> tuple:
    return (str(hit.get("format")), str(hit.get("volume")), _number(hit.get("size")) or 0)


async def read_product(target: Target, *, deadline: float) -> str:
    found = await search_page(ALGOLIA, {
        "indexName": INDEX, "query": "", "filters": f'storeId:{STORE_ID} AND pageSlug:"{target.slug}"',
        "hitsPerPage": PACKAGE_LIMIT, "attributesToHighlight": [],
    }, deadline=deadline)
    hits = found["hits"]
    if not hits:
        raise SourceError(f"The Beer Store lists no beer {target.slug!r} at store {STORE_ID} (no package of it in "
                          "its index)")
    if any(h.get("storeId") != STORE_ID for h in hits):
        raise SourceError(f"The Beer Store's index did not keep to store {STORE_ID}; nothing is quoted from it")
    hits = sorted((h for h in hits if h.get("pageSlug") == target.slug), key=_package_order)
    chosen = [h for h in hits if target.package and _package_part(h) == target.package]
    if len(chosen) != 1:
        if not target.package:
            why = f"the address names no package of {target.slug!r}"
        elif chosen:
            why = f"{len(chosen)} records of {target.slug!r} are labelled {target.package!r}"
        else:
            why = f"{target.slug!r} has no package {target.package!r}"
        listed = "\n".join(_package_line(h) for h in hits) or "- none under exactly this spelling"
        more = found.get("nbHits", 0) - len(found["hits"])
        if more > 0:
            listed += f"\n- and {more} more not read"
        raise SourceError(f"The Beer Store: {why}. Packages at store {STORE_ID}:\n{listed}")
    return render_product_page(chosen[0], [h for h in hits if h is not chosen[0]])


def render_product_page(hit: dict, others: list[dict]) -> str:
    price, was = _prices(hit)
    notes = [
        "Price and Was are before HST and deposit.",
        f"Total with HST and deposit: {_money(hit.get('totalPrice')) or '-'}",
        "HST: - (not in the index read; only in the total)",
        "Deposit: - (not in the index read; only in the total)",
    ]
    if hit.get("isNotAvailableAtStore") is True:
        notes.append("The site still lists a price for a package this store does not carry.")
    description = " ".join(str(hit.get("description") or "").split())
    sections = {}
    if claims := nutrition_claims(description):
        sections["Nutrition claims from the description (not a Nutrition Facts panel)"] = "\n".join(
            [f'- "{claim}"' for claim in claims]
            + ["", "Quoted as written, for the serving each sentence names; not scaled to this package."]
        )
    if others:
        sections["Other packages of this beer at this store"] = "\n".join(_package_line(h) for h in others)
    name = " ".join(x for x in (hit.get("displayName"), hit.get("label")) if x)
    return render_product(
        None, url=_package_url(hit), name=name, size=hit.get("label"),
        ingredients="The Beer Store has no ingredients field."
        + (" Its description, below, may name some." if description else ""),
        details={
            "UPC": "-",
            "Article number": _text(hit.get("articleId")),
            "Brewery": _text(hit.get("brewer")),
            "Country": _text(hit.get("country")),
            "Category": _text(hit.get("beerCategory")),
            "Type": _text(hit.get("beerType")),
            "Style": _text(hit.get("beerStyle")),
            "Alcohol": _percent(hit.get("abv")),
            "Container": _text(hit.get("format")),
            "Volume per container": _text(hit.get("volume")),
            "Containers in the package": _text(hit.get("size")),
            "Attributes": _text(hit.get("attributes")),
        },
        offer=Offer(price=price, was_price=was, store=STORE, availability=availability(hit), notes=notes),
        description=description or None, extra_sections=sections, source="The Beer Store",
    )


def listing_row(hit: dict) -> ListingRow:
    price, was = _prices(hit)
    notes = [f"brewery {_text(hit.get('brewer'))}", f"alcohol {_percent(hit.get('abv'))}",
             f"total with HST and deposit {_money(hit.get('totalPrice')) or '-'}"]
    if any(hit.get(flag) is True for flag in ("flyerFeature", "isFeatured", "isOccasionProduct")):
        notes.append("the site badges it Sponsored")
    searched = ("brewer", "country", "beerCategory", "beerType", "beerStyle", "attributes", "label")
    return ListingRow(
        name=hit.get("displayName") or "-", url=_package_url(hit), price=price, was_price=was, size=hit.get("label"),
        availability=availability(hit), notes=notes,
        query_text=" ".join(_text(hit.get(key)) for key in searched),
    )


def _listing_url(target: Target, page: int) -> str:
    params = [("query", target.query)] if target.query else []
    seen: dict[str, int] = {}
    for attribute, value in target.filters:
        index = seen.get(attribute, 0)
        seen[attribute] = index + 1
        params.append((f"refinementList[{attribute}][{index}]", value))
    if target.sort != "size":
        params.append(("sortBy", target.sort))
    if page > 1:
        params.append(("page", str(page)))
    return f"{ORIGIN}/beers" + (f"?{urlencode(params, safe='[]', quote_via=quote)}" if params else "")


async def read_listing(target: Target, *, deadline: float) -> dict:
    request = {
        "indexName": SORTS[target.sort], "query": target.query, "filters": f"storeId:{STORE_ID}",
        "hitsPerPage": PAGE_SIZE, "page": target.page - 1, "attributesToHighlight": [],
        "restrictSearchableAttributes": SEARCHABLE,
    }
    groups: dict[str, list[str]] = {}
    for attribute, value in target.filters:
        groups.setdefault(attribute, []).append(f"{attribute}:{re.sub('^-', lambda _: chr(92) + '-', value)}")
    if groups:
        request["facetFilters"] = list(groups.values())
    found = await search_page(ALGOLIA, request, deadline=deadline)
    if found.get("exhaustiveNbHits") is False:
        found = await search_page(ALGOLIA, {**request, "analytics": False}, deadline=deadline)
    partial = found.get("exhaustiveNbHits") is False
    hits = found["hits"]
    if any(h.get("storeId") != STORE_ID for h in hits):
        raise SourceError(f"The Beer Store's index did not keep to store {STORE_ID}; nothing is quoted from it")
    if partial and not hits:
        raise SourceError("The Beer Store's index answered only in part and gave no rows. Read this page again")
    matched, shown = found.get("nbHits"), found.get("nbSortedHits")
    total = shown if isinstance(shown, int) else matched if isinstance(matched, int) else None
    chosen = "; ".join(f"{attribute} = {value}" for attribute, value in target.filters)
    if total == 0 and not target.query:
        if chosen:
            raise SourceError(f"The Beer Store has no package matching {chosen} at store {STORE_ID}; check the value "
                              "as the site spells it")
        raise SourceError(f"The Beer Store's index returned no package at all for store {STORE_ID}; this is not an "
                          "empty shelf")
    notes = [*target.notes, "The site gives no UPC (shown as -). Prices are in Canadian dollars, before HST and "
             "deposit."]
    if chosen:
        notes.append(f"Filtered by {chosen}.")
    if total == 0 and chosen:
        notes.append("Nothing matched: the words may match nothing under this filter, or the filter value may not "
                     "exist (check how the site spells it).")
    if not target.query:
        notes.append("Listed here too: packages this store does not carry or has run out of (see Availability). The "
                     "site hides them when there is no search word, so its count is lower.")
    if target.sort != "size":
        notes.append(f"Sorted by {target.sort}.")
    if partial:
        notes.append("The site's index answered only in part: the count is not final and rows can be missing. Read "
                     "this page again.")
    elif target.query and total is not None and isinstance(matched, int) and matched > total:
        notes.append(f"The count is the site's own; its index matches {matched - total} weaker rows it does not show.")
    more = partial or (bool(total) and target.page * PAGE_SIZE < total)
    title = f"The Beer Store search: {target.query}" if target.query else "The Beer Store beers"
    content = render_listing(Listing(
        title=title, kind="search" if target.query else "category", source="The Beer Store (Algolia)", store=STORE,
        rows=[listing_row(h) for h in hits], total=None if partial else total, page=target.page, page_size=PAGE_SIZE,
        next_url=_listing_url(target, target.page + 1) if more else None,
        notes=notes, query=target.query or None,
        query_fields=("brewery", "country", "category", "style", "package"),
        price_order=target.sort.partition("_")[2] or None,
    ))
    return {"content": content, "partial": True} if partial else {"content": content}


async def handle(url: str, *, timeout: float, browser_solver=None) -> dict | None:
    target = parse_url(url)
    if target is None:
        return None
    if target.kind == "unserved":
        return {"error": f"The Beer Store: {target.problem}"}
    deadline = time.monotonic() + timeout
    try:
        if target.kind == "product":
            return {"content": await read_product(target, deadline=deadline)}
        return await read_listing(target, deadline=deadline)
    except SourceError as exc:
        log(without_query(str(exc), target.query or None))
        return {"error": str(exc)}


register(SiteHandler("beerstore", HOSTS, matches, handle))
