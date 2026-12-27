"""ChatGPT links: a shared conversation, a single answer, a research report, a picture, a canvas or a scheduled task.

The pages draw all of these in the browser, so their HTML reads as page furniture. ``read_chatgpt_link`` asks the
site's own JSON for what the page would draw, with no login, and answers ``{"shared"}`` or ``{"error"}``.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import wafer

from ..config import get_wafer_cache_dir
from .chatgpt_answer import AnswerReader, words_of
from .chatgpt_codex import shared_chat_address, shared_chat_messages
from .shared_chat import (
    USER,
    Shared,
    Turn,
    counted,
    fenced,
    labelled,
    linked,
    no_answer,
    one_line,
    period,
    titled,
    trimmed,
)

_ORIGIN = "https://chatgpt.com"
_API = f"{_ORIGIN}/backend-anon"
_HOSTS = frozenset({"chatgpt.com", "www.chatgpt.com", "chat.openai.com"})
_MAX_RESPONSE_SIZE = 40 * 1024 * 1024

_CONVERSATION_PATH = re.compile(r"/share/(e/)?([\w-]{8,64})(?:/continue)?/?", re.ASCII)
_POST_PATH = re.compile(r"/s/(\w{8,64})/?", re.ASCII)
_CANVAS_PATH = re.compile(r"/canvas/shared/(\w{8,64})/?", re.ASCII)
_PRIVATE_PATH = re.compile(r"/(?:g/[\w-]{1,200}/)?c/[\w-]{8,64}/?", re.ASCII)

_SKIPPED = re.compile(
    r"""::\s*SKIP_COMPLETION\s*::|[`\s]*+(?:json\s*+)?(?:\{\s*+"type"\s*+:\s*+)?"?skip_notification"?\s*+\}?[`\s]*+"""
)

_PICTURE_NOTE = "Fetch a picture's link for its download address, which works for a few minutes."
_CANVAS_NOTE = "[Canvas, not part of the shared link]"
_CANVAS_TOOL = "canmore."
_CODE_TOOL = "python"
_CODE_RESULTS = ("execution_output", "system_error", "error")
_NAMELESS = ("", "Conversation")
_SHARED = "ChatGPT conversation, shared by link"
_FOR_MEMBERS = "Links with /share/e/ open only for members of a workspace."
_AFTER_LOGIN = "Codex cloud tasks (/s/cd_...) do not open without a login."
_CHATGPT = "ChatGPT"


@dataclass(frozen=True)
class _Link:
    kind: str
    share_id: str
    api: str
    limit: str = ""


@dataclass
class _Turn(Turn):
    messages: list[tuple[str, dict]] = field(default_factory=list)


def _path_of(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    return parts.path if (parts.hostname or "").lower() in _HOSTS else None


def _link(url: str) -> _Link | None:
    path = _path_of(url)
    if path is None:
        return None
    if match := _CONVERSATION_PATH.fullmatch(path):
        return _Link("conversation", match[2], f"{_API}/share/{match[2]}", _FOR_MEMBERS if match[1] else "")
    if match := _POST_PATH.fullmatch(path):
        share_id = match[1]
        if share_id.startswith("cx_"):
            return _Link("chat", share_id, shared_chat_address(share_id))
        if share_id.startswith(("task_", "shareauto_")):
            return _Link("task", share_id, f"{_API}/share/post/{share_id}/automation")
        return _Link("post", share_id, f"{_API}/share/post/{share_id}", _AFTER_LOGIN if share_id.startswith("cd_") else "")
    if match := _CANVAS_PATH.fullmatch(path):
        return _Link("canvas", match[1], f"{_API}/public/textdoc/shared/{match[1]}")
    return None


def is_chatgpt_link(url: str) -> bool:
    """Whether ``url`` is a ChatGPT share link, or the private address of a conversation."""
    return _link(url) is not None or bool(_PRIVATE_PATH.fullmatch(_path_of(url) or ""))


async def read_chatgpt_link(url: str, *, timeout: float, browser_solver=None) -> dict:
    link = _link(url)
    if link is None:
        return {"error": (
            "This is the private address of a ChatGPT conversation, which only its owner can open. "
            "In ChatGPT, use Share and then fetch the link it gives (chatgpt.com/share/...)."
        )}
    budget = timedelta(seconds=timeout)
    headers = {
        "Accept": "application/json",
        "Referer": f"{_ORIGIN}{urlsplit(url).path}",
        "OAI-Device-Id": str(uuid.uuid4()),
    }
    try:
        async with wafer.AsyncSession(
            browser_solver=browser_solver,
            timeout=budget,
            attempt_timeout=budget,
            cache_dir=get_wafer_cache_dir(),
            max_response_size=_MAX_RESPONSE_SIZE,
        ) as session:
            response = await session.get(link.api, headers=headers, timeout=budget)
    except wafer.WaferError as exc:
        return {"error": no_answer(exc, _CHATGPT, timeout)}
    if response.status_code != 200:
        return {"error": _refusal(link, response)}
    try:
        shared = _RENDERERS[link.kind](response.json(), link)
    except (ValueError, LookupError, TypeError, AttributeError):
        return {"error": "ChatGPT's answer for this shared link could not be read: its format has changed."}
    if not shared:
        return {"error": "ChatGPT shows no messages at this shared link."}
    return {"shared": shared}


def _refusal(link: _Link, response) -> str:
    try:
        detail = response.json()["detail"]
    except (ValueError, KeyError, TypeError):
        detail = ""
    if isinstance(detail, dict):
        detail = detail.get("message") or detail.get("code")
    reason = one_line(detail)[:200].rstrip(".")
    said = f"HTTP {response.status_code}" + (f", {reason}" if reason else "")
    if link.limit:
        return f"ChatGPT did not hand over this link ({said}). {link.limit}"
    if response.status_code == 404:
        return (
            "ChatGPT has nothing at this link: it was deleted, its sharing was turned off, or the address is "
            f"incomplete ({said})."
        )
    return f"ChatGPT did not hand over this shared link ({said})."


def _day(seconds: object) -> str:
    try:
        return datetime.fromtimestamp(seconds, UTC).date().isoformat() if isinstance(seconds, int | float) else ""
    except (ValueError, OverflowError, OSError):
        return ""


def _render_conversation(data: dict, link: _Link) -> Shared | None:
    reader = AnswerReader()
    messages = [node["message"] for node in data["linear_conversation"] if node.get("message")]
    turns = _turns(messages, link.share_id, reader)
    if not turns:
        return None
    facts = [_SHARED, counted(len(turns), "message"), period(turns, _day(data.get("create_time"))), _models(turns)]
    written = labelled(turns)
    note = _PICTURE_NOTE if any(f"({_API}/share/{link.share_id}/file/" in message for message in written) else ""
    return Shared(titled(one_line(data.get("title")) or "ChatGPT conversation", facts, note), written, reader.sources.lines)


def _render_chat(data: dict, link: _Link) -> Shared | None:
    messages = [
        _Turn(USER if asked else _CHATGPT, blocks=[block for block in blocks if block.strip()])
        for asked, blocks in shared_chat_messages(data, link.share_id)
    ]
    turns = [turn for turn in messages if turn.blocks]
    if not turns:
        return None
    left_out = data.get("omittedFileChangeCount")
    lost = f"{counted(left_out, 'file change')} left out because the chat was too large" if left_out else ""
    facts = [_SHARED, counted(len(turns), "message"), lost]
    return Shared(titled(one_line(data.get("title")) or "ChatGPT conversation", facts), labelled(turns))


def _render_task(data: dict, _link: _Link) -> Shared:
    task, day = data["automation"], _day(data["post"].get("posted_at"))
    model = (task.get("model_selection") or {}).get("model_slug")
    facts = [
        "ChatGPT scheduled task, shared by link" + (f" on {day}" if day else ""),
        f"runs on {model}" if model else "",
    ]
    lines = (task.get("schedule") or "").splitlines()
    times = "\n".join(line for line in lines if not line.startswith(("BEGIN:", "END:")))
    known = ", ".join(filter(None, [(task.get("timing_mode") or "").replace("_", " "), task.get("source_timezone")]))
    schedule = f"Schedule{f' ({known})' if known else ''}:\n\n{fenced(times)}" if times or known else ""
    instructions = f"Instructions:\n\n{task['prompt'].strip()}"
    return Shared(titled(one_line(task.get("title")) or "ChatGPT scheduled task", facts, schedule, instructions))


def _render_post(data: dict, _link: _Link) -> Shared | None:
    post = data["post"]
    pictures, messages, kinds = [], [], set()
    for attachment in post["attachments"]:
        kinds.add(attachment["kind"])
        if attachment["kind"] == "media_generation" and attachment.get("url"):
            pictures.append(linked(attachment.get("title") or post.get("text") or "image", attachment["url"], "!"))
        else:
            messages += attachment.get("messages") or []
    reader = AnswerReader()
    turns = _turns(messages, "", reader)
    if not (turns or pictures):
        return None
    roles = {turn.role for turn in turns}
    if not turns:
        what = "Picture made with ChatGPT"
    elif _CHATGPT not in roles:
        what = "Message to ChatGPT"
    else:
        what = "ChatGPT research report" if "deep_research" in kinds else "ChatGPT answer"
    day, name = _day(post.get("posted_at")), one_line(post.get("text"))
    facts = [
        f"{what}, shared by link" + (f" on {day}" if day else ""),
        _models(turns),
        "the question is not part of this link" if roles == {_CHATGPT} else "",
    ]
    heading = what if name in _NAMELESS else name
    if len(turns) == 1 and roles == {_CHATGPT}:
        return Shared(titled(heading, facts, *pictures, *turns[0].blocks))
    return Shared(titled(heading, facts, *pictures), labelled(turns), reader.sources.lines)


def _render_canvas(data: dict, _link: _Link) -> Shared:
    canvas = data["shared_textdoc"]
    kind, _, language = canvas["textdoc_type"].partition("/")
    created = str(canvas.get("created_at") or "")[:10]
    facts = ["ChatGPT canvas, shared by link", language, f"created {created}" if created else ""]
    content = canvas["content"]
    body = fenced(content, language) if kind == "code" else content.strip()
    return Shared(titled(one_line(canvas.get("name")) or "ChatGPT canvas", facts, body))


_RENDERERS: dict[str, Callable[[dict, _Link], Shared | None]] = {
    "conversation": _render_conversation, "chat": _render_chat, "post": _render_post, "task": _render_task,
    "canvas": _render_canvas,
}


def _models(turns: list[_Turn]) -> str:
    models = list(dict.fromkeys(turn.model for turn in turns if turn.model))
    return f"answered by {', '.join(models)}" if models else ""


def _turns(messages: list[dict], share_id: str, reader: AnswerReader) -> list[_Turn]:
    """What the page shows, as one turn per question and one per answer. ChatGPT's notes on its progress stand in for
    an answer that never came, and are left out otherwise, as the page does."""
    turns: list[_Turn] = []
    answer: _Turn | None = None
    for message in messages:
        kind = _kind(message)
        if message["author"]["role"] == "user":
            answer = None
            if kind:
                turns.append(_Turn(USER, messages=[(kind, message)]))
        elif kind:
            if answer is None:
                answer = _Turn(_CHATGPT)
                turns.append(answer)
            answer.messages.append((kind, message))
    for turn in turns:
        if turn.role == USER:
            turn.blocks = _question(turn.messages[0][1])
        else:
            final = [(kind, message) for kind, message in turn.messages if not _is_progress(kind, message)]
            if any(kind in ("words", "picture") for kind, _ in final):
                turn.messages = final
            turn.model = next(filter(None, (_model(message) for _, message in turn.messages)), "")
            turn.blocks = _answer(turn.messages, share_id, reader)
        turn.day = _day(turn.messages[0][1].get("create_time"))
    return [turn for turn in turns if turn.blocks]


def _model(message: dict) -> str:
    meta = message.get("metadata") or {}
    return "voice" if meta.get("voice_mode_message") else meta.get("model_slug") or ""


def _kind(message: dict) -> str:
    """What the page makes of a message: words, a picture, code, its output or a canvas. Nothing for what it hides,
    except for code and its output, which it hides together."""
    content = message["content"]
    role, held = message["author"]["role"], content["content_type"]
    tool = (message["author"].get("name") if role == "tool" else message.get("recipient")) or "all"
    if tool.startswith(_CODE_TOOL):
        if role == "tool" and held in _CODE_RESULTS:
            return "output"
        if role == "assistant" and held == "code":
            return "code"
    if _is_hidden(message):
        return ""
    if role == "tool":
        if tool.startswith(_CANVAS_TOOL):
            return "canvas"
        return "picture" if any(map(_is_made, _picture_parts(content))) else ""
    if role == "assistant" and tool != "all":
        return ""
    if role not in ("user", "assistant") or held not in ("text", "multimodal_text"):
        return ""
    text = words_of(message).strip()
    shown = role == "user" or (text and not _SKIPPED.fullmatch(text)) or _picture_parts(content)
    return "words" if shown else ""


def _is_hidden(message: dict) -> bool:
    meta = message.get("metadata") or {}
    return bool(
        meta.get("is_visually_hidden_from_conversation")
        or meta.get("is_visually_hidden_reasoning_group")
        or message.get("channel") == "analysis"
        or (message["author"]["role"] == "assistant" and "post_response_feedback" in meta)
    )


def _is_progress(kind: str, message: dict) -> bool:
    """Whether ChatGPT sent this on the way to its answer, for the page to fold away. Pictures, canvases and the code
    that it runs for the user to see are not."""
    tool = f"{message.get('recipient')} {message['author'].get('name')}"
    return message.get("channel") == "commentary" and kind not in ("picture", "canvas") and "user_visible" not in tool


def _picture_parts(content: dict) -> list[dict]:
    return [part for part in content.get("parts") or []
            if isinstance(part, dict) and part.get("content_type") == "image_asset_pointer" and part.get("asset_pointer")]


def _file_id(part: dict) -> str:
    return urlsplit(part["asset_pointer"]).netloc


def _is_made(part: dict) -> bool:
    meta = part.get("metadata") or {}
    return bool(meta.get("generation") or meta.get("dalle"))


def _answer(messages: list[tuple[str, dict]], share_id: str, reader: AnswerReader) -> list[str]:
    blocks: list[str] = []
    calls: list[str] = []
    for kind, message in messages:
        content, meta = message["content"], message.get("metadata") or {}
        if kind == "code":
            calls.append("" if _is_hidden(message) else _unix_lines(content.get("text") or ""))
        elif kind == "output":
            result = meta.get("aggregate_result") or {}
            ran = _unix_lines(result.get("code") or "")
            answered = calls.index(ran) if ran and ran in calls else len(calls) - 1
            blocks += map(_code_run, filter(None, calls[:max(answered, 0)]))
            call = calls[answered] if calls else ran
            del calls[:answered + 1]
            if call and not _is_hidden(message):
                drawn = sum((item or {}).get("message_type") == "image" for item in result.get("messages") or [])
                blocks.append(_code_run(ran or call, _printed(content), drawn))
        else:
            blocks += map(_code_run, filter(None, calls))
            calls.clear()
            if kind == "words":
                blocks += reader.read(message)
            if kind != "canvas":
                blocks += _made_pictures(content, meta.get("image_gen_title"), share_id)
            elif _CANVAS_NOTE not in blocks:
                blocks.append(_CANVAS_NOTE)
    return [*blocks, *map(_code_run, filter(None, calls))]


def _question(message: dict) -> list[str]:
    content, meta = message["content"], message.get("metadata") or {}
    files = [file for file in meta.get("attachments") or [] if file.get("name") not in (None, "", file.get("id"))]
    named = {file.get("id") for file in files}
    unnamed = sum(_file_id(part) not in named for part in _picture_parts(content))
    pictures = counted(unnamed, "image") if unnamed else ""
    attached = ", ".join(filter(None, [*(one_line(file.get("name")) for file in files), pictures]))
    passage = meta.get("targeted_reply")
    quoted = [f"> {line}".rstrip() for line in passage.strip().split("\n")] if isinstance(passage, str) else []
    blocks = [
        f"[Attached, not part of the shared link: {attached}]" if attached else "",
        "\n".join(quoted),
        trimmed(words_of(message)),
    ]
    return [block for block in blocks if block.strip()]


def _unix_lines(text: str) -> str:
    return text.replace("\r\n", "\n").strip("\n")


def _printed(content: dict) -> str:
    said = content.get("text") or content.get("traceback") or content.get("value") or content.get("name") or ""
    return said if isinstance(said, str) else "".join(said)


def _code_run(code: str, output: str | None = None, pictures: int = 0) -> str:
    said = [f"Ran this code:\n\n{fenced(code, 'python')}"] if code.strip() else []
    if output is None:
        said.append("Its output is not part of the shared link.")
    elif output.strip():
        said.append(f"Output:\n\n{fenced(output)}")
    elif not pictures:
        said.append("It printed nothing.")
    if pictures:
        said.append(f"It drew {counted(pictures, 'picture')}.")
    return "\n\n".join(said)


def _made_pictures(content: dict, title: object, share_id: str) -> list[str]:
    named = f"Picture made by ChatGPT: {one_line(title) or 'untitled'}"
    files = map(_file_id, _picture_parts(content))
    return [linked(named, f"{_API}/share/{share_id}/file/{file_id}") if share_id else f"[{named}]" for file_id in files]
