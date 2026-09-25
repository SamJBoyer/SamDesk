"""Git API Tracker reads the hourly GitHub quota once per poll trigger."""

from __future__ import annotations

import threading
import time

import pytest

import git_api_tracker_app as app
from git_api_tracker_node import get_be_spec, get_fe_spec


def _payload(remaining: int, limit: int = 5000) -> dict:
    return {"resources": {"core": {"limit": limit, "remaining": remaining, "used": limit - remaining}}}


def test_spec_is_a_frontend_poll_meter() -> None:
    spec = get_fe_spec()
    assert spec is not None
    assert spec.name == "git_api_tracker"
    assert spec.native_graph is True
    assert spec.backends == ()
    assert get_be_spec() is None


def test_read_uses_core_remaining(monkeypatch: pytest.MonkeyPatch) -> None:
    def github(method: str, path: str, **_kwargs):
        assert method == "GET"
        assert path == "/rate_limit"
        return True, _payload(4321), ""

    monkeypatch.setattr(app, "github_request", github)
    assert app._read_hourly_remaining() == ("4321", "ok")


def test_read_falls_back_to_the_legacy_rate_object(monkeypatch: pytest.MonkeyPatch) -> None:
    def github(*_args, **_kwargs):
        return True, {"rate": {"limit": 5000, "remaining": 40}}, ""

    monkeypatch.setattr(app, "github_request", github)
    assert app._read_hourly_remaining() == ("40", "low")


def test_read_reports_a_short_fault(monkeypatch: pytest.MonkeyPatch) -> None:
    def github(*_args, **_kwargs):
        return False, None, "GH_TOKEN or GITHUB_TOKEN is not set"

    monkeypatch.setattr(app, "github_request", github)
    assert app._read_hourly_remaining() == ("no token", "bad")


def test_waiting_thread_does_not_call_github(monkeypatch: pytest.MonkeyPatch) -> None:
    def github(*_args, **_kwargs):
        raise AssertionError("github")

    monkeypatch.setattr(app, "github_request", github)
    node = app.GitApiTrackerNode()
    node._ensure_thread()
    time.sleep(0.2)
    node.shutdown()


def test_refresh_reads_once_per_trigger(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    started = threading.Event()
    release = threading.Event()

    def github(method: str, path: str, **_kwargs):
        calls.append(path)
        if len(calls) == 1:
            started.set()
            assert release.wait(2.0)
        return True, _payload(4000), ""

    monkeypatch.setattr(app, "github_request", github)
    node = app.GitApiTrackerNode()
    node.refresh()
    assert started.wait(2.0)
    node.refresh()
    release.set()

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and len(calls) < 2:
        time.sleep(0.01)
    node.shutdown()
    assert calls == ["/rate_limit", "/rate_limit"]
