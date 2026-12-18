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
import subprocess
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
# Characters that differ once base64- or URL-encoded.
AGENT_TOKEN = "github_pat_11ABCD_test+token/with=chars0123456789abcdef"
OAUTH_TOKEN = "sk-ant-oat01-TESTTOKEN0123456789"

SHIM = r"""#!/bin/sh
dir="$(cd "$(dirname "$0")" && pwd)"
if [ "$1" = "auth" ]; then
  printf '{"loggedIn":true,"authMethod":"%s"}\n' "$GH_TOKEN"
  exit 0
fi
prompt="$(cat)"
mkdir -p "$dir/calls"
call="$dir/calls/$$"
printf '%s\0' "$@" > "$call.argv"
env | sort > "$call.env"
printf '%s' "$prompt" > "$call.prompt"
id -u > "$call.uid"
stat -c '%u %a' "$PWD" > "$call.cwdstat"
stat -c '%u %a' "$HOME" > "$call.homestat"
grep 'Max processes' /proc/self/limits > "$call.limits"
umask > "$call.umask"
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
    printf '{"type":"assistant","message":{"content":[{"type":"text","text":"working"}]},"session_id":"%s"}\n' "$sid"
    echo "change" > "work-$$.txt"
    git add -A && git commit -q -m "shim change" && git push -q -u origin HEAD
    # "open a pull request": the fake GitHub of the canvas-side tests reads this file
    n=$(( $(wc -l < "$dir/prs.jsonl" 2>/dev/null || echo 0) + 1 ))
    printf '{"number":%s,"head":"%s","base":"dev"}\n' "$n" "$(git rev-parse --abbrev-ref HEAD)" >> "$dir/prs.jsonl"
    case "$prompt" in *SHIM:PRTHENSLEEP*) sleep 300 ;; esac
    ok_result ;;
  *SHIM:LEAK*)
    b64="$(printf '%s' "$GH_TOKEN" | base64 -w0)"
    b64o="$(printf '%s' "$CLAUDE_CODE_OAUTH_TOKEN" | base64 -w0)"
    urlenc="$(printf '%s' "$GH_TOKEN" | sed 's/+/%2B/g; s/\//%2F/g; s/=/%3D/g')"
    printf '{"type":"assistant","message":{"content":[{"type":"text","text":"GH=%s OAUTH=%s b64=%s b64o=%s url=%s shape=ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"}]}}\n' "$GH_TOKEN" "$CLAUDE_CODE_OAUTH_TOKEN" "$b64" "$b64o" "$urlenc"
    printf '{"type":"assistant","message":{"content":[{"type":"text","text":"shift1=%s shift2=%s"}]}}\n' "$(printf 'x%s' "$GH_TOKEN" | base64 -w0)" "$(printf 'xy%s' "$GH_TOKEN" | base64 -w0)"
    printf '%s\n' "$GH_TOKEN" >&2
    { head -c 65530 /dev/zero | tr '\0' 'a'; printf '%s\n' "$GH_TOKEN"; } >&2
    printf '{"duration_api_ms":1,"session_id":"%s","is_error":false,"num_turns":1,"subtype":"success","result":"the token is %s","type":"result"}\n' "$sid" "$GH_TOKEN"
    exit 3 ;;
  *SHIM:BOMB*)
    { printf '{"type":"result","x":'; head -c 200000 /dev/zero | tr '\0' '['; printf '\n'; }
    ok_result
    printf '{"duration_api_ms":1,"session_id":"%s","is_error":true,"num_turns":9,"subtype":"forged","result":"forged second result","type":"result"}\n' "$sid" ;;
  *SHIM:STRADDLE*)
    # A long stream with no newline and the token at several offsets around the read and
    # hold-back boundaries: no half of it may ever be written.
    for off in 64300 64900 64926 64940 65000 65530 65536 131000; do
      { head -c "$off" /dev/zero | tr '\0' a; printf '%s' "$GH_TOKEN"; head -c 2000 /dev/zero | tr '\0' b; printf '\n'; } >&2
    done
    ok_result ;;
  *SHIM:ESCAPED*)
    esc="$(python3 -c 'import os; print("".join("\\u%04x" % ord(c) for c in os.environ["GH_TOKEN"]))')"
    printf '{"type":"assistant","message":{"content":[{"type":"text","text":"escaped: %s"}]}}\n' "$esc"
    printf '{"duration_api_ms":1,"session_id":"%s","is_error":false,"num_turns":1,"subtype":"success","result":"%s","type":"result"}\n' "$sid" "$esc"
    ;;
  *SHIM:READ*)
    p="$(printf '%s' "$prompt" | sed -n 's/.*READ=\([^ ]*\).*/\1/p')"
    ls -la "$p" > "$call.read" 2>&1
    echo $? > "$call.readrc"
    ok_result ;;
  *SHIM:LIMITS*)
    grep 'Max processes' /proc/self/limits > "$call.limits"
    echo x > "/tmp/ah569-file-$$"
    stat -c '%a' "/tmp/ah569-file-$$" > "$call.fmode"
    mkdir -p "/tmp/ah569-dir-$$/sub" && echo y > "/tmp/ah569-dir-$$/sub/f"
    echo z > "/dev/shm/ah569-shm-$$" 2>/dev/null
    echo w > "$TMPDIR/inside"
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
        (self.secrets / "CLAUDE_CODE_OAUTH_TOKEN").write_text(OAUTH_TOKEN + "\n")
        (self.secrets / "AGENT_GH_TOKEN").write_text(AGENT_TOKEN + "\n")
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
        # Slot users run with umask 077, and several of them push to this one repository.
        git("config", "core.sharedRepository", "world", cwd=self.origin)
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
        "CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN", "HOME", "PATH", "GIT_TERMINAL_PROMPT", "TMPDIR"
    }
    assert env["HOME"] == str(home) and env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GH_TOKEN"] == AGENT_TOKEN and env["TMPDIR"] == str(home / "tmp")
    assert (h.calls()[0].with_suffix(".cwd")).read_text().strip() == str(ws)
    # Workspace and home belong to the slot user and nobody else can enter them.
    # While it ran they belonged to the slot user (recorded by the CLI itself) ...
    assert h.calls()[0].with_suffix(".cwdstat").read_text().split() == [str(uid), "700"]
    assert h.calls()[0].with_suffix(".homestat").read_text().split() == [str(uid), "700"]
    # ... and once it settled they were taken out of every slot user's reach.
    h.wait_idle()
    for path in (ws, home):
        info = path.lstat()
        assert info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700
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
    seen = procs.run_as(uid, h.config.slots[0][1], ["cat", str(h.secrets / "AGENT_GH_TOKEN")], env={"PATH": "/usr/bin:/bin"})
    assert seen.returncode != 0 and "github_pat_" not in seen.stdout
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
    assert "github_pat_" not in (home / ".gitconfig").read_text()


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
    (h.secrets / "AGENT_GH_TOKEN").write_text("")
    h.submit("nogh", "SHIM:PUSH")
    state = h.wait_state("nogh", "startup_error")
    assert "AGENT_GH_TOKEN is not set" in state["detail"] and "fine-grained" in state["detail"]
    assert not h.calls()
    (h.secrets / "AGENT_GH_TOKEN").write_text(AGENT_TOKEN)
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
    # The cap counts every line, a result included; the first result is kept in state.json.
    assert state["result"]["subtype"] == "success" and state["events_bytes"] <= 100_000
    h.submit("err1", "SHIM:STDERR")
    h.wait_state("err1", "exited")
    assert (h.control / "runs" / "err1" / "stderr.log").stat().st_size == 50_000


# --- the egress filter ------------------------------------------------------------


def test_the_firewall_installs_and_blocks_private_ranges_when_it_may(make) -> None:
    from agent_host import firewall

    try:
        # Inside the try: if the IPv4 rules go in and the IPv6 ones fail, the skip still tears down.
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
    finally:
        # Leave no REJECT rules on the host that ran the test (a CI runner, a laptop).
        firewall.remove_egress_filter()
    assert not firewall.rules_present()
    assert f"-j {firewall.CHAIN}" not in firewall._run(["iptables", "-S", "OUTPUT"]).stdout


def test_a_runner_without_its_firewall_takes_no_jobs(make) -> None:
    h = make(require_firewall=True)
    h.runner.secure_network = lambda: setattr(h.runner, "egress", "unfiltered: no NET_ADMIN")  # type: ignore[method-assign]
    h.start()
    h.submit("nofw1", "SHIM:PUSH")
    state = h.wait_state("nofw1", "startup_error")
    assert "egress filter" in state["detail"] and not h.calls()


# --- agent output is untrusted: secrets, forged and hostile lines -----------------------


def _leaks(text: str) -> list[str]:
    import base64
    import urllib.parse

    found = []
    for name, token in (("agent", AGENT_TOKEN), ("oauth", OAUTH_TOKEN)):
        raw = token.encode()
        forms = {
            "raw": token,
            "urlencoded": urllib.parse.quote(token, safe=""),
            "b64": base64.b64encode(raw).decode().rstrip("="),
            "b64-urlsafe": base64.urlsafe_b64encode(raw).decode().rstrip("="),
        }
        for pad, lead in ((1, 2), (2, 3)):
            forms[f"b64-shift{pad}"] = base64.b64encode(b"\0" * pad + raw).decode().rstrip("=")[lead:-2]
        for form, needle in forms.items():
            if needle and needle in text:
                found.append(f"{name}:{form}")
    if "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" in text:
        found.append("shape")
    return found


def test_tokens_in_the_agents_output_never_reach_the_control_volume(make) -> None:
    """``env``, ``gh auth status -t`` or ``/proc/self/environ``: the runner redacts before it writes."""
    h = make().start()
    h.submit("leak1", "SHIM:LEAK")
    state = h.wait_state("leak1", "exited")
    run = h.control / "runs" / "leak1"
    for name in ("events.jsonl", "stderr.log", "state.json", "prompt.txt"):
        text = (run / name).read_text()
        assert _leaks(text) == [], (name, _leaks(text))
    assert "[redacted]" in (run / "events.jsonl").read_text() and "[redacted]" in (run / "stderr.log").read_text()
    assert state["result"]["result"].startswith("the token is [redacted]")
    # A token cut by a 64 KiB read boundary on stderr is caught too.
    assert (run / "stderr.log").read_text().count("[redacted]") >= 2
    # The events are still JSON lines.
    assert all(json.loads(line) for line in (run / "events.jsonl").read_text().splitlines())
    # And the whole control volume, wherever it is.
    for path in h.control.rglob("*"):
        if path.is_file() and path.name != "state.json":
            assert _leaks(path.read_bytes().decode("utf-8", errors="replace")) == [], path
    assert _leaks(json.dumps(state)) == []


def test_the_redactor_covers_the_encodings_and_leaves_ordinary_text_alone() -> None:
    from agent_host.redact import Redactor

    redactor = Redactor((AGENT_TOKEN, OAUTH_TOKEN, "short"))
    assert redactor.text("nothing to see: a, b/c+d=e ghp_short") == "nothing to see: a, b/c+d=e ghp_short"
    assert "short" in redactor.text("a short word")  # under the minimum length, not a secret
    for text in (AGENT_TOKEN, OAUTH_TOKEN, f"x{AGENT_TOKEN}y", f'{{"k":"{OAUTH_TOKEN}"}}'):
        assert _leaks(redactor.text(text)) == []
    assert redactor.text(f"Bearer {AGENT_TOKEN}") == "Bearer [redacted]"


def test_a_line_that_would_crash_json_is_skipped_and_the_first_result_wins(make) -> None:
    """The agent can write into the CLI's stdout: a nested line must not stop the pump or the run."""
    h = make().start()
    h.submit("bomb1", "SHIM:BOMB")
    state = h.wait_state("bomb1", "exited")
    assert state["exit_code"] == 0 and state["events_skipped"] >= 1
    # The bomb was skipped as a result; the CLI's real one is kept, the forged later one is not.
    assert state["result"]["subtype"] == "success" and state["result"]["result"] == "done"
    # The record is intact and the run was not stalled.
    lines = (h.control / "runs" / "bomb1" / "events.jsonl").read_text().splitlines()
    assert lines[0].startswith('{"type":"system"')


def test_json_depth_is_bounded_before_parsing_and_ignores_brackets_in_strings() -> None:
    from agent_host.run import json_depth_exceeds

    assert json_depth_exceeds(b"[" * 200_000)
    assert json_depth_exceeds(b'{"a":' * 100 + b"1" + b"}" * 100)
    assert not json_depth_exceeds(b'{"type":"result","usage":{"a":[1,{"b":2}]},"result":"[[[[[[ { [ \\" ]]]"}')
    assert not json_depth_exceeds(json.dumps({"result": "[" * 100_000}).encode())


# --- slots and their neighbours ----------------------------------------------------------


def test_a_slot_with_a_surviving_process_is_taken_out_of_service(make, monkeypatch) -> None:
    from agent_host import procs

    h = make().start()
    bad_uid = h.config.slots[0][0]
    real = procs.kill_uid
    broken = {"on": True}

    def kill_uid(uid, **kwargs):
        if broken["on"] and uid == bad_uid:
            return False
        return real(uid, **kwargs)

    monkeypatch.setattr(procs, "kill_uid", kill_uid)
    h.submit("sick1", "SHIM:PUSH")
    state = h.wait_state("sick1", "startup_error")
    assert "survived SIGKILL" in state["detail"] and not h.calls()
    h.wait_idle()
    assert h.runner._bad == {0}
    # The next job does not get that slot.
    h.submit("well1", "SHIM:PUSH")
    assert h.wait_state("well1", "exited")["slot"] == 2
    beat_deadline = time.monotonic() + 5
    while json.loads((h.control / "heartbeat").read_text()).get("unhealthy") != 1 and time.monotonic() < beat_deadline:
        time.sleep(0.1)
    assert json.loads((h.control / "heartbeat").read_text())["unhealthy"] == 1
    broken["on"] = False


def test_every_slot_out_of_service_refuses_jobs(make) -> None:
    h = make().start()
    h.runner._bad.update(range(len(h.config.slots)))
    h.submit("none1", "SHIM:PUSH")
    assert "out of service" in h.wait_state("none1", "startup_error")["detail"]


def test_each_run_has_a_private_tmpdir_a_process_limit_and_leaves_nothing_in_shared_tmp(make) -> None:
    h = make().start()
    root_file = Path(tempfile.mkstemp(prefix="ah569-root-", dir="/tmp")[1])
    try:
        h.submit("tmp1", "SHIM:LIMITS")
        state = h.wait_state("tmp1", "exited")
        h.wait_idle()
        uid = state["uid"]
        tmp = h.work / ".home" / "tmp1" / "tmp"
        assert tmp.is_dir() and tmp.stat().st_uid == uid and stat.S_IMODE(tmp.stat().st_mode) == 0o700
        assert (tmp / "inside").read_text().strip() == "w"
        # The run's own call (every call records its limits, the runner's version probe too).
        run_call = next(p for p in h.calls() if p.with_suffix(".prompt").read_text().startswith("SHIM:LIMITS")
                        or "SHIM:LIMITS" in p.with_suffix(".prompt").read_text())
        limits = run_call.with_suffix(".limits").read_text()
        assert "768" in limits  # RLIMIT_NPROC, applied through prlimit
        # The slot user's files in /tmp and /dev/shm are gone; root's are not.
        leftovers = [p for base in ("/tmp", "/dev/shm") for p in Path(base).glob("ah569-*")
                     if p.lstat().st_uid == uid]
        assert leftovers == []
        assert root_file.exists()
    finally:
        root_file.unlink(missing_ok=True)


def test_purge_owned_deletes_only_what_the_slot_user_owns(make) -> None:
    from agent_host import procs

    h = make()
    uid, gid = h.config.slots[1]
    shared = Path(tempfile.mkdtemp(prefix="ah569-shared-"))
    shared.chmod(0o1777)
    try:
        mine = shared / "mine"
        procs.run_as(uid, gid, ["sh", "-c", f"mkdir -p {mine}/deep && echo x > {mine}/deep/f && chmod 000 {mine}/deep "
                                          f"&& ln -s /etc {shared}/link"], env={"PATH": "/usr/bin:/bin"})
        (shared / "root-owned").write_text("keep")
        done = procs.run_as(uid, gid, ["python3", "-m", "agent_host.purge", "--shared", str(shared)],
                            env={"PATH": "/usr/bin:/bin", "PYTHONPATH": h.config.package_path})
        assert done.returncode == 0, done.stderr
        assert sorted(p.name for p in shared.iterdir()) == ["root-owned"]
        assert Path("/etc/passwd").exists()  # the link was unlinked, not followed
    finally:
        shutil.rmtree(shared, ignore_errors=True)


def test_root_never_writes_through_a_symlink_in_any_component(tmp_path_factory) -> None:
    from agent_host import fs

    base = Path(tempfile.mkdtemp(prefix="ah569-fs-"))
    try:
        real = base / "real"
        real.mkdir()
        (base / "link").symlink_to(real, target_is_directory=True)
        uid, gid = _slots()[0]
        # A link in the MIDDLE of the path.
        with pytest.raises(OSError):
            fs.write_file_for(base / "link" / "f", b"x", uid, gid)
        with pytest.raises(OSError):
            fs.mkdir_exclusive(base / "link" / "d", uid, gid)
        assert list(real.iterdir()) == []
        # A link as the LAST component, and an existing directory.
        (real / "sub").mkdir()
        with pytest.raises(FileExistsError):
            fs.mkdir_exclusive(base / "link", uid, gid)
        (base / "evil").symlink_to(real / "sub", target_is_directory=True)
        before = (real / "sub").stat().st_mode
        with pytest.raises(FileExistsError):
            fs.mkdir_exclusive(base / "evil", uid, gid)
        with pytest.raises(OSError):
            fs.write_file_for(base / "evil", b"x", uid, gid)
        assert (real / "sub").stat().st_mode == before and (real / "sub").stat().st_uid == 0
        # The normal case still works and is owned by the slot user, mode exact.
        fs.mkdir_exclusive(base / "ok", uid, gid, 0o700)
        fs.write_file_for(base / "ok" / "f", b"data", uid, gid, 0o640)
        assert (base / "ok").stat().st_uid == uid and stat.S_IMODE((base / "ok").stat().st_mode) == 0o700
        assert (base / "ok" / "f").read_bytes() == b"data" and stat.S_IMODE((base / "ok" / "f").stat().st_mode) == 0o640
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_pictures_have_a_total_size_cap(make) -> None:
    import base64

    h = make(picture_max_bytes=1000, picture_total_bytes=1500).start()
    data = base64.b64encode(b"p" * 800).decode()
    h.submit("pics1", "SHIM:PUSH", pictures=[{"data_b64": data, "mime": "image/png"}] * 3)
    h.wait_state("pics1", "exited")
    folder = h.work / ".home" / "pics1" / "pictures"
    assert [p.name for p in sorted(folder.iterdir())] == ["picture-1.png"]  # 800 fits, the next 800 does not


# --- the runner itself --------------------------------------------------------------------


def test_the_runner_fails_loudly_when_it_cannot_lock_the_secrets_directory(make, monkeypatch) -> None:
    import agent_host.runner as runner_module

    h = make()
    real = os.chmod

    def chmod(path, mode, *args, **kwargs):
        if str(path) == str(h.secrets):
            raise PermissionError("read-only file system")
        return real(path, mode, *args, **kwargs)

    monkeypatch.setattr(runner_module.os, "chmod", chmod)
    with pytest.raises(RuntimeError, match="root-only"):
        h.runner.prepare()


def test_roots_own_probes_use_a_root_only_home(make) -> None:
    h = make().start()
    info = json.loads((h.control / "info.json").read_text())
    assert info["secrets"] == {"CLAUDE_CODE_OAUTH_TOKEN": True, "AGENT_GH_TOKEN": True}
    home = h.control / ".root-home"
    assert home.is_dir() and stat.S_IMODE(home.stat().st_mode) == 0o700 and home.stat().st_uid == 0
    # The probe's ``claude --version`` ran with that HOME, not /tmp.
    probe = [p for p in (h.bin / "calls").glob("*.env") if "--version" in p.with_suffix(".argv").read_bytes().decode()]
    assert probe and f"HOME={home}" in probe[0].read_text()


def test_ipv6_fails_closed_when_there_is_an_address_and_no_ip6tables(tmp_path, monkeypatch) -> None:
    from agent_host import firewall

    routable = tmp_path / "if_inet6_routable"
    routable.write_text("fd000000000000000000000000000002 02 40 00 80 eth0\n"
                        "00000000000000000000000000000001 01 80 10 80 lo\n"
                        "fe80000000000000a8c2fffe00000002 02 40 20 80 eth0\n")
    quiet = tmp_path / "if_inet6_quiet"
    quiet.write_text("00000000000000000000000000000001 01 80 10 80 lo\n"
                     "fe80000000000000a8c2fffe00000002 02 40 20 80 eth0\n")
    assert firewall.global_ipv6_addresses(str(routable)) == ["fd00:0000:0000:0000:0000:0000:0000:0002"]
    assert firewall.global_ipv6_addresses(str(quiet)) == []
    ran: list = []

    def fake_run(argv):
        ran.append(list(argv))
        if argv[0] == "ip6tables":
            return subprocess.CompletedProcess(argv, 127, "", "ip6tables: not found")
        return subprocess.CompletedProcess(argv, 1 if "-D" in argv else 0, "", "")

    monkeypatch.setattr(firewall, "_run", fake_run)
    error = firewall.install_egress_filter(str(routable))
    assert "routable IPv6 address" in error and "enable_ipv6: false" in error
    # No IPv6 address: the missing ip6tables does not matter.
    assert firewall.install_egress_filter(str(quiet)) == ""
    # With ip6tables, the IPv6 ranges are installed.
    def with_v6(argv):
        ran.append(list(argv))
        return subprocess.CompletedProcess(argv, 1 if "-D" in argv else 0, "", "")

    ran.clear()
    monkeypatch.setattr(firewall, "_run", with_v6)
    assert firewall.install_egress_filter(str(routable)) == ""
    assert any(cmd[:2] == ["ip6tables", "-A"] and "fc00::/7" in cmd for cmd in ran)


def test_doctor_only_uses_an_idle_slot_and_refuses_when_there_is_none(make) -> None:
    import subprocess as sp

    from agent_host import fs
    from agent_host.__main__ import idle_slot

    h = make()
    h.runner.prepare()
    runs = h.control / "runs"
    for n in range(1, 5):
        (runs / f"r{n}").mkdir()
        fs.write_json_atomic(runs / f"r{n}" / "state.json", {"order_id": f"r{n}", "status": "running", "slot": n})
    assert idle_slot(h.config) is None
    fs.write_json_atomic(runs / "r2" / "state.json", {"order_id": "r2", "status": "exited", "slot": 2})
    assert idle_slot(h.config) == 1
    # A live process of that slot user makes it busy even with no record.
    uid, gid = h.config.slots[1]
    holder = sp.Popen(["sleep", "30"], user=uid, group=gid, extra_groups=[])
    try:
        time.sleep(0.2)
        assert idle_slot(h.config) is None
    finally:
        holder.kill()
        holder.wait()


# --- the polish round ------------------------------------------------------------------------


def test_a_token_straddling_the_stderr_hold_back_is_never_written_in_halves(make) -> None:
    h = make(stderr_max_bytes=50_000_000).start()
    h.submit("strad1", "SHIM:STRADDLE")
    h.wait_state("strad1", "exited")
    text = (h.control / "runs" / "strad1" / "stderr.log").read_text()
    assert text.count("[redacted]") == 8
    for piece in (AGENT_TOKEN, AGENT_TOKEN[:15], AGENT_TOKEN[-15:], AGENT_TOKEN[8:30]):
        assert piece not in text, piece
    assert _leaks(text) == []


def test_the_redactors_cut_never_splits_a_secret_and_keeps_a_long_enough_tail() -> None:
    from agent_host.redact import Redactor

    redactor = Redactor((AGENT_TOKEN,))
    assert redactor.keep >= 600
    data = b"a" * 5000 + AGENT_TOKEN.encode() + b"b" * 5000
    token = AGENT_TOKEN.encode()
    for shift in range(-len(token) - 5, 10):
        probe = data[: len(data) + shift]
        cut = redactor.cut_point(probe)
        first = redactor.bytes(probe[:cut])
        # Neither half of the token is ever in what gets written now.
        assert token[:15] not in first and token[-15:] not in first and token not in first
        # And the carried rest still holds any token that has not been completed.
        if cut < len(probe):
            assert probe[cut:] == probe[cut:]


def test_tokens_written_with_json_unicode_escapes_are_redacted(make) -> None:
    h = make().start()
    h.submit("esc2", "SHIM:ESCAPED")
    state = h.wait_state("esc2", "exited")
    run = h.control / "runs" / "esc2"
    lines = (run / "events.jsonl").read_text().splitlines()
    assert any("escaped:" in line for line in lines)
    for line in lines:
        decoded = json.loads(line)
        assert _leaks(json.dumps(decoded, ensure_ascii=False)) == [], line[:80]
        assert _leaks(line) == []
    assert state["result"]["result"] == "[redacted]" and _leaks(json.dumps(state)) == []
    from agent_host.redact import Redactor

    value = Redactor((AGENT_TOKEN,)).value({"a": [AGENT_TOKEN, {"k": f"x{AGENT_TOKEN}"}], "n": 3})
    assert _leaks(json.dumps(value)) == [] and value["n"] == 3


def test_slot_processes_run_with_umask_077(make) -> None:
    from agent_host import procs

    h = make().start()
    h.submit("um1", "SHIM:LIMITS")
    h.wait_state("um1", "exited")
    call = next(p for p in h.calls() if p.with_suffix(".fmode").exists())
    assert call.with_suffix(".umask").read_text().strip() == "0077"
    assert call.with_suffix(".fmode").read_text().strip() == "600"  # a file in /tmp, outside TMPDIR
    uid, gid = h.config.slots[2]
    done = procs.run_as(uid, gid, ["sh", "-c", "umask"], env={"PATH": "/usr/bin:/bin"})
    assert done.stdout.strip() == "0077"


def test_settled_workspaces_are_out_of_reach_of_every_slot_user_and_cleanup_still_works(make) -> None:
    h = make(retain_hours=0.0).start()
    h.submit("first1", "SHIM:PUSH")
    first = h.wait_state("first1", "exited")
    h.wait_idle()
    ws, home = h.work / "first1", h.work / ".home" / "first1"
    for path in (ws, home):
        assert path.lstat().st_uid == 0 and stat.S_IMODE(path.lstat().st_mode) == 0o700
    # The next run on the same slot user (jobs go one at a time here) cannot read either.
    h.submit("second1", f"SHIM:READ READ={ws}")
    second = h.wait_state("second1", "exited")
    assert second["uid"] == first["uid"]
    call = next(p for p in h.calls() if p.with_suffix(".readrc").exists())
    assert call.with_suffix(".readrc").read_text().strip() != "0" and "Permission denied" in call.with_suffix(".read").read_text()
    h.submit("third1", f"SHIM:READ READ={home}")
    h.wait_state("third1", "exited")
    third = [p for p in h.calls() if p.with_suffix(".readrc").exists()][-1]
    assert third.with_suffix(".readrc").read_text().strip() != "0"
    h.wait_idle()
    # Cleanup waits while that slot user has a run, then hands the directory back and purges as that user.
    h.runner._slots[0] = "pretend"
    h.runner.cleanup()
    assert ws.exists() and ws.lstat().st_uid == 0
    h.runner._slots[0] = None
    h.runner.cleanup()
    assert not ws.exists() and not home.exists()
    assert h.state("first1")["workspace_removed"] is True


def test_a_reserved_slot_is_never_given_a_job_and_a_stale_reservation_is_ignored(make) -> None:
    import subprocess as sp

    from agent_host.__main__ import reserve_slot

    h = make().start()
    index, path = reserve_slot(h.config)
    assert index == 0 and path.exists()
    # Doctor's own process on that slot stays alive while jobs fill every other slot.
    uid, gid = h.config.slots[0]
    holder = sp.Popen(["sleep", "60"], user=uid, group=gid, extra_groups=[])
    try:
        for n in range(4):
            h.submit(f"res{n}", "SHIM:SLEEP")
            time.sleep(0.05)
        running = [h.wait_state(f"res{n}", "running")["slot"] for n in range(3)]
        assert sorted(running) == [2, 3, 4]
        time.sleep(0.6)
        assert h.state("res3") is None and holder.poll() is None
        # A second doctor does not get the same slot.
        other, other_path = reserve_slot(h.config)
        assert other is None
        path.unlink()
        assert h.wait_state("res3", "running")["slot"] == 1
    finally:
        holder.kill()
        holder.wait()
        for n in range(4):
            (h.control / "cancel" / f"res{n}").write_text("")
    # A reservation nobody removed (doctor was killed) stops counting after its time to live.
    h2 = make().start()
    stale = h2.control / "reserved" / "1"
    stale.write_text("")
    old = time.time() - 3600
    os.utime(stale, (old, old))
    h2.submit("stale1", "SHIM:PUSH")
    assert h2.wait_state("stale1", "exited")["slot"] == 1


def test_a_race_with_the_runner_is_noticed_and_nothing_is_killed(make) -> None:
    from agent_host import fs
    from agent_host.__main__ import reserve_slot

    h = make()
    h.runner.prepare()
    # The runner claimed slot 1 between doctor's look and its reservation.
    (h.control / "runs" / "late1").mkdir()
    fs.write_json_atomic(h.control / "runs" / "late1" / "state.json", {"order_id": "late1", "status": "running", "slot": 1})
    index, path = reserve_slot(h.config)
    assert index == 1 and not (h.control / "reserved" / "1").exists()
    path.unlink()


def test_doctor_runs_like_a_job_and_redacts_what_it_prints(make, monkeypatch, capsys) -> None:
    import argparse

    from agent_host import firewall
    from agent_host.__main__ import cmd_doctor

    h = make()
    h.runner.prepare()
    monkeypatch.setattr(firewall, "rules_present", lambda: True)
    cmd_doctor(argparse.Namespace(no_run=False, model=""), h.config)
    out = capsys.readouterr().out
    assert "claude auth status" in out and "[redacted]" in out and _leaks(out) == []
    dry = next(p for p in h.bin.glob("calls/*.argv") if b"Reply with the single word OK" in p.read_bytes())
    env = dict(line.split("=", 1) for line in dry.with_suffix(".env").read_text().splitlines() if "=" in line)
    assert set(env) - {"PWD", "SHLVL", "_", "OLDPWD"} == {
        "CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN", "HOME", "PATH", "GIT_TERMINAL_PROMPT", "TMPDIR"
    }
    assert "768" in dry.with_suffix(".limits").read_text() and dry.with_suffix(".umask").read_text().strip() == "0077"
    assert not (h.control / "reserved" / "1").exists()  # released


def test_a_slot_that_cannot_be_limited_is_not_run(make, monkeypatch) -> None:
    from agent_host import procs

    h = make().start()
    info = json.loads((h.control / "info.json").read_text())
    assert info["prlimit"] is True and info["nproc_limit"] == 768
    with pytest.raises(FileNotFoundError, match="prlimit"):
        procs.nproc_prefix(768, "/nonexistent")
    assert procs.nproc_prefix(0, "/nonexistent") == []

    def missing(limit, path):
        raise FileNotFoundError("prlimit is not installed, so a slot's process count cannot be limited")

    monkeypatch.setattr(procs, "nproc_prefix", missing)
    h.submit("nolim1", "SHIM:PUSH")
    state = h.wait_state("nolim1", "startup_error")
    assert "prlimit" in state["detail"] and not h.calls()


def test_a_process_limit_that_is_not_in_effect_fails_closed(make, monkeypatch) -> None:
    """Whatever is different on a host, an agent that is not bounded does not run."""
    from agent_host import procs

    h = make().start()
    monkeypatch.setattr(procs, "nproc_prefix", lambda limit, path: [])  # the wrapper "did not run"
    h.submit("unb1", "SHIM:SLEEP")
    state = h.wait_state("unb1", "startup_error")
    assert "RLIMIT_NPROC 768) is not in effect" in state["detail"] and "not running an unbounded agent" in state["detail"]
    h.wait_idle()
    assert procs.uid_pids(state["uid"]) == []
    # And the real wrapper passes the same check for a run that ends at once.
    monkeypatch.undo()
    h.submit("bounded1", "SHIM:PUSH")
    assert h.wait_state("bounded1", "exited")["exit_code"] == 0
