"""Dispatcher for store sites: the URL's host picks the handlers, and the first of them that matches wins.

A site adds a module (``food/sites/<site>.py``, or ``shops/<site>.py`` for a shop that is not a grocer) that
registers a ``SiteHandler`` naming the hosts it serves; every module in either package whose name does not start
with ``_`` is imported automatically. A handler
returns ``{"content": markdown}``, an ``{"error": ...}``, None for a page it has not asked for, which takes the
ordinary HTML path, or ``{"page": response}`` for one it read and has no reader for, which fetch converts instead of
asking the site again.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ._base import SourceError, compact_traceback, log


@dataclass(frozen=True)
class SiteHandler:
    name: str
    hosts: frozenset[str]  # every hostname ``matches`` accepts (www. and bare alike); stored lower case
    matches: Callable[[str], bool]
    handler: Callable[..., Awaitable[dict | None]]  # (url, *, timeout, browser_solver)
    # A cold read can need a browser solve (or pacing waits) that outlasts fetch's 10 s default; such a site
    # gets fetch's longer default timeout when the caller names none (tools/fetch.default_timeout).
    cold_solve: bool = False
    # The store or region behind its prices is picked at read time (the caller's IP, the session the server
    # gives), so its pages are never served from fetch's response cache: one cached under another store would be.
    location_by_caller: bool = False

    def __post_init__(self) -> None:
        hosts = frozenset(h.lower() for h in self.hosts) if not isinstance(self.hosts, str) else frozenset()
        if not hosts or any(not h or "/" in h or ":" in h for h in hosts):
            raise ValueError(f"grocery site {self.name!r} must name the hostnames it serves, not {self.hosts!r}")
        object.__setattr__(self, "hosts", hosts)


SITES: list[SiteHandler] = []
# Site modules register once, at first import. They always write to this list, never to whatever ``SITES``
# currently names: a test that swaps ``SITES`` while a site module is first imported would otherwise lose
# that site for every later test.
_REGISTRY = SITES


def register(site: SiteHandler) -> SiteHandler:
    """Add a handler; one with the same name (a reloaded module) replaces the old one in place."""
    for i, existing in enumerate(_REGISTRY):
        if existing.name == site.name:
            _REGISTRY[i] = site
            return site
    _REGISTRY.append(site)
    return site


_loaded = False


def load_sites() -> None:
    """Import every site module in ``food/sites`` and ``shops`` once; each registers itself. A module that fails to
    import is logged and left out, so its URLs take the ordinary HTML path and every other site still works."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    from .. import shops
    from . import sites

    for package in (sites, shops):
        for info in pkgutil.iter_modules(package.__path__):
            if info.name.startswith("_"):
                continue
            try:
                importlib.import_module(f"{package.__name__}.{info.name}")
            except Exception as exc:  # noqa: BLE001 - one broken site module must not take the others down
                log(f"site module {info.name} failed to import ({type(exc).__name__}: {exc}); its URLs take the "
                    "HTML path")


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def handlers_for(url: str) -> list[SiteHandler]:
    """The registered handlers serving the URL's host, in registration order; no other handler is asked."""
    load_sites()
    host = _host(url)
    return [site for site in SITES if host in site.hosts] if host else []


def is_grocery(url: str) -> bool:
    return any(site.matches(url) for site in handlers_for(url))


def caches_output(url: str) -> bool:
    """Whether fetch may serve this grocery page from its response cache (see ``location_by_caller``)."""
    return not any(site.location_by_caller and site.matches(url) for site in handlers_for(url))


def needs_cold_solve(url: str) -> bool:
    """Whether the grocery site that reads ``url`` can need a browser solve on a cold read."""
    return any(site.cold_solve and site.matches(url) for site in handlers_for(url))


async def get_grocery(url: str, *, timeout: float, browser_solver: Any = None) -> dict | None:
    """First matching handler decides. Successful and error results carry the
    handler's ``site`` name; None means no site matched or the handler declined.
    A handler's own bug (any exception but a SourceError) is logged with its traceback
    and answered as an error naming the site."""
    for site in handlers_for(url):
        if not site.matches(url):
            continue
        try:
            result = await site.handler(url, timeout=timeout, browser_solver=browser_solver)
        except SourceError as exc:  # a handler that let one through, e.g. an empty past-the-end listing
            result = {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - a site module's own bug (never a cancellation: BaseException)
            log(f"{site.name} could not read {url}: {compact_traceback(exc)}", max_length=2000)
            result = {"error": f"{site.name}: {url} could not be read; the reader failed on what the site sent "
                               "(a site layout change?). The failure is logged."}
        if result is None:
            return None
        if "page" in result and (host := _host(str(result["page"].url))) not in site.hosts:
            result = {"error": f"{url} led to another site ({host}) while a bot check was being solved; "
                               "fetch that site's address directly."}
        return {**result, "site": site.name}
    return None
