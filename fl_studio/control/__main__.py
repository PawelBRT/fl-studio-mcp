"""``python -m fl_studio.control [--hidden]``: one settings window per repository, with a tray icon."""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import sys
from pathlib import Path
from typing import IO

ROOT = Path(__file__).resolve().parents[2]
ICON = ROOT / "fl_studio" / "data" / "icon.ico"


def take_lock(control: Path) -> IO[bytes] | None:
    """The open, locked file, or None when another window holds it. Windows releases the lock when the process ends."""
    import msvcrt

    control.mkdir(parents=True, exist_ok=True)
    handle = open(control / "window.lock", "a+b")
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m fl_studio.control", description="Settings window for the owner.")
    parser.add_argument("--hidden", action="store_true", help="start with the tray icon only")
    options = parser.parse_args(argv)
    if sys.platform != "win32":
        print("The settings window runs only on Windows.")
        return 1
    from . import store, texts

    owner = store.Store(ROOT)
    lock = take_lock(owner.control)
    if lock is None:
        (owner.control / "show.request").write_text("show", encoding="utf-8")
        return 0
    with lock:
        # Left over from an earlier run. At once: the installer asks as soon as it sees the lock, and the window needs seconds
        # to appear on a slow computer.
        for name in ("show.request", "quit.request"):
            (owner.control / name).unlink(missing_ok=True)
        with contextlib.suppress(AttributeError, OSError):
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        with contextlib.suppress(AttributeError, OSError):      # else the task bar shows the icon of Python
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FLStudioMCP.Settings")
        try:
            import tkinter as tk

            from .tray import Tray
            from .window import App

            root = tk.Tk()
            root.withdraw()
            with contextlib.suppress(tk.TclError):
                root.iconbitmap(default=str(ICON))
            language = owner.language() or texts.system_language()
            tray = Tray(texts.text(language, "title"), texts.text(language, "tray_open"), texts.text(language, "tray_quit"),
                        str(ICON))
            if not tray.start():
                tray = None
            try:
                App(root, owner, tray, language)
                if not (options.hidden and tray):
                    root.deiconify()
                root.mainloop()
            finally:
                if tray:
                    tray.stop()
        except Exception as exc:  # noqa: BLE001 - logged, never a traceback for the user
            owner.log_error(exc)
            if sys.stderr:                  # None under pythonw
                print("The settings window could not start; see state/control/error.log.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
