"""The canvas side of the agent-control channel (``source/contracts/agent-control.md``).

The only files this reads are the ones the agent-host runner and this process
write inside ``agent-control`` (a volume no agent user can see). It never opens
a path in an agent's workspace. The runner is a separate program: nothing is
imported from it, the two follow the contract.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

ORDER_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HEARTBEAT_MAX_AGE_SEC = 30.0
TERMINAL = {"exited", "error", "startup_error", "cancelled"}
EVENTS_READ_MAX = 2 * 1024 * 1024
EVENTS_LINE_MAX = 512 * 1024
STDERR_TAIL = 400


def default_root() -> Path:
    return Path(os.environ.get("SAMDESK_AGENT_CONTROL", "") or "/agent-control")


class AgentControl:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else default_root()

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
            if not raw or len(raw) > max_line or not raw.startswith(b"{"):
                continue
            try:
                value = json.loads(raw)
            except ValueError:
                continue
            if isinstance(value, dict):
                events.append(value)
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
        return " ".join(raw.decode("utf-8", errors="replace").split())[-STDERR_TAIL:]


def _read_json(path: Path) -> Optional[dict]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def clip(value: Any, limit: int) -> str:
    text = str(value if value is not None else "")
    return text if len(text) <= limit else text[:limit] + "..."
