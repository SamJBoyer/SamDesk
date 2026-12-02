"""Git Webhook model: pull-request packets from the delivery log onto the JSON output.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``webhook_app`` is its
view. ``source/contracts/redis/runner.md`` ("Node model", "Existing wire
contracts": the Webhook model watches the delivery log) is the contract.

The receiver (``source/server/server.py``) appends each signed
``pull_request`` delivery to ``output/ingress/pull-requests.jsonl``
(``json_cable.delivery_log``). The model reads what was appended every
``POLL_SEC`` on a worker (``ctx.port.submit``; file reads never run on the
loop) and delivers each new packet on the JSON pin. The first look only notes
the end of the log and shows its last packet: opening onto a log does not
replay it (``json_cable.DeliveryWatch`` semantics).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

from samdesk_contracts import load_parameter_names
from samdesk_contracts.json_cable import delivery_log, face, face_line, read_appended
from samdesk_contracts.runner.model import Cancel, ModelContext, NodeModel

from webhook_actions import ACTIONS, PINS

POLL_SEC = 0.25


class WebhookModel(NodeModel):
    """Follows the delivery log; each new packet is one JSON delivery."""

    node_name = "Webhook"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._offset = 0
        self._primed = False
        self._latest: Optional[dict[str, Any]] = None
        self._running = False
        self._reading = False
        self._timer: Optional[Cancel] = None

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        fields = face(self._latest)
        return {
            "action": fields["action"],
            "line": face_line(fields),
            "lit": self._latest is not None,
            "latest": self._latest,
            "offset": self._offset,
            "primed": self._primed,
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        """After a runner restart, read on from where the last one stopped (so nothing is lost)."""
        latest = state.get("latest")
        self._latest = dict(latest) if isinstance(latest, Mapping) else None
        try:
            self._offset = max(0, int(state.get("offset", 0)))
        except (TypeError, ValueError):
            self._offset = 0
        self._primed = bool(state.get("primed")) and self._offset > 0

    # --- lifecycle --------------------------------------------------------

    def start(self) -> None:
        self._running = True
        self._poll()

    def stop(self) -> None:
        self._running = False
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    # --- private ----------------------------------------------------------

    def _path(self) -> Path:
        return delivery_log()

    def _poll(self) -> None:
        self._timer = None
        if not self._running or self._reading:
            return
        self._reading = True
        path = self._path()
        offset = self._offset if self._primed else 0

        def read_log() -> tuple[int, list[dict[str, Any]]]:
            return read_appended(path, offset)

        self.ctx.port.submit(read_log, on_done=self._read, on_error=self._read_failed)

    def _read(self, result: tuple[int, list[dict[str, Any]]]) -> None:
        self._reading = False
        if not self._running:
            return
        offset, packets = result
        self._offset = offset
        if not self._primed:
            self._primed = True
            self._latest = packets[-1] if packets else None
            self.changed()
        elif packets:
            for packet in packets:
                self._latest = packet
                self.emit_json("json", packet)
            self.changed()
        self._rearm()

    def _read_failed(self, exc: BaseException) -> None:
        self._reading = False
        if self._running:
            self._rearm()

    def _rearm(self) -> None:
        if self._running and self._timer is None:
            self._timer = self.ctx.port.call_later(POLL_SEC, self._poll)
