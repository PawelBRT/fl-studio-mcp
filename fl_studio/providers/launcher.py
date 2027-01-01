"""Start FL Studio's own executable with a project file (no desktop input, no shell).

``find_fl_executable`` reuses the vendored ``saved_project.resolve_fl_studio_path`` (imported lazily, like
``providers/render.py``) so the executable is located exactly as the renderer does it. ``launch`` starts the
process detached and returns at once; it never waits for it. Both are injectable seams of
``fl_studio.tools.fl_open_project``.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

from . import render


def find_fl_executable(configured: str | None = None) -> Path | None:
    """The FL Studio executable, or None when it cannot be found (or the render module is not importable)."""
    spr = render._load_spr()
    if spr is None:
        return None
    try:
        _kind, path = spr.resolve_fl_studio_path(configured)
    except Exception:  # noqa: BLE001 - not found / unsupported platform
        return None
    return Path(path)


def launch(argv: Sequence[str]) -> int:
    """Start ``argv`` (list, no shell) detached from this process; return the new process id."""
    if os.environ.get("FL_BRIDGE_SANDBOXED") == "1":
        raise OSError("FL launch is disabled in the offline test environment")
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))

    def start(creationflags: int) -> int:
        return subprocess.Popen(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, shell=False, creationflags=creationflags, close_fds=True).pid

    try:    # where the client's job object permits it, FL does not belong to the job and outlives the client
        return start(flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
    except PermissionError:    # the job does not permit it: nothing was started, see closes_with_client
        return start(flags)


_KILL_ON_JOB_CLOSE, _BREAKAWAY_OK, _SILENT_BREAKAWAY_OK = 0x2000, 0x800, 0x1000
_PROBE = ("import ctypes; from ctypes import wintypes; b = (ctypes.c_byte * 144)(); "
          "ctypes.windll.kernel32.QueryInformationJobObject(None, 9, b, 144, None); print(wintypes.DWORD.from_buffer(b, 16).value)")


def _childs_job_limits() -> int:
    """LimitFlags of the job object a program started from here lands in, 0 without one. Only a process inside can read them,
    and this one may sit in an inner job (the venv's python.exe makes one), so a short-lived child looks."""
    python = getattr(sys, "_base_executable", None) or sys.executable
    done = subprocess.run([python, "-I", "-c", _PROBE], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return int(done.stdout)


def closes_with_client() -> bool:
    """True when a program started from here ends together with the MCP client: some clients (the Python MCP SDK on Windows)
    put the server into a job object that ends every process in it, and do not let any leave it. Windows shows a process only its
    innermost job; further jobs around that one are not seen."""
    if os.name != "nt" or os.environ.get("FL_BRIDGE_SANDBOXED") == "1":
        return False
    try:
        limits = _childs_job_limits()
    except (OSError, ValueError, subprocess.SubprocessError):    # unknown counts as yes: unsaved work is at stake
        return True
    return bool(limits & _KILL_ON_JOB_CLOSE) and not limits & (_BREAKAWAY_OK | _SILENT_BREAKAWAY_OK)
