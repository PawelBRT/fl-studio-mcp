"""Safe template-based script generator for FL Studio's scripting environments:
Piano Roll (``flpianoroll``), Edison (``enveditor``), and Patcher VFX Script (FL 2026).

Generates syntax-checked (``ast.parse``), import-restricted Python ``.pyscript`` files; VFX Script has no script
folder, there the script goes into an ``.fst`` preset of the plug-in.
``dry_run=True`` is the default (returns script text without touching disk). When
``dry_run=False``, writes only inside the workspace root using exclusive creation
and never overwrites existing files. Never writes into FL Studio's own ``Settings/``
folders.
"""
from __future__ import annotations

import ast
import hashlib
import math
import os
import struct
import tempfile
from pathlib import Path
from typing import Any

from .flp.format import FlpError, Project
from .sample_paths import factory_root

ENVIRONMENTS = ("piano_roll", "edison", "vfx")

INSTALL_HINTS = {
    "piano_roll": "Documents/Image-Line/FL Studio/Settings/Piano roll scripts/",
    "edison": "Documents/Image-Line/FL Studio/Settings/Audio scripts/",
    "vfx": "an effect preset: plugin.add into a mixer slot for the LFO; for notes open it on VFX Script inside Patcher",
}

FORBIDDEN_IMPORTS = frozenset({
    "os", "sys", "subprocess", "socket", "shutil", "pathlib",
    "urllib", "http", "ctypes", "importlib", "pickle", "tempfile",
})
FORBIDDEN_CALLS = frozenset({"eval", "exec", "compile", "open", "__import__"})

SCALES: dict[str, tuple[int, ...]] = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "minor": (0, 2, 3, 5, 7, 8, 10),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
    "pentatonic_major": (0, 2, 4, 7, 9),
    "pentatonic_minor": (0, 3, 5, 7, 10),
    "blues": (0, 3, 5, 6, 7, 10),
}


class ScriptError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def validate_script_source(source: str) -> None:
    """Parse ``source`` with ``ast.parse`` and reject forbidden imports/builtins."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ScriptError("SCRIPT_SYNTAX_ERROR", f"syntax error on line {exc.lineno}: {exc.msg}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in FORBIDDEN_IMPORTS:
                    raise ScriptError("SCRIPT_FORBIDDEN_IMPORT", f"forbidden import: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod in FORBIDDEN_IMPORTS:
                raise ScriptError("SCRIPT_FORBIDDEN_IMPORT", f"forbidden import from: {node.module}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in FORBIDDEN_CALLS:
                raise ScriptError("SCRIPT_FORBIDDEN_CALL", f"forbidden builtin call: {node.func.id}")


# ------------------------------------------------------------------ parameter validation

def _int(p: dict[str, Any], name: str, lo: int, hi: int, default: int) -> int:
    val = p.get(name, default)
    if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
        raise ScriptError("INVALID_ARGUMENT", f"{name} must be an integer in {lo}..{hi}")
    return val


def _num(p: dict[str, Any], name: str, lo: float, hi: float, default: float) -> float:
    val = p.get(name, default)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ScriptError("INVALID_ARGUMENT", f"{name} must be a finite number in {lo}..{hi}")
    fval = float(val)
    if not math.isfinite(fval) or not (lo <= fval <= hi):
        raise ScriptError("INVALID_ARGUMENT", f"{name} must be a finite number in {lo}..{hi}")
    return fval


def _bool(p: dict[str, Any], name: str, default: bool) -> bool:
    val = p.get(name, default)
    if type(val) is not bool:
        raise ScriptError("INVALID_ARGUMENT", f"{name} must be a boolean")
    return val


def _choice(p: dict[str, Any], name: str, choices: tuple[str, ...], default: str) -> str:
    val = p.get(name, default)
    if not isinstance(val, str) or val not in choices:
        raise ScriptError("INVALID_ARGUMENT", f"{name} must be one of: {', '.join(choices)}")
    return val


def _check_unknown(p: dict[str, Any], allowed: set[str]) -> None:
    extra = sorted(set(p) - allowed)
    if extra:
        raise ScriptError("INVALID_ARGUMENT", f"unknown parameter(s): {', '.join(extra)}")


# ------------------------------------------------------------------ Piano Roll renderers

def _pr_humanize(p: dict[str, Any]) -> str:
    _check_unknown(p, {"timing_ticks", "velocity_range", "pan_range", "seed"})
    timing = _int(p, "timing_ticks", 0, 96, 8)
    vel = _num(p, "velocity_range", 0.0, 0.5, 0.08)
    pan = _num(p, "pan_range", 0.0, 0.5, 0.05)
    seed = _int(p, "seed", 0, 2_000_000_000, 42)
    return f'''"""Piano Roll Humanize script."""
import random
import flpianoroll as flp

TIMING_TICKS = {timing}
VELOCITY_RANGE = {vel!r}
PAN_RANGE = {pan!r}
SEED = {seed}


def createDialog():
    form = flp.ScriptDialog("Humanize", "Randomize note timing, velocity, and pan deterministically.")
    form.AddInputKnobInt("Timing ticks", TIMING_TICKS, 0, 96)
    form.AddInputKnob("Velocity range", VELOCITY_RANGE, 0.0, 0.5)
    form.AddInputKnob("Pan range", PAN_RANGE, 0.0, 0.5)
    form.AddInputKnobInt("Seed", SEED, 0, 2000000000)
    return form


def apply(form=None):
    timing = int(form.GetInputValue("Timing ticks")) if form is not None else TIMING_TICKS
    vel_range = float(form.GetInputValue("Velocity range")) if form is not None else VELOCITY_RANGE
    pan_range = float(form.GetInputValue("Pan range")) if form is not None else PAN_RANGE
    seed = int(form.GetInputValue("Seed")) if form is not None else SEED
    rng = random.Random(seed)
    score = flp.score
    for i in range(score.noteCount):
        note = score.getNote(i)
        if timing > 0:
            note.time = max(0, int(note.time + rng.randint(-timing, timing)))
        if vel_range > 0:
            note.velocity = min(1.0, max(0.05, note.velocity + rng.uniform(-vel_range, vel_range)))
        if pan_range > 0:
            note.pan = min(1.0, max(0.0, note.pan + rng.uniform(-pan_range, pan_range)))
'''


def _pr_strum(p: dict[str, Any]) -> str:
    _check_unknown(p, {"spread_ticks", "direction", "velocity_decay"})
    spread = _int(p, "spread_ticks", 1, 240, 12)
    direction = _choice(p, "direction", ("up", "down", "alternate"), "up")
    decay = _num(p, "velocity_decay", 0.0, 0.25, 0.0)
    dir_idx = ("up", "down", "alternate").index(direction)
    return f'''"""Piano Roll Strum script."""
import flpianoroll as flp

SPREAD_TICKS = {spread}
DIRECTION = {direction!r}
VELOCITY_DECAY = {decay!r}
_DIRECTIONS = ("up", "down", "alternate")


def createDialog():
    form = flp.ScriptDialog("Strum", "Offset simultaneous chord notes in ticks.")
    form.AddInputKnobInt("Spread ticks", SPREAD_TICKS, 1, 240)
    form.AddInputCombo("Direction", "up,down,alternate", {dir_idx})
    form.AddInputKnob("Velocity decay", VELOCITY_DECAY, 0.0, 0.25)
    return form


def apply(form=None):
    spread = int(form.GetInputValue("Spread ticks")) if form is not None else SPREAD_TICKS
    direction = _DIRECTIONS[int(form.GetInputValue("Direction"))] if form is not None else DIRECTION
    decay = float(form.GetInputValue("Velocity decay")) if form is not None else VELOCITY_DECAY
    score = flp.score
    groups = {{}}
    for i in range(score.noteCount):
        n = score.getNote(i)
        groups.setdefault(n.time, []).append(n)
    for g_idx, onset in enumerate(sorted(groups)):
        chord = sorted(groups[onset], key=lambda n: n.number)
        if direction == "down" or (direction == "alternate" and g_idx % 2 == 1):
            chord.reverse()
        for pos, note in enumerate(chord):
            note.time = max(0, int(onset + pos * spread))
            if decay > 0:
                note.velocity = max(0.05, note.velocity * (1.0 - decay * pos))
'''


def _pr_scale_quantize(p: dict[str, Any]) -> str:
    _check_unknown(p, {"root", "scale"})
    root = _int(p, "root", 0, 11, 0)
    scale_name = _choice(p, "scale", tuple(SCALES), "minor")
    intervals = SCALES[scale_name]
    return f'''"""Piano Roll Scale Quantize script."""
import flpianoroll as flp

ROOT = {root}
SCALE_INTERVALS = {intervals!r}


def _nearest_pitch(note_number, root):
    pc = (note_number - root) % 12
    best_delta = 12
    best_offset = 0
    for deg in SCALE_INTERVALS:
        diff = (deg - pc + 6) % 12 - 6
        if note_number + diff < 0:
            diff += 12
        if note_number + diff > 131:
            diff -= 12
        if abs(diff) < abs(best_delta):
            best_delta = diff
            best_offset = diff
    return note_number + best_offset


def createDialog():
    form = flp.ScriptDialog("Scale Quantize", "Snap every note to the nearest pitch in {scale_name}.")
    form.AddInputKnobInt("Root", ROOT, 0, 11)
    return form


def apply(form=None):
    root = int(form.GetInputValue("Root")) if form is not None else ROOT
    score = flp.score
    for i in range(score.noteCount):
        note = score.getNote(i)
        note.number = _nearest_pitch(note.number, root)
'''


def _pr_arpeggiate(p: dict[str, Any]) -> str:
    _check_unknown(p, {"step_beats", "pattern", "octave_span"})
    step_beats = _num(p, "step_beats", 0.0625, 2.0, 0.25)
    pattern = _choice(p, "pattern", ("up", "down", "up_down"), "up")
    octaves = _int(p, "octave_span", 1, 3, 1)
    pat_idx = ("up", "down", "up_down").index(pattern)
    return f'''"""Piano Roll Arpeggiate script."""
import flpianoroll as flp

STEP_BEATS = {step_beats!r}
PATTERN = {pattern!r}
OCTAVE_SPAN = {octaves}
_PATTERNS = ("up", "down", "up_down")


def createDialog():
    form = flp.ScriptDialog("Arpeggiate", "Turn chords into rhythmic arpeggios.")
    form.AddInputKnob("Step beats", STEP_BEATS, 0.0625, 2.0)
    form.AddInputCombo("Pattern", "up,down,up_down", {pat_idx})
    form.AddInputKnobInt("Octave span", OCTAVE_SPAN, 1, 3)
    return form


def apply(form=None):
    step_beats = float(form.GetInputValue("Step beats")) if form is not None else STEP_BEATS
    pattern = _PATTERNS[int(form.GetInputValue("Pattern"))] if form is not None else PATTERN
    octaves = int(form.GetInputValue("Octave span")) if form is not None else OCTAVE_SPAN
    score = flp.score
    if score.noteCount == 0:
        return
    ppq = getattr(score, "PPQ", 96)
    step_ticks = max(1, int(round(step_beats * ppq)))
    existing = []
    for i in range(score.noteCount):
        n = score.getNote(i)
        existing.append((n.time, n.length, n.number, n.clone()))
    groups = {{}}
    for row in existing:
        groups.setdefault(row[0], []).append(row)
    score.clearNotes(True)
    for onset in sorted(groups):
        chord = sorted(groups[onset], key=lambda r: r[2])
        if len(chord) == 1 and octaves == 1:       # a melody or bass note stays as it is
            score.addNote(chord[0][3])
            continue
        end_time = max(r[0] + r[1] for r in chord)
        pool = []
        for oct_i in range(octaves):
            for _t, _l, num, note in chord:
                if num + 12 * oct_i <= 131:
                    pool.append((num + 12 * oct_i, note))
        if pattern == "down":
            pool.reverse()
        elif pattern == "up_down" and len(pool) > 2:
            pool = pool + pool[-2:0:-1]
        cursor = onset
        idx = 0
        while cursor < end_time and pool:
            num, note = pool[idx % len(pool)]
            n = note.clone()
            n.time = cursor
            n.length = min(step_ticks, end_time - cursor)
            n.number = num
            score.addNote(n)
            cursor += step_ticks
            idx += 1
'''


def _pr_velocity_ramp(p: dict[str, Any]) -> str:
    _check_unknown(p, {"start_velocity", "end_velocity", "curve"})
    start_v = _num(p, "start_velocity", 0.05, 1.0, 0.3)
    end_v = _num(p, "end_velocity", 0.05, 1.0, 1.0)
    curve = _choice(p, "curve", ("linear", "exp", "log"), "linear")
    curve_idx = ("linear", "exp", "log").index(curve)
    return f'''"""Piano Roll Velocity Ramp script."""
import math
import flpianoroll as flp

START_VELOCITY = {start_v!r}
END_VELOCITY = {end_v!r}
CURVE = {curve!r}
_CURVES = ("linear", "exp", "log")


def _shape(t, curve):
    if curve == "exp":
        return t * t
    if curve == "log":
        return math.sqrt(t)
    return t


def createDialog():
    form = flp.ScriptDialog("Velocity Ramp", "Apply a linear, exponential, or logarithmic velocity ramp.")
    form.AddInputKnob("Start velocity", START_VELOCITY, 0.05, 1.0)
    form.AddInputKnob("End velocity", END_VELOCITY, 0.05, 1.0)
    form.AddInputCombo("Curve", "linear,exp,log", {curve_idx})
    return form


def apply(form=None):
    start_v = float(form.GetInputValue("Start velocity")) if form is not None else START_VELOCITY
    end_v = float(form.GetInputValue("End velocity")) if form is not None else END_VELOCITY
    curve = _CURVES[int(form.GetInputValue("Curve"))] if form is not None else CURVE
    score = flp.score
    count = score.noteCount
    if count == 0:
        return
    ordered = sorted((score.getNote(i) for i in range(count)), key=lambda n: (n.time, n.number))
    first = ordered[0].time
    span = max(1, ordered[-1].time - first)
    for note in ordered:                           # by time, so the notes of a chord stay equal
        t = _shape((note.time - first) / span, curve)
        note.velocity = min(1.0, max(0.05, start_v + (end_v - start_v) * t))
'''


def _pr_note_filter(p: dict[str, Any]) -> str:
    _check_unknown(p, {"min_key", "max_key", "min_velocity", "min_length_ticks", "action"})
    min_k = _int(p, "min_key", 0, 131, 0)
    max_k = _int(p, "max_key", 0, 131, 131)
    if min_k > max_k:
        raise ScriptError("INVALID_ARGUMENT", "min_key must be <= max_key")
    min_v = _num(p, "min_velocity", 0.0, 1.0, 0.0)
    min_len = _int(p, "min_length_ticks", 0, 100000, 0)
    action = _choice(p, "action", ("delete", "select"), "select")
    action_idx = ("delete", "select").index(action)
    return f'''"""Piano Roll Note Filter script."""
import flpianoroll as flp

MIN_KEY = {min_k}
MAX_KEY = {max_k}
MIN_VELOCITY = {min_v!r}
MIN_LENGTH_TICKS = {min_len}
ACTION = {action!r}
_ACTIONS = ("delete", "select")


def createDialog():
    form = flp.ScriptDialog("Note Filter", "Select or delete notes outside key/velocity/length bounds.")
    form.AddInputKnobInt("Min key", MIN_KEY, 0, 131)
    form.AddInputKnobInt("Max key", MAX_KEY, 0, 131)
    form.AddInputKnob("Min velocity", MIN_VELOCITY, 0.0, 1.0)
    form.AddInputKnobInt("Min length ticks", MIN_LENGTH_TICKS, 0, 100000)
    form.AddInputCombo("Action", "delete,select", {action_idx})
    return form


def apply(form=None):
    min_k = int(form.GetInputValue("Min key")) if form is not None else MIN_KEY
    max_k = int(form.GetInputValue("Max key")) if form is not None else MAX_KEY
    min_v = float(form.GetInputValue("Min velocity")) if form is not None else MIN_VELOCITY
    min_len = int(form.GetInputValue("Min length ticks")) if form is not None else MIN_LENGTH_TICKS
    action = _ACTIONS[int(form.GetInputValue("Action"))] if form is not None else ACTION
    score = flp.score
    for i in range(score.noteCount - 1, -1, -1):
        n = score.getNote(i)
        matched = (n.number < min_k or n.number > max_k or n.velocity < min_v or n.length < min_len)
        if action == "delete" and matched:
            score.deleteNote(i)
        elif action == "select":
            n.selected = matched
'''


def _pr_insert_notes(p: dict[str, Any]) -> str:
    _check_unknown(p, {"notes"})
    raw_notes = p.get("notes")
    if not isinstance(raw_notes, list) or not (1 <= len(raw_notes) <= 2048):
        raise ScriptError("INVALID_ARGUMENT", "notes must be a list of 1..2048 note dicts")
    def scale(name: str, top: float) -> float:
        """0 to 1, or the MIDI scale when any note of the list goes above 1: a lone velocity of 1 is then the quietest, not the loudest."""
        values = [row.get(name) for row in raw_notes if isinstance(row, dict)]
        return top if any(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 1 for v in values) else 1.0

    loud, wide = scale("velocity", 127.0), scale("pan", 128.0)
    cleaned: list[tuple[float, float, int, float, float]] = []
    for idx, row in enumerate(raw_notes):
        if not isinstance(row, dict):
            raise ScriptError("INVALID_ARGUMENT", f"notes[{idx}] must be a dict")
        start = _num(row, "start_beats", 0.0, 10000.0, 0.0)
        length = _num(row, "length_beats", 0.01, 256.0, 1.0)
        if "key" not in row:
            raise ScriptError("INVALID_ARGUMENT", f"notes[{idx}].key is required")
        key = _int(row, "key", 0, 131, 60)
        vel_norm = round(_num(row, "velocity", 0.0, loud, loud * 100 / 127) / loud, 4)
        pan_norm = round(_num(row, "pan", 0.0, wide, wide / 2) / wide, 4)
        cleaned.append((start, length, key, max(0.01, min(1.0, vel_norm)), max(0.0, min(1.0, pan_norm))))
    return f'''"""Piano Roll Insert Notes script."""
import flpianoroll as flp

# (start_beats, length_beats, key, velocity_norm, pan_norm)
NOTES = {cleaned!r}


def createDialog():
    form = flp.ScriptDialog("Insert Notes", "Insert {len(cleaned)} note(s) into the Piano Roll.")
    return form


def apply(form=None):
    score = flp.score
    ppq = getattr(score, "PPQ", 96)
    for start_beats, length_beats, key, velocity, pan in NOTES:
        note = flp.Note()
        note.time = int(round(start_beats * ppq))
        note.length = max(1, int(round(length_beats * ppq)))
        note.number = int(key)
        note.velocity = float(velocity)
        note.pan = float(pan)
        score.addNote(note)
'''


# ------------------------------------------------------------------ Edison renderers

def _ed_trim_silence(p: dict[str, Any]) -> str:
    _check_unknown(p, {"threshold_db", "pad_ms"})
    thresh = _num(p, "threshold_db", -96.0, -1.0, -48.0)
    pad_ms = _num(p, "pad_ms", 0.0, 500.0, 10.0)
    return f'''"""Edison Trim Silence script."""
from enveditor import *

THRESHOLD_DB = {thresh!r}
PAD_MS = {pad_ms!r}


def _selection_bounds(s):
    total = s.Length
    if total <= 0:
        return 0, -1
    x1 = int(Editor.SelectionStartS)
    x2 = int(Editor.SelectionEndS)
    if 0 <= x1 < x2 < total:
        return x1, x2
    return 0, total - 1


def _sample_peak(s, index):
    peak = 0.0
    for ch in range(s.NumChans):
        val = abs(s.GetSampleAt(index, ch))
        if val > peak:
            peak = val
    return peak


def _trim(threshold_db, pad_ms):
    s = EditorSample
    if s.Length <= 0 or s.NumChans <= 0:
        return
    x1, x2 = _selection_bounds(s)
    if x2 < x1:
        return
    thresh = 10.0 ** (threshold_db / 20.0)
    pad = int(s.SampleRate * pad_ms / 1000.0)
    start = x1
    while start <= x2 and _sample_peak(s, start) < thresh:
        start += 1
    if start > x2:
        return
    end = x2
    while end > start and _sample_peak(s, end) < thresh:
        end -= 1
    start = max(x1, start - pad)
    end = min(x2, end + pad)
    if end < x2:
        s.DeleteFromTo(end + 1, x2)
    if start > x1:
        s.DeleteFromTo(x1, start - 1)


def createDialog():
    form = ScriptDialog("Trim Silence", "Remove leading and trailing silence below threshold.")
    form.AddInputKnob("Threshold dB", THRESHOLD_DB, -96.0, -1.0)
    form.AddInputKnob("Pad ms", PAD_MS, 0.0, 500.0)
    return form


def apply(form):
    _trim(form.GetInputValue("Threshold dB"), form.GetInputValue("Pad ms"))
'''


def _ed_fade_in_out(p: dict[str, Any]) -> str:
    _check_unknown(p, {"fade_in_ms", "fade_out_ms", "shape"})
    fi = _num(p, "fade_in_ms", 0.0, 10000.0, 10.0)
    fo = _num(p, "fade_out_ms", 0.0, 10000.0, 50.0)
    shape = _choice(p, "shape", ("linear", "cosine", "exp"), "cosine")
    shape_idx = ("linear", "cosine", "exp").index(shape)
    return f'''"""Edison Fade In/Out script."""
import math
from enveditor import *

FADE_IN_MS = {fi!r}
FADE_OUT_MS = {fo!r}
_SHAPES = ("linear", "cosine", "exp")


def _selection_bounds(s):
    total = s.Length
    if total <= 0:
        return 0, -1
    x1 = int(Editor.SelectionStartS)
    x2 = int(Editor.SelectionEndS)
    if 0 <= x1 < x2 < total:
        return x1, x2
    return 0, total - 1


def _gain(t, shape):
    if shape == "cosine":
        return 0.5 - 0.5 * math.cos(math.pi * t)
    if shape == "exp":
        return t * t
    return t


def _fade(fade_in_ms, fade_out_ms, shape):
    s = EditorSample
    if s.Length <= 0 or s.NumChans <= 0:
        return
    x1, x2 = _selection_bounds(s)
    span = x2 - x1 + 1
    if span <= 0:
        return
    n_in = min(span, int(s.SampleRate * fade_in_ms / 1000.0))
    n_out = min(span, int(s.SampleRate * fade_out_ms / 1000.0))
    for ch in range(s.NumChans):
        for i in range(n_in):
            idx = x1 + i
            g = _gain(i / max(1, n_in), shape)
            s.SetSampleAt(idx, ch, s.GetSampleAt(idx, ch) * g)
        for i in range(n_out):
            idx = x2 - i
            g = _gain(i / max(1, n_out), shape)
            s.SetSampleAt(idx, ch, s.GetSampleAt(idx, ch) * g)


def createDialog():
    form = ScriptDialog("Fade In/Out", "Apply linear, cosine, or exponential fades.")
    form.AddInputKnob("Fade in ms", FADE_IN_MS, 0.0, 10000.0)
    form.AddInputKnob("Fade out ms", FADE_OUT_MS, 0.0, 10000.0)
    form.AddInputCombo("Shape", "linear,cosine,exp", {shape_idx})
    return form


def apply(form):
    shape = _SHAPES[int(form.GetInputValue("Shape"))]
    _fade(form.GetInputValue("Fade in ms"), form.GetInputValue("Fade out ms"), shape)
'''


def _ed_normalize_peak(p: dict[str, Any]) -> str:
    _check_unknown(p, {"target_db"})
    target_db = _num(p, "target_db", -36.0, 0.0, -1.0)
    return f'''"""Edison Peak Normalize script."""
from enveditor import *

TARGET_DB = {target_db!r}


def _selection_bounds(s):
    total = s.Length
    if total <= 0:
        return 0, -1
    x1 = int(Editor.SelectionStartS)
    x2 = int(Editor.SelectionEndS)
    if 0 <= x1 < x2 < total:
        return x1, x2
    return 0, total - 1


def _normalize(target_db):
    s = EditorSample
    if s.Length <= 0 or s.NumChans <= 0:
        return
    x1, x2 = _selection_bounds(s)
    if x2 < x1:
        return
    peak = 0.0
    for ch in range(s.NumChans):
        for i in range(x1, x2 + 1):
            val = abs(s.GetSampleAt(i, ch))
            if val > peak:
                peak = val
    if peak <= 0.0:
        return
    gain = (10.0 ** (target_db / 20.0)) / peak
    for ch in range(s.NumChans):
        for i in range(x1, x2 + 1):
            s.SetSampleAt(i, ch, max(-1.0, min(1.0, s.GetSampleAt(i, ch) * gain)))


def createDialog():
    form = ScriptDialog("Normalize Peak", "Peak-normalize selection or full audio to target dB.")
    form.AddInputKnob("Target dB", TARGET_DB, -36.0, 0.0)
    return form


def apply(form):
    _normalize(form.GetInputValue("Target dB"))
'''


def _ed_dc_offset(p: dict[str, Any]) -> str:
    _check_unknown(p, set())
    return '''"""Edison DC Offset Removal script."""
from enveditor import *


def _selection_bounds(s):
    total = s.Length
    if total <= 0:
        return 0, -1
    x1 = int(Editor.SelectionStartS)
    x2 = int(Editor.SelectionEndS)
    if 0 <= x1 < x2 < total:
        return x1, x2
    return 0, total - 1


def _remove_dc():
    s = EditorSample
    if s.Length <= 0 or s.NumChans <= 0:
        return
    x1, x2 = _selection_bounds(s)
    span = x2 - x1 + 1
    if span <= 0:
        return
    for ch in range(s.NumChans):
        mean = sum(s.GetSampleAt(i, ch) for i in range(x1, x2 + 1)) / span
        for i in range(x1, x2 + 1):
            s.SetSampleAt(i, ch, s.GetSampleAt(i, ch) - mean)


def createDialog():
    form = ScriptDialog("DC Offset", "Remove DC offset per channel.")
    return form


def apply(form):
    _remove_dc()
'''


def _ed_chop_markers(p: dict[str, Any]) -> str:
    _check_unknown(p, {"bpm", "beats_per_slice"})
    bpm = _num(p, "bpm", 20.0, 300.0, 120.0)
    bps = _num(p, "beats_per_slice", 0.25, 16.0, 1.0)
    return f'''"""Edison Chop Markers script."""
from enveditor import *

BPM = {bpm!r}
BEATS_PER_SLICE = {bps!r}


def _selection_bounds(s):
    total = s.Length
    if total <= 0:
        return 0, -1
    x1 = int(Editor.SelectionStartS)
    x2 = int(Editor.SelectionEndS)
    if 0 <= x1 < x2 < total:
        return x1, x2
    return 0, total - 1


def _chop(bpm, beats_per_slice):
    s = EditorSample
    if s.Length <= 0:
        return
    x1, x2 = _selection_bounds(s)
    if x2 < x1:
        return
    step = max(1, int(round(s.SampleRate * (60.0 / bpm) * beats_per_slice)))
    pos = x1
    end_limit = x2 + 1
    idx = 1
    while pos < end_limit:
        s.AddRegion(f"Slice {{idx}}", pos, min(end_limit, pos + step))
        pos += step
        idx += 1


def createDialog():
    form = ScriptDialog("Chop Markers", "Add evenly spaced beat slice regions at BPM.")
    form.AddInputKnob("BPM", BPM, 20.0, 300.0)
    form.AddInputKnob("Beats per slice", BEATS_PER_SLICE, 0.25, 16.0)
    return form


def apply(form):
    _chop(form.GetInputValue("BPM"), form.GetInputValue("Beats per slice"))
'''


# ------------------------------------------------------------------ VFX Script renderers

def _vfx_velocity_curve(p: dict[str, Any]) -> str:
    _check_unknown(p, {"gamma", "min_vel", "max_vel"})
    gamma = _num(p, "gamma", 0.2, 5.0, 1.0)
    min_v = _num(p, "min_vel", 0.0, 1.0, 0.05)
    max_v = _num(p, "max_vel", 0.0, 1.0, 1.0)
    if min_v > max_v:
        raise ScriptError("INVALID_ARGUMENT", "min_vel must be <= max_vel")
    return f'''"""VFX Script Velocity Curve (FL Studio 2026 Patcher VFX Script)."""
import flvfx as vfx

GAMMA = {gamma!r}
MIN_VEL = {min_v!r}
MAX_VEL = {max_v!r}


class ModifiedVoice(vfx.Voice):
    parentVoice = None
    vel_gamma = GAMMA
    vel_min = MIN_VEL
    vel_max = MAX_VEL


def _apply_velocity(v):
    curved = max(0.0, min(1.0, v.velocity)) ** v.vel_gamma
    v.velocity = v.vel_min + (v.vel_max - v.vel_min) * curved


def onTriggerVoice(incomingVoice):
    v = ModifiedVoice(incomingVoice)
    v.parentVoice = incomingVoice
    v.vel_gamma = float(vfx.context.form.getInputValue("Gamma"))
    v.vel_min = float(vfx.context.form.getInputValue("Min vel"))
    v.vel_max = max(v.vel_min, float(vfx.context.form.getInputValue("Max vel")))
    _apply_velocity(v)
    v.trigger()


def onTick():
    for v in vfx.context.voices:
        if v.parentVoice is not None:
            v.copyFrom(v.parentVoice)
            _apply_velocity(v)


def onReleaseVoice(incomingVoice):
    for v in list(vfx.context.voices):
        if getattr(v, "parentVoice", None) == incomingVoice:
            v.release()


def createDialog():
    form = vfx.ScriptDialog("", "Velocity Curve: reshapes incoming voice velocity with a gamma curve.")
    form.addInputKnob("Gamma", GAMMA, 0.2, 5.0, hint="Exponent applied to normalized velocity")
    form.addInputKnob("Min vel", MIN_VEL, 0.0, 1.0, hint="Minimum output velocity")
    form.addInputKnob("Max vel", MAX_VEL, 0.0, 1.0, hint="Maximum output velocity")
    return form
'''


def _vfx_scale_constrain(p: dict[str, Any]) -> str:
    _check_unknown(p, {"root", "scale", "transpose_semitones"})
    root = _int(p, "root", 0, 11, 0)
    scale_name = _choice(p, "scale", tuple(SCALES), "minor")
    transpose = _int(p, "transpose_semitones", -24, 24, 0)
    intervals = SCALES[scale_name]
    return f'''"""VFX Script Scale Constrain (FL Studio 2026 Patcher VFX Script)."""
import flvfx as vfx

ROOT = {root}
SCALE_INTERVALS = {intervals!r}
TRANSPOSE = {transpose}


class ModifiedVoice(vfx.Voice):
    parentVoice = None
    note_offset = 0


def _snap_offset(note_num, root, transpose):
    pc = (note_num - root) % 12
    best = 12
    for deg in SCALE_INTERVALS:
        diff = (deg - pc + 6) % 12 - 6
        if abs(diff) < abs(best):
            best = diff
    target = max(0, min(127, note_num + best + transpose))
    return target - note_num


def onTriggerVoice(incomingVoice):
    v = ModifiedVoice(incomingVoice)
    v.parentVoice = incomingVoice
    root = int(vfx.context.form.getInputValue("Root"))
    transpose = int(vfx.context.form.getInputValue("Transpose"))
    v.note_offset = _snap_offset(int(round(v.note)), root, transpose)
    v.note = max(0, min(127, v.note + v.note_offset))
    v.trigger()


def onTick():
    for v in vfx.context.voices:
        if v.parentVoice is not None:
            v.copyFrom(v.parentVoice)
            v.note = max(0, min(127, v.note + v.note_offset))


def onReleaseVoice(incomingVoice):
    for v in list(vfx.context.voices):
        if getattr(v, "parentVoice", None) == incomingVoice:
            v.release()


def createDialog():
    form = vfx.ScriptDialog("", "Scale Constrain: snaps live voices to {scale_name}.")
    form.addInputKnobInt("Root", ROOT, 0, 11, hint="Scale root pitch class (0=C..11=B)")
    form.addInputKnobInt("Transpose", TRANSPOSE, -24, 24, hint="Output transpose in semitones")
    return form
'''


def _vfx_chord_harmonizer(p: dict[str, Any]) -> str:
    _check_unknown(p, {"intervals", "velocity_scale"})
    intervals = p.get("intervals", [0, 3, 7])
    if not isinstance(intervals, list) or not (1 <= len(intervals) <= 8) or not all(
        isinstance(x, int) and not isinstance(x, bool) and -24 <= x <= 24 for x in intervals
    ):
        raise ScriptError("INVALID_ARGUMENT", "intervals must be 1..8 integers in -24..24")
    vscale = _num(p, "velocity_scale", 0.1, 1.0, 0.85)
    return f'''"""VFX Script Chord Harmonizer (FL Studio 2026 Patcher VFX Script)."""
import flvfx as vfx

INTERVALS = {list(intervals)!r}
VELOCITY_SCALE = {vscale!r}


class ModifiedVoice(vfx.Voice):
    parentVoice = None
    semitone_offset = 0
    vel_scale = 1.0


def onTriggerVoice(incomingVoice):
    vscale = float(vfx.context.form.getInputValue("Velocity scale"))
    for idx, semi in enumerate(INTERVALS):
        v = ModifiedVoice(incomingVoice)
        v.parentVoice = incomingVoice
        v.semitone_offset = semi
        v.vel_scale = 1.0 if idx == 0 else vscale
        v.note = max(0, min(127, v.note + v.semitone_offset))
        v.velocity = max(0.05, min(1.0, v.velocity * v.vel_scale))
        v.trigger()


def onTick():
    for v in vfx.context.voices:
        if v.parentVoice is not None:
            v.copyFrom(v.parentVoice)
            v.note = max(0, min(127, v.note + v.semitone_offset))
            v.velocity = max(0.05, min(1.0, v.velocity * v.vel_scale))


def onReleaseVoice(incomingVoice):
    for v in list(vfx.context.voices):
        if getattr(v, "parentVoice", None) == incomingVoice:
            v.release()


def createDialog():
    form = vfx.ScriptDialog("", "Chord Harmonizer: expands each incoming note into a chord.")
    form.addInputKnob("Velocity scale", VELOCITY_SCALE, 0.1, 1.0, hint="Velocity multiplier for harmony voices")
    return form
'''


def _vfx_lfo_controller(p: dict[str, Any]) -> str:
    _check_unknown(p, {"cycles_per_beat", "depth", "offset", "waveform", "sync"})
    rate = _num(p, "cycles_per_beat", 0.03125, 16.0, 0.5)
    depth = _num(p, "depth", 0.0, 1.0, 0.5)
    offset = _num(p, "offset", 0.0, 1.0, 0.5)
    wave = _choice(p, "waveform", ("sine", "triangle", "saw", "square"), "sine")
    sync = _bool(p, "sync", True)
    wave_idx = ("sine", "triangle", "saw", "square").index(wave)
    return f'''"""VFX Script LFO Controller (FL Studio 2026 Patcher VFX Script)."""
import math
import flvfx as vfx

CYCLES_PER_BEAT = {rate!r}
DEPTH = {depth!r}
OFFSET = {offset!r}
WAVEFORM = {wave!r}
SYNC = {sync!r}
_WAVEFORMS = ("sine", "triangle", "saw", "square")
phase = 0.0


def _wave(pos, waveform):
    t = pos % 1.0
    if waveform == "triangle":
        return 4.0 * t - 1.0 if t < 0.5 else 3.0 - 4.0 * t
    if waveform == "saw":
        return 2.0 * t - 1.0
    if waveform == "square":
        return 1.0 if t < 0.5 else -1.0
    return math.sin(2.0 * math.pi * t)


def onTick():
    global phase
    ppq = max(1.0, float(vfx.context.PPQ))
    cycles_per_beat = float(vfx.context.form.getInputValue("Cycles per beat"))
    depth = float(vfx.context.form.getInputValue("Depth"))
    offset = float(vfx.context.form.getInputValue("Offset"))
    waveform = _WAVEFORMS[int(vfx.context.form.getInputValue("Waveform"))]
    sync = bool(vfx.context.form.getInputValue("Sync"))
    if sync:
        beats = float(vfx.context.ticks) / ppq
        phase = beats * cycles_per_beat
    else:
        phase += cycles_per_beat / ppq
    val = offset + 0.5 * depth * _wave(phase, waveform)
    vfx.setOutputController("LFO", max(0.0, min(1.0, val)))


def createDialog():
    form = vfx.ScriptDialog("", "LFO Controller: emits a beat-synced or free-running cyclic control signal.")
    form.addInputKnob("Cycles per beat", CYCLES_PER_BEAT, 0.03125, 16.0, hint="LFO cycles per quarter note")
    form.addInputKnob("Depth", DEPTH, 0.0, 1.0, hint="Modulation depth")
    form.addInputKnob("Offset", OFFSET, 0.0, 1.0, hint="Center value offset")
    form.addInputCombo("Waveform", ["sine", "triangle", "saw", "square"], {wave_idx}, hint="LFO waveform shape")
    form.addInputCheckbox("Sync", 1 if SYNC else 0, hint="Sync phase to project clock")
    vfx.addOutputController("LFO", 0)
    return form
'''


TEMPLATES: dict[str, dict[str, tuple[str, Any]]] = {
    "piano_roll": {
        "humanize": ("Randomize timing, velocity, and pan deterministically", _pr_humanize),
        "strum": ("Offset simultaneous chord notes in ticks", _pr_strum),
        "scale_quantize": ("Snap every note to the nearest pitch in a scale", _pr_scale_quantize),
        "arpeggiate": ("Turn chords into rhythmic arpeggios", _pr_arpeggiate),
        "velocity_ramp": ("Apply linear, exponential, or logarithmic velocity ramp", _pr_velocity_ramp),
        "note_filter": ("Select or delete notes outside key/velocity/length bounds", _pr_note_filter),
        "insert_notes": ("Insert an explicit list of notes into the Piano Roll", _pr_insert_notes),
    },
    "edison": {
        "trim_silence": ("Remove leading and trailing silence below threshold_db", _ed_trim_silence),
        "fade_in_out": ("Apply linear, cosine, or exponential fade in/out", _ed_fade_in_out),
        "normalize_peak": ("Peak-normalize audio to target_db", _ed_normalize_peak),
        "dc_offset": ("Remove DC offset per channel", _ed_dc_offset),
        "chop_markers": ("Add evenly spaced beat slice regions at BPM", _ed_chop_markers),
    },
    "vfx": {
        "velocity_curve": ("Reshape incoming voice velocity with gamma curve", _vfx_velocity_curve),
        "scale_constrain": ("Constrain live voices to a musical scale with transpose", _vfx_scale_constrain),
        "chord_harmonizer": ("Expand each incoming note into a chord", _vfx_chord_harmonizer),
        "lfo_controller": ("Emit a beat-synced or free-running LFO control signal", _vfx_lfo_controller),
    },
}


def list_templates(environment: str | None = None) -> dict[str, Any]:
    """List available FL Studio script templates."""
    if environment is not None and environment not in TEMPLATES:
        raise ScriptError("INVALID_ARGUMENT", f"environment must be one of: {', '.join(ENVIRONMENTS)}")
    envs = (environment,) if environment else ENVIRONMENTS
    items = []
    for env in envs:
        for name, (desc, _fn) in TEMPLATES[env].items():
            items.append({
                "environment": env,
                "template": name,
                "description": desc,
                "install_hint": INSTALL_HINTS[env],
            })
    return {"environments": list(envs), "total": len(items), "templates": items}


def _vfx_preset(source: str) -> bytes:
    """The script inside a preset of VFX Script, built on the plug-in's own default preset of the installed FL."""
    folder = factory_root() / "Data" / "Patches" / "Plugin presets" / "Effects" / "VFX Script"
    try:
        preset = Project.parse((folder / "Default.fst").read_bytes())
    except (OSError, FlpError, ValueError, struct.error, IndexError) as exc:
        raise ScriptError("VFX_SCRIPT_MISSING", "VFX Script of FL Studio 2026 was not found on this computer") from exc
    if "<linebreak>" in source or sum(event == 213 for event, _ in preset.events) != 1:
        raise ScriptError("VFX_SCRIPT_MISSING", "the default preset of VFX Script has another form")
    text = "\ufeff[Script]\r\nSource=" + source.replace("\r\n", "\n").replace("\n", "<linebreak>") + "\r\n\r\n[Parameters]\r\n\r\n"
    raw = text.encode("utf-8")
    preset.events = [(event, struct.pack("<I", len(raw)) + raw if event == 213 else value) for event, value in preset.events]
    return preset.serialize()


def _write_exclusive(target: Path, data: bytes) -> None:
    """Write ``data`` to ``target`` without ever overwriting an existing file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp_path, target)
        except FileExistsError as exc:
            raise ScriptError("FILE_EXISTS", f"refusing to overwrite existing script: {target.name}") from exc
        except OSError:
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
            try:
                out_fd = os.open(target, flags, 0o666)
            except FileExistsError as exc:
                raise ScriptError("FILE_EXISTS", f"refusing to overwrite existing script: {target.name}") from exc
            with os.fdopen(out_fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
    finally:
        tmp_path.unlink(missing_ok=True)


def generate(
    environment: str,
    template: str,
    params: dict[str, Any] | None = None,
    *,
    dry_run: bool = True,
    output_path: str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Generate and validate an FL Studio ``.pyscript``. Writes only inside workspace when ``dry_run=False``."""
    if environment not in TEMPLATES:
        raise ScriptError("INVALID_ARGUMENT", f"environment must be one of: {', '.join(ENVIRONMENTS)}")
    if template not in TEMPLATES[environment]:
        raise ScriptError("INVALID_ARGUMENT", f"unknown template {template!r} for {environment}")
    if params is not None and not isinstance(params, dict):
        raise ScriptError("INVALID_ARGUMENT", "params must be an object")
    if type(dry_run) is not bool:
        raise ScriptError("INVALID_ARGUMENT", "dry_run must be a boolean")

    _desc, renderer = TEMPLATES[environment][template]
    source = renderer(params or {})
    validate_script_source(source)

    result: dict[str, Any] = {
        "environment": environment,
        "template": template,
        "dry_run": dry_run,
        "syntax_valid": True,
        "line_count": len(source.splitlines()),
        "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "install_hint": INSTALL_HINTS[environment],
        "source": source,
    }
    if dry_run:
        return result

    if not isinstance(output_path, str) or not output_path.strip():
        raise ScriptError("INVALID_ARGUMENT", "output_path is required when dry_run=false")
    if root is None:
        raise ScriptError("INVALID_ARGUMENT", "workspace root is required when dry_run=false")
    ws = Path(root).resolve()
    target = Path(output_path)
    target = (target if target.is_absolute() else ws / target).resolve()
    if not target.is_relative_to(ws):
        raise ScriptError("PATH_OUTSIDE_WORKSPACE", f"{output_path} resolves outside the workspace root")
    wanted = ".fst" if environment == "vfx" else ".pyscript"
    if target.suffix.lower() != wanted:
        raise ScriptError("INVALID_ARGUMENT", f"output_path must end with {wanted}")
    if target.exists():
        raise ScriptError("FILE_EXISTS", f"refusing to overwrite existing script: {target.name}")

    data = _vfx_preset(source) if environment == "vfx" else source.encode("utf-8")
    _write_exclusive(target, data)

    result["path"] = target.relative_to(ws).as_posix()
    result["bytes_written"] = len(data)
    return result
