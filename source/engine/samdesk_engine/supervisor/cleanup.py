"""Clear what an Engine that died uncleanly left in Redis and on this host.

Runs once, right after this Engine takes the Supervisor lock. Holding the lock
means no other Supervisor is alive on this Redis, so every ``RUNNINGNODES``
hash and every ``NODEHB`` heartbeat belongs to a dead generation. Back-ends are
not adopted: each one is asked to stop, its keys are dropped, and the graph
launches fresh ones.

Two halves:

* ``sweep_stale_keys`` is quick Redis work done before ``Supervisor.start``
  returns, so the board's launch check at graph load does not see a dead
  generation's nodes as running.
* ``reap_orphans`` waits for the swept processes on this host to exit and
  force-stops the ones that do not. It runs on the Supervisor thread before
  the stream consumer reads its first launch.

A pid is killed only when it is proven to be that node on this host: the
``RUNNINGNODES`` hash names this host, and the node's own heartbeat (a few
seconds old at most) reports that pid. Anything else only gets the shutdown
flag, which a running ``NodeRuntime`` obeys within one heartbeat.

Graph runners (``sweep_runner_keys``) are treated the same way through
``RUNNER:HB:*``, except that a runner has no shutdown flag: a live pid on this
host is killed at once, and ``RUNNER:STATE:*``, ``RUNNER:MEMBER:*`` and
``RUNNER:GRAPHS`` are deleted with the heartbeats.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Callable, Iterable

from samdesk_contracts.node_runtime import (
    NODE_HEARTBEAT_PREFIX,
    heartbeat_key,
    pid_is_alive,
    request_shutdown,
)
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.supervisor_client import RUNNINGNODES_PREFIX, running_nodes_key

from samdesk_engine.supervisor.process_registry import kill_pid_tree
from samdesk_engine.supervisor.redis_bus import this_host

log = logging.getLogger("samdesk.supervisor")

# A NodeRuntime checks its shutdown flag once per heartbeat (5 s).
ORPHAN_GRACE_SECONDS = 6.0


@dataclass(frozen=True)
class Orphan:
    """A swept node process on this host that may still be running."""

    unique_id: str
    node_endpoint: str
    pid: int


def _uid_from_key(key: object, prefix: str) -> str:
    text = key.decode() if isinstance(key, bytes) else str(key)
    return text[len(prefix) :] if text.startswith(prefix) else ""


def _int(value: object) -> int:
    try:
        return int(str(value or "").strip())
    except ValueError:
        return 0


def sweep_stale_keys(client, *, keep: Iterable[str] = ()) -> list[Orphan]:
    """Ask every recorded node to stop and drop its keys. Returns the ones on
    this host whose pid can still be checked.

    ``keep`` are unique ids this generation launched (normally none yet).
    """
    keep_ids = set(keep)
    host = this_host()
    uids: set[str] = set()
    for key in client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*", count=100):
        uid = _uid_from_key(key, RUNNINGNODES_PREFIX)
        if uid:
            uids.add(uid)
    for key in client.scan_iter(match=f"{NODE_HEARTBEAT_PREFIX}*", count=100):
        uid = _uid_from_key(key, NODE_HEARTBEAT_PREFIX)
        if uid:
            uids.add(uid)
    uids -= keep_ids

    orphans: list[Orphan] = []
    for uid in sorted(uids):
        stored = client.hgetall(running_nodes_key(uid)) or {}
        beat = client.hgetall(heartbeat_key(uid)) or {}
        endpoint = (stored.get("node_endpoint") or beat.get("node") or "").strip()
        try:
            request_shutdown(client, uid)
        except Exception:
            log.warning("request_shutdown failed for stale %s", uid, exc_info=True)
        client.delete(running_nodes_key(uid), heartbeat_key(uid))
        pid = _int(beat.get("pid"))
        on_this_host = (stored.get("host") or "").strip() == host
        if pid and on_this_host and pid_is_alive(pid):
            orphans.append(Orphan(uid, endpoint, pid))
        log.info(
            "Stale node from an earlier Engine: %s unique_id=%s pid=%s host=%s%s",
            endpoint or "?",
            uid,
            pid or stored.get("PID") or "?",
            stored.get("host") or "?",
            " (waiting for it to exit)" if pid and on_this_host else "",
        )
    if uids:
        log.info("Cleared %d stale node record(s) from an earlier Engine", len(uids))
    return orphans


def sweep_runner_keys(client) -> list[Orphan]:
    """The graph-runner half of the start-up cleanup (runner.md, orphans).

    Every ``RUNNER:HB:*`` belongs to a dead Engine's runner. One that names
    this host and a pid that is still alive is returned, to be killed by
    ``reap_orphans`` (a runner has no shutdown flag, so the caller passes
    ``grace=0``). Then ``RUNNER:HB:*``, ``RUNNER:STATE:*``,
    ``RUNNER:MEMBER:*`` and ``RUNNER:GRAPHS`` are deleted. Request streams
    are left alone: their entries expire by deadline.
    """
    host = this_host()
    me = os.getpid()
    orphans: list[Orphan] = []
    doomed: list[str] = []
    for key in client.scan_iter(match="RUNNER:HB:*", count=100):
        doomed.append(key)
        beat = client.hgetall(key) or {}
        pid = _int(beat.get("pid"))
        graph = str(beat.get("graph") or _uid_from_key(key, "RUNNER:HB:"))
        here = (beat.get("host") or "").strip() == host
        log.info(
            "Stale graph runner from an earlier Engine: %s runner_id=%s pid=%s host=%s",
            graph,
            beat.get("runner_id") or "?",
            pid or "?",
            beat.get("host") or "?",
        )
        if pid and pid != me and here and pid_is_alive(pid):
            orphans.append(Orphan(str(beat.get("runner_id") or ""), f"runner-{graph}", pid))
    for pattern in ("RUNNER:STATE:*", "RUNNER:MEMBER:*"):
        doomed.extend(client.scan_iter(match=pattern, count=200))
    doomed.append(rp.GRAPHS_KEY)
    for start in range(0, len(doomed), 500):
        client.delete(*doomed[start : start + 500])
    return orphans


def reap_orphans(
    orphans: Iterable[Orphan],
    *,
    grace: float | None = None,
    stop_requested: Callable[[], bool] = lambda: False,
    kill: Callable[[int], None] = kill_pid_tree,
) -> list[Orphan]:
    """Wait up to ``grace`` for each orphan to exit; kill the ones still alive.

    Returns the orphans that had to be killed.
    """
    if grace is None:
        grace = ORPHAN_GRACE_SECONDS
    waiting = [o for o in orphans if o.pid]
    deadline = time.monotonic() + grace
    while waiting and time.monotonic() < deadline and not stop_requested():
        waiting = [o for o in waiting if pid_is_alive(o.pid)]
        if waiting:
            time.sleep(0.2)
    killed: list[Orphan] = []
    for orphan in waiting:
        if not pid_is_alive(orphan.pid):
            continue
        log.warning(
            "Stale %s unique_id=%s pid=%d ignored its shutdown flag; killing it",
            orphan.node_endpoint or "node",
            orphan.unique_id,
            orphan.pid,
        )
        try:
            kill(orphan.pid)
        except Exception:
            log.exception("Could not kill stale pid %d", orphan.pid)
        killed.append(orphan)
    return killed
