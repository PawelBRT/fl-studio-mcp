"""Standard MIDI File inspection, reading and writing inside the workspace (pure stdlib)."""
from __future__ import annotations

import hashlib
import math
import struct
from pathlib import Path

from .flp import format as flp_format

MAX_MIDI_BYTES = 16 * 1024 * 1024
MAX_WRITE_NOTES = 16384
MAX_BEATS = 100_000  # at PPQ 1920 every delta time still fits the 4-byte limit of the format
DEFAULT_READ_LIMIT = 200
VALID_DENOMINATORS = (1, 2, 4, 8, 16, 32)
_KEY_NAMES = ("Cb", "Gb", "Db", "Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#")
_MINOR_NAMES = ("Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#", "G#", "D#", "A#")


class MidiFileError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def _encode_vlq(value: int) -> bytes:
    if value < 0:
        raise MidiFileError("INVALID_ARGUMENT", "MIDI delta time cannot be negative")
    out = bytearray([value & 0x7F])
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.reverse()
    return bytes(out)


def _decode_text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").replace("\x00", "").strip()


def _parse_header(data: bytes) -> tuple[int, int, int, int]:
    if len(data) < 14 or data[:4] != b"MThd":
        raise MidiFileError("MIDI_INVALID", "file does not start with an MThd header")
    header_len = struct.unpack(">I", data[4:8])[0]
    if header_len < 6 or 8 + header_len > len(data):
        raise MidiFileError("MIDI_INVALID", "truncated MIDI header chunk")
    fmt, track_count, division = struct.unpack(">HHH", data[8:14])
    if division & 0x8000:
        raise MidiFileError("MIDI_UNSUPPORTED", "SMPTE-timed MIDI files are not supported")
    if division == 0:
        raise MidiFileError("MIDI_INVALID", "MIDI division (PPQ) must be positive")
    return fmt, track_count, division, 8 + header_len


def _load_bytes(path: Path) -> bytes:
    size = path.stat().st_size
    if size <= 0 or size > MAX_MIDI_BYTES:
        raise MidiFileError("MIDI_INVALID", f"MIDI file size {size} is outside 1..{MAX_MIDI_BYTES} bytes")
    return path.read_bytes()


def inspect_midi(path: Path) -> dict:
    """Inspect a Standard MIDI File: header, tracks, tempo, meter, key signatures, note ranges and warnings."""
    data = _load_bytes(path)
    fmt, track_count, ppq, offset = _parse_header(data)
    raw_notes, warnings = flp_format.read_midi_notes_with_warnings(data, ppq)
    tempos: list[dict] = []
    time_signatures: list[dict] = []
    key_signatures: list[dict] = []
    tracks_meta: list[dict] = []

    notes_by_track: dict[int, list[dict]] = {}
    for note in raw_notes:
        notes_by_track.setdefault(note["track"], []).append(note)

    for track_idx in range(track_count):
        offset = flp_format.skip_foreign_midi_chunks(data, offset)
        if offset + 8 > len(data) or data[offset:offset + 4] != b"MTrk":
            raise MidiFileError("MIDI_INVALID", f"bad MIDI track chunk at track {track_idx}")
        length = struct.unpack(">I", data[offset + 4:offset + 8])[0]
        p, end = offset + 8, offset + 8 + length
        if end > len(data):
            raise MidiFileError("MIDI_INVALID", f"truncated MIDI track chunk at track {track_idx}")
        offset = end
        now = 0
        status = 0
        last_channel_status = 0
        meta_cancelled = False
        track_name = None
        instrument_name = None
        while p < end:
            delta, p = flp_format._read_vlq(data, p, end)
            now += delta
            if p >= end:
                raise MidiFileError("MIDI_INVALID", "truncated MIDI event")
            b = data[p]
            if b & 0x80:
                if b >= 0xF0:
                    p += 1
                    if b == 0xFF:
                        status = 0
                        meta_cancelled = True
                        if p >= end:
                            raise MidiFileError("MIDI_INVALID", "truncated MIDI meta event")
                        meta_type = data[p]
                        p += 1
                        ml, p = flp_format._read_vlq(data, p, end)
                        if p + ml > end:
                            raise MidiFileError("MIDI_INVALID", "truncated MIDI meta payload")
                        payload = data[p:p + ml]
                        p += ml
                        if meta_type == 0x03 and track_name is None:
                            track_name = _decode_text(payload)
                        elif meta_type == 0x04 and instrument_name is None:
                            instrument_name = _decode_text(payload)
                        elif meta_type == 0x51 and len(payload) == 3:
                            us_per_beat = (payload[0] << 16) | (payload[1] << 8) | payload[2]
                            if us_per_beat > 0:
                                tempos.append({"beat": round(now / ppq, 6), "bpm": round(60_000_000 / us_per_beat, 3)})
                        elif meta_type == 0x58 and len(payload) >= 2 and payload[0] and payload[1] <= 7:
                            time_signatures.append({
                                "beat": round(now / ppq, 6),
                                "numerator": payload[0],
                                "denominator": 1 << payload[1],
                            })
                        elif meta_type == 0x59 and len(payload) == 2:
                            sf = struct.unpack("b", payload[:1])[0]
                            mi = payload[1]
                            if -7 <= sf <= 7:
                                name = (_MINOR_NAMES if mi else _KEY_NAMES)[sf + 7] + (" minor" if mi else " major")
                                key_signatures.append({"beat": round(now / ppq, 6), "key": name})
                        continue
                    if b in (0xF0, 0xF7):
                        status = last_channel_status = 0
                        meta_cancelled = False
                        ml, p = flp_format._read_vlq(data, p, end)
                        if p + ml > end:
                            raise MidiFileError("MIDI_INVALID", "truncated MIDI sysex payload")
                        p += ml
                        continue
                    if b in (0xF1, 0xF3):
                        status = last_channel_status = 0
                        meta_cancelled = False
                        p += 1
                        continue
                    if b == 0xF2:
                        status = last_channel_status = 0
                        meta_cancelled = False
                        p += 2
                        continue
                    if b in (0xF4, 0xF5, 0xF6):
                        status = last_channel_status = 0
                        meta_cancelled = False
                        continue
                    continue
                status = last_channel_status = b
                meta_cancelled = False
                p += 1
            elif status == 0:
                if meta_cancelled and last_channel_status:
                    status = last_channel_status
                    meta_cancelled = False
                else:
                    raise MidiFileError("MIDI_INVALID", "MIDI data byte without running status")
            kind = status & 0xF0
            nbytes = 1 if kind in (0xC0, 0xD0) else 2
            p += nbytes
        tnotes = notes_by_track.get(track_idx, [])
        tracks_meta.append({
            "track": track_idx,
            "name": track_name,
            "instrument": instrument_name,
            "notes": len(tnotes),
            "channels": sorted({n["channel"] for n in tnotes}),
            "key_min": min((n["key"] for n in tnotes), default=None),
            "key_max": max((n["key"] for n in tnotes), default=None),
            "end_beat": round(max(((n["position"] + n["length"]) / ppq for n in tnotes), default=0.0), 6),
        })

    duration = round(max((t["end_beat"] for t in tracks_meta), default=0.0), 6)
    return {
        "format": fmt,
        "ppq": ppq,
        "track_count": track_count,
        "tempo_bpm": tempos[0]["bpm"] if tempos else None,
        "tempos": tempos,
        "time_signatures": time_signatures,
        "key_signatures": key_signatures,
        "total_notes": len(raw_notes),
        "duration_beats": duration,
        "tracks": tracks_meta,
        "warnings": warnings,
    }


def read_midi(path: Path, *, track: int | None = None, midi_channel: int | None = None,
              from_beat: float | None = None, to_beat: float | None = None,
              offset: int = 0, limit: int = DEFAULT_READ_LIMIT) -> dict:
    """Read paginated notes from a Standard MIDI File in beat units."""
    data = _load_bytes(path)
    meta = inspect_midi(path)
    ppq = meta["ppq"]
    raw_notes, warnings = flp_format.read_midi_notes_with_warnings(data, ppq, track=track, midi_channel=midi_channel)
    selected = []
    for note in raw_notes:
        start_beats = note["position"] / ppq
        if from_beat is not None and start_beats < from_beat:
            continue
        if to_beat is not None and start_beats >= to_beat:
            continue
        selected.append({
            "start_beats": round(start_beats, 6),
            "length_beats": round(note["length"] / ppq, 6),
            "key": note["key"],
            "velocity": note["velocity"],
            "track": note["track"],
            "midi_channel": note["channel"],
        })
    page = selected[offset:offset + limit]
    end = offset + len(page)
    ts = meta["time_signatures"][0] if meta["time_signatures"] else None
    return {
        "ppq": ppq,
        "tempo_bpm": meta["tempo_bpm"],
        "time_signature": [ts["numerator"], ts["denominator"]] if ts else None,
        "total": len(selected),
        "returned": len(page),
        "offset": offset,
        "next_offset": end if end < len(selected) else None,
        "warnings": warnings,
        "notes": page,
    }


def _check_num(value: object, label: str, *, minimum: float, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MidiFileError("INVALID_ARGUMENT", f"{label} must be a finite number")
    val = float(value)
    if val < minimum or (maximum is not None and val > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise MidiFileError("INVALID_ARGUMENT", f"{label} must be within {bound}")
    return val


def write_midi(path: Path, notes: list[dict], *, bpm: float = 120.0, ppq: int = 480,
               time_signature: tuple[int, int] | list[int] = (4, 4),
               track_name: str | None = None, midi_channel: int = 0) -> dict:
    """Write a new Format 0 Standard MIDI File; refuses to overwrite an existing file."""
    if path.exists():
        raise MidiFileError("OUTPUT_EXISTS", f"refusing to overwrite existing file: {path.name}")
    bpm = _check_num(bpm, "bpm", minimum=10.0, maximum=522.0)
    if type(ppq) is not int or not 24 <= ppq <= 1920:
        raise MidiFileError("INVALID_ARGUMENT", "ppq must be an integer within 24..1920")
    if type(midi_channel) is not int or not 0 <= midi_channel <= 15:
        raise MidiFileError("INVALID_ARGUMENT", "midi_channel must be an integer within 0..15")
    if not isinstance(time_signature, (list, tuple)) or len(time_signature) != 2:
        raise MidiFileError("INVALID_ARGUMENT", "time_signature must be [numerator, denominator]")
    num, den = time_signature
    if type(num) is not int or not 1 <= num <= 32 or type(den) is not int or den not in VALID_DENOMINATORS:
        raise MidiFileError("INVALID_ARGUMENT", "time_signature must have numerator 1..32 and denominator power of two (1..32)")
    if track_name is not None and (not isinstance(track_name, str) or not track_name or "\x00" in track_name or len(track_name) > 128):
        raise MidiFileError("INVALID_ARGUMENT", "track_name must be non-empty text of at most 128 characters without NUL")
    if not isinstance(notes, list) or not 1 <= len(notes) <= MAX_WRITE_NOTES:
        raise MidiFileError("INVALID_ARGUMENT", f"notes must be a list of 1..{MAX_WRITE_NOTES} objects")

    events: list[tuple[int, int, bytes]] = []
    if track_name is not None:
        raw_name = track_name.encode("utf-8")
        events.append((0, -3, b"\xFF\x03" + _encode_vlq(len(raw_name)) + raw_name))
    us_per_beat = max(1, round(60_000_000 / bpm))
    events.append((0, -2, b"\xFF\x51\x03" + us_per_beat.to_bytes(3, "big")))
    den_pow = int(math.log2(den))
    events.append((0, -1, bytes([0xFF, 0x58, 0x04, num, den_pow, 24, 8])))

    max_tick = 0
    spans: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
    allowed_note_keys = {"start_beats", "length_beats", "key", "velocity", "midi_channel"}
    for idx, item in enumerate(notes):
        if not isinstance(item, dict) or set(item) - allowed_note_keys or not {"start_beats", "length_beats", "key"} <= set(item):
            raise MidiFileError("INVALID_ARGUMENT", f"notes[{idx}] must be {{start_beats, length_beats, key, velocity?, midi_channel?}}")
        start_b = _check_num(item["start_beats"], f"notes[{idx}].start_beats", minimum=0.0, maximum=MAX_BEATS)
        len_b = _check_num(item["length_beats"], f"notes[{idx}].length_beats", minimum=1e-4, maximum=MAX_BEATS - start_b)
        key = item["key"]
        vel = item.get("velocity", 100)
        ch = item.get("midi_channel", midi_channel)
        if type(key) is not int or not 0 <= key <= 127:
            raise MidiFileError("INVALID_ARGUMENT", f"notes[{idx}].key must be an integer within 0..127")
        if type(vel) is not int or not 1 <= vel <= 127:
            raise MidiFileError("INVALID_ARGUMENT", f"notes[{idx}].velocity must be an integer within 1..127")
        if type(ch) is not int or not 0 <= ch <= 15:
            raise MidiFileError("INVALID_ARGUMENT", f"notes[{idx}].midi_channel must be an integer within 0..15")
        start_tick = round(start_b * ppq)
        end_tick = max(start_tick + 1, round((start_b + len_b) * ppq))
        max_tick = max(max_tick, end_tick)
        spans.setdefault((ch, key), []).append((start_tick, end_tick, idx))
        events.append((start_tick, 1, bytes([0x90 | ch, key, vel])))
        events.append((end_tick, 0, bytes([0x80 | ch, key, 0])))

    for (ch, key), rows in spans.items():
        rows.sort()
        for (_, end_a, a), (start_b, _, b) in zip(rows, rows[1:]):
            if start_b < end_a:
                raise MidiFileError("OVERLAPPING_NOTES", f"notes[{a}] and notes[{b}] overlap on key {key}, MIDI channel "
                                    f"{ch}: a MIDI file cannot tell which one ends first; shorten one or use another channel")

    events.sort(key=lambda row: (row[0], row[1]))
    track_bytes = bytearray()
    prev_tick = 0
    for tick, _priority, payload in events:
        track_bytes.extend(_encode_vlq(tick - prev_tick))
        track_bytes.extend(payload)
        prev_tick = tick
    track_bytes.extend(b"\x00\xFF\x2F\x00")

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, ppq)
    data = header + b"MTrk" + struct.pack(">I", len(track_bytes)) + bytes(track_bytes)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "xb") as handle:  # exclusive create: never overwrite
            handle.write(data)
    except FileExistsError:
        raise MidiFileError("OUTPUT_EXISTS", f"refusing to overwrite existing file: {path.name}") from None
    return {
        "path": str(path),
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "ppq": ppq,
        "bpm": bpm,
        "time_signature": [num, den],
        "note_count": len(notes),
        "duration_beats": round(max_tick / ppq, 6),
    }
