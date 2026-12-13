"""Gzip sitemaps, sitemap indexes, and #page=N paging through fetch.

Ordinary sitemaps are real captures in ``tests/fixtures/sitemap/``, read once
each on 2026-12-10 through fetch (wafer 0.7.22) and replayed byte for byte,
each only at the URL it was read from, with the Content-Type it came with:

- ``fetchaller_sitemap.xml``: https://www.fetchaller.com/sitemap.xml,
  ``application/xml``; one URL with ``lastmod``.
- ``mdn_sitemap.xml``: https://developer.mozilla.org/sitemap.xml,
  ``application/xml``; an index of ten child sitemaps.
- ``mdn_zh-tw_sitemap.xml``: one of those children,
  https://developer.mozilla.org/sitemaps/zh-tw/sitemap.xml.gz. Its URL ends in
  ``.gz`` but wafer handed back XML (``application/xml``, 131,921 bytes for a
  9,962-byte stored object), so it is not a gzip body. 1036 URLs, most with
  ``lastmod``: three pages of 500.
- ``openlibrary_siteindex.xml.gz``:
  https://openlibrary.org/static/sitemaps/siteindex.xml.gz, the gzip file
  itself (19,155 bytes, no Content-Encoding) labelled ``text/plain``; an index
  of 6117 child sitemaps once inflated.
- ``sitemaps_org_sitemap.xsd``:
  https://www.sitemaps.org/schemas/sitemap/0.9/sitemap.xsd, ``text/xml``; XML
  that is not a sitemap.
- ``yoast_page-sitemap.xml``: https://yoast.com/page-sitemap.xml (read
  2026-12-10 the same way), ``text/xml``; 111 URLs, each with ``lastmod``,
  carrying 503 ``<image:image>`` children (Google's image extension).

The synthetic bodies below are attack inputs, never site responses: a
decompression bomb, an XML entity declaration, a disguised archive, and
truncated or invalid gzip.
"""

import gzip
import re
from pathlib import Path

import pytest

from fetchaller.content import sitemap as sm
from fetchaller.tools.fetch import _fetch_url_impl, fetch_url
from tests.test_fetch_request_options import _allow_host, _Headers

FIXTURES = Path(__file__).parent / "fixtures" / "sitemap"

FETCHALLER_URL = "https://www.fetchaller.com/sitemap.xml"
MDN_INDEX_URL = "https://developer.mozilla.org/sitemap.xml"
MDN_CHILD_URL = "https://developer.mozilla.org/sitemaps/zh-tw/sitemap.xml.gz"
OL_INDEX_URL = "https://openlibrary.org/static/sitemaps/siteindex.xml.gz"
XSD_URL = "https://www.sitemaps.org/schemas/sitemap/0.9/sitemap.xsd"
YOAST_URL = "https://yoast.com/page-sitemap.xml"

CAPTURES = {
    FETCHALLER_URL: ("fetchaller_sitemap.xml", "application/xml"),
    MDN_INDEX_URL: ("mdn_sitemap.xml", "application/xml"),
    MDN_CHILD_URL: ("mdn_zh-tw_sitemap.xml", "application/xml"),
    OL_INDEX_URL: ("openlibrary_siteindex.xml.gz", "text/plain"),
    XSD_URL: ("sitemaps_org_sitemap.xsd", "text/xml"),
    YOAST_URL: ("yoast_page-sitemap.xml", "text/xml; charset=UTF-8"),
}


def capture(url: str) -> tuple[bytes, str]:
    name, ctype = CAPTURES[url]
    return (FIXTURES / name).read_bytes(), ctype


class _Resp:
    def __init__(self, url, body: bytes, ctype: str):
        self.status_code = 200
        self.url = url
        self.headers = _Headers({"content-type": ctype})
        self.content = body
        self.text = body.decode("utf-8", "replace")


@pytest.fixture
def serve(monkeypatch):
    """Answer each URL with its own body; any other URL fails the test."""
    seen = []

    def _serve(bodies: dict[str, tuple[bytes, str]]):
        async def _fake_get(self, url, **kwargs):
            seen.append(url)
            if url not in bodies:
                raise AssertionError(f"unexpected request: {url}")
            return _Resp(url, *bodies[url])

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        return seen

    return _serve


def serve_captures(serve, *urls: str) -> list[str]:
    return serve({url: capture(url) for url in urls})


def _rows(content: str) -> list[str]:
    return content.split("\n\n", 1)[1].splitlines()


async def test_gzip_sitemap_index(serve):
    # A gzip file sent as text/plain with no Content-Encoding: the .gz path and
    # the magic bytes are what say it is gzip.
    serve_captures(serve, OL_INDEX_URL)
    r = await _fetch_url_impl(OL_INDEX_URL, timeout=20)
    c = r["content"]
    assert r["content_type"] == "markdown"
    assert c.startswith("Sitemap index: 6117 child sitemaps. Showing 1-500 of 6117 (page 1 of 13)")
    assert f"Next page: {OL_INDEX_URL}#page=2" in c
    assert "Each child sitemap is fetchable" in c
    assert _rows(c)[0] == "https://openlibrary.org/static/sitemaps/sitemap_authors_0000.xml.gz 2026-03-02T09:06:38Z"
    assert len(_rows(c)) == 500


async def test_plain_urlset_and_index(serve):
    serve_captures(serve, FETCHALLER_URL, MDN_INDEX_URL)
    r = await _fetch_url_impl(FETCHALLER_URL, timeout=20)
    assert r["content"] == "Sitemap: 1 URL. Showing 1-1 of 1 (page 1 of 1)\n\nhttps://www.fetchaller.com/ 2026-01-14"
    r = await _fetch_url_impl(MDN_INDEX_URL, timeout=20)
    assert r["content"].startswith("Sitemap index: 10 child sitemaps. Showing 1-10 of 10 (page 1 of 1)")
    assert "Next page" not in r["content"]
    assert f"\n{MDN_CHILD_URL} 2026-12-10\n" in r["content"]


async def test_paging_and_fragment_stripped(serve):
    seen = serve_captures(serve, MDN_CHILD_URL)
    first = await _fetch_url_impl(MDN_CHILD_URL, timeout=20)
    assert first["content"].startswith("Sitemap: 1036 URLs. Showing 1-500 of 1036 (page 1 of 3)")
    assert f"Next page: {MDN_CHILD_URL}#page=2" in first["content"]
    assert _rows(first["content"])[-1].startswith("https://developer.mozilla.org/zh-TW/docs/Web/API/Vibration_API")
    mid = await _fetch_url_impl(MDN_CHILD_URL + "#page=2", timeout=20)
    assert "Showing 501-1000 of 1036 (page 2 of 3)" in mid["content"]
    assert _rows(mid["content"])[0].startswith("https://developer.mozilla.org/zh-TW/docs/Web/API/WebGL_API/Tutorial")
    assert "/Vibration_API" not in mid["content"]
    last = await _fetch_url_impl(MDN_CHILD_URL + "#page=3", timeout=20)
    assert "Showing 1001-1036 of 1036 (page 3 of 3)" in last["content"]
    assert _rows(last["content"])[-1] == "https://developer.mozilla.org/zh-TW/search"
    assert "Next page" not in last["content"]
    assert all("#" not in u for u in seen)
    past = await _fetch_url_impl(MDN_CHILD_URL + "#page=4", timeout=20)
    assert "past the end" in past["error"] and "last is page 3" in past["error"]
    zero = await _fetch_url_impl(MDN_CHILD_URL + "#page=0", timeout=20)
    assert "start at 1" in zero["error"]


async def test_pages_are_not_conflated_by_cache(serve):
    from fetchaller.cache.response_cache import ResponseCache

    serve_captures(serve, MDN_CHILD_URL)
    cache = ResponseCache()
    a = await _fetch_url_impl(MDN_CHILD_URL, timeout=20, cache=cache)
    b = await _fetch_url_impl(MDN_CHILD_URL + "#page=2", timeout=20, cache=cache)
    assert "page 1 of 3" in a["content"] and "page 2 of 3" in b["content"]


async def test_page_fits_budget_and_next_link_points_at_first_unshown_row(serve):
    serve_captures(serve, MDN_CHILD_URL)
    locs = re.findall(r"<loc>(.*?)</loc>", capture(MDN_CHILD_URL)[0].decode())
    first = await _fetch_url_impl(MDN_CHILD_URL, timeout=20, max_tokens=2000)
    c = first["content"]
    shown = len(_rows(c))
    assert 0 < shown < 500 and "[Truncated" not in c
    assert f"Showing 1-{shown} of 1036\n" in c
    assert f"Next page: {MDN_CHILD_URL}#start={shown + 1}" in c
    second = await _fetch_url_impl(f"{MDN_CHILD_URL}#start={shown + 1}", timeout=20, max_tokens=2000)
    both = [row.split(" ")[0] for row in _rows(c) + _rows(second["content"])]
    assert both == locs[: len(both)] and len(both) > shown


async def test_a_budget_too_small_for_one_row_is_an_error_not_a_skipped_row(serve):
    # a cut first row was counted as shown, so following "Next page" skipped it for good
    serve_captures(serve, MDN_CHILD_URL)
    out = await _fetch_url_impl(MDN_CHILD_URL, timeout=20, max_tokens=38)
    assert "error" in out and "maxTokens" in out["error"]


async def test_a_small_budget_that_fits_one_row_shows_it_and_links_the_next(serve):
    serve_captures(serve, MDN_CHILD_URL)
    out = await _fetch_url_impl(MDN_CHILD_URL, timeout=20, max_tokens=50)  # a one-row page takes 156 characters
    shown = int(re.search(r"Showing 1-(\d+) of 1036", out["content"]).group(1))
    assert shown >= 1 and len(_rows(out["content"])) == shown and f"{MDN_CHILD_URL}#start={shown + 1}" in out["content"]


async def test_the_last_rows_are_shown_together_when_dropping_the_next_link_makes_room(serve):
    # at #start=1035 the two last rows take 138 characters with no next link; one row with its link took more
    serve_captures(serve, MDN_CHILD_URL)
    out = await _fetch_url_impl(f"{MDN_CHILD_URL}#start=1035", timeout=20, max_tokens=40)
    assert "Showing 1035-1036 of 1036" in out["content"] and "Next page" not in out["content"]


async def test_rows_are_fitted_to_the_configured_characters_per_token(serve):
    # the outer cut uses the configured ratio; rows fitted at four characters a token were cut off unshown
    from fetchaller.config import Config

    serve_captures(serve, MDN_CHILD_URL)
    out = await fetch_url(MDN_CHILD_URL, timeout=20, max_tokens=500, config=Config(data_dir=None, chars_per_token=2))
    shown = int(re.search(r"Showing 1-(\d+) of", out["content"]).group(1))
    assert "[Truncated" not in out["content"] and len(_rows(out["content"])) == shown


async def test_a_brave_links_note_stands_outside_the_budget_the_page_was_fitted_to(serve, monkeypatch):
    # the note naming the destination was added after the page was fitted, and the cut took the page's last row
    serve_captures(serve, MDN_CHILD_URL)
    monkeypatch.setattr("fetchaller.search.is_brave_result_link", lambda url: url.startswith("https://search.brave.com/"))

    async def _resolved(url, browser_solver=None):
        return {"url": f"{MDN_CHILD_URL}#start=2"}

    monkeypatch.setattr("fetchaller.search.resolve_brave_link", _resolved)
    out = await fetch_url("https://search.brave.com/go/v1/x", timeout=20, max_tokens=65)
    shown = int(re.search(r"Showing 2-(\d+) of", out["content"]).group(1)) - 1
    note = f"[Brave result link resolved to {MDN_CHILD_URL}#start=2]\n\n"
    assert out["content"].startswith(note)
    page = out["content"][len(note):]
    assert "[Truncated" not in page and len(_rows(page)) == shown


async def test_raw_returns_decompressed_text(serve):
    serve_captures(serve, OL_INDEX_URL)
    r = await _fetch_url_impl(OL_INDEX_URL, timeout=20, raw=True)
    assert r["content_type"] == "xml"
    assert r["content"].startswith('<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex')


async def test_fetch_url_wrapper_pages(serve):
    serve_captures(serve, OL_INDEX_URL)
    r = await fetch_url(OL_INDEX_URL + "#page=2", timeout=20)
    assert "Showing 501-1000 of 6117 (page 2 of 13)" in r["content"]


async def test_non_sitemap_xml_still_raw(serve):
    serve_captures(serve, XSD_URL)
    r = await _fetch_url_impl(XSD_URL, timeout=20)
    assert r["content_type"] == "xml" and "<xsd:schema" in r["content"]


async def test_extension_children_are_not_rows(serve):
    # Yoast's page sitemap: 111 <url> entries carrying 503 <image:image> children. Each entry is one row, its own
    # <loc> and <lastmod>; no image URL is a row or counted.
    serve_captures(serve, YOAST_URL)
    body = capture(YOAST_URL)[0].decode()
    entries = re.findall(r"<url>\s*<loc>(.*?)</loc>\s*<lastmod>(.*?)</lastmod>", body)
    r = await _fetch_url_impl(YOAST_URL, timeout=20)
    assert r["content"].startswith("Sitemap: 111 URLs. Showing 1-111 of 111 (page 1 of 1)\n")
    assert _rows(r["content"]) == [f"{loc} {lastmod}" for loc, lastmod in entries]
    assert "/app/uploads/" not in r["content"]  # where every <image:loc> points


# Attack inputs from here on: synthetic by design, never site responses.

URL = "https://shop.example.com/sitemap-1.xml.gz"


async def test_bomb_guard(serve, monkeypatch):
    monkeypatch.setattr(sm, "MAX_DECOMPRESSED_BYTES", 10_000)
    bomb = gzip.compress(b"<urlset>" + b"a" * 5_000_000)
    assert len(bomb) < 20_000
    serve({URL: (bomb, "application/x-gzip")})
    r = await _fetch_url_impl(URL, timeout=20)
    assert "exceeds" in r["error"] and "decompression bomb" in r["error"]


def test_gunzip_reads_every_member_of_a_multi_member_file():
    # gzip allows members back to back (what `cat a.gz b.gz` makes); each is part of the one file
    assert sm.gunzip_bounded(gzip.compress(b"<urlset>") + gzip.compress(b"</urlset>")) == b"<urlset></urlset>"
    with pytest.raises(sm.SitemapError, match="exceeds"):  # the cap covers the members together
        sm.gunzip_bounded(gzip.compress(b"x" * 60) + gzip.compress(b"x" * 60), 100)
    assert sm.gunzip_bounded(gzip.compress(b"<a/>") + b"\x00" + gzip.compress(b"<b/>") + b"\x00\x00") == b"<a/><b/>"
    with pytest.raises(sm.SitemapError, match="members"):  # empty members take no output but cost work each
        sm.gunzip_bounded(gzip.compress(b"") * (sm.MAX_GZIP_MEMBERS + 1))


def test_gunzip_bounded_direct():
    with pytest.raises(sm.SitemapError, match="exceeds"):
        sm.gunzip_bounded(gzip.compress(b"x" * 1000), 100)
    with pytest.raises(sm.SitemapError, match="Truncated"):
        sm.gunzip_bounded(gzip.compress(b"x" * 1000)[:-8], 10_000)
    with pytest.raises(sm.SitemapError, match="Invalid"):
        sm.gunzip_bounded(b"\x1f\x8bnot gzip", 100)


def test_entity_expansion_disabled():
    xml = (
        b'<?xml version="1.0"?><!DOCTYPE urlset [<!ENTITY x "https://evil.example/">]>'
        b"<urlset><url><loc>&x;a</loc></url></urlset>"
    )
    # The entity is never expanded, so the entry has no readable <loc>, which
    # is an error rather than a sitemap of zero URLs.
    with pytest.raises(sm.SitemapError, match="none carries a <loc>") as exc:
        sm.render_sitemap_page(xml, None, "https://e.com/s.xml")
    assert "evil.example" not in str(exc.value)


async def test_tar_gz_is_not_inflated(serve):
    serve({"https://e.com/release.tar.gz": (gzip.compress(b"\x00" * 100), "application/gzip")})
    r = await _fetch_url_impl("https://e.com/release.tar.gz", timeout=20)
    assert r["error"] == "Unsupported content type: application/gzip"
