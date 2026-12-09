"""In-process pub/sub for everything the SamDesk Engine hosts.

Shaped like Redis PUBLISH / SUBSCRIBE: a channel name and a field map. Panels
and FEs that live in the engine's Python process talk through this instead of
a Redis round trip. Redis stays the transport to BEs.

What carries over from Redis:

* Fire-and-forget. A channel nobody subscribes to drops the message.
  ``publish`` returns how many subscribers will receive it.
* A subscriber only sees messages published after it subscribed.
* Delivery is asynchronous. ``publish`` queues; handlers run when the owner of
  the bus calls ``drain``. The engine drains once per frame on the UI thread,
  so a handler may touch Dear PyGui even when a worker thread published.

What does not: field values are Python objects and nothing is serialized. Each
subscriber gets its own shallow copy of the field map. The engine channels
below keep every value a ``str`` so a channel can move to Redis
(``wire.signal.publish_fields``) without changing its payload.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

log = logging.getLogger("samdesk.pubsub")

Fields = dict[str, Any]
Handler = Callable[[Fields], None]

STATUS = "ENGINE:STATUS"
"""Bottom status line. Fields: ``text``, ``tone`` (one of the ``TONE_*``)."""

TONE_NOTE = "note"
TONE_OK = "ok"
TONE_WARN = "warn"

CANVAS_SELECTED = "CANVAS:SELECTED"
"""A hosted node became the selection. Fields: ``member_id``, ``name``,
``backends`` (comma-separated BE endpoints, may be empty)."""

CANVAS_GRAPH = "CANVAS:GRAPH"
"""The viewed graph changed: a view switch, a ``design`` event from its
runner that changed the board (a member or a cable came or went), a delete.
Fields: ``path``, ``members``, ``connections`` (counts)."""

CANVAS_VIEW = "CANVAS:VIEW"
"""The human chose the graph the canvas views (the running-graphs tab's
"view"). Fields: ``graph`` (name), ``path`` (its file in the graphs home).
``CanvasPanel.view_graph`` serves it; ``CANVAS:GRAPH`` follows once the view
changed. Choosing a view sends no lifecycle request: nothing starts or stops."""


@dataclass(eq=False)
class Subscription:
    """One handler on one channel. ``close()`` stops delivery, queued or not."""

    channel: str
    handler: Handler
    owner: str = ""
    active: bool = True
    _bus: Optional["LocalPubSub"] = field(default=None, repr=False)

    def close(self) -> None:
        if self._bus is not None:
            self._bus.unsubscribe(self)


class LocalPubSub:
    """Thread-safe publish; delivery on whichever thread calls ``drain``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._channels: dict[str, list[Subscription]] = {}
        self._queue: deque[tuple[Subscription, Fields]] = deque()

    def subscribe(
        self, channel: str, handler: Handler, *, owner: str = ""
    ) -> Subscription:
        """Deliver later ``channel`` messages to ``handler(fields)``.

        ``owner`` is an identity (a panel id, a hosted node tag) so everything
        it subscribed can be dropped at once with ``unsubscribe_owner``.
        """
        if not callable(handler):
            raise TypeError(f"handler for {channel!r} is not callable")
        sub = Subscription(str(channel), handler, str(owner or ""), _bus=self)
        with self._lock:
            self._channels.setdefault(sub.channel, []).append(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            sub.active = False
            subs = self._channels.get(sub.channel)
            if subs and sub in subs:
                subs.remove(sub)
                if not subs:
                    del self._channels[sub.channel]

    def unsubscribe_owner(self, owner: str) -> int:
        """Drop every subscription ``owner`` holds. Returns how many."""
        owner = str(owner or "")
        if not owner:
            return 0
        dropped = 0
        with self._lock:
            for channel in list(self._channels):
                kept = []
                for sub in self._channels[channel]:
                    if sub.owner == owner:
                        sub.active = False
                        dropped += 1
                    else:
                        kept.append(sub)
                if kept:
                    self._channels[channel] = kept
                else:
                    del self._channels[channel]
        return dropped

    def publish(self, channel: str, fields: Mapping[str, Any]) -> int:
        """Queue ``fields`` for every current subscriber of ``channel``."""
        message = {str(key): value for key, value in dict(fields).items()}
        with self._lock:
            subs = list(self._channels.get(str(channel), ()))
            for sub in subs:
                self._queue.append((sub, dict(message)))
        return len(subs)

    def drain(self) -> int:
        """Run handlers for what was queued before this call.

        A message a handler publishes waits for the next drain, so a handler
        that answers on its own channel cannot spin one frame forever. A
        failing handler is logged and does not stop the rest.
        """
        with self._lock:
            batch = list(self._queue)
            self._queue.clear()
        delivered = 0
        for sub, message in batch:
            if not sub.active:
                continue
            try:
                sub.handler(message)
            except Exception:
                log.exception(
                    "pubsub handler on %s (owner %r) failed", sub.channel, sub.owner
                )
            delivered += 1
        return delivered

    def pending(self) -> int:
        with self._lock:
            return sum(1 for sub, _ in self._queue if sub.active)

    def numsub(self, channel: str) -> int:
        """Subscriber count, like Redis ``PUBSUB NUMSUB``."""
        with self._lock:
            return len(self._channels.get(str(channel), ()))

    def reset(self) -> None:
        with self._lock:
            for subs in self._channels.values():
                for sub in subs:
                    sub.active = False
            self._channels.clear()
            self._queue.clear()


_CURRENT: Optional[LocalPubSub] = None


def current_pubsub() -> Optional[LocalPubSub]:
    return _CURRENT


def bind_pubsub(bus: Optional[LocalPubSub]) -> None:
    global _CURRENT
    _CURRENT = bus


def publish(channel: str, fields: Mapping[str, Any]) -> int:
    """Publish on the engine's bus. With no engine bound, the message is dropped."""
    bus = _CURRENT
    if bus is None:
        return 0
    return bus.publish(channel, fields)


def subscribe(
    channel: str, handler: Handler, *, owner: str = ""
) -> Optional[Subscription]:
    """Subscribe on the engine's bus, or return ``None`` when no engine is bound."""
    bus = _CURRENT
    if bus is None:
        return None
    return bus.subscribe(channel, handler, owner=owner)
