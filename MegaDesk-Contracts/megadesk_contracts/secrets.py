"""Node secrets — the credentials a node declares and the Supervisor hands it.

A node that reads a credential ships ``secrets.yaml`` next to its entry-point
module, in the same flat format as ``parameters.yaml``::

    - GH_TOKEN  # opens issues on the cabled repo

The file holds names only. Values never appear in it, in a graph, on Redis,
or in a log. The policy is ``Docs/secrets.md``.

Values come from whoever launched MegaDesk: a file named after the secret in
``MEGADESK_SECRETS_DIR`` (how the container receives them), else an
environment variable of that name. ``get_secret`` is the reader nodes use.

The Supervisor gives each back-end only what its ``BeSpec.secrets`` declares
(``scoped_env``). Front-ends share the canvas process, so for them the
declaration is a rule ``tests/test_secret_policy.py`` checks, not a wall.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, Mapping, Optional

from megadesk_contracts.parameters import read_name_list

SECRETS_FILENAME = "secrets.yaml"
ENV_SECRETS_DIR = "MEGADESK_SECRETS_DIR"

# Withheld from every back-end that does not declare them, even when no node does.
PLATFORM_SECRETS = ("CURSOR_API_KEY", "GH_TOKEN", "GITHUB_TOKEN", "REDIS_PASSWORD")

# Other spellings a declared name accepts, tried in order after the name itself.
SECRET_ALIASES: Mapping[str, tuple[str, ...]] = {"GH_TOKEN": ("GITHUB_TOKEN",)}

_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
# Variables named like a credential are withheld unless declared, so an
# unrelated key in the operator's shell does not reach every back-end.
_CREDENTIAL = re.compile(
    r"(^|_)(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|PRIVATE_KEY|CREDENTIALS?)(_|$)"
)


def _is_name(name: str) -> bool:
    return bool(_NAME.match(str(name or "")))


def looks_like_credential(name: str) -> bool:
    """True for a platform secret or a variable named like one (``*_TOKEN``, ``*_API_KEY``…)."""
    key = str(name or "").upper()
    return key in PLATFORM_SECRETS or bool(_CREDENTIAL.search(key))


def secrets_path(anchor: str | os.PathLike[str]) -> Path:
    """``secrets.yaml`` beside ``anchor`` — a module file or its directory."""
    path = Path(anchor)
    directory = path if path.is_dir() else path.parent
    return directory / SECRETS_FILENAME


def load_secret_names(anchor: str | os.PathLike[str]) -> tuple[str, ...]:
    """Declared secret names in file order; empty when there is no file.

    A line that is not an env-var-shaped name is dropped.
    """
    return tuple(name for name in read_name_list(secrets_path(anchor)) if _is_name(name))


def declared_secret_names(root: Optional[Path] = None) -> frozenset[str]:
    """Every name some node in the tree declares, plus their aliases."""
    from megadesk_contracts.discovery import iter_node_manifests

    names: set[str] = set()
    for _entry, _module, directory in iter_node_manifests(root):
        for name in load_secret_names(directory):
            names.add(name)
            names.update(SECRET_ALIASES.get(name, ()))
    return frozenset(names)


def _read_secret_file(folder: str, name: str) -> str:
    try:
        return (Path(folder) / name).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def get_secret(name: str, env: Optional[Mapping[str, str]] = None) -> str:
    """The value of secret ``name``, or ``""`` when it is not set.

    Tries ``MEGADESK_SECRETS_DIR/<name>``, then the variable ``name``, then
    each alias the same way. Surrounding whitespace is stripped, so a file
    with a trailing newline reads the same as the variable.
    """
    if not _is_name(name):
        raise ValueError(f"not a secret name: {name!r}")
    source = os.environ if env is None else env
    folder = (source.get(ENV_SECRETS_DIR) or "").strip()
    for candidate in (name, *SECRET_ALIASES.get(name, ())):
        value = _read_secret_file(folder, candidate) if folder else ""
        if not value:
            value = (source.get(candidate) or "").strip()
        if value:
            return value
    return ""


def scoped_env(
    base: Mapping[str, str],
    declared: Iterable[str] = (),
    *,
    catalog: Iterable[str] = (),
) -> dict[str, str]:
    """``base`` for a child process that may see only the ``declared`` secrets.

    Withheld: names in ``catalog`` (what nodes declare), platform secrets and
    anything named like a credential, and ``MEGADESK_SECRETS_DIR``. Each
    declared secret is then set under its own name from ``get_secret(name,
    base)``, so one that arrived as a file or under an alias still reaches the
    child as a plain variable.
    """
    wanted = tuple(name for name in declared if _is_name(name))
    withheld = {str(name).upper() for name in catalog} | set(wanted)
    for name in wanted:
        withheld.update(SECRET_ALIASES.get(name, ()))
    env = {
        key: value
        for key, value in base.items()
        if key.upper() != ENV_SECRETS_DIR
        and key.upper() not in withheld
        and not looks_like_credential(key)
    }
    for name in wanted:
        value = get_secret(name, base)
        if value:
            env[name] = value
    return env
