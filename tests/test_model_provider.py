"""Model node provider filter (#554): the MODEL cable's provider format and its refusals.

Headless: the model runs on a ``samdesk_runtime.ModelHost`` with no Dear PyGui.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from samdesk_contracts import AgentStartupError
from samdesk_contracts.wire.factory import (
    ANTHROPIC_MODELS,
    DEFAULT_ANTHROPIC_MODEL,
    ModelProviderError,
    format_provider_model,
    model_for_provider,
    provider_of,
    split_provider,
)
from samdesk_runtime import ModelHost, Scheduler

import model_model
from model_model import ModelModel


# --- the cable format ----------------------------------------------------------


def test_legacy_values_read_as_cursor() -> None:
    assert split_provider("grok-4.7") == ("cursor", "grok-4.7")
    assert split_provider("composer-2.5 fast=true") == ("cursor", "composer-2.5 fast=true")
    assert split_provider("") == ("cursor", "")
    assert provider_of("auto") == "cursor"


def test_anthropic_values_carry_a_prefix() -> None:
    assert format_provider_model("anthropic", "claude-sonnet-5-5") == "anthropic:claude-sonnet-5-5"
    assert split_provider("anthropic:claude-sonnet-5-5") == ("anthropic", "claude-sonnet-5-5")
    assert format_provider_model("cursor", "grok-4.7 effort=low") == "grok-4.7 effort=low"
    assert format_provider_model("anthropic", "") == ""
    # Formatting is idempotent, so a caller cannot double the prefix.
    assert format_provider_model("anthropic", "anthropic:claude-opus-5-5") == "anthropic:claude-opus-5-5"


def test_model_for_provider_returns_native_text_or_refuses() -> None:
    assert model_for_provider("anthropic:claude-haiku-5-5", "anthropic") == "claude-haiku-5-5"
    assert model_for_provider("grok-4.7 fast=true", "cursor") == "grok-4.7 fast=true"
    assert model_for_provider("cursor:grok-4.7", "cursor") == "grok-4.7"
    assert model_for_provider("", "anthropic") == ""
    with pytest.raises(ModelProviderError, match="anthropic"):
        model_for_provider("grok-4.7", "anthropic")
    with pytest.raises(ModelProviderError, match="cursor"):
        model_for_provider("anthropic:claude-sonnet-5-5", "cursor")


# --- the node ------------------------------------------------------------------


@pytest.fixture
def live_host():
    scheduler = Scheduler(name="test")
    yield ModelHost("provider", scheduler), scheduler
    scheduler.close()


def _no_network(monkeypatch) -> None:
    monkeypatch.setattr(model_model, "load_catalog", lambda: ["grok-4.7"])
    monkeypatch.setattr(model_model, "list_anthropic_models", model_model.static_anthropic_catalog)


def test_a_saved_cursor_graph_loads_unchanged(live_host, monkeypatch) -> None:
    _no_network(monkeypatch)
    host, _ = live_host
    old = {"MAX_DEPTH": "2", "SHORT_LIST": "grok-4.7|composer-2.5 fast=true", "CHOSEN": "grok-4.7"}
    host.add_member("m", "Model", ModelModel, parameters=old)
    host.start()
    snap = host.snapshot("m")
    assert snap["outputs"] == {"model": "grok-4.7"}
    assert snap["state"]["provider"] == "cursor"
    assert snap["state"]["short_list"] == ["grok-4.7", "composer-2.5 fast=true"]


def test_provider_filter_swaps_the_catalog_and_defaults_sonnet(live_host, monkeypatch) -> None:
    _no_network(monkeypatch)
    host, scheduler = live_host
    host.add_member("m", "Model", ModelModel)
    host.start()
    assert scheduler.run_until(lambda: host.snapshot("m")["state"]["catalog"], timeout=5.0)
    assert host.call("m", "LIST_MODELS") == ["grok-4.7"]
    assert host.call("m", "set_provider", {"provider": "anthropic"}) is True
    assert host.call("m", "LIST_MODELS") == [
        f"anthropic:{DEFAULT_ANTHROPIC_MODEL}",
        *[f"anthropic:{m}" for m in ANTHROPIC_MODELS if m != DEFAULT_ANTHROPIC_MODEL],
    ]
    assert DEFAULT_ANTHROPIC_MODEL == "claude-sonnet-5-5"
    snap = host.snapshot("m")
    assert snap["outputs"] == {"model": "anthropic:claude-sonnet-5-5"}
    assert snap["parameters"]["PROVIDER"] == "anthropic"
    assert host.call("m", "set_provider", {"provider": "nope"}) is False
    host.call("m", "set_provider", {"provider": "cursor"})
    assert host.call("m", "LIST_MODELS") == ["grok-4.7"]


# --- the Anthropic catalog -----------------------------------------------------


def test_anthropic_catalog_is_static_without_a_key(monkeypatch) -> None:
    import samdesk_contracts

    monkeypatch.setattr(samdesk_contracts, "get_secret", lambda name: "")
    monkeypatch.setattr(
        model_model.urllib.request,
        "urlopen",
        lambda *a, **k: pytest.fail("no key, so no network"),
    )
    assert model_model.list_anthropic_models() == model_model.static_anthropic_catalog()
    assert model_model.static_anthropic_catalog()[0] == "anthropic:claude-sonnet-5-5"


def test_anthropic_catalog_reads_the_models_api_with_a_key(monkeypatch, caplog) -> None:
    import samdesk_contracts

    monkeypatch.setattr(samdesk_contracts, "get_secret", lambda name: "sk-ant-secret-value")
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            body = {"data": [{"id": "claude-x-1"}, {"id": "claude-y-2"}, {"id": "claude-x-1"}]}
            return json.dumps(body).encode()

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        return Response()

    monkeypatch.setattr(model_model.urllib.request, "urlopen", fake_urlopen)
    assert model_model.list_anthropic_models() == ["anthropic:claude-x-1", "anthropic:claude-y-2"]
    assert seen["url"].startswith("https://api.anthropic.com/v1/models")
    assert seen["headers"]["x-api-key"] == "sk-ant-secret-value"
    assert seen["headers"]["anthropic-version"] == "2023-06-01"
    assert "sk-ant-secret-value" not in caplog.text


def test_anthropic_catalog_falls_back_when_the_call_fails(monkeypatch) -> None:
    import samdesk_contracts

    monkeypatch.setattr(samdesk_contracts, "get_secret", lambda name: "sk-ant-secret-value")

    def boom(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(model_model.urllib.request, "urlopen", boom)
    assert model_model.list_anthropic_models() == model_model.static_anthropic_catalog()


# --- the Cursor factories refuse an Anthropic id --------------------------------


@pytest.mark.parametrize("which", ["cloud", "remote"])
def test_cursor_factories_refuse_an_anthropic_model(which, monkeypatch) -> None:
    import CloudFactoryManager.runtime as runtime_mod
    from CloudRemoteManager.runtime import CursorRemoteFactory

    runtime = (
        runtime_mod.CursorCloudFactory(api_key="k")
        if which == "cloud"
        else CursorRemoteFactory(api_key="k")
    )
    sent = []

    async def never(*args, **kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(runtime, "_async_launch", never)
    monkeypatch.setattr(runtime, "_confirm_repo_connected", never)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)
    order = {
        "repo_url": "https://github.com/acme/widgets",
        "instructions": "x",
        "title": "t",
        "machine": "devbox",
        "model": "anthropic:claude-sonnet-5-5",
    }
    with pytest.raises(AgentStartupError, match="anthropic") as caught:
        runtime.launch(order)
    assert caught.value.retryable is False
    assert sent == []
