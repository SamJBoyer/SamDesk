"""Where a model finds its I/O helpers by name (GitHub reads, ``redis_connect``, ...).

:class:`HostIo` is a mixin for a :class:`~samdesk_contracts.runner.model.NodeModel`
(list it first). :meth:`HostIo.io_name` looks a helper up on ``io`` when a host
set one, then on the module that defines the model class. A graph runner sets
nothing, so a runner's model uses its own module (and a test patches names
there). The developer preview binding (``tests/preview_binding.py``) sets ``io``
to the node's view module.

Pure: no Dear PyGui, no Redis client.
"""

from __future__ import annotations

import sys
from typing import Any


class HostIo:
    """Mixin: ``io`` and :meth:`io_name`."""

    # Set by a host that wants helpers looked up elsewhere first. ``None`` on a runner.
    io: Any = None

    def io_name(self, name: str) -> Any:
        """A helper by name: on ``io`` when a host set one, else the model's module."""
        for source in (self.io, sys.modules.get(type(self).__module__)):
            found = getattr(source, name, None) if source is not None else None
            if found is not None:
                return found
        raise AttributeError(f"{type(self).__name__} has no helper {name!r}")
