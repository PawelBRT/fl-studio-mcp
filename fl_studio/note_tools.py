"""Pure note-list transformations for Piano Roll and MIDI workflows (stdlib only).

All functions operate on notes shaped as ``{start_beats, length_beats, key, velocity, ...}``.
Inputs are never mutated, unknown note fields (such as ``pan``, ``fine_pitch``, ``release``,
``mod_x``, ``mod_y``, ``slide``, ``porta`` or custom metadata) are preserved via deep copy,
and all outputs are sorted by ``(start_beats, key)``.
"""
from __future__ import annotations

import copy
import math
import random
from typing import Any, Sequence

MAX_NOTES = 16384
KEY_MIN = 0
KEY_MAX = 131
VEL_MIN = 0
VEL_MAX = 128
ARP_PATTERNS = ("up", "down", "up_down", "down_up", "as_played")
STRUM_DIRECTIONS = ("up", "down", "alternate")

SCALES: dict[str, tuple[int, ...]] = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "minor": (0, 2, 3, 5, 7, 8, 10),
    "natural_minor": (0, 2, 3, 5, 7, 8, 10),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
    "melodic_minor": (0, 2, 3, 5, 7, 9, 11),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "locrian": (0, 1, 3, 5, 6, 8, 10),
    "pentatonic_major": (0, 2, 4, 7, 9),
    "pentatonic_minor": (0, 3, 5, 7, 10),
    "blues": (0, 3, 5, 6, 7, 10),
    "chromatic": tuple(range(12)),
}

_ROOT_NAMES: dict[str, int] = {
    "c": 0,
    "c#": 1,
    "db": 1,
    "d": 2,
    "d#": 3,
    "eb": 3,
    "e": 4,
    "f": 5,
    "f#": 6,
    "gb": 6,
    "g": 7,
    "g#": 8,
    "ab": 8,
    "a": 9,
    "a#": 10,
    "bb": 10,
    "b": 11,
}

_REQUIRED_KEYS = ("start_beats", "length_beats", "key", "velocity")
_EPS = 1e-9


def _round_beats(value: float) -> float:
    return round(float(value), 9)


def _check_number(value: Any, name: str, *, low: float, high: float, strict_low: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    val = float(value)
    if (val <= low if strict_low else val < low) or val > high:
        op = ">" if strict_low else ">="
        raise ValueError(f"{name} must be {op} {low} and <= {high}")
    return val


def _check_int(value: Any, name: str, *, low: int | None = None, high: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    if low is not None and value < low:
        raise ValueError(f"{name} must be >= {low}")
    if high is not None and value > high:
        raise ValueError(f"{name} must be <= {high}")
    return value


def _parse_root(root: str | int) -> int:
    if type(root) is int:
        if not 0 <= root <= 11:
            raise ValueError("root integer must be within 0..11")
        return root
    if isinstance(root, str):
        key = root.strip().lower()
        if key in _ROOT_NAMES:
            return _ROOT_NAMES[key]
    raise ValueError(f"unsupported root {root!r}; expected pitch class name (e.g. 'C', 'F#', 'Bb') or int 0..11")


def _resolve_scale_pcs(scale: str | Sequence[int] | None, root: str | int | None) -> set[int] | None:
    if scale is None:
        if root is not None:
            raise ValueError("root cannot be set without scale")
        return None
    root_pc = 0 if root is None else _parse_root(root)
    if isinstance(scale, str):
        name = scale.strip().lower()
        if name not in SCALES:
            raise ValueError(f"unknown scale {scale!r}; expected one of {sorted(SCALES)}")
        intervals = SCALES[name]
    elif isinstance(scale, (list, tuple)):
        if not scale:
            raise ValueError("scale pitch-class list must be non-empty")
        intervals = tuple(_check_int(pc, f"scale[{i}]", low=0, high=11) for i, pc in enumerate(scale))
    else:
        raise ValueError("scale must be a scale name string or a non-empty list/tuple of pitch classes 0..11")
    return {(root_pc + iv) % 12 for iv in intervals}


def _validate_notes(notes: Any) -> list[dict[str, Any]]:
    if not isinstance(notes, (list, tuple)):
        raise ValueError("notes must be a list or tuple of note dicts")
    if len(notes) > MAX_NOTES:
        raise ValueError(f"notes exceeds maximum length {MAX_NOTES}")
    out: list[dict[str, Any]] = []
    for idx, note in enumerate(notes):
        if not isinstance(note, dict):
            raise ValueError(f"notes[{idx}] must be a dict")
        missing = [k for k in _REQUIRED_KEYS if k not in note]
        if missing:
            raise ValueError(f"notes[{idx}] missing required keys: {missing}")
        start = note["start_beats"]
        length = note["length_beats"]
        key = note["key"]
        vel = note["velocity"]
        if isinstance(start, bool) or not isinstance(start, (int, float)) or not math.isfinite(start) or start < 0:
            raise ValueError(f"notes[{idx}].start_beats must be a finite number >= 0")
        if isinstance(length, bool) or not isinstance(length, (int, float)) or not math.isfinite(length) or length <= 0:
            raise ValueError(f"notes[{idx}].length_beats must be a finite number > 0")
        _check_int(key, f"notes[{idx}].key", low=KEY_MIN, high=KEY_MAX)
        _check_int(vel, f"notes[{idx}].velocity", low=VEL_MIN, high=VEL_MAX)
        out.append(note)
    return out


def _cluster_notes(notes: list[dict[str, Any]], chord_window_beats: float) -> list[list[tuple[int, dict[str, Any]]]]:
    indexed = sorted(enumerate(notes), key=lambda pair: (float(pair[1]["start_beats"]), pair[0]))
    clusters: list[list[tuple[int, dict[str, Any]]]] = []
    anchor = 0.0
    for idx, note in indexed:
        start = float(note["start_beats"])
        if not clusters or start - anchor > chord_window_beats + _EPS:
            clusters.append([(idx, note)])
            anchor = start
        else:
            clusters[-1].append((idx, note))
    return clusters


def _sort_notes(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    notes.sort(key=lambda n: (n["start_beats"], n["key"]))
    return notes


def arpeggiate(
    notes: Sequence[dict[str, Any]],
    step_beats: float = 0.25,
    *,
    pattern: str = "up",
    octaves: int = 1,
    gate: float = 1.0,
    chord_window_beats: float = 0.02,
) -> list[dict[str, Any]]:
    """Turn chord clusters into stepped arpeggio notes while preserving unknown note fields."""
    step = _check_number(step_beats, "step_beats", low=0.0, high=16.0, strict_low=True)
    if not isinstance(pattern, str) or pattern not in ARP_PATTERNS:
        raise ValueError(f"pattern must be one of {list(ARP_PATTERNS)}")
    oct_count = _check_int(octaves, "octaves", low=1, high=4)
    gate_val = _check_number(gate, "gate", low=0.0, high=1.0, strict_low=True)
    window = _check_number(chord_window_beats, "chord_window_beats", low=0.0, high=1.0)
    checked = _validate_notes(notes)
    if not checked:
        return []

    clusters = _cluster_notes(checked, window)
    out: list[dict[str, Any]] = []
    for c_idx, cluster in enumerate(clusters):
        cluster_start = min(float(n["start_beats"]) for _, n in cluster)
        cluster_end = max(float(n["start_beats"]) + float(n["length_beats"]) for _, n in cluster)
        if c_idx + 1 < len(clusters):
            next_start = min(float(n["start_beats"]) for _, n in clusters[c_idx + 1])
            span_end = min(cluster_end, next_start) if next_start > cluster_start else cluster_end
        else:
            span_end = cluster_end

        if pattern == "as_played":
            base = sorted(cluster, key=lambda pair: pair[0])
        elif pattern in ("up", "up_down"):
            base = sorted(cluster, key=lambda pair: (pair[1]["key"], pair[0]))
        else:
            base = sorted(cluster, key=lambda pair: (-pair[1]["key"], pair[0]))

        max_key = max(n["key"] for _, n in cluster)
        if max_key + 12 * (oct_count - 1) > KEY_MAX:
            raise ValueError(f"arpeggiate octave shift exceeds MIDI key range {KEY_MIN}..{KEY_MAX}")

        oct_order = range(oct_count - 1, -1, -1) if pattern in ("down", "down_up") else range(oct_count)
        seq: list[tuple[dict[str, Any], int]] = [
            (note, note["key"] + 12 * oct_i) for oct_i in oct_order for _, note in base
        ]
        if pattern in ("up_down", "down_up") and len(seq) >= 3:
            cycle = seq + list(reversed(seq[1:-1]))
        else:
            cycle = seq

        k = 0
        while True:
            pos = cluster_start + k * step
            if pos >= span_end - _EPS:
                break
            dur = min(step * gate_val, span_end - pos)
            if dur <= _EPS:
                break
            if len(out) >= MAX_NOTES:
                raise ValueError(f"arpeggiate output exceeds maximum length {MAX_NOTES}")
            src_note, shifted_key = cycle[k % len(cycle)]
            emitted = copy.deepcopy(src_note)
            emitted["start_beats"] = _round_beats(pos)
            emitted["length_beats"] = _round_beats(dur)
            emitted["key"] = shifted_key
            out.append(emitted)
            k += 1

    return _sort_notes(out)


def strum(
    notes: Sequence[dict[str, Any]],
    spread_beats: float = 0.0625,
    *,
    direction: str = "up",
    chord_window_beats: float = 0.02,
    preserve_end: bool = True,
) -> list[dict[str, Any]]:
    """Offset note starts inside chord clusters to emulate strumming."""
    spread = _check_number(spread_beats, "spread_beats", low=0.0, high=2.0)
    if not isinstance(direction, str) or direction not in STRUM_DIRECTIONS:
        raise ValueError(f"direction must be one of {list(STRUM_DIRECTIONS)}")
    window = _check_number(chord_window_beats, "chord_window_beats", low=0.0, high=1.0)
    if not isinstance(preserve_end, bool):
        raise ValueError("preserve_end must be a boolean")
    checked = _validate_notes(notes)
    if not checked:
        return []

    clusters = _cluster_notes(checked, window)
    out: list[dict[str, Any]] = []
    for c_idx, cluster in enumerate(clusters):
        if len(cluster) == 1:
            copied = copy.deepcopy(cluster[0][1])
            copied["start_beats"] = _round_beats(copied["start_beats"])
            copied["length_beats"] = _round_beats(copied["length_beats"])
            out.append(copied)
            continue

        use_up = (direction == "up") or (direction == "alternate" and c_idx % 2 == 0)
        ordered = sorted(
            cluster,
            key=(lambda pair: (pair[1]["key"], pair[0])) if use_up else (lambda pair: (-pair[1]["key"], pair[0])),
        )
        denom = len(ordered) - 1
        for i, (_, note) in enumerate(ordered):
            orig_start = float(note["start_beats"])
            orig_len = float(note["length_beats"])
            offset = spread * i / denom
            new_start = orig_start + offset
            if preserve_end:
                orig_end = orig_start + orig_len
                min_len = min(orig_len, 0.01)
                new_len = max(min_len, orig_end - new_start)
            else:
                new_len = orig_len
            copied = copy.deepcopy(note)
            copied["start_beats"] = _round_beats(new_start)
            copied["length_beats"] = _round_beats(new_len)
            out.append(copied)

    return _sort_notes(out)


def humanize(
    notes: Sequence[dict[str, Any]],
    *,
    timing_beats: float = 0.0,
    velocity_range: int = 0,
    length_beats: float = 0.0,
    seed: int = 0,
) -> list[dict[str, Any]]:
    """Apply deterministic pseudo-random timing, velocity and length jitter using a local RNG."""
    t_range = _check_number(timing_beats, "timing_beats", low=0.0, high=1.0)
    v_range = _check_int(velocity_range, "velocity_range", low=0, high=64)
    l_range = _check_number(length_beats, "length_beats", low=0.0, high=1.0)
    seed_int = _check_int(seed, "seed")
    checked = _validate_notes(notes)
    if not checked:
        return []

    rng = random.Random(seed_int)
    out: list[dict[str, Any]] = []
    for note in checked:
        orig_start = float(note["start_beats"])
        orig_len = float(note["length_beats"])
        orig_vel = int(note["velocity"])

        dt = rng.uniform(-t_range, t_range) if t_range > 0 else 0.0
        dv = rng.randint(-v_range, v_range) if v_range > 0 else 0
        dl = rng.uniform(-l_range, l_range) if l_range > 0 else 0.0

        new_start = max(0.0, orig_start + dt)
        new_vel = max(1 if orig_vel > 0 else 0, min(VEL_MAX, orig_vel + dv))
        new_len = max(min(orig_len, 0.01), orig_len + dl)

        copied = copy.deepcopy(note)
        copied["start_beats"] = _round_beats(new_start)
        copied["length_beats"] = _round_beats(new_len)
        copied["velocity"] = new_vel
        out.append(copied)

    return _sort_notes(out)


def quantize(
    notes: Sequence[dict[str, Any]],
    grid_beats: float = 0.25,
    *,
    strength: float = 1.0,
    quantize_length: bool = False,
    scale: str | Sequence[int] | None = None,
    root: str | int | None = None,
) -> list[dict[str, Any]]:
    """Snap note starts (and optionally lengths) toward a beat grid, and optionally snap keys to a scale."""
    grid = _check_number(grid_beats, "grid_beats", low=0.001, high=16.0)
    strength_val = _check_number(strength, "strength", low=0.0, high=1.0)
    if not isinstance(quantize_length, bool):
        raise ValueError("quantize_length must be a boolean")
    pcs = _resolve_scale_pcs(scale, root)
    checked = _validate_notes(notes)
    if not checked:
        return []

    allowed_keys = [k for k in range(KEY_MIN, KEY_MAX + 1) if (k % 12) in pcs] if pcs is not None else None
    out: list[dict[str, Any]] = []
    for note in checked:
        orig_start = float(note["start_beats"])
        orig_len = float(note["length_beats"])
        orig_key = int(note["key"])

        snapped_start = round(orig_start / grid) * grid
        new_start = max(0.0, orig_start + strength_val * (snapped_start - orig_start))

        if quantize_length:
            snapped_len = max(grid, round(orig_len / grid) * grid)
            new_len = max(min(orig_len, 0.01), orig_len + strength_val * (snapped_len - orig_len))
        else:
            new_len = orig_len

        new_key = (
            min(allowed_keys, key=lambda k: (abs(k - orig_key), k))
            if allowed_keys is not None
            else orig_key
        )

        copied = copy.deepcopy(note)
        copied["start_beats"] = _round_beats(new_start)
        copied["length_beats"] = _round_beats(new_len)
        copied["key"] = new_key
        out.append(copied)

    return _sort_notes(out)


TRANSFORMS = {"arpeggiate": arpeggiate, "strum": strum, "humanize": humanize, "quantize": quantize}


def apply_transforms(notes: list[dict[str, Any]], steps: Any, beat_ticks: int) -> list[dict[str, Any]]:
    """Run ``steps`` ([{"do": "strum", ...arguments}]) in order, then place every note on whole ticks, as a project needs."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise ValueError("transform must be a list of 1..8 steps")
    result = [{"velocity": 100, **note} if isinstance(note, dict) else note for note in notes]
    if any(isinstance(note, dict) and note.get("velocity") == 0 for note in result):
        raise ValueError("a note has velocity 0; leave it out, or use mute")
    for position, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("do"), str) or step["do"] not in TRANSFORMS:
            raise ValueError(f"transform[{position}]: an object with do = one of {sorted(TRANSFORMS)}")
        try:
            result = TRANSFORMS[step["do"]](result, **{key: value for key, value in step.items() if key != "do"})
        except TypeError as exc:
            raise ValueError(f"transform[{position}]: {step['do']} does not take these arguments: "
                             f"{sorted(set(step) - {'do'})}") from exc
        except OverflowError as exc:
            raise ValueError(f"transform[{position}]: a position or length is too large") from exc
    for note in result:
        note["start_beats"] = round(note["start_beats"] * beat_ticks) / beat_ticks
        note["length_beats"] = max(1, round(note["length_beats"] * beat_ticks)) / beat_ticks
        note["velocity"] = max(1, min(127, note["velocity"]))
    return result
