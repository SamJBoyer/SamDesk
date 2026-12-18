"""One order: prepare the workspace, run Claude Code, keep the record.

A ``Run`` is one thread and the only writer of ``runs/<order_id>/state.json``.
The agent never sees ``agent-control``: the child's stdout and stderr come back
through pipes, and everything the canvas learns about the run is what this file
wrote from them. That text is **agent output** (the agent shares a uid with the
CLI and can write to its stdout itself), so it is redacted of the tokens, bounded
in size, in line length and in nesting, and never trusted for anything but a label.

Root never runs git in the workspace (the clone and checkout run as the slot
user) and never follows a path inside it.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from agent_host import fs, procs
from agent_host.config import (
    BRANCH,
    CHILD_ENV_NAMES,
    GITHUB_URL,
    MODEL,
    SECRET_GH,
    SECRET_OAUTH,
    SESSION_ID,
    Config,
)
from agent_host.redact import Redactor

log = logging.getLogger("agent_host.run")

TERMINAL = {"exited", "error", "startup_error", "cancelled"}
# A terminal ``result`` event nests a few levels; a line deeper than this is not one.
MAX_JSON_DEPTH = 64
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

GITCONFIG = """[user]
\tname = SamDesk Claude Code
\temail = claude-code@users.noreply.github.com
[credential "https://github.com"]
\thelper =
\thelper = !gh auth git-credential
[advice]
\tdetachedHead = false
"""

_PICTURE_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


class StartupError(Exception):
    """The agent was never started: nothing of it exists to stop or to find a PR for."""


def read_secret(config: Config, name: str) -> str:
    try:
        return (config.secrets / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _clip(text: Any, limit: int) -> str:
    value = str(text if text is not None else "")
    return value if len(value) <= limit else value[:limit] + "..."


def clean(text: Any, limit: int) -> str:
    """Agent text as a label: clipped, without control characters."""
    return _CONTROL.sub("", _clip(text, limit))


def json_depth_exceeds(line: bytes, limit: int = MAX_JSON_DEPTH) -> bool:
    """Whether the JSON in ``line`` nests deeper than ``limit`` (brackets inside strings do not count).

    Checked before ``json.loads``: an agent can write a line of 200,000 ``[``
    straight into the CLI's stdout, and parsing it raises ``RecursionError``.
    """
    depth = 0
    in_string = False
    escaped = False
    for char in line:
        if in_string:
            if escaped:
                escaped = False
            elif char == 92:
                escaped = True
            elif char == 34:
                in_string = False
            continue
        if char == 34:
            in_string = True
        elif char in (123, 91):
            depth += 1
            if depth > limit:
                return True
        elif char in (125, 93):
            depth -= 1
    return False


class Run(threading.Thread):
    def __init__(self, config: Config, order_id: str, job: dict, slot: int) -> None:
        super().__init__(name=f"run-{order_id}", daemon=True)
        self.config = config
        self.order_id = order_id
        self.job = job
        self.slot = slot
        self.uid, self.gid = config.slots[slot]
        self.dir = config.control / "runs" / order_id
        self.workspace = config.work / order_id
        self.home = config.work / ".home" / order_id
        self.tmp = self.home / "tmp"
        self.state: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._result: Optional[dict] = None
        self._events_bytes = 0
        self._events_dropped = 0
        self._events_skipped = 0
        self._stderr_bytes = 0
        self.redactor = Redactor()
        # Set when a process of this slot user could not be killed: the runner
        # takes the slot out of service rather than give it to another run.
        self.unhealthy = False
        self.done = threading.Event()

    # --- the record ---

    def _save(self, **fields: Any) -> None:
        with self._lock:
            self.state.update(fields)
            fs.write_json_atomic(self.dir / "state.json", self.state)

    def _base_state(self) -> dict:
        job = self.job
        return {
            "version": 1,
            "order_id": self.order_id,
            "status": "starting",
            "slot": self.slot + 1,
            "uid": self.uid,
            "pid": 0,
            "started_at": time.time(),
            "finished_at": 0,
            "exit_code": None,
            "killed": "",
            "detail": "",
            "kind": job.get("kind"),
            "branch": job.get("branch"),
            "base": job.get("base"),
            "base_sha": job.get("base_sha", ""),
            "session_id": job.get("session_id"),
            "result": None,
            "events_bytes": 0,
            "events_dropped": 0,
            "events_skipped": 0,
        }

    # --- the thread ---

    def run(self) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=False)
            os.chmod(self.dir, 0o700)
            self.state = self._base_state()
            self._save()
            try:
                self._execute()
            except StartupError as exc:
                self._finish(status="startup_error", detail=str(exc))
            except Exception as exc:  # noqa: BLE001 - never lose the record
                log.exception("run %s failed", self.order_id)
                self._finish(status="error", detail=f"agent-host error: {exc}")
        except FileExistsError:
            # A record already exists: this order was launched before. Do not touch it.
            log.error("run %s already has a record; not launching", self.order_id)
        finally:
            if not procs.kill_uid(self.uid, timeout=self.config.kill_timeout_sec):
                self.unhealthy = True
            else:
                # Nothing of the slot is alive: take the directories out of every slot
                # user's reach (the next run of this uid must not read this one).
                lock_down(self.workspace, self.home)
            self._scrub_shared()
            self.done.set()

    def _finish(self, *, status: str, detail: str = "", killed: str = "", exit_code: Any = None) -> None:
        self._save(
            status=status,
            detail=self.redactor.text(clean(detail, 800)),
            killed=killed or self.state.get("killed", ""),
            exit_code=exit_code if exit_code is not None else self.state.get("exit_code"),
            finished_at=time.time(),
            result=self._result,
            events_bytes=self._events_bytes,
            events_dropped=self._events_dropped,
            events_skipped=self._events_skipped,
        )

    def _validate(self) -> None:
        job = self.job
        cfg = self.config
        url = str(job.get("repo_url") or "")
        if not (GITHUB_URL.match(url) or (cfg.allow_local_repos and url.startswith("/"))):
            raise StartupError(f"repo_url is not an https://github.com repository: {_clip(url, 80)!r}")
        kind = job.get("kind")
        if kind not in {"new", "fix"}:
            raise StartupError("job kind must be 'new' or 'fix'")
        for name in ("branch", "base"):
            if not BRANCH.match(str(job.get(name) or "")) or ".." in str(job.get(name)):
                raise StartupError(f"job {name} is not a plain branch name")
        if not MODEL.match(str(job.get("model") or "")):
            raise StartupError("job model is not a plain model id")
        if not SESSION_ID.match(str(job.get("session_id") or "")):
            raise StartupError("job session_id is not a UUID")
        try:
            turns = int(job.get("max_turns"))
            timeout = float(job.get("timeout_min"))
        except (TypeError, ValueError):
            raise StartupError("job max_turns / timeout_min are not numbers") from None
        if not (1 <= turns <= 2000 and 0.05 <= timeout <= 720):
            raise StartupError("job max_turns / timeout_min are out of range")
        if not isinstance(job.get("prompt"), str) or not job["prompt"].strip():
            raise StartupError("job has no prompt")

    def _env(self, oauth: str, gh: str) -> dict:
        env = {
            "CLAUDE_CODE_OAUTH_TOKEN": oauth,
            "GH_TOKEN": gh,
            "HOME": str(self.home),
            "PATH": self.config.path,
            "GIT_TERMINAL_PROMPT": "0",
            "TMPDIR": str(self.tmp),
        }
        assert tuple(env) == CHILD_ENV_NAMES
        return env

    def _as_slot(self, argv: list, env: dict, cwd: Path, timeout: float) -> subprocess.CompletedProcess:
        try:
            done = procs.run_as(self.uid, self.gid, argv, env=env, cwd=str(cwd), timeout=timeout)
        except subprocess.TimeoutExpired:
            procs.kill_uid(self.uid, timeout=self.config.kill_timeout_sec)
            raise StartupError(f"{argv[0]} {argv[1]} timed out after {timeout:g}s") from None
        except OSError as exc:
            raise StartupError(f"could not run {argv[0]}: {exc}") from exc
        done.stdout = self.redactor.text(done.stdout)
        done.stderr = self.redactor.text(done.stderr)
        return done

    def _scrub_shared(self) -> None:
        """Delete this slot user's files in /tmp, /var/tmp and /dev/shm, as that user."""
        cfg = self.config
        try:
            procs.run_as(
                self.uid, self.gid,
                ["python3", "-m", "agent_host.purge", "--shared", *cfg.shared_tmp_dirs],
                env={"PATH": cfg.path, "PYTHONPATH": cfg.package_path},
                cwd="/", timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("run %s: could not scrub the shared temp dirs: %s", self.order_id, exc)

    def _execute(self) -> None:
        cfg = self.config
        self._validate()
        oauth = read_secret(cfg, SECRET_OAUTH)
        gh = read_secret(cfg, SECRET_GH)
        if not oauth:
            raise StartupError(
                "CLAUDE_CODE_OAUTH_TOKEN is not set in agent-host: this factory runs on the "
                "subscription and never falls back to an API key"
            )
        if not gh:
            raise StartupError(
                "AGENT_GH_TOKEN is not set in agent-host: the agent opens its own pull request with a "
                "token of its own (a fine-grained token limited to the target repositories; "
                "see source/agent_host/README.md)"
            )
        self.redactor = Redactor((oauth, gh))
        # A slot is only given to a run when nothing of the last one is left. If a
        # process survives SIGKILL the slot is taken out of service, not reused.
        if not procs.kill_uid(self.uid, timeout=cfg.kill_timeout_sec):
            self.unhealthy = True
            raise StartupError("a process of the slot user survived SIGKILL; the slot is out of service")
        self._scrub_shared()
        self._prepare_dirs()
        env = self._env(oauth, gh)
        job = self.job
        url = job["repo_url"]
        done = self._as_slot(
            ["git", "clone", "--no-tags", url, str(self.workspace)],
            env, self.home, cfg.clone_timeout_sec,
        )
        if done.returncode != 0:
            raise StartupError(f"Could not clone {url}: {(done.stderr or done.stdout).strip()}"[:800])
        heads = self._as_slot(
            ["git", "for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/origin"],
            env, self.workspace, 60,
        ).stdout.split()
        branch, base = job["branch"], job["base"]
        if job["kind"] == "fix":
            if branch not in heads:
                raise StartupError(f"Branch {branch!r} does not exist on {url}")
            step = self._as_slot(["git", "checkout", branch], env, self.workspace, 60)
        else:
            if base not in heads:
                raise StartupError(f"Base branch {base!r} does not exist on {url}")
            step = self._as_slot(
                ["git", "checkout", "-B", branch, f"origin/{base}"], env, self.workspace, 60
            )
        if step.returncode != 0:
            raise StartupError(f"git checkout failed: {(step.stderr or step.stdout).strip()}"[:800])
        head = self._as_slot(["git", "rev-parse", "HEAD"], env, self.workspace, 60).stdout.strip()
        self._save(head_sha=head)
        self._launch(env)

    def _prepare_dirs(self) -> None:
        cfg = self.config
        homes = cfg.work / ".home"
        if not homes.is_dir():
            homes.mkdir(mode=0o711, exist_ok=True)
        try:
            fs.mkdir_exclusive(self.workspace, self.uid, self.gid)
            fs.mkdir_exclusive(self.home, self.uid, self.gid)
            fs.mkdir_exclusive(self.tmp, self.uid, self.gid)
        except FileExistsError:
            raise StartupError(f"a workspace for {self.order_id} already exists") from None
        except OSError as exc:
            raise StartupError(f"could not prepare the workspace: {exc}") from exc
        fs.write_file_for(
            self.home / ".gitconfig",
            (GITCONFIG + self.config.gitconfig_extra).encode(),
            self.uid, self.gid, 0o644,
        )
        for name, key in (("pr-title.txt", "pr_title"), ("pr-body.md", "pr_body")):
            if self.job.get(key):
                fs.write_file_for(
                    self.home / name, str(self.job[key]).encode(), self.uid, self.gid, 0o644
                )
        pictures = [p for p in (self.job.get("pictures") or []) if isinstance(p, dict)]
        if pictures:
            folder = self.home / "pictures"
            fs.mkdir_exclusive(folder, self.uid, self.gid, 0o755)
            deadline = time.monotonic() + cfg.picture_budget_sec
            total = 0
            for index, picture in enumerate(pictures[:10], start=1):
                if time.monotonic() >= deadline or total >= cfg.picture_total_bytes:
                    log.warning("run %s: picture budget spent, skipping the rest", self.order_id)
                    break
                total += self._write_picture(folder, index, picture, deadline, cfg.picture_total_bytes - total)

    def _write_picture(self, folder: Path, index: int, picture: dict, deadline: float, room: int) -> int:
        """Write one picture; returns the bytes written (0 when skipped)."""
        cfg = self.config
        limit = min(cfg.picture_max_bytes, room)
        data = b""
        mime = str(picture.get("mime") or "")
        try:
            if picture.get("data_b64"):
                data = base64.b64decode(str(picture["data_b64"]), validate=True)
            elif str(picture.get("url") or "").startswith("https://"):
                request = urllib.request.Request(
                    picture["url"], headers={"User-Agent": "SamDesk-agent-host"}
                )
                budget = max(1.0, min(cfg.picture_timeout_sec, deadline - time.monotonic()))
                with urllib.request.urlopen(request, timeout=budget) as response:  # noqa: S310
                    data = response.read(limit + 1)
                    mime = mime or str(response.headers.get_content_type() or "")
        except Exception as exc:  # noqa: BLE001 - a picture is context, not the order
            log.warning("run %s: picture %s skipped: %s", self.order_id, index, exc)
            return 0
        if not data or len(data) > limit or time.monotonic() > deadline:
            return 0
        ext = _PICTURE_EXT.get(mime.lower())
        if not ext:
            suffix = Path(urlparse(str(picture.get("url") or "")).path).suffix.lower()
            ext = suffix if suffix in set(_PICTURE_EXT.values()) else ".png"
        fs.write_file_for(folder / f"picture-{index}{ext}", data, self.uid, self.gid, 0o644)
        return len(data)

    # --- the process ---

    def _argv(self) -> list:
        cfg = self.config
        job = self.job
        argv = [
            cfg.claude_bin,
            "-p",
            "--output-format", "stream-json",
            "--verbose",
            "--model", str(job["model"]),
            "--permission-mode", "bypassPermissions",
            "--max-turns", str(int(job["max_turns"])),
            "--session-id", str(job["session_id"]),
        ]
        try:
            # RLIMIT_NPROC counts every process of the uid: one slot cannot use up
            # the container's pids_limit and starve the others.
            argv = [*procs.nproc_prefix(cfg.nproc_limit, cfg.path), *argv]
        except FileNotFoundError as exc:
            raise StartupError(str(exc)) from exc
        return argv

    def _launch(self, env: dict) -> None:
        cfg = self.config
        job = self.job
        prompt = job["prompt"].replace("{HOME}", str(self.home)).replace("{WORKSPACE}", str(self.workspace))
        prompt_path = self.dir / "prompt.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        os.chmod(prompt_path, 0o600)
        events = open(self.dir / "events.jsonl", "ab")  # noqa: SIM115
        stderr = open(self.dir / "stderr.log", "ab")  # noqa: SIM115
        stdin = open(prompt_path, "rb")  # noqa: SIM115
        try:
            try:
                proc = subprocess.Popen(
                    self._argv(),
                    cwd=str(self.workspace),
                    env=env,
                    stdin=stdin,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                    close_fds=True,
                    user=self.uid,
                    group=self.gid,
                    extra_groups=[],
                    umask=procs.SLOT_UMASK,
                )
            except OSError as exc:
                raise StartupError(f"claude could not be started: {exc}") from exc
            finally:
                stdin.close()
            self._verify_nproc(proc)
            self._save(status="running", pid=proc.pid)
            readers = [
                threading.Thread(target=self._pump_stdout, args=(proc, events), daemon=True),
                threading.Thread(target=self._pump_stderr, args=(proc, stderr), daemon=True),
            ]
            for reader in readers:
                reader.start()
            killed = self._watch(proc)
            code = proc.wait()
            for reader in readers:
                reader.join(timeout=10)
        finally:
            events.close()
            stderr.close()
        # Whatever the agent left running (a dev server, a setsid escape) goes now:
        # "exited" means nothing of the slot is alive.
        stopped = procs.kill_uid(self.uid, timeout=cfg.kill_timeout_sec)
        if not stopped:
            self.unhealthy = True
            self._finish(status="error", killed=killed, exit_code=code,
                         detail="processes of the slot user survived SIGKILL")
            return
        if killed == "timeout":
            self._finish(
                status="error", killed="timeout", exit_code=code,
                detail=f"timed out after {float(job['timeout_min']):g} min",
            )
        elif killed == "cancel":
            self._finish(status="cancelled", killed="cancel", exit_code=code, detail="cancelled")
        else:
            self._finish(status="exited", exit_code=code)

    def _verify_nproc(self, proc: subprocess.Popen) -> None:
        """Check, in the child itself, that the process limit really is in effect; if not, do not run.

        The limit is applied by ``prlimit`` after the uid switch and inherited by
        everything the agent starts. Whatever differs between hosts (a different
        ``prlimit``, a wrapper that did not run), the effective value is read from
        ``/proc/<pid>/limits`` once the process has exec'd (a zombie keeps its
        limits, so a very short run can still be checked) and the run fails closed
        when it is not the configured one.
        """
        want = int(self.config.nproc_limit or 0)
        if not want:
            return
        deadline = time.monotonic() + 5.0
        seen = "unreadable"
        while time.monotonic() < deadline:
            seen = _nproc_limits(proc.pid)
            if seen == (want, want):
                return
            time.sleep(0.02)
        procs.kill_uid(self.uid, timeout=self.config.kill_timeout_sec)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        raise StartupError(
            f"the process limit (RLIMIT_NPROC {want}) is not in effect in the agent process "
            f"(it reads {seen}); not running an unbounded agent"
        )

    def _watch(self, proc: subprocess.Popen) -> str:
        """Wait for the process; stop it on the timeout or a cancel file. Returns why."""
        cfg = self.config
        deadline = time.monotonic() + float(self.job["timeout_min"]) * 60.0
        cancel = cfg.control / "cancel" / self.order_id
        while proc.poll() is None:
            reason = ""
            if cancel.exists():
                reason = "cancel"
            elif time.monotonic() > deadline:
                reason = "timeout"
            if reason:
                self._save(killed=reason)
                procs.kill_uid(self.uid, term_grace=cfg.term_grace_sec, timeout=cfg.kill_timeout_sec)
                if reason == "cancel":
                    try:
                        cancel.unlink()
                    except OSError:
                        pass
                return reason
            time.sleep(0.1)
        return ""

    # --- the pipes (agent output: redact, bound, never trust) ---

    def _pump_stdout(self, proc: subprocess.Popen, out) -> None:
        pipe = proc.stdout
        limit = self.config.line_max_bytes
        while True:
            line = pipe.readline(limit + 1)
            if not line:
                return
            try:
                self._take_line(pipe, line, limit, out)
            except Exception:  # noqa: BLE001 - one bad line never stops the pump
                self._events_skipped += 1
                log.warning("run %s: skipped an unreadable stdout line", self.order_id, exc_info=True)

    def _take_line(self, pipe, line: bytes, limit: int, out) -> None:
        cfg = self.config
        if len(line) > limit and not line.endswith(b"\n"):
            total = len(line)
            while True:
                rest = pipe.readline(limit)
                total += len(rest)
                if not rest or rest.endswith(b"\n"):
                    break
            line = json.dumps({"type": "samdesk_truncated", "bytes": total}).encode() + b"\n"
        elif not line.endswith(b"\n"):
            line += b"\n"
        line = self.redactor.bytes(line)
        if b"\\u" in line:
            line = self._without_escaped_secrets(line)
        # The CLI does not put ``type`` first in a result event, so look for it.
        if b'"type":"result"' in line:
            self._note_result(line)
        # Every line counts against the cap, a result included: the verdict is
        # GitHub's, and the summary of the first result is kept in ``state.json``.
        if self._events_bytes + len(line) > cfg.events_max_bytes:
            self._events_dropped += 1
            return
        out.write(line)
        out.flush()
        self._events_bytes += len(line)

    def _without_escaped_secrets(self, line: bytes) -> bytes:
        """A token written with JSON ``\\u`` escapes decodes to the real token downstream.

        Decode the line, redact every string, and write that when it changed.
        """
        if json_depth_exceeds(line):
            return line
        try:
            decoded = json.loads(line)
            clean_value = self.redactor.value(decoded)
        except Exception:  # noqa: BLE001 - not JSON, or too much: the raw redaction stands
            return line
        if clean_value == decoded:
            return line
        return json.dumps(clean_value, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"

    def _note_result(self, line: bytes) -> None:
        """Keep the FIRST ``result`` event. A later one is agent output pretending to be the CLI."""
        if self._result is not None:
            return
        if json_depth_exceeds(line):
            self._events_skipped += 1
            return
        try:
            event = json.loads(line)
        except Exception:  # noqa: BLE001 - RecursionError, MemoryError, bad JSON: all just a skipped line
            self._events_skipped += 1
            return
        if isinstance(event, dict) and event.get("type") == "result":
            self._result = {
                "subtype": self.redactor.text(clean(event.get("subtype"), 60)),
                "is_error": bool(event.get("is_error")),
                "result": self.redactor.text(clean(event.get("result"), 2000)),
                "num_turns": event.get("num_turns") if isinstance(event.get("num_turns"), (int, float)) else None,
                "total_cost_usd": event.get("total_cost_usd") if isinstance(event.get("total_cost_usd"), (int, float)) else None,
                "api_error_status": event.get("api_error_status") if isinstance(event.get("api_error_status"), (int, str)) else None,
                "terminal_reason": self.redactor.text(clean(event.get("terminal_reason"), 60)),
            }

    def _pump_stderr(self, proc: subprocess.Popen, out) -> None:
        cap = self.config.stderr_max_bytes
        pipe = proc.stderr
        carry = b""
        while True:
            chunk = pipe.readline(65536)
            if not chunk:
                self._write_stderr(out, carry, cap)
                return
            data = carry + chunk
            if data.endswith(b"\n"):
                # A whole line: nothing can continue it.
                ready, carry = data, b""
            else:
                # Hold back the unredacted tail (at least the longest secret, doubled) and
                # never cut through a secret: the next read is redacted together with it.
                cut = self.redactor.cut_point(data)
                ready, carry = data[:cut], data[cut:]
            self._write_stderr(out, ready, cap)

    def _write_stderr(self, out, data: bytes, cap: int) -> None:
        if not data:
            return
        room = cap - self._stderr_bytes
        if room <= 0:
            return
        data = self.redactor.bytes(data)[:room]
        out.write(data)
        out.flush()
        self._stderr_bytes += len(data)


def _nproc_limits(pid: int):
    """``(soft, hard)`` of "Max processes" for ``pid`` from ``/proc``, or ``None``."""
    try:
        for line in Path(f"/proc/{int(pid)}/limits").read_text(encoding="utf-8").splitlines():
            if line.startswith("Max processes"):
                parts = line.split()
                soft, hard = parts[2], parts[3]
                return (int(soft) if soft.isdigit() else -1, int(hard) if hard.isdigit() else -1)
    except (OSError, ValueError, IndexError):
        return None
    return None


def lock_down(*paths: Path) -> None:
    """Give each directory to root with mode 0700, through an fd that never follows a link.

    Called once the slot has no process left. The directories sit in a parent no
    slot user can write, so they cannot have been swapped; what is inside stays
    as it was, and is out of reach of every slot user, the owner's uid included.
    """
    for path in paths:
        try:
            fd = fs.open_dir_nofollow(path)
        except OSError:
            continue
        try:
            os.fchown(fd, 0, 0)
            os.fchmod(fd, 0o700)
        except OSError as exc:
            log.warning("could not lock down %s: %s", path, exc)
        finally:
            os.close(fd)


def hand_back(path: Path, uid: int, gid: int) -> bool:
    """Give a locked-down directory back to its slot user (so cleanup can run as that user)."""
    try:
        fd = fs.open_dir_nofollow(path)
    except OSError:
        return False
    try:
        os.fchown(fd, uid, gid)
        os.fchmod(fd, 0o700)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def cleanup_workspace(config: Config, order_id: str, uid: int, gid: int) -> bool:
    """Remove a settled run's workspace and home, as the slot user that owns them.

    True once both are gone. A failure (the slot's next run killed the helper, a
    directory the agent made immovable) is retried by the next cleanup pass.
    """
    for top in (config.work / order_id, config.work / ".home" / order_id):
        if top.is_symlink():
            # Not ours to follow; root removes the link itself.
            try:
                top.unlink()
            except OSError:
                return False
            continue
        if not top.is_dir():
            continue
        if not hand_back(top, uid, gid):
            return False
        try:
            procs.run_as(
                uid, gid,
                ["python3", "-m", "agent_host.purge", str(top)],
                env={"PATH": config.path, "PYTHONPATH": config.package_path},
                cwd="/",
                timeout=120,
            )
            os.rmdir(top)
        except (OSError, subprocess.SubprocessError):
            return False
    return True
