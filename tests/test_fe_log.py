"""FE failures go to the canvas logger once until the node recovers."""

from __future__ import annotations

import logging

from samdesk_contracts.node_logging import clear_fe_error, log_fe_error


def test_log_fe_error_writes_the_canvas_logger_once_until_cleared(caplog) -> None:
    clear_fe_error("git")
    with caplog.at_level(logging.ERROR, logger="samdesk.canvas"):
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
        with caplog.at_level(logging.ERROR, logger="samdesk.canvas"):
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
    assert path.read_text(encoding="utf-8") == "samdesk.canvas: git: Not Found\n"


def test_a_different_message_is_logged(caplog) -> None:
    clear_fe_error("pr_manager")
    with caplog.at_level(logging.ERROR, logger="samdesk.canvas"):
        log_fe_error("pr_manager", "Connection failed")
        log_fe_error("pr_manager", "Pull failed: missing ref")
    assert [record.getMessage() for record in caplog.records] == [
        "pr_manager: Connection failed",
        "pr_manager: Pull failed: missing ref",
    ]


def test_a_healthy_sibling_does_not_rearm_the_failing_node(caplog) -> None:
    """Two nodes of one type. The healthy poll must not re-arm the other.

    Session 2026-10-10T19-36-34Z wrote ``git: HTTP 404: Not Found`` every Git
    poll (3 seconds) because the healthy node called ``clear_fe_error("git")``.
    """
    failing = "samdesk::git-failing"
    healthy = "samdesk::git-healthy"
    clear_fe_error("git", instance=failing)
    clear_fe_error("git", instance=healthy)
    with caplog.at_level(logging.ERROR, logger="samdesk.canvas"):
        log_fe_error("git", "HTTP 404: Not Found", instance=failing)
        log_fe_error("git", "HTTP 404: Not Found", instance=failing)
        clear_fe_error("git", instance=healthy)
        log_fe_error("git", "HTTP 404: Not Found", instance=failing)
        log_fe_error("git", "HTTP 404: Not Found", instance=healthy)
        log_fe_error("git", "HTTP 404: Not Found", instance=healthy)
        clear_fe_error("git", instance=failing)
        log_fe_error("git", "HTTP 404: Not Found", instance=failing)
    assert [record.getMessage() for record in caplog.records] == [
        "git: HTTP 404: Not Found",
        "git: HTTP 404: Not Found",
        "git: HTTP 404: Not Found",
    ]
    assert all("samdesk::" not in record.getMessage() for record in caplog.records)
