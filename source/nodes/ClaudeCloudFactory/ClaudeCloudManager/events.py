"""Follow one Managed Agents session's event stream into its trace.

Following is for the operator's eyes only: ``ClaudeCloudFactory.poll`` decides
what a run did from the session object and its idle event, never from this
thread. A follower that dies costs a gap in the trace, not an order.

The reconnect pattern is the documented one: open the SSE stream first, list
the history, handle the history, then the stream, and drop any event whose
``id`` was already handled. The stream has no replay, so every (re)connect
overlaps it with a history fetch. A follower ends when its run is no longer
open, when the session has been quiet since an idle or terminated event for
``linger`` seconds, or when it is stopped.

Trace records (``samdesk_contracts.trace``):

========================== ==========================================
``agent.message``          ``assistant`` (text)
``agent.thinking``         ``thinking`` with no text: the event carries none
``agent.tool_use``         ``tool_call`` (name, input)
``agent.mcp_tool_use``     ``tool_call`` (name, input, mcp_server)
``agent.*tool_result``     ``tool_call`` with ``result`` / ``is_error``
``span.model_request_end`` ``usage`` (``model_usage``)
``session.usage``          ``cost`` (cumulative tokens and ``list_cost``)
``session.status_*``       ``status``
``session.error``          ``error``
========================== ==========================================
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Iterable, Optional

from samdesk_contracts.trace import to_plain

_TEXT_LIMIT = 160
_RESULT_LIMIT = 20_000
_SHORT_ID = 12
_SUFFIX_KEEP = 8


def suffix(session_id: str) -> str:
    text = str(session_id or "").strip()
    if not text:
        return "?"
    return text if len(text) <= _SHORT_ID else text[-_SUFFIX_KEEP:]


def attr(obj: Any, *names: str) -> Any:
    """First present field of an SDK model or a plain dict."""
    if obj is None:
        return None
    for name in names:
        value = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
        if value not in (None, ""):
            return value
    return None


def text_of(blocks: Any) -> str:
    """Joined ``text`` of a content-block list (or a bare string)."""
    if isinstance(blocks, str):
        return blocks
    parts: list[str] = []
    for block in blocks or ():
        text = attr(block, "text")
        if text:
            parts.append(str(text))
    return "".join(parts)


def one_line(text: Any, limit: int = _TEXT_LIMIT) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def stop_type(event: Any) -> str:
    """``stop_reason.type`` of a ``session.status_idle`` event."""
    return str(attr(attr(event, "stop_reason"), "type") or "")


def money(amount: Any) -> str:
    """``{amount: "123", currency: "USD"}`` (cents as text) -> ``USD 1.23``."""
    value = attr(amount, "amount")
    if value is None:
        return ""
    currency = str(attr(amount, "currency") or "USD")
    try:
        return f"{currency} {int(str(value)) / 100:.2f}"
    except ValueError:
        return f"{currency} {value}"


class SessionFollower:
    """One follow thread for one session."""

    def __init__(
        self,
        client: Callable[[], Any],
        session_id: str,
        *,
        trace: Any = None,
        log: Optional[logging.Logger] = None,
        run_open: Callable[[str], bool] = lambda _sid: True,
        linger_sec: float = 60.0,
        retry_sec: float = 3.0,
        stream_timeout: float = 900.0,
        cursor: str = "",
        on_cursor: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._client = client
        self.session_id = session_id
        self.trace = trace
        self.log = log or logging.getLogger("ClaudeCloudFactory.runtime")
        self.suffix = suffix(session_id)
        self._run_open = run_open
        self.linger_sec = float(linger_sec)
        self.retry_sec = float(retry_sec)
        self.stream_timeout = float(stream_timeout)
        self.seen: set[str] = set()
        # Id of the last event written to the trace, kept by the caller so a
        # restart resumes after it instead of writing the whole history again.
        self.cursor = str(cursor or "")
        self._on_cursor = on_cursor
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._stream: Any = None
        self._lock = threading.Lock()
        self._linger: Optional[threading.Timer] = None
        self._last_error = ""

    # --- lifecycle ---

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.alive:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name=f"claude-follow-{self.suffix}", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._cancel_linger()
        with self._lock:
            stream = self._stream
        closer = getattr(stream, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # noqa: BLE001 - already closed
                pass

    def join(self, timeout: float = 5.0) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def refresh(self, run_open: Callable[[str], bool]) -> None:
        self._run_open = run_open

    # --- loop ---

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._run_open(self.session_id):
                break
            try:
                self._connect_once()
            except Exception as exc:  # noqa: BLE001 - a dead stream is not a failed order
                self._note_error(exc)
            if self._stop.wait(self.retry_sec):
                break
        self._cancel_linger()

    def _connect_once(self) -> None:
        client = self._client()
        # Stream first, history second, dedupe by id: the documented pattern.
        stream = client.beta.sessions.events.stream(
            self.session_id, timeout=self.stream_timeout
        )
        with stream as opened:
            with self._lock:
                self._stream = opened
            try:
                history = client.beta.sessions.events.list(
                    self.session_id, order="asc", limit=1000
                )
                events = list(history)
                ids = [str(attr(e, "id") or "") for e in events]
                if self.cursor and self.cursor in ids:
                    cut = ids.index(self.cursor) + 1
                    self.seen.update(i for i in ids[:cut] if i)
                    events = events[cut:]
                for event in events:
                    if self._stop.is_set():
                        return
                    self.handle(event)
                for event in opened:
                    if self._stop.is_set():
                        return
                    self.handle(event)
            finally:
                with self._lock:
                    self._stream = None

    def _note_error(self, exc: BaseException) -> None:
        text = one_line(exc)
        if text == self._last_error:
            self.log.debug("%s stream %s", self.suffix, text)
            return
        self._last_error = text
        self._say(logging.WARNING, f"stream {text}")
        self._trace("stream_error", error=str(exc))

    # --- linger: stop following a session that has gone quiet ---

    def _arm_linger(self) -> None:
        self._cancel_linger()
        timer = threading.Timer(self.linger_sec, self.stop)
        timer.daemon = True
        self._linger = timer
        timer.start()

    def _cancel_linger(self) -> None:
        timer, self._linger = self._linger, None
        if timer is not None:
            timer.cancel()

    # --- events ---

    def handle(self, event: Any) -> None:
        """One event to the trace and the session log. Duplicates are dropped."""
        event_id = str(attr(event, "id") or "")
        if event_id:
            if event_id in self.seen:
                return
            self.seen.add(event_id)
        kind = str(attr(event, "type") or "")
        self._handle(kind, event, event_id)
        if event_id:
            self.cursor = event_id
            if self._on_cursor is not None:
                try:
                    self._on_cursor(event_id)
                except Exception:  # noqa: BLE001 - the cursor is an optimisation
                    pass

    def _handle(self, kind: str, event: Any, event_id: str) -> None:
        if kind == "agent.message":
            self._trace("assistant", text=text_of(attr(event, "content")), event_id=event_id)
        elif kind == "agent.thinking":
            # Progress signal only: the event carries no thinking text.
            self._trace("thinking", text="", event_id=event_id)
        elif kind in ("agent.tool_use", "agent.mcp_tool_use"):
            self._tool_use(kind, event, event_id)
        elif kind in ("agent.tool_result", "agent.mcp_tool_result"):
            self._tool_result(kind, event, event_id)
        elif kind == "span.model_request_end":
            self._usage(event, event_id)
        elif kind == "session.usage":
            self._cost(event, event_id)
        elif kind == "session.error":
            error = to_plain(attr(event, "error")) or {}
            message = (
                str(error.get("message") or error.get("type") or error)
                if isinstance(error, dict)
                else str(error)
            )
            self._trace("error", error=error, event_id=event_id)
            self._say(logging.WARNING, f"error {one_line(message)}")
        elif kind.startswith("session.status_"):
            self._status(kind, event, event_id)

    def _tool_use(self, kind: str, event: Any, event_id: str) -> None:
        name = str(attr(event, "name") or "")
        fields: dict[str, Any] = {
            "id": event_id,
            "name": name,
            "input": attr(event, "input") or {},
            "evaluated_permission": attr(event, "evaluated_permission"),
        }
        if kind == "agent.mcp_tool_use":
            fields["mcp_server"] = attr(event, "mcp_server_name")
        self._trace("tool_call", **fields)
        if attr(event, "evaluated_permission") == "ask":
            self._say(logging.WARNING, f"tool {name} is waiting for confirmation")

    def _tool_result(self, kind: str, event: Any, event_id: str) -> None:
        use_id = attr(event, "tool_use_id", "mcp_tool_use_id")
        result = text_of(attr(event, "content"))
        if len(result) > _RESULT_LIMIT:
            result = result[:_RESULT_LIMIT] + f"... [{len(result) - _RESULT_LIMIT} more characters]"
        self._trace(
            "tool_call",
            id=event_id,
            result_for=use_id,
            result=result,
            is_error=bool(attr(event, "is_error")),
        )

    def _usage(self, event: Any, event_id: str) -> None:
        usage = to_plain(attr(event, "model_usage")) or {}
        self._trace("usage", event_id=event_id, **{"model_usage": usage})
        if isinstance(usage, dict):
            self._say(
                logging.INFO,
                "usage input=%s output=%s cache_read=%s cache_write=%s"
                % (
                    usage.get("input_tokens", 0),
                    usage.get("output_tokens", 0),
                    usage.get("cache_read_input_tokens", 0),
                    usage.get("cache_creation_input_tokens", 0),
                ),
            )

    def _cost(self, event: Any, event_id: str) -> None:
        usage = attr(event, "usage")
        cost = attr(usage, "list_cost")
        self._trace(
            "cost",
            event_id=event_id,
            list_cost=to_plain(cost),
            usage=to_plain(usage),
            budget=to_plain(attr(event, "budget")),
        )
        self._say(logging.INFO, f"cost list_cost={money(cost) or '?'}")

    def _status(self, kind: str, event: Any, event_id: str) -> None:
        state = kind[len("session.status_") :]
        fields: dict[str, Any] = {"status": state, "event_id": event_id}
        if state == "idle":
            fields["stop_reason"] = stop_type(event)
        self._trace("status", **fields)
        self._say(
            logging.INFO,
            "status idle (%s)" % fields["stop_reason"] if state == "idle" else f"status {state}",
        )
        if state in ("idle", "terminated"):
            # Quiet from here unless the session starts running again.
            self._arm_linger()
        elif state == "running":
            self._cancel_linger()

    def _trace(self, kind: str, /, **fields: Any) -> None:
        if self.trace is not None:
            self.trace.write(kind, **fields)

    def _say(self, level: int, text: str) -> None:
        self.log.log(level, "%s %s", self.suffix, text)
        if self.trace is not None:
            self.trace.log(text, level=logging.getLevelName(level))
