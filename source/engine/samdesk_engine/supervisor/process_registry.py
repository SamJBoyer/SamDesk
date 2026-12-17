"""Launched-node process registry keyed by unique_id, with graceful→force shutdown.

Stops take the whole process tree, even when the back-end itself exits during
the grace period and leaves children behind:

* Windows: each back-end runs in its own kill-on-close Job Object
  (``winproc.ProcessJob``), assigned while the process is still suspended, so
  nothing it starts can escape. The force step is ``TerminateJobObject``.
  Closing the job (or the Engine process dying) stops whatever is left.
* POSIX: each back-end leads its own session and process group
  (``start_new_session``). SIGTERM and then SIGKILL go to the group.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, TextIO

from samdesk_contracts import BeSpec
from samdesk_contracts.log_session import attach_log_session, session_log_path
from samdesk_contracts.node_runtime import ENV_LOG_PATH, ENV_NODE, ENV_UNIQUE_ID
from samdesk_contracts.parameters import ENV_PARAMETERS
from samdesk_contracts.secrets import declared_secret_names, scoped_env

from samdesk_engine.supervisor import winproc


def instance_log_path(node_endpoint: str, unique_id: str = "") -> Path:
    """Absolute path for a managed BE's session transcript (one file per node)."""
    attach_log_session()
    return session_log_path(node_endpoint)


@dataclass
class ManagedProcess:
    unique_id: str
    node_endpoint: str
    parameters: str
    command: list[str]
    cwd: str
    process: subprocess.Popen
    log_path: str = ""
    log_handle: Optional[TextIO] = field(default=None, repr=False)
    launched_at: float = field(default_factory=time.time)
    # Windows: the back-end's kill-on-close Job Object (``winproc.ProcessJob``).
    job: Optional[object] = field(default=None, repr=False)
    # POSIX: the back-end's own process group (its pid); 0 when it has none.
    pgid: int = 0

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    @property
    def pid(self) -> int:
        return self.process.pid

    def close_job(self) -> None:
        """Close the Job Object. Kill-on-close stops anything still in it."""
        job, self.job = self.job, None
        if job is not None:
            try:
                job.close()
            except Exception:
                pass

    def release_tree(self) -> None:
        """The back-end exited on its own: stop anything it left running
        (Windows: close the job; POSIX: SIGTERM the group)."""
        self.close_job()
        if self.pgid > 0 and sys.platform != "win32":
            import signal

            _signal_group(self.pgid, signal.SIGTERM)

    def close_log(self) -> None:
        fh = self.log_handle
        self.log_handle = None
        if fh is None:
            return
        try:
            fh.flush()
        except Exception:
            pass
        try:
            fh.close()
        except Exception:
            pass

    def append_log_note(self, text: str) -> None:
        """Best-effort note into the instance log (e.g. supervisor stop)."""
        line = text if text.endswith("\n") else text + "\n"
        fh = self.log_handle
        if fh is not None:
            try:
                fh.write(line)
                fh.flush()
                return
            except Exception:
                pass
        if not self.log_path:
            return
        try:
            with open(self.log_path, "a", encoding="utf-8", errors="replace") as opened:
                opened.write(line)
        except Exception:
            pass


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_exit_banner(entry: "ManagedProcess") -> None:
    code = entry.process.poll()
    entry.append_log_note(
        f"--- exit unique_id={entry.unique_id} exit_code={code} at {_utc_now_iso()} ---"
    )


def _taskkill(pid: int, force: bool) -> None:
    args = ["taskkill", "/T", "/PID", str(pid)]
    if force:
        args.insert(1, "/F")
    try:
        subprocess.run(args, capture_output=True, text=True, check=False, timeout=15)
    except Exception:
        pass


def _signal_group(pgid: int, sig: int) -> bool:
    """POSIX: signal a process group. False when it no longer exists."""
    try:
        os.killpg(pgid, sig)
        return True
    except OSError:
        return False


def _group_alive(pgid: int) -> bool:
    return pgid > 0 and _signal_group(pgid, 0)


def kill_pid_tree(pid: int, *, grace_seconds: float = 2.0) -> None:
    """Stop a process this Supervisor did not start (an earlier Engine's child).

    Windows: snapshot the tree and hold a handle to each member, then
    ``taskkill /T``; after ``grace_seconds`` every member still running is
    terminated, including children whose parent already exited. A held handle
    pins its pid, so the force pass cannot hit a stranger.
    POSIX: SIGTERM, then SIGKILL after ``grace_seconds``, to the process group
    when ``pid`` leads one (every back-end does), else to ``pid`` alone.
    The caller proves the pid is that node first.
    """
    from samdesk_contracts.node_runtime import pid_is_alive

    if pid <= 0:
        return
    if sys.platform == "win32":
        handles = winproc.descendant_handles(pid)
        try:
            _taskkill(pid, force=False)
            deadline = time.time() + grace_seconds
            while time.time() < deadline:
                if handles:
                    if not any(winproc.handle_running(h) for h in handles):
                        break
                elif not pid_is_alive(pid):
                    break
                time.sleep(0.05)
            if handles:
                for handle in handles:
                    if winproc.handle_running(handle):
                        winproc.terminate_handle(handle)
            elif pid_is_alive(pid):
                _taskkill(pid, force=True)
        finally:
            winproc.close_handles(handles)
        return
    import signal

    try:
        group = os.getpgid(pid) == pid
    except OSError:
        return
    if group:
        _signal_group(pid, signal.SIGTERM)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return

    def alive() -> bool:
        return _group_alive(pid) if group else pid_is_alive(pid)

    deadline = time.time() + grace_seconds
    while time.time() < deadline and alive():
        time.sleep(0.05)
    if alive():
        if group:
            _signal_group(pid, signal.SIGKILL)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


class ProcessRegistry:
    def __init__(self) -> None:
        self._nodes: dict[str, ManagedProcess] = {}

    def store(self, entry: ManagedProcess) -> None:
        self._nodes[entry.unique_id] = entry

    def get(self, unique_id: str) -> Optional[ManagedProcess]:
        return self._nodes.get(unique_id)

    def pop(self, unique_id: str) -> Optional[ManagedProcess]:
        return self._nodes.pop(unique_id, None)

    def alive_nodes(self) -> list[ManagedProcess]:
        return [n for n in self._nodes.values() if n.alive]

    def all_ids(self) -> list[str]:
        return list(self._nodes.keys())

    def items(self) -> list[ManagedProcess]:
        return list(self._nodes.values())

    def stop(self, unique_id: str, grace_seconds: float | None = None) -> bool:
        """Stop one managed node by unique_id. Returns True if an entry existed."""
        entry = self._nodes.pop(unique_id, None)
        if entry is None:
            return False
        if grace_seconds is None:
            grace_seconds = 1.0 if sys.platform == "win32" else 3.0
        self._shutdown_one(entry, grace_seconds=grace_seconds)
        return True

    def kill_all(self, grace_seconds: float | None = None) -> None:
        if grace_seconds is None:
            grace_seconds = 1.0 if sys.platform == "win32" else 3.0
        for entry in list(self._nodes.values()):
            self._shutdown_one(entry, grace_seconds=grace_seconds)
        self._nodes.clear()

    @staticmethod
    def _shutdown_one(entry: ManagedProcess, grace_seconds: float) -> None:
        proc = entry.process
        pid = proc.pid
        entry.append_log_note("[supervisor] stop requested")

        if sys.platform == "win32":
            job = entry.job
            if proc.poll() is None:
                _taskkill(pid, force=False)
                deadline = time.time() + grace_seconds
                while time.time() < deadline:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
            if job is not None:
                # The whole tree, even when the back-end itself already
                # exited and left children behind.
                try:
                    job.terminate()
                except Exception:
                    pass
            elif proc.poll() is None:
                # No job: an exited child's pid may already belong to another
                # process, so force only while it is still ours.
                _taskkill(pid, force=True)
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            entry.close_job()
            _write_exit_banner(entry)
            entry.close_log()
            return

        import signal

        pgid = entry.pgid

        def tree_alive() -> bool:
            return proc.poll() is None or (pgid > 0 and _group_alive(pgid))

        if tree_alive():
            if not (pgid > 0 and _signal_group(pgid, signal.SIGTERM)):
                try:
                    proc.terminate()
                except Exception:
                    pass
            deadline = time.time() + grace_seconds
            while time.time() < deadline and tree_alive():
                time.sleep(0.1)
            if tree_alive():
                if not (pgid > 0 and _signal_group(pgid, signal.SIGKILL)):
                    try:
                        proc.kill()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
        _write_exit_banner(entry)
        entry.close_log()


def stop_process_tree(entry: ManagedProcess, grace_seconds: float | None = None) -> None:
    """Graceful, then forced, stop of ``entry``'s whole process tree (Job
    Object on Windows, process group on POSIX), with the exit banner. For a
    process kept outside a :class:`ProcessRegistry` (graph runners)."""
    if grace_seconds is None:
        grace_seconds = 1.0 if sys.platform == "win32" else 3.0
    ProcessRegistry._shutdown_one(entry, grace_seconds=grace_seconds)


def launch_spec(
    spec: BeSpec,
    *,
    unique_id: str,
    parameters: str = "",
) -> ManagedProcess:
    """Launch a BeSpec argv as a managed subprocess with file-backed logs."""
    log_path = instance_log_path(spec.name, unique_id)

    from samdesk_contracts.discovery import apply_import_path

    apply_import_path()
    env = scoped_env(os.environ, spec.secrets, catalog=declared_secret_names())
    env[ENV_UNIQUE_ID] = unique_id
    env[ENV_NODE] = spec.name
    env[ENV_LOG_PATH] = str(log_path)
    # The graph values the FE asked this BE to start with; read them back with
    # samdesk_contracts.parameters_from_env().
    env[ENV_PARAMETERS] = parameters or ""
    return launch_process(
        list(spec.argv),
        name=spec.name,
        unique_id=unique_id,
        env=env,
        log_path=log_path,
        cwd=spec.cwd or None,
        parameters=parameters,
    )


def launch_process(
    command: list[str],
    *,
    name: str,
    unique_id: str,
    env: dict[str, str],
    log_path: Path,
    cwd: Optional[str] = None,
    parameters: str = "",
) -> ManagedProcess:
    """Start ``command`` as a managed child: its own Job Object (Windows) or
    process group (POSIX), stdout and stderr appended to ``log_path``.

    Shared by back-ends (``launch_spec``) and graph runners (``runners.py``),
    so both get the same tree kill and log banners.
    """
    command = list(command)
    creationflags = 0
    job = None
    posix = sys.platform != "win32"
    if not posix:
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        job = winproc.ProcessJob.create()
        if job is not None:
            # Suspended until it is in the job, so nothing it starts escapes.
            creationflags |= winproc.CREATE_SUSPENDED

    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle: TextIO = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)

    popen_kwargs: dict = {}
    if posix:
        # Own session and process group, so a stop reaches its children.
        popen_kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            creationflags=creationflags,
            **popen_kwargs,
        )
    except Exception:
        if job is not None:
            job.close()
        try:
            log_handle.close()
        except Exception:
            pass
        raise

    if job is not None:
        job = _enter_job(proc, job, log_handle)

    try:
        log_handle.write(
            f"--- launch unique_id={unique_id} pid={proc.pid} at {_utc_now_iso()} ---\n"
        )
        log_handle.flush()
    except Exception:
        pass

    return ManagedProcess(
        unique_id=unique_id,
        node_endpoint=name,
        parameters=parameters,
        command=command,
        cwd=cwd or "",
        process=proc,
        log_path=str(log_path),
        log_handle=log_handle,
        job=job,
        pgid=proc.pid if posix else 0,
    )


def _enter_job(proc, job, log_handle):
    """Windows: put the suspended child in its job, then resume it.

    Returns the job, or ``None`` when it could not be assigned (the stop then
    falls back to ``taskkill``). A child that cannot be resumed is killed and
    the launch fails.
    """
    handle = getattr(proc, "_handle", None)
    if handle is None:
        # Not a real Popen (tests): nothing to assign or resume.
        job.close()
        return None
    try:
        assigned = job.assign(handle)
    except Exception:
        assigned = False
    if not assigned:
        job.close()
        job = None
        try:
            log_handle.write(
                "[supervisor] could not assign a Job Object; stop falls back to taskkill /T\n"
            )
        except Exception:
            pass
    if not winproc.resume_process(handle):
        try:
            proc.kill()
        except Exception:
            pass
        if job is not None:
            job.close()
        try:
            log_handle.close()
        except Exception:
            pass
        raise OSError(f"could not resume suspended back-end pid={proc.pid}")
    return job
