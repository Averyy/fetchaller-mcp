"""Independent Old Reddit surface contract: every legacy surface routes to its kind."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fetchaller.content.reddit import (
    REDDIT_ROUTE_KINDS,
    route_reddit_url,
)
from scripts.reddit_parity import (
    DEFAULT_CORPUS,
    LEGACY_SURFACE_VARIANTS,
    SEMANTIC_VALIDATOR_IDS,
    _legacy_variant_inventory_error,
    load_corpus,
)

ROOT = Path(__file__).resolve().parents[1]
LEGACY_CONTRACT = ROOT / "baselines" / "reddit-legacy-contract-v1.json"


def _load_legacy_contract() -> dict:
    payload = json.loads(LEGACY_CONTRACT.read_text())
    assert payload["schema_version"] == 1
    assert payload["contract_id"] == "old-reddit-public-read-surface-v1"
    return payload


def test_versioned_legacy_contract_is_independent_and_complete():
    contract = _load_legacy_contract()

    assert contract["source_revision"] == "b3a7279d8b77f98421095412c4d6a78f0376f67d"
    assert all(
        command.startswith(f"git show {contract['source_revision'][:8]}:")
        for command in contract["derivation"]
    )
    assert set(contract["representations"]) == {
        "normal",
        "explicit_json",
        "raw",
        "fallback",
    }
    assert set(contract["access_states"]) == {
        "banned",
        "forbidden",
        "gated",
        "not_found",
        "private",
        "quarantined",
    }
    assert contract["required_public_fields"]
    assert contract["output_semantics"]
    variants = contract["surface_variants"]
    assert len(variants) == 94
    assert len({variant["id"] for variant in variants}) == 94
    assert tuple(variants) == LEGACY_SURFACE_VARIANTS


def test_independent_legacy_contract_detects_omissions_from_corpus_and_router():
    """Neither current inventory can redefine the independent legacy baseline."""

    contract = _load_legacy_contract()
    legacy_kinds = {surface["kind"] for surface in contract["surfaces"]}
    corpus = load_corpus(DEFAULT_CORPUS)
    legacy_variants = {
        variant["id"]: variant for variant in contract["surface_variants"]
    }

    assert legacy_kinds == {entry.kind for entry in corpus if entry.kind}
    assert legacy_kinds == REDDIT_ROUTE_KINDS
    assert {tool["name"] for tool in contract["tools"]} == {
        entry.tool for entry in corpus if entry.tool
    }
    assert set(contract["access_states"]) == {
        entry.access_state for entry in corpus if entry.access_state
    }
    assert any(entry.raw for entry in corpus)
    assert set(legacy_variants) == {entry.id for entry in corpus}
    assert set(legacy_variants) == SEMANTIC_VALIDATOR_IDS
    for entry in corpus:
        variant = legacy_variants[entry.id]
        assert entry.kind == variant.get("kind")
        assert entry.tool == variant.get("tool")


def test_independent_legacy_matrix_detects_one_same_kind_variant_deletion():
    corpus = load_corpus(DEFAULT_CORPUS)
    mutated = [
        entry
        for entry in corpus
        if entry.id != "listing_subreddit_randomrising"
    ]

    error = _legacy_variant_inventory_error(mutated)

    assert error is not None
    assert "listing_subreddit_randomrising" in error


@pytest.mark.parametrize(
    "variant",
    _load_legacy_contract()["surface_variants"],
    ids=lambda variant: variant["id"],
)
def test_every_independent_legacy_variant_routes_to_its_exact_kind(variant):
    """Prove all 94 independently inventoried route/tool variants exist."""

    if tool := variant.get("tool"):
        assert tool in {"browse_reddit", "search_reddit"}
        assert variant["arguments"]
        return

    route = route_reddit_url(variant["example_url"])

    assert route is not None
    assert route.kind == variant["kind"]


@pytest.mark.parametrize(
    "surface",
    _load_legacy_contract()["surfaces"],
    ids=lambda surface: surface["id"],
)
def test_every_independent_legacy_surface_routes_to_its_contract(surface):
    """Parametrized audit of every legacy URL family, independent of the corpus."""

    route = route_reddit_url(surface["example_url"])

    assert route is not None
    assert route.kind == surface["kind"]
    assert surface["url_shape"]
    assert surface["required_fields"]
    assert surface["output_semantics"]
    if surface["representation"] == "normal":
        assert route.requests
    elif surface["representation"] == "explicit_json":
        assert route.is_explicit_json
    else:
        assert surface["representation"] == "fallback"
        assert not route.requests
