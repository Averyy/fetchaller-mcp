"""Tests for the DigiKey API client (digikey/api.py).

The DigiKey API needs OAuth client credentials and none are configured here, so the only answer that can be
recorded is its refusal: ``fixtures/digikey/token_invalid_client.json`` is DigiKey's real HTTP 401 to a token
request with an invalid client id, captured 2026-12-10. Product formatting has no recorded answer and is not tested
here. Other statuses and timeouts are status-only fakes.
"""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from fetchaller.digikey.api import (
    TokenManager,
    _format_search_results,
    _token_managers,
    extract_part_from_url,
    extract_search_keyword,
    get_product,
)
from fetchaller.tools.fetch import default_timeout, fetch_url
from tests.test_fetch_integration import _PARSER_BUDGET, _PATCH_SSRF, MockResponse, MockWaferSession, _patch_wafer

FIXTURES = Path(__file__).parent / "fixtures" / "digikey"
TOKEN_URL = "https://api.digikey.com/v1/oauth2/token"
PRODUCT_URL = "https://www.digikey.com/en/products/detail/texas-instruments/LM358P/277042"


def _token_refused() -> httpx.Response:
    """DigiKey's recorded answer to a token request from an unknown client."""
    return httpx.Response(
        401,
        content=(FIXTURES / "token_invalid_client.json").read_bytes(),
        headers={"content-type": "application/json"},
        request=httpx.Request("POST", TOKEN_URL),
    )


def _client(*answers):
    """A stand-in for httpx.AsyncClient whose ``post`` returns (or raises) ``answers`` in order."""
    client = AsyncMock()
    client.post.side_effect = list(answers)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client


@pytest.fixture(autouse=True)
def _fresh_token_managers():
    _token_managers.clear()
    yield
    _token_managers.clear()


# ---------------------------------------------------------------------------
# URL parsing
# ---------------------------------------------------------------------------


class TestURLParsing:
    def test_extract_part_from_product_url(self):
        url = "https://www.digikey.com/en/products/detail/texas-instruments/LM358P/277042"
        result = extract_part_from_url(url)
        assert result == ("texas-instruments", "LM358P", "277042")

    def test_extract_part_from_ca_url(self):
        url = "https://www.digikey.ca/en/products/detail/stmicro/STM32F103C8T6/1754198"
        result = extract_part_from_url(url)
        assert result == ("stmicro", "STM32F103C8T6", "1754198")

    def test_extract_part_without_locale_prefix(self):
        url = "https://www.digikey.com/products/detail/ti/LM358P/277042"
        result = extract_part_from_url(url)
        assert result == ("ti", "LM358P", "277042")

    def test_extract_part_returns_none_for_search(self):
        url = "https://www.digikey.com/en/products/result?keywords=LM358"
        assert extract_part_from_url(url) is None

    def test_extract_part_returns_none_for_generic(self):
        url = "https://www.digikey.com/"
        assert extract_part_from_url(url) is None

    def test_extract_search_keyword(self):
        url = "https://www.digikey.com/en/products/result?keywords=LM358"
        assert extract_search_keyword(url) == "LM358"

    def test_extract_search_keyword_ca(self):
        url = "https://www.digikey.ca/en/products/result?keywords=ESP32"
        assert extract_search_keyword(url) == "ESP32"

    def test_extract_search_keyword_returns_none_for_product(self):
        url = "https://www.digikey.com/en/products/detail/ti/LM358P/277042"
        assert extract_search_keyword(url) is None

    def test_extract_search_keyword_returns_none_for_missing_param(self):
        url = "https://www.digikey.com/en/products/result?category=opamps"
        assert extract_search_keyword(url) is None


# ---------------------------------------------------------------------------
# Token manager
# ---------------------------------------------------------------------------


class TestTokenManager:
    @pytest.mark.asyncio
    async def test_refused_credentials_leave_no_token(self):
        tm = TokenManager("fetchaller-test-invalid-id", "fetchaller-test-invalid-secret")
        client = _client(_token_refused())
        with (
            patch("fetchaller.digikey.api.httpx.AsyncClient", return_value=client),
            pytest.raises(httpx.HTTPStatusError),
        ):
            await tm.ensure_token()

        form = client.post.call_args.kwargs["data"]
        assert client.post.call_args.args[0] == TOKEN_URL
        assert form["grant_type"] == "client_credentials"
        assert form["client_id"] == "fetchaller-test-invalid-id"
        assert tm.is_expired is True

    @pytest.mark.asyncio
    async def test_ensure_token_reuses_valid_token(self):
        tm = TokenManager("id", "secret")
        tm._token = "cached-token"
        tm._token_expires = time.time() + 600

        with patch("fetchaller.digikey.api.httpx.AsyncClient") as mock_client_cls:
            token = await tm.ensure_token()
            assert token == "cached-token"
            # Should not have made any HTTP call
            mock_client_cls.assert_not_called()


class TestFormatSearchResults:
    def test_format_search_results_empty(self):
        md = _format_search_results([], 0)
        assert md == "No results found."


# ---------------------------------------------------------------------------
# get_product entry point
# ---------------------------------------------------------------------------


class TestGetProduct:
    @pytest.mark.asyncio
    async def test_missing_credentials_returns_error(self):
        with patch.dict("os.environ", {}, clear=True):
            result = await get_product(
                "https://www.digikey.com/en/products/detail/ti/LM358P/277042",
                client_id="",
                client_secret="",
            )
            assert "error" in result
            assert "DIGIKEY_CLIENT_ID" in result["error"]

    @pytest.mark.asyncio
    async def test_unrecognized_url_returns_error(self):
        result = await get_product(
            "https://www.digikey.com/",
            client_id="test-id",
            client_secret="test-secret",
        )
        assert "error" in result
        assert "Could not extract" in result["error"]

    @pytest.mark.asyncio
    async def test_refused_credentials_return_auth_error(self):
        client = _client(_token_refused())
        with patch("fetchaller.digikey.api.httpx.AsyncClient", return_value=client):
            result = await get_product(
                PRODUCT_URL, client_id="fetchaller-test-invalid-id", client_secret="fetchaller-test-invalid-secret",
            )
        assert result == {
            "error": "DigiKey API authentication failed. Check DIGIKEY_CLIENT_ID and DIGIKEY_CLIENT_SECRET."
        }
        # Nothing past the refused token request.
        assert client.post.call_count == 1
        client.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_http_429_returns_rate_limit_error(self):
        client = _client(httpx.Response(429, request=httpx.Request("POST", TOKEN_URL)))
        with patch("fetchaller.digikey.api.httpx.AsyncClient", return_value=client):
            result = await get_product(PRODUCT_URL, client_id="test-id", client_secret="test-secret")
        assert "error" in result
        assert "rate limit" in result["error"].lower()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("url", "site", "currency"),
        [
            (PRODUCT_URL, "US", "USD"),
            ("https://www.digikey.ca/en/products/detail/texas-instruments/LM358P/277042", "CA", "CAD"),
            ("https://www.digikey.co.uk/en/products/detail/texas-instruments/LM358P/277042", "UK", "GBP"),
        ],
    )
    async def test_the_store_the_url_names_decides_the_prices(self, url, site, currency):
        """Every read was priced for DigiKey Canada, whichever DigiKey store the URL named."""
        manager = TokenManager("test-id", "test-secret")
        manager._token = "cached-token"
        manager._token_expires = time.time() + 600
        _token_managers["test-id"] = manager
        client = _client()
        client.get.side_effect = [httpx.Response(429, request=httpx.Request("GET", url))]
        with patch("fetchaller.digikey.api.httpx.AsyncClient", return_value=client):
            await get_product(url, client_id="test-id", client_secret="test-secret")

        headers = client.get.call_args.kwargs["headers"]
        assert headers["X-DIGIKEY-Locale-Site"] == site
        assert headers["X-DIGIKEY-Locale-Currency"] == currency

    @pytest.mark.asyncio
    async def test_timeout_returns_error(self):
        client = _client(httpx.TimeoutException("timeout"))
        with patch("fetchaller.digikey.api.httpx.AsyncClient", return_value=client):
            result = await get_product(PRODUCT_URL, client_id="test-id", client_secret="test-secret")
        assert "error" in result
        assert "timed out" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_the_page_is_read_when_the_api_is_rate_limited(self, monkeypatch):
        """fetch returned the API's HTTP 429 as its answer, though the product page itself could be read."""
        monkeypatch.setenv("DIGIKEY_CLIENT_ID", "test-id")
        monkeypatch.setenv("DIGIKEY_CLIENT_SECRET", "test-secret")
        client = _client(httpx.Response(429, request=httpx.Request("POST", TOKEN_URL)))
        page = MockResponse((FIXTURES / "lm358p.html").read_bytes(), "text/html", 200, PRODUCT_URL)
        with (
            _PATCH_SSRF,
            _patch_wafer(MockWaferSession({PRODUCT_URL: page})),
            patch("fetchaller.digikey.api.httpx.AsyncClient", return_value=client),
        ):
            result = await fetch_url(PRODUCT_URL, timeout=_PARSER_BUDGET, max_tokens=10_000)
        assert client.post.call_count == 1
        assert "LM358P" in result["content"]

    @pytest.mark.asyncio
    async def test_when_the_page_fails_too_the_error_names_both(self, monkeypatch):
        monkeypatch.setenv("DIGIKEY_CLIENT_ID", "test-id")
        monkeypatch.setenv("DIGIKEY_CLIENT_SECRET", "test-secret")
        client = _client(httpx.Response(429, request=httpx.Request("POST", TOKEN_URL)))
        page = MockResponse(b"", "text/html", 503, PRODUCT_URL)
        with (
            _PATCH_SSRF,
            _patch_wafer(MockWaferSession({PRODUCT_URL: page})),
            patch("fetchaller.digikey.api.httpx.AsyncClient", return_value=client),
        ):
            result = await fetch_url(PRODUCT_URL, timeout=_PARSER_BUDGET, max_tokens=10_000)
        assert "rate limit" in result["error"] and "503" in result["error"]

    def test_the_page_gets_time_for_its_browser_solve(self):
        """A cold product page took 16 to 19 s, and fetch's default of 10 s cut it short."""
        assert default_timeout(PRODUCT_URL, 10) >= 30
