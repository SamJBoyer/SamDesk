"""The pure layout behind the MCP ``arrange`` tool (no Dear PyGui)."""

from __future__ import annotations

from samdesk_engine.mcp.arrange import arrange, overlaps, pull_outputs_right

SIZES = {name: (200.0, 100.0) for name in ("repo", "pulse", "intake", "model", "stage", "factory")}
EDGES = [
    ("pulse", "intake"),
    ("repo", "intake"),
    ("intake", "stage"),
    ("model", "stage"),
    ("stage", "factory"),
]


def test_an_output_sits_one_column_left_of_its_nearest_target() -> None:
    depth = pull_outputs_right(list(SIZES), EDGES, {"repo": 0, "pulse": 0, "model": 0, "intake": 1, "stage": 2, "factory": 3})
    assert depth["model"] == 1
    assert depth["repo"] == depth["pulse"] == 0


def test_empty_columns_close_up() -> None:
    depth = pull_outputs_right(["a", "b"], [("a", "b")], {"a": 0, "b": 5})
    assert depth == {"a": 0, "b": 1}


def test_arrange_puts_the_model_beside_the_stage_without_overlap() -> None:
    placed = arrange(SIZES, EDGES)
    x = {name: pos[0] for name, pos in placed.items()}
    assert x["repo"] == x["pulse"] < x["intake"] == x["model"] < x["stage"] < x["factory"]
    rects = [(p[0], p[1], p[0] + SIZES[n][0], p[1] + SIZES[n][1]) for n, p in placed.items()]
    assert not any(overlaps(a, b) for i, a in enumerate(rects) for b in rects[i + 1 :])
    assert arrange(SIZES, EDGES, placed) == placed
