"""1Password is where this computer's secrets live.

A secret named ``GH_TOKEN`` is the item ``GH_TOKEN`` in the ``SamDesk`` vault,
read with ``op read op://SamDesk/GH_TOKEN/credential``. Nothing else holds a
value: no store file travels with the repo, and no key file sits on disk.

Only the host calls ``op``. ``scripts/up.py`` and ``scripts/launch.py`` resolve
values here and hand them to compose as file secrets, and the desktop entry
resolves them into the canvas process. The container never sees the service
account token and cannot reach 1Password. Nodes never import this module; they
read values with :func:`samdesk_contracts.secrets.get_secret`.

How ``op`` signs in: one way only. The service account token lives in this
computer's OS keychain (service ``SamDesk``, account ``op-service-account-token``),
put there by ``python tools/scripts/secret_store.py set-token``. It is handed to
``op`` through the child's environment and nowhere else; it never enters this
process's environment, so no back-end can inherit it. ``op`` runs with every
``OP_*`` variable of the launching shell removed, so an ambient token, session,
or Connect server cannot stand in for it. With no keychain token, ``op`` is
never called: there is no desktop-app sign-in and no environment fallback.

Where a name's item lives: ``secrets.op.env`` in the worktree root maps a name
to an explicit ``op://`` reference (references are not secret and may be
committed). A name without a line uses the convention
``op://<vault>/<NAME>/<field>``, with ``<field>`` tried as ``credential`` then
``password``. ``SAMDESK_OP_VAULT`` changes the vault name.

Errors never hold a secret value. The policy is ``docs/robots/ROBOTS.md`` (Host secrets).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence

from samdesk_contracts.secrets import is_secret_name

ENV_TOKEN = "OP_SERVICE_ACCOUNT_TOKEN"
ENV_VAULT = "SAMDESK_OP_VAULT"
DEFAULT_VAULT = "SamDesk"
DEFAULT_FIELDS = ("credential", "password")
TEMPLATE_FILENAME = "secrets.op.env"
KEYCHAIN_SERVICE = "SamDesk"
KEYCHAIN_ACCOUNT = "op-service-account-token"
READ_TIMEOUT = 15.0
_PARALLEL_READS = 4

# Text in ``op``'s stderr that means no later read can work either.
_UNREACHABLE_HINTS = (
    "sign in",
    "signed in",
    "authoriz",
    "service account token",
    "invalid token",
    "unauthenticated",
    "session expired",
    "rate limit",
    "no accounts",
    "connect to 1password",
    "error initializing client",
    "decodesacredentials",
    "failed to deserialize",
)
_LOG_PREFIX = re.compile(r"^\[\w+\]\s+\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\s+")

Runner = Callable[[Sequence[str], Mapping[str, str], float], "subprocess.CompletedProcess[str]"]


class OnePasswordError(RuntimeError):
    """1Password could not be used. The message never holds a secret value."""


class OnePasswordUnavailable(OnePasswordError):
    """``op`` is missing, signed out, or silent: no other read will work."""


class SecretNotFound(OnePasswordError):
    """1Password answered, but has no such item or field."""


def reference(name: str, vault: str = DEFAULT_VAULT, field_name: str = DEFAULT_FIELDS[0]) -> str:
    """The conventional ``op://`` reference for secret ``name``."""
    return f"op://{vault}/{name}/{field_name}"


def template_path() -> Path:
    """``secrets.op.env`` in this checkout's root."""
    return Path(__file__).resolve().parents[2] / TEMPLATE_FILENAME


def read_template(path: Optional[Path] = None) -> dict[str, str]:
    """``NAME=op://…`` lines from the template. Anything else is skipped."""
    try:
        text = (path or template_path()).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    refs: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, _, ref = line.partition("=")
        ref = ref.split(" #", 1)[0].strip()
        if is_secret_name(name.strip()) and ref.startswith("op://"):
            refs[name.strip()] = ref
    return refs


# --- the service account token ---------------------------------------------


def _keyring():
    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError:
        return None
    return keyring


_TOKEN_BODY = re.compile(r"^[A-Za-z0-9+/_=-]{40,}$")


def token_problem(token: str) -> str:
    """Why ``token`` cannot be a service account token, or ``""`` when it looks like one.

    A shape check only, never a login: ``ops_`` then base64 text. It exists
    because ``op`` answers a damaged token with an error about decoding
    credentials, which reads as if every item were missing.
    """
    text = str(token or "")
    if not text:
        return ""
    if not text.startswith("ops_"):
        return "it does not start with ops_"
    if not _TOKEN_BODY.match(text[4:]):
        return "it is too short or holds characters a token never has (was it cut or altered when pasted?)"
    return ""


def keychain_token() -> Optional[str]:
    """The service account token in the OS keychain, or ``None``."""
    keyring = _keyring()
    if keyring is None:
        return None
    try:
        return (keyring.get_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT) or "").strip() or None
    except Exception:  # noqa: BLE001 — every backend raises its own type
        return None


def store_token(value: str) -> None:
    """Keep the service account token in the OS keychain."""
    token = str(value or "").strip()
    if not token:
        raise ValueError("a token cannot be empty; use clear-token to remove it")
    problem = token_problem(token)
    if problem:
        raise ValueError(f"that is not a service account token: {problem}. Nothing was saved")
    keyring = _keyring()
    if keyring is None:
        raise OnePasswordError("keyring is not installed; run: pip install -r requirements-host.txt")
    try:
        keyring.set_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, token)
    except Exception as exc:  # noqa: BLE001
        raise OnePasswordError(f"the OS keychain is unavailable: {type(exc).__name__}") from exc


def clear_token() -> bool:
    """Remove the keychain token. ``False`` when there was none."""
    keyring = _keyring()
    if keyring is None or keychain_token() is None:
        return False
    try:
        keyring.delete_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
    except Exception as exc:  # noqa: BLE001
        raise OnePasswordError(f"the OS keychain is unavailable: {type(exc).__name__}") from exc
    return True


# --- reading ----------------------------------------------------------------


def _run(args: Sequence[str], env: Mapping[str, str], timeout: float) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        list(args),
        env=dict(env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = _LOG_PREFIX.sub("", line.strip())
        if line:
            return line[:200]
    return "op failed without a message"


@dataclass
class Reading:
    """What :meth:`OnePassword.read_many` found.

    ``values`` holds what was read. ``missing`` maps a name 1Password answered
    for but does not have to the reason. ``problem`` is set when ``op`` itself
    was unusable, and then nothing was read.
    """

    values: dict[str, str] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)
    problem: str = ""


class OnePassword:
    """Reads SamDesk secrets with the 1Password CLI."""

    def __init__(
        self,
        *,
        vault: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        template: Optional[Mapping[str, str]] = None,
        binary: Optional[str] = None,
        runner: Optional[Runner] = None,
        timeout: float = READ_TIMEOUT,
        token: Optional[str] = None,
    ) -> None:
        # ``env`` supplies PATH and the like for ``op``; no ``OP_*`` variable in it is used.
        self._base = dict(os.environ if env is None else env)
        self.vault = (vault or self._base.get(ENV_VAULT) or DEFAULT_VAULT).strip()
        self.template = dict(read_template() if template is None else template)
        self.binary = binary or shutil.which("op")
        self.timeout = timeout
        self._runner: Runner = runner or _run
        # ``token`` is for tests; in use it is always the keychain's.
        self.token = (keychain_token() or "") if token is None else token.strip()
        self.token_source = "OS keychain" if self.token else ""
        self.token_problem = token_problem(self.token)

    def sign_in_problem(self) -> str:
        """Why ``op`` cannot be called at all (no token, or a damaged one), or ``""``."""
        if not self.token:
            return "no service account token; store it with: python tools/scripts/secret_store.py set-token"
        if self.token_problem:
            return (
                f"the service account token in the {self.token_source} is not usable "
                f"({self.token_problem}); store it again with: python tools/scripts/secret_store.py set-token"
            )
        return ""

    def refs(self, name: str) -> list[str]:
        """Every reference tried for ``name``, in order."""
        explicit = self.template.get(name)
        if explicit:
            return [explicit]
        return [reference(name, self.vault, f) for f in DEFAULT_FIELDS]

    def _child_env(self) -> dict[str, str]:
        """The shell's environment minus every ``OP_*`` variable, plus the keychain token."""
        env = {k: v for k, v in self._base.items() if not k.upper().startswith("OP_")}
        if self.token:
            env[ENV_TOKEN] = self.token
        return env

    def _read_ref(self, ref: str) -> str:
        if not self.binary:
            raise OnePasswordUnavailable("the 1Password CLI (op) is not on PATH")
        problem = self.sign_in_problem()
        if problem:
            raise OnePasswordUnavailable(problem)
        try:
            done = self._runner(
                [self.binary, "read", "--no-newline", ref], self._child_env(), self.timeout
            )
        except subprocess.TimeoutExpired as exc:
            raise OnePasswordUnavailable(
                "1Password did not answer in time (an approval prompt may be waiting)"
            ) from exc
        except OSError as exc:
            raise OnePasswordUnavailable(f"cannot run op: {exc.strerror or type(exc).__name__}") from exc
        if done.returncode == 0:
            value = (done.stdout or "").strip()
            if value:
                return value
            raise SecretNotFound(f"{ref} is empty")
        message = _first_line(done.stderr)
        if "decodesacredentials" in message.lower() or "failed to deserialize" in message.lower():
            raise OnePasswordUnavailable(
                "1Password rejected the service account token as damaged; "
                "store it again with: python tools/scripts/secret_store.py set-token"
            )
        if any(hint in message.lower() for hint in _UNREACHABLE_HINTS):
            raise OnePasswordUnavailable(message)
        raise SecretNotFound(message)

    def read(self, name: str) -> str:
        """The value of secret ``name``.

        Raises :class:`SecretNotFound` when 1Password has no usable item, and
        :class:`OnePasswordUnavailable` when ``op`` cannot be used at all.
        """
        if not is_secret_name(name):
            raise ValueError(f"not a secret name: {name!r}")
        last: Optional[SecretNotFound] = None
        for ref in self.refs(name):
            try:
                return self._read_ref(ref)
            except SecretNotFound as exc:
                last = exc
        raise SecretNotFound(f"{name}: {last}")

    def _attempt(self, name: str) -> tuple[str, str, str]:
        """``(value, missing_reason, problem)``; at most one is non-empty."""
        try:
            return self.read(name), "", ""
        except SecretNotFound as exc:
            return "", str(exc), ""
        except OnePasswordUnavailable as exc:
            return "", "", str(exc)

    def read_many(self, names: Iterable[str]) -> Reading:
        """Read each name. The first goes alone, so a signed-out ``op`` fails once, not N times."""
        todo = list(dict.fromkeys(names))
        result = Reading()
        if not todo:
            return result
        if not self.binary:
            result.problem = "the 1Password CLI (op) is not on PATH"
            return result
        result.problem = self.sign_in_problem()
        if result.problem:
            return result

        def take(name: str, outcome: tuple[str, str, str]) -> None:
            value, missing, problem = outcome
            if problem:
                result.problem = result.problem or problem
            elif missing:
                result.missing[name] = missing
            else:
                result.values[name] = value

        take(todo[0], self._attempt(todo[0]))
        rest = todo[1:]
        if result.problem or not rest:
            return result
        with ThreadPoolExecutor(max_workers=min(_PARALLEL_READS, len(rest))) as pool:
            for name, outcome in zip(rest, pool.map(self._attempt, rest)):
                take(name, outcome)
        if result.problem:
            result.values.clear()
            result.missing.clear()
        return result

    def version(self) -> str:
        """``op --version``, or ``""`` when ``op`` cannot run. It signs in to nothing."""
        if not self.binary:
            return ""
        try:
            done = self._runner([self.binary, "--version"], self._child_env(), 10.0)
        except (subprocess.TimeoutExpired, OSError):
            return ""
        return (done.stdout or "").strip() if done.returncode == 0 else ""
