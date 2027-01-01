"""FL Studio's own automatic copies of projects (Options > File settings > Backup): read how often, change it while FL is closed.

FL keeps the choice in the registry of the user and writes its own values there when it ends, so a change made beside a running FL
would be lost. Only the one value is changed, and only when it holds something this module knows."""
from __future__ import annotations

import re
import sys
from pathlib import Path

from . import fl_window

KEY = r"Software\Image-Line"
EVERY = ("never", "15", "10", "5", "5_risky")       # the list in FL from top to bottom; minutes, the last also before risky steps
NAME, MAXIMUM, LAST = "AutoSaveBox", "AutoSaveListMax", "LastSavedBackup"


class CopiesError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _versions(reg) -> list[str]:
    """The FL Studio versions with settings here, the newest first."""
    names = []
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, KEY) as key:
            for n in range(reg.QueryInfoKey(key)[0]):
                names.append(reg.EnumKey(key, n))
    except OSError:
        return []
    found = [(int(m[1]), name) for name in names if (m := re.fullmatch(r"FL Studio (\d{1,4})", name))]
    return [name for _number, name in sorted(found, reverse=True)]


def _value(reg, version: str, part: str, name: str) -> tuple[object, int] | None:
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, rf"{KEY}\{version}\General{part}") as key:
            return reg.QueryValueEx(key, name)
    except OSError:
        return None


def _registry():
    if sys.platform != "win32":
        return None
    import winreg
    return winreg


def read(reg=None, number: int | None = None) -> dict:
    """``{"every": one of EVERY or None, "maximum": int or None, "folder": Path or None}``; None = not known.
    ``number``: the main number of one FL Studio (26 for 26.2.3); else the newest that has settings here."""
    reg = reg or _registry()
    nothing = {"every": None, "maximum": None, "folder": None}
    versions = [name for name in (_versions(reg) if reg else []) if number is None or name == f"FL Studio {number}"]
    if not versions:
        return nothing
    chosen = _value(reg, versions[0], r"\MIDIForm", NAME)
    most = _value(reg, versions[0], r"\FruityLoopsMainForm", MAXIMUM)
    last = _value(reg, versions[0], "", LAST)
    place = str(chosen[0]) if chosen else ""
    folder = Path(str(last[0])).parent if last and last[0] else None
    return {"every": EVERY[int(place)] if place in ("0", "1", "2", "3", "4") else None,
            "maximum": int(most[0]) if most and re.fullmatch(r"\d{1,6}", str(most[0])) else None,
            "folder": folder if folder and folder.is_dir() else None}


def change(every: str, reg=None, running=fl_window.fl_process_ids) -> None:
    """Choose how often FL copies the open project. Raises ``CopiesError``; read back after writing."""
    reg = reg or _registry()
    if every not in EVERY:
        raise CopiesError("copies_unknown")
    if running():
        raise CopiesError("copies_fl_open")
    versions = _versions(reg) if reg else []
    if not versions or read(reg)["every"] is None:       # never written by this FL: its meaning is not certain
        raise CopiesError("copies_unknown")
    _old, kind = _value(reg, versions[0], r"\MIDIForm", NAME)
    number = EVERY.index(every)
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, rf"{KEY}\{versions[0]}\General\MIDIForm", 0, reg.KEY_SET_VALUE) as key:
            reg.SetValueEx(key, NAME, 0, kind, number if kind == reg.REG_DWORD else str(number))
    except OSError:
        raise CopiesError("write_failed") from None
    if read(reg)["every"] != every:
        raise CopiesError("write_failed")
    if running():                       # it started meanwhile and may write the old value back when it ends
        raise CopiesError("copies_fl_open")
