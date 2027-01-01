"""``fl_set notes.edit``: read, add, change and delete notes of the OPEN project without loading it again.

FL runs Piano Roll scripts only from its menu or with Ctrl+Alt+Y ("run the last script again"). This module keeps one
script of its own in FL's script folder and writes every job into it. The first run of each call is started from the
menu, whose marked row is checked before Enter; the runs right after it use the shortcut. Both go to FL's Piano Roll window only
(``providers.piano_keys``). The script checks that it finds exactly the notes this module saw before, changes them and
writes what it found before and after. A last, reading run proves what FL kept.

Off by default: the owner's switch is ``state/piano-roll/policy.json`` (``scripts/piano_roll_switch.py on``).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import argspec, fl_window, registry
from .bridge import install
from .composite import _Failure, _info, _read_channels, _row, _truthy
from .providers import midi, piano_keys
from .write import MutationBusy

OPERATION = "fl.composite.notes.edit"
SHORT = "notes.edit"
MENU_NAME = "zz MCP notes"            # the last entry of the menu, see providers.piano_keys
SCRIPT_NAME = MENU_NAME + ".pyscript"
FOLDER_NAME = "Piano roll scripts"
PREFIX = "mcp-notes-"         # of the files the script and this module exchange, next to the script
RUN_WAIT_S = 4.0
MAX_NOTES = 4000
MAX_EDITS = 512
USER_PAUSE_S = 0.7
FIELDS = ("number", "time", "length", "velocity", "pan", "release", "color", "fcut", "fres", "pitchofs", "slide", "porta",
          "muted", "group", "repeats")
ROUNDED, ROUNDING = {"velocity", "pan", "release", "fcut", "fres"}, 0.0045      # FL stores these in coarse steps
SETTABLE = {"key": (int, 0, 127), "beat": (float, 0, 100000), "length_beats": (float, 0.0, 100000), "velocity": (int, 1, 127),
            "pan": (int, 0, 127), "slide": (bool, 0, 1), "muted": (bool, 0, 1)}
TURN_ON = "ask the owner whether the shortcut may be used, then run: python scripts/piano_roll_switch.py on"
MENU_HELP = (f"if '{MENU_NAME}' is not in the Tools menu of the Piano Roll, start FL again: FL reads the list of scripts when it starts. "
             "Otherwise edit the notes with fl_edit_project")

# The same text is used for every run; JOB is None (nothing to do) or the job. FL calls apply() itself.
SCRIPT = '''# Written by Selekta MCP Studio FL Community, which starts it by itself. With no job waiting it changes nothing.
import json
import time
import flpianoroll as flp

FILES = %(files)s         # FL lets a script write only in its own folder, and delete nothing
JOB = %(job)s
FIELDS = %(fields)s
DONE = []


def rows():
    out = []
    for i in range(flp.score.noteCount):
        note = flp.score.getNote(i)
        out.append([getattr(note, name) for name in FIELDS])
    return out


def put(name, value):
    with open(FILES + name, "w") as handle:
        handle.write(json.dumps(value))


def work():
    before = rows()
    answer = {"id": JOB["id"], "ppq": flp.score.PPQ, "before": before, "changed": False}
    if JOB["edit"] is None:
        return answer
    places = {}               # FL may list notes that start together in another order each time
    for index in range(len(before)):
        places.setdefault(json.dumps(before[index]), []).append(index)
    where = []
    for row in JOB["expected"]:
        same = places.get(json.dumps(row))
        if not same:
            break
        where.append(same.pop(0))
    if len(where) != len(before) or len(where) != len(JOB["expected"]):
        answer["refused"] = "the notes are not the ones that were read"
        return answer
    edit = JOB["edit"]
    new = []
    for index, values in edit["change"]:
        note = flp.score.getNote(where[index]).clone()
        for name, value in values.items():
            setattr(note, name, value)
        new.append(note)
    for values in edit["add"]:
        note = flp.Note()
        for name, value in values.items():
            setattr(note, name, value)
        new.append(note)
    if time.time() > JOB["until"]:
        answer["refused"] = "the job came too late"
        return answer
    answer["changed"] = True
    for index in sorted([where[index] for index in edit["delete"]], reverse=True):
        flp.score.deleteNote(index)
    for note in new:
        flp.score.addNote(note)
    return answer


def apply(form=None):
    if DONE:
        return
    DONE.append(1)
    if JOB is not None:
        try:
            open(FILES + "claim-" + JOB["id"], "x").close()      # fails when the job was withdrawn or already done
        except Exception:
            return
        try:
            answer = work()
        except Exception as error:
            answer = {"id": JOB["id"], "error": type(error).__name__ + ": " + str(error)}
        put("result-" + JOB["id"] + ".json", answer)
'''


class Problem(Exception):
    def __init__(self, code: str, message: str, *, doubt: bool = False, **extra: Any) -> None:
        super().__init__(message)
        self.code, self.message, self.doubt, self.extra = code, message, doubt, extra


def _result(ok: bool, outcome: str, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": OPERATION, "outcome": outcome, **extra}


# ---------------------------------------------------------------- the owner's switch

def policy_path(state_dir: Path) -> Path:
    return Path(state_dir) / "piano-roll" / "policy.json"


def switched_on(state_dir: Path) -> bool:
    try:
        data = json.loads(policy_path(state_dir).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("allow_shortcut") is True


def set_switch(state_dir: Path, enabled: bool) -> Path:
    path = policy_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"allow_shortcut": bool(enabled), "changed": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
    os.replace(temp, path)
    return path


# ---------------------------------------------------------------- notes

def digest(rows: list[list]) -> str:
    """Identifies the notes of a pattern in one channel, in any order."""
    return hashlib.sha256(json.dumps(sorted(rows, key=repr)).encode("utf-8")).hexdigest()


def readable(rows: list[list], ppq: int) -> list[dict]:
    out = []
    for row in rows:
        note = dict(zip(FIELDS, row))
        entry = {"key": note["number"], "beat": round(note["time"] / ppq, 4), "length_beats": round(note["length"] / ppq, 4),
                 "velocity": min(127, round(note["velocity"] * 127))}
        if abs(note["pan"] - 0.5) > 0.005:
            entry["pan"] = round(note["pan"] * 128)
        entry.update({name: True for name in ("slide", "porta", "muted") if note[name]})
        out.append(entry)
    return sorted(out, key=lambda e: (e["beat"], e["key"]))


def _fields(values: dict, ppq: int) -> dict:
    out: dict[str, Any] = {}
    for name, value in values.items():
        if name == "key":
            out["number"] = value
        elif name == "beat":
            out["time"] = round(value * ppq)
        elif name == "length_beats":
            out["length"] = max(1, round(value * ppq))
        elif name == "velocity":         # MIDI 1..127 on FL's own 128 steps, like `flp notes` and `fl_edit_project`
            out[name] = round(value * 128 / 127) / 128
        elif name == "pan":
            out[name] = value / 128
        else:
            out[name] = bool(value)
    return out


def plan(args: dict, rows: list[list], ppq: int) -> dict:
    """The job for the script: indices to delete (highest first), notes to change (copied, changed, put back), notes to add."""
    if args.get("clear") and (args.get("change") or args.get("delete")):
        raise Problem("INVALID_ARGUMENT", "clear removes every note, so it cannot be combined with change or delete", path="clear")
    delete: set[int] = set(range(len(rows))) if args.get("clear") else set()
    change: list[tuple[int, dict]] = []

    def find(item: dict, path: str) -> list[int]:
        at = item["beat"] * ppq
        hits = [i for i, row in enumerate(rows) if row[0] == item["key"] and abs(row[1] - at) < 0.51]
        if not hits:
            raise Problem("NOTE_NOT_FOUND", f"{path}: no note {item['key']} at beat {item['beat']}", path=path)
        if len(hits) > 1 and not item.get("all"):
            raise Problem("NOTE_AMBIGUOUS", f"{path}: {len(hits)} notes {item['key']} at beat {item['beat']}; give all: true to take "
                          "every one of them", path=path)
        if delete & set(hits) or {i for i, _ in change} & set(hits):
            raise Problem("INVALID_ARGUMENT", f"{path}: this note is named twice", path=path)
        return hits
    for n, item in enumerate(args.get("delete") or []):
        delete.update(find(item, f"delete[{n}]"))
    for n, item in enumerate(args.get("change") or []):
        change += [(i, _fields(item["set"], ppq)) for i in find(item, f"change[{n}]")]
    add = [_fields({"velocity": 100, **item}, ppq) for item in args.get("add") or []]
    return {"delete": sorted(delete | {i for i, _ in change}, reverse=True), "change": change, "add": add}


def expected_after(rows: list[list], job: dict) -> list[dict]:
    """The notes the pattern should hold afterwards: every field of those that were there, the given fields of new ones."""
    gone, out = set(job["delete"]), []
    out += [dict(zip(FIELDS, row)) for i, row in enumerate(rows) if i not in gone]
    out += [{**dict(zip(FIELDS, rows[i])), **values} for i, values in job["change"]]
    out += [{"muted": False, "slide": False, **values} for values in job["add"]]
    return out


def same_notes(wanted: list[dict], rows: list[list]) -> bool:
    """Every wanted note has its own note in ``rows`` with all its named fields, and nothing is left over."""
    left: dict[tuple, list[dict]] = {}
    for row in rows:
        note = dict(zip(FIELDS, row))
        left.setdefault((note["number"], note["time"], note["length"]), []).append(note)

    def equal(name: str, a: Any, b: Any) -> bool:
        return abs(a - b) <= ROUNDING if name in ROUNDED else a == b
    if len(wanted) != len(rows):
        return False
    for note in sorted(wanted, key=len, reverse=True):       # notes that existed name every field, so they choose first
        group = left.get((note["number"], note["time"], note["length"]), [])
        hit = next((i for i, other in enumerate(group) if all(equal(k, v, other[k]) for k, v in note.items())), None)
        if hit is None:
            return False
        del group[hit]
    return True


# ---------------------------------------------------------------- the script file and its runs

class Desk:
    """Everything outside the bridge: the script file, the answer files, the window and the key (tests pass a fake)."""

    def __init__(self, folder: Path, keys: Any = None, others: tuple = (), pids: Callable[[], list[int]] = fl_window.fl_process_ids,
                 titles: Callable[..., list[str]] = fl_window.window_titles) -> None:
        self.folder, self.script, self.keys = Path(folder), Path(folder) / SCRIPT_NAME, keys
        self._others = tuple(Path(p) for p in others)          # the other folders whose scripts FL lists
        self._pids, self._titles = pids, titles

    def menu_entries(self, pid: int) -> int:
        """How many scripts the Tools menu of FL lists. Raises when ours may not be the last of them."""
        program = self._shim().process_path(pid)
        factory = (Path(program).parent / "System" / "Config" / FOLDER_NAME,) if program else ()
        rows, foreign = set(), False
        for root in (self.folder, *self._others, *factory):
            for entry in (root.iterdir() if root.is_dir() else ()):
                inside = [p.stem for p in entry.rglob("*") if p.suffix.lower() == ".pyscript"] if entry.is_dir() else []
                foreign |= root != self.folder and MENU_NAME.casefold() in {n.casefold() for n in (entry.name, entry.stem, *inside)}
                if entry.is_file() and entry.suffix.lower() == ".pyscript":
                    rows.add(entry.stem.casefold())
                elif len(inside) == 1:             # FL shows a single script instead of its folder
                    rows.add(inside[0].casefold())
                elif inside:
                    rows.add(entry.name.casefold())
        own = MENU_NAME.casefold()
        names = {n for n in rows - {own} if n >= own or not n[:1].isascii()}
        if names or foreign:
            raise Problem("MENU_NOT_USED", f"{len(names) or 1} other Piano Roll script(s) may stand after '{MENU_NAME}' in FL's menu", next_step=MENU_HELP)
        return len(rows)

    def write(self, job: dict | None) -> None:
        text = SCRIPT % {"files": ascii((self.folder.resolve() / PREFIX).as_posix()), "job": ascii(job), "fields": ascii(FIELDS)}
        if self.script.exists() and self.script.read_text(encoding="ascii", errors="replace") == text:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        temp = self.script.with_name(f"mcp-{uuid.uuid4().hex}.tmp")
        temp.write_text(text, encoding="ascii", newline="\n")
        end = time.monotonic() + 1.0
        while True:
            try:
                os.replace(temp, self.script)
                return
            except PermissionError:          # FL or a virus scanner has the file open for a moment
                if time.monotonic() >= end:
                    temp.unlink(missing_ok=True)
                    raise
                time.sleep(0.02)

    def file(self, name: str) -> Path:
        return self.folder / (PREFIX + name)

    def _shim(self) -> Any:
        if self.keys is None:
            self.keys = piano_keys.Win32()
        return self.keys

    def process(self) -> int:
        pids = self._pids()
        if len(pids) != 1:
            raise Problem("FL_NOT_SINGLE", f"exactly one FL Studio must be running, found {len(pids)}")
        if self._titles(pids[0], dialogs_only=True):
            raise Problem("DIALOG_OPEN", "FL shows a dialog and waits for the user; close it first")
        return pids[0]

    def answer(self, job_id: str) -> dict | None:
        try:
            data = json.loads(self.file(f"result-{job_id}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):      # not there yet, or half written
            return None
        return data if isinstance(data, dict) and data.get("id") == job_id else None

    def run(self, pid: int, job: dict, on_target: Callable[[], bool], sleep: Callable[[float], None] = time.sleep,
            menu: bool = False) -> dict | None:
        """Start the job once, from the menu or with the shortcut. Its answer; None when the script took the job and did not answer; {"not_run": True} when
        the job was withdrawn before any script took it (it can then never run). The file is idle again afterwards."""
        keys = self._shim()
        windows = keys.piano_roll_windows(pid)
        if len(windows) != 1:
            raise Problem("PIANO_ROLL_WINDOW", f"one Piano Roll window is needed, found {len(windows)}")
        rows = self.menu_entries(pid) if menu else 0
        waited = 0.0
        while keys.foreground_pid() == pid and keys.idle_seconds() < USER_PAUSE_S:
            if waited >= 5:
                raise Problem("USER_BUSY", "the user is working in FL at this moment; nothing was sent")
            sleep(0.1)
            waited += 0.1
        if not keys.responds(windows[0]):
            raise Problem("FL_NOT_RESPONDING", "FL does not answer at the moment; nothing was sent")
        if not on_target():           # the last look before the job exists
            raise Problem("TARGET_CHANGED", "another channel or pattern is shown than the one asked for; nothing was sent")
        self.write({**job, "until": time.time() + 3 * RUN_WAIT_S})      # never runs later, even if this program dies now
        refused = None
        try:
            def done() -> bool:
                return self.answer(job["id"]) is not None
            if menu:
                keys.run_from_menu(windows[0], pid, rows, done, RUN_WAIT_S, sleep)
            else:
                keys.press(windows[0], pid, done, RUN_WAIT_S, sleep)
        except piano_keys.KeyRefused as exc:
            refused = exc
        finally:
            withdrawn = self._withdraw(job["id"])
            try:
                self.write(None)       # a late or a second press now does nothing
            except OSError:
                pass                   # the job is taken or withdrawn, so it cannot run again anyway
        if withdrawn and refused:
            if menu:
                raise Problem("MENU_NOT_USED", f"nothing was run: {refused}", next_step=MENU_HELP) from refused
            raise Problem("KEY_NOT_SENT", str(refused)) from refused
        if withdrawn:
            return {"not_run": True}
        end = time.monotonic() + RUN_WAIT_S       # the script took the job; give it the time to finish
        while self.answer(job["id"]) is None and time.monotonic() < end:
            sleep(0.02)
        return self.answer(job["id"])

    def _withdraw(self, job_id: str) -> bool:
        """Take the job before the script does: whoever creates its claim file first has it."""
        try:
            self.file(f"claim-{job_id}").open("x").close()
            return True
        except FileExistsError:
            return False

    def tidy(self) -> None:
        old = time.time() - 60       # a claim stays until its job has long expired
        for path in [*self.folder.glob(PREFIX + "result-*.json"), *self.folder.glob(PREFIX + "claim-*")]:
            try:
                if "claim-" not in path.name or path.stat().st_mtime < old:
                    path.unlink(missing_ok=True)
            except OSError:
                pass                 # a file that is held for a moment goes with the next call


def default_desk() -> Desk:
    return Desk(install.user_data_dir() / "Settings" / FOLDER_NAME, others=(install.user_data_dir().parent / "Downloads" / FOLDER_NAME,))


# ---------------------------------------------------------------- the operation

def _edit(args: dict, session: str, expected: dict, writer: Any, desk: Desk, sleep: Callable[[float], None]) -> dict:
    latch = writer.latch()
    if latch is not None:
        raise Problem("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the latch with "
                      "fl_write_ack", latch_id=latch.get("latch_id"))
    if not switched_on(writer.state_dir):
        raise Problem("SHORTCUT_NOT_ALLOWED", "notes.edit presses Ctrl+Alt+Y inside FL and the owner's switch is off", next_step=TURN_ON)
    channel, pattern, only_read = args["channel"], args["pattern"], args.get("dry_run", True)
    bridge = writer.bridge
    try:
        info = _info(bridge, session)
        channels, _ = _read_channels(bridge, session)
    except _Failure as failure:
        raise Problem(failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message"))) from failure
    if _truthy(info.get("playing")) or _truthy(info.get("recording")):
        raise Problem("NOT_STOPPED", "FL is playing or recording; stop it first")
    if info.get("safe_to_edit") not in (True, 1):
        raise Problem("NOT_SAFE_TO_EDIT", "FL does not report the project as safe to edit")
    target = _row(channels, channel)
    if target is None:
        raise Problem("CHANNEL_NOT_FOUND", f"channel {channel} is not in the channel rack")
    if target.get("channel_fingerprint") != expected["channel_fingerprint"]:
        raise Problem("STALE_EXPECTATION", "another channel is at this index than the one the caller observed")
    pid = desk.process()
    desk.write(None)

    shown = writer.write("creative.prepare_piano_roll", {"channel": channel, "pattern": pattern, "index_scope": "global"}, session, None,
                         tool="fl_patterns")
    if not shown.get("ok"):
        raise Problem("PIANO_ROLL_NOT_SHOWN", f"the Piano Roll could not be opened there ({shown.get('code') or shown.get('outcome')})")
    if not only_read and not (shown.get("preread") or {}).get("verified_writes_enabled"):
        raise Problem("WRITE_MODE_OFF", "turn the write mode on with fl_write_mode first")

    def on_target() -> bool:
        try:
            answer = bridge.read("creative.piano_roll_target", {})
            row = _row(_read_channels(bridge, session)[0], channel) or {}
        except (midi.BridgeError, _Failure):
            return False
        if row.get("channel_fingerprint") != expected["channel_fingerprint"]:
            return False
        seen = answer.get("result") or {}
        return ((answer.get("session") or {}).get("session_fingerprint") == session and seen.get("channel_indices") == [channel]
                and seen.get("pattern_number") == pattern)

    def run(edit: dict | None, expected_rows: list | None, menu: bool = False) -> dict:
        answer = desk.run(pid, {"id": uuid.uuid4().hex, "edit": edit, "expected": expected_rows}, on_target, sleep, menu)
        if answer is None:
            raise Problem("UNKNOWN", f"'{MENU_NAME}' started and did not finish: look at the pattern in FL", doubt=True)
        if answer.get("not_run"):
            raise Problem("SCRIPT_DID_NOT_ANSWER", f"'{MENU_NAME}' did not start, so its job was withdrawn. The shortcut starts the script "
                          "used last in FL; if that was another one, it ran instead: look at the pattern and undo it in FL if needed",
                          doubt=True, next_step=MENU_HELP)
        return answer

    def look(menu: bool = False) -> dict:
        answer = run(None, None, menu)
        if "error" in answer or not isinstance(answer.get("before"), list):
            raise Problem("SCRIPT_FAILED", str(answer.get("error")))
        if not on_target():
            raise Problem("TARGET_CHANGED", "another channel or pattern is shown than the one asked for")
        return answer

    first = look(menu=True)        # from the menu, so that the shortcut of the next runs starts this script
    rows, ppq = first["before"], first["ppq"]
    found = {"channel": channel, "pattern": pattern, "ppq": ppq, "note_count": len(rows), "notes_digest": digest(rows)}
    if len(rows) > MAX_NOTES:
        raise Problem("TOO_MANY_NOTES", f"{len(rows)} notes; notes.edit takes up to {MAX_NOTES}")
    job = plan(args, rows, ppq)
    counts = {"added": len(job["add"]), "changed": len(job["change"]), "deleted": len(job["delete"]) - len(job["change"])}
    if only_read:
        return _result(True, "read", **found, notes=readable(rows, ppq), would_be=counts,
                       note="no note was changed; pass notes_digest in expected_before and dry_run=false to apply")
    if expected.get("notes_digest") != found["notes_digest"]:
        raise Problem("STALE_EXPECTATION", "the notes are not the ones the caller observed; read them again (dry_run=true)", **found)
    if not any(counts.values()):
        raise Problem("NOTHING_TO_DO", "add, change, delete and clear are all empty")
    wanted = expected_after(rows, job)

    answer = run(job, rows)
    if "error" in answer:
        raise Problem("SCRIPT_FAILED", f"{answer['error']}; the notes may be partly changed, FL's undo takes it back", doubt=True)
    if answer.get("refused"):
        raise Problem("STALE_EXPECTATION", answer["refused"] + "; nothing was changed")
    try:
        last = look()
    except Problem as problem:
        raise Problem("NOT_VERIFIED", f"the edit ran, but it could not be read back: {problem.message}", doubt=True) from problem
    after = last["before"]
    if not same_notes(wanted, after):
        raise Problem("NOT_AS_PLANNED", "FL holds other notes than planned; look at the pattern, FL's undo takes the edit back", doubt=True,
                      notes=readable(after, ppq))
    return _result(True, "applied", verified=True, channel=channel, pattern=pattern, ppq=ppq, **counts, note_count=len(after),
                   notes_digest=digest(after), notes=readable(after, ppq), project_saved=False,
                   note="read back from FL; not saved yet (fl_save_version)")


def _bad_args(args: dict) -> tuple[str, str] | None:
    for name in ("add", "change", "delete"):
        for n, item in enumerate(args.get(name) or []):
            path = f"{name}[{n}]"
            must, may = {"key", "beat"}, {"all"}
            if name == "add":
                must, may = {"key", "beat", "length_beats"}, {"velocity", "pan", "slide", "muted"}
            elif name == "change":
                must = must | {"set"}
            if not isinstance(item, dict) or not must <= set(item) or set(item) - must - may:
                return path, f"must be an object with {', '.join(sorted(must))}; allowed besides: {', '.join(sorted(may))}"
            if "all" in item and not isinstance(item["all"], bool):
                return f"{path}.all", "must be true or false"
            values = [(path, {k: v for k, v in item.items() if k in SETTABLE})]
            if name == "change":
                if not isinstance(item["set"], dict) or not item["set"] or set(item["set"]) - set(SETTABLE):
                    return f"{path}.set", f"must name what to change: {', '.join(SETTABLE)}"
                values.append((f"{path}.set", item["set"]))
            for where, group in values:
                for key, value in group.items():
                    kind, low, high = SETTABLE[key]
                    number = isinstance(value, (int, float)) and not isinstance(value, bool)
                    good = isinstance(value, bool) if kind is bool else number and (kind is float or isinstance(value, int)) \
                        and low <= value <= high and (key != "length_beats" or value > 0)
                    if not good:
                        return f"{where}.{key}", "must be true or false" if kind is bool else f"must be a {kind.__name__} from {low} to {high}"
    if sum(len(args.get(name) or []) for name in ("add", "change", "delete")) > MAX_EDITS:
        return "args", f"at most {MAX_EDITS} notes in one call"
    return None


def call(args: Any, session_fingerprint: Any, expected_before: Any, writer: Any, *, desk: Desk | None = None,
         sleep: Callable[[float], None] = time.sleep) -> dict:
    """``fl_set("notes.edit", args, session, expected_before)``."""
    def refused(code: str, message: str, **extra: Any) -> dict:
        return _result(False, "refused", code=code, message=message, **extra)
    try:
        registry.select_route(OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session_fingerprint, str) or not session_fingerprint:
        return refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    needed = {"channel_fingerprint"} if args.get("dry_run", True) else {"channel_fingerprint", "notes_digest"}
    if not isinstance(expected_before, dict) or not needed <= set(expected_before) <= {"channel_fingerprint", "notes_digest"} \
            or not all(isinstance(v, str) and v for v in expected_before.values()):
        return refused("GUARD_MISSING", "expected_before: must be {channel_fingerprint, notes_digest}; notes_digest comes from a call "
                       "with dry_run=true, which itself needs only channel_fingerprint")
    spec = next(op.args for op in registry.operations() if op.name == OPERATION)
    violation = argspec.validate_args(args, spec) or _bad_args(args)
    if violation:
        return refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    if desk is None and not piano_keys.available():
        return refused("NOT_ON_THIS_SYSTEM", "notes.edit works on Windows only")
    try:
        with writer.mutation():
            desk = desk or default_desk()
            try:
                receipt = _edit(args, session_fingerprint, expected_before, writer, desk, sleep)
            except Problem as problem:
                receipt = _result(False, "unknown" if problem.doubt else "refused", code=problem.code, message=problem.message,
                                  **problem.extra)
            except _Failure as failure:
                receipt = refused(failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
            except Exception as exc:  # noqa: BLE001 - an unforeseen failure after a key is a doubt, never a silent refusal
                receipt = _result(False, "unknown", code="UNEXPECTED", message=f"{type(exc).__name__}: {exc}")
            log = {k: v for k, v in receipt.items() if k != "notes"}
            if receipt["outcome"] == "unknown":       # first of all: nothing below may lose the doubt
                receipt["latch_id"] = writer.latch_now(log, receipt["message"])["latch_id"]
            desk.tidy()
            writer.record({**log, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "session_fingerprint": session_fingerprint,
                           "args": args})
            return receipt
    except MutationBusy as exc:
        return refused("BUSY", f"another mutation is in progress: {exc}")
