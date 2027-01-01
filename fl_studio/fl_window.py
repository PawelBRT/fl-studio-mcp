"""Read-only proof of WHICH project file the running FL Studio shows: its process list and window titles.

FL's scripting API exposes no project path, and ``general.getProjectTitle`` is the Project Info title (empty for
saved projects too). The only place the file name of the open project is visible is the title of FL's main window,
observed live on FL 26.1.7: ``"<file name>.flp - FL Studio 2026"``. An untitled, never-saved project shows no file
name there, so a title that names a ``.flp`` file also proves the project is not untitled.

Everything here only queries Windows (process snapshot, window enumeration, window text). No focus change, no
keyboard or mouse input, no message is sent to any window.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Callable

FL_EXECUTABLE = "fl64.exe"
TITLE_SEPARATOR = " - FL Studio"


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


def fl_process_ids() -> list[int]:
    """Process ids of every running FL64.exe (toolhelp snapshot; read-only)."""
    if sys.platform != "win32":
        return []
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot failed")
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        found = []
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.szExeFile.lower() == FL_EXECUTABLE:
                found.append(int(entry.th32ProcessID))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return found
    finally:
        kernel32.CloseHandle(snapshot)


def window_titles(pid: int, dialogs_only: bool = False) -> list[str]:
    """Titles of the visible top-level windows of one process (read-only; no focus, no input)."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    titles: list[str] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(handle, _extra):
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(ctypes.c_void_p(handle), ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(ctypes.c_void_p(handle)):
            buffer = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(ctypes.c_void_p(handle), buffer, 512)
            kind = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(ctypes.c_void_p(handle), kind, 64)
            if buffer.value and (not dialogs_only or kind.value == "#32770"):
                titles.append(buffer.value)
        return True

    user32.EnumWindows(each, None)
    return titles


def title_names_file(title: str, file_name: str) -> bool:
    """True only for ``"<file name> - FL Studio..."``: the whole file name (with .flp) at the start of the title."""
    name = file_name.casefold()
    return bool(name) and name.endswith(".flp") and title.casefold().startswith(name + TITLE_SEPARATOR.casefold())


def shows_file(file_name: str, *, process_ids: Callable[[], list[int]] | None = None,
               titles_of: Callable[[int], list[str]] | None = None) -> dict:
    """Does the ONE running FL show this file name in a window title? ``{"ok", "rows", "pid"}``.

    Rows: ``one_fl_process`` (exactly one FL64.exe: with two instances the bridge session cannot be tied to a
    window) and ``window_title_names_file``. Any error or anything unclear is a failure: no proof means refuse.
    The titles themselves are never returned (a project name may be private)."""
    rows = {"one_fl_process": False, "window_title_names_file": False}
    pid = None
    try:
        pids = (process_ids or fl_process_ids)()
        rows["one_fl_process"] = len(pids) == 1
        if rows["one_fl_process"]:
            pid = pids[0]
            rows["window_title_names_file"] = any(
                title_names_file(title, file_name) for title in (titles_of or window_titles)(pid))
    except Exception as exc:  # noqa: BLE001 - a failed query is simply "no proof"
        return {"ok": False, "rows": rows, "pid": pid, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": all(rows.values()), "rows": rows, "pid": pid}


def in_front() -> bool:
    """Is a window of the ONE running FL the one the user works in? False when the screen is locked or it cannot be told."""
    try:
        pids, owner, user32 = fl_process_ids(), wintypes.DWORD(), ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(owner))
        return len(pids) == 1 and owner.value == pids[0]
    except Exception:  # noqa: BLE001 - a failed query is simply "cannot tell"
        return False


def open_file() -> dict:
    """``{"file": name.flp or None, "dialog": bool}`` for the ONE running FL; file None when it cannot be told.
    ``dialog``: a Windows dialog (Save As, Open) is on the screen, so FL waits for the user."""
    try:
        pids = fl_process_ids()
        if len(pids) != 1:
            return {"file": None, "dialog": False}
        names = [title[:title.casefold().index(".flp" + TITLE_SEPARATOR.casefold()) + 4] for title in window_titles(pids[0])
                 if ".flp" + TITLE_SEPARATOR.casefold() in title.casefold()]
        return {"file": names[0] if len(names) == 1 else None, "dialog": bool(window_titles(pids[0], dialogs_only=True))}
    except Exception:  # noqa: BLE001 - a failed query is simply "cannot tell"
        return {"file": None, "dialog": False}
