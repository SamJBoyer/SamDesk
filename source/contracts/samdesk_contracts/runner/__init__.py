"""Graph runner protocol, version 1.

Typed messages, cable kinds, and :class:`~samdesk_contracts.runner.model.NodeModel`.
The design record is ``source/contracts/redis/runner.md``.

Pure Python: no Dear PyGui, no Redis client. Importing this package does not
open a socket and does not start a process.
"""

from __future__ import annotations

from samdesk_contracts.runner import kinds, messages, model, protocol
from samdesk_contracts.runner.kinds import *  # noqa: F403
from samdesk_contracts.runner.messages import *  # noqa: F403
from samdesk_contracts.runner.model import *  # noqa: F403
from samdesk_contracts.runner.protocol import *  # noqa: F403

__all__ = [
    *protocol.__all__,
    *kinds.__all__,
    *messages.__all__,
    *model.__all__,
]
