"""Tests for Dayforce white-label detection via __NEXT_DATA__.

Some companies host the Dayforce Next.js candidate portal on their own
domain; the SSR'd __NEXT_DATA__ carries enough to rewrite to the canonical
jobs.dayforcehcm.com board URL. The white-label page these tests were written
against (www.synaptivemedical.com/job-openings) now redirects to another
company's site, so the portal page used here is the one Dayforce serves for
CEP Forensic on its own host (captured 2026-12-10): the same app and the same
``runtimeConfig``/``query``/``locale`` fields a white-label page carries.
"""

import json
from pathlib import Path

import pytest

from fetchaller.content import dayforce

FIXTURES = Path(__file__).parent / "fixtures"


def _wrap(next_data) -> str:
    return (
        f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></body></html>'
    )


def test_detects_the_dayforce_portal():
    html = (FIXTURES / "dayforce" / "cep_candidateportal_board.html").read_text()
    assert dayforce.extract_dayforce_canonical_board_url(html) == (
        "https://jobs.dayforcehcm.com/en-US/cep/CANDIDATEPORTAL"
    )


def test_rejects_other_next_js_sites():
    # wellfound.com is a Next.js app whose runtimeConfig has no Dayforce BASE_URL.
    html = (FIXTURES / "wellfound" / "company_oklo_next_data.html").read_text()
    assert dayforce.extract_next_data(html) is not None
    assert dayforce.extract_dayforce_canonical_board_url(html) is None


def test_rejects_pages_with_no_next_data():
    html = (FIXTURES / "bamboohr" / "avidbots_company_careers.html").read_text()
    assert dayforce.extract_dayforce_canonical_board_url(html) is None


@pytest.mark.parametrize(
    "next_data",
    [
        {"runtimeConfig": "bad"},
        {"runtimeConfig": {"BASE_URL": 42}},
        {
            "runtimeConfig": {"BASE_URL": "https://jobs.dayforcehcm.com"},
            "query": "bad",
        },
        {
            "runtimeConfig": {"BASE_URL": "https://jobs.dayforcehcm.com"},
            "query": {
                "clientNamespace": 42,
                "careerSiteXRefCode": "BOARD",
            },
        },
        {
            "runtimeConfig": {"BASE_URL": "https://jobs.dayforcehcm.com"},
            "query": {
                "clientNamespace": "tenant",
                "careerSiteXRefCode": "BOARD",
            },
            "locale": 42,
        },
    ],
)
def test_malformed_nested_next_data_fails_closed(next_data):
    # Malformed input from an arbitrary page: wrong types must fail closed, not raise.
    assert dayforce.extract_dayforce_canonical_board_url(_wrap(next_data)) is None
