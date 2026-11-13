"""What the host hands SamDesk at launch: secrets from 1Password, folder grants.

Secret values live in 1Password (``samdesk_contracts.onepassword``). Nothing
here stores one. This module decides, on the host, which secrets a launcher or
the desktop canvas resolves. The only source is 1Password, signed in with the
service account token that ``tools/scripts/secret_store.py set-token`` put in the OS
keychain. Neither the launching shell nor a ``.env`` supplies a secret.

Only the host does this. The container receives secret values as file secrets
from ``tools/scripts/up.py`` and cannot reach 1Password. Nodes read values with
:func:`samdesk_contracts.secrets.get_secret`.

The computer's config folder, outside the repo, holds its folder grants
(``folders.json``) and the launchers' folder mounts (``compose.override.json``).
Grants are not secret but belong to one computer. The policy is
``docs/robots/ROBOTS.md`` (Host secrets).
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, MutableMapping, Optional

from samdesk_contracts.folders import (
    ENV_FOLDERS,
    FolderGrant,
    folders_to_json,
    is_folder_name,
    parse_folder_grants,
)
from samdesk_contracts.onepassword import ENV_TOKEN, OnePassword, Reading
from samdesk_contracts.secrets import (
    ENV_SECRETS_DIR,
    SECRET_ALIASES,
    declared_secret_names,
)

FOLDERS_FILENAME = "folders.json"
ENV_CONFIG_DIR = "SAMDESK_CONFIG_DIR"
# Where each folder grant is mounted inside the canvas container.
CONTAINER_FOLDERS_ROOT = "/resources"
# Resolved for the desktop canvas even when no node declares them.
DESKTOP_SECRETS = ("CURSOR_API_KEY", "GH_TOKEN")

SOURCE_ONEPASSWORD = "1Password"


def config_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    """This computer's SamDesk config folder. ``SAMDESK_CONFIG_DIR`` overrides it.

    Windows uses ``%LOCALAPPDATA%`` rather than the roaming profile, because
    folder grants belong to one computer.
    """
    source = os.environ if env is None else env
    override = (source.get(ENV_CONFIG_DIR) or "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = source.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "SamDesk"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SamDesk"
    base = source.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "samdesk"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        decoded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


# --- folder grants ----------------------------------------------------------


def folders_file(env: Optional[Mapping[str, str]] = None) -> Path:
    return config_dir(env) / FOLDERS_FILENAME


def read_host_folders(env: Optional[Mapping[str, str]] = None) -> dict[str, FolderGrant]:
    """This computer's folder grants, from its config folder."""
    return parse_folder_grants(_read_json(folders_file(env)))


def grant_folder(
    name: str,
    path: Path,
    *,
    writable: bool = False,
    env: Optional[Mapping[str, str]] = None,
) -> FolderGrant:
    """Grant ``path`` under ``name`` on this computer. The folder must exist."""
    if not is_folder_name(name):
        raise ValueError(
            "a folder name starts with a lower case letter and uses a-z, 0-9, - or _ (at most 32)"
        )
    folder = Path(path).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"not a folder: {folder}")
    target = folders_file(env)
    grants = _read_json(target)
    grants[name] = {"path": folder.as_posix(), "writable": bool(writable)}
    _write_text(target, json.dumps(grants, indent=2, sort_keys=True) + "\n")
    return FolderGrant(name=name, path=folder, writable=bool(writable))


def revoke_folder(name: str, env: Optional[Mapping[str, str]] = None) -> bool:
    target = folders_file(env)
    grants = _read_json(target)
    if name not in grants:
        return False
    del grants[name]
    _write_text(target, json.dumps(grants, indent=2, sort_keys=True) + "\n")
    return True


# --- secrets ----------------------------------------------------------------


@dataclass
class LaunchSecrets:
    """What a launcher resolved: values to hand on, and where each came from.

    ``sources`` maps each name to ``"1Password"``, or ``""`` when 1Password did
    not supply it. It never holds a value. ``notes`` says why 1Password could
    not supply a name, names only.
    """

    values: dict[str, str]
    sources: dict[str, str]
    notes: list[str] = field(default_factory=list)

    def summary(self) -> list[str]:
        lines = list(self.notes)
        for name in sorted(self.sources):
            lines.append(f"{name}: {self.sources[name] or 'not set'}")
        return lines


def _reading_notes(reading: Reading) -> list[str]:
    if reading.problem:
        return [f"1Password unavailable: {reading.problem}"]
    if reading.missing:
        return [f"not in 1Password: {', '.join(sorted(reading.missing))}"]
    return []


def resolve_launch_secrets(
    names: Iterable[str],
    *,
    onepassword: Optional[OnePassword] = None,
) -> LaunchSecrets:
    """The value of each secret in ``names``, for a launcher to hand on.

    Every value comes from 1Password. A variable of the same name in the
    launching shell is ignored, and so is any ``.env``. A name 1Password could
    not supply is returned empty, and the reason goes in ``notes``; nothing is
    raised, because the launcher still has to start the stack.
    """
    ordered = list(dict.fromkeys(names))
    reading = Reading()
    if ordered:
        client = onepassword if onepassword is not None else OnePassword()
        reading = client.read_many(ordered)
    values = {name: reading.values.get(name, "") for name in ordered}
    sources = {name: SOURCE_ONEPASSWORD if values[name] else "" for name in ordered}
    return LaunchSecrets(values=values, sources=sources, notes=_reading_notes(reading))


def desktop_secret_names() -> list[str]:
    """Every secret the desktop canvas resolves: what nodes declare, plus the platform pair."""
    aliases = {alias for names in SECRET_ALIASES.values() for alias in names}
    try:
        declared = set(declared_secret_names())
    except Exception:  # noqa: BLE001 — a broken node manifest must not stop startup
        declared = set()
    return sorted((declared | set(DESKTOP_SECRETS)) - aliases)


def load_desktop_environment(
    environ: Optional[MutableMapping[str, str]] = None,
    *,
    onepassword: Optional[OnePassword] = None,
) -> list[str]:
    """Put 1Password's secrets and this computer's folder grants into ``environ``.

    For the desktop, where no launcher stands between the operator and the
    canvas process. Does nothing when ``SAMDESK_SECRETS_DIR`` is set, because
    then a launcher already delivered them (the container).

    1Password is the only source. Any copy of these secrets (or of the
    1Password token) already in ``environ`` is removed first, so a stale shell
    variable can neither stand in for a secret nor survive a failed read: a
    name 1Password does not supply is unset. The service account token goes
    to ``op`` alone. Returns notes for the log, names only.
    """
    target = os.environ if environ is None else environ
    if (target.get(ENV_SECRETS_DIR) or "").strip():
        return []
    notes: list[str] = []
    names = desktop_secret_names()
    for name in (*names, *(a for n in names for a in SECRET_ALIASES.get(n, ())), ENV_TOKEN):
        target.pop(name, None)
    client = onepassword if onepassword is not None else OnePassword(env=target)
    reading = client.read_many(names)
    for name, value in sorted(reading.values.items()):
        target[name] = value
    if reading.values:
        notes.append(f"secrets from 1Password: {', '.join(sorted(reading.values))}")
    notes.extend(_reading_notes(reading))
    if not (target.get(ENV_FOLDERS) or "").strip():
        grants = read_host_folders(target)
        if grants:
            target[ENV_FOLDERS] = folders_to_json(grants)
            notes.append(f"folder grants: {', '.join(sorted(grants))}")
    return notes


def container_folders(
    grants: Mapping[str, FolderGrant],
) -> tuple[list[dict[str, Any]], str]:
    """Compose bind mounts for ``grants``, and the container's ``SAMDESK_FOLDERS``.

    Each grant is mounted at ``/resources/<name>``, read-only unless writable.
    """
    volumes: list[dict[str, Any]] = []
    inside: dict[str, FolderGrant] = {}
    for name, grant in sorted(grants.items()):
        target = f"{CONTAINER_FOLDERS_ROOT}/{name}"
        volumes.append(
            {
                "type": "bind",
                "source": grant.path.as_posix(),
                "target": target,
                "read_only": not grant.writable,
            }
        )
        inside[name] = FolderGrant(name=name, path=Path(target), writable=grant.writable)
    return volumes, folders_to_json(inside) if inside else ""
