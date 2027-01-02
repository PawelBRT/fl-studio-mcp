"""Does a plan go in the direction the user asked for? Checked before anybody has to listen.

A *card* holds a few targets (tempo, drums, bass, layers, voices), each with its source:
``said`` by the user, ``counted`` from the notes of a plan, ``chapter`` (genre starting points) or ``measured`` in a recording.
Only what was said or counted can make a finding a must; a genre name may mean something else to the user, and a reading of a recording can be wrong
(a tempo above all: short loops with a broken beat were read a third too fast or too slow).
Nothing here says that music is good.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

from .. import knowledge
from . import steps

CHAPTER = "16-genre-starting-points.md"
TARGETS = ("bpm", "drums", "bass_notes", "bass_hold", "layers", "voices")
SURE = ("said", "counted")
FOUR = 0.77               # share of the beats with a kick: steady kicks measured 0.86-1.0, broken beats 0.26-0.67
CROWDED = 1.9             # average number of chord and melody parts at once: liked loops 1.0-1.8, loops called noise 2.0-2.8
HOLDS, WANDERS = 0.5, 0.35
MAX_BARS = 512


class CardError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _bad(message: str) -> CardError:
    return CardError("INVALID_ARGUMENT", message)


# ------------------------------------------------------------------ what a plan holds

def _family(role: str, pitched: bool, notes: list[dict]) -> str:
    if role.startswith("kick"):
        return "kick"
    if not pitched:
        return "drum"
    keys = sorted(note["key"] for note in notes)
    return "bass" if re.search(r"bass|sub", role) or keys[len(keys) // 2] < 46 else "harmony"


def features(plan: dict, beats: float = 4.0, pitched: set[str] | None = None) -> dict:
    """Counted from the notes as the arrangement plays them. ``pitched``: roles that play pitches; without it every role that uses more than one key."""
    try:
        parts = {part.get("id", part["role"]): part for part in plan["parts"] if part["notes"]}
        only = {part["role"]: name for name, part in parts.items()}
        kind = {name: _family(part["role"], part["role"] in pitched if pitched is not None else len({n["key"] for n in part["notes"]}) > 1, part["notes"])
                for name, part in parts.items()}
        bars = min(int(plan["bars"]), MAX_BARS)
        slots = math.ceil(bars * beats * 2)
        sounding: list[dict[str, set[int]]] = [{} for _ in range(slots)]
        kicks, kick_bars, bass = set(), set(), {}
        for section in plan["sections"]:
            name = section.get("part") or only.get(section.get("role"))
            if name not in parts:
                continue
            first, last = (section["bar_start"] - 1) * beats, min(section["bar_start"] - 1 + section["bars"], bars) * beats
            loop, at = parts[name]["pattern_bars"] * beats, (section["bar_start"] - 1) * beats
            if kind[name] == "kick":
                kick_bars.update(range(section["bar_start"] - 1, min(section["bar_start"] - 1 + section["bars"], bars)))
            while at < last:
                for note in parts[name]["notes"]:
                    start, end = at + note["start_beats"], min(at + note["start_beats"] + note["length_beats"], last)
                    if not first <= start < last:
                        continue
                    if kind[name] == "kick":
                        kicks.add(round(start, 2))
                    elif kind[name] == "bass":
                        bass[note["key"] % 12] = bass.get(note["key"] % 12, 0.0) + end - start
                    elif kind[name] == "harmony":
                        for slot in range(int(start * 2 + 1e-6), max(int(start * 2 + 1e-6) + 1, math.ceil(end * 2 - 1e-6))):
                            if slot < slots:
                                sounding[slot].setdefault(name, set()).add(note["key"])
                at += loop
    except (KeyError, TypeError, AttributeError, IndexError, ZeroDivisionError) as exc:
        raise CardError("INVALID_PLAN", f"the plan cannot be counted ({type(exc).__name__}: {exc}); run music_validate first") from None
    full = [slot for slot in sounding if slot]
    wanted = [bar * beats + beat for bar in sorted(kick_bars) for beat in range(int(beats))]
    out = {"bpm": plan.get("bpm"),
           "layers": round(sum(map(len, full)) / len(full), 1) if full else 0,
           "voices": round(sum(len(set().union(*slot.values())) for slot in full) / len(full), 1) if full else 0,
           "bass_notes": len(bass), "harmony_parts": sorted(name for name in parts if kind[name] == "harmony")}
    if wanted and kicks:
        hit = sum(any(round(beat + away / 100, 2) in kicks for away in range(-5, 6)) for beat in wanted)
        out["drums"] = "four" if hit / len(wanted) >= FOUR else "broken"
    if bass:
        out["bass_hold"] = round(max(bass.values()) / (sum(bass.values()) or 1), 2)
    return out


# ------------------------------------------------------------------ cards

def genres() -> dict[str, dict]:
    """The blocks of the chapter with genre starting points: {"house": plan, ...}."""
    path = knowledge.KB_DIR / CHAPTER
    if not path.is_file():
        return {}
    found = {}
    for section in path.read_text(encoding="utf-8").split("\n## ")[1:]:
        if "```groove\n" not in section:
            continue
        title, body = section.split("\n", 1)[0], section.split("```groove\n", 1)[1].split("```", 1)[0]
        rows = [[cell.strip() for cell in line.split("|")] for line in body.strip().splitlines()]
        head = dict(cell.split(" ", 1) for cell in rows[0])
        bars = int(head["bars"])
        parts = []
        for name, *text in (row for row in rows[1:] if row[0] not in ("sounds", "level")):
            role, *size = name.split()
            parts.append({"role": role, "pattern_bars": bars, "steps": text, **({"step_beats": float(size[0])} if size else {})})
        plan = {"bpm": float(head["tempo"]), "bars": bars, "parts": parts, "sections": [{"role": part["role"], "bar_start": 1, "bars": bars} for part in parts]}
        found[title.split(",")[0].strip().lower()] = plan
    return found


def _from(row: dict, source: str) -> dict:
    return {name: {"value": row[name], "source": source} for name in TARGETS if row.get(name) is not None}


def hear(path: Path, bpm: float | None = None) -> dict:
    """A few readings of a finished recording. The tempo is a proposal for the user to confirm."""
    import numpy as np
    from scipy.signal import stft

    from ..audio import audio
    from ..providers import analysis
    out: dict = {}
    if bpm is None:
        bpm = analysis.beat_grid(str(path), include_beats=False, root=Path(__file__).resolve().parents[2]).get("bpm")
        if bpm:
            out["bpm"] = round(float(bpm), 1)
    loaded = audio.load(str(path), max_seconds=180)
    sound, rate = loaded.samples, loaded.rate
    if len(sound) < rate * 4:
        raise CardError("TOO_SHORT", "the recording must last at least 4 seconds")
    if bpm:
        hop = 256
        freqs, times, spectrum = stft(sound, rate, nperseg=2048, noverlap=2048 - hop)
        low = np.abs(spectrum)[(freqs >= 35) & (freqs <= 110)].sum(0)
        if low.max() > 1e-6:
            rise, times, beat = np.maximum(0, np.diff(np.log1p(low / low.max() * 50))), times[1:], 60 / bpm
            fold = np.bincount((((times / beat) % 1) * 32).astype(int) % 32, weights=rise, minlength=32)
            phase = (int(np.argmax(np.convolve(np.r_[fold[-1], fold, fold[0]], np.ones(3), "valid"))) + 0.5) / 32 * beat
            peaks = np.array([rise[max(0, at - reach):at + reach + 1].max() for reach in (max(1, round(0.05 * rate / hop)),)
                              for at in (np.searchsorted(times, phase + n * beat) for n in range(int((times[-1] - phase) / beat)))])
            if len(peaks) and np.percentile(peaks, 90) > 0:
                out["drums"] = "four" if float((peaks > 0.35 * np.percentile(peaks, 90)).mean()) >= FOUR else "broken"
    size = 16384
    if len(sound) > size:
        freqs, _times, spectrum = stft(sound, rate, nperseg=size, noverlap=size * 3 // 4)
        band = (freqs >= 38) & (freqs <= 200)
        power, tones = np.abs(spectrum)[band], freqs[band]
        energy = power.sum(0)
        if energy.max() > 1e-6:
            pitch = np.round(69 + 12 * np.log2(tones[power.argmax(0)] / 440)).astype(int) % 12
            loud = energy > 0.25 * np.percentile(energy, 90)
            out["bass_hold"] = round(float(np.bincount(pitch[loud], minlength=12).max() / max(1, loud.sum())), 2)
    return out


def _said(targets: dict) -> dict:
    limits = {"bpm": (40, 300), "bass_notes": (1, 12), "layers": (1, 8), "voices": (1, 24)}
    for name, value in targets.items():
        if name == "drums":
            if value not in ("four", "broken"):
                raise _bad("targets.drums is four (a kick on every beat) or broken")
        elif name not in limits:
            raise _bad(f"targets has no {str(name)[:30]!r}; it holds {', '.join((*limits, 'drums'))}")
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not limits[name][0] <= value <= limits[name][1]:
            raise _bad(f"targets.{name} must be a number from {limits[name][0]} to {limits[name][1]}")
    return _from(targets, "said")


def card(*, audio: Path | None = None, genre: str | None = None, like: dict | None = None, targets: dict | None = None) -> dict:
    """One card; what the user said wins over a counted plan, that over a recording, that over the chapter. ``like``: features of a plan."""
    if audio is None and genre is None and like is None and not targets:
        raise _bad("reference needs one of: path (a recording of the user's choice), like (a plan that was accepted), genre, targets")
    out, notes = {}, []
    if genre is not None:
        known = genres()
        plan = known.get(genre.strip().lower())
        if plan is None:
            raise CardError("UNKNOWN_GENRE", f"no starting point for {genre[:40]!r}; there are: {', '.join(known)}. Use path or targets instead")
        out.update(_from(features(steps.expand(plan, 4.0)), "chapter"))
        notes.append("A genre name can mean something else to the user: ask for one track they have in mind and give it as path.")
    said = _said(targets or {})
    if audio is not None:
        heard = _from(hear(audio, targets.get("bpm") if targets else None), "measured")
        out, notes = heard, []                  # the chapter must not fill the gaps of a real reference
        if "bpm" in heard:
            notes.append(f"Tempo read from the recording: {heard['bpm']['value']} BPM. Ask the user to confirm it and give it as targets.bpm; such readings can be a third off.")
    if like is not None:
        out.update(_from(like, "counted"))
    out.update(said)
    if "bass_notes" in said:
        out.pop("bass_hold", None)
    return {"targets": out, "notes": notes}


# ------------------------------------------------------------------ plan against card

DRUMS = {"four": "a kick on every beat", "broken": "a broken beat"}


def compare(found: dict, wanted: dict) -> list[dict]:
    """Findings in a musician's words: what is different and what to try. ``must`` only for what the user said or an accepted plan holds."""
    rows = []

    def add(what: str, target: dict, text: str) -> None:
        rows.append({"what": what, "must": target["source"] in SURE, "source": target["source"], "say": text})
    targets = wanted["targets"]
    if (goal := targets.get("bpm")) and isinstance(found.get("bpm"), (int, float)) and found["bpm"] > 0:
        ratio = min((found["bpm"] * factor / goal["value"] for factor in ((1,) if goal["source"] == "said" else (0.5, 1, 2))), key=lambda value: abs(math.log(value)))
        if abs(ratio - 1) > 0.04:
            add("bpm", goal, f"The plan runs at {found['bpm']:g} BPM, the reference at {goal['value']:g}. Set the tempo first: drums and bass written for another tempo will not fit.")
    if (goal := targets.get("drums")) and "drums" in found and found["drums"] != goal["value"]:
        add("drums", goal, f"The drums play {DRUMS[found['drums']]}, the reference has {DRUMS[goal['value']]}. This decides the style more than the melody does.")
    if (goal := targets.get("bass_notes")) and found.get("bass_notes", 0) > goal["value"] + 1:
        add("bass", goal, f"The bass moves over {found['bass_notes']} notes, the reference uses {goal['value']:g}. Keep it on its main note and let the rhythm do the work.")
    elif (goal := targets.get("bass_hold")) and goal["value"] >= HOLDS and found.get("bass_hold", 1) < WANDERS:
        add("bass", goal, "The bass of the reference stays on one note most of the time, yours wanders. Hold the main note; change it only at the end of a phrase.")
    goal = targets.get("layers", {"value": 1, "source": "general"})
    if found.get("layers", 0) > max(CROWDED, goal["value"] + 0.75):
        add("layers", goal, f"On average {found['layers']:g} chord and melody parts sound at once ({', '.join(found['harmony_parts'])}). That easily becomes noise: "
                            "let one lead and the others answer in its gaps, or take one away.")
    if (goal := targets.get("voices")) and found.get("voices", 0) > max(4.5, goal["value"] * 1.75):
        add("voices", goal, f"About {found['voices']:g} different notes sound at once, in the reference {goal['value']:g}. Thin the chords out: fewer voices, wider apart.")
    return rows
