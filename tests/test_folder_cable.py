"""The FOLDER cable carries a grant name; each input resolves it where it runs."""

from __future__ import annotations

import json
from typing import Any

import dearpygui.dearpygui as dpg
import pytest

from samdesk_ui import cables
from samdesk_ui.cables import PIN_KINDS, connected_folder, kinds_compatible, pin_tag
from samdesk_contracts.chrome import SIGNAL
from samdesk_contracts.folders import ENV_FOLDERS, FolderNotGranted


class _Bus:
    zoom = 1.0

    def __init__(self, links: dict[str, Any] | None = None) -> None:
        self.links = dict(links or {})
        self.values: dict[str, Any] = {}

    def write(self, pin: str, value: Any) -> None:
        self.values[pin] = value

    def read(self, dst: str, default: Any) -> Any:
        return self.links.get(dst, default)

    def connected(self, dst: str) -> bool:
        return dst in self.links

    def attach(self, *_args, **_kwargs) -> None:
        pass

    def detach(self, *_args) -> None:
        pass


@pytest.fixture
def granted(monkeypatch, tmp_path):
    monkeypatch.setenv(
        ENV_FOLDERS,
        json.dumps({"notes": {"path": str(tmp_path), "writable": True}, "inbox": str(tmp_path)}),
    )
    return tmp_path


@pytest.fixture
def bus():
    live = _Bus()
    cables.bind_graph(live)
    yield live
    cables.bind_graph(None)


def test_folder_cables_join_only_folder_pins() -> None:
    assert "folder" in PIN_KINDS
    folder = {"kind": "folder"}
    assert kinds_compatible(folder, folder)
    assert not kinds_compatible(folder, {"kind": "gh"})
    assert not kinds_compatible({"kind": "when"}, folder)
    assert cables.pin_label_color("folder") == SIGNAL


def test_the_canvas_paints_every_cable_kind() -> None:
    from samdesk_canvas.board.cables import _KIND_COLOR

    assert set(PIN_KINDS) <= set(_KIND_COLOR)


def test_an_unconnected_or_empty_input_has_no_folder(bus, granted) -> None:
    assert connected_folder("input") is None
    bus.links[pin_tag("input", "folder", "in")] = "  "
    assert connected_folder("input") is None


def test_an_input_resolves_the_name_on_this_computer(bus, granted) -> None:
    bus.links[pin_tag("input", "folder", "in")] = {"name": "notes"}
    grant = connected_folder("input")
    assert grant is not None
    assert (grant.name, grant.path, grant.writable) == ("notes", granted.resolve(), True)


def test_a_name_this_computer_lacks_is_refused_by_name(bus, granted) -> None:
    bus.links[pin_tag("input", "folder", "in")] = {"name": "research"}
    with pytest.raises(FolderNotGranted) as caught:
        connected_folder("input")
    assert caught.value.name == "research"


@pytest.mark.canvas
def test_folder_node_broadcasts_the_picked_grant(bus, granted, offline_preview) -> None:
    """The bare view on the preview binding (a local model): combo, lamp, pin."""
    from folder_app import (
        COLOR_DIM,
        COLOR_MISSING,
        COLOR_OK,
        FolderNode,
        _LIVE,
        list_folders,
        read_parameters,
        set_folder,
    )

    tag = "test_folder"
    out = pin_tag(tag, "folder", "out")
    dpg.create_context()
    node = None
    try:
        with dpg.window():
            dpg.add_combo([], tag=f"{tag}::folder")
            with dpg.drawlist(width=16, height=22):
                dpg.draw_circle((8, 11), 6, tag=f"{tag}::grant_light", color=(0, 0, 0, 255))
        node = FolderNode({"FOLDER": ""})
        node._root_tag = tag
        _LIVE[tag] = node

        assert list_folders(tag) == [
            {"name": "inbox", "writable": False},
            {"name": "notes", "writable": True},
        ]
        assert all("path" not in row for row in list_folders(tag))

        set_folder(tag, "notes")
        node.evaluate(0.0)
        assert bus.values[out] == {"name": "notes"}
        assert dpg.get_value(f"{tag}::folder") == "notes"
        assert dpg.get_item_user_data(f"{tag}::grant_light") == COLOR_OK
        assert read_parameters(tag) == {"FOLDER": "notes"}

        set_folder(tag, "research")
        node.evaluate(0.0)
        assert bus.values[out] == {"name": "research"}
        assert dpg.get_item_configuration(f"{tag}::folder")["items"][-1] == "research"
        assert dpg.get_item_user_data(f"{tag}::grant_light") == COLOR_MISSING

        set_folder(tag, "")
        node.evaluate(0.0)
        assert bus.values[out] == {}
        assert dpg.get_item_user_data(f"{tag}::grant_light") == COLOR_DIM

        with pytest.raises(ValueError):
            set_folder(tag, "../etc")
        assert read_parameters(tag) == {"FOLDER": ""}
    finally:
        if node is not None:
            node.shutdown()
        dpg.destroy_context()
    assert list_folders(tag) == []
