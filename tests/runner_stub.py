"""A minimal graph runner for Supervisor tests: ``python runner_stub.py --graph <name>``.

Speaks only the Supervisor's half of runner.md: the heartbeat, the control
stream (``stop``, ``reload``), and back-end requests. No models, no bus. The
real runner is ``python -m samdesk_runtime.runner`` (#496).

Environment, as the Supervisor sets it: ``SAMDESK_RUNNER_ID``,
``SAMDESK_GRAPH``, ``REDIS_URL``, ``SAMDESK_GRAPHS_ROOT``, ``SAMDESK_LOG_PATH``.
Test knobs (inherited from the test process):

- ``STUB_CHILD=1``: start a sleeping grandchild and record its pid in
  ``STUBTEST:CHILD:<graph>`` (process-tree tests).
- ``STUB_ENSURE=member:endpoint[,member:endpoint]``: ``ensure`` those
  back-ends at start and again on reload, before answering it; each reply is
  appended to ``STUBTEST:ENSURE:<graph>`` as JSON.
- ``STUB_HB_INTERVAL``: seconds between heartbeats (default 0.5).
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

import redis

from samdesk_contracts.runner import protocol as rp


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--graph", required=True)
    args = parser.parse_args()
    graph = args.graph
    runner_id = os.environ[rp.ENV_RUNNER_ID]
    assert os.environ[rp.ENV_GRAPH] == graph
    client = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    interval = float(os.environ.get("STUB_HB_INTERVAL") or 0.5)
    print(f"stub runner {runner_id} for {graph} pid={os.getpid()}", flush=True)

    def beat(status: str) -> None:
        key = rp.heartbeat_key(graph)
        client.hset(
            key,
            mapping=rp.Heartbeat(graph, runner_id, os.getpid(), socket.gethostname(), status, _now()).fields(),
        )
        client.expire(key, rp.RUNNER_HEARTBEAT_TTL_SEC)

    def ensure_all() -> None:
        spec = (os.environ.get("STUB_ENSURE") or "").strip()
        for item in filter(None, spec.split(",")):
            member, endpoint = item.split(":", 1)
            request = rp.backend_ensure(graph, member, endpoint, {}, sender=f"runner:{graph}")
            client.xadd(request.stream, request.fields(), maxlen=rp.STREAM_MAXLEN, approximate=True)
            reply = None
            deadline = time.monotonic() + request.timeout_ms / 1000
            while reply is None and time.monotonic() < deadline:
                got = client.xread({request.reply_key: "0"}, count=1, block=500)
                for _s, entries in got or ():
                    reply = rp.parse_reply(entries[0][1])
            client.delete(request.reply_key)
            row = {"member_id": member, "ok": bool(reply and reply.ok)}
            if reply is not None:
                row.update(result=reply.result, error=reply.error)
            client.rpush(f"STUBTEST:ENSURE:{graph}", json.dumps(row))

    def reply(request: rp.Request, result) -> None:
        pipe = client.pipeline()
        pipe.xadd(request.reply_key, rp.reply_ok(request.id, result).fields())
        pipe.expire(request.reply_key, rp.REPLY_TTL_SEC)
        pipe.execute()

    child = None
    if os.environ.get("STUB_CHILD") == "1":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        client.set(f"STUBTEST:CHILD:{graph}", str(child.pid))

    control = rp.control_stream(graph)
    try:
        client.xgroup_create(control, rp.RUNNER_GROUP, id="$", mkstream=True)
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    beat(rp.GRAPH_STARTING)
    snapshot = rp.GraphSnapshot(graph, runner_id, rp.GRAPH_RUNNING, 0, {"members": {}, "connections": []}, "", _now())
    client.hset(rp.state_key(graph), mapping=snapshot.fields())
    member = rp.MemberSnapshot(graph, "m1", "Stub", rp.MEMBER_OK, state={"runner_id": runner_id})
    client.hset(rp.member_key(graph, "m1"), mapping=member.fields())
    ensure_all()
    beat(rp.GRAPH_RUNNING)

    last = time.monotonic()
    while True:
        if time.monotonic() - last >= interval:
            beat(rp.GRAPH_RUNNING)
            last = time.monotonic()
        got = client.xreadgroup(rp.RUNNER_GROUP, runner_id, {control: ">"}, count=1, block=200)
        for _s, entries in got or ():
            for entry_id, fields in entries:
                request = rp.parse_request(fields, rp.CONTROL)
                if request.op == "stop":
                    client.delete(rp.state_key(graph), rp.member_key(graph, "m1"), rp.heartbeat_key(graph))
                    reply(request, {})
                    client.xack(control, rp.RUNNER_GROUP, entry_id)
                    if child is not None:
                        child.kill()
                    return 0
                if request.op == "reload":
                    beat(rp.GRAPH_RELOADING)
                    ensure_all()
                    reply(request, {"members": 1, "errors": 0})
                    beat(rp.GRAPH_RUNNING)
                client.xack(control, rp.RUNNER_GROUP, entry_id)


if __name__ == "__main__":
    sys.exit(main())
