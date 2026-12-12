"""Unit tests for Cornerstone OnDemand (CSOD) content module.

The site answers are real captures from 2026-12-10 in
``tests/fixtures/cornerstone/``: Seequent's career-site page (its
``csod.context``), the regional search answer for that page, requisition
4369's page and its ``jobDetails`` answer. The page's other script, which
carries the site's Google Maps key, is trimmed out.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fetchaller.content.cornerstone import (
    extract_cornerstone_board_params,
    extract_cornerstone_params,
    extract_csod_context,
    fetch_cornerstone_board,
    is_cornerstone_board_url,
    is_cornerstone_url,
    render_cornerstone_board,
    render_cornerstone_job,
)
from fetchaller.security.ssrf import HostVerdict

FIXTURES = Path(__file__).parent / "fixtures" / "cornerstone"


class TestUrlDetection:
    def test_posting_url(self):
        url = "https://seequent.csod.com/ux/ats/careersite/1/home/requisition/4265?c=seequent&source=LinkedIn"
        assert is_cornerstone_url(url)
        assert extract_cornerstone_params(url) == ("seequent", "1", "4265")

    def test_board_url(self):
        url = "https://seequent.csod.com/ux/ats/careersite/1/home?c=seequent"
        assert is_cornerstone_board_url(url)
        assert not is_cornerstone_url(url)
        assert extract_cornerstone_board_params(url) == ("seequent", "1")

    def test_tenants_with_hyphens(self):
        url = "https://my-corp.csod.com/ux/ats/careersite/42/home/requisition/99"
        assert is_cornerstone_url(url)
        assert extract_cornerstone_params(url) == ("my-corp", "42", "99")

    def test_other_host_rejected(self):
        assert not is_cornerstone_url(
            "https://example.com/ux/ats/careersite/1/home/requisition/4265"
        )
        assert not is_cornerstone_board_url("https://example.com/ux/ats/careersite/1/home")

    def test_admin_path_rejected(self):
        # Only the public career-site path
        assert not is_cornerstone_url(
            "https://seequent.csod.com/services/x/job-requisition/v2/requisitions/4265"
        )


class TestExtractCsodContext:
    def test_parses_inline_context(self):
        ctx = extract_csod_context((FIXTURES / "seequent_careersite_home.html").read_text())
        assert ctx is not None
        assert ctx["corp"] == "seequent"
        assert ctx["cultureID"] == 2
        assert ctx["cultureName"] == "en-GB"
        assert ctx["token"].startswith("eyJ")
        # Seequent's regional cloud is the UK one, not us.api.
        assert ctx["endpoints"]["cloud"] == "https://uk.api.csod.com/"

    def test_missing_context_returns_none(self):
        other = (Path(__file__).parent / "fixtures" / "bamboohr" / "avidbots_company_careers.html").read_text()
        assert extract_csod_context(other) is None

    def test_malformed_context_returns_none(self):
        assert extract_csod_context("<script>csod.context={broken};</script>") is None


def _job_payload() -> dict:
    """What fetch_cornerstone_job returns for requisition 4369: the page's
    csod.context and the jobDetails answer, both as recorded."""
    page = (FIXTURES / "seequent_requisition_4369.html").read_text()
    details = json.loads((FIXTURES / "seequent_requisition_4369_jobDetails.json").read_text())
    return {"jobDetails": details["data"], "context": extract_csod_context(page), "requisitionId": "4369"}


def _board_payload() -> dict:
    """What fetch_cornerstone_board returns: the recorded search answer plus the page's context."""
    data = json.loads((FIXTURES / "seequent_rec_job_search.json").read_text())["data"]
    page = (FIXTURES / "seequent_careersite_home.html").read_text()
    return {
        "requisitions": data["requisitions"],
        "totalCount": data["totalCount"],
        "context": extract_csod_context(page),
    }


class TestRenderCornerstoneJob:
    def test_renders_header_metadata_and_description(self):
        md = render_cornerstone_job(_job_payload(), source_url="https://example.com/job")
        assert md.startswith("# Senior Software Developer @ seequent\n")
        assert "- **corp**: seequent" in md
        assert "- **requisitionId**: 4369" in md
        assert "- **ref**: req4369" in md
        assert "- **allowApply**: true" in md
        assert "- **availableCultures**: 1; 2" in md
        assert "- **openDate**: 2026-09-10T20:09:20" in md
        assert "- **primaryLocation**: 1200, 700 6th Avenue S.W, Calgary · Calgary · CA" in md
        assert "## externalDescription" in md
        assert "The **Senior Software Developer** is a key technical contributor" in md
        assert md.rstrip().endswith("**sourceUrl**: https://example.com/job")

    def test_skips_internal_handles(self):
        payload = _job_payload()
        assert payload["jobDetails"]["owners"] and payload["jobDetails"]["positionOUId"] == 532
        md = render_cornerstone_job(payload)
        assert "owners" not in md and "ownerId" not in md
        assert "requisitionStatusId" not in md
        assert "positionOUId" not in md


class TestRenderCornerstoneBoard:
    def test_header_and_metadata(self):
        md = render_cornerstone_board(
            _board_payload(),
            source_url="https://seequent.csod.com/ux/ats/careersite/1/home",
        )
        assert md.startswith("# seequent — Job Board (2 open positions)\n")
        assert "- **corp**: seequent" in md
        assert "- **cultureName**: en-GB" in md
        assert "- **boardUrl**: https://seequent.csod.com/ux/ats/careersite/1/home" in md

    def test_posting_lines_with_links(self):
        md = render_cornerstone_board(
            _board_payload(),
            source_url="https://seequent.csod.com/ux/ats/careersite/1/home?c=seequent",
        )
        assert "- **Senior Software Developer** — Calgary, CA · posted 10/09/2026" in md
        assert "https://seequent.csod.com/ux/ats/careersite/1/home/requisition/4369" in md
        # Every location of a posting is listed.
        assert "- **Geotechnical Engineer (Customer Success Manager)** — Brisbane, Queensland, AU; AU" in md
        assert "The role The Senior Software Developer is a key technical contributor" in md


class TestBoardSsrf:
    async def test_board_refuses_internal_cloud(self):
        """SSRF: `cloud` is a base URL from the page's csod.context JS blob with
        no domain anchor; an internal cloud host must be refused before the POST."""
        page_html = (
            '<html><body><script>csod.context={"token":"t","cultureID":1,'
            '"cultureName":"en-US",'
            '"endpoints":{"cloud":"http://169.254.169.254","api":"/"}};'
            "</script></body></html>"
        )
        posts: list[str] = []

        class _Resp:
            status_code = 200
            text = page_html
            url = "https://acme.csod.com/ux/ats/careersite/5/home"

        class _Session:
            async def get(self, u, **kwargs):
                return _Resp()

            async def post(self, u, **kwargs):
                posts.append(u)
                return _Resp()

        result = await fetch_cornerstone_board(
            "https://acme.csod.com/ux/ats/careersite/5/home",
            _Session(),
        )
        assert result is None
        assert posts == []  # never POSTed to the internal cloud host

    async def test_board_pins_official_cloud_and_never_reuses_page_session_for_jwt(self):
        page_html = (
            '<script>csod.context={"token":"secret-jwt","cultureID":1,'
            '"cultureName":"en-US","corp":"acme",'
            '"endpoints":{"cloud":"https://us.api.csod.com/"}};</script>'
        )

        class _PageResponse:
            status_code = 200
            text = page_html

        class _PageSession:
            posts: list[str] = []

            async def get(self, _url, **_kwargs):
                return _PageResponse()

            async def post(self, url, **_kwargs):
                self.posts.append(url)
                raise AssertionError("JWT must not use the unpinned page session")

        posted: list[tuple[str, dict]] = []

        class _ApiResponse:
            status_code = 200

            def json(self):
                return {"data": {"requisitions": [], "totalCount": 0}}

        class _PinnedSession:
            async def post(self, url, **kwargs):
                posted.append((url, kwargs))
                return _ApiResponse()

        page_session = _PageSession()
        with (
            patch(
                "fetchaller.content.cornerstone.check_host",
                new_callable=AsyncMock,
                return_value=HostVerdict(
                    "us.api.csod.com",
                    False,
                    ["203.0.113.20"],
                ),
            ),
            patch(
                "fetchaller.content.cornerstone.wafer.AsyncSession",
                return_value=_PinnedSession(),
            ) as session_type,
        ):
            result = await fetch_cornerstone_board(
                "https://acme.csod.com/ux/ats/careersite/5/home",
                page_session,
            )

        assert result == {
            "requisitions": [],
            "totalCount": 0,
            "context": {
                "token": "secret-jwt",
                "cultureID": 1,
                "cultureName": "en-US",
                "corp": "acme",
                "endpoints": {"cloud": "https://us.api.csod.com/"},
            },
        }
        assert page_session.posts == []
        session_type.assert_called_once_with(
            resolve={"us.api.csod.com": ["203.0.113.20"]},
            follow_redirects=False,
            max_rotations=0,
            max_response_size=10 * 1024 * 1024,
        )
        assert posted[0][0] == "https://us.api.csod.com/rec-job-search/external/jobs"
        assert posted[0][1]["headers"]["authorization"] == "Bearer secret-jwt"


def test_board_snippet_cut_says_how_much_was_cut():
    """A 240-character snippet ended mid-word with a bare ellipsis."""
    payload = json.loads((FIXTURES / "seequent_rec_job_search.json").read_text())
    md = render_cornerstone_board(payload.get("data", payload))
    snippets = [line for line in md.splitlines() if "(cut: " in line]
    assert snippets
    for line in snippets:
        body = line.split(" … (cut: ")[0]
        assert len(body) <= len("  - ") + 240
        assert line.endswith(" more characters)")
