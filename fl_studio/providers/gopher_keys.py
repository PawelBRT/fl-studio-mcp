"""Alt+F1 delivery for ``gopher_ask`` action ``open_panel``: one of the two pieces of desktop input in this product
(the other: ``piano_keys``).

Owner's decision (2026-11-14): FL Studio 2026 does not remember an open Gopher panel between launches and exposes no
API or accessible control to open it, so the assistant may press Alt+F1, only when the panel is closed (the shortcut is
a toggle: a press while the panel is open would close it). Everything else keeps the "no desktop input" rule.

``Win32`` is a thin ctypes shim; ``GopherPanel.open_panel`` takes any object with the same methods, so tests never
touch the real desktop. Nothing here runs at import time and the module imports cleanly off Windows.
"""
from __future__ import annotations

VK_MENU = 0x12          # Alt
VK_F1 = 0x70
SCAN_ALT = 0x38
SCAN_F1 = 0x3B
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
KEYEVENTF_KEYUP = 0x0002
SW_RESTORE = 9
MAIN_CLASS = "TFruityLoopsMainForm"


def key_lparam(scan: int, *, context: bool = False, was_down: bool = False, release: bool = False) -> int:
    """WM_*KEY* lParam: repeat 1, scan code, bit 29 = Alt held (context), bit 30 = previous state, bit 31 = release."""
    return 1 | (scan << 16) | (1 << 29 if context else 0) | (1 << 30 if was_down else 0) | (1 << 31 if release else 0)


# Tier A: exactly this sequence, posted to the FL main window (no focus change):
#   Alt down, F1 down (Alt context), F1 up, Alt up.
TIER_A_MESSAGES = (
    (WM_SYSKEYDOWN, VK_MENU, key_lparam(SCAN_ALT, context=True)),
    (WM_SYSKEYDOWN, VK_F1, key_lparam(SCAN_F1, context=True)),
    (WM_SYSKEYUP, VK_F1, key_lparam(SCAN_F1, context=True, was_down=True, release=True)),
    (WM_SYSKEYUP, VK_MENU, key_lparam(SCAN_ALT, was_down=True, release=True)),
)


class Win32:
    """The real shim. Methods: foreground_window, window_info, is_minimized, restore, set_foreground, post_message,
    send_alt_f1 (SendInput, one call, four events), release_alt_f1 (best-effort key-up clean-up)."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self._ct = ctypes
        self._wt = wintypes
        self._u = ctypes.WinDLL("user32", use_last_error=True)
        u = self._u
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsIconic.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendInput.restype = wintypes.UINT

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class _Union(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _Union)]

        self._INPUT, self._KEYBDINPUT = INPUT, KEYBDINPUT

    # ------------------------------------------------------------ windows
    def foreground_window(self) -> int:
        return int(self._u.GetForegroundWindow() or 0)

    def window_info(self, hwnd: int) -> dict | None:
        """``{"pid", "class"}`` of a live window, else None."""
        if not hwnd or not self._u.IsWindow(hwnd):
            return None
        pid = self._wt.DWORD(0)
        self._u.GetWindowThreadProcessId(hwnd, self._ct.byref(pid))
        name = self._ct.create_unicode_buffer(256)
        self._u.GetClassNameW(hwnd, name, 256)
        return {"pid": int(pid.value), "class": name.value}

    def is_minimized(self, hwnd: int) -> bool:
        return bool(self._u.IsIconic(hwnd))

    def restore(self, hwnd: int) -> bool:
        return bool(self._u.ShowWindow(hwnd, SW_RESTORE))

    def set_foreground(self, hwnd: int) -> bool:
        return bool(self._u.SetForegroundWindow(hwnd))

    # ------------------------------------------------------------ keys
    def post_message(self, hwnd: int, message: int, wparam: int, lparam: int) -> bool:
        return bool(self._u.PostMessageW(hwnd, message, wparam, lparam))

    def _send(self, events: list[tuple[int, int, int]]) -> int:
        array = (self._INPUT * len(events))()
        for slot, (vk, scan, flags) in zip(array, events):
            slot.type = 1  # INPUT_KEYBOARD
            slot.ki = self._KEYBDINPUT(vk, scan, flags, 0, 0)
        return int(self._u.SendInput(len(events), array, self._ct.sizeof(self._INPUT)))

    def send_alt_f1(self) -> int:
        """Alt down, F1 down, F1 up, Alt up in ONE SendInput call; returns how many events were inserted (4 = all)."""
        return self._send([(VK_MENU, SCAN_ALT, 0), (VK_F1, SCAN_F1, 0),
                           (VK_F1, SCAN_F1, KEYEVENTF_KEYUP), (VK_MENU, SCAN_ALT, KEYEVENTF_KEYUP)])

    def release_alt_f1(self) -> int:
        """Key-up for F1 and Alt only (clean-up after a partly inserted press; never presses anything)."""
        return self._send([(VK_F1, SCAN_F1, KEYEVENTF_KEYUP), (VK_MENU, SCAN_ALT, KEYEVENTF_KEYUP)])
