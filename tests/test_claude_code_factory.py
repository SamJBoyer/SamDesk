"""ClaudeCodeFactory back-end (#555): the Claude Code CLI as a local process.

Headless and POSIX-only. A fake ``claude`` (a shell script) stands in for the CLI:
it prints canned stream-json, commits and pushes to a local bare repository, and
"opens a pull request" by appending to a file that the fake GitHub reads. An
in-memory Redis stands in for the bus. No network, no subscription usage, no
Cursor. The manager and runtime under test are the real ones.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import pytest
from samdesk_contracts import AgentRunError, AgentStartupError
from samdesk_contracts.wire import claude_code as wire
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.factory import ANTHROPIC_MODELS, DEFAULT_ANTHROPIC_MODEL
from samdesk_contracts.trace import TRACE_STREAM, LOG_STREAM

from test_factory_board_work_list import Inbox, MemoryRedis

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="process groups, /proc and a POSIX shell shim"
)

FIXTURES = Path(__file__).parent / "fixtures" / "claude_code"
REPO = "https://github.com/acme/widgets"
INPUT = "cc"
OAUTH = "sk-ant-oat01-TESTTOKEN0123456789abcdef"
GH = "ghp_TESTTOKEN0123456789abcdefghij"
API_KEY = "sk-ant-api03-MUSTNOTLEAK0123456789abcd"

SHIM = r"""#!/bin/sh
# A fake `claude`. The mode is a SHIM:<NAME> marker in the prompt.
dir="$(cd "$(dirname "$0")" && pwd)"
prompt="$2"
mkdir -p "$dir/calls"
call="$dir/calls/$$"
printf '%s\0' "$@" > "$call.argv"
env | sort > "$call.env"
sid=""
prev=""
for a in "$@"; do
  if [ "$prev" = "--session-id" ]; then sid="$a"; fi
  prev="$a"
done
branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null)"
base="$(printf '%s' "$prompt" | sed -n 's/.*--base \([^ ]*\) .*/\1/p' | head -n 1)"
touch "$dir/prs.jsonl"

printf '{"type":"system","subtype":"init","session_id":"%s","model":"claude-sonnet-5-5","cwd":"%s","tools":["Bash","Read"],"permissionMode":"bypassPermissions"}\n' "$sid" "$PWD"

work() {
  printf '{"type":"assistant","message":{"content":[{"type":"text","text":"working on it"},{"type":"tool_use","id":"tu1","name":"Bash","input":{"command":"git status"}}],"usage":{"input_tokens":10,"output_tokens":5}},"session_id":"%s"}\n' "$sid"
  printf '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"tu1","content":"clean"}]},"session_id":"%s"}\n' "$sid"
}
commit_push() {
  echo "change $$" >> "work-$$.txt"
  git add -A && git commit -q -m "shim change" && git push -q -u origin HEAD
}
open_pr() {
  n=$(( $(wc -l < "$dir/prs.jsonl") + 1 ))
  printf '{"number":%s,"head":"%s","base":"%s"}\n' "$n" "$branch" "$base" >> "$dir/prs.jsonl"
}
ok_result() {
  printf '{"type":"result","subtype":"success","is_error":false,"result":"done","num_turns":2,"duration_ms":50,"total_cost_usd":0.01,"usage":{"input_tokens":10,"output_tokens":5},"session_id":"%s"}\n' "$sid"
}

case "$prompt" in
  *SHIM:GATEPR*)
    while [ ! -f "$dir/go" ]; do sleep 0.1; done
    work; commit_push; open_pr; ok_result ;;
  *SHIM:PR*)
    work; commit_push; open_pr; ok_result ;;
  *SHIM:PUSHONLY*)
    work; commit_push; ok_result ;;
  *SHIM:NOPR*)
    work; ok_result ;;
  *SHIM:RATELIMIT*)
    printf '{"type":"result","subtype":"success","is_error":true,"result":"Claude AI usage limit reached|1800000000","api_error_status":429,"num_turns":1,"total_cost_usd":0,"session_id":"%s"}\n' "$sid"
    exit 1 ;;
  *SHIM:CRASH*)
    work
    kill -9 $$ ;;
  *SHIM:STUBBORN*)
    trap '' TERM
    sleep 300 ;;
  *SHIM:SLEEP*)
    sleep 300 ;;
  *)
    ok_result ;;
esac
"""


# --- helpers --------------------------------------------------------------------


_SAFE_CONFIG: list[str] = []


def _safe_directory_config() -> str:
    if not _SAFE_CONFIG:
        handle = tempfile.NamedTemporaryFile("w", prefix="gitconfig-", suffix=".cfg", delete=False)
        handle.write("[safe]" + chr(10) + chr(9) + "directory = *" + chr(10))
        handle.close()
        os.chmod(handle.name, 0o644)
        _SAFE_CONFIG.append(handle.name)
    return _SAFE_CONFIG[0]


def _sh(*args: str, cwd: Optional[Path] = None) -> str:
    done = subprocess.run(
        ["git", "-c", "safe.directory=*", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        check=False,
        # Root inspecting a repository that ``agent`` owns: git only honours
        # ``safe.directory`` from global config, not from ``-c`` or the environment.
        env={**os.environ, "GIT_CONFIG_GLOBAL": _safe_directory_config()},
    )
    assert done.returncode == 0, f"git {' '.join(args)}: {done.stderr}"
    return done.stdout.strip()


def _agent_ids() -> Optional[tuple[int, int]]:
    from ClaudeCodeManager import workspace as ws

    try:
        return ws.agent_identity()
    except KeyError:
        return None


def _open(path: Path) -> None:
    """World-readable, and owned by ``agent`` when the suite runs as root."""
    ids = _agent_ids()
    for item in [path, *path.rglob("*")]:
        try:
            item.chmod(item.stat().st_mode | stat.S_IRGRP | stat.S_IROTH | stat.S_IXOTH | stat.S_IWOTH)
            if ids:
                os.chown(item, *ids)
        except OSError:
            pass


class TraceBus:
    """The trace Redis: records ``AGENTTRACE`` and ``AGENTLOG`` entries."""

    def __init__(self) -> None:
        self.streams: dict[str, list[dict[str, str]]] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    def hset(self, key: str, mapping: Optional[dict] = None, **_: Any) -> int:
        self.hashes.setdefault(key, {}).update({k: str(v) for k, v in (mapping or {}).items()})
        return 1

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def expire(self, *_: Any) -> bool:
        return True

    def xadd(self, stream: str, entry: dict, maxlen: Any = None, approximate: bool = True) -> str:
        self.streams.setdefault(stream, []).append({k: str(v) for k, v in entry.items()})
        return "1-0"

    def records(self, agent_id: str = "") -> list[dict[str, Any]]:
        rows = [json.loads(e["record"]) for e in self.streams.get(TRACE_STREAM, [])]
        return [r for r in rows if not agent_id or r["agent_id"] == agent_id]

    def kinds(self, agent_id: str = "") -> list[str]:
        return [r["kind"] for r in self.records(agent_id)]

    def lines(self) -> list[str]:
        return [e["line"] for e in self.streams.get(LOG_STREAM, [])]


class FakeGithub:
    """The slice of GitHub REST the factory uses. Pull requests come from the shim."""

    def __init__(self, shim_dir: Path) -> None:
        self.prs = shim_dir / "prs.jsonl"
        self.bodies: dict[int, str] = {}
        self.omit_closes = False
        self.fail_lookup = False
        self.patches: list[tuple[str, dict]] = []

    def rows(self) -> list[dict]:
        if not self.prs.exists():
            return []
        return [json.loads(line) for line in self.prs.read_text().splitlines() if line.strip()]

    def _body(self, row: dict) -> str:
        if row["number"] in self.bodies:
            return self.bodies[row["number"]]
        match = re.search(r"issue-(\d+)-", row["head"])
        if match and not self.omit_closes:
            return f"Summary.\n\nCloses #{match.group(1)}"
        return "Summary."

    def __call__(self, method: str, path: str, query: Any = None, body: Any = None, **_: Any):
        query = query or {}
        if method == "GET" and path == "/repos/acme/widgets/pulls":
            if self.fail_lookup:
                return False, None, "HTTP 502: bad gateway"
            owner, _, head = str(query.get("head", "")).partition(":")
            assert owner == "acme", query
            rows = [
                {
                    "number": r["number"],
                    "html_url": f"{REPO}/pull/{r['number']}",
                    "state": "open",
                    "created_at": f"2026-12-17T00:00:{r['number']:02d}Z",
                    "head": {"ref": r["head"]},
                    "base": {"ref": r["base"]},
                }
                for r in self.rows()
                if r["head"] == head
            ]
            return True, rows, ""
        match = re.fullmatch(r"/repos/acme/widgets/pulls/(\d+)", path)
        if match:
            number = int(match.group(1))
            if method == "GET":
                row = next((r for r in self.rows() if r["number"] == number), {"number": number, "head": ""})
                return True, {"number": number, "body": self._body(row)}, ""
            if method == "PATCH":
                self.patches.append((path, dict(body or {})))
                self.bodies[number] = str((body or {}).get("body") or "")
                return True, {"number": number}, ""
        if re.fullmatch(r"/repos/acme/widgets/issues/\d+", path):
            return True, {"number": 1}, ""
        raise AssertionError(f"unexpected GitHub call {method} {path}")


class Env:
    """One test's world: origin, shim, workdir, fake GitHub, Redis, runtime, manager."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, branches: tuple[str, ...]) -> None:
        from ClaudeCodeManager.manager import ClaudeCodeManager
        from ClaudeCodeManager.runtime import ClaudeCodeFactory

        self.root = root
        self.ClaudeCodeManager = ClaudeCodeManager
        self.ClaudeCodeFactory = ClaudeCodeFactory
        self.bin = root / "bin"
        self.bin.mkdir()
        self.shim = self.bin / "claude"
        self.shim.write_bytes(SHIM.replace(chr(13) + chr(10), chr(10)).encode())
        self.shim.chmod(0o755)
        self.work = root / "work"
        self.work.mkdir()
        self.origin = root / "origin.git"
        self._seed(branches)
        _open(root)
        self.redis = MemoryRedis()
        self.trace = TraceBus()
        self.gh = FakeGithub(self.bin)
        self.downloads: list[str] = []
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", OAUTH)
        monkeypatch.setenv("GH_TOKEN", GH)
        monkeypatch.setenv("ANTHROPIC_API_KEY", API_KEY)
        monkeypatch.setenv("REDIS_URL", "redis://leak.example:6379/0")
        monkeypatch.setenv("SAMDESK_LEAK", "1")
        monkeypatch.delenv("SAMDESK_SECRETS_DIR", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        self.inbox = Inbox()
        self.runtime = self.make_runtime()
        self.manager = self.make_manager(self.runtime)

    def _seed(self, branches: tuple[str, ...]) -> None:
        seed = self.root / "seed"
        _sh("init", "-q", "-b", branches[0], str(seed))
        _sh("config", "user.email", "t@example.com", cwd=seed)
        _sh("config", "user.name", "T", cwd=seed)
        (seed / "README.md").write_text("hello\n")
        _sh("add", "-A", cwd=seed)
        _sh("commit", "-q", "-m", "init", cwd=seed)
        for name in branches[1:]:
            _sh("branch", name, cwd=seed)
        _sh("clone", "-q", "--bare", str(seed), str(self.origin))
        self.seed = seed

    def add_branch(self, name: str) -> None:
        """A branch on origin one commit ahead of main (the head of an open pull)."""
        _sh("checkout", "-q", "-b", name, cwd=self.seed)
        (self.seed / "fix.txt").write_text("wip\n")
        _sh("add", "-A", cwd=self.seed)
        _sh("commit", "-q", "-m", "wip", cwd=self.seed)
        _sh("push", "-q", str(self.origin), name, cwd=self.seed)
        _open(self.origin)

    def make_runtime(self, **kwargs: Any) -> Any:
        options: dict[str, Any] = dict(
            workdir=str(self.work),
            claude_bin=str(self.shim),
            max_turns=7,
            github=self.gh,
            clone_url=lambda _url: str(self.origin),
            picture_download=self._download,
            trace_client=self.trace,
            term_grace=0.4,
            kill_wait=5.0,
        )
        options.update(kwargs)
        return self.ClaudeCodeFactory(**options)

    def make_manager(self, runtime: Any, **kwargs: Any) -> Any:
        options: dict[str, Any] = dict(
            redis=self.redis,
            runtime=runtime,
            input_id=INPUT,
            run_poll_interval=0.0,
            retry_delay=0.0,
            github=self.gh,
            max_agents=1,
        )
        options.update(kwargs)
        manager = self.ClaudeCodeManager(**options)
        manager._inbox = Inbox()
        return manager

    def _download(self, url: str) -> tuple[bytes, str]:
        self.downloads.append(url)
        return b"\x89PNG-bytes", "image/png"

    def post(self, instructions: str = "SHIM:PR make the change", **fields: Any) -> str:
        fields.setdefault("repo_url", REPO)
        fields.setdefault("title", "Fix the thing")
        fields.setdefault("issue", "7")
        fields.setdefault("model", "anthropic:claude-sonnet-5-5")
        order_id = work_wire.dispatch_work(
            self.redis, INPUT, {"instructions": instructions, **fields}
        )
        self.manager._inbox.refs.append(work_wire.work_ref_fields(key=work_wire.work_key(order_id)))
        return order_id

    # reading back

    def settled(self, order_id: str) -> Optional[dict[str, str]]:
        return self.redis.hgetall(cloud_wire.cloudsettled_key(order_id)) or None

    def run_hash(self, order_id: str) -> dict[str, str]:
        return self.redis.hgetall(wire.claudecoderun_key(wire.run_key_for_order(order_id)))

    def calls(self) -> list[Path]:
        return sorted((self.bin / "calls").glob("*.argv")) if (self.bin / "calls").is_dir() else []

    def wait_for_call(self, count: int = 1, timeout: float = 10.0) -> None:
        """The fake CLI has started (a process takes a moment to begin writing)."""
        deadline = time.monotonic() + timeout
        while len(self.calls()) < count and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(self.calls()) >= count

    def argv(self, index: int = 0) -> list[str]:
        return self.calls()[index].read_bytes().decode().split("\0")[:-1]

    def child_env(self, index: int = 0) -> dict[str, str]:
        path = self.calls()[index].with_suffix(".env")
        return dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)

    def prs(self) -> list[dict]:
        return self.gh.rows()

    def settle(self, order_id: str, manager: Any = None, timeout: float = 30.0) -> dict[str, str]:
        """Poll until the order has an outcome, as the back-end loop would."""
        manager = manager or self.manager
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            manager.poll_runs(force=True)
            row = self.settled(order_id)
            if row:
                return row
            time.sleep(0.1)
        raise AssertionError(f"order {order_id} did not settle; run={self.run_hash(order_id)}")

    def alive(self, order_id: str) -> bool:
        from ClaudeCodeManager import workspace as ws

        state = ws.load_state(self.work / order_id)
        return bool(state) and ws.pid_alive(int(state["pid"]), str(state.get("pid_start") or ""))


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    root = Path(tempfile.mkdtemp(prefix="cc555-"))
    root.chmod(0o755)
    made: list[Env] = []

    def build(*branches: str) -> Env:
        world = Env(root, monkeypatch, branches or ("main", "dev"))
        made.append(world)
        return world

    yield build
    from ClaudeCodeManager import workspace as ws

    for world in made:
        for state_file in world.work.glob("*/.samdesk/run.json"):
            state = ws.load_state(state_file.parent.parent) or {}
            pid = int(state.get("pid") or 0)
            if pid > 1 and ws.pid_alive(pid):
                try:
                    os.killpg(pid, 9)
                except OSError:
                    pass
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def world(env):
    return env()


# --- launch ---------------------------------------------------------------------


def test_launch_runs_the_pinned_command_as_one_detached_process(world: Env) -> None:
    order_id = world.post("SHIM:SLEEP wait", pictures=[])
    assert world.manager.poll_orders() == 1
    from ClaudeCodeManager import workspace as ws

    state = ws.load_state(world.work / order_id)
    assert state and state["pid"] and world.alive(order_id)
    # Its own process group: the leader's pgid is its pid.
    assert os.getpgid(state["pid"]) == state["pid"] != os.getpgid(0)
    # Root drops to ``agent``; anyone else runs the child as themselves.
    expected = _agent_ids()[0] if _agent_ids() else os.geteuid()
    assert os.stat(f"/proc/{state['pid']}").st_uid == expected
    # Wait for the shim to have written its argv.
    deadline = time.monotonic() + 5
    while not world.calls() and time.monotonic() < deadline:
        time.sleep(0.05)
    argv = world.argv()
    assert argv[0] == "-p" and "SHIM:SLEEP wait" in argv[1]
    assert argv[2:] == [
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        "claude-sonnet-5-5",
        "--permission-mode",
        "bypassPermissions",
        "--max-turns",
        "7",
        "--session-id",
        state["session_id"],
    ]
    # The registry knows the pid and the session.
    row = world.run_hash(order_id)
    assert row["status"] == "running"
    assert row["pid"] == str(state["pid"]) and row["run_id"] == row["session_id"] == state["session_id"]
    assert re.fullmatch(r"samdesk/issue-7-[0-9a-f]{8}", row["branch"])
    assert row["input_id"] == INPUT
    assert wire.agent_id_from_key(f"CLAUDECODERUN:cc-{order_id}") == f"cc-{order_id}"
    # The workspace is on the new branch, cut from dev (first existing candidate).
    assert _sh("rev-parse", "--abbrev-ref", "HEAD", cwd=world.work / order_id) == row["branch"]
    assert state["base"] == "dev"
    assert (world.work / order_id / ".samdesk" / "events.jsonl").exists()
    world.manager.cancel(f"cc-{order_id}")


def test_the_child_environment_is_explicit_and_holds_no_api_key(world: Env) -> None:
    order_id = world.post("SHIM:PR go")
    world.manager.poll_orders()
    world.settle(order_id)
    child = world.child_env()
    names = set(child) - {"PWD", "SHLVL", "_", "OLDPWD"}
    assert names == {"CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN", "HOME", "PATH", "GIT_TERMINAL_PROMPT"}
    assert child["CLAUDE_CODE_OAUTH_TOKEN"] == OAUTH and child["GH_TOKEN"] == GH
    assert child["HOME"] == str(world.work / ".home" / order_id)
    text = "\n".join(f"{k}={v}" for k, v in child.items())
    for forbidden in ("ANTHROPIC", API_KEY, "REDIS", "SAMDESK", "leak.example"):
        assert forbidden not in text
    # No secret reached the argv, the prompt file or the Redis registry.
    everything = json.dumps(
        [world.redis.hashes, world.redis.streams, world.trace.streams], default=str
    ) + "\n".join(world.argv())
    for secret in (OAUTH, GH, API_KEY):
        assert secret not in everything
    assert (world.work / ".home" / order_id / ".gitconfig").read_text().count("gh auth git-credential") == 1


def test_an_empty_oauth_token_refuses_the_launch_and_never_uses_the_api_key(
    world: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "")
    order_id = world.post("SHIM:PR go")
    with pytest.raises(AgentStartupError, match="CLAUDE_CODE_OAUTH_TOKEN"):
        world.runtime.launch(work_wire.cloud_order_from_work(world.redis.hgetall(work_wire.work_key(order_id))))
    assert not world.calls() and not (world.work / order_id).exists()
    # Through the manager: bounded attempts, then a startup_error with the reason.
    for _ in range(5):
        world.manager.poll_orders()
    row = world.settled(order_id)
    assert row["status"] == "startup_error" and "CLAUDE_CODE_OAUTH_TOKEN" in row["detail"]
    assert not world.calls()


def test_model_comes_from_the_provider_prefixed_cable(world: Env) -> None:
    other = ANTHROPIC_MODELS[-1]
    cases = [
        (f"anthropic:{other}", other),
        ("", DEFAULT_ANTHROPIC_MODEL),
        ("auto", DEFAULT_ANTHROPIC_MODEL),  # the WORK default when no model was chosen
    ]
    for given, expected in cases:
        order = work_wire.cloud_order_from_work(
            {"order_id": "o1", "repo_url": REPO, "title": "t", "instructions": "i", "who": given}
        )
        assert world.runtime._model(order) == expected
    cursor = work_wire.cloud_order_from_work(
        {"order_id": "o2", "repo_url": REPO, "title": "t", "instructions": "i", "who": "grok-4.7"}
    )
    with pytest.raises(AgentStartupError, match="provider") as info:
        world.runtime.launch(cursor)
    assert not info.value.retryable and not world.calls()


def test_the_base_is_the_first_existing_candidate_and_a_missing_one_names_them(env) -> None:
    only_main = env("main")
    order_id = only_main.post("SHIM:PR go")
    only_main.manager.poll_orders()
    only_main.settle(order_id)
    assert "--base main" in only_main.argv()[1]

    from ClaudeCodeManager import workspace as ws

    assert ws.load_state(only_main.work / order_id)["base"] == "main"


def test_no_base_branch_is_a_startup_error_that_names_the_candidates(env) -> None:
    trunk = env("trunk")
    order = work_wire.cloud_order_from_work(
        {"order_id": "o9", "repo_url": REPO, "title": "t", "instructions": "i", "issue": "3",
         "who": "anthropic:claude-sonnet-5-5"}
    )
    with pytest.raises(AgentStartupError, match="dev, agents, master, main") as info:
        trunk.runtime.launch(order)
    assert not (trunk.work / "o9").exists()


def test_a_clone_failure_is_a_retryable_startup_error_and_leaves_nothing(world: Env) -> None:
    world.runtime._clone_url = lambda _url: str(world.root / "missing.git")
    order = work_wire.cloud_order_from_work(
        {"order_id": "o8", "repo_url": REPO, "title": "t", "instructions": "i"}
    )
    with pytest.raises(AgentStartupError, match="Could not clone") as info:
        world.runtime.launch(order)
    assert info.value.retryable and not (world.work / "o8").exists()


def test_a_missing_binary_is_a_retryable_startup_error(world: Env) -> None:
    world.runtime.claude_bin = "claude-does-not-exist"
    order = work_wire.cloud_order_from_work(
        {"order_id": "o7", "repo_url": REPO, "title": "t", "instructions": "i"}
    )
    with pytest.raises(AgentStartupError, match="not installed") as info:
        world.runtime.launch(order)
    assert info.value.retryable


def test_pictures_are_files_the_prompt_names(world: Env) -> None:
    order_id = world.post("SHIM:PR look", pictures=["https://example.com/shot.png"])
    world.manager.poll_orders()
    world.settle(order_id)
    picture = world.work / order_id / ".samdesk" / "pictures" / "picture-1.png"
    assert picture.read_bytes() == b"\x89PNG-bytes"
    assert world.downloads == ["https://example.com/shot.png"]
    prompt = world.argv()[1]
    assert ".samdesk/pictures/picture-1.png" in prompt and "Read tool" in prompt
    # The workspace's own state is not part of the diff.
    assert ".samdesk/" in (world.work / order_id / ".git" / "info" / "exclude").read_text()


# --- finishing ------------------------------------------------------------------


def test_a_pull_request_on_github_finishes_the_order_with_its_url(world: Env) -> None:
    order_id = world.post("SHIM:PR make the change")
    assert world.manager.poll_orders() == 1
    row = world.settle(order_id)
    assert row["status"] == "finished" and row["pr_url"] == f"{REPO}/pull/1"
    assert row["agent_id"] == f"cc-{order_id}"
    assert world.run_hash(order_id) == {}
    # Success is on CLOUDSETTLED only, as with the Cursor factories.
    assert world.redis.streams.get(cloud_wire.CLOUDFINISHED_STREAM, []) == []
    # The agent opened it against dev from the issue branch; nothing else did.
    (pr,) = world.prs()
    assert pr["base"] == "dev" and re.fullmatch(r"samdesk/issue-7-[0-9a-f]{8}", pr["head"])
    # The branch is on origin.
    assert pr["head"] in _sh("branch", "--list", cwd=world.origin)
    # One Closes, written by the agent; the factory did not add a second.
    assert world.gh.bodies.get(1, world.gh._body(pr)).count("Closes #7") == 1
    assert world.gh.patches == []
    # The process has exited by the time the order is finished.
    assert not world.alive(order_id)


def test_the_factory_links_the_issue_only_when_the_agent_did_not(world: Env) -> None:
    world.gh.omit_closes = True
    order_id = world.post("SHIM:PR make the change")
    world.manager.poll_orders()
    world.settle(order_id)
    assert world.gh.bodies[1].count("Closes #7") == 1
    assert len(world.gh.patches) == 1


def test_no_pull_request_is_an_error_with_a_reason(world: Env) -> None:
    order_id = world.post("SHIM:NOPR nothing to do")
    world.manager.poll_orders()
    row = world.settle(order_id)
    assert row["status"] == "error" and row["pr_url"] == ""
    assert "no pull request and nothing pushed" in row["detail"]
    stream = world.redis.streams[cloud_wire.CLOUDFINISHED_STREAM]
    assert stream[-1][1]["status"] == "error" and "detail" in stream[-1][1]
    assert world.run_hash(order_id) == {}
    assert world.prs() == []


def test_pushed_commits_with_no_pull_request_say_so(world: Env) -> None:
    order_id = world.post("SHIM:PUSHONLY committed but forgot the PR")
    world.manager.poll_orders()
    row = world.settle(order_id)
    assert row["status"] == "error" and "was pushed but no pull request exists" in row["detail"]


def test_a_usage_limit_is_reported_as_one(world: Env) -> None:
    order_id = world.post("SHIM:RATELIMIT")
    world.manager.poll_orders()
    row = world.settle(order_id)
    assert row["status"] == "error"
    assert row["detail"].startswith("Claude usage limit:") and "usage limit reached" in row["detail"]


def test_a_failed_github_lookup_does_not_conclude_there_is_no_pull_request(world: Env) -> None:
    world.gh.fail_lookup = True
    order_id = world.post("SHIM:PR make the change")
    world.manager.poll_orders()
    deadline = time.monotonic() + 10
    while world.alive(order_id) and time.monotonic() < deadline:
        time.sleep(0.1)
    for _ in range(3):
        world.manager.poll_runs(force=True)
    assert world.settled(order_id) is None and world.run_hash(order_id)
    world.gh.fail_lookup = False
    assert world.settle(order_id)["status"] == "finished"


def test_a_fix_order_pushes_to_its_branch_and_never_opens_a_pull_request(world: Env) -> None:
    world.add_branch("fix/thing")
    order_id = world.post("SHIM:PUSHONLY fix it", ref="fix/thing", fixes_pr="12", issue="12")
    assert world.manager.poll_orders() == 1
    deadline = time.monotonic() + 30
    row: dict[str, str] = {}
    while time.monotonic() < deadline:
        world.manager.poll_runs(force=True)
        row = world.run_hash(order_id)
        if row.get("pr_url"):
            break
        time.sleep(0.1)
    # A fix keeps its hash with the pull's URL (as the Cursor factory does) and writes no
    # Closes and no new pull request.
    assert row["pr_url"] == f"{REPO}/pull/12" and row["branch"] == "fix/thing"
    assert world.prs() == [] and world.gh.patches == []
    prompt = world.argv()[1]
    assert "Do not open a new pull request" in prompt and "gh pr create" not in prompt
    assert _sh("rev-parse", "--abbrev-ref", "HEAD", cwd=world.work / order_id) == "fix/thing"
    # The commit landed on the fix branch on origin.
    assert "shim change" in _sh("log", "--format=%s", "fix/thing", cwd=world.origin)


def test_a_ref_that_is_not_a_base_branch_is_a_fix_without_fixes_pr(world: Env) -> None:
    world.add_branch("fix/other")
    order = work_wire.cloud_order_from_work(
        {"order_id": "o5", "repo_url": REPO, "title": "t", "instructions": "SHIM:SLEEP", "ref": "fix/other",
         "who": "anthropic:claude-sonnet-5-5"}
    )
    from ClaudeCodeManager.runtime import is_fix_order

    assert is_fix_order(order) and not is_fix_order({**order, "ref": "dev"}) and not is_fix_order({**order, "ref": ""})
    handle = world.runtime.launch(order)
    world.wait_for_call()
    assert _sh("rev-parse", "--abbrev-ref", "HEAD", cwd=world.work / "o5") == "fix/other"
    assert "Do not open a new pull request" in world.argv()[1]
    world.runtime.cancel(handle.run_key)


def test_a_fix_with_no_new_commits_is_an_error(world: Env) -> None:
    world.add_branch("fix/thing")
    order_id = world.post("SHIM:NOPR looked, changed nothing", ref="fix/thing", fixes_pr="12")
    world.manager.poll_orders()
    row = world.settle(order_id)
    assert row["status"] == "error" and "no new commits on fix/thing" in row["detail"]


def test_a_missing_fix_branch_is_a_startup_error(world: Env) -> None:
    order = work_wire.cloud_order_from_work(
        {"order_id": "o6", "repo_url": REPO, "title": "t", "instructions": "i", "ref": "fix/nope"}
    )
    with pytest.raises(AgentStartupError, match="does not exist"):
        world.runtime.launch(order)


# --- stopping -------------------------------------------------------------------


def test_cancel_stops_the_whole_process_group_and_settles_the_order(world: Env) -> None:
    order_id = world.post("SHIM:SLEEP wait forever")
    world.manager.poll_orders()
    from ClaudeCodeManager import workspace as ws

    state = ws.load_state(world.work / order_id)
    pid = state["pid"]
    time.sleep(0.5)  # let the shim start its `sleep` child
    assert ws.group_has_members(pid) and world.alive(order_id)
    assert world.manager.cancel(f"cc-{order_id}") is True
    assert not world.alive(order_id) and not ws.group_has_members(pid)
    row = world.settled(order_id)
    assert row["status"] == "error" and row["agent_id"] == f"cc-{order_id}"
    assert world.run_hash(order_id) == {}


def test_a_process_that_ignores_sigterm_is_killed_after_the_grace(world: Env) -> None:
    order_id = world.post("SHIM:STUBBORN ignore term")
    world.manager.poll_orders()
    time.sleep(0.5)
    started = time.monotonic()
    assert world.manager.cancel(f"cc-{order_id}") is True
    assert not world.alive(order_id) and time.monotonic() - started >= world.runtime.term_grace


def test_a_cancel_that_cannot_stop_the_process_leaves_the_order_open(world: Env, monkeypatch) -> None:
    order_id = world.post("SHIM:SLEEP wait")
    world.manager.poll_orders()
    real = world.runtime._wait_gone
    monkeypatch.setattr(world.runtime, "_wait_gone", lambda *a, **k: False)
    assert world.manager.cancel(f"cc-{order_id}") is False
    assert world.settled(order_id) is None and world.run_hash(order_id)
    monkeypatch.setattr(world.runtime, "_wait_gone", real)
    assert world.manager.cancel(f"cc-{order_id}") is True


def test_a_run_past_its_timeout_is_stopped_and_reported(env) -> None:
    world = env()
    world.runtime = world.make_runtime(run_timeout_min=0.004)  # 0.24 s
    world.manager = world.make_manager(world.runtime)
    order_id = world.post("SHIM:SLEEP too slow")
    world.manager.poll_orders()
    time.sleep(0.5)
    row = world.settle(order_id)
    assert row["status"] == "error" and "timed out after" in row["detail"]
    assert not world.alive(order_id) and world.run_hash(order_id) == {}


# --- restart --------------------------------------------------------------------


def test_a_restarted_backend_follows_a_process_that_is_still_alive(world: Env) -> None:
    order_id = world.post("SHIM:GATEPR make the change")
    world.manager.poll_orders()
    assert world.alive(order_id) and world.run_hash(order_id)

    # A new process: new runtime, new manager, same Redis and disk.
    runtime = world.make_runtime()
    manager = world.make_manager(runtime)
    for _ in range(3):
        manager.poll_runs(force=True)
    assert world.settled(order_id) is None and world.alive(order_id)

    (world.bin / "go").write_text("")
    row = world.settle(order_id, manager)
    assert row["status"] == "finished" and row["pr_url"] == f"{REPO}/pull/1"
    # It never launched again: one call, one pull request.
    assert len(world.calls()) == 1 and len(world.prs()) == 1
    # Events read before the restart were not traced a second time.
    assert world.trace.kinds(f"cc-{order_id}").count("assistant") == 1


def test_a_process_that_died_without_a_result_is_an_error_and_is_never_relaunched(world: Env) -> None:
    order_id = world.post("SHIM:CRASH die mid-run")
    world.manager.poll_orders()
    deadline = time.monotonic() + 10
    while world.alive(order_id) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not world.alive(order_id)

    runtime = world.make_runtime()
    manager = world.make_manager(runtime)
    row = world.settle(order_id, manager)
    assert row["status"] == "error" and "exited without a result" in row["detail"]
    assert "not relaunching" in row["detail"]
    manager.poll_orders()
    assert len(world.calls()) == 1 and world.prs() == []


def test_a_launch_interrupted_before_the_pid_was_recorded_is_an_error(world: Env) -> None:
    from ClaudeCodeManager import workspace as ws

    order_id = world.post("SHIM:PR go")
    world.manager.poll_orders()
    world.settle(order_id)
    # Rewind one order to the state a crash between "state written" and "pid recorded" leaves.
    stuck = work_wire.dispatch_work(
        world.redis, INPUT, {"repo_url": REPO, "title": "t", "instructions": "x", "issue": "8"}
    )
    folder = world.work / stuck
    folder.mkdir()
    ws.save_state(folder, {"run_key": f"cc-{stuck}", "order_id": stuck, "spawning": True, "pid": 0})
    status = world.runtime.poll(f"cc-{stuck}")
    assert status.status == "error" and "interrupted" in status.detail and "not relaunching" in status.detail


def test_a_second_launch_of_the_same_order_is_refused(world: Env) -> None:
    order_id = world.post("SHIM:SLEEP wait")
    world.manager.poll_orders()
    order = work_wire.cloud_order_from_work(world.redis.hgetall(work_wire.work_key(order_id)))
    with pytest.raises(AgentRunError, match="not launching again"):
        world.runtime.launch(order)
    # And the manager does not hand it to the runtime either.
    assert world.manager.handle_order(work_wire.work_key(order_id), world.redis.hgetall(work_wire.work_key(order_id))) is False
    world.wait_for_call()
    time.sleep(0.3)
    assert len(world.calls()) == 1
    world.manager.cancel(f"cc-{order_id}")


# --- the line -------------------------------------------------------------------


def test_max_agents_one_runs_one_at_a_time_and_keeps_the_rest_in_order(world: Env) -> None:
    first = world.post("SHIM:SLEEP first", title="one")
    second = world.post("SHIM:PR second", title="two", issue="8")
    third = world.post("SHIM:PR third", title="three", issue="9")
    assert world.manager.poll_orders() == 1
    assert world.alive(first) and not (world.work / second).exists()
    assert world.redis.lrange(f"CLAUDECODEQUEUE:{INPUT}", 0, -1) == [second, third]
    # A restart recovers exactly the held line, and still launches nothing.
    manager = world.make_manager(world.runtime)
    assert manager.poll_orders() == 0
    assert [fields["order_id"] for _k, fields in manager._pending] == [second, third]
    assert world.redis.lrange(f"CLAUDECODEQUEUE:{INPUT}", 0, -1) == [second, third]
    # Free the slot: the oldest waiting order goes next, the other still waits.
    manager.cancel(f"cc-{first}")
    assert manager.poll_orders() == 1
    assert (world.work / second).exists() and not (world.work / third).exists()
    assert world.redis.lrange(f"CLAUDECODEQUEUE:{INPUT}", 0, -1) == [third]
    world.settle(second, manager)
    assert manager.poll_orders() == 1
    assert world.settle(third, manager)["status"] == "finished"
    assert world.redis.lrange(f"CLAUDECODEQUEUE:{INPUT}", 0, -1) == []


def test_max_agents_two_runs_two_and_counts_only_this_member(world: Env) -> None:
    manager = world.make_manager(world.runtime, max_agents=2)
    world.manager = manager
    ids = [world.post("SHIM:SLEEP busy", title=f"t{n}", issue=str(10 + n)) for n in range(3)]
    manager.poll_orders()
    manager.poll_orders()
    assert world.alive(ids[0]) and world.alive(ids[1]) and not (world.work / ids[2]).exists()
    # A run of another member does not use this member's slots.
    other = world.make_manager(world.runtime, input_id="other-member", max_agents=1)
    assert other._active() == 0 and manager._active() == 2
    for order_id in ids[:2]:
        manager.cancel(f"cc-{order_id}")


def test_an_order_that_never_reached_the_queue_is_not_recovered(world: Env) -> None:
    stray = work_wire.dispatch_work(
        world.redis, INPUT, {"repo_url": REPO, "title": "t", "instructions": "SHIM:PR", "issue": "5"}
    )
    manager = world.make_manager(world.runtime)  # nothing published to its inbox
    assert manager.poll_orders() == 0 and not (world.work / stray).exists()


# --- claims ---------------------------------------------------------------------


def test_a_running_or_held_claude_order_holds_its_ticket(world: Env) -> None:
    """Issue Selector must not send a second agent at a ticket Claude Code has."""
    from samdesk_contracts.wire.claims import CLAIMED, issue_claims

    first = world.post("SHIM:SLEEP busy", issue="31")
    waiting = world.post("SHIM:PR later", issue="32")
    world.manager.poll_orders()
    claims = issue_claims(world.redis, "acme", "widgets", set())
    assert claims[31][0] == CLAIMED  # a live CLAUDECODERUN
    assert claims[32][0] == CLAIMED  # held on CLAUDECODEQUEUE
    # A settled, finished order keeps its claim through the handoff window; a
    # cancelled one frees it.
    world.manager.cancel(f"cc-{first}")
    world.manager.reject(waiting)
    assert 32 not in issue_claims(world.redis, "acme", "widgets", set())


# --- trace ----------------------------------------------------------------------


def test_the_stream_is_filed_as_agent_trace_records(world: Env) -> None:
    order_id = world.post("SHIM:PR make the change")
    world.manager.poll_orders()
    world.settle(order_id)
    run_key = f"cc-{order_id}"
    kinds = world.trace.kinds(run_key)
    assert kinds[0] == "run"
    for kind in ("init", "assistant", "tool_call", "tool_result", "usage", "cost", "result"):
        assert kind in kinds, kinds
    first = world.trace.records(run_key)[0]
    assert first["run_id"] and first["order_id"] == order_id and "SHIM:PR" in first["prompt"]
    entry = world.trace.streams[TRACE_STREAM][0]
    assert entry["graph"] == "" and entry["issue"] == "7"
    # The trace names the run, and the session lines exist.
    assert all(r["agent_id"] == run_key for r in world.trace.records())
    assert any(line.startswith("assistant ") for line in world.trace.lines())
    from samdesk_contracts.trace import trace_path

    assert trace_path(agent_id=run_key, graph="g", issue="7").parts[-3:] == ("g", "issue-7", f"{run_key}.jsonl")


# --- the stream reader ----------------------------------------------------------


def _events(name: str) -> list[dict]:
    from ClaudeCodeManager import stream

    return [e for e in (stream.parse_line(line) for line in (FIXTURES / name).read_text().splitlines()) if e]


def test_the_real_fixture_reads_as_an_auth_failure() -> None:
    from ClaudeCodeManager import stream

    events = _events("real_no_credential.jsonl")
    assert [e["type"] for e in events] == ["system", "assistant", "result"]
    summary = stream.summarize(events)
    assert summary.session_id and summary.model == "claude-sonnet-5-5"
    assert summary.result["is_error"] is True and summary.auth_failed and not summary.usage_limit
    kinds = [kind for event in events for kind, _ in stream.translate(event)]
    assert kinds == ["init", "assistant", "cost", "result"] or kinds == ["init", "assistant", "usage", "cost", "result"]


def test_the_synthetic_fixture_maps_onto_trace_kinds() -> None:
    from ClaudeCodeManager import stream

    events = _events("synthetic_pr_run.jsonl")
    records = [pair for event in events for pair in stream.translate(event)]
    assert [k for k, _ in records] == [
        "init", "thinking", "assistant", "tool_call", "tool_result", "tool_call", "tool_result",
        "rate_limit", "usage", "cost", "result",
    ]
    call = next(f for k, f in records if k == "tool_call")
    assert call == {"name": "Read", "tool_use_id": "toolu_1", "input": {"file_path": "a.py"}}
    failed = [f for k, f in records if k == "tool_result"][1]
    assert failed["is_error"] is True and failed["content"] == "boom"
    usage = next(f for k, f in records if k == "usage")
    assert usage["input_tokens"] == 42 and usage["cache_read_input_tokens"] == 100
    cost = next(f for k, f in records if k == "cost")
    assert cost["total_cost_usd"] == 0.0123 and cost["num_turns"] == 3
    summary = stream.summarize(events)
    assert summary.result["subtype"] == "success" and not summary.auth_failed and not summary.usage_limit


def test_limits_and_partial_lines() -> None:
    from ClaudeCodeManager import stream

    assert stream.looks_like_usage_limit("Claude AI usage limit reached|1800000000")
    assert stream.looks_like_usage_limit("anything", status=429)
    assert stream.looks_like_usage_limit("You have hit your limit; resets 5pm")
    assert not stream.looks_like_usage_limit("tests failed")
    assert stream.parse_line('{"type":"result"') is None and stream.parse_line("not json") is None
    rejected = stream.summarize([{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 5}}])
    assert "rate limit rejected" in rejected.usage_limit


# --- wire -----------------------------------------------------------------------


def test_the_wire_aliases_the_cloud_names_to_the_claude_ones() -> None:
    assert wire.cloudrun_key("cc-1") == "CLAUDECODERUN:cc-1" and wire.CLOUDRUN_PREFIX == "CLAUDECODERUN:"
    assert wire.cloudqueue_key("m") == "CLAUDECODEQUEUE:m"
    assert wire.cloudqueuemeta_key("m") == "CLAUDECODEQUEUEMETA:m"
    assert not "CLAUDECODEQUEUEMETA:m".startswith(wire.CLAUDECODEQUEUE_PREFIX)
    assert wire.cloudsettled_key("o") == cloud_wire.cloudsettled_key("o")
    assert wire.CLOUDFINISHED_STREAM == cloud_wire.CLOUDFINISHED_STREAM == "CLOUDFINISHED"
    assert wire.order_id_from_run_key(wire.run_key_for_order("abc")) == "abc"
    with pytest.raises(ValueError):
        wire.order_id_from_run_key("bc-abc")
    fields = wire.cloudrun_fields(
        order_id="o", repo_url=REPO, title="t", status="running", run_id="sid", pid="42", branch="b", input_id="m"
    )
    parsed = wire.parse_cloudrun(fields)
    assert (parsed["pid"], parsed["session_id"], parsed["branch"], parsed["input_id"]) == ("42", "sid", "b", "m")
    # A row written before these extras still parses.
    assert wire.parse_cloudrun({k: v for k, v in fields.items() if k not in ("pid", "branch")})["pid"] == ""
    done = wire.cloudfinished_fields(order_id="o", status="error", agent_id="cc-o", detail="no\n pull   request")
    assert done["detail"] == "no pull request"
    assert "detail" not in wire.cloudfinished_fields(order_id="o", status="error", agent_id="cc-o")
    assert cloud_wire.parse_cloudfinished(done)["status"] == "error"
