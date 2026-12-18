"""CLI entry for ClaudeCloudManager: ``run`` (default), ``setup``, ``doctor``, ``runs``."""

from __future__ import annotations

import argparse
import logging
import os
import sys


def _redis():
    from samdesk_contracts import redis_connect, resolve_redis_url

    return redis_connect(resolve_redis_url())


def _client():
    from samdesk_contracts import get_secret

    key = get_secret("ANTHROPIC_API_KEY")
    if not key:
        return None, ""
    import anthropic

    return anthropic.Anthropic(api_key=key), key


def cmd_run(_args: argparse.Namespace) -> None:
    from ClaudeCloudManager.manager import main as manager_main

    manager_main()


def cmd_setup(args: argparse.Namespace) -> int:
    """Create or update the agent, environment and GitHub credential. Idempotent."""
    from samdesk_contracts.human_gate import resolve_github_token

    from ClaudeCloudManager.setup import SetupError, run_setup

    client, _key = _client()
    if client is None:
        print("ANTHROPIC_API_KEY is not set.", file=sys.stderr)
        return 1
    try:
        fields = run_setup(
            client,
            _redis(),
            github_token=resolve_github_token(),
            model=args.model or "",
        )
    except SetupError as exc:
        print(f"setup failed: {exc}", file=sys.stderr)
        return 1
    for name in ("agent_id", "agent_version", "environment_id", "vault_id", "model"):
        print(f"{name}: {fields[name]}")
    return 0


def cmd_doctor(_args: argparse.Namespace) -> int:
    """Check the key, the stored ids and the last account error. Changes nothing."""
    from samdesk_contracts.human_gate import resolve_github_token

    from ClaudeCloudManager.setup import run_doctor

    client, key = _client()
    ok, lines = run_doctor(
        client, _redis(), api_key=key, github_token=resolve_github_token()
    )
    print("\n".join(lines))
    return 0 if ok else 1


def cmd_runs(_args: argparse.Namespace) -> None:
    from ClaudeCloudManager.manager import ClaudeCloudManager

    live = ClaudeCloudManager().live_runs()
    if not live:
        print("No live runs.")
        return
    for session_id, run in live:
        print(f"{session_id}  {run['status']:<9} {run['title']}  {run['pr_url']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ClaudeCloudManager",
        description=(
            "ClaudeCloudManager: listen for WORK on this member's input id, run "
            "Claude Managed Agents sessions (API tokens) and hand a GitHub PR off."
        ),
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Start the WORK poller (default)").set_defaults(func=cmd_run)
    setup = sub.add_parser(
        "setup",
        help="Create or update the agent, environment and GitHub MCP credential (idempotent)",
    )
    setup.add_argument(
        "--model", default="", help="Model id for the agent (default claude-sonnet-5-5)"
    )
    setup.set_defaults(func=cmd_setup)
    sub.add_parser(
        "doctor", help="Check the key, stored ids and last account error"
    ).set_defaults(func=cmd_doctor)
    sub.add_parser("runs", help="List live CLAUDECLOUDRUN rows and exit").set_defaults(
        func=cmd_runs
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    try:
        from samdesk_contracts import NodeRuntime, configure_node_logging

        configure_node_logging("ClaudeCloudFactory")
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
    if NodeRuntime is not None and args.func is cmd_run:
        with NodeRuntime.from_env("ClaudeCloudFactory"):
            args.func(args)
        return
    result = args.func(args)
    if isinstance(result, int):
        raise SystemExit(result)


if __name__ == "__main__":
    main()
