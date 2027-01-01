"""One short motif developed into several phrases, for the owner to choose from by ear.

General music theory only (repetition with one change, sequence, mirror, echo, open and closed endings, notes that belong
to the chord under them). The motif stays recognisable: its first statement is never touched. Every way of developing is tried
with many shifts and chord orders; plain costs leave the few that hang together, and versions that differ from each other are
kept. The costs find mistakes, not beauty: which version is good is decided by listening, and those choices are remembered.
"""
from __future__ import annotations

import itertools
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

from . import chords as chord_tools
from .plan import MODES, TONICS

FOLDER = ("projects", "_motifs")
CHOICES = "choices.jsonl"
MAX_NOTES = 48
MAX_VERSIONS = 8
# (operation, shifts in scale steps to try) for the four quarters of the phrase
FORMS: dict[str, tuple[str, tuple[tuple[str, tuple[int, ...]], ...]]] = {
    "question": ("the motif asks, comes back and answers", (("same", (0,)), ("open", (0, 1, -1)), ("same", (0,)), ("close", (0,)))),
    "climb": ("the same rhythm climbs, then comes home", (("same", (0,)), ("same", (1, 2)), ("same", (2, 3, 4)), ("close", (0, 1)))),
    "fall": ("the same rhythm sinks step by step", (("same", (0,)), ("same", (-1, -2)), ("same", (-2, -3, -4)), ("close", (0, -1)))),
    "mirror": ("where the motif went up it now goes down", (("same", (0,)), ("mirror", (-1, 0, 1, 2, 3)), ("same", (0, 1, 2)), ("close", (0,)))),
    "echo": ("the end of the motif answers like an echo", (("same", (0,)), ("echo", (0, 2, 4, 7)), ("same", (1, 2, 3)), ("close", (0,)))),
    "broken_up": ("the first notes of the motif are repeated and pushed higher", (("same", (0,)), ("open", (0, 1, 2)), ("head", (1, 2, 3)), ("close", (0,)))),
    "stretched": ("long notes in the middle let it breathe", (("same", (0,)), ("same", (1, 2, -1, -2)), ("long", (0, 2, 3, 4)), ("close", (0,)))),
    "backwards": ("the pitches return in reverse order", (("same", (0,)), ("reverse", (-1, 0, 1, 2)), ("same", (1, 2, 3)), ("close", (0,)))),
    "pushed": ("the repeat comes half a beat earlier", (("same", (0,)), ("early", (0, 1, -1)), ("same", (1, 2, 3)), ("close", (0,)))),
    "sparse": ("fewer notes each time, more room", (("same", (0,)), ("thin", (0, 1, 2)), ("same", (0, 1, 2)), ("thin_close", (0,)))),
}
# common orders of chords, as scale steps counted from 0
ORDERS = {"minor": ((0, 5, 2, 6), (0, 5, 3, 4), (0, 3, 5, 4), (0, 2, 5, 6), (0, 6, 5, 6), (0, 0, 5, 6)),
          "major": ((0, 4, 5, 3), (0, 5, 3, 4), (0, 3, 5, 4), (0, 2, 3, 4), (0, 0, 3, 4))}


class MotifError(ValueError):
    """``code`` is the public error name."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _bad(message: str) -> MotifError:
    return MotifError("INVALID_ARGUMENT", message)


# ------------------------------------------------------------------ reading the motif

def _line(notes: object) -> tuple[list[dict], bool]:
    """The motif as one voice from its first bar on; where several notes start together the highest one is the tune."""
    if not isinstance(notes, list) or not 2 <= len(notes) <= 512:
        raise _bad("notes: a motif has 2 or more notes {start_beats, length_beats, key, velocity?}")
    rows: dict[float, dict] = {}
    for at, note in enumerate(notes):
        try:
            start, length, key, velocity = float(note["start_beats"]), float(note["length_beats"]), note["key"], note.get("velocity", 100)
        except (TypeError, KeyError, ValueError, AttributeError):
            raise _bad(f"notes[{at}] must be {{start_beats, length_beats, key, velocity?}}") from None
        if not (math.isfinite(start) and math.isfinite(length) and 0 <= start <= 4096 and 0 < length <= 4096) or type(key) is not int or not 0 <= key <= 127 \
                or type(velocity) is not int or not 1 <= velocity <= 127:
            raise _bad(f"notes[{at}]: start 0 or more, length above 0, key 0 to 127, velocity 1 to 127")
        start = round(start * 96) / 96
        if start not in rows or key > rows[start]["key"]:
            rows[start] = {"start": start, "length": max(1 / 96, round(length * 96) / 96), "key": key, "velocity": velocity}
    line = [rows[start] for start in sorted(rows)]
    if not 2 <= len(line) <= MAX_NOTES:
        raise _bad(f"a motif has 2 to {MAX_NOTES} notes one after another; give the short idea, not the whole part")
    for note, after in zip(line, line[1:]):
        note["length"] = min(note["length"], after["start"] - note["start"])
    return line, len(line) < len(notes)


def guess_key(line: list[dict]) -> dict:
    """The major or minor key that holds most of the motif, with its tonic and fifth where it rests. A guess, and said to be one."""
    def fit(tonic: int, mode: str) -> float:
        total = 0.0
        for at, note in enumerate(line):
            step = (note["key"] - tonic) % 12
            weight = note["length"] + (0.5 if at in (0, len(line) - 1) else 0)
            total += weight * ({0: 1.6, 7: 1.25, 3: 1.1, 4: 1.1}.get(step, 1.0) if step in MODES[mode] else -2.0)
        return total + (1.5 if (line[0]["key"] - tonic) % 12 == 0 else 0) + (0.3 if mode == "minor" else 0)
    names = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
    tonic, mode = max(((tonic, mode) for tonic in range(12) for mode in ("minor", "major")), key=lambda row: fit(*row))
    return {"tonic": names[tonic], "mode": mode}


class Scale:
    def __init__(self, key: dict):
        try:
            self.tonic, self.mode, _ = chord_tools._scale(key)
        except (ValueError, TypeError) as exc:
            raise _bad(str(exc)) from None
        self.steps = MODES[self.mode]
        self.size = len(self.steps)

    def degree(self, key: int) -> tuple[int, int]:
        """(step counted through all octaves, semitones above it)."""
        octave, rest = divmod(key - self.tonic, 12)
        at = max(i for i, step in enumerate(self.steps) if step <= rest)
        return octave * self.size + at, rest - self.steps[at]

    def key(self, degree: int, extra: int = 0) -> int:
        octave, at = divmod(degree, self.size)
        return self.tonic + 12 * octave + self.steps[at] + extra

    def triad(self, step: int) -> tuple[int, frozenset[int]]:
        root = self.key(step) % 12
        return root, frozenset(self.key(step + up) % 12 for up in (0, 2, 4))


# ------------------------------------------------------------------ the operations on one quarter

def _operate(name: str, unit: list[dict], shift: int, beats: float) -> list[dict]:
    rows = [dict(note) for note in unit]
    if name == "mirror":
        pivot = rows[0]["degree"]
        for row in rows:
            row["degree"], row["extra"] = 2 * pivot - row["degree"], 0
    elif name == "reverse":
        pitches = [(row["degree"], row["extra"]) for row in rows][::-1]
        for row, (degree, extra) in zip(rows, pitches):
            row["degree"], row["extra"] = degree, extra
    elif name == "head":                                     # the first half, twice, the second time a step higher
        half = beats / 2
        first = [row for row in rows if row["start"] < half]
        for row in first:
            row["length"] = min(row["length"], half - row["start"])
        rows = first + [{**row, "start": row["start"] + half, "degree": row["degree"] + 1} for row in first]
    elif name == "echo":                                     # silence, then the last notes, quieter
        tail = [row for row in rows if row["start"] >= beats / 2] or rows[-2:]
        rows = [{**row, "velocity": max(1, round(row["velocity"] * 0.72))} for row in tail]
    elif name == "long":                                     # the notes that carry the motif, held
        strong = sorted(rows, key=lambda row: (-row["length"], row["start"] % 1 != 0, row["start"]))[:max(2, round(len(rows) / 3))]
        rows = sorted(strong, key=lambda row: row["start"])
        for row, end in zip(rows, [row["start"] for row in rows[1:]] + [beats]):
            row["length"] = end - row["start"]
    elif name == "early":                                    # everything after the first note half a beat sooner, where there is room
        for before, row in zip(rows, rows[1:]):
            if row["start"] - 0.5 >= before["start"] + 0.25:
                row["start"] -= 0.5
                before["length"] = min(before["length"], row["start"] - before["start"])
    elif name in ("thin", "thin_close"):
        kept = [row for at, row in enumerate(rows) if at in (0, len(rows) - 1) or row["start"] % 1 == 0 or row["length"] >= 1]
        rows = kept if len(kept) < len(rows) else rows[::2]
    for row in rows:
        row["degree"] += shift
    return rows


def _nearest(scale: Scale, row: dict, wanted: frozenset[int], reach: int) -> tuple[int, int] | None:
    """The closest scale step whose pitch is wanted; a tie goes down, like most resolutions."""
    for away in sorted(range(-reach, reach + 1), key=lambda step: (abs(step), step)):
        if scale.key(row["degree"] + away) % 12 in wanted:
            return row["degree"] + away, abs(away)
    return None


def _build(motif: list[dict], form: str, shifts: tuple[int, ...], scale: Scale, chords: list[tuple[int, frozenset[int]]], unit: float,
           per_chord: float) -> tuple[list[dict], float]:
    """The phrase and what it costs so far (pitches that had to move)."""
    phrase, cost = [], 0.0
    for quarter, ((name, _), shift) in enumerate(zip(FORMS[form][1], shifts)):
        rows = _operate(name, motif, shift, unit)
        if quarter:
            for row in rows:
                row["moved"] = 0
                chord = chords[int((quarter * unit + row["start"]) // per_chord)][1]
                important = row["length"] >= 1 or (row["start"] % 1 == 0 and row["length"] >= 0.5)
                if important and scale.key(row["degree"], row["extra"]) % 12 not in chord:
                    found = _nearest(scale, row, chord, 1)
                    if found:
                        row["degree"], row["extra"], row["moved"] = found[0], 0, found[1]
                        cost += 0.5
            last = rows[-1]
            if quarter in (1, 3):
                chord = chords[int((quarter * unit + last["start"]) // per_chord)][1]
                home = scale.tonic % 12
                wanted = frozenset({home}) if quarter == 3 and home in chord else chord - {home} or chord
                if name in ("open", "close", "thin_close") or quarter == 3:
                    found = _nearest(scale, last, wanted, 3)
                    if found:
                        cost += 0.3 * max(0, found[1] - 1)
                        last["degree"], last["extra"] = found[0], 0
                    last["length"] = max(last["length"], min(2.0, unit - last["start"]))
        phrase += [{**row, "start": row["start"] + quarter * unit, "key": scale.key(row["degree"], row["extra"]), "quarter": quarter} for row in rows]
    return phrase, cost


# ------------------------------------------------------------------ what speaks against a phrase

def _cost(phrase: list[dict], chords: list[tuple[int, frozenset[int]]], per_chord: float, motif_span: int, motif_same: float) -> float:
    keys = [row["key"] for row in phrase]
    cost = 0.0
    for row in phrase:                                       # against every chord it sounds over: long notes hurt, passing ones do not
        end = row["start"] + row["length"]
        for at in range(int(row["start"] // per_chord), min(len(chords), math.ceil(end / per_chord - 1e-6))):
            chord, held = chords[at][1], min(end, (at + 1) * per_chord) - max(row["start"], at * per_chord)
            if row["key"] % 12 not in chord and held >= 0.5:
                rubs = any((row["key"] - pitch) % 12 in (1, 11) for pitch in chord)
                cost += min(held, 2) * (1.6 if rubs else 0.5) * (1.4 if row["start"] % 1 == 0 else 1)
    cost *= 0.6 * len(chords) * per_chord / max(1.0, sum(row["length"] for row in phrase))         # few notes are not better notes
    moves = [b - a for a, b in zip(keys, keys[1:])]
    for at, move in enumerate(moves):
        joint = phrase[at]["quarter"] != phrase[at + 1]["quarter"]
        cost += max(0, abs(move) - (7 if joint else 12)) * 0.35
        if abs(move) >= 5 and at + 1 < len(moves) and move * moves[at + 1] > 0 and abs(moves[at + 1]) >= 5:
            cost += 0.8                                      # two leaps the same way
    span = max(keys) - min(keys)
    cost += max(0, span - max(16, motif_span + 7)) * 0.5 + max(0, min(7, motif_span + 3) - span) * 0.4
    cost += max(0.0, sum(move == 0 for move in moves) / len(moves) - motif_same - 0.1) * 6
    peak = max(keys)
    tops = [row for row in phrase if row["key"] == peak]
    if len({row["quarter"] for row in tops}) > 1:
        cost += 0.7                                          # the highest note is reached once
    elif tops[0]["quarter"] == 0:
        cost += 0.5
    if peak > 100 or min(keys) < 36:
        cost += 8
    return cost


def _facts(phrase: list[dict], beats: float) -> dict:
    keys = [row["key"] for row in phrase]
    moves = [b - a for a, b in zip(keys, keys[1:])]
    return {"notes": len(phrase), "different_pitches": len(set(keys)), "range_semitones": max(keys) - min(keys),
            "leaps_percent": round(100 * sum(abs(move) >= 5 for move in moves) / len(moves)), "same_note_again_percent": round(100 * sum(move == 0 for move in moves) / len(moves)),
            "silence_percent": round(100 * max(0.0, 1 - sum(row["length"] for row in phrase) / beats)), "highest_in_quarter": 1 + max(phrase, key=lambda row: row["key"])["quarter"]}


def _apart(a: list[dict], b: list[dict], beats: float) -> float:
    """0 = the same tune, 1 = nothing in common, compared on every half beat."""
    def sample(phrase: list[dict]) -> list[int | None]:
        out: list[int | None] = [None] * round(beats * 2)
        for row in phrase:
            for at in range(math.ceil(row["start"] * 2 - 1e-6), math.ceil((row["start"] + row["length"]) * 2 - 1e-6)):
                if at < len(out):
                    out[at] = row["key"]
        return out
    pairs = [(x, y) for x, y in zip(sample(a), sample(b)) if x is not None or y is not None]
    return sum(x != y for x, y in pairs) / max(1, len(pairs))


# ------------------------------------------------------------------ the owner's earlier choices

def answers(root: Path) -> list[dict]:
    rows = []
    try:
        text = root.joinpath(*FOLDER, CHOICES).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("keep"), list) and isinstance(row.get("reject"), list):
            rows.append(row)
    return rows


def leaning(root: Path) -> dict[str, float]:
    """Per way of developing: minus = kept more often, plus = rejected more often. A few choices move it only a little."""
    kept: dict[str, int] = {}
    seen: dict[str, int] = {}
    for row in answers(root):
        for name, value in (("keep", 1), ("reject", 0)):
            for form in row[name]:
                if form in FORMS:
                    kept[form] = kept.get(form, 0) + value
                    seen[form] = seen.get(form, 0) + 1
    return {form: round(3 * (0.5 - (kept[form] + 1) / (seen[form] + 2)), 2) for form in seen}


# ------------------------------------------------------------------ develop

def _chord_rows(names: list, beats: float, per_chord: float | None, bar: float) -> tuple[list[tuple[int, frozenset[int]]], list[str], list[int], float]:
    try:
        parsed = [chord_tools.parse(name) for name in names]
    except ValueError as exc:
        raise _bad(str(exc)) from None
    each = per_chord or max(bar, beats / len(parsed) if (beats / len(parsed)) % bar == 0 else bar)
    count = math.ceil(beats / each)
    if each <= 0 or count > 64:
        raise _bad("beats_per_chord gives more than 64 chords in the phrase")
    order = [at % len(parsed) for at in range(count)]
    return [(parsed[at][0], frozenset(parsed[at][1])) for at in order], [names[at].strip() for at in order], [parsed[at][2] for at in order], each


def _own_chords(scale: Scale, bar: float, bars: int) -> list[tuple[list, list[str], list[int], float]]:
    """Common orders of chords in the key, one per quarter; the last bar comes home."""
    names = chord_tools.FLATS if scale.tonic in (0, 1, 3, 5, 7, 8, 10) else chord_tools.SHARPS
    out = []
    quarter = max(1, bars // 4)
    for order in ORDERS["major" if 4 in scale.steps and 3 not in scale.steps else "minor"]:
        steps = [step for step in order for _ in range(quarter)]
        if quarter > 1:
            steps[-1] = 0
        rows, labels = [], []
        for step in steps:
            root, triad = scale.triad(step)
            size = {(tone - root) % 12 for tone in triad}
            label = {frozenset((0, 4, 7)): "", frozenset((0, 3, 7)): "m", frozenset((0, 3, 6)): "dim", frozenset((0, 4, 8)): "aug"}.get(frozenset(size))
            if label is None:
                break
            rows.append((root, triad))
            labels.append(names[root] + label)
        else:
            out.append((rows, labels, [root for root, _ in rows], bar))
    return out


def develop(notes: object, *, bpm: float = 128, bars: int | None = None, beats_per_bar: float = 4, key: dict | None = None, chords: list | None = None,
            beats_per_chord: float | None = None, versions: int = 4, forms: list | None = None, lean: dict[str, float] | None = None,
            skip: list[list[dict]] | None = None) -> dict:
    """``versions`` phrases made of the motif, as different from each other as the material allows. Same input, same result."""
    line, reduced = _line(notes)
    offset = math.floor(line[0]["start"] / beats_per_bar) * beats_per_bar
    for row in line:
        row["start"] -= offset
    end = line[-1]["start"] + line[-1]["length"]
    own = next((size for size in (1, 2, 4) if end <= size * beats_per_bar + 0.13), 4 if line[-1]["start"] < 4 * beats_per_bar else None)
    if own is None:
        raise _bad("the motif is longer than 4 bars; give the short idea (1, 2 or 4 bars)")
    total = bars or max(8, min(16, own * 4))
    if total not in (4, 8, 16) or total < own * 4:
        raise _bad("bars is 4, 8 or 16 and at least four times as long as the motif")
    guessed = key is None
    key = key or guess_key(line)
    scale = Scale(key)
    unit, beats = total / 4 * beats_per_bar, total * beats_per_bar
    source = []
    size = own * beats_per_bar
    for row in line:
        degree, extra = scale.degree(row["key"])
        source.append({"start": row["start"], "length": min(row["length"], size - row["start"]), "velocity": row["velocity"], "degree": degree, "extra": extra})
    motif = [{**row, "start": row["start"] + turn * size} for turn in range(round(unit / size)) for row in source]
    if unit > size:                                          # said twice in a row: the second time one note is different, the last
        up = (motif[-1]["degree"], motif[-1]["extra"]) >= (motif[-2]["degree"], motif[-2]["extra"])
        motif[-1].update(degree=motif[-1]["degree"] + (-1 if up else 1), extra=0)
    span = max(row["key"] for row in line) - min(row["key"] for row in line)
    same = sum(a["key"] == b["key"] for a, b in zip(line, line[1:])) / (len(line) - 1)
    harmonies = [_chord_rows(chords, beats, beats_per_chord, beats_per_bar)] if chords else _own_chords(scale, beats_per_bar, total)
    if not harmonies:
        raise _bad("no common chord order fits this mode; give chords")
    unknown = [form for form in forms or () if form not in FORMS]
    if unknown:
        raise _bad(f"unknown form {str(unknown[0])[:40]!r}; forms: {', '.join(FORMS)}")
    pool = []
    for form in dict.fromkeys(forms or FORMS):
        best = []
        for shifts in itertools.product(*(options for _, options in FORMS[form][1])):
            for at, (rows, _, _, per) in enumerate(harmonies):
                phrase, cost = _build(motif, form, shifts, scale, rows, unit, per)
                if not all(12 <= row["key"] <= 120 for row in phrase):
                    continue
                best.append((round(cost + _cost(phrase, rows, per, span, same) + (lean or {}).get(form, 0), 3), form, shifts, at, phrase))
        pool += sorted(best, key=lambda row: row[:4])[:12]
    pool = [row for row in sorted(pool, key=lambda row: row[:4]) if all(_apart(row[4], old, beats) > 0.02 for old in skip or ())]
    if not pool and not skip:
        raise _bad("the motif lies too high or too low to be developed; move it by an octave")
    chosen: list[tuple] = []
    while pool and len(chosen) < versions:                   # good first, then good and different
        def worth(row: tuple) -> tuple:
            near = min((_apart(row[4], other[4], beats) for other in chosen), default=1.0)
            return row[0] + 4 * (1 - near) + 2.5 * any(row[1] == other[1] for other in chosen), row[:4]
        row = min(pool, key=worth)
        pool.remove(row)
        if not chosen or min(_apart(row[4], other[4], beats) for other in chosen) > 0.05:
            chosen.append(row)
    if not chosen:
        raise MotifError("NOTHING_NEW", "every version of these forms was already made; leave out like, or give other forms or chords")
    out = []
    for number, (cost, form, shifts, at, phrase) in enumerate(chosen, 1):
        _, labels, basses, per = harmonies[at]
        clean = []
        for row, after in zip(phrase, [*phrase[1:], None]):
            stop = after["start"] if after else beats
            clean.append({"start_beats": round(row["start"], 4), "length_beats": round(max(1 / 96, min(row["length"], stop - row["start"])), 4), "key": row["key"],
                          "velocity": row["velocity"]})
        out.append({"version": number, "form": form, "idea": FORMS[form][0], "shifts": list(shifts), "chords": labels, "beats_per_chord": per, "cost": cost, "notes": clean,
                    "bass": _bass_line(basses, per, beats), "facts": _facts(phrase, beats)})
    return {"key": key, "key_guessed": guessed, "bpm": bpm, "bars": total, "beats_per_bar": beats_per_bar, "motif_bars": own, "chords_from": "you" if chords else "common orders in the key",
            **({"top_notes_only": True} if reduced else {}), **({"last_note_shortened": True} if end > size + 1e-6 else {}), "motif": [{"start_beats": row["start"], "length_beats": row["length"], "key": row["key"], "velocity": row["velocity"]} for row in line],
            "versions": out, "musical_acceptance": "not_assessed"}


def _bass_line(pitches: list[int], per: float, beats: float) -> list[dict]:
    """The root under each chord, on the half beats between the kicks."""
    out, before, at = [], None, 0.5
    for number, pitch in enumerate(pitches):
        before = chord_tools._bass(pitch, before)
        while at < min(beats, (number + 1) * per):
            out.append({"start_beats": at, "length_beats": 0.4, "key": before, "velocity": 96})
            at += 1
    return out


# ------------------------------------------------------------------ files: MIDI, something to listen to, and the choice

def _write_sound(path: Path, audio, rate: int) -> Path:
    import soundfile as sf
    if "MP3" in sf.available_formats():
        sf.write(str(path.with_suffix(".mp3")), audio, rate, format="MP3")
        return path.with_suffix(".mp3")
    sf.write(str(path.with_suffix(".wav")), audio, rate, subtype="PCM_24")
    return path.with_suffix(".wav")


def write(result: dict, root: Path, folder_name: str) -> dict:
    """``projects/_motifs/<name>/`` with a MIDI file and a sound file per version, one sound file with all of them, and motif.json."""
    import numpy as np

    from .. import midi_files
    from . import motif_sound
    base = root.joinpath(*FOLDER)
    if not base.resolve().is_relative_to(root.resolve()):
        raise MotifError("PATH_OUTSIDE_WORKSPACE", "projects/_motifs resolves outside the workspace")
    base.mkdir(parents=True, exist_ok=True)
    for number in range(1, 100):
        folder = base / (folder_name if number == 1 else f"{folder_name}-{number}")
        try:
            folder.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise MotifError("OUTPUT_EXISTS", f"no free folder name for {folder_name}")
    bpm, meter = result["bpm"], (round(result["beats_per_bar"]), 4)
    beats = result["bars"] * result["beats_per_bar"]
    pieces, timeline, at = [], [], 0.0
    gap = np.zeros((round(motif_sound.RATE * 1.0), 2))
    own = result["motif_bars"] * result["beats_per_bar"]
    first = motif_sound.play(result["motif"], [], own, bpm, drums=False)
    for label, audio in (("your motif", first), *((f"version {row['version']}", None) for row in result["versions"])):
        if audio is None:
            row = result["versions"][len(timeline) - 1]
            audio = motif_sound.play(row["notes"], row["bass"], beats, bpm)
            stem = f"version-{row['version']}-{row['form']}"
            midi_files.write_midi(folder / f"{stem}.mid", row["notes"], bpm=bpm, time_signature=meter, track_name=stem)
            midi_files.write_midi(folder / f"{stem}-bass.mid", row["bass"], bpm=bpm, time_signature=meter, track_name=f"{stem} bass")
            row["midi"], row["bass_midi"] = f"{stem}.mid", f"{stem}-bass.mid"
            row["listen"] = _write_sound(folder / stem, audio, motif_sound.RATE).name
        timeline.append({"at": f"{int(at // 60)}:{int(at % 60):02d}", "what": label})
        pieces += [audio, gap]
        at += (len(audio) + len(gap)) / motif_sound.RATE
    everything = _write_sound(folder / "all-versions", np.concatenate(pieces[:-1]), motif_sound.RATE)
    result = {**result, "id": folder.name, "folder": folder.relative_to(root).as_posix(), "listen_to_all": everything.name, "timeline": timeline}
    (folder / "motif.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def load(root: Path, name: object) -> dict:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}", name):
        raise _bad("id is the id that develop returned")
    try:
        found = json.loads(root.joinpath(*FOLDER, name, "motif.json").read_text(encoding="utf-8"))
        if not isinstance(found["motif"], list) or not all(row["form"] in FORMS and isinstance(row["notes"], list) for row in found["versions"]):
            raise ValueError
        return found
    except (OSError, ValueError, KeyError, TypeError):
        raise MotifError("FILE_NOT_FOUND", f"no motif set {name!r} in {'/'.join(FOLDER)}") from None


def choose(root: Path, name: object, keep: list, reject: list, words: str, now: datetime | None = None) -> dict:
    """Remember what the owner kept and rejected after listening; the next motif starts from it."""
    versions = {row["version"]: row["form"] for row in load(root, name)["versions"]}
    if not keep and not reject:
        raise _bad("say which versions to keep or reject")
    for number in (*keep, *reject):
        if type(number) is not int or number not in versions:
            raise _bad(f"version {str(number)[:10]} is not in this set; versions: {', '.join(map(str, versions))}")
    if set(keep) & set(reject):
        raise _bad("a version cannot be both kept and rejected")
    row = {"at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"), "id": name, "keep": [versions[n] for n in dict.fromkeys(keep)],
           "reject": [versions[n] for n in dict.fromkeys(reject)], "versions_kept": list(dict.fromkeys(keep)), "words": words, "decided_by": "owner"}
    target = root.joinpath(*FOLDER, CHOICES)
    if not target.resolve().is_relative_to(root.resolve()):
        raise MotifError("PATH_OUTSIDE_WORKSPACE", "the file of choices lies outside the workspace")
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"remembered": row, "leaning": leaning(root), "choices_so_far": len(answers(root)),
            "next": "develop with like = {id, version} makes more in the direction of a kept version"}
