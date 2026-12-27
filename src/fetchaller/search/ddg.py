"""DuckDuckGo HTML search endpoint scraper."""

import asyncio
import re
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html import unescape
from urllib.parse import quote, quote_plus, unquote

import wafer
from bs4 import BeautifulSoup

from ..content._isolated import IsolatedProcessingError, run_isolated
from ..ratelimit import ddg_search_limiter
from ..security.xss import redact_secrets_for_log, sanitize_for_log
from .models import SearchResult
from .pacing import retry_after_seconds

_MAX_SEARCH_HTML_CHARS = 12 * 1024 * 1024
_MAX_RESULTS = 20
_MAX_TITLE_CHARS = 500
_MAX_URL_CHARS = 8_192
_MAX_SNIPPET_CHARS = 1_000
_PARSER_TIMEOUT = 10.0

# DDG's html endpoint has no page parameter. Each response carries a "Next"
# form (`s` offset, `dc`, `vqd`, ...) and the next page is that form POSTed
# back, so page N costs N requests unless the forms of the pages before it are
# remembered. The cap bounds that walk; past it search() leaves DDG out.
MAX_DDG_PAGE = 10
_PAGE_STATE_TTL = 300.0
_PAGE_STATE_MAX = 64
_NEXT_FORM_FIELDS = {"q", "s", "dc", "vqd"}
_ENDPOINT = "https://html.duckduckgo.com/html/"
_REFERER = "https://html.duckduckgo.com/"
_BLOCK_HEADERS = {"content-type", "content-length", "server", "cache-control", "location"}
# DDG's bot check ("anomaly" page): see tests/fixtures/search/ddg_anomaly_202.html.
_BLOCK_MARKERS = ("anomaly-modal", "challenge-form", "anomaly.js", "bots use duckduckgo too")
_BLOCK_REASON_RE = re.compile(r"anomaly\.js\?[^\"'\s]*?[&;](cc=[a-z]{1,16})\b")


def _block_markers(html: str) -> list[str]:
    body_lower = html.lower()
    markers = [marker for marker in _BLOCK_MARKERS if marker in body_lower]
    reason = _BLOCK_REASON_RE.search(body_lower)
    return [*markers, reason.group(1)] if reason else markers


Pace = Callable[[], Awaitable[None]]


@dataclass
class _QueryPages:
    """What walking one query's pages has taught us, so page N+1 is one POST."""

    created: float = field(default_factory=time.monotonic)
    forms: dict[int, dict[str, str]] = field(default_factory=dict)  # page -> form that fetches it
    urls: dict[int, list[str]] = field(default_factory=dict)  # page -> every URL it returned


_pages: dict[str, _QueryPages] = {}
_pages_lock = asyncio.Lock()


def _log(msg: str) -> None:
    bounded = sanitize_for_log(
        " ".join(str(msg).splitlines()),
        max_length=1_000,
    )
    safe = sanitize_for_log(redact_secrets_for_log(bounded), max_length=500)
    print(f"[{datetime.now(UTC).isoformat()}] {safe}", file=sys.stderr)


def _log_block_response(response, query: str) -> None:
    """Log page evidence without body text, cookies or an echoed search query."""
    html = response.text

    def normalize(value: str) -> str:
        value = " ".join(value.split())
        return sanitize_for_log(value, max_length=len(value))

    # The whole query and each of its words: a page that echoes the query cut
    # short (a truncated title or redirect) still names its words. Longest
    # first, so a whole echo becomes one placeholder.
    words = {word for word in query.split() if len(word) >= 3}
    variants = {
        normalize(value)
        for text in (query, *words)
        for value in (text, unescape(text), quote(text, safe=""), quote_plus(text))
    } - {""}
    query_pattern = re.compile("|".join(re.escape(value) for value in sorted(variants, key=len, reverse=True)), re.I)

    def safe(value: str, limit: int) -> str:
        value = normalize(unescape(value))
        if variants:
            value = query_pattern.sub("[query]", value)
        # Redact before either the field or the existing logger truncates it.
        return sanitize_for_log(redact_secrets_for_log(value), max_length=limit)

    title = re.search(r"<title\b[^>]*>(.*?)</title\s*>", html, re.I | re.S)
    markers = ",".join(_block_markers(html)) or "none"
    headers = []
    for name, value in response.headers.items():
        name = name.lower()
        if "cookie" in name or not (name in _BLOCK_HEADERS or name.startswith("x-")):
            continue
        headers.append(f"{safe(name, 64)}={safe(value, 80)!r}")
    # Put page evidence first so large headers cannot crowd it out of _log's cap.
    _log(
        f"ddg block status={response.status_code} body_chars={len(html)} markers={markers} "
        f"title={safe(title.group(1) if title else '', 100)!r} headers={{{', '.join(headers)}}}"
    )


def _error_detail(error: Exception) -> str:
    """Build a bounded diagnostic safe for returned output and logs."""
    bounded = sanitize_for_log(
        " ".join(str(error).splitlines()),
        max_length=400,
    )
    detail = sanitize_for_log(redact_secrets_for_log(bounded), max_length=200)
    return f"{type(error).__name__}: {detail}"


def extract_results(html: str) -> list[SearchResult]:
    """Extract search results from DDG HTML response."""
    soup = BeautifulSoup(html, "html.parser")
    results = []

    for result_div in soup.select(".result"):
        link = result_div.select_one(".result__a")
        if not link or not link.get("href"):
            continue

        # The page's own spacing, collapsed. get_text(strip=True) stripped each
        # text node and joined them with nothing, so every term DDG bolds ran
        # into its neighbours: "ExploreRust'sborrowcheckerand learn".
        title = " ".join(link.get_text().split())
        if not title:
            continue

        # Extract URL from DDG redirect wrapper
        href = link["href"]
        if "uddg=" in href:
            url = unquote(href.split("uddg=")[1].split("&")[0])
        else:
            url = href

        # Skip non-HTTP URLs
        if not url.startswith(("http://", "https://")) or len(url) > _MAX_URL_CHARS:
            continue

        # Extract snippet
        snippet_el = result_div.select_one(".result__snippet")
        snippet = " ".join(snippet_el.get_text().split()) if snippet_el else ""

        results.append(
            SearchResult(
                title=title[:_MAX_TITLE_CHARS],
                url=url,
                snippet=snippet[:_MAX_SNIPPET_CHARS],
            )
        )
        if len(results) >= _MAX_RESULTS:
            break

    return results


def extract_next_form(html: str, after: int = 0) -> dict[str, str] | None:
    """Return the fields of the form that moves forward, or None on the last page.

    From page 2 on a response carries a "Previous" form (`s` back at the start)
    ahead of the "Next" one, and both have the same hidden fields. The first
    match is therefore the way back, and walking it from page 2 returned page 1
    again. A form moves forward only if its offset is past ``after``, the offset
    of the form that fetched this page (0 for page 1). That also holds on the
    last page, where "Previous" is all there is, and needs no button label.
    """
    soup = BeautifulSoup(html, "html.parser")
    forward = []
    for form in soup.select("form"):
        fields = {i["name"]: i.get("value", "") for i in form.select("input[name]")}
        if not _NEXT_FORM_FIELDS <= fields.keys():
            continue
        try:
            offset = int(fields["s"])
        except ValueError:
            continue
        if offset > after:
            forward.append((offset, fields))
    return max(forward, key=lambda f: f[0])[1] if forward else None


def _parse_response(html: str, after: int = 0) -> tuple[list[SearchResult], bool, dict[str, str] | None]:
    results = extract_results(html)
    return results, not results and is_explicit_no_results(html), extract_next_form(html, after)


def is_explicit_no_results(html: str) -> bool:
    """Recognize DuckDuckGo HTML's dedicated zero-results result block."""
    soup = BeautifulSoup(html, "html.parser")
    node = soup.select_one(".no-results, .result--no-result")
    if node is None:
        return False
    return "no results found for" in " ".join(node.get_text(" ", strip=True).split()).lower()


def _offset(form: dict[str, str] | None) -> int:
    """The result offset a form asks for; page 1, fetched with no form, is 0."""
    try:
        return int(form["s"]) if form else 0
    except ValueError:
        return 0


def _url_key(url: str) -> str:
    return url.split("#")[0].rstrip("/")


NO_RESULTS_TWICE = (
    'DuckDuckGo answered "No results found" twice; it sometimes says that to every query for '
    "minutes at a time, so it is not reported as an empty result"
)

_request_lock = asyncio.Lock()
_backoff_until = 0.0


async def _fetch_page(
    session,
    query: str,
    form: dict[str, str] | None,
    pace: Pace | None,
) -> tuple[list[SearchResult], dict[str, str] | None, str | None]:
    """Fetch one page: the site's search form for page 1, the previous page's "Next" form after that.

    Page 1 is never a GET of the search URL: from GitHub's runners DDG answered
    that with its bot check (cc=sre) and the submitted form with results, both
    as Chrome (2026-12-24).

    Returns (results, next_form, error). ``error`` is set for a transport/HTTP
    failure or an unrecognized 200, never for a genuinely empty page.
    """
    # Serialize the whole exchange, including wafer waits, so concurrent
    # queries cannot bunch up after passing the application-level pace gate.
    global _backoff_until
    async with _request_lock:
        now = time.monotonic()
        if now < _backoff_until:
            return [], None, f"DuckDuckGo rate-limit/block backoff ({_backoff_until - now:.0f}s remaining)"
        if pace is not None:
            await pace()
        await ddg_search_limiter.wait()
        try:
            fields = {"q": query, "b": "", "kl": "", "df": ""} if form is None else form
            response = await session.post(
                _ENDPOINT, form={**fields, "kp": "-2"}, headers={"Referer": _REFERER}, timeout=10
            )
        except wafer.RateLimited as e:
            duration = max(float(e.retry_after or 0.0), 60.0)
            _backoff_until = time.monotonic() + duration
            _log(f"WARNING ddg HTTP 429 (raised); backing off {duration:.0f}s")
            return [], None, f"HTTP 429; DuckDuckGo rate-limit/block backoff ({duration:.0f}s)"
        except Exception as e:
            _log(f"ddg request error: {type(e).__name__}")
            return [], None, _error_detail(e)
        if response.status_code in {202, 403, 429}:
            duration = max(
                retry_after_seconds(response.headers.get("retry-after")),
                60.0 if response.status_code == 429 else 300.0,
            )
            _backoff_until = time.monotonic() + duration
            _log(f"WARNING ddg HTTP {response.status_code}; backing off {duration:.0f}s")
            _log_block_response(response, query)
            # The one 202 captured (2026-12-10) was DDG's bot check, not its homepage.
            if _block_markers(response.text):
                detail = " (DuckDuckGo served its bot check instead of results)"
            elif response.status_code == 202:
                detail = " (DuckDuckGo served its homepage instead of results)"
            else:
                detail = ""
            return (
                [],
                None,
                f"HTTP {response.status_code}{detail}; DuckDuckGo rate-limit/block backoff ({duration:.0f}s)",
            )
        if response.status_code != 200:
            _log(f"ddg non-200 status: {response.status_code}")
            return [], None, f"HTTP {response.status_code}"

    html = response.text
    if len(html) > _MAX_SEARCH_HTML_CHARS:
        return [], None, "DuckDuckGo response exceeded the safe HTML size limit"
    try:
        results, explicit_no_results, next_form = await run_isolated(
            _parse_response,
            html,
            _offset(form),
            timeout=_PARSER_TIMEOUT,
        )
    except IsolatedProcessingError:
        return [], None, "DuckDuckGo response parsing failed within safety limits"

    if not results:
        if explicit_no_results:
            _log("ddg explicit zero-results response")
            return [], None, None
        _log(f"ddg unexpected 200 response shape (response_chars={len(response.text)})")
        return [], None, "Unexpected DuckDuckGo response shape (HTTP 200)"

    return results, next_form, None


async def _fetch_page_twice(
    session,
    query: str,
    form: dict[str, str] | None,
    pace: Pace | None,
) -> tuple[list[SearchResult], dict[str, str] | None, str | None]:
    """A page, asked for a second time when DuckDuckGo says it found nothing.

    DuckDuckGo's HTML endpoint sometimes answers an ordinary query with its own
    "No results found for ..." block: "python asyncio tutorial" drew it 2 times
    in about 25 searches on 2026-11-03 (on two wafer versions), with 10 results
    on the very next ask. The second ask goes through the same lock, pace and
    limiter (six-second spacing).

    Two such answers are reported as DuckDuckGo's failure, not as an empty
    result. On 2026-11-05 it gave that block to every query for minutes on end
    (04:26-04:31 EST at least), from macOS and the Linux image, to a GET and to
    its own form's POST alike, so a second empty answer says little about the
    query. A genuinely empty query is rare there: the day before, it returned
    ten results for "zxqvjw plorkfinnet qqzrtx". Reported, the miss reaches the
    caller as a failure and Google's fallback goes on to Brave, where an empty
    answer would have stopped the chain at "No results found". A later page is
    only asked for with the form DuckDuckGo offered for it, so the block says as
    little there.
    """
    results, next_form, error = await _fetch_page(session, query, form, pace)
    if error is None and not results:
        _log("ddg explicit zero results; asking once more")
        results, next_form, error = await _fetch_page(session, query, form, pace)
        if error is None and not results:
            _log("ddg explicit zero results twice; reported as a failure, not an empty result")
            return [], None, NO_RESULTS_TWICE
    return results, next_form, error


def _remember(state: _QueryPages, page: int, results: list[SearchResult], next_form: dict[str, str] | None) -> None:
    state.urls[page] = [r.url for r in results]
    if next_form is not None:
        state.forms[page + 1] = next_form


def _store_state(query: str, state: _QueryPages) -> None:
    now = time.monotonic()
    for key in [k for k, v in _pages.items() if now - v.created > _PAGE_STATE_TTL]:
        del _pages[key]
    while len(_pages) >= _PAGE_STATE_MAX:
        del _pages[min(_pages, key=lambda k: _pages[k].created)]
    _pages[query] = state


def _live_state(query: str) -> _QueryPages | None:
    state = _pages.get(query)
    if state is None or time.monotonic() - state.created > _PAGE_STATE_TTL:
        return None
    return state


async def search_ddg(
    session,
    query: str,
    page: int = 1,
    *,
    pace: Pace | None = None,
) -> tuple[list[SearchResult], str | None]:
    """
    Search DuckDuckGo via the HTML endpoint, any page up to ``MAX_DDG_PAGE``.

    Page 1 is the site's search form. Every later page is the previous page's "Next" form POSTed
    back, so a page whose predecessors are not remembered is reached by walking
    them (each request goes through ``pace``). DDG re-ranks between requests and
    a page repeats URLs from the ones before it; those are dropped here, so a
    page returns only results the caller has not already been given.

    Returns:
        Tuple of (results, error). ``error`` is a short description when the
        request failed at the transport/HTTP layer, so the caller can tell a
        genuine empty result set apart from a network failure. A page past the
        last one DDG offers is an empty result, not an error.
    """
    if page < 1 or page > MAX_DDG_PAGE:
        return [], f"DuckDuckGo paging is limited to {MAX_DDG_PAGE} pages"

    if page == 1:
        results, next_form, error = await _fetch_page_twice(session, query, None, pace)
        if error is None:
            state = _QueryPages()
            _remember(state, 1, results, next_form)
            _store_state(query, state)
        return results, error

    async with _pages_lock:
        state = _live_state(query)
        if state is None or 1 not in state.urls:
            results, next_form, error = await _fetch_page_twice(session, query, None, pace)
            if error is not None:
                return [], error
            state = _QueryPages()
            _remember(state, 1, results, next_form)
            _store_state(query, state)

        # Walk forward until the form for the wanted page is known.
        while page not in state.forms:
            last = max(state.urls)
            form = state.forms.get(last + 1)
            if form is None:
                _log(f"ddg offers no page {last + 1}")
                return [], None
            results, next_form, error = await _fetch_page_twice(session, query, form, pace)
            if error is not None:
                return [], error
            _remember(state, last + 1, results, next_form)

        results, next_form, error = await _fetch_page_twice(session, query, state.forms[page], pace)
        if error is not None:
            return [], error
        _remember(state, page, results, next_form)

        earlier = {_url_key(u) for p, urls in state.urls.items() if p < page for u in urls}
        return [r for r in results if _url_key(r.url) not in earlier], None
