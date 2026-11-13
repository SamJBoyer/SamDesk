"""Supervisor log sessions: write in place, one file per node, CURRENT pointer."""

from __future__ import annotations

import json
import os
from pathlib import Path

from samdesk_contracts.log_session import (
    CURRENT_FILENAME,
    attach_log_session,
    begin_log_session,
    read_current_pointer,
    session_log_path,
)
from samdesk_contracts.json_cable import delivery_log
from samdesk_contracts.paths import ENV_CANVAS_ROOT, ENV_LOGS_DIR, ENV_LOGS_ROOT
from samdesk_contracts.trace import traces_root


def test_begin_log_session_writes_current_and_folder(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "output"
    monkeypatch.setenv(ENV_LOGS_ROOT, str(home))
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    session = begin_log_session(supervisor_pid=4242)
    logs = (home / "logs").resolve()
    assert session.is_dir()
    assert session.parent == logs
    assert ":" not in session.name
    pointer = read_current_pointer()
    assert pointer is not None
    assert pointer["session"] == session.name
    assert pointer["supervisor_pid"] == 4242
    raw = json.loads((logs / CURRENT_FILENAME).read_text(encoding="utf-8"))
    assert raw["session"] == session.name
    assert not (home / CURRENT_FILENAME).exists()
    assert os.environ[ENV_LOGS_DIR] == str(session)
    assert os.environ[ENV_LOGS_ROOT] == str(home.resolve())


def test_attach_reuses_current_and_does_not_move_files(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "output"
    monkeypatch.setenv(ENV_LOGS_ROOT, str(home))
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    first = begin_log_session()
    (first / "CursorCloudFactory.md").write_text("kept\n", encoding="utf-8")
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    attached = attach_log_session()
    assert attached == first
    assert first.parent == (home / "logs").resolve()
    assert (first / "CursorCloudFactory.md").read_text(encoding="utf-8") == "kept\n"
    assert first.is_dir()


def test_begin_creates_sibling_and_leaves_old_session(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "output"
    monkeypatch.setenv(ENV_LOGS_ROOT, str(home))
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    first = begin_log_session()
    (first / "supervisor.md").write_text("old\n", encoding="utf-8")
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    second = begin_log_session()
    assert second != first
    assert first.is_dir()
    assert (first / "supervisor.md").read_text(encoding="utf-8") == "old\n"
    assert read_current_pointer()["session"] == second.name


def test_session_log_path_is_one_md_per_node(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "output"
    monkeypatch.setenv(ENV_LOGS_ROOT, str(home))
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    session = begin_log_session()
    path = session_log_path("CursorCloudFactory")
    assert path.parent == session
    assert path.name == "CursorCloudFactory.md"
    other = session_log_path("CursorCloudFactory")
    assert other == path


def test_instance_log_path_matches_session_file(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "output"
    monkeypatch.setenv(ENV_LOGS_ROOT, str(home))
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    begin_log_session()
    from supervisor.process_registry import instance_log_path

    path = instance_log_path("CursorCloudFactory", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    assert path == session_log_path("CursorCloudFactory")
    assert path.name == "CursorCloudFactory.md"


def test_default_canvas_logs_sit_under_output_logs(tmp_path: Path, monkeypatch) -> None:
    canvas = tmp_path / "source" / "SamDesk-Canvas"
    (canvas / "supervisor").mkdir(parents=True)
    (canvas / "main.py").write_text("# canvas\n", encoding="utf-8")
    monkeypatch.setenv(ENV_CANVAS_ROOT, str(canvas))
    monkeypatch.delenv(ENV_LOGS_ROOT, raising=False)
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    session = begin_log_session(supervisor_pid=7)
    output = (tmp_path / "output").resolve()
    logs = output / "logs"
    assert session.parent == logs
    assert (logs / CURRENT_FILENAME).is_file()
    assert not (output / CURRENT_FILENAME).exists()
    assert not (tmp_path / "metrics").exists()
    assert os.environ[ENV_LOGS_ROOT] == str(output)
    assert traces_root() == output / "Traces"
    assert delivery_log() == output / "ingress" / "pull-requests.jsonl"


def test_spawned_supervisor_inherits_the_output_home(tmp_path: Path, monkeypatch) -> None:
    canvas = tmp_path / "source" / "SamDesk-Canvas"
    (canvas / "supervisor").mkdir(parents=True)
    (canvas / "main.py").write_text("# canvas\n", encoding="utf-8")
    monkeypatch.setenv(ENV_CANVAS_ROOT, str(canvas))
    monkeypatch.delenv(ENV_LOGS_ROOT, raising=False)
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)

    class _Client:
        def __init__(self, redis_url=None) -> None:
            self._seen = 0

        def backend_ok(self) -> bool:
            self._seen += 1
            return self._seen > 1

    captured: dict = {}

    class _Proc:
        pid = 99

    def _popen(*args, **kwargs):
        captured.update(kwargs)
        return _Proc()

    monkeypatch.setattr(
        "samdesk_contracts.supervisor_client.SupervisorClient", _Client
    )
    monkeypatch.setattr(
        "samdesk_contracts.supervisor_client.subprocess.Popen", _popen
    )
    from samdesk_contracts.supervisor_client import ensure_supervisor_running

    assert ensure_supervisor_running(timeout=1) is True
    output = (tmp_path / "output").resolve()
    assert captured["env"][ENV_LOGS_ROOT] == str(output)
    session = Path(captured["env"][ENV_LOGS_DIR])
    assert session.parent == output / "logs"
    assert session.is_dir()
