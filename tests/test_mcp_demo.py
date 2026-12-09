"""``tools/scripts/mcp_demo.py`` against a harnessed canvas: it builds the
labelled demo graph in its runner, describes it, screenshots it (the canvas
shows ``mcp-demo``), saves it, and calls no action."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.canvas

SCRIPTS = Path(__file__).resolve().parent.parent / "tools" / "scripts"


def test_demo_builds_describes_screenshots_and_saves(runner_canvas, monkeypatch, tmp_path, capsys) -> None:
    from samdesk_contracts.log_session import session_log_path
    from samdesk_ui.capture import png_size

    sys.path.insert(0, str(SCRIPTS))
    try:
        import mcp_demo
    finally:
        sys.path.remove(str(SCRIPTS))

    for name in ("SAMDESK_MCP", "SAMDESK_MCP_READONLY", "SAMDESK_MCP_BIND"):
        monkeypatch.delenv(name, raising=False)
    # A person points the canvas at the demo graph; MCP never switches the view.
    mcp_harness = runner_canvas("mcp-demo", mcp=True)
    out = tmp_path / "shots" / "demo.png"
    box: dict = {}

    def work() -> None:
        try:
            box["code"] = asyncio.run(mcp_demo.run(mcp_harness.engine.mcp.url, out, "", 0.0, False))
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    deadline = time.monotonic() + 60
    while thread.is_alive():
        assert time.monotonic() < deadline, "the demo never finished"
        mcp_harness.pump(1)
    assert box == {"code": 0}

    width, height = png_size(out.read_bytes())
    assert width > 600 and height > 150
    saved = json.loads((tmp_path / "graphs" / "mcp-demo.json").read_text(encoding="utf-8"))
    assert sorted(m["nickname"] for m in saved["members"].values()) == [
        "Branch", "Cloud agents", "Coder", "Order", "Repo", "Skill", "Stage",
    ]
    assert len(saved["connections"]) == 10
    assert mcp_harness.board.viewer.graph == "mcp-demo"

    printed = capsys.readouterr().out
    assert "‘Branch’ (BranchSelector)" in printed
    assert "‘Skill’ (CursorSkill)" in printed
    assert "‘Order’ (WorkOrderStage)" in printed
    assert "‘Stage’ (TaskStage)" in printed
    assert "Task Stage" in printed
    for old in ("TicketDispatcher", "TestDispatcher", "WorkStage"):
        assert old not in printed
    audit = session_log_path("mcp").read_text(encoding="utf-8")
    assert " call arrange " in audit and " call screenshot " in audit
    assert 'args={"graph": "mcp-demo"' in audit
    assert "call_action" not in audit


def test_demo_reports_a_server_that_is_not_there(capsys) -> None:
    sys.path.insert(0, str(SCRIPTS))
    try:
        import mcp_demo
    finally:
        sys.path.remove(str(SCRIPTS))
    assert mcp_demo.main(["--url", "http://127.0.0.1:1/mcp", "--pause", "0"]) == 2
    assert "Is SamDesk running" in capsys.readouterr().err
