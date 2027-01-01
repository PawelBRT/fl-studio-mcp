"""Short notation for a MusicPlan part: ``steps`` instead of ``notes``.

Drums, one character per step: ``x...x...x...x...``. Pitched parts, one word per step: ``. . 41 - 41! . 57+60+64 .``.
The text repeats until the pattern is full, so one bar is enough for a figure that does not change, and a figure of 3 or 5 steps drifts against the bar.

``sections`` may be a map of the song instead of a list: ``{"block_bars": 8, "rows": {"kick": "xxxx.xxx", "bass": "..xx.xxx"}}``, one character per block.
"""
from __future__ import annotations

import copy
import re

DRUM = re.compile(r"[xXo.\s|]+")
WORD = re.compile(r"(\d{1,3}(?:\+\d{1,3})*)([!?]?)")
VELOCITY = {"X": 118, "x": 96, "o": 48, "!": 116, "": 94, "?": 52}
OPTIONS = {"swing": (50, 75), "gate": (0.05, 1), "step_beats": (1 / 24, 4)}
TICKS = 96                  # every position lands on 1/96 beat, which FL's project resolutions hold
MAX_STEPS = 4096
MAX_NOTES = 60000           # of one request, all parts or patterns together


class StepsError(ValueError):
    def __init__(self, path: str, message: str):
        super().__init__(message)
        self.path, self.message = path, message


def _read(text: str, path: str) -> list[tuple[list[int], int, int]]:
    """[(keys, velocity, steps held)] per step; no keys = nothing starts here."""
    if DRUM.fullmatch(text):
        return [([60] if sign in VELOCITY else [], VELOCITY.get(sign, 0), 1) for sign in text if sign in "xXo."]
    out: list[tuple[list[int], int, int]] = []
    last = None
    for at, word in enumerate(text.replace("|", " ").split()):
        found = WORD.fullmatch(word)
        if found and all(int(key) <= 127 for key in found[1].split("+")):
            last = len(out)
            out.append((sorted({int(key) for key in found[1].split("+")}), VELOCITY[found[2]], 1))
        elif word == "-" and last is not None:
            keys, velocity, held = out[last]
            out[last] = (keys, velocity, held + 1)
            out.append(([], 0, 1))
        elif word == ".":
            last = None
            out.append(([], 0, 1))
        else:
            raise StepsError(path, f"step {at + 1} is {word[:20]!r}; use a MIDI number from 0 to 127 (41), a chord (57+60+64), ! or ? after it for loud or quiet, - to hold, . for a rest; "
                                   "drums: only x X o .")
    return out


def expand_patterns(request: object) -> object:
    """The request of fl_edit_project with ``notes`` in every pattern given as ``steps`` and ``length_beats``; the given one is not changed."""
    if not isinstance(request, dict) or not isinstance(request.get("patterns"), list) or not any(isinstance(p, dict) and "steps" in p for p in request["patterns"]):
        return request
    request = {**request, "patterns": [dict(item) if isinstance(item, dict) else item for item in request["patterns"]]}
    made = 0
    for index, item in enumerate(request["patterns"]):
        if not isinstance(item, dict) or "steps" not in item:
            continue
        path = f"patterns[{index}]"
        if "midi" in item or "notes" in item:
            raise StepsError(path, "give one of steps, notes or midi")
        beats = item.pop("length_beats", None)
        if isinstance(beats, bool) or not isinstance(beats, (int, float)) or not 0 < beats <= 256:
            raise StepsError(f"{path}.length_beats", "with steps, length_beats is the length of the pattern in quarter notes, up to 256 (one bar of 4/4 = 4)")
        part = {"pattern_bars": 1, "steps": item.pop("steps"), **{name: item.pop(name) for name in OPTIONS if name in item}}
        try:
            item["notes"] = expand({"parts": [part]}, beats, made)["parts"][0]["notes"]
        except StepsError as exc:
            raise StepsError(exc.path.replace("parts[0]", path, 1), exc.message) from exc
        if not item["notes"]:
            raise StepsError(f"{path}.steps", "there is no note in it")
        made += len(item["notes"])
    return request


def _option(part: dict, name: str, default: float, path: str) -> float:
    value, (low, high) = part.pop(name, default), OPTIONS[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise StepsError(f"{path}.{name}", f"{name} must be a number from {low:.3g} to {high}")
    return value


def pitched_roles(plan: object, template: dict) -> set[str]:
    """Roles that play a melody, a bass or chords, for ``expand``."""
    kinds = {role: spec.get("kind") for role, spec in template["roles"].items()}
    extra = plan.get("instruments") if isinstance(plan, dict) else None
    for item in extra if isinstance(extra, list) else []:
        if isinstance(item, dict) and isinstance(item.get("role"), str):
            kinds[item["role"]] = item.get("kind")
    return {role for role, kind in kinds.items() if kind == "pitched"}


def _song_map(plan: dict) -> list[dict]:
    """The list of sections for a map: one row per part, one character per block; blocks side by side are one section."""
    song = plan["sections"]
    size, rows = song.get("block_bars", 8), song.get("rows")
    if set(song) - {"block_bars", "rows"} or not isinstance(rows, dict) or not rows:
        raise StepsError("sections", 'a map of the song is {"block_bars": 8, "rows": {"<part id or role>": "xx.x"}}')
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= 64:
        raise StepsError("sections.block_bars", "block_bars must be a whole number from 1 to 64")
    ids = {part["id"] for part in plan["parts"] if isinstance(part, dict) and isinstance(part.get("id"), str)}
    bars, out = plan.get("bars"), []
    for name, row in rows.items():
        path = f"sections.rows.{str(name)[:40]}"
        marks = re.sub(r"[\s|]", "", row) if isinstance(row, str) else ""
        if not re.fullmatch(r"[x.]{1,512}", marks):
            raise StepsError(path, "one character per block: x = plays, . = silent (spaces and | are ignored)")
        if isinstance(bars, int) and not isinstance(bars, bool) and len(marks.rstrip(".")) * size > bars:
            raise StepsError(path, f"{len(marks)} blocks of {size} bars are longer than the song ({bars} bars)")
        out += [{"part" if name in ids else "role": name, "bar_start": run.start() * size + 1, "bars": len(run[0]) * size}
                for run in re.finditer("x+", marks)]
    return out


def expand(plan: object, beats_per_bar: float, made: int = 0, pitched: set[str] = frozenset()) -> object:
    """The plan with ``notes`` in every part that has ``steps``; the given plan is not changed. ``made``: notes made before, for the limit.
    ``pitched``: roles for which the drum notation is refused, because it would play the same C all the time."""
    if not isinstance(plan, dict) or not isinstance(plan.get("parts"), list):
        return plan
    if isinstance(plan.get("sections"), dict):
        plan = {**plan, "sections": _song_map(plan)}
    if not any(isinstance(p, dict) and "steps" in p for p in plan["parts"]):
        return plan
    plan = copy.deepcopy(plan)
    for index, part in enumerate(plan["parts"]):
        if not isinstance(part, dict) or "steps" not in part:
            continue
        path = f"parts[{index}]"
        if "notes" in part:
            raise StepsError(path, "give either steps or notes")
        text, bars = part.pop("steps"), part.get("pattern_bars")
        if isinstance(text, list) and all(isinstance(row, str) for row in text):
            text = " ".join(text)
        if not isinstance(text, str) or not text.replace("|", " ").strip():
            raise StepsError(f"{path}.steps", "steps is a text, or a list of texts that follow one another")
        if isinstance(bars, bool) or not isinstance(bars, int) or not 1 <= bars <= 64:
            raise StepsError(f"{path}.pattern_bars", "with steps, pattern_bars must be a whole number from 1 to 64")
        swing, size = _option(part, "swing", 50, path), _option(part, "step_beats", 0.25, path)
        row = _read(text, f"{path}.steps")
        drum = bool(DRUM.fullmatch(text))
        if drum and isinstance(part.get("role"), str) and part["role"] in pitched and any(keys for keys, _velocity, _held in row):
            raise StepsError(f"{path}.steps", "x X o . is for drums; this role plays pitches, so write MIDI numbers, for example 41 . 41 .")
        gate = _option(part, "gate", 0.5 if drum else 0.9, path)
        end, ticks = round(bars * beats_per_bar * TICKS), size * TICKS
        total = int(end / ticks + 1e-6) + (end / ticks % 1 > 1e-6)
        if total > MAX_STEPS:
            raise StepsError(f"{path}.step_beats", f"more than {MAX_STEPS} steps in the pattern")

        def start(step: int) -> int:
            return round(step * ticks + (step % 2) * (swing / 50 - 1) * ticks)
        notes = []
        for step in range(total):
            keys, velocity, held = row[step % len(row)]
            begin = start(step)
            if keys and begin < end:
                made += len(keys)
                if made > MAX_NOTES:
                    raise StepsError(f"{path}.steps", f"more than {MAX_NOTES} notes in one request")
                length = max(1, round((min(start(step + held), end) - begin) * gate))
                notes += [{"start_beats": begin / TICKS, "length_beats": length / TICKS, "key": key, "velocity": velocity} for key in keys]
        part["notes"] = notes
    return plan
