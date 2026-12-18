"""File helpers for a root process working next to untrusted users.

Root only ever creates things in directories that no slot user can write
(``/agent-work``, ``/agent-work/.home``, the control volume), with exclusive
creation, and hands them over without following links. Every component of the
path is opened with ``O_NOFOLLOW`` and the final operation uses ``dir_fd``, so a
symlink planted at any level is an error, never something root writes through.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Optional

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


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
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def open_dir_nofollow(path: Path) -> int:
    """An fd for the directory ``path``, refusing a symlink at **any** component.

    Walks from ``/`` one name at a time with ``O_NOFOLLOW | O_DIRECTORY`` and
    ``dir_fd``. The caller closes the fd.
    """
    parts = [part for part in Path(path).parts if part not in ("/", "")]
    fd = os.open("/", _DIR_FLAGS)
    try:
        for part in parts:
            nxt = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def mkdir_exclusive(path: Path, uid: int, gid: int, mode: int = 0o700) -> None:
    """Create ``path`` (it must not exist) and give it to ``uid``, never following a link.

    The parent is opened without following any symlink; the directory is made
    with ``mkdir(dir_fd=)`` (an existing name, link or not, is ``FileExistsError``)
    and then opened ``O_NOFOLLOW`` so ``fchown`` and ``fchmod`` land on the
    directory itself.
    """
    path = Path(path)
    parent = open_dir_nofollow(path.parent)
    try:
        os.mkdir(path.name, mode, dir_fd=parent)
        child = os.open(path.name, _DIR_FLAGS, dir_fd=parent)
        try:
            os.fchown(child, uid, gid)
            os.fchmod(child, mode)
        finally:
            os.close(child)
    finally:
        os.close(parent)


def write_file_for(path: Path, data: bytes, uid: int, gid: int, mode: int = 0o600) -> None:
    """Create a new file owned by ``uid``; a link anywhere on the path is an error."""
    path = Path(path)
    parent = open_dir_nofollow(path.parent)
    try:
        fd = os.open(
            path.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
            mode,
            dir_fd=parent,
        )
        try:
            os.write(fd, data)
            os.fchown(fd, uid, gid)
            os.fchmod(fd, mode)
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def remove_tree(path: Path) -> None:
    """Remove a root-owned tree. ``rmtree`` never follows symlinks."""
    shutil.rmtree(path, ignore_errors=True)
