"""Data-safety rules of the MCP graph tools that a review found missing."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.canvas


def add(mcp, node: str, nickname: str) -> str:
    return mcp.add_and_wait(node, nickname)


def test_save_graph_overwrite_keeps_a_backup_of_the_replaced_file(mcp_harness, mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    mcp.switch_graph("new_graph", "keep")
    add(mcp, "Pulse", "Tick")
    mcp.call("save_graph")
    kept = (graphs / "keep.json").read_bytes()

    mcp.switch_graph("new_graph", "work")
    add(mcp, "TaskStage", "Stage")
    mcp.call("save_graph", {"name": "keep", "overwrite": True})
    mcp_harness.wait_until(lambda: (graphs / "keep.json").read_bytes() != kept)

    assert (graphs / "keep.json").read_bytes() != kept
    backups = [p for p in (graphs / ".mcp-backup").iterdir() if p.name.endswith("-keep.json")]
    assert kept in [p.read_bytes() for p in backups]


def test_backups_made_in_one_second_do_not_replace_each_other(mcp_harness, mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    mcp.switch_graph("new_graph", "keep")
    add(mcp, "Pulse", "Tick")  # first change: backs up keep.json (empty)
    mcp.call("save_graph")
    mcp.switch_graph("new_graph", "work")
    mcp.call("save_graph", {"name": "keep", "overwrite": True})  # backs up keep.json again
    names = [p.name for p in (graphs / ".mcp-backup").iterdir() if p.name.endswith("keep.json")]
    assert len(names) == len(set(names)) == 2


def test_a_failed_backup_stops_the_change_and_is_retried(mcp_harness, mcp, tmp_path, monkeypatch) -> None:
    import samdesk_engine.mcp.workspace as workspace

    mcp_harness.drop("Pulse")
    real = workspace.shutil.copy2

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(workspace.shutil, "copy2", broken)
    before = len(mcp.call("get_graph")["members"])
    result = mcp.call_raw("add_node", {"node": "Pulse", "nickname": "Tick"})
    assert result.is_error
    assert len(mcp.call("get_graph")["members"]) == before

    monkeypatch.setattr(workspace.shutil, "copy2", real)
    add(mcp, "Pulse", "Tick")
    assert len(list((tmp_path / "graphs" / ".mcp-backup").iterdir())) == 1


def test_save_graph_says_so_when_saving_is_blocked(mcp_harness, mcp, tmp_path) -> None:
    mcp_harness.model.block_saves("the file could not be read")
    message = mcp.error("save_graph")
    assert "blocked" in message and "name" in message
    mcp.call("save_graph", {"name": "rescued"})
    mcp_harness.wait_until(lambda: (tmp_path / "graphs" / "rescued.json").is_file())


def test_graph_names_with_dots_open_the_file_they_name(mcp_harness, mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    created = mcp.switch_graph("new_graph", "v1.2")
    assert created["name"] == "v1.2" and (graphs / "v1.2.json").is_file()
    assert not (graphs / "v1.json").exists()
    add(mcp, "Pulse", "Tick")
    mcp.call("save_graph")
    mcp.switch_graph("new_graph", "other")
    opened = mcp.switch_graph("open_graph", "v1.2")
    assert opened["name"] == "v1.2" and len(opened["members"]) == 1
