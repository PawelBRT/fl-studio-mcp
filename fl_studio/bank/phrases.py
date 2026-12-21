"""Test phrases of the sound bank: the same short phrase for every candidate of a role, so the owner compares timbre.

Data, not logic: each phrase has an id, the roles it serves, a kind, its length in bars and a note list in the
MusicPlan note format (``start_beats``, ``length_beats``, ``key``, ``velocity``; 4/4, every value a whole number
of ticks at the template's PPQ 96). ``describes`` says in one line what the phrase is meant to reveal. A drum
phrase plays on key 60 (the template's drum key). Pitched phrases use MIDI numbers (C4 = 60, so 33 = A1,
45 = A2). The notes are the same on every template tempo; the audition takes tempo and PPQ from the template.
"""
from __future__ import annotations

DRUM_KEY = 60
BAR_BEATS = 4.0


def _n(start: float, length: float, key: int, velocity: int) -> dict:
    return {"start_beats": float(start), "length_beats": float(length), "key": key, "velocity": velocity}


def _kick() -> list[dict]:
    accents = (127, 100, 112, 100)  # one accent pattern: strong downbeat, medium third beat
    notes = [_n(bar * 4 + beat, 0.5, DRUM_KEY, accents[beat]) for bar in range(2) for beat in range(4)]
    notes[6] = _n(6, 0.5, DRUM_KEY, 120)  # bar 2, beat 3 a little stronger
    return notes


def _clap_snare() -> list[dict]:
    notes = [_n(bar * 4 + beat, 0.5, DRUM_KEY, 110) for bar in range(2) for beat in (1, 3)]
    notes.append(_n(7.75, 0.25, DRUM_KEY, 45))  # one ghost note just before the downbeat
    return sorted(notes, key=lambda n: n["start_beats"])


def _hat() -> list[dict]:
    eighth = (100, 62, 86, 62, 100, 62, 86, 62)
    notes = [_n(i * 0.5, 0.25, DRUM_KEY, eighth[i]) for i in range(8)]  # bar 1: 8ths with accents
    sixteenth = (100, 50, 76, 50)
    notes += [_n(4 + i * 0.25, 0.125, DRUM_KEY, sixteenth[i % 4]) for i in range(14)]  # bar 2: 16ths up to 7.25
    notes.append(_n(7.5, 0.5, DRUM_KEY, 112))  # one open-length note at the end of bar 2
    return notes


def _bass() -> list[dict]:
    root, octave = 33, 45  # A1, A2
    notes = []
    for beat in range(4):  # bar 1: root on the beat (short), octave on the off-beat (shorter)
        notes += [_n(beat, 0.5, root, 112), _n(beat + 0.5, 0.25, octave, 90)]
    notes += [_n(4, 3.0, root, 110), _n(7, 1.0, octave, 100)]  # bar 2: one long and one medium note
    for beat in range(4):  # bar 3: the bar 1 pattern again
        notes += [_n(8 + beat, 0.5, root, 112), _n(8.5 + beat, 0.25, octave, 90)]
    notes += [_n(12, 2.0625, root, 108), _n(14, 2.0, 36, 108)]  # bar 4: legato pair (6 ticks overlap, no slide)
    return notes


def _lead_pluck() -> list[dict]:
    motif = [(0, 0.25, 69, 105), (0.5, 0.25, 69, 80), (1, 0.5, 72, 100), (1.5, 0.25, 76, 100), (2, 0.75, 81, 112),
             (3, 0.25, 76, 90), (3.25, 0.25, 76, 70), (3.5, 0.5, 72, 100),  # repeated 76: transient judgement
             (4, 0.25, 57, 105), (4.5, 0.25, 57, 80), (5, 0.5, 60, 100), (5.5, 0.25, 64, 100), (6, 0.75, 69, 112),
             (7, 0.25, 64, 90), (7.25, 0.25, 64, 70), (7.5, 0.5, 60, 100)]  # the same shape an octave and a half lower
    return [_n(*item) for item in motif]


def _pad_stab() -> list[dict]:
    triad = (57, 60, 64)  # A minor
    notes = [_n(0, 8.0, key, 90) for key in triad]  # sustained for two bars
    for start in (8.0, 10.5, 13.0):  # then three short stabs
        notes += [_n(start, 0.25, key, 105) for key in triad]
    return notes


def _phrase(phrase_id: str, roles: list[str], kind: str, bars: int, notes: list[dict], describes: str) -> dict:
    return {"id": phrase_id, "roles": roles, "kind": kind, "bars": bars, "notes": notes, "describes": describes}


PHRASES: dict[str, dict] = {item["id"]: item for item in (
    _phrase("kick-4x4-2bar", ["kick"], "drum", 2, _kick(),
            "Four on the floor with one accent pattern: attack, body and tail of a kick against its neighbours."),
    _phrase("clap-snare-2-4", ["clap", "snare"], "drum", 2, _clap_snare(),
            "Hits on beats 2 and 4 plus one quiet ghost note: snap, tail length and how velocity changes the hit."),
    _phrase("hat-8-16-open", ["hat"], "drum", 2, _hat(),
            "8ths with velocity accents, then 16ths and one open-length note: brightness, decay and choke feel."),
    _phrase("bass-a1-a2", ["bass"], "pitched", 4, _bass(),
            "Root and octave across A1-A2 with short and long notes and a legato pair: weight, sustain, note ends."),
    _phrase("lead-pluck-motif", ["lead", "pluck"], "pitched", 2, _lead_pluck(),
            "A short motif over two octaves with repeated notes: transient, pitch tracking, note-to-note consistency."),
    _phrase("pad-stab-triad", ["pad", "stab"], "pitched", 4, _pad_stab(),
            "One sustained A minor triad for two bars, then three short stabs: sustain, release and chord clarity."),
)}


def get(phrase_id: str) -> dict | None:
    return PHRASES.get(phrase_id)


def for_role(role: str) -> dict | None:
    """The phrase that serves a role (the first one that lists it), or None."""
    return next((item for item in PHRASES.values() if role in item["roles"]), None)


def check(phrase: dict, ppq: int = 96, beats_per_bar: float = BAR_BEATS) -> list[str]:
    """Problems of a phrase: notes off the tick grid, past its end, overlapping on one key, bad keys or velocities."""
    problems = []
    end = phrase["bars"] * beats_per_bar
    by_key: dict[int, list[tuple[float, float]]] = {}
    for position, note in enumerate(phrase["notes"]):
        start, length, key, velocity = (note[name] for name in ("start_beats", "length_beats", "key", "velocity"))
        for label, value in (("start_beats", start), ("length_beats", length)):
            if abs(value * ppq - round(value * ppq)) > 1e-9:
                problems.append(f"notes[{position}].{label}={value} is not a whole number of ticks at PPQ {ppq}")
        if start < 0 or length <= 0 or start + length > end + 1e-9:
            problems.append(f"notes[{position}] lies outside bars 1..{phrase['bars']}")
        if not 0 <= key <= 127 or not 1 <= velocity <= 127:
            problems.append(f"notes[{position}] has key {key} or velocity {velocity} out of range")
        if phrase["kind"] == "drum" and key != DRUM_KEY:
            problems.append(f"notes[{position}]: a drum phrase plays key {DRUM_KEY}, not {key}")
        by_key.setdefault(key, []).append((start, start + length))
    for key, spans in by_key.items():
        spans.sort()
        for (_, first_end), (second_start, _) in zip(spans, spans[1:]):
            if second_start < first_end - 1e-9:
                problems.append(f"key {key}: a note starts at {second_start} before the previous one ends at {first_end}")
    return problems
