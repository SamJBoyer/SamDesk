"""Thin FE/BE launch specs for SamDesk nodes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping

from samdesk_contracts.actions import NodeAction, PinSpec

KIND_MACHINE = "machine"
KIND_CLOUD = "cloud"
NODE_KINDS = (KIND_MACHINE, KIND_CLOUD)


@dataclass(frozen=True)
class FeSpec:
    """Front-end description for SamDesk graph hosting.

    ``build`` fills a host-owned content parent (never creates its own window):

        build(parent, *, tag_prefix, width=…, height=…) -> None

    SamDesk owns the shell (header, close, position, size). The FE only adds
    widgets under ``parent``. Store cleanup on the parent with
    ``dpg.set_item_user_data(parent, cleanup_fn)``.

    ``native_graph`` FEs skip the scrolling content window and build pin
    attributes directly onto the hosted ``dpg.node`` (``parent`` is the node
    tag, same as ``tag_prefix``). Pin-bearing boards (Ticket Dispatcher, Merge
    Resolver, and the other catalog FEs) set this so the body is not inset
    inside a content window.

    ``kind`` is ``machine`` (process on this computer, Supervisor-launched BE)
    or ``cloud`` (process elsewhere; this FE is a client). Catalog groups by it.
    Default ``machine``. Cloud nodes return no ``BeSpec`` and empty ``backends``.

    ``backends`` is the set of Supervisor ``node_endpoint`` names the canvas
    ``XADD``s to ``SUPERVISOR:LAUNCHREQUEST`` when this FE is hosted (drop or graph open).
    Empty means this FE does not start a BE.

    Parameters (see ``samdesk_contracts.parameters``): ``get_fe_spec`` receives
    the values a graph saved for this member and returns a spec that already has
    them folded in — ``build`` closes over them, ``backend_parameters`` carries
    whichever subset the BE needs on ``SUPERVISOR:LAUNCHREQUEST``, and ``parameters``
    declares the names this node recognizes (usually straight from its
    ``parameters.yaml``). ``read_parameters`` reads current values back out of a
    live instance, given the ``tag_prefix`` the host built it with, so the graph
    bar can capture what the operator typed.

    ``actions`` are the node's public calls as data (``samdesk_contracts.actions``):
    exactly the calls its ``API.md`` documents, so a host such as the MCP
    server can list and invoke them. ``summary`` is one plain sentence saying
    what the node does, used when a graph is described in English. ``pins``
    declares the pins ``build`` adds, so a catalog can show them before the
    node is hosted. A node declares all three in one module beside its entry
    point (``actions.py``).
    """

    name: str
    description: str
    icon: str | None
    default_width: int
    default_height: int
    build: Callable[..., None]
    backends: tuple[str, ...] = ()
    parameters: tuple[str, ...] = ()
    backend_parameters: Mapping[str, str] = field(default_factory=dict)
    read_parameters: Callable[[str], Mapping[str, str]] | None = None
    kind: str = KIND_MACHINE
    native_graph: bool = False
    actions: tuple[NodeAction, ...] = ()
    summary: str = ""
    pins: tuple[PinSpec, ...] = ()


@dataclass(frozen=True)
class BeSpec:
    """Back-end launch instruction for Supervisor subprocess management.

    ``secrets`` names the credentials this process may see, usually straight
    from the node's ``secrets.yaml`` (see ``samdesk_contracts.secrets``). The
    Supervisor withholds every other secret from its environment.
    """

    name: str
    argv: list[str]
    cwd: str | None = None
    secrets: tuple[str, ...] = ()
