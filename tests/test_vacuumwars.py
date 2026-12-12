"""Unit tests for the Vacuum Wars content module.

Covers URL detection, the comparison-tool dataset extraction (which is the
only machine-readable copy of Vacuum Wars' lab results), variant collapsing,
and the leaderboard card de-duplication.

Every page is a real capture (``fixtures/vacuumwars``), its scripts, styles and SVG removed and its visitor IP
scrubbed: the comparison tool from its own host (2026-12-10) and from the WordPress copy (2026-12-11), both cut to
the same 16 of their 813 records, chosen for the cases below; the Top 20 leaderboard; and the article
``vacuumwars.com/compare/`` redirects to (2026-12-10). That 301 takes the article off the ``/compare/`` path, so
no real page tests the rule that an ordinary article under ``/compare/`` gets no "could not be read" warning.
"""

from functools import cache
from pathlib import Path

from fetchaller.content.html import _html_to_markdown_sync
from fetchaller.content.vacuumwars import (
    LEAN_URL,
    has_dataset,
    is_compare_url,
    is_vacuumwars,
    route_compare_url,
)

FIXTURES = Path(__file__).parent / "fixtures" / "vacuumwars"
COMPARE_URL = "https://vacuumwars.com/compare/robot-vacuums/"
TOP20_URL = "https://vacuumwars.com/vacuum-wars-best-robot-vacuums/"


def _html(name: str) -> str:
    return (FIXTURES / name).read_text()


@cache
def _markdown(name: str, url: str) -> str:
    out = _html_to_markdown_sync(_html(name), url=url)
    return out[0] if isinstance(out, tuple) else out


def _lean() -> str:
    """The comparison tool as the routed read gets it."""
    return _markdown("compare_robot_vacuums.html", LEAN_URL)


def _ranked(out: str) -> str:
    return out.split("## Specifications")[0]


def _rows(out: str, name: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("|") and f"| {name} |" in line]


class TestUrlDetection:
    def test_bare_host(self):
        assert is_vacuumwars("https://vacuumwars.com/dreame-d30-ultra-review/")

    def test_www_host(self):
        assert is_vacuumwars("https://www.vacuumwars.com/")

    def test_other_host(self):
        assert not is_vacuumwars("https://example.com/vacuumwars.com/")

    def test_lookalike_host(self):
        assert not is_vacuumwars("https://notvacuumwars.com/compare/")

    def test_compare_path(self):
        assert is_compare_url(COMPARE_URL)

    def test_compare_path_no_slash(self):
        assert is_compare_url("https://vacuumwars.com/compare")

    def test_review_path_is_not_compare(self):
        assert not is_compare_url("https://vacuumwars.com/dreame-d30-ultra-review/")

    def test_lookalike_path_is_not_compare(self):
        assert not is_compare_url("https://vacuumwars.com/compare-robot-vacuums/")

    def test_missing_url(self):
        assert not is_compare_url(None)


class TestCompareExtraction:
    def test_renders_tested_robot_with_scores(self):
        assert _rows(_lean(), "Dreame X60 Max Ultra Complete (2 listings)")[0] == (
            "| 1 | Dreame X60 Max Ultra Complete (2 listings) | Dreame | from $1,614.99 | 3.98 | 3.04 | 3.37 | 2.76"
            " | 4.65 | 89 | 100 | 0 | 1 | 0.71 | 16 | 951 |"
        )

    def test_reports_tested_and_untested_counts_separately(self):
        assert (
            "11 models (16 listings including colour variants). 7 lab-tested by Vacuum Wars, "
            "4 listed with manufacturer specs only and never tested."
        ) in _lean()

    def test_untested_robot_is_listed_but_not_ranked(self):
        out = _lean()
        assert "OKP L1" not in _ranked(out)
        assert _rows(out, "OKP L1") == [
            "| OKP L1 | OKP Life | $91.82 | 1,400 | 150 | 3.1 | 12 | 500 | Spinning Lidar | None | no | no | yes | no |"
        ]

    def test_a_missing_measurement_renders_as_dash_not_blank(self):
        # "never tested" and "scored nothing" must not look alike: the Q8 Max has no overall score and no tangle
        # result beside its other measurements.
        assert _rows(_lean(), "Roborock Q8 Max (2 listings)")[0].startswith(
            "| - | Roborock Q8 Max (2 listings) | Roborock | from $169.99 | - | 2.19 | 2.34 | 4.36 | 3.21 | 74 | 25 | - |"
        )

    def test_ranks_by_vacuum_wars_score(self):
        ranked = _ranked(_lean())
        order = ["Dreame X60 Max Ultra Complete", "Dreame L60 Pro Ultra", "Mova P70 Pro Ultra (White)",
                 "| Mova P70 Pro Ultra |", "Xiaomi X20+"]
        positions = [ranked.index(name) for name in order]
        assert positions == sorted(positions)

    def test_booleans_render_as_words(self):
        out = _lean()
        assert _rows(out, "OKP L1 (White)")[0].endswith("| None | no | no | no | no |")
        assert _rows(out, "Dreame X60 Max Ultra Complete (2 listings)")[-1].endswith("| yes | yes | yes | yes |")

    def test_category_comes_from_url(self):
        out = _markdown("compare_robot_vacuums_wordpress.html", COMPARE_URL)
        assert out.startswith("# Vacuum Wars comparison data: robot vacuums\n")

    def test_pipes_in_values_do_not_break_the_table(self):
        """Hostile input: a value carrying the table's own delimiter must not add a column."""
        html = (
            "<html><body><script>window.vwProducts = [{\"id\": 1, \"name\": \"Pipe Bot\", \"brand\": \"B\", "
            "\"navigation_type\": \"dToF | Lidar\", \"carpet_deep_clean_test\": 1}];</script></body></html>"
        )
        out = _html_to_markdown_sync(html, url=LEAN_URL)
        out = out[0] if isinstance(out, tuple) else out
        lines = out.splitlines()
        row = [ln for ln in lines if ln.startswith("| Pipe Bot")][-1]
        assert row.count("|") == lines[lines.index(row) - 1].count("|")


class TestVariantCollapsing:
    def test_colour_variants_collapse_to_one_row(self):
        out = _lean()
        assert len(_rows(_ranked(out), "Dreame X60 Max Ultra Complete (2 listings)")) == 1
        assert "Dreame X60 Max Ultra Complete (White)" not in out

    def test_differing_prices_report_the_cheapest_as_from(self):
        out = _lean()
        assert "from $1,614.99" in out
        assert "$1,699.99" not in out

    def test_identical_prices_are_not_labelled_from(self):
        row = _rows(_lean(), "Dreame L60 Pro Ultra (2 listings)")[0]
        assert "| $1,189.99 |" in row
        assert "from $" not in row

    def test_listing_total_still_counts_every_variant(self):
        assert "11 models (16 listings" in _lean()

    def test_different_scores_do_not_collapse(self):
        # The Mova P70 Pro Ultra scores 3.39, its white listing 3.41.
        out = _ranked(_lean())
        assert len(_rows(out, "Mova P70 Pro Ultra (White)")) == 1
        assert len(_rows(out, "Mova P70 Pro Ultra")) == 1

    def test_untested_listings_do_not_collapse_on_name_alone(self):
        # Three quarters of the catalogue has no measurement at all, so a rule
        # keyed only on measurements is degenerate there and merges anything
        # sharing a name. These two are different hardware: 1,400 Pa with
        # obstacle avoidance against 4,000 Pa without.
        out = _lean()
        assert _rows(out, "OKP L1")[0].startswith("| OKP L1 | OKP Life | $91.82 | 1,400 |")
        assert _rows(out, "OKP L1 (White)")[0].startswith("| OKP L1 (White) | OKP Life | $99.99 | 4,000 |")

    def test_int_and_string_spellings_of_one_spec_still_merge(self):
        # The site types the same field both ways (6000 and "6000" here); comparing
        # raw values would split colour variants that are in fact identical.
        assert _rows(_lean(), "Tuvacs T10 Max (2 listings)") == [
            "| Tuvacs T10 Max (2 listings) | Tuvacs | $269.99 | 6,000 | 180 | 4 | 20 | 500 | Spinning Lidar"
            " | 1 Fixed Pad | no | no | yes | no |"
        ]


class TestCardDeduplication:
    """The Top 20 leaderboard renders each robot as a collapsed row and as the card behind it."""

    def test_the_collapsed_row_is_dropped(self):
        html = _html("best_robot_vacuums.html")
        out = _markdown("best_robot_vacuums.html", TOP20_URL)
        # The row's thumbnail and the card's image are different files.
        assert "Roborock-Qrevo-Edge-3-Pro-in-studio-150-1.png" in html
        assert "Roborock-Qrevo-Edge-3-Pro-in-studio-150-1.png" not in out
        assert "Roborock-Qrevo-Edge-3-Pro-in-studio-150-2.png" in out

    def test_feature_chips_are_separated(self):
        out = _markdown("best_robot_vacuums.html", TOP20_URL)
        # One card's chips, the whole line: joined by "; " and nothing after the last.
        assert (
            "\nSelf-emptying dock, hot wash and heated dry, detergent dispensing, self cleaning, dirty water sensor; "
            "Mop lifting, extending mop, removable pads; Manufacturer-rated 36,000 Pa suction, extending side brush, "
            "active hair removal, and carpet boost; Manufacturer-rated threshold crossing up to 88 mm, Matter "
            "compatible; Multi-level maps, virtual barriers, and no-go zones; Retractable LiDAR, manufacturer says "
            "it recognizes more than 300 object types\n"
        ) in out
        assert not any(line.rstrip().endswith(";") for line in out.splitlines())

    def test_toggles_and_more_chips_are_dropped(self):
        out = _markdown("best_robot_vacuums.html", TOP20_URL)
        assert "▼" not in out
        assert "+2 more" not in out
        assert "Show more" not in out


class TestPostprocess:
    def test_strips_affiliate_disclosure(self):
        out = _markdown("best_robot_vacuums.html", TOP20_URL)
        assert "reader supported" not in out
        assert out.startswith("# Best Robot Vacuum and Mop 2026: Top 20 of 205+ Tested | Vacuum Wars")

    def test_strips_price_timestamp(self):
        assert "12/10/2026 05:29 pm GMT" in _html("best_robot_vacuums.html")
        assert "pm GMT" not in _markdown("best_robot_vacuums.html", TOP20_URL)

    def test_keeps_ordinary_review_prose(self):
        out = _markdown("best_robot_vacuums.html", TOP20_URL)
        assert "**The best robot vacuum right now is the Roborock Qrevo Edge 3 Pro.**" in out


class TestCompareFrontEndHost:
    """compare.vacuumwars.com serves the same app and the same dataset."""

    def test_host_is_recognised(self):
        assert is_vacuumwars("https://compare.vacuumwars.com/")

    def test_every_route_on_that_host_is_a_compare_page(self):
        # The tool is the whole site there, so path cannot decide.
        assert is_compare_url("https://compare.vacuumwars.com/")
        assert is_compare_url("https://compare.vacuumwars.com/embed/?product1=x")

    def test_main_site_still_needs_the_compare_path(self):
        assert not is_compare_url("https://vacuumwars.com/dreame-d30-ultra-review/")


class TestVanityDomain:
    def test_robotvacs_is_recognised(self):
        # The site's own article calls the tool RobotVacs.com and links there,
        # so this is the URL a caller most likely arrives with. It has to be
        # recognised or the rate limiter, which keys off the URL as asked for,
        # never fires on the 2.6 MB render.
        assert is_vacuumwars("https://robotvacs.com/")
        assert is_vacuumwars("https://www.robotvacs.com/")

    def test_robotvacs_root_is_a_compare_path(self):
        # It 301s onto /compare/robot-vacuums/ today, so extraction normally
        # runs against the redirect target. This keeps the module working if
        # the redirect is ever dropped.
        assert is_compare_url("https://robotvacs.com/")


class TestNamesKeepWhatTellsRowsApart:
    def test_a_lone_listing_keeps_its_parenthetical(self):
        # Nothing merged, so nothing earned the shortening. "Eufy L60" sits
        # beside "Eufy L60 with Self Empty Station" in the real catalogue, and
        # dropping the qualifier leaves the reader guessing which is which.
        assert len(_rows(_lean(), "Eufy L60 (No self-empty station)")) == 2

    def test_identical_listings_merge_under_their_shared_name(self):
        assert len(_rows(_lean(), "Roborock Q8 Max (2 listings)")) == 2

    def test_a_real_merge_still_shortens(self):
        out = _lean()
        assert "Dreame X60 Max Ultra Complete (White)" not in out
        assert "| Dreame X60 Max Ultra Complete (2 listings) |" in out


class TestRankMeansRank:
    def test_a_row_without_an_overall_score_is_not_numbered(self):
        # It has lab results, so it belongs in the tested table, but numbering
        # it would make its dataset position read as a placing.
        assert _rows(_ranked(_lean()), "Eufy L60 (No self-empty station)")[0].startswith("| - |")

    def test_the_unranked_tail_is_declared(self):
        assert (
            "Rows 1 to 5 are the ranking. The remaining 2 carry individual test results but no overall score"
        ) in _lean()

    def test_a_genuine_zero_still_ranks(self):
        # "scored zero" and "never scored" must not look alike.
        assert _rows(_ranked(_lean()), "Xiaomi X20+")[0].startswith("| 5 | Xiaomi X20+ | Xiaomi | $759.99 | 0 |")


class TestPriceHonesty:
    def test_an_unpriced_member_makes_the_row_say_from(self):
        # The row speaks for two listings and only one has a cached figure, so
        # a bare price would claim both cost it.
        assert _rows(_lean(), "Bagotte BL20 (2 listings)")[0].startswith(
            "| Bagotte BL20 (2 listings) | Bagotte | from $169.99 |"
        )


class TestMarkdownRoundTrip:
    def test_the_injected_block_survives_markdownify(self):
        out = _lean()
        assert out.startswith("# Vacuum Wars comparison data: robot vacuums\n")
        # Blank lines restored, so the tables are not welded to the prose.
        assert "\n\n## Lab-tested" in out
        # Sentinels fully consumed, and markdownify did not escape the table.
        assert "__VACUUMWARS" not in out
        assert "\\_" not in out and "\\*" not in out
        # The app's own empty state is gone with the rest of the shell.
        assert "No products found" not in out
        rows = [ln for ln in out.splitlines() if ln.startswith("|")]
        assert all(ln.endswith("|") for ln in rows)


class TestCompareRouting:
    """Only the URLs that are nothing but the tool may move hosts."""

    def test_the_wordpress_tool_url_routes(self):
        assert route_compare_url(COMPARE_URL) == LEAN_URL
        assert route_compare_url("https://vacuumwars.com/compare/robot-vacuums") == LEAN_URL
        assert route_compare_url("https://www.vacuumwars.com/compare/robot-vacuums/") == LEAN_URL

    def test_the_vanity_domain_routes(self):
        assert route_compare_url("https://robotvacs.com/") == LEAN_URL
        assert route_compare_url("https://www.robotvacs.com") == LEAN_URL

    def test_the_lean_host_is_already_there(self):
        assert route_compare_url(LEAN_URL) is None

    def test_settled_routes_do_not_move(self):
        # Each of these has behaviour that routing would break: a hard 404, a
        # reverse soft 404, a redirect to an ordinary article, and a review page.
        for url in (
            "https://vacuumwars.com/compare/robot-vacuums/page/2/",
            "https://vacuumwars.com/compare/robot-vacuums/a-vs-b/",
            "https://vacuumwars.com/compare/",
            "https://vacuumwars.com/compare/cordless-vacuums/",
            "https://vacuumwars.com/dreame-d30-ultra-review/",
            "https://vacuumwars.com/",
        ):
            assert route_compare_url(url) is None, url

    def test_a_query_string_is_never_routed(self):
        # A query means the caller wanted something specific from that URL.
        assert route_compare_url(COMPARE_URL + "?brand=dreame") is None

    def test_lookalike_hosts_do_not_route(self):
        assert route_compare_url("https://notrobotvacs.com/") is None
        assert route_compare_url("https://evil.com/compare/robot-vacuums/") is None

    def test_missing_url(self):
        assert route_compare_url(None) is None


class TestDatasetDetection:
    def test_a_page_with_the_array_is_recognised(self):
        assert has_dataset(_html("compare_robot_vacuums.html"))
        assert has_dataset(_html("compare_robot_vacuums_wordpress.html"))

    def test_a_page_without_it_is_not(self):
        assert not has_dataset(_html("compare_article.html"))
        assert not has_dataset("")


class TestHeadingIsStableAcrossHosts:
    def test_the_lean_host_gets_the_same_heading_as_the_wordpress_path(self):
        # The lean host serves the tool at a path with no category in it, so
        # the <h1> fallback would title it "Robot Vacuum Comparison" there and
        # "robot vacuums" on the WordPress path. Every routed read would carry
        # that difference.
        wordpress = _markdown("compare_robot_vacuums_wordpress.html", COMPARE_URL)
        assert wordpress.splitlines()[0] == _lean().splitlines()[0] == "# Vacuum Wars comparison data: robot vacuums"
