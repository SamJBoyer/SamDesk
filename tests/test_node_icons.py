"""Catalog icons are generated per node when no image file is shipped."""

from engine.icons import ICON_PX, render_node_icon

_NODES = (
    "git",
    "pulse",
    "cloud_factory",
    "cloud_remote",
    "agent",
    "squad",
    "work_dispatcher",
    "auto_integrate",
    "pr_manager",
    "oscillator",
    "chroma",
    "stage",
)


def _pixels(name: str) -> tuple[tuple[float, float, float, float], ...]:
    data = render_node_icon(name)
    assert len(data) == ICON_PX * ICON_PX * 4
    assert all(0.0 <= channel <= 1.0 for channel in data)
    return tuple(zip(data[0::4], data[1::4], data[2::4], data[3::4]))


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
    assert ralph != _pixels("git")
    assert ralph == _pixels("ralph")
