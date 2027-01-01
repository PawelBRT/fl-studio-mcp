"""A picture of a window of FL Studio, for a model that can look: which knobs a plug-in shows, what a message says.

Only windows of the ONE running FL64.exe are read. Windows is asked to paint the window into memory (``PrintWindow``): no focus change,
no click, no key, nothing in FL changes, and other programs in front of FL do not appear in the picture.
"""
from __future__ import annotations

import ctypes
import struct
import sys
import zlib
from ctypes import wintypes
from typing import Any

import numpy as np

from . import fl_window, redact

MAX_SIDE = 1568
RENDER_FULL_CONTENT = 2


class WindowError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


class _BitmapHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def _api() -> tuple[Any, Any]:
    user, gdi = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32", use_last_error=True)
    handle = ctypes.c_void_p
    for library, name, result, arguments in (
            (user, "GetWindowThreadProcessId", wintypes.DWORD, [handle, ctypes.POINTER(wintypes.DWORD)]), (user, "IsWindowVisible", wintypes.BOOL, [handle]),
            (user, "GetClassNameW", ctypes.c_int, [handle, wintypes.LPWSTR, ctypes.c_int]),
            (user, "IsIconic", wintypes.BOOL, [handle]), (user, "GetWindowTextW", ctypes.c_int, [handle, wintypes.LPWSTR, ctypes.c_int]),
            (user, "GetWindowRect", wintypes.BOOL, [handle, ctypes.POINTER(wintypes.RECT)]), (user, "GetDC", handle, [handle]),
            (user, "ReleaseDC", ctypes.c_int, [handle, handle]), (user, "PrintWindow", wintypes.BOOL, [handle, handle, wintypes.UINT]),
            (user, "SetThreadDpiAwarenessContext", handle, [handle]),
            (gdi, "CreateCompatibleDC", handle, [handle]), (gdi, "DeleteDC", wintypes.BOOL, [handle]), (gdi, "SelectObject", handle, [handle, handle]),
            (gdi, "DeleteObject", wintypes.BOOL, [handle]),
            (gdi, "CreateDIBSection", handle, [handle, ctypes.POINTER(_BitmapHeader), wintypes.UINT, ctypes.POINTER(handle), handle, wintypes.DWORD])):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return user, gdi


def _windows(user: Any, pid: int) -> list[dict[str, Any]]:
    """Visible windows with a title: those of the desktop, and the ones inside FL's main window (plug-ins, Mixer, Playlist)."""
    rows: list[dict[str, Any]] = []
    inside = False

    @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)
    def each(handle, _extra):
        owner, rect, text = wintypes.DWORD(), wintypes.RECT(), ctypes.create_unicode_buffer(512)
        user.GetWindowThreadProcessId(handle, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(handle) and user.GetWindowRect(handle, ctypes.byref(rect)):
            user.GetWindowTextW(handle, text, 512)
            if inside:
                kind = ctypes.create_unicode_buffer(64)
                user.GetClassNameW(handle, kind, 64)
                if not kind.value.endswith("Form") or kind.value == "TSynthEditorForm":      # captions, buttons, the inner part of a plug-in
                    return True
            title = "".join(c for c in text.value if c.isprintable() and not 0xE000 <= ord(c) < 0xF900).strip(" -")
            if title:
                rows.append({"handle": handle, "title": title, "width": rect.right - rect.left, "height": rect.bottom - rect.top,
                             "minimised": bool(user.IsIconic(handle))})
        return True

    user.EnumWindows(each, None)
    inside = True
    for row in list(rows):
        if fl_window.TITLE_SEPARATOR.casefold() in row["title"].casefold():
            user.EnumChildWindows(ctypes.c_void_p(row["handle"]), each, None)
    return rows


def _paint(user: Any, gdi: Any, row: dict[str, Any]) -> np.ndarray:
    width, height = row["width"], row["height"]
    if not (0 < width <= 16384 and 0 < height <= 16384):
        raise WindowError("WINDOW_EMPTY", "the window has no size")
    screen = user.GetDC(None)
    memory = gdi.CreateCompatibleDC(screen)
    head = _BitmapHeader(biSize=ctypes.sizeof(_BitmapHeader), biWidth=width, biHeight=-height, biPlanes=1, biBitCount=32)
    bits = ctypes.c_void_p()
    bitmap = gdi.CreateDIBSection(memory, ctypes.byref(head), 0, ctypes.byref(bits), None, 0)
    try:
        if not bitmap or not bits.value:
            raise WindowError("WINDOW_UNREADABLE", "Windows gave no memory for the picture")
        before = gdi.SelectObject(memory, bitmap)
        painted = user.PrintWindow(row["handle"], memory, RENDER_FULL_CONTENT)
        pixels = np.ctypeslib.as_array((ctypes.c_uint8 * (width * height * 4)).from_address(bits.value)).reshape(height, width, 4)[:, :, 2::-1].copy()
        gdi.SelectObject(memory, before)
    finally:
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(None, screen)
    if not painted or not pixels.any():
        raise WindowError("WINDOW_UNREADABLE", "the window did not paint itself (a locked screen, or a plug-in that draws in its own way)")
    return pixels


def shrink(pixels: np.ndarray, side: int) -> np.ndarray:
    """At most ``side`` pixels on the longer side; every new pixel is the mean of the old ones it covers."""
    height, width = pixels.shape[:2]
    scale = max(height, width) / side
    if scale <= 1:
        return pixels
    out = pixels.astype(np.float64)
    for axis, size in ((0, height), (1, width)):
        count = max(1, int(size / scale))
        edges = np.linspace(0, size, count + 1)
        total = np.concatenate([np.zeros_like(out.take([0], axis)), np.cumsum(out, axis)], axis)
        low = np.floor(edges).astype(int)
        part = (edges - low).reshape([-1 if n == axis else 1 for n in range(3)])
        at = total.take(low, axis) * (1 - part) + total.take(np.minimum(low + 1, size), axis) * part
        out = np.diff(at, axis=axis) / (size / count)
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def png(pixels: np.ndarray) -> bytes:
    height, width = pixels.shape[:2]
    rows = np.concatenate([np.zeros((height, 1), np.uint8), pixels.reshape(height, width * 3)], 1).tobytes()

    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows, 6)) + part(b"IEND", b"")


def choose(rows: list[dict[str, Any]], title: str | None) -> dict[str, Any]:
    """The one window whose title contains ``title``; without it FL's main window."""
    if title is None:
        titled = [row for row in rows if fl_window.TITLE_SEPARATOR.casefold() in row["title"].casefold()] or [
            row for row in rows if row["title"].casefold().startswith("fl studio")]      # the second: a project never saved
        rows = sorted(titled, key=lambda row: -row["width"] * row["height"])[:1]
    wanted = (title or "FL Studio").casefold()
    found = [row for row in rows if wanted in row["title"].casefold()]
    exact = [row for row in found if wanted in (row["title"].casefold(), row["title"].casefold().split(" (")[0])]      # "Bass" is "Bass (Bass Chain)"
    found = exact or found
    if len(found) != 1:
        raise WindowError("WINDOW_NOT_FOUND" if not found else "WINDOW_AMBIGUOUS", ("no window of FL has" if not found else "several windows of FL have")
                          + " this in the title; see windows. A plug-in window is opened with channel.show_editor")
    if found[0]["minimised"]:
        raise WindowError("WINDOW_MINIMISED", "the window is minimised, so it has no picture; the user restores it")
    return found[0]


def take(title: str | None = None, max_side: int = MAX_SIDE) -> tuple[dict[str, Any], bytes | None]:
    """({ok, title, width, height, windows} or an error with the window titles, PNG bytes or None)."""
    windows: list[dict[str, Any]] = []
    try:
        if sys.platform != "win32":
            raise WindowError("WINDOWS_ONLY", "pictures of FL's windows need Windows")
        if (title is not None and (not isinstance(title, str) or not title.strip())) or type(max_side) is not int or not 200 <= max_side <= 2400:
            raise WindowError("INVALID_ARGUMENT", "title: part of a window title, or nothing for the main window; max_side: 200..2400")
        pids = fl_window.fl_process_ids()
        if len(pids) != 1:
            raise WindowError("FL_NOT_RUNNING" if not pids else "SEVERAL_FL", "exactly one FL Studio must run")
        user, gdi = _api()
        before = user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))      # real pixels, whatever the scaling of the screen
        try:
            rows = _windows(user, pids[0])
            windows = [{"title": redact.paths(row["title"]), **{key: row[key] for key in ("width", "height", "minimised")}} for row in rows]
            row = choose(rows, title.strip() if title else None)
            pixels = shrink(_paint(user, gdi, row), max_side)
        finally:
            if before:
                user.SetThreadDpiAwarenessContext(before)
    except WindowError as exc:
        return {"ok": False, "code": exc.code, "message": exc.message, "windows": windows}, None
    except OSError as exc:
        return {"ok": False, "code": "WINDOW_UNREADABLE", "message": type(exc).__name__, "windows": windows}, None
    return {"ok": True, "title": redact.paths(row["title"]), "width": pixels.shape[1], "height": pixels.shape[0], "windows": windows}, png(pixels)
