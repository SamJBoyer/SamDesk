"""Tidy a graph left to right by cable flow. Pure: no Dear PyGui.

Layered layout: a node sits one column right of the furthest node that feeds
it, columns are ordered to keep cables short, and nothing overlaps. Positions
land on the canvas grid. Nodes with no cable go in a row under the flow.
"""

from __future__ import annotations

from typing import Iterable, Mapping, Sequence

GRID = 28.0
# Column gap leaves room for cables to bend; row gap leaves room for the
# nickname label that floats above each node.
COLUMN_GAP = 4 * GRID
ROW_GAP = 2 * GRID
ORIGIN = (2 * GRID, 3 * GRID)

Size = tuple[float, float]
Point = tuple[float, float]
Edge = tuple[str, str]


def snap(value: float, grid: float = GRID) -> float:
    return round(float(value) / grid) * grid


def snap_up(value: float, grid: float = GRID) -> float:
    steps = float(value) / grid
    whole = int(steps)
    return (whole if whole == steps else whole + 1) * grid


def _acyclic(nodes: Sequence[str], edges: Iterable[Edge]) -> list[Edge]:
    """Edges with every back edge dropped, so layering terminates on a loop."""
    out: dict[str, list[str]] = {n: [] for n in nodes}
    for src, dst in edges:
        if src in out and dst in out and src != dst and dst not in out[src]:
            out[src].append(dst)
    state: dict[str, int] = {}
    kept: list[Edge] = []

    def visit(node: str) -> None:
        state[node] = 1
        for nxt in out[node]:
            mark = state.get(nxt, 0)
            if mark == 1:
                continue  # back edge
            kept.append((node, nxt))
            if mark == 0:
                visit(nxt)
        state[node] = 2

    for node in nodes:
        if state.get(node, 0) == 0:
            visit(node)
    return kept


def layers(nodes: Sequence[str], edges: Iterable[Edge]) -> dict[str, int]:
    """Column index per node: 0 for outputs, else one past its deepest feeder."""
    kept = _acyclic(nodes, edges)
    feeders: dict[str, list[str]] = {n: [] for n in nodes}
    for src, dst in kept:
        feeders[dst].append(src)
    depth: dict[str, int] = {}

    def of(node: str) -> int:
        if node not in depth:
            depth[node] = 0  # guards a cycle the DFS order left in
            depth[node] = max((of(f) + 1 for f in feeders[node]), default=0)
        return depth[node]

    for node in nodes:
        of(node)
    return depth


def topological_order(nodes: Sequence[str], edges: Iterable[Edge]) -> list[str]:
    """Flow order: by column, then by the order given."""
    depth = layers(nodes, edges)
    index = {n: i for i, n in enumerate(nodes)}
    return sorted(nodes, key=lambda n: (depth[n], index[n]))


def pull_outputs_right(
    nodes: Sequence[str], edges: Iterable[Edge], depth: Mapping[str, int]
) -> dict[str, int]:
    """Move each output (a node nothing feeds) to the column just left of its
    nearest target, so a Model feeding a late stage sits beside that stage
    instead of sending its cable behind the nodes in between. Empty columns
    are then closed up."""
    out = dict(depth)
    fed = {dst for _src, dst in edges}
    targets: dict[str, list[str]] = {n: [] for n in nodes}
    for src, dst in edges:
        if src in targets and dst in out:
            targets[src].append(dst)
    for node in nodes:
        if node not in fed and targets[node]:
            out[node] = max(out[node], min(out[t] for t in targets[node]) - 1)
    used = sorted(set(out.values()))
    index = {col: i for i, col in enumerate(used)}
    return {node: index[col] for node, col in out.items()}


def arrange(
    sizes: Mapping[str, Size],
    edges: Iterable[Edge],
    current: Mapping[str, Point] | None = None,
    *,
    origin: Point = ORIGIN,
) -> dict[str, Point]:
    """New top-left world position for every node in ``sizes``.

    ``current`` (present positions) only breaks ties, so arranging twice
    gives the same picture.
    """
    current = current or {}
    nodes = sorted(
        sizes, key=lambda n: (current.get(n, (0.0, 0.0))[1], current.get(n, (0.0, 0.0))[0], n)
    )
    edge_list = [(s, d) for s, d in edges if s in sizes and d in sizes and s != d]
    touched = {n for edge in edge_list for n in edge}
    flow = [n for n in nodes if n in touched]
    loose = [n for n in nodes if n not in touched]

    placed: dict[str, Point] = {}
    bottom = origin[1]
    if flow:
        depth = pull_outputs_right(flow, edge_list, layers(flow, edge_list))
        columns: dict[int, list[str]] = {}
        for node in flow:
            columns.setdefault(depth[node], []).append(node)
        neighbors: dict[str, list[str]] = {n: [] for n in flow}
        for src, dst in edge_list:
            neighbors[src].append(dst)
            neighbors[dst].append(src)

        # Order each column by where its neighbors sit; a few sweeps settle it.
        rank = {n: float(i) for col in columns.values() for i, n in enumerate(col)}
        for _ in range(4):
            for col in sorted(columns):
                members = columns[col]
                keyed = []
                for i, node in enumerate(members):
                    near = [rank[m] for m in neighbors[node] if depth[m] != col]
                    keyed.append((sum(near) / len(near) if near else rank[node], i, node))
                keyed.sort()
                columns[col] = [node for _, _, node in keyed]
                for i, node in enumerate(columns[col]):
                    rank[node] = float(i)

        heights = {
            col: sum(snap_up(sizes[n][1]) for n in members) + ROW_GAP * (len(members) - 1)
            for col, members in columns.items()
        }
        tallest = max(heights.values())
        x = origin[0]
        for col in sorted(columns):
            members = columns[col]
            # Center a short column against the tallest one.
            y = origin[1] + snap((tallest - heights[col]) / 2.0)
            for node in members:
                placed[node] = (snap(x), snap(y))
                y += snap_up(sizes[node][1]) + ROW_GAP
            x += snap_up(max(sizes[n][0] for n in members)) + COLUMN_GAP
        bottom = origin[1] + tallest + ROW_GAP + GRID

    x = origin[0]
    for node in loose:
        placed[node] = (snap(x), snap(bottom))
        x += snap_up(sizes[node][0]) + COLUMN_GAP / 2.0
    return placed


def overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    """True when two ``(left, top, right, bottom)`` rects share any area."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def free_slot(
    size: Size,
    taken: Sequence[tuple[float, float, float, float]],
    start: Point = ORIGIN,
) -> Point:
    """The first grid position at or below ``start`` where ``size`` overlaps nothing.

    Scans down the starting column, then moves one column right and repeats.
    """
    width, height = snap_up(size[0]), snap_up(size[1])
    x = snap(start[0])
    for _column in range(64):
        y = snap(start[1])
        for _row in range(64):
            rect = (x - GRID, y - ROW_GAP, x + width + GRID, y + height + GRID)
            if not any(overlaps(rect, other) for other in taken):
                return x, y
            y += GRID
        x += width + COLUMN_GAP
    return snap(start[0]), snap(start[1])
