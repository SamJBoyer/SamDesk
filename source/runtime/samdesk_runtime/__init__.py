"""SamDesk runtime: what a graph runner runs node models on, with no display.

Graph runners project (#492), wave 1. ``source/contracts/redis/runner.md`` is
the design; ``samdesk_contracts.runner`` holds the contract this package
implements. It imports ``samdesk_contracts`` and the standard library only:
no Dear PyGui, no ``samdesk_ui``, ``samdesk_engine`` or ``samdesk_canvas``
(``tests/test_package_boundaries.py``).

- :class:`Scheduler` (``scheduler``): one single-thread event loop per runner.
  ``call_soon`` / ``call_later`` / ``call_at`` / ``call_every`` (the logic
  tick), ``submit`` (worker offload, callbacks back on the loop),
  ``subscribe`` (Redis pub/sub through one subscriber thread), ``run`` /
  ``run_once`` / ``run_for`` / ``run_until`` / ``stop`` / ``close``.
- :class:`HeadlessBus` and :class:`MemberPort` (``bus``): a graph's cables.
  ``MemberPort`` is the ``ModelPort`` a model gets in its ``ModelContext``.
- :class:`ModelHost` and :class:`Member` (``host``): build, wire, start, tick,
  serve actions, reload, stop. The runner process wraps it with the Redis
  protocol.
- :class:`RunnerError` (``errors``): a refusal with a protocol error code.

``samdesk_runtime.runner`` (wave 2) is the graph runner process
(``python -m samdesk_runtime.runner --graph <name>``); it is not imported here.
"""

from samdesk_runtime.bus import Cable, HeadlessBus, MemberPort, json_ready
from samdesk_runtime.errors import RunnerError
from samdesk_runtime.host import Member, ModelHost, load_work_message
from samdesk_runtime.scheduler import Handle, Repeating, Scheduler
from samdesk_runtime.subscriptions import RedisSubscriber, Subscription

__all__ = [
    "Cable",
    "Handle",
    "HeadlessBus",
    "Member",
    "MemberPort",
    "ModelHost",
    "RedisSubscriber",
    "Repeating",
    "RunnerError",
    "Scheduler",
    "Subscription",
    "json_ready",
    "load_work_message",
]
