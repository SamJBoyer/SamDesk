"""SamDesk Engine: hosts every panel and owns the frame.

One engine per process — Dear PyGui allows one context. The engine owns:

* the DPG context, viewport, menu bar, and five-slot dock (``dock.py``);
* the frame: ``step()`` drains local pub/sub, runs the Dear PyGui callbacks
  queued by the last render, ticks ``frame_pump`` (which also delivers finished
  ``offload`` work), runs each panel's ``on_frame``, follows the X display, then
  renders exactly one frame. Every widget callback and every panel hook runs on
  this one thread (``manual_callback_management``), so nothing races the frame.
  Nothing on this thread may block: slow work goes through
  ``samdesk_contracts.offload``.
  The real frame interval feeds an FPS monitor: the top panel shows it, and
  ``output/perf/fps.log`` records the rate once a second plus a dropped-frame
  alert. Those lines are not written to the session log;
* when ``start_supervisor`` is set: this Engine's log session, the
  Supervisor subsystem (``samdesk_engine.supervisor``, its own threads, never
  the frame thread), and the trace-sync thread that files agent traces from
  Redis under ``output/Traces`` (``trace_sync.py``). ``shutdown()`` stops the
  Supervisor, which stops every back-end it launched, even when earlier
  shutdown steps raise; an ``atexit`` hook does the same if the process exits
  without reaching ``shutdown()``. SIGTERM (``docker compose down``) only
  sets a flag (``request_stop``); the frame loop sees it, leaves, and runs
  ``shutdown()`` on the frame thread;
* the MCP server (``samdesk_engine.mcp``, its own thread and asyncio loop),
  started and stopped with the other services. It reaches Dear PyGui only
  through ``call_on_frame``, which runs a callable at the top of ``step()``;
* panel identity: ids, slots, and the pub/sub bus bound while it runs.

It never imports a panel implementation. Whoever builds the engine hands it
the panels (``canvas/main.py`` for the operator app).
"""

from __future__ import annotations

import atexit
import collections
import logging
import os
import signal
import threading
import time
from typing import TYPE_CHECKING, Callable, Iterable, Optional, Sequence

import dearpygui.dearpygui as dpg
from samdesk_contracts import offload
from samdesk_ui import frame_pump, hit_test
from samdesk_contracts.chrome import GATE, MUTED
from samdesk_ui.panel import (
    BOTTOM,
    CENTER,
    LEFT,
    RIGHT,
    SIDE_SLOTS,
    SLOTS,
    TOP,
    Panel,
    Pointer,
)
from samdesk_contracts.pubsub import LocalPubSub, bind_pubsub, current_pubsub

from samdesk_engine import display, services
from samdesk_engine.dock import (
    COLLAPSED_PANEL_WIDTH,
    ENGINE_MENU_BAR,
    ENGINE_ROW,
    ENGINE_WINDOW,
    PANE_HEADER_HEIGHT,
    PANE_RAIL_THEME,
    PANE_TOGGLE_THEME,
    TOP_BAR_HEIGHT,
    DockLayout,
    dock_layout,
    ensure_rail_themes,
)
from samdesk_engine.fps import FPS_TAG, FpsMonitor, target_hz
from samdesk_engine.trace_sync import TraceSync

if TYPE_CHECKING:
    from samdesk_engine.mcp import McpService
    from samdesk_engine.supervisor import Supervisor

log = logging.getLogger("samdesk.engine")

VIEW_MENU = "View"
FRAME_PACE_ENV = "SAMDESK_FRAME_PACE_MS"
MAX_FRAME_DT = 0.05
DEFAULT_SIDE_WIDTH = 200
_DISPLAY_POLL_S = 0.5
FRAME_CALL_TIMEOUT = 10.0


class EngineStopped(RuntimeError):
    """``call_on_frame`` was used after ``stop_services()``."""


class _FrameCall:
    """One callable waiting for the frame thread, and where its outcome goes."""

    __slots__ = ("fn", "args", "done", "result", "error", "abandoned")

    def __init__(self, fn: Callable, args: tuple) -> None:
        self.fn = fn
        self.args = args
        self.done = threading.Event()
        self.result: object = None
        self.error: Optional[BaseException] = None
        # Set when the caller gave up waiting; the frame thread then skips it.
        self.abandoned = False


class Engine:
    """Host for up to five panels, one per slot.

    ``boot()`` builds everything and shows the viewport. ``step()`` is one
    frame; tests call it directly. ``run()`` boots, steps until the viewport
    closes, sleeps the unused part of the frame pace, and shuts down.
    """

    def __init__(
        self,
        panels: Iterable[Panel],
        *,
        title: str = "SAMDESK",
        width: int = 1280,
        height: int = 800,
        viewport_pos: Optional[tuple[int, int]] = None,
        fill_display: Optional[bool] = None,
        menus: Sequence[str] = (VIEW_MENU,),
        setup_theme: Optional[Callable[[], None]] = None,
        start_supervisor: bool = False,
        frame_pace_ms: Optional[int] = None,
        start_mcp: Optional[bool] = None,
        mcp_port: Optional[int] = None,
    ) -> None:
        """``menus`` fixes the menu bar's left-to-right order; ``View`` is
        always present and lists the collapsible panels. ``fill_display=None``
        fills the X display when there is one and no ``viewport_pos`` is pinned.
        ``frame_pace_ms=None`` reads ``SAMDESK_FRAME_PACE_MS``.
        ``start_mcp=None`` starts the MCP server whenever ``start_supervisor``
        is set (the operator app); ``SAMDESK_MCP=0`` turns it off either way.
        ``mcp_port=None`` reads ``SAMDESK_MCP_PORT`` (default 8765); 0 asks the
        OS for a free port (tests).
        """
        self.title = title
        self.width = int(width)
        self.height = int(height)
        self.viewport_pos = viewport_pos
        self.fill_display = fill_display
        self.display_size: Optional[tuple[int, int]] = None
        self.start_supervisor = bool(start_supervisor)
        self.start_mcp = self.start_supervisor if start_mcp is None else bool(start_mcp)
        self.mcp_port = mcp_port
        self.mcp: Optional["McpService"] = None
        self.pubsub = LocalPubSub()
        self.frames = 0

        self._panels: dict[str, Panel] = {}
        self._slots: dict[str, Panel] = {}
        for panel in panels:
            self._add(panel)
        self._expanded = {
            pid: True for pid, panel in self._panels.items() if panel.collapsible
        }
        self._menu_labels = list(dict.fromkeys([*menus, VIEW_MENU]))
        self._menus: dict[str, str] = {}
        self._setup_theme = setup_theme
        self._pace_ms = frame_pace_ms
        self._fps = FpsMonitor(target_hz=target_hz(self._pace_seconds()))
        self._pointer: Optional[Pointer] = None
        self._sizes: dict[str, tuple[int, int]] = {}
        self._context = False
        self._booted = False
        self._services_started = False
        self.trace_sync: Optional[TraceSync] = None
        self.supervisor: Optional["Supervisor"] = None
        # Guards ``supervisor`` and ``_closing`` between ``ensure_supervisor``
        # (an offload worker) and ``stop_services`` (the frame thread / atexit).
        self._services_lock = threading.Lock()
        # Set by ``stop_services``, cleared by ``start_services``. A start
        # that finishes after it stops the Supervisor again.
        self._closing = False
        self._services_gen = 0
        self._atexit_registered = False
        self._session_logs: list = []
        self._last_tick = 0.0
        self._display_check_at = 0.0
        self._display_reading = False
        self._frame_errors: set[tuple[str, type]] = set()
        # Set by ``request_stop`` (a signal handler, any thread) and ``stop``.
        self._stop_requested = threading.Event()
        self._signals_installed = False
        self._previous_sigterm = None
        # ``call_on_frame``: work other threads hand to the frame thread.
        self._frame_thread: Optional[int] = None
        self._frame_calls: collections.deque[_FrameCall] = collections.deque()
        self._frame_calls_lock = threading.Lock()
        self._frame_calls_closed = False

    def _add(self, panel: Panel) -> None:
        pid = str(panel.panel_id or "")
        if not pid:
            raise ValueError(f"{type(panel).__name__} has no panel_id")
        if pid in self._panels:
            raise ValueError(f"two panels share the id {pid!r}")
        if panel.slot not in SLOTS:
            raise ValueError(f"panel {pid!r}: unknown slot {panel.slot!r}")
        if panel.slot in self._slots:
            other = self._slots[panel.slot].panel_id
            raise ValueError(f"panels {other!r} and {pid!r} both want the {panel.slot} slot")
        if not panel.tag:
            raise ValueError(f"panel {pid!r} has no tag")
        if panel.collapsible and panel.slot not in SIDE_SLOTS:
            raise ValueError(f"panel {pid!r}: only side slots collapse")
        self._panels[pid] = panel
        self._slots[panel.slot] = panel

    # --- identity ---

    def panel(self, panel_id: str) -> Optional[Panel]:
        return self._panels.get(panel_id)

    def panels(self) -> list[Panel]:
        return list(self._panels.values())

    def slot(self, slot: str) -> Optional[Panel]:
        return self._slots.get(slot)

    # --- what panels call (PanelHost) ---

    def menu(self, label: str) -> str:
        """Tag of the top-level menu ``label``, appended to the bar if new."""
        tag = self._menus.get(label)
        if tag is not None and dpg.does_item_exist(tag):
            return tag
        tag = f"{ENGINE_MENU_BAR}::{label.lower()}"
        dpg.add_menu(label=label, tag=tag, parent=ENGINE_MENU_BAR)
        self._menus[label] = tag
        return tag

    def expanded(self, panel_id: str) -> bool:
        return self._expanded.get(panel_id, True)

    def set_expanded(self, panel_id: str, expanded: bool) -> None:
        if panel_id not in self._expanded:
            return
        self._expanded[panel_id] = bool(expanded)
        self.relayout()

    def toggle(self, panel_id: str) -> None:
        self.set_expanded(panel_id, not self.expanded(panel_id))

    @property
    def fps(self) -> int:
        """Frames in the last full second. 0 until that second completes."""
        return self._fps.fps

    @property
    def fps_alert(self) -> bool:
        """True after a dropped frame, until a later second completes cleanly."""
        return self._fps.alert

    def pointer(self) -> Pointer:
        """Last viewport pointer the engine saw."""
        if self._pointer is not None:
            return self._pointer
        return self._read_pointer(None) or (0.0, 0.0)

    def pointer_elsewhere(self, panel_id: str, pointer: Pointer) -> bool:
        """True when ``pointer`` is over any other panel or a surface it owns."""
        for other in self._panels.values():
            if other.panel_id == panel_id:
                continue
            if hit_test.pointer_over(other.tag, pointer):
                return True
            try:
                if other.blocks_pointer(pointer):
                    return True
            except Exception:
                log.exception("panel %s blocks_pointer failed", other.panel_id)
        return False

    def stop(self) -> None:
        """End the frame loop (the Quit menu). Frame thread only."""
        self._stop_requested.set()
        dpg.stop_dearpygui()

    def request_stop(self) -> None:
        """Ask the frame loop to end at the top of the next ``step()``.

        Safe from any thread and from a signal handler: it only sets a flag,
        never calls Dear PyGui. ``run()`` then leaves its loop and
        ``shutdown()`` stops the panels, the Supervisor, and the back-ends.
        """
        self._stop_requested.set()

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested.is_set()

    def install_signal_handlers(self) -> bool:
        """SIGTERM (``docker stop``, ``docker compose down``) becomes
        ``request_stop()``, so the Engine shuts down in order instead of dying
        mid-frame. Main thread only; returns False elsewhere. Idempotent.

        A repeat SIGTERM while shutting down is ignored; the container's grace
        period (``stop_grace_period``) is the backstop.
        """
        if self._signals_installed:
            return True
        if threading.current_thread() is not threading.main_thread():
            return False
        sig = getattr(signal, "SIGTERM", None)
        if sig is None:
            return False

        def on_signal(signum, _frame) -> None:
            first = not self._stop_requested.is_set()
            self.request_stop()
            if first:
                # A plain write from a signal handler: logging takes locks the
                # interrupted frame may hold.
                try:
                    os.write(2, f"SamDesk: signal {signum}; shutting down\n".encode())
                except OSError:
                    pass

        self._previous_sigterm = signal.signal(sig, on_signal)
        self._signals_installed = True
        return True

    def _restore_signal_handlers(self) -> None:
        """Put back what ``install_signal_handlers`` replaced (end of
        ``shutdown``), so a later SIGTERM does not land on a dead Engine."""
        if not self._signals_installed:
            return
        if threading.current_thread() is not threading.main_thread():
            return
        try:
            signal.signal(signal.SIGTERM, self._previous_sigterm or signal.SIG_DFL)
        except (ValueError, OSError):
            return
        self._signals_installed = False
        self._previous_sigterm = None

    # --- lifecycle ---

    @property
    def booted(self) -> bool:
        return self._booted

    def start_services(self) -> None:
        """When ``start_supervisor`` is set: begin this Engine's log session
        (``canvas.md``, ``supervisor.md``), start the Supervisor, and start
        trace sync. When ``start_mcp`` is set: start the MCP server
        (``mcp.md``). ``boot()`` calls this; call it earlier so graph-load
        errors land in the session log. Quick (nothing waits on a child).
        Runs once."""
        if self._services_started or not (self.start_supervisor or self.start_mcp):
            return
        self._services_started = True
        with self._services_lock:
            self._closing = False
        with self._frame_calls_lock:
            self._frame_calls_closed = False
        self._register_atexit()
        if self.start_supervisor:
            self._session_logs = services.begin_session()
            supervisor = services.start_supervisor()
            with self._services_lock:
                self.supervisor = supervisor
            self.trace_sync = TraceSync()
            self.trace_sync.start()
        if self.start_mcp:
            # Last: its audit log lives in the session the lines above began.
            self.mcp = services.start_mcp(self, self.mcp_port)

    def _register_atexit(self) -> None:
        """Backstop: stop the Supervisor (and its back-ends) at interpreter exit
        if ``shutdown()`` never ran. ``stop_services`` unregisters it."""
        if not self._atexit_registered:
            atexit.register(self._stop_services_at_exit)
            self._atexit_registered = True

    def _unregister_atexit(self) -> None:
        if self._atexit_registered:
            atexit.unregister(self._stop_services_at_exit)
            self._atexit_registered = False

    def _stop_services_at_exit(self) -> None:
        try:
            self.stop_services()
        except Exception:
            log.exception("stop_services at exit failed")

    def ensure_supervisor(self) -> bool:
        """Start the Supervisor if it is not running (the panel's start button).

        Returns True when this Engine's Supervisor runs. Blocks briefly on
        Redis, so call it off the frame thread. False when services are off,
        Redis is down, or another live Engine holds the lock.
        """
        if not self.start_supervisor:
            return False
        with self._services_lock:
            if self._closing:
                return False
            if self.supervisor is None:
                from samdesk_engine.supervisor import Supervisor

                self.supervisor = Supervisor()
            supervisor = self.supervisor
            generation = self._services_gen
        ok = supervisor.start()
        with self._services_lock:
            late = self._closing or self._services_gen != generation
        if late:
            # ``stop_services`` ran while this start was in flight: do not
            # leave a Supervisor (and its lock) running after shutdown.
            log.info("Supervisor start finished after shutdown began; stopping it")
            supervisor.stop()
            return False
        return ok

    def stop_services(self) -> None:
        """Stop the Supervisor (and with it every back-end), trace sync, and the
        session log handlers. ``shutdown()`` calls this; so does the ``atexit``
        backstop. Idempotent. A ``ensure_supervisor`` still in flight sees the
        closing flag and stops what it started."""
        with self._services_lock:
            self._closing = True
            self._services_gen += 1
            supervisor = self.supervisor
        self._unregister_atexit()
        # First: an MCP client must not start new work while the rest stops,
        # and every caller still waiting on the frame thread is released.
        self._close_frame_calls()
        mcp, self.mcp = self.mcp, None
        if mcp is not None:
            try:
                mcp.stop()
            except Exception:
                log.exception("MCP server stop failed")
        if supervisor is not None:
            try:
                supervisor.stop()
            except Exception:
                log.exception("Supervisor stop failed")
        if self.trace_sync is not None:
            self.trace_sync.stop()
        if self._session_logs:
            services.end_session(self._session_logs)
            self._session_logs = []
        self._services_started = False

    # --- frame thread hand-off ---

    def on_frame_thread(self) -> bool:
        """True when the caller is the thread that runs ``step()``."""
        return self._frame_thread == threading.get_ident()

    def call_on_frame(self, fn: Callable, *args, timeout: float = FRAME_CALL_TIMEOUT):
        """Run ``fn(*args)`` on the frame thread and return its result.

        Callable from any thread: ``fn`` runs at the top of the next
        ``step()``, and its return value comes back here; an exception it
        raises is re-raised in the caller. ``TimeoutError`` when the frame loop
        does not run it within ``timeout`` seconds (it is then skipped, not run
        late). Called from the frame thread itself, ``fn`` runs inline. After
        ``stop_services()`` it raises ``EngineStopped`` at once.

        This is the only way a thread other than the frame thread may touch
        Dear PyGui, the graph model, or the board.
        """
        with self._frame_calls_lock:
            if self._frame_calls_closed:
                raise EngineStopped("the Engine's services are stopped")
            if self.on_frame_thread():
                call = None
            else:
                call = _FrameCall(fn, args)
                self._frame_calls.append(call)
        if call is None:
            return fn(*args)
        if not call.done.wait(max(0.0, float(timeout))):
            with self._frame_calls_lock:
                # Still queued: it never ran, so drop it. Otherwise the frame
                # thread has it in hand; wait that one call out.
                if call in self._frame_calls:
                    call.abandoned = True
                    self._frame_calls.remove(call)
                    raise TimeoutError(
                        f"the frame loop did not run the call within {float(timeout):.1f}s"
                    )
            call.done.wait()
        if call.error is not None:
            raise call.error
        return call.result

    def _run_frame_calls(self) -> int:
        """Run what other threads queued with ``call_on_frame``. Frame thread only."""
        ran = 0
        while True:
            with self._frame_calls_lock:
                if not self._frame_calls:
                    return ran
                call = self._frame_calls.popleft()
            if call.abandoned:
                continue
            try:
                call.result = call.fn(*call.args)
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                call.error = exc
            finally:
                call.done.set()
            ran += 1

    def _close_frame_calls(self) -> None:
        """Refuse new ``call_on_frame`` work and release every waiting caller."""
        with self._frame_calls_lock:
            self._frame_calls_closed = True
            pending = list(self._frame_calls)
            self._frame_calls.clear()
        for call in pending:
            call.error = EngineStopped("the Engine's services are stopped")
            call.done.set()

    def boot(self) -> "Engine":
        """Start services, build the dock and every panel, show the viewport."""
        if self._booted:
            return self
        self._frame_thread = threading.get_ident()
        with self._frame_calls_lock:
            self._frame_calls_closed = False
        self.start_services()
        if self.fill_display is None:
            self.fill_display = display.should_fill_display() and self.viewport_pos is None

        self.pubsub.reset()
        bind_pubsub(self.pubsub)
        if self.mcp is not None:
            # After the reset above, which drops every earlier subscription.
            self.mcp.attach_bus(self.pubsub)
        frame_pump.reset()
        frame_pump.claim()
        self._menus = {}
        self._sizes = {}
        dpg.create_context()
        self._context = True
        try:
            # Callbacks queue up during render and run at the top of the next
            # step(), on the frame thread. Without this DPG runs them on its own
            # thread, concurrently with on_frame and the cable painter.
            dpg.configure_app(
                anti_aliased_lines=True,
                anti_aliased_fill=True,
                manual_callback_management=True,
            )
            if self._setup_theme is not None:
                self._setup_theme()
            ensure_rail_themes()
            with dpg.handler_registry():
                dpg.add_key_press_handler(callback=self._on_key)
                dpg.add_mouse_move_handler(callback=self._on_pointer_move)
                dpg.add_mouse_wheel_handler(callback=self._on_wheel)
            for panel in self._panels.values():
                panel.attach(self)
            self._build_window()
            self._build_menus()
            self._show_viewport()
            dpg.set_primary_window(ENGINE_WINDOW, True)
            self._booted = True
            for panel in self._panels.values():
                panel.build(panel.body_tag)
            self._mount_fps()
            self.relayout()
            dpg.set_viewport_resize_callback(lambda *_args: self.relayout())
            for panel in self._panels.values():
                panel.ready()
        except Exception:
            self.shutdown()
            raise
        self._fps.reset()
        self._last_tick = time.perf_counter()
        return self

    def is_running(self) -> bool:
        return self._booted and dpg.is_dearpygui_running()

    def step(self) -> bool:
        """Run one frame. Returns False once the viewport has closed."""
        if not self._booted:
            raise RuntimeError("Engine.boot() must run before step()")
        if self._stop_requested.is_set() or not dpg.is_dearpygui_running():
            return False
        self._frame_thread = threading.get_ident()
        now = time.perf_counter()
        # Panels see a clamped dt so a hitch does not jump the graph. The FPS
        # monitor sees the real interval, so the same hitch is a dropped frame.
        elapsed = max(now - self._last_tick, 0.0)
        dt = min(elapsed, MAX_FRAME_DT)
        self._last_tick = now
        self._fps.sample(elapsed)
        self._paint_fps()
        self._run_frame_calls()
        self.pubsub.drain()
        self.run_callbacks()
        frame_pump.tick()
        for panel in list(self._panels.values()):
            try:
                panel.on_frame(dt)
            except Exception as exc:
                # One panel's bug must not end the loop. Log the first time
                # per panel and exception type; a repeat every frame is noise.
                key = (panel.panel_id, type(exc))
                if key not in self._frame_errors:
                    self._frame_errors.add(key)
                    log.exception("panel %s on_frame failed", panel.panel_id)
        self._follow_display()
        self._clamp_scroll()
        dpg.render_dearpygui_frame()
        self.frames += 1
        return True

    def run_callbacks(self) -> int:
        """Run the widget and handler callbacks queued since the last call.

        ``step()`` calls this once per frame. Returns how many ran.
        """
        jobs = dpg.get_callback_queue()
        if not jobs:
            return 0
        try:
            dpg.run_callbacks(jobs)
        except Exception:
            log.exception("a Dear PyGui callback failed")
        return len(jobs)

    def run(self) -> None:
        """Boot, step until the viewport closes, then shut down.

        ``SAMDESK_FRAME_PACE_MS`` is the time from one frame start to the next.
        Sleep only the part of that budget this frame has not already spent.
        SIGTERM ends the loop the same way closing the viewport does
        (``install_signal_handlers``).
        """
        self.install_signal_handlers()
        if self._stop_requested.is_set():
            # SIGTERM arrived before the first frame (during graph load).
            try:
                self.shutdown()
            finally:
                self._stop_requested.clear()
                self._restore_signal_handlers()
            return
        try:
            self.boot()
            pace = self._pace_seconds()
            while self.step():
                if pace:
                    remaining = pace - (time.perf_counter() - self._last_tick)
                    if remaining > 0:
                        time.sleep(remaining)
        finally:
            try:
                self.shutdown()
            finally:
                self._restore_signal_handlers()

    def shutdown(self) -> None:
        """Shut panels down in reverse order, release the context, then stop
        services (the Supervisor and its back-ends last, after the panels have
        sent their final requests)."""
        if not self._context:
            self.stop_services()
            return
        try:
            for panel in reversed(list(self._panels.values())):
                try:
                    panel.shutdown()
                except Exception:
                    log.exception("panel %s shutdown failed", panel.panel_id)
                self.pubsub.unsubscribe_owner(panel.panel_id)
        finally:
            try:
                if current_pubsub() is self.pubsub:
                    bind_pubsub(None)
                self.pubsub.reset()
                frame_pump.reset()
                try:
                    dpg.destroy_context()
                except Exception:
                    log.exception("destroy_context failed")
                self._context = False
                self._booted = False
                self._menus = {}
                self._sizes = {}
                self._pointer = None
            finally:
                # Last, and whatever raised above: the back-ends must not
                # outlive the Engine.
                self.stop_services()
                self._stop_requested.clear()

    # --- dock ---

    def relayout(self) -> None:
        """Size the dock to the viewport; tell each panel whose slot changed."""
        if not self._booted:
            return
        vp_w = int(dpg.get_viewport_client_width() or self.width)
        vp_h = int(dpg.get_viewport_client_height() or self.height)
        if dpg.does_item_exist(ENGINE_WINDOW):
            dpg.set_item_width(ENGINE_WINDOW, vp_w)
            dpg.set_item_height(ENGINE_WINDOW, vp_h)
        layout = self._layout(vp_w, vp_h)
        for panel in self._panels.values():
            size = self._place(panel, layout)
            if self._sizes.get(panel.panel_id) == size:
                continue
            self._sizes[panel.panel_id] = size
            panel.on_resize(*size)
        self._place_fps()

    def _mount_fps(self) -> None:
        """Readout on the right of the top panel. No top panel, no readout."""
        top = self._slots.get(TOP)
        if top is None or not dpg.does_item_exist(top.tag):
            return
        if dpg.does_item_exist(FPS_TAG):
            return
        dpg.add_text("0 fps", tag=FPS_TAG, parent=top.tag, color=MUTED, pos=(0, 0))
        with dpg.tooltip(FPS_TAG):
            dpg.add_text("frames in the last second")
        self._place_fps()

    def _paint_fps(self) -> None:
        if not dpg.does_item_exist(FPS_TAG):
            return
        dpg.set_value(FPS_TAG, f"{self._fps.fps} fps")
        dpg.configure_item(FPS_TAG, color=GATE if self._fps.alert else MUTED)
        self._place_fps()

    def _place_fps(self) -> None:
        top = self._slots.get(TOP)
        if top is None or not dpg.does_item_exist(FPS_TAG):
            return
        width = self._fps_anchor_width(top.tag)
        if width <= 0:
            return
        label = str(dpg.get_value(FPS_TAG) or "")
        text_w = 9 * len(label) + 8
        try:
            measured = dpg.get_item_rect_size(FPS_TAG)
            if measured and measured[0] > 1:
                text_w = max(text_w, int(measured[0]))
        except Exception:
            pass
        dpg.set_item_pos(FPS_TAG, [max(0, width - text_w - 12), 0])

    def _fps_anchor_width(self, top_tag: str) -> int:
        try:
            size = dpg.get_item_rect_size(top_tag)
        except Exception:
            size = None
        width = int(size[0]) if size else 0
        if width > 0:
            return width
        client = int(dpg.get_viewport_client_width() or 0)
        if client > 0:
            return max(client - 24, 0)
        return max(int(self.width) - 24, 0)

    def _side_width(self, panel: Optional[Panel]) -> Optional[int]:
        if panel is None:
            return None
        if panel.collapsible and not self.expanded(panel.panel_id):
            return COLLAPSED_PANEL_WIDTH
        return int(panel.size or DEFAULT_SIDE_WIDTH)

    def _layout(self, width: int, height: int) -> DockLayout:
        return dock_layout(
            width,
            height,
            left=self._side_width(self._slots.get(LEFT)),
            right=self._side_width(self._slots.get(RIGHT)),
        )

    def _top_height(self, panel: Panel) -> int:
        return int(panel.size or TOP_BAR_HEIGHT)

    def _place(self, panel: Panel, layout: DockLayout) -> tuple[int, int]:
        if panel.slot in SIDE_SLOTS:
            width = layout.left if panel.slot == LEFT else layout.right
            if dpg.does_item_exist(panel.tag):
                dpg.configure_item(panel.tag, width=width, height=layout.row, show=True)
            if panel.collapsible:
                self._place_rail(panel)
            return width, layout.row
        if panel.slot == CENTER:
            if dpg.does_item_exist(panel.tag):
                dpg.configure_item(panel.tag, width=layout.center, height=layout.row)
            return layout.center, layout.row
        if panel.slot == TOP:
            return layout.width, self._top_height(panel)
        return layout.width, display.BOTTOM_CHROME

    def _place_rail(self, panel: Panel) -> None:
        expanded = self.expanded(panel.panel_id)
        if dpg.does_item_exist(panel.body_tag):
            dpg.configure_item(panel.body_tag, show=expanded)
        if dpg.does_item_exist(panel.toggle_tag):
            dpg.configure_item(
                panel.toggle_tag,
                label=panel.title,
                show=True,
                width=-1,
                height=PANE_HEADER_HEIGHT if expanded else -1,
            )

    def _build_window(self) -> None:
        layout = self._layout(self.width, self.height)
        with dpg.window(
            label="SAMDESK",
            tag=ENGINE_WINDOW,
            no_title_bar=True,
            no_move=True,
            no_resize=True,
            no_bring_to_front_on_focus=True,
            no_scrollbar=True,
            no_scroll_with_mouse=True,
            pos=(0, 0),
            width=self.width,
            height=self.height,
        ):
            dpg.add_menu_bar(tag=ENGINE_MENU_BAR)
            top = self._slots.get(TOP)
            if top is not None:
                dpg.add_child_window(
                    tag=top.tag,
                    height=self._top_height(top),
                    border=False,
                    no_scrollbar=True,
                )
            dpg.add_separator()
            with dpg.group(horizontal=True, tag=ENGINE_ROW):
                for slot in (LEFT, CENTER, RIGHT):
                    panel = self._slots.get(slot)
                    if panel is None:
                        continue
                    if slot == CENTER:
                        dpg.add_child_window(
                            tag=panel.tag,
                            width=layout.center,
                            border=False,
                            no_scrollbar=True,
                            no_scroll_with_mouse=True,
                        )
                    else:
                        self._add_rail(panel, layout.left if slot == LEFT else layout.right)
            dpg.add_separator()
            bottom = self._slots.get(BOTTOM)
            if bottom is not None:
                dpg.add_group(horizontal=True, tag=bottom.tag)

    def _add_rail(self, panel: Panel, width: int) -> None:
        with dpg.child_window(tag=panel.tag, width=width, border=False, no_scrollbar=True):
            if panel.collapsible:
                dpg.add_button(
                    tag=panel.toggle_tag,
                    label=panel.title,
                    width=-1,
                    height=PANE_HEADER_HEIGHT,
                    callback=self._toggler(panel.panel_id),
                )
                dpg.add_child_window(
                    tag=panel.body_tag,
                    width=-1,
                    height=-1,
                    border=False,
                    no_scrollbar=False,
                )
        dpg.bind_item_theme(panel.tag, PANE_RAIL_THEME)
        if panel.collapsible:
            dpg.bind_item_theme(panel.toggle_tag, PANE_TOGGLE_THEME)

    def _toggler(self, panel_id: str) -> Callable[[], None]:
        return lambda: self.toggle(panel_id)

    def _build_menus(self) -> None:
        for label in self._menu_labels:
            self.menu(label)
        view = self.menu(VIEW_MENU)
        for panel in self._panels.values():
            if panel.collapsible:
                dpg.add_menu_item(
                    label=(panel.title or panel.panel_id).capitalize(),
                    parent=view,
                    callback=self._toggler(panel.panel_id),
                )
        for panel in self._panels.values():
            panel.build_menus()
        first = self.menu(self._menu_labels[0])
        dpg.add_separator(parent=first)
        dpg.add_menu_item(label="Quit", parent=first, callback=lambda: self.stop())

    def _show_viewport(self) -> None:
        kwargs: dict[str, object] = {}
        if self.viewport_pos is not None:
            kwargs = {"x_pos": int(self.viewport_pos[0]), "y_pos": int(self.viewport_pos[1])}
        elif self.fill_display:
            kwargs = {"x_pos": 0, "y_pos": 0}
        dpg.create_viewport(
            title=self.title,
            width=self.width,
            height=self.height,
            decorated=not self.fill_display and display.viewport_decorated(),
            **kwargs,
        )
        dpg.setup_dearpygui()
        dpg.show_viewport()
        if self.fill_display:
            dpg.set_viewport_pos([0, 0])
            self.display_size = (self.width, self.height)

    # --- per frame ---

    def _follow_display(self) -> None:
        """When filling Xvfb, follow RandR (Selkies resize).

        ``xdpyinfo`` is a subprocess, so it runs on an offload worker and the
        resize is applied here on a later frame.
        """
        if not self.fill_display or self._display_reading:
            return
        now = time.perf_counter()
        if now - self._display_check_at < _DISPLAY_POLL_S:
            return
        self._display_check_at = now
        self._display_reading = True

        def done(size: Optional[tuple[int, int]]) -> None:
            self._display_reading = False
            if self._booted:
                self._apply_display_size(size)

        def failed(_exc: BaseException) -> None:
            self._display_reading = False

        offload.submit(
            display.read_display_size, on_done=done, on_error=failed, name="xdpyinfo"
        )

    def _apply_display_size(self, size: Optional[tuple[int, int]]) -> None:
        if not size or size == self.display_size:
            return
        self.display_size = size
        dpg.set_viewport_width(size[0])
        dpg.set_viewport_height(size[1])
        dpg.set_viewport_pos([0, 0])
        self.relayout()

    def _clamp_scroll(self) -> None:
        if not dpg.does_item_exist(ENGINE_WINDOW):
            return
        try:
            if dpg.get_y_scroll(ENGINE_WINDOW) != 0:
                dpg.set_y_scroll(ENGINE_WINDOW, 0)
            if dpg.get_x_scroll(ENGINE_WINDOW) != 0:
                dpg.set_x_scroll(ENGINE_WINDOW, 0)
        except Exception:
            pass

    def _pace_seconds(self) -> float:
        """Xvfb has no vsync; the container paces frames so software GL idles."""
        ms = self._pace_ms
        if ms is None:
            try:
                ms = int((os.environ.get(FRAME_PACE_ENV) or "0").strip() or "0")
            except ValueError:
                ms = 0
        return max(int(ms), 0) / 1000.0

    # --- input fan-out ---

    def _read_pointer(self, app_data) -> Optional[Pointer]:
        try:
            mouse = dpg.get_mouse_pos(local=False)
            if mouse is not None and len(mouse) >= 2:
                return float(mouse[0]), float(mouse[1])
        except Exception:
            pass
        if app_data is None:
            return None
        try:
            return float(app_data[0]), float(app_data[1])
        except (TypeError, ValueError, IndexError):
            return None

    def _on_pointer_move(self, sender, app_data, user_data=None) -> None:
        pointer = self._read_pointer(app_data)
        if pointer is None:
            return
        self._pointer = pointer
        for panel in list(self._panels.values()):
            try:
                panel.on_pointer_move(pointer)
            except Exception:
                log.exception("panel %s pointer handler failed", panel.panel_id)

    def _on_key(self, sender, app_data, user_data=None) -> None:
        for panel in list(self._panels.values()):
            try:
                panel.on_key(app_data)
            except Exception:
                log.exception("panel %s key handler failed", panel.panel_id)

    def _on_wheel(self, sender, app_data, user_data=None) -> None:
        try:
            delta = float(app_data or 0)
        except (TypeError, ValueError):
            return
        for panel in list(self._panels.values()):
            try:
                panel.on_wheel(delta)
            except Exception:
                log.exception("panel %s wheel handler failed", panel.panel_id)
