"""Fakes the grocery site tests share: a recorded answer, a wafer session that replays answers in order, and a
runner that puts a session on a site module's transport and calls its handler."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from fetchaller import ratelimit


def resp(status=200, text="", headers=None, challenge_type=None, url=""):
    return SimpleNamespace(status_code=status, text=text, content=text.encode(), headers=headers or {},
                           challenge_type=challenge_type, url=url)


class FakeSession:
    """Answers each ``request`` with the next response (an exception among them is raised)."""

    def __init__(self, *responses):
        self.request = AsyncMock(side_effect=list(responses))

    def urls(self):
        return [c.args[1] for c in self.request.call_args_list]


def fast_limiter() -> ratelimit.DomainRateLimiter:
    return ratelimit.DomainRateLimiter(min_interval=0.0, jitter=(0.0, 0.0))


def runner(module):
    """``run(url, session, timeout=60, solver=None)``: ``session`` answers for ``solver`` on ``module.transport``,
    then the module's handler reads ``url``."""

    async def run(url, session, timeout=60, solver=None):
        module.transport.sessions[solver] = session
        return await module.handle(url, timeout=timeout, browser_solver=solver)

    return run
