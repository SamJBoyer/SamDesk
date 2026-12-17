"""The per-order workspace: who runs, with what environment, and how to tell a pid is ours.

Nothing here knows about Redis or GitHub's REST API. ``child_env`` is the one
place the Claude process environment is built, from scratch, so what the CLI can
see is exactly the four names below and nothing inherited.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

from samdesk_contracts.secrets import redact

try:  # POSIX only; the image is Linux. Off POSIX the child runs as this user.
    import pwd
except ImportError:  # pragma: no cover
    pwd = None  # type: ignore[assignment]

log = logging.getLogger("ClaudeCodeFactory.workspace")

AGENT_USER = "agent"
DEFAULT_PATH = "/usr/local/bin:/usr/bin:/bin"
STATE_DIR = ".samdesk"
STATE_FILE = "run.json"
EVENTS_FILE = "events.jsonl"
STDERR_FILE = "stderr.log"
PROMPT_FILE = "prompt.txt"
PICTURES_DIR = "pictures"
HOMES_DIR = ".home"
GIT_TIMEOUT_SEC = 300

# The only variables the Claude process gets. ANTHROPIC_API_KEY and
# ANTHROPIC_AUTH_TOKEN are deliberately not here: the CLI prefers an API key
# over the OAuth token, which would bill the API instead of the subscription.
CHILD_ENV_NAMES = (
    "CLAUDE_CODE_OAUTH_TOKEN",
    "GH_TOKEN",
    "HOME",
    "PATH",
    "GIT_TERMINAL_PROMPT",
)

GITCONFIG = """[user]
\tname = SamDesk Claude Code
\temail = claude-code@users.noreply.github.com
[credential "https://github.com"]
\thelper =
\thelper = !gh auth git-credential
[advice]
\tdetachedHead = false
"""


def child_env(
    *, home: str, oauth_token: str, gh_token: str, path: str = DEFAULT_PATH
) -> dict[str, str]:
    """The explicit environment of the Claude process and of its git calls."""
    return {
        "CLAUDE_CODE_OAUTH_TOKEN": oauth_token,
        "GH_TOKEN": gh_token,
        "HOME": home,
        "PATH": path,
        "GIT_TERMINAL_PROMPT": "0",
    }


def agent_identity() -> Optional[tuple[int, int]]:
    """``(uid, gid)`` of ``agent`` when this process is root, else ``None``.

    Not root means the child runs as whoever this process is (a developer's
    shell, a test). Root with no ``agent`` user is a broken image: ``KeyError``.
    """
    if pwd is None or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    entry = pwd.getpwnam(AGENT_USER)
    return entry.pw_uid, entry.pw_gid


def spawn_identity() -> dict[str, Any]:
    """``Popen`` keywords that drop root to ``agent``; empty when not root."""
    who = agent_identity()
    if who is None:
        return {}
    return {"user": who[0], "group": who[1], "extra_groups": []}


def give_to_agent(path: Path) -> None:
    """Hand a directory to ``agent`` when running as root. A no-op otherwise."""
    who = agent_identity()
    if who is not None:
        os.chown(path, who[0], who[1])


def scrub(text: str, *secrets: str) -> str:
    """``text`` with secret values (given, and any this process can read) removed."""
    out = redact(str(text or ""))
    for value in secrets:
        if value:
            out = out.replace(value, "***")
    return out


def git(
    args: list[str],
    *,
    cwd: Optional[Path],
    env: Mapping[str, str],
    secrets: tuple[str, ...] = (),
    timeout: float = GIT_TIMEOUT_SEC,
) -> subprocess.CompletedProcess:
    """One git call as the agent user. Never raises for a nonzero exit."""
    cmd = ["git", *args]
    try:
        done = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=dict(env),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            **spawn_identity(),
        )
    except FileNotFoundError as exc:
        raise GitFailure("git is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitFailure(f"git {args[0]} timed out after {timeout:g}s") from exc
    done.stdout = scrub(done.stdout, *secrets)
    done.stderr = scrub(done.stderr, *secrets)
    return done


class GitFailure(RuntimeError):
    """git could not run at all (missing, or timed out)."""


def git_text(
    args: list[str],
    *,
    cwd: Optional[Path],
    env: Mapping[str, str],
    secrets: tuple[str, ...] = (),
) -> str:
    """stdout of a git call that must succeed; ``GitFailure`` carries stderr."""
    done = git(args, cwd=cwd, env=env, secrets=secrets)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or f"exit {done.returncode}").strip()
        raise GitFailure(f"git {args[0]} failed: {detail}")
    return done.stdout.strip()


# --- liveness -------------------------------------------------------------


def proc_start_ticks(pid: int) -> str:
    """The process start time from ``/proc`` (a pid-reuse guard), ``""`` off Linux."""
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = raw.rsplit(")", 1)[-1].split()
    # tail[0] is the state, field 22 (starttime) is tail[19].
    return tail[19] if len(tail) > 19 else ""


def _proc_state(pid: int) -> str:
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = raw.rsplit(")", 1)[-1].split()
    return tail[0] if tail else ""


def pid_alive(pid: int, start: str = "") -> bool:
    """True while ``pid`` is a live process, and the same one that was recorded.

    A zombie (exited, not yet reaped) is not alive. ``start`` is the value
    ``proc_start_ticks`` returned when the process was launched; a different one
    means the pid has been reused.
    """
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    if _proc_state(pid) in {"Z", "X"}:
        return False
    if start:
        now = proc_start_ticks(pid)
        if now and now != start:
            return False
    return True


def group_has_members(pgid: int) -> bool:
    """True while any process is in process group ``pgid`` (Linux ``/proc``).

    A signal to a group id is only safe when the group still exists: with no
    member left the id may belong to an unrelated process by now. Off Linux there
    is no way to tell, so the answer is ``False`` and nothing is signalled.
    """
    root = Path("/proc")
    if not root.is_dir() or pgid <= 1:
        return False
    for entry in root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        tail = raw.rsplit(")", 1)[-1].split()
        # tail[0] state, tail[1] ppid, tail[2] pgrp
        if len(tail) > 2 and tail[2] == str(pgid) and tail[0] not in {"Z", "X"}:
            return True
    return False


# --- run state ------------------------------------------------------------


def state_dir(workspace: Path) -> Path:
    return Path(workspace) / STATE_DIR


def state_path(workspace: Path) -> Path:
    return state_dir(workspace) / STATE_FILE


def load_state(workspace: Path) -> Optional[dict[str, Any]]:
    try:
        raw = state_path(workspace).read_text(encoding="utf-8")
        value = json.loads(raw)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def save_state(workspace: Path, state: Mapping[str, Any]) -> None:
    """Write ``run.json`` through a temp file so a crash leaves the old one."""
    folder = state_dir(workspace)
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="run.", suffix=".tmp", dir=str(folder))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(dict(state), handle, sort_keys=True)
        os.replace(tmp, state_path(workspace))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
