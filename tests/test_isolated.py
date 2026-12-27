"""Disposable parser-process boundary regression tests."""

from __future__ import annotations

import asyncio
import multiprocessing
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from fetchaller.config import Config
from fetchaller.content import _isolated, html, pdf
from fetchaller.content._isolated import (
    IsolatedProcessingError,
    run_isolated,
)
from fetchaller.content.html_preflight import inspect_html_preflight

# The time limit for a parse whose limit the test does not check. Each one spawns a real parser process,
# which on a loaded Mac spends seconds importing the parser stack before it parses anything.
_PARSER_BUDGET = 120


def _sleep_then_return(delay: float, value: str) -> str:
    time.sleep(delay)
    return value


def _identity(value: str) -> str:
    return value


async def _event_loop_ticks(stop: asyncio.Event) -> int:
    ticks = 0
    while not stop.is_set():
        ticks += 1
        await asyncio.sleep(0.005)
    return ticks


@pytest.mark.asyncio
async def test_timeout_does_not_block_loop_and_next_worker_recovers(monkeypatch) -> None:
    # One slot: the next worker can start only once the timed-out child is reaped.
    monkeypatch.setattr(_isolated, "_MAX_CONCURRENT_PROCESSES", 1)
    baseline = {child.pid for child in multiprocessing.active_children()}
    stop = asyncio.Event()
    ticker = asyncio.create_task(_event_loop_ticks(stop))
    try:
        with pytest.raises(IsolatedProcessingError, match="timed out"):
            await run_isolated(
                _sleep_then_return,
                2.0,
                "late",
                timeout=0.1,
            )
        assert await run_isolated(_identity, "recovered", timeout=_PARSER_BUDGET) == "recovered"
    finally:
        stop.set()
    assert await ticker >= 5

    assert not {child.pid for child in multiprocessing.active_children() if child.pid not in baseline}


@pytest.mark.asyncio
async def test_a_server_whose_working_folder_was_deleted_starts_and_parses(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "worktree"

    def lose_the_working_folder():
        folder.mkdir()
        monkeypatch.chdir(folder)
        folder.rmdir()

    lose_the_working_folder()
    monkeypatch.setattr(html, "_PROCESS_RUNTIME_WARM", False)
    await html.warm_html_process_runtime()
    lose_the_working_folder()
    assert await run_isolated(_identity, "parsed", timeout=_PARSER_BUDGET) == "parsed"


@pytest.mark.asyncio
async def test_hostile_marker_html_is_inspected_off_event_loop() -> None:
    html = '<html><body><div id="grnhse_app">' + ("<div>" * 180_000) + ("</div>" * 180_000) + "</body></html>"
    stop = asyncio.Event()
    ticker = asyncio.create_task(_event_loop_ticks(stop))
    try:
        result = await run_isolated(
            inspect_html_preflight,
            html,
            "https://example.com/careers",
            False,
            False,
            False,
            False,
            timeout=_PARSER_BUDGET,
        )
    finally:
        stop.set()
    assert result.greenhouse_detected is True
    assert await ticker >= 2


class _OneThread(ThreadPoolExecutor):
    """The loop's executor, one thread wide: a parser start queues behind other work, and anything submitted
    after the start runs only once the start is over."""

    def __init__(self) -> None:
        super().__init__(max_workers=1)
        self.submitted = 0

    def submit(self, fn, /, *args, **kwargs):
        self.submitted += 1
        return super().submit(fn, *args, **kwargs)


def _start_blocks_until(gate: threading.Event, entered: asyncio.Future, context):
    """``context``, its processes blocking inside ``start()`` until ``gate`` is set."""
    loop = entered.get_loop()

    class _Context:
        def __getattr__(self, name):
            return getattr(context, name)

        def Process(self, *args, **kwargs):  # noqa: N802 - multiprocessing's name
            process = context.Process(*args, **kwargs)

            def start() -> None:
                del process.start  # the process object is pickled to the child
                loop.call_soon_threadsafe(entered.set_result, None)
                if not gate.wait(60):
                    raise RuntimeError("the test never let the start finish")
                process.start()

            process.start = start
            return process

    return _Context()


_BOUNDARIES = {
    # module, its concurrency cap, its slots, one call that starts a parser, the child's name
    "isolated": (
        _isolated,
        "_MAX_CONCURRENT_PROCESSES",
        _isolated._slots,
        lambda: run_isolated(_identity, "x", timeout=60),
        "fetchaller-isolated-parser",
    ),
    "html": (
        html,
        "_MAX_CONCURRENT_HTML_PROCESSES",
        html._html_slots,
        lambda: html.html_to_markdown("<p>x</p>", timeout=60),
        "fetchaller-html-parser",
    ),
    "pdf": (
        pdf,
        "_MAX_CONCURRENT_PDF_PROCESSES",
        pdf._pdf_slots,
        lambda: pdf.extract_pdf(b"%PDF-1.7", Config(pdf_processing_timeout=60)),
        "fetchaller-pdf-parser",
    ),
}


@pytest.mark.parametrize("phase", ["starting", "queued"])
@pytest.mark.parametrize("boundary", sorted(_BOUNDARIES))
async def test_a_cancelled_start_gives_its_slot_back_once_no_child_can_run(boundary, phase, monkeypatch) -> None:
    """A fetch timeout can cancel a parser while ``process.start()`` is still running on its thread, which
    asyncio cannot stop. The HTML and PDF boundaries handed the slot back at once and the thread then
    started a child anyway: one parser over the cap per timeout. A start cancelled while it still waited
    for a thread never ran at all, and the isolated boundary, which had left the slot to it, lost the slot
    for good."""
    module, cap, slots, start_one, child = _BOUNDARIES[boundary]
    monkeypatch.setattr(module, cap, 1)
    loop = asyncio.get_running_loop()
    executor = _OneThread()
    loop.set_default_executor(executor)
    gate = threading.Event()
    try:
        if phase == "starting":
            entered = loop.create_future()
            blocking = _start_blocks_until(gate, entered, module._process_context())
            monkeypatch.setattr(module, "_process_context", lambda: blocking)
            task = asyncio.create_task(start_one())
            await asyncio.wait_for(entered, 60)
        else:
            loop.run_in_executor(None, gate.wait, 60)
            task = asyncio.create_task(start_one())
            for _ in range(100):
                if executor.submitted == 2:
                    break
                await asyncio.sleep(0)
            assert executor.submitted == 2, "the parser start never reached the executor"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        if phase == "starting":
            assert slots().locked(), "the slot came back while the start could still launch a child"

        gate.set()
        await loop.run_in_executor(None, int)  # one thread: this runs once the start is over
        assert not slots().locked(), "the cancelled start never gave its slot back"
        assert not [process for process in multiprocessing.active_children() if process.name == child]
    finally:
        gate.set()


def _exits_during_the_liveness_check(context):
    """``context``, its processes finishing their work just as the parent asks whether they are alive."""

    class _Context:
        def __getattr__(self, name):
            return getattr(context, name)

        def Process(self, *args, **kwargs):  # noqa: N802 - multiprocessing's name
            process = context.Process(*args, **kwargs)

            def start() -> None:
                del process.start  # the process object is pickled to the child
                process.start()

                def is_alive() -> bool:
                    process.join(60)
                    return type(process).is_alive(process)

                process.is_alive = is_alive

            process.start = start
            return process

    return _Context()


@pytest.mark.parametrize("boundary", sorted(_BOUNDARIES))
async def test_an_answer_sent_just_before_the_parser_exits_is_returned(boundary, monkeypatch) -> None:
    """A parser that answered and exited between the parent's look at the pipe and its liveness check had
    its answer dropped and was reported as having died (seen on a loaded Mac, 2026-12-24)."""
    module, _, _, start_one, _ = _BOUNDARIES[boundary]
    expected = await start_one()
    racing = _exits_during_the_liveness_check(module._process_context())
    monkeypatch.setattr(module, "_process_context", lambda: racing)
    assert await start_one() == expected


class TestSlotHandleOwnership:
    """A cancelled parser must keep its slot until the child is really gone.

    ``async with semaphore:`` released the slot the instant the block exited,
    while a daemon thread was still terminating the child. Under repeated
    cancellation that let more parser processes run at once than the cap
    allows, and nothing bounded how many cleanup threads piled up.

    Ownership is explicit rather than first-caller-wins: the awaiting task's
    ``finally`` always runs before the cleanup thread finishes, so a
    first-wins race would resolve the wrong way every single time.
    """

    @staticmethod
    def _handle():
        import asyncio as _asyncio

        from fetchaller.content._slots import SlotHandle

        loop = _asyncio.new_event_loop()
        semaphore = _asyncio.Semaphore(1)
        return SlotHandle(semaphore, loop), semaphore, loop

    def test_plain_release_returns_the_slot(self):
        handle, semaphore, loop = self._handle()
        try:
            assert semaphore.locked() is False
            loop.run_until_complete(semaphore.acquire())
            assert semaphore.locked() is True
            handle.release()
            assert semaphore.locked() is False
        finally:
            loop.close()

    def test_transferred_slot_is_not_released_by_the_owning_task(self):
        """The exact ordering that made a first-wins design wrong."""

        handle, semaphore, loop = self._handle()
        try:
            loop.run_until_complete(semaphore.acquire())
            handle.transfer()          # cleanup thread now owns it
            handle.release()           # owning task's finally -- must no-op
            assert semaphore.locked() is True, "slot freed while child still alive"
        finally:
            loop.close()

    def test_cleanup_thread_release_frees_it_exactly_once(self):
        handle, semaphore, loop = self._handle()
        try:
            loop.run_until_complete(semaphore.acquire())
            handle.transfer()
            handle.release()
            handle.release_from_thread()
            loop.call_soon(loop.stop)
            loop.run_forever()          # drain call_soon_threadsafe
            assert semaphore.locked() is False
            # A second release must not over-credit the pool.
            handle.release_from_thread()
            handle.release()
            loop.call_soon(loop.stop)
            loop.run_forever()
            assert semaphore._value == 1
        finally:
            loop.close()

    def test_release_after_loop_close_does_not_raise(self):
        """Interpreter shutdown: nothing waits on the slot, so dropping is fine."""

        handle, semaphore, loop = self._handle()
        loop.run_until_complete(semaphore.acquire())
        handle.transfer()
        loop.close()
        handle.release_from_thread()  # must not raise


class TestForkserverPreload:
    """Workers must start with the parser stack already imported.

    Without a forkserver preload every worker imported BeautifulSoup,
    markdownify, PyMuPDF and wafer for itself before doing any work: ~1.8 s
    per worker in the Linux image, three workers per HTML page, which took a
    1.8 MB amazon.com product page to ~10 s against fetch's 10 s default.
    """

    # Every function handed to run_isolated, by the name it is called with.
    # A new one must be imported by _FORKSERVER_PRELOAD (add its module to
    # _WORKER_TARGETS below) or each of its workers pays that import again.
    _RUN_ISOLATED_CALLS = {
        "_parse_response",
        "parse_response",
        "json.loads",
        "parse_and_format_feed",
        "inspect_html_preflight",
        "js_render.collect_shell_evidence",
        "_truncate_json_worker",
        "parse_teamtailor_rss",
        "gunzip_worker",
        "render_sitemap_worker",
        "workbook_worker",
        "artifact.parser",
    }
    _WORKER_TARGETS = (
        ("fetchaller.content.html", "_html_worker_from_pipe"),
        ("fetchaller.content._isolated", "_worker_from_pipe"),
        ("fetchaller.content.pdf", "_pdf_worker_from_pipe"),
        ("fetchaller.content.html_preflight", "inspect_html_preflight"),
        ("fetchaller.content.js_render", "collect_shell_evidence"),
        ("fetchaller.content.forums", "parse_and_format_feed"),
        ("fetchaller.content.teamtailor", "parse_teamtailor_rss"),
        ("fetchaller.search.google", "parse_response"),
        ("fetchaller.search.ddg", "_parse_response"),
        ("fetchaller.search.brave", "_parse_response"),
        ("fetchaller.tools.fetch", "_truncate_json_worker"),
        ("fetchaller.content.sitemap", "gunzip_worker"),
        ("fetchaller.content.sitemap", "render_sitemap_worker"),
        ("fetchaller.content.xlsx", "workbook_worker"),
        ("fetchaller.content.claude_types", "document_text"),
        ("fetchaller.content.claude_types", "slides_text"),
        ("fetchaller.content.claude_types", "design_text"),
    )

    def test_every_run_isolated_target_is_known(self):
        import pathlib
        import re

        source_root = pathlib.Path(__file__).resolve().parents[1] / "src" / "fetchaller"
        called = set()
        for path in source_root.rglob("*.py"):
            called.update(re.findall(r"\brun_isolated\(\s*([\w.]+)\s*,", path.read_text(encoding="utf-8")))
        assert called == self._RUN_ISOLATED_CALLS

    def test_preload_imports_every_worker_target_and_starts_no_threads(self):
        import importlib
        import json
        import subprocess
        import sys

        from fetchaller.content.html import _FORKSERVER_PRELOAD

        for module, name in self._WORKER_TARGETS:
            assert callable(getattr(importlib.import_module(module), name))
        script = (
            "import json, sys, threading\n"
            f"for module in {list(_FORKSERVER_PRELOAD)!r}:\n"
            "    __import__(module)\n"
            "print(json.dumps({'modules': sorted(sys.modules), 'threads': threading.active_count()}))\n"
        )
        completed = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=120, check=True
        )
        state = json.loads(completed.stdout.strip().splitlines()[-1])
        loaded = set(state["modules"])
        missing = [module for module, _name in self._WORKER_TARGETS if module not in loaded]
        assert missing == []
        # Forking a process that has other threads can deadlock its children.
        assert state["threads"] == 1
        # The preload is the parser layer, not the MCP server.
        assert "fetchaller.server" not in loaded

    def test_linux_forkserver_context_sets_the_preload(self, monkeypatch):
        import multiprocessing.forkserver
        import sys

        from fetchaller.content import html

        if "forkserver" not in multiprocessing.get_all_start_methods():
            pytest.skip("no forkserver start method on this platform")
        recorded = []
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(multiprocessing.forkserver, "set_forkserver_preload", recorded.append)
        context = html._process_context()
        assert context.get_start_method() == "forkserver"
        assert recorded == [list(html._FORKSERVER_PRELOAD)]

    def test_pdf_workers_share_the_preloaded_context(self):
        from fetchaller.content import html, pdf

        assert pdf._process_context is html._process_context

    @pytest.mark.asyncio
    async def test_forkserver_worker_starts_with_the_preload_imported(self):
        import sys

        from fetchaller.content.html import _FORKSERVER_PRELOAD, _process_context

        if not (sys.platform.startswith("linux") or sys.platform == "darwin"):
            pytest.skip("workers start from a forkserver on Linux and macOS")
        # macOS spawned every worker until 3.9.2, and a loaded Mac ran search
        # parses out of their 10 s just starting them.
        assert _process_context().get_start_method() == "forkserver"
        # eval is a builtin, so unpickling it imports nothing in the worker:
        # the module can only be there because the forkserver preloaded it.
        expression = f"{_FORKSERVER_PRELOAD[0]!r} in __import__('sys').modules"
        assert await run_isolated(eval, expression, timeout=_PARSER_BUDGET) is True
