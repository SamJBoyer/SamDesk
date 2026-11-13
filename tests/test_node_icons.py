"""Catalog icons are generated per node when no image file is shipped."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from samdesk_contracts import FeSpec, discover_frontends
from samdesk_contracts.chrome import NODE_BG, PAPER, costume_for

from samdesk_canvas.board import icons
from samdesk_canvas.board.icons import ICON_PX, render_node_icon


@lru_cache(maxsize=1)
def _catalog() -> dict[str, FeSpec]:
    """Every installed front-end, by catalog name. Discovered, never listed here."""
    catalog = discover_frontends()
    assert catalog, "discovery found no front-ends"
    return catalog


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


def test_every_catalog_node_gets_a_distinct_icon() -> None:
    """Shipped icon file or generated mark, one per installed node, all different."""
    catalog = _catalog()
    sheets: dict[str, tuple] = {}
    for name, spec in catalog.items():
        if spec.icon:
            # A shipped image wins in the catalog. A path that is not a file
            # silently falls back to the generated mark, so it must exist.
            assert Path(spec.icon).is_file(), f"{name}: icon {spec.icon} is not a file"
            continue
        sheets[name] = _pixels(name)
    for name, pixels in sheets.items():
        assert len(set(pixels)) > 1, f"{name}: flat tile"
        assert render_node_icon(name) == render_node_icon(name), f"{name}: not stable"
    # Distinct: a monogram collision (two nodes sharing two letters) or a
    # copied mark would make two catalog buttons look the same.
    seen: dict[tuple, str] = {}
    for name, pixels in sheets.items():
        assert pixels not in seen, f"{name} draws the same icon as {seen.get(pixels)}"
        seen[pixels] = name


def test_icon_marks_name_only_installed_nodes() -> None:
    """A mark for a node that no longer exists is dead code with a name attached."""
    assert set(icons._MARKS) <= set(_catalog()), sorted(set(icons._MARKS) - set(_catalog()))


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


def test_icon_colors_follow_the_node_class() -> None:
    """Each icon is drawn in its costume's class color, on the ink field."""
    for name in _catalog():
        sheet = _bytes(name)
        accent = icons._on_ink(costume_for(name).hover_color)
        assert accent in sheet, f"{name}: class color missing from its icon"
        assert NODE_BG in sheet, f"{name}: no ink field"
    # Filled classes paint the tile and stamp the mark in paper.
    for name in icons._FILLED:
        assert PAPER in _bytes(name), name


def test_dark_costumes_still_read_on_ink() -> None:
    for name in _catalog():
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
