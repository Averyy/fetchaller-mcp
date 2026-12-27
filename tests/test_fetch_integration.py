"""Integration tests for fetch_url() — the full pipeline.

These tests mock the HTTP layer (wafer.AsyncSession) and SSRF check, then
exercise fetch_url() end-to-end. They catch bugs where site detection, URL
transforms, feed autodiscovery, or content type dispatch interact incorrectly.

The critical class is TestForumThreadNotHijacked: it verifies that forum thread
pages are NOT replaced by a feed they advertise (Tier 2 feed autodiscovery).

Everything a named site sends here is a real recorded answer (``Recorded``):
``tests/fixtures/fetch_integration`` (its README dates each capture and says what
was trimmed or scrubbed), plus captures other suites hold (``fixtures/reddit``,
``forums``, ``amazon``, ``aliexpress``, ``vacuumwars``). The rest is a status-only
answer, a wafer exception, a hostile input a defence must refuse, or literal
input on a reserved ``.example`` / ``example.com`` host that claims to be no
real site's answer.
"""

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from fetchaller.security.ssrf import BLOCK_PRIVATE, HostVerdict

# The network is mocked, but HTML, feed, JSON and PDF reads still start real parser processes: on macOS each is a
# new interpreter that imports the parser stack, which takes seconds on a loaded machine. Under fetch's 10 s default
# those reads timed out (13 tests at a load average near 125), so each test whose read starts one gives fetch this
# budget instead. Each parser keeps its own bound, and none of these tests asserts on time.
_PARSER_BUDGET = 120

# ---------------------------------------------------------------------------
# Mock wafer session — returns pre-configured responses by URL
# ---------------------------------------------------------------------------


class MockResponse:
    """Mock wafer response object."""

    def __init__(self, content: bytes, content_type: str, status_code: int, url: str, headers: dict | None = None):
        self.content = content
        self.status_code = status_code
        self.url = url
        hdrs = headers or {}
        hdrs.setdefault("content-type", content_type)
        self.headers = hdrs
        self.text = content.decode("utf-8", errors="replace")

    def get_all(self, key):
        return [value for name, value in self.headers.items() if name.lower() == key.lower()]

    def json(self):
        return json.loads(self.text)


_FIXTURES = Path(__file__).parent / "fixtures"


class Recorded(MockResponse):
    """A real answer, replayed as it was recorded (``fixtures/<name>.meta.json``).

    The meta file names the request it answered, its status, ``content-type``
    and ``location``, the URL it came back from, wafer's emulation and the body
    file. ``answering()`` keys it by that request URL, so a session serves it
    only for the URL it was recorded for; a test that replays a POST checks the
    body it sent against ``request["json"]`` too.
    """

    def __init__(self, name: str):
        meta_path = _FIXTURES / f"{name}.meta.json"
        meta = json.loads(meta_path.read_text())
        headers = dict(meta["headers"])
        super().__init__(
            (meta_path.parent / meta["body_file"]).read_bytes(),
            headers.get("content-type", ""),
            meta["status"],
            meta["url"],
            headers=headers,
        )
        self.request = meta["request"]
        if meta.get("emulation"):
            self.emulation = meta["emulation"]


def answering(*names: str) -> dict[str, Recorded]:
    """Recorded answers keyed by the URL each was recorded for."""
    answers = [Recorded(name) for name in names]
    return {answer.request["url"]: answer for answer in answers}


def _status_only(status: int, url: str, content_type: str = "text/html", headers: dict | None = None) -> MockResponse:
    """A transport fake: a status (and the headers a test is about) with an empty body."""
    return MockResponse(b"", content_type, status, url, headers=headers)


def _html_response(html: str, url: str, content_type: str = "text/html") -> MockResponse:
    """A literal HTML body: only for hostile inputs and reserved hosts, never a named site's answer."""
    return MockResponse(
        content=html.encode(),
        content_type=content_type,
        status_code=200,
        url=url,
    )


class MockWaferSession:
    """Drop-in mock for wafer.AsyncSession that returns canned responses.

    A URL with no answer of its own gets ``default``, a status-only 404 unless
    a test names one, so no request is ever answered with invented content.
    """

    def __init__(self, responses: dict[str, MockResponse] | None = None, default: MockResponse | None = None):
        self.responses = responses or {}
        self.default = default or _status_only(404, "https://example.com/")
        self.calls: list[str] = []
        self.request_methods: list[str] = []
        self.request_headers: list[dict[str, str]] = []
        self.posted_json: list[object] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def add_cookie(self, raw_set_cookie: str, url: str) -> None:
        pass

    async def get(self, url: str, **kwargs) -> MockResponse:
        self.calls.append(url)
        self.request_methods.append("GET")
        self.request_headers.append(dict(kwargs.get("headers") or {}))
        return self.responses.get(url, self.default)

    async def post(self, url: str, **kwargs) -> MockResponse:
        self.calls.append(url)
        self.request_methods.append("POST")
        self.request_headers.append(dict(kwargs.get("headers") or {}))
        self.posted_json.append(kwargs.get("json"))
        return self.responses.get(url, self.default)


class PassthroughRedditQueue:
    """Exercise the injected server-queue path without real test delays."""

    def note_usage(self, headers, **_kwargs):
        del headers

    def __init__(self):
        self.enqueued = 0
        self.backoffs: list[tuple[int, float | None]] = []

    async def enqueue(self, callback, *_args, **_kwargs):
        self.enqueued += 1
        return await callback(*_args)

    def set_backoff(self, status_code: int, retry_after: float | None = None, **_kwargs) -> None:
        self.backoffs.append((status_code, retry_after))


def _patch_wafer(mock_session):
    """Create a patch for wafer.AsyncSession that returns the given mock session."""
    return patch("fetchaller.tools.fetch.wafer.AsyncSession", return_value=mock_session)


# ---------------------------------------------------------------------------
# Patch helper — check_host must be async and return a HostVerdict.
# blocked=False with no IPs = public host, no pin. fetch_url() uses this for both
# the early guard and the connection pin, so patching it covers the whole SSRF path.
# ---------------------------------------------------------------------------


def _verdict_from(fn):
    """Adapt a ``(is_private, ips)``-style mock into a ``check_host`` verdict."""

    async def _inner(host):
        blocked, ips = await fn(host)
        return HostVerdict(host, blocked, list(ips), BLOCK_PRIVATE if blocked else None)

    return _inner


_PATCH_SSRF = patch(
    "fetchaller.tools.fetch.check_host",
    new_callable=AsyncMock,
    return_value=HostVerdict("public.example", False, []),
)


# ---------------------------------------------------------------------------
# Forum thread NOT hijacked by feed autodiscovery
# ---------------------------------------------------------------------------


class TestEmptyExtractionIsNotSuccess:
    """An HTML page that extracts to nothing must be reported, not returned as "".

    A JavaScript-gated interstitial survives the fetch as real HTML and then
    postprocesses down to an empty string. Returning that as a successful empty
    document left the caller unable to tell "this page has no content" from "we
    were served a shell", and it cached the empty result for the next caller too.

    vwvortex's forum index served one; on 2026-12-11 it answered with its real
    index, and no script-only page has been captured since, so the trigger here
    is a status-only answer: an HTML 200 with an empty body, which extracts to
    nothing the same way.
    """

    _URL = "https://shell.example/"

    @_PATCH_SSRF
    async def test_an_html_answer_that_extracts_to_nothing_is_an_error(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(default=_status_only(200, self._URL))
        with _patch_wafer(session):
            result = await fetch_url(self._URL, timeout=_PARSER_BUDGET)

        assert "content" not in result
        assert "No readable content could be extracted" in result["error"]
        assert self._URL in result["error"]

    @_PATCH_SSRF
    async def test_empty_extraction_is_not_cached(self, _mock_ssrf):
        from fetchaller.cache.response_cache import ResponseCache
        from fetchaller.tools.fetch import fetch_url

        cache = ResponseCache(default_ttl=60, max_entries=10, max_entry_size=10_000)

        session = MockWaferSession(default=_status_only(200, self._URL))
        with _patch_wafer(session):
            result = await fetch_url(self._URL, cache=cache, timeout=_PARSER_BUDGET)

        assert "error" in result
        assert all(cache.get(key) is None for key in (self._URL, f"{self._URL}|raw"))

    @_PATCH_SSRF
    async def test_real_content_still_succeeds(self, _mock_ssrf):
        """example.com as it answered on 2026-12-11."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://example.com/"
        session = MockWaferSession(answering("fetch_integration/example_com"))
        with _patch_wafer(session):
            result = await fetch_url(url, timeout=_PARSER_BUDGET)

        assert "error" not in result
        assert "Example Domain" in result["content"]


class TestForumThreadNotHijacked:
    """Critical: thread URLs must NOT be hijacked by Tier 2 feed autodiscovery.

    The bug: Tier 2 found <link rel="alternate"> in thread HTML and fetched the feed,
    replacing the thread content with a forum listing. These tests ensure threads
    are passed through to the HTML→markdown pipeline. Every page is a real capture
    (``fixtures/fetch_integration/README.md``); the vBulletin and phpBB pages
    advertise feeds on the thread's own host, so following one would show up as a
    second request.
    """

    @_PATCH_SSRF
    async def test_xenforo_thread_not_hijacked(self, _mock_ssrf):
        """A XenForo thread (/threads/...) on a listed XenForo host is read as its page.

        vwvortex's thread page, 2026-12-10. Real XenForo thread pages (vwvortex,
        rdforum and tenforums, 2026-12-10/11) advertise no feed, so this pins the
        read itself: the thread, in one request, never a feed.
        """
        from fetchaller.tools.fetch import fetch_url

        thread_url = "https://www.vwvortex.com/threads/smoke-on-start-up.9588719/"
        session = MockWaferSession(answering("fetch_integration/vwvortex_thread_9588719"))
        with _patch_wafer(session):
            result = await fetch_url(thread_url, timeout=_PARSER_BUDGET)

        assert result.get("content_type") == "markdown"
        assert result["content"].startswith("# Smoke on Start Up")
        assert "a small cloud of smoke from burning oil on start ups" in result["content"]
        assert "[Feed:" not in result["content"]
        assert session.calls == [thread_url]

    @_PATCH_SSRF
    async def test_vbulletin_thread_not_hijacked(self, _mock_ssrf):
        """A vBulletin thread (showthread.php) advertising two RSS feeds → HTML, not feed.

        No host in ``forums._KNOWN_DOMAINS`` runs vBulletin (BimmerPost, once
        listed as vBulletin, now runs its own forum software), so this is
        VBForums, an unlisted vBulletin 4.2.5 board, read 2026-12-11:
        ``is_thread_url`` recognising showthread.php is what keeps Tier 2 from
        swapping the thread for the board's ``external.php?type=RSS2`` feed the
        page links.
        """
        from fetchaller.tools.fetch import fetch_url

        thread_url = "https://www.vbforums.com/showthread.php?912407-VB6-WebBrowser-Navigator&goto=newpost"
        session = MockWaferSession(answering("fetch_integration/vbforums_thread_912407"))
        with _patch_wafer(session):
            result = await fetch_url(thread_url, timeout=_PARSER_BUDGET)

        assert result.get("content_type") == "markdown"
        assert "# [VB6] WebBrowser Navigator" in result["content"]
        assert "[Feed:" not in result["content"]
        assert session.calls == [thread_url]

    @_PATCH_SSRF
    async def test_phpbb_rfd_thread_not_hijacked(self, _mock_ssrf):
        """An RFD thread in its slug form, which links four feeds (board, new
        topics, its forum, the topic itself) → HTML, not feed. Read 2026-12-10,
        at the post anchor the board's own feed linked."""
        from fetchaller.tools.fetch import fetch_url

        thread_url = (
            "https://forums.redflagdeals.com/"
            "amazon-ca-tp-link-archer-tbe400uh-be6500-wifi-7-tri-band-usb-adapter-2836304/#p41427834"
        )
        session = MockWaferSession(answering("fetch_integration/rfd_thread_2836304"))
        with _patch_wafer(session):
            result = await fetch_url(thread_url, timeout=_PARSER_BUDGET)

        assert result.get("content_type") == "markdown"
        assert "# TP-Link Archer TBE400UH, BE6500 WiFi 7 Tri-Band USB Adapter" in result["content"]
        assert "[Feed:" not in result["content"]
        assert session.calls == [thread_url]

    @_PATCH_SSRF
    async def test_phpbb_rfd_viewtopic_thread_not_hijacked(self, _mock_ssrf):
        """The stock ``viewtopic.php?t=`` form, which RFD's own listing feed links,
        is the same thread and must render as HTML. Before this it was treated as a
        listing and replaced by the board's site-wide feed.

        The link as the feed carried it (2026-12-10): RFD answers 302 to the slug
        form, whose page links the board's feeds.
        """
        from fetchaller.tools.fetch import fetch_url

        thread_url = "https://forums.redflagdeals.com/viewtopic.php?t=2836304&amp;p=41427834#p41427834"
        slug_url = (
            "https://forums.redflagdeals.com/"
            "amazon-ca-tp-link-archer-tbe400uh-be6500-wifi-7-tri-band-usb-adapter-2836304/#p41427834"
        )
        session = MockWaferSession(
            answering("fetch_integration/rfd_viewtopic_2836304", "fetch_integration/rfd_thread_2836304")
        )
        with _patch_wafer(session):
            result = await fetch_url(thread_url, timeout=_PARSER_BUDGET)

        assert result.get("content_type") == "markdown"
        assert "# TP-Link Archer TBE400UH, BE6500 WiFi 7 Tri-Band USB Adapter" in result["content"]
        assert "[Feed:" not in result["content"]
        assert session.calls == [thread_url, slug_url]

    @_PATCH_SSRF
    async def test_phpbb_rfd_search_not_hijacked(self, _mock_ssrf):
        """search.php advertises the site-wide feed; following it would return
        "latest posts anywhere" in place of the search result. Read 2026-12-11."""
        from fetchaller.tools.fetch import fetch_url

        search_url = "https://forums.redflagdeals.com/search.php?keywords=roborock"
        session = MockWaferSession(answering("fetch_integration/rfd_search_roborock"))
        with _patch_wafer(session):
            result = await fetch_url(search_url, timeout=_PARSER_BUDGET)

        assert result["content"].startswith("# Keywords: roborock")
        assert "Search found 2071 matches." in result["content"]
        assert "[Feed:" not in result["content"]
        assert session.calls == [search_url]

    def test_a_threads_path_on_an_unlisted_host_is_a_thread(self):
        """URL logic only, no site answer. Tier 2 skips every URL ``is_thread_url``
        accepts (the VBForums test above shows that skip through ``fetch``), and
        a XenForo board that is not listed is known only by its ``/threads/``
        path. No captured XenForo thread page advertises a feed in a ``<link>``
        (vwvortex, rdforum, tenforums, 2026-12-10/11; rdforum's footer RSS is an
        ``<a>``, which discovery does not read), so this rule has no end-to-end
        test."""
        from fetchaller.content.forums import is_thread_url

        assert is_thread_url("https://forum.example/threads/a-thread.1/")
        assert not is_thread_url("https://forum.example/forums/a-forum.2/")


# ---------------------------------------------------------------------------
# Forum listing → feed discovery
# ---------------------------------------------------------------------------


class TestForumListingFeedDiscovery:
    """Forum listings on known domains should transform to feed URLs (Tier 1);
    an unlisted forum's listing finds its feed from the page (Tier 2)."""

    @_PATCH_SSRF
    async def test_known_xenforo_listing_to_feed(self, _mock_ssrf):
        """Known XenForo listing → Tier 1 transforms URL to .rss, returns parsed feed.
        vwvortex's Golf R forum feed, 2026-12-10."""
        from fetchaller.tools.fetch import fetch_url

        listing_url = "https://www.vwvortex.com/forums/golf-vii-r.5357/"
        feed_url = "https://www.vwvortex.com/forums/golf-vii-r.5357/index.rss"

        session = MockWaferSession(answering("fetch_integration/vwvortex_5357_rss"))
        with _patch_wafer(session):
            result = await fetch_url(listing_url, timeout=_PARSER_BUDGET)

        assert result.get("content_type") == "markdown"
        assert result["content"].startswith(f"[Feed: {listing_url}]")
        assert "1. Smoke on Start Up" in result["content"]
        # Should fetch the feed URL, not the listing URL
        assert session.calls == [feed_url]

    @_PATCH_SSRF
    async def test_unknown_forum_with_autodiscoverable_feed(self, _mock_ssrf):
        """An unlisted XenForo board's home page links its feed → autodiscovery (Tier 2).
        Ten Forums' home page and the feed it links, 2026-12-11."""
        from fetchaller.tools.fetch import fetch_url

        listing_url = "https://www.tenforums.com/"
        feed_url = "https://www.tenforums.com/forums/-/index.rss"

        session = MockWaferSession(
            answering("fetch_integration/tenforums_home", "fetch_integration/tenforums_index_rss")
        )
        with _patch_wafer(session):
            result = await fetch_url(listing_url, timeout=_PARSER_BUDGET)

        assert result.get("content_type") == "markdown"
        assert "1. How to remove Microsoft Edge from Start Menu alphabetical list?" in result["content"]
        # Two fetches: original page + autodiscovered feed
        assert session.calls == [listing_url, feed_url]

    @_PATCH_SSRF
    async def test_a_feed_that_never_answers_leaves_the_page(self, _mock_ssrf, virtual_clock, monkeypatch):
        from fetchaller.content.html import _html_to_markdown_sync
        from fetchaller.tools import fetch

        class SilentFeed(MockWaferSession):
            async def get(self, url, **kwargs):
                if url.endswith(".rss"):
                    await asyncio.sleep(60)
                return await super().get(url, **kwargs)

        async def inline(function, *args, **_kwargs):
            return function(*args)

        async def converted(html, is_reddit=False, url=None):
            return _html_to_markdown_sync(html, is_reddit, url)

        monkeypatch.setattr(fetch, "run_isolated", inline)
        monkeypatch.setattr(fetch, "html_to_markdown", converted)
        with _patch_wafer(SilentFeed(answering("fetch_integration/tenforums_home"))):
            result = await fetch.fetch_url("https://www.tenforums.com/", timeout=10)

        assert "# Windows 10 Forums" in result["content"]

    @_PATCH_SSRF
    async def test_unknown_forum_no_feed_falls_through(self, _mock_ssrf):
        """An unlisted forum listing with no feed → falls through to HTML markdown.

        BimmerPost's X1/X2 forum on its own software, 2026-12-10: its only
        ``rel="alternate"`` links are hreflang language versions, not feeds.
        """
        from fetchaller.tools.fetch import fetch_url

        url = "https://u11.bimmerpost.com/forums/showforum/944/general-bmw-x1-and-x2-discussion-u11-u10-2023"
        session = MockWaferSession(answering("fetch_integration/bimmerpost_showforum_944"))
        with _patch_wafer(session):
            result = await fetch_url(url, timeout=_PARSER_BUDGET)

        assert result.get("content_type") == "markdown"
        assert "# General BMW X1 and X2 Discussion (U11 / U10) (2023+) - BIMMERPOST" in result["content"]
        assert "Ceramic Brake Pad Option?" in result["content"]
        assert session.calls == [url]


# ---------------------------------------------------------------------------
# eBay: the seller's description is a page of its own
# ---------------------------------------------------------------------------


class TestEbaySellerDescription:
    """A listing embeds its description from another host, so that section read as empty.

    An auction and its description page, 2026-12-25 (``fixtures/ebay``).
    """

    _LISTING = "https://www.ebay.com/itm/198883390867"
    _DESCRIPTION = "https://itm.ebaydesc.com/itmdesc/198883390867"

    @staticmethod
    def _page(name: str, url: str) -> MockResponse:
        return MockResponse((_FIXTURES / "ebay" / name).read_bytes(), "text/html", 200, url)

    @_PATCH_SSRF
    async def test_a_listing_carries_the_sellers_description(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession({
            self._LISTING: self._page("item_198883390867.html", self._LISTING),
            self._DESCRIPTION: self._page("itmdesc_198883390867.html", self._DESCRIPTION),
        })
        with _patch_wafer(session):
            result = await fetch_url(self._LISTING, timeout=_PARSER_BUDGET)

        assert (
            "## Item description from the seller\n\n> The Brand New Raspberry Pi 5 Model B with 4GB RAM is a powerful"
        ) in result["content"]
        assert "Box is as pictured, please view carefully for full details" in result["content"]
        assert session.calls == [self._LISTING, self._DESCRIPTION]

    @_PATCH_SSRF
    async def test_the_sellers_text_stays_apart_from_ebays_and_whole(self, _mock_ssrf):
        """Its headings read as eBay's own sections, and blocks named like page clutter were dropped."""
        from fetchaller.tools.fetch import fetch_url

        written = (
            '<h1>eBay parts by Joe</h1><h2>Product ratings and reviews</h2><p>4.9 out of 5 stars</p>'
            '<div class="footer">Untested, sold as is.</div>'
        )
        session = MockWaferSession({
            self._LISTING: self._page("item_198883390867.html", self._LISTING),
            self._DESCRIPTION: _html_response(
                f"<html><head><title>eBay</title></head><body>{written}</body></html>", self._DESCRIPTION
            ),
        })
        with _patch_wafer(session):
            result = await fetch_url(self._LISTING, timeout=_PARSER_BUDGET)

        assert (
            "## Item description from the seller\n\n> # eBay parts by Joe\n>\n> ## Product ratings and reviews\n>\n"
            "> 4.9 out of 5 stars\n>\n> Untested, sold as is.\n\n"
        ) in result["content"]

    @_PATCH_SSRF
    @pytest.mark.parametrize(
        "address",
        ["https://itm.ebaydesc.com.example.net/itmdesc/198883390867", "https://itm.ebaydesc.com/itmdesc/111111111111"],
        ids=["another host", "another listing"],
    )
    async def test_only_this_listings_own_description_page_is_read(self, _mock_ssrf, address):
        from fetchaller.tools.fetch import fetch_url

        listing = (_FIXTURES / "ebay" / "item_198883390867.html").read_text().replace(self._DESCRIPTION, address)
        assert address in listing
        session = MockWaferSession({
            self._LISTING: _html_response(listing, self._LISTING),
            address: self._page("itmdesc_198883390867.html", address),
        })
        with _patch_wafer(session):
            result = await fetch_url(self._LISTING, timeout=_PARSER_BUDGET)

        assert session.calls == [self._LISTING]
        assert f"The seller's description is on a page of its own: {address}" in result["content"]

    @_PATCH_SSRF
    async def test_a_description_that_never_answers_leaves_the_listing_and_is_asked_for_next_time(
        self, _mock_ssrf, monkeypatch
    ):
        from fetchaller.cache.response_cache import ResponseCache
        from fetchaller.tools import fetch

        answered = asyncio.Event()

        class Silent(MockWaferSession):
            async def get(self, url, **kwargs):
                if url == TestEbaySellerDescription._DESCRIPTION:
                    await answered.wait()
                return await super().get(url, **kwargs)

        session = Silent({
            self._LISTING: self._page("item_198883390867.html", self._LISTING),
            self._DESCRIPTION: self._page("itmdesc_198883390867.html", self._DESCRIPTION),
        })
        cache = ResponseCache()
        with _patch_wafer(session):
            with monkeypatch.context() as brief:
                brief.setattr(fetch, "_EBAY_DESCRIPTION_SECONDS", 0.05)
                result = await fetch.fetch_url(self._LISTING, timeout=_PARSER_BUDGET, cache=cache)
            answered.set()
            again = await fetch.fetch_url(self._LISTING, timeout=_PARSER_BUDGET, cache=cache)

        assert "**Current bid:** USD 130.0" in result["content"]
        assert f"The seller's description is on a page of its own: {self._DESCRIPTION}" in result["content"]
        assert "The Brand New Raspberry Pi 5 Model B with 4GB RAM" in again["content"]

    @_PATCH_SSRF
    async def test_a_description_that_cannot_be_read_is_named(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession({self._LISTING: self._page("item_198883390867.html", self._LISTING)})
        with _patch_wafer(session):
            result = await fetch_url(self._LISTING, timeout=_PARSER_BUDGET)

        assert (
            "## Item description from the seller\n\n"
            f"The seller's description is on a page of its own: {self._DESCRIPTION}"
        ) in result["content"]


class TestEbaySearch:
    """A search ships a carousel box empty below its results and fills it after load (2026-12-25)."""

    _URL = "https://www.ebay.com/sch/i.html?_nkw=rasbery+pie+5+8gb+bord"

    @_PATCH_SSRF
    async def test_the_empty_box_below_the_results_is_no_missing_section(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        page = MockResponse((_FIXTURES / "ebay" / "search_misspelled.html").read_bytes(), "text/html", 200, self._URL)
        with _patch_wafer(MockWaferSession({self._URL: page})):
            result = await fetch_url(self._URL, timeout=_PARSER_BUDGET)

        assert result["content"].startswith("# Rasbery Pie 5 8GB Bord for sale")


# ---------------------------------------------------------------------------
# URL transforms
# ---------------------------------------------------------------------------


class TestRedditUrlTransform:
    """Normal Reddit URLs should use compact New Reddit JSON.

    Reddit's answers are recordings: ``fixtures/reddit`` (2026-12-10) and
    ``fixtures/fetch_integration`` (2026-12-11). The Retry-After answers and the
    substituted answers (HTML for .json, a redirect to another route) are
    status-only, and the payloads owning the reserved marker key are hostile
    inputs a defence must refuse.
    """

    _HOT = "https://www.reddit.com/r/homelab/hot.json?limit=1"

    @_PATCH_SSRF
    async def test_www_routes_to_json_without_old_reddit(self, _mock_ssrf):
        """r/homelab's top-of-year listing (``fixtures/reddit``). A 1,000-token
        budget asks for the recorded ten posts."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/r/homelab/top/?t=year"
        transport_url = "https://api.reddit.com/r/homelab/top.json?limit=10&raw_json=1&t=year"
        session = MockWaferSession(answering("reddit/listing_homelab_top_year"))
        with patch("fetchaller.tools.reddit_fetch._get_session", AsyncMock(return_value=session)):
            result = await fetch_url(url, max_tokens=1000, reddit_queue=PassthroughRedditQueue())

        assert result.get("content_type") == "markdown"
        assert "1. APC appreciation post" in result["content"]
        assert "https://www.reddit.com/r/homelab/comments/1pshzol/" in result["content"]
        assert "old.reddit.com" not in result["content"]
        assert session.calls == [transport_url]

    @_PATCH_SSRF
    async def test_old_input_is_canonicalized_without_requesting_old(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://old.reddit.com/r/homelab/top/?t=year"
        transport_url = "https://api.reddit.com/r/homelab/top.json?limit=10&raw_json=1&t=year"
        session = MockWaferSession(answering("reddit/listing_homelab_top_year"))
        with patch("fetchaller.tools.reddit_fetch._get_session", AsyncMock(return_value=session)):
            result = await fetch_url(url, max_tokens=1000, reddit_queue=PassthroughRedditQueue())

        assert result.get("content_type") == "markdown"
        assert session.calls == [transport_url]
        assert all("old.reddit.com" not in call for call in session.calls)

    @_PATCH_SSRF
    async def test_raw_old_input_fetches_canonical_new_reddit_html(self, _mock_ssrf):
        """r/Python's wiki page as New Reddit served it (``fixtures/reddit``)."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://old.reddit.com/r/Python/wiki/index/"
        canonical = "https://www.reddit.com/r/Python/wiki/index/"
        page = Recorded("reddit/wiki_python_index_page")
        session = MockWaferSession(answering("reddit/wiki_python_index_page"))
        queue = PassthroughRedditQueue()
        with _patch_wafer(session):
            result = await fetch_url(url, raw=True, reddit_queue=queue)

        assert result["content_type"] == "html"
        # The page itself, as served, up to the output budget.
        assert result["content"][:20_000] == page.text[:20_000]
        assert session.calls == [canonical]
        assert queue.enqueued == 1

    @_PATCH_SSRF
    async def test_special_reddit_subdomains_keep_their_exact_representation(
        self,
        _mock_ssrf,
    ):
        """Each subdomain is asked at its own URL, never rewritten to a www route.

        Their answers on 2026-12-11: oauth and api answer JSON, which comes back
        as it was sent; mod and chat redirect into www, and those redirects are
        Reddit's own, followed through the same queue.
        """
        from fetchaller.tools.fetch import fetch_url

        urls = [
            "https://oauth.reddit.com/api/v1/me",
            "https://mod.reddit.com/mail/all",
            "https://chat.reddit.com/",
            "https://api.reddit.com/r/Python",
        ]
        login = "https://www.reddit.com/login/?dest=https%3A%2F%2Fwww.reddit.com%2Fmail%2Fall"
        session = MockWaferSession(
            answering(
                "fetch_integration/reddit_oauth_me",
                "fetch_integration/reddit_mod_mail",
                "fetch_integration/reddit_mail_all",
                "fetch_integration/reddit_login_mail_all",
                "fetch_integration/reddit_chat_subdomain",
                "fetch_integration/reddit_chat",
                "fetch_integration/reddit_api_python",
            )
        )
        queue = PassthroughRedditQueue()

        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            oauth, mod, chat, api = [
                await fetch_url(url, reddit_queue=queue, timeout=_PARSER_BUDGET) for url in urls
            ]

        assert session.calls == [
            urls[0],
            urls[1],
            "https://www.reddit.com/mail/all",
            login,
            urls[2],
            "https://www.reddit.com/chat/",
            urls[3],
        ]
        assert queue.enqueued == len(session.calls)
        assert oauth["content_type"] == api["content_type"] == "json"
        assert json.loads(oauth["content"]) == Recorded("fetch_integration/reddit_oauth_me").json()
        assert json.loads(api["content"]) == Recorded("fetch_integration/reddit_api_python").json()
        assert mod["content"].startswith(f"[Redirected to: {login}]")
        assert chat["content"].startswith("[Redirected to: https://www.reddit.com/chat/]")

    @_PATCH_SSRF
    async def test_old_html_fallback_note_stays_inside_output_budget(
        self,
        _mock_ssrf,
    ):
        """/premium/ has no JSON route; New Reddit's page, 2026-12-11."""
        from fetchaller.tools.fetch import fetch_url

        source = "https://old.reddit.com/premium/"
        canonical = "https://www.reddit.com/premium/"
        session = MockWaferSession(answering("fetch_integration/reddit_premium"))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(source, max_tokens=30, timeout=_PARSER_BUDGET)

        assert result["content"].startswith(f"[Fetched via: {canonical}]")
        assert len(result["content"]) <= 30 * 4
        assert session.calls == [canonical]

    @_PATCH_SSRF
    async def test_a_real_reddit_page_is_not_read_as_the_server_error_page(self, _mock_ssrf):
        """Reddit once answered /premium/ with its own "Server error" template
        and a 2xx (2026-09-28), which fetch reports as an error. The page it
        served on 2026-12-11 is the page, not that error."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/premium/"
        session = MockWaferSession(answering("fetch_integration/reddit_premium"))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(url, timeout=_PARSER_BUDGET)

        assert "error" not in result
        assert "Premium offers so much more!" in result["content"]

    async def test_cached_old_html_fallback_note_stays_inside_output_budget(self):
        from types import SimpleNamespace

        from fetchaller.tools.fetch import fetch_url

        source = "https://old.reddit.com/settings/privacy/"
        canonical = "https://www.reddit.com/settings/privacy/"

        class CacheHit:
            def get(self, _key):
                return SimpleNamespace(
                    content="Cached privacy details. " * 100,
                    content_type="markdown",
                )

        result = await fetch_url(
            source,
            max_tokens=30,
            cache=CacheHit(),
        )

        assert result["cached"] is True
        assert result["content"].startswith(f"[Fetched via: {canonical}]")
        assert len(result["content"]) <= 30 * 4

    @_PATCH_SSRF
    async def test_explicit_json_remains_raw_json(self, _mock_ssrf):
        """r/homelab's hot.json as Reddit sent it, 2026-12-11."""
        from fetchaller.tools.fetch import (
            _truncate_json_isolated,
            fetch_url,
        )

        session = MockWaferSession(answering("fetch_integration/reddit_homelab_hot_limit1"))
        queue = PassthroughRedditQueue()
        with (
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.search_reddit._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.fetch._truncate_json_isolated",
                wraps=_truncate_json_isolated,
            ) as bounded_json,
        ):
            result = await fetch_url(self._HOT, reddit_queue=queue, timeout=_PARSER_BUDGET)

        assert result["content_type"] == "json"
        assert result["content"] == Recorded("fetch_integration/reddit_homelab_hot_limit1").text
        assert session.calls == [self._HOT]
        assert queue.enqueued == 1
        assert bounded_json.await_count == 1

    @_PATCH_SSRF
    @pytest.mark.parametrize("raw", [False, True])
    async def test_explicit_reddit_json_rejects_redirect_to_profile_html(
        self,
        _mock_ssrf,
        raw,
    ):
        """Reddit's retired gilded listing answered 301 to the profile page (2026-12-11)."""
        from fetchaller.tools.fetch import fetch_url

        source = "https://www.reddit.com/user/spez/gilded.json?limit=25"
        session = MockWaferSession(answering("fetch_integration/reddit_spez_gilded"))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(
                source,
                raw=raw,
                reddit_queue=PassthroughRedditQueue(),
            )

        assert result == {
            "error": (
                "Reddit explicit JSON redirected to a different or non-JSON route."
            )
        }
        assert session.calls == [source]

    @_PATCH_SSRF
    async def test_explicit_reddit_json_rejects_html_without_redirect(
        self,
        _mock_ssrf,
    ):
        """An explicit .json answered as HTML must fail, never render.

        The check reads only the declared type, so the answer is status-only:
        a 200 declaring ``text/html`` with an empty body.
        """
        from fetchaller.tools.fetch import fetch_url

        source = "https://www.reddit.com/r/Python/hot.json?limit=1"
        session = MockWaferSession(default=_status_only(200, source, "text/html"))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(
                source,
                reddit_queue=PassthroughRedditQueue(),
            )

        assert result == {
            "error": (
                "Reddit explicit JSON returned a non-JSON representation."
            )
        }

    @_PATCH_SSRF
    async def test_explicit_reddit_json_rejects_different_json_route_redirect(
        self,
        _mock_ssrf,
    ):
        """A hostile substitution: a redirect to a different JSON route must fail, never be followed."""
        from fetchaller.tools.fetch import fetch_url

        source = "https://www.reddit.com/user/spez/gilded.json?limit=25"
        substitute = "https://www.reddit.com/r/Python/hot.json?limit=25"
        session = MockWaferSession(
            responses={
                source: MockResponse(
                    b"",
                    "application/json",
                    302,
                    source,
                    headers={"location": substitute},
                ),
            },
        )
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(
                source,
                reddit_queue=PassthroughRedditQueue(),
            )

        assert result == {
            "error": (
                "Reddit explicit JSON redirected to a different or non-JSON route."
            )
        }
        assert session.calls == [source]

    @_PATCH_SSRF
    async def test_explicit_reddit_json_invalidates_stale_markdown_cache(
        self,
        _mock_ssrf,
    ):
        from types import SimpleNamespace

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(answering("fetch_integration/reddit_homelab_hot_limit1"))

        class StaleCache:
            invalidated = False

            def get(self, _key):
                return SimpleNamespace(
                    content="# Wrong profile Markdown",
                    content_type="markdown",
                )

            def invalidate(self, _key):
                self.invalidated = True

            def set(self, *_args, **_kwargs):
                pass

        cache = StaleCache()
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(
                self._HOT,
                cache=cache,
                reddit_queue=PassthroughRedditQueue(),
                timeout=_PARSER_BUDGET,
            )

        assert cache.invalidated is True
        assert result["content_type"] == "json"
        assert json.loads(result["content"])["kind"] == "Listing"
        assert session.calls == [self._HOT]

    def test_flat_json_prefix_is_linear_and_parseable(self):
        from fetchaller.tools.fetch import truncate_json

        payload = json.dumps(list(range(20_000)), separators=(",", ":"))
        budget = int(len(payload) * 0.9)
        # The work it took, in CPU seconds: wall time also counts the seconds a loaded machine kept it waiting.
        started = time.thread_time()
        bounded = truncate_json(
            payload,
            max_tokens=budget,
            chars_per_token=1,
        )
        elapsed = time.thread_time() - started

        assert elapsed < 1.0
        assert bounded is not None
        decoded = json.loads(bounded)
        assert decoded[:-1] == list(range(len(decoded) - 1))

        # The marker has to say how much of the array is missing: a valid,
        # plausible-looking prefix is otherwise indistinguishable from the whole
        # thing. "" is the path of the root container itself.
        marker = decoded[-1]["_fetchaller_truncated"]
        assert marker["path"] == ""
        assert marker["total"] == 20_000
        assert marker["included"] == len(decoded) - 1
        assert marker["included"] < marker["total"]
        assert marker["bytes_total"] == len(payload)

    @_PATCH_SSRF
    async def test_explicit_json_over_budget_is_parseable_uncached(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        listing = Recorded("fetch_integration/reddit_homelab_hot_limit1")
        session = MockWaferSession(answering("fetch_integration/reddit_homelab_hot_limit1"))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(
                self._HOT, max_tokens=80, reddit_queue=PassthroughRedditQueue(), timeout=_PARSER_BUDGET
            )

        assert result["content_type"] == "json"
        assert len(result["content"]) <= 80 * 4
        decoded = json.loads(result["content"])
        # Whole values up to the cut; the post itself is cut short and says so.
        assert decoded["kind"] == "Listing"
        assert decoded["data"]["after"] == listing.json()["data"]["after"]

        marker = decoded["_fetchaller_truncated"]
        assert marker["path"] == "data.children[0].data"
        assert marker["included"] < marker["total"] == len(listing.json()["data"]["children"][0]["data"])
        assert marker["bytes_total"] == len(listing.text)

    async def test_explicit_json_over_budget_is_parseable_from_cache(self):
        from types import SimpleNamespace

        from fetchaller.tools.fetch import fetch_url

        source = "https://old.reddit.com/r/homelab/hot.json?limit=1"
        listing = Recorded("fetch_integration/reddit_homelab_hot_limit1")

        class CacheHit:
            def get(self, _key):
                return SimpleNamespace(
                    content=listing.text,
                    content_type="application/json",
                )

            def invalidate(self, _key):
                raise AssertionError("valid JSON cache entry must be served")

        result = await fetch_url(source, max_tokens=80, cache=CacheHit(), timeout=_PARSER_BUDGET)

        assert result["cached"] is True
        assert result["content_type"] == "application/json"
        assert len(result["content"]) <= 80 * 4
        decoded = json.loads(result["content"])
        assert decoded["kind"] == "Listing"
        assert decoded["data"]["after"] == listing.json()["data"]["after"]

        marker = decoded["_fetchaller_truncated"]
        assert marker["included"] < marker["total"]

    @_PATCH_SSRF
    async def test_valid_json_too_small_for_marker_returns_budget_error(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(answering("fetch_integration/reddit_homelab_hot_limit1"))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(
                self._HOT,
                max_tokens=5,
                reddit_queue=PassthroughRedditQueue(),
                timeout=_PARSER_BUDGET,
            )

        assert result == {
            "error": ("JSON exceeds maxTokens; increase maxTokens to return a useful whole-value prefix.")
        }

    async def test_cached_valid_json_budget_error_does_not_invalidate_or_refetch(
        self,
    ):
        from types import SimpleNamespace

        from fetchaller.tools.fetch import fetch_url

        source = "https://old.reddit.com/r/homelab/hot.json?limit=1"

        class CacheHit:
            invalidated = False

            def get(self, _key):
                return SimpleNamespace(
                    content=Recorded("fetch_integration/reddit_homelab_hot_limit1").text,
                    content_type="application/json",
                )

            def invalidate(self, _key):
                self.invalidated = True

        cache = CacheHit()
        result = await fetch_url(source, max_tokens=5, cache=cache, timeout=_PARSER_BUDGET)

        assert result["error"].startswith("JSON exceeds maxTokens")
        assert result["cached"] is True
        assert cache.invalidated is False

    @_PATCH_SSRF
    async def test_json_marker_collision_is_budget_error_uncached(self, _mock_ssrf):
        """A hostile payload that owns the reserved marker key: never overwritten, never mistaken for our marker."""
        from fetchaller.tools.fetch import _JSON_BUDGET_ERROR, fetch_url

        url = "https://www.reddit.com/r/homelab/hot.json?limit=1"
        payload = {
            "_fetchaller_truncated": False,
            "payload": "x" * 1000,
        }
        session = MockWaferSession(
            default=MockResponse(
                json.dumps(payload).encode(),
                "application/json",
                200,
                url,
            )
        )
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(
                url,
                max_tokens=20,
                reddit_queue=PassthroughRedditQueue(),
                timeout=_PARSER_BUDGET,
            )

        assert result == {"error": _JSON_BUDGET_ERROR}
        assert session.calls == [url]

    async def test_cached_json_marker_collision_is_not_invalidated_or_refetched(self):
        """The cached form of the same hostile payload."""
        from types import SimpleNamespace

        from fetchaller.tools.fetch import _JSON_BUDGET_ERROR, fetch_url

        source = "https://old.reddit.com/r/homelab/hot.json?limit=1"

        class CacheHit:
            invalidated = False

            def get(self, _key):
                return SimpleNamespace(
                    content=json.dumps(
                        {
                            "_fetchaller_truncated": False,
                            "payload": "x" * 1000,
                        }
                    ),
                    content_type="application/json",
                )

            def invalidate(self, _key):
                self.invalidated = True

        cache = CacheHit()
        result = await fetch_url(source, max_tokens=20, cache=cache, timeout=_PARSER_BUDGET)

        assert result["error"] == _JSON_BUDGET_ERROR
        assert result["cached"] is True
        assert result["url"] == "https://www.reddit.com/r/homelab/hot.json?limit=1"
        assert cache.invalidated is False

    @pytest.mark.parametrize("first_request", ["search", "browse", "explicit_json"])
    @_PATCH_SSRF
    async def test_reddit_shared_session_never_carries_a_prior_callers_referer(
        self,
        _mock_ssrf,
        first_request,
    ):
        """A durable identity may share cookies/TLS, never a caller's URL.

        Reddit's answers to exactly these reads (2026-12-11; the wiki page
        2026-12-10): a post search and an explicit .json carrying the caller's
        query, a hot listing, then a raw read of an unrelated page.
        """

        from fetchaller.tools.browse_reddit import browse_reddit
        from fetchaller.tools.fetch import fetch_url
        from fetchaller.tools.search_reddit import search_reddit

        secret = "caller-a-private-query"
        raw_url = "https://www.reddit.com/r/Python/wiki/index/"
        explicit_url = f"https://www.reddit.com/r/python/hot.json?query={secret}"
        # Post search is the app's SearchPosts GraphQL read (REST search.json
        # is refused logged out), POSTed with no headers of ours; hot is still
        # a REST read (new/rising are the app's GraphQL feed).
        session = MockWaferSession(
            answering(
                "fetch_integration/reddit_search_python_query",
                "fetch_integration/reddit_python_hot_limit1",
                "fetch_integration/reddit_python_hot_query",
                "reddit/wiki_python_index_page",
            )
        )
        queue = PassthroughRedditQueue()
        with (
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.search_reddit._get_session",
                AsyncMock(return_value=session),
            ),
        ):
            if first_request == "search":
                first = await search_reddit(
                    secret,
                    subreddit="python",
                    sort="new",
                    limit=1,
                    queue=queue,
                )
                assert session.posted_json == [Recorded("fetch_integration/reddit_search_python_query").request["json"]]
            elif first_request == "browse":
                first = await browse_reddit("python", sort="hot", limit=1, queue=queue)
            else:
                first = await fetch_url(explicit_url, reddit_queue=queue, timeout=_PARSER_BUDGET)
            second = await fetch_url(raw_url, raw=True, reddit_queue=queue)

        assert "error" not in first
        assert "error" not in second
        assert secret not in second["content"]
        assert len(session.request_headers) == 2
        for method, headers in zip(
            session.request_methods, session.request_headers, strict=True
        ):
            if method == "POST":
                # The GraphQL search carries no headers of ours at all.
                assert headers == {}
            else:
                assert headers["Referer"] == "https://www.reddit.com/"
            assert secret not in json.dumps(headers)

    @_PATCH_SSRF
    async def test_explicit_json_429_applies_dynamic_backoff_to_shared_queue(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(
            default=_status_only(429, self._HOT, "application/json", headers={"retry-after": "91"})
        )
        queue = PassthroughRedditQueue()
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(self._HOT, reddit_queue=queue)

        assert result["error"] == "Rate limited (HTTP 429). Retry after 91 seconds."
        assert queue.enqueued == 1
        assert queue.backoffs == [(429, 91.0)]

    @_PATCH_SSRF
    async def test_explicit_json_unstructured_403_applies_retry_after(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(
            default=_status_only(403, self._HOT, "application/json", headers={"retry-after": "37"})
        )
        queue = PassthroughRedditQueue()
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(self._HOT, reddit_queue=queue, timeout=_PARSER_BUDGET)

        assert result["error"] == "HTTP 403"
        assert queue.enqueued == 1
        assert queue.backoffs == [(403, 37.0)]

    @_PATCH_SSRF
    async def test_explicit_json_content_state_403_does_not_poison_queue(
        self,
        _mock_ssrf,
    ):
        """A quarantined community's about.json: Reddit's structured 403
        (``"reason": "quarantined"``), 2026-12-11."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/r/TheRedPill/about.json"
        session = MockWaferSession(answering("fetch_integration/reddit_quarantined_about"))
        queue = PassthroughRedditQueue()
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(url, reddit_queue=queue, timeout=_PARSER_BUDGET)

        assert result["error"] == "HTTP 403"
        assert queue.enqueued == 1
        assert queue.backoffs == []

    @_PATCH_SSRF
    @pytest.mark.parametrize(
        ("first", "status"), [(_HOT, 429), (_HOT, 403), ("https://api.reddit.com/r/homelab/hot", 429)]
    )
    async def test_a_refusal_holds_the_reads_already_waiting(self, _mock_ssrf, first, status):
        """The next one went out before the hold was set, and the API host's hold was put on web pages."""
        from fetchaller.queue.reddit_queue import RedditRequestQueue
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(
            default=_status_only(status, first, "application/json", headers={"retry-after": "600"})
        )
        queue = RedditRequestQueue()
        with patch("fetchaller.tools.browse_reddit._get_session", AsyncMock(return_value=session)):
            _refused, *waiting = await asyncio.gather(
                *(fetch_url(url, reddit_queue=queue, timeout=_PARSER_BUDGET) for url in (first, self._HOT, self._HOT))
            )
        await queue.stop()

        assert session.calls == [first]
        assert all("Reddit read not sent" in read["error"] for read in waiting)

    async def test_short_link_redirect_is_reclassified_to_compact_json(self):
        """redd.it's 301 (2026-12-11) into the thread ``fixtures/reddit`` holds.

        The thread JSON is refused to logged-out clients: the post comes from
        /by_id and the comments from the app's PostComments read, asked at a
        4,000-token budget (40 comments, depth 4) as they were recorded.
        """
        from fetchaller.tools.fetch import fetch_url

        short = "https://redd.it/1wxmzo5"
        by_id_transport_url = "https://api.reddit.com/by_id/t3_1wxmzo5.json?raw_json=1"
        redirect_session = MockWaferSession(answering("fetch_integration/reddit_shortlink_1wxmzo5"))
        reddit_session = MockWaferSession(answering("reddit/thread_1wxmzo5_by_id"))
        comments = Recorded("reddit/thread_1wxmzo5_comments")
        reddit_session.post = AsyncMock(return_value=comments)

        async def _rac(_host):
            return False, ["203.0.113.10"]

        with (
            patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)),
            _patch_wafer(redirect_session),
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=reddit_session),
            ),
        ):
            result = await fetch_url(short, max_tokens=4000, reddit_queue=PassthroughRedditQueue())

        assert result["content_type"] == "markdown"
        assert "Quick reminder to pull out the wireless card out of your LG smart tv" in result["content"]
        assert "OP may you flip this board for showing its back?" in result["content"]
        assert redirect_session.calls == [short]
        assert reddit_session.calls == [by_id_transport_url]
        payload = reddit_session.post.await_args.kwargs["json"]
        assert reddit_session.post.await_args.args == ("https://gql-fed.reddit.com/",)
        assert payload["operationName"] == "PostComments"
        assert payload["variables"]["id"] == "t3_1wxmzo5"
        assert payload["variables"]["count"] == 40
        assert payload["variables"]["maxDepth"] == 4
        assert payload == comments.request["json"]


class TestJsonTruncationIsSelfDescribing:
    """A truncated listing must not read as a complete short one.

    The encoder emits valid JSON on purpose, which is exactly what makes the
    loss invisible: a board cut to 7 of 747 jobs parses cleanly and looks like a
    company with 7 openings. The marker is the only thing that distinguishes
    them, so it carries counts rather than a bare flag.
    """

    @staticmethod
    def _marker(text, max_tokens, chars_per_token=4):
        from fetchaller.tools.fetch import truncate_json

        bounded = truncate_json(text, max_tokens=max_tokens, chars_per_token=chars_per_token)
        assert bounded is not None
        assert len(bounded) <= max_tokens * chars_per_token
        decoded = json.loads(bounded)  # never emit unparseable JSON
        # A dict carries the marker as a member; an array as a trailing element.
        holder = decoded if isinstance(decoded, dict) else decoded[-1]
        return decoded, holder["_fetchaller_truncated"]

    def test_marker_counts_the_records_that_were_dropped(self):
        payload = json.dumps(
            {"jobs": [{"id": i, "title": f"Job {i}", "location": "SF"} for i in range(747)]}
        )
        decoded, marker = self._marker(payload, max_tokens=2000)

        assert marker["path"] == "jobs"
        assert marker["total"] == 747
        assert marker["included"] == len(decoded["jobs"])
        assert marker["included"] < 747
        assert marker["bytes_total"] == len(payload)

    def test_marker_blames_the_array_not_the_half_written_record(self):
        """The innermost cut container is the wrong one to report.

        Stopping mid-record leaves a partly-serialized job object as the
        innermost truncation. Reporting that ("1 of 4 fields") hides the only
        number that matters — that the array lost hundreds of records.
        """
        payload = json.dumps({"jobs": [{"a": 1, "b": 2, "c": 3, "d": 4} for _ in range(500)]})
        _decoded, marker = self._marker(payload, max_tokens=200)

        assert marker["path"] == "jobs"
        assert marker["total"] == 500

    def test_marker_stays_truthy_for_callers_that_only_check_presence(self):
        payload = json.dumps({"jobs": [{"id": i} for i in range(400)]})
        _decoded, marker = self._marker(payload, max_tokens=100)

        assert marker  # `if data.get("_fetchaller_truncated"):` still works

    def test_top_level_array_reports_the_root_container(self):
        payload = json.dumps([{"id": i, "name": f"item {i}"} for i in range(500)])
        decoded, marker = self._marker(payload, max_tokens=200)

        assert marker["path"] == ""  # the document root itself
        assert marker["total"] == 500
        assert marker["included"] == len(decoded) - 1  # the marker is the last element

    def test_nested_container_path_locates_the_cut(self):
        payload = json.dumps({"data": {"results": [{"x": i} for i in range(400)]}, "meta": {"p": 1}})
        _decoded, marker = self._marker(payload, max_tokens=200)

        assert marker["path"] == "data.results"
        assert marker["total"] == 400

    def test_awkward_keys_are_quoted_so_the_path_stays_unambiguous(self):
        """A key named "data.results" must not render like data -> results."""
        payload = json.dumps({"data.results": [{"x": i} for i in range(400)]})
        _decoded, marker = self._marker(payload, max_tokens=200)

        assert marker["path"] == '["data.results"]'
        assert marker["total"] == 400

    def test_complete_json_is_never_marked(self):
        from fetchaller.tools.fetch import truncate_json

        payload = json.dumps({"jobs": [{"id": 1}, {"id": 2}]})
        bounded = truncate_json(payload, max_tokens=25_000)

        assert bounded == payload
        assert "_fetchaller_truncated" not in json.loads(bounded)

    def test_source_owning_the_reserved_key_is_never_overwritten(self):
        from fetchaller.tools.fetch import _JsonBudgetExceededError, truncate_json

        payload = json.dumps({"_fetchaller_truncated": "mine", "jobs": [{"id": i} for i in range(400)]})
        with pytest.raises(_JsonBudgetExceededError):
            truncate_json(payload, max_tokens=100)


class TestURLValidation:
    async def test_malformed_ports_and_embedded_credentials_return_clean_errors(self):
        from fetchaller.tools.fetch import fetch_url

        for url in (
            "https://example.com:99999/",
            "https://example.com:not-a-port/",
            "https://user:secret@example.com/",
        ):
            result = await fetch_url(url)
            assert "error" in result
            assert "unexpected" not in result["error"].lower()


# ---------------------------------------------------------------------------
# Content type dispatch
# ---------------------------------------------------------------------------


class TestContentTypeDispatch:
    """fetch_url() must return the correct content_type for each MIME type.

    The JSON, text, SVG, PNG and oversized or slow HTML bodies are literal
    inputs on reserved ``example.com`` hosts, claimed as no real site's answer:
    they test our own dispatch and parser bounds. The feed and the HTML page are
    real captures.
    """

    @_PATCH_SSRF
    async def test_json(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(
            default=MockResponse(
                content=b'{"key": "value"}',
                content_type="application/json",
                status_code=200,
                url="https://api.example.com/data",
            )
        )
        with _patch_wafer(session):
            result = await fetch_url("https://api.example.com/data", timeout=_PARSER_BUDGET)
        assert result["content_type"] == "json"
        assert '"key"' in result["content"]

    @_PATCH_SSRF
    async def test_plain_text(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(
            default=MockResponse(
                content=b"Hello world",
                content_type="text/plain",
                status_code=200,
                url="https://example.com/file.txt",
            )
        )
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/file.txt")
        assert result["content_type"] == "text"
        assert "Hello world" in result["content"]

    @_PATCH_SSRF
    async def test_malformed_dayforce_preflight_preserves_visible_html(
        self,
        _mock_ssrf,
    ):
        """Malformed input meant to break the Dayforce preflight (a numeric
        ``clientNamespace``), on a reserved host that is no real site: the page's
        visible text must survive the parser refusing it."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://example.com/careers"
        malformed = {
            "runtimeConfig": {"BASE_URL": "https://jobs.dayforcehcm.com"},
            "query": {
                "clientNamespace": 42,
                "careerSiteXRefCode": "BOARD",
            },
        }
        html = (
            "<html><body><h1>Visible careers</h1>"
            "<p>Real page content</p>"
            '<script id="__NEXT_DATA__" type="application/json">'
            f"{json.dumps(malformed)}</script></body></html>"
        )
        session = MockWaferSession(default=_html_response(html, url))
        with _patch_wafer(session):
            result = await fetch_url(url, timeout=_PARSER_BUDGET)

        assert "error" not in result
        assert "Visible careers" in result["content"]
        assert "Real page content" in result["content"]

    @_PATCH_SSRF
    async def test_rss_xml(self, _mock_ssrf):
        """Ten Forums' site-wide RSS feed, 2026-12-11."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.tenforums.com/forums/-/index.rss"
        session = MockWaferSession(answering("fetch_integration/tenforums_index_rss"))
        with _patch_wafer(session):
            result = await fetch_url(url, timeout=_PARSER_BUDGET)
        assert result["content_type"] == "markdown"
        assert result["content"].startswith("# Windows 10 Forums")
        assert "1. How to remove Microsoft Edge from Start Menu alphabetical list?" in result["content"]

    @_PATCH_SSRF
    async def test_html(self, _mock_ssrf):
        """example.com as it answered on 2026-12-11."""
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(answering("fetch_integration/example_com"))
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/", timeout=_PARSER_BUDGET)
        assert result["content_type"] == "markdown"
        assert result["content"].startswith("# Example Domain")

    @_PATCH_SSRF
    async def test_oversized_html_returns_safe_processing_error(self, _mock_ssrf):
        from fetchaller.content.html import _MAX_HTML_INPUT_CHARS
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(
            default=_html_response(
                "x" * (_MAX_HTML_INPUT_CHARS + 1),
                "https://example.com/oversized",
            )
        )
        with _patch_wafer(session):
            result = await fetch_url(
                "https://example.com/oversized",
                timeout=10,
            )
        assert result["error"].startswith("HTML input is too large")
        assert "content" not in result

    @_PATCH_SSRF
    async def test_fetch_timeout_reaps_html_worker_before_next_fetch(self, _mock_ssrf):
        import multiprocessing

        from fetchaller.tools.fetch import fetch_url

        slow_html = "<html><body>" + ("<p>content that requires conversion</p>" * 100_000) + "</body></html>"
        session = MockWaferSession(
            default=_html_response(
                slow_html,
                "https://example.com/slow",
            )
        )
        with _patch_wafer(session):
            timed_out = await fetch_url(
                "https://example.com/slow",
                timeout=0.02,
            )

        assert timed_out["error"].startswith("Request timed out after 0.02s")
        assert not any(child.name == "fetchaller-html-parser" for child in multiprocessing.active_children())

        session.default = _html_response(
            "<html><body><p>after fetch timeout</p></body></html>",
            "https://example.com/after-timeout",
        )
        with _patch_wafer(session):
            subsequent = await fetch_url(
                "https://example.com/after-timeout",
                timeout=_PARSER_BUDGET,
            )
        assert subsequent["content_type"] == "markdown"
        assert subsequent["content"] == "after fetch timeout"

    @_PATCH_SSRF
    async def test_svg_returned_as_raw_xml(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'
        session = MockWaferSession(
            default=MockResponse(
                content=svg,
                content_type="image/svg+xml",
                status_code=200,
                url="https://example.com/logo.svg",
            )
        )
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/logo.svg")
        assert result["content_type"] == "svg"
        assert "<svg" in result["content"]
        assert "<rect" in result["content"]

    @_PATCH_SSRF
    async def test_png_returns_metadata_summary(self, _mock_ssrf):
        import struct

        from fetchaller.tools.fetch import fetch_url

        # Minimal PNG: 8-byte signature + IHDR chunk declaring 42x17
        png = (
            b"\x89PNG\r\n\x1a\n"
            + b"\x00\x00\x00\rIHDR"
            + struct.pack(">II", 42, 17)
            + b"\x08\x06\x00\x00\x00"
            + b"\x00" * 4
        )
        session = MockWaferSession(
            default=MockResponse(
                content=png,
                content_type="image/png",
                status_code=200,
                url="https://example.com/pic.png",
                headers={
                    "content-type": "image/png",
                    "content-length": str(len(png)),
                    "last-modified": "Wed, 14 Aug 2024 19:19:46 GMT",
                    "etag": '"abc123"',
                },
            )
        )
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/pic.png")
        assert result["content_type"] == "text"
        content = result["content"]
        assert "[Image: image/png]" in content
        assert "Filename: pic.png" in content
        assert "Dimensions: 42x17" in content
        assert "Modified: Wed, 14 Aug 2024" in content
        assert "abc123" in content


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


class TestErrorHandling:
    """fetch_url() must return error dicts for invalid/failed requests."""

    async def test_invalid_protocol(self):
        from fetchaller.tools.fetch import fetch_url

        result = await fetch_url("ftp://example.com/file")
        assert "error" in result
        assert "Invalid protocol" in result["error"]

    @_PATCH_SSRF
    async def test_ssrf_blocked(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        # Simulate SSRF detection
        _mock_ssrf.return_value = HostVerdict("internal.corp", True, [], BLOCK_PRIVATE)
        result = await fetch_url("https://internal.corp/secret")
        assert "error" in result
        assert "private" in result["error"].lower()
        # Reset for other tests
        _mock_ssrf.return_value = HostVerdict("public.example", False, [])

    @_PATCH_SSRF
    async def test_timeout(self, _mock_ssrf):
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.WaferTimeout("https://example.com/slow", 10.0))
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/slow")
        assert "error" in result
        assert "timed out" in result["error"].lower()

    @_PATCH_SSRF
    async def test_connection_error(self, _mock_ssrf):
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.ConnectionFailed("https://example.com/down", reason="ECONNREFUSED"))
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/down")
        assert "error" in result
        # Updated contract: the raw Rust/OS token is translated. It used to be
        # pasted through verbatim, which for a TLS failure meant a ~700-char
        # struct dump containing the wheel's build path and the one useful word
        # buried 300 characters in.
        assert "refused" in result["error"].lower()
        assert "nothing is listening" in result["error"].lower()

    @_PATCH_SSRF
    async def test_http_429(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(default=_status_only(429, "https://example.com/api", "text/plain"))
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/api")
        assert "error" in result
        assert "429" in result["error"]

    @_PATCH_SSRF
    async def test_http_404(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(default=_status_only(404, "https://example.com/missing", "text/html"))
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/missing")
        assert "error" in result
        assert "404" in result["error"]

    @_PATCH_SSRF
    async def test_challenge_detected(self, _mock_ssrf):
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.ChallengeDetected("cloudflare", "https://protected.example.com", 403))
        with _patch_wafer(session):
            result = await fetch_url("https://protected.example.com")
        assert "error" in result
        assert "cloudflare" in result["error"].lower()
        assert "larger timeout" not in result["error"]  # no browser: the budget was not the limit

    @_PATCH_SSRF
    async def test_a_challenge_that_spent_the_budget_says_to_raise_the_timeout(self, _mock_ssrf):
        # eBay from the Linux image, 2026-11-03: a cold read goes through the
        # browser (5-25 s), so the 10 s default failed with "Try again", and
        # trying again at 10 s fails the same way.
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.ChallengeDetected("akamai", "https://www.ebay.ca/sch/i.html", 403))
        with _patch_wafer(session):
            result = await fetch_url("https://www.ebay.ca/sch/i.html?_nkw=x", timeout=3, browser_solver=object())
        assert "akamai" in result["error"]
        assert "used up the 3s timeout" in result["error"]
        assert "timeout=60" in result["error"]

    @_PATCH_SSRF
    async def test_a_challenge_with_budget_left_keeps_the_plain_message(self, _mock_ssrf):
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.ChallengeDetected("akamai", "https://www.ebay.ca/sch/i.html", 403))
        with (
            _patch_wafer(session),
            patch("fetchaller.tools.fetch._render_after_challenge", AsyncMock(return_value=None)),
        ):
            result = await fetch_url("https://www.ebay.ca/sch/i.html?_nkw=x", timeout=60, browser_solver=object())
        assert "could not be bypassed" in result["error"]
        assert "larger timeout" not in result["error"]

    @_PATCH_SSRF
    async def test_reddit_refused_explicit_json_never_reaches_the_browser(self, _mock_ssrf):
        """A thread's .json is refused to every logged-out client; say so."""
        import wafer

        from fetchaller.tools.browse_reddit import REDDIT_REFUSED_MESSAGE
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/r/Python/comments/abc123.json"
        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.RequestBlocked("reddit", url, 403))
        render = AsyncMock(return_value=None)
        with (
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=session),
            ),
            _patch_wafer(session),
            patch("fetchaller.tools.fetch._render_after_challenge", render),
        ):
            result = await fetch_url(
                url,
                reddit_queue=PassthroughRedditQueue(),
                browser_solver=object(),
            )

        assert result["error"] == REDDIT_REFUSED_MESSAGE
        render.assert_not_awaited()

    @_PATCH_SSRF
    async def test_explicit_reddit_json_names_a_withheld_app_token(self, _mock_ssrf):
        """It said Reddit refuses the listing to everyone, which a new token puts right."""
        import wafer

        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/r/Python/hot.json"
        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.RequestBlocked("reddit", url, 403))
        session.reddit_bootstrap_state = lambda: {"app_last_outcome": "token", "app_last_status": 403}
        with (
            patch("fetchaller.tools.browse_reddit._get_session", AsyncMock(return_value=session)),
            _patch_wafer(session),
        ):
            result = await fetch_url(url, reddit_queue=PassthroughRedditQueue())

        assert "app token, which Reddit did not grant" in result["error"]

    @_PATCH_SSRF
    async def test_a_failed_homedepot_solve_holds_its_pages(self, _mock_ssrf):
        """One failed homedepot.com solve; the next page read sends nothing.

        Twice on 2026-10-07 a run of failed solves was followed by Akamai
        refusing the gateway for ~20 minutes, so a failed solve holds pages
        instead of letting the next request try again.
        """
        import wafer

        from fetchaller import ratelimit
        from fetchaller.homedepot import com
        from fetchaller.tools.fetch import fetch_url

        class _NoWait:
            async def wait(self, extra_delay: float = 0.0) -> None:
                return None

        url = "https://www.homedepot.com/c/ab/how-to-use-a-drill/9ba683603be9fa5395fab9022a5fa8b"
        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.ChallengeDetected("akamai", url, 403))
        with (
            _patch_wafer(session),
            patch.object(ratelimit, "homedepot_com_limiter", _NoWait()),
            patch("fetchaller.tools.fetch._render_after_challenge", AsyncMock(return_value=None)),
            patch.object(com, "_page_hold_until", 0.0),
        ):
            first = await fetch_url(url, browser_solver=object())
            calls = session.get.await_count
            second = await fetch_url(url, browser_solver=object())

        assert "akamai bot detection" in first["error"]
        assert "Akamai refuse the site's data gateway" in first["error"]
        assert "not trying homedepot.com pages again for 10 minutes" in second["error"]
        assert session.get.await_count == calls  # the held read never reached the site

    @_PATCH_SSRF
    async def test_a_homedepot_challenge_without_a_browser_holds_nothing(self, _mock_ssrf):
        import wafer

        from fetchaller import ratelimit
        from fetchaller.homedepot import com
        from fetchaller.tools.fetch import fetch_url

        class _NoWait:
            async def wait(self, extra_delay: float = 0.0) -> None:
                return None

        url = "https://www.homedepot.com/c/customer_service"
        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.ChallengeDetected("akamai", url, 403))
        with (
            _patch_wafer(session),
            patch.object(ratelimit, "homedepot_com_limiter", _NoWait()),
            patch.object(com, "_page_hold_until", 0.0),
        ):
            result = await fetch_url(url)
            assert com.page_hold_remaining() == 0.0

        assert "data gateway" not in result["error"]

    @_PATCH_SSRF
    async def test_rate_limited_exception(self, _mock_ssrf):
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.RateLimited("https://api.example.com/limited", retry_after=60.0))
        with _patch_wafer(session):
            result = await fetch_url("https://api.example.com/limited")
        assert "error" in result
        assert "429" in result["error"] or "rate limited" in result["error"].lower()


# ---------------------------------------------------------------------------
# SSRF DNS pinning + per-hop redirect validation
# ---------------------------------------------------------------------------


class TestSSRFPinning:
    """The fetch host is pinned to its pre-validated IPs, and every redirect hop
    is validated before we connect to it (closing the DNS-rebinding window)."""

    async def test_fetch_pins_validated_ips(self):
        """The session is built with resolve={host: ips} and follow_redirects=False."""
        from fetchaller.tools.fetch import fetch_url

        captured: dict = {}
        session = MockWaferSession(default=_html_response("<html><body>ok</body></html>", "https://pin.example/"))

        def _factory(*args, **kwargs):
            captured.update(kwargs)
            return session

        async def _rac(_host):
            return (False, ["203.0.113.7"])

        with (
            patch("fetchaller.tools.fetch.wafer.AsyncSession", side_effect=_factory),
            patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)),
        ):
            result = await fetch_url("https://pin.example/page", timeout=_PARSER_BUDGET)

        assert "content" in result
        assert captured.get("resolve") == {"pin.example": ["203.0.113.7"]}
        assert captured.get("follow_redirects") is False

    async def test_redirect_to_private_host_blocked(self):
        """A redirect to an internal host is refused before we connect to it."""
        from fetchaller.tools.fetch import fetch_url

        async def _rac(host):
            # public start host is fine; the redirect target is internal
            return (True, []) if host == "internal.corp" else (False, [])

        start = "https://public.example/start"
        redirect = MockResponse(
            content=b"",
            content_type="text/html",
            status_code=302,
            url=start,
            headers={"location": "https://internal.corp/secret"},
        )
        session = MockWaferSession(responses={start: redirect})
        with patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)), _patch_wafer(session):
            result = await fetch_url(start)

        assert "error" in result
        assert "private" in result["error"].lower()
        # We refused before ever connecting to the internal host.
        assert session.calls == [start]

    async def test_same_host_redirect_followed(self):
        """A same-host redirect is followed (validated) and returns final content."""
        from fetchaller.tools.fetch import fetch_url

        async def _rac(_host):
            return (False, ["198.51.100.9"])

        start = "https://blog.example/a"
        final = "https://blog.example/b"
        redirect = MockResponse(
            content=b"",
            content_type="text/html",
            status_code=301,
            url=start,
            headers={"location": "/b"},
        )
        final_resp = _html_response("<html><body>arrived</body></html>", final)
        session = MockWaferSession(responses={start: redirect, final: final_resp})
        with patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)), _patch_wafer(session):
            result = await fetch_url(start, timeout=_PARSER_BUDGET)

        assert "arrived" in result["content"].lower()
        assert session.calls == [start, final]

    async def test_final_host_must_be_validated(self):
        """Defense in depth: a 200 whose final URL host we never validated is
        rejected (guards against a browser/native passthrough surfacing an
        unvetted host without going through the per-hop validation)."""
        from fetchaller.tools.fetch import fetch_url

        # Requested a public host, but the response claims to come from loopback.
        sneaky = MockResponse(
            content=b"<html>internal secret</html>",
            content_type="text/html",
            status_code=200,
            url="http://127.0.0.1/private",
        )
        session = MockWaferSession(responses={"https://public.example/": sneaky})

        async def _rac(_host):
            return (False, [])

        with patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)), _patch_wafer(session):
            result = await fetch_url("https://public.example/")

        assert "error" in result
        assert "unvalidated host (127.0.0.1)" in result["error"].lower()
        assert "internal secret" not in result["error"]

    async def test_final_host_empty_is_rejected(self):
        """Fail closed: a response with no determinable final host is rejected,
        not accepted (the check must not skip when the host is empty)."""
        from fetchaller.tools.fetch import fetch_url

        nohost = MockResponse(content=b"secret", content_type="text/html", status_code=200, url="")
        session = MockWaferSession(responses={"https://public.example/": nohost})

        async def _rac(_host):
            return (False, [])

        with patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)), _patch_wafer(session):
            result = await fetch_url("https://public.example/")

        assert "error" in result
        assert "unvalidated host" in result["error"].lower()

    async def test_trailing_dot_host_not_false_rejected(self):
        """Host canonicalization matches wafer: a trailing-dot request host is
        validated as example.com, so wafer's canonicalized example.com response
        is accepted, not falsely rejected."""
        from fetchaller.tools.fetch import fetch_url

        # Request Example.COM. — wafer canonicalizes the dispatched URL, so the
        # response comes back with url https://example.com/ .
        resp = MockResponse(
            content=b"<html>ok</html>", content_type="text/html", status_code=200, url="https://example.com/"
        )
        session = MockWaferSession(default=resp)

        async def _rac(_host):
            return (False, [])

        with patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)), _patch_wafer(session):
            result = await fetch_url("https://Example.COM./", timeout=_PARSER_BUDGET)

        assert "content" in result  # not falsely rejected
        assert "ok" in result["content"].lower()

    async def test_autodiscovered_feed_to_internal_host_refused(self):
        """SSRF: a forum page whose autodiscovered feed <link> points to an
        internal host must NOT be fetched — the feed host (from page content) is
        validated fail-closed before we connect, like the main fetch."""
        from fetchaller.tools.fetch import fetch_url

        listing_url = "https://new-forum.example.com/forums/general.1/"
        feed_url = "http://169.254.169.254/latest/meta-data/"  # cloud metadata
        listing_html = f"""<html id="XF">
<head><link rel="alternate" type="application/rss+xml" href="{feed_url}"></head>
<body><div class="p-body">Forum listing content</div></body>
</html>"""

        async def _rac(host):
            # public listing host is fine; the feed's internal host is blocked
            return (True, []) if host == "169.254.169.254" else (False, [])

        session = MockWaferSession(
            responses={listing_url: _html_response(listing_html, listing_url)},
        )
        with patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)), _patch_wafer(session):
            result = await fetch_url(listing_url, timeout=_PARSER_BUDGET)

        # Returned the page as markdown, never fetched the internal "feed".
        assert result.get("content_type") == "markdown"
        assert "forum listing content" in result["content"].lower()
        assert feed_url not in session.calls
        assert session.calls == [listing_url]


# ---------------------------------------------------------------------------
# wafer 0.3.2 cleanups: charset via resp.text, total-budget timeout, size cap
# ---------------------------------------------------------------------------


class TestWaferCleanups:
    def test_fetchresult_text_decodes_charset(self):
        """FetchResult.text uses wafer's charset-aware decode (header → meta → utf-8)."""
        from fetchaller.tools.fetch import FetchResult

        sjis = FetchResult(
            content="日本語".encode("shift_jis"),
            content_type="text/html; charset=shift_jis",
            status_code=200,
            final_url="https://x/",
            headers={"content-type": "text/html; charset=shift_jis"},
        )
        assert sjis.text == "日本語"
        # utf-8 fallback when no charset declared
        plain = FetchResult(
            content=b"hello", content_type="text/plain", status_code=200, final_url="https://x/", headers={}
        )
        assert plain.text == "hello"

    def test_fetchresult_text_uses_content_type_field_not_headers(self):
        """content_type is the source of truth even with empty / mismatched-case headers."""
        from fetchaller.tools.fetch import FetchResult

        # No headers at all — must still honor the declared charset.
        r = FetchResult(
            content="日本語".encode("shift_jis"),
            content_type="text/html; charset=shift_jis",
            status_code=200,
            final_url="https://x/",
            headers={},
        )
        assert r.text == "日本語"
        # A title-cased header with a WRONG charset must not win over content_type.
        r2 = FetchResult(
            content="café".encode("latin-1"),
            content_type="text/html; charset=latin-1",
            status_code=200,
            final_url="https://x/",
            headers={"Content-Type": "text/html; charset=utf-8"},
        )
        assert r2.text == "café"

    async def test_timeout_is_strict_end_to_end_budget(self):
        """The caller's timeout is both the wafer total and outer call budget."""
        from datetime import timedelta

        from fetchaller.tools.fetch import (
            MAX_RESPONSE_SIZE,
            fetch_url,
        )

        captured: dict = {}
        session = MockWaferSession(default=_html_response("<html>ok</html>", "https://t.example/"))

        def _factory(*args, **kwargs):
            captured.update(kwargs)
            return session

        async def _rac(_host):
            return (False, ["1.2.3.4"])

        with (
            patch("fetchaller.tools.fetch.wafer.AsyncSession", side_effect=_factory),
            patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)),
        ):
            await fetch_url("https://t.example/", timeout=10)

        assert captured["attempt_timeout"] == timedelta(seconds=10)  # per-attempt cap = caller's timeout
        assert captured["timeout"] == timedelta(seconds=10)
        assert captured["max_response_size"] == MAX_RESPONSE_SIZE

    async def test_response_too_large_returns_error(self):
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.ResponseTooLarge("https://big.example/", 999, 100))
        with (
            _patch_wafer(session),
            patch(
                "fetchaller.tools.fetch.check_host",
                new_callable=AsyncMock,
                return_value=HostVerdict("big.example", False, []),
            ),
        ):
            result = await fetch_url("https://big.example/")
        assert "error" in result
        assert "too large" in result["error"].lower()


class TestInterceptorCacheNamespace:
    """The structured-intercept cache must not read back a generic-HTML fallback
    entry (they share normalize_url but the interceptor namespaces its key), and
    a failed structured fetch must retry rather than serve the stale fallback.
    """

    async def test_generic_fallback_not_served_as_structured(self):
        from fetchaller.cache.response_cache import ResponseCache
        from fetchaller.config import load_config
        from fetchaller.content.url import normalize_url
        from fetchaller.tools.fetch import fetch_url

        cfg = load_config()
        cache = ResponseCache.from_config(cfg)
        url = "https://www.aliexpress.com/item/1005009999999999.html"

        # A prior generic-HTML fallthrough cached under the PLAIN key.
        cache.set(normalize_url(url), "GENERIC-HTML-FALLBACK", "markdown")

        with (
            _PATCH_SSRF,
            patch(
                "fetchaller.aliexpress.product.get_product",
                new=AsyncMock(return_value={"content": "STRUCTURED-API-RESULT"}),
            ) as gp,
        ):
            r1 = await fetch_url(url, max_tokens=25000, cache=cache, config=cfg)
            # Interceptor must NOT serve the generic fallback; it calls the API.
            assert r1["content"].startswith("STRUCTURED")
            assert gp.await_count == 1

            # Second call is served from the interceptor's OWN namespaced entry.
            r2 = await fetch_url(url, max_tokens=25000, cache=cache, config=cfg)
            assert r2["content"].startswith("STRUCTURED")
            assert r2.get("cached") is True
            assert gp.await_count == 1  # not re-fetched

        # The plain generic key is left untouched.
        assert cache.get(normalize_url(url)).content == "GENERIC-HTML-FALLBACK"

    async def test_alibaba_search_intercept_preserves_caller_timeout(self):
        from fetchaller.tools.fetch import fetch_url

        url = (
            "https://www.alibaba.com/trade/search?"
            "SearchText=timeout-propagation-unique"
            "&page=3&sortType=PRICE_DESC&minPrice=2.5&maxPrice=9"
        )
        with (
            _PATCH_SSRF,
            patch(
                "fetchaller.alibaba.search.search_alibaba",
                new=AsyncMock(return_value={"content": "STRUCTURED-SEARCH-RESULT"}),
            ) as search,
        ):
            result = await fetch_url(url, timeout=37)

        assert result["content"] == "STRUCTURED-SEARCH-RESULT"
        assert search.await_args.kwargs["timeout"] == 37
        assert search.await_args.kwargs["page"] == 3
        assert search.await_args.kwargs["sort"] == "price_desc"
        assert search.await_args.kwargs["min_price"] == 2.5
        assert search.await_args.kwargs["max_price"] == 9.0

    async def test_other_commerce_intercepts_preserve_timeout_and_filters(self, virtual_clock):
        from fetchaller.tools.fetch import fetch_url

        aliexpress_product_url = "https://www.aliexpress.com/item/1005009999999911.html"
        alibaba_product_url = "https://www.alibaba.com/product-detail/Timeout-Widget_1600999999911.html"
        aliexpress_search_url = (
            "https://www.aliexpress.com/w/wholesale-timeout-widget.html?"
            "page=4&sortType=total_tranpro_desc&minPrice=3.5&maxPrice=12"
        )

        with (
            _PATCH_SSRF,
            patch(
                "fetchaller.aliexpress.product.get_product",
                new=AsyncMock(return_value={"content": "AE-PRODUCT"}),
            ) as ae_product,
            patch(
                "fetchaller.alibaba.product.get_product",
                new=AsyncMock(return_value={"content": "ALIBABA-PRODUCT"}),
            ) as alibaba_product,
            patch(
                "fetchaller.aliexpress.search.search_aliexpress",
                new=AsyncMock(return_value={"content": "AE-SEARCH"}),
            ) as ae_search,
        ):
            assert (await fetch_url(aliexpress_product_url, timeout=37))["content"] == "AE-PRODUCT"
            assert (await fetch_url(alibaba_product_url, timeout=38))["content"] == "ALIBABA-PRODUCT"
            assert (await fetch_url(aliexpress_search_url, timeout=39))["content"] == "AE-SEARCH"

        assert ae_product.await_args.kwargs["timeout"] == 37
        assert alibaba_product.await_args.kwargs["timeout"] == 38
        assert ae_search.await_args.kwargs["timeout"] == 39
        assert ae_search.await_args.kwargs["page"] == 4
        assert ae_search.await_args.kwargs["sort"] == "orders"
        assert ae_search.await_args.kwargs["min_price"] == 3.5
        assert ae_search.await_args.kwargs["max_price"] == 12.0

    async def test_search_intercepts_decode_encoded_scientific_filters(self):
        from fetchaller.tools.fetch import fetch_url

        alibaba_url = (
            "https://www.alibaba.com/trade/search?SearchText=large-filter-unique&minPrice=1e%2B20&maxPrice=2e%2B20"
        )
        aliexpress_url = (
            "https://www.aliexpress.com/w/wholesale-large-filter-unique.html?minPrice=1e%2B20&maxPrice=2e%2B20"
        )
        with (
            _PATCH_SSRF,
            patch(
                "fetchaller.alibaba.search.search_alibaba",
                new=AsyncMock(return_value={"content": "ALIBABA"}),
            ) as alibaba_search,
            patch(
                "fetchaller.aliexpress.search.search_aliexpress",
                new=AsyncMock(return_value={"content": "ALIEXPRESS"}),
            ) as aliexpress_search,
        ):
            assert (await fetch_url(alibaba_url))["content"] == "ALIBABA"
            assert (await fetch_url(aliexpress_url))["content"] == "ALIEXPRESS"

        assert alibaba_search.await_args.kwargs["min_price"] == 1e20
        assert alibaba_search.await_args.kwargs["max_price"] == 2e20
        assert aliexpress_search.await_args.kwargs["min_price"] == 1e20
        assert aliexpress_search.await_args.kwargs["max_price"] == 2e20


class TestHangIsBoundedByTheCallerTimeout:
    """A hang must degrade to a failed fetch, never to a stuck process.

    Reported against wellfound.com: an instant 403 bot challenge after which the
    solver hung and the configured timeout was ignored, freezing two long-running
    crawler processes for ~2 hours each. The interceptor path is the hazard —
    site handlers run their own sessions with their own budgets, and wellfound's
    is 90s regardless of what the caller asked for.

    The hangs run on the virtual clock (elapsed is in its seconds), so each test also checks that its hang was
    reached: the clock jumps to the deadline when the fetch waits on a thread before getting there.
    """

    async def test_a_never_returning_interceptor_still_honours_the_timeout(self, virtual_clock):
        import asyncio
        import time as _time

        from fetchaller.tools.fetch import fetch_url

        hung = []

        async def _never_returns(*args, **kwargs):
            hung.append(True)
            await asyncio.sleep(3600)

        async def _rac(_host):
            return (False, ["1.2.3.4"])

        with (
            patch("fetchaller.wellfound.page.get_wellfound", side_effect=_never_returns),
            patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)),
        ):
            started = _time.monotonic()
            result = await fetch_url("https://wellfound.com/jobs", timeout=2)
            elapsed = _time.monotonic() - started

        assert hung
        assert "error" in result
        assert "timed out" in result["error"]
        assert elapsed < 5, f"outer deadline did not fire: {elapsed:.1f}s"

    async def test_a_hanging_transport_still_honours_the_timeout(self, virtual_clock):
        import asyncio
        import time as _time

        from fetchaller.tools.fetch import fetch_url

        hung = []

        class _HangingSession:
            def __init__(self, *args, **kwargs):
                pass

            async def get(self, *args, **kwargs):
                hung.append(True)
                await asyncio.sleep(3600)

            async def request(self, *args, **kwargs):
                hung.append(True)
                await asyncio.sleep(3600)

        async def _rac(_host):
            return (False, ["1.2.3.4"])

        with (
            patch("fetchaller.tools.fetch.wafer.AsyncSession", _HangingSession),
            patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)),
        ):
            started = _time.monotonic()
            result = await fetch_url("https://slow.example/", timeout=2)
            elapsed = _time.monotonic() - started

        assert hung
        assert "error" in result
        assert "timed out" in result["error"]
        assert elapsed < 5, f"outer deadline did not fire: {elapsed:.1f}s"

    async def test_wellfound_receives_the_callers_budget(self):
        """Without this the request runs on a 90s session budget that a caller
        asking for 10s never agreed to."""
        from fetchaller.tools.fetch import fetch_url

        captured: dict = {}

        async def _capture(url, browser_solver=None, timeout=None):
            captured["timeout"] = timeout
            return {"content": "ok"}

        async def _rac(_host):
            return (False, ["1.2.3.4"])

        with (
            patch("fetchaller.wellfound.page.get_wellfound", side_effect=_capture),
            patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)),
        ):
            await fetch_url("https://wellfound.com/jobs", timeout=12)

        assert captured["timeout"] == 12.0


# ---------------------------------------------------------------------------
# Content-Type sniffing — the header is not the last word on the media type
# ---------------------------------------------------------------------------


def _make_test_pdf(text: str = "Hello from a mislabelled PDF") -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    writer = pymupdf.TextWriter(page.rect)
    writer.append((72, 72), text)
    writer.write_text(page)
    content = doc.tobytes()
    doc.close()
    return content


_PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class TestContentTypeSniffing:
    """S3/CDN-hosted files carry the uploader's Content-Type, not the file's.

    reolink.us serves its spec-sheet PDFs as ``multipart/form-data;`` — the
    dispatch used to reject them as an unsupported type even though the body
    starts with ``%PDF-``.
    """

    def test_file_signature_overrides_the_declared_type(self):
        from fetchaller.tools.fetch import sniff_content_type

        assert sniff_content_type(b"%PDF-1.5\n%\xb5\xed\xae\xfb", "multipart/form-data") == "application/pdf"
        assert sniff_content_type(_PNG_1PX, "application/octet-stream") == "image/png"
        # Even a type the dispatch understands loses to the bytes.
        assert sniff_content_type(b"%PDF-1.4\n", "text/html") == "application/pdf"

    def test_an_accurate_header_is_left_alone(self):
        from fetchaller.tools.fetch import sniff_content_type

        assert sniff_content_type(b"%PDF-1.5\n", "application/pdf") is None
        assert sniff_content_type(_PNG_1PX, "image/png") is None
        assert sniff_content_type(b"<html><body>hi</body></html>", "text/html") is None
        # Markup shape is weak evidence: a dispatchable header still wins.
        assert sniff_content_type(b"<html>not really</html>", "text/plain") is None
        assert sniff_content_type(b'{"a": 1}', "application/json") is None

    def test_markup_fills_in_for_an_undispatchable_type(self):
        from fetchaller.tools.fetch import sniff_content_type

        assert sniff_content_type(b"\xef\xbb\xbf<!DOCTYPE html>\n<html>", "application/octet-stream") == "text/html"
        assert sniff_content_type(b'  <?xml version="1.0"?><rss>', "binary/octet-stream") == "application/xml"
        assert sniff_content_type(b"<rss version='2.0'>", "") == "application/rss+xml"

    def test_unidentifiable_bytes_keep_the_declared_type(self):
        from fetchaller.tools.fetch import sniff_content_type

        assert sniff_content_type(b"\x00\x01\x02\x03binary junk", "application/octet-stream") is None
        assert sniff_content_type(b"", "multipart/form-data") is None
        # "BM" alone is printable ASCII — a bad size field is not a bitmap.
        assert sniff_content_type(b"BM garbage that is not a bitmap", "application/octet-stream") is None

    @_PATCH_SSRF
    async def test_pdf_served_as_multipart_form_data_is_extracted(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://home-cdn.example.com/specs-pdf/doorbell.pdf"
        session = MockWaferSession(
            {
                url: MockResponse(
                    content=_make_test_pdf(),
                    content_type="multipart/form-data;",
                    status_code=200,
                    url=url,
                )
            }
        )
        with _patch_wafer(session):
            result = await fetch_url(url, timeout=_PARSER_BUDGET)

        assert "error" not in result
        assert result["content_type"] == "pdf"
        assert "Hello from a mislabelled PDF" in result["content"]

    @_PATCH_SSRF
    async def test_image_served_as_octet_stream_is_summarized(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://cdn.example.com/uploads/logo.png"
        session = MockWaferSession(
            {
                url: MockResponse(
                    content=_PNG_1PX,
                    content_type="application/octet-stream",
                    status_code=200,
                    url=url,
                )
            }
        )
        with _patch_wafer(session):
            result = await fetch_url(url)

        assert "error" not in result
        assert "[Image: image/png]" in result["content"]

    @_PATCH_SSRF
    async def test_html_served_as_octet_stream_becomes_markdown(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://cdn.example.com/page"
        session = MockWaferSession(
            {
                url: MockResponse(
                    content=b"<html><head><title>Mislabelled</title></head><body><p>Real content here.</p></body></html>",
                    content_type="application/octet-stream",
                    status_code=200,
                    url=url,
                )
            }
        )
        with _patch_wafer(session):
            result = await fetch_url(url, timeout=_PARSER_BUDGET)

        assert "error" not in result
        assert result["content_type"] == "markdown"
        assert "Real content here." in result["content"]

    @_PATCH_SSRF
    async def test_unidentifiable_binary_still_reports_unsupported(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://cdn.example.com/firmware.bin"
        session = MockWaferSession(
            {
                url: MockResponse(
                    content=b"\x00\x01\x02\x03\x04not a known format",
                    content_type="application/octet-stream",
                    status_code=200,
                    url=url,
                )
            }
        )
        with _patch_wafer(session):
            result = await fetch_url(url)

        assert "Unsupported content type" in result["error"]


class TestRenderFallbackOnChallenge:
    """A WAF challenge must try wafer's render path before giving up.

    `get()` and `render()` do not have the same reach on interstitials.
    Measured on support.lutron.com (Imperva): `get()` raises ChallengeDetected
    even with a real system-Chrome solver attached, while `render()` returns
    200 with 110,305 bytes of the article. Returning the error without trying
    render meant fetchaller reported "could not be bypassed" for a page wafer
    could already fetch.
    """

    def _session(self, *, content=b"<html><body>Real page</body></html>", status=200, raises=None):
        class FakeResponse:
            status_code = status
            url = "https://support.example.com/article"
            headers = {"content-type": "text/html"}

            def __init__(self, body):
                self.content = body

        class FakeSession:
            async def render(self, url, timeout=None):
                if raises is not None:
                    raise raises
                return FakeResponse(content)

        return FakeSession()

    async def _call(self, session, *, method="GET", solver=object(), deadline_in=120.0):
        from fetchaller.tools.fetch import _render_after_challenge

        return await _render_after_challenge(
            session,
            "https://support.example.com/article",
            method=method,
            browser_solver=solver,
            deadline=time.monotonic() + deadline_in,
        )

    async def test_a_challenged_get_is_retried_through_render(self):
        out = await self._call(self._session())
        assert out is not None
        assert out.status_code == 200
        assert b"Real page" in out.content

    async def test_post_is_never_rendered(self):
        # A render is a navigation: it cannot carry the caller's method, body
        # or headers, so replaying a POST would send something never asked for.
        assert await self._call(self._session(), method="POST") is None

    async def test_no_solver_means_no_fallback(self):
        assert await self._call(self._session(), solver=None) is None

    async def test_an_exhausted_deadline_is_respected(self):
        assert await self._call(self._session(), deadline_in=1.0) is None

    async def test_a_failing_render_falls_back_to_the_original_error(self):
        assert await self._call(self._session(raises=RuntimeError("boom"))) is None

    async def test_an_empty_render_is_not_treated_as_success(self):
        assert await self._call(self._session(content=b"")) is None

    async def test_a_page_refused_in_the_browser_too_keeps_the_original_error(self):
        # wafer after 0.8.5 returns a refusal page under its own status; a missing page is an answer.
        assert await self._call(self._session(status=403)) is None
        assert (await self._call(self._session(status=404))).status_code == 404


# ---------------------------------------------------------------------------
# Vacuum Wars: the comparison tool is read from its own uncached host
# ---------------------------------------------------------------------------


_VW_COMPARE = "https://vacuumwars.com/compare/robot-vacuums/"
_VW_LEAN = "https://compare.vacuumwars.com/compare/robot-vacuums/"


class TestVacuumWarsReadsTheUncachedHost:
    """The WordPress page is a cached copy of the tool's own dataset.

    Its Cache-Control says 600s, but a sibling page on that origin was served
    in a layout the Internet Archive dates five weeks earlier, and which that
    page had already stopped using days before, so the header bounds nothing.
    The tool's own host is uncached and has only ever been observed level with
    or ahead of the cached page, so a structured read of the tool goes there
    and says that it did. The lag on this page specifically was measured once
    at three records and closed within hours, so routing is justified on bytes
    -- 370 KB smaller, array 2 KB in rather than 285 KB -- not on that number.

    The pages are ``fixtures/vacuumwars``: the tool from its own host
    (2026-12-10) and from WordPress (2026-12-11), both cut to the same 16
    records. A host that fails is a status-only answer.
    """

    @_PATCH_SSRF
    async def test_compare_url_is_read_from_the_lean_host(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(answering("fetch_integration/vacuumwars_lean"))
        with _patch_wafer(session):
            result = await fetch_url(_VW_COMPARE, timeout=_PARSER_BUDGET)

        assert session.calls == [_VW_LEAN]
        assert "[Fetched via: " + _VW_LEAN in result["content"]
        assert "Dreame X60 Max Ultra Complete" in result["content"]

    @_PATCH_SSRF
    async def test_the_vanity_domain_routes_too(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(answering("fetch_integration/vacuumwars_lean"))
        with _patch_wafer(session):
            await fetch_url("https://robotvacs.com/", timeout=_PARSER_BUDGET)

        assert session.calls == [_VW_LEAN]

    @_PATCH_SSRF
    async def test_a_failing_lean_host_falls_back_and_says_so(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession({
            _VW_LEAN: _status_only(503, _VW_LEAN),
            **answering("fetch_integration/vacuumwars_wordpress"),
        })
        with _patch_wafer(session):
            result = await fetch_url(_VW_COMPARE, timeout=_PARSER_BUDGET)

        assert session.calls == [_VW_LEAN, _VW_COMPARE]
        # Silence here would hand back a cached copy as though it were current.
        assert "did not answer with the dataset" in result["content"]
        assert "can lag behind" in result["content"]
        assert "Dreame X60 Max Ultra Complete" in result["content"]

    @_PATCH_SSRF
    async def test_a_200_without_the_dataset_also_falls_back(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        # A lean host answering 200 without the array (here an empty body) must
        # not have the SPA's "No products found." rendered as the answer; the
        # WordPress page carries that same empty state in its shell.
        session = MockWaferSession({
            _VW_LEAN: _status_only(200, _VW_LEAN),
            **answering("fetch_integration/vacuumwars_wordpress"),
        })
        with _patch_wafer(session):
            result = await fetch_url(_VW_COMPARE, timeout=_PARSER_BUDGET)

        assert session.calls == [_VW_LEAN, _VW_COMPARE]
        assert "compare.vacuumwars.com answered without the dataset" in result["content"]
        assert "Dreame X60 Max Ultra Complete" in result["content"]
        assert "No products found" not in result["content"]

    @_PATCH_SSRF
    async def test_both_hosts_failing_reports_against_the_asked_url(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(default=_status_only(503, _VW_LEAN))
        with _patch_wafer(session):
            result = await fetch_url(_VW_COMPARE)

        assert "error" in result

    @_PATCH_SSRF
    async def test_raw_is_fetched_as_named(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        # raw=True is a byte contract for the URL the caller named.
        session = MockWaferSession(answering("fetch_integration/vacuumwars_wordpress"))
        with _patch_wafer(session):
            await fetch_url(_VW_COMPARE, raw=True)

        assert session.calls == [_VW_COMPARE]

    @_PATCH_SSRF
    async def test_settled_routes_are_left_alone(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        # /page/2/, the -vs- URLs and /compare/ all have settled behaviour that
        # routing must not disturb. /page/2/ and the -vs- page answer 404 (here
        # status-only); /compare/ answers 301 to the article announcing the
        # tool, and the Top 20 is an ordinary article (recorded 2026-12-10).
        article = "https://vacuumwars.com/compare-robot-vacuums-by-features-and-test-data/"
        vs = "https://vacuumwars.com/compare/robot-vacuums/dreame_x60_max_ultra_complete-vs-eufy_omni_s2/"
        page2 = "https://vacuumwars.com/compare/robot-vacuums/page/2/"
        for url, answers, expected in (
            (page2, {page2: _status_only(404, page2)}, [page2]),
            (vs, {vs: _status_only(404, vs)}, [vs]),
            (
                "https://vacuumwars.com/compare/",
                answering(
                    "fetch_integration/vacuumwars_compare_redirect",
                    "fetch_integration/vacuumwars_compare_article",
                ),
                ["https://vacuumwars.com/compare/", article],
            ),
            (
                "https://vacuumwars.com/vacuum-wars-best-robot-vacuums/",
                answering("fetch_integration/vacuumwars_top20"),
                ["https://vacuumwars.com/vacuum-wars-best-robot-vacuums/"],
            ),
        ):
            session = MockWaferSession(answers)
            with _patch_wafer(session):
                await fetch_url(url, timeout=_PARSER_BUDGET)
            assert session.calls == expected, url


class TestFccidContinueGate:
    """fcc.report now redirects to fccid.io, which could answer 200 with a
    click-through cookie gate. Rendered, it read as a short, successful page.

    wafer solves the gate inline, and fccid.io served none to a cold session on
    2026-12-11, so no real gate is on record and the gate itself is untested
    here; what is pinned is that a real filing is never mistaken for it.
    """

    def test_a_real_filing_is_not_the_gate(self):
        """fccid.io's ESP-WROOM-32 filing as it answered on 2026-12-11, whole."""
        from fetchaller.content.fcc import is_fccid_continue_gate

        filing = Recorded("fetch_integration/fccid_2AC7Z-ESPWROOM32")
        assert not is_fccid_continue_gate(filing.text, filing.url)


class _CookieRecordingSession(MockWaferSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cookies: list[tuple[str, str]] = []

    def add_cookie(self, raw_set_cookie: str, url: str) -> None:
        self.cookies.append((raw_set_cookie, url))


class TestShopLocaleCookies:
    """The generic fetch session carries each shop's own display-locale cookie
    (``shopping_locale.py``), so a page is priced in the marketplace's currency
    rather than the egress IP's (amazon.com answered a Canadian IP in CAD).

    Amazon's answers are recorded (``fixtures/amazon``, 2026-12-10; the http
    redirect 2026-12-11). Where only the request matters, the answer is
    status-only.
    """

    _AMAZON = "https://www.amazon.com/dp/B09B8V1LZ3"
    _PIN = "i18n-prefs=USD; Domain=amazon.com; Path=/"

    @_PATCH_SSRF
    async def test_amazon_page_is_read_in_its_marketplace_currency(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = _CookieRecordingSession(answering("fetch_integration/amazon_com_dp_B09B8V1LZ3"))

        with _patch_wafer(session):
            result = await fetch_url(self._AMAZON, timeout=_PARSER_BUDGET)

        assert "error" not in result
        assert session.cookies == [(self._PIN, self._AMAZON)]

    @_PATCH_SSRF
    async def test_pinned_aliexpress_read_carries_the_shopping_locale(self, _mock_ssrf, monkeypatch):
        from fetchaller.tools.fetch import fetch_url

        monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
        monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")
        url = "https://www.aliexpress.com/p/calp-plus/index.html"
        session = _CookieRecordingSession(default=_status_only(200, url))

        with _patch_wafer(session):
            await fetch_url(url, timeout=_PARSER_BUDGET)

        assert session.cookies == [
            ("aep_usuc_f=site=glo&c_tp=GBP&region=GB&b_locale=en_US; Domain=.aliexpress.com; Path=/", url)
        ]

    @_PATCH_SSRF
    async def test_other_sites_get_no_locale_cookie(self, _mock_ssrf, monkeypatch):
        from fetchaller.tools.fetch import fetch_url

        monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
        monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")
        url = "https://example.com/"
        session = _CookieRecordingSession(default=_status_only(200, url))

        with _patch_wafer(session):
            await fetch_url(url, timeout=_PARSER_BUDGET)

        assert session.cookies == []

    @_PATCH_SSRF
    async def test_every_same_host_hop_is_pinned(self, _mock_ssrf):
        """amazon.com's http URL answers 301 to the https one, on the same host."""
        # A same-host redirect reuses the session, and a rotation on the first
        # hop empties its jar (wafer 0.7.11), so the pin goes on per request.
        from fetchaller.tools.fetch import fetch_url

        plain = "http://www.amazon.com/dp/B09B8V1LZ3"
        session = _CookieRecordingSession(
            answering("fetch_integration/amazon_http_redirect", "fetch_integration/amazon_com_dp_B09B8V1LZ3")
        )

        with _patch_wafer(session):
            result = await fetch_url(plain, timeout=_PARSER_BUDGET)

        assert "error" not in result
        assert session.calls == [plain, self._AMAZON]
        assert session.cookies == [(self._PIN, plain), (self._PIN, self._AMAZON)]

    async def test_render_fallback_repins_an_emptied_jar(self, monkeypatch):
        # A challenged get() rotates and retires before it raises, and both
        # start an empty jar. The render that follows must carry the pin again,
        # which wafer >= 0.7.11 seeds into the browser. The render's answer is
        # the page wafer's browser rendered for this product with the GB pin
        # set (fixtures/aliexpress, 2026-12-11).
        from fetchaller.tools.fetch import _render_after_challenge

        monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
        monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")
        url = "https://www.aliexpress.com/item/1005006121923099.html"
        rendered = (_FIXTURES / "aliexpress" / "item_1005006121923099_browser_render_gb.html").read_bytes()

        class Response:
            status_code = 200
            headers = {"content-type": "text/html"}
            content = rendered

        class RetiredSession:
            def __init__(self):
                self.jar: list[tuple[str, str]] = []  # emptied by the retirement
                self.jar_at_render: list[tuple[str, str]] | None = None

            def add_cookie(self, raw_set_cookie, cookie_url):
                self.jar.append((raw_set_cookie, cookie_url))

            async def render(self, render_url, timeout=None):
                self.jar_at_render = list(self.jar)
                response = Response()
                response.url = render_url
                return response

        session = RetiredSession()
        out = await _render_after_challenge(
            session,
            url,
            method="GET",
            browser_solver=object(),
            deadline=time.monotonic() + 60,
        )

        assert out is not None
        assert session.jar_at_render == [
            ("aep_usuc_f=site=glo&c_tp=GBP&region=GB&b_locale=en_US; Domain=.aliexpress.com; Path=/", url)
        ]


def _failing_check(html, skip=None):
    raise RuntimeError("the check failed")


class TestMissingContentWarning:
    """A Staples search page as served: its menus around an empty main region."""

    _URL = "https://shop.example/search?q=paper"

    def _session(self):
        html = (_FIXTURES / "js_render/staples_search_empty_main.html").read_text(encoding="utf-8")
        return _patch_wafer(MockWaferSession({self._URL: _html_response(html, self._URL)}))

    @_PATCH_SSRF
    async def test_a_page_asked_for_with_a_header_gets_it_too(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        with self._session():
            result = await fetch_url(self._URL, headers={"Accept-Language": "fr-CA"}, timeout=_PARSER_BUDGET)

        assert result["content"].startswith("[possibly_js_rendered: this page came back without its main content")

    @_PATCH_SSRF
    async def test_a_check_that_did_not_finish_is_said_and_the_page_not_kept(self, _mock_ssrf):
        from fetchaller.cache.response_cache import ResponseCache
        from fetchaller.tools.fetch import fetch_url

        cache = ResponseCache()
        with self._session():
            with patch("fetchaller.tools.fetch.js_render.collect_shell_evidence", _failing_check):
                unchecked = await fetch_url(self._URL, cache=cache, timeout=_PARSER_BUDGET)
            checked = await fetch_url(self._URL, cache=cache, timeout=_PARSER_BUDGET)

        assert unchecked["content"].startswith("[Not checked for content that had not loaded")
        assert checked["content"].startswith("[possibly_js_rendered")


class TestBraveResultLinks:
    _LINK = (
        "https://search.brave.com/go/v1/"
        "AQq94xNGtPKKawMQzAGdj9Tvqapofgjww_OC8rkbgLIr6K658A7FQZr2PKMqfBxi"
    )

    async def test_a_brave_link_is_resolved_then_read_like_any_url(self):
        from fetchaller.tools.fetch import fetch_url

        resolved = AsyncMock(return_value={"url": "https://docs.python.org/3/library/asyncio.html"})
        impl = AsyncMock(return_value={"content": "# asyncio", "content_type": "markdown"})
        with (
            patch("fetchaller.search.resolve_brave_link", resolved),
            patch("fetchaller.tools.fetch._fetch_url_impl", impl),
        ):
            result = await fetch_url(self._LINK, timeout=30)

        assert result["content"].startswith(
            "[Brave result link resolved to https://docs.python.org/3/library/asyncio.html]"
        )
        assert impl.await_args.kwargs["url"] == "https://docs.python.org/3/library/asyncio.html"

    @pytest.mark.parametrize(("named_none", "timeout"), [(True, 45), (False, 10)])
    async def test_a_brave_link_takes_its_destinations_default_timeout(self, named_none, timeout):
        from fetchaller.tools.fetch import fetch_url

        resolved = AsyncMock(return_value={"url": "https://www.ebay.com/itm/198883390867"})
        impl = AsyncMock(return_value={"content": "# listing", "content_type": "markdown"})
        with (
            patch("fetchaller.search.resolve_brave_link", resolved),
            patch("fetchaller.tools.fetch._fetch_url_impl", impl),
        ):
            await fetch_url(self._LINK, timeout=10, timeout_is_default=named_none)

        assert impl.await_args.kwargs["timeout"] == timeout

    @_PATCH_SSRF
    async def test_a_reader_after_a_brave_link_ends_in_time_to_give_its_reason(
        self, _mock_ssrf, monkeypatch, virtual_clock
    ):
        """Given the whole timeout after a slow link, it was cut off, and a bare "timed out" replaced its reason."""
        from fetchaller.costco import grs
        from fetchaller.costco import search as costco_search
        from fetchaller.tools.fetch import fetch_url

        async def resolved(*_args, **_kwargs):
            await asyncio.sleep(3)
            return {"url": "https://www.costco.ca/s?keyword=laptop"}

        async def refused(*_args, **_kwargs):
            raise grs.GrsError("HTTP 503")

        async def silent(**_kwargs):
            await asyncio.sleep(3600)

        monkeypatch.setattr("fetchaller.search.resolve_brave_link", resolved)
        monkeypatch.setattr(grs, "site_config", refused)
        monkeypatch.setattr(costco_search.api, "search", silent)
        result = await fetch_url(self._LINK, timeout=10)

        assert "HTTP 503" in result["error"]

    async def test_an_unresolved_brave_link_is_an_error_and_fetches_nothing(self):
        from fetchaller.tools.fetch import fetch_url

        resolved = AsyncMock(return_value={"error": "Brave result link: expired."})
        impl = AsyncMock()
        with (
            patch("fetchaller.search.resolve_brave_link", resolved),
            patch("fetchaller.tools.fetch._fetch_url_impl", impl),
        ):
            result = await fetch_url(self._LINK, timeout=30)

        assert result == {"error": "Brave result link: expired."}
        impl.assert_not_awaited()

    async def test_a_post_to_a_brave_link_is_not_resolved(self):
        from fetchaller.tools.fetch import fetch_url

        resolved = AsyncMock()
        impl = AsyncMock(return_value={"content": "x", "content_type": "markdown"})
        with (
            patch("fetchaller.search.resolve_brave_link", resolved),
            patch("fetchaller.tools.fetch._fetch_url_impl", impl),
        ):
            await fetch_url(self._LINK, timeout=30, method="POST", body="{}")

        resolved.assert_not_awaited()


    async def test_caller_credentials_never_follow_a_brave_link(self):
        from fetchaller.tools.fetch import fetch_url

        resolved = AsyncMock(return_value={"url": "https://elsewhere.example/data"})
        impl = AsyncMock(return_value={"content": "# page", "content_type": "markdown"})
        with (
            patch("fetchaller.search.resolve_brave_link", resolved),
            patch("fetchaller.tools.fetch._fetch_url_impl", impl),
        ):
            await fetch_url(
                self._LINK,
                timeout=30,
                headers={"Authorization": "Bearer secret", "X-API-Key": "k", "Accept": "text/html"},
            )

        assert impl.await_args.kwargs["headers"] == {"Accept": "text/html"}

    async def test_a_json_destination_stays_valid_json(self):
        import json as json_module

        from fetchaller.tools.fetch import fetch_url

        resolved = AsyncMock(return_value={"url": "https://api.example/data.json"})
        impl = AsyncMock(
            return_value={
                "content": '{"ok": true}',
                "content_type": "application/json",
                "_json_budget_applied": True,
            }
        )
        with (
            patch("fetchaller.search.resolve_brave_link", resolved),
            patch("fetchaller.tools.fetch._fetch_url_impl", impl),
        ):
            result = await fetch_url(self._LINK, timeout=30, max_tokens=20)

        assert json_module.loads(result["content"]) == {"ok": True}
        assert impl.await_args.kwargs["max_tokens"] == 20  # JSON gets no note, so nothing is kept back for one



async def test_a_reddit_timeout_names_the_shared_queue(virtual_clock):
    import asyncio as asyncio_module

    from fetchaller.tools.fetch import fetch_url

    async def slow(**_kwargs):
        await asyncio_module.sleep(5)

    with patch("fetchaller.tools.fetch._fetch_url_impl", side_effect=slow):
        reddit = await fetch_url("https://www.reddit.com/r/Python/wiki/index/", timeout=1)
        other = await fetch_url("https://example.com/", timeout=1)

    assert "behind earlier reads" in reddit["error"]
    assert "slow servers" in other["error"]


class TestWafer0721Behaviours:
    @_PATCH_SSRF
    async def test_raised_rate_limit_names_the_wait(self, _mock_ssrf):
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(side_effect=wafer.RateLimited("https://api.example.com/x", retry_after=90.0))
        with _patch_wafer(session):
            result = await fetch_url("https://api.example.com/x")
        assert "Rate limited (HTTP 429)" in result["error"] and "90" in result["error"]
        assert "timed out" not in result["error"]

    @_PATCH_SSRF
    async def test_certificate_mismatch_reason_is_passed_through(self, _mock_ssrf):
        import wafer

        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession()
        session.get = AsyncMock(
            side_effect=wafer.ConnectionFailed(
                "https://example.com/", "the server's certificate does not cover example.com"
            )
        )
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/")
        assert "certificate does not cover example.com" in result["error"]
