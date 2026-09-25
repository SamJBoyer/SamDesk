"""Panels: the units of UI the MegaDesk Engine hosts in its five dock slots.

The engine owns the viewport, the menu bar, the slot containers, and the frame
loop. A panel fills the container it is handed. It does not size its slot,
render frames, or register per-frame work with ``frame_pump`` — ``on_frame``
is its tick. Panels reach each other by publishing on
``megadesk_contracts.pubsub``. ``host.panel(panel_id)`` is for the rare call that
needs a synchronous answer.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Protocol, runtime_checkable

from megadesk_contracts import pubsub

TOP = "top"
LEFT = "left"
CENTER = "center"
RIGHT = "right"
BOTTOM = "bottom"
SLOTS = (TOP, LEFT, CENTER, RIGHT, BOTTOM)
SIDE_SLOTS = (LEFT, RIGHT)

Pointer = tuple[float, float]


@runtime_checkable
class PanelHost(Protocol):
    """What the engine offers the panels it hosts."""

    def panel(self, panel_id: str) -> Optional["Panel"]: ...

    def menu(self, label: str) -> str: ...

    def expanded(self, panel_id: str) -> bool: ...

    def toggle(self, panel_id: str) -> None: ...

    def pointer_elsewhere(self, panel_id: str, pointer: Pointer) -> bool: ...

    def stop(self) -> None: ...


class Panel:
    """Base class for an engine-hosted panel. Every hook is a no-op here.

    Class attributes describe the panel to the engine:

    * ``panel_id`` — identity. Unique per engine; owner of the panel's
      subscriptions, which the engine drops at shutdown.
    * ``slot`` — one of ``SLOTS``. Each slot holds at most one panel.
    * ``tag`` — Dear PyGui tag of the slot container the engine creates.
    * ``size`` — width for a side slot, height for the top slot.
    * ``collapsible`` / ``title`` — side slots only: a header button labelled
      ``title`` collapses the panel to a rail.
    """

    panel_id: str = ""
    slot: str = CENTER
    tag: str = ""
    title: str = ""
    size: int = 0
    collapsible: bool = False

    def __init__(self) -> None:
        self.host: Optional[PanelHost] = None

    @property
    def body_tag(self) -> str:
        """The container ``build`` fills: the rail body when collapsible."""
        return f"{self.tag}::body" if self.collapsible else self.tag

    @property
    def toggle_tag(self) -> str:
        return f"{self.tag}::toggle"

    def attach(self, host: PanelHost) -> None:
        self.host = host

    # --- lifecycle, in the order the engine calls it ---

    def build_menus(self) -> None:
        """Add items to ``self.host.menu(label)``. Runs inside the menu bar."""

    def build(self, parent: str) -> None:
        """Fill ``parent`` (``body_tag``). No frame has rendered and the dock
        has not been sized to the viewport yet."""

    def ready(self) -> None:
        """Every panel is built and the dock is laid out once."""

    def on_frame(self, dt: float) -> None:
        """Once per frame on the UI thread, before the frame renders."""

    def on_resize(self, width: int, height: int) -> None:
        """The slot container was resized to ``width`` × ``height``."""

    def shutdown(self) -> None:
        """Release what ``build`` acquired. The DPG context still exists."""

    # --- input the engine fans out to every panel ---

    def on_key(self, key: Any) -> None:
        pass

    def on_wheel(self, delta: float) -> None:
        pass

    def on_pointer_move(self, pointer: Pointer) -> None:
        pass

    def blocks_pointer(self, pointer: Pointer) -> bool:
        """True when a surface this panel owns sits under ``pointer`` outside
        its slot — a combo list hanging over the canvas, for example."""
        return False

    # --- pub/sub under this panel's identity ---

    def publish(self, channel: str, fields: Mapping[str, Any]) -> int:
        return pubsub.publish(channel, fields)

    def subscribe(
        self, channel: str, handler: pubsub.Handler
    ) -> Optional[pubsub.Subscription]:
        return pubsub.subscribe(channel, handler, owner=self.panel_id)
