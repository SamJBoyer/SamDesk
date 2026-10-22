"""CLI entry for SchedulerManager."""

from __future__ import annotations

import argparse
import logging
import os


def cmd_run(_args: argparse.Namespace) -> None:
    from SchedulerManager.manager import main as manager_main

    manager_main()


def cmd_jobs(_args: argparse.Namespace) -> None:
    from SchedulerManager.manager import SchedulerManager

    manager = SchedulerManager()
    jobs = manager.list_jobs()
    if not jobs:
        print("No scheduled jobs.")
        return
    for job in jobs:
        after = f" after {job['after']}" if job.get("after") else ""
        print(
            f"{job['order_id'][:8]}  {job['status']:<8} {job['title']}{after}"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="SchedulerManager",
        description=(
            "SchedulerManager: listen for WORK on this member's sink id, "
            "hold orders, and release them onto cabled factory sinks."
        ),
    )
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="Start the WORK poller (default)")
    run.set_defaults(func=cmd_run)
    jobs = sub.add_parser("jobs", help="List held jobs and exit")
    jobs.set_defaults(func=cmd_jobs)
    return parser


def main(argv: list[str] | None = None) -> None:
    try:
        from samdesk_contracts import NodeRuntime, configure_node_logging

        configure_node_logging("scheduler")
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
        with NodeRuntime.from_env("scheduler"):
            args.func(args)
        return
    if args.command is None:
        cmd_run(args)
        return
    args.func(args)


if __name__ == "__main__":
    main()
