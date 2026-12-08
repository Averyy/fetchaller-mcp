"""Integration tests for fetch_url() — the full pipeline.

These tests mock the HTTP layer (wafer.AsyncSession) and SSRF check, then
exercise fetch_url() end-to-end. They catch bugs where site detection, URL
transforms, feed autodiscovery, or content type dispatch interact incorrectly.

The critical class is TestForumThreadNotHijacked: it verifies that forum thread
URLs on known domains are NOT hijacked by Tier 2 feed autodiscovery.
"""

import json
import time
from unittest.mock import AsyncMock, patch

import pytest

from fetchaller.security.ssrf import BLOCK_PRIVATE, HostVerdict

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

    def json(self):
        return json.loads(self.text)


def _app_route(response: MockResponse) -> MockResponse:
    """Mark a response as served by wafer's Reddit app route."""
    response.emulation = "reddit_app"
    return response


def _html_response(html: str, url: str, content_type: str = "text/html") -> MockResponse:
    """Build a MockResponse from an HTML string."""
    return MockResponse(
        content=html.encode(),
        content_type=content_type,
        status_code=200,
        url=url,
    )


def _feed_response(xml: str, url: str) -> MockResponse:
    """Build a MockResponse from XML feed string."""
    return MockResponse(
        content=xml.encode(),
        content_type="application/rss+xml",
        status_code=200,
        url=url,
    )


class MockWaferSession:
    """Drop-in mock for wafer.AsyncSession that returns canned responses."""

    def __init__(self, responses: dict[str, MockResponse] | None = None, default: MockResponse | None = None):
        self.responses = responses or {}
        self.default = default or _html_response(
            "<html><body><p>default</p></body></html>",
            "https://example.com",
        )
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

    def __init__(self):
        self.enqueued = 0
        self.backoffs: list[tuple[int, float | None]] = []

    async def enqueue(self, callback, *_args, **_kwargs):
        self.enqueued += 1
        return await callback(*_args)

    def set_backoff(self, status_code: int, retry_after: float | None = None) -> None:
        self.backoffs.append((status_code, retry_after))


def _patch_wafer(mock_session):
    """Create a patch for wafer.AsyncSession that returns the given mock session."""
    return patch("fetchaller.tools.fetch.wafer.AsyncSession", return_value=mock_session)


# Minimal RSS feed for testing
_SAMPLE_FEED_XML = """<?xml version="1.0"?>
<rss version="2.0">
<channel>
  <title>Test Forum</title>
  <item>
    <title>Thread 1</title>
    <link>https://forum.example.com/threads/1</link>
  </item>
</channel>
</rss>"""


# XenForo thread HTML with <link rel="alternate"> (the trap)
def _xenforo_thread_html(feed_href: str = "/forums/general.1/index.rss") -> str:
    return f"""<html id="XF">
<head>
  <title>My Thread Title</title>
  <link rel="alternate" type="application/rss+xml" href="{feed_href}">
</head>
<body>
  <div class="p-body">
    <article class="message">
      <div class="message-body">This is the thread content.</div>
    </article>
  </div>
</body>
</html>"""


def _vbulletin_thread_html(feed_href: str = "/forums/external.php?type=RSS2") -> str:
    return f"""<html>
<head>
  <title>vB Thread</title>
  <meta name="generator" content="vBulletin 4.2.5">
  <link rel="alternate" type="application/rss+xml" href="{feed_href}">
</head>
<body>
  <div id="posts">
    <div class="postcontainer">Thread body content here.</div>
  </div>
</body>
</html>"""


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

    A JavaScript-gated interstitial (vwvortex serves one on its forum index)
    survives the fetch as real HTML and then postprocesses down to an empty
    string. Returning that as a successful empty document left the caller unable
    to tell "this page has no content" from "we were served a shell", and it
    cached the empty result for the next caller too.
    """

    @_PATCH_SSRF
    async def test_javascript_interstitial_reports_instead_of_empty_success(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.vwvortex.com/forums/"
        # No title and no prose: exactly what survives postprocessing when the
        # response body is only a bootstrap script.
        interstitial = (
            "<html><head></head>"
            "<body><script>window.location='/x'</script></body></html>"
        )

        session = MockWaferSession(default=_html_response(interstitial, url))
        with _patch_wafer(session):
            result = await fetch_url(url)

        assert "content" not in result
        assert "No readable content could be extracted" in result["error"]
        assert url in result["error"]

    @_PATCH_SSRF
    async def test_empty_extraction_is_not_cached(self, _mock_ssrf):
        from fetchaller.cache.response_cache import ResponseCache
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.vwvortex.com/forums/"
        interstitial = "<html><body><script>var a=1;</script></body></html>"
        cache = ResponseCache(default_ttl=60, max_entries=10, max_entry_size=10_000)

        session = MockWaferSession(default=_html_response(interstitial, url))
        with _patch_wafer(session):
            result = await fetch_url(url, cache=cache)

        assert "error" in result
        assert all(cache.get(key) is None for key in (url, f"{url}|raw"))

    @_PATCH_SSRF
    async def test_real_content_still_succeeds(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://example.com/"
        page = "<html><body><h1>Example Domain</h1><p>Real text.</p></body></html>"

        session = MockWaferSession(default=_html_response(page, url))
        with _patch_wafer(session):
            result = await fetch_url(url)

        assert "error" not in result
        assert "Example Domain" in result["content"]


class TestForumThreadNotHijacked:
    """Critical: thread URLs on known domains must NOT be hijacked by Tier 2 feed autodiscovery.

    The bug: Tier 2 found <link rel="alternate"> in thread HTML and fetched the feed,
    replacing the thread content with a forum listing. These tests ensure threads
    are passed through to the HTML→markdown pipeline.
    """

    @_PATCH_SSRF
    async def test_xenforo_thread_not_hijacked(self, _mock_ssrf):
        """XenForo thread (/threads/...) on known domain with <link rel="alternate"> → HTML, not feed."""
        from fetchaller.tools.fetch import fetch_url

        thread_url = "https://www.vwvortex.com/threads/my-thread.12345/"
        thread_html = _xenforo_thread_html()

        session = MockWaferSession(default=_html_response(thread_html, thread_url))
        with _patch_wafer(session):
            result = await fetch_url(thread_url)

        assert result.get("content_type") == "markdown"
        assert "thread content" in result["content"].lower()
        # Only one fetch call — no feed autodiscovery
        assert len(session.calls) == 1

    @_PATCH_SSRF
    async def test_vbulletin_thread_not_hijacked(self, _mock_ssrf):
        """vBulletin thread (showthread.php) on known domain with <link rel="alternate"> → HTML, not feed."""
        from fetchaller.tools.fetch import fetch_url

        thread_url = "https://u11.bimmerpost.com/forums/showthread.php?t=12345"
        thread_html = _vbulletin_thread_html()

        session = MockWaferSession(default=_html_response(thread_html, thread_url))
        with _patch_wafer(session):
            result = await fetch_url(thread_url)

        assert result.get("content_type") == "markdown"
        assert "thread body content" in result["content"].lower()
        assert len(session.calls) == 1

    @_PATCH_SSRF
    async def test_phpbb_rfd_thread_not_hijacked(self, _mock_ssrf):
        """phpBB thread on RFD (not matching listing pattern) with feed link → HTML, not feed."""
        from fetchaller.tools.fetch import fetch_url

        thread_url = "https://forums.redflagdeals.com/some-deal-thread-2612345/"
        thread_html = """<html>
<head>
  <title>RFD Deal</title>
  <link rel="alternate" type="application/rss+xml" href="/feed/topic/2612345">
</head>
<body id="phpbb">
  <div class="post">RFD deal thread content here.</div>
</body>
</html>"""

        session = MockWaferSession(default=_html_response(thread_html, thread_url))
        with _patch_wafer(session):
            result = await fetch_url(thread_url)

        assert result.get("content_type") == "markdown"
        # Should have thread content, not feed listing
        assert "rfd deal thread content" in result["content"].lower()
        assert len(session.calls) == 1

    @_PATCH_SSRF
    async def test_phpbb_rfd_viewtopic_thread_not_hijacked(self, _mock_ssrf):
        """The stock ``viewtopic.php?t=`` form, which RFD's own listing feed links,
        is the same thread and must render as HTML. Before this it was treated as a
        listing and replaced by the board's site-wide feed."""
        from fetchaller.tools.fetch import fetch_url

        thread_url = "https://forums.redflagdeals.com/viewtopic.php?t=2825380"
        feed_url = "https://forums.redflagdeals.com/feed"
        thread_html = """<html>
<head>
  <title>[Home Depot] Moen faucet - RedFlagDeals.com Forums</title>
  <link rel="alternate" type="application/atom+xml" title="Feed - Board" href="/feed">
</head>
<body id="phpbb">
  <div class="post">RFD viewtopic thread content here.</div>
</body>
</html>"""

        session = MockWaferSession(
            responses={
                thread_url: _html_response(thread_html, thread_url),
                feed_url: _feed_response(_SAMPLE_FEED_XML, feed_url),
            },
        )
        with _patch_wafer(session):
            result = await fetch_url(thread_url)

        assert result.get("content_type") == "markdown"
        assert "rfd viewtopic thread content" in result["content"].lower()
        assert "[Feed:" not in result["content"]
        assert len(session.calls) == 1

    @_PATCH_SSRF
    async def test_phpbb_rfd_search_not_hijacked(self, _mock_ssrf):
        """search.php advertises the site-wide feed; following it would return
        "latest posts anywhere" in place of the search result."""
        from fetchaller.tools.fetch import fetch_url

        search_url = "https://forums.redflagdeals.com/search.php?keywords=roborock"
        feed_url = "https://forums.redflagdeals.com/feed"
        search_html = """<html>
<head>
  <title>Search - RedFlagDeals.com Forums</title>
  <link rel="alternate" type="application/atom+xml" title="Feed - Board" href="/feed">
</head>
<body id="phpbb">
  <div class="search-results">Roborock search results content here.</div>
</body>
</html>"""

        session = MockWaferSession(
            responses={
                search_url: _html_response(search_html, search_url),
                feed_url: _feed_response(_SAMPLE_FEED_XML, feed_url),
            },
        )
        with _patch_wafer(session):
            result = await fetch_url(search_url)

        assert "roborock search results content" in result["content"].lower()
        assert "[Feed:" not in result["content"]
        assert len(session.calls) == 1

    @_PATCH_SSRF
    async def test_unknown_domain_xenforo_thread_not_hijacked(self, _mock_ssrf):
        """Unknown XenForo domain: thread with <link rel="alternate"> → HTML, not feed.

        is_thread_url() detects /threads/ in the URL path and skips autodiscovery
        even when the domain isn't in _KNOWN_DOMAINS.
        """
        from fetchaller.tools.fetch import fetch_url

        thread_url = "https://unknown-forum.example.com/threads/my-thread.999/"
        feed_url = "https://unknown-forum.example.com/forums/general.1/index.rss"
        thread_html = _xenforo_thread_html(feed_href=feed_url)

        session = MockWaferSession(
            responses={
                thread_url: _html_response(thread_html, thread_url),
                feed_url: _feed_response(_SAMPLE_FEED_XML, feed_url),
            },
        )
        with _patch_wafer(session):
            result = await fetch_url(thread_url)

        assert "thread content" in result["content"].lower()
        assert len(session.calls) == 1


# ---------------------------------------------------------------------------
# Forum listing → feed discovery
# ---------------------------------------------------------------------------


class TestForumListingFeedDiscovery:
    """Forum listings on known domains should transform to feed URLs (Tier 1)."""

    @_PATCH_SSRF
    async def test_known_xenforo_listing_to_feed(self, _mock_ssrf):
        """Known XenForo listing → Tier 1 transforms URL to .rss, returns parsed feed."""
        from fetchaller.tools.fetch import fetch_url

        listing_url = "https://www.vwvortex.com/forums/general.1/"
        feed_url = "https://www.vwvortex.com/forums/general.1/index.rss"

        session = MockWaferSession(
            responses={feed_url: _feed_response(_SAMPLE_FEED_XML, feed_url)},
        )
        with _patch_wafer(session):
            result = await fetch_url(listing_url)

        assert result.get("content_type") == "markdown"
        assert "Thread 1" in result["content"]
        # Should fetch the feed URL, not the listing URL
        assert session.calls == [feed_url]

    @_PATCH_SSRF
    async def test_known_vbulletin_listing_to_feed(self, _mock_ssrf):
        """Known vBulletin listing → Tier 1 transforms to external.php RSS feed."""
        from fetchaller.tools.fetch import fetch_url

        listing_url = "https://u11.bimmerpost.com/forums/forumdisplay.php?f=944"

        feed_xml = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>U11 Forum</title>
<item><title>New BMW X1</title><link>https://u11.bimmerpost.com/forums/showthread.php?t=1</link></item>
</channel></rss>"""

        # The transform produces this feed URL
        expected_feed = "https://u11.bimmerpost.com/forums/external.php?type=RSS2&forumids=944"
        session = MockWaferSession(
            responses={expected_feed: _feed_response(feed_xml, expected_feed)},
        )
        with _patch_wafer(session):
            result = await fetch_url(listing_url)

        assert result.get("content_type") == "markdown"
        assert "New BMW X1" in result["content"]
        assert session.calls == [expected_feed]

    @_PATCH_SSRF
    async def test_unknown_forum_with_autodiscoverable_feed(self, _mock_ssrf):
        """Unknown XenForo forum listing with <link rel="alternate"> → autodiscovery (Tier 2)."""
        from fetchaller.tools.fetch import fetch_url

        listing_url = "https://new-forum.example.com/forums/general.1/"
        feed_url = "https://new-forum.example.com/forums/general.1/index.rss"

        listing_html = f"""<html id="XF">
<head>
  <link rel="alternate" type="application/rss+xml" href="{feed_url}">
</head>
<body><div class="p-body">Forum listing content</div></body>
</html>"""

        session = MockWaferSession(
            responses={
                listing_url: _html_response(listing_html, listing_url),
                feed_url: _feed_response(_SAMPLE_FEED_XML, feed_url),
            },
        )
        with _patch_wafer(session):
            result = await fetch_url(listing_url)

        assert result.get("content_type") == "markdown"
        assert "Thread 1" in result["content"]
        # Two fetches: original page + autodiscovered feed
        assert len(session.calls) == 2

    @_PATCH_SSRF
    async def test_unknown_forum_no_feed_falls_through(self, _mock_ssrf):
        """Unknown forum with no <link rel="alternate"> → falls through to HTML markdown."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://new-forum.example.com/forums/general/"
        html = """<html id="XF">
<head><title>Forum Page</title></head>
<body><div class="p-body"><p>Forum listing content here</p></div></body>
</html>"""

        session = MockWaferSession(default=_html_response(html, url))
        with _patch_wafer(session):
            result = await fetch_url(url)

        assert result.get("content_type") == "markdown"
        assert "forum listing content" in result["content"].lower()
        assert len(session.calls) == 1


# ---------------------------------------------------------------------------
# URL transforms
# ---------------------------------------------------------------------------


class TestRedditUrlTransform:
    """Normal Reddit URLs should use compact New Reddit JSON."""

    @_PATCH_SSRF
    async def test_www_routes_to_json_without_old_reddit(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/r/homelab/"
        canonical_fetch_url = (
            "https://www.reddit.com/r/homelab/hot.json?"
            "limit=250&raw_json=1"
        )
        transport_url = canonical_fetch_url.replace(
            "www.reddit.com",
            "api.reddit.com",
        )
        payload = {
            "kind": "Listing",
            "data": {
                "children": [
                    {
                        "kind": "t3",
                        "data": {
                            "id": "abc123",
                            "title": "Homelab post",
                            "subreddit": "homelab",
                            "author": "reader",
                            "score": 12,
                            "num_comments": 3,
                            "created_utc": 1,
                            "permalink": "/r/homelab/comments/abc123/title/",
                            "is_self": True,
                        },
                    }
                ],
            },
        }
        session = MockWaferSession(
            responses={
                transport_url: MockResponse(
                    json.dumps(payload).encode(),
                    "application/json",
                    200,
                    transport_url,
                )
            },
        )
        with patch("fetchaller.tools.reddit_fetch._get_session", AsyncMock(return_value=session)):
            result = await fetch_url(url, reddit_queue=PassthroughRedditQueue())

        assert result.get("content_type") == "markdown"
        assert "Homelab post" in result["content"]
        assert "https://www.reddit.com/r/homelab/comments/abc123/" in result["content"]
        assert "old.reddit.com" not in result["content"]
        assert session.calls == [transport_url]

    @_PATCH_SSRF
    async def test_old_input_is_canonicalized_without_requesting_old(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://old.reddit.com/r/homelab/"
        canonical_fetch_url = (
            "https://www.reddit.com/r/homelab/hot.json?"
            "limit=250&raw_json=1"
        )
        transport_url = canonical_fetch_url.replace(
            "www.reddit.com",
            "api.reddit.com",
        )
        payload = {"kind": "Listing", "data": {"children": []}}
        session = MockWaferSession(
            responses={
                transport_url: MockResponse(
                    json.dumps(payload).encode(),
                    "application/json",
                    200,
                    transport_url,
                )
            }
        )
        with patch("fetchaller.tools.reddit_fetch._get_session", AsyncMock(return_value=session)):
            result = await fetch_url(url, reddit_queue=PassthroughRedditQueue())

        assert result.get("content_type") == "markdown"
        assert session.calls == [transport_url]
        assert all("old.reddit.com" not in call for call in session.calls)

    @_PATCH_SSRF
    async def test_raw_old_input_fetches_canonical_new_reddit_html(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://old.reddit.com/r/homelab/"
        canonical = "https://www.reddit.com/r/homelab/"
        session = MockWaferSession(default=_html_response("<html><body>New Reddit</body></html>", canonical))
        queue = PassthroughRedditQueue()
        with _patch_wafer(session):
            result = await fetch_url(url, raw=True, reddit_queue=queue)

        assert result["content_type"] == "html"
        assert "New Reddit" in result["content"]
        assert session.calls == [canonical]
        assert queue.enqueued == 1

    @_PATCH_SSRF
    async def test_special_reddit_subdomains_keep_their_exact_representation(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        urls = [
            "https://oauth.reddit.com/api/v1/me",
            "https://mod.reddit.com/mail/all",
            "https://chat.reddit.com/",
            "https://api.reddit.com/r/Python",
        ]
        responses = {
            url: MockResponse(
                json.dumps({"source": url}).encode(),
                "application/json",
                200,
                url,
            )
            for url in urls
        }
        session = MockWaferSession(responses=responses)
        queue = PassthroughRedditQueue()

        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            results = [await fetch_url(url, reddit_queue=queue) for url in urls]

        assert session.calls == urls
        assert queue.enqueued == len(urls)
        assert [result["content_type"] for result in results] == ["json"] * len(urls)
        for url, result in zip(urls, results, strict=True):
            assert json.loads(result["content"]) == {"source": url}

    @_PATCH_SSRF
    async def test_old_html_fallback_note_stays_inside_output_budget(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        source = "https://old.reddit.com/settings/privacy/"
        canonical = "https://www.reddit.com/settings/privacy/"
        html = "<html><body>" + "<p>Privacy details remain visible.</p>" * 50 + "</body></html>"
        session = MockWaferSession(
            default=_html_response(html, canonical),
        )
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(source, max_tokens=30)

        assert result["content"].startswith(f"[Fetched via: {canonical}]")
        assert len(result["content"]) <= 30 * 4
        assert session.calls == [canonical]

    @_PATCH_SSRF
    async def test_reddit_server_error_page_is_an_error_not_content(self, _mock_ssrf):
        """Reddit answered /premium/ once with its own error template and a 2xx
        (2026-09-28). Rendered, that is a short plausible page."""
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/premium/"
        html = (
            "<html><head><title>Reddit - The heart of the internet</title></head><body>"
            '<a href="#main-content">Skip to main content</a>'
            "<main><h1>Server error</h1>"
            "<p>We have encountered an error. Please try again later.</p></main>"
            "</body></html>"
        )
        session = MockWaferSession(default=_html_response(html, url))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(url)

        assert "content" not in result
        assert 'Reddit answered with its own "Server error" page' in result["error"]

    @_PATCH_SSRF
    async def test_reddit_page_merely_mentioning_server_errors_is_content(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/premium/"
        html = (
            "<html><body><main><h1>Reddit Premium</h1>"
            "<p>Server error pages are rare. We have encountered an error before.</p>"
            "</main></body></html>"
        )
        session = MockWaferSession(default=_html_response(html, url))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(url)

        assert "Reddit Premium" in result["content"]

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
        from fetchaller.tools.fetch import (
            _truncate_json_isolated,
            fetch_url,
        )

        url = "https://www.reddit.com/r/homelab/hot.json?limit=1"
        session = MockWaferSession(default=MockResponse(b'{"kind":"Listing"}', "application/json", 200, url))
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
            result = await fetch_url(url, reddit_queue=queue)

        assert result["content_type"] == "json"
        assert result["content"] == '{"kind":"Listing"}'
        assert session.calls == [url]
        assert queue.enqueued == 1
        assert bounded_json.await_count == 1

    @_PATCH_SSRF
    @pytest.mark.parametrize("raw", [False, True])
    async def test_explicit_reddit_json_rejects_redirect_to_profile_html(
        self,
        _mock_ssrf,
        raw,
    ):
        from fetchaller.tools.fetch import fetch_url

        source = "https://www.reddit.com/user/spez/gilded.json?limit=25"
        profile = "https://www.reddit.com/user/spez/"
        session = MockWaferSession(
            responses={
                source: MockResponse(
                    b"",
                    "text/html",
                    302,
                    source,
                    headers={"location": profile},
                ),
            },
        )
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
        from fetchaller.tools.fetch import fetch_url

        source = "https://www.reddit.com/r/Python/hot.json?limit=1"
        session = MockWaferSession(
            default=_html_response("<html>soft JSON failure</html>", source)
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
                "Reddit explicit JSON returned a non-JSON representation."
            )
        }

    @_PATCH_SSRF
    async def test_explicit_reddit_json_rejects_different_json_route_redirect(
        self,
        _mock_ssrf,
    ):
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

        source = "https://www.reddit.com/r/Python/hot.json?limit=1"
        session = MockWaferSession(
            default=MockResponse(
                b'{"kind":"Listing","data":{"children":[]}}',
                "application/json",
                200,
                source,
            )
        )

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
                source,
                cache=cache,
                reddit_queue=PassthroughRedditQueue(),
            )

        assert cache.invalidated is True
        assert result["content_type"] == "json"
        assert json.loads(result["content"])["kind"] == "Listing"
        assert session.calls == [source]

    def test_flat_json_prefix_is_linear_and_parseable(self):
        from fetchaller.tools.fetch import truncate_json

        payload = json.dumps(list(range(20_000)), separators=(",", ":"))
        budget = int(len(payload) * 0.9)
        started = time.monotonic()
        bounded = truncate_json(
            payload,
            max_tokens=budget,
            chars_per_token=1,
        )
        elapsed = time.monotonic() - started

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

        url = "https://www.reddit.com/r/homelab/hot.json?limit=1"
        payload = {
            "nested": {"items": [{"title": "x" * 200}, {"title": "y" * 200}]},
            "after": "t3_abcdef",
        }
        session = MockWaferSession(default=MockResponse(json.dumps(payload).encode(), "application/json", 200, url))
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(url, max_tokens=80, reddit_queue=PassthroughRedditQueue())

        assert result["content_type"] == "json"
        assert len(result["content"]) <= 80 * 4
        decoded = json.loads(result["content"])
        assert decoded["nested"]["items"][0]["title"] == "x" * 200
        assert len(decoded["nested"]["items"]) == 1

        marker = decoded["_fetchaller_truncated"]
        assert marker["included"] < marker["total"]
        assert marker["bytes_total"] == len(json.dumps(payload))

    async def test_explicit_json_over_budget_is_parseable_from_cache(self):
        from types import SimpleNamespace

        from fetchaller.tools.fetch import fetch_url

        source = "https://old.reddit.com/r/homelab/hot.json?limit=1"
        payload = {
            "nested": {"items": [{"title": "x" * 200}, {"title": "y" * 200}]},
            "after": "t3_abcdef",
        }

        class CacheHit:
            def get(self, _key):
                return SimpleNamespace(
                    content=json.dumps(payload, indent=2),
                    content_type="application/json",
                )

            def invalidate(self, _key):
                raise AssertionError("valid JSON cache entry must be served")

        result = await fetch_url(source, max_tokens=80, cache=CacheHit())

        assert result["cached"] is True
        assert result["content_type"] == "application/json"
        assert len(result["content"]) <= 80 * 4
        decoded = json.loads(result["content"])
        assert decoded["nested"]["items"][0]["title"] == "x" * 200
        assert len(decoded["nested"]["items"]) == 1

        marker = decoded["_fetchaller_truncated"]
        assert marker["included"] < marker["total"]

    @_PATCH_SSRF
    async def test_valid_json_too_small_for_marker_returns_budget_error(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/r/homelab/hot.json?limit=1"
        session = MockWaferSession(
            default=MockResponse(
                json.dumps({"title": "x" * 200}).encode(),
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
                max_tokens=5,
                reddit_queue=PassthroughRedditQueue(),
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
                    content=json.dumps({"title": "x" * 200}),
                    content_type="application/json",
                )

            def invalidate(self, _key):
                self.invalidated = True

        cache = CacheHit()
        result = await fetch_url(source, max_tokens=5, cache=cache)

        assert result["error"].startswith("JSON exceeds maxTokens")
        assert result["cached"] is True
        assert cache.invalidated is False

    @_PATCH_SSRF
    async def test_json_marker_collision_is_budget_error_uncached(self, _mock_ssrf):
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
            )

        assert result == {"error": _JSON_BUDGET_ERROR}
        assert session.calls == [url]

    async def test_cached_json_marker_collision_is_not_invalidated_or_refetched(self):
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
        result = await fetch_url(source, max_tokens=20, cache=cache)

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
        """A durable identity may share cookies/TLS, never a caller's URL."""

        from fetchaller.tools.browse_reddit import browse_reddit
        from fetchaller.tools.fetch import fetch_url
        from fetchaller.tools.search_reddit import search_reddit

        secret = "caller-a-private-query"
        raw_url = "https://www.reddit.com/r/python/about/"
        explicit_url = f"https://www.reddit.com/r/python/hot.json?query={secret}"
        # Post search is the app's SearchPosts GraphQL read (REST search.json
        # is refused logged out), POSTed with no headers of ours.
        search_transport_url = "https://gql-fed.reddit.com/"
        search_answer = json.dumps(
            {
                "data": {
                    "search": {
                        "general": {
                            "posts": {
                                "edges": [],
                                "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "feedMetadata": {
                                    "appliedFilters": {
                                        "edges": [
                                            {
                                                "node": {
                                                    "key": "subreddit_names",
                                                    "value": "python",
                                                }
                                            }
                                        ]
                                    }
                                },
                            }
                        }
                    }
                }
            }
        ).encode()
        # hot is still a REST read (new/rising are the app's GraphQL feed).
        browse_url = "https://www.reddit.com/r/python/hot.json?limit=1&raw_json=1"
        browse_transport_url = browse_url.replace(
            "www.reddit.com",
            "api.reddit.com",
        )
        listing = json.dumps({"_reddit_content_state": "no results"}).encode()
        session = MockWaferSession(
            responses={
                explicit_url: MockResponse(
                    json.dumps({"items": []}).encode(),
                    "application/json",
                    200,
                    explicit_url,
                ),
                search_transport_url: _app_route(
                    MockResponse(
                        search_answer,
                        "application/json",
                        200,
                        search_transport_url,
                    )
                ),
                browse_transport_url: MockResponse(
                    listing,
                    "application/json",
                    200,
                    browse_transport_url,
                ),
                raw_url: _html_response("<html><body>safe raw response</body></html>", raw_url),
            }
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
            elif first_request == "browse":
                first = await browse_reddit("python", sort="hot", limit=1, queue=queue)
            else:
                first = await fetch_url(explicit_url, reddit_queue=queue)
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

        url = "https://www.reddit.com/r/homelab/hot.json?limit=1"
        session = MockWaferSession(
            default=MockResponse(
                b'{"message":"Too Many Requests"}',
                "application/json",
                429,
                url,
                headers={"retry-after": "91"},
            )
        )
        queue = PassthroughRedditQueue()
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(url, reddit_queue=queue)

        assert result["error"] == "Rate limited (HTTP 429). Retry after 91 seconds."
        assert queue.enqueued == 1
        assert queue.backoffs == [(429, 91.0)]

    @_PATCH_SSRF
    async def test_explicit_json_unstructured_403_applies_retry_after(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/r/homelab/hot.json?limit=1"
        session = MockWaferSession(
            default=MockResponse(
                b"{}",
                "application/json",
                403,
                url,
                headers={"retry-after": "37"},
            )
        )
        queue = PassthroughRedditQueue()
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(url, reddit_queue=queue)

        assert result["error"] == "HTTP 403"
        assert queue.enqueued == 1
        assert queue.backoffs == [(403, 37.0)]

    @_PATCH_SSRF
    async def test_explicit_json_content_state_403_does_not_poison_queue(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.reddit.com/r/private/about.json"
        session = MockWaferSession(
            default=MockResponse(
                b'{"reason":"private"}',
                "application/json",
                403,
                url,
                headers={"retry-after": "37"},
            )
        )
        queue = PassthroughRedditQueue()
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(url, reddit_queue=queue)

        assert result["error"] == "HTTP 403"
        assert queue.enqueued == 1
        assert queue.backoffs == []

    async def test_short_link_redirect_is_reclassified_to_compact_json(self):
        from fetchaller.tools.fetch import fetch_url

        short = "https://redd.it/abc123"
        permalink = "https://www.reddit.com/r/Python/comments/abc123/title/"
        # The thread JSON is refused to logged-out clients: the post comes
        # from /by_id and the comments from the app's PostComments read.
        by_id_transport_url = "https://api.reddit.com/by_id/t3_abc123.json?raw_json=1"
        redirect = MockResponse(
            b"",
            "text/html",
            302,
            short,
            headers={"location": permalink},
        )
        redirect_session = MockWaferSession(responses={short: redirect})
        post_listing = {
            "data": {
                "children": [
                    {
                        "kind": "t3",
                        "data": {
                            "id": "abc123",
                            "title": "Redirected Reddit thread",
                            "subreddit": "Python",
                            "author": "alice",
                            "score": 1,
                            "num_comments": 0,
                            "created_utc": 1,
                            "permalink": "/r/Python/comments/abc123/title/",
                            "is_self": True,
                            "selftext": "Full body",
                        },
                    }
                ]
            }
        }
        forest = {
            "data": {
                "postInfoById": {
                    "__typename": "SubredditPost",
                    "id": "t3_abc123",
                    "title": "Redirected Reddit thread",
                    "subreddit": {"name": "Python"},
                    "commentForest": {"trees": [], "pageInfo": {"commentCount": 0}},
                }
            }
        }
        reddit_session = MockWaferSession(
            responses={
                by_id_transport_url: MockResponse(
                    json.dumps(post_listing).encode(),
                    "application/json",
                    200,
                    by_id_transport_url,
                )
            }
        )
        graphql_answer = MockResponse(
            json.dumps(forest).encode(),
            "application/graphql-response+json",
            200,
            "https://gql-fed.reddit.com/",
        )
        graphql_answer.emulation = "reddit_app"
        reddit_session.post = AsyncMock(return_value=graphql_answer)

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
            result = await fetch_url(short, reddit_queue=PassthroughRedditQueue())

        assert result["content_type"] == "markdown"
        assert "Redirected Reddit thread" in result["content"]
        assert "Full body" in result["content"]
        assert "No comments returned." in result["content"]
        assert redirect_session.calls == [short]
        assert reddit_session.calls == [by_id_transport_url]
        payload = reddit_session.post.await_args.kwargs["json"]
        assert reddit_session.post.await_args.args == ("https://gql-fed.reddit.com/",)
        assert payload["operationName"] == "PostComments"
        assert payload["variables"]["id"] == "t3_abc123"
        assert payload["variables"]["count"] == 250
        assert payload["variables"]["maxDepth"] == 10

    async def test_redirect_leaving_reddit_uses_generic_html_cleanup(self):
        from fetchaller.tools.fetch import fetch_url

        start = "https://www.reddit.com/settings/privacy/"
        external = "https://docs.example.com/privacy"
        session = MockWaferSession(
            responses={
                start: MockResponse(
                    b"",
                    "text/html",
                    302,
                    start,
                    headers={"location": external},
                ),
                external: _html_response(
                    "<html><body>External documentation</body></html>",
                    external,
                ),
            }
        )
        markdown = AsyncMock(return_value=("GENERIC OUTPUT", {}))

        async def _rac(_host):
            return False, ["203.0.113.11"]

        with (
            patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)),
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=session),
            ),
            _patch_wafer(session),
            patch("fetchaller.tools.fetch.html_to_markdown", markdown),
        ):
            result = await fetch_url(start)

        assert result["content"].endswith("GENERIC OUTPUT")
        assert markdown.await_args.kwargs["is_reddit"] is False
        assert session.calls == [start, external]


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
    """fetch_url() must return the correct content_type for each MIME type."""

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
            result = await fetch_url("https://api.example.com/data")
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
            result = await fetch_url(url)

        assert "error" not in result
        assert "Visible careers" in result["content"]
        assert "Real page content" in result["content"]

    @_PATCH_SSRF
    async def test_rss_xml(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(default=_feed_response(_SAMPLE_FEED_XML, "https://example.com/feed.rss"))
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/feed.rss")
        assert result["content_type"] == "markdown"
        assert "Thread 1" in result["content"]

    @_PATCH_SSRF
    async def test_reddit_rss_markdown_canonicalizes_authored_old_links(
        self,
        _mock_ssrf,
    ):
        from fetchaller.tools.fetch import fetch_url

        input_url = "https://old.reddit.com/r/Python/.rss"
        canonical_url = "https://www.reddit.com/r/Python/.rss"
        feed_xml = """<?xml version="1.0"?>
<rss version="2.0">
<channel>
  <title>r/Python</title>
  <item>
    <title>Legacy discussion link</title>
    <link>https://old.reddit.com/r/Python/comments/abc123/</link>
  </item>
</channel>
</rss>"""
        session = MockWaferSession(default=_feed_response(feed_xml, canonical_url))

        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_url(
                input_url,
                reddit_queue=PassthroughRedditQueue(),
            )

        assert result["content_type"] == "markdown"
        assert "https://www.reddit.com/r/Python/comments/abc123/" in result["content"]
        assert "old.reddit.com" not in result["content"]
        assert session.calls == [canonical_url]

    @_PATCH_SSRF
    async def test_html(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(
            default=_html_response(
                "<html><body><p>Hello</p></body></html>",
                "https://example.com/page",
            )
        )
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/page")
        assert result["content_type"] == "markdown"
        assert "Hello" in result["content"]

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
                timeout=10,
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

        session = MockWaferSession(
            default=MockResponse(
                content=b"rate limited",
                content_type="text/plain",
                status_code=429,
                url="https://example.com/api",
            )
        )
        with _patch_wafer(session):
            result = await fetch_url("https://example.com/api")
        assert "error" in result
        assert "429" in result["error"]

    @_PATCH_SSRF
    async def test_http_404(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(
            default=MockResponse(
                content=b"not found",
                content_type="text/html",
                status_code=404,
                url="https://example.com/missing",
            )
        )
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
            result = await fetch_url("https://pin.example/page")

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
            result = await fetch_url(start)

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
            result = await fetch_url("https://Example.COM./")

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
            result = await fetch_url(listing_url)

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

    async def test_other_commerce_intercepts_preserve_timeout_and_filters(self):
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
    """

    async def test_a_never_returning_interceptor_still_honours_the_timeout(self):
        import asyncio
        import time as _time

        from fetchaller.tools.fetch import fetch_url

        async def _never_returns(*args, **kwargs):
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

        assert "error" in result
        assert "timed out" in result["error"]
        assert elapsed < 5, f"outer deadline did not fire: {elapsed:.1f}s"

    async def test_a_hanging_transport_still_honours_the_timeout(self):
        import asyncio
        import time as _time

        from fetchaller.tools.fetch import fetch_url

        class _HangingSession:
            def __init__(self, *args, **kwargs):
                pass

            async def get(self, *args, **kwargs):
                await asyncio.sleep(3600)

            async def request(self, *args, **kwargs):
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
            result = await fetch_url(url)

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
            result = await fetch_url(url)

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

    def _session(self, *, content=b"<html><body>Real page</body></html>", raises=None):
        class FakeResponse:
            status_code = 200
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


# ---------------------------------------------------------------------------
# Vacuum Wars: the comparison tool is read from its own uncached host
# ---------------------------------------------------------------------------


_VW_COMPARE = "https://vacuumwars.com/compare/robot-vacuums/"
_VW_LEAN = "https://compare.vacuumwars.com/compare/robot-vacuums/"

_VW_PRODUCT = {
    "name": "Dreame X60 Max Ultra Complete",
    "slug": "x60",
    "brand": "Dreame",
    "price": 1614.99,
    "vacuum_wars_score_stars": "4.18",
    "official_suction_power": 35000,
}


def _vw_page(products) -> str:
    return (
        "<html><body><div x-data='fetchData'>No products found.</div>"
        "<script>window.vwProducts = " + json.dumps(products) + ";</script>"
        "</body></html>"
    )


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
    """

    @_PATCH_SSRF
    async def test_compare_url_is_read_from_the_lean_host(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession({_VW_LEAN: _html_response(_vw_page([_VW_PRODUCT]), _VW_LEAN)})
        with _patch_wafer(session):
            result = await fetch_url(_VW_COMPARE)

        assert session.calls == [_VW_LEAN]
        assert "[Fetched via: " + _VW_LEAN in result["content"]
        assert "Dreame X60 Max Ultra Complete" in result["content"]

    @_PATCH_SSRF
    async def test_the_vanity_domain_routes_too(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession({_VW_LEAN: _html_response(_vw_page([_VW_PRODUCT]), _VW_LEAN)})
        with _patch_wafer(session):
            await fetch_url("https://robotvacs.com/")

        assert session.calls == [_VW_LEAN]

    @_PATCH_SSRF
    async def test_a_failing_lean_host_falls_back_and_says_so(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession({
            _VW_LEAN: MockResponse(b"nope", "text/html", 503, _VW_LEAN),
            _VW_COMPARE: _html_response(_vw_page([_VW_PRODUCT]), _VW_COMPARE),
        })
        with _patch_wafer(session):
            result = await fetch_url(_VW_COMPARE)

        assert session.calls == [_VW_LEAN, _VW_COMPARE]
        # Silence here would hand back a cached copy as though it were current.
        assert "did not answer with the dataset" in result["content"]
        assert "can lag behind" in result["content"]
        assert "Dreame X60 Max Ultra Complete" in result["content"]

    @_PATCH_SSRF
    async def test_a_200_without_the_dataset_also_falls_back(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        # A parked or rebuilt lean host answering 200 with the bare shell must
        # not render "No products found." as the answer.
        shell = "<html><body><div x-data='fetchData'>No products found.</div></body></html>"
        session = MockWaferSession({
            _VW_LEAN: _html_response(shell, _VW_LEAN),
            _VW_COMPARE: _html_response(_vw_page([_VW_PRODUCT]), _VW_COMPARE),
        })
        with _patch_wafer(session):
            result = await fetch_url(_VW_COMPARE)

        assert session.calls == [_VW_LEAN, _VW_COMPARE]
        assert "Dreame X60 Max Ultra Complete" in result["content"]
        assert "No products found" not in result["content"]

    @_PATCH_SSRF
    async def test_both_hosts_failing_reports_against_the_asked_url(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        session = MockWaferSession(default=MockResponse(b"nope", "text/html", 503, _VW_LEAN))
        with _patch_wafer(session):
            result = await fetch_url(_VW_COMPARE)

        assert "error" in result

    @_PATCH_SSRF
    async def test_raw_is_fetched_as_named(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        # raw=True is a byte contract for the URL the caller named.
        session = MockWaferSession({_VW_COMPARE: _html_response(_vw_page([_VW_PRODUCT]), _VW_COMPARE)})
        with _patch_wafer(session):
            await fetch_url(_VW_COMPARE, raw=True)

        assert session.calls == [_VW_COMPARE]

    @_PATCH_SSRF
    async def test_settled_routes_are_left_alone(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        # /page/2/, the -vs- URLs and the /compare/ article all have settled
        # behaviour that routing must not disturb.
        for url in (
            "https://vacuumwars.com/compare/robot-vacuums/page/2/",
            "https://vacuumwars.com/compare/robot-vacuums/a-vs-b/",
            "https://vacuumwars.com/compare/",
            "https://vacuumwars.com/dreame-d30-ultra-review/",
        ):
            session = MockWaferSession(default=_html_response("<html><body><p>x</p></body></html>", url))
            with _patch_wafer(session):
                await fetch_url(url)
            assert session.calls == [url], url


_FCCID_GATE = (
    '<!DOCTYPE html><html lang="en"><head><title>Security check | FCC ID</title></head><body>'
    "<header><strong>FCC ID</strong><small>Device certification information and exhibits.</small></header>"
    "<main><p>A quick safety check</p><h1>One quick check.<br>Then open your page.</h1>"
    "<p>Click Continue to open the requested FCC filing page.</p>"
    '<button id="continue" type="button">Continue to FCCID.io</button></main>'
    '<script>document.getElementById("continue").addEventListener("click",function(){'
    'document.cookie="fcc_continue=1; Path=/; Max-Age=1800; Secure; SameSite=Lax";location.reload();});</script>'
    "</body></html>"
)


class TestFccidContinueGate:
    """fcc.report now redirects to fccid.io, which can answer 200 with a
    click-through cookie gate. Rendered, it read as a short, successful page."""

    def test_detector(self):
        from fetchaller.content.fcc import is_fccid_continue_gate

        assert is_fccid_continue_gate(_FCCID_GATE, "https://fccid.io/2AC7Z-ESPWROOM32")
        # Same markup elsewhere, or a real fccid.io page, is not the gate.
        assert not is_fccid_continue_gate(_FCCID_GATE, "https://example.com/2AC7Z")
        assert not is_fccid_continue_gate("<html><h1>2AC7Z-ESPWROOM32</h1></html>", "https://fccid.io/2AC7Z-ESPWROOM32")

    async def test_gate_is_an_error_not_a_page(self):
        from fetchaller.tools.fetch import fetch_url

        gate = MockResponse(
            content=_FCCID_GATE.encode(),
            content_type="text/html",
            status_code=200,
            url="https://fccid.io/2AC7Z-ESPWROOM32",
        )
        session = MockWaferSession(responses={"https://fccid.io/2AC7Z-ESPWROOM32": gate})

        async def _rac(_host):
            return (False, [])

        with patch("fetchaller.tools.fetch.check_host", side_effect=_verdict_from(_rac)), _patch_wafer(session):
            result = await fetch_url("https://fccid.io/2AC7Z-ESPWROOM32")

        assert "content" not in result
        assert "Security check" in result["error"]
        assert "no filing content" in result["error"]


class _CookieRecordingSession(MockWaferSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cookies: list[tuple[str, str]] = []

    def add_cookie(self, raw_set_cookie: str, url: str) -> None:
        self.cookies.append((raw_set_cookie, url))


class TestShopLocaleCookies:
    """The generic fetch session carries each shop's own display-locale cookie
    (``shopping_locale.py``), so a page is priced in the marketplace's currency
    rather than the egress IP's (amazon.com answered a Canadian IP in CAD)."""

    @_PATCH_SSRF
    async def test_amazon_page_is_read_in_its_marketplace_currency(self, _mock_ssrf):
        from fetchaller.tools.fetch import fetch_url

        url = "https://www.amazon.co.uk/dp/B0D9LTCDRR"
        page = "<html><body><h1>Widget</h1><p>Real product text.</p></body></html>"
        session = _CookieRecordingSession(default=_html_response(page, url))

        with _patch_wafer(session):
            result = await fetch_url(url)

        assert "error" not in result
        assert session.cookies == [("i18n-prefs=GBP; Domain=amazon.co.uk; Path=/", url)]

    @_PATCH_SSRF
    async def test_pinned_aliexpress_read_carries_the_shopping_locale(self, _mock_ssrf, monkeypatch):
        from fetchaller.tools.fetch import fetch_url

        monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
        monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")
        url = "https://www.aliexpress.com/p/calp-plus/index.html"
        page = "<html><body><h1>Deals</h1><p>Real page text.</p></body></html>"
        session = _CookieRecordingSession(default=_html_response(page, url))

        with _patch_wafer(session):
            await fetch_url(url)

        assert session.cookies == [
            ("aep_usuc_f=site=glo&c_tp=GBP&region=GB&b_locale=en_US; Domain=.aliexpress.com; Path=/", url)
        ]

    @_PATCH_SSRF
    async def test_other_sites_get_no_locale_cookie(self, _mock_ssrf, monkeypatch):
        from fetchaller.tools.fetch import fetch_url

        monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
        monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")
        url = "https://example.com/"
        page = "<html><body><h1>Example Domain</h1><p>Real text.</p></body></html>"
        session = _CookieRecordingSession(default=_html_response(page, url))

        with _patch_wafer(session):
            await fetch_url(url)

        assert session.cookies == []

    @_PATCH_SSRF
    async def test_every_same_host_hop_is_pinned(self, _mock_ssrf):
        # A same-host redirect reuses the session, and a rotation on the first
        # hop empties its jar (wafer 0.7.11), so the pin goes on per request.
        from fetchaller.tools.fetch import fetch_url

        short = "https://www.amazon.co.uk/dp/B0D9LTCDRR"
        canonical = "https://www.amazon.co.uk/Widget/dp/B0D9LTCDRR"
        page = "<html><body><h1>Widget</h1><p>Real product text.</p></body></html>"
        redirect = MockResponse(b"", "text/html", 301, short, headers={"location": canonical})
        session = _CookieRecordingSession(
            responses={short: redirect},
            default=_html_response(page, canonical),
        )

        with _patch_wafer(session):
            result = await fetch_url(short)

        assert "error" not in result
        pin = "i18n-prefs=GBP; Domain=amazon.co.uk; Path=/"
        assert session.cookies == [(pin, short), (pin, canonical)]

    async def test_render_fallback_repins_an_emptied_jar(self, monkeypatch):
        # A challenged get() rotates and retires before it raises, and both
        # start an empty jar. The render that follows must carry the pin again,
        # which wafer >= 0.7.11 seeds into the browser.
        from fetchaller.tools.fetch import _render_after_challenge

        monkeypatch.setenv("SHOPPING_COUNTRY", "GB")
        monkeypatch.setenv("SHOPPING_CURRENCY", "GBP")
        url = "https://www.aliexpress.com/item/1005006367324382.html"

        class Response:
            status_code = 200
            headers = {"content-type": "text/html"}
            content = b"<html><body>GBP 9.99</body></html>"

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
            result = await fetch_url(self._LINK, timeout=30)

        assert json_module.loads(result["content"]) == {"ok": True}



async def test_a_reddit_timeout_names_the_shared_budget():
    import asyncio as asyncio_module

    from fetchaller.tools.fetch import fetch_url

    async def slow(**_kwargs):
        await asyncio_module.sleep(5)

    with patch("fetchaller.tools.fetch._fetch_url_impl", side_effect=slow):
        reddit = await fetch_url("https://www.reddit.com/r/Python/wiki/index/", timeout=1)
        other = await fetch_url("https://example.com/", timeout=1)

    assert "10 a minute" in reddit["error"]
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
