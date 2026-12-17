"""A small in-memory Redis for headless tests: hashes, PUBLISH, and pub/sub.

Enough for ``samdesk_contracts.wire.work.dispatch_work`` / ``load_work`` and
``samdesk_runtime``'s subscriber thread, with redis-py's shapes
(``decode_responses=True``): ``hset(key, mapping=...)``, ``hgetall``,
``publish`` returning the receiver count, and ``pubsub()`` with
``subscribe`` / ``unsubscribe`` / ``get_message(timeout=...)`` / ``close``.
A subscription counts as a receiver once ``subscribe`` is called, which is
when real Redis counts it too. Thread-safe. The repo does not use fakeredis.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Mapping, Optional


class FakeServer:
    """The shared state; each ``FakeRedis`` is one client of it."""

    def __init__(self) -> None:
        self.lock = threading.Condition()
        self.hashes: dict[str, dict[str, str]] = {}
        self.pubsubs: list["FakePubSub"] = []
        self.published: list[tuple[str, str]] = []
        self.down = False

    def client(self) -> "FakeRedis":
        return FakeRedis(self)


class ConnectionDown(ConnectionError):
    pass


class FakeRedis:
    def __init__(self, server: Optional[FakeServer] = None) -> None:
        self.server = server or FakeServer()

    def _check(self) -> None:
        if self.server.down:
            raise ConnectionDown("fake Redis is down")

    def hset(self, key: str, field: Any = None, value: Any = None, mapping: Optional[Mapping[str, Any]] = None) -> int:
        self._check()
        with self.server.lock:
            table = self.server.hashes.setdefault(key, {})
            items = dict(mapping or {})
            if field is not None:
                items[field] = value
            added = sum(1 for k in items if k not in table)
            table.update({str(k): str(v) for k, v in items.items()})
            return added

    def hgetall(self, key: str) -> dict[str, str]:
        self._check()
        with self.server.lock:
            return dict(self.server.hashes.get(key, {}))

    def hdel(self, key: str, *fields: str) -> int:
        self._check()
        with self.server.lock:
            table = self.server.hashes.get(key, {})
            return sum(1 for f in fields if table.pop(f, None) is not None)

    def exists(self, *keys: str) -> int:
        self._check()
        with self.server.lock:
            return sum(1 for k in keys if self.server.hashes.get(k))

    def publish(self, channel: str, message: Any) -> int:
        self._check()
        with self.server.lock:
            self.server.published.append((channel, str(message)))
            receivers = 0
            for ps in self.server.pubsubs:
                if channel in ps.channels:
                    ps.queue.append({"type": "message", "pattern": None, "channel": channel, "data": str(message)})
                    receivers += 1
            self.server.lock.notify_all()
            return receivers

    def pubsub(self) -> "FakePubSub":
        self._check()
        return FakePubSub(self.server)

    def close(self) -> None:
        pass


class FakePubSub:
    def __init__(self, server: FakeServer) -> None:
        self.server = server
        self.channels: set[str] = set()
        self.queue: deque[dict[str, Any]] = deque()
        with server.lock:
            server.pubsubs.append(self)

    def subscribe(self, *channels: str) -> None:
        with self.server.lock:
            for channel in channels:
                self.channels.add(channel)
                self.queue.append({"type": "subscribe", "pattern": None, "channel": channel, "data": len(self.channels)})
            self.server.lock.notify_all()

    def unsubscribe(self, *channels: str) -> None:
        with self.server.lock:
            for channel in channels:
                self.channels.discard(channel)
                self.queue.append({"type": "unsubscribe", "pattern": None, "channel": channel, "data": len(self.channels)})
            self.server.lock.notify_all()

    def get_message(self, timeout: float = 0.0, **_: Any) -> Optional[dict[str, Any]]:
        deadline = time.monotonic() + max(0.0, timeout)
        with self.server.lock:
            while True:
                if self.server.down:
                    raise ConnectionDown("fake Redis is down")
                if self.queue:
                    return self.queue.popleft()
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.server.lock.wait(left)

    def close(self) -> None:
        with self.server.lock:
            self.channels.clear()
            if self in self.server.pubsubs:
                self.server.pubsubs.remove(self)
