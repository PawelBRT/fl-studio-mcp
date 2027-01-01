"""Minimal FL Studio 2026 project (.flp) reader/writer for arrangement building.

Evidence base: projects saved by FL 26 parse to the
exact end of the data chunk and re-serialise byte-identically. A clip appended
with `PlaylistItem` opened in FL 26.1.7 at the expected bar and track.

Format notes that are EVIDENCE:
  * Events: id<64 -> 1 byte, <128 -> 2, <192 -> 4, else varint length + data.
    Exception in FL 2026: id 172 carries 3 bytes (with 4 the stream desyncs).
  * Event 233 = playlist items, 88-byte records (FL 2026).
      0  u32 position (ticks, header PPQ)    4  u16 base (0x5000)
      6  u16 item index: base+N -> pattern N; < base -> channel N
         (audio clip channel type 4, automation clip channel type 5)
      8  u32 length (ticks)                 12  u16 499 - track index
     24/28 audio: f32 offsets in ms; pattern: u32 offsets in ticks,
         pattern automatic-length sentinel 0xffffffff (not float -1).
     32  u32 per-item counter (FL writes distinct values)
  * Channel block: 64 = channel index (u16), 21 = type (0 sampler,
    2 plugin, 4 audio clip, 5 automation), 203 = name, 196 = sample path
    (UTF-16LE). 156 = tempo * 1000.
HYPOTHESES: bytes 16..23 and 36..87 of an item are copied from a template item
and not interpreted; selection/mute flags likely live in 16..23.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path

ITEM_SIZE = 88
PATTERN_BASE = 0x5000
MAX_TRACK = 499
# Exact saved-file profiles only; 5653 compatibility evidence and limitations:
# earlier test record. Alignment alone proves no layout.
# 26.2.3: a 26.1.7 project saved again by it keeps the 88-byte records, only the clip counters are renumbered
PLAYLIST_PROFILE_VERSIONS = frozenset({'26.1.6.5639', '26.1.7.5653', '26.1.7.5654', '26.2.3.5893'})
_FIXED = {172: 3}
# Channel levels: Event 219 = 6 x u32 (pan, volume, ...);
# volume 0..12800 where 12800 = volume_normalized 1.0. Sampler (0), plugin generator (2)
# and audio-clip (4) channels are matched to live readings; automation (5) is not touched.
CHANNEL_LEVELS_EVENT = 219
CHANNEL_LEVELS_SIZE = 24
CHANNEL_VOLUME_MAX_RAW = 12800
CHANNEL_VOLUME_TYPES = frozenset({0, 2, 4})
CHANNEL_FILTER_MIN_RAW = 0
CHANNEL_FILTER_MAX_RAW = 256  # proven live 28.12.2026: 0 closed, 256 fully open; FL does not clamp
CHANNEL_KNOB_FCUT_RID = 2
CHANNEL_KNOB_FRES_RID = 3
CHANNEL_PLUGIN_PARAM_MAX = 4095  # keeps 0x8000 + param_index in 0x8000..0x8FFF (b5 0x80..0x8F, below MIDI CC 0x90)
CHANNEL_ENVELOPE_EVENT = 218
CHANNEL_ENVELOPE_SIZE = 68
CHANNEL_ENVELOPE_COUNT = 5
CHANNEL_ENVELOPE_SLOTS = {
    'pan': 0,
    'volume': 1,
    'cutoff': 2,
    'resonance': 3,
    'pitch': 4,
}
CHANNEL_ENVELOPE_NAMES = ('pan', 'volume', 'cutoff', 'resonance', 'pitch')
CHANNEL_ENVELOPE_VOLUME_SLOT = 1
CHANNEL_ENVELOPE_TIME_MIN_RAW = 100
CHANNEL_ENVELOPE_TIME_MAX_RAW = 65536
CHANNEL_ENVELOPE_SUSTAIN_MIN_RAW = 0
CHANNEL_ENVELOPE_SUSTAIN_MAX_RAW = 128
CHANNEL_ENVELOPE_AMOUNT_MIN_RAW = -128
CHANNEL_ENVELOPE_AMOUNT_MAX_RAW = 128
CHANNEL_ENVELOPE_LFO_SHAPE_MIN_RAW = 0
CHANNEL_ENVELOPE_LFO_SHAPE_MAX_RAW = 2
CHANNEL_ENVELOPE_TENSION_MIN_RAW = -101
CHANNEL_ENVELOPE_TENSION_MAX_RAW = 100
CHANNEL_ENVELOPE_VOLUME_FIELDS = ('enabled', 'attack', 'hold', 'decay', 'sustain', 'release')


def envelope_seconds(raw: int) -> float:
    """Stage time of the volume envelope, fitted to FL renders: within 1% from raw 6000 up, rougher below."""
    return max(0.0, 0.064 * 1000 ** (raw / 65536) - 0.0587)


CHANNEL_ENVELOPE_VOLUME_OFFSETS = {
    'enabled': 4,
    'attack': 12,
    'hold': 16,
    'decay': 20,
    'sustain': 24,
    'release': 28,
}
# All writable event 218 fields (byte @0 flags left untouched). Limit sources:
# - enabled (-1/0): FL-saved files and FL 26.2.3 volume renders (28.12.2026)
# - time fields (100..65536): FL-saved min 100; attack/hold/decay/release/predelay/lfo_speed measured on shared curve
# - sustain (0..128): measured 0, 50, 64, 128 = raw/128 on FL 26.2.3
# - amount / lfo_amount (-128..128): measured -128..+128 on pitch/pan/volume/cutoff/resonance in FL 26.2.3
# - lfo_shape (0..2): measured 0 sine, 1 triangle, 2 square in FL 26.2.3
# - tensions (-101..100): attack measured -100, 0, +100; -101 observed in FL-saved volume release_tension
CHANNEL_ENVELOPE_OFFSETS = {
    'enabled': 4,
    'predelay': 8,
    'attack': 12,
    'hold': 16,
    'decay': 20,
    'sustain': 24,
    'release': 28,
    'amount': 32,
    'lfo_predelay': 36,
    'lfo_attack': 40,
    'lfo_amount': 44,
    'lfo_speed': 48,
    'lfo_shape': 52,
    'attack_tension': 56,
    'decay_tension': 60,
    'release_tension': 64,
}
CHANNEL_ENVELOPE_FIELDS = tuple(CHANNEL_ENVELOPE_OFFSETS)
CHANNEL_ENVELOPE_TIME_FIELDS = (
    'predelay', 'attack', 'hold', 'decay', 'release',
    'lfo_predelay', 'lfo_attack', 'lfo_speed',
)
CHANNEL_ENVELOPE_SIGNED_FIELDS = frozenset({
    'amount', 'lfo_amount', 'attack_tension', 'decay_tension', 'release_tension',
})
_CHANNEL_ENVELOPE_BASE_DEFAULT = {
    'enabled': False,
    'predelay': 100,
    'attack': 20000,
    'hold': 20000,
    'decay': 30000,
    'sustain': 50,
    'release': 20000,
    'amount': 0,
    'lfo_predelay': 100,
    'lfo_attack': 20000,
    'lfo_amount': 0,
    'lfo_speed': 32950,
    'lfo_shape': 0,
    'attack_tension': 0,
    'decay_tension': 0,
    'release_tension': 0,
}
CHANNEL_ENVELOPE_DEFAULTS = {
    'pan': dict(_CHANNEL_ENVELOPE_BASE_DEFAULT),
    'volume': {**_CHANNEL_ENVELOPE_BASE_DEFAULT, 'release_tension': -101},
    'cutoff': dict(_CHANNEL_ENVELOPE_BASE_DEFAULT),
    'resonance': dict(_CHANNEL_ENVELOPE_BASE_DEFAULT),
    'pitch': dict(_CHANNEL_ENVELOPE_BASE_DEFAULT),
}
CHANNEL_ENVELOPE_TYPES = frozenset({0})  # sampler: the only type measured in FL (renders of 28.12.2026)
MAX_CHANNELS = 500  # clone_channel_from refuses to grow a project past this (no observed file is near it)
CHANNEL_LEVEL_MIN, CHANNEL_LEVEL_MAX = 0.1, 4.0  # allowed multiplier of the template's volume
# Sampler sample path: Event 196 = UTF-16LE path + NUL, sampler channels only.
SAMPLER_TYPE = 0
SAMPLE_PATH_EVENT = 196
# Mixer insert volume: Event 225 = 12-byte records
# (u32 0, u8 id, u8 0x1f, u16 slot, u32 value); id 0xC0 = volume, slot = 0x7000 + insert * 64.
# raw / 16000 = live volume_normalized (0.8 = 0 dB = 12800); proven on 7 inserts / 4 distinct values.
MIXER_EVENT = 225
MIXER_RECORD_SIZE = 12
MIXER_PARAM_KIND = 0x1F
MIXER_SEND_KIND = 0x20
MIXER_VOLUME_ID = 0xC0
MIXER_PAN_ID = 0xC1
MIXER_STEREO_SEP_ID = 0xC2
MIXER_EQ_GAIN_IDS = (0xD0, 0xD1, 0xD2)
MIXER_EQ_FREQ_IDS = (0xD8, 0xD9, 0xDA)
MIXER_EQ_WIDTH_IDS = (0xE0, 0xE1, 0xE2)
MIXER_EQ_BANDS = ('low', 'mid', 'high')
MIXER_EQ_DEFAULT_FREQS = (5777, 33145, 55825)
MIXER_EQ_DEFAULT_WIDTH = 17500
MIXER_FX_ENABLED_ID = 0
MIXER_FX_MIX_ID = 1
MIXER_FX_SLOT_COUNT = 10  # without event 53
MIXER_FX_SLOT_COUNT_MAX = 25  # FL 2026.2; only 10 was seen in a file so far
MIXER_FX_SLOT_TOTAL_EVENT = 53  # FL 26.2: one byte right after event 236, number of slots of the insert
MIXER_FX_SLOT_EVENT = 98
MIXER_FX_PLUGIN_EVENT = 201
MIXER_FX_STATE_EVENT = 213
MIXER_FX_ALLOWED_SLOT_EVENTS = frozenset({201, 212, 203, 155, 128, 41, 213})
MIXER_SEND_MASK_EVENT = 235
MIXER_DEFAULT_VOLUME_RAW = 12800
MIXER_DEFAULT_SLOT_MIX_RAW = 12800
MIXER_SLOT_MIX_MAX_RAW = 12800  # live 27.12.2026: 0% = 0, 100% = 12800
MIXER_PAN_MIN_RAW, MIXER_PAN_MAX_RAW = -6400, 6400  # live 27.12.2026: raw = pan * 6400 (-1..1)
MIXER_STEREO_SEP_MIN_RAW, MIXER_STEREO_SEP_MAX_RAW = -64, 64  # live 27.12.2026: raw = stereo_separation * 64 (-1..1), same sign as FL's own API
MIXER_VOLUME_MAX_RAW = 12800  # kept for mixer_levels multiplier cap; mixer_params uses MIXER_PARAM_VOLUME_MAX_RAW
MIXER_PARAM_VOLUME_MAX_RAW = 16000  # live 27.12.2026: raw = volume_normalized * 16000 (1.0 = +5.6 dB)
MIXER_EQ_GAIN_MIN_RAW, MIXER_EQ_GAIN_MAX_RAW = -1800, 1800  # live 27.12.2026: raw = dB * 100
MIXER_EQ_FREQ_MIN_RAW, MIXER_EQ_FREQ_MAX_RAW = 0, 65536  # live 27.12.2026: raw = normalized * 65536 (10 Hz..16 kHz)
MIXER_EQ_WIDTH_MIN_RAW, MIXER_EQ_WIDTH_MAX_RAW = 0, 65536  # live 28.12.2026: raw = value * 65536
MIXER_FLAG_POLARITY = 0x1        # event 236 second u32, bit 0 (live 28.12.2026)
MIXER_FLAG_SWAP_CHANNELS = 0x2   # event 236 second u32, bit 1 (live 28.12.2026)
MIXER_FLAG_SLOTS_ENABLED = 0x4   # event 236 second u32, bit 2 (live 28.12.2026)
MIXER_SWITCH_BITS = (
    ('polarity', MIXER_FLAG_POLARITY),
    ('swap_channels', MIXER_FLAG_SWAP_CHANNELS),
    ('slots_enabled', MIXER_FLAG_SLOTS_ENABLED),
)
MIXER_SEND_MAX_RAW = 16000  # live 27.12.2026: raw = send_level_normalized * 16000 (0.8 = 12800 default)
MIXER_SLOT_BASE = 0x7000
MIXER_SLOT_BASE_HIGH = 0x8000
MIXER_SLOT_BASE_LEGACY = 0x2000
MIXER_SLOT_BASE_LEGACY_HIGH = 0x3000
MIXER_CURRENT_INSERT = 501
MIXER_INSERT_MAX = 126
MIXER_WRAPPER_NAME = "fruity wrapper"
MIXER_LEVEL_MIN, MIXER_LEVEL_MAX = 0.1, 4.0
# Automation events: Event 223 (inside a pattern block, after its event 65) holds
# recorded points as 12-byte records <u32 tick, u32 control id, u32 value>; event 216 (project level) holds 12-byte
# records of INITIAL control values <u32 tick 0, u32 control id, u32 value>. ONE FL-written pair of files proves this
# (mixer insert 16 volume 0.8 -> 0.5 at tick 1346).
AUTOMATION_EVENT = 223
AUTOMATION_INITIAL_EVENT = 216
AUTOMATION_LINK_EVENT = 227
TEMPO_CONTROL_ID = 0x40000005   # event 227 of a clip that automates the project tempo (7 factory projects)
AUTOMATION_CLIP_EVENT = 234  # an automation clip's points: 21 bytes, count at 17, 24 bytes per point, 112 bytes
AUTOMATION_CLIP_CHANNEL_TYPE = 5
AUTOMATION_CLIP_HEAD = 21
AUTOMATION_CLIP_POINT = struct.Struct('<ddfI')  # beats after the point before, value 0..1, tension, shape (low byte)
AUTOMATION_CLIP_TAIL = 112
AUTOMATION_CLIP_MAX_POINTS = 4096
AUTOMATION_CLIP_SHAPES = {'curve': 0, 'hold': 2}  # the shapes this package writes; others are read as numbers
AUTOMATION_LINK_SIZE = 20  # <HHIIII: (flags, channel_index, src_id, control_id, u12, u16)
AUTOMATION_LINK_DEFAULT_U12 = 8
AUTOMATION_LINK_DEFAULT_U16 = 469
AUTOMATION_FX_PARAM_KIND = 0x80
MIXER_FX_PARAM_MAX = 4095  # keeps 0x8000 + param_index in 0x8000..0x8FFF (FL 26.2.3: 0x7140812c = ins 5 slot 0 param 300; demos: ZgeViz 512..814)
AUTOMATION_RECORD_SIZE = 12
AUTOMATION_MIXER_VOLUME_ID = 0x70001FC0   # midi.REC_Mixer_Vol; + insert << 22 (REC_ItemRange * (insert << 6))
AUTOMATION_VOLUME_SCALE = 16000           # raw = round(normalised * 16000): 0.8 -> 12800, 0.5 -> 8000 (both FL-written)
AUTOMATION_MAX_TICK = 0x7FFFFFFF
# Pattern length: ("Pattern length and the automation lane"). A pattern whose length (or name, or colour)
# is not the default gets ONE property block `65 <pattern>, [193 name], 150, 157, 158, 148, 33, 34, 46, 45, 168, 101,
# 205, 164, 52, 171, 252, 253` placed after the first channel block (before the second event 64). Event 164 (u32) is the
# length in ticks and event 148 (u16 length, u16 1536) repeats it; seen in 5 FL-written files (one pattern each, PPQ 96),
# proven by a pair of files (pattern 6: 64 -> 32 steps = 1536 -> 768 ticks).
PATTERN_NAME_EVENT = 193
PATTERN_RANGE_EVENT = 148
PATTERN_LENGTH_EVENT = 164
PATTERN_CURRENT_EVENT = 67
PATTERN_SCORE_EVENTS = frozenset({223, 224})
PATTERN_PROPERTY_END_EVENT = 253
PATTERN_PROPERTY_ALLOWED_EVENTS = frozenset({
    193, 150, 157, 158, 148, 33, 34, 46, 45, 168, 101, 205, 164, 52, 171, 252, 253,
})
PATTERN_LENGTH_MAX_TICKS = 0xFFFF   # event 148 stores the length in a u16
_PATTERN_RANGE_SECOND = 1536        # second u16 of event 148: 1536 in all 5 FL-written blocks, even for a 768 pattern
# Playlist time markers, machine identity, remote links, Layer channels, and modern playlist tracks.
MARKER_TIME_EVENT = 148
MARKER_NAME_EVENT = 205
ARRANGEMENT_INDEX_EVENT = 99
MACHINE_SIGNATURE_EVENT = 200
REMOTE_LINK_EVENT = 226
REMOTE_LINK_SIZE = 20
LAYER_CHANNEL_TYPE = 3
LAYER_CHILD_EVENT = 94
CHANNEL_GROUP_NAME_EVENT = 231
CHANNEL_GROUP_ACTIVE_EVENT = 146
CHANNEL_GROUP_INDEX_EVENT = 145
CHANNEL_GROUP_NAME_MAX_LEN = 64
CHANNEL_GROUP_RESERVED_NAMES = frozenset({'all', 'unsorted', 'audio', 'automation'})
PLAYLIST_TRACK_EVENT = 238
PLAYLIST_TRACK_MODERN_SIZE = 70
MARKER_TYPES = {
    0: "normal",
    1: "marker_loop",
    2: "skip",
    3: "pause",
    4: "loop",
    5: "start",
    6: "pattern_length",
    8: "time_signature",
    11: "pattern_loop",
}
MARKER_MAX_TICKS = 0xFFFFFF
MARKER_NAME_MAX_LEN = 64
MARKER_EDITABLE_TYPES = frozenset({0})
MARKER_READ_ONLY_TYPES = tuple(
    name for code, name in sorted(MARKER_TYPES.items()) if code not in MARKER_EDITABLE_TYPES
)
MARKER_SUB_EVENTS = frozenset({33, 34, 45, 46, 101, 168})
_NORMAL_MARKER_DEFAULT_SUB_EVENTS = (
    (33, b"\x04"),
    (34, b"\x04"),
    (46, b"\x00"),
    (45, b"\x00"),
    (168, b"\x00\x00\x00\x00"),
    (101, b"\x00\x00"),
)
_WRAPPER_EXTENSIONS = (".vst3", ".dll", ".vst", ".clap")


def validate_marker_name(name: object) -> str:
    """Validate an arrangement marker name against what FL Studio stores in event 205."""
    if not isinstance(name, str):
        raise FlpError("marker name must be text")
    if not name.strip():
        raise FlpError("marker name must be non-empty")
    if name != name.strip():
        raise FlpError("marker name must not have leading or trailing whitespace")
    if len(name) > MARKER_NAME_MAX_LEN:
        raise FlpError(f"marker name must be at most {MARKER_NAME_MAX_LEN} characters")
    for ch in name:
        code = ord(ch)
        if code == 0 or code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            raise FlpError("marker name must not contain NUL or control characters")
        if 0xD800 <= code <= 0xDFFF:
            raise FlpError("marker name must not contain UTF-16 surrogates")
    try:
        (name + "\x00").encode("utf-16-le")
    except UnicodeEncodeError as exc:
        raise FlpError(f"marker name cannot be encoded as UTF-16LE: {exc}") from exc
    return name


def _validate_marker_ticks(ticks: object) -> int:
    if type(ticks) is not int or not 0 <= ticks <= MARKER_MAX_TICKS:
        raise FlpError(f"marker ticks must be an integer within 0..{MARKER_MAX_TICKS}")
    return ticks


def _decode_strict_utf16le_nul(raw: bytes, label: str) -> str:
    """Decode a NUL-terminated UTF-16LE payload strictly; refuses ANSI/odd-length/embedded-NUL bytes."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 2 or len(raw) % 2 != 0:
        raise FlpError(f"{label} must be an even-length NUL-terminated UTF-16LE string")
    if raw[-2:] != b"\x00\x00":
        raise FlpError(f"{label} is not NUL-terminated UTF-16LE")
    try:
        text = raw[:-2].decode("utf-16-le")
    except UnicodeDecodeError as exc:
        raise FlpError(f"{label} is not valid UTF-16LE: {exc}") from exc
    if "\x00" in text:
        raise FlpError(f"{label} contains an embedded NUL character")
    return text


def validate_channel_group_name(name: object) -> str:
    """Validate a custom channel group name written to event 231."""
    if not isinstance(name, str):
        raise FlpError("channel group name must be text")
    if not name.strip():
        raise FlpError("channel group name must be non-empty")
    if name != name.strip():
        raise FlpError("channel group name must not have leading or trailing whitespace")
    if len(name) > CHANNEL_GROUP_NAME_MAX_LEN:
        raise FlpError(f"channel group name must be at most {CHANNEL_GROUP_NAME_MAX_LEN} characters")
    for ch in name:
        code = ord(ch)
        if code == 0 or code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            raise FlpError("channel group name must not contain NUL or control characters")
        if 0xD800 <= code <= 0xDFFF:
            raise FlpError("channel group name must not contain UTF-16 surrogates")
    if name.casefold() in CHANNEL_GROUP_RESERVED_NAMES:
        raise FlpError(
            f"channel group name {name!r} is reserved (FL's special handling of "
            "'All', 'Unsorted', 'Audio', and 'Automation' is unproven and refused)"
        )
    try:
        (name + "\x00").encode("utf-16-le")
    except UnicodeEncodeError as exc:
        raise FlpError(f"channel group name cannot be encoded as UTF-16LE: {exc}") from exc
    return name


class FlpError(ValueError):
    pass


def _size(event_id: int) -> int | None:
    if event_id in _FIXED:
        return _FIXED[event_id]
    if event_id < 64:
        return 1
    if event_id < 128:
        return 2
    if event_id < 192:
        return 4
    return None


@dataclass
class Project:
    fmt: int
    channels: int
    ppq: int
    events: list[tuple[int, bytes]]

    # -- serialisation -------------------------------------------------
    @classmethod
    def parse(cls, data: bytes) -> "Project":
        if len(data) < 22:
            raise FlpError('truncated FLP header')
        if data[:4] != b"FLhd":
            raise FlpError("not an FLP file")
        header_len = struct.unpack_from("<I", data, 4)[0]
        if header_len != 6:
            raise FlpError('unsupported FLP header length; refusing to lose header data')
        fmt, nch, ppq = struct.unpack_from("<hHH", data, 8)
        o = 8 + header_len
        if data[o:o + 4] != b"FLdt":
            raise FlpError("missing FLdt chunk")
        end = o + 8 + struct.unpack_from("<I", data, o + 4)[0]
        if end != len(data):
            raise FlpError("data chunk length does not match file size")
        o += 8
        events: list[tuple[int, bytes]] = []
        while o < end:
            eid = data[o]
            o += 1
            n = _size(eid)
            if n is None:
                n = shift = 0
                while True:
                    if o >= end:
                        raise FlpError(f'truncated length for event {eid}')
                    if shift >= 35:
                        raise FlpError(f'oversized length varint for event {eid}')
                    b = data[o]
                    o += 1
                    if shift == 28 and b > 0x0F:
                        raise FlpError(f'event {eid} length exceeds uint32')
                    n |= (b & 0x7F) << shift
                    shift += 7
                    if not b & 0x80:
                        break
            if o + n > end:
                raise FlpError(f"event {eid} overruns the data chunk")
            events.append((eid, data[o:o + n]))
            o += n
        return cls(fmt, nch, ppq, events)

    def serialize(self) -> bytes:
        body = bytearray()
        for eid, value in self.events:
            body.append(eid)
            n = _size(eid)
            if n is None:
                length = len(value)
                while True:
                    b = length & 0x7F
                    length >>= 7
                    body.append(b | (0x80 if length else 0))
                    if not length:
                        break
            elif len(value) != n:
                raise FlpError(f"event {eid} must carry {n} bytes")
            body += value
        head = struct.pack("<4sIhHH", b"FLhd", 6, self.fmt, self.channels, self.ppq)
        return head + struct.pack("<4sI", b"FLdt", len(body)) + bytes(body)

    # -- queries -------------------------------------------------------
    @property
    def version(self) -> str | None:
        for eid, v in self.events:
            if eid == 199:
                return v.rstrip(b"\x00").decode("ascii", "replace")
        return None

    @property
    def tempo(self) -> float | None:
        for eid, v in self.events:
            if eid == 156:
                return int.from_bytes(v, "little") / 1000
        return None

    def _machine_signature(self) -> bytes | None:
        """Single non-empty event 200 payload identifying the FL installation/machine, else None."""
        found = [v for eid, v in self.events if eid == MACHINE_SIGNATURE_EVENT]
        if len(found) != 1 or not found[0]:
            return None
        return found[0]

    def meter(self) -> tuple[int, int]:
        """The project's own (numerator, denominator); 4/4 when the file does not say.

        Event 18 is not the denominator but the sixteenths in one beat: FL 26.2.3 writes 2 for x/8, and a file with
        17 = 6 and 18 = 2 plays bars of 6/8."""
        first = {event: next((v[0] for eid, v in self.events if eid == event and v), 4) for event in (17, 18)}
        if first[18] not in (1, 2, 4, 8):
            raise FlpError(f"unknown time signature in the project file (event 18 = {first[18]})")
        return first[17] or 4, 16 // first[18]

    def markers(self) -> list[dict]:
        """Playlist time markers (event 148 outside pattern property blocks, name in event 205).

        Event 148 packs ticks in the lower 24 bits and marker type in the upper byte.
        Unknown marker types are returned as raw integers.
        """
        prop_ranges = [(b, e) for b, e, _ in self._pattern_blocks()]
        prop_idx = 0
        try:
            num, den = self.meter()
        except FlpError:   # unknown meter: ticks and times stay right, bars are left out
            num, den = 0, 1
        ticks_per_bar = self.ppq * num * 4 // den if self.ppq > 0 else 0
        tempo = self.tempo
        arr_count = sum(1 for eid, _ in self.events if eid == ARRANGEMENT_INDEX_EVENT)
        current_arr = 0
        out: list[dict] = []
        n_events = len(self.events)
        for k, (eid, val) in enumerate(self.events):
            if eid == ARRANGEMENT_INDEX_EVENT and len(val) == 2:
                current_arr = struct.unpack('<H', val)[0]
                continue
            if eid != MARKER_TIME_EVENT:
                continue
            while prop_idx < len(prop_ranges) and prop_ranges[prop_idx][1] <= k:
                prop_idx += 1
            if prop_idx < len(prop_ranges) and prop_ranges[prop_idx][0] <= k < prop_ranges[prop_idx][1]:
                continue
            if len(val) != 4:
                continue
            raw = struct.unpack('<I', val)[0]
            ticks = raw & 0xFFFFFF
            mtype = (raw >> 24) & 0xFF
            name = ''
            for j in range(k + 1, min(k + 16, n_events)):
                nxt_id, nxt_val = self.events[j]
                if nxt_id in (MARKER_TIME_EVENT, PLAYLIST_TRACK_EVENT, 236, ARRANGEMENT_INDEX_EVENT, 233, 64, 65):
                    break
                if nxt_id == MARKER_NAME_EVENT:
                    name = _decode_flp_text(nxt_val)
                    break
            bar: int | float | None = None
            if ticks_per_bar > 0:
                bar_f = 1.0 + ticks / ticks_per_bar
                bar = int(round(bar_f)) if abs(bar_f - round(bar_f)) < 1e-9 else round(bar_f, 6)
            time_s = round(ticks_to_ms(ticks, self.ppq, tempo) / 1000.0, 6) if (tempo and self.ppq) else None
            entry: dict = {
                'ticks': ticks,
                'time_s': time_s,
                'bar': bar,
                'name': name,
                'type': MARKER_TYPES.get(mtype, mtype),
            }
            if arr_count > 1:
                entry['arrangement'] = current_arr
            out.append(entry)
        return out

    def _playlist_marker_region(self) -> tuple[int, int, list[dict]]:
        """Parse the single-arrangement playlist marker region strictly between event 233 and event 238."""
        arr_count = sum(1 for eid, _ in self.events if eid == ARRANGEMENT_INDEX_EVENT)
        if arr_count > 1:
            raise FlpError("editing markers on multi-arrangement projects is not supported")
        i233_list = [idx for idx, (eid, _) in enumerate(self.events) if eid == 233]
        if len(i233_list) != 1:
            raise FlpError("project must contain exactly one playlist items event (233) to edit markers")
        region_start = i233_list[0] + 1
        region_end = next(
            (idx for idx in range(region_start, len(self.events)) if self.events[idx][0] == PLAYLIST_TRACK_EVENT),
            None,
        )
        if region_end is None:
            raise FlpError("project has no playlist marker region between event 233 and event 238")
        prop_ranges = [(b, e) for b, e, _ in self._pattern_blocks()]
        prop_idx = 0
        for idx, (eid, _) in enumerate(self.events):
            while prop_idx < len(prop_ranges) and prop_ranges[prop_idx][1] <= idx:
                prop_idx += 1
            if prop_idx < len(prop_ranges) and prop_ranges[prop_idx][0] <= idx < prop_ranges[prop_idx][1]:
                continue
            if eid == MARKER_TIME_EVENT and not (region_start <= idx < region_end):
                raise FlpError("unexpected playlist marker outside the 233..238 marker region")
        blocks: list[dict] = []
        pos = region_start
        while pos < region_end:
            eid, val = self.events[pos]
            if eid != MARKER_TIME_EVENT or len(val) != 4:
                raise FlpError(f"unexpected event {eid} in playlist marker region")
            raw = struct.unpack("<I", val)[0]
            ticks = raw & 0xFFFFFF
            mtype = (raw >> 24) & 0xFF
            block_events: list[tuple[int, bytes]] = [(eid, val)]
            pos += 1
            while pos < region_end and self.events[pos][0] in MARKER_SUB_EVENTS:
                block_events.append(self.events[pos])
                pos += 1
            if pos >= region_end or self.events[pos][0] != MARKER_NAME_EVENT:
                raise FlpError(f"marker block at tick {ticks} is missing closing name event (205)")
            name_eid, name_val = self.events[pos]
            block_events.append((name_eid, name_val))
            pos += 1
            blocks.append({
                "ticks": ticks,
                "type_code": mtype,
                "type": MARKER_TYPES.get(mtype, mtype),
                "name": _decode_flp_text(name_val),
                "events": block_events,
            })
        return region_start, region_end, blocks

    def read_only_marker_bytes(self) -> list[tuple[int, int, list[tuple[int, bytes]]]]:
        """Raw event slices of all non-editable (non-'normal') arrangement markers."""
        _, _, blocks = self._playlist_marker_region()
        return [
            (blk["ticks"], blk["type_code"], list(blk["events"]))
            for blk in blocks
            if blk["type_code"] not in MARKER_EDITABLE_TYPES
        ]

    def _replace_marker_region(self, start: int, end: int, blocks: list[dict]) -> None:
        self.events[start:end] = [ev for blk in blocks for ev in blk["events"]]

    def _find_editable_marker(self, blocks: list[dict], ticks: int, expected_name: str) -> int:
        if not isinstance(expected_name, str):
            raise FlpError("expected_name must be text")
        at_tick = [i for i, b in enumerate(blocks) if b["ticks"] == ticks]
        if not at_tick:
            raise FlpError(f"no marker at tick {ticks}")
        if len(at_tick) > 1:
            at_tick = [i for i in at_tick if blocks[i]["name"] == expected_name]
            if len(at_tick) != 1:
                raise FlpError(f"ambiguous markers at tick {ticks}")
        idx = at_tick[0]
        blk = blocks[idx]
        if blk["type_code"] not in MARKER_EDITABLE_TYPES:
            raise FlpError(
                f"marker at tick {ticks} has read-only type {blk['type']!r}; only 'normal' markers can be edited"
            )
        if blk["name"] != expected_name:
            raise FlpError(
                f"marker at tick {ticks} is named {blk['name']!r}, expected {expected_name!r}"
            )
        return idx

    def add_marker(self, ticks: int, name: str) -> dict:
        """Add a normal (type 0) arrangement marker in sorted tick order, leaving all other markers untouched."""
        _validate_marker_ticks(ticks)
        validate_marker_name(name)
        start, end, blocks = self._playlist_marker_region()
        if any(b["ticks"] == ticks for b in blocks):
            raise FlpError(f"a marker already exists at tick {ticks}")
        new_events: list[tuple[int, bytes]] = [
            (MARKER_TIME_EVENT, struct.pack("<I", ticks)),
            *_NORMAL_MARKER_DEFAULT_SUB_EVENTS,
            (MARKER_NAME_EVENT, (name + "\x00").encode("utf-16-le")),
        ]
        new_block = {
            "ticks": ticks,
            "type_code": 0,
            "type": "normal",
            "name": name,
            "events": new_events,
        }
        insert_at = next((i for i, b in enumerate(blocks) if b["ticks"] > ticks), len(blocks))
        blocks.insert(insert_at, new_block)
        self._replace_marker_region(start, end, blocks)
        return {
            "action": "add",
            "ticks": ticks,
            "name": name,
            "type": "normal",
            "read_only_marker_types": list(MARKER_READ_ONLY_TYPES),
        }

    def add_time_signature(self, ticks: int, numerator: int, denominator: int) -> dict:
        """Add a time signature marker (type 8, as FL writes it: events 33 and 34 hold both numbers, the name is "3/4").
        FL 26.2.3 counts the following bars by it (read live)."""
        if type(numerator) is not int or not 1 <= numerator <= 16 or type(denominator) is not int or denominator not in (2, 4, 8, 16):
            raise FlpError("a time signature is numerator 1..16 and denominator 2, 4, 8 or 16")
        name = f"{numerator}/{denominator}"
        self.add_marker(ticks, name)
        start, end, blocks = self._playlist_marker_region()
        block = next(b for b in blocks if b["ticks"] == ticks)
        values = {MARKER_TIME_EVENT: struct.pack("<I", ticks | 8 << 24), 33: bytes([numerator]), 34: bytes([denominator])}
        block["events"] = [(event, values.get(event, data)) for event, data in block["events"]]
        self._replace_marker_region(start, end, blocks)
        return {"action": "add_time_signature", "ticks": ticks, "name": name, "type": "time_signature"}

    def rename_marker(self, ticks: int, *, expected_name: str, new_name: str) -> dict:
        """Rename a normal (type 0) arrangement marker, preserving its sub-events and all other markers verbatim."""
        _validate_marker_ticks(ticks)
        validate_marker_name(new_name)
        start, end, blocks = self._playlist_marker_region()
        idx = self._find_editable_marker(blocks, ticks, expected_name)
        blk = blocks[idx]
        blk["events"] = [
            *blk["events"][:-1],
            (MARKER_NAME_EVENT, (new_name + "\x00").encode("utf-16-le")),
        ]
        blk["name"] = new_name
        self._replace_marker_region(start, end, blocks)
        return {
            "action": "rename",
            "ticks": ticks,
            "name_before": expected_name,
            "name_after": new_name,
            "type": "normal",
            "read_only_marker_types": list(MARKER_READ_ONLY_TYPES),
        }

    def move_marker(self, ticks: int, new_ticks: int, *, expected_name: str) -> dict:
        """Move a normal (type 0) arrangement marker to a new tick position in sorted order."""
        _validate_marker_ticks(ticks)
        _validate_marker_ticks(new_ticks)
        start, end, blocks = self._playlist_marker_region()
        idx = self._find_editable_marker(blocks, ticks, expected_name)
        if new_ticks == ticks:
            raise FlpError(f"marker at tick {ticks} is already at tick {new_ticks}")
        if any(i != idx and b["ticks"] == new_ticks for i, b in enumerate(blocks)):
            raise FlpError(f"a marker already exists at tick {new_ticks}")
        blk = blocks.pop(idx)
        blk["events"] = [(MARKER_TIME_EVENT, struct.pack("<I", new_ticks)), *blk["events"][1:]]
        blk["ticks"] = new_ticks
        insert_at = next((i for i, b in enumerate(blocks) if b["ticks"] > new_ticks), len(blocks))
        blocks.insert(insert_at, blk)
        self._replace_marker_region(start, end, blocks)
        return {
            "action": "move",
            "ticks_before": ticks,
            "ticks_after": new_ticks,
            "name": expected_name,
            "type": "normal",
            "read_only_marker_types": list(MARKER_READ_ONLY_TYPES),
        }

    def delete_marker(self, ticks: int, *, expected_name: str) -> dict:
        """Delete a normal (type 0) arrangement marker and its entire 148..205 sub-block."""
        _validate_marker_ticks(ticks)
        start, end, blocks = self._playlist_marker_region()
        idx = self._find_editable_marker(blocks, ticks, expected_name)
        blocks.pop(idx)
        self._replace_marker_region(start, end, blocks)
        return {
            "action": "delete",
            "ticks": ticks,
            "name": expected_name,
            "type": "normal",
            "read_only_marker_types": list(MARKER_READ_ONLY_TYPES),
        }

    def channel_info(self) -> dict[int, dict]:
        info: dict[int, dict] = {}
        current = None
        for eid, v in self.events:
            if eid == 64:
                current = struct.unpack("<H", v)[0]
                info.setdefault(current, {"index": current})
            elif eid == 236:
                break   # the mixer starts here: an effect's own name (203) must not rename the last channel
            elif current is None:
                continue
            elif eid == 21:
                info[current]["type"] = v[0]
            elif eid == 203:
                info[current]["name"] = v.decode("utf-16-le", "replace").rstrip("\x00")
            elif eid == 196:
                info[current]["sample"] = v.decode("utf-16-le", "replace").rstrip("\x00")
            elif eid == 104:
                info[current]["mixer_insert"] = int.from_bytes(v, 'little')
        return info

    # -- channel groups (231 / 146 / 145) & layers (type 3 / 94) ---------
    def _channel_group_region(self) -> tuple[list[int], list[str], int | None, int | None]:
        """Locate and strictly decode the contiguous header event 231 list and optional event 146."""
        idxs_231 = [k for k, (eid, _) in enumerate(self.events) if eid == CHANNEL_GROUP_NAME_EVENT]
        if not idxs_231:
            raise FlpError(f'project has no channel group events ({CHANNEL_GROUP_NAME_EVENT})')
        first_64 = next((k for k, (eid, _) in enumerate(self.events) if eid == 64), len(self.events))
        if idxs_231[-1] >= first_64:
            raise FlpError(f'channel group event ({CHANNEL_GROUP_NAME_EVENT}) appears after channel blocks')
        if idxs_231 != list(range(idxs_231[0], idxs_231[0] + len(idxs_231))):
            raise FlpError(f'channel group events ({CHANNEL_GROUP_NAME_EVENT}) are not contiguous')
        names = [
            _decode_strict_utf16le_nul(self.events[k][1], f'event {CHANNEL_GROUP_NAME_EVENT}[{pos}]')
            for pos, k in enumerate(idxs_231)
        ]
        idxs_146 = [k for k, (eid, _) in enumerate(self.events) if eid == CHANNEL_GROUP_ACTIVE_EVENT]
        if len(idxs_146) > 1:
            raise FlpError(f'expected at most one event {CHANNEL_GROUP_ACTIVE_EVENT}, found {len(idxs_146)}')
        idx_146: int | None = None
        active_val: int | None = None
        if idxs_146:
            idx_146 = idxs_146[0]
            raw_146 = self.events[idx_146][1]
            if len(raw_146) != 4:
                raise FlpError(f'event {CHANNEL_GROUP_ACTIVE_EVENT} must carry 4 bytes')
            active_val = struct.unpack('<i', raw_146)[0]
            if active_val != -1 and not 0 <= active_val < len(names):
                raise FlpError(
                    f'event {CHANNEL_GROUP_ACTIVE_EVENT} active group {active_val} is out of range '
                    f'-1..{len(names) - 1}'
                )
        return idxs_231, names, idx_146, active_val

    def _validate_channel_group_indices(self, group_count: int) -> dict[int, int]:
        """Require every channel block to carry exactly one valid event 145 in 0..group_count-1."""
        out: dict[int, int] = {}
        for ch, _, _ in self._channel_blocks():
            s, e = self._channel_span(ch)
            found = [v for eid, v in self.events[s:e] if eid == CHANNEL_GROUP_INDEX_EVENT]
            if len(found) != 1:
                raise FlpError(
                    f'channel {ch}: expected one event {CHANNEL_GROUP_INDEX_EVENT}, found {len(found)}'
                )
            raw = found[0]
            if len(raw) != 4:
                raise FlpError(f'channel {ch}: event {CHANNEL_GROUP_INDEX_EVENT} must carry 4 bytes')
            val = struct.unpack('<i', raw)[0]
            if not 0 <= val < group_count:
                raise FlpError(
                    f'channel {ch}: event {CHANNEL_GROUP_INDEX_EVENT} group index {val} is out of range '
                    f'0..{group_count - 1}'
                )
            out[ch] = val
        return out

    def channel_group_index(self, channel: int) -> int | None:
        """Read event 145 (<i group index) inside a channel block; None if absent."""
        s, e = self._channel_span(channel)
        found = [v for eid, v in self.events[s:e] if eid == CHANNEL_GROUP_INDEX_EVENT]
        if not found:
            return None
        if len(found) != 1:
            raise FlpError(f'channel {channel}: expected one event {CHANNEL_GROUP_INDEX_EVENT}, found {len(found)}')
        raw = found[0]
        if len(raw) != 4:
            raise FlpError(f'channel {channel}: event {CHANNEL_GROUP_INDEX_EVENT} must carry 4 bytes')
        return struct.unpack('<i', raw)[0]

    def _block_in_own_group(self, donor: "Project", block: list[tuple[int, bytes]]) -> list[tuple[int, bytes]]:
        """A copied channel block with event 145 pointing into THIS project's groups, not the donor's.

        The group of the same name is used, else the built-in one ('Automation' for automation clips, then
        'Unsorted'); FlpError when there is none. The byte is kept for a clone inside one project, for a block
        without one 4-byte event 145 and for a project whose own list of groups (231) is missing or unreadable.
        """
        at = [k for k, (eid, _) in enumerate(block) if eid == CHANNEL_GROUP_INDEX_EVENT]
        if donor is self or len(at) != 1 or len(block[at[0]][1]) != 4:
            return block
        try:
            names = [n.casefold() for n in self._channel_group_region()[1]]
        except FlpError:
            return block
        old = struct.unpack('<i', block[at[0]][1])[0]
        try:
            donor_names = [n.casefold() for n in donor._channel_group_region()[1]]
        except FlpError:
            donor_names = []
        wanted = [donor_names[old]] if 0 <= old < len(donor_names) else []
        if wanted and old < len(names) and names[old] == wanted[0]:
            return block
        if dict(block).get(21) == bytes([AUTOMATION_CLIP_CHANNEL_TYPE]):
            wanted.append('automation')
        wanted.append('unsorted')
        new = next((names.index(n) for n in wanted if n in names), None)
        if new is None:
            raise FlpError(f'no channel group for the new channel: this project has none named {wanted}')
        out = list(block)
        out[at[0]] = (CHANNEL_GROUP_INDEX_EVENT, struct.pack('<i', new))
        return out

    def channel_groups(self) -> dict:
        """Read-only summary of channel groups (events 231, 146, 145)."""
        try:
            _idxs_231, names, _idx_146, active_val = self._channel_group_region()
            counts = [0] * len(names)
            for ch, _, _ in self._channel_blocks():
                g_idx = self.channel_group_index(ch)
                if g_idx is None:
                    raise FlpError(f'channel {ch}: missing event {CHANNEL_GROUP_INDEX_EVENT}')
                if not 0 <= g_idx < len(names):
                    raise FlpError(
                        f'channel {ch}: event {CHANNEL_GROUP_INDEX_EVENT} group index {g_idx} is out of range '
                        f'0..{len(names) - 1}'
                    )
                counts[g_idx] += 1
        except FlpError as exc:
            return {'supported': False, 'reason': str(exc)}
        return {
            'supported': True,
            'groups': [{'index': i, 'name': n, 'channels': counts[i]} for i, n in enumerate(names)],
            'active_group': active_val,
            'active_group_name': (
                'All' if active_val == -1 else (names[active_val] if active_val is not None else None)
            ),
        }

    def add_channel_group(self, name: str) -> dict:
        """Append a custom channel group (event 231) immediately after the last event 231.

        Appending keeps every existing index valid while a request is applied. FL keeps the list in alphabetical
        order and reads event 145 as a place in that order, so ``sort_channel_groups`` must run before writing.
        """
        validate_channel_group_name(name)
        idxs_231, names, _idx_146, _active_val = self._channel_group_region()
        self._validate_channel_group_indices(len(names))
        if any(existing.casefold() == name.casefold() for existing in names):
            raise FlpError(f'channel group {name!r} already exists')
        insert_at = idxs_231[-1] + 1
        self.events.insert(insert_at, (CHANNEL_GROUP_NAME_EVENT, (name + '\x00').encode('utf-16-le')))
        return {'action': 'add', 'group': len(names), 'name': name}

    def rename_channel_group(self, group: int, new_name: str, *, expected_group_name: str) -> dict:
        """Rename a non-reserved custom channel group (event 231) in place."""
        if type(group) is not int:
            raise FlpError('group must be an integer')
        if not isinstance(expected_group_name, str):
            raise FlpError('expected_group_name must be text')
        validate_channel_group_name(new_name)
        idxs_231, names, _idx_146, _active_val = self._channel_group_region()
        self._validate_channel_group_indices(len(names))
        if not 0 <= group < len(names):
            raise FlpError(f'channel group {group} is out of range 0..{len(names) - 1}')
        actual = names[group]
        if actual != expected_group_name:
            raise FlpError(f'channel group {group} is named {actual!r}, expected {expected_group_name!r}')
        if actual.casefold() in CHANNEL_GROUP_RESERVED_NAMES:
            raise FlpError(
                f'channel group {group} ({actual!r}) is a reserved built-in group and cannot be renamed '
                '(FL special handling is unproven)'
            )
        if any(i != group and existing.casefold() == new_name.casefold() for i, existing in enumerate(names)):
            raise FlpError(f'channel group {new_name!r} already exists')
        self.events[idxs_231[group]] = (CHANNEL_GROUP_NAME_EVENT, (new_name + '\x00').encode('utf-16-le'))
        return {'action': 'rename', 'group': group, 'name_before': actual, 'name_after': new_name}

    def sort_channel_groups(self) -> dict[int, int]:
        """Put the group names in FL's alphabetical order and renumber events 145 and 146 to match; old -> new index.

        Measured live 29.12.2026 (FL 26.2.3): a name appended at the end was sorted by FL on load while the channels
        kept their numbers, so they moved to another group. All 451 readable files with two or more groups are sorted.
        """
        idxs_231, names, idx_146, active = self._channel_group_region()
        groups = self._validate_channel_group_indices(len(names))
        order = sorted(range(len(names)), key=lambda i: names[i].casefold())
        new_index = {old: new for new, old in enumerate(order)}
        if order == list(range(len(names))):
            return new_index
        raw = [self.events[k] for k in idxs_231]
        for k, old in zip(idxs_231, order):
            self.events[k] = raw[old]
        if idx_146 is not None and active is not None and active >= 0:
            self.events[idx_146] = (CHANNEL_GROUP_ACTIVE_EVENT, struct.pack('<i', new_index[active]))
        for ch, old in groups.items():
            s, e = self._channel_span(ch)
            k = next(k for k in range(s, e) if self.events[k][0] == CHANNEL_GROUP_INDEX_EVENT)
            self.events[k] = (CHANNEL_GROUP_INDEX_EVENT, struct.pack('<i', new_index[old]))
        return new_index

    def set_channel_group(
        self,
        channel: int,
        group: int,
        *,
        expected_channel_name: str,
        expected_group_name: str,
    ) -> dict:
        """Assign an existing channel's event 145 (<i) to an existing group index."""
        if type(channel) is not int:
            raise FlpError('channel must be an integer')
        if type(group) is not int:
            raise FlpError('group must be an integer')
        if not isinstance(expected_channel_name, str):
            raise FlpError('expected_channel_name must be text')
        if not isinstance(expected_group_name, str):
            raise FlpError('expected_group_name must be text')
        _idxs_231, names, _idx_146, _active_val = self._channel_group_region()
        self._validate_channel_group_indices(len(names))
        info = self.channel_info()
        if channel not in info:
            raise FlpError(f'channel {channel} does not exist')
        actual_ch = info[channel].get('name', '')
        if actual_ch != expected_channel_name:
            raise FlpError(f'channel {channel} is named {actual_ch!r}, expected {expected_channel_name!r}')
        if not 0 <= group < len(names):
            raise FlpError(f'channel group {group} is out of range 0..{len(names) - 1}')
        actual_grp = names[group]
        if actual_grp != expected_group_name:
            raise FlpError(f'channel group {group} is named {actual_grp!r}, expected {expected_group_name!r}')
        s, e = self._channel_span(channel)
        pos_145 = [k for k in range(s, e) if self.events[k][0] == CHANNEL_GROUP_INDEX_EVENT]
        if len(pos_145) != 1 or len(self.events[pos_145[0]][1]) != 4:
            raise FlpError(f'channel {channel}: expected one 4-byte event {CHANNEL_GROUP_INDEX_EVENT}')
        old_group = struct.unpack('<i', self.events[pos_145[0]][1])[0]
        self.events[pos_145[0]] = (CHANNEL_GROUP_INDEX_EVENT, struct.pack('<i', group))
        return {
            'action': 'assign',
            'channel': channel,
            'channel_name': actual_ch,
            'group_before': old_group,
            'group_before_name': names[old_group],
            'group_after': group,
            'group_after_name': actual_grp,
        }

    def layer_children(self, channel: int) -> list[int]:
        """Return ordered child channel indices (event 94 <H) of a Layer channel (type 3)."""
        if type(channel) is not int:
            raise FlpError('channel must be an integer')
        info = self.channel_info()
        if channel not in info:
            raise FlpError(f'channel {channel} does not exist')
        if info[channel].get('type') != LAYER_CHANNEL_TYPE:
            raise FlpError(f'channel {channel} is not a Layer channel (type {LAYER_CHANNEL_TYPE})')
        s, e = self._channel_span(channel)
        children: list[int] = []
        for eid, val in self.events[s:e]:
            if eid != LAYER_CHILD_EVENT:
                continue
            if len(val) != 2:
                raise FlpError(f'Layer channel {channel} event {LAYER_CHILD_EVENT} has unsupported length {len(val)}')
            children.append(struct.unpack('<H', val)[0])
        return children

    def _assert_no_stray_layer_events(self) -> None:
        """Refuse event 94 outside channel spans or inside any non-Layer channel block."""
        info = self.channel_info()
        blocks = self._channel_blocks()
        spans = {ch: self._channel_span(ch) for ch, _, _ in blocks}
        inside = {k for s, e in spans.values() for k in range(s, e)}
        if any(eid == LAYER_CHILD_EVENT and k not in inside for k, (eid, _) in enumerate(self.events)):
            raise FlpError(f'event {LAYER_CHILD_EVENT} outside the channel blocks')
        for ch, (s, e) in spans.items():
            is_layer = info.get(ch, {}).get('type') == LAYER_CHANNEL_TYPE
            for eid, val in self.events[s:e]:
                if eid != LAYER_CHILD_EVENT:
                    continue
                if not is_layer:
                    raise FlpError(f'channel {ch} carries event {LAYER_CHILD_EVENT} (Layer reference)')
                if len(val) != 2:
                    raise FlpError(f'Layer channel {ch} event {LAYER_CHILD_EVENT} has unsupported length {len(val)}')

    @staticmethod
    def _layer_children_insert_index(block: list[tuple[int, bytes]]) -> int:
        """Position inside a Layer block where event 94 child references belong."""
        for target_eid in (LAYER_CHILD_EVENT, 50, 219, 170, 51):
            idx = next((k for k, (eid, _) in enumerate(block) if eid == target_eid), None)
            if idx is not None:
                return idx
        return len(block)

    def _check_layer_graph_acyclic(self, layer_ch: int, new_children: list[int]) -> None:
        """Reject self-references, cycles and Layers inside a Layer (FL does not keep them)."""
        info = self.channel_info()
        layer_set = {ch for ch, meta in info.items() if meta.get('type') == LAYER_CHANNEL_TYPE}
        layer_set.add(layer_ch)
        adj: dict[int, list[int]] = {}
        for ch in layer_set:
            if ch == layer_ch:
                adj[ch] = list(new_children)
            elif ch in info:
                adj[ch] = self.layer_children(ch)
            else:
                adj[ch] = []
        stack = list(new_children)
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur == layer_ch:
                raise FlpError(f'Layer channel {layer_ch}: circular Layer reference detected')
            if cur in seen or cur not in adj:
                continue
            seen.add(cur)
            stack.extend(adj[cur])
        inner = [ch for ch in new_children if ch in layer_set]
        if inner:
            raise FlpError(f'channel(s) {inner} are Layers: FL Studio drops a Layer inside a Layer when it saves '
                           '(seen live 29.12.2026); give the outer Layer the inner one\'s children instead')

    def clone_layer_from(
        self,
        donor: "Project",
        donor_channel_index: int,
        *,
        name: str,
        children: list[int] | tuple[int, ...] = (),
        group: int | None = None,
        expected_group_name: str | None = None,
        expected_child_names: list[str] | None = None,
    ) -> dict:
        """Append a new Layer channel (type 3) cloned from a donor Layer channel.

        Strips ALL donor ``event 94`` child indices (never copies donor children). Resolves
        ``event 145`` either to explicit ``group`` (guarded by ``expected_group_name`` when given)
        or via ``_block_in_own_group`` when ``group`` is None. Writes only the requested target
        ``children`` (``event 94 <H``) after validating existence, uniqueness, and acyclicity.
        """
        if not isinstance(donor, Project):
            raise FlpError('donor must be a parsed Project')
        d_start, d_end = donor._channel_span(donor_channel_index)
        raw_block = list(donor.events[d_start:d_end])
        ids = [eid for eid, _ in raw_block]
        if ids.count(64) != 1 or ids.count(21) != 1 or ids[0] != 64:
            raise FlpError(f'donor channel {donor_channel_index}: unexpected block layout (64/21)')
        kind = dict(raw_block)[21]
        if len(kind) != 1 or kind[0] != LAYER_CHANNEL_TYPE:
            raise FlpError(
                f'donor channel {donor_channel_index}: expected a Layer channel (type {LAYER_CHANNEL_TYPE}), '
                f'got type {kind[0] if len(kind) == 1 else "?"}'
            )
        for eid in (201, 212, 219, 0, 170, 51):
            if ids.count(eid) != 1:
                raise FlpError(f'donor channel {donor_channel_index}: expected 1 event {eid}, found {ids.count(eid)}')
        if ids.count(203) > 1:
            raise FlpError(f'donor channel {donor_channel_index}: duplicated name event 203')
        if 196 in ids or 213 in ids:
            raise FlpError(f'donor channel {donor_channel_index}: Layer channel must not carry event 196 or 213')
        by_id = dict(raw_block)
        if len(by_id[219]) != CHANNEL_LEVELS_SIZE:
            raise FlpError(f'donor channel {donor_channel_index}: unexpected size of event 219')
        if by_id[0] != b'\x01':
            raise FlpError(
                f'donor channel {donor_channel_index}: event 0 is {by_id[0].hex()}, not 01 '
                '(a disabled or empty Layer channel)'
            )
        donor_children_stripped = 0
        block: list[tuple[int, bytes]] = []
        for eid, val in raw_block:
            if eid == LAYER_CHILD_EVENT:
                if len(val) != 2:
                    raise FlpError(
                        f'donor channel {donor_channel_index}: event {LAYER_CHILD_EVENT} has unsupported length {len(val)}'
                    )
                donor_children_stripped += 1
                continue
            block.append((eid, val))

        own = self._channel_blocks()
        if not own:
            raise FlpError('this project has no channel block to append after')
        indexes = sorted(b[0] for b in own)
        if indexes != list(range(len(indexes))) or len(indexes) != self.channels:
            raise FlpError('channel indexes are not 0..N-1 or the header count disagrees with the blocks')
        if len(indexes) >= MAX_CHANNELS:
            raise FlpError(f'at most {MAX_CHANNELS} channels')
        self._assert_no_stray_layer_events()
        new_index = len(indexes)

        info = self.channel_info()
        if not isinstance(name, str) or not name or '\x00' in name or len(name) > 64 or name != name.strip():
            raise FlpError('channel name must be non-empty text of at most 64 characters without NUL or surrounding spaces')
        clash = [i for i, c in info.items() if c.get('name', '').casefold() == name.casefold()]
        if clash:
            raise FlpError(f'channel name {name!r} is already used by channel {clash[0]}')

        if not isinstance(children, (list, tuple)):
            raise FlpError('children must be a list of channel indices')
        child_list = list(children)
        if any(type(c) is not int or c < 0 for c in child_list):
            raise FlpError('children must be non-negative integers')
        if len(child_list) != len(set(child_list)):
            raise FlpError('children contains duplicate channel indices')
        if expected_child_names is not None:
            if not isinstance(expected_child_names, list) or len(expected_child_names) != len(child_list) \
                    or any(not isinstance(n, str) for n in expected_child_names):
                raise FlpError('expected_child_names must be a list of strings matching children length')
        for pos, c in enumerate(child_list):
            if c == new_index:
                raise FlpError(f'Layer channel {new_index} cannot be its own child')
            if c not in info:
                raise FlpError(f'child channel {c} does not exist')
            if expected_child_names is not None:
                actual_c_name = info[c].get('name', '')
                if actual_c_name != expected_child_names[pos]:
                    raise FlpError(f'channel {c} is named {actual_c_name!r}, expected {expected_child_names[pos]!r}')
        self._check_layer_graph_acyclic(new_index, child_list)

        resolved_group: int | None = None
        resolved_group_name: str | None = None
        if group is not None:
            if type(group) is not int:
                raise FlpError('group must be an integer')
            _idxs_231, g_names, _idx_146, _active = self._channel_group_region()
            self._validate_channel_group_indices(len(g_names))
            if not 0 <= group < len(g_names):
                raise FlpError(f'channel group {group} is out of range 0..{len(g_names) - 1}')
            if expected_group_name is not None:
                if not isinstance(expected_group_name, str):
                    raise FlpError('expected_group_name must be text')
                if g_names[group] != expected_group_name:
                    raise FlpError(f'channel group {group} is named {g_names[group]!r}, expected {expected_group_name!r}')
            at_145 = [k for k, (eid, _) in enumerate(block) if eid == CHANNEL_GROUP_INDEX_EVENT]
            if len(at_145) != 1 or len(block[at_145[0]][1]) != 4:
                raise FlpError(f'donor channel {donor_channel_index}: expected one 4-byte event {CHANNEL_GROUP_INDEX_EVENT}')
            block[at_145[0]] = (CHANNEL_GROUP_INDEX_EVENT, struct.pack('<i', group))
            resolved_group = group
            resolved_group_name = g_names[group]
        else:
            if expected_group_name is not None:
                raise FlpError('expected_group_name requires group')
            block = self._block_in_own_group(donor, block)
            at_145 = [k for k, (eid, _) in enumerate(block) if eid == CHANNEL_GROUP_INDEX_EVENT]
            if len(at_145) == 1 and len(block[at_145[0]][1]) == 4:
                resolved_group = struct.unpack('<i', block[at_145[0]][1])[0]
                cg = self.channel_groups()
                if cg.get('supported') and 0 <= resolved_group < len(cg['groups']):
                    resolved_group_name = cg['groups'][resolved_group]['name']

        out: list[tuple[int, bytes]] = []
        named = False
        for eid, val in block:
            if eid == 64:
                val = struct.pack('<H', new_index)
            elif eid == 203:
                val, named = (name + '\x00').encode('utf-16-le'), True
            out.append((eid, val))
        if not named:
            at = next(k for k, (eid, _) in enumerate(out) if eid == 212) + 1
            out.insert(at, (203, (name + '\x00').encode('utf-16-le')))
        if child_list:
            ins_at = self._layer_children_insert_index(out)
            out[ins_at:ins_at] = [(LAYER_CHILD_EVENT, struct.pack('<H', c)) for c in child_list]

        end = max(self._channel_span(i)[1] for i in indexes)
        self.events[end:end] = out
        self.channels += 1
        return {
            'channel': new_index,
            'name': name,
            'type': LAYER_CHANNEL_TYPE,
            'group': resolved_group,
            'group_name': resolved_group_name,
            'children': child_list,
            'donor_children_stripped': donor_children_stripped,
        }

    def edit_layer_children(
        self,
        channel: int,
        *,
        action: str,
        children: list[int],
        expected_name: str,
        expected_children: list[int] | None = None,
        expected_child_names: list[str] | None = None,
    ) -> dict:
        """Add, remove, or replace child references (event 94 <H) on an existing Layer channel."""
        if type(channel) is not int:
            raise FlpError('channel must be an integer')
        if not isinstance(expected_name, str):
            raise FlpError('expected_name must be text')
        if action not in ('add', 'remove', 'set'):
            raise FlpError("action must be 'add', 'remove' or 'set'")
        if not isinstance(children, list) or any(type(c) is not int or c < 0 for c in children):
            raise FlpError('children must be a list of non-negative integers')
        if len(children) != len(set(children)):
            raise FlpError('children contains duplicate channel indices')
        info = self.channel_info()
        if channel not in info:
            raise FlpError(f'channel {channel} does not exist')
        actual_name = info[channel].get('name', '')
        if actual_name != expected_name:
            raise FlpError(f'channel {channel} is named {actual_name!r}, expected {expected_name!r}')
        if info[channel].get('type') != LAYER_CHANNEL_TYPE:
            raise FlpError(f'channel {channel} is not a Layer channel (type {LAYER_CHANNEL_TYPE})')
        self._assert_no_stray_layer_events()
        before = self.layer_children(channel)
        if expected_children is not None:
            if not isinstance(expected_children, list) or any(type(c) is not int or c < 0 for c in expected_children):
                raise FlpError('expected_children must be a list of non-negative integers')
            if before != expected_children:
                raise FlpError(
                    f'stale expectation for Layer channel {channel} children: '
                    f'expected {expected_children}, actual {before}'
                )
        if expected_child_names is not None:
            if not isinstance(expected_child_names, list) or len(expected_child_names) != len(children) \
                    or any(not isinstance(n, str) for n in expected_child_names):
                raise FlpError('expected_child_names must be a list of strings matching children length')
            for pos, c in enumerate(children):
                if c not in info:
                    raise FlpError(f'child channel {c} does not exist')
                actual_c_name = info[c].get('name', '')
                if actual_c_name != expected_child_names[pos]:
                    raise FlpError(f'channel {c} is named {actual_c_name!r}, expected {expected_child_names[pos]!r}')

        if action == 'add':
            if not children:
                raise FlpError("action 'add' requires at least one child channel")
            for c in children:
                if c == channel:
                    raise FlpError(f'Layer channel {channel} cannot be its own child')
                if c not in info:
                    raise FlpError(f'child channel {c} does not exist')
                if c in before:
                    raise FlpError(f'channel {c} is already a child of Layer channel {channel}')
            after = before + list(children)
        elif action == 'remove':
            if not children:
                raise FlpError("action 'remove' requires at least one child channel")
            for c in children:
                if c not in before:
                    raise FlpError(f'channel {c} is not a child of Layer channel {channel}')
            drop = set(children)
            after = [x for x in before if x not in drop]
        else:
            for c in children:
                if c == channel:
                    raise FlpError(f'Layer channel {channel} cannot be its own child')
                if c not in info:
                    raise FlpError(f'child channel {c} does not exist')
            after = list(children)

        self._check_layer_graph_acyclic(channel, after)
        s, e = self._channel_span(channel)
        span_events = list(self.events[s:e])
        ins_at = self._layer_children_insert_index(span_events)
        new_span = [(eid, val) for eid, val in span_events if eid != LAYER_CHILD_EVENT]
        if after:
            new_span[ins_at:ins_at] = [(LAYER_CHILD_EVENT, struct.pack('<H', c)) for c in after]
        self.events[s:e] = new_span
        return {
            'action': action,
            'channel': channel,
            'name': actual_name,
            'children_before': before,
            'children_after': after,
        }

    # -- channels --------------------------------------------------------
    def _channel_blocks(self) -> list[tuple[int, int, int]]:
        """(channel index, first event, end event exclusive) for each channel.

        A block runs to the next channel-index event; the last block ends
        after its first event 51 (every block observed ends with 170, 51).
        """
        starts = [k for k, (eid, _) in enumerate(self.events) if eid == 64]
        blocks = []
        for n, s in enumerate(starts):
            if n + 1 < len(starts):
                end = starts[n + 1]
            else:
                end = next((k + 1 for k in range(s, len(self.events)) if self.events[k][0] == 51), None)
                if end is None:
                    raise FlpError("cannot find the end of the last channel block: the file was last saved by an older "
                                   "FL Studio; save it once in FL Studio 26 (fl_save_version) and use that file")
            blocks.append((struct.unpack("<H", self.events[s][1])[0], s, end))
        return blocks

    def add_audio_channel(self, template_channel: int, name: str, sample_path: str,
                          mixer_insert: int | None = None) -> int:
        """Clone an audio-clip channel (type 4) as a new channel; return its index.

        EVIDENCE: audio-clip channel blocks in FL 26.1.7 differ only in 64
        (index), 203 (name), 196 (sample), 104 (mixer insert), 128 (colour)
        and per-channel bytes inside 212. Mapping of 104 to the mixer insert
        is a HYPOTHESIS.
        """
        blocks = self._channel_blocks()
        found = [b for b in blocks if b[0] == template_channel]
        if not found:
            raise FlpError(f"template channel {template_channel} does not exist")
        # only the channel's own span: pattern metadata may sit between two channel blocks and must not be copied
        s, e = self._channel_span(template_channel)
        block = list(self.events[s:e])
        if dict(block).get(21, b"\xff")[0] != 4:
            raise FlpError("template channel is not an audio clip channel")
        new_index = max(b[0] for b in blocks) + 1
        if 196 not in dict(block):
            raise FlpError("template channel has no sample path event")
        out = []
        for eid, v in block:
            if eid == 64:
                v = struct.pack("<H", new_index)
            elif eid == 203:
                v = (name + "\x00").encode("utf-16-le")
            elif eid == 196:
                v = (sample_path + "\x00").encode("utf-16-le")
            elif eid == 215 and len(v) == 168:   # the stretched length and pitch belong to the other sample
                v = v[:96] + struct.pack("<fii", 0.0, 0, 0) + v[108:]
            elif eid == 104 and mixer_insert is not None:
                if not 0 <= mixer_insert <= 125:
                    raise FlpError("mixer_insert out of range")
                v = struct.pack("<H", mixer_insert)
            out.append((eid, v))
        insert_at = blocks[-1][2]
        self.events[insert_at:insert_at] = out
        self.channels += 1
        return new_index

    def import_channel(self, source: "Project", source_index: int, name: str | None = None,
                       mixer_insert: int | None = None) -> int:
        """Copy any channel block (sampler, plugin generator with its state, audio
        clip) from `source` (may be this project) as a new channel; returns its index.

        HYPOTHESIS until verified per channel type in FL: the 47-event block is
        self-contained (plugin state lives in 213, sample path in 196).
        Unchecked and kept for old scripts; new code uses `clone_channel_from`.
        """
        blocks = source._channel_blocks()
        found = [b for b in blocks if b[0] == source_index]
        if not found:
            raise FlpError(f"source channel {source_index} does not exist")
        _, s, e = found[0]
        new_index = max(b[0] for b in self._channel_blocks()) + 1
        out = []
        for eid, v in source.events[s:e]:
            if eid == 64:
                v = struct.pack("<H", new_index)
            elif eid == 203 and name is not None:
                v = (name + "\x00").encode("utf-16-le")
            elif eid == 104 and mixer_insert is not None:
                if not 0 <= mixer_insert <= 125:
                    raise FlpError("mixer_insert out of range")
                v = struct.pack("<H", mixer_insert)
            out.append((eid, v))
        at = self._channel_blocks()[-1][2]
        self.events[at:at] = out
        self.channels += 1
        return new_index

    # -- donor channels ------------------------
    def _channel_span(self, index: int) -> tuple[int, int]:
        """(first event, end exclusive) of one channel block, cut at its own event 51.

        Unlike `_channel_blocks` this never runs on into events that follow the block (FL 26.1.7
        files can hold pattern metadata, ids 65/193/...253, between two channel blocks).
        FlpError unless the channel exists once and its block is 64 ... 170, 51 with one 64 and one 51.
        """
        starts = [k for k, (eid, _) in enumerate(self.events) if eid == 64]
        found = [k for k in starts if struct.unpack('<H', self.events[k][1])[0] == index]
        if len(found) != 1:
            raise FlpError(f'channel {index}: expected one channel block, found {len(found)}')
        start = found[0]
        end = next((k + 1 for k in range(start + 1, len(self.events)) if self.events[k][0] == 51), None)
        nxt = next((k for k in starts if k > start), len(self.events))
        if end is None or end > nxt:
            raise FlpError(f'channel {index}: the block has no closing event 51 before the next channel')
        if self.events[end - 2][0] != 170:
            raise FlpError(f'channel {index}: the block does not end with events 170, 51')
        return start, end

    def set_channel_plugin_state_from(self, donor: "Project", donor_channel: int, channel: int) -> dict:
        """Give a plug-in channel the state (preset) of the same plug-in in ``donor``. Only event 213 changes."""
        spans = [self._channel_span(channel), donor._channel_span(donor_channel)]
        rows = [project.events[a:b] for project, (a, b) in zip((self, donor), spans)]
        blocks = [dict(part) for part in rows]
        if any([event for event, _ in part].count(wanted) != 1 for part in rows for wanted in (201, 212, 213)) \
                or any(block.get(21) != b'\x02' or not block[213] for block in blocks):
            raise FlpError(f'channel {channel} is not a plug-in channel with a saved state')
        names = [plugin_identity(block[201], block[213]) for block in blocks]
        if names[0] != names[1] or not names[0][-1]:
            raise FlpError(f'channel {channel} holds {names[0][0]!r}, the preset is for {names[1][0]!r}')
        start, end = spans[0]
        for i in range(start, end):
            if self.events[i][0] == 213:
                self.events[i] = (213, blocks[1][213])
        return {'channel': channel, 'plugin': names[0][0], 'state_changed': blocks[0][213] != blocks[1][213]}

    def set_channel_sampler(self, channel: int, settings: dict) -> dict:
        """Sampler and glide settings of one channel; ``settings`` holds any of ``SAMPLER_SETTINGS``.

        Events 70 (flags), 215 (sample block) and 221 (polyphony); each field was found by changing it alone and
        measuring the render of FL 26.2.3. Nothing else changes.
        """
        check_sampler_settings(settings)
        start, end = self._channel_span(channel)
        rows = self.events[start:end]
        found = dict(rows)
        kind = found.get(21, b'')[:1]
        if kind != b'\x00' and (kind != b'\x02' or set(settings) - set(GLIDE_SETTINGS)):
            raise FlpError(f'channel {channel} is not a sampler channel (a plug-in channel takes only {sorted(GLIDE_SETTINGS)})')
        if any([event for event, _ in rows].count(event) != 1 or len(found[event]) != size for event, size in ((70, 2), (215, 168), (221, 9))):
            raise FlpError(f'channel {channel} has an unknown layout of its sampler settings')
        flags = struct.unpack('<H', found[70])[0]
        block, glide = bytearray(found[215]), bytearray(found[221])
        for name, value in settings.items():
            if name in SAMPLER_FLAGS:
                flags = flags | SAMPLER_FLAGS[name] if value else flags & ~SAMPLER_FLAGS[name]
            elif name in SAMPLER_BYTES:
                block[SAMPLER_BYTES[name]] = int(value)
            elif name in ('start', 'length'):
                struct.pack_into('<d', block, 128 if name == 'start' else 136, float(value))
            elif name == 'stretch_beats':
                struct.pack_into('<f', block, 96, value * 192.0)
            elif name == 'stretch_ratio':
                struct.pack_into('<i', block, 104, round(10000 * math.log2(value)))
            elif name == 'pitch_semitones':
                struct.pack_into('<i', block, 100, round(value * 100))
            elif name == 'stretch_mode':
                struct.pack_into('<i', block, 108, CLIP_STRETCH_MODES[value])
            elif name == 'slide_time':
                struct.pack_into('<I', glide, 4, value)
            elif name in ('loop', 'loop_ping_pong'):
                pass
            else:   # mono, portamento
                bit = GLIDE_BITS[name]
                glide[8] = glide[8] | bit if value else glide[8] & ~bit
        if settings.get('pitch_semitones') and struct.unpack_from('<i', block, 108)[0] == 0:
            raise FlpError('in stretch_mode resample FL ignores pitch_semitones; ask for another stretch_mode with it')
        values = {70: struct.pack('<H', flags), 215: bytes(block), 221: bytes(glide)}
        new = [(event, values.get(event, data)) for event, data in rows]
        if {'loop', 'loop_ping_pong'} & set(settings):
            new = self._sampler_loop(channel, new, settings)
        self.events[start:end] = new
        return {'channel': channel, 'settings': dict(settings), 'changed': new != rows}

    @staticmethod
    def _sampler_loop(channel: int, rows: list, settings: dict) -> list:
        """``rows`` with another loop: bit 8 of event 143 switches the loop on, event 20
        makes it ping-pong, event 251 holds its start and end in frames of the sample file. With the -1 / highest number a new
        channel has there FL plays no loop at all; WITHOUT event 251 it takes the loop written in the WAV file."""
        found = dict(rows)
        if any([event for event, _ in rows].count(event) != 1 or len(found[event]) != size for event, size in ((20, 1), (32, 1), (143, 4))) \
                or [event for event, _ in rows].count(SAMPLER_LOOP_EVENT) > 1 \
                or len(found.get(SAMPLER_LOOP_EVENT, SAMPLER_LOOP_NONE)) != len(SAMPLER_LOOP_NONE):
            raise FlpError(f'channel {channel} has an unknown layout of its loop settings')
        values, loop = {}, settings.get('loop')
        if 'loop_ping_pong' in settings:
            values[20] = bytes([settings['loop_ping_pong']])
        if loop is not None:
            flags = struct.unpack('<I', found[143])[0]
            values[143] = struct.pack('<I', flags & ~8 if loop == 'off' else flags | 8)
        rows = [(event, values.get(event, data)) for event, data in rows if not (loop == 'file' and event == SAMPLER_LOOP_EVENT)]
        if isinstance(loop, dict):
            record = bytearray(found.get(SAMPLER_LOOP_EVENT, SAMPLER_LOOP_NONE))
            struct.pack_into('<qq', record, 4, loop['start'], loop['end'])
            rows = [row for row in rows if row[0] != SAMPLER_LOOP_EVENT]
            at = next(k for k, (event, _) in enumerate(rows) if event == 32) + 1   # where FL writes it
            rows.insert(at, (SAMPLER_LOOP_EVENT, bytes(record)))
        return rows

    def sampler_loop(self, channel: int) -> dict:
        """The loop settings of a sampler channel as ``set_channel_sampler`` takes them."""
        found = dict(self.events[slice(*self._channel_span(channel))])
        record = found.get(SAMPLER_LOOP_EVENT, SAMPLER_LOOP_NONE)
        if len(record) != len(SAMPLER_LOOP_NONE) or len(found.get(143, b'')) != 4 or 20 not in found:
            raise FlpError(f'channel {channel}: its loop settings cannot be read')
        start, end = struct.unpack_from('<qq', record, 4)
        on = bool(struct.unpack('<I', found[143])[0] & 8)
        return {'loop': 'off' if not on or (start < 0 and SAMPLER_LOOP_EVENT in found) else 'file' if SAMPLER_LOOP_EVENT not in found
                else {'start': start, 'end': end}, 'loop_ping_pong': found[20] == b'\x01'}

    def clone_channel_from(self, donor: "Project", donor_channel_index: int, *, name: str | None = None,
                           mixer_insert: int | None = None, sample_path: str | None = None) -> int:
        """Append a copy of one generator channel (sampler or plugin generator) of `donor` as a NEW channel.

        `donor` may be this project. The new channel gets the next free index (= current channel count,
        appended after the last block, so no existing channel, note, playlist item or automation link
        changes) and the header channel count grows by one. Every event of the donor block is copied
        byte for byte except these fields: 64 (index), 203 (name,
        when `name` is given or must be added), 104 (when `mixer_insert` is given), 196 (when
        `sample_path` is given, samplers only), 145 (another donor file: the group of the same name here,
        else 'Unsorted') and 132 (plug-in generators: first value above all
        existing ones, as FL does for its own clone). The donor's mixer insert effects are NOT copied.

        FlpError (nothing is changed) for: a missing or malformed donor block, a channel that is not a
        sampler or plugin generator, a block layout other than the observed one, a disabled donor (event 0
        not 1), an empty name or one already used by a channel of this project (the builder binds by
        name), an insert without a mixer block, a sampler without a sample path, a header that
        disagrees with the number of blocks. EVIDENCE level: see the document (FL-written clone and
        append pairs exist; no file produced by this method has been opened in FL yet).
        """
        if not isinstance(donor, Project):
            raise FlpError('donor must be a parsed Project')
        d_start, d_end = donor._channel_span(donor_channel_index)
        block = list(donor.events[d_start:d_end])
        ids = [eid for eid, _ in block]
        if ids.count(64) != 1 or ids.count(21) != 1 or ids[0] != 64:
            raise FlpError(f'donor channel {donor_channel_index}: unexpected block layout (64/21)')
        kind = dict(block)[21]
        if len(kind) != 1 or kind[0] not in (0, 2):
            raise FlpError(f'donor channel {donor_channel_index}: only sampler (0) and plugin generator (2) '
                           f'channels can be cloned, this is type {kind[0] if len(kind) == 1 else "?"}')
        kind = kind[0]
        required = {201: 1, 212: 1, 104: 1, 219: 1, 0: 1, 170: 1, 51: 1}
        required.update({196: 1} if kind == 0 else {213: 1})
        for eid, count in required.items():
            if ids.count(eid) != count:
                raise FlpError(f'donor channel {donor_channel_index}: expected {count} event {eid}, found {ids.count(eid)}')
        if kind == 2 and 196 in ids:
            raise FlpError(f'donor channel {donor_channel_index}: a plugin generator with a sample path is unexpected')
        if kind == 0 and 213 in ids:
            raise FlpError(f'donor channel {donor_channel_index}: a sampler with plugin state is unexpected')
        if ids.count(203) > 1 or ids.count(132) > 1:
            raise FlpError(f'donor channel {donor_channel_index}: duplicated name or plug-in id event')
        if len(dict(block)[219]) != CHANNEL_LEVELS_SIZE or len(dict(block)[104]) != 2:
            raise FlpError(f'donor channel {donor_channel_index}: unexpected size of event 219 or 104')
        if dict(block)[0] != b'\x01':
            raise FlpError(f'donor channel {donor_channel_index}: event 0 is {dict(block)[0].hex()}, not 01 '
                           '(a disabled or empty channel); FL itself writes 01 for a clone')
        # target side
        own = self._channel_blocks()
        if not own:
            raise FlpError('this project has no channel block to append after')
        indexes = sorted(b[0] for b in own)
        if indexes != list(range(len(indexes))) or len(indexes) != self.channels:
            raise FlpError('channel indexes are not 0..N-1 or the header count disagrees with the blocks')
        if len(indexes) >= MAX_CHANNELS:
            raise FlpError(f'at most {MAX_CHANNELS} channels')
        new_index = len(indexes)
        info = self.channel_info()
        if name is None:
            name = dict(block).get(203, b'').decode('utf-16-le', 'replace').rstrip('\x00')
        if not isinstance(name, str) or not name or '\x00' in name or len(name) > 64 or name != name.strip():
            raise FlpError('channel name must be non-empty text of at most 64 characters without NUL or '
                           'surrounding spaces (the builder binds channels by name)')
        clash = [i for i, c in info.items() if c.get('name', '').casefold() == name.casefold()]
        if clash:
            raise FlpError(f'channel name {name!r} is already used by channel {clash[0]}')
        if mixer_insert is not None:
            if type(mixer_insert) is not int or not 0 <= mixer_insert <= 125:
                raise FlpError('mixer_insert must be an integer within 0..125')
            if self.mixer_insert_name(mixer_insert) is None:
                raise FlpError(f'mixer insert {mixer_insert} has no block in this project')
        if sample_path is not None:
            if kind != 0:
                raise FlpError('sample_path applies to sampler channels only')
            if not isinstance(sample_path, str) or not sample_path or '\x00' in sample_path or len(sample_path) > 259:
                raise FlpError('sample path must be a non-empty text of at most 259 characters without NUL')
        if kind == 0:
            current = dict(block)[196]
            if len(current) < 2 or len(current) % 2 or current[-2:] != b'\x00\x00':
                raise FlpError(f'donor channel {donor_channel_index}: sample path is not a NUL-terminated UTF-16LE string')
            if sample_path is None and current == b'\x00\x00':
                raise FlpError(f'donor channel {donor_channel_index}: the sampler has no sample path')
        block = self._block_in_own_group(donor, block)
        plugin_ids = []
        for _, s, e in own:
            for eid, v in self.events[s:e]:
                if eid == 132 and len(v) == 4 and v[:2] == v[2:]:
                    plugin_ids.append(struct.unpack('<H', v[:2])[0])
        out, named = [], False
        for eid, v in block:
            if eid == 64:
                v = struct.pack('<H', new_index)
            elif eid == 203:
                v, named = (name + '\x00').encode('utf-16-le'), True
            elif eid == 104 and mixer_insert is not None:
                v = struct.pack('<H', mixer_insert)
            elif eid == 196 and sample_path is not None:
                v = (sample_path + '\x00').encode('utf-16-le')
            elif eid == 132 and kind == 2 and len(v) == 4 and v[:2] == v[2:] and v[:2] != b'\x00\x00':
                v = struct.pack('<H', max(plugin_ids, default=0) + 1) * 2
            out.append((eid, v))
        if not named:  # a donor without a name event: FL writes 203 right after 212
            at = next(k for k, (eid, _) in enumerate(out) if eid == 212) + 1
            out.insert(at, (203, (name + '\x00').encode('utf-16-le')))
        end = max(self._channel_span(i)[1] for i in indexes)
        self.events[end:end] = out
        self.channels += 1
        return new_index

    def set_tempo(self, bpm: float) -> None:
        """Set the project tempo (event 156 = BPM * 1000)."""
        idx = [k for k, (eid, _) in enumerate(self.events) if eid == 156]
        if len(idx) != 1:
            raise FlpError(f"expected one tempo event, found {len(idx)}")
        if not 10 <= bpm <= 522:
            raise FlpError("bpm out of range")
        self.events[idx[0]] = (156, struct.pack("<I", int(round(bpm * 1000))))

    def pattern_mode(self) -> bool:
        """True when FL would render only the selected pattern of a project that has a playlist (event 9 = 0)."""
        return next((v for eid, v in self.events if eid == 9), b"\x01") == b"\x00" and bool(self.playlist())

    def set_song_mode(self) -> None:
        """Make FL play and render the playlist (event 9 = 1), not only the selected pattern (0). A file without it counts as a song."""
        idx = [k for k, (eid, _) in enumerate(self.events) if eid == 9]
        if len(idx) > 1:
            raise FlpError(f"expected one play mode event, found {len(idx)}")
        if idx:
            self.events[idx[0]] = (9, b"\x01")

    def change_tempo(self, bpm: float) -> dict:
        """Another project tempo, with the playlist changed the way FL 26.2.3 does it:
        an audio clip that keeps its own speed (event 215 without a stretch time) keeps its seconds, so its length in ticks
        changes; clips that follow the tempo, patterns, automation clips, markers and all positions stay as they are.
        Refused with tempo automation: the tempo would then change inside the song."""
        old = self.tempo
        if isinstance(bpm, bool) or not isinstance(bpm, (int, float)) or not 10 <= bpm <= 522:
            raise FlpError('tempo_bpm must be a number within 10..522')
        if not old or sum(eid == 156 for eid, _ in self.events) != 1:
            raise FlpError('the project needs exactly one tempo event with a tempo above 0')
        info = self.channel_info()
        if any(eid == AUTOMATION_LINK_EVENT and len(v) == AUTOMATION_LINK_SIZE
               and struct.unpack_from('<I', v, 8)[0] == TEMPO_CONTROL_ID for eid, v in self.events) \
                or any(c.get('type') == AUTOMATION_CLIP_CHANNEL_TYPE and 'tempo' in c.get('name', '').lower() for c in info.values()):
            raise FlpError('the project automates its tempo; a single new tempo would not hold')
        if any(row['control_id'] == TEMPO_CONTROL_ID for rows in self.automation_events().values() for row in rows):
            raise FlpError('the project automates its tempo; a single new tempo would not hold')
        items = self.playlist()
        old_milli, new_milli = int(round(old * 1000)), int(round(bpm * 1000))
        resized = following = 0
        for item in items:   # copies: nothing of the project changes before every clip has been understood
            if item.channel is None or info.get(item.channel, {}).get('type') != 4:
                continue
            if self.clip_stretch_raw(item.channel)[0] != 0:
                following += 1
            elif new_milli != old_milli:
                item.length = max(1, (2 * item.length * new_milli + old_milli) // (2 * old_milli))
                resized += 1
        if resized:
            self.set_playlist(items)
        self.set_tempo(bpm)
        return {'from_bpm': old, 'to_bpm': self.tempo, 'audio_clips_resized': resized, 'audio_clips_following': following,
                'overlapping_clips': overlapping_clips(items)}

    def clip_stretch_raw(self, channel: int) -> tuple[float, int]:
        """(stretch time, multiplier) of one audio clip channel from event 215; time 0 = the clip keeps its own speed."""
        rows = [v for eid, v in self.events[slice(*self._channel_span(channel))] if eid == 215]
        if len(rows) != 1 or len(rows[0]) != 168:
            raise FlpError(f'audio clip channel {channel}: its stretch settings cannot be read')
        units, multiplier = struct.unpack_from('<f', rows[0], 96)[0], struct.unpack_from('<i', rows[0], 104)[0]
        if not math.isfinite(units) or units < 0:
            raise FlpError(f'audio clip channel {channel}: its stretch settings cannot be read')
        return units, multiplier

    # -- channel levels --------------------------------------------------
    def _levels_event(self, index: int) -> int:
        """Position of the one 24-byte event 219 of channel `index`; FlpError otherwise.

        EVIDENCE: u32 at byte 4 is the channel
        volume, raw/12800 = FL's volume_normalized, matched to live readings on
        37 channels of sampler, plugin-generator and audio-clip type.
        """
        found = [b for b in self._channel_blocks() if b[0] == index]
        if len(found) != 1:
            raise FlpError(f'channel {index}: expected one channel block, found {len(found)}')
        _, start, end = found[0]
        types = [v for eid, v in self.events[start:end] if eid == 21]
        if len(types) != 1 or len(types[0]) != 1 or types[0][0] not in CHANNEL_VOLUME_TYPES:
            raise FlpError(f'channel {index}: type has no validated volume layout')
        at = [k for k in range(start, end) if self.events[k][0] == CHANNEL_LEVELS_EVENT]
        if len(at) != 1 or len(self.events[at[0]][1]) != CHANNEL_LEVELS_SIZE:
            raise FlpError(f'channel {index}: expected one {CHANNEL_LEVELS_SIZE}-byte event {CHANNEL_LEVELS_EVENT}')
        return at[0]

    def channel_volume_raw(self, index: int) -> int | None:
        """Raw channel volume (0..12800; the sampler/plugin/audio default is 10000), or None
        when the channel does not exist."""
        if index not in {b[0] for b in self._channel_blocks()}:
            return None
        return struct.unpack_from('<I', self.events[self._levels_event(index)][1], 4)[0]

    def channel_volume(self, index: int) -> float | None:
        """Channel volume as FL's volume_normalized (raw / 12800; 0.78125 is the default)."""
        raw = self.channel_volume_raw(index)
        return None if raw is None else raw / CHANNEL_VOLUME_MAX_RAW

    def set_channel_volume_raw(self, index: int, raw: int) -> None:
        """Change only bytes 4..8 of the channel's event 219; same event, same length."""
        if type(raw) is not int or not 0 <= raw <= CHANNEL_VOLUME_MAX_RAW:
            raise FlpError(f'channel volume must be an integer within 0..{CHANNEL_VOLUME_MAX_RAW}')
        at = self._levels_event(index)
        value = bytearray(self.events[at][1])
        struct.pack_into('<I', value, 4, raw)
        self.events[at] = (CHANNEL_LEVELS_EVENT, bytes(value))

    def set_channel_volume(self, index: int, value: float) -> None:
        """Set the volume as volume_normalized 0..1 (rounded to the nearest raw step)."""
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
                or not 0 <= value <= 1:
            raise FlpError('normalized channel volume must be a finite number within 0..1')
        self.set_channel_volume_raw(index, round(value * CHANNEL_VOLUME_MAX_RAW))

    def channel_plugin_name(self, index: int) -> str | None:
        """Plug-in internal name (event 201) of channel `index`, '' if absent, or None if channel is missing."""
        if type(index) is not int or index not in {b[0] for b in self._channel_blocks()}:
            return None
        start, end = self._channel_span(index)
        found = [v for eid, v in self.events[start:end] if eid == 201]
        if not found:
            return ''
        if len(found) != 1:
            raise FlpError(f'channel {index}: expected one event 201, found {len(found)}')
        return found[0].decode('utf-16-le', 'replace').rstrip('\x00')

    def channel_wrapped_plugin(self, index: int) -> str | None:
        """Name of the plug-in inside a Fruity Wrapper channel, None when it is no wrapper or does not say."""
        if (self.channel_plugin_name(index) or '').casefold() != MIXER_WRAPPER_NAME:
            return None
        start, end = self._channel_span(index)
        return _wrapped_plugin_name(self.events[start:end])

    def channel_levels_raw(self, index: int) -> dict | None:
        """All six fields of channel `index`'s 24-byte event 219, or None if the channel does not exist.

        Fields: pan_raw (@0, u32), volume_raw (@4, u32), pitch_cents (@8, i32),
        filter_cutoff_raw (@12, u32), filter_resonance_raw (@16, u32), filter_type_raw (@20, u32).
        """
        if type(index) is not int or index not in {b[0] for b in self._channel_blocks()}:
            return None
        at = self._levels_event(index)
        pan_raw, volume_raw, pitch_cents, fcut_raw, fres_raw, ftype_raw = struct.unpack_from(
            '<IIiIII', self.events[at][1], 0
        )
        return {
            'pan_raw': pan_raw,
            'volume_raw': volume_raw,
            'pitch_cents': pitch_cents,
            'filter_cutoff_raw': fcut_raw,
            'filter_resonance_raw': fres_raw,
            'filter_type_raw': ftype_raw,
        }

    def channel_filter_raw(self, index: int) -> dict | None:
        """Raw filter cutoff and resonance (0..256) of channel `index`, or None if the channel does not exist."""
        raw = self.channel_levels_raw(index)
        if raw is None:
            return None
        return {
            'filter_cutoff_raw': raw['filter_cutoff_raw'],
            'filter_resonance_raw': raw['filter_resonance_raw'],
        }

    def channel_automation_targets(self, channel: int, *, rids: set[int]) -> tuple[list[dict], list[str]]:
        """Find automation references in events 216, 223, 226 and 227 targeting ``channel`` b5=0x00 ``rids``."""
        if type(channel) is not int or not 0 <= channel < 0x1000:
            raise FlpError(f'channel must be an integer within 0..{0xFFF}')
        candidates: list[dict] = []
        links, unrecognized = self.automation_links()
        for eid, value in self.events:
            if eid in (AUTOMATION_INITIAL_EVENT, AUTOMATION_EVENT):
                src = str(eid)
                for _tick, cid, _val in self._automation_records(value, eid):
                    candidates.append({'source': src, 'control_id': cid})
            elif eid == REMOTE_LINK_EVENT:
                if len(value) != REMOTE_LINK_SIZE:
                    unrecognized.append(
                        f'event {REMOTE_LINK_EVENT} has unexpected length {len(value)} (expected {REMOTE_LINK_SIZE})'
                    )
                    continue
                cid = struct.unpack_from('<I', value, 8)[0]
                candidates.append({'source': str(REMOTE_LINK_EVENT), 'control_id': cid})
        candidates.extend(links)
        matches: list[dict] = []
        seen: set[tuple[str, int, int | None]] = set()
        for entry in candidates:
            cid = entry['control_id']
            if ((cid >> 16) & 0xFFFF) != channel or ((cid >> 8) & 0xFF) != 0 or (cid & 0xFF) not in rids:
                continue
            dedup_key = (entry['source'], cid, entry.get('channel'))
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            row: dict = {'source': entry['source'], 'control_id': cid}
            if 'channel' in entry:
                row['channel'] = entry['channel']
                row['channel_name'] = entry['channel_name']
            matches.append(row)
        return matches, unrecognized

    def set_channel_params_raw(
        self,
        index: int,
        *,
        filter_cutoff_raw: int | None = None,
        filter_resonance_raw: int | None = None,
        expected_before: dict | None = None,
    ) -> dict:
        """Set raw filter_cutoff_raw (@12, 0..256) and/or filter_resonance_raw (@16, 0..256) in event 219.

        Guards against missing/type-5 channels, bad event 219 layouts, automated knobs (216/223/226/227),
        unrecognized automation links, and stale ``expected_before``. All other bytes stay unchanged.
        """
        if type(index) is not int:
            raise FlpError('channel must be an integer')
        at = self._levels_event(index)
        wanted: dict[str, tuple[int, int, int]] = {}
        for name, offset, rid, val in (
            ('filter_cutoff_raw', 12, CHANNEL_KNOB_FCUT_RID, filter_cutoff_raw),
            ('filter_resonance_raw', 16, CHANNEL_KNOB_FRES_RID, filter_resonance_raw),
        ):
            if val is None:
                continue
            if type(val) is not int or not CHANNEL_FILTER_MIN_RAW <= val <= CHANNEL_FILTER_MAX_RAW:
                raise FlpError(
                    f'{name} must be an integer within {CHANNEL_FILTER_MIN_RAW}..{CHANNEL_FILTER_MAX_RAW}'
                )
            wanted[name] = (offset, rid, val)
        if not wanted:
            raise FlpError('at least one of filter_cutoff_raw or filter_resonance_raw is required')
        hits, unrec = self.channel_automation_targets(index, rids={rid for _, rid, _ in wanted.values()})
        if unrec:
            raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
        if hits:
            raise FlpError(
                f'channel {index} parameter(s) have automation {[hex(m["control_id"]) for m in hits]}; '
                'refusing to overwrite'
            )
        raw_219 = self.events[at][1]
        before = {name: struct.unpack_from('<I', raw_219, off)[0] for name, (off, _, _) in wanted.items()}
        after = {name: val for name, (_, _, val) in wanted.items()}
        if expected_before is not None:
            if not isinstance(expected_before, dict) or set(expected_before) != set(wanted):
                raise FlpError(f'expected_before must contain exactly {sorted(wanted)}')
            for name in wanted:
                exp_val = expected_before[name]
                cur_val = before[name]
                if type(exp_val) is not int or exp_val != cur_val:
                    raise FlpError(
                        f'stale expectation for channel {index} {name}: expected {exp_val!r}, actual {cur_val}'
                    )
        buf = bytearray(raw_219)
        for _name, (off, _rid, val) in wanted.items():
            struct.pack_into('<I', buf, off, val)
        self.events[at] = (CHANNEL_LEVELS_EVENT, bytes(buf))
        return {'channel': index, 'before': before, 'after': after}

    # -- channel envelopes & LFO (event 218, slots 0..4; measured in FL) --
    def _envelope_event(self, index: int, envelope: str = 'volume') -> int:
        """Event position of the requested 68-byte event 218 record for sampler channel ``index``."""
        if type(index) is not int:
            raise FlpError('channel must be an integer')
        if not isinstance(envelope, str) or envelope not in CHANNEL_ENVELOPE_SLOTS:
            raise FlpError(f'envelope must be one of {list(CHANNEL_ENVELOPE_NAMES)}')
        slot = CHANNEL_ENVELOPE_SLOTS[envelope]
        start, end = self._channel_span(index)
        types = [v for eid, v in self.events[start:end] if eid == 21]
        if len(types) != 1 or len(types[0]) != 1 or types[0][0] not in CHANNEL_ENVELOPE_TYPES:
            raise FlpError(f'channel {index}: channel envelopes are supported for sampler channels only')
        found = [k for k in range(start, end) if self.events[k][0] == CHANNEL_ENVELOPE_EVENT]
        if len(found) != CHANNEL_ENVELOPE_COUNT:
            raise FlpError(
                f'channel {index}: expected {CHANNEL_ENVELOPE_COUNT} event {CHANNEL_ENVELOPE_EVENT} records, '
                f'found {len(found)}'
            )
        at = found[slot]
        if len(self.events[at][1]) != CHANNEL_ENVELOPE_SIZE:
            raise FlpError(
                f'channel {index}: {envelope} envelope event {CHANNEL_ENVELOPE_EVENT} is '
                f'{len(self.events[at][1])} bytes (expected {CHANNEL_ENVELOPE_SIZE})'
            )
        return at

    def _volume_envelope_event(self, index: int) -> int:
        """Event position of the Volume (slot 1) 68-byte event 218 record for channel ``index``."""
        return self._envelope_event(index, 'volume')

    def channel_envelope_raw(self, index: int, envelope: str = 'volume') -> dict | None:
        """All 16 raw envelope/LFO fields from event 218 slot for ``envelope``, or None if channel does not exist."""
        if type(index) is not int or index not in {b[0] for b in self._channel_blocks()}:
            return None
        at = self._envelope_event(index, envelope)
        raw = self.events[at][1]
        en_raw = struct.unpack_from('<i', raw, CHANNEL_ENVELOPE_OFFSETS['enabled'])[0]
        if en_raw not in (0, -1):
            raise FlpError(f'channel {index}: unexpected {envelope} envelope enabled value {en_raw}')
        out: dict[str, bool | int] = {}
        for name, off in CHANNEL_ENVELOPE_OFFSETS.items():
            if name == 'enabled':
                out[name] = en_raw == -1
            else:
                out[name] = struct.unpack_from('<i', raw, off)[0]
        return out

    def channel_envelopes_raw(self, index: int, *, include_defaults: bool = False) -> dict[str, dict] | None:
        """Envelopes of sampler channel ``index`` keyed by name (non-default only unless ``include_defaults=True``)."""
        if type(index) is not int or index not in {b[0] for b in self._channel_blocks()}:
            return None
        out: dict[str, dict] = {}
        for name in CHANNEL_ENVELOPE_NAMES:
            row = self.channel_envelope_raw(index, name)
            assert row is not None
            if include_defaults or row != CHANNEL_ENVELOPE_DEFAULTS[name]:
                out[name] = row
        return out

    def channel_volume_envelope_raw(self, index: int) -> dict | None:
        """Raw 6-field Volume envelope from event 218 slot 1, or None if channel does not exist."""
        full = self.channel_envelope_raw(index, 'volume')
        if full is None:
            return None
        return {k: full[k] for k in CHANNEL_ENVELOPE_VOLUME_FIELDS}

    def _unknown_channel_automation(self, index: int) -> tuple[list[str], list[str]]:
        """Controls of the channel, automated or linked, other than volume, pan, cutoff, resonance and pitch."""
        links, unrecognized = self.automation_links()
        ids = [row['control_id'] for row in links]
        for eid, value in self.events:
            if eid in (AUTOMATION_INITIAL_EVENT, AUTOMATION_EVENT):
                ids += [cid for _tick, cid, _val in self._automation_records(value, eid)]
            elif eid == REMOTE_LINK_EVENT:
                if len(value) == REMOTE_LINK_SIZE:
                    ids.append(struct.unpack_from('<I', value, 8)[0])
                else:
                    unrecognized.append(f'event {REMOTE_LINK_EVENT} has unexpected length {len(value)}')
        return sorted({hex(c) for c in ids if c >> 16 == index and c & 0xFFFF > 4}), unrecognized

    def set_channel_envelope_raw(
        self,
        index: int,
        *,
        envelope: str = 'volume',
        enabled: bool | None = None,
        predelay: int | None = None,
        attack: int | None = None,
        hold: int | None = None,
        decay: int | None = None,
        sustain: int | None = None,
        release: int | None = None,
        amount: int | None = None,
        lfo_predelay: int | None = None,
        lfo_attack: int | None = None,
        lfo_amount: int | None = None,
        lfo_speed: int | None = None,
        lfo_shape: int | None = None,
        attack_tension: int | None = None,
        decay_tension: int | None = None,
        release_tension: int | None = None,
        expected_before: dict | None = None,
    ) -> dict:
        """Set raw fields of one event 218 envelope slot (pan/volume/cutoff/resonance/pitch) on a sampler channel.

        Leaves byte @0 flags and all other slots/bytes unchanged. Refused when the channel has a link or
        automation of an unknown control.
        """
        at = self._envelope_event(index, envelope)
        raw_inputs = {
            'enabled': enabled,
            'predelay': predelay,
            'attack': attack,
            'hold': hold,
            'decay': decay,
            'sustain': sustain,
            'release': release,
            'amount': amount,
            'lfo_predelay': lfo_predelay,
            'lfo_attack': lfo_attack,
            'lfo_amount': lfo_amount,
            'lfo_speed': lfo_speed,
            'lfo_shape': lfo_shape,
            'attack_tension': attack_tension,
            'decay_tension': decay_tension,
            'release_tension': release_tension,
        }
        wanted: dict[str, bool | int] = {}
        for name, val in raw_inputs.items():
            if val is None:
                continue
            if name == 'enabled':
                if type(val) is not bool:
                    raise FlpError('enabled must be a boolean')
            elif name in CHANNEL_ENVELOPE_TIME_FIELDS:
                if type(val) is not int or not CHANNEL_ENVELOPE_TIME_MIN_RAW <= val <= CHANNEL_ENVELOPE_TIME_MAX_RAW:
                    raise FlpError(
                        f'{name} must be an integer within '
                        f'{CHANNEL_ENVELOPE_TIME_MIN_RAW}..{CHANNEL_ENVELOPE_TIME_MAX_RAW}'
                    )
            elif name == 'sustain':
                if type(val) is not int or not CHANNEL_ENVELOPE_SUSTAIN_MIN_RAW <= val <= CHANNEL_ENVELOPE_SUSTAIN_MAX_RAW:
                    raise FlpError(
                        f'sustain must be an integer within '
                        f'{CHANNEL_ENVELOPE_SUSTAIN_MIN_RAW}..{CHANNEL_ENVELOPE_SUSTAIN_MAX_RAW}'
                    )
            elif name in ('amount', 'lfo_amount'):
                if type(val) is not int or not CHANNEL_ENVELOPE_AMOUNT_MIN_RAW <= val <= CHANNEL_ENVELOPE_AMOUNT_MAX_RAW:
                    raise FlpError(
                        f'{name} must be an integer within '
                        f'{CHANNEL_ENVELOPE_AMOUNT_MIN_RAW}..{CHANNEL_ENVELOPE_AMOUNT_MAX_RAW}'
                    )
            elif name == 'lfo_shape':
                if type(val) is not int or not CHANNEL_ENVELOPE_LFO_SHAPE_MIN_RAW <= val <= CHANNEL_ENVELOPE_LFO_SHAPE_MAX_RAW:
                    raise FlpError(
                        f'lfo_shape must be an integer within '
                        f'{CHANNEL_ENVELOPE_LFO_SHAPE_MIN_RAW}..{CHANNEL_ENVELOPE_LFO_SHAPE_MAX_RAW}'
                    )
            elif name in ('attack_tension', 'decay_tension', 'release_tension'):
                if type(val) is not int or not CHANNEL_ENVELOPE_TENSION_MIN_RAW <= val <= CHANNEL_ENVELOPE_TENSION_MAX_RAW:
                    raise FlpError(
                        f'{name} must be an integer within '
                        f'{CHANNEL_ENVELOPE_TENSION_MIN_RAW}..{CHANNEL_ENVELOPE_TENSION_MAX_RAW}'
                    )
            wanted[name] = val
        if not wanted:
            raise FlpError(f'at least one envelope field is required: {list(CHANNEL_ENVELOPE_FIELDS)}')
        if envelope == 'pan' and any(not name.startswith('lfo_') for name in wanted):
            raise FlpError('only the lfo_ fields of the pan envelope do anything: in FL renders its envelope part stayed silent')
        hits, unrec = self._unknown_channel_automation(index)
        if unrec:
            raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
        if hits:
            raise FlpError(f'channel {index} has automation of unknown control(s) {hits}, possibly its envelope; refusing')
        current = self.channel_envelope_raw(index, envelope)
        assert current is not None
        before = {k: current[k] for k in wanted}
        after = dict(wanted)
        if expected_before is not None:
            if not isinstance(expected_before, dict) or set(expected_before) != set(wanted):
                raise FlpError(f'expected_before must contain exactly {sorted(wanted)}')
            for k in wanted:
                exp_val = expected_before[k]
                cur_val = before[k]
                if type(exp_val) is not type(cur_val) or exp_val != cur_val:
                    raise FlpError(
                        f'stale expectation for channel {index} {envelope} envelope {k}: '
                        f'expected {exp_val!r}, actual {cur_val}'
                    )
        buf = bytearray(self.events[at][1])
        for k, val in wanted.items():
            packed = (-1 if val else 0) if k == 'enabled' else int(val)
            struct.pack_into('<i', buf, CHANNEL_ENVELOPE_OFFSETS[k], packed)
        self.events[at] = (CHANNEL_ENVELOPE_EVENT, bytes(buf))
        return {'channel': index, 'envelope': envelope, 'before': before, 'after': after}

    def set_channel_volume_envelope_raw(
        self,
        index: int,
        *,
        enabled: bool | None = None,
        attack: int | None = None,
        hold: int | None = None,
        decay: int | None = None,
        sustain: int | None = None,
        release: int | None = None,
        expected_before: dict | None = None,
    ) -> dict:
        """Set raw Volume envelope fields in event 218 slot 1. Refused when the channel has a link or automation of an unknown control."""
        return self.set_channel_envelope_raw(
            index,
            envelope='volume',
            enabled=enabled,
            attack=attack,
            hold=hold,
            decay=decay,
            sustain=sustain,
            release=release,
            expected_before=expected_before,
        )

    # -- sampler channel sample ------------------------------------------
    def _sample_event(self, index: int) -> int | None:
        """Position of the one event 196 of sampler channel `index`; None when the channel does not
        exist; FlpError for any other type or a layout other than exactly one 196.

        EVIDENCE: in FL-written files two sampler channels with different
        samples differ only in 196 and the identity events 64, 104, 203, 212.
        """
        found = [b for b in self._channel_blocks() if b[0] == index]
        if not found:
            return None
        if len(found) != 1:
            raise FlpError(f'channel {index}: expected one channel block, found {len(found)}')
        _, start, end = found[0]
        types = [v for eid, v in self.events[start:end] if eid == 21]
        if len(types) != 1 or len(types[0]) != 1 or types[0][0] != SAMPLER_TYPE:
            raise FlpError(f'channel {index}: not a sampler channel (audio clips, plugins and automation are refused)')
        at = [k for k in range(start, end) if self.events[k][0] == SAMPLE_PATH_EVENT]
        if len(at) != 1:
            raise FlpError(f'channel {index}: expected one sample path event {SAMPLE_PATH_EVENT}, found {len(at)}')
        value = self.events[at[0]][1]
        if len(value) < 2 or len(value) % 2 or value[-2:] != b'\x00\x00':
            raise FlpError(f'channel {index}: sample path is not a NUL-terminated UTF-16LE string')
        return at[0]

    def channel_sample_path(self, index: int) -> str | None:
        """Sample path of a sampler channel as FL stored it (`%FLStudioFactoryData%\\...` or absolute);
        None when the channel does not exist; FlpError for a non-sampler channel."""
        at = self._sample_event(index)
        if at is None:
            return None
        try:
            return self.events[at][1][:-2].decode('utf-16-le')
        except UnicodeDecodeError as exc:
            raise FlpError(f'channel {index}: sample path is not valid UTF-16LE') from exc

    def set_channel_sample_path(self, index: int, path: str) -> None:
        """Replace only the sample path event (196) of a sampler channel; the event keeps its position,
        its length follows the new text (re-serialisation writes the variable length). Every other
        event is untouched."""
        if not isinstance(path, str) or not path or '\x00' in path or len(path) > 259:
            raise FlpError('sample path must be a non-empty text of at most 259 characters without NUL')
        try:
            value = (path + '\x00').encode('utf-16-le')
        except UnicodeEncodeError as exc:
            raise FlpError('sample path is not encodable as UTF-16LE') from exc
        at = self._sample_event(index)
        if at is None:
            raise FlpError(f'channel {index} does not exist')
        self.events[at] = (SAMPLE_PATH_EVENT, value)

    # -- mixer insert volume ---------------------------------------------
    def _mixer_blocks(self) -> list[int]:
        """Positions of the insert header events (236): Master first, 'current' insert last."""
        return [k for k, (eid, _) in enumerate(self.events) if eid == 236]

    def mixer_insert_name(self, insert: int) -> str | None:
        """Name of insert `insert` ('' when unnamed); None when no such insert block exists.

        EVIDENCE: the name is event 204 directly before the insert's 236 header; inserts 2..5 of the
        template read exactly the names FL reported live.
        """
        blocks = self._mixer_blocks()
        if type(insert) is not int or not 0 <= insert < len(blocks):
            return None
        before = blocks[insert] - 1
        if before >= 0 and self.events[before][0] == 204:
            return self.events[before][1].decode('utf-16-le', 'replace').rstrip('\x00')
        return ''

    def set_mixer_insert_name(self, insert: int, new_name: str, *, expected_name: str) -> dict:
        """Name an insert (event 204 directly before its 236 header; an unnamed insert has none). Not the Master."""
        blocks = self._mixer_blocks()
        if type(insert) is not int or not 1 <= insert < len(blocks) - 1:   # the last block is the 'current' insert
            raise FlpError(f'insert must be an integer within 1..{len(blocks) - 2}')
        if not isinstance(new_name, str) or not 1 <= len(new_name) <= 64 or new_name != new_name.strip() \
                or any(ord(c) < 32 for c in new_name):
            raise FlpError('new_name must be stripped text of 1..64 characters without control characters')
        old = self.mixer_insert_name(insert)
        if old != expected_name:
            raise FlpError(f'insert {insert} is named {old!r}, expected {expected_name!r}')
        at, event = blocks[insert], (204, (new_name + '\x00').encode('utf-16-le'))
        if self.events[at - 1][0] == 204:
            self.events[at - 1] = event
        else:
            self.events.insert(at, event)
        return {'insert': insert, 'name_before': old, 'name_after': new_name}

    def _mixer_volume_records(self, insert: int) -> tuple[int, list[int]]:
        """(event position, byte offsets of every volume record of `insert`); FlpError on a bad layout."""
        if type(insert) is not int or not 0 <= insert <= MIXER_INSERT_MAX:
            raise FlpError(f'insert must be an integer within 0..{MIXER_INSERT_MAX}')
        at = [k for k, (eid, _) in enumerate(self.events) if eid == MIXER_EVENT]
        if len(at) != 1:
            raise FlpError(f'expected one mixer event {MIXER_EVENT}, found {len(at)}')
        data = self.events[at[0]][1]
        if len(data) % MIXER_RECORD_SIZE:
            raise FlpError(f'mixer event {MIXER_EVENT} is not a whole number of {MIXER_RECORD_SIZE}-byte records')
        slot = MIXER_SLOT_BASE + insert * 64
        return at[0], [o for o in range(0, len(data), MIXER_RECORD_SIZE)
                       if struct.unpack_from('<IBBH', data, o) == (0, MIXER_VOLUME_ID, 0x1F, slot)]

    def _mixer_volume_record(self, insert: int) -> tuple[int, int]:
        at, found = self._mixer_volume_records(insert)
        if len(found) != 1:
            raise FlpError(f'insert {insert}: expected one volume record, found {len(found)}')
        return at, found[0]

    def mixer_volume_raw(self, insert: int) -> int | None:
        """Raw insert volume (12800 = FL default 0.8 / 0 dB); None when the insert has no record;
        FlpError when the event layout is unexpected or the record is duplicated."""
        at, found = self._mixer_volume_records(insert)
        if not found:
            return None
        if len(found) != 1:
            raise FlpError(f'insert {insert}: expected one volume record, found {len(found)}')
        return struct.unpack_from('<I', self.events[at][1], found[0] + 8)[0]

    def set_mixer_volume_raw(self, insert: int, raw: int, allow_master: bool = False) -> None:
        """Change only the 4 value bytes of the insert's volume record; same event, same length.

        Master (0) is refused unless `allow_master`. Values above 12800 are refused: no live
        reading proves the scale there.
        """
        if insert == 0 and not allow_master:
            raise FlpError('the master insert is refused unless explicitly allowed')
        if type(raw) is not int or not 0 <= raw <= MIXER_VOLUME_MAX_RAW:
            raise FlpError(f'insert volume must be an integer within 0..{MIXER_VOLUME_MAX_RAW}')
        at, offset = self._mixer_volume_record(insert)
        data = bytearray(self.events[at][1])
        struct.pack_into('<I', data, offset + 8, raw)
        self.events[at] = (MIXER_EVENT, bytes(data))

    # -- mixer inspection & FX chain cloning -----------------------------
    def _major_version(self) -> int | None:
        version = self.version
        if not version:
            return None
        head = version.split('.', 1)[0]
        return int(head) if head.isdigit() else None

    def _parse_mixer_225(self) -> tuple[int | None, str, int | None, dict[tuple[int, int, int], list[tuple[int, int]]]]:
        """Decode event 225 into ``(event_index, layout, slot_base, records)``.

        ``records`` maps ``(b5, rid, slot)`` to ``[(byte_offset, u32_value), ...]`` for reserved==0 records.
        ``layout`` is ``"fl24_2_plus"`` (0x7000/0x8000/0xED40), ``"legacy_0x2000"`` (0x2000/0x3000), or ``"unknown"``.
        """
        at = [k for k, (eid, _) in enumerate(self.events) if eid == MIXER_EVENT]
        if not at:
            return None, 'unknown', None, {}
        if len(at) != 1:
            raise FlpError(f'expected one mixer event {MIXER_EVENT}, found {len(at)}')
        data = self.events[at[0]][1]
        if len(data) % MIXER_RECORD_SIZE:
            raise FlpError(f'mixer event {MIXER_EVENT} is not a whole number of {MIXER_RECORD_SIZE}-byte records')
        records: dict[tuple[int, int, int], list[tuple[int, int]]] = {}
        has_modern = has_legacy = False
        current_addr = mixer_slot_address(MIXER_CURRENT_INSERT, 0)
        for offset in range(0, len(data), MIXER_RECORD_SIZE):
            rsv, rid, b5, slot, value = struct.unpack_from('<IBBHI', data, offset)
            if rsv != 0:
                continue
            records.setdefault((b5, rid, slot), []).append((offset, value))
            if b5 == MIXER_PARAM_KIND and rid in (MIXER_FX_ENABLED_ID, MIXER_FX_MIX_ID, MIXER_VOLUME_ID):
                hi = slot & 0xF000
                if hi in (MIXER_SLOT_BASE, MIXER_SLOT_BASE_HIGH) or slot == current_addr:
                    has_modern = True
                elif hi in (MIXER_SLOT_BASE_LEGACY, MIXER_SLOT_BASE_LEGACY_HIGH):
                    has_legacy = True
        if has_modern and not has_legacy:
            return at[0], 'fl24_2_plus', MIXER_SLOT_BASE, records
        if has_legacy and not has_modern:
            return at[0], 'legacy_0x2000', MIXER_SLOT_BASE_LEGACY, records
        return at[0], 'unknown', None, records

    @staticmethod
    def _is_last_block_current(blocks: list[int], records: dict[tuple[int, int, int], list[tuple[int, int]]]) -> bool:
        if len(blocks) < 2:
            return False
        current_key = (MIXER_PARAM_KIND, MIXER_VOLUME_ID, mixer_slot_address(MIXER_CURRENT_INSERT, 0))
        normal_key = (MIXER_PARAM_KIND, MIXER_VOLUME_ID, mixer_slot_address(len(blocks) - 1, 0))
        return current_key in records and normal_key not in records

    def _mixer_insert_slot_span(self, insert: int) -> tuple[int, int]:
        """``(start, end_exclusive)`` of the slot region after event 236 (ending at event 235 or the last marker 98).

        FL 26.2 puts event 53 (the insert's slot count) before the slots; it is not part of the region."""
        blocks = self._mixer_blocks()
        if type(insert) is not int or not 0 <= insert < len(blocks):
            raise FlpError(f'mixer insert {insert} does not exist')
        start = blocks[insert] + 1
        limit = blocks[insert + 1] if insert + 1 < len(blocks) else len(self.events)
        slot_count = MIXER_FX_SLOT_COUNT
        if start < limit and self.events[start][0] == MIXER_FX_SLOT_TOTAL_EVENT:
            slot_count = self.events[start][1][0]
            if not 1 <= slot_count <= MIXER_FX_SLOT_COUNT_MAX:
                raise FlpError(f'mixer insert {insert}: unsupported number of FX slots {slot_count}')
            start += 1
        end = next((k for k in range(start, limit) if self.events[k][0] == MIXER_SEND_MASK_EVENT), None)
        if end is None:
            # FL 24.2.99 omits event 235 when an insert has no outgoing sends; end right after marker 98 (9).
            marker_positions = [k for k in range(start, limit) if self.events[k][0] == MIXER_FX_SLOT_EVENT]
            if len(marker_positions) != slot_count:
                raise FlpError(f'mixer insert {insert}: missing send mask event {MIXER_SEND_MASK_EVENT}')
            end = marker_positions[-1] + 1
        markers = [struct.unpack('<H', v)[0] for eid, v in self.events[start:end]
                   if eid == MIXER_FX_SLOT_EVENT and len(v) == 2]
        if markers != list(range(slot_count)):
            raise FlpError(f'mixer insert {insert}: expected FX slot markers 0..{slot_count - 1}, found {markers}')
        if end == start or self.events[end - 1][0] != MIXER_FX_SLOT_EVENT:
            raise FlpError(f'mixer insert {insert}: slot region does not end with event {MIXER_FX_SLOT_EVENT}')
        return start, end

    @staticmethod
    def _group_slot_events(span: list[tuple[int, bytes]]) -> dict[int, list[tuple[int, bytes]]]:
        """Group slot sub-events by slot index. Event 98 terminates (follows) its slot's events."""
        groups: dict[int, list[tuple[int, bytes]]] = {}
        pending: list[tuple[int, bytes]] = []
        for eid, value in span:
            if eid == MIXER_FX_SLOT_EVENT:
                if len(value) != 2:
                    raise FlpError(f'unexpected length {len(value)} for slot marker event {MIXER_FX_SLOT_EVENT}')
                slot = struct.unpack('<H', value)[0]
                if not 0 <= slot < MIXER_FX_SLOT_COUNT_MAX or slot in groups:
                    raise FlpError(f'FX slot marker {slot} is repeated or out of range 0..{MIXER_FX_SLOT_COUNT_MAX - 1}')
                groups[slot] = pending
                pending = []
                continue
            pending.append((eid, value))
        if pending:
            raise FlpError(f'trailing FX event(s) found after final slot marker {MIXER_FX_SLOT_EVENT}')
        return groups

    @staticmethod
    def _single_u32(records: dict[tuple[int, int, int], list[tuple[int, int]]],
                    key: tuple[int, int, int]) -> int | None:
        found = records.get(key)
        if not found or len(found) != 1:
            return None
        return found[0][1]

    def _parse_slot_span(self, span: list[tuple[int, bytes]], insert_addr: int,
                         records: dict[tuple[int, int, int], list[tuple[int, int]]],
                         *, strict_events: bool = False) -> list[dict]:
        """Metadata of every occupied FX slot in ``span``. Never exposes raw state bytes or wrapper paths.

        Refuses non-empty slots without plug-in name event 201 (never treats orphan state as empty).
        When ``strict_events=True``, also refuses any event id outside ``MIXER_FX_ALLOWED_SLOT_EVENTS``.
        """
        groups = self._group_slot_events(span)
        slots: list[dict] = []
        for fx_slot in sorted(groups):
            sub = groups[fx_slot]
            if not sub:
                continue
            if strict_events:
                unknown = sorted({eid for eid, _ in sub if eid not in MIXER_FX_ALLOWED_SLOT_EVENTS})
                if unknown:
                    raise FlpError(f'FX slot {fx_slot}: unsupported event id(s) {unknown} inside slot')
            plugins = [v for eid, v in sub if eid == MIXER_FX_PLUGIN_EVENT]
            if not plugins:
                ids = [eid for eid, _ in sub]
                raise FlpError(f'FX slot {fx_slot}: non-empty slot has events {ids} without plug-in name event '
                               f'{MIXER_FX_PLUGIN_EVENT}')
            if len(plugins) != 1:
                raise FlpError(f'FX slot {fx_slot}: expected one plug-in name event {MIXER_FX_PLUGIN_EVENT}, '
                               f'found {len(plugins)}')
            plugin = plugins[0].decode('utf-16-le', 'replace').rstrip('\x00')
            states = [v for eid, v in sub if eid == MIXER_FX_STATE_EVENT]
            state_bytes = len(states[0]) if len(states) == 1 else None
            enabled_raw = self._single_u32(records, (MIXER_PARAM_KIND, MIXER_FX_ENABLED_ID, insert_addr + fx_slot))
            mix_raw = self._single_u32(records, (MIXER_PARAM_KIND, MIXER_FX_MIX_ID, insert_addr + fx_slot))
            slots.append({
                'slot': fx_slot,
                'plugin': plugin,
                'enabled': None if enabled_raw is None else bool(enabled_raw),
                'mix_raw': mix_raw,
                'state_bytes': state_bytes,
                'is_wrapper': plugin.casefold() == MIXER_WRAPPER_NAME,
            })
            if slots[-1]['is_wrapper']:
                slots[-1]['wrapped_plugin'] = _wrapped_plugin_name(sub)
        return slots

    def _automation_clip_event(self, channel: int) -> int:
        """Index of the one well-formed event 234 of an automation clip channel."""
        if type(channel) is not int or channel not in {b[0] for b in self._channel_blocks()}:
            raise FlpError(f'channel {channel!r} does not exist')
        if self.channel_info()[channel].get('type') != AUTOMATION_CLIP_CHANNEL_TYPE:
            raise FlpError(f'channel {channel} is not an automation clip')
        start, end = self._channel_span(channel)
        found = [k for k in range(start, end) if self.events[k][0] == AUTOMATION_CLIP_EVENT]
        if len(found) != 1:
            raise FlpError(f'channel {channel}: expected one event {AUTOMATION_CLIP_EVENT}, found {len(found)}')
        data = self.events[found[0]][1]
        count = struct.unpack_from('<I', data, 17)[0] if len(data) >= AUTOMATION_CLIP_HEAD else 0
        if count < 1 or len(data) != AUTOMATION_CLIP_HEAD + count * AUTOMATION_CLIP_POINT.size + AUTOMATION_CLIP_TAIL:
            raise FlpError(f'channel {channel}: unsupported automation clip layout ({len(data)} bytes)')
        return found[0]

    def automation_clip_points(self, channel: int) -> list[dict]:
        """The points of one automation clip: {beat (from the clip start), value 0..1, tension, shape}."""
        data = self.events[self._automation_clip_event(channel)][1]
        names = {number: name for name, number in AUTOMATION_CLIP_SHAPES.items()}
        beat, out = 0.0, []
        for k in range(struct.unpack_from('<I', data, 17)[0]):
            delta, value, tension, shape = AUTOMATION_CLIP_POINT.unpack_from(
                data, AUTOMATION_CLIP_HEAD + k * AUTOMATION_CLIP_POINT.size)
            beat += delta
            out.append({'beat': beat, 'value': value, 'tension': tension, 'shape': names.get(shape & 0xFF, shape & 0xFF)})
        return out

    @staticmethod
    def _pack_automation_points(points: list[dict]) -> tuple[bytes, float]:
        """Validate and pack automation clip breakpoints into 24-byte records ``(packed, length_beats)``."""
        if not isinstance(points, list) or not 2 <= len(points) <= AUTOMATION_CLIP_MAX_POINTS:
            raise FlpError(f'points must be a list of 2..{AUTOMATION_CLIP_MAX_POINTS} points')
        packed, last = b'', 0.0
        for k, point in enumerate(points):
            if not isinstance(point, dict) or not {'beat', 'value'} <= set(point) <= {'beat', 'value', 'tension', 'shape'}:
                raise FlpError(f'points[{k}]: must be {{beat, value, tension?, shape?}}')
            beat, value, tension = point['beat'], point['value'], point.get('tension', 0.0)
            shape = AUTOMATION_CLIP_SHAPES.get(point.get('shape', 'curve')) if isinstance(point.get('shape', 'curve'), str) else None
            for label, number, low, high in (('beat', beat, last, 1e6), ('value', value, 0.0, 1.0), ('tension', tension, -1.0, 1.0)):
                if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number) or not low <= number <= high:
                    raise FlpError(f'points[{k}].{label}: a number within {low:g}..{high:g}')
            if shape is None:
                raise FlpError(f'points[{k}].shape: one of {sorted(AUTOMATION_CLIP_SHAPES)}')
            if k == 0 and beat != 0:
                raise FlpError('points[0].beat: the first point must be at beat 0')
            single = struct.unpack('<f', struct.pack('<f', float(value)))[0]   # FL itself keeps single precision
            packed += AUTOMATION_CLIP_POINT.pack(float(beat) - last, single, float(tension), shape)
            last = float(beat)
        if last <= 0:
            raise FlpError('points: the last point must lie after beat 0')
        return packed, last

    def set_automation_clip_points(self, channel: int, points: list[dict], *, expected_name: str) -> dict:
        """Replace all points of an existing automation clip. The first point must be at beat 0; ``shape`` and
        ``tension`` describe the way TO a point. The clip's place, length and target are not touched."""
        at = self._automation_clip_event(channel)
        name = self.channel_info()[channel].get('name', '')
        if name != expected_name:
            raise FlpError(f'channel {channel} is named {name!r}, expected {expected_name!r}')
        packed, last = self._pack_automation_points(points)
        before = self.automation_clip_points(channel)
        data = self.events[at][1]
        self.events[at] = (AUTOMATION_CLIP_EVENT, data[:17] + struct.pack('<I', len(points)) + packed
                           + data[-AUTOMATION_CLIP_TAIL:])
        return {'channel': channel, 'name': name, 'points_before': len(before), 'points_after': len(points),
                'length_beats': last,
                'playlist_clips': sum(item.channel == channel for item in self.playlist())}

    def add_audio_clip_channel(self, name: str, sample_text: str, places: list[dict], *, mixer_insert: int = 0,
                               replaced_below: int = 0, stretch: dict | None = None) -> dict:
        """Create an audio clip channel (type 4) for ``sample_text`` and put it on the playlist. ``places``: ``track``
        (0-based), ``position`` and ``length`` in ticks, ``start_ms`` and ``end_ms`` in the sample. Needs no audio clip in
        the project: the channel is FL 26's untouched one; ``stretch`` (clip_stretch_values) lets it follow the tempo. Everything is checked before any change.
        ``replaced_below``: pattern clips and clips of channels below this number are about to be replaced, so they do
        not occupy a track."""
        own = self._channel_blocks()
        indexes = sorted(b[0] for b in own)
        if not own or indexes != list(range(len(indexes))) or len(indexes) != self.channels:
            raise FlpError('channel indexes are not 0..N-1 or the header count disagrees with the blocks')
        if len(indexes) >= MAX_CHANNELS:
            raise FlpError(f'at most {MAX_CHANNELS} channels')
        if not isinstance(name, str) or not name or '\x00' in name or len(name) > 64 or name != name.strip():
            raise FlpError('channel name must be non-empty text of at most 64 characters without NUL or surrounding spaces')
        clash = [i for i, c in self.channel_info().items() if c.get('name', '').casefold() == name.casefold()]
        if clash:
            raise FlpError(f'channel name {name!r} is already used by channel {clash[0]}')
        if not isinstance(sample_text, str) or not sample_text or '\x00' in sample_text:
            raise FlpError('sample path must be non-empty text')
        if type(mixer_insert) is not int or not 0 <= mixer_insert <= 125 or self.mixer_insert_name(mixer_insert) is None:
            raise FlpError(f'mixer insert {mixer_insert!r} does not exist in this project')
        if not places:
            raise FlpError('an audio clip needs at least one place on the playlist')
        group = None
        if any(eid == CHANNEL_GROUP_NAME_EVENT for eid, _ in self.events):
            groups = [n.casefold() for n in self._channel_group_region()[1]]
            group = next((groups.index(n) for n in ('audio', 'unsorted') if n in groups), None)
            if group is None:
                raise FlpError("no channel group for the new channel: this project has neither 'Audio' nor 'Unsorted'")
        self._require_playlist_profile()
        items, states, index = self.playlist(), self.playlist_tracks(), len(indexes)
        counter, added = max((i.counter for i in items), default=0), []
        for place in places:
            track, position, length = place['track'], place['position'], place['length']
            if type(track) is not int or not 0 <= track <= MAX_TRACK or not states.get(track + 1, {'enabled': True})['enabled']:
                raise FlpError(f'playlist track {track + 1} is disabled or does not exist')
            if type(position) is not int or type(length) is not int or position < 0 or length <= 0 or position + length > 0xFFFFFFFF:
                raise FlpError('position and length must be ticks within the 32-bit range')
            staying = [i for i in items if not replaced_below or (i.pattern is None and i.channel >= replaced_below)] + added
            if any(i.track == track and i.position < position + length and position < i.position + i.length for i in staying):
                raise FlpError(f'playlist track {track + 1} is already occupied across ticks [{position}, {position + length})')
            counter += 1
            added.append(PlaylistItem(position, length, track, channel=index, start_offset=place['start_ms'],
                                      end_offset=place['end_ms'], counter=counter, template=AUDIO_ITEM_TEMPLATE))
        filled = {64: struct.pack('<H', index), 203: (name + '\x00').encode('utf-16-le'), 196: (sample_text + '\x00').encode('utf-16-le'),
                  104: struct.pack('<H', mixer_insert), CHANNEL_GROUP_INDEX_EVENT: struct.pack('<i', group or 0)}
        block = [(eid, filled[eid] if eid in filled else bytes.fromhex(value)) for eid, value in _audio_channel_events()]
        if stretch is not None and self.ppq != 96:
            raise FlpError('stretched audio clips were measured only in projects with 96 PPQ')
        block = [(eid, pack_clip_stretch(value, stretch) if eid == 215 else value) for eid, value in block]
        at = self._channel_span(own[-1][0])[1]
        self.events[at:at] = block
        self.channels += 1
        self.set_playlist(items + added)
        return {'channel': index, 'name': name, 'items': added}

    def add_automation_clip_from(
        self,
        donor: "Project",
        donor_channel: int,
        *,
        name: str,
        control_id: int,
        points: list[dict],
        track: int,
        position: int,
        length: int,
        allow_master: bool = False,
    ) -> dict:
        """Create a new type-5 automation clip channel cloned from ``donor``, link it via event 227 to a
        proven mixer control, and place one playlist item (event 233).

        All preconditions are checked before mutating ``self``. Refuses non-type-5 donors, malformed donor
        blocks, unknown/wrapper/master(unless allowed) targets, controls already automated or linked in
        events 216/223/226/227, disabled tracks, and occupied track ranges.
        """
        if not isinstance(donor, Project):
            raise FlpError('donor must be a parsed Project')
        d_info = donor.channel_info()
        if type(donor_channel) is not int or donor_channel not in d_info:
            raise FlpError(f'donor channel {donor_channel!r} does not exist')
        if d_info[donor_channel].get('type') != AUTOMATION_CLIP_CHANNEL_TYPE:
            raise FlpError(f'donor channel {donor_channel} is not an automation clip (type {AUTOMATION_CLIP_CHANNEL_TYPE})')
        d_start, d_end = donor._channel_span(donor_channel)
        block = list(donor.events[d_start:d_end])
        ids = [eid for eid, _ in block]
        if ids[0] != 64 or ids.count(64) != 1 or ids.count(21) != 1 or ids[-2:] != [170, 51]:
            raise FlpError(f'donor channel {donor_channel}: unexpected automation clip block framing')
        block_map = dict(block)
        if block_map.get(21) != bytes([AUTOMATION_CLIP_CHANNEL_TYPE]):
            raise FlpError(f'donor channel {donor_channel}: event 21 is not type {AUTOMATION_CLIP_CHANNEL_TYPE}')
        if block_map.get(0) != b'\x01':
            raise FlpError(f'donor channel {donor_channel}: event 0 is not 01 (disabled or empty channel)')
        if block_map.get(201) != b'\x00\x00':
            raise FlpError(f'donor channel {donor_channel}: unexpected event 201 payload')
        if 196 in ids or 213 in ids or ids.count(203) > 1 or ids.count(AUTOMATION_CLIP_EVENT) != 1:
            raise FlpError(f'donor channel {donor_channel}: unexpected channel events in automation clip block')
        d_ev234 = donor._automation_clip_event(donor_channel)
        d_data234 = donor.events[d_ev234][1]

        own = self._channel_blocks()
        if not own:
            raise FlpError('this project has no channel block to append after')
        indexes = sorted(b[0] for b in own)
        if indexes != list(range(len(indexes))) or len(indexes) != self.channels:
            raise FlpError('channel indexes are not 0..N-1 or the header count disagrees with the blocks')
        if len(indexes) >= MAX_CHANNELS:
            raise FlpError(f'at most {MAX_CHANNELS} channels')
        new_index = len(indexes)
        info = self.channel_info()
        if not isinstance(name, str) or not name or '\x00' in name or len(name) > 64 or name != name.strip():
            raise FlpError('channel name must be non-empty text of at most 64 characters without NUL or '
                           'surrounding spaces')
        clash = [i for i, c in info.items() if c.get('name', '').casefold() == name.casefold()]
        if clash:
            raise FlpError(f'channel name {name!r} is already used by channel {clash[0]}')

        packed, _curve_beats = self._pack_automation_points(points)
        if type(track) is not int or not 0 <= track <= MAX_TRACK:
            raise FlpError(f'track must be an integer within 0..{MAX_TRACK}')
        if type(position) is not int or position < 0:
            raise FlpError('position must be a non-negative integer in ticks')
        if type(length) is not int or length <= 0 or position + length > 0xFFFFFFFF:
            raise FlpError('length must be a positive integer fitting in the 32-bit tick range')
        if not self.ppq or self.ppq <= 0:
            raise FlpError('project has no valid PPQ')

        self._require_playlist_profile()
        items = self.playlist()
        track_states = self.playlist_tracks()
        if track + 1 in track_states and not track_states[track + 1]['enabled']:
            raise FlpError(f'playlist track {track + 1} is disabled')
        clip_end = position + length
        for item in items:
            if item.track == track and item.position < clip_end and position < item.position + item.length:
                raise FlpError(
                    f'playlist track {track + 1} is already occupied across ticks [{position}, {clip_end})'
                )
        tpl = next((it.template for it in items if it.pattern is not None), None)
        if tpl is None:
            tpl = next((it.template for it in items if it.template[36:52] == b'\x00' * 16), None)
        if tpl is None:
            try:
                d_items = donor.playlist()
            except FlpError:
                d_items = []
            tpl = next((it.template for it in d_items if it.pattern is not None), None)
            if tpl is None:
                tpl = next((it.template for it in d_items if it.template[36:52] == b'\x00' * 16), None)
        if tpl is None:
            raise FlpError('no clean 88-byte playlist clip template found in project or donor')

        # Validate control_id: either a modern FL 24.2+/26 mixer control or a FL-saved channel knob (b5=0x00, rid 0/1/2/4).
        if type(control_id) is not int:
            raise FlpError(f'unsupported or unknown control_id {control_id!r}')
        hi_word = (control_id >> 16) & 0xFFFF
        b5 = (control_id >> 8) & 0xFF
        rid = control_id & 0xFF
        target_desc: dict
        if hi_word < 0x1000 and b5 == 0x00 and rid in (0, 1, 2, 3, 4):
            target_ch = hi_word
            if target_ch not in info:
                raise FlpError(f'control_id {control_id:#x} targets missing channel {target_ch}')
            if info[target_ch].get('type') == AUTOMATION_CLIP_CHANNEL_TYPE:
                raise FlpError(
                    f'control_id {control_id:#x} targets automation-clip channel {target_ch} (type 5)'
                )
            ch_kind = {
                0: 'channel_volume',
                1: 'channel_pan',
                2: 'channel_filter_cutoff',
                3: 'channel_filter_resonance',
                4: 'channel_pitch',
            }[rid]
            target_desc = {'kind': ch_kind, 'channel': target_ch}
        elif hi_word < 0x1000 and 0x80 <= b5 <= 0x8F:
            target_ch = hi_word
            param_index = ((b5 - 0x80) << 8) | rid
            if target_ch not in info:
                raise FlpError(f'control_id {control_id:#x} targets missing channel {target_ch}')
            if info[target_ch].get('type') != 2:
                raise FlpError(
                    f'control_id {control_id:#x} targets non-plugin channel {target_ch} '
                    f'(type {info[target_ch].get("type")})'
                )
            plugin = self.channel_plugin_name(target_ch) or ''
            if not plugin:
                raise FlpError(f'channel {target_ch} has no plug-in name event 201')
            if plugin.casefold() == MIXER_WRAPPER_NAME:
                plugin = self.channel_wrapped_plugin(target_ch) or ''
                if not plugin:
                    raise FlpError(f'channel {target_ch} is a Fruity Wrapper that does not name its plug-in')
            target_desc = {
                'kind': 'channel_plugin_param',
                'channel': target_ch,
                'plugin': plugin,
                'param_index': param_index,
            }
        elif 0x70000000 <= control_id <= 0x8FFFFFFF:
            ev_idx, layout, _, records = self._parse_mixer_225()
            if ev_idx is None or layout != 'fl24_2_plus':
                raise FlpError(f'mixer layout {layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
            slot_word = hi_word
            rel = slot_word - MIXER_SLOT_BASE
            insert, fx_slot = rel // 64, rel % 64
            blocks = self._mixer_blocks()
            has_current = self._is_last_block_current(blocks, records)
            max_ins = len(blocks) - 2 if has_current else len(blocks) - 1
            if not 0 <= insert <= min(max_ins, MIXER_INSERT_MAX - 1):
                raise FlpError(f'control_id {control_id:#x} targets missing mixer insert {insert}')
            if insert == 0 and not allow_master:
                raise FlpError('automating the master insert is refused unless allow_master is true')

            if fx_slot == 0 and b5 == MIXER_PARAM_KIND and rid == MIXER_VOLUME_ID:
                target_desc = {'kind': 'mixer_volume', 'insert': insert}
            elif fx_slot == 0 and b5 == MIXER_PARAM_KIND and rid == MIXER_PAN_ID:
                target_desc = {'kind': 'mixer_pan', 'insert': insert}
            elif b5 == MIXER_PARAM_KIND and rid == MIXER_FX_MIX_ID:
                start, end = self._mixer_insert_slot_span(insert)
                addr = mixer_slot_address(insert, 0)
                occupied = {
                    row['slot']: row
                    for row in self._parse_slot_span(list(self.events[start:end]), addr, records)
                }
                if fx_slot not in occupied:
                    raise FlpError(f'mixer insert {insert} slot {fx_slot} is empty (control_id {control_id:#x})')
                target_desc = {
                    'kind': 'mixer_slot_mix', 'insert': insert, 'slot': fx_slot,
                    'plugin': occupied[fx_slot]['plugin'],
                }
            elif AUTOMATION_FX_PARAM_KIND <= b5 <= 0x8F:
                start, end = self._mixer_insert_slot_span(insert)
                addr = mixer_slot_address(insert, 0)
                occupied = {
                    row['slot']: row
                    for row in self._parse_slot_span(list(self.events[start:end]), addr, records)
                }
                if fx_slot not in occupied:
                    raise FlpError(f'mixer insert {insert} slot {fx_slot} is empty (control_id {control_id:#x})')
                plugin = occupied[fx_slot]['plugin']
                if occupied[fx_slot]['is_wrapper']:
                    plugin = occupied[fx_slot]['wrapped_plugin']
                    if not plugin:
                        raise FlpError(
                            f'mixer insert {insert} slot {fx_slot} is a Fruity Wrapper that does not name its plug-in'
                        )
                target_desc = {
                    'kind': 'mixer_fx_param', 'insert': insert, 'slot': fx_slot,
                    'plugin': plugin, 'param_index': ((b5 - AUTOMATION_FX_PARAM_KIND) << 8) | rid,
                }
            else:
                raise FlpError(f'unsupported or unknown control_id {control_id:#x}')
        else:
            raise FlpError(f'unsupported or unknown control_id {control_id:#x}')

        # Refuse controls that are already automated or linked.
        links, unrec = self.automation_links()
        if unrec:
            raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
        for link in links:
            if link['control_id'] == control_id:
                raise FlpError(
                    f'control_id {control_id:#x} is already linked by automation clip channel {link["channel"]}'
                )
        for eid, val in self.events:
            if eid in (AUTOMATION_INITIAL_EVENT, AUTOMATION_EVENT):
                for _tick, cid, _v in self._automation_records(val, eid):
                    if cid == control_id:
                        raise FlpError(f'control_id {control_id:#x} already has automation in event {eid}')
            elif eid == REMOTE_LINK_EVENT:
                if len(val) != REMOTE_LINK_SIZE:
                    raise FlpError(f'event {REMOTE_LINK_EVENT} has unexpected length {len(val)}')
                cid = struct.unpack_from('<I', val, 8)[0]
                if cid == control_id:
                    raise FlpError(f'control_id {control_id:#x} is already linked by event {REMOTE_LINK_EVENT}')

        block = self._block_in_own_group(donor, block)
        # All preconditions passed: mutate channel block, event 227, and playlist event 233.
        new_234 = d_data234[:17] + struct.pack('<I', len(points)) + packed + d_data234[-AUTOMATION_CLIP_TAIL:]
        out_block: list[tuple[int, bytes]] = []
        named = False
        for eid, v in block:
            if eid == 64:
                v = struct.pack('<H', new_index)
            elif eid == 203:
                v, named = (name + '\x00').encode('utf-16-le'), True
            elif eid == AUTOMATION_CLIP_EVENT:
                v = new_234
            out_block.append((eid, v))
        if not named:
            at = next(k for k, (eid, _) in enumerate(out_block) if eid == 212) + 1
            out_block.insert(at, (203, (name + '\x00').encode('utf-16-le')))

        ch_end = max(self._channel_span(i)[1] for i in indexes)
        first_64 = next(k for k, (eid, _) in enumerate(self.events) if eid == 64)
        self.events[ch_end:ch_end] = out_block
        self.channels += 1
        link_payload = struct.pack(
            '<HHIIII',
            0, new_index, 0, control_id,
            AUTOMATION_LINK_DEFAULT_U12, AUTOMATION_LINK_DEFAULT_U16,
        )
        self.events.insert(first_64, (AUTOMATION_LINK_EVENT, link_payload))
        length_beats = float(length) / float(self.ppq)
        counter = max((it.counter or 0 for it in items), default=0) + 1
        new_item = PlaylistItem(
            position, length, track,
            pattern=None, channel=new_index,
            start_offset=0.0, end_offset=length_beats,
            counter=counter, template=tpl,
        )
        self.set_playlist(items + [new_item])
        return {
            'channel': new_index,
            'name': name,
            'control_id': control_id,
            'target': target_desc,
            'points': len(points),
            'length_beats': length_beats,
            'track': track,
            'position': position,
            'length': length,
        }

    def automation_links(self) -> tuple[list[dict], list[str]]:
        """Decode event 227 automation-clip links ``(links, unrecognized_reasons)``.

        Every valid record is 20 bytes ``<HHIIII`` ``(flags, channel, src_id, control_id, u12, u16)``.
        Type-5 automation-clip channels without a matching event 227 record are reported as unrecognized.
        """
        info = self.channel_info()
        links: list[dict] = []
        unrecognized: list[str] = []
        for eid, value in self.events:
            if eid != AUTOMATION_LINK_EVENT:
                continue
            if len(value) != AUTOMATION_LINK_SIZE:
                unrecognized.append(
                    f'event {AUTOMATION_LINK_EVENT} has unexpected length {len(value)} '
                    f'(expected {AUTOMATION_LINK_SIZE})'
                )
                continue
            flags, ch_idx, _src_id, control_id, _u12, _u16 = struct.unpack('<HHIIII', value)
            is_ch0_volume = (
                control_id == 0
                and flags == 0
                and _src_id == 0
                and _u12 == AUTOMATION_LINK_DEFAULT_U12
                and _u16 == AUTOMATION_LINK_DEFAULT_U16
                and 0 in info
                and info[0].get('type') != AUTOMATION_CLIP_CHANNEL_TYPE
            )
            if control_id == 0 and not is_ch0_volume:
                unrecognized.append(f'event {AUTOMATION_LINK_EVENT} for channel {ch_idx} has zero control_id')
                continue
            links.append({
                'source': '227',
                'flags': flags,
                'channel': ch_idx,
                'channel_name': info.get(ch_idx, {}).get('name', ''),
                'control_id': control_id,
            })
        linked_channels = {row['channel'] for row in links}
        for ch_idx, meta in sorted(info.items()):
            if meta.get('type') == 5 and ch_idx not in linked_channels:
                unrecognized.append(
                    f"automation clip channel {ch_idx} ({meta.get('name', '')!r}) has no event "
                    f'{AUTOMATION_LINK_EVENT} link'
                )
        return links, unrecognized

    def mixer_automation_targets(
        self,
        insert: int,
        *,
        include_fx_slots: bool = False,
        fx_slot: int | None = None,
        fx_rid: int | None = None,
        include_volume: bool = False,
        include_eq: bool = False,
        eq_rids: set[int] | None = None,
        include_stereo_separation: bool = False,
        include_pan: bool = False,
        send_to: int | None = None,
    ) -> tuple[list[dict], list[str]]:
        """Find automation references in events 216, 223 and 227 targeting selected controls on ``insert``.

        Returns ``(matches, unrecognized_reasons)``.
        """
        if type(insert) is not int or not 0 <= insert <= MIXER_INSERT_MAX:
            raise FlpError(f'insert must be an integer within 0..{MIXER_INSERT_MAX}')
        base = mixer_slot_address(insert, 0)
        all_eq_rids = set(MIXER_EQ_GAIN_IDS + MIXER_EQ_FREQ_IDS + MIXER_EQ_WIDTH_IDS)
        candidates: list[dict] = []
        for eid, value in self.events:
            if eid not in (AUTOMATION_INITIAL_EVENT, AUTOMATION_EVENT):
                continue
            src = str(eid)
            for _tick, cid, _val in self._automation_records(value, eid):
                candidates.append({'source': src, 'control_id': cid})
        links, unrecognized = self.automation_links()
        candidates.extend(links)
        matches: list[dict] = []
        seen: set[tuple[str, int, int | None]] = set()
        for entry in candidates:
            cid = entry['control_id']
            slot_word = (cid >> 16) & 0xFFFF
            b5 = (cid >> 8) & 0xFF
            rid = cid & 0xFF
            hit = False
            if include_fx_slots and base <= slot_word < base + MIXER_FX_SLOT_COUNT_MAX:
                if not (slot_word == base and ((b5 == MIXER_PARAM_KIND and rid >= 0xC0) or b5 == MIXER_SEND_KIND)):
                    hit = True
            if fx_slot is not None and slot_word == base + fx_slot:
                if fx_rid is not None:
                    if b5 == MIXER_PARAM_KIND and rid == fx_rid:
                        hit = True
                elif not (fx_slot == 0 and ((b5 == MIXER_PARAM_KIND and rid >= 0xC0) or b5 == MIXER_SEND_KIND)):
                    hit = True
            if include_volume and slot_word == base and b5 == MIXER_PARAM_KIND and rid == MIXER_VOLUME_ID:
                hit = True
            if include_eq and slot_word == base and b5 == MIXER_PARAM_KIND and rid in all_eq_rids:
                hit = True
            if eq_rids and slot_word == base and b5 == MIXER_PARAM_KIND and rid in eq_rids:
                hit = True
            if include_stereo_separation and slot_word == base and b5 == MIXER_PARAM_KIND and rid == MIXER_STEREO_SEP_ID:
                hit = True
            if include_pan and slot_word == base and b5 == MIXER_PARAM_KIND and rid == MIXER_PAN_ID:
                hit = True
            if send_to is not None and slot_word == base and b5 == MIXER_SEND_KIND and rid == send_to:
                hit = True
            if not hit:
                continue
            dedup_key = (entry['source'], cid, entry.get('channel'))
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            row: dict = {'source': entry['source'], 'control_id': cid}
            if 'channel' in entry:
                row['channel'] = entry['channel']
                row['channel_name'] = entry['channel_name']
            matches.append(row)
        return matches, unrecognized

    def mixer_slot_automation_controls(self, insert: int) -> list[int]:
        """Unique control IDs in events 216/223/227 that target FX slots 0..9 of ``insert``.

        Excludes insert-level controls sharing slot 0's address (``b5=0x1F, rid>=0xC0`` and sends ``b5=0x20``).
        """
        matches, _ = self.mixer_automation_targets(insert, include_fx_slots=True)
        out: list[int] = []
        for row in matches:
            if row['control_id'] not in out:
                out.append(row['control_id'])
        return out

    def mixer_info(self, *, include_empty: bool = False) -> dict:
        """Read-only summary of mixer inserts, FX slots, raw parameters and sends (no wrapper paths or state bytes)."""
        blocks = self._mixer_blocks()
        ev_idx, layout, slot_base, records = self._parse_mixer_225()
        slot_base_hex = f'0x{slot_base:04x}' if slot_base is not None else None
        if ev_idx is None:
            return {
                'insert_count': len(blocks),
                'layout': 'unknown',
                'slot_base_hex': None,
                'supported': False,
                'reason': f'missing mixer event {MIXER_EVENT}; refusing to report uncertain mixer data',
                'skipped_default_inserts': 0,
                'inserts': [],
            }
        if layout != 'fl24_2_plus':
            reason = (
                'legacy FL mixer layout (0x2000/0x3000) is not decoded; refusing to report uncertain numbers'
                if layout == 'legacy_0x2000'
                else 'unrecognized mixer event 225 slot layout; refusing to report uncertain numbers'
            )
            return {
                'insert_count': len(blocks),
                'layout': layout,
                'slot_base_hex': slot_base_hex,
                'supported': False,
                'reason': reason,
                'skipped_default_inserts': 0,
                'inserts': [],
            }
        last_is_current = self._is_last_block_current(blocks, records)
        inserts: list[dict] = []
        skipped = 0
        for idx in range(len(blocks)):
            insert_num = MIXER_CURRENT_INSERT if (last_is_current and idx == len(blocks) - 1) else idx
            insert_addr = mixer_slot_address(insert_num, 0)
            raw_name = self.mixer_insert_name(idx) or ''
            name = 'Master' if (idx == 0 and not raw_name) else ('Current' if (insert_num == MIXER_CURRENT_INSERT and not raw_name) else raw_name)
            start, end = self._mixer_insert_slot_span(idx)
            slots = self._parse_slot_span(self.events[start:end], insert_addr, records)
            vol_raw = self._single_u32(records, (MIXER_PARAM_KIND, MIXER_VOLUME_ID, insert_addr))
            pan_u32 = self._single_u32(records, (MIXER_PARAM_KIND, MIXER_PAN_ID, insert_addr))
            sep_u32 = self._single_u32(records, (MIXER_PARAM_KIND, MIXER_STEREO_SEP_ID, insert_addr))
            pan_raw = None if pan_u32 is None else _i32(pan_u32)
            sep_raw = None if sep_u32 is None else _i32(sep_u32)
            raw_236 = self.events[blocks[idx]][1]
            if len(raw_236) >= 8:
                flags_u32 = struct.unpack_from('<I', raw_236, 4)[0]
                polarity: bool | None = bool(flags_u32 & MIXER_FLAG_POLARITY)
                swap_channels: bool | None = bool(flags_u32 & MIXER_FLAG_SWAP_CHANNELS)
                slots_enabled: bool | None = bool(flags_u32 & MIXER_FLAG_SLOTS_ENABLED)
            else:
                polarity = swap_channels = slots_enabled = None
            eq: dict[str, dict[str, int | None]] = {}
            for band, gid, fid, wid in zip(('low', 'mid', 'high'), MIXER_EQ_GAIN_IDS, MIXER_EQ_FREQ_IDS, MIXER_EQ_WIDTH_IDS):
                g_u32 = self._single_u32(records, (MIXER_PARAM_KIND, gid, insert_addr))
                f_u32 = self._single_u32(records, (MIXER_PARAM_KIND, fid, insert_addr))
                w_u32 = self._single_u32(records, (MIXER_PARAM_KIND, wid, insert_addr))
                eq[band] = {
                    'gain_raw': None if g_u32 is None else _i32(g_u32),
                    'freq_raw': f_u32,
                    'width_raw': w_u32,
                }
            mask = self.events[end][1] if end < len(self.events) and self.events[end][0] == MIXER_SEND_MASK_EVENT else b''
            sends: list[dict] = []
            for dst, flag in enumerate(mask):
                if not flag:
                    continue
                lvl = self._single_u32(records, (MIXER_SEND_KIND, dst, insert_addr))
                level_raw = MIXER_DEFAULT_VOLUME_RAW if lvl is None else lvl
                sends.append({'to_insert': dst, 'level_raw': level_raw, 'sidechain_only': level_raw == 0})
            eq_is_default = (
                all(eq[b]['gain_raw'] in (None, 0) for b in ('low', 'mid', 'high'))
                and all(eq[b]['freq_raw'] in (None, d) for b, d in zip(('low', 'mid', 'high'), MIXER_EQ_DEFAULT_FREQS))
                and all(eq[b]['width_raw'] in (None, MIXER_EQ_DEFAULT_WIDTH) for b in ('low', 'mid', 'high'))
            )
            sends_are_default = (not sends) or (
                len(sends) == 1 and sends[0]['to_insert'] == 0 and sends[0]['level_raw'] == MIXER_DEFAULT_VOLUME_RAW
            )
            is_default = (
                idx != 0
                and not raw_name
                and not slots
                and vol_raw in (None, MIXER_DEFAULT_VOLUME_RAW)
                and pan_raw in (None, 0)
                and sep_raw in (None, 0)
                and polarity in (None, False)
                and swap_channels in (None, False)
                and slots_enabled in (None, True)
                and eq_is_default
                and sends_are_default
            )
            if is_default and not include_empty:
                skipped += 1
                continue
            inserts.append({
                'insert': insert_num,
                'name': name,
                'volume_raw': vol_raw,
                'volume_normalized': None if vol_raw is None else round(vol_raw / 16000, 6),
                'pan_raw': pan_raw,
                'stereo_separation_raw': sep_raw,
                'polarity': polarity,
                'swap_channels': swap_channels,
                'slots_enabled': slots_enabled,
                'eq': eq,
                'sends': sends,
                'slots': slots,
            })
        return {
            'insert_count': len(blocks),
            'layout': layout,
            'slot_base_hex': slot_base_hex,
            'supported': True,
            'skipped_default_inserts': skipped,
            'inserts': inserts,
        }

    def clone_mixer_fx_chain(self, donor: "Project", donor_insert: int, target_insert: int, *,
                             allow_master: bool = False, replace_chain: bool = False,
                             copy_eq: bool = False, copy_stereo_separation: bool = False,
                             allow_wrappers: bool = False) -> dict:
        """Copy one insert's FL-native FX slot chain (and its slot enabled/mix records) from ``donor``.

        Does not copy event 235, sends (b5=0x20), automation (216/223/227), insert names (204) or headers (236).
        Refuses cross-major-version donors, legacy layouts, Master without ``allow_master``, occupied targets
        without ``replace_chain``, any ``Fruity Wrapper`` slot unless ``allow_wrappers=True`` (same machine
        event 200 and locally installed binary required; no paths returned), empty donor chains, and targets
        with FX-slot automation. Raises ``FlpError`` before mutating on any failure.
        """
        if not isinstance(donor, Project):
            raise FlpError('donor must be a parsed Project')
        donor_major, target_major = donor._major_version(), self._major_version()
        if donor_major is None or target_major is None or donor_major != target_major:
            raise FlpError(f'donor FL major version {donor.version!r} does not match target {self.version!r}')
        d_ev_idx, d_layout, _, d_records = donor._parse_mixer_225()
        t_ev_idx, t_layout, _, t_records = self._parse_mixer_225()
        if d_ev_idx is None or d_layout != 'fl24_2_plus':
            raise FlpError(f'donor mixer layout {d_layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
        if t_ev_idx is None or t_layout != 'fl24_2_plus':
            raise FlpError(f'target mixer layout {t_layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
        d_blocks, t_blocks = donor._mixer_blocks(), self._mixer_blocks()
        d_has_current = donor._is_last_block_current(d_blocks, d_records)
        t_has_current = self._is_last_block_current(t_blocks, t_records)
        d_max = len(d_blocks) - 2 if d_has_current else len(d_blocks) - 1
        t_max = len(t_blocks) - 2 if t_has_current else len(t_blocks) - 1
        if type(donor_insert) is not int or not 0 <= donor_insert <= min(d_max, MIXER_INSERT_MAX - 1):
            raise FlpError(f'donor_insert {donor_insert} is out of range 0..{min(d_max, MIXER_INSERT_MAX - 1)}')
        if type(target_insert) is not int or not 0 <= target_insert <= min(t_max, MIXER_INSERT_MAX - 1):
            raise FlpError(f'target_insert {target_insert} is out of range 0..{min(t_max, MIXER_INSERT_MAX - 1)}')
        if target_insert == 0 and not allow_master:
            raise FlpError('the master insert is refused unless allow_master is true')
        d_start, d_end = donor._mixer_insert_slot_span(donor_insert)
        t_start, t_end = self._mixer_insert_slot_span(target_insert)
        d_span = list(donor.events[d_start:d_end])
        t_span = list(self.events[t_start:t_end])
        d_addr = mixer_slot_address(donor_insert, 0)
        t_addr = mixer_slot_address(target_insert, 0)
        d_groups = donor._group_slot_events(d_span)
        t_groups = self._group_slot_events(t_span)
        if set(d_groups) != set(t_groups):
            raise FlpError(f'donor insert {donor_insert} has {len(d_groups)} FX slots, target insert {target_insert} '
                           f'has {len(t_groups)}; a chain is copied only between equal slot counts')
        d_slots = donor._parse_slot_span(d_span, d_addr, d_records, strict_events=True)
        if not d_slots:
            raise FlpError(f'donor insert {donor_insert} has no FX plug-ins to copy')
        has_wrapper = any(slot_meta['is_wrapper'] for slot_meta in d_slots)
        wrapped_plugins: list[dict] = []
        if has_wrapper:
            if not allow_wrappers:
                first_wrap = next(s for s in d_slots if s['is_wrapper'])
                raise FlpError(f'donor insert {donor_insert} slot {first_wrap["slot"]}: Fruity Wrapper is refused')
            d_sig, t_sig = donor._machine_signature(), self._machine_signature()
            if d_sig is None or t_sig is None or d_sig != t_sig:
                raise FlpError('allow_wrappers requires donor and target projects from the same machine '
                               '(event 200 mismatch or missing)')
        for slot_meta in d_slots:
            sub_ids = [eid for eid, _ in d_groups[slot_meta['slot']]]
            for req_id in (MIXER_FX_PLUGIN_EVENT, 212, MIXER_FX_STATE_EVENT):
                if sub_ids.count(req_id) != 1:
                    raise FlpError(f'donor insert {donor_insert} slot {slot_meta["slot"]}: '
                                   f'expected one event {req_id}, found {sub_ids.count(req_id)}')
            if slot_meta['is_wrapper']:
                w_meta = _validate_wrapper_slot(
                    d_groups[slot_meta['slot']],
                    f'donor insert {donor_insert} slot {slot_meta["slot"]}',
                )
                wrapped_plugins.append({'slot': slot_meta['slot'], **w_meta})
        t_slots = self._parse_slot_span(t_span, t_addr, t_records, strict_events=True)
        if t_slots and not replace_chain:
            raise FlpError(f'target insert {target_insert} already has {len(t_slots)} FX plug-in(s); '
                           'pass replace_chain=true to replace them')
        target_auto, target_unrec = self.mixer_automation_targets(
            target_insert,
            include_fx_slots=True,
            include_eq=bool(copy_eq),
            include_stereo_separation=bool(copy_stereo_separation),
        )
        if target_unrec:
            raise FlpError('target project has automation clip(s) with unrecognized target: '
                           + '; '.join(target_unrec))
        if target_auto:
            raise FlpError(f'target insert {target_insert} has automation on copied control(s) '
                           f'{[hex(m["control_id"]) for m in target_auto]}; refusing to overwrite')
        donor_auto, donor_unrec = donor.mixer_automation_targets(
            donor_insert,
            include_fx_slots=True,
            include_eq=bool(copy_eq),
            include_stereo_separation=bool(copy_stereo_separation),
        )
        # Snapshot every 225 record to copy before mutating (safe when donor is self).
        keys_to_copy: list[tuple[int, int, int]] = [
            (MIXER_PARAM_KIND, rid, fx)
            for fx in sorted(d_groups)
            for rid in (MIXER_FX_ENABLED_ID, MIXER_FX_MIX_ID)
        ]
        if copy_eq:
            keys_to_copy += [
                (MIXER_PARAM_KIND, rid, 0)
                for rid in MIXER_EQ_GAIN_IDS + MIXER_EQ_FREQ_IDS + MIXER_EQ_WIDTH_IDS
            ]
        if copy_stereo_separation:
            keys_to_copy.append((MIXER_PARAM_KIND, MIXER_STEREO_SEP_ID, 0))
        patches: list[tuple[int, int]] = []
        for b5, rid, sub_slot in keys_to_copy:
            d_found = d_records.get((b5, rid, d_addr + sub_slot), [])
            t_found = t_records.get((b5, rid, t_addr + sub_slot), [])
            if len(d_found) != 1:
                raise FlpError(f'donor insert {donor_insert}: expected one event 225 record '
                               f'(b5={b5:#x}, rid={rid:#x}, sub={sub_slot}), found {len(d_found)}')
            if len(t_found) != 1:
                raise FlpError(f'target insert {target_insert}: expected one event 225 record '
                               f'(b5={b5:#x}, rid={rid:#x}, sub={sub_slot}), found {len(t_found)}')
            patches.append((t_found[0][0], d_found[0][1]))
        # All preconditions passed: mutate slot span and target 225 records only.
        self.events[t_start:t_end] = self._rebuild_slot_span({
            fx: self._place_fx(group, target_insert, fx) for fx, group in d_groups.items()})
        new_ev_idx = next(k for k, (eid, _) in enumerate(self.events) if eid == MIXER_EVENT)
        buf = bytearray(self.events[new_ev_idx][1])
        for offset, value in patches:
            struct.pack_into('<I', buf, offset + 8, value)
        self.events[new_ev_idx] = (MIXER_EVENT, bytes(buf))
        excluded = [
            {
                'source': m['source'],
                'control_id': hex(m['control_id']),
                **({'channel': m['channel'], 'channel_name': m['channel_name']} if 'channel' in m else {}),
            }
            for m in donor_auto
        ]
        result = {
            'donor_insert': donor_insert,
            'target_insert': target_insert,
            'plugins': d_slots,
            'replaced_plugins': [s['plugin'] for s in t_slots],
            'copy_eq': bool(copy_eq),
            'copy_stereo_separation': bool(copy_stereo_separation),
            'allow_wrappers': bool(allow_wrappers),
            'automation_excluded': True,
            'sends_excluded': True,
            'donor_automation_excluded': excluded,
        }
        if wrapped_plugins:
            result['wrapped_plugins'] = wrapped_plugins
        if donor_unrec:
            result['donor_unrecognized_automation'] = donor_unrec
        return result

    def set_mixer_slot_mix_raw(self, insert: int, slot: int, raw: int, *, allow_master: bool = False) -> dict:
        """Set FX slot mix (event 225, b5=0x1F, rid=1) for an occupied slot. Does not touch slot enabled."""
        ev_idx, layout, _, records = self._parse_mixer_225()
        if ev_idx is None or layout != 'fl24_2_plus':
            raise FlpError(f'mixer layout {layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
        blocks = self._mixer_blocks()
        has_current = self._is_last_block_current(blocks, records)
        max_ins = len(blocks) - 2 if has_current else len(blocks) - 1
        if type(insert) is not int or not 0 <= insert <= min(max_ins, MIXER_INSERT_MAX - 1):
            raise FlpError(f'insert {insert} is out of range 0..{min(max_ins, MIXER_INSERT_MAX - 1)}')
        if insert == 0 and not allow_master:
            raise FlpError('the master insert is refused unless allow_master is true')
        if type(slot) is not int or not 0 <= slot < MIXER_FX_SLOT_COUNT_MAX:
            raise FlpError(f'slot must be an integer within 0..{MIXER_FX_SLOT_COUNT_MAX - 1}')
        if type(raw) is not int or not 0 <= raw <= MIXER_SLOT_MIX_MAX_RAW:
            raise FlpError(f'mix_raw must be an integer within 0..{MIXER_SLOT_MIX_MAX_RAW}')
        start, end = self._mixer_insert_slot_span(insert)
        addr = mixer_slot_address(insert, 0)
        occupied = {row['slot']: row for row in self._parse_slot_span(self.events[start:end], addr, records)}
        if slot not in occupied:
            raise FlpError(f'insert {insert} slot {slot} is empty')
        auto_hits, unrec = self.mixer_automation_targets(insert, fx_slot=slot, fx_rid=MIXER_FX_MIX_ID)
        if unrec:
            raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
        if auto_hits:
            raise FlpError(f'insert {insert} slot {slot} mix has automation '
                           f'{[hex(m["control_id"]) for m in auto_hits]}; refusing to overwrite')
        found = records.get((MIXER_PARAM_KIND, MIXER_FX_MIX_ID, addr + slot), [])
        if len(found) != 1:
            raise FlpError(f'insert {insert} slot {slot}: expected one mix record, found {len(found)}')
        offset, before = found[0]
        buf = bytearray(self.events[ev_idx][1])
        struct.pack_into('<I', buf, offset + 8, raw)
        self.events[ev_idx] = (MIXER_EVENT, bytes(buf))
        return {
            'insert': insert,
            'slot': slot,
            'plugin': occupied[slot]['plugin'],
            'mix_raw_before': before,
            'mix_raw_after': raw,
        }

    def set_mixer_params_raw(
        self,
        insert: int,
        *,
        volume_raw: int | None = None,
        pan_raw: int | None = None,
        stereo_separation_raw: int | None = None,
        polarity: bool | None = None,
        swap_channels: bool | None = None,
        slots_enabled: bool | None = None,
        eq: dict | None = None,
        expected_before: dict | None = None,
        allow_master: bool = False,
    ) -> dict:
        """Set raw ``volume_raw`` (0xC0), signed ``pan_raw`` (0xC1), signed ``stereo_separation_raw`` (0xC2),
        3-band ``eq`` (``gain_raw`` -1800..1800, ``freq_raw`` 0..65536, ``width_raw`` 0..65536) in event 225,
        and/or ``polarity``/``swap_channels``/``slots_enabled`` (bits 0/1/2 of event 236's second u32).

        Scales proven live on 27–28.12.2026: volume * 16000 (up to 16000 = +5.6 dB), pan * 6400,
        stereo separation * 64, EQ gain dB * 100 (+-18 dB = +-1800), EQ freq normalized * 65536,
        EQ width normalized * 65536. All other bits of event 236 are preserved verbatim.
        """
        ev_idx, layout, _, records = self._parse_mixer_225()
        if ev_idx is None or layout != 'fl24_2_plus':
            raise FlpError(f'mixer layout {layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
        blocks = self._mixer_blocks()
        has_current = self._is_last_block_current(blocks, records)
        max_ins = len(blocks) - 2 if has_current else len(blocks) - 1
        if type(insert) is not int or not 0 <= insert <= min(max_ins, MIXER_INSERT_MAX - 1):
            raise FlpError(f'insert {insert} is out of range 0..{min(max_ins, MIXER_INSERT_MAX - 1)}')
        if insert == 0 and not allow_master:
            raise FlpError('the master insert is refused unless allow_master is true')
        # Flat scalar specs: name -> (rid, value, signed)
        scalar_wanted: dict[str, tuple[int, int, bool]] = {}
        if volume_raw is not None:
            if type(volume_raw) is not int or not 0 <= volume_raw <= MIXER_PARAM_VOLUME_MAX_RAW:
                raise FlpError(f'volume_raw must be an integer within 0..{MIXER_PARAM_VOLUME_MAX_RAW}')
            scalar_wanted['volume_raw'] = (MIXER_VOLUME_ID, volume_raw, False)
        if pan_raw is not None:
            if type(pan_raw) is not int or not MIXER_PAN_MIN_RAW <= pan_raw <= MIXER_PAN_MAX_RAW:
                raise FlpError(f'pan_raw must be an integer within {MIXER_PAN_MIN_RAW}..{MIXER_PAN_MAX_RAW}')
            scalar_wanted['pan_raw'] = (MIXER_PAN_ID, pan_raw, True)
        if stereo_separation_raw is not None:
            if type(stereo_separation_raw) is not int or not MIXER_STEREO_SEP_MIN_RAW <= stereo_separation_raw <= MIXER_STEREO_SEP_MAX_RAW:
                raise FlpError(f'stereo_separation_raw must be an integer within '
                               f'{MIXER_STEREO_SEP_MIN_RAW}..{MIXER_STEREO_SEP_MAX_RAW}')
            scalar_wanted['stereo_separation_raw'] = (MIXER_STEREO_SEP_ID, stereo_separation_raw, True)
        switch_inputs = (
            ('polarity', MIXER_FLAG_POLARITY, polarity),
            ('swap_channels', MIXER_FLAG_SWAP_CHANNELS, swap_channels),
            ('slots_enabled', MIXER_FLAG_SLOTS_ENABLED, slots_enabled),
        )
        switch_wanted: dict[str, tuple[int, bool]] = {}
        for name, bit, val in switch_inputs:
            if val is None:
                continue
            if type(val) is not bool:
                raise FlpError(f'{name} must be a boolean')
            switch_wanted[name] = (bit, val)
        block_idx = blocks[insert]
        raw_236 = self.events[block_idx][1]
        if switch_wanted and len(raw_236) < 8:
            raise FlpError(f'insert {insert}: event 236 is {len(raw_236)} bytes (< 8); cannot edit mixer switches')
        eq_wanted: dict[str, dict[str, tuple[int, int, bool]]] = {}
        eq_rids: set[int] = set()
        if eq is not None:
            if not isinstance(eq, dict) or not eq:
                raise FlpError('eq must be a non-empty dict of band -> {gain_raw?, freq_raw?, width_raw?}')
            unknown_bands = sorted(set(eq) - set(MIXER_EQ_BANDS))
            if unknown_bands:
                raise FlpError(f'eq has unknown band(s) {unknown_bands}; allowed {list(MIXER_EQ_BANDS)}')
            band_ids = {
                band: (gid, fid, wid)
                for band, gid, fid, wid in zip(MIXER_EQ_BANDS, MIXER_EQ_GAIN_IDS, MIXER_EQ_FREQ_IDS, MIXER_EQ_WIDTH_IDS)
            }
            for band, spec in eq.items():
                if not isinstance(spec, dict) or not spec:
                    raise FlpError(f'eq.{band} must be a non-empty dict with gain_raw, freq_raw and/or width_raw')
                unknown_keys = sorted(set(spec) - {'gain_raw', 'freq_raw', 'width_raw'})
                if unknown_keys:
                    raise FlpError(f'eq.{band} has unsupported field(s) {unknown_keys}')
                gid, fid, wid = band_ids[band]
                band_entry: dict[str, tuple[int, int, bool]] = {}
                if 'gain_raw' in spec:
                    val = spec['gain_raw']
                    if type(val) is not int or not MIXER_EQ_GAIN_MIN_RAW <= val <= MIXER_EQ_GAIN_MAX_RAW:
                        raise FlpError(
                            f'eq.{band}.gain_raw must be an integer within '
                            f'{MIXER_EQ_GAIN_MIN_RAW}..{MIXER_EQ_GAIN_MAX_RAW}'
                        )
                    band_entry['gain_raw'] = (gid, val, True)
                    eq_rids.add(gid)
                if 'freq_raw' in spec:
                    val = spec['freq_raw']
                    if type(val) is not int or not MIXER_EQ_FREQ_MIN_RAW <= val <= MIXER_EQ_FREQ_MAX_RAW:
                        raise FlpError(
                            f'eq.{band}.freq_raw must be an integer within '
                            f'{MIXER_EQ_FREQ_MIN_RAW}..{MIXER_EQ_FREQ_MAX_RAW}'
                        )
                    band_entry['freq_raw'] = (fid, val, False)
                    eq_rids.add(fid)
                if 'width_raw' in spec:
                    val = spec['width_raw']
                    if type(val) is not int or not MIXER_EQ_WIDTH_MIN_RAW <= val <= MIXER_EQ_WIDTH_MAX_RAW:
                        raise FlpError(
                            f'eq.{band}.width_raw must be an integer within '
                            f'{MIXER_EQ_WIDTH_MIN_RAW}..{MIXER_EQ_WIDTH_MAX_RAW}'
                        )
                    band_entry['width_raw'] = (wid, val, False)
                    eq_rids.add(wid)
                eq_wanted[band] = band_entry
        wanted_top_keys = set(scalar_wanted) | set(switch_wanted) | ({'eq'} if eq_wanted else set())
        if not wanted_top_keys:
            raise FlpError(
                'at least one of volume_raw, pan_raw, stereo_separation_raw, polarity, swap_channels, slots_enabled or eq is required'
            )
        if scalar_wanted or eq_rids:
            auto_hits, unrec = self.mixer_automation_targets(
                insert,
                include_volume=('volume_raw' in scalar_wanted),
                include_pan=('pan_raw' in scalar_wanted),
                include_stereo_separation=('stereo_separation_raw' in scalar_wanted),
                eq_rids=eq_rids if eq_rids else None,
            )
            if unrec:
                raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
            if auto_hits:
                raise FlpError(f'insert {insert} parameter(s) have automation '
                               f'{[hex(m["control_id"]) for m in auto_hits]}; refusing to overwrite')
        addr = mixer_slot_address(insert, 0)
        before: dict = {}
        after: dict = {}
        patches: list[tuple[int, int, bool]] = []
        for name, (rid, new_val, signed) in scalar_wanted.items():
            found = records.get((MIXER_PARAM_KIND, rid, addr), [])
            if len(found) != 1:
                raise FlpError(f'insert {insert}: expected one {name} record (rid={rid:#x}), found {len(found)}')
            offset, cur_u32 = found[0]
            before[name] = _i32(cur_u32) if signed else cur_u32
            after[name] = new_val
            patches.append((offset, new_val, signed))
        if switch_wanted:
            cur_flags = struct.unpack_from('<I', raw_236, 4)[0]
            for name, (bit, new_val) in switch_wanted.items():
                before[name] = bool(cur_flags & bit)
                after[name] = new_val
        if eq_wanted:
            before_eq: dict[str, dict[str, int]] = {}
            after_eq: dict[str, dict[str, int]] = {}
            for band, band_entry in eq_wanted.items():
                before_eq[band] = {}
                after_eq[band] = {}
                for field, (rid, new_val, signed) in band_entry.items():
                    found = records.get((MIXER_PARAM_KIND, rid, addr), [])
                    if len(found) != 1:
                        raise FlpError(
                            f'insert {insert}: expected one eq.{band}.{field} record (rid={rid:#x}), found {len(found)}'
                        )
                    offset, cur_u32 = found[0]
                    before_eq[band][field] = _i32(cur_u32) if signed else cur_u32
                    after_eq[band][field] = new_val
                    patches.append((offset, new_val, signed))
            before['eq'] = before_eq
            after['eq'] = after_eq
        if expected_before is not None:
            if not isinstance(expected_before, dict) or set(expected_before) != wanted_top_keys:
                raise FlpError(f'expected_before must contain exactly {sorted(wanted_top_keys)}')
            for name in scalar_wanted:
                exp_val = expected_before[name]
                cur_val = before[name]
                if type(exp_val) is not int or exp_val != cur_val:
                    raise FlpError(f'stale expectation for insert {insert} {name}: expected {exp_val!r}, actual {cur_val}')
            for name in switch_wanted:
                exp_val = expected_before[name]
                cur_val = before[name]
                if type(exp_val) is not bool or exp_val != cur_val:
                    raise FlpError(f'stale expectation for insert {insert} {name}: expected {exp_val!r}, actual {cur_val}')
            if eq_wanted:
                exp_eq = expected_before['eq']
                if not isinstance(exp_eq, dict) or set(exp_eq) != set(eq_wanted):
                    raise FlpError(f'expected_before.eq must contain exactly {sorted(eq_wanted)}')
                for band, band_entry in eq_wanted.items():
                    exp_band = exp_eq[band]
                    if not isinstance(exp_band, dict) or set(exp_band) != set(band_entry):
                        raise FlpError(f'expected_before.eq.{band} must contain exactly {sorted(band_entry)}')
                    for field in band_entry:
                        exp_val = exp_band[field]
                        cur_val = before['eq'][band][field]
                        if type(exp_val) is not int or exp_val != cur_val:
                            raise FlpError(
                                f'stale expectation for insert {insert} eq.{band}.{field}: '
                                f'expected {exp_val!r}, actual {cur_val}'
                            )
        if patches:
            buf = bytearray(self.events[ev_idx][1])
            for offset, new_val, signed in patches:
                struct.pack_into('<i' if signed else '<I', buf, offset + 8, new_val)
            self.events[ev_idx] = (MIXER_EVENT, bytes(buf))
        if switch_wanted:
            buf236 = bytearray(raw_236)
            flags_u32 = struct.unpack_from('<I', buf236, 4)[0]
            for name, (bit, new_val) in switch_wanted.items():
                if new_val:
                    flags_u32 |= bit
                else:
                    flags_u32 &= ~bit
            struct.pack_into('<I', buf236, 4, flags_u32)
            self.events[block_idx] = (self.events[block_idx][0], bytes(buf236))
        return {'insert': insert, 'before': before, 'after': after, 'calibrated': True}

    def set_mixer_send_raw(
        self,
        insert: int,
        to_insert: int,
        *,
        enabled: bool,
        level_raw: int | None = None,
        expected_before: dict | None = None,
    ) -> dict:
        """Enable, update or disable a mixer send ``insert -> to_insert`` (event 235 + event 225 ``b5=0x20``).

        Matches FL 26.1.7's encoding: default send level ``12800`` omits the ``b5=0x20`` record (mask bit only);
        non-default levels write one 12-byte ``(0, to_insert, 0x20, addr, level_raw)`` record directly after
        the insert's ``b5=0x1F`` records (and any lower-index ``b5=0x20`` records). Refuses Master as source,
        self-sends, direct/indirect routing cycles, automated sends, and unrecognized automation clips.
        """
        ev_idx, layout, _, records = self._parse_mixer_225()
        if ev_idx is None or layout != 'fl24_2_plus':
            raise FlpError(f'mixer layout {layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
        blocks = self._mixer_blocks()
        has_current = self._is_last_block_current(blocks, records)
        max_ins = len(blocks) - 2 if has_current else len(blocks) - 1
        upper = min(max_ins, MIXER_INSERT_MAX - 1)
        if type(insert) is not int or not 0 <= insert <= upper:
            raise FlpError(f'insert {insert} is out of range 0..{upper}')
        if type(to_insert) is not int or not 0 <= to_insert <= upper:
            raise FlpError(f'to_insert {to_insert} is out of range 0..{upper}')
        if insert == 0:
            raise FlpError('the master insert cannot send to another insert')
        if insert == to_insert:
            raise FlpError(f'insert {insert} cannot send to itself')
        if not isinstance(enabled, bool):
            raise FlpError('enabled must be boolean')
        if enabled:
            target_level = MIXER_DEFAULT_VOLUME_RAW if level_raw is None else level_raw
            if type(target_level) is not int or not 0 <= target_level <= MIXER_SEND_MAX_RAW:
                raise FlpError(f'level_raw must be an integer within 0..{MIXER_SEND_MAX_RAW}')
        else:
            if level_raw is not None:
                raise FlpError('level_raw must be omitted when enabled is false')
            target_level = None
        if enabled:
            # Check for direct or indirect routing cycles: can `to_insert` reach `insert`?
            adjacency: dict[int, list[int]] = {}
            for src_idx in range(upper + 1):
                _, src_end = self._mixer_insert_slot_span(src_idx)
                if src_end < len(self.events) and self.events[src_end][0] == MIXER_SEND_MASK_EVENT:
                    src_mask = self.events[src_end][1]
                    adjacency[src_idx] = [dst for dst, flag in enumerate(src_mask) if flag]
            stack = [to_insert]
            seen_nodes: set[int] = set()
            while stack:
                node = stack.pop()
                if node == insert:
                    raise FlpError(f'routing cycle refused: send {insert} -> {to_insert} loops back to insert {insert}')
                if node in seen_nodes:
                    continue
                seen_nodes.add(node)
                stack.extend(adjacency.get(node, ()))
        auto_hits, unrec = self.mixer_automation_targets(insert, send_to=to_insert)
        if unrec:
            raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
        if auto_hits:
            raise FlpError(f'insert {insert} -> {to_insert} send has automation '
                           f'{[hex(m["control_id"]) for m in auto_hits]}; refusing to overwrite')
        _, end = self._mixer_insert_slot_span(insert)
        has_235 = end < len(self.events) and self.events[end][0] == MIXER_SEND_MASK_EVENT
        old_mask = self.events[end][1] if has_235 else b''
        old_enabled = to_insert < len(old_mask) and old_mask[to_insert] != 0
        addr = mixer_slot_address(insert, 0)
        send_records = records.get((MIXER_SEND_KIND, to_insert, addr), [])
        if len(send_records) > 1:
            raise FlpError(f'insert {insert} -> {to_insert}: expected at most one send record, found {len(send_records)}')
        old_level_raw = (
            (MIXER_DEFAULT_VOLUME_RAW if not send_records else send_records[0][1])
            if old_enabled else None
        )
        before = {'enabled': old_enabled, 'level_raw': old_level_raw}
        if expected_before is not None:
            if not isinstance(expected_before, dict) or 'enabled' not in expected_before \
                    or set(expected_before) - {'enabled', 'level_raw'} \
                    or not isinstance(expected_before['enabled'], bool):
                raise FlpError('expected_before must be {enabled: bool, level_raw?: int | null}')
            exp_en = expected_before['enabled']
            exp_lvl = expected_before.get('level_raw')
            if exp_en != old_enabled:
                raise FlpError(
                    f'stale expectation for send {insert} -> {to_insert} enabled: '
                    f'expected {exp_en}, actual {old_enabled}'
                )
            if exp_en:
                if type(exp_lvl) is not int or exp_lvl != old_level_raw:
                    raise FlpError(
                        f'stale expectation for send {insert} -> {to_insert} level_raw: '
                        f'expected {exp_lvl!r}, actual {old_level_raw}'
                    )
            elif exp_lvl is not None:
                raise FlpError(
                    f'stale expectation for send {insert} -> {to_insert} level_raw: '
                    f'expected {exp_lvl!r}, actual None'
                )
        # Mutate event 235 send mask.
        mask_arr = bytearray(old_mask)
        if enabled:
            if len(mask_arr) <= to_insert:
                mask_arr.extend(bytes(to_insert + 1 - len(mask_arr)))
            mask_arr[to_insert] = 1
        else:
            if to_insert < len(mask_arr):
                mask_arr[to_insert] = 0
            while len(mask_arr) > 1 and mask_arr[-1] == 0:
                mask_arr.pop()
        if has_235:
            self.events[end] = (MIXER_SEND_MASK_EVENT, bytes(mask_arr))
        elif mask_arr:
            self.events.insert(end, (MIXER_SEND_MASK_EVENT, bytes(mask_arr)))
            ev_idx = next(k for k, (eid, _) in enumerate(self.events) if eid == MIXER_EVENT)
        # Mutate event 225 b5=0x20 record.
        need_record = enabled and target_level != MIXER_DEFAULT_VOLUME_RAW
        buf = bytearray(self.events[ev_idx][1])
        if send_records:
            off = send_records[0][0]
            if need_record:
                struct.pack_into('<I', buf, off + 8, target_level)
            else:
                del buf[off:off + MIXER_RECORD_SIZE]
        elif need_record:
            insert_at = None
            for off in range(0, len(buf), MIXER_RECORD_SIZE):
                rsv, rid, b5, slot, _val = struct.unpack_from('<IBBHI', buf, off)
                if rsv != 0 or slot != addr:
                    continue
                if b5 == MIXER_PARAM_KIND or (b5 == MIXER_SEND_KIND and rid < to_insert):
                    insert_at = off + MIXER_RECORD_SIZE
            new_rec = struct.pack('<IBBHI', 0, to_insert, MIXER_SEND_KIND, addr, target_level)
            if insert_at is None:
                buf.extend(new_rec)
            else:
                buf[insert_at:insert_at] = new_rec
        self.events[ev_idx] = (MIXER_EVENT, bytes(buf))
        return {
            'insert': insert,
            'to_insert': to_insert,
            'before': before,
            'after': {'enabled': enabled, 'level_raw': target_level if enabled else None},
            'calibrated': (target_level != 0 if enabled else True),
        }

    # -- single mixer FX slot edits (keeps total slot count unchanged) ----
    @staticmethod
    def _rebuild_slot_span(groups: dict[int, list[tuple[int, bytes]]]) -> list[tuple[int, bytes]]:
        out: list[tuple[int, bytes]] = []
        for sl in sorted(groups):
            out.extend(groups[sl])
            out.append((MIXER_FX_SLOT_EVENT, struct.pack('<H', sl)))
        return out

    def _validate_mixer_insert_write(
        self, insert: int, *, allow_master: bool = False,
    ) -> tuple[int, dict[tuple[int, int, int], list[tuple[int, int]]], int, int, int, dict[int, list[tuple[int, bytes]]]]:
        ev_idx, layout, _, records = self._parse_mixer_225()
        if ev_idx is None or layout != 'fl24_2_plus':
            raise FlpError(f'mixer layout {layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
        blocks = self._mixer_blocks()
        has_current = self._is_last_block_current(blocks, records)
        max_ins = len(blocks) - 2 if has_current else len(blocks) - 1
        if type(insert) is not int or not 0 <= insert <= min(max_ins, MIXER_INSERT_MAX - 1):
            raise FlpError(f'insert {insert} is out of range 0..{min(max_ins, MIXER_INSERT_MAX - 1)}')
        if insert == 0 and not allow_master:
            raise FlpError('the master insert is refused unless allow_master is true')
        start, end = self._mixer_insert_slot_span(insert)
        addr = mixer_slot_address(insert, 0)
        groups = self._group_slot_events(list(self.events[start:end]))
        return ev_idx, records, start, end, addr, groups

    @staticmethod
    def _slot_225_pair(
        records: dict[tuple[int, int, int], list[tuple[int, int]]],
        addr: int,
        slot: int,
        label: str,
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        en = records.get((MIXER_PARAM_KIND, MIXER_FX_ENABLED_ID, addr + slot), [])
        mx = records.get((MIXER_PARAM_KIND, MIXER_FX_MIX_ID, addr + slot), [])
        if len(en) != 1:
            raise FlpError(f'{label}: expected one enabled record for slot {slot}, found {len(en)}')
        if len(mx) != 1:
            raise FlpError(f'{label}: expected one mix record for slot {slot}, found {len(mx)}')
        return en[0], mx[0]

    def remove_mixer_fx_slot(self, insert: int, slot: int, *, expected_plugin: str,
                             allow_master: bool = False) -> dict:
        """Clear one FX slot, reset its event 225 enabled/mix records (1 / 12800), keep slot count unchanged."""
        if not isinstance(expected_plugin, str) or not expected_plugin:
            raise FlpError('expected_plugin must be non-empty text')
        if type(slot) is not int or slot < 0:
            raise FlpError('slot must be a non-negative integer')
        ev_idx, records, start, end, addr, groups = self._validate_mixer_insert_write(
            insert, allow_master=allow_master
        )
        if slot not in groups:
            raise FlpError(f'insert {insert} slot {slot} does not exist (slot count {len(groups)})')
        occupied = {
            row['slot']: row
            for row in self._parse_slot_span(list(self.events[start:end]), addr, records, strict_events=True)
        }
        if slot not in occupied:
            raise FlpError(f'insert {insert} slot {slot} is empty')
        if occupied[slot]['plugin'] != expected_plugin:
            raise FlpError(f'insert {insert} slot {slot} holds {occupied[slot]["plugin"]!r}, '
                           f'expected {expected_plugin!r}')
        hits, unrec = self.mixer_automation_targets(insert, fx_slot=slot)
        if unrec:
            raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
        if hits:
            raise FlpError(f'insert {insert} slot {slot} has automation '
                           f'{[hex(m["control_id"]) for m in hits]}; refusing to remove')
        (en_off, _), (mx_off, _) = self._slot_225_pair(records, addr, slot, f'insert {insert}')
        groups[slot] = []
        self.events[start:end] = self._rebuild_slot_span(groups)
        new_ev_idx = next(k for k, (eid, _) in enumerate(self.events) if eid == MIXER_EVENT)
        buf = bytearray(self.events[new_ev_idx][1])
        struct.pack_into('<I', buf, en_off + 8, 1)
        struct.pack_into('<I', buf, mx_off + 8, MIXER_DEFAULT_SLOT_MIX_RAW)
        self.events[new_ev_idx] = (MIXER_EVENT, bytes(buf))
        return {
            'action': 'remove',
            'insert': insert,
            'slot': slot,
            'removed_plugin': expected_plugin,
            'slot_count': len(groups),
        }

    def move_mixer_fx_slot(self, insert: int, from_slot: int, to_slot: int, *, expected_plugin: str,
                           swap: bool = False, expected_to_plugin: str | None = None,
                           allow_master: bool = False) -> dict:
        """Move (or swap when ``swap=True``) one FX slot within the same insert, moving its event 225 records."""
        if not isinstance(expected_plugin, str) or not expected_plugin:
            raise FlpError('expected_plugin must be non-empty text')
        if type(from_slot) is not int or from_slot < 0 or type(to_slot) is not int or to_slot < 0:
            raise FlpError('from_slot and to_slot must be non-negative integers')
        if from_slot == to_slot:
            raise FlpError('from_slot and to_slot must differ')
        ev_idx, records, start, end, addr, groups = self._validate_mixer_insert_write(
            insert, allow_master=allow_master
        )
        if from_slot not in groups or to_slot not in groups:
            raise FlpError(f'insert {insert}: slot {from_slot} or {to_slot} does not exist (slot count {len(groups)})')
        occupied = {
            row['slot']: row
            for row in self._parse_slot_span(list(self.events[start:end]), addr, records, strict_events=True)
        }
        if from_slot not in occupied:
            raise FlpError(f'insert {insert} slot {from_slot} is empty')
        if occupied[from_slot]['plugin'] != expected_plugin:
            raise FlpError(f'insert {insert} slot {from_slot} holds {occupied[from_slot]["plugin"]!r}, '
                           f'expected {expected_plugin!r}')
        swapped_plugin: str | None = None
        if to_slot in occupied:
            if not swap:
                raise FlpError(f'insert {insert} slot {to_slot} is occupied by {occupied[to_slot]["plugin"]!r}; '
                               'pass swap=true to swap')
            if expected_to_plugin is None or occupied[to_slot]['plugin'] != expected_to_plugin:
                raise FlpError(f'insert {insert} slot {to_slot} holds {occupied[to_slot]["plugin"]!r}, '
                               f'expected {expected_to_plugin!r}')
            swapped_plugin = occupied[to_slot]['plugin']
        elif expected_to_plugin:
            raise FlpError(f'insert {insert} slot {to_slot} is empty, expected {expected_to_plugin!r}')
        hits_from, unrec = self.mixer_automation_targets(insert, fx_slot=from_slot)
        hits_to, _ = self.mixer_automation_targets(insert, fx_slot=to_slot)
        if unrec:
            raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
        if hits_from or hits_to:
            cids = [hex(m['control_id']) for m in hits_from + hits_to]
            raise FlpError(f'insert {insert} slot {from_slot}/{to_slot} has automation {cids}; refusing to move')
        (f_en_off, f_en_val), (f_mx_off, f_mx_val) = self._slot_225_pair(records, addr, from_slot, f'insert {insert}')
        (t_en_off, t_en_val), (t_mx_off, t_mx_val) = self._slot_225_pair(records, addr, to_slot, f'insert {insert}')
        if to_slot in occupied:
            groups[from_slot], groups[to_slot] = (self._place_fx(groups[to_slot], insert, from_slot),
                                                  self._place_fx(groups[from_slot], insert, to_slot))
            new_f_en, new_f_mx = t_en_val, t_mx_val
        else:
            groups[to_slot] = self._place_fx(groups[from_slot], insert, to_slot)
            groups[from_slot] = []
            new_f_en, new_f_mx = 1, MIXER_DEFAULT_SLOT_MIX_RAW
        self.events[start:end] = self._rebuild_slot_span(groups)
        new_ev_idx = next(k for k, (eid, _) in enumerate(self.events) if eid == MIXER_EVENT)
        buf = bytearray(self.events[new_ev_idx][1])
        struct.pack_into('<I', buf, t_en_off + 8, f_en_val)
        struct.pack_into('<I', buf, t_mx_off + 8, f_mx_val)
        struct.pack_into('<I', buf, f_en_off + 8, new_f_en)
        struct.pack_into('<I', buf, f_mx_off + 8, new_f_mx)
        self.events[new_ev_idx] = (MIXER_EVENT, bytes(buf))
        return {
            'action': 'move',
            'insert': insert,
            'from_slot': from_slot,
            'to_slot': to_slot,
            'plugin': expected_plugin,
            'swapped_plugin': swapped_plugin,
            'slot_count': len(groups),
        }

    @staticmethod
    def _place_fx(group: list[tuple[int, bytes]], insert: int, slot: int) -> list[tuple[int, bytes]]:
        """One slot's events with the effect addressed to ``insert``/``slot``.

        The first 8 bytes of event 212 are the insert and slot number, and FL 26.2.3 places the effect by them, not
        by the block it sits in (live 27.12.2026; equal in all 959 effects of FL-written files)."""
        out = []
        for eid, value in group:
            if eid == 212:
                if len(value) < 8:
                    raise FlpError('an effect record (event 212) is too short to hold its mixer position')
                value = struct.pack('<II', insert, slot) + value[8:]
            out.append((eid, value))
        return out

    def grow_mixer_fx_slots(self, insert: int, count: int, *, allow_master: bool = False) -> int:
        """Give an insert ``count`` effect slots (FL 26.2 and newer: up to 25); the new ones are empty. Returns the count before."""
        self._validate_mixer_insert_write(insert, allow_master=allow_master)
        start, end = self._mixer_insert_slot_span(insert)
        if self.events[start - 1][0] != MIXER_FX_SLOT_TOTAL_EVENT:
            raise FlpError('this file holds 10 effect slots per insert; more need a file saved by FL Studio 26.2 or newer')
        before = self.events[start - 1][1][0]
        if type(count) is not int or not before <= count <= MIXER_FX_SLOT_COUNT_MAX:
            raise FlpError(f'an insert can have {before}..{MIXER_FX_SLOT_COUNT_MAX} effect slots here')
        if count == before:
            return before
        ev_idx, layout, _, records = self._parse_mixer_225()
        if ev_idx is None or layout != 'fl24_2_plus':
            raise FlpError(f'mixer layout {layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
        address = mixer_slot_address(insert, 0)
        last = self._slot_225_pair(records, address, before - 1, f'insert {insert}')
        at = max(offset for offset, _ in last) + MIXER_RECORD_SIZE
        fresh = b''.join(struct.pack('<IBBHI', 0, rid, MIXER_PARAM_KIND, address + slot, value)
                         for slot in range(before, count) if (MIXER_PARAM_KIND, MIXER_FX_ENABLED_ID, address + slot) not in records
                         for rid, value in ((MIXER_FX_ENABLED_ID, 1), (MIXER_FX_MIX_ID, MIXER_SLOT_MIX_MAX_RAW)))
        data = self.events[ev_idx][1]
        self.events[ev_idx] = (MIXER_EVENT, data[:at] + fresh + data[at:])
        self.events[end:end] = [(MIXER_FX_SLOT_EVENT, struct.pack('<H', slot)) for slot in range(before, count)]
        self.events[start - 1] = (MIXER_FX_SLOT_TOTAL_EVENT, bytes([count]))
        return before

    def add_mixer_fx_slot_from(self, *args, **kwargs) -> dict:
        """``_add_mixer_fx_slot_from``; a refusal leaves the project as it was, also after the insert got more slots."""
        before = list(self.events)
        try:
            return self._add_mixer_fx_slot_from(*args, **kwargs)
        except Exception:
            self.events = before
            raise

    def _add_mixer_fx_slot_from(
        self,
        donor: "Project",
        donor_insert: int,
        donor_slot: int,
        target_insert: int,
        target_slot: int,
        *,
        expected_donor_plugin: str,
        allow_master: bool = False,
        replace_slot: bool = False,
        expected_target_plugin: str | None = None,
        allow_wrappers: bool = False,
    ) -> dict:
        """Copy one FX slot (plus its event 225 enabled/mix records) from ``donor`` into ``target_slot``."""
        if not isinstance(donor, Project):
            raise FlpError('donor must be a parsed Project')
        if not isinstance(expected_donor_plugin, str) or not expected_donor_plugin:
            raise FlpError('expected_donor_plugin must be non-empty text')
        if type(donor_slot) is not int or donor_slot < 0 or type(target_slot) is not int or target_slot < 0:
            raise FlpError('donor_slot and target_slot must be non-negative integers')
        donor_major, target_major = donor._major_version(), self._major_version()
        if donor_major is None or target_major is None or donor_major != target_major:
            raise FlpError(f'donor FL major version {donor.version!r} does not match target {self.version!r}')
        d_ev_idx, d_layout, _, d_records = donor._parse_mixer_225()
        if d_ev_idx is None or d_layout != 'fl24_2_plus':
            raise FlpError(f'donor mixer layout {d_layout!r} is not supported (only FL 24.2+ 0x7000 layout)')
        d_blocks = donor._mixer_blocks()
        d_has_current = donor._is_last_block_current(d_blocks, d_records)
        d_max = len(d_blocks) - 2 if d_has_current else len(d_blocks) - 1
        if type(donor_insert) is not int or not 0 <= donor_insert <= min(d_max, MIXER_INSERT_MAX - 1):
            raise FlpError(f'donor_insert {donor_insert} is out of range 0..{min(d_max, MIXER_INSERT_MAX - 1)}')
        d_start, d_end = donor._mixer_insert_slot_span(donor_insert)
        d_addr = mixer_slot_address(donor_insert, 0)
        d_groups = donor._group_slot_events(list(donor.events[d_start:d_end]))
        if donor_slot not in d_groups:
            raise FlpError(f'donor insert {donor_insert} slot {donor_slot} does not exist (slot count {len(d_groups)})')
        d_occ = {
            row['slot']: row
            for row in donor._parse_slot_span(list(donor.events[d_start:d_end]), d_addr, d_records, strict_events=True)
        }
        if donor_slot not in d_occ:
            raise FlpError(f'donor insert {donor_insert} slot {donor_slot} is empty')
        donor_meta = d_occ[donor_slot]
        if donor_meta['plugin'] != expected_donor_plugin:
            raise FlpError(f'donor insert {donor_insert} slot {donor_slot} holds {donor_meta["plugin"]!r}, '
                           f'expected {expected_donor_plugin!r}')
        d_sub = list(d_groups[donor_slot])
        sub_ids = [eid for eid, _ in d_sub]
        for req_id in (MIXER_FX_PLUGIN_EVENT, 212, MIXER_FX_STATE_EVENT):
            if sub_ids.count(req_id) != 1:
                raise FlpError(f'donor insert {donor_insert} slot {donor_slot}: '
                               f'expected one event {req_id}, found {sub_ids.count(req_id)}')
        wrapped_meta: dict | None = None
        if donor_meta['is_wrapper']:
            if not allow_wrappers:
                raise FlpError(f'donor insert {donor_insert} slot {donor_slot}: Fruity Wrapper is refused')
            d_sig, t_sig = donor._machine_signature(), self._machine_signature()
            if d_sig is None or t_sig is None or d_sig != t_sig:
                raise FlpError('allow_wrappers requires donor and target projects from the same machine '
                               '(event 200 mismatch or missing)')
            wrapped_meta = _validate_wrapper_slot(d_sub, f'donor insert {donor_insert} slot {donor_slot}')
        _t_ev_idx, t_records, t_start, t_end, t_addr, t_groups = self._validate_mixer_insert_write(
            target_insert, allow_master=allow_master
        )
        grown_from: int | None = None
        if target_slot not in t_groups:
            grown_from = self.grow_mixer_fx_slots(target_insert, target_slot + 1, allow_master=allow_master)
            _t_ev_idx, t_records, t_start, t_end, t_addr, t_groups = self._validate_mixer_insert_write(
                target_insert, allow_master=allow_master
            )
        t_occ = {
            row['slot']: row
            for row in self._parse_slot_span(list(self.events[t_start:t_end]), t_addr, t_records, strict_events=True)
        }
        replaced_plugin: str | None = None
        if target_slot in t_occ:
            if not replace_slot:
                raise FlpError(f'target insert {target_insert} slot {target_slot} is occupied by '
                               f'{t_occ[target_slot]["plugin"]!r}; pass replace_slot=true to replace')
            if expected_target_plugin is None or t_occ[target_slot]['plugin'] != expected_target_plugin:
                raise FlpError(f'target insert {target_insert} slot {target_slot} holds '
                               f'{t_occ[target_slot]["plugin"]!r}, expected {expected_target_plugin!r}')
            replaced_plugin = t_occ[target_slot]['plugin']
        elif expected_target_plugin:
            raise FlpError(f'target insert {target_insert} slot {target_slot} is empty, '
                           f'expected {expected_target_plugin!r}')
        t_hits, t_unrec = self.mixer_automation_targets(target_insert, fx_slot=target_slot)
        if t_unrec:
            raise FlpError('target project has automation clip(s) with unrecognized target: ' + '; '.join(t_unrec))
        if t_hits:
            raise FlpError(f'target insert {target_insert} slot {target_slot} has automation '
                           f'{[hex(m["control_id"]) for m in t_hits]}; refusing to overwrite')
        d_auto, _ = donor.mixer_automation_targets(donor_insert, fx_slot=donor_slot)
        (_, d_en_val), (_, d_mx_val) = self._slot_225_pair(d_records, d_addr, donor_slot, f'donor insert {donor_insert}')
        (t_en_off, _), (t_mx_off, _) = self._slot_225_pair(t_records, t_addr, target_slot, f'target insert {target_insert}')
        t_groups[target_slot] = self._place_fx(d_sub, target_insert, target_slot)
        self.events[t_start:t_end] = self._rebuild_slot_span(t_groups)
        new_ev_idx = next(k for k, (eid, _) in enumerate(self.events) if eid == MIXER_EVENT)
        buf = bytearray(self.events[new_ev_idx][1])
        struct.pack_into('<I', buf, t_en_off + 8, d_en_val)
        struct.pack_into('<I', buf, t_mx_off + 8, d_mx_val)
        self.events[new_ev_idx] = (MIXER_EVENT, bytes(buf))
        result: dict = {
            'action': 'add',
            'donor_insert': donor_insert,
            'donor_slot': donor_slot,
            'target_insert': target_insert,
            'target_slot': target_slot,
            'plugin': donor_meta['plugin'],
            'replaced_plugin': replaced_plugin,
            'slot_count': len(t_groups),
            **({'slot_count_before': grown_from} if grown_from is not None else {}),
            'allow_wrappers': bool(allow_wrappers),
            'automation_excluded': True,
            'donor_automation_excluded': [
                {
                    'source': m['source'],
                    'control_id': hex(m['control_id']),
                    **({'channel': m['channel'], 'channel_name': m['channel_name']} if 'channel' in m else {}),
                }
                for m in d_auto
            ],
        }
        if wrapped_meta is not None:
            result.update(wrapped_meta)
        return result

    # -- automation events -----------------------------------------------
    def _automation_initial_index(self) -> int:
        found = [k for k, (eid, _) in enumerate(self.events) if eid == AUTOMATION_INITIAL_EVENT]
        if len(found) != 1:
            raise FlpError(f'expected one initial-value event {AUTOMATION_INITIAL_EVENT}, found {len(found)}')
        return found[0]

    @staticmethod
    def _automation_records(data: bytes, event: int) -> list[tuple[int, int, int]]:
        if len(data) % AUTOMATION_RECORD_SIZE:
            raise FlpError(f'event {event} is not a whole number of {AUTOMATION_RECORD_SIZE}-byte records')
        return [struct.unpack_from('<III', data, o) for o in range(0, len(data), AUTOMATION_RECORD_SIZE)]

    def automation_events(self) -> dict:
        """The automation records of the file: ``initial`` = event 216 records, ``recorded`` = event 223 records.

        Each record is a dict {tick, control_id, value}; a recorded one also has ``pattern`` (the pattern block it
        sits in, None when outside any). Order is the file's order."""
        initial: list[dict] = []
        recorded: list[dict] = []
        current = None
        for eid, value in self.events:
            if eid == 65:
                current = struct.unpack('<H', value)[0]
            elif eid == 64:
                current = None
            elif eid == AUTOMATION_INITIAL_EVENT:
                initial += [{'tick': t, 'control_id': c, 'value': v}
                            for t, c, v in self._automation_records(value, eid)]
            elif eid == AUTOMATION_EVENT:
                recorded += [{'pattern': current, 'tick': t, 'control_id': c, 'value': v}
                             for t, c, v in self._automation_records(value, eid)]
        return {'initial': initial, 'recorded': recorded}

    def add_automation_events(self, control_id: int, initial_value: int, points: list[tuple[int, int]],
                              pattern: int | None = None) -> dict:
        """Record ``points`` [(tick, raw value)] for one control, as FL does after one recording.

        * event 216 (initial values) gets ``(0, control_id, initial_value)`` at the FRONT of its records; it must
          already exist with records (the FL-written default record); a record of the same control is kept when
          it has the same value and refused when it differs;
        * event 223 sits directly after the event 65 of ``pattern`` (default: the first pattern block of the
          file); the new records join the existing ones, ordered by tick (stable);
        * event 202 (the project folder path) is not touched.
        Reproduces the FL-written sample byte for byte. Raises FlpError before changing anything on bad input."""
        for name, number in (('control_id', control_id), ('initial_value', initial_value)):
            if type(number) is not int or not 0 <= number <= 0xFFFFFFFF:
                raise FlpError(f'{name} must be an integer within 0..4294967295')
        if not isinstance(points, (list, tuple)) or not points:
            raise FlpError('points must be a non-empty list of (tick, value)')
        new = []
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2 or any(type(x) is not int for x in point):
                raise FlpError('each point must be (integer tick, integer value)')
            tick, value = point
            if not 0 <= tick <= AUTOMATION_MAX_TICK or not 0 <= value <= 0xFFFFFFFF:
                raise FlpError(f'point {point!r} is out of range')
            new.append((tick, control_id, value))
        init_at = self._automation_initial_index()
        initial = self._automation_records(self.events[init_at][1], AUTOMATION_INITIAL_EVENT)
        if not initial:
            raise FlpError('the initial-value event 216 is empty: only the layout with its default record is proven')
        same = [r for r in initial if r[1] == control_id]
        if any(r[2] != initial_value or r[0] != 0 for r in same):
            raise FlpError(f'control {control_id:#010x} already has a different initial value')
        first_64 = next((k for k, (eid, _) in enumerate(self.events) if eid == 64), len(self.events))
        starts = [(k, struct.unpack('<H', v)[0]) for k, (eid, v) in enumerate(self.events[:first_64]) if eid == 65]
        if not starts:
            raise FlpError('the project has no pattern block to hold event 223')
        target = starts[0] if pattern is None else next((s for s in starts if s[1] == pattern), None)
        if target is None:
            raise FlpError(f'pattern {pattern} has no block in the file')
        begin = target[0]
        end = next((k for k, _ in starts if k > begin), first_64)
        block = [k for k in range(begin + 1, end) if self.events[k][0] == AUTOMATION_EVENT]
        if len(block) > 1:
            raise FlpError('the pattern block holds more than one event 223')
        existing = self._automation_records(self.events[block[0]][1], AUTOMATION_EVENT) if block else []
        merged = sorted(existing + new, key=lambda r: r[0])   # stable: existing records stay first on equal ticks
        packed = b''.join(struct.pack('<III', *r) for r in merged)
        # all checks passed: mutate (the 216 event sits before every pattern block, so edit 223 first)
        if block:
            self.events[block[0]] = (AUTOMATION_EVENT, packed)
        else:
            self.events.insert(begin + 1, (AUTOMATION_EVENT, packed))
        if not same:
            self.events[init_at] = (AUTOMATION_INITIAL_EVENT,
                                    struct.pack('<III', 0, control_id, initial_value) + self.events[init_at][1])
        return {'pattern': target[1], 'control_id': control_id, 'initial_value': initial_value,
                'points': len(new), 'initial_written': not same}

    # -- patterns ------------------------------------------------------
    def playlist_tracks(self) -> dict[int, dict]:
        """Read existing track records (238: one-based id, 239: UTF-16 name).

        Layout agrees with FL 26 files and PyFLP TrackEvent/TrackID.
        Unknown track bytes are deliberately left opaque.
        """
        tracks, current = {}, None
        for eid, value in self.events:
            if eid == 238:
                if len(value) < 13:
                    raise FlpError('truncated Playlist track record')
                current = struct.unpack_from('<I', value)[0]
                if current in tracks:
                    raise FlpError('multiple arrangements/duplicate track ids unsupported')
                tracks[current] = {'name': '', 'enabled': bool(value[12])}
            elif eid == 239 and current is not None:
                tracks[current]['name'] = value.decode('utf-16-le').rstrip('\x00')
        return tracks

    def set_playlist_track(self, index: int, name: str | None = None,
                           enabled: bool | None = None) -> None:
        """Change only an existing track's label/enabled byte; preserve other bytes."""
        tracks = self.playlist_tracks()
        if index not in tracks:
            raise FlpError(f'Playlist track {index} has no metadata record')
        if name is not None and (not isinstance(name, str) or '\x00' in name or len(name) > 64):
            raise FlpError('Playlist name must be text of at most 64 characters without NUL')
        if enabled is not None and not isinstance(enabled, bool):
            raise FlpError('enabled must be boolean')
        at = next(k for k, (eid, v) in enumerate(self.events)
                  if eid == 238 and struct.unpack_from('<I', v)[0] == index)
        if enabled is not None:
            raw = bytearray(self.events[at][1])
            raw[12] = int(enabled)
            self.events[at] = (238, bytes(raw))
        if name is not None:
            event = (239, (name + '\x00').encode('utf-16-le'))
            end = next((k for k in range(at + 1, len(self.events)) if self.events[k][0] == 238), len(self.events))
            labels = [k for k in range(at + 1, end) if self.events[k][0] == 239]
            if len(labels) > 1:
                raise FlpError('multiple label events in one Playlist track record')
            if labels:
                self.events[labels[0]] = event
            else:
                self.events.insert(at + 1, event)

    def _mixer_input_at(self, insert: int) -> int:
        blocks = self._mixer_blocks()
        if type(insert) is not int or not 0 <= insert < len(blocks):
            raise FlpError(f'mixer insert {insert} does not exist')
        end = blocks[insert + 1] if insert + 1 < len(blocks) else len(self.events)
        found = [k for k in range(blocks[insert] + 1, end) if self.events[k][0] == MIXER_INPUT_EVENT]
        if len(found) != 1 or len(self.events[found[0]][1]) != 4:
            raise FlpError(f'mixer insert {insert}: its recording input cannot be read')
        return found[0]

    def mixer_record_input(self, insert: int) -> int:
        """The audio input the insert records from, -1 = none (event 154)."""
        return struct.unpack('<i', self.events[self._mixer_input_at(insert)][1])[0]

    def set_mixer_record_input(self, insert: int, value: int, expected: int) -> dict:
        before, blocks = self.mixer_record_input(insert), self._mixer_blocks()
        last = len(blocks) - (2 if self._is_last_block_current(blocks, self._parse_mixer_225()[3]) else 1)
        if type(expected) is not int or before != expected:
            raise FlpError(f'mixer insert {insert} records from input {before}, expected {expected}')
        if type(value) is not int or not -1 <= value <= 255 or not 1 <= insert <= min(125, last):
            raise FlpError('record_input is an integer within -1..255, on inserts 1..125')
        self.events[self._mixer_input_at(insert)] = (MIXER_INPUT_EVENT, struct.pack('<i', value))
        return {'insert': insert, 'before': before, 'after': value}

    def _playlist_track_at(self, track: int) -> int:
        found = [k for k, (eid, v) in enumerate(self.events) if eid == 238 and len(v) >= 4 and struct.unpack_from('<I', v)[0] == track]
        if len(found) != 1:
            raise FlpError(f'Playlist track {track}: found {len(found)} records')
        if len(self.events[found[0]][1]) != PLAYLIST_TRACK_SIZE:
            raise FlpError(f'Playlist track {track}: unknown record size, saved by another FL version')
        return found[0]

    def playlist_track_state(self, track: int) -> dict:
        """What event 238 says of one track."""
        raw = self.events[self._playlist_track_at(track)][1]
        return {'name': self.playlist_tracks()[track]['name'], 'color': '#' + raw[4:7].hex().upper(),
                'icon': struct.unpack_from('<I', raw, 8)[0], 'enabled': bool(raw[12]),
                'height': round(struct.unpack_from('<f', raw, 13)[0], 4), 'grouped': bool(raw[46]), 'mute_locked': bool(raw[47])}

    def set_playlist_track_state(self, track: int, changes: dict, expected_name: str) -> dict:
        """Change the look and state of one track; everything is checked before the first byte changes."""
        before = self.playlist_track_state(track)
        if before['name'] != expected_name:
            raise FlpError(f"Playlist track {track} is named {before['name']!r}, expected {expected_name!r}")
        if not changes or set(changes) - PLAYLIST_TRACK_FIELDS:
            raise FlpError(f'a track change is one or more of {sorted(PLAYLIST_TRACK_FIELDS)}')
        for key, value in changes.items():
            if key == 'new_name':
                good = isinstance(value, str) and len(value) <= 64 and '\x00' not in value
            elif key == 'color':
                good = isinstance(value, str) and re.fullmatch('#[0-9A-Fa-f]{6}', value) is not None
            elif key == 'icon':
                good = type(value) is int and 0 <= value <= 255
            elif key == 'height':
                good = type(value) in (int, float) and 0.25 <= value <= 4
            else:
                good = isinstance(value, bool)
            if not good:
                raise FlpError(f'Playlist track {track}: {key} {value!r} is not allowed')
        if changes.get('grouped') and track == 1:
            raise FlpError('Playlist track 1 has no track above it to be grouped with')
        at = self._playlist_track_at(track)
        end = next((k for k in range(at + 1, len(self.events)) if self.events[k][0] == 238), len(self.events))
        if 'color' in changes and not any(eid == PLAYLIST_TRACK_OWN_COLOR for eid, _ in self.events[at:end]):
            raise FlpError(f'Playlist track {track} has no color flag record')
        if 'new_name' in changes:   # refuses before it changes anything; the label comes after the record, so ``at`` holds
            self.set_playlist_track(track, name=changes['new_name'])
        raw = bytearray(self.events[at][1])
        if 'color' in changes:   # event 43 = 1 says "own color"; without it FL shows the default one
            flag = next(k for k in range(at + 1, len(self.events)) if self.events[k][0] == PLAYLIST_TRACK_OWN_COLOR)
            self.events[flag] = (PLAYLIST_TRACK_OWN_COLOR, b'\x01')
            raw[4:7] = bytes.fromhex(changes['color'][1:])
        if 'icon' in changes:
            struct.pack_into('<I', raw, 8, changes['icon'])
        if 'height' in changes:
            struct.pack_into('<f', raw, 13, changes['height'])
        for key, offset in (('enabled', 12), ('grouped', 46), ('mute_locked', 47)):
            if key in changes:
                raw[offset] = int(changes[key])
        self.events[at] = (238, bytes(raw))
        return {'track': track, 'before': before, 'after': self.playlist_track_state(track)}

    # -- pattern length (property block) -----------------------------------
    def _pattern_blocks(self) -> list[tuple[int, int, int]]:
        """(first index, end index, pattern number) of every property block: a 65 event after the first channel
        start (64); a block ends at the next 64, 65, arrangement (99), playlist (233/238) or mixer (236) event."""
        first_64 = next((k for k, (eid, _) in enumerate(self.events) if eid == 64), None)
        if first_64 is None:
            return []
        out = []
        stop_ids = (64, 65, ARRANGEMENT_INDEX_EVENT, 233, 236, PLAYLIST_TRACK_EVENT)
        for k in range(first_64 + 1, len(self.events)):
            if self.events[k][0] == 65:
                end = next((j for j in range(k + 1, len(self.events)) if self.events[j][0] in stop_ids),
                           len(self.events))
                out.append((k, end, struct.unpack('<H', self.events[k][1])[0]))
        return out

    def _pattern_block(self, pattern: int) -> tuple[int, int] | None:
        found = [(b, e) for b, e, number in self._pattern_blocks() if number == pattern]
        if len(found) > 1:
            raise FlpError(f'pattern {pattern} has more than one property block')
        return found[0] if found else None

    def pattern_length(self, pattern: int) -> int | None:
        """Custom length of ``pattern`` in ticks (event 164 of its property block), or None when the pattern has no
        property block (FL then derives the length from the notes; the length is never stored for it)."""
        block = self._pattern_block(pattern)
        if block is None:
            return None
        found = [v for eid, v in self.events[block[0]:block[1]] if eid == PATTERN_LENGTH_EVENT]
        if len(found) != 1:
            return None
        return struct.unpack('<I', found[0])[0]

    def set_pattern_length(self, pattern: int, ticks: int | None = None, *, bars: int | None = None,
                           name: str | None = None) -> dict:
        """Give ``pattern`` a custom length (``ticks``, or ``bars`` of 4/4), as FL stores it after the user changes it.

        An existing property block gets events 164 and the first u16 of 148 changed (nothing else; the block must hold
        both). Without a block, the block FL wrote in the golden pair is inserted before the second channel start
        (after any block of a lower pattern number); ``name`` adds event 193 right after the 65 as FL did for a named
        pattern. The length must be a whole number of 1/16 notes (ppq // 4 ticks), at most 65535 ticks."""
        if (ticks is None) == (bars is None):
            raise FlpError('give exactly one of ticks or bars')
        if ticks is None:
            if type(bars) is not int or bars < 1:
                raise FlpError('bars must be a positive integer')
            ticks = bars * self.ppq * 4
        step = self.ppq // 4
        if type(ticks) is not int or not step <= ticks <= PATTERN_LENGTH_MAX_TICKS or ticks % step:
            raise FlpError(f'pattern length must be a whole number of 1/16 notes ({step} ticks), '
                           f'{step}..{PATTERN_LENGTH_MAX_TICKS} ticks, got {ticks!r}')
        if name is not None and (not isinstance(name, str) or not name or '\x00' in name or len(name) > 64):
            raise FlpError('pattern name must be non-empty text of at most 64 characters without NUL')
        if pattern not in self.patterns():
            raise FlpError(f'pattern {pattern} does not exist')
        block = self._pattern_block(pattern)
        length = struct.pack('<I', ticks)
        if block is not None:
            begin, end = block
            at = {eid: [k for k in range(begin + 1, end) if self.events[k][0] == eid]
                  for eid in (PATTERN_LENGTH_EVENT, PATTERN_RANGE_EVENT, PATTERN_NAME_EVENT)}
            if len(at[PATTERN_LENGTH_EVENT]) != 1 or len(at[PATTERN_RANGE_EVENT]) != 1:
                raise FlpError(f'pattern {pattern} has a property block without exactly one event 164 and 148')
            if len(at[PATTERN_NAME_EVENT]) > 1:
                raise FlpError(f'pattern {pattern} has more than one name event')
            old_range = self.events[at[PATTERN_RANGE_EVENT][0]][1]
            self.events[at[PATTERN_LENGTH_EVENT][0]] = (PATTERN_LENGTH_EVENT, length)
            self.events[at[PATTERN_RANGE_EVENT][0]] = (PATTERN_RANGE_EVENT, struct.pack('<H', ticks) + old_range[2:])
            if name is not None:
                event = (PATTERN_NAME_EVENT, (name + '\x00').encode('utf-16-le'))
                if at[PATTERN_NAME_EVENT]:
                    self.events[at[PATTERN_NAME_EVENT][0]] = event
                else:
                    self.events.insert(begin + 1, event)
            return {'pattern': pattern, 'ticks': ticks, 'block': 'updated'}
        channel_starts = [k for k, (eid, _) in enumerate(self.events) if eid == 64]
        if len(channel_starts) < 2:
            raise FlpError('the project needs two channel blocks: only the position between the first two is proven')
        blocks = self._pattern_blocks()
        if [number for _, _, number in blocks] != sorted(number for _, _, number in blocks)                 or any(not channel_starts[0] < b < channel_starts[1] for b, _, _ in blocks):
            raise FlpError('property blocks are not where the FL-written files have them: refusing to guess a position')
        higher = [b for b, _, number in blocks if number > pattern]
        at = min(higher) if higher else channel_starts[1]
        events = [(65, struct.pack('<H', pattern))]
        if name is not None:
            events.append((PATTERN_NAME_EVENT, (name + '\x00').encode('utf-16-le')))
        events += [(150, bytes.fromhex('48515600')), (157, b'\xff' * 4), (158, b'\xff' * 4),
                   (PATTERN_RANGE_EVENT, struct.pack('<HH', ticks, _PATTERN_RANGE_SECOND)),
                   (33, b'\x04'), (34, b'\x04'), (46, b'\x00'), (45, b'\x00'), (168, bytes(4)), (101, bytes(2)),
                   (205, 'Length\x00'.encode('utf-16-le')), (PATTERN_LENGTH_EVENT, length),
                   (52, b'\x00'), (171, bytes(4)), (252, bytes(2)),
                   (253, (','.join(['0'] * 12) + '\x00').encode('utf-16-le'))]
        self.events[at:at] = events
        return {'pattern': pattern, 'ticks': ticks, 'block': 'inserted', 'index': at}

    def patterns(self) -> dict[int, list["Note"]]:
        """Pattern number -> notes (event 65 selects the pattern, 224 holds notes)."""
        out: dict[int, list[Note]] = {}
        current = None
        for eid, v in self.events:
            if eid == 65:
                current = struct.unpack("<H", v)[0]
                out.setdefault(current, [])
            elif eid == 224 and current is not None:
                if len(v) % NOTE_SIZE:
                    raise FlpError(f'the notes of pattern {current} are damaged: {len(v)} bytes, not a multiple of {NOTE_SIZE}')
                out[current] += [Note.decode(v[k:k + NOTE_SIZE]) for k in range(0, len(v), NOTE_SIZE)]
            elif eid == 64:
                current = None
        return out

    def clip_patterns(self) -> set[int]:
        """Pattern numbers the playlist points to. FL drops an empty unnamed pattern from the file it saves and keeps
        its clips (seen in FL 26.2.3), so a number may be here and not in ``patterns()``. Empty set when the
        playlist cannot be read."""
        try:
            return {item.pattern for item in self.playlist() if item.pattern}
        except FlpError:
            return set()

    def top_pattern(self) -> int:
        """Highest number in use by a pattern or a clip; a new pattern must be above it, or old clips would play it."""
        return max(set(self.patterns()) | self.clip_patterns(), default=0)

    def pattern_names(self) -> dict[int, str]:
        """Pattern number -> name from event 193 in each pattern's property block."""
        channel_starts = [k for k, (eid, _) in enumerate(self.events) if eid == 64]
        in_main_span = len(channel_starts) >= 2
        names: dict[int, str] = {}
        fallback: dict[int, str] = {}
        for begin, end, number in self._pattern_blocks():
            found = [v for eid, v in self.events[begin + 1:end] if eid == PATTERN_NAME_EVENT]
            if not found:
                continue
            text = found[0].decode('utf-16-le', errors='replace').rstrip('\x00')
            if in_main_span and channel_starts[0] < begin < channel_starts[1]:
                names[number] = text
            elif number not in fallback:
                fallback[number] = text
        for number, text in fallback.items():
            names.setdefault(number, text)
        return names

    def set_pattern_name(self, pattern: int, name: str) -> dict:
        """Set event 193 (pattern name) for an existing pattern without changing its notes or length."""
        if not isinstance(name, str) or not name or '\x00' in name or len(name) > 64:
            raise FlpError('pattern name must be non-empty text of at most 64 characters without NUL')
        if pattern not in self.patterns():
            raise FlpError(f'pattern {pattern} does not exist')
        payload = (name + '\x00').encode('utf-16-le')
        block = self._pattern_block(pattern)
        if block is not None:
            begin, end = block
            at = [k for k in range(begin + 1, end) if self.events[k][0] == PATTERN_NAME_EVENT]
            if len(at) > 1:
                raise FlpError(f'pattern {pattern} has more than one name event')
            if at:
                self.events[at[0]] = (PATTERN_NAME_EVENT, payload)
            else:
                self.events.insert(begin + 1, (PATTERN_NAME_EVENT, payload))
            return {'pattern': pattern, 'name': name, 'block': 'updated'}
        channel_starts = [k for k, (eid, _) in enumerate(self.events) if eid == 64]
        if len(channel_starts) < 2:
            raise FlpError('the project needs two channel blocks: only the position between the first two is proven')
        blocks = self._pattern_blocks()
        if [number for _, _, number in blocks] != sorted(number for _, _, number in blocks) \
                or any(not channel_starts[0] < b < channel_starts[1] for b, _, _ in blocks):
            raise FlpError('property blocks are not where the FL-written files have them: refusing to guess a position')
        higher = [b for b, _, number in blocks if number > pattern]
        at = min(higher) if higher else channel_starts[1]
        events = [
            (65, struct.pack('<H', pattern)),
            (PATTERN_NAME_EVENT, payload),
            (150, bytes.fromhex('48515600')),
            (157, b'\xff' * 4),
            (158, b'\xff' * 4),
            (PATTERN_LENGTH_EVENT, bytes(4)),
            (52, b'\x00'),
            (171, bytes(4)),
            (252, bytes(2)),
            (253, (','.join(['0'] * 12) + '\x00').encode('utf-16-le')),
        ]
        self.events[at:at] = events
        return {'pattern': pattern, 'name': name, 'block': 'inserted', 'index': at}

    def replace_pattern_channel_notes(self, number: int, channel: int, notes: list["Note"]) -> int:
        """Replace notes for ``channel`` inside pattern ``number``, preserving all other channels byte-for-byte."""
        if not notes:
            raise FlpError('channel replacement needs a non-empty score')
        if any(n.channel != channel for n in notes):
            raise FlpError('every note must target the requested channel')
        channels = {b[0] for b in self._channel_blocks()}
        if channel not in channels:
            raise FlpError('replacement targets a missing channel')
        current, blocks = None, []
        for k, (eid, value) in enumerate(self.events):
            if eid == 65:
                current = int.from_bytes(value, 'little')
            elif eid == 64:
                current = None
            elif eid == 224 and current == number:
                blocks.append(k)
        empty_native_slot = not blocks and (number in self.patterns() or number in self.clip_patterns())
        if len(blocks) != 1 and not empty_native_slot:
            raise FlpError('channel replacement needs one existing note block or an empty pattern slot')
        new_rows = [(n.position, n.key, n.encode()) for n in notes]
        if empty_native_slot:
            encoded = b''.join(raw for _, _, raw in sorted(new_rows, key=lambda r: (r[0], r[1])))
            self._insert_pattern_score(number, encoded)
            return number
        value = self.events[blocks[0]][1]
        if len(value) % NOTE_SIZE != 0:
            raise FlpError('pattern note block is not a whole number of note records')
        kept = []
        for offset in range(0, len(value), NOTE_SIZE):
            raw = value[offset:offset + NOTE_SIZE]
            decoded = Note.decode(raw)
            if decoded.channel != channel:
                kept.append((decoded.position, decoded.key, raw))
        merged = sorted(kept + new_rows, key=lambda r: (r[0], r[1]))
        self.events[blocks[0]] = (224, b''.join(raw for _, _, raw in merged))
        return number

    def replace_pattern_notes(self, number: int, notes: list["Note"]) -> int:
        """Replace one existing note block without adding pattern metadata.

        Proven path: the nine-slot file opens and renders in FL
        26.1.7. This replaces the entire pattern score, including all channels.
        Ambiguous/multiple note blocks are deliberately unsupported.
        """
        current, blocks = None, []
        for k, (eid, value) in enumerate(self.events):
            if eid == 65:
                current = int.from_bytes(value, 'little')
            elif eid == 64:
                current = None
            elif eid == 224 and current == number:
                blocks.append(k)
        empty_native_slot = not blocks and (number in self.patterns() or number in self.clip_patterns())
        if (len(blocks) != 1 and not empty_native_slot) or not notes:
            raise FlpError('replacement needs one existing note block and a non-empty score')
        channels = {b[0] for b in self._channel_blocks()}
        if any(n.channel not in channels for n in notes):
            raise FlpError('replacement targets a missing channel')
        encoded = b''.join(n.encode() for n in sorted(notes, key=lambda n: (n.position, n.key)))
        if empty_native_slot:
            # A named empty slot created by FL has metadata but no score block.
            # Preserve that metadata; put its score in the pre-channel section.
            self._insert_pattern_score(number, encoded)
        else:
            self.events[blocks[0]] = (224, encoded)
        return number

    def add_pattern(self, notes: list["Note"], number: int | None = None) -> int:
        """Append a new pattern holding `notes`; returns its number (1-based).

        EVIDENCE: a pattern is written as 65 (u16 number) followed by
        224 (24-byte notes) before the channel blocks. New patterns go right
        after the last existing pattern, or before the first pre-channel 226/64
        event when the template has none.
        """
        existing = self.patterns()
        number = self.top_pattern() + 1 if number is None else number
        if type(number) is not int or not 1 <= number <= 999:
            raise FlpError('pattern number must be an integer within 1..999')
        if number in existing:
            raise FlpError(f"pattern {number} already exists")
        if any(eid == 233 for eid, _ in self.events) and any(item.pattern == number for item in self.playlist()):   # an unreadable playlist refuses
            raise FlpError(f"pattern {number} is empty but still has clips on the playlist, which would play the new content")
        if not notes:
            raise FlpError("a new pattern needs at least one note")
        channels = {b[0] for b in self._channel_blocks()}
        for n in notes:
            if n.channel not in channels:
                raise FlpError(f"note targets channel {n.channel}, which does not exist")
        encoded = b''.join(n.encode() for n in sorted(notes, key=lambda n: (n.position, n.key)))
        self._insert_pattern_score(number, encoded)
        return number

    def add_empty_pattern(self, number: int | None = None) -> int:
        """Append a pattern header (65) with NO score event 224: a pattern that holds no notes (for automation
        events only). ASSUMPTION, no FL-written file shows a note-less pattern with automation: FL reads a 65 block
        without 224 (the pre-channel section of every file seen holds 65 + 224 pairs; a bare 65 is unproven)."""
        existing = self.patterns()
        number = self.top_pattern() + 1 if number is None else number
        if type(number) is not int or not 1 <= number <= 999:
            raise FlpError('pattern number must be an integer within 1..999')
        if number in existing:
            raise FlpError(f"pattern {number} already exists")
        if any(eid == 233 for eid, _ in self.events) and any(item.pattern == number for item in self.playlist()):   # an unreadable playlist refuses
            raise FlpError(f"pattern {number} is empty but still has clips on the playlist, which would play the new content")
        self._insert_pattern_score(number, None)
        return number

    def _insert_pattern_score(self, number, encoded):
        first_64 = next(k for k, (eid, _) in enumerate(self.events) if eid == 64)
        starts = [(k, int.from_bytes(value, 'little')) for k, (eid, value)
                  in enumerate(self.events[:first_64]) if eid == 65]
        same = [k for k, slot in starts if slot == number]
        if same:
            if len(same) != 1:
                raise FlpError('ambiguous duplicate score headers')
            # after the last header come unrelated project events: only score events would belong to it
            end = next((k for k, _slot in starts if k > same[0]), None)
            if end is None:
                if self.events[same[0] + 1][0] in PATTERN_SCORE_EVENTS:
                    raise FlpError('empty score header has unsupported existing events')
            elif any(eid not in (65,) for eid, _ in self.events[same[0]:end]):
                raise FlpError('empty score header has unsupported existing events')
            self.events.insert(same[0]+1, (224, encoded))
            return
        score = [] if encoded is None else [(224, encoded)]
        higher = [k for k, slot in starts if slot > number]
        if higher:
            self.events[min(higher):min(higher)] = [(65, struct.pack('<H', number))] + score
            return
        last_224 = [k for k, (eid, _) in enumerate(self.events[:first_64]) if eid == 224]
        if last_224:
            at = last_224[-1] + 1
        else:
            pre = [k for k in range(first_64) if self.events[k][0] == 226]
            at = pre[0] if pre else first_64
        block = [(65, struct.pack("<H", number))] + score
        self.events[at:at] = block

    def delete_pattern(self, pattern: int, *, expected_name: str,
                       remove_clips: bool = False, remove_automation: bool = False) -> dict:
        """Delete one pattern WITHOUT renumbering any other pattern (FL allows gaps in pattern numbers).

        Removes only:
          * the pattern's score block before the first event 64 (event 65 and its contiguous 223/224 events,
            preserving trailing project events such as 226/227);
          * the pattern's property block after the first event 64 (event 65 through closing event 253 inclusive);
          * playlist clips referencing ``pattern`` (only when ``remove_clips=True``);
          * updates event 67 (current pattern) only when it pointed to ``pattern``.

        Refuses missing patterns, deleting the last remaining pattern, name mismatches, unexpected events inside
        the score or property block, recorded automation (223) without ``remove_automation=True``, and playlist
        clips without ``remove_clips=True``. Raises ``FlpError`` before mutating anything.
        """
        if type(pattern) is not int or not 1 <= pattern <= 999:
            raise FlpError('pattern number must be an integer within 1..999')
        if not isinstance(expected_name, str):
            raise FlpError('expected_name must be text ("" for an unnamed pattern)')
        if not isinstance(remove_clips, bool) or not isinstance(remove_automation, bool):
            raise FlpError('remove_clips and remove_automation must be booleans')
        all_patterns = self.patterns()
        if pattern not in all_patterns:
            raise FlpError(f'pattern {pattern} does not exist')
        remaining = sorted(n for n in all_patterns if n != pattern)
        if not remaining:
            raise FlpError('cannot delete the last remaining pattern in the project')
        actual_name = self.pattern_names().get(pattern, '')
        if actual_name != expected_name:
            raise FlpError(f'pattern {pattern} is named {actual_name!r}, expected {expected_name!r}')
        # Score block (before first event 64): remove 65 + contiguous 223/224 only; never touch 226/227.
        first_64 = next((k for k, (eid, _) in enumerate(self.events) if eid == 64), len(self.events))
        score_starts = [(k, struct.unpack('<H', v)[0]) for k, (eid, v) in enumerate(self.events[:first_64]) if eid == 65]
        matched_scores = [i for i, (_k, num) in enumerate(score_starts) if num == pattern]
        if len(matched_scores) > 1:
            raise FlpError(f'pattern {pattern} has {len(matched_scores)} score blocks; refusing ambiguous delete')
        score_span: tuple[int, int] | None = None
        removed_notes = 0
        removed_auto = 0
        if matched_scores:
            idx = matched_scores[0]
            s_start = score_starts[idx][0]
            limit = score_starts[idx + 1][0] if idx + 1 < len(score_starts) else first_64
            k = s_start + 1
            while k < limit and self.events[k][0] in PATTERN_SCORE_EVENTS:
                eid, val = self.events[k]
                if eid == 224:
                    if len(val) % NOTE_SIZE:
                        raise FlpError(f'pattern {pattern} note block is not a whole number of note records')
                    removed_notes += len(val) // NOTE_SIZE
                elif eid == AUTOMATION_EVENT:
                    removed_auto += len(self._automation_records(val, eid))
                k += 1
            if idx + 1 < len(score_starts) and k != limit:
                extra_ids = [eid for eid, _ in self.events[k:limit]]
                raise FlpError(f'pattern {pattern} score block contains unexpected event(s) {extra_ids}')
            if removed_auto and not remove_automation:
                raise FlpError(f'pattern {pattern} contains {removed_auto} recorded automation event(s) (223); '
                               'pass remove_automation=true to remove them')
            score_span = (s_start, k)
        # Property block (after first event 64): remove 65 through closing 253 inclusive.
        prop_matches = [(b, e) for b, e, num in self._pattern_blocks() if num == pattern]
        if len(prop_matches) > 1:
            raise FlpError(f'pattern {pattern} has {len(prop_matches)} property blocks; refusing ambiguous delete')
        prop_span: tuple[int, int] | None = None
        if prop_matches:
            p_start, p_limit = prop_matches[0]
            end_253 = next((k for k in range(p_start + 1, p_limit)
                            if self.events[k][0] == PATTERN_PROPERTY_END_EVENT), None)
            if end_253 is None:
                raise FlpError(f'pattern {pattern} property block has no closing event {PATTERN_PROPERTY_END_EVENT}')
            p_end = end_253 + 1
            unknown_prop = sorted({eid for eid, _ in self.events[p_start + 1:p_end]
                                   if eid not in PATTERN_PROPERTY_ALLOWED_EVENTS})
            if unknown_prop:
                raise FlpError(f'pattern {pattern} property block contains unsupported event(s) {unknown_prop}')
            prop_span = (p_start, p_end)
        # Playlist clips (event 233): refuse unless remove_clips=True.
        items = self.playlist()
        removed_clips = [item for item in items if item.pattern == pattern]
        if removed_clips and not remove_clips:
            raise FlpError(f'pattern {pattern} is used by {len(removed_clips)} playlist clip(s); '
                           'pass remove_clips=true to remove them')
        # Current/selected pattern (event 67).
        ev67_idxs = [k for k, (eid, _) in enumerate(self.events) if eid == PATTERN_CURRENT_EVENT]
        if len(ev67_idxs) > 1:
            raise FlpError(f'expected at most one event {PATTERN_CURRENT_EVENT}, found {len(ev67_idxs)}')
        new_current: int | None = None
        if ev67_idxs:
            raw_67 = self.events[ev67_idxs[0]][1]
            if len(raw_67) != 2:
                raise FlpError(f'event {PATTERN_CURRENT_EVENT} must carry 2 bytes')
            if struct.unpack('<H', raw_67)[0] == pattern:
                new_current = max((n for n in remaining if n < pattern), default=min(remaining))
        # All preconditions passed: mutate without renumbering any other pattern.
        if removed_clips:
            self.set_playlist([item for item in items if item.pattern != pattern])
        if new_current is not None:
            self.events[ev67_idxs[0]] = (PATTERN_CURRENT_EVENT, struct.pack('<H', new_current))
        spans = [span for span in (score_span, prop_span) if span is not None]
        for start, end in sorted(spans, key=lambda pair: pair[0], reverse=True):
            del self.events[start:end]
        return {
            'pattern': pattern,
            'name': actual_name,
            'renumbered': False,
            'score_block_removed': score_span is not None,
            'property_block_removed': prop_span is not None,
            'removed_notes': removed_notes,
            'removed_clips': len(removed_clips),
            'removed_automation_events': removed_auto,
            'current_pattern_changed_to': new_current,
        }

    def clear_pattern(
        self,
        pattern: int,
        *,
        expected_name: str,
        expected_note_count: int,
        channel: int | None = None,
        expected_channel_name: str | None = None,
        remove_automation: bool = False,
    ) -> dict:
        """Clear notes of one pattern (all channels or a single channel), keeping number, name and playlist clips.

        Preserves the pattern's ``(65, <pattern>)`` score header, its property block (name/length/colour),
        current-pattern event ``67``, and all playlist clips (``233``). In single-channel mode, other channels'
        24-byte note records remain byte-for-byte identical. Refuses missing patterns/channels, name mismatches,
        stale ``expected_note_count``, duplicate score blocks, unexpected score events, and, when the whole pattern
        is cleared, recorded automation (``223``) unless ``remove_automation=True``. Clearing one channel never
        touches recorded automation (it may belong to other channels or the mixer). Raises ``FlpError`` before mutating anything.
        """
        if type(pattern) is not int or not 1 <= pattern <= 999:
            raise FlpError('pattern number must be an integer within 1..999')
        if not isinstance(expected_name, str):
            raise FlpError('expected_name must be text ("" for an unnamed pattern)')
        if type(expected_note_count) is not int or expected_note_count < 0:
            raise FlpError('expected_note_count must be a non-negative integer')
        if not isinstance(remove_automation, bool):
            raise FlpError('remove_automation must be a boolean')
        if expected_channel_name is not None and channel is None:
            raise FlpError('expected_channel_name requires channel')
        if remove_automation and channel is not None:
            raise FlpError('remove_automation works only for a whole pattern: recorded automation is not split by channel')
        info = self.channel_info()
        if channel is not None:
            if type(channel) is not int or channel not in info:
                raise FlpError(f'channel {channel!r} does not exist')
            if expected_channel_name is not None:
                if not isinstance(expected_channel_name, str):
                    raise FlpError('expected_channel_name must be text ("" for an unnamed channel)')
                ch_name = info[channel].get('name', '')
                if ch_name != expected_channel_name:
                    raise FlpError(f'channel {channel} is named {ch_name!r}, expected {expected_channel_name!r}')
        all_patterns = self.patterns()
        if pattern not in all_patterns:
            raise FlpError(f'pattern {pattern} does not exist')
        actual_name = self.pattern_names().get(pattern, '')
        if actual_name != expected_name:
            raise FlpError(f'pattern {pattern} is named {actual_name!r}, expected {expected_name!r}')

        first_64 = next((k for k, (eid, _) in enumerate(self.events) if eid == 64), len(self.events))
        score_starts = [(k, struct.unpack('<H', v)[0]) for k, (eid, v) in enumerate(self.events[:first_64]) if eid == 65]
        matched_scores = [i for i, (_k, num) in enumerate(score_starts) if num == pattern]
        if len(matched_scores) > 1:
            raise FlpError(f'pattern {pattern} has {len(matched_scores)} score blocks; refusing ambiguous clear')

        total_notes = 0
        matching_notes = 0
        auto_count = 0
        sub_range: tuple[int, int] | None = None
        if matched_scores:
            idx = matched_scores[0]
            s_start = score_starts[idx][0]
            limit = score_starts[idx + 1][0] if idx + 1 < len(score_starts) else first_64
            k = s_start + 1
            while k < limit and self.events[k][0] in PATTERN_SCORE_EVENTS:
                eid, val = self.events[k]
                if eid == 224:
                    if len(val) % NOTE_SIZE:
                        raise FlpError(f'pattern {pattern} note block is not a whole number of note records')
                    for off in range(0, len(val), NOTE_SIZE):
                        total_notes += 1
                        if channel is not None and Note.decode(val[off:off + NOTE_SIZE]).channel == channel:
                            matching_notes += 1
                elif eid == AUTOMATION_EVENT:
                    auto_count += len(self._automation_records(val, eid))
                k += 1
            if idx + 1 < len(score_starts) and k != limit:
                extra_ids = [eid for eid, _ in self.events[k:limit]]
                raise FlpError(f'pattern {pattern} score block contains unexpected event(s) {extra_ids}')
            if any(eid in PATTERN_SCORE_EVENTS for eid, _ in self.events[k:limit]):
                raise FlpError(f'pattern {pattern} score block is interrupted by other events')
            sub_range = (s_start + 1, k)

        actual_count = matching_notes if channel is not None else total_notes
        if actual_count != expected_note_count:
            raise FlpError(
                f'stale expectation for pattern {pattern} note count: '
                f'expected {expected_note_count}, actual {actual_count}'
            )
        if auto_count and channel is None and not remove_automation:
            raise FlpError(
                f'pattern {pattern} contains {auto_count} recorded automation event(s) (223); '
                'pass remove_automation=true to remove them'
            )

        if sub_range is not None:
            new_sub: list[tuple[int, bytes]] = []
            for eid, val in self.events[sub_range[0]:sub_range[1]]:
                if eid == AUTOMATION_EVENT:
                    if channel is not None:
                        new_sub.append((eid, val))
                    continue
                if eid == 224:
                    if channel is None:
                        continue
                    kept = [
                        val[off:off + NOTE_SIZE]
                        for off in range(0, len(val), NOTE_SIZE)
                        if Note.decode(val[off:off + NOTE_SIZE]).channel != channel
                    ]
                    if kept:
                        new_sub.append((224, b''.join(kept)))
            self.events[sub_range[0]:sub_range[1]] = new_sub

        try:
            clips_kept: int | None = sum(1 for item in self.playlist() if item.pattern == pattern)
        except FlpError:
            clips_kept = None
        return {
            'pattern': pattern,
            'name': actual_name,
            'channel': channel,
            'channel_name': None if channel is None else info[channel].get('name', ''),
            'removed_notes': actual_count,
            'remaining_notes': total_notes - actual_count,
            'removed_automation_events': auto_count if remove_automation else 0,
            'clips_kept': clips_kept,
        }

    def delete_channels(self, targets: list[dict]) -> dict:
        """Delete one or more channels and renumber every surviving channel index 0..M-1.

        Each target is ``{channel, expected_name, remove_notes?, remove_clips?, remove_automation?, remove_from_layer?}``.
        Refuses deleting a Layer channel itself (type 3), event 94 in a non-Layer channel (or length != 2),
        out-of-range/self Layer child references, deleting a child of a surviving Layer unless
        ``remove_from_layer=True``, non-zero ``src_id`` or malformed event 227 links,
        unrecognized automation clips, event 238 Instrument Track channel links (or non-70B 238),
        channel-targeted event 226 remote links, any out-of-range channel reference, non-property events
        between channel blocks, and deleting the last channel. Runs a mandatory round-trip post-check
        confirming all surviving channels, Layers, plugin states, notes, and playlist clips match after renumbering.
        """
        if not isinstance(targets, list) or not targets:
            raise FlpError('targets must be a non-empty list')
        blocks = self._channel_blocks()
        if not blocks:
            raise FlpError('project has no channel blocks')
        indexes = sorted(b[0] for b in blocks)
        n_ch = len(indexes)
        if indexes != list(range(n_ch)) or n_ch != self.channels:
            raise FlpError('channel indexes are not 0..N-1 or the header count disagrees with the blocks')
        spans = {i: self._channel_span(i) for i in indexes}
        info = self.channel_info()
        # Validate target list.
        to_delete: dict[int, dict] = {}
        for entry in targets:
            if not isinstance(entry, dict):
                raise FlpError('each delete_channels target must be an object')
            ch = entry.get('channel')
            exp_name = entry.get('expected_name')
            if type(ch) is not int or not 0 <= ch < n_ch:
                raise FlpError(f'channel {ch!r} is out of range 0..{n_ch - 1}')
            if ch in to_delete:
                raise FlpError(f'channel {ch} appears twice in delete_channels')
            if not isinstance(exp_name, str):
                raise FlpError(f'channel {ch}: expected_name must be text')
            for flag in ('remove_notes', 'remove_clips', 'remove_automation', 'remove_from_layer'):
                if flag in entry and not isinstance(entry[flag], bool):
                    raise FlpError(f'channel {ch}: {flag} must be boolean')
            actual_name = info.get(ch, {}).get('name', '')
            if actual_name != exp_name:
                raise FlpError(f'channel {ch} is named {actual_name!r}, expected {exp_name!r}')
            to_delete[ch] = {
                'channel': ch,
                'name': actual_name,
                'remove_notes': bool(entry.get('remove_notes', False)),
                'remove_clips': bool(entry.get('remove_clips', False)),
                'remove_automation': bool(entry.get('remove_automation', False)),
                'remove_from_layer': bool(entry.get('remove_from_layer', False)),
            }
        if len(to_delete) >= n_ch:
            raise FlpError('cannot delete all channels; at least one channel must remain')
        # Layer handling: refuse deleting a Layer itself, refuse event 94 on non-Layers or malformed 94,
        # and refuse deleting a child of a surviving Layer unless remove_from_layer=True.
        inside = {k for s, e in spans.values() for k in range(s, e)}
        if any(eid == LAYER_CHILD_EVENT and k not in inside for k, (eid, _) in enumerate(self.events)):
            raise FlpError(f'event {LAYER_CHILD_EVENT} outside the channel blocks; deletion refused')
        layer_children_before: dict[int, list[int]] = {}
        for ch in indexes:
            s, e = spans[ch]
            is_layer = info.get(ch, {}).get('type') == LAYER_CHANNEL_TYPE
            if is_layer and ch in to_delete:
                raise FlpError(f'channel {ch} is a Layer channel (type {LAYER_CHANNEL_TYPE}); deleting a Layer channel is refused')
            kids: list[int] = []
            for eid, val in self.events[s:e]:
                if eid != LAYER_CHILD_EVENT:
                    continue
                if not is_layer:
                    raise FlpError(f'channel {ch} carries event {LAYER_CHILD_EVENT} (Layer reference); deletion refused')
                if len(val) != 2:
                    raise FlpError(f'Layer channel {ch} event {LAYER_CHILD_EVENT} has unsupported length {len(val)}')
                child_idx = struct.unpack('<H', val)[0]
                if child_idx >= n_ch:
                    raise FlpError(f'Layer channel {ch} references out-of-range child channel {child_idx}')
                if child_idx == ch:
                    raise FlpError(f'Layer channel {ch} references itself in event {LAYER_CHILD_EVENT}')
                if child_idx in to_delete and not to_delete[child_idx]['remove_from_layer']:
                    raise FlpError(
                        f'channel {child_idx} is a child of Layer channel {ch}; '
                        'pass remove_from_layer=true to remove it from the Layer'
                    )
                kids.append(child_idx)
            if is_layer:
                layer_children_before[ch] = kids
        # Check between-channel gaps: only valid pattern property blocks (65 ... 253) are allowed.
        ordered_blocks = sorted(((spans[i][0], spans[i][1], i) for i in indexes), key=lambda x: x[0])
        if [x[2] for x in ordered_blocks] != indexes:
            raise FlpError('channel blocks are not stored in index order 0..N-1')
        relocated_props: list[tuple[int, list[tuple[int, bytes]]]] = []
        gap_spans_to_drop: set[tuple[int, int]] = set()
        for pos in range(n_ch - 1):
            g_start = ordered_blocks[pos][1]
            g_end = ordered_blocks[pos + 1][0]
            if g_start == g_end:
                continue
            gap_events = self.events[g_start:g_end]
            k = 0
            parsed_props: list[tuple[int, list[tuple[int, bytes]]]] = []
            while k < len(gap_events):
                if gap_events[k][0] != 65 or len(gap_events[k][1]) != 2:
                    raise FlpError(f'unexpected event {gap_events[k][0]} between channel blocks {pos} and {pos + 1}')
                pnum = struct.unpack('<H', gap_events[k][1])[0]
                end_253 = next((j for j in range(k + 1, len(gap_events))
                                if gap_events[j][0] == PATTERN_PROPERTY_END_EVENT), None)
                if end_253 is None:
                    raise FlpError(f'pattern {pnum} property block between channels has no closing event 253')
                bad = sorted({eid for eid, _ in gap_events[k + 1:end_253 + 1]
                              if eid not in PATTERN_PROPERTY_ALLOWED_EVENTS})
                if bad:
                    raise FlpError(f'pattern {pnum} property block contains unsupported event(s) {bad}')
                parsed_props.append((pnum, list(gap_events[k:end_253 + 1])))
                k = end_253 + 1
            if pos in to_delete:
                relocated_props.extend(parsed_props)
                gap_spans_to_drop.add((g_start, g_end))
        # Refuse event 227 with src_id != 0, unexpected length, or zero control_id.
        for eid, val in self.events:
            if eid == AUTOMATION_LINK_EVENT:
                if len(val) != AUTOMATION_LINK_SIZE:
                    raise FlpError(f'event {AUTOMATION_LINK_EVENT} has unexpected length {len(val)}')
                _flags, ch_idx, src_id, cid, _u12, _u16 = struct.unpack('<HHIIII', val)
                if src_id != 0:
                    raise FlpError(f'event {AUTOMATION_LINK_EVENT} has non-zero src_id {src_id:#x}; '
                                   'cannot safely renumber internal controller links')
                if cid == 0:
                    raise FlpError(f'event {AUTOMATION_LINK_EVENT} for channel {ch_idx} has zero control_id')
                if ch_idx >= n_ch:
                    raise FlpError(f'event {AUTOMATION_LINK_EVENT} references out-of-range channel {ch_idx}')
                if ch_idx in to_delete and not to_delete[ch_idx]['remove_automation']:
                    raise FlpError(f'channel {ch_idx} is linked by event {AUTOMATION_LINK_EVENT}; '
                                   'pass remove_automation=true to remove it')
                if (cid >> 16) < 0x1000:
                    hi = cid >> 16
                    if hi >= n_ch:
                        raise FlpError(f'event {AUTOMATION_LINK_EVENT} control_id {cid:#x} is out of range')
                    if hi in to_delete and not to_delete[hi]['remove_automation']:
                        raise FlpError(f'channel {hi} is targeted by event {AUTOMATION_LINK_EVENT}; '
                                       'pass remove_automation=true to remove it')
        _links, unrec = self.automation_links()
        if unrec:
            raise FlpError('project has automation clip(s) with unrecognized target: ' + '; '.join(unrec))
        # Refuse event 238 Instrument Track channel links or unsupported 238 layout.
        for eid, val in self.events:
            if eid != PLAYLIST_TRACK_EVENT:
                continue
            if len(val) != PLAYLIST_TRACK_MODERN_SIZE:
                raise FlpError(f'event {PLAYLIST_TRACK_EVENT} has unsupported length {len(val)} '
                               f'(expected {PLAYLIST_TRACK_MODERN_SIZE}); cannot verify channel links')
            _mode, _ins, ch_link = struct.unpack_from('<Iii', val, 49)
            if ch_link != -1:
                raise FlpError(f'playlist track links to channel {ch_link}; refusing to renumber instrument track links')
        # Refuse event 226 remote control links targeting a channel (or malformed 226).
        for eid, val in self.events:
            if eid != REMOTE_LINK_EVENT:
                continue
            if len(val) != REMOTE_LINK_SIZE:
                raise FlpError(f'event {REMOTE_LINK_EVENT} has unsupported length {len(val)} '
                               f'(expected {REMOTE_LINK_SIZE})')
            cid = struct.unpack_from('<I', val, 8)[0]
            # 0 may be the volume of channel 0: it stays right unless that channel goes
            if (cid != 0 or 0 in to_delete) and ((cid >> 16) & 0xFFFF) < n_ch:
                raise FlpError(f'event {REMOTE_LINK_EVENT} remote link references channel {(cid >> 16) & 0xFFFF} '
                               f'(control_id={cid:#x}); refusing to renumber')
        # Check automation events 216 and 223 for out-of-range or deleted-channel control IDs.
        for eid, val in self.events:
            if eid not in (AUTOMATION_INITIAL_EVENT, AUTOMATION_EVENT):
                continue
            for _tick, cid, _v in self._automation_records(val, eid):
                # 0 is the volume of channel 0 in a recording (223); in 216 it may be FL's default record
                if (cid != 0 or eid == AUTOMATION_EVENT) and (cid >> 16) < 0x1000:
                    hi = cid >> 16
                    if hi >= n_ch:
                        raise FlpError(f'event {eid} has out-of-range channel control_id {cid:#x}')
                    if hi in to_delete and not to_delete[hi]['remove_automation']:
                        raise FlpError(f'channel {hi} has automation in event {eid}; '
                                       'pass remove_automation=true to remove it')
        # Check pattern notes (224).
        for pat_num, notes in self.patterns().items():
            for note in notes:
                if note.channel >= n_ch:
                    raise FlpError(f'pattern {pat_num} has note targeting out-of-range channel {note.channel}')
                if note.channel in to_delete and not to_delete[note.channel]['remove_notes']:
                    raise FlpError(f'channel {note.channel} has note(s) in pattern {pat_num}; '
                                   'pass remove_notes=true to remove them')
        # Check playlist clips (233).
        items = self.playlist()
        for item in items:
            if item.channel is not None:
                if item.channel >= n_ch:
                    raise FlpError(f'playlist clip references out-of-range channel {item.channel}')
                if item.channel in to_delete and not to_delete[item.channel]['remove_clips']:
                    raise FlpError(f'channel {item.channel} is used by playlist clip(s); '
                                   'pass remove_clips=true to remove them')
        # Build remap and pre-mutation snapshot for mandatory post-check.
        kept = [i for i in indexes if i not in to_delete]
        old_to_new = {old: new for new, old in enumerate(kept)}
        expected_channels = {
            old_to_new[i]: {k: v for k, v in info[i].items() if k != 'index'}
            for i in kept
        }
        expected_plugin_states = {
            str(old_to_new[i]): [
                hashlib.sha256(v).hexdigest()
                for eid, v in self.events[spans[i][0]:spans[i][1]]
                if eid == 213
            ]
            for i in kept
        }
        expected_notes: dict[int, list[bytes]] = {}
        for pat_num, notes in self.patterns().items():
            remapped: list[bytes] = []
            for note in notes:
                if note.channel in to_delete:
                    continue
                raw = bytearray(note.encode())
                struct.pack_into('<H', raw, 6, old_to_new[note.channel])
                remapped.append(bytes(raw))
            expected_notes[pat_num] = sorted(remapped)
        expected_clips = []
        for item in items:
            if item.channel is not None and item.channel in to_delete:
                continue
            new_ch = old_to_new[item.channel] if item.channel is not None else None
            expected_clips.append((
                item.position, item.length, item.track, item.pattern, new_ch,
                item.start_offset, item.end_offset,
                item.template[14:24].hex(), item.template[36:].hex(),
            ))
        expected_layer_children = {
            old_to_new[ch]: [old_to_new[c] for c in kids if c not in to_delete]
            for ch, kids in layer_children_before.items()
        }
        orig_events = list(self.events)
        orig_channels = self.channels
        # Determine indices to skip / insert relocated property blocks.
        skip_ranges = {spans[ch] for ch in to_delete} | gap_spans_to_drop
        new_ch0_end = spans[kept[0]][1]
        in_skip = [False] * len(self.events)
        for rs, re in skip_ranges:
            for k in range(rs, re):
                in_skip[k] = True
        removed_notes = 0
        removed_clips = 0
        removed_auto = 0
        removed_layer_refs = 0
        renumbered_layer_refs = 0
        new_events: list[tuple[int, bytes]] = []
        for k, (eid, val) in enumerate(self.events):
            if in_skip[k]:
                continue
            if eid == 64:
                old_ch = struct.unpack('<H', val)[0]
                new_events.append((64, struct.pack('<H', old_to_new[old_ch])))
            elif eid == LAYER_CHILD_EVENT:
                old_child = struct.unpack('<H', val)[0]
                if old_child in to_delete:
                    removed_layer_refs += 1
                    continue
                new_child = old_to_new[old_child]
                if new_child != old_child:
                    renumbered_layer_refs += 1
                new_events.append((LAYER_CHILD_EVENT, struct.pack('<H', new_child)))
            elif eid == 224:
                if len(val) % NOTE_SIZE:
                    raise FlpError('pattern note block is not a whole number of note records')
                kept_raw = bytearray()
                for off in range(0, len(val), NOTE_SIZE):
                    note_raw = bytearray(val[off:off + NOTE_SIZE])
                    ch = struct.unpack_from('<H', note_raw, 6)[0]
                    if ch in to_delete:
                        removed_notes += 1
                        continue
                    struct.pack_into('<H', note_raw, 6, old_to_new[ch])
                    kept_raw.extend(note_raw)
                if kept_raw:
                    new_events.append((224, bytes(kept_raw)))
            elif eid == 233:
                kept_items: list[PlaylistItem] = []
                for item in items:
                    if item.channel is not None and item.channel in to_delete:
                        removed_clips += 1
                        continue
                    if item.channel is not None:
                        kept_items.append(PlaylistItem(
                            item.position, item.length, item.track,
                            pattern=None, channel=old_to_new[item.channel],
                            start_offset=item.start_offset, end_offset=item.end_offset,
                            counter=item.counter, template=item.template,
                        ))
                    else:
                        kept_items.append(item)
                new_events.append((233, b''.join(it.encode() for it in kept_items)))
            elif eid == AUTOMATION_LINK_EVENT:
                flags, ch_idx, src_id, cid, u12, u16 = struct.unpack('<HHIIII', val)
                hi = cid >> 16
                cid_is_ch = cid != 0 and hi < 0x1000
                if ch_idx in to_delete or (cid_is_ch and hi in to_delete):
                    removed_auto += 1
                    continue
                new_cid = ((old_to_new[hi] << 16) | (cid & 0xFFFF)) if cid_is_ch else cid
                new_events.append((AUTOMATION_LINK_EVENT,
                                   struct.pack('<HHIIII', flags, old_to_new[ch_idx], src_id, new_cid, u12, u16)))
            elif eid in (AUTOMATION_INITIAL_EVENT, AUTOMATION_EVENT):
                kept_recs = bytearray()
                for tick, cid, rval in self._automation_records(val, eid):
                    hi = cid >> 16
                    cid_is_ch = (cid != 0 or eid == AUTOMATION_EVENT) and hi < 0x1000
                    if cid_is_ch and hi in to_delete:
                        removed_auto += 1
                        continue
                    new_cid = ((old_to_new[hi] << 16) | (cid & 0xFFFF)) if cid_is_ch else cid
                    kept_recs.extend(struct.pack('<III', tick, new_cid, rval))
                if eid == AUTOMATION_INITIAL_EVENT or kept_recs:
                    new_events.append((eid, bytes(kept_recs)))
            else:
                new_events.append((eid, val))
            if relocated_props and k == new_ch0_end - 1:
                for _pnum, p_evs in sorted(relocated_props, key=lambda pair: pair[0]):
                    new_events.extend(p_evs)
        self.events = new_events
        self.channels = len(kept)
        # Mandatory post-check after full round-trip parse.
        try:
            again = Project.parse(self.serialize())
            if again.channels != len(kept):
                raise FlpError(f'header channel count {again.channels} != {len(kept)}')
            again_blocks = again._channel_blocks()
            if [b[0] for b in again_blocks] != list(range(len(kept))):
                raise FlpError('surviving channel indexes are not contiguous 0..M-1')
            again_info = {
                idx: {k: v for k, v in row.items() if k != 'index'}
                for idx, row in again.channel_info().items()
            }
            if again_info != expected_channels:
                raise FlpError('surviving channel metadata changed unexpectedly')
            again_plugin_states = {
                str(idx): [
                    hashlib.sha256(v).hexdigest()
                    for eid, v in again.events[s:e]
                    if eid == 213
                ]
                for idx, s, e in again_blocks
            }
            if again_plugin_states != expected_plugin_states:
                raise FlpError('surviving channel plugin state hash changed unexpectedly')
            again_notes = {
                pnum: sorted(n.encode() for n in rows)
                for pnum, rows in again.patterns().items()
            }
            if again_notes != expected_notes:
                raise FlpError('surviving pattern notes changed unexpectedly')
            again_clips = [
                (
                    it.position, it.length, it.track, it.pattern, it.channel,
                    it.start_offset, it.end_offset,
                    it.template[14:24].hex(), it.template[36:].hex(),
                )
                for it in again.playlist()
            ]
            if sorted(again_clips) != sorted(expected_clips):
                raise FlpError('surviving playlist clips changed unexpectedly')
            for new_ch, want_kids in expected_layer_children.items():
                if again.layer_children(new_ch) != want_kids:
                    raise FlpError(f'surviving Layer channel {new_ch} children changed unexpectedly')
            for idx, s, e in again_blocks:
                if idx not in expected_layer_children and any(eid == LAYER_CHILD_EVENT for eid, _ in again.events[s:e]):
                    raise FlpError(f'unexpected event {LAYER_CHILD_EVENT} in non-Layer channel {idx}')
        except FlpError as exc:
            self.events = orig_events
            self.channels = orig_channels
            raise FlpError(f'delete_channels post-check failed: {exc}') from exc
        return {
            'deleted': [{'channel': ch, 'name': to_delete[ch]['name']} for ch in sorted(to_delete)],
            'renumbered_map': {str(old): new for old, new in old_to_new.items() if old != new},
            'channels_before': n_ch,
            'channels_after': len(kept),
            'removed_notes': removed_notes,
            'removed_clips': removed_clips,
            'removed_automation_records': removed_auto,
            'removed_layer_refs': removed_layer_refs,
            'renumbered_layer_refs': renumbered_layer_refs,
            'post_check_ok': True,
        }

    def _playlist_index(self) -> int:
        found = [k for k, (eid, _) in enumerate(self.events) if eid == 233]
        if len(found) != 1:
            raise FlpError(f"expected one playlist event, found {len(found)}")
        return found[0]

    def playlist(self) -> list["PlaylistItem"]:
        raw = self.events[self._playlist_index()][1]
        if not raw:
            return []  # no records interpreted; does not authorize writing
        self._require_playlist_profile()
        if len(raw) % ITEM_SIZE:
            raise FlpError("playlist record size is not 88 bytes; unsupported FL version")
        return [PlaylistItem.decode(raw[k:k + ITEM_SIZE]) for k in range(0, len(raw), ITEM_SIZE)]

    def set_playlist(self, items: list["PlaylistItem"]) -> None:
        self._require_playlist_profile()
        self.playlist()  # refuse unrecognized existing records before changing anything
        idx = self._playlist_index()
        self.events[idx] = (233, b"".join(i.encode() for i in items))

    def _require_playlist_profile(self) -> None:
        versions = [value.rstrip(b'\x00').decode('ascii', 'replace')
                    for eid, value in self.events if eid == 199]
        if len(versions) != 1 or versions[0] not in PLAYLIST_PROFILE_VERSIONS:
            raise FlpError('unsupported Playlist layout: exact FL file version is not validated')


# An audio clip on the playlist with nothing changed (gain 1.0), the same in all FL 26.2 files and nearly all FL 26.1 ones.
AUDIO_ITEM_TEMPLATE = bytes(14) + bytes.fromhex(
    '00007800400040648080' + '00' * 12 + '000000000000000000000000000000000000803f0880000000000000000000000000f03f00000000ffffffff0000000000000000')

# The same for a pattern clip: the most common record in FL 26 files.
PATTERN_ITEM_TEMPLATE = AUDIO_ITEM_TEMPLATE[:56] + b'\x00\x00' + AUDIO_ITEM_TEMPLATE[58:]


CLIP_STRETCH_MODES = {'auto': 5, 'e3_generic': 1, 'e3_mono': 2, 'resample': 0}   # event 215, measured in renders of FL 26.2.3
SAMPLER_FLAGS = {'remove_dc': 1, 'reverse': 2, 'swap_stereo': 256}   # event 70
SAMPLER_BYTES = {'normalize': 80, 'invert_phase': 81}                # event 215
GLIDE_BITS = {'mono': 1, 'portamento': 2}                            # event 221, byte 8
GLIDE_SETTINGS = {'slide_time': (0, 1660), 'mono': None, 'portamento': None}   # slide_time in FL's raw units, default 500
SAMPLER_SETTINGS = {**{name: None for name in (*SAMPLER_FLAGS, *SAMPLER_BYTES)}, 'start': (0, 0.999), 'length': (0.001, 1),
                    'stretch_beats': (0, 1024), 'stretch_ratio': (0.25, 4), 'pitch_semitones': (-24, 24), 'stretch_mode': 'mode',
                    'loop': 'loop', 'loop_ping_pong': None, **GLIDE_SETTINGS}   # None = true or false
SAMPLER_LOOP_EVENT = 251
SAMPLER_LOOP_NONE = struct.pack('<IqqdiBiiH', 2, -1, 2 ** 63 - 1, -1.0, -1, 0, 2 ** 31 - 1, 2 ** 31 - 1, 0)   # as FL 26.2.3 writes it


def check_sampler_settings(settings: object) -> None:
    if not isinstance(settings, dict) or not settings or set(settings) - set(SAMPLER_SETTINGS):
        raise FlpError(f'sampler settings are any of {sorted(SAMPLER_SETTINGS)}')
    for name, value in settings.items():
        rule = SAMPLER_SETTINGS[name]
        if rule is None:
            if not isinstance(value, bool):
                raise FlpError(f'{name} must be true or false')
        elif rule == 'loop':
            if value not in ('off', 'file') and not (
                    isinstance(value, dict) and set(value) == {'start', 'end'} and all(type(v) is int for v in value.values())
                    and 0 <= value['start'] and value['start'] + 16 <= value['end'] < 2 ** 31):
                raise FlpError("loop is 'off', 'file' (the loop written in the WAV) or {start, end} in frames of the sample file, "
                               "at least 16 frames long")
        elif rule == 'mode':
            if not isinstance(value, str) or value not in CLIP_STRETCH_MODES:
                raise FlpError(f'stretch_mode must be one of {sorted(CLIP_STRETCH_MODES)}')
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not rule[0] <= value <= rule[1] \
                or (name == 'slide_time' and type(value) is not int):
            raise FlpError(f"{name} must be {'an integer' if name == 'slide_time' else 'a number'} within {rule[0]}..{rule[1]}")


def overlapping_clips(items: list) -> int:
    """How many clips start while an earlier clip of the same playlist track still runs."""
    ends: dict[int, int] = {}
    count = 0
    for item in sorted(items, key=lambda i: i.position):
        count += item.position < ends.get(item.track, 0)
        ends[item.track] = max(ends.get(item.track, 0), item.position + item.length)
    return count


MIXER_INPUT_EVENT = 154
PLAYLIST_TRACK_SIZE = 70
PLAYLIST_TRACK_OWN_COLOR = 43
PLAYLIST_TRACK_FIELDS = frozenset({'new_name', 'color', 'icon', 'height', 'enabled', 'grouped', 'mute_locked'})
CLIP_STRETCH_FIELDS = frozenset({'source_bpm', 'pitch_semitones', 'stretch_mode'})


def clip_stretch_values(entry: dict, sample_seconds: float, project_bpm: float) -> dict | None:
    """What event 215 holds for an audio clip that follows the project tempo; None when the clip plays as it is.

    ``rate`` = seconds of the sample used up in one second of the project. FL keeps the length of the WHOLE sample in beats
    (192 units each at 96 PPQ), so the clip also follows a later change of the project tempo."""
    if not CLIP_STRETCH_FIELDS & set(entry):
        return None
    source = entry.get('source_bpm', project_bpm)
    pitch, mode = entry.get('pitch_semitones', 0), entry.get('stretch_mode', 'auto')
    for label, value, low, high in (('source_bpm', source, 10, 999), ('pitch_semitones', pitch, -24, 24)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise FlpError(f'{label} must be a number within {low}..{high}')
    if not isinstance(mode, str) or mode not in CLIP_STRETCH_MODES:
        raise FlpError(f'stretch_mode must be one of {sorted(CLIP_STRETCH_MODES)}')
    if mode == 'resample' and pitch:
        raise FlpError('resample changes the pitch by itself; leave pitch_semitones out or choose another stretch_mode')
    rate = project_bpm / source
    if not 0.25 <= rate <= 4:
        raise FlpError(f'the sample would play {rate:.2f} times as fast; 0.25..4 is allowed')
    return {'rate': rate, 'units': sample_seconds * source / 60.0 * 192.0, 'cents': int(round(pitch * 100)), 'mode': CLIP_STRETCH_MODES[mode]}


def pack_clip_stretch(value: bytes, stretch: dict | None) -> bytes:
    """Event 215 with the stretch fields set (whole length, cents, no extra multiplier, mode)."""
    if stretch is None:
        return value
    if len(value) != 168:
        raise FlpError(f'event 215 has {len(value)} bytes, not 168')
    return value[:96] + struct.pack('<fiii', stretch['units'], stretch['cents'], 0, stretch['mode']) + value[112:]


def plugin_channel_events() -> list[tuple[int, bytes]]:
    """The mould of a plug-in channel; events 201, 212 and 213 are empty."""
    rows = json.loads((Path(__file__).resolve().parents[1] / 'data' / 'plugin_channel.json').read_text(encoding='utf-8'))
    return [(event, bytes.fromhex(value)) for event, value in rows['events']]


def _audio_channel_events() -> list[list]:
    return json.loads((Path(__file__).resolve().parents[1] / 'data' / 'audio_channel.json').read_text(encoding='utf-8'))['events']


@dataclass
class PlaylistItem:
    position: int
    length: int
    track: int
    pattern: int | None = None
    channel: int | None = None
    start_offset: float = -1.0
    end_offset: float = -1.0
    counter: int = 0
    template: bytes = b""

    @classmethod
    def decode(cls, raw: bytes) -> "PlaylistItem":
        if len(raw) != ITEM_SIZE:
            raise FlpError('Playlist item must contain exactly 88 bytes')
        pos, base, idx, length, rv = struct.unpack_from("<IHHIH", raw, 0)
        if base != PATTERN_BASE or rv > MAX_TRACK:
            raise FlpError('Playlist record marker or track is outside the validated layout')
        counter = struct.unpack_from("<I", raw, 32)[0]
        pattern = idx - base if idx >= base else None
        channel = idx if idx < base else None
        # Native FL26.1.7 fixture: pattern offsets are unsigned TICKS,
        # audio offsets are float milliseconds. FFFFFFFF means automatic.
        so, eo = struct.unpack_from("<II" if pattern is not None else "<ff", raw, 24)
        if pattern is not None:
            so = -1 if so == 0xFFFFFFFF else so
            eo = -1 if eo == 0xFFFFFFFF else eo
        elif raw[24:32] == b'\xff'*8:
            so = eo = -1.0
        return cls(pos, length, MAX_TRACK - rv, pattern, channel, so, eo, counter, bytes(raw))

    def encode(self) -> bytes:
        if (self.pattern is None) == (self.channel is None):
            raise FlpError("an item references exactly one pattern or one channel")
        if not 0 <= self.track <= MAX_TRACK:
            raise FlpError("track out of range")
        if len(self.template) != ITEM_SIZE:
            raise FlpError("item needs an 88-byte template from the same project")
        raw = bytearray(self.template)
        idx = PATTERN_BASE + self.pattern if self.pattern is not None else self.channel
        struct.pack_into("<IHHIH", raw, 0, self.position, PATTERN_BASE, idx,
                         self.length, MAX_TRACK - self.track)
        if self.pattern is not None:
            values = (self.start_offset, self.end_offset)
            if any(v != -1 and (not isinstance(v, (int, float)) or
                   not math.isfinite(v) or int(v) != v or not 0 <= v < 0xFFFFFFFF)
                   for v in values):
                raise FlpError('pattern offsets must be unsigned whole ticks or -1')
            struct.pack_into('<II', raw, 24, *(0xFFFFFFFF if v == -1 else int(v) for v in values))
        else:
            struct.pack_into("<ff", raw, 24, self.start_offset, self.end_offset)
        struct.pack_into("<I", raw, 32, self.counter)
        return bytes(raw)


NOTE_SIZE = 24


@dataclass
class Note:
    """One Piano Roll note (24 bytes in FL 2026, same layout as FL 20+).

    key is the MIDI note number (60 = C5 in FL naming); position/length in
    project ticks; velocity 0..128 (FL default 100); pan 0..128 (64 centre).
    """
    position: int
    length: int
    key: int
    channel: int
    velocity: int = 100
    pan: int = 64
    fine_pitch: int = 120
    release: int = 64
    flags: int = 0x4000
    group: int = 0
    midi_channel: int = 0
    mod_x: int = 128
    mod_y: int = 128
    unknown_byte: int = 0  # byte 17: preserve without assuming its semantics

    @classmethod
    def decode(cls, raw: bytes) -> "Note":
        pos, flags, ch, length, key, group, fine, _u, rel, mch, pan, vel, mx, my = \
            struct.unpack("<IHHIHHBBBBBBBB", raw)
        return cls(pos, length, key, ch, vel, pan, fine, rel, flags, group, mch, mx, my, _u)

    def encode(self) -> bytes:
        for name, lo, hi in (("key", 0, 131), ("velocity", 0, 128), ("pan", 0, 128),
                             ("unknown_byte", 0, 255)):
            if not lo <= getattr(self, name) <= hi:
                raise FlpError(f"note {name} out of range")
        if self.position < 0 or self.length < 0:
            raise FlpError("note position/length must be >= 0")
        return struct.pack("<IHHIHHBBBBBBBB", self.position, self.flags, self.channel, self.length,
                           self.key, self.group, self.fine_pitch, self.unknown_byte, self.release, self.midi_channel,
                           self.pan, self.velocity, self.mod_x, self.mod_y)


# What a request may say about a note besides start, length, key and velocity: field -> (lowest, highest, normal).
# FL's own files hold exactly these ranges (168 factory projects, 52638 notes).
NOTE_DETAILS = {"pan": (-64, 64, 0), "pitch_cents": (-1200, 1200, 0), "release": (0, 128, 64), "mod_x": (0, 255, 128),
                "mod_y": (0, 255, 128), "color": (0, 15, 0), "slide": (False, True, False),
                "porta": (False, True, False), "mute": (False, True, False)}
NOTE_FLAG_SLIDE = 0x0008
NOTE_PORTA, NOTE_MUTE = 0x10, 0x20   # bits of byte 19 above the colour (0..15); heard in renders of FL 26.2.3


def note_from_details(position: int, length: int, key: int, channel: int, velocity: int, fields: dict) -> Note:
    """A ``Note`` from request values; ``fields`` may hold any of ``NOTE_DETAILS`` (other keys are ignored)."""
    for name, (low, high, _normal) in NOTE_DETAILS.items():
        if name not in fields:
            continue
        value = fields[name]
        if isinstance(low, bool):
            if not isinstance(value, bool):
                raise FlpError(f"note {name} must be true or false")
        elif type(value) is not int or not low <= value <= high:
            raise FlpError(f"note {name} must be an integer within {low}..{high}")
    if fields.get("pitch_cents", 0) % 10:
        raise FlpError("note pitch_cents must be a multiple of 10 (FL stores steps of 10 cents)")
    return Note(position, length, key, channel, velocity=round(velocity * 128 / 127), pan=64 + fields.get("pan", 0),
                fine_pitch=120 + fields.get("pitch_cents", 0) // 10, release=fields.get("release", 64),
                flags=0x4000 | (NOTE_FLAG_SLIDE if fields.get("slide") else 0), midi_channel=fields.get("color", 0) | (NOTE_PORTA if fields.get("porta") else 0) | (NOTE_MUTE if fields.get("mute") else 0),
                mod_x=fields.get("mod_x", 128), mod_y=fields.get("mod_y", 128))


def note_details(note: Note) -> dict:
    """The ``NOTE_DETAILS`` of a note that differ from a normal note, in request units."""
    found = {"pan": note.pan - 64, "pitch_cents": (note.fine_pitch - 120) * 10, "release": note.release, "mod_x": note.mod_x,
             "mod_y": note.mod_y, "color": note.midi_channel & 15, "slide": bool(note.flags & NOTE_FLAG_SLIDE),
             "porta": bool(note.midi_channel & NOTE_PORTA), "mute": bool(note.midi_channel & NOTE_MUTE)}
    return {name: value for name, value in found.items() if value != NOTE_DETAILS[name][2]}


def note_is_writable(note: Note) -> bool:
    """Whether a request can hold everything this note carries."""
    return (note.key <= 127 and note.velocity > 0 and not note.flags & ~(0x4000 | NOTE_FLAG_SLIDE) and not note.midi_channel & ~(15 | NOTE_PORTA | NOTE_MUTE)
            and note.fine_pitch <= 240 and note.release <= 128)


def _i32(value: int) -> int:
    return value - 0x100000000 if value >= 0x80000000 else value


def _decode_flp_text(raw: bytes) -> str:
    """Decode FLP text event: UTF-16LE (FL 12+) when NUL-terminated pair, else single-byte Latin-1 (FL < 12)."""
    if len(raw) >= 2 and len(raw) % 2 == 0 and raw.endswith(b'\x00\x00'):
        return raw.decode('utf-16-le', 'replace').rstrip('\x00')
    return raw.rstrip(b'\x00').decode('latin-1', 'replace')


def _parse_wrapper_tlv(blob: bytes) -> dict[int, bytes]:
    records: dict[int, bytes] = {}
    if len(blob) < 4:
        return records
    pos = 4  # u32 wrapper state version
    while pos + 12 <= len(blob):
        kind, length = struct.unpack_from('<IQ', blob, pos)
        pos += 12
        if pos + length > len(blob):
            break
        records[kind] = blob[pos:pos + length]
        pos += length
    return records


def _tlv_text(raw: bytes | None) -> str | None:
    if not raw:
        return None
    text = raw.rstrip(b'\x00').decode('utf-8', 'replace').strip()
    return text or None


def _wrapped_plugin_name(events: list[tuple[int, bytes]]) -> str | None:
    """The wrapped plug-in's own name from the one wrapper state event, or None. Never returns the path."""
    states = [v for eid, v in events if eid == MIXER_FX_STATE_EVENT]
    return _tlv_text(_parse_wrapper_tlv(states[0]).get(54)) if len(states) == 1 else None


def plugin_identity(name_event: bytes, state: bytes) -> tuple:
    """Which plug-in a channel or slot holds: (name,) for FL's own ones; a wrapped one adds 'wrapped' and its class or
    id bytes, or its vendor and the name of its file when it has none."""
    wide = len(name_event) >= 4 and len(name_event) % 2 == 0 and name_event[-2:] == b'\x00\x00'
    name = name_event.decode('utf-16-le' if wide else 'latin-1', 'replace').rstrip('\x00')
    if name.casefold() != 'fruity wrapper':
        return (name,)
    tlv = _parse_wrapper_tlv(state)
    ident = tlv.get(52) or tlv.get(51)
    if not ident:
        ident = (_tlv_text(tlv.get(55)) or '').replace('/', '\\').rsplit('\\', 1)[-1].casefold()
        ident = ident and (_tlv_text(tlv.get(56)) or '', ident)
    return _tlv_text(tlv.get(54)) or 'unknown', 'wrapped', ident


def _validate_wrapper_slot(sub_events: list[tuple[int, bytes]], label: str, *, exists_fn=None) -> dict:
    """Check that a Fruity Wrapper slot points to an existing local plugin binary; never returns or leaks paths."""
    states = [v for eid, v in sub_events if eid == MIXER_FX_STATE_EVENT]
    if len(states) != 1:
        raise FlpError(f'{label}: expected one wrapper state event {MIXER_FX_STATE_EVENT}, found {len(states)}')
    tlv = _parse_wrapper_tlv(states[0])
    plugin_name = _tlv_text(tlv.get(54))
    vendor = _tlv_text(tlv.get(56))
    binary_path = _tlv_text(tlv.get(55))
    low = (binary_path or '').lower()
    if 52 in tlv or low.endswith('.vst3'):
        fmt = 'vst3'
    elif 51 in tlv or low.endswith(('.dll', '.vst')):
        fmt = 'vst2'
    else:
        fmt = 'wrapper'
    check = exists_fn if exists_fn is not None else (lambda p: Path(p).exists())
    if not binary_path or not low.endswith(_WRAPPER_EXTENSIONS) or not check(binary_path):
        raise FlpError(f'{label}: wrapped plugin {plugin_name or "unknown"!r} is not installed locally')
    out: dict = {
        'wrapped_plugin': plugin_name or 'unknown',
        'wrapped_format': fmt,
        'local_plugin_verified': True,
    }
    if vendor:
        out['wrapped_vendor'] = vendor
    return out


def mixer_slot_address(insert: int, fx_slot: int = 0) -> int:
    """Event 225 slot address for FL 24.2+ / 25 / 26 (handles inserts 0..125 and Current 501)."""
    return MIXER_SLOT_BASE + insert * 64 + fx_slot


def mixer_insert_name_matches(insert: int, actual: str, expected: str) -> bool:
    """Match an insert name from event 204 (accepting 'Master' for an unnamed insert 0)."""
    return expected == actual or (insert == 0 and actual == '' and expected == 'Master')


def mixer_automation_control_id(insert: int, prop: str = 'volume') -> int:
    """The control id FL uses for a mixer insert parameter (volume, pan, stereo_separation).

    ``midi.REC_Mixer_Vol (0x70001FC0) + property offset + (insert << 22)``; the bridge adds
    ``mixer.getTrackPluginId(insert, 0)``, which equals ``insert << 22`` (checked on insert 16: 0x74001FC0, and
    against event 225's slot encoding). Only the VOLUME id of insert 16 is proven by an FL-written automation file."""
    offsets = {'volume': 0, 'pan': 1, 'stereo_separation': 2}
    if prop not in offsets:
        raise FlpError(f'unknown mixer property {prop!r}')
    if type(insert) is not int or not 0 <= insert <= MIXER_INSERT_MAX:
        raise FlpError(f'insert must be an integer within 0..{MIXER_INSERT_MAX}')
    return AUTOMATION_MIXER_VOLUME_ID + offsets[prop] + (insert << 22)


def mixer_slot_mix_control_id(insert: int, slot: int) -> int:
    """The event 227 control id FL uses for a mixer FX slot's mix knob (``slot_word << 16 | 0x1F01``)."""
    if type(insert) is not int or not 0 <= insert <= MIXER_INSERT_MAX:
        raise FlpError(f'insert must be an integer within 0..{MIXER_INSERT_MAX}')
    if type(slot) is not int or not 0 <= slot < MIXER_FX_SLOT_COUNT_MAX:
        raise FlpError(f'slot must be an integer within 0..{MIXER_FX_SLOT_COUNT_MAX - 1}')
    return (mixer_slot_address(insert, slot) << 16) | (MIXER_PARAM_KIND << 8) | MIXER_FX_MIX_ID


def mixer_fx_param_control_id(insert: int, slot: int, param_index: int) -> int:
    """The event 227 control id FL uses for a mixer FX parameter 0..4095, FL native or wrapped.

    Encoded as ``(mixer_slot_address(insert, slot) << 16) | (0x8000 + param_index)``, matching
    FL 26.2.3.5893 (``0x7140812c`` = insert 5 slot 0 param 300) and shipped FL demos (ZgeViz 512..814).
    """
    if type(insert) is not int or not 0 <= insert <= MIXER_INSERT_MAX:
        raise FlpError(f'insert must be an integer within 0..{MIXER_INSERT_MAX}')
    if type(slot) is not int or not 0 <= slot < MIXER_FX_SLOT_COUNT_MAX:
        raise FlpError(f'slot must be an integer within 0..{MIXER_FX_SLOT_COUNT_MAX - 1}')
    if type(param_index) is not int or not 0 <= param_index <= MIXER_FX_PARAM_MAX:
        raise FlpError(f'param_index must be an integer within 0..{MIXER_FX_PARAM_MAX}')
    return (mixer_slot_address(insert, slot) << 16) | (0x8000 + param_index)


def channel_plugin_param_control_id(channel: int, param_index: int) -> int:
    """The event 227 control id FL uses for a generator plug-in parameter (0..4095, FL native or wrapped)."""
    if type(channel) is not int or not 0 <= channel < 0x1000:
        raise FlpError(f'channel must be an integer within 0..{0xFFF}')
    if type(param_index) is not int or not 0 <= param_index <= CHANNEL_PLUGIN_PARAM_MAX:
        raise FlpError(f'param_index must be an integer within 0..{CHANNEL_PLUGIN_PARAM_MAX}')
    return (channel << 16) | (0x8000 + param_index)


def mixer_volume_automation_raw(normalised: float) -> int:
    """Automation value of an insert volume: round(normalised * 16000) (0.8 -> 12800 and 0.5 -> 8000 are FL-written)."""
    if isinstance(normalised, bool) or not isinstance(normalised, (int, float)) or not 0.0 <= normalised <= 1.0:
        raise FlpError('automation volume must be a number within 0..1')
    return round(normalised * AUTOMATION_VOLUME_SCALE)


def _read_vlq(data: bytes, p: int, end: int) -> tuple[int, int]:
    """Read a Standard MIDI File variable-length quantity (at most 4 bytes) within ``data[p:end]``."""
    value = 0
    for _ in range(4):
        if p >= end:
            raise FlpError("truncated MIDI variable-length quantity")
        b = data[p]
        p += 1
        value = (value << 7) | (b & 0x7F)
        if not (b & 0x80):
            return value, p
    raise FlpError("MIDI variable-length quantity exceeds 4 bytes")


def skip_foreign_midi_chunks(data: bytes, offset: int) -> int:
    """Offset of the next MTrk chunk: the MIDI file format tells readers to skip chunk types they do not know."""
    while offset + 8 <= len(data) and data[offset:offset + 4] != b"MTrk":
        kind = data[offset:offset + 4]
        end = offset + 8 + struct.unpack(">I", data[offset + 4:offset + 8])[0]
        if end > len(data) or kind == b"MThd" or not all(32 <= c < 127 for c in kind):
            break
        offset = end
    return offset


def read_midi_notes_with_warnings(data: bytes, target_ppq: int, track: int | None = None,
                                  midi_channel: int | None = None) -> tuple[list[dict], list[str]]:
    """Standard MIDI File reader returning ``(notes, warnings)``.

    Positions and lengths are scaled to ``target_ppq`` ticks; velocities stay on the 0..127 MIDI scale.
    Supports formats 0 and 1 (and tracks of format 2), running status, note-off and note-on vel 0.
    Recovers non-standard files that reuse running status immediately after a Meta event, recording a warning.
    """
    if len(data) < 14 or data[:4] != b"MThd":
        raise FlpError("not a MIDI file")
    hl = struct.unpack(">I", data[4:8])[0]
    if hl < 6 or 8 + hl > len(data):
        raise FlpError("truncated MIDI header chunk")
    fmt, ntrk, div = struct.unpack(">HHH", data[8:14])
    if div & 0x8000:
        raise FlpError("SMPTE-timed MIDI files are not supported")
    if div == 0:
        raise FlpError("MIDI division must be positive")
    o = 8 + hl
    notes: list[dict] = []
    warnings: list[str] = []
    for t in range(ntrk):
        o = skip_foreign_midi_chunks(data, o)
        if o + 8 > len(data) or data[o:o + 4] != b"MTrk":
            raise FlpError("bad MIDI track chunk")
        ln = struct.unpack(">I", data[o + 4:o + 8])[0]
        p, end = o + 8, o + 8 + ln
        if end > len(data):
            raise FlpError("truncated MIDI track chunk")
        o = end
        if track is not None and t != track:
            continue
        now, status, last_channel_status, meta_cancelled, warned_meta = 0, 0, 0, False, False
        open_: dict[tuple[int, int], list[tuple[int, int]]] = {}
        while p < end:
            delta, p = _read_vlq(data, p, end)
            now += delta
            if p >= end:
                raise FlpError("truncated MIDI event")
            b = data[p]
            if b & 0x80:
                if b >= 0xF0:
                    p += 1
                    if b == 0xFF:
                        status = 0
                        meta_cancelled = True
                        if p >= end:
                            raise FlpError("truncated MIDI meta event")
                        p += 1  # meta type
                        ml, p = _read_vlq(data, p, end)
                        if p + ml > end:
                            raise FlpError("truncated MIDI meta payload")
                        p += ml
                        continue
                    if b in (0xF0, 0xF7):
                        status = 0
                        last_channel_status = 0
                        meta_cancelled = False
                        ml, p = _read_vlq(data, p, end)
                        if p + ml > end:
                            raise FlpError("truncated MIDI sysex payload")
                        p += ml
                        continue
                    if b in (0xF1, 0xF3):
                        status = 0
                        last_channel_status = 0
                        meta_cancelled = False
                        if p + 1 > end:
                            raise FlpError("truncated MIDI system common event")
                        p += 1
                        continue
                    if b == 0xF2:
                        status = 0
                        last_channel_status = 0
                        meta_cancelled = False
                        if p + 2 > end:
                            raise FlpError("truncated MIDI system common event")
                        p += 2
                        continue
                    if b in (0xF4, 0xF5, 0xF6):
                        status = 0
                        last_channel_status = 0
                        meta_cancelled = False
                        continue
                    # 0xF8..0xFE System Real-Time: 0 data bytes, preserves running status.
                    continue
                status = last_channel_status = b
                meta_cancelled = False
                p += 1
            elif status == 0:
                if meta_cancelled and last_channel_status:
                    status = last_channel_status
                    meta_cancelled = False
                    if not warned_meta:
                        warnings.append(
                            f"track {t}: running status reused after a Meta event (non-standard SMF; recovered)"
                        )
                        warned_meta = True
                else:
                    raise FlpError("MIDI data byte without running status")
            kind, ch = status & 0xF0, status & 0x0F
            nbytes = 1 if kind in (0xC0, 0xD0) else 2
            if p + nbytes > end:
                raise FlpError("truncated MIDI channel event")
            args = data[p:p + nbytes]
            p += nbytes
            if midi_channel is not None and ch != midi_channel:
                continue
            if kind == 0x90 and args[1] > 0:
                open_.setdefault((ch, args[0]), []).append((now, args[1]))
            elif kind == 0x80 or (kind == 0x90 and args[1] == 0):
                stack = open_.get((ch, args[0]))
                if stack:
                    start, vel = stack.pop(0)
                    notes.append({"position": round(start * target_ppq / div),
                                  "length": max(1, round((now - start) * target_ppq / div)),
                                  "key": args[0], "velocity": vel, "channel": ch, "track": t})
    notes.sort(key=lambda n: (n["position"], n["key"]))
    return notes, warnings


def read_midi_notes(data: bytes, target_ppq: int, track: int | None = None,
                    midi_channel: int | None = None) -> list[dict]:
    """Minimal Standard MIDI File reader: returns notes as dicts with
    position/length in target PPQ ticks, key and velocity (0..127 MIDI scale).
    Supports formats 0 and 1, running status, note-off and note-on vel 0."""
    raw_notes, _ = read_midi_notes_with_warnings(data, target_ppq, track, midi_channel)
    return [{k: n[k] for k in ("position", "length", "key", "velocity")} for n in raw_notes]


def ticks_to_ms(ticks: int, ppq: int, bpm: float) -> float:
    return ticks / ppq * 60000.0 / bpm
