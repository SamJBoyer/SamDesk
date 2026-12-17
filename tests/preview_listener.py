"""The canvas's ``WORK:<member_id>`` subscription for an ``address_sink`` model.

Graph runners project (#492), wave 3 (#501). A graph runner subscribes an
``address_sink`` member's channel itself (``samdesk_runtime.ModelHost``).
Until the wave 5 cutover the canvas hosts the same model
(``samdesk_ui.hosted_model.HostedModel``), and this is the canvas half: the
listener thread Task Stage and Switch each used to carry, made general.

- One daemon thread holds a pub/sub on ``WORK:<member_id>`` with its own
  Redis client, reconnecting with a growing wait (``retry_sec`` doubling to
  ``retry_max_sec``). Each failure is reported (``listener down — ...``); the
  first good subscribe reports ``""``.
- Each message names a ``WORK:<order_id>`` hash. The listener loads it on its
  own client and hands the fields to ``deliver`` (the hosted model's
  ``on_address``) at once, on this thread: there is no frame snapshot to wait
  for, so a cable seated and an order sent right after is served.
- **Passive copy.** While ``owned()`` is true (the member's graph is in
  ``RUNNER:GRAPHS``) the listener is not subscribed: the runner serves the
  channel. A second subscriber would make ``PUBLISH`` count the canvas as a
  listener (hiding a dead runner from the sender's ``WorkUndelivered``) and
  could handle an order twice. Ownership is read before every subscribe,
  every ``passive_check_sec`` while subscribed, and before every delivery.
  ``on_passive(bool)`` reports each change.

No Dear PyGui: ``tests/test_hosted_model.py`` and the stage tests run it
headless.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

# The listener reconnects until closed. The wait doubles up to the cap.
LISTEN_RETRY_SEC = 0.5
LISTEN_RETRY_MAX_SEC = 8.0
# How often a subscribed listener asks whether a runner took the member over.
PASSIVE_CHECK_SEC = 3.0
DRAIN_TIMEOUT_SEC = 0.2

ReportFn = Callable[[str, Optional[BaseException]], None]


class _GonePassive(Exception):
    """A runner hosts this member now: drop the subscription."""


def is_connection_error(exc: BaseException) -> bool:
    """A lost Redis link, as opposed to a bad order."""
    if isinstance(exc, OSError):
        return True
    try:
        import redis
    except ImportError:  # pragma: no cover - redis is a canvas dependency
        return False
    return isinstance(exc, (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError))


def is_closed_io(exc: BaseException) -> bool:
    """A pub/sub read that failed because its socket was already closed."""
    if isinstance(exc, OSError) and exc.errno == 9:  # EBADF
        return True
    text = str(exc).lower()
    return "closed file" in text or "bad file descriptor" in text


def _close_quietly(thing: Any) -> None:
    closer = getattr(thing, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:  # noqa: BLE001
            pass


class WorkListener:
    """``WORK:<member_id>`` → ``deliver(fields)``, on one thread (see the module doc)."""

    def __init__(
        self,
        *,
        member_id: Callable[[], str],
        deliver: Callable[[Mapping[str, str]], None],
        report: ReportFn,
        redis_url: Callable[[], str],
        owned: Callable[[], bool] = lambda: False,
        on_passive: Optional[Callable[[bool], None]] = None,
        connect: Optional[Callable[[str], Any]] = None,
        name: str = "work-listener",
    ) -> None:
        self._member_id = member_id
        self._deliver = deliver
        self._report = report
        self._redis_url = redis_url
        self._owned = owned
        self._on_passive = on_passive
        self._connect_fn = connect
        self.name = name
        self.retry_sec = LISTEN_RETRY_SEC
        self.retry_max_sec = LISTEN_RETRY_MAX_SEC
        self.passive_check_sec = PASSIVE_CHECK_SEC
        self.passive = False
        self._stop = threading.Event()
        self._listening = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._inbox: Optional[FieldInbox] = None
        self._redis: Any = None

    # --- lifecycle ----------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._listen, name=self.name, daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float = 3.0) -> bool:
        """Block until subscribed (``False`` on timeout, or while passive)."""
        return self._listening.wait(timeout)

    def close(self) -> None:
        """Stop the thread, then close the pub/sub and the client. Idempotent.

        The pub/sub stays open until the thread has left: closing it under a
        read makes that read raise on a closed file.
        """
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._listening.clear()
        self._drop_connection()

    # --- the thread -----------------------------------------------------------

    def _connect(self) -> None:
        url = self._redis_url()
        try:
            if self._connect_fn is not None:
                client = self._connect_fn(url)
            else:
                from samdesk_contracts.supervisor_client import redis_connect

                client = redis_connect(url, socket_connect_timeout=2)
            ping = getattr(client, "ping", None)
            if callable(ping):
                ping()
            self._redis = client
        except Exception:  # noqa: BLE001 - the caller reports Redis unreachable
            self._redis = None

    def _drop_connection(self) -> None:
        """Close the pub/sub and the client so the next pass starts clean."""
        inbox, self._inbox = self._inbox, None
        if inbox is not None:
            _close_quietly(inbox)
        client, self._redis = self._redis, None
        if client is not None:
            _close_quietly(client)

    def _is_owned(self) -> bool:
        try:
            owned = bool(self._owned())
        except Exception:  # noqa: BLE001 - unreadable is not owned (runner.md)
            owned = False
        if owned != self.passive:
            self.passive = owned
            if self._on_passive is not None:
                try:
                    self._on_passive(owned)
                except Exception:  # noqa: BLE001
                    pass
        return owned

    def _listen(self) -> None:
        """Hold the subscription until closed; idle while a runner owns the member."""
        wait = self.retry_sec
        while not self._stop.is_set():
            if self._is_owned():
                self._listening.clear()
                if self._stop.wait(self.passive_check_sec):
                    return
                continue
            try:
                self._connect()
                if self._redis is None:
                    raise ConnectionError(f"Redis unreachable at {self._redis_url()}")
                member_id = self._member_id()
                if not member_id:
                    return
                inbox = FieldInbox(self._redis, work_wire.work_channel(member_id))
                inbox.listen()
                self._inbox = inbox
                self._listening.set()
                self._report("", None)
                wait = self.retry_sec
                self._pump(inbox)
            except _GonePassive:
                self._listening.clear()
                self._drop_connection()
            except Exception as exc:  # noqa: BLE001 - the loop must outlive Redis
                self._listening.clear()
                self._drop_connection()
                if self._stop.is_set():
                    return
                self._report(f"listener down — {exc}", exc)
                if self._stop.wait(wait):
                    return
                wait = min(wait * 2, self.retry_max_sec)

    def _pump(self, inbox: Any) -> None:
        """Deliver each published reference. One bad message does not end the loop.

        A read that finds the socket closed after :meth:`close` asked the thread
        to stop is the pump leaving, not a bad order.
        """
        due = time.monotonic() + self.passive_check_sec
        while not self._stop.is_set():
            if time.monotonic() >= due:
                due = time.monotonic() + self.passive_check_sec
                if self._is_owned():
                    raise _GonePassive()
            try:
                batch = inbox.drain(timeout=DRAIN_TIMEOUT_SEC)
            except (ValueError, OSError) as exc:
                # ``FieldInbox.drain`` already drops a bad payload. What reaches
                # here is the socket, or an undecodable signal.
                if self._stop.is_set():
                    return
                if isinstance(exc, OSError) or is_closed_io(exc):
                    raise
                self._report(f"unreadable WORK signal — {exc}", exc)
                continue
            for fields in batch:
                key = str(fields.get("key") or "")
                if not key:
                    continue
                try:
                    self._forward(key)
                except Exception as exc:  # noqa: BLE001
                    if self._stop.is_set():
                        return
                    self._report(f"could not forward {key} — {exc}", exc)
                    if is_connection_error(exc):
                        raise

    def _forward(self, key: str) -> None:
        """Load the hash a message names and deliver it, if it is this member's."""
        member_id = self._member_id()
        if self._redis is None or not member_id:
            return
        try:
            fields = work_wire.load_work(self._redis, key)
        except ValueError:
            return
        if str(fields.get("input_id") or "") != member_id:
            return
        if self._is_owned():
            # The runner is subscribed too and serves this order.
            return
        self._deliver(fields)
