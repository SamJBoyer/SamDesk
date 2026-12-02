"""One event loop per graph runner: timers, worker offload, Redis, and the logic tick.

The runner calls every model hook on the loop thread (``runner.md``, "Rules":
one thread). Nothing on that thread may block. Slow work goes to a worker
with :meth:`Scheduler.submit` and its callbacks come back on the loop. Redis
pub/sub messages arrive on a subscriber thread and are handed to the loop
the same way (:meth:`Scheduler.subscribe`). There is no frame tick: a model
that computes over time sets ``tick_hz`` and gets :meth:`Scheduler.call_every`.

This is a plain single-thread loop rather than asyncio. It is small, it never
fires a timer early (asyncio may, by up to one clock resolution), and a test
can drive it a step at a time with :meth:`run_once`.

Threading:

- :meth:`call_soon`, :meth:`call_later`, :meth:`call_at`, :meth:`call_every`,
  :meth:`submit`, :meth:`subscribe`, and :meth:`stop` may be called from any
  thread; the callback always runs on the loop thread.
- :meth:`run`, :meth:`run_once`, :meth:`run_for`, :meth:`run_until` must be
  called from one thread at a time. That thread is the loop thread while it
  runs.

A callback that raises does not stop the loop: the exception goes to
:attr:`Scheduler.exception_handler` (default: log it).
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:  # pragma: no cover
    from samdesk_runtime.subscriptions import RedisSubscriber, Subscription

log = logging.getLogger("samdesk.runtime.scheduler")

DEFAULT_WORKERS = 4
# The longest the loop sleeps with nothing due, so ``stop`` from a signal
# handler (which cannot notify the condition safely) is seen promptly.
MAX_IDLE_WAIT_SEC = 0.5

ExceptionHandler = Callable[[BaseException, str], None]


def _log_exception(exc: BaseException, where: str) -> None:
    log.error("%s raised %s: %s", where, type(exc).__name__, exc, exc_info=exc)


def _label(fn: Callable[..., Any]) -> str:
    return getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None) or repr(fn)


class Handle:
    """A scheduled callback. ``cancel()`` is safe from any thread and idempotent."""

    __slots__ = ("_fn", "_args", "_cancelled", "when")

    def __init__(self, fn: Callable[..., Any], args: tuple[Any, ...], when: float) -> None:
        self._fn = fn
        self._args = args
        self._cancelled = False
        self.when = when

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def cancel(self) -> None:
        self._cancelled = True

    def _run(self) -> None:
        if not self._cancelled:
            self._fn(*self._args)


class Repeating(Handle):
    """The handle :meth:`Scheduler.call_every` returns. Cancelling stops every later call."""

    __slots__ = ("_current",)

    def __init__(self) -> None:
        super().__init__(lambda: None, (), 0.0)
        self._current: Optional[Handle] = None

    def cancel(self) -> None:
        current = self._current
        super().cancel()
        if current is not None:
            current.cancel()


class Scheduler:
    """A single-thread event loop with timers, a worker pool, and Redis subscriptions.

    ``redis_factory`` returns a new Redis client (``decode_responses=True``).
    The loop keeps one command client from it (:meth:`redis`) and the
    subscriber thread makes its own. Without it, :meth:`redis` and
    :meth:`subscribe` raise ``RuntimeError``.
    """

    def __init__(
        self,
        *,
        workers: int = DEFAULT_WORKERS,
        redis_factory: Optional[Callable[[], Any]] = None,
        clock: Callable[[], float] = time.monotonic,
        name: str = "runner",
    ) -> None:
        self.name = name
        self._clock = clock
        self._workers = max(1, int(workers))
        self._redis_factory = redis_factory
        self._redis_client: Any = None
        self._subscriber: Optional[RedisSubscriber] = None
        self._cond = threading.Condition()
        self._ready: deque[Handle] = deque()
        self._timers: list[tuple[float, int, Handle]] = []
        self._seq = itertools.count()
        self._stopping = False
        self._closed = False
        self._loop_thread: Optional[int] = None
        self._executor: Optional[ThreadPoolExecutor] = None
        self.exception_handler: ExceptionHandler = _log_exception

    # --- time and threads -------------------------------------------------

    def time(self) -> float:
        """The loop's clock (monotonic seconds)."""
        return self._clock()

    def on_loop_thread(self) -> bool:
        """True on the thread running the loop, and on any thread while nothing runs it."""
        owner = self._loop_thread
        return owner is None or owner == threading.get_ident()

    @property
    def running(self) -> bool:
        return self._loop_thread is not None

    @property
    def closed(self) -> bool:
        return self._closed

    # --- scheduling -------------------------------------------------------

    def call_soon(self, fn: Callable[..., Any], *args: Any) -> Handle:
        """Run ``fn(*args)`` on the loop, after what is already queued. Any thread."""
        handle = Handle(fn, args, self.time())
        with self._cond:
            self._ready.append(handle)
            self._cond.notify()
        return handle

    # The asyncio spelling, for readers who expect it. Same method.
    call_soon_threadsafe = call_soon

    def call_at(self, when: float, fn: Callable[..., Any], *args: Any) -> Handle:
        """Run ``fn(*args)`` on the loop once :meth:`time` reaches ``when``. Never early."""
        handle = Handle(fn, args, float(when))
        with self._cond:
            heapq.heappush(self._timers, (handle.when, next(self._seq), handle))
            self._cond.notify()
        return handle

    def call_later(self, delay_sec: float, fn: Callable[..., Any], *args: Any) -> Handle:
        """Run ``fn(*args)`` on the loop after ``delay_sec`` seconds (``ModelPort.call_later``)."""
        return self.call_at(self.time() + max(0.0, float(delay_sec)), fn, *args)

    def call_every(self, interval_sec: float, fn: Callable[[float], Any]) -> Repeating:
        """Call ``fn(dt)`` every ``interval_sec`` with the real seconds since the last call.

        The first call comes one interval from now, with dt measured from now.
        Calls are scheduled at a fixed rate (no drift from callback time). A
        loop that falls more than one interval behind skips the missed calls
        rather than bursting, and the next ``dt`` covers the whole gap. This
        is the logic tick (``NodeModel.tick``).
        """
        interval = float(interval_sec)
        if interval <= 0:
            raise ValueError("call_every needs a positive interval")
        repeating = Repeating()
        last = self.time()
        due = last + interval

        def fire() -> None:
            nonlocal last, due
            if repeating.cancelled:
                return
            now = self.time()
            dt = now - last
            last = now
            due += interval
            if due <= now:  # more than one interval behind: resync, no burst
                due = now + interval
            repeating._current = self.call_at(due, fire)
            fn(dt)

        repeating._current = self.call_at(due, fire)
        return repeating

    # --- workers ----------------------------------------------------------

    def submit(
        self,
        fn: Callable[[], Any],
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[BaseException], None]] = None,
    ) -> Future:
        """Run ``fn`` on a worker thread; ``on_done(result)`` / ``on_error(exc)`` run on the loop.

        ``ModelPort.submit``. With no ``on_error``, a failure goes to the
        exception handler. ``fn`` must not touch models or the bus.
        """
        if self._closed:
            raise RuntimeError(f"scheduler {self.name} is closed")
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self._workers, thread_name_prefix=f"{self.name}-worker"
            )
        future = self._executor.submit(fn)

        def finished(done: Future) -> None:
            if done.cancelled():
                return
            exc = done.exception()
            if exc is not None:
                if on_error is not None:
                    self.call_soon(on_error, exc)
                else:
                    self.call_soon(self.exception_handler, exc, f"worker {_label(fn)}")
            elif on_done is not None:
                self.call_soon(on_done, done.result())

        future.add_done_callback(finished)
        return future

    # --- Redis ------------------------------------------------------------

    def redis(self) -> Any:
        """The loop's own command client (HSET, PUBLISH). Created on first use."""
        if self._redis_client is None:
            if self._redis_factory is None:
                raise RuntimeError("this scheduler has no Redis (pass redis_factory)")
            self._redis_client = self._redis_factory()
        return self._redis_client

    @property
    def has_redis(self) -> bool:
        return self._redis_factory is not None

    @property
    def subscriber(self) -> "RedisSubscriber":
        if self._subscriber is None:
            if self._redis_factory is None:
                raise RuntimeError("this scheduler has no Redis (pass redis_factory)")
            from samdesk_runtime.subscriptions import RedisSubscriber

            self._subscriber = RedisSubscriber(self, self._redis_factory)
        return self._subscriber

    def subscribe(
        self,
        channel: str,
        on_message: Callable[[Any], None],
        *,
        transform: Optional[Callable[[Any, Any], Any]] = None,
        on_error: Optional[Callable[[BaseException], None]] = None,
    ) -> "Subscription":
        """Subscribe to a pub/sub channel; ``on_message(value)`` runs on the loop.

        ``transform(client, data)`` runs first on the subscriber thread with
        that thread's command client (for example to load the hash a message
        names), in message order. See :class:`samdesk_runtime.subscriptions.RedisSubscriber`.
        """
        return self.subscriber.subscribe(channel, on_message, transform=transform, on_error=on_error)

    # --- running ----------------------------------------------------------

    def _due(self, now: float) -> None:
        # Caller holds the condition.
        timers = self._timers
        while timers and timers[0][0] <= now:
            _, _, handle = heapq.heappop(timers)
            if not handle.cancelled:
                self._ready.append(handle)

    def _run_handle(self, handle: Handle) -> None:
        try:
            handle._run()
        except Exception as exc:  # noqa: BLE001 - one callback must not stop the loop
            try:
                self.exception_handler(exc, _label(handle._fn))
            except Exception:  # noqa: BLE001
                log.exception("exception handler failed")

    def _claim(self) -> None:
        me = threading.get_ident()
        owner = self._loop_thread
        if owner is not None and owner != me:
            raise RuntimeError(f"scheduler {self.name} is already running on another thread")
        self._loop_thread = me

    def run_once(self, timeout: float = 0.0) -> int:
        """Run what is due, waiting up to ``timeout`` seconds for something to be. Returns how many ran.

        Callbacks queued while these run wait for the next call, so a
        callback that reschedules itself cannot starve the loop.
        """
        claimed = self._loop_thread is None
        self._claim()
        try:
            with self._cond:
                self._due(self.time())
                if not self._ready and timeout > 0 and not self._stopping:
                    wait = timeout
                    if self._timers:
                        wait = min(wait, max(0.0, self._timers[0][0] - self.time()))
                    self._cond.wait(wait)
                    self._due(self.time())
                batch = list(self._ready)
                self._ready.clear()
            ran = 0
            for handle in batch:
                if handle.cancelled:
                    continue
                self._run_handle(handle)
                ran += 1
            return ran
        finally:
            if claimed:
                self._loop_thread = None

    def _next_wait(self, limit: float) -> float:
        # Caller holds the condition.
        if self._ready or self._stopping:
            return 0.0
        wait = limit
        if self._timers:
            wait = min(wait, max(0.0, self._timers[0][0] - self.time()))
        return wait

    def run(self) -> None:
        """Run until :meth:`stop`. The calling thread is the loop thread meanwhile."""
        self._run_loop(None, None)

    def run_for(self, seconds: float) -> None:
        """Run for ``seconds`` (or until :meth:`stop`)."""
        self._run_loop(self.time() + max(0.0, float(seconds)), None)

    def run_until(self, predicate: Callable[[], bool], timeout: float) -> bool:
        """Run until ``predicate()`` is true (checked after each batch); False on timeout or stop."""
        return self._run_loop(self.time() + max(0.0, float(timeout)), predicate)

    def _run_loop(
        self, deadline: Optional[float], predicate: Optional[Callable[[], bool]]
    ) -> bool:
        if self._closed:
            raise RuntimeError(f"scheduler {self.name} is closed")
        self._claim()
        try:
            while True:
                if predicate is not None and predicate():
                    return True
                with self._cond:
                    if self._stopping:
                        self._stopping = False
                        return False
                    now = self.time()
                    if deadline is not None and now >= deadline:
                        return False
                    limit = MAX_IDLE_WAIT_SEC
                    if deadline is not None:
                        limit = min(limit, deadline - now)
                    wait = self._next_wait(limit)
                    if wait > 0:
                        self._cond.wait(wait)
                    self._due(self.time())
                    batch = list(self._ready)
                    self._ready.clear()
                for handle in batch:
                    if handle.cancelled:
                        continue
                    self._run_handle(handle)
        finally:
            self._loop_thread = None

    def stop(self) -> None:
        """Ask :meth:`run` (or ``run_for`` / ``run_until``) to return after the current batch. Any thread."""
        with self._cond:
            self._stopping = True
            self._cond.notify()

    def close(self) -> None:
        """Stop subscriptions and workers and drop every pending callback. Idempotent."""
        if self._closed:
            return
        self._closed = True
        subscriber, self._subscriber = self._subscriber, None
        if subscriber is not None:
            subscriber.close()
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        with self._cond:
            self._ready.clear()
            self._timers.clear()
            self._cond.notify_all()
        client, self._redis_client = self._redis_client, None
        closer = getattr(client, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # noqa: BLE001
                log.debug("redis client close failed", exc_info=True)

    def __enter__(self) -> "Scheduler":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def pending(self) -> int:
        """Callbacks queued or timers armed (cancelled timers may still count until due)."""
        with self._cond:
            return len(self._ready) + sum(1 for _, _, h in self._timers if not h.cancelled)
