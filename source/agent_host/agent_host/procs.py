"""Processes of a slot user: find them all, kill them all, run something as one."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Mapping, Optional, Sequence


def _owned_by(pid_dir: Path, uid: int) -> bool:
    """True when any of the real, effective, saved or fs uid of the process is ``uid``.

    A zombie (exited, not yet reaped) does not count: it runs nothing.
    """
    try:
        text = (pid_dir / "status").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    state = ""
    uids: list[str] = []
    for line in text.splitlines():
        if line.startswith("State:"):
            state = line.split(":", 1)[1].strip()[:1]
        elif line.startswith("Uid:"):
            uids = line.split(":", 1)[1].split()
    if state in {"Z", "X"}:
        return False
    return str(uid) in uids


def uid_pids(uid: int, proc: Path = Path("/proc")) -> list[int]:
    """Every live process of ``uid``, whatever its session or process group."""
    found = []
    try:
        entries = list(proc.iterdir())
    except OSError:
        return found
    for entry in entries:
        if entry.name.isdigit() and _owned_by(entry, uid):
            found.append(int(entry.name))
    return found


def check_killable(uid: int) -> None:
    """Refuse the uids a mistake could make fatal: root, system users, ourselves."""
    if uid < 1000 or uid == os.getuid() or uid == os.geteuid():
        raise ValueError(f"refusing to kill every process of uid {uid}")


def kill_uid(uid: int, *, term_grace: float = 0.0, timeout: float = 10.0) -> bool:
    """SIGKILL every process of ``uid`` (``kill -KILL -1`` as that user, by scanning ``/proc``).

    Optionally SIGTERM first and wait up to ``term_grace``. Returns True only
    once a rescan found none twice in a row, which also catches a process that
    forked while the first scan ran. A ``setsid`` or double fork does not help:
    the match is the uid, not the group.
    """
    check_killable(uid)
    deadline = time.monotonic() + timeout
    if term_grace > 0:
        for pid in uid_pids(uid):
            _signal(pid, signal.SIGTERM)
        limit = time.monotonic() + term_grace
        while time.monotonic() < limit and uid_pids(uid):
            time.sleep(0.05)
    clean = 0
    while time.monotonic() < deadline:
        pids = uid_pids(uid)
        if not pids:
            clean += 1
            if clean >= 2:
                return True
            time.sleep(0.05)
            continue
        clean = 0
        for pid in pids:
            _signal(pid, signal.SIGKILL)
        time.sleep(0.05)
    return not uid_pids(uid)


def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def run_as(
    uid: int,
    gid: int,
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: Optional[str] = None,
    timeout: float = 300.0,
    stdin=subprocess.DEVNULL,
) -> subprocess.CompletedProcess:
    """Run a command as the slot user, no groups, no shell, an explicit environment."""
    return subprocess.run(
        list(argv),
        cwd=cwd,
        env=dict(env),
        stdin=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        user=uid,
        group=gid,
        extra_groups=[],
        close_fds=True,
    )
