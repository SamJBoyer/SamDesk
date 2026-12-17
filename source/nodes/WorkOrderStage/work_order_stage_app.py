"""Work stage view — a repo, a target, and a command leave as one work order.

Logic lives in ``work_order_stage_model`` (combine, dedupe, publish). This
module draws the model's state.

The three strings arrive on cables. COMMAND outputs commit their text, so
this does not see keystrokes. Only a WHEN sends: the model then posts one
WORK hash on each cabled task stage, unless that trio was already delivered.
The face shows each input in short form, or that its pin is unplugged or
carries an empty value (never "missing" for a seated cable), and the time of
the last publish.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import (
    clear_fe_error,
    log_fe_error,
    redis_connect,  # noqa: F401 - older callers patch it here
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
from samdesk_contracts.human_gate import parse_github_repo
from samdesk_ui import layout
from samdesk_ui.cables import (
    add_command_pin,
    add_repo_pin,
    add_target_pin,
    add_when_pin,
    add_work_order_pin,
    dispatch_to_connected_inputs,
)
from samdesk_ui.hosted_model import ModelView

from work_order_stage_model import (  # noqa: F401 - re-exported for older callers
    NOTE_ALREADY,
    NOTE_NO_INPUT,
    NOTE_READY,
    NOTE_REDIS,
    NOTE_UNDELIVERED,
    ROLES,
    WORD_EMPTY,
    WORD_UNPLUGGED,
    WorkOrderStageModel,
    build_contract,
    canonical_repo,
    command_title,
    issue_number,
    gap_line,
    missing_names,
    publish_stamp,
)

WORD_WORK = "work_order"


# Width follows the longest resting label. A longer value falls back to a
# shorter word; the tooltip keeps the rest. Several gaps say the bare word,
# so this list is not the three names spelled out.
_FACE_WORDS = (
    "command  unplugged",
    "unplugged: command",
    "empty: command",
    "unplugged: when",
    "acme/widgets",
    "fix the lamp",
    WORD_WORK,
    NOTE_NO_INPUT,
    NOTE_REDIS,
    NOTE_UNDELIVERED,
    NOTE_ALREADY,
    NOTE_READY,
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
    ("target", add_target_pin, "branch, or an issue — #123 or the issue url"),
    ("command", add_command_pin, "prompt"),
)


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


def _fits(text: str, width: int) -> bool:
    if not text:
        return True
    return layout.measure_label_width(text) <= max(1, int(width))


def face_label(role: str, value: str, *, width: int, plugged: bool = True) -> str:
    """Short value for one row. The full string stays in the tooltip.

    A string that does not fit the row becomes the role word. The row never
    clips it.
    """
    text = str(value or "").strip()
    if not text:
        word = WORD_EMPTY if plugged else WORD_UNPLUGGED
        paired = f"{role}  {word}"
        return paired if _fits(paired, width) else word
    short = short_value(role, text)
    paired = f"{role}  {short}" if short else role
    if _fits(paired, width):
        return paired
    if short and _fits(short, width):
        return short
    return role


def face_tip(role: str, value: str, *, plugged: bool = True) -> str:
    text = str(value or "").strip()
    if not text:
        if not plugged:
            return f"{role} is not cabled"
        return f"the {role} cable carries nothing yet"
    return f"{role} · {text}"


def status_tip(note: str, sent: str, fault: str) -> str:
    if note.startswith((WORD_UNPLUGGED, WORD_EMPTY)):
        text = note
    elif note == NOTE_READY:
        text = "inputs are set; a WHEN sends the order"
    elif note == NOTE_ALREADY:
        text = "these inputs were already sent; change one, then WHEN"
    elif note == NOTE_NO_INPUT:
        text = "cable work_order into a task stage"
    elif note.startswith("sent"):
        text = "last publish"
    else:
        text = fault or note
    if sent and not note.startswith("sent"):
        text = f"{text} · {sent}"
    return text


def face_width() -> int:
    """Row width. The face words, the title, and the caption."""
    costume = costume_for("WorkOrderStage")
    return layout.snug_face_width(
        _FACE_WORDS,
        title=costume.title,
        caption=costume.caption,
    )


def _dispatch(
    redis: Any,
    tag_prefix: str,
    contract: Mapping[str, Any],
    *,
    pin: str,
    only: Any = None,
) -> list[str]:
    # Looked up at call time, so a test that patches the name here sees it.
    if only is None:
        return dispatch_to_connected_inputs(redis, tag_prefix, contract, pin=pin)
    return dispatch_to_connected_inputs(redis, tag_prefix, contract, pin=pin, only=only)


class WorkOrderStage(ModelView):
    model_class = WorkOrderStageModel

    def __init__(self) -> None:
        super().__init__()
        self._face_w = 0
        # What is on the face now (the model's state, or a preview latch).
        self._note = gap_line(WORD_UNPLUGGED, ROLES)
        self._sent_line = ""
        self._fault = ""
        # Which input pins carry a cable. Unplugged and empty read differently.
        self._plugged: dict[str, bool] = {role: False for role in ROLES}
        # The model fault last sent to the canvas log.
        self._logged = ""
        # Preview latch. The face keeps this and nothing publishes.
        self._preview: tuple[str, str, str, str] | None = None
        self._paper_theme = None
        self._muted_theme = None
        self._warn_theme = None
        self._ok_theme = None
        self._fail_theme = None
        self._work_theme = None

    def _hosted_options(self) -> dict[str, Any]:
        return {"dispatcher": _dispatch, "observe": self.observe}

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
            when = add_when_pin(tag_prefix, role="in", node="WorkOrderStage", caption="")
            self._hide_spacer(when)
            layout.tooltip(when, "a pulse here sends the work order")
            self._label_button(
                when,
                "when",
                "when",
                "when — sends the work order. A changed input waits for it.",
                self._muted_theme,
            )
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
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    # --- view -----------------------------------------------------------------

    def observe(self, state: dict[str, Any]) -> None:
        """Send a new model fault to the canvas log (any thread, no Dear PyGui)."""
        fault = str(state.get("fault") or "")
        if fault == self._logged:
            return
        self._logged = fault
        if fault:
            log_fe_error("WorkOrderStage", fault, instance=self._root_tag)
        else:
            clear_fe_error("WorkOrderStage", instance=self._root_tag)

    def render(self, state: dict[str, Any]) -> None:
        if self._preview is not None:
            return
        self._note = str(state.get("note") or "")
        self._sent_line = str(state.get("sent_line") or "")
        self._fault = str(state.get("fault") or "")
        plugged = state.get("plugged")
        self._plugged = (
            {role: bool(plugged.get(role)) for role in ROLES}
            if isinstance(plugged, dict)
            else {role: True for role in ROLES}
        )
        self._paint(
            str(state.get("repo") or ""),
            str(state.get("target") or ""),
            str(state.get("command") or ""),
        )

    def frame(self, dt: float) -> None:
        _ = dt
        if self._preview is not None:
            repo, target, command, note = self._preview
            self._note = note
            self._paint(repo, target, command)

    def _paint(self, repo: str, target: str, command: str) -> None:
        if not self._widgets_live():
            return
        values = {"repo": repo, "target": target, "command": command}
        for role in ROLES:
            value = values[role]
            plugged = self._plugged.get(role, True)
            self._set_label(role, face_label(role, value, width=self._face_w, plugged=plugged))
            self._set_tip(role, face_tip(role, value, plugged=plugged))
            theme = self._paper_theme if value else self._muted_theme
            self._bind(role, theme)
        self._set_label("status", self._note)
        self._set_tip("status", status_tip(self._note, self._sent_line, self._fault))
        self._bind("status", self._status_theme())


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

    def _status_theme(self):
        if self._note.startswith("sent"):
            return self._ok_theme
        if self._note in (NOTE_REDIS, NOTE_UNDELIVERED) or (
            self._fault
            and not self._note.startswith((WORD_UNPLUGGED, WORD_EMPTY))
            and self._note != NOTE_NO_INPUT
        ):
            return self._fail_theme
        if self._note.startswith((WORD_UNPLUGGED, WORD_EMPTY)) or self._note == NOTE_NO_INPUT:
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
        super().shutdown()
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
    """Faces for layout preview. ``empty`` is every input unplugged."""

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
