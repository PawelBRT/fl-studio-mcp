"""MusicPlan 1.0/1.1/1.2/1.3/1.4/1.5: roles and notes in, an arrangement_build 1.3 plan out.

Standard library only. See MUSIC-PLAN-1.0.md. ``validate`` never raises for bad
plan content; it collects every problem as ``{"path", "code", "message"}``.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..sample_paths import SampleError, resolve_sample, wav_info
from ..flp.build import AUTOMATION_PROPERTIES, MAX_AUTOMATION_EVENTS, expand_automation
from ..flp.format import (CHANNEL_LEVEL_MAX, CHANNEL_LEVEL_MIN, CHANNEL_VOLUME_MAX_RAW, MIXER_LEVEL_MAX,
                          MIXER_LEVEL_MIN, MIXER_VOLUME_MAX_RAW, PATTERN_LENGTH_MAX_TICKS, FlpError, Project,
                          mixer_volume_automation_raw)

SCHEMA_VERSION = "1.0"
SCHEMA_VERSIONS = ("1.0", "1.1", "1.2", "1.3", "1.4", "1.5")  # 1.1: per-part "level"; 1.2: several parts per role (part "id");
# 1.3: everything of 1.2 plus top-level "instruments" (generator channels cloned from a donor FLP);
# 1.4: everything of 1.3 plus "sound": "<bank id>" on a part or an instrument (docs/SOUND-BANK.md)
# 1.5: everything of 1.4 plus top-level "automation" (mixer insert volume events)
LEVEL_VERSIONS = ("1.1", "1.2", "1.3", "1.4", "1.5")
MULTI_PART_VERSIONS = ("1.2", "1.3", "1.4", "1.5")  # versions with part ids and several parts per role
INSTRUMENT_VERSIONS = ("1.3", "1.4", "1.5")
SOUND_VERSIONS = ("1.4", "1.5")
AUTOMATION_VERSIONS = ("1.5",)
SOUND_BANK_FILE = Path("sounds") / "bank.json"
SOUND_DEFAULT_KEYS = {"key_min": 12, "key_max": 108}  # pitched sound-bank instruments without their own range
SOUND_DEFAULT_DRUM_KEY = 60
TEMPLATE_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
USER_TEMPLATE_DIR = "templates"  # <workspace>/templates: user-made descriptors, searched before the packaged ones
PACKAGED_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"
PART_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
MAX_NEW_PATTERNS = 999  # arrangement_build: new_patterns maxItems and pattern numbers 1..999
MAX_NOTES_PER_PART = 20000
GRID_TOLERANCE = 1e-9
TONICS = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4, "F": 5, "F#": 6,
          "Gb": 6, "G": 7, "G#": 8, "Ab": 8, "A": 9, "A#": 10, "Bb": 10, "B": 11}
MODES = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "minor": (0, 2, 3, 5, 7, 8, 10),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
}
TOP_FIELDS = {"schema_version", "title", "template", "bpm", "key", "bars", "parts", "sections", "instruments",
              "automation"}
TOP_REQUIRED = TOP_FIELDS - {"instruments", "automation"}
ROLE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
MAX_INSTRUMENTS = 32
INSTRUMENT_REQUIRED = {"role", "kind", "donor"}
INSTRUMENT_OPTIONAL = {"key", "key_min", "key_max", "insert", "name", "sound"}
DONOR_REQUIRED = {"flp", "sha256", "channel", "channel_name"}
PART_REQUIRED = {"role", "pattern_bars", "notes"}
PART_OPTIONAL = {"velocity_scale", "level", "mix_level", "id", "sample", "sound"}  # mix_level, sample: same versions as level
NOTE_FIELDS = {"start_beats", "length_beats", "key", "velocity"}
SECTION_FIELDS = {"role", "part", "bar_start", "bars"}
KEY_FIELDS = {"tonic", "mode"}


@dataclass
class Result:
    """Outcome of ``validate``: every error and warning found."""

    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, path: str, code: str, message: str) -> None:
        self.errors.append({"path": path, "code": code, "message": message})

    def warn(self, path: str, code: str, message: str) -> None:
        self.warnings.append({"path": path, "code": code, "message": message})


def load_template(path: Path) -> dict:
    """Read a template descriptor JSON file."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def find_template(template_id: object, root: Path, packaged_dir: Path | None = None) -> Path | None:
    """Path of the descriptor for ``template_id``, or None.

    User-made descriptors (``<root>/templates/<id>.template.json``, written by ``flp`` action
    ``save_template``) are searched BEFORE the packaged ones in ``fl_studio/templates/``.
    """
    if not isinstance(template_id, str) or not TEMPLATE_ID.fullmatch(template_id):
        return None
    for folder in (Path(root) / USER_TEMPLATE_DIR, Path(packaged_dir) if packaged_dir else PACKAGED_TEMPLATE_DIR):
        candidate = folder / f"{template_id}.template.json"
        if candidate.is_file():
            return candidate
    return None


def beats_per_bar(template: dict) -> float:
    """Quarter-note beats in one bar of the template's time signature."""
    numerator, denominator = template["time_signature"]
    return numerator * 4 / denominator


# ---------------------------------------------------------------- type helpers

def _check_fields(res: Result, obj: object, path: str, required: set, optional: set = frozenset()) -> bool:
    """Report type, unknown and missing keys of an object. True when it is a dict."""
    if not isinstance(obj, dict):
        res.error(path, "WRONG_TYPE", f"{path}: expected object, got {obj!r}")
        return False
    for key in sorted(set(obj) - required - optional):
        res.error(f"{path}.{key}", "UNKNOWN_FIELD", f"{path}.{key}: unknown field")
    for key in sorted(required - set(obj)):
        res.error(f"{path}.{key}", "MISSING_FIELD", f"{path}.{key}: required field is missing")
    return True


def _number(res: Result, path: str, value: object) -> float | None:
    """Return a finite number (bool excluded) or report and return None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        res.error(path, "WRONG_TYPE", f"{path}: expected number, got {value!r}")
        return None
    if not math.isfinite(value):
        res.error(path, "NOT_FINITE", f"{path}: number must be finite, got {value!r}")
        return None
    return float(value)


def _integer(res: Result, path: str, value: object, low: int, high: int | None = None) -> int | None:
    """Return an int within [low, high] (bool excluded) or report and return None."""
    if isinstance(value, bool) or not isinstance(value, int):
        res.error(path, "WRONG_TYPE", f"{path}: expected integer, got {value!r}")
        return None
    if value < low or (high is not None and value > high):
        bound = f"{low}..{high}" if high is not None else f">= {low}"
        res.error(path, "OUT_OF_RANGE", f"{path}: {value!r} is outside {bound}")
        return None
    return value


def _on_grid(value: float, ppq: int) -> bool:
    ticks = value * ppq
    return abs(ticks - round(ticks)) <= GRID_TOLERANCE


# ------------------------------------------------------------------ validation

def validate(plan: object, template: dict, root: Path | None = None) -> Result:
    """Validate a MusicPlan against a template descriptor.

    With ``root`` (the workspace root) the template FLP is read, read-only, so a part's ``level``
    can also be checked against the raw volume maximum (LEVEL_EXCEEDS_MAX).
    """
    res = Result()
    if not _check_fields(res, plan, "$", TOP_REQUIRED, TOP_FIELDS - TOP_REQUIRED):
        return res
    version = plan.get("schema_version")
    if "schema_version" in plan and version not in SCHEMA_VERSIONS:
        res.error("schema_version", "UNSUPPORTED_VERSION",
                  f"schema_version: expected one of {list(SCHEMA_VERSIONS)}, got {version!r}")
    if "title" in plan and (not isinstance(plan["title"], str) or not plan["title"].strip()):
        res.error("title", "WRONG_TYPE", f"title: expected non-empty string, got {plan['title']!r}")
    if "template" in plan and plan["template"] != template["id"]:
        res.error("template", "TEMPLATE_MISMATCH",
                  f"template: plan says {plan['template']!r}, descriptor is {template['id']!r}")
    if "bpm" in plan:
        bpm = _number(res, "bpm", plan["bpm"])
        if bpm is not None and abs(bpm - template["bpm"]) > GRID_TOLERANCE:
            if not 10 <= bpm <= 522:
                res.error("bpm", "INVALID_VALUE", f"bpm: {bpm!r} is outside 10..522")
            else:
                res.warn("bpm", "TEMPO_CHANGED", f"bpm: the project gets {bpm:g} instead of the template's {template['bpm']:g}; "
                         "loops and other samples that keep their own speed do not follow")
    plan, _, sound_result = resolve_sounds(plan, root)  # 1.4: "sound" ids become donor / sample entries
    res.errors.extend(sound_result.errors)
    res.warnings.extend(sound_result.warnings)
    if "instruments" in plan:
        if version not in INSTRUMENT_VERSIONS:
            res.error("instruments", "INSTRUMENTS_NEED_1_3", 'instruments: needs schema_version "1.3" or later')
        else:
            template = _with_instruments(res, plan["instruments"], template, root)
    scale = _check_key(res, plan["key"]) if "key" in plan else None
    bars = _integer(res, "bars", plan["bars"], 1, 512) if "bars" in plan else None
    parts = _check_parts(res, plan.get("parts"), template, scale, version, root) if "parts" in plan else {}
    if "sections" in plan:
        _check_sections(res, plan["sections"], parts, bars, version)
    if "automation" in plan:
        _check_automation(res, plan["automation"], template, bars, version, parts, plan.get("parts"), root)
    if not res.errors:
        _melody_hints(res, plan, template)
        _clash_hints(res, plan, template)
    return res


MELODY_MIN_KEY = 55          # parts lying lower are basses
MELODY_MAX_PITCHES = 3       # riffs of 19 measured 1990s techno records: 2-3 main pitches


def _melody_hints(res: Result, plan: dict, template: dict) -> None:
    """Warnings (never errors) about parts that only look right on paper: a line of single notes wandering over many
    pitches, and several such lines playing at once. Being in key does not prevent either."""
    lines: dict[str, set[float]] = {}
    for index, part in enumerate(plan["parts"]):
        notes = part["notes"]
        if template["roles"][part["role"]]["kind"] != "pitched" or sorted(n["key"] for n in notes)[len(notes) // 2] < MELODY_MIN_KEY:
            continue
        chords: dict[float, set[int]] = {}
        for note in notes:
            chords.setdefault(round(note["start_beats"], 3), set()).add(note["key"])
        lines[part.get("id") or part["role"]] = set(chords)
        single = sum(len(keys) == 1 for keys in chords.values())
        pitches = {key for keys in chords.values() for key in keys}
        if len(pitches) > MELODY_MAX_PITCHES and len(chords) >= 6 and single > len(chords) / 2:
            res.warn(f"parts[{index}]", "WANDERING_MELODY",
                     f"parts[{index}]: single notes on {len(pitches)} pitches; in techno this sounds like a ringtone. Use one rhythm "
                     f"on 1-{MELODY_MAX_PITCHES} pitches and change only the end of bar 2 or 4 (other genres: keep it only on purpose)")
    playing: dict[int, set[str]] = {}
    for section in plan["sections"]:
        name = _section_part_id(plan, section)
        if name in lines:
            for bar in range(section["bar_start"], section["bar_start"] + section["bars"]):
                playing.setdefault(bar, set()).add(name)
    clash = [bar for bar, names in sorted(playing.items()) if len({frozenset(lines[name]) for name in names}) > 1]
    if clash:
        res.warn("sections", "COMPETING_MELODIES",
                 f"sections: {len(clash)} bars (first: {clash[0]}) hold two or more melodic parts with different rhythms; "
                 "let one lead and give the others its rhythm, long notes or silence")


CLASH_BEATS = 0.5            # shorter meetings are passing notes
CLASH_TOTAL = 2.0


def _clash_hints(res: Result, plan: dict, template: dict) -> None:
    """A warning about notes a semitone (or an octave and a semitone) apart that are held together, within a part or between parts."""
    parts = {part.get("id") or part["role"]: part for part in plan["parts"]}
    bar, notes = beats_per_bar(template), []
    for section in plan["sections"]:
        name = _section_part_id(plan, section)
        part = parts.get(name)
        if part is None or template["roles"][part["role"]]["kind"] != "pitched":
            continue
        for start in range(section["bar_start"] - 1, section["bar_start"] - 1 + section["bars"], part["pattern_bars"]):
            notes += [(start * bar + note["start_beats"], start * bar + note["start_beats"] + note["length_beats"], note["key"], name) for note in part["notes"]]
    notes.sort()
    found: dict[tuple, list[float]] = {}
    held: list[tuple] = []
    for note in notes:
        held = [other for other in held if other[1] > note[0]]
        for other in held:
            beats = min(note[1], other[1]) - note[0]
            if abs(note[2] - other[2]) in (1, 13) and beats >= CLASH_BEATS:
                pair = tuple(sorted((f"{other[3]} {other[2]}", f"{note[3]} {note[2]}")))
                row = found.setdefault(pair, [0.0, note[0] // bar + 1])
                row[0] += beats
        held.append(note)
    total = sum(row[0] for row in found.values())
    if total >= CLASH_TOTAL:
        worst = sorted(found.items(), key=lambda item: -item[1][0])[:4]
        shown = "; ".join(f"{a} with {b}: {beats:g} beats, first in bar {first:g}" for (a, b), (beats, first) in worst)
        res.warn("sections", "SEMITONE_CLASH",
                 f"sections: notes a semitone or an octave and a semitone apart are held together for {total:g} beats ({shown}). It sounds out of tune "
                 "even when every note is in the key: move one voice an octave, or leave one out")


AUTOMATION_ENTRY_REQUIRED = {"target", "initial", "points"}
AUTOMATION_ENTRY_OPTIONAL = {"curve", "part"}


def _insert_volume(root: Path | None, template: dict, insert: int) -> int | None:
    """Raw volume of ``insert`` in the (read-only) template FLP; None when it cannot be read."""
    if root is None:
        return None
    try:
        return Project.parse((Path(root) / template["flp"]).read_bytes()).mixer_volume_raw(insert)
    except (OSError, FlpError):
        return None


def _check_automation(res: Result, entries: object, template: dict, bars: int | None, version: object,
                      parts: dict[str, dict], raw_parts: object, root: Path | None) -> None:
    """Validate the 1.5 ``automation`` list (mixer insert volume only)."""
    if version not in AUTOMATION_VERSIONS:
        res.error("automation", "AUTOMATION_NEEDS_1_5", 'automation: needs schema_version "1.5"')
        return
    if not isinstance(entries, list):
        res.error("automation", "WRONG_TYPE", f"automation: expected list, got {entries!r}")
        return
    inserts = {spec["insert"]: spec.get("insert_name") for spec in template["roles"].values()
               if type(spec.get("insert")) is int and spec["insert"] > 0}
    ppq = template["ppq"]
    ticks_per_bar = ppq * beats_per_bar(template)
    mix_levels = {template["roles"][p["role"]]["insert"]: p["mix_level"] for p in (raw_parts if isinstance(raw_parts, list) else [])
                  if isinstance(p, dict) and "mix_level" in p and p.get("role") in template["roles"]
                  and isinstance(p["mix_level"], (int, float)) and not isinstance(p["mix_level"], bool)}
    seen: set[tuple[int, str]] = set()
    events_total = 0
    if bars is not None and bars * ticks_per_bar > PATTERN_LENGTH_MAX_TICKS and any(
            isinstance(e, dict) and "part" not in e for e in entries):
        res.error("automation", "AUTOMATION_LANE_TOO_LONG",
                  f"automation: the lane pattern would be {round(bars * ticks_per_bar)} ticks long, the writer's "
                  f"limit is {PATTERN_LENGTH_MAX_TICKS} (event 148 stores a u16)")
    for n, entry in enumerate(entries):
        path = f"automation[{n}]"
        if not _check_fields(res, entry, path, AUTOMATION_ENTRY_REQUIRED, AUTOMATION_ENTRY_OPTIONAL):
            continue
        events_total += _check_automation_entry(res, path, entry, inserts, bars, ticks_per_bar, ppq, parts, seen,
                                                root, template, mix_levels)
    if events_total > MAX_AUTOMATION_EVENTS:
        res.error("automation", "TOO_MANY_EVENTS",
                  f"automation: expands to {events_total} events, the limit is {MAX_AUTOMATION_EVENTS}")


def _check_automation_entry(res: Result, path: str, entry: dict, inserts: dict, bars: int | None,
                            ticks_per_bar: float, ppq: int, parts: dict[str, dict], seen: set, root: Path | None,
                            template: dict, mix_levels: dict) -> int:
    """Check one automation entry; returns how many events it expands to (0 when unusable)."""
    target = entry.get("target")
    insert = None
    if "target" in entry and _check_fields(res, target, f"{path}.target", {"mixer_insert", "property"}):
        prop = target.get("property")
        if "property" in target and prop not in AUTOMATION_PROPERTIES:
            res.error(f"{path}.target.property", "UNSUPPORTED_PROPERTY",
                      f"{path}.target.property: {prop!r} is not one of {list(AUTOMATION_PROPERTIES)}")
        elif "mixer_insert" in target:
            insert = _integer(res, f"{path}.target.mixer_insert", target["mixer_insert"], 0, 126)
            if insert is not None and insert not in inserts:
                res.error(f"{path}.target.mixer_insert", "AUTOMATION_UNKNOWN_INSERT",
                          f"{path}.target.mixer_insert: {insert!r} is not a mixer insert of a role in the template "
                          f"(known: {sorted(inserts)})")
                insert = None
            elif insert is not None:
                if (insert, prop) in seen:
                    res.error(f"{path}.target", "AUTOMATION_DUPLICATE", f"{path}.target: insert {insert} {prop} is automated twice")
                seen.add((insert, prop))
    initial = None
    if "initial" in entry:
        initial = _number(res, f"{path}.initial", entry["initial"])
        if initial is not None and not 0.0 <= initial <= 1.0:
            res.error(f"{path}.initial", "OUT_OF_RANGE", f"{path}.initial: {entry['initial']!r} is outside 0..1")
            initial = None
    if initial is not None and insert is not None:
        before = _insert_volume(root, template, insert)
        level = mix_levels.get(insert, 1.0)
        if before is not None and mixer_volume_automation_raw(initial) != round(before * level):
            res.error(f"{path}.initial", "AUTOMATION_INITIAL_MISMATCH",
                      f"{path}.initial: {entry['initial']!r} is raw {mixer_volume_automation_raw(initial)}, but the "
                      f"insert's volume after mix_level is {round(before * level)} (FL stores both alike)")
    curve = entry.get("curve", "step")
    if curve not in ("step", "linear"):
        res.error(f"{path}.curve", "INVALID_VALUE", f'{path}.curve: {curve!r} is not "step" or "linear"')
    if "part" in entry and (not isinstance(entry["part"], str) or entry["part"] not in parts):
        res.error(f"{path}.part", "UNKNOWN_PART", f"{path}.part: {entry['part']!r} is not a part id of this plan")
    limit, code = bars, "OUT_OF_RANGE"   # a lane entry: absolute song bars 1..bars (a point at bars+1 never plays)
    if isinstance(entry.get("part"), str) and entry["part"] in parts:
        pattern_bars = parts[entry["part"]]["pattern_bars"]
        res.warn(f"{path}.part", "AUTOMATION_REPEATS_WITH_PATTERN",
                 f"{path}.part: the events are written into the pattern of part {entry['part']!r} and replay with "
                 f"every clip of it (ticks are pattern-relative, the value jumps back at each repeat); points beyond "
                 f"its pattern_bars ({pattern_bars}) are ignored by FL; omit `part` for song-level automation")
        limit, code = pattern_bars, "AUTOMATION_BEYOND_PATTERN"
    return _check_automation_points(res, path, entry, limit, ticks_per_bar, ppq, curve, code)


def _check_automation_points(res: Result, path: str, entry: dict, bars: int | None, ticks_per_bar: float, ppq: int,
                             curve: object, range_code: str = "OUT_OF_RANGE") -> int:
    points = entry.get("points")
    if "points" not in entry:
        return 0
    if not isinstance(points, list) or not points:
        res.error(f"{path}.points", "WRONG_TYPE", f"{path}.points: expected a non-empty list, got {points!r}")
        return 0
    ok, last, raw_points = True, -1, []
    for k, point in enumerate(points):
        where = f"{path}.points[{k}]"
        if not _check_fields(res, point, where, {"bar", "value"}):
            ok = False
            continue
        bar = _number(res, f"{where}.bar", point.get("bar")) if "bar" in point else None
        value = _number(res, f"{where}.value", point.get("value")) if "value" in point else None
        if bar is not None:
            ticks = (bar - 1) * ticks_per_bar
            if bar < 1 or (bars is not None and bar >= bars + 1):
                res.error(f"{where}.bar", range_code, f"{where}.bar: {point['bar']!r} is outside 1..{bars} bars "
                          f"(a point at the very end of the {'pattern' if range_code != 'OUT_OF_RANGE' else 'song'} "
                          f"never plays)")
                ok = False
            elif abs(ticks - round(ticks)) > 1e-6:
                res.error(f"{where}.bar", "OFF_GRID", f"{where}.bar: {point['bar']!r} does not resolve to a whole tick")
                ok = False
            elif round(ticks) <= last:
                res.error(f"{where}.bar", "NOT_INCREASING", f"{where}.bar: bars must be strictly increasing")
                ok = False
            else:
                last = round(ticks)
        else:
            ok = False
        if value is not None and not 0.0 <= value <= 1.0:
            res.error(f"{where}.value", "OUT_OF_RANGE", f"{where}.value: {point['value']!r} is outside 0..1")
            ok = False
        if bar is None or value is None:
            ok = False
        elif ok:
            raw_points.append((round((bar - 1) * ticks_per_bar), mixer_volume_automation_raw(value)))
    if not ok or curve not in ("step", "linear"):
        return 0
    return len(expand_automation(raw_points, curve, ppq // 4))


def _check_key(res: Result, key: object) -> set[int] | None:
    """Validate the key object; return the scale's pitch classes if usable."""
    if not _check_fields(res, key, "key", KEY_FIELDS):
        return None
    tonic, mode = key.get("tonic"), key.get("mode")
    ok = True
    if not isinstance(tonic, str) or tonic not in TONICS:
        res.error("key.tonic", "INVALID_VALUE", f"key.tonic: {tonic!r} is not one of {sorted(TONICS)}")
        ok = False
    if not isinstance(mode, str) or mode not in MODES:
        res.error("key.mode", "INVALID_VALUE", f"key.mode: {mode!r} is not one of {sorted(MODES)}")
        ok = False
    if not ok:
        return None
    return {(TONICS[tonic] + step) % 12 for step in MODES[mode]}


def _check_parts(res: Result, parts: object, template: dict, scale: set[int] | None,
                 version: object = SCHEMA_VERSION, root: Path | None = None) -> dict[str, dict]:
    """Validate all parts; return part id -> {"index", "pattern_bars", "role"} for usable parts.

    Before 1.2 the part id is the role name and a role may have one part only."""
    if not isinstance(parts, list):
        res.error("parts", "WRONG_TYPE", f"parts: expected list, got {parts!r}")
        return {}
    if not parts:
        res.error("parts", "EMPTY_PARTS", "parts: at least one part is required")
    seen: dict[str, dict] = {}
    role_levels: dict[str, tuple[float, int]] = {}  # role -> (first level, part index), 1.2 conflict check
    mix_levels: dict[int, tuple[float, int]] = {}  # insert -> (first mix_level, part index)
    template_inserts: dict[int, int | None] | None = None
    role_samples: dict[str, tuple[object, int]] = {}  # role -> (first sample, part index), 1.2 conflict check
    role_parts: dict[str, int] = {}
    template_volumes: dict[int, int | None] | None = None
    for index, part in enumerate(parts):
        path = f"parts[{index}]"
        if not _check_fields(res, part, path, PART_REQUIRED, PART_OPTIONAL):
            continue
        role = part.get("role")
        spec = template["roles"].get(role) if isinstance(role, str) else None
        if spec is None:
            res.error(f"{path}.role", "UNKNOWN_ROLE",
                      f"{path}.role: {role!r} is not in {sorted(template['roles'])}")
        elif version not in MULTI_PART_VERSIONS and role in seen:
            res.error(f"{path}.role", "DUPLICATE_ROLE",
                      f"{path}.role: {role!r} already used by parts[{seen[role]['index']}]")
        part_id = _part_id(res, path, part, role if spec is not None else None, version, seen)
        pattern_bars = (_integer(res, f"{path}.pattern_bars", part["pattern_bars"], 1, 16)
                        if "pattern_bars" in part else None)
        if "velocity_scale" in part:
            _check_velocity_scale(res, f"{path}.velocity_scale", part["velocity_scale"])
        if "level" in part:
            if version not in LEVEL_VERSIONS:
                res.error(f"{path}.level", "LEVEL_NEEDS_1_1", f"{path}.level: needs schema_version \"1.1\" or later")
            else:
                if template_volumes is None and root is not None:
                    template_volumes = _template_volumes(res, template, root)
                _check_level(res, f"{path}.level", part["level"], spec, template_volumes)
                _check_role_level(res, path, part["level"], role if spec is not None else None, index, role_levels)
        if "mix_level" in part:
            if version not in LEVEL_VERSIONS:
                res.error(f"{path}.mix_level", "LEVEL_NEEDS_1_1",
                          f"{path}.mix_level: needs schema_version \"1.1\" or later")
            else:
                if template_inserts is None and root is not None:
                    template_inserts = _template_insert_volumes(res, template, root)
                _check_mix_level(res, path, part["mix_level"], role if spec is not None else None, spec,
                                 template_inserts, mix_levels)
        if "sample" in part:
            _check_sample(res, path, part["sample"], role if spec is not None else None, spec, version, root,
                          index, role_samples)
        if "notes" in part:
            _check_notes(res, path, part["notes"], spec, pattern_bars, template, scale)
        if spec is not None and part_id is not None and part_id not in seen:
            seen[part_id] = {"index": index, "pattern_bars": pattern_bars, "role": role}
        if spec is not None:
            role_parts[role] = role_parts.get(role, 0) + 1
    if version in MULTI_PART_VERSIONS:
        _check_pattern_budget(res, len(parts), role_parts, template, root)
    return seen


def _part_id(res: Result, path: str, part: dict, role: str | None, version: object,
             seen: dict[str, dict]) -> str | None:
    """Id of a part: its explicit 1.2 "id", else the role name. Reports bad or duplicate ids."""
    if "id" in part:
        if version not in MULTI_PART_VERSIONS:
            res.error(f"{path}.id", "ID_NEEDS_1_2", f"{path}.id: needs schema_version \"1.2\" or later")
            return role
        value = part["id"]
        if not isinstance(value, str) or not PART_ID.fullmatch(value):
            res.error(f"{path}.id", "INVALID_PART_ID",
                      f"{path}.id: {value!r} must match [a-z0-9][a-z0-9-]{{0,31}}")
            return None
        part_id = value
    else:
        part_id = role
    if version in MULTI_PART_VERSIONS and part_id is not None and part_id in seen:
        res.error(f"{path}.id" if "id" in part else f"{path}.role", "DUPLICATE_PART_ID",
                  f"{path}: part id {part_id!r} already used by parts[{seen[part_id]['index']}]")
        return None
    return part_id


def _check_sample(res: Result, path: str, value: object, role: str | None, spec: dict | None,
                  version: object, root: Path | None, index: int,
                  role_samples: dict[str, tuple[object, int]]) -> None:
    """A part's ``sample`` replaces the sample of the role's sampler channel.

    Drum roles only, 1.1 or later, one value per role. With ``root`` the file is also checked: it must
    exist inside the workspace or the FL factory-data root and be a readable PCM/float WAV.
    """
    where = f"{path}.sample"
    if version not in LEVEL_VERSIONS:
        res.error(where, "SAMPLE_NEEDS_1_1", f"{where}: needs schema_version \"1.1\" or later")
        return
    if spec is not None and spec.get("kind") != "drum":
        res.error(where, "SAMPLE_NEEDS_DRUM", f"{where}: only drum roles (sampler channels) can swap a sample; "
                  f"{role!r} is {spec.get('kind')!r}")
    if role is not None:
        first = role_samples.setdefault(role, (value, index))
        if first[0] != value:
            res.error(where, "SAMPLE_CONFLICT",
                      f"{where}: {value!r} differs from parts[{first[1]}].sample {first[0]!r}; "
                      f"sample is per role {role!r}, so give it once or the same on every part")
    if not isinstance(value, str) or not value.strip():
        res.error(where, "WRONG_TYPE", f"{where}: expected a non-empty path string, got {value!r}")
        return
    if root is None:
        return
    try:
        wav_info(resolve_sample(value, root)[0])
    except SampleError as exc:
        res.error(where, exc.code, f"{where}: {exc.message}")


def _check_role_level(res: Result, path: str, value: object, role: str | None, index: int,
                      role_levels: dict[str, tuple[float, int]]) -> None:
    """In 1.2 the level is per role: every part of a role that carries one must carry the same."""
    if role is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return
    first = role_levels.setdefault(role, (value, index))
    if abs(first[0] - value) > GRID_TOLERANCE:
        res.error(f"{path}.level", "LEVEL_CONFLICT",
                  f"{path}.level: {value!r} differs from parts[{first[1]}].level {first[0]!r}; "
                  f"level is per role {role!r}, so give it once or the same on every part")


def _check_mix_level(res: Result, path: str, value: object, role: str | None, spec: dict | None,
                     volumes: dict[int, int | None] | None, seen: dict[int, tuple[float, int]]) -> None:
    """A mix_level multiplies the volume of the mixer insert the role's channel routes to.

    The insert comes from the template descriptor. Roles that share an insert must ask for the
    same value; the result may not exceed MIXER_VOLUME_MAX_RAW (the largest proven raw value).
    """
    where = f"{path}.mix_level"
    number = _number(res, where, value)
    if number is None or spec is None:
        return
    insert = spec.get("insert")
    if type(insert) is not int or insert <= 0:
        res.error(where, "MIX_LEVEL_NO_INSERT", f"{where}: role {role!r} has no mixer insert in the template descriptor")
        return
    if not MIXER_LEVEL_MIN <= number <= MIXER_LEVEL_MAX:
        res.error(where, "OUT_OF_RANGE", f"{where}: {value!r} is outside {MIXER_LEVEL_MIN}..{MIXER_LEVEL_MAX}")
        return
    first = seen.setdefault(insert, (number, int(path[path.index("[") + 1:-1])))
    if abs(first[0] - number) > GRID_TOLERANCE:
        res.error(where, "MIX_LEVEL_CONFLICT",
                  f"{where}: {value!r} differs from parts[{first[1]}].mix_level {first[0]!r}; "
                  f"both route to mixer insert {insert}, so they must agree")
    before = volumes.get(insert) if volumes else None
    if before is not None and round(before * number) > MIXER_VOLUME_MAX_RAW:
        res.error(where, "MIX_LEVEL_EXCEEDS_MAX",
                  f"{where}: {value!r} x insert {insert} volume {before} = {round(before * number)} exceeds the "
                  f"proven maximum {MIXER_VOLUME_MAX_RAW} (largest allowed mix_level {MIXER_VOLUME_MAX_RAW / before:.4f})")


def _template_insert_volumes(res: Result, template: dict, root: Path) -> dict[int, int | None]:
    """Raw volume of each role's mixer insert in the (read-only) template FLP; checks the names."""
    try:
        project = Project.parse((Path(root) / template["flp"]).read_bytes())
        out: dict[int, int | None] = {}
        for role, spec in template["roles"].items():
            insert = spec.get("insert")
            if type(insert) is not int or insert <= 0:
                continue
            name = project.mixer_insert_name(insert)
            if name != spec.get("insert_name"):
                res.error("template", "MIX_TEMPLATE_MISMATCH",
                          f"template: role {role!r} insert {insert} is named {name!r}, descriptor says "
                          f"{spec.get('insert_name')!r}")
                continue
            out[insert] = project.mixer_volume_raw(insert)
        return out
    except (OSError, FlpError) as exc:
        res.error("template", "MIX_TEMPLATE_UNREADABLE", f"template: cannot read insert volumes ({exc})")
        return {}


def _check_pattern_budget(res: Result, total: int, role_parts: dict[str, int], template: dict,
                          root: Path | None) -> None:
    """The builder allows at most 999 new patterns and pattern numbers up to 999."""
    if total > MAX_NEW_PATTERNS:
        res.error("parts", "TOO_MANY_PATTERNS", f"parts: {total} parts exceed the builder limit of {MAX_NEW_PATTERNS}")
        return
    extra = sum(count - 1 for count in role_parts.values())
    if extra == 0 or root is None:
        return
    try:
        highest = Project.parse((Path(root) / template["flp"]).read_bytes()).top_pattern()
    except (OSError, FlpError):
        return  # an unreadable template is reported by the level check; the build refuses it anyway
    if highest + extra > MAX_NEW_PATTERNS:
        res.error("parts", "TOO_MANY_PATTERNS",
                  f"parts: {extra} extra patterns after the template's pattern {highest} pass {MAX_NEW_PATTERNS}")


def _template_volumes(res: Result, template: dict, root: Path) -> dict[int, int | None]:
    """Raw channel volume of each role's channel in the (read-only) template FLP."""
    try:
        project = Project.parse((Path(root) / template["flp"]).read_bytes())
        return {spec["channel"]: project.channel_volume_raw(spec["channel"])
                for spec in template["roles"].values()}
    except (OSError, FlpError) as exc:
        res.error("template", "LEVEL_TEMPLATE_UNREADABLE", f"template: cannot read channel volumes ({exc})")
        return {}


def _check_level(res: Result, path: str, value: object, spec: dict | None,
                 volumes: dict[int, int | None] | None) -> None:
    """A level multiplies the template's channel volume; range 0.1..4.0 and the raw maximum."""
    number = _number(res, path, value)
    if number is None:
        return
    if not CHANNEL_LEVEL_MIN <= number <= CHANNEL_LEVEL_MAX:
        res.error(path, "OUT_OF_RANGE", f"{path}: {value!r} is outside {CHANNEL_LEVEL_MIN}..{CHANNEL_LEVEL_MAX}")
        return
    before = volumes.get(spec["channel"]) if volumes and spec is not None else None
    if before is not None and round(before * number) > CHANNEL_VOLUME_MAX_RAW:
        res.error(path, "LEVEL_EXCEEDS_MAX",
                  f"{path}: {value!r} x template volume {before} = {round(before * number)} exceeds the "
                  f"maximum {CHANNEL_VOLUME_MAX_RAW} (largest allowed level {CHANNEL_VOLUME_MAX_RAW / before:.4f})")


def _check_velocity_scale(res: Result, path: str, value: object) -> None:
    number = _number(res, path, value)
    if number is not None and not 0 < number <= 2:
        res.error(path, "OUT_OF_RANGE", f"{path}: {value!r} is outside (0, 2]")


def _check_notes(res: Result, path: str, notes: object, spec: dict | None, pattern_bars: int | None,
                 template: dict, scale: set[int] | None) -> None:
    """Validate one part's notes: fields, ranges, grid, keys, overlaps, warnings."""
    notes_path = f"{path}.notes"
    if not isinstance(notes, list):
        res.error(notes_path, "WRONG_TYPE", f"{notes_path}: expected list, got {notes!r}")
        return
    if not notes:
        res.error(notes_path, "EMPTY_NOTES", f"{notes_path}: a part needs at least one note")
        return
    if len(notes) > MAX_NOTES_PER_PART:
        res.error(notes_path, "TOO_MANY_NOTES",
                  f"{notes_path}: {len(notes)} notes exceed the limit of {MAX_NOTES_PER_PART}")
        return
    bar_beats = beats_per_bar(template)
    pattern_beats = pattern_bars * bar_beats if pattern_bars is not None else None
    usable: list[tuple[float, float, int, int]] = []  # start, length, key, note index
    out_of_scale: list[str] = []
    for i, note in enumerate(notes):
        note_path = f"{notes_path}[{i}]"
        if not _check_fields(res, note, note_path, NOTE_FIELDS):
            continue
        start = _check_start(res, note_path, note, template["ppq"], pattern_beats)
        length = _check_length(res, note_path, note, template["ppq"])
        if start is not None and length is not None and pattern_beats is not None \
                and start + length > pattern_beats + GRID_TOLERANCE:
            res.error(f"{note_path}.length_beats", "NOTE_PAST_PATTERN_END",
                      f"{note_path}: note ends at beat {start + length!r}, pattern ends at {pattern_beats!r}")
        key = _integer(res, f"{note_path}.key", note["key"], 0, 127) if "key" in note else None
        if "velocity" in note:
            _integer(res, f"{note_path}.velocity", note["velocity"], 1, 127)
        if key is not None and spec is not None:
            _check_role_key(res, f"{note_path}.key", key, spec)
            if spec["kind"] == "pitched" and scale is not None and key % 12 not in scale:
                out_of_scale.append(note_path)
        if start is not None and length is not None and key is not None:
            usable.append((start, length, key, i))
    _check_overlaps(res, notes_path, usable)
    if out_of_scale:
        shown = ", ".join(out_of_scale[:3])
        res.warn(path, "OUT_OF_SCALE", f"{path}: {len(out_of_scale)} notes outside the scale, first: {shown}")
    if pattern_bars is not None and usable and not any(
            start >= (pattern_bars - 1) * bar_beats for start, _, _, _ in usable):
        res.warn(path, "SHORT_PATTERN",
                 f"{path}: no note starts in bar {pattern_bars} of the pattern; the clip may be shorter than intended")


def _check_start(res: Result, note_path: str, note: dict, ppq: int, pattern_beats: float | None) -> float | None:
    if "start_beats" not in note:
        return None
    path = f"{note_path}.start_beats"
    start = _number(res, path, note["start_beats"])
    if start is None:
        return None
    if start < 0 or (pattern_beats is not None and start >= pattern_beats):
        res.error(path, "START_OUT_OF_PATTERN",
                  f"{path}: {start!r} is outside 0 <= start < {pattern_beats!r} beats")
        return None
    if not _on_grid(start, ppq):
        res.error(path, "OFF_GRID", f"{path}: {start!r} is not a whole number of ticks at PPQ {ppq}")
        return None
    return start


def _check_length(res: Result, note_path: str, note: dict, ppq: int) -> float | None:
    if "length_beats" not in note:
        return None
    path = f"{note_path}.length_beats"
    length = _number(res, path, note["length_beats"])
    if length is None:
        return None
    if length <= 0:
        res.error(path, "OUT_OF_RANGE", f"{path}: {length!r} must be greater than 0")
        return None
    if not _on_grid(length, ppq):
        res.error(path, "OFF_GRID", f"{path}: {length!r} is not a whole number of ticks at PPQ {ppq}")
        return None
    return length


def _check_role_key(res: Result, path: str, key: int, spec: dict) -> None:
    if spec["kind"] == "drum":
        if key != spec["key"]:
            res.error(path, "DRUM_KEY_MISMATCH", f"{path}: drum role needs key {spec['key']}, got {key}")
    elif not spec["key_min"] <= key <= spec["key_max"]:
        res.error(path, "KEY_OUT_OF_RANGE",
                  f"{path}: key {key} is outside {spec['key_min']}..{spec['key_max']} for this role")


def _check_overlaps(res: Result, notes_path: str, usable: list[tuple[float, float, int, int]]) -> None:
    """Report notes that start before an earlier note of the same key has ended."""
    by_key: dict[int, list[tuple[float, float, int]]] = {}
    for start, length, key, index in usable:
        by_key.setdefault(key, []).append((start, start + length, index))
    for key, items in by_key.items():
        items.sort()
        latest_end, latest_index = items[0][1], items[0][2]
        for start, end, index in items[1:]:
            if start < latest_end - GRID_TOLERANCE:
                res.error(f"{notes_path}[{index}]", "NOTE_OVERLAP",
                          f"{notes_path}[{index}]: key {key} at beat {start!r} overlaps "
                          f"{notes_path}[{latest_index}], which lasts until beat {latest_end!r}")
            if end > latest_end:
                latest_end, latest_index = end, index


def _check_sections(res: Result, sections: object, parts: dict[str, dict], bars: int | None,
                    version: object = SCHEMA_VERSION) -> None:
    """Validate sections and report EMPTY_BAR warnings (and UNUSED_PART in 1.2)."""
    if not isinstance(sections, list):
        res.error("sections", "WRONG_TYPE", f"sections: expected list, got {sections!r}")
        return
    spans: dict[str, list[tuple[int, int, int]]] = {}  # ROLE -> (first bar, last bar, section index)
    used: set[str] = set()
    for index, section in enumerate(sections):
        found = _check_section(res, f"sections[{index}]", section, parts, bars, version)
        if found is not None:
            part_id, first, last = found
            used.add(part_id)
            spans.setdefault(parts[part_id]["role"], []).append((first, last, index))
    for role, items in spans.items():
        items.sort()
        previous = items[0]
        for current in items[1:]:
            if current[0] <= previous[1]:
                res.error(f"sections[{current[2]}]", "SECTION_OVERLAP",
                          f"sections[{current[2]}]: bars {current[0]}..{current[1]} of {role!r} overlap "
                          f"sections[{previous[2]}] (bars {previous[0]}..{previous[1]})")
            if current[1] > previous[1]:
                previous = current
    for part_id, info in parts.items():
        if part_id in used:
            continue
        if version in MULTI_PART_VERSIONS:
            res.warn(f"parts[{info['index']}]", "UNUSED_PART",
                     f"parts[{info['index']}]: part {part_id!r} has no section and will not play")
        else:
            res.error(f"parts[{info['index']}]", "PART_NO_SECTION",
                      f"parts[{info['index']}]: role {part_id!r} has no section")
    if bars is not None:
        covered = {bar for items in spans.values() for first, last, _ in items for bar in range(first, last + 1)}
        for bar in range(1, bars + 1):
            if bar not in covered:
                res.warn(f"bars[{bar}]", "EMPTY_BAR", f"bar {bar} has no section of any role")


def _section_part(res: Result, path: str, section: dict, parts: dict[str, dict], version: object) -> str | None:
    """Resolve a section to a part id (1.2: via "part" or an unambiguous "role"); report problems."""
    if version not in MULTI_PART_VERSIONS:
        if "part" in section:
            res.error(f"{path}.part", "PART_NEEDS_1_2", f"{path}.part: needs schema_version \"1.2\" or later")
        role = section.get("role")
        if isinstance(role, str) and role in parts:
            return role
        if "role" in section:
            res.error(f"{path}.role", "SECTION_NO_PART", f"{path}.role: {role!r} has no part")
        return None
    if ("part" in section) == ("role" in section):
        res.error(path, "SECTION_PART_OR_ROLE", f"{path}: give exactly one of \"part\" and \"role\"")
        return None
    if "part" in section:
        part_id = section["part"]
        if isinstance(part_id, str) and part_id in parts:
            return part_id
        res.error(f"{path}.part", "SECTION_NO_PART", f"{path}.part: {part_id!r} is not a part id")
        return None
    role = section["role"]
    candidates = [pid for pid, info in parts.items() if info["role"] == role] if isinstance(role, str) else []
    if not candidates:
        res.error(f"{path}.role", "SECTION_NO_PART", f"{path}.role: {role!r} has no part")
    elif len(candidates) > 1:
        res.error(f"{path}.role", "SECTION_ROLE_AMBIGUOUS",
                  f"{path}.role: {role!r} has several parts {candidates}; name one with \"part\"")
    else:
        return candidates[0]
    return None


def _check_section(res: Result, path: str, section: object, parts: dict[str, dict], bars: int | None,
                   version: object = SCHEMA_VERSION) -> tuple[str, int, int] | None:
    """Validate one section; return (part id, first bar, last bar) when fully usable."""
    required = {"bar_start", "bars"} | ({"role"} if version not in MULTI_PART_VERSIONS else set())
    if not _check_fields(res, section, path, required, {"role", "part"}):
        return None
    part_id = _section_part(res, path, section, parts, version)
    start = _integer(res, f"{path}.bar_start", section["bar_start"], 1) if "bar_start" in section else None
    length = _integer(res, f"{path}.bars", section["bars"], 1) if "bars" in section else None
    if part_id is None or start is None or length is None:
        return None
    pattern_bars = parts[part_id]["pattern_bars"]
    if pattern_bars is not None and length % pattern_bars:
        res.error(f"{path}.bars", "SECTION_NOT_MULTIPLE",
                  f"{path}.bars: {length} is not a multiple of pattern_bars {pattern_bars} of {part_id!r}")
        return None
    last = start + length - 1
    if bars is not None and last > bars:
        res.error(f"{path}.bars", "SECTION_PAST_END", f"{path}: ends at bar {last}, the song has {bars} bars")
        return None
    return part_id, start, last


# ------------------------------------------------------------------- sound bank (1.4)

def resolve_sounds(plan: object, root: Path | None) -> tuple[object, list[dict], Result]:
    """Replace ``"sound": "<bank id>"`` on parts and instruments by the existing 1.3 structures.

    Returns ``(plan, sounds, result)``: a resolved copy (the input is not changed; ``plan`` itself when it has
    no ``sound``), the list of resolved sounds for the run record, and a ``Result`` with SOUND_* errors and the
    SOUND_NOT_KEPT warning. A part's ``sound`` must be a sample sound (it becomes the part's ``sample``); an
    instrument's ``sound`` must be a donor sound (it becomes ``kind``, ``donor`` and, unless given, the key range).
    An entry that cannot be resolved is dropped from the copy (its error is in the result).
    """
    res = Result()
    if not isinstance(plan, dict):
        return plan, [], res
    parts = plan.get("parts") if isinstance(plan.get("parts"), list) else []
    instruments = plan.get("instruments") if isinstance(plan.get("instruments"), list) else []
    found = [(f"parts[{i}]", "part", i) for i, item in enumerate(parts) if isinstance(item, dict) and "sound" in item]
    found += [(f"instruments[{i}]", "instrument", i) for i, item in enumerate(instruments)
              if isinstance(item, dict) and "sound" in item]
    if not found:
        return plan, [], res
    out = dict(plan)
    out["parts"] = list(parts)
    if instruments:
        out["instruments"] = list(instruments)
    bank = None
    sounds: list[dict] = []
    for path, kind, index in found:
        container = parts[index] if kind == "part" else instruments[index]
        clean = {key: value for key, value in container.items() if key != "sound"}
        keep = False
        sound_id = container["sound"]
        where = f"{path}.sound"
        if plan.get("schema_version") not in SOUND_VERSIONS:
            res.error(where, "SOUND_NEEDS_1_4", f'{where}: needs schema_version "1.4" or later')
        elif root is None:
            res.error(where, "SOUND_NEEDS_WORKSPACE", f"{where}: resolving a sound needs the workspace root")
        elif not isinstance(sound_id, str) or not sound_id:
            res.error(where, "WRONG_TYPE", f"{where}: expected a sound-bank id, got {sound_id!r}")
        else:
            if bank is None:
                bank = _load_bank_entries(Path(root))
            entry = bank.get(sound_id) if isinstance(bank, dict) else None
            if not isinstance(bank, dict):
                res.error(where, "SOUND_BANK_UNREADABLE", f"{where}: cannot read {SOUND_BANK_FILE.as_posix()} ({bank})")
            elif entry is None:
                res.error(where, "SOUND_UNKNOWN", f"{where}: {sound_id!r} is not in {SOUND_BANK_FILE.as_posix()}")
            else:
                keep = _apply_sound(res, where, kind, entry, clean)
                if keep:
                    status = (entry.get("verdict") or {}).get("status", "untested")
                    if status != "keep":
                        res.warn(where, "SOUND_NOT_KEPT", f"{where}: {sound_id!r} has the owner verdict {status!r}, "
                                 "not 'keep'; only the owner's listening decides")
                    sounds.append({"id": sound_id, "name": entry.get("name"), "kind": entry.get("kind"),
                                   "used_as": kind, "source": entry.get("source"), "verdict": status})
        if kind == "part":
            out["parts"][index] = clean
        else:
            out["instruments"][index] = clean if keep else None  # None: dropped below
    if instruments:
        out["instruments"] = [item for item in out["instruments"] if item is not None]
        if not out["instruments"]:
            del out["instruments"]
    return out, sounds, res


def _load_bank_entries(root: Path) -> dict | str:
    """Bank entries by id, or the reason the bank cannot be read."""
    from ..bank import store
    try:
        return {entry["id"]: entry for entry in store.load(root / SOUND_BANK_FILE)["sounds"]}
    except (OSError, ValueError, KeyError) as exc:
        return f"{type(exc).__name__}: {exc}"


def _apply_sound(res: Result, where: str, kind: str, entry: dict, target: dict) -> bool:
    """Write the entry's source into a part or an instrument dict (a copy). False when it does not fit."""
    source = entry.get("source") or {}
    if kind == "part":
        if source.get("type") != "sample":
            res.error(where, "SOUND_NOT_SAMPLE", f"{where}: {entry.get('id')!r} is a donor sound; put it in "
                      "'instruments' and let the part use that instrument's role")
            return False
        if "sample" in target:
            res.error(where, "SOUND_AND_SAMPLE", f"{where}: give either 'sound' or 'sample', not both")
            return False
        target["sample"] = source["path"]
        return True
    if source.get("type") != "donor":
        res.error(where, "SOUND_NOT_DONOR", f"{where}: {entry.get('id')!r} is a sample; an instrument needs a donor "
                  "sound (a sample goes on a drum part as 'sound')")
        return False
    if {"kind", "donor"} & set(target):
        res.error(where, "SOUND_AND_DONOR", f"{where}: 'sound' replaces kind and donor; do not give them as well")
        return False
    target["kind"] = entry["kind"]
    target["donor"] = {key: source[key] for key in ("flp", "sha256", "channel", "channel_name")}
    if entry["kind"] == "drum":
        target.setdefault("key", SOUND_DEFAULT_DRUM_KEY)
    else:
        for key, value in SOUND_DEFAULT_KEYS.items():
            target.setdefault(key, value)
    return True


# ----------------------------------------------------------------- instruments (1.3)

def effective_template(plan: dict, template: dict, root: Path | None) -> dict:
    """The descriptor with the plan's ``instruments`` added as roles (a copy), or ``template`` itself.

    Each instrument becomes a role whose channel is the next free channel index of the template FLP
    (in plan order), whose name is the new channel's name, with no pattern slot. Raises ValueError
    when an instrument is invalid; call it after ``validate``.
    """
    plan = resolve_sounds(plan, root)[0]
    if not isinstance(plan, dict) or not plan.get("instruments"):
        return template
    res = Result()
    merged = _with_instruments(res, plan["instruments"], template, root)
    if res.errors:
        raise ValueError(f"instruments are invalid: {res.errors[0]['message']}")
    return merged


def _donor_channels(plan: dict, template: dict) -> list[dict]:
    """arrangement_build ``donor_channels`` for the instruments of a validated plan (ids = roles)."""
    out = []
    for item in plan["instruments"]:
        spec = template["roles"][item["role"]]
        donor = item["donor"]
        out.append({"id": item["role"], "donor_flp": donor["flp"], "donor_sha256": donor["sha256"],
                    "donor_channel": donor["channel"], "expected_donor_channel_name": donor["channel_name"],
                    "name": spec["channel_name"], "mixer_insert": spec["insert"]})
    return out


def _with_instruments(res: Result, instruments: object, template: dict, root: Path | None) -> dict:
    """Validate the ``instruments`` list and return a descriptor copy that also holds them as roles.

    Reports INSTRUMENT_* / DONOR_* errors; an instrument with a problem is left out (its role is then
    UNKNOWN_ROLE where a part uses it). With ``root`` the template FLP and each donor FLP are read
    (read-only): sha256, donor channel identity and type, insert and playlist track are checked.
    """
    if template.get("instruments_applied"):  # already merged by effective_template: roles are in place
        return template
    if not isinstance(instruments, list):
        res.error("instruments", "WRONG_TYPE", f"instruments: expected list, got {instruments!r}")
        return template
    if len(instruments) > MAX_INSTRUMENTS:
        res.error("instruments", "TOO_MANY_INSTRUMENTS", f"instruments: more than {MAX_INSTRUMENTS}")
        return template
    roles = dict(template["roles"])
    base = None  # parsed template FLP: next channel index, inserts, playlist tracks
    if root is not None:
        try:
            base = Project.parse((Path(root) / template["flp"]).read_bytes())
        except (OSError, FlpError) as exc:
            res.error("instruments", "INSTRUMENT_TEMPLATE_UNREADABLE", f"instruments: cannot read the template FLP ({exc})")
            return template
    names = {c.get("name", "").casefold() for c in base.channel_info().values()} if base else set()
    next_channel = len(base.channel_info()) if base else -1
    next_track = max((spec.get("track", 0) for spec in roles.values()), default=0) + 1
    donors: dict[str, tuple[Project, str] | None] = {}
    taken: set[str] = set()
    for index, item in enumerate(instruments):
        path = f"instruments[{index}]"
        if not _check_fields(res, item, path, INSTRUMENT_REQUIRED, INSTRUMENT_OPTIONAL):
            continue
        before = len(res.errors)
        role = item.get("role")
        if not isinstance(role, str) or not ROLE_NAME.fullmatch(role):
            res.error(f"{path}.role", "INVALID_ROLE", f"{path}.role: {role!r} must match [a-z0-9][a-z0-9-]{{0,31}}")
        elif role in roles or role in taken:
            res.error(f"{path}.role", "INSTRUMENT_ROLE_CLASH",
                      f"{path}.role: {role!r} is already a role of the template or of another instrument")
        kind = item.get("kind")
        if kind not in ("drum", "pitched"):
            res.error(f"{path}.kind", "INVALID_VALUE", f"{path}.kind: {kind!r} is not 'drum' or 'pitched'")
        keys = _instrument_keys(res, path, item, kind)
        name = item.get("name", f"{role.capitalize()} (donor)" if isinstance(role, str) else None)
        if not isinstance(name, str) or not name or len(name) > 64 or name != name.strip() or "\x00" in name:
            res.error(f"{path}.name", "INVALID_VALUE", f"{path}.name: needs 1..64 characters without surrounding spaces")
        elif name.casefold() in names:
            res.error(f"{path}.name", "INSTRUMENT_NAME_CLASH",
                      f"{path}.name: {name!r} is already the name of a channel; the builder binds channels by name")
        insert = item.get("insert", 0)
        if isinstance(insert, bool) or not isinstance(insert, int) or not 0 <= insert <= 125:
            res.error(f"{path}.insert", "INVALID_VALUE", f"{path}.insert: expected an integer within 0..125")
            insert = 0
        donor = item.get("donor")
        donor_type = _check_donor(res, f"{path}.donor", donor, root, donors)
        if donor_type is not None and kind == "drum" and donor_type != 0:
            res.error(f"{path}.kind", "INSTRUMENT_KIND_MISMATCH",
                      f"{path}.kind: a drum instrument needs a sampler donor channel; this donor is a plugin")
        insert_name = None
        if base is not None and len(res.errors) == before:
            insert_name = base.mixer_insert_name(insert)
            if insert_name is None:
                res.error(f"{path}.insert", "INSTRUMENT_INSERT_MISSING", f"{path}.insert: the template has no insert {insert}")
            tracks = base.playlist_tracks()
            if next_track not in tracks or not tracks[next_track]["enabled"]:
                res.error(path, "INSTRUMENT_NO_TRACK",
                          f"{path}: the template has no enabled playlist track {next_track} for this instrument")
        if len(res.errors) > before or kind not in ("drum", "pitched") or keys is None:
            continue
        taken.add(role)
        names.add(name.casefold())
        roles[role] = {"channel": next_channel, "channel_name": name, "pattern_slot": None, "track": next_track,
                       "kind": kind, **keys, "insert": insert, "insert_name": insert_name, "instrument": True}
        next_channel = next_channel + 1 if next_channel >= 0 else -1
        next_track += 1
    return {**template, "roles": roles, "instruments_applied": True}


def _instrument_keys(res: Result, path: str, item: dict, kind: object) -> dict | None:
    """Key fields of an instrument: a drum needs ``key``, a pitched one ``key_min`` and ``key_max``."""
    if kind == "drum":
        if "key" not in item or {"key_min", "key_max"} & set(item):
            res.error(path, "INSTRUMENT_KEY", f"{path}: a drum instrument needs 'key' (and no key_min/key_max)")
            return None
        key = _integer(res, f"{path}.key", item["key"], 0, 127)
        return None if key is None else {"key": key}
    if kind == "pitched":
        if "key" in item or not {"key_min", "key_max"} <= set(item):
            res.error(path, "INSTRUMENT_KEY", f"{path}: a pitched instrument needs 'key_min' and 'key_max' (and no key)")
            return None
        low = _integer(res, f"{path}.key_min", item["key_min"], 0, 127)
        high = _integer(res, f"{path}.key_max", item["key_max"], 0, 127)
        if low is None or high is None:
            return None
        if low > high:
            res.error(path, "INSTRUMENT_KEY", f"{path}: key_min {low} is above key_max {high}")
            return None
        return {"key_min": low, "key_max": high}
    return None


def _check_donor(res: Result, path: str, donor: object, root: Path | None, cache: dict) -> int | None:
    """Check an instrument's donor reference; return the donor channel's type code when it could be read."""
    if not _check_fields(res, donor, path, DONOR_REQUIRED):
        return None
    text, sha, channel, name = (donor.get(k) for k in ("flp", "sha256", "channel", "channel_name"))
    if not isinstance(text, str) or not text or not isinstance(name, str) or not name:
        res.error(path, "WRONG_TYPE", f"{path}: flp and channel_name must be non-empty text")
        return None
    if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
        res.error(f"{path}.sha256", "INVALID_VALUE", f"{path}.sha256: expected 64 lowercase hex characters")
    if _integer(res, f"{path}.channel", channel, 0, 499) is None or root is None:
        return None
    root = Path(root).resolve()
    given = Path(text)
    file = (given if given.is_absolute() else root / given).resolve()
    if not file.is_relative_to(root):
        res.error(f"{path}.flp", "DONOR_OUTSIDE_WORKSPACE", f"{path}.flp: the donor FLP must lie inside the workspace")
        return None
    if file.suffix.lower() != ".flp" or not file.is_file():
        res.error(f"{path}.flp", "DONOR_UNKNOWN", f"{path}.flp: no such donor FLP {text!r}")
        return None
    key = str(file)
    if key not in cache:
        try:
            data = file.read_bytes()
            cache[key] = (Project.parse(data), hashlib.sha256(data).hexdigest())
        except (OSError, FlpError) as exc:
            cache[key] = None
            res.error(f"{path}.flp", "DONOR_UNREADABLE", f"{path}.flp: cannot read the donor FLP ({exc})")
    if cache[key] is None:
        return None
    project, actual = cache[key]
    if actual != sha:
        res.error(f"{path}.sha256", "DONOR_SHA_MISMATCH", f"{path}.sha256: the donor FLP is {actual}")
        return None
    info = project.channel_info().get(channel)
    if info is None or info.get("name") != name:
        res.error(f"{path}.channel_name", "DONOR_CHANNEL_MISMATCH",
                  f"{path}: donor channel {channel} is "
                  f"{('named ' + repr(info.get('name'))) if info else 'missing'}, not {name!r}")
        return None
    if info.get("type") not in (0, 2):
        res.error(f"{path}.channel", "DONOR_NOT_GENERATOR",
                  f"{path}.channel: donor channel {channel} is not a sampler or plugin generator")
        return None
    return info["type"]


# ------------------------------------------------------------------ conversion

def _part_ids(plan: dict) -> dict[str, dict]:
    """Part id -> part for a validated plan (id defaults to the role)."""
    return {part.get("id", part["role"]): part for part in plan["parts"]}


def _section_part_id(plan: dict, section: dict) -> str:
    """The part id a section of a validated plan plays (1.2 "role" means the role's only part)."""
    if "part" in section:
        return section["part"]
    return next(pid for pid, part in _part_ids(plan).items() if part["role"] == section["role"])


def section_bars(plan: dict, role: str) -> set[int]:
    """Bars (1-based) in which any part of a role has a section, for a validated plan."""
    parts = _part_ids(plan)
    bars: set[int] = set()
    for section in plan["sections"]:
        if parts[_section_part_id(plan, section)]["role"] == role:
            bars.update(range(section["bar_start"], section["bar_start"] + section["bars"]))
    return bars


def scaled_velocity(velocity: int, scale: float) -> int:
    """Apply a part's velocity scale and clamp to 1..127 (rounded and limited)."""
    return max(1, min(127, round(velocity * scale)))


def to_arrangement_plan(plan: dict, template: dict, output_flp: Path, root: Path,
                        only_roles: list[str] | None = None) -> dict:
    """Convert a valid MusicPlan to an arrangement_build 1.3 plan.

    Raises ValueError if the plan is invalid or ``only_roles`` names an unknown role.
    ``only_roles`` keeps just those roles (all their parts); the others get no pattern or clips.
    The first part of a role (plan order) replaces the template's pattern slot; later parts of the
    same role become extra new patterns, numbered after the template's patterns.
    """
    result = validate(plan, template, root)
    if not result.ok:
        raise ValueError(f"plan is invalid: {result.errors[0]['message']} ({len(result.errors)} errors)")
    plan = resolve_sounds(plan, root)[0]
    template = effective_template(plan, template, root)
    wanted = set(only_roles) if only_roles is not None else None
    if wanted is not None and not wanted <= set(template["roles"]):
        raise ValueError(f"only_roles: unknown roles {sorted(wanted - set(template['roles']))}")
    patterns, clips, levels = [], [], []
    replaced: set[str] = set()
    levelled: set[str] = set()
    for part_id, part in _part_ids(plan).items():
        role = part["role"]
        if wanted is not None and role not in wanted:
            continue
        spec = template["roles"][role]
        scale = part.get("velocity_scale", 1.0)
        # MusicPlan counts quarter notes; the builder counts beats of the time signature (6/8: eighths)
        unit = template["time_signature"][1] / 4
        pattern = {
            "id": part_id, "channel": spec["channel"], "expected_channel_name": spec["channel_name"],
            "transpose": 0,
            "notes": [{"start_beats": n["start_beats"] * unit, "length_beats": n["length_beats"] * unit,
                       "key": n["key"], "velocity": scaled_velocity(n["velocity"], scale)}
                      for n in part["notes"]],
        }
        if role not in replaced:
            if spec.get("pattern_slot") is not None:  # a role without a slot gets plain new patterns
                pattern["replace_pattern"] = spec["pattern_slot"]
            replaced.add(role)
        patterns.append(pattern)
        clips.extend(_clips_for_part(plan, part_id, part["pattern_bars"], spec["track"]))
    for part in plan["parts"]:  # level is per role: the first part that carries one speaks for it
        role = part["role"]
        if "level" in part and role not in levelled and (wanted is None or role in wanted):
            levelled.add(role)
            spec = template["roles"][role]
            levels.append({"channel": spec["channel"], "expected_channel_name": spec["channel_name"],
                           "level": part["level"]})
    mixer_levels = _mixer_levels(plan, template, wanted)
    automation = _automation(plan, template, wanted)
    lane = ({"bars": plan["bars"], "track": max(spec["track"] for spec in template["roles"].values()) + 1,
             "name": "Automation"} if any("pattern" not in entry for entry in automation) else None)
    samples: dict[str, dict] = {}  # sample is per role: the first part that carries one speaks for it
    for part in plan["parts"]:
        role = part["role"]
        if "sample" in part and role not in samples and (wanted is None or role in wanted):
            spec = template["roles"][role]
            samples[role] = {"channel": spec["channel"], "expected_channel_name": spec["channel_name"],
                             "sample": part["sample"]}
    numerator, denominator = template["time_signature"]
    return {
        "schema_version": "1.3",
        "song_mode": True,                      # a template saved in Pattern mode would render one pattern
        "template_flp": str(Path(root) / template["flp"]),
        "template_sha256": template["sha256"],
        "output_flp": str(output_flp),
        "bpm_expected": template["bpm"], "ppq_expected": template["ppq"],
        "time_signature_expected": {"numerator": numerator, "denominator": denominator},
        **({"tempo_bpm": plan["bpm"]} if abs(plan["bpm"] - template["bpm"]) > GRID_TOLERANCE else {}),
        "dry_run": False, "replace_playlist": True,
        "tracks": [{"index": spec["track"], "name": role.capitalize()}
                   for role, spec in template["roles"].items()],
        "new_patterns": patterns, "clips": clips,
        **({"channel_levels": levels} if levels else {}),
        **({"mixer_levels": mixer_levels} if mixer_levels else {}),
        **({"automation": automation} if automation else {}),
        **({"automation_lane": lane} if lane else {}),
        **({"channel_samples": list(samples.values())} if samples else {}),
        **({"donor_channels": _donor_channels(plan, template)} if plan.get("instruments") else {}),
    }


def _mixer_levels(plan: dict, template: dict, wanted: set[str] | None) -> list[dict]:
    """One mixer_levels entry per insert; validation guarantees roles sharing an insert agree."""
    entries: dict[int, dict] = {}
    for part in plan["parts"]:
        role = part["role"]
        if "mix_level" in part and (wanted is None or role in wanted):
            spec = template["roles"][role]
            entries.setdefault(spec["insert"], {"insert": spec["insert"], "expected_insert_name": spec["insert_name"],
                                                "level": part["mix_level"]})
    return list(entries.values())


def _automation(plan: dict, template: dict, wanted: set[str] | None) -> list[dict]:
    """Arrangement-plan automation entries (insert identity from the template). A stem keeps the entries of the
    inserts its roles route to; an entry tied to a part keeps that part's pattern. Entries without a part are the
    automation lane's (the builder creates the lane pattern and its clip only when such an entry is kept, so a stem
    carries the lane exactly when one of its own inserts is automated)."""
    names = {spec["insert"]: spec.get("insert_name", "") for spec in template["roles"].values()
             if type(spec.get("insert")) is int}
    kept_inserts = {spec["insert"] for role, spec in template["roles"].items()
                    if type(spec.get("insert")) is int and (wanted is None or role in wanted)}
    parts = _part_ids(plan)
    out = []
    for entry in plan.get("automation", []):
        insert = entry["target"]["mixer_insert"]
        if insert not in kept_inserts or (wanted is not None and "part" in entry
                                          and parts[entry["part"]]["role"] not in wanted):
            continue
        item = {"target": dict(entry["target"]), "initial": entry["initial"],
                "points": [dict(point) for point in entry["points"]], "curve": entry.get("curve", "step"),
                "expected_insert_name": names[insert]}
        if "part" in entry:
            item["pattern"] = entry["part"]
        out.append(item)
    return out


def _clips_for_part(plan: dict, part_id: str, pattern_bars: int, track: int) -> list[dict]:
    """One clip per pattern repetition in every section of the part."""
    clips = []
    for section in plan["sections"]:
        if _section_part_id(plan, section) != part_id:
            continue
        for repeat in range(section["bars"] // pattern_bars):
            bar_start = section["bar_start"] + repeat * pattern_bars
            clips.append({"id": f"{part_id}-{bar_start}", "track": track, "bar_start": bar_start,
                          "bars": float(pattern_bars), "source": {"new_pattern": part_id}})
    return clips
