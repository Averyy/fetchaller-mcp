"""Tests for per-domain rate limiting.

Every pacing test takes ``virtual_clock`` (tests/conftest.py): waits pass in virtual seconds, so the spacing is
asserted exactly and no test sleeps.
"""

import asyncio
import time

import pytest

from fetchaller.ratelimit import BackoffActive, DomainRateLimiter


class TestDomainRateLimiter:
    """DomainRateLimiter enforces minimum spacing between requests."""

    @pytest.mark.asyncio
    async def test_first_call_applies_jitter_only(self, virtual_clock):
        """First call should not wait for the base interval (no prior request)."""
        limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
        start = time.monotonic()
        await limiter.wait()
        assert time.monotonic() == start

    @pytest.mark.asyncio
    async def test_enforces_minimum_interval(self, virtual_clock):
        """Second call must wait min_interval since the first."""
        limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
        await limiter.wait()
        start = time.monotonic()
        await limiter.wait()
        assert time.monotonic() - start == pytest.approx(5.0)

    @pytest.mark.asyncio
    async def test_extra_delay_adds_to_interval(self, virtual_clock):
        """extra_delay should extend the minimum wait beyond the base interval."""
        limiter = DomainRateLimiter(min_interval=3.0, jitter=(0.0, 0.0))
        await limiter.wait()
        start = time.monotonic()
        await limiter.wait(extra_delay=4.0)
        assert time.monotonic() - start == pytest.approx(7.0)  # 3 s base + 4 s extra

    @pytest.mark.asyncio
    async def test_no_extra_wait_after_sufficient_time(self, virtual_clock):
        """If enough time has passed, wait() should not wait at all."""
        limiter = DomainRateLimiter(min_interval=2.0, jitter=(0.0, 0.0))
        await limiter.wait()
        await asyncio.sleep(4.0)  # more than min_interval
        start = time.monotonic()
        await limiter.wait()
        assert time.monotonic() == start

    @pytest.mark.asyncio
    async def test_jitter_adds_to_the_interval(self, virtual_clock):
        """Jitter adds time beyond the base interval."""
        limiter = DomainRateLimiter(min_interval=0.0, jitter=(2.0, 2.0))
        await limiter.wait()  # First call
        start = time.monotonic()
        await limiter.wait()
        assert time.monotonic() - start == pytest.approx(2.0)

    @pytest.mark.asyncio
    async def test_serializes_concurrent_calls(self, virtual_clock):
        """Concurrent wait() calls should serialize, not overlap."""
        limiter = DomainRateLimiter(min_interval=3.0, jitter=(0.0, 0.0))
        timestamps: list[float] = []

        async def record():
            await limiter.wait()
            timestamps.append(time.monotonic())

        await asyncio.gather(record(), record(), record())
        gaps = [b - a for a, b in zip(timestamps, timestamps[1:])]
        assert gaps == [pytest.approx(3.0), pytest.approx(3.0)]

    @pytest.mark.asyncio
    async def test_server_requested_defer_blocks_next_call(self, virtual_clock):
        limiter = DomainRateLimiter(min_interval=0.0, jitter=(0.0, 0.0))
        limiter.defer(5.0)

        start = time.monotonic()
        await limiter.wait()

        assert time.monotonic() - start == pytest.approx(5.0)

    @pytest.mark.asyncio
    async def test_defer_while_waiter_is_sleeping_extends_existing_wait(self, virtual_clock):
        limiter = DomainRateLimiter(min_interval=4.0, jitter=(0.0, 0.0))
        await limiter.wait()

        start = time.monotonic()
        waiter = asyncio.create_task(limiter.wait())
        await asyncio.sleep(1.0)  # the waiter is 1 s into its 4 s slot when the hold starts
        limiter.defer(8.0)
        await waiter

        assert time.monotonic() - start == pytest.approx(9.0)  # the hold's end, not the slot's

    @pytest.mark.asyncio
    async def test_fail_on_backoff_raises_immediately_when_backoff_active(self, virtual_clock):
        limiter = DomainRateLimiter(min_interval=0.0, jitter=(0.0, 0.0))
        limiter.defer(60.0)

        start = time.monotonic()
        with pytest.raises(BackoffActive) as exc:
            await limiter.wait(fail_on_backoff=True)
        assert time.monotonic() == start  # virtual seconds: it waited not at all
        assert exc.value.remaining == pytest.approx(60.0)

    @pytest.mark.asyncio
    async def test_fail_on_backoff_queued_waiter_fails_fast_when_first_defers(self, virtual_clock):
        limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
        await limiter.wait(fail_on_backoff=True)
        first_time = limiter._last_time

        start = time.monotonic()
        queued = asyncio.create_task(limiter.wait(fail_on_backoff=True))
        await asyncio.sleep(1.0)  # virtual: the queued caller is 1 s into its 5 s slot when the hold starts
        limiter.defer(60.0)
        with pytest.raises(BackoffActive) as exc:
            await queued
        assert time.monotonic() - start == pytest.approx(1.0)  # it failed when the hold began, not at its slot
        assert exc.value.remaining == pytest.approx(60.0)
        assert limiter._last_time == first_time

    @pytest.mark.asyncio
    async def test_relative_state_never_reads_wall_clock(self, monkeypatch):
        from fetchaller import ratelimit

        monkeypatch.setattr(
            ratelimit.time,
            "time",
            lambda: (_ for _ in ()).throw(
                AssertionError("wall clock used")
            ),
        )
        limiter = DomainRateLimiter(
            min_interval=0.0, jitter=(0.0, 0.0)
        )

        limiter.defer(0)
        await limiter.wait()


class TestCrossModuleCoordination:
    """Shared limiter enforces spacing across different operations."""

    @pytest.mark.asyncio
    async def test_product_after_search_respects_base_interval(self, virtual_clock):
        """A 'product' call after 'search' waits the base interval, not the search's extra delay."""
        limiter = DomainRateLimiter(min_interval=5.0, jitter=(0.0, 0.0))
        await limiter.wait(extra_delay=3.0)  # search
        start = time.monotonic()
        await limiter.wait()  # product
        assert time.monotonic() - start == pytest.approx(5.0)

    @pytest.mark.asyncio
    async def test_search_after_product_respects_full_interval(self, virtual_clock):
        """A 'search' call after 'product' waits base + extra_delay."""
        limiter = DomainRateLimiter(min_interval=3.0, jitter=(0.0, 0.0))
        await limiter.wait()  # product
        start = time.monotonic()
        await limiter.wait(extra_delay=4.0)  # search
        assert time.monotonic() - start == pytest.approx(7.0)
