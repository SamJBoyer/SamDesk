"""One JSON-cable packet, and the pull-request log that feeds it.

A packet is ``event``, ``delivery``, and ``body``. ``body`` is the whole
object the sender handed over. The cable keeps the latest packet. This module
does not draw it and does not put it on Redis.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from samdesk_contracts.paths import resolve_logs_root

_FACE_LIMIT = 72


def delivery_log() -> Path:
    """Worktree file of signed ``pull_request`` packets, one JSON object per line."""
    return resolve_logs_root() / "ingress" / "pull-requests.jsonl"


def packet(event: str, delivery: str, body: object) -> dict[str, Any] | None:
    """A pull-request packet, or ``None`` when this delivery is not one.

    ``delivery`` is the id that distinguishes arrivals. A body that is not an
    object is not a packet.
    """
    if str(event or "").strip() != "pull_request":
        return None
    if not isinstance(body, dict):
        return None
    token = str(delivery or "").strip()
    if not token:
        return None
    return {"event": "pull_request", "delivery": token, "body": body}


def packet_from_line(line: str) -> dict[str, Any] | None:
    """One log line as a packet, or ``None`` when the line is not one."""
    text = str(line or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return packet(
        str(data.get("event") or ""),
        str(data.get("delivery") or ""),
        data.get("body"),
    )


def json_at(packet: Mapping[str, Any] | None, path: str) -> Any:
    """Value at a dot path, or ``None`` when a step is missing.

    ``body.pull_request.merged`` can be false. False is a value, not a miss.
    """
    current: Any = packet
    for part in str(path or "").split("."):
        if not part or not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _clip(value: object, limit: int = _FACE_LIMIT) -> str:
    text = " ".join(str("" if value is None else value).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def face(packet: Mapping[str, Any] | None) -> dict[str, str]:
    """Action, number, and title for a node face.

    The delivery id and the pull-request description stay off the face.
    """
    number = json_at(packet, "body.number")
    if number is None:
        number = json_at(packet, "body.pull_request.number")
    return {
        "action": _clip(json_at(packet, "body.action"), 24),
        "number": _clip(number, 12),
        "title": _clip(json_at(packet, "body.pull_request.title")),
    }


def face_line(fields: Mapping[str, str]) -> str:
    """Number and title on one line. An empty packet is an empty line."""
    number = str(fields.get("number") or "").strip()
    title = str(fields.get("title") or "").strip()
    if number and title:
        return _clip(f"{number}  {title}")
    return number or title


def append_packet(path: Path, pkt: Mapping[str, Any]) -> None:
    """Append one packet as a single JSON line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(dict(pkt), ensure_ascii=False)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def store_pull_request(event: str, delivery: str, raw: object, path: Path) -> bool:
    """Append a signed pull-request body. Other events and bad JSON are ignored."""
    if isinstance(raw, (bytes, bytearray)):
        try:
            decoded = json.loads(bytes(raw).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        raw = decoded
    pkt = packet(event, delivery, raw)
    if pkt is None:
        return False
    append_packet(path, pkt)
    return True


def read_appended(path: Path, offset: int) -> tuple[int, list[dict[str, Any]]]:
    """Packets in complete lines after ``offset``.

    A trailing partial line stays unconsumed so a writer can still be appending.
    """
    if not path.is_file():
        return 0, []
    size = path.stat().st_size
    start = offset if 0 <= offset <= size else 0
    with path.open("rb") as handle:
        handle.seek(start)
        raw = handle.read()
    if not raw:
        return start, []
    if not raw.endswith(b"\n"):
        cut = raw.rfind(b"\n")
        if cut < 0:
            return start, []
        raw = raw[: cut + 1]
    packets: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        found = packet_from_line(line.decode("utf-8", errors="replace"))
        if found is not None:
            packets.append(found)
    return start + len(raw), packets


class DeliveryWatch:
    """Follow the log. The first look shows the latest packet and delivers none."""

    def __init__(self) -> None:
        self.offset = 0
        self.primed = False
        self.latest: dict[str, Any] | None = None

    def take(self, path: Path) -> list[dict[str, Any]]:
        """Packets that arrived since the last look.

        The first call records the end of the file and returns nothing, so a
        node that opens onto an existing log does not replay it.
        """
        if not self.primed:
            self.offset, packets = read_appended(path, 0)
            self.primed = True
            self.latest = packets[-1] if packets else None
            return []
        self.offset, packets = read_appended(path, self.offset)
        if packets:
            self.latest = packets[-1]
        return packets


def _text(value: object) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def flat_fields(pkt: Mapping[str, Any] | None) -> dict[str, str]:
    """The pull-request fields a cable carries. The body stays on disk."""
    if not isinstance(pkt, Mapping):
        return {}
    number = json_at(pkt, "body.number")
    if number is None:
        number = json_at(pkt, "body.pull_request.number")
    merged = json_at(pkt, "body.pull_request.merged")
    out: dict[str, str] = {}
    delivery = str(pkt.get("delivery") or "").strip()
    if delivery:
        out["delivery"] = delivery
    action = _text(json_at(pkt, "body.action"))
    if action:
        out["action"] = action
    number_text = _text(number)
    if number_text:
        out["number"] = number_text
    title = _text(json_at(pkt, "body.pull_request.title"))
    if title:
        out["title"] = title
    if isinstance(merged, bool):
        out["merged"] = "true" if merged else "false"
    return out


def packet_path_for(delivery: str) -> Path:
    """File that holds one full packet. The delivery id is the file name."""
    token = "".join(
        ch if ch.isalnum() or ch in "-_" else "_" for ch in str(delivery or "").strip()
    )[:120]
    return resolve_logs_root() / "ingress" / "packets" / f"{token or 'packet'}.json"


def store_packet(pkt: Mapping[str, Any]) -> str:
    """Write ``pkt`` as JSON and return that path."""
    path = packet_path_for(str(pkt.get("delivery") or ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(pkt), ensure_ascii=False), encoding="utf-8")
    return str(path)


def cable_value(pkt: Mapping[str, Any] | None) -> dict[str, str] | None:
    """Flat cable dict for ``pkt``, or ``None`` when it has no delivery id.

    ``None`` means "do not replace the value the producer already holds."
    """
    fields = flat_fields(pkt)
    if "delivery" not in fields or not isinstance(pkt, Mapping):
        return None
    fields["packet_path"] = store_packet(pkt)
    return fields
