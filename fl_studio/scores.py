"""Piano Roll scores of FL Studio (``.fsc``): chords, arpeggios, grooves and scales that FL installs or the user saved. Read only.

A file is a small FLP: header ``FLhd`` with the ticks per beat, ``FLdt`` with events. Event 199 is the version that wrote the notes,
event 224 the notes: 20 bytes each before FL 8, 24 bytes since. Checked on the 609 files of FL Studio 2026.
"""
from __future__ import annotations

import math
import os
import re
import struct
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .bridge import install as bridge_install
from .sample_paths import factory_root

MAX_BYTES = 4 * 1024 * 1024
MAX_FILES = 20000
MAX_NOTES = 16384
DEFAULT_PPQ = 96
DEFAULT_VERSION = "20.9.0"
_VERSION_RE = re.compile(r"^\d+(?:\.\d+){1,3}$")


def _vlq(value: int) -> bytes:
    if value < 0:
        raise ScoreError("INVALID_ARGUMENT", "VLQ length must be non-negative")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _int_range(value: Any, name: str, lo: int, hi: int, default: int | None = None) -> int:
    if value is None and default is not None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not (lo <= value <= hi):
        raise ScoreError("INVALID_ARGUMENT", f"{name} must be an integer in {lo}..{hi}")
    return value


def serialize(notes: list[dict[str, Any]], *, ppq: int = DEFAULT_PPQ, version: str = DEFAULT_VERSION) -> bytes:
    """Serialize notes into FL Studio 8+ 24-byte ``FL_PatternNotes`` ``.fsc`` bytes and verify round-trip."""
    if isinstance(ppq, bool) or not isinstance(ppq, int) or not (24 <= ppq <= 960):
        raise ScoreError("INVALID_ARGUMENT", "ppq must be an integer in 24..960")
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
        raise ScoreError("INVALID_ARGUMENT", "version must look like '20.9.0'")
    if int(version.split(".")[0]) < 8:
        raise ScoreError("INVALID_ARGUMENT", "version major must be >= 8 for 24-byte notes")
    if not isinstance(notes, list) or not (1 <= len(notes) <= MAX_NOTES):
        raise ScoreError("INVALID_ARGUMENT", f"notes must be a list of 1..{MAX_NOTES} objects")

    packed_rows: list[tuple[int, int, bytes]] = []
    for idx, note in enumerate(notes):
        if not isinstance(note, dict):
            raise ScoreError("INVALID_ARGUMENT", f"notes[{idx}] must be an object")
        start = note.get("start_beats")
        length = note.get("length_beats")
        if isinstance(start, bool) or not isinstance(start, (int, float)) or not math.isfinite(start) or start < 0:
            raise ScoreError("INVALID_ARGUMENT", f"notes[{idx}].start_beats must be a number >= 0")
        if isinstance(length, bool) or not isinstance(length, (int, float)) or not math.isfinite(length) or length <= 0:
            raise ScoreError("INVALID_ARGUMENT", f"notes[{idx}].length_beats must be a number > 0")
        pos_ticks = int(round(start * ppq))
        len_ticks = max(1, int(round(length * ppq)))
        if pos_ticks > 0xFFFFFFFF or len_ticks > 0xFFFFFFFF:
            raise ScoreError("INVALID_ARGUMENT", f"notes[{idx}] tick offset exceeds 32-bit range")
        key = _int_range(note.get("key"), f"notes[{idx}].key", 0, 131)
        velocity = _int_range(note.get("velocity"), f"notes[{idx}].velocity", 0, 127, 100)
        pan = _int_range(note.get("pan"), f"notes[{idx}].pan", 0, 128, 64)
        fine_pitch = _int_range(note.get("fine_pitch"), f"notes[{idx}].fine_pitch", 0, 240, 120)
        release = _int_range(note.get("release"), f"notes[{idx}].release", 0, 128, 64)
        mod_x = _int_range(note.get("mod_x"), f"notes[{idx}].mod_x", 0, 255, 128)
        mod_y = _int_range(note.get("mod_y"), f"notes[{idx}].mod_y", 0, 255, 128)
        midi_channel = _int_range(note.get("midi_channel"), f"notes[{idx}].midi_channel", 0, 15, 0)
        slide = bool(note.get("slide", False))
        porta = bool(note.get("porta", False))
        flags = 0x4000 | (0x0008 if slide else 0) | (0x0010 if porta else 0)
        blob = (
            struct.pack("<IHHI", pos_ticks, flags, 0, len_ticks)
            + struct.pack("<HHBBBB", key, 0, fine_pitch, 0, release, midi_channel)
            + bytes([pan, velocity, mod_x, mod_y])
        )
        packed_rows.append((pos_ticks, key, blob))

    packed_rows.sort(key=lambda row: (row[0], row[1]))
    notes_data = b"".join(row[2] for row in packed_rows)
    ver_bytes = version.encode("ascii") + b"\0"
    body = b"\xc7" + _vlq(len(ver_bytes)) + ver_bytes + b"\x41\x00\x00" + b"\xe0" + _vlq(len(notes_data)) + notes_data
    result = struct.pack("<4sIHHH", b"FLhd", 6, 16, 1, ppq) + b"FLdt" + struct.pack("<I", len(body)) + body
    if len(result) > MAX_BYTES:
        raise ScoreError("INVALID_ARGUMENT", "resulting .fsc file exceeds MAX_BYTES")
    # Verify round-trip before returning
    check = parse(result)
    wanted = [(struct.unpack_from("<I", blob)[0], struct.unpack_from("<I", blob, 8)[0], key, blob[21]) for _, key, blob in packed_rows]
    if [(round(n["start_beats"] * ppq), round(n["length_beats"] * ppq), n["key"], n["velocity"]) for n in check["notes"]] != wanted:
        raise ScoreError("SCORE_UNSUPPORTED", "round-trip verification failed")
    return result


def write(path: Path, notes: list[dict[str, Any]], *, ppq: int = DEFAULT_PPQ, version: str = DEFAULT_VERSION) -> dict[str, Any]:
    """Write a new ``.fsc`` score file without ever overwriting an existing file."""
    target = Path(path)
    if target.suffix.lower() != ".fsc":
        raise ScoreError("INVALID_ARGUMENT", "score output path must end with .fsc")
    if target.exists():
        raise ScoreError("FILE_EXISTS", f"refusing to overwrite existing score: {target.name}")
    data = serialize(notes, ppq=ppq, version=version)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    except FileExistsError as exc:
        raise ScoreError("FILE_EXISTS", f"refusing to overwrite existing score: {target.name}") from exc
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    parsed = parse(target.read_bytes())
    return {
        "path": str(target),
        "ppq": ppq,
        "version": version,
        "note_count": len(parsed["notes"]),
        "length_beats": max((round(n["start_beats"] + n["length_beats"], 6) for n in parsed["notes"]), default=0),
        "keys": [min(n["key"] for n in parsed["notes"]), max(n["key"] for n in parsed["notes"])],
        "bytes_written": len(data),
    }


class ScoreError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def roots(environ: Mapping[str, str] | None = None) -> dict[str, Path]:
    env = os.environ if environ is None else environ
    return {"factory": factory_root() / "Data" / "Patches" / "Scores", "user": bridge_install.user_data_dir(environ=env) / "Presets" / "Scores"}


def _events(data: bytes):
    pos = 0
    while pos < len(data):
        event, size = data[pos], 0
        pos += 1
        if event < 192:
            size = 1 if event < 64 else 2 if event < 128 else 4
        else:
            for shift in range(0, 35, 7):
                size |= (data[pos] & 127) << shift
                pos += 1
                if data[pos - 1] < 128:
                    break
            else:
                raise ScoreError("SCORE_UNSUPPORTED", "an event has a broken length")
        if pos + size > len(data):
            raise ScoreError("SCORE_UNSUPPORTED", "the file ends inside an event")
        yield event, data[pos:pos + size]
        pos += size


def parse(data: bytes) -> dict[str, Any]:
    """{ppq, version, notes}; notes ordered by time, then key."""
    try:
        kind, length, _form, _channels, ppq = struct.unpack_from("<4sIHHH", data)
        mark, size = struct.unpack_from("<4sI", data, 8 + length)
        if kind != b"FLhd" or mark != b"FLdt" or not 24 <= ppq <= 960:
            raise ScoreError("SCORE_UNSUPPORTED", "this is not an FL Studio score")
        if len(data) < 16 + length + size:
            raise ScoreError("SCORE_UNSUPPORTED", "the file is cut off")
        rows = list(_events(data[16 + length:16 + length + size]))
        versions = [value.rstrip(b"\0").decode("ascii") for event, value in rows if event == 199]
        major = int(versions[0].split(".")[0]) if len(versions) == 1 else None
    except (struct.error, IndexError, ValueError) as exc:
        raise exc if isinstance(exc, ScoreError) else ScoreError("SCORE_UNSUPPORTED", "this is not a readable FL Studio score") from exc
    if major is None:
        raise ScoreError("SCORE_UNSUPPORTED", "the score does not say which FL Studio wrote it")
    step, notes = 20 if major < 8 else 24, []
    for event, value in rows:
        if event != 224:
            continue
        if len(value) % step:
            raise ScoreError("SCORE_UNSUPPORTED", "the notes have an unknown form")
        for at in range(0, len(value), step):
            position, flags, _channel, length = struct.unpack_from("<IHHI", value, at)
            key = value[at + 12] if step == 20 else struct.unpack_from("<H", value, at + 12)[0]
            pan, velocity = value[at + step - 4], value[at + step - 3]
            if key > 131 or not flags & 0x4000:
                raise ScoreError("SCORE_UNSUPPORTED", "the notes have an unknown form")
            notes.append({"start_beats": round(position / ppq, 6), "length_beats": round(length / ppq, 6), "key": key,
                          "velocity": velocity, "pan": pan, **({"slide": True} if flags & 8 else {})})
    return {"ppq": ppq, "version": versions[0], "notes": sorted(notes, key=lambda note: (note["start_beats"], note["key"]))}


def load(path: Path) -> dict[str, Any]:
    if path.stat().st_size > MAX_BYTES:
        raise ScoreError("SCORE_UNSUPPORTED", "the file is too large for a score")
    return parse(path.read_bytes())


def catalogue(query: str | None = None, offset: int = 0, limit: int = 50, places: dict[str, Path] | None = None) -> dict[str, Any]:
    """The scores of FL and of the user by id ``<factory|user>/<path without suffix>``; every word of ``query`` must stand in the id."""
    words, ids = (query or "").casefold().split(), []
    for source, folder in (places or roots()).items():
        if folder.is_dir():
            ids += [f"{source}/{path.relative_to(folder).with_suffix('').as_posix()}" for path in sorted(folder.rglob("*.fsc"))[:MAX_FILES] if path.is_file()]
    ids = [name for name in ids if all(word in name.casefold() for word in words)]
    end = offset + len(ids[offset:offset + limit])
    return {"total": len(ids), "returned": end - offset if end > offset else 0, "offset": offset, "next_offset": end if end < len(ids) else None,
            "scores": ids[offset:end]}


def locate(name: str, places: dict[str, Path] | None = None) -> Path | None:
    """The file of a catalogue id; None when ``name`` is no such id."""
    source, _, rest = name.replace("\\", "/").partition("/")
    folder = (places or roots()).get(source)
    if folder is None or not rest:
        return None
    if {"", ".."} & set(rest.split("/")) or "\0" in rest or ":" in rest:
        raise ScoreError("INVALID_ARGUMENT", "a score id may not leave its folder")
    for path in (folder / (rest + ".fsc"), folder / rest):
        if path.suffix.casefold() == ".fsc" and path.is_file() and path.resolve().is_relative_to(folder.resolve()):
            return path
    return None


def read(path: Path, offset: int = 0, limit: int = 500) -> dict[str, Any]:
    score = load(path)
    notes = score["notes"]
    page = notes[offset:offset + limit]
    end = offset + len(page)
    return {"ppq": score["ppq"], "total": len(notes), "returned": len(page), "offset": offset, "next_offset": end if end < len(notes) else None,
            "length_beats": max((round(note["start_beats"] + note["length_beats"], 6) for note in notes), default=0),
            "keys": [min(note["key"] for note in notes), max(note["key"] for note in notes)] if notes else None, "notes": page}
