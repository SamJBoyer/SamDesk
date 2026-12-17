"""The #431 chains, clicked through on the canvas.

Fakes stop at GitHub and the Cursor VM. The widgets (on the viewer canvas),
the cables, the graph runner (in process), Redis, and the factory loop are
real. Each releasing click delivers one TASK.

A click is an action request to the runner. The selector's WHEN is cabled to
Work Stage and to Task Stage: on that WHEN Work Stage reads the selector's
TARGET and COMMAND and sends its order (#544; a value change alone sends
nothing), and Task Stage's armed window or held order meets it. One click, one task.
"""

from __future__ import annotations

import time

import dearpygui.dearpygui as dpg
import pytest
from conftest import (
    attach_factory,
    attach_git,
    attach_model,
    signal_poll,
    wire_pins,
)
from samdesk_canvas.testing import invoke_callback
from samdesk_contracts.wire import work as work_wire
from samdesk_ui.layout import mux_click

pytestmark = [pytest.mark.canvas, pytest.mark.redis]

REPO = "https://github.com/acme/widgets"
MODEL = "grok-4.7"
PROMPT = "fix the lamp\nkeep the tests"
SKILL_BODIES = {
    "alpha": "Shore the gate.\n",
    "beta": "Paint the lamp.\n",
    "gamma": "Reset the pump.\n",
}


def _skill_text(name: str) -> str:
    from cursor_skill_app import command_for

    return command_for(name, SKILL_BODIES[name]).strip()


def _issue_text(number: int) -> str:
    return f"Act on #{number}.\n\n{PROMPT}"


def _tasks(redis_client, input_id: str) -> list[dict[str, str]]:
    """TASK hashes Task Stage addressed to the factory. ``when`` is ``now``."""
    return [
        fields
        for fields in work_wire.list_work(redis_client, input_id=input_id)
        if fields.get("input_id") == input_id and fields.get("when") == "now"
    ]


def _held(harness, stage) -> dict | None:
    """The order the runner's Task Stage model holds (read, never poked)."""
    held = harness.live_model(stage).held
    return None if held is None else dict(held)


def _let_the_arm_close() -> None:
    """Past ``ARM_SEC``, a pulse that found nothing no longer releases."""
    from task_stage_model import ARM_SEC

    time.sleep(ARM_SEC + 0.4)


def _cable(harness, output, output_pin: str, input, input_pin: str) -> None:
    wire_pins(harness, output, output_pin, input, input_pin)


def _stage_and_factory(harness, output, manager):
    """Work order into Task Stage, model in, task out to a listening factory."""
    factory = attach_factory(harness, output, manager)
    stage = harness.driver_for("TaskStage")
    attach_model(harness, stage, MODEL)
    return stage, factory


def _receive(harness, manager, redis_client, fake, input_id: str, count: int, message: str):
    """Wait until the factory has launched exactly ``count`` tasks, and no more."""

    def ready() -> bool:
        if len(_tasks(redis_client, input_id)) < count:
            return False
        manager.poll_orders()
        return len(fake.launches) >= count

    harness.wait_until(ready, message=message)
    harness.pump(3)
    manager.poll_orders()
    found = _tasks(redis_client, input_id)
    assert len(found) == count, found
    assert len(fake.launches) == count, fake.launches
    return found, list(fake.launches)


def _assert_task(found, launch, *, instructions: str, ref: str = "", issue: str = "") -> None:
    fields = next(
        row
        for row in found
        if row.get("instructions") == instructions and row.get("ref", "") == ref
    )
    assert fields["repo_url"] == REPO
    assert fields["who"] == MODEL
    assert fields["model"] == MODEL
    assert fields["when"] == "now"
    assert fields.get("issue", "") == issue
    assert fields.get("ref", "") == ref
    assert launch["repo_url"] == REPO
    assert launch["instructions"] == instructions
    assert launch["ref"] == ref
    assert launch["model"] == MODEL
    assert launch["auto_pr"] is True


def _branch_button(name: str) -> str:
    from branch_selector_app import BranchRow

    return f"branch_btn_{BranchRow(name).token}"


def _click_mux(tag_prefix: str) -> str:
    tag = f"{tag_prefix}::mux"
    assert dpg.does_item_exist(f"{tag}::handlers")
    return mux_click(tag)


def _target_mode(gate) -> None:
    """The ring starts on WORK_ORDER. Two clicks, before any output cable."""
    assert _click_mux(gate.tag_prefix) == "command"
    assert _click_mux(gate.tag_prefix) == "target"


def _commit(node, monkeypatch: pytest.MonkeyPatch, prompt: str) -> None:
    """Ctrl+Enter on the prompt box, the way the key handler commits."""
    node.set("prompt", prompt)
    hot = node.tag("prompt")

    def down(key) -> bool:
        return key == dpg.mvKey_LControl

    monkeypatch.setattr(dpg, "is_key_down", down)
    monkeypatch.setattr(dpg, "is_item_focused", lambda item: item == hot)
    monkeypatch.setattr(dpg, "is_item_active", lambda item: item == hot)
    callback = dpg.get_item_callback(node.tag("commit_key"))
    assert callback is not None
    invoke_callback(callback, node.tag("commit_key"), dpg.mvKey_Return, None)


def _poll_issues(harness, gate) -> None:
    """POLL_REMOTE once the repo has reached the runner's Issue Selector.

    Cables are design commands and the poll is an action, on separate queues.
    """
    harness.settle()
    harness.wait_until(
        lambda: bool(harness.live_model(gate)._current_repo_url),
        message="the repo to reach the Issue Selector",
    )
    signal_poll(gate, harness)


def _repo(harness):
    git = harness.drop("GhAccessNode")
    git.type_into("git_url", REPO)
    return git


def _skill_chain(fake_gh, harness, manager):
    """Repo, branch, skill, and command into Work Stage, WHEN into Task Stage."""
    for name, body in SKILL_BODIES.items():
        fake_gh.add_file(f".cursor/skills/{name}/SKILL.md", body, ref="topic")
    fake_gh.branches = ["main", "topic"]
    fake_gh.default_branch = "main"

    git = _repo(harness)
    branch = harness.drop("BranchSelector")
    skill = harness.drop("CursorSkill")
    work = harness.drop("WorkOrderStage")
    stage, factory = _stage_and_factory(harness, work, manager)
    _cable(harness, git, "repo", branch, "repo")
    _cable(harness, git, "repo", skill, "repo")
    _cable(harness, git, "repo", work, "repo")
    _cable(harness, branch, "target", skill, "target")
    _cable(harness, branch, "target", work, "target")
    _cable(harness, skill, "command", work, "command")
    _cable(harness, branch, "when", work, "when")
    _cable(harness, branch, "when", stage, "when")
    harness.settle()
    harness.wait_until(
        lambda: bool(harness.live_model(branch)._current_repo_url),
        message="the repo to reach the Branch Selector",
    )
    harness.act(branch, "POLL_REMOTE")
    button = _branch_button("topic")
    harness.wait_for_widget(branch, button)
    return branch, skill, stage, factory, button


def _select_skill(harness, skill, name: str) -> None:
    harness.wait_until(
        lambda: name in (harness.act(skill, "LIST_SKILLS") or []),
        message=f"{name} to be listed",
    )
    skill.select("skill", name)
    harness.wait_until(
        lambda: skill.get("skill") == name,
        message=f"{name} to stay selected",
    )


def _issue_chain(fake_gh, harness, manager):
    """Issue Selector in TARGET mode, a committed prompt, WHEN into Task Stage."""
    for number in (41, 42, 43, 44):
        fake_gh.add_issue(number, f"ticket-{number}", "issue body")
    git = _repo(harness)
    gate = harness.drop("IssueSelector")
    _target_mode(gate)
    prompt = harness.drop("FreehandCommand")
    work = harness.drop("WorkOrderStage")
    stage, factory = _stage_and_factory(harness, work, manager)
    _cable(harness, git, "repo", gate, "repo")
    _cable(harness, git, "repo", work, "repo")
    _cable(harness, gate, "target", work, "target")
    _cable(harness, prompt, "command", work, "command")
    _cable(harness, gate, "when", work, "when")
    _cable(harness, gate, "when", stage, "when")
    _poll_issues(harness, gate)
    harness.wait_for_widget(gate, "ticket_btn_44")
    return gate, prompt, stage, factory


def test_a_skill_on_a_branch_reaches_the_factory_once(
    fake_gh, harness, redis_client, CursorCloudFactory, fake_cloud_factory
) -> None:
    """Click a branch, select a skill, click the branch again. One task."""
    branch, skill, stage, factory, button = _skill_chain(
        fake_gh, harness, CursorCloudFactory
    )
    input = factory.member_id

    branch.click(button)
    _select_skill(harness, skill, "alpha")
    branch.click(button)

    found, launches = _receive(
        harness, CursorCloudFactory, redis_client, fake_cloud_factory, input, 1,
        "the skill task",
    )
    _assert_task(found, launches[0], instructions=_skill_text("alpha"), ref="topic")
    assert _held(harness, stage) is None

    # The second click must not leave a window that publishes again.
    _let_the_arm_close()
    harness.pump(2)
    CursorCloudFactory.poll_orders()
    assert len(fake_cloud_factory.launches) == 1
    assert _held(harness, stage) is None


def test_a_skill_change_sends_only_on_the_next_click(
    fake_gh, harness, redis_client, CursorCloudFactory, fake_cloud_factory
) -> None:
    """Work Stage sends on WHEN only: choosing a skill never dispatches by itself."""
    branch, skill, stage, factory, button = _skill_chain(
        fake_gh, harness, CursorCloudFactory
    )
    input = factory.member_id
    # No skill is chosen yet: the click sends nothing, and choosing one is not a trigger.
    branch.click(button)
    _let_the_arm_close()
    _select_skill(harness, skill, "alpha")
    harness.pump(5)
    assert _held(harness, stage) is None
    assert fake_cloud_factory.launches == []

    branch.click(button)
    found, launches = _receive(
        harness, CursorCloudFactory, redis_client, fake_cloud_factory, input, 1,
        "the skill task",
    )
    _assert_task(found, launches[0], instructions=_skill_text("alpha"), ref="topic")
    assert _held(harness, stage) is None

    # A new skill alone sends nothing. The next click sends it.
    _let_the_arm_close()
    _select_skill(harness, skill, "beta")
    harness.pump(5)
    CursorCloudFactory.poll_orders()
    assert len(fake_cloud_factory.launches) == 1
    branch.click(button)
    found, launches = _receive(
        harness, CursorCloudFactory, redis_client, fake_cloud_factory, input, 2,
        "the second skill task",
    )
    _assert_task(found, launches[1], instructions=_skill_text("beta"), ref="topic")
    assert _held(harness, stage) is None
    _let_the_arm_close()
    harness.pump(2)
    CursorCloudFactory.poll_orders()
    assert len(fake_cloud_factory.launches) == 2


def test_a_freehand_command_on_an_issue_reaches_the_factory_once(
    fake_gh, harness, redis_client, CursorCloudFactory, fake_cloud_factory, monkeypatch
) -> None:
    """Commit a prompt, click an issue. One task names the issue."""
    gate, prompt, stage, factory = _issue_chain(fake_gh, harness, CursorCloudFactory)
    input = factory.member_id
    _commit(prompt, monkeypatch, PROMPT)
    gate.click("ticket_btn_41")

    found, launches = _receive(
        harness, CursorCloudFactory, redis_client, fake_cloud_factory, input, 1,
        "the issue task",
    )
    _assert_task(
        found, launches[0], instructions=_issue_text(41), issue="41"
    )
    assert _held(harness, stage) is None
    assert gate.exists("ticket_btn_41")


def test_issue_clicks_send_one_task_each_and_a_commit_sends_none(
    fake_gh, harness, redis_client, CursorCloudFactory, fake_cloud_factory, monkeypatch
) -> None:
    """One task per issue click. A committed prompt never sends by itself."""
    gate, prompt, stage, factory = _issue_chain(fake_gh, harness, CursorCloudFactory)
    input = factory.member_id

    # No prompt yet: the click sends nothing, and committing one is not a trigger.
    gate.click("ticket_btn_41")
    _let_the_arm_close()
    _commit(prompt, monkeypatch, PROMPT)
    harness.pump(5)
    assert _held(harness, stage) is None
    assert fake_cloud_factory.launches == []
    gate.click("ticket_btn_41")
    found, launches = _receive(
        harness, CursorCloudFactory, redis_client, fake_cloud_factory, input, 1,
        "the held issue task",
    )
    _assert_task(found, launches[0], instructions=_issue_text(41), issue="41")
    assert _held(harness, stage) is None

    # The prompt is committed. Each click adds one task.
    for number, count in ((42, 2), (43, 3)):
        gate.click(f"ticket_btn_{number}")
        found, launches = _receive(
            harness, CursorCloudFactory, redis_client, fake_cloud_factory, input, count,
            f"issue {number}",
        )
        _assert_task(
            found, launches[-1], instructions=_issue_text(number), issue=str(number)
        )
        assert _held(harness, stage) is None
    CursorCloudFactory.poll_orders()
    assert len(fake_cloud_factory.launches) == 3


def test_the_classic_work_order_path_still_reaches_the_factory(
    fake_gh, harness, redis_client, CursorCloudFactory, fake_cloud_factory
) -> None:
    """Issue Selector in WORK_ORDER mode, WHEN left open. The pre-#431 path."""
    body = "Cover the widget module with tests."
    fake_gh.add_issue(41, "add-widget-tests", body)
    gate = harness.drop("IssueSelector")
    attach_git(harness, gate, REPO)
    factory = attach_factory(harness, gate, CursorCloudFactory)
    stage = harness.driver_for("TaskStage")
    attach_model(harness, stage, MODEL)
    _poll_issues(harness, gate)
    harness.wait_for_widget(gate, "ticket_btn_41")
    gate.click("ticket_btn_41")

    found, launches = _receive(
        harness, CursorCloudFactory, redis_client, fake_cloud_factory, factory.member_id, 1,
        "the classic task",
    )
    _assert_task(found, launches[0], instructions=body, issue="41")
    assert _held(harness, stage) is None
    harness.wait_until(
        lambda: not gate.exists("ticket_btn_41"),
        message="the sent issue to leave the selector",
    )
