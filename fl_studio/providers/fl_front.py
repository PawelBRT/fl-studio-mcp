"""Bring FL's main window to the front for one operation and give the old window back. Off by default.

FL obeys its own copy, paste and delete only while its window is in front. The owner's switch is ``state/fl-front/policy.json``
(``scripts/fl_front_switch.py on``). No key, no click, no message: only SetForegroundWindow, which Windows itself may refuse; then nothing
is done. Not tried while the user is working (keys or mouse in the last seconds) or while the screen is locked.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

from .. import fl_window

QUIET_S, WAIT_S = 3.0, 10.0             # the user has to be still this long; how long to wait for that
SW_MINIMIZE, SW_RESTORE = 6, 9


def policy_path(state_dir: Path) -> Path:
    return Path(state_dir) / "fl-front" / "policy.json"


def switched_on(state_dir: Path) -> bool:
    try:
        data = json.loads(policy_path(state_dir).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("allow_front") is True


def set_switch(state_dir: Path, enabled: bool) -> Path:
    path = policy_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"allow_front": bool(enabled), "changed": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
    os.replace(temp, path)
    return path


class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class Windows:
    """The few window calls that are needed; tests give a model instead."""

    def __init__(self):
        self.u = u = ctypes.WinDLL("user32")
        self.k = ctypes.WinDLL("kernel32")
        self.k.GetTickCount.restype = wintypes.DWORD
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        for name in ("SetForegroundWindow", "IsIconic", "IsWindow", "IsWindowVisible"):
            getattr(u, name).argtypes = [wintypes.HWND]

    def front(self) -> int:
        return self.u.GetForegroundWindow() or 0

    def quiet(self) -> float:
        last = _LastInput(ctypes.sizeof(_LastInput), 0)
        if not self.u.GetLastInputInfo(ctypes.byref(last)):
            return 0.0
        return ((self.k.GetTickCount() - last.dwTime) & 0xFFFFFFFF) / 1000

    def main_window(self) -> int:
        """FL's main window, 0 unless there is exactly one FL with exactly one such window."""
        pids, found = fl_window.fl_process_ids(), []
        if len(pids) != 1:
            return 0

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def each(handle, _extra):
            owner, text = wintypes.DWORD(), ctypes.create_unicode_buffer(512)
            self.u.GetWindowThreadProcessId(handle, ctypes.byref(owner))
            if owner.value == pids[0] and self.u.IsWindowVisible(handle):
                self.u.GetWindowTextW(handle, text, 512)
                if fl_window.TITLE_SEPARATOR.casefold() in text.value.casefold():
                    found.append(handle)
            return True

        self.u.EnumWindows(each, 0)
        return found[0] if len(found) == 1 else 0

    def minimized(self, handle: int) -> bool:
        return bool(self.u.IsIconic(handle))

    def exists(self, handle: int) -> bool:
        return bool(self.u.IsWindow(handle))

    def show(self, handle: int, how: int) -> None:
        self.u.ShowWindow(handle, how)

    def raise_window(self, handle: int) -> bool:
        return bool(self.u.SetForegroundWindow(handle))


class Front:
    """``take()`` -> None or the reason why FL is not in front; ``give_back()`` -> None (nothing was changed), True or False."""

    def __init__(self, state_dir: Path, windows: Any = None, in_front: Callable[[], bool] = fl_window.in_front,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.state_dir, self.windows, self.in_front, self.clock, self.sleep = state_dir, windows, in_front, clock, sleep
        self.before: tuple[int, int, bool] | None = None

    def _until(self, test: Callable[[], bool], seconds: float) -> bool:
        end = self.clock() + seconds
        while not test():
            if self.clock() > end:
                return False
            self.sleep(0.05)
        return True

    def take(self) -> str | None:
        if self.in_front():
            return None
        if not switched_on(self.state_dir):
            return "the owner has not allowed the server to bring FL to the front (python scripts/fl_front_switch.py on)"
        if self.windows is None:
            if sys.platform != "win32":
                return "only on Windows"
            self.windows = Windows()
        w = self.windows
        old, fl = w.front(), w.main_window()
        if not old:
            return "the screen seems to be locked"
        if not fl:
            return "FL's main window was not found"
        if not self._until(lambda: w.quiet() >= QUIET_S, WAIT_S):
            return "the user is working at the computer"
        if w.main_window() != fl:               # FL may have closed or started again during the wait
            return "FL's main window changed meanwhile"
        old, small = w.front(), w.minimized(fl)
        if not old:
            return "the screen seems to be locked"
        self.before = (old, fl, small)
        if small:
            w.show(fl, SW_RESTORE)
        w.raise_window(fl)
        if self._until(self.in_front, 1.0):
            return None
        self.give_back()
        return "Windows did not let the server bring FL to the front"

    def give_back(self) -> bool | None:
        if self.before is None:
            return None
        (old, fl, small), self.before = self.before, None
        w = self.windows
        moved = self.in_front()                 # else the user has already gone to another window: leave it
        if small and w.main_window() == fl:
            w.show(fl, SW_MINIMIZE)
        if not moved or not w.exists(old):
            return True if not moved else False
        w.raise_window(old)
        return self._until(lambda: not self.in_front(), 1.0)
