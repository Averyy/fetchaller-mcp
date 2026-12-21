"""Browse Reddit tool - browse subreddit listings."""

import asyncio
import math
import re
import time as monotonic_time
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse

import wafer

from ..config import get_wafer_cache_dir
from ..content.reddit import format_reddit_post
from ..content.reddit_graphql import (
    FEED_SORTS,
    RedditGraphQLRequest,
    graphql_errors,
    graphql_errors_under,
    posts_by_ids_request,
    posts_by_ids_things,
    subreddit_feed_page,
    subreddit_feed_request,
)
from ..content.reddit_graphql import (
    GRAPHQL_URL as REDDIT_GRAPHQL_URL,
)
from ..queue.reddit_queue import RedditReadHeldError, RedditRequestQueue, parse_retry_after
from ..ratelimit import reddit_limiter

# Pre-compiled regex for subreddit name validation
_SUBREDDIT_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_]{0,20}\Z")
_PAGINATION_CURSOR_PATTERN = re.compile(r"t[1-6]_[A-Za-z0-9]{2,16}\Z")

# A 403 that wafer identified as Reddit's anonymous-session gate clears as soon
# as wafer re-runs its verification -- measured at 1.9s from a cold cookie cache
# -- so the pause only has to outlast that, not the configured block backoff.
_REDDIT_SESSION_GATE_BACKOFF = 5.0
# An opaque 403 wafer could not identify keeps the conservative delay: with no
# evidence it is transient, backing off hard is the safe assumption.
_OPAQUE_403_BACKOFF = 300.0

# Shared session for Reddit requests (reuses TLS identity and cookies)
_session: wafer.AsyncSession | None = None
_session_solver: object | None = None
_session_lock = asyncio.Lock()
_audited_session: wafer.AsyncSession | None = None


def _instrument_reddit_session(session: wafer.AsyncSession) -> None:
    """Record the session whose bootstrap state the audit reports.

    wafer >=0.4.4 exposes `reddit_bootstrap_state()`, which is hydration-aware
    and value-free, so fetchaller no longer monkeypatches the bootstrap or reads
    any wafer private attribute to produce this evidence.
    """

    global _audited_session
    _audited_session = session


def reddit_session_audit() -> dict[str, object] | None:
    """Return a value-free snapshot for the server shutdown evidence log."""

    session = _audited_session
    if session is None:
        return None
    state = getattr(session, "reddit_bootstrap_state", None)
    if not callable(state):
        return None
    snapshot = dict(state())
    # Preserve the historical evidence-log key names so the release report and
    # its consumers keep one stable shape across the wafer upgrade.
    cookie_names = snapshot.get("cookie_names") or []
    snapshot["hydrated_cookie_count"] = len(cookie_names)
    snapshot["hydrated_anonymous"] = int(bool(snapshot.get("has_cookie_evidence")))
    snapshot["bootstrap_network_attempts"] = snapshot.get("attempts", 0)
    return snapshot


async def _get_session(browser_solver=None) -> wafer.AsyncSession:
    """Return the durable anonymous Reddit session.

    Browse/search may create it before the server's browser solver is
    available. The first later call that supplies a solver rebuilds the wafer
    session once so challenge escalation is not silently disabled; wafer's
    cache directory preserves Reddit cookies across that rebuild.
    """

    global _session, _session_solver
    needs_solver_upgrade = (
        _session is not None
        and browser_solver is not None
        and _session_solver is None
    )
    if _session is None or needs_solver_upgrade:
        async with _session_lock:
            needs_solver_upgrade = (
                _session is not None
                and browser_solver is not None
                and _session_solver is None
            )
            if _session is None or needs_solver_upgrade:
                _session = wafer.AsyncSession(
                    browser_solver=browser_solver,
                    # A cold anonymous bootstrap can establish cookies but
                    # still leave the transport identity that received the
                    # gate unusable. wafer's default two-rotation contract
                    # first refreshes the same-family TLS session, then tries
                    # a coherent cross-family identity. A budget of one never
                    # reached that second recovery stage.
                    max_rotations=2,
                    cache_dir=get_wafer_cache_dir(),
                    follow_redirects=False,
                    max_response_size=50 * 1024 * 1024,
                )
                _session_solver = browser_solver
                _instrument_reddit_session(_session)
                # No cookie is pre-seeded. A browser's first request to Reddit
                # carries none, so arriving with exactly one (`over18=1`) is a
                # scripted-client signature on the very request the anonymous
                # bootstrap depends on. Measured A/B showed no difference in
                # what it returned, so the signature risk buys nothing.
    return _session


async def close_session() -> None:
    global _session, _session_solver, _audited_session
    _session = None
    _session_solver = None
    _audited_session = None

_JSON_HEADERS = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    # The durable anonymous wafer session intentionally shares its browser
    # identity and cookies.  Never let its automatic Referer state carry one
    # caller's path/query into another caller's request.
    "Referer": "https://www.reddit.com/",
}
_JSON_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Since about 2026-10-20 Reddit answers a thread and its comments, the comment
# streams, /api/info, /api/morechildren and /user/<name>/about with its
# network-security 403 for every logged-out client -- the app's anonymous
# token, an established web session and a real Chrome alike -- and wafer
# raises RequestBlocked for it at once. It is Reddit's answer about the read,
# not a session problem, so it is never retried and never backs off other
# reads.
REDDIT_REFUSED_MESSAGE = (
    "Reddit refuses this read to logged-out clients: it answers with its "
    "network-security block page (HTTP 403) for every anonymous client, and "
    "retrying, a new session or a browser does not change that."
)


def _rate_limited(
    queue: RedditRequestQueue | None,
    retry_after: float | None,
) -> dict:
    """Back off the shared Reddit budget and say when to retry."""

    if retry_after is None and queue:
        retry_after = queue.seconds_to_json_reset()
    applied_delay = 60.0 if retry_after is None else retry_after
    if queue:
        queue.set_backoff(429, retry_after=retry_after)
    else:
        reddit_limiter.defer(applied_delay)
    return {
        "error": (
            f"Rate limited. Retry after {math.ceil(applied_delay)}s."
        )
    }


def _app_ratelimit_fallbacks(session: object) -> int | None:
    """How many reads wafer's app route has handed to the web route, when the
    last was for a spent rate-limit window; None otherwise.

    The web route refuses most logged-out reads, so its 403 for such a read
    says nothing about the read itself: it is a rate limit.
    """

    state = getattr(session, "reddit_bootstrap_state", None)
    if not callable(state):
        return None
    try:
        stats = state()
        if stats["app_last_outcome"] != "ratelimit":
            return None
        return int(stats["app_fallbacks"])
    except (KeyError, TypeError, ValueError):
        return None


def _is_refused_response(resp: object) -> bool:
    """The block wafer returns, rather than raises, under ``max_rotations=0``."""

    return (
        getattr(resp, "status_code", None) == 403
        and getattr(resp, "challenge_type", None) == "reddit"
        and getattr(resp, "emulation", None) == "reddit_app"
    )
_MAX_JSON_REDIRECTS = 5
_REDDIT_JSON_TRANSPORT_HOST = "api.reddit.com"


def _find_reddit_reason(value: object) -> str | None:
    """Find Reddit's structured access reason without depending on one shape."""

    if isinstance(value, dict):
        reason = value.get("reason")
        if isinstance(reason, str) and reason:
            return reason.lower()
        for child in value.values():
            found = _find_reddit_reason(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_reddit_reason(child)
            if found:
                return found
    return None


def format_reddit_http_error(status_code: int, payload: object | None) -> tuple[str, bool]:
    """Map Reddit's public access states to concise messages.

    Returns ``(message, should_backoff)``. Private/quarantined/banned results
    are content states, not transport blocks, so they must not poison the
    shared request queue with a five-minute 403 backoff.
    """

    reason = _find_reddit_reason(payload)
    if reason == "quarantined":
        return (
            "This community is quarantined and requires an email-verified "
            "Reddit account to opt in; anonymous access is unavailable.",
            False,
        )
    if reason == "private":
        return ("This is a private Reddit community; anonymous access is unavailable.", False)
    if reason == "gated":
        return ("This Reddit content requires account access; anonymous access is unavailable.", False)
    if reason == "banned":
        return ("This Reddit community has been banned.", False)
    if status_code == 404:
        return ("Reddit content not found.", False)
    if status_code == 403:
        return ("Access forbidden by Reddit (HTTP 403).", True)
    return (f"Reddit returned HTTP {status_code}.", False)


def _is_reddit_content_state(status_code: int, payload: object | None) -> bool:
    """Return whether an HTTP response represents Reddit content, not transport failure."""

    reason = _find_reddit_reason(payload)
    return status_code == 404 or reason in {
        "banned",
        "gated",
        "private",
        "quarantined",
    }


def _is_unstructured_error(payload: object | None) -> bool:
    """Return whether Reddit supplied no machine-readable error details."""
    return payload is None or payload == {} or payload == []


def _validated_reddit_json_url(url: str, *, transport: bool = False):
    """Accept only fixed-origin Reddit read endpoints used by this module."""
    if (
        not isinstance(url, str)
        or len(url) > 8192
        or not url.isascii()
        or any(
            ord(character) <= 0x20
            or ord(character) == 0x7F
            or character == "\\"
            for character in url
        )
    ):
        return None
    try:
        parsed = urlparse(url)
        port = parsed.port
    except (TypeError, ValueError):
        return None
    collection_query = parse_qsl(parsed.query, keep_blank_values=True)
    is_collection_read = (
        parsed.path == "/api/v1/collections/collection"
        and len(collection_query) == 3
        and dict(collection_query).get("include_links") == "true"
        and dict(collection_query).get("raw_json") == "1"
        and re.fullmatch(
            r"[A-Fa-f0-9]{8}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-"
            r"[A-Fa-f0-9]{4}-[A-Fa-f0-9]{12}",
            dict(collection_query).get("collection_id", ""),
        )
        is not None
    )
    allowed_hosts = {"www.reddit.com"}
    if transport:
        allowed_hosts.add(_REDDIT_JSON_TRANSPORT_HOST)
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").rstrip(".").lower() not in allowed_hosts
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.params
        or parsed.fragment
        or (not parsed.path.endswith(".json") and not is_collection_read)
    ):
        return None
    return parsed


def _reddit_json_transport_url(url: str) -> str | None:
    """Move a validated public JSON route onto Reddit's API read origin."""

    parsed = _validated_reddit_json_url(url, transport=True)
    if parsed is None:
        return None
    return parsed._replace(netloc=_REDDIT_JSON_TRANSPORT_HOST).geturl()


def _is_missing_subreddit_redirect(source_url: str, target_url: str) -> bool:
    """Recognize Reddit's exact nonexistent-community redirect contract."""
    source = _validated_reddit_json_url(source_url, transport=True)
    target = _validated_reddit_json_url(target_url, transport=True)
    if source is None or target is None:
        return False
    source_match = re.match(
        r"/r/(?P<subreddit>[a-zA-Z0-9][a-zA-Z0-9_]{0,20})/",
        source.path,
    )
    if source_match is None or target.path != "/subreddits/search.json":
        return False
    query = parse_qs(target.query, keep_blank_values=True)
    return (
        set(query) == {"q"}
        and len(query["q"]) == 1
        and query["q"][0].casefold()
        == source_match.group("subreddit").casefold()
    )


def _is_same_moderator_route(source_url: str, current_url: str) -> bool:
    """Keep the account boundary pinned to the original moderator route."""
    source = _validated_reddit_json_url(source_url, transport=True)
    current = _validated_reddit_json_url(current_url, transport=True)
    if source is None or current is None:
        return False
    pattern = re.compile(
        r"/r/(?P<subreddit>[a-zA-Z0-9][a-zA-Z0-9_]{0,20})/"
        r"about/moderators\.json\Z"
    )
    source_match = pattern.fullmatch(source.path)
    current_match = pattern.fullmatch(current.path)
    return (
        source_match is not None
        and current_match is not None
        and source_match.group("subreddit").casefold()
        == current_match.group("subreddit").casefold()
    )


def _is_route_preserving_json_redirect(source_url: str, target_url: str) -> bool:
    """Allow only an equivalent JSON route, never an endpoint substitution."""

    source = _validated_reddit_json_url(source_url, transport=True)
    target = _validated_reddit_json_url(target_url, transport=True)
    if source is None or target is None or source.path != target.path:
        return False
    return sorted(parse_qsl(source.query, keep_blank_values=True)) == sorted(
        parse_qsl(target.query, keep_blank_values=True)
    )


def _sticky_json_redirect_target(
    source_url: str,
    target_url: str,
) -> str | None:
    """Validate Reddit's sticky-to-thread redirect and retain bounded scope."""

    source = _validated_reddit_json_url(source_url, transport=True)
    target = _validated_reddit_json_url(target_url, transport=True)
    if source is None or target is None or target.query:
        return None
    source_match = re.fullmatch(
        r"/r/(?P<subreddit>[a-zA-Z0-9][a-zA-Z0-9_]{0,20})/"
        r"about/sticky\.json",
        source.path,
    )
    target_match = re.fullmatch(
        r"/r/(?P<subreddit>[a-zA-Z0-9][a-zA-Z0-9_]{0,20})/"
        r"comments/[A-Za-z0-9]{2,16}/[^/]{1,512}/\.json",
        target.path,
    )
    if (
        source_match is None
        or target_match is None
        or source_match.group("subreddit").casefold()
        != target_match.group("subreddit").casefold()
    ):
        return None
    source_query = parse_qs(source.query, keep_blank_values=True)
    allowed = {"raw_json", "sort", "limit", "depth"}
    retained = {
        name: values[0]
        for name, values in source_query.items()
        if name in allowed and len(values) == 1
    }
    return target._replace(query=urlencode(retained), fragment="").geturl()


def _unfollowed_redirect_message(target_url: str) -> str:
    """Say where Reddit sent a JSON read that is not followed.

    A redirect to another Reddit page is Reddit's answer -- a retired gilded
    listing goes to the user's profile, the retired gold directory to the
    premium one -- so it is named, as the public page (www.reddit.com, no
    ``.json``, no ``raw_json``) whichever Reddit host the read went to. Anything
    leaving Reddit's own hosts is never echoed into output.
    """
    unsafe = "Reddit returned an unsafe JSON redirect."
    try:
        parsed = urlparse(target_url)
        port = parsed.port
    except ValueError:
        return unsafe
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").casefold() not in {"www.reddit.com", "api.reddit.com"}
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or len(target_url) > 512
        or not target_url.isascii()
        or any(character.isspace() or character in "<>`[]()" for character in target_url)
    ):
        return unsafe
    path = parsed.path
    if path.endswith("/.json"):
        path = path[: -len(".json")]
    elif path.endswith(".json"):
        path = path[: -len(".json")] + "/"
    query = urlencode([(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "raw_json"])
    public = f"https://www.reddit.com{path}" + (f"?{query}" if query else "")
    return f"Reddit redirects this request to {public} instead of answering it; not followed."


async def fetch_reddit_json(
    url: str,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None = None,
    timeout: float = 10.0,
    *,
    auth_required_on_403: bool = False,
    account_private_on_403: bool = False,
    forbidden_is_answer: bool = False,
    resolve_sticky: bool = False,
) -> dict:
    """
    Fetch Reddit JSON API with rate limiting.

    Args:
        url: Reddit API URL (must end in .json)
        session: wafer AsyncSession instance
        queue: Optional RedditRequestQueue for rate limiting
        timeout: Request timeout
        auth_required_on_403: Return a non-backoff marker for the one route
            whose anonymous 403 is a known account-gated boundary.
        account_private_on_403: Treat an exact unstructured 403 from a known
            private account-activity route as a scoped access state rather
            than a transport-wide block.
        forbidden_is_answer: Report Reddit's own structured 403
            (``{"message": "Forbidden", "error": 403}``) as its answer about
            this URL, without the transport backoff. For routes Reddit has
            retired and answers itself; any other 403 is unchanged.
        resolve_sticky: Stop at Reddit's validated sticky-to-thread redirect
            and return ``{"sticky_thread": url}`` instead of following it. The
            thread JSON it names is refused to logged-out clients, so callers
            read the thread over GraphQL instead.

    Returns:
        Dict with either 'data' or 'error'. A read Reddit refuses to every
        logged-out client also carries ``reddit_refused: True``.
    """

    deadline = monotonic_time.monotonic() + timeout

    current_url = _reddit_json_transport_url(url)
    if current_url is None or _validated_reddit_json_url(url) is None:
        return {"error": "Invalid Reddit JSON URL."}

    async def _do_get(request_url: str) -> dict:
        before = _app_ratelimit_fallbacks(session)
        fetched = await _send_get(request_url)
        response = fetched.get("response")
        if response is not None and queue:
            queue.note_usage(response.headers)
        if fetched.get("reddit_refused") or getattr(response, "status_code", None) == 403:
            after = _app_ratelimit_fallbacks(session)
            if after is not None and after != before:
                return {"rate_limited": True, "retry_after": None}
        return fetched

    async def _send_get(request_url: str) -> dict:
        try:
            remaining = deadline - monotonic_time.monotonic()
            if remaining <= 0:
                return {"error": f"Request timed out ({timeout:g}s limit)"}
            response = await session.get(
                request_url,
                headers=_JSON_HEADERS,
                timeout=remaining,
            )
            return {"response": response}
        except wafer.WaferTimeout:
            return {"error": f"Request timed out ({timeout}s limit)"}
        except wafer.ResponseTooLarge:
            return {"error": "Reddit response too large (exceeds 50MB limit)."}
        except wafer.RateLimited as exc:
            # wafer raises this for a 429 it could not wait out, including the
            # app route's non-JSON 429.
            return {"rate_limited": True, "retry_after": exc.retry_after}
        except wafer.RequestBlocked as exc:
            # Must precede ChallengeDetected, which it subclasses. A block is
            # Reddit's final answer for this read (wafer spent no retry or
            # rotation on it), not the transient session gate below: no
            # pause, no retry, no limiter deferral for other reads.
            if exc.challenge_type == "reddit":
                return {"error": REDDIT_REFUSED_MESSAGE, "reddit_refused": True}
            return {"error": f"Fetch failed: {exc}"}
        except wafer.ChallengeDetected as exc:
            # In rotation mode wafer raises after exhausting its bounded
            # identities, but preserves the final tagged response. Feed that
            # response through the same gate handling below so fetchaller's
            # one deadline-bound pause/retry remains reachable. Do not inspect
            # or log the response body: it can contain verification material.
            if exc.challenge_type == "reddit" and exc.response is not None:
                return {"response": exc.response}
            return {"error": f"Fetch failed: {exc}"}
        except Exception as e:
            return {"error": f"Fetch failed: {e}"}

    async def _budgeted_get(request_url: str) -> dict:
        remaining = deadline - monotonic_time.monotonic()
        if remaining <= 0:
            return {"error": f"Request timed out ({timeout:g}s limit)"}
        if queue:
            async def queued_get():
                return await _do_get(request_url)

            try:
                return await queue.enqueue(
                    queued_get,
                    _queue_timeout=remaining,
                )
            except RedditReadHeldError as exc:
                return {"error": str(exc)}
            except TimeoutError:
                return {"error": f"Request timed out ({timeout:g}s limit)"}
        try:
            await asyncio.wait_for(reddit_limiter.wait(), timeout=remaining)
        except TimeoutError:
            return {"error": f"Request timed out ({timeout:g}s limit)"}
        return await _do_get(request_url)

    seen_urls: set[str] = set()
    redirect_count = 0
    gate_retry_attempted = False
    while redirect_count <= _MAX_JSON_REDIRECTS:
        if current_url in seen_urls:
            return {"error": "Reddit JSON redirect loop detected."}
        seen_urls.add(current_url)

        fetched = await _budgeted_get(current_url)
        if fetched.get("rate_limited"):
            return _rate_limited(queue, fetched.get("retry_after"))
        if "error" in fetched:
            return fetched
        resp = fetched["response"]

        if resp.status_code in _JSON_REDIRECT_STATUSES:
            location = resp.headers.get("location")
            if not location:
                return {
                    "error": (
                        "Reddit returned a redirect without a Location header."
                    )
                }
            target_url = urljoin(current_url, location)
            if _is_missing_subreddit_redirect(current_url, target_url):
                return {
                    "data": {
                        "_reddit_content_state": "Reddit content not found."
                    }
                }
            sticky_target = _sticky_json_redirect_target(
                current_url,
                target_url,
            )
            if sticky_target is not None and resolve_sticky:
                return {"sticky_thread": sticky_target}
            if sticky_target is not None:
                target_url = sticky_target
            elif not _is_route_preserving_json_redirect(current_url, target_url):
                return {"error": _unfollowed_redirect_message(target_url)}
            target_url = _reddit_json_transport_url(target_url)
            if target_url is None:
                return {"error": "Reddit returned an unsafe JSON redirect."}
            if redirect_count >= _MAX_JSON_REDIRECTS:
                return {"error": "Too many Reddit JSON redirects."}
            redirect_count += 1
            current_url = target_url
            continue

        payload = None
        try:
            payload = resp.json()
        except Exception:
            pass

        if resp.status_code == 429:
            return _rate_limited(
                queue,
                parse_retry_after(resp.headers.get("retry-after")),
            )

        if _is_refused_response(resp):
            return {"error": REDDIT_REFUSED_MESSAGE, "reddit_refused": True}

        if resp.status_code >= 400:
            message, should_backoff = format_reddit_http_error(
                resp.status_code,
                payload,
            )
            retry_after = parse_retry_after(resp.headers.get("retry-after"))
            if _is_reddit_content_state(resp.status_code, payload):
                return {"data": {"_reddit_content_state": message}}
            if (
                resp.status_code == 403
                and auth_required_on_403
                and redirect_count == 0
                and _is_same_moderator_route(url, current_url)
                and _is_unstructured_error(payload)
            ):
                return {"auth_required": True}
            if (
                resp.status_code == 403
                and account_private_on_403
                and redirect_count == 0
                and _is_route_preserving_json_redirect(url, current_url)
                and (
                    _is_unstructured_error(payload)
                    or payload == {
                        "message": "Forbidden",
                        "error": 403,
                    }
                )
            ):
                return {
                    "error": (
                        "Reddit account-private activity is not publicly "
                        "readable."
                    )
                }
            if (
                resp.status_code == 403
                and forbidden_is_answer
                and payload == {"message": "Forbidden", "error": 403}
                and getattr(resp, "challenge_type", None) != "reddit"
            ):
                return {"error": "Reddit returned HTTP 403."}
            if should_backoff:
                # Reddit's anonymous-session gate ("You've been blocked by
                # network security") is transient: wafer re-runs its
                # verification and re-establishes cookies in about two seconds,
                # which is why a manual retry succeeds immediately. Parking
                # every Reddit request behind a five-minute wall for it turned
                # a two-second self-healing blip into a five-minute outage.
                # An opaque 403 wafer did NOT recognise still gets the
                # conservative delay, because there we have no evidence it is
                # short-lived.
                gate = getattr(resp, "challenge_type", None) == "reddit"
                default_delay = (
                    _REDDIT_SESSION_GATE_BACKOFF if gate else _OPAQUE_403_BACKOFF
                )
                applied_delay = (
                    default_delay if retry_after is None else retry_after
                )
                if queue:
                    queue.set_backoff(
                        403,
                        retry_after=retry_after,
                        default_delay=default_delay,
                    )
                else:
                    reddit_limiter.defer(applied_delay)
                if gate:
                    message = (
                        "Reddit's anonymous session gate blocked this request. "
                        "The session is being re-established -- retry in a few "
                        "seconds."
                    )
                    # wafer has already re-established the anonymous cookies by
                    # the time it returns this tagged response. Keep the retry
                    # inside the caller's original deadline so a cold request
                    # succeeds without asking the MCP client to coordinate a
                    # second call. One retry is enough; a repeated gate remains
                    # an honest error and cannot loop.
                    remaining = deadline - monotonic_time.monotonic()
                    if (
                        not gate_retry_attempted
                        and applied_delay < remaining
                    ):
                        gate_retry_attempted = True
                        seen_urls.discard(current_url)
                        continue
            return {"error": message}

        if payload is None:
            return {"error": "Reddit returned a non-JSON response."}
        return {"data": payload}

    return {"error": "Too many Reddit JSON redirects."}


async def fetch_reddit_graphql(
    request: RedditGraphQLRequest,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None = None,
    timeout: float = 10.0,
) -> dict:
    """POST one persisted operation to Reddit's app GraphQL host.

    wafer carries it on its Reddit app route (anonymous app token and device
    headers) and returns Reddit's GraphQL JSON as is. It shares the Reddit
    queue and limiter with every JSON read, as it shares wafer's app budget.
    No headers are sent: wafer drops per-request headers on the app route, and
    a ``Cookie`` or ``Authorization`` would mark the request as an account's.

    Returns ``{"data": <GraphQL response>}`` or ``{"error": ...}``; a refused
    read also carries ``reddit_refused: True``. ``errors`` with no ``data`` is
    an error naming the operation; partial ``data`` is returned for the
    caller's converter to judge.
    """

    operation = request.operation
    deadline = monotonic_time.monotonic() + timeout
    timed_out = {"error": f"Request timed out ({timeout:g}s limit)"}

    async def _do_post() -> dict:
        remaining = deadline - monotonic_time.monotonic()
        if remaining <= 0:
            return timed_out
        try:
            response = await session.post(
                REDDIT_GRAPHQL_URL,
                json=request.payload(),
                timeout=remaining,
            )
        except wafer.WaferTimeout:
            return timed_out
        except wafer.ResponseTooLarge:
            return {"error": "Reddit response too large (exceeds 50MB limit)."}
        except wafer.RateLimited as exc:
            return {"rate_limited": True, "retry_after": exc.retry_after}
        except wafer.RequestBlocked as exc:
            if exc.challenge_type == "reddit":
                return {"error": REDDIT_REFUSED_MESSAGE, "reddit_refused": True}
            return {"error": f"Fetch failed: {exc}"}
        except wafer.TokenMintFailed as exc:
            # The app route is held after Reddit refused wafer's anonymous
            # token, and only that token can make this read.
            status = (
                f" (HTTP {exc.status_code})" if exc.status_code is not None else ""
            )
            return {
                "error": (
                    f"Reddit's {operation} read needs wafer's anonymous Reddit "
                    f"app token, which Reddit did not grant{status}; retry later."
                )
            }
        except wafer.ConnectionFailed:
            return {
                "error": (
                    f"Reddit's {operation} read could not connect to Reddit's "
                    "GraphQL host."
                )
            }
        except Exception as exc:
            return {"error": f"Fetch failed: {exc}"}
        if queue:
            queue.note_usage(response.headers, graphql=True)
        return {"response": response}

    remaining = deadline - monotonic_time.monotonic()
    if remaining <= 0:
        return timed_out
    if queue:
        try:
            fetched = await queue.enqueue(_do_post, _queue_timeout=remaining, _graphql=True)
        except RedditReadHeldError as exc:
            return {"error": str(exc)}
        except TimeoutError:
            return timed_out
    else:
        try:
            await asyncio.wait_for(reddit_limiter.wait(), timeout=remaining)
        except TimeoutError:
            return timed_out
        fetched = await _do_post()
    if fetched.get("rate_limited"):
        return _rate_limited(queue, fetched.get("retry_after"))
    if "error" in fetched:
        return fetched
    resp = fetched["response"]

    if resp.status_code == 429:
        return _rate_limited(
            queue,
            parse_retry_after(resp.headers.get("retry-after")),
        )
    if _is_refused_response(resp):
        return {"error": REDDIT_REFUSED_MESSAGE, "reddit_refused": True}
    if getattr(resp, "emulation", None) != "reddit_app":
        # Defense in depth: wafer up to 0.7.9 sent a GraphQL POST it could not
        # route to the app on its web identity, and Reddit answered 401. Only
        # the app's anonymous token can make this read.
        return {
            "error": (
                f"Reddit's {operation} read needs wafer's Reddit app route, "
                f"which did not carry it (HTTP {resp.status_code}). wafer holds "
                "that route for a while after a failed token mint or read; "
                "retry in a minute."
            )
        }
    if resp.status_code != 200:
        return {
            "error": f"Reddit's {operation} read returned HTTP {resp.status_code}."
        }
    try:
        payload = resp.json()
    except Exception:
        return {"error": f"Reddit's {operation} read returned a non-JSON response."}
    if not isinstance(payload, dict):
        return {"error": f"Reddit's {operation} read returned invalid JSON."}
    if payload.get("data") is None:
        errors = graphql_errors(payload)
        detail = "; ".join(errors) if errors else "no data"
        return {"error": f"Reddit's {operation} read failed: {detail}."}
    return {"data": payload}


# Following another feed page costs a limiter slot, and the posts still need
# their own read after it: only follow one when both fit before the deadline.
_FEED_FOLLOW_MARGIN = 2 * 6.0 + 4.0
_MAX_FEED_PAGES = 5


async def fetch_subreddit_feed(
    subreddit: str,
    sort: str,
    *,
    wanted: int,
    after: str | None,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    timeout: float,
) -> dict:
    """``r/<sub>/new`` or ``/rising`` as a REST ``Listing``.

    Reddit refuses both REST listings to logged-out clients (2026-11-22); the
    app reads them as ``SubredditFeedSdui``, whose cells give the ordered
    post ids (about seven elements a page, no page size to ask for). The
    posts are then one ``PostsByIds`` read, so every field is the post's own
    rather than the feed's rendered text. Further pages are followed until
    ``wanted`` posts, five pages, or too little time is left for one more
    page and the posts. Returns ``{"listing", "pages"}`` or ``{"error"}``; a
    post Reddit returned nothing for is named in ``listing.data``'s notice.
    """

    deadline = monotonic_time.monotonic() + timeout
    timed_out = {
        "error": (
            f"Request timed out ({timeout:g}s limit): r/{subreddit}/{sort} is "
            "Reddit's app feed and then its posts, two Reddit reads up to six "
            "seconds apart; allow a timeout of 20 or more."
        )
    }
    fullnames: list[str] = []
    cursor = after
    next_after: str | None = None
    invalid_cursor = False
    pages = 0
    while True:
        remaining = deadline - monotonic_time.monotonic()
        if remaining <= 0:
            if not fullnames:
                return timed_out
            next_after = cursor
            break
        result = await fetch_reddit_graphql(
            subreddit_feed_request(subreddit, sort, after=cursor),
            session,
            queue,
            remaining,
        )
        if "error" in result:
            if not result["error"].startswith("Request timed out"):
                # A later page Reddit failed is reported, never shown as a
                # short page blamed on the clock.
                return result
            if not fullnames:
                return timed_out
            next_after = cursor
            break
        page = subreddit_feed_page(result["data"])
        if "error" in page:
            if fullnames or not page.get("unavailable"):
                # A malformed element, or a later page Reddit answered with
                # nothing, is a degraded answer: report it rather than show
                # the posts around it as the whole listing.
                return {"error": page["error"]}
            return await _feed_unavailable(subreddit, page, session, queue, deadline)
        pages += 1
        new = [value for value in page["fullnames"] if value not in fullnames]
        fullnames.extend(new)
        if page["after"] is False:
            invalid_cursor = True
            break
        cursor = page["after"]
        if cursor is None or not new:
            next_after = None if cursor is None else cursor
            break
        next_after = cursor
        if (
            len(fullnames) >= wanted
            or pages >= _MAX_FEED_PAGES
            or deadline - monotonic_time.monotonic() < _FEED_FOLLOW_MARGIN
        ):
            break
    if len(fullnames) > wanted:
        fullnames = fullnames[:wanted]
        next_after = fullnames[-1]
    children: list[dict] = []
    missing: list[str] = []
    if fullnames:
        remaining = deadline - monotonic_time.monotonic()
        if remaining <= 0:
            return timed_out
        hydrated = await fetch_reddit_graphql(
            posts_by_ids_request([value[3:] for value in fullnames]),
            session,
            queue,
            remaining,
        )
        if "error" in hydrated:
            if hydrated["error"].startswith("Request timed out"):
                return timed_out
            return hydrated
        if graphql_errors_under(hydrated["data"], ("postsInfoByIds",)):
            # The feed just listed these posts: an error reading them is
            # Reddit failing, not posts that went missing.
            return {
                "error": "Reddit's post lookup failed: "
                + "; ".join(graphql_errors(hydrated["data"]))
                + "."
            }
        converted = posts_by_ids_things(hydrated["data"], fullnames)
        if "error" in converted:
            return {"error": converted["error"]}
        children = [
            converted["things"][value]
            for value in fullnames
            if value in converted["things"]
        ]
        missing = [value for value in fullnames if value not in converted["things"]]
    data: dict[str, object] = {
        "children": children,
        "after": None if invalid_cursor else next_after,
        "before": None,
        "dist": len(children),
    }
    if invalid_cursor:
        data["_fetchaller_invalid_after"] = True
    if missing:
        data["_fetchaller_missing"] = missing
    return {"listing": {"kind": "Listing", "data": data}, "pages": pages}


def _feed_notice(payload: object, wanted: int) -> str | None:
    """What a feed answer left out: posts Reddit returned nothing for, and a
    short page (the feed serves a few posts per read)."""

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or "children" not in data:
        return None
    notes = []
    missing = data.get("_fetchaller_missing") or []
    if missing:
        notes.append(
            f"Reddit listed {len(missing)} post(s) in the feed but returned "
            f"nothing for {', '.join(missing[:10])}."
        )
    if not data["children"] and data.get("after"):
        notes.append(
            "Reddit's app feed, the only logged-out source for this listing, "
            "returned no posts on this read; follow the next page for more."
        )
    elif len(data["children"]) < wanted and data.get("after"):
        notes.append(
            "Reddit serves this feed to logged-out clients only as the app's "
            "community feed, a few posts per read; fewer than asked fit in "
            "the time allowed. Follow the next page for more, or allow a "
            "longer timeout."
        )
    return " ".join(notes) or None


async def _feed_unavailable(
    subreddit: str,
    page: dict,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
) -> dict:
    """A feed Reddit answered with nothing: say why when Reddit says so.

    The feed does not name a private, banned or missing community; its hot
    listing, which Reddit still serves logged out, answers with that state.
    """

    remaining = deadline - monotonic_time.monotonic()
    if remaining > 0:
        state = await fetch_reddit_json(
            f"https://www.reddit.com/r/{subreddit}/hot.json?limit=1&raw_json=1",
            session,
            queue,
            remaining,
        )
        data = state.get("data")
        if isinstance(data, dict) and data.get("_reddit_content_state"):
            return {"data": data}
    return {"error": page["error"]}


def _validated_listing_data(payload: object) -> dict | None:
    """Return Listing.data only when every renderer-facing field is safe."""

    # Imported lazily because reddit_fetch owns the structured-route validator
    # and itself reuses this module's transport/session implementation.
    from .reddit_fetch import _is_post_data

    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    children = data.get("children")
    if not isinstance(children, list) or any(
        not isinstance(child, dict)
        or child.get("kind") != "t3"
        or not isinstance(child.get("data"), dict)
        or not _is_post_data(child["data"])
        for child in children
    ):
        return None
    return data


async def browse_reddit(
    subreddit: str,
    sort: str = "hot",
    time: str = "day",
    limit: int = 10,
    after: str | None = None,
    timeout: int = 10,
    queue: RedditRequestQueue | None = None,
    browser_solver=None,
) -> dict:
    """
    Browse a subreddit's posts.

    Args:
        subreddit: Subreddit name without r/ prefix
        sort: Sort order - hot, new, top, rising
        time: Time filter for 'top' - hour, day, week, month, year, all
        limit: Number of posts (1-25)
        after: Pagination cursor from previous response
        timeout: Request timeout in seconds
        queue: Optional RedditRequestQueue for rate limiting

    Returns:
        Dict with content or error
    """
    # Validate subreddit name
    if not _SUBREDDIT_PATTERN.fullmatch(subreddit):
        return {"error": "Invalid subreddit name"}

    # Validate sort
    if sort not in ("hot", "new", "top", "rising"):
        return {"error": "Invalid sort. Must be: hot, new, top, rising"}

    # Validate time filter
    if time not in ("hour", "day", "week", "month", "year", "all"):
        return {"error": "Invalid time. Must be: hour, day, week, month, year, all"}

    # Clamp limit
    limit = max(1, min(25, limit))
    if after is not None and not _PAGINATION_CURSOR_PATTERN.fullmatch(after):
        return {"error": "Invalid Reddit pagination cursor"}

    session = await _get_session(browser_solver)
    notice = None
    feed = sort in FEED_SORTS and subreddit.lower() not in {"all", "popular"}
    if feed and after is not None and not after.startswith("t3_"):
        # The community feed pages after a post (its cursor is the post's
        # fullname); any other fullname cannot be carried.
        return {"error": "Invalid Reddit pagination cursor"}
    if feed:
        # REST /r/<sub>/new and /rising are refused to logged-out clients;
        # they are the app's community feed, a few posts per read.
        result = await fetch_subreddit_feed(
            subreddit,
            sort,
            wanted=limit,
            after=after,
            session=session,
            queue=queue,
            timeout=float(timeout),
        )
        if "error" in result:
            return result
        payload = result.get("data") or result["listing"]
        notice = _feed_notice(payload, limit)
    else:
        params = {"limit": str(limit), "raw_json": "1"}
        if sort == "top":
            params["t"] = time
        if after:
            params["after"] = after
        url = f"https://www.reddit.com/r/{subreddit}/{sort}.json?{urlencode(params)}"
        result = await fetch_reddit_json(
            url,
            session,
            queue,
            float(timeout),
        )
        if "error" in result:
            return result
        payload = result["data"]
    if (
        isinstance(payload, dict)
        and (content_state := payload.get("_reddit_content_state"))
    ):
        return {"content": f"r/{subreddit} · {sort}\n\n{content_state}"}
    listing_data = _validated_listing_data(payload)
    if listing_data is None:
        return {"error": "Reddit returned an invalid listing response"}
    posts = listing_data["children"]
    after_cursor = listing_data.get("after")

    if not posts and not notice and not (
        isinstance(after_cursor, str) and _PAGINATION_CURSOR_PATTERN.fullmatch(after_cursor)
    ):
        return {"content": f"r/{subreddit} · {sort} · No posts found"}

    # Format output (a feed page can hold no posts yet continue: keep its
    # notice and its cursor)
    lines = [f"r/{subreddit} · {sort} · {len(posts)} posts\n"]
    if notice:
        lines.append(f"{notice}\n")

    for i, post in enumerate(posts, 1):
        lines.append(format_reddit_post(post.get("data", {}), i, include_subreddit=False))

    if isinstance(after_cursor, str) and _PAGINATION_CURSOR_PATTERN.fullmatch(
        after_cursor
    ):
        lines.append(f"\n[Next page: after={after_cursor}]")
    elif after_cursor is not None or listing_data.get("_fetchaller_invalid_after"):
        lines.append(
            "\n[Next page unavailable: Reddit returned an invalid pagination "
            "cursor]"
        )

    return {"content": "\n".join(lines)}
