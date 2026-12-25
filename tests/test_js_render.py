"""Tests for client-side-rendering detection.

fetchaller does not execute JavaScript. A client-rendered page therefore comes
back as a shell that extracts "successfully", and the caller records "this site
has no content" instead of "this needs a browser". The detector cannot fix that
— it exists so the answer is not mistaken for a complete one.

The false-positive tests matter as much as the positive ones: a warning that
fires on ordinary pages is one callers learn to ignore.
"""

from pathlib import Path

import pytest

from fetchaller.content.html import html_to_markdown
from fetchaller.content.js_render import (
    SHELL_TEXT_CHARS,
    collect_markers,
    collect_shell_evidence,
    describe,
    needs_dom_scan,
)

FIXTURES = Path(__file__).parent / "fixtures"
# Real captures (tests/fixtures/js_render/README.md): Greypoint's home page is a Vite shell, an empty
# <div id="root"> under a full set of metadata; framer.com is built in Framer.
GREYPOINT = (FIXTURES / "js_render" / "greypoint_home.html").read_text(encoding="utf-8")
FRAMER = (FIXTURES / "js_render" / "framer_home.html").read_text(encoding="utf-8")


class TestMarkerCollection:
    """Site pages are real captures. The short literals are generic markup for this detector's own
    visibility and emptiness rules; no real site's identity is claimed for them."""

    def test_framer_is_detected(self):
        assert "framer" in collect_markers(FRAMER)

    def test_empty_mount_point_is_detected(self):
        assert collect_markers(GREYPOINT) == ("mount-point",)

    def test_a_filled_mount_point_is_not_a_marker(self):
        html = '<html><body><div id="root"><h1>Server rendered</h1></div></body></html>'
        assert "mount-point" not in collect_markers(html)

    def test_empty_loading_container_is_detected(self):
        """A real results page whose AI answer is filled in after load: Brave Search's page 1
        (tests/fixtures/brave_search.md, 2026-10-25) ships that region as empty loading rows."""
        page = (FIXTURES / "brave_page1.html").read_text(encoding="utf-8")
        assert '<div class="chatllm-answer svelte-z621y3">' in page
        assert "loading-placeholder" in collect_markers(page)

    def test_interactive_elements_with_text_are_not_placeholders(self):
        """The shape that made a naive class-name check unusable: a loading word in the class list of
        ordinary links that have their own text. Stack Overflow names each tag link's class after its tag,
        so the lazy-loading tag's links carry ``js-tagname-lazy-loading``
        (tests/fixtures/stackoverflow/README.md, 2026-12-10)."""
        page = (FIXTURES / "stackoverflow" / "questions_tagged_python.html").read_text(encoding="utf-8")
        assert 'class="s-tag post-tag flex--item mt0 js-tagname-lazy-loading"' in page
        assert "loading-placeholder" not in collect_markers(page)

    def test_hidden_placeholders_are_ignored(self):
        html = '<html><body><div class="spinner" style="display:none"></div></body></html>'
        assert "loading-placeholder" not in collect_markers(html)

    def test_aria_hidden_placeholders_are_ignored(self):
        html = '<html><body><div class="spinner" aria-hidden="true"></div></body></html>'
        assert "loading-placeholder" not in collect_markers(html)

    def test_a_placeholder_inside_a_hidden_ancestor_is_ignored(self):
        """Hiding is inherited. PhotoSwipe ships an empty ``pswp__preloader``
        spinner inside ``div.pswp[aria-hidden=true]``; checking only the spinner
        flagged every RedFlagDeals thread as possibly client-rendered."""
        thread = (FIXTURES / "redflagdeals" / "thread_2836304.html").read_text(encoding="utf-8")
        assert "<div class=pswp__preloader>" in thread
        assert "loading-placeholder" not in collect_markers(thread)

    def test_a_server_rendered_product_page_is_not_flagged(self):
        """Amazon parks its spinners for later interactions (add-to-list, offer and trade-in panels, image and
        video popovers) in the served page, hidden by its stylesheet's ``a-hidden``/``aok-hidden`` classes or
        inside closed ``a-popover-preload`` holders, and they flagged the product page as client-rendered
        (amazon.ca, tests/fixtures/amazon/README.md, 2026-12-10)."""
        page = (FIXTURES / "amazon" / "amazon_ca_dp_B0D1XD1ZV3.html").read_text(encoding="utf-8")
        assert '<div id="all-offers-display-spinner" class="a-spinner-wrapper aok-hidden">' in page
        assert '<div class="a-popover-preload" id="a-popover-immersiveView">' in page
        assert "loading-placeholder" not in collect_markers(page)

    def test_a_visible_placeholder_beside_a_hidden_dialog_still_counts(self):
        """A hidden container earlier in the page must not stop the scan: the visible placeholder after it is
        still a placeholder. Generic markup for this detector's own rule; no real site's identity is claimed."""
        html = (
            '<html><body><div role="dialog" aria-hidden="true"><div class="spinner"></div></div>'
            '<div class="results loading"></div></body></html>'
        )
        assert "loading-placeholder" in collect_markers(html)

    def test_a_placeholder_inside_a_display_none_ancestor_is_ignored(self):
        html = (
            '<html><body><div style="display: none"><section><div class="skeleton"></div>'
            '</section></div></body></html>'
        )
        assert "loading-placeholder" not in collect_markers(html)

    def test_a_placeholder_with_its_own_text_is_ignored(self):
        html = '<html><body><div class="loading">Loading is disabled</div></body></html>'
        assert "loading-placeholder" not in collect_markers(html)

    def test_plain_page_has_no_markers(self):
        assert collect_markers("<html><body><h1>Hi</h1><p>Words.</p></body></html>") == ()

    def test_unparseable_input_still_yields_text_markers(self):
        assert "framer" in collect_markers("framerusercontent.com <<<>>")


class TestVerdict:
    """describe() on markers, document sizes and text lengths (some measured from real pages), not markup."""

    def test_shell_is_reported(self):
        note = describe(collect_markers(GREYPOINT), len(GREYPOINT), "# Greypoint Industries\n\n")
        assert note is not None
        assert "possibly_js_rendered" in note
        assert "un-hydrated shell" in note

    def test_large_document_that_renders_to_almost_nothing_is_a_shell(self):
        """Framer ships 140KB of markup that renders to a few hundred characters:
        too much text for the absolute threshold, still not a real page."""
        note = describe(("framer",), 147_359, "x" * 548)
        assert note is not None
        assert "un-hydrated shell" in note

    def test_next_js_alone_never_triggers_the_ratio_rule(self):
        """Next.js is the common case for server-rendered pages too, so on its
        own it proves nothing — vercel.com would otherwise be flagged."""
        assert describe(("next.js",), 584_677, "x" * 4046) is None

    def test_loading_region_on_a_real_page_is_reported_as_partial(self):
        note = describe(("next.js", "loading-placeholder"), 23_377, "x" * 604)
        assert note is not None
        assert "loading placeholder" in note
        assert "un-hydrated shell" not in note

    def test_no_markers_leave_even_an_empty_large_document_unknown(self):
        # Ratio alone cannot distinguish a shell from a complete page dominated
        # by inline data. Known client-rendered platforms carry strong markers.
        assert describe((), 100_000, "") is None

    def test_no_markers_and_readable_text_is_still_no_verdict(self):
        # The guard that keeps the above from becoming a false-positive engine.
        assert describe((), 100_000, "x" * 5_000) is None

    def test_a_tiny_document_is_not_judged(self):
        """Below the floor, emptiness means nothing."""
        assert describe(("mount-point",), 120, "") is None

    def test_a_short_but_real_page_is_not_flagged(self):
        text = "A stub page with one real paragraph of prose on it, and nothing more."
        assert len(text) < SHELL_TEXT_CHARS
        assert describe((), 4000, text) is None

    def test_content_heavy_page_with_a_framework_is_not_flagged(self):
        assert describe(("next.js",), 67_846, "x" * 4885) is None


class TestScanGate:
    """The DOM scan costs a second full parse, so it must not run on every page.

    Inputs are synthetic strings sized against the gate's thresholds, not any site's markup."""

    def test_thin_extraction_is_scanned(self):
        assert needs_dom_scan("x" * 100_000, "tiny") is True

    def test_mention_of_a_loader_is_scanned(self):
        html = '<div class="loaderContainer"></div>' + "x" * 100_000
        assert needs_dom_scan(html, "y" * 50_000) is True

    def test_ordinary_content_heavy_page_is_skipped(self):
        assert needs_dom_scan("<p>hello</p>" * 5000, "y" * 50_000) is False

    def test_tiny_document_is_skipped(self):
        assert needs_dom_scan("<p>hi</p>", "") is False

    @pytest.mark.parametrize("hint", ["spinner", "loader", "loading", "skeleton"])
    def test_every_hint_word_opens_the_gate(self, hint):
        html = f'<div class="{hint}"></div>' + "x" * 100_000
        assert needs_dom_scan(html, "y" * 50_000) is True


class TestShellMetadataSalvage:
    """A page whose body never rendered still ships its metadata.

    Returning only "# Greypoint Industries" discards a description of what the
    company does, its canonical domain, and its company profiles — on a page
    where that is the entire available answer.

    Besides the real Greypoint shell, the literals are generic, malformed or
    hostile metadata (control characters, ``javascript:`` profiles, broken or
    oversized JSON-LD) for this salvage's own parsing and bounds; no real site's
    identity is claimed for them.
    """

    @staticmethod
    def _soup(html):
        from bs4 import BeautifulSoup

        return BeautifulSoup(html, "lxml")

    def test_description_canonical_and_profiles_are_read_from_a_real_shell(self):
        """Greypoint's head carries both a meta description and an og:description; the og one is preferred."""
        from fetchaller.content.js_render import extract_shell_metadata

        assert extract_shell_metadata(self._soup(GREYPOINT)) == {
            "description": "See the invisible battlefield. Passive RF mapping software, built in Canada for those who protect.",
            "canonical": "https://greypointindustries.ca/",
            "profiles": ("https://www.linkedin.com/company/greypoint-industries/", "https://x.com/Greypoint_"),
        }

    def test_falls_back_through_the_chain(self):
        from fetchaller.content.js_render import extract_shell_metadata

        html = '<html><head><meta name="twitter:description" content="Last resort."></head></html>'
        assert extract_shell_metadata(self._soup(html))["description"] == "Last resort."

    def test_non_organization_jsonld_is_ignored(self):
        """A Product's sameAs is not the site owner's profile."""
        from fetchaller.content.js_render import extract_shell_metadata

        html = """
        <html><head><script type="application/ld+json">
        {"@type":"Product","sameAs":["https://example.com/not-a-profile"]}
        </script></head></html>
        """
        assert "profiles" not in extract_shell_metadata(self._soup(html))

    def test_non_http_sameas_is_rejected(self):
        from fetchaller.content.js_render import extract_shell_metadata

        html = """
        <html><head><script type="application/ld+json">
        {"@type":"Organization","sameAs":["javascript:alert(1)","mailto:a@b.c"]}
        </script></head></html>
        """
        assert "profiles" not in extract_shell_metadata(self._soup(html))

    @pytest.mark.parametrize(
        "body",
        ["not json", "{", '{"@type":"Organization","sameAs":"notalist"}', "[]", "null"],
    )
    def test_malformed_jsonld_is_survivable(self, body):
        from fetchaller.content.js_render import extract_shell_metadata

        html = f'<html><head><script type="application/ld+json">{body}</script></head></html>'
        assert "profiles" not in extract_shell_metadata(self._soup(html))

    def test_description_is_bounded(self):
        from fetchaller.content.js_render import _MAX_METADATA_CHARS, extract_shell_metadata

        html = f'<html><head><meta name="description" content="{"x" * 5000}"></head></html>'
        assert len(extract_shell_metadata(self._soup(html))["description"]) <= _MAX_METADATA_CHARS

    def test_profile_count_is_bounded(self):
        from fetchaller.content.js_render import _MAX_PROFILE_LINKS, extract_shell_metadata

        links = ",".join(f'"https://example.com/{n}"' for n in range(50))
        html = (
            '<html><head><script type="application/ld+json">'
            f'{{"@type":"Organization","sameAs":[{links}]}}'
            "</script></head></html>"
        )
        profiles = extract_shell_metadata(self._soup(html))["profiles"]
        assert len(profiles) <= _MAX_PROFILE_LINKS

    def test_whitespace_and_control_characters_are_cleaned(self):
        from fetchaller.content.js_render import extract_shell_metadata

        html = '<html><head><meta name="description" content="a\r\n  b\tc"></head></html>'
        assert extract_shell_metadata(self._soup(html))["description"] == "a b c"

    def test_page_without_metadata_yields_nothing(self):
        from fetchaller.content.js_render import extract_shell_metadata

        assert extract_shell_metadata(self._soup("<html><body><p>x</p></body></html>")) == {}

    def test_evidence_returns_markers_and_metadata_from_one_parse(self):
        from fetchaller.content.js_render import collect_shell_evidence

        html = """
        <html><head><meta property="og:description" content="What we do."></head>
        <body><div id="root"></div></body></html>
        """
        markers, metadata = collect_shell_evidence(html)

        assert "mount-point" in markers
        assert metadata["description"] == "What we do."


class TestSalvageAppearsInTheVerdict:
    def test_shell_verdict_carries_the_recovered_metadata(self):
        from fetchaller.content.js_render import collect_shell_evidence

        markers, metadata = collect_shell_evidence(GREYPOINT)
        note = describe(markers, len(GREYPOINT), "# Greypoint Industries\n\n", metadata)

        assert "Recovered from page metadata" in note
        assert "See the invisible battlefield." in note
        assert "Canonical URL: https://greypointindustries.ca/" in note
        assert "linkedin.com/company/greypoint-industries" in note

    def test_partial_verdict_does_not_repeat_the_description(self):
        """The page's own text is already there; the meta description would
        just restate it."""
        note = describe(
            ("next.js", "loading-placeholder"),
            23_377,
            "x" * 604,
            {"description": "CSMC is an infrastructure company."},
        )

        assert "Recovered from page metadata" not in note

    def test_shell_without_metadata_is_unchanged(self):
        note = describe(("framer",), 2905, "# Title", {})

        assert "possibly_js_rendered" in note
        assert "Recovered from page metadata" not in note

    def test_metadata_is_optional(self):
        assert "possibly_js_rendered" in describe(("framer",), 2905, "# Title")


class TestScriptDominatedShellNeedsStructuralEvidence:
    """A low text ratio is actionable only with a strong platform marker."""

    def _describe(self, html_bytes, text_len, markers=()):
        return describe(markers, html_bytes, "x" * text_len, None)

    def test_marker_free_data_heavy_short_article_is_not_flagged(self):
        assert self._describe(200_000, 1_000) is None

    def test_message_is_the_hard_shell_warning(self):
        assert "un-hydrated shell" in self._describe(85_416, 257, ("phenom",))

    def test_a_readable_page_is_not_flagged(self):
        # Real pages measured the same way: SAP's SuccessFactors board 2.06%,
        # GitHub 3.00%, Job Bank 5.83%, Wikipedia 9.10%, a gojobs posting
        # 19.07%. All must stay silent on the ratio.
        for html_bytes, ratio in ((83_745, 0.0206), (375_382, 0.0300),
                                  (286_413, 0.0583), (1_389_197, 0.0910)):
            assert self._describe(html_bytes, int(html_bytes * ratio)) is None

    def test_small_documents_are_left_alone(self):
        # Below the 20KB floor the emptiness means nothing on its own.
        assert self._describe(5_000, 10) is None

    def test_phenom_and_ukg_are_named_when_recognised(self):
        assert "(phenom)" in describe(("phenom",), 85_416, "x" * 257, None)
        assert "(ukg)" in describe(("ukg",), 286_553, "x" * 1_086, None)


class TestConnectionFailureMessages:
    """A transport failure must say which kind it was, without a debug dump.

    Inputs are transport error strings of the kind wafer's HTTP client raises, not site responses."""

    def _d(self, raw):
        from fetchaller.content.connection_errors import describe_connection_failure

        return describe_connection_failure(raw)

    def test_certificate_chain_failure_is_named(self):
        raw = (
            'is_connect error: wreq::Error { kind: Request, source: Some(Error { code: SSL (1), '
            'cause: Some(Ssl(ErrorStack([Error { code: 268435581, library: "SSL routines", '
            'reason: "CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate", '
            'file: "/Users/runner/work/wreq-python/..." '
        )
        out = self._d(raw)
        assert "certificate chain could not be verified" in out
        assert "intermediate" in out

    def test_generic_verification_failure_does_not_invent_a_chain_cause(self):
        out = self._d("CERTIFICATE_VERIFY_FAILED")
        assert "does not distinguish" in out
        assert "serving an incomplete chain" not in out

    def test_specific_certificate_reason_wins_over_generic_verification(self):
        assert "expired" in self._d(
            "CERTIFICATE_VERIFY_FAILED: certificate has expired"
        )
        assert "does not cover this hostname" in self._d(
            "CERTIFICATE_VERIFY_FAILED: HostnameMismatch"
        )

    def test_no_build_path_or_struct_dump_leaks(self):
        raw = 'Error { code: 1, file: "/Users/runner/work/wreq-python/target/x", cause: Some(y) }'
        out = self._d(raw)
        assert "/Users/runner" not in out
        assert len(out) < 300

    def test_unknown_failure_redacts_a_tokenized_url(self):
        out = self._d(
            "request failed for url "
            "https://example.com/private/export?api_key=TOPSECRET: peer disconnected"
        )
        assert "TOPSECRET" not in out
        assert "/private/export" not in out
        assert "https://example.com/…" in out

    def test_unknown_failure_redacts_a_build_path(self):
        out = self._d(
            "transport worker crashed at /Users/builder/build/wreq/target/release/client"
        )
        assert "/Users/builder" not in out
        assert "[redacted-path]" in out

    def test_each_cause_is_distinguished(self):
        assert "does not cover this hostname" in self._d("HostnameMismatch")
        assert "expired" in self._d("certificate has expired")
        assert "DNS lookup failed" in self._d("dns error: failed to lookup address")
        assert "refused" in self._d("Connection refused (os error 61)")

    def test_empty_reason_still_says_something(self):
        assert self._d("") .startswith("Connection error:")


def test_describe_connection_failure_passes_a_certificate_mismatch_reason_through():
    from fetchaller.content.connection_errors import describe_connection_failure

    out = describe_connection_failure("the server's certificate does not cover shop.example.org")
    assert "certificate does not cover shop.example.org" in out
    assert out.startswith("Connection error:")


async def _note_for(path: str) -> str | None:
    """The note a saved page gets, by the steps ``fetch`` takes with the generic HTML path."""
    html = (FIXTURES / path).read_text(encoding="utf-8")
    markdown, _ = await html_to_markdown(html, timeout=120)
    if not needs_dom_scan(html, markdown):
        return None
    markers, metadata = collect_shell_evidence(html)
    return describe(markers, len(html), markdown, metadata)


class TestMainContentMissing:
    """Real captures: pages that answer 200 with their chrome and none of their content."""

    @pytest.mark.parametrize(
        ("path", "reason"),
        [
            ("js_render/beerstore_product_loading.html", "a loading message"),
            ("js_render/staples_search_empty_main.html", "main content region was empty"),
            ("js_render/staples_collection_empty_main.html", "main content region was empty"),
        ],
    )
    async def test_the_page_is_reported(self, path, reason):
        note = await _note_for(path)

        assert note is not None
        assert "possibly_js_rendered" in note
        assert reason in note

    @pytest.mark.parametrize(
        "path",
        [
            pytest.param("food/mapleleaf_product_nolabel.html", id="product inside an unclosed header"),
            pytest.param("craigslist/search_ottawa_bicycle.html", id="listings outside an empty main"),
            pytest.param("food/pusateris_search_empty.html", id="search with no results"),
            pytest.param("github/release_psf_requests_v2.32.3.html", id="loading messages in a complete page"),
        ],
    )
    async def test_a_page_with_its_content_is_not_reported(self, path):
        assert await _note_for(path) is None


_HOURS = "Our workshop closes at noon on Friday and opens again on Monday morning. " * 6


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(f'<main><div class="page has-breadcrumbs"><h1>Hours</h1><p>{_HOURS}</p></div></main>', id="has-breadcrumbs"),
        pytest.param(f'<main><article class="no-breadcrumbs"><div>{_HOURS}</div></article></main>', id="no-breadcrumbs"),
        pytest.param(f'<main><section id="breadcrumb-and-title"><h1>Shipped</h1><p>{_HOURS}</p></section></main>', id="breadcrumb-and-title"),
        pytest.param(f'<main><div style="visibility:hidden"><p>{_HOURS}</p></div></main>', id="fades in by style"),
        pytest.param(f'<main><div class="invisible"><p>{_HOURS}</p></div></main>', id="fades in by class"),
        pytest.param(f"<main><details><summary></summary><p>{_HOURS}</p></details></main>", id="closed details"),
        pytest.param("<main><h1>Shipment 118</h1><table><tr><th>Stage</th><td>Loading</td></tr></table></main>", id="loading in a table"),
        pytest.param("<main><h1>Dock 4</h1><p>Loading: 45%</p></main>", id="loading progress"),
        pytest.param('<main id="content" tabindex="-1"></main><div><h1>Hours</h1><p>Open 9 to 5.</p></div>', id="skip-link target"),
        pytest.param('<main><svg viewBox="0 0 9 9"><path d="M0 0L9 9"/></svg></main>', id="inline drawing"),
    ],
)
async def test_a_complete_short_page_is_not_reported(body):
    html = f"<html><head><title>Depot</title><!--{'x' * 500}--></head><body>{body}</body></html>"
    markdown, _ = await html_to_markdown(html, timeout=120)
    markers, metadata = collect_shell_evidence(html)

    assert describe(markers, len(html), markdown, metadata) is None
