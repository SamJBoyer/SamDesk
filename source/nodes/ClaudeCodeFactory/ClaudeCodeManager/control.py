"""The canvas side of the agent-control channel (``source/contracts/agent-control.md``).

The only files this reads are the ones the agent-host runner and this process
write inside ``agent-control`` (a volume no agent user can see). It never opens
a path in an agent's workspace. The runner is a separate program: nothing is
imported from it, the two follow the contract.
"""

from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from samdesk_contracts import get_secret

ORDER_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HEARTBEAT_MAX_AGE_SEC = 30.0
TERMINAL = {"exited", "error", "startup_error", "cancelled"}
EVENTS_READ_MAX = 2 * 1024 * 1024
EVENTS_LINE_MAX = 512 * 1024
STDERR_TAIL = 400
# A trace line is JSON nested a few levels; anything deeper is not the CLI's.
MAX_JSON_DEPTH = 64
MARK = b"[redacted]"
_SHAPES = re.compile(
    rb"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{32,}"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def json_depth_exceeds(line: bytes, limit: int = MAX_JSON_DEPTH) -> bool:
    """Whether the JSON in ``line`` nests deeper than ``limit`` (brackets inside strings do not count).

    Checked before ``json.loads``: an agent can write a line of 200,000 ``[`` into
    the CLI's stdout, and parsing it raises ``RecursionError``.
    """
    depth = 0
    in_string = False
    escaped = False
    for char in line:
        if in_string:
            if escaped:
                escaped = False
            elif char == 92:
                escaped = True
            elif char == 34:
                in_string = False
            continue
        if char == 34:
            in_string = True
        elif char in (123, 91):
            depth += 1
            if depth > limit:
                return True
        elif char in (125, 93):
            depth -= 1
    return False


def _variants(secret: str) -> set:
    raw = secret.encode("utf-8")
    out = {raw, urllib.parse.quote(secret, safe="").encode(), urllib.parse.quote_plus(secret).encode()}
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        for pad, lead in ((0, 0), (1, 2), (2, 3)):
            text = encode(b"\0" * pad + raw).decode().rstrip("=")
            core = text[lead : len(text) - 2]
            if len(core) >= 8:
                out.add(core.encode())
    return {item for item in out if len(item) >= 8}


_redactors: dict = {}


def redact_bytes(data: bytes) -> bytes:
    """Remove the canvas's own ``GH_TOKEN`` (exact, base64, URL-encoded) and credential-shaped text.

    The runner already redacts the agent's tokens, which this process never has;
    this is the second line: whatever the agent's output holds, a trace never
    carries a credential, however it got there.
    """
    token = get_secret("GH_TOKEN")
    needles = _redactors.get(token)
    if needles is None:
        needles = sorted(_variants(token), key=len, reverse=True) if len(token) >= 8 else []
        _redactors.clear()
        _redactors[token] = needles
    for needle in needles:
        if needle in data:
            data = data.replace(needle, MARK)
    return _SHAPES.sub(MARK, data)


def redact_text(text: Any) -> str:
    return redact_bytes(str(text).encode("utf-8", errors="replace")).decode("utf-8", errors="replace")


def redact_value(item: Any) -> Any:
    """Decoded JSON with every string, and every key, redacted, recursively.

    Redacting the raw line is not enough: a token written with JSON ``\\uXXXX``
    escapes only becomes the token once parsed.
    """
    if isinstance(item, str):
        return redact_text(item)
    if isinstance(item, dict):
        return {redact_value(key): redact_value(inner) for key, inner in item.items()}
    if isinstance(item, list):
        return [redact_value(inner) for inner in item]
    return item


def agent_text(text: Any, limit: int = 200) -> str:
    """Text that came from the agent, as a label: clipped, no control characters, no credentials."""
    value = _CONTROL.sub("", redact_text(text if text is not None else ""))
    value = " ".join(value.split())
    return value if len(value) <= limit else value[:limit] + "..."


def default_root() -> Path:
    return Path(os.environ.get("SAMDESK_AGENT_CONTROL", "") or "/agent-control")


class AgentControl:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else default_root()
        # Event lines skipped since this object was made (too deep, not JSON, not an object).
        self.skipped = 0

    # --- paths ---

    def _check(self, order_id: str) -> str:
        if not ORDER_ID.match(str(order_id or "")):
            raise ValueError(f"not a valid order id: {str(order_id)[:80]!r}")
        return str(order_id)

    def job_path(self, order_id: str) -> Path:
        return self.root / "jobs" / f"{self._check(order_id)}.json"

    def claimed_path(self, order_id: str) -> Path:
        return self.root / "claimed" / f"{self._check(order_id)}.json"

    def cancel_path(self, order_id: str) -> Path:
        return self.root / "cancel" / self._check(order_id)

    def run_dir(self, order_id: str) -> Path:
        return self.root / "runs" / self._check(order_id)

    # --- the runner ---

    def heartbeat(self) -> Optional[dict]:
        return _read_json(self.root / "heartbeat")

    def heartbeat_age(self) -> Optional[float]:
        beat = self.heartbeat()
        if not beat:
            return None
        try:
            return max(0.0, time.time() - float(beat.get("ts")))
        except (TypeError, ValueError):
            return None

    def runner_alive(self) -> bool:
        age = self.heartbeat_age()
        return age is not None and age <= HEARTBEAT_MAX_AGE_SEC

    def info(self) -> Optional[dict]:
        return _read_json(self.root / "info.json")

    # --- jobs ---

    def launched(self, order_id: str) -> bool:
        """A job file, a claimed job or a run record exists: this order was launched."""
        return (
            self.job_path(order_id).exists()
            or self.claimed_path(order_id).exists()
            or self.run_dir(order_id).exists()
        )

    def write_job(self, order_id: str, job: dict) -> None:
        """Write ``jobs/<id>.json`` atomically, and never for an order already launched."""
        if self.launched(order_id):
            raise FileExistsError(f"order {order_id} already has a job or a run")
        folder = self.root / "jobs"
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".", suffix=".tmp", dir=str(folder))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(job, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            target = self.job_path(order_id)
            # ``link`` fails if the name exists: a second writer cannot replace a job.
            os.link(tmp, target)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def read_job(self, order_id: str) -> Optional[dict]:
        """The job as written (the claimed copy once the runner took it)."""
        return _read_json(self.claimed_path(order_id)) or _read_json(self.job_path(order_id))

    def request_cancel(self, order_id: str) -> None:
        folder = self.root / "cancel"
        folder.mkdir(parents=True, exist_ok=True)
        self.cancel_path(order_id).write_text("", encoding="utf-8")

    # --- runs ---

    def read_state(self, order_id: str) -> Optional[dict]:
        return _read_json(self.run_dir(order_id) / "state.json")

    def read_events(
        self,
        order_id: str,
        offset: int,
        *,
        max_bytes: int = EVENTS_READ_MAX,
        max_line: int = EVENTS_LINE_MAX,
    ) -> tuple[list[dict], int]:
        """Complete event lines after ``offset``, and the new offset.

        Bounded: at most ``max_bytes`` per call, and a line longer than
        ``max_line`` is skipped (the runner caps lines well below that).
        """
        path = self.run_dir(order_id) / "events.jsonl"
        try:
            with path.open("rb") as handle:
                handle.seek(max(0, int(offset)))
                chunk = handle.read(max_bytes)
        except OSError:
            return [], offset
        end = chunk.rfind(b"\n")
        if end < 0:
            # No complete line yet; a line this long will never complete.
            if len(chunk) >= max_bytes:
                return [], offset + len(chunk)
            return [], offset
        events: list[dict] = []
        for raw in chunk[: end + 1].split(b"\n"):
            if not raw:
                continue
            if len(raw) > max_line or not raw.startswith(b"{"):
                self.skipped += 1
                continue
            # Agent output: parse defensively. One bad line is counted and skipped; it
            # never raises out of here, so it can never stop a poll pass.
            try:
                raw = redact_bytes(raw)
                if json_depth_exceeds(raw):
                    self.skipped += 1
                    continue
                value = redact_value(json.loads(raw))
            except Exception:  # noqa: BLE001 - RecursionError, MemoryError, bad JSON, anything
                self.skipped += 1
                continue
            if isinstance(value, dict):
                events.append(value)
            else:
                self.skipped += 1
        return events, offset + end + 1

    def stderr_tail(self, order_id: str) -> str:
        try:
            with (self.run_dir(order_id) / "stderr.log").open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 4096))
                raw = handle.read()
        except OSError:
            return ""
        return agent_text(raw.decode("utf-8", errors="replace"), STDERR_TAIL)


def _read_json(path: Path) -> Optional[dict]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def clip(value: Any, limit: int) -> str:
    text = str(value if value is not None else "")
    return text if len(text) <= limit else text[:limit] + "..."
