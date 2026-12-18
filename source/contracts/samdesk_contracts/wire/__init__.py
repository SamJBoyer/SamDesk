"""Canonical Redis payload shapes for SamDesk nodes.

One definition per stream, imported by both halves of every node that touches it.
Nothing here is a copy of anything: a node that ships its own ``redis_packets``
is a node with a second opinion about the wire, and there is no way to tell which
opinion is current until something silently stops matching.

Submodules are exported rather than flattened, because several of them
legitimately define the same names (``DEFAULT_MODEL``, ``parse_*``)::

    from samdesk_contracts import wire

    wire.work.dispatch_work(...)
    wire.factory.normalize_status(...)

``wire.work`` is the order contract (hash + input-addressed PUBLISH).
``wire.cloud`` is CursorCloudFactory's run registry. ``wire.remote`` is CursorRemoteFactory's
(REMOTERUN, plus the machine list and the selected target). ``wire.claude_cloud``
is ClaudeCloudFactory's (CLAUDECLOUDRUN and the stored Managed Agents ids).
``wire.claude_code`` is ClaudeCodeFactory's (CLAUDECODERUN, CLAUDECODEQUEUE). Every
failure path writes ``CLOUDFINISHED``. ``wire.factory`` holds statuses.
"""

from samdesk_contracts.wire import (
    claude_cloud,
    claude_code,
    cloud,
    factory,
    remote,
    signal,
    work,
)
from samdesk_contracts.wire._fields import BOOL_FALSE, BOOL_TRUE, bool_field, is_true

__all__ = [
    "BOOL_FALSE",
    "BOOL_TRUE",
    "bool_field",
    "claude_cloud",
    "claude_code",
    "cloud",
    "factory",
    "is_true",
    "remote",
    "signal",
    "work",
]
