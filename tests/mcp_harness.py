"""Drive the Engine's MCP server from a canvas test with the real SDK client.

The test thread is the frame thread: it must keep pumping ``Engine.step()``
while a tool call is in flight, because the server hands its Dear PyGui work
to ``Engine.call_on_frame``. So the SDK client lives on its own thread and
asyncio loop, and :meth:`McpClient.call` pumps frames until the reply is in.

``guard_frame_thread`` wraps every ``dearpygui`` function so a call from any
other thread is recorded: the proof that MCP never touches Dear PyGui off the
frame thread.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
from typing import Any, Awaitable, Callable, Optional

DEFAULT_TIMEOUT = 30.0


class McpClient:
    """A connected ``mcp.Client`` on a background loop, pumped by the harness."""

    def __init__(self, harness: Any, url: Optional[str] = None) -> None:
        self.harness = harness
        self.url = url or harness.engine.mcp.url
        self._loop = asyncio.new_event_loop()
        self._jobs: Optional[asyncio.Queue] = None
        self._ready = threading.Event()
        self._failed: Optional[BaseException] = None
        self._thread = threading.Thread(target=self._run, name="mcp-test-client", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + DEFAULT_TIMEOUT
        while not self._ready.is_set():
            if time.monotonic() > deadline:
                raise AssertionError("MCP client did not connect")
            harness.pump(1)
        if self._failed is not None:
            raise AssertionError(f"MCP client failed to connect: {self._failed!r}")

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._session())
        finally:
            self._loop.close()

    async def _session(self) -> None:
        from mcp import Client

        self._jobs = asyncio.Queue()
        try:
            # One task enters and leaves the client: anyio scopes require it.
            async with Client(self.url) as client:
                self.client = client
                self._ready.set()
                while True:
                    job = await self._jobs.get()
                    if job is None:
                        return
                    work, future = job
                    try:
                        future.set_result(await work(client))
                    except BaseException as exc:  # noqa: BLE001 - handed to the test
                        future.set_exception(exc)
        except BaseException as exc:  # noqa: BLE001
            self._failed = exc
            self._ready.set()

    def run(self, work: Callable[[Any], Awaitable[Any]], timeout: float = DEFAULT_TIMEOUT) -> Any:
        """Run ``await work(client)`` on the client loop, pumping frames meanwhile."""
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._loop.call_soon_threadsafe(self._jobs.put_nowait, (work, future))
        deadline = time.monotonic() + timeout
        while not future.done():
            if time.monotonic() > deadline:
                raise AssertionError("MCP call timed out")
            self.harness.pump(1)
        return future.result()

    def call_raw(self, tool: str, args: Optional[dict] = None, timeout: float = DEFAULT_TIMEOUT) -> Any:
        """The ``CallToolResult`` of one tool call, error or not."""
        return self.run(lambda c: c.call_tool(tool, args or {}), timeout)

    def call(self, tool: str, args: Optional[dict] = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
        """Structured content of a successful tool call. Fails the test on a tool error."""
        result = self.call_raw(tool, args, timeout)
        assert not result.is_error, f"{tool} failed: {text_of(result)}"
        return result.structured_content

    def add_and_wait(self, node: str, nickname: str, **extra) -> str:
        """The legacy MCP add queues a design but cannot return its member id."""
        before = set(self.harness.model.members)
        result = self.call_raw("add_node", {"node": node, "nickname": nickname, **extra})
        if result.is_error:
            assert "member_id" in text_of(result), text_of(result)
        self.harness.wait_until(lambda: bool(set(self.harness.model.members) - before),
                                message=f"the runner to add {nickname}")
        (member_id,) = set(self.harness.model.members) - before
        return member_id

    def switch_graph(self, tool: str, name: str, **options) -> dict:
        self.call(tool, {"name": name, **options})
        self.harness.wait_until(lambda: self.harness.board.viewer.graph == name,
                                message=f"viewing {name} after {tool}")
        self.harness.wait_attached()
        return self.call("get_graph")

    def error(self, tool: str, args: Optional[dict] = None) -> str:
        """The message of a tool call that is expected to fail."""
        result = self.call_raw(tool, args)
        assert result.is_error, f"{tool} unexpectedly succeeded: {text_of(result)}"
        return text_of(result)

    def action(self, member_id: str, action: str, args: Optional[dict] = None) -> Any:
        payload = {"member_id": member_id, "action": action}
        if args is not None:
            payload["args"] = args
        return self.call("call_action", payload)["result"]

    def close(self) -> None:
        if self._thread.is_alive() and self._jobs is not None:
            self._loop.call_soon_threadsafe(self._jobs.put_nowait, None)
            deadline = time.monotonic() + 10.0
            while self._thread.is_alive() and time.monotonic() < deadline:
                try:
                    self.harness.pump(1)
                except Exception:
                    break
            self._thread.join(2.0)


def text_of(result: Any) -> str:
    """The text content of a tool result, joined."""
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


def images_of(result: Any) -> list[bytes]:
    import base64

    return [base64.b64decode(c.data) for c in result.content if getattr(c, "type", "") == "image"]


def guard_frame_thread(monkeypatch: Any) -> list[tuple[str, str]]:
    """Record every Dear PyGui call made off the current (frame) thread.

    Returns the list of ``(function, thread name)`` violations; it stays empty
    while every caller is the frame thread.
    """
    import dearpygui.dearpygui as dpg

    frame = threading.get_ident()
    violations: list[tuple[str, str]] = []

    def wrap(name: str, fn: Callable) -> Callable:
        def guarded(*args, **kwargs):
            if threading.get_ident() != frame:
                violations.append((name, threading.current_thread().name))
            return fn(*args, **kwargs)

        guarded.__name__ = name
        guarded.__wrapped__ = fn  # type: ignore[attr-defined]
        return guarded

    for name in dir(dpg):
        if name.startswith("_"):
            continue
        fn = getattr(dpg, name)
        if callable(fn) and not isinstance(fn, type) and getattr(fn, "__module__", "") in (
            "dearpygui.dearpygui",
            "dearpygui._dearpygui",
        ):
            monkeypatch.setattr(dpg, name, wrap(name, fn))
    return violations
