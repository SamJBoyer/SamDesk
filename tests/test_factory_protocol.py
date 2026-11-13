"""CursorCloudFactory presents the AgentFactory verbs and shared status words.

No GUI, no Redis, no API key: ``pytest tests/test_factory_protocol.py``.
"""

from __future__ import annotations

import inspect

from samdesk_contracts import AgentFactory, RunHandle, RunStatus
from samdesk_contracts.testing import FakeCloudFactory
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import factory as factory_wire


def test_runtime_presents_the_three_verbs() -> None:
    from CloudFactoryManager.runtime import CursorCloudFactory

    for verb in ("launch", "poll", "cancel"):
        parameters = [
            p
            for p in inspect.signature(getattr(CursorCloudFactory, verb)).parameters
            if p != "self"
        ]
        assert parameters, verb


def test_runtime_satisfies_the_protocol() -> None:
    from CloudFactoryManager.runtime import CursorCloudFactory

    assert isinstance(CursorCloudFactory.__new__(CursorCloudFactory), AgentFactory)


def test_the_fake_satisfies_the_protocol() -> None:
    assert isinstance(FakeCloudFactory(), AgentFactory)


def test_a_caller_can_drive_the_fake() -> None:
    fac = FakeCloudFactory(polls_before_finish=0)
    handle = fac.launch(
        {
            "repo_url": "https://github.com/acme/widgets",
            "title": "Document the frame pump reset",
            "instructions": "Explain why the frame pump needs a reset.",
        }
    )
    assert isinstance(handle, RunHandle)
    assert handle.run_key
    state = fac.poll(handle.run_key)
    assert isinstance(state, RunStatus)
    assert state.status in factory_wire.RUN_STATUSES
    assert state.status == factory_wire.STATUS_RUNNING
    assert state.result.startswith("https://"), "the cloud's result is its PR"


def test_cloud_reports_in_the_shared_status_words() -> None:
    assert cloud_wire.RUN_STATUSES is factory_wire.RUN_STATUSES
    assert cloud_wire.normalize_status is factory_wire.normalize_status


def test_an_unknown_provider_status_never_reads_as_finished() -> None:
    for word in ("CREATING", "something new", "", "PROVISIONING"):
        assert factory_wire.normalize_status(word) == factory_wire.STATUS_RUNNING
        assert not factory_wire.is_terminal(factory_wire.normalize_status(word))
