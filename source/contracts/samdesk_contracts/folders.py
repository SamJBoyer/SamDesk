"""Folder grants — the local folders this computer lets nodes use, by name.

Graphs, cables, and Redis carry a folder's name (``notes``), never its path.
The name resolves on the computer that runs the node, so a graph moves between
machines, and between the desktop and the container, unchanged. The policy is
``docs/robots/ROBOTS.md`` (Host secrets).

The launcher publishes this computer's grants as a JSON object in
``SAMDESK_FOLDERS``::

    {"notes": {"path": "C:/Users/me/Notes", "writable": true},
     "inbox": "D:/Inbox"}

A bare string is a read-only grant. In the container the path is the mount
point, not the host path.

``FolderGrant.within`` is how a relative path becomes a real one. It refuses
anything that would leave the granted folder.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

ENV_FOLDERS = "SAMDESK_FOLDERS"

# Short enough to show on a node, safe as a mount directory name.
_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class FolderNotGranted(LookupError):
    """The name is not a folder this computer grants."""

    def __init__(self, name: str) -> None:
        super().__init__(f"folder {name!r} is not granted on this computer")
        self.name = name


class FolderEscape(ValueError):
    """A path under a grant resolved outside it."""


@dataclass(frozen=True)
class FolderGrant:
    name: str
    path: Path
    writable: bool = False

    def within(self, *parts: str, write: bool = False) -> Path:
        """``path / parts``, resolved, or raise if it leaves this folder.

        ``write=True`` also raises ``PermissionError`` on a read-only grant.
        Symlinks are followed before the check, so a link out of the folder
        counts as leaving it.
        """
        if write and not self.writable:
            raise PermissionError(f"folder {self.name!r} is read-only")
        root = self.path.resolve()
        target = root.joinpath(*parts).resolve()
        if target != root and root not in target.parents:
            raise FolderEscape(f"path leaves folder {self.name!r}")
        return target


def is_folder_name(name: str) -> bool:
    """Lower case letter first, then letters, digits, ``-`` or ``_``; at most 32."""
    return bool(_NAME.match(str(name or "")))


def _grant(name: str, entry: Any) -> Optional[FolderGrant]:
    if not is_folder_name(name):
        return None
    if isinstance(entry, str):
        raw, writable = entry, False
    elif isinstance(entry, Mapping):
        raw, writable = entry.get("path"), entry.get("writable") is True
    else:
        return None
    if not isinstance(raw, str) or not raw.strip():
        return None
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        return None
    return FolderGrant(name=name, path=path, writable=writable)


def parse_folder_grants(decoded: Any) -> dict[str, FolderGrant]:
    """Grants from a decoded ``SAMDESK_FOLDERS``-shaped object, by name.

    A malformed entry is skipped rather than raised. Relative paths are
    skipped: they would depend on whichever directory the reader runs in.
    """
    if not isinstance(decoded, Mapping):
        return {}
    grants: dict[str, FolderGrant] = {}
    for name, entry in decoded.items():
        grant = _grant(str(name), entry)
        if grant is not None:
            grants[grant.name] = grant
    return grants


def folders_to_json(grants: Mapping[str, FolderGrant]) -> str:
    """The ``SAMDESK_FOLDERS`` value for ``grants``."""
    return json.dumps(
        {
            name: {"path": grant.path.as_posix(), "writable": grant.writable}
            for name, grant in sorted(grants.items())
        },
        sort_keys=True,
    )


def folder_grants(env: Optional[Mapping[str, str]] = None) -> dict[str, FolderGrant]:
    """This computer's grants by name.

    A malformed variable is read as no grants rather than raised, because
    this sits on node start-up.
    """
    source = os.environ if env is None else env
    text = (source.get(ENV_FOLDERS) or "").strip()
    if not text:
        return {}
    try:
        decoded = json.loads(text)
    except ValueError:
        return {}
    return parse_folder_grants(decoded)


def resolve_folder(name: str, env: Optional[Mapping[str, str]] = None) -> FolderGrant:
    """The grant called ``name``, or raise ``FolderNotGranted``."""
    key = str(name or "").strip()
    grant = folder_grants(env).get(key)
    if grant is None:
        raise FolderNotGranted(key)
    return grant
