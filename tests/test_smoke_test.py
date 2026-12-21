"""Semantic gates for the live MCP smoke test."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from scripts import smoke_test
from scripts.smoke_test import (
    _BLOCKED_RESPONSE,
    EXPECTED_TOOLS,
    LIVE_SUITE_EXEMPT,
    Result,
    _has_real_price,
    _stdio_server_parameters,
    _validate_alibaba_product,
    _validate_alibaba_search,
    _validate_aliexpress_product,
    _validate_aliexpress_search,
    _validate_browse_reddit,
    _validate_fetch,
    _validate_marketplace,
    _validate_realtor,
    _validate_search_reddit,
    _validate_web_search,
    run_live_tool_suite,
)


def test_stdio_gate_defaults_to_current_interpreter(monkeypatch) -> None:
    monkeypatch.delenv("SMOKE_STDIO_COMMAND", raising=False)

    parameters = _stdio_server_parameters()

    assert parameters.command == smoke_test.sys.executable
    assert parameters.args == ["-m", "fetchaller.main"]


def test_stdio_gate_accepts_an_explicit_container_command(monkeypatch) -> None:
    monkeypatch.setenv(
        "SMOKE_STDIO_COMMAND",
        '["docker","run","--rm","-i","fetchaller-mcp:test"]',
    )

    parameters = _stdio_server_parameters()

    assert parameters.command == "docker"
    assert parameters.args == [
        "run",
        "--rm",
        "-i",
        "fetchaller-mcp:test",
    ]


@pytest.mark.parametrize(
    "encoded",
    [
        "{",
        "{}",
        "[]",
        '[""]',
        '["docker", 1]',
        '["docker", "bad\\u0000argument"]',
    ],
)
def test_stdio_gate_rejects_invalid_commands(monkeypatch, encoded) -> None:
    monkeypatch.setenv("SMOKE_STDIO_COMMAND", encoded)

    with pytest.raises(ValueError, match="JSON string array"):
        _stdio_server_parameters()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Price: $12.50", True),
        ("Price: $0.00", False),
        ("Price: unavailable", False),
        ("Price: $0.00-$1.20", True),
        ("Price: Minimum order 100 pieces", False),
        ("Price: 100", False),
        ("Price: USD 12.50", True),
        ("Price: $1.43-2.49 per pieces", True),
        ("Price: $1.43 per piece", True),
        ("Price: $1.43 per minimum order 100 pieces", False),
    ],
)
def test_price_gate_requires_a_positive_amount(value: str, expected: bool) -> None:
    assert _has_real_price(value, "Price:") is expected


def test_basic_tool_semantic_gates_accept_complete_results() -> None:
    assert _validate_fetch("# Example Domain\n\nExample content") is None
    assert (
        _validate_browse_reddit(
            "r/Python · hot · 3 posts\n\n1. A post\n   https://www.reddit.com/r/Python/comments/abc123/\n"
        )
        is None
    )
    assert (
        _validate_search_reddit(
            'Search: "asyncio" in r/Python · relevance · all · 3 results\n\n'
            "1. A post\n"
            "   https://www.reddit.com/r/Python/comments/abc123/\n"
        )
        is None
    )
    assert (
        _validate_web_search(
            'Search: "Python asyncio documentation" | requested: google | page 1 | google: 1 | 1 total\n\n'
            "1. asyncio [google]\n"
            "   https://docs.python.org/3/library/asyncio.html\n"
        )
        is None
    )


def test_commerce_semantic_gates_accept_complete_results() -> None:
    aliexpress_id = "1005006727707575"
    assert (
        _validate_aliexpress_search(
            'Search: "usb c cable" | page 1 | 10 results\n\n'
            "1. Cable\n"
            "   Price: US $9.99\n"
            f"   https://www.aliexpress.com/item/{aliexpress_id}.html\n"
        )
        is None
    )
    assert (
        _validate_aliexpress_product(aliexpress_id)(
            "Cable title\n"
            f"https://www.aliexpress.com/item/{aliexpress_id}.html\n\n"
            "Price: US $9.99\n"
            "Store: Cable Store\n"
        )
        is None
    )

    alibaba_id = "1600486391522"
    assert (
        _validate_alibaba_search(
            'Search: "usb c cable" | page 1 | 10 results\n\n'
            "1. Cable\n"
            "   Price: US$0.50\n"
            "   https://www.alibaba.com/product-detail/cable_1600486391522.html\n"
        )
        is None
    )
    assert (
        _validate_alibaba_product(alibaba_id)(
            "# Cable\n\n"
            "**Price:** $1.43-2.49 per pieces\n"
            "**Supplier:** Example Supplier\n"
            "**Specifications:**\n"
            "- material: copper\n\n"
            f"https://www.alibaba.com/product-detail/_{alibaba_id}.html\n"
        )
        is None
    )


def test_aliexpress_reviews_only_is_not_a_product_success() -> None:
    validate = _validate_aliexpress_product("1005006727707575")
    reviews_only = "Rating: ★4.9 (100 reviews)\n\nRecent reviews:\n1. Great cable.\n"
    assert validate(reviews_only) is not None


def test_aliexpress_labeled_search_snapshot_is_a_product_success() -> None:
    aliexpress_id = "1005006727707575"
    validate = _validate_aliexpress_product(aliexpress_id)

    assert (
        validate(
            "Braided USB C Cable\n"
            f"https://www.aliexpress.com/item/{aliexpress_id}.html\n\n"
            "Price: US $9.99\n"
            "★4.8 | 5000+ sold\n"
            "Source: verified AliExpress search listing snapshot; "
            "full product modules were unavailable.\n"
        )
        is None
    )


def test_commerce_gates_reject_placeholder_or_empty_core_data() -> None:
    aliexpress_id = "1005006727707575"
    assert (
        _validate_aliexpress_product(aliexpress_id)(
            "Unknown Product\n"
            f"https://www.aliexpress.com/item/{aliexpress_id}.html\n"
            "Price: unavailable\n"
            "Specifications:\n"
        )
        is not None
    )
    assert (
        _validate_aliexpress_search(
            'Search: "usb c cable" | page 1 | 10 results\n'
            "Price: unavailable\n"
            f"https://www.aliexpress.com/item/{aliexpress_id}.html\n"
        )
        is not None
    )
    assert (
        _validate_aliexpress_product(aliexpress_id)(
            f"{aliexpress_id}\n"
            f"https://www.aliexpress.com/item/{aliexpress_id}.html\n"
            "Price: US $9.99\n"
            "Store: Cable Store\n"
        )
        is not None
    )
    # A title and price are a common challenge-shell shape.  The product tool
    # and the independent live smoke gate must agree that an actual detail
    # module is still required.
    assert (
        _validate_aliexpress_product(aliexpress_id)(
            f"Cable title\nhttps://www.aliexpress.com/item/{aliexpress_id}.html\nPrice: US $9.99\n"
        )
        is not None
    )
    # Shipping and SKU price maps can occur on a challenge/page shell and do
    # not satisfy the product parser's substantive-detail contract.
    for shell_detail in (
        "Shipping: Free delivery\n",
        "SKU Pricing:\n  SKU 1: US $9.99\n",
    ):
        assert (
            _validate_aliexpress_product(aliexpress_id)(
                f"Cable title\nhttps://www.aliexpress.com/item/{aliexpress_id}.html\nPrice: US $9.99\n{shell_detail}"
            )
            is not None
        )

    alibaba_id = "1600486391522"
    assert (
        _validate_alibaba_product(alibaba_id)(
            "# Product\n"
            "**Price:** unknown\n"
            "**Supplier:** Example Supplier\n"
            "**Specifications:**\n"
            f"https://www.alibaba.com/product-detail/_{alibaba_id}.html\n"
        )
        is not None
    )
    assert (
        _validate_alibaba_product(alibaba_id)(
            f"# {alibaba_id}\n"
            "**Price:** $0.50\n"
            "**Supplier:** Example Supplier\n"
            "**Specifications:**\n"
            "- material: copper\n"
            f"https://www.alibaba.com/product-detail/_{alibaba_id}.html\n"
        )
        is not None
    )
    assert (
        _validate_alibaba_search(
            'Search: "usb c cable" | page 1 | 10 results\n'
            "Price: N/A\n"
            "https://www.alibaba.com/product-detail/cable_1600486391522.html\n"
        )
        is not None
    )


def test_marketplace_gate_requires_multiple_sources_and_explicit_errors() -> None:
    complete = (
        '# Marketplace Search: "bicycle" | Toronto, ON\n\n'
        "## Kijiji\n"
        "https://www.kijiji.ca/v-bikes/example/1\n\n"
        "## Craigslist\n"
        "https://toronto.craigslist.org/tor/bik/d/example/1.html\n\n"
        "## Facebook Marketplace\n"
        "https://www.facebook.com/marketplace/item/1/\n"
    )
    assert _validate_marketplace(complete) is None
    assert _validate_marketplace(complete.replace("## Craigslist", "## Missing")) is not None
    partial = (
        '# Marketplace Search: "bicycle" | Toronto, ON\n\n'
        "## Kijiji\n"
        "https://www.kijiji.ca/v-bikes/example/1\n\n"
        "## Craigslist\n"
        "https://toronto.craigslist.org/tor/bik/d/example/1.html\n\n"
        "---\n"
        "**Errors:**\n\n"
        "- Facebook Marketplace: request denied\n"
    )
    assert _validate_marketplace(partial) is None
    assert _validate_marketplace(partial.replace("- Facebook", "- Missing")) is not None
    one_source = partial.replace(
        "## Craigslist\nhttps://toronto.craigslist.org/tor/bik/d/example/1.html",
        "- Craigslist: request denied",
    )
    assert _validate_marketplace(one_source) is not None


def test_realtor_gate_requires_priced_listing_and_url() -> None:
    complete = (
        "**10,801 listings for sale** in Toronto, ON, Canada\n\n"
        "1. **$549,900** — Example Street\n"
        "   https://www.realtor.ca/real-estate/30080910/example\n"
    )
    assert _validate_realtor(complete) is None
    assert _validate_realtor(complete.replace("https://", "about:")) is not None


def test_semantic_gates_reject_empty_or_error_shaped_text() -> None:
    validators = [
        _validate_fetch,
        _validate_browse_reddit,
        _validate_search_reddit,
        _validate_web_search,
        _validate_aliexpress_search,
        _validate_alibaba_search,
        _validate_marketplace,
        _validate_realtor,
    ]
    for validate in validators:
        assert validate("An upstream call returned some long but irrelevant text.") is not None


@pytest.mark.parametrize(
    "text",
    [
        "You've been blocked by network security",
        "Access Denied",
        "Verify that you are a human",
        "CAPTCHA verification",
        "Browser solve timed out",
    ],
)
def test_blocked_response_gate_recognizes_live_failure_shapes(text) -> None:
    assert _BLOCKED_RESPONSE.search(text)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answers", "passed", "calls"),
    [
        (["ok"], True, 1),
        (["refused", "ok"], True, 2),
        (["refused", "refused", "ok"], False, 2),
    ],
)
async def test_live_gate_retries_a_failed_call_once_and_says_so(monkeypatch, answers, passed, calls) -> None:
    monkeypatch.setattr(smoke_test, "_RETRY_PAUSE_SECONDS", 0)
    made = []

    class FakeSession:
        async def call_tool(self, name, arguments, **kwargs):
            del arguments, kwargs
            made.append(name)
            answer = answers[len(made) - 1]
            text = "Error: HTTP 403" if answer == "refused" else "# Example Domain\n\nA complete example page."
            return SimpleNamespace(
                is_error=answer == "refused",
                content=[SimpleNamespace(type="text", text=text)],
            )

    result = await smoke_test._call(FakeSession(), "fetch", {}, semantic_check=_validate_fetch)

    assert result.passed is passed
    assert len(made) == calls
    assert ("HTTP 403" in result.detail) is (calls == 2)


@pytest.mark.asyncio
async def test_shared_live_suite_calls_every_tool_and_uses_search_ids() -> None:
    class FakeSession:
        async def initialize(self):
            return SimpleNamespace(
                server_info=SimpleNamespace(
                    name="fetchaller",
                    version=smoke_test.__version__,
                )
            )

        async def list_tools(self):
            return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in EXPECTED_TOOLS])

    calls: list[tuple[str, dict]] = []

    async def fake_call(session, name, arguments, **kwargs):
        del session, kwargs
        calls.append((name, arguments))
        if name == "fetch" and arguments.get("url") == smoke_test._RFD_LISTING_URL:
            text = "https://forums.redflagdeals.com/viewtopic.php?t=2825375&p=41248872#p41248872"
        elif name == "search_aliexpress":
            text = "https://www.aliexpress.com/item/1005001234567890.html"
        elif name == "search_alibaba":
            text = "https://www.alibaba.com/product-detail/cable_1600123456789.html"
        elif name == "search_linkedin_jobs":
            text = "https://www.linkedin.com/jobs/view/4445926062"
        else:
            text = "semantic response"
        return Result(name, True, "ok", text)

    with (
        patch("scripts.smoke_test._call", side_effect=fake_call),
        patch(
            "scripts.smoke_test._pace_domain",
            new_callable=AsyncMock,
        ) as pace,
    ):
        results = await run_live_tool_suite(FakeSession())

    assert [name for name, _ in calls] == [
        "fetch",
        "fetch",  # redflagdeals listing
        "fetch",  # redflagdeals thread, id taken from the listing
        "browse_reddit",
        "search_reddit",
        "search",
        "search",
        "search",
        "search",
        "search_aliexpress",
        "get_aliexpress_product",
        "search_alibaba",
        "get_alibaba_product",
        "search_marketplace",
        "search_linkedin_jobs",
        "get_linkedin_job",
        "get_unifi_manual",
        "search_realtor",
    ]
    # Every registered tool must get a live call except the explicitly
    # exempt job boards; +3 for extra provider variants, +1 for stdio cleanliness, +2 for the two
    # RedFlagDeals fetch gates (listing, then the proof-of-work-gated thread).
    assert len(results) == len(EXPECTED_TOOLS) - len(LIVE_SUITE_EXEMPT) + 6
    assert calls[2] == (
        "fetch",
        {
            "url": "https://forums.redflagdeals.com/viewtopic.php?t=2825375",
            "maxTokens": 4000,
            "timeout": 90,
        },
    )
    assert calls[10] == (
        "get_aliexpress_product",
        {"product_id": "1005001234567890"},
    )
    assert calls[15] == ("get_linkedin_job", {"job_id": "4445926062"})
    assert calls[12] == (
        "get_alibaba_product",
        {"product_id": "1600123456789"},
    )
    assert pace.await_count == 9


@pytest.mark.asyncio
async def test_shared_live_suite_does_not_guess_product_ids_after_failed_search() -> None:
    class FakeSession:
        async def initialize(self):
            return SimpleNamespace(
                server_info=SimpleNamespace(
                    name="fetchaller",
                    version=smoke_test.__version__,
                )
            )

        async def list_tools(self):
            return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in EXPECTED_TOOLS])

    calls: list[str] = []

    async def fake_call(session, name, arguments, **kwargs):
        del session, arguments, kwargs
        calls.append(name)
        if name in {"search_aliexpress", "search_alibaba"}:
            return Result(name, False, "blocked", "Access Denied")
        return Result(name, True, "ok", "semantic response")

    with (
        patch("scripts.smoke_test._call", side_effect=fake_call),
        patch("scripts.smoke_test._pace_domain", new_callable=AsyncMock),
    ):
        results = await run_live_tool_suite(FakeSession())

    assert "get_aliexpress_product" not in calls
    assert "get_alibaba_product" not in calls
    by_name = {result.name: result for result in results}
    assert not by_name["get_aliexpress_product"].passed
    assert "not called" in by_name["get_aliexpress_product"].detail
    assert not by_name["get_alibaba_product"].passed
    assert "not called" in by_name["get_alibaba_product"].detail


@pytest.mark.asyncio
async def test_shared_live_suite_can_omit_credentialed_reddit_calls() -> None:
    class FakeSession:
        async def initialize(self):
            return SimpleNamespace(
                server_info=SimpleNamespace(
                    name="fetchaller",
                    version=smoke_test.__version__,
                )
            )

        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(name=name)
                    for name in EXPECTED_TOOLS
                ]
            )

    calls: list[str] = []

    async def fake_call(session, name, arguments, **kwargs):
        del session, arguments, kwargs
        calls.append(name)
        if name == "search_aliexpress":
            text = "https://www.aliexpress.com/item/1005001234567890.html"
        elif name == "search_alibaba":
            text = (
                "https://www.alibaba.com/product-detail/"
                "cable_1600123456789.html"
            )
        elif name == "search_linkedin_jobs":
            text = "https://www.linkedin.com/jobs/view/4445926062"
        else:
            text = "semantic response"
        return Result(name, True, "ok", text)

    with (
        patch("scripts.smoke_test._call", side_effect=fake_call),
        patch("scripts.smoke_test._pace_domain", new_callable=AsyncMock),
    ):
        await run_live_tool_suite(FakeSession(), skip_reddit=True)

    assert "browse_reddit" not in calls
    assert "search_reddit" not in calls
    assert "fetch" in calls


class TestExpectedToolsTracksTheServer:
    """`EXPECTED_TOOLS` is compared for exact equality, order included.

    It drifted silently when the eight tech-careers tools landed: the only
    check lived behind a full Docker build, so CI reported
    `FAIL initialize/list_tools: fetchaller 3.4.0; 20 tools` only after the
    image was built and pushed. This runs in the normal suite instead.
    """

    def _registered_in_order(self) -> list[str]:
        import pathlib
        import re

        src = pathlib.Path("src/fetchaller/server.py").read_text()
        seen: set[str] = set()
        order: list[str] = []
        for name in re.findall(r'name="([a-z_]+)"', src):
            if name not in seen:
                seen.add(name)
                order.append(name)
        return order

    def test_matches_the_servers_registration_order(self):
        assert EXPECTED_TOOLS == self._registered_in_order()

    def test_every_tech_careers_tool_is_covered(self):
        for name in (
            "search_eightfold_jobs",
            "search_workday_jobs",
            "search_oracle_jobs",
            "search_amazon_jobs",
            "search_google_jobs",
            "search_apple_jobs",
            "search_meta_jobs",
            "search_uber_jobs",
        ):
            assert name in EXPECTED_TOOLS, name

    def test_no_duplicates(self):
        assert len(EXPECTED_TOOLS) == len(set(EXPECTED_TOOLS))


class TestLiveSuiteExemptions:
    """The every-tool invariant is narrowed explicitly, never silently."""

    def test_exempt_tools_are_all_real_registered_tools(self):
        assert LIVE_SUITE_EXEMPT <= set(EXPECTED_TOOLS)

    def test_only_job_boards_are_exempt(self):
        # Exemption is for rate-limited third-party job boards. Anything else
        # skipping the live gate should be a deliberate, reviewed decision.
        #
        # The rule is "job-board tool", not the tighter `search_*_jobs` spelling
        # this once asserted: gojobs is a board whose tools are `search_gojobs`
        # and `get_gojobs_job`, and neither fits that pattern. Widened to the
        # property actually being protected rather than the naming accident.
        # "job" in the name was the rule until Indeed, whose tools are
        # `search_indeed` / `get_indeed_job` — the search one carries no such
        # token. The property actually being protected is "third-party job
        # board", which is not derivable from a name, so the boards are named.
        boards = ("jobs", "job", "gojobs", "gcjobs", "jobbank", "indeed", "oracle", "workday",
                  "eightfold", "amazon", "google_jobs", "apple", "meta", "uber")
        assert all(any(b in name for b in boards) for name in LIVE_SUITE_EXEMPT)

    def test_detail_tools_are_exempt_only_for_a_recorded_reason(self):
        # A *search* tool is exempt because calling it live is expensive or
        # rate-limited. A detail tool is cheap, so exempting one needs its own
        # justification — get_gojobs_job's is that OPS postings close, so any
        # hardcoded Job ID would fail on a date nobody chose. Keep this list
        # short and deliberate.
        detail_exempt = {name for name in LIVE_SUITE_EXEMPT if not name.startswith("search_")}
        # get_gojobs_job: OPS postings close, so a hardcoded Job ID fails on a
        # date nobody chose. get_indeed_job: same, plus Indeed is
        # Cloudflare-fronted and each posting is ~500KB.
        # get_gcjobs_job: federal postings close too, and the board serves a
        # closed posting as a normal page, so a fixed id would not even fail
        # loudly — it would start reporting "Closed" as though the tool broke.
        assert detail_exempt == {"get_gojobs_job", "get_indeed_job", "get_gcjobs_job"}

    def test_core_tools_are_never_exempt(self):
        for name in ("fetch", "search", "browse_reddit", "search_reddit", "search_realtor"):
            assert name not in LIVE_SUITE_EXEMPT, name


def test_web_provider_gate_rejects_fallback_but_accepts_deduplicated_all():
    from scripts.smoke_test import _validate_provider_web_search

    fallback = ('Search: "Python asyncio documentation" | requested: google | google: ERROR | ddg: 1 | 1 total\n\n'
                '1. asyncio [ddg]\n   https://docs.python.org/3/library/asyncio.html\n')
    assert _validate_provider_web_search(fallback, "google")
    all_sources = fallback.replace("google: ERROR | ddg: 1", "google: 1 | ddg: 1 | brave: 1").replace("[ddg]", "[google]")
    assert _validate_provider_web_search(all_sources, "all") is None


def test_web_provider_gate_without_brave_still_requires_google_and_ddg():
    from scripts.smoke_test import _validate_provider_web_search

    google_ddg = (
        'Search: "Python asyncio documentation" | requested: all | page 1 | '
        "google: 1 | ddg: 1 | brave: ERROR | 2 total\n\n"
        "1. asyncio [google]\n   https://docs.python.org/3/library/asyncio.html\n"
    )
    # Brave waived: `all` passes on Google's and DDG's results alone.
    assert _validate_provider_web_search(google_ddg, "all", require_brave=False) is None
    # Not waived: Brave's failure still fails the gate.
    assert _validate_provider_web_search(google_ddg, "all")
    # Waiving Brave never waives DDG.
    no_ddg = google_ddg.replace("ddg: 1", "ddg: ERROR")
    assert _validate_provider_web_search(no_ddg, "all", require_brave=False)


@pytest.mark.asyncio
async def test_live_suite_can_waive_the_brave_gate() -> None:
    class FakeSession:
        async def initialize(self):
            return SimpleNamespace(
                server_info=SimpleNamespace(name="fetchaller", version=smoke_test.__version__)
            )

        async def list_tools(self):
            return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in EXPECTED_TOOLS])

    providers: list[str] = []

    async def fake_call(session, name, arguments, **kwargs):
        del session, kwargs
        if name == "search":
            providers.append(arguments["provider"])
        return Result(name, True, "ok", "semantic response")

    with (
        patch("scripts.smoke_test._call", side_effect=fake_call),
        patch("scripts.smoke_test._pace_domain", new_callable=AsyncMock),
    ):
        await run_live_tool_suite(FakeSession(), skip_reddit=True, skip_brave=True)

    assert providers == ["google", "ddg", "all"]


def test_brave_link_gate_requires_a_resolved_destination():
    from scripts.smoke_test import _validate_brave_link_fetch

    assert _validate_brave_link_fetch(
        "[Brave result link resolved to https://docs.python.org/3/library/asyncio.html]\n\n# asyncio"
    ) is None
    assert _validate_brave_link_fetch("# some page")
    assert _validate_brave_link_fetch(
        "[Brave result link resolved to https://search.brave.com/go/v1/x]"
    )


@pytest.mark.asyncio
async def test_live_suite_opens_one_cloaked_brave_link() -> None:
    class FakeSession:
        async def initialize(self):
            return SimpleNamespace(
                server_info=SimpleNamespace(name="fetchaller", version=smoke_test.__version__)
            )

        async def list_tools(self):
            return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in EXPECTED_TOOLS])

    link = "https://search.brave.com/go/v1/" + "A" * 48
    fetched: list[str] = []

    async def fake_call(session, name, arguments, **kwargs):
        del session, kwargs
        if name == "search" and arguments["provider"] == "brave":
            return Result(name, True, "ok", f"1. asyncio [brave]\n   {link}\n")
        if name == "fetch":
            fetched.append(arguments["url"])
        return Result(name, True, "ok", "semantic response")

    with (
        patch("scripts.smoke_test._call", side_effect=fake_call),
        patch("scripts.smoke_test._pace_domain", new_callable=AsyncMock),
    ):
        await run_live_tool_suite(FakeSession(), skip_reddit=True, skip_brave=False)

    assert link in fetched
