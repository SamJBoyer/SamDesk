"""Cursor Skill view: the skill dropdown and the lamp. Logic lives in ``cursor_skill_model``.

REPO and TARGET come in on the left, COMMAND leaves on the right. The view
renders the model's state (``skills``, ``skill``, ``status``) and forwards
input: a dropdown pick sends ``SELECT_SKILL``. A pick the model refuses
(a name that is not listed) snaps the dropdown back on the render that
follows.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts.chrome import (
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
)
from samdesk_ui import layout
from samdesk_ui.cables import add_command_pin, add_repo_pin, add_target_pin
from samdesk_ui.hosted_model import ModelView

from cursor_skill_model import (  # noqa: F401 - re-exported for older callers and tests
    MAX_CALLS,
    MAX_DEPTH,
    NODE,
    PARAM_SKILL,
    POLL_BACKOFF_SEC,
    POLL_INTERVAL_SEC,
    POLL_MAX_BACKOFF_SEC,
    RATE_LIMIT_SLOW_BELOW,
    SKILL_DIR,
    SKILL_FILE,
    CursorSkillModel,
    SkillSnapshot,
    command_for,
    load_skills,
)

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    3 * layout.ROW_H
    + 2 * layout.ITEM_SPACING[1]
    + 2 * layout.NODE_PADDING[1]
)

_STATUS = {
    "idle": MUTED,
    "listing": STATUS_PENDING,
    "connected": STATUS_OK,
    "error": STATUS_FAIL,
    "rate limited": STATUS_WARN,
}
_LAMP_LEGEND = (
    "green: connected · blue: listing · "
    "orange: rate limited · red: error · grey: idle"
)

_LIVE: dict[str, "CursorSkill"] = {}


class CursorSkill(ModelView):
    model_class = CursorSkillModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._lamp_locked = False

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
        saved = str(self.state()["skill"])

        # TARGET above the dropdown, REPO on the dropdown's left, COMMAND on
        # the right. The rows are the controls: an empty pin attribute is a
        # gap the layout check counts.
        target_pin = add_target_pin(tag_prefix, role="in", node=NODE, caption="")
        repo_pin = add_repo_pin(tag_prefix, role="in", node=NODE, caption="")
        command_pin = add_command_pin(tag_prefix, role="out", node=NODE, caption="")
        for pin in (target_pin, repo_pin, command_pin):
            for child in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(child, show=False)
        layout.tooltip(target_pin, "branch. unplugged uses the repo's default branch")
        layout.tooltip(repo_pin, "repository url")
        layout.tooltip(command_pin, "selected skill: one path line, then SKILL.md")

        with self._layout:
            repo_body = dpg.add_group(parent=repo_pin)
            dpg.bind_item_theme(repo_body, layout.node_body_theme())
            layout.list_row(
                repo_body,
                self._tag("skill_row"),
                [
                    (
                        "combo",
                        layout.FLEX,
                        self._tag("skill"),
                        {
                            "items": [saved] if saved else [],
                            "default_value": saved,
                            "callback": self._on_skill,
                            "tooltip": "skill at this repo and branch. its SKILL.md is the command",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("conn_light_dl"),
                        {
                            "dot": self._tag("conn_light"),
                            "color": MUTED,
                            "tooltip": _LAMP_LEGEND,
                        },
                    ),
                ],
            )

            command_body = dpg.add_group(parent=command_pin)
            dpg.bind_item_theme(command_body, layout.node_body_theme())
            # The word used to be its own row. The lamp carries it.
            layout.status_line(
                command_body,
                self._tag("status_text"),
                "idle",
                color=MUTED,
                show=False,
            )

        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    # --- view ---------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        if self._lamp_locked:
            return
        names = [str(name) for name in state.get("skills") or []]
        self._paint_combo(names, str(state.get("skill") or ""))
        self._set_status(str(state.get("status") or "idle"))

    def list_skills(self) -> list[str]:
        """LIST_SKILLS on the hosted model."""
        return list(self.request("LIST_SKILLS"))

    def select_skill(self, skill: str) -> bool:
        """SELECT_SKILL on the hosted model."""
        return bool(self.request("SELECT_SKILL", skill=str(skill or "")))

    def _on_skill(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.select_skill("" if app_data is None else str(app_data).strip())

    def _paint_combo(self, names: list[str], skill: str) -> None:
        tag = self._tag("skill")
        if not dpg.does_item_exist(tag):
            return
        shown = skill if skill in names else ""
        dpg.configure_item(tag, items=list(names))
        dpg.set_value(tag, shown)

    def _set_status(self, status: str) -> None:
        status = status if status in _STATUS else "idle"
        color = _STATUS[status]
        text = self._tag("status_text")
        if dpg.does_item_exist(text):
            dpg.set_value(text, status)
            dpg.configure_item(text, color=color)
        dot = self._tag("conn_light")
        if dpg.does_item_exist(dot):
            dpg.configure_item(dot, fill=color, color=color)
            dpg.set_item_user_data(dot, color)
        hover = f"{self._tag('conn_light_dl')}::hover"
        if dpg.does_item_exist(hover):
            layout.set_tooltip(hover, f"{status} · {_LAMP_LEGEND}")

    def shutdown(self) -> None:
        _LIVE.pop(self._root_tag, None)
        super().shutdown()


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    CursorSkill(parameters).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def list_skills(tag_prefix: str) -> list[str]:
    """LIST_SKILLS on the hosted node. Empty when that tag is not hosted."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return []
    return node.list_skills()


def select_skill(tag_prefix: str, skill: str) -> bool:
    """SELECT_SKILL on the hosted node. False when it is not hosted."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return False
    return node.select_skill(skill)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return node.hosted.parameters()


_PREVIEW = {
    "one": ("connected", ["setup-node"], "setup-node"),
    "many": ("connected", ["alpha", "beta", "gamma"], "beta"),
    "long": (
        "error",
        ["warehouse-handoff-checklist"],
        "warehouse-handoff-checklist",
    ),
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    if state not in _PREVIEW:
        return None
    status, names, chosen = _PREVIEW[state]

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        # Stop the model (no GitHub calls) and lock the view so a late render
        # cannot replace the fixture.
        node._lamp_locked = True
        node.hosted.close()
        node._paint_combo(list(names), chosen)
        node._set_status(status)

    return {"parameters": {PARAM_SKILL: chosen}, "feed": feed}
