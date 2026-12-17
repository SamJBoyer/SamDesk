"""Data-safety rules of the MCP graph tools that a review found missing."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.canvas


def test_save_graph_overwrite_keeps_a_backup_of_the_replaced_file(mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    mcp.call("new_graph", {"graph": "keep"})
    mcp.call("add_node", {"graph": "keep", "node": "Pulse", "nickname": "Tick"})
    mcp.call("save_graph", {"graph": "keep"})
    kept = (graphs / "keep.json").read_bytes()

    mcp.call("new_graph", {"graph": "work"})
    mcp.call("add_node", {"graph": "work", "node": "TaskStage", "nickname": "Stage"})
    mcp.call("save_graph", {"graph": "work", "name": "keep", "overwrite": True})

    assert (graphs / "keep.json").read_bytes() != kept
    backups = [p for p in (graphs / ".mcp-backup").iterdir() if p.name.endswith("-keep.json")]
    assert kept in [p.read_bytes() for p in backups]


def test_backups_made_in_one_second_do_not_replace_each_other(mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    mcp.call("new_graph", {"graph": "keep"})
    mcp.call("add_node", {"graph": "keep", "node": "Pulse", "nickname": "Tick"})  # first change: backs up keep.json
    mcp.call("save_graph", {"graph": "keep"})
    mcp.call("new_graph", {"graph": "work"})
    mcp.call("save_graph", {"graph": "work", "name": "keep", "overwrite": True})  # backs up keep.json again
    names = [p.name for p in (graphs / ".mcp-backup").iterdir() if p.name.endswith("keep.json")]
    assert len(names) == len(set(names)) == 2


def test_a_failed_backup_stops_the_change_and_is_retried(mcp, tmp_path, monkeypatch) -> None:
    import samdesk_engine.mcp.workspace as workspace

    real = workspace.shutil.copy2

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(workspace.shutil, "copy2", broken)
    result = mcp.call_raw("add_node", {"node": "Pulse", "nickname": "Tick"})
    assert result.is_error
    assert mcp.call("get_graph")["members"] == []

    monkeypatch.setattr(workspace.shutil, "copy2", real)
    mcp.add("Pulse", "Tick")
    assert len(list((tmp_path / "graphs" / ".mcp-backup").iterdir())) == 1


def test_save_graph_names_the_graph_that_is_not_running(mcp, tmp_path) -> None:
    (tmp_path / "graphs" / "asleep.json").write_text('{"members": {}, "connections": []}', encoding="utf-8")
    message = mcp.error("save_graph", {"graph": "asleep"})
    assert "No graph runner is running for 'asleep'" in message and "open_graph" in message
    # Nothing was written for it, and nothing was backed up.
    assert not (tmp_path / "graphs" / ".mcp-backup").exists()


def test_graph_names_with_dots_start_the_file_they_name(mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    created = mcp.call("new_graph", {"graph": "v1.2"})
    assert created["name"] == "v1.2" and (graphs / "v1.2.json").is_file()
    assert not (graphs / "v1.json").exists()
    mcp.call("add_node", {"graph": "v1.2", "node": "Pulse", "nickname": "Tick"})
    mcp.call("save_graph", {"graph": "v1.2"})
    mcp.call("new_graph", {"graph": "other"})
    mcp.call("close_graph", {"graph": "v1.2"})
    opened = mcp.call("open_graph", {"graph": "v1.2"})
    assert opened["name"] == "v1.2" and opened["members"] == 1
