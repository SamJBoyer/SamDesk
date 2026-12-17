"""launch.py's recovery when the canvas container runs but Selkies never answers.

Nothing here touches Docker: every subprocess-facing helper is replaced.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "scripts"))
sys.path.insert(0, str(ROOT / "source" / "contracts"))

import launch  # noqa: E402


@pytest.fixture
def stack(monkeypatch):
    """A running canvas container whose port does not open until it is restarted."""
    state = {"restarted": False, "compose": [], "waits": 0}
    monkeypatch.setattr(launch, "_container_running", lambda name: True)
    monkeypatch.setattr(launch, "_port_open", lambda: False)
    monkeypatch.setattr(launch, "compose_env", lambda: ({}, []))
    monkeypatch.setattr(launch, "reset_ingress", lambda: None)
    monkeypatch.setattr(launch.COMPOSE_FILE.__class__, "is_file", lambda self: True)

    def compose(args, env):
        state["compose"].append(list(args))
        if args[:2] == ["restart", "canvas"]:
            state["restarted"] = True
        return 0

    def wait(timeout=0):
        state["waits"] += 1
        return state["restarted"]

    monkeypatch.setattr(launch, "_compose", compose)
    monkeypatch.setattr(launch, "_wait_for_canvas", wait)
    return state


def test_a_canvas_that_never_answers_is_restarted_not_upped(stack, capsys) -> None:
    assert launch._ensure_stack() is True

    assert ["restart", "canvas"] in stack["compose"]
    # `up -d` for the whole stack is a no-op against a running container.
    assert ["up", "-d"] not in stack["compose"]
    assert stack["compose"].index(["restart", "canvas"]) < stack["compose"].index(
        ["up", "-d", "server"]
    )
    out = capsys.readouterr().out
    assert "restarting the canvas container" in out
    assert "restarting the stack" not in out


def test_a_canvas_that_stays_dead_after_a_restart_fails_the_launch(stack, monkeypatch) -> None:
    monkeypatch.setattr(launch, "_wait_for_canvas", lambda timeout=0: False)
    assert launch._ensure_stack() is False
    assert ["up", "-d"] not in stack["compose"]


def test_a_failed_restart_falls_back_to_the_full_start(stack, monkeypatch) -> None:
    calls = stack["compose"]

    def compose(args, env):
        calls.append(list(args))
        return 1 if args[:1] == ["restart"] else 0

    monkeypatch.setattr(launch, "_compose", compose)
    monkeypatch.setattr(launch, "_wait_for_canvas", lambda timeout=0: len(calls) >= 2)
    assert launch._ensure_stack() is True
    assert calls[0] == ["restart", "canvas"]
    assert ["up", "-d"] in calls
