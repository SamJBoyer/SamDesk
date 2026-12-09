"""The one error a tool raises on purpose."""

from __future__ import annotations


class ToolError(Exception):
    """A tool could not do what was asked. The message tells the model how to recover."""
