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
from typing import Any, Literal, TypeVar

from ..config import Config

T = TypeVar("T")
MAX_RETRY_AFTER_SECONDS = 3600.0
BUDGET_WINDOW_MINUTES = 10
_WINDOW_SECONDS = 60.0 * BUDGET_WINDOW_MINUTES
RedditBudget = Literal["json", "graphql", "web"]
# The most units one read was charged (2026-12-21).
_READ_COST: dict[RedditBudget, int] = {"json": 3, "graphql": 1, "web": 1}
_READS: dict[RedditBudget, str] = {
    "json": "listings and other JSON reads",
    "graphql": "threads, profiles and post searches",
    "web": "web pages",
}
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
    """Reddit's own account of one budget, and when a 429 on it ends."""

    used: float = 0
    remaining: float = 0
    ends: float = 0
    held_until: float = 0


@dataclass
class QueueItem:
    """An item in the request queue."""

    callback: Callable[..., Awaitable[Any]]
    args: tuple
    kwargs: dict
    max_wait: float
    budget: RedditBudget
    # Note: future is created in enqueue() using the running loop, not here
    future: asyncio.Future = field(default=None)  # type: ignore[assignment]
    taken: asyncio.Event = field(default_factory=asyncio.Event)
    enqueued_at: float = 0.0


class RedditRequestQueue:
    """
    Request queue for Reddit API with proactive rate limiting.

    Features:
    - One line of reads per Reddit allowance (JSON, GraphQL, web pages), so a
      read waiting for its own allowance never holds up the others; one request
      at a time is sent, whichever line it comes from
    - Holds reads on Reddit's own ten-minute budgets once a response names them;
      until then on our own count of 100
    - Spaces requests at the average rate (6s) from 80 of 100
    - Refuses at once, with the reason, a read whose turn falls after its timeout
    - Holds an allowance after its 429 (60s), everything after a 403 (300s)
    """

    def __init__(self, config: QueueConfig | None = None):
        self.config = config or QueueConfig()
        self._request_times: deque[tuple[float, RedditBudget]] = deque()
        self._queues: dict[RedditBudget, asyncio.Queue[QueueItem]] = {
            budget: asyncio.Queue() for budget in _READ_COST
        }
        self._sending = asyncio.Lock()
        self._running = False
        self._tasks: list[asyncio.Task] = []
        self._backoff_until: float = 0
        self._windows = {budget: _Window() for budget in _READ_COST}

    def start(self) -> None:
        """Start the queue processors, one per budget."""
        if not self._running:
            self._running = True
            self._tasks = [asyncio.create_task(self._process_queue(budget)) for budget in self._queues]

    async def stop(self) -> None:
        """Stop the queue processors."""
        self._running = False
        processors, self._tasks = self._tasks, []
        for processor in processors:
            processor.cancel()
        if processors:
            done, pending = await asyncio.wait(processors, timeout=_QUEUE_STOP_GRACE_SECONDS)
            for processor in pending:
                processor.add_done_callback(_consume_background_task)
            for processor in done:
                _consume_background_task(processor)
        for queue in self._queues.values():
            while not queue.empty():
                item = queue.get_nowait()
                if not item.future.done():
                    item.future.cancel()

    def note_usage(self, headers: Any, *, budget: RedditBudget = "json") -> None:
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
        window = self._windows[budget]
        window.used = used
        window.remaining = remaining
        window.ends = time.monotonic() + reset

    def seconds_to_reset(self, budget: RedditBudget) -> float | None:
        """When a budget Reddit has said is used up comes back, else None."""

        window = self._windows[budget]
        left = window.ends - time.monotonic()
        return left + 1.0 if left > 0 and window.remaining < _READ_COST[budget] else None

    def _own_reads(self, budget: RedditBudget) -> list[float]:
        """When our own reads on this budget went out in the last ten minutes.

        Every read counts when the operator set a lower limit than Reddit's.
        """
        cutoff = time.monotonic() - _WINDOW_SECONDS
        while self._request_times and self._request_times[0][0] < cutoff:
            self._request_times.popleft()
        every = self._lowered()
        return [sent for sent, spent in self._request_times if every or spent == budget]

    def _lowered(self) -> bool:
        return self.config.max_requests_per_minute < QueueConfig.max_requests_per_minute

    def _turn(self, budget: RedditBudget) -> tuple[float, str]:
        """How long the next read on this budget has to wait, and what for."""
        now = time.monotonic()
        window = self._windows[budget]
        own = self._own_reads(budget)
        per_minute = self.config.max_requests_per_minute
        threshold = self.config.proactive_threshold
        spaced = own[-1] + 60 / per_minute - now if own else 0.0
        spent = window.remaining < _READ_COST[budget]
        if window.ends > now and (spent or not self._lowered()):
            units = window.used + window.remaining
            why = (
                f"Reddit's {BUDGET_WINDOW_MINUTES}-minute allowance for {_READS[budget]} is nearly used up "
                f"({window.used:g} of {units:g} units, shared by every fetchaller session on this computer)"
            )
            if spent:
                wait = window.ends - now + 1.0  # Small buffer
            else:
                wait = spaced if window.remaining <= units * (1 - threshold / per_minute) else 0.0
        else:
            limit = per_minute * BUDGET_WINDOW_MINUTES
            why = f"{len(own)} of {limit} reads per {BUDGET_WINDOW_MINUTES} minutes are used"
            if len(own) >= limit:
                wait = own[len(own) - limit] + _WINDOW_SECONDS - now + 0.1  # Small buffer
            else:
                wait = spaced if len(own) >= threshold * BUDGET_WINDOW_MINUTES else 0.0
        return max(
            (0.0, ""),
            (wait, why),
            (window.held_until - now, f"{_READS[budget]} are on hold after Reddit rate-limited one"),
            (self._backoff_until - now, "reads are on hold after Reddit refused or rate-limited one"),
        )

    @staticmethod
    def _held(wait: float, why: str) -> RedditReadHeldError:
        return RedditReadHeldError(
            f"Reddit read not sent: {why}. The next can go in {math.ceil(round(wait, 3))}s: "
            "retry then, or raise timeout past that."
        )

    def set_backoff(
        self,
        status_code: int,
        retry_after: float | None = None,
        *,
        default_delay: float | None = None,
        budget: RedditBudget | None = None,
    ) -> None:
        """Set backoff from Retry-After when supplied, otherwise use defaults.

        A 429 that names the ``budget`` it was answered on holds only reads on
        that one; a 403 holds them all.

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
        if status_code == 429 and budget is not None:
            window = self._windows[budget]
            window.held_until = max(window.held_until, now + delay)
        else:
            self._backoff_until = max(self._backoff_until, now + delay)

    async def _process_queue(self, budget: RedditBudget) -> None:
        """Send one budget's reads in order, each when its turn comes.

        A read whose caller gave up is dropped at once, whatever it waited for,
        and the turn is checked again before sending: the read sent meanwhile
        may have been refused. No line sends another until the caller has its
        answer in hand, so a hold it sets for a refusal comes first.
        """
        queue = self._queues[budget]
        item = None
        while self._running:
            try:
                item = await queue.get()
                while not item.future.done():
                    # Refuse at once a read whose turn falls after its timeout:
                    # time already spent in queue PLUS this delay. Sleeping it
                    # out instead hangs the caller, then answers nobody.
                    delay, why = self._turn(budget)
                    if time.monotonic() - item.enqueued_at + delay > item.max_wait:
                        item.future.set_exception(self._held(delay, why))
                    elif delay > 0:
                        await asyncio.wait({item.future}, timeout=delay)
                    else:
                        async with self._sending:
                            if not item.future.done() and self._turn(budget)[0] <= 0:
                                await self._send(item)
                                await item.taken.wait()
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

    async def _send(self, item: QueueItem) -> None:
        """Run one read and settle its future."""
        self._request_times.append((time.monotonic(), item.budget))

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

    async def enqueue(
        self,
        callback: Callable[..., Awaitable[T]],
        *args: Any,
        _queue_timeout: float | None = None,
        _budget: RedditBudget = "json",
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
            _budget: The Reddit allowance the read is charged to.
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

        max_wait = self.config.max_queue_wait if _queue_timeout is None else _queue_timeout
        delay, why = self._turn(_budget)
        if delay > max_wait:
            raise self._held(delay, why)

        loop = asyncio.get_running_loop()
        item = QueueItem(
            callback=callback,
            args=args,
            kwargs=kwargs,
            max_wait=max_wait,
            budget=_budget,
            enqueued_at=time.monotonic(),
            future=loop.create_future(),
        )

        await self._queues[_budget].put(item)
        try:
            if _queue_timeout is None:
                return await item.future
            return await asyncio.wait_for(item.future, timeout=_queue_timeout)
        except TimeoutError:
            if not item.future.cancelled():
                # The processor refused the item (RedditReadHeldError): keep its
                # reason, which says when to retry.
                raise
            # wait_for cancels item.future; the processor skips cancelled items.
            raise TimeoutError(f"Reddit request timed out after {_queue_timeout:.0f}s waiting in queue") from None
        finally:
            item.taken.set()
