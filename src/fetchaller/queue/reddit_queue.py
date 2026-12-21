"""Reddit request queue with proactive rate limiting."""

import asyncio
import math
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, TypeVar

from ..config import Config

T = TypeVar("T")
MAX_RETRY_AFTER_SECONDS = 3600.0
BUDGET_WINDOW_MINUTES = 10
_WINDOW_SECONDS = 60.0 * BUDGET_WINDOW_MINUTES
# The most units one read was charged, by whether it is GraphQL (2026-12-21).
_READ_COST = {False: 3, True: 1}
_QUEUE_STOP_GRACE_SECONDS = 1.0


class RedditReadHeldError(TimeoutError):
    """A read refused before it was sent, because its turn falls after the
    caller's timeout. The message says why and when to retry."""


def _consume_background_task(task: asyncio.Task) -> None:
    """Retrieve a detached callback/processor outcome without blocking."""

    try:
        task.exception()
    except BaseException:
        pass


def parse_retry_after(value: str | None, *, now: float | None = None) -> float | None:
    """Parse an HTTP Retry-After value into non-negative delay seconds."""

    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        seconds = retry_at.timestamp() - (time.time() if now is None else now)
    if not math.isfinite(seconds):
        return None
    return min(MAX_RETRY_AFTER_SECONDS, max(0.0, seconds))


@dataclass
class QueueConfig:
    """Configuration for Reddit request queue."""

    max_requests_per_minute: int = 10
    proactive_threshold: int = 8  # Start spacing reads at 8/10 of the budget
    backoff_rate_limit: int = 60  # Backoff after 429
    backoff_blocked: int = 300  # Backoff after 403
    max_queue_wait: float = 30.0  # Max seconds in queue when the caller sets no timeout

    @classmethod
    def from_config(cls, config: Config) -> "QueueConfig":
        return cls(
            max_requests_per_minute=config.reddit_max_requests_per_minute,
            proactive_threshold=config.reddit_proactive_threshold,
            backoff_rate_limit=config.reddit_backoff_rate_limit,
            backoff_blocked=config.reddit_backoff_blocked,
        )


@dataclass
class _Window:
    """Reddit's own account of one budget (JSON or GraphQL reads)."""

    used: float = 0
    remaining: float = 0
    ends: float = 0


@dataclass
class QueueItem:
    """An item in the request queue."""

    callback: Callable[..., Awaitable[Any]]
    args: tuple
    kwargs: dict
    max_wait: float
    graphql: bool
    # Note: future is created in enqueue() using the running loop, not here
    future: asyncio.Future = field(default=None)  # type: ignore[assignment]
    enqueued_at: float = 0.0


class RedditRequestQueue:
    """
    Request queue for Reddit API with proactive rate limiting.

    Features:
    - Holds reads on Reddit's own ten-minute budgets, one for JSON reads and one
      for GraphQL, once a response names them; until then on our own count of 100
    - Spaces requests at the average rate (6s) from 80 of 100
    - Refuses at once, with the reason, a read whose turn falls after its timeout
    - Exponential backoff on 429 (60s) or 403 (300s)
    - Async queue processing
    """

    def __init__(self, config: QueueConfig | None = None):
        self.config = config or QueueConfig()
        self._request_times: deque[float] = deque()
        self._queue: asyncio.Queue[QueueItem] = asyncio.Queue()
        self._running = False
        self._task: asyncio.Task | None = None
        self._backoff_until: float = 0
        self._windows = {False: _Window(), True: _Window()}

    def start(self) -> None:
        """Start the queue processor."""
        if not self._running:
            self._running = True
            self._task = asyncio.create_task(self._process_queue())

    async def stop(self) -> None:
        """Stop the queue processor."""
        self._running = False
        if self._task:
            processor = self._task
            processor.cancel()
            done, pending = await asyncio.wait(
                {processor},
                timeout=_QUEUE_STOP_GRACE_SECONDS,
            )
            if pending:
                processor.add_done_callback(_consume_background_task)
            elif done:
                _consume_background_task(processor)
            self._task = None
        while True:
            try:
                pending = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if not pending.future.done():
                pending.future.cancel()

    def note_usage(self, headers: Any, *, graphql: bool = False) -> None:
        """Take Reddit's own budget from a response's ``x-ratelimit-*`` headers.

        The app route's budget belongs to its token, which every fetchaller
        process on the same cache directory shares, and its ten-minute window
        is fixed, not rolling: only Reddit knows how much of it is left. JSON
        and GraphQL reads have separate budgets, and a read may cost more than
        one unit (measured 2026-12-21: JSON 100 units at three a read, GraphQL
        550 at one). A response without the headers (the web route) changes
        nothing.
        """

        try:
            used, remaining, reset = (
                float(headers.get(f"x-ratelimit-{name}")) for name in ("used", "remaining", "reset")
            )
        except (AttributeError, TypeError, ValueError):
            return
        if not (0 <= used < math.inf and 0 <= remaining < math.inf and 0 < reset <= _WINDOW_SECONDS):
            return
        window = self._windows[graphql]
        window.used = used
        window.remaining = remaining
        window.ends = time.monotonic() + reset

    def seconds_to_json_reset(self) -> float | None:
        """When Reddit's current JSON budget resets, if a response has said."""

        left = self._windows[False].ends - time.monotonic()
        return left + 1.0 if left > 0 else None

    def _count_recent_requests(self) -> int:
        """Count our own requests in the last ten minutes."""
        cutoff = time.monotonic() - _WINDOW_SECONDS

        # Remove old entries
        while self._request_times and self._request_times[0] < cutoff:
            self._request_times.popleft()

        return len(self._request_times)

    def _calculate_delay(self, graphql: bool = False) -> float:
        """Calculate delay before next request."""
        now = time.monotonic()

        # Check backoff
        if self._backoff_until > now:
            return self._backoff_until - now

        recent = self._count_recent_requests()
        spacing = 60 / self.config.max_requests_per_minute
        window = self._windows[graphql]
        if window.ends > now:
            if window.remaining < _READ_COST[graphql]:
                return window.ends - now + 1.0  # Small buffer
            spaced = window.remaining <= (window.used + window.remaining) * (
                1 - self.config.proactive_threshold / self.config.max_requests_per_minute
            )
            if self.config.max_requests_per_minute >= QueueConfig.max_requests_per_minute:
                return self._until_spaced(now, spacing) if spaced else 0.0

        budget = self.config.max_requests_per_minute * BUDGET_WINDOW_MINUTES
        if recent >= budget:
            # Wait for oldest request to expire
            oldest = self._request_times[recent - budget]
            return oldest + _WINDOW_SECONDS - now + 0.1  # Small buffer

        if recent >= self.config.proactive_threshold * BUDGET_WINDOW_MINUTES:
            return self._until_spaced(now, spacing)

        return 0.0

    def _until_spaced(self, now: float, spacing: float) -> float:
        if not self._request_times:
            return 0.0
        return max(0.0, self._request_times[-1] + spacing - now)

    def _held_message(self, wait: float, graphql: bool = False) -> str:
        now = time.monotonic()
        window = self._windows[graphql]
        if self._backoff_until > now:
            why = "reads are on hold after Reddit refused or rate-limited one"
        elif window.ends > now:
            kind = "threads, profiles and post searches" if graphql else "listings and other JSON reads"
            why = (
                f"Reddit's {BUDGET_WINDOW_MINUTES}-minute allowance for {kind} is nearly used up "
                f"({window.used:g} of {window.used + window.remaining:g} units, shared by every "
                "fetchaller session on this computer)"
            )
        else:
            budget = self.config.max_requests_per_minute * BUDGET_WINDOW_MINUTES
            why = (
                f"{self._count_recent_requests()} of {budget} reads per "
                f"{BUDGET_WINDOW_MINUTES} minutes are used"
            )
        return (
            f"Reddit read not sent: {why}. The next can go in {math.ceil(round(wait, 3))}s: "
            "retry then, or raise timeout past that."
        )

    def set_backoff(
        self,
        status_code: int,
        retry_after: float | None = None,
        *,
        default_delay: float | None = None,
    ) -> None:
        """Set backoff from Retry-After when supplied, otherwise use defaults.

        ``default_delay`` lets a caller that has identified a *specific*,
        known-transient block substitute a shorter fallback than the blanket
        403 configuration. Reddit's anonymous-session gate clears in about two
        seconds, so holding every queued request for the configured five
        minutes turned a self-healing blip into an outage. An unrecognised 403
        still gets the configured delay. A ``Retry-After`` header always wins,
        and the ``max()`` below means this can only ever *lengthen* an
        already-imposed backoff, never cut one short.
        """

        now = time.monotonic()

        bounded_retry_after = (
            min(MAX_RETRY_AFTER_SECONDS, max(0.0, retry_after))
            if retry_after is not None and math.isfinite(retry_after)
            else None
        )
        bounded_default = (
            min(MAX_RETRY_AFTER_SECONDS, max(0.0, default_delay))
            if default_delay is not None and math.isfinite(default_delay)
            else None
        )
        if status_code == 429:
            fallback = (
                self.config.backoff_rate_limit
                if bounded_default is None
                else bounded_default
            )
            delay = fallback if bounded_retry_after is None else bounded_retry_after
        elif status_code == 403:
            fallback = (
                self.config.backoff_blocked
                if bounded_default is None
                else bounded_default
            )
            delay = fallback if bounded_retry_after is None else bounded_retry_after
        else:
            return
        # A later response with a shorter Retry-After must not shorten a backoff
        # already imposed by an earlier response.
        self._backoff_until = max(self._backoff_until, now + delay)

    async def _process_queue(self) -> None:
        """Process queued requests with rate limiting."""
        item = None
        while self._running:
            try:
                # Get next item (with timeout to allow checking _running)
                try:
                    item = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                except TimeoutError:
                    item = None
                    continue

                # Skip items whose caller already timed out and abandoned them —
                # don't spend a rate-limited request on a result nobody awaits.
                if item.future.done():
                    item = None
                    continue

                # Compute the pending rate-limit/backoff delay and refuse at
                # once a read whose turn falls after its timeout: time already
                # spent in queue PLUS this delay. Sleeping it out instead hangs
                # the caller, then answers nobody.
                delay = self._calculate_delay(item.graphql)
                total_wait = (time.monotonic() - item.enqueued_at) + delay
                if total_wait > item.max_wait:
                    if not item.future.done():
                        item.future.set_exception(RedditReadHeldError(self._held_message(delay, item.graphql)))
                    item = None
                    continue

                if delay > 0:
                    await asyncio.sleep(delay)
                    # The caller's _queue_timeout may have fired DURING the sleep,
                    # cancelling item.future. Re-check before spending a request so
                    # a timed-out caller doesn't still consume rate-limit quota /
                    # hit the network for a result nobody will read.
                    if item.future.done():
                        item = None
                        continue

                # Record request time
                self._request_times.append(time.monotonic())

                # Execute the callback in its own task. If the caller abandons
                # the future while the request is in flight, cancel the
                # network operation so it cannot monopolize this serial queue.
                callback_task = asyncio.create_task(item.callback(*item.args, **item.kwargs))
                try:
                    done, _ = await asyncio.wait(
                        {callback_task, item.future},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if item.future in done and not callback_task.done():
                        callback_task.cancel()
                        callback_task.add_done_callback(_consume_background_task)
                    elif callback_task in done:
                        if callback_task.cancelled():
                            # A callback may cancel itself or propagate
                            # CancelledError from its own dependency. That
                            # cancels this item, not the long-lived processor.
                            if not item.future.done():
                                item.future.cancel()
                        else:
                            result = callback_task.result()
                            if not item.future.done():
                                item.future.set_result(result)
                except asyncio.CancelledError:
                    callback_task.cancel()
                    callback_task.add_done_callback(_consume_background_task)
                    raise
                except Exception as e:
                    if not item.future.done():
                        item.future.set_exception(e)
                finally:
                    if not callback_task.done():
                        callback_task.cancel()
                        callback_task.add_done_callback(_consume_background_task)
                    if callback_task.done() and not callback_task.cancelled():
                        # Retrieve a late exception if the caller disappeared
                        # exactly as the callback completed.
                        try:
                            callback_task.exception()
                        except asyncio.CancelledError:
                            pass
                item = None

            except asyncio.CancelledError:
                # Cancel any in-flight item's future so callers don't hang
                if item and not item.future.done():
                    item.future.cancel()
                break
            except Exception as e:
                print(f"[{datetime.now(UTC).isoformat()}] Reddit queue error: {e}", file=sys.stderr)
                # Ensure the dequeued item's future is resolved
                if item and not item.future.done():
                    item.future.set_exception(e)
                item = None

    async def enqueue(
        self,
        callback: Callable[..., Awaitable[T]],
        *args: Any,
        _queue_timeout: float | None = None,
        _graphql: bool = False,
        **kwargs: Any,
    ) -> T:
        """
        Enqueue a request and wait for result.

        Args:
            callback: Async function to call
            *args: Positional arguments for callback
            _queue_timeout: Max seconds to wait for the result before giving up.
                Bounds the caller's wait so a long rate-limit backoff can't hang it
                past its own request timeout. With None, the read is refused
                when its turn is more than max_queue_wait away.
            _graphql: The read is an app GraphQL one, which has a budget of
                its own.
            **kwargs: Keyword arguments for callback

        Returns:
            Result from callback

        Raises:
            RedditReadHeldError: the read's turn falls after its timeout; not sent.
            TimeoutError: the timeout passed while it was queued or in flight.
        """
        # Auto-start if not running
        if not self._running:
            self.start()

        loop = asyncio.get_running_loop()
        item = QueueItem(
            callback=callback,
            args=args,
            kwargs=kwargs,
            max_wait=self.config.max_queue_wait if _queue_timeout is None else _queue_timeout,
            graphql=_graphql,
            enqueued_at=time.monotonic(),
            future=loop.create_future(),
        )

        await self._queue.put(item)
        if _queue_timeout is None:
            return await item.future
        try:
            return await asyncio.wait_for(item.future, timeout=_queue_timeout)
        except TimeoutError:
            if not item.future.cancelled():
                # The processor refused the item (RedditReadHeldError): keep its
                # reason, which says when to retry.
                raise
            # wait_for cancels item.future; the processor skips cancelled items.
            raise TimeoutError(f"Reddit request timed out after {_queue_timeout:.0f}s waiting in queue") from None
