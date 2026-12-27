"""Reusable disposable-process boundary for parsing untrusted response bodies."""

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Callable
from contextlib import suppress
from multiprocessing.connection import Connection

from ._slots import SlotHandle
from .html import _apply_worker_limits, _ParserStart, _process_context, _stop_process

_MAX_CONCURRENT_PROCESSES = 2
_MAX_CONCURRENT_WORKBOOKS = 1
_MAX_PROCESSING_TIMEOUT = 120.0
_PROCESS_POLL_INTERVAL = 0.01
_SLOT_ATTRIBUTE = "_fetchaller_isolated_process_slots"


class IsolatedProcessingError(RuntimeError):
    """An isolated operation could not safely produce a result."""


class IsolatedTimeoutError(IsolatedProcessingError):
    """An isolated operation did not finish in its time."""


def stop_process_and_release(process, handle: SlotHandle) -> None:
    """Reap ``process``, then hand its slot back. Runs on a cleanup thread."""
    try:
        _stop_process(process)
    finally:
        handle.release_from_thread()


def _slots(pool: str = "page") -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    attribute = f"{_SLOT_ATTRIBUTE}_{pool}"
    slots = getattr(loop, attribute, None)
    if slots is None:
        slots = asyncio.Semaphore(_MAX_CONCURRENT_WORKBOOKS if pool == "workbook" else _MAX_CONCURRENT_PROCESSES)
        setattr(loop, attribute, slots)
    return slots


def _worker_from_pipe(
    send_connection: Connection,
    task_connection: Connection,
) -> None:
    try:
        task = task_connection.recv()
    except (EOFError, OSError):
        send_connection.close()
        return
    finally:
        task_connection.close()

    function, args, timeout = task
    try:
        _apply_worker_limits(timeout)
        result = function(*args)
        send_connection.send(("result", result))
    except BaseException:
        # Parser/native exception details are deliberately not serialized across
        # the trust boundary. Callers receive one stable fail-closed error.
        try:
            send_connection.send(("error", None))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        send_connection.close()


def _start_process(start: _ParserStart) -> bool:
    """Start an isolated parser on a worker thread (see ``_ParserStart``)."""
    return start.run()


async def _run_started_process[T](
    function: Callable[..., T],
    args: tuple[object, ...],
    timeout: float,
    handle: SlotHandle,
) -> T:
    context = _process_context()
    try:
        receive_connection, send_connection = context.Pipe(duplex=False)
        task_receive_connection, task_send_connection = context.Pipe(duplex=False)
        process = context.Process(
            target=_worker_from_pipe,
            args=(send_connection, task_receive_connection),
            name="fetchaller-isolated-parser",
            daemon=True,
        )
    except (OSError, RuntimeError):
        raise IsolatedProcessingError("An isolated parser process could not be created.") from None

    connections = (
        receive_connection,
        send_connection,
        task_receive_connection,
        task_send_connection,
    )
    start = _ParserStart(process, connections, handle, "fetchaller-isolated-parser-cleanup")
    try:
        started = await asyncio.shield(asyncio.to_thread(_start_process, start))
    except asyncio.CancelledError:
        start.cancel()
        raise
    except (AssertionError, OSError, RuntimeError):
        for connection in connections:
            connection.close()
        await asyncio.to_thread(_stop_process, process)
        raise IsolatedProcessingError("An isolated parser process could not be started.") from None
    if not started:
        raise asyncio.CancelledError
    send_connection.close()
    task_receive_connection.close()

    try:
        with suppress(OSError):
            await asyncio.to_thread(
                task_send_connection.send,
                (function, args, timeout),
            )
        task_send_connection.close()
        while True:
            exited = not process.is_alive()
            if receive_connection.poll():
                try:
                    kind, payload = receive_connection.recv()
                except EOFError:
                    break
                if kind == "result":
                    return payload
                break
            if exited:
                break
            await asyncio.sleep(_PROCESS_POLL_INTERVAL)
    finally:
        receive_connection.close()
        task_send_connection.close()
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            # Transfer only AFTER the thread is running. Transferring first
            # made a failed Thread.start() permanently leak the permit: the
            # owner's release() had already become a no-op and no thread was
            # alive to release it.
            cleanup_thread = threading.Thread(
                target=stop_process_and_release,
                args=(process, handle),
                name="fetchaller-isolated-parser-cleanup",
                daemon=True,
            )
            handle.transfer()
            try:
                cleanup_thread.start()
            except RuntimeError:
                handle.untransfer()
                await asyncio.to_thread(_stop_process, process)
        else:
            await asyncio.to_thread(_stop_process, process)

    raise IsolatedProcessingError("An isolated parser process exited without a valid result.")


async def run_isolated[T](
    function: Callable[..., T],
    *args: object,
    timeout: float = 20.0,
    pool: str = "page",
) -> T:
    """Run a picklable top-level parser with a hard process timeout.

    ``pool`` names whose slots it takes: a workbook can take two minutes, so
    workbooks wait for each other and never for, or in front of, a page.
    """

    try:
        timeout_value = float(timeout)
    except (TypeError, ValueError):
        timeout_value = 0.0
    if not math.isfinite(timeout_value) or timeout_value <= 0:
        raise IsolatedProcessingError("Isolated processing timeout must be greater than zero.")
    timeout_value = min(timeout_value, _MAX_PROCESSING_TIMEOUT)

    try:
        async with asyncio.timeout(timeout_value):
            slots = _slots(pool)
            await slots.acquire()
            handle = SlotHandle(slots, asyncio.get_running_loop())
            try:
                return await _run_started_process(
                    function,
                    args,
                    timeout_value,
                    handle,
                )
            finally:
                # No-op when a cleanup thread has taken ownership; that thread
                # releases only after the child is actually gone.
                handle.release()
    except TimeoutError:
        raise IsolatedTimeoutError(f"Isolated processing timed out after {timeout_value:g}s.") from None
