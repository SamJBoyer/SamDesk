"""Catalog icons are generated per node when no image file is shipped."""

from __future__ import annotations

from pathlib import Path

from samdesk_contracts.chrome import NODE_BG, PAPER

from engine import icons
from engine.icons import ICON_PX, render_node_icon

_NODES = (
    "GhAccessNode",
    "Folder",
    "Pulse",
    "CursorCloudFactory",
    "CursorRemoteFactory",
    "TicketDispatcher",
    "MergeResolver",
    "PRManager",
    "IssueBuilder",
    "VisionBoard",
)


def _pixels(name: str) -> tuple[tuple[float, float, float, float], ...]:
    data = render_node_icon(name)
    assert len(data) == ICON_PX * ICON_PX * 4
    assert all(0.0 <= channel <= 1.0 for channel in data)
    return tuple(zip(data[0::4], data[1::4], data[2::4], data[3::4]))


def _bytes(name: str) -> list[tuple[int, int, int, int]]:
    return [
        tuple(int(round(channel * 255)) for channel in pixel)
        for pixel in _pixels(name)
    ]


def _components(indexes: list[int]) -> int:
    remaining = set(indexes)
    count = 0
    while remaining:
        count += 1
        stack = [remaining.pop()]
        while stack:
            index = stack.pop()
            x, y = index % ICON_PX, index // ICON_PX
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if 0 <= nx < ICON_PX and 0 <= ny < ICON_PX:
                    neighbor = ny * ICON_PX + nx
                    if neighbor in remaining:
                        remaining.remove(neighbor)
                        stack.append(neighbor)
    return count


def test_each_node_icon_is_distinct_and_not_a_flat_tile() -> None:
    sheets = {name: _pixels(name) for name in _NODES}
    assert len(set(sheets.values())) == len(_NODES)
    for name, pixels in sheets.items():
        assert len(set(pixels)) > 1, name
        assert render_node_icon(name) == render_node_icon(name)


def test_unknown_node_gets_its_own_monogram() -> None:
    ralph = _pixels("ralph")
    other = _pixels("other")
    assert ralph != other
    assert ralph != _pixels("GhAccessNode")
    assert ralph == _pixels("ralph")


def _interior(index: int) -> bool:
    x, y = index % ICON_PX, index // ICON_PX
    return 8 <= x < ICON_PX - 8 and 8 <= y < ICON_PX - 8


def test_cloud_factory_stacks_meet_the_cloud() -> None:
    sheet = _bytes("CursorCloudFactory")
    cloud = {
        index
        for index, pixel in enumerate(sheet)
        if pixel == PAPER and _interior(index)
    }
    assert _components(list(cloud)) == 1
    accent = next(pixel for pixel in sheet if pixel not in (NODE_BG, PAPER))
    remaining = {
        index
        for index, pixel in enumerate(sheet)
        if pixel == accent and _interior(index)
    }
    assert _components(list(remaining)) == 3
    touches = 0
    while remaining:
        stack = [remaining.pop()]
        touches_cloud = False
        cursor = 0
        while cursor < len(stack):
            index = stack[cursor]
            cursor += 1
            x, y = index % ICON_PX, index // ICON_PX
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if not (0 <= nx < ICON_PX and 0 <= ny < ICON_PX):
                    continue
                neighbor = ny * ICON_PX + nx
                if neighbor in cloud:
                    touches_cloud = True
                if neighbor in remaining:
                    remaining.remove(neighbor)
                    stack.append(neighbor)
        assert touches_cloud
        touches += 1
    assert touches == 3


def _at(sheet: list[tuple[int, int, int, int]], x: int, y: int) -> tuple[int, int, int, int]:
    return sheet[y * ICON_PX + x]


def test_icon_colors_follow_the_node_class() -> None:
    from samdesk_contracts.chrome import costume_for

    purple = costume_for("CursorCloudFactory").hover_color
    orange = costume_for("TicketDispatcher").hover_color
    blue = costume_for("GhAccessNode").hover_color
    red = costume_for("Pulse").hover_color
    for name in ("CursorCloudFactory", "CursorRemoteFactory"):
        sheet = _bytes(name)
        assert _at(sheet, 2, 24) == purple
        assert _at(sheet, 8, 42) == NODE_BG
    for name in ("TicketDispatcher", "MergeResolver"):
        sheet = _bytes(name)
        assert _at(sheet, 2, 24) == orange
        assert _at(sheet, 8, 42) == NODE_BG
    for name in ("GhAccessNode", "IssueBuilder"):
        sheet = _bytes(name)
        assert _at(sheet, 2, 24) == blue
        assert _at(sheet, 40, 10) == blue
        assert PAPER in sheet
    pulse = _bytes("Pulse")
    assert _at(pulse, 2, 24) == red
    assert _at(pulse, 40, 10) == red
    assert PAPER in pulse
    assert set(icons._MARKS) == set(_NODES)
    assert "agent" not in icons._MARKS
    assert "squad" not in icons._MARKS


def test_dark_costumes_still_read_on_ink() -> None:
    for name in ("GhAccessNode", "Folder"):
        colors = {pixel for pixel in _bytes(name)} - {NODE_BG, PAPER}
        assert colors, name
        for color in colors:
            assert icons._contrast(color, NODE_BG) >= 3.0, (name, color)


def test_ticket_arrow_stays_distinct_on_paper() -> None:
    colors = {pixel for pixel in _bytes("TicketDispatcher")} - {NODE_BG, PAPER}
    assert colors
    for color in colors:
        assert icons._contrast(color, PAPER) >= 3.0


class _FakeDpg:
    def __init__(self) -> None:
        self.alive: set[str] = set()
        self.data: dict[str, list[float]] = {}

    def does_item_exist(self, tag: str) -> bool:
        return tag in self.alive

    def add_texture_registry(self, tag: str) -> None:
        self.alive.add(tag)

    def delete_item(self, tag: str) -> None:
        self.alive.discard(tag)
        self.data.pop(tag, None)

    def add_static_texture(
        self,
        width: int,
        height: int,
        data: list[float],
        tag: str,
        parent: str,
    ) -> None:
        assert parent in self.alive
        assert len(data) == width * height * 4
        self.alive.add(tag)
        self.data[tag] = list(data)

    def load_image(self, path: str) -> tuple[int, int, int, list[float]]:
        return 1, 1, 4, [0.1, 0.2, 0.3, 1.0]


def test_texture_cache_does_not_keep_replaced_pixels(tmp_path: Path, monkeypatch) -> None:
    fake = _FakeDpg()
    monkeypatch.setattr(icons, "_dpg", lambda: fake)
    previous = dict(icons._CACHE)
    icons._CACHE.clear()
    try:
        path = tmp_path / "icon.png"
        path.write_bytes(b"fake")
        suffix = "samdesk:GhAccessNode"
        generated = icons.get_icon_texture_for_path(None, tag_suffix=suffix, name="GhAccessNode")
        assert fake.data[str(generated)] == render_node_icon("GhAccessNode")

        loaded = icons.get_icon_texture_for_path(str(path), tag_suffix=suffix, name="GhAccessNode")
        assert fake.data[str(loaded)] == [0.1, 0.2, 0.3, 1.0]

        again = icons.get_icon_texture_for_path(None, tag_suffix=suffix, name="GhAccessNode")
        assert fake.data[str(again)] == render_node_icon("GhAccessNode")

        reloaded = icons.get_icon_texture_for_path(str(path), tag_suffix=suffix, name="GhAccessNode")
        assert fake.data[str(reloaded)] == [0.1, 0.2, 0.3, 1.0]

        from_key = icons.get_icon_texture_for_path(None, tag_suffix=suffix)
        assert fake.data[str(from_key)] == render_node_icon("GhAccessNode")
    finally:
        icons._CACHE.clear()
        icons._CACHE.update(previous)
