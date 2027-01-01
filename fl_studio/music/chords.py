"""Chord names to playable chords: close voicings in which every voice moves as little as possible, a calm bass, and what could come next.

General music theory only. It says how far the voices move and what lies outside the key, not whether a progression is good.
"""
from __future__ import annotations

import re

from .plan import MODES, TONICS

QUALITIES = {"": (0, 4, 7), "m": (0, 3, 7), "5": (0, 7), "6": (0, 4, 7, 9), "m6": (0, 3, 7, 9), "7": (0, 4, 7, 10), "maj7": (0, 4, 7, 11), "m7": (0, 3, 7, 10),
             "mmaj7": (0, 3, 7, 11), "9": (2, 4, 7, 10), "maj9": (2, 4, 7, 11), "m9": (2, 3, 7, 10), "add9": (0, 2, 4, 7), "madd9": (0, 2, 3, 7),
             "sus2": (0, 2, 7), "sus4": (0, 5, 7), "7sus4": (0, 5, 7, 10), "dim": (0, 3, 6), "dim7": (0, 3, 6, 9), "m7b5": (0, 3, 6, 10), "aug": (0, 4, 8),
             # bigger chords as the four notes a player takes: the bass has the root, the fifth goes first
             "add11": (0, 4, 5, 7), "madd11": (0, 3, 5, 7), "69": (2, 4, 7, 9), "m69": (2, 3, 7, 9), "m11": (3, 5, 7, 10), "m13": (2, 3, 9, 10), "m7b9": (1, 3, 7, 10),
             "m9b5": (2, 3, 6, 10), "mmaj9": (2, 3, 7, 11), "maj13": (2, 4, 9, 11), "maj7#11": (4, 6, 7, 11), "maj9#11": (2, 4, 6, 11), "maj7#5": (0, 4, 8, 11),
             "maj7sus2": (0, 2, 7, 11), "maj7sus4": (0, 5, 7, 11), "7sus2": (0, 2, 7, 10), "9sus4": (2, 5, 7, 10), "11": (2, 5, 7, 10), "13sus4": (2, 5, 9, 10), "13": (2, 4, 9, 10),
             "7b5": (0, 4, 6, 10), "7#5": (0, 4, 8, 10), "7b13": (0, 4, 8, 10), "9#5": (2, 4, 8, 10), "7b9": (1, 4, 7, 10), "7#9": (3, 4, 7, 10), "7#11": (4, 6, 7, 10), "9#11": (2, 4, 6, 10),
             "13#11": (4, 6, 9, 10), "13b9": (1, 4, 9, 10), "7b9b13": (1, 4, 8, 10), "7#9b13": (3, 4, 8, 10), "7alt": (3, 4, 8, 10)}
OTHER = (("6/9", "69"), (" ", ""), ("(", ""), (")", ""), (",", ""), ("min", "m"), ("M7", "maj7"), ("aug7", "7#5"), ("+7", "7#5"), ("°", "dim"), ("ø", "m7b5"))
NAME = re.compile(r"([A-G][#b]?)([^/]*)(?:/([A-G][#b]?))?")
SHARPS, FLATS = "C C# D D# E F F# G G# A A# B".split(), "C Db D Eb E F Gb G Ab A Bb B".split()
LETTERS = {**TONICS, "Cb": 11, "E#": 5, "Fb": 4, "B#": 0}
JUMP = 5                                    # semitones of the top voice or the bass that the ear notices as a step out of line
# (steps above the tonic, quality in minor, in major, what it does)
BORROWED = {"minor": ((0, "", "ends bright: the major tonic"), (7, "7", "strong pull back to the tonic"), (5, "", "brighter fourth step (dorian colour)"), (1, "maj7", "dark half step above the tonic")),
            "major": ((5, "m", "borrowed from minor, wistful"), (8, "", "borrowed from minor, lifts"), (10, "", "borrowed from minor, rock colour"), (4, "7", "pull to the sixth step"))}
WORK = {0: "home", 2: "leads away", 3: "colour of home", 4: "colour of home", 5: "leads away", 7: "wants to go home", 8: "colour, leads away", 9: "colour of home", 10: "leads away", 11: "wants to go home", 1: "tension"}


def parse(name: object) -> tuple[int, tuple[int, ...], int]:
    """(root, pitch classes, bass) of a chord name like Am7, F#maj7, Dsus4 or C/E."""
    said = name.strip() if isinstance(name, str) else ""
    for other, ours in OTHER:
        said = said.replace(other, ours)
    found = NAME.fullmatch(said)
    quality = found[2] if found else None
    if not found or quality not in QUALITIES or found[1] not in LETTERS or (found[3] or "C") not in LETTERS:
        raise ValueError(f"chord {str(name)[:20]!r}: write a root and one of {', '.join(q or '(major)' for q in QUALITIES)}, for example Am7, F#maj7, C/E")
    root = LETTERS[found[1]]
    return root, tuple((root + step) % 12 for step in QUALITIES[quality]), LETTERS[found[3]] if found[3] else root


def _rubs(keys: tuple[int, ...]) -> int:
    """Pairs of notes a semitone, or an octave and a semitone, apart."""
    return sum(b - a in (1, 13) for i, a in enumerate(keys) for b in keys[i + 1:])


def _voicings(classes: tuple[int, ...], low: int, high: int) -> list[tuple[int, ...]]:
    """Close positions inside the range; where two notes rub, the lower or the upper one goes to another octave. Only the calmest are kept."""
    out = set()
    for start in range(low, high + 1):
        if start % 12 in classes:
            close = tuple(sorted(start + (pitch - start) % 12 for pitch in set(classes)))
            for keys in (close, *(tuple(sorted((*close[:i], close[i] + 12, *close[i + 1:]))) for i in range(len(close)) if _rubs(close))):
                if keys[-1] <= high:
                    out.add(keys)
    calmest = min(map(_rubs, out))
    return sorted(keys for keys in out if _rubs(keys) == calmest)


def _distance(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    """Semitones all voices move together, each to the nearest note of the other chord."""
    return max(sum(min(abs(x - y) for y in b) for x in a), sum(min(abs(x - y) for y in a) for x in b))


def _next(classes: tuple[int, ...], before: tuple[int, ...] | None, center: int) -> tuple[int, ...]:
    middle = lambda keys: abs(sum(keys) / len(keys) - center)
    options = _voicings(classes, center - 12, center + 14)
    if before is None:
        return min(options, key=middle)
    return min(options, key=lambda keys: (_distance(before, keys) + 0.5 * abs(keys[-1] - before[-1]) + 0.35 * middle(keys), keys))


def _bass(pitch: int, before: int | None) -> int:
    options = [key for key in range(28, 52) if key % 12 == pitch]
    return min(options, key=lambda key: (abs(key - (38 if before is None else before)) + 0.2 * abs(key - 38), key))


def _scale(key: object) -> tuple[int, str, set[int]] | None:
    if key is None:
        return None
    if not isinstance(key, dict) or set(key) != {"tonic", "mode"} or key["tonic"] not in TONICS or key["mode"] not in MODES:
        raise ValueError(f"key is {{tonic, mode}}; modes: {', '.join(MODES)}")
    tonic = TONICS[key["tonic"]]
    return tonic, key["mode"], {(tonic + step) % 12 for step in MODES[key["mode"]]}


TICKS = 96                                  # per quarter note, as in FL
STYLES = ("pad", "keys", "broken")


def _spread(keys: list[int], bass: int) -> list[int]:
    """Open position: the second voice from the top drops an octave when it stays clear of the bass, so the hands are not in one lump."""
    if len(keys) > 3 and keys[-2] - 12 > max(bass + 6, 43):
        wide = sorted([*keys[:-2], keys[-2] - 12, keys[-1]])
        if _rubs(tuple(wide)) <= _rubs(tuple(keys)):
            return wide
    return list(keys)


def _passing(here: int, there: int, scale: set[int]) -> int | None:
    """A note of the scale strictly between two notes of the same voice, the one nearest to where it goes."""
    between = [key for key in range(min(here, there) + 1, max(here, there)) if key % 12 in scale]
    return min(between, key=lambda key: abs(key - there)) if between else None


def _add(notes: list[dict], start: float, end: float, key: int, velocity: float) -> None:
    first, last = round(start * TICKS), round(end * TICKS)
    if last - first >= 4:
        notes.append({"start_beats": first / TICKS, "length_beats": (last - first) / TICKS, "key": key, "velocity": round(127 * max(0.2, min(0.95, velocity)))})


def perform(rows: list[dict], style: str, beats: float, scale: set[int]) -> list[dict]:
    """Notes of a part that plays the chords as a player would, not as blocks: open position, voices one after another, a softer second
    touch, a passing note on the way to the next chord. pad: common notes stay down and only the moving voices change, one by one."""
    voices, notes = [_spread(row["keys"], row["bass"]) for row in rows], []
    if style == "pad":
        held: dict[int, float] = {}
        for index, keys in enumerate(voices):
            start = index * beats
            for key in [key for key in held if key not in keys]:
                _add(notes, held.pop(key), start, key, 0.55)
            for order, key in enumerate(key for key in keys if key not in held):
                held[key] = start + (min(0.25 * order, beats / 4) if index else 0.0)
        for key, start in held.items():
            _add(notes, start, len(voices) * beats, key, 0.55)
        return sorted(notes, key=lambda note: (note["start_beats"], note["key"]))
    for index, keys in enumerate(voices):
        start, end, last = index * beats, (index + 1) * beats, index == len(voices) - 1
        coming = voices[0 if last else index + 1]
        top, leaves = keys[-1], end
        step = _passing(top, coming[-1], scale)
        if step is None:                                        # the top stays or moves one step: a neighbour note above still gives it a turn
            step = next((key for key in range(top + 1, top + 4) if key % 12 in scale), None) if index % 2 else None
        if step is not None and step not in keys and beats >= 2:
            leaves = end - 0.5
            _add(notes, leaves, end, step, 0.5)
        if style == "keys":
            again = start + beats * 0.625
            for order, key in enumerate(keys):
                late, loud = 0.03 * order, 0.74 if key == top else 0.6 - 0.04 * (order % 2)
                inner = 0 < order < len(keys) - 1 and beats >= 2
                _add(notes, start + late, again - 0.05 if inner else (leaves if key == top else end - 0.1), key, loud)
                if inner:
                    _add(notes, again + 0.02 * order, end - 0.1, key, 0.42)
        else:
            grid = 0.5 if beats >= len(keys) * 0.5 + 0.5 else beats / (len(keys) + 1)
            for order, key in enumerate(keys):                  # up through the chord, every note stays down
                _add(notes, start + grid * order, leaves if key == top else end - 0.05, key, 0.62 + (0.1 if order == 0 else 0.06 if key == top else 0) - 0.03 * order)
    return sorted(notes, key=lambda note: (note["start_beats"], note["key"]))


def progression(names: object, key: object = None, center: int = 62, suggest: bool = False, style: str | None = None, beats_per_chord: float = 4) -> dict:
    if not isinstance(names, list) or not 1 <= len(names) <= 64:
        raise ValueError("chords is a list of 1 to 64 chord names")
    scale, rows, notes = _scale(key), [], []
    before = bass_before = None
    parsed = [parse(name) for name in names]
    for name, (_, classes, low) in zip(names, parsed):
        keys, bass = _next(classes, before, center), _bass(low, bass_before)
        row = {"chord": name.strip(), "keys": list(keys), "steps": "+".join(map(str, keys)), "bass": bass}
        if before is not None:
            row.update(moved=_distance(before, keys), common=len(set(before) & set(keys)), top=keys[-1] - before[-1])
            if abs(row["top"]) > JUMP or abs(bass - bass_before) > JUMP:
                notes.append(f"{name}: the {'top voice' if abs(row['top']) > JUMP else 'bass'} jumps more than {JUMP} semitones; it will stand out")
        if scale and {*classes, low} - scale[2]:
            row["outside_key"] = [(FLATS if "b" in name[:2] else SHARPS)[pitch] for pitch in sorted({*classes, low} - scale[2])]
        rows.append(row)
        before, bass_before = keys, bass
    out: dict = {"chords": rows, "back_to_start": _distance(before, tuple(rows[0]["keys"]))}
    if notes:
        out["notes"] = notes
    if suggest:
        if scale is None:
            raise ValueError("suggest needs key {tonic, mode}")
        out["next"] = _suggest(scale, parsed[-1], before, center, key["tonic"])
    if style is not None:
        if style not in STYLES or not 1 <= beats_per_chord <= 16:
            raise ValueError(f"style is one of {', '.join(STYLES)}, beats_per_chord 1 to 16")
        out["notes_for_part"] = perform(rows, style, float(beats_per_chord), scale[2] if scale else {pitch for _, classes, _ in parsed for pitch in classes})
    out["musical_acceptance"] = "not_assessed"
    return out


def _suggest(scale: tuple[int, str, set[int]], last: tuple, before: tuple[int, ...], center: int, tonic_name: str) -> list[dict]:
    tonic, mode, notes = scale
    minor = 3 in MODES[mode]
    spell = FLATS if "b" in tonic_name or (tonic_name, minor) in {("F", False), ("D", True), ("G", True), ("C", True), ("F", True)} else SHARPS
    found = {}
    for step in MODES[mode]:
        root = (tonic + step) % 12
        for quality in ("m7", "maj7", "7", "m7b5", "m", "", "dim"):
            if {(root + part) % 12 for part in QUALITIES[quality]} <= notes:
                found[spell[root] + quality] = WORK[step]
                if quality in ("m", "", "dim"):
                    break
    for step, quality, why in BORROWED["minor" if minor else "major"]:
        found.setdefault((FLATS if step in (1, 8, 10) else spell)[(tonic + step) % 12] + quality, f"outside the key: {why}")
    rows = []
    for name, why in found.items():
        root, classes, _ = parse(name)
        if (root, set(classes)) != (last[0], set(last[1])):
            keys = _next(classes, before, center)
            rows.append({"chord": name, "does": why, "steps": "+".join(map(str, keys)), "moved": _distance(before, keys), "common": len(set(before) & set(keys))})
    return sorted(rows, key=lambda row: (row["does"].startswith("outside"), row["moved"], row["chord"]))
