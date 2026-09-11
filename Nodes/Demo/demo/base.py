"""Shared pin helpers for Aether demo nodes hosted on MegaDesk."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Callable

import dearpygui.dearpygui as dpg
from megadesk_contracts.cables import current_graph, pin_meta, pin_shape, pin_tag


class DemoRuntime:
    """One hosted demo FE. Subclass, then ``draw`` into the native node."""

    key: str = ""

    def __init__(self, tag_prefix: str) -> None:
        self.tag_prefix = tag_prefix

    def widget(self, name: str) -> str:
        return f"{self.tag_prefix}::{name}"

    def pin_id(self, name: str, role: str) -> str:
        return pin_tag(self.tag_prefix, name, role)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return []

    def on_zoom(self, zoom: float) -> None:
        return None

    def evaluate(self, dt: float) -> None:
        return None

    @contextmanager
    def pin(self, parent: str, name: str, role: str, kind: str):
        attr_type = dpg.mvNode_Attr_Output if role == "out" else dpg.mvNode_Attr_Input
        tag = self.pin_id(name, role)
        with dpg.node_attribute(
            parent=parent,
            tag=tag,
            attribute_type=attr_type,
            shape=pin_shape(kind),
            user_data=pin_meta(node=self.key, name=name, role=role, kind=kind),
        ) as attr:
            bus = current_graph()
            if bus is not None:
                dpg.bind_item_theme(attr, bus.pin_theme(kind))
            yield attr

    def static(self, parent: str):
        return dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        )

    def attach(self) -> Callable[[], None]:
        bus = current_graph()
        key = self.tag_prefix
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self.on_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close
