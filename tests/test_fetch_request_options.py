"""Tests for the fetch tool's method / headers / body options.

Plenty of job boards and search backends (Getro, Algolia, GraphQL gateways)
answer only to POST. Their HTML looks static and fetches fine, so a GET-only
fetcher reports an empty board on a site that appears to work.

A real site's answer here is either its recorded answer (``fixtures/request_options/``)
or status-only, where only the requests sent are asserted. The ``*.example`` hosts
are generic transport fakes for the request plumbing; no real site's identity is
claimed for them.
"""

from pathlib import Path

import pytest

from fetchaller.tools.browse_reddit import close_session as close_reddit_session
from fetchaller.tools.fetch import (
    ALLOWED_METHODS,
    _fetch_url_impl,
    default_content_type,
    validate_request_body,
    validate_request_headers,
    validate_request_method,
)

# The fetch budget for a read that parses its answer, where the time limit is not what the test checks. The
# network is faked, but each parse still spawns a real parser process, which on a loaded Mac spends seconds
# importing the parser stack: under load these reads failed at the 10 s default.
_PARSER_BUDGET = 120

FIXTURES = Path(__file__).parent / "fixtures" / "request_options"


@pytest.fixture(autouse=True)
async def _close_the_reddit_session_after():
    """A Reddit read here leaves a real wafer session in browse_reddit's
    module cache. A later file's test that mocks only the session constructor
    then used it and fetched the real r/homelab page."""
    yield
    await close_reddit_session()


class TestMethodValidation:
    def test_default_is_get(self):
        assert validate_request_method(None) == ("GET", None)

    def test_case_and_whitespace_are_normalized(self):
        assert validate_request_method(" post ") == ("POST", None)

    @pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "TRACE", "CONNECT"])
    def test_mutating_and_exotic_verbs_are_refused(self, method):
        """This tool fetches. PUT/PATCH/DELETE have no retrieval use at all —
        their only effect is to mutate someone else's state."""
        chosen, error = validate_request_method(method)
        assert chosen is None
        assert "Unsupported method" in error

    def test_allowed_set_is_exactly_get_and_post(self):
        assert ALLOWED_METHODS == {"GET", "POST"}

    @pytest.mark.parametrize("value", [1, [], {}, True])
    def test_non_strings_are_refused(self, value):
        assert validate_request_method(value)[0] is None


class TestHeaderValidation:
    def test_none_yields_empty_mapping(self):
        assert validate_request_headers(None) == ({}, None)

    def test_names_are_lowercased(self):
        headers, error = validate_request_headers({"Accept": "application/json"})
        assert error is None
        assert headers == {"accept": "application/json"}

    @pytest.mark.parametrize(
        "value",
        ["a\r\nInjected: 1", "a\nInjected: 1", "a\r\n", "bad\x00value", "x\x7f"],
    )
    def test_control_characters_cannot_inject_a_second_header(self, value):
        assert validate_request_headers({"X-Test": value})[0] is None

    def test_tab_is_legal_inside_a_value(self):
        headers, error = validate_request_headers({"X-Test": "a\tb"})
        assert error is None
        assert headers == {"x-test": "a\tb"}

    @pytest.mark.parametrize("name", ["Bad Name", "bad:name", "", "a" * 129, "x\ny"])
    def test_invalid_field_names_are_refused(self, name):
        assert validate_request_headers({name: "v"})[0] is None

    @pytest.mark.parametrize(
        "name",
        [
            "Host",
            "host",
            "HOST",
            "Content-Length",
            "Transfer-Encoding",
            "Connection",
            "Upgrade",
            "TE",
            "Trailer",
            "Expect",
            "Keep-Alive",
            "Proxy-Connection",
            "Proxy-Authorization",
        ],
    )
    def test_transport_controlled_headers_are_refused(self, name):
        """Framing and connection headers decide how the request is parsed, and
        `host` decides which virtual host is addressed — which would sidestep
        the SSRF pin."""
        headers, error = validate_request_headers({name: "x"})
        assert headers is None
        assert "controlled by the transport" in error

    def test_casing_cannot_smuggle_a_duplicate(self):
        assert validate_request_headers({"Accept": "a", "accept": "b"})[0] is None

    def test_count_is_bounded(self):
        assert validate_request_headers({f"x-{n}": "v" for n in range(33)})[0] is None

    def test_value_length_is_bounded(self):
        assert validate_request_headers({"x-big": "v" * 8193})[0] is None

    @pytest.mark.parametrize("headers", ["nope", 5, [], {"x": 1}, {1: "x"}])
    def test_wrong_shapes_are_refused(self, headers):
        assert validate_request_headers(headers)[0] is None


class TestBodyValidation:
    def test_body_requires_post(self):
        chosen, error = validate_request_body("GET", '{"a":1}')
        assert chosen is None
        assert "only supported with POST" in error

    def test_post_accepts_a_body(self):
        assert validate_request_body("POST", '{"a":1}') == ('{"a":1}', None)

    def test_empty_body_is_treated_as_absent(self):
        assert validate_request_body("GET", "") == (None, None)

    def test_size_is_bounded(self):
        chosen, error = validate_request_body("POST", "y" * (1024 * 1024 + 1))
        assert chosen is None
        assert "exceeds" in error

    def test_multibyte_size_is_measured_in_bytes(self):
        """A megabyte of astral characters is four megabytes on the wire."""
        chosen, _ = validate_request_body("POST", "\U0001f600" * 300_000)
        assert chosen is None

    @pytest.mark.parametrize("value", [1, [], {"a": 1}])
    def test_non_strings_are_refused(self, value):
        assert validate_request_body("POST", value)[0] is None


class TestDefaultContentType:
    def test_json_body_is_labelled_json(self):
        assert default_content_type('{"hitsPerPage":100}') == "application/json"

    def test_json_scalar_still_counts(self):
        assert default_content_type("123") == "application/json"

    def test_non_json_falls_back_to_text(self):
        assert default_content_type("a=1&b=2") == "text/plain; charset=utf-8"


class TestRequestPlumbing:
    """The validated request must actually reach the transport."""

    async def test_post_sends_method_body_and_headers(self, monkeypatch):
        seen = {}

        async def _fake_request(self, method, url, **kwargs):
            seen["method"] = method
            seen["url"] = url
            seen["body"] = kwargs.get("body")
            seen["headers"] = kwargs.get("headers")
            return _JsonResponse(url)

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr(
            "fetchaller.tools.fetch.check_host",
            _allow_host,
        )

        result = await _fetch_url_impl(
            "https://api.example.com/search/jobs",
            method="POST",
            headers={"Accept": "application/json"},
            body='{"hitsPerPage":1}',
            timeout=_PARSER_BUDGET,
        )

        assert seen["method"] == "POST"
        assert seen["body"] == '{"hitsPerPage":1}'
        assert seen["headers"]["accept"] == "application/json"
        # Supplied for the caller, who did not set it.
        assert seen["headers"]["content-type"] == "application/json"
        assert result["content_type"] == "json"

    async def test_caller_content_type_is_not_overridden(self, monkeypatch):
        seen = {}

        async def _fake_request(self, method, url, **kwargs):
            seen.update(kwargs.get("headers") or {})
            return _JsonResponse(url)

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        await _fetch_url_impl(
            "https://api.example.com/x",
            method="POST",
            body="a=1",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=_PARSER_BUDGET,
        )

        assert seen["content-type"] == "application/x-www-form-urlencoded"

    async def test_post_bypasses_the_response_cache(self, monkeypatch):
        """The cache is keyed by URL alone, so a POST would serve and poison the
        GET entry for the same address."""

        class _Cache:
            def __init__(self):
                self.reads = []
                self.writes = []

            def get(self, key):
                self.reads.append(key)
                return None

            def set(self, key, *args, **kwargs):
                self.writes.append(key)

        cache = _Cache()

        async def _fake_request(self, method, url, **kwargs):
            return _JsonResponse(url)

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        await _fetch_url_impl(
            "https://api.example.com/x",
            method="POST",
            body="{}",
            timeout=_PARSER_BUDGET,
            cache=cache,
        )

        assert cache.reads == []
        assert cache.writes == []

    @pytest.mark.parametrize(
        "url",
        [
            # Each URL is one its interceptor takes on a GET: an item id of 8+ digits, a
            # posting rather than a board for Greenhouse and Lever.
            "https://www.aliexpress.com/item/10050000000001.html",
            "https://www.alibaba.com/product-detail/foo_1600000000001.html",
            "https://www.aliexpress.com/w/wholesale-widget.html",
            "https://boards.greenhouse.io/example/jobs/1234567",
            "https://jobs.ashbyhq.com/example",
            "https://jobs.lever.co/example/00000000-0000-0000-0000-000000000001",
            "https://example.bamboohr.com/careers",
            "https://example.teamtailor.com/jobs",
            "https://www.reddit.com/r/python/",
            "https://github.com/owner/repo/blob/main/README.md",
            "https://wellfound.com/jobs",
            "https://www.kijiji.ca/b-city/k0l1700273",
        ],
    )
    async def test_post_skips_every_site_interceptor(self, monkeypatch, url):
        """Every interceptor answers a URL pattern by issuing its OWN request
        against a structured API, which would silently discard the caller's
        method and body and hand back a GET's answer to a POST.

        Asserted at the transport: an interceptor that fires is visible either
        as a session.get() or as its own outbound call, and neither may happen.
        Every interceptor fires before the fetch, so the answers are status-only.
        """
        seen = []

        async def _fake_request(self, method, target, **kwargs):
            seen.append((method, target))
            return _Status(target)

        async def _fake_get(self, target, **kwargs):
            seen.append(("GET", target))
            return _Status(target)

        async def _no_wait():
            return None

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        # Reddit reaches the transport through two pieces of process-global
        # state: a shared rate limiter another test may have deferred, and a
        # cached session another test may have replaced with its own mock.
        # Either one would keep this case away from the transport entirely and
        # let the assertion below pass for the wrong reason.
        monkeypatch.setattr("fetchaller.ratelimit.reddit_limiter.wait", _no_wait)
        await close_reddit_session()

        await _fetch_url_impl(url, method="POST", body="{}", timeout=_PARSER_BUDGET)

        assert seen == [("POST", url)], f"interceptor fired for {url}: {seen}"

    async def test_get_still_uses_get(self, monkeypatch):
        seen = {}

        async def _fake_get(self, url, **kwargs):
            seen["url"] = url
            return _JsonResponse(url)

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        await _fetch_url_impl("https://api.example.com/x", timeout=_PARSER_BUDGET)

        assert seen["url"] == "https://api.example.com/x"


class TestRedirectSemantics:
    async def test_303_downgrades_post_to_a_bodyless_get(self, monkeypatch):
        calls = []

        async def _fake_request(self, method, url, **kwargs):
            calls.append(("request", method, kwargs.get("body")))
            return _Redirect("https://api.example.com/result", 303)

        async def _fake_get(self, url, **kwargs):
            calls.append(("get", "GET", kwargs.get("body")))
            return _JsonResponse(url)

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        await _fetch_url_impl(
            "https://api.example.com/search",
            method="POST",
            body="{}",
            timeout=_PARSER_BUDGET,
        )

        assert calls[0][1] == "POST"
        assert calls[1] == ("get", "GET", None)

    async def test_307_replays_method_and_body(self, monkeypatch):
        calls = []

        async def _fake_request(self, method, url, **kwargs):
            calls.append((method, kwargs.get("body")))
            if len(calls) == 1:
                return _Redirect("https://api.example.com/result", 307)
            return _JsonResponse(url)

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        await _fetch_url_impl(
            "https://api.example.com/search",
            method="POST",
            body='{"q":1}',
            timeout=_PARSER_BUDGET,
        )

        assert calls == [("POST", '{"q":1}'), ("POST", '{"q":1}')]

    @pytest.mark.parametrize(
        "location",
        [
            "https://elsewhere.example/result",
            "http://api.example.com/result",
            "https://api.example.com:8443/result",
        ],
    )
    async def test_cross_origin_307_refuses_to_replay_post(self, monkeypatch, location):
        calls = []

        async def _fake_request(self, method, url, **kwargs):
            calls.append((method, url, kwargs.get("body"), kwargs.get("headers") or {}))
            return _Redirect(location, 307)

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        result = await _fetch_url_impl(
            "https://api.example.com/search",
            method="POST",
            headers={"X-Client-Secret": "secret"},
            body='{"password":"secret"}',
            timeout=10,
        )

        assert result == {
            "error": (
                "Cross-origin 307/308 redirect refused because "
                "replaying the request could expose its body or headers."
            )
        }
        assert calls == [
            (
                "POST",
                "https://api.example.com/search",
                '{"password":"secret"}',
                {
                    "x-client-secret": "secret",
                    "content-type": "application/json",
                },
            )
        ]

    async def test_a_cookie_set_on_the_way_is_there_when_the_redirects_come_back(self, monkeypatch):
        async def _fake_get(self, url, **kwargs):
            if url == "https://help.example.com/article":
                return _Redirect("https://login.example.org/", 302, url, cookies=["return_to=/read; Path=/", "seen=1"])
            if url == "https://login.example.org/":
                return _Redirect("https://help.example.com/back", 302, url)
            if url == "https://help.example.com/back":
                return _Redirect(self.get_cookie("return_to", url) or "/home", 302, url)
            return _JsonResponse(url)

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        result = await _fetch_url_impl("https://help.example.com/article", timeout=_PARSER_BUDGET)

        assert result["url"] == "https://help.example.com/read"

    async def test_unsafe_headers_are_dropped_when_redirect_changes_origin(self, monkeypatch):
        seen = []

        async def _fake_get(self, url, **kwargs):
            seen.append(kwargs.get("headers") or {})
            if len(seen) == 1:
                return _Redirect("https://elsewhere.example/x", 302)
            return _JsonResponse(url)

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        await _fetch_url_impl(
            "https://api.example.com/x",
            headers={
                "Authorization": "Bearer secret",
                "X-Client-Secret": "custom secret",
                "Referer": "https://private.example/path",
                "Accept": "application/json",
                "Accept-Language": "en-CA",
            },
            timeout=_PARSER_BUDGET,
        )

        assert seen[0]["authorization"] == "Bearer secret"
        assert seen[1] == {
            "accept": "application/json",
            "accept-language": "en-CA",
        }


# --------------------------------------------------------------------------
# Test doubles
# --------------------------------------------------------------------------


async def _allow_host(hostname):
    from fetchaller.security.ssrf import HostVerdict

    return HostVerdict(hostname, False, ["93.184.216.34"])


class _Headers(dict):
    pass


class _JsonResponse:
    def __init__(self, url):
        self.status_code = 200
        self.url = url
        self.headers = _Headers({"content-type": "application/json"})
        self.text = '{"results":{"count":1}}'
        self.content = self.text.encode()


class _Status:
    """A status-only answer, no headers and no body: for a real site where only the requests sent are asserted."""

    def __init__(self, url, status_code=200):
        self.status_code = status_code
        self.url = url
        self.headers = _Headers()
        self.text = ""
        self.content = b""


class _Redirect:
    def __init__(self, location, status_code, url="https://api.example.com/search", cookies=()):
        self.status_code = status_code
        self.url = url
        self.headers = _Headers({"location": location})
        self.text = ""
        self.content = b""
        self._cookies = list(cookies)

    def get_all(self, name):
        return self._cookies if name.lower() == "set-cookie" else []


class TestCredentialsFollowTheOrigin:
    """Credentials are scoped to the origin the caller named, not the hostname.

    Keying only on hostname let an https -> http redirect on the same name put a
    bearer token on the wire in cleartext, and a port change hand it to a
    different service on the same machine.
    """

    @staticmethod
    async def _run(monkeypatch, start, location):
        seen = []

        async def _fake_get(self, target, **kwargs):
            seen.append(kwargs.get("headers") or {})
            if len(seen) == 1:
                return _Redirect(location, 302, url=start)
            return _JsonResponse(target)

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        await _fetch_url_impl(
            start,
            headers={"Authorization": "Bearer secret", "Accept": "application/json"},
            timeout=_PARSER_BUDGET,
        )
        return seen

    async def test_scheme_downgrade_drops_credentials(self, monkeypatch):
        seen = await self._run(
            monkeypatch,
            "https://api.example.com/x",
            "http://api.example.com/x",
        )
        assert seen[0]["authorization"] == "Bearer secret"
        assert "authorization" not in seen[1]

    async def test_port_change_drops_credentials(self, monkeypatch):
        seen = await self._run(
            monkeypatch,
            "https://api.example.com/x",
            "https://api.example.com:8443/x",
        )
        assert "authorization" not in seen[1]

    async def test_same_origin_redirect_keeps_credentials(self, monkeypatch):
        """A plain path redirect within one origin is still the caller's server."""
        seen = await self._run(
            monkeypatch,
            "https://api.example.com/x",
            "https://api.example.com/y",
        )
        assert seen[1]["authorization"] == "Bearer secret"

    async def test_explicit_default_port_is_the_same_origin(self, monkeypatch):
        seen = await self._run(
            monkeypatch,
            "https://api.example.com/x",
            "https://api.example.com:443/y",
        )
        assert seen[1]["authorization"] == "Bearer secret"


class TestRedditRefererIsPinned:
    async def test_caller_referer_cannot_override_the_pin(self, monkeypatch):
        """Two Referer values would go on the wire, and the point of pinning is
        that this header is not caller-controlled."""
        seen = []

        async def _fake_get(self, target, **kwargs):
            seen.append(kwargs.get("headers") or {})
            return _Status(target)

        async def _no_wait():
            return None

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        monkeypatch.setattr("fetchaller.ratelimit.reddit_limiter.wait", _no_wait)
        await close_reddit_session()

        await _fetch_url_impl(
            "https://www.reddit.com/r/python/.json",
            headers={"Referer": "https://leaky.example/secret-path"},
            timeout=_PARSER_BUDGET,
        )

        headers = seen[0]
        referers = [value for key, value in headers.items() if key.lower() == "referer"]
        assert referers == ["https://www.reddit.com/"]


class TestPostSkipsPostFetchEmbedHandlers:
    """The interceptors that run BEFORE the fetch are not the only ones.

    After an HTML response comes back, a preflight pass looks for embedded job
    boards (Greenhouse, Ashby, BambooHR, JazzHR), feeds, and GitHub/AliExpress
    structures, and each match issues its OWN secondary request and REPLACES the
    body with that board. On a POST that returns HTML, the caller would get a
    GET of somebody else's board instead of their own response.

    Each page is the site's recorded answer to a POST (fixtures/request_options/README.md),
    replayed for the same POST; read with GET, the same markup arms its handler. A
    Teamtailor career site answers a POST with 404, so it has no such page and no test.
    """

    @staticmethod
    async def _post(monkeypatch, url, fixture, content_type):
        html = (FIXTURES / fixture).read_text(encoding="utf-8")
        seen = []

        async def _fake_request(self, method, target, **kwargs):
            seen.append((method, target))
            return _HtmlResponse(target, html, content_type)

        async def _fake_get(self, target, **kwargs):
            # Only a handler that fires would GET, and the assertion on `seen` fails it.
            seen.append(("GET", target))
            return _Status(target)

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        result = await _fetch_url_impl(url, method="POST", body="{}", timeout=_PARSER_BUDGET)
        return html, seen, result

    async def test_bamboohr_embed_does_not_hijack_a_post(self, monkeypatch):
        url = "https://avidbots.com/company/careers/"
        html, seen, result = await self._post(
            monkeypatch, url, "avidbots_careers_post.html", "text/html; charset=utf-8"
        )

        assert '<div id="BambooHR" data-domain="avidbots.bamboohr.com"' in html
        assert seen == [("POST", url)], seen
        assert result["content"].startswith("# Avidbots careers — Create the future today")

    async def test_ashby_embed_does_not_hijack_a_post(self, monkeypatch):
        url = "https://skywatch.com/careers/"
        html, seen, _ = await self._post(monkeypatch, url, "skywatch_careers_post.html", "text/html; charset=UTF-8")

        assert '<script src="https://jobs.ashbyhq.com/skywatch/embed">' in html
        assert seen == [("POST", url)], seen

    async def test_feed_autodiscovery_does_not_hijack_a_post(self, monkeypatch):
        url = "https://www.phpbb.com/community/"
        html, seen, _ = await self._post(monkeypatch, url, "phpbb_community_post.html", "text/html; charset=UTF-8")

        assert '<link rel="alternate" type="application/atom+xml" title="Feed - phpBB.com" href="/community/feed" />' in html
        assert seen == [("POST", url)], seen


class _HtmlResponse:
    def __init__(self, url, html, content_type="text/html; charset=utf-8"):
        self.status_code = 200
        self.url = url
        self.headers = _Headers({"content-type": content_type})
        self.text = html
        self.content = html.encode()


class TestPostRedirectsAreStillSsrfChecked:
    """Adding a verb must not create a path around the pin-every-hop rule."""

    @staticmethod
    async def _redirect_to(monkeypatch, location, method="POST"):
        from fetchaller.security.ssrf import BLOCK_PRIVATE, HostVerdict

        seen = []

        async def _check(hostname):
            seen.append(hostname)
            if hostname in ("api.example.com", "elsewhere.example"):
                return HostVerdict(hostname, False, ["93.184.216.34"])
            return HostVerdict(hostname, True, [], BLOCK_PRIVATE)

        async def _fake_request(self, verb, target, **kwargs):
            return _Redirect(location, 302, url=target)

        async def _fake_get(self, target, **kwargs):
            return _Redirect(location, 302, url=target)

        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _check)

        kwargs = {"method": method}
        if method == "POST":
            kwargs["body"] = "{}"
        result = await _fetch_url_impl("https://api.example.com/x", timeout=10, **kwargs)
        return seen, result

    @pytest.mark.parametrize("method", ["GET", "POST"])
    async def test_redirect_to_a_private_host_is_refused(self, monkeypatch, method):
        seen, result = await self._redirect_to(
            monkeypatch, "http://169.254.169.254/latest/meta-data/", method=method
        )

        assert "error" in result
        assert "private" in result["error"].lower()
        # The redirect target was validated BEFORE any connection to it.
        assert "169.254.169.254" in seen

    async def test_a_refused_redirect_names_its_host_but_not_what_its_url_carries(self, monkeypatch):
        # a redirect to an internal callback can carry an authorization code, or credentials in the userinfo
        _, result = await self._redirect_to(
            monkeypatch, "http://user:secret@10.0.0.5/oauth/callback?code=abc123#frag", method="GET"
        )
        assert "10.0.0.5" in result["error"]
        assert not any(part in result["error"] for part in ("secret", "user:", "abc123", "callback", "frag"))

    async def test_post_redirect_to_a_public_host_is_validated_and_pinned(self, monkeypatch):
        seen, _ = await self._redirect_to(monkeypatch, "https://elsewhere.example/y")

        assert "elsewhere.example" in seen

    @pytest.mark.parametrize("location", ["http://[bad/", "//[::1/x", "https://elsewhere.example:99999/"])
    async def test_an_unparseable_redirect_target_is_reported(self, monkeypatch, location):
        """wafer >= 0.7.17 returns such a 3xx unfollowed; urljoin raised on an
        unclosed "[" before the target check, so the caller got a bare
        ValueError instead of the reason."""
        seen, result = await self._redirect_to(monkeypatch, location, method="GET")

        assert result == {"error": "Redirect target is not a valid HTTP(S) URL."}
        assert set(seen) == {"api.example.com"}  # the target was never resolved

    async def test_ebays_redirect_to_its_sign_in_page_is_reported_not_followed(self, monkeypatch):
        """eBay answers a logged-out read of sold listings with a 302 to sign-in
        (the Location is the one it sent on 2026-12-11). Requested on its own,
        the sign-in page draws eBay's captcha, and the caller was told the page
        was bot-protected and to try again."""
        search = "https://www.ebay.com/sch/i.html?_nkw=raspberry+pi+5&LH_Sold=1&LH_Complete=1"
        sign_in = (
            "https://signin.ebay.com/ws/eBayISAPI.dll?SignIn&siteid=0&ru=https%3A%2F%2Fwww.ebay.com"
            "%2Fsch%2Fi.html%3F_nkw%3Draspberry%2Bpi%2B5%26LH_Sold%3D1%26LH_Complete%3D1&sgfl=srch"
        )
        seen = []

        async def _check(hostname):
            seen.append(hostname)
            return await _allow_host(hostname)

        async def _fake_get(self, target, **kwargs):
            seen.append(target)
            return _Redirect(sign_in, 302, url=target)

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _check)

        result = await _fetch_url_impl(search, timeout=10)

        assert "sign-in page" in result["error"]
        assert [item for item in seen if item.startswith("http")] == [search]
        assert not any("signin" in item for item in seen), seen

    @pytest.mark.parametrize("start", ["https://faß.example/x", "https://api.example.com/x"])
    async def test_a_host_the_idn_standards_spell_differently_is_refused(self, monkeypatch, start):
        """faß is fass.example to the resolver (IDNA 2003) but xn--fa-hia.example
        to the transport (UTS 46): wafer 0.7.22 fetched fass.example, another
        domain, and later wafer refuses the URL. Refused here, before any lookup,
        whether the caller named it or a redirect did."""
        seen = []

        async def _check(hostname):
            seen.append(hostname)
            return await _allow_host(hostname)

        async def _fake_get(self, target, **kwargs):
            seen.append(target)
            return _Redirect("https://faß.example/y", 302, url=target)

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _check)

        result = await _fetch_url_impl(start, timeout=10)

        assert "faß.example" in result["error"]
        assert not any("fass" in str(item) or "faß" in str(item) for item in seen), seen


class TestTerminalChallengeAdvice:
    """A firewall rule denying the request is not a state to wait out.

    wafer reported a Cloudflare WAF block (Error 1020) as `generic_js`, a
    solvable type, so the advice was "try again — this sometimes resolves on
    retry". It never does: the rule returns the same answer to every retry,
    rotation, and browser solve. wafer now labels these `cloudflare_block`.
    """

    def test_terminal_block_does_not_promise_a_retry(self):
        from fetchaller.tools.fetch import describe_challenge

        message = describe_challenge("cloudflare_block")

        assert "Try again" not in message
        assert "not a challenge to solve" in message
        assert "403" in message

    def test_terminal_block_suggests_checking_the_url(self):
        """A parked or misspelled domain blocking everything looks exactly like
        a bot wall — airmatrix.ca vs the real airmatrix.ai."""
        from fetchaller.tools.fetch import describe_challenge

        assert "URL is right" in describe_challenge("cloudflare_block")

    @pytest.mark.parametrize("challenge", ["generic_js", "turnstile", "datadome", "reddit"])
    def test_solvable_challenges_keep_the_retry_hint(self, challenge):
        from fetchaller.tools.fetch import describe_challenge

        message = describe_challenge(challenge)

        assert "Try again" in message
        assert challenge in message

    def test_missing_challenge_type_still_renders(self):
        from fetchaller.tools.fetch import describe_challenge

        assert "unknown" in describe_challenge(None)

    async def test_the_fetch_path_uses_it(self, monkeypatch):
        import wafer

        from fetchaller.tools.fetch import _fetch_url_impl

        async def _blocked(self, target, **kwargs):
            raise wafer.ChallengeDetected("cloudflare_block", target, 403)

        monkeypatch.setattr("wafer.AsyncSession.get", _blocked)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        result = await _fetch_url_impl("https://blocked.example/", timeout=10)

        assert "Try again" not in result["error"]
        assert "cloudflare_block" in result["error"]

    def test_terminal_block_suggests_the_calling_page_as_referer(self):
        """A zone can refuse its API until one of its pages has run Turnstile,
        which wafer clears only on a page the request names as its Referer."""
        from fetchaller.tools.fetch import describe_challenge

        assert "as the Referer header" in describe_challenge("cloudflare_block")

    def test_no_referer_hint_when_the_request_named_a_page(self):
        from fetchaller.tools.fetch import describe_challenge

        message = describe_challenge("cloudflare_block", caller_page=True)

        assert "Referer" not in message
        assert "not a challenge to solve" in message

    @pytest.mark.parametrize("challenge", ["generic_js", "akamai", None])
    def test_solvable_challenges_carry_no_referer_hint(self, challenge):
        from fetchaller.tools.fetch import describe_challenge

        assert "Referer" not in describe_challenge(challenge)

    @pytest.mark.parametrize("raised", ["RequestBlocked", "ChallengeDetected"])
    async def test_a_block_never_reaches_the_browser(self, monkeypatch, raised):
        """A render of a blocked URL lands on the same block page: on
        2026-11-24 it cost a browser launch and one more request to the site.
        Matched on the type too, for a wafer that raises the plain class."""
        from unittest.mock import AsyncMock

        import wafer

        from fetchaller.tools.fetch import _fetch_url_impl

        async def _blocked(self, target, **kwargs):
            raise getattr(wafer, raised)("cloudflare_block", target, 403)

        render = AsyncMock(return_value=None)
        monkeypatch.setattr("wafer.AsyncSession.get", _blocked)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        monkeypatch.setattr("fetchaller.tools.fetch._render_after_challenge", render)

        result = await _fetch_url_impl("https://blocked.example/api/x", timeout=10, browser_solver=object())

        render.assert_not_awaited()
        assert "cloudflare_block" in result["error"]
        assert "as the Referer header" in result["error"]

    @pytest.mark.parametrize("challenge", ["akamai", "akamai_denied"])
    async def test_a_failed_akamai_solve_never_reaches_the_browser_twice(self, monkeypatch, challenge):
        """wafer's own solve already took the URL through the browser with the
        same Akamai handler a render runs; in the image on 2026-11-24 the
        render after a failed eBay solve was refused 5 of 5 times, ~20 s each."""
        from unittest.mock import AsyncMock

        import wafer

        from fetchaller.tools.fetch import _fetch_url_impl

        async def _refused(self, target, **kwargs):
            raise wafer.ChallengeDetected(challenge, target, 403)

        render = AsyncMock(return_value=None)
        monkeypatch.setattr("wafer.AsyncSession.get", _refused)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        monkeypatch.setattr("fetchaller.tools.fetch._render_after_challenge", render)

        result = await _fetch_url_impl("https://denied.example/p/1", timeout=10, browser_solver=object())

        render.assert_not_awaited()
        assert f"Protected by {challenge} bot detection" in result["error"]
        assert "Referer" not in result["error"]

    async def test_an_akamai_api_refusal_still_tries_the_render(self, monkeypatch):
        """wafer solves Akamai's 206 API refusal on the caller's page when the
        request names one, so a render of the URL can be a different attempt."""
        from unittest.mock import AsyncMock

        import wafer

        from fetchaller.tools.fetch import _fetch_url_impl

        async def _refused(self, target, **kwargs):
            raise wafer.ChallengeDetected("akamai", target, 206)

        render = AsyncMock(return_value=None)
        monkeypatch.setattr("wafer.AsyncSession.get", _refused)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        monkeypatch.setattr("fetchaller.tools.fetch._render_after_challenge", render)

        result = await _fetch_url_impl("https://denied.example/api/x", timeout=10, browser_solver=object())

        render.assert_awaited_once()
        assert "Protected by akamai bot detection" in result["error"]

    async def test_a_block_with_a_referer_drops_the_hint(self, monkeypatch):
        import wafer

        from fetchaller.tools.fetch import _fetch_url_impl

        async def _blocked(self, target, **kwargs):
            raise wafer.RequestBlocked("cloudflare_block", target, 403)

        monkeypatch.setattr("wafer.AsyncSession.get", _blocked)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        result = await _fetch_url_impl(
            "https://blocked.example/api/x",
            timeout=10,
            headers={"referer": "https://blocked.example/map"},
        )

        assert "cloudflare_block" in result["error"]
        assert "Referer" not in result["error"]

    async def test_a_solvable_challenge_still_tries_the_render(self, monkeypatch):
        from unittest.mock import AsyncMock

        import wafer

        from fetchaller.tools.fetch import _fetch_url_impl

        async def _challenged(self, target, **kwargs):
            raise wafer.ChallengeDetected("imperva", target, 403)

        render = AsyncMock(return_value=None)
        monkeypatch.setattr("wafer.AsyncSession.get", _challenged)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        monkeypatch.setattr("fetchaller.tools.fetch._render_after_challenge", render)

        result = await _fetch_url_impl("https://challenged.example/", timeout=10, browser_solver=object())

        render.assert_awaited_once()
        assert "imperva" in result["error"]

    @pytest.mark.parametrize(
        ("challenge", "status", "outcome", "renders"),
        [
            # wafer's browser loaded the URL and the site refused it: a render
            # repeats that, whatever the WAF.
            ("imperva", 403, "refused", False),
            ("akamai", 206, "refused", False),
            # Anything else leaves the render a different attempt, Akamai too.
            ("akamai", 403, "cleared", True),
            ("akamai", 403, "other_page", True),
            ("akamai", 403, "failed", True),
            ("imperva", 403, "failed", True),
        ],
    )
    async def test_the_browser_outcome_decides_the_render(self, monkeypatch, challenge, status, outcome, renders):
        """wafer >= 0.7.18 reports how its browser attempt at the URL ended."""
        from unittest.mock import AsyncMock

        import wafer

        from fetchaller.tools.fetch import _fetch_url_impl

        async def _challenged(self, target, **kwargs):
            exc = wafer.ChallengeDetected(challenge, target, status)
            exc.browser_outcome = outcome
            raise exc

        render = AsyncMock(return_value=None)
        monkeypatch.setattr("wafer.AsyncSession.get", _challenged)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        monkeypatch.setattr("fetchaller.tools.fetch._render_after_challenge", render)

        result = await _fetch_url_impl("https://challenged.example/p", timeout=10, browser_solver=object())

        assert render.await_count == (1 if renders else 0)
        assert f"Protected by {challenge} bot detection" in result["error"]

    async def test_a_block_never_renders_whatever_the_outcome(self, monkeypatch):
        from unittest.mock import AsyncMock

        import wafer

        from fetchaller.tools.fetch import _fetch_url_impl

        async def _blocked(self, target, **kwargs):
            exc = wafer.RequestBlocked("cloudflare_block", target, 403)
            exc.browser_outcome = "failed"
            raise exc

        render = AsyncMock(return_value=None)
        monkeypatch.setattr("wafer.AsyncSession.get", _blocked)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
        monkeypatch.setattr("fetchaller.tools.fetch._render_after_challenge", render)

        await _fetch_url_impl("https://blocked.example/api/x", timeout=10, browser_solver=object())

        render.assert_not_awaited()


class TestSharedCacheIsolation:
    """The response cache is keyed by URL alone, so only a plain GET may use it.

    Reads were gated on `structured`; writes were not. A POST returning HTML
    wrote into the GET entry for that URL, and a GET carrying `Authorization`
    stored its authenticated body under the plain URL for the next caller.
    """

    class _Cache:
        def __init__(self):
            self.reads: list[str] = []
            self.writes: list[str] = []

        def get(self, key):
            self.reads.append(key)
            return None

        def set(self, key, *args, **kwargs):
            self.writes.append(key)

    @staticmethod
    def _html(url, body="<html><body><h1>Secret</h1><p>Account data.</p></body></html>"):
        return _HtmlResponse(url, body)

    async def _run(self, monkeypatch, **kwargs):
        cache = self._Cache()

        async def _fake_get(self, target, **kw):
            return TestSharedCacheIsolation._html(target)

        async def _fake_request(self, verb, target, **kw):
            return TestSharedCacheIsolation._html(target)

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("wafer.AsyncSession.request", _fake_request)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        result = await _fetch_url_impl(
            "https://api.example.com/account", timeout=_PARSER_BUDGET, cache=cache, **kwargs
        )
        return cache, result

    async def test_post_returning_html_never_writes_the_get_cache(self, monkeypatch):
        cache, result = await self._run(monkeypatch, method="POST", body="{}")

        assert "content" in result
        assert cache.writes == [], f"POST poisoned the shared cache: {cache.writes}"
        assert cache.reads == []

    async def test_authenticated_get_never_writes_the_shared_cache(self, monkeypatch):
        """Otherwise the next anonymous caller of this URL is served the
        authenticated body."""
        cache, result = await self._run(
            monkeypatch, headers={"Authorization": "Bearer secret"}
        )

        assert "content" in result
        assert cache.writes == [], f"authenticated body cached: {cache.writes}"

    async def test_authenticated_get_never_reads_the_shared_cache(self, monkeypatch):
        """It would be served an anonymous body as if it were its own."""
        cache, _ = await self._run(monkeypatch, headers={"Authorization": "Bearer secret"})

        assert cache.reads == []

    async def test_any_caller_header_opts_out_of_the_shared_cache(self, monkeypatch):
        """Not just credentials: `Accept` changes the representation, and the
        key does not record it."""
        cache, _ = await self._run(monkeypatch, headers={"Accept": "application/json"})

        assert cache.writes == []
        assert cache.reads == []

    async def test_a_plain_get_still_uses_the_cache(self, monkeypatch):
        """The gate must not disable caching for ordinary fetches."""
        cache, result = await self._run(monkeypatch)

        assert "content" in result
        assert cache.reads, "plain GET stopped reading the cache"
        assert cache.writes, "plain GET stopped writing the cache"

    async def test_header_carrying_get_skips_site_interceptors(self, monkeypatch):
        """An interceptor issues its own request and would drop the header,
        answering a different request than the caller asked for."""
        seen = []

        async def _fake_get(self, target, **kw):
            seen.append(target)
            return _Status(target)

        monkeypatch.setattr("wafer.AsyncSession.get", _fake_get)
        monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)

        url = "https://boards.greenhouse.io/example/jobs/1234567"  # a posting: the interceptor takes it on a plain GET
        await _fetch_url_impl(url, timeout=_PARSER_BUDGET, headers={"Authorization": "Bearer s"})

        assert seen == [url], f"interceptor fired for a header-carrying GET: {seen}"
