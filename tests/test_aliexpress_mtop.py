"""The AliExpress MTop client: signing, the token it signs with, and recovery from MTop's TMD block.

Every MTop answer here is a real capture (tests/fixtures/aliexpress/, see its README), replayed only for
the request it answered: the same read (same data) signed with the same token, or none, at the same point
in its recorded exchange. That covers a token bootstrap, a bootstrap and an unsigned read MTop blocked
with an issued TMD URL, a read signed with a token past its life and its retry, and a product read.
wafer's session is faked only as wafer behaves: each GET gets the next recorded answer and the Set-Cookie
it carried lands in the jar; the browser solves are wafer's and only say whether they worked. A request
no capture answered gets a status-only answer with an empty body. Malformed answers are built inline:
they are inputs meant to break the parser, not MTop's.
"""

import asyncio
import json
import re
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from wafer import ResponseTooLarge

from fetchaller.aliexpress.mtop import (
    MTopClient,
    _issued_tmd_challenge_url,
    _parse_token_cookie,
    compute_sign,
)

FIXTURES = Path(__file__).parent / "fixtures" / "aliexpress"


def _recorded(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def _token_cookie(recorded: dict) -> str | None:
    """The ``_m_h5_tk`` value an answer set, as wafer's jar keeps it."""
    match = re.search(r"(?:^|; )_m_h5_tk=([^;]+)", recorded["headers"].get("set-cookie", ""))
    return match.group(1) if match else None


# A bootstrap read (data {}, token "undefined"): FAIL_SYS_TOKEN_EMPTY and a new _m_h5_tk. Two sessions.
BOOTSTRAP = _recorded("mtop_bootstrap_token_empty.json")
BOOTSTRAP_OTHER_SESSION = _recorded("mtop_bootstrap_token_empty_second_session.json")
# The same bootstrap read, blocked: FAIL_SYS_USER_VALIDATE and RGV587, an issued TMD URL, no token.
BOOTSTRAP_BLOCKED = _recorded("mtop_bootstrap_user_validate.json")
# A product read (1005006121923099, USD). 2026-12-10: sent with no token after BOOTSTRAP_BLOCKED, blocked
# the same way; then, after the TMD solve and BOOTSTRAP, signed with TOKEN_A and answered (READ_OK).
# 2026-12-11: signed with TOKEN_A after it expired, FAIL_SYS_TOKEN_EXOIRED carrying TOKEN_C; the retry
# signed with TOKEN_C answered (READ_AFTER_REFRESH).
READ_BLOCKED = _recorded("mtop_pdp_1005006121923099_user_validate.json")
READ_EXPIRED = _recorded("mtop_pdp_1005006121923099_token_expired.json")
READ_AFTER_REFRESH = _recorded("mtop_pdp_1005006121923099_after_token_refresh.json")
READ_OK = _recorded("mtop_pdp_1005006121923099.json")
# The bootstrap after a TMD solve, for which no answer was recorded: a status, no body, no token.
NO_ANSWER = {"status": 503, "headers": {}, "body": ""}

TOKEN_A = _token_cookie(BOOTSTRAP)
TOKEN_B = _token_cookie(BOOTSTRAP_OTHER_SESSION)
TOKEN_C = _token_cookie(READ_EXPIRED)
ISSUED_TMD_URL = json.loads(READ_BLOCKED["body"])["data"]["url"]
READ = ("mtop.aliexpress.pdp.pc.query", "1.0", json.loads(parse_qs(urlsplit(READ_OK["url"]).query)["data"][0]))


class _Answer:
    """wafer's response to one recorded answer."""

    def __init__(self, recorded: dict):
        self.status_code = recorded["status"]
        self.text = recorded["body"]
        self.headers = {"content-type": recorded["headers"].get("content-type", "")}


class _Session:
    """wafer's session as MTop meets it: each GET answers with the next recorded answer, and an answer's
    ``_m_h5_tk`` Set-Cookie lands in the jar. The browser solves report only whether they worked."""

    def __init__(self, *answers: dict, jar: str | None = None):
        self.answers = list(answers)
        self.jar = jar
        self.gets: list[dict] = []
        self.browser_prime = AsyncMock(return_value=True)
        self.browser_solve_challenge = AsyncMock(return_value=True)

    async def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append({"url": url, "params": params, "timeout": timeout})
        recorded = self.answers.pop(0)
        self.jar = _token_cookie(recorded) or self.jar
        return _Answer(recorded)

    def get_cookie(self, name, url):
        assert name == "_m_h5_tk"
        return self.jar

    def signed_with(self, index: int) -> str:
        """The token cookie whose token signed GET *index*: "undefined" for a bootstrap, "" for none."""
        params = self.gets[index]["params"]
        for cookie in (TOKEN_A, TOKEN_B, TOKEN_C, "undefined", ""):
            if compute_sign(_token(cookie), params["t"], params["appKey"], params["data"]) == params["sign"]:
                return cookie
        raise AssertionError("signed with no known token")


def _client(session: _Session | None = None, *, token_cookie: str | None = None, browser_solver=None) -> MTopClient:
    client = MTopClient(browser_solver=browser_solver)
    if session is not None:
        client._session = session
    if token_cookie is not None:
        assert client._set_token_cookie(token_cookie)
    return client


def _token(cookie: str) -> str:
    return cookie.split("_", 1)[0]


class TestComputeSign:
    """Sign computation with known inputs."""

    def test_matches_the_signature_mtop_accepted(self):
        # The recorded product read was signed with TOKEN_A and answered SUCCESS.
        query = parse_qs(urlsplit(READ_OK["url"]).query)
        assert json.loads(READ_OK["body"])["ret"] == ["SUCCESS::调用成功"]
        assert compute_sign(_token(TOKEN_A), query["t"][0], query["appKey"][0], query["data"][0]) == query["sign"][0]

    def test_deterministic(self):
        """Same inputs always produce same sign."""
        args = ("token123", "1700000000000", "12574478", '{"key":"val"}')
        assert compute_sign(*args) == compute_sign(*args)

    def test_different_tokens_produce_different_signs(self):
        """Different tokens must produce different signatures."""
        s1 = compute_sign("tokenA", "1700000000000", "12574478", "{}")
        s2 = compute_sign("tokenB", "1700000000000", "12574478", "{}")
        assert s1 != s2

    def test_undefined_token(self):
        """Token 'undefined' (used during bootstrap) produces a valid sign."""
        result = compute_sign("undefined", "1700000000000", "12574478", "{}")
        assert len(result) == 32


class TestTokenCookieParsing:
    def test_real_cookie_shape(self):
        assert _parse_token_cookie(TOKEN_A) == "99126a897d8329b948c370e48fd4946a"

    @pytest.mark.parametrize(
        "value",
        [
            None,
            "",
            "_1700000000",
            "token_",
            "token_not-a-timestamp",
            "token_extra_parts_1700000000",
            "token\ncontrol_1700000000",
            ("x" * 129) + "_1700000000",
            "token_123",
            "token_12345678901234567",
        ],
    )
    def test_rejects_malformed_cookie(self, value):
        assert _parse_token_cookie(value) is None


class TestIssuedTmdChallengeUrl:
    def test_accepts_the_issued_acs_tmd_url(self):
        for recorded in (READ_BLOCKED, BOOTSTRAP_BLOCKED):
            result = json.loads(recorded["body"])
            assert _issued_tmd_challenge_url(result) == result["data"]["url"]

    @pytest.mark.parametrize(
        "value",
        [
            None,
            "",
            "http://acs.aliexpress.com/_____tmd_____/punish?x5secdata=x",
            "https://evil.example/_____tmd_____/punish?x5secdata=x",
            "https://acs.aliexpress.com/other?x5secdata=x",
            "https://acs.aliexpress.com/_____tmd_____/punish",
            "https://acs.aliexpress.com/_____tmd_____/punish-evil?x5secdata=x",
            "https://acs.aliexpress.com/_____tmd_____/punish?x5secdata=",
            "https://acs.aliexpress.com/_____tmd_____/punish?x5secdata=x&x5secdata=y",
            "https://acs.aliexpress.com/_____tmd_____/punish?x5secdata=x#fragment",
            "https://user@acs.aliexpress.com/_____tmd_____/punish?x5secdata=x",
            (
                "https://acs.aliexpress.com/arbitrary/prefix/"
                "_____tmd_____/punish?x5secdata=x"
            ),
            (
                "https://acs.aliexpress.com/h5/mtop.alibaba.product/1.0/"
                "_____tmd_____/punish?x5secdata=x"
            ),
            (
                "https://acs.aliexpress.com/h5/"
                "mtop.aliexpress.pdp.pc.query/latest/"
                "_____tmd_____/punish?x5secdata=x"
            ),
        ],
    )
    def test_rejects_untrusted_or_incomplete_url(self, value):
        assert _issued_tmd_challenge_url({"data": {"url": value}}) is None


class TestMTopClient:
    """Token bootstrap, the request flow and TMD recovery."""

    @pytest.mark.asyncio
    @patch("fetchaller.aliexpress.mtop.wafer.AsyncSession")
    async def test_native_session_has_a_hard_response_cap(self, mock_session):
        client = MTopClient(browser_solver="solver")

        with patch(
            "fetchaller.aliexpress.mtop.get_wafer_cache_dir",
            return_value="/tmp/wafer-cache",
        ):
            assert await client._get_session() is mock_session.return_value
        mock_session.assert_called_once_with(
            max_rotations=0,
            cache_dir="/tmp/wafer-cache",
            browser_solver="solver",
            solve_origin="https://www.aliexpress.com/",
            max_response_size=5 * 1024 * 1024,
        )

    @pytest.mark.asyncio
    async def test_native_response_too_large_is_never_downgraded_to_parse_error(self):
        session = MagicMock()
        session.get = AsyncMock(
            side_effect=ResponseTooLarge(
                "https://acs.aliexpress.com/h5/mtop.test.api/1.0/",
                5 * 1024 * 1024 + 1,
                5 * 1024 * 1024,
            )
        )
        client = _client(session, token_cookie=TOKEN_A)

        with pytest.raises(ResponseTooLarge):
            await client.request(*READ)

    @pytest.mark.asyncio
    async def test_bootstrap_takes_the_token_mtop_sets(self):
        session = _Session(BOOTSTRAP)
        client = _client(session)

        await client._bootstrap_token()

        assert client._token == _token(TOKEN_A)
        assert session.signed_with(0) == "undefined"

    @pytest.mark.asyncio
    async def test_bootstrap_without_token_defers_to_issued_mtop_challenge(self):
        """Do not burn a generic browser timeout before an issued TMD URL."""
        session = _Session(BOOTSTRAP_BLOCKED)
        client = _client(session, browser_solver=object())

        await client._bootstrap_token()

        assert len(session.gets) == 1
        assert client._token == ""
        session.browser_prime.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_expired_token_is_replaced_by_the_one_its_answer_carries(self):
        # acs.aliexpress.com, 2026-12-11: a read signed with a token past its
        # life answered FAIL_SYS_TOKEN_EXOIRED and set the next token itself.
        session = _Session(READ_EXPIRED, READ_AFTER_REFRESH, jar=TOKEN_A)
        client = _client(session, token_cookie=TOKEN_A)

        result = await client.request(*READ)

        assert result["ret"] == ["SUCCESS::调用成功"]
        assert [session.signed_with(i) for i in range(len(session.gets))] == [TOKEN_A, TOKEN_C]
        assert client._token == _token(TOKEN_C)

    @pytest.mark.asyncio
    async def test_a_block_without_a_browser_is_returned_without_a_retry(self):
        # acs.aliexpress.com, 2026-12-10: the bootstrap blocked, then the
        # read. MTop's block carries both FAIL_SYS_USER_VALIDATE and RGV587_ERROR.
        session = _Session(BOOTSTRAP_BLOCKED, READ_BLOCKED)
        session.browser_solve_challenge.return_value = False  # what wafer answers with no browser solver
        client = _client(session)

        result = await client.request(*READ)

        assert result["ret"][0] == "FAIL_SYS_USER_VALIDATE"
        assert result["ret"][1].startswith("RGV587_ERROR::SM")
        assert [session.signed_with(i) for i in range(len(session.gets))] == ["undefined", ""]

    @pytest.mark.asyncio
    async def test_expired_operation_deadline_stops_before_mtop_transport(self):
        session = _Session()
        client = _client(session, token_cookie=TOKEN_A)

        with pytest.raises(TimeoutError, match="deadline exhausted"):
            await client.request(*READ, deadline=time.monotonic() - 0.1)

        assert session.gets == []

    @pytest.mark.asyncio
    async def test_tmd_solve_without_browser_token_bootstraps_under_clearance(self):
        # acs.aliexpress.com, 2026-12-10, in this order: the bootstrap blocked,
        # the read blocked, the issued URL solved, the bootstrap answered with
        # a token, the read answered.
        session = _Session(BOOTSTRAP_BLOCKED, READ_BLOCKED, BOOTSTRAP, READ_OK)
        client = _client(session, browser_solver=object())

        result = await client.request(*READ)

        assert result["ret"] == ["SUCCESS::调用成功"]
        session.browser_solve_challenge.assert_awaited_once_with(
            ISSUED_TMD_URL,
            "tmd",
            timeout=165,
            max_response_size=2 * 1024 * 1024,
        )
        session.browser_prime.assert_not_called()
        # The blocked bootstrap left no token, so the read went out unsigned to draw the issued URL.
        assert [session.signed_with(i) for i in range(len(session.gets))] == ["undefined", "", "undefined", TOKEN_A]

    @pytest.mark.asyncio
    async def test_tmd_post_clearance_bootstrap_failure_does_not_retry_unsigned(self):
        # The recorded bootstrap and read blocks, then a bootstrap after the
        # solve that sets no token.
        session = _Session(BOOTSTRAP_BLOCKED, READ_BLOCKED, NO_ANSWER)
        client = _client(session, browser_solver=object())

        result = await client.request(*READ)

        assert result == json.loads(READ_BLOCKED["body"])
        assert len(session.gets) == 3
        session.browser_solve_challenge.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_tmd_browser_token_never_overwrites_concurrent_newer_token(self):
        solve_started = asyncio.Event()
        release_solve = asyncio.Event()
        session = _Session(jar=TOKEN_A)

        async def solve(*_args, **_kwargs):
            solve_started.set()
            await release_solve.wait()
            return True

        session.browser_solve_challenge.side_effect = solve
        client = _client(session, browser_solver=object())

        task = asyncio.create_task(client._solve_issued_tmd_challenge(ISSUED_TMD_URL, 0))
        await solve_started.wait()
        client._set_token_cookie(TOKEN_B)
        release_solve.set()

        assert await task
        assert client._token == _token(TOKEN_B)

    @pytest.mark.asyncio
    async def test_issued_tmd_solve_is_capped_by_operation_deadline(self, virtual_clock):
        session = _Session(BOOTSTRAP_BLOCKED, READ_BLOCKED)
        session.browser_solve_challenge.return_value = False
        client = _client(session, browser_solver=object())

        await client.request(*READ, deadline=time.monotonic() + 0.2)

        assert session.browser_solve_challenge.call_args.kwargs["timeout"] == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_concurrent_issued_tmd_recovery_shares_one_browser_solve(self):
        """A shared clearance must unblock every waiting MTop retry."""
        both_blocked = asyncio.Event()
        release_solve = asyncio.Event()
        solve_started = asyncio.Event()

        class _Concurrent(_Session):
            """The 2026-12-10 exchange for two reads at once: bootstraps and reads each take the answer
            recorded at their point in it, the blocks before the solve and the answers after. A blocked
            read waits until both reads are blocked."""

            def __init__(self):
                super().__init__()
                self.bootstraps = [BOOTSTRAP_BLOCKED, BOOTSTRAP_BLOCKED, BOOTSTRAP]
                self.reads = [READ_BLOCKED, READ_BLOCKED, READ_OK, READ_OK]
                self.blocked = 0

            async def get(self, url, params=None, headers=None, timeout=None):
                self.answers.append((self.bootstraps if params["data"] == "{}" else self.reads).pop(0))
                answer = await super().get(url, params=params, headers=headers, timeout=timeout)
                if answer.text == READ_BLOCKED["body"]:
                    self.blocked += 1
                    if self.blocked == 2:
                        both_blocked.set()
                    await both_blocked.wait()
                return answer

        session = _Concurrent()

        async def solve(*_args, **_kwargs):
            solve_started.set()
            await release_solve.wait()
            return True

        session.browser_solve_challenge.side_effect = solve
        client = _client(session, browser_solver=object())

        tasks = [asyncio.create_task(client.request(*READ)) for _ in range(2)]
        await solve_started.wait()
        release_solve.set()
        results = await asyncio.gather(*tasks)

        assert [result["ret"] for result in results] == [["SUCCESS::调用成功"]] * 2
        assert session.browser_solve_challenge.await_count == 1
        # Each read bootstrapped and was blocked; after the one solve, one bootstrap served both retries.
        signed = sorted(session.signed_with(i) for i in range(len(session.gets)))
        assert signed == sorted(["undefined"] * 3 + [""] * 2 + [TOKEN_A] * 2)
        assert client._tmd_recovery_generation == 1

    @pytest.mark.asyncio
    async def test_concurrent_browser_recovery_is_deduplicated(self):
        session = _Session(jar=TOKEN_A)
        client = _client(session, browser_solver=object())

        recovered = await asyncio.gather(
            client._warm_origin_for_token(0),
            client._warm_origin_for_token(0),
            client._warm_origin_for_token(0),
        )

        assert recovered == [True, True, True]
        session.browser_prime.assert_awaited_once()
        assert client._browser_prime_generation == 1

    @pytest.mark.asyncio
    async def test_stale_expiry_response_does_not_clear_newer_token(self):
        read_started = asyncio.Event()
        install_new_token = asyncio.Event()

        class _Slow(_Session):
            async def get(self, url, params=None, headers=None, timeout=None):
                if not self.gets:
                    read_started.set()
                    await install_new_token.wait()
                return await super().get(url, params=params, headers=headers, timeout=timeout)

        session = _Slow(READ_EXPIRED, READ_AFTER_REFRESH, jar=TOKEN_A)
        client = _client(session, token_cookie=TOKEN_A)

        task = asyncio.create_task(client.request(*READ))
        await read_started.wait()
        # Another read installs the next token while this one is in flight. It is TOKEN_C, the one the
        # recorded expiry answer sets, so the retry is the recorded one.
        session.jar = TOKEN_C
        client._set_token_cookie(TOKEN_C)
        install_new_token.set()

        assert (await task)["ret"] == ["SUCCESS::调用成功"]
        # The stale expiry neither cleared the newer token nor bootstrapped over it.
        assert [session.signed_with(i) for i in range(len(session.gets))] == [TOKEN_A, TOKEN_C]
        assert client._token == _token(TOKEN_C)

    @pytest.mark.asyncio
    async def test_browser_prime_does_not_overwrite_newer_token(self):
        prime_started = asyncio.Event()
        finish_prime = asyncio.Event()
        session = _Session(jar=TOKEN_A)

        async def browser_prime(*_args, **_kwargs):
            prime_started.set()
            await finish_prime.wait()
            return True

        session.browser_prime.side_effect = browser_prime
        client = _client(session, browser_solver=object())

        task = asyncio.create_task(client._warm_origin_for_token(0))
        await prime_started.wait()
        client._set_token_cookie(TOKEN_B)
        finish_prime.set()

        assert await task
        assert client._token == _token(TOKEN_B)
        assert client._browser_prime_generation == 0

    @pytest.mark.asyncio
    async def test_browser_prime_runtime_error_is_recovery_failure(self):
        client = MTopClient(browser_solver=object())
        mock_session = MagicMock()
        mock_session.browser_prime = AsyncMock(
            side_effect=RuntimeError("solver closed")
        )
        client._session = mock_session

        assert not await client._warm_origin_for_token(0)
        assert client._browser_prime_generation == 0
        assert client._token == ""

    @pytest.mark.asyncio
    async def test_session_creation_error_is_recovery_failure(self):
        client = MTopClient(browser_solver=object())
        client._get_session = AsyncMock(
            side_effect=RuntimeError("session unavailable")
        )

        assert not await client._warm_origin_for_token(0)
        assert client._browser_prime_generation == 0
        assert client._token == ""

    @pytest.mark.asyncio
    async def test_cookie_lookup_error_is_recovery_failure(self):
        client = MTopClient(browser_solver=object())
        mock_session = MagicMock()
        mock_session.browser_prime = AsyncMock(return_value=True)
        mock_session.get_cookie.side_effect = RuntimeError("jar unavailable")
        client._session = mock_session

        assert not await client._warm_origin_for_token(0)
        assert client._browser_prime_generation == 0
        assert client._token == ""

    @pytest.mark.asyncio
    async def test_malformed_browser_token_never_advances_generation(self):
        client = MTopClient(browser_solver=object())
        mock_session = MagicMock()
        mock_session.browser_prime = AsyncMock(return_value=True)
        mock_session.get_cookie.return_value = "_1700000000"
        client._session = mock_session

        recovered = await asyncio.gather(
            client._warm_origin_for_token(0),
            client._warm_origin_for_token(0),
            client._warm_origin_for_token(0),
        )

        assert recovered == [False, False, False]
        assert mock_session.browser_prime.await_count == 3
        assert client._browser_prime_generation == 0
        assert client._token == ""

    @pytest.mark.asyncio
    async def test_concurrent_bootstrap_uses_lock(self):
        """Concurrent bootstraps are serialized: the first one reads, the rest find the token set."""
        session = _Session(BOOTSTRAP)
        client = _client(session)

        await asyncio.gather(
            client._bootstrap_token(),
            client._bootstrap_token(),
            client._bootstrap_token(),
        )

        assert len(session.gets) == 1
        assert client._token == _token(TOKEN_A)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "lock_name",
        ["_bootstrap_lock", "_browser_prime_lock", "_tmd_recovery_lock"],
    )
    async def test_recovery_lock_wait_respects_operation_deadline(self, lock_name, virtual_clock):
        client = MTopClient()
        lock = getattr(client, lock_name)
        await lock.acquire()
        try:
            with pytest.raises(TimeoutError, match="deadline exhausted"):
                async with client._deadline_lock(
                    lock, time.monotonic() + 0.01
                ):
                    pytest.fail("contended recovery lock must not be acquired")
        finally:
            lock.release()

    @pytest.mark.asyncio
    async def test_a_recorded_product_read_comes_back_whole(self):
        session = _Session(READ_OK, jar=TOKEN_A)
        client = _client(session, token_cookie=TOKEN_A)

        result = await client.request(*READ)

        assert result == json.loads(READ_OK["body"])
        assert session.gets[0]["url"] == "https://acs.aliexpress.com/h5/mtop.aliexpress.pdp.pc.query/1.0/"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", ["[]", "null", '"not an object"', "42"])
    async def test_non_object_json_response_is_parse_error(self, body):
        client = MTopClient()
        mock_session = MagicMock()
        mock_session.get_cookie.return_value = None
        mock_resp = MagicMock()
        mock_resp.text = body
        mock_session.get = AsyncMock(return_value=mock_resp)
        client._session = mock_session

        assert await client._do_request("mtop.test.api", "1.0", {}) == {
            "ret": ["PARSE_ERROR"],
            "data": {},
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ret", [[1, None, {"error": "unexpected"}], {"error": "unexpected"}])
    async def test_non_string_ret_values_do_not_crash_error_handling(self, ret):
        client = MTopClient()
        client._token = "validtoken"
        client._token_time = 9999999999.0
        mock_session = MagicMock()
        mock_session.get_cookie.return_value = None
        mock_resp = MagicMock()
        mock_resp.text = json.dumps({"ret": ret})
        mock_session.get = AsyncMock(return_value=mock_resp)
        client._session = mock_session

        assert await client.request("mtop.test.api", "1.0", {}) == {"ret": ret}

    @pytest.mark.asyncio
    async def test_close_releases_session(self):
        """close() should release the session reference."""
        client = MTopClient()
        client._session = AsyncMock()

        await client.close()
        assert client._session is None
