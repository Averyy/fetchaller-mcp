"""Workday facet discovery and location resolution.

Tenants agree on almost nothing about their filters. The fixtures are the real
``/jobs`` answers (``limit: 1``, no facets applied) of four boards, captured
2026-12-10, so the facets are exactly what each tenant serves. The point of
every test here is that nothing is keyed by facet *name*: Adobe calls the
country facet ``locationCountry``, NVIDIA ``locationHierarchy1``, Salesforce a
90-character custom field, and ServiceTitan has none at all, and all four must
resolve "Canada".
"""

import json
from pathlib import Path

import pytest

from fetchaller.content import workday

FIXTURES = Path(__file__).parent / "fixtures" / "workday"


def _facets(tenant: str) -> list:
    return json.loads((FIXTURES / f"{tenant}_jobs_limit1.json").read_text())["facets"]


@pytest.fixture(scope="module")
def adobe():
    return _facets("adobe")


@pytest.fixture(scope="module")
def nvidia():
    return _facets("nvidia")


@pytest.fixture(scope="module")
def salesforce():
    return _facets("salesforce")


@pytest.fixture(scope="module")
def servicetitan():
    return _facets("servicetitan")


SALESFORCE_COUNTRY = "CF_-_REC_-_LRV_-_Job_Posting_Anchor_-_Country_from_Job_Posting_Location_Extended"


class TestFlattenFacets:
    def test_recurses_into_location_group(self, adobe):
        names = {f["facetParameter"] for f in workday.flatten_facets(adobe)}
        assert names == {"jobFamilyGroup", "workerSubType", "timeType", "locationCountry", "locations"}

    def test_marks_group_children_as_locations(self, adobe):
        flat = {f["facetParameter"]: f for f in workday.flatten_facets(adobe)}
        assert flat["locationCountry"]["isLocation"]
        assert flat["locations"]["isLocation"]
        assert not flat["jobFamilyGroup"]["isLocation"]
        assert not flat["timeType"]["isLocation"]

    def test_top_level_custom_field_detected_by_descriptor(self, salesforce):
        # Salesforce's country facet sits outside locationMainGroup with an
        # opaque name, so only its "Country" label marks it as a place.
        flat = {f["facetParameter"]: f for f in workday.flatten_facets(salesforce)}
        assert flat[SALESFORCE_COUNTRY]["descriptor"] == "Country"
        assert flat[SALESFORCE_COUNTRY]["isLocation"]

    def test_empty_input(self):
        assert workday.flatten_facets(None) == []
        assert workday.flatten_facets([]) == []


class TestResolveLocationFacet:
    def test_country_prefers_the_country_facet_over_many_cities(self, salesforce):
        # "Canada" matches one country value and eight Canadian city values;
        # the single precise value must win.
        assert workday.resolve_location_facet(salesforce, "Canada") == (
            SALESFORCE_COUNTRY,
            ["a30a87ed25634629aa6c3958aa2b91ea"],
        )

    def test_adobe_country_and_city(self, adobe):
        assert workday.resolve_location_facet(adobe, "Canada") == (
            "locationCountry",
            ["a30a87ed25634629aa6c3958aa2b91ea"],
        )
        assert workday.resolve_location_facet(adobe, "Toronto") == (
            "locations",
            ["c5c6352929d2108d37bf7e47d10aa7c5"],
        )

    def test_nvidia_hierarchy_naming(self, nvidia):
        assert workday.resolve_location_facet(nvidia, "Canada") == (
            "locationHierarchy1",
            ["2fcb99c455831013ea529c3b93ba3236"],
        )

    def test_nvidia_comma_separated_city_value(self, nvidia):
        # NVIDIA names the site "Canada, Toronto".
        assert workday.resolve_location_facet(nvidia, "Toronto") == (
            "locations",
            ["4205b8279d1110811b5e0a9820d6693a"],
        )

    def test_salesforce_dash_separated_city_values(self, salesforce):
        # "Canada - Toronto" and "Canada - Toronto Metro - Remote".
        assert workday.resolve_location_facet(salesforce, "Toronto") == (
            "locations",
            ["1038e944b1101012453ab2868c050000", "1038e944b1101012453be0e6b2e40000"],
        )

    def test_tenant_without_country_facet_uses_every_matching_city(self, servicetitan):
        # ServiceTitan has no country facet, so "Canada" must OR the Canadian
        # places: "Canada Ontario Remote", "Canada Remote" and "Toronto, ON".
        parameter, ids = workday.resolve_location_facet(servicetitan, "Canada")
        assert parameter == "locations"
        assert sorted(ids) == [
            "1487ae5a5a28010f14d92835bf01adf8",
            "23275527f9be1001a9f4873311e10000",
            "46752f9a6a8101287e045b0bd700d243",
        ]

    def test_unmatched_location_returns_none(self, adobe):
        assert workday.resolve_location_facet(adobe, "Narnia") is None

    def test_empty_location_returns_none(self, adobe):
        assert workday.resolve_location_facet(adobe, "") is None

    def test_no_facets_returns_none(self):
        assert workday.resolve_location_facet([], "Canada") is None
