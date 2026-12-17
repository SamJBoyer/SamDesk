"""Live typed cables on the SamDesk node editor."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui.cables import (
    ADDRESSING_KINDS,
    EvaluateFn,
    ZoomFn,
    Zoomable,
    kinds_compatible,
    orient_ends,
    pin_is_live,
    pin_tag,
    split_pin_tag,
)
from samdesk_contracts.chrome import (
    COLOR,
    COMMAND,
    GATE,
    REPO,
    SIGNAL,
    TARGET,
    WORK,
    as_rgb,
    mix_rgba,
    scale_rgb,
)
from samdesk_contracts.graph_file import LEGACY_PIN_NAMES
from samdesk_ui.layout import _box_height

from samdesk_canvas.board.samdesk_member import hosted_node_tag
from samdesk_canvas.board.zoom import scaled_size

log = logging.getLogger("samdesk.canvas")

NODE_EDITOR = "graph_editor"


# A saved end whose pin is gone seats on the pin that replaced it (shared with
# graph runners: ``samdesk_contracts.graph_file.LEGACY_PIN_NAMES``).
_SEAT_ON = LEGACY_PIN_NAMES


def _saved_pin(end: dict, default_role: str) -> str:
    """Pin tag for a saved cable end.

    A WHY end, and a WHATWHY end, seat on WORK_ORDER. A WHERE end seats on
    TASK. A pin named wildcard, and a clock pin named poll, seat on WHEN.
    A pin named git, and a pin named gh, seat on REPO.
    """
    host = hosted_node_tag(str(end.get("member_id") or ""))
    name = str(end.get("name") or "")
    role = str(end.get("role") or default_role)
    tag = pin_tag(host, name, role)
    if dpg.does_item_exist(tag):
        return tag
    seated = _SEAT_ON.get(name)
    if seated is None:
        return tag
    renamed = pin_tag(host, seated, role)
    if dpg.does_item_exist(renamed):
        return renamed
    return tag


_KIND_COLOR = {
    "signal": SIGNAL,
    "color": COLOR,
    "gate": GATE,
    "work": WORK,
    "why": WORK,
    "work_order": WORK,
    "task": WORK,
    "model": COLOR,
    "repo": REPO,
    "target": TARGET,
    "command": COMMAND,
    "folder": SIGNAL,
    "json": COLOR,
    "when": GATE,
}

# String cables: lit while the latest value is non-empty. Each keeps its accent.
_STRING_KINDS = {
    "model": COLOR,
    "repo": REPO,
    "target": TARGET,
    "command": COMMAND,
}

# Discrete cables: emitting on the output calls the input's bound method.
_PULSE_KINDS = frozenset({"when"})
# Cables that carry a name (a folder grant): lit while it is set.
# A repo URL is a string cable (``_STRING_KINDS``).
_NAME_KINDS = frozenset({"folder"})


@dataclass
class Link:
    item: int | str
    src: str
    dst: str
    kind: str
    theme: int | str
    color_item: int | str
    hover_item: int | str


@dataclass
class MemberHooks:
    evaluate: EvaluateFn | None = None
    apply_zoom: ZoomFn | None = None
    zoomable: Zoomable = field(default_factory=list)


@dataclass
class CableGraph:
    """Pin values, typed links, and per-member evaluate / zoom hooks."""

    zoom: float = 1.0
    clock: float = 0.0
    links: dict = field(default_factory=dict)
    incoming: dict = field(default_factory=dict)
    outgoing: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)
    hooks: dict[str, MemberHooks] = field(default_factory=dict)
    pin_themes: dict = field(default_factory=dict)
    pulse_handlers: dict = field(default_factory=dict)
    json_handlers: dict = field(default_factory=dict)
    last_note: str = "drag a pin · cables are typed"
    editor: str = NODE_EDITOR
    # DisplayEngine.on_delink: widget delete plus the graph model. Unset
    # falls back to ``on_delink`` (the widget half only).
    host_delink: Optional[Callable[..., Any]] = None
    graph_path: Optional[Callable[[], Any]] = None
    _emitting: set = field(default_factory=set)
    # Worker threads (Redis listeners in TaskStage and Switch) must not walk the
    # live link dicts or call Dear PyGui. Addressing cables publish an immutable
    # copy of their inputs here as soon as they are seated or cut, and ``tick``
    # publishes again so a vanished widget drops out. Off-thread readers get
    # that copy. A one-frame lag drops a WORK order: the listener consumes it
    # once and faults when the copy is still empty.
    _frame_thread: Optional[int] = None
    _inputs_snapshot: dict = field(default_factory=dict)
    _publishing_snapshot: bool = False

    def graph_name(self) -> str:
        """Stem of the open graph file, stamped on WORK orders."""
        if self.graph_path is None:
            return ""
        return Path(str(self.graph_path())).stem

    def ensure_themes(self) -> None:
        if self.pin_themes:
            return
        self.pin_themes["signal"] = self._pin_theme(SIGNAL)
        self.pin_themes["color"] = self._pin_theme(COLOR)
        self.pin_themes["gate"] = self._pin_theme(GATE)
        self.pin_themes["work"] = self._pin_theme(WORK)
        self.pin_themes["why"] = self._pin_theme(WORK)
        self.pin_themes["work_order"] = self._pin_theme(WORK)
        self.pin_themes["task"] = self._pin_theme(WORK)
        self.pin_themes["model"] = self._pin_theme(COLOR)
        self.pin_themes["repo"] = self._pin_theme(REPO)
        self.pin_themes["target"] = self._pin_theme(TARGET)
        self.pin_themes["command"] = self._pin_theme(COMMAND)
        self.pin_themes["folder"] = self._pin_theme(SIGNAL)
        self.pin_themes["json"] = self._pin_theme(COLOR)
        self.pin_themes["when"] = self._pin_theme(GATE)

    def _pin_theme(self, color):
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvAll):
                dpg.add_theme_color(
                    dpg.mvNodeCol_Pin, color, category=dpg.mvThemeCat_Nodes
                )
                dpg.add_theme_color(
                    dpg.mvNodeCol_PinHovered,
                    scale_rgb(color, 1.25),
                    category=dpg.mvThemeCat_Nodes,
                )
        return theme

    def pin_theme(self, kind: str):
        self.ensure_themes()
        theme = self.pin_themes.get(kind)
        if theme is None:
            theme = self._pin_theme(_KIND_COLOR.get(kind, SIGNAL))
            self.pin_themes[kind] = theme
        return theme

    def write(self, pin: str, value: Any) -> None:
        self.values[pin] = value

    def connected(self, dst: str) -> bool:
        return bool(self.incoming.get(dst))

    def read(self, dst: str, default: Any) -> Any:
        src = self._output_of(dst)
        if src is None:
            return default
        return self.values.get(src, default)

    def work_inputs(self, src_pin: str) -> list[dict[str, str]]:
        """Addressed inputs cabled from ``src_pin``. Kept for older callers."""
        return self.addressed_inputs(src_pin)

    def _on_frame_thread(self) -> bool:
        frame = self._frame_thread
        return frame is None or frame == threading.get_ident()

    def addressed_inputs(self, src_pin: str) -> list[dict[str, str]]:
        """WORK_ORDER / TASK / WORK inputs cabled from ``src_pin``: member id + graphtype.

        Off the frame thread this is the copy last published by a cable change
        or by ``tick``. It is never a walk of the live link dicts.
        """
        if not self._on_frame_thread():
            return [dict(input) for input in self._inputs_snapshot.get(src_pin, ())]
        return self._live_addressed_inputs(src_pin)

    def _live_addressed_inputs(self, src_pin: str) -> list[dict[str, str]]:
        from samdesk_ui.cables import member_id_from_pin

        out: list[dict[str, str]] = []
        for item in list(self.outgoing.get(src_pin, [])):
            link = self.links.get(item)
            if link is None or link.kind not in ADDRESSING_KINDS:
                continue
            # A vanished widget must not keep publishing. The record is stale.
            if not dpg.does_item_exist(item):
                self._forget_link(item)
                continue
            meta = {}
            if dpg.does_item_exist(link.dst):
                meta = dpg.get_item_user_data(link.dst) or {}
            input_id = member_id_from_pin(str(link.dst))
            if not input_id:
                continue
            out.append(
                {
                    "input_id": input_id,
                    "graphtype": str(meta.get("node") or ""),
                }
            )
        return out

    def _output_of(self, dst: str):
        items = self.incoming.get(dst) or ()
        if not items:
            return None
        link = self.links.get(items[0])
        return None if link is None else link.src

    def _has_pair(self, src: str, dst: str) -> bool:
        for item in list(self.incoming.get(dst) or ()):
            link = self.links.get(item)
            if link is None or link.src != src:
                continue
            if not dpg.does_item_exist(item):
                self._forget_link(item)
                continue
            return True
        return False

    def attach(
        self,
        key: str,
        *,
        evaluate: EvaluateFn | None = None,
        apply_zoom: ZoomFn | None = None,
        zoomable: Zoomable | None = None,
    ) -> None:
        self.hooks[key] = MemberHooks(
            evaluate=evaluate,
            apply_zoom=apply_zoom,
            zoomable=list(zoomable or ()),
        )

    def detach(self, key: str) -> None:
        self.hooks.pop(key, None)
        self.forget_node(key)

    def bind_when(self, pin: str, handler) -> None:
        """Call ``handler`` when a WHEN output emits into ``pin``."""
        self.pulse_handlers[str(pin)] = handler

    def bind_json(self, pin: str, handler) -> None:
        """Call ``handler(packet)`` when a JSON output delivers into ``pin``."""
        self.json_handlers[str(pin)] = handler

    def deliver(self, pin: str, packet: Any) -> None:
        """Store one JSON packet and call every cabled input with its own copy.

        A packet needs a ``delivery`` id. Without one, nothing is stored and
        no input is called. Re-entry on the same output is ignored.
        """
        import copy

        if not isinstance(packet, dict):
            return
        delivery = str(packet.get("delivery") or "").strip()
        if not delivery:
            return
        body = packet.get("body")
        stored = {
            "event": str(packet.get("event") or ""),
            "delivery": delivery,
            "body": body if isinstance(body, dict) else {},
        }
        src = str(pin)
        if src in self._emitting:
            return
        self.values[src] = stored
        self._emitting.add(src)
        try:
            for item in list(self.outgoing.get(src, ())):
                link = self.links.get(item)
                if link is None or link.kind != "json":
                    continue
                handler = self.json_handlers.get(str(link.dst))
                if handler is None:
                    continue
                try:
                    handler(copy.deepcopy(stored))
                except Exception:
                    log.exception("json handler failed for %s", link.dst)
        finally:
            self._emitting.discard(src)

    def flash(self, pin: str) -> None:
        """Light the cables out of ``pin`` for a WHEN that already happened elsewhere.

        The viewer's answer to a runner's ``when`` event: the runner has
        delivered the pulse, so no input handler runs here (``emit`` would run
        them, and a board's WHEN action would run twice).
        """
        self.values[str(pin)] = 1.0

    def emit(self, pin: str) -> None:
        """Fire a WHEN pulse from ``pin`` into every cabled input.

        Re-entry on the same output in one cascade is ignored so a node cannot
        recurse into itself if its output is patched back to its input.
        """
        src = str(pin)
        self.values[src] = 1.0
        if src in self._emitting:
            return
        self._emitting.add(src)
        try:
            for item in list(self.outgoing.get(src, ())):
                link = self.links.get(item)
                if link is None or link.kind not in _PULSE_KINDS:
                    continue
                handler = self.pulse_handlers.get(str(link.dst))
                if handler is None:
                    continue
                try:
                    handler()
                except Exception:
                    log.exception("%s handler failed for %s", link.kind, link.dst)
        finally:
            self._emitting.discard(src)

    def pin_id(self, item) -> str:
        if isinstance(item, str):
            return item
        alias = dpg.get_item_alias(item)
        return alias or str(item)

    def on_link(self, sender, app_data) -> str | None:
        try:
            a, b = app_data
        except (TypeError, ValueError):
            return "blocked — connect an output to an input"
        src, dst = self.pin_id(a), self.pin_id(b)
        if not (dpg.does_item_exist(src) and dpg.does_item_exist(dst)):
            note = "blocked — pin missing"
            self.last_note = note
            return note
        src_meta = dpg.get_item_user_data(src)
        dst_meta = dpg.get_item_user_data(dst)
        oriented = orient_ends(src, dst, src_meta, dst_meta)
        if oriented is None:
            note = "blocked — connect an output to an input"
            self.last_note = note
            return note
        src, dst, src_meta, dst_meta = oriented
        # A dark multiplexer position uses the same refusal as a kind mismatch.
        if (
            not pin_is_live(src_meta)
            or not pin_is_live(dst_meta)
            or not kinds_compatible(src_meta, dst_meta)
        ):
            note = (
                f"blocked — {src_meta.get('kind')} cannot feed a "
                f"{dst_meta.get('kind')} pin"
            )
            self.last_note = note
            return note
        # A work input keeps every output. Each cable means that output can
        # publish a contract here, so another cable stays beside the rest.
        # The same pair does not stack: a second drag leaves the live cable.
        kind = str(src_meta["kind"])
        ends = (
            f"{src_meta.get('node')}.{src_meta.get('name')}  →  "
            f"{dst_meta.get('node')}.{dst_meta.get('name')}"
        )
        if kind in ADDRESSING_KINDS and self._has_pair(src, dst):
            note = f"already linked  {ends}"
            self.last_note = note
            return note
        if kind not in ADDRESSING_KINDS and self.incoming.get(dst):
            self._drop_link_to(dst)
        self._make_link(src, dst, kind)
        note = f"linked  {ends}"
        self.last_note = note
        return note

    def on_delink(self, sender, app_data) -> str:
        self._forget_link(app_data)
        if dpg.does_item_exist(app_data):
            dpg.delete_item(app_data)
        self.last_note = "cable cut"
        return self.last_note

    def cut_cables_on(self, pins) -> int:
        """Delete every cable on ``pins``, through the canvas delete path.

        ``host_delink`` is ``DisplayEngine.on_delink`` (widget, model, status).
        Without it, this is the widget half only.
        """
        wanted = {str(pin) for pin in pins}
        items = [
            item
            for item, link in list(self.links.items())
            if str(link.src) in wanted or str(link.dst) in wanted
        ]
        cutter = self.host_delink if self.host_delink is not None else self.on_delink
        for item in items:
            cutter(self.editor, item)
        return len(items)

    def _make_link(self, src, dst, kind: str) -> None:
        item = dpg.add_node_link(src, dst, parent=self.editor)
        theme, color_item, hover_item = self._live_link_theme(kind)
        dpg.bind_item_theme(item, theme)
        link = Link(
            item=item,
            src=src,
            dst=dst,
            kind=kind,
            theme=theme,
            color_item=color_item,
            hover_item=hover_item,
        )
        self.links[item] = link
        self.incoming.setdefault(dst, []).append(item)
        self.outgoing.setdefault(src, []).append(item)
        if kind in ADDRESSING_KINDS:
            self._publish_inputs_snapshot()

    def _live_link_theme(self, kind: str):
        base = _KIND_COLOR[kind]
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvAll):
                color_item = dpg.add_theme_color(
                    dpg.mvNodeCol_Link, base, category=dpg.mvThemeCat_Nodes
                )
                hover_item = dpg.add_theme_color(
                    dpg.mvNodeCol_LinkHovered,
                    scale_rgb(base, 1.2),
                    category=dpg.mvThemeCat_Nodes,
                )
                dpg.add_theme_color(
                    dpg.mvNodeCol_LinkSelected,
                    (255, 255, 255, 255),
                    category=dpg.mvThemeCat_Nodes,
                )
        return theme, color_item, hover_item

    def _drop_link_to(self, dst) -> None:
        for item in list(self.incoming.get(dst) or ()):
            self._forget_link(item)
            if dpg.does_item_exist(item):
                dpg.delete_item(item)

    def _forget_link(self, item) -> None:
        link = self.links.pop(item, None)
        if not link:
            return
        kind = link.kind
        items = self.incoming.get(link.dst)
        if items:
            if item in items:
                items.remove(item)
            if not items:
                self.incoming.pop(link.dst, None)
        outs = self.outgoing.get(link.src, [])
        if item in outs:
            outs.remove(item)
        if dpg.does_item_exist(link.theme):
            dpg.delete_item(link.theme)
        if kind in ADDRESSING_KINDS:
            self._publish_inputs_snapshot()

    def clear_links(self) -> str:
        """Delete every live link widget and its theme; drop link bookkeeping."""
        for item in list(self.links):
            self._forget_link(item)
            if dpg.does_item_exist(item):
                dpg.delete_item(item)
        self.links.clear()
        self.incoming.clear()
        self.outgoing.clear()
        self.last_note = "canvas unplugged"
        return self.last_note

    def forget_node(self, node_tag: str) -> None:
        prefix = f"{node_tag}::"
        for item, link in list(self.links.items()):
            if str(link.src).startswith(prefix) or str(link.dst).startswith(prefix):
                self._forget_link(item)
                if dpg.does_item_exist(item):
                    dpg.delete_item(item)
        for pin in list(self.values):
            if str(pin).startswith(prefix):
                self.values.pop(pin, None)
        for pin in list(self.pulse_handlers):
            if str(pin).startswith(prefix):
                self.pulse_handlers.pop(pin, None)
        for pin in list(self.json_handlers):
            if str(pin).startswith(prefix):
                self.json_handlers.pop(pin, None)

    def export_connections(self) -> list[dict]:
        """Snapshot live cables as graph ``connections`` records."""
        records: list[dict] = []
        for link in list(self.links.values()):
            src = split_pin_tag(str(link.src))
            dst = split_pin_tag(str(link.dst))
            if src is None or dst is None:
                continue
            records.append(
                {
                    "src": {
                        "member_id": src[0],
                        "name": src[1],
                        "role": src[2],
                    },
                    "dst": {
                        "member_id": dst[0],
                        "name": dst[1],
                        "role": dst[2],
                    },
                    "kind": link.kind,
                }
            )
        records.sort(
            key=lambda rec: (
                str(rec["src"]["member_id"]),
                str(rec["src"]["name"]),
                str(rec["dst"]["member_id"]),
                str(rec["dst"]["name"]),
            )
        )
        return records

    def restore_connections(self, records: list) -> int:
        """Seat saved cables. Skips ends whose pins are not on the board."""
        seated = 0
        for rec in records or ():
            src_end = rec.get("src") or {}
            dst_end = rec.get("dst") or {}
            src = _saved_pin(src_end, "out")
            dst = _saved_pin(dst_end, "in")
            if not (dpg.does_item_exist(src) and dpg.does_item_exist(dst)):
                log.warning("Skipping saved cable %s → %s (pin missing)", src, dst)
                continue
            self.on_link(self.editor, (src, dst))
            if self.connected(dst):
                seated += 1
        if records:
            self.last_note = (
                f"{seated} cable(s) seated"
                if seated
                else "no saved cables to seat"
            )
        return seated

    def apply_zoom_hooks(self, zoom: float) -> None:
        for hooks in self.hooks.values():
            for tag, width, height in hooks.zoomable:
                if not dpg.does_item_exist(tag):
                    continue
                kwargs: dict[str, int] = {"width": scaled_size(width, zoom)}
                if height is not None:
                    kwargs["height"] = _box_height(height, zoom)
                dpg.configure_item(tag, **kwargs)
            if hooks.apply_zoom is not None:
                try:
                    hooks.apply_zoom(zoom)
                except Exception:
                    log.exception("apply_zoom failed")

    def tick(self, dt: float) -> None:
        self._frame_thread = threading.get_ident()
        self.clock += dt
        self._decay_pulses(dt)
        for key, hooks in list(self.hooks.items()):
            if hooks.evaluate is None:
                continue
            try:
                hooks.evaluate(dt)
            except Exception:
                log.exception("node %s failed", key)
        self.paint_links()
        self._publish_inputs_snapshot()

    def _publish_inputs_snapshot(self) -> None:
        """Swap in a new input copy for worker threads.

        ``_live_addressed_inputs`` may drop a dead widget, which forgets the
        link and publishes again. The inner call returns; the outer one
        writes the copy after that drop.
        """
        if self._publishing_snapshot:
            return
        self._publishing_snapshot = True
        try:
            snapshot: dict[str, tuple[dict[str, str], ...]] = {}
            for src_pin, items in list(self.outgoing.items()):
                if not any(
                    (link := self.links.get(item)) is not None
                    and link.kind in ADDRESSING_KINDS
                    for item in items
                ):
                    continue
                snapshot[src_pin] = tuple(self._live_addressed_inputs(src_pin))
            # One reference swap; a reader sees the old map or the new one.
            self._inputs_snapshot = snapshot
        finally:
            self._publishing_snapshot = False

    def _decay_pulses(self, dt: float) -> None:
        fade = dt / 0.16
        for pin, value in list(self.values.items()):
            text = str(pin)
            if not text.endswith("when.out"):
                continue
            try:
                mag = float(value or 0.0)
            except (TypeError, ValueError):
                continue
            nxt = mag - fade
            if nxt <= 0.0:
                self.values[pin] = 0.0
            else:
                self.values[pin] = nxt

    def paint_links(self) -> None:
        from samdesk_contracts.chrome import clamp

        for link in list(self.links.values()):
            value = self.values.get(link.src)
            if link.kind == "signal":
                mag = clamp(abs(float(value or 0.0)))
                color = mix_rgba(scale_rgb(SIGNAL, 0.35), SIGNAL, 0.25 + 0.75 * mag)
            elif link.kind == "gate":
                on = 1.0 if (value or 0) > 0.5 else 0.0
                color = mix_rgba(scale_rgb(GATE, 0.28), GATE, on)
            elif link.kind in ADDRESSING_KINDS:
                color = WORK
            elif link.kind in _STRING_KINDS:
                live = 1.0 if str(value or "").strip() else 0.0
                accent = _STRING_KINDS[link.kind]
                color = mix_rgba(scale_rgb(accent, 0.32), accent, live)
            elif link.kind == "json":
                live = (
                    1.0
                    if isinstance(value, dict) and str(value.get("delivery") or "").strip()
                    else 0.0
                )
                color = mix_rgba(scale_rgb(COLOR, 0.32), COLOR, live)
            elif link.kind in _NAME_KINDS:
                live = 1.0 if str(value or "").strip() else 0.0
                color = mix_rgba(scale_rgb(SIGNAL, 0.32), SIGNAL, live)
            elif link.kind in _PULSE_KINDS:
                try:
                    mag = clamp(abs(float(value or 0.0)))
                except (TypeError, ValueError):
                    mag = 0.0
                color = mix_rgba(scale_rgb(GATE, 0.32), GATE, mag)
            else:
                rgb = value if isinstance(value, tuple) else COLOR
                color = (*as_rgb(rgb), 255)
            if dpg.does_item_exist(link.color_item):
                dpg.set_value(link.color_item, color)
            if dpg.does_item_exist(link.hover_item):
                dpg.set_value(link.hover_item, scale_rgb(color, 1.25))

    def reset(self) -> None:
        """Drop every cable widget, its theme, and bus bookkeeping.

        Link themes are standalone ``dpg.theme`` items (not children of the link).
        ``clear_links`` deletes those. Shared pin themes stay: they are reused
        across switches and recreated by ``ensure_themes`` only when missing.
        Call this while pin items still exist so ``dpg.delete_item`` can find links.
        """
        self.clear_links()
        self.values.clear()
        self.hooks.clear()
        self.pulse_handlers.clear()
        self.json_handlers.clear()
        self._emitting.clear()
        self._inputs_snapshot = {}
        self.clock = 0.0
        self.last_note = "drag a pin · cables are typed"
