"""Close the empty window ``Slot n`` that FL opens beside a new instrument (seen in FL 26.2.3; FL's script API cannot close it).

One message, WM_CLOSE, to that one window, like a click on its cross. It has to be a plug-in window of the running FL, without anything in
it, that was not there before the instrument was added. No key, no mouse, no focus change; no other window gets the message.
"""
from __future__ import annotations

import ctypes
import re
import sys
import time
from ctypes import wintypes
from typing import Callable

WINDOW_CLASS = "TPluginForm"
TITLE = re.compile(r"Slot (\d{1,2})\W* \((.*)\)\W*", re.S)
TITLE_BAR = {"TNewCaption", "TVectorSheet", "TWinControlProxy"}      # an empty one shows no more; a plug-in adds a panel of its own
WM_CLOSE = 0x0010
WAIT_S = 1.5


class Windows:
    """The calls to Windows; the tests give a fake."""

    def __init__(self):
        self._u = ctypes.WinDLL("user32", use_last_error=True)
        self._proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self._u.EnumWindows.argtypes = [self._proc, wintypes.LPARAM]
        self._u.EnumChildWindows.argtypes = [wintypes.HWND, self._proc, wintypes.LPARAM]
        self._u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self._u.IsWindowVisible.argtypes = [wintypes.HWND]
        for name in ("GetWindowTextW", "GetClassNameW"):
            getattr(self._u, name).argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self._u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    def _text(self, name: str, hwnd: int) -> str:
        buffer = ctypes.create_unicode_buffer(512)
        getattr(self._u, name)(hwnd, buffer, 512)
        return buffer.value

    def _children(self, hwnd: int) -> list[int]:
        found: list[int] = []
        self._u.EnumChildWindows(hwnd, self._proc(lambda child, _x: found.append(child) or True), 0)
        return found

    def all(self, pid: int) -> set[int]:
        """Every plug-in window of FL, hidden ones too."""
        top: list[int] = []

        def each(hwnd, _x):
            owner = wintypes.DWORD()
            self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid:
                top.append(hwnd)
            return True
        self._u.EnumWindows(self._proc(each), 0)
        rows = {hwnd for one in top for hwnd in (one, *self._children(one))}      # inside FL's main window, or detached
        return {hwnd for hwnd in rows if self._text("GetClassNameW", hwnd) == WINDOW_CLASS}

    def empty(self, pid: int) -> dict[int, str]:
        """{window: title} of the visible ones that hold nothing."""
        return {hwnd: self._text("GetWindowTextW", hwnd) for hwnd in self.all(pid)
                if self._u.IsWindowVisible(hwnd)
                and {self._text("GetClassNameW", child) for child in self._children(hwnd) if self._u.IsWindowVisible(child)} <= TITLE_BAR}

    def close(self, hwnd: int) -> None:
        self._u.PostMessageW(hwnd, WM_CLOSE, 0, 0)


def available() -> bool:
    return sys.platform == "win32"


def before(windows: Windows, pid: int) -> set[int]:
    return windows.all(pid)


def close_new(windows: Windows, pid: int, known: set[int], track_names: set[str], used_slots: set[int], sleep: Callable[[float], None] = time.sleep,
              clock: Callable[[], float] = time.monotonic) -> bool | None:
    """True: closed and seen gone. False: still there. None: FL opened no such window. ``used_slots`` count from 0, the titles from 1.
    ``track_names``: before and after, for FL gives a track that still has its first name the name of the instrument."""
    def fits(hwnd: int, title: str) -> bool:
        found = TITLE.fullmatch(title)
        return hwnd not in known and bool(found) and found[2] in track_names and int(found[1]) - 1 not in used_slots
    end, sent = clock() + WAIT_S, None
    while True:
        rows = windows.empty(pid)
        if sent is None:
            fit = [hwnd for hwnd, title in rows.items() if fits(hwnd, title)]
            if len(fit) == 1:
                sent = fit[0]
                windows.close(sent)
            elif fit:
                return False
        elif sent not in rows:
            return True
        if clock() >= end:
            return None if sent is None else False
        sleep(0.1)
