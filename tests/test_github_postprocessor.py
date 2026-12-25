"""GitHub pages through the HTML path, from real captures (tests/fixtures/github/README.md).

Issues, pull requests and file trees are first read from the page's embedded JSON (test_github.py). The HTML
path renders everything else -- issue lists, releases, organizations, discussions, search, the README part of
a repository page -- and is the fallback when that JSON moves.
"""

from pathlib import Path

import pytest

from fetchaller.content.html import _html_to_markdown_sync

FIXTURES = Path(__file__).parent / "fixtures" / "github"
PAGES = {
    "repo_psf_requests.html": "https://github.com/psf/requests",
    "issues_psf_requests.html": "https://github.com/psf/requests/issues",
    "issue_psf_requests_7662.html": "https://github.com/psf/requests/issues/7662",
    "pull_psf_requests_6716.html": "https://github.com/psf/requests/pull/6716",
    "release_psf_requests_v2.32.3.html": "https://github.com/psf/requests/releases/tag/v2.32.3",
    "tree_psf_requests_src_requests.html": "https://github.com/psf/requests/tree/main/src/requests",
    "org_vercel.html": "https://github.com/vercel",
    "discussions_vercel_next.js.html": "https://github.com/vercel/next.js/discussions",
    "search_requests_repositories.html": "https://github.com/search?q=requests&type=repositories",
}


def _render(name: str) -> str:
    return _html_to_markdown_sync((FIXTURES / name).read_text(encoding="utf-8"), url=PAGES[name])[0]


@pytest.mark.parametrize("name", sorted(PAGES))
def test_the_flash_template_placeholder_never_reaches_the_output(name):
    """Every GitHub page ships an empty flash alert whose text is the template ``{{ message }}``. It moved to
    ``div.js-flash-alert``, outside the flash selectors, and opened every rendered page (2026-12-10)."""
    assert "{{ message }}" not in _render(name)


class TestIssuesAndPullRequests:
    def test_issue_list_keeps_titles_and_authors(self):
        md = _render("issues_psf_requests.html")

        assert (
            "[guess_filename() fails to ignore <...> pseudo-filenames when obj.name is bytes]"
            "(https://github.com/psf/requests/issues/7662)"
        ) in md
        assert "planksconstant-arch opened on Dec 9, 2026" in md
        assert "Skip to content" not in md

    def test_sticky_header_copy_of_the_title_is_dropped(self):
        """The sticky header repeats an issue's or pull request's title, state and branch line, its title linked
        to ``#top``. GitHub renamed it (``#issue-viewer-sticky-header`` on an issue, a ``stickyHeader__`` module
        class on a pull request) and the old selector stopped matching, so both rendered twice (2026-12-10)."""
        issue = _render("issue_psf_requests_7662.html")
        assert "#top)" not in issue
        assert issue.count("Backlog") == 1

        pull = _render("pull_psf_requests_6716.html")
        assert "#top)" not in pull
        assert pull.count("merged 3 commits into") == 1

    def test_issue_and_pull_request_sidebars_and_actions_are_dropped(self):
        issue = _render("issue_psf_requests_7662.html")
        assert "`requests.utils.guess_filename(obj)` explicitly accepts `bytes` filenames" in issue
        for chrome in ("No one assigned", "No projects", "No milestone", "Copy link", "Issue body actions"):
            assert chrome not in issue, chrome

        pull = _render("pull_psf_requests_6716.html")
        assert "## Conversation" in pull
        assert "This re-enables the use case of providing a custom SSLContext via a Transport Adapter" in pull
        for chrome in (
            "Choose a reason for hiding this comment",
            "Copy Markdown",
            "reacted with rocket emoji",
            # The sidebar's empty reviewers, milestone and participants, and the closing-issues note.
            "None yet",
            "Successfully merging",
            "participants",
        ):
            assert chrome not in pull, chrome


class TestRepositoryAndRelease:
    def test_repository_page_keeps_readme_and_counts_and_drops_navigation(self):
        md = _render("repo_psf_requests.html")

        assert "**Requests** is a simple, yet elegant, HTTP library." in md
        assert "**54.9k** stars" in md
        for chrome in ("Skip to content", "notification settings", "[Branches]", "Go to file", "camo.githubusercontent.com"):
            assert chrome not in md, chrome

    def test_repository_about_sidebar_appears_once(self):
        md = _render("repo_psf_requests.html")

        assert md.count("## About\n") == 1
        assert "A simple, yet elegant, HTTP library." in md
        assert "**54.9k** stars" in md

    def test_release_page_keeps_the_changelog_and_drops_compare_assets_and_reactions(self):
        md = _render("release_psf_requests_v2.32.3.html")

        assert "## 2.32.3 (2024-05-29)" in md
        assert "Fixed bug breaking the ability to specify custom SSLContexts" in md
        for chrome in ("Choose a tag to compare", "Assets", "Loading", "reacted with"):
            assert chrome not in md, chrome


class TestOrganizationDiscussionsAndSearch:
    def test_organization_page_drops_commit_activity_and_the_sponsor_link(self):
        md = _render("org_vercel.html")

        assert "followers](/orgs/vercel/followers)" in md
        assert "[next.js](/vercel/next.js)" in md
        assert "past year of commit activity" not in md
        assert "[Sponsor](/sponsors)" not in md

    def test_discussions_keep_titles_authors_and_categories_and_drop_filters_and_votes(self):
        md = _render("discussions_vercel_next.js.html")

        assert "### [Turbopack Error: Access is denied. (os error 5)](/vercel/next.js/discussions/103200)" in md
        assert "[Mzainjutt41](/Mzainjutt41)" in md
        assert "Turbopack Error Report" in md
        for chrome in ("Search all discussions", "Filter: Open", "logged in to vote", "discussions_q=", "category%3A"):
            assert chrome not in md, chrome
        assert "[0](/vercel/next.js/discussions/103200)" not in md

    def test_search_results_drop_the_filter_sidebar(self):
        md = _render("search_requests_repositories.html")

        assert "### [psf/*requests*](/psf/requests)" in md
        assert "A simple, yet elegant, HTTP library." in md
        assert "language%3A" not in md
        assert "Advanced search" not in md
        assert "Sort by" not in md

    def test_search_result_count_header_is_dropped(self):
        """GitHub now abbreviates the count ("384k results") and runs the timing onto the same line; the count
        patterns wanted digits only, so the header and its "## 384k results" copy survived (2026-12-11)."""
        md = _render("search_requests_repositories.html")

        assert "384k results" not in md
        assert "(168 ms)" not in md
        assert "Filter:Repositories" not in md
