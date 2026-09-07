"""Canonical Redis payload shapes for MegaDesk nodes.

One definition per stream, imported by both halves of every node that touches it.
Nothing here is a copy of anything: a node that ships its own ``redis_packets``
is a node with a second opinion about the wire, and there is no way to tell which
opinion is current until something silently stops matching.

Submodules are exported rather than flattened, because several of them
legitimately define the same names (``DEFAULT_MODEL``, ``parse_*``)::

    from megadesk_contracts import wire

    wire.cloud.cloudorder_fields(...)
    wire.factory.normalize_status(...)

``wire.factory`` holds the run statuses CloudFactory reports.
"""

from megadesk_contracts.wire import (
    cloud,
    factory,
    signal,
)
from megadesk_contracts.wire._fields import BOOL_FALSE, BOOL_TRUE, bool_field, is_true

__all__ = [
    "BOOL_FALSE",
    "BOOL_TRUE",
    "bool_field",
    "cloud",
    "factory",
    "is_true",
    "signal",
]
