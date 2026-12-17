"""Claude Code ``--output-format stream-json`` events, read for the factory.

One JSON object per line on stdout. The shapes below were checked against the
pinned CLI (2.1.351) where the README says so; the rest follow Anthropic's
documented schema and are covered by a synthetic fixture.

* ``{"type":"system","subtype":"init","session_id",...,"model","cwd","tools"}``
* ``{"type":"system","subtype":"api_retry","error_status":401,"error":...}``
* ``{"type":"assistant","message":{"content":[block,...],"usage":{...}}}`` where a
  block is ``text``, ``thinking`` or ``tool_use`` (``id``, ``name``, ``input``)
* ``{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id",...}]}}``
* ``{"type":"result","subtype","is_error","result","num_turns","duration_ms",
  "total_cost_usd","usage":{...},"api_error_status"}`` (always the last event)
* ``{"type":"rate_limit_event","rate_limit_info":{"status":...}}``

``translate`` maps an event onto AGENTTRACE records (``kind``, fields), the kinds
the Cursor factories already file: ``assistant``, ``thinking``, ``tool_call``,
``usage``, ``cost``, plus ``tool_result``, ``init``, ``result`` and ``error``.
Nothing here touches Redis or the disk.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

TOOL_RESULT_MAXLEN = 4000
TEXT_MAXLEN = 20000

_USAGE_LIMIT = re.compile(
    r"usage limit|hit your (?:usage )?limit|limit reached|limit will reset"
    r"|(?:5-hour|weekly|daily|monthly|session) limit|rate[ _-]?limit|too many requests",
    re.IGNORECASE,
)
_AUTH_FAILED = re.compile(
    r"authentication_failed|failed to authenticate|oauth token (?:is )?(?:invalid|expired|revoked)"
    r"|invalid api key|not logged in|please run /login",
    re.IGNORECASE,
)


def parse_line(line: str) -> Optional[dict[str, Any]]:
    """The event on one stdout line, or ``None`` for anything that is not an object."""
    text = str(line or "").strip()
    if not text.startswith("{"):
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def looks_like_usage_limit(*texts: Any, status: Any = None) -> bool:
    """The subscription's usage or rate limit, from what the CLI printed."""
    if status in (429, "429"):
        return True
    return any(_USAGE_LIMIT.search(str(text or "")) for text in texts)


def looks_like_auth_failure(*texts: Any, status: Any = None) -> bool:
    if status in (401, 403, "401", "403"):
        return True
    return any(_AUTH_FAILED.search(str(text or "")) for text in texts)


def _clip(text: Any, limit: int) -> str:
    value = str(text if text is not None else "")
    if len(value) <= limit:
        return value
    return value[:limit] + f"... [{len(value) - limit} more characters]"


def _result_text(content: Any) -> str:
    """A tool_result's content: a string, or a list of ``{"type":"text","text"}`` blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif isinstance(block, dict):
                parts.append(f"[{block.get('type') or 'block'}]")
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return "" if content is None else str(content)


def _usage_fields(usage: Any) -> dict[str, Any]:
    if not isinstance(usage, dict):
        return {}
    keep = (
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    )
    return {name: usage[name] for name in keep if isinstance(usage.get(name), (int, float))}


def translate(event: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """AGENTTRACE records for one stream event, in order."""
    kind = str(event.get("type") or "")
    session = str(event.get("session_id") or "")
    out: list[tuple[str, dict[str, Any]]] = []
    if kind == "system":
        sub = str(event.get("subtype") or "")
        if sub == "init":
            tools = event.get("tools")
            out.append(
                (
                    "init",
                    {
                        "session_id": session,
                        "model": event.get("model"),
                        "cwd": event.get("cwd"),
                        "permission_mode": event.get("permissionMode"),
                        "claude_code_version": event.get("claude_code_version"),
                        "tools": len(tools) if isinstance(tools, list) else 0,
                    },
                )
            )
        elif sub == "api_retry":
            out.append(
                (
                    "error",
                    {
                        "stage": "api_retry",
                        "attempt": event.get("attempt"),
                        "status": event.get("error_status"),
                        "error": event.get("error"),
                    },
                )
            )
        return out
    if kind == "assistant":
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content")
        blocks = content if isinstance(content, list) else []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and str(block.get("text") or "").strip():
                out.append(("assistant", {"text": _clip(block.get("text"), TEXT_MAXLEN)}))
            elif btype == "thinking" and str(block.get("thinking") or "").strip():
                out.append(("thinking", {"text": _clip(block.get("thinking"), TEXT_MAXLEN)}))
            elif btype == "tool_use":
                out.append(
                    (
                        "tool_call",
                        {
                            "name": block.get("name"),
                            "tool_use_id": block.get("id"),
                            "input": block.get("input"),
                        },
                    )
                )
        return out
    if kind == "user":
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                out.append(
                    (
                        "tool_result",
                        {
                            "tool_use_id": block.get("tool_use_id"),
                            "is_error": bool(block.get("is_error")),
                            "content": _clip(_result_text(block.get("content")), TOOL_RESULT_MAXLEN),
                        },
                    )
                )
        return out
    if kind == "result":
        usage = _usage_fields(event.get("usage"))
        if usage:
            out.append(("usage", usage))
        out.append(
            (
                "cost",
                {
                    "total_cost_usd": event.get("total_cost_usd"),
                    "duration_ms": event.get("duration_ms"),
                    "duration_api_ms": event.get("duration_api_ms"),
                    "num_turns": event.get("num_turns"),
                },
            )
        )
        out.append(
            (
                "result",
                {
                    "subtype": event.get("subtype"),
                    "is_error": bool(event.get("is_error")),
                    "terminal_reason": event.get("terminal_reason"),
                    "api_error_status": event.get("api_error_status"),
                    "text": _clip(event.get("result"), TEXT_MAXLEN),
                },
            )
        )
        return out
    if kind == "rate_limit_event":
        info = event.get("rate_limit_info")
        out.append(("rate_limit", dict(info) if isinstance(info, dict) else {}))
    return out


@dataclass
class StreamSummary:
    """What the factory needs to remember about a run's stream."""

    session_id: str = ""
    model: str = ""
    # The terminal ``result`` event, when one was seen.
    result: Optional[dict[str, Any]] = None
    # Set on the first 401/403 ``api_retry`` or an ``authentication_failed`` result.
    auth_failed: bool = False
    # The reason text for a usage or rate limit, when the stream showed one.
    usage_limit: str = ""
    events: int = 0
    notes: list[str] = field(default_factory=list)

    def note(self, event: dict[str, Any]) -> None:
        """Fold one event into the summary."""
        self.events += 1
        kind = str(event.get("type") or "")
        if event.get("session_id") and not self.session_id:
            self.session_id = str(event["session_id"])
        if kind == "system":
            sub = str(event.get("subtype") or "")
            if sub == "init" and event.get("model"):
                self.model = str(event["model"])
            if sub == "api_retry":
                status = event.get("error_status")
                if looks_like_auth_failure(event.get("error"), status=status):
                    self.auth_failed = True
                if looks_like_usage_limit(event.get("error"), status=status):
                    self.usage_limit = self.usage_limit or f"API error {status}: {event.get('error')}"
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info")
            if isinstance(info, dict) and str(info.get("status") or "").lower() in {
                "rejected",
                "blocked",
                "exceeded",
            }:
                resets = info.get("resetsAt") or info.get("resets_at") or ""
                self.usage_limit = self.usage_limit or (
                    "rate limit rejected" + (f" (resets {resets})" if resets else "")
                )
        elif kind == "result":
            self.result = {
                key: event.get(key)
                for key in (
                    "subtype",
                    "is_error",
                    "result",
                    "num_turns",
                    "total_cost_usd",
                    "api_error_status",
                    "terminal_reason",
                )
            }
            text = str(event.get("result") or "")
            status = event.get("api_error_status")
            if event.get("is_error"):
                if looks_like_usage_limit(text, status=status):
                    self.usage_limit = self.usage_limit or text or f"API error {status}"
                if looks_like_auth_failure(text, event.get("api_error"), status=status):
                    self.auth_failed = True


def summarize(events: Iterable[dict[str, Any]]) -> StreamSummary:
    summary = StreamSummary()
    for event in events:
        summary.note(event)
    return summary
