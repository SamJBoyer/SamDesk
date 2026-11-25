"""Read a hosted node's face by walking its Dear PyGui items.

No per-node code: everything under ``samdesk::{member_id}`` is visited and
reported by widget type. Every function here calls Dear PyGui, so it runs on
the frame thread (``Engine.call_on_frame``).
"""

from __future__ import annotations

from typing import Any, Iterator, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts.chrome import MUTED, STATUS_COLORS
from samdesk_ui import layout

TEXT_LIMIT = 400
ROW_LIMIT = 50
ITEM_LIMIT = 40

_SKIP = ("mvTooltip", "mvTheme", "mvDragPayload", "mvItemHandlerRegistry")


def kind_of(item: Any) -> str:
    """``mvText`` from ``mvAppItemType::mvText``; ``""`` when the item is gone."""
    try:
        return str(dpg.get_item_type(item)).rsplit("::", 1)[-1]
    except Exception:
        return ""


def alias_of(item: Any) -> str:
    try:
        return str(dpg.get_item_alias(item) or "")
    except Exception:
        return ""


def _config(item: Any) -> dict:
    try:
        return dpg.get_item_configuration(item) or {}
    except Exception:
        return {}


def _children(item: Any) -> list:
    try:
        slots = dpg.get_item_children(item) or {}
    except Exception:
        return []
    out: list = []
    if isinstance(slots, dict):
        for slot in sorted(slots):
            out.extend(slots[slot] or [])
    else:
        out.extend(slots)
    return out


def walk(root: Any) -> Iterator[Any]:
    """Every shown item under ``root``, parents first. Tooltips and themes are skipped."""
    stack = list(reversed(_children(root)))
    while stack:
        item = stack.pop()
        kind = kind_of(item)
        if not kind or kind in _SKIP:
            continue
        if _config(item).get("show") is False:
            continue
        yield item
        stack.extend(reversed(_children(item)))


def _rgb(color: Any) -> Optional[tuple[float, float, float]]:
    """A Dear PyGui color as 0..255 floats, or None when unset / transparent."""
    try:
        values = [float(v) for v in color]
    except (TypeError, ValueError):
        return None
    if len(values) < 3 or any(v < 0 for v in values[:3]):
        return None
    if len(values) >= 4 and values[3] <= 0:
        return None
    if max(values[:4] if len(values) >= 4 else values[:3]) <= 1.0:
        values = [v * 255.0 for v in values]
    return values[0], values[1], values[2]


def tone_of(color: Any) -> str:
    """``success`` / ``failure`` / ``pending`` / ``warning`` / ``off`` for a color.

    Matches by hue, so a lamp dimmed mid-pulse still reads as its status.
    Anything that is not a status color is ``off``.
    """
    rgb = _rgb(color)
    if rgb is None:
        return "off"
    peak = max(rgb)
    if peak < 8:
        return "off"
    unit = [c / peak for c in rgb]

    def distance(reference) -> float:
        top = max(float(c) for c in reference[:3]) or 1.0
        return sum((u - float(c) / top) ** 2 for u, c in zip(unit, reference[:3])) ** 0.5

    best = min(STATUS_COLORS, key=lambda name: distance(STATUS_COLORS[name]))
    if distance(STATUS_COLORS[best]) > 0.18 or distance(MUTED) < distance(STATUS_COLORS[best]):
        return "off"
    return best


def _clip(text: Any) -> str:
    value = str(text if text is not None else "")
    return value if len(value) <= TEXT_LIMIT else value[: TEXT_LIMIT - 1] + "…"


def _suffix(item: Any, prefix: str) -> str:
    alias = alias_of(item)
    head = f"{prefix}::"
    return alias[len(head) :] if alias.startswith(head) else alias


def _tooltip(item: Any) -> str:
    """Text of the layout-kit tooltip on ``item`` (``{tag}::tip``), if any."""
    alias = alias_of(item)
    if not alias:
        return ""
    for tip in (f"{alias}::tip", f"{alias}::hover::tip"):
        if not dpg.does_item_exist(tip):
            continue
        parts = [
            str(dpg.get_value(child) or "")
            for child in _children(tip)
            if kind_of(child) == "mvText"
        ]
        if parts:
            return _clip(" ".join(parts))
    return ""


def _lamp(drawlist: Any, prefix: str) -> Optional[dict[str, str]]:
    for child in _children(drawlist):
        if kind_of(child) != "mvDrawCircle":
            continue
        config = _config(child)
        lamp = {
            "name": _suffix(drawlist, prefix),
            "state": tone_of(config.get("fill") or config.get("color")),
        }
        tip = _tooltip(drawlist)
        if tip:
            lamp["tooltip"] = tip
        return lamp
    return None


def _value(item: Any) -> Any:
    try:
        return dpg.get_value(item)
    except Exception:
        return None


def _row_text(group: Any, prefix: str) -> dict[str, Any]:
    words: list[str] = []
    lamps: list[dict[str, str]] = []
    for item in [group, *walk(group)]:
        kind = kind_of(item)
        if kind == "mvButton":
            label = str(_config(item).get("label") or "").strip()
            if label:
                words.append(label)
        elif kind == "mvText" or kind.startswith("mvInput") or kind == "mvCombo":
            value = str(_value(item) if _value(item) is not None else "").strip()
            if value:
                words.append(value)
        elif kind == "mvDrawlist":
            lamp = _lamp(item, prefix)
            if lamp is not None:
                lamps.append(lamp)
    row: dict[str, Any] = {"text": _clip("  ".join(words))}
    if lamps:
        row["lamps"] = lamps
    return row


def is_well(item: Any) -> bool:
    """True for a ``layout.list_well`` (a registered bordered scroll list)."""
    return kind_of(item) == "mvChildWindow" and alias_of(item) in layout._WELL_INNER


# Status words that stay off the face. The lamp or the multiplexer tooltip
# shows them. ``read_face`` still reports the value as the status line.
_HIDDEN_STATUS = ("status_text", "mark")


def _hidden_status(node_tag: str) -> Optional[dict[str, str]]:
    """The off-face status line, when this node keeps one."""
    for suffix in _HIDDEN_STATUS:
        tag = f"{node_tag}::{suffix}"
        if not dpg.does_item_exist(tag):
            continue
        if _config(tag).get("show") is not False:
            continue
        text = _clip(_value(tag) or "")
        if not text.strip():
            continue
        return {"text": text, "tone": tone_of(_config(tag).get("color"))}
    return None


def read_face(node_tag: str) -> dict[str, Any]:
    """Structured snapshot of the node hosted at ``node_tag``.

    ``title``, ``caption``, ``status`` (text and tone of the status line),
    ``lamps`` (each a word), ``lists`` (each list well's rows as text),
    ``texts``, ``buttons``, ``inputs``, and ``combos``. Lists are capped; a
    ``truncated`` flag says when something was left out.
    """
    face: dict[str, Any] = {
        "hosted": bool(dpg.does_item_exist(node_tag)),
        "title": "",
        "caption": "",
        "status": {"text": "", "tone": "off"},
        "lamps": [],
        "lists": [],
        "texts": [],
        "buttons": [],
        "inputs": [],
        "combos": [],
        "truncated": False,
    }
    if not face["hosted"]:
        return face
    face["title"] = " ".join(str(_config(node_tag).get("label") or "").split())
    caption = f"{node_tag}::caption"
    in_well: set = set()
    pin_labels: set = set()
    status_found = False

    def capped(key: str, entry: Any) -> None:
        if len(face[key]) >= ITEM_LIMIT:
            face["truncated"] = True
            return
        face[key].append(entry)

    for item in walk(node_tag):
        if item in in_well:
            in_well.update(_children(item))
            continue
        kind = kind_of(item)
        suffix = _suffix(item, node_tag)
        if alias_of(item) == caption:
            words = [str(_value(c) or "") for c in _children(item) if kind_of(c) == "mvText"]
            face["caption"] = " ".join(" ".join(words).split())
            in_well.update(_children(item))
            continue
        if kind == "mvNodeAttribute":
            meta = dpg.get_item_user_data(item)
            if isinstance(meta, dict) and meta.get("role") in ("in", "out"):
                # A pin: its children are the pin's own label, not face text.
                pin_labels.update(_children(item))
            continue
        if item in pin_labels:
            continue
        if is_well(item):
            rows = []
            children = [c for c in _children(item) if kind_of(c) and kind_of(c) not in _SKIP]
            for child in children[:ROW_LIMIT]:
                if _config(child).get("show") is False:
                    continue
                row = _row_text(child, node_tag)
                if row["text"] or row.get("lamps"):
                    rows.append(row)
            entry = {"name": suffix, "rows": rows}
            if len(children) > ROW_LIMIT:
                entry["truncated"] = True
                face["truncated"] = True
            capped("lists", entry)
            in_well.update(_children(item))
            continue
        if kind == "mvText":
            text = _clip(_value(item) or "")
            if not text.strip():
                continue
            tone = tone_of(_config(item).get("color"))
            if not status_found and "status" in suffix:
                face["status"] = {"text": text, "tone": tone}
                status_found = True
            capped("texts", {"name": suffix, "text": text, "tone": tone})
        elif kind == "mvDrawlist":
            lamp = _lamp(item, node_tag)
            if lamp is not None:
                capped("lamps", lamp)
        elif kind == "mvButton":
            config = _config(item)
            entry = {
                "name": suffix,
                "label": _clip(config.get("label") or ""),
                "enabled": bool(config.get("enabled", True)),
            }
            tip = _tooltip(item)
            if tip:
                entry["tooltip"] = tip
            capped("buttons", entry)
        elif kind == "mvCombo":
            items = [str(i) for i in (_config(item).get("items") or [])]
            entry = {"name": suffix, "value": _clip(_value(item) or ""), "items": items[:ITEM_LIMIT]}
            if len(items) > ITEM_LIMIT:
                entry["truncated"] = True
            capped("combos", entry)
        elif kind.startswith("mvInput") or kind.startswith("mvSlider") or kind == "mvCheckbox":
            value = _value(item)
            capped(
                "inputs",
                {"name": suffix, "value": _clip(value) if isinstance(value, str) else value},
            )
    if not status_found:
        hidden = _hidden_status(node_tag)
        if hidden is not None:
            face["status"] = hidden
            status_found = True
    if not status_found and face["texts"]:
        # A node with one line of text and no tag called "status": that line is its status.
        first = face["texts"][0]
        face["status"] = {"text": first["text"], "tone": first["tone"]}
    return face


def read_pins(node_tag: str) -> list[dict[str, str]]:
    """The pins built on a hosted node: ``name``, ``kind``, ``role``, and the pin's ``tag``."""
    pins: list[dict[str, str]] = []
    if not dpg.does_item_exist(node_tag):
        return pins
    for item in _children(node_tag):
        if kind_of(item) != "mvNodeAttribute":
            continue
        meta = dpg.get_item_user_data(item)
        if not isinstance(meta, dict) or meta.get("role") not in ("in", "out"):
            continue
        pins.append(
            {
                "name": str(meta.get("name") or ""),
                "kind": str(meta.get("kind") or ""),
                "role": str(meta.get("role") or ""),
                "tag": alias_of(item),
            }
        )
    return pins
