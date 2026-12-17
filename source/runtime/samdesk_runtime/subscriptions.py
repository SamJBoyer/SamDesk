"""Redis pub/sub for a runner: one subscriber thread, messages handed to the loop.

redis-py's ``PubSub`` is not thread-safe, so one thread owns it. Subscribe and
unsubscribe calls from the loop are queued and applied by that thread between
reads. Each message is optionally transformed on that thread (with the
thread's own command client, so loading the ``WORK:<order_id>`` hash a
message names keeps message order and never blocks the loop), then the
handler runs on the loop.

The thread reconnects with backoff after an error and subscribes every live
channel again. A :class:`Subscription` is *ready* once Redis confirmed it;
``PUBLISH`` counts it as a listener only from then on, which matters to
``wire.work.dispatch_work`` (``WorkUndelivered``). ``wait_ready`` blocks the
caller, so call it from start-up code or a test, never from a model hook.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:  # pragma: no cover
    from samdesk_runtime.scheduler import Scheduler

log = logging.getLogger("samdesk.runtime.subscriptions")

POLL_SEC = 0.1  # how long one pubsub read waits; also the latency of a subscribe change
RECONNECT_MIN_SEC = 0.25
RECONNECT_MAX_SEC = 5.0

MessageFn = Callable[[Any], None]
TransformFn = Callable[[Any, Any], Any]
ErrorFn = Callable[[BaseException], None]


class Subscription:
    """One handler on one channel. ``cancel()`` unsubscribes it (any thread)."""

    def __init__(
        self,
        subscriber: "RedisSubscriber",
        channel: str,
        on_message: MessageFn,
        transform: Optional[TransformFn],
        on_error: Optional[ErrorFn],
    ) -> None:
        self.channel = channel
        self._subscriber = subscriber
        self.on_message = on_message
        self.transform = transform
        self.on_error = on_error
        self._ready = threading.Event()
        self._cancelled = False

    @property
    def ready(self) -> bool:
        """Redis confirmed the subscription and it has not been lost since."""
        return self._ready.is_set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def wait_ready(self, timeout: float = 5.0) -> bool:
        """Block until Redis confirmed the subscription. Not from the loop thread."""
        return self._ready.wait(timeout)

    def cancel(self) -> None:
        if self._cancelled:
            return
        self._cancelled = True
        self._ready.clear()
        self._subscriber._remove(self)


class RedisSubscriber:
    """The runner's one pub/sub connection. Made lazily by :attr:`Scheduler.subscriber`."""

    def __init__(self, scheduler: "Scheduler", redis_factory: Callable[[], Any]) -> None:
        self._scheduler = scheduler
        self._factory = redis_factory
        self._lock = threading.Lock()
        self._subs: dict[str, list[Subscription]] = {}
        self._changes: deque[tuple[str, str]] = deque()  # ("sub" | "unsub", channel)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.fault = ""  # last connection error; "" while healthy
        self.connected = threading.Event()
        self.on_fault: Optional[Callable[[str], None]] = None  # runs on the loop

    # --- loop-side API ----------------------------------------------------

    def subscribe(
        self,
        channel: str,
        on_message: MessageFn,
        *,
        transform: Optional[TransformFn] = None,
        on_error: Optional[ErrorFn] = None,
    ) -> Subscription:
        text = str(channel or "").strip()
        if not text:
            raise ValueError("subscribe needs a channel")
        if self._stop.is_set():
            raise RuntimeError("subscriber is closed")
        sub = Subscription(self, text, on_message, transform, on_error)
        with self._lock:
            peers = self._subs.setdefault(text, [])
            already = any(p.ready for p in peers)
            peers.append(sub)
            if already:
                sub._ready.set()
            elif len(peers) == 1:
                # The first handler asks; later ones wait on the same confirmation.
                self._changes.append(("sub", text))
        self._ensure_thread()
        return sub

    def _remove(self, sub: Subscription) -> None:
        with self._lock:
            peers = self._subs.get(sub.channel)
            if not peers or sub not in peers:
                return
            peers.remove(sub)
            if not peers:
                del self._subs[sub.channel]
                self._changes.append(("unsub", sub.channel))

    def channels(self) -> list[str]:
        with self._lock:
            return sorted(self._subs)

    def close(self, timeout: float = 2.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        with self._lock:
            for peers in self._subs.values():
                for sub in peers:
                    sub._ready.clear()

    # --- subscriber thread ------------------------------------------------

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run, name=f"{self._scheduler.name}-pubsub", daemon=True
            )
            self._thread.start()

    def _mark(self, channel: str, ready: bool) -> None:
        with self._lock:
            for sub in self._subs.get(channel, ()):
                if ready:
                    sub._ready.set()
                else:
                    sub._ready.clear()

    def _report_fault(self, text: str) -> None:
        self.fault = text
        hook = self.on_fault
        if hook is not None:
            try:
                self._scheduler.call_soon(hook, text)
            except Exception:  # noqa: BLE001
                log.debug("could not post fault", exc_info=True)

    def _run(self) -> None:
        backoff = RECONNECT_MIN_SEC
        while not self._stop.is_set():
            client: Any = None
            pubsub: Any = None
            try:
                client = self._factory()
                pubsub = client.pubsub()
                with self._lock:
                    wanted = list(self._subs)
                    self._changes.clear()
                if wanted:
                    pubsub.subscribe(*wanted)
                active = set(wanted)
                self.connected.set()
                if self.fault:
                    log.info("pub/sub reconnected")
                    self.fault = ""
                backoff = RECONNECT_MIN_SEC
                self._pump(client, pubsub, active)
            except Exception as exc:  # noqa: BLE001 - Redis down, socket closed, …
                self.connected.clear()
                with self._lock:
                    for peers in self._subs.values():
                        for sub in peers:
                            sub._ready.clear()
                if not self._stop.is_set():
                    text = f"pub/sub down: {type(exc).__name__}: {exc}"
                    if text != self.fault:
                        log.warning("%s", text)
                    self._report_fault(text)
                    self._stop.wait(backoff)
                    backoff = min(RECONNECT_MAX_SEC, backoff * 2)
            finally:
                for thing in (pubsub, client):
                    closer = getattr(thing, "close", None)
                    if callable(closer):
                        try:
                            closer()
                        except Exception:  # noqa: BLE001
                            pass
        self.connected.clear()

    def _apply_changes(self, pubsub: Any, active: set[str]) -> None:
        while True:
            with self._lock:
                if not self._changes:
                    return
                op, channel = self._changes.popleft()
                live = channel in self._subs
            if op == "sub" and live:
                if channel in active:
                    # Cut and re-added before the cut was applied: still subscribed.
                    self._mark(channel, True)
                else:
                    pubsub.subscribe(channel)
                    active.add(channel)
            elif op == "unsub" and not live and channel in active:
                pubsub.unsubscribe(channel)
                active.discard(channel)

    def _pump(self, client: Any, pubsub: Any, active: set[str]) -> None:
        while not self._stop.is_set():
            self._apply_changes(pubsub, active)
            if not active:
                # redis-py's get_message on an unsubscribed PubSub returns at once.
                self._stop.wait(POLL_SEC)
                continue
            msg = pubsub.get_message(timeout=POLL_SEC)
            if msg is None:
                continue
            kind = msg.get("type")
            channel = msg.get("channel")
            if isinstance(channel, bytes):
                channel = channel.decode()
            channel = str(channel or "")
            if kind == "subscribe":
                self._mark(channel, True)
            elif kind == "unsubscribe":
                self._mark(channel, False)
            elif kind == "message":
                self._deliver(client, channel, msg.get("data"))

    def _deliver(self, client: Any, channel: str, data: Any) -> None:
        with self._lock:
            subs = [s for s in self._subs.get(channel, ()) if not s.cancelled]
        for sub in subs:
            value = data
            if sub.transform is not None:
                try:
                    value = sub.transform(client, data)
                except Exception as exc:  # noqa: BLE001 - one bad message must not kill the thread
                    self._post_error(sub, exc)
                    continue
            self._scheduler.call_soon(self._run_handler, sub, value)

    def _post_error(self, sub: Subscription, exc: BaseException) -> None:
        if sub.on_error is not None:
            self._scheduler.call_soon(self._guarded, sub, sub.on_error, exc)
        else:
            self._scheduler.call_soon(
                self._scheduler.exception_handler, exc, f"subscription {sub.channel}"
            )

    @staticmethod
    def _guarded(sub: Subscription, fn: Callable[..., Any], *args: Any) -> None:
        if not sub.cancelled:
            fn(*args)

    def _run_handler(self, sub: Subscription, value: Any) -> None:
        # Runs on the loop. A subscription cancelled after the message was read
        # does not see it.
        if sub.cancelled:
            return
        try:
            sub.on_message(value)
        except Exception as exc:  # noqa: BLE001
            if sub.on_error is not None:
                sub.on_error(exc)
            else:
                raise


def wait_until(predicate: Callable[[], bool], timeout: float, step: float = 0.01) -> bool:
    """Poll ``predicate`` until true or ``timeout``. For start-up code and tests."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()
