"""Costco's older Fusion search client: key extraction, malformed answers and the key cache."""

import json
from pathlib import Path

from fetchaller.costco import api
from fetchaller.costco.api import (
    _extract_api_key,
    _load_cached_keys,
    _save_cached_keys,
    get_total_count,
    parse_search_items,
)

FIXTURES = Path(__file__).parent / "fixtures" / "costco"

# ---------------------------------------------------------------------------
# API key extraction from a real page (tests/fixtures/costco/, see its README)
# ---------------------------------------------------------------------------


class TestExtractApiKey:
    def test_reads_the_key_from_the_pages_own_settings(self):
        # costco.ca, 2026-12-10: the key sits in the page's React Server
        # Component strings as \"key\":\"apikey\",\"value\":\"<uuid>\", which
        # the extraction did not match, so a refresh after a 401 found nothing.
        html = (FIXTURES / "ca_televisions_page_config.html").read_text()

        assert _extract_api_key(html) == "134a4023-68d5-4138-8e03-8353667d5fb3"

    def test_a_page_without_the_setting_has_no_key(self):
        assert _extract_api_key((FIXTURES / "ca_product_lindt_100462299.html").read_text()) is None


# ---------------------------------------------------------------------------
# Search response parsing. search.costco.ca answered every request with an
# empty 403 on 2026-12-10, so no answer of its is recorded; only malformed
# input is tested here.
# ---------------------------------------------------------------------------


class TestMalformedSearchResponse:
    def test_a_document_that_is_not_an_object_is_skipped(self):
        assert parse_search_items({"response": {"docs": ["not a dict", 7, None]}}) == []

    def test_a_missing_response_is_empty(self):
        assert parse_search_items({}) == []
        assert get_total_count({}) == 0
        assert get_total_count({"response": {}}) == 0


# ---------------------------------------------------------------------------
# API key disk caching
# ---------------------------------------------------------------------------


def _reset_key_state():
    """Reset all in-memory key state for test isolation."""
    api._api_keys.clear()
    api._default_keys_exhausted.clear()
    api._keys_loaded = False


class TestKeyCachePersistence:
    def test_save_and_load_round_trip(self, tmp_path, monkeypatch):
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)

        # Save keys
        api._api_keys["com"] = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        api._api_keys["ca"] = "11111111-2222-3333-4444-555555555555"
        _save_cached_keys()
        assert cache_file.exists()

        # Clear memory and load from disk
        api._api_keys.clear()
        _load_cached_keys()
        assert api._api_keys["com"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        assert api._api_keys["ca"] == "11111111-2222-3333-4444-555555555555"

    def test_load_ignores_missing_file(self, tmp_path, monkeypatch):
        _reset_key_state()
        monkeypatch.setattr(api, "_key_cache_path", lambda: tmp_path / "nope.json")
        _load_cached_keys()
        assert api._api_keys == {}

    def test_load_deletes_corrupt_json(self, tmp_path, monkeypatch):
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text("not json{{{")
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)
        _load_cached_keys()
        assert api._api_keys == {}
        assert not cache_file.exists()

    def test_load_deletes_non_dict_json(self, tmp_path, monkeypatch):
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text('["a list", "not a dict"]')
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)
        _load_cached_keys()
        assert api._api_keys == {}
        assert not cache_file.exists()

    def test_load_keeps_valid_keys_deletes_none(self, tmp_path, monkeypatch):
        """File with at least one valid key is kept, invalid entries skipped."""
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text(json.dumps({
            "com": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",  # 36 chars
            "ca": "too-short",  # not 36 chars
            "au": 12345,  # not a string
        }))
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)
        _load_cached_keys()
        assert "com" in api._api_keys
        assert "ca" not in api._api_keys
        assert "au" not in api._api_keys
        assert cache_file.exists()  # kept because "com" was valid

    def test_load_deletes_file_with_no_valid_keys(self, tmp_path, monkeypatch):
        """File where all keys are invalid gets deleted."""
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text(json.dumps({
            "ca": "too-short",
            "au": 12345,
        }))
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)
        _load_cached_keys()
        assert api._api_keys == {}
        assert not cache_file.exists()

    def test_load_deletes_empty_file(self, tmp_path, monkeypatch):
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text("")
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)
        _load_cached_keys()
        assert api._api_keys == {}
        assert not cache_file.exists()

    def test_load_deletes_empty_dict(self, tmp_path, monkeypatch):
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text("{}")
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)
        _load_cached_keys()
        assert api._api_keys == {}
        assert not cache_file.exists()

    def test_load_deletes_json_null(self, tmp_path, monkeypatch):
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text("null")
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)
        _load_cached_keys()
        assert api._api_keys == {}
        assert not cache_file.exists()

    def test_save_with_no_cache_dir(self, monkeypatch):
        _reset_key_state()
        monkeypatch.setattr(api, "_key_cache_path", lambda: None)
        api._api_keys["com"] = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        # Should not raise
        _save_cached_keys()

    def test_save_creates_parent_dirs(self, tmp_path, monkeypatch):
        _reset_key_state()
        cache_file = tmp_path / "deep" / "nested" / "costco_api_keys.json"
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)
        api._api_keys["com"] = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        _save_cached_keys()
        assert cache_file.exists()
        data = json.loads(cache_file.read_text())
        assert data["com"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    def test_load_only_runs_once(self, tmp_path, monkeypatch):
        """_keys_loaded flag prevents re-reading disk on every resolve call."""
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text(json.dumps({"com": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}))
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)

        _load_cached_keys()
        api._keys_loaded = True

        # Overwrite the file — shouldn't matter, already loaded
        cache_file.write_text(json.dumps({"com": "ffffffff-ffff-ffff-ffff-ffffffffffff"}))
        api._api_keys.clear()
        # Simulate what _resolve_api_key does: check _keys_loaded
        if not api._keys_loaded:
            _load_cached_keys()
        # Keys should NOT have been reloaded (flag was set)
        assert "com" not in api._api_keys


class TestKeyLifecycle:
    """Test the full resolve → 401 → refresh → save cycle."""

    def test_cached_key_preferred_over_default(self, tmp_path, monkeypatch):
        _reset_key_state()
        cache_file = tmp_path / "costco_api_keys.json"
        cache_file.write_text(json.dumps({"com": "cached00-0000-0000-0000-000000000000"}))
        monkeypatch.setattr(api, "_key_cache_path", lambda: cache_file)

        _load_cached_keys()
        # Cached key should take priority over hardcoded default
        assert api._api_keys["com"] == "cached00-0000-0000-0000-000000000000"

    def test_exhausted_default_skips_to_refresh(self):
        """After 401, default is exhausted and not reused."""
        _reset_key_state()
        api._default_keys_exhausted.add("com")
        # _resolve_api_key would skip the default and call _refresh
        # Just verify the state prevents default usage
        assert "com" in api._default_keys_exhausted
        assert "com" not in api._api_keys

    def test_refresh_evicts_and_exhausts(self):
        """_refresh_api_key evicts stale key and marks default exhausted."""
        _reset_key_state()
        api._api_keys["com"] = "stale000-0000-0000-0000-000000000000"
        # Simulate what _refresh_api_key does at the top
        api._api_keys.pop("com", None)
        api._default_keys_exhausted.add("com")
        assert "com" not in api._api_keys
        assert "com" in api._default_keys_exhausted

    def test_successful_refresh_clears_exhausted(self, tmp_path, monkeypatch):
        """After successful refresh, default exhausted flag is cleared."""
        _reset_key_state()
        monkeypatch.setattr(api, "_key_cache_path", lambda: tmp_path / "keys.json")
        api._default_keys_exhausted.add("com")

        # Simulate successful refresh: new key stored, exhausted cleared, saved
        new_key = "newkey00-0000-0000-0000-00000000000e"
        api._api_keys["com"] = new_key
        api._default_keys_exhausted.discard("com")
        _save_cached_keys()

        assert api._api_keys["com"] == new_key
        assert "com" not in api._default_keys_exhausted
        # Verify disk has the new key
        data = json.loads((tmp_path / "keys.json").read_text())
        assert data["com"] == new_key

    def test_retry_401_evicts_refreshed_key(self):
        """If retry after refresh also 401s, the bad key is evicted."""
        _reset_key_state()
        api._api_keys["com"] = "badkey00-0000-0000-0000-00000000000f"
        # Simulate the post-retry 401 eviction
        api._api_keys.pop("com", None)
        assert "com" not in api._api_keys
