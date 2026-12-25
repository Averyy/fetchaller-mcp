"""Paced, deadline-aware wafer transport shared by the store modules that read a site's own pages.

One ``Transport`` per site: its limiter, one wafer session (one cookie jar) per browser solver, and a
challenge answered once through the server's audited solver when it has one. Every failure is a
``SourceError`` that says what the site did. Redirects are never followed by wafer; ``get`` follows
same-host hops by hand, so a redirect to another host, or one the caller's ``refuse`` names, is reported rather
than read.

A Transport registers itself for the server's shutdown cleanup (``food.close_all``) when it is built, so a
site module never needs a close function of its own. Closing drops the sessions (wafer sessions have no
``close()``); state that is only good with the sessions it came from (cursors, cookies a page set) is dropped
with them through ``on_close``.

Referer: a request names the page it is made for (``referer=``), as the browser would for that page's own
API calls; with none it sends ``Referer: ""``, which keeps wafer from adding the last URL it fetched on the host
(a typed address). Pages and API calls share a session, so that last URL is often an API call, key and all.
The page is sent as Chrome's default policy sends it: without its fragment, and as its origin alone to another
origin (an API host, Algolia), so a module always passes the page itself.
"""

from __future__ import annotations

import time
from urllib.parse import urljoin, urlsplit

import wafer

from ... import ratelimit
from .._base import (
    MIN_REQUEST_BUDGET,
    SourceError,
    close_at_shutdown,
    raise_timeout,
    solve_ran_out,
    timed_out,
    wait_for_slot,
)

MAX_HOPS = 3
SOLVER_STICKY_SECONDS = 300.0
SOLVE_TIMEOUT = 90.0  # a request through the browser solver: the solve and the read after it


def browser_referer(url: str, page: str | None) -> str:
    """The Referer a browser on ``page`` sends to ``url`` (strict-origin-when-cross-origin); "" for none."""
    if not page:
        return ""
    src, dst = urlsplit(page), urlsplit(url)
    if (src.scheme, src.hostname, src.port) != (dst.scheme, dst.hostname, dst.port):
        return f"{src.scheme}://{src.hostname}{f':{src.port}' if src.port else ''}/"
    return page.split("#", 1)[0]


class Transport:
    def __init__(self, label: str, limiter: ratelimit.DomainRateLimiter, *, timeout: float = 30,
                 max_size: int = 8 * 1024 * 1024, challenge_statuses: tuple[int, ...] = (),
                 challenge_check=None, on_close=None, solver_first: bool = False, max_rotations: int = 0):
        self.label = label
        self.max_rotations = max_rotations
        # A site that refuses every plain request, or weighs the identity a visit starts with: given a solver, its
        # session sends the first request too (a browser runs only when that is challenged). A plain try first would
        # spend a request and a pacing wait out of the caller's time, and on Linux says another platform.
        self.solver_first = solver_first
        # A site's own challenge answer wafer does not recognise: ``challenge_check(resp)`` names it (or
        # returns None). Like wafer's own flag, it is read before the 429 hold, so a challenge sent as a 429 is
        # solved, not held.
        self.challenge_check = challenge_check
        # Statuses this site answers a bot-challenged request with (e.g. a bare 403) that wafer does not
        # flag as a challenge: asked once more through the solver's session (a fresh cookie jar), like one it
        # does. wafer reports no browser attempt on an answer it returns unflagged, so the same answer again is
        # never called a failed solve.
        self.challenge_statuses = challenge_statuses
        self.limiter = limiter
        self.timeout = timeout
        self.max_size = max_size
        self.sessions: dict[object, wafer.AsyncSession] = {}
        self.solver_until: dict[object, float] = {}
        self.on_close = on_close  # called by close(): drops state bound to the sessions it closed
        close_at_shutdown(self)

    def reset(self, limiter: ratelimit.DomainRateLimiter | None = None) -> None:
        self.sessions.clear()
        self.solver_until.clear()
        if limiter is not None:
            self.limiter = limiter

    def _session(self, solver) -> wafer.AsyncSession:
        session = self.sessions.get(solver)
        if session is None:
            kwargs = {"browser_solver": solver} if solver is not None else {}
            session = self.sessions[solver] = wafer.AsyncSession(
                max_retries=0, max_rotations=self.max_rotations, timeout=self.timeout, max_response_size=self.max_size,
                follow_redirects=False, **kwargs,
            )
        return session

    def _site_challenge(self, resp) -> str | None:
        return self.challenge_check(resp) if self.challenge_check is not None and resp is not None else None

    def _hold_429(self, where: str, retry_after: float | None = None):
        """Hold the host as long as the 429's Retry-After asks (capped at an hour), else 60 s."""
        wait = min(retry_after, 3600.0) if retry_after and retry_after > 0 else 60.0
        self.limiter.defer(wait)
        raise SourceError(f"{where} is rate limited (HTTP 429); not asking again for {wait:.0f}s")

    @staticmethod
    def _unsolved(where: str, kind: str, given: float, cap: float, outcome: str | None) -> SourceError | None:
        """The error for a browser solve the caller's time cut short, or one that reached no verdict; else None."""
        if solve_ran_out(given, cap, outcome):
            return SourceError(
                f"{where} was challenged ({kind}) and the browser solve had {given:.1f}s of the timeout, "
                f"too little to clear it; {raise_timeout(True)}"
            )
        if outcome == "failed":
            # "failed" covers a solve that ran and did not clear, and (wafer >= 0.7.21) a request that waited on
            # another request's solve with too little time left to start its own.
            return SourceError(
                f"{where} was challenged ({kind}) and the browser solve did not clear it (it failed, ran out of "
                "time, or waited on another request's solve); try again shortly"
            )
        return None

    async def close(self) -> None:
        """Drop the sessions (a wafer session has no close()) and the state bound to them."""
        self.sessions.clear()
        self.solver_until.clear()
        if self.on_close is not None:
            self.on_close()

    async def request(self, method: str, url: str, *, deadline: float, browser_solver=None, where: str = "",
                      headers: dict | None = None, body: str | None = None, json: dict | None = None,
                      headers_for=None, challenge_statuses: tuple[int, ...] | None = None, referer: str | None = None):
        """One paced request and its response. SourceError for a hold, a timeout, a challenge the
        solver could not clear, a 429 or a wafer error. Other statuses are the caller's to read.

        ``referer`` is the page the request is made for (none: a typed address, so no Referer at all); a
        ``Referer`` in ``headers`` wins. ``headers_for(session, url)`` adds headers read from the session that
        will send the request (its cookies, say). ``challenge_statuses`` overrides the transport's own for this
        request."""
        where = where or self.label
        statuses = self.challenge_statuses if challenge_statuses is None else challenge_statuses
        if browser_solver is None:
            solvers: tuple = (None,)
        elif self.solver_first or self.solver_until.get(browser_solver, 0.0) > time.monotonic():
            solvers = (browser_solver,)
        else:
            solvers = (None, browser_solver)
        for solver in solvers:
            try:
                await wait_for_slot(self.limiter, deadline, where)
            except ratelimit.BackoffActive as exc:
                raise SourceError(f"{where} is on hold after HTTP 429. Retry in {exc.remaining:.0f}s") from None
            remaining = deadline - time.monotonic()
            if remaining < MIN_REQUEST_BUDGET:
                raise SourceError(
                    f"{where} ran out of time before sending the request; {raise_timeout(solver is not None)}")
            cap = self.timeout if solver is None else SOLVE_TIMEOUT
            given = min(cap, remaining)
            kwargs: dict = {"timeout": given}
            session = self._session(solver)
            send_headers = dict(headers or {})
            if not any(k.lower() == "referer" for k in send_headers):
                send_headers["Referer"] = browser_referer(url, referer)  # "": wafer adds no host's last URL
            if headers_for is not None:
                send_headers.update(headers_for(session, url) or {})
            if send_headers:
                kwargs["headers"] = send_headers
            if body is not None:
                kwargs["body"] = body
            if json is not None:
                kwargs["json"] = json
            kind = None
            named_by_wafer = False  # wafer reports a browser solve's outcome only on an answer it flags
            try:
                resp = await session.request(method, url, **kwargs)
            except wafer.WaferTimeout as exc:
                raise timed_out(where, exc, given, cap, solving=solver is not None) from None
            except wafer.RateLimited as exc:
                self._hold_429(where, exc.retry_after)
            except wafer.ChallengeDetected as exc:
                # A challenge wafer names, whatever its status (a 429 included): the solver's, never a hold.
                kind = exc.challenge_type or "a"
                named_by_wafer = True
                if error := self._unsolved(where, kind, given, cap, getattr(exc, "browser_outcome", None)):
                    raise error from None
            except wafer.WaferError as exc:
                reason = getattr(exc, "reason", "")
                raise SourceError(f"{where} failed: {type(exc).__name__}{f' ({reason})' if reason else ''}") from None
            else:
                kind = self._site_challenge(resp)
                flagged = getattr(resp, "challenge_type", None)
                named_by_wafer = bool(flagged) or getattr(resp, "browser_outcome", None) is not None
                if kind is None and not flagged and resp.status_code == 429:
                    # A rate limit: held before any solver, since a browser would hit the same limit. A 429 that wafer
                    # (>= 0.8.0: BJ's cpr_chlge as "akamai") or the site's check names a challenge goes to the solver.
                    self._hold_429(where, getattr(resp, "retry_after", None))
                if kind is None and flagged and solver is not None and (error := self._unsolved(
                        where, flagged, given, cap, getattr(resp, "browser_outcome", None))):
                    raise error  # wafer returns (with max_rotations=0) a challenge its solve did not clear
                kind = kind or flagged or None
                if kind is None and resp.status_code in statuses:
                    kind = f"an HTTP {resp.status_code}"
            if kind is None:
                if solver is not None:
                    self.solver_until[browser_solver] = time.monotonic() + SOLVER_STICKY_SECONDS
                return resp
            if solver is not None or browser_solver is None:
                if browser_solver is None and self.max_rotations:
                    why = " after a change of identity, on a request sent without the browser solver"
                elif browser_solver is None:
                    why = " and no browser solver is available to clear it"
                elif named_by_wafer:
                    why = " that the browser solver did not clear"
                else:  # only the site's check or statuses name it (Walmart.ca's PerimeterX 307 to /blocked, 2026-12-11)
                    why = " that wafer does not flag, so it reports no browser solve for it"
                raise SourceError(f"{where} was answered with {kind} challenge{why}")
        raise SourceError(f"{where} was challenged and no solver answered")  # pragma: no cover

    async def get(self, url: str, *, deadline: float, browser_solver=None, where: str = "",
                  headers: dict | None = None, referer: str | None = None, refuse=None):
        """GET following up to MAX_HOPS same-host redirects, each hop with the same ``referer`` (as a browser
        keeps it); the response of the last hop. ``refuse(url, target)`` returns the error for a hop that must not
        be followed (away from the page being read: a maintenance page, say), or None to follow it."""
        host = (urlsplit(url).hostname or "").lower()
        for _ in range(MAX_HOPS + 1):
            resp = await self.request("GET", url, deadline=deadline, browser_solver=browser_solver,
                                      where=where, headers=headers, referer=referer)
            if resp.status_code not in (301, 302, 303, 307, 308):
                return resp
            location = next((v for k, v in (resp.headers or {}).items() if k.lower() == "location"), "")
            target = urljoin(url, location or "")
            if refuse is not None and (error := refuse(url, target)):
                raise SourceError(error)
            if (urlsplit(target).hostname or "").lower() != host:
                raise SourceError(f"{where or self.label} redirected {url} to another host ({target}); not followed")
            url = target
        raise SourceError(f"{where or self.label} redirected {url} more than {MAX_HOPS} times")
