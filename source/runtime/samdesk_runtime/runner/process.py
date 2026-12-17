"""The runner's command line: read the Supervisor's environment and run one graph."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Optional, Sequence

from samdesk_contracts.discovery import apply_import_path
from samdesk_contracts.node_logging import configure_node_logging
from samdesk_contracts.paths import resolve_worktree_root
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.supervisor_client import resolve_redis_url

from samdesk_runtime.runner.graph_runner import EXIT_BAD_GRAPH, EXIT_FAILED, GraphRunner

ENV_GRAPHS_ROOT = "SAMDESK_GRAPHS_ROOT"


def graphs_root() -> Path:
    """``SAMDESK_GRAPHS_ROOT`` (set by the Supervisor), else ``<checkout>/graphs``."""
    env = (os.environ.get(ENV_GRAPHS_ROOT) or "").strip()
    if env:
        return Path(env).expanduser()
    return resolve_worktree_root() / "graphs"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m samdesk_runtime.runner")
    parser.add_argument("--graph", required=True, help="graph name: the file stem under SAMDESK_GRAPHS_ROOT")
    args = parser.parse_args(argv)
    log = configure_node_logging("samdesk.runner")
    try:
        graph = rp.check_graph(args.graph)
    except rp.ProtocolError as exc:
        log.error("%s", exc.detail)
        return EXIT_BAD_GRAPH
    runner_id = (os.environ.get(rp.ENV_RUNNER_ID) or "").strip()
    if not runner_id:
        # The Supervisor names each process; a runner never makes up its own id.
        log.error("%s is not set; a runner is started by the Supervisor", rp.ENV_RUNNER_ID)
        return EXIT_BAD_GRAPH
    env_graph = (os.environ.get(rp.ENV_GRAPH) or "").strip()
    if env_graph and env_graph != graph:
        log.error("%s=%r does not match --graph %r", rp.ENV_GRAPH, env_graph, graph)
        return EXIT_BAD_GRAPH
    apply_import_path()
    root = graphs_root()
    redis_url = resolve_redis_url()
    log.info("Runner %s for graph %s pid=%s file=%s", runner_id, graph, os.getpid(), root / f"{graph}.json")
    runner = GraphRunner(graph, runner_id=runner_id, redis_url=redis_url, graphs_root=root)

    def on_signal(_signum, _frame) -> None:
        runner.on_signal(EXIT_FAILED)

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, on_signal)
            except (OSError, ValueError):
                pass
    code = runner.main()
    log.info("Runner %s for graph %s exits with code %d", runner_id, graph, code)
    logging.shutdown()
    return code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
