"""The mailbox a signed pull_request delivery uses to reach the canvas.

The host ingress writes it. Git Webhook reads it. Both see the worktree
``metrics/`` directory: the canvas container mounts that checkout, and the
node does not open a socket. Ping and a failed signature never get here.
The body is the GitHub object, not a trimmed line.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from samdesk_contracts.paths import resolve_logs_root

KEEP = 32
LOG_DIRNAME = "ingress"
LOG_FILENAME = "pull-requests.jsonl"
ENV_LOG = "SAMDESK_INGRESS_LOG"

_LOCK = threading.Lock()


def log_path() -> Path:
    """Where the latest pull_request packets are kept, oldest line first."""
    override = (os.environ.get(ENV_LOG) or "").strip()
    if override:
        return Path(override).expanduser()
    return resolve_logs_root() / LOG_DIRNAME / LOG_FILENAME


def delivery_packet(event: str, delivery: str, body: bytes) -> dict[str, Any] | None:
    """The packet for one signed delivery, or ``None`` when it is not a pull_request.

    ``body`` is parsed and stored as the GitHub object. Keys are not dropped.
    A ping, a non-object body, or any other event is not a packet.
    """
    if (event or "").strip() != "pull_request":
        return None
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return {
        "event": "pull_request",
        "delivery": (delivery or "").strip(),
        "body": payload,
    }


def packet_key(packet: dict[str, Any]) -> str:
    """Identity for one packet. A GitHub delivery id, or the packet itself."""
    delivery = str(packet.get("delivery") or "").strip()
    if delivery:
        return delivery
    return json.dumps(packet, sort_keys=True, separators=(",", ":"), default=str)


def _normalize(data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    if data.get("event") != "pull_request":
        return None
    body = data.get("body")
    if not isinstance(body, dict):
        return None
    delivery = data.get("delivery")
    if not isinstance(delivery, str):
        delivery = ""
    return {"event": "pull_request", "delivery": delivery, "body": body}


def _read_lines(path: Path) -> list[dict[str, Any]]:
    """Packets in file order, oldest first. A bad line is skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    packets: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        packet = _normalize(data)
        if packet is not None:
            packets.append(packet)
    return packets


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def append_packet(packet: dict[str, Any], *, path: Path | None = None, keep: int = KEEP) -> None:
    """Append one whole packet. The same delivery id is not stored twice."""
    target = path if path is not None else log_path()
    key = packet_key(packet)
    with _LOCK:
        existing = _read_lines(target)
        if any(packet_key(item) == key for item in existing):
            return
        existing.append(packet)
        kept = existing[-max(1, int(keep)) :]
        body = "\n".join(
            json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in kept
        )
        _atomic_write(target, body + "\n")


def read_packets(path: Path | None = None) -> list[dict[str, Any]]:
    """Recent packets, newest first. Each item is the whole packet."""
    target = path if path is not None else log_path()
    packets = _read_lines(target)
    packets.reverse()
    return packets
