"""Canonical Redis payload shapes for MegaDesk nodes.

One definition per stream, imported by both halves of every node that touches it.
Nothing here is a copy of anything: a node that ships its own ``redis_packets``
is a node with a second opinion about the wire, and there is no way to tell which
opinion is current until something silently stops matching.

Submodules are exported rather than flattened, because several of them
legitimately define the same names (``DEFAULT_MODEL``, ``parse_*``)::

    from megadesk_contracts import wire

    wire.work.dispatch_work(...)
    wire.factory.normalize_status(...)

``wire.work`` is the order contract (hash + sink-addressed PUBLISH).
``wire.cloud`` is CloudFactory's run registry. ``wire.remote`` is CloudRemote's
(REMOTERUN, plus the machine list and the selected target). Both failure
paths write ``CLOUDFINISHED``. ``wire.factory`` holds statuses.
"""

from megadesk_contracts.wire import (
    cloud,
    factory,
    remote,
    signal,
    work,
)
from megadesk_contracts.wire._fields import BOOL_FALSE, BOOL_TRUE, bool_field, is_true

__all__ = [
    "BOOL_FALSE",
    "BOOL_TRUE",
    "bool_field",
    "cloud",
    "factory",
    "is_true",
    "remote",
    "signal",
    "work",
]
