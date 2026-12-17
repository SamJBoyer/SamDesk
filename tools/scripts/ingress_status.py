"""Tell the operator whether the public entrance is up.

The entrance is the ``server`` compose service (``source/server/server.py``).
``up.py`` and ``launch.py`` start it with the rest of the stack. This module
only reports. The server writes the tunnel address, or the reason there is
none, to ``output/ingress/state.json``; ``reset`` clears the old file before a
start so a stale address is never reported as current.

A missing tunnel never stops the canvas. The report says why and moves on.
"""

from __future__ import annotations

import json
import time

from stack_env import REPO_ROOT, reserved_domain

STATE_FILE = REPO_ROOT / "output" / "ingress" / "state.json"
SERVER_CONTAINER = "samdesk-server"

_WAIT_S = 25.0
_POLL_S = 0.5
_GRACE_S = 5.0


def reset() -> None:
    """Forget the address from the last run."""
    STATE_FILE.unlink(missing_ok=True)


def read_state() -> dict[str, object]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def report(wait: float = _WAIT_S) -> list[str]:
    """Wait for the tunnel address and describe the entrance.

    Stops waiting early when the server says why there will not be one.
    """
    start = time.time()
    while True:
        state = read_state()
        url = str(state.get("public_url") or "").strip()
        error = str(state.get("error") or "").strip()
        elapsed = time.time() - start
        if url or elapsed >= wait:
            break
        # A failure can pass while ngrok retries, so give it a moment first.
        if error and elapsed >= _GRACE_S:
            break
        time.sleep(_POLL_S)
    if url:
        lines = [f"server up; public url {url}"]
        if not reserved_domain():
            lines.append("no reserved domain; this name changes when the server is recreated")
        return lines
    if not state:
        error = f"the server has not answered; see: docker logs {SERVER_CONTAINER}"
    return [f"public url not up; {error or f'see: docker logs {SERVER_CONTAINER}'}"]
