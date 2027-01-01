"""Mixer setups by name: a chain of effects with their knobs, ready-made or the user's own.

A setup is a folder with one ordinary FL preset file per effect and a small ``setup.json``. The ready ones come from
``data/mix_chains.flp``; an own one is taken from a mixer track of a saved project (FL gives the knobs of a plug-in only
through a file). A setup goes live into the open project, effect by effect, through ``fl_set``: nothing is loaded again.
The same folder keeps the user's list of sounds.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import struct
import tempfile
from pathlib import Path
from typing import Any

from . import mix_setup
from .flp.format import FlpError, Project

ROOT = Path(__file__).resolve().parents[1]
OWN, READY = "my_setups", "ready_setups"               # the first part of a preset id, see preset_scan.locate_preset
FOLDERS = {OWN: Path("projects/setups"), READY: Path("projects/_prepared/ready-setups")}
WAYS = ("tracks", "bus", "send")                       # on the tracks themselves, on a track they share, on a return beside them
MAX_NAME, MAX_SETUPS, MAX_SOUNDS, MAX_BYTES = 40, 200, 500, 256 << 20
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{port}{n}" for port in ("COM", "LPT") for n in range(1, 10))}
STATE = (201, 212, 203, 155, 128, 213)                 # what a project and a preset file both hold of one effect
SLOT_END, FULL_MIX = 98, 12800
UNITY, SEND_LEVEL = 0.8, 0.32                          # of a send in FL: 100 %, and 40 % for a reverb or a delay


class SetupError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def roots(only: str | None = None, root: Path = ROOT) -> list[dict[str, Any]]:
    return [{"source": source, "path": (root / folder).resolve()} for source, folder in FOLDERS.items()
            if only == source and (root / folder).is_dir()]


# ------------------------------------------------------------------ files

def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8")


def good_name(name: Any) -> str:
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > MAX_NAME or not name.isprintable() or set(name) & set('\\/:*?"<>|') or name != name.strip(". ") \
            or name.split(".")[0].strip().upper() in RESERVED:
        raise SetupError("SETUP_NAME", f"a name of 1 to {MAX_NAME} characters that a Windows folder may have")
    return name


def _effects(project: Project, insert: int, slots: list[dict]) -> list[tuple[dict, bytes]]:
    """(description, preset file) of every effect of one insert, in the order of the slots."""
    start, end = project._mixer_insert_slot_span(insert)
    parts: list[list[tuple[int, bytes]]] = [[]]
    for event, value in project.events[start:end]:
        if event == SLOT_END:
            parts.append([])
        else:
            parts[-1].append((event, value))
    head = [(event, value) for event, value in project.events[:12] if event in (199, 159, 28)]
    out = []
    for slot in slots:
        rows = [(event, value) for event, value in parts[slot["slot"]] if event in STATE]
        held = dict(rows)
        if len(held) != len(rows) or not {201, 212, 213} <= set(held) or len(held[212]) != 52:
            raise SetupError("SETUP_UNREADABLE", f"the state of {slot['plugin']} is not stored in the known form")
        plugin, key = str(slot["plugin"]), False
        rows = [(event, struct.pack("<II", 0, 0) + value[8:] if event == 212 else value) for event, value in rows]
        if plugin == "Fruity Limiter" and len(held[213]) == 169 and struct.unpack_from("<I", held[213], 164)[0]:
            key = True                                   # keyed by a track of that project: another project has other tracks
            rows = [(event, value[:164] + struct.pack("<I", 0) + value[168:] if event == 213 else value) for event, value in rows]
        name = re.sub(r"[^\w \-+()]", "", plugin).strip()[:60] or "Effect"
        mix = slot.get("mix_raw")
        about = {"file": f"{len(out) + 1} {name}.fst", "plugin": plugin, "on": slot.get("enabled") is not False,
                 "mix": round(min(max(mix / FULL_MIX, 0.0), 1.0), 4) if isinstance(mix, int) else 1.0}
        out.append(({**about, **({"key_removed": True} if key else {})}, Project(0x30, 1, project.ppq, head + rows).serialize()))
    return out


def _store(source: str, name: str, way: str, effects: list[tuple[dict, bytes]], root: Path) -> dict:
    folder = root / FOLDERS[source] / "Effects" / name
    for about, data in effects:
        path = folder / about["file"]
        if not path.is_file() or path.read_bytes() != data:
            _write(path, data)
    setup = {"format": 1, "name": name, "way": way, "effects": [about for about, _data in effects]}
    _write(folder / "setup.json", _json(setup))         # last: a folder without it is not a setup
    return setup


def _load(source: str, name: str, root: Path) -> dict | None:
    folder = root / FOLDERS[source] / "Effects" / name
    try:
        if folder.resolve() != root.resolve() / FOLDERS[source] / "Effects" / name:     # a link to a folder somewhere else
            return None
        setup = json.loads((folder / "setup.json").read_text(encoding="utf-8"))
        effects = [{"file": str(row["file"]), "plugin": str(row["plugin"]), "on": row["on"] is True, "mix": float(row["mix"])}
                   for row in setup["effects"]]
        if setup["format"] != 1 or setup["way"] not in WAYS or not 1 <= len(effects) <= 25 \
                or not all(0 <= row["mix"] <= 1 and row["file"] == Path(row["file"]).name and row["file"].endswith(".fst")
                           and (folder / row["file"]).is_file() for row in effects):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {"id": f"{source}/{name}", "name": name, "own": source == OWN, "way": setup["way"], "effects": effects}


def _ready(root: Path) -> list[dict]:
    try:
        bank = Project.parse(mix_setup.BANK.read_bytes())
        donors = {row["name"]: row for row in bank.mixer_info()["inserts"] if row["slots"]}
        for kind, name in mix_setup.KINDS.items():
            if _load(READY, name, root) is None:
                way = "bus" if kind in mix_setup.BUSES else "send" if kind in mix_setup.SENDS else "tracks"
                _store(READY, name, way, _effects(bank, donors[name]["insert"], donors[name]["slots"]), root)
    except (OSError, FlpError, KeyError) as exc:
        raise SetupError("SETUP_UNREADABLE", f"{type(exc).__name__}: the ready setups could not be prepared") from exc
    return [row for name in mix_setup.KINDS.values() if (row := _load(READY, name, root))]


def listing(root: Path = ROOT) -> list[dict]:
    """The user's own first, then the ready ones."""
    top = root / FOLDERS[OWN] / "Effects"
    names = sorted((p.name for p in top.iterdir() if p.is_dir()), key=str.casefold)[:MAX_SETUPS] if top.is_dir() else []
    return [row for name in names if (row := _load(OWN, name, root))] + _ready(root)


def get(wanted: Any, root: Path = ROOT) -> dict:
    found = next((row for row in listing(root) if row["id"] == wanted), None)
    if found is None:
        raise SetupError("SETUP_GONE", "this setup is not there any more")
    return found


# ------------------------------------------------------------------ an own one, from a saved project

def _project(path: Any) -> Project:
    try:
        path = Path(path)
        if path.suffix.casefold() != ".flp" or path.stat().st_size > MAX_BYTES:
            raise SetupError("SETUP_UNREADABLE", "an FL Studio project (.flp) is needed")
        return Project.parse(path.read_bytes())
    except (OSError, FlpError, ValueError, struct.error, IndexError) as exc:
        if isinstance(exc, SetupError):
            raise
        raise SetupError("SETUP_UNREADABLE", f"{type(exc).__name__}: the project could not be read") from exc


def tracks_in(path: Any) -> list[dict]:
    """The mixer tracks of a saved project that hold effects."""
    mixer = _project(path).mixer_info()
    if not mixer["supported"]:
        raise SetupError("SETUP_UNREADABLE", str(mixer["reason"]))
    return [{"number": row["insert"], "name": row["name"] or ("Master" if row["insert"] == 0 else f"Insert {row['insert']}"),
             "effects": [str(slot["plugin"]) for slot in row["slots"]]} for row in mixer["inserts"] if row["slots"]]


def save(path: Any, track: int, name: Any, way: str, root: Path = ROOT, seen: list[str] | None = None) -> dict:
    """``seen``: the effects of the track as the user saw them; the file can have been saved again since."""
    name = good_name(name)
    if way not in WAYS:
        raise SetupError("INVALID_ARGUMENT", f"way: one of {WAYS}")
    project = _project(path)
    row = next((row for row in project.mixer_info()["inserts"] if row["insert"] == track and row["slots"]), None)
    if row is None:
        raise SetupError("SETUP_EMPTY", "this mixer track holds no effects")
    if seen is not None and seen != [str(slot["plugin"]) for slot in row["slots"]]:
        raise SetupError("SETUP_CHANGED", "the project was saved again and holds other effects there")
    effects = _effects(project, track, row["slots"])
    _new(name, way, effects, root)
    return {"setup": f"{OWN}/{name}", "key_removed": any(about.get("key_removed") for about, _data in effects)}


def _new(name: str, way: str, effects: list[tuple[dict, bytes]], root: Path) -> None:
    folder = root / FOLDERS[OWN] / "Effects" / name
    try:
        folder.mkdir(parents=True)                       # whoever makes the folder owns the name
    except FileExistsError:
        raise SetupError("SETUP_EXISTS", "there is a setup with this name") from None
    try:
        _store(OWN, name, way, effects, root)
    except OSError as exc:
        for about, _data in effects:
            (folder / about["file"]).unlink(missing_ok=True)
        folder.rmdir()
        raise SetupError("SETUP_NOT_WRITTEN", f"{type(exc).__name__}: the setup could not be written") from exc


def save_presets(name: Any, way: str, rows: list[tuple[str, float, bool]], root: Path = ROOT) -> dict:
    """An own setup of effect presets: (preset id, mix, on), each kept as a copy of its file."""
    from . import plugin_add, preset_scan
    name = good_name(name)
    if way not in WAYS:
        raise SetupError("INVALID_ARGUMENT", f"way: one of {WAYS}")
    effects = []
    for preset, mix, on in rows:
        try:
            path, about = plugin_add.find(preset)
            source = preset_scan.locate_preset(preset)[1]
            if about["plugin_kind"] != "effect" or about["format"] != "fl_native" or path.stat().st_size > MAX_BYTES:
                raise SetupError("PRESET_UNSUPPORTED", f"{preset}: only effect presets of FL (.fst) can be a part of a setup")
            data = preset_scan.preset_bytes(path, source)
        except (plugin_add.Problem, preset_scan.PresetScanError, OSError) as exc:
            raise SetupError(getattr(exc, "code", "SETUP_UNREADABLE"), f"{preset}: {getattr(exc, 'message', type(exc).__name__)}") from exc
        short = re.sub(r"[^\w \-+()]", "", about["plugin"]).strip()[:60] or "Effect"
        effects.append(({"file": f"{len(effects) + 1} {short}.fst", "plugin": about["plugin"], "on": on, "mix": round(mix, 4)}, data))
    _new(name, way, effects, root)
    return {"setup": f"{OWN}/{name}"}


def delete(wanted: Any, root: Path = ROOT) -> None:
    """Only an own setup, and of its folder only the files that belong to it."""
    setup = get(wanted, root)
    if not setup["own"]:
        raise SetupError("SETUP_READY", "a ready setup stays")
    folder = root / FOLDERS[OWN] / "Effects" / setup["name"]
    for name in ("setup.json", *(row["file"] for row in setup["effects"])):
        (folder / name).unlink(missing_ok=True)
    if not any(folder.iterdir()):
        folder.rmdir()


# ------------------------------------------------------------------ the user's list of sounds

def sounds(root: Path = ROOT) -> list[dict]:
    try:
        rows = json.loads((root / FOLDERS[OWN] / "sounds.json").read_text(encoding="utf-8"))
        return [{"id": str(row["id"]), "name": str(row["name"]), "from": str(row["from"]), "more": str(row["more"]),
                 "bpm": row["bpm"] if isinstance(row["bpm"], (int, float)) else None, "what": row["what"]}
                for row in rows if row["what"] in ("instrument", "effect", "sample")]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SetupError("SOUNDS_UNREADABLE", f"{type(exc).__name__}: the list of your sounds could not be read") from exc


def keep_sound(row: dict, keep: bool, root: Path = ROOT) -> list[dict]:
    rows = [old for old in sounds(root) if old["id"] != row["id"]]
    if keep:
        if len(rows) >= MAX_SOUNDS:
            raise SetupError("SOUNDS_FULL", f"at most {MAX_SOUNDS} sounds")
        rows.append({key: row[key] for key in ("id", "name", "from", "more", "bpm", "what")})
    _write(root / FOLDERS[OWN] / "sounds.json", _json(rows))
    return rows


# ------------------------------------------------------------------ into the open project

class _Stopped(Exception):
    def __init__(self, answer: dict):
        super().__init__(str(answer.get("code")))
        self.answer = answer


def _refused(code: str, message: str) -> _Stopped:
    return _Stopped({"ok": False, "code": code, "outcome": "refused", "message": message})


def _target(row: dict, number: int) -> dict:
    return {"track_index": number, "name": row.get("name"), "color_rgba": int(row.get("color") or 0) & 0xFFFFFFFF}


def untouched(row: dict) -> bool:
    """A mixer track that nobody uses: no effects, not muted, its fader up, and only the way to the Master."""
    routes = row.get("routes") or []
    return (not row.get("plugins") and not row.get("muted") and row.get("volume") not in (0, 0.0)
            and len(routes) == 1 and routes[0].get("to") == 0 and bool(routes[0].get("level")))


def holds(setup: dict, effects: list[str]) -> bool:
    """The track already begins with the effects of this setup, in the same order."""
    wanted = [effect["plugin"].casefold() for effect in setup["effects"]]
    return [str(name).casefold() for name in effects[:len(wanted)]] == wanted


def holds_somewhere(setup: dict, effects: list[str]) -> bool:
    """The same, one after another at any place: a limiter of a sidechain may stand before them."""
    return any(holds(setup, effects[at:]) for at in range(len(effects) or 1))


def standing(setup: dict, tracks: list[dict], but: Any = ()) -> dict | None:
    """The one track of the project that is this setup already: its name and its effects. ``but``: numbers that are to go through it."""
    found = [row for row in tracks if row["name"] == setup["name"] and holds(setup, row.get("effects") or [])]
    return {"number": found[0]["number"], "name": found[0]["name"], "standing": True} if len(found) == 1 and found[0]["number"] not in set(but) else None


def _level(row: dict, to: int) -> float | None:
    return next((route.get("level") for route in row.get("routes") or [] if route.get("to") == to), None)


def put(tools: Any, session: str, wanted: str, way: str, tracks: list[dict], free: dict | None, root: Path = ROOT, plain: bool = False,
        only_look: bool = False) -> dict:
    """The setup on ``tracks`` ({number, name} as the user saw them), or on the ``free`` track that they then go to.
    ``free`` may be one that is there already (see ``standing``): then it keeps its effects and only the ways to it are made.
    ``plain``: the shared track without the effects of the setup, so the sound stays as it is. ``only_look``: the checks without a change.

    Everything that can be checked is checked before the first change. After that a refusal leaves a part in the project:
    ``done`` says how many changes were made."""
    setup, done = get(wanted, root), 0
    if plain:
        setup = {**setup, "effects": []}

    def row_of(track: dict) -> dict:
        answer = tools.fl_state("mixer_track", {"track": track["number"]}, None)
        if not answer.get("ok"):
            raise _refused("NOT_READ", str(answer.get("message")))
        row = answer["result"]
        if row.get("name") != track["name"]:
            raise _refused("STALE_EXPECTATION", "a mixer track has another name than the one the user saw")
        return row

    def do(operation: str, args: dict, before: dict) -> dict:
        nonlocal done
        answer = tools.fl_set(operation, args, session, before)
        if not answer.get("ok") or answer.get("verified") is False:
            raise _Stopped(answer)
        done += 1
        return answer

    def chain(track: dict) -> None:
        number = track["number"]
        guard = {"allow_master": True} if number == 0 else {}
        for effect in setup["effects"]:
            preset = f"{setup['id'].split('/')[0]}/Effects/{setup['name']}/{effect['file'][:-4]}"
            made = do("plugin.add", {"preset": preset, "track": number}, {"track_name": track["name"]})
            slot = made["slot"]
            for operation, key, field, value, usual in (("mixer.slot_mix", "value", "mix_level", effect["mix"], 1.0),
                                                        ("mixer.slot_enabled", "enabled", "enabled", effect["on"], True)):
                if value == usual:
                    continue
                row = row_of(track)
                plugin = next((item for item in row.get("plugins") or [] if item.get("slot") == slot), {})
                if plugin.get("name") != made.get("name"):
                    raise _refused("STALE_EXPECTATION", "the effect slot holds another effect than the one just added")
                do(operation, {"track": number, "slot": slot, key: value, **guard},
                   {"value": plugin.get(field), "mixer_target": _target(row, number), "target_fingerprint": plugin.get("target_fingerprint")})

    known: dict[int, dict] = {}                          # name and colour of a track: read once, every write compares them in FL again

    def target(track: dict) -> dict:
        if known.get(track["number"], {}).get("name") != track["name"]:
            known[track["number"]] = _target(row_of(track), track["number"])
        return known[track["number"]]

    def send(track: dict, to: dict, enabled: bool, level: float | None = None) -> None:
        ends = {"mixer_target": target(track), "mixer_destination_target": target(to)}
        args = {"track": track["number"], "to": to["number"]}
        do("mixer.send", {**args, "enabled": enabled}, {"value": not enabled, **ends})
        if enabled and level is not None:
            now = _level(row_of(track), to["number"])
            if now is None or abs(now - level) > 1e-4:
                with whole(track, to):
                    do("mixer.send_level", {**args, "value": level}, {"value": now, **ends})

    @contextlib.contextmanager
    def whole(track: dict, to: dict) -> Any:
        """After a plain refusal the new send goes again: with it the track would be heard twice, or too loud."""
        try:
            yield
        except _Stopped as stop:
            if stop.answer.get("outcome") == "refused" and not stop.answer.get("latch_id"):
                with contextlib.suppress(_Stopped):
                    send(track, to, False)
            raise

    try:
        numbers = [track["number"] for track in tracks]
        if way not in WAYS or not tracks or len(set(numbers)) != len(numbers) or way != "tracks" and 0 in numbers:
            raise _refused("INVALID_ARGUMENT", "a way and at least one mixer track, each once; the Master only for effects on itself")
        rows = [row_of(track) for track in tracks]
        if way == "tracks":
            if any(int(row.get("slot_count") or 10) - len(row.get("plugins") or []) < len(setup["effects"]) for row in rows):
                raise _refused("TRACK_FULL", "a mixer track has too few free effect slots")
            for track in tracks:
                chain(track)
            return {"ok": True, "done": done}
        there = bool(free and free.get("standing"))
        if free is None or free["number"] in numbers or not there and not untouched(row_of(free)):
            raise _refused("NO_FREE_INSERT", "no free mixer track")
        if there:
            end = row_of(free)
            if free["name"] != setup["name"] or not holds(setup, [str(plugin.get("name")) for plugin in end.get("plugins") or []]):
                raise _refused("STALE_EXPECTATION", "the track that was there has other effects now")
            if end.get("muted") or not _level(end, 0):
                raise _refused("NOT_ON_MASTER", "the track that is there does not go to the Master")
            if any(_level(end, number) is not None for number in numbers):
                raise _refused("NOT_ON_MASTER", "the track that is there goes to one of the chosen ones")
            left = [at for at, row in enumerate(rows) if _level(row, free["number"]) is None]
            if any(not _level(row, free["number"]) or way == "bus" and _level(row, 0) is not None for at, row in enumerate(rows) if at not in left):
                raise _refused("LINKED_OTHERWISE", "a mixer track is linked to it in another way (a sidechain, or beside the Master)")
            tracks, rows = [tracks[at] for at in left], [rows[at] for at in left]
        levels = [_level(row, 0) for row in rows]
        if way == "bus" and any(not level for level in levels):
            raise _refused("NOT_ON_MASTER", "a mixer track does not go to the Master; it already belongs to another bus")
        new, master = {"number": free["number"], "name": setup["name"]}, None
        if only_look:
            return {"ok": True, "done": 0, "track": new}
        if not there:
            do("mixer.name", {"track": free["number"], "name": setup["name"]},
               {"value": free["name"], "mixer_target": _target(row_of(free), free["number"])})
            chain(new)
        if way == "bus":
            master = {"number": 0, "name": tools.fl_state("mixer_track", {"track": 0}, None)["result"]["name"]}
        for track, level in zip(tracks, levels):
            send(track, new, True, level if way == "bus" else SEND_LEVEL)
            if master is not None:
                with whole(track, new):
                    if not _level(row_of(new), 0):
                        raise _refused("NOT_ON_MASTER", "the new track does not go to the Master any more")
                    send(track, master, False)
        return {"ok": True, "done": done, "track": new}
    except _Stopped as stop:
        return {**stop.answer, "ok": False, "done": done}
