"""Supervisor pane: docked right, collapsible, Nodes/Logs, canvas click → log."""

from __future__ import annotations

from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from samdesk_contracts.log_session import begin_log_session, session_log_path
from samdesk_canvas.testing import CanvasHarness, invoke_callback

pytestmark = pytest.mark.canvas

PROCESS_LOG = "supervisor_panel_window::process_log"
LOG_HOST = "supervisor_panel_window::log_host"
TABS = "supervisor_panel_window::tabs"
TAB_NODES = "supervisor_panel_window::tab_nodes"
TAB_LOGS = "supervisor_panel_window::tab_logs"
# A board selection reaches the Logs tab in three frames: the canvas publishes
# CANVAS:SELECTED, the next frame delivers it, and ImGui shows a selected tab
# one render after it is asked to.
SELECT_FRAMES = 3


@pytest.fixture
def panel_harness(tmp_path: Path, artifacts_dir: Path, fast_polling: None):
    from samdesk_ui import frame_pump

    frame_pump.reset()
    canvas = CanvasHarness(
        graph_path=tmp_path / "graph.json",
        artifacts_dir=artifacts_dir,
        supervisor_panel=True,
    )
    canvas.boot()
    try:
        yield canvas
    finally:
        canvas.shutdown()
        frame_pump.reset()


def _alias(item) -> str:
    try:
        return str(dpg.get_item_alias(item) or item)
    except Exception:
        return str(item)


def _click(tag: str) -> None:
    callback = dpg.get_item_callback(tag)
    assert callback is not None, f"{tag} has no callback"
    invoke_callback(callback, tag, None, None)


def _label(tag: str) -> str:
    try:
        return str(dpg.get_item_label(tag) or "")
    except Exception:
        return str(dpg.get_item_configuration(tag).get("label") or "")


def test_supervisor_is_docked_in_the_canvas_row(panel_harness) -> None:
    from samdesk_canvas.board.display_engine import EDITOR_HOST_TAG
    from samdesk_engine.dock import ENGINE_ROW, ENGINE_WINDOW
    from samdesk_canvas.panels.catalog import CATALOG_TAG
    from samdesk_canvas.panels.supervisor import SUPERVISOR_PANEL_TAG

    assert panel_harness.engine.slot("right").panel_id == "supervisor"
    assert dpg.does_item_exist(SUPERVISOR_PANEL_TAG)
    assert _alias(dpg.get_item_parent(SUPERVISOR_PANEL_TAG)) == ENGINE_ROW
    assert _alias(dpg.get_item_parent(CATALOG_TAG)) == ENGINE_ROW
    assert _alias(dpg.get_item_parent(EDITOR_HOST_TAG)) == ENGINE_ROW
    assert _alias(dpg.get_item_parent(ENGINE_ROW)) == ENGINE_WINDOW


def test_supervisor_has_nodes_and_logs_tabs(panel_harness) -> None:
    assert dpg.does_item_exist(TABS)
    assert dpg.does_item_exist(TAB_NODES)
    assert dpg.does_item_exist(TAB_LOGS)
    assert dpg.does_item_exist(PROCESS_LOG)
    assert _alias(dpg.get_item_parent(TAB_NODES)) == TABS
    assert _alias(dpg.get_item_parent(TAB_LOGS)) == TABS
    # Process log lives under the Logs tab, not Nodes.
    parent = PROCESS_LOG
    seen: list[str] = []
    for _ in range(8):
        parent = _alias(dpg.get_item_parent(parent))
        seen.append(parent)
        if parent == TAB_LOGS:
            break
    assert TAB_LOGS in seen, seen
    assert TAB_NODES not in seen


def test_catalog_and_supervisor_collapse(panel_harness) -> None:
    from samdesk_engine.dock import COLLAPSED_PANEL_WIDTH
    from samdesk_canvas.panels.catalog import (
        CATALOG_BODY_TAG,
        CATALOG_TAG as SIDEBAR_TAG,
        CATALOG_TITLE as CATALOG_TOGGLE_LABEL,
        CATALOG_TOGGLE_TAG,
        CATALOG_WIDTH,
    )
    from samdesk_canvas.panels.supervisor import (
        SUPERVISOR_BODY_TAG,
        SUPERVISOR_PANEL_TAG,
        SUPERVISOR_TITLE as SUPERVISOR_TOGGLE_LABEL,
        SUPERVISOR_TOGGLE_TAG,
        SUPERVISOR_WIDTH,
    )

    engine = panel_harness.engine

    assert int(dpg.get_item_configuration(SIDEBAR_TAG).get("width") or 0) == CATALOG_WIDTH
    assert int(dpg.get_item_configuration(SUPERVISOR_PANEL_TAG).get("width") or 0) == SUPERVISOR_WIDTH
    assert dpg.get_item_configuration(CATALOG_BODY_TAG).get("show", True)
    assert dpg.get_item_configuration(SUPERVISOR_BODY_TAG).get("show", True)
    assert _label(CATALOG_TOGGLE_TAG) == CATALOG_TOGGLE_LABEL
    assert _label(SUPERVISOR_TOGGLE_TAG) == SUPERVISOR_TOGGLE_LABEL
    assert "<" not in _label(CATALOG_TOGGLE_TAG)
    assert ">" not in _label(SUPERVISOR_TOGGLE_TAG)

    _click(CATALOG_TOGGLE_TAG)
    panel_harness.pump(1)
    assert engine.expanded("catalog") is False
    assert int(dpg.get_item_configuration(SIDEBAR_TAG).get("width") or 0) == COLLAPSED_PANEL_WIDTH
    assert dpg.get_item_configuration(CATALOG_BODY_TAG).get("show") is False
    assert dpg.get_item_configuration(CATALOG_TOGGLE_TAG).get("show", True) is not False
    assert _label(CATALOG_TOGGLE_TAG) == CATALOG_TOGGLE_LABEL

    _click(SUPERVISOR_TOGGLE_TAG)
    panel_harness.pump(1)
    assert engine.expanded("supervisor") is False
    assert int(dpg.get_item_configuration(SUPERVISOR_PANEL_TAG).get("width") or 0) == COLLAPSED_PANEL_WIDTH
    assert dpg.get_item_configuration(SUPERVISOR_BODY_TAG).get("show") is False
    assert dpg.get_item_configuration(SUPERVISOR_PANEL_TAG).get("show", True) is not False
    assert dpg.get_item_configuration(SUPERVISOR_TOGGLE_TAG).get("show", True) is not False
    assert _label(SUPERVISOR_TOGGLE_TAG) == SUPERVISOR_TOGGLE_LABEL

    _click(CATALOG_TOGGLE_TAG)
    _click(SUPERVISOR_TOGGLE_TAG)
    panel_harness.pump(1)
    assert engine.expanded("catalog") is True
    assert engine.expanded("supervisor") is True
    assert int(dpg.get_item_configuration(SIDEBAR_TAG).get("width") or 0) == CATALOG_WIDTH
    assert int(dpg.get_item_configuration(SUPERVISOR_PANEL_TAG).get("width") or 0) == SUPERVISOR_WIDTH
    assert _label(CATALOG_TOGGLE_TAG) == CATALOG_TOGGLE_LABEL
    assert _label(SUPERVISOR_TOGGLE_TAG) == SUPERVISOR_TOGGLE_LABEL


def test_selecting_a_canvas_node_shows_its_log(panel_harness, monkeypatch) -> None:
    begin_log_session()
    marker = "canvas-click-log-marker"
    session_log_path("TicketDispatcher").write_text(
        f"{marker}\n", encoding="utf-8"
    )

    driver = panel_harness.drop("TicketDispatcher")
    hosted = f"samdesk::{driver.member_id}"
    # Dear PyGui reports the numeric item id, not the samdesk:: alias.
    node_id = dpg.get_alias_id(hosted)
    assert isinstance(node_id, int)
    monkeypatch.setattr(dpg, "get_selected_nodes", lambda *_a, **_k: [node_id])
    panel_harness.pump(SELECT_FRAMES)

    assert marker in str(dpg.get_value(PROCESS_LOG) or "")
    assert _alias(dpg.get_value(TABS)) == TAB_LOGS


def test_canvas_log_survives_running_list_default(panel_harness, monkeypatch) -> None:
    """The running listbox highlights its first row without a click.

    That default must not replace the log for the node selected on the board.
    """
    import samdesk_canvas.panels.supervisor as panel_mod
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    marker = "dispatcher-not-factory"
    session_log_path("TicketDispatcher").write_text(f"{marker}\n", encoding="utf-8")
    factory_log = session_log_path("CursorCloudFactory")
    factory_log.write_text("factory-log\n", encoding="utf-8")

    driver = panel_harness.drop("TicketDispatcher")
    panel = live_panel()
    assert panel is not None
    running = {
        "node_endpoint": "CursorCloudFactory",
        "unique_id": "u1",
        "PID": "9",
        "log_path": str(factory_log),
    }
    panel._running = [running]
    panel._running_labels = [panel._running_label(running)]
    dpg.configure_item(
        "supervisor_panel_window::running",
        items=panel._running_labels,
    )
    assert dpg.get_value("supervisor_panel_window::running") == panel._running_labels[0]

    monkeypatch.setattr(panel_mod, "_STATUS_POLL_S", 0)
    monkeypatch.setattr(panel.client, "redis_ok", lambda: True)
    monkeypatch.setattr(panel.client, "backend_ok", lambda: True)
    monkeypatch.setattr(panel.client, "list_running", lambda: [dict(running)])

    node_id = dpg.get_alias_id(f"samdesk::{driver.member_id}")
    monkeypatch.setattr(dpg, "get_selected_nodes", lambda *_a, **_k: [node_id])
    panel_harness.pump(SELECT_FRAMES)

    text = str(dpg.get_value(PROCESS_LOG) or "")
    assert marker in text
    assert "factory-log" not in text
    assert _alias(dpg.get_value(TABS)) == TAB_LOGS


def test_stop_ignores_running_list_default(panel_harness, monkeypatch) -> None:
    """The highlighted first running row is not a click.

    A canvas node's log can be open while that row is highlighted. Stop must
    not kill it.
    """
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    session_log_path("TicketDispatcher").write_text("dispatcher-log\n", encoding="utf-8")
    factory_log = session_log_path("CursorCloudFactory")
    factory_log.write_text("factory-log\n", encoding="utf-8")

    driver = panel_harness.drop("TicketDispatcher")
    panel = live_panel()
    assert panel is not None
    running = {
        "node_endpoint": "CursorCloudFactory",
        "unique_id": "u1",
        "PID": "9",
        "log_path": str(factory_log),
    }
    panel._running = [running]
    panel._running_labels = [panel._running_label(running)]
    dpg.configure_item(
        "supervisor_panel_window::running",
        items=panel._running_labels,
    )
    assert dpg.get_value("supervisor_panel_window::running") == panel._running_labels[0]

    node_id = dpg.get_alias_id(f"samdesk::{driver.member_id}")
    monkeypatch.setattr(dpg, "get_selected_nodes", lambda *_a, **_k: [node_id])
    panel_harness.pump(SELECT_FRAMES)

    killed: list[tuple[str, str]] = []
    monkeypatch.setattr(panel.client, "backend_ok", lambda: True)
    monkeypatch.setattr(
        panel.client,
        "kill_node",
        lambda endpoint, uid: killed.append((endpoint, uid)) or "1-0",
    )
    panel._on_stop()

    assert killed == []
    assert "select a running node" in str(dpg.get_value("supervisor_panel_window::log") or "")
    assert "dispatcher-log" in str(dpg.get_value(PROCESS_LOG) or "")


def test_clicked_running_row_is_the_stop_target(panel_harness, monkeypatch) -> None:
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    factory_log = session_log_path("CursorCloudFactory")
    factory_log.write_text("factory-log\n", encoding="utf-8")

    panel_harness.drop("TicketDispatcher")
    panel = live_panel()
    assert panel is not None
    running = {
        "node_endpoint": "CursorCloudFactory",
        "unique_id": "u1",
        "PID": "9",
        "log_path": str(factory_log),
    }
    panel._running = [running]
    panel._running_labels = [panel._running_label(running)]
    dpg.configure_item(
        "supervisor_panel_window::running",
        items=panel._running_labels,
    )

    panel._on_running_select(None, panel._running_labels[0])
    killed: list[tuple[str, str]] = []
    monkeypatch.setattr(panel.client, "backend_ok", lambda: True)
    monkeypatch.setattr(
        panel.client,
        "kill_node",
        lambda endpoint, uid: killed.append((endpoint, uid)) or "1-0",
    )
    panel._on_stop()

    assert killed == [("CursorCloudFactory", "u1")]
    assert "factory-log" in str(dpg.get_value(PROCESS_LOG) or "")
    assert _alias(dpg.get_value(TABS)) == TAB_LOGS


def test_second_stop_keeps_the_clicked_row(panel_harness, monkeypatch) -> None:
    """KILLREQUEST returns before the process leaves the running list.

    Dear PyGui will not run the listbox callback for a row that is already
    highlighted, so Stop has to keep that click. Once the process is gone,
    the list's default highlight is still not a target.
    """
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    factory_log = session_log_path("CursorCloudFactory")
    factory_log.write_text("factory-log\n", encoding="utf-8")
    dispatcher_log = session_log_path("TicketDispatcher")
    dispatcher_log.write_text("dispatcher-log\n", encoding="utf-8")

    panel_harness.drop("TicketDispatcher")
    panel = live_panel()
    assert panel is not None
    factory = {
        "node_endpoint": "CursorCloudFactory",
        "unique_id": "u1",
        "PID": "9",
        "log_path": str(factory_log),
    }
    dispatcher = {
        "node_endpoint": "TicketDispatcher",
        "unique_id": "u2",
        "PID": "4",
        "log_path": str(dispatcher_log),
    }
    listed = [factory, dispatcher]
    panel._running = [dict(item) for item in listed]
    panel._running_labels = [panel._running_label(item) for item in panel._running]
    dpg.configure_item(
        "supervisor_panel_window::running",
        items=panel._running_labels,
    )

    panel._on_running_select(None, panel._running_labels[1])
    killed: list[tuple[str, str]] = []
    monkeypatch.setattr(panel.client, "redis_ok", lambda: True)
    monkeypatch.setattr(panel.client, "backend_ok", lambda: True)
    monkeypatch.setattr(panel.client, "list_running", lambda: [dict(item) for item in listed])
    monkeypatch.setattr(
        panel.client,
        "kill_node",
        lambda endpoint, uid: killed.append((endpoint, uid)) or "1-0",
    )

    panel._on_stop()
    panel._on_stop()
    assert killed == [("TicketDispatcher", "u2"), ("TicketDispatcher", "u2")]

    listed.remove(dispatcher)
    panel._poll_status(force=True)
    assert dpg.get_value("supervisor_panel_window::running") == panel._running_labels[0]
    killed.clear()
    panel._on_stop()

    assert killed == []
    assert "select a running node" in str(dpg.get_value("supervisor_panel_window::log") or "")


def test_canvas_log_stays_when_running_process_exits(panel_harness, monkeypatch) -> None:
    """A selected board node keeps its session log after its process is reaped."""
    import samdesk_canvas.panels.supervisor as panel_mod
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    marker = "dispatcher-after-exit"
    session_log_path("TicketDispatcher").write_text(f"{marker}\n", encoding="utf-8")
    stale = session_log_path("CursorCloudFactory")
    stale.write_text("stale-running-file\n", encoding="utf-8")

    driver = panel_harness.drop("TicketDispatcher")
    panel = live_panel()
    assert panel is not None
    running = {
        "node_endpoint": "TicketDispatcher",
        "unique_id": "u1",
        "PID": "9",
        "log_path": str(stale),
    }
    panel._running = [running]
    panel._running_labels = [panel._running_label(running)]

    monkeypatch.setattr(panel_mod, "_STATUS_POLL_S", 0)
    monkeypatch.setattr(panel.client, "redis_ok", lambda: True)
    monkeypatch.setattr(panel.client, "backend_ok", lambda: True)
    monkeypatch.setattr(panel.client, "list_running", lambda: [dict(running)])

    node_id = dpg.get_alias_id(f"samdesk::{driver.member_id}")
    assert isinstance(node_id, int)
    monkeypatch.setattr(dpg, "get_selected_nodes", lambda *_a, **_k: [node_id])
    panel_harness.pump(SELECT_FRAMES)

    assert "stale-running-file" in str(dpg.get_value(PROCESS_LOG) or "")

    monkeypatch.setattr(panel.client, "list_running", lambda: [])
    # The timed poll reads Redis on a worker; its result lands a frame or two later.
    panel_harness.wait_until(
        lambda: marker in str(dpg.get_value(PROCESS_LOG) or ""),
        message="session log never replaced the exited process's log",
    )

    text = str(dpg.get_value(PROCESS_LOG) or "")
    assert marker in text
    assert "stale-running-file" not in text
    assert "Select a running node" not in text


def test_missing_running_log_file_uses_session_log(panel_harness) -> None:
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    marker = "session-not-missing-path"
    session_log_path("TicketDispatcher").write_text(f"{marker}\n", encoding="utf-8")

    panel_harness.drop("TicketDispatcher")
    panel = live_panel()
    assert panel is not None
    missing = session_log_path("TicketDispatcher").parent / "not-created.md"
    running = {
        "node_endpoint": "TicketDispatcher",
        "unique_id": "u1",
        "PID": "9",
        "log_path": str(missing),
    }
    panel._running = [running]
    panel._running_labels = [panel._running_label(running)]
    panel._on_running_select(None, panel._running_labels[0])

    text = str(dpg.get_value(PROCESS_LOG) or "")
    assert marker in text
    assert "log file missing" not in text
    assert str(missing) not in text


def test_missing_session_log_does_not_print_a_path(panel_harness) -> None:
    """A missing RUNNINGNODES file must not fall back to printing any path."""
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    panel_harness.drop("TicketDispatcher")
    panel = live_panel()
    assert panel is not None
    missing = session_log_path("CursorCloudFactory").parent / "not-created.md"
    session = session_log_path("CursorCloudFactory")
    assert not missing.exists()
    assert not session.exists()
    running = {
        "node_endpoint": "CursorCloudFactory",
        "unique_id": "u1",
        "PID": "9",
        "log_path": str(missing),
    }
    panel._running = [running]
    panel._running_labels = [panel._running_label(running)]
    panel._on_running_select(None, panel._running_labels[0])

    text = str(dpg.get_value(PROCESS_LOG) or "")
    assert text.strip() == "(no log)"
    assert str(missing) not in text
    assert str(session) not in text
    assert "log file missing" not in text


def test_log_text_that_looks_like_a_read_error_stays(panel_harness) -> None:
    """A real log that starts like ``_tail_file``'s error is still the log."""
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    marker = "(log file missing: keep this line)"
    factory_log = session_log_path("CursorCloudFactory")
    factory_log.write_text(f"{marker}\n", encoding="utf-8")

    panel_harness.drop("TicketDispatcher")
    panel = live_panel()
    assert panel is not None
    running = {
        "node_endpoint": "CursorCloudFactory",
        "unique_id": "u1",
        "PID": "9",
        "log_path": str(factory_log),
    }
    panel._running = [running]
    panel._running_labels = [panel._running_label(running)]
    panel._on_running_select(None, panel._running_labels[0])

    assert marker in str(dpg.get_value(PROCESS_LOG) or "")


def test_logs_tab_wraps_the_full_message(panel_harness, monkeypatch) -> None:
    """A narrow pane used to clip each line after the timestamp.

    The value keeps the error and stack text, and the widget wraps so that
    text is inside the pane instead of running off the right edge.
    """
    begin_log_session()
    error = "boom: disk quota exceeded while writing the artifact"
    stack = (
        'Traceback (most recent call last): File "/tmp/CursorCloudFactory/runtime.py", '
        "line 40, in run"
    )
    line = (
        "2026-09-27 20:42:45,943 [INFO] CursorCloudFactory: "
        + error
        + " | "
        + stack
    )
    session_log_path("TicketDispatcher").write_text(line + "\n", encoding="utf-8")

    driver = panel_harness.drop("TicketDispatcher")
    node_id = dpg.get_alias_id(f"samdesk::{driver.member_id}")
    assert isinstance(node_id, int)
    monkeypatch.setattr(dpg, "get_selected_nodes", lambda *_a, **_k: [node_id])
    panel_harness.pump(SELECT_FRAMES + 3)

    shown = str(dpg.get_value(PROCESS_LOG) or "")
    assert error in shown
    assert stack in shown
    assert "CursorCloudFactory" in shown
    kind = str(dpg.get_item_type(PROCESS_LOG))
    assert "Text" in kind
    assert "Input" not in kind

    host_w = int(dpg.get_item_rect_size(LOG_HOST)[0])
    wrap = int(dpg.get_item_configuration(PROCESS_LOG).get("wrap") or 0)
    assert host_w > 80
    assert 80 <= wrap < host_w
    raw_w = float(dpg.get_text_size(line)[0])
    assert raw_w > host_w
    text_w, text_h = dpg.get_item_rect_size(PROCESS_LOG)
    assert float(text_w) <= host_w + 1
    line_h = float(dpg.get_text_size("Ag")[1])
    assert float(text_h) > line_h * 1.5


def test_logs_tab_sticks_to_the_newest_line(panel_harness, monkeypatch) -> None:
    """Wrapping makes each kept line taller, so a 200-line tail no longer fits.

    The child must sit on the newest error. A later poll that does not change
    the file must not jump the scroll back to the top.
    """
    from samdesk_canvas.panels.supervisor import live_panel

    begin_log_session()
    newest = "newest-error-must-stay-in-view"
    lines = [
        f"2026-09-27 20:42:{i:02d},000 [INFO] CursorCloudFactory: filler line {i}"
        for i in range(80)
    ]
    lines.append(f"2026-09-27 20:43:00,000 [ERROR] CursorCloudFactory: {newest}")
    session_log_path("TicketDispatcher").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )

    driver = panel_harness.drop("TicketDispatcher")
    node_id = dpg.get_alias_id(f"samdesk::{driver.member_id}")
    assert isinstance(node_id, int)
    monkeypatch.setattr(dpg, "get_selected_nodes", lambda *_a, **_k: [node_id])
    panel_harness.pump(SELECT_FRAMES + 4)

    shown = str(dpg.get_value(PROCESS_LOG) or "")
    assert newest in shown
    max_y = float(dpg.get_y_scroll_max(LOG_HOST) or 0)
    assert max_y > 0
    assert float(dpg.get_y_scroll(LOG_HOST) or 0) >= max_y - 2

    dpg.set_y_scroll(LOG_HOST, 0)
    panel = live_panel()
    assert panel is not None
    panel._poll_status(force=True)
    panel_harness.pump(2)
    assert float(dpg.get_y_scroll(LOG_HOST) or 0) <= 2


def test_notify_member_clicked_uses_the_same_log_path(panel_harness) -> None:
    begin_log_session()
    marker = "notify-click-log-marker"
    session_log_path("TicketDispatcher").write_text(
        f"{marker}\n", encoding="utf-8"
    )

    driver = panel_harness.drop("TicketDispatcher")
    panel_harness.board.notify_member_clicked(driver.member_id)
    # Published now, so one frame fewer than a node_editor selection.
    panel_harness.pump(SELECT_FRAMES - 1)

    assert marker in str(dpg.get_value(PROCESS_LOG) or "")
    assert _alias(dpg.get_value(TABS)) == TAB_LOGS

    panel_harness.pump(1)
    assert marker in str(dpg.get_value(PROCESS_LOG) or "")
    assert _alias(dpg.get_value(TABS)) == TAB_LOGS
