"""One order: prepare the workspace, run Claude Code, keep the record.

A ``Run`` is one thread and the only writer of ``runs/<order_id>/state.json``.
The agent never sees ``agent-control``: the child's stdout and stderr come back
through pipes, and everything the canvas learns about the run is what this file
wrote from them.

Root never runs git in the workspace (the clone and checkout run as the slot
user) and never follows a path inside it.
"""

from __future__ import annotations

import base64
import json
import logging
import os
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
    SESSION_ID,
    Config,
)

log = logging.getLogger("agent_host.run")

TERMINAL = {"exited", "error", "startup_error", "cancelled"}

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
        self.state: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._result: Optional[dict] = None
        self._events_bytes = 0
        self._events_dropped = 0
        self._stderr_bytes = 0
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
            procs.kill_uid(self.uid, timeout=self.config.kill_timeout_sec)
            self.done.set()

    def _finish(self, *, status: str, detail: str = "", killed: str = "", exit_code: Any = None) -> None:
        self._save(
            status=status,
            detail=detail,
            killed=killed or self.state.get("killed", ""),
            exit_code=exit_code if exit_code is not None else self.state.get("exit_code"),
            finished_at=time.time(),
            result=self._result,
            events_bytes=self._events_bytes,
            events_dropped=self._events_dropped,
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
        }
        assert tuple(env) == CHILD_ENV_NAMES
        return env

    def _as_slot(self, argv: list, env: dict, cwd: Path, timeout: float, secrets=()) -> subprocess.CompletedProcess:
        try:
            done = procs.run_as(self.uid, self.gid, argv, env=env, cwd=str(cwd), timeout=timeout)
        except subprocess.TimeoutExpired:
            procs.kill_uid(self.uid, timeout=self.config.kill_timeout_sec)
            raise StartupError(f"{argv[0]} {argv[1]} timed out after {timeout:g}s") from None
        except OSError as exc:
            raise StartupError(f"could not run {argv[0]}: {exc}") from exc
        for value in secrets:
            if value:
                done.stdout = done.stdout.replace(value, "***")
                done.stderr = done.stderr.replace(value, "***")
        return done

    def _execute(self) -> None:
        cfg = self.config
        self._validate()
        oauth = read_secret(cfg, "CLAUDE_CODE_OAUTH_TOKEN")
        gh = read_secret(cfg, "GH_TOKEN")
        if not oauth:
            raise StartupError(
                "CLAUDE_CODE_OAUTH_TOKEN is not set in agent-host: this factory runs on the "
                "subscription and never falls back to an API key"
            )
        if not gh:
            raise StartupError("GH_TOKEN is not set in agent-host: the agent opens its own pull request")
        secrets = (oauth, gh)
        # Kill leftovers of an earlier run of this slot before anything else.
        procs.kill_uid(self.uid, timeout=cfg.kill_timeout_sec)
        self._prepare_dirs()
        env = self._env(oauth, gh)
        job = self.job
        url = job["repo_url"]
        done = self._as_slot(
            ["git", "clone", "--no-tags", url, str(self.workspace)],
            env, self.home, cfg.clone_timeout_sec, secrets,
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
        except FileExistsError:
            raise StartupError(f"a workspace for {self.order_id} already exists") from None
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
            for index, picture in enumerate(pictures[:10], start=1):
                self._write_picture(folder, index, picture)

    def _write_picture(self, folder: Path, index: int, picture: dict) -> None:
        cfg = self.config
        data = b""
        mime = str(picture.get("mime") or "")
        try:
            if picture.get("data_b64"):
                data = base64.b64decode(str(picture["data_b64"]), validate=True)
            elif str(picture.get("url") or "").startswith("https://"):
                request = urllib.request.Request(
                    picture["url"], headers={"User-Agent": "SamDesk-agent-host"}
                )
                with urllib.request.urlopen(request, timeout=cfg.picture_timeout_sec) as response:  # noqa: S310
                    data = response.read(cfg.picture_max_bytes + 1)
                    mime = mime or str(response.headers.get_content_type() or "")
        except Exception as exc:  # noqa: BLE001 - a picture is context, not the order
            log.warning("run %s: picture %s skipped: %s", self.order_id, index, exc)
            return
        if not data or len(data) > cfg.picture_max_bytes:
            return
        ext = _PICTURE_EXT.get(mime.lower())
        if not ext:
            suffix = Path(urlparse(str(picture.get("url") or "")).path).suffix.lower()
            ext = suffix if suffix in set(_PICTURE_EXT.values()) else ".png"
        fs.write_file_for(folder / f"picture-{index}{ext}", data, self.uid, self.gid, 0o644)

    # --- the process ---

    def _launch(self, env: dict) -> None:
        cfg = self.config
        job = self.job
        prompt = job["prompt"].replace("{HOME}", str(self.home)).replace("{WORKSPACE}", str(self.workspace))
        prompt_path = self.dir / "prompt.txt"
        prompt_path.write_text(prompt, encoding="utf-8")
        os.chmod(prompt_path, 0o600)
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
        events = open(self.dir / "events.jsonl", "ab")  # noqa: SIM115
        stderr = open(self.dir / "stderr.log", "ab")  # noqa: SIM115
        stdin = open(prompt_path, "rb")  # noqa: SIM115
        try:
            try:
                proc = subprocess.Popen(
                    argv,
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
                )
            except OSError as exc:
                raise StartupError(f"claude could not be started: {exc}") from exc
            finally:
                stdin.close()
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

    def _watch(self, proc: subprocess.Popen) -> str:
        """Wait for the process; stop it on the timeout or a cancel file. Returns why."""
        cfg = self.config
        deadline = time.time() + float(self.job["timeout_min"]) * 60.0
        cancel = cfg.control / "cancel" / self.order_id
        while proc.poll() is None:
            reason = ""
            if cancel.exists():
                reason = "cancel"
            elif time.time() > deadline:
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

    def _pump_stdout(self, proc: subprocess.Popen, out) -> None:
        cfg = self.config
        pipe = proc.stdout
        limit = cfg.line_max_bytes
        while True:
            line = pipe.readline(limit + 1)
            if not line:
                return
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
            # The CLI does not put ``type`` first in a result event, so look for it.
            is_result = b'"type":"result"' in line and self._note_result(line)
            if self._events_bytes + len(line) > cfg.events_max_bytes and not is_result:
                self._events_dropped += 1
                continue
            out.write(line)
            out.flush()
            self._events_bytes += len(line)

    def _note_result(self, line: bytes) -> bool:
        try:
            event = json.loads(line)
        except ValueError:
            return False
        if isinstance(event, dict) and event.get("type") == "result":
            self._result = {
                "subtype": event.get("subtype"),
                "is_error": bool(event.get("is_error")),
                "result": _clip(event.get("result"), 2000),
                "num_turns": event.get("num_turns"),
                "total_cost_usd": event.get("total_cost_usd"),
                "api_error_status": event.get("api_error_status"),
                "terminal_reason": event.get("terminal_reason"),
            }
            return True
        return False

    def _pump_stderr(self, proc: subprocess.Popen, out) -> None:
        cap = self.config.stderr_max_bytes
        pipe = proc.stderr
        while True:
            chunk = pipe.read1(65536) if hasattr(pipe, "read1") else pipe.read(65536)
            if not chunk:
                return
            room = cap - self._stderr_bytes
            if room > 0:
                out.write(chunk[:room])
                out.flush()
                self._stderr_bytes += min(len(chunk), room)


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
