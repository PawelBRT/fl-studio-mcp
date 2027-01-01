"""Steps of a pad that only the project file can hold: curves over the song and patterns laid out in sections.

Numbers only, no FL here: ``owner_tools.song`` reads the project, saves the new version and sends the one edit."""
from __future__ import annotations

from typing import Any

from .setups import SetupError

OF = {"level": 1.0, "low_pass": 1.0, "high_pass": 0.0}           # what a curve moves, and where it rests outside its places
LABEL = {"level": "Level", "low_pass": "Low pass", "high_pass": "High pass"}
REPEAT = ("once", "beat", "bar")
MAX_POINTS, MAX_LINE, MAX_CLIPS = 64, 4096, 2048
PARTS = ("kick", "clap", "hats", "bass", "vocal", "pad", "lead")  # asked in this order: "kick bass" is a kick


# ------------------------------------------------------------------ what a pad may hold

def _number(value: Any, low: float, high: float) -> bool:
    return type(value) in (int, float) and low <= value <= high


def good_points(points: Any) -> bool:
    """[[place 0..1, value 0..1], ...] from 0 to 1, never backwards."""
    return (isinstance(points, list) and 2 <= len(points) <= MAX_POINTS
            and all(isinstance(point, list) and len(point) == 2 and all(_number(value, 0, 1) for value in point) for point in points)
            and points[0][0] == 0 and points[-1][0] == 1 and all(a[0] <= b[0] for a, b in zip(points, points[1:])))


def good_place(at: Any) -> bool:
    if not isinstance(at, dict) or len(at) != 1:
        return False
    (kind, value), = at.items()
    if kind in ("before", "from"):
        return isinstance(value, str) and 0 < len(value) <= 64 and value.isprintable()
    return kind in ("here", "whole") and value is True or kind == "bar" and type(value) is int and 1 <= value <= 9999


# ------------------------------------------------------------------ curves

def places(step: dict, markers: list[tuple[int, str]], song: int, here: int) -> list[int]:
    """The bars (from 0) where the curve starts. ``before``/``from`` a marker mean every marker of that name, also "Drop 2" for "Drop"."""
    (kind, value), = step["at"].items()
    bars = step["bars"]
    if kind == "whole":
        return [0]
    if kind in ("bar", "here"):
        found = [value - 1 if kind == "bar" else here]
    else:
        said = value.casefold()
        found = sorted({bar for bar, name in markers
                        if name.casefold() == said or name.casefold().startswith(said + " ") and name[len(said) + 1:].isdigit()})
        if not found:
            raise SetupError("MARKER_GONE", f"no marker {value!r} over the playlist")
        found = [bar - bars for bar in found] if kind == "before" else found
    if found[0] < 0 or found[-1] + bars > song or any(a + bars > b for a, b in zip(found, found[1:])):
        raise SetupError("CURVE_NO_ROOM", f"{bars} bars do not fit there; the song has {song} bars")
    return found


def line(segments: list[tuple[int, int, list, str]], song: int, rest: float, a_bar: float) -> list[dict]:
    """One curve over the whole song: ``segments`` = (first bar, bars, points, repeat), ``rest`` between them; ``a_bar`` in quarter notes.
    With a clip only at its place the last value would stay when the song starts again."""
    out: list[tuple[float, float]] = []

    def put(beat: float, value: float) -> None:
        point = (round(beat, 6), round(value, 4))
        if out and out[-1] == point:
            return
        if len(out) > 1 and out[-1][1] == out[-2][1] == point[1]:          # a flat line needs only its ends
            out[-1] = point
        else:
            out.append(point)
        if len(out) > MAX_LINE:
            raise SetupError("CURVE_TOO_LONG", f"the curve needs more than {MAX_LINE} points")

    for start, bars, points, repeat in segments:
        if start:
            if not out:
                put(0, rest)
            put(out[-1][0], rest)
            put(start * a_bar, rest)
        unit = {"once": bars * a_bar, "beat": 1.0, "bar": a_bar}[repeat]
        for turn in range(round(bars * a_bar / unit)):
            for at, value in points:
                put(start * a_bar + (turn + at) * unit, value)
    if out[-1][0] < song * a_bar:
        put(out[-1][0], rest)
        put(song * a_bar, rest)
    return [{"beat": beat, "value": value} for beat, value in out]


# ------------------------------------------------------------------ patterns in sections

def part(name: str, words: dict[str, tuple]) -> str:
    said = name.casefold()
    return next((part for part in PARTS if any(word in said for word in words[part])), "rest")


def chosen(wanted: list[str], patterns: list[dict], words: dict[str, tuple]) -> list[int]:
    """The numbers of the patterns meant by exact names and by ``role:<part>`` (``role:rest``: what sounds like no part)."""
    found: list[int] = []
    for name in wanted:
        if name.startswith("role:"):
            found += [row["number"] for row in patterns if part(row["name"], words) == name[5:]]
        else:
            same = [row["number"] for row in patterns if row["name"] == name]
            if len(same) != 1:
                raise SetupError("PATTERN_GONE", f"{'no' if not same else 'more than one'} pattern is named {name!r}")
            found += same
    return list(dict.fromkeys(found))


def layout(sections: list[dict], patterns: list[dict], lanes: dict[int, int], words: dict[str, tuple]) -> tuple[list[dict], int]:
    """(clips for ``fl_edit_project``, bars of the song). ``patterns``: {number, name, bars}; ``lanes``: the playlist track (from 1) a pattern lies on now."""
    length = {row["number"]: row["bars"] for row in patterns}
    rows = [(section, chosen(section["patterns"], patterns, words)) for section in sections]
    silent = [section["name"] for section, numbers in rows if not numbers]
    if silent:
        raise SetupError("SECTION_EMPTY", f"no pattern for: {', '.join(silent)}. Patterns: {', '.join(row['name'] for row in patterns)}"[:600])
    used, tracks = {number for _section, numbers in rows for number in numbers}, {}
    for number in sorted(used, key=lambda number: (lanes.get(number, 999), number)):
        lane = lanes.get(number)
        free = (track for track in range(1, 501) if track not in tracks.values() and track not in lanes.values())
        tracks[number] = lane if lane and lane not in tracks.values() else next(free, 0)
        if not tracks[number]:
            raise SetupError("TOO_MANY_CLIPS", "no playlist track is free")
    clips, at = [], 1
    for section, numbers in rows:
        for number in numbers:
            for start in range(0, section["bars"], length[number]):
                clips.append({"pattern": number, "track": tracks[number], "bar_start": at + start, "bars": min(length[number], section["bars"] - start)})
        at += section["bars"]
    if len(clips) > MAX_CLIPS:
        raise SetupError("TOO_MANY_CLIPS", f"{len(clips)} clips; at most {MAX_CLIPS}")
    return clips, at - 1
