"""Every wafer session a grocery module can open is closed by ``food.close_all``, which the server's shutdown
cleanup calls. Holders register themselves (every ``Transport`` as it is built, and the readers that keep
sessions of their own), so a new site module cannot be left out."""

import gc
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fetchaller import food
from fetchaller.food import _base, ahold, algolia, kroger, page
from fetchaller.food.sites._http import Transport

FOOD = Path(food.__file__).parent


def _session():
    return SimpleNamespace(close=AsyncMock())


def test_a_module_that_builds_a_wafer_session_registers_what_holds_it():
    for path in sorted(FOOD.rglob("*.py")):
        source = path.read_text()
        if re.search(r"(?<!with )wafer\.AsyncSession\(", source):
            assert "close_at_shutdown" in source, (
                f"food/{path.relative_to(FOOD)} builds a wafer session that close_all cannot reach: read through "
                "sites/_http.Transport, or register the holder with _base.close_at_shutdown")


async def test_close_all_closes_every_session_the_grocery_modules_hold():
    page.load_sites()
    transports = [holder for holder in _base.holders() if isinstance(holder, Transport)]
    assert len(transports) >= len(page.SITES)  # the site modules build theirs at import
    sessions = []
    for transport in transports:
        plain, solved = _session(), _session()
        transport.sessions.update({None: plain, object(): solved})
        sessions += [plain, solved]
    algolia._session = _session()
    kroger._sessions["x"] = _session()
    ahold._sessions["x"] = _session()
    sessions += [algolia._session, kroger._sessions["x"], ahold._sessions["x"]]

    await food.close_all()

    assert not any(session.close.called for session in sessions)  # dropped: a wafer session has no close()
    assert not any(transport.sessions for transport in transports)
    assert algolia._session is None and not kroger._sessions and not ahold._sessions


def test_a_throwaway_transport_leaves_the_registry_when_dropped():
    from fetchaller import ratelimit

    transport = Transport("throwaway", ratelimit.DomainRateLimiter(min_interval=0.0))
    assert transport in _base.holders()
    del transport
    gc.collect()
    assert not any(getattr(h, "label", None) == "throwaway" for h in _base.holders())


async def test_server_cleanup_calls_close_all(monkeypatch):
    from fetchaller.server import cleanup_server

    close_all = AsyncMock()
    monkeypatch.setattr(food, "close_all", close_all)
    await cleanup_server(SimpleNamespace())
    close_all.assert_awaited_once()
