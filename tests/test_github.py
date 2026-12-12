"""GitHub URL transformation, and the file tree and issue read from a page's embedded JSON.

The pages are real captures (tests/fixtures/github/README.md).
"""

import re
from pathlib import Path

from fetchaller.content.github import (
    extract_github_file_listing,
    extract_github_issue,
    transform_github_url,
)

FIXTURES = Path(__file__).parent / "fixtures" / "github"
ISSUE_URL = "https://github.com/psf/requests/issues/7662"
TREE_URL = "https://github.com/psf/requests/tree/main/src/requests"
REPO_URL = "https://github.com/psf/requests"
LANGCHAIN_CORE_URL = "https://github.com/langchain-ai/langchain/tree/master/libs/core"


def _page(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class TestTransformGithubUrl:
    def test_blob_to_raw(self):
        result = transform_github_url("https://github.com/owner/repo/blob/main/src/file.py")
        assert result.url == "https://raw.githubusercontent.com/owner/repo/main/src/file.py"
        assert result.is_github and result.is_blob

    def test_non_blob_urls_pass_through(self):
        """Tree, issues, profiles, and non-GitHub URLs are not transformed."""
        for url in [
            "https://github.com/owner/repo/tree/main/src",
            "https://github.com/owner/repo/issues/123",
            "https://github.com/torvalds",
            "https://example.com/owner/repo/blob/main/file.py",
        ]:
            result = transform_github_url(url)
            assert result.url == url
            assert result.is_blob is False


class TestExtractGithubFileListing:
    def test_tree_and_repo_root_listings_are_read_from_the_route_payload(self):
        """GitHub moved the tree under the page's route (``codeViewTreeRoute``, ``codeViewRepoRoute``).
        Read where it used to be, nothing was found, and the HTML path, which strips the file table as
        noise, rendered a tree page with no file names at all (2026-12-10)."""
        tree = extract_github_file_listing(_page("tree_psf_requests_src_requests.html"), TREE_URL)
        assert tree is not None
        lines = tree.splitlines()
        assert lines[0] == "# /psf/requests/tree/main/src/requests"
        assert "  adapters.py" in lines
        assert "  sessions.py" in lines
        assert len([line for line in lines if line.startswith("  ")]) == 20

        root = extract_github_file_listing(_page("repo_psf_requests.html"), REPO_URL)
        assert root is not None
        lines = root.splitlines()
        assert lines[0] == "# /psf/requests"
        # Directories first, with a slash; then files.
        assert lines.index("  src/requests/") < lines.index("  tests/") < lines.index("  .coveragerc")
        assert "  README.md" in lines

    def test_a_directory_readme_follows_the_listing_without_its_badges(self):
        """A directory with a README carries it in the tree payload; it is appended after the listing, and its
        camo-proxied badges (four here) are dropped."""
        result = extract_github_file_listing(_page("tree_langchain-ai_langchain_libs_core.html"), LANGCHAIN_CORE_URL)

        assert result is not None
        listing, readme = result.split("\n---\n", 1)
        assert "  langchain_core/" in listing.splitlines()
        assert "  pyproject.toml" in listing.splitlines()
        assert readme.strip().startswith("# 🦜🍎️ LangChain Core")
        assert "LangChain Core contains the base abstractions that power the LangChain ecosystem." in readme
        # The badge goes with the link around it.
        assert "camo.githubusercontent.com" not in result
        assert "PyPI - Version" not in result
        assert "https://pypi.org/project/langchain-core/#history" not in result

    def test_pages_without_a_tree_return_none(self):
        assert extract_github_file_listing(_page("issue_psf_requests_7662.html"), ISSUE_URL) is None
        # Malformed embedded data is survived, not raised.
        broken = '<html><script data-target="react-app.embeddedData">bad json</script></html>'
        assert extract_github_file_listing(broken, "https://github.com/x") is None


class TestIssueExtraction:
    def test_issue_is_read_from_the_issue_viewer_route(self):
        """GitHub moved an issue from ``preloadedQueries`` to ``issueViewerRoute.data``, and its
        comments from ``frontTimelineItems`` to ``timelineItems``. The extractor found nothing and the
        issue fell to the HTML path under a "possibly JavaScript-rendered" warning (2026-12-10). The
        two timeline connections return the same comment when the issue is short: it is shown once."""
        result = extract_github_issue(_page("issue_psf_requests_7662.html"), ISSUE_URL)

        assert result is not None
        assert result.startswith(
            "# guess_filename() fails to ignore <...> pseudo-filenames when obj.name is bytes #7662\n"
        )
        assert "**planksconstant-arch** opened on Dec 9, 2026 · Open" in result
        assert "`requests.utils.guess_filename(obj)` explicitly accepts `bytes` filenames" in result
        assert result.count("**Eruditi** on Dec 10, 2026:") == 1
        assert "Confirmed on 2.34.2 -- I hit the same thing." in result

    def test_a_deleted_author_is_unknown_and_the_state_reason_is_named(self):
        """A deleted account's issue has a null ``author``; it reads "unknown" rather than failing the whole
        extraction over to the HTML path. Closed as not planned is named as such."""
        result = extract_github_issue(_page("issue_psf_requests_6902.html"), "https://github.com/psf/requests/issues/6902")

        assert result is not None
        assert result.startswith(
            "# support http3 quic #6902\n\n"
            "**unknown** opened on Feb 20, 2025 · Closed as not planned · Labels: actions/autoclose-feat, Feature Request\n"
        )
        assert "**github-actions** on Feb 20, 2025:\n\nAs described in the template" in result

    def test_comments_are_in_order_once_each_and_hidden_ones_are_left_out(self):
        """Seven comments, both timeline connections returning all of them: each visible one once, in order, a
        deleted commenter as "unknown", and the comment GitHub hid as spam (``isHidden``) not at all. The body's
        CRLF line ends become LF."""
        result = extract_github_issue(_page("issue_psf_requests_6537.html"), "https://github.com/psf/requests/issues/6537")

        assert result is not None
        assert "**ilotoki0804** opened on Sep 24, 2023 · Closed\n" in result
        commenters = re.findall(r"^\*\*([^*]+)\*\* on ([A-Z][a-z]{2} \d+, \d{4}):$", result, re.M)
        assert commenters == [
            ("sigmavirus24", "Sep 24, 2023"),
            ("ilotoki0804", "Sep 24, 2023"),
            ("sigmavirus24", "Sep 24, 2023"),
            ("sigmavirus24", "Sep 25, 2023"),
            ("ilotoki0804", "Sep 25, 2023"),
            ("unknown", "Dec 1, 2023"),
        ]
        assert "cryptography==36.0.2" not in result
        assert "\r" not in result
        assert "## Issue Description\n\nI've encountered a puzzling issue" in result

    def test_pages_that_are_not_an_issue_return_none(self):
        assert extract_github_issue(_page("repo_psf_requests.html"), REPO_URL) is None
        assert extract_github_issue(_page("tree_psf_requests_src_requests.html"), TREE_URL) is None
        # Malformed embedded data is survived, not raised.
        broken = '<html><script data-target="react-app.embeddedData" type="application/json">{bad json</script></html>'
        assert extract_github_issue(broken, "https://github.com/x") is None
