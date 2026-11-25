"""Cursor Skill: skills at a target branch, from the GitHub contents API."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from conftest import wire_pins
from samdesk_contracts.chrome import STATUS_FAIL
from samdesk_ui.cables import add_command_pin, connected_command, pin_tag

from cursor_skill_app import command_for, list_skills, load_skills, select_skill

REPO = "https://github.com/acme/widgets"
ALPHA = ".cursor/skills/alpha/SKILL.md"
BETA = ".cursor/skills/beta/SKILL.md"
NESTED = ".cursor/skills/pack/visual-qa/SKILL.md"


def _command_value(text: str) -> dict[str, str]:
    """The COMMAND dict ``broadcast_command`` holds for ``text``."""
    body = str(text or "").strip()
    if not body:
        return {}
    title = next((line.strip() for line in body.splitlines() if line.strip()), "")
    payload = {"instructions": body}
    if title:
        payload["title"] = title
    return payload


def _content_calls(fake_gh) -> list[tuple[str, str]]:
    found = []
    for method, path, query, _body in fake_gh.calls:
        if method == "GET" and "/contents/" in path:
            found.append((path, str(query.get("ref") or "")))
    return found


def test_missing_host_lists_nothing_and_selects_nothing() -> None:
    assert list_skills("missing") == []
    assert select_skill("missing", "alpha") is False


def test_command_names_the_skill_and_its_path() -> None:
    assert command_for("pack/visual-qa", "Do the thing.\n") == (
        "skill pack/visual-qa · .cursor/skills/pack/visual-qa/SKILL.md\nDo the thing.\n"
    )


def test_load_skills_at_a_ref_includes_nested_directories(fake_gh) -> None:
    fake_gh.add_file(ALPHA, "Alpha\n", ref="topic")
    fake_gh.add_file(NESTED, "Nested\n", ref="topic")
    fake_gh.add_file(".cursor/skills/notes/README.md", "not a skill\n", ref="topic")
    fake_gh.add_file(".cursor/skills/.hidden/SKILL.md", "hidden\n", ref="topic")
    fake_gh.add_file(BETA, "Beta\n", ref="dev")

    snap = load_skills("acme", "widgets", "topic")

    assert snap.ok and snap.skills is not None
    assert sorted(snap.skills) == ["alpha", "pack/visual-qa"]
    assert snap.skills["alpha"] == "Alpha\n"
    assert snap.skills["pack/visual-qa"] == "Nested\n"
    calls = _content_calls(fake_gh)
    assert calls
    assert all(ref == "topic" for _path, ref in calls)
    assert any(path.endswith("/contents/.cursor/skills") for path, _ref in calls)


def test_load_skills_without_a_ref_uses_the_default_branch(fake_gh) -> None:
    fake_gh.default_branch = "main"
    fake_gh.add_file(ALPHA, "Alpha\n")
    fake_gh.add_file(BETA, "Beta\n", ref="dev")

    snap = load_skills("acme", "widgets", "")

    assert snap.ok and list(snap.skills or {}) == ["alpha"]
    assert _content_calls(fake_gh)
    assert all(ref == "" for _path, ref in _content_calls(fake_gh))


def test_a_missing_skills_directory_on_a_live_repo_is_empty(fake_gh) -> None:
    snap = load_skills("acme", "widgets", "dev")
    assert snap.ok and snap.skills == {}


def test_an_unreachable_repo_is_not_an_empty_skill_list(fake_gh) -> None:
    fake_gh.repo_error = "Not Found"
    snap = load_skills("acme", "widgets", "dev")
    assert not snap.ok
    assert snap.skills is None
    assert snap.error


def test_conditional_read_sends_if_none_match() -> None:
    from samdesk_contracts.human_gate import GitHubResult

    seen: list[dict] = []

    def api(method, path, **kwargs):
        _ = method, path
        seen.append(kwargs)
        return GitHubResult((True, None, ""), not_modified=True, etag='W/"skills"')

    snap = load_skills("acme", "widgets", "dev", if_none_match='W/"skills"', api=api)
    assert snap.not_modified and snap.skills is None
    assert snap.etag == 'W/"skills"'
    assert seen[0]["query"] == {"ref": "dev"}
    assert seen[0]["if_none_match"] == 'W/"skills"'


def test_a_rate_limit_is_not_a_successful_empty_list() -> None:
    from samdesk_contracts.human_gate import GitHubResult

    def api(method, path, **kwargs):
        _ = method, path, kwargs
        return GitHubResult(
            (False, None, "HTTP 403: rate limit"),
            rate_limited=True,
            remaining=0,
        )

    snap = load_skills("acme", "widgets", "dev", api=api)
    assert snap.rate_limited and not snap.ok
    assert snap.skills is None


def _command_input() -> str:
    from samdesk_canvas.board.samdesk_member import NODE_EDITOR

    tag = "samdesk::skill-input"
    if not dpg.does_item_exist(tag):
        dpg.add_node(label="input", parent=NODE_EDITOR, tag=tag, pos=(760, 40))
    add_command_pin(tag, role="in", node="Input", caption="")
    return tag


def _arm(harness, fake_gh, branch: str):
    """A skill node cabled to a repo whose selected branch is ``branch``."""
    fake_gh.branches = ["dev", "topic"]
    git = harness.drop("GhAccessNode")
    git.type_into("git_url", REPO)
    harness.wait_until(
        lambda: branch in git.items("branch"),
        message=f"the branch list to include {branch}",
    )
    git.select("branch", branch)
    skill = harness.drop("CursorSkill")
    wire_pins(harness, git, "repo", skill, "repo")
    wire_pins(harness, git, "target", skill, "target")
    return git, skill


@pytest.mark.canvas
def test_the_dropdown_lists_skills_at_the_target_ref(fake_gh, harness) -> None:
    fake_gh.add_file(ALPHA, "Alpha\n", ref="topic")
    fake_gh.add_file(BETA, "Beta\n", ref="dev")
    _git, skill = _arm(harness, fake_gh, "topic")

    harness.wait_until(
        lambda: list_skills(skill.tag_prefix) == ["alpha"],
        message="skills at topic",
    )
    assert skill.get("status_text") == "connected"
    assert any(ref == "topic" for _path, ref in _content_calls(fake_gh))


@pytest.mark.canvas
def test_changing_target_relists_and_drops_a_skill_that_is_gone(fake_gh, harness) -> None:
    fake_gh.add_file(ALPHA, "from dev\n", ref="dev")
    fake_gh.add_file(BETA, "from topic\n", ref="topic")
    git, skill = _arm(harness, fake_gh, "dev")
    harness.wait_until(
        lambda: list_skills(skill.tag_prefix) == ["alpha"],
        message="skills at dev",
    )
    assert select_skill(skill.tag_prefix, "alpha") is True
    assert "from dev" in (
        harness.board.cables.values.get(pin_tag(skill.tag_prefix, "command", "out")) or {}
    ).get("instructions", "")

    git.select("branch", "topic")
    harness.wait_until(
        lambda: list_skills(skill.tag_prefix) == ["beta"],
        message="skills to follow the branch",
    )
    assert skill.get("skill") == ""
    assert harness.board.cables.values.get(pin_tag(skill.tag_prefix, "command", "out")) == {}
    text = (
        harness.board.cables.values.get(pin_tag(skill.tag_prefix, "command", "out")) or {}
    ).get("instructions", "")
    assert "from dev" not in text


@pytest.mark.canvas
def test_the_same_skill_on_the_new_branch_broadcasts_that_text(fake_gh, harness) -> None:
    fake_gh.add_file(ALPHA, "from dev\n", ref="dev")
    fake_gh.add_file(ALPHA, "from topic\n", ref="topic")
    git, skill = _arm(harness, fake_gh, "dev")
    harness.wait_until(
        lambda: list_skills(skill.tag_prefix) == ["alpha"],
        message="alpha on dev",
    )
    assert select_skill(skill.tag_prefix, "alpha") is True

    git.select("branch", "topic")
    want = _command_value(command_for("alpha", "from topic\n"))
    harness.wait_until(
        lambda: harness.board.cables.values.get(pin_tag(skill.tag_prefix, "command", "out")) == want,
        message="the command to follow the branch",
    )
    assert skill.get("skill") == "alpha"


@pytest.mark.canvas
def test_select_broadcasts_the_skill_file_to_a_command_input(fake_gh, harness) -> None:
    body = "Do the thing.\n"
    fake_gh.add_file(ALPHA, body, ref="topic")
    _git, skill = _arm(harness, fake_gh, "topic")
    input = _command_input()
    ok, note = harness.board.connect(
        pin_tag(skill.tag_prefix, "command", "out"),
        pin_tag(input, "command", "in"),
    )
    assert ok, note
    harness.wait_until(
        lambda: list_skills(skill.tag_prefix) == ["alpha"],
        message="alpha to be listed",
    )

    assert select_skill(skill.tag_prefix, "nope") is False
    assert select_skill(skill.tag_prefix, "alpha") is True
    sent = _command_value(command_for("alpha", body))
    assert harness.board.cables.values.get(pin_tag(skill.tag_prefix, "command", "out")) == sent
    assert connected_command(input) == sent
    assert "Do the thing." in connected_command(input)["instructions"]
    assert skill.get("skill") == "alpha"


@pytest.mark.canvas
def test_the_selected_skill_persists_on_the_graph(fake_gh, harness) -> None:
    from cursor_skill_app import read_parameters

    body = "Keep me.\n"
    fake_gh.add_file(ALPHA, body, ref="topic")
    _git, skill = _arm(harness, fake_gh, "topic")
    harness.wait_until(
        lambda: list_skills(skill.tag_prefix) == ["alpha"],
        message="alpha to be listed",
    )
    assert select_skill(skill.tag_prefix, "alpha") is True
    assert read_parameters(skill.tag_prefix) == {"SKILL": "alpha"}

    harness.board.save_graph()
    harness.load_graph(harness.model.path)
    restored = harness.driver_for("CursorSkill")
    want = _command_value(command_for("alpha", body))
    harness.wait_until(
        lambda: restored.get("skill") == "alpha"
        and harness.board.cables.values.get(pin_tag(restored.tag_prefix, "command", "out")) == want,
        message="the saved skill to broadcast again",
    )
    assert read_parameters(restored.tag_prefix) == {"SKILL": "alpha"}


@pytest.mark.canvas
def test_no_target_cable_reads_the_default_branch(fake_gh, harness) -> None:
    fake_gh.default_branch = "main"
    fake_gh.add_file(ALPHA, "Alpha\n")
    fake_gh.add_file(BETA, "Beta\n", ref="dev")
    skill = harness.drop("CursorSkill")
    git = harness.drop("GhAccessNode")
    git.type_into("git_url", REPO)
    wire_pins(harness, git, "repo", skill, "repo")

    harness.wait_until(
        lambda: list_skills(skill.tag_prefix) == ["alpha"],
        message="skills on the default branch",
    )
    assert all(ref == "" for _path, ref in _content_calls(fake_gh))


@pytest.mark.canvas
def test_an_unreachable_repo_sets_the_error_status(fake_gh, harness) -> None:
    fake_gh.repo_error = "Not Found"
    skill = harness.drop("CursorSkill")
    git = harness.drop("GhAccessNode")
    git.type_into("git_url", REPO)
    wire_pins(harness, git, "repo", skill, "repo")

    harness.wait_until(
        lambda: skill.get("status_text") == "error",
        message="the error status",
    )
    assert skill.user_data("conn_light") == STATUS_FAIL
    assert list_skills(skill.tag_prefix) == []
    assert select_skill(skill.tag_prefix, "alpha") is False
