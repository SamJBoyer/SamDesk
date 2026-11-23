"""CLI entry for CloudRemoteManager."""

from __future__ import annotations

import argparse
import logging
import os


def cmd_run(_args: argparse.Namespace) -> None:
    from CloudRemoteManager.manager import main as manager_main

    manager_main()


def cmd_machines(_args: argparse.Namespace) -> None:
    """Print personal machine names — the first check that workers are connected."""
    from CloudRemoteManager.machines import list_personal_machines

    names = list_personal_machines()
    if not names:
        print("No personal machines. Check CURSOR_API_KEY and that a worker is connected.")
        return
    for name in names:
        print(name)


def cmd_runs(_args: argparse.Namespace) -> None:
    from CloudRemoteManager.manager import CloudRemoteManager

    manager = CloudRemoteManager(machines=lambda: [])
    live = manager.live_runs()
    if not live:
        print("No live runs.")
        return
    for agent_id, run in live:
        print(
            f"{agent_id}  {run['status']:<9} {run['machine']}  {run['title']}  {run['pr_url']}"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="CloudRemoteManager",
        description=(
            "CloudRemoteManager: listen for WORK on this member's input id, "
            "run a Cursor cloud agent on the selected local machine, and "
            "hand a GitHub PR off without publishing success CLOUDFINISHED."
        ),
    )
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="Start the WORK poller (default)")
    run.set_defaults(func=cmd_run)
    machines = sub.add_parser("machines", help="List personal machines and exit")
    machines.set_defaults(func=cmd_machines)
    runs = sub.add_parser("runs", help="List live REMOTERUN rows and exit")
    runs.set_defaults(func=cmd_runs)
    return parser


def main(argv: list[str] | None = None) -> None:
    try:
        from samdesk_contracts import NodeRuntime, configure_node_logging

        configure_node_logging("CursorRemoteFactory")
    except Exception:
        logging.basicConfig(
            level=os.environ.get("LOG_LEVEL", "INFO"),
            format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        )
        NodeRuntime = None  # type: ignore[assignment]
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        args.func = cmd_run
    if NodeRuntime is not None and getattr(args, "func", None) is cmd_run:
        with NodeRuntime.from_env("CursorRemoteFactory"):
            args.func(args)
        return
    if args.command is None:
        cmd_run(args)
        return
    args.func(args)


if __name__ == "__main__":
    main()
