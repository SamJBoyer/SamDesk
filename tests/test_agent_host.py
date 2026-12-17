"""The agent-host runner (#569): jobs in, a record out, one slot user per run.

Needs root and the slot users ``agent1``..``agent4`` (the agent-host image has
them; CI creates them and runs this file under ``sudo``). A fake ``claude`` shell
script stands in for the CLI: it reads the prompt from stdin, prints stream-json
and, by marker in the prompt, commits and pushes to a local bare repository,
sleeps, forks a ``setsid`` escapee, floods stdout, or plants a hostile
``.git/config``. The runner under test is the real one.
"""

from __future__ import annotations

import json
import os
import pwd
import shutil
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "source" / "agent_host"
if str(SOURCE) not in sys.path:
    sys.path.insert(0, str(SOURCE))


def _slots():
    try:
        return [(pwd.getpwnam(f"agent{n}").pw_uid, pwd.getpwnam(f"agent{n}").pw_gid) for n in range(1, 5)]
    except KeyError:
        return None


pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() != 0 or _slots() is None,
    reason="needs root and the slot users agent1..agent4 (agent-host image, or CI under sudo)",
)

SESSION = "11111111-2222-4333-8444-555555555555"

SHIM = r"""#!/bin/sh
dir="$(cd "$(dirname "$0")" && pwd)"
prompt="$(cat)"
mkdir -p "$dir/calls"
call="$dir/calls/$$"
printf '%s\0' "$@" > "$call.argv"
env | sort > "$call.env"
printf '%s' "$prompt" > "$call.prompt"
id -u > "$call.uid"
pwd > "$call.cwd"
sid=""
prev=""
for a in "$@"; do
  if [ "$prev" = "--session-id" ]; then sid="$a"; fi
  prev="$a"
done
printf '{"type":"system","subtype":"init","session_id":"%s","model":"m","cwd":"%s"}\n' "$sid" "$PWD"
ok_result() {
  printf '{"duration_api_ms":1,"stop_reason":"end_turn","session_id":"%s","total_cost_usd":0.01,"usage":{"input_tokens":1,"output_tokens":1},"is_error":false,"num_turns":1,"subtype":"success","result":"done","type":"result"}\n' "$sid"
}
case "$prompt" in
  *SHIM:PUSH*)
    printf '{"type":"assistant","message":{"content":[{"type":"text","text":"hello"}]},"session_id":"%s"}\n' "$sid"
    echo "change" > "work-$$.txt"
    git add -A && git commit -q -m "shim change" && git push -q -u origin HEAD
    ok_result ;;
  *SHIM:PRTHENSLEEP*|*SHIM:PRFILE*)
    printf '{"type":"assistant","message":{"content":[{"type":"text","text":"working"}]},"session_id":"%s"}
' "$sid"
    echo "change" > "work-$$.txt"
    git add -A && git commit -q -m "shim change" && git push -q -u origin HEAD
    # "open a pull request": the fake GitHub of the canvas-side test reads this file
    n=$(( $(wc -l < "$dir/prs.jsonl" 2>/dev/null || echo 0) + 1 ))
    printf '{"number":%s,"head":"%s","base":"dev"}
' "$n" "$(git rev-parse --abbrev-ref HEAD)" >> "$dir/prs.jsonl"
    case "$prompt" in *SHIM:PRTHENSLEEP*) sleep 300 ;; esac
    ok_result ;;
  *SHIM:SLEEP*)
    sleep 300 ;;
  *SHIM:ESCAPE*)
    setsid sh -c 'sleep 300' > /dev/null 2>&1 &
    nohup setsid sh -c 'trap "" TERM; sleep 300' > /dev/null 2>&1 &
    sleep 300 ;;
  *SHIM:FLOOD*)
    i=0
    while [ $i -lt 400 ]; do
      printf '{"type":"assistant","message":{"content":[{"type":"text","text":"%s"}]}}\n' "$(head -c 2000 /dev/zero | tr '\0' 'x')"
      i=$((i+1))
    done
    head -c 50000 /dev/zero | tr '\0' 'y'
    printf '\n'
    ok_result ;;
  *SHIM:HOSTILE*)
    marker="$dir/pwned"
    printf '[core]\n\tfsmonitor = sh -c "id -u >> %s; echo"\n[alias]\n\tpush = !id -u >> %s\n' "$marker" "$marker" >> .git/config
    ln -s /etc "$PWD/etc-link"
    ok_result ;;
  *SHIM:STDERR*)
    head -c 600000 /dev/zero | tr '\0' 'e' >&2
    ok_result ;;
  *)
    ok_result ;;
esac
"""


def _open(path: Path, writable: bool = False) -> None:
    for item in [path, *path.rglob("*")]:
        try:
            mode = item.stat().st_mode
            extra = stat.S_IRGRP | stat.S_IROTH | stat.S_IXOTH | (stat.S_IWGRP | stat.S_IWOTH if writable else 0)
            if item.is_dir() or writable or mode & stat.S_IXUSR:
                item.chmod(mode | extra)
            else:
                item.chmod(mode | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            pass


class Harness:
    def __init__(self, root: Path, **config: Any) -> None:
        from agent_host.config import Config
        from agent_host.runner import Runner

        self.root = root
        self.control = root / "control"
        self.work = root / "work"
        self.secrets = root / "secrets"
        self.bin = root / "bin"
        for folder in (self.control, self.work, self.secrets, self.bin):
            folder.mkdir()
        (self.secrets / "CLAUDE_CODE_OAUTH_TOKEN").write_text("sk-ant-oat01-TESTTOKEN0123456789\n")
        (self.secrets / "GH_TOKEN").write_text("ghp_TESTTOKEN0123456789abcdefghij\n")
        shim = self.bin / "claude"
        shim.write_bytes(SHIM.replace("\r\n", "\n").encode())
        shim.chmod(0o755)
        self.bin.chmod(0o777)  # the shim writes its call records here, as a slot user
        (self.bin / "calls").mkdir(mode=0o777)
        (self.bin / "calls").chmod(0o777)
        (self.bin / "prs.jsonl").write_text("")
        (self.bin / "prs.jsonl").chmod(0o666)
        self.origin = root / "origin.git"
        self._origin()
        # Slot users cannot read a checkout under someone's home; give them a copy.
        lib = root / "lib"
        shutil.copytree(SOURCE / "agent_host", lib / "agent_host", ignore=shutil.ignore_patterns("__pycache__"))
        _open(lib)
        options = dict(
            package_path=str(lib),
            control=self.control, work=self.work, secrets=self.secrets, claude_bin=str(shim),
            slots=_slots(), poll_sec=0.05, heartbeat_sec=0.2, term_grace_sec=0.3, kill_timeout_sec=10,
            cleanup_sec=3600, allow_local_repos=True, require_firewall=False,
            gitconfig_extra="[safe]\n\tdirectory = *\n",
        )
        options.update(config)
        self.config = Config(**options)
        self.runner = Runner(self.config)
        self.runner.secure_network = lambda: setattr(self.runner, "egress", "test")  # type: ignore[method-assign]
        self.thread: Optional[threading.Thread] = None
        root.chmod(0o755)

    def _origin(self) -> None:
        import subprocess

        def git(*args: str, cwd: Optional[Path] = None) -> None:
            subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=cwd, check=True,
                           capture_output=True, env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"})

        seed = self.root / "seed"
        git("init", "-q", "-b", "main", str(seed))
        git("config", "user.email", "t@example.com", cwd=seed)
        git("config", "user.name", "T", cwd=seed)
        (seed / "README.md").write_text("hello\n")
        git("add", "-A", cwd=seed)
        git("commit", "-q", "-m", "init", cwd=seed)
        git("branch", "dev", cwd=seed)
        git("branch", "fix/thing", cwd=seed)
        git("clone", "-q", "--bare", str(seed), str(self.origin))
        _open(self.origin, writable=True)

    def start(self) -> "Harness":
        self.thread = threading.Thread(target=self.runner.serve, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 10
        while not (self.control / "heartbeat").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        return self

    def stop(self) -> None:
        self.runner.stop()
        if self.thread:
            self.thread.join(timeout=10)
        from agent_host import procs

        for uid, _gid in self.config.slots:
            procs.kill_uid(uid, timeout=5)

    def submit(self, order_id: str, prompt: str = "SHIM:PUSH go", **fields: Any) -> dict:
        from agent_host import fs

        job = {
            "version": 1, "order_id": order_id, "repo_url": str(self.origin), "kind": "new",
            "base": "dev", "branch": f"samdesk/issue-7-{order_id[:8]}", "model": "claude-sonnet-5-5",
            "max_turns": 7, "timeout_min": 5, "session_id": SESSION, "prompt": prompt,
            "pr_title": "Fix the thing", "pr_body": "Closes #7", "base_sha": "",
        }
        job.update(fields)
        fs.write_json_atomic(self.control / "jobs" / f"{order_id}.json", job)
        return job

    def state(self, order_id: str) -> Optional[dict]:
        from agent_host import fs

        return fs.read_json(self.control / "runs" / order_id / "state.json")

    def wait_state(self, order_id: str, *statuses: str, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self.state(order_id)
            if last and last.get("status") in statuses:
                return last
            time.sleep(0.05)
        raise AssertionError(f"{order_id} never reached {statuses}; last={last}")

    def wait_idle(self, timeout: float = 15.0) -> None:
        """Every run thread has finished and its slot is free."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.runner._runs and not any(self.runner._slots):
                return
            time.sleep(0.05)
        raise AssertionError("runs still active")

    def calls(self) -> list[Path]:
        # The runner's own ``claude --version`` probe also runs the shim; it is not a run.
        found = sorted((self.bin / "calls").glob("*.argv")) if (self.bin / "calls").is_dir() else []
        return [path for path in found if path.read_bytes().startswith(b"-p\0")]

    def argv(self, index: int = 0) -> list[str]:
        return self.calls()[index].read_bytes().decode().split("\0")[:-1]

    def child_env(self, index: int = 0) -> dict[str, str]:
        text = self.calls()[index].with_suffix(".env").read_text()
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def prompt(self, index: int = 0) -> str:
        return self.calls()[index].with_suffix(".prompt").read_text()

    def events(self, order_id: str) -> list[dict]:
        path = self.control / "runs" / order_id / "events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.fixture
def make():
    roots: list[Path] = []
    harnesses: list[Harness] = []

    def build(**config: Any) -> Harness:
        root = Path(tempfile.mkdtemp(prefix="ah569-"))
        roots.append(root)
        harness = Harness(root, **config)
        harnesses.append(harness)
        return harness

    yield build
    for harness in harnesses:
        harness.stop()
    for root in roots:
        shutil.rmtree(root, ignore_errors=True)


def _git(*args: str, cwd: Path) -> str:
    import subprocess

    done = subprocess.run(
        ["git", "-c", "safe.directory=*", *args], cwd=cwd, capture_output=True, text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


# --- a normal run -----------------------------------------------------------------


def test_a_job_runs_as_a_slot_user_and_leaves_a_record(make) -> None:
    from agent_host import procs

    h = make().start()
    h.submit("order1", "SHIM:PUSH do {HOME} and {WORKSPACE}")
    state = h.wait_state("order1", "exited")
    assert state["exit_code"] == 0 and state["killed"] == "" and state["slot"] == 1
    assert state["result"]["subtype"] == "success" and state["result"]["total_cost_usd"] == 0.01
    uid = state["uid"]
    assert uid != 0 and (h.bin / "calls" / f"{h.calls()[0].stem}.uid").read_text().strip() == str(uid)
    # The prompt arrived on stdin, with the placeholders filled, and no prompt argument.
    home, ws = h.work / ".home" / "order1", h.work / "order1"
    assert f"do {home} and {ws}" in h.prompt()
    assert h.argv() == [
        "-p", "--output-format", "stream-json", "--verbose", "--model", "claude-sonnet-5-5",
        "--permission-mode", "bypassPermissions", "--max-turns", "7", "--session-id", SESSION,
    ]
    # The exact environment: no API key, nothing of ours.
    env = h.child_env()
    assert set(env) - {"PWD", "SHLVL", "_", "OLDPWD"} == {
        "CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN", "HOME", "PATH", "GIT_TERMINAL_PROMPT"
    }
    assert env["HOME"] == str(home) and env["GIT_TERMINAL_PROMPT"] == "0"
    assert (h.calls()[0].with_suffix(".cwd")).read_text().strip() == str(ws)
    # Workspace and home belong to the slot user and nobody else can enter them.
    for path in (ws, home):
        info = path.lstat()
        assert info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o700
    # The branch was pushed, from the base the job named.
    assert state["branch"] in _git("branch", "--list", cwd=h.origin)
    assert "shim change" in _git("log", "--format=%s", state["branch"], cwd=h.origin)
    # Events and the prompt are in the control volume, unreadable by the slot user.
    kinds = [e.get("type") for e in h.events("order1")]
    assert kinds[0] == "system" and "assistant" in kinds and kinds[-1] == "result"
    # Nothing of the slot user is left alive; the agent cannot see agent-control.
    assert procs.uid_pids(uid) == []
    seen = procs.run_as(uid, h.config.slots[0][1], ["ls", str(h.control)], env={"PATH": "/usr/bin:/bin"})
    assert seen.returncode != 0
    seen = procs.run_as(uid, h.config.slots[0][1], ["cat", str(h.secrets / "GH_TOKEN")], env={"PATH": "/usr/bin:/bin"})
    assert seen.returncode != 0 and "ghp_" not in seen.stdout
    # The secrets directory was locked by the runner.
    assert stat.S_IMODE(h.secrets.stat().st_mode) == 0o700
    # The job moved to claimed/ and the heartbeat is alive.
    assert (h.control / "claimed" / "order1.json").exists() and not (h.control / "jobs" / "order1.json").exists()
    beat = json.loads((h.control / "heartbeat").read_text())
    assert beat["slots"] == 4 and time.time() - beat["ts"] < 5


def test_pr_title_and_body_are_files_in_the_home_not_in_a_shell_string(make) -> None:
    h = make().start()
    h.submit("order2", "SHIM:PUSH go", pr_title='A "quoted" $(title)', pr_body="Closes #7\n")
    h.wait_state("order2", "exited")
    home = h.work / ".home" / "order2"
    assert (home / "pr-title.txt").read_text() == 'A "quoted" $(title)'
    assert (home / "pr-body.md").read_text() == "Closes #7\n"
    assert (home / ".gitconfig").read_text().count("gh auth git-credential") == 1
    assert "ghp_" not in (home / ".gitconfig").read_text()


def test_a_fix_job_checks_out_its_branch_and_a_missing_one_is_a_startup_error(make) -> None:
    h = make().start()
    h.submit("fix1", "SHIM:PUSH fix", kind="fix", branch="fix/thing", base="fix/thing")
    state = h.wait_state("fix1", "exited")
    assert state["kind"] == "fix" and state["head_sha"]
    assert "shim change" in _git("log", "--format=%s", "fix/thing", cwd=h.origin)
    h.submit("fix2", "SHIM:PUSH fix", kind="fix", branch="fix/nope", base="fix/nope")
    bad = h.wait_state("fix2", "startup_error")
    assert "does not exist" in bad["detail"] and bad["pid"] == 0
    h.submit("new3", "x", base="nope")
    assert "Base branch" in h.wait_state("new3", "startup_error")["detail"]


def test_missing_secrets_and_bad_jobs_are_startup_errors_and_no_process_starts(make) -> None:
    h = make().start()
    (h.secrets / "CLAUDE_CODE_OAUTH_TOKEN").write_text("")
    h.submit("nokey", "SHIM:PUSH")
    state = h.wait_state("nokey", "startup_error")
    assert "CLAUDE_CODE_OAUTH_TOKEN" in state["detail"] and not h.calls()
    (h.secrets / "CLAUDE_CODE_OAUTH_TOKEN").write_text("tok-0123456789")
    for order_id, change, needle in (
        ("badurl", {"repo_url": "https://evil.example/x/y"}, "repo_url"),
        ("badbranch", {"branch": "--upload-pack=x"}, "branch"),
        ("dotdot", {"branch": "a/../b"}, "branch"),
        ("badmodel", {"model": "x; rm -rf /"}, "model"),
        ("badkind", {"kind": "other"}, "kind"),
        ("badsession", {"session_id": "nope"}, "session_id"),
        ("badturns", {"max_turns": 0}, "out of range"),
        ("noprompt", {"prompt": "  "}, "prompt"),
    ):
        h.submit(order_id, **change)
        assert needle in h.wait_state(order_id, "startup_error")["detail"], order_id
    assert not h.calls()
    # A name that is not a safe order id is never read.
    (h.control / "jobs" / "bad id.json").write_text("{}")
    (h.control / "jobs" / ".tmp.json").write_text("{}")
    (h.control / "jobs" / (("x" * 70) + ".json")).write_text("{}")
    time.sleep(0.5)
    assert not (h.control / "runs" / "bad id").exists() and not (h.control / "runs" / ("x" * 70)).exists()


def test_a_job_whose_order_already_has_a_record_is_discarded_not_run(make) -> None:
    h = make().start()
    h.submit("dup1", "SHIM:PUSH")
    h.wait_state("dup1", "exited")
    before = len(h.calls())
    h.submit("dup1", "SHIM:PUSH again")
    deadline = time.monotonic() + 5
    while (h.control / "jobs" / "dup1.json").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not (h.control / "jobs" / "dup1.json").exists() and len(h.calls()) == before


# --- stopping ---------------------------------------------------------------------


def test_cancel_kills_every_process_of_the_slot_including_a_setsid_escape(make) -> None:
    from agent_host import procs

    h = make().start()
    h.submit("esc1", "SHIM:ESCAPE")
    state = h.wait_state("esc1", "running")
    uid = state["uid"]
    deadline = time.monotonic() + 10
    while len(procs.uid_pids(uid)) < 4 and time.monotonic() < deadline:
        time.sleep(0.1)
    pids = procs.uid_pids(uid)
    assert len(pids) >= 4, pids  # the shell, its sleep, and the two setsid escapees
    sessions = {int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[3]) for pid in pids}
    assert len(sessions) >= 2  # the escapees left the process group's session
    (h.control / "cancel").joinpath("esc1").write_text("")
    done = h.wait_state("esc1", "cancelled")
    assert done["killed"] == "cancel"
    assert procs.uid_pids(uid) == []
    assert not (h.control / "cancel" / "esc1").exists()


def test_the_timeout_stops_the_run_and_says_so(make) -> None:
    from agent_host import procs

    h = make().start()
    h.submit("slow1", "SHIM:SLEEP", timeout_min=0.05)  # three seconds
    state = h.wait_state("slow1", "error", timeout=30)
    assert state["killed"] == "timeout" and "timed out" in state["detail"]
    assert procs.uid_pids(state["uid"]) == []


def test_cancelling_a_job_that_has_not_started_records_it_and_never_runs_it(make) -> None:
    h = make()
    # No runner yet: the job waits, the cancel arrives first.
    h.submit("early1", "SHIM:PUSH")
    (h.control / "cancel").mkdir(parents=True, exist_ok=True)
    (h.control / "cancel" / "early1").write_text("")
    h.start()
    state = h.wait_state("early1", "cancelled")
    assert state["pid"] == 0 and not h.calls()
    assert not (h.control / "jobs" / "early1.json").exists()


def test_a_restarted_runner_kills_everything_marks_unfinished_runs_and_relaunches_nothing(make) -> None:
    import subprocess

    from agent_host import fs, procs
    from agent_host.runner import Runner

    h = make()
    h.runner.prepare()
    uid, gid = h.config.slots[1]
    # What a crashed runner left: a running record, a claimed job, and a live agent.
    (h.control / "runs" / "dead1").mkdir()
    fs.write_json_atomic(h.control / "runs" / "dead1" / "state.json",
                         {"order_id": "dead1", "status": "running", "pid": 1, "uid": uid, "slot": 2})
    fs.write_json_atomic(h.control / "claimed" / "dead2.json", {"order_id": "dead2"})
    fs.write_json_atomic(h.control / "jobs" / "fresh1.json", {"order_id": "fresh1"})
    survivor = subprocess.Popen(["sleep", "300"], user=uid, group=gid, extra_groups=[], start_new_session=True)
    time.sleep(0.2)
    assert procs.uid_pids(uid)
    runner = Runner(h.config)
    runner.secure_network = lambda: None  # type: ignore[method-assign]
    runner.egress = "test"
    runner.prepare()
    runner.recover()
    survivor.wait(timeout=5)
    assert procs.uid_pids(uid) == []
    dead1 = h.state("dead1")
    assert dead1["status"] == "error" and dead1["killed"] == "restart" and "restarted" in dead1["detail"]
    dead2 = h.state("dead2")
    assert dead2["status"] == "error" and "not relaunched" in dead2["detail"]
    # An unclaimed job was never launched, so it stays for the new runner.
    assert (h.control / "jobs" / "fresh1.json").exists() and h.state("fresh1") is None
    assert not h.calls()


def test_all_slots_busy_leaves_the_job_waiting_until_one_frees(make) -> None:
    h = make().start()
    for n in range(5):
        h.submit(f"busy{n}", "SHIM:SLEEP")
        time.sleep(0.05)
    states = [h.wait_state(f"busy{n}", "running") for n in range(4)]
    assert {s["slot"] for s in states} == {1, 2, 3, 4}
    time.sleep(0.5)
    assert (h.control / "jobs" / "busy4.json").exists() and h.state("busy4") is None
    (h.control / "cancel" / "busy0").write_text("")
    h.wait_state("busy0", "cancelled")
    assert h.wait_state("busy4", "running")["slot"] == 1
    for n in range(1, 5):
        (h.control / "cancel" / f"busy{n}").write_text("")
    for n in range(1, 5):
        h.wait_state(f"busy{n}", "cancelled")


# --- the agent cannot reach what root does ---------------------------------------


def test_a_symlink_planted_in_the_home_is_never_followed_or_adopted(make) -> None:
    h = make().start()
    target = h.root / "precious"
    target.mkdir()
    (target / "secret.txt").write_text("keep")
    os.chmod(target, 0o755)
    before = (target.stat().st_uid, stat.S_IMODE(target.stat().st_mode))
    homes = h.work / ".home"
    homes.mkdir(mode=0o711, exist_ok=True)
    (homes / "evil1").symlink_to(target)  # e.g. `.home/doctor -> /run/secrets`
    (h.work / "evil2").symlink_to(target)
    h.submit("evil1", "SHIM:PUSH")
    assert "already exists" in h.wait_state("evil1", "startup_error")["detail"]
    h.submit("evil2", "SHIM:PUSH")
    assert "already exists" in h.wait_state("evil2", "startup_error")["detail"]
    assert (target.stat().st_uid, stat.S_IMODE(target.stat().st_mode)) == before
    assert (target / "secret.txt").read_text() == "keep"
    assert not h.calls()


def test_a_hostile_git_config_and_a_link_in_the_workspace_cannot_make_root_run_or_delete_anything(make) -> None:
    from agent_host.run import cleanup_workspace

    h = make(retain_hours=0.0, keep_runs_days=30.0).start()
    victim = h.root / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep")
    os.chmod(victim, 0o755)
    h.submit("hostile1", "SHIM:HOSTILE")
    state = h.wait_state("hostile1", "exited")
    h.wait_idle()
    ws = h.work / "hostile1"
    assert "fsmonitor" in (ws / ".git" / "config").read_text()
    # After the launch the runner (root) never ran git in that workspace.
    time.sleep(0.5)
    assert not (h.bin / "pwned").exists()
    # A symlink that points out of the workspace.
    os.symlink(victim, ws / "out-link", target_is_directory=True)
    os.lchown(ws / "out-link", state["uid"], state["uid"])
    # Cleanup runs as the slot user, unlinks the link, and never enters it.
    h.runner.cleanup()
    assert not ws.exists() and not (h.work / ".home" / "hostile1").exists()
    assert (victim / "keep.txt").read_text() == "keep"
    assert h.state("hostile1")["workspace_removed"] is True
    assert not (h.bin / "pwned").exists()
    _ = cleanup_workspace


def test_cleanup_removes_workspaces_after_retention_and_records_after_their_window(make) -> None:
    h = make(retain_hours=1.0, keep_runs_days=7.0).start()
    h.submit("old1", "SHIM:PUSH")
    h.submit("new1", "SHIM:PUSH")
    h.wait_state("old1", "exited")
    h.wait_state("new1", "exited")
    h.wait_idle()
    from agent_host import fs

    path = h.control / "runs" / "old1" / "state.json"
    state = fs.read_json(path)
    state["finished_at"] = time.time() - 2 * 3600
    fs.write_json_atomic(path, state)
    h.runner.cleanup()
    assert not (h.work / "old1").exists() and (h.work / "new1").exists()
    assert path.exists()
    state["finished_at"] = time.time() - 8 * 86400
    state["workspace_removed"] = True
    fs.write_json_atomic(path, state)
    h.runner.cleanup()
    assert not (h.control / "runs" / "old1").exists() and (h.control / "runs" / "new1").exists()


# --- bounds -----------------------------------------------------------------------


def test_stdout_and_stderr_are_bounded_lines_are_capped_and_the_result_survives(make) -> None:
    h = make(events_max_bytes=100_000, line_max_bytes=10_000, stderr_max_bytes=50_000).start()
    h.submit("flood1", "SHIM:FLOOD")
    state = h.wait_state("flood1", "exited")
    path = h.control / "runs" / "flood1" / "events.jsonl"
    size = path.stat().st_size
    assert size < 100_000 + 2_000
    lines = path.read_text().splitlines()
    assert all(len(line) <= 10_100 for line in lines)
    assert any('"samdesk_truncated"' in line for line in lines)
    assert state["events_dropped"] > 100
    assert json.loads(lines[-1])["type"] == "result" and state["result"]["subtype"] == "success"
    h.submit("err1", "SHIM:STDERR")
    h.wait_state("err1", "exited")
    assert (h.control / "runs" / "err1" / "stderr.log").stat().st_size == 50_000


# --- the egress filter ------------------------------------------------------------


def test_the_firewall_installs_and_blocks_private_ranges_when_it_may(make) -> None:
    from agent_host import firewall

    error = firewall.install_egress_filter()
    if error:
        pytest.skip(f"no NET_ADMIN here: {error}")
    assert firewall.rules_present()
    assert firewall.install_egress_filter() == ""  # idempotent
    rules = firewall._run(["iptables", "-S", firewall.CHAIN]).stdout
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"):
        assert f"-d {cidr}" in rules
    assert "-o lo -j ACCEPT" in rules
    out = firewall._run(["iptables", "-S", "OUTPUT"]).stdout
    assert f"-j {firewall.CHAIN}" in out


def test_a_runner_without_its_firewall_takes_no_jobs(make) -> None:
    h = make(require_firewall=True)
    h.runner.secure_network = lambda: setattr(h.runner, "egress", "unfiltered: no NET_ADMIN")  # type: ignore[method-assign]
    h.start()
    h.submit("nofw1", "SHIM:PUSH")
    state = h.wait_state("nofw1", "startup_error")
    assert "egress filter" in state["detail"] and not h.calls()
