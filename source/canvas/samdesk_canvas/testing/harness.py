"""Boot the real SamDesk canvas under test control.

The canvas and every FE live in one Python process — FEs are ``dpg.node`` items
inside the canvas ``node_editor``, not separate windows — so a test drives the
same code a click would: it addresses widgets by tag, invokes their real bound
callbacks, and advances frames itself with ``Engine.step()`` instead of handing
control to ``Engine.run()``.

``harness.engine`` is the SamDesk Engine hosting every panel; ``harness.board``
is the canvas panel's board (``DisplayEngine``): drop, cables, zoom, graph files.

The board is a viewer of the graph's runner. The graph must be in the graphs
home and running (``runner_canvas`` in ``tests/conftest.py`` starts a Supervisor
that runs the real runner module). Design edits are design commands;
:meth:`CanvasHarness.settle` pumps until the runner answers and the board shows
the result. This harness never runs node logic in the canvas process.

The viewport is shown on the framebuffer origin (Xvfb). A minimized viewport
renders nothing and ``output_frame_buffer``
writes an empty PNG. These tests need a display; they are not headless.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import dearpygui.dearpygui as dpg

from samdesk_ui import frame_pump
from samdesk_canvas.testing.driver import NodeDriver

DEFAULT_TIMEOUT_SEC = 10.0


class HarnessTimeout(AssertionError):
    """A ``wait_until`` predicate never became true."""


class PumpProbe:
    """Counts shared frame-pump ticks.

    Registered like any FE's per-frame drain, so it goes dead exactly when the
    real FEs' drains do.
    """

    def __init__(self) -> None:
        self.ticks = 0
        frame_pump.register(self._tick)

    def _tick(self) -> None:
        self.ticks += 1

    def remove(self) -> None:
        frame_pump.unregister(self._tick)


def _canvas_api() -> tuple[Any, Any, Any, Any, Any]:
    """Import the canvas construction path, or explain why it is not importable."""
    try:
        from samdesk_canvas.board.display_engine import NODE_EDITOR
        from samdesk_canvas.board.graph_model import GraphModel
        from samdesk_canvas.board.samdesk_registry import (
            discover_samdesk_frontends,
            palette_key,
        )
        from samdesk_canvas.main import build_canvas
    except ImportError as exc:  # pragma: no cover - environment problem
        raise RuntimeError(
            "samdesk_canvas is not importable. Put source/contracts, ui, engine, "
            "and canvas (samdesk_contracts.core_package_dirs()) "
            f"on sys.path before booting CanvasHarness. Original error: {exc}"
        ) from exc
    return GraphModel, NODE_EDITOR, discover_samdesk_frontends, palette_key, build_canvas


class CanvasHarness:
    """A booted canvas with deliberate time control.

    Typical use::

        with CanvasHarness(graph_path=tmp_path / "graph.json") as harness:
            d = harness.drop("IssueSelector")
            harness.wait_until(lambda: d.get("status_text") != "Idle")
    """

    def __init__(
        self,
        *,
        graph_path: Path,
        width: int = 1280,
        height: int = 800,
        viewport_pos: Optional[tuple[int, int]] = (0, 0),
        supervisor_panel: bool = False,
        graph_bar: bool = True,
        artifacts_dir: Optional[Path] = None,
        warmup_frames: int = 5,
        mcp: bool = False,
    ) -> None:
        self.graph_path = Path(graph_path)
        self.viewer = True
        # A GraphRunner on a thread of this process (tests), for live_model.
        self.runner: Any = None
        self.width = width
        self.height = height
        self.viewport_pos = viewport_pos
        self.supervisor_panel = supervisor_panel
        self.graph_bar = graph_bar
        self.artifacts_dir = Path(artifacts_dir) if artifacts_dir else None
        self.warmup_frames = warmup_frames
        # Start the Engine's MCP server on a free port (``engine.mcp.url``).
        self.mcp = bool(mcp)

        self.model: Any = None
        self.engine: Any = None
        self.board: Any = None
        self.frames = 0
        self._booted = False
        self._shot_seq = 0
        self._drivers: dict[str, NodeDriver] = {}

        (
            self._GraphModel,
            self._node_editor,
            self._discover,
            self._palette_key,
            self._build_canvas,
        ) = _canvas_api()

    # --- lifecycle ---

    def boot(self) -> "CanvasHarness":
        if self._booted:
            return self
        self._discover()
        from samdesk_canvas.testing.mux_demo import install

        install()
        self.model = self._GraphModel(self.graph_path)
        self.model.load()
        self.engine = self._build_canvas(
            self.model,
            width=self.width,
            height=self.height,
            viewport_pos=self.viewport_pos,
            supervisor_panel=self.supervisor_panel,
            graph_bar=self.graph_bar,
            start_mcp=self.mcp,
            mcp_port=0 if self.mcp else None,
        )
        self.board = self.engine.panel("canvas").board
        self._booted = True
        self._sync_drivers()
        self.pump(self.warmup_frames)
        return self

    def shutdown(self) -> None:
        """Tear the board and the engine down, leaving no module state behind.

        Detach the viewer before the Engine shuts down its panels, resets the
        shared ``frame_pump`` and pub/sub, and destroys the context. Node logic
        and its polling threads belong to the graph runner, not this process.
        """
        if not self._booted:
            return
        try:
            self.clear_board()
        finally:
            self._drivers.clear()
            if self.engine is not None:
                try:
                    self.engine.shutdown()
                except Exception:
                    pass
            frame_pump.reset()
            self._booted = False
            self.model = None
            self.engine = None
            self.board = None

    def __enter__(self) -> "CanvasHarness":
        return self.boot()

    def __exit__(self, *_exc: object) -> None:
        self.shutdown()

    # --- time ---

    def pump(self, n: int = 1) -> int:
        """Run ``n`` engine frames: the same ``Engine.step()`` the real loop runs."""
        if not self._booted:
            raise RuntimeError("CanvasHarness.boot() must run before pumping frames")
        rendered = 0
        for _ in range(max(0, int(n))):
            if not self.engine.step():
                break
            self.frames += 1
            rendered += 1
        return rendered

    def wait_until(
        self,
        predicate: Callable[[], bool],
        *,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        message: str = "",
        screenshot: bool = True,
    ) -> None:
        """Pump frames until ``predicate`` holds; raise ``HarnessTimeout`` if it never does.

        Every FE in this workflow updates through a background thread into a
        queue drained by the shared frame pump, and panels hear each other one
        frame late (local pub/sub drains in ``step()``), so a fixed frame count is a race
        that can read as "no bug" when the pump is in fact dead.
        """
        deadline = time.monotonic() + float(timeout)
        while True:
            if predicate():
                return
            if time.monotonic() >= deadline:
                detail = message or getattr(predicate, "__doc__", "") or "predicate"
                artifact = ""
                if screenshot:
                    try:
                        artifact = f" (screenshot: {self.screenshot('timeout')})"
                    except Exception as exc:  # pragma: no cover - artifact best effort
                        artifact = f" (screenshot failed: {exc})"
                raise HarnessTimeout(
                    f"Timed out after {timeout:.1f}s waiting for {detail}{artifact}"
                )
            self.pump(1)

    def wait_for_value(
        self,
        driver: NodeDriver,
        suffix: str,
        expected: Any,
        *,
        timeout: float = DEFAULT_TIMEOUT_SEC,
    ) -> None:
        self.wait_until(
            lambda: driver.exists(suffix) and driver.get(suffix) == expected,
            timeout=timeout,
            message=f"{driver.node_name} {suffix!r} to become {expected!r}",
        )

    def wait_for_widget(
        self,
        driver: NodeDriver,
        suffix: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SEC,
    ) -> None:
        self.wait_until(
            lambda: driver.exists(suffix),
            timeout=timeout,
            message=f"{driver.node_name} widget {suffix!r} to appear",
        )

    # --- board ---

    def settle(self, *, timeout: float = DEFAULT_TIMEOUT_SEC) -> None:
        """Viewer board: pump until every design command and action has been answered,
        the runner's newest design is on the board, and no view holds back a render."""
        viewer = self.board.viewer

        def quiet() -> bool:
            link = viewer.link
            if link is None or not link.idle() or viewer.lifecycle_busy:
                return False
            return not any(live.busy() for live in self._bindings())

        self.wait_until(quiet, timeout=timeout, message="the runner to answer and the board to follow")
        self.pump(2)

    def act(self, driver: Any, action: str, /, **args: Any) -> Any:
        """Send one action request to ``driver``'s member and return the runner's result.

        This is the request a click sends, but it waits for the reply the way the
        protocol's requester does (``send_request``), so a test can read an
        action's answer. A refused or unanswered request raises ``AssertionError``.
        The board is settled afterwards.
        """
        from samdesk_contracts.runner import protocol as rp
        from samdesk_contracts.runner.requester import send_request

        member_id = str(getattr(driver, "member_id", driver))
        graph = self.board.viewer.graph
        assert graph, "no graph is viewed"
        request = rp.action_call(graph, member_id, action, dict(args))
        reply = send_request(self._request_client(), request)
        if not reply.ok:
            raise AssertionError(f"{action} on {member_id} refused: {reply.code} {reply.detail}")
        self.settle()
        return reply.result

    def live_model(self, driver: Any) -> Any:
        """The member's model inside the runner, when the test hosts that runner in process.

        Set ``harness.runner`` (a ``GraphRunner``) to use it. Reading the model
        from the test thread is a test-only shortcut; the canvas never does.
        """
        runner = getattr(self, "runner", None)
        assert runner is not None, "live_model needs an in-process runner (harness.runner)"
        member_id = str(getattr(driver, "member_id", driver))
        model = runner.host.model(member_id)
        assert model is not None, f"the runner hosts no model for {member_id}"
        return model

    def _request_client(self) -> Any:
        client = getattr(self, "_requests", None)
        if client is None:
            from samdesk_contracts.supervisor_client import redis_connect

            client = self._requests = redis_connect()
        return client

    def wait_attached(self, *, timeout: float = 20.0) -> None:
        """Viewer board: pump until the board shows the viewed graph's runner."""
        self.wait_until(
            lambda: self.board.viewer.link is not None and self.board.viewer.link.document is not None,
            timeout=timeout,
            message=f"the board to attach to {self.board.viewer.graph}'s runner",
        )
        self._sync_drivers()
        self.pump(2)

    def _bindings(self) -> list[Any]:
        from samdesk_ui.runner_view import RunnerBinding

        out = []
        for hooks in list(getattr(self.board.cables, "hooks", {}).values()):
            owner = getattr(hooks.evaluate, "__self__", None)
            if isinstance(owner, RunnerBinding):
                out.append(owner)
        return out

    def drop(
        self,
        node_name: str,
        *,
        position: Any = "auto",
        settle_frames: int = 3,
    ) -> NodeDriver:
        """Drop a Catalog node onto the board through the engine's real drop path.

        ``position`` defaults to a deterministic grid slot so nodes do not stack
        on top of each other in screenshots; pass ``None`` to keep whatever the
        drop computed from the mouse.
        """
        before = set(self.model.members)
        self.board.on_graph_drop(
            self._node_editor, self._palette_key(node_name), None
        )
        # ``add_member``: the node arrives with the runner's design event.
        try:
            self.wait_until(
                lambda: bool(set(self.model.members) - before),
                timeout=DEFAULT_TIMEOUT_SEC,
                message=f"the runner to add {node_name}",
                screenshot=False,
            )
        except HarnessTimeout:
            pass
        created = set(self.model.members) - before
        if not created:
            raise AssertionError(
                f"Dropping {node_name!r} added no member to the board. "
                "Is the node installed and discoverable via SamDesk.nodes?"
            )
        member_id = created.pop()

        if position == "auto":
            position = self._next_position(len(before))
        if position is not None:
            self._place(member_id, position)

        self._sync_drivers()
        self.pump(settle_frames)
        self.settle()
        return self._drivers[member_id]

    def load_graph(self, path: Path) -> None:
        """Open another graph through the engine's real load path.

        Viewer board: Graph > Open, which starts the graph's runner and views it.
        """
        self.graph_path = Path(path)
        self.board.load_graph(self.graph_path)
        self.wait_until(
            lambda: self.board.viewer.graph == self.graph_path.stem
            and not self.board.viewer.lifecycle_busy,
            timeout=40.0,
            message=f"{self.graph_path.stem} to start and be viewed",
        )
        self.wait_attached()
        self._sync_drivers()
        self.pump(3)

    def view_graph(self, graph: str) -> None:
        """Viewer board: view another graph (sends nothing) and wait for its runner."""
        self.board.view_graph(graph)
        self.wait_attached()

    def _sync_drivers(self) -> None:
        members = getattr(self.model, "members", None) or {}
        self._drivers = {
            member_id: NodeDriver(self, member_id, member.name)
            for member_id, member in members.items()
        }

    def _next_position(self, index: int) -> tuple[float, float]:
        column, row = divmod(index, 3)
        return (40.0 + column * 520.0, 40.0 + row * 250.0)

    def _place(self, member_id: str, position: Iterable[float]) -> None:
        x, y = (float(v) for v in position)
        member = self.model.members.get(member_id)
        if member is None:
            return
        member.position = [x, y]
        viewer = getattr(self.board, "viewer", None)
        if viewer is not None:
            viewer.place(member)
        apply = getattr(self.board, "apply_member_view", None)
        if callable(apply):
            apply(member)
            hooks = getattr(getattr(self.board, "cables", None), "apply_zoom_hooks", None)
            if callable(hooks):
                hooks(getattr(self.board, "zoom", 1.0))
            return
        tag = member.hosted_tag()
        if dpg.does_item_exist(tag):
            dpg.set_item_pos(tag, [x, y])

    def drivers(self) -> list[NodeDriver]:
        return [
            d
            for member_id, d in self._drivers.items()
            if member_id in (self.model.members or {})
        ]

    def driver_for(self, node_name: str) -> NodeDriver:
        for driver in self.drivers():
            if driver.node_name == node_name:
                return driver
        raise AssertionError(f"No {node_name!r} node on the board")

    def clear_board(self) -> None:
        """Tear every FE down without persisting an emptied members map.

        Uses ``GraphModel.close_all`` (destroy + clear, no ``save``) so shutdown
        cannot rewrite the open graph file as ``{"members": {}}``.
        """
        if self.model is None:
            return
        viewer = getattr(self.board, "viewer", None) if self.board is not None else None
        if viewer is not None:
            # Stop viewing: the runner keeps its graph (nothing is sent).
            try:
                viewer.detach()
            except Exception:
                pass
            self._drivers.clear()
            if self._booted:
                self.pump(2)
            return
        self._drivers.clear()

    # --- observation ---

    def install_pump_probe(self) -> PumpProbe:
        """Register a counter on the shared frame pump."""
        return PumpProbe()

    def screenshot(self, name: str = "canvas") -> Path:
        """Write the current frame buffer to a PNG an agent can read back."""
        directory = self.artifacts_dir or Path.cwd()
        directory.mkdir(parents=True, exist_ok=True)
        self._shot_seq += 1
        path = directory / f"{name}-{self._shot_seq:02d}.png"
        self.pump(1)
        dpg.output_frame_buffer(str(path))
        self.pump(2)
        return path
