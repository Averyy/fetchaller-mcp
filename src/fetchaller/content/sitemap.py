"""Gzip sitemaps and paged sitemap rendering.

Sitemaps are routinely gzipped (``sitemap-1.xml.gz``) and routinely huge, so
both steps are bounded: decompression stops at ``MAX_DECOMPRESSED_BYTES``, and
rendering streams the document, keeping only the requested page in memory.
Both functions are picklable top-level workers for ``run_isolated``.
"""

from __future__ import annotations

import io
import re
import zlib
from urllib.parse import urlparse

from lxml import etree

MAX_DECOMPRESSED_BYTES = 100 * 1024 * 1024
# Upper bound on rows per page. The rows actually shown are also fitted to the
# caller's output budget (max_chars), so a cut never hides rows from "Next page".
SITEMAP_PAGE_SIZE = 500

_GZIP_MAGIC = b"\x1f\x8b"
_GZIP_MIMES = frozenset({"application/x-gzip", "application/gzip", "application/octet-stream", "application/x-gunzip"})
_CHUNK = 1024 * 1024
_PAGE_FRAGMENT = re.compile(r"(page|start)=(\d+)", re.IGNORECASE)


class SitemapError(ValueError):
    """A sitemap body could not be decompressed or read within its limits."""


def is_gzip_candidate(data: bytes, mime: str, url: str) -> bool:
    """Gzip magic bytes, when the type or the URL's path says gzip could be there."""
    if not data.startswith(_GZIP_MAGIC):
        return False
    if urlparse(url).path.lower().endswith((".tar.gz", ".tgz")):
        return False  # an archive: nothing here can render it, so do not inflate it
    return mime in _GZIP_MIMES or urlparse(url).path.lower().endswith(".gz")


def parse_sitemap_fragment(url: str) -> tuple[str, int | None, int | None]:
    """Split a ``#page=N`` or ``#start=N`` (1-based first row) fragment off ``url``.

    Other fragments are left alone. Returns ``(url, page, start)``."""
    base, sep, fragment = url.partition("#")
    if sep:
        match = _PAGE_FRAGMENT.fullmatch(fragment)
        if match:
            n = int(match.group(2))
            return (base, n, None) if match.group(1).lower() == "page" else (base, None, n)
    return url, None, None


_UTF8_BOM = b"\xef\xbb\xbf"
_INNER_TYPES = {".json": "application/json", ".csv": "text/csv", ".txt": "text/plain"}


def classify_inflated(data: bytes, url: str, declared_mime: str) -> tuple[bytes, str]:
    """The body and media type of a gunzipped document.

    A BOM is dropped. Markup is XML (a sniff may refine it); otherwise the inner
    extension names the type, then UTF-8 text is plain text. When nothing fits
    the declared type is kept, so the error still names what the server sent."""
    if data.startswith(_UTF8_BOM):
        data = data[len(_UTF8_BOM) :]
    if data.lstrip()[:1] == b"<":
        return data, "application/xml"
    path = urlparse(url).path.lower()
    if path.endswith(".gz"):
        path = path[:-3]
    for ext, mime in _INNER_TYPES.items():
        if path.endswith(ext):
            return data, mime
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return data, declared_mime
    return data, "text/plain"


# gzip members read from one body: real files have one, or a handful written back to back
MAX_GZIP_MEMBERS = 1000
_IN_CHUNK = 64 * 1024  # compressed input handed to zlib at a time, so a member's leftovers are never the whole body


def gunzip_bounded(data: bytes, max_bytes: int | None = None) -> bytes:
    """Decompress gzip in bounded chunks, every member of a multi-member file (gzip allows members back to back,
    with zero padding between them); error once the output of them all passes the cap, or past
    ``MAX_GZIP_MEMBERS`` members."""
    limit = MAX_DECOMPRESSED_BYTES if max_bytes is None else max_bytes
    out = bytearray()

    def take(chunk: bytes) -> None:
        out.extend(chunk)
        if len(out) > limit:
            raise SitemapError(
                f"Decompressed body exceeds the {limit // (1024 * 1024)} MB limit (possible decompression bomb)."
            )

    pos, members = 0, 0
    try:
        while True:
            while pos < len(data) and data[pos] == 0:  # padding between or after members
                pos += 1
            if pos >= len(data) and members:
                return bytes(out)
            members += 1
            if members > MAX_GZIP_MEMBERS:
                raise SitemapError(f"The gzip body has more than {MAX_GZIP_MEMBERS} members.")
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            while not decoder.eof:
                if decoder.unconsumed_tail:
                    feed = decoder.unconsumed_tail
                elif pos < len(data):
                    feed = data[pos:pos + _IN_CHUNK]
                    pos += len(feed)
                else:
                    feed = b""
                chunk = decoder.decompress(feed, min(_CHUNK, limit - len(out) + 1))
                take(chunk)
                if not feed and not chunk:
                    raise SitemapError("Truncated gzip data.")
            pos -= len(decoder.unused_data)  # the next member starts where this one ended
    except zlib.error as exc:
        raise SitemapError(f"Invalid gzip data: {exc}") from exc


def _local(tag: object) -> tuple[str, str]:
    if not isinstance(tag, str):
        return "", ""
    if tag.startswith("{"):
        ns, _, name = tag[1:].partition("}")
        return ns, name
    return "", tag


def render_sitemap_page(
    data: bytes,
    page: int | None,
    base_url: str,
    page_size: int | None = None,
    start: int | None = None,
    max_chars: int | None = None,
) -> tuple[str, int] | None:
    """Render one slice of a sitemap, or None when ``data`` is not a readable sitemap.

    The slice begins at row ``start`` (1-based) or at page ``page``, holds at most
    ``page_size`` rows, and is cut early so the rendered text fits ``max_chars``;
    when it is cut, "Next page" points at the first row not shown. Returns
    ``(markdown, total_entries)``. A slice past the end raises ``SitemapError``.
    Malformed XML returns None so the caller falls back to the raw document.
    """
    size = SITEMAP_PAGE_SIZE if page_size is None else page_size
    wanted = 1 if page is None else page
    if wanted < 1 or (start is not None and start < 1):
        raise SitemapError("Page numbers and start rows start at 1.")
    first = start - 1 if start is not None else (wanted - 1) * size  # entry index of the first row shown

    kind: str | None = None
    entry_tag = ""
    root_ns = ""
    total = 0
    entries_seen = 0
    rows: list[str] = []
    depth = 0
    try:
        for event, el in etree.iterparse(
            io.BytesIO(data),
            events=("start", "end"),
            resolve_entities=False,
            no_network=True,
            load_dtd=False,
            huge_tree=False,
        ):
            if event == "start":
                depth += 1
                if depth == 1:
                    root_ns, name = _local(el.tag)
                    if name == "urlset":
                        kind, entry_tag = "urlset", "url"
                    elif name == "sitemapindex":
                        kind, entry_tag = "sitemapindex", "sitemap"
                    else:
                        return None
                continue
            depth -= 1
            ns, name = _local(el.tag)
            if depth == 1 and name == entry_tag and ns in ("", root_ns):
                entries_seen += 1
                loc = lastmod = ""
                for child in el:
                    cns, cname = _local(child.tag)
                    if cns not in ("", root_ns):
                        continue  # image/news/xhtml extensions
                    if cname == "loc" and not loc:
                        loc = (child.text or "").strip()
                    elif cname == "lastmod" and not lastmod:
                        lastmod = (child.text or "").strip()
                if loc:
                    if first <= total and len(rows) < size:
                        rows.append(f"{loc} {lastmod}" if lastmod else loc)  # fitted to max_chars below
                    total += 1
                el.clear()
                while el.getprevious() is not None:
                    del el.getparent()[0]
    except etree.XMLSyntaxError:
        return None
    if kind is None:
        return None
    if entries_seen and not total:
        raise SitemapError(
            f"Sitemap has {entries_seen} <{entry_tag}> entries but none carries a <loc> in its namespace; "
            "read it with raw=true."
        )

    label = "URL" if kind == "urlset" else "child sitemap"
    if total != 1:
        label += "s"
    if first > 0 and first >= total:
        if start is None:
            pages_now = max(1, -(-total // size))
            raise SitemapError(
                f"Page {wanted} is past the end: this sitemap has {pages_now} page(s) of {size} (last is page {pages_now})."
            )
        raise SitemapError(f"Row {start} is past the end: this sitemap has {total} entries.")

    def page_text(shown: int) -> str:
        """The page showing the first ``shown`` of the rows read."""
        shown_end = first + shown
        by_index = start is not None or shown < len(rows)
        pages = max(1, -(-total // size))
        title = "Sitemap" if kind == "urlset" else "Sitemap index"
        lines = [f"{title}: {total} {label}"]
        if total:
            lines[0] += f". Showing {first + 1}-{shown_end} of {total}"
            if not by_index:
                lines[0] += f" (page {wanted} of {pages})"
        if shown_end < total:
            nxt = f"#start={shown_end + 1}" if by_index else f"#page={wanted + 1}"
            lines.append(f"Next page: {base_url}{nxt}")
        if kind == "sitemapindex":
            lines.append("Each child sitemap is fetchable with fetch (.xml.gz included).")
        lines.append("")
        lines.extend(rows[:shown])
        return "\n".join(lines)

    # The most rows whose whole page fits max_chars: a row is never cut, so "Next page" never skips one.
    shown = len(rows)
    text = page_text(shown)
    if max_chars is not None and len(text) > max_chars:
        low, high = 0, len(rows)  # page_text(low) fits once low > 0; page_text(high) does not
        while high - low > 1:
            mid = (low + high) // 2
            if len(page_text(mid)) <= max_chars:
                low = mid
            else:
                high = mid
        if low == 0 and (not rows or len(page_text(1)) > max_chars):
            raise SitemapError(
                f"maxTokens is too small to show one whole sitemap row ({len(page_text(1))} characters with "
                f"the header, {max_chars} allowed); raise maxTokens."
            )
        shown = max(low, 1)
        text = page_text(shown)
    return text, total


# run_isolated hides worker exception text, so the workers hand errors back as
# values: ("ok", payload), ("error", message), or ("none", None) for non-sitemaps.
def gunzip_worker(data: bytes, max_bytes: int | None = None) -> tuple[str, object]:
    try:
        return "ok", gunzip_bounded(data, max_bytes)
    except SitemapError as exc:
        return "error", str(exc)


def render_sitemap_worker(
    data: bytes,
    page: int | None,
    base_url: str,
    page_size: int | None = None,
    start: int | None = None,
    max_chars: int | None = None,
) -> tuple[str, object]:
    try:
        rendered = render_sitemap_page(data, page, base_url, page_size, start, max_chars)
    except SitemapError as exc:
        return "error", str(exc)
    return ("none", None) if rendered is None else ("ok", rendered[0])
