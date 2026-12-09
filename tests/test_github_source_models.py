"""Models of the GitHub sources (#499): GhAccessNode and CursorSkill.

Headless: each model runs on a ``samdesk_runtime.ModelHost`` with no Dear
PyGui, no canvas and no Redis, as a graph runner hosts it, against the repo's
``fake_gh`` (``samdesk_contracts.human_gate.github_request`` swapped for canned
answers). The canvas still hosts the same classes through
``samdesk_ui.hosted_model`` (its view tests are the older ``test_gh_access_node``,
``test_git_preview`` and ``test_cursor_skill``).
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping

import pytest

from samdesk_contracts.actions import PinSpec
from samdesk_contracts.human_gate import GitHubResult
from samdesk_contracts.runner.model import ModelContext, NodeModel, check_model_class
from samdesk_contracts.runner.protocol import E_BAD_REQUEST
from samdesk_runtime import ModelHost, RunnerError, Scheduler

import gh_access_model
from cursor_skill_model import CursorSkillModel, command_for
from gh_access_model import GhAccessModel, poll_wait_sec

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"

MODELS = {
    "GhAccessNode": GhAccessModel,
    "CursorSkill": CursorSkillModel,
}

URL = "https://github.com/acme/widgets"
ALPHA = ".cursor/skills/alpha/SKILL.md"
BETA = ".cursor/skills/beta/SKILL.md"
WAIT = 5.0


def conn(src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> dict[str, Any]:
    return {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }


class Sink(NodeModel):
    """Records what reaches its inputs."""

    node_name = "Sink"
    pins = (
        PinSpec("repo", "repo", "in"),
        PinSpec("target", "target", "in"),
        PinSpec("command", "command", "in"),
    )

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.values: list[tuple[str, Any]] = []

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def on_value(self, pin: str, value: Any) -> None:
        self.values.append((pin, value))

    def last(self, pin: str) -> Any:
        found = [value for name, value in self.values if name == pin]
        return found[-1] if found else None


class Feed(NodeModel):
    """Stands in for a GhAccessNode: writes the repo and target a skill node reads."""

    node_name = "Feed"
    pins = (PinSpec("repo", "repo", "out"), PinSpec("target", "target", "out"))

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def put(self, pin: str, value: Any) -> None:
        self.emit_value(pin, value)


@pytest.fixture
def live_host(monkeypatch: pytest.MonkeyPatch):
    """A host on a real-clock scheduler (workers and timers), with a short poll cadence."""
    monkeypatch.setattr(gh_access_model, "POLL_INTERVAL_SEC", 0.05)
    import cursor_skill_model

    monkeypatch.setattr(cursor_skill_model, "POLL_INTERVAL_SEC", 0.05)
    scheduler = Scheduler(name="test")
    yield ModelHost("github", scheduler), scheduler
    scheduler.close()


def status_of(host: ModelHost, member: str) -> str:
    return host.snapshot(member)["state"]["status"]


# --- the contract ---------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(MODELS))
def test_every_model_fits_the_contract(name: str) -> None:
    cls = MODELS[name]
    assert check_model_class(cls) == []
    assert cls.node_name == name


@pytest.mark.parametrize("name", sorted(MODELS))
def test_the_model_declares_the_same_pins_and_actions_as_the_view(name: str) -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(name)
    spec = entry.get_model_spec()
    assert spec.name == name and spec.model is MODELS[name]
    actions = __import__(f"{entry.__name__.removesuffix('_node')}_actions")
    assert spec.model.pins == actions.PINS
    assert spec.model.actions == actions.ACTIONS


def test_loading_the_model_specs_imports_no_dear_pygui() -> None:
    """The runner imports each entry module for ``get_model_spec``; the view stays unloaded."""
    names = sorted(MODELS)
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        "from samdesk_contracts.runner.model import check_model_class\n"
        f"for name in {names!r}:\n"
        "    spec = load_model_spec(name)\n"
        "    assert spec is not None and spec.name == name, name\n"
        "    assert check_model_class(spec.model) == [], name\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'samdesk_engine'} or m.endswith('_app'))\n"
        "print(','.join(leaked))\n"
    )
    env = {
        "PYTHONPATH": str(SOURCE / "contracts"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "SAMDESK_LOGS_ROOT": os.environ.get("SAMDESK_LOGS_ROOT", ""),
    }
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_the_runner_catalog_finds_both_models() -> None:
    from samdesk_runtime.runner.catalog import ModelCatalog

    catalog = ModelCatalog()
    for name, cls in MODELS.items():
        entry = catalog.lookup(name)
        assert entry.model is cls and not entry.failed and entry.problem == "", name


# --- GhAccessNode ---------------------------------------------------------------


def test_gh_access_lists_branches_and_broadcasts_url_and_branch(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.branches = ["dev", "main"]
    host.add_member("g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": URL, "BRANCH": "main"})
    sink = host.add_member("s", "Sink", Sink).model
    host.connect(conn("g", "repo", "s", "repo", "repo"))
    host.connect(conn("g", "target", "s", "target", "target"))
    host.start()
    assert host.call("g", "get_remote_status") == "checking"
    assert scheduler.run_until(lambda: status_of(host, "g") == "reachable", timeout=WAIT)
    state = host.snapshot("g")["state"]
    assert state["branches"] == ["dev", "main"] and state["branch"] == "main"
    assert sink.last("repo") == URL and sink.last("target") == "main"

    host.call("g", "set_branch", {"branch": "dev"})
    assert sink.last("target") == "dev"
    assert host.snapshot("g")["parameters"] == {"GIT_URL": URL, "BRANCH": "dev"}
    assert host.call("g", "get_remote_status") == "reachable"


def test_gh_access_clears_a_saved_branch_the_repo_no_longer_has(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.branches = ["main"]
    host.add_member("g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": URL, "BRANCH": "gone"})
    host.start()
    assert scheduler.run_until(lambda: host.snapshot("g")["state"]["branches"] == ["main"], timeout=WAIT)
    assert host.snapshot("g")["state"]["branch"] == ""
    assert host.snapshot("g")["outputs"]["target"] == ""
    assert host.snapshot("g")["parameters"]["BRANCH"] == ""


def test_gh_access_blank_url_is_idle_and_polls_nothing(fake_gh, live_host) -> None:
    host, scheduler = live_host
    host.add_member("g", "GhAccessNode", GhAccessModel)
    host.start()
    assert host.call("g", "get_remote_status") == "idle"
    scheduler.run_until(lambda: False, timeout=0.3)
    assert fake_gh.calls == []
    assert host.snapshot("g")["outputs"] == {"repo": "", "target": ""}


def test_gh_access_set_url_resets_branches_and_follows_the_lamp(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.branches = ["dev", "main"]
    host.add_member("g", "GhAccessNode", GhAccessModel)
    host.start()
    host.call("g", "set_gh_url", {"url": f"  {URL}  "})
    assert host.snapshot("g")["state"]["url"] == URL
    assert host.call("g", "get_remote_status") == "checking"
    assert scheduler.run_until(lambda: status_of(host, "g") == "reachable", timeout=WAIT)
    host.call("g", "set_branch", {"branch": "dev"})

    fake_gh.branches = ["topic"]
    host.call("g", "set_gh_url", {"url": "https://github.com/acme/other"})
    state = host.snapshot("g")["state"]
    assert state["branch"] == "" and state["branches"] == [] and state["status"] == "checking"
    assert scheduler.run_until(lambda: host.snapshot("g")["state"]["branches"] == ["topic"], timeout=WAIT)

    fake_gh.repo_error = "Not Found"
    host.call("g", "set_gh_url", {"url": URL})
    assert scheduler.run_until(lambda: status_of(host, "g") == "unreachable", timeout=WAIT)
    assert host.snapshot("g")["state"]["error"]

    host.call("g", "set_gh_url", {"url": "   "})
    assert host.call("g", "get_remote_status") == "idle"
    assert host.snapshot("g")["outputs"]["repo"] == ""
    assert host.snapshot("g")["parameters"]["GIT_URL"] == ""


def test_gh_access_rejects_a_bad_action_call(live_host) -> None:
    host, _ = live_host
    host.add_member("g", "GhAccessNode", GhAccessModel)
    host.start()
    with pytest.raises(RunnerError) as caught:
        host.call("g", "set_gh_url", {})
    assert caught.value.code == E_BAD_REQUEST


def test_gh_access_a_design_command_can_set_the_url(fake_gh, live_host) -> None:
    host, scheduler = live_host
    host.add_member("g", "GhAccessNode", GhAccessModel)
    host.start()
    host.set_parameters("g", {"GIT_URL": URL})
    assert host.snapshot("g")["state"]["url"] == URL
    assert scheduler.run_until(lambda: status_of(host, "g") == "reachable", timeout=WAIT)


def test_gh_access_sends_if_none_match_after_the_first_check(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.etag = 'W/"abc"'
    fake_gh.branches = ["main"]
    host.add_member("g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": URL})
    host.start()
    assert scheduler.run_until(lambda: len(fake_gh.matches) >= 2, timeout=WAIT)
    paths = {path for path, _match in fake_gh.matches}
    assert "/repos/acme/widgets" in paths and "/repos/acme/widgets/branches" in paths
    assert status_of(host, "g") == "reachable"
    assert host.snapshot("g")["state"]["branches"] == ["main"]


def test_gh_access_does_not_retry_a_rate_limit_every_tick(monkeypatch, live_host) -> None:
    host, scheduler = live_host
    calls: list[str] = []

    def limited(owner, repo, *, api=None, if_none_match=""):
        calls.append(if_none_match)
        return GitHubResult(
            (False, "HTTP 403: Rate limit exceeded"),
            rate_limited=True,
            remaining=0,
            reset_at=int(time.time()) + 3600,
        )

    monkeypatch.setattr(gh_access_model, "check_repo", limited)
    host.add_member("g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": URL})
    host.start()
    assert scheduler.run_until(lambda: status_of(host, "g") == "unreachable", timeout=WAIT)
    scheduler.run_until(lambda: False, timeout=0.3)
    assert calls == [""]
    assert host.snapshot("g")["state"]["error"] == "Rate limit exceeded"


def test_gh_access_a_new_url_wakes_the_poll_and_a_stale_answer_is_dropped(
    monkeypatch, live_host
) -> None:
    host, scheduler = live_host
    release = threading.Event()
    seen: list[str] = []

    def slow(owner, repo, *, api=None, if_none_match=""):
        seen.append(repo)
        if repo == "widgets":
            release.wait(5)
            return GitHubResult((False, "HTTP 404: Not Found"))
        return GitHubResult((True, ""), etag='W/"z"', remaining=4000)

    monkeypatch.setattr(gh_access_model, "check_repo", slow)
    monkeypatch.setattr(
        gh_access_model,
        "list_branches",
        lambda *args, **kwargs: GitHubResult((True, ["main"], ""), etag='W/"b"', remaining=4000),
    )
    host.add_member("g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": URL})
    host.start()
    assert scheduler.run_until(lambda: "widgets" in seen, timeout=WAIT)
    host.call("g", "set_gh_url", {"url": "https://github.com/acme/other"})
    release.set()
    assert scheduler.run_until(lambda: status_of(host, "g") == "reachable", timeout=WAIT)
    # The old repo's 404 never reached the lamp.
    assert host.snapshot("g")["state"]["url"].endswith("/other")
    assert host.snapshot("g")["state"]["error"] == ""
    assert host.snapshot("g")["state"]["branches"] == ["main"]


def test_gh_access_unsupported_url_is_unreachable(fake_gh, live_host) -> None:
    host, scheduler = live_host
    host.add_member("g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": "not a url"})
    host.start()
    assert scheduler.run_until(lambda: status_of(host, "g") == "unreachable", timeout=WAIT)
    assert host.snapshot("g")["state"]["error"] == "Unsupported GitHub URL"
    assert fake_gh.calls == []


def test_gh_access_a_worker_failure_is_unreachable(monkeypatch, live_host) -> None:
    host, scheduler = live_host

    def boom(owner, repo, *, api=None, if_none_match=""):
        raise OSError("network is down")

    monkeypatch.setattr(gh_access_model, "check_repo", boom)
    host.add_member("g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": URL})
    host.start()
    assert scheduler.run_until(lambda: status_of(host, "g") == "unreachable", timeout=WAIT)
    assert "network is down" in host.snapshot("g")["state"]["error"]


def test_gh_access_stop_cancels_the_poll(fake_gh, live_host) -> None:
    host, scheduler = live_host
    host.add_member("g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": URL})
    host.start()
    assert scheduler.run_until(lambda: status_of(host, "g") == "reachable", timeout=WAIT)
    host.stop()
    scheduler.run_until(lambda: False, timeout=0.2)
    seen = len(fake_gh.calls)
    scheduler.run_until(lambda: False, timeout=0.3)
    assert len(fake_gh.calls) == seen


def test_gh_access_restores_the_branch_list_for_the_same_url(live_host) -> None:
    host, _ = live_host
    state = {"url": URL, "branches": ["a", "b"], "status": "reachable"}
    model = host.add_member(
        "g", "GhAccessNode", GhAccessModel, parameters={"GIT_URL": URL}, state=state
    ).model
    assert model.state()["branches"] == ["a", "b"]
    model.restore({"url": "https://github.com/acme/other", "branches": ["x"]})
    assert model.state()["branches"] == ["a", "b"]
    model.restore({})
    assert model.state()["url"] == URL


def test_poll_wait_follows_the_budget() -> None:
    assert poll_wait_sec(remaining=10, has_etag=False) == gh_access_model.POLL_BACKOFF_SEC
    assert poll_wait_sec(rate_limited=True, reset_at=2000, now=1000) == 1000


# --- CursorSkill ----------------------------------------------------------------


def arm(host: ModelHost, *, parameters: Mapping[str, str] | None = None):
    feed = host.add_member("f", "Feed", Feed).model
    skill = host.add_member("k", "CursorSkill", CursorSkillModel, parameters=parameters or {})
    sink = host.add_member("s", "Sink", Sink).model
    host.connect(conn("f", "repo", "k", "repo", "repo"))
    host.connect(conn("f", "target", "k", "target", "target"))
    host.connect(conn("k", "command", "s", "command", "command"))
    return feed, skill.model, sink


def calls_at(fake_gh) -> list[str]:
    return [
        str(query.get("ref") or "")
        for method, path, query, _ in fake_gh.calls
        if method == "GET" and "/contents/" in path
    ]


def test_cursor_skill_idle_without_a_repo(fake_gh, live_host) -> None:
    host, scheduler = live_host
    arm(host)
    host.start()
    assert host.snapshot("k")["state"]["status"] == "idle"
    assert host.call("k", "LIST_SKILLS") == []
    assert host.call("k", "SELECT_SKILL", {"skill": "alpha"}) is False
    scheduler.run_until(lambda: False, timeout=0.2)
    assert fake_gh.calls == []


def test_cursor_skill_lists_at_the_target_ref_and_broadcasts_the_choice(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.add_file(ALPHA, "from topic\n", ref="topic")
    fake_gh.add_file(".cursor/skills/pack/qa/SKILL.md", "nested\n", ref="topic")
    fake_gh.add_file(BETA, "from dev\n", ref="dev")
    feed, skill, sink = arm(host)
    host.start()
    feed.put("repo", URL)
    feed.put("target", "topic")
    assert host.snapshot("k")["state"]["status"] == "listing"
    assert scheduler.run_until(lambda: host.call("k", "LIST_SKILLS") == ["alpha", "pack/qa"], timeout=WAIT)
    assert host.snapshot("k")["state"]["status"] == "connected"
    assert set(calls_at(fake_gh)) == {"topic"}

    assert host.call("k", "SELECT_SKILL", {"skill": "nope"}) is False
    assert host.call("k", "SELECT_SKILL", {"skill": "alpha"}) is True
    assert sink.last("command") == command_for("alpha", "from topic\n")
    assert host.snapshot("k")["parameters"] == {"SKILL": "alpha"}
    assert host.snapshot("k")["state"]["skill"] == "alpha"


def test_cursor_skill_relists_when_the_target_changes(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.add_file(ALPHA, "from dev\n", ref="dev")
    fake_gh.add_file(ALPHA, "from topic\n", ref="topic")
    fake_gh.add_file(BETA, "only topic\n", ref="topic")
    feed, skill, sink = arm(host)
    host.start()
    feed.put("repo", URL)
    feed.put("target", "dev")
    assert scheduler.run_until(lambda: host.call("k", "LIST_SKILLS") == ["alpha"], timeout=WAIT)
    host.call("k", "SELECT_SKILL", {"skill": "alpha"})

    feed.put("target", "topic")
    assert host.call("k", "LIST_SKILLS") == []
    assert sink.last("command") == ""
    assert scheduler.run_until(lambda: host.call("k", "LIST_SKILLS") == ["alpha", "beta"], timeout=WAIT)
    # The same skill on the new branch broadcasts that branch's text.
    assert sink.last("command") == command_for("alpha", "from topic\n")


def test_cursor_skill_drops_a_choice_that_is_gone(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.add_file(ALPHA, "a\n", ref="dev")
    fake_gh.add_file(BETA, "b\n", ref="topic")
    feed, skill, sink = arm(host, parameters={"SKILL": "alpha"})
    host.start()
    feed.put("repo", URL)
    feed.put("target", "dev")
    assert scheduler.run_until(lambda: sink.last("command") == command_for("alpha", "a\n"), timeout=WAIT)
    feed.put("target", "topic")
    assert scheduler.run_until(lambda: host.call("k", "LIST_SKILLS") == ["beta"], timeout=WAIT)
    assert host.snapshot("k")["state"]["skill"] == ""
    assert host.snapshot("k")["parameters"] == {"SKILL": ""}
    assert sink.last("command") == ""


def test_cursor_skill_without_a_target_reads_the_default_branch(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.add_file(ALPHA, "a\n")
    fake_gh.add_file(BETA, "b\n", ref="dev")
    feed, _skill, _sink = arm(host)
    host.start()
    feed.put("repo", URL)
    assert scheduler.run_until(lambda: host.call("k", "LIST_SKILLS") == ["alpha"], timeout=WAIT)
    assert set(calls_at(fake_gh)) == {""}


def test_cursor_skill_unreachable_repo_is_an_error_with_no_list(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.repo_error = "Not Found"
    feed, _skill, _sink = arm(host)
    host.start()
    feed.put("repo", URL)
    assert scheduler.run_until(lambda: host.snapshot("k")["state"]["status"] == "error", timeout=WAIT)
    assert host.snapshot("k")["state"]["error"]
    assert host.call("k", "LIST_SKILLS") == []
    assert host.call("k", "SELECT_SKILL", {"skill": "alpha"}) is False


def test_cursor_skill_unsupported_url_is_an_error(fake_gh, live_host) -> None:
    host, scheduler = live_host
    feed, _skill, _sink = arm(host)
    host.start()
    feed.put("repo", "not a url")
    assert scheduler.run_until(lambda: host.snapshot("k")["state"]["status"] == "error", timeout=WAIT)
    assert host.snapshot("k")["state"]["error"] == "unsupported url"
    assert fake_gh.calls == []


def test_cursor_skill_rate_limit_keeps_the_list_and_waits(monkeypatch, live_host) -> None:
    import cursor_skill_model

    host, scheduler = live_host
    answers = [
        cursor_skill_model.SkillSnapshot(ok=True, skills={"alpha": "a\n"}, etag='W/"1"'),
        cursor_skill_model.SkillSnapshot(
            ok=False,
            skills=None,
            error="Rate limit exceeded",
            rate_limited=True,
            reset_at=int(time.time()) + 3600,
        ),
    ]
    seen: list[str] = []

    def load(owner, repo, ref="", *, if_none_match="", api=None):
        seen.append(if_none_match)
        return answers.pop(0) if len(answers) > 1 else answers[0]

    monkeypatch.setattr(cursor_skill_model, "load_skills", load)
    feed, _skill, sink = arm(host)
    host.start()
    feed.put("repo", URL)
    assert scheduler.run_until(lambda: host.call("k", "LIST_SKILLS") == ["alpha"], timeout=WAIT)
    assert seen[0] == ""
    assert scheduler.run_until(lambda: host.snapshot("k")["state"]["status"] == "rate limited", timeout=WAIT)
    assert seen[1] == 'W/"1"'  # the second read was conditional on the first's ETag
    assert host.call("k", "LIST_SKILLS") == ["alpha"]
    scheduler.run_until(lambda: False, timeout=0.3)
    assert len(seen) == 2  # waits until the reset, not every tick


def test_cursor_skill_cut_cable_goes_idle(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.add_file(ALPHA, "a\n")
    feed, _skill, sink = arm(host)
    host.start()
    feed.put("repo", URL)
    assert scheduler.run_until(lambda: host.call("k", "LIST_SKILLS") == ["alpha"], timeout=WAIT)
    host.call("k", "SELECT_SKILL", {"skill": "alpha"})
    feed.put("repo", None)
    assert host.snapshot("k")["state"]["status"] == "idle"
    assert host.call("k", "LIST_SKILLS") == []
    assert sink.last("command") == ""


def test_cursor_skill_stop_cancels_the_poll(fake_gh, live_host) -> None:
    host, scheduler = live_host
    fake_gh.add_file(ALPHA, "a\n")
    feed, _skill, _sink = arm(host)
    host.start()
    feed.put("repo", URL)
    assert scheduler.run_until(lambda: host.call("k", "LIST_SKILLS") == ["alpha"], timeout=WAIT)
    host.stop()
    scheduler.run_until(lambda: False, timeout=0.2)
    seen = len(fake_gh.calls)
    scheduler.run_until(lambda: False, timeout=0.3)
    assert len(fake_gh.calls) == seen
