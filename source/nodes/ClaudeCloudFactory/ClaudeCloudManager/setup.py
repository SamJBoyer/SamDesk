"""``python -m ClaudeCloudManager setup`` and ``doctor``.

Setup is the only place that creates or changes an Agent, an Environment, a
Vault or a credential. It is never called from the launch path. Run twice it
changes nothing: ids come from ``CLAUDECLOUD:CONFIG`` first, then from a lookup
by name (so a lost Redis does not make a second agent), and only then from a
``create``. An existing agent is updated in place (a no-op returns the current
version). Nothing here archives or deletes anything: those calls are
irreversible on Anthropic's side and are a human's decision.

``client`` is an ``anthropic.Anthropic``; tests pass a fake with the same
``beta.agents`` / ``beta.environments`` / ``beta.vaults`` surface.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.wire import claude_cloud as wire
from samdesk_contracts.wire.factory import DEFAULT_ANTHROPIC_MODEL

from ClaudeCloudManager import config as cfg

log = logging.getLogger("ClaudeCloudFactory.setup")


class SetupError(RuntimeError):
    """Setup cannot continue. The message says what to fix."""


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _not_found(exc: BaseException) -> bool:
    return int(getattr(exc, "status_code", 0) or 0) == 404


def _conflict(exc: BaseException) -> bool:
    return int(getattr(exc, "status_code", 0) or 0) == 409


def _api_error() -> type:
    import anthropic

    return anthropic.APIStatusError


def _describe(exc: BaseException, token: str = "") -> str:
    text = str(getattr(exc, "message", "") or exc)
    if token:
        text = text.replace(token, "***")
    return text


def _stored(redis: Any) -> dict[str, str]:
    return wire.parse_claudecloud_config(redis.hgetall(wire.CLAUDECLOUD_CONFIG_KEY))


def _first_named(listing: Any, name: str) -> Optional[Any]:
    """First live (not archived) item whose ``name`` / ``display_name`` is ``name``."""
    for item in listing:
        if _get(item, "archived_at"):
            continue
        if name in (_get(item, "name"), _get(item, "display_name")):
            return item
    return None


def ensure_environment(client: Any, stored_id: str) -> Any:
    """The ``cloud`` / ``limited`` environment, created once and then updated."""
    envs = client.beta.environments
    found = None
    if stored_id:
        try:
            found = envs.retrieve(stored_id)
        except _api_error() as exc:
            if not _not_found(exc):
                raise
            log.warning("Stored environment %s is gone; looking it up by name", stored_id)
    if found is None:
        found = _first_named(envs.list(limit=100), cfg.ENVIRONMENT_NAME)
    if found is not None and _get(found, "archived_at"):
        raise SetupError(
            f"Environment {_get(found, 'id')} is archived. Archiving is permanent; "
            "choose a replacement in the Console and clear CLAUDECLOUD:CONFIG."
        )
    if found is None:
        created = envs.create(
            name=cfg.ENVIRONMENT_NAME,
            description="SamDesk ClaudeCloudFactory sandbox: github.com, package managers, MCP.",
            config=cfg.environment_config(),
            metadata={"managed_by": cfg.MANAGED_BY},
        )
        log.info("Created environment %s", _get(created, "id"))
        return created
    updated = envs.update(_get(found, "id"), config=cfg.environment_config())
    log.info("Environment %s is up to date", _get(found, "id"))
    return updated


def ensure_agent(client: Any, stored_id: str, model: str) -> Any:
    """The agent, created once and then updated in place (a no-op keeps its version)."""
    agents = client.beta.agents
    found = None
    if stored_id:
        try:
            found = agents.retrieve(stored_id)
        except _api_error() as exc:
            if not _not_found(exc):
                raise
            log.warning("Stored agent %s is gone; looking it up by name", stored_id)
    if found is None:
        found = _first_named(agents.list(limit=100), cfg.AGENT_NAME)
    if found is not None and _get(found, "archived_at"):
        raise SetupError(
            f"Agent {_get(found, 'id')} is archived. Archiving is permanent; "
            "choose a replacement in the Console and clear CLAUDECLOUD:CONFIG."
        )
    params = cfg.agent_params(model)
    if found is None:
        created = agents.create(name=cfg.AGENT_NAME, **params)
        log.info("Created agent %s version %s", _get(created, "id"), _get(created, "version"))
        return created
    for attempt in (1, 2):
        try:
            updated = agents.update(
                _get(found, "id"), version=_get(found, "version"), **params
            )
            break
        except _api_error() as exc:
            if not _conflict(exc) or attempt == 2:
                raise
            found = agents.retrieve(_get(found, "id"))
    log.info("Agent %s is at version %s", _get(updated, "id"), _get(updated, "version"))
    return updated


def _same_url(a: str, b: str) -> bool:
    return str(a or "").rstrip("/").lower() == str(b or "").rstrip("/").lower()


def ensure_vault(client: Any, stored_id: str, github_token: str) -> str:
    """The vault holding the GitHub MCP credential. The token is written, never read back."""
    vaults = client.beta.vaults
    found = None
    if stored_id:
        try:
            found = vaults.retrieve(stored_id)
        except _api_error() as exc:
            if not _not_found(exc):
                raise
            log.warning("Stored vault %s is gone; looking it up by name", stored_id)
    if found is None:
        found = _first_named(vaults.list(limit=100), cfg.VAULT_NAME)
    if found is not None and _get(found, "archived_at"):
        raise SetupError(
            f"Vault {_get(found, 'id')} is archived. Archiving is permanent; "
            "choose a replacement in the Console and clear CLAUDECLOUD:CONFIG."
        )
    if found is None:
        found = vaults.create(
            display_name=cfg.VAULT_NAME, metadata={"managed_by": cfg.MANAGED_BY}
        )
        log.info("Created vault %s", _get(found, "id"))
    vault_id = str(_get(found, "id"))
    sync_credential(client, vault_id, github_token)
    return vault_id


def sync_credential(client: Any, vault_id: str, github_token: str) -> None:
    """Write ``github_token`` as the vault's GitHub MCP credential (create or update)."""
    vaults = client.beta.vaults
    existing = None
    for item in vaults.credentials.list(vault_id, limit=100):
        if _get(item, "archived_at"):
            continue
        auth = _get(item, "auth")
        if _same_url(_get(auth, "mcp_server_url", ""), cfg.GITHUB_MCP_URL):
            existing = item
            break
    if existing is None:
        vaults.credentials.create(
            vault_id,
            display_name=cfg.CREDENTIAL_NAME,
            auth={
                "type": "static_bearer",
                "mcp_server_url": cfg.GITHUB_MCP_URL,
                "token": github_token,
            },
        )
        log.info("Added the GitHub MCP credential to vault %s", vault_id)
    else:
        vaults.credentials.update(
            _get(existing, "id"),
            vault_id=vault_id,
            auth={"type": "static_bearer", "token": github_token},
        )
        log.info("Refreshed the GitHub MCP credential in vault %s", vault_id)


def run_setup(
    client: Any,
    redis: Any,
    *,
    github_token: str,
    model: str = DEFAULT_ANTHROPIC_MODEL,
    now: Optional[Callable[[], float]] = None,
) -> dict[str, str]:
    """Create or update everything a launch needs, then store the ids. Returns them."""
    token = str(github_token or "").strip()
    if not token:
        raise SetupError(
            "GH_TOKEN is not set. The GitHub MCP credential needs a token that can "
            "open pull requests (Contents and Pull requests: read and write)."
        )
    model = str(model or "").strip() or DEFAULT_ANTHROPIC_MODEL
    stored = _stored(redis)
    try:
        env = ensure_environment(client, stored["environment_id"])
        vault_id = ensure_vault(client, stored["vault_id"], token)
        agent = ensure_agent(client, stored["agent_id"], model)
    except SetupError:
        raise
    except Exception as exc:  # noqa: BLE001 - say what failed, never echo the token
        raise SetupError(f"Setup failed: {_describe(exc, token)}") from exc
    fields = wire.claudecloud_config_fields(
        agent_id=str(_get(agent, "id")),
        agent_version=int(_get(agent, "version")),
        environment_id=str(_get(env, "id")),
        vault_id=vault_id,
        model=model,
        token_hash=wire.token_digest(token),
        updated_at=(now or time.time)(),
    )
    redis.hset(wire.CLAUDECLOUD_CONFIG_KEY, mapping=fields)
    log.info(
        "ClaudeCloudFactory ready: agent=%s version=%s environment=%s vault=%s model=%s",
        fields["agent_id"],
        fields["agent_version"],
        fields["environment_id"],
        fields["vault_id"],
        fields["model"],
    )
    return fields


def run_doctor(client: Any, redis: Any, *, api_key: str, github_token: str) -> tuple[bool, list[str]]:
    """``(ok, lines)``. Reads only; creates and changes nothing, spends nothing."""
    ok = True
    lines: list[str] = []

    def bad(text: str) -> None:
        nonlocal ok
        ok = False
        lines.append(f"FAIL  {text}")

    if not api_key:
        bad("ANTHROPIC_API_KEY is not set")
    elif client is not None:
        try:
            client.models.list(limit=1)
            lines.append("ok    ANTHROPIC_API_KEY works (models.list)")
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "status_code", "")
            bad(f"ANTHROPIC_API_KEY check failed ({code}): {_describe(exc, api_key)}")
    lines.append(
        "ok    GH_TOKEN is set" if github_token else "FAIL  GH_TOKEN is not set"
    )
    saved = _stored(redis)
    if github_token and saved["token_hash"] and saved["token_hash"] != wire.token_digest(github_token):
        lines.append(
            "warn  GH_TOKEN differs from the one the vault credential was written with; "
            "the next launch refreshes it (or run setup)"
        )
    elif github_token and not saved["token_hash"] and saved["vault_id"]:
        lines.append("warn  no token hash stored; the next launch refreshes the vault credential")
    if not github_token:
        ok = False
    stored = _stored(redis)
    missing = wire.missing_config(stored)
    if missing:
        bad(
            "CLAUDECLOUD:CONFIG lacks "
            + ", ".join(missing)
            + "; run `python -m ClaudeCloudManager setup`"
        )
    else:
        lines.append(
            f"ok    stored agent {stored['agent_id']} version {stored['agent_version']}, "
            f"environment {stored['environment_id']}, vault {stored['vault_id'] or '(none)'}, "
            f"model {stored['model'] or '(default)'}"
        )
    if client is not None and not missing:
        for label, call, ident in (
            ("agent", client.beta.agents.retrieve, stored["agent_id"]),
            ("environment", client.beta.environments.retrieve, stored["environment_id"]),
        ):
            try:
                found = call(ident)
                if _get(found, "archived_at"):
                    bad(f"{label} {ident} is archived")
                elif label == "agent" and str(_get(found, "version")) != stored["agent_version"]:
                    lines.append(
                        f"warn  agent {ident} is at version {_get(found, 'version')}, "
                        f"launches pin {stored['agent_version']}; run setup to record it"
                    )
                else:
                    lines.append(f"ok    {label} {ident} exists")
            except Exception as exc:  # noqa: BLE001
                bad(f"{label} {ident}: {_describe(exc)}")
        if stored["vault_id"]:
            try:
                client.beta.vaults.retrieve(stored["vault_id"])
                lines.append(f"ok    vault {stored['vault_id']} exists")
            except Exception as exc:  # noqa: BLE001
                bad(f"vault {stored['vault_id']}: {_describe(exc)}")
    last = redis.hgetall(wire.CLAUDECLOUD_LASTERROR_KEY) or {}
    if last.get("message"):
        lines.append(
            f"warn  last {last.get('kind') or 'error'} at {last.get('at', '?')}: {last['message']}"
        )
    return ok, lines
