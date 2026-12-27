"""Tests for ChatGPT share links (content/chatgpt.py and its chatgpt_answer.py, chatgpt_layout.py, chatgpt_codex.py).

The answers are ChatGPT's own, recorded 2026-12-26 from links their authors posted publicly (``fixtures/chatgpt/``).
They are cut: fields the reader does not use and some messages of the longer conversations are left out, and nothing
kept is edited. ``layout_checklist.txt`` is a passage of an answer as ChatGPT wrote it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from fetchaller.cache.response_cache import ResponseCache
from fetchaller.content.chatgpt_layout import LayoutReader
from fetchaller.tools.fetch import fetch_url
from tests.test_fetch_integration import _PATCH_SSRF, MockWaferSession, _patch_wafer, _status_only, answering

FIXTURES = Path(__file__).parent / "fixtures" / "chatgpt"
CODE_RUNS = "https://chatgpt.com/share/673d7b92-0b4c-8006-a442-c5e6c2713d9c"
PICTURES = "https://chatgpt.com/share/6aebf030-9d38-83e8-a103-350988390590"
SHORTENED = "https://t.co/abc123"


async def _fetch(url, *recordings, redirects=()):
    session = MockWaferSession(answering(*(f"chatgpt/{name}" for name in recordings)))
    for source, target in redirects:
        session.responses[source] = _status_only(301, source, headers={"location": target})
    with _PATCH_SSRF, _patch_wafer(session):
        return await fetch_url(url), session


def _in_order(text, *passages):
    at = -1
    for passage in passages:
        assert passage in text[at + 1:], passage
        at = text.index(passage, at + 1)


@pytest.mark.parametrize(
    "url", [CODE_RUNS, CODE_RUNS.replace("chatgpt.com", "chat.openai.com") + "?ogimg=plain", SHORTENED]
)
async def test_a_shared_conversation_reads_as_its_messages_with_the_code_that_ran(url):
    result, _ = await _fetch(url, "conversation_code_runs", redirects=[(SHORTENED, CODE_RUNS)])

    _in_order(
        result["content"],
        "# Convert JSON to GeoJSON",
        "**[1] User**",
        "places.json",
        "this is newline-delimited JSON. Read the first two lines",
        "**[2] ChatGPT**",
        "import geojson",
        "ModuleNotFoundError: No module named 'geojson'",
        "# Convert to GeoJSON manually",
        "'/mnt/data/places.geojson'",
        "The GeoJSON file has been created successfully.",
    )


async def test_only_what_the_author_saw_is_part_of_the_conversation():
    result, _ = await _fetch(
        "https://chatgpt.com/share/6acad42a-2868-83e8-9a16-736f9def2b45", "conversation_scheduled_task"
    )
    text = result["content"]

    _in_order(text, "**[1] User**", "git pull once an hour", "**[2] ChatGPT**", "Done. I cloned", "**[3] ChatGPT**")
    assert text.endswith("I’ve disabled the watcher because the stable-release condition has been satisfied.")
    progress_note, hidden_prompt, added_for_the_visitor = (
        "I’ll clone the repository, check how it records", "Reuse the existing git checkout", "If you want, I can",
    )
    assert not [said for said in (progress_note, hidden_prompt, added_for_the_visitor) if said in text]


async def test_spoken_messages_are_part_of_the_conversation():
    result, _ = await _fetch(
        "https://chatgpt.com/share/6a4eaea4-8fb4-83eb-afac-802bca51d1a9", "conversation_spoken"
    )

    _in_order(
        result["content"],
        "answered by voice",
        "**[1] User**\n\nHi\n",
        "**[2] ChatGPT**\n\nHej! Hvad tænker du på lige nu?\n",
        "**[3] User**",
        "**[4] ChatGPT**",
    )


async def test_product_cards_pictures_and_videos_in_an_answer_read_as_text():
    result, _ = await _fetch(
        "https://chatgpt.com/share/681b7a31-0dbc-8004-9772-424318075d2a", "conversation_products"
    )

    _in_order(
        result["content"],
        "[Attached, not part of the shared link: 1 image]\n\nIs this oil good",
        "/seasoning-a-carbon-steel-pan.jpg)\n\nUpon reevaluation, **refined avocado oil**",
        "unpredictable results [^1].",
        "### BetterBody Foods Refined Avocado Oil\n#### Budget-Friendly\n*£10.90*\n",
        '\n[How to Create "Groups" with SMART Life App](https://m.youtube.com/watch?v=jsfhLq4jUNQ)\n',
    )


async def test_markers_become_sources_links_and_pictures():
    result, _ = await _fetch("https://chatgpt.com/s/t_6ae62084ab4081918e5fa21a4ec916a2", "answer_with_sources")
    text = result["content"]

    _in_order(
        text,
        "almost certainly the **Casio DB-1000**, introduced",
        "](https://www.digital-watch.com/images/watchlibrary24/db10001.jpg)",
        "position on the screen. [^1][^2]",
        "- [Casio's official corporate history](https://world.casio.com/corporate/history1/chapter02/)",
        "[^1]: Casio DB-1000: https://www.liquidcrystal.co.nz/watches/casio-db-1000/\n",
        "[^2]: ",
    )
    assert "<" not in text


async def test_each_picture_is_there_once_with_its_link():
    result, _ = await _fetch(PICTURES, "conversation_pictures")

    files = f"({PICTURES.replace('/share/', '/backend-anon/share/')}/file/file_"
    assert result["content"].count(files) == 2
    _in_order(
        result["content"],
        f"[Picture made by ChatGPT: Syrup-Glazed Blueberry Skull Pancake]{files}00000000db4481f5a65bc5a1bcf0c16e)",
        "**[3] User**",
        f"[Picture made by ChatGPT: Maple Skull Pancake Cookie Feast]{files}00000000331481f8bbee9e7f2c3c752d)",
    )


async def test_a_conversation_over_max_tokens_is_read_on_from_the_next_whole_message():
    messages = re.compile(r"^---\n\n\*\*\[.*?(?=\n\n---\n\n|\Z)", re.MULTILINE | re.DOTALL)
    session = MockWaferSession(answering("chatgpt/conversation_pictures"))
    cache = ResponseCache()
    with _PATCH_SSRF, _patch_wafer(session):
        whole = (await fetch_url(PICTURES, cache=cache))["content"]
        first = (await fetch_url(PICTURES, max_tokens=250, cache=cache))["content"]
        rest = (await fetch_url(re.search(r"Next page: (\S+)", first)[1], max_tokens=250, cache=cache))["content"]

    assert messages.findall(first) + messages.findall(rest) == messages.findall(whole)
    assert "Next page" not in rest
    assert len(session.calls) == 1


async def test_a_layout_that_only_arranges_text_becomes_lines():
    result, _ = await _fetch("https://chatgpt.com/s/t_6b07348b28bc8191b4976683ac485ff7", "answer_with_layout")

    assert "\n\n**Model A: Historical**\nPre-1900 only\n- 13B parameters\n" in result["content"]
    assert "<" not in result["content"]


def test_a_layout_that_computes_or_takes_input_stays_as_written():
    checklist = (FIXTURES / "layout_checklist.txt").read_text()
    assert LayoutReader().plain(checklist) == checklist


async def test_a_chat_from_codex_gives_its_answer_and_then_the_files_it_changed():
    result, _ = await _fetch("https://chatgpt.com/s/cx_6aeab8561cfc8191b26133e89f99ac11", "codex_chat")
    text = result["content"]

    _in_order(
        text,
        "**[1] User**\n\n輸出成md檔放在相同的google drive",
        "**[2] ChatGPT**\n\n已將 [資料來源與分析樣本.md](https://drive.google.com/file/d/",
        "Changed outputs/income_108_112/資料來源與分析樣本.md:\n\n```diff\n+## 資料來源與分析樣本\n",
    )
    progress_note = "我會將這份資料說明存成"
    assert progress_note not in text


async def test_a_scheduled_task_gives_its_schedule_and_its_instructions():
    result, _ = await _fetch("https://chatgpt.com/s/task_c2c1b07c8e8c8191bf702a389780d346", "task")

    _in_order(
        result["content"],
        "# 1951DEN Progress Report",
        "flexible schedule, Asia/Bangkok",
        "DTSTART;TZID=Asia/Bangkok:20261207T190000\nRRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
        "จัดทำรายงานปิดวัน 1951 D.E.N.",
    )


async def test_a_canvas_is_asked_for_with_the_device_number_it_needs():
    result, session = await _fetch("https://chatgpt.com/canvas/shared/6895f722f2708191ac4a6d16454312fe", "canvas")

    assert "```html\n<!doctype html>" in result["content"]
    assert result["content"].endswith("</html>\n```")
    assert session.request_headers[0]["OAI-Device-Id"]


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://chatgpt.com/share/00000000-0000-4000-8000-000000000000", "nothing at this link"),
        ("https://chatgpt.com/c/00000000-0000-4000-8000-000000000000", "only its owner can open"),
    ],
)
async def test_a_link_that_holds_no_conversation_says_why(url, reason):
    result, _ = await _fetch(url, "missing")

    assert reason in result["error"]
