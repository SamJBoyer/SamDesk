"""The one exception the runtime raises for a refused request, carrying a protocol error code."""

from __future__ import annotations

from samdesk_contracts.runner.protocol import ERROR_CODES, E_FAILED


class RunnerError(Exception):
    """A refused bus, design, or action request.

    ``code`` is one of ``samdesk_contracts.runner.protocol.ERROR_CODES``
    (``conflict``, ``unknown_member``, ``bad_request``, …) so a runner can put
    it straight into a reply (``reply_error(id, exc.code, exc.detail)``).
    ``detail`` is written for the person or model that asked.
    """

    def __init__(self, code: str, detail: str) -> None:
        if code not in ERROR_CODES:
            code = E_FAILED
        super().__init__(detail)
        self.code = code
        self.detail = detail

    def __repr__(self) -> str:
        return f"RunnerError({self.code!r}, {self.detail!r})"
