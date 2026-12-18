"""The canvas manager and the real agent-host runner, end to end (#555 + #569).

Root and the slot users, as in ``test_agent_host.py`` (it skips otherwise). The
runner, the manager and the runtime are the real ones; only the CLI is the fake
shell script, and GitHub is the fake REST double (it learns of a "pull request"
from the file the shim appends to). Git clones from a local bare repository
through ``url.<path>.insteadOf``, so the job carries the real
``https://github.com/acme/widgets`` URL.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from samdesk_contracts.wire import claude_code as wire
from samdesk_contracts.wire import cloud as cloud_wire

import test_agent_host as agent_host_tests
from test_agent_host import Harness, make  # noqa: F401  (the fixture)
from test_claude_code_factory import REPO, Env, FakeGithub, TraceBus

pytestmark = agent_host_tests.pytestmark


@pytest.fixture
def world(make, monkeypatch):  # noqa: F811
    harness = make(poll_sec=0.05)
    harness.config.gitconfig_extra += f'[url "{harness.origin}"]\n\tinsteadOf = {REPO}\n'
    # The canvas side, pointed at the runner's control volume.
    # Env's control volume is ``<root>/control``: the very directory the runner serves.
    env = Env(harness.root, monkeypatch)
    env.gh.branches.update({"dev": "sha-dev", "main": "sha-main"})
    env.harness = harness
    return env


def _sync_prs(world: Env) -> None:
    """Teach the fake GitHub about pull requests the shim "opened"."""
    path = world.harness.bin / "prs.jsonl"
    known = {pr["number"] for pr in world.gh.prs}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        if row["number"] not in known:
            world.gh.prs.append({"number": row["number"], "head": row["head"], "base": row["base"], "state": "open"})


def _wait_settled(world: Env, order_id: str, timeout: float = 40.0, manager=None) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _sync_prs(world)
        (manager or world.manager).poll_runs(force=True)
        row = world.settled(order_id)
        if row:
            return row
        time.sleep(0.1)
    raise AssertionError(f"not settled: {world.run_hash(order_id)} {world.harness.state(order_id)}")


def test_a_job_goes_through_the_runner_and_the_pull_request_settles_it(world: Env) -> None:
    world.harness.start()
    order_id = world.post("SHIM:PRFILE make the change")
    assert world.manager.poll_orders() == 1
    row = _wait_settled(world, order_id)
    assert row["status"] == "finished" and row["pr_url"] == f"{REPO}/pull/1"
    state = world.harness.state(order_id)
    assert state["status"] == "exited" and state["exit_code"] == 0 and state["uid"] != 0
    job = world.control.read_job(order_id)
    assert state["branch"] == job["branch"] and job["branch"] in agent_host_tests._git("branch", "--list", cwd=world.harness.origin)
    kinds = world.trace.kinds(f"cc-{order_id}")
    assert kinds[0] == "run" and "assistant" in kinds and "result" in kinds
    # The agent's prompt carried the placeholders filled in, with the title and body as files.
    prompt = world.harness.prompt()
    assert f"{world.harness.work}/.home/{order_id}/pr-title.txt" in prompt and "{HOME}" not in prompt
    assert (world.harness.work / ".home" / order_id / "pr-title.txt").read_text() == "Fix the thing"
    assert "ghp_" not in json.dumps(world.redis.hashes, default=str)


def test_cancel_goes_to_the_runner_which_kills_the_agent(world: Env) -> None:
    from agent_host import procs

    world.harness.start()
    order_id = world.post("SHIM:SLEEP wait")
    world.manager.poll_orders()
    state = world.harness.wait_state(order_id, "running")
    world.runtime.cancel_wait = 10.0
    assert world.manager.cancel(f"cc-{order_id}") is True
    assert world.harness.state(order_id)["status"] == "cancelled" and procs.uid_pids(state["uid"]) == []
    assert world.settled(order_id)["status"] == "error" and world.run_hash(order_id) == {}


def test_a_timeout_that_follows_an_opened_pull_request_is_still_finished(world: Env) -> None:
    """The agent opened its PR and then hung. GitHub is asked before the verdict."""
    world.harness.start()
    world.runtime.run_timeout_min = 0.05
    order_id = world.post("SHIM:PRTHENSLEEP open it and hang")
    world.manager.poll_orders()
    state = world.harness.wait_state(order_id, "error", timeout=40)
    assert state["killed"] == "timeout"
    row = _wait_settled(world, order_id)
    assert row["status"] == "finished" and row["pr_url"] == f"{REPO}/pull/1"


def test_a_timeout_without_a_pull_request_is_an_error(world: Env) -> None:
    world.harness.start()
    world.runtime.run_timeout_min = 0.05
    order_id = world.post("SHIM:SLEEP hang")
    world.manager.poll_orders()
    world.harness.wait_state(order_id, "error", timeout=40)
    row = _wait_settled(world, order_id)
    assert row["status"] == "error" and "timed out after 0.05 min" in row["detail"]


RUNNER_SCRIPT = """
import json, sys
sys.path.insert(0, sys.argv[1])
from agent_host.config import Config
from agent_host.runner import Runner
options = json.loads(sys.argv[2])
runner = Runner(Config(**options))
runner.secure_network = lambda: setattr(runner, "egress", "test")
runner.serve()
"""


@pytest.mark.parametrize("opened", [True, False], ids=["pr-exists", "no-pr"])
def test_an_agent_host_crash_is_settled_from_github_and_never_relaunched(world: Env, opened: bool) -> None:
    """kill -9 the runner while an agent runs; a new runner recovers; the canvas asks GitHub."""
    import os
    import signal
    import subprocess
    import sys

    from agent_host import procs
    from agent_host.runner import Runner

    cfg = world.harness.config
    options = dict(
        control=str(cfg.control), work=str(cfg.work), secrets=str(cfg.secrets), claude_bin=cfg.claude_bin,
        slots=[list(slot) for slot in cfg.slots], poll_sec=0.05, heartbeat_sec=0.2, term_grace_sec=0.3,
        kill_timeout_sec=10, allow_local_repos=True, require_firewall=False, gitconfig_extra=cfg.gitconfig_extra,
        package_path=cfg.package_path,
    )
    source = str(agent_host_tests.SOURCE)
    first = subprocess.Popen([sys.executable, "-c", RUNNER_SCRIPT, source, json.dumps(options)])
    try:
        deadline = time.monotonic() + 10
        while not (cfg.control / "heartbeat").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        order_id = world.post("SHIM:PRTHENSLEEP open it" if opened else "SHIM:SLEEP wait")
        world.manager.poll_orders()
        state = world.harness.wait_state(order_id, "running")
        if opened:
            deadline = time.monotonic() + 20
            while not (world.harness.bin / "prs.jsonl").read_text().strip() and time.monotonic() < deadline:
                time.sleep(0.05)
        os.kill(first.pid, signal.SIGKILL)
        first.wait(timeout=10)
        assert procs.uid_pids(state["uid"]), "the agent outlives the runner that started it"
        assert world.harness.state(order_id)["status"] == "running"  # nobody has noticed yet
    finally:
        if first.poll() is None:
            first.kill()
    # The replacement runner kills what is left and marks the run; it launches nothing.
    runner = Runner(world.harness.config)
    runner.secure_network = lambda: None  # type: ignore[method-assign]
    runner.egress = "test"
    runner.prepare()
    runner.recover()
    assert procs.uid_pids(state["uid"]) == []
    restarted = world.harness.state(order_id)
    assert restarted["status"] == "error" and restarted["killed"] == "restart"
    calls = len(world.harness.calls())
    row = _wait_settled(world, order_id)
    if opened:
        assert row["status"] == "finished" and row["pr_url"] == f"{REPO}/pull/1"
    else:
        assert row["status"] == "error" and "agent-host restarted" in row["detail"]
    assert len(world.harness.calls()) == calls and not world.control.job_path(order_id).exists()
    _ = (wire, cloud_wire, Path, TraceBus, FakeGithub)
