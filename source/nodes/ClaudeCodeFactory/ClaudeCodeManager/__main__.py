"""CLI entry for ClaudeCodeManager: run the back-end, list runs, check the wiring."""

from __future__ import annotations

import argparse
import logging
import os
import sys


def cmd_run(_args: argparse.Namespace) -> int:
    from ClaudeCodeManager.manager import main as manager_main

    manager_main()
    return 0


def cmd_runs(_args: argparse.Namespace) -> int:
    from ClaudeCodeManager.manager import ClaudeCodeManager

    live = ClaudeCodeManager().live_runs()
    if not live:
        print("No live runs.")
        return 0
    for run_key, run in live:
        print(
            f"{run_key}  {run['status']:<9} pid={run.get('pid') or '-'}  "
            f"{run.get('branch') or '-'}  {run['title']}  {run['pr_url']}"
        )
    return 0


def cmd_doctor(_args: argparse.Namespace) -> int:
    """Check the canvas side of the channel: the volume, the runner's heartbeat and what it reports.

    The CLI, its auth and a dry run belong to agent-host, which this process cannot
    (and must not be able to) reach: ``docker compose exec agent-host python3 -m
    agent_host doctor``.
    """
    from samdesk_contracts import get_secret

    from ClaudeCodeManager.control import AgentControl

    failures = 0

    def report(ok: bool, label: str, detail: str = "") -> None:
        nonlocal failures
        if not ok:
            failures += 1
        print(f"[{'ok' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))

    control = AgentControl()
    report(control.root.is_dir(), "agent-control volume", str(control.root))
    report(bool(get_secret("GH_TOKEN")), "GH_TOKEN (the canvas looks up the agent's pull request)")
    print("[info] CLAUDE_CODE_OAUTH_TOKEN lives in agent-host only; this process never has it")
    age = control.heartbeat_age()
    report(control.runner_alive(), "agent-host heartbeat",
           "none" if age is None else f"{age:.0f}s ago")
    info = control.info() or {}
    if info:
        report(info.get("egress") == "filtered", "agent-host egress filter", str(info.get("egress")))
        report(bool(info.get("claude")), "claude in agent-host", str(info.get("claude")))
        secrets = info.get("secrets") or {}
        report(bool(secrets.get("CLAUDE_CODE_OAUTH_TOKEN")), "CLAUDE_CODE_OAUTH_TOKEN in agent-host")
        report(bool(secrets.get("AGENT_GH_TOKEN")), "AGENT_GH_TOKEN in agent-host")
        print(f"[info] git: {info.get('git')}; gh: {info.get('gh')}; slots: {info.get('slots')}")
    print("[info] for the CLI auth check and a one-turn dry run: "
          "docker compose exec agent-host python3 -m agent_host doctor")
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ClaudeCodeManager",
        description=(
            "ClaudeCodeManager: listen for WORK, hand each order to the agent-host runner "
            "(Claude Code on subscription usage), and settle it from GitHub."
        ),
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Start the WORK poller (default)").set_defaults(func=cmd_run)
    sub.add_parser("runs", help="List live CLAUDECODERUN rows and exit").set_defaults(func=cmd_runs)
    sub.add_parser("doctor", help="Check agent-control and the runner's heartbeat").set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> None:
    try:
        from samdesk_contracts import NodeRuntime, configure_node_logging

        configure_node_logging("ClaudeCodeFactory")
    except Exception:
        logging.basicConfig(
            level=os.environ.get("LOG_LEVEL", "INFO"),
            format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        )
        NodeRuntime = None  # type: ignore[assignment]
    args = build_parser().parse_args(argv)
    func = getattr(args, "func", cmd_run)
    if NodeRuntime is not None and func is cmd_run:
        with NodeRuntime.from_env("ClaudeCodeFactory"):
            func(args)
        return
    sys.exit(func(args) or 0)


if __name__ == "__main__":
    main()
