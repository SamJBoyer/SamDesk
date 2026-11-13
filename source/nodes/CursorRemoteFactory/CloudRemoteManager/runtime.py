"""Cloud agents whose tools run on a machine the operator picked.

Cursor still owns the agent loop, so ids stay ``bc-`` and poll/cancel match
CursorCloudFactory. ``env.type = machine`` is what sends file and terminal work
to the named worker instead of a Cursor VM.
"""

from __future__ import annotations

from typing import Any, Mapping

from CloudFactoryManager.runtime import CursorCloudFactory
from samdesk_contracts import AgentStartupError, RunHandle


class CursorRemoteFactory(CursorCloudFactory):
    """Launch only when the order names a local machine."""

    log_name = "CursorRemoteFactory.runtime"

    def launch(self, order: Mapping[str, Any]) -> RunHandle:
        if not str(order.get("machine") or "").strip():
            raise AgentStartupError("no local machine selected")
        return super().launch(order)
