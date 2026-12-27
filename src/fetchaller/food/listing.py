"""A page of products (category or search) and its markdown render.

Every row prints every field; a value the site does not give prints "-". A search names its ``query``: the render
marks the rows that carry none of its words and says the site ranks rather than filters, the same way for every
site. A row outside the site's count (a sponsored placement, an "other option") is labelled and not numbered.
A price sort names its ``price_order``: a site pins products above its sorted rows without flagging them, so the
rows out of order are marked. A page where no row has a price says so.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from ._base import SourceError, log
from .words import has_query_word, query_words, visible


class EmptyListingError(SourceError):
    """A page with no rows where the site counts some, or past page 1: never rendered as an empty shelf."""


@dataclass
class ListingRow:
    name: str
    url: str | None
    price: str | None = None
    was_price: str | None = None  # only when the site gives one
    unit_price: str | None = None
    size: str | None = None
    brand: str | None = None
    upc: str | None = None
    sponsored: bool = False
    availability: str | None = None
    notes: list[str] = field(default_factory=list)
    aside: str | None = None  # why the row is outside the site's count ("other option"): labelled, not numbered
    query_text: str | None = None  # the row's text in the listing's ``query_fields``, for the query-word check
    sku: str | None = None
    seller: str | None = None


@dataclass
class Listing:
    title: str
    kind: Literal["category", "search"]
    source: str  # e.g. "Sobeys (Algolia)"
    store: str | None  # prices are per store: name it
    rows: list[ListingRow]
    total: int | None = None  # the site's own count
    page: int | None = 1  # None when the site's cursor does not say which page this is
    page_size: int | None = None  # rows per page when the site fixes it; sizes "A-B"
    next_url: str | None = None  # a fetchable URL, or None on the last page
    notes: list[str] = field(default_factory=list)
    unreachable_reason: str | None = None  # why rows beyond the last page cannot be paged to
    total_is_floor: bool = False  # the site caps its count: the real size is at least ``total``
    first_row: int | None = None  # 1-based number of the first row, when paging is by offset
    query: str | None = None  # a search's words: rows lacking them are marked (kind "search" only)
    query_every: bool = False  # a row must carry every query word, not just one
    query_fields: tuple[str, ...] = ()  # fields the site also searches beyond name and brand (``row.query_text``)
    query_count_exact: bool = False  # the site's search total counts matches (it filters), so it is not a ranking
    priced: bool = True  # False: the site sells nothing, so no price columns are drawn
    shop: bool = False
    price_order: Literal["asc", "desc"] | None = None  # the price sort the site was asked for


def _cell(value: str | None) -> str:
    text = visible(value).replace("|", "\\|")  # one line, no invisible characters (U+200B in a name)
    return text or "-"


def _link_cell(url: str | None) -> str:
    """A URL must survive the table verbatim: encode the pipe rather than alter it."""
    text = (url or "").replace("|", "%7C").replace("\n", "").strip()
    return text or "-"


def _first_row(listing: Listing) -> int | None:
    """1-based index of the first row shown, or None when it cannot be known."""
    if listing.first_row is not None:
        return listing.first_row
    if listing.page is None:
        return None
    if listing.page == 1:
        return 1
    if listing.page_size:
        return (listing.page - 1) * listing.page_size + 1
    return None


def _aside(row: ListingRow) -> str | None:
    """Why the row is outside the site's count, or None for a row the count includes."""
    return row.aside or ("Sponsored" if row.sponsored else None)


def _organic(listing: Listing) -> int:
    """Rows that count toward the site's total: sponsored placements and other asides are extra to them."""
    return sum(1 for r in listing.rows if not _aside(r))


def _plus(listing: Listing) -> str:
    groups: dict[str, int] = {}
    for r in listing.rows:
        if label := _aside(r):
            groups[label] = groups.get(label, 0) + 1
    if not groups:
        return ""
    parts = [
        f"{n} sponsored placement{'s' if n != 1 else ''}" if label == "Sponsored"
        else f"{n} {label}{'s' if n != 1 and not label.endswith('s') else ''}"
        for label, n in groups.items()
    ]
    return f", plus {' and '.join(parts)} (not numbered)"


def _count_line(listing: Listing) -> str:
    n = _organic(listing)
    plus = _plus(listing)
    if listing.total is None:
        return f"{n} rows on this page{plus} (the site gives no total)."
    total = f"at least {listing.total} (the site caps its count)" if listing.total_is_floor else str(listing.total)
    if n == 0:
        return f"0 rows on this page of {total} total{plus}."
    start = _first_row(listing)
    if start is None:
        where = f"page {listing.page}" if listing.page is not None else "this page"
        return f"{n} rows on {where} of {total} total{plus}."
    return f"Showing rows {start}-{start + n - 1} of {total}{plus}."


def _paging_line(listing: Listing) -> str:
    if listing.next_url:
        return f"**Next page:** {listing.next_url}"
    start = _first_row(listing)
    shown_end = None if start is None else start + _organic(listing) - 1
    # Sponsored placements and other asides take slots in the site's pages, so a short count proves nothing then.
    inferred = (
        listing.total is not None and shown_end is not None and shown_end < listing.total
        and not any(_aside(r) for r in listing.rows)
    )
    if listing.unreachable_reason or inferred:
        left = f" {listing.total - shown_end} more rows" if listing.total is not None and shown_end is not None else " more rows"
        reason = f" ({listing.unreachable_reason})" if listing.unreachable_reason else ""
        return f"**No further page is reachable:** the site counts{left} that this listing cannot page to{reason}."
    return "**Last page:** there is no next page."


def _query_marks(listing: Listing) -> tuple[list[str], dict[int, str]]:
    """(header notes, row note by row index) for a search's query words; nothing for any other listing."""
    words = query_words(listing.query or "") if listing.kind == "search" else []
    if not words or not listing.rows:
        return [], {}
    fields = ("name", "brand", *listing.query_fields)
    where = f"{', '.join(fields[:-1])} or {fields[-1]}"
    lacking = "lacks some of the query words" if listing.query_every else "none of the query words"
    marks = {
        i: f"{lacking} in the {where}" for i, r in enumerate(listing.rows)
        if not has_query_word(words, f"{r.name} {r.brand or ''} {r.query_text or ''}", every=listing.query_every)
    }
    has = "lacks some" if listing.query_every else "has none"
    rows_marked = f'rows whose {where} {has} of the words in "{" ".join((listing.query or "").split())}"'
    if listing.query_count_exact:
        notes = [f"The site's search filters, so its total counts matches; {rows_marked} are marked "
                 "(the site matched them on other text)."]
    elif listing.total is None:
        notes = [f"Search ranks rather than filters: {rows_marked} are marked."]
    else:  # a site's own figure, or the rows it draws (Kellogg's): results either way, never matches
        notes = [f"Search ranks rather than filters: the total is a result count, not a match count, and "
                 f"{rows_marked} are marked."]
    if len(marks) == len(listing.rows):
        every = "all" if listing.query_every else "any"
        notes.append(f"No row on this page has {every} of the query words in its {where}.")
    return notes, marks


def _amount(price: str | None) -> float | None:
    found = re.search(r"\d[\d,]*(?:\.\d+)?", price or "")
    return float(found.group().replace(",", "")) if found else None


def _in_order(values: list[float]) -> set[int]:
    """The positions of the longest run through ``values`` that never falls and ends at the last of them: the products
    a site pins stand above its sorted rows, so the end of a page is where its order shows."""
    tails: list[float] = []
    ends: list[int] = []
    before: list[int | None] = []
    for i, value in enumerate(values):
        at = bisect_right(tails, value) if value <= values[-1] else None
        before.append(ends[at - 1] if at else None)
        if at is not None:
            tails[at:at + 1], ends[at:at + 1] = [value], [i]
    kept: set[int] = set()
    step = ends[-1] if ends else None
    while step is not None:
        kept.add(step)
        step = before[step]
    return kept


def _price_marks(listing: Listing) -> tuple[list[str], dict[int, str]]:
    """(header notes, row note by row index) for a page without a price and for rows a price sort left out of order."""
    if not listing.priced or not listing.rows:
        return [], {}
    amounts = [_amount(r.price) for r in listing.rows]
    if not any(r.price for r in listing.rows):
        log(f"{listing.source}: none of the {len(listing.rows)} rows of {listing.kind} page {listing.page} has a price")
        return ["No row on this page has a price: the site gives none here, or sends it in a form fetchaller does not "
                "read. A product's own page may have it."], {}
    if listing.price_order is None:
        return [], {}
    sign = -1 if listing.price_order == "desc" else 1
    priced = [(i, sign * amount) for i, amount in enumerate(amounts) if amount is not None]
    kept = _in_order([amount for _, amount in priced])
    marks = {i: "out of price order" for at, (i, _) in enumerate(priced) if at not in kept}
    if not marks:
        return [], {}
    count = f"{len(marks)} row{'s are' if len(marks) != 1 else ' is'} out of that order and marked"
    return [f"The site was asked for {'the highest' if sign < 0 else 'the lowest'} price first, but {count}: it places "
            "some products itself whatever the sort, and does not flag them."], marks


def _columns(listing: Listing) -> list[tuple[str, Callable[[ListingRow], str | None]]]:
    """The columns between a row's name and its link, each with the value it draws."""
    prices = [("Price", lambda r: r.price), ("Was", lambda r: r.was_price)]
    stock = ("Availability", lambda r: r.availability)
    if listing.shop:
        return [("Brand", lambda r: r.brand), *prices, ("SKU", lambda r: r.sku), ("Seller", lambda r: r.seller), stock]
    columns = [("Brand", lambda r: r.brand), ("Size", lambda r: r.size)]
    if listing.priced:
        columns += [*prices, ("Unit price", lambda r: r.unit_price)]
    columns.append(("UPC", lambda r: r.upc))
    return [*columns, stock] if listing.priced else columns


def render_listing(listing: Listing) -> str:
    """The page as markdown. EmptyListingError when it has no rows but the site counts some, or it is past
    page 1: that is a page past the end or a listing the site does not serve, never an empty shelf."""
    if not listing.rows and ((listing.total or 0) > 0 or (listing.page or 1) > 1 or (listing.first_row or 1) > 1):
        where = f"page {listing.page}" if listing.page is not None else "this page"
        counted = f" though it counts {listing.total}" if listing.total else ""
        raise EmptyListingError(
            f"{listing.source} returned no rows for {where} of {listing.title}{counted}: the page is past the end "
            "of the listing, or the site does not serve it"
        )
    lines = [f"# {visible(listing.title)}", ""]
    lines.append(f"- **Kind:** {listing.kind}")
    lines.append(f"- **Source:** {listing.source}")
    lines.append(f"- **Store:** {listing.store or 'not named by the site; prices may vary by store'}")
    lines.append(f"- **Page:** {listing.page if listing.page is not None else 'unknown (the site gives no page number)'}")
    lines.append(f"- {_count_line(listing)}")
    lines += ["", _paging_line(listing)]
    query_notes, marks = _query_marks(listing)
    price_notes, price_marks = _price_marks(listing)
    notes = [*listing.notes, *price_notes, *query_notes]
    if notes:
        lines += ["", "## Notes", ""] + [f"- {n}" for n in notes]
    lines += ["", '"-" means the site gives no value.', ""]
    if listing.rows:
        columns = _columns(listing)
        heads = ["#", "Product", *(head for head, _ in columns), "Link", "Notes"]
        lines += ["| " + " | ".join(heads) + " |", "| " + " | ".join("---" for _ in heads) + " |"]
        number = _first_row(listing) or 1
        unnumbered = listing.page is None and listing.first_row is None
        for i, row in enumerate(listing.rows):
            aside = _aside(row)
            if aside or unnumbered:
                label = "-"
            else:
                label, number = str(number), number + 1
            name = _cell(row.name)
            if aside:
                name += f" ({_cell(aside)})"
            row_notes = list(row.notes)
            if not row.url:
                row_notes.append("no URL given for this row")
            row_notes += [found[i] for found in (price_marks, marks) if i in found]
            cells = [label, name, *(_cell(value(row)) for _, value in columns), _link_cell(row.url),
                     _cell("; ".join(row_notes))]
            lines.append("| " + " | ".join(cells) + " |")
    else:
        lines.append("No rows on this page.")
    return "\n".join(lines) + "\n"
