"""``setup`` and ``doctor`` against the fake Managed Agents client. Headless: no Redis, no network."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from claude_cloud_fakes import FakeManagedAgents, api_error, ns
from samdesk_contracts.wire import claude_cloud as wire

TOKEN = "ghp_" + "b" * 36


class DictRedis:
    """The two hash calls setup and doctor make."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)


def setup(client: FakeManagedAgents, redis: DictRedis, **kwargs: Any) -> dict[str, str]:
    from ClaudeCloudManager.setup import run_setup

    return run_setup(client, redis, github_token=kwargs.pop("github_token", TOKEN), **kwargs)


def creates(client: FakeManagedAgents) -> list[str]:
    return [name for name in client.names() if name.endswith(".create")]


def test_setup_creates_everything_once_and_stores_the_ids() -> None:
    client, redis = FakeManagedAgents(), DictRedis()

    fields = setup(client, redis)

    assert creates(client) == [
        "environments.create",
        "vaults.create",
        "vaults.credentials.create",
        "agents.create",
    ]
    assert fields["agent_id"] == "agent_001" and fields["agent_version"] == "1"
    assert fields["environment_id"] == "env_001" and fields["vault_id"] == "vlt_001"
    assert redis.hashes[wire.CLAUDECLOUD_CONFIG_KEY] == fields
    assert wire.missing_config(fields) == []


def test_running_setup_again_creates_nothing_and_keeps_the_version() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    first = setup(client, redis)
    before = len(creates(client))

    second = setup(client, redis)

    assert len(creates(client)) == before, "a re-run never creates a duplicate"
    assert {k: v for k, v in second.items() if k != "updated_at"} == {
        k: v for k, v in first.items() if k != "updated_at"
    }
    assert second["agent_version"] == "1"
    assert len(client.agents) == len(client.environments) == len(client.vaults) == 1
    assert len(client.credentials["vlt_001"]) == 1


def test_a_changed_model_updates_the_agent_in_place_to_a_new_version() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)

    fields = setup(client, redis, model="claude-opus-5-5")

    assert fields["agent_id"] == "agent_001" and fields["agent_version"] == "2"
    assert client.agents["agent_001"].model == "claude-opus-5-5"
    assert client.count("agents.create") == 1
    assert redis.hashes[wire.CLAUDECLOUD_CONFIG_KEY]["agent_version"] == "2"


def test_a_lost_config_adopts_by_name_instead_of_creating_a_second_agent() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    redis.hashes.clear()

    fields = setup(client, redis)

    assert fields["agent_id"] == "agent_001" and fields["environment_id"] == "env_001"
    assert len(client.agents) == len(client.environments) == len(client.vaults) == 1
    assert client.count("agents.create") == client.count("environments.create") == 1


def test_the_token_is_refreshed_in_the_vault_on_every_run() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    setup(client, redis, github_token="ghp_" + "c" * 36)
    [credential] = client.credentials["vlt_001"]
    assert credential.token == "ghp_" + "c" * 36
    assert client.count("vaults.credentials.create") == 1


def test_the_agent_never_waits_for_confirmation_and_can_only_manage_pull_requests() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    agent = client.agents["agent_001"]

    toolset, mcp = agent.tools
    assert toolset["type"] == "agent_toolset_20260401"
    assert toolset["default_config"] == {"enabled": True, "permission_policy": {"type": "always_allow"}}
    assert {c["name"]: c["enabled"] for c in toolset["configs"]} == {"web_fetch": False, "web_search": False}
    assert mcp["type"] == "mcp_toolset" and mcp["mcp_server_name"] == "github"
    # An mcp_toolset defaults to always_ask; every enabled tool must say always_allow.
    assert mcp["default_config"]["enabled"] is False
    assert mcp["configs"] and all(
        c["enabled"] and c["permission_policy"] == {"type": "always_allow"} for c in mcp["configs"]
    )
    enabled = {c["name"] for c in mcp["configs"]}
    assert "create_pull_request" in enabled and not {n for n in enabled if "merge" in n or "delete" in n}
    assert agent.mcp_servers == [
        {"type": "url", "name": "github", "url": "https://api.githubcopilot.com/mcp/"}
    ]
    assert "unattended" in agent.system


def test_the_environment_is_cloud_with_limited_networking() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    config = client.environments["env_001"].config
    assert config["type"] == "cloud"
    assert config["networking"] == {
        "type": "limited",
        "allow_package_managers": True,
        "allow_mcp_servers": True,
        "allowed_hosts": ["github.com", "api.github.com"],
    }


def test_the_credential_is_a_static_bearer_for_the_github_mcp_url() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    create = next(kw for name, kw in client.calls if name == "vaults.credentials.create")
    assert create["auth"] == {
        "type": "static_bearer",
        "mcp_server_url": "https://api.githubcopilot.com/mcp/",
        "token": TOKEN,
    }


def test_setup_never_archives_or_deletes_anything() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    setup(client, redis, model="claude-opus-5-5")
    assert not [n for n in client.names() if n.endswith(("archive", "delete"))]


def test_setup_without_a_github_token_changes_nothing() -> None:
    from ClaudeCloudManager.setup import SetupError

    client, redis = FakeManagedAgents(), DictRedis()
    with pytest.raises(SetupError, match="GH_TOKEN"):
        setup(client, redis, github_token="")
    assert client.calls == [] and redis.hashes == {}


def test_an_archived_agent_is_reported_not_replaced() -> None:
    from ClaudeCloudManager.setup import SetupError

    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    client.agents["agent_001"].archived_at = "2026-12-17T00:00:00Z"
    with pytest.raises(SetupError, match="archived"):
        setup(client, redis)
    assert client.count("agents.create") == 1


def test_a_failure_names_the_step_and_never_echoes_the_token(caplog) -> None:
    from ClaudeCloudManager.setup import SetupError

    client, redis = FakeManagedAgents(), DictRedis()
    client.failures["vaults.credentials.create"] = api_error(400, f"bad token {TOKEN}")
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(SetupError) as caught:
            setup(client, redis)
    assert TOKEN not in str(caught.value)
    assert TOKEN not in caplog.text
    assert redis.hashes == {}, "nothing is stored until every step worked"


def test_an_agent_version_conflict_is_retried_once_against_the_fresh_version() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    client.failures["agents.update"] = [api_error(409, "version mismatch"), None]
    fields = setup(client, redis, model="claude-opus-5-5")
    assert client.count("agents.update") == 2  # the conflict, then the retry
    assert fields["agent_version"] == "2"


# --- doctor -------------------------------------------------------------------


def doctor(client: FakeManagedAgents, redis: DictRedis, **kwargs: Any):
    from ClaudeCloudManager.setup import run_doctor

    return run_doctor(
        client,
        redis,
        api_key=kwargs.pop("api_key", "sk-ant-test"),
        github_token=kwargs.pop("github_token", TOKEN),
    )


def test_doctor_is_green_after_setup_and_changes_nothing() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    calls_before = len(client.calls)

    ok, lines = doctor(client, redis)

    assert ok, lines
    text = "\n".join(lines)
    assert "models.list" in text and "agent_001 version 1" in text and "env_001" in text
    assert [n for n, _kw in client.calls[calls_before:] if not n.endswith((".retrieve", ".list"))] == []


def test_doctor_reports_a_missing_setup_and_a_missing_key() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    ok, lines = doctor(client, redis, api_key="")
    text = "\n".join(lines)
    assert not ok
    assert "ANTHROPIC_API_KEY is not set" in text and "setup" in text


def test_doctor_reports_a_bad_key() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    client.failures["models.list"] = api_error(401, "invalid x-api-key")
    ok, lines = doctor(client, redis)
    assert not ok and any("401" in line for line in lines)


def test_doctor_shows_the_credit_balance_error_a_launch_recorded() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    redis.hset(
        wire.CLAUDECLOUD_LASTERROR_KEY,
        {"kind": "credit", "message": "Anthropic credit balance is too low", "at": "2026-12-17T10:00:00Z"},
    )
    ok, lines = doctor(client, redis)
    assert ok
    assert any("credit balance is too low" in line and "2026-12-17T10:00:00Z" in line for line in lines)


def test_doctor_warns_when_the_agent_moved_past_the_pinned_version() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    client.agents["agent_001"].version = 5
    ok, lines = doctor(client, redis)
    assert any(line.startswith("warn") and "version 5" in line for line in lines)


def test_setup_stores_a_hash_of_the_token_never_the_token() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    fields = setup(client, redis)
    assert fields["token_hash"] == wire.token_digest(TOKEN)
    assert TOKEN not in repr(redis.hashes)


def test_doctor_reports_a_rotated_token() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    setup(client, redis)
    ok, lines = doctor(client, redis, github_token="ghp_" + "q" * 36)
    assert any(line.startswith("warn") and "GH_TOKEN differs" in line for line in lines)
    ok, lines = doctor(client, redis)
    assert not any("differs" in line for line in lines)


def test_the_stored_model_is_what_setup_was_given() -> None:
    client, redis = FakeManagedAgents(), DictRedis()
    fields = setup(client, redis, model="claude-opus-5-5")
    assert fields["model"] == "claude-opus-5-5"
    assert redis.hashes[wire.CLAUDECLOUD_CONFIG_KEY]["model"] == "claude-opus-5-5"
