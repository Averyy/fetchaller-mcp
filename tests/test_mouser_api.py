"""Tests for the Mouser API client (mouser/api.py).

The Mouser API is keyed and no key is configured here, so the only answers that can be recorded are its refusals:
``fixtures/mouser/api_*_invalid_key.json`` are Mouser's real replies (HTTP 200 with an ``Errors`` list) to a part
number and a keyword search sent with an invalid key on 2026-12-10. Part formatting has no recorded answer and is
not tested here. Status codes and timeouts are status-only fakes.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from fetchaller.mouser.api import (
    _extract_parts,
    _extract_total,
    _format_search_results,
    extract_mpn_from_url,
    extract_search_keyword,
    get_product,
    search_by_keyword,
    search_by_part_number,
)
from fetchaller.tools.fetch import fetch_url
from tests.test_fetch_integration import _PARSER_BUDGET, _PATCH_SSRF, MockResponse, MockWaferSession, _patch_wafer

FIXTURES = Path(__file__).parent / "fixtures" / "mouser"
INVALID_KEY = "fetchaller-test-invalid-key"


def _recorded(name: str, endpoint: str) -> httpx.Response:
    """Mouser's recorded answer to ``endpoint`` (``partnumber`` or ``keyword``)."""
    return httpx.Response(
        200,
        content=(FIXTURES / name).read_bytes(),
        headers={"content-type": "application/json; charset=utf-8"},
        request=httpx.Request("POST", f"https://api.mouser.com/api/v2/search/{endpoint}"),
    )


def _status(code: int, **body) -> httpx.Response:
    request = httpx.Request("POST", "https://api.mouser.com/api/v2/search/partnumber")
    return httpx.Response(code, request=request, **body)


def _client(*answers):
    """A stand-in for httpx.AsyncClient whose ``post`` returns (or raises) ``answers`` in order."""
    client = AsyncMock()
    client.post.side_effect = list(answers)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


# ---------------------------------------------------------------------------
# URL parsing
# ---------------------------------------------------------------------------


class TestURLParsing:
    def test_extract_mpn_from_product_url(self):
        url = "https://www.mouser.com/ProductDetail/Texas-Instruments/LM358P?qs=abcdef"
        assert extract_mpn_from_url(url) == "LM358P"

    def test_extract_mpn_from_product_url_no_query(self):
        url = "https://www.mouser.com/ProductDetail/Espressif/ESP32-S3-WROOM-1"
        assert extract_mpn_from_url(url) == "ESP32-S3-WROOM-1"

    def test_extract_mpn_returns_none_for_search(self):
        url = "https://www.mouser.com/Search/Refine?Keyword=LM358"
        assert extract_mpn_from_url(url) is None

    def test_extract_mpn_returns_none_for_generic(self):
        url = "https://www.mouser.com/"
        assert extract_mpn_from_url(url) is None

    def test_extract_search_keyword(self):
        url = "https://www.mouser.com/Search/Refine?Keyword=LM358"
        assert extract_search_keyword(url) == "LM358"

    def test_extract_search_keyword_returns_none_for_product(self):
        url = "https://www.mouser.com/ProductDetail/TI/LM358P"
        assert extract_search_keyword(url) is None

    def test_extract_search_keyword_returns_none_for_missing_param(self):
        url = "https://www.mouser.com/Search/Refine?category=OpAmps"
        assert extract_search_keyword(url) is None


# ---------------------------------------------------------------------------
# Response handling
# ---------------------------------------------------------------------------


class TestResponseShape:
    def test_a_refusal_carries_no_parts(self):
        """Mouser answers a refused search with ``"SearchResults": null``, not an empty object."""
        data = _recorded("api_partnumber_invalid_key.json", "partnumber").json()
        assert data["SearchResults"] is None
        assert _extract_parts(data) == []
        assert _extract_total(data) == 0

    def test_no_parts_is_said_plainly(self):
        assert _format_search_results([], 0) == "No results found."


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class TestSearchByKeyword:
    @pytest.mark.asyncio
    async def test_key_and_keyword_are_sent(self):
        client = _client(_recorded("api_keyword_invalid_key.json", "keyword"))
        with patch("fetchaller.mouser.api.httpx.AsyncClient", return_value=client):
            data = await search_by_keyword("LM358P", INVALID_KEY)

        call = client.post.call_args
        assert call.args[0] == "https://api.mouser.com/api/v2/search/keyword"
        assert call.kwargs["params"] == {"apiKey": INVALID_KEY}
        assert call.kwargs["json"]["SearchByKeywordRequest"]["keyword"] == "LM358P"
        assert data["Errors"][0]["PropertyName"] == "API Key"


class TestSearchByPartNumber:
    @pytest.mark.asyncio
    async def test_part_numbers_are_piped_into_one_request(self):
        client = _client(_status(429))
        with (
            patch("fetchaller.mouser.api.httpx.AsyncClient", return_value=client),
            pytest.raises(httpx.HTTPStatusError),
        ):
            await search_by_part_number(["LM358P", "LM741CN"], INVALID_KEY)

        payload = client.post.call_args.kwargs["json"]
        assert payload["SearchByPartRequest"]["mouserPartNumber"] == "LM358P|LM741CN"


# ---------------------------------------------------------------------------
# get_product entry point
# ---------------------------------------------------------------------------


class TestGetProduct:
    @pytest.mark.asyncio
    async def test_missing_api_key_returns_error(self):
        with patch.dict("os.environ", {}, clear=True):
            result = await get_product("https://www.mouser.com/ProductDetail/TI/LM358P", api_key="")
            assert "error" in result
            assert "MOUSER_API_KEY" in result["error"]

    @pytest.mark.asyncio
    async def test_rejected_key_is_reported_not_read_as_no_results(self):
        """Mouser refuses a bad key with HTTP 200 and an ``Errors`` list, not with a 401."""
        client = _client(
            _recorded("api_partnumber_invalid_key.json", "partnumber"),
            _recorded("api_keyword_invalid_key.json", "keyword"),
        )
        with patch("fetchaller.mouser.api.httpx.AsyncClient", return_value=client):
            result = await get_product(
                "https://www.mouser.com/ProductDetail/Texas-Instruments/LM358P", api_key=INVALID_KEY,
            )

        assert result == {"error": "Invalid Mouser API key. Check MOUSER_API_KEY."}
        # The refusal ends the read: no keyword search is sent after it.
        assert client.post.call_count == 1

    @pytest.mark.asyncio
    async def test_unrecognized_url_returns_error(self):
        result = await get_product("https://www.mouser.com/", api_key="test-key")
        assert "error" in result
        assert "Could not extract" in result["error"]

    @pytest.mark.asyncio
    async def test_http_401_returns_auth_error(self):
        response = _status(401)
        client = _client(httpx.HTTPStatusError("401", request=response.request, response=response))
        with patch("fetchaller.mouser.api.httpx.AsyncClient", return_value=client):
            result = await get_product("https://www.mouser.com/ProductDetail/TI/LM358P", api_key="bad-key")
        assert "error" in result
        assert "Invalid" in result["error"]

    @pytest.mark.asyncio
    async def test_http_429_returns_rate_limit_error(self):
        response = _status(429)
        client = _client(httpx.HTTPStatusError("429", request=response.request, response=response))
        with patch("fetchaller.mouser.api.httpx.AsyncClient", return_value=client):
            result = await get_product("https://www.mouser.com/ProductDetail/TI/LM358P", api_key="test-key")
        assert "error" in result
        assert "rate limit" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_timeout_returns_error(self):
        client = _client(httpx.TimeoutException("timeout"))
        with patch("fetchaller.mouser.api.httpx.AsyncClient", return_value=client):
            result = await get_product("https://www.mouser.com/ProductDetail/TI/LM358P", api_key="test-key")
        assert "error" in result
        assert "timed out" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_the_page_is_read_when_the_api_is_rate_limited(self, monkeypatch):
        """fetch returned the API's HTTP 429 as its answer, though the product page itself could be read."""
        monkeypatch.setenv("MOUSER_API_KEY", "test-key")
        url = "https://www.mouser.com/ProductDetail/Texas-Instruments/LM358P"
        client = _client(_status(429))
        page = MockResponse((FIXTURES / "lm358p.html").read_bytes(), "text/html", 200, url)
        with (
            _PATCH_SSRF,
            _patch_wafer(MockWaferSession({url: page})),
            patch("fetchaller.mouser.api.httpx.AsyncClient", return_value=client),
        ):
            result = await fetch_url(url, timeout=_PARSER_BUDGET, max_tokens=10_000)
        assert client.post.call_count == 1
        assert "LM358P" in result["content"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [403, 200])
    async def test_the_error_names_the_daily_limit_when_the_page_fails_too(self, monkeypatch, status):
        """Mouser puts its limit in the body of an HTTP 403, and only "HTTP 403" was reported."""
        monkeypatch.setenv("MOUSER_API_KEY", "test-key")
        url = "https://www.mouser.com/ProductDetail/Texas-Instruments/LM358P"
        limit = {"Code": "TooManyRequests", "Message": "Maximum calls per day exceeded.", "ResourceKey": "MaxCallPerDay"}
        with (
            _PATCH_SSRF,
            _patch_wafer(MockWaferSession({url: MockResponse(b"", "text/html", 503, url)})),
            patch("fetchaller.mouser.api.httpx.AsyncClient", return_value=_client(_status(status, json={"Errors": [limit]}))),
        ):
            result = await fetch_url(url, timeout=_PARSER_BUDGET)
        assert "Maximum calls per day exceeded." in result["error"]
        assert "HTTP 503" in result["error"]
