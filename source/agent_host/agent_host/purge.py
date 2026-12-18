"""``python -m agent_host.purge <dir>``: empty a directory, run as the slot user.

Root hands the deletion to the user who owns the tree, so nothing the agent
planted (a symlink to ``/``, a directory it made unreadable) is followed or
trusted by a privileged process. Directories are made writable first; links are
unlinked, never entered. The directory itself is left for root to ``rmdir``.
"""

from __future__ import annotations

import os
import stat
import sys


def purge(path: str) -> int:
    failures = 0
    for name in os.listdir(path):
        child = os.path.join(path, name)
        try:
            mode = os.lstat(child).st_mode
            if stat.S_ISDIR(mode):
                os.chmod(child, 0o700)
                failures += purge(child)
                os.rmdir(child)
            else:
                os.unlink(child)
        except OSError:
            failures += 1
    return failures


def purge_owned(dirs: list) -> int:
    """Delete, in each shared directory (``/tmp`` and friends), the top-level entries this user owns.

    Run as the slot user, so it can touch nothing else; a link is unlinked, never entered.
    """
    me = os.getuid()
    failures = 0
    for base in dirs:
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            child = os.path.join(base, name)
            try:
                info = os.lstat(child)
                if info.st_uid != me:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    os.chmod(child, 0o700)
                    failures += purge(child)
                    os.rmdir(child)
                else:
                    os.unlink(child)
            except OSError:
                failures += 1
    return failures


def main(argv: list) -> int:
    if len(argv) >= 2 and argv[1] == "--shared":
        return 1 if purge_owned(argv[2:]) else 0
    if len(argv) != 2:
        return 2
    target = argv[1]
    if os.path.islink(target) or not os.path.isdir(target):
        return 2
    os.chmod(target, 0o700)
    return 1 if purge(target) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
