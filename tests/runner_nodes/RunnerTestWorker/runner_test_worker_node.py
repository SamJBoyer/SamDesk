"""SamDesk.nodes entry point for the RunnerTestWorker fixture: a model that only declares a back-end."""

from __future__ import annotations

import sys

from samdesk_contracts import BeSpec
from samdesk_contracts.runner.model import ModelSpec

from runner_test_worker_model import WorkerModel


def get_model_spec() -> ModelSpec:
    return ModelSpec(name="RunnerTestWorker", model=WorkerModel)


def get_be_spec() -> BeSpec:
    return BeSpec(name="RunnerTestWorker", argv=[sys.executable, "-m", "runner_test_worker_backend"])
