"""Windows process-tree helpers for the Supervisor (ctypes only, no extra deps).

``ProcessJob`` is a Job Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``.
``launch_spec`` starts each back-end suspended, assigns it to its own job, then
resumes it, so every process the back-end ever starts is in that job before it
can run. ``terminate()`` then stops the whole tree even when the back-end
itself has already exited, and closing the last handle (including the Engine
process dying) does the same.

``descendant_handles`` serves ``kill_pid_tree`` for processes an earlier
Engine started: it snapshots the tree and opens a handle to each member, so
the force pass after the grace period still reaches children whose parent has
exited, and a handle pins its pid so it cannot be reused meanwhile.

Every function here is a no-op returning ``None`` / ``[]`` / ``False`` off
Windows or when a Win32 call fails; callers fall back to ``taskkill``.
"""

from __future__ import annotations

import logging
import sys
from typing import Optional

log = logging.getLogger("samdesk.supervisor")

CREATE_SUSPENDED = 0x00000004

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x00000102
_INVALID_HANDLE_VALUE = -1

_api = None


def _win32():
    """Lazily bind the Win32 calls; ``None`` off Windows or on failure."""
    global _api
    if _api is not None or sys.platform != "win32":
        return _api or None
    try:
        import ctypes
        from ctypes import wintypes

        class BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_uint64)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimit),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class ProcessEntry(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")
        H = wintypes.HANDLE
        k32.CreateJobObjectW.restype = H
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.SetInformationJobObject.argtypes = [H, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [H, H]
        k32.TerminateJobObject.restype = wintypes.BOOL
        k32.TerminateJobObject.argtypes = [H, wintypes.UINT]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [H]
        k32.OpenProcess.restype = H
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.TerminateProcess.restype = wintypes.BOOL
        k32.TerminateProcess.argtypes = [H, wintypes.UINT]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.WaitForSingleObject.argtypes = [H, wintypes.DWORD]
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = [H] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.CreateToolhelp32Snapshot.restype = H
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32FirstW.argtypes = [H, ctypes.POINTER(ProcessEntry)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [H, ctypes.POINTER(ProcessEntry)]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        ntdll.NtResumeProcess.argtypes = [H]

        class Api:
            pass

        api = Api()
        api.ctypes = ctypes
        api.wintypes = wintypes
        api.k32 = k32
        api.ntdll = ntdll
        api.ExtendedLimit = ExtendedLimit
        api.ProcessEntry = ProcessEntry
        _api = api
    except Exception:
        log.warning("Win32 process helpers unavailable", exc_info=True)
        _api = False
    return _api or None


class ProcessJob:
    """One back-end's Job Object (kill-on-close). Not thread-safe; the
    registry's callers already serialize launch and stop."""

    def __init__(self, handle: int) -> None:
        self._handle: Optional[int] = handle

    @classmethod
    def create(cls) -> Optional["ProcessJob"]:
        api = _win32()
        if api is None:
            return None
        handle = api.k32.CreateJobObjectW(None, None)
        if not handle:
            return None
        info = api.ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = api.k32.SetInformationJobObject(
            handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            api.ctypes.byref(info),
            api.ctypes.sizeof(info),
        )
        if not ok:
            api.k32.CloseHandle(handle)
            return None
        return cls(handle)

    @property
    def closed(self) -> bool:
        return self._handle is None

    def assign(self, process_handle: int) -> bool:
        api = _win32()
        if api is None or self._handle is None:
            return False
        return bool(api.k32.AssignProcessToJobObject(self._handle, int(process_handle)))

    def terminate(self, exit_code: int = 1) -> bool:
        """Kill every process in the job (the back-end and all it started)."""
        api = _win32()
        if api is None or self._handle is None:
            return False
        return bool(api.k32.TerminateJobObject(self._handle, exit_code))

    def close(self) -> None:
        """Close the handle. Kill-on-close stops anything still in the job."""
        handle, self._handle = self._handle, None
        api = _win32()
        if api is not None and handle:
            api.k32.CloseHandle(handle)


def resume_process(process_handle: int) -> bool:
    """Resume a process started with ``CREATE_SUSPENDED``."""
    api = _win32()
    if api is None:
        return False
    return api.ntdll.NtResumeProcess(int(process_handle)) == 0


def _creation_time(api, handle) -> int:
    ft = [api.wintypes.FILETIME() for _ in range(4)]
    if not api.k32.GetProcessTimes(handle, *(api.ctypes.byref(f) for f in ft)):
        return 0
    return (ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime


def descendant_handles(pid: int) -> list[int]:
    """Open handles to ``pid`` and every live descendant (root first).

    A child counts only when it was created after its parent, so a stale
    parent pid that now names another process does not pull in strangers.
    The caller closes them with ``close_handles``.
    """
    api = _win32()
    if api is None or pid <= 0:
        return []
    snap = api.k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == api.wintypes.HANDLE(_INVALID_HANDLE_VALUE).value:
        return []
    children: dict[int, list[int]] = {}
    try:
        entry = api.ProcessEntry()
        entry.dwSize = api.ctypes.sizeof(entry)
        ok = api.k32.Process32FirstW(snap, api.ctypes.byref(entry))
        while ok:
            children.setdefault(int(entry.th32ParentProcessID), []).append(
                int(entry.th32ProcessID)
            )
            ok = api.k32.Process32NextW(snap, api.ctypes.byref(entry))
    finally:
        api.k32.CloseHandle(snap)

    access = _PROCESS_TERMINATE | _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION
    handles: list[int] = []
    root = api.k32.OpenProcess(access, False, pid)
    if not root:
        return []
    handles.append(root)
    queue = [(pid, _creation_time(api, root))]
    seen = {pid}
    while queue:
        parent, born = queue.pop(0)
        for child in children.get(parent, ()):
            if child in seen or child == 0:
                continue
            seen.add(child)
            handle = api.k32.OpenProcess(access, False, child)
            if not handle:
                continue
            child_born = _creation_time(api, handle)
            if born and child_born and child_born < born:
                api.k32.CloseHandle(handle)
                continue
            handles.append(handle)
            queue.append((child, child_born))
    return handles


def handle_running(handle: int) -> bool:
    api = _win32()
    if api is None:
        return False
    return api.k32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT


def terminate_handle(handle: int) -> None:
    api = _win32()
    if api is not None:
        api.k32.TerminateProcess(handle, 1)


def close_handles(handles: list[int]) -> None:
    api = _win32()
    if api is None:
        return
    for handle in handles:
        api.k32.CloseHandle(handle)
