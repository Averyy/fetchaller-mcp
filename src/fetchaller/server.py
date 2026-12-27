"""MCP server setup for fetchaller."""

import asyncio
import hashlib
import importlib.util
import math
import os
import re
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from . import __version__
from .amazon_jobs.search import search_amazon_jobs
from .apple_jobs.search import search_apple_jobs
from .cache.part_store import PartStore
from .cache.response_cache import ResponseCache
from .config import Config, load_config, set_wafer_cache_dir
from .content.reddit import REDDIT_SORT_OPTIONS
from .content.reddit_graphql import valid_search_cursor
from .eightfold.search import search_eightfold_jobs
from .gcjobs.search import get_gcjobs_job, search_gcjobs
from .gojobs.search import get_gojobs_job, search_gojobs
from .google_jobs.search import search_google_jobs
from .indeed.search import get_indeed_job, search_indeed
from .jobbank.search import search_jobbank
from .linkedin.search import get_linkedin_job, search_linkedin_jobs
from .marketplace.search import search_marketplace
from .meta_careers.search import search_meta_jobs
from .oracle_recruiting.search import search_oracle_jobs
from .queue.reddit_queue import QueueConfig, RedditRequestQueue
from .realtor.search import search_realtor
from .search.brave import BROWSER_SOLVE_TIMEOUT
from .search.ddg import MAX_DDG_PAGE
from .security.browser_proxy import BrowserEgressProxy, BrowserProxyError
from .security.xss import redact_secrets_for_log, sanitize_for_log
from .tools.browse_reddit import browse_reddit
from .tools.fetch import (
    ALLOWED_METHODS,
    MAX_OFFSET_CHARS,
    REDDIT_TIMEOUT,
    fetch_url,
    validate_request_headers,
    validate_request_method,
)
from .tools.fetch import default_timeout as fetch_default_timeout
from .tools.get_alibaba_product import get_alibaba_product
from .tools.get_aliexpress_product import get_aliexpress_product
from .tools.search import search_web
from .tools.search_alibaba import search_alibaba_tool
from .tools.search_aliexpress import search_aliexpress_tool
from .tools.search_reddit import search_reddit
from .uber_jobs.search import search_uber_jobs
from .workday.search import search_workday_jobs


def _log(msg: str) -> None:
    """Log with timestamp."""
    print(
        f"[{datetime.now(UTC).isoformat()}] {redact_secrets_for_log(msg)}",
        file=sys.stderr,
    )


def _python_source_tree_sha256(package_file: Path) -> str:
    """Hash every Python source path and byte in one imported package tree."""

    digest = hashlib.sha256()
    package_root = package_file.resolve().parent
    sources = sorted(
        path
        for path in package_root.rglob("*.py")
        if path.is_file() and not path.is_symlink()
    )
    if not sources:
        raise RuntimeError("Python source tree identity is empty")
    for source in sources:
        relative = source.relative_to(package_root).as_posix().encode()
        content = source.read_bytes()
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


class _AuditedBrowserSolver:
    """Count browser dispatches without recording URLs or query data."""

    def __init__(self, solver, audit: dict[str, int]) -> None:
        self._solver = solver
        self._audit = audit
        self._lock = threading.Lock()

    def _record(self, url: str) -> None:
        hostname = (urlparse(url).hostname or "").rstrip(".").casefold()
        with self._lock:
            self._audit["total"] += 1
            if hostname == "reddit.com" or hostname.endswith(".reddit.com"):
                self._audit["reddit"] += 1

    # ``report`` is named, not left in ``**kwargs``: wafer (>= 0.7.18) hands a
    # solver its report dict only when the solver's own signature names it, and
    # fills it with why a solve came back empty. Through a bare ``**kwargs``
    # wrapper every challenge would raise with ``browser_outcome=None``. It is
    # forwarded only when wafer sends one, so an older solver never sees it.
    def solve(self, url: str, *args, report: dict | None = None, **kwargs):
        self._record(url)
        args, kwargs = self._bound_brave_solve(args, kwargs)
        if report is not None:
            kwargs["report"] = report
        result = self._solver.solve(url, *args, **kwargs)
        self._log_brave_result(args, kwargs, result)
        return result

    async def asolve(self, url: str, *args, report: dict | None = None, **kwargs):
        self._record(url)
        args, kwargs = self._bound_brave_solve(args, kwargs)
        if report is not None:
            kwargs["report"] = report
        result = await self._solver.asolve(url, *args, **kwargs)
        self._log_brave_result(args, kwargs, result)
        return result

    @staticmethod
    def _bound_brave_solve(args, kwargs):
        if (args[0] if args else kwargs.get("challenge_type")) == "brave":
            # wafer supplies the request's remaining budget explicitly; that
            # overrides BrowserSolver's default, so bound this dispatch too.
            if len(args) > 1:
                timeout = args[1]
                args = (args[0], min(timeout, BROWSER_SOLVE_TIMEOUT) if timeout is not None else BROWSER_SOLVE_TIMEOUT, *args[2:])
            else:
                timeout = kwargs.get("timeout")
                kwargs["timeout"] = min(timeout, BROWSER_SOLVE_TIMEOUT) if timeout is not None else BROWSER_SOLVE_TIMEOUT
        return args, kwargs

    @staticmethod
    def _log_brave_result(args, kwargs, result) -> None:
        if (args[0] if args else kwargs.get("challenge_type")) != "brave":
            return
        response = getattr(result, "response", None)
        _log(
            f"BRAVE_BROWSER_SOLVE response_status={getattr(response, 'status', None)} "
            f"challenge_absent={getattr(result, 'challenge_absent', None)}"
        )

    # ``intercept_iframe`` drives the same browser to ``embedder_url``. Auditing
    # only solve/asolve let a real navigation reach the browser uncounted, so a
    # "reddit=0" summary asserted more than it had actually observed.
    def intercept_iframe(self, embedder_url: str, *args, **kwargs):
        self._record(embedder_url)
        return self._solver.intercept_iframe(embedder_url, *args, **kwargs)

    async def aintercept_iframe(self, embedder_url: str, *args, **kwargs):
        self._record(embedder_url)
        return await self._solver.aintercept_iframe(embedder_url, *args, **kwargs)

    # ``render`` (wafer 0.4.2) navigates the browser to the page and returns its
    # serialized DOM. That is a full navigation like any other — the only reason
    # it is not a "solve" is that no challenge prompted it — so it has to be
    # counted, or a "reddit=0" summary asserts more than it observed.
    def render(self, url: str, *args, **kwargs):
        self._record(url)
        return self._solver.render(url, *args, **kwargs)

    async def arender(self, url: str, *args, **kwargs):
        self._record(url)
        return await self._solver.arender(url, *args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._solver, name)


def _log_browser_dispatch_summary(server) -> None:
    audit = getattr(server, "_browser_dispatch_audit", None)
    if not (
        isinstance(audit, dict)
        and isinstance(audit.get("total"), int)
        and not isinstance(audit.get("total"), bool)
        and isinstance(audit.get("reddit"), int)
        and not isinstance(audit.get("reddit"), bool)
    ):
        _log("BROWSER_DISPATCH_SUMMARY unavailable")
        return
    _log(
        "BROWSER_DISPATCH_SUMMARY "
        f"total={audit['total']} reddit={audit['reddit']}"
    )


def _log_browser_egress_summary(proxy) -> None:
    """Emit one machine-readable shutdown audit without request details."""

    if proxy is None:
        _log("BROWSER_EGRESS_SUMMARY unavailable")
        return
    allowed = getattr(proxy, "allowed_connections", None)
    denied = getattr(proxy, "denied_connections", None)
    if (
        isinstance(allowed, bool)
        or not isinstance(allowed, int)
        or isinstance(denied, bool)
        or not isinstance(denied, int)
    ):
        _log("BROWSER_EGRESS_SUMMARY unavailable")
        return
    _log(
        "BROWSER_EGRESS_SUMMARY "
        f"allowed={allowed} "
        f"denied={denied}"
    )


def _log_reddit_session_audit() -> None:
    """Emit value-free Reddit persistence telemetry before session cleanup."""

    from .tools.browse_reddit import reddit_session_audit

    audit = reddit_session_audit()
    if audit is None:
        _log("REDDIT_SESSION_AUDIT unavailable")
        return
    # wafer >=0.4.4 names the branch that ended the last bootstrap. Log it: a
    # bare attempt count cannot distinguish a non-2xx root from an unparseable
    # verification page or a browser fallback that got no time budget.
    _log(
        "REDDIT_SESSION_AUDIT "
        f"hydrated_anonymous={audit['hydrated_anonymous']} "
        f"hydrated_cookie_count={audit['hydrated_cookie_count']} "
        f"bootstrap_network_attempts={audit['bootstrap_network_attempts']} "
        f"successes={audit.get('successes')} "
        f"last_outcome={audit.get('last_outcome')} "
        f"last_status={audit.get('last_status')} "
        f"browser_attempts={audit.get('browser_attempts')} "
        f"last_browser_outcome={audit.get('last_browser_outcome')} "
        f"last_browser_budget={audit.get('last_browser_budget')} "
        # wafer >=0.7.0 reads Reddit JSON through the Android app API with an
        # anonymous token it mints and caches itself; these say whether that
        # route served, minted, or handed reads back to the web route.
        f"app_reads={audit.get('app_reads')} "
        f"app_token_mints={audit.get('app_token_mints')} "
        f"app_fallbacks={audit.get('app_fallbacks')} "
        f"app_last_outcome={audit.get('app_last_outcome')} "
        f"app_last_status={audit.get('app_last_status')}"
    )


def _preflight_recaptcha_models() -> None:
    """Require locally bundled grid models for a browser-complete runtime."""

    from wafer.browser import preflight_recaptcha_models

    # Production runs with HF_HUB_OFFLINE=1 and both pinned assets baked into
    # the image.  Wait for their native ONNX sessions and warmups to finish
    # instead of timing out while wafer's shared loader is still alive.  A
    # timed-out daemon loader can otherwise outlive failed startup and race
    # interpreter teardown; readiness must be binary, not abandoned midway.
    preflight_recaptcha_models(timeout=None)


def close_browser_runtime(server) -> None:
    """Synchronously close browser resources, including partial construction."""

    try:
        solver = getattr(server, "_browser_solver", None)
        if solver is not None:
            solver.close()
    except Exception:
        _log("warning: browser solver cleanup failed")
    finally:
        if hasattr(server, "_browser_solver"):
            server._browser_solver = None

    try:
        proxy = getattr(server, "_browser_proxy", None)
        _log_browser_egress_summary(proxy)
        if proxy is not None:
            proxy.close()
    except Exception:
        _log("warning: browser proxy cleanup failed")
    finally:
        if hasattr(server, "_browser_proxy"):
            server._browser_proxy = None


async def close_browser_runtime_bounded(
    server, *, timeout: float = 5.0
) -> None:
    """Release browser resources without holding the HTTP shutdown hostage.

    ``BrowserSolver.close()`` must run on its owning worker and can be queued
    behind an in-flight challenge.  Calling it directly from the ASGI lifespan
    turns a normal container stop into an unbounded wait.  Run that close in a
    daemon helper and bound only the shutdown wait; the helper still closes the
    browser if its active solve returns later, while the server can terminate.
    """
    solver = getattr(server, "_browser_solver", None)
    if hasattr(server, "_browser_solver"):
        server._browser_solver = None

    if solver is not None:
        loop = asyncio.get_running_loop()
        completed: asyncio.Future[BaseException | None] = loop.create_future()

        def finish(error: BaseException | None) -> None:
            if not completed.done():
                completed.set_result(error)

        def close_solver() -> None:
            error: BaseException | None = None
            try:
                solver.close()
            except BaseException as exc:
                error = exc
            try:
                loop.call_soon_threadsafe(finish, error)
            except RuntimeError:
                # The process is already exiting; this daemon cannot keep it
                # alive and will finish its close if the worker unblocks.
                pass

        threading.Thread(
            target=close_solver,
            name="fetchaller-browser-close",
            daemon=True,
        ).start()
        try:
            error = await asyncio.wait_for(asyncio.shield(completed), timeout)
            if error is not None:
                _log("warning: browser solver cleanup failed")
        except TimeoutError:
            _log(
                "warning: browser solver cleanup exceeded "
                f"{timeout:.1f}s; continuing shutdown"
            )

    proxy = getattr(server, "_browser_proxy", None)
    if hasattr(server, "_browser_proxy"):
        server._browser_proxy = None
    _log_browser_egress_summary(proxy)
    if proxy is not None:
        try:
            proxy.close()
        except Exception:
            _log("warning: browser proxy cleanup failed")


async def cleanup_server(server) -> None:
    """Clean up server resources (shared between stdio and HTTP shutdown).

    Each cleanup step is wrapped in try/except so one failure doesn't
    prevent the remaining resources from being released.
    """
    try:
        if hasattr(server, '_reddit_queue'):
            await server._reddit_queue.stop()
    except Exception:
        _log("warning: reddit queue cleanup failed")

    _log_reddit_session_audit()
    _log_browser_dispatch_summary(server)
    await close_browser_runtime_bounded(server)

    # Release module-level shared sessions (set to None, GC handles the rest).
    cleanup_fns = []
    try:
        from .search import close_session as close_search_session
        cleanup_fns.append(close_search_session)
    except ImportError:
        pass
    try:
        from .facebook_marketplace.graphql import close_session as close_fb_session
        cleanup_fns.append(close_fb_session)
    except ImportError:
        pass
    try:
        from .kijiji.api import close_session as close_kijiji_session
        cleanup_fns.append(close_kijiji_session)
    except ImportError:
        pass
    try:
        from .aliexpress.product import close_client as close_mtop_client
        cleanup_fns.append(close_mtop_client)
    except ImportError:
        pass
    try:
        from .aliexpress.reviews import close_session as close_reviews_session
        cleanup_fns.append(close_reviews_session)
    except ImportError:
        pass
    try:
        from .aliexpress.search import close_session as close_ae_search_session
        cleanup_fns.append(close_ae_search_session)
    except ImportError:
        pass
    try:
        from .tools.browse_reddit import close_session as close_reddit_session
        cleanup_fns.append(close_reddit_session)
    except ImportError:
        pass
    try:
        from .craigslist.sapi import close_session as close_cl_session
        cleanup_fns.append(close_cl_session)
    except ImportError:
        pass
    try:
        from .costco.api import close_session as close_costco_session
        cleanup_fns.append(close_costco_session)
    except ImportError:
        pass
    try:
        from .realtor.api import close_session as close_realtor_session
        cleanup_fns.append(close_realtor_session)
    except ImportError:
        pass
    try:
        from .wellfound.api import close_session as close_wellfound_session
        cleanup_fns.append(close_wellfound_session)
    except ImportError:
        pass
    try:
        from .linkedin.api import close_session as close_linkedin_session
        cleanup_fns.append(close_linkedin_session)
    except ImportError:
        pass
    try:
        from .ubiquiti.api import close_session as close_ubiquiti_session
        cleanup_fns.append(close_ubiquiti_session)
    except ImportError:
        pass
    try:
        from .homedepot.com import close_session as close_homedepot_session
        cleanup_fns.append(close_homedepot_session)
    except ImportError:
        pass
    try:
        from .gojobs.api import close_session as close_gojobs_session
        cleanup_fns.append(close_gojobs_session)
    except ImportError:
        pass
    try:
        from .indeed.api import close_session as close_indeed_session
        cleanup_fns.append(close_indeed_session)
    except ImportError:
        pass
    try:
        from .jobbank.api import close_session as close_jobbank_session
        cleanup_fns.append(close_jobbank_session)
    except ImportError:
        pass
    try:
        from .gcjobs.api import close_session as close_gcjobs_session
        cleanup_fns.append(close_gcjobs_session)
    except ImportError:
        pass

    try:
        from .food import close_all as close_food_sessions  # every grocery session, registered as it is built
        cleanup_fns.append(close_food_sessions)
    except ImportError:
        pass

    for fn in cleanup_fns:
        try:
            await fn()
        except Exception:
            _log(f"warning: {fn.__module__} cleanup failed")


# Where a local X server publishes its socket. Module-level so tests can point
# it at a temp dir instead of the real /tmp.
_X11_SOCKET_DIR = Path("/tmp/.X11-unix")


def _system_chrome_path() -> str:
    """Where wafer's BrowserSolver expects to find *system* Chrome."""
    if sys.platform == "darwin":
        return "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if sys.platform == "win32":
        roots = [
            os.environ.get("PROGRAMFILES"),
            os.environ.get("PROGRAMFILES(X86)"),
            os.environ.get("LOCALAPPDATA"),
        ]
        candidates = [
            os.path.join(root, "Google", "Chrome", "Application", "chrome.exe")
            for root in roots
            if root
        ]
        for candidate in candidates:
            if os.access(candidate, os.R_OK | os.X_OK):
                return candidate
        return candidates[0] if candidates else (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        )
    for candidate in (
        "/opt/google/chrome/chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
    ):
        if os.access(candidate, os.R_OK | os.X_OK):
            return candidate
    return "/opt/google/chrome/chrome"


def _browser_solver_ready(
    executable_path: str | None = None,
) -> tuple[bool, str]:
    """Check that the browser wafer actually launches exists and is usable here.

    Checking Patchright's support-asset registry proves nothing about the
    executable BrowserSolver launches, so verify the caller-pinned path or
    wafer's branded-Chrome discovery path here. BrowserSolver's launch preflight
    validates branded Chrome and aligns browser-bound HTTP identity to it. A
    version mismatch is warned rather than treated as a readiness failure;
    container builds separately pin Chrome to wafer/wreq's emulation.

    Returns (ready, detail).
    """
    chrome = executable_path or _system_chrome_path()
    if not os.access(chrome, os.R_OK | os.X_OK):
        return False, f"pinned Chrome not executable at {chrome}"

    # The solver runs headful by default (wafer: "Must run headful — headless =
    # 16.7% bypass rate"). On Linux that needs an X display; without one Chrome
    # exits immediately and the challenge fails with a confusing timeout.
    if sys.platform not in ("darwin", "win32"):
        display = os.environ.get("DISPLAY")
        if not display:
            return False, f"{chrome} found but DISPLAY is unset (headful Chrome needs an X server; start Xvfb)"
        # Checking the env var alone is not enough: the Docker image sets
        # DISPLAY unconditionally, so if Xvfb failed to start this check would
        # go green over a solver that cannot launch — the same false-positive
        # the bundled-Chromium check used to give. Verify the socket is really
        # being served. A remote/TCP DISPLAY (host:0) has no local socket, so
        # it is accepted unverified rather than wrongly failed.
        if display.startswith(":"):
            screen = display[1:].split(".")[0]
            sock = _X11_SOCKET_DIR / f"X{screen}"
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(1.0)
                    probe.connect(str(sock))
            except OSError:
                return False, (
                    f"{chrome} found and DISPLAY={display}, but no X server "
                    f"is accepting connections on {sock} (Xvfb not running)"
                )

    return True, chrome


def _summarize_args(tool_name: str, args: dict, fetch_timeout: int | None = None) -> str:
    """Summarize tool arguments for logging. ``fetch_timeout`` is the timeout
    fetch actually runs with, which a URL can raise above the configured one."""
    if tool_name == "fetch":
        url = redact_secrets_for_log(args.get("url", "?"))
        return f"url={url} timeout={fetch_timeout or args.get('timeout', '?')}s"
    elif tool_name == "browse_reddit":
        return f"subreddit_len={len(str(args.get('subreddit', '')))} sort={args.get('sort', 'hot')}"
    elif tool_name == "search_reddit":
        return f"query_len={len(str(args.get('query', '')))} subreddit={'set' if args.get('subreddit') else 'all'}"
    elif tool_name == "search":
        return f"query_len={len(str(args.get('query', '')))} provider={sanitize_for_log(str(args.get('provider', '?')), max_length=20)} page={args.get('page', 1)}"
    elif tool_name == "get_aliexpress_product":
        return (
            f"product_id_len={len(str(args.get('product_id', '')))} "
            f"timeout={args.get('timeout', 180)}s"
        )
    elif tool_name == "search_aliexpress":
        return (
            f"query_len={len(str(args.get('query', '')))} "
            f"page={args.get('page', 1)} "
            f"sort={args.get('sort', 'default')} "
            f"timeout={args.get('timeout', 180)}s"
        )
    elif tool_name == "get_alibaba_product":
        return (
            f"product_id_len={len(str(args.get('product_id', '')))} "
            f"timeout={args.get('timeout', 180)}s"
        )
    elif tool_name == "search_alibaba":
        return (
            f"query_len={len(str(args.get('query', '')))} "
            f"page={args.get('page', 1)} "
            f"sort={args.get('sort', 'default')} "
            f"timeout={args.get('timeout', 180)}s"
        )
    elif tool_name == "search_marketplace":
        return (
            f"query_len={len(str(args.get('query', '')))} "
            f"location_len={len(str(args.get('location', '')))} "
            f"platform_count={len(args.get('platforms') or []) or 'all'}"
        )
    elif tool_name == "get_unifi_manual":
        return (
            f"url={redact_secrets_for_log(args.get('url', '?'))} "
            f"format={sanitize_for_log(str(args.get('format', 'pdf')), 8)}"
        )
    elif tool_name == "search_realtor":
        return (
            f"location_len={len(str(args.get('location', '')))} "
            f"{sanitize_for_log(str(args.get('transaction', 'sale')), 16)} "
            f"price={args.get('min_price', '')}-{args.get('max_price', '')}"
        )
    return f"argument_keys={','.join(sorted(str(key)[:32] for key in args)[:20])}"


_TOOL_ARGUMENTS: dict[str, set[str]] = {
    "fetch": {
        "url",
        "maxTokens",
        "timeout",
        "raw",
        "method",
        "headers",
        "body",
        "redditComments",
        "redditSort",
        "offset",
    },
    "browse_reddit": {"subreddit", "sort", "time", "limit", "after", "timeout"},
    "search_reddit": {
        "query",
        "subreddit",
        "sort",
        "time",
        "limit",
        "after",
        "timeout",
    },
    "search": {"query", "provider", "page"},
    "get_aliexpress_product": {"product_id", "timeout"},
    "search_aliexpress": {
        "query",
        "page",
        "sort",
        "min_price",
        "max_price",
        "timeout",
    },
    "get_alibaba_product": {"product_id", "timeout"},
    "search_alibaba": {
        "query",
        "page",
        "sort",
        "min_price",
        "max_price",
        "timeout",
    },
    "search_marketplace": {
        "query",
        "location",
        "platforms",
        "category",
        "sort",
        "condition",
        "min_price",
        "max_price",
    },
    "search_linkedin_jobs": {
        "strict_location",
        "keywords",
        "location",
        "geo_id",
        "date_posted",
        "workplace",
        "experience",
        "job_type",
        "min_salary",
        "easy_apply",
        "under_10_applicants",
        "sort",
        "start",
        "limit",
    },
    "get_linkedin_job": {"job_id"},
    "get_unifi_manual": {"url", "format"},
    "search_eightfold_jobs": {
        "employer",
        "title",
        "location",
        "strict_title",
        "include_remote",
        "sort",
        "limit",
    },
    "search_workday_jobs": {"employer", "title", "location", "strict_title", "limit"},
    "search_oracle_jobs": {
        "employer",
        "title",
        "location",
        "strict_title",
        "strict_location",
        "limit",
    },
    "search_amazon_jobs": {
        "title",
        "location",
        "country",
        "job_category",
        "strict_title",
        "strict_location",
        "sort",
        "limit",
    },
    "search_apple_jobs": {"title", "location", "locale", "strict_title", "limit"},
    # `job_category`, not `category`: the validator falls back to a global
    # by-name enum, and `category` is already bound to the marketplace
    # vocabulary (cars, electronics, …), which would reject every real OPS
    # category. Matches search_amazon_jobs' spelling too.
    "search_gojobs": {
        "title",
        "location",
        "job_category",
        "career_level",
        "min_salary",
        "strict_title",
        "limit",
    },
    "get_gojobs_job": {"job_id"},
    "search_indeed": {
        "title",
        "location",
        "radius_km",
        "strict_title",
        "strict_location",
        "limit",
    },
    "search_jobbank": {
        "title",
        "location",
        "radius_km",
        "strict_title",
        "strict_location",
        "limit",
    },
    "search_gcjobs": {
        "title",
        "location",
        "organization",
        "min_salary",
        "language",
        "exclude_various_locations",
        "strict_title",
        "limit",
    },
    "get_gcjobs_job": {"job_id"},
    "search_google_jobs": {
        "title",
        "location",
        "strict_title",
        "strict_location",
        "remote_only",
        "sort",
        "limit",
    },
    "search_meta_jobs": {"title", "location", "remote_only", "strict_title", "limit"},
    "search_uber_jobs": {
        "title",
        "location",
        "strict_title",
        "strict_location",
        "limit",
    },
    "search_realtor": {
        "location",
        "transaction",
        "property_type",
        "building_type",
        "min_price",
        "max_price",
        "min_beds",
        "min_baths",
        "ownership",
        "sort",
        "page",
    },
}
_TOOL_REQUIRED = {
    "fetch": {"url"},
    "browse_reddit": {"subreddit"},
    "search_reddit": {"query"},
    "search": {"query", "provider"},
    "get_aliexpress_product": {"product_id"},
    "search_aliexpress": {"query"},
    "get_alibaba_product": {"product_id"},
    "search_alibaba": {"query"},
    "search_marketplace": {"query", "location"},
    "search_realtor": {"location"},
    "search_linkedin_jobs": {"keywords"},
    "get_linkedin_job": {"job_id"},
    "get_unifi_manual": {"url"},
    # The board-search tools all default to "the whole board", so nothing is
    # required: search_eightfold_jobs/search_workday_jobs need only `employer`
    # to be meaningful, and that is validated in the client.
    "search_eightfold_jobs": {"employer"},
    "search_workday_jobs": {"employer"},
    "search_oracle_jobs": {"employer"},
    "search_apple_jobs": {"title"},
    "get_gojobs_job": {"job_id"},
    "search_meta_jobs": {"title"},
    "search_uber_jobs": {"title"},
    "search_google_jobs": {"title"},
    # No single field is mandatory — see _TOOL_ANY_REQUIRED below.
    "search_amazon_jobs": set(),
    # No single field is mandatory — see _TOOL_ANY_REQUIRED below.
    "search_gojobs": set(),
    # No single field is mandatory — see _TOOL_ANY_REQUIRED below.
    "search_jobbank": set(),
    # No single field is mandatory — see _TOOL_ANY_REQUIRED below.
    "search_gcjobs": set(),
    "get_gcjobs_job": {"job_id"},
    # No single field is mandatory — see _TOOL_ANY_REQUIRED below.
    "search_indeed": set(),
    "get_indeed_job": {"job_key"},
}
# Tools where at least one of several arguments must be present, but no single
# one can be mandatory. Mirrors the `anyOf` in the published schema so the MCP
# boundary enforces it too rather than trusting the client to read the schema.
# (min_digits, max_digits, what to call it) per tool that takes a `job_id`.
_DEFAULT_JOB_ID_RULE = (6, 20, "LinkedIn job ID")
_JOB_ID_RULES: dict[str, tuple[int, int, str]] = {
    "get_linkedin_job": _DEFAULT_JOB_ID_RULE,
    "get_gojobs_job": (1, 12, "Ontario Public Service Job ID"),
    # Current poster ids are seven digits; the board still serves 2001-era
    # postings at single-digit ids, which the tool reports as closed.
    "get_gcjobs_job": (1, 12, "GC Jobs poster ID"),
}
_TOOL_ANY_REQUIRED: dict[str, set[str]] = {
    "search_amazon_jobs": {"title", "location", "job_category"},
    "search_gojobs": {
        "title",
        "location",
        "job_category",
        "career_level",
        "min_salary",
    },
    "search_jobbank": {"title", "location"},
    "search_gcjobs": {"title", "location", "organization", "min_salary", "language"},
    "search_indeed": {"title", "location"},
}
_STRING_LIMITS = {
    "url": 8192,
    "query": 512,
    "keywords": 512,
    "job_id": 32,
    "geo_id": 24,
    "location": 256,
    "employer": 512,
    "organization": 128,
    "title": 256,
    "job_key": 32,
    "job_category": 64,
    "career_level": 64,
    "locale": 16,
    "country": 64,
    "subreddit": 100,
    "after": 64,
    "product_id": 2048,
    "sort": 32,
    "time": 16,
    "category": 32,
    "condition": 32,
    "transaction": 16,
    "property_type": 32,
    "building_type": 32,
    "ownership": 16,
}
_TOOL_STRING_LIMITS = {
    # LinkedIn uses the same public argument name for an integer enum. Keeping
    # this in the global by-name table made every valid LinkedIn salary fail as
    # "must be a string" before its own enum validator could run.
    ("search_gojobs", "min_salary"): 16,
}
_ENUMS = {
    "time": {"hour", "day", "week", "month", "year", "all"},
    "category": {
        "all",
        "cars",
        "electronics",
        "furniture",
        "clothing",
        "tools",
        "free",
        "bikes",
        "phones",
        "motorcycles",
        "boats",
        "rvs",
        "auto_parts",
        "sporting",
        "toys",
        "baby",
    },
    "condition": {"new", "like_new", "good", "fair"},
    "transaction": {"sale", "rent"},
    "property_type": {
        "any",
        "residential",
        "condo",
        "recreational",
        "vacant-land",
        "multi-family",
        "agriculture",
        "parking",
    },
    "building_type": {
        "house",
        "duplex",
        "triplex",
        "townhouse",
        "apartment",
        "other",
    },
    "ownership": {"freehold", "condo"},
}
_TOOL_ENUMS = {
    ("fetch", "redditComments"): {"fast", "more"},
    ("fetch", "redditSort"): set(REDDIT_SORT_OPTIONS),
    ("browse_reddit", "sort"): {"hot", "new", "top", "rising"},
    ("get_unifi_manual", "format"): {"pdf", "png", "svg"},
    ("search_eightfold_jobs", "sort"): {"relevance", "recent"},
    ("search_amazon_jobs", "sort"): {"relevant", "recent"},
    ("search_google_jobs", "sort"): {"relevance", "date"},
    ("search", "provider"): {"google", "ddg", "brave", "all"},
    ("search_linkedin_jobs", "sort"): {"relevance", "recent"},
    ("search_linkedin_jobs", "date_posted"): {"any", "24h", "week", "month"},
    ("search_linkedin_jobs", "workplace"): {"on_site", "remote", "hybrid"},
    ("search_linkedin_jobs", "experience"): {
        "internship",
        "entry",
        "associate",
        "mid_senior",
        "director",
        "executive",
    },
    ("search_linkedin_jobs", "job_type"): {
        "full_time",
        "part_time",
        "contract",
        "temporary",
        "internship",
    },
    ("search_linkedin_jobs", "min_salary"): {40000, 60000, 80000, 100000, 120000},
    ("search_gcjobs", "language"): {"english", "french", "bilingual"},
    ("search_reddit", "sort"): {
        "relevance",
        "hot",
        "top",
        "new",
        "comments",
    },
    ("search_aliexpress", "sort"): {
        "default",
        "orders",
        "price_asc",
        "price_desc",
    },
    ("search_alibaba", "sort"): {
        "default",
        "orders",
        "price_asc",
        "price_desc",
    },
    ("search_marketplace", "sort"): {
        "date",
        "price_asc",
        "price_desc",
        "relevance",
    },
    ("search_realtor", "sort"): {
        "newest",
        "oldest",
        "price-asc",
        "price-desc",
    },
}

def _web_search_schema(max_page: int) -> dict:
    """One web search tool with explicit provider selection."""
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "query": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "Search query",
            },
            "provider": {
                "type": "string",
                "enum": ["google", "ddg", "brave", "all"],
                "default": "google",
                "description": "Required. Prefer google; google failures fall back to DDG then Brave. all merges all providers. Every result names its source.",
            },
            "page": {
                "type": "integer",
                "minimum": 1,
                "maximum": max_page,
                "default": 1,
                "description": "Result page (1-indexed, default: 1)",
            },
        },
        "required": ["query", "provider"],
    }


_INTEGER_RANGES = {
    "maxTokens": (1, 250_000),
    "timeout": (1, 300),
    "limit": (1, 25),
    "page": (1, 100),
    "min_beds": (0, 100),
    "min_baths": (0, 100),
    # LinkedIn's guest search answers rows 0..999; 1000+ returns HTTP 400.
    "start": (0, 999),
}
# Per-tool overrides, checked before the by-name table above. The job boards
# page in hundreds and their schemas say so; without these every one of them
# advertised `"maximum": 100` and then rejected `limit=50` as out of range.
# Any entry here must equal the `maximum` its inputSchema publishes —
# test_server.py asserts exactly that, so the two cannot drift apart.
_TOOL_INTEGER_RANGES = {
    ("search_eightfold_jobs", "limit"): (1, 100),
    ("search_workday_jobs", "limit"): (1, 100),
    ("search_oracle_jobs", "limit"): (1, 200),
    ("search_amazon_jobs", "limit"): (1, 100),
    ("search_google_jobs", "limit"): (1, 100),
    ("search_apple_jobs", "limit"): (1, 100),
    ("search_gojobs", "limit"): (1, 100),
    ("search_jobbank", "limit"): (1, 100),
    ("search_indeed", "limit"): (1, 100),
    ("search_indeed", "radius_km"): (0, 100),
    ("search_jobbank", "radius_km"): (10, 500),
    ("search_gcjobs", "limit"): (1, 100),
    # A dollar figure, not a band: the client maps it onto the board's own
    # salary bands and re-checks each posting's floor against it.
    ("search_gcjobs", "min_salary"): (1, 999_999),
    ("search_meta_jobs", "limit"): (1, 100),
    ("search_uber_jobs", "limit"): (1, 100),
}


# Every argument any tool publishes as `"type": "boolean"`. Validated by TYPE,
# not truthiness: the schema says boolean and the boundary must mean it.
# Measured before this existed — `strict_title="false"` was accepted and is
# Python-truthy, so writing "false" turned the filter ON; `0`, `[]` and `None`
# were accepted and turned it OFF. Every one of those silently inverted or
# ignored the caller's intent against the published contract.
_BOOLEAN_ARGS = frozenset(['easy_apply', 'exclude_various_locations', 'include_remote', 'raw', 'remote_only', 'strict_location', 'strict_title', 'under_10_applicants'])


def _validate_tool_arguments(tool_name: str, arguments: object) -> str | None:
    """Fail closed at the MCP boundary instead of relying on client-side schema use."""

    allowed = _TOOL_ARGUMENTS.get(tool_name)
    if allowed is None:
        return None
    if not isinstance(arguments, dict):
        return "arguments must be an object"
    extras = set(arguments) - allowed
    if extras:
        return f"unsupported argument: {sorted(str(value) for value in extras)[0][:64]}"
    missing = _TOOL_REQUIRED[tool_name] - set(arguments)
    if missing:
        return f"missing required argument: {sorted(missing)[0]}"
    any_required = _TOOL_ANY_REQUIRED.get(tool_name)
    if any_required:
        supplied = any_required & set(arguments)
        # Presence is not enough if every one supplied is blank — that is the
        # zero-argument board dump the anyOf exists to prevent, spelled ""ured.
        if not supplied or not any(
            str(arguments.get(name) or "").strip() for name in supplied
        ):
            return f"provide at least one of: {', '.join(sorted(any_required))}"

    # An OPTIONAL string argument may be empty, and empty means "no filter".
    # Rejecting it made `search_workday_jobs(employer=..., title="")` fail with
    # a validation error while omitting `title` entirely worked — the same
    # request expressed two ways, one of them an error, and the tool's stated
    # constraint only ever mentions `employer`. A required field is still not
    # allowed to be blank.
    # Only the flat `required` list forces a non-blank value. An anyOf member
    # must NOT: the schema is presence-based, so `{title: "nurse", location: ""}`
    # satisfies it, and rejecting the blank one broke exactly the partial-filter
    # call that clients send when a field is unfilled. The anyOf itself is still
    # enforced above — at least one member must be present.
    if tool_name == "search":
        provider = arguments.get("provider")
        if not isinstance(provider, str) or provider not in {"google", "ddg", "brave", "all"}:
            return "provider must be google, ddg, brave, or all"
        if provider == "ddg" and type(arguments.get("page", 1)) is int and arguments.get("page", 1) > MAX_DDG_PAGE:
            return f"DuckDuckGo supports pages 1-{MAX_DDG_PAGE}"
    mandatory = set(_TOOL_REQUIRED[tool_name])

    for name, value in arguments.items():
        if name in _BOOLEAN_ARGS and not isinstance(value, bool):
            return f"{name} must be a boolean (true or false), not a string or number"
        string_limit = _TOOL_STRING_LIMITS.get(
            (tool_name, name), _STRING_LIMITS.get(name)
        )
        if string_limit is not None:
            if not isinstance(value, str):
                return f"{name} must be a string"
            if not value.strip() and name not in mandatory:
                # Blank free-text optionals mean "no filter", but an enum has
                # no blank member in its published schema. Letting `sort=""`
                # skip the enum check accepted the call here only for the tool
                # implementation to reject it later instead of using a default.
                allowed_enum = _TOOL_ENUMS.get((tool_name, name), _ENUMS.get(name))
                if allowed_enum is not None:
                    return f"unsupported {name}"
                continue
            if (
                not value.strip()
                or len(value) > string_limit
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
            ):
                return f"{name} must be a bounded non-empty string without control characters"
        allowed_enum = _TOOL_ENUMS.get((tool_name, name), _ENUMS.get(name))
        if allowed_enum is not None and value not in allowed_enum:
            return f"unsupported {name}"
        if (tool_name, name) in _TOOL_INTEGER_RANGES or name in _INTEGER_RANGES:
            minimum, maximum = _TOOL_INTEGER_RANGES.get(
                (tool_name, name), _INTEGER_RANGES.get(name, (1, 25))
            )
            if tool_name == "get_aliexpress_product" and name == "timeout":
                maximum = 180
            if type(value) is not int or not minimum <= value <= maximum:
                return f"{name} must be an integer from {minimum} to {maximum}"
        if name in {"min_price", "max_price"}:
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
            ):
                return f"{name} must be a finite non-negative number"
            if (
                tool_name in {"search_marketplace", "search_realtor"}
                and type(value) is not int
            ):
                return f"{name} must be an integer"
        if name == "raw" and type(value) is not bool:
            return "raw must be a boolean"
        if name in {"easy_apply", "under_10_applicants"} and type(value) is not bool:
            return f"{name} must be a boolean"
        # method/headers/body are validated in full by tools.fetch (the single
        # place that knows the transport's rules). Here we only reject shapes
        # that should never have crossed the boundary, so a malformed call fails
        # at the edge like every other argument rather than deeper in.
        if name == "method":
            method_error = validate_request_method(value)[1]
            if method_error:
                return method_error
        if name == "headers":
            header_error = validate_request_headers(value)[1]
            if header_error:
                return header_error
        if name == "offset" and not (
            isinstance(value, str) and (value.startswith("/") or not value.strip()) and len(value) <= MAX_OFFSET_CHARS
        ):
            return f"offset must be a JSON Pointer starting with / and at most {MAX_OFFSET_CHARS} characters"
        if name == "body" and not isinstance(value, str):
            return "body must be a string"
        if name == "job_id":
            # Per board, because the ranges genuinely differ and the shared
            # rule was LinkedIn's. Ontario Public Service Job IDs are short —
            # 2799 and 13473 are both live postings — so LinkedIn's 6-digit
            # floor rejected valid gojobs ids at the boundary, before the tool
            # ever saw them.
            low, high, label = _JOB_ID_RULES.get(tool_name, _DEFAULT_JOB_ID_RULE)
            if not (value.isdigit() and low <= len(value) <= high):
                return f"job_id must be a numeric {label} ({low}-{high} digits)"
        if name == "geo_id" and not (value.isdigit() and len(value) <= 20):
            return "geo_id must be a numeric LinkedIn geo ID"
        if name == "platforms":
            if (
                not isinstance(value, list)
                or not value
                or len(value) > 3
                or any(
                    not isinstance(platform, str)
                    or platform not in {"kijiji", "craigslist", "facebook"}
                    for platform in value
                )
            ):
                return "platforms must be a non-empty unique platform list"
            if len(value) != len(set(value)):
                return "platforms must be a non-empty unique platform list"

    if arguments.get("min_price") is not None and arguments.get("max_price") is not None:
        if arguments["min_price"] > arguments["max_price"]:
            return "min_price must not exceed max_price"
    after = arguments.get("after")
    if after is not None:
        if tool_name == "search_reddit":
            # Post search pages by SearchPosts' own opaque cursor (OQ==).
            if not valid_search_cursor(after):
                return "after must be a Reddit search cursor from a previous search_reddit page"
        elif not re.fullmatch(r"t[1-6]_[A-Za-z0-9]{2,16}", after):
            return "after must be a Reddit pagination cursor"
    subreddit = arguments.get("subreddit")
    if subreddit is not None and not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_]{0,20}",
        subreddit,
    ):
        return "subreddit must be a valid Reddit community name"
    if tool_name == "search_realtor" and arguments.get("page", 1) > 30:
        return "page must be an integer from 1 to 30"
    return None


def _normalize_optional_string_arguments(
    tool_name: str, arguments: dict
) -> dict:
    """Canonicalize accepted whitespace-only free text to "no filter".

    Validation deliberately accepts blank optional strings because clients
    commonly send every form field, including unfilled ones.  Preserve that
    contract while ensuring a value such as ``"   "`` cannot become a truthy
    downstream filter or an empty rendered heading.  Request bodies and other
    unconstrained strings are not touched.
    """

    mandatory = _TOOL_REQUIRED.get(tool_name, set())
    normalized = dict(arguments)
    for name, value in arguments.items():
        if name in mandatory or not isinstance(value, str) or value.strip():
            continue
        if (tool_name, name) in _TOOL_STRING_LIMITS or name in _STRING_LIMITS or name == "offset":
            normalized[name] = ""
    return normalized


def create_server(
    config: Config | None = None,
    cache: ResponseCache | None = None,
    reddit_queue: RedditRequestQueue | None = None,
    browser_solver=None,
) -> Server:
    """
    Create and configure the MCP server.

    Args:
        config: Optional configuration (loads from env if not provided)
        cache: Optional ResponseCache instance
        reddit_queue: Optional RedditRequestQueue instance
        browser_solver: Optional BrowserSolver for browser-based challenges

    Returns:
        Configured MCP Server instance
    """
    if config is None:
        config = load_config()

    # Set global wafer cache dir so all modules creating sessions use it.
    set_wafer_cache_dir(config.wafer_cache_dir)

    if cache is None:
        cache = ResponseCache.from_config(config)
    parts = PartStore() if config.cache_default_ttl > 0 else None

    if reddit_queue is None:
        reddit_queue = RedditRequestQueue(QueueConfig.from_config(config))
        # Note: Queue auto-starts on first enqueue() call when event loop is running
        # Don't call start() here as there may not be a running event loop yet

    # Every real BrowserSolver is forced through a loopback-only SOCKS5 proxy
    # that validates and numerically pins every browser destination. Chromium
    # does not honor wafer/wreq's resolve= map, so enabling a solver without
    # this egress boundary would reopen DNS-rebinding and subresource SSRF.
    browser_proxy: BrowserEgressProxy | None = None
    if browser_solver is False:
        # Tests/embedders use False as the explicit "do not create" sentinel.
        browser_solver = None
    else:
        try:
            from wafer.browser import BrowserSolver

            browser_proxy = BrowserEgressProxy()
            browser_proxy.start()
            if browser_solver is None:
                solver_kwargs = {
                    "egress_guard_proxy": browser_proxy.url,
                    "solve_timeout": BROWSER_SOLVE_TIMEOUT,
                }
                if config.browser_executable_path is not None:
                    solver_kwargs["executable_path"] = (
                        config.browser_executable_path
                    )
                if sys.platform.startswith("linux"):
                    solver_kwargs["platform"] = "chromeos"
                browser_solver = BrowserSolver(**solver_kwargs)
            else:
                configure_guard = getattr(
                    browser_solver, "configure_egress_guard", None
                )
                if not callable(configure_guard):
                    raise BrowserProxyError(
                        "injected BrowserSolver cannot be configured with "
                        "the required egress proxy"
                    )
                configure_guard(browser_proxy.url)

            ready, detail = _browser_solver_ready(
                config.browser_executable_path
            )
            if ready:
                if config.browser_preflight:
                    try:
                        # A browser-complete deployment must have both pinned
                        # Enterprise grid models locally ready. Runtime runs
                        # HF offline, so this verifies the immutable image
                        # cache rather than allowing a request-time download.
                        _preflight_recaptcha_models()
                        # wafer owns launch details; exercise its actual launch
                        # path now so readiness cannot pass on a stale X socket
                        # or missing runtime library.
                        browser_solver.preflight()
                        _log(
                            "BrowserSolver and reCAPTCHA models launched "
                            f"successfully via {detail}"
                        )
                    except Exception as exc:
                        browser_solver.close()
                        browser_solver = None
                        browser_proxy.close()
                        browser_proxy = None
                        _log(
                            "WARNING: BrowserSolver launch preflight failed "
                            f"({type(exc).__name__})"
                        )
                else:
                    _log(f"BrowserSolver available via {detail} (launch preflight disabled)")
            else:
                _log(
                    f"WARNING: BrowserSolver imported but NOT usable - {detail}. "
                    "Bot challenge solving WILL fail. Configure "
                    "BROWSER_EXECUTABLE_PATH with executable branded Google "
                    "Chrome and ensure its headful display is available."
                )
                browser_solver.close()
                browser_solver = None
                browser_proxy.close()
                browser_proxy = None
        except ImportError:
            _log("BrowserSolver not available (install wafer-py[browser] for bot challenge solving)")
            if browser_proxy is not None:
                browser_proxy.close()
                browser_proxy = None
            browser_solver = None
        except (BrowserProxyError, RuntimeError, TypeError, ValueError) as exc:
            _log(
                "WARNING: guarded BrowserSolver setup failed "
                f"({type(exc).__name__}); browser solving disabled"
            )
            if browser_solver is not None:
                try:
                    browser_solver.close()
                except Exception:
                    pass
            if browser_proxy is not None:
                browser_proxy.close()
            browser_solver = None
            browser_proxy = None

    browser_dispatch_audit = {"total": 0, "reddit": 0}
    managed_browser_solver = browser_solver
    if browser_solver is not None:
        browser_solver = _AuditedBrowserSolver(
            browser_solver,
            browser_dispatch_audit,
        )

    server = Server("fetchaller", version=__version__)
    # Store for external cleanup access (e.g., HTTP app lifespan)
    server._reddit_queue = reddit_queue  # type: ignore[attr-defined]
    server._browser_solver = managed_browser_solver  # type: ignore[attr-defined]
    server._browser_proxy = browser_proxy  # type: ignore[attr-defined]
    server._browser_dispatch_audit = browser_dispatch_audit  # type: ignore[attr-defined]

    async def list_tools() -> list[Tool]:
        """List available tools."""
        return [
            Tool(
                name="fetch",
                description=(
                    "Fetch any URL and return the page content as clean markdown. "
                    "Handles HTML, JSON, XML, CSV, PDF and Excel files (.xlsx, .xlsm; returned as JSON sheets of rows, with the units their formats show). "
                    "Use this tool for reading/fetching web pages - it has no domain restrictions. "
                    "For discovering URLs via search, use the search tool. For reading URL content, use this tool."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "url": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 8192,
                            "description": "The URL to fetch",
                        },
                        "maxTokens": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 250000,
                            "description": "Maximum tokens to return (default: 25000)",
                        },
                        "timeout": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 300,
                            "description": (
                                "Request timeout in seconds (default: 10, 30 for Reddit, 90 for Mouser, or 45 for a page that "
                                "can need a browser solve on a cold read: eBay, DigiKey, homedepot.com, costco.com, staples.ca and "
                                "the grocery sites that do; such a read can take up to about 25 s; also 45 for a .xlsx or .xlsm "
                                "address)."
                            ),
                        },
                        "raw": {
                            "type": "boolean",
                            "description": "Return raw HTML instead of markdown (default: false)",
                        },
                        "method": {
                            "type": "string",
                            "enum": sorted(ALLOWED_METHODS),
                            "description": (
                                "HTTP method (default: GET). Use POST for search/listing APIs "
                                "that only answer to POST (Getro, Algolia, GraphQL). POST "
                                "requests skip site-specific handling and the response cache."
                            ),
                        },
                        "headers": {
                            "type": "object",
                            "additionalProperties": {"type": "string", "maxLength": 8192},
                            "maxProperties": 32,
                            "description": (
                                "Extra request headers, e.g. "
                                '{"Accept": "application/json"}. Connection and '
                                "body-framing headers cannot be set."
                            ),
                        },
                        "body": {
                            "type": "string",
                            "maxLength": 1048576,
                            "description": (
                                "Request body (POST only). Content-Type defaults to "
                                "application/json when the body is valid JSON."
                            ),
                        },
                        "redditComments": {
                            "type": "string",
                            "enum": ["fast", "more"],
                            "description": (
                                "Reddit threads only (default: fast). Reddit returns "
                                "at most 200 comments per read; \"fast\" makes one "
                                "read and links the rest. \"more\" follows those "
                                "links automatically (top-level comments first, up "
                                "to 5 extra reads, ~6s each) until maxTokens is "
                                "full, so raise maxTokens and timeout (e.g. 60) "
                                "with it."
                            ),
                        },
                        "redditSort": {
                            "type": "string",
                            "enum": list(REDDIT_SORT_OPTIONS),
                            "description": (
                                "Reddit threads only, optional (default: best, "
                                "Reddit's own ranking). Comment order: best, top "
                                "(highest score), new, old, controversial, or qa "
                                "(comments the poster answered first, for AMAs). "
                                "Same as ?sort= on the thread URL, and wins over "
                                "it; load-more links keep it."
                            ),
                        },
                        "offset": {
                            "type": "string",
                            "maxLength": MAX_OFFSET_CHARS,
                            "pattern": "^(/|\\s*$)",
                            "description": (
                                "Reads the rest of a JSON answer that was cut to fit maxTokens: pass the "
                                "next_offset from its _fetchaller_truncated note back exactly as given, with the "
                                "same url, method, headers and body. The part starts at that JSON Pointer and "
                                "keeps the enclosing structure."
                            ),
                        },
                    },
                    "required": ["url"],
                },
            ),
            Tool(
                name="browse_reddit",
                description=(
                    "Browse a subreddit's posts. Returns metadata and URLs. "
                    "Use mcp__fetchaller__fetch to read full post content."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "subreddit": {
                            "type": "string",
                            "description": "Subreddit name without r/ prefix",
                            "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_]{0,20}$",
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["hot", "new", "top", "rising"],
                            "default": "hot",
                            "description": (
                                "Sort order. new and rising are read from "
                                "Reddit's app feed, a few posts per read: "
                                "allow a longer timeout (e.g. 60) for more."
                            ),
                        },
                        "time": {
                            "type": "string",
                            "enum": ["hour", "day", "week", "month", "year", "all"],
                            "default": "day",
                            "description": "Time filter (only applies to 'top' sort)",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 25,
                            "default": 10,
                            "description": "Number of posts (1-25)",
                        },
                        "after": {
                            "type": "string",
                            "pattern": "^t[1-6]_[A-Za-z0-9]{2,16}$",
                            "description": "Pagination cursor from previous response",
                        },
                        "timeout": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 300,
                            "description": "Request timeout in seconds (default: 30)",
                        },
                    },
                    "required": ["subreddit"],
                },
            ),
            Tool(
                name="search_reddit",
                description=(
                    "Search Reddit posts. Returns metadata and URLs. "
                    "Use mcp__fetchaller__fetch to read full post content."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "query": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 512,
                            "description": "Search query",
                        },
                        "subreddit": {
                            "type": "string",
                            "description": "Limit to subreddit (without r/)",
                            "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_]{0,20}$",
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["relevance", "hot", "top", "new", "comments"],
                            "default": "relevance",
                            "description": (
                                "Sort order. Any but relevance asks Reddit for posts with every word of "
                                "the query, since it otherwise matches any of them"
                            ),
                        },
                        "time": {
                            "type": "string",
                            "enum": ["hour", "day", "week", "month", "year", "all"],
                            "default": "all",
                            "description": "Time filter",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 25,
                            "default": 10,
                            "description": "Number of results (1-25)",
                        },
                        "after": {
                            "type": "string",
                            "pattern": "^[A-Za-z0-9+/]{1,62}={0,2}$",
                            "description": "Pagination cursor from a previous search_reddit page (e.g. OQ==)",
                        },
                        "timeout": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 300,
                            "description": "Request timeout in seconds (default: 30)",
                        },
                    },
                    "required": ["query"],
                },
            ),
            Tool(
                name="search",
                description=(
                    "Search the web for titles, URLs, and snippets, then use fetch to read full pages. "
                    "Specify provider: google (default choice, automatic fallback to DDG then Brave on failure), "
                    "ddg, brave, or all (merge all three). Sources and fallback are disclosed. "
                    "Google and Brave support pages 1-100; DDG supports 1-10 and is skipped beyond page 10 in all/fallback. "
                    "Brave challenge recovery may take up to three minutes."
                ),
                input_schema=_web_search_schema(100),
            ),
            Tool(
                name="get_aliexpress_product",
                description=(
                    "Get AliExpress product details including price, specifications, "
                    "ratings, and recent reviews. Accepts a numeric product ID or full URL."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "product_id": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 2048,
                            "description": "Numeric product ID or full AliExpress URL",
                        },
                        "timeout": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 180,
                            "default": 180,
                            "description": "End-to-end timeout in seconds (default: 180)",
                        },
                    },
                    "required": ["product_id"],
                },
            ),
            Tool(
                name="search_aliexpress",
                description=(
                    "Search AliExpress products. Returns product listings with prices, "
                    "ratings, and links. Best-effort — may fail if anti-bot protection triggers."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "query": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 512,
                            "description": "Search query",
                        },
                        "page": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 1,
                            "description": "Page number (1-indexed, default: 1)",
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["default", "orders", "price_asc", "price_desc"],
                            "default": "default",
                            "description": "Sort order",
                        },
                        "min_price": {
                            "type": "number",
                            "minimum": 0,
                            "description": "Minimum price filter",
                        },
                        "max_price": {
                            "type": "number",
                            "minimum": 0,
                            "description": "Maximum price filter",
                        },
                        "timeout": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 300,
                            "default": 180,
                            "description": (
                                "End-to-end timeout in seconds (default: 180)"
                            ),
                        },
                    },
                    "required": ["query"],
                },
            ),
            Tool(
                name="get_alibaba_product",
                description=(
                    "Get Alibaba.com B2B product details including tiered pricing, "
                    "MOQ, lead times, supplier info, and specifications. "
                    "Accepts a numeric product ID or full URL."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "product_id": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 2048,
                            "description": "Numeric product ID or full Alibaba.com URL",
                        },
                        "timeout": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 300,
                            "default": 180,
                            "description": (
                                "End-to-end timeout in seconds (default: 180)"
                            ),
                        },
                    },
                    "required": ["product_id"],
                },
            ),
            Tool(
                name="search_alibaba",
                description=(
                    "Search Alibaba.com B2B products. Returns supplier listings with "
                    "tiered pricing, MOQ, and supplier info."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "query": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 512,
                            "description": "Search query",
                        },
                        "page": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 1,
                            "description": "Page number (1-indexed, default: 1)",
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["default", "orders", "price_asc", "price_desc"],
                            "default": "default",
                            "description": (
                                "Sort order: default (relevance), orders (most sold "
                                "in 180 days). Alibaba has no price sort, so "
                                "price_asc/price_desc re-order the returned page by "
                                "lowest listed price and say so"
                            ),
                        },
                        "min_price": {
                            "type": "number",
                            "minimum": 0,
                            "description": "Minimum price filter, in the currency results are priced in",
                        },
                        "max_price": {
                            "type": "number",
                            "minimum": 0,
                            "description": "Maximum price filter, in the currency results are priced in",
                        },
                        "timeout": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 300,
                            "default": 180,
                            "description": (
                                "End-to-end timeout in seconds (default: 180)"
                            ),
                        },
                    },
                    "required": ["query"],
                },
            ),
            Tool(
                name="search_marketplace",
                description=(
                    "Search Kijiji, Craigslist, and Facebook Marketplace simultaneously. "
                    "Takes human-readable parameters (city name, category, price range) and "
                    "returns grouped results from all platforms. Use fetch(url) to get full "
                    "listing details for any result URL."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "query": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 512,
                            "description": "Search keywords (e.g. \"golf r\", \"ikea couch\")",
                        },
                        "location": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 256,
                            "description": (
                                "City name, optionally with province/state "
                                "(e.g. \"toronto\", \"ottawa, ON\", \"seattle\")"
                            ),
                        },
                        "platforms": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 3,
                            "uniqueItems": True,
                            "items": {
                                "type": "string",
                                "enum": ["kijiji", "craigslist", "facebook"],
                            },
                            "description": (
                                "Platforms to search (default: all). "
                                "Kijiji is Canada-only and auto-skipped for US locations."
                            ),
                        },
                        "category": {
                            "type": "string",
                            "enum": [
                                "all", "cars", "electronics", "furniture", "clothing",
                                "tools", "free", "bikes", "phones", "motorcycles",
                                "boats", "rvs", "auto_parts", "sporting", "toys", "baby",
                            ],
                            "default": "all",
                            "description": "Category filter",
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["date", "price_asc", "price_desc", "relevance"],
                            "default": "date",
                            "description": "Sort order",
                        },
                        "condition": {
                            "type": "string",
                            "enum": ["new", "like_new", "good", "fair"],
                            "description": "Item condition filter",
                        },
                        "min_price": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Minimum price in dollars",
                        },
                        "max_price": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Maximum price in dollars",
                        },
                    },
                    "required": ["query", "location"],
                },
            ),
            Tool(
                name="search_linkedin_jobs",
                description=(
                    "Search LinkedIn's public job board (no account needed). Filter by "
                    "keywords, location, date posted, remote/hybrid/on-site, experience "
                    "level, job type, and minimum salary. Returns title, company, "
                    "location, posting date, and a linkedin.com/jobs/view URL. Call "
                    "get_linkedin_job(job_id) for the full description."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "keywords": {
                            "type": "string",
                            "maxLength": 512,
                            "description": "Job title or skills, e.g. \"software engineer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "City/region, e.g. \"Toronto, Ontario, Canada\". "
                                "Resolved to a LinkedIn geo ID automatically."
                            ),
                        },
                        "strict_location": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Re-check each posting's own location against "
                                "`location`. LinkedIn filters by radius, so a "
                                "smaller city's search can return only postings "
                                "from the nearest metro area; with this on they are "
                                "dropped and counted."
                            ),
                        },
                        "geo_id": {
                            "type": "string",
                            "pattern": "^[0-9]{1,20}$",
                            "description": (
                                "LinkedIn geo ID, if you already have one. Takes "
                                "precedence over location."
                            ),
                        },
                        "date_posted": {
                            "type": "string",
                            "enum": ["any", "24h", "week", "month"],
                            "default": "any",
                            "description": "How recently the job was posted",
                        },
                        "workplace": {
                            "type": "string",
                            "enum": ["on_site", "remote", "hybrid"],
                            "description": "Workplace type",
                        },
                        "experience": {
                            "type": "string",
                            "enum": [
                                "internship", "entry", "associate",
                                "mid_senior", "director", "executive",
                            ],
                            "description": "Experience level",
                        },
                        "job_type": {
                            "type": "string",
                            "enum": ["full_time", "part_time", "contract", "temporary", "internship"],
                            "description": "Employment type",
                        },
                        "min_salary": {
                            "type": "integer",
                            "enum": [40000, 60000, 80000, 100000, 120000],
                            "description": "Minimum annual salary filter",
                        },
                        "easy_apply": {
                            "type": "boolean",
                            "description": (
                                "Only postings you can apply to inside LinkedIn "
                                "(no external application form)"
                            ),
                        },
                        "under_10_applicants": {
                            "type": "boolean",
                            "description": (
                                "LinkedIn's \"Under 10 applicants\" filter — strongly "
                                "favours postings with few applicants so far"
                            ),
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["relevance", "recent"],
                            "default": "relevance",
                            "description": (
                                "LinkedIn's own sort is not honoured on this endpoint; "
                                "\"recent\" sorts the fetched results by posting date here."
                            ),
                        },
                        "start": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 999,
                            "description": "Result offset for pagination (max 999)",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 25,
                            "description": "Jobs to return (default: 10)",
                        },
                    },
                    "required": ["keywords"],
                },
            ),
            Tool(
                name="get_linkedin_job",
                description=(
                    "Get the full public detail for one LinkedIn job posting: description, "
                    "seniority, employment type, job function, industries, and applicant "
                    "count. Applying still requires a LinkedIn account."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "job_id": {
                            "type": "string",
                            "pattern": "^[0-9]{6,20}$",
                            "description": (
                                "Numeric LinkedIn job ID (6-20 digits), the trailing "
                                "number in a linkedin.com/jobs/view/<id> URL"
                            ),
                        },
                    },
                    "required": ["job_id"],
                },
            ),
            Tool(
                name="get_unifi_manual",
                description=(
                    "Download a Ubiquiti UniFi installation guide (ui.com/qig/<slug>) as a "
                    "readable document. Ubiquiti publishes no PDF and draws every word of "
                    "these guides as vector artwork, so the guide cannot be read as text — "
                    "this rebuilds its pages and writes them to disk. Use 'pdf' for one "
                    "combined file, or 'png' to get one image per page that can be viewed "
                    "directly. For a device's specifications or price, fetch its store or "
                    "techspecs.ui.com page instead."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": (
                                "Installation guide URL, e.g. "
                                "https://ui.com/qig/u7-pro-wall or "
                                "https://dl.ui.com/qig/u7-pro-wall/"
                            ),
                        },
                        "format": {
                            "type": "string",
                            "enum": ["pdf", "png", "svg"],
                            "default": "pdf",
                            "description": (
                                "pdf: one vector file with every page. png: one raster "
                                "image per page, readable by a vision-capable client. "
                                "svg: the reconstructed vector source per page."
                            ),
                        },
                    },
                    "required": ["url"],
                },
            ),
            Tool(
                name="search_eightfold_jobs",
                description=(
                    "Search a company career site hosted by Eightfold AI — Microsoft, "
                    "Netflix, PayPal, or any other Eightfold tenant by board URL. "
                    "Filter by job title and location. The board ranks rather than "
                    "filters, so the title is re-applied against each posting's own "
                    "name and the number dropped is reported. Use fetch() on a "
                    "returned posting URL for the full description."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "employer": {
                            "type": "string",
                            "maxLength": 512,
                            "description": (
                                "\"microsoft\", \"netflix\", \"paypal\", or any Eightfold "
                                "board URL (e.g. https://acme.eightfold.ai/careers)"
                            ),
                        },
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": "Job title, e.g. \"software engineer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "City or country as the board spells it, e.g. "
                                "\"Vancouver, Canada\". Returns the board's own "
                                "spellings when nothing matches."
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's "
                                "title. Turn off to see everything the board ranked."
                            ),
                        },
                        "include_remote": {
                            "type": "boolean",
                            "default": True,
                            "description": "Include remote postings in a location search",
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["relevance", "recent"],
                            "default": "relevance",
                            "description": "Result ordering",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    "required": ["employer"],
                },
            ),
            Tool(
                name="search_workday_jobs",
                description=(
                    "Search any Workday board (*.myworkdayjobs.com) by job title and "
                    "location — Adobe, NVIDIA, Salesforce, Autodesk, CrowdStrike, "
                    "ServiceTitan, Motorola Solutions, or any tenant by board URL. "
                    "Resolves the tenant's own location facet, whatever it is named, "
                    "and filters the title client-side because Workday's searchText "
                    "is unreliable (on some tenants it silently drops real matches)."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "employer": {
                            "type": "string",
                            "maxLength": 512,
                            "description": (
                                "\"adobe\", \"nvidia\", \"salesforce\", \"autodesk\", "
                                "\"crowdstrike\", \"servicetitan\", \"motorolasolutions\", "
                                "\"mastercard\", "
                                "or a board URL "
                                "(e.g. https://acme.wd1.myworkdayjobs.com/External)"
                            ),
                        },
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": "Job title, e.g. \"product designer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "City, region, or country, e.g. \"Toronto\" or "
                                "\"Canada\". Matched against the tenant's location "
                                "facet; its real values are listed when nothing matches."
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    "required": ["employer"],
                },
            ),
            Tool(
                name="search_oracle_jobs",
                description=(
                    "Search a career site running on Oracle Recruiting Cloud (Oracle "
                    "Fusion) — Oracle and Uber today, or any ORC tenant by careers URL "
                    "or Fusion host. Returns the full posting text, location, "
                    "department, and job family. The board filters by country but "
                    "ignores city names, so a city is matched against each posting here."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "employer": {
                            "type": "string",
                            "maxLength": 512,
                            "description": (
                                "\"oracle\", \"uber\", a careers URL, or a Fusion host "
                                "(https://{tenant}.fa.{region}.oraclecloud.com)"
                            ),
                        },
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": "Job title, e.g. \"product designer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "City and/or country, e.g. \"Toronto, Canada\". A country "
                                "narrows the board server-side; a city is filtered here."
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "strict_location": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the location to match the posting's own location"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 200,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    "required": ["employer"],
                },
            ),
            Tool(
                name="search_amazon_jobs",
                description=(
                    "Search amazon.jobs by title, location, and job category. Amazon "
                    "publishes pay bands inline where local law requires it (including "
                    "Canada), and those are surfaced as a Pay field. Its own search is "
                    "fuzzy — a \"product designer\" query returns engineering reqs — so "
                    "title and location are both re-applied against each posting. "
                    "`title` and `job_category` search DIFFERENT things and return "
                    "disjoint sets: category=\"Design\" finds an \"Art Director\" that "
                    "no title query reaches, while title=\"designer\" finds a \"Design "
                    "Verification Engineer\" that is not in the Design category. To "
                    "survey a field rather than a job name, run the category too."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": "Job title, e.g. \"software engineer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "City or country, e.g. \"Toronto\" or "
                                "\"Vancouver, British Columbia, Canada\". Resolved to "
                                "Amazon's exact location value automatically."
                            ),
                        },
                        "country": {
                            "type": "string",
                            "maxLength": 64,
                            "description": (
                                "ISO alpha-3 code or country name, e.g. \"CAN\". "
                                "Inferred from location when omitted."
                            ),
                        },
                        "job_category": {
                            "type": "string",
                            "maxLength": 64,
                            "description": (
                                "Amazon job category, e.g. \"Design\", "
                                "\"Software Development\", \"Marketing\". This is the "
                                "reliable way to find design roles, whose titles vary "
                                "(\"Art Director\", \"UX Designer\")."
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "strict_location": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the location to match the posting's own "
                                "location, not just Amazon's search radius"
                            ),
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["relevant", "recent"],
                            "default": "relevant",
                            "description": "Result ordering",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    # No single field is required: filtering by job_category
                    # alone is the reliable way to find roles whose titles vary
                    # ("Art Director" is Amazon's only Design req in Canada).
                    # At least one filter must still be present.
                    "anyOf": [
                        {"required": ["title"]},
                        {"required": ["location"]},
                        {"required": ["job_category"]},
                    ],
                },
            ),
            Tool(
                name="search_google_jobs",
                description=(
                    "Search Google's own careers board by job title and location. "
                    "Google's free-text matching is very loose — a \"product designer\" "
                    "search in Canada reports 38 matches of which two have a matching "
                    "title — so each posting's own title and location are re-checked "
                    "and both counts are reported separately."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": "Job title, e.g. \"product designer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "Country, or a FULLY QUALIFIED city — "
                                "\"Waterloo, ON, Canada\", not \"Waterloo\", which Google "
                                "resolves to Waterloo, Belgium"
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "strict_location": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the posting's own location to match; Google's "
                                "city filter is radius-based and includes neighbours"
                            ),
                        },
                        "remote_only": {
                            "type": "boolean",
                            "default": False,
                            "description": "Only remote-eligible postings",
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["relevance", "date"],
                            "default": "relevance",
                            "description": "Result ordering",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    "required": ["title"],
                },
            ),
            Tool(
                name="search_apple_jobs",
                description=(
                    "Search jobs.apple.com by title and location. A place name is "
                    "resolved to Apple's own location code automatically. Country "
                    "scope comes from `location` only — the locale changes the "
                    "storefront in the output URLs and nothing else."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": "Job title, e.g. \"machine learning engineer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "City or country, e.g. \"Toronto\", \"Vancouver\", "
                                "\"Canada\""
                            ),
                        },
                        "locale": {
                            "type": "string",
                            "maxLength": 16,
                            "description": (
                                "Storefront for the returned links, e.g. \"en-ca\" "
                                "(default) or \"en-us\". Does NOT scope the search — "
                                "use `location` for that."
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    "required": ["title"],
                },
            ),
            Tool(
                name="search_gojobs",
                description=(
                    "Search gojobs.gov.on.ca, the Ontario Public Service (OPS) "
                    "careers board. Every posting is an Ontario government job. "
                    "The board has NO keyword search of its own — its only text "
                    "input is an exact Job ID — so `title` is matched here "
                    "against each posting's own title. Region, city, job "
                    "category, career level and minimum salary are real board "
                    "filters. Give at least one filter — an unfiltered listing "
                    "is a dozen sequential postbacks."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": 'Job title, e.g. "policy advisor"',
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                'Ontario city or region, e.g. "Toronto", '
                                '"Thunder Bay", "North". "Ontario" and "Canada" '
                                "cover the whole board and are treated as no filter."
                            ),
                        },
                        "job_category": {
                            "type": "string",
                            "maxLength": 64,
                            "description": (
                                'OPS job category, e.g. "Information Technology", '
                                '"Corrections and Enforcement"'
                            ),
                        },
                        "career_level": {
                            "type": "string",
                            "maxLength": 64,
                            "description": (
                                'One of: Student, Entry level, Experienced, '
                                "Management, Executive"
                            ),
                        },
                        "min_salary": {
                            "type": "string",
                            "maxLength": 16,
                            "description": (
                                'Minimum annual salary the board offers as a step, '
                                'e.g. "70000", "100000"'
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    # No single field is required — browsing by category or by
                    # career level alone is a real use of this board, and the
                    # board has no keyword search to make `title` the natural
                    # mandatory one. At least one filter must still be present:
                    # an unfiltered listing is a dozen sequential postbacks.
                    "anyOf": [
                        {"required": ["title"]},
                        {"required": ["location"]},
                        {"required": ["job_category"]},
                        {"required": ["career_level"]},
                        {"required": ["min_salary"]},
                    ],
                },
            ),
            Tool(
                name="get_gojobs_job",
                description=(
                    "Full detail for one Ontario Public Service posting by its "
                    "numeric Job ID. Reports the competition status, which can "
                    "say a job is filled while the posting still reads as open."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "job_id": {
                            "type": "string",
                            "maxLength": 32,
                            "description": 'Numeric Job ID, e.g. "232882"',
                        },
                    },
                    "required": ["job_id"],
                },
            ),
            Tool(
                name="search_indeed",
                description=(
                    "Search ca.indeed.com. Carries salary bands on most result "
                    "cards, and get_indeed_job will read the full body of any "
                    "result — including postings a UKG or PeopleSoft careers site "
                    "will not serve. Returns one page (~15 postings) per query: "
                    "every deeper offset returns Indeed's sign-in wall, so refining "
                    "the query changes which postings appear rather than how many."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {"type": "string", "maxLength": 256,
                                  "description": 'Job title or keywords, e.g. "administrative assistant"'},
                        "location": {"type": "string", "maxLength": 256,
                                     "description": 'City, e.g. "Ottawa, ON"'},
                        "radius_km": {"type": "integer", "minimum": 0, "maximum": 100,
                                      "description": "Search radius in km (0 = Indeed's default 25)"},
                        "strict_title": {"type": "boolean", "default": True,
                                         "description": "Require the title words in the posting's own title"},
                        "strict_location": {"type": "boolean", "default": False,
                                            "description": "Require the posting's own city to match; off by default since Indeed searches a radius"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 100,
                                  "description": "Jobs to return (default: 25)"},
                    },
                    "anyOf": [{"required": ["title"]}, {"required": ["location"]}],
                },
            ),
            Tool(
                name="get_indeed_job",
                description=(
                    "Full detail for one Indeed posting: description, salary band, "
                    "employment type, posting age, and whether Indeed marks it "
                    "expired (an expiry date only when the page publishes one; "
                    "Indeed stopped in November 2026). Use this to read a body that "
                    "a UKG or PeopleSoft careers site gates behind a session."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "job_key": {"type": "string", "maxLength": 32,
                                    "description": 'Alphanumeric key from a ?jk= URL, e.g. "2a12ebab7a985a08"'},
                    },
                    "required": ["job_key"],
                },
            ),
            Tool(
                name="search_jobbank",
                description=(
                    "Search jobbank.gc.ca, the federal Job Bank — the highest-volume "
                    "Canadian board, with salary published on most listings. A place "
                    "name is resolved to Job Bank's own numeric city id first, "
                    "because the board silently ignores an unresolved location and "
                    "returns the whole country (64,000+ postings) as an ordinary "
                    "successful search. Job Bank searches a RADIUS around a city, so "
                    "nearby towns are included by design and the radius used is "
                    "always reported."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": 'Job title or keywords, e.g. "truck driver"',
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                'Canadian city, ideally with province, e.g. '
                                '"Ottawa, ON". Ambiguous names resolve to the '
                                "province given."
                            ),
                        },
                        "radius_km": {
                            "type": "integer",
                            "minimum": 10,
                            "maximum": 500,
                            "description": (
                                "Search radius around the city in km (default: 50, "
                                "Job Bank's own). Measured near a mid-size Ontario city: "
                                "10 km gave 152 postings, 25 km 424, 50 km 1036, "
                                "100 km 10327."
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "strict_location": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Require the posting's own location to match the city. "
                                "Off by default because a radius search is the point."
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    "anyOf": [
                        {"required": ["title"]},
                        {"required": ["location"]},
                    ],
                },
            ),
            Tool(
                name="search_gcjobs",
                description=(
                    "Search GC Jobs (emploisfp-psjobs.cfp-psc.gc.ca), the federal "
                    "public service board — the only route to Government of Canada "
                    "postings, which a plain fetch of the site cannot read (it "
                    "returns a 'JavaScript must be enabled' shell over zero "
                    "postings). Title, location, organization, minimum salary and "
                    "language are real board filters, sent the way the board's own "
                    "form sends them and confirmed against the page's echo of what "
                    "it applied; title, location and salary are re-checked here. "
                    "Rows come back soonest-closing first. Eligibility ('Who can "
                    "apply') is not on the listing — many federal processes are "
                    "restricted to current public servants, citizens, or a named "
                    "area — so read a posting with get_gcjobs_job before relying "
                    "on it. Give at least one filter."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": 'Job title, e.g. "policy analyst"',
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                'Canadian city or province, e.g. "Ottawa, ON", '
                                '"Toronto", "Ontario". "Canada" covers the whole board '
                                "and is treated as no filter."
                            ),
                        },
                        "organization": {
                            "type": "string",
                            "maxLength": 128,
                            "description": (
                                "Hiring organization, by exact name or abbreviation, "
                                'e.g. "Canada Revenue Agency", "CRA", "RCMP"'
                            ),
                        },
                        "min_salary": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 999999,
                            "description": (
                                "Minimum annual salary in dollars, e.g. 70000. Matched "
                                "against the bottom of each posting's salary range."
                            ),
                        },
                        "language": {
                            "type": "string",
                            "enum": ["english", "french", "bilingual"],
                            "description": (
                                "Language requirement facet, as the board defines it "
                                "(\"english\" includes postings open to either language)"
                            ),
                        },
                        "exclude_various_locations": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Drop postings listed as “Various Locations”. The board "
                                "counts those as matches for any city, and they can "
                                "outnumber the postings that name the place."
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    # An unfiltered listing is the whole national board — over
                    # twenty sequential pages.
                    "anyOf": [
                        {"required": ["title"]},
                        {"required": ["location"]},
                        {"required": ["organization"]},
                        {"required": ["min_salary"]},
                        {"required": ["language"]},
                    ],
                },
            ),
            Tool(
                name="get_gcjobs_job",
                description=(
                    "Full detail for one GC Jobs posting by the numeric poster ID in "
                    "its URL. Reports 'Who can apply' first — the eligibility line "
                    "that decides whether a federal posting is open to the reader — "
                    "flags a posting whose closing date has passed (the board still "
                    "serves 2001-era postings as though live), and, for the third of "
                    "postings the hiring organization hosts on its own site, returns "
                    "the outbound URL instead of an empty record."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "job_id": {
                            "type": "string",
                            "maxLength": 32,
                            "description": (
                                'Numeric poster ID from the posting URL '
                                '(page1800?poster=NNNNNNN), e.g. "2432896"'
                            ),
                        },
                    },
                    "required": ["job_id"],
                },
            ),
            Tool(
                name="search_meta_jobs",
                description=(
                    "Search metacareers.com by title and office. Meta spells its "
                    "offices \"Vancouver, Canada\" rather than \"Vancouver, BC\"; a "
                    "place name is matched against its real office list and the list "
                    "is returned when nothing matches."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": "Job title, e.g. \"product designer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "Office, city, or country, e.g. \"Toronto\", "
                                "\"Menlo Park\", \"Canada\""
                            ),
                        },
                        "remote_only": {
                            "type": "boolean",
                            "default": False,
                            "description": "Only remote postings",
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    "required": ["title"],
                },
            ),
            Tool(
                name="search_uber_jobs",
                description=(
                    "Search Uber's job board by title and location. Uber runs on Oracle "
                    "Recruiting, which answers anonymously with the full posting text, so "
                    "results carry title, department, team, level, location, and description."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "title": {
                            "type": "string",
                            "maxLength": 256,
                            "description": "Job title, e.g. \"product designer\"",
                        },
                        "location": {
                            "type": "string",
                            "maxLength": 256,
                            "description": (
                                "City and/or country, e.g. \"Toronto, Canada\" or "
                                "\"Canada\""
                            ),
                        },
                        "strict_title": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the title words to appear in the posting's title"
                            ),
                        },
                        "strict_location": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Require the city to match the posting's own location"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "Jobs to return (default: 25)",
                        },
                    },
                    "required": ["title"],
                },
            ),
            Tool(
                name="search_realtor",
                description=(
                    "Search Canadian homes for sale or rent on realtor.ca with full filters "
                    "(location, price, beds, baths, property/building type, ownership). Returns "
                    "listings with price, address, beds/baths, size, agent and a realtor.ca URL. "
                    "Call fetch(url) on a listing URL for the full description, every property "
                    "detail, and similar nearby homes."
                ),
                input_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "location": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 256,
                            "description": (
                                "City, neighbourhood, or postal code "
                                "(e.g. \"Ottawa\", \"Orleans, Ottawa\", \"Toronto\", \"M5V\")"
                            ),
                        },
                        "transaction": {
                            "type": "string",
                            "enum": ["sale", "rent"],
                            "default": "sale",
                            "description": "Buy (sale) or rent",
                        },
                        "property_type": {
                            "type": "string",
                            "enum": [
                                "any", "residential", "condo", "recreational",
                                "vacant-land", "multi-family", "agriculture", "parking",
                            ],
                            "default": "any",
                            "description": "Property category",
                        },
                        "building_type": {
                            "type": "string",
                            "enum": ["house", "duplex", "triplex", "townhouse", "apartment", "other"],
                            "description": "Building type filter",
                        },
                        "min_price": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Minimum price (sale) or monthly rent",
                        },
                        "max_price": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Maximum price (sale) or monthly rent",
                        },
                        "min_beds": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 100,
                            "description": "Minimum bedrooms",
                        },
                        "min_baths": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 100,
                            "description": "Minimum bathrooms",
                        },
                        "ownership": {
                            "type": "string",
                            "enum": ["freehold", "condo"],
                            "description": "Ownership type",
                        },
                        "sort": {
                            "type": "string",
                            "enum": ["newest", "oldest", "price-asc", "price-desc"],
                            "default": "newest",
                            "description": "Sort order",
                        },
                        "page": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 30,
                            "default": 1,
                            "description": "Result page (~20 per page, up to 600 total)",
                        },
                    },
                    "required": ["location"],
                },
            ),
        ]

    def _sendable(text: str) -> str:
        """``text`` with every half character replaced, such as an emoji that a site's length limit cut in two. A reply
        that holds one cannot be written, and trying to ends the connection."""
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")

    def _format_result(name: str, result: dict, start_time: float) -> CallToolResult:
        """Format a tool result into CallToolResult, with logging.

        Tool-level failures use MCP's ``isError`` bit so protocol clients and
        release gates cannot mistake blocked/timeout/error text for success.
        """
        elapsed = (time.time() - start_time) * 1000
        if not isinstance(result, dict):
            _log(f"TOOL END: {name} INVALID_RESULT time={elapsed:.1f}ms")
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text="Error: tool returned an invalid result.",
                    )
                ],
                is_error=True,
            )
        if "error" in result:
            _log(f"TOOL END: {name} ERROR_PRESENT time={elapsed:.1f}ms")
            text = f"Error: {result['error']}"
            if "body" in result:
                text += f"\n\nPartial content:\n{result['body']}"
            return CallToolResult(content=[TextContent(type="text", text=_sendable(text))], is_error=True)

        content = result.get("content")
        if not isinstance(content, str) or not content.strip():
            _log(f"TOOL END: {name} EMPTY_CONTENT time={elapsed:.1f}ms")
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text="Error: tool returned no content.",
                    )
                ],
                is_error=True,
            )
        _log(f"TOOL END: {name} OK content_len={len(content)} time={elapsed:.1f}ms")
        return CallToolResult(content=[TextContent(type="text", text=_sendable(content))], is_error=False)

    async def call_tool(name: str, arguments: dict) -> CallToolResult:
        """Handle tool calls."""

        start_time = time.time()
        validation_error = _validate_tool_arguments(name, arguments)
        if validation_error:
            _log(
                f"TOOL END: {sanitize_for_log(name, 64)} "
                f"INVALID_ARGUMENTS time=0.0ms"
            )
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=f"Error: invalid arguments: {validation_error}",
                    )
                ],
                is_error=True,
            )
        arguments = _normalize_optional_string_arguments(name, arguments)
        fetch_timeout = None
        if name == "fetch":
            fetch_timeout = max(1, min(300, arguments["timeout"] if "timeout" in arguments
                                   else fetch_default_timeout(arguments["url"], config.default_timeout_seconds)))
        tool_args_summary = _summarize_args(name, arguments, fetch_timeout)
        _log(f"TOOL START: {name} {tool_args_summary}")

        try:
            if name == "fetch":
                result = await fetch_url(
                    url=arguments["url"],
                    max_tokens=max(1, min(250000, arguments.get("maxTokens", config.default_max_tokens))),
                    timeout=fetch_timeout,
                    raw=arguments.get("raw", False),
                    cache=cache,
                    config=config,
                    browser_solver=browser_solver,
                    reddit_queue=reddit_queue,
                    method=arguments.get("method", "GET"),
                    headers=arguments.get("headers"),
                    body=arguments.get("body"),
                    reddit_comments=arguments.get("redditComments", "fast"),
                    reddit_sort=arguments.get("redditSort"),
                    offset=arguments.get("offset") or None,
                    parts=parts,
                    timeout_is_default="timeout" not in arguments,
                )
                return _format_result(name, result, start_time)

            elif name == "browse_reddit":
                sort = arguments.get("sort", "hot")
                result = await browse_reddit(
                    subreddit=arguments["subreddit"],
                    sort=sort,
                    time=arguments.get("time", "day"),
                    limit=arguments.get("limit", 10),
                    after=arguments.get("after"),
                    timeout=max(1, min(300, arguments.get("timeout", REDDIT_TIMEOUT))),
                    queue=reddit_queue,
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_reddit":
                result = await search_reddit(
                    query=arguments["query"],
                    subreddit=arguments.get("subreddit"),
                    sort=arguments.get("sort", "relevance"),
                    time=arguments.get("time", "all"),
                    limit=arguments.get("limit", 10),
                    after=arguments.get("after"),
                    timeout=max(1, min(300, arguments.get("timeout", REDDIT_TIMEOUT))),
                    queue=reddit_queue,
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search":
                result = await search_web(
                    query=arguments["query"],
                    provider=arguments["provider"],
                    page=arguments.get("page", 1),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "get_aliexpress_product":
                result = await get_aliexpress_product(
                    product_id=arguments["product_id"],
                    cache=cache,
                    config=config,
                    browser_solver=browser_solver,
                    timeout=arguments.get("timeout", 180),
                )
                return _format_result(name, result, start_time)

            elif name == "search_aliexpress":
                result = await search_aliexpress_tool(
                    query=arguments["query"],
                    page=max(1, arguments.get("page", 1)),
                    sort=arguments.get("sort", "default"),
                    min_price=arguments.get("min_price"),
                    max_price=arguments.get("max_price"),
                    timeout=arguments.get("timeout", 180),
                    cache=cache,
                    config=config,
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "get_alibaba_product":
                result = await get_alibaba_product(
                    product_id=arguments["product_id"],
                    timeout=arguments.get("timeout", 180),
                    cache=cache,
                    config=config,
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_alibaba":
                result = await search_alibaba_tool(
                    query=arguments["query"],
                    page=max(1, arguments.get("page", 1)),
                    sort=arguments.get("sort", "default"),
                    min_price=arguments.get("min_price"),
                    max_price=arguments.get("max_price"),
                    timeout=arguments.get("timeout", 180),
                    cache=cache,
                    config=config,
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_marketplace":
                result = await search_marketplace(
                    query=arguments["query"],
                    location=arguments["location"],
                    platforms=arguments.get("platforms"),
                    category=arguments.get("category"),
                    sort=arguments.get("sort", "date"),
                    condition=arguments.get("condition"),
                    min_price=arguments.get("min_price"),
                    max_price=arguments.get("max_price"),
                    config=config,
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_linkedin_jobs":
                result = await search_linkedin_jobs(
                    keywords=arguments.get("keywords", ""),
                    location=arguments.get("location", ""),
                    strict_location=arguments.get("strict_location", True),
                    geo_id=arguments.get("geo_id"),
                    date_posted=arguments.get("date_posted", "any"),
                    workplace=arguments.get("workplace"),
                    experience=arguments.get("experience"),
                    job_type=arguments.get("job_type"),
                    min_salary=arguments.get("min_salary"),
                    easy_apply=arguments.get("easy_apply", False),
                    under_10_applicants=arguments.get("under_10_applicants", False),
                    sort=arguments.get("sort", "relevance"),
                    start=arguments.get("start", 0),
                    limit=arguments.get("limit", 10),
                    max_tokens=config.default_max_tokens,
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "get_linkedin_job":
                result = await get_linkedin_job(
                    arguments["job_id"],
                    max_tokens=config.default_max_tokens,
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_eightfold_jobs":
                result = await search_eightfold_jobs(
                    arguments["employer"],
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    strict_title=arguments.get("strict_title", True),
                    include_remote=arguments.get("include_remote", True),
                    sort=arguments.get("sort", "relevance"),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_workday_jobs":
                result = await search_workday_jobs(
                    arguments["employer"],
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    strict_title=arguments.get("strict_title", True),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_oracle_jobs":
                result = await search_oracle_jobs(
                    arguments["employer"],
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    strict_title=arguments.get("strict_title", True),
                    strict_location=arguments.get("strict_location", True),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_amazon_jobs":
                result = await search_amazon_jobs(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    country=arguments.get("country", ""),
                    category=arguments.get("job_category", ""),
                    strict_title=arguments.get("strict_title", True),
                    strict_location=arguments.get("strict_location", True),
                    sort=arguments.get("sort", "relevant"),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_google_jobs":
                result = await search_google_jobs(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    strict_title=arguments.get("strict_title", True),
                    strict_location=arguments.get("strict_location", True),
                    remote_only=arguments.get("remote_only", False),
                    sort=arguments.get("sort", "relevance"),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_apple_jobs":
                result = await search_apple_jobs(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    locale=arguments.get("locale", "en-ca"),
                    strict_title=arguments.get("strict_title", True),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_gojobs":
                result = await search_gojobs(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    category=arguments.get("job_category", ""),
                    career_level=arguments.get("career_level", ""),
                    min_salary=arguments.get("min_salary", ""),
                    strict_title=arguments.get("strict_title", True),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "get_gojobs_job":
                result = await get_gojobs_job(
                    arguments.get("job_id", ""),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_indeed":
                result = await search_indeed(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    radius_km=arguments.get("radius_km", 0),
                    strict_title=arguments.get("strict_title", True),
                    strict_location=arguments.get("strict_location", False),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "get_indeed_job":
                result = await get_indeed_job(
                    arguments.get("job_key", ""), browser_solver=browser_solver
                )
                return _format_result(name, result, start_time)

            elif name == "search_jobbank":
                result = await search_jobbank(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    radius_km=arguments.get("radius_km", 50),
                    strict_title=arguments.get("strict_title", True),
                    strict_location=arguments.get("strict_location", False),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_gcjobs":
                result = await search_gcjobs(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    organization=arguments.get("organization", ""),
                    min_salary=arguments.get("min_salary", 0),
                    language=arguments.get("language", ""),
                    exclude_various_locations=arguments.get(
                        "exclude_various_locations", False
                    ),
                    strict_title=arguments.get("strict_title", True),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "get_gcjobs_job":
                result = await get_gcjobs_job(
                    arguments.get("job_id", ""),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_meta_jobs":
                result = await search_meta_jobs(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    remote_only=arguments.get("remote_only", False),
                    strict_title=arguments.get("strict_title", True),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "search_uber_jobs":
                result = await search_uber_jobs(
                    title=arguments.get("title", ""),
                    location=arguments.get("location", ""),
                    strict_title=arguments.get("strict_title", True),
                    strict_location=arguments.get("strict_location", True),
                    limit=arguments.get("limit", 25),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            elif name == "get_unifi_manual":
                from .ubiquiti.api import is_ui_guide
                from .ubiquiti.manual import download_manual

                if not is_ui_guide(arguments["url"]):
                    result = {
                        "error": (
                            "url must be a Ubiquiti installation guide, e.g. "
                            "https://ui.com/qig/u7-pro-wall"
                        )
                    }
                else:
                    result = await download_manual(
                        arguments["url"],
                        fmt=arguments.get("format", "pdf"),
                    )
                return _format_result(name, result, start_time)

            elif name == "search_realtor":
                result = await search_realtor(
                    location=arguments["location"],
                    transaction=arguments.get("transaction", "sale"),
                    property_type=arguments.get("property_type", "any"),
                    building_type=arguments.get("building_type"),
                    min_price=arguments.get("min_price"),
                    max_price=arguments.get("max_price"),
                    min_beds=arguments.get("min_beds"),
                    min_baths=arguments.get("min_baths"),
                    ownership=arguments.get("ownership"),
                    sort=arguments.get("sort", "newest"),
                    page=max(1, arguments.get("page", 1)),
                    browser_solver=browser_solver,
                )
                return _format_result(name, result, start_time)

            else:
                elapsed = (time.time() - start_time) * 1000
                _log(f"TOOL END: {name} UNKNOWN time={elapsed:.1f}ms")
                return CallToolResult(
                    content=[TextContent(type="text", text=f"Unknown tool: {name}")], is_error=True,
                )

        except Exception as e:
            elapsed = (time.time() - start_time) * 1000
            _log(f"TOOL END: {name} EXCEPTION={type(e).__name__} time={elapsed:.1f}ms")
            return CallToolResult(
                content=[TextContent(type="text", text=f"Error: {type(e).__name__}: unexpected error (check server logs)")], is_error=True,
            )

    validators: dict[str, Draft202012Validator] = {}

    async def handle_list_tools(_ctx, _params) -> ListToolsResult:
        return ListToolsResult(tools=await list_tools())

    async def handle_call_tool(_ctx, params: CallToolRequestParams) -> CallToolResult:
        if not validators:
            validators.update(
                {tool.name: Draft202012Validator(tool.input_schema) for tool in await list_tools()}
            )
        arguments = params.arguments or {}
        validator = validators.get(params.name)
        error = best_match(validator.iter_errors(arguments)) if validator else None
        if error is not None:
            _log(f"TOOL END: {sanitize_for_log(params.name, 64)} INVALID_ARGUMENTS time=0.0ms")
            return CallToolResult(
                content=[TextContent(type="text", text=f"Input validation error: {error.message}")],
                is_error=True,
            )
        return await call_tool(params.name, arguments)

    server.add_request_handler("tools/list", PaginatedRequestParams, handle_list_tools)
    server.add_request_handler("tools/call", CallToolRequestParams, handle_call_tool)

    return server


async def run_stdio_server(config: Config | None = None) -> None:
    """Run the server in stdio mode."""

    from . import __version__

    # Capture source identity before config loading, model/browser preflight,
    # or any other startup work can execute against bytes that later change on
    # disk. The shutdown record must match this exact entry-time snapshot.
    fetchaller_source = Path(__file__).resolve()
    wafer_spec = importlib.util.find_spec("wafer")
    wafer_source = (
        Path(wafer_spec.origin).resolve()
        if wafer_spec is not None and wafer_spec.origin is not None
        else None
    )
    if wafer_source is None or not wafer_source.is_file():
        raise RuntimeError("wafer source identity is unavailable")
    _log(
        f"fetchaller MCP stdio server v{__version__} starting "
        f"PROCESS_IDENTITY pid={os.getpid()} "
        f"fetchaller_source={fetchaller_source} "
        f"fetchaller_sha256={_python_source_tree_sha256(fetchaller_source)} "
        f"wafer_source={wafer_source} "
        f"wafer_sha256={_python_source_tree_sha256(wafer_source)}"
    )

    if config is None:
        config = load_config()

    # BrowserSolver preflight is synchronous Patchright work and cannot execute
    # on the active asyncio loop used by stdio.
    import asyncio

    server = await asyncio.to_thread(create_server, config)

    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        try:
            await cleanup_server(server)
        finally:
            _log(
                "PROCESS_IDENTITY_END "
                f"pid={os.getpid()} "
                f"fetchaller_source={fetchaller_source} "
                "fetchaller_sha256="
                f"{_python_source_tree_sha256(fetchaller_source)} "
                f"wafer_source={wafer_source} "
                f"wafer_sha256={_python_source_tree_sha256(wafer_source)}"
            )
