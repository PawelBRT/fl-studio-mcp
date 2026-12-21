"""Start FL Studio's own executable with a project file (no desktop input, no shell).

``find_fl_executable`` reuses the vendored ``saved_project.resolve_fl_studio_path`` (imported lazily, like
``providers/render.py``) so the executable is located exactly as the renderer does it. ``launch`` starts the
process detached and returns at once; it never waits for it. Both are injectable seams of
``fl_studio.tools.fl_open_project``.
"""
from __future__ import annotations

import os
import subprocess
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
    process = subprocess.Popen(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, shell=False, creationflags=flags, close_fds=True)
    return process.pid
