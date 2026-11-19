"""SamDesk.nodes FE discovery for the graph host."""

from __future__ import annotations

import logging
from typing import Callable, Mapping, Optional

from samdesk_contracts import FeSpec, discover_frontends, load_fe_spec
from samdesk_contracts.chrome import canonical_node_name

logger = logging.getLogger(__name__)

_FRONTENDS: dict[str, FeSpec] = {}
# Front-ends the harness hosts that are not catalog nodes. Discovery does
# not fill this, and all_fe_specs does not list it.
_EXTRAS: dict[str, Callable[..., FeSpec | None]] = {}


def discover_samdesk_frontends() -> None:
    """Refresh the in-memory FE catalog from installed SamDesk.nodes."""
    global _FRONTENDS
    _FRONTENDS = discover_frontends()
    logger.info(
        "Discovered %d SamDesk FE node(s): %s",
        len(_FRONTENDS),
        ", ".join(sorted(_FRONTENDS)) or "(none)",
    )


def all_fe_specs() -> list[FeSpec]:
    return list(_FRONTENDS.values())


def register_extra_frontend(
    name: str, factory: Callable[..., FeSpec | None]
) -> None:
    """Resolve ``name`` from ``factory`` without listing it in the catalog.

    ``factory(parameters)`` returns the spec, the same way an entry point's
    ``get_fe_spec`` does. The operator palette stays the discovered set.
    The cable-mux demo registers here from the test harness and node preview.
    """
    _EXTRAS[canonical_node_name(name)] = factory


def get_fe_spec(
    name: str,
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    """The FE spec for ``name``, rebuilt with a graph's parameters when given.

    The catalog spec is parameterless — it only has to describe a palette entry.
    A graph member instead asks the node to build its spec around the values the
    graph saved, which is why this re-enters the entry point instead of reusing
    the cached spec. Old catalog ids resolve to the camel-case name.

    A harness front-end registered with :func:`register_extra_frontend` resolves
    here too, including across save and load, and is not a catalog entry.
    """
    name = canonical_node_name(name)
    extra = _EXTRAS.get(name)
    if extra is not None:
        return extra(parameters)
    if parameters:
        spec = load_fe_spec(name, parameters)
        if spec is not None:
            return spec
        logger.warning(
            "Node %r could not be rebuilt with graph parameters; "
            "falling back to its catalog spec",
            name,
        )
    return _FRONTENDS.get(name)


PALETTE_PREFIX = "samdesk:"


def palette_key(name: str) -> str:
    return f"{PALETTE_PREFIX}{name}"


def parse_palette_key(key: str) -> str | None:
    if key.startswith(PALETTE_PREFIX):
        return canonical_node_name(key[len(PALETTE_PREFIX) :])
    return None
