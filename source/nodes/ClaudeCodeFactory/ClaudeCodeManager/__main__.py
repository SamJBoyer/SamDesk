"""CLI entry for ClaudeCodeManager: run the back-end, list runs, check the install."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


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


def _run(argv: list[str], env: dict[str, str], cwd: str, timeout: float) -> subprocess.CompletedProcess:
    from ClaudeCodeManager import workspace as ws

    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        **ws.spawn_identity(),
    )


def cmd_doctor(args: argparse.Namespace) -> int:
    """Check the install: CLI version, secrets, auth, and a one-line dry run.

    The dry run asks Claude for one word on the subscription (one turn). Pass
    ``--no-run`` to skip it. Secret values are never printed.
    """
    from samdesk_contracts import get_secret
    from samdesk_contracts.wire.factory import DEFAULT_ANTHROPIC_MODEL

    from ClaudeCodeManager import workspace as ws
    from ClaudeCodeManager.runtime import ClaudeCodeFactory

    failures = 0

    def report(ok: bool, label: str, detail: str = "") -> None:
        nonlocal failures
        if not ok:
            failures += 1
        print(f"[{'ok' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))

    runtime = ClaudeCodeFactory()
    oauth = get_secret("CLAUDE_CODE_OAUTH_TOKEN")
    gh_token = get_secret("GH_TOKEN")
    report(bool(oauth), "CLAUDE_CODE_OAUTH_TOKEN", "set" if oauth else "not set (run `claude setup-token`)")
    report(bool(gh_token), "GH_TOKEN", "set" if gh_token else "not set (the agent opens its own PR)")
    print("[info] ANTHROPIC_API_KEY is never passed to the claude process")

    try:
        workdir = runtime.workdir()
        report(workdir.is_dir() and os.access(workdir, os.W_OK), "AGENT_WORKDIR", str(workdir))
    except Exception as exc:  # noqa: BLE001
        report(False, "AGENT_WORKDIR", str(exc))
        workdir = Path(tempfile.gettempdir())
    try:
        who = ws.agent_identity()
        report(True, "agent user", f"uid {who[0]}" if who else "not root: running as the current user")
    except KeyError:
        report(False, "agent user", "this process is root and the image has no `agent` user")
        return 1

    found = shutil.which(runtime.claude_bin)
    report(bool(found), "claude binary", found or f"{runtime.claude_bin!r} not on PATH")
    if not found:
        return 1
    home = runtime._prepare_home("doctor")
    env = ws.child_env(home=str(home), oauth_token=oauth, gh_token=gh_token)
    work = Path(tempfile.mkdtemp(prefix="doctor-", dir=str(workdir)))
    ws.give_to_agent(work)
    try:
        version = _run([found, "--version"], env, str(work), 60)
        report(version.returncode == 0, "claude --version", version.stdout.strip() or version.stderr.strip())
        for tool in ("git", "gh"):
            done = _run([tool, "--version"], env, str(work), 30)
            report(done.returncode == 0, f"{tool} --version", (done.stdout or done.stderr).splitlines()[0] if (done.stdout or done.stderr) else "")
        status = _run([found, "auth", "status"], env, str(work), 60)
        try:
            info = json.loads(status.stdout)
            report(bool(info.get("loggedIn")), "claude auth status", f"loggedIn={info.get('loggedIn')} method={info.get('authMethod')}")
        except ValueError:
            report(False, "claude auth status", (status.stdout or status.stderr).strip()[:200])
        if not args.no_run:
            dry = _run(
                [
                    found,
                    "-p",
                    "Reply with the single word OK.",
                    "--output-format",
                    "json",
                    "--max-turns",
                    "1",
                    "--model",
                    args.model or DEFAULT_ANTHROPIC_MODEL,
                    "--permission-mode",
                    "bypassPermissions",
                ],
                env,
                str(work),
                180,
            )
            line = (dry.stdout or dry.stderr).strip()
            try:
                body = json.loads(dry.stdout)
                ok = dry.returncode == 0 and not body.get("is_error")
                line = f"{str(body.get('result') or '')[:80]!r} cost=${body.get('total_cost_usd')}"
            except ValueError:
                ok = False
            report(ok, "dry run (one turn)", ws.scrub(line, oauth, gh_token)[:200])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ClaudeCodeManager",
        description=(
            "ClaudeCodeManager: listen for WORK, run the Claude Code CLI in this "
            "container on subscription usage, and hand the pull request it opens "
            "to GitHub."
        ),
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Start the WORK poller (default)").set_defaults(func=cmd_run)
    sub.add_parser("runs", help="List live CLAUDECODERUN rows and exit").set_defaults(func=cmd_runs)
    doctor = sub.add_parser("doctor", help="Check the CLI, secrets, auth, and a one-turn dry run")
    doctor.add_argument("--no-run", action="store_true", help="skip the dry run (it uses subscription usage)")
    doctor.add_argument("--model", default="", help="model for the dry run")
    doctor.set_defaults(func=cmd_doctor)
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
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", cmd_run)
    if NodeRuntime is not None and func is cmd_run:
        with NodeRuntime.from_env("ClaudeCodeFactory"):
            func(args)
        return
    sys.exit(func(args) or 0)


if __name__ == "__main__":
    main()
