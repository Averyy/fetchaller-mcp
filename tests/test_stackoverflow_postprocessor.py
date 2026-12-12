"""Stack Overflow pages, from real captures (tests/fixtures/stackoverflow/README.md).

Stack Exchange's other sites share the markup and are detected by host (test_site_detection.py).
"""

from pathlib import Path

from fetchaller.content.html import _html_to_markdown_sync

FIXTURES = Path(__file__).parent / "fixtures" / "stackoverflow"
QUESTION_URL = "https://stackoverflow.com/questions/231767/what-does-the-yield-keyword-do-in-python"
TAGGED_URL = "https://stackoverflow.com/questions/tagged/python"

# Header, left nav, Collectives promo and user avatars, on every page.
PAGE_CHROME = ("Skip to main content", "Collectives", "user avatar")


def _render(name: str, url: str) -> str:
    return _html_to_markdown_sync((FIXTURES / name).read_text(encoding="utf-8"), url=url)[0]


class TestQuestionPage:
    def test_question_answers_and_code_are_kept(self):
        md = _render("question_231767.html", QUESTION_URL)

        assert md.startswith(
            '# [What does the "yield" keyword do in Python?](/questions/231767/what-does-the-yield-keyword-do-in-python)'
        )
        assert "```\ndef _get_child_candidates(self, distance, min_dist, max_dist):\n" in md
        assert "To understand what [`yield`](https://docs.python.org/3/reference/simple_stmts.html#yield) does" in md
        # A comment keeps its text and its author.
        assert "can be shortened to `if min_dist <= distance <= max_dist:`\n\n  Walter" in md

    def test_post_menus_signatures_and_calls_to_action_are_removed(self):
        md = _render("question_231767.html", QUESTION_URL)

        for chrome in PAGE_CHROME + (
            "Ask Question",
            "Want to improve this post?",
            "[Share]",
            "Improve this question",
            "Improve this answer",
            "gold badges",
            "asked Oct 23, 2008",
            "answered ",
            "## Comments",
            "Add a comment",
            "Start asking to get answers",
            "Explore related questions",
            "See similar questions",
            "gravatar",
            # The question's and the top answer's vote counts, beside the vote buttons.
            "13141",
            "18321",
        ):
            assert chrome not in md, chrome


class TestTaggedList:
    def test_titles_and_excerpts_are_kept_and_the_stats_and_filters_removed(self):
        md = _render("questions_tagged_python.html", TAGGED_URL)

        assert (
            "### [Importing MTEX object from `.mat` file with SciPy does not load data]"
            "(/questions/80022396/importing-mtex-object-from-mat-file-with-scipy-does-not-load-data)"
        ) in md
        assert md.count("\n### [") == 15
        for chrome in PAGE_CHROME + ("Hot Network Questions", "votes", " answers", " views", "Filter by", "per page"):
            assert chrome not in md, chrome

    def test_the_bountied_tab_goes_whole(self):
        """The Bountied tab's link carries its bounty count on a second line ("[Bountied\\n  0](...)"); the tab
        cleanup matched one line per tab and left "  0](/questions/tagged/python?tab=Bounties)" under the
        question count (2026-12-11)."""
        md = _render("questions_tagged_python.html", TAGGED_URL)

        assert "?tab=" not in md
        assert "## 2,204,359 questions\n\n### [Importing MTEX object" in md
