"""Cursor Skill: skills at a target branch, from the GitHub contents API.

The module-level reader (``load_skills``, ``command_for``) is tested here
without a canvas. The model (listing at the target ref, relisting on a new
target, the default branch, a choice that is gone, errors) is headless in
``test_github_source_models``. The canvas tests keep the view on a viewer of
an in-process runner: the dropdown, the status lamp, a pick reaching the
runner, and save.
"""

from __future__ import annotations

import json

import pytest
from conftest import wire_pins
from samdesk_contracts.chrome import STATUS_FAIL
from samdesk_ui.cables import pin_tag

from cursor_skill_app import command_for, list_skills, load_skills, select_skill

REPO = "https://github.com/acme/widgets"
ALPHA = ".cursor/skills/alpha/SKILL.md"
BETA = ".cursor/skills/beta/SKILL.md"
NESTED = ".cursor/skills/pack/visual-qa/SKILL.md"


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


def _out(harness, skill):
    return harness.board.cables.values.get(pin_tag(skill.tag_prefix, "command", "out"))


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
    harness.settle()
    return git, skill


def _listed(harness, skill, names: list[str]) -> None:
    harness.wait_until(lambda: skill.items("skill") == names, message=f"the dropdown to list {names}")


@pytest.mark.canvas
def test_the_dropdown_lists_skills_at_the_target_ref(fake_gh, harness) -> None:
    fake_gh.add_file(ALPHA, "Alpha\n", ref="topic")
    fake_gh.add_file(BETA, "Beta\n", ref="dev")
    _git, skill = _arm(harness, fake_gh, "topic")

    _listed(harness, skill, ["alpha"])
    assert harness.act(skill, "LIST_SKILLS") == ["alpha"]
    harness.wait_until(lambda: skill.get("status_text") == "connected", message="connected")
    assert skill.shown("status_text") is False
    assert any(ref == "topic" for _path, ref in _content_calls(fake_gh))


@pytest.mark.canvas
def test_picking_a_skill_broadcasts_the_skill_file_and_saves_it(fake_gh, harness) -> None:
    body = "Do the thing.\n"
    fake_gh.add_file(ALPHA, body, ref="topic")
    _git, skill = _arm(harness, fake_gh, "topic")
    _listed(harness, skill, ["alpha"])

    assert harness.act(skill, "SELECT_SKILL", skill="nope") is False
    skill.select("skill", "alpha")  # the dropdown sends SELECT_SKILL
    harness.settle()
    sent = command_for("alpha", body)
    harness.wait_until(lambda: _out(harness, skill) == sent, message="the skill file on the command pin")
    assert skill.get("skill") == "alpha"

    harness.board.save_graph()
    harness.settle()
    saved = json.loads(harness.graph_path.read_text(encoding="utf-8"))
    assert saved["members"][skill.member_id]["parameters"] == {"SKILL": "alpha"}


@pytest.mark.canvas
def test_changing_target_relists_the_dropdown(fake_gh, harness) -> None:
    fake_gh.add_file(ALPHA, "from dev\n", ref="dev")
    fake_gh.add_file(BETA, "from topic\n", ref="topic")
    git, skill = _arm(harness, fake_gh, "dev")
    _listed(harness, skill, ["alpha"])
    assert harness.act(skill, "SELECT_SKILL", skill="alpha") is True

    git.select("branch", "topic")
    _listed(harness, skill, ["beta"])
    harness.wait_until(
        lambda: skill.get("skill") == "" and _out(harness, skill) == "",
        message="the gone skill to leave the dropdown and the pin",
    )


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
    assert skill.items("skill") == []
    assert harness.act(skill, "LIST_SKILLS") == []
    assert harness.act(skill, "SELECT_SKILL", skill="alpha") is False
