"""Work Stage: REPO + TARGET + COMMAND become one WORK_ORDER when WHEN fires.

A seated cable is never "missing". An open pin is unplugged. A blank dict is
empty. The same merge publishes once. A new TARGET publishes on the next WHEN.
A repeated key blocks and names itself.
"""

from __future__ import annotations

import re

import dearpygui.dearpygui as dpg
import pytest
from samdesk_contracts.chrome import WORK, costume_for
from samdesk_ui.cables import (
    add_command_pin,
    add_repo_pin,
    add_target_pin,
    current_graph,
    pin_tag,
)

from work_order_stage_app import (
    _LIVE,
    canonical_repo,
    command_title,
    face_label,
    gap_names,
    issue_number,
    needs_line,
    order_fields,
)

REPO = "https://github.com/acme/widgets"
COMMAND = "fix the lamp\nkeep the tests"


def test_costume_matches_the_other_work_order_outputs() -> None:
    costume = costume_for("WorkOrderStage")
    gate = costume_for("TicketDispatcher")
    assert costume.title.strip() == "WORK STAGE"
    assert "order" in costume.caption
    assert costume.title_color == gate.title_color
    assert costume.hover_color == gate.hover_color
    assert costume.title_color[:3] != WORK[:3]


def test_the_node_is_front_end_only_with_no_public_call() -> None:
    from samdesk_contracts import discover_frontends

    spec = discover_frontends()["WorkOrderStage"]
    assert spec.native_graph is True
    assert spec.backends == ()
    assert spec.actions == ()
    assert [(pin.name, pin.kind, pin.role, pin.required) for pin in spec.pins] == [
        ("when", "when", "in", True),
        ("repo", "repo", "in", True),
        ("target", "target", "in", True),
        ("command", "command", "in", True),
        ("work_order", "work_order", "out", True),
    ]


def test_a_branch_target_is_the_ref_and_the_title_is_the_first_line() -> None:
    assert command_title("\n  fix the lamp\nkeep the tests") == "fix the lamp"
    contract = order_fields(
        {
            "repo_url": "git@github.com:acme/widgets.git",
            "ref": "dev",
            "instructions": "fix the lamp\nkeep the tests",
        }
    )
    assert contract["repo_url"] == REPO
    assert "what" not in contract
    assert contract["ref"] == "dev"
    assert contract["title"] == "fix the lamp"
    assert contract["instructions"] == "fix the lamp\nkeep the tests"
    assert "issue" not in contract
    assert contract["auto_pr"] == "true"
    assert canonical_repo("https://gitlab.com/acme/widgets") == "https://gitlab.com/acme/widgets"


def test_an_issue_key_stays_on_the_order_and_a_ref_is_not_parsed() -> None:
    assert issue_number("#41") == "41"
    assert issue_number("https://github.com/acme/widgets/issues/41") == "41"
    assert issue_number("feature/issues/41") == ""
    hashed = order_fields(
        {
            "repo_url": REPO,
            "issue": "41",
            "instructions": "fix the lamp\nkeep the tests",
            "title": "fix the lamp",
        }
    )
    assert hashed["issue"] == "41"
    assert "ref" not in hashed
    assert hashed["instructions"] == "fix the lamp\nkeep the tests"
    branch = order_fields(
        {"repo_url": REPO, "ref": "feature/issues/41", "instructions": "fix it", "title": "fix it"}
    )
    assert branch["ref"] == "feature/issues/41"
    assert "issue" not in branch


def test_a_gap_is_named_unplugged_or_empty() -> None:
    seated = {
        "repo": None,
        "target": {"ref": "dev"},
        "command": {"instructions": "fix it", "title": "fix it"},
    }
    assert gap_names(seated) == (("repo", "unplugged"),)
    seated["repo"] = {}
    assert gap_names(seated) == (("repo", "empty"),)
    seated["repo"] = {"repo_url": "  "}
    assert gap_names(seated) == (("repo", "empty"),)
    seated["target"] = {}
    seated["command"] = {}
    assert gap_names(seated) == (("repo", "empty"), ("target", "empty"), ("command", "empty"))
    assert needs_line((("command", "unplugged"),)) == "unplugged command"
    assert needs_line((("target", "empty"), ("command", "empty"))) == "waiting"
    assert command_title("  \n") == ""


def _output(name: str) -> str:
    """A string output, so a cable has somewhere to come from."""
    from samdesk_canvas.board.samdesk_member import NODE_EDITOR

    tag = f"samdesk::wo-output-{name}"
    if not dpg.does_item_exist(tag):
        dpg.add_node(label=name, parent=NODE_EDITOR, tag=tag, pos=(760, 40))
    adder = {"repo": add_repo_pin, "target": add_target_pin, "command": add_command_pin}[name]
    adder(tag, role="out", node="Output", caption="")
    return tag


def _cable(harness, src: str, src_pin: str, dst: str, dst_pin: str) -> None:
    ok, note = harness.board.connect(
        pin_tag(src, src_pin, "out"),
        pin_tag(dst, dst_pin, "in"),
    )
    assert ok, note


def _value(name: str, value: object) -> dict[str, str]:
    if isinstance(value, dict):
        return {str(key): str(item) for key, item in value.items()}
    text = str(value or "").strip()
    if name == "repo":
        return {"repo_url": text} if text else {}
    if name == "target":
        if text.startswith("#") and text[1:].isdigit():
            return {"issue": text[1:]}
        return {"ref": text} if text else {}
    if not text:
        return {}
    title = next((line.strip() for line in text.splitlines() if line.strip()), "")
    payload = {"instructions": text}
    if title:
        payload["title"] = title
    return payload


def _write(name: str, value: object) -> None:
    bus = current_graph()
    assert bus is not None
    bus.write(pin_tag(_output(name), name, "out"), _value(name, value))


def _bind(harness, input: str, **values: object) -> None:
    bus = current_graph()
    assert bus is not None
    for name, value in values.items():
        src = _output(name)
        bus.write(pin_tag(src, name, "out"), _value(name, value))
        if not bus.connected(pin_tag(input, name, "in")):
            _cable(harness, src, name, input, name)


def _seat(harness):
    """Work stage cabled into a task stage that holds for its own WHEN.

    A second pulse feeds only the work stage, so firing it posts the order
    without releasing the task stage.
    """
    from task_stage_app import ensure_listen

    wo = harness.drop("WorkOrderStage")
    stage = harness.drop("TaskStage")
    hold = harness.drop("Pulse")
    act = harness.drop("Pulse")
    _cable(harness, hold.tag_prefix, "when", stage.tag_prefix, "when")
    _cable(harness, act.tag_prefix, "when", wo.tag_prefix, "when")
    _cable(harness, wo.tag_prefix, "work_order", stage.tag_prefix, "work_order")
    assert ensure_listen(stage.tag_prefix)
    return wo, stage, act


def _fire(pulse) -> None:
    from samdesk_ui.cables import emit_when

    emit_when(pulse.tag_prefix)


def _held(tag_prefix: str):
    from task_stage_app import _LIVE

    node = _LIVE[tag_prefix]
    with node._lock:
        return None if node._held is None else dict(node._held)


def _orders(workorders, input_id: str) -> list[dict]:
    return [fields for _order_id, fields in workorders() if fields.get("input_id") == input_id]


@pytest.mark.canvas
def test_an_open_pin_is_unplugged_and_publishes_nothing(harness, workorders) -> None:
    wo, stage, act = _seat(harness)
    harness.pump(2)
    assert wo.label("status") == "waiting"
    assert wo.label("repo") == "repo  unplugged"
    assert wo.label("target") == "target  unplugged"
    assert wo.label("command") == "command  unplugged"
    assert workorders() == []
    assert _held(stage.tag_prefix) is None

    _bind(harness, wo.tag_prefix, repo=REPO, target="dev")
    _fire(act)
    harness.pump(4)
    assert wo.label("status") == "unplugged command"
    assert "unplugged" in wo.label("command")
    assert "acme/widgets" in wo.label("repo")
    assert "dev" in wo.label("target")
    assert workorders() == []
    assert _held(stage.tag_prefix) is None


@pytest.mark.canvas
def test_a_complete_trio_publishes_one_order_and_the_stage_holds_it(harness, workorders) -> None:
    wo, stage, act = _seat(harness)
    _bind(harness, wo.tag_prefix, repo=REPO, target="dev", command=COMMAND)
    harness.pump(2)
    assert workorders() == []
    _fire(act)
    harness.wait_until(
        lambda: _held(stage.tag_prefix) is not None
        and _held(stage.tag_prefix).get("title") == "fix the lamp",
        message="the task stage to hold the order",
    )
    rows = _orders(workorders, stage.member_id)
    assert len(rows) == 1
    fields = rows[0]
    assert fields["repo_url"] == REPO
    assert "what" not in fields
    assert fields["ref"] == "dev"
    assert fields["title"] == "fix the lamp"
    assert fields["instructions"] == "fix the lamp\nkeep the tests"
    assert fields.get("issue", "") == ""
    assert fields["auto_pr"] == "true"
    assert fields["order_id"]
    assert re.fullmatch(r"sent \d{2}:\d{2}", wo.label("status"))
    node_w = _LIVE[wo.tag_prefix]._face_w
    assert wo.label("repo") == face_label("repo", REPO, width=node_w)
    assert wo.label("target") == face_label("target", "dev", width=node_w)
    assert "fix the lamp" in wo.label("command")
    held = _held(stage.tag_prefix)
    assert held["ref"] == "dev"
    assert held["repo_url"] == REPO
    assert held["instructions"] == "fix the lamp\nkeep the tests"


@pytest.mark.canvas
def test_the_same_merge_publishes_nothing_again(harness, workorders) -> None:
    wo, stage, act = _seat(harness)
    _bind(harness, wo.tag_prefix, repo=REPO, target="dev", command=COMMAND)
    _fire(act)
    harness.wait_until(
        lambda: len(_orders(workorders, stage.member_id)) == 1
        and (_held(stage.tag_prefix) or {}).get("title") == "fix the lamp",
        message="the first order",
    )
    stamp = wo.label("status")
    _write("repo", REPO)
    _write("target", "dev")
    _write("command", COMMAND)
    _fire(act)
    harness.pump(6)
    assert len(_orders(workorders, stage.member_id)) == 1
    assert wo.label("status") == stamp
    assert _held(stage.tag_prefix)["title"] == "fix the lamp"


@pytest.mark.canvas
def test_a_new_target_publishes_on_the_next_when(harness, workorders) -> None:
    wo, stage, act = _seat(harness)
    _bind(harness, wo.tag_prefix, repo=REPO, target="dev", command="fix the lamp")
    _fire(act)
    harness.wait_until(
        lambda: len(_orders(workorders, stage.member_id)) == 1,
        message="the first order",
    )
    _write("target", "feature")
    harness.pump(4)
    assert len(_orders(workorders, stage.member_id)) == 1
    _fire(act)
    harness.wait_until(
        lambda: len(_orders(workorders, stage.member_id)) == 2
        and (_held(stage.tag_prefix) or {}).get("ref") == "feature",
        message="the order for the new target",
    )
    refs = {fields.get("ref") for fields in _orders(workorders, stage.member_id)}
    assert refs == {"dev", "feature"}
    assert "feature" in wo.label("target")
    assert re.fullmatch(r"sent \d{2}:\d{2}", wo.label("status"))
    assert _held(stage.tag_prefix)["ref"] == "feature"
    assert _held(stage.tag_prefix)["title"] == "fix the lamp"


@pytest.mark.canvas
def test_an_issue_target_is_held_as_the_issue_number(harness, workorders) -> None:
    wo, stage, act = _seat(harness)
    _bind(harness, wo.tag_prefix, repo=REPO, target="#41", command=COMMAND)
    _fire(act)
    harness.wait_until(
        lambda: _held(stage.tag_prefix) is not None,
        message="the task stage to hold the issue order",
    )
    (fields,) = _orders(workorders, stage.member_id)
    assert fields["issue"] == "41"
    assert fields.get("ref", "") == ""
    assert fields["title"] == "fix the lamp"
    assert fields["instructions"] == "fix the lamp\nkeep the tests"
    assert fields["repo_url"] == REPO
    held = _held(stage.tag_prefix)
    assert held["issue"] == "41"
    assert held.get("ref", "") == ""
    assert "#41" in wo.label("target")


@pytest.mark.canvas
def test_a_repeated_key_blocks_and_names_the_key(harness, workorders) -> None:
    wo, stage, act = _seat(harness)
    _bind(
        harness,
        wo.tag_prefix,
        repo={"repo_url": REPO, "ref": "main"},
        target={"ref": "dev"},
        command=COMMAND,
    )
    _fire(act)
    harness.pump(2)
    assert wo.label("status") == "blocked — ref"
    assert _orders(workorders, stage.member_id) == []
    assert _held(stage.tag_prefix) is None
