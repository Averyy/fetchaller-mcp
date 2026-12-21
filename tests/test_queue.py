"""Tests for Reddit request queue."""

import asyncio
import time

import pytest

from fetchaller.queue.reddit_queue import QueueConfig, RedditReadHeldError, RedditRequestQueue, parse_retry_after


class TestRedditQueue:
    """Test Reddit request queue rate limiting."""

    @pytest.mark.asyncio
    async def test_enqueue_executes_and_returns_result(self):
        """First enqueue starts the queue and returns the callback's result."""
        queue = RedditRequestQueue()

        async def get_value():
            return "result"

        result = await queue.enqueue(get_value)
        assert result == "result"

        await queue.stop()

    @pytest.mark.asyncio
    async def test_executes_callbacks(self):
        """Queue executes callbacks and returns results."""
        queue = RedditRequestQueue()
        results = []

        async def callback(n):
            results.append(n)
            return n * 2

        r1 = await queue.enqueue(callback, 1)
        r2 = await queue.enqueue(callback, 2)
        r3 = await queue.enqueue(callback, 3)

        assert r1 == 2
        assert r2 == 4
        assert r3 == 6
        assert results == [1, 2, 3]

        await queue.stop()

    @pytest.mark.asyncio
    async def test_stop_prevents_further_processing(self):
        """After stop(), the queue no longer processes — new enqueue restarts it."""
        queue = RedditRequestQueue()

        async def dummy():
            return "ok"

        await queue.enqueue(dummy)
        await queue.stop()

        # After stop, enqueue still works (auto-restarts), proving stop was effective
        result = await queue.enqueue(dummy)
        assert result == "ok"

        await queue.stop()

    @pytest.mark.asyncio
    async def test_backoff_delays_next_request(self, virtual_clock):
        """set_backoff(429) delays the next enqueue by the configured backoff (virtual seconds)."""
        config = QueueConfig(backoff_rate_limit=20)  # within max_queue_wait (30s)
        queue = RedditRequestQueue(config)

        async def dummy():
            return "ok"

        # Prime the queue so it's running
        await queue.enqueue(dummy)

        queue.set_backoff(429)
        start = time.monotonic()
        result = await queue.enqueue(dummy, _queue_timeout=config.backoff_rate_limit + 10)
        elapsed = time.monotonic() - start

        assert result == "ok"
        assert elapsed == pytest.approx(config.backoff_rate_limit)

        await queue.stop()

    def test_retry_after_parser_supports_seconds_dates_and_invalid_values(self):
        assert parse_retry_after("12") == 12.0
        assert parse_retry_after("1.5") == 1.5
        assert parse_retry_after("-3") == 0.0
        assert (
            parse_retry_after(
                "Thu, 01 Jan 1970 00:00:30 GMT",
                now=0.0,
            )
            == 30.0
        )
        assert parse_retry_after("") is None
        assert parse_retry_after("not a date") is None
        assert parse_retry_after("inf") is None
        assert parse_retry_after("nan") is None
        assert parse_retry_after("999999") == 3600.0

    def test_dynamic_retry_after_sets_exact_backoff_without_shortening(self):
        queue = RedditRequestQueue(QueueConfig(backoff_rate_limit=60))

        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(time, "monotonic", lambda: 1000.0)
            queue.set_backoff(429, retry_after=137.0)
            assert queue._backoff_until == 1137.0
            queue.set_backoff(429, retry_after=2.0)
            assert queue._backoff_until == 1137.0

    def test_403_honors_bounded_retry_after_without_shortening(self):
        queue = RedditRequestQueue(QueueConfig(backoff_blocked=300))

        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(time, "monotonic", lambda: 1000.0)
            queue.set_backoff(403, retry_after=42.0)
            assert queue._backoff_until == 1042.0
            queue.set_backoff(403, retry_after=2.0)
            assert queue._backoff_until == 1042.0

            another = RedditRequestQueue(QueueConfig(backoff_blocked=300))
            another.set_backoff(403, retry_after=99_999.0)
            assert another._backoff_until == 4600.0
            fallback = RedditRequestQueue(QueueConfig(backoff_blocked=300))
            fallback.set_backoff(403, retry_after=float("nan"))
            assert fallback._backoff_until == 1300.0

    def test_relative_queue_state_never_reads_wall_clock(self, monkeypatch):
        from fetchaller.queue import reddit_queue

        monkeypatch.setattr(
            reddit_queue.time,
            "time",
            lambda: (_ for _ in ()).throw(AssertionError("wall clock used")),
        )
        monkeypatch.setattr(reddit_queue.time, "monotonic", lambda: 500.0)
        queue = RedditRequestQueue()

        queue.set_backoff(429, retry_after=3)

        assert queue._backoff_until == 503.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("queue_timeout", [None, 70])
    async def test_backoff_beyond_max_queue_wait_rejects_fast(self, virtual_clock, queue_timeout):
        """A backoff longer than max_queue_wait must fail the item fast, not sleep it.

        Regression: the stale-drop check ran BEFORE the delay sleep, so an item
        dequeued during a 300s (403) backoff slept the whole backoff and hung its
        caller far past any per-request timeout. Every Reddit caller passes
        ``_queue_timeout``; the rejection reached them reworded as a 70s queue
        timeout that never happened, without the backoff that caused it.
        """
        queue = RedditRequestQueue(QueueConfig(max_queue_wait=30.0))

        async def dummy():
            return "ok"

        queue.set_backoff(403)  # 300s backoff (default backoff_blocked)
        start = time.monotonic()
        with pytest.raises(RedditReadHeldError, match=r"on hold after Reddit refused .* can go in 300s"):
            await queue.enqueue(dummy, _queue_timeout=queue_timeout)
        assert time.monotonic() - start == 0  # rejected at once, did not sleep 300s (virtual seconds)

        await queue.stop()

    @pytest.mark.asyncio
    async def test_timeout_during_backoff_sleep_skips_callback(self, virtual_clock):
        """If the caller times out DURING the rate-limit/backoff sleep, the
        processor must re-check and skip the callback — no wasted request/quota.
        """
        queue = RedditRequestQueue(QueueConfig(backoff_rate_limit=20, max_queue_wait=30.0))
        await queue.enqueue(lambda: asyncio.sleep(0))  # prime (records 1 request)
        queue.set_backoff(429)  # processor will sleep 20s before running

        ran = {"n": 0}

        async def cb():
            ran["n"] += 1
            return "ok"

        with pytest.raises(TimeoutError):
            await queue.enqueue(cb, _queue_timeout=5)  # times out mid-sleep
        await asyncio.sleep(30)  # let the processor finish the backoff sleep (virtual seconds)

        assert ran["n"] == 0, "callback ran for an abandoned (timed-out) item"
        assert len(queue._request_times) == 1, "quota consumed for abandoned item"

        await queue.stop()

    @pytest.mark.asyncio
    async def test_queue_timeout_honored(self, virtual_clock):
        """_queue_timeout bounds the caller's wait even when the callback is slow."""
        queue = RedditRequestQueue()

        async def slow():
            await asyncio.sleep(10)
            return "late"

        start = time.monotonic()
        with pytest.raises(TimeoutError):
            await queue.enqueue(slow, _queue_timeout=0.2)
        assert time.monotonic() - start == pytest.approx(0.2)  # virtual seconds

        await queue.stop()

    @pytest.mark.asyncio
    async def test_timeout_cancels_in_flight_callback_and_unblocks_next_item(self, virtual_clock):
        queue = RedditRequestQueue()
        cancelled = asyncio.Event()

        async def slow():
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        with pytest.raises(TimeoutError):
            await queue.enqueue(slow, _queue_timeout=0.05)

        assert await asyncio.wait_for(cancelled.wait(), timeout=1)

        async def quick():
            return "next"

        assert await queue.enqueue(quick, _queue_timeout=1) == "next"
        await queue.stop()

    @pytest.mark.asyncio
    async def test_callback_cancelled_error_does_not_kill_processor(self):
        queue = RedditRequestQueue()

        async def cancelled():
            raise asyncio.CancelledError

        first = asyncio.create_task(queue.enqueue(cancelled))
        with pytest.raises(asyncio.CancelledError):
            await first

        async def quick():
            return "still alive"

        assert queue._running is True
        assert await queue.enqueue(quick, _queue_timeout=1) == "still alive"
        await queue.stop()

    @pytest.mark.asyncio
    async def test_stop_cancels_in_flight_and_queued_callers(self):
        queue = RedditRequestQueue()
        started = asyncio.Event()
        release = asyncio.Event()

        async def blocked(value):
            started.set()
            await release.wait()
            return value

        first = asyncio.create_task(queue.enqueue(blocked, 1))
        await started.wait()
        second = asyncio.create_task(queue.enqueue(blocked, 2))
        await asyncio.sleep(0)

        await queue.stop()

        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(asyncio.CancelledError):
            await second
        assert queue._queue.empty()

    @pytest.mark.asyncio
    async def test_stop_does_not_wait_for_callback_suppressing_cancellation(
        self, virtual_clock,
    ):
        queue = RedditRequestQueue()
        started = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()

        async def noncooperative():
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            finally:
                finished.set()

        caller = asyncio.create_task(queue.enqueue(noncooperative))
        await started.wait()
        started_at = time.monotonic()
        await queue.stop()
        elapsed = time.monotonic() - started_at

        assert elapsed < 0.5  # virtual seconds: the stop grace (1s) was not waited out
        with pytest.raises(asyncio.CancelledError):
            await caller

        release.set()
        await asyncio.wait_for(finished.wait(), timeout=1)

    @pytest.mark.asyncio
    async def test_burst_within_reddits_window_is_not_held(self, virtual_clock):
        """Reddit counts 100 reads per 10 minutes, bursts included. Counting 10 per minute held the read after
        the eighth for about 14 s, past fetch's timeout, so every read after two searches and three threads failed."""
        queue = RedditRequestQueue()

        async def read():
            return "ok"

        start = time.monotonic()
        for _ in range(40):
            assert await queue.enqueue(read, _queue_timeout=10) == "ok"
        assert time.monotonic() - start == 0  # virtual seconds

        await queue.stop()

    @pytest.mark.asyncio
    async def test_never_sends_more_than_reddits_budget_in_ten_minutes(self, virtual_clock):
        """100 reads in any ten minutes; the last 20 are spaced so a thread's two reads fit fetch's default timeout."""
        queue = RedditRequestQueue()
        sent = []

        async def read():
            sent.append(time.monotonic())

        for _ in range(100):
            await queue.enqueue(read, _queue_timeout=10)
        with pytest.raises(RedditReadHeldError, match=r"100 of 100 reads per 10 minutes are used"):
            await queue.enqueue(read, _queue_timeout=30)
        held_at = time.monotonic()
        for _ in range(60):
            await queue.enqueue(read, _queue_timeout=600)

        assert held_at == sent[99]  # refused at once, not after its timeout
        assert len(sent) == 160
        assert all(later - earlier >= 600 for earlier, later in zip(sent, sent[100:], strict=False))

        await queue.stop()

    @pytest.mark.asyncio
    async def test_reddits_own_budgets_hold_reads_until_their_window_ends(self, virtual_clock):
        # Header values as Reddit sent them on 2026-12-21: a JSON read costs
        # three units of 100, and GraphQL reads have a budget of their own.
        queue = RedditRequestQueue()
        sent = 0

        async def json_read():
            nonlocal sent
            sent += 1
            used = 3 * sent
            queue.note_usage(
                {"x-ratelimit-used": f"{used}", "x-ratelimit-remaining": f"{100 - used}.0", "x-ratelimit-reset": "240"}
            )
            return "ok"

        async def graphql_read():
            queue.note_usage(
                {"x-ratelimit-used": "1", "x-ratelimit-remaining": "549.0", "x-ratelimit-reset": "240"}, graphql=True
            )
            return "ok"

        for _ in range(33):
            assert await queue.enqueue(json_read, _queue_timeout=10) == "ok"
        with pytest.raises(RedditReadHeldError, match="99 of 100 units"):
            await queue.enqueue(json_read, _queue_timeout=30)
        assert await queue.enqueue(graphql_read, _queue_timeout=10, _graphql=True) == "ok"
        await asyncio.sleep(242)
        assert await queue.enqueue(json_read, _queue_timeout=5) == "ok"
        assert sent == 34

        await queue.stop()
