"""Minimal FL Studio 2026 project (.flp) reader/writer for arrangement building.

Evidence base (Claude, 2026-10-18): five FL 26.1.6/26.1.7 projects parse to the
exact end of the data chunk and re-serialise byte-identically. A clip appended
with `PlaylistItem` opened in FL 26.1.7 at the expected bar/track (screen) and
PostFader reported the matching song length (22149 ms = 12 bars @ 130 BPM).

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

import struct
import math
from dataclasses import dataclass

ITEM_SIZE = 88
PATTERN_BASE = 0x5000
MAX_TRACK = 499
# Exact saved-file profiles only; 5653 compatibility evidence and limitations:
# audit/STAGE2C-BUILD5653-COMPATIBILITY.md. Alignment alone proves no layout.
PLAYLIST_PROFILE_VERSIONS = frozenset({'26.1.6.5639', '26.1.7.5653', '26.1.7.5654'})
_FIXED = {172: 3}
# Channel levels: see docs/FLP-CHANNEL-LEVELS.md. Event 219 = 6 x u32 (pan, volume, ...);
# volume 0..12800 where 12800 = volume_normalized 1.0. Sampler (0), plugin generator (2)
# and audio-clip (4) channels are matched to live readings; automation (5) is not touched.
CHANNEL_LEVELS_EVENT = 219
CHANNEL_LEVELS_SIZE = 24
CHANNEL_VOLUME_MAX_RAW = 12800
CHANNEL_VOLUME_TYPES = frozenset({0, 2, 4})
MAX_CHANNELS = 500  # clone_channel_from refuses to grow a project past this (no observed file is near it)
CHANNEL_LEVEL_MIN, CHANNEL_LEVEL_MAX = 0.1, 4.0  # allowed multiplier of the template's volume
# Sampler sample path: see docs/FLP-SAMPLE-SWAP.md. Event 196 = UTF-16LE path + NUL, sampler channels only.
SAMPLER_TYPE = 0
SAMPLE_PATH_EVENT = 196
# Mixer insert volume: see docs/FLP-MIXER-LEVELS.md. Event 225 = 12-byte records
# (u32 0, u8 id, u8 0x1f, u16 slot, u32 value); id 0xC0 = volume, slot = 0x7000 + insert * 64.
# raw / 16000 = live volume_normalized (0.8 = 0 dB = 12800); proven on 7 inserts / 4 distinct values.
MIXER_EVENT = 225
MIXER_RECORD_SIZE = 12
MIXER_VOLUME_ID = 0xC0
MIXER_VOLUME_MAX_RAW = 12800  # the largest value matched to a live reading; above it is NOT proven
MIXER_SLOT_BASE = 0x7000
MIXER_INSERT_MAX = 126
MIXER_LEVEL_MIN, MIXER_LEVEL_MAX = 0.1, 4.0
# Automation events: see docs/FLP-AUTOMATION-EVENTS.md. Event 223 (inside a pattern block, after its event 65) holds
# recorded points as 12-byte records <u32 tick, u32 control id, u32 value>; event 216 (project level) holds 12-byte
# records of INITIAL control values <u32 tick 0, u32 control id, u32 value>. ONE FL-written pair of files proves this
# (docs/evidence/samples/automation-*.flp: mixer insert 16 volume 0.8 -> 0.5 at tick 1346).
AUTOMATION_EVENT = 223
AUTOMATION_INITIAL_EVENT = 216
AUTOMATION_RECORD_SIZE = 12
AUTOMATION_MIXER_VOLUME_ID = 0x70001FC0   # midi.REC_Mixer_Vol; + insert << 22 (REC_ItemRange * (insert << 6))
AUTOMATION_VOLUME_SCALE = 16000           # raw = round(normalised * 16000): 0.8 -> 12800, 0.5 -> 8000 (both FL-written)
AUTOMATION_MAX_TICK = 0x7FFFFFFF
# Pattern length: see docs/FLP-AUTOMATION-EVENTS.md ("Pattern length and the automation lane"). A pattern whose length (or name, or colour)
# is not the default gets ONE property block `65 <pattern>, [193 name], 150, 157, 158, 148, 33, 34, 46, 45, 168, 101,
# 205, 164, 52, 171, 252, 253` placed after the first channel block (before the second event 64). Event 164 (u32) is the
# length in ticks and event 148 (u16 length, u16 1536) repeats it; seen in 5 FL-written files (one pattern each, PPQ 96),
# golden pair docs/evidence/samples/patlen-*.flp (pattern 6: 64 -> 32 steps = 1536 -> 768 ticks).
PATTERN_NAME_EVENT = 193
PATTERN_RANGE_EVENT = 148
PATTERN_LENGTH_EVENT = 164
PATTERN_LENGTH_MAX_TICKS = 0xFFFF   # event 148 stores the length in a u16
_PATTERN_RANGE_SECOND = 1536        # second u16 of event 148: 1536 in all 5 FL-written blocks, even for a 768 pattern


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

    def channel_info(self) -> dict[int, dict]:
        info: dict[int, dict] = {}
        current = None
        for eid, v in self.events:
            if eid == 64:
                current = struct.unpack("<H", v)[0]
                info.setdefault(current, {"index": current})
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
                    raise FlpError("cannot find the end of the last channel block")
            blocks.append((struct.unpack("<H", self.events[s][1])[0], s, end))
        return blocks

    def add_audio_channel(self, template_channel: int, name: str, sample_path: str,
                          mixer_insert: int | None = None) -> int:
        """Clone an audio-clip channel (type 4) as a new channel; return its index.

        EVIDENCE: audio-clip channel blocks in FL 26.1.7 differ only in 64
        (index), 203 (name), 196 (sample), 104 (mixer insert), 128 (colour)
        and per-channel bytes inside 212. Mapping of 104 to the mixer insert
        is a HYPOTHESIS consistent with Project_3 (vocals 1, instrumental 2).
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

    # -- donor channels (docs/FLP-DONOR-CHANNELS.md) ------------------------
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

    def clone_channel_from(self, donor: "Project", donor_channel_index: int, *, name: str | None = None,
                           mixer_insert: int | None = None, sample_path: str | None = None) -> int:
        """Append a copy of one generator channel (sampler or plugin generator) of `donor` as a NEW channel.

        `donor` may be this project. The new channel gets the next free index (= current channel count,
        appended after the last block, so no existing channel, note, playlist item or automation link
        changes) and the header channel count grows by one. Every event of the donor block is copied
        byte for byte except the fields listed in docs/FLP-DONOR-CHANNELS.md: 64 (index), 203 (name,
        when `name` is given or must be added), 104 (when `mixer_insert` is given), 196 (when
        `sample_path` is given, samplers only) and 132 (plug-in generators: first value above all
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

    # -- channel levels --------------------------------------------------
    def _levels_event(self, index: int) -> int:
        """Position of the one 24-byte event 219 of channel `index`; FlpError otherwise.

        EVIDENCE (docs/FLP-CHANNEL-LEVELS.md): u32 at byte 4 is the channel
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

    # -- sampler channel sample ------------------------------------------
    def _sample_event(self, index: int) -> int | None:
        """Position of the one event 196 of sampler channel `index`; None when the channel does not
        exist; FlpError for any other type or a layout other than exactly one 196.

        EVIDENCE (docs/FLP-SAMPLE-SWAP.md): in FL-written files two sampler channels with different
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

        Layout agrees with FL 26 Soul-v1 and PyFLP TrackEvent/TrackID.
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

    # -- pattern length (property block) -----------------------------------
    def _pattern_blocks(self) -> list[tuple[int, int, int]]:
        """(first index, end index, pattern number) of every property block: a 65 event after the first channel
        start (64); a block ends at the next 64 or 65 event."""
        first_64 = next((k for k, (eid, _) in enumerate(self.events) if eid == 64), None)
        if first_64 is None:
            return []
        out = []
        for k in range(first_64 + 1, len(self.events)):
            if self.events[k][0] == 65:
                end = next((j for j in range(k + 1, len(self.events)) if self.events[j][0] in (64, 65)),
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
                out[current] += [Note.decode(v[k:k + NOTE_SIZE]) for k in range(0, len(v), NOTE_SIZE)]
            elif eid == 64:
                current = None
        return out

    def replace_pattern_notes(self, number: int, notes: list["Note"]) -> int:
        """Replace one existing note block without adding pattern metadata.

        Proven path: the 9-slot Soul-derived v3/v4 opens and renders in FL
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
        empty_native_slot = (not blocks and number in self.patterns()
                             and not self.patterns()[number])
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

        EVIDENCE (Groove01): a pattern is written as 65 (u16 number) followed by
        224 (24-byte notes) before the channel blocks. New patterns go right
        after the last existing pattern, or before the first pre-channel 226/64
        event when the template has none.
        """
        existing = self.patterns()
        number = (max(existing, default=0) + 1) if number is None else number
        if type(number) is not int or not 1 <= number <= 999:
            raise FlpError('pattern number must be an integer within 1..999')
        if number in existing:
            raise FlpError(f"pattern {number} already exists")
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
        number = (max(existing, default=0) + 1) if number is None else number
        if type(number) is not int or not 1 <= number <= 999:
            raise FlpError('pattern number must be an integer within 1..999')
        if number in existing:
            raise FlpError(f"pattern {number} already exists")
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
            end = next((k for k, _slot in starts if k > same[0]), first_64)
            if any(eid not in (65,) for eid, _ in self.events[same[0]:end]):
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


def mixer_volume_automation_raw(normalised: float) -> int:
    """Automation value of an insert volume: round(normalised * 16000) (0.8 -> 12800 and 0.5 -> 8000 are FL-written)."""
    if isinstance(normalised, bool) or not isinstance(normalised, (int, float)) or not 0.0 <= normalised <= 1.0:
        raise FlpError('automation volume must be a number within 0..1')
    return round(normalised * AUTOMATION_VOLUME_SCALE)


def read_midi_notes(data: bytes, target_ppq: int, track: int | None = None,
                    midi_channel: int | None = None) -> list[dict]:
    """Minimal Standard MIDI File reader: returns notes as dicts with
    position/length in target PPQ ticks, key and velocity (0..127 MIDI scale).
    Supports formats 0 and 1, running status, note-off and note-on vel 0."""
    if data[:4] != b"MThd":
        raise FlpError("not a MIDI file")
    hl = struct.unpack(">I", data[4:8])[0]
    fmt, ntrk, div = struct.unpack(">HHH", data[8:14])
    if div & 0x8000:
        raise FlpError("SMPTE-timed MIDI files are not supported")
    o = 8 + hl
    notes = []
    for t in range(ntrk):
        if data[o:o + 4] != b"MTrk":
            raise FlpError("bad MIDI track chunk")
        ln = struct.unpack(">I", data[o + 4:o + 8])[0]
        p, end = o + 8, o + 8 + ln
        o = end
        if track is not None and t != track:
            continue
        now, status, open_ = 0, 0, {}
        while p < end:
            delta = 0
            while True:
                b = data[p]; p += 1
                delta = (delta << 7) | (b & 0x7F)
                if not b & 0x80:
                    break
            now += delta
            b = data[p]
            if b & 0x80:
                status = b; p += 1
            if status == 0xFF:
                p += 1
                ml = 0
                while True:
                    c = data[p]; p += 1
                    ml = (ml << 7) | (c & 0x7F)
                    if not c & 0x80:
                        break
                p += ml
                continue
            if status in (0xF0, 0xF7):
                ml = 0
                while True:
                    c = data[p]; p += 1
                    ml = (ml << 7) | (c & 0x7F)
                    if not c & 0x80:
                        break
                p += ml
                continue
            kind, ch = status & 0xF0, status & 0x0F
            nbytes = 1 if kind in (0xC0, 0xD0) else 2
            args = data[p:p + nbytes]; p += nbytes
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
                                  "key": args[0], "velocity": vel})
    notes.sort(key=lambda n: (n["position"], n["key"]))
    return notes


def ticks_to_ms(ticks: int, ppq: int, bpm: float) -> float:
    return ticks / ppq * 60000.0 / bpm
