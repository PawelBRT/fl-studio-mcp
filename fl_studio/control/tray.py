"""Notification-area icon in pure ctypes: a hidden window with its own message loop in its own thread.

It never calls tkinter; clicks arrive in ``events`` as "open" or "quit". Any failure makes ``start()`` answer False.
"""
from __future__ import annotations

import ctypes
import queue
import threading
from ctypes import wintypes
from typing import Any

WM_DESTROY, WM_CLOSE, WM_NULL = 0x0002, 0x0010, 0x0000
WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONUP = 0x0202, 0x0203, 0x0205
WM_TRAY = 0x8000 + 1                                    # WM_APP + 1, our callback message
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 16
IDI_APPLICATION, IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 32512, 1, 0x10, 0x40
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x2, 0x100
ID_OPEN, ID_QUIT = 1, 2


class _IconData(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HICON)]


class Tray:
    def __init__(self, tip: str, open_label: str, quit_label: str, icon_path: str | None = None):
        self.tip, self.icon_path = tip, icon_path
        self.labels = (open_label, quit_label)
        self.events: queue.Queue[str] = queue.Queue()
        self.hwnd, self.added = None, False
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None

    def set_labels(self, open_label: str, quit_label: str) -> None:
        self.labels = (open_label, quit_label)

    def start(self) -> bool:
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(5)
        return self.added

    def stop(self) -> None:
        if self.hwnd and self._thread:
            self.user.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self._thread.join(3)
            self.hwnd, self.added = None, False

    def notify(self, title: str, body: str) -> None:
        if not self.added:
            return
        data = self._data(NIF_INFO)
        data.szInfoTitle, data.szInfo = title[:63], body[:255]
        self.shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    # -------- the tray thread

    def _load(self) -> None:
        self.user = u = ctypes.WinDLL("user32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        lresult, wparam, lparam = ctypes.c_ssize_t, wintypes.WPARAM, wintypes.LPARAM
        self.proc_type = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT, wparam, lparam)

        class WindowClass(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", self.proc_type), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                        ("lpszClassName", wintypes.LPCWSTR)]

        self.class_type = WindowClass

        def sign(dll: Any, name: str, restype: Any, *argtypes: Any) -> None:
            function = getattr(dll, name)
            function.restype, function.argtypes = restype, list(argtypes)

        sign(kernel, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR)
        sign(u, "RegisterClassW", wintypes.ATOM, ctypes.POINTER(WindowClass))
        sign(u, "UnregisterClassW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.HINSTANCE)
        sign(u, "CreateWindowExW", wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
             ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
        sign(u, "DestroyWindow", wintypes.BOOL, wintypes.HWND)
        sign(u, "DefWindowProcW", lresult, wintypes.HWND, wintypes.UINT, wparam, lparam)
        sign(u, "GetMessageW", wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
        sign(u, "TranslateMessage", wintypes.BOOL, ctypes.POINTER(wintypes.MSG))
        sign(u, "DispatchMessageW", lresult, ctypes.POINTER(wintypes.MSG))
        sign(u, "PostMessageW", wintypes.BOOL, wintypes.HWND, wintypes.UINT, wparam, lparam)
        sign(u, "PostQuitMessage", None, ctypes.c_int)
        sign(u, "RegisterWindowMessageW", wintypes.UINT, wintypes.LPCWSTR)
        sign(u, "LoadIconW", wintypes.HICON, wintypes.HINSTANCE, ctypes.c_void_p)
        sign(u, "LoadImageW", wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
             wintypes.UINT)
        sign(u, "CreatePopupMenu", wintypes.HMENU)
        sign(u, "AppendMenuW", wintypes.BOOL, wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
        sign(u, "TrackPopupMenu", wintypes.BOOL, wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
             wintypes.HWND, ctypes.c_void_p)
        sign(u, "DestroyMenu", wintypes.BOOL, wintypes.HMENU)
        sign(u, "GetCursorPos", wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
        sign(u, "SetForegroundWindow", wintypes.BOOL, wintypes.HWND)
        sign(self.shell, "Shell_NotifyIconW", wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(_IconData))
        self.instance = kernel.GetModuleHandleW(None)

    def _data(self, flags: int) -> _IconData:
        data = _IconData()
        data.cbSize, data.hWnd, data.uID, data.uFlags = ctypes.sizeof(_IconData), self.hwnd, 1, flags
        return data

    def _add(self) -> bool:
        data = self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        data.uCallbackMessage, data.hIcon, data.szTip = WM_TRAY, self.icon, self.tip[:127]
        return bool(self.shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)))

    def _menu(self) -> None:
        u = self.user
        menu = u.CreatePopupMenu()
        u.AppendMenuW(menu, 0, ID_OPEN, self.labels[0])
        u.AppendMenuW(menu, 0, ID_QUIT, self.labels[1])
        point = wintypes.POINT()
        u.GetCursorPos(ctypes.byref(point))
        u.SetForegroundWindow(self.hwnd)                # else the menu does not close on a click elsewhere
        chosen = u.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, point.x, point.y, 0, self.hwnd, None)
        u.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        u.DestroyMenu(menu)
        if chosen:
            self.events.put("open" if chosen == ID_OPEN else "quit")

    def _message(self, hwnd: int, message: int, wparam: int, lparam: int) -> int:
        if message == WM_TRAY:
            if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self.events.put("open")
            elif lparam == WM_RBUTTONUP:
                self._menu()
            return 0
        if message == self.restarted:                   # Explorer started again: its icons are gone
            self.added = self._add()
            return 0
        if message == WM_CLOSE:
            self.user.DestroyWindow(hwnd)
            return 0
        if message == WM_DESTROY:
            self.shell.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data(0)))
            self.added = False
            self.user.PostQuitMessage(0)
            return 0
        return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

    def _run(self) -> None:
        name = f"FlStudioControlTray-{id(self)}"
        try:
            self._load()
            u = self.user
            self.restarted = u.RegisterWindowMessageW("TaskbarCreated")
            self.callback = self.proc_type(self._message)       # kept: Windows holds only the address
            window_class = self.class_type(lpfnWndProc=self.callback, hInstance=self.instance, lpszClassName=name)
            if not u.RegisterClassW(ctypes.byref(window_class)):
                return
            # a plain hidden top-level window: a message-only one would not get TaskbarCreated
            self.hwnd = u.CreateWindowExW(0, name, name, 0, 0, 0, 0, 0, None, None, self.instance, None)
            if not self.hwnd:
                return
            self.icon = None
            if self.icon_path:
                self.icon = u.LoadImageW(None, self.icon_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
            self.icon = self.icon or u.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
            self.added = self._add()
            if not self.added:
                u.DestroyWindow(self.hwnd)
                return
            self._ready.set()
            message = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                u.TranslateMessage(ctypes.byref(message))
                u.DispatchMessageW(ctypes.byref(message))
            u.UnregisterClassW(name, self.instance)
        except Exception:  # noqa: BLE001 - without an icon the program goes on
            self.added = False
        finally:
            self._ready.set()
