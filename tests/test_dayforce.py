"""Unit tests for Dayforce content module.

The site answers are real captures from 2026-12-10 in
``tests/fixtures/dayforce/``, replayed through ``fetch_dayforce_board``:
CEP Forensic's board (``cep/CANDIDATEPORTAL``: page, CSRF token, 14-posting
search answer) and its posting 1901, and the empty
``tml/ATXCANDIDATEPORTAL`` board. Each page is trimmed to its
``__NEXT_DATA__`` script, without the i18n bundle and with ``runtimeConfig``
cut to ``BASE_URL`` (the rest are the site's client keys).
"""

import json
from pathlib import Path
from types import SimpleNamespace

from fetchaller.content.dayforce import (
    _job_data_from_next_data,
    _site_info_from_next_data,
    extract_dayforce_board_params,
    extract_dayforce_params,
    extract_next_data,
    fetch_dayforce_board,
    is_dayforce_board_url,
    is_dayforce_url,
    render_dayforce_board,
    render_dayforce_job,
)

FIXTURES = Path(__file__).parent / "fixtures" / "dayforce"
CEP_BOARD = "https://jobs.dayforcehcm.com/en-US/cep/CANDIDATEPORTAL"


def _next_data(name: str) -> dict:
    return extract_next_data((FIXTURES / name).read_text())


class _Replay:
    """Answers each request with its recording; the board search must carry the CSRF token."""

    def __init__(self, namespace: str, board: str, page: str, search: str, csrf: str):
        self.page_url = f"https://jobs.dayforcehcm.com/en-US/{namespace}/{board}"
        self.namespace = namespace
        self.page, self.search, self.csrf = page, search, csrf

    def _answer(self, name):
        text = (FIXTURES / name).read_text()
        return SimpleNamespace(status_code=200, text=text, json=lambda: json.loads(text))

    async def get(self, url, **kwargs):
        if url == "https://jobs.dayforcehcm.com/api/auth/csrf":
            return self._answer(self.csrf)
        assert url == self.page_url, url
        return self._answer(self.page)

    async def post(self, url, headers=None, **kwargs):
        assert url == f"https://jobs.dayforcehcm.com/api/geo/{self.namespace}/jobposting/search"
        assert headers["X-CSRF-TOKEN"] == json.loads((FIXTURES / self.csrf).read_text())["csrfToken"]
        return self._answer(self.search)


def _job_payload() -> dict:
    """What fetch_dayforce_job returns for posting 1901."""
    nd = _next_data("cep_job_1901.html")
    return {"jobData": _job_data_from_next_data(nd), "siteInfo": _site_info_from_next_data(nd)}


async def _cep_board() -> dict:
    session = _Replay(
        "cep", "CANDIDATEPORTAL", "cep_candidateportal_board.html", "cep_jobposting_search.json", "cep_auth_csrf.json"
    )
    return await fetch_dayforce_board(CEP_BOARD, session)


class TestUrlDetection:
    def test_posting_url(self):
        url = "https://jobs.dayforcehcm.com/en-US/tml/ATXCANDIDATEPORTAL/jobs/1023?source=Linkedin"
        assert is_dayforce_url(url)
        assert extract_dayforce_params(url) == ("en-US", "tml", "ATXCANDIDATEPORTAL", "1023")

    def test_posting_fr_locale(self):
        url = "https://jobs.dayforcehcm.com/fr-CA/acme/BOARD/jobs/42"
        assert is_dayforce_url(url)

    def test_board_url(self):
        url = "https://jobs.dayforcehcm.com/en-US/tml/ATXCANDIDATEPORTAL"
        assert is_dayforce_board_url(url)
        assert not is_dayforce_url(url)
        assert extract_dayforce_board_params(url) == ("en-US", "tml", "ATXCANDIDATEPORTAL")

    def test_other_host_rejected(self):
        assert not is_dayforce_url("https://example.com/en-US/tml/BOARD/jobs/1")
        assert not is_dayforce_board_url("https://example.com/en-US/tml/BOARD")

    def test_apply_subpath_rejected(self):
        # We only handle the canonical jobs/{id} path
        assert not is_dayforce_url(
            "https://jobs.dayforcehcm.com/en-US/tml/BOARD/jobs/1/apply"
        )


class TestExtractNextData:
    def test_parses_embedded_blob(self):
        d = _next_data("cep_job_1901.html")
        assert d["props"]["pageProps"]["jobData"]["jobTitle"] == "Fire & Explosion Investigator"

    def test_missing_blob_returns_none(self):
        other = (Path(__file__).parent / "fixtures" / "bamboohr" / "avidbots_company_careers.html").read_text()
        assert extract_next_data(other) is None

    def test_malformed_json_returns_none(self):
        html = '<script id="__NEXT_DATA__" type="application/json">{not json}</script>'
        assert extract_next_data(html) is None


class TestRenderDayforceJob:
    def test_renders_title_metadata_and_description(self):
        md = render_dayforce_job(_job_payload(), source_url="https://example.com/job")
        assert md.startswith("# Fire & Explosion Investigator\n")
        assert "- **clientNamespace**: cep" in md
        assert "- **jobBoardCode**: candidateportal" in md
        assert "- **jobPostingId**: 1901" in md
        assert "- **jobReqId**: 160" in md
        assert "- **postingExpiryTimestampUTC**: 2027-03-01T05:59:00+00:00" in md
        assert "## postingLocations\n\n- Vancouver, BC, Canada" in md
        assert "## jobPostingAttributes" in md
        assert "- **JobFamily**: CEP Experts" in md
        assert "- **PayType**: Salary" in md
        assert "## jobDescription" in md
        assert "Are you passionate about **Forensic Investigations**" in md
        assert md.rstrip().endswith("**sourceUrl**: https://example.com/job")

    def test_skips_internal_handles(self):
        payload = _job_payload()
        assert {"postingStatus", "jobApplicationTemplateId", "postingThemeOverrideBoardCode"} <= set(payload["jobData"])
        md = render_dayforce_job(payload)
        assert "postingStatus" not in md
        assert "jobApplicationTemplateId" not in md
        assert "postingThemeOverrideBoardCode" not in md


class TestRenderDayforceBoard:
    async def test_header_and_metadata(self):
        md = render_dayforce_board(await _cep_board(), source_url=CEP_BOARD)
        assert md.startswith("# candidateportal — Job Board (14 open positions)\n")
        assert "- **clientNamespace**: cep" in md
        assert "- **jobBoardCode**: candidateportal" in md
        assert "- **cultureCode**: en-US" in md
        assert f"- **boardUrl**: {CEP_BOARD}" in md
        assert "_Showing" not in md  # the search returned every posting

    async def test_posting_lines_with_links(self):
        md = render_dayforce_board(await _cep_board())
        assert "- **Bilingual Administrative Assistant** — Ottawa, ON, Canada" in md
        assert f"{CEP_BOARD}/jobs/1707" in md
        # The posting's own formatted address, office included.
        assert "- **Fire Alarm CAD Designer** — LRI, 170 University Ave 3rd Floor, Toronto, Ontario, Canada" in md
        # Description snippet
        assert "  - Are you detail-oriented, bilingual in English and French" in md

    async def test_snippet_stays_on_its_line(self):
        # LRI's descriptions open with "WHO WE ARE\nEstablished in 1986": a raw
        # newline in the plain text split the snippet across two lines.
        answer = json.loads((FIXTURES / "cep_jobposting_search.json").read_text())
        assert any("WHO WE ARE\nEstablished" in (p["jobDescription"] or "") for p in answer["jobPostings"])
        md = render_dayforce_board(await _cep_board())
        assert "  - WHO WE ARE Established in 1986, LRI Engineering is a Canadian engineering firm" in md
        assert not any(line.startswith("Established in 1986") for line in md.splitlines())

    async def test_empty_board(self):
        session = _Replay("tml", "ATXCANDIDATEPORTAL", "tml_atxcandidateportal_board.html",
                          "tml_jobposting_search_empty.json", "tml_auth_csrf.json")
        payload = await fetch_dayforce_board("https://jobs.dayforcehcm.com/en-US/tml/ATXCANDIDATEPORTAL", session)
        md = render_dayforce_board(payload)
        assert md.startswith("# atxcandidateportal — Job Board (0 open positions)\n")


async def test_board_snippet_cut_says_how_much_was_cut():
    """A 240-character snippet ended mid-word with a bare ellipsis."""
    md = render_dayforce_board(await _cep_board())
    snippets = [line for line in md.splitlines() if "(cut: " in line]
    assert snippets
    for line in snippets:
        assert len(line.split(" … (cut: ")[0]) <= len("  - ") + 240
        assert line.endswith(" more characters)")
