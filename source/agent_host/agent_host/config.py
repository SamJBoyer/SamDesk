"""Settings of the agent-host runner. Everything has a default for the image;
tests build a ``Config`` with temporary directories and their own slot users."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

ORDER_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# A branch name as the runner will accept it: no leading dash (an option), no
# whitespace or shell characters, no ``..``.
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
SESSION_ID = re.compile(r"^[0-9a-fA-F-]{36}$")
GITHUB_URL = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?(?:\.git)?/?$")

# The only variables the Claude process gets. ANTHROPIC_API_KEY and
# ANTHROPIC_AUTH_TOKEN are deliberately not here: the CLI prefers an API key to
# the OAuth token and would bill the API instead of the subscription. ``GH_TOKEN``
# holds the value of the ``AGENT_GH_TOKEN`` secret (a token of its own, limited to
# the target repositories), not the canvas's token.
CHILD_ENV_NAMES = (
    "CLAUDE_CODE_OAUTH_TOKEN",
    "GH_TOKEN",
    "HOME",
    "PATH",
    "GIT_TERMINAL_PROMPT",
    "TMPDIR",
)
# The two secret files in agent-host's /run/secrets.
SECRET_OAUTH = "CLAUDE_CODE_OAUTH_TOKEN"
SECRET_GH = "AGENT_GH_TOKEN"
SHARED_TMP_DIRS = ("/tmp", "/var/tmp", "/dev/shm")
# RLIMIT_NPROC per slot user. Four slots plus the runner and its threads must fit
# under the container's ``pids_limit`` (4096 in compose): 4 * 768 = 3072.
NPROC_PER_SLOT = 768
# A reservation file (``agent-control/reserved/<slot>``) older than this is stale.
RESERVATION_TTL_SEC = 600.0
DEFAULT_PATH = "/usr/local/bin:/usr/bin:/bin"

SLOT_UID_BASE = 1100  # agent1 is 1101
MAX_SLOTS = 4


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass
class Config:
    control: Path = Path(os.environ.get("AGENT_CONTROL", "/agent-control"))
    work: Path = Path(os.environ.get("AGENT_WORK", "/agent-work"))
    secrets: Path = Path(os.environ.get("AGENT_SECRETS", "/run/secrets"))
    claude_bin: str = os.environ.get("AGENT_CLAUDE_BIN", "claude")
    # ``(uid, gid)`` per slot, index 0 is slot 1.
    slots: list = field(default_factory=list)
    path: str = DEFAULT_PATH
    poll_sec: float = 0.5
    heartbeat_sec: float = 5.0
    term_grace_sec: float = 3.0
    kill_timeout_sec: float = 10.0
    retain_hours: float = _env_float("RETAIN_HOURS", 24.0)
    keep_runs_days: float = 7.0
    cleanup_sec: float = 60.0
    events_max_bytes: int = 64 * 1024 * 1024
    line_max_bytes: int = 256 * 1024
    stderr_max_bytes: int = 256 * 1024
    clone_timeout_sec: float = 300.0
    picture_timeout_sec: float = 20.0
    picture_max_bytes: int = 10 * 1024 * 1024
    # Tests clone from local paths; production accepts https://github.com only.
    allow_local_repos: bool = False
    # Tests run without NET_ADMIN. Production fails closed.
    require_firewall: bool = True
    # Processes one slot user may have (RLIMIT_NPROC, via ``prlimit``); 0 means no limit.
    nproc_limit: int = NPROC_PER_SLOT
    # All of a run's pictures together.
    picture_budget_sec: float = 30.0
    picture_total_bytes: int = 30 * 1024 * 1024
    shared_tmp_dirs: tuple = SHARED_TMP_DIRS
    # Appended to each run's .gitconfig. Tests use it for ``safe.directory``.
    gitconfig_extra: str = ""
    # Where slot users import ``agent_host.purge`` from (they may not read the checkout).
    package_path: str = str(Path(__file__).resolve().parents[1])

    def __post_init__(self) -> None:
        self.control = Path(self.control)
        self.work = Path(self.work)
        self.secrets = Path(self.secrets)
        if not self.slots:
            self.slots = slot_users()


def slot_users(count: int = MAX_SLOTS) -> list:
    """``agent1``..``agentN`` as ``(uid, gid)``. Missing users are an install error."""
    import pwd

    out = []
    for n in range(1, count + 1):
        entry = pwd.getpwnam(f"agent{n}")
        out.append((entry.pw_uid, entry.pw_gid))
    return out
