"""What the host hands the canvas container when a launcher starts it.

Secrets go to compose as environment-sourced file secrets: compose writes each
into ``/run/secrets/<NAME>`` inside the container, and ``docker inspect``
shows neither the value nor a mount. Every name in ``COMPOSE_SECRETS`` is set,
empty when unknown, because compose refuses to start a service whose secret
variable is unset.

Folder grants become bind mounts at ``/resources/<name>`` in a per-computer
override file, outside the repo, with ``SAMDESK_FOLDERS`` pointing at the
mount points.

Used by ``up.py`` and ``launch.py``. Policy: docs/humans/secrets.md.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = REPO_ROOT / "source"
COMPOSE_FILE = SOURCE_ROOT / "docker-compose.yml"
OVERRIDE_FILENAME = "compose.override.json"

# The canvas service's secrets in docker-compose.yml, in the same order.
COMPOSE_SECRETS = ("CURSOR_API_KEY", "GH_TOKEN")

_contracts = str(SOURCE_ROOT / "SamDesk-Contracts")
if _contracts not in sys.path:
    sys.path.insert(0, _contracts)

from samdesk_contracts.folders import ENV_FOLDERS  # noqa: E402
from samdesk_contracts.onepassword import ENV_TOKEN  # noqa: E402
from samdesk_contracts.secret_store import (  # noqa: E402
    config_dir,
    container_folders,
    read_host_folders,
    resolve_launch_secrets,
)


def override_path() -> Path:
    return config_dir() / OVERRIDE_FILENAME


def write_override() -> Path | None:
    """Write this computer's folder mounts for compose; ``None`` when it grants none."""
    target = override_path()
    volumes, folders_json = container_folders(read_host_folders())
    if not volumes:
        target.unlink(missing_ok=True)
        return None
    override = {
        "services": {
            "canvas": {
                "volumes": volumes,
                "environment": {ENV_FOLDERS: folders_json},
            }
        }
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(override, indent=2) + "\n", encoding="utf-8")
    return target


def compose_files() -> list[str]:
    """``-f`` arguments: the repo compose file, then this computer's override if any."""
    args = ["-f", str(COMPOSE_FILE)]
    override = write_override()
    if override is not None:
        args += ["-f", str(override)]
    return args


def compose_env() -> tuple[dict[str, str], list[str]]:
    """Environment for ``docker compose``, and lines telling the operator where each secret came from."""
    resolved = resolve_launch_secrets(COMPOSE_SECRETS)
    env = os.environ.copy()
    # Compose reads each secret from this environment, and a name 1Password lacks
    # must come out empty, not as whatever the shell happened to hold.
    env.update(resolved.values)
    env.pop(ENV_TOKEN, None)
    return env, resolved.summary()
