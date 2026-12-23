"""arrangement_build v1.3: identity-guarded reuse of existing note-pattern slots.

Contract agreed with Codex in AI Bridge thread t-5926ddae8a (2026-10-18).
Builds always start from the immutable template; the output must not exist.
v1.1 can clone audio channels; v1.2 adds new patterns with notes (inline or from a MIDI file)
played by an existing generator channel. It does not automate, mix or drive FL.
v1.3 may carry channel_levels: [{channel, expected_channel_name, level}], each a multiplier
(0.1..4.0) of that generator channel's current volume (docs/FLP-CHANNEL-LEVELS.md); a result above
the raw maximum is refused, never clamped.
v1.3 may carry channel_samples: [{channel, expected_channel_name, sample}], which replaces the sample
path (event 196) of a SAMPLER channel (docs/FLP-SAMPLE-SWAP.md). The file must exist, be a readable
PCM/float WAV and lie inside the workspace root or the FL factory-data root (fl_studio/sample_paths.py).
v1.3 may also carry mixer_levels: [{insert, expected_insert_name, level}], each a multiplier
(0.1..4.0) of that mixer insert's volume (docs/FLP-MIXER-LEVELS.md); the master insert is refused,
the insert name must match, and a result above 12800 (the largest proven raw value) is refused.
v1.3 may carry automation: [{target: {mixer_insert, property: "volume"}, initial, points: [{bar, value}], curve,
expected_insert_name?, pattern?}] (docs/FLP-AUTOMATION-EVENTS.md): recorded-point events 223 plus the initial-value event
216, written exactly as FL wrote them for one recorded value. Values are normalised 0..1; `curve` "step" writes one
event per point, "linear" one every 1/16 note. FL honours the events on load (render check 15.11.2026), but its ticks are
PATTERN-RELATIVE and replay with every clip of the pattern. An entry WITHOUT `pattern` therefore goes into the
automation lane: ONE new note-less pattern per plan (`automation_lane: {bars, track?, name?}`), its custom length set to
`bars` (event 164, docs/FLP-AUTOMATION-EVENTS.md) and ONE clip at bar 1 on its own new playlist track (default: the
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
import struct
import sys
import wave
from pathlib import Path

from ..sample_paths import FACTORY_TOKEN, SampleError, factory_root, resolve_sample, wav_info
from .binding import resolve_generator
from .format import (CHANNEL_LEVEL_MAX, CHANNEL_LEVEL_MIN, CHANNEL_VOLUME_MAX_RAW, MIXER_LEVEL_MAX,
                     MIXER_LEVEL_MIN, MIXER_VOLUME_MAX_RAW, FlpError, Note, PlaylistItem, Project,
                     mixer_automation_control_id, mixer_volume_automation_raw, read_midi_notes)

SCHEMA_VERSIONS = {"1.0", "1.1", "1.2", "1.3"}
TOP_FIELDS = {"schema_version", "new_channels", "new_patterns", "replace_playlist", "template_flp", "template_sha256", "output_flp",
              "bpm_expected", "ppq_expected", "time_signature_expected",
              "dry_run", "tracks", "clips", "channel_levels", "mixer_levels", "channel_samples", "donor_channels",
              "automation", "automation_lane"}
REQUIRED = TOP_FIELDS - {"dry_run", "new_channels", "new_patterns", "replace_playlist", "channel_levels", "mixer_levels",
                            "channel_samples", "donor_channels", "automation", "automation_lane"}
MAX_AUTOMATION_EVENTS = 2000   # events over all automation entries of one plan
AUTOMATION_PROPERTIES = ("volume",)   # mixer insert volume is the only control with an FL-written reference
GENERATOR_TYPES = {0, 2}  # sampler, plugin generator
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
    num = den = None
    for eid, v in project.events:
        if eid == 17 and num is None:
            num = v[0]
        elif eid == 18 and den is None:
            den = v[0]
    return num or 4, den or 4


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
                rate = struct.unpack_from("<I", fmt, 4)[0]
                block = struct.unpack_from("<H", fmt, 12)[0]
            elif cid == b"data" and rate and block:
                return size / block / rate
            else:
                f.seek(size + (size & 1), 1)
    raise PlanError("SAMPLE_UNSUPPORTED", f"no fmt/data chunk: {local}")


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


def _lane_spec(plan: dict, declared: set[int]) -> dict:
    """The validated ``automation_lane`` {bars, track, name} (defaults: track after the highest declared one)."""
    spec = plan.get("automation_lane")
    if not isinstance(spec, dict) or set(spec) - {"bars", "track", "name"} or "bars" not in spec:
        raise PlanError("AUTOMATION_LANE_REQUIRED", "automation entries without `pattern` need "
                                                    "automation_lane: {bars, track?, name?}")
    bars = int(_number(spec["bars"], "automation_lane.bars", None, 1, True))
    track = int(_number(spec["track"], "automation_lane.track", None, 1, True)) if "track" in spec \
        else max(declared) + 1
    if track > 500:
        raise PlanError("INVALID_VALUE", f"automation_lane.track {track} is beyond track 500")
    if track in declared:
        raise PlanError("INVALID_VALUE", f"automation_lane.track {track} is also a declared track; the lane needs its own")
    name = spec.get("name", "Automation")
    if not isinstance(name, str) or not name:
        raise PlanError("INVALID_VALUE", "automation_lane.name must be non-empty text")
    return {"bars": bars, "track": track, "name": name}


def _apply_automation(project: Project, plan: dict, new_pats: dict, ticks_per_bar: int,
                      declared: set[int] | None = None) -> tuple[list[dict], dict | None]:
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
                spec = _lane_spec(plan, declared or set())
                try:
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
        items = project.playlist()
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
            sample = str((base_dir / sample).resolve())
        wav_len[sample] = _wav_seconds(sample, path_map)
        index = project.add_audio_channel(audio_template, str(nc["name"]), sample, mi)
        channels[index] = {"index": index, "type": AUDIO_CHANNEL, "name": nc["name"], "sample": sample}
        new_ids[nid] = index

    # v1.3: generator channels cloned from a donor FLP (docs/FLP-DONOR-CHANNELS.md).
    donor_report = _apply_donor_channels(project, channels, plan, base_dir, workspace_root)

    # v1.2: new patterns with notes, played by an existing generator channel.
    pat_defs = plan.get("new_patterns", [])
    if "new_patterns" in plan and plan["schema_version"] not in {"1.2", "1.3"}:
        raise PlanError("UNSUPPORTED_FEATURE", "new_patterns needs schema_version 1.2")
    if not isinstance(pat_defs, list):
        raise PlanError("INVALID_VALUE", "new_patterns must be a list")
    new_pats, pat_report = {}, {}
    replaced_slots = set()
    template_slots = set(project.patterns())
    beat_ticks = project.ppq * 4 // den if den else project.ppq
    for npd in pat_defs:
        if not isinstance(npd, dict) or set(npd) - {"id", "channel", "notes", "midi", "transpose", "expected_channel_name", "expected_mixer_insert", "replace_pattern"} \
                or not {"id", "channel"} <= set(npd) or (("notes" in npd) == ("midi" in npd)):
            raise PlanError("INVALID_VALUE", "new_patterns entries are {id, channel, notes | midi, transpose?}")
        pid = npd["id"]
        if not isinstance(pid, str) or not pid or pid in new_pats:
            raise PlanError("INVALID_VALUE", "new pattern ids must be unique strings")
        ch = int(_number(npd["channel"], "new_patterns[].channel", pid, 0, True))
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
            if slot in replaced_slots:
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
        if channels.get(ch, {}).get("type") not in GENERATOR_TYPES:
            raise PlanError("UNSUPPORTED_FEATURE", f"channel {ch} is not a sampler/plugin generator", pid)
        transpose = int(_number(npd.get("transpose", 0), "transpose", pid, -48, True))
        if transpose > 48:
            raise PlanError("INVALID_VALUE", "transpose must be <= 48", pid)
        raw = []
        if "notes" in npd:
            if not isinstance(npd["notes"], list) or not npd["notes"]:
                raise PlanError("INVALID_VALUE", "notes must be a non-empty list", pid)
            for n in npd["notes"]:
                if not isinstance(n, dict) or set(n) - {"start_beats", "length_beats", "key", "velocity"} \
                        or not {"start_beats", "length_beats", "key"} <= set(n):
                    raise PlanError("INVALID_VALUE", "notes are {start_beats, length_beats, key, velocity?}", pid)
                pos = _number(n["start_beats"], "start_beats", pid, 0) * beat_ticks
                ln = _number(n["length_beats"], "length_beats", pid, 0) * beat_ticks
                if abs(pos - round(pos)) > 1e-6 or abs(ln - round(ln)) > 1e-6:
                    raise PlanError("INVALID_VALUE", "note positions must resolve to whole ticks", pid)
                raw.append({"position": int(round(pos)), "length": int(round(ln)),
                            "key": int(_number(n["key"], "key", pid, 0, True)),
                            "velocity": int(_number(n.get("velocity", 100), "velocity", pid, 1, True))})
        else:
            m = npd["midi"]
            if not isinstance(m, dict) or set(m) - {"path", "track", "midi_channel"} or "path" not in m:
                raise PlanError("INVALID_VALUE", "midi is {path, track?, midi_channel?}", pid)
            mpath = Path(m["path"]) if Path(m["path"]).is_absolute() else (base_dir / m["path"])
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
            notes.append(Note(n["position"], n["length"], key, ch, velocity=round(n["velocity"] * 128 / 127)))
        try:
            number = project.replace_pattern_notes(slot, notes) if slot is not None else project.add_pattern(notes)
        except FlpError as exc:
            raise PlanError("INVALID_VALUE", str(exc), pid)
        new_pats[pid] = number
        if slot is not None:
            replaced_slots.add(slot)
        pat_report[pid] = {"pattern": number, "channel": ch, "notes": len(notes),
                           "span_ticks": max(n.position + n.length for n in notes)}

    sample_report = _apply_channel_samples(project, channels, plan, workspace_root)
    level_report = _apply_channel_levels(project, channels, plan)
    mixer_report = _apply_mixer_levels(project, plan)

    tracks = plan["tracks"]
    # a plan that only changes levels, samples, instruments or automation needs no clips and no tracks
    clipless = not replace and plan.get("clips") == [] and not pat_defs and any(
        plan.get(key) for key in ("channel_levels", "mixer_levels", "channel_samples", "donor_channels", "automation"))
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
    automation_report, lane = _apply_automation(project, plan, new_pats, ticks_per_bar, declared)
    if lane is not None:
        try:
            project.set_playlist_track(lane["track"], name=lane["name"])
        except FlpError as exc:
            raise PlanError("UNSUPPORTED_TEMPLATE", f"automation lane track {lane['track']}: {exc}") from exc
    clips = plan["clips"]
    if not isinstance(clips, list) or (not clips and not clipless):
        raise PlanError("INVALID_VALUE", "clips must be a non-empty list")
    counter = max((i.counter for i in items), default=0)
    templates = {"pattern": next((i.template for i in items if i.pattern is not None),
                                 next((i.template for i in items), None)),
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
            end = start + bars * seconds_per_bar
            sample = info.get("sample")
            if not sample:
                raise PlanError("SAMPLE_UNAVAILABLE", f"channel {ch} has no sample", cid)
            if sample not in wav_len:
                wav_len[sample] = _wav_seconds(sample, path_map)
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
    report = {
        "status": "validated", "dry_run": dry_run, "template_sha256": template_sha,
        "plan_sha256": _sha(_canonical(plan)),
        "new_channels": new_ids, "donor_channels": donor_report, "new_patterns": pat_report, "channel_levels": level_report, "mixer_levels": mixer_report,
        "channel_samples": sample_report, "automation": automation_report,
        "automation_lane": None if lane is None else {k: lane[k] for k in ("pattern", "name", "track", "bars",
                                                                           "length_ticks", "events", "entries")},
        "changes": {"channels_added": len(new_ids) + len(donor_report), "patterns_added": len(new_pats) - len(replaced_slots) + (lane is not None), "patterns_replaced": len(replaced_slots), "pattern_clips_added": sum(i.pattern is not None for i in new_items),
                    "audio_clips_added": sum(i.channel is not None for i in new_items)},
        "resolved_clips": resolved, "verification": {"status": "not_run"},
    }
    track_states = project.playlist_tracks()
    disabled = sorted({i.track + 1 for i in new_items
                       if i.track + 1 in track_states and not track_states[i.track + 1]["enabled"]})
    if disabled:
        raise PlanError("TRACK_DISABLED", f"new clips target disabled Playlist tracks {disabled}; prepare an enabled template explicitly")
    report["replaced_template_clips"] = len(items) if replace else 0
    if dry_run:
        return report
    kept = [] if replace else items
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
    for entry in sample_report:
        if again.channel_sample_path(entry["channel"]) != entry["sample"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"channel {entry['channel']} sample path differs after re-parse")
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
    for pid, info in pat_report.items():
        if len(got.get(info["pattern"], [])) != info["notes"]:
            raise PlanError("BUILD_VERIFY_FAILED", f"pattern {pid} note count differs after re-parse")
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
