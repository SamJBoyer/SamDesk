"""FE failures go to the canvas logger once until the node recovers."""

from __future__ import annotations

import logging

from megadesk_contracts.node_logging import clear_fe_error, log_fe_error


def test_log_fe_error_writes_the_canvas_logger_once_until_cleared(caplog) -> None:
    clear_fe_error("git")
    with caplog.at_level(logging.ERROR, logger="megadesk.canvas"):
        log_fe_error("git", "Not Found")
        log_fe_error("git", "Not Found")
        assert [record.getMessage() for record in caplog.records] == ["git: Not Found"]
        clear_fe_error("git")
        log_fe_error("git", "Not Found")
    assert [record.getMessage() for record in caplog.records] == [
        "git: Not Found",
        "git: Not Found",
    ]


def test_log_fe_error_keeps_the_traceback(caplog) -> None:
    clear_fe_error("issue_builder")
    try:
        raise RuntimeError("model down")
    except RuntimeError as exc:
        with caplog.at_level(logging.ERROR, logger="megadesk.canvas"):
            log_fe_error("issue_builder", "model", exc)
    assert len(caplog.records) == 1
    assert caplog.records[0].getMessage() == "issue_builder: model"
    assert caplog.records[0].exc_info is not None
    assert "model down" in caplog.text


def test_log_fe_error_reaches_the_canvas_file(tmp_path) -> None:
    """The canvas attaches its file handler to the root logger."""
    path = tmp_path / "canvas.md"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))
    root = logging.getLogger()
    previous = root.level
    root.addHandler(handler)
    root.setLevel(logging.ERROR)
    try:
        clear_fe_error("git")
        log_fe_error("git", "Not Found")
        handler.flush()
    finally:
        root.setLevel(previous)
        root.removeHandler(handler)
        handler.close()
    assert path.read_text(encoding="utf-8") == "megadesk.canvas: git: Not Found\n"


def test_a_different_message_is_logged(caplog) -> None:
    clear_fe_error("pr_manager")
    with caplog.at_level(logging.ERROR, logger="megadesk.canvas"):
        log_fe_error("pr_manager", "Connection failed")
        log_fe_error("pr_manager", "Pull failed: missing ref")
    assert [record.getMessage() for record in caplog.records] == [
        "pr_manager: Connection failed",
        "pr_manager: Pull failed: missing ref",
    ]
