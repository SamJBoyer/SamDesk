"""Base class for a node view bound to a graph runner's published state."""

from __future__ import annotations

from typing import Any, Callable, ClassVar, Mapping, Optional

from samdesk_contracts.runner.model import NodeModel
from samdesk_ui.runner_view import RunnerBinding, current_link


class ModelView:
    """Base of a migrated node's Dear PyGui half: render ``state``, forward input.

    Subclasses set ``model_class``, build widgets in ``build_ui`` (setting
    ``self._root_tag`` first and calling :meth:`attach` last), and override:

    - :meth:`render` ``(state)``: put the model's state on the widgets. Check
      ``dpg.does_item_exist`` (it may run before the widgets exist). Keep what
      was last drawn to skip unchanged work.
    - :meth:`frame` ``(dt)``: view-only motion (a flash decaying) and, where a
      widget can change without a callback, forwarding that edit.
    - :meth:`shutdown`: delete what the view made (themes, handler
      registries), then call ``super().shutdown()``.

    Widget callbacks call :meth:`request` with a public action or a view input
    name. They never change the model's state directly.
    """

    model_class: ClassVar[type[NodeModel]]

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        from samdesk_ui import layout
        self._layout = layout.LayoutScope()
        self.hosted = self._make_binding(parameters)

    def _make_binding(self, parameters: Optional[Mapping[str, str]]) -> RunnerBinding:
        return RunnerBinding(
            self.model_class,
            link=current_link(),
            parameters=parameters,
            render=self.render,
            frame=self.frame,
            **self._hosted_options(),
        )

    @property
    def remote(self) -> bool:
        """True when this view is bound to a graph runner (the canvas is a viewer)."""
        return bool(getattr(self.hosted, "remote", False))

    def _hosted_options(self) -> dict[str, Any]:
        """Additional per-node binding callbacks."""
        return {}

    @property
    def model(self) -> NodeModel:
        return self.hosted.model

    @property
    def _root_tag(self) -> str:
        return self.hosted.tag_prefix

    @_root_tag.setter
    def _root_tag(self, value: str) -> None:
        self.hosted.tag_prefix = value

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    # --- binding ----------------------------------------------------------

    def attach(self) -> Callable[[], None]:
        """Register the hosted model with the canvas; returns the node's close callable.

        An ``address_sink`` model's WORK listener starts through :meth:`listen`.
        """
        closer = self.hosted.attach(
            apply_zoom=self._apply_zoom, zoomable=self.zoomable_items(), listen=False
        )
        self.listen()

        def close() -> None:
            self.shutdown()
            closer()

        return close

    def listen(self) -> None:
        """Start the WORK listener (``address_sink`` models). A view may override."""
        self.hosted.listen()

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _apply_zoom(self, zoom: float) -> None:
        self._layout.apply_zoom(zoom)

    def evaluate(self, dt: float) -> None:
        self.hosted.evaluate(dt)

    def state(self) -> dict[str, Any]:
        return self.hosted.state()

    def request(self, action: str, /, **args: Any) -> Any:
        """An action request: a public action or a view input, by name, with JSON-ready arguments."""
        return self.hosted.call(action, args)

    # --- overrides --------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        """Draw the member's published state."""

    def frame(self, dt: float) -> None:
        """Perform view-only animation or forward a widget edit."""

    def shutdown(self) -> None:
        self.hosted.close()
