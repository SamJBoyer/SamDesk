"""Live transcript lines for one cloud agent.

``launch`` returns as soon as Cursor mints an id. The Send stream keeps
running on the SDK loop and writes short lines to ``cloud_factory.runtime``.
Supervisor already files that process's stdout into the session log, so
CloudRemote lines land in ``cloud_remote.md`` without a second file.

The line is a short agent-id suffix, a kind, and text. Tool arguments and
tool results are full logs and are not written. Token totals stay on the
line; they are not stored on the node or on ``CLOUDRUN``. The same lines,
without the suffix, go to the trace's ``AGENTLOG`` stream.

The full record goes to the run's trace (``megadesk_contracts.trace``)
instead: every message and step, with tool ``args`` / ``result``. Stream
``assistant`` and ``thinking`` messages arrive in fragments; consecutive
fragments of one kind are joined and written as one block when anything
else arrives or the stream stops.

``run.stream()`` drops the offset ``observe(after_offset=)`` needs, so a run
that exposes ``events()`` is followed there — it is the same Send stream
plus the resume cursor. A stream that ends or raises while ``CLOUDRUN`` is
still ``running`` with no ``pr_url`` is resumed with ``observe``. Before
that call the task runs ``list_runs(runtime="cloud")``, which registers the
run on a cold bridge. ObserveRun on an empty registry calls ``getRun``
without cloud runtime and misses. If ObserveRun still fails with
``Run <id> not found`` or ``Unknown run``, the task polls ``conversation()``.
That path is a few seconds behind and says so. In cursor-sdk 1.0.32 a cloud
``conversation()`` waits until the stream ends and ``list_messages`` is
unimplemented, so live lines after a restart come from ObserveRun once
``list_runs`` has registered the run. Nothing here writes ``CLOUDRUN`` or
``CLOUDFINISHED``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from megadesk_contracts.trace import TraceFile, to_plain

log = logging.getLogger("cloud_factory.runtime")

_TEXT_LIMIT = 160
_SUFFIX_KEEP = 8
_SHORT_ID = 12


def agent_suffix(agent_id: str) -> str:
    """Tail of the agent id. Session lines stay shorter than a full ``bc-`` id."""
    text = str(agent_id or "").strip()
    if not text:
        return "?"
    if len(text) <= _SHORT_ID:
        return text
    return text[-_SUFFIX_KEEP:]


def _one_line(text: Any, limit: int = _TEXT_LIMIT) -> str:
    flat = " ".join(str(text).split())
    if len(flat) <= limit:
        return flat
    return flat[: limit - 3] + "..."


def _awaitable(value: Any) -> bool:
    return asyncio.iscoroutine(value)


async def _wait(value: Any) -> Any:
    if _awaitable(value):
        return await value
    return value


def _attr(obj: Any, *names: str) -> Any:
    if isinstance(obj, dict):
        for name in names:
            if obj.get(name) not in (None, ""):
                return obj[name]
        return None
    for name in names:
        value = getattr(obj, name, None)
        if value not in (None, ""):
            return value
    return None


def _count(usage: Any, *names: str) -> int:
    value = _attr(usage, *names)
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _number(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return format(value, "g")
    return str(value)


class _Totals:
    """Sum of per-turn usage messages. The SDK treats each one as a delta."""

    def __init__(self) -> None:
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_read_tokens = 0
        self.cache_write_tokens = 0
        self.total_tokens = 0

    def add(self, usage: Any) -> None:
        self.input_tokens += _count(usage, "input_tokens", "inputTokens")
        self.output_tokens += _count(usage, "output_tokens", "outputTokens")
        self.cache_read_tokens += _count(usage, "cache_read_tokens", "cacheReadTokens")
        self.cache_write_tokens += _count(
            usage, "cache_write_tokens", "cacheWriteTokens"
        )
        reported = _count(usage, "total_tokens", "totalTokens")
        if reported:
            self.total_tokens += reported
        else:
            self.total_tokens = (
                self.input_tokens
                + self.output_tokens
                + self.cache_read_tokens
                + self.cache_write_tokens
            )

    def line(self) -> str:
        return (
            f"input={self.input_tokens} output={self.output_tokens} "
            f"cache_read={self.cache_read_tokens} "
            f"cache_write={self.cache_write_tokens} total={self.total_tokens}"
        )


def _run_not_found(exc: BaseException) -> bool:
    """The bridge registry does not have this run.

    cursor-sdk 1.0.32 says ``Run <id> not found`` when ``getRun`` hits the
    local store, and ``not_found: Unknown run: <id>`` when the bridge
    registry itself misses. Cloud ``list_messages`` is unimplemented and is
    not this case.
    """
    text = str(exc).lower()
    if "unknown run" in text:
        return True
    if "not found" in text and "run" in text:
        return True
    code = str(getattr(exc, "code", "") or "").lower().replace("-", "_")
    return code == "not_found" and "run" in text


def _assistant_text(message: Any) -> str:
    direct = _attr(message, "text")
    if isinstance(direct, str) and not hasattr(message, "message"):
        return direct
    body = _attr(message, "message")
    if isinstance(body, str):
        return body
    blocks = _attr(body, "content") if body is not None else None
    if blocks is None:
        blocks = _attr(message, "content")
    parts: list[str] = []
    for block in blocks or ():
        text = _attr(block, "text")
        if text:
            parts.append(str(text))
    return "".join(parts)


def _tool_name(message: Any) -> str:
    named = _attr(message, "name", "toolName", "tool_name")
    if named and not isinstance(named, (dict, list)):
        return str(named)
    if isinstance(message, dict):
        for key, value in message.items():
            if key in {"args", "result", "status", "description", "type"}:
                continue
            if isinstance(value, dict):
                return str(key)
    return "tool"


def _tool_status(message: Any) -> str:
    status = _attr(message, "status")
    if status is None or isinstance(status, (dict, list)):
        return ""
    return str(status)


def _steps_of(turn: Any) -> list[Any]:
    inner = getattr(turn, "turn", None)
    steps = getattr(inner, "steps", None) if inner is not None else None
    if steps is None:
        return [turn]
    return list(steps)


def _unpack(item: Any) -> tuple[str, Any, Any]:
    """``(offset, sdk_message, step)`` from a stream message or a stream event.

    ``stream()`` yields the SDK message itself. ``events()`` / ``observe()``
    yield an envelope that also carries ``offset``.
    """
    if item is None:
        return "", None, None
    if hasattr(item, "sdk_message") or hasattr(item, "kind") or hasattr(item, "step"):
        offset = _attr(item, "offset") or ""
        return (
            str(offset),
            getattr(item, "sdk_message", None),
            getattr(item, "step", None),
        )
    return "", item, None


class Transcript:
    """One follow task for one agent. The resume cursor stays here."""

    def __init__(
        self,
        factory: Any,
        agent_id: str,
        run_id: str,
        trace: Optional[TraceFile] = None,
    ) -> None:
        self.factory = factory
        self.agent_id = agent_id
        self.run_id = run_id
        self.trace = trace
        self._block_kind = ""
        self._block_parts: list[str] = []
        self._block_extra: dict[str, Any] = {}
        self.suffix = agent_suffix(agent_id)
        self.agent: Any = None
        self.run: Any = None
        self.offset = ""
        self.totals = _Totals()
        self.replay_marked = False
        self.send_done = False
        self.use_poll = False
        self.via_poll = False
        self.poll_announced = False
        self.cost_logged = False
        self.seen_steps: list[int] = []
        self.seen_ids: set[str] = set()
        self._last_error = ""

    async def follow_send(self, agent: Any, run: Any) -> None:
        self.agent = agent
        self.run = run
        found = str(_attr(run, "id", "run_id", "runId") or "")
        if found:
            self.run_id = found
        try:
            try:
                await self._consume(_send_source(run))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — a dead stream is not a launch failure
                self.send_done = True
                await self._recover(exc)
                return
            self.send_done = True
            await self._recover(None)
        finally:
            self._flush_block()

    async def follow_saved(self) -> None:
        """Reattach after this process restarted. There is no Send stream left."""
        self.send_done = True
        self._trace("reattach", run_id=self.run_id)
        try:
            await self._recover(None)
        finally:
            self._flush_block()

    def _note_error(self, exc: BaseException) -> None:
        text = _one_line(exc)
        if text == self._last_error:
            log.debug("%s stream %s", self.suffix, text)
            return
        self._last_error = text
        self._say(logging.WARNING, f"stream {text}")
        self._trace("stream_error", error=str(exc))

    def _mark_replay(self) -> None:
        if self.replay_marked:
            return
        self.replay_marked = True
        self._say(logging.INFO, "replay")
        self._trace("replay")

    async def _recover(self, error: Optional[BaseException]) -> None:
        if error is not None:
            self._note_error(error)
        while True:
            if not self.factory.transcript_open(self.agent_id):
                await self._log_cost()
                return
            if not self.use_poll:
                # No cursor means ObserveRun starts at the beginning and can
                # reprint turns this process already wrote. Say so once.
                if self.send_done and not self.offset:
                    self._mark_replay()
                try:
                    source = await self._observe_source()
                    await self._consume(source)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    if _run_not_found(exc):
                        self.use_poll = True
                        continue
                    self._note_error(exc)
                    await self._sleep(self.factory.transcript_retry_sec)
                    continue
                if not self.factory.transcript_open(self.agent_id):
                    await self._log_cost()
                    return
                await self._sleep(self.factory.transcript_retry_sec)
                continue
            try:
                await self._poll_turns()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not _run_not_found(exc):
                    self._note_error(exc)
            await self._sleep(self.factory.transcript_poll_sec)

    async def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            await asyncio.sleep(seconds)

    async def _consume(self, source: Any) -> None:
        if _awaitable(source):
            source = await source
        async for item in source:
            offset, message, step = _unpack(item)
            if message is not None:
                self._log_message(message)
            elif step is not None:
                self._log_step(step)
            if offset:
                self.offset = offset
        self._flush_block()

    async def _prime_cloud_runs(self) -> None:
        """Register this agent's cloud runs before ObserveRun.

        A new bridge process has an empty registry. ObserveRun then calls
        ``Agent.getRun`` without ``runtime: "cloud"``, and the local store
        answers ``Run <id> not found``. ``list_runs(runtime="cloud")`` is
        the call that registers those runs. A failure here is ignored so
        the observe error is the one ``_recover`` sees.
        """
        try:
            client = await self.factory._ensure_client()
        except Exception:  # noqa: BLE001 — observe reports the real failure
            log.debug(
                "%s could not open the bridge before observe",
                self.suffix,
                exc_info=True,
            )
            return
        method = getattr(client, "list_runs", None)
        if not callable(method):
            return
        try:
            await _wait(
                method(
                    self.agent_id,
                    runtime="cloud",
                    api_key=getattr(self.factory, "api_key", None),
                )
            )
        except Exception:  # noqa: BLE001 — observe reports the real failure
            log.debug(
                "%s could not list cloud runs before observe",
                self.suffix,
                exc_info=True,
            )

    async def _observe_source(self) -> Any:
        await self._prime_cloud_runs()
        run = self.run
        observe = getattr(run, "observe", None) if run is not None else None
        if callable(observe):
            source = observe(after_offset=self.offset or None)
            if _awaitable(source):
                source = await source
            return source
        client = await self.factory._ensure_client()
        method = getattr(client, "observe_run", None)
        if not callable(method):
            raise RuntimeError(f"Run {self.run_id} not found")
        source = method(self.run_id, after_offset=self.offset or None)
        if _awaitable(source):
            source = await source
        return source

    async def _poll_turns(self) -> None:
        if not self.poll_announced:
            self.poll_announced = True
            self.via_poll = True
            self._say(logging.INFO, "conversation a few seconds behind")
            self._trace("conversation_fallback")
        items = await self._load_items()
        if items and _attr(items[0], "uuid"):
            for item in self._fresh_messages(items):
                self._log_any(item)
            self._flush_block()
            return
        # One cloud run is often a single turn whose steps keep growing.
        # Counting turns would log the first snapshot and then go quiet.
        for step in self._fresh_steps(items):
            self._log_step(step)
        self._flush_block()

    async def _load_items(self) -> list[Any]:
        run = self.run
        conversation = getattr(run, "conversation", None) if run is not None else None
        if not callable(conversation):
            run = await self._run_handle()
            conversation = getattr(run, "conversation", None) if run is not None else None
        if callable(conversation):
            try:
                loaded = await _wait(conversation())
                return list(loaded or [])
            except Exception as exc:  # noqa: BLE001
                if not _run_not_found(exc):
                    raise
        messages = await self._list_messages()
        return list(messages or [])

    async def _run_handle(self) -> Any:
        if self.run is not None and callable(getattr(self.run, "conversation", None)):
            return self.run
        client = await self.factory._ensure_client()
        try:
            from cursor_sdk import AsyncRun
        except ImportError:
            AsyncRun = None  # type: ignore[assignment]
        if AsyncRun is not None:
            self.run = AsyncRun(
                client=client, run_id=self.run_id, agent_id=self.agent_id
            )
            return self.run
        self.run = _LooseRun(client, self.agent_id, self.run_id)
        return self.run

    async def _resume_agent(self) -> Any:
        if self.agent is not None:
            return self.agent
        client = await self.factory._ensure_client()
        agents = getattr(client, "agents", None)
        resume = getattr(agents, "resume", None)
        if not callable(resume):
            return None
        options = {"api_key": self.factory.api_key} if self.factory.api_key else None
        self.agent = await _wait(resume(self.agent_id, options))
        return self.agent

    async def _list_messages(self) -> list[Any]:
        agent = await self._resume_agent()
        method = getattr(agent, "list_messages", None) if agent is not None else None
        if not callable(method):
            raise RuntimeError(f"Run {self.run_id} not found")
        loaded = await _wait(method())
        return list(loaded or [])

    def _fresh_messages(self, items: list[Any]) -> list[Any]:
        fresh: list[Any] = []
        for item in items:
            uuid = str(_attr(item, "uuid") or "")
            if uuid and uuid in self.seen_ids:
                continue
            if uuid:
                self.seen_ids.add(uuid)
            fresh.append(item)
        return fresh

    def _fresh_steps(self, turns: list[Any]) -> list[Any]:
        pieces: list[Any] = []
        for index, turn in enumerate(turns):
            steps = _steps_of(turn)
            already = self.seen_steps[index] if index < len(self.seen_steps) else 0
            pieces.extend(steps[already:])
            if index < len(self.seen_steps):
                self.seen_steps[index] = len(steps)
            else:
                self.seen_steps.append(len(steps))
        del self.seen_steps[len(turns) :]
        return pieces

    def _log_any(self, item: Any) -> None:
        offset, message, step = _unpack(item)
        if message is not None and (
            hasattr(item, "sdk_message") or hasattr(item, "kind")
        ):
            self._log_message(message)
        elif step is not None and hasattr(item, "step"):
            self._log_step(step)
        else:
            inner = getattr(item, "turn", None)
            steps = getattr(inner, "steps", None) if inner is not None else None
            if steps is not None:
                for piece in steps:
                    self._log_step(piece)
                return
            kind = str(_attr(item, "type") or "")
            if kind in {"assistant", "assistantMessage", "assistant_message"}:
                self._trace_payload("assistant", item)
                self._emit("assistant", _assistant_text(item))
            elif "tool" in kind.lower():
                self._trace_payload("tool_call", item)
                self._emit_tool(item)
            elif kind == "usage":
                self._trace_payload("usage", item)
                self._emit_usage(_attr(item, "usage") or item)
            else:
                self._log_step(item)
        if offset:
            self.offset = offset

    def _trace(self, kind: str, /, **fields: Any) -> None:
        if self.trace is None:
            return
        self._flush_block()
        if self.via_poll:
            fields.setdefault("source", "conversation")
        self.trace.write(kind, **fields)

    def _trace_payload(self, kind: str, value: Any) -> None:
        """One trace line holding the whole message, minus ids every line has."""
        fields = to_plain(value)
        if not isinstance(fields, dict):
            fields = {"value": fields}
        for key in ("type", "agent_id", "agentId", "run_id", "runId"):
            fields.pop(key, None)
        self._trace(kind, **fields)

    def _trace_fragment(self, kind: str, text: str, **extra: Any) -> None:
        """Stream text arrives in pieces; hold them until the block ends."""
        if self.trace is None or not text:
            return
        if kind != self._block_kind:
            self._flush_block()
            self._block_kind = kind
        self._block_parts.append(text)
        self._block_extra.update(
            {key: value for key, value in extra.items() if value is not None}
        )

    def _flush_block(self) -> None:
        if not self._block_kind:
            return
        kind, text, extra = self._block_kind, "".join(self._block_parts), self._block_extra
        self._block_kind, self._block_parts, self._block_extra = "", [], {}
        if self.trace is None:
            return
        if self.via_poll:
            extra.setdefault("source", "conversation")
        self.trace.write(kind, text=text, **extra)

    def _emit(self, kind: str, text: str) -> None:
        body = _one_line(text)
        if not body:
            return
        if self.via_poll:
            self._say(logging.INFO, f"conversation {kind} {body}")
            return
        self._say(logging.INFO, f"{kind} {body}")

    def _say(self, level: int, text: str) -> None:
        log.log(level, "%s %s", self.suffix, text)
        if self.trace is not None:
            self.trace.log(text, level=logging.getLevelName(level))

    def _emit_tool(self, message: Any) -> None:
        name = _tool_name(message)
        status = _tool_status(message)
        self._emit("tool", f"{name} {status}".strip())

    def _emit_usage(self, usage: Any) -> None:
        if usage is None:
            return
        self.totals.add(usage)
        self._emit("usage", self.totals.line())

    def _log_message(self, message: Any) -> None:
        kind = str(_attr(message, "type") or "")
        if kind == "assistant":
            self._trace_fragment("assistant", _assistant_text(message))
        elif kind == "thinking":
            self._trace_fragment(
                "thinking",
                str(_attr(message, "text") or ""),
                thinking_duration_ms=_attr(
                    message, "thinking_duration_ms", "thinkingDurationMs"
                ),
            )
        else:
            self._trace_payload(kind or "message", message)
        if kind == "assistant":
            self._emit("assistant", _assistant_text(message))
        elif kind == "tool_call":
            self._emit_tool(message)
        elif kind == "status":
            status = str(_attr(message, "status") or "")
            detail = _attr(message, "message")
            text = status
            if isinstance(detail, str) and detail.strip():
                text = f"{status} {_one_line(detail, 80)}".strip()
            self._emit("status", text)
        elif kind == "usage":
            self._emit_usage(_attr(message, "usage") or message)

    def _log_step(self, step: Any) -> None:
        kind = str(_attr(step, "type") or "")
        body = _attr(step, "message")
        if kind == "assistantMessage":
            text = _attr(body, "text") if body is not None else _assistant_text(step)
            self._trace("assistant", text=str(text or ""))
            self._emit("assistant", str(text or ""))
        elif kind == "thinkingMessage":
            self._trace(
                "thinking",
                text=str(_attr(body, "text") or ""),
                thinking_duration_ms=_attr(
                    body, "thinking_duration_ms", "thinkingDurationMs"
                ),
            )
        elif kind == "toolCall":
            self._trace("tool_call", call=body if body is not None else step)
            self._emit_tool(body if body is not None else step)
        else:
            self._trace_payload(kind or "step", step)

    async def _log_cost(self) -> None:
        """One billed-cost read on handoff or error. A miss is a blank line."""
        if self.cost_logged:
            return
        self.cost_logged = True
        raw: Any = None
        charged: Any = None
        try:
            agent = await self._resume_agent()
            getter = getattr(agent, "get_usage", None) if agent is not None else None
            if not callable(getter):
                raise RuntimeError("no usage")
            usage = await _wait(getter(run_id=self.run_id or None))
            cost = _attr(usage, "cost")
            if cost is not None:
                raw = _attr(cost, "raw_cost_cents", "rawCostCents")
                charged = _attr(cost, "charged_cents", "chargedCents")
        except Exception:  # noqa: BLE001 — cost lags the run; a miss is not a failure
            raw = charged = None
        self._trace("cost", raw_cost_cents=raw, charged_cents=charged)
        if raw is None and charged is None:
            self._say(logging.INFO, "cost")
            return
        self._say(
            logging.INFO,
            f"cost raw_cost_cents={_number(raw)} charged_cents={_number(charged)}",
        )


def _send_source(run: Any) -> Any:
    """The live Send stream. ``events()`` keeps the offset ``stream()`` drops."""
    events = getattr(run, "events", None)
    if callable(events):
        return events()
    stream = getattr(run, "stream", None)
    if not callable(stream):
        raise RuntimeError("Run has no stream")
    return stream()


class _LooseRun:
    """Conversation handle when ``cursor_sdk.AsyncRun`` cannot be imported."""

    def __init__(self, client: Any, agent_id: str, run_id: str) -> None:
        self.client = client
        self.agent_id = agent_id
        self.id = run_id

    def observe(self, *, after_offset: Optional[str] = None) -> Any:
        method = getattr(self.client, "observe_run", None)
        if not callable(method):
            raise RuntimeError(f"Run {self.id} not found")
        return method(self.id, after_offset=after_offset)

    async def conversation(self) -> Any:
        method = getattr(self.client, "conversation", None)
        if not callable(method):
            raise RuntimeError(f"Run {self.id} not found")
        return await _wait(method(self.id))
