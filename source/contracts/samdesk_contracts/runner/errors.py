"""Errors for the runner protocol.

One type, so a bad message, a bad pin value, and a model that emits before it
is bound all fail the same way. Callers that talk to Redis map this to a
reply with ``ok=false``. This module does not open a connection.
"""

from __future__ import annotations


class ProtocolError(ValueError):
    """A runner message, pin value, or model declaration broke the contract."""
