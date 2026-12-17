"""RunnerTestWorker's model: no logic, no state. It declares the back-end and its launch parameters."""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts.actions import PinSpec
from samdesk_contracts.runner.model import NodeModel


class WorkerModel(NodeModel):
    node_name = "RunnerTestWorker"
    # The back-end listens on WORK:<member_id>, so the model is not an address sink.
    pins = (PinSpec("task", "task", "in"),)
    parameter_names = ("MODEL", "NOTE")
    backends = ("RunnerTestWorker",)
    backend_parameter_names = ("MODEL",)

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass
