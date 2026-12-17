"""The requester half of a runner-protocol exchange (runner.md, "The exchange").

``send_request(client, request)`` does steps 1 and 3 for any family: ``XADD``
the request (``MAXLEN ~``), wait for the one reply on ``RUNNER:REPLY:<id>``,
delete the reply key, and return the parsed :class:`Reply`. It never raises:

- no reply inside ``timeout_ms`` → ``timeout_reply`` (``error=timeout``): the
  outcome is **unknown**, and the caller says so and reads the snapshots;
- Redis unreachable → ``error=redis_down``. ``detail`` says whether the
  request was sent (then the outcome is unknown too) or not.

It blocks the calling thread for up to ``timeout_ms``: call it from a worker
(``samdesk_contracts.offload``), never from the frame thread. The wait is cut
into reads of at most ``poll_ms`` so a client with a short socket timeout
(``redis_connect`` sets 5 s) never times out mid-read.

Pure: takes any client with ``xadd`` / ``xread`` / ``delete`` (redis-py with
``decode_responses=True``); imports no Redis client and no Dear PyGui.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from samdesk_contracts.runner import protocol as rp

POLL_MS = 1_000


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def send_request(
    client: Any,
    request: rp.Request,
    *,
    poll_ms: int = POLL_MS,
    clock: Callable[[], float] = time.monotonic,
) -> rp.Reply:
    """Send ``request`` and wait for its reply. See the module docstring."""
    try:
        client.xadd(
            request.stream, request.fields(), maxlen=rp.STREAM_MAXLEN, approximate=True
        )
    except Exception as exc:  # noqa: BLE001 - reported as a reply, never raised
        return rp.reply_error(
            request.id, rp.E_REDIS_DOWN, f"Redis down; the request was not sent ({_describe(exc)})"
        )
    key = rp.reply_key(request.id)
    deadline = clock() + request.timeout_ms / 1000.0
    while True:
        left = int((deadline - clock()) * 1000)
        if left <= 0:
            return rp.timeout_reply(request.id)
        try:
            got = client.xread({key: "0"}, count=1, block=max(1, min(left, poll_ms)))
        except Exception as exc:  # noqa: BLE001
            return rp.reply_error(
                request.id,
                rp.E_REDIS_DOWN,
                f"Redis down after the request was sent; the outcome is unknown ({_describe(exc)})",
            )
        for _stream, entries in got or ():
            for _entry_id, fields in entries:
                try:
                    client.delete(key)
                except Exception:  # noqa: BLE001 - the key expires on its own TTL
                    pass
                try:
                    return rp.parse_reply(fields)
                except rp.ProtocolError as exc:
                    return rp.reply_error(
                        request.id, exc.code, f"unreadable reply; the outcome is unknown ({exc.detail})"
                    )
