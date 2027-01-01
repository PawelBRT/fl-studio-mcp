"""Saving the open project by itself after the assistant's changes, the way the owner chose in the settings window.

``off``      nothing is saved by itself (the default)
``version``  a new numbered file ("Save new version", nothing is overwritten)
``main``     the open file itself, like Ctrl+S; FL puts the file as it was into its own folder of copies

The save comes a minute after the last applied write, only when that project is still open and does not play or record. FL's own flag
"unsaved changes" is not asked for a new version: some writes, such as the main swing, leave it at 0 (FL 26.2.3, 1.01.2027). Ctrl+S
does need it, because only its fall to 0 shows that the save happened. It goes through the guarded writer like any other write: latch, pause, write mode and turned-off operations count. Only the
owner chooses the way; no tool can change it.
"""
from __future__ import annotations

import contextlib
import json
import threading
import time
from pathlib import Path
from typing import Callable

from .write import MutationBusy

WAYS = ("off", "version", "main")
IDLE_S, AGAIN_S, TRIES = 60.0, 30.0, 40
RECORD = "last-save.json"
OWN = ("fl.write.project.save", "fl.write.project.save_new_version")


class Keeper:
    """``read(scope)`` = ``fl_state``; ``save(way, session)`` gives a receipt. ``timer`` is a seam for the tests."""

    def __init__(self, way: Callable[[], str], read: Callable[[str], dict], save: Callable[[str, str], dict], record: Path,
                 latched: Callable[[], object] = lambda: None, timer: Callable = threading.Timer,
                 alone: Callable = contextlib.nullcontext):
        self.way, self.read, self.save, self.record, self.latched, self.timer = way, read, save, record, latched, timer
        self.alone = alone                  # the writer's lock: no other write between the last look and the save
        self._lock = threading.Lock()
        self._waiting, self._session, self._turn = None, None, 0

    def touched(self, receipt: dict) -> None:
        """Called by the writer after every receipt; never raises and never saves at once."""
        session = (receipt.get("guards") or {}).get("session_fingerprint")
        if receipt.get("outcome") != "applied" or receipt.get("operation") in OWN or not isinstance(session, str) or self.way() == "off":
            return
        with self._lock:
            self._session, self._turn = session, self._turn + 1
            self._wait(IDLE_S, self._turn, TRIES)

    def _wait(self, seconds: float, turn: int, tries: int) -> None:
        if self._waiting is not None:
            self._waiting.cancel()
        self._waiting = self.timer(seconds, self._fire, (turn, tries))
        self._waiting.daemon = True
        self._waiting.start()

    def _fire(self, turn: int, tries: int) -> None:
        try:
            with self.alone():
                with self._lock:
                    if turn != self._turn:          # a newer write has its own timer
                        return
                    session = self._session
                result = self._once(session)
        except MutationBusy:
            result = None
        except Exception as exc:  # noqa: BLE001 - a background save must not end the server
            result = {"code": type(exc).__name__}
        if result is None and tries > 1:
            with self._lock:
                if turn == self._turn:
                    self._wait(AGAIN_S, turn, tries - 1)
            return
        self._keep(result or {"code": "NOT_IDLE"})

    def _once(self, session: str) -> dict | None:
        """A result to record, or None: not now, look again."""
        way = self.way()
        if way == "off":
            return {"code": "OFF"}
        if self.latched():
            return {"code": "WRITES_LATCHED"}
        answer = self.read("project")
        if not answer.get("ok"):
            return None
        if (answer.get("session") or {}).get("session_fingerprint") != session:
            return {"code": "SESSION_CHANGED"}
        live = answer["result"]
        if live.get("playing") or live.get("recording") or not live.get("safe_to_edit", True):
            return None
        if way == "main" and not live.get("unsaved_changes"):
            return {"way": way, "code": "FL_SEES_NO_CHANGE", "session": session}
        receipt = self.save(way, session)
        if receipt.get("code") in ("BUSY", "FL_DIALOG_OPEN", "TRANSPORT_BUSY"):
            return None
        return {"way": way, "ok": receipt.get("ok") is True, "code": receipt.get("code"), "file": receipt.get("open_file"), "session": session}

    def _keep(self, result: dict) -> None:
        if result.get("code") in ("OFF", "SESSION_CHANGED"):      # nothing to tell
            return
        from .control.store import _write
        try:
            _write(self.record, json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "ok": False, **result}))
        except OSError:
            pass


def last(record: Path) -> dict:
    """What the last save by itself did; ``{}`` when there was none."""
    from .control.store import _read_dict
    return _read_dict(record)
