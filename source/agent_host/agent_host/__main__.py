"""``python3 -m agent_host``: the runner (default) or ``doctor``.

    docker compose exec agent-host python3 -m agent_host doctor [--no-run]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

from agent_host import fs, procs
from agent_host.config import SECRET_GH, SECRET_OAUTH, Config
from agent_host.redact import Redactor
from agent_host.run import TERMINAL, read_secret


def idle_slot(config: Config):
    """The index of a slot with no run and no process, or ``None``.

    ``doctor`` runs next to the runner, so it only ever uses a slot the runner is
    not using, and never kills anything it did not start.
    """
    busy = set()
    for number in range(1, len(config.slots) + 1):
        if (config.control / "reserved" / str(number)).exists():
            busy.add(number - 1)
    for path in (config.control / "runs").glob("*/state.json"):
        state = fs.read_json(path) or {}
        if state.get("status") not in TERMINAL and str(state.get("slot") or "").isdigit():
            busy.add(int(state["slot"]) - 1)
    for index, (uid, _gid) in enumerate(config.slots):
        if index not in busy and not procs.uid_pids(uid):
            return index
    return None


def reserve_slot(config: Config):
    """Take an idle slot for ``doctor``: ``(index, reservation path)``, or ``(None, None)``.

    The reservation is a file the runner honours (it hands no job that slot), created
    with ``O_EXCL`` so two doctors cannot share it. After it exists the slot is checked
    again, so a job the runner claimed in between is noticed and nothing is killed.
    """
    folder = config.control / "reserved"
    folder.mkdir(parents=True, exist_ok=True)
    for index in range(len(config.slots)):
        path = folder / str(index + 1)
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            continue
        busy = False
        for state_path in (config.control / "runs").glob("*/state.json"):
            state = fs.read_json(state_path) or {}
            if state.get("status") not in TERMINAL and str(state.get("slot")) == str(index + 1):
                busy = True
        if busy or procs.uid_pids(config.slots[index][0]):
            path.unlink(missing_ok=True)
            continue
        return index, path
    return None, None


def cmd_run(_args: argparse.Namespace) -> int:
    from agent_host.runner import run_forever

    run_forever()
    return 0


def cmd_doctor(args: argparse.Namespace, config: Config = None) -> int:
    """CLI version, secrets (names only), the egress filter, auth, and a one-turn dry run."""
    from agent_host import firewall

    config = config or Config()
    failures = 0

    def report(ok: bool, label: str, detail: str = "") -> None:
        nonlocal failures
        if not ok:
            failures += 1
        print(f"[{'ok' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))

    oauth = read_secret(config, SECRET_OAUTH)
    gh = read_secret(config, SECRET_GH)
    report(bool(oauth), "CLAUDE_CODE_OAUTH_TOKEN", "set" if oauth else "not set (run `claude setup-token`)")
    report(bool(gh), "AGENT_GH_TOKEN", "set" if gh else "not set (a fine-grained token for the target repositories)")
    print("[info] ANTHROPIC_API_KEY is never passed to the claude process")
    report(firewall.rules_present(), "egress filter", "installed" if firewall.rules_present() else "missing")
    found = shutil.which(config.claude_bin)
    report(bool(found), "claude binary", found or "not found")
    if not found:
        return 1
    index, reservation = reserve_slot(config)
    if index is None:
        report(False, "idle slot", "every slot is running, held or has a process; try again when a run finishes")
        return 1
    uid, gid = config.slots[index]
    filtered = firewall.rules_present()
    redactor = Redactor((oauth, gh))
    home = Path(tempfile.mkdtemp(prefix="doctor-", dir=str(config.work)))
    os.chown(home, uid, gid)
    tmp = home / "tmp"
    tmp.mkdir(mode=0o700)
    os.chown(tmp, uid, gid)
    # The same environment a job gets (six names), and the same process limit.
    env = {"CLAUDE_CODE_OAUTH_TOKEN": oauth, "GH_TOKEN": gh, "HOME": str(home), "PATH": config.path,
           "GIT_TERMINAL_PROMPT": "0", "TMPDIR": str(tmp)}
    try:
        limit = procs.nproc_prefix(config.nproc_limit, config.path)
    except FileNotFoundError as exc:
        report(False, "prlimit", str(exc))
        limit = []
    try:
        for argv in ([found, "--version"], ["git", "--version"], ["gh", "--version"]):
            done = procs.run_as(uid, gid, argv, env=env, cwd=str(home), timeout=60)
            text = (done.stdout or done.stderr).strip().splitlines()
            report(done.returncode == 0, " ".join(argv[-2:] if argv[0] == found else argv), text[0] if text else "")
        status = procs.run_as(uid, gid, [found, "auth", "status"], env=env, cwd=str(home), timeout=60)
        try:
            info = json.loads(redactor.text(status.stdout))
            report(bool(info.get("loggedIn")), "claude auth status", f"loggedIn={info.get('loggedIn')} method={info.get('authMethod')}")
        except ValueError:
            report(False, "claude auth status", redactor.text((status.stdout or status.stderr).strip())[:200])
        if not args.no_run and not filtered:
            report(False, "dry run", "skipped: the egress filter is not installed, so the agent would not be isolated")
        elif not args.no_run:
            dry = procs.run_as(
                uid, gid,
                [*limit, found, "-p", "Reply with the single word OK.", "--output-format", "json",
                 "--max-turns", "1", "--model", args.model or "claude-sonnet-5-5",
                 "--permission-mode", "bypassPermissions"],
                env=env, cwd=str(home), timeout=180,
            )
            line = (dry.stdout or dry.stderr).strip()
            try:
                body = json.loads(dry.stdout)
                ok = dry.returncode == 0 and not body.get("is_error")
                line = f"{str(body.get('result') or '')[:80]!r} cost=${body.get('total_cost_usd')}"
            except ValueError:
                ok = False
            report(ok, "dry run (one turn)", redactor.text(line)[:200])
    finally:
        # The slot is reserved, so no job is running on it and this kills only doctor's own.
        procs.kill_uid(uid, timeout=10)
        shutil.rmtree(home, ignore_errors=True)
        reservation.unlink(missing_ok=True)
    return 1 if failures else 0


def main(argv=None) -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    parser = argparse.ArgumentParser(prog="agent_host")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="take jobs from agent-control (default)").set_defaults(func=cmd_run)
    doctor = sub.add_parser("doctor", help="check the CLI, secrets, auth and a one-turn dry run")
    doctor.add_argument("--no-run", action="store_true", help="skip the dry run (it uses subscription usage)")
    doctor.add_argument("--model", default="")
    doctor.set_defaults(func=cmd_doctor)
    args = parser.parse_args(argv)
    sys.exit(getattr(args, "func", cmd_run)(args) or 0)


if __name__ == "__main__":
    main()
