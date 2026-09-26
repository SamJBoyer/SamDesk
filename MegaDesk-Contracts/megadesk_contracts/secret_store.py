"""This computer's secret store: one encrypted file, one key per computer.

``secrets.age`` in the worktree root holds every secret value, encrypted with
age to each computer listed in ``secrets.recipients`` beside it. A computer's
private key lives in its OS keychain (Windows Credential Manager, macOS
Keychain, Secret Service), never in a file and never in the container.

Only the host opens the store. ``scripts/secret_store.py`` edits it, the
container launchers hand its values to compose as file secrets, and the
desktop entry loads it into the canvas process. Nodes never import this
module; they read values with :func:`megadesk_contracts.secrets.get_secret`.

The computer's config folder, outside the repo, holds its folder grants
(``folders.json``) and an optional ``config.json`` whose ``"store"`` points at
a store kept somewhere other than the worktree. The policy is
``Docs/secrets.md``.

Opening the store needs ``pyrage`` and ``keyring`` (``requirements-host.txt``).
The canvas image installs neither, so the container cannot open it.
"""

from __future__ import annotations

import importlib
import json
import os
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, MutableMapping, Optional, Protocol, Sequence

from megadesk_contracts.folders import (
    ENV_FOLDERS,
    FolderGrant,
    folders_to_json,
    is_folder_name,
    parse_folder_grants,
)
from megadesk_contracts.paths import resolve_worktree_root
from megadesk_contracts.secrets import ENV_SECRETS_DIR, get_secret, is_secret_name

STORE_FILENAME = "secrets.age"
RECIPIENTS_SUFFIX = ".recipients"
CONFIG_FILENAME = "config.json"
FOLDERS_FILENAME = "folders.json"
ENV_CONFIG_DIR = "MEGADESK_CONFIG_DIR"
KEYCHAIN_SERVICE = "MegaDesk"
KEYCHAIN_ACCOUNT = "age-identity"
# Where each folder grant is mounted inside the canvas container.
CONTAINER_FOLDERS_ROOT = "/resources"

_COMPUTER_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class StoreError(RuntimeError):
    """The store cannot be read or written. The message never holds a value."""


class StoreLocked(StoreError):
    """This computer has no key, or the store is not encrypted to it."""


def _require(module: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise StoreError(
            f"{module} is not installed; run: pip install -r requirements-host.txt"
        ) from exc


class Keychain(Protocol):
    """Where this computer keeps its age private key."""

    def get(self) -> Optional[str]: ...

    def set(self, value: str) -> None: ...


class OsKeychain:
    """The OS keychain, through ``keyring``."""

    def __init__(self, service: str = KEYCHAIN_SERVICE, account: str = KEYCHAIN_ACCOUNT) -> None:
        self.service = service
        self.account = account

    def get(self) -> Optional[str]:
        keyring = _require("keyring")
        try:
            return keyring.get_password(self.service, self.account) or None
        except Exception as exc:  # noqa: BLE001 — every backend raises its own type
            raise StoreError(f"the OS keychain is unavailable: {type(exc).__name__}") from exc

    def set(self, value: str) -> None:
        keyring = _require("keyring")
        try:
            keyring.set_password(self.service, self.account, value)
        except Exception as exc:  # noqa: BLE001
            raise StoreError(f"the OS keychain is unavailable: {type(exc).__name__}") from exc


def config_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    """This computer's MegaDesk config folder. ``MEGADESK_CONFIG_DIR`` overrides it.

    Windows uses ``%LOCALAPPDATA%`` rather than the roaming profile, because
    folder grants belong to one computer.
    """
    source = os.environ if env is None else env
    override = (source.get(ENV_CONFIG_DIR) or "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = source.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "MegaDesk"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "MegaDesk"
    base = source.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "megadesk"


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


def _own_worktree() -> Path:
    """The checkout this package was imported from, else the discovered worktree."""
    # Not discovery first: with another checkout's supervisor package installed,
    # it names that checkout, and the store would be written into the wrong repo.
    here = Path(__file__).resolve().parents[2]
    if (here / "MegaDesk-Canvas").is_dir():
        return here
    return resolve_worktree_root()


def store_path(env: Optional[Mapping[str, str]] = None) -> Path:
    """``config.json``'s ``"store"`` when set, else ``secrets.age`` in this checkout's root."""
    configured = str(_read_json(config_dir(env) / CONFIG_FILENAME).get("store") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return _own_worktree() / STORE_FILENAME


def set_store_path(path: Optional[Path], env: Optional[Mapping[str, str]] = None) -> None:
    """Point this computer at a store outside the worktree, or back at the default."""
    config_path = config_dir(env) / CONFIG_FILENAME
    config = _read_json(config_path)
    if path is None:
        config.pop("store", None)
    else:
        config["store"] = str(Path(path).expanduser().resolve())
    _write_text(config_path, json.dumps(config, indent=2, sort_keys=True) + "\n")


def this_computer_name() -> str:
    """A short, file-safe name for this computer."""
    name = _COMPUTER_NAME.sub("-", platform.node() or "").strip("-")
    return name or "this-computer"


@dataclass(frozen=True)
class Computer:
    """One computer that can open the store: a name and its age public key."""

    name: str
    key: str


def read_computers(path: Path) -> list[Computer]:
    """The recipients file: one ``age1…`` public key per line, then a name."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    computers: list[Computer] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key, _, name = line.partition(" ")
        if key.startswith("age1"):
            computers.append(Computer(name=name.strip() or key[:12], key=key))
    return computers


def write_computers(path: Path, computers: Sequence[Computer]) -> None:
    lines = [
        "# Computers that can open the secrets store beside this file.",
        "# One age public key per line, then the computer's name. Not secret.",
    ]
    lines.extend(f"{computer.key}  {computer.name}" for computer in computers)
    _write_text(path, "\n".join(lines) + "\n")


class SecretStore:
    """``secrets.age`` and its recipients file, opened with this computer's key."""

    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        keychain: Optional[Keychain] = None,
    ) -> None:
        self.path = Path(path) if path is not None else store_path()
        self.recipients_path = self.path.with_suffix(RECIPIENTS_SUFFIX)
        self.keychain: Keychain = keychain if keychain is not None else OsKeychain()

    def exists(self) -> bool:
        return self.path.is_file()

    def computers(self) -> list[Computer]:
        return read_computers(self.recipients_path)

    def _identity(self) -> Any:
        text = self.keychain.get()
        if not text:
            return None
        pyrage = _require("pyrage")
        try:
            return pyrage.x25519.Identity.from_str(text.strip())
        except Exception as exc:  # noqa: BLE001 — pyrage.IdentityError
            raise StoreError("the key in the OS keychain is not an age key") from exc

    def public_key(self) -> Optional[str]:
        """This computer's age public key, or ``None`` before it has one."""
        identity = self._identity()
        return str(identity.to_public()) if identity is not None else None

    def create_key(self) -> str:
        """Give this computer a key if it has none, and return its public key."""
        if self._identity() is None:
            pyrage = _require("pyrage")
            self.keychain.set(str(pyrage.x25519.Identity.generate()))
        key = self.public_key()
        assert key is not None
        return key

    def init(self, name: Optional[str] = None) -> str:
        """Give this computer a key and, when there is no store yet, an empty one for it.

        Returns this computer's public key.
        """
        key = self.create_key()
        if not self.exists():
            self.write({}, [Computer(name=name or this_computer_name(), key=key)])
        return key

    def can_open(self) -> bool:
        try:
            self.read()
        except StoreError:
            return False
        return True

    def read(self) -> dict[str, str]:
        """Every secret in the store, by name; empty when there is no store."""
        if not self.exists():
            return {}
        identity = self._identity()
        if identity is None:
            raise StoreLocked(
                "this computer has no key yet; run: python scripts/secret_store.py init"
            )
        pyrage = _require("pyrage")
        try:
            plain = pyrage.decrypt(self.path.read_bytes(), [identity])
        except OSError as exc:
            raise StoreError(f"cannot read {self.path.name}: {exc.strerror}") from exc
        except Exception as exc:  # noqa: BLE001 — pyrage.DecryptError
            raise StoreLocked(
                f"{self.path.name} is not encrypted to this computer; "
                "add it from a computer that can open the store"
            ) from exc
        try:
            payload = json.loads(plain.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise StoreError(f"{self.path.name} decrypted but is not a secrets file") from exc
        secrets = payload.get("secrets") if isinstance(payload, dict) else None
        if not isinstance(secrets, dict):
            raise StoreError(f"{self.path.name} decrypted but is not a secrets file")
        return {
            str(name): value
            for name, value in secrets.items()
            if is_secret_name(str(name)) and isinstance(value, str) and value
        }

    def write(
        self,
        values: Mapping[str, str],
        computers: Optional[Sequence[Computer]] = None,
    ) -> None:
        """Encrypt ``values`` to ``computers`` (default: the current recipients)."""
        chosen = list(self.computers() if computers is None else computers)
        if not chosen:
            raise StoreError("no computer could open the store; add one first")
        pyrage = _require("pyrage")
        recipients = []
        for computer in chosen:
            try:
                recipients.append(pyrage.x25519.Recipient.from_str(computer.key))
            except Exception as exc:  # noqa: BLE001 — pyrage.RecipientError
                raise StoreError(f"{computer.name} has an invalid age public key") from exc
        clean = {name: values[name] for name in sorted(values) if is_secret_name(name)}
        payload = json.dumps({"version": 1, "secrets": clean}, indent=2).encode("utf-8")
        data = pyrage.encrypt(payload, recipients, armored=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(self.path)
        write_computers(self.recipients_path, chosen)

    def set(self, name: str, value: str) -> None:
        if not is_secret_name(name):
            raise ValueError(f"not a secret name: {name!r}")
        text = str(value or "").strip()
        if not text:
            raise ValueError("a secret cannot be empty; use unset to remove it")
        values = self.read()
        values[name] = text
        self.write(values)

    def unset(self, name: str) -> bool:
        values = self.read()
        if name not in values:
            return False
        del values[name]
        self.write(values)
        return True

    def add_computer(self, name: str, key: str) -> None:
        """Let another computer open the store. This computer must be able to open it."""
        pyrage = _require("pyrage")
        key = key.strip()
        try:
            pyrage.x25519.Recipient.from_str(key)
        except Exception as exc:  # noqa: BLE001
            raise StoreError("that is not an age public key (age1…)") from exc
        label = _COMPUTER_NAME.sub("-", name).strip("-") or key[:12]
        values = self.read()
        kept = [c for c in self.computers() if c.name != label and c.key != key]
        self.write(values, [*kept, Computer(name=label, key=key)])

    def remove_computer(self, name: str) -> bool:
        """Stop re-encrypting to ``name``. Old copies of the file still open with its key."""
        computers = self.computers()
        kept = [c for c in computers if c.name != name]
        if len(kept) == len(computers):
            return False
        values = self.read()
        self.write(values, kept)
        return True


def read_env_file(path: Path) -> dict[str, str]:
    """``KEY=VALUE`` lines from a ``.env`` file. Comments and blank lines are skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key.strip()] = value
    return values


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


@dataclass
class LaunchSecrets:
    """What a launcher resolved: values to hand on, and where each came from.

    ``sources`` maps each name to ``"environment"``, the store's file name,
    ``".env"``, or ``""`` when nothing set it. It never holds a value.
    """

    values: dict[str, str]
    sources: dict[str, str]
    store_note: str = ""

    def summary(self) -> list[str]:
        lines = [self.store_note] if self.store_note else []
        for name in sorted(self.sources):
            lines.append(f"{name}: {self.sources[name] or 'not set'}")
        return lines


def resolve_launch_secrets(
    names: Iterable[str],
    *,
    env: Optional[Mapping[str, str]] = None,
    store: Optional[SecretStore] = None,
    dotenv: Optional[Path] = None,
) -> LaunchSecrets:
    """The value of each secret in ``names``, for a launcher to hand on.

    The launching environment wins, so a one-off override needs no edit.
    Then the store, then ``dotenv`` (the legacy ``.env``). Aliases count:
    ``GITHUB_TOKEN`` fills ``GH_TOKEN``. A store this computer cannot open is
    reported in ``store_note`` and skipped, never raised.
    """
    source = dict(os.environ if env is None else env)
    source.pop(ENV_SECRETS_DIR, None)
    chosen = store if store is not None else SecretStore()
    stored: dict[str, str] = {}
    note = ""
    try:
        stored = chosen.read()
        if not chosen.exists():
            note = f"no {chosen.path.name} yet; run: python scripts/secret_store.py init"
    except StoreError as exc:
        note = f"{chosen.path.name} not opened: {exc}"
    legacy = read_env_file(dotenv) if dotenv is not None else {}

    values: dict[str, str] = {}
    sources: dict[str, str] = {}
    for name in names:
        value, origin = get_secret(name, source), "environment"
        if not value:
            value, origin = get_secret(name, stored), chosen.path.name
        if not value:
            value, origin = get_secret(name, legacy), ".env"
        if not value:
            origin = ""
        values[name] = value
        sources[name] = origin
    return LaunchSecrets(values=values, sources=sources, store_note=note)


def load_desktop_environment(
    environ: Optional[MutableMapping[str, str]] = None,
    *,
    store: Optional[SecretStore] = None,
) -> list[str]:
    """Put the store's secrets and this computer's folder grants into ``environ``.

    For the desktop, where no launcher stands between the operator and the
    canvas process. Does nothing when ``MEGADESK_SECRETS_DIR`` is set, because
    then a launcher already delivered them (the container). A variable that
    is already set wins. Returns notes for the log, names only.
    """
    target = os.environ if environ is None else environ
    if (target.get(ENV_SECRETS_DIR) or "").strip():
        return []
    chosen = store if store is not None else SecretStore()
    notes: list[str] = []
    try:
        stored = chosen.read()
    except StoreError as exc:
        stored = {}
        notes.append(f"{chosen.path.name} not opened: {exc}")
    loaded = []
    for name, value in sorted(stored.items()):
        if not get_secret(name, target):
            target[name] = value
            loaded.append(name)
    if loaded:
        notes.append(f"secrets from {chosen.path.name}: {', '.join(loaded)}")
    if not (target.get(ENV_FOLDERS) or "").strip():
        grants = read_host_folders(target)
        if grants:
            target[ENV_FOLDERS] = folders_to_json(grants)
            notes.append(f"folder grants: {', '.join(sorted(grants))}")
    return notes


def container_folders(
    grants: Mapping[str, FolderGrant],
) -> tuple[list[dict[str, Any]], str]:
    """Compose bind mounts for ``grants``, and the container's ``MEGADESK_FOLDERS``.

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
