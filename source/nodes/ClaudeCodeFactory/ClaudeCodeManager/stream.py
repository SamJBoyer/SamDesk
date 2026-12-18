"""Claude Code ``--output-format stream-json`` events, read for the factory.

One JSON object per line. Shapes checked against the pinned CLI (2.1.351), run
offline against a local mock of the Messages API and with no credential (see the
README and ``tests/fixtures/claude_code``):

* ``{"type":"system","subtype":"init","session_id","model","cwd","tools",...}``
* ``{"type":"system","subtype":"api_retry","error_status":401,"error":...}``
* ``{"type":"assistant","message":{"content":[block,...],"usage":{...}}}`` where a
  block is ``text``, ``thinking`` or ``tool_use`` (``id``, ``name``, ``input``)
* ``{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id",
  "content","is_error"}]}}``
* ``{"duration_api_ms",...,"type":"result","subtype","is_error","result",
  "num_turns","total_cost_usd","usage":{...},"terminal_reason","api_error_status"}``:
  the terminal event, and ``type`` is **not** its first key.
* ``{"type":"rate_limit_event","rate_limit_info":{"status":...}}`` (documented;
  not seen offline)

``translate`` maps an event onto AGENTTRACE records (``kind``, fields): the kinds
the Cursor factories file (``assistant``, ``thinking``, ``tool_call``, ``usage``,
``cost``) plus ``tool_result``, ``init``, ``result``, ``error``, ``rate_limit``.
Large values are clipped: a trace record stays small whatever the agent printed.
Nothing here touches Redis or the disk.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Optional

from ClaudeCodeManager.control import json_depth_exceeds, redact_value

TOOL_RESULT_MAXLEN = 4000
TEXT_MAXLEN = 20000
# One string inside a tool call's input, and the whole input once serialized.
INPUT_STRING_MAXLEN = 2000
INPUT_TOTAL_MAXLEN = 8000

# The CLI's own wording when the subscription's usage limit is hit. Deliberately
# narrow: a GitHub or tool error that merely mentions a "rate limit" is not it.
_USAGE_LIMIT = re.compile(
    r"usage limit|hit your (?:usage )?limit|limit reached|limit will reset"
    r"|(?:5-hour|weekly|daily|monthly|session) limit",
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
        if json_depth_exceeds(text.encode("utf-8", errors="replace")):
            return None
        value = redact_value(json.loads(text))
    except Exception:  # noqa: BLE001 - agent output: RecursionError and the rest are just a skipped line
        return None
    return value if isinstance(value, dict) else None


def looks_like_usage_limit(*texts: Any, status: Any = None) -> bool:
    """Whether the CLI's own message reads as the subscription's usage limit."""
    if status in (429, "429"):
        return True
    return any(_USAGE_LIMIT.search(str(text or "")) for text in texts)


def looks_like_auth_failure(*texts: Any, status: Any = None) -> bool:
    if status in (401, 403, "401", "403"):
        return True
    return any(_AUTH_FAILED.search(str(text or "")) for text in texts)


def result_is_usage_limit(result: Optional[dict]) -> bool:
    """A terminal ``result`` that is the usage limit (and only a ``result``).

    The text is matched only on an error result that ended on an API error, so
    the agent's own final message, however it words things, cannot trip it.
    """
    if not result or not result.get("is_error"):
        return False
    if result.get("api_error_status") in (429, "429"):
        return True
    if result.get("terminal_reason") not in ("api_error", None, ""):
        return False
    return looks_like_usage_limit(result.get("result"))


def result_is_auth_failure(result: Optional[dict]) -> bool:
    if not result or not result.get("is_error"):
        return False
    return looks_like_auth_failure(result.get("result"), status=result.get("api_error_status"))


def clip(text: Any, limit: int) -> str:
    value = str(text if text is not None else "")
    if len(value) <= limit:
        return value
    return value[:limit] + f"... [{len(value) - limit} more characters]"


def clip_value(value: Any, string_limit: int = INPUT_STRING_MAXLEN, total_limit: int = INPUT_TOTAL_MAXLEN) -> Any:
    """``value`` with every long string clipped, and replaced by a preview when still large."""

    def shrink(item: Any, depth: int = 0) -> Any:
        if isinstance(item, str):
            return clip(item, string_limit)
        if depth > 6:
            return clip(json.dumps(item, default=str), 200)
        if isinstance(item, dict):
            return {str(key): shrink(inner, depth + 1) for key, inner in list(item.items())[:60]}
        if isinstance(item, (list, tuple)):
            return [shrink(inner, depth + 1) for inner in list(item)[:60]]
        return item

    small = shrink(value)
    try:
        text = json.dumps(small, default=str)
    except (TypeError, ValueError):
        return clip(small, total_limit)
    if len(text) > total_limit:
        return {"clipped": clip(text, total_limit)}
    return small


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
                        "error": clip(event.get("error"), 300),
                    },
                )
            )
        return out
    if kind == "assistant":
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and str(block.get("text") or "").strip():
                out.append(("assistant", {"text": clip(block.get("text"), TEXT_MAXLEN)}))
            elif btype == "thinking" and str(block.get("thinking") or "").strip():
                out.append(("thinking", {"text": clip(block.get("thinking"), TEXT_MAXLEN)}))
            elif btype == "tool_use":
                out.append(
                    (
                        "tool_call",
                        {
                            "name": clip(block.get("name"), 100),
                            "tool_use_id": clip(block.get("id"), 100),
                            "input": clip_value(block.get("input")),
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
                            "tool_use_id": clip(block.get("tool_use_id"), 100),
                            "is_error": bool(block.get("is_error")),
                            "content": clip(_result_text(block.get("content")), TOOL_RESULT_MAXLEN),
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
                    "text": clip(event.get("result"), TEXT_MAXLEN),
                },
            )
        )
        return out
    if kind == "rate_limit_event":
        info = event.get("rate_limit_info")
        out.append(("rate_limit", clip_value(info if isinstance(info, dict) else {})))
    if kind == "samdesk_truncated":
        out.append(("error", {"stage": "truncated", "bytes": event.get("bytes")}))
    return out


@dataclass
class StreamSummary:
    """The part of a stream the factory acts on, kept across polls.

    ``limit_pending`` is a 429 ``api_retry`` that the run has not got past yet:
    the CLI retries those, so it clears the moment the run produces anything
    else. ``limit_seen`` is the CLI's own ``rate_limit_event`` that was rejected
    (a label, kept). The terminal ``result`` comes from the runner's state, not
    from here.
    """

    session_id: str = ""
    limit_pending: str = ""
    limit_seen: str = ""
    events: int = 0

    def note(self, event: dict[str, Any]) -> None:
        self.events += 1
        kind = str(event.get("type") or "")
        if event.get("session_id") and not self.session_id:
            self.session_id = str(event["session_id"])
        if kind == "system" and event.get("subtype") == "api_retry":
            if event.get("error_status") in (429, "429"):
                self.limit_pending = f"API error 429 on retry {event.get('attempt')}"
            return
        if kind == "rate_limit_event":
            info = event.get("rate_limit_info")
            if isinstance(info, dict) and str(info.get("status") or "").lower() in {
                "rejected",
                "blocked",
                "exceeded",
            }:
                resets = info.get("resetsAt") or info.get("resets_at") or ""
                self.limit_seen = self.limit_seen or (
                    "rate limit rejected" + (f" (resets {resets})" if resets else "")
                )
            return
        if kind in {"assistant", "user"}:
            # The run got past the retries.
            message = event.get("message") if isinstance(event.get("message"), dict) else {}
            if not event.get("error") and message.get("model") != "<synthetic>":
                self.limit_pending = ""

    def as_dict(self) -> dict[str, Any]:
        return {"limit_pending": self.limit_pending, "limit_seen": self.limit_seen}

    @classmethod
    def from_dict(cls, raw: Any) -> "StreamSummary":
        data = raw if isinstance(raw, dict) else {}
        return cls(
            limit_pending=str(data.get("limit_pending") or ""),
            limit_seen=str(data.get("limit_seen") or ""),
        )
