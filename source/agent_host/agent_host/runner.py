"""The runner: take jobs from ``agent-control``, run them in parallel, keep the records.

``agent-control`` layout (root only; the contract is
``source/contracts/agent-control.md``)::

    jobs/<order_id>.json      written by the canvas (temp file, then rename)
    claimed/<order_id>.json   the runner moved it here and gave it a slot
    cancel/<order_id>         written by the canvas to stop a run
    runs/<order_id>/          state.json, events.jsonl, stderr.log, prompt.txt
    heartbeat, info.json      written by the runner

One thread per run, so a slow clone never delays another run or the loop. A job
is never claimed twice and never relaunched: a restart marks every unfinished run
``error`` ("agent-host restarted") and kills every process of every slot user.
Whether the agent already opened a pull request is the canvas's question to ask
GitHub.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from agent_host import firewall, fs, procs
from agent_host.config import ORDER_ID, RESERVATION_TTL_SEC, SECRET_GH, SECRET_OAUTH, Config
from agent_host.run import TERMINAL, Run, cleanup_workspace, read_secret

log = logging.getLogger("agent_host.runner")


class Runner:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.boot = uuid.uuid4().hex[:12]
        self._runs: dict[str, Run] = {}
        self._slots: list[Optional[str]] = [None] * len(config.slots)
        # Slots with a process that survived SIGKILL: out of service until the runner restarts.
        self._bad: set[int] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._next_cleanup = 0.0
        self.egress = ""

    # --- layout ---

    @property
    def control(self) -> Path:
        return self.config.control

    def _dir(self, name: str) -> Path:
        return self.control / name

    def prepare(self) -> None:
        cfg = self.config
        for name in ("jobs", "claimed", "cancel", "runs", "reserved"):
            self._dir(name).mkdir(parents=True, exist_ok=True)
        os.chmod(self.control, 0o700)
        if cfg.secrets.is_dir():
            # Compose writes the files 0444; the directory mode keeps slot users out.
            # If it cannot be locked the agent could read the tokens: do not run.
            try:
                os.chmod(cfg.secrets, 0o700)
            except OSError as exc:
                raise RuntimeError(f"cannot make {cfg.secrets} root-only: {exc}") from exc
        cfg.work.mkdir(parents=True, exist_ok=True)
        # Slot users traverse /agent-work to reach their own directory and can
        # list nothing there; they cannot create anything at this level.
        os.chmod(cfg.work, 0o711)
        (cfg.work / ".home").mkdir(mode=0o711, exist_ok=True)
        os.chmod(cfg.work / ".home", 0o711)

    # --- start-up: never trust what a previous runner left ---

    def recover(self) -> None:
        """Kill every slot user's processes; mark unfinished runs ``error``; relaunch nothing."""
        for uid, _gid in self.config.slots:
            procs.kill_uid(uid, timeout=self.config.kill_timeout_sec)
        runs = self._dir("runs")
        for folder in sorted(runs.iterdir()):
            path = folder / "state.json"
            state = fs.read_json(path)
            if state is None:
                if folder.is_dir() and not (folder / "state.json").exists():
                    fs.write_json_atomic(
                        path,
                        {"version": 1, "order_id": folder.name, "status": "error", "killed": "restart",
                         "detail": "agent-host restarted before the run was recorded",
                         "finished_at": time.time(), "result": None, "pid": 0},
                    )
                continue
            if state.get("status") in TERMINAL:
                continue
            state.update(
                status="error",
                killed="restart",
                detail="agent-host restarted; the agent was stopped and is not relaunched",
                finished_at=time.time(),
            )
            fs.write_json_atomic(path, state)
        for job in sorted(self._dir("claimed").glob("*.json")):
            order_id = job.stem
            if not ORDER_ID.match(order_id):
                continue
            record = runs / order_id / "state.json"
            if not record.exists():
                (runs / order_id).mkdir(exist_ok=True)
                fs.write_json_atomic(
                    record,
                    {"version": 1, "order_id": order_id, "status": "error", "killed": "restart",
                     "detail": "agent-host restarted after the job was claimed; not relaunched",
                     "finished_at": time.time(), "result": None, "pid": 0},
                )

    def secure_network(self) -> None:
        """Install the egress filter; without it no job is taken (fail closed)."""
        error = firewall.install_egress_filter()
        if error:
            self.egress = f"unfiltered: {error}"
            if self.config.require_firewall:
                log.error("egress filter not installed, taking no jobs: %s", error)
            else:
                log.warning("egress filter not installed (allowed here): %s", error)
        else:
            self.egress = "filtered"

    def info(self) -> dict:
        # Root's own HOME: a directory only root can enter, not a shared /tmp.
        root_home = self.control / ".root-home"
        root_home.mkdir(mode=0o700, exist_ok=True)
        os.chmod(root_home, 0o700)

        def version(argv: list) -> str:
            try:
                done = subprocess.run(
                    argv, capture_output=True, text=True, timeout=30, check=False,
                    env={"PATH": self.config.path, "HOME": str(root_home)},
                )
            except (OSError, subprocess.TimeoutExpired):
                return ""
            return (done.stdout or done.stderr).strip().splitlines()[0] if (done.stdout or done.stderr) else ""

        return {
            "boot": self.boot,
            "claude": version([self.config.claude_bin, "--version"]),
            "git": version(["git", "--version"]),
            "gh": version(["gh", "--version"]),
            "slots": len(self.config.slots),
            "egress": self.egress,
            "prlimit": bool(shutil.which("prlimit", path=self.config.path)),
            "nproc_limit": self.config.nproc_limit,
            "secrets": {
                name: bool(read_secret(self.config, name))
                for name in (SECRET_OAUTH, SECRET_GH)
            },
            "started_at": time.time(),
        }

    # --- the loop ---

    def stop(self) -> None:
        self._stop.set()

    def serve(self) -> None:
        self.prepare()
        self.recover()
        self.secure_network()
        fs.write_json_atomic(self.control / "info.json", self.info())
        last_beat = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_beat >= self.config.heartbeat_sec:
                self.heartbeat()
                last_beat = now
            self.poll()
            if now >= self._next_cleanup:
                self._next_cleanup = now + self.config.cleanup_sec
                self.cleanup()
            self._stop.wait(self.config.poll_sec)

    def heartbeat(self) -> None:
        with self._lock:
            busy = sum(1 for held in self._slots if held)
        fs.write_json_atomic(
            self.control / "heartbeat",
            {"ts": time.time(), "boot": self.boot, "slots": len(self._slots), "busy": busy,
             "unhealthy": len(self._bad), "egress": self.egress},
            mode=0o600,
        )

    def _accepting(self) -> bool:
        return not (self.config.require_firewall and self.egress != "filtered")

    def poll(self) -> None:
        self._reap()
        jobs = self._dir("jobs")
        for path in sorted(jobs.glob("*.json"), key=_mtime):
            order_id = path.stem
            if path.name.startswith(".") or not ORDER_ID.match(order_id):
                continue
            if (self._dir("runs") / order_id).exists():
                # This order already has a record: it was launched. Never again.
                log.error("job %s has a run record already; discarding the job", order_id)
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            cancel = self._dir("cancel") / order_id
            if cancel.exists():
                self._cancel_unstarted(order_id, path, cancel)
                continue
            if not self._accepting():
                self._refuse(order_id, path, f"egress filter is not installed ({self.egress})")
                continue
            if len(self._bad) >= len(self._slots):
                self._refuse(order_id, path, "every slot is out of service (a process survived SIGKILL); restart agent-host")
                continue
            slot = self._take_slot(order_id)
            if slot is None:
                continue  # all busy; the job stays where it is
            claimed = self._dir("claimed") / path.name
            try:
                os.rename(path, claimed)
            except OSError:
                self._release(order_id)
                continue
            job = fs.read_json(claimed)
            if job is None:
                self._release(order_id)
                self._refuse(order_id, claimed, "job file is not valid JSON")
                continue
            run = Run(self.config, order_id, job, slot)
            with self._lock:
                self._runs[order_id] = run
            run.start()

    def _take_slot(self, order_id: str) -> Optional[int]:
        with self._lock:
            for index, held in enumerate(self._slots):
                if held is None and index not in self._bad and not self.reserved(index):
                    self._slots[index] = order_id
                    return index
        return None

    def reserved(self, index: int) -> bool:
        """Whether ``doctor`` holds this slot (``reserved/<n>``, created atomically by it)."""
        try:
            age = time.time() - (self._dir("reserved") / str(index + 1)).stat().st_mtime
        except OSError:
            return False
        return age < RESERVATION_TTL_SEC

    def _release(self, order_id: str) -> None:
        with self._lock:
            for index, held in enumerate(self._slots):
                if held == order_id:
                    self._slots[index] = None

    def _reap(self) -> None:
        with self._lock:
            finished = [oid for oid, run in self._runs.items() if run.done.is_set()]
        for order_id in finished:
            with self._lock:
                run = self._runs.pop(order_id, None)
            self._release(order_id)
            if run is not None and run.unhealthy:
                self._bad.add(run.slot)
                log.error("slot %s is out of service: a process of its user survived SIGKILL", run.slot + 1)

    def _record(self, order_id: str, status: str, detail: str) -> None:
        folder = self._dir("runs") / order_id
        folder.mkdir(exist_ok=True)
        if (folder / "state.json").exists():
            return
        fs.write_json_atomic(
            folder / "state.json",
            {"version": 1, "order_id": order_id, "status": status, "killed": "", "detail": detail,
             "finished_at": time.time(), "result": None, "pid": 0, "exit_code": None},
        )

    def _cancel_unstarted(self, order_id: str, job: Path, cancel: Path) -> None:
        self._record(order_id, "cancelled", "cancelled before it started")
        for path in (job, cancel):
            try:
                path.unlink()
            except OSError:
                pass

    def _refuse(self, order_id: str, job: Path, detail: str) -> None:
        self._record(order_id, "startup_error", detail)
        try:
            job.unlink()
        except OSError:
            pass

    # --- housekeeping ---

    def cleanup(self) -> None:
        """Remove old workspaces and homes, then old records."""
        cfg = self.config
        now = time.time()
        for folder in sorted(self._dir("runs").iterdir()):
            state = fs.read_json(folder / "state.json")
            if not state or state.get("status") not in TERMINAL:
                continue
            age = now - float(state.get("finished_at") or now)
            order_id = folder.name
            if age > cfg.retain_hours * 3600 and not state.get("workspace_removed"):
                with self._lock:
                    busy = order_id in self._runs
                if not busy and ORDER_ID.match(order_id) and state.get("uid"):
                    uid = int(state["uid"])
                    gid = next((g for u, g in cfg.slots if u == uid), None)
                    index = next((i for i, (u, _g) in enumerate(cfg.slots) if u == uid), None)
                    with self._lock:
                        slot_busy = index is not None and self._slots[index] is not None
                    # Cleanup hands the directory back to its slot user for a moment, so it
                    # only runs while that user has no run (the loop that starts runs is
                    # this one, so none starts meanwhile).
                    if gid is not None and not slot_busy and not (index is not None and self.reserved(index)) \
                            and cleanup_workspace(cfg, order_id, uid, gid):
                        state["workspace_removed"] = True
                        fs.write_json_atomic(folder / "state.json", state)
            if age > cfg.keep_runs_days * 86400:
                fs.remove_tree(folder)
                for sub in ("claimed",):
                    try:
                        (self._dir(sub) / f"{order_id}.json").unlink()
                    except OSError:
                        pass


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def run_forever(config: Optional[Config] = None) -> None:
    import signal

    runner = Runner(config or Config())
    signal.signal(signal.SIGTERM, lambda *_: runner.stop())
    try:
        runner.serve()
    except KeyboardInterrupt:
        pass
    finally:
        runner.stop()
