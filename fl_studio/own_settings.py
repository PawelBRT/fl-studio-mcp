"""Ordinary settings of the program that an assistant may change when the user asks: the language of the window and folders to search.

Never here: what gives the assistant more power (Pause, the three switches, operations that are turned off), programs that would be
started, and the folder scripts are written to. Those stay a click of the owner in the window."""
from __future__ import annotations

from pathlib import Path

from .control import store as st

LANGUAGE = "language"
FOLDERS = ("FL_EXTRA_PRESET_ROOTS", "FL_FACTORY_DATA_ROOT", "FL_LOOPCLOUD_HOME")
ABOUT = {LANGUAGE: "language of the settings window: en or pl; an open window changes within seconds",
         "FL_EXTRA_PRESET_ROOTS": "more preset folders, separated by ;", "FL_FACTORY_DATA_ROOT": "folder of FL Studio's factory data",
         "FL_LOOPCLOUD_HOME": "Loopcloud content folder", st.BACKEND_SETTING: f"MIDI library: {', '.join(st.BACKENDS)}"}


def listing(root: Path) -> dict:
    store = st.Store(root)
    saved = st.load_settings(store.state)
    return {"settings": [{"name": name, "value": store.language() if name == LANGUAGE else st.hide_home(saved[name]) if name in saved else None,
                          "about": about} for name, about in ABOUT.items()],
            "owner_only": "Pause, turned-off operations, the switches for Gopher, Piano Roll keys and FL's window, and the paths of programs: the user changes them in the settings window."}


def change(root: Path, name: str, value: str | None = None) -> dict:
    """None or an empty value takes a folder back to what is found by itself."""
    if name not in ABOUT:
        raise st.StoreError("owner_only", name)
    store = st.Store(root)
    if name == LANGUAGE:
        if value not in ("en", "pl"):
            raise st.StoreError("bad_value", "language is en or pl")
        store.set_language(value, by="assistant")
        if store.language() != value:
            raise st.StoreError("write_failed")
    else:
        if name in FOLDERS and any(part.strip().replace("/", "\\").startswith("\\\\") for part in (value or "").split(";")):
            raise st.StoreError("owner_only", "a folder of another computer is chosen by the user in the settings window")
        store.save_setting(name, value or None, by="assistant")
    found = next(row for row in listing(root)["settings"] if row["name"] == name)
    return {"name": name, "value": found["value"], "next": "It works now." if name == LANGUAGE else "It works after the assistant's program is started again."}
