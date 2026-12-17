"""The fake Managed Agents client must only be called the way the real SDK allows.

The fakes take ``**kwargs``, so a typo'd or invented keyword would pass every
other test. This runs the back-end through setup, launch, poll, cancel, the
follower and doctor, then checks every recorded call against the signature of
the real ``anthropic==2.22.0`` method it stands in for.
"""

from __future__ import annotations

import inspect
from typing import Any

import anthropic
import pytest
from claude_cloud_fakes import FakeGitHub, FakeManagedAgents, ns
from test_claude_cloud_runtime import ORDER, Rig
from test_claude_cloud_setup import DictRedis, TOKEN, doctor, setup


def _real_method(client: Any, dotted: str):
    target: Any = client.models if dotted.startswith("models.") else client.beta
    for part in dotted.removeprefix("models.").split("."):
        target = getattr(target, part)
    return target


def _check(fake: FakeManagedAgents) -> int:
    real = anthropic.Anthropic(api_key="sk-ant-test")
    checked = 0
    for name, kwargs in fake.calls:
        method = _real_method(real, name)
        params = inspect.signature(method).parameters
        unknown = sorted(set(kwargs) - set(params))
        assert not unknown, f"{name} called with {unknown}, which the SDK does not accept"
        required = {
            p
            for p, spec in params.items()
            if spec.default is inspect.Parameter.empty
            and spec.kind in (spec.POSITIONAL_OR_KEYWORD, spec.KEYWORD_ONLY)
        }
        missing = sorted(required - set(kwargs))
        assert not missing, f"{name} is missing required {missing}"
        checked += 1
    for options in fake.options:
        accepted = inspect.signature(real.with_options).parameters
        assert set(options) <= set(accepted), f"with_options({sorted(options)})"
    return checked


def test_every_call_the_backend_makes_matches_the_real_sdk_signature() -> None:
    redis = DictRedis()
    rig = Rig(follow=True)
    rig.runtime.linger_sec = 0.2
    # Setup and doctor on the same fake.
    setup(rig.client, redis, model="claude-opus-5-5")
    doctor(rig.client, redis)
    # Launch, poll in each state, cancel, follow.
    rig.launch()
    rig.runtime.poll("sesn_001")
    rig.client.go_idle("sesn_001", "end_turn")
    rig.github.add_pull("acme", "widgets", rig.session.metadata["branch"], 5)
    rig.runtime.poll("sesn_001")
    rig.client.go_idle("sesn_001", "requires_action")
    rig.runtime.poll("sesn_001")
    rig.client.terminate("sesn_001", "x")
    rig.runtime.poll("sesn_001")
    rig.runtime.launch({**ORDER, "order_id": "c" * 32})
    rig.runtime.cancel("sesn_002")
    rig.runtime.close()
    # A rotated token and an adopted session.
    rig.client.beta.vaults.credentials.create(
        "vlt_001", auth={"type": "static_bearer", "mcp_server_url": "https://api.githubcopilot.com/mcp/", "token": "t"}
    )
    rig.config["token_hash"] = "stale"
    rig.client.create_creates_before_failing = True
    rig.runtime.launch({**ORDER, "order_id": "d" * 32})
    assert _check(rig.client) > 20
    assert _check(rig.client) == len(rig.client.calls)


def test_the_check_catches_an_invented_keyword() -> None:
    fake = FakeManagedAgents()
    fake.calls.append(("sessions.retrieve", {"session_id": "sesn_1", "stop_reason": True}))
    with pytest.raises(AssertionError, match="stop_reason"):
        _check(fake)
