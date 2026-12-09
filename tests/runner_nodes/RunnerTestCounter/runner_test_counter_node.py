"""SamDesk.nodes entry point for the RunnerTestCounter fixture (model only, no view)."""

from __future__ import annotations

from samdesk_contracts.runner.model import ModelSpec

from runner_test_counter_model import CounterModel


def get_model_spec() -> ModelSpec:
    return ModelSpec(name="RunnerTestCounter", model=CounterModel)


def get_be_spec():
    return None
