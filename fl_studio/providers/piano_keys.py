"""Starting FL's Piano Roll script for ``fl_set notes.edit``: the second and last piece of desktop input in this product
(owner's decisions of 2026-12-30 and 31; the first is Alt+F1 in ``gopher_keys``). Off until the owner's switch is on.

Two ways, both as messages to FL's own Piano Roll window. No window comes to the front, the mouse does not move and
nothing can reach another program:
* ``run_from_menu``: a click on the Tools icon of the Piano Roll, then Up and Enter in the menu it opens. Up marks the
  LAST entry; the script is named so that it is that entry. Before Enter the picture of the menu is compared with the
  one before: the marked row must be the expected one, else the menu is closed again and nothing runs.
* ``press``: Ctrl+Alt+Y ("run last script again"), with Ctrl and Alt marked as held in FL's input queue alone.

``Win32`` is a thin ctypes shim; tests pass an object with the same methods. Nothing here runs at import time.
"""
from __future__ import annotations

import sys
import time
from typing import Callable

from .gopher_keys import Win32 as _Base

WINDOW_CLASS = "TEventEditForm"      # the Piano Roll, the Playlist and the event editor
TITLE_START = "Piano roll"
WM_NULL, WM_KEYDOWN, WM_KEYUP = 0x0000, 0x0100, 0x0101
VK_Y = 0x59
HELD = (0x11, 0xA2, 0x12, 0xA4)      # Ctrl, left Ctrl, Alt, left Alt
Y_DOWN = 1 | (0x15 << 16) | (1 << 29)
Y_UP = Y_DOWN | (3 << 30)
RESPONSE_MS = 2000
CAPTION_CLASS, MENU_CLASS = "TNewCaption", "TQuickPopupMenuWindow"
CAPTION_HEIGHT, TOOLS_AT = 23, (33, 11)      # the Tools icon at 100 % scale
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
VK_UP, VK_RETURN, VK_ESCAPE = 0x26, 0x0D, 0x1B
FIRST_ROW = 72 / 19       # middle of the first script in the menu, in row heights from the top
MENU_WAIT_S = 2.0


class KeyRefused(RuntimeError):
    """The script was not started. The Tools menu may have been opened before that."""


def marked_row(before: bytes, after: bytes, width: int, height: int) -> int | None:
    """Which script of the Tools menu (0 = first) became marked between two pictures of it, or None when that is not clear."""
    line = width * 4
    rows = [y for y in range(height) if before[y * line:(y + 1) * line] != after[y * line:(y + 1) * line]]
    if not rows or rows[-1] - rows[0] + 1 != len(rows) or not 12 <= len(rows) <= 80:
        return None
    y = rows[len(rows) // 2] * line
    changed = [x for x in range(width) if before[y + x * 4:y + x * 4 + 3] != after[y + x * 4:y + x * 4 + 3]]
    if not changed or changed[0] < width * 0.3 or changed[-1] < width * 0.9:       # the scripts are the right column
        return None
    place = (rows[0] + rows[-1] + 1) / 2 / len(rows) - FIRST_ROW
    return round(place) if abs(place - round(place)) < 0.35 and place > -0.5 else None


class Win32(_Base):
    def __init__(self):
        super().__init__()
        ct, wt, u = self._ct, self._wt, self._u
        self._k = ct.WinDLL("kernel32", use_last_error=True)
        u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        u.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ct.POINTER(ct.c_size_t)]
        self._k.OpenProcess.argtypes, self._k.OpenProcess.restype = [wt.DWORD, wt.BOOL, wt.DWORD], wt.HANDLE
        self._k.CloseHandle.argtypes = [wt.HANDLE]

    def piano_roll_windows(self, pid: int) -> list[int]:
        """Visible Piano Roll windows of the process ``pid``."""
        ct, u, found = self._ct, self._u, []
        kind = ct.WINFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_void_p)

        def look(handle):
            info = self.window_info(handle)
            if info and info["pid"] == pid and info["class"] == WINDOW_CLASS and u.IsWindowVisible(ct.c_void_p(handle)):
                text = ct.create_unicode_buffer(256)
                u.GetWindowTextW(ct.c_void_p(handle), text, 256)
                if text.value.startswith(TITLE_START) and handle not in found:
                    found.append(handle)

        @kind
        def child(handle, _extra):
            look(handle)
            return True

        @kind
        def top(handle, _extra):
            info = self.window_info(handle)
            if info and info["pid"] == pid:
                look(handle)
                u.EnumChildWindows(ct.c_void_p(handle), child, None)
            return True

        u.EnumWindows(top, None)
        return found

    def process_path(self, pid: int) -> str | None:
        handle = self._k.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            text, size = self._ct.create_unicode_buffer(1024), self._wt.DWORD(1024)
            return text.value if self._k.QueryFullProcessImageNameW(self._wt.HANDLE(handle), 0, text, self._ct.byref(size)) else None
        finally:
            self._k.CloseHandle(handle)

    def foreground_pid(self) -> int | None:
        return (self.window_info(self.foreground_window()) or {}).get("pid")

    def idle_seconds(self) -> float:
        """Seconds since the user last touched the keyboard or the mouse."""
        ct, wt = self._ct, self._wt

        class LastInput(ct.Structure):
            _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]
        last = LastInput(ct.sizeof(LastInput), 0)
        if not self._u.GetLastInputInfo(ct.byref(last)):
            return 0.0
        return ((self._k.GetTickCount() - last.dwTime) & 0xFFFFFFFF) / 1000

    def responds(self, hwnd: int) -> bool:
        answer = self._ct.c_size_t()
        return bool(self._u.SendMessageTimeoutW(hwnd, WM_NULL, 0, 0, 2, RESPONSE_MS, self._ct.byref(answer)))

    def press(self, hwnd: int, pid: int, done: Callable[[], bool], wait_s: float, sleep: Callable[[float], None] = time.sleep) -> bool:
        """Post Ctrl+Alt+Y to ``hwnd`` once and keep Ctrl and Alt held, in FL's input queue only, until ``done()`` or
        ``wait_s``. True when the key was posted; raises KeyRefused when nothing was."""
        ct, wt, u = self._ct, self._wt, self._u
        owner = wt.DWORD()
        thread, own = u.GetWindowThreadProcessId(hwnd, ct.byref(owner)), self._k.GetCurrentThreadId()
        if owner.value != pid or hwnd not in self.piano_roll_windows(pid):
            raise KeyRefused("the Piano Roll window is gone")
        if not thread or not u.AttachThreadInput(own, thread, True):
            raise KeyRefused("FL's input queue could not be reached (is FL running as administrator?)")
        before = (ct.c_ubyte * 256)()
        changed = False
        try:
            if not u.GetKeyboardState(before):
                raise KeyRefused("FL's keyboard state could not be read")
            held = (ct.c_ubyte * 256)(*before)
            for key in HELD:
                held[key] = 0x80
            changed = bool(u.SetKeyboardState(held))
            if not changed or not self.post_message(hwnd, WM_KEYDOWN, VK_Y, Y_DOWN):
                raise KeyRefused("the shortcut could not be handed to FL")
            self.post_message(hwnd, WM_KEYUP, VK_Y, Y_UP)
            end = time.monotonic() + wait_s
            while not done() and time.monotonic() < end:
                sleep(0.02)
            return True
        finally:
            if changed:
                u.SetKeyboardState(before)
            u.AttachThreadInput(own, thread, False)


    # ------------------------------------------------------------ the Tools menu
    def _of_process(self, pid: int, name: str) -> list[int]:
        ct, u, found = self._ct, self._u, []

        @ct.WINFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_void_p)
        def look(handle, _extra):
            info = self.window_info(handle)
            if info and info["pid"] == pid and info["class"] == name and u.IsWindowVisible(ct.c_void_p(handle)):
                found.append(handle)
            return True
        u.EnumWindows(look, None)
        return found

    def _caption(self, hwnd: int) -> tuple[int, int] | None:
        """(handle, height) of the title bar of the Piano Roll."""
        ct, wt, u, found = self._ct, self._wt, self._u, []

        @ct.WINFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_void_p)
        def look(handle, _extra):
            if (self.window_info(handle) or {}).get("class") == CAPTION_CLASS and u.IsWindowVisible(ct.c_void_p(handle)):
                found.append(handle)
            return True
        u.EnumChildWindows(ct.c_void_p(hwnd), look, None)
        area = wt.RECT()
        if len(found) != 1 or not u.GetClientRect(ct.c_void_p(found[0]), ct.byref(area)) or not 12 <= area.bottom <= 120:
            return None
        return found[0], area.bottom

    def picture(self, hwnd: int) -> tuple[bytes, int, int] | None:
        """(BGRX bytes, width, height) of what one window of FL shows; no other window is in it."""
        ct, wt, u = self._ct, self._wt, self._u
        handle, gdi = ct.c_void_p, ct.WinDLL("gdi32")
        u.GetDC.argtypes, u.GetDC.restype = [handle], handle
        u.ReleaseDC.argtypes, u.PrintWindow.argtypes = [handle, handle], [handle, handle, wt.UINT]
        gdi.CreateCompatibleDC.argtypes, gdi.CreateCompatibleDC.restype = [handle], handle
        gdi.CreateCompatibleBitmap.argtypes, gdi.CreateCompatibleBitmap.restype = [handle, ct.c_int, ct.c_int], handle
        gdi.SelectObject.argtypes, gdi.SelectObject.restype = [handle, handle], handle
        gdi.GetDIBits.argtypes = [handle, handle, wt.UINT, wt.UINT, handle, handle, wt.UINT]
        gdi.DeleteObject.argtypes = gdi.DeleteDC.argtypes = [handle]
        area = wt.RECT()
        if not u.GetClientRect(handle(hwnd), ct.byref(area)) or not 0 < area.right * area.bottom < 20_000_000:
            return None
        width, height = area.right, area.bottom
        screen = u.GetDC(hwnd)
        memory, bitmap = gdi.CreateCompatibleDC(screen), gdi.CreateCompatibleBitmap(screen, width, height)
        old = gdi.SelectObject(memory, bitmap) if memory and bitmap else None
        try:
            if not old:
                return None
            drawn = u.PrintWindow(hwnd, memory, 3)
            if not gdi.SelectObject(memory, old):
                return None
            head = (ct.c_uint32 * 10)(40, width, (-height) & 0xFFFFFFFF, 1 | (32 << 16))
            data = ct.create_string_buffer(width * height * 4)
            lines = gdi.GetDIBits(memory, bitmap, 0, height, data, head, 0)
            return (data.raw, width, height) if drawn and lines == height else None
        finally:
            gdi.DeleteDC(memory)
            gdi.DeleteObject(bitmap)
            u.ReleaseDC(hwnd, screen)

    def _tap(self, hwnd: int, key: int) -> bool:
        down = self.post_message(hwnd, WM_KEYDOWN, key, 1)
        self.post_message(hwnd, WM_KEYUP, key, 1 | (3 << 30))
        return down

    def run_from_menu(self, hwnd: int, pid: int, scripts: int, done: Callable[[], bool], wait_s: float,
                      sleep: Callable[[float], None] = time.sleep) -> bool:
        """Run the last of the ``scripts`` entries of the Tools menu. True when Enter was sent; KeyRefused when nothing ran."""
        if hwnd not in self.piano_roll_windows(pid):
            raise KeyRefused("the Piano Roll window is gone")

        def menus() -> list[int]:
            return self._of_process(pid, MENU_CLASS)

        def wait(ready: Callable[[], bool], seconds: float) -> bool:
            end = time.monotonic() + seconds
            while not ready():
                if time.monotonic() >= end:
                    return False
                sleep(0.02)
            return True
        if not wait(lambda: not menus(), MENU_WAIT_S):       # the menu of the run before fades for a moment
            raise KeyRefused("a menu is open in FL")
        caption = self._caption(hwnd)
        if caption is None:
            raise KeyRefused("the title bar of the Piano Roll was not found")
        bar, height = caption
        x, y = (round(v * height / CAPTION_HEIGHT) for v in TOOLS_AT)
        for message, button in ((WM_MOUSEMOVE, 0), (WM_LBUTTONDOWN, 1), (WM_LBUTTONUP, 0)):
            self.post_message(bar, message, button, (y << 16) | x)

        def close() -> str:
            for handle in menus():
                self._tap(handle, VK_ESCAPE)
            return "" if wait(lambda: not menus(), 1.0) else "; the menu stayed open, close it in FL"
        wait(lambda: len(menus()) == 1, MENU_WAIT_S)
        sent = False
        try:
            found = menus()
            if len(found) != 1:
                raise KeyRefused("the Tools menu of the Piano Roll did not open")
            menu = found[0]
            self.responds(menu)
            before = self.picture(menu)
            self._tap(menu, VK_UP)
            self.responds(menu)
            sleep(0.05)
            after = self.picture(menu)
            row = marked_row(before[0], after[0], *after[1:]) if before and after and before[1:] == after[1:] else None
            if row != scripts - 1 or menus() != [menu]:
                raise KeyRefused(f"the marked entry of the Tools menu is not the expected one (row {row}, expected {scripts - 1})")
            sent = self._tap(menu, VK_RETURN)
            if not sent:
                raise KeyRefused("Enter could not be handed to FL")
        except KeyRefused as refused:
            raise KeyRefused(str(refused) + close()) from None
        if not wait(done, wait_s):
            close()
        return True


def available() -> bool:
    return sys.platform == "win32"
