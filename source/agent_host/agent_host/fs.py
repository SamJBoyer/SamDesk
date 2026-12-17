"""File helpers for a root process working next to untrusted users.

Root only ever creates things in directories that no slot user can write
(``/agent-work``, ``/agent-work/.home``, the control volume), with exclusive
creation, and hands them over with ``lchown``. Nothing here resolves a path
that a slot user could have swapped for a symlink.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Optional


def write_json_atomic(path: Path, value: Any, mode: int = 0o600) -> None:
    """Write through a temp file in the same directory, then rename over ``path``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: Path) -> Optional[dict]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def mkdir_exclusive(path: Path, uid: int, gid: int, mode: int = 0o700) -> None:
    """Create ``path`` (it must not exist) and give it to ``uid``.

    ``os.mkdir`` does not follow a final symlink and fails if the name exists, so
    a pre-planted link or directory is an error, not something root adopts.
    ``lchown`` and the mode are applied to the directory itself.
    """
    os.mkdir(path, mode)
    os.lchown(path, uid, gid)
    os.chmod(path, mode)


def write_file_for(path: Path, data: bytes, uid: int, gid: int, mode: int = 0o600) -> None:
    """Create a new file (``O_EXCL | O_NOFOLLOW``) owned by ``uid``."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        os.write(fd, data)
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
    finally:
        os.close(fd)


def remove_tree(path: Path) -> None:
    """Remove a root-owned tree. ``rmtree`` never follows symlinks."""
    shutil.rmtree(path, ignore_errors=True)
