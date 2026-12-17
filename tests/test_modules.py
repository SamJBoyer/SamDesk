"""Modules: selected nodes saved as a unit and dropped back with their parameters and cables."""

from __future__ import annotations

import json
from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from samdesk_ui.cables import pin_tag
from samdesk_ui.hit_test import item_state, screen_rect
from samdesk_canvas.testing import invoke_callback

from samdesk_canvas.board.modules import (
    available_modules,
    module_key,
    next_module_name,
    parse_module_key,
    read_module,
    save_module,
)

GIT_URL = "https://github.com/acme/widgets"


def test_module_files_round_trip(tmp_path: Path) -> None:
    assert next_module_name(tmp_path) == "module-1"
    document = {
        "members": {"m1": {"type": "samdesk", "node_name": "GhAccessNode", "position": [0, 0]}},
        "connections": [],
    }
    path = save_module("module-1", document, tmp_path)
    assert available_modules(tmp_path) == [path]
    assert next_module_name(tmp_path) == "module-2"
    assert json.loads(path.read_text(encoding="utf-8"))["name"] == "module-1"
    assert read_module(path).members["m1"]["node_name"] == "GhAccessNode"


def test_save_module_leaves_the_previous_file_when_the_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = save_module("module-1", {"members": {}, "connections": []}, tmp_path)
    original = path.read_text(encoding="utf-8")
    real_write = Path.write_text

    def fail_mid_write(self: Path, data: str, *args, **kwargs):
        if self.name.endswith(".tmp"):
            real_write(self, "{", encoding="utf-8")
            raise OSError("no space left on device")
        return real_write(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_mid_write)
    with pytest.raises(OSError, match="no space"):
        save_module("module-1", {"members": {"m": 1}, "connections": []}, tmp_path)

    assert path.read_text(encoding="utf-8") == original
    assert not path.with_name(path.name + ".tmp").exists()


def test_module_keys_do_not_collide_with_node_keys(tmp_path: Path) -> None:
    key = module_key(tmp_path / "module-3.json")
    assert key == "module:module-3"
    assert parse_module_key(key).name == "module-3.json"
    assert parse_module_key("samdesk:git") is None


def _text_values(tag) -> list[str]:
    found: list[str] = []
    for child in dpg.get_item_children(tag, slot=1) or []:
        if str(dpg.get_item_type(child)).endswith("mvText"):
            found.append(str(dpg.get_value(child) or ""))
        found.extend(_text_values(child))
    return found


@pytest.mark.canvas
def test_make_module_saves_selection_and_drop_recreates_it(harness) -> None:
    from samdesk_canvas.board.display_engine import NODE_EDITOR
    from samdesk_canvas.panels.catalog import CATALOG_BODY_TAG, CATALOG_MAKE_MODULE_TAG, CATALOG_MODULES_TAG

    texts = _text_values(CATALOG_BODY_TAG)
    assert texts.index("nodes") < texts.index("modules")
    assert not dpg.get_item_children(CATALOG_MODULES_TAG, slot=1)

    git = harness.drop("GhAccessNode", position=(40, 40))
    input = harness.drop("IssueSelector", position=(460, 40))
    # Typing is the action request that sets the URL on the runner's model.
    git.type_into("git_url", GIT_URL)
    harness.board.on_link(
        NODE_EDITOR,
        (pin_tag(git.tag_prefix, "repo", "out"), pin_tag(input.tag_prefix, "repo", "in")),
    )
    harness.settle()
    rects = [screen_rect(item_state(d.tag_prefix)) for d in (git, input)]
    harness.board.select_in_rect(
        (min(r[0] for r in rects) - 12, min(r[1] for r in rects) - 12),
        (max(r[2] for r in rects) + 12, max(r[3] for r in rects) + 12),
    )
    harness.pump(2)

    invoke_callback(
        dpg.get_item_callback(CATALOG_MAKE_MODULE_TAG), CATALOG_MAKE_MODULE_TAG, None, None
    )
    harness.pump(1)

    [path] = available_modules()
    document = read_module(path)
    assert {r["node_name"] for r in document.members.values()} == {"GhAccessNode", "IssueSelector"}
    saved_git = next(r for r in document.members.values() if r["node_name"] == "GhAccessNode")
    assert saved_git["parameters"]["GIT_URL"] == GIT_URL
    assert len(document.connections) == 1
    assert dpg.get_item_children(CATALOG_MODULES_TAG, slot=1)

    before = set(harness.model.members)
    # A module drop is ``add_member`` and ``connect``; the board follows the design event.
    harness.board.on_graph_drop(NODE_EDITOR, module_key(path), None)
    harness.wait_until(
        lambda: len(set(harness.model.members) - before) == 2 and len(harness.board.cables.links) == 2,
        message="the module's nodes and cable to arrive",
    )
    harness.settle()
    added = [harness.model.members[mid] for mid in set(harness.model.members) - before]
    assert sorted(m.name for m in added) == ["GhAccessNode", "IssueSelector"]
    new_git = next(m for m in added if m.name == "GhAccessNode")
    assert new_git.parameters["GIT_URL"] == GIT_URL
    added_ids = {m.member_id for m in added}
    assert all(m.is_hosted() for m in added)
    new_cables = [
        c for c in harness.model.connections
        if c["src"]["member_id"] in added_ids and c["dst"]["member_id"] in added_ids
    ]
    assert len(new_cables) == 1
    assert len(harness.board.cables.links) == 2
