"""A chat shared from Codex or the ChatGPT desktop app (``chatgpt.com/s/cx_...``).

Its JSON is a list of turns: what was written, the files that were changed and how, and pictures.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from itertools import groupby

from .shared_chat import fenced, linked, one_line, trimmed

_THREADS = "https://chatgpt.com/backend-api/wham/shared_threads"
_ASSET = re.compile(r"codex:shared-asset/([A-Za-z0-9][\w.-]{0,127})", re.ASCII)
_FILE = re.compile(r":codex-file-citation(\{[^{}\n]*\})")
_VIEW = re.compile(r"::codex-(?:inline|live)-vis(\{[^{}\n]*\})")
_GONE = re.compile(r"!?\[([^\[\]\n]*)\]\(codex:shared-image-unavailable\)")
_READ = frozenset({"agentMessage", "fileChange", "imageGeneration", "imageView", "reasoning"})
_SENT_BY_A_CHAT = "[Sent by ChatGPT from another chat]"
_OMISSIONS = "[codex-shared-snapshot-omissions-v1]: #"
_NAMED = re.compile(r'\b(path|title|file)="([^"]*)"')
_ORBIT = r"<source_orbit_id>[^<]*</source_orbit_id>\s*"
_HANDED_OVER = re.compile(
    rf"\s*<codex_delegation>\s*<source_thread_id>[^<]*</source_thread_id>\s*(?:{_ORBIT})?<input>\s*"
    rf"""(?:<codex_delegation_content version="1">\s*{_ORBIT}<task>)?([^<]*)(?:</task>\s*</codex_delegation_content>\s*)?"""
    r"</input>\s*</codex_delegation>"
)
_REPLY = re.compile(r"\A\s*<(send_user_message_question_reply)>(.*?)</\1>", re.DOTALL)


def shared_chat_address(share_id: str) -> str:
    return f"{_THREADS}/{share_id}"


def shared_chat_messages(data: dict, share_id: str) -> Iterator[tuple[bool, list[str]]]:
    """Each message that the page shows, as whether the user wrote it and its blocks."""
    for turn in data["turns"]:
        for asked, items in groupby(turn["items"], lambda item: item["type"] == "userMessage"):
            if asked:
                for item in items:
                    yield True, _question(item, share_id)
            else:
                yield False, _answer(list(items), share_id)


def _question(item: dict, share_id: str) -> list[str]:
    parts = item["content"]
    pictures = [_picture("Attached picture", part["url"], share_id) for part in parts if part["type"] == "image"]
    text = "\n\n".join(part["text"] for part in parts if part["type"] == "text")
    if handed_over := _HANDED_OVER.match(text):
        text = html.unescape(handed_over[1]).rstrip() + text[handed_over.end():]
    said = _written(_REPLY.sub(lambda reply: _reply(reply[0], reply[2]), text), share_id)
    return [_SENT_BY_A_CHAT if handed_over else "", "\n".join(pictures), said]


def _reply(written: str, held: str) -> str:
    """The user's answers to questions of ChatGPT's, each below its question."""
    try:
        replies = json.loads(held)
        replies = replies if isinstance(replies, list) else [replies]
        return "\n\n".join(f"> {one_line(reply['question'])}\n\n{reply['answer']}" for reply in replies)
    except (ValueError, LookupError, TypeError, RecursionError):
        return written


def _answer(items: list[dict], share_id: str) -> list[str]:
    """The answer, then the files changed for it and the pictures ChatGPT looked at. A note on the progress is left out,
    as the page folds it away, unless no answer comes after it or it draws something."""
    said = [(item["text"], item.get("phase") == "commentary") for item in items if item["type"] == "agentMessage"]
    last = max((at for at, (_, is_note) in enumerate(said) if not is_note), default=-1)
    blocks = [
        _written(text, share_id) for at, (text, is_note) in enumerate(said) if not is_note or at > last or _VIEW.search(text)
    ]
    for item in items:
        if item["type"] == "imageGeneration":
            blocks.append(_picture("Picture made by ChatGPT", item["result"], share_id))
        elif item["type"] == "fileChange":
            blocks += [_change(change) for change in item["changes"]]
    unknown = dict.fromkeys(item["type"] for item in items if item["type"] not in _READ)
    blocks += [f"[{kind}, drawn only on the page]" for kind in unknown]
    return [*blocks, _seen([item["url"] for item in items if item["type"] == "imageView"], "\n".join(blocks), share_id)]


def _seen(urls: list[str], shown: str, share_id: str) -> str:
    """The pictures ChatGPT looked at, but for those that ``shown`` links already."""
    names = dict.fromkeys(asset[1] for asset in map(_ASSET.fullmatch, urls) if asset)
    links = [f"[{name}]({_asset(name, share_id)})" for name in names if f"{_asset(name, share_id)})" not in shown]
    if missing := sum(not _ASSET.fullmatch(url) for url in urls):
        links.append(f"{missing} not part of the shared link")
    return f"Pictures ChatGPT looked at: {', '.join(links)}" if links else ""


def _change(change: dict) -> str:
    return f"Changed {one_line(change.get('path')) or 'a file'}:\n\n{fenced(change['diff'], 'diff')}"


def _written(text: str, share_id: str) -> str:
    text = _FILE.sub(lambda mark: f"[{_name(mark[1])}]", text.removeprefix(_OMISSIONS))
    text = _VIEW.sub(lambda mark: f"[{_name(mark[1])}, drawn only on the page]", text)
    text = _GONE.sub(lambda picture: f"[{picture[1] or 'Picture'}, not part of the shared link]", text)
    return trimmed(_ASSET.sub(lambda asset: _asset(asset[1], share_id), text))


def _name(attributes: str) -> str:
    given = dict(_NAMED.findall(attributes))
    return given.get("title") or given.get("path") or given.get("file") or "Interactive view"


def _asset(name: str, share_id: str) -> str:
    return f"{_THREADS}/{share_id}/assets/{name}"


def _picture(words: str, address: str, share_id: str) -> str:
    asset = _ASSET.fullmatch(address)
    return linked(words, _asset(asset[1], share_id)) if asset else f"[{words}, not part of the shared link]"
