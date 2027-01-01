"""A changed copy of a Serum 2 preset: named knobs get new values, the rest stays byte for byte.

A knob is ``Section.kParamName`` as Serum itself writes it (``VoiceFilter0.kParamFreq``, ``Macro0.kParamValue``), deeper ones with
their place in between (``FXRack0.FX.0.FXEQ.kParamGain1``). Serum documents neither names nor ranges, so a value must lie within
what the presets on this computer hold for the same knob. A knob a preset leaves at its default is not in the file; it can be
set when the group of knobs is there and other presets use it.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Iterator

from . import serum_presets
from .loopcloud_sounds import SoundError

GROUP = "plainParams"
MAX_SECTION = 65536         # sample data and long clips hold no knobs
MAX_CHANGES = 64
NAME = re.compile(r"[\w][\w \-+.()#&']{0,58}[\w)+#]|[\w]")
_RANGES: dict[tuple, dict[str, tuple[float, float, int]]] = {}


def _groups(value: Any, at: tuple) -> Iterator[tuple[tuple, Any]]:
    """Each group of knobs: (its place, what stands there: a map, or "default")."""
    rows = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, inner in rows:
        if key == GROUP:
            yield at, inner
        else:
            yield from _groups(inner, (*at, key))


def _knobs(entries: dict[str, bytes]) -> Iterator[tuple[str, float]]:
    for section, raw in entries.items():
        if len(raw) <= MAX_SECTION and GROUP.encode() in raw:
            for at, group in _groups(serum_presets.cbor_decode(raw), (section,)):
                for name, value in group.items() if isinstance(group, dict) else ():
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        yield ".".join(map(str, (*at, name))), float(value)


def _kind_of(knob: str) -> str:
    """One name for the same knob of every oscillator, envelope, effect slot: the numbers go, but not those of the knob itself."""
    place, _, name = knob.rpartition(".")
    return re.sub(r"\d+", "#", place) + "." + name


def values(path: Path) -> dict[str, float]:
    """{knob: value} of what the preset sets away from the defaults."""
    try:
        return dict(sorted(_knobs(serum_presets._read_raw_preset(path)[1])))
    except SoundError:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError, RecursionError) as exc:
        raise SoundError(f"the preset could not be read ({type(exc).__name__})") from exc


def ranges(product: str) -> dict[str, tuple[float, float, int]]:
    """{kind of knob: (lowest, highest, how often seen)} over the presets of this computer; a few seconds, then kept."""
    files = []
    for name, path in serum_presets.sounds().items():
        if not name.startswith(serum_presets.OWN_PREFIX + "/") and serum_presets.preset_info(path)["product"] == product:
            stat = path.stat()
            files.append((str(path), stat.st_size, stat.st_mtime_ns))
    key = (product, *files)
    if key not in _RANGES:
        found: dict[str, tuple[float, float, int]] = {}
        for path, _size, _time in files:
            try:
                rows = values(Path(path))
            except SoundError:
                continue
            for knob, value in rows.items():
                low, high, seen = found.get(_kind_of(knob), (value, value, 0))
                found[_kind_of(knob)] = (min(low, value), max(high, value), seen + 1)
        _RANGES.clear()
        _RANGES[key] = found
    return _RANGES[key]


def _group_at(root: Any, place: list[str]) -> tuple[dict, Any] | None:
    here = root
    for part in place:
        if isinstance(here, list):
            here = here[int(part)] if part.isdecimal() and int(part) < len(here) else None
        else:
            here = here.get(part) if isinstance(here, dict) else None
    return (here, here[GROUP]) if isinstance(here, dict) and GROUP in here else None


def write(source: Path, name: Any, changes: Any, *, root: Path | None = None, description: str | None = None) -> dict[str, Any]:
    """A new preset beside the owner's other own ones; the source is never touched."""
    if not isinstance(name, str) or not NAME.fullmatch(name) or name.casefold().split(".")[0] in {"con", "prn", "aux", "nul"}:
        raise ValueError("name: 1..60 letters, digits, spaces and - + . ( ) # & '")
    if not isinstance(changes, dict) or not 1 <= len(changes) <= MAX_CHANGES:
        raise ValueError(f"changes: 1..{MAX_CHANGES} knobs as {{knob: number}}")
    folder = root / "projects" / "serum-presets" if root else serum_presets.OWN
    before_bytes = source.read_bytes()
    head, entries = serum_presets._read_raw_preset(source)
    known = ranges(head["product"])
    sections: dict[str, Any] = {}
    done = []
    for knob, value in changes.items():
        place = str(knob).split(".")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{knob}: a finite number is needed")
        if len(place) < 2 or place[0] not in entries or len(entries[place[0]]) > MAX_SECTION:
            raise SoundError(f"{knob}: no such knob here; presets inspect with values=true lists them")
        section = sections.setdefault(place[0], serum_presets.cbor_decode(entries[place[0]]))
        found = _group_at(section, place[1:-1])
        if found is None:
            raise SoundError(f"{knob}: no such group of knobs in this preset")
        owner, group = found
        before = group.get(place[-1]) if isinstance(group, dict) else None
        if before is not None and (isinstance(before, bool) or not isinstance(before, (int, float))):
            raise SoundError(f"{knob}: this one holds a choice or a text, not a number")
        seen = known.get(_kind_of(knob))
        if seen is None:
            raise SoundError(f"{knob}: no preset on this computer sets this knob, so its range is unknown")
        if not seen[0] <= value <= seen[1]:
            raise SoundError(f"{knob}: {value} is outside {seen[0]:g}..{seen[1]:g}, the range used by the presets on this computer")
        if not isinstance(group, dict):
            group = owner[GROUP] = {}
        width = type(before) if isinstance(before, (serum_presets.CborFloat16, serum_presets.CborFloat32)) else float
        group[place[-1]] = width(value)
        done.append({"knob": knob, "before": None if before is None else float(before), "after": float(value)})
    target = folder / f"{name}.SerumPreset"
    if not target.resolve().is_relative_to((root or folder).resolve()):
        raise ValueError("the folder of the own presets leads outside the workspace")
    result = serum_presets.write_preset(source, target, preset_name=name, description=description, set_entries=sections)
    after = values(target) if source.read_bytes() == before_bytes else {}        # saved again in Serum meanwhile: two versions must not mix
    if any(not math.isclose(after.get(row["knob"], math.inf), row["after"], rel_tol=1e-3, abs_tol=1e-6) for row in done):
        target.unlink()
        raise SoundError("the new preset does not read back as asked; nothing is kept")
    return {"id": f"{serum_presets.SOURCE}/{serum_presets.OWN_PREFIX}/{name}", "file": target.name, "kind": result["kind"], "changes": done}
