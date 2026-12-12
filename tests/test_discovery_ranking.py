"""Picking the data exchange out of a capture.

The two headline cases are directly opposed: Netflix, where the branding blob
outscores the listing 2x, and Workday, where a lookup table outnumbers the
postings 5x. No weighting satisfies both, so the query hint is what actually
decides. Netflix's, Meta's and Uber's cases run on real captures from the
hardened capture browser (``tests/fixtures/discovery/``, 2026-12-10 and -11);
Workday's was not captured and is not tested here.
"""

import json
from pathlib import Path

from fetchaller.discovery.observe import Capture, Exchange
from fetchaller.discovery.ranking import best, query_hints, rank, visible_text

_FIXTURES = Path(__file__).parent / "fixtures" / "discovery"


def recorded(name: str) -> Capture:
    data = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    return Capture(
        url=data["url"],
        requested_url=data["requested_url"],
        html=data["html"],
        exchanges=[Exchange(**e) for e in data["exchanges"]],
    )


def by_order(capture: Capture) -> dict:
    return {c.exchange.order: c for c in rank(capture)}


def exchange(url, body, *, order=0, method="GET", status=200, kind="fetch", ctype="application/json"):
    return Exchange(
        order=order,
        phase="load",
        method=method,
        url=url,
        resource_type=kind,
        status=status,
        request_headers={},
        request_body=None,
        response_headers={"content-type": ctype},
        body=body,
    )


def page(html, exchanges, url="https://board.example.com/careers?query=engineer"):
    return Capture(url=url, html=html, exchanges=list(exchanges))


class TestQueryHints:
    def test_reads_word_like_query_values(self):
        assert query_hints("https://x/y?query=engineer&location=Toronto") == [
            "engineer",
            "Toronto",
        ]

    def test_analytics_blobs_are_ignored(self):
        # Google's _gl=1*16occzp*_up*MQ.. fails the pattern.
        assert query_hints("https://x/y?_gl=1*16occzp*_up*MQ..") == []

    def test_booleans_and_sort_orders_are_stopwords(self):
        assert query_hints("https://x/y?remote=true&sort=recent&dir=desc") == []

    def test_very_short_and_very_long_values_are_ignored(self):
        assert query_hints("https://x/y?a=ab&b=" + "z" * 80) == []

    def test_no_query_yields_nothing(self):
        # Workday board URLs carry no query at all, which is why they fall
        # through to score.
        assert query_hints("https://adobe.wd5.myworkdayjobs.com/external_experienced") == []


class TestNetflixOpposition:
    """Branding outscores the listing; the hint is what separates them."""

    _LISTING = 13  # /api/apply/v2/jobs/{pid}/jobs
    _BRANDING = 14  # /api/apply/v2/branding

    def _capture(self):
        return recorded("netflix_careers_engineer.json")

    def test_branding_really_does_outscore_the_listing(self):
        ranked = by_order(self._capture())
        assert ranked[self._BRANDING].url.split("?")[0].endswith("/api/apply/v2/branding")
        assert ranked[self._BRANDING].score > 2 * ranked[self._LISTING].score

    def test_but_the_hint_picks_the_listing(self):
        chosen = best(self._capture())
        assert chosen.exchange.order == self._LISTING
        assert chosen.records == 10

    def test_branding_is_off_subject(self):
        ranked = by_order(self._capture())
        assert ranked[self._LISTING].on_subject
        assert not ranked[self._BRANDING].on_subject


class TestExclusions:
    def test_non_2xx_is_never_a_candidate(self):
        capture = page("<html>x</html>", [exchange("https://board.example.com/a", '{"r":[1,2]}', status=429)])
        assert rank(capture) == []

    def test_empty_bodies_are_excluded(self):
        capture = page("<html>x</html>", [exchange("https://board.example.com/a", "")])
        assert rank(capture) == []

    def test_asset_resource_types_are_excluded(self):
        capture = page(
            "<html>x</html>",
            [exchange("https://board.example.com/a", '{"r":[1]}', kind="stylesheet")],
        )
        assert rank(capture) == []

    def test_the_navigation_document_is_penalized_not_excluded(self):
        # Trap 10: an SSR board can answer the navigation with the payload.
        body = json.dumps({"results": [{"t": f"engineer role {i}"} for i in range(20)]})
        url = "https://board.example.com/careers?query=engineer"
        capture = page(
            "<html>engineer role 1</html>",
            [exchange(url, body, kind="document", ctype="text/html")],
            url=url,
        )
        assert len(rank(capture)) == 1


class TestExpect:
    def test_a_payload_missing_expect_is_excluded_outright(self):
        capture = page(
            "<html>x</html>",
            [
                exchange("https://board.example.com/a", '{"r":[{"n":"pastry chef here"}]}', order=1),
                exchange("https://board.example.com/b", '{"r":[{"n":"engineer role here"}]}', order=2),
            ],
        )
        ranked = rank(capture, expect="engineer role here")
        assert len(ranked) == 1
        assert ranked[0].url.endswith("/b")

    def test_expect_overrides_the_url_hints(self):
        capture = page(
            "<html>x</html>",
            [exchange("https://board.example.com/b", '{"r":[{"n":"pastry chef here"}]}')],
        )
        assert best(capture, expect="pastry chef here") is not None


class TestRefusal:
    def test_a_thin_payload_is_not_answerable(self):
        # Uber's board hits this: the only XHRs are RSC flight responses, and
        # reporting "no data request" beats returning a page-fetching plan.
        capture = page("<html>x</html>", [exchange("https://board.example.com/a", '{"ok":true}')])
        assert best(capture) is None

    def test_a_record_set_is_required(self):
        body = json.dumps({"r": [{"id": i, "t": f"engineer role {i}"} for i in range(10)]})
        capture = page("<html>x</html>", [exchange("https://board.example.com/a", body)])
        assert best(capture) is not None

    @staticmethod
    def _routes_only() -> Capture:
        # Meta's capture with its bulk-route-definitions exchange (order 2) as
        # the only candidate: the state discovery was in when the results
        # query never came back.
        capture = recorded("meta_jobs_engineer.json")
        return Capture(
            url=capture.url,
            requested_url=capture.requested_url,
            html=capture.html,
            exchanges=[e for e in capture.exchanges if e.order == 2],
        )

    def test_distinctive_values_alone_are_not_enough(self):
        # Hundreds of distinct values, zero records, and — because the route
        # definition stores the parsed query parameter — the literal value
        # "engineer", so it reads as on-subject too. Two captures ended with
        # discovery confidently returning this routing endpoint.
        capture = self._routes_only()
        (routes,) = rank(capture)
        assert routes.records == 0
        assert len(routes.values) > 300
        assert routes.on_subject
        assert best(capture) is None

    def test_expect_remains_the_escape_hatch(self):
        assert best(self._routes_only(), expect="CPJobSearchRoot.entrypoint") is not None


class TestVisibleText:
    def test_script_and_style_content_is_removed(self):
        html = "<html><script>var jobs = 'engineer'</script><body>Hello</body></html>"
        assert "engineer" not in visible_text(html)
        assert "Hello" in visible_text(html)


class TestUrlEchoIsNotSubjectMatter:
    """A payload that echoes the page URL must not win on it.

    Meta's ``/ajax/bulk-route-definitions/`` answers with the requested route
    as a *key*, so its raw body contains "/jobsearch/?q=engineer" while carrying
    no job data at all. Its route definition also stores the query as a value,
    so it does read as on-subject (that is why ``is_answerable`` demands a
    record set); what keeps it from winning is that it carries no records.
    """

    _ROUTES = 2  # /ajax/bulk-route-definitions/
    _RESULTS = 11  # /graphql, CareersJobSearchResultsDataQuery

    def _capture(self):
        return recorded("meta_jobs_engineer.json")

    def test_the_echoed_url_still_appears_in_the_raw_body(self):
        routes = next(e for e in self._capture().exchanges if e.order == self._ROUTES)
        assert '"/jobsearch/?q=engineer"' in routes.body  # the trap

    def test_the_real_results_query_wins(self):
        capture = self._capture()
        ranked = by_order(capture)
        assert ranked[self._ROUTES].records == 0
        chosen = best(capture)
        assert chosen.exchange.order == self._RESULTS
        assert chosen.records == 1162

    def test_an_explicit_expect_still_matches_payload_content(self):
        chosen = best(self._capture(), expect="Software Engineer, Machine Learning")
        assert chosen.exchange.order == self._RESULTS


class TestServerRenderedListing:
    """Whether the rendered page itself is the listing (trap 10 in reverse).

    Consulted only when no exchange is answerable, it reads the settled page's
    text: the search terms must recur there, or the page is not a listing for
    them. Uber's board, captured 2026-12-11, ignored `?query=` and served its
    default listing (ten postings, 92 pages) for every query.
    """

    def test_repeated_hits_in_the_rendered_page_are_recognised(self):
        # Meta's settled page renders its results: "engineer" 25 times. The
        # verdict names the landing document, not the 301 hop before it.
        from fetchaller.discovery.pipeline import _server_rendered_listing

        capture = recorded("meta_jobs_engineer.json")
        assert _server_rendered_listing(capture, expect=None) == "https://www.metacareers.com/jobsearch/?q=engineer"

    def test_a_few_mentions_are_not_a_listing(self):
        # Uber's default listing names "engineer" three times (a team filter,
        # one title, its team) and is not a listing for it.
        from fetchaller.discovery.pipeline import _server_rendered_listing

        capture = recorded("uber_jobs_engineer.json")
        assert visible_text(capture.html).casefold().count("engineer") == 3
        assert _server_rendered_listing(capture, expect=None) is None

    def test_no_hints_means_no_verdict(self):
        from fetchaller.discovery.pipeline import _server_rendered_listing

        capture = recorded("uber_jobs.json")
        assert query_hints(capture.url) == []
        assert _server_rendered_listing(capture, expect=None) is None
