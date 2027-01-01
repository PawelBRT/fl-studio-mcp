"""arrangement_build v1.3: identity-guarded reuse of existing note-pattern slots.

Builds always start from the immutable template; the output must not exist.
v1.1 can clone audio channels; v1.2 adds new patterns with notes (inline or from a MIDI file)
played by an existing generator channel. It does not automate, mix or drive FL.
v1.3 may carry channel_levels: [{channel, expected_channel_name, level}], each a multiplier
(0.1..4.0) of that generator channel's current volume; a result above
the raw maximum is refused, never clamped.
v1.3 may carry channel_samples: [{channel, expected_channel_name, sample}], which replaces the sample
path (event 196) of a SAMPLER channel. The file must exist, be a readable
PCM/float WAV and lie inside the workspace root or the FL factory-data root (fl_studio/sample_paths.py).
v1.3 may also carry mixer_levels: [{insert, expected_insert_name, level}], each a multiplier
(0.1..4.0) of that mixer insert's volume; the master insert is refused,
the insert name must match, and a result above 12800 (the largest proven raw value) is refused.
v1.3 may carry automation: [{target: {mixer_insert, property: "volume"}, initial, points: [{bar, value}], curve,
expected_insert_name?, pattern?}]: recorded-point events 223 plus the initial-value event
216, written exactly as FL wrote them for one recorded value. Values are normalised 0..1; `curve` "step" writes one
event per point, "linear" one every 1/16 note. FL honours the events on load (render check 15.11.2026), but its ticks are
PATTERN-RELATIVE and replay with every clip of the pattern. An entry WITHOUT `pattern` therefore goes into the
automation lane: ONE new note-less pattern per plan (`automation_lane: {bars, track?, name?}`), its custom length set to
`bars` (event 164) and ONE clip at bar 1 on its own new playlist track (default: the
track after the highest declared one, named "Automation"); tick = absolute song tick. Assumption (no FL-written
example): FL reads a pattern block that has events 65 + 223 and no notes (224).
v1.3 requires expected_channel_name for note definitions; replace_pattern
explicitly replaces the entire score in an existing slot instead of adding one.

CLI:  python -m fl_studio.flp.build plan.json [--path-map "D:\\=/mnt/d/"]
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import sys
import wave
from pathlib import Path
from typing import Callable

from ..sample_paths import FACTORY_TOKEN, SampleError, extra_sample_roots, factory_root, ogg_payload, resolve_sample, wav_info
from .binding import resolve_generator
from .format import (CHANNEL_ENVELOPE_FIELDS as _FMT_CHANNEL_ENVELOPE_FIELDS, CLIP_STRETCH_FIELDS, clip_stretch_values, overlapping_clips,
                     CHANNEL_ENVELOPE_NAMES, CHANNEL_LEVEL_MAX,
                     CHANNEL_LEVEL_MIN, CHANNEL_VOLUME_MAX_RAW, MARKER_MAX_TICKS,
                     MARKER_READ_ONLY_TYPES, MIXER_EQ_BANDS, MIXER_LEVEL_MAX, MIXER_LEVEL_MIN,
                     MIXER_VOLUME_MAX_RAW, MIXER_WRAPPER_NAME, PATTERN_ITEM_TEMPLATE, FlpError, Note, PlaylistItem, Project,
                     channel_plugin_param_control_id, mixer_automation_control_id, mixer_fx_param_control_id,
                     mixer_insert_name_matches, mixer_slot_mix_control_id, mixer_volume_automation_raw,
                     read_midi_notes, validate_marker_name, NOTE_DETAILS, note_from_details)

SCHEMA_VERSIONS = {"1.0", "1.1", "1.2", "1.3"}
TOP_FIELDS = {"schema_version", "new_channels", "new_patterns", "clear_patterns", "delete_patterns", "delete_channels", "channel_groups", "layer_create", "layer_children", "replace_playlist", "template_flp", "template_sha256", "output_flp",
              "bpm_expected", "ppq_expected", "time_signature_expected", "tempo_bpm",
              "dry_run", "tracks", "clips", "channel_levels", "channel_params", "channel_envelopes", "mixer_levels", "mixer_slots", "mixer_params", "mixer_names", "mixer_inputs", "playlist_tracks",
              "mixer_sends", "mixer_fx_chains", "mixer_fx_slots", "channel_samples", "channel_sampler", "channel_presets", "donor_channels", "automation", "automation_lane",
              "automation_clips", "new_automation_clips", "audio_clips", "markers", "song_mode"}
REQUIRED = TOP_FIELDS - {"dry_run", "tempo_bpm", "new_channels", "new_patterns", "clear_patterns", "delete_patterns", "delete_channels", "channel_groups", "layer_create", "layer_children", "replace_playlist", "channel_levels", "channel_params", "channel_envelopes", "mixer_levels",
                            "mixer_slots", "mixer_params", "mixer_names", "mixer_inputs", "playlist_tracks", "mixer_sends", "mixer_fx_chains", "mixer_fx_slots", "channel_samples", "channel_sampler", "channel_presets", "donor_channels",
                            "automation", "automation_lane", "automation_clips", "new_automation_clips", "audio_clips", "markers", "song_mode"}
MAX_AUTOMATION_EVENTS = 2000   # events over all automation entries of one plan
AUTOMATION_PROPERTIES = ("volume",)   # mixer insert volume is the only control with an FL-written reference
GENERATOR_TYPES = {0, 2}  # sampler, plugin generator
NOTE_TARGET_TYPES = GENERATOR_TYPES | {3}  # a Layer holds notes of its own and plays them on its children
AUDIO_CHANNEL, AUTOMATION_CHANNEL = 4, 5


class PlanError(ValueError):
    def __init__(self, code: str, message: str, clip: str | None = None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.clip = code, message, clip

    def as_dict(self):
        out = {"status": "rejected", "code": self.code, "message": self.message}
        if self.clip:
            out["clip"] = self.clip
        return out


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(plan: dict) -> bytes:
    return json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _number(value, name, clip=None, minimum=None, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PlanError("INVALID_VALUE", f"{name} must be a finite number", clip)
    if integer and int(value) != value:
        raise PlanError("INVALID_VALUE", f"{name} must be an integer", clip)
    if minimum is not None and value < minimum:
        raise PlanError("INVALID_VALUE", f"{name} must be >= {minimum}", clip)
    return value


def _project_meter(project: Project) -> tuple[int, int]:
    try:
        return project.meter()
    except FlpError as exc:
        raise PlanError("UNSUPPORTED_TEMPLATE", str(exc)) from exc


def _wav_seconds(path: str, path_map: list[tuple[str, str]]) -> float:
    local = path
    for src, dst in path_map:
        if local.lower().startswith(src.lower()):
            local = dst + local[len(src):]
            break
    local = local.replace("\\", os.sep) if os.sep == "/" else local
    if not os.path.isfile(local):
        raise PlanError("SAMPLE_UNAVAILABLE", f"sample not found: {path}")
    try:
        info = wav_info(Path(local)) if ogg_payload(local) is not None else None
    except SampleError as exc:
        raise PlanError("SAMPLE_UNSUPPORTED", exc.message) from exc
    if info is not None:
        return info["frames"] / float(info["sample_rate"])
    try:
        with wave.open(local, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, EOFError):
        return _wav_seconds_float(local)


def _wav_seconds_float(local: str) -> float:
    """wave cannot read IEEE-float WAV; walk RIFF chunks for fmt/data."""
    with open(local, "rb") as f:
        if f.read(4) != b"RIFF":
            raise PlanError("SAMPLE_UNSUPPORTED", f"not a RIFF WAV: {local}")
        f.read(4)
        if f.read(4) != b"WAVE":
            raise PlanError("SAMPLE_UNSUPPORTED", f"not a WAVE file: {local}")
        rate = block = None
        while True:
            head = f.read(8)
            if len(head) < 8:
                break
            cid, size = head[:4], struct.unpack("<I", head[4:])[0]
            if cid == b"fmt ":
                fmt = f.read(size)
                if len(fmt) < 16 or struct.unpack_from("<H", fmt)[0] not in (1, 3, 0xFFFE):
                    raise PlanError("SAMPLE_UNSUPPORTED", f"only PCM, float and Ogg-in-WAV samples can be used: {local}")
                rate = struct.unpack_from("<I", fmt, 4)[0]
                block = struct.unpack_from("<H", fmt, 12)[0]
            elif cid == b"data" and rate and block:
                return size / block / rate
            else:
                f.seek(size + (size & 1), 1)
    raise PlanError("SAMPLE_UNSUPPORTED", f"no fmt/data chunk: {local}")


MARKER_ADD_BASE = {"action", "name"}
MARKER_METER_BASE = {"action", "numerator", "denominator"}
MARKER_RENAME_BASE = {"action", "expected_name", "new_name"}
MARKER_MOVE_BASE = {"action", "expected_name"}
MARKER_DELETE_BASE = {"action", "expected_name"}


def resolve_marker_ticks(entry: dict, bar_key: str, ticks_key: str, ticks_per_bar: int, where: str) -> int:
    """Resolve a marker position given either ``bar_key`` (1-based) or ``ticks_key`` (0-based integer)."""
    has_bar = bar_key in entry
    has_ticks = ticks_key in entry
    if has_bar == has_ticks:
        raise PlanError("INVALID_VALUE", f"{where}: specify exactly one of {bar_key!r} or {ticks_key!r}")
    if has_ticks:
        t = int(_number(entry[ticks_key], f"{where}.{ticks_key}", None, 0, True))
    else:
        bar = _number(entry[bar_key], f"{where}.{bar_key}", None, 1)
        raw = (bar - 1) * ticks_per_bar
        if raw > MARKER_MAX_TICKS:
            raise PlanError("INVALID_VALUE", f"{where}: marker tick is outside 0..{MARKER_MAX_TICKS}")
        if abs(raw - round(raw)) > 1e-6:
            raise PlanError("INVALID_VALUE", f"{where}.{bar_key} must resolve to whole ticks")
        t = int(round(raw))
    if not 0 <= t <= MARKER_MAX_TICKS:
        raise PlanError("INVALID_VALUE", f"{where}: marker tick {t} is outside 0..{MARKER_MAX_TICKS}")
    return t


def _marker_error_code(exc: FlpError) -> str:
    msg = str(exc)
    if "read-only type" in msg:
        return "MARKER_READ_ONLY_TYPE"
    if " is named " in msg:
        return "MARKER_IDENTITY_MISMATCH"
    if "no marker at tick" in msg:
        return "MARKER_NOT_FOUND"
    if "already exists at tick" in msg:
        return "MARKER_COLLISION"
    return "MARKER_REFUSED"


def _apply_markers(project: Project, plan: dict, ticks_per_bar: int) -> tuple[list[dict], list | None]:
    """Apply offline arrangement marker edits (normal type 0 only); returns ``(report, saved_ro_markers)``."""
    entries = plan.get("markers", [])
    if "markers" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "markers needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "markers must be a list")
    if len(entries) > 64:
        raise PlanError("INVALID_VALUE", "at most 64 markers entries")
    if not entries:
        return [], None
    try:
        saved_ro_markers = project.read_only_marker_bytes()
    except FlpError as exc:
        raise PlanError("MARKER_REFUSED", str(exc)) from exc
    report: list[dict] = []
    for pos, entry in enumerate(entries):
        where = f"markers[{pos}]"
        if not isinstance(entry, dict):
            raise PlanError("INVALID_VALUE", f"{where} must be an object")
        action = entry.get("action")
        keys = set(entry)
        if action == "add":
            if keys - {"bar", "ticks"} != MARKER_ADD_BASE:
                raise PlanError("INVALID_VALUE", f"{where}: action 'add' requires action, name and bar|ticks")
            ticks = resolve_marker_ticks(entry, "bar", "ticks", ticks_per_bar, where)
            try:
                validate_marker_name(entry["name"])
                report.append(project.add_marker(ticks, entry["name"]))
            except FlpError as exc:
                raise PlanError(_marker_error_code(exc), str(exc)) from exc
        elif action == "add_time_signature":
            if keys - {"bar", "ticks"} != MARKER_METER_BASE:
                raise PlanError("INVALID_VALUE", f"{where}: action 'add_time_signature' requires action, numerator, denominator and bar|ticks")
            ticks = resolve_marker_ticks(entry, "bar", "ticks", ticks_per_bar, where)
            try:
                report.append(project.add_time_signature(ticks, entry["numerator"], entry["denominator"]))
            except FlpError as exc:
                raise PlanError(_marker_error_code(exc), str(exc)) from exc
            saved_ro_markers = project.read_only_marker_bytes()   # with the new one: the final check compares with this
        elif action == "rename":
            if keys - {"bar", "ticks"} != MARKER_RENAME_BASE:
                raise PlanError("INVALID_VALUE",
                                f"{where}: action 'rename' requires action, expected_name, new_name and bar|ticks")
            ticks = resolve_marker_ticks(entry, "bar", "ticks", ticks_per_bar, where)
            try:
                validate_marker_name(entry["new_name"])
                report.append(project.rename_marker(ticks, expected_name=entry["expected_name"],
                                                    new_name=entry["new_name"]))
            except FlpError as exc:
                raise PlanError(_marker_error_code(exc), str(exc)) from exc
        elif action == "move":
            if keys - {"bar", "ticks", "new_bar", "new_ticks"} != MARKER_MOVE_BASE:
                raise PlanError("INVALID_VALUE",
                                f"{where}: action 'move' requires action, expected_name, bar|ticks and new_bar|new_ticks")
            ticks = resolve_marker_ticks(entry, "bar", "ticks", ticks_per_bar, where)
            new_ticks = resolve_marker_ticks(entry, "new_bar", "new_ticks", ticks_per_bar, where)
            try:
                report.append(project.move_marker(ticks, new_ticks, expected_name=entry["expected_name"]))
            except FlpError as exc:
                raise PlanError(_marker_error_code(exc), str(exc)) from exc
        elif action == "delete":
            if keys - {"bar", "ticks"} != MARKER_DELETE_BASE:
                raise PlanError("INVALID_VALUE", f"{where}: action 'delete' requires action, expected_name and bar|ticks")
            ticks = resolve_marker_ticks(entry, "bar", "ticks", ticks_per_bar, where)
            try:
                report.append(project.delete_marker(ticks, expected_name=entry["expected_name"]))
            except FlpError as exc:
                raise PlanError(_marker_error_code(exc), str(exc)) from exc
        else:
            raise PlanError("INVALID_VALUE", f"{where}.action must be 'add', 'add_time_signature', 'rename', 'move' or 'delete'")
    return report, saved_ro_markers


MAX_DONOR_FLP_BYTES = 128 * 1024 * 1024
DONOR_FIELDS = {"id", "donor_flp", "donor_sha256", "donor_channel", "expected_donor_channel_name", "name", "mixer_insert"}


def _donor_sample_text(donor: Project, index: int, donor_dir: Path, workspace_root: Path) -> str:
    """The sample path text a cloned sampler must carry: factory token or absolute path as in the donor,
    a relative donor path made absolute. The file must exist on this machine."""
    text = donor.channel_sample_path(index) or ""
    if not text:
        raise PlanError("SAMPLE_UNAVAILABLE", f"donor channel {index} has no sample path")
    if text.upper().startswith(FACTORY_TOKEN.upper()):
        found = factory_root() / Path(text[len(FACTORY_TOKEN):].lstrip("\\/").replace("\\", "/"))
        keep = text
    else:
        raw = Path(text)
        options = [raw] if raw.is_absolute() else [donor_dir / raw, workspace_root / raw]
        found = next((o for o in options if o.is_file()), options[0])
        keep = text if raw.is_absolute() else str(found.resolve())
    if not found.is_file():
        raise PlanError("SAMPLE_UNAVAILABLE", f"donor channel {index}: its sample is missing on this machine")
    return keep


def _apply_donor_channels(project: Project, channels: dict, plan: dict, base_dir: Path, workspace_root: Path) -> list[dict]:
    """Append generator channels cloned from donor FLPs; returns one report row per new channel.

    Entries are {id, donor_flp, donor_sha256, donor_channel, expected_donor_channel_name, name, mixer_insert?}.
    The donor file must lie inside the workspace and match its sha256; the donor channel must still carry
    the expected name; the new name must be unique (the builder binds channels by name). New channels
    route to mixer_insert (default 0 = Master): the donor's insert and its effects are not copied.
    """
    entries = plan.get("donor_channels", [])
    if "donor_channels" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "donor_channels needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "donor_channels must be a list")
    if len(entries) > 64:
        raise PlanError("INVALID_VALUE", "at most 64 donor_channels")
    report, seen, parsed = [], set(), {}
    root = Path(workspace_root).resolve()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - DONOR_FIELDS or not DONOR_FIELDS - {"mixer_insert"} <= set(entry):
            raise PlanError("INVALID_VALUE", "donor_channels entries are {id, donor_flp, donor_sha256, donor_channel, "
                            "expected_donor_channel_name, name, mixer_insert?}")
        did = entry["id"]
        if not isinstance(did, str) or not did or did in seen:
            raise PlanError("INVALID_VALUE", "donor channel ids must be unique strings")
        seen.add(did)
        for key in ("donor_flp", "donor_sha256", "expected_donor_channel_name", "name"):
            if not isinstance(entry[key], str) or not entry[key]:
                raise PlanError("INVALID_VALUE", f"donor_channels[].{key} must be non-empty text", did)
        index = int(_number(entry["donor_channel"], "donor_channels[].donor_channel", did, 0, True))
        insert = int(_number(entry.get("mixer_insert", 0), "donor_channels[].mixer_insert", did, 0, True))
        given = Path(entry["donor_flp"])
        path = (given if given.is_absolute() else base_dir / given).resolve()
        if not path.is_relative_to(root):
            raise PlanError("DONOR_OUTSIDE_WORKSPACE", "the donor FLP must lie inside the workspace", did)
        if path.suffix.lower() != ".flp" or not path.is_file():
            raise PlanError("DONOR_MISSING", f"donor FLP not found: {entry['donor_flp']}", did)
        if path not in parsed:
            if path.stat().st_size > MAX_DONOR_FLP_BYTES:
                raise PlanError("DONOR_UNSUPPORTED", "donor FLP is larger than 128 MB", did)
            data = path.read_bytes()
            try:
                parsed[path] = (Project.parse(data), _sha(data))
            except FlpError as exc:
                raise PlanError("DONOR_UNSUPPORTED", f"cannot read the donor FLP: {exc}", did) from exc
        donor, sha = parsed[path]
        if sha != entry["donor_sha256"]:
            raise PlanError("DONOR_HASH_MISMATCH", f"donor FLP is {sha}", did)
        info = donor.channel_info().get(index)
        if info is None:
            raise PlanError("DONOR_CHANNEL_MISSING", f"donor has no channel {index}", did)
        if info.get("name") != entry["expected_donor_channel_name"]:
            raise PlanError("DONOR_IDENTITY_MISMATCH",
                            f"donor channel {index} is named {info.get('name')!r}, "
                            f"expected {entry['expected_donor_channel_name']!r}", did)
        if info.get("type") not in GENERATOR_TYPES:
            raise PlanError("UNSUPPORTED_FEATURE", f"donor channel {index} is not a sampler/plugin generator", did)
        sample = _donor_sample_text(donor, index, path.parent, root) if info["type"] == 0 else None
        try:
            new_index = project.clone_channel_from(donor, index, name=entry["name"], mixer_insert=insert,
                                                   sample_path=sample)
        except FlpError as exc:
            raise PlanError("DONOR_CLONE_REFUSED", str(exc), did) from exc
        channels[new_index] = project.channel_info()[new_index]
        report.append({"id": did, "channel": new_index, "name": entry["name"],
                       "type": "sampler" if info["type"] == 0 else "plugin",
                       "donor_flp": entry["donor_flp"], "donor_sha256": sha, "donor_channel": index,
                       "donor_channel_name": info["name"], "mixer_insert": insert, "sample": sample})
    return report


def _apply_channel_levels(project: Project, channels: dict, plan: dict) -> list[dict]:
    """Scale the volume of listed generator channels in place; return what changed.

    Entries are {channel, expected_channel_name, level}. The result must stay within the
    raw range; exceeding it is an error, never a silent clamp.
    """
    entries = plan.get("channel_levels", [])
    if "channel_levels" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "channel_levels needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "channel_levels must be a list")
    report, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"channel", "expected_channel_name", "level"}:
            raise PlanError("INVALID_VALUE", "channel_levels entries are {channel, expected_channel_name, level}")
        ch = int(_number(entry["channel"], "channel_levels[].channel", None, 0, True))
        if ch in seen:
            raise PlanError("INVALID_VALUE", f"channel {ch} appears twice in channel_levels")
        seen.add(ch)
        try:
            resolved = resolve_generator(channels, entry["expected_channel_name"])
        except FlpError as exc:
            raise PlanError("CHANNEL_IDENTITY_MISMATCH", str(exc)) from exc
        if resolved != ch:
            raise PlanError("CHANNEL_IDENTITY_MISMATCH",
                            f"channel {ch} no longer identifies {entry['expected_channel_name']!r}; now {resolved}")
        level = _number(entry["level"], "channel_levels[].level")
        if not CHANNEL_LEVEL_MIN <= level <= CHANNEL_LEVEL_MAX:
            raise PlanError("INVALID_VALUE", f"level {level} is outside {CHANNEL_LEVEL_MIN}..{CHANNEL_LEVEL_MAX}")
        try:
            before = project.channel_volume_raw(ch)
            after = round(before * level)
            if after > CHANNEL_VOLUME_MAX_RAW:
                raise PlanError("LEVEL_EXCEEDS_MAX",
                                f"channel {ch}: {before} x {level} = {after} exceeds the maximum {CHANNEL_VOLUME_MAX_RAW}")
            project.set_channel_volume_raw(ch, after)
        except FlpError as exc:
            raise PlanError("UNSUPPORTED_TEMPLATE", str(exc)) from exc
        report.append({"channel": ch, "name": entry["expected_channel_name"], "level": level,
                       "raw_before": before, "raw_after": after})
    return report


CHANNEL_PARAM_KEYS = ("filter_cutoff_raw", "filter_resonance_raw")
CHANNEL_PARAM_REQUIRED = {"channel", "expected_channel_name", "expected_before"}
CHANNEL_PARAM_FIELDS = CHANNEL_PARAM_REQUIRED | set(CHANNEL_PARAM_KEYS)


def _apply_channel_params(project: Project, channels: dict, plan: dict) -> list[dict]:
    """Set raw filter_cutoff_raw and/or filter_resonance_raw (0..256) in event 219 with expected_before."""
    entries = plan.get("channel_params", [])
    if "channel_params" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "channel_params needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "channel_params must be a list")
    if len(entries) > 64:
        raise PlanError("INVALID_VALUE", "at most 64 channel_params entries")
    if entries and plan.get("delete_channels"):
        raise PlanError("INVALID_VALUE", "channel_params cannot be combined with delete_channels in the same plan")
    auto_fcut_channels = {
        e["target"]["channel"]
        for e in plan.get("new_automation_clips", [])
        if isinstance(e, dict)
        and isinstance(e.get("target"), dict)
        and e["target"].get("kind") == "channel_filter_cutoff"
        and type(e["target"].get("channel")) is int
    }
    auto_fres_channels = {
        e["target"]["channel"]
        for e in plan.get("new_automation_clips", [])
        if isinstance(e, dict)
        and isinstance(e.get("target"), dict)
        and e["target"].get("kind") == "channel_filter_resonance"
        and type(e["target"].get("channel")) is int
    }
    report, seen = [], set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - CHANNEL_PARAM_FIELDS
                or not CHANNEL_PARAM_REQUIRED <= set(entry)):
            raise PlanError(
                "INVALID_VALUE",
                "channel_params entries are {channel, expected_channel_name, expected_before, "
                "filter_cutoff_raw?, filter_resonance_raw?}",
            )
        ch = int(_number(entry["channel"], "channel_params[].channel", None, 0, True))
        if ch in seen:
            raise PlanError("INVALID_VALUE", f"channel {ch} appears twice in channel_params")
        seen.add(ch)
        expected_name = entry["expected_channel_name"]
        if not isinstance(expected_name, str):
            raise PlanError("INVALID_VALUE", "expected_channel_name must be text")
        wanted = {k: entry[k] for k in CHANNEL_PARAM_KEYS if k in entry}
        if not wanted:
            raise PlanError(
                "INVALID_VALUE",
                "channel_params requires at least one of filter_cutoff_raw or filter_resonance_raw",
            )
        for k, v in wanted.items():
            if type(v) is not int:
                raise PlanError("INVALID_VALUE", f"channel_params[].{k} must be an integer")
        expected_before = entry["expected_before"]
        if not isinstance(expected_before, dict) or set(expected_before) != set(wanted):
            raise PlanError("INVALID_VALUE", f"expected_before must contain exactly {sorted(wanted)}")
        for k in wanted:
            if type(expected_before[k]) is not int:
                raise PlanError("INVALID_VALUE", f"expected_before.{k} must be an integer")
        if "filter_cutoff_raw" in wanted and ch in auto_fcut_channels:
            raise PlanError(
                "INVALID_VALUE",
                f"channel {ch} cannot combine channel_params.filter_cutoff_raw with a channel_filter_cutoff automation clip",
            )
        if "filter_resonance_raw" in wanted and ch in auto_fres_channels:
            raise PlanError(
                "INVALID_VALUE",
                f"channel {ch} cannot combine channel_params.filter_resonance_raw with a channel_filter_resonance automation clip",
            )
        meta = channels.get(ch)
        if meta is None or meta.get("name", "") != expected_name:
            raise PlanError(
                "CHANNEL_IDENTITY_MISMATCH",
                f"channel {ch} is named {None if meta is None else meta.get('name', '')!r}, expected {expected_name!r}",
            )
        try:
            res = project.set_channel_params_raw(
                ch,
                filter_cutoff_raw=wanted.get("filter_cutoff_raw"),
                filter_resonance_raw=wanted.get("filter_resonance_raw"),
                expected_before=expected_before,
            )
        except FlpError as exc:
            code = "STALE_EXPECTATION" if str(exc).startswith("stale expectation") else "CHANNEL_PARAM_REFUSED"
            raise PlanError(code, str(exc)) from exc
        report.append({**res, "name": meta.get("name", "")})
    return report


CHANNEL_ENVELOPE_REQUIRED = {"channel", "expected_channel_name", "expected_before"}
CHANNEL_ENVELOPE_FIELDS = CHANNEL_ENVELOPE_REQUIRED | {"envelope"} | set(_FMT_CHANNEL_ENVELOPE_FIELDS)


def _apply_channel_envelopes(project: Project, channels: dict, plan: dict) -> list[dict]:
    """Volume envelope of sampler channels (event 218 slot 1), raw values with expected_before."""
    entries = plan.get("channel_envelopes", [])
    if "channel_envelopes" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "channel_envelopes needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "channel_envelopes must be a list")
    if len(entries) > 64:
        raise PlanError("INVALID_VALUE", "at most 64 channel_envelopes entries")
    if not entries:
        return []
    if plan.get("delete_channels"):
        raise PlanError("INVALID_VALUE", "channel_envelopes cannot be combined with delete_channels in the same plan")
    seen = set()
    validated = []
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - CHANNEL_ENVELOPE_FIELDS
                or not CHANNEL_ENVELOPE_REQUIRED <= set(entry)):
            raise PlanError(
                "INVALID_VALUE",
                "channel_envelopes entries are {channel, expected_channel_name, expected_before, envelope?, "
                "enabled?, predelay?, attack?, hold?, decay?, sustain?, release?, amount?, "
                "lfo_predelay?, lfo_attack?, lfo_amount?, lfo_speed?, lfo_shape?, "
                "attack_tension?, decay_tension?, release_tension?}",
            )
        ch = int(_number(entry["channel"], "channel_envelopes[].channel", None, 0, True))
        env_name = entry.get("envelope", "volume")
        if not isinstance(env_name, str) or env_name not in CHANNEL_ENVELOPE_NAMES:
            raise PlanError(
                "INVALID_VALUE",
                f"channel_envelopes[].envelope must be one of {list(CHANNEL_ENVELOPE_NAMES)}",
            )
        if (ch, env_name) in seen:
            raise PlanError("INVALID_VALUE", f"channel {ch} envelope {env_name!r} appears twice in channel_envelopes")
        seen.add((ch, env_name))
        expected_name = entry["expected_channel_name"]
        if not isinstance(expected_name, str):
            raise PlanError("INVALID_VALUE", "expected_channel_name must be text")
        wanted = {k: entry[k] for k in _FMT_CHANNEL_ENVELOPE_FIELDS if k in entry}
        if not wanted:
            raise PlanError(
                "INVALID_VALUE",
                f"channel_envelopes requires at least one of {list(_FMT_CHANNEL_ENVELOPE_FIELDS)}",
            )
        for k, v in wanted.items():
            if k == "enabled":
                if type(v) is not bool:
                    raise PlanError("INVALID_VALUE", "channel_envelopes[].enabled must be boolean")
            elif type(v) is not int:
                raise PlanError("INVALID_VALUE", f"channel_envelopes[].{k} must be an integer")
        expected_before = entry["expected_before"]
        if not isinstance(expected_before, dict) or set(expected_before) != set(wanted):
            raise PlanError("INVALID_VALUE", f"expected_before must contain exactly {sorted(wanted)}")
        for k in wanted:
            if k == "enabled":
                if type(expected_before[k]) is not bool:
                    raise PlanError("INVALID_VALUE", "expected_before.enabled must be boolean")
            elif type(expected_before[k]) is not int:
                raise PlanError("INVALID_VALUE", f"expected_before.{k} must be an integer")
        validated.append((ch, env_name, expected_name, wanted, expected_before))
    report = []
    for ch, env_name, expected_name, wanted, expected_before in validated:
        meta = channels.get(ch)
        if meta is None or meta.get("name", "") != expected_name:
            raise PlanError(
                "CHANNEL_IDENTITY_MISMATCH",
                f"channel {ch} is named {None if meta is None else meta.get('name', '')!r}, expected {expected_name!r}",
            )
        try:
            res = project.set_channel_envelope_raw(
                ch,
                envelope=env_name,
                expected_before=expected_before,
                **wanted,
            )
        except FlpError as exc:
            code = "STALE_EXPECTATION" if str(exc).startswith("stale expectation") else "CHANNEL_ENVELOPE_REFUSED"
            raise PlanError(code, str(exc)) from exc
        report.append({**res, "name": meta.get("name", "")})
    return report


def _apply_channel_presets(project: Project, channels: dict, plan: dict, base_dir: Path, workspace_root: Path) -> list[dict]:
    """Give existing plug-in channels another preset of the same plug-in, taken from a donor FLP."""
    entries = plan.get("channel_presets", [])
    if "channel_presets" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "channel_presets needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > 64:
        raise PlanError("INVALID_VALUE", "channel_presets must be a list of at most 64 entries")
    fields = {"channel", "expected_channel_name", "donor_flp", "donor_sha256", "donor_channel"}
    report, seen, root = [], set(), Path(workspace_root).resolve()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != fields:
            raise PlanError("INVALID_VALUE", f"channel_presets entries are {sorted(fields)}")
        ch = int(_number(entry["channel"], "channel_presets[].channel", None, 0, True))
        number = int(_number(entry["donor_channel"], "channel_presets[].donor_channel", None, 0, True))
        if ch in seen:
            raise PlanError("INVALID_VALUE", f"channel {ch} appears twice in channel_presets")
        seen.add(ch)
        if channels.get(ch, {}).get("name") != entry["expected_channel_name"]:
            raise PlanError("CHANNEL_IDENTITY_MISMATCH",
                            f"channel {ch} is named {channels.get(ch, {}).get('name')!r}, expected {entry['expected_channel_name']!r}")
        if not isinstance(entry["donor_flp"], str) or not entry["donor_flp"]:
            raise PlanError("INVALID_VALUE", "channel_presets[].donor_flp must be non-empty text")
        path = (base_dir / entry["donor_flp"]).resolve()
        if not path.is_relative_to(root):
            raise PlanError("DONOR_OUTSIDE_WORKSPACE", "the donor FLP must lie inside the workspace")
        if path.suffix.lower() != ".flp" or not path.is_file():
            raise PlanError("DONOR_MISSING", f"donor FLP not found: {entry['donor_flp']}")
        if path.stat().st_size > MAX_DONOR_FLP_BYTES:
            raise PlanError("DONOR_UNSUPPORTED", "donor FLP is larger than 128 MB")
        data = path.read_bytes()
        if _sha(data) != entry["donor_sha256"]:
            raise PlanError("DONOR_HASH_MISMATCH", f"donor FLP is {_sha(data)}")
        try:
            row = project.set_channel_plugin_state_from(Project.parse(data), number, ch)
        except FlpError as exc:
            raise PlanError("PRESET_REFUSED", str(exc)) from exc
        report.append({**row, "name": entry["expected_channel_name"], "donor_sha256": entry["donor_sha256"]})
    return report


def _apply_channel_sampler(project: Project, channels: dict, plan: dict) -> list[dict]:
    """Sampler settings (reverse, normalize, start, stretching ...) and glide of listed channels."""
    entries = plan.get("channel_sampler", [])
    if "channel_sampler" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "channel_sampler needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > 64:
        raise PlanError("INVALID_VALUE", "channel_sampler must be a list of at most 64 entries")
    report, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"channel", "expected_channel_name", "settings"}:
            raise PlanError("INVALID_VALUE", "channel_sampler entries are {channel, expected_channel_name, settings}")
        ch = int(_number(entry["channel"], "channel_sampler[].channel", None, 0, True))
        if ch in seen:
            raise PlanError("INVALID_VALUE", f"channel {ch} appears twice in channel_sampler")
        seen.add(ch)
        if channels.get(ch, {}).get("name") != entry["expected_channel_name"]:
            raise PlanError("CHANNEL_IDENTITY_MISMATCH",
                            f"channel {ch} is named {channels.get(ch, {}).get('name')!r}, expected {entry['expected_channel_name']!r}")
        try:
            report.append({**project.set_channel_sampler(ch, entry["settings"]), "name": entry["expected_channel_name"]})
        except FlpError as exc:
            raise PlanError("SAMPLER_REFUSED", str(exc)) from exc
    return report


def _apply_channel_samples(project: Project, channels: dict, plan: dict, workspace_root: Path) -> list[dict]:
    """Replace the sample path of listed sampler channels in place; return what changed.

    Entries are {channel, expected_channel_name, sample}. The channel identity is checked like
    channel_levels; plugin, audio-clip and automation channels are refused, as is a sample that is
    missing, unreadable, or outside the workspace and the FL factory-data root.
    """
    entries = plan.get("channel_samples", [])
    if "channel_samples" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "channel_samples needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "channel_samples must be a list")
    report, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"channel", "expected_channel_name", "sample"}:
            raise PlanError("INVALID_VALUE", "channel_samples entries are {channel, expected_channel_name, sample}")
        ch = int(_number(entry["channel"], "channel_samples[].channel", None, 0, True))
        if ch in seen:
            raise PlanError("INVALID_VALUE", f"channel {ch} appears twice in channel_samples")
        seen.add(ch)
        try:
            resolved = resolve_generator(channels, entry["expected_channel_name"])
        except FlpError as exc:
            raise PlanError("CHANNEL_IDENTITY_MISMATCH", str(exc)) from exc
        if resolved != ch:
            raise PlanError("CHANNEL_IDENTITY_MISMATCH",
                            f"channel {ch} no longer identifies {entry['expected_channel_name']!r}; now {resolved}")
        try:
            file, text = resolve_sample(entry["sample"], workspace_root)
            info = wav_info(file)
        except SampleError as exc:
            raise PlanError(exc.code, f"channel {ch}: {exc.message}") from exc
        try:
            before = project.channel_sample_path(ch)
            project.set_channel_sample_path(ch, text)
        except FlpError as exc:
            raise PlanError("UNSUPPORTED_CHANNEL", str(exc)) from exc
        report.append({"channel": ch, "name": entry["expected_channel_name"], "sample_before": before,
                       "sample": text, "path": str(file), **info})
    return report


def _apply_mixer_levels(project: Project, plan: dict) -> list[dict]:
    """Scale the volume of listed mixer inserts in place; return what changed.

    Entries are {insert, expected_insert_name, level}; `level` multiplies the template's raw
    insert volume (relative, so the sha-guarded template stays the reference). The insert name
    ('' for an unnamed insert) must match the file. The master insert, a result above 12800 and
    two entries for one insert are errors, never clamped.
    """
    entries = plan.get("mixer_levels", [])
    if "mixer_levels" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "mixer_levels needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "mixer_levels must be a list")
    report, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"insert", "expected_insert_name", "level"}:
            raise PlanError("INVALID_VALUE", "mixer_levels entries are {insert, expected_insert_name, level}")
        insert = int(_number(entry["insert"], "mixer_levels[].insert", None, 0, True))
        if insert == 0:
            raise PlanError("INVALID_VALUE", "the master insert cannot be levelled")
        if insert in seen:
            raise PlanError("INVALID_VALUE", f"insert {insert} appears twice in mixer_levels")
        seen.add(insert)
        expected = entry["expected_insert_name"]
        if not isinstance(expected, str):
            raise PlanError("INVALID_VALUE", "expected_insert_name must be a string ('' for an unnamed insert)")
        level = _number(entry["level"], "mixer_levels[].level")
        if not MIXER_LEVEL_MIN <= level <= MIXER_LEVEL_MAX:
            raise PlanError("INVALID_VALUE", f"level {level} is outside {MIXER_LEVEL_MIN}..{MIXER_LEVEL_MAX}")
        try:
            name = project.mixer_insert_name(insert)
            if name is None:
                raise PlanError("INSERT_IDENTITY_MISMATCH", f"insert {insert} does not exist in the template")
            if name != expected:
                raise PlanError("INSERT_IDENTITY_MISMATCH",
                                f"insert {insert} is named {name!r}, plan expects {expected!r}")
            before = project.mixer_volume_raw(insert)
            if before is None:
                raise PlanError("UNSUPPORTED_TEMPLATE", f"insert {insert} has no volume record")
            after = round(before * level)
            if after > MIXER_VOLUME_MAX_RAW:
                raise PlanError("LEVEL_EXCEEDS_MAX",
                                f"insert {insert}: {before} x {level} = {after} exceeds the maximum {MIXER_VOLUME_MAX_RAW}")
            project.set_mixer_volume_raw(insert, after)
        except FlpError as exc:
            raise PlanError("UNSUPPORTED_TEMPLATE", str(exc)) from exc
        report.append({"insert": insert, "name": name, "level": level, "raw_before": before, "raw_after": after})
    return report


MIXER_FX_CHAIN_REQUIRED = {
    "id", "donor_flp", "donor_sha256", "donor_insert", "expected_donor_insert_name",
    "target_insert", "expected_target_insert_name",
}
MIXER_FX_CHAIN_FLAGS = {"allow_master", "replace_chain", "copy_eq", "copy_stereo_separation", "allow_wrappers"}
MIXER_FX_CHAIN_FIELDS = MIXER_FX_CHAIN_REQUIRED | MIXER_FX_CHAIN_FLAGS


# effect chains that ship with the package (mix_setup): the only donor allowed outside the workspace
BUNDLED_FX_BANK = Path(__file__).resolve().parent.parent / "data" / "mix_chains.flp"


def _rel_display(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _mixer_insert_snapshot(project: Project, insert: int) -> dict:
    info = project.mixer_info(include_empty=True)
    if not info.get("supported"):
        raise PlanError("MIXER_FX_CHAIN_REFUSED", info.get("reason", "mixer layout unsupported"))
    found = next((row for row in info["inserts"] if row["insert"] == insert), None)
    if found is None:
        raise PlanError("MIXER_FX_CHAIN_REFUSED", f"insert {insert} missing from mixer info")
    return found


def _apply_mixer_fx_chains(project: Project, plan: dict, base_dir: Path,
                           workspace_root: Path) -> tuple[list[dict], list[dict]]:
    """Copy FL-native FX chains from donor FLPs into target mixer inserts; returns ``(report, verify_checks)``."""
    entries = plan.get("mixer_fx_chains", [])
    if "mixer_fx_chains" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "mixer_fx_chains needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "mixer_fx_chains must be a list")
    if len(entries) > 16:
        raise PlanError("INVALID_VALUE", "at most 16 mixer_fx_chains")
    report, checks, seen_ids, seen_targets, parsed = [], [], set(), set(), {}
    root = Path(workspace_root).resolve()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - MIXER_FX_CHAIN_FIELDS
                or not MIXER_FX_CHAIN_REQUIRED <= set(entry)):
            raise PlanError(
                "INVALID_VALUE",
                "mixer_fx_chains entries are {id, donor_flp, donor_sha256, donor_insert, "
                "expected_donor_insert_name, target_insert, expected_target_insert_name, "
                "allow_master?, replace_chain?, copy_eq?, copy_stereo_separation?, allow_wrappers?}",
            )
        cid = entry["id"]
        if not isinstance(cid, str) or not cid or cid in seen_ids:
            raise PlanError("INVALID_VALUE", "mixer_fx_chains ids must be unique strings")
        seen_ids.add(cid)
        for key in ("donor_flp", "donor_sha256"):
            if not isinstance(entry[key], str) or not entry[key]:
                raise PlanError("INVALID_VALUE", f"mixer_fx_chains[].{key} must be non-empty text", cid)
        for key in ("expected_donor_insert_name", "expected_target_insert_name"):
            if not isinstance(entry[key], str):
                raise PlanError("INVALID_VALUE", f"mixer_fx_chains[].{key} must be text ('' for unnamed)", cid)
        for key in MIXER_FX_CHAIN_FLAGS:
            if key in entry and not isinstance(entry[key], bool):
                raise PlanError("INVALID_VALUE", f"mixer_fx_chains[].{key} must be boolean", cid)
        donor_insert = int(_number(entry["donor_insert"], "mixer_fx_chains[].donor_insert", cid, 0, True))
        target_insert = int(_number(entry["target_insert"], "mixer_fx_chains[].target_insert", cid, 0, True))
        if target_insert in seen_targets:
            raise PlanError("INVALID_VALUE", f"target_insert {target_insert} appears twice in mixer_fx_chains", cid)
        seen_targets.add(target_insert)
        given = Path(entry["donor_flp"])
        path = (given if given.is_absolute() else base_dir / given).resolve()
        if not path.is_relative_to(root) and path != BUNDLED_FX_BANK:
            raise PlanError("DONOR_OUTSIDE_WORKSPACE", "the donor FLP must lie inside the workspace", cid)
        if path.suffix.lower() != ".flp" or not path.is_file():
            raise PlanError("DONOR_MISSING", f"donor FLP not found: {entry['donor_flp']}", cid)
        if path not in parsed:
            if path.stat().st_size > MAX_DONOR_FLP_BYTES:
                raise PlanError("DONOR_UNSUPPORTED", "donor FLP is larger than 128 MB", cid)
            data = path.read_bytes()
            try:
                parsed[path] = (Project.parse(data), _sha(data))
            except FlpError as exc:
                raise PlanError("DONOR_UNSUPPORTED", f"cannot read the donor FLP: {exc}", cid) from exc
        donor, sha = parsed[path]
        if sha != entry["donor_sha256"]:
            raise PlanError("DONOR_HASH_MISMATCH", f"donor FLP is {sha}", cid)
        donor_name = donor.mixer_insert_name(donor_insert)
        if donor_name is None:
            raise PlanError("INSERT_IDENTITY_MISMATCH", f"donor insert {donor_insert} does not exist", cid)
        if not mixer_insert_name_matches(donor_insert, donor_name, entry["expected_donor_insert_name"]):
            raise PlanError(
                "INSERT_IDENTITY_MISMATCH",
                f"donor insert {donor_insert} is named {donor_name!r}, expected {entry['expected_donor_insert_name']!r}",
                cid,
            )
        target_name = project.mixer_insert_name(target_insert)
        if target_name is None:
            raise PlanError("INSERT_IDENTITY_MISMATCH", f"target insert {target_insert} does not exist", cid)
        if not mixer_insert_name_matches(target_insert, target_name, entry["expected_target_insert_name"]):
            raise PlanError(
                "INSERT_IDENTITY_MISMATCH",
                f"target insert {target_insert} is named {target_name!r}, expected {entry['expected_target_insert_name']!r}",
                cid,
            )
        allow_master = bool(entry.get("allow_master", False))
        replace_chain = bool(entry.get("replace_chain", False))
        copy_eq = bool(entry.get("copy_eq", False))
        copy_stereo = bool(entry.get("copy_stereo_separation", False))
        allow_wrappers = bool(entry.get("allow_wrappers", False))
        try:
            cloned = project.clone_mixer_fx_chain(
                donor, donor_insert, target_insert,
                allow_master=allow_master, replace_chain=replace_chain,
                copy_eq=copy_eq, copy_stereo_separation=copy_stereo,
                allow_wrappers=allow_wrappers,
            )
        except FlpError as exc:
            raise PlanError("MIXER_FX_CHAIN_REFUSED", str(exc), cid) from exc
        snap = _mixer_insert_snapshot(project, target_insert)
        checks.append({
            "target_insert": target_insert,
            "slots": cloned["plugins"],
            "eq": snap["eq"] if copy_eq else None,
            "stereo_separation_raw": snap["stereo_separation_raw"] if copy_stereo else None,
        })
        report.append({
            "id": cid,
            "donor_flp": _rel_display(path, root),
            "donor_sha256": sha,
            "donor_insert": donor_insert,
            "donor_insert_name": "Master" if (donor_insert == 0 and not donor_name) else donor_name,
            "target_insert": target_insert,
            "target_insert_name": "Master" if (target_insert == 0 and not target_name) else target_name,
            "allow_master": allow_master,
            "replace_chain": replace_chain,
            "copy_eq": copy_eq,
            "copy_stereo_separation": copy_stereo,
            "allow_wrappers": allow_wrappers,
            "plugins": cloned["plugins"],
            "replaced_plugins": cloned["replaced_plugins"],
            **({"wrapped_plugins": cloned["wrapped_plugins"]} if cloned.get("wrapped_plugins") else {}),
            "automation_excluded": True,
            "sends_excluded": True,
            "donor_automation_excluded": cloned.get("donor_automation_excluded", []),
            **({"donor_unrecognized_automation": cloned["donor_unrecognized_automation"]}
               if cloned.get("donor_unrecognized_automation") else {}),
        })
    return report, checks


MIXER_SLOT_REQUIRED = {"insert", "expected_insert_name", "slot", "expected_plugin", "mix_raw"}
MIXER_SLOT_FIELDS = MIXER_SLOT_REQUIRED | {"allow_master"}
MIXER_PARAM_SCALAR_KEYS = ("volume_raw", "pan_raw", "stereo_separation_raw")
MIXER_PARAM_SWITCH_KEYS = ("polarity", "swap_channels", "slots_enabled")
MIXER_PARAM_KEYS = set(MIXER_PARAM_SCALAR_KEYS) | set(MIXER_PARAM_SWITCH_KEYS) | {"eq"}
MIXER_PARAM_REQUIRED = {"insert", "expected_insert_name", "expected_before"}
MIXER_PARAM_FIELDS = MIXER_PARAM_REQUIRED | MIXER_PARAM_KEYS | {"allow_master"}
MIXER_SEND_REQUIRED = {
    "insert", "to_insert", "expected_insert_name", "expected_to_insert_name", "enabled", "expected_before",
}
MIXER_SEND_FIELDS = MIXER_SEND_REQUIRED | {"level_raw"}
CLEAR_PATTERN_REQUIRED = {"pattern", "expected_name", "expected_note_count"}
CLEAR_PATTERN_FIELDS = CLEAR_PATTERN_REQUIRED | {"channel", "expected_channel_name", "remove_automation"}
DELETE_PATTERN_REQUIRED = {"pattern", "expected_name"}
DELETE_PATTERN_FIELDS = DELETE_PATTERN_REQUIRED | {"remove_clips", "remove_automation"}
DELETE_CHANNEL_REQUIRED = {"channel", "expected_name"}
DELETE_CHANNEL_FIELDS = DELETE_CHANNEL_REQUIRED | {"remove_notes", "remove_clips", "remove_automation", "remove_from_layer"}
CHANNEL_GROUP_ADD_FIELDS = {"action", "name"}
CHANNEL_GROUP_RENAME_FIELDS = {"action", "group", "expected_group_name", "new_name"}
CHANNEL_GROUP_ASSIGN_FIELDS = {"action", "channel", "expected_channel_name", "group", "expected_group_name"}
MAX_LAYER_CREATE = 16
LAYER_CREATE_REQUIRED = {"name", "donor_flp", "donor_sha256", "donor_channel", "expected_donor_channel_name"}
LAYER_CREATE_OPTIONAL = {"group", "expected_group_name", "children", "expected_child_names"}
MAX_LAYER_CHILDREN = 64
LAYER_CHILDREN_REQUIRED = {"action", "channel", "expected_name", "children"}
LAYER_CHILDREN_OPTIONAL = {"expected_children", "expected_child_names"}
FX_SLOT_REMOVE_REQUIRED = {"action", "insert", "expected_insert_name", "slot", "expected_plugin"}
FX_SLOT_REMOVE_OPTIONAL = {"allow_master"}
FX_SLOT_MOVE_REQUIRED = {"action", "insert", "expected_insert_name", "from_slot", "to_slot", "expected_plugin"}
FX_SLOT_MOVE_OPTIONAL = {"swap", "expected_to_plugin", "allow_master"}
FX_SLOT_ADD_REQUIRED = {
    "action", "donor_flp", "donor_sha256", "donor_insert", "expected_donor_insert_name",
    "donor_slot", "expected_donor_plugin", "target_insert", "expected_target_insert_name", "target_slot",
}
FX_SLOT_ADD_OPTIONAL = {"allow_master", "replace_slot", "expected_target_plugin", "allow_wrappers"}


def _apply_mixer_fx_slots(project: Project, plan: dict, base_dir: Path,
                          workspace_root: Path) -> tuple[list[dict], set[int]]:
    """Apply single-slot remove/move/add edits on mixer inserts; returns ``(report, touched_inserts)``."""
    entries = plan.get("mixer_fx_slots", [])
    if "mixer_fx_slots" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "mixer_fx_slots needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "mixer_fx_slots must be a list")
    if len(entries) > 32:
        raise PlanError("INVALID_VALUE", "at most 32 mixer_fx_slots entries")
    chain_targets = {
        c.get("target_insert")
        for c in plan.get("mixer_fx_chains", [])
        if isinstance(c, dict) and type(c.get("target_insert")) is int
    }
    report: list[dict] = []
    touched: set[int] = set()
    parsed: dict[Path, tuple[Project, str]] = {}
    root = Path(workspace_root).resolve()
    for pos, entry in enumerate(entries):
        where = f"mixer_fx_slots[{pos}]"
        if not isinstance(entry, dict):
            raise PlanError("INVALID_VALUE", f"{where} must be an object")
        action = entry.get("action")
        if action == "remove":
            req, opt = FX_SLOT_REMOVE_REQUIRED, FX_SLOT_REMOVE_OPTIONAL
        elif action == "move":
            req, opt = FX_SLOT_MOVE_REQUIRED, FX_SLOT_MOVE_OPTIONAL
        elif action == "add":
            req, opt = FX_SLOT_ADD_REQUIRED, FX_SLOT_ADD_OPTIONAL
        else:
            raise PlanError("INVALID_VALUE", f"{where}.action must be 'remove', 'move' or 'add'")
        if set(entry) - req - opt or not req <= set(entry):
            raise PlanError("INVALID_VALUE", f"{where}: expected {sorted(req)}, optional {sorted(opt)}")
        for flag in ("allow_master", "swap", "replace_slot", "allow_wrappers"):
            if flag in entry and not isinstance(entry[flag], bool):
                raise PlanError("INVALID_VALUE", f"{where}.{flag} must be boolean")
        if action == "remove":
            insert = int(_number(entry["insert"], f"{where}.insert", None, 0, True))
            slot = int(_number(entry["slot"], f"{where}.slot", None, 0, True))
            if insert in chain_targets:
                raise PlanError("MIXER_FX_SLOT_REFUSED",
                                f"insert {insert} cannot mix mixer_fx_chains and mixer_fx_slots in one plan")
            if not isinstance(entry["expected_insert_name"], str):
                raise PlanError("INVALID_VALUE", f"{where}.expected_insert_name must be text")
            if not isinstance(entry["expected_plugin"], str) or not entry["expected_plugin"]:
                raise PlanError("INVALID_VALUE", f"{where}.expected_plugin must be non-empty text")
            actual_name = project.mixer_insert_name(insert)
            if actual_name is None or not mixer_insert_name_matches(insert, actual_name, entry["expected_insert_name"]):
                raise PlanError("INSERT_IDENTITY_MISMATCH",
                                f"insert {insert} {'does not exist' if actual_name is None else f'is named {actual_name!r}'}, expected {entry['expected_insert_name']!r}")
            try:
                res = project.remove_mixer_fx_slot(
                    insert, slot, expected_plugin=entry["expected_plugin"],
                    allow_master=bool(entry.get("allow_master", False)),
                )
            except FlpError as exc:
                code = "SLOT_IDENTITY_MISMATCH" if " holds " in str(exc) else "MIXER_FX_SLOT_REFUSED"
                raise PlanError(code, str(exc)) from exc
            touched.add(insert)
            report.append(res)
        elif action == "move":
            insert = int(_number(entry["insert"], f"{where}.insert", None, 0, True))
            from_slot = int(_number(entry["from_slot"], f"{where}.from_slot", None, 0, True))
            to_slot = int(_number(entry["to_slot"], f"{where}.to_slot", None, 0, True))
            if insert in chain_targets:
                raise PlanError("MIXER_FX_SLOT_REFUSED",
                                f"insert {insert} cannot mix mixer_fx_chains and mixer_fx_slots in one plan")
            if not isinstance(entry["expected_insert_name"], str):
                raise PlanError("INVALID_VALUE", f"{where}.expected_insert_name must be text")
            if not isinstance(entry["expected_plugin"], str) or not entry["expected_plugin"]:
                raise PlanError("INVALID_VALUE", f"{where}.expected_plugin must be non-empty text")
            if "expected_to_plugin" in entry and entry["expected_to_plugin"] is not None \
                    and not isinstance(entry["expected_to_plugin"], str):
                raise PlanError("INVALID_VALUE", f"{where}.expected_to_plugin must be text")
            actual_name = project.mixer_insert_name(insert)
            if actual_name is None or not mixer_insert_name_matches(insert, actual_name, entry["expected_insert_name"]):
                raise PlanError("INSERT_IDENTITY_MISMATCH",
                                f"insert {insert} {'does not exist' if actual_name is None else f'is named {actual_name!r}'}, expected {entry['expected_insert_name']!r}")
            try:
                res = project.move_mixer_fx_slot(
                    insert, from_slot, to_slot,
                    expected_plugin=entry["expected_plugin"],
                    swap=bool(entry.get("swap", False)),
                    expected_to_plugin=entry.get("expected_to_plugin"),
                    allow_master=bool(entry.get("allow_master", False)),
                )
            except FlpError as exc:
                code = "SLOT_IDENTITY_MISMATCH" if " holds " in str(exc) else "MIXER_FX_SLOT_REFUSED"
                raise PlanError(code, str(exc)) from exc
            touched.add(insert)
            report.append(res)
        else:
            donor_insert = int(_number(entry["donor_insert"], f"{where}.donor_insert", None, 0, True))
            donor_slot = int(_number(entry["donor_slot"], f"{where}.donor_slot", None, 0, True))
            target_insert = int(_number(entry["target_insert"], f"{where}.target_insert", None, 0, True))
            target_slot = int(_number(entry["target_slot"], f"{where}.target_slot", None, 0, True))
            if target_insert in chain_targets:
                raise PlanError("MIXER_FX_SLOT_REFUSED",
                                f"insert {target_insert} cannot mix mixer_fx_chains and mixer_fx_slots in one plan")
            for key in ("donor_flp", "donor_sha256", "expected_donor_plugin"):
                if not isinstance(entry[key], str) or not entry[key]:
                    raise PlanError("INVALID_VALUE", f"{where}.{key} must be non-empty text")
            for key in ("expected_donor_insert_name", "expected_target_insert_name"):
                if not isinstance(entry[key], str):
                    raise PlanError("INVALID_VALUE", f"{where}.{key} must be text")
            if "expected_target_plugin" in entry and entry["expected_target_plugin"] is not None \
                    and not isinstance(entry["expected_target_plugin"], str):
                raise PlanError("INVALID_VALUE", f"{where}.expected_target_plugin must be text")
            given = Path(entry["donor_flp"])
            path = (given if given.is_absolute() else base_dir / given).resolve()
            if not path.is_relative_to(root):
                raise PlanError("DONOR_OUTSIDE_WORKSPACE", "the donor FLP must lie inside the workspace")
            if path.suffix.lower() != ".flp" or not path.is_file():
                raise PlanError("DONOR_MISSING", f"donor FLP not found: {entry['donor_flp']}")
            if path not in parsed:
                if path.stat().st_size > MAX_DONOR_FLP_BYTES:
                    raise PlanError("DONOR_UNSUPPORTED", "donor FLP is larger than 128 MB")
                data = path.read_bytes()
                try:
                    parsed[path] = (Project.parse(data), _sha(data))
                except FlpError as exc:
                    raise PlanError("DONOR_UNSUPPORTED", f"cannot read the donor FLP: {exc}") from exc
            donor, sha = parsed[path]
            if sha != entry["donor_sha256"]:
                raise PlanError("DONOR_HASH_MISMATCH", f"donor FLP is {sha}")
            d_name = donor.mixer_insert_name(donor_insert)
            if d_name is None or not mixer_insert_name_matches(donor_insert, d_name, entry["expected_donor_insert_name"]):
                raise PlanError("INSERT_IDENTITY_MISMATCH",
                                f"donor insert {donor_insert} {'does not exist' if d_name is None else f'is named {d_name!r}'}, "
                                f"expected {entry['expected_donor_insert_name']!r}")
            t_name = project.mixer_insert_name(target_insert)
            if t_name is None or not mixer_insert_name_matches(target_insert, t_name, entry["expected_target_insert_name"]):
                raise PlanError("INSERT_IDENTITY_MISMATCH",
                                f"target insert {target_insert} {'does not exist' if t_name is None else f'is named {t_name!r}'}, "
                                f"expected {entry['expected_target_insert_name']!r}")
            try:
                res = project.add_mixer_fx_slot_from(
                    donor, donor_insert, donor_slot, target_insert, target_slot,
                    expected_donor_plugin=entry["expected_donor_plugin"],
                    allow_master=bool(entry.get("allow_master", False)),
                    replace_slot=bool(entry.get("replace_slot", False)),
                    expected_target_plugin=entry.get("expected_target_plugin"),
                    allow_wrappers=bool(entry.get("allow_wrappers", False)),
                )
            except FlpError as exc:
                code = "SLOT_IDENTITY_MISMATCH" if " holds " in str(exc) else "MIXER_FX_SLOT_REFUSED"
                raise PlanError(code, str(exc)) from exc
            res["donor_flp"] = _rel_display(path, root)
            res["donor_sha256"] = sha
            touched.add(target_insert)
            report.append(res)
    return report, touched


def _apply_automation_clips(project: Project, plan: dict) -> list[dict]:
    """Replace the points of existing automation clips (channel type 5, event 234)."""
    entries = plan.get("automation_clips", [])
    if "automation_clips" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "automation_clips needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > 32:
        raise PlanError("INVALID_VALUE", "automation_clips must be a list of at most 32 entries")
    if entries and plan.get("delete_channels"):
        raise PlanError("INVALID_VALUE", "automation_clips cannot be combined with delete_channels in the same plan")
    out: list[dict] = []
    for pos, entry in enumerate(entries):
        where = f"automation_clips[{pos}]"
        if not isinstance(entry, dict) or set(entry) != {"channel", "expected_name", "points"}:
            raise PlanError("INVALID_VALUE", f"{where}: entries are {{channel, expected_name, points}}")
        channel = int(_number(entry["channel"], f"{where}.channel", None, 0, True))
        if any(row["channel"] == channel for row in out):
            raise PlanError("INVALID_VALUE", f"channel {channel} appears twice in automation_clips")
        try:
            row = project.set_automation_clip_points(channel, entry["points"], expected_name=entry["expected_name"])
        except FlpError as exc:
            code = "CHANNEL_IDENTITY_MISMATCH" if " is named " in str(exc) else "AUTOMATION_CLIP_REFUSED"
            raise PlanError(code, f"{where}: {exc}") from exc
        if not row["playlist_clips"]:
            row["warning"] = "this automation clip is not on the playlist, so FL will not play it"
        out.append(row)
    return out


def _apply_delete_channels(project: Project, plan: dict) -> dict | None:
    """Delete channels and renumber surviving indexes; refuses combining with channel-index edits in one plan."""
    entries = plan.get("delete_channels", [])
    if "delete_channels" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "delete_channels needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "delete_channels must be a list")
    if not entries:
        return None
    if len(entries) > 32:
        raise PlanError("INVALID_VALUE", "at most 32 delete_channels entries")
    for conflict in ("new_channels", "donor_channels", "layer_create", "layer_children", "new_patterns", "channel_levels", "channel_samples", "channel_sampler", "channel_presets"):
        if plan.get(conflict):
            raise PlanError("DELETE_CHANNEL_REFUSED",
                            f"delete_channels cannot be combined with {conflict} in the same plan")
    for clip in plan.get("clips", []):
        if isinstance(clip, dict) and isinstance(clip.get("source"), dict):
            if "channel" in clip["source"] or "new_channel" in clip["source"]:
                raise PlanError("DELETE_CHANNEL_REFUSED",
                                "delete_channels cannot be combined with audio clips in the same plan")
    validated = []
    seen: set[int] = set()
    for pos, entry in enumerate(entries):
        where = f"delete_channels[{pos}]"
        if not isinstance(entry, dict) or set(entry) - DELETE_CHANNEL_FIELDS or not DELETE_CHANNEL_REQUIRED <= set(entry):
            raise PlanError("INVALID_VALUE",
                            f"{where}: entries are {{channel, expected_name, remove_notes?, remove_clips?, remove_automation?, remove_from_layer?}}")
        ch = int(_number(entry["channel"], f"{where}.channel", None, 0, True))
        if ch in seen:
            raise PlanError("INVALID_VALUE", f"channel {ch} appears twice in delete_channels")
        seen.add(ch)
        if not isinstance(entry["expected_name"], str):
            raise PlanError("INVALID_VALUE", f"{where}.expected_name must be text")
        for flag in ("remove_notes", "remove_clips", "remove_automation", "remove_from_layer"):
            if flag in entry and not isinstance(entry[flag], bool):
                raise PlanError("INVALID_VALUE", f"{where}.{flag} must be boolean")
        validated.append({
            "channel": ch,
            "expected_name": entry["expected_name"],
            "remove_notes": bool(entry.get("remove_notes", False)),
            "remove_clips": bool(entry.get("remove_clips", False)),
            "remove_automation": bool(entry.get("remove_automation", False)),
            "remove_from_layer": bool(entry.get("remove_from_layer", False)),
        })
    try:
        return project.delete_channels(validated)
    except FlpError as exc:
        code = "CHANNEL_IDENTITY_MISMATCH" if " is named " in str(exc) else "DELETE_CHANNEL_REFUSED"
        raise PlanError(code, str(exc)) from exc


def _apply_channel_groups(project: Project, plan: dict) -> list[dict]:
    """Add, rename, or assign channel groups (events 231/145). Deleting groups is refused."""
    entries = plan.get("channel_groups", [])
    if "channel_groups" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "channel_groups needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > 64:
        raise PlanError("INVALID_VALUE", "channel_groups must be a list of at most 64 entries")
    if not entries:
        return []
    if plan.get("delete_channels"):
        raise PlanError("CHANNEL_GROUP_REFUSED", "channel_groups cannot be combined with delete_channels in the same plan")
    report: list[dict] = []
    for pos, entry in enumerate(entries):
        where = f"channel_groups[{pos}]"
        if not isinstance(entry, dict):
            raise PlanError("INVALID_VALUE", f"{where} must be an object")
        action = entry.get("action")
        try:
            if action == "add":
                if set(entry) != CHANNEL_GROUP_ADD_FIELDS:
                    raise PlanError("INVALID_VALUE", f"{where}: action 'add' requires {sorted(CHANNEL_GROUP_ADD_FIELDS)}")
                report.append(project.add_channel_group(entry["name"]))
            elif action == "rename":
                if set(entry) != CHANNEL_GROUP_RENAME_FIELDS:
                    raise PlanError("INVALID_VALUE", f"{where}: action 'rename' requires {sorted(CHANNEL_GROUP_RENAME_FIELDS)}")
                group = int(_number(entry["group"], f"{where}.group", None, 0, True))
                report.append(project.rename_channel_group(
                    group, entry["new_name"], expected_group_name=entry["expected_group_name"],
                ))
            elif action == "assign":
                if set(entry) != CHANNEL_GROUP_ASSIGN_FIELDS:
                    raise PlanError("INVALID_VALUE", f"{where}: action 'assign' requires {sorted(CHANNEL_GROUP_ASSIGN_FIELDS)}")
                channel = int(_number(entry["channel"], f"{where}.channel", None, 0, True))
                group = int(_number(entry["group"], f"{where}.group", None, 0, True))
                report.append(project.set_channel_group(
                    channel, group,
                    expected_channel_name=entry["expected_channel_name"],
                    expected_group_name=entry["expected_group_name"],
                ))
            else:
                raise PlanError("INVALID_VALUE", f"{where}.action must be 'add', 'rename' or 'assign' (deleting groups is not supported)")
        except FlpError as exc:
            msg = str(exc)
            if re.match(r"channel group \d+ is named ", msg):
                code = "GROUP_IDENTITY_MISMATCH"
            elif re.match(r"channel \d+ is named ", msg):
                code = "CHANNEL_IDENTITY_MISMATCH"
            else:
                code = "CHANNEL_GROUP_REFUSED"
            raise PlanError(code, f"{where}: {msg}") from exc
    # Numbers in the request (and in group, group_before, group_after) count new groups after the existing ones; the file is written in FL's order.
    final = project.sort_channel_groups()
    for row in report:
        row["final_group"] = final[row["group_after"] if row["action"] == "assign" else row["group"]]
    return report


def _apply_layer_create(
    project: Project,
    channels: dict,
    plan: dict,
    base_dir: Path,
    workspace_root: Path,
) -> list[dict]:
    """Create new Layer channels (type 3) by cloning a donor Layer; never copies donor child indices."""
    entries = plan.get("layer_create", [])
    if "layer_create" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "layer_create needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > MAX_LAYER_CREATE:
        raise PlanError("INVALID_VALUE", f"layer_create must be a list of at most {MAX_LAYER_CREATE} entries")
    if not entries:
        return []
    if plan.get("delete_channels"):
        raise PlanError("LAYER_CREATE_REFUSED", "layer_create cannot be combined with delete_channels in the same plan")
    root = Path(workspace_root).resolve()
    parsed: dict[Path, tuple[Project, str]] = {}
    report: list[dict] = []
    seen_names: set[str] = set()
    for pos, entry in enumerate(entries):
        where = f"layer_create[{pos}]"
        if not isinstance(entry, dict) or set(entry) - LAYER_CREATE_REQUIRED - LAYER_CREATE_OPTIONAL \
                or not LAYER_CREATE_REQUIRED <= set(entry):
            raise PlanError(
                "INVALID_VALUE",
                f"{where}: entries require {sorted(LAYER_CREATE_REQUIRED)}, optional {sorted(LAYER_CREATE_OPTIONAL)}",
            )
        name = entry["name"]
        if not isinstance(name, str) or not name or name.casefold() in seen_names:
            raise PlanError("INVALID_VALUE", f"{where}.name: must be a unique non-empty string")
        seen_names.add(name.casefold())
        for key in ("donor_flp", "donor_sha256"):
            if not isinstance(entry[key], str) or not entry[key]:
                raise PlanError("INVALID_VALUE", f"{where}.{key} must be non-empty text")
        if len(entry["donor_sha256"]) != 64:
            raise PlanError("INVALID_VALUE", f"{where}.donor_sha256 must be 64-char hex sha256")
        if not isinstance(entry["expected_donor_channel_name"], str):
            raise PlanError("INVALID_VALUE", f"{where}.expected_donor_channel_name must be text")
        donor_idx = int(_number(entry["donor_channel"], f"{where}.donor_channel", None, 0, True))
        if ("group" in entry) != ("expected_group_name" in entry):
            raise PlanError("INVALID_VALUE", f"{where}: group and expected_group_name must be given together")
        group: int | None = None
        exp_group_name: str | None = None
        if "group" in entry:
            group = int(_number(entry["group"], f"{where}.group", None, 0, True))
            if not isinstance(entry["expected_group_name"], str):
                raise PlanError("INVALID_VALUE", f"{where}.expected_group_name must be text")
            exp_group_name = entry["expected_group_name"]
        children = entry.get("children", [])
        if not isinstance(children, list) or any(type(c) is not int or c < 0 for c in children):
            raise PlanError("INVALID_VALUE", f"{where}.children must be a list of non-negative integers")
        exp_child_names = entry.get("expected_child_names")
        if exp_child_names is not None:
            if not isinstance(exp_child_names, list) or len(exp_child_names) != len(children) \
                    or any(not isinstance(n, str) for n in exp_child_names):
                raise PlanError("INVALID_VALUE", f"{where}.expected_child_names must match children length")

        given = Path(entry["donor_flp"])
        path = (given if given.is_absolute() else base_dir / given).resolve()
        if not path.is_relative_to(root):
            raise PlanError("DONOR_OUTSIDE_WORKSPACE", f"{where}: donor FLP must lie inside the workspace")
        if path.suffix.lower() != ".flp" or not path.is_file():
            raise PlanError("DONOR_MISSING", f"{where}: donor FLP not found: {entry['donor_flp']}")
        if path not in parsed:
            if path.stat().st_size > MAX_DONOR_FLP_BYTES:
                raise PlanError("DONOR_UNSUPPORTED", f"{where}: donor FLP is larger than 128 MB")
            raw = path.read_bytes()
            try:
                parsed[path] = (Project.parse(raw), _sha(raw))
            except FlpError as exc:
                raise PlanError("DONOR_UNSUPPORTED", f"{where}: cannot read donor FLP: {exc}") from exc
        donor, sha = parsed[path]
        if sha != entry["donor_sha256"]:
            raise PlanError("DONOR_HASH_MISMATCH", f"{where}: donor FLP is {sha}")
        d_info = donor.channel_info().get(donor_idx)
        if d_info is None:
            raise PlanError("DONOR_CHANNEL_MISSING", f"{where}: donor has no channel {donor_idx}")
        if d_info.get("name", "") != entry["expected_donor_channel_name"]:
            raise PlanError(
                "DONOR_IDENTITY_MISMATCH",
                f"{where}: donor channel {donor_idx} is named {d_info.get('name', '')!r}, "
                f"expected {entry['expected_donor_channel_name']!r}",
            )
        if d_info.get("type") != 3:
            raise PlanError("LAYER_CREATE_REFUSED", f"{where}: donor channel {donor_idx} is not a Layer channel (type 3)")
        try:
            res = project.clone_layer_from(
                donor,
                donor_idx,
                name=name,
                children=children,
                group=group,
                expected_group_name=exp_group_name,
                expected_child_names=exp_child_names,
            )
        except FlpError as exc:
            msg = str(exc)
            if re.match(r"channel group \d+ is named ", msg):
                code = "GROUP_IDENTITY_MISMATCH"
            elif re.match(r"channel \d+ is named ", msg):
                code = "CHANNEL_IDENTITY_MISMATCH"
            else:
                code = "LAYER_CREATE_REFUSED"
            raise PlanError(code, f"{where}: {msg}") from exc
        new_ch = res["channel"]
        channels[new_ch] = project.channel_info()[new_ch]
        report.append({
            **res,
            "donor_flp": _rel_display(path, root),
            "donor_sha256": sha,
            "donor_channel": donor_idx,
            "donor_channel_name": entry["expected_donor_channel_name"],
        })
    return report


def _apply_layer_children(project: Project, plan: dict) -> list[dict]:
    """Add, remove, or replace event 94 children on existing (or newly created) Layer channels."""
    entries = plan.get("layer_children", [])
    if "layer_children" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "layer_children needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > MAX_LAYER_CHILDREN:
        raise PlanError("INVALID_VALUE", f"layer_children must be a list of at most {MAX_LAYER_CHILDREN} entries")
    if not entries:
        return []
    if plan.get("delete_channels"):
        raise PlanError("LAYER_CHILDREN_REFUSED", "layer_children cannot be combined with delete_channels in the same plan")
    report: list[dict] = []
    for pos, entry in enumerate(entries):
        where = f"layer_children[{pos}]"
        if not isinstance(entry, dict) or set(entry) - LAYER_CHILDREN_REQUIRED - LAYER_CHILDREN_OPTIONAL \
                or not LAYER_CHILDREN_REQUIRED <= set(entry):
            raise PlanError(
                "INVALID_VALUE",
                f"{where}: entries require {sorted(LAYER_CHILDREN_REQUIRED)}, optional {sorted(LAYER_CHILDREN_OPTIONAL)}",
            )
        action = entry["action"]
        if action not in ("add", "remove", "set"):
            raise PlanError("INVALID_VALUE", f"{where}.action must be 'add', 'remove' or 'set'")
        channel = int(_number(entry["channel"], f"{where}.channel", None, 0, True))
        if not isinstance(entry["expected_name"], str):
            raise PlanError("INVALID_VALUE", f"{where}.expected_name must be text")
        children = entry["children"]
        if not isinstance(children, list) or any(type(c) is not int or c < 0 for c in children):
            raise PlanError("INVALID_VALUE", f"{where}.children must be a list of non-negative integers")
        exp_children = entry.get("expected_children")
        if exp_children is not None:
            if not isinstance(exp_children, list) or any(type(c) is not int or c < 0 for c in exp_children):
                raise PlanError("INVALID_VALUE", f"{where}.expected_children must be a list of non-negative integers")
        exp_child_names = entry.get("expected_child_names")
        if exp_child_names is not None:
            if not isinstance(exp_child_names, list) or len(exp_child_names) != len(children) \
                    or any(not isinstance(n, str) for n in exp_child_names):
                raise PlanError("INVALID_VALUE", f"{where}.expected_child_names must match children length")
        try:
            res = project.edit_layer_children(
                channel,
                action=action,
                children=children,
                expected_name=entry["expected_name"],
                expected_children=exp_children,
                expected_child_names=exp_child_names,
            )
        except FlpError as exc:
            msg = str(exc)
            if msg.startswith("stale expectation"):
                code = "STALE_EXPECTATION"
            elif re.match(r"channel \d+ is named ", msg):
                code = "CHANNEL_IDENTITY_MISMATCH"
            else:
                code = "LAYER_CHILDREN_REFUSED"
            raise PlanError(code, f"{where}: {msg}") from exc
        report.append(res)
    return report


def _apply_mixer_slots(project: Project, plan: dict) -> list[dict]:
    """Set FX slot mix_raw (0..12800) on occupied slots; never touches slot enabled."""
    entries = plan.get("mixer_slots", [])
    if "mixer_slots" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "mixer_slots needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "mixer_slots must be a list")
    if len(entries) > 64:
        raise PlanError("INVALID_VALUE", "at most 64 mixer_slots entries")
    report, seen = [], set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - MIXER_SLOT_FIELDS
                or not MIXER_SLOT_REQUIRED <= set(entry)):
            raise PlanError(
                "INVALID_VALUE",
                "mixer_slots entries are {insert, expected_insert_name, slot, expected_plugin, mix_raw, allow_master?}",
            )
        insert = int(_number(entry["insert"], "mixer_slots[].insert", None, 0, True))
        slot = int(_number(entry["slot"], "mixer_slots[].slot", None, 0, True))
        if (insert, slot) in seen:
            raise PlanError("INVALID_VALUE", f"insert {insert} slot {slot} appears twice in mixer_slots")
        seen.add((insert, slot))
        expected_name = entry["expected_insert_name"]
        expected_plugin = entry["expected_plugin"]
        if not isinstance(expected_name, str):
            raise PlanError("INVALID_VALUE", "expected_insert_name must be text ('' for unnamed)")
        if not isinstance(expected_plugin, str) or not expected_plugin:
            raise PlanError("INVALID_VALUE", "expected_plugin must be non-empty text")
        if "allow_master" in entry and not isinstance(entry["allow_master"], bool):
            raise PlanError("INVALID_VALUE", "allow_master must be boolean")
        mix_raw = entry["mix_raw"]
        if type(mix_raw) is not int:
            raise PlanError("INVALID_VALUE", "mix_raw must be an integer within 0..12800")
        actual_name = project.mixer_insert_name(insert)
        if actual_name is None:
            raise PlanError("INSERT_IDENTITY_MISMATCH", f"insert {insert} does not exist in the template")
        if not mixer_insert_name_matches(insert, actual_name, expected_name):
            raise PlanError("INSERT_IDENTITY_MISMATCH",
                            f"insert {insert} is named {actual_name!r}, expected {expected_name!r}")
        try:
            snap = _mixer_insert_snapshot(project, insert)
        except PlanError as exc:
            raise PlanError("MIXER_SLOT_REFUSED", exc.message) from exc
        got_slot = next((s for s in snap["slots"] if s["slot"] == slot), None)
        if got_slot is None:
            raise PlanError("SLOT_IDENTITY_MISMATCH", f"insert {insert} slot {slot} is empty")
        if got_slot["plugin"] != expected_plugin:
            raise PlanError("SLOT_IDENTITY_MISMATCH",
                            f"insert {insert} slot {slot} holds {got_slot['plugin']!r}, expected {expected_plugin!r}")
        try:
            res = project.set_mixer_slot_mix_raw(
                insert, slot, mix_raw, allow_master=bool(entry.get("allow_master", False))
            )
        except FlpError as exc:
            raise PlanError("MIXER_SLOT_REFUSED", str(exc)) from exc
        report.append({
            **res,
            "insert_name": "Master" if (insert == 0 and not actual_name) else actual_name,
            "allow_master": bool(entry.get("allow_master", False)),
        })
    return report


def _apply_mixer_params(project: Project, plan: dict) -> list[dict]:
    """Set raw volume_raw, pan_raw, stereo_separation_raw, switches (polarity/swap_channels/slots_enabled)
    and/or EQ gain_raw/freq_raw/width_raw with expected_before."""
    entries = plan.get("mixer_params", [])
    if "mixer_params" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "mixer_params needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "mixer_params must be a list")
    if len(entries) > 64:
        raise PlanError("INVALID_VALUE", "at most 64 mixer_params entries")
    report, seen = [], set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - MIXER_PARAM_FIELDS
                or not MIXER_PARAM_REQUIRED <= set(entry)):
            raise PlanError(
                "INVALID_VALUE",
                "mixer_params entries are {insert, expected_insert_name, expected_before, "
                "volume_raw?, pan_raw?, stereo_separation_raw?, polarity?, swap_channels?, slots_enabled?, eq?, allow_master?}",
            )
        insert = int(_number(entry["insert"], "mixer_params[].insert", None, 0, True))
        if insert in seen:
            raise PlanError("INVALID_VALUE", f"insert {insert} appears twice in mixer_params")
        seen.add(insert)
        expected_name = entry["expected_insert_name"]
        if not isinstance(expected_name, str):
            raise PlanError("INVALID_VALUE", "expected_insert_name must be text ('' for unnamed)")
        if "allow_master" in entry and not isinstance(entry["allow_master"], bool):
            raise PlanError("INVALID_VALUE", "allow_master must be boolean")
        scalar_wanted = {k: entry[k] for k in MIXER_PARAM_SCALAR_KEYS if k in entry}
        switch_wanted = {k: entry[k] for k in MIXER_PARAM_SWITCH_KEYS if k in entry}
        eq_wanted = entry.get("eq")
        wanted_keys = set(scalar_wanted) | set(switch_wanted) | ({"eq"} if "eq" in entry else set())
        if not wanted_keys:
            raise PlanError(
                "INVALID_VALUE",
                "mixer_params requires at least one of volume_raw, pan_raw, stereo_separation_raw, polarity, swap_channels, slots_enabled or eq",
            )
        for k, v in scalar_wanted.items():
            if type(v) is not int:
                raise PlanError("INVALID_VALUE", f"mixer_params[].{k} must be an integer")
        for k, v in switch_wanted.items():
            if type(v) is not bool:
                raise PlanError("INVALID_VALUE", f"mixer_params[].{k} must be boolean")
        if "eq" in entry:
            if not isinstance(eq_wanted, dict) or not eq_wanted:
                raise PlanError("INVALID_VALUE", "mixer_params[].eq must be a non-empty object")
            bad_bands = sorted(set(eq_wanted) - set(MIXER_EQ_BANDS))
            if bad_bands:
                raise PlanError("INVALID_VALUE", f"mixer_params[].eq has unknown band(s) {bad_bands}")
            for band, spec in eq_wanted.items():
                if not isinstance(spec, dict) or not spec:
                    raise PlanError("INVALID_VALUE", f"mixer_params[].eq.{band} must be a non-empty object")
                bad_keys = sorted(set(spec) - {"gain_raw", "freq_raw", "width_raw"})
                if bad_keys:
                    raise PlanError("INVALID_VALUE", f"mixer_params[].eq.{band} has unknown field(s) {bad_keys}")
                for fk, fv in spec.items():
                    if type(fv) is not int:
                        raise PlanError("INVALID_VALUE", f"mixer_params[].eq.{band}.{fk} must be an integer")
        expected_before = entry["expected_before"]
        if not isinstance(expected_before, dict) or set(expected_before) != wanted_keys:
            raise PlanError("INVALID_VALUE", f"expected_before must contain exactly {sorted(wanted_keys)}")
        for k in scalar_wanted:
            if type(expected_before[k]) is not int:
                raise PlanError("INVALID_VALUE", f"expected_before.{k} must be an integer")
        for k in switch_wanted:
            if type(expected_before[k]) is not bool:
                raise PlanError("INVALID_VALUE", f"expected_before.{k} must be boolean")
        if "eq" in entry:
            exp_eq = expected_before["eq"]
            if not isinstance(exp_eq, dict) or set(exp_eq) != set(eq_wanted):
                raise PlanError("INVALID_VALUE", f"expected_before.eq must contain exactly {sorted(eq_wanted)}")
            for band, spec in eq_wanted.items():
                exp_band = exp_eq[band]
                if not isinstance(exp_band, dict) or set(exp_band) != set(spec):
                    raise PlanError("INVALID_VALUE", f"expected_before.eq.{band} must contain exactly {sorted(spec)}")
                for fk, fv in exp_band.items():
                    if type(fv) is not int:
                        raise PlanError("INVALID_VALUE", f"expected_before.eq.{band}.{fk} must be an integer")
        actual_name = project.mixer_insert_name(insert)
        if actual_name is None:
            raise PlanError("INSERT_IDENTITY_MISMATCH", f"insert {insert} does not exist in the template")
        if not mixer_insert_name_matches(insert, actual_name, expected_name):
            raise PlanError("INSERT_IDENTITY_MISMATCH",
                            f"insert {insert} is named {actual_name!r}, expected {expected_name!r}")
        try:
            res = project.set_mixer_params_raw(
                insert,
                volume_raw=scalar_wanted.get("volume_raw"),
                pan_raw=scalar_wanted.get("pan_raw"),
                stereo_separation_raw=scalar_wanted.get("stereo_separation_raw"),
                polarity=switch_wanted.get("polarity"),
                swap_channels=switch_wanted.get("swap_channels"),
                slots_enabled=switch_wanted.get("slots_enabled"),
                eq=eq_wanted,
                expected_before=expected_before,
                allow_master=bool(entry.get("allow_master", False)),
            )
        except FlpError as exc:
            code = "STALE_EXPECTATION" if str(exc).startswith("stale expectation") else "MIXER_PARAM_REFUSED"
            raise PlanError(code, str(exc)) from exc
        report.append({
            **res,
            "insert_name": "Master" if (insert == 0 and not actual_name) else actual_name,
            "allow_master": bool(entry.get("allow_master", False)),
        })
    return report


def _apply_mixer_sends(project: Project, plan: dict) -> list[dict]:
    """Enable, update or disable mixer sends (event 235 + event 225 b5=0x20)."""
    entries = plan.get("mixer_sends", [])
    if "mixer_sends" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "mixer_sends needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "mixer_sends must be a list")
    if len(entries) > 64:
        raise PlanError("INVALID_VALUE", "at most 64 mixer_sends entries")
    report, seen = [], set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - MIXER_SEND_FIELDS
                or not MIXER_SEND_REQUIRED <= set(entry)):
            raise PlanError(
                "INVALID_VALUE",
                "mixer_sends entries are {insert, to_insert, expected_insert_name, "
                "expected_to_insert_name, enabled, expected_before, level_raw?}",
            )
        insert = int(_number(entry["insert"], "mixer_sends[].insert", None, 0, True))
        to_insert = int(_number(entry["to_insert"], "mixer_sends[].to_insert", None, 0, True))
        if (insert, to_insert) in seen:
            raise PlanError("INVALID_VALUE", f"send {insert} -> {to_insert} appears twice in mixer_sends")
        seen.add((insert, to_insert))
        for key in ("expected_insert_name", "expected_to_insert_name"):
            if not isinstance(entry[key], str):
                raise PlanError("INVALID_VALUE", f"mixer_sends[].{key} must be text ('' for unnamed)")
        if not isinstance(entry["enabled"], bool):
            raise PlanError("INVALID_VALUE", "mixer_sends[].enabled must be boolean")
        if "level_raw" in entry and type(entry["level_raw"]) is not int:
            raise PlanError("INVALID_VALUE", "mixer_sends[].level_raw must be an integer within 0..16000")
        src_name = project.mixer_insert_name(insert)
        if src_name is None:
            raise PlanError("INSERT_IDENTITY_MISMATCH", f"insert {insert} does not exist in the template")
        if not mixer_insert_name_matches(insert, src_name, entry["expected_insert_name"]):
            raise PlanError("INSERT_IDENTITY_MISMATCH",
                            f"insert {insert} is named {src_name!r}, expected {entry['expected_insert_name']!r}")
        dst_name = project.mixer_insert_name(to_insert)
        if dst_name is None:
            raise PlanError("INSERT_IDENTITY_MISMATCH", f"target insert {to_insert} does not exist in the template")
        if not mixer_insert_name_matches(to_insert, dst_name, entry["expected_to_insert_name"]):
            raise PlanError("INSERT_IDENTITY_MISMATCH",
                            f"target insert {to_insert} is named {dst_name!r}, expected {entry['expected_to_insert_name']!r}")
        try:
            res = project.set_mixer_send_raw(
                insert,
                to_insert,
                enabled=entry["enabled"],
                level_raw=entry.get("level_raw"),
                expected_before=entry["expected_before"],
            )
        except FlpError as exc:
            code = "STALE_EXPECTATION" if str(exc).startswith("stale expectation") else "MIXER_SEND_REFUSED"
            raise PlanError(code, str(exc)) from exc
        report.append({
            **res,
            "insert_name": "Master" if (insert == 0 and not src_name) else src_name,
            "to_insert_name": "Master" if (to_insert == 0 and not dst_name) else dst_name,
        })
    return report


def _apply_playlist_tracks(project: Project, plan: dict) -> list[dict]:
    """Look and state of playlist tracks. Runs FIRST, so a track switched on here can take clips of the same plan."""
    entries = plan.get("playlist_tracks", [])
    if "playlist_tracks" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "playlist_tracks needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > 64:
        raise PlanError("INVALID_VALUE", "playlist_tracks must be a list of at most 64 entries")
    if not entries:
        return []
    declared, lane = plan.get("tracks"), plan.get("automation_lane")
    named = {t["index"] for t in (declared if isinstance(declared, list) else [])
             if isinstance(t, dict) and "name" in t and type(t.get("index")) is int}
    if isinstance(lane, dict):
        if type(lane.get("track")) is not int:
            raise PlanError("INVALID_VALUE", "automation_lane needs an explicit track together with playlist_tracks")
        named.add(lane["track"])
    report, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or not {"track", "expected_name"} <= set(entry) or type(entry["track"]) is not int \
                or entry["track"] in seen:
            raise PlanError("INVALID_VALUE", "playlist_tracks entries are {track, expected_name, ...}, each track once")
        seen.add(entry["track"])
        if "new_name" in entry and entry["track"] in named:
            raise PlanError("INVALID_VALUE", f"track {entry['track']} gets a name twice in this plan")
        try:
            report.append(project.set_playlist_track_state(
                entry["track"], {k: v for k, v in entry.items() if k not in ("track", "expected_name")}, entry["expected_name"]))
        except FlpError as exc:
            raise PlanError("TRACK_IDENTITY_MISMATCH" if " is named " in str(exc) else "INVALID_VALUE", str(exc)) from exc
    return report


def _apply_mixer_inputs(project: Project, plan: dict) -> list[dict]:
    """The recording input of inserts."""
    entries = plan.get("mixer_inputs", [])
    if "mixer_inputs" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "mixer_inputs needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > 64:
        raise PlanError("INVALID_VALUE", "mixer_inputs must be a list of at most 64 entries")
    report, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"insert", "expected_insert_name", "expected_input", "record_input"} \
                or type(entry["insert"]) is not int or entry["insert"] in seen or not isinstance(entry["expected_insert_name"], str):
            raise PlanError("INVALID_VALUE", "mixer_inputs entries are {insert, expected_insert_name, expected_input, record_input}, "
                                             "each insert once")
        insert = entry["insert"]
        seen.add(insert)
        name = project.mixer_insert_name(insert)
        if name is None or not mixer_insert_name_matches(insert, name, entry["expected_insert_name"]):
            raise PlanError("INSERT_IDENTITY_MISMATCH", f"insert {insert} is named {name!r}, expected {entry['expected_insert_name']!r}")
        try:
            report.append(project.set_mixer_record_input(insert, entry["record_input"], entry["expected_input"]))
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", str(exc)) from exc
    return report


def _apply_mixer_names(project: Project, plan: dict) -> list[dict]:
    """Name inserts. Runs LAST: every other entry of the plan names its inserts as they are before the edit."""
    entries = plan.get("mixer_names", [])
    if "mixer_names" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "mixer_names needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > 64:
        raise PlanError("INVALID_VALUE", "mixer_names must be a list of at most 64 entries")
    report, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"insert", "expected_insert_name", "new_name"}:
            raise PlanError("INVALID_VALUE", "mixer_names entries are {insert, expected_insert_name, new_name}")
        if type(entry["insert"]) is not int or entry["insert"] in seen:
            raise PlanError("INVALID_VALUE", "mixer_names[].insert must be an integer and appear once")
        seen.add(entry["insert"])
        if project.mixer_insert_name(entry["insert"]) != entry["expected_insert_name"]:
            raise PlanError("INSERT_IDENTITY_MISMATCH", f"insert {entry['insert']} is named "
                            f"{project.mixer_insert_name(entry['insert'])!r}, expected {entry['expected_insert_name']!r}")
        try:
            report.append(project.set_mixer_insert_name(entry["insert"], entry["new_name"],
                                                        expected_name=entry["expected_insert_name"]))
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", str(exc)) from exc
    return report


def _apply_clear_patterns(project: Project, channels: dict, plan: dict) -> list[dict]:
    """Clear notes from listed patterns (all channels or one channel) keeping number, name and clips."""
    entries = plan.get("clear_patterns", [])
    if "clear_patterns" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "clear_patterns needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "clear_patterns must be a list")
    if len(entries) > 32:
        raise PlanError("INVALID_VALUE", "at most 32 clear_patterns entries")
    if not entries:
        return []
    if plan.get("delete_channels"):
        raise PlanError("CLEAR_PATTERN_REFUSED", "clear_patterns cannot be combined with delete_channels in the same plan")
    deleted = {
        d.get("pattern") for d in plan.get("delete_patterns", []) if isinstance(d, dict) and type(d.get("pattern")) is int
    }
    replaced = {
        npd.get("replace_pattern")
        for npd in plan.get("new_patterns", [])
        if isinstance(npd, dict) and type(npd.get("replace_pattern")) is int
    }
    report: list[dict] = []
    seen_pairs: set[tuple[int, int | None]] = set()
    whole_pats: set[int] = set()
    channel_pats: set[int] = set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - CLEAR_PATTERN_FIELDS
                or not CLEAR_PATTERN_REQUIRED <= set(entry)):
            raise PlanError(
                "INVALID_VALUE",
                "clear_patterns entries are {pattern, expected_name, expected_note_count, "
                "channel?, expected_channel_name?, remove_automation?}",
            )
        pattern = int(_number(entry["pattern"], "clear_patterns[].pattern", None, 1, True))
        if not isinstance(entry["expected_name"], str):
            raise PlanError("INVALID_VALUE", "clear_patterns[].expected_name must be text ('' for unnamed)")
        expected_note_count = entry["expected_note_count"]
        if type(expected_note_count) is not int or expected_note_count < 0:
            raise PlanError("INVALID_VALUE", "clear_patterns[].expected_note_count must be an integer >= 0")
        ch = entry.get("channel")
        if "channel" in entry:   # an explicit null must never turn into "all channels"
            ch = int(_number(ch, "clear_patterns[].channel", None, 0, True))
        if "expected_channel_name" in entry:
            if ch is None:
                raise PlanError("INVALID_VALUE", "clear_patterns[].expected_channel_name requires channel")
            if not isinstance(entry["expected_channel_name"], str):
                raise PlanError("INVALID_VALUE", "clear_patterns[].expected_channel_name must be text")
        if "remove_automation" in entry and not isinstance(entry["remove_automation"], bool):
            raise PlanError("INVALID_VALUE", "clear_patterns[].remove_automation must be boolean")
        if (pattern, ch) in seen_pairs:
            raise PlanError("INVALID_VALUE", f"(pattern={pattern}, channel={ch}) appears twice in clear_patterns")
        seen_pairs.add((pattern, ch))
        if ch is None:
            whole_pats.add(pattern)
        else:
            channel_pats.add(pattern)
        if pattern in whole_pats and pattern in channel_pats:
            raise PlanError("INVALID_VALUE", f"pattern {pattern} cannot combine whole-pattern and single-channel clears")
        if pattern in deleted:
            raise PlanError("CLEAR_PATTERN_REFUSED", f"pattern {pattern} cannot be both cleared and deleted")
        if pattern in replaced:
            raise PlanError("CLEAR_PATTERN_REFUSED", f"pattern {pattern} cannot be both cleared and replaced")
        try:
            res = project.clear_pattern(
                pattern,
                expected_name=entry["expected_name"],
                expected_note_count=expected_note_count,
                channel=ch,
                expected_channel_name=entry.get("expected_channel_name"),
                remove_automation=bool(entry.get("remove_automation", False)),
            )
        except FlpError as exc:
            msg = str(exc)
            if msg.startswith("stale expectation"):
                code = "STALE_EXPECTATION"
            elif msg.startswith("channel ") and " is named " in msg:
                code = "CHANNEL_IDENTITY_MISMATCH"
            elif msg.startswith("pattern ") and " is named " in msg:
                code = "PATTERN_IDENTITY_MISMATCH"
            else:
                code = "CLEAR_PATTERN_REFUSED"
            raise PlanError(code, msg) from exc
        report.append(res)
    return report


def _apply_delete_patterns(project: Project, plan: dict) -> list[dict]:
    """Delete listed patterns without renumbering; guard against overlap with edits/clips/automation."""
    entries = plan.get("delete_patterns", [])
    if "delete_patterns" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "delete_patterns needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "delete_patterns must be a list")
    if len(entries) > 32:
        raise PlanError("INVALID_VALUE", "at most 32 delete_patterns entries")
    replaced = {
        npd.get("replace_pattern")
        for npd in plan.get("new_patterns", [])
        if isinstance(npd, dict) and type(npd.get("replace_pattern")) is int
    }
    clip_pats = {
        c["source"].get("pattern")
        for c in plan.get("clips", [])
        if isinstance(c, dict) and isinstance(c.get("source"), dict) and type(c["source"].get("pattern")) is int
    }
    auto_pats = {
        a.get("pattern")
        for a in plan.get("automation", [])
        if isinstance(a, dict) and type(a.get("pattern")) is int
    }
    report, seen = [], set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - DELETE_PATTERN_FIELDS
                or not DELETE_PATTERN_REQUIRED <= set(entry)):
            raise PlanError(
                "INVALID_VALUE",
                "delete_patterns entries are {pattern, expected_name, remove_clips?, remove_automation?}",
            )
        pattern = int(_number(entry["pattern"], "delete_patterns[].pattern", None, 1, True))
        if pattern in seen:
            raise PlanError("INVALID_VALUE", f"pattern {pattern} appears twice in delete_patterns")
        seen.add(pattern)
        if not isinstance(entry["expected_name"], str):
            raise PlanError("INVALID_VALUE", "delete_patterns[].expected_name must be text ('' for unnamed)")
        for flag in ("remove_clips", "remove_automation"):
            if flag in entry and not isinstance(entry[flag], bool):
                raise PlanError("INVALID_VALUE", f"delete_patterns[].{flag} must be boolean")
        if pattern in replaced:
            raise PlanError("DELETE_PATTERN_REFUSED", f"pattern {pattern} cannot be both replaced and deleted")
        if pattern in clip_pats:
            raise PlanError("DELETE_PATTERN_REFUSED", f"pattern {pattern} cannot be deleted while new clips reference it")
        if pattern in auto_pats:
            raise PlanError("DELETE_PATTERN_REFUSED", f"pattern {pattern} cannot be deleted while automation targets it")
        try:
            res = project.delete_pattern(
                pattern,
                expected_name=entry["expected_name"],
                remove_clips=bool(entry.get("remove_clips", False)),
                remove_automation=bool(entry.get("remove_automation", False)),
            )
        except FlpError as exc:
            code = "PATTERN_IDENTITY_MISMATCH" if " is named " in str(exc) else "DELETE_PATTERN_REFUSED"
            raise PlanError(code, str(exc)) from exc
        report.append(res)
    return report


def _automation_ticks(bar: float, ticks_per_bar: int, where: str) -> int:
    """Tick of a 1-based (possibly fractional) bar; it must land on a whole tick."""
    ticks = (bar - 1) * ticks_per_bar
    if abs(ticks - round(ticks)) > 1e-6:
        raise PlanError("INVALID_VALUE", f"{where}: bar {bar} does not resolve to a whole tick")
    return int(round(ticks))


def expand_automation(points: list[tuple[int, int]], curve: str, step_ticks: int) -> list[tuple[int, int]]:
    """Events (tick, raw) of a point list: "step" keeps the points; "linear" interpolates a step every ``step_ticks``
    between neighbours (ticks on the grid anchored at the earlier point, the later point's own tick always kept).
    An event that repeats the previous raw value is dropped."""
    out: list[tuple[int, int]] = []
    for k, (tick, raw) in enumerate(points):
        out.append((tick, raw))
        if curve == "linear" and k + 1 < len(points):
            nxt_tick, nxt_raw = points[k + 1]
            at = tick + step_ticks
            while at < nxt_tick:
                out.append((at, round(raw + (nxt_raw - raw) * (at - tick) / (nxt_tick - tick))))
                at += step_ticks
    deduped: list[tuple[int, int]] = []
    for event in out:
        if not deduped or deduped[-1][1] != event[1]:
            deduped.append(event)
    return deduped


def _say_automated(rows: list[dict], find: Callable[[dict], list]) -> list[dict]:
    """A level on a control that the project automates is written, but FL is likely to play the automation: say so."""
    for row in rows:
        try:
            if find(row):
                row["note"] = "this volume is automated in the project, so the new level may not be heard"
        except FlpError:
            pass                                 # not readable: the write itself does not depend on it
    return rows


def _lane_spec(plan: dict, declared: set[int], project: Project, ticks_per_bar: int, taken: set[int]) -> dict:
    """The validated ``automation_lane`` {bars, track, name} (defaults: the first track after the highest
    declared one that is on and has no clip and no name). What the template holds on a track is never covered or renamed unasked."""
    spec = plan.get("automation_lane")
    if not isinstance(spec, dict) or set(spec) - {"bars", "track", "name"} or "bars" not in spec:
        raise PlanError("AUTOMATION_LANE_REQUIRED", "automation entries without `pattern` need "
                                                    "automation_lane: {bars, track?, name?}")
    bars = int(_number(spec["bars"], "automation_lane.bars", None, 1, True))
    known = project.playlist_tracks()
    clips = [] if plan.get("replace_playlist", False) else project.playlist()
    used = taken | {item.track + 1 for item in clips} | {
        number for number, row in known.items() if row["name"] or not row["enabled"]}
    track = int(_number(spec["track"], "automation_lane.track", None, 1, True)) if "track" in spec \
        else next(number for number in range(max(declared, default=0) + 1, 1002) if number not in used)
    if track > 500:
        raise PlanError("INVALID_VALUE", f"automation_lane.track {track} is beyond track 500")
    if track in declared:
        raise PlanError("INVALID_VALUE", f"automation_lane.track {track} is also a declared track; the lane needs its own")
    name = spec.get("name", "Automation")
    if not isinstance(name, str) or not name:
        raise PlanError("INVALID_VALUE", "automation_lane.name must be non-empty text")
    if any(item.track + 1 == track and item.position < bars * ticks_per_bar for item in clips):
        raise PlanError("TRACK_OCCUPIED", f"automation_lane.track {track} already has clips in the lane's bars; choose another track")
    return {"bars": bars, "track": track, "name": name, "rename": "name" in spec or not known.get(track, {}).get("name")}


def _apply_automation(project: Project, plan: dict, new_pats: dict, ticks_per_bar: int,
                      declared: set[int] | None = None, taken: set[int] | None = None) -> tuple[list[dict], dict | None]:
    """Write the plan's automation entries as FL-style events 223 / 216; return (what was written, lane or None).

    Entries with `pattern` go into that pattern (pattern-relative ticks, replayed by every clip of it). All others go
    into the automation lane, one note-less pattern of ``automation_lane.bars`` bars created here (the clip is added by
    the caller); their ticks are absolute song ticks and must lie inside the lane."""
    entries = plan.get("automation", [])
    if ("automation" in plan or "automation_lane" in plan) and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "automation needs schema_version 1.3")
    if not isinstance(entries, list):
        raise PlanError("INVALID_VALUE", "automation must be a list")
    report, seen, total = [], set(), 0
    step_ticks = project.ppq // 4   # a 1/16 note
    lane = None
    if "automation_lane" in plan and isinstance(entries, list) \
            and not any(isinstance(e, dict) and "pattern" not in e for e in entries):
        raise PlanError("INVALID_VALUE", "automation_lane is given but no automation entry uses it")
    for n, entry in enumerate(entries):
        where = f"automation[{n}]"
        if not isinstance(entry, dict) or set(entry) - {"target", "initial", "points", "curve", "expected_insert_name",
                                                         "pattern"} or not {"target", "initial", "points"} <= set(entry):
            raise PlanError("INVALID_VALUE", f"{where}: entries are {{target, initial, points, curve?, "
                                             "expected_insert_name?, pattern?}")
        target = entry["target"]
        if not isinstance(target, dict) or set(target) != {"mixer_insert", "property"}:
            raise PlanError("INVALID_VALUE", f'{where}.target is {{"mixer_insert": n, "property": "volume"}}')
        if target["property"] not in AUTOMATION_PROPERTIES:
            raise PlanError("UNSUPPORTED_FEATURE", f"{where}: only {list(AUTOMATION_PROPERTIES)} can be automated "
                                                   "(no FL-written reference for other controls)")
        insert = int(_number(target["mixer_insert"], f"{where}.target.mixer_insert", None, 0, True))
        if insert == 0:
            raise PlanError("INVALID_VALUE", f"{where}: the master insert cannot be automated")
        if (insert, target["property"]) in seen:
            raise PlanError("INVALID_VALUE", f"{where}: insert {insert} {target['property']} is automated twice")
        seen.add((insert, target["property"]))
        curve = entry.get("curve", "step")
        if curve not in ("step", "linear"):
            raise PlanError("INVALID_VALUE", f'{where}.curve must be "step" or "linear"')
        try:
            name = project.mixer_insert_name(insert)
            if name is None:
                raise PlanError("INSERT_IDENTITY_MISMATCH", f"{where}: insert {insert} does not exist in the template")
            if "expected_insert_name" in entry and name != entry["expected_insert_name"]:
                raise PlanError("INSERT_IDENTITY_MISMATCH",
                                f"{where}: insert {insert} is named {name!r}, plan expects {entry['expected_insert_name']!r}")
            current = project.mixer_volume_raw(insert)
            if current is None:
                raise PlanError("UNSUPPORTED_TEMPLATE", f"{where}: insert {insert} has no volume record")
            initial_raw = mixer_volume_automation_raw(_number(entry["initial"], f"{where}.initial", None, 0))
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", f"{where}: {exc}") from exc
        if initial_raw != current:
            raise PlanError("AUTOMATION_INITIAL_MISMATCH",
                            f"{where}: initial {entry['initial']} is raw {initial_raw}, but the insert's volume in the "
                            f"project is {current}; FL stores both alike, set the insert with mixer_levels or use that value")
        pts = entry["points"]
        if not isinstance(pts, list) or not pts:
            raise PlanError("INVALID_VALUE", f"{where}.points must be a non-empty list")
        raw_points, last_tick = [], -1
        for k, point in enumerate(pts):
            if not isinstance(point, dict) or set(point) != {"bar", "value"}:
                raise PlanError("INVALID_VALUE", f"{where}.points[{k}] is {{bar, value}}")
            tick = _automation_ticks(_number(point["bar"], f"{where}.points[{k}].bar", None, 1), ticks_per_bar,
                                     f"{where}.points[{k}]")
            if tick <= last_tick:
                raise PlanError("INVALID_VALUE", f"{where}.points must have strictly increasing bars")
            last_tick = tick
            try:
                raw_points.append((tick, mixer_volume_automation_raw(
                    _number(point["value"], f"{where}.points[{k}].value", None, 0))))
            except FlpError as exc:
                raise PlanError("INVALID_VALUE", f"{where}.points[{k}]: {exc}") from exc
        events = expand_automation(raw_points, curve, step_ticks)
        total += len(events)
        if total > MAX_AUTOMATION_EVENTS:
            raise PlanError("TOO_MANY_EVENTS", f"automation expands to more than {MAX_AUTOMATION_EVENTS} events")
        slot = entry.get("pattern")
        if slot is None:
            if lane is None:
                try:
                    spec = _lane_spec(plan, declared or set(), project, ticks_per_bar, taken or set())
                    number = project.add_empty_pattern()
                    project.set_pattern_length(number, spec["bars"] * ticks_per_bar, name=spec["name"])
                except FlpError as exc:
                    raise PlanError("UNSUPPORTED_TEMPLATE", f"automation lane: {exc}") from exc
                lane = {**spec, "pattern": number, "length_ticks": spec["bars"] * ticks_per_bar, "events": 0,
                        "entries": 0}
            if events[-1][0] >= lane["length_ticks"]:
                raise PlanError("AUTOMATION_BEYOND_LANE",
                                f"{where}: tick {events[-1][0]} is not inside the lane ({lane['length_ticks']} ticks, "
                                f"{lane['bars']} bars); such events never play")
            slot = lane["pattern"]
            lane["events"] += len(events)
            lane["entries"] += 1
        elif isinstance(slot, str):
            if slot not in new_pats:
                raise PlanError("UNKNOWN_SOURCE", f"{where}: pattern {slot!r} is not a declared new pattern")
            slot = new_pats[slot]
        elif slot is not None:
            slot = int(_number(slot, f"{where}.pattern", None, 1, True))
        control_id = mixer_automation_control_id(insert, target["property"])
        try:
            written = project.add_automation_events(control_id, initial_raw, events, pattern=slot)
        except FlpError as exc:
            raise PlanError("UNSUPPORTED_TEMPLATE", f"{where}: {exc}") from exc
        report.append({"insert": insert, "name": name, "property": target["property"], "curve": curve,
                       "control_id": control_id, "initial_raw": initial_raw, "pattern": written["pattern"],
                       "lane": entry.get("pattern") is None, "events": [list(e) for e in events]})
    return report, lane


MAX_NEW_AUTOMATION_CLIPS = 16
MAX_AUDIO_CLIPS, MAX_AUDIO_PLACES = 32, 256
NEW_AUTO_REQUIRED = {"name", "donor_flp", "donor_sha256", "donor_channel", "expected_donor_channel_name",
                     "target", "points", "track", "bar_start", "bars"}
NEW_AUTO_OPTIONAL = {"allow_master"}


CHANNEL_AUTO_OFFSETS = {
    "channel_volume": 0,            # REC_Chan_Vol (b5=0x00, rid=0; 45 FL-saved 227 records)
    "channel_pan": 1,               # REC_Chan_Pan (b5=0x00, rid=1; 2 FL-saved 227 records)
    "channel_filter_cutoff": 2,     # REC_Chan_FCut (b5=0x00, rid=2; 7 FL-saved 227 records)
    "channel_filter_resonance": 3,  # REC_Chan_FRes (b5=0x00, rid=3; live 28.12.2026)
    "channel_pitch": 4,             # REC_Chan_Pitch (b5=0x00, rid=4; 31 FL-saved 227 records)
}
CHANNEL_AUTO_MEANING_NOTES = {
    "channel_volume": "0..1 is the channel volume knob (0.78 is the default)",
    "channel_pan": "0 is full left, 0.5 the middle, 1 full right",
    "channel_pitch": "0.5 is no change, 1/96 is one semitone (0.25 = -24, 0.75 = +24)",
    "channel_filter_cutoff": "0 is closed, 1 fully open",
    "channel_filter_resonance": "0 none to 1 max (raw 0..256)",
}


def resolve_new_automation_target(project: Project, target: object, where: str = "target") -> int:
    """Validate a declarative automation target spec against ``project`` and return its event 227 ``control_id``."""
    if not isinstance(target, dict) or not isinstance(target.get("kind"), str):
        raise PlanError("INVALID_VALUE", f"{where}: must be an object with 'kind'")
    kind = target["kind"]
    if kind in CHANNEL_AUTO_OFFSETS:
        if set(target) != {"kind", "channel", "expected_channel_name"}:
            raise PlanError("INVALID_VALUE", f"{where}: {kind} requires {{kind, channel, expected_channel_name}}")
        ch_idx = int(_number(target["channel"], f"{where}.channel", None, 0, True))
        if not isinstance(target["expected_channel_name"], str):
            raise PlanError("INVALID_VALUE", f"{where}.expected_channel_name: must be text")
        meta = project.channel_info().get(ch_idx)
        if meta is None:
            raise PlanError("CHANNEL_IDENTITY_MISMATCH", f"{where}: channel {ch_idx} does not exist")
        if meta.get("name", "") != target["expected_channel_name"]:
            raise PlanError(
                "CHANNEL_IDENTITY_MISMATCH",
                f"{where}: channel {ch_idx} is named {meta.get('name', '')!r}, expected {target['expected_channel_name']!r}",
            )
        if meta.get("type") == AUTOMATION_CHANNEL:
            raise PlanError("AUTOMATION_CLIP_REFUSED", f"{where}: cannot automate an automation-clip channel (type 5)")
        return (ch_idx << 16) | CHANNEL_AUTO_OFFSETS[kind]
    if kind == "channel_plugin_param":
        need = {"kind", "channel", "expected_channel_name", "expected_plugin", "param_index"}
        if set(target) != need:
            raise PlanError("INVALID_VALUE", f"{where}: channel_plugin_param requires {sorted(need)}")
        ch_idx = int(_number(target["channel"], f"{where}.channel", None, 0, True))
        if not isinstance(target["expected_channel_name"], str):
            raise PlanError("INVALID_VALUE", f"{where}.expected_channel_name: must be text")
        if not isinstance(target["expected_plugin"], str) or not target["expected_plugin"]:
            raise PlanError("INVALID_VALUE", f"{where}.expected_plugin: non-empty text")
        param_index = int(_number(target["param_index"], f"{where}.param_index", None, 0, True))
        meta = project.channel_info().get(ch_idx)
        if meta is None:
            raise PlanError("CHANNEL_IDENTITY_MISMATCH", f"{where}: channel {ch_idx} does not exist")
        if meta.get("name", "") != target["expected_channel_name"]:
            raise PlanError(
                "CHANNEL_IDENTITY_MISMATCH",
                f"{where}: channel {ch_idx} is named {meta.get('name', '')!r}, expected {target['expected_channel_name']!r}",
            )
        if meta.get("type") != 2:
            raise PlanError(
                "AUTOMATION_CLIP_REFUSED",
                f"{where}: channel {ch_idx} is not a plug-in generator (type {meta.get('type')})",
            )
        plugin = project.channel_plugin_name(ch_idx) or ""
        if plugin.casefold() == MIXER_WRAPPER_NAME:
            plugin = project.channel_wrapped_plugin(ch_idx) or ""   # the plug-in's own name identifies it, "Fruity Wrapper" does not
        if plugin != target["expected_plugin"]:
            raise PlanError(
                "CHANNEL_IDENTITY_MISMATCH",
                f"{where}: channel {ch_idx} holds plug-in {plugin!r}, expected {target['expected_plugin']!r}",
            )
        try:
            return channel_plugin_param_control_id(ch_idx, param_index)
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", f"{where}: {exc}") from exc
    if kind in ("mixer_volume", "mixer_pan"):
        if set(target) != {"kind", "insert", "expected_insert_name"}:
            raise PlanError("INVALID_VALUE", f"{where}: {kind} requires {{kind, insert, expected_insert_name}}")
        insert = int(_number(target["insert"], f"{where}.insert", None, 0, True))
        if not isinstance(target["expected_insert_name"], str):
            raise PlanError("INVALID_VALUE", f"{where}.expected_insert_name: must be text")
        actual = project.mixer_insert_name(insert)
        if actual is None or not mixer_insert_name_matches(insert, actual, target["expected_insert_name"]):
            raise PlanError(
                "INSERT_IDENTITY_MISMATCH",
                f"{where}: insert {insert} {'does not exist' if actual is None else f'is named {actual!r}'}, expected {target['expected_insert_name']!r}",
            )
        prop = "volume" if kind == "mixer_volume" else "pan"
        return mixer_automation_control_id(insert, prop)
    if kind in ("mixer_slot_mix", "mixer_fx_param"):
        need = {"kind", "insert", "expected_insert_name", "slot", "expected_plugin"}
        if kind == "mixer_fx_param":
            need.add("param_index")
        if set(target) != need:
            raise PlanError("INVALID_VALUE", f"{where}: {kind} requires {sorted(need)}")
        insert = int(_number(target["insert"], f"{where}.insert", None, 0, True))
        slot = int(_number(target["slot"], f"{where}.slot", None, 0, True))
        if not isinstance(target["expected_insert_name"], str):
            raise PlanError("INVALID_VALUE", f"{where}.expected_insert_name: must be text")
        if not isinstance(target["expected_plugin"], str) or not target["expected_plugin"]:
            raise PlanError("INVALID_VALUE", f"{where}.expected_plugin: non-empty text")
        actual = project.mixer_insert_name(insert)
        if actual is None or not mixer_insert_name_matches(insert, actual, target["expected_insert_name"]):
            raise PlanError(
                "INSERT_IDENTITY_MISMATCH",
                f"{where}: insert {insert} {'does not exist' if actual is None else f'is named {actual!r}'}, expected {target['expected_insert_name']!r}",
            )
        snap = project.mixer_info(include_empty=True)
        if not snap.get("supported"):
            raise PlanError("UNSUPPORTED_TEMPLATE", f"{where}: mixer layout is not supported")
        ins_row = next((r for r in snap["inserts"] if r["insert"] == insert), None)
        sl_row = next((s for s in (ins_row or {}).get("slots", []) if s["slot"] == slot), None)
        if sl_row is None:
            raise PlanError("AUTOMATION_CLIP_REFUSED", f"{where}: insert {insert} slot {slot} is empty")
        held = sl_row["plugin"]
        if kind == "mixer_fx_param" and sl_row.get("is_wrapper"):
            held = sl_row.get("wrapped_plugin") or ""   # the plug-in's own name identifies it, "Fruity Wrapper" does not
        if held != target["expected_plugin"]:
            raise PlanError(
                "SLOT_IDENTITY_MISMATCH",
                f"{where}: insert {insert} slot {slot} holds {held!r}, expected {target['expected_plugin']!r}",
            )
        if kind == "mixer_slot_mix":
            try:
                return mixer_slot_mix_control_id(insert, slot)
            except FlpError as exc:
                raise PlanError("AUTOMATION_CLIP_REFUSED", f"{where}: {exc}") from exc
        param_index = int(_number(target["param_index"], f"{where}.param_index", None, 0, True))
        try:
            return mixer_fx_param_control_id(insert, slot, param_index)
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", f"{where}: {exc}") from exc
    raise PlanError("INVALID_VALUE", f"{where}.kind: unsupported target kind {kind!r}")


AUDIO_END_TOLERANCE_S = 1.25e-4   # one frame at 8 kHz: a WAV cut to a number of bars ends on a whole frame


def _clip_places(items) -> list[tuple]:
    exact = lambda x: struct.unpack("<f", struct.pack("<f", x))[0]  # noqa: E731
    return sorted((i.channel, i.track, i.position, i.length, exact(i.start_offset), exact(i.end_offset)) for i in items)


def _apply_audio_clips(project: Project, plan: dict, workspace_root: Path, ticks_per_bar: int,
                       seconds_per_bar: float, replaced_below: int = 0) -> tuple[list[dict], list[PlaylistItem]]:
    """New audio clip channels with their playlist clips; with ``source_bpm`` the sample follows the project tempo, else it keeps its own speed."""
    entries = plan.get("audio_clips", [])
    if "audio_clips" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "audio_clips needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > MAX_AUDIO_CLIPS:
        raise PlanError("INVALID_VALUE", f"audio_clips must be a list of at most {MAX_AUDIO_CLIPS} entries")
    if entries and plan.get("delete_channels"):
        raise PlanError("INVALID_VALUE", "audio_clips cannot be combined with delete_channels in the same plan")
    report, added = [], []
    meter = _project_meter(project) if entries else (4, 4)
    project_bpm = meter[0] * 4 / meter[1] * 60.0 / seconds_per_bar
    for pos, entry in enumerate(entries):
        where = f"audio_clips[{pos}]"
        if not isinstance(entry, dict) or set(entry) - {"name", "sample", "places", "mixer_insert"} - CLIP_STRETCH_FIELDS \
                or not {"name", "sample", "places"} <= set(entry) or not isinstance(entry["places"], list) \
                or not 1 <= len(entry["places"]) <= MAX_AUDIO_PLACES:
            raise PlanError("INVALID_VALUE", f"{where}: {{name, sample, places: 1..{MAX_AUDIO_PLACES}, mixer_insert?, source_bpm?, pitch_semitones?, stretch_mode?}}")
        try:
            wav, text = resolve_sample(entry["sample"], workspace_root)
        except SampleError as exc:
            raise PlanError(exc.code, f"{where}: {exc.message}") from None
        seconds = _wav_seconds(str(wav), [])
        try:
            stretch = clip_stretch_values(entry, seconds, project_bpm)
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", f"{where}: {exc}") from exc
        source_per_bar = seconds_per_bar * (stretch["rate"] if stretch else 1.0)
        places = []
        for k, place in enumerate(entry["places"]):
            at = f"{where}.places[{k}]"
            if not isinstance(place, dict) or set(place) - {"track", "bar_start", "bars", "source_start_s"} \
                    or not {"track", "bar_start", "bars"} <= set(place):
                raise PlanError("INVALID_VALUE", f"{at}: {{track, bar_start, bars, source_start_s?}}")
            track = int(_number(place["track"], f"{at}.track", None, 1, True))
            bar_start, bars = _number(place["bar_start"], f"{at}.bar_start", None, 1), _number(place["bars"], f"{at}.bars", None, 0)
            start = _number(place.get("source_start_s", 0), f"{at}.source_start_s", None, 0)
            ticks = [(bar_start - 1) * ticks_per_bar, bars * ticks_per_bar]
            if max(ticks) > 0xFFFFFFFF or any(abs(t - round(t)) > 1e-6 for t in ticks) or round(ticks[1]) < 1:
                raise PlanError("INVALID_VALUE", f"{at}: bar_start and bars must give whole ticks and a length above 0")
            end = start + bars * source_per_bar
            if start >= seconds or end > seconds + AUDIO_END_TOLERANCE_S:
                raise PlanError("SOURCE_OUT_OF_RANGE", f"{at}: the fragment ends at {end:.3f} s, the sample has {seconds:.3f} s "
                                                       f"({seconds / source_per_bar:.3f} bars at the project tempo; source_bpm makes the sample follow it)")
            stored = [struct.unpack("<f", struct.pack("<f", ms * 1000.0))[0] for ms in (start, end)]   # the file holds 32-bit numbers
            if stored[1] <= stored[0] or any(abs(have - want * 1000.0) > 1.0 for have, want in zip(stored, (start, end))):
                raise PlanError("SOURCE_OUT_OF_RANGE", f"{at}: the project file cannot hold so exact a place this far into the sample; cut the WAV first")
            places.append({"track": track - 1, "position": round(ticks[0]), "length": round(ticks[1]),
                           "start_ms": start * 1000.0, "end_ms": end * 1000.0})
        try:
            row = project.add_audio_clip_channel(entry["name"], text, places, mixer_insert=entry.get("mixer_insert", 0),
                                                 replaced_below=replaced_below, stretch=stretch)
        except FlpError as exc:
            raise PlanError("AUDIO_CLIP_REFUSED", f"{where}: {exc}") from exc
        added += row.pop("items")
        report.append({**row, "sample": text, "sample_seconds": round(seconds, 3), "mixer_insert": entry.get("mixer_insert", 0), "places": places,
                       **({"stretch": {"speed": round(stretch["rate"], 6), "pitch_cents": stretch["cents"], "mode": entry.get("stretch_mode", "auto")}} if stretch else {})})
    return report, added


def _apply_new_automation_clips(
    project: Project,
    channels: dict,
    plan: dict,
    base_dir: Path,
    workspace_root: Path,
    ticks_per_bar: int,
) -> tuple[list[dict], list[PlaylistItem]]:
    """Create new type-5 automation clips cloned from donor FLPs, linked via event 227 and placed on event 233."""
    entries = plan.get("new_automation_clips", [])
    if "new_automation_clips" in plan and plan["schema_version"] != "1.3":
        raise PlanError("UNSUPPORTED_FEATURE", "new_automation_clips needs schema_version 1.3")
    if not isinstance(entries, list) or len(entries) > MAX_NEW_AUTOMATION_CLIPS:
        raise PlanError("INVALID_VALUE", f"new_automation_clips must be a list of at most {MAX_NEW_AUTOMATION_CLIPS} entries")
    if entries and plan.get("delete_channels"):
        raise PlanError("INVALID_VALUE", "new_automation_clips cannot be combined with delete_channels in the same plan")
    root = workspace_root.resolve()
    parsed: dict[Path, tuple[Project, str]] = {}
    report: list[dict] = []
    added_items: list[PlaylistItem] = []
    seen_names: set[str] = set()
    for pos, entry in enumerate(entries):
        where = f"new_automation_clips[{pos}]"
        if not isinstance(entry, dict) or set(entry) - NEW_AUTO_REQUIRED - NEW_AUTO_OPTIONAL or not NEW_AUTO_REQUIRED <= set(entry):
            raise PlanError(
                "INVALID_VALUE",
                f"{where}: entries require {sorted(NEW_AUTO_REQUIRED)}, optional {sorted(NEW_AUTO_OPTIONAL)}",
            )
        name = entry["name"]
        if not isinstance(name, str) or not name or name.casefold() in seen_names:
            raise PlanError("INVALID_VALUE", f"{where}.name: must be a unique non-empty string")
        seen_names.add(name.casefold())
        allow_master = entry.get("allow_master", False)
        if not isinstance(allow_master, bool):
            raise PlanError("INVALID_VALUE", f"{where}.allow_master: must be boolean")
        donor_idx = int(_number(entry["donor_channel"], f"{where}.donor_channel", None, 0, True))
        if not isinstance(entry["donor_flp"], str) or not entry["donor_flp"]:
            raise PlanError("INVALID_VALUE", f"{where}.donor_flp: non-empty text")
        if not isinstance(entry["expected_donor_channel_name"], str):
            raise PlanError("INVALID_VALUE", f"{where}.expected_donor_channel_name: text")
        if not isinstance(entry["donor_sha256"], str) or len(entry["donor_sha256"]) != 64:
            raise PlanError("INVALID_VALUE", f"{where}.donor_sha256: 64-char hex sha256")
        track = int(_number(entry["track"], f"{where}.track", None, 1, True))
        if track > 500:
            raise PlanError("INVALID_VALUE", f"{where}.track: must be <= 500")
        bar_start = _number(entry["bar_start"], f"{where}.bar_start", None, 1)
        bars = _number(entry["bars"], f"{where}.bars", None)
        if bars <= 0:
            raise PlanError("INVALID_VALUE", f"{where}.bars: must be > 0")
        if (bar_start - 1) > 0xFFFFFFFF / ticks_per_bar or bars > 0xFFFFFFFF / ticks_per_bar:
            raise PlanError("INVALID_VALUE", f"{where}: bar_start/bars exceed 32-bit tick range")
        pos_ticks = int(round((bar_start - 1) * ticks_per_bar))
        len_ticks = int(round(bars * ticks_per_bar))
        if abs((bar_start - 1) * ticks_per_bar - pos_ticks) > 1e-6 or abs(bars * ticks_per_bar - len_ticks) > 1e-6:
            raise PlanError("INVALID_VALUE", f"{where}: bar_start and bars must resolve to whole ticks")
        if len_ticks <= 0 or pos_ticks + len_ticks > 0xFFFFFFFF:
            raise PlanError("INVALID_VALUE", f"{where}: clip range exceeds 32-bit tick range")

        given = Path(entry["donor_flp"])
        path = (given if given.is_absolute() else base_dir / given).resolve()
        if not path.is_relative_to(root):
            raise PlanError("DONOR_OUTSIDE_WORKSPACE", f"{where}: donor FLP must lie inside the workspace")
        if path.suffix.lower() != ".flp" or not path.is_file():
            raise PlanError("DONOR_MISSING", f"{where}: donor FLP not found: {entry['donor_flp']}")
        if path not in parsed:
            if path.stat().st_size > MAX_DONOR_FLP_BYTES:
                raise PlanError("DONOR_UNSUPPORTED", f"{where}: donor FLP is larger than 128 MB")
            raw = path.read_bytes()
            try:
                parsed[path] = (Project.parse(raw), _sha(raw))
            except FlpError as exc:
                raise PlanError("DONOR_UNSUPPORTED", f"{where}: cannot read donor FLP: {exc}") from exc
        donor, sha = parsed[path]
        if sha != entry["donor_sha256"]:
            raise PlanError("DONOR_HASH_MISMATCH", f"{where}: donor FLP is {sha}")
        d_info = donor.channel_info().get(donor_idx)
        if d_info is None:
            raise PlanError("DONOR_CHANNEL_MISSING", f"{where}: donor has no channel {donor_idx}")
        if d_info.get("name") != entry["expected_donor_channel_name"]:
            raise PlanError(
                "DONOR_IDENTITY_MISMATCH",
                f"{where}: donor channel {donor_idx} is named {d_info.get('name')!r}, "
                f"expected {entry['expected_donor_channel_name']!r}",
            )
        if d_info.get("type") != AUTOMATION_CHANNEL:
            raise PlanError("AUTOMATION_CLIP_REFUSED", f"{where}: donor channel {donor_idx} is not type 5")

        control_id = resolve_new_automation_target(project, entry["target"], f"{where}.target")
        try:
            row = project.add_automation_clip_from(
                donor, donor_idx,
                name=name, control_id=control_id, points=entry["points"],
                track=track - 1, position=pos_ticks, length=len_ticks,
                allow_master=allow_master,
            )
        except FlpError as exc:
            raise PlanError("AUTOMATION_CLIP_REFUSED", f"{where}: {exc}") from exc
        new_ch = row["channel"]
        channels[new_ch] = project.channel_info()[new_ch]
        added_item = next(it for it in reversed(project.playlist()) if it.channel == new_ch)
        added_items.append(added_item)
        report.append({
            **row,
            "track_1based": track,
            "bar_start": bar_start,
            "bars": bars,
            "donor_sha256": sha,
            "donor_channel": donor_idx,
            "expected_points": project.automation_clip_points(new_ch),
            **({"warning": "the file does not say how many parameters this effect has or what they are called; compare "
                           "param_index with fl_state plugin_params"} if entry["target"]["kind"] == "mixer_fx_param"
               else {"warning": "the file does not say how many parameters this generator has or what they are called; compare "
                                "param_index with fl_state plugin_params"}
               if entry["target"]["kind"] == "channel_plugin_param"
               else {"warning": CHANNEL_AUTO_MEANING_NOTES[entry["target"]["kind"]]}
               if entry["target"]["kind"] in CHANNEL_AUTO_MEANING_NOTES else {}),
        })
    return report, added_items


def build(plan: dict, base_dir: Path | None = None,
          path_map: list[tuple[str, str]] | None = None, workspace_root: Path | None = None) -> dict:
    base_dir = base_dir or Path.cwd()
    workspace_root = Path(workspace_root) if workspace_root else base_dir
    path_map = path_map or []
    if not isinstance(plan, dict):
        raise PlanError("INVALID_PLAN", "plan must be an object")
    unknown = set(plan) - TOP_FIELDS
    if unknown:
        raise PlanError("UNKNOWN_FIELD", f"unknown fields: {sorted(unknown)}")
    missing = REQUIRED - set(plan)
    if missing:
        raise PlanError("MISSING_FIELD", f"missing fields: {sorted(missing)}")
    if plan["schema_version"] not in SCHEMA_VERSIONS:
        raise PlanError("UNSUPPORTED_VERSION", f"schema_version {plan['schema_version']!r}")
    dry_run = plan.get("dry_run", True)
    if not isinstance(dry_run, bool):
        raise PlanError("INVALID_VALUE", "dry_run must be boolean")
    replace = plan.get("replace_playlist", False)
    if not isinstance(replace, bool):
        raise PlanError("INVALID_VALUE", "replace_playlist must be boolean")
    song_mode = plan.get("song_mode", False)
    if not isinstance(song_mode, bool):
        raise PlanError("INVALID_VALUE", "song_mode must be boolean")
    if replace and plan["schema_version"] not in {"1.2", "1.3"}:
        raise PlanError("UNSUPPORTED_FEATURE", "replace_playlist needs schema_version 1.2")

    template = (base_dir / plan["template_flp"]).resolve()
    output = (base_dir / plan["output_flp"]).resolve()
    if not template.is_file():
        raise PlanError("TEMPLATE_MISSING", str(template))
    if output == template:
        raise PlanError("OUTPUT_IS_TEMPLATE", str(output))
    if output.suffix.lower() != ".flp":
        raise PlanError("INVALID_VALUE", "output_flp must end with .flp")
    if output.exists():
        raise PlanError("OUTPUT_EXISTS", str(output))
    data = template.read_bytes()
    template_sha = _sha(data)
    if plan["template_sha256"] != template_sha:
        raise PlanError("TEMPLATE_HASH_MISMATCH", f"template is {template_sha}")
    try:
        project = Project.parse(data)
        items, template_channels = project.playlist(), project.channels
    except FlpError as exc:
        raise PlanError("UNSUPPORTED_TEMPLATE", str(exc))

    bpm = project.tempo
    if bpm is None or abs(bpm - _number(plan["bpm_expected"], "bpm_expected", minimum=1)) > 1e-6:
        raise PlanError("TEMPLATE_MISMATCH", f"template tempo is {bpm}")
    if project.ppq != plan["ppq_expected"]:
        raise PlanError("TEMPLATE_MISMATCH", f"template PPQ is {project.ppq}")
    ts = plan["time_signature_expected"]
    if not isinstance(ts, dict) or set(ts) != {"numerator", "denominator"}:
        raise PlanError("INVALID_VALUE", "time_signature_expected needs numerator and denominator")
    num, den = _project_meter(project)
    if (ts["numerator"], ts["denominator"]) != (num, den):
        raise PlanError("TEMPLATE_MISMATCH", f"template meter is {num}/{den}")
    # Tempo automation would make bar->ms conversion wrong; v1 refuses it.
    channels = project.channel_info()
    for ch in channels.values():
        if ch.get("type") == AUTOMATION_CHANNEL and "tempo" in ch.get("name", "").lower():
            raise PlanError("UNSUPPORTED_FEATURE", "template contains tempo automation")
    tempo_report = None
    if "tempo_bpm" in plan:   # first of all, so that every bar -> ms conversion below uses the new tempo
        if plan["schema_version"] != "1.3":
            raise PlanError("UNSUPPORTED_FEATURE", "tempo_bpm needs schema_version 1.3")
        try:
            tempo_report = project.change_tempo(plan["tempo_bpm"])
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", str(exc)) from exc
        bpm, items = project.tempo, project.playlist()
    track_report = _apply_playlist_tracks(project, plan)

    # v1.1: new audio channels cloned from an existing audio-clip channel.
    new_defs = plan.get("new_channels", [])
    if "new_channels" in plan and plan["schema_version"] == "1.0":
        raise PlanError("UNSUPPORTED_FEATURE", "new_channels needs schema_version 1.1")
    if not isinstance(new_defs, list):
        raise PlanError("INVALID_VALUE", "new_channels must be a list")
    audio_template = next((k for k, v in sorted(channels.items()) if v.get("type") == AUDIO_CHANNEL), None)
    new_ids, wav_len = {}, {}
    for nc in new_defs:
        if not isinstance(nc, dict) or set(nc) - {"id", "name", "sample", "mixer_insert"} \
                or not {"id", "name", "sample"} <= set(nc):
            raise PlanError("INVALID_VALUE", "new_channels entries are {id, name, sample, mixer_insert?}")
        nid = nc["id"]
        if not isinstance(nid, str) or not nid or nid in new_ids:
            raise PlanError("INVALID_VALUE", "new channel ids must be unique strings")
        if audio_template is None:
            raise PlanError("UNSUPPORTED_TEMPLATE", "template has no audio clip channel to clone")
        if not isinstance(nc["sample"], str) or not nc["sample"].lower().endswith(".wav"):
            raise PlanError("INVALID_VALUE", f"new channel {nid}: sample must be a .wav path")
        mi = int(_number(nc.get("mixer_insert", 0), "mixer_insert", nid, 0, True))
        if mi > 125:
            raise PlanError("INVALID_VALUE", "mixer_insert must be <= 125", nid)
        sample = nc["sample"]
        if not path_map:
            upper = sample.upper()
            if upper.startswith(FACTORY_TOKEN.upper() + "\\") or upper.startswith(FACTORY_TOKEN.upper() + "/"):
                try:
                    _, sample = resolve_sample(sample, workspace_root)
                except SampleError as exc:
                    raise PlanError(exc.code, exc.message, nid) from None
            else:
                cand = (Path(sample) if Path(sample).is_absolute() else (base_dir / sample)).resolve()
                allowed = [workspace_root.resolve(), factory_root().resolve(), *extra_sample_roots()]
                if not any(cand.is_relative_to(allowed_root) for allowed_root in allowed):
                    raise PlanError("PATH_OUTSIDE_WORKSPACE",
                                    f"new channel {nid}: sample resolves outside allowed roots", nid)
                sample = str(cand)
        wav_len[sample] = _wav_seconds(sample, path_map)
        index = project.add_audio_channel(audio_template, str(nc["name"]), sample, mi)
        channels[index] = {"index": index, "type": AUDIO_CHANNEL, "name": nc["name"], "sample": sample}
        new_ids[nid] = index

    # v1.3: generator channels cloned from a donor FLP.
    donor_report = _apply_donor_channels(project, channels, plan, base_dir, workspace_root)
    layer_create_report = _apply_layer_create(project, channels, plan, base_dir, workspace_root)
    layer_children_report = _apply_layer_children(project, plan)

    # v1.2: new patterns with notes, played by an existing generator channel.
    pat_defs = plan.get("new_patterns", [])
    if "new_patterns" in plan and plan["schema_version"] not in {"1.2", "1.3"}:
        raise PlanError("UNSUPPORTED_FEATURE", "new_patterns needs schema_version 1.2")
    if not isinstance(pat_defs, list):
        raise PlanError("INVALID_VALUE", "new_patterns must be a list")
    new_pats, pat_report = {}, {}
    full_replaced_slots: set[int] = set()
    channel_replaced_slots: set[tuple[int, int]] = set()
    template_slots = set(project.patterns()) | project.clip_patterns()   # clips may point to an emptied pattern FL dropped
    beat_ticks = project.ppq * 4 // den if den else project.ppq
    for npd in pat_defs:
        allowed_pat_keys = {
            "id", "channel", "notes", "midi", "transpose",
            "expected_channel_name", "expected_mixer_insert", "replace_pattern",
            "name", "channel_only",
        }
        if not isinstance(npd, dict) or set(npd) - allowed_pat_keys \
                or not {"id", "channel"} <= set(npd) or (("notes" in npd) == ("midi" in npd)):
            raise PlanError("INVALID_VALUE", "new_patterns entries are {id, channel, notes | midi, transpose?, name?, channel_only?}")
        pid = npd["id"]
        if not isinstance(pid, str) or not pid or pid in new_pats:
            raise PlanError("INVALID_VALUE", "new pattern ids must be unique strings")
        ch = int(_number(npd["channel"], "new_patterns[].channel", pid, 0, True))
        if 'name' in npd:
            pname = npd['name']
            if not isinstance(pname, str) or not pname or '\x00' in pname or len(pname) > 64:
                raise PlanError('INVALID_VALUE', 'pattern name must be non-empty text of at most 64 chars without NUL', pid)
        channel_only = npd.get('channel_only', False)
        if not isinstance(channel_only, bool):
            raise PlanError('INVALID_VALUE', 'channel_only must be a boolean', pid)
        if channel_only and 'replace_pattern' not in npd:
            raise PlanError('INVALID_VALUE', 'channel_only requires replace_pattern', pid)
        if 'expected_mixer_insert' in npd and 'expected_channel_name' not in npd:
            raise PlanError('MISSING_FIELD', 'expected_mixer_insert requires expected_channel_name', pid)
        if plan['schema_version'] == '1.3' and 'expected_channel_name' not in npd:
            raise PlanError('MISSING_FIELD', '1.3 note definitions require expected_channel_name', pid)
        slot = npd.get('replace_pattern')
        if 'replace_pattern' in npd:
            if plan['schema_version'] != '1.3':
                raise PlanError('UNSUPPORTED_FEATURE', 'replace_pattern needs schema_version 1.3', pid)
            slot = int(_number(slot, 'replace_pattern', pid, 1, True))
            if slot not in template_slots:
                raise PlanError('INVALID_VALUE', 'replacement slot must exist in the original template', pid)
            if channel_only:
                if slot in full_replaced_slots or (slot, ch) in channel_replaced_slots:
                    raise PlanError('INVALID_VALUE', 'a pattern channel may be replaced only once (and not with a full replacement)', pid)
            elif slot in full_replaced_slots or any(s == slot for s, _ in channel_replaced_slots):
                raise PlanError('INVALID_VALUE', 'a pattern slot may be replaced only once', pid)
        if 'expected_channel_name' in npd:
            try:
                resolved = resolve_generator(channels, npd['expected_channel_name'],
                                             mixer_insert=npd.get('expected_mixer_insert'))
            except FlpError as exc:
                raise PlanError('CHANNEL_IDENTITY_MISMATCH', str(exc), pid)
            if ch != resolved:
                raise PlanError('CHANNEL_IDENTITY_MISMATCH',
                                f'channel {ch} no longer identifies {npd["expected_channel_name"]!r}; now {resolved}', pid)
        if channels.get(ch, {}).get("type") not in NOTE_TARGET_TYPES:
            raise PlanError("UNSUPPORTED_FEATURE", f"channel {ch} is not a sampler, plug-in generator or Layer", pid)
        transpose = int(_number(npd.get("transpose", 0), "transpose", pid, -48, True))
        if transpose > 48:
            raise PlanError("INVALID_VALUE", "transpose must be <= 48", pid)
        raw = []
        if "notes" in npd:
            if not isinstance(npd["notes"], list) or not npd["notes"]:
                raise PlanError("INVALID_VALUE", "notes must be a non-empty list", pid)
            for n in npd["notes"]:
                if not isinstance(n, dict) or set(n) - {"start_beats", "length_beats", "key", "velocity", *NOTE_DETAILS} \
                        or not {"start_beats", "length_beats", "key"} <= set(n):
                    raise PlanError("INVALID_VALUE", "notes are {start_beats, length_beats, key, velocity?, " + "?, ".join(NOTE_DETAILS) + "?}", pid)
                pos = _number(n["start_beats"], "start_beats", pid, 0) * beat_ticks
                ln = _number(n["length_beats"], "length_beats", pid, 0) * beat_ticks
                if abs(pos - round(pos)) > 1e-6 or abs(ln - round(ln)) > 1e-6:
                    raise PlanError("INVALID_VALUE", "note positions must resolve to whole ticks", pid)
                raw.append({"position": int(round(pos)), "length": int(round(ln)),
                            "key": int(_number(n["key"], "key", pid, 0, True)),
                            "velocity": int(_number(n.get("velocity", 100), "velocity", pid, 1, True)),
                            "details": {name: n[name] for name in NOTE_DETAILS if name in n}})
        else:
            m = npd["midi"]
            if not isinstance(m, dict) or set(m) - {"path", "track", "midi_channel"} or "path" not in m:
                raise PlanError("INVALID_VALUE", "midi is {path, track?, midi_channel?}", pid)
            mpath = (Path(m["path"]) if Path(m["path"]).is_absolute() else (base_dir / m["path"])).resolve()
            if not mpath.is_relative_to(workspace_root.resolve()):
                raise PlanError("PATH_OUTSIDE_WORKSPACE", f"MIDI file resolves outside workspace: {m['path']}", pid)
            if not mpath.is_file():
                raise PlanError("SAMPLE_UNAVAILABLE", f"MIDI file not found: {m['path']}", pid)
            try:
                raw = read_midi_notes(mpath.read_bytes(), project.ppq, m.get("track"), m.get("midi_channel"))
            except (FlpError, IndexError, struct.error) as exc:
                raise PlanError("INVALID_VALUE", f"cannot read MIDI: {exc}", pid)
            if not raw:
                raise PlanError("INVALID_VALUE", "MIDI selection contains no notes", pid)
        notes = []
        for n in raw:
            key = n["key"] + transpose
            if not 0 <= key <= 127 or not 1 <= n["velocity"] <= 127:
                raise PlanError("INVALID_VALUE", f"note key {key} or velocity out of MIDI range", pid)
            try:
                notes.append(note_from_details(n["position"], n["length"], key, ch, n["velocity"], n.get("details", {})))
            except FlpError as exc:
                raise PlanError("INVALID_VALUE", str(exc), pid) from exc
        try:
            if slot is not None and channel_only:
                number = project.replace_pattern_channel_notes(slot, ch, notes)
            elif slot is not None:
                number = project.replace_pattern_notes(slot, notes)
            else:
                number = project.add_pattern(notes)
            if 'name' in npd:
                project.set_pattern_name(number, npd['name'])
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", str(exc), pid)
        new_pats[pid] = number
        if slot is not None:
            if channel_only:
                channel_replaced_slots.add((slot, ch))
            else:
                full_replaced_slots.add(slot)
        pat_notes = project.patterns().get(number, notes)
        entry_report = {"pattern": number, "channel": ch, "notes": len(pat_notes),
                        "span_ticks": max(n.position + n.length for n in pat_notes)}
        if 'name' in npd:
            entry_report["name"] = npd['name']
        if channel_only:
            entry_report["channel_only"] = True
            entry_report["channel_notes"] = len(notes)
        pat_report[pid] = entry_report

    named_slots: dict[int, str] = {}
    for pid, info in pat_report.items():
        if "name" in info and named_slots.setdefault(info["pattern"], info["name"]) != info["name"]:
            raise PlanError("INVALID_VALUE", f"pattern {info['pattern']} is given two different names", pid)
        # Several channel_only entries may share one pattern: the totals are those after the last of them.
        final_notes = project.patterns()[info["pattern"]]
        info["notes"] = len(final_notes)
        info["span_ticks"] = max(n.position + n.length for n in final_notes)

    deleted_report = _apply_delete_patterns(project, plan)
    if deleted_report:
        items = project.playlist()
    cleared_report = _apply_clear_patterns(project, channels, plan)
    deleted_channels_report = _apply_delete_channels(project, plan)
    if deleted_channels_report:
        channels = project.channel_info()
        items = project.playlist()
    automation_clip_report = _apply_automation_clips(project, plan)
    automation_clip_expected = {row["channel"]: project.automation_clip_points(row["channel"])
                                for row in automation_clip_report}
    sample_report = _apply_channel_samples(project, channels, plan, workspace_root)
    sampler_report = _apply_channel_sampler(project, channels, plan)
    preset_report = _apply_channel_presets(project, channels, plan, base_dir, workspace_root)
    level_report = _say_automated(_apply_channel_levels(project, channels, plan), lambda row: [
        hit for hit in project.channel_automation_targets(row["channel"], rids={0})[0] if hit["control_id"] or hit["source"] != "216"])
    channel_param_report = _apply_channel_params(project, channels, plan)
    channel_envelope_report = _apply_channel_envelopes(project, channels, plan)
    mixer_report = _say_automated(_apply_mixer_levels(project, plan),
                                  lambda row: project.mixer_automation_targets(row["insert"], include_volume=True)[0])
    mixer_fx_report, mixer_fx_checks = _apply_mixer_fx_chains(project, plan, base_dir, workspace_root)
    mixer_fx_slot_report, mixer_fx_slot_inserts = _apply_mixer_fx_slots(project, plan, base_dir, workspace_root)
    for check in mixer_fx_checks:
        if _mixer_insert_snapshot(project, check["target_insert"])["slots"] != check["slots"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"insert {check['target_insert']} FX slots differ after the copy")
    mixer_slot_report = _apply_mixer_slots(project, plan)
    mixer_param_report = _apply_mixer_params(project, plan)
    # what the file has to hold is known only now: the two lines above may change the same inserts
    mixer_fx_slot_expected = {
        ins: _mixer_insert_snapshot(project, ins)["slots"] for ins in sorted(mixer_fx_slot_inserts)
    }
    for check in mixer_fx_checks:
        snap = _mixer_insert_snapshot(project, check["target_insert"])
        check.update({key: snap[key] for key in ("slots", "eq", "stereo_separation_raw") if check[key] is not None})
    mixer_send_report = _apply_mixer_sends(project, plan)

    tracks = plan["tracks"]
    # a plan that only changes levels, samples, instruments, deleted patterns/channels, channel groups, mixer FX/slots/params/sends or automation needs no clips and no tracks
    clipless = (not replace or bool(plan.get("audio_clips"))) and plan.get("clips") == [] and not pat_defs and any(
        plan.get(key) for key in ("clear_patterns", "delete_patterns", "delete_channels", "channel_groups", "layer_create", "layer_children", "channel_levels", "channel_params", "channel_envelopes", "mixer_levels", "mixer_slots", "mixer_params", "mixer_names", "mixer_inputs", "playlist_tracks",
                                  "mixer_sends", "mixer_fx_chains", "mixer_fx_slots", "channel_samples", "channel_sampler", "channel_presets", "donor_channels", "automation", "automation_clips",
                                  "new_automation_clips", "audio_clips", "markers"))
    if not isinstance(tracks, list) or (not tracks and not clipless):
        raise PlanError("INVALID_VALUE", "tracks must be a non-empty list")
    declared = set()
    for t in tracks:
        if not isinstance(t, dict) or set(t) - {"index", "name"} or "index" not in t:
            raise PlanError("INVALID_VALUE", "track entries are {index, name?}")
        idx = _number(t["index"], "tracks[].index", minimum=1, integer=True)
        if idx > 500 or idx in declared:
            raise PlanError("INVALID_VALUE", f"track index {idx} invalid or duplicated")
        declared.add(int(idx))
        if "name" in t:
            if not isinstance(t["name"], str):
                raise PlanError("INVALID_VALUE", "track name must be text")
            try:
                project.set_playlist_track(int(idx), name=t["name"])
            except FlpError as exc:
                raise PlanError("UNSUPPORTED_TEMPLATE", str(exc)) from exc

    if project.ppq * num * 4 % den:
        raise PlanError("UNSUPPORTED_FEATURE", "meter does not resolve to whole ticks")
    ticks_per_bar = project.ppq * num * 4 // den
    seconds_per_bar = num * 4 / den * 60.0 / bpm
    marker_report, saved_ro_markers = _apply_markers(project, plan, ticks_per_bar)
    new_auto_clip_report, new_auto_items = _apply_new_automation_clips(
        project, channels, plan, base_dir, workspace_root, ticks_per_bar
    )
    audio_clip_report, audio_items = _apply_audio_clips(project, plan, workspace_root, ticks_per_bar, seconds_per_bar,
                                                        template_channels if replace else 0)
    record = next((i.template for i in items if i.pattern is not None), items[0].template if items else PATTERN_ITEM_TEMPLATE)
    new_auto_items = new_auto_items + audio_items   # both are on the playlist already
    if new_auto_items:
        items = project.playlist()
    automation_report, lane = _apply_automation(project, plan, new_pats, ticks_per_bar, declared,
                                                {item.track + 1 for item in new_auto_items})
    if lane is not None and lane["rename"]:
        try:
            project.set_playlist_track(lane["track"], name=lane["name"])
        except FlpError as exc:
            raise PlanError("UNSUPPORTED_TEMPLATE", f"automation lane track {lane['track']}: {exc}") from exc
    clips = plan["clips"]
    if not isinstance(clips, list) or (not clips and not clipless):
        raise PlanError("INVALID_VALUE", "clips must be a non-empty list")
    counter = max((i.counter for i in items), default=0)
    templates = {"pattern": record,
                 "audio": next((i.template for i in items if i.channel is not None
                                and channels.get(i.channel, {}).get("type") == AUDIO_CHANNEL), None)}
    seen, resolved, new_items = set(), [], []
    for c in clips:
        cid = c.get("id") if isinstance(c, dict) else None
        if not isinstance(cid, str) or not cid or cid in seen:
            raise PlanError("INVALID_VALUE", "every clip needs a unique string id", cid)
        seen.add(cid)
        if set(c) - {"id", "track", "bar_start", "bars", "source"}:
            raise PlanError("UNKNOWN_FIELD", f"unknown clip fields {sorted(set(c) - {'id','track','bar_start','bars','source'})}", cid)
        track = int(_number(c.get("track"), "track", cid, 1, True))
        if track not in declared:
            raise PlanError("UNDECLARED_TRACK", f"track {track} is not in tracks[]", cid)
        bar_start = _number(c.get("bar_start"), "bar_start", cid, 1, True)
        bars = _number(c.get("bars"), "bars", cid, 1, plan['schema_version'] != '1.3')
        if (bar_start - 1) > 0xFFFFFFFF / ticks_per_bar or bars > 0xFFFFFFFF / ticks_per_bar:   # before int()/round()
            raise PlanError('INVALID_VALUE', 'clip position and length must fit the 32-bit tick range of the file', cid)
        if abs(bars * ticks_per_bar - round(bars * ticks_per_bar)) > 1e-6:
            raise PlanError('INVALID_VALUE', 'clip bars must resolve to whole ticks', cid)
        src = c.get("source")
        if not isinstance(src, dict) or len(src) == 0:
            raise PlanError("INVALID_VALUE", "source is required", cid)
        pos = int((bar_start - 1) * ticks_per_bar)
        length = int(round(bars * ticks_per_bar))
        if pos < 0 or pos + length > 0xFFFFFFFF:
            raise PlanError('INVALID_VALUE', 'clip position and length must fit the 32-bit tick range of the file', cid)
        counter += 1
        entry = {"id": cid, "track": track, "position_ticks": pos, "length_ticks": length}
        if set(src) == {"new_pattern"}:
            if src["new_pattern"] not in new_pats:
                raise PlanError("UNKNOWN_SOURCE", f"new_pattern {src['new_pattern']!r} is not declared", cid)
            if templates["pattern"] is None:
                raise PlanError("UNSUPPORTED_TEMPLATE", "template has no playlist clip to copy flags from", cid)
            pat = new_pats[src["new_pattern"]]
            item = PlaylistItem(pos, length, track - 1, pattern=pat, counter=counter,
                                template=templates["pattern"])
            entry["source"] = {"new_pattern": src["new_pattern"], "pattern": pat}
        elif set(src) == {"pattern"}:
            pat = int(_number(src["pattern"], "source.pattern", cid, 1, True))
            known = {i.pattern for i in items if i.pattern is not None}
            if pat not in known:
                # v1 only references patterns that the template already places.
                raise PlanError("UNKNOWN_SOURCE", f"pattern {pat} is not used in the template", cid)
            item = PlaylistItem(pos, length, track - 1, pattern=pat, counter=counter,
                                template=templates["pattern"])
            entry["source"] = {"pattern": pat}
        elif set(src) in ({"channel", "source_start_s"}, {"new_channel", "source_start_s"}):
            if "new_channel" in src:
                if src["new_channel"] not in new_ids:
                    raise PlanError("UNKNOWN_SOURCE", f"new_channel {src['new_channel']!r} is not declared", cid)
                ch = new_ids[src["new_channel"]]
            else:
                ch = int(_number(src["channel"], "source.channel", cid, 0, True))
            info = channels.get(ch)
            if info is None:
                raise PlanError("UNKNOWN_SOURCE", f"channel {ch} does not exist", cid)
            if info.get("type") != AUDIO_CHANNEL:
                raise PlanError("UNSUPPORTED_FEATURE", f"channel {ch} is not an audio clip channel", cid)
            if templates["audio"] is None:
                raise PlanError("UNSUPPORTED_TEMPLATE", "template has no audio clip to copy flags from", cid)
            start = _number(src["source_start_s"], "source_start_s", cid, 0)
            sample = info.get("sample")
            if not sample:
                raise PlanError("SAMPLE_UNAVAILABLE", f"channel {ch} has no sample", cid)
            if sample not in wav_len:
                wav_len[sample] = _wav_seconds(sample, path_map)
            source_per_bar = seconds_per_bar
            try:
                units, multiplier = project.clip_stretch_raw(ch)
            except FlpError as exc:
                raise PlanError("UNSUPPORTED_FEATURE", str(exc), cid) from exc
            if units:   # a clip that follows the tempo: ``units`` (192 per beat at 96 PPQ) is the length of its whole sample
                if multiplier or project.ppq != 96:
                    raise PlanError("UNSUPPORTED_FEATURE", f"channel {ch} is stretched in a way this builder cannot place", cid)
                source_per_bar = wav_len[sample] * 192.0 * (ticks_per_bar / project.ppq) / units
            end = start + bars * source_per_bar
            if end > wav_len[sample] + 1e-6:
                raise PlanError("SOURCE_OUT_OF_RANGE",
                                f"fragment ends at {end:.3f}s, sample is {wav_len[sample]:.3f}s", cid)
            item = PlaylistItem(pos, length, track - 1, channel=ch, start_offset=start * 1000.0,
                                end_offset=end * 1000.0, counter=counter, template=templates["audio"])
            entry.update(source={"channel": ch, "source_start_s": start, **({"new_channel": src["new_channel"]} if "new_channel" in src else {})},
                         source_end_s=round(end, 12))
        else:
            raise PlanError("INVALID_VALUE", "source is {pattern}, {new_pattern}, {channel, source_start_s} or {new_channel, source_start_s}", cid)
        if item.pattern is not None and bars != int(bars):
            score = project.patterns().get(item.pattern, [])
            span = max((n.position+n.length for n in score), default=0)
            natural_length = max(ticks_per_bar, math.ceil(span/ticks_per_bar)*ticks_per_bar)
            if length >= natural_length:
                raise PlanError('UNSUPPORTED_FEATURE',
                                'fractional pattern extension/looping is not validated; only right trims within the score are supported', cid)
            # Proven by native FL26.1.7 right-trim -> save -> decode fixture.
            # Integer ticks here, unlike float milliseconds for audio clips.
        if item.pattern is not None:
            item.start_offset, item.end_offset = 0, length
        new_items.append(item)
        resolved.append(entry)

    if lane is not None:
        if templates["pattern"] is None:
            raise PlanError("UNSUPPORTED_TEMPLATE", "template has no playlist clip to copy flags from (automation lane)")
        counter += 1
        item = PlaylistItem(0, lane["length_ticks"], lane["track"] - 1, pattern=lane["pattern"], counter=counter,
                            template=templates["pattern"])
        item.start_offset, item.end_offset = 0, lane["length_ticks"]
        new_items.append(item)
        resolved.append({"id": "automation-lane", "track": lane["track"], "position_ticks": 0,
                         "length_ticks": lane["length_ticks"], "source": {"automation_lane": lane["pattern"]}})
    replaced_slots = full_replaced_slots | {s for s, _ in channel_replaced_slots}
    channel_group_report = _apply_channel_groups(project, plan)
    mixer_input_report = _apply_mixer_inputs(project, plan)
    mixer_name_report = _apply_mixer_names(project, plan)
    report = {
        "status": "validated", "dry_run": dry_run, "template_sha256": template_sha,
        "plan_sha256": _sha(_canonical(plan)),
        "new_channels": new_ids, "donor_channels": donor_report, "layer_create": layer_create_report, "layer_children": layer_children_report, "new_patterns": pat_report,
        "clear_patterns": cleared_report, "deleted_patterns": deleted_report, "deleted_channels": deleted_channels_report,
        "channel_groups": channel_group_report,
        "channel_levels": level_report, "channel_params": channel_param_report,
        "channel_envelopes": channel_envelope_report, "mixer_levels": mixer_report,
        "mixer_fx_chains": mixer_fx_report,
        "mixer_fx_slots": mixer_fx_slot_report,
        "mixer_slots": mixer_slot_report,
        "mixer_params": mixer_param_report,
        "mixer_sends": mixer_send_report,
        "mixer_names": mixer_name_report,
        "mixer_inputs": mixer_input_report,
        "playlist_tracks": track_report,
        "channel_samples": sample_report, "channel_sampler": sampler_report, "channel_presets": preset_report, "automation": automation_report, "automation_clips": automation_clip_report,
        "audio_clips": audio_clip_report,
        "new_automation_clips": [
            {k: v for k, v in row.items() if k != "expected_points"} for row in new_auto_clip_report
        ],
        "markers": marker_report,
        **({"meter_note": "the project has a meter change: bars here count in its first meter, so behind the change they "
                          "differ from FL's ruler"} if any(row["type"] == "time_signature" for row in project.markers()) else {}),
        **({"tempo": tempo_report} if tempo_report else {}),
        **({"read_only_marker_types": list(MARKER_READ_ONLY_TYPES)} if marker_report else {}),
        "automation_lane": None if lane is None else {k: lane[k] for k in ("pattern", "name", "track", "bars",
                                                                           "length_ticks", "events", "entries")},
        "changes": {"channels_added": len(new_ids) + len(donor_report) + len(layer_create_report) + len(new_auto_clip_report) + len(audio_clip_report),
                    "channels_deleted": len(deleted_channels_report["deleted"]) if deleted_channels_report else 0,
                    "layers_created": len(layer_create_report),
                    "layer_children_changed": len(layer_children_report),
                    "patterns_added": sum(row.get("replace_pattern") is None for row in pat_defs) + (lane is not None), "patterns_replaced": len(replaced_slots), "patterns_cleared": len(cleared_report), "patterns_deleted": len(deleted_report), "pattern_clips_added": sum(i.pattern is not None for i in new_items),
                    "audio_clips_added": sum(i.channel is not None for i in new_items) + len(audio_items),
                    "new_automation_clips_added": len(new_auto_clip_report),
                    "markers_changed": len(marker_report),
                    "mixer_fx_chains_copied": len(mixer_fx_report),
                    "mixer_fx_slots_changed": len(mixer_fx_slot_report),
                    "mixer_slots_changed": len(mixer_slot_report),
                    "mixer_params_changed": len(mixer_param_report),
                    "mixer_sends_changed": len(mixer_send_report),
                    "mixer_names_changed": len(mixer_name_report),
                    "mixer_inputs_changed": len(mixer_input_report),
                    "playlist_tracks_changed": len(track_report),
                    "channel_params_changed": len(channel_param_report),
                    "channel_envelopes_changed": len(channel_envelope_report),
                    "channel_groups_changed": len(channel_group_report)},
        "resolved_clips": resolved, "verification": {"status": "not_run"},
    }
    for ni in new_items:
        for ai in new_auto_items:
            if ni.track == ai.track and ni.position < ai.position + ai.length and ai.position < ni.position + ni.length:
                raise PlanError("TRACK_OCCUPIED", f"new clip overlaps a new automation or audio clip on track {ni.track + 1}")
    track_states = project.playlist_tracks()
    disabled = sorted({i.track + 1 for i in new_items
                       if i.track + 1 in track_states and not track_states[i.track + 1]["enabled"]})
    if disabled:
        raise PlanError("TRACK_DISABLED", f"new clips target disabled Playlist tracks {disabled}; prepare an enabled template explicitly")
    report["replaced_template_clips"] = (len(items) - len(new_auto_items)) if replace else 0
    kept = list(new_auto_items) if replace else items
    if tempo_report:   # of the playlist as it will be
        tempo_report["overlapping_clips"] = overlapping_clips(kept + new_items)
    if song_mode:
        project.set_song_mode()
    if dry_run:
        return report
    if new_items or replace:   # otherwise the playlist event stays as it is
        project.set_playlist(kept + new_items)
    out = project.serialize()
    again = Project.parse(out)
    reparsed = again.playlist()
    if len(reparsed) != len(kept) + len(new_items):
        raise PlanError("BUILD_VERIFY_FAILED", "re-parsed clip count differs")
    again_tracks = again.playlist_tracks()
    for t in tracks:
        if "name" in t and again_tracks.get(t["index"], {}).get("name") != t["name"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"track {t['index']} label differs after re-parse")
    for entry in level_report:
        if again.channel_volume_raw(entry["channel"]) != entry["raw_after"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"channel {entry['channel']} volume differs after re-parse")
    for row in channel_param_report:
        got_filt = again.channel_filter_raw(row["channel"])
        for k, expected_val in row["after"].items():
            if got_filt is None or got_filt.get(k) != expected_val:
                raise PlanError("BUILD_VERIFY_FAILED", f"channel {row['channel']} {k} differs after re-parse")
    for row in channel_envelope_report:
        got_env = again.channel_envelope_raw(row["channel"], row["envelope"])
        for k, expected_val in row["after"].items():
            if got_env is None or got_env.get(k) != expected_val:
                raise PlanError(
                    "BUILD_VERIFY_FAILED",
                    f"channel {row['channel']} {row['envelope']} envelope {k} differs after re-parse",
                )
    for entry in sample_report:
        if again.channel_sample_path(entry["channel"]) != entry["sample"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"channel {entry['channel']} sample path differs after re-parse")
    for row in cleared_report:
        again_pats = again.patterns()
        pat = row["pattern"]
        if pat not in again_pats:
            raise PlanError("BUILD_VERIFY_FAILED", f"cleared pattern {pat} missing after re-parse")
        if again.pattern_names().get(pat, "") != row["name"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"cleared pattern {pat} name differs after re-parse")
        if row["channel"] is None:
            if again_pats[pat]:
                raise PlanError("BUILD_VERIFY_FAILED", f"cleared pattern {pat} still has notes after re-parse")
        else:
            if any(n.channel == row["channel"] for n in again_pats[pat]):
                raise PlanError("BUILD_VERIFY_FAILED", f"cleared pattern {pat} channel {row['channel']} still has notes after re-parse")
    for row in track_report:
        got = again.playlist_track_state(row["track"])
        renamed = row["track"] in {t["index"] for t in tracks if "name" in t} | ({lane["track"]} if lane else set())
        if any(got[k] != v for k, v in row["after"].items() if not (k == "name" and renamed)):
            raise PlanError("BUILD_VERIFY_FAILED", f"playlist track {row['track']} differs after re-parse")
        if renamed and "name" in row["after"]:
            row["after"]["name"] = got["name"]   # a later part of the plan named the track
    if lane and lane["rename"] and again.playlist_track_state(lane["track"])["name"] != lane["name"]:
        raise PlanError("BUILD_VERIFY_FAILED", f"automation lane name on track {lane['track']} differs after re-parse")
    for row in mixer_input_report:
        if again.mixer_record_input(row["insert"]) != row["after"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"insert {row['insert']} recording input differs after re-parse")
    for row in mixer_name_report:
        if again.mixer_insert_name(row["insert"]) != row["name_after"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"insert {row['insert']} name differs after re-parse")
    if channel_group_report:
        if again.channel_groups() != project.channel_groups():
            raise PlanError("BUILD_VERIFY_FAILED", "channel groups differ after re-parse")
        for ch_idx in project.channel_info():
            if again.channel_group_index(ch_idx) != project.channel_group_index(ch_idx):
                raise PlanError("BUILD_VERIFY_FAILED", f"channel {ch_idx} group index differs after re-parse")
    if marker_report:
        if again.markers() != project.markers():
            raise PlanError("BUILD_VERIFY_FAILED", "arrangement markers differ after re-parse")
        if again.read_only_marker_bytes() != saved_ro_markers:
            raise PlanError("BUILD_VERIFY_FAILED", "read-only arrangement markers changed after re-parse")
    if mixer_fx_checks or mixer_fx_slot_expected or mixer_slot_report or mixer_param_report or mixer_send_report:
        again_mixer = again.mixer_info(include_empty=True)
        if not again_mixer.get("supported"):
            raise PlanError("BUILD_VERIFY_FAILED", "mixer info unsupported after re-parse")
        by_insert = {row["insert"]: row for row in again_mixer["inserts"]}
        for ins, expected_slots in mixer_fx_slot_expected.items():
            got_ins = by_insert.get(ins)
            if got_ins is None or got_ins["slots"] != expected_slots:
                raise PlanError("BUILD_VERIFY_FAILED",
                                f"insert {ins} FX slots differ after re-parse (mixer_fx_slots)")
        for check in mixer_fx_checks:
            got_ins = by_insert.get(check["target_insert"])
            if got_ins is None or got_ins["slots"] != check["slots"]:
                raise PlanError("BUILD_VERIFY_FAILED",
                                f"insert {check['target_insert']} FX slots differ after re-parse")
            if check["eq"] is not None and got_ins["eq"] != check["eq"]:
                raise PlanError("BUILD_VERIFY_FAILED",
                                f"insert {check['target_insert']} EQ differs after re-parse")
            if check["stereo_separation_raw"] is not None and got_ins["stereo_separation_raw"] != check["stereo_separation_raw"]:
                raise PlanError("BUILD_VERIFY_FAILED",
                                f"insert {check['target_insert']} stereo separation differs after re-parse")
        for row in mixer_slot_report:
            got_ins = by_insert.get(row["insert"])
            got_slot = next((s for s in (got_ins or {}).get("slots", []) if s["slot"] == row["slot"]), None)
            if got_slot is None or got_slot["mix_raw"] != row["mix_raw_after"]:
                raise PlanError("BUILD_VERIFY_FAILED",
                                f"insert {row['insert']} slot {row['slot']} mix_raw differs after re-parse")
        for row in mixer_param_report:
            got_ins = by_insert.get(row["insert"])
            for k, expected_val in row["after"].items():
                if k == "eq":
                    for band, fields in expected_val.items():
                        got_band = ((got_ins or {}).get("eq") or {}).get(band) or {}
                        for fk, fv in fields.items():
                            if got_band.get(fk) != fv:
                                raise PlanError("BUILD_VERIFY_FAILED",
                                                f"insert {row['insert']} eq.{band}.{fk} differs after re-parse")
                elif got_ins is None or got_ins.get(k) != expected_val:
                    raise PlanError("BUILD_VERIFY_FAILED",
                                    f"insert {row['insert']} {k} differs after re-parse")
        for row in mixer_send_report:
            got_ins = by_insert.get(row["insert"])
            got_send = next((s for s in (got_ins or {}).get("sends", []) if s["to_insert"] == row["to_insert"]), None)
            if row["after"]["enabled"]:
                if got_send is None or got_send["level_raw"] != row["after"]["level_raw"]:
                    raise PlanError("BUILD_VERIFY_FAILED",
                                    f"send {row['insert']} -> {row['to_insert']} differs after re-parse")
            elif got_send is not None:
                raise PlanError("BUILD_VERIFY_FAILED",
                                f"send {row['insert']} -> {row['to_insert']} still enabled after re-parse")
    if automation_report:
        written = again.automation_events()["recorded"]
        for entry in automation_report:
            mine = [(r["tick"], r["value"]) for r in written
                    if r["control_id"] == entry["control_id"] and r["pattern"] == entry["pattern"]]
            if mine != [tuple(e) for e in entry["events"]]:
                raise PlanError("BUILD_VERIFY_FAILED", f"automation of insert {entry['insert']} differs after re-parse")
    if lane is not None:
        if again.pattern_length(lane["pattern"]) != lane["length_ticks"] or again.patterns().get(lane["pattern"]) != []:
            raise PlanError("BUILD_VERIFY_FAILED", "automation lane pattern differs after re-parse")
        if sum(1 for i in reparsed if i.pattern == lane["pattern"]) != 1:
            raise PlanError("BUILD_VERIFY_FAILED", "automation lane must have exactly one clip after re-parse")
    got = again.patterns()
    got_names = again.pattern_names()
    for row in deleted_report:
        if row["pattern"] in got:
            raise PlanError("BUILD_VERIFY_FAILED", f"deleted pattern {row['pattern']} still present after re-parse")
        if row["removed_clips"] and any(i.pattern == row["pattern"] for i in reparsed):
            raise PlanError("BUILD_VERIFY_FAILED", f"clips of deleted pattern {row['pattern']} still present after re-parse")
    if deleted_channels_report is not None:
        if again.channels != deleted_channels_report["channels_after"]:
            raise PlanError("BUILD_VERIFY_FAILED", "channel count differs after delete_channels re-parse")
        if len(again.channel_info()) != deleted_channels_report["channels_after"]:
            raise PlanError("BUILD_VERIFY_FAILED", "channel blocks differ after delete_channels re-parse")
    if layer_create_report or layer_children_report:
        if again.channels != project.channels:
            raise PlanError("BUILD_VERIFY_FAILED", "channel count differs after Layer edit re-parse")
        again_info = again.channel_info()
        for row in layer_create_report:
            ch = row["channel"]
            meta = again_info.get(ch)
            if meta is None or meta.get("type") != 3 or meta.get("name") != row["name"]:
                raise PlanError("BUILD_VERIFY_FAILED", f"created Layer channel {ch} metadata differs after re-parse")
            if again.layer_children(ch) != project.layer_children(ch):
                raise PlanError("BUILD_VERIFY_FAILED", f"created Layer channel {ch} children differ after re-parse")
        for row in layer_children_report:
            ch = row["channel"]
            if again.layer_children(ch) != project.layer_children(ch):
                raise PlanError("BUILD_VERIFY_FAILED", f"Layer channel {ch} children differ after re-parse")
    for channel, points in automation_clip_expected.items():
        if again.automation_clip_points(channel) != points:
            raise PlanError("BUILD_VERIFY_FAILED", f"automation clip of channel {channel} differs after re-parse")
    for row in audio_clip_report:
        meta = again.channel_info().get(row["channel"], {})
        if again.channels != project.channels or (meta.get("type"), meta.get("name")) != (AUDIO_CHANNEL, row["name"]) \
                or meta.get("sample") != row["sample"] \
                or sum(i.channel == row["channel"] for i in reparsed) != len(row["places"]):
            raise PlanError("BUILD_VERIFY_FAILED", f"audio clip channel {row['channel']} differs after re-parse")
    audio_channels = {row["channel"] for row in audio_clip_report}
    if _clip_places(i for i in reparsed if i.channel in audio_channels) != _clip_places(audio_items):
        raise PlanError("BUILD_VERIFY_FAILED", "places of the audio clips differ after re-parse")
    if new_auto_clip_report:
        if again.channels != project.channels:
            raise PlanError("BUILD_VERIFY_FAILED", "channel count differs after new_automation_clips re-parse")
        again_info = again.channel_info()
        again_links, again_unrec = again.automation_links()
        if again_unrec:
            raise PlanError("BUILD_VERIFY_FAILED", f"unrecognized automation links after re-parse: {again_unrec}")
        for row in new_auto_clip_report:
            ch = row["channel"]
            meta = again_info.get(ch)
            if meta is None or meta.get("type") != AUTOMATION_CHANNEL or meta.get("name") != row["name"]:
                raise PlanError("BUILD_VERIFY_FAILED", f"new automation clip channel {ch} metadata differs after re-parse")
            if again.automation_clip_points(ch) != row["expected_points"]:
                raise PlanError("BUILD_VERIFY_FAILED", f"new automation clip channel {ch} points differ after re-parse")
            matched_links = [
                lk for lk in again_links
                if lk["flags"] == 0 and lk["channel"] == ch and lk["control_id"] == row["control_id"]
            ]
            if len(matched_links) != 1:
                raise PlanError("BUILD_VERIFY_FAILED", f"new automation clip channel {ch} link differs after re-parse")
            matched_items = [
                it for it in reparsed
                if it.pattern is None and it.channel == ch and it.track == row["track"]
                and it.position == row["position"] and it.length == row["length"]
                and it.start_offset == 0.0 and abs(it.end_offset - row["length_beats"]) < 1e-4
            ]
            if len(matched_items) != 1:
                raise PlanError("BUILD_VERIFY_FAILED", f"new automation clip channel {ch} playlist item differs after re-parse")
    for pid, info in pat_report.items():
        if len(got.get(info["pattern"], [])) != info["notes"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"pattern {pid} note count differs after re-parse")
        if "name" in info and got_names.get(info["pattern"]) != info["name"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"pattern {pid} name differs after re-parse")
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(output, "xb") as f:  # exclusive create: never overwrite
            f.write(out)
    except FileExistsError:
        raise PlanError("OUTPUT_EXISTS", str(output))
    report.update(status="built", output_flp=str(output), output_sha256=_sha(out))
    return report


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("plan")
    ap.add_argument("--path-map", action="append", default=[],
                    help="SRC=DST prefix mapping for sample paths")
    a = ap.parse_args(argv)
    plan_path = Path(a.plan)
    pm = [tuple(m.split("=", 1)) for m in a.path_map]
    try:
        rep = build(json.loads(plan_path.read_text(encoding="utf-8")), plan_path.parent, pm)
    except PlanError as e:
        rep = e.as_dict()
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep["status"] in ("validated", "built") else 2


if __name__ == "__main__":
    sys.exit(main())
