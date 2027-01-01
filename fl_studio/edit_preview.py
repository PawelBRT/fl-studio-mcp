"""A readable "before -> after" of an edit of pattern notes and playlist clips, from two parsed projects. Pure."""
from __future__ import annotations

from collections import Counter

from .flp import build as flp_build, format as flp_format

MAX_ROWS = 16
_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def key_name(key: int) -> str:
    """FL Studio naming: 60 is C5."""
    return f"{_NAMES[key % 12]}{key // 12}"


def _place(position: int, ppq: int, meter: tuple[int, int]) -> str:
    """"bar:beat" counted from 1; the beat may carry a fraction."""
    numerator, denominator = meter
    beat_ticks = ppq * 4 / denominator
    bar, rest = divmod(position, beat_ticks * numerator)
    return f"{int(bar) + 1}:{rest / beat_ticks + 1:g}"


def _rows(items: Counter, text) -> dict:
    ordered = sorted(items.elements())
    result = {"count": len(ordered), "rows": [text(item) for item in ordered[:MAX_ROWS]]}
    if len(ordered) > MAX_ROWS:
        result["more"] = len(ordered) - MAX_ROWS
    return result


def preview(before: flp_format.Project, after: flp_format.Project) -> dict:
    """What would change: per pattern the notes that appear and disappear (a changed note is one of each), and the
    playlist clips that appear and disappear. Long lists are cut to 16 rows with the total kept."""
    meter, ppq = flp_build._project_meter(before), before.ppq
    beat_ticks = ppq * 4 / meter[1]

    def notes(project):
        return {number: Counter((n.position, n.key, n.length, n.velocity, n.channel) for n in rows)
                for number, rows in project.patterns().items()}

    def note_text(note):
        position, key, length, velocity, _channel = note
        return f"{_place(position, ppq, meter)} {key_name(key)} length {length / beat_ticks:g} beats velocity {round(velocity * 127 / 128)}"

    old, new = notes(before), notes(after)
    patterns = []
    for number in sorted(set(old) | set(new)):
        was, now = old.get(number, Counter()), new.get(number, Counter())
        if was == now:
            continue
        patterns.append({"pattern": number, "notes_before": sum(was.values()), "notes_after": sum(now.values()),
                         "added": _rows(now - was, note_text), "removed": _rows(was - now, note_text)})

    def clips(project):
        return Counter((item.position, item.track, item.length, item.pattern or 0, -1 if item.channel is None
                        else item.channel) for item in project.playlist())

    def clip_text(clip):
        position, track, length, pattern, channel = clip
        what = f"pattern {pattern}" if pattern else f"channel {channel} (audio or automation)"
        return f"track {track + 1} from {_place(position, ppq, meter)}, {length / (beat_ticks * meter[0]):g} bars, {what}"

    was, now = clips(before), clips(after)
    return {"patterns": patterns, "clips_added": _rows(now - was, clip_text),
            "clips_removed": _rows(was - now, clip_text), "positions": "bar:beat, both counted from 1"}
