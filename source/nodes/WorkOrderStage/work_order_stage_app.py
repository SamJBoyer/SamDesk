"""Work stage — a repo, a target, and a command leave as one work order.

Each input is a flat string dict. The face reads them every frame. A WHEN
merges them and, when that merge is new, posts one WORK hash on each cabled
task stage. A repeated key is refused. Typing on a producer does not post.

The face says ``unplugged`` when a required pin has no cable, and ``empty``
when the seated dict is ``{}`` or lacks its key.
"""

from __future__ import annotations

import re
import time
from typing import Mapping

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import (
    clear_fe_error,
    log_fe_error,
    redis_connect,
)
from samdesk_contracts.chrome import (
    MUTED,
    PAPER,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_WARN,
    WORK,
    costume_for,
)
from samdesk_contracts.human_gate import normalize_repo_url, parse_github_repo
from samdesk_ui import layout
from samdesk_contracts.cable_value import CableCollision, merge
from samdesk_ui.cables import (
    add_command_pin,
    add_repo_pin,
    add_target_pin,
    add_when_pin,
    add_work_order_pin,
    connected_addressed_inputs,
    connected_command,
    connected_repo,
    connected_target,
    current_graph,
    dispatch_to_connected_inputs,
    pin_tag,
)
from samdesk_contracts.wire.work import WorkUndelivered, WorkUnrouted

# Face words. The wire fields stay repo_url / ref / issue / instructions.
ROLES = ("repo", "target", "command")
WORD_UNPLUGGED = "unplugged"
WORD_EMPTY = "empty"
WORD_WORK = "work_order"
_GAP_WORDS = frozenset({WORD_UNPLUGGED, WORD_EMPTY, ""})
NOTE_NO_INPUT = "no input"
NOTE_REDIS = "redis down"
NOTE_UNDELIVERED = "not delivered"

_ISSUE_HASH = re.compile(r"^#(\d+)$")
_ISSUE_URL = re.compile(
    r"^https?://[^/\s]+/.+/issues/(\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)

# Width follows the longest resting label. A longer value falls back to a
# shorter word; the tooltip keeps the rest. Several gaps say ``waiting``.
_FACE_WORDS = (
    "repo  unplugged",
    "target  unplugged",
    "command  unplugged",
    "repo  empty",
    "target  empty",
    "command  empty",
    "unplugged repo",
    "empty command",
    "blocked — instructions",
    "waiting",
    "acme/widgets",
    "fix the lamp",
    WORD_WORK,
    NOTE_NO_INPUT,
    NOTE_REDIS,
    NOTE_UNDELIVERED,
    "sent 00:00",
)

# Fallback before a font is loaded. build_ui measures the live face.
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    6 * layout.ROW_H
    + 5 * layout.ITEM_SPACING[1]
    + 2 * layout.NODE_PADDING[1]
)

_LIVE: dict[str, "WorkOrderStage"] = {}
_CLEAR = (0, 0, 0, 0)
_ROWS = (
    ("repo", add_repo_pin, "repository url"),
    ("target", add_target_pin, "branch ref, or an issue number"),
    ("command", add_command_pin, "prompt"),
)


def issue_number(target: str) -> str:
    """``#123`` or an issue URL → the number. A branch name → ``""``.

    ``feature/issues/41`` is a branch. Only a ``#`` number, or a URL whose
    path contains ``/issues/<number>``, is an issue reference.
    """
    text = str(target or "").strip()
    hashed = _ISSUE_HASH.match(text)
    if hashed:
        return hashed.group(1)
    if "://" not in text:
        return ""
    found = _ISSUE_URL.match(text)
    return found.group(1) if found else ""


def command_title(command: str) -> str:
    """First non-empty line of the command, stripped."""
    for line in str(command or "").splitlines():
        text = line.strip()
        if text:
            return text
    return ""


def canonical_repo(url: str) -> str:
    """GitHub URLs become ``https://github.com/owner/repo``. Anything else is kept."""
    text = str(url or "").strip()
    parsed = parse_github_repo(text)
    if not parsed:
        return text
    owner, repo = parsed
    return normalize_repo_url(text, owner, repo)


def short_repo(url: str) -> str:
    """``owner/repo`` for a GitHub URL, else the last path piece."""
    parsed = parse_github_repo(url)
    if parsed:
        return f"{parsed[0]}/{parsed[1]}"
    text = str(url or "").strip().rstrip("/")
    if not text:
        return ""
    name = text.rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    return name or text


def short_target(target: str) -> str:
    number = issue_number(target)
    if number:
        return f"#{number}"
    return str(target or "").strip()


def short_value(role: str, value: str) -> str:
    if role == "repo":
        return short_repo(value)
    if role == "target":
        return short_target(value)
    return command_title(value)


def shown_value(role: str, seated: object) -> str:
    """Short source for one row: a field, ``unplugged``, or ``empty``."""
    if seated is None:
        return WORD_UNPLUGGED
    if not isinstance(seated, dict):
        text = str(seated or "").strip()
        return text or WORD_EMPTY
    if role == "repo":
        return str(seated.get("repo_url") or "").strip() or WORD_EMPTY
    if role == "target":
        ref = str(seated.get("ref") or "").strip()
        if ref:
            return ref
        issue = str(seated.get("issue") or "").strip().lstrip("#")
        return f"#{issue}" if issue else WORD_EMPTY
    return str(seated.get("instructions") or "").strip() or WORD_EMPTY


def gap_names(seated: Mapping[str, object]) -> tuple[tuple[str, str], ...]:
    """``(role, unplugged|empty)`` for each input that cannot dispatch."""
    found: list[tuple[str, str]] = []
    for role in ROLES:
        word = shown_value(role, seated.get(role))
        if word in _GAP_WORDS:
            found.append((role, word or WORD_UNPLUGGED))
    return tuple(found)


def needs_line(missing: tuple[tuple[str, str], ...] | list[tuple[str, str]]) -> str:
    """One gap names that input. Several say ``waiting``; each row names itself."""
    names = tuple(missing)
    if len(names) == 1:
        role, word = names[0]
        return f"{word} {role}"
    return "waiting"


def order_fields(merged: Mapping[str, str]) -> dict[str, str]:
    """The work order from a merged input dict.

    ``title`` is the command's first line when the command did not set one.
    ``auto_pr`` is ``"true"`` when nobody set it. ``repo_url`` is canonical.
    An issue number stays ``issue``. This does not parse a target string.
    """
    order = {key: value for key, value in merged.items() if str(value).strip()}
    if "repo_url" in order:
        order["repo_url"] = canonical_repo(order["repo_url"])
    if "title" not in order:
        title = command_title(order.get("instructions", ""))
        if title:
            order["title"] = title
    order.setdefault("auto_pr", "true")
    return order


def _fits(text: str, width: int) -> bool:
    if not text:
        return True
    return layout.measure_label_width(text) <= max(1, int(width))


def face_label(role: str, value: str, *, width: int) -> str:
    """``role  value`` when it fits. A gap stays a word; a value shortens."""
    text = str(value or "").strip()
    if text in _GAP_WORDS:
        word = text or WORD_UNPLUGGED
        paired = f"{role}  {word}"
        return paired if _fits(paired, width) else word
    short = short_value(role, text) or WORD_EMPTY
    paired = f"{role}  {short}"
    if _fits(paired, width):
        return paired
    if _fits(short, width):
        return short
    return WORD_EMPTY


def face_tip(role: str, value: str) -> str:
    text = str(value or "").strip()
    if text == WORD_EMPTY:
        return f"{role} · empty"
    if text in _GAP_WORDS:
        return f"no {role} on the cable"
    return f"{role} · {text}"


def status_tip(note: str, sent: str, fault: str) -> str:
    if note.startswith(("needs", "unplugged", "empty", "blocked", "waiting")):
        text = note
    elif note == NOTE_NO_INPUT:
        text = "cable work_order into a task stage"
    elif note.startswith("sent"):
        text = "last publish"
    else:
        text = fault or note
    if sent and not note.startswith("sent"):
        text = f"{text} · {sent}"
    return text


def publish_stamp(when: float | None = None) -> str:
    """Local time of a publish, hours and minutes."""
    moment = time.localtime() if when is None else time.localtime(when)
    return time.strftime("%H:%M", moment)


def face_width() -> int:
    """Row width. The face words, the title, and the caption."""
    costume = costume_for("WorkOrderStage")
    return layout.snug_face_width(
        _FACE_WORDS,
        title=costume.title,
        caption=costume.caption,
    )


class WorkOrderStage:
    def __init__(self) -> None:
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._face_w = 0
        self._redis = None
        self._note = "waiting"
        self._sent_line = ""
        self._fault = ""
        self._logged = ""
        # Last merge that reached a listener. The same merge publishes nothing.
        self._published: tuple[tuple[str, str], ...] | None = None
        # Posted, but nothing was listening. Do not post that merge again.
        self._undelivered: tuple[tuple[str, str], ...] | None = None
        # Redis refused this merge. Do not dial again until the inputs change.
        self._redis_gave_up: tuple[tuple[str, str], ...] | None = None
        # Preview latch. evaluate keeps this face and does not publish.
        self._preview: tuple[str, str, str, str] | None = None
        self._paper_theme = None
        self._muted_theme = None
        self._warn_theme = None
        self._ok_theme = None
        self._fail_theme = None
        self._work_theme = None

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        self._root_tag = tag_prefix
        _ = width, height
        self._face_w = face_width()
        self._paper_theme = self._flat_theme(PAPER)
        self._muted_theme = self._flat_theme(MUTED)
        self._warn_theme = self._flat_theme(STATUS_WARN)
        self._ok_theme = self._flat_theme(STATUS_OK)
        self._fail_theme = self._flat_theme(STATUS_FAIL)
        self._work_theme = self._flat_theme(WORK, 1.0)

        with self._layout:
            when_pin = add_when_pin(
                tag_prefix,
                role="in",
                node="WorkOrderStage",
                on_pulse=self._on_when,
                caption="",
            )
            self._hide_spacer(when_pin)
            layout.tooltip(when_pin, "act now")
            for role, adder, pin_tip in _ROWS:
                pin = adder(tag_prefix, role="in", node="WorkOrderStage", caption="")
                self._hide_spacer(pin)
                layout.tooltip(pin, pin_tip)
                self._label_button(
                    pin,
                    role,
                    face_label(role, "", width=self._face_w),
                    face_tip(role, ""),
                    self._muted_theme,
                )
            out = add_work_order_pin(
                tag_prefix, role="out", node="WorkOrderStage", caption=""
            )
            self._hide_spacer(out)
            layout.tooltip(out, "work order")
            self._label_button(
                out,
                "work_order",
                WORD_WORK,
                "work order — repo, target, and command",
                self._work_theme,
            )
            with dpg.node_attribute(
                parent=parent, attribute_type=dpg.mvNode_Attr_Static
            ) as status_row:
                self._label_button(
                    status_row,
                    "status",
                    self._note,
                    status_tip(self._note, self._sent_line, self._fault),
                    self._warn_theme,
                )
        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self

    def _hide_spacer(self, pin: str) -> None:
        for child in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(child, show=False)

    def _label_button(self, parent, suffix: str, label: str, tip: str, theme) -> None:
        tag = self._tag(suffix)
        layout.button(parent, tag, label, self._face_w, scope=self._layout)
        layout.mark_label_width(tag)
        with dpg.tooltip(parent=tag, tag=f"{tag}::tip"):
            dpg.add_text(tip, wrap=layout.W_XL, tag=f"{tag}::tip_text")
        if theme is not None:
            dpg.bind_item_theme(tag, theme)

    def _flat_theme(self, text, align: float = 0.0):
        """Label row. Same slot as a button, with no face and no hover plate.

        ``align`` 0 keeps an input word by its pin. 1 keeps the output word
        by the WORK_ORDER pin.
        """
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, _CLEAR)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, _CLEAR)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, _CLEAR)
                dpg.add_theme_color(dpg.mvThemeCol_Text, text)
                dpg.add_theme_color(dpg.mvThemeCol_Border, _CLEAR)
                dpg.add_theme_color(dpg.mvThemeCol_NavHighlight, _CLEAR)
                dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 0)
                dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, align, 0.5)
        return theme

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._layout.apply_zoom,
                zoomable=self.zoomable_items(),
            )
            bind = getattr(bus, "bind_when", None)
            if callable(bind):
                bind(pin_tag(key, "when", "in"), self._on_when)

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        _ = dt
        if self._preview is not None:
            repo, target, command, note = self._preview
            self._note = note
            self._paint(repo, target, command)
            return
        seated = self._seated()
        self._paint_note(seated)
        self._paint_seated(seated)

    def _seated(self) -> dict[str, object]:
        if current_graph() is None:
            return {role: None for role in ROLES}
        return {
            "repo": connected_repo(self._root_tag),
            "target": connected_target(self._root_tag),
            "command": connected_command(self._root_tag),
        }

    def _merge(
        self, seated: Mapping[str, object]
    ) -> tuple[dict[str, str] | None, str]:
        """The raw merge, or ``(None, key)`` when a key repeats."""
        parts: list[dict[str, str]] = []
        for role in ROLES:
            value = seated.get(role)
            if not isinstance(value, dict):
                return None, ""
            parts.append({str(key): str(item) for key, item in value.items()})
        try:
            return merge(*parts), ""
        except CableCollision as exc:
            return None, exc.key

    def _paint_note(self, seated: Mapping[str, object]) -> None:
        hole = gap_names(seated)
        if hole:
            self._note = needs_line(hole)
            return
        merged, collision = self._merge(seated)
        if collision:
            blocked = f"blocked — {collision}"
            if self._note != blocked:
                self._note = "waiting"
            return
        if merged is None:
            self._note = "waiting"
            return
        identity = tuple(sorted(merged.items()))
        if identity == self._published:
            self._note = self._sent_line or "waiting"
            return
        if identity == self._undelivered:
            self._note = NOTE_UNDELIVERED
            return
        if identity == self._redis_gave_up:
            self._note = NOTE_REDIS
            return
        self._note = "waiting"

    def _paint_seated(self, seated: Mapping[str, object]) -> None:
        self._paint(
            shown_value("repo", seated.get("repo")),
            shown_value("target", seated.get("target")),
            shown_value("command", seated.get("command")),
        )

    def _on_when(self) -> None:
        """Merge the seated dicts and post when that merge is new."""
        if self._preview is not None:
            return
        seated = self._seated()
        hole = gap_names(seated)
        if hole:
            self._note = needs_line(hole)
            self._remember_fault("")
            self._paint_seated(seated)
            return
        merged, collision = self._merge(seated)
        if collision or merged is None:
            self._note = f"blocked — {collision}" if collision else "waiting"
            self._remember_fault("")
            self._paint_seated(seated)
            return
        identity = tuple(sorted(merged.items()))
        if identity == self._published:
            self._note = self._sent_line or "waiting"
            self._remember_fault("")
            self._paint_seated(seated)
            return
        if identity == self._undelivered:
            self._note = NOTE_UNDELIVERED
            self._paint_seated(seated)
            return
        self._publish(merged, identity)
        self._paint_seated(seated)

    def _publish(
        self,
        merged: Mapping[str, str],
        identity: tuple[tuple[str, str], ...],
    ) -> None:
        if not connected_addressed_inputs(self._root_tag, "work_order"):
            self._note = NOTE_NO_INPUT
            self._remember_fault(NOTE_NO_INPUT)
            return
        if not self._ensure_redis(identity):
            self._note = NOTE_REDIS
            return
        order = order_fields(merged)
        try:
            order_ids = dispatch_to_connected_inputs(
                self._redis, self._root_tag, order, pin="work_order"
            )
        except WorkUndelivered as exc:
            self._undelivered = identity
            self._note = NOTE_UNDELIVERED
            self._remember_fault(f"not delivered — {exc}")
            return
        except WorkUnrouted:
            self._note = NOTE_NO_INPUT
            self._remember_fault(NOTE_NO_INPUT)
            return
        except (redis.RedisError, OSError) as exc:
            self._drop_redis()
            self._redis_gave_up = identity
            self._note = NOTE_REDIS
            self._remember_fault(f"redis down — {exc}")
            return
        if len(order_ids) == 1:
            order = {**order, "order_id": order_ids[0]}
        bus = current_graph()
        if bus is not None:
            bus.write(pin_tag(self._root_tag, "work_order", "out"), order)
        self._published = identity
        self._undelivered = None
        self._redis_gave_up = None
        self._sent_line = f"sent {publish_stamp()}"
        self._note = self._sent_line
        self._remember_fault("")

    def _ensure_redis(self, identity: tuple[tuple[str, str], ...]) -> bool:
        if self._redis is not None:
            return True
        if self._redis_gave_up == identity:
            return False
        try:
            client = redis_connect(socket_connect_timeout=2)
            client.ping()
        except Exception as exc:  # noqa: BLE001 — the face says redis is down
            self._redis = None
            self._redis_gave_up = identity
            self._remember_fault(f"redis down — {exc}")
            return False
        self._redis = client
        self._redis_gave_up = None
        return True

    def _drop_redis(self) -> None:
        client, self._redis = self._redis, None
        if client is not None:
            closer = getattr(client, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass

    def _remember_fault(self, text: str) -> None:
        self._fault = text
        if text == self._logged:
            return
        self._logged = text
        if text:
            log_fe_error("WorkOrderStage", text, instance=self._root_tag)
        else:
            clear_fe_error("WorkOrderStage", instance=self._root_tag)

    def _paint(self, repo: str, target: str, command: str) -> None:
        if not self._widgets_live():
            return
        values = {"repo": repo, "target": target, "command": command}
        for role in ROLES:
            value = values[role]
            self._set_label(role, face_label(role, value, width=self._face_w))
            self._set_tip(role, face_tip(role, value))
            theme = self._muted_theme if value in _GAP_WORDS else self._paper_theme
            self._bind(role, theme)
        self._set_label("status", self._note)
        self._set_tip("status", status_tip(self._note, self._sent_line, self._fault))
        self._bind("status", self._status_theme())

    def _status_theme(self):
        if self._note.startswith("sent"):
            return self._ok_theme
        if self._note in (NOTE_REDIS, NOTE_UNDELIVERED) or (
            self._fault
            and not self._note.startswith(("needs", "unplugged", "empty", "blocked", "waiting"))
            and self._note != NOTE_NO_INPUT
        ):
            return self._fail_theme
        if (
            self._note.startswith(("needs", "unplugged", "empty", "blocked", "waiting"))
            or self._note == NOTE_NO_INPUT
        ):
            return self._warn_theme
        return self._muted_theme

    def _widgets_live(self) -> bool:
        if self._paper_theme is None:
            return False
        try:
            return bool(dpg.does_item_exist(self._tag("status")))
        except Exception:  # noqa: BLE001 — the viewport is already gone
            return False

    def _set_label(self, suffix: str, text: str) -> None:
        tag = self._tag(suffix)
        if not dpg.does_item_exist(tag):
            return
        current = str(dpg.get_item_configuration(tag).get("label") or "")
        if current != text:
            dpg.configure_item(tag, label=text)

    def _set_tip(self, suffix: str, text: str) -> None:
        tip_tag = f"{self._tag(suffix)}::tip_text"
        if dpg.does_item_exist(tip_tag) and dpg.get_value(tip_tag) != text:
            dpg.set_value(tip_tag, text)

    def _bind(self, suffix: str, theme) -> None:
        tag = self._tag(suffix)
        if theme is not None and dpg.does_item_exist(tag):
            dpg.bind_item_theme(tag, theme)

    def show_preview(self, repo: str, target: str, command: str, note: str) -> None:
        """Paint one face and leave it there. Layout preview only. Does not publish."""
        self._preview = (repo, target, command, note)
        self._note = note
        if note.startswith("sent"):
            self._sent_line = note
        self._paint(repo, target, command)

    def shutdown(self) -> None:
        self._drop_redis()
        for theme in (
            self._paper_theme,
            self._muted_theme,
            self._warn_theme,
            self._ok_theme,
            self._fail_theme,
            self._work_theme,
        ):
            if theme is not None and dpg.does_item_exist(theme):
                dpg.delete_item(theme)
        self._paper_theme = None
        self._muted_theme = None
        self._warn_theme = None
        self._ok_theme = None
        self._fail_theme = None
        self._work_theme = None
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Mapping[str, str] | None = None,
) -> None:
    _ = parameters
    WorkOrderStage().build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def preview_fixtures(state: str) -> dict | None:
    """Faces for layout preview. ``empty`` is every input missing."""

    def feed(tag: str, repo: str, target: str, command: str, note: str) -> None:
        node = _LIVE[tag]
        node.show_preview(repo, target, command, note)

    if state == "one":
        return {
            "feed": lambda tag: feed(
                tag,
                "https://github.com/acme/widgets",
                "dev",
                "fix the lamp",
                "sent 12:00",
            )
        }
    if state == "long":
        return {
            "feed": lambda tag: feed(
                tag,
                "https://github.com/acme/a-very-long-repository-name-that-will-not-fit-the-row",
                "feature/a-very-long-branch-name-that-overflows-the-row",
                "Crash when the list is empty and the header wraps past the row\n\nmore",
                "sent 12:00",
            )
        }
    return None
