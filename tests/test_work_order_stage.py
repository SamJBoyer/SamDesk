"""Work Stage: REPO + TARGET + COMMAND become one WORK_ORDER.

A WHEN publishes one hash from a complete trio (#544); a value change alone
never does. A gap publishes nothing and the face names it: a pin with no cable
is ``unplugged``, a cabled pin with no value is ``empty``, never ``missing``.
The same trio on a second WHEN publishes nothing. A TaskStage cabled
downstream holds the order.

The pure helpers are tested here without a canvas. The model (one order per
new trio, no repost, an issue target, no cable) is headless in
``test_stage_models``; the canvas test keeps the face on a viewer of an
in-process runner, fed by real GhAccessNode and FreehandCommand members.
"""

from __future__ import annotations

import re

import pytest
from conftest import wait_listening, wire_pins
from samdesk_contracts.chrome import WORK, costume_for

from work_order_stage_app import (
    _LIVE,
    build_contract,
    canonical_repo,
    command_title,
    face_label,
    issue_number,
    missing_names,
    gap_line,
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
    contract = build_contract(
        "git@github.com:acme/widgets.git",
        "dev",
        "\n  fix the lamp\nkeep the tests",
    )
    assert contract["repo_url"] == REPO
    assert contract["what"] == REPO
    assert contract["ref"] == "dev"
    assert contract["title"] == "fix the lamp"
    assert contract["instructions"] == "fix the lamp\nkeep the tests"
    assert "issue" not in contract
    assert contract["auto_pr"] is True
    assert canonical_repo("https://gitlab.com/acme/widgets") == "https://gitlab.com/acme/widgets"


def test_an_issue_target_goes_into_the_instructions() -> None:
    assert issue_number("#41") == "41"
    assert issue_number("https://github.com/acme/widgets/issues/41") == "41"
    assert issue_number("https://github.com/acme/widgets/issues/41#issuecomment-9") == "41"
    assert issue_number("feature/issues/41") == ""
    hashed = build_contract(REPO, "#41", "fix the lamp\nkeep the tests")
    assert hashed["issue"] == "41"
    assert "ref" not in hashed
    assert hashed["title"] == "fix the lamp"
    assert hashed["instructions"] == "Act on #41.\n\nfix the lamp\nkeep the tests"
    url = build_contract(REPO, "https://github.com/acme/widgets/issues/41/", "fix it")
    assert url["issue"] == "41"
    assert url["instructions"].startswith("Act on #41.")
    branch = build_contract(REPO, "feature/issues/41", "fix it")
    assert branch["ref"] == "feature/issues/41"
    assert "issue" not in branch
    assert branch["instructions"] == "fix it"


def test_a_missing_input_is_named_and_is_not_a_contract() -> None:
    assert missing_names("", "dev", "fix it") == ("repo",)
    assert missing_names("  ", "dev", "fix it") == ("repo",)
    assert missing_names(REPO, "", "") == ("target", "command")
    assert missing_names(REPO, "dev", "  \n") == ("command",)
    assert gap_line("unplugged", ("repo",)) == "unplugged: repo"
    assert gap_line("empty", ("target",)) == "empty: target"
    assert gap_line("unplugged", ("target", "command")) == "unplugged"
    assert gap_line("empty", ("repo", "target", "command")) == "empty"
    assert command_title("  \n") == ""


def test_a_row_says_unplugged_for_no_cable_and_empty_for_a_cable_with_nothing(monkeypatch) -> None:
    monkeypatch.setattr("work_order_stage_app.layout.measure_label_width", lambda text: 7 * len(text))
    assert face_label("repo", "", width=400, plugged=False) == "repo  unplugged"
    assert face_label("repo", "", width=400, plugged=True) == "repo  empty"
    assert face_label("command", "", width=1, plugged=False) == "unplugged"
    for plugged in (True, False):
        for role in ("repo", "target", "command"):
            assert "missing" not in face_label(role, "", width=400, plugged=plugged)


def _orders(workorders, input_id: str) -> list[dict]:
    return [fields for _order_id, fields in workorders() if fields.get("input_id") == input_id]


@pytest.mark.canvas
def test_the_face_names_each_gap_and_only_a_when_sends(
    fake_gh, harness, workorders
) -> None:
    fake_gh.branches = ["dev"]
    wo = harness.drop("WorkOrderStage")
    stage = harness.drop("TaskStage")
    pulse = harness.drop("Pulse")
    wire_pins(harness, pulse, "when", stage, "when")
    wire_pins(harness, wo, "work_order", stage, "work_order")
    wait_listening(harness, stage)

    harness.wait_until(lambda: wo.label("status") == "unplugged", message="the face to say unplugged")
    assert wo.label("repo") == "repo  unplugged"
    assert wo.label("target") == "target  unplugged"
    assert wo.label("command") == "command  unplugged"
    assert workorders() == []
    assert harness.live_model(stage).held is None

    git = harness.drop("GhAccessNode")
    git.type_into("git_url", REPO)
    harness.wait_until(lambda: "dev" in git.items("branch"), message="the branch list")
    harness.act(git, "set_branch", branch="dev")
    wire_pins(harness, git, "repo", wo, "repo")
    wire_pins(harness, git, "target", wo, "target")
    harness.settle()
    harness.wait_until(lambda: wo.label("status") == "unplugged: command", message="the command gap")
    assert wo.label("command") == "command  unplugged"
    assert "acme/widgets" in wo.label("repo")
    assert "dev" in wo.label("target")
    assert workorders() == []

    command = harness.drop("FreehandCommand")
    assert harness.act(command, "INSERT_PROMPT", prompt=COMMAND) is True
    wire_pins(harness, command, "command", wo, "command")
    harness.settle()
    go = harness.drop("Pulse")  # the stage's own pulse stays unfired: Task Stage holds the order
    wire_pins(harness, go, "when", wo, "when")
    harness.wait_until(lambda: wo.label("status") == "ready", message="the face to say ready")
    # Every input is seated and filled, and nothing has been sent: a value is not a trigger.
    harness.pump(5)
    assert workorders() == []
    assert harness.live_model(stage).held is None

    harness.act(go, "PULSE")
    harness.wait_until(
        lambda: (harness.live_model(stage).held or {}).get("title") == "fix the lamp",
        message="the task stage to hold the order",
    )
    (fields,) = _orders(workorders, stage.member_id)
    assert fields["repo_url"] == REPO
    assert fields["what"] == REPO
    assert fields["ref"] == "dev"
    assert fields["title"] == "fix the lamp"
    assert fields["instructions"] == COMMAND
    assert fields.get("issue", "") == ""
    assert fields["auto_pr"] == "true"
    assert fields["order_id"]
    harness.wait_until(
        lambda: re.fullmatch(r"sent \d{2}:\d{2}", wo.label("status")) is not None,
        message="the face to say sent",
    )
    node_w = _LIVE[wo.tag_prefix]._face_w
    assert wo.label("repo") == face_label("repo", REPO, width=node_w)
    assert wo.label("target") == face_label("target", "dev", width=node_w)
    assert "fix the lamp" in wo.label("command")
    held = harness.live_model(stage).held
    assert held["ref"] == "dev"
    assert held["what"] == REPO
    assert held["instructions"] == COMMAND
