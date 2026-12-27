"""Claude links: an artifact or a conversation that someone shared.

The pages draw both in the browser, so their HTML reads as an empty shell. ``read_claude_link`` asks for what the page
would draw, with no login, and answers ``{"shared"}``, ``{"source", "content_type"}`` for a raw artifact, or
``{"error"}``. A conversation and an artifact published from a chat have a JSON address each. A newer artifact is a small
site on a host of its own. One made from a type of Claude's holds Claude's app there and beside it what the author made:
the files of slides and designs. A document's text has a JSON address.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import quote, urlsplit

import wafer

from ..config import get_wafer_cache_dir
from ._isolated import IsolatedProcessingError, run_isolated
from .claude_types import design_text, document_text, slides_text
from .html import HtmlProcessingError, html_to_markdown
from .shared_chat import (
    USER,
    Shared,
    Sources,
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

_CLAUDE = "Claude"
_SHARED = "Claude artifact, shared by link"
_ORIGIN = "https://claude.ai"
_API = f"{_ORIGIN}/api"
_HOSTS = frozenset({"claude.ai", "www.claude.ai"})
_MAX_RESPONSE_SIZE = 40 * 1024 * 1024
_MAX_INDEX_SIZE = 2 * 1024 * 1024

_UUID = "[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_SHORT_ID = "[1-9A-HJ-NP-Za-km-z]{22}"
_PUBLISHED_PATH = re.compile(rf"/public/artifacts/({_UUID})(?:/embed)?/?")
_CHAT_PATH = re.compile(rf"/share/({_UUID})/?")
_ARTIFACT_PATH = re.compile(
    rf"/(?:(?:code/)?(?:artifact|frame)|docs|slides|motion|sheets)/(?:[^/]{{1,100}}-)?(?:{_UUID}|{_SHORT_ID})/?"
)
_PRIVATE_PATH = re.compile(rf"/chat/{_UUID}/?")

_FRAME_ID = re.compile(rf'\bdata-frame-uuid="({_UUID})"')
_FRAME_HOST = re.compile(r'\bdata-frame-uchost="([a-z0-9.-]{1,120}\.frame\.claudeusercontent\.com)"')
_FILE_HOST = ".frame.claudeusercontent.com"
_FILE_PATHS = ("/_f/", "/_blob/")
_NEWEST_VERSION = "/_f/current"
_AS_THE_VIEWER = {"X-Frame-CP": "go"}
_AS_THE_PAGE = {"sec-fetch-dest": "iframe", "sec-fetch-mode": "navigate", "sec-fetch-site": "cross-site"}
_VIEWER_PAGE = "data-frame-uchost="
_VIEWER_CODE = ("<!-- frame-runtime -->", "<!-- /frame-runtime -->")
_SCRIPT_BEGINS = re.compile(r"<script\b", re.IGNORECASE)
_SCRIPT_ENDS = re.compile("</script", re.IGNORECASE)
_SCRIPT_FILE = re.compile(r"""(?<![\w-])src\s*=\s*["']?([^"'\s>]+)""", re.IGNORECASE)
_ELSEWHERE = ("http:", "https:", "//")
_SUMMARY = re.compile(r'<meta name="claude:search" content="([^"]{1,2000})"')
_PAGE_FILES = frozenset({"index.html", "thumb.png"})
_APP_FILES = "artifact-type/"
_APP_GUIDE = "SKILL.md"
_MEDIA = ("audio/", "font/", "image/", "video/")
_FILES_NAMED = 40
_FILES_AT_ONCE = 6
_MOST_PARTS = 500

_HTML = "text/html"
_JSON = "application/json"
_KINDS = {
    _HTML: ("web page", "html"),
    "text/markdown": ("Markdown", ""),
    "application/vnd.ant.code": ("code", ""),
    "application/vnd.ant.mermaid": ("Mermaid diagram", "mermaid"),
    "application/vnd.ant.react": ("React component", "jsx"),
    "image/svg+xml": ("SVG picture", "svg"),
}
_CHAT_OPTIONS = "rendering_mode=messages&render_all_tools=true"
_FOLDED = frozenset({"redacted_thinking", "thinking", "token_budget", "tool_result", "tool_use"})
_STOPPED = {
    "max_tokens": "[Claude stopped here, at its length limit.]",
    "refusal": "[Claude stopped here and declined to go on.]",
    "user_canceled": "[The user stopped Claude here.]",
}
_PRIVATE_CHAT = (
    "This is the private address of a Claude conversation, which only its owner can open. "
    "In Claude, use Share and then fetch the link it gives (claude.ai/share/...)."
)
_PRIVATE_ARTIFACT = (
    "Claude shows this artifact only to people who are signed in and have access, or it was deleted (HTTP 401). "
    "Its owner can open it to anyone with the link, under Share. A sheet asks for a login even then."
)
_ONLY_AFTER_SIGNING_IN = (
    "Anyone with the link can open {name}, but Claude shows what is on it only after signing in, as it does for "
    "whiteboards and dashboards."
)
_TOO_LARGE = (
    "This artifact is too large to read at once: it has {count} parts, and at most 500 parts or 40 MB are read. "
    "Each opens at its own address, such as {example}"
)
_ONLY_THE_VIEWER = (
    "Claude answered with its viewer instead of this artifact's own page, so nothing of it could be read. Try again later."
)


class _RefusedError(Exception):
    """Claude's answer was not what was asked for. Its text is for the caller."""


@dataclass(frozen=True)
class _Artifact:
    title: str
    kind: str
    source: str
    address: str
    description: str = ""
    language: str = ""
    facts: list[str] = field(default_factory=list)
    files: str = ""
    parser: Callable | None = None
    parsed: tuple = ()


@dataclass(frozen=True)
class _Parted:
    """A type of artifact whose author's work is an index and a file for each part of it."""

    index: str
    folder: str
    part: re.Pattern
    parser: Callable


_PARTED = (
    _Parted("project/deck.json", "project/slides/", re.compile(r"project/slides/([^/]+)\.html"), slides_text),
    _Parted("project/canvas.json", "project/", re.compile(r"project/((?!ds/).+\.dc\.html)"), design_text),
)


def _path_of(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if host.endswith(_FILE_HOST) and parts.path.rstrip("/") == _NEWEST_VERSION:
        return f"/code/frame/{host.removesuffix(_FILE_HOST)}"
    return parts.path if host in _HOSTS else ""


def is_claude_link(url: str, *, raw: bool = False) -> bool:
    """Whether ``url`` is an artifact's or a conversation's. Only an artifact has a source to give as ``raw``."""
    path = _path_of(url)
    patterns = [_PUBLISHED_PATH, _ARTIFACT_PATH, *([] if raw else [_CHAT_PATH, _PRIVATE_PATH])]
    return any(pattern.fullmatch(path) for pattern in patterns)


def artifact_file_headers(url: str) -> dict[str, str]:
    """What opens a file of a newer artifact. Its host answers any other visit with Claude's viewer instead."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return {}
    is_file = (parts.hostname or "").endswith(_FILE_HOST) and parts.path.startswith(_FILE_PATHS)
    return dict(_AS_THE_PAGE) if is_file else {}


async def read_claude_link(url: str, *, raw: bool = False, timeout: float, browser_solver=None) -> dict:
    """What ``url`` holds. ``raw`` gives an artifact's source as it was written."""
    path = _path_of(url)
    if _PRIVATE_PATH.fullmatch(path):
        return {"error": _PRIVATE_CHAT}
    budget = timedelta(seconds=timeout)
    try:
        async with wafer.AsyncSession(
            browser_solver=browser_solver,
            timeout=budget,
            attempt_timeout=budget,
            cache_dir=get_wafer_cache_dir(),
            max_response_size=_MAX_RESPONSE_SIZE,
        ) as session:
            if chat := _CHAT_PATH.fullmatch(path):
                data = await _json(session, f"{_API}/chat_snapshots/{chat[1]}?{_CHAT_OPTIONS}", path)
            elif published := _PUBLISHED_PATH.fullmatch(path):
                artifact = await _published_artifact(session, published[1], path)
            else:
                artifact = await _newer_artifact(session, path)
        if chat:
            shared = _conversation(data)
            return {"shared": shared} if shared else {"error": "Claude shows no messages at this shared link."}
        if raw:
            return {"source": artifact.source, "content_type": {_HTML: "html", _JSON: "json"}.get(artifact.kind, "text")}
        return {"shared": Shared(await _as_text(artifact))}
    except _RefusedError as exc:
        return {"error": str(exc)}
    except wafer.WaferError as exc:
        return {"error": no_answer(exc, _CLAUDE, timeout)}
    except (HtmlProcessingError, IsolatedProcessingError) as exc:
        return {"error": f"This artifact's page could not be turned into text: {exc} raw=true gives its source."}
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return {"error": "Claude's answer for this link could not be read: its format has changed."}


async def _ask(session, url: str, **headers: str):
    response = await session.get(url, headers=headers)
    if response.status_code != 200:
        raise _RefusedError(_refusal(response, is_part=not url.startswith(_ORIGIN)))
    return response


async def _file(session, url: str) -> str:
    """A file that the host of a newer artifact serves."""
    text = (await _ask(session, url, **_AS_THE_PAGE)).text
    if _VIEWER_PAGE in text[:1000]:
        raise _RefusedError(_ONLY_THE_VIEWER)
    return text


async def _index(session, url: str) -> dict:
    text = await _file(session, url)
    if len(text) > _MAX_INDEX_SIZE:
        raise _RefusedError(f"This artifact's index of its parts is too large to read ({len(text):,} characters).")
    return json.loads(text)


async def _json(session, url: str, path: str, **headers: str) -> dict:
    return (await _ask(session, url, **{"Accept": "application/json", "Referer": f"{_ORIGIN}{path}"}, **headers)).json()


def _refusal(response, *, is_part: bool) -> str:
    if response.status_code == 401:
        return _PRIVATE_ARTIFACT
    try:
        reason = one_line(response.json()["error"]["message"])[:200].rstrip(".")
    except (ValueError, LookupError, TypeError):
        reason = ""
    said = f"HTTP {response.status_code}" + (f", {reason}" if reason else "")
    if is_part:
        return f"Claude did not hand over a part of this artifact ({said})."
    if response.status_code == 404:
        return f"Claude has nothing at this link: it was deleted or unpublished, or the address is incomplete ({said})."
    return f"Claude did not hand over this link ({said})."


async def _published_artifact(session, artifact_id: str, path: str) -> _Artifact:
    data = await _json(session, f"{_API}/published_artifacts/{artifact_id}", path)
    return _Artifact(
        title=one_line(data.get("title")),
        kind=data["type"],
        source=data["content"],
        address=f"{_ORIGIN}{path}",
        description=one_line(data.get("description")),
        language=one_line(data.get("language")),
    )


async def _newer_artifact(session, path: str) -> _Artifact:
    page = (await _ask(session, f"{_ORIGIN}{path}")).text
    frame, host = _FRAME_ID.search(page)[1], _FRAME_HOST.search(page)[1]
    shown = await _json(session, f"{_API}/frame/{frame}?signed_out_doc=1", path, **_AS_THE_VIEWER)
    title, address = one_line(shown.get("title")), f"https://{host}/_f/{shown['ver']}/"
    if shown.get("signedOutDoc"):
        copy = await _json(session, f"{_API}/frame/public/docs/{frame}", path, **_AS_THE_VIEWER)
        return _Artifact(title, _JSON, copy["document"], address, parser=document_text, parsed=(copy, address))
    files = shown.get("files")
    if files is None:
        listed = await _index(session, f"{address}_files.json")
        files = [{"path": name, **about} for name, about in listed["files"].items()]
    if any(file["path"].startswith(_APP_FILES) for file in files):
        return await _made_from_a_type(session, title, address, files)
    source = _without_viewer(await _file(session, address))
    description, summary = one_line(shown.get("description")), _SUMMARY.search(source)
    about = one_line(html.unescape(summary[1])) if summary else ""
    return _Artifact(
        title=title,
        kind=_HTML,
        source=source,
        address=address,
        description=about if about.startswith(description) else "\n\n".join(filter(None, [description, about])),
        facts=["the data it saves opens only after signing in to Claude"] if shown.get("dataSignInRequired") else [],
        files=_other_files(files, address),
    )


async def _made_from_a_type(session, title: str, address: str, files: list[dict]) -> _Artifact:
    """What its author made. The page, the guide and the description are the type's own."""
    own = {file["path"]: file for file in files if not file["path"].startswith(_APP_FILES) and file["path"] != _APP_GUIDE}
    for made in _PARTED:
        parts = {match[1]: path for path in own if (match := made.part.fullmatch(path))}
        if made.index in own and parts:
            index = await _index(session, f"{address}{made.index}")
            order = [name for name in index.get("order") or [] if isinstance(name, str) and name in parts]
            names = list(dict.fromkeys([*order, *parts]))
            sources = await _read_all(session, address, [own[parts[name]] for name in names])
            source = "\n\n".join(f"<!-- {parts[name]} -->\n{text}" for name, text in zip(names, sources, strict=True))
            parsed = (index, list(zip(names, sources, strict=True)), f"{address}{made.folder}")
            return _Artifact(title, _HTML, source, address, parser=made.parser, parsed=parsed)
    names = [f"- {one_line(path)}{_size(file.get('size'))}" for path, file in own.items() if path not in _PAGE_FILES]
    if not names:
        raise _RefusedError(_ONLY_AFTER_SIGNING_IN.format(name=f'"{title}"' if title else "this artifact"))
    listed = f"Its files are below. To fetch one, add its name to {address}\n\n{chr(10).join(names)}"
    return _Artifact(title, _JSON, json.dumps(list(own.values()), indent=1), address, files=listed)


async def _read_all(session, address: str, files: list[dict]) -> list[str]:
    turns, size = asyncio.Semaphore(_FILES_AT_ONCE), 0
    too_large = _TOO_LARGE.format(count=f"{len(files):,}", example=f"{address}{quote(files[0]['path'])}")
    if len(files) > _MOST_PARTS or sum(file.get("size") or 0 for file in files) > _MAX_RESPONSE_SIZE:
        raise _RefusedError(too_large)

    async def read(file: dict) -> str:
        nonlocal size
        if file.get("size") == 0:
            return ""
        async with turns:
            text = await _file(session, f"{address}{quote(file['path'])}")
        size += len(text)
        if size > _MAX_RESPONSE_SIZE:
            raise _RefusedError(too_large)
        return text

    try:
        async with asyncio.TaskGroup() as group:
            reads = [group.create_task(read(file)) for file in files]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from None
    return [each.result() for each in reads]


def _without_viewer(page: str) -> str:
    """``page`` as its author wrote it, without the code that Claude's viewer puts at its top."""
    before, _, rest = page.partition(_VIEWER_CODE[0])
    _, end, after = rest.partition(_VIEWER_CODE[1])
    return before + after if end else page


def _has_script(page: str) -> bool:
    """Whether a script of the page's own, in it or in a file beside it, can draw more than its text."""
    for script in _SCRIPT_BEGINS.split(page)[1:]:
        tag, _, rest = script.partition(">")
        if file := _SCRIPT_FILE.search(tag):
            if not file[1].lower().startswith(_ELSEWHERE):
                return True
        elif _SCRIPT_ENDS.split(rest, 1)[0].strip():
            return True
    return False


def _other_files(files: list[dict], address: str) -> str:
    others = [file for file in files if file["path"] not in _PAGE_FILES]
    readable = [file for file in others if not (file.get("contentType") or "").startswith(_MEDIA)]
    named = [one_line(file["path"]) + _size(file.get("size")) for file in readable[:_FILES_NAMED]]
    if left := len(readable) - len(named):
        named.append(counted(left, "more file"))
    if media := len(others) - len(readable):
        named.append(counted(media, "media file"))
    return f"Its other files: {', '.join(named)}. To fetch one, add its name to {address}" if named else ""


def _size(size: int | None) -> str:
    if not size:
        return ""
    return f" ({size / 1000:.0f} KB)" if size >= 1000 else f" ({size} bytes)"


async def _as_text(artifact: _Artifact) -> str:
    name, language = _KINDS.get(artifact.kind, (artifact.kind, ""))
    heading, note = artifact.title, ""
    if artifact.parser:
        about, body = await run_isolated(artifact.parser, *artifact.parsed)
        return titled(heading or "Claude artifact", [_SHARED, *about], body.removeprefix(f"# {heading}\n\n"))
    if artifact.files and artifact.kind == _JSON:
        return titled(heading or "Claude artifact", [_SHARED], artifact.files)
    if artifact.kind == _HTML:
        body, title = await html_to_markdown(artifact.source, url=artifact.address)
        if title and (not heading or heading.lower().endswith((".html", ".htm"))):
            heading = one_line(title)
        body = body.removeprefix(f"# {heading}\n\n")
        if _has_script(artifact.source):
            size = f"{len(artifact.source):,} characters"
            note = f"[Its script can draw more than this text. raw=true gives the page's source ({size}).]"
    elif artifact.kind == "text/markdown":
        body = artifact.source.strip()
    else:
        body = fenced(artifact.source, artifact.language or language)
    facts = [_SHARED, name, artifact.language, *artifact.facts]
    return titled(heading or "Claude artifact", facts, artifact.description, note, artifact.files, body)


def _conversation(data: dict) -> Shared | None:
    reader = _ChatReader()
    turns = [turn for turn in map(reader.turn, data["chat_messages"]) if turn.blocks]
    if not turns:
        return None
    facts = ["Claude conversation, shared by link", counted(len(turns), "message"), period(turns)]
    top = titled(one_line(data.get("snapshot_name")) or "Claude conversation", facts)
    return Shared(top, labelled(turns), reader.sources.lines)


class _ChatReader:
    """Reads the messages of one conversation in order. An artifact is named once, when it is made."""

    def __init__(self) -> None:
        self.sources = Sources()
        self._names: dict[str, str] = {}
        self._written: set[str] = set()
        self._steps: dict[str, Callable[[dict], str]] = {
            "artifacts": self._artifact, "create_file": self._file, "present_files": self._handed_over,
        }

    def turn(self, message: dict) -> Turn:
        is_question = message["sender"] == "human"
        blocks = [_attached(message)] if is_question else []
        unknown = {}
        for block in message["content"]:
            kind = block["type"]
            if kind == "text":
                blocks.append(self._cited(block))
            elif kind == "tool_use" and (step := self._steps.get(block.get("name"))):
                blocks.append(step(block.get("input") or {}))
            elif kind == "tool_use" and block.get("is_mcp_app"):
                blocks.append("[Interactive view, not part of the shared link]")
            elif kind == "tool_result" and block.get("name") == "Artifact":
                blocks.append(_newer_artifact_link(block.get("content") or []))
            elif kind not in _FOLDED:
                unknown[f"[{one_line(kind)}, drawn only on the page]"] = None
        blocks += [*unknown, _STOPPED.get(message.get("stop_reason"), ""), self.sources.listed()]
        return Turn(
            USER if is_question else _CLAUDE,
            [block for block in blocks if block.strip()],
            day=str(message.get("created_at") or "")[:10],
        )

    def _cited(self, block: dict) -> str:
        text, pieces, at = block["text"], [], 0
        cited: dict[int, list[dict]] = {}
        for citation in block.get("citations") or []:
            end = citation.get("end_index")
            is_place = isinstance(end, int) and 0 <= end <= len(text)
            cited.setdefault(end if is_place else len(text), []).append(citation)
        for end in sorted(cited):
            pieces += [text[at:end], self.sources.cite(cited[end])]
            at = end
        return trimmed("".join([*pieces, text[at:]]))

    def _artifact(self, given: dict) -> str:
        artifact_id = given.get("id")
        if title := one_line(given.get("title")):
            self._names[artifact_id] = title
        name = self._names.get(artifact_id) or one_line(artifact_id) or "untitled"
        if given.get("command") == "update":
            lines = [f"-{line}" for line in (given.get("old_str") or "").splitlines()]
            lines += [f"+{line}" for line in (given.get("new_str") or "").splitlines()]
            return f"Changed the artifact {name}:\n\n{fenced(chr(10).join(lines), 'diff')}"
        if not given.get("content"):
            return f"[Artifact, not part of the shared link: {name}]"
        language = given.get("language") or _KINDS.get(given.get("type"), ("", ""))[1]
        return f"Artifact {name}:\n\n{fenced(given['content'], language)}"

    def _file(self, given: dict) -> str:
        """A file that Claude wrote. The link holds the text of some, and of the others nothing but the name."""
        if not given.get("file_text"):
            return ""
        name = _file_name(given.get("path")) or "untitled"
        self._written.add(name)
        return f"File {name}:\n\n{fenced(given['file_text'])}"

    def _handed_over(self, given: dict) -> str:
        names = [name for path in given.get("filepaths") or [] if (name := _file_name(path)) and name not in self._written]
        return f"[Files made by Claude, not part of the shared link: {', '.join(names)}]" if names else ""


def _attached(message: dict) -> str:
    held = [counted(message[key], what) for key, what in (("file_count", "file"), ("image_count", "image")) if message.get(key)]
    return f"[Attached, not part of the shared link: {', '.join(held)}]" if held else ""


def _file_name(path: object) -> str:
    return one_line(path).rsplit("/", 1)[-1]


def _newer_artifact_link(content: list[dict]) -> str:
    for part in content:
        try:
            return linked("Artifact made by Claude", json.loads(part.get("text") or "")["url"])
        except (ValueError, LookupError, TypeError, RecursionError):
            continue
    return ""
