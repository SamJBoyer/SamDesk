"""Node secrets — the credentials a node declares and the Supervisor hands it.

A node that reads a credential ships ``secrets.yaml`` next to its entry-point
module, in the same flat format as ``parameters.yaml``::

    - GH_TOKEN  # opens issues on the cabled repo

The file holds names only. Values never appear in it, in a graph, on Redis,
or in a log. The policy is ``docs/robots/ROBOTS.md`` (Host secrets).

Values come from whoever launched SamDesk: a file named after the secret in
``SAMDESK_SECRETS_DIR`` (how the container receives them), else an
environment variable of that name. ``get_secret`` is the reader nodes use.

The Supervisor gives each back-end only what its ``BeSpec.secrets`` declares
(``scoped_env``). Front-ends share the canvas process, so for them the
declaration is a rule ``tests/test_secret_policy.py`` checks, not a wall.

Log handlers format through ``RedactingFormatter``, which replaces any secret
value this process can read with ``[redacted:NAME]``.
"""

from __future__ import annotations

import functools
import logging
import os
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from samdesk_contracts.parameters import read_name_list

SECRETS_FILENAME = "secrets.yaml"
ENV_SECRETS_DIR = "SAMDESK_SECRETS_DIR"

# Withheld from every back-end that does not declare them, even when no node does.
#
# OP_SERVICE_ACCOUNT_TOKEN opens the 1Password vault that holds all the others.
# Only the host's ``op`` calls use it (samdesk_contracts.onepassword); no node
# declares it, no back-end inherits it, and logs redact it if it is ever set.
PLATFORM_SECRETS = (
    "CURSOR_API_KEY",
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "AGENT_GH_TOKEN",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "REDIS_PASSWORD",
    "OP_SERVICE_ACCOUNT_TOKEN",
    # The server container only. The canvas container never receives these.
    "NGROK_AUTHTOKEN",
    "GITHUB_WEBHOOK_SECRET",
)

# Other spellings a declared name accepts, tried in order after the name itself.
SECRET_ALIASES: Mapping[str, tuple[str, ...]] = {"GH_TOKEN": ("GITHUB_TOKEN",)}

# Every variable the 1Password CLI reads starts with this. ``OP_SESSION_<id>``
# and ``OP_CONNECT_TOKEN`` are credentials whose names do not say so.
OP_PREFIX = "OP_"

_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
# Variables named like a credential are withheld unless declared, so an
# unrelated key in the operator's shell does not reach every back-end.
_CREDENTIAL = re.compile(
    r"(^|_)(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|PRIVATE_KEY|CREDENTIALS?)(_|$)"
)
# Shorter values are left alone: redacting "1" or "true" would garble logs.
_MIN_REDACTED_LEN = 8


def is_secret_name(name: str) -> bool:
    """Upper case letter first, then upper case letters, digits or ``_``."""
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
    return tuple(name for name in read_name_list(secrets_path(anchor)) if is_secret_name(name))


def declared_secret_names(root: Optional[Path] = None) -> frozenset[str]:
    """Every name some node in the tree declares, plus their aliases."""
    from samdesk_contracts.discovery import iter_node_manifests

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

    Tries ``SAMDESK_SECRETS_DIR/<name>``, then the variable ``name``, then
    each alias the same way. Surrounding whitespace is stripped, so a file
    with a trailing newline reads the same as the variable.
    """
    if not is_secret_name(name):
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
    anything named like a credential, every ``OP_*`` variable (the 1Password
    CLI's session, Connect, and config settings: ``OP_SESSION_*``,
    ``OP_CONNECT_HOST``, ``OP_BIOMETRIC_UNLOCK_ENABLED``...; one a node
    declares is set again below), and ``SAMDESK_SECRETS_DIR``. Each
    declared secret is then set under its own name from ``get_secret(name,
    base)``, so one that arrived as a file or under an alias still reaches the
    child as a plain variable.
    """
    wanted = tuple(name for name in declared if is_secret_name(name))
    withheld = {str(name).upper() for name in catalog} | set(wanted)
    for name in wanted:
        withheld.update(SECRET_ALIASES.get(name, ()))
    env = {
        key: value
        for key, value in base.items()
        if key.upper() != ENV_SECRETS_DIR
        and key.upper() not in withheld
        and not looks_like_credential(key)
        and not key.upper().startswith(OP_PREFIX)
    }
    for name in wanted:
        value = get_secret(name, base)
        if value:
            env[name] = value
    return env


@functools.lru_cache(maxsize=1)
def _redaction_names() -> tuple[str, ...]:
    try:
        catalog = declared_secret_names()
    except Exception:  # noqa: BLE001 — redaction must never stop a log line
        catalog = frozenset()
    names = set(PLATFORM_SECRETS) | set(catalog)
    for name in list(names):
        names.update(SECRET_ALIASES.get(name, ()))
    return tuple(sorted(names))


def secret_values(env: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """Every secret value this process can read, by name.

    Covers the platform secrets, every name a node declares, and their
    aliases. Values shorter than 8 characters are left out, because
    redacting them would garble ordinary text.
    """
    source = os.environ if env is None else env
    found: dict[str, str] = {}
    for name in _redaction_names():
        value = get_secret(name, source)
        if len(value) >= _MIN_REDACTED_LEN:
            found[name] = value
    return found


_values_cache: Optional[tuple[tuple[str, ...], dict[str, str]]] = None


def _live_secret_values() -> dict[str, str]:
    """``secret_values()``, recomputed only when the environment changes."""
    global _values_cache
    key = (os.environ.get(ENV_SECRETS_DIR, ""),) + tuple(
        os.environ.get(name, "") for name in _redaction_names()
    )
    if _values_cache is None or _values_cache[0] != key:
        _values_cache = (key, secret_values())
    return _values_cache[1]


def redact(text: str, values: Optional[Mapping[str, str]] = None) -> str:
    """``text`` with each secret value replaced by ``[redacted:NAME]``.

    ``values`` defaults to every secret this process can read.
    """
    found = _live_secret_values() if values is None else values
    if not text or not found:
        return text
    for name, value in sorted(found.items(), key=lambda item: len(item[1]), reverse=True):
        if len(value) >= _MIN_REDACTED_LEN and value in text:
            text = text.replace(value, f"[redacted:{name}]")
    return text


def redact_json(value: Any, values: Optional[Mapping[str, str]] = None) -> Any:
    """``value`` with every secret removed from each string in it, keys included.

    Call this on a structure *before* ``json.dumps``. After serializing, a
    secret holding a quote, a backslash, or a newline is spelled with escapes
    (``\\n``, ``\\"``) and ``redact(text)`` no longer finds it. Lists, tuples,
    and mappings are rebuilt; other leaves pass through unchanged.
    """
    found = _live_secret_values() if values is None else values
    if not found:
        return value
    if isinstance(value, str):
        return redact(value, found)
    if isinstance(value, Mapping):
        return {
            (redact(key, found) if isinstance(key, str) else key): redact_json(item, found)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_json(item, found) for item in value]
    return value


class RedactingFormatter(logging.Formatter):
    """A formatter whose output never holds a secret value this process can read.

    Wraps ``inner`` when given, otherwise formats with its own ``fmt``.
    Tracebacks are redacted too, since they are part of the formatted text.
    """

    def __init__(
        self,
        fmt: Optional[str] = None,
        datefmt: Optional[str] = None,
        style: str = "%",
        *,
        inner: Optional[logging.Formatter] = None,
    ) -> None:
        super().__init__(fmt, datefmt, style)  # type: ignore[arg-type]
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        text = self._inner.format(record) if self._inner else super().format(record)
        return redact(text)


def redact_log_handlers(logger: Optional[logging.Logger] = None) -> None:
    """Make every handler already on ``logger`` (the root by default) redact."""
    target = logger or logging.getLogger()
    for handler in target.handlers:
        if not isinstance(handler.formatter, RedactingFormatter):
            handler.setFormatter(
                RedactingFormatter(inner=handler.formatter or logging.Formatter())
            )
