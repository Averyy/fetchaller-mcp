"""Search provider parsing, pagination, fallback, provenance and cancellation.

A provider's answer here is a real capture, asked for with the query it answered
(tests/fixtures/google_docs, tests/fixtures/search, tests/fixtures/brave_*.html,
tests/fixtures/ddg_html.html); otherwise it is a status-only answer, a wafer
exception or hostile input.
"""

import asyncio
import base64
import json
import time
from html import escape
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote, quote_plus

import pytest

import src.fetchaller.search as search_mod
from src.fetchaller.content._isolated import IsolatedTimeoutError
from src.fetchaller.ratelimit import DomainRateLimiter
from src.fetchaller.search import _MAX_RESULTS_OUTPUT_CHARS, _cache, _dedup_key, _format_results, google, search
from src.fetchaller.search import brave as brave_mod
from src.fetchaller.search import ddg as ddg_mod
from src.fetchaller.search.brave import extract_results as brave_extract
from src.fetchaller.search.brave import fetch_brave
from src.fetchaller.search.ddg import MAX_DDG_PAGE, NO_RESULTS_TWICE
from src.fetchaller.search.ddg import extract_results as ddg_extract
from src.fetchaller.search.ddg import search_ddg as ddg_search

FIXTURES = Path(__file__).parent / "fixtures"
# The query every captured first page answers: Google's page1.json, ddg_page1.html and both Brave page 1s.
QUERY = "Python asyncio documentation"


def recorded(name: str) -> str:
    """A capture from tests/fixtures/search (see its README)."""
    return (FIXTURES / "search" / name).read_text()


def answer(text: str = "", status: int = 200, headers: dict | None = None, challenge_type=None):
    """A response carrying a capture's body, or only a status (and headers) when ``text`` is empty."""
    return SimpleNamespace(status_code=status, headers=headers or {}, text=text, challenge_type=challenge_type)


@pytest.fixture(autouse=True)
def provider_pacing_state(monkeypatch):
    # Unit tests use captured responses without wall-clock waits. Dedicated
    # timing tests below restore the real interval on a controlled clock.
    for module, name in ((brave_mod, "brave_search_limiter"), (ddg_mod, "ddg_search_limiter")):
        monkeypatch.setattr(module, name, DomainRateLimiter(0.0, jitter=(0.0, 0.0)))
        monkeypatch.setattr(module, "_request_lock", asyncio.Lock())
        monkeypatch.setattr(module, "_backoff_until", 0.0)


@pytest.fixture(autouse=True)
def inline_parsers(monkeypatch):
    # The parsers run in worker processes behind a real timeout; here they run
    # inline, so no test waits on a process or on the wall clock.
    async def parse(function, *args, **_kwargs):
        return function(*args)

    for module in (brave_mod, ddg_mod, google):
        monkeypatch.setattr(module, "run_isolated", parse)


class TestDDGExtraction:
    """Test DuckDuckGo HTML extraction."""

    def test_normal_results_from_fixture(self):
        """Real DDG fixture produces expected results."""
        html = (FIXTURES / "ddg_html.html").read_text()
        results = ddg_extract(html)
        assert len(results) == 10
        # Should have Real Python as first result
        assert "realpython.com" in results[0].url
        # All results should have titles, URLs, and snippets
        for r in results:
            assert r.title
            assert r.url.startswith("http")
            assert r.snippet

    def test_titles_links_and_snippets_from_a_captured_page(self):
        # DDG wraps every link in its own redirect (//duckduckgo.com/l/?uddg=...).
        first, second = ddg_extract(recorded("ddg_page1.html"))[:2]
        assert first.title == "asyncio — Asynchronous I/O — Python 3.15.3 documentation"
        assert first.url == "https://docs.python.org/3/library/asyncio.html"
        assert first.snippet.startswith("asyncio is a library to write concurrent code using the async/await syntax.")
        assert second.url == "https://docs.python.org/3/library/asyncio-dev.html"

    def test_captured_page_snippets_keep_their_spaces(self):
        results = ddg_extract((FIXTURES / "ddg_html.html").read_text())
        joined = " ".join(r.snippet for r in results)
        assert "Python'sasyncio" not in joined and "Python's asyncio" in joined

    def test_empty_html_returns_empty(self):
        """Empty HTML returns no results."""
        results = ddg_extract("<html><body></body></html>")
        assert results == []

    def test_adversarial_result_count_and_fields_are_bounded(self):
        huge = "x" * 20_000
        html = (
            "<html><body>"
            + "".join(
                (
                    '<div class="result">'
                    f'<a class="result__a" href="https://example.com/{i}">'
                    f"{huge}</a>"
                    f'<div class="result__snippet">{huge}</div>'
                    "</div>"
                )
                for i in range(2_000)
            )
            + "</body></html>"
        )
        results = ddg_extract(html)
        assert len(results) == 20
        assert all(len(result.title) <= 500 for result in results)
        assert all(len(result.snippet) <= 1_000 for result in results)


class TestDDGBlockDiagnostics:
    async def test_captured_bot_check_is_named_and_logged_by_its_markers(self, capsys):
        # A real 202: DDG's image-CAPTCHA "anomaly" page, its answer to page 2 of
        # "site:example.com" (the captured page 1's Next form) on 2026-12-10.
        meta = json.loads(recorded("ddg_anomaly_202.headers.json"))
        anomaly = answer(recorded("ddg_anomaly_202.html"), meta["status"], meta["headers"])
        session = SimpleNamespace(
            post=AsyncMock(side_effect=[answer(recorded("ddg_example_com_page1.html")), anomaly]),
        )
        results, error = await ddg_search(session, "site:example.com", 2)
        assert results == []
        assert error == (
            "HTTP 202 (DuckDuckGo served its bot check instead of results); "
            "DuckDuckGo rate-limit/block backoff (300s)"
        )
        warning, diagnostic = capsys.readouterr().err.splitlines()
        assert "WARNING ddg HTTP 202; backing off 300s" in warning
        assert (
            f"ddg block status=202 body_chars={len(anomaly.text)} "
            "markers=anomaly-modal,challenge-form,anomaly.js,bots use duckduckgo too,cc=sre title='DuckDuckGo' "
            "headers={server='nginx', content-type='text/html; charset=UTF-8', x-frame-options='SAMEORIGIN'"
        ) in diagnostic
        # Its cookie, and the query the page echoes in its forms, stay out of the log.
        assert "cookie" not in diagnostic.lower() and "kl=wt-wt" not in diagnostic
        assert "example.com" not in diagnostic
        assert session.post.await_count == 2

    # Hostile pages: what a block answer echoes must never reach the log.

    @pytest.mark.parametrize("encoding", ["plain", "html", "percent", "plus", "upper", "whitespace"])
    async def test_query_echoes_are_redacted_from_the_block_log(self, encoding, capsys):
        query = "private & query café"
        echoed = {
            "plain": query,
            "html": escape(query),
            "percent": quote(query, safe=""),
            "plus": quote_plus(query),
            "upper": query.upper(),
            "whitespace": query.replace(" ", "\n  "),
        }[encoding]
        body = (
            f"<html><title>{echoed} at DuckDuckGo / {echoed}</title>"
            f'<form><input name="q" value="{escape(query)}"><input value="body-only-secret"></form></html>'
        )
        session = SimpleNamespace(post=AsyncMock(return_value=SimpleNamespace(status_code=202, headers={}, text=body)))
        results, error = await ddg_search(session, query)
        captured = capsys.readouterr()
        assert captured.out == ""
        warning, diagnostic = captured.err.splitlines()
        assert "WARNING ddg HTTP 202; backing off 300s" in warning
        assert (
            f"ddg block status=202 body_chars={len(body)} markers=none "
            "title='[query] at DuckDuckGo / [query]' headers={}"
        ) in diagnostic
        assert all(value not in captured.err for value in (query, echoed, "body-only-secret", "<form", "<input"))
        assert results == []
        assert error == (
            "HTTP 202 (DuckDuckGo served its homepage instead of results); "
            "DuckDuckGo rate-limit/block backoff (300s)"
        )
        session.post.assert_awaited_once()

    @pytest.mark.parametrize(("status", "delay"), [(202, 300), (403, 300), (429, 60)])
    async def test_status_only_block_logs_no_markers_and_preserves_backoff(self, status, delay, provider_clock, capsys):
        clock, _ = provider_clock
        session = SimpleNamespace(post=AsyncMock(return_value=answer(status=status)))
        pace = AsyncMock()
        rows, error = await ddg_search(session, "private query", pace=pace)
        diagnostic = capsys.readouterr().err.splitlines()[1]
        assert f"ddg block status={status} body_chars=0 markers=none title='' headers={{}}" in diagnostic
        detail = " (DuckDuckGo served its homepage instead of results)" if status == 202 else ""
        assert (rows, error) == ([], f"HTTP {status}{detail}; DuckDuckGo rate-limit/block backoff ({delay}s)")
        clock[0] += delay - 1
        assert await ddg_search(session, "queued query", pace=pace) == (
            [], "DuckDuckGo rate-limit/block backoff (1s remaining)"
        )
        assert capsys.readouterr().err == ""
        session.post.assert_awaited_once()
        pace.assert_awaited_once()

    async def test_header_allowlist_excludes_cookies_and_redacts_echoes(self, capsys):
        query = "private query"
        headers = {
            "Set-Cookie": "cookie-secret",
            "Cookie": "request-cookie-secret",
            "X-Set-Cookie": "x-cookie-secret",
            "x-CooKie-Debug": "cookie-debug-secret",
            "Authorization": "auth-secret",
            "ETag": "etag-secret",
            "Content-Type": "text/html",
            "Content-Length": "123",
            "Server": "nginx",
            "Cache-Control": "no-cache",
            "Location": f"/html/?q={quote_plus(query)}",
            "X-DuckDuckGo": query,
            "x-secret": "token=secret-value",
        }
        await ddg_search(SimpleNamespace(post=AsyncMock(return_value=answer(status=202, headers=headers))), query)
        log = capsys.readouterr().err
        assert "ddg block status=202" in log
        for field in (
            "content-type='text/html'", "content-length='123'", "server='nginx'", "cache-control='no-cache'",
            "location='/html/?q=[query]'", "x-duckduckgo='[query]'", "x-secret=[redacted]",
        ):
            assert field in log
        assert "cookie" not in log.lower()
        assert all(value not in log for value in (query, quote_plus(query), "auth-secret", "etag-secret", "secret-value"))

    async def test_a_truncated_echo_of_the_query_is_redacted_word_by_word(self, capsys):
        query = "private secretword extra"
        body = "<title>private secretword at DuckDuckGo</title>"
        headers = {"Location": "/html/?q=private+secretw"}
        response = SimpleNamespace(status_code=202, headers=headers, text=body)
        await ddg_search(SimpleNamespace(post=AsyncMock(return_value=response)), query)
        log = capsys.readouterr().err
        assert "title='[query] [query] at DuckDuckGo'" in log
        assert "private" not in log
        assert "secretword" not in log

    async def test_diagnostic_is_bounded_and_single_line(self, capsys):
        query = "private query that must be redacted before truncation"
        body = f"<TITLE>{'t' * 90}{query}\n{'t' * 1000}</TITLE><p>body-only-secret</p>"
        response = SimpleNamespace(
            status_code=202, text=body,
            headers={"X-Long": "v" * 70 + query + "\r\n" + "v" * 2000, **{f"x-{i}": "v" * 100 for i in range(30)}},
        )
        await ddg_search(SimpleNamespace(post=AsyncMock(return_value=response)), query)
        captured = capsys.readouterr()
        assert captured.out == ""
        warning, diagnostic = captured.err.splitlines()
        assert "backing off 300s" in warning
        assert f"ddg block status=202 body_chars={len(body)} markers=none title='" in diagnostic
        assert "[query]" in diagnostic and "headers={x-long=" in diagnostic
        assert len(diagnostic.split("] ", 1)[1]) <= 500
        assert all(value not in captured.err for value in ("private", "body-only-secret", "\r", "\x1b"))


class TestDDGRequestIdentity:
    async def test_a_search_submits_the_sites_own_form_as_a_browser_does(self):
        session = MagicMock()
        session.post = AsyncMock(side_effect=[answer(recorded("ddg_page1.html")), answer(recorded("ddg_page2.html"))])
        results, error = await ddg_search(session, QUERY, 2)
        assert results and error is None
        first, second = session.post.await_args_list
        assert first.kwargs["form"] == {"q": QUERY, "b": "", "kl": "", "df": "", "kp": "-2"}
        for call in (first, second):
            assert call.kwargs["headers"] == {"Referer": "https://html.duckduckgo.com/"}
        session.get.assert_not_called()


class TestDDGPaging:
    """DDG has no page parameter: page N is the previous page's "Next" form, POSTed.

    The pages are one real walk of QUERY (2026-12-10): page 1, then each
    page's own Next form.
    """

    VQD = "4-217646696074831210665036691508689028023"
    # A query nothing matches: DDG answers it with its "No results found" block.
    NOTHING = "site:example.invalid wafer-search"

    @pytest.fixture(autouse=True)
    def clear_pages(self):
        ddg_mod._pages.clear()
        yield
        ddg_mod._pages.clear()

    @staticmethod
    def _session(*pages):
        """Each POST answers the next captured page."""
        session = MagicMock()
        session.post = AsyncMock(side_effect=[answer(recorded(page)) for page in pages])
        return session

    @staticmethod
    def _urls(page):
        return [r.url for r in ddg_extract(recorded(page))]

    async def test_page_two_posts_the_next_form(self):
        session = self._session("ddg_page1.html", "ddg_page2.html")
        results, error = await ddg_search(session, QUERY, 2)
        assert error is None
        assert results[0].url == "https://docs.python.org/3/library/asyncio-threading.html"
        assert session.post.await_count == 2
        form = session.post.await_args.kwargs["form"]
        assert (form["q"], form["s"], form["dc"], form["vqd"], form["kp"]) == (QUERY, "10", "11", self.VQD, "-2")

    async def test_page_drops_urls_given_on_earlier_pages(self):
        """DDG re-ranks between requests, so page 2 repeats page 1 URLs."""
        repeated = "https://docs.python.org/3/library/asyncio-dev.html"
        assert repeated in self._urls("ddg_page1.html") and repeated in self._urls("ddg_page2.html")
        session = self._session("ddg_page1.html", "ddg_page2.html")
        results, error = await ddg_search(session, QUERY, 2)
        assert error is None
        assert [r.url for r in results] == [u for u in self._urls("ddg_page2.html") if u != repeated]

    async def test_page_three_after_page_two_costs_one_post(self):
        session = self._session("ddg_page1.html", "ddg_page2.html", "ddg_page3.html")
        await ddg_search(session, QUERY, 2)
        results, error = await ddg_search(session, QUERY, 3)
        assert error is None
        assert [r.url for r in results] == self._urls("ddg_page3.html")
        assert session.post.await_count == 3

    async def test_cold_page_three_walks_page_two(self):
        session = self._session("ddg_page1.html", "ddg_page2.html", "ddg_page3.html")
        results, error = await ddg_search(session, QUERY, 3)
        assert error is None
        assert [r.url for r in results] == self._urls("ddg_page3.html")
        assert session.post.await_count == 3

    async def test_previous_form_is_never_followed(self):
        """From page 2 DDG lists "Previous" (s=0) before "Next"; page 3 is Next's offset."""
        session = self._session("ddg_page1.html", "ddg_page2.html", "ddg_page3.html")
        results, error = await ddg_search(session, QUERY, 3)
        assert error is None
        assert [r.url for r in results] == self._urls("ddg_page3.html")
        offsets = [call.kwargs["form"]["s"] for call in session.post.await_args_list[1:]]
        assert offsets == ["10", "25"]

    async def test_every_request_in_a_walk_is_paced(self):
        session = self._session("ddg_page1.html", "ddg_page2.html", "ddg_page3.html")
        calls = []

        async def pace():
            calls.append(1)

        await ddg_search(session, QUERY, 3, pace=pace)
        assert len(calls) == 3

    async def test_page_past_the_cap_makes_no_request(self):
        session = self._session("ddg_page1.html")
        results, error = await ddg_search(session, QUERY, MAX_DDG_PAGE + 1)
        assert results == []
        assert error
        session.post.assert_not_awaited()

    async def test_two_no_results_answers_are_a_failure_not_an_empty_result(self):
        # On 2026-11-05 DDG answered every query this way for minutes, GET and
        # its own form's POST alike; an empty result would have read as an answer.
        session = self._session("ddg_no_results.html", "ddg_no_results.html")
        calls = []

        async def pace():
            calls.append(1)

        results, error = await ddg_search(session, self.NOTHING, 1, pace=pace)
        assert results == []
        assert error == NO_RESULTS_TWICE
        assert session.post.await_count == 2  # asked twice, never more
        assert len(calls) == 2  # the second ask is paced like the first

    async def test_a_later_page_ddg_offered_is_not_empty_either(self):
        session = self._session("ddg_page1.html", "ddg_no_results.html", "ddg_no_results.html")
        assert await ddg_search(session, QUERY, 2) == ([], NO_RESULTS_TWICE)
        assert session.post.await_count == 3

    async def test_a_walk_from_two_empty_first_pages_reports_the_failure(self):
        session = self._session("ddg_no_results.html", "ddg_no_results.html")
        results, error = await ddg_search(session, self.NOTHING, 2)
        assert (results, error) == ([], NO_RESULTS_TWICE)
        assert session.post.await_count == 2


class TestBrave:
    """Brave is one GET per page: `offset` is the zero-based page index."""

    @pytest.fixture(autouse=True)
    def clear_state(self):
        _cache.clear()
        yield
        _cache.clear()

    @staticmethod
    def _session(html, status=200):
        session = MagicMock()
        session.get = AsyncMock(return_value=answer(html, status))
        return session

    def test_bolded_terms_take_no_extra_space(self):
        # Brave bolds the passage that matched ("...async/await <strong>syntax</strong>."):
        # a space between every text node once put one before the full stop.
        first = brave_extract(recorded("brave_cloaked_page1.html"))[0]
        assert first.title == "asyncio — Asynchronous I/O — Python 3.15.3 documentation"
        assert first.snippet == (
            "Hello World!: asyncio is a library to write concurrent code using the async/await syntax."
        )

    def test_extracts_only_organic_web_snippets(self):
        # The page also carries a video cluster, whose links are plain YouTube URLs.
        html = recorded("brave_cloaked_page1.html")
        assert 'data-type="cluster"' in html and "https://www.youtube.com/watch" in html
        results = brave_extract(html)
        assert len(results) == 19
        assert all(r.url.startswith(brave_mod.LINK_PREFIX) for r in results)

    def test_skips_a_snippet_without_a_title_or_an_http_link(self):
        # Malformed snippets: an empty title, and a link that is neither http(s) nor Brave's own.
        html = (
            '<div class="snippet" data-type="web"><a href="https://a.example/1"><div class="title"></div></a>'
            '<div class="generic-snippet">no title</div></div>'
            '<div class="snippet" data-type="web"><a href="/relative"><div class="title">Rel</div></a>'
            '<div class="generic-snippet">no http</div></div>'
        )
        assert brave_extract(html) == []

    async def test_page_one_sends_no_offset(self):
        session = self._session(recorded("brave_cloaked_page1.html"))
        results, error = await fetch_brave(session, QUERY, 1)
        assert error is None and len(results) == 19
        params = session.get.await_args.kwargs["params"]
        assert params["q"] == QUERY and "offset" not in params

    async def test_page_n_sends_the_zero_based_offset(self):
        session = self._session((FIXTURES / "brave_page2.html").read_text())
        results, error = await fetch_brave(session, QUERY, 2)
        assert error is None and len(results) == 20
        assert session.get.await_args.kwargs["params"]["offset"] == "1"

    async def test_the_pace_runs_before_the_request(self):
        session = self._session(recorded("brave_cloaked_page1.html"))
        response = session.get.return_value
        order = []

        async def pace():
            order.append("pace")

        async def get(*_a, **_k):
            order.append("get")
            return response

        session.get = get
        results, error = await fetch_brave(session, QUERY, 1, pace=pace)
        assert order == ["pace", "get"]
        assert error is None and len(results) == 19

    async def test_banner_with_no_results_is_empty_not_an_error(self):
        # Brave's "Not many great matches" banner, for a query nothing matches.
        session = self._session(recorded("brave_no_results.html"))
        assert await fetch_brave(session, "site:example.invalid wafer-search", 1) == ([], None)

    async def test_unrecognized_200_is_an_error(self):
        session = self._session("<html><body>something else</body></html>")
        results, error = await fetch_brave(session, "q", 1)
        assert results == [] and "Unexpected Brave response shape" in error

    _TOKEN = "AQq94xNGtPKKawMQzAGdj9Tvqapofgjww_OC8rkbgLIr6K658A7FQZr2PKMqfBxi"

    async def test_cloaked_results_carry_braves_link_and_its_display(self):
        """Brave's /go/v1/ links carry no destination in the page (since 2026-11-22)."""
        session = self._session(recorded("brave_cloaked_page1.html"))
        results, error = await fetch_brave(session, QUERY, 1)
        assert error is None
        first = results[0]
        token = brave_mod.result_link_token(first.url)
        assert token is not None and first.url == f"https://search.brave.com/go/v1/{token}"
        assert first.display == "docs.python.org › 3 › library › asyncio.html"
        assert first.title == "asyncio — Asynchronous I/O — Python 3.15.3 documentation"

    def test_display_url_only_spells_out_a_plain_display(self):
        from src.fetchaller.search.brave import display_url

        assert display_url("docs.python.org › 3 › library › asyncio.html") == (
            "https://docs.python.org/3/library/asyncio.html"
        )
        # Brave's displays are not always URLs: an empty segment, an elision.
        assert display_url("docs.python.org › 3.11 › › library › asyncio.html") is None
        assert display_url("example.org › very › … › page") is None
        assert display_url("") is None

    def test_result_link_tokens_are_braves_own_forms_only(self):
        from src.fetchaller.search.brave import result_link_token

        base = f"https://search.brave.com/go/v1/{self._TOKEN}"
        for url in (base, base + "?r=1", base + "?confirm&r=2", base.replace("/go/v1/", "/go/v1#")):
            assert result_link_token(url) == self._TOKEN, url
        for url in (
            "https://search.brave.com/go/v1/short",
            "http://search.brave.com/go/v1/" + self._TOKEN,
            "https://evil.example/go/v1/" + self._TOKEN,
            base + "?r=1&next=https://evil.example",
            None,
        ):
            assert result_link_token(url) is None, url

    async def test_non_200_is_an_error(self):
        results, error = await fetch_brave(self._session("", status=429), "q", 1)
        assert results == [] and "HTTP 429" in error and "backoff" in error

    async def test_request_exception_is_an_error(self):
        session = MagicMock()
        session.get = AsyncMock(side_effect=RuntimeError("dns failure"))
        results, error = await fetch_brave(session, "q", 1)
        assert results == [] and "RuntimeError" in error and "dns failure" in error


class TestBraveRequestIdentity:
    async def test_requests_keep_the_browsers_own_accept_header(self, search_state):
        captured = json.loads(recorded("brave_link_302.json"))
        session = SimpleNamespace(
            get=AsyncMock(
                side_effect=[
                    answer(recorded("brave_cloaked_page1.html")),
                    answer(captured["body"], captured["status"], captured["headers"]),
                ]
            )
        )
        with patch.object(brave_mod.brave_search_limiter, "wait", AsyncMock()):
            rows, error = await fetch_brave(session, QUERY, 1)
            assert rows and error is None
            token = brave_mod.result_link_token(rows[0].url)
            assert (await brave_mod.resolve_result_link(session, token))[1] is None
        for call in session.get.await_args_list:
            assert "accept" not in {name.lower() for name in call.kwargs.get("headers") or {}}


class TestDedupKey:
    """Test URL dedup key generation."""

    def test_strips_fragment(self):
        """Fragment is stripped before normalization."""
        assert _dedup_key("https://example.com/page#section") == _dedup_key("https://example.com/page")

    def test_strips_tracking_params(self):
        """Tracking params are stripped."""
        assert _dedup_key("https://example.com/page?utm_source=google") == _dedup_key("https://example.com/page")

    def test_normalizes_www(self):
        """www prefix is normalized."""
        key1 = _dedup_key("https://www.example.com/page")
        key2 = _dedup_key("https://example.com/page")
        assert key1 == key2


@pytest.fixture
def google_state(monkeypatch):
    google._document_unavailable.clear()
    google._document_resting.clear()
    google._cursors.clear()
    monkeypatch.setattr(google, "_last_request", 0)
    monkeypatch.setattr(google, "_backoff_until", 0)
    monkeypatch.setattr(google, "_throttle_count", 0)
    monkeypatch.setattr(google, "_last_document", None)
    monkeypatch.setattr(google, "_MIN_INTERVAL", 0)
    monkeypatch.delenv("FETCHALLER_GOOGLE_DOCUMENT_IDS", raising=False)
    yield
    google._document_unavailable.clear()
    google._document_resting.clear()
    google._cursors.clear()


def captured_response(name="page1", status=200):
    """A Google capture with the status it was captured with (see tests/fixtures/google_docs/README.md)."""
    return answer((FIXTURES / "google_docs" / f"{name}.json").read_text(), status)


# The query Google answered with server_error.json (HTTP 500), and on two more documents right after.
FAILING_QUERY = "best hiking boots 2026"


class TestGoogleDocs:
    def test_real_pages_and_empty_response(self):
        first, cursor = google.parse_response(captured_response().text)
        second, next_cursor = google.parse_response(captured_response("page2").text)
        assert len(first) == len(second) == 10
        assert first[0].url == "https://docs.python.org/3/library/asyncio.html"
        assert "Asynchronous I/O" in first[0].title
        assert not {r.url for r in first} & {r.url for r in second}
        assert (cursor, next_cursor) == ("CAo=", "CBQ=")
        assert google.parse_response(captured_response("empty").text) == ([], None)
        assert google.parse_response(captured_response().text.split("\n", 1)[1])[0] == first

    @pytest.mark.parametrize(
        "body",
        [
            "<html>Sign in</html>",
            "{}",
            "[]",
            "[[]]",
            '[["wrong"]]',
            '[["documentsuggest.search.search_response",{}]]',
            '[["documentsuggest.search.search_response",null,42]]',
        ],
    )
    def test_protocol_errors_do_not_become_empty_results(self, body):
        with pytest.raises(ValueError):
            google.parse_response(body)

    @pytest.mark.parametrize(("page", "offset"), [(1, 0), (2, 10), (14, 130), (100, 990)])
    def test_cursor_varint_roundtrip(self, page, offset):
        data = base64.b64decode(google.page_cursor(page))
        assert data[0] == 8
        decoded = sum((byte & 127) << (7 * index) for index, byte in enumerate(data[1:]))
        assert decoded == offset
        assert all(byte & 128 for byte in data[1:-1])
        assert data[-1] < 128

    async def test_request_form_and_cached_server_cursor(self, google_state):
        query = 'Louvre musée & "art"'
        session = SimpleNamespace(
            post=AsyncMock(
                side_effect=[captured_response("louvre_page1"), captured_response("louvre_page2")]
                + [answer(status=404)] * google._REQUEST_BUDGET
            )
        )
        first = await google.search_google(session, query)
        assert len(first[0]) == 10 and first[1:] == (False, None)
        url = session.post.call_args.args[0]
        assert url.startswith("https://docs.google.com/document/d/") and url.endswith("/explore/search")
        form = session.post.call_args.kwargs["form"]
        assert json.loads(form["request"]) == [
            "documentsuggest.search.search_request",
            query,
            [10, "CAA="],
            ["en", "en"],
            1,
        ]
        # Page 2 is asked with the cursor page 1's answer carried.
        second = await google.search_google(session, query, page=2)
        assert len(second[0]) == 10 and second[2] is None
        assert json.loads(session.post.call_args.kwargs["form"]["request"])[2] == [10, "CAo="]
        # Every real answer carries the cursor the offset would build, so a cached cursor that differs is our
        # own state: it wins over the offset. (Page 3 is only asked, so its answer is a bare status.)
        google._cursors[(query, "en", 10, 3)] = ("server-cursor", google.time.monotonic())
        await google.search_google(session, query, page=3)
        asked = [json.loads(call.kwargs["form"]["request"])[2] for call in session.post.call_args_list[2:]]
        assert asked and all(cursor == [10, "server-cursor"] for cursor in asked)

    async def test_random_selection_avoids_consecutive_reuse(self, google_state):
        session = SimpleNamespace(post=AsyncMock(return_value=captured_response()))
        with patch.object(google.random, "shuffle", wraps=google.random.shuffle) as shuffle:
            for _ in range(5):
                await google.search_google(session, QUERY)
        urls = [call.args[0] for call in session.post.call_args_list]
        assert all(a != b for a, b in zip(urls, urls[1:]))
        assert shuffle.call_count == 5

    @pytest.mark.parametrize("status", [401, 403, 404, 302])
    async def test_failed_document_is_skipped_and_warned(self, google_state, capsys, status):
        session = SimpleNamespace(
            post=AsyncMock(
                side_effect=[
                    answer(status=status, headers={"location": "https://accounts.google.com/signin?secret=ignored"}),
                    captured_response("page2"),
                    captured_response("banff"),
                ]
            )
        )
        result = await google.search_google(session, QUERY, page=2)
        assert len(result[0]) == 10 and result[2] is None
        calls = session.post.call_args_list
        assert len(calls) == 2 and calls[0].args[0] != calls[1].args[0]
        assert calls[0].kwargs["form"] == calls[1].kwargs["form"]
        failed = calls[0].args[0].split("/d/")[1].split("/")[0]
        await google.search_google(session, "Banff National Park")
        assert failed not in session.post.call_args.args[0]
        log = capsys.readouterr().err
        assert "WARNING" in log and "cooling down and skipping" in log
        assert "secret=ignored" not in log

    async def test_all_documents_unavailable_is_bounded(self, google_state, monkeypatch):
        # A pool exactly as large as the request budget, so one search cools every ID down.
        three = [f"{'a' * 40}{n}" for n in range(3)]
        monkeypatch.setenv("FETCHALLER_GOOGLE_DOCUMENT_IDS", json.dumps(three))
        session = SimpleNamespace(post=AsyncMock(return_value=answer(status=403)))
        result = await google.search_google(session, "query")
        assert result[2] == "Google document unavailable (HTTP 403)"
        assert session.post.await_count == 3
        result = await google.search_google(session, "query")
        assert "cooldown" in result[2] and session.post.await_count == 3

    async def test_429_honors_global_backoff_without_rotating(self, google_state):
        session = SimpleNamespace(post=AsyncMock(return_value=answer(status=429, headers={"retry-after": "600"})))
        first = await google.search_google(session, "query")
        second = await google.search_google(session, "different query")
        assert first[1] and "600s" in first[2]
        assert second[1] and "backoff" in second[2]
        assert session.post.await_count == 1

    async def test_timeout_retries_once_same_document(self, google_state):
        session = SimpleNamespace(post=AsyncMock(side_effect=[TimeoutError("deadline"), captured_response()]))
        result = await google.search_google(session, QUERY)
        assert len(result[0]) == 10 and result[2] is None
        assert session.post.call_args_list[0] == session.post.call_args_list[1]

    @pytest.mark.parametrize("status", [500, 503])
    async def test_server_errors_retry_on_other_documents(self, google_state, status, virtual_clock):
        # Google answers ["er",...,500,...,13] to 20-30% of requests, whatever
        # the document or query; the same request usually passes next time.
        session = SimpleNamespace(
            post=AsyncMock(side_effect=[answer(status=status), answer(status=status), captured_response()])
        )
        result = await google.search_google(session, QUERY)
        assert len(result[0]) == 10 and result[2] is None
        calls = session.post.call_args_list
        assert len({call.args[0] for call in calls}) == 3
        assert calls[0].kwargs["form"] == calls[1].kwargs["form"] == calls[2].kwargs["form"]
        failed = calls[0].args[0].split("/d/")[1].split("/")[0]
        assert google._document_resting[failed] > google.time.monotonic()

    async def test_server_errors_are_bounded_by_the_request_budget(self, google_state):
        session = SimpleNamespace(post=AsyncMock(return_value=captured_response("server_error", status=500)))
        result = await google.search_google(session, FAILING_QUERY)
        assert result[2] == "Google HTTP 500"
        assert session.post.await_count == 5

    async def test_timeout_then_server_error_uses_the_whole_budget(self, google_state):
        session = SimpleNamespace(
            post=AsyncMock(side_effect=[TimeoutError("deadline"), answer(status=500), captured_response()])
        )
        result = await google.search_google(session, QUERY)
        assert len(result[0]) == 10 and result[2] is None
        assert session.post.await_count == 3

    async def test_transport_failure_is_retried_only_once(self, google_state):
        session = SimpleNamespace(
            post=AsyncMock(side_effect=[answer(status=500), TimeoutError("deadline"), TimeoutError("deadline")])
        )
        result = await google.search_google(session, "query")
        assert result[2] == "Google request failed (TimeoutError)"
        assert session.post.await_count == 3
        session = SimpleNamespace(post=AsyncMock(side_effect=[TimeoutError("deadline")] * 3))
        await google.search_google(session, "other query")
        assert session.post.await_count == 2

    @pytest.mark.parametrize(("answer_takes", "posts"), [(40.0, 1), (30.0, 2)])
    async def test_no_retry_starts_past_the_search_deadline(self, google_state, monkeypatch, answer_takes, posts):
        clock = [1000.0]
        monkeypatch.setattr(google.time, "monotonic", lambda: clock[0])

        async def slow_500(*args, **kwargs):
            clock[0] += answer_takes
            return captured_response("server_error", status=500)

        session = SimpleNamespace(post=AsyncMock(side_effect=slow_500))
        result = await google.search_google(session, FAILING_QUERY)
        assert result[2] == "Google HTTP 500"
        assert session.post.await_count == posts

    @pytest.mark.parametrize(("queued", "posts"), [(36.0, 0), (34.0, 1)])
    async def test_time_queued_for_the_lock_counts_against_the_deadline(
        self, google_state, monkeypatch, queued, posts
    ):
        clock = [1000.0]
        monkeypatch.setattr(google.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(google, "_lock", asyncio.Lock())
        session = SimpleNamespace(post=AsyncMock(return_value=captured_response()))
        await google._lock.acquire()
        search = asyncio.create_task(google.search_google(session, QUERY))
        await asyncio.sleep(0)
        clock[0] += queued  # Another search held the lock this long.
        google._lock.release()
        result = await search
        assert session.post.await_count == posts
        if not posts:
            assert result[2] == "Google queue: no time left for a request"

    async def test_protocol_failure_does_not_rotate(self, google_state):
        session = SimpleNamespace(post=AsyncMock(return_value=answer("<html>Sign in</html>")))
        result = await google.search_google(session, "query")
        assert "Unexpected Google response" in result[2]
        assert session.post.await_count == 1

    async def test_an_answer_there_was_no_time_to_read_is_not_called_unexpected(self, google_state, monkeypatch):
        """2026-12-26: on a busy computer the parser ran out of time and the search blamed Google's answer."""
        monkeypatch.setattr(google, "run_isolated", AsyncMock(side_effect=IsolatedTimeoutError("timed out")))
        session = SimpleNamespace(post=AsyncMock(return_value=captured_response()))
        assert await google.search_google(session, QUERY) == ([], False, "Google response parsing timed out after 10s")

    async def test_valid_empty_stops_and_ends_pagination(self, google_state):
        # Google's own answer (no next cursor) wins over the offset page 2 would synthesize.
        session = SimpleNamespace(post=AsyncMock(return_value=captured_response("empty")))
        assert await google.search_google(session, "site:example.invalid wafer-search") == ([], False, None)
        assert await google.search_google(session, "site:example.invalid wafer-search", 2) == ([], False, None)
        assert session.post.await_count == 1

    async def test_configurable_pool_and_invalid_configuration(self, google_state, monkeypatch):
        ids = google.document_ids()
        monkeypatch.setenv("FETCHALLER_GOOGLE_DOCUMENT_IDS", json.dumps([ids[0], ids[0]]))
        assert google.document_ids() == (ids[0],)
        session = SimpleNamespace(post=AsyncMock(return_value=captured_response()))
        for value in ("[]", '["../../sorry"]', "{}", "not-json"):
            monkeypatch.setenv("FETCHALLER_GOOGLE_DOCUMENT_IDS", value)
            result = await google.search_google(session, QUERY)
            assert "configuration" in result[2]
        session.post.assert_not_called()


@pytest.fixture
def search_state():
    _cache.clear()
    search_mod._shown.clear()
    search_mod._sessions.clear()
    search_mod._session_solvers.clear()
    yield
    _cache.clear()
    search_mod._sessions.clear()
    search_mod._session_solvers.clear()


def google_rows(name="page1"):
    return google.parse_response(captured_response(name).text)[0]


def brave_rows(name="brave_page1.html"):
    return brave_extract((FIXTURES / name).read_text())


class TestUnifiedSearch:
    async def test_google_is_default_and_source_is_explicit(self, search_state):
        with patch.object(search_mod, "_run_engine", AsyncMock(return_value=(google_rows(), None))) as run:
            result = await search(QUERY)
        run.assert_awaited_once_with("google", QUERY, 1)
        assert "requested: google" in result["content"] and "[google]" in result["content"]
        assert "[ddg]" not in result["content"]

    @pytest.mark.parametrize("provider", ["ddg", "brave"])
    async def test_explicit_other_provider_does_not_fall_back(self, search_state, provider):
        with patch.object(search_mod, "_run_engine", AsyncMock(return_value=([], "HTTP 503"))) as run:
            result = await search("query", provider=provider)
        run.assert_awaited_once_with(provider, "query", 1)
        assert "Search FAILED" in result["error"] and f"{provider}: HTTP 503" in result["error"]

    async def test_google_failure_uses_ddg_and_discloses_fallback(self, search_state):
        rows = ddg_extract(recorded("ddg_page1.html"))
        with patch.object(search_mod, "_run_engine", AsyncMock(side_effect=[([], "HTTP 403"), (rows, None)])) as run:
            result = await search(QUERY)
        assert [c.args[0] for c in run.await_args_list] == ["google", "ddg"]
        assert "automatic fallback to ddg" in result["content"]
        assert "[ddg]" in result["content"] and "[google]" not in result["content"]
        assert "google: HTTP 403" in result["content"]
        assert not _cache  # Retrying can recover Google; degraded results are not cached.

    async def test_brave_fallback_when_google_and_ddg_fail(self, search_state):
        with patch.object(
            search_mod, "_run_engine", AsyncMock(side_effect=[([], "HTTP 429"), ([], "HTTP 503"), (brave_rows(), None)])
        ) as run:
            result = await search(QUERY)
        assert [c.args[0] for c in run.await_args_list] == ["google", "ddg", "brave"]
        assert "automatic fallback to brave" in result["content"] and "[brave]" in result["content"]

    async def test_ddgs_repeated_no_results_moves_the_fallback_on_to_brave(self, search_state):
        with patch.object(
            search_mod,
            "_run_engine",
            AsyncMock(side_effect=[([], "HTTP 429"), ([], NO_RESULTS_TWICE), (brave_rows(), None)]),
        ) as run:
            result = await search(QUERY)
        assert [c.args[0] for c in run.await_args_list] == ["google", "ddg", "brave"]
        text = result["content"]
        assert "[brave]" in text and "No results found." not in text.split("Provider failures:")[0]
        assert 'ddg: DuckDuckGo answered "No results found" twice' in text

    async def test_explicit_ddg_with_repeated_no_results_is_a_failure(self, search_state):
        with patch.object(search_mod, "_run_engine", AsyncMock(return_value=([], NO_RESULTS_TWICE))):
            result = await search("rust borrow checker explained", provider="ddg")
        assert "Search FAILED" in result["error"]
        assert "not reported as an empty result" in result["error"]

    async def test_deep_page_fallback_skips_ddg(self, search_state):
        with patch.object(
            search_mod, "_run_engine", AsyncMock(side_effect=[([], "unavailable"), ([], "HTTP 503")])
        ) as run:
            result = await search("query", page=11)
        assert [c.args[0] for c in run.await_args_list] == ["google", "brave"]
        assert "skipped page 11" in result["error"] and "brave: HTTP 503" in result["error"]

    async def test_honest_google_zero_does_not_trigger_fallback(self, search_state):
        with patch.object(search_mod, "_run_engine", AsyncMock(return_value=([], None))) as run:
            result = await search("site:example.invalid wafer-search")
        assert run.await_count == 1
        assert "No results found." in result["content"] and "fallback" not in result["content"]

    async def test_all_merges_deduplicates_and_preserves_sources(self, search_state):
        # The three engines' real answers to the same query. DDG repeats three of
        # Google's URLs; Brave's cloaked links repeat four of theirs by display.
        rows = {
            "google": google_rows(),
            "ddg": ddg_extract(recorded("ddg_page1.html")),
            "brave": brave_rows("search/brave_cloaked_page1.html"),
        }

        async def engine(name, query, page):
            return rows[name], None

        with patch.object(search_mod, "_run_engine", engine):
            result = await search(QUERY, provider="all")
        text = result["content"]
        assert "google: 10 | ddg: 10 | brave: 19 | 32 total" in text
        assert text.count("[google]") == 10 and text.count("[ddg]") == 7 and text.count("[brave]") == 15
        # Brave's first result is Google's first (docs.python.org › 3 › library › asyncio.html).
        assert rows["brave"][0].url not in text

    async def test_all_failures_are_error_not_empty(self, search_state):
        with patch.object(search_mod, "_run_engine", AsyncMock(side_effect=RuntimeError("broken"))):
            result = await search("query", provider="all")
        assert "Search FAILED" in result["error"]
        assert "No results found." not in result["error"]
        assert all(f"{name}: RuntimeError: broken" in result["error"] for name in search_mod.PROVIDERS)

    async def test_later_page_drops_what_an_earlier_page_showed(self, search_state):
        # Google's page 2 of this query repeated a page-1 result (2026-12-10).
        query = 'Louvre musée & "art"'
        page_one, page_two = google_rows("louvre_page1"), google_rows("louvre_page2")
        repeated = "https://www.youtube.com/watch?v=XADOdP1q1M0"
        assert repeated in [r.url for r in page_one] and repeated in [r.url for r in page_two]
        with patch.object(search_mod, "_run_engine", AsyncMock(side_effect=[(page_one, None), (page_two, None)])):
            await search(query)
            second = await search(query, page=2)
        assert "google: dropped 1 result an earlier page already showed." in second["content"]
        assert repeated not in second["content"] and page_two[1].url in second["content"]
        assert "google: 9 | 9 total" in second["content"]

    async def test_page_asked_cold_is_left_as_sent(self, search_state):
        # The same page 2, with no page 1 shown first: its repeat stays.
        with patch.object(search_mod, "_run_engine", AsyncMock(return_value=(google_rows("louvre_page2"), None))):
            result = await search('Louvre musée & "art"', page=2)
        assert "dropped" not in result["content"] and "| 10 total" in result["content"]

    async def test_cache_separates_providers_pages_and_retains_source(self, search_state):
        answers = {("google", 1): google_rows(), ("brave", 1): brave_rows(), ("google", 2): google_rows("page2")}

        async def engine(name, query, page):
            return answers[(name, page)], None

        with patch.object(search_mod, "_run_engine", AsyncMock(side_effect=engine)) as run:
            first = await search(QUERY)
            assert await search(QUERY) == first
            await search(QUERY, provider="brave")
            await search(QUERY, page=2)
        assert run.await_count == 3
        assert "[google]" in first["content"]

    @pytest.mark.parametrize(
        ("query", "page", "provider"),
        [
            ("", 1, "google"),
            ("x" * 513, 1, "google"),
            ("x", True, "google"),
            ("x", 101, "google"),
            ("x", 1, []),
            ("x", 1, "unknown"),
            ("x", 11, "ddg"),
        ],
    )
    async def test_invalid_input_never_calls_providers(self, search_state, query, page, provider):
        with patch.object(search_mod, "_run_engine", AsyncMock()) as run:
            assert "error" in await search(query, page=page, provider=provider)
        run.assert_not_called()

    async def test_provider_timeout_does_not_wait_for_cancellation_resistant_task(self, search_state, virtual_clock):
        stopped = asyncio.Event()
        started = asyncio.Event()

        async def resistant(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await stopped.wait()
            return [], False, None

        timeout = search_mod._GOOGLE_TIMEOUT
        with patch.object(search_mod, "search_google", resistant):
            try:
                began = time.monotonic()
                result = await asyncio.wait_for(search_mod._run_engine("google", "query", 1), timeout + 10)
                assert result[1] == f"timed out after {timeout:g}s"
                assert time.monotonic() - began == pytest.approx(timeout)
                assert started.is_set()
            finally:
                stopped.set()
                await asyncio.sleep(0)

    async def test_outer_cancellation_reaches_all_providers(self, search_state):
        started = set()
        cancelled = set()

        async def engine(name, *args):
            started.add(name)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.add(name)
                raise

        with patch.object(search_mod, "_run_engine", engine):
            task = asyncio.create_task(search("query", provider="all"))
            for _ in range(10):
                await asyncio.sleep(0)
                if len(started) == 3:
                    break
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
        assert cancelled == set(search_mod.PROVIDERS)

    async def test_google_session_uses_plain_transport_without_redirects(self, search_state):
        with patch("wafer.AsyncSession", return_value=object()) as factory:
            first = await search_mod._get_session("google")
            assert await search_mod._get_session("google") is first
        assert factory.call_args.kwargs["follow_redirects"] is False
        assert "profile" not in factory.call_args.kwargs
        assert "cache_dir" not in factory.call_args.kwargs

    def test_output_is_bounded_at_complete_result_boundary(self):
        output = _format_results(google_rows() * 1000)
        assert len(output) <= _MAX_RESULTS_OUTPUT_CHARS
        assert "trailing search results" in output


async def test_google_document_retries_share_global_pacing(google_state, monkeypatch):
    clock = [1000.0]
    sent = []
    answers = [answer(status=403), captured_response(), captured_response("banff")]

    async def sleep(seconds):
        clock[0] += seconds

    async def post(*args, **kwargs):
        sent.append(clock[0])
        return answers[len(sent) - 1]

    monkeypatch.setattr(google.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(google.asyncio, "sleep", sleep)
    monkeypatch.setattr(google, "_MIN_INTERVAL", 6.0)
    session = SimpleNamespace(post=post)
    assert (await google.search_google(session, QUERY))[2] is None
    assert (await google.search_google(session, "Banff National Park"))[2] is None
    assert sent == [1000.0, 1006.0, 1012.0]


async def test_google_document_recovers_after_cooldown(google_state, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(google.time, "monotonic", lambda: clock[0])
    only = google.document_ids()[0]
    monkeypatch.setenv("FETCHALLER_GOOGLE_DOCUMENT_IDS", json.dumps([only]))
    session = SimpleNamespace(post=AsyncMock(side_effect=[answer(status=404), captured_response()]))
    assert "HTTP 404" in (await google.search_google(session, QUERY))[2]
    assert "cooldown" in (await google.search_google(session, QUERY))[2]
    clock[0] += 901
    results, throttled, error = await google.search_google(session, QUERY)
    assert len(results) == 10 and not throttled and error is None
    assert session.post.await_count == 2


async def test_server_error_rest_prefers_other_documents_but_never_locks_google_out(google_state, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(google.time, "monotonic", lambda: clock[0])
    rested, other = google.document_ids()[:2]
    monkeypatch.setenv("FETCHALLER_GOOGLE_DOCUMENT_IDS", json.dumps([rested, other]))
    google._document_resting[rested] = clock[0] + 60
    session = SimpleNamespace(post=AsyncMock(side_effect=[captured_response(), captured_response("banff")]))
    assert (await google.search_google(session, QUERY))[2] is None
    assert other in session.post.call_args.args[0]
    # With the only document resting, Google is still asked, on that document.
    monkeypatch.setenv("FETCHALLER_GOOGLE_DOCUMENT_IDS", json.dumps([rested]))
    results, _, error = await google.search_google(session, "Banff National Park")
    assert len(results) == 10 and error is None
    assert rested in session.post.call_args.args[0] and rested not in google._document_resting


async def test_google_global_backoff_honors_http_date(google_state, monkeypatch):
    from email.utils import formatdate

    monkeypatch.setattr(google.time, "time", lambda: 1_000_000.0)
    session = SimpleNamespace(
        post=AsyncMock(return_value=answer(status=429, headers={"retry-after": formatdate(1_000_600, usegmt=True)}))
    )
    assert "600s" in (await google.search_google(session, "query"))[2]
    for value in ("not-a-date", "NaN", "inf"):
        assert google._retry_after(value) == 0


async def test_google_cursor_expiry_uses_stateless_offset(google_state, monkeypatch):
    google._cursors[(QUERY, "en", 10, 2)] = ("expired-server-cursor", google.time.monotonic() - 301)
    session = SimpleNamespace(post=AsyncMock(return_value=captured_response("page2")))
    await google.search_google(session, QUERY, 2)
    assert json.loads(session.post.call_args.kwargs["form"]["request"])[2] == [10, "CAo="]


async def test_all_keeps_successful_results_and_visible_provider_failure(search_state):
    rows = google_rows()

    async def engine(name, *args):
        return (rows, None) if name == "google" else ([], "HTTP 429")

    with patch.object(search_mod, "_run_engine", engine):
        result = await search(QUERY, provider="all")
    assert "[google]" in result["content"] and "ddg: HTTP 429" in result["content"]
    assert "brave: HTTP 429" in result["content"] and not _cache


async def test_provider_child_cancellation_is_failure_not_outer_cancellation(search_state):
    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError

    with patch.object(search_mod, "fetch_brave", cancelled):
        result = await search("query", provider="brave")
    assert "Provider task was cancelled" in result["error"]


async def test_search_logs_redact_query_and_provider_exception(search_state, capsys):
    with patch.object(search_mod, "_run_engine", AsyncMock(return_value=(google_rows(), None))):
        await search(QUERY)
    assert QUERY not in capsys.readouterr().err
    diagnostic = search_mod._safe_error(RuntimeError("token=abc123\n" + "x" * 1000))
    assert "abc123" not in diagnostic and "\n" not in diagnostic and len(diagnostic) < 250


def test_google_general_web_and_unicode_captures():
    banff, _ = google.parse_response(captured_response("banff").text)
    french, _ = google.parse_response(captured_response("french").text)
    assert banff[0].url == "https://parks.canada.ca/pn-np/ab/banff"
    assert banff[0].title == "Banff National Park - Parks Canada"
    assert french[0].title == "Musée du Louvre | Ministère de la Culture"
    assert french[0].url.startswith("https://www.culture.gouv.fr/")
    assert all(not row.url.startswith("https://docs.google.com/document/") for row in banff + french)


def test_real_brave_pages_have_disjoint_organic_results():
    first = brave_extract((FIXTURES / "brave_page1.html").read_text())
    second = brave_extract((FIXTURES / "brave_page2.html").read_text())
    assert len(first) == len(second) == 20
    assert not {r.url for r in first} & {r.url for r in second}
    assert any("docs.python.org" in r.url for r in first)


@pytest.mark.parametrize("provider", ["brave", "ddg"])
async def test_paced_http_transport_does_not_retry_or_bunch_requests(provider, search_state, monkeypatch, virtual_clock):
    """A 503 (status only), then a real captured page, through the actual wafer client and its shipped session."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    module = brave_mod if provider == "brave" else ddg_mod
    function = fetch_brave if provider == "brave" else ddg_search
    page = recorded("brave_cloaked_page1.html" if provider == "brave" else "ddg_page1.html").encode()
    arrivals = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            arrivals.append(time.monotonic())  # virtual seconds
            body = b"" if len(arrivals) == 1 else page
            self.send_response(503 if len(arrivals) == 1 else 200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    setattr(Handler, "do_GET" if provider == "brave" else "do_POST", Handler._answer)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(module, "_ENDPOINT", f"http://127.0.0.1:{server.server_port}/search")
    monkeypatch.setattr(module, f"{provider}_search_limiter", DomainRateLimiter(6.0, jitter=(0.3, 0.3)))
    try:
        # The shipped session: no wafer retries or rotations, wafer's own six-second limiter.
        session = await search_mod._get_session(provider)
        rows, error = await function(session, QUERY)
        assert rows == [] and error == "HTTP 503"
        assert len(arrivals) == 1  # A hidden retry would already have returned 200.
        rows, error = await function(session, QUERY)
        assert error is None and len(rows) == (19 if provider == "brave" else 10)
        assert len(arrivals) == 2 and arrivals[1] - arrivals[0] >= 6.0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)


@pytest.fixture
def provider_clock(monkeypatch):
    clock = [1000.0]
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        clock[0] += seconds
        await real_sleep(0)

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(asyncio, "sleep", sleep)
    return clock, real_sleep


async def test_brave_modes_share_one_serial_paced_gate(search_state, provider_clock, monkeypatch):
    clock, yield_once = provider_clock
    starts = []
    active = False
    response = answer((FIXTURES / "brave_page1.html").read_text())

    async def get(*_args, **_kwargs):
        nonlocal active
        assert not active
        active = True
        starts.append(clock[0])
        await yield_once(0)
        clock[0] += 2.0
        active = False
        return response

    session = SimpleNamespace(get=get)
    monkeypatch.setattr(brave_mod, "brave_search_limiter", DomainRateLimiter(6.0, jitter=(0.3, 0.3)))
    with (
        patch.object(search_mod, "_get_session", AsyncMock(return_value=session)),
        patch.object(search_mod, "search_google", AsyncMock(return_value=([], False, "unavailable"))),
        patch.object(search_mod, "search_ddg", AsyncMock(return_value=([], "unavailable"))),
    ):
        results = await asyncio.gather(*(search(QUERY, provider=name) for name in ("brave", "google", "all")))
    assert all("[brave]" in result["content"] for result in results)
    assert len(starts) == 3 and all(b - a >= 6.3 - 1e-8 for a, b in zip(starts, starts[1:]))


@pytest.mark.parametrize(
    ("provider", "status", "delay"),
    [("brave", 429, 60), ("brave", 403, 300), ("ddg", 429, 60), ("ddg", 403, 300), ("ddg", 202, 300)],
)
async def test_block_response_stops_queued_queries_and_recovers(provider, status, delay, provider_clock):
    clock, yield_once = provider_clock
    calls = []
    module = brave_mod if provider == "brave" else ddg_mod
    page = (FIXTURES / "brave_page1.html").read_text() if provider == "brave" else recorded("ddg_page1.html")

    async def send(*_args, **_kwargs):
        calls.append(clock[0])
        await yield_once(0)
        return answer(status=status) if len(calls) == 1 else answer(page)

    session = SimpleNamespace(**{"get" if provider == "brave" else "post": send})
    function = fetch_brave if provider == "brave" else ddg_search
    results = await asyncio.gather(function(session, "first query"), function(session, "second query"))
    assert len(calls) == 1
    assert f"HTTP {status}" in results[0][1] and "backoff" in results[1][1]
    clock[0] += delay + 1
    rows, error = await function(session, QUERY)
    assert error is None and len(rows) >= 10 and len(calls) == 2
    assert module._backoff_until < clock[0]


@pytest.mark.parametrize("provider", ["brave", "ddg"])
async def test_provider_retry_after_extends_cooldown(provider, provider_clock):
    clock, _ = provider_clock
    function = fetch_brave if provider == "brave" else ddg_search
    send = AsyncMock(return_value=answer(status=429, headers={"retry-after": "600"}))
    session = SimpleNamespace(**{"get" if provider == "brave" else "post": send})
    assert "600s" in (await function(session, "query"))[1]
    clock[0] += 301
    assert "backoff" in (await function(session, "another query"))[1]
    assert send.await_count == 1


def _link_response(status, location=None):
    response = MagicMock()
    response.status_code = status
    response.challenge_type = None
    response.headers = {"location": location} if location else {}
    return response


_LINK_TOKEN = "AQq94xNGtPKKawMQzAGdj9Tvqapofgjww_OC8rkbgLIr6K658A7FQZr2PKMqfBxi"


async def test_resolve_result_link_returns_braves_captured_redirect(search_state):
    # The first result of brave_cloaked_page1.html, opened in the session that searched (2026-12-10).
    token = brave_mod.result_link_token(brave_rows("search/brave_cloaked_page1.html")[0].url)
    captured = json.loads(recorded("brave_link_302.json"))
    session = SimpleNamespace(
        get=AsyncMock(return_value=answer(captured["body"], captured["status"], captured["headers"]))
    )
    with patch.object(brave_mod.brave_search_limiter, "wait", AsyncMock()):
        assert await brave_mod.resolve_result_link(session, token) == (
            "https://docs.python.org/3/library/asyncio.html", None
        )
    # Brave's conventional redirect, asked of the session that searched.
    assert session.get.await_args.args[0] == f"https://search.brave.com/go/v1/{token}?r=1"


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (_link_response(200), (None, brave_mod.LINK_UNRESOLVED_ERROR)),
        (_link_response(302, "https://search.brave.com/go/v1/other"), (None, "Brave redirected this result link somewhere it cannot be followed")),
        (_link_response(302, "javascript:alert(1)"), (None, "Brave redirected this result link somewhere it cannot be followed")),
        (_link_response(302, "https://ok.example/\x00x"), (None, "Brave redirected this result link somewhere it cannot be followed")),
        (_link_response(500), (None, "HTTP 500")),
    ],
)
async def test_resolve_result_link_reads_only_braves_redirect(search_state, response, expected):
    session = SimpleNamespace(get=AsyncMock(return_value=response))
    with patch.object(brave_mod.brave_search_limiter, "wait", AsyncMock()):
        assert await brave_mod.resolve_result_link(session, _LINK_TOKEN) == expected
    url = session.get.await_args.args[0]
    assert url == f"https://search.brave.com/go/v1/{_LINK_TOKEN}?r=1"


async def test_resolve_result_link_shares_braves_backoff(search_state, monkeypatch):
    monkeypatch.setattr(brave_mod, "_backoff_until", 0.0)
    session = SimpleNamespace(get=AsyncMock(return_value=_link_response(429)))
    with patch.object(brave_mod.brave_search_limiter, "wait", AsyncMock()):
        destination, error = await brave_mod.resolve_result_link(session, _LINK_TOKEN)
        assert destination is None and "backoff" in error
        # The next link, or search, waits out the same backoff without a request.
        assert "backoff" in (await brave_mod.resolve_result_link(session, _LINK_TOKEN))[1]
    assert session.get.await_count == 1
    monkeypatch.setattr(brave_mod, "_backoff_until", 0.0)


async def test_resolve_result_link_keeps_the_gate_through_cancellation(search_state, monkeypatch):
    monkeypatch.setattr(brave_mod, "_backoff_until", 0.0)
    release = asyncio.Event()

    async def slow_get(*_args, **_kwargs):
        await release.wait()
        return _link_response(429)

    session = SimpleNamespace(get=slow_get)
    with patch.object(brave_mod.brave_search_limiter, "wait", AsyncMock()):
        task = asyncio.create_task(brave_mod.resolve_result_link(session, _LINK_TOKEN))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        # The gate is still held while the in-flight request finishes.
        assert brave_mod._request_lock.locked()
        release.set()
        try:
            await task
        except asyncio.CancelledError:
            pass
    # The cooldown the cancelled request earned was recorded.
    assert brave_mod._backoff_until > 0.0
    assert not brave_mod._request_lock.locked()
    monkeypatch.setattr(brave_mod, "_backoff_until", 0.0)


async def test_brave_session_never_follows_redirects(search_state):
    with patch("wafer.AsyncSession") as factory:
        await search_mod._get_session("brave")
    assert factory.call_args.kwargs["follow_redirects"] is False


def test_brave_display_is_rendered_and_explained_once(search_state):
    from src.fetchaller.search import _render
    from src.fetchaller.search.models import SearchResult

    link = f"https://search.brave.com/go/v1/{_LINK_TOKEN}"
    outcome = _render(
        "asyncio",
        1,
        "brave",
        {"brave": ([SearchResult("asyncio docs", link, "About", display="docs.python.org › 3 › library › asyncio.html")], None)},
    )
    content = outcome["content"]
    assert link in content
    assert "Brave shows: docs.python.org › 3 › library › asyncio.html" in content
    assert content.count("Brave hides its result URLs") == 1


def test_all_drops_a_brave_result_another_engine_returned(search_state):
    from src.fetchaller.search import _render
    from src.fetchaller.search.models import SearchResult

    real = SearchResult("asyncio docs", "https://docs.python.org/3/library/asyncio.html", "Google's")
    cloaked = SearchResult(
        "asyncio docs",
        f"https://search.brave.com/go/v1/{_LINK_TOKEN}",
        "DUPLICATE-SNIPPET",
        display="docs.python.org › 3 › library › asyncio.html",
    )
    other = SearchResult(
        "Real Python",
        f"https://search.brave.com/go/v1/{_LINK_TOKEN}x",
        "Brave only",
        display="realpython.com › async-io-python",
    )
    content = _render(
        "asyncio",
        1,
        "all",
        {"google": ([real], None), "ddg": ([], None), "brave": ([cloaked, other], None)},
    )["content"]
    assert "https://docs.python.org/3/library/asyncio.html" in content
    assert "Google's" in content and "DUPLICATE-SNIPPET" not in content
    assert "Brave only" in content and "Brave shows: realpython.com › async-io-python" in content


async def test_brave_sessions_reuse_only_the_same_guarded_solver(search_state):
    from wafer.browser import BrowserSolver

    # Real wafer sessions: constructing solvers does not launch a browser.
    with BrowserSolver(solve_timeout=120) as first, BrowserSolver(solve_timeout=120) as second:
        plain = await search_mod._get_session("brave")
        guarded = await search_mod._get_session("brave", browser_solver=first)
        assert guarded is not plain
        assert guarded._browser_solver is first
        assert await search_mod._get_session("brave", browser_solver=first) is guarded
        other = await search_mod._get_session("brave", browser_solver=second)
        assert other is not guarded and other._browser_solver is second
        plain_again = await search_mod._get_session("brave")
        assert plain_again is not other and plain_again._browser_solver is None
        # Sharing the server solver must not attach it to Google's JSON API or DDG.
        for provider in ("google", "ddg"):
            session = await search_mod._get_session(provider, browser_solver=first)
            assert session._browser_solver is None
        await search_mod.close_session()
        assert not search_mod._sessions and not search_mod._session_solvers
        assert not first._executor_closed and not second._executor_closed


@pytest.mark.parametrize("provider", ["brave", "all", "google"])
async def test_guarded_solver_reaches_brave_in_direct_all_and_fallback(search_state, provider):
    from wafer.browser import BrowserSolver

    rows = brave_rows()
    with BrowserSolver(solve_timeout=120) as solver:
        with (
            patch.object(search_mod, "fetch_brave", AsyncMock(return_value=(rows, None))) as brave,
            patch.object(search_mod, "search_google", AsyncMock(return_value=([], False, "unavailable"))),
            patch.object(search_mod, "search_ddg", AsyncMock(return_value=([], "unavailable"))),
        ):
            result = await search(QUERY, provider=provider, browser_solver=solver)
        assert "[brave]" in result["content"] and "brave: 20" in result["content"]
        assert brave.await_args.args[0]._browser_solver is solver
        assert _cache == {} or provider == "brave"
        assert all(
            session._browser_solver is None
            for name, session in search_mod._sessions.items()
            if name != "brave"
        )


async def test_brave_recovery_has_its_own_budget_and_bounded_body(search_state, virtual_clock):
    captured = answer((FIXTURES / "brave_page1.html").read_text())

    async def get(*_args, **kwargs):
        # A solve must outlive the ordinary engine deadline while retaining its
        # transport deadline and body cap, without an extra application retry.
        assert kwargs["timeout"] == 150
        assert kwargs["max_response_size"] == brave_mod._MAX_SEARCH_HTML_CHARS
        await asyncio.sleep(search_mod._ENGINE_TIMEOUT + 60)
        return captured

    session = SimpleNamespace(get=AsyncMock(side_effect=get))
    with patch.object(search_mod, "_get_session", AsyncMock(return_value=session)):
        result = await search(QUERY, provider="brave")
    assert "brave: 20" in result["content"]
    assert session.get.await_count == 1


# brave_captcha_429.html is Brave's PoW CAPTCHA, its answer to page 2 of QUERY (see brave_search.md).
_GATES = [(200, 300, None), (429, 60, "brave_captcha_429.html"), (403, 300, None)]


@pytest.mark.parametrize(("status", "delay", "capture"), _GATES)
async def test_identified_brave_gate_is_an_error_and_holds_queued_modes(search_state, status, delay, capture):
    text = (FIXTURES / capture).read_text() if capture else ""
    session = SimpleNamespace(get=AsyncMock(return_value=answer(text, status, challenge_type="brave")))
    with (
        patch.object(search_mod, "_get_session", AsyncMock(return_value=session)),
        patch.object(search_mod, "search_google", AsyncMock(return_value=([], False, "unavailable"))),
        patch.object(search_mod, "search_ddg", AsyncMock(return_value=([], "unavailable"))),
        patch.object(brave_mod, "run_isolated", AsyncMock()) as parse,
    ):
        results = await asyncio.gather(
            *(search(QUERY, page=2, provider=name) for name in ("brave", "all", "google"))
        )
    assert all("error" in result for result in results)
    assert "unresolved Brave challenge" in results[0]["error"]
    assert f"({delay:.0f}s)" in results[0]["error"]
    assert "backoff" in results[1]["error"] and "backoff" in results[2]["error"]
    assert session.get.await_count == 1
    parse.assert_not_called()
    assert not _cache


@pytest.mark.parametrize(
    ("status", "capture"), [(200, "brave_page2.html"), (429, "brave_captcha_429.html"), (403, None)]
)
async def test_cancelled_browser_exchange_keeps_gate_until_completion(search_state, virtual_clock, status, capture):
    started = asyncio.Event()
    finished = asyncio.Event()
    response = answer(
        (FIXTURES / capture).read_text() if capture else "", status, challenge_type=None if status == 200 else "brave"
    )

    async def get(*_args, **_kwargs):
        started.set()
        await finished.wait()
        return response

    session = SimpleNamespace(get=AsyncMock(side_effect=get))
    with patch.object(search_mod, "_get_session", AsyncMock(return_value=session)):
        first = asyncio.create_task(search(QUERY, page=2, provider="brave"))
        try:
            await asyncio.wait_for(started.wait(), 1)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(first, 0.2)
            second = asyncio.create_task(search(QUERY, page=2, provider="brave"))
            await asyncio.sleep(0.02)
            assert session.get.await_count == 1  # Cancelled browser work still holds the gate.
            finished.set()
            result = await asyncio.wait_for(second, 5)
            if status == 200:
                assert "brave: 20" in result["content"] and session.get.await_count == 2
            else:
                assert "backoff" in result["error"] and session.get.await_count == 1
        finally:
            finished.set()
            await asyncio.sleep(0)


async def test_google_retries_a_timed_out_request_on_a_fresh_session(search_state, monkeypatch):
    """A hung pooled connection is not reused for the retry (CI 2026-11-22)."""
    from wafer import WaferTimeout

    monkeypatch.setattr(google, "_MIN_INTERVAL", 0.0)
    hung = SimpleNamespace(post=AsyncMock(side_effect=WaferTimeout("https://docs.google.com/", 10)))
    fresh = SimpleNamespace(post=AsyncMock(return_value=captured_response()))
    renew = AsyncMock(return_value=fresh)
    results, throttled, error = await google.search_google(hung, QUERY, renew_session=renew)

    renew.assert_awaited_once()
    assert hung.post.await_count == 1
    assert fresh.post.await_count == 1
    assert len(results) == 10 and error is None and throttled is False


async def test_google_does_not_renew_for_an_ordinary_failure(search_state, monkeypatch):
    monkeypatch.setattr(google, "_MIN_INTERVAL", 0.0)
    broken = SimpleNamespace(post=AsyncMock(side_effect=ConnectionError("reset")))
    renew = AsyncMock()
    results, throttled, error = await google.search_google(broken, "query", renew_session=renew)

    renew.assert_not_awaited()
    assert broken.post.await_count == 2
    assert results == [] and "ConnectionError" in error


# --- wafer 0.7.21: a 429 wafer raises (Retry-After longer than the time left) ---


async def test_google_raised_rate_limit_sets_global_backoff(google_state):
    import wafer

    session = SimpleNamespace(post=AsyncMock(side_effect=wafer.RateLimited("https://docs.google.com/", retry_after=600.0)))
    results, throttled, error = await google.search_google(session, "query")
    assert results == [] and throttled is True
    assert "HTTP 429" in error and "600s" in error
    # The backoff holds the next search without a request.
    again = await google.search_google(session, "query")
    assert again[1] is True and "backoff" in again[2]
    assert session.post.await_count == 1


async def test_ddg_raised_rate_limit_sets_backoff_not_a_generic_error():
    import wafer

    session = SimpleNamespace(post=AsyncMock(side_effect=wafer.RateLimited("https://html.duckduckgo.com/", retry_after=200.0)))
    results, error = await ddg_search(session, "query")
    assert results == [] and "HTTP 429" in error and "200s" in error
    assert ddg_mod._backoff_until > 0.0
    assert session.post.await_count == 1


async def test_brave_raised_rate_limit_sets_backoff_not_a_generic_error():
    import wafer

    session = SimpleNamespace(get=AsyncMock(side_effect=wafer.RateLimited("https://search.brave.com/", retry_after=None)))
    results, error = await fetch_brave(session, "query")
    assert results == [] and "HTTP 429" in error and "60s" in error
    assert brave_mod._backoff_until > 0.0
