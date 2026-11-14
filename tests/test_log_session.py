"""Engine log sessions: write in place, one file per node, CURRENT pointer."""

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
from samdesk_contracts.paths import ENV_LOGS_DIR, ENV_LOGS_ROOT, ENV_SOURCE_ROOT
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
    from samdesk_engine.supervisor.process_registry import instance_log_path

    path = instance_log_path("CursorCloudFactory", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    assert path == session_log_path("CursorCloudFactory")
    assert path.name == "CursorCloudFactory.md"


def test_default_canvas_logs_sit_under_output_logs(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source"
    source.mkdir(parents=True)
    monkeypatch.setenv(ENV_SOURCE_ROOT, str(source))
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


def test_each_engine_start_begins_its_own_session(tmp_path: Path, monkeypatch) -> None:
    """No child to hand a session to: every Engine start opens a new folder."""
    import logging

    from samdesk_engine import services

    monkeypatch.setenv(ENV_LOGS_ROOT, str(tmp_path / "output"))
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)

    first = services.begin_session()
    first_dir = Path(os.environ[ENV_LOGS_DIR])
    services.end_session(first)
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    second = services.begin_session()
    try:
        second_dir = Path(os.environ[ENV_LOGS_DIR])
        assert second_dir != first_dir
        assert second_dir.parent == first_dir.parent == (tmp_path / "output" / "logs").resolve()
        pointer = read_current_pointer()
        assert pointer is not None and pointer["session"] == second_dir.name
        assert pointer["supervisor_pid"] == os.getpid()

        logging.getLogger("samdesk.supervisor.test").warning("supervisor line")
        logging.getLogger("samdesk.canvas.test").warning("canvas line")
    finally:
        services.end_session(second)
    supervisor = (second_dir / "supervisor.md").read_text(encoding="utf-8")
    canvas = (second_dir / "canvas.md").read_text(encoding="utf-8")
    assert "supervisor line" in supervisor and "canvas line" not in supervisor
    assert "canvas line" in canvas and "supervisor line" not in canvas
