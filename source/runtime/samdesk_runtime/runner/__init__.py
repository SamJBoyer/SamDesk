"""The graph runner process: ``python -m samdesk_runtime.runner --graph <name>``.

One OS process per running graph (``source/contracts/redis/runner.md``). The
Supervisor spawns it with cwd ``source/`` and env ``SAMDESK_RUNNER_ID``,
``SAMDESK_GRAPH``, ``REDIS_URL``, ``SAMDESK_LOG_PATH``, ``SAMDESK_GRAPHS_ROOT``.

- :class:`GraphRunner` (``graph_runner``): loads and runs the graph, serves the
  protocol.
- :class:`ModelCatalog` (``catalog``): node name → model class, re-imported on
  reload.
- :class:`Liveness` (``liveness``): heartbeat, Redis-down and no-Supervisor exits.
- :func:`main` (``process``): the command line.
"""

from samdesk_runtime.runner.catalog import ModelCatalog, ModelEntry
from samdesk_runtime.runner.graph_runner import GraphRunner
from samdesk_runtime.runner.liveness import Liveness
from samdesk_runtime.runner.process import main

__all__ = ["GraphRunner", "Liveness", "ModelCatalog", "ModelEntry", "main"]
