"""``fl_set plugin.add``, ``sample.add`` and ``sidechain.add``: an effect, an instrument, a sample or a compressor keyed by
another mixer track, put into the OPEN project without loading it again.

The bridge command ``mixer.load_preset`` does the work; FL takes only a path relative to its own Data/System folder.
This module finds the preset (an id of the ``presets`` tool), checks that the plug-in is installed, copies the file to
FL's drive when it lies on another one (a relative path cannot change the drive), and reads the result back.
For a sample it writes a channel preset itself: the Sampler channel of FL's own ``data/mix_chains.flp`` with the sample's path.
For a sidechain it sends the source track to the other one at level 0 and loads FL's own "Default" preset of Fruity Limiter with
the compressor set and its sidechain input chosen; FL shows that input in no parameter, it is saved in the plug-in's state.
"""
from __future__ import annotations

import ntpath
import os
import shutil
import struct
import time
import uuid
from pathlib import Path
from typing import Any

from . import argspec, loopcloud_sounds, preset_scan, registry, sample_fit, serum_presets
from .composite import _Failure, _info, _read_channels, _truthy
from .flp.format import SAMPLE_PATH_EVENT, FlpError, Project
from .providers import empty_window, midi, piano_keys
from .sample_paths import WORKSPACE_ROOT, SampleError, resolve_sample, wav_info
from .write import MutationBusy

OPERATION = "fl.composite.plugin.add"
SHORT = "plugin.add"
SAMPLE_OPERATION = "fl.composite.sample.add"
SAMPLE_SHORT = "sample.add"
SIDECHAIN_OPERATION = "fl.composite.sidechain.add"
SIDECHAIN_SHORT = "sidechain.add"
OPERATIONS = {SHORT: OPERATION, SAMPLE_SHORT: SAMPLE_OPERATION, SIDECHAIN_SHORT: SIDECHAIN_OPERATION}
# raw compressor threshold, ratio and release of Fruity Limiter; measured on a bass under a loud kick
STRENGTHS = {"light": (400, 300, 6000), "strong": (250, 700, 6666)}
LIMITER = ("Data", "Patches", "Plugin presets", "Effects", "Fruity Limiter", "Default.fst")
COMMAND = "mixer.load_preset"
TEMPLATE = Path(__file__).resolve().parent / "data" / "mix_chains.flp"
PRESET_FORMAT = 0x20           # the header of a channel preset; a project has 0
COPY_FOLDER = "fl-studio-mcp"
MAX_NAME = 60
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{port}{n}" for port in ("COM", "LPT") for n in range(1, 10))}
MAX_PATH = 400                 # the bridge takes no longer one


class Problem(Exception):
    def __init__(self, code: str, message: str, doubt: bool = False, **extra: Any):
        super().__init__(message)
        self.code, self.message, self.doubt, self.extra = code, message, doubt, extra


def _result(ok: bool, outcome: str, operation: str = OPERATION, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": operation, "outcome": outcome, **extra}


def fl_program() -> str:
    """The FL64.exe that is running now (another installed version has other folders)."""
    from . import fl_window
    pids = fl_window.fl_process_ids()
    path = piano_keys.Win32().process_path(pids[0]) if len(pids) == 1 and piano_keys.available() else None
    if not path:
        raise Problem("FL_NOT_FOUND", "exactly one running FL Studio is needed, on Windows")
    return path


def shared_folder(drive: str) -> Path | None:
    """A folder on FL's drive for the copy of a preset. Not AppData: a packaged app would get a private one there."""
    base = os.environ.get("ProgramData", "")
    return Path(base) / COPY_FOLDER if base and _drive(base) == drive else None


def _drive(path: Any) -> str:
    return ntpath.splitdrive(str(path))[0].casefold()


def _norm(name: Any) -> str:
    return "".join(ch for ch in str(name or "").casefold() if ch.isalnum())


def _installed(plugin: str, roots: Any) -> bool:
    offset = 0
    while offset is not None:
        page = preset_scan.list_presets(plugin=plugin, source="user_database", offset=offset, limit=preset_scan.MAX_LIST_LIMIT, roots=roots)
        if any(row["category"].startswith("Installed/") and _norm(row["plugin"]) == _norm(plugin) for row in page["presets"]):
            return True
        offset = page["next_offset"]
    return False


def find(preset: str, roots: Any = None) -> tuple[Path, dict]:
    """(file, {plugin, kind, format, id}) of an effect or instrument preset."""
    try:
        path, source, inside = preset_scan.locate_preset(preset, roots=roots)
        if source == serum_presets.SOURCE:
            info = serum_presets.preset_info(path)
            return path, {"plugin": info["plugin"], "plugin_kind": info["kind"], "format": "vst3", "preset": f"{source}/{inside}"}
        if source in loopcloud_sounds.SOURCES:
            return path, {"plugin": loopcloud_sounds.SOURCES[source][0], "plugin_kind": "generator", "format": "vst3", "preset": f"{source}/{inside}"}
        meta = preset_scan.parse_fst_metadata(path)
        folders = {part.casefold() for part in inside.split("/")[:-1]} & {"effects", "generators"}
        if len(folders) != 1:
            raise Problem("NOT_A_PLUGIN_PRESET", "the preset does not stand under either Effects or Generators, so it is not clear what it is")
        if not meta.get("plugin"):
            raise Problem("NOT_A_PLUGIN_PRESET", "no plug-in could be read from this file")
        if meta["format"] != "fl_native":
            if not _installed(meta["plugin"], roots):
                raise Problem("PLUGIN_NOT_INSTALLED", f"FL's plugin database has no installed plug-in named {meta['plugin']!r}; "
                              "FL would open a window about the missing plug-in")
    except preset_scan.PresetScanError as exc:
        raise Problem(exc.code, str(exc)) from exc
    kind = "effect" if folders == {"effects"} else "generator"
    return path, {"plugin": meta["plugin"], "plugin_kind": kind, "format": meta["format"], "preset": f"{source}/{inside}"}


def sample_preset(text: str, name: str) -> bytes:
    """A channel preset: one Sampler channel that plays the sample at ``text`` (the path form FL writes)."""
    project = Project.parse(TEMPLATE.read_bytes())
    _index, start, end = project._channel_blocks()[0]
    block = [(eid, (name + "\0").encode("utf-16le") if eid == 203 else value) for eid, value in project.events[start:end] if eid not in (170, 51)]
    if dict(block)[21] != b"\0" or SAMPLE_PATH_EVENT in dict(block):
        raise FlpError("the template holds no plain Sampler channel")
    head = [(eid, value) for eid, value in project.events[:start] if eid in (199, 159)]
    path = [(SAMPLE_PATH_EVENT, (text + "\0").encode("utf-16le"))]
    return Project(PRESET_FORMAT, 0, project.ppq, head + block + path).serialize()


def limiter_preset(path: Path, strength: str, number: int) -> bytes:
    """FL's default Fruity Limiter preset with the compressor on and keyed by the ``number``-th track that feeds the insert."""
    project = Project.parse(path.read_bytes())
    states = [n for n, (eid, _value) in enumerate(project.events) if eid == 213]
    if len(states) != 1 or len(project.events[states[0]][1]) != 161:
        raise Problem("PRESET_UNSUPPORTED", "this FL version saves Fruity Limiter in another form than the known one")
    state = list(struct.unpack("<40i", project.events[states[0]][1][:160]))
    if state[0] != 5 or state[9:15] != [1000, 0, 0, 0, 6666, 1]:
        raise Problem("PRESET_UNSUPPORTED", "FL's default preset of Fruity Limiter holds other values than the known ones")
    state[0] = 7                                   # the form FL 2026 saves: with the sidechain input
    state[9], state[10], state[13] = STRENGTHS[strength]
    state[38] = 1                                  # the window opens on the compressor page
    project.events[states[0]] = (213, struct.pack("<40i", *state) + struct.pack("<II", 0, number) + b"\0")
    return project.serialize()


def _sample(args: dict, root: Path | None, project_bpm: Any, catalogue: Any) -> tuple[bytes, dict]:
    asked = args["sample"]
    item, about = None, {"sample": asked}
    try:
        if isinstance(asked, str) and asked.startswith(sample_fit.PREFIX):
            item = sample_fit.catalogue_item(asked, catalogue)
            asked = item["local_path"]
        path, text = resolve_sample(asked, root)
        wav_info(path)
    except (SampleError, sample_fit.FitError) as exc:
        raise Problem(exc.code, exc.message) from exc
    name = args.get("name") or path.stem[:MAX_NAME].rstrip(". ")
    if not name or len(name) > MAX_NAME or not name.isprintable() or set(name) & set('\\/:*?"<>|') or name != name.strip(". ") \
            or name.split(".")[0].upper() in RESERVED:
        raise Problem("INVALID_ARGUMENT", f"name: 1 to {MAX_NAME} characters that a Windows file name may hold")
    if any(key in args for key in sample_fit.ARGS):
        if isinstance(project_bpm, bool) or not isinstance(project_bpm, (int, float)) or not 20 <= project_bpm <= 300:
            raise Problem("BPM_UNKNOWN", "the tempo of the open project could not be read, or it is outside 20 to 300 BPM")
        try:
            work = sample_fit.plan(args, item, float(project_bpm))
            path, about["fit"] = sample_fit.make(path, work, float(project_bpm), Path(root or WORKSPACE_ROOT))
            path, text = resolve_sample(str(path), root)
            about["fit"]["beats"] = round(sample_fit.seconds(path) * project_bpm / 60, 3)
        except (SampleError, sample_fit.FitError) as exc:
            raise Problem(exc.code, exc.message) from exc
    return sample_preset(text, name), {**about, "name": name}


def _removed(folder: Path, tries: int = 5) -> bool:
    for n in range(tries):         # FL or a virus scanner can hold the file for a moment
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return True
        time.sleep(0.2 * (n < tries - 1))
    return False


def _track(bridge: Any, session: str, track: int) -> dict:
    answer = bridge.read("mixer.track", {"track": track})
    if (answer.get("session") or {}).get("session_fingerprint") != session:
        raise Problem("SESSION_CHANGED", "FL loaded another project in the meantime")
    return answer["result"]


def _target(row: dict, track: int) -> dict:
    return {"track_index": track, "name": row.get("name"), "color_rgba": int(row.get("color") or 0) & 0xFFFFFFFF}


def _feeders(bridge: Any, session: str, track: int) -> list[int]:
    """Every mixer track that sends to ``track``, in the order in which FL numbers them for a sidechain input."""
    count = bridge.read("mixer.list", {"only_used": True, "max_tracks": 1})["result"].get("track_count")
    if not isinstance(count, int):
        raise Problem("NOT_READ", "the number of mixer tracks could not be read")
    return [n for n in range(1, count) if n != track and any(r.get("to") == track for r in _track(bridge, session, n).get("routes") or [])]


def _source(bridge: Any, session: str, args: dict, expected: dict) -> dict:
    source = _track(bridge, session, args["source"])
    if source.get("name") != expected["source_name"]:
        raise Problem("STALE_EXPECTATION", "the source track has another name than the one the caller observed", source_name=source.get("name"))
    return source


def _key(writer: Any, session: str, source: dict, args: dict, row: dict) -> bool:
    """Send the source track to the other one at level 0. True when the send is new; a send with sound is not touched."""
    number, track = args["source"], args["track"]
    there = next((r for r in source.get("routes") or [] if r.get("to") == track), None)
    if there is not None and there.get("level") != 0:
        raise Problem("SEND_EXISTS", f"track {number} already sends its sound to track {track}; a sidechain needs a send at level 0")
    if any(r.get("to") == number for r in row.get("routes") or []):
        raise Problem("ROUTING_LOOP", f"track {track} already sends to track {number}")
    if there is not None:
        return False
    ends = {"mixer_target": _target(source, number), "mixer_destination_target": _target(row, track)}
    first = writer.write("mixer.send", {"track": number, "to": track, "enabled": True}, session, {"value": False, **ends}, tool="fl_set")
    if not first.get("ok") or first.get("verified") is not True:
        raise Problem(first.get("code") or "SEND_NOT_MADE", str(first.get("message") or "FL did not make the send"),
                      doubt=first.get("outcome") not in ("refused", "failed"), latch_id=first.get("latch_id"))
    try:
        level = next((r.get("level") for r in _track(writer.bridge, session, number).get("routes") or [] if r.get("to") == track), None)
    except (midi.BridgeError, Problem) as exc:
        raise Problem("SEND_LEVEL", f"track {number} now sends its SOUND to track {track}, and it could not be read back ({exc}); switch the "
                      "send off in FL", doubt=True) from exc
    second = writer.write("mixer.send_level", {"track": number, "to": track, "value": 0.0}, session, {"value": level, **ends}, tool="fl_set")
    if not second.get("ok") or second.get("verified") is not True:
        raise Problem(second.get("code") or "SEND_LEVEL", f"track {number} now sends its SOUND to track {track}: the level could not be set to 0; "
                      "switch the send off in FL", doubt=True, latch_id=second.get("latch_id"))
    return True


def _unkey(writer: Any, session: str, args: dict) -> bool:
    """Take the send away again that ``_key`` has made, after the compressor was refused."""
    try:
        source, row = (_track(writer.bridge, session, args[name]) for name in ("source", "track"))
        ends = {"mixer_target": _target(source, args["source"]), "mixer_destination_target": _target(row, args["track"])}
        return writer.write("mixer.send", {"track": args["source"], "to": args["track"], "enabled": False}, session,
                            {"value": True, **ends}, tool="fl_set").get("verified") is True
    except (midi.BridgeError, Problem):
        return False


def _effects(row: dict) -> list[list]:
    return [[p.get("slot"), p.get("name")] for p in row.get("plugins") or []]


def _identity(channel: dict) -> tuple:
    return channel.get("name"), channel.get("plugin"), channel.get("mixer_track")


def _close_window(writer: Any, session: str, channel: dict) -> bool:
    """Close the window FL opens for a new instrument. False when FL did not take it: the instrument is there all the same."""
    if not channel.get("channel_fingerprint"):
        return False
    receipt = writer.write("channel.show_editor", {"channel": channel["index"], "index_scope": "global", "visible": False}, session,
                           {"channel_fingerprint": channel["channel_fingerprint"]}, tool="fl_set")
    return receipt.get("ok") is True


def _empty_windows(kind: str) -> tuple | None:
    """(windows, pid, those that are open now), to tell later which empty one is new."""
    from . import fl_window
    try:
        pids = fl_window.fl_process_ids() if kind == "generator" and empty_window.available() else []
        if len(pids) != 1:
            return None
        windows = empty_window.Windows()
        return windows, pids[0], empty_window.before(windows, pids[0])
    except Exception:  # noqa: BLE001 - tidying up must never stop the work
        return None


def _close_empty(seen: tuple | None, row: dict, name: str) -> bool | None:
    try:
        return empty_window.close_new(*seen, {str(row.get("name")), name}, {slot for slot, _name in _effects(row)}) if seen else None
    except Exception:  # noqa: BLE001 - the instrument is in place; a window is no reason for a doubt
        return False


def _add(args: dict, session: str, expected: dict, writer: Any, program: str | None, roots: Any, sample_root: Path | None = None,
         catalogue: Any = None) -> dict:
    latch = writer.latch()
    if latch is not None:
        raise Problem("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the latch with "
                      "fl_write_ack", latch_id=latch.get("latch_id"))
    path = data = None
    real = program is None                      # the tests name a program of their own and have no windows
    program = program or fl_program()
    try:
        if "source" in args:
            path, about = Path(ntpath.join(ntpath.dirname(program), *LIMITER)), {"plugin_kind": "effect", "source": args["source"],
                                                                               "strength": args.get("strength", "strong")}
            limiter_preset(path, about["strength"], 1)      # readable and of the known form, before anything is changed
            file_name = "Fruity Limiter.fst"
        elif "sample" in args:
            data, about = _sample(args, sample_root, _info(writer.bridge, session).get("tempo_bpm"), catalogue)
            file_name = about.pop("name") + ".fst"
        else:
            path, about = find(args["preset"], roots)
            file_name = path.with_suffix(".fst").name
            origin = about["preset"].split("/")[0]
            if origin in loopcloud_sounds.SOURCES or origin == serum_presets.SOURCE:
                try:
                    data = preset_scan.preset_bytes(path, origin, roots=roots)
                except preset_scan.PresetScanError as exc:
                    raise Problem(exc.code, str(exc)) from exc
                about["note_sound"] = "play a note to hear whether the sound came: the demo of Serum 2 stays on its default" if origin == serum_presets.SOURCE else "the plug-in loads the samples itself; if it stays silent, start the Loopcloud application and sign in"
    except (OSError, FlpError) as exc:
        raise Problem("PRESET_NOT_READ", f"{type(exc).__name__}: the file could not be read") from exc
    kind = about.get("plugin_kind", "generator")           # for the bridge: a new channel, not a new effect
    bridge, track, effect = writer.bridge, args["track"], kind == "effect"
    info = _info(bridge, session)
    if "fit" in about and abs((info.get("tempo_bpm") or 0) - about["fit"]["project_bpm"]) > 0.01:
        raise Problem("TEMPO_CHANGED", "the tempo of the project changed while the sample was being fitted; call again")
    if _truthy(info.get("playing")) or _truthy(info.get("recording")):
        raise Problem("NOT_STOPPED", "FL is playing or recording; stop it first")
    if info.get("safe_to_edit") not in (True, 1):
        raise Problem("NOT_SAFE_TO_EDIT", "FL does not report the project as safe to edit")
    row, channels = _track(bridge, session, track), _read_channels(bridge, session)[0]
    before = _effects(row)
    if expected["track_name"] != row.get("name"):
        raise Problem("STALE_EXPECTATION", "the mixer track has another name than the one the caller observed", track_name=row.get("name"))
    if effect and len(before) >= int(row.get("slot_count") or 10):
        raise Problem("TRACK_FULL", f"every effect slot of mixer track {track} is used")

    base = ntpath.join(ntpath.dirname(program), "Data", "System")
    drive, copy = _drive(program), None
    source = str(path)
    if data is not None or "source" in args or _drive(path) != drive:
        folder = shared_folder(drive)
        if folder is None:
            raise Problem("NO_SHARED_DRIVE", "FL reads presets only from its own drive, and that drive has no ProgramData folder for a copy")
        copy = folder / uuid.uuid4().hex
        source = str(copy / file_name)          # FL names a new channel after the file, so the name stays
    left = made = False
    open_before = _empty_windows(kind) if real else None
    if "source" in args:
        made = _key(writer, session, _source(bridge, session, args, expected), args, row)
        try:
            number = _feeders(bridge, session, track).index(args["source"]) + 1
            data = limiter_preset(path, about["strength"], number)
        except (midi.BridgeError, Problem, FlpError, ValueError, OSError) as exc:
            gone = not made or _unkey(writer, session, args)
            raise Problem("NOT_READ", f"the input number of the sidechain could not be worked out: {exc}"
                          + ("" if gone else "; the new send at level 0 is still there"), doubt=not gone) from exc
    try:
        if copy is not None:
            try:
                copy.mkdir(parents=True)
                shutil.copyfile(path, source) if data is None else Path(source).write_bytes(data)
            except OSError as exc:              # the plug-in was not sent yet
                gone = not made or _unkey(writer, session, args)
                raise Problem("PRESET_NOT_COPIED", f"{type(exc).__name__}: the preset could not be put on FL's drive"
                              + ("" if gone else "; the new send at level 0 is still there"), doubt=not gone) from exc
        relative = ntpath.relpath(source, base)
        if len(relative) > MAX_PATH or not relative.isprintable():
            gone = not made or _unkey(writer, session, args)
            raise Problem("PATH_NOT_USABLE", "the path of the preset is too long or holds control characters", doubt=not gone)
        receipt = writer.write(COMMAND, {"track": track, "file": relative, "kind": kind}, session,
                               {"track_name": row["name"], "effect_count": len(before), "channel_count": len(channels)},
                               tool=SHORT)
    finally:
        if copy is not None:       # also after a timeout: a command that runs late then finds no file and adds nothing
            left = not _removed(copy)
    if left:
        about["copy_left"] = f"the temporary copy {copy.name} could not be deleted from the shared folder on FL's drive"
    if not receipt.get("ok"):
        doubt = receipt.get("outcome") != "refused" and receipt.get("outcome") != "failed"      # applied but not verified, too
        if made and not doubt:
            about["send_removed"] = _unkey(writer, session, args)
            doubt = not about["send_removed"]
        raise Problem(receipt.get("code") or "NOT_ADDED", str(receipt.get("message") or "FL did not take the plug-in"), doubt=doubt,
                      latch_id=receipt.get("latch_id"), **about)
    try:
        now, rows = _effects(_track(bridge, session, track)), _read_channels(bridge, session)[0]
    except (midi.BridgeError, _Failure, Problem) as exc:
        raise Problem("NOT_VERIFIED", f"FL took the command, but the result could not be read back: {exc}", doubt=True, **about) from exc
    new, more = [item for item in now if item not in before], len(rows) - len(channels)
    if any(item not in now for item in before) or (len(new), more) != ((1, 0) if effect else (0, 1)):
        raise Problem("NOT_AS_PLANNED", "FL holds something else than planned; look at the mixer track and the Channel Rack", doubt=True,
                      new_effects=new, new_channels=more, **about)
    if not effect:
        old, seen = [_identity(item) for item in channels], [_identity(item) for item in rows]
        places = [n for n in range(len(rows)) if seen[:n] + seen[n + 1:] == old]
        if len(places) > 1:      # the neighbour has the same name, plug-in and track; FL selects the channel it has just made
            places = [n for n in places if rows[n].get("selected") in (True, 1)]
        channel = rows[places[0]] if len(places) == 1 else {}
        if channel.get("mixer_track") != track:
            raise Problem("NOT_AS_PLANNED", "FL has one channel more, but it is not clear which one, or it is not routed to the asked "
                          "mixer track; look at the Channel Rack", doubt=True, **about)
    out = {"track": track, "track_name": row["name"], **about}
    if effect:
        out |= {"slot": new[0][0], "name": new[0][1], "note": "FL's undo (project.undo) takes the effect away; not saved yet (fl_save_version)"}
        if "source" in args:
            out |= {"send_new": made, "note": "send and compressor are in place (read back), the ducking itself is not measured; the compressor's knobs are ordinary parameters of this slot "
                    "(plugin.param_display: Comp threshold, Comp ratio, Comp release time). Not saved yet (fl_save_version)"}
    else:
        if "sample" in args and channel.get("type_name") != "sampler":
            raise Problem("NOT_AS_PLANNED", "the new channel is no Sampler; look at the Channel Rack", doubt=True, **about)
        out |= {"channel": channel["index"], "name": channel.get("name"), "channel_fingerprint": channel.get("channel_fingerprint"),
                "window_closed": _close_window(writer, session, channel),
                "note": "FL's undo does not take a new channel away, the user deletes it in FL; not saved yet (fl_save_version)"}
        try:
            out["track_name"] = _track(bridge, session, track)["name"]        # FL names an "Insert n" after its first instrument
        except (midi.BridgeError, Problem):
            pass
        empty = _close_empty(open_before, row, str(out["track_name"]))
        if empty is not None:
            out["empty_window_closed"] = empty        # "Slot n", which FL opens beside the instrument
    return _result(True, "applied", verified=True, **out, heard=False)


def call(args: Any, session_fingerprint: Any, expected_before: Any, writer: Any, *, operation: str = SHORT, program: str | None = None,
         roots: Any = None, sample_root: Path | None = None, catalogue: Any = None) -> dict:
    """``fl_set("plugin.add", {preset, track}, session, {track_name})``; ``sample.add`` takes {sample, track, name?, fit?, source_bpm?, key?, source_key?, semitones?, keep?},
    ``sidechain.add`` {source, track, strength?} with {source_name, track_name}."""
    full = OPERATIONS[operation]
    names = {"track_name", "source_name"} if operation == SIDECHAIN_SHORT else {"track_name"}

    def refused(code: str, message: str, **extra: Any) -> dict:
        return _result(False, "refused", full, code=code, message=message, **extra)
    try:
        registry.select_route(full, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session_fingerprint, str) or not session_fingerprint:
        return refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    if not isinstance(expected_before, dict) or set(expected_before) != names \
            or not all(isinstance(value, str) for value in expected_before.values()):
        return refused("GUARD_MISSING", f"expected_before: must be {{{', '.join(sorted(names))}}}, the name of each mixer track from fl_state mixer_track")
    violation = argspec.validate_args(args, next(op.args for op in registry.operations() if op.name == full))
    if violation:
        return refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    if operation == SIDECHAIN_SHORT and args["source"] == args["track"]:
        return refused("INVALID_ARGUMENT", "args.source: a track cannot be its own sidechain")
    try:
        with writer.mutation():
            try:
                receipt = {**_add(args, session_fingerprint, expected_before, writer, program, roots, sample_root, catalogue), "operation": full}
            except Problem as problem:
                receipt = _result(False, "unknown" if problem.doubt else "refused", full, code=problem.code, message=problem.message, **problem.extra)
            except _Failure as failure:
                receipt = refused(failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
            except midi.BridgeError as exc:       # only the first reads raise it; the write returns a receipt
                receipt = refused("READ_FAILED", f"{exc.code}: {exc.message}")
            except Exception as exc:  # noqa: BLE001 - not foreseen: FL may have taken the plug-in, so it is a doubt
                receipt = _result(False, "unknown", full, code="UNEXPECTED", message=f"{type(exc).__name__}: {exc}")
            if receipt["outcome"] == "unknown" and not receipt.get("latch_id"):
                receipt["latch_id"] = writer.latch_now(receipt, receipt["message"])["latch_id"]
            writer.record({**receipt, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "session_fingerprint": session_fingerprint, "args": args})
            return receipt
    except MutationBusy as exc:
        return refused("BUSY", f"another mutation is in progress: {exc}")
