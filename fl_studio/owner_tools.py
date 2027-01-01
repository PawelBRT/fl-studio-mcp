"""What the buttons of the page "Tools" do, without a window and without an assistant.

``python -m fl_studio.owner_tools`` is a process of its own for one action: one JSON request on stdin, one JSON answer on stdout.
So the window loads no sound libraries, the MIDI port is free again at once, and a second line (or the end) of stdin means "Stop".
The work is done by the same functions the assistant's tools use (``fl_studio.tools``): same guards, lock, latch and log. The owner's
pause does not apply here (``registry.OWNER_OFF`` is set only by the server): a click is the owner's own decision."""
from __future__ import annotations

import contextlib
import contextvars
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import my_buttons, setups, song_steps

ROOT = Path(__file__).resolve().parents[1]
SAFE_PEAK_DBTP = -1.0                                 # true peak above this can distort after conversion to MP3 or AAC
QUIET_LUFS, LOUD_LUFS = -20.0, -7.0
PLACES = 8
FOUND, HEARD_S = 100, 20                               # rows of one search; seconds of a sample one hears


class Failed(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code, self.message = code, message


class Refused(Exception):
    """A step that ended without success; ``answer`` is what it said."""
    def __init__(self, answer: dict):
        super().__init__(str(answer.get("code")))
        self.answer = answer


def _read(tools: Any, scope: str, args: dict | None = None) -> dict:
    answer = tools.fl_state(scope, args, None)
    if not answer.get("ok"):                             # a read leaves no doubt, whatever its outcome is called
        code = str(answer.get("code"))
        raise Failed(code if code in ("NO_ROUTE", "BUSY") else "BRIDGE", f"{code}: {answer.get('message')}")
    return answer["result"]


def _failure(answer: dict) -> dict:
    return {"ok": False, "code": str(answer.get("code") or "FAILED"), "outcome": answer.get("outcome"),
            "latch_id": answer.get("latch_id"), "message": str(answer.get("message") or "")[:400]}


# ------------------------------------------------------------------ looking, never writing

def look(tools: Any) -> dict:
    """The open project as the page needs it: session, file name, length, Song mode and the mixer tracks."""
    session = _read(tools, "connection").get("session_fingerprint")
    project, mixer = _read(tools, "project"), _read(tools, "mixer")
    if _read(tools, "connection").get("session_fingerprint") != session:
        raise Failed("SESSION_CHANGED")
    tracks = []
    for row in mixer.get("tracks", []):
        number = row.get("index", row.get("track"))
        if isinstance(number, int) and number > 0:
            tracks.append({"number": number, "name": str(row.get("name") or ""),
                           "effects": [str(plugin.get("name") or "") for plugin in row.get("plugins") or []]})
    master = next((row for row in mixer.get("tracks", []) if row.get("index") == 0), None)
    length = project.get("song_length_ms")
    seen = tools.fl_window.open_file() or {}
    return {"ok": True, "session": session, "file": seen.get("file"), "tracks": tracks, "free": _free(tools, mixer),
            "master": {"number": 0, "name": str(master.get("name") or ""),
                       "effects": [str(plugin.get("name") or "") for plugin in master.get("plugins") or []]} if master else None, "song_mode": project.get("loop_mode") == 1,
            "playing": bool(project.get("playing") or project.get("recording")),
            "seconds": float(length) / 1000.0 if isinstance(length, (int, float)) and length > 0 else None}


def _free(tools: Any, mixer: dict) -> dict | None:
    """An untouched mixer track, a place for a new sound: the first one after the used ones, else the first gap between them."""
    return next(iter(_frees(tools, mixer, 1)), None)


def _frees(tools: Any, mixer: dict, wanted: int) -> list[dict]:
    found: list[dict] = []
    used = {row["index"] for row in mixer.get("tracks", []) if isinstance(row.get("index"), int)}
    last, count = max(used, default=0), int(mixer.get("track_count") or 0) - 1       # the last one is FL's "Current"
    for number in [*range(last + 1, count), *(n for n in range(1, min(last, count)) if n not in used)][:wanted + 7]:
        answer = tools.fl_state("mixer_track", {"track": number}, None)
        row = answer.get("result") or {}
        if answer.get("ok") and setups.untouched(row) and re.fullmatch(r"Insert \d+", str(row.get("name"))):
            found.append({"number": number, "name": row["name"]})
    return found[:wanted]


# ------------------------------------------------------------------ one change, write mode as it was before

_ASSISTANT: contextvars.ContextVar[bool] = contextvars.ContextVar("assistant", default=False)


@contextlib.contextmanager
def assistant():
    """Inside it a change is the assistant's: it is logged as such and needs write mode, which only the user's request turns on."""
    token = _ASSISTANT.set(True)
    try:
        yield
    finally:
        _ASSISTANT.reset(token)


def writing(tools: Any, session: str, work: Callable[[], dict]) -> dict:
    """``work`` with write mode on, inside the one lock of all changes; afterwards write mode is what it was."""
    from .write import MutationBusy

    writer = tools._get_default_writer()
    if not _ASSISTANT.get():
        writer.by = "owner"
    try:
        with writer.mutation():
            was_on, back = _read(tools, "connection").get("verified_writes_enabled") is True, True
            if _ASSISTANT.get() and not was_on:
                return {"ok": False, "code": "WRITE_MODE_OFF", "outcome": "refused", "latch_id": None, "message": "turn fl_write_mode on first"}
            turned = {"ok": True} if was_on else tools.fl_write_mode(True, session)
            if not turned.get("ok") and turned.get("outcome") == "refused":
                return _failure(turned)                  # nothing was sent
            try:
                answer = work() if turned.get("ok") else _failure(turned)
            except Exception as exc:  # noqa: BLE001 - FL may have taken a part of it, so it is a doubt
                _log(exc)
                answer = {"ok": False, "code": "UNEXPECTED", "outcome": "unknown", "message": type(exc).__name__}
            finally:
                back = was_on or _mode_off(tools, session)
            latch = writer.latch()                       # whoever set it: the owner has to see it
            if latch and not answer.get("latch_id"):
                answer["latch_id"] = latch.get("latch_id")
            return {**answer, **({} if back else {"write_mode_left_on": True})}
    except MutationBusy:
        return {"ok": False, "code": "BUSY", "outcome": "refused", "latch_id": None, "message": ""}


def _mode_off(tools: Any, session: str) -> bool:
    """Once more only after a plain refusal because another project is open by now. False is said in the answer."""
    with contextlib.suppress(Exception):
        first = tools.fl_write_mode(False, session)
        if first.get("ok") or first.get("outcome") != "refused":
            return bool(first.get("ok"))
        now = _read(tools, "connection").get("session_fingerprint")
        return now != session and bool(tools.fl_write_mode(False, now).get("ok"))
    return False


def _log(exc: BaseException) -> None:
    from .control import store
    with contextlib.suppress(Exception):
        store.Store(ROOT).log_error(exc)


def _finished(answer: dict, **extra: Any) -> dict:
    if not answer.get("ok"):
        return _failure(answer)
    return {"ok": True, "verified": answer.get("verified"), **extra}


def _ducks(tools: Any, source: dict, target: dict) -> bool:
    """A sidechain is there already: the silent send of the source and a limiter on the target."""
    rows = [_read(tools, "mixer_track", {"track": track["number"]}) for track in (source, target)]
    if [row.get("name") for row in rows] != [source["name"], target["name"]]:
        raise Failed("STALE_EXPECTATION")
    return any(route.get("to") == target["number"] and route.get("level") == 0 for route in rows[0].get("routes") or []) \
        and any(str(plugin.get("name")).casefold() == "fruity limiter" for plugin in rows[1].get("plugins") or [])


def sidechain(tools: Any, request: dict) -> dict:
    session = request["session"]
    args = {"source": request["source"], "track": request["track"], "strength": request["strength"]}
    names = {"source_name": request["source_name"], "track_name": request["track_name"]}
    return writing(tools, session, lambda: _finished(tools.fl_set("sidechain.add", args, session, names)))


def save(tools: Any, request: dict) -> dict:
    session = request["session"]

    def work() -> dict:
        answer = tools.fl_save_version(session)
        name = answer.get("saved_as")
        return _finished(answer, saved_as=Path(name).name if isinstance(name, str) else None)

    return writing(tools, session, work)


def insert(tools: Any, request: dict) -> dict:
    """A found sound into the open project: a preset as a new channel or effect, a sample as a new Sampler channel."""
    session, names = request["session"], {"track_name": request["track_name"]}
    if request["what"] == "sample":
        operation, args = "sample.add", {"sample": request["id"], "track": request["track"], **({"fit": True} if request.get("fit") else {})}
    else:
        operation, args = "plugin.add", {"preset": request["id"], "track": request["track"]}
    answer = writing(tools, session, lambda: _finished(tools.fl_set(operation, args, session, names)))
    if answer.get("ok"):                                 # FL names a mixer track after its first sound: the page needs the new names
        with contextlib.suppress(Exception):
            answer["seen"] = look(tools)
    return answer


def setup_put(tools: Any, request: dict) -> dict:
    """A mixer setup into the open project, live. ``done`` in a refusal: that many changes are already in it."""
    def work() -> dict:
        answer = setups.put(tools, request["session"], request["setup"], request["way"], request["tracks"], request["free"], plain=request.get("plain") is True)
        return answer if answer["ok"] else {**_failure(answer), "done": answer["done"]}

    answer = writing(tools, request["session"], work)
    if answer.get("ok"):
        with contextlib.suppress(Exception):
            answer["seen"] = look(tools)
    return answer


def _there(tools: Any, session: str) -> dict:
    """Nothing has to be sent; true only for the project that was meant."""
    if _read(tools, "connection").get("session_fingerprint") != session:
        raise Failed("SESSION_CHANGED")
    return {"ok": True}


def set_value(tools: Any, request: dict) -> dict:
    """Level, pan or width of one mixer track; nothing is sent when it is there already."""
    session, number, what, value = request["session"], request["track"], request["what"], float(request["value"])
    operation, key, field = {"level_db": ("mixer.volume_db", "volume_db", "volume_db"), "pan": ("mixer.pan", "value", "pan"),
                             "width": ("mixer.stereo_separation", "stereo_separation", "stereo_separation")}[what]

    row = _read(tools, "mixer_track", {"track": number})
    if row.get("name") != request["track_name"]:
        raise Failed("STALE_EXPECTATION")
    now = row.get(field)
    if isinstance(now, (int, float)) and abs(now - value) < (0.1 if what == "level_db" else 0.005):
        return _there(tools, session)
    before = {"mixer_target": setups._target(row, number), ("volume_db" if what == "level_db" else "value"): now}
    args = {"track": number, key: value, **({"allow_master": True} if number == 0 else {})}
    return writing(tools, session, lambda: _finished(tools.fl_set(operation, args, session, before)))


MAXIMIZER = "factory_presets/Effects/Emphasizer/Default"


def loudness(tools: Any, request: dict) -> dict:
    """The Master to a loudness, through the Emphasizer on it, which is added when none is there. Plays the middle of the song a few times."""
    def maximizers() -> tuple[str, list[dict]]:
        row = _read(tools, "mixer_track", {"track": 0})
        return str(row.get("name") or ""), [plugin for plugin in row.get("plugins") or [] if str(plugin.get("name")).casefold() == "emphasizer"]

    name, found = maximizers()
    if len(found) > 1:
        raise Failed("NO_MAXIMIZER", "there is more than one Emphasizer on the Master")
    added = not found
    if added:
        put = insert(tools, {"session": request["session"], "what": "effect", "id": MAXIMIZER, "track": 0, "track_name": name})
        if not put.get("ok"):
            return put
    try:
        found = maximizers()[1] if added else found
        if len(found) != 1:
            raise Failed("NO_MAXIMIZER", "the Emphasizer does not stand on the Master")
        about = _read(tools, "plugin_params", {"target_kind": "mixer_effect", "track": 0, "slot": found[0]["slot"], "limit": 1})
    except Failed as failed:                             # the effect that was just added stays
        return {"ok": False, "done": added, "code": failed.code, "outcome": "refused", "latch_id": None, "message": failed.message[:400]}
    args = {"slot": found[0]["slot"], "position": 0.5, "target_lufs": float(request["lufs"]), "max_gain_db": 12.0, "max_steps": 4}

    def work() -> dict:
        told = tools.fl_set("master.loudness", args, request["session"], {"target_fingerprint": about["target_fingerprint"]})
        heard = (told.get("kept") or (told.get("passes") or [{}])[0]).get("lufs")
        short = heard is not None and told.get("ok") and heard < args["target_lufs"] - 1
        return _finished(told, **({"quieter": {"lufs": args["target_lufs"], "heard": heard}} if short else {}))

    answer = writing(tools, request["session"], work)
    return answer if answer.get("ok") or not added else {**answer, "done": True}


def form(tools: Any, request: dict) -> dict:
    """The sections of a song as markers over the playlist, from its first bar."""
    session, sections = request["session"], request["sections"]
    there = list(_read(tools, "markers").get("names") or [])
    if there == [row["name"] for row in sections]:       # FL tells the names only, not where they stand
        return _there(tools, session)
    if there:
        raise Failed("MARKERS_THERE", "the playlist has other markers already")
    a_bar, at, markers = int(_read(tools, "project")["pulses_per_bar"]), 0, []
    for row in sections:
        markers.append({"time_ticks": at, "name": row["name"]})
        at += row["bars"] * a_bar
    return writing(tools, session, lambda: _finished(tools.fl_patterns("arrangement.add_markers", {"markers": markers}, session)))


def _open_path(tools: Any, name: Any, root: Path) -> str:
    """Where the version that FL has just saved lies; FL tells only its name."""
    found = [path for path in (root / "projects").rglob("*.flp") if path.name == name and time.time() - path.stat().st_mtime < 120] if name else []
    if len(found) != 1:
        raise Failed("PROJECT_ELSEWHERE", "the open project does not lie in the folder 'projects' of this program")
    return found[0].relative_to(root).as_posix()


FLAT_Q = 31 / 1024                                     # measured: FL's own 0.165 lifts the sound at the cutoff by 7 dB; the knob moves in 1/1024
FILTER, FILTER_NAME, FREQUENCY = "factory_presets/Effects/Fruity Free Filter/Default", "Fruity Free Filter", 1
LIMITERS = {"Emphasizer", "Fruity Limiter", "Maximus", "Fruity Soft Clipper"}      # they end the chain of the Master


def _filter(tools: Any, session: str, track: dict, of: str) -> int:
    """A Fruity Free Filter on the track that lets everything through until its curve moves it; its slot."""
    def slots() -> set[int]:
        return {plugin["slot"] for plugin in _read(tools, "mixer_track", {"track": track["number"]}).get("plugins") or [] if plugin.get("name") == FILTER_NAME}

    def checked(answer: dict) -> None:
        if not answer.get("ok"):
            raise Refused(answer)

    def knobs() -> tuple[dict, dict]:
        about = _read(tools, "plugin_params", {**target, "limit": 8})
        return about, {row["name"]: row for row in about["params"]}

    def turn(operation: str, args: dict, before: dict) -> None:
        checked(writing(tools, session, lambda: _finished(tools.fl_set(operation, {**target, **args, **({"allow_master": True} if track["number"] == 0 else {})}, session, before))))

    there = slots()
    checked(insert(tools, {"session": session, "what": "effect", "id": FILTER, "track": track["number"], "track_name": track["name"]}))
    new = slots() - there
    if len(new) != 1:
        raise Failed("FILTER_MISSING", "the filter does not stand on the track")
    target = {"target_kind": "mixer_effect", "track": track["number"], "slot": new.pop()}
    about, rows = knobs()
    if of == "high_pass":
        turn("plugin.param_option", {"param": 0, "option": "High pass", "steps": 7},
             {"target_fingerprint": about["target_fingerprint"], "parameter_name": "Type", "display_text": rows["Type"]["display"]})
        about, rows = knobs()
    for index, name, value in ((FREQUENCY, "Frequency", song_steps.OF[of]), (2, "Q", FLAT_Q)):
        turn("plugin.param", {"index": index, "value": value},
             {"target_fingerprint": about["target_fingerprint"], "parameter_name": name, "normalized_value": rows[name]["value"]})
    return target["slot"]


def _before_limiter(in_file: Any, filters: dict[int, int], curves: list[dict]) -> list[dict]:
    """A new filter on the Master stands behind the limiter there and its resonance goes over 0 dB (+1.1 dB measured): the moves, swap
    after swap, that put it in front of the first one. ``filters`` is changed to the new slots. Effects with automation stay."""
    chain = {row["slot"]: row["plugin"] for row in next((row["slots"] for row in in_file.mixer_info()["inserts"] if row["insert"] == 0), [])}
    first = next((slot for slot in sorted(chain) if chain[slot] in LIMITERS), None)
    moves: list[dict] = []
    if first is None:
        return moves
    for at in sorted((at for at in filters if curves[at]["track"]["number"] == 0), key=filters.get):
        way = [slot for slot in sorted(chain) if first <= slot <= filters[at]]
        if len(way) < 2 or chain[way[-1]] != FILTER_NAME or any(found for slot in way for found in in_file.mixer_automation_targets(0, fx_slot=slot)):
            continue
        for left, right in zip(way[-2::-1], way[:0:-1]):
            moves.append({"action": "move", "insert": 0, "expected_insert_name": in_file.mixer_insert_name(0), "from_slot": right, "to_slot": left,
                          "expected_plugin": chain[right], "swap": True, "expected_to_plugin": chain[left], "allow_master": True})
            chain[left], chain[right] = chain[right], chain[left]
        filters[at], first = way[0], way[1]
    return moves


def _patterns(tools: Any, a_bar: int, ppq: int) -> list[dict]:
    """Name and whole bars of every pattern; FL tells the length in sixteenths."""
    return [{"number": row["pattern"], "name": str(row["name"]), "bars": max(1, math.ceil(int(row["length"]) * ppq / 4 / a_bar))}
            for row in _read(tools, "patterns")["patterns"]]


def song(tools: Any, request: dict, root: Path | None = None) -> dict:
    """The steps ``lay``, ``curve`` and ``fade`` together. FL takes them only from a file, so the project is saved as a new version and loaded
    once; that is why they stand at the end of a pad. ``at_bar``: instead of the playhead for ``{"here": true}``."""
    session, steps, root, done = request["session"], request["steps"], root or ROOT, False
    curves = [step for step in steps if step["do"] in ("curve", "fade")]

    def clip_name(step: dict) -> str:
        label = "Fade" if step["do"] == "fade" else song_steps.LABEL[step["of"]]
        return f"{label} {step['track']['name'] or step['track']['number']}"[:64].strip()

    # ---- everything that can be seen in FL, before the first change
    project = _read(tools, "project")
    a_bar, ppq = int(project["pulses_per_bar"]), int(project["ppq"])
    names, wanted = {str(row["name"]).casefold() for row in _read(tools, "channels")["channels"]}, [clip_name(step).casefold() for step in curves]
    if len(set(wanted)) != len(wanted) or names & set(wanted):
        raise Failed("CURVE_THERE", "the track has such a curve already")
    marked = [next(iter(step["at"].values())) for step in steps if set(step.get("at", ())) & {"before", "from"}]
    if marked:                                           # the names only; where they stand is in the file
        seen = [(at, str(name)) for at, name in enumerate(_read(tools, "markers").get("names") or [])]
        for name in marked:
            song_steps.places({"at": {"from": name}, "bars": 0}, seen, len(seen), 0)
    here = None
    if any("here" in step.get("at", ()) for step in steps):
        if request.get("at_bar") is None and project.get("loop_mode") != 1:
            raise Failed("NOT_SONG_MODE")
        here = request["at_bar"] - 1 if request.get("at_bar") is not None else int(project["song_pos_ticks"]) // a_bar
    levels = {}
    for step in curves:
        number = step["track"]["number"]
        row = _read(tools, "mixer_track", {"track": number})
        if row.get("name") != step["track"]["name"]:
            raise Failed("STALE_EXPECTATION")
        levels[number] = float(row["volume"])
        if step.get("of", "level") == "level" and levels[number] > 0.8001:
            raise Failed("LEVEL_TOO_HIGH", "the track is louder than 0 dB")
    patterns = _patterns(tools, a_bar, ppq) if any(step["do"] == "lay" for step in steps) else []

    def work(filters: dict[int, int]) -> dict:
        nonlocal done
        saved = tools.fl_save_version(session)
        if not saved.get("ok"):
            return _failure(saved)
        done = True
        path = _open_path(tools, saved.get("saved_as"), root)
        in_file = setups._project(root / path)
        there = in_file.playlist()
        song_end = max((clip.position + clip.length for clip in there), default=0)       # FL's own length goes on to the last marker
        bars, highest = math.ceil(song_end / a_bar), max((clip.track + 1 for clip in there), default=0)
        edit: dict[str, Any] = {"project_flp": path, "allow_reload": True}      # the user has asked for this pad
        for step in steps:
            if step["do"] != "lay":
                continue
            if any(clip.pattern is None for clip in there):
                raise Failed("OTHER_CLIPS", "the playlist holds audio or automation clips")
            lanes: dict[int, int] = {}
            for clip in sorted(there, key=lambda clip: clip.position):
                lanes.setdefault(clip.pattern, clip.track + 1)
            full = {number for number, notes in in_file.patterns().items() if notes}
            clips, bars = song_steps.layout(step["sections"], [row for row in patterns if row["number"] in full], lanes, my_buttons.WORDS)
            highest = max(highest, *(clip["track"] for clip in clips))      # the old clips still stand there when the curves are made
            if sorted((clip["pattern"], clip["track"], (clip["bar_start"] - 1) * a_bar, clip["bars"] * a_bar) for clip in clips) \
                    != sorted((clip.pattern, clip.track + 1, clip.position, clip.length) for clip in there):
                edit |= {"clips": clips, "replace_playlist": True}
        markers = [(row["ticks"] // a_bar, row["name"]) for row in in_file.markers() if row.get("name") and row["ticks"] % a_bar == 0]
        if moves := _before_limiter(in_file, filters, curves):
            edit["mixer_fx_slots"] = moves
        rows = []
        for at, step in enumerate(curves):
            number, name = step["track"]["number"], in_file.mixer_insert_name(step["track"]["number"])
            if name is None or name and name != step["track"]["name"]:
                raise Failed("STALE_EXPECTATION")
            level, of = round(min(levels[number], 0.8), 4), step.get("of", "level")
            if step["do"] == "fade":
                up, down = step["in"], step["out"]
                if not bars or bars < up + down:
                    raise Failed("SONG_TOO_SHORT", f"the song has {bars} bars")
                segments = [*([(0, up, [[0, 0], [1, 1]], "once")] if up else []), *([(bars - down, down, [[0, 1], [1, 0]], "once")] if down else [])]
            else:
                length = bars if "whole" in step["at"] else step["bars"]
                segments = [(start, length, step["points"], step["repeat"]) for start in song_steps.places({**step, "bars": length}, markers, bars, here or 0)]
                if not bars:
                    raise Failed("SONG_TOO_SHORT", "the song has 0 bars")
            points = song_steps.line(segments, bars, song_steps.OF[of], a_bar / ppq)
            if of == "level":
                points = [{**point, "value": round(point["value"] * level, 4)} for point in points]
            target = {"insert": number, "expected_insert_name": name}
            target |= {"kind": "mixer_volume"} if of == "level" else {"kind": "mixer_fx_param", "slot": filters[at], "expected_plugin": FILTER_NAME, "param_index": FREQUENCY}
            rows.append({"name": clip_name(step), "target": target, "points": points, "track": highest + 1 + at, "bar_start": 1, "bars": bars,
                         **({"allow_master": True} if number == 0 else {})})
        if rows:
            edit["new_automation_clips"] = rows
        if len(edit) == 2:                               # the patterns lie like that already
            return {"ok": True}
        looked = tools.fl_edit_project({**edit, "dry_run": True}, session)
        return _finished(tools.fl_edit_project({**edit, "dry_run": False}, session)) if looked.get("ok") else _failure(looked)

    def guarded() -> dict:
        try:
            return work(filters)
        except (Failed, setups.SetupError) as failed:
            return _failure({"code": failed.code, "outcome": "refused", "message": failed.message})

    try:
        filters = {}
        for at, step in enumerate(curves):
            if step.get("of", "level") != "level":
                done = True                              # also a filter that stopped half way is in the project
                filters[at] = _filter(tools, session, step["track"], step["of"])
        answer = writing(tools, session, guarded)
    except Refused as refused:
        answer = refused.answer
    except (Failed, setups.SetupError) as failed:
        answer = _failure({"code": failed.code, "outcome": "refused", "message": failed.message})
    return answer if answer.get("ok") or not done else {**answer, "done": True}


def press(tools: Any, request: dict, stop: threading.Event) -> dict:
    """One of the owner's buttons, step after step, each with its own guards. It ends at the first step that is not done.

    ``places``: which track of this project each name of the button means, as the owner agreed to it. ``done`` in a refusal:
    a part is in the project."""
    if request["name"] == my_buttons.GROUP:
        steps, places = my_buttons.grouped(request["groups"], request["plain"])
        button, request = {"steps": steps}, {**request, "places": places}
    else:
        button = my_buttons.get(request["name"])
        if button["sha"] != request["sha"]:
            raise Failed("BUTTON_CHANGED")
        button["steps"] = my_buttons.without(button["steps"], request.get("skipped", []))
    for step in button["steps"]:
        if step["do"] == "setup":
            setups.get(step["setup"])                    # refused before the first change, not in the middle
    session, places, seen = request["session"], request["places"], request.get("looked") or look(tools)
    if seen["session"] != session:
        raise Failed("SESSION_CHANGED")
    if seen["playing"]:
        raise Failed("NOT_STOPPED")
    now = {row["number"]: row["name"] for row in [*seen["tracks"], seen["master"]] if row}
    if set(places) != set(my_buttons.names(button["steps"])) or any(now.get(row["number"]) != row["name"] for row in places.values()):
        raise Failed("STALE_EXPECTATION")
    if request["name"] == my_buttons.GROUP:              # all groups are looked at before the first one is made
        plans = [my_buttons.setup_plan(step, seen["tracks"], [places[ref["name"]] for ref in step["tracks"]]) for step in button["steps"]]
        new = sum(not plan["there"] for plan in plans)
        free = _frees(tools, _read(tools, "mixer"), new) if new else []
        if len(free) < new:
            raise Failed("NO_FREE_INSERT")
        for step, plan in zip(button["steps"], plans):
            checked = setups.put(tools, session, step["setup"], step["way"], plan["tracks"], plan["there"] or free.pop(0), plain=True, only_look=True)
            if not checked["ok"]:
                raise Failed(str(checked.get("code")), str(checked.get("message")))
    if any(step["do"] == "lay" for step in button["steps"]):       # a song without a pattern for a part is refused before its markers are made
        project = _read(tools, "project")
        patterns = _patterns(tools, int(project["pulses_per_bar"]), int(project["ppq"]))
        for step in button["steps"]:
            if step["do"] == "lay":
                song_steps.layout(step["sections"], patterns, {}, my_buttons.WORDS)
    made: dict[int, int] = {}
    sent_any, short = False, {}
    total = len(button["steps"])

    def track(ref: dict) -> dict:
        if "free" in ref:
            return seen["free"]
        number = 0 if "master" in ref else made[ref["made"]] if "made" in ref else places[ref["name"]]["number"]
        return {"number": number, "name": now[number]}

    def ended(answer: dict, at: int) -> dict:
        return {**answer, "ok": False, "done": bool(sent_any or answer.get("done")), "step": at + 1, "steps": total}

    for at, step in enumerate(button["steps"]):
        try:
            if stop.is_set():
                raise Failed("STOPPED")
            sent, changed = {"session": session}, None
            plan = my_buttons.setup_plan(step, [*seen["tracks"], *([seen["master"]] if seen["master"] else [])], [track(ref) for ref in step["tracks"]]) if step["do"] == "setup" else {}
            if my_buttons.makes(step) and not plan.get("there") and not seen["free"]:
                raise Failed("NO_FREE_INSERT")
            if step["do"] == "sound":
                changed = track(step["track"])
                answer = insert(tools, {**sent, "what": step["what"], "id": step["id"], "fit": step["fit"], "track": changed["number"],
                                        "track_name": changed["name"]})
            elif step["do"] == "setup":
                changed = plan["there"] or seen["free"] if my_buttons.makes(step) else None
                answer = setup_put(tools, {**sent, "setup": step["setup"], "way": step["way"], "tracks": plan["tracks"], "free": changed,
                                           **({"plain": True} if step.get("plain") else {})}) \
                    if plan["tracks"] else {"ok": True}                  # the effects are on all of them already
            elif step["do"] == "sidechain":
                source, target = track(step["source"]), track(step["track"])
                answer = _there(tools, session) if _ducks(tools, source, target) else sidechain(
                    tools, {**sent, "source": source["number"], "source_name": source["name"], "track": target["number"],
                            "track_name": target["name"], "strength": step["strength"]})
            elif step["do"] == "set":
                target = track(step["track"])
                answer = set_value(tools, {**sent, "what": step["what"], "value": step["value"], "track": target["number"], "track_name": target["name"]})
            elif step["do"] == "form":
                answer = form(tools, {**sent, "sections": step["sections"]})
            elif step["do"] in my_buttons.IN_FILE:       # all that is left: one version, one load
                rest = [{**later, **({"track": track(later["track"])} if "track" in later else {})} for later in button["steps"][at:]]
                answer = song(tools, {**sent, "steps": rest, "at_bar": request.get("at_bar")})
            elif step["do"] == "loudness":
                answer = loudness(tools, {**sent, "lufs": step["lufs"]})
            else:
                answer = save(tools, sent)
            if not answer.get("ok") or answer.get("write_mode_left_on"):
                return ended({**answer, "code": answer.get("code") or "STOPPED"}, at)
            sent_any = sent_any or answer != {"ok": True}
            short = {"quieter": answer["quieter"]} if answer.get("quieter") else short      # done, but not as loud as asked
            if at + 1 == total or step["do"] in my_buttons.IN_FILE:
                return {"ok": True, "steps": total, "seen": answer.get("seen"), **short}
            if step["do"] not in ("set", "form") and answer != {"ok": True}:       # a level changes no name and no effect; the same for a step that had nothing to do
                seen = answer.get("seen") or look(tools)
        except (Failed, setups.SetupError) as failed:    # the steps before it are in the project
            return ended({"code": failed.code, "outcome": "refused", "latch_id": None, "message": failed.message[:400]}, at)
        if changed:                                      # only a name this step gives is taken over; any other one stops the next step
            made[at] = number = changed["number"]
            now[number] = changed["name"]
            if step["do"] == "setup":
                now[number] = setups.get(step["setup"])["name"]
            elif step["what"] != "effect" and re.fullmatch(r"Insert \d+", changed["name"]):      # FL names it after its first sound
                now[number] = next((row["name"] for row in seen["tracks"] if row["number"] == number), changed["name"])
    raise AssertionError("a button has steps")


def acknowledge(tools: Any, request: dict) -> dict:
    """Clears exactly the latch the owner was shown."""
    writer = tools._get_default_writer()
    writer.by = "owner"
    return _finished(tools.fl_write_ack(request["latch_id"]))


# ------------------------------------------------------------------ finding a sound, FL is not asked

def find(tools: Any, request: dict) -> dict:
    """``what``: "instrument", "effect" or "sample". At most ``FOUND`` rows, and how many there are."""
    words = request["words"].split()
    if request["what"] == "sample":
        rows = _factory_samples(words) + _loopcloud_samples(tools, words) + _splice_samples(tools, words)
        return {"ok": True, "rows": rows[:FOUND], "total": len(rows)}
    answer = tools.presets({"action": "list", "query": " ".join(words), "limit": FOUND, "max_chars": 200_000,
                            "kind": "generator" if request["what"] == "instrument" else "effect"})
    if not answer.get("ok"):
        return _failure(answer)
    found = answer["result"]
    rows = [{"id": row["id"], "name": str(row.get("name") or ""), "from": str(row.get("plugin") or ""), "more": str(row.get("category") or ""),
             "bpm": None} for row in found["presets"]]
    return {"ok": True, "rows": rows, "total": found["total"]}


def _factory_samples(words: list[str]) -> list[dict]:
    from . import sample_paths
    top, rows = sample_paths.factory_root(), []
    for folder, _folders, files in os.walk(top / "Data"):
        inside = os.path.relpath(folder, top)
        for name in files:
            whole = f"{inside}\\{name}".casefold()
            if whole.endswith(".wav") and all(word.casefold() in whole for word in words):
                rows.append({"id": f"{sample_paths.FACTORY_TOKEN}\\{inside}\\{name}", "name": name[:-4], "from": "FL Studio",
                             "more": os.path.basename(folder), "bpm": None})
    return sorted(rows, key=lambda row: (row["more"].casefold(), row["name"].casefold()))


def _loopcloud_samples(tools: Any, words: list[str]) -> list[dict]:
    """Only what is on this disk; nothing when Loopcloud is not installed."""
    words = sorted(words, key=len, reverse=True)
    answer = tools.samples_find({"action": "find", "query": words[0] if words else "", "kind": "audio", "local_only": True, "limit": 50,
                                 "max_chars": 200_000})
    rows = []
    for row in (answer.get("result") or {}).get("results") or [] if answer.get("ok") else []:
        whole = " ".join([str(row.get("name")), str(row.get("pack")), *map(str, row.get("tags") or [])]).casefold()
        if str(row.get("name")).lower().endswith(".wav") and all(word.casefold() in whole for word in words):
            rows.append({"id": f"loopcloud:{row['id']}", "name": str(row["name"])[:-4], "from": "Loopcloud",
                         "more": " · ".join(str(x) for x in (row.get("pack"), row.get("key_name")) if x), "bpm": row.get("bpm") or None})
    return rows


def _splice_samples(tools: Any, words: list[str]) -> list[dict]:
    """Downloaded ones only; nothing when Splice is not installed."""
    answer = tools.samples_find({"action": "splice", "query": " ".join(words), "kind": "audio", "local_only": True, "limit": 50, "max_chars": 200_000})
    return [{"id": row["id"], "name": row["name"][:-4], "from": "Splice", "more": " · ".join(x for x in (row["pack"], row["key"]) if x),
             "bpm": row["bpm"] or None} for row in (answer.get("result") or {}).get("items") or [] if row["name"].lower().endswith(".wav")]


def hear(tools: Any, request: dict, root: Path = ROOT) -> dict:
    """The first seconds of a sample as a plain WAV with a peak of -6 dB: FL's own samples are packed, and some are very loud."""
    import io

    import numpy as np
    import soundfile as sf

    from . import sample_fit, sample_paths
    wanted = request["id"]
    try:
        if wanted.startswith(sample_fit.PREFIX):
            wanted = sample_fit.catalogue_item(wanted, tools._get_default_catalogue)["local_path"]
        path, _text = sample_paths.resolve_sample(wanted)
        packed = sample_paths.ogg_payload(path)
        with sf.SoundFile(io.BytesIO(packed) if packed else str(path)) as sound:
            rate = sound.samplerate
            data = sound.read(min(HEARD_S * rate, 20_000_000 // sound.channels), dtype="float32", always_2d=True)[:, :2]
            cut = sound.tell() < sound.frames
    except (sample_paths.SampleError, sample_fit.FitError) as exc:
        raise Failed(exc.code, exc.message) from None
    except (OSError, RuntimeError, ValueError) as exc:
        raise Failed("SAMPLE_UNREADABLE", type(exc).__name__) from None
    peak = float(np.abs(data).max()) if len(data) else 0.0
    if not peak > 0.0 or not math.isfinite(peak):
        raise Failed("SAMPLE_UNREADABLE", "nothing in it")
    data *= 0.5 / peak
    if cut:
        fade = min(rate // 2, len(data))
        data[-fade:] *= np.linspace(1.0, 0.0, fade, dtype="float32")[:, None]
    folder = root / "projects" / "_prepared" / f"hear-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}"
    folder.mkdir(parents=True)
    sf.write(str(folder / "sound.wav"), data, rate, subtype="PCM_16")
    return {"ok": True, "folder": str(folder)}


# ------------------------------------------------------------------ measuring

def marks(report: dict, live: bool) -> list[dict]:
    """One row per question, ``state`` "ok" or "look"; the window has the sentences."""
    whole = report["whole_song"]
    if whole.get("silent"):
        return [{"key": "silent", "state": "look", "values": {}}]
    rows = []

    def add(key: str, state: bool, **values: Any) -> None:
        rows.append({"key": key, "state": "ok" if state else "look", "values": values})

    loud, peak = whole.get("lufs_integrated"), whole.get("true_peak_dbtp")
    if isinstance(loud, (int, float)) and math.isfinite(loud):
        add("loud_low" if loud < QUIET_LUFS else "loud_high" if loud > LOUD_LUFS else "loud_ok", QUIET_LUFS <= loud <= LOUD_LUFS,
            value=f"{loud:.1f}")
    if isinstance(peak, (int, float)) and math.isfinite(peak):
        add("peak_ok" if peak <= SAFE_PEAK_DBTP else "peak_high", peak <= SAFE_PEAK_DBTP, value=f"{peak:.1f}")
    clipped = int(whole.get("clipped_samples") or 0)
    add("clip_none" if not clipped else "clip_some", not clipped, value=clipped)
    regions = whole.get("silent_regions") or []
    add("gap_none" if not regions else "gap_some", not regions, value=len(regions))
    low = whole.get("low_end_mono") or {}
    add("bass_ok" if low.get("mono_compatible") else "bass_wide", bool(low.get("mono_compatible")))
    if live and whole.get("gaps"):
        add("recording_gaps", False, value=int(whole["gaps"]))
    return rows


def places(report: dict) -> list[dict]:
    """Where to listen, at most ``PLACES``: seconds from the start of the song."""
    found = [{"issue": str(row.get("issue")), "start_s": float(row.get("start_s") or 0.0), "end_s": float(row.get("end_s") or 0.0)}
             for row in report.get("weak_places") or [] if row.get("section") != "whole_song"]
    joined: list[dict] = []
    for row in sorted(found, key=lambda row: (row["issue"], row["start_s"])):       # one row for sections that follow each other
        if joined and joined[-1]["issue"] == row["issue"] and row["start_s"] <= joined[-1]["end_s"] + 0.1:
            joined[-1]["end_s"] = max(joined[-1]["end_s"], row["end_s"])
        else:
            joined.append(row)
    return sorted(joined, key=lambda row: row["start_s"])[:PLACES]


def check_song(tools: Any, request: dict, stop: threading.Event) -> dict:
    from . import song_check
    session = request["session"]

    def sleep(seconds: float) -> None:
        if stop.wait(max(seconds, 0.0)):
            raise song_check._Stop("STOPPED", "stopped by the owner")

    def listen(seconds: float, play: Callable[[], None]) -> dict:
        def unless_stopped() -> None:                    # the recorder needs a moment: do not start FL after a "Stop"
            sleep(0.0)
            play()
        return tools._listen_long(seconds, unless_stopped)

    def work() -> dict:
        if stop.is_set():
            return {"ok": False, "code": "STOPPED", "outcome": "refused"}
        prepared = tools.WORKSPACE_ROOT / "projects" / "_prepared"
        before = set(prepared.glob("song-check-*"))
        try:
            answer = tools.fl_set("song.check", {}, session, None, listen=listen, sleep=sleep)
        finally:                                         # up to 200 MB that nobody asked for, also after "Stop"
            for folder in set(prepared.glob("song-check-*")) - before:
                with contextlib.suppress(OSError):       # the folder only when nothing else is in it
                    (folder / "song.wav").unlink(missing_ok=True)
                    folder.rmdir()
        if not answer.get("ok"):
            return _failure(answer)
        return _finished(answer, rows=marks(answer, True), places=places(answer))

    return writing(tools, session, work)


def check_file(request: dict) -> dict:
    from . import song_check
    path = Path(request["path"])
    try:
        report = song_check.analyze_recording(path, start_s=0.0, bar_seconds=2.0)
    except Exception as exc:  # noqa: BLE001 - not a sound file, too long, unreadable: one sentence for all
        raise Failed("FILE_UNREADABLE", type(exc).__name__) from None
    return {"ok": True, "rows": marks(report, False), "places": places(report)}


def compare(request: dict, root: Path = ROOT) -> dict:
    """A blind pack from files anywhere on this computer: the owner chose them in a dialog."""
    from . import audio_prep
    folder = root / "projects" / "_prepared" / f"compare-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}"
    try:
        made = audio_prep.ab_pack(request["paths"], folder)
    except Exception as exc:  # noqa: BLE001 - too long, silent, not a WAV
        raise Failed("FILES_UNREADABLE", type(exc).__name__) from None
    return {"ok": True, "folder": str(folder), "letters": [Path(name).stem for name in made["files"]]}


def names(folder: str) -> dict[str, str]:
    """Which letter is which file; the window asks only after the choice."""
    key = json.loads((Path(folder) / "key.json").read_text(encoding="utf-8"))
    return {letter: str(row["source_name"]) for letter, row in key.items()}


def forget(folder: str, root: Path = ROOT) -> None:
    """Deletes a folder that ``compare`` or ``hear`` made, nothing else."""
    path = Path(folder).resolve()
    if path.parent == (root / "projects" / "_prepared").resolve() and path.name.startswith(("compare-", "hear-")):
        shutil.rmtree(path, ignore_errors=True)


# ------------------------------------------------------------------ the process of one action

def perform(request: dict, stop: threading.Event) -> dict:
    action = request.get("action")
    try:
        if action == "check_file":
            return check_file(request)
        if action == "compare":
            return compare(request)
        if action == "setup_tracks":
            return {"ok": True, "tracks": setups.tracks_in(request["file"])}
        if action == "setup_save":
            return {"ok": True, **setups.save(request["file"], request["track"], request["name"], request["way"], seen=request["effects"])}
        from . import tools
        if action == "look":
            return look(tools)
        if action == "check_song":
            return check_song(tools, request, stop)
        if action == "press":
            return press(tools, request, stop)
        work = {"sidechain": sidechain, "save": save, "insert": insert, "setup_put": setup_put, "find": find, "hear": hear,
                "acknowledge": acknowledge}.get(action)
        return work(tools, request) if work else {"ok": False, "code": "UNKNOWN_ACTION"}
    except (Failed, setups.SetupError) as failed:
        return {"ok": False, "code": failed.code, "outcome": None, "latch_id": None, "message": failed.message[:400]}


def _wait_for_stop(stop: threading.Event) -> None:
    """Looks into the pipe instead of reading it: while a read waits, Windows holds up every library that asks about stdin when it
    is loaded (numpy, soundfile), and the whole process stands still."""
    if os.name != "nt":
        sys.stdin.readline()
        stop.set()
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes
    peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
    peek.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    handle, there = msvcrt.get_osfhandle(0), wintypes.DWORD()
    while peek(handle, None, 0, None, ctypes.byref(there), None) and not there.value:      # fails when the window is gone
        if stop.wait(0.2):
            return
    stop.set()


def main() -> int:
    answer_to, sys.stdout = sys.stdout, sys.stderr or open(os.devnull, "w", encoding="utf-8")   # nothing else may land there
    from . import setup_steps
    from .control import store

    store.apply_to(os.environ, ROOT / "state")
    os.environ["FL_BRIDGE_ENABLE_MIDI"] = "1"
    os.environ["FL_BRIDGE_ALLOW_DESKTOP_INPUT"] = "0"
    stop = threading.Event()
    try:
        with open(0, "rb", buffering=0, closefd=False) as line:                     # not a byte more than the request
            request = json.loads(line.readline())
        if not os.environ.get("FL_BRIDGE_MIDI_PORT"):
            os.environ["FL_BRIDGE_MIDI_PORT"] = setup_steps.wanted_port()
        threading.Thread(target=_wait_for_stop, args=(stop,), daemon=True).start()
        answer = perform(request, stop)
    except Exception as exc:  # noqa: BLE001 - logged for the owner; the window shows a sentence
        _log(exc)
        answer = {"ok": False, "code": "UNEXPECTED", "outcome": None, "latch_id": None, "message": type(exc).__name__}
    answer_to.write(json.dumps(answer) + "\n")
    answer_to.flush()
    os._exit(0)                                          # the thread that waits for stdin would hold the process


class Run:
    """One action in its own process, seen from the window."""

    def __init__(self, request: dict, command: list[str] | None = None):
        command = command or [sys.executable, "-B", *(["-s"] if sys.flags.no_user_site else []), "-m", "fl_studio.owner_tools"]
        self.process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.lock = threading.Lock()
        self._send(json.dumps(request))

    def _send(self, line: str) -> None:
        with self.lock, contextlib.suppress(OSError, ValueError):       # already ended: ``result`` says so
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()

    def stop(self) -> None:
        self._send("stop")

    def result(self) -> dict:
        answer = None
        with contextlib.suppress(OSError, ValueError):
            answer = json.loads(self.process.stdout.readline())
        self.process.wait()
        for pipe in (self.process.stdout, self.process.stdin):
            with contextlib.suppress(OSError, ValueError):
                pipe.close()
        # no answer: the process was ended from outside, and nobody knows whether FL got something (the next write will ask)
        return answer if isinstance(answer, dict) else {"ok": False, "code": "NO_ANSWER", "outcome": None, "latch_id": None,
                                                        "message": ""}


if __name__ == "__main__":
    raise SystemExit(main())
