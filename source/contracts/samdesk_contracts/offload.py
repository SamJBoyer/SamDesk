"""Run blocking work off the frame thread; hand the result back on it.

The frame thread must never wait on Redis, a file, or a subprocess. A panel or
node calls ``submit(fn, on_done=...)``: ``fn`` runs on a small worker pool, and
``on_done(result)`` (or ``on_error(exc)``) runs on the frame thread at the next
``drain()``. The SamDesk Engine drains once per ``step()``; without an engine
(node previews, bare tests) ``frame_pump`` drains on its own tick.

``fn`` must not call Dear PyGui. ``on_done`` may.
"""

from __future__ import annotations

import logging
import queue
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Optional

log = logging.getLogger("samdesk.offload")

MAX_WORKERS = 4

_lock = threading.Lock()
_pool: Optional[ThreadPoolExecutor] = None
_done: "queue.SimpleQueue[tuple[int, Callable[[], None], str]]" = queue.SimpleQueue()
# Bumped by reset(). A result from before the bump is dropped, so a callback
# never lands on widgets from a destroyed Dear PyGui context.
_generation = 0


def _executor() -> ThreadPoolExecutor:
    global _pool
    with _lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="offload")
        return _pool


def submit(
    fn: Callable[[], Any],
    *,
    on_done: Optional[Callable[[Any], None]] = None,
    on_error: Optional[Callable[[BaseException], None]] = None,
    name: str = "",
) -> Future:
    """Run ``fn()`` on a worker. Callbacks run on the frame thread at ``drain()``."""
    label = name or getattr(fn, "__qualname__", "") or "task"
    born = _generation

    def _finish(future: Future) -> None:
        try:
            result = future.result()
        except BaseException as exc:  # noqa: BLE001 — delivered to on_error
            if on_error is not None:
                _done.put((born, lambda err=exc: on_error(err), label))
            else:
                log.warning("offloaded %s failed: %s", label, exc)
            return
        if on_done is not None:
            _done.put((born, lambda: on_done(result), label))

    future = _executor().submit(fn)
    future.add_done_callback(_finish)
    return future


def drain(limit: int = 256) -> int:
    """Run finished callbacks on the calling (frame) thread. Returns how many ran."""
    ran = 0
    while ran < limit:
        try:
            born, callback, label = _done.get_nowait()
        except queue.Empty:
            break
        if born != _generation:
            continue
        ran += 1
        try:
            callback()
        except Exception:
            log.exception("offload callback for %s failed", label)
    return ran


def pending() -> int:
    """Finished callbacks waiting for ``drain()``."""
    return _done.qsize()


def reset() -> None:
    """Drop queued callbacks and any result still in flight from before."""
    global _generation
    _generation += 1
    while True:
        try:
            _done.get_nowait()
        except queue.Empty:
            return
