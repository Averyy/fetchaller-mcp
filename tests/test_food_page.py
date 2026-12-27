"""Grocery dispatcher and its fetch.py wiring (offline)."""

import importlib
import pkgutil
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

from fetchaller.cache.response_cache import ResponseCache
from fetchaller.food import page
from fetchaller.food.page import SiteHandler, get_grocery
from fetchaller.tools.fetch import _fetch_url_impl, default_timeout, fetch_url
from tests.food_fakes import resp


async def _allow_host(hostname):
    from fetchaller.security.ssrf import HostVerdict

    return HostVerdict(hostname, False, ["93.184.216.34"])


@pytest.fixture
def sites(monkeypatch):
    lst: list[SiteHandler] = []
    monkeypatch.setattr(page, "SITES", lst)
    monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow_host)
    return lst


def make(name, host, result, calls=None):
    async def handler(url, *, timeout, browser_solver):
        if calls is not None:
            calls.append((name, url, timeout, browser_solver))
        return result

    return SiteHandler(name, {host}, lambda u: host in u, handler)


async def test_no_sites_returns_none(sites):
    assert await get_grocery("https://a.test/x", timeout=5) is None


async def test_first_match_wins(sites):
    sites += [make("one", "a.test", {"content": "1"}), make("two", "a.test", {"content": "2"})]
    assert await get_grocery("https://a.test/x", timeout=5) == {"content": "1", "site": "one"}


async def test_none_falls_through_without_trying_later_sites(sites):
    calls = []
    sites += [make("one", "a.test", None, calls), make("two", "a.test", {"content": "2"}, calls)]
    assert await get_grocery("https://a.test/x", timeout=5) is None
    assert [c[0] for c in calls] == ["one"]


async def test_a_page_that_another_site_answered_is_not_handed_over(sites):
    """A browser that solves a check follows redirects itself, so an answer can come from a host nobody vetted."""
    ours, other = (resp(200, "<p>x</p>", url=f"https://{host}/x") for host in ("a.test", "other.test"))
    sites.append(make("one", "a.test", {"page": ours}))
    assert (await get_grocery("https://a.test/x", timeout=5))["page"] is ours
    sites[:] = [make("one", "a.test", {"page": other})]
    assert "other.test" in (await get_grocery("https://a.test/x", timeout=5))["error"]


async def test_error_passes_through_and_args_forwarded(sites):
    calls = []
    sites.append(make("one", "a.test", {"error": "boom"}, calls))
    out = await get_grocery("https://a.test/x", timeout=7, browser_solver="S")
    assert out["error"] == "boom" and calls[0][2:] == (7, "S")


async def test_a_handler_that_breaks_is_an_error_naming_the_site_and_is_logged_with_its_traceback(sites, capsys):
    async def broken(url, *, timeout, browser_solver):
        return {"x": 1}["price"]  # a site module tripping over a layout it does not know

    sites.append(SiteHandler("fakegrocer", {"fakegrocer.test"}, lambda u: True, broken))
    out = await get_grocery("https://fakegrocer.test/p/9?token=secret", timeout=5)
    assert out["site"] == "fakegrocer" and "fakegrocer" in out["error"] and "could not be read" in out["error"]
    assert "KeyError" not in out["error"] and "price" not in out["error"]
    logged = capsys.readouterr().err
    assert logged.count("\n") == 1 and "fakegrocer" in logged and "https://fakegrocer.test/" in logged
    assert "KeyError" in logged and "in broken" in logged and "secret" not in logged


async def test_fetch_integration_returns_markdown(sites):
    sites.append(make("fake", "fakegrocer.test", {"content": "# Hi\n"}))
    out = await _fetch_url_impl("https://fakegrocer.test/p/1", timeout=5)
    assert out["content"].startswith("# Hi") and out["content_type"] == "markdown"
    assert out["url"] == "https://fakegrocer.test/p/1"


async def test_fetch_integration_error_has_no_site_key(sites):
    sites.append(make("fake", "fakegrocer.test", {"error": "nope"}))
    out = await _fetch_url_impl("https://fakegrocer.test/p/2", timeout=5)
    assert out == {"error": "nope"}


@pytest.mark.parametrize(("partial", "reads"), [(True, 2), (False, 1)])
async def test_only_a_complete_answer_is_served_from_the_cache(sites, partial, reads):
    calls = []
    sites.append(make("fake", "fakegrocer.test", {"content": "# Hi", "partial": partial}, calls))
    cache = ResponseCache()
    for _ in range(2):
        out = await fetch_url("https://fakegrocer.test/p/4", timeout=5, cache=cache)
        assert out["content"].startswith("# Hi")
    assert len(calls) == reads


def test_a_fresh_process_claims_shop_addresses():
    code = (
        "import sys\n"
        "from fetchaller.food import page\n"
        "print([url for url in sys.argv[1:] if not page.is_grocery(url)])"
    )
    urls = ["https://www.bestbuy.ca/en-ca/product/17881227", "https://www.staples.ca/search?query=stapler"]
    done = subprocess.run([sys.executable, "-c", code, *urls], capture_output=True, text=True)
    assert done.stdout.strip() == "[]", done.stdout + done.stderr


async def test_fetch_integration_raw_skips_handler(sites, monkeypatch):
    # Block the host so the generic path stops at the SSRF gate: an offline
    # test must never open a connection.
    async def _block_host(hostname):
        from fetchaller.security.ssrf import HostVerdict

        return HostVerdict(hostname, True, [])

    monkeypatch.setattr("fetchaller.tools.fetch.check_host", _block_host)
    calls = []
    sites.append(make("fake", "fakegrocer.test", {"content": "x"}, calls))
    out = await _fetch_url_impl("https://fakegrocer.test/p/3", timeout=1, raw=True)
    assert calls == []
    assert "error" in out


def test_registered_site_names_are_unique():
    from fetchaller.food import page as real

    real.load_sites()
    names = [site.name for site in real.SITES]
    assert names, "no grocery site registered"
    assert len(names) == len(set(names)), sorted(n for n in set(names) if names.count(n) > 1)


def test_registering_a_name_again_replaces_it(monkeypatch):
    registry: list[SiteHandler] = []
    monkeypatch.setattr(page, "_REGISTRY", registry)
    first, second = make("same", "a.example", {"content": "1"}), make("same", "a.example", {"content": "2"})
    page.register(first)
    page.register(second)
    assert registry == [second]


def test_a_site_imported_while_sites_is_swapped_still_registers_for_real(monkeypatch):
    from fetchaller.food import page as real

    real_list = real._REGISTRY
    monkeypatch.setattr(real, "SITES", [])
    real.register(SiteHandler("zz_probe", {"zz.test"}, lambda u: False, None))
    try:
        assert real.SITES == []
        assert [s.name for s in real_list if s.name == "zz_probe"] == ["zz_probe"]
    finally:
        real_list[:] = [s for s in real_list if s.name != "zz_probe"]


def _site_modules() -> list[str]:
    from fetchaller.food import sites

    return sorted(info.name for info in pkgutil.iter_modules(sites.__path__) if not info.name.startswith("_"))


@pytest.mark.parametrize("name", _site_modules())
def test_every_site_module_registers_a_handler_with_its_hosts(name):
    from fetchaller.food import page as real

    module = importlib.import_module(f"fetchaller.food.sites.{name}")
    real.load_sites()
    handlers = [site for site in real.SITES if site.handler.__module__ == module.__name__]
    assert handlers, f"food/sites/{name}.py registers no SiteHandler"
    assert all(site.hosts for site in handlers)


async def test_only_the_handlers_on_the_urls_host_are_asked(sites):
    asked = []

    def matcher(name):
        return lambda url: asked.append(name) or True

    async def handler(url, *, timeout, browser_solver):
        return {"content": "x"}

    sites += [SiteHandler("a", {"a.test"}, matcher("a"), handler), SiteHandler("b", {"b.test"}, matcher("b"), handler)]
    assert (await get_grocery("https://b.test/p/1", timeout=5))["site"] == "b"
    assert asked == ["b"]
    assert await get_grocery("https://c.test/p/1", timeout=5) is None and asked == ["b"]


def _urls() -> set[str]:
    """Every URL in the site readers' tests and their recorded pages."""
    here = Path(__file__).parent
    texts = [p.read_text() for area in ("food", "shop") for p in here.glob(f"test_{area}_*.py")]
    texts += [p.read_text(errors="replace") for area in ("food", "shops")
              for p in (here / "fixtures" / area).rglob("*") if p.is_file()]
    return {url for text in texts for url in re.findall(r"https?://[^\s\"'<>()\\{}|^`]+", text)}


def _host_and_path(url: str) -> tuple[str, str]:
    try:
        parts = urlsplit(url)
        return (parts.hostname or "").lower(), urlunsplit(("", "", parts.path or "/", parts.query, ""))
    except ValueError:
        return "", ""


def test_a_handler_never_matches_a_url_off_its_own_hosts():
    """The dispatcher asks a handler only about URLs on the hosts it lists, so the list must hold every host it
    serves, and no URL it matches on one of them may be its on another host."""
    from fetchaller.food import page as real

    real.load_sites()
    handlers = list(real.SITES)
    urls = sorted(_urls())
    for url in urls:  # as written: a URL a handler matches is on one of its hosts
        host = _host_and_path(url)[0]
        for site in handlers:
            assert host in site.hosts or not site.matches(url), f"{site.name} matches {url} but does not list {host}"
    others = [sorted(site.hosts)[0] for site in handlers]
    paths = sorted({_host_and_path(url)[1] for url in urls} - {""})
    tried = dict.fromkeys((site.name for site in handlers), 0)
    for i, site in enumerate(handlers):
        for path in paths:
            host = next((h for h in sorted(site.hosts) if site.matches(f"https://{h}{path}")), None)
            if host is None:
                continue
            other = next(h for h in others[i + 1:] + others[:i] if h not in site.hosts)
            for off in ("example.com", f"evil-{host}", f"{host}.example.com", other):
                url = f"https://{off}{path}"
                assert not site.matches(url), f"{site.name} matches {url}, which is not on its hosts"
            tried[site.name] += 1
    assert all(tried.values()), tried  # the recorded pages give every handler URLs of its own to move


async def test_a_handler_that_raises_while_matching_leaves_fetch_on_the_html_path(sites, monkeypatch):
    from types import SimpleNamespace

    from fetchaller.security.ssrf import HostVerdict

    async def _allow(hostname):
        return HostVerdict(hostname, False, ["93.184.216.34"])

    called, sent = [], []

    def broken(url):
        called.append(url)
        raise RuntimeError("broken site module")

    async def _status_only(self, *args, **kwargs):  # the HTML path's request, answered with a bare 404
        sent.append(args[-1])
        return SimpleNamespace(status_code=404, url=args[-1], headers={}, text="", content=b"")

    monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow)
    monkeypatch.setattr("wafer.AsyncSession.get", _status_only)
    monkeypatch.setattr("wafer.AsyncSession.request", _status_only)
    sites.append(SiteHandler("broken", {"fakegrocer.test"}, broken, None, cold_solve=True))
    # fetch's timeout is chosen before anything is sent: the broken matcher runs there and leaves the configured one
    assert default_timeout("https://fakegrocer.test/p/4", 10) == 10 and called
    out = await _fetch_url_impl("https://fakegrocer.test/p/4", timeout=5)
    assert sent == ["https://fakegrocer.test/p/4"]  # read on the HTML path, not answered by the grocery dispatcher
    assert "404" in out["error"] and "broken site module" not in out["error"]


def test_a_site_module_that_fails_to_import_leaves_the_others_registered(monkeypatch):
    from fetchaller.food import page as real

    listed = pkgutil.iter_modules

    def with_a_broken_module(path):
        yield from listed(path)
        yield pkgutil.ModuleInfo(None, "zz_missing_site", False)

    monkeypatch.setattr(real.pkgutil, "iter_modules", with_a_broken_module)
    monkeypatch.setattr(real, "_loaded", False)
    real.load_sites()
    assert real.is_grocery("https://www.metro.ca/en/online-grocery/aisles/pantry/p/065633134652")


async def test_a_page_priced_where_the_caller_is_placed_is_read_again_not_served_from_the_cache(sites, monkeypatch):
    """The store behind a Walmart.ca, Voila or unpinned Kroger price is picked from the caller's IP or the
    session at read time, so a cached page can carry another store's prices: only other sites' pages are cached."""
    from fetchaller.cache.response_cache import ResponseCache
    from fetchaller.security.ssrf import HostVerdict

    async def _allow(hostname):
        return HostVerdict(hostname, False, [])

    reads = []

    async def handle(url, *, timeout, browser_solver):
        reads.append(url)
        return {"content": f"# page {len(reads)}"}

    monkeypatch.setattr("fetchaller.tools.fetch.check_host", _allow)
    sites.append(SiteHandler("placed", {"placed.test"}, lambda url: True, handle, location_by_caller=True))
    sites.append(SiteHandler("pinned", {"pinned.test"}, lambda url: True, handle))
    cache = ResponseCache()
    for url in ("https://placed.test/p/1", "https://pinned.test/p/1"):
        for _ in range(2):
            assert "content" in await _fetch_url_impl(url, timeout=5, cache=cache)
    assert reads == ["https://placed.test/p/1", "https://placed.test/p/1", "https://pinned.test/p/1"]
