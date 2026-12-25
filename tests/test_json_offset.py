"""Reading a large JSON answer in parts with ``offset``. Bodies are literal JSON on reserved hosts."""

import asyncio
import json
import random
import re
from unittest.mock import AsyncMock, patch

import pytest
from mcp import Client

from fetchaller.cache.part_store import PartStore, document_check
from fetchaller.cache.response_cache import ResponseCache
from fetchaller.config import Config
from fetchaller.security.ssrf import HostVerdict
from fetchaller.server import _validate_tool_arguments, create_server
from fetchaller.tools.fetch import (
    _JsonBudgetExceededError,
    _JsonOffsetError,
    fetch_url,
    truncate_json,
)

_MARK = "_fetchaller_truncated"
_URL = "https://api.example.com/board"
_TIMEOUT = 120
_OVERHEAD = 400


def _compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _pointer(path):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in path)


def _plain(offset):
    return re.sub(r"#[0-9a-f]{8}\Z", "", offset)


def _resolve(document, pointer):
    for token in _plain(pointer)[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        document = document[int(key) if isinstance(document, list) else key]
    return document


def _position(document, pointer):
    position = []
    for token in _plain(pointer)[1:].split("/") if pointer else []:
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(document, list):
            position.append(int(key))
            document = document[int(key)]
        else:
            position.append(list(document).index(key))
            document = document[key]
    while position and not position[-1]:
        position.pop()
    return position


def _leaves(value, path=()):
    if isinstance(value, (dict, list)) and value:
        for key, child in value.items() if isinstance(value, dict) else enumerate(value):
            yield from _leaves(child, (*path, key))
    else:
        yield _pointer(path), value


def _part_leaves(part, source, start, path=()):
    """Leaves of one part, addressed in the source document."""
    if not (isinstance(part, (dict, list)) and part):
        assert part == source
        yield _pointer(path), part
        return
    skipped = start[0] if start else 0
    if isinstance(part, list):
        children = [(skipped + index, child) for index, child in enumerate(part)]
    else:
        children = list(part.items())
    for number, (key, child) in enumerate(children):
        yield from _part_leaves(child, source[key], start[1:] if start and not number else [], (*path, key))


def _random_value(rng, depth):
    if depth < 4 and rng.random() < 0.55 - depth * 0.08:
        count = rng.choice((0, 1, 2, 3, 6, 12 if depth < 2 else 3))
        if rng.random() < 0.5:
            return [_random_value(rng, depth + 1) for _ in range(count)]
        keys = rng.sample(["a", "b/c", "d~e", "~1", "", "é", "jobs", "0", "x.y", "id", "k", "m"], count)
        return {key: _random_value(rng, depth + 1) for key in keys}
    if rng.random() < 0.04:
        return "v" * rng.randint(500, 3000)
    return rng.choice((None, True, 7, "s" * rng.randint(0, 60), 'q"\n' * rng.randint(0, 10)))


def test_following_next_offset_delivers_every_value_in_order():
    rng = random.Random(20261224)
    followed = oversize = whole_again = 0
    for _ in range(500):
        document = [_random_value(rng, 1) for _ in range(rng.randint(1, 25))]
        if rng.random() < 0.6:
            document = {"jobs": document, "meta/x": _random_value(rng, 1), "tail": _random_value(rng, 1)}
        text = json.dumps(document)
        budget = rng.randint(450, 3000)
        expected = list(_leaves(document))
        seen: list[str] = []
        skipped: set[str] = set()
        offset = None
        owed: list[str] = []
        for _part in range(len(expected) + 5):
            try:
                answer = truncate_json(text, budget, 1, offset)
            except _JsonOffsetError as exc:
                pointer = re.search(r"value at (\S*) is", str(exc)).group(1)
                assert len(_compact(_resolve(document, pointer))) > budget - _OVERHEAD
                skipped.add(pointer)
                oversize += 1
                following = re.search(r"offset=(\S*) to skip", str(exc))
                if following is None:
                    break
                offset, owed = following.group(1), []
                continue
            except _JsonBudgetExceededError:
                assert offset is None and len(_compact(expected[0][1])) > budget - _OVERHEAD
                skipped.update(pointer for pointer, _ in expected)
                break
            assert len(answer) <= budget
            part = json.loads(answer)
            marker = None
            if answer != text and (offset or _MARK in answer):
                if isinstance(part, dict):
                    marker = part.pop(_MARK)
                else:
                    marker = part.pop()[_MARK]
            elif answer != text:
                assert part == document
            start = _position(document, offset or "")
            delivered = [pointer for pointer, _ in _part_leaves(part, document, start)]
            assert set(owed) <= set(delivered)
            whole_again += bool(owed)
            seen.extend(pointer for pointer in delivered if pointer not in set(seen))
            if marker is None or "next_offset" not in marker:
                break
            following = marker["next_offset"]
            assert _position(document, following) > start
            owed = []
            record = _resolve(document, following)
            if marker.get("last_partial") and len(_compact(record)) <= budget - _OVERHEAD:
                prefix = _plain(following)
                owed = [p for p, _ in expected if p == prefix or p.startswith(prefix + "/")]
            offset = following
            followed += 1
        else:
            pytest.fail(f"next_offset never ended for budget {budget}")
        remaining = [pointer for pointer, _ in expected if pointer not in skipped]
        assert [pointer for pointer in seen if pointer not in skipped] == remaining
    assert followed > 500 and oversize > 20 and whole_again > 100


def test_small_budgets_reach_the_end_while_the_note_grows_between_attempts():
    text = json.dumps({"data": {"a/b~c": _jobs(12)}, "version": 1})
    for max_tokens in range(60, 200):
        offset = None
        for _part in range(40):
            offset = json.loads(truncate_json(text, max_tokens, 4, offset)).get(_MARK, {}).get("next_offset")
            if offset is None:
                break
        assert offset is None


class _Response:
    def __init__(self, content: str, content_type: str, headers: dict | None = None, status: int = 200):
        self.content = content.encode()
        self.text = content
        self.status_code = status
        self.url = _URL
        self.headers = {"content-type": content_type, **(headers or {})}


class _Site:
    """Serves one body at a time and counts the requests that reach it."""

    def __init__(self, body, content_type="application/json", headers=None):
        self.answer = _Response(body if isinstance(body, str) else json.dumps(body), content_type, headers)
        self.requests = 0
        self.cache = ResponseCache()
        self.parts = PartStore()

    async def get(self, url, **_kwargs):
        self.requests += 1
        return self.answer

    async def request(self, method, url, **_kwargs):
        self.requests += 1
        return self.answer

    def add_cookie(self, *_args):
        pass

    async def read(self, max_tokens=100, **kwargs):
        with (
            patch("fetchaller.tools.fetch.wafer.AsyncSession", return_value=self),
            patch(
                "fetchaller.tools.fetch.check_host",
                new=AsyncMock(return_value=HostVerdict("api.example.com", False, [])),
            ),
        ):
            return await fetch_url(_URL, max_tokens=max_tokens, cache=self.cache, parts=self.parts, timeout=_TIMEOUT, **kwargs)


def _jobs(count, start=0):
    return [{"id": i, "title": f"Job {i}", "location": "Toronto"} for i in range(start, count)]


async def _json(site, **kwargs):
    result = await site.read(**kwargs)
    assert "error" not in result, result
    return json.loads(result["content"])


async def test_parts_come_from_one_request_and_the_last_part_is_still_marked():
    site = _Site({"data": {"a/b~c": _jobs(12)}, "version": 1})
    first = await _json(site, max_tokens=95)
    marker = first[_MARK]
    assert (marker["path"], marker["total"]) == ('data["a/b~c"]', 12)
    assert marker["last_partial"] is True
    assert re.fullmatch(rf"/data/a~1b~0c/{marker['included'] - 1}#[0-9a-f]{{8}}", marker["next_offset"])
    ids = [job["id"] for job in first["data"]["a/b~c"][:-1]]
    site.answer = _Response("{}", "application/json")
    while "next_offset" in marker:
        part = await _json(site, max_tokens=95, offset=marker["next_offset"])
        assert list(part) == ["data", "version", _MARK] or list(part) == ["data", _MARK]
        jobs = part["data"]["a/b~c"]
        previous, marker = marker, part[_MARK]
        assert marker["offset"] == int(_plain(previous["next_offset"]).rsplit("/", 1)[1])
        assert "document_changed" not in marker
        assert marker["total"] == 12
        ids += [job["id"] for job in (jobs[:-1] if marker.get("last_partial") else jobs)]
    assert ids == list(range(12))
    assert part["version"] == 1
    assert site.requests == 1


async def test_a_root_array_is_read_from_the_offset():
    site = _Site(_jobs(12))
    part = await _json(site, max_tokens=80, offset="/10")
    assert [job["id"] for job in part[:-1]] == [10, 11]
    assert (part[-1][_MARK]["offset"], part[-1][_MARK]["total"]) == (10, 12)
    assert "next_offset" not in part[-1][_MARK]


async def test_a_second_large_array_is_reached_after_the_first():
    site = _Site({"open": _jobs(8), "closed": _jobs(20, 8)})
    ids = []
    offset = None
    for _ in range(20):
        part = await _json(site, max_tokens=90, offset=offset)
        marker = part[_MARK]
        rows = part.get("open", []) + part.get("closed", [])
        ids += [row["id"] for row in (rows[:-1] if marker.get("last_partial") else rows)]
        offset = marker.get("next_offset")
        if offset is None:
            break
    assert ids == list(range(20))


async def test_a_record_larger_than_the_budget_is_read_inside():
    record = {f"field{i}": "x" * 100 for i in range(6)}
    site = _Site({"jobs": [record, {"id": 2}]})
    first = await _json(site, max_tokens=100)
    offset = first[_MARK]["next_offset"]
    assert offset.startswith("/jobs/0/field")
    second = await _json(site, max_tokens=100, offset=offset)
    assert _plain(offset).rsplit("/", 1)[1] == next(iter(second["jobs"][0]))


async def test_records_larger_than_the_budget_lose_nothing():
    """``last_partial`` was set on a record the next part only carries on, so dropping it lost the record."""
    site = _Site({"jobs": [{"id": i, "title": "t" * 300, "description": "d" * 300, "notes": "n" * 300} for i in range(12)]})
    ids, offset = [], None
    for _ in range(40):
        part = await _json(site, max_tokens=200, offset=offset)
        marker = part[_MARK]
        jobs = part["jobs"][:-1] if marker.get("last_partial") else part["jobs"]
        ids += [job["id"] for job in jobs if "id" in job]
        offset = marker.get("next_offset")
        if offset is None:
            break
    assert ids == list(range(12))


@pytest.mark.parametrize("first", [1, "x" * 5000])
async def test_a_key_too_long_to_point_at_does_not_fill_the_answer(first):
    """The next value's pointer was quoted uncut: an 8 MB key made an 8 MB error, whatever maxTokens said."""
    key = "k" * 20_000
    result = await _Site({"a": first, key: 1}).read(max_tokens=1000)
    assert len(result.get("error") or result["content"]) < 1000
    if first == 1:
        part = json.loads(result["content"])
        assert part["a"] == 1
        assert (part[_MARK]["included"], part[_MARK]["total"]) == (1, 2)
        assert "next_offset" not in part[_MARK]


async def test_numbers_keep_the_text_the_site_wrote():
    record = '{"price":1.10,"id":1234567890.12345678901234,"far":1e400,"count":1E5,"rate":2.5}'
    site = _Site('{"jobs":[' + ",".join([record] * 12) + "]}")
    first = await site.read(max_tokens=100)
    assert first["content"].startswith('{"jobs":[' + record)
    second = await site.read(max_tokens=100, offset=json.loads(first["content"])[_MARK]["next_offset"])
    assert second["content"].startswith('{"jobs":[' + record)


@pytest.mark.parametrize("other", [_Response(json.dumps({"jobs": []}), "application/json"), _Response("", "text/html", status=500)])
async def test_another_read_of_the_address_leaves_a_reader_its_copy(other):
    site = _Site({"jobs": _jobs(40)})
    first = await _json(site)
    site.answer = other
    await site.read()
    part = await _json(site, offset=first[_MARK]["next_offset"])
    assert "document_changed" not in part[_MARK]
    assert part["jobs"][0]["id"] == first[_MARK]["included"] - 1
    assert site.requests == 2


async def test_a_value_larger_than_the_budget_names_itself_and_what_follows():
    site = _Site({"jobs": [{"id": 1, "description": "x" * 2000, "title": "Last"}]})
    first = await _json(site, max_tokens=100)
    result = await site.read(offset=first[_MARK]["next_offset"])
    assert "/jobs/0/description is 2,002 characters" in result["error"]
    following = re.search(r"offset=(\S*) to skip", result["error"]).group(1)
    assert _plain(following) == "/jobs/0/title"
    rest = await _json(site, offset=following)
    assert "document_changed" not in rest[_MARK]
    assert rest["jobs"] == [{"title": "Last"}]
    assert site.requests == 1


async def test_an_answer_that_starts_with_a_value_too_large_is_kept_for_what_follows():
    site = _Site({"description": "x" * 2000, "title": "Last"})
    result = await site.read(max_tokens=100)
    rest = await _json(site, offset=re.search(r"offset=(\S*) to skip", result["error"]).group(1))
    assert rest["title"] == "Last"
    assert site.requests == 1


async def test_a_pointer_that_no_longer_exists_says_how_many_children_there_are():
    site = _Site({"jobs": _jobs(3)})
    result = await site.read(offset="/jobs/7")
    assert "/jobs has 3 children now" in result["error"]


async def test_a_read_without_offset_asks_the_site_again():
    site = _Site({"jobs": _jobs(40)})
    await _json(site)
    site.answer = _Response(json.dumps({"jobs": _jobs(50)}), "application/json")
    assert (await _json(site))[_MARK]["total"] == 50
    assert (await _json(site, offset="/jobs/45"))[_MARK]["total"] == 50
    assert site.requests == 2


@pytest.mark.parametrize(
    ("headers", "requests"),
    [
        ({"cache-control": "public, max-age=60", "vary": "Accept-Encoding"}, 1),
        ({"cache-control": "private, max-age=0"}, 1),
        ({"cache-control": "no-store"}, 2),
    ],
)
async def test_only_no_store_keeps_a_cut_answer_from_being_kept(headers, requests):
    site = _Site({"jobs": _jobs(40)}, headers=headers)
    first = await _json(site)
    await _json(site, offset=first[_MARK]["next_offset"])
    assert site.requests == requests


async def test_a_document_that_changed_between_parts_is_flagged():
    unkept = {"cache-control": "no-store"}
    site = _Site({"jobs": _jobs(40)}, headers=unkept)
    offset = (await _json(site))[_MARK]["next_offset"]
    assert "document_changed" not in (await _json(site, offset=offset))[_MARK]
    site.answer = _Response(json.dumps({"jobs": _jobs(41, 1)}), "application/json", unkept)
    assert (await _json(site, offset=offset))[_MARK]["document_changed"] is True
    assert "document_changed" not in (await _json(site, offset=_plain(offset)))[_MARK]
    site.answer = _Response(json.dumps({"jobs": _jobs(1)}), "application/json", unkept)
    assert "has changed" in (await site.read(offset=offset))["error"]
    assert (await _json(site, max_tokens=1000, offset="/jobs" + offset[-9:]))[_MARK]["document_changed"] is True


async def test_an_offset_without_a_check_reads_the_newest_copy(virtual_clock):
    store = PartStore()
    store.put("a", b"[1]")
    first = document_check(b"[1]")
    await asyncio.sleep(1)
    store.put("a", b"[2]")
    assert store.get("a", first) == b"[1]"
    assert store.get("a") == b"[2]"
    assert store.get("a", "00000000") is None


async def test_a_kept_copy_lasts_from_the_last_read(virtual_clock):
    store = PartStore()
    store.put("a", b"{}")
    for _ in range(3):
        await asyncio.sleep(299)
        assert store.get("a") == b"{}"
    await asyncio.sleep(301)
    assert store.get("a") is None


def test_the_total_limit_pushes_out_the_least_recently_read():
    store = PartStore(max_document=40, max_total=100)
    store.put("a", b"a" * 40)
    store.put("b", b"b" * 40)
    store.get("a")
    store.put("c", b"c" * 40)
    store.put("big", b"d" * 41)
    assert [store.get(key) is not None for key in ("a", "b", "c", "big")] == [True, False, True, False]


@pytest.mark.parametrize(("ttl", "requests"), [(300, 1), (0, 2)])
async def test_the_server_keeps_parts_unless_caching_is_off(tmp_path, monkeypatch, ttl, requests):
    site = _Site({"jobs": _jobs(40)})
    monkeypatch.setattr("fetchaller.config._wafer_cache_dir", None)
    config = Config(cache_default_ttl=ttl, wafer_cache_dir=str(tmp_path))
    with (
        patch("fetchaller.tools.fetch.wafer.AsyncSession", return_value=site),
        patch(
            "fetchaller.tools.fetch.check_host",
            new=AsyncMock(return_value=HostVerdict("api.example.com", False, [])),
        ),
    ):
        async with Client(create_server(config, browser_solver=False)) as client:
            arguments = {"url": _URL, "maxTokens": 100, "timeout": _TIMEOUT}
            first = await client.call_tool("fetch", arguments)
            text = first.content[0].text
            offset = json.loads(text[text.index("{") : text.rindex("}") + 1])[_MARK]["next_offset"]
            await client.call_tool("fetch", {**arguments, "offset": offset})
    assert site.requests == requests


@pytest.mark.parametrize("request_args", [{"method": "POST", "body": "{}"}, {"headers": {"x-key": "1"}}, {"raw": True}])
async def test_a_post_raw_or_custom_headers_request_is_sent_for_each_part(request_args):
    site = _Site({"jobs": _jobs(40)})
    first = await _json(site, **request_args)
    part = await _json(site, offset=first[_MARK]["next_offset"], **request_args)
    assert part[_MARK]["offset"] == first[_MARK]["included"] - 1
    assert site.requests == 2


async def test_offset_on_an_answer_that_is_not_json_is_an_error():
    site = _Site("<html><body><p>Hello there</p></body></html>", "text/html")
    result = await site.read(offset="/jobs/1")
    assert "JSON answer only" in result["error"] and "text/html" in result["error"]
    assert "content" not in result


def test_the_tool_boundary_takes_only_a_pointer():
    assert _validate_tool_arguments("fetch", {"url": _URL, "offset": "/jobs/111"}) is None
    assert _validate_tool_arguments("fetch", {"url": _URL, "offset": "/" + "a" * 8191}) is None
    for offset in ("jobs/1", 3, "/" + "a" * 8192):
        assert "offset" in _validate_tool_arguments("fetch", {"url": _URL, "offset": offset})


async def test_a_blank_offset_is_no_offset(tmp_path, monkeypatch):
    """Clients send every form field, also the empty ones."""
    site = _Site({"jobs": _jobs(3)})
    monkeypatch.setattr("fetchaller.config._wafer_cache_dir", None)
    with (
        patch("fetchaller.tools.fetch.wafer.AsyncSession", return_value=site),
        patch(
            "fetchaller.tools.fetch.check_host",
            new=AsyncMock(return_value=HostVerdict("api.example.com", False, [])),
        ),
    ):
        async with Client(create_server(Config(wafer_cache_dir=str(tmp_path)), browser_solver=False)) as client:
            answer = await client.call_tool("fetch", {"url": _URL, "offset": "", "timeout": _TIMEOUT})
    assert not answer.is_error
    assert '"Job 2"' in answer.content[0].text
