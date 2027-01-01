# name=Universal Bridge
# supportedDevices=Universal Bridge
# receiveFrom=
"""
Universal Bridge - FL Studio MIDI Controller Script.

From PostFader FL Studio MCP (Copyright 2026 ZEROD4Y), Apache License 2.0; see
LICENSE-POSTFADER and NOTICE-POSTFADER. MODIFIED since 2026-11-15 for Selekta MCP
Studio FL Community: read and write commands added, some fixed; docs/VENDORED.md.

Exposes a narrow FL Studio scripting surface to an external MCP server. The
bridge is locked read-only by default. A small, readback-verified write surface
can be enabled for the current bridge session by an explicit, user-confirmed
control request. FL_BRIDGE_ENABLE_WRITES=1 remains a startup compatibility path.

Design constraints this file works within:

* FL sandboxes the script interpreter. Sockets and every filesystem write
  fail by returning NULL with no exception set, so the transport that works
  in practice is MIDI SysEx through FL's own `device` module. TCP and a file
  mailbox are tried first, for hosts where they do work.
* Every FL API call must happen on FL Studio's own thread. FL calls `OnIdle`
  roughly every 20 ms, so all I/O is polled there and nothing touches the API
  from a background thread.
* `OnIdle` must stay fast or the script lags MIDI handling, so work is capped
  per tick and long scans resume across ticks.
* The file must be pure ASCII: FL reads it with the locale encoding, which is
  US-ASCII, so a single non-ASCII byte stops the script loading.
* Nothing may raise out of a callback, or FL disables the script.

Protocol: JSON request/response.
    -> {"id": 1, "cmd": "mixer.list", "args": {}}
    <- {"id": 1, "ok": true, "result": {...}}
    <- {"id": 1, "ok": false, "error": "...", "trace": "..."}
"""

import json
import hashlib
import math
import re
import socket
import os
import select
import time
import traceback
import types

import midi
import general
import transport
import mixer
import channels
import plugins
import patterns
import playlist
import arrangement
import ui
import device

HOST = "127.0.0.1"
PORT = 20202

# Cap work per idle tick so FL's MIDI handling never starves.
MAX_COMMANDS_PER_TICK = 8
MAX_SEND_PER_TICK = 262144
MAX_CLIENTS = 4

# Scanning the whole mixer costs roughly 24 API calls per track (10 of them
# probing effect slots), so a full 126-track listing is ~3000 calls. Run in one
# callback that overruns OnIdle's ~20 ms budget on FL's main thread, which is
# also the thread driving the UI and MIDI. Long scans are therefore split into
# chunks of this many tracks and resumed on later ticks.
TRACKS_PER_TICK = 12
MIXER_SLOTS = 10
# FL scripting API 45 reports mixer.trackCount() == 127, but index 126 is the
# non-addressable Current pseudo-track. API 44 and the documented mixer surface
# report the 126 real targets directly (Master plus inserts 1..125). Never let
# the host's sentinel inflate a public count or reach a track-addressed API.
MAX_ADDRESSABLE_MIXER_TRACKS = 126
PARAMS_PER_TICK = 64
CHANNELS_PER_TICK = 8
PATTERNS_PER_TICK = 64
PATTERN_GAP_SCAN = 256
PLAYLIST_TRACKS_PER_TICK = 32
# Preset names are a potentially large plug-in-owned list. Keep every
# callback bounded and return a page rather than retaining the full list on
# the wire. Selection uses the same ceiling when it must prove a name/index.
PRESETS_PER_TICK = 32
MAX_PRESET_PAGE = 256
MAX_PRESET_ENUMERATION = 4096
MAX_PLUGIN_PRESET_NAME_LENGTH = 256
PADS_PER_TICK = 32
MAX_PAD_COUNT = 512
MAX_PRESET_NAVIGATION_STEPS = 256
MAX_PRESET_SETTLE_TICKS = 8
MAX_PATTERN_NUMBER = 999
MAX_PATTERN_NAME_LENGTH = 64
MAX_PATTERN_LENGTH_BEATS = 4096
MAX_PLAYLIST_TRACK_NAME_LENGTH = 64
MAX_ARRANGEMENT_MARKER_NAME_LENGTH = 64
MAX_ARRANGEMENT_MARKERS_PER_WRITE = 32
MAX_ARRANGEMENT_MARKERS_SCANNED = 512
# Every plug-in parameter write passes this. FL's default pickup behaviour can
# put a control into "waiting for pickup", after which it silently refuses
# further scripted writes. Disabling pickup makes repeated write/readback
# round trips land reliably. This is midi.PIM_None; it is written as a literal
# so the value cannot drift with an import.
PICKUP_NONE = 0

# How finely an enumerated control is walked to discover its options. FL has no
# way to report them, so they are found by moving the control and reading what
# it shows. 64 was sized against a 12-option musical Key selector, which it
# resolves without costing much. A control with more options than there are
# steps returns a partial list, so a caller facing a large enumeration -- a
# wavetable or preset selector, say -- should raise `steps` toward the ceiling
# and check `truncated` in the reply. See docs/plugin-support.md.
OPTION_SWEEP_STEPS = 64
MAX_OPTION_SWEEP_STEPS = 256
# Probes a display-value search may make before giving up. Each probe is two
# writes and a read, spread one probe per FL idle tick.
SOLVE_ITERATIONS = 24
MAX_PARAM_SCAN = 512

# Ceiling on how many indices one plugin.scan_params walk may examine. FL
# reports a padded maximum rather than a real count for VST plug-ins -- often
# in the thousands -- so a whole-plugin de-padding walk is thousands of
# indices; this bounds the total work even if some plug-in reports an absurd
# count, and the scan says it was truncated rather than pretending it saw
# everything.
MAX_PARAM_INDEX_SCAN = 8192

# MIDI SysEx framing. 0x7D is the manufacturer id reserved for non-commercial
# use. Chunks stay well under what CoreMIDI and FL will carry in one message.
SYSEX_ID = 0x7D
TAG_REQUEST = 0x01
TAG_RESPONSE = 0x02
# Command/result semantics remain bridge protocol 2. MIDI has a separate wire
# version because v0.13 added correlated responses and changed the frame size;
# v0.12 is the implicit wire protocol 1.
LEGACY_MIDI_WIRE_PROTOCOL_VERSION = 1
MIDI_WIRE_PROTOCOL_VERSION = 2
MIDI_WIRE_PROTOCOL_FIELD = "midi_wire_protocol_version"
# RtMidi's Windows MM input backend uses 1,024-byte SysEx buffers by
# default.  Account for the nine-byte wire header and F7 terminator so a full
# frame reaches the client intact; 1,000 also leaves modest driver headroom.
WINMM_SYSEX_BUFFER_BYTES = 1024
SYSEX_FRAME_OVERHEAD_BYTES = 10
MIDI_WIRE_SYSEX_CHUNKS = {
    LEGACY_MIDI_WIRE_PROTOCOL_VERSION: 1024,
    MIDI_WIRE_PROTOCOL_VERSION: 1000,
}
MIDI_WIRE_FRAME_BYTES = {
    version: SYSEX_FRAME_OVERHEAD_BYTES + chunk
    for version, chunk in MIDI_WIRE_SYSEX_CHUNKS.items()
}
SYSEX_CHUNK = MIDI_WIRE_SYSEX_CHUNKS[MIDI_WIRE_PROTOCOL_VERSION]
# A v0.12 client ignores the new heartbeat field. Accept its larger incoming
# request frames so old client -> new bridge remains an upgrade-safe direction;
# all new bridge responses still use the WinMM-safe current chunk size.
MAX_SYSEX_INPUT_CHUNK = MIDI_WIRE_SYSEX_CHUNKS[
    LEGACY_MIDI_WIRE_PROTOCOL_VERSION]
# WinMM/virtualMIDI can discard a burst of long SysEx messages even though
# each individual message is valid. Pace Windows responses one frame per FL
# idle callback; CoreMIDI retains the already-verified eight-frame window.
MAX_SYSEX_PER_TICK = 1 if os.name == "nt" else 8

# A request contains only one command and its bounded arguments. Responses can
# be much larger (a full mixer or de-padded parameter scan), but both directions
# need a hard ceiling before any chunks are retained. The bridge is normally
# driven by one serialized MCP client; the extra partial/ready capacity absorbs
# harmless delivery overlap without allowing a shared IAC sender to grow FL's
# embedded interpreter without bound.
# A request is one command and its bounded arguments on every transport, so
# the socket and file paths use the same ceiling the SysEx reassembler does.
# Neither is reachable inside FL Studio's sandbox, but both listen wherever the
# bridge runs outside it, and an unbounded accumulator is an unbounded
# accumulator regardless of who is expected to connect to it.
MAX_TRANSPORT_REQUEST_BYTES = 256 * 1024
MAX_SYSEX_REQUEST_BYTES = 256 * 1024
MAX_SYSEX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_SYSEX_REQUEST_PARTS = (
    MAX_SYSEX_REQUEST_BYTES + SYSEX_CHUNK - 1) // SYSEX_CHUNK
_CURRENT_MIDI_RESPONSE_PARTS = (
    MAX_SYSEX_RESPONSE_BYTES + SYSEX_CHUNK - 1) // SYSEX_CHUNK
# A v0.12 receiver permits at most 4,096 response parts. Reducing the current
# payload from 1,024 to 1,000 bytes must not let a new bridge advertise a total
# that an old client rejects before reassembly. Keep the rolling-upgrade
# direction within that published receiver ceiling.
LEGACY_MIDI_RESPONSE_PART_CEILING = (
    MAX_SYSEX_RESPONSE_BYTES
    + MIDI_WIRE_SYSEX_CHUNKS[LEGACY_MIDI_WIRE_PROTOCOL_VERSION]
    - 1
) // MIDI_WIRE_SYSEX_CHUNKS[LEGACY_MIDI_WIRE_PROTOCOL_VERSION]
MAX_SYSEX_RESPONSE_PARTS = min(
    _CURRENT_MIDI_RESPONSE_PARTS,
    LEGACY_MIDI_RESPONSE_PART_CEILING,
)
MAX_SYSEX_RESPONSE_WIRE_BYTES = min(
    MAX_SYSEX_RESPONSE_BYTES,
    MAX_SYSEX_RESPONSE_PARTS * SYSEX_CHUNK,
)
MAX_SYSEX_FRAME_BYTES = MIDI_WIRE_FRAME_BYTES[MIDI_WIRE_PROTOCOL_VERSION]
MAX_SYSEX_INPUT_FRAME_BYTES = MIDI_WIRE_FRAME_BYTES[
    LEGACY_MIDI_WIRE_PROTOCOL_VERSION]
MAX_SYSEX_PARTIAL_MESSAGES = 8
MAX_SYSEX_PARTIAL_BYTES = MAX_SYSEX_REQUEST_BYTES
MAX_SYSEX_READY_MESSAGES = 16
MAX_SYSEX_OUTBOX_FRAMES = MAX_SYSEX_RESPONSE_PARTS + MAX_SYSEX_PER_TICK
if MAX_SYSEX_FRAME_BYTES > WINMM_SYSEX_BUFFER_BYTES:
    raise RuntimeError("SysEx framing exceeds the Windows MM input buffer")
# OnIdle is normally about 50 Hz, making this roughly a ten-second deadline.
# Tick time is used instead of wall time so the FL callback never depends on a
# clock call and deterministic tests can advance it directly.
SYSEX_PARTIAL_TTL_TICKS = 500

PROTOCOL_VERSION = 2


# FL loads the copy installed under its own Hardware folder, which silently
# falls behind the repository whenever this file is edited without re-running
# scripts/install.sh. Reporting a source hash lets a client say the bridge is
# outdated instead of failing on whichever new field it happens to be missing.
#
# The value cannot be computed here: FL 2026's embedded Python cannot open
# files at all (every _io.FileIO call returns NULL without setting an
# exception, which is also why the file transport is unavailable). So the
# installer substitutes the repository hash into the deployed copy, and this
# repository copy keeps the empty placeholder that the hash is taken over.
# Do not edit the marker text; scripts/install.sh matches it exactly.
BRIDGE_SOURCE_SHA256 = ""  # injected-by-install

# Stable within one project epoch of this loaded bridge. Project-load events
# rotate it as well as script reloads, so an interrupted host cannot resume
# against a different FLP whose channel/pattern indices happen to match.
_SESSION_NONCE = time.time_ns() & 0xFFFFFFFFFFFFFFFF
_project_epoch = 0
_project_loading = False
SESSION_FINGERPRINT = "%016x%016x" % (
    os.getpid() & 0xFFFFFFFFFFFFFFFF,
    _SESSION_NONCE,
)

# The bounded mutation surface: persistent commands read FL back after a later
# idle tick, while live-note dispatch reports only note-on/note-off delivery.
# It is off unless FL is launched with this flag or a user-confirmed runtime
# control request enables it. Neither path enables anything outside the twenty
# explicit command names below.
STARTUP_WRITES_ENABLED = (
    os.environ.get("FL_BRIDGE_ENABLE_WRITES", "").strip() == "1"
)
LEAN_WRITES_ENABLED = STARTUP_WRITES_ENABLED
WRITE_MODE_ORIGIN = (
    "startup_environment" if STARTUP_WRITES_ENABLED else "disabled"
)
READ_ONLY_COMMANDS = frozenset({
    "ping",
    "api.candidates",
    "channels.main_shuffle",
    "project.info",
    "project.history",
    "arrangement.selection",
    "mixer.list",
    "mixer.peaks",
    "mixer.track",
    "plugin.params",
    "plugin.preset_count",
    "plugin.presets",
    "plugin.current_preset",
    "plugin.pad_map",
    # A read, like plugin.params: it walks the same indices with the same
    # padding rule and writes nothing.
    "plugin.scan_params",
    "channels.list", "channels.get", "playlist.get",
    "sequencer.get", "sequencer.step_get",
    "patterns.list",
    "patterns.find_empty",
    "playlist.list",
    "creative.piano_roll_target", "api.inventory", "arrangement.markers", "general.main_shuffle_rec", "channel.swing_get",
    "channel.knobs", "mixer.inputs", "mixer.recording_file", "channel.rec_params",
    "channel.live", "patterns.groups", "playlist.performance", "mixer.event_info",
})
SESSION_CONTROL_COMMANDS = frozenset({
    "session.set_write_mode",
})
NAVIGATION_COMMANDS = frozenset({
    "creative.prepare_piano_roll",
})
LEAN_WRITE_COMMANDS = frozenset({
    "project.save_new_version",
    "mixer.set_volume",
    "mixer.set_volume_db",
    "mixer.set_pan",
    "mixer.set_mute",
    "mixer.set_solo",
    "mixer.set_arm",
    "mixer.set_color",
    "mixer.set_stereo_separation",
    "mixer.select_track",
    "mixer.set_eq",
    "mixer.set_name",
    "mixer.set_send",
    "mixer.set_send_level",
    "plugin.set_param",
    "plugin.set_param_display",
    "plugin.set_param_option",
    "plugin.select_preset",
    "transport.set_playing",
    "transport.stop",
    "transport.set_song_position",
    "transport.set_loop_mode",
    "transport.set_tempo",
    "transport.set_recording",
    "transport.set_metronome",
    "transport.set_precount",
    "transport.set_wait_for_input",
    "transport.arm_playing",
    "project.set_time_signature_numerator",
    "project.undo",
    "project.redo",
    "channel.set_mix",
    "channel.set_solo",
    "channel.set_pitch",
    "channel.select",
    "pattern.select",
    "pattern.set_identity",
    "pattern.set_length",
    "playlist.set_identity",
    "playlist.set_state",
    "arrangement.add_markers",
    "automation.record_value",
    "channel.set_identity",
    "channel.route_to_mixer",
    "sequencer.set",
    "channel.trigger_note",
    "channels.rerollLoopStarterLoop", "pattern.clone", "pattern.move", "channel.swing", "project.save",
    "general.main_shuffle_set",
    "mixer.set_slot_enabled", "mixer.set_slot_mix", "sequencer.step_set",
    "mixer.set_eq_bandwidth", "mixer.set_polarity",
    "mixer.set_swap_channels", "mixer.set_slots_enabled",
    "channel.set_knob",
    "arrangement.jump_to_marker",
    "pattern.clear",
    "ui.set_step_edit_mode",
    "project.set_time_signature_denominator",
    "channel.set_rec_param",
    "channel.quick_quantize",
    "pattern.burn_loop",
    "mixer.set_track_input",
    "ui.zoom",
    "ui.window",
    "pattern.duplicate_data",
    "playlist.set_mute_lock",
    "playlist.trigger_live_clip",
    "playlist.select_tool",
    "mixer.set_enabled",
    "mixer.set_slot_color",
    "channel.show_editor",
    "ui.set_snap_mode",
    "ui.hide_window",
    "transport.set_playback_speed",
    "arrangement.live_selection",
    "pattern.capture_played",
    "channel.show_settings",
    "ui.scroll_playlist",
    "mixer.load_preset",
    "playlist.record_clip",
    "playlist.edit_clips",
    "mixer.focus_editor",
    "ui.snap_on_off",
    "channel.graph_editor",
})

MAX_PENDING_JOBS = 32
_jobs = []     # list of _Job, chunked commands still running
NOTE_TICK_MS = 20
_idle_tick = 0
_active_notes = []  # notes whose note-on reached FL and still need note-off

# Where the file transport exchanges messages. Both sides derive it the
# same way; TMPDIR is per-application on macOS so it cannot be used here.
# The mailbox lives in a directory that already exists: FL's sandbox blocks
# creating one. Both sides search the same list in the same order.
PREFIX = "clbr-"
REQ_PREFIX = PREFIX + "req-"
RESP_PREFIX = PREFIX + "resp-"
ALIVE_NAME = PREFIX + "alive.json"


def _mailbox_candidates():
    """Existing directories that might accept writes, best first."""
    out = []
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here:
            out.append(here)          # the script's own folder
    except Exception:
        pass
    out.append(os.path.expanduser("~/Documents/Image-Line/FL Studio/Settings"))
    out.append(os.path.expanduser("~"))
    out.append("/tmp")
    seen = set()
    return [d for d in out if d and not (d in seen or seen.add(d))]


MAILBOX = None


class _Client:
    """A connected MCP server, with buffers drained across idle ticks."""

    def __init__(self, sock):
        self.sock = sock
        self.sock.setblocking(False)
        self.inbox = b""
        self.outbox = b""

    def fileno(self):
        return self.sock.fileno()

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _log(msg):
    try:
        print("[UniversalBridge] " + str(msg))
    except Exception:
        pass


def _safe(fn, default=None):
    """Call an FL API function, swallowing failures.

    Several API calls raise on tracks/plugins that are empty or on FL versions
    that lack the call, and a single failure should not sink a whole listing.
    """
    try:
        return fn()
    except Exception:
        return default


def _safe_db(fn):
    """Read an FL dB getter, treating non-finite values as unknown.

    FL reports a fader at normalized volume 0 as ``-inf`` dB.  That is a
    truthful indication that no finite dB value exists, not a value that can
    safely cross the JSON/typed-contract boundary.  Preserve the normalized
    readback separately and publish this optional dB observation as ``None``.
    """
    value = _safe(fn, None)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(float(value)) else None
    except (TypeError, ValueError):
        return None


def _fl_bool(value):
    """Normalize FL's integer boolean values at the wire boundary."""
    if value in (0, 1):
        return bool(value)
    return None


def _bpm():
    """Current tempo in BPM.

    FL reports tempo scaled by 1000 (140 BPM -> 140000). Scale defensively so
    this stays correct if a future build reports plain BPM.
    """
    raw = _safe(lambda: mixer.getCurrentTempo(False), None)
    if raw is None:
        return None
    return round(raw / 1000.0, 4) if raw > 1000 else round(raw, 4)


def _strict_integer(value, label):
    """Return a JSON integer without accepting booleans, floats, or strings."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer" % label)
    return value


def _fl_color_word(value):
    """Canonical unsigned spelling of FL's signed/unsigned 32-bit color."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < -(1 << 31) or value > 0xFFFFFFFF:
        return None
    return value & 0xFFFFFFFF


def _fl_color_argument(value):
    """Convert a public unsigned color word to FL's signed Python integer."""
    word = _fl_color_word(value)
    if word is None or value < 0:
        raise ValueError("color must be an integer within 0..4294967295")
    return word - (1 << 32) if word >= (1 << 31) else word


def _fl_colors_equivalent(left, right):
    """Compare the controllable 0x00BBGGRR bits; FL owns the high byte."""
    left_word = _fl_color_word(left)
    right_word = _fl_color_word(right)
    return (
        left_word is not None
        and right_word is not None
        and (left_word & 0x00FFFFFF) == (right_word & 0x00FFFFFF)
    )


def _mixer_track_count():
    """Return the count of indices that track-addressed mixer APIs accept."""
    try:
        count = int(mixer.trackCount())
    except Exception as exc:
        raise ValueError("FL did not report a valid mixer track count") from exc
    if count < 0:
        raise ValueError("FL reported a negative mixer track count")
    return min(count, MAX_ADDRESSABLE_MIXER_TRACKS)


def _mixer_track_index(value):
    """Return a valid live mixer index, never a fabricated empty track."""
    index = _strict_integer(value, "mixer track index")
    count = _mixer_track_count()
    if index < 0 or index >= count:
        raise ValueError(
            "mixer track index %d is outside the live range 0..%d"
            % (index, max(0, count - 1))
        )
    return index


def _mixer_slot_count_info(track=None):
    """Return (slot_count, signature_used) for mixer effect slots.

    FL 26.2+ expands slots dynamically (up to 25) via mixer.getSlotCount.
    Handles both disputed signatures: getSlotCount(track) and getSlotCount().
    Falls back to MIXER_SLOTS (10) when unavailable or invalid.
    """
    fn = getattr(mixer, "getSlotCount", None)
    if not callable(fn):
        return MIXER_SLOTS, "fallback_missing"
    attempts = (
        (("track_arg", (track,)), ("no_arg", ()))
        if track is not None
        else (("no_arg", ()), ("track_arg", (0,)))
    )
    for label, call_args in attempts:
        try:
            got = fn(*call_args)
        except TypeError:
            continue
        except Exception:
            break
        if isinstance(got, int) and not isinstance(got, bool) and got >= 1:
            return got, label
    return MIXER_SLOTS, "fallback_default"


def _mixer_slot_count(track=None):
    count, _sig = _mixer_slot_count_info(track)
    return count


def _effect_slot_index(value, track=None):
    """Return a valid zero-based mixer effect slot index."""
    slot = _strict_integer(value, "effect slot index")
    count = _mixer_slot_count(track)
    if slot < 0 or slot >= count:
        raise ValueError("effect slot index must be 0..%d" % (count - 1))
    return slot


def _plugin_summary(track, slot, use_global_index=False):
    if not _safe(lambda: plugins.isValid(track, slot, use_global_index), False):
        return None
    name = _safe(
        lambda: plugins.getPluginName(track, slot, False, use_global_index), ""
    ) or ""
    user_name = _safe(
        lambda: plugins.getPluginName(track, slot, True, use_global_index), ""
    ) or ""
    param_count = _safe(
        lambda: plugins.getParamCount(track, slot, use_global_index), 0
    )
    target = {
        "target_kind": (
            "channel_generator" if use_global_index else "mixer_effect"
        ),
        "slot": slot,
        "use_global_index": bool(use_global_index),
    }
    if use_global_index:
        target["channel"] = track
        target["index_scope"] = "global"
    else:
        target["track"] = track
    slot_color_fn = getattr(mixer, "getSlotColor", None)
    return {
        "slot": slot,
        # On/off switch of the effect slot. None for generators or when FL
        # does not answer with 0/1.
        "enabled": None if use_global_index else _safe(
            lambda: _fl_bool(mixer.getPluginMuteState(track, slot)), None
        ),
        "name": name,
        "user_name": user_name,
        "param_count": param_count,
        "mix_level": None if use_global_index else _safe(
            lambda: mixer.getPluginMixLevel(track, slot), None
        ),
        "slot_color": None if use_global_index or not callable(slot_color_fn) else _fl_color_word(
            _safe(lambda: slot_color_fn(track, slot), None)
        ),
        "use_global_index": bool(use_global_index),
        # The inventory already read the live product identity above. Expose
        # the same observation-scoped digest used by the target-aware preset
        # commands so an inventory row can safely seed a later write guard.
        "target_fingerprint": _plugin_target_fingerprint(
            target, name, user_name, param_count
        ),
    }


def _track_summary(i, with_slots=True, with_peaks=False):
    slot_count = _mixer_slot_count(i)
    input_fn = getattr(mixer, "getTrackInput", None)
    mute_lock_fn = getattr(mixer, "isTrackMuteLock", None)
    out = {
        "index": i,
        "name": _safe(lambda: mixer.getTrackName(i), ""),
        "slot_count": slot_count,
        "input_index": _safe(lambda: input_fn(i), None) if callable(input_fn) else None,
        "volume": _safe(lambda: mixer.getTrackVolume(i), None),
        "volume_db": _safe_db(lambda: mixer.getTrackVolume(i, 1)),
        "pan": _safe(lambda: mixer.getTrackPan(i), None),
        "stereo_sep": _safe(lambda: mixer.getTrackStereoSep(i), None),
        "muted": _safe(lambda: mixer.isTrackMuted(i), None),
        "mute_locked": _fl_bool(_safe(lambda: mute_lock_fn(i), None)) if callable(mute_lock_fn) else None,
        "solo": _safe(lambda: mixer.isTrackSolo(i), None),
        "armed": _safe(lambda: mixer.isTrackArmed(i), None),
        "selected": _safe(lambda: mixer.isTrackSelected(i), None),
        "enabled": _safe(lambda: mixer.isTrackEnabled(i), None),
        "slots_enabled": _safe(lambda: mixer.isTrackSlotsEnabled(i), None),
        "polarity_reversed": _safe(lambda: mixer.isTrackRevPolarity(i), None),
        "channels_swapped": _safe(lambda: mixer.isTrackSwapChannels(i), None),
        "color": _safe(lambda: mixer.getTrackColor(i), None),
    }
    if with_peaks:
        out["peak_l"] = _safe(lambda: mixer.getTrackPeaks(i, midi.PEAK_L), None)
        out["peak_r"] = _safe(lambda: mixer.getTrackPeaks(i, midi.PEAK_R), None)
    if with_slots:
        slots = []
        for s in range(slot_count):
            p = _plugin_summary(i, s)
            if p:
                slots.append(p)
        out["plugins"] = slots
    return out


def _has_custom_name(name):
    """True when the user actually named this track.

    FL reports a default name for every mixer track ("Insert 7", "Master"),
    never an empty string, so treating any name as a sign of use marks all 127
    tracks interesting and makes only_used pointless.
    """
    name = (name or "").strip()
    if not name or name == "Master":
        return False
    if name.startswith("Insert ") and name[7:].strip().isdigit():
        return False
    return True


def _is_padding(name, display):
    """True for the empty parameter slots VST plugins pad their list with.

    FL reports a fixed padded parameter count for VST plugins regardless of how
    many the plugin really has, so a plug-in with a few dozen controls can look
    like it has thousands of knobs. The real ones carry a name or a meaningful
    display string; the padding is blank or a bare zero.
    """
    if (name or "").strip():
        return False
    return (display or "").strip() in ("", "0", "0.0000000", "0.000000")


def _param_state(track, slot, idx, use_global_index=False):
    return (
        _safe(
            lambda: plugins.getParamValue(
                idx, track, slot, use_global_index
            ), None
        ),
        _safe(
            lambda: plugins.getParamValueString(
                idx, track, slot, use_global_index
            ), ""
        ) or "",
    )


def _set_param_verified(
    track, slot, idx, value, attempts=4, use_global_index=False, guard=None, write=None
):
    """Write a plugin parameter and confirm it actually landed.

    Two observed FL behaviours make a naive write unreliable:

    * A single setParamValue in an idle tick is ignored outright. Repeating
      the write within the same tick makes it take, which is why the
      search-based helpers worked while a lone write silently did nothing.
    * getParamValue often keeps reporting the previous number afterwards,
      while getParamValueString reflects the new setting. The display string
      is therefore the authority on whether a write landed.

    Returns (value_now, display_now, verified).
    """
    # Never skip the write because getParamValue claims the value is already
    # correct: that readback is precisely what cannot be trusted. Writing an
    # unchanged value is harmless, so always write and judge by what moves.
    if write is None:
        write = lambda v: plugins.setParamValue(v, idx, track, slot, PICKUP_NONE, use_global_index)
    before_v, before_d = _param_state(track, slot, idx, use_global_index)

    cur_v, cur_d = before_v, before_d
    for _ in range(attempts):
        if guard is not None:
            guard()
        # Always issue two writes: FL drops a lone one, and the second is
        # guaranteed to be a repeat of the same parameter.
        write(value)
        if guard is not None:
            guard()
        write(value)
        cur_v, cur_d = _param_state(track, slot, idx, use_global_index)
        # Check the display first. getParamValue can report a stale number
        # that happens to equal the target, which would look like success on
        # a write that never happened.
        if cur_d != before_d:
            return cur_v, cur_d, True
        if cur_v is not None and abs(cur_v - value) <= 1e-4:
            return cur_v, cur_d, True      # unchanged because already correct
    return cur_v, cur_d, False


def _save_undo(name):
    """Ask FL for an undo point and report whether one actually appeared.

    `general.saveUndo` returns nothing useful and raises nothing when it does
    not take, so the only honest way to know is to watch FL's undo history
    count across the call. That matters more than it looks: undo is the entire
    safety net for this write surface, and a caller told a change is
    reversible when no undo point exists has been given the one guarantee it
    cannot check for itself.

    Returns True only when the history demonstrably grew, False when it
    demonstrably did not, and None when FL would not say -- which is not the
    same as success and must not be reported as one.
    """
    def state():
        return (_safe(lambda: general.getUndoHistoryCount(), None),
                _safe(lambda: general.getUndoHistoryPos(), None))

    before = state()
    _safe(lambda: general.saveUndo(name, midi.UF_Plugin, True))
    after = state()
    if None in before or None in after:
        return None
    # FL caps its history, so on a full stack a new point moves the position
    # rather than growing the count. Either changing is proof one was taken;
    # neither changing is proof one was not.
    return after != before


# ---------------------------------------------------------------------------
# command handlers
# ---------------------------------------------------------------------------


def cmd_api_candidates(a):
    """Inspect three fixed module entries; never call the candidate functions."""
    if a:
        raise ValueError("api.candidates accepts no arguments")
    namespace = vars(channels)
    candidates = {}
    for name in ("fillEachNSteps", "rerollLoopStarterSample", "rerollLoopStarterSteps"):
        candidates[name] = {
            "present": name in namespace,
            "callable": callable(namespace.get(name)),
        }
    control = {
        "name": "selectedChannel",
        "present": "selectedChannel" in namespace,
        "callable": callable(namespace.get("selectedChannel")),
    }
    return {
        "schema_version": "1.1", "scope": "names_only", "candidates": candidates,
        "control": control,
        "observation_usable": control["present"] and control["callable"],
        "session_fingerprint": SESSION_FINGERPRINT,
        "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "semantics_verified": False, "project_modified": False,
    }


def cmd_main_shuffle(a):
    """Read global shuffle only; never select a channel/pattern or write FL."""
    if a:
        raise ValueError("channels.main_shuffle accepts no arguments")
    getter, basis = vars(channels).get("getShuffle"), "two_equal_immediate_getShuffle_reads"
    if not callable(getter):
        # FL 26.1.7 has no getShuffle (API 42); its channels.getSwing() takes no arguments and returned the
        # normalised main swing in experiment E2 (0.0 and 0.75 for file values 0 and 96 of 128).
        getter, basis = vars(channels).get("getSwing"), "two_equal_immediate_getSwing_reads"
    if not callable(getter):
        raise ValueError("channels.getShuffle/getSwing are unavailable; nothing was changed")
    session = SESSION_FINGERPRINT
    first, second = getter(), getter()
    for value in (first, second):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError("FL returned an invalid normalized main shuffle")
    if first != second or SESSION_FINGERPRINT != session:
        raise ValueError("main shuffle/session changed during observation; discard the read")
    return {"schema_version": "1.0", "scope": "channel_rack_main",
        "shuffle_normalized": float(second),
        "observation_basis": basis,
        "session_fingerprint": session, "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "project_modified": False}


def cmd_ping(a):
    api_version = _safe(lambda: general.getVersion(), 0)
    if LEAN_WRITES_ENABLED:
        # The name read-only tooling already looks for. A bridge that can write
        # must never present itself as read-only, even though the surface is
        # the explicit, readback-oriented mutation commands.
        bridge_mode = "write_test"
    else:
        bridge_mode = "read_only"
    return {
        "pong": True,
        "protocol": PROTOCOL_VERSION,
        # Repository/manual copies have no installer source stamp. Preserve
        # legacy inspection with unknown provenance rather than advertising
        # an identity extension that cannot provide a source identity.
        **({"response_identity_version": 1} if BRIDGE_SOURCE_SHA256 else {}),
        MIDI_WIRE_PROTOCOL_FIELD: MIDI_WIRE_PROTOCOL_VERSION,
        "verified_writes_enabled": bool(LEAN_WRITES_ENABLED),
        "runtime_write_mode_control": True,
        "piano_roll_navigation": True,
        "plugin_display_units": True,
        "plugin_parameter_identity_guard_version": 1,
        "mixer_plan_guard_version": 2,
        "project_load_epoch": True,
        "project_loading": bool(_project_loading),
        "write_mode_origin": WRITE_MODE_ORIGIN,
        "startup_write_mode_enabled": bool(STARTUP_WRITES_ENABLED),
        "fl_version": _safe(lambda: ui.getVersion(), ""),
        # Keep the old key for protocol-1 clients, but name the value accurately
        # for new clients: this is the MIDI scripting API version, not the FL
        # application version.
        "fl_version_int": api_version,
        "midi_scripting_api_version": api_version,
        "bridge_mode": bridge_mode,
        # Lets a client detect that FL is running an outdated installed copy.
        "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "session_fingerprint": SESSION_FINGERPRINT,
        "program_title": _safe(lambda: ui.getProgTitle(), ""),
    }


def cmd_session_set_write_mode(a):
    """Set the bounded write surface for this loaded bridge session only."""
    global LEAN_WRITES_ENABLED, WRITE_MODE_ORIGIN

    allowed = {
        "enabled",
        "confirm_user_present",
        "session_fingerprint",
    }
    unknown = set(a) - allowed
    if unknown:
        raise ValueError(
            "session.set_write_mode received unknown arguments: %s"
            % ", ".join(sorted(unknown))
        )

    enabled = _lean_bool(a, "enabled")
    confirmed = _lean_bool(a, "confirm_user_present")
    session = a.get("session_fingerprint")
    if not isinstance(session, str) or session != SESSION_FINGERPRINT:
        raise ValueError(
            "session precondition failed: the project changed, the bridge "
            "reloaded, or the fingerprint is invalid; read the connection state again"
        )
    if enabled and not confirmed:
        raise ValueError(
            "enabling write mode requires confirm_user_present=true from an "
            "explicit user request"
        )

    # A long-running write may already have touched FL and still be waiting for
    # its later-idle-tick readback. Do not claim the gate is closed until that
    # command has completed and reported its outcome.
    pending_mutations = sorted({
        job.cmd for job in _jobs if job.cmd in LEAN_WRITE_COMMANDS
    })
    if not enabled and pending_mutations:
        raise ValueError(
            "cannot disable write mode while mutation commands are still in "
            "flight: %s; wait for them to finish and try again"
            % ", ".join(pending_mutations)
        )

    before = bool(LEAN_WRITES_ENABLED)
    LEAN_WRITES_ENABLED = enabled
    WRITE_MODE_ORIGIN = "runtime_request" if enabled else "disabled"
    return {
        "command": "session.set_write_mode",
        "requested_enabled": enabled,
        "before_enabled": before,
        "after_enabled": bool(LEAN_WRITES_ENABLED),
        "changed": before != bool(LEAN_WRITES_ENABLED),
        "bridge_mode": "write_test" if LEAN_WRITES_ENABLED else "read_only",
        "write_mode_origin": WRITE_MODE_ORIGIN,
        "runtime_write_mode_control": True,
        "confirmation_required": enabled,
        "confirmation_applied": enabled and confirmed,
        "session_fingerprint": SESSION_FINGERPRINT,
        "session_precondition_applied": True,
        "session_only": True,
        "startup_default_enabled": bool(STARTUP_WRITES_ENABLED),
        "project_saved": False,
    }


def _metronome_state():
    value = _safe(lambda: ui.isMetronomeEnabled(), None)
    return None if value is None else bool(value)


def _precount_state():
    value = _safe(lambda: ui.isPrecountEnabled(), None)
    return None if value is None else bool(value)


def _wait_for_input_state():
    value = _safe(lambda: ui.isStartOnInputEnabled(), None)
    return None if value is None else bool(value)


def _time_signature_snapshot():
    ppq = _strict_integer(general.getRecPPQ(), "project PPQ")
    pulses_per_bar = _strict_integer(general.getRecPPB(), "pulses per bar")
    if ppq < 1 or pulses_per_bar < 1 or pulses_per_bar % ppq:
        raise ValueError(
            "FL reported a time-signature numerator that cannot be proven from "
            "getRecPPB/getRecPPQ"
        )
    numerator = pulses_per_bar // ppq
    if numerator < 1 or numerator > 32:
        raise ValueError("FL reported a time-signature numerator outside 1..32")
    return {
        "numerator": numerator,
        "ppq": ppq,
        "pulses_per_bar": pulses_per_bar,
        "denominator_available": False,
    }


def _history_snapshot():
    position = _strict_integer(
        general.getUndoHistoryPos(), "undo history position"
    )
    count = _strict_integer(general.getUndoHistoryCount(), "undo history count")
    last = _strict_integer(
        general.getUndoHistoryLast(), "last undo history position"
    )
    # Measured in FL 26.2.3 (31.12.2026): getUndoHistoryLast() says how many
    # levels are undone (0 = the newest state); getUndoHistoryPos() is the
    # length of the history, not a place in it.
    if position < 0 or count < 0 or last < 0 or position > count or last > count:
        raise ValueError("FL reported inconsistent undo-history bounds")
    hint = _safe(lambda: general.getUndoLevelHint(), "") or ""
    if not isinstance(hint, str):
        hint = str(hint)
    return {
        "position": position,
        "count": count,
        "last_position": last,
        "level_hint": hint[:512],
        "project_dirty_flag": _safe(lambda: general.getChangedFlag(), None),
        "can_undo": last < count - 1,
        "can_redo": last > 0,
    }


def cmd_project_info(a):
    snap_fn = getattr(ui, "getSnapMode", None)
    foc_plug_fn = getattr(ui, "getFocusedPluginName", None)
    perf_fn = getattr(playlist, "getPerformanceModeState", None)
    return {
        "project_title": _safe(lambda: general.getProjectTitle(), ""),
        "project_author": _safe(lambda: general.getProjectAuthor(), ""),
        "project_genre": _safe(lambda: general.getProjectGenre(), ""),
        "safe_to_edit": _safe(lambda: general.safeToEdit(), None),
        "tempo_bpm": _bpm(),
        "playing": _safe(lambda: transport.isPlaying(), None),
        "recording": _safe(lambda: transport.isRecording(), None),
        "song_pos": _safe(lambda: transport.getSongPos(), None),
        "song_pos_hint": _safe(lambda: transport.getSongPosHint(), ""),
        "song_pos_ticks": _safe(
            lambda: transport.getSongPos(midi.SONGLENGTH_ABSTICKS), None
        ),
        "song_length_ms": _safe(lambda: transport.getSongLength(midi.SONGLENGTH_MS), None),
        "loop_mode": _safe(lambda: transport.getLoopMode(), None),
        "ppq": _safe(lambda: general.getRecPPQ(), None),
        "pulses_per_bar": _safe(lambda: general.getRecPPB(), None),
        "time_signature_numerator": _safe(
            lambda: _time_signature_snapshot()["numerator"], None
        ),
        "mixer_track_count": _safe(lambda: _mixer_track_count(), None),
        "channel_count": _safe(lambda: channels.channelCount(True), None),
        "pattern_count": _safe(lambda: patterns.patternCount(), None),
        "playlist_track_count": _safe(lambda: playlist.trackCount(), None),
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
        "undo_history_position": _safe(lambda: general.getUndoHistoryPos(), None),
        "undo_history_count": _safe(lambda: general.getUndoHistoryCount(), None),
        "metronome": _metronome_state(),
        "precount": _precount_state(),
        "wait_for_input": _wait_for_input_state(),
        "snap_mode": _safe(lambda: snap_fn(), None) if callable(snap_fn) else None,
        "focused_plugin_name": _safe(lambda: foc_plug_fn(), None) if callable(foc_plug_fn) else None,
        "performance_mode": _fl_bool(_safe(lambda: perf_fn(), None)) if callable(perf_fn) else None,
    }


def cmd_project_history(a):
    if a:
        raise ValueError("project.history accepts no arguments")
    return {"command": "project.history", **_history_snapshot()}


def cmd_arrangement_selection(a):
    """Return raw selection endpoints without guessing units or presence.

    Image-Line documents selectionStart/selectionEnd as integer times but does
    not document their coordinate system or the no-selection sentinel. Read
    both endpoints twice so the caller can reject a pair that changed during
    this small, non-atomic observation. Do not retry or spin on FL's UI thread.
    """
    if a:
        raise ValueError("arrangement.selection accepts no arguments")
    first_start = _safe(lambda: arrangement.selectionStart(), None)
    first_end = _safe(lambda: arrangement.selectionEnd(), None)
    first_ppq = _safe(lambda: general.getRecPPQ(), None)

    start_hint = None
    end_hint = None
    if first_start is not None:
        start_hint = _safe(
            lambda: arrangement.currentTimeHint(1, int(first_start)), None
        )
    if first_end is not None:
        end_hint = _safe(
            lambda: arrangement.currentTimeHint(1, int(first_end)), None
        )

    second_start = _safe(lambda: arrangement.selectionStart(), None)
    second_end = _safe(lambda: arrangement.selectionEnd(), None)
    second_ppq = _safe(lambda: general.getRecPPQ(), None)
    live_start_fn = getattr(arrangement, "liveSelectionStart", None)

    return {
        "first_raw_start": first_start,
        "first_raw_end": first_end,
        "first_ppq": first_ppq,
        "second_raw_start": second_start,
        "second_raw_end": second_end,
        "second_ppq": second_ppq,
        "start_hint": start_hint,
        "end_hint": end_hint,
        "live_selection_start": _safe(lambda: live_start_fn(), None) if callable(live_start_fn) else None,
    }


def cmd_mixer_list(a):
    """Walk the mixer, yielding between chunks so no single tick runs long.

    This is a generator: the dispatcher registers it as a job and resumes it
    on later idle ticks, which keeps each callback well inside its budget even
    on a full 126-track project.
    """
    n = _mixer_track_count()
    only_used = a.get("only_used", True)
    peaks = a.get("peaks", False)
    limit = a.get("max_tracks")
    tracks = []
    scanned = 0

    for i in range(n):
        t = _track_summary(i, with_slots=True, with_peaks=peaks)
        scanned += 1
        keep = True
        if only_used:
            keep = (
                i == 0
                or t.get("plugins")
                or _has_custom_name(t.get("name"))
                or t.get("armed")
                or t.get("solo")
                or t.get("muted")
                or t.get("selected")
                or t.get("enabled") is False
                or t.get("slots_enabled") is False
                or t.get("polarity_reversed")
                or t.get("channels_swapped")
                or (t.get("volume") is not None and abs(t["volume"] - 0.8) > 1e-4)
                or (t.get("pan") is not None and abs(t["pan"]) > 1e-4)
            )
        if keep:
            tracks.append(t)
            if limit and len(tracks) >= int(limit):
                break
        if scanned % TRACKS_PER_TICK == 0:
            yield  # hand FL's thread back before starting the next chunk

    active_fx_fn = getattr(mixer, "getActiveEffectIndex", None)
    track_count_v2_fn = getattr(mixer, "getTrackCount", None)
    return {
        "track_count": n,
        "scanned": scanned,
        "tracks": tracks,
        "active_effect_index": _safe(lambda: active_fx_fn(), None) if callable(active_fx_fn) else None,
        "track_count_v2": _safe(lambda: track_count_v2_fn(), None) if callable(track_count_v2_fn) else None,
    }


def cmd_mixer_peaks(a):
    """Return a lightweight mixer peak frame for persistent host metering."""
    unknown = set(a) - {"only_used", "max_tracks"}
    if unknown:
        raise ValueError(
            "mixer.peaks received unsupported arguments: %s"
            % ", ".join(sorted(unknown))
        )
    only_used = a.get("only_used", True)
    if type(only_used) is not bool:
        raise ValueError("only_used must be true or false")
    total = _mixer_track_count()
    maximum = _strict_integer(a.get("max_tracks", total), "max_tracks")
    if maximum < 1 or maximum > total:
        raise ValueError("max_tracks must be within 1..%d" % total)
    rows = []
    for i in range(maximum):
        name = _safe(lambda: mixer.getTrackName(i), "") or ""
        left = _safe(lambda: mixer.getTrackPeaks(i, midi.PEAK_L), None)
        right = _safe(lambda: mixer.getTrackPeaks(i, midi.PEAK_R), None)
        has_peak = (
            isinstance(left, (int, float)) and not isinstance(left, bool) and left > 0
        ) or (
            isinstance(right, (int, float)) and not isinstance(right, bool) and right > 0
        )
        if not only_used or i == 0 or _has_custom_name(name) or has_peak:
            rows.append({
                "track": i,
                "name": name,
                "volume": _safe(lambda: mixer.getTrackVolume(i), None),
                "volume_db": _safe_db(lambda: mixer.getTrackVolume(i, 1)),
                "muted": _safe(lambda: mixer.isTrackMuted(i), None),
                "peak_l": left,
                "peak_r": right,
            })
        if (i + 1) % 16 == 0 and i + 1 < maximum:
            yield
    return {
        "command": "mixer.peaks",
        "session_fingerprint": SESSION_FINGERPRINT,
        "observed_idle_tick": _idle_tick,
        "playing": _safe(lambda: bool(transport.isPlaying()), None),
        "song_position": _safe(lambda: transport.getSongPos(), None),
        "track_count": total,
        "scanned_track_count": maximum,
        "partial": maximum < total,
        "only_used": only_used,
        "tracks": rows,
    }


def cmd_mixer_track(a):
    i = _mixer_track_index(a["track"])
    t = _track_summary(i, with_slots=True, with_peaks=True)
    t["eq"] = cmd_mixer_eq_get({"track": i})
    routes = []
    for d in range(_mixer_track_count()):
        if d == i:
            continue
        if _safe(lambda: mixer.getRouteSendActive(i, d), False):
            routes.append(
                {"to": d, "name": _safe(lambda: mixer.getTrackName(d), ""),
                 "level": _safe(lambda: mixer.getRouteToLevel(i, d), None)}
            )
    t["routes"] = routes
    valid_fn = getattr(mixer, "isTrackPluginValid", None)
    if callable(valid_fn):
        for entry in t.get("plugins") or []:
            slot = entry.get("slot")
            if isinstance(slot, int) and not isinstance(slot, bool):
                entry["plugin_valid"] = _fl_bool(_safe(lambda s=slot: valid_fn(i, s), None))
    return t


def _first_float(s):
    """Pull the first signed number out of a display string like '-18.0 dB'."""
    num = ""
    seen_digit = False
    for ch in s:
        if ch.isdigit():
            num += ch
            seen_digit = True
        elif ch in "-+" and not num:
            num += ch
        elif ch == "." and seen_digit and "." not in num:
            num += ch
        elif seen_digit:
            break
        else:
            num = ""
    try:
        return float(num)
    except ValueError:
        return None


_DISPLAY_UNITS = {
    "hz": ("Hz", "frequency", 1.0), "khz": ("kHz", "frequency", 1000.0),
    "ms": ("ms", "time", 0.001), "s": ("seconds", "time", 1.0),
    "sec": ("seconds", "time", 1.0), "second": ("seconds", "time", 1.0),
    "seconds": ("seconds", "time", 1.0), "db": ("dB", "decibels", 1.0),
    "%": ("percent", "percent", 1.0), "percent": ("percent", "percent", 1.0),
    "ratio": ("ratio", "ratio", 1.0),
}


def _normalize_display_unit(value):
    if value is None:
        return None
    if not isinstance(value, str) or value.strip().lower() not in _DISPLAY_UNITS:
        raise ValueError("target_unit must be Hz, kHz, ms, seconds, dB, percent or ratio")
    return _DISPLAY_UNITS[value.strip().lower()][0]


def _display_value_in_unit(text, target_unit):
    # Keep conversion identical to the host's contracts.display_value_in_unit.
    # Every solver observation is normalized, even if FL changes suffixes
    # between its millisecond/second or Hz/kHz display ranges.
    _normalize_display_unit(target_unit)
    wanted = _DISPLAY_UNITS[target_unit.strip().lower()]
    match = re.fullmatch(r"\s*([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))\s*(.*?)\s*", text or "")
    if match is None:
        raise ValueError("parameter display has no supported numeric unit value")
    value = float(match.group(1))
    suffix = match.group(2).strip().lower()
    if wanted[1] == "ratio" and (not suffix or suffix.startswith(":")):
        if suffix:
            try:
                denominator = float(suffix[1:].strip())
            except ValueError:
                raise ValueError("parameter ratio display is malformed")
            if not math.isfinite(denominator) or denominator <= 0.0:
                raise ValueError("parameter ratio denominator must be positive")
            value /= denominator
    else:
        observed = _DISPLAY_UNITS.get(suffix)
        if observed is None or observed[1] != wanted[1]:
            raise ValueError("parameter display unit does not match target_unit")
        value *= observed[2] / wanted[2]
    if not math.isfinite(value):
        raise ValueError("parameter display value must be finite")
    return value


def cmd_mixer_eq_get(a):
    i = int(a["track"])
    bands = []
    n = _safe(lambda: mixer.getEqBandCount(), 3) or 3
    for b in range(n):
        bands.append(
            {
                "band": b,
                "gain": _safe(lambda: mixer.getEqGain(i, b), None),
                "gain_db": _safe(lambda: mixer.getEqGain(i, b, 1), None),
                "freq": _safe(lambda: mixer.getEqFrequency(i, b), None),
                "freq_hz": _safe(lambda: mixer.getEqFrequency(i, b, 1), None),
                "bandwidth": _safe(lambda: mixer.getEqBandwidth(i, b), None),
            }
        )
    return {"track": i, "band_count": n, "bands": bands}


def _plugin_target(a, writing=False):
    kind = a.get("target_kind", "mixer_effect")
    if kind == "legacy":
        kind = "mixer_effect"
    if kind == "mixer_effect":
        if a.get("use_global_index", False) is not False:
            raise ValueError("mixer_effect targets require use_global_index=false")
        if "channel" in a:
            raise ValueError(
                "mixer_effect targets use track and slot, never channel"
            )
        track = _lean_track(a) if writing else _mixer_track_index(a["track"])
        slot = _effect_slot_index(a.get("slot", -1), track)
        return {
            "target_kind": "mixer_effect",
            "index": track,
            "track": track,
            "slot": slot,
            "use_global_index": False,
        }
    if kind == "channel_generator":
        if a.get("use_global_index") is not True:
            raise ValueError(
                "channel_generator targets require use_global_index=true"
            )
        if "track" in a:
            raise ValueError(
                "channel_generator targets use channel, never mixer track"
        )
        _require_global_scope(a)
        channel = _channel_index(a.get("channel"))
        if "slot" in a:
            generator_slot = a["slot"]
            if (
                isinstance(generator_slot, bool)
                or not isinstance(generator_slot, int)
                or generator_slot != -1
            ):
                raise ValueError("channel_generator targets require integer slot=-1")
        return {
            "target_kind": "channel_generator",
            "index": channel,
            "channel": channel,
            "slot": -1,
            "use_global_index": True,
            "index_scope": "global",
        }
    raise ValueError(
        "target_kind must be 'mixer_effect' or 'channel_generator'"
    )


def _plugin_target_report(target):
    report = {
        "target_kind": target["target_kind"],
        "slot": target["slot"],
        "use_global_index": target["use_global_index"],
    }
    if target["target_kind"] == "channel_generator":
        report["channel"] = target["channel"]
        report["index_scope"] = "global"
    else:
        report["track"] = target["track"]
    return report


def _plugin_name_at(
    index, slot, use_global_index, *, current=False, param_index=0, flag=None
):
    """Read one plug-in-owned name without turning unsupported into a blank."""
    if flag is None:
        flag = getattr(midi, "FPN_Preset", 6)
    if current:
        param_index = getattr(midi, "GPN_GetCurrentPreset", -1)
    try:
        value = plugins.getName(
            index,
            slot,
            flag,
            param_index,
            use_global_index,
        )
    except Exception:
        return None, False
    if value is None:
        return None, False
    if not isinstance(value, str) or len(value) > MAX_PLUGIN_PRESET_NAME_LENGTH:
        return None, False
    return value, True


def _plugin_preset_count(index, slot, use_global_index):
    count = _strict_integer(
        plugins.getPresetCount(index, slot, use_global_index),
        "plug-in preset count",
    )
    if count < 0 or count > 1000000:
        raise ValueError("FL reported a plug-in preset count outside 0..1000000")
    return count


def _plugin_observation(target):
    """Return the live product identity used by preset target guards."""
    index = target["index"]
    slot = target["slot"]
    use_global = target["use_global_index"]
    name = _safe(
        lambda: plugins.getPluginName(index, slot, False, use_global), ""
    ) or ""
    user_name = _safe(
        lambda: plugins.getPluginName(index, slot, True, use_global), ""
    ) or ""
    param_count = _safe(
        lambda: plugins.getParamCount(index, slot, use_global), 0
    )
    mix_level = None if use_global else _safe(
        lambda: mixer.getPluginMixLevel(index, slot), None
    )
    return {
        **_plugin_target_report(target),
        "plugin": name,
        "plugin_user_name": user_name,
        "param_count": param_count,
        "mix_level": mix_level,
        "target_fingerprint": _plugin_target_fingerprint(
            target, name, user_name, param_count
        ),
    }


def _current_preset_state(index, slot, use_global_index):
    name, supported = _plugin_name_at(
        index, slot, use_global_index, current=True
    )
    if not supported:
        return {"name": None, "index": None, "identity_status": "unsupported"}
    if name == "":
        return {"name": "", "index": None, "identity_status": "blank"}
    return {"name": name, "index": None, "identity_status": "stable"}


def _plugin_target_fingerprint(target, name, _user_name, param_count):
    """Hash the address and stable product identity, never mutable labels."""
    return _sha256_json({
        "target": _plugin_target_report(target),
        "plugin": name,
        "param_count": param_count,
    })


def _parameter_map_observation(target):
    """Capture readable product metadata, not a durable plug-in instance ID."""
    if _project_loading:
        raise ValueError("project loading; parameter map is unavailable")
    if not plugins.isValid(target["index"], target["slot"], target["use_global_index"]):
        raise ValueError("parameter map target is no longer available")
    # Unlike the permissive inventory helper, fail closed when an identity
    # getter fails. A fallback blank name or zero count cannot be a proof.
    name = plugins.getPluginName(target["index"], target["slot"], False,
                                 target["use_global_index"])
    count = plugins.getParamCount(target["index"], target["slot"],
                                   target["use_global_index"])
    if not isinstance(name, str) or not name or type(count) is not int or count < 0:
        raise ValueError("parameter map product identity is unavailable")
    return {"plugin": name, "param_count": count,
            "target_fingerprint": _plugin_target_fingerprint(target, name, None, count)}


def _check_parameter_map_identity(target, session, observation):
    if SESSION_FINGERPRINT != session or _project_loading:
        raise ValueError("project session changed during parameter map; discard the map")
    current = _parameter_map_observation(target)
    if current != observation:
        raise ValueError("plugin identity changed during parameter map; discard the map")


def cmd_plugin_params(a):
    target = _plugin_target(a)
    track = target["index"]
    slot = target["slot"]
    use_global = target["use_global_index"]
    if not _safe(lambda: plugins.isValid(track, slot, use_global), False):
        raise ValueError("no plugin at requested %s target" % target["target_kind"])
    map_session = SESSION_FINGERPRINT
    map_observation = _parameter_map_observation(target)
    count = map_observation["param_count"]
    limit = int(a.get("limit", 128))
    offset = int(a.get("offset", 0))
    if limit < 1 or limit > MAX_PARAM_SCAN:
        raise ValueError("parameter scan limit must be 1..%d" % MAX_PARAM_SCAN)
    if offset < 0:
        raise ValueError("parameter scan offset must be non-negative")
    name_filter = (a.get("filter") or "").strip().lower()
    skip_padding = a.get("skip_padding", True)
    params = []
    padding = 0
    for p in range(offset, min(count, offset + limit)):
        pname = _safe(
            lambda: plugins.getParamName(p, track, slot, use_global), ""
        ) or ""
        pdisp = _safe(
            lambda: plugins.getParamValueString(p, track, slot, use_global), ""
        ) or ""
        if skip_padding and _is_padding(pname, pdisp):
            padding += 1
        elif name_filter and name_filter not in pname.lower():
            pass
        else:
            params.append(
                {
                    "index": p,
                    "name": pname,
                    "value": _safe(
                        lambda: plugins.getParamValue(p, track, slot, use_global), None
                    ),
                    "display": pdisp,
                }
            )
        # Yield on indices examined rather than on rows kept. A padded VST map
        # is mostly filler, and counting only kept rows meant a page of a
        # sparse plug-in read every one of its indices inside a single idle
        # tick, which is the overrun the chunking exists to prevent.
        if (p - offset + 1) % PARAMS_PER_TICK == 0:
            yield
            _check_parameter_map_identity(target, map_session, map_observation)
    _check_parameter_map_identity(target, map_session, map_observation)
    color_fn = getattr(plugins, "getColor", None)
    plugin_color = _safe(lambda: color_fn(track, slot, 0, use_global), None) if callable(color_fn) else None
    return {
        "command": "plugin.params",
        **_plugin_target_report(target),
        **map_observation,
        "session_fingerprint": map_session,
        "map_identity_guard_version": 1,
        "target_fingerprint_stable": True,
        "param_count": count,
        "returned": len(params),
        "padding_skipped": padding,
        "plugin_color": plugin_color,
        "params": params,
    }


def cmd_plugin_preset_count(a):
    target = _plugin_target(a)
    index = target["index"]
    slot = target["slot"]
    use_global = target["use_global_index"]
    if not _safe(lambda: plugins.isValid(index, slot, use_global), False):
        raise ValueError("no plugin at requested %s target" % target["target_kind"])
    count = _plugin_preset_count(index, slot, use_global)
    observation = _plugin_observation(target)
    return {
        "command": "plugin.preset_count",
        **observation,
        "preset_count": count,
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
    }


def cmd_plugin_presets(a):
    """Return a bounded, deterministic page of plug-in preset names."""
    allowed = {
        "target_kind", "track", "channel", "slot", "use_global_index",
        "index_scope", "allow_master", "start", "limit",
        "include_current", "include_empty_names",
    }
    unknown = set(a) - allowed
    if unknown:
        raise ValueError(
            "plugin.presets received unknown arguments: %s"
            % ", ".join(sorted(unknown))
        )
    target = _plugin_target(a)
    index = target["index"]
    slot = target["slot"]
    use_global = target["use_global_index"]
    if not _safe(lambda: plugins.isValid(index, slot, use_global), False):
        raise ValueError("no plugin at requested %s target" % target["target_kind"])
    count = _plugin_preset_count(index, slot, use_global)
    start = _strict_integer(a.get("start", 0), "preset page start")
    limit = _strict_integer(a.get("limit", 64), "preset page limit")
    if start < 0 or start > count:
        raise ValueError("preset page start must be within 0..%d" % count)
    if limit < 1 or limit > MAX_PRESET_PAGE:
        raise ValueError("preset page limit must be within 1..%d" % MAX_PRESET_PAGE)
    include_current = a.get("include_current", True)
    include_empty = a.get("include_empty_names", False)
    if type(include_current) is not bool:
        raise ValueError("include_current must be true or false")
    if type(include_empty) is not bool:
        raise ValueError("include_empty_names must be true or false")

    observation = _plugin_observation(target)
    current = {"name": None, "index": None, "identity_status": "not_requested"}
    warnings = []
    if include_current:
        current = _current_preset_state(index, slot, use_global)
        if current["identity_status"] == "unsupported":
            warnings.append("FL did not expose a current preset name getter")

    # A page never emits a full preset catalog. For modest catalogs we can
    # nevertheless resolve the current index without making it part of the
    # response; larger catalogs remain explicitly unresolved.
    current_matches = []
    all_names = {}
    truncated = False
    truncated_by = None
    if include_current and current["identity_status"] == "stable":
        if count <= MAX_PRESET_ENUMERATION:
            enumeration_complete = True
            for preset_index in range(count):
                name, supported = _plugin_name_at(
                    index, slot, use_global, param_index=preset_index
                )
                if not supported:
                    truncated = True
                    truncated_by = "unsupported"
                    enumeration_complete = False
                    warnings.append(
                        "FL stopped preset enumeration before resolving the current index"
                    )
                    break
                all_names[preset_index] = name
                if name == current["name"]:
                    current_matches.append(preset_index)
                if (preset_index + 1) % PRESETS_PER_TICK == 0 and preset_index + 1 < count:
                    yield
            if current["identity_status"] == "stable" and enumeration_complete:
                if len(current_matches) == 1:
                    current["index"] = current_matches[0]
                elif len(current_matches) > 1:
                    current["identity_status"] = "ambiguous"
                    current["index"] = None
                    warnings.append("current preset name is duplicated")
                else:
                    current["identity_status"] = "unresolved"
                    current["index"] = None
                    warnings.append("current preset name was not found in the preset list")
        else:
            truncated = True
            truncated_by = "max_enumeration"
            warnings.append(
                "preset catalog exceeds the bounded identity-resolution scan; current name is stable but index is unknown"
            )

    page_end = min(count, start + limit)
    rows = []
    blank_indices = []
    page_names = {}
    page_examined = 0
    if start < page_end:
        # Reuse the bounded identity scan where possible. Otherwise only the
        # requested page is touched, preserving deterministic pagination.
        for preset_index in range(start, page_end):
            if preset_index in all_names:
                name = all_names[preset_index]
                supported = True
            else:
                name, supported = _plugin_name_at(
                    index, slot, use_global, param_index=preset_index
                )
            page_examined += 1
            if not supported:
                truncated = True
                truncated_by = "unsupported"
                warnings.append("FL did not expose preset names for the requested page")
                break
            page_names[preset_index] = name
            if name == "":
                blank_indices.append(preset_index)
                if include_empty:
                    rows.append({"index": preset_index, "name": name})
            else:
                rows.append({"index": preset_index, "name": name})
            if page_examined % PRESETS_PER_TICK == 0 and preset_index + 1 < page_end:
                yield

    duplicate_names = sorted({
        name for name in page_names.values()
        if name and list(page_names.values()).count(name) > 1
    })
    if duplicate_names:
        warnings.append("the requested preset page contains duplicate names")
    for row in rows:
        row["is_current"] = (
            current.get("identity_status") == "stable"
            and current.get("index") == row["index"]
        )
    page_complete = not truncated and page_end == count
    has_more = start + limit < count
    return {
        "command": "plugin.presets",
        **observation,
        "preset_count": count,
        "start": start,
        "limit": limit,
        "scanned_count": (
            count if all_names and not truncated else page_examined
        ),
        "returned_count": len(rows),
        "has_more": has_more,
        "next_start": start + limit if has_more else None,
        "presets": rows,
        "current_preset_name": current.get("name"),
        "current_preset_index": current.get("index"),
        "current_preset_status": current.get("identity_status"),
        "duplicate_names": duplicate_names,
        "blank_name_indices": blank_indices,
        "partial": not page_complete,
        "truncated": truncated,
        "truncated_by": truncated_by,
        "session_fingerprint": SESSION_FINGERPRINT,
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
        "warnings": warnings,
    }


def cmd_plugin_current_preset(a):
    """Read current preset identity, resolving an index only when unique."""
    page = yield from cmd_plugin_presets({
        **a,
        "start": 0,
        "limit": MAX_PRESET_PAGE,
        "include_current": True,
        "include_empty_names": True,
    })
    return {
        "command": "plugin.current_preset",
        "target_kind": page["target_kind"],
        "track": page.get("track"),
        "channel": page.get("channel"),
        "slot": page["slot"],
        "use_global_index": page["use_global_index"],
        "index_scope": page.get("index_scope"),
        "plugin": page["plugin"],
        "plugin_user_name": page["plugin_user_name"],
        "param_count": page["param_count"],
        "mix_level": page.get("mix_level"),
        "preset_count": page["preset_count"],
        "current_preset_name": page["current_preset_name"],
        "current_preset_index": page["current_preset_index"],
        "current_preset_status": page["current_preset_status"],
        "target_fingerprint": page["target_fingerprint"],
        "session_fingerprint": page["session_fingerprint"],
        "unsaved_changes": page.get("unsaved_changes"),
        "warnings": page.get("warnings", []),
    }


def cmd_plugin_pad_map(a):
    """Read a generic plug-in pad map with explicit unsupported values."""
    allowed = {
        "target_kind", "track", "channel", "slot", "use_global_index",
        "index_scope", "allow_master",
    }
    unknown = set(a) - allowed
    if unknown:
        raise ValueError(
            "plugin.pad_map received unknown arguments: %s"
            % ", ".join(sorted(unknown))
        )
    target = _plugin_target(a)
    index = target["index"]
    slot = target["slot"]
    use_global = target["use_global_index"]
    if not _safe(lambda: plugins.isValid(index, slot, use_global), False):
        raise ValueError("no plugin at requested %s target" % target["target_kind"])
    observation = _plugin_observation(target)
    count_marker = object()
    try:
        raw_count = plugins.getPadInfo(
            index,
            slot,
            getattr(midi, "PAD_Count", 0),
            -1,
            use_global,
        )
    except Exception:
        raw_count = count_marker
    if raw_count is count_marker:
        return {
            "command": "plugin.pad_map",
            **observation,
            "pad_count": 0,
            "pads": [],
            "complete": False,
            "session_fingerprint": SESSION_FINGERPRINT,
            "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
            "warnings": ["FL did not expose the pad-map API for this plug-in"],
        }
    count = _strict_integer(raw_count, "pad count")
    if count < 0 or count > MAX_PAD_COUNT:
        raise ValueError("FL reported a pad count outside 0..%d" % MAX_PAD_COUNT)
    pads = []
    warnings = []
    for pad_index in range(count):
        def pad_value(option, default=None):
            try:
                return plugins.getPadInfo(
                    index, slot, option, pad_index, use_global
                )
            except Exception:
                return default

        semitone = pad_value(getattr(midi, "PAD_Semitone", 1), None)
        if isinstance(semitone, bool) or not isinstance(semitone, int) or not 0 <= semitone <= 127:
            semitone = None
        color = _fl_color_word(pad_value(getattr(midi, "PAD_Color", 2), None))
        empty = _fl_bool(pad_value(getattr(midi, "PAD_Empty", 3), None))
        muted = _fl_bool(pad_value(getattr(midi, "PAD_Muted", 4), None))
        semitone_name = None
        if semitone is not None:
            semitone_name, supported = _plugin_name_at(
                index,
                slot,
                use_global,
                param_index=semitone,
                flag=getattr(midi, "FPN_Semitone", 2),
            )
            if not supported:
                semitone_name = None
        pads.append({
            "pad_index": pad_index,
            "semitone": semitone,
            "color": color,
            "empty": empty,
            "muted": muted,
            "semitone_name": semitone_name,
        })
        if (pad_index + 1) % PADS_PER_TICK == 0 and pad_index + 1 < count:
            yield
    if any(pad["semitone_name"] is None for pad in pads if pad["semitone"] is not None):
        warnings.append("FL did not report semitone names for every mapped pad")
    return {
        "command": "plugin.pad_map",
        **observation,
        "pad_count": count,
        "pads": pads,
        "complete": True,
        "session_fingerprint": SESSION_FINGERPRINT,
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
        "warnings": warnings,
    }


def _preset_selection_request(a):
    """Normalize selection aliases while keeping the bridge input bounded."""
    name = a.get("preset_name", a.get("name"))
    index = a.get("preset_index", a.get("index"))
    if name is not None:
        if not isinstance(name, str) or not name:
            raise ValueError("preset_name must be a non-empty exact text value")
        if len(name) > MAX_PLUGIN_PRESET_NAME_LENGTH:
            raise ValueError("preset_name is too long")
    if index is not None:
        index = _strict_integer(index, "preset_index")
        if index < 0:
            raise ValueError("preset_index must be non-negative")
    if name is None and index is None:
        raise ValueError("preset_name or preset_index is required")
    if "name" in a and "preset_name" in a and a["name"] != a["preset_name"]:
        raise ValueError("name and preset_name disagree")
    if "index" in a and "preset_index" in a and a["index"] != a["preset_index"]:
        raise ValueError("index and preset_index disagree")
    return name, index


def _preset_expected_current(a):
    expected = a.get("expected_current", a.get("expected_before"))
    if expected is not None and not isinstance(expected, dict):
        raise ValueError("expected_current must be an object")
    expected = {} if expected is None else expected
    allowed = {"name", "index", "current_preset_name", "current_preset_index"}
    unknown = set(expected) - allowed
    if unknown:
        raise ValueError(
            "expected_current has unsupported fields: %s"
            % ", ".join(sorted(unknown))
        )
    name = expected.get("name", expected.get("current_preset_name"))
    index = expected.get("index", expected.get("current_preset_index"))
    if name is not None and (not isinstance(name, str) or len(name) > MAX_PLUGIN_PRESET_NAME_LENGTH):
        raise ValueError("expected current preset name must be text")
    if index is not None:
        index = _strict_integer(index, "expected current preset index")
        if index < 0:
            raise ValueError("expected current preset index must be non-negative")
    return name, index


def cmd_plugin_select_preset(a):
    """Select one exact preset using a bounded later-tick navigation loop."""
    allowed = {
        "target_kind", "track", "channel", "slot", "use_global_index",
        "index_scope", "allow_master", "preset_name", "preset_index", "name",
        "index", "expected_current", "expected_before", "target_fingerprint",
        "max_navigation_steps", "settle_tick_limit", "session_fingerprint",
    }
    unknown = set(a) - allowed
    if unknown:
        raise ValueError(
            "plugin.select_preset received unknown arguments: %s"
            % ", ".join(sorted(unknown))
        )
    target = _plugin_target(a, writing=True)
    index = target["index"]
    slot = target["slot"]
    use_global = target["use_global_index"]
    if not _safe(lambda: plugins.isValid(index, slot, use_global), False):
        raise ValueError("no plugin at requested %s target" % target["target_kind"])
    _check_session_precondition(a)
    requested_name, requested_index = _preset_selection_request(a)
    name_was_requested = requested_name is not None
    expected_name, expected_index = _preset_expected_current(a)
    max_steps = _strict_integer(
        a.get("max_navigation_steps", 64), "max_navigation_steps"
    )
    settle_ticks = _strict_integer(
        a.get("settle_tick_limit", 1), "settle_tick_limit"
    )
    if max_steps < 0 or max_steps > MAX_PRESET_NAVIGATION_STEPS:
        raise ValueError(
            "max_navigation_steps must be within 0..%d"
            % MAX_PRESET_NAVIGATION_STEPS
        )
    if settle_ticks < 1 or settle_ticks > MAX_PRESET_SETTLE_TICKS:
        raise ValueError(
            "settle_tick_limit must be within 1..%d" % MAX_PRESET_SETTLE_TICKS
        )
    before_observation = _plugin_observation(target)
    wanted_target_fp = a.get("target_fingerprint")
    if wanted_target_fp is not None:
        if (
            not isinstance(wanted_target_fp, str)
            or len(wanted_target_fp) != 64
            or any(c not in "0123456789abcdef" for c in wanted_target_fp)
        ):
            raise ValueError("target_fingerprint must be 64 lowercase hex characters")
        if wanted_target_fp != before_observation["target_fingerprint"]:
            raise ValueError(
                "target fingerprint precondition failed; re-read the plug-in target"
            )

    count = _plugin_preset_count(index, slot, use_global)
    if count < 1:
        raise ValueError("plug-in exposes no selectable presets")
    before = _current_preset_state(index, slot, use_global)
    # A plug-in whose sound was changed by hand may report an empty preset name. Its place in the list is then unknown:
    # one step to the next preset gives it a name again, and the way to the requested preset is counted from there.
    from_blank = before["identity_status"] == "blank"
    if before["identity_status"] != "stable" and not from_blank:
        raise ValueError(
            "plug-in does not expose a stable current preset identity; selection refused"
        )
    if expected_name is not None and before["name"] != expected_name:
        raise ValueError("expected current preset name precondition failed")

    # Resolve the requested exact name/index. Name requests require a complete
    # bounded scan to reject duplicate names before any dispatch. Index requests
    # need only read the addressed row, but still require a current index map so
    # the after-readback can prove the exact index. If FL refuses indexed name
    # reads, a name-only request may use the bounded fallback below; it proves
    # uniqueness by observing one complete reported-name cycle rather than by
    # guessing from the first matching readback.
    names = {}
    matches = []
    fallback_mode = False
    enumeration_warning = None
    if requested_name is not None and count > MAX_PRESET_ENUMERATION and requested_index is None:
        raise ValueError(
            "preset catalog exceeds the bounded exact-name resolution limit"
        )
    if requested_name is not None or requested_index is not None:
        if requested_index is not None:
            if requested_index >= count:
                raise ValueError("preset_index is outside the reported preset count")
            target_name, supported = _plugin_name_at(
                index, slot, use_global, param_index=requested_index
            )
            if not supported or not target_name:
                raise ValueError("requested preset index has no stable name")
            names[requested_index] = target_name
            if requested_name is not None and target_name != requested_name:
                raise ValueError("preset_name and preset_index identify different presets")
            requested_name = target_name
        if requested_name is not None and name_was_requested and requested_index is None:
            for preset_index in range(count):
                if preset_index in names:
                    name = names[preset_index]
                    supported = True
                else:
                    name, supported = _plugin_name_at(
                        index, slot, use_global, param_index=preset_index
                    )
                    if supported:
                        names[preset_index] = name
                if not supported:
                    if requested_index is not None:
                        raise ValueError("FL did not expose a stable exact preset name")
                    fallback_mode = True
                    enumeration_warning = (
                        "FL did not expose indexed preset names; using a bounded "
                        "current-name cycle for exact-name verification"
                    )
                    break
                if name == requested_name:
                    matches.append(preset_index)
                if (preset_index + 1) % PRESETS_PER_TICK == 0 and preset_index + 1 < count:
                    yield
            if not fallback_mode and len(matches) != 1:
                raise ValueError(
                    "requested preset name is ambiguous or absent; provide an exact index"
                )
            if not fallback_mode and requested_index is not None and matches[0] != requested_index:
                raise ValueError("requested preset index does not resolve to the requested name")
            if not fallback_mode:
                requested_index = matches[0]

    # Resolve the current index where possible. A missing map is safe for a
    # unique-name fallback, but not for an index request.
    current_matches = []
    if not fallback_mode and count <= MAX_PRESET_ENUMERATION:
        for preset_index in range(count):
            if preset_index in names:
                name = names[preset_index]
                supported = True
            else:
                name, supported = _plugin_name_at(
                    index, slot, use_global, param_index=preset_index
                )
                if supported:
                    names[preset_index] = name
            if not supported:
                break
            if name == before["name"]:
                current_matches.append(preset_index)
            if (preset_index + 1) % PRESETS_PER_TICK == 0 and preset_index + 1 < count:
                yield
    if from_blank:
        if fallback_mode or requested_index is None or count > MAX_PRESET_ENUMERATION or len(names) != count:
            raise ValueError("the current preset has no name and the preset list cannot be read whole; selection refused")
        if max_steps < 1:
            raise ValueError("max_navigation_steps must be at least 1 when the current preset has no name")
    elif len(current_matches) == 1:
        before["index"] = current_matches[0]
    elif requested_index is not None:
        raise ValueError("current preset index could not be resolved unambiguously")

    if expected_index is not None and before.get("index") != expected_index:
        raise ValueError("expected current preset index precondition failed")

    if requested_name is None or requested_name == "":
        raise ValueError("requested preset has no stable exact name")
    if not fallback_mode and before.get("name") == requested_name and (
        requested_index is None or before.get("index") == requested_index
    ):
        return {
            "command": "plugin.select_preset",
            **before_observation,
            "preset_count": count,
            "requested_preset_name": requested_name,
            "requested_preset_index": requested_index,
            "before": before,
            "after": dict(before),
            "outcome": "verified",
            "verified": True,
            "navigation_direction": "none",
            "navigation_steps": 0,
            "max_navigation_steps": max_steps,
            "settle_tick_limit": settle_ticks,
            "undo_point_created": False,
            "session_fingerprint": SESSION_FINGERPRINT,
            "session_precondition_applied": a.get("session_fingerprint") is not None,
            "expected_before_applied": expected_name is not None or expected_index is not None,
            "project_saved": False,
            "warnings": [],
        }

    direction = "next"
    planned_steps = None
    origin_index, origin_step = before.get("index"), 0    # a preset whose place is known, and the step that stood on it
    if from_blank:
        planned_steps = 1          # the rest is counted after the first step
    elif before.get("index") is not None and requested_index is not None:
        current_index = before["index"]
        forward = (requested_index - current_index) % count
        backward = (current_index - requested_index) % count
        if forward <= backward:
            direction = "next"
            planned_steps = forward
        else:
            direction = "prev"
            planned_steps = backward
    elif fallback_mode:
        direction = "fallback_next"
        planned_steps = max_steps
    else:
        # This is reached only when a future resolver leaves the current index
        # unknown. Refuse rather than silently turning an exact request into a
        # name-only mutation.
        raise ValueError("current preset index could not be resolved unambiguously")
    if planned_steps > max_steps:
        raise ValueError(
            "shortest preset navigation exceeds max_navigation_steps"
        )
    if planned_steps == 0:
        return {
            "command": "plugin.select_preset",
            **before_observation,
            "preset_count": count,
            "requested_preset_name": requested_name,
            "requested_preset_index": requested_index,
            "before": before,
            "after": dict(before),
            "outcome": "not_reached",
            "verified": False,
            "navigation_direction": direction,
            "navigation_steps": 0,
            "max_navigation_steps": max_steps,
            "settle_tick_limit": settle_ticks,
            "undo_point_created": False,
            "session_fingerprint": SESSION_FINGERPRINT,
            "session_precondition_applied": a.get("session_fingerprint") is not None,
            "expected_before_applied": expected_name is not None or expected_index is not None,
            "project_saved": False,
            "warnings": [
                *([enumeration_warning] if enumeration_warning is not None else []),
                "maximum preset navigation steps is zero; no dispatch was attempted",
            ],
        }

    undone = _save_undo(
        "Universal Bridge: select preset %s" % requested_name
    )
    warnings = []
    if enumeration_warning is not None:
        warnings.append(enumeration_warning)
    if undone is None:
        warnings.append("FL did not expose enough undo history evidence to confirm an undo point")
    elif undone:
        warnings.append(
            "FL undo evidence confirms a history change; preset navigation may create more than one level"
        )
    # ``after`` is initialized so a zero-step bounded request still returns a
    # truthful receipt instead of raising an unbound-local error. In fallback
    # mode a name match is not enough by itself: complete one reported-count
    # cycle and ensure the requested name occurred only at the cycle endpoint.
    after = dict(before)
    fallback_first_match = (
        0 if fallback_mode and before.get("name") == requested_name else None
    )
    fallback_target_hits = 1 if fallback_first_match is not None else 0
    fallback_completion_step = (
        count if fallback_first_match is not None else None
    )
    steps = 0
    while steps < planned_steps:
        try:
            _check_session_precondition(a)
            current_observation = _plugin_observation(target)
            if current_observation["target_fingerprint"] != before_observation["target_fingerprint"]:
                after = _current_preset_state(index, slot, use_global)
                warnings.append("plug-in target identity changed during navigation")
                return {
                    "command": "plugin.select_preset",
                    **current_observation,
                    "preset_count": count,
                    "requested_preset_name": requested_name,
                    "requested_preset_index": requested_index,
                    "before": before,
                    "after": after,
                    "outcome": "unknown",
                    "verified": False,
                    "navigation_direction": direction,
                    "navigation_steps": steps,
                    "max_navigation_steps": max_steps,
                    "settle_tick_limit": settle_ticks,
                    "undo_point_created": undone,
                    "session_fingerprint": SESSION_FINGERPRINT,
                    "session_precondition_applied": a.get("session_fingerprint") is not None,
                    "expected_before_applied": expected_name is not None or expected_index is not None,
                "project_saved": False,
                "warnings": warnings,
            }
            if direction in ("next", "fallback_next"):
                plugins.nextPreset(index, slot, use_global)
            else:
                plugins.prevPreset(index, slot, use_global)
        except Exception as exc:
            after = _current_preset_state(index, slot, use_global)
            warnings.append(
                "preset navigation dispatch/readback outcome is unknown: %s" % exc
            )
            return {
                "command": "plugin.select_preset",
                **before_observation,
                "preset_count": count,
                "requested_preset_name": requested_name,
                "requested_preset_index": requested_index,
                "before": before,
                "after": after,
                "outcome": "unknown",
                "verified": False,
                "navigation_direction": direction,
                "navigation_steps": steps,
                "max_navigation_steps": max_steps,
                "settle_tick_limit": settle_ticks,
                "undo_point_created": undone,
                "session_fingerprint": SESSION_FINGERPRINT,
                "session_precondition_applied": a.get("session_fingerprint") is not None,
                "expected_before_applied": expected_name is not None or expected_index is not None,
                "project_saved": False,
                "warnings": warnings,
            }
        steps += 1
        # A dispatch is never evidence. Hand FL its thread for at least one
        # later tick, then permit a bounded extra settle window.
        for _ in range(max(1, settle_ticks)):
            yield
        try:
            _check_session_precondition(a)
        except Exception as exc:
            after = _current_preset_state(index, slot, use_global)
            warnings.append(
                "preset navigation session changed before readback: %s" % exc
            )
            return {
                "command": "plugin.select_preset",
                **before_observation,
                "preset_count": count,
                "requested_preset_name": requested_name,
                "requested_preset_index": requested_index,
                "before": before,
                "after": after,
                "outcome": "unknown",
                "verified": False,
                "navigation_direction": direction,
                "navigation_steps": steps,
                "max_navigation_steps": max_steps,
                "settle_tick_limit": settle_ticks,
                "undo_point_created": undone,
                "session_fingerprint": SESSION_FINGERPRINT,
                "session_precondition_applied": a.get("session_fingerprint") is not None,
                "expected_before_applied": expected_name is not None or expected_index is not None,
                "project_saved": False,
                "warnings": warnings,
            }
        after = _current_preset_state(index, slot, use_global)
        if after["identity_status"] != "stable":
            warnings.append("FL stopped exposing a stable current preset readback")
            return {
                "command": "plugin.select_preset",
                **before_observation,
                "preset_count": count,
                "requested_preset_name": requested_name,
                "requested_preset_index": requested_index,
                "before": before,
                "after": after,
                "outcome": "unknown",
                "verified": False,
                "navigation_direction": direction,
                "navigation_steps": steps,
                "max_navigation_steps": max_steps,
                "settle_tick_limit": settle_ticks,
                "undo_point_created": undone,
                "session_fingerprint": SESSION_FINGERPRINT,
                "session_precondition_applied": a.get("session_fingerprint") is not None,
                "expected_before_applied": expected_name is not None or expected_index is not None,
                "project_saved": False,
                "warnings": warnings,
            }
        after_observation = _plugin_observation(target)
        if after_observation["target_fingerprint"] != before_observation["target_fingerprint"]:
            warnings.append("plug-in target identity changed during navigation")
            return {
                "command": "plugin.select_preset",
                **after_observation,
                "preset_count": count,
                "requested_preset_name": requested_name,
                "requested_preset_index": requested_index,
                "before": before,
                "after": after,
                "outcome": "unknown",
                "verified": False,
                "navigation_direction": direction,
                "navigation_steps": steps,
                "max_navigation_steps": max_steps,
                "settle_tick_limit": settle_ticks,
                "undo_point_created": undone,
                "session_fingerprint": SESSION_FINGERPRINT,
                "session_precondition_applied": a.get("session_fingerprint") is not None,
                "expected_before_applied": expected_name is not None or expected_index is not None,
                "project_saved": False,
                "warnings": warnings,
            }
        # FL does not expose the current preset's numeric index directly.
        # For an explicit index request, however, the complete bounded name
        # map plus the known current index and the exact next/prev step count
        # gives us a deterministic path proof. Keep requiring the live current
        # name readback as a second check, then retain the path-derived index
        # even when that name is duplicated elsewhere in the catalog.
        path_index = None
        if from_blank and steps == 1:
            found = [number for number, name in names.items() if name == after["name"]]
            if len(found) != 1:
                warnings.append("the preset after the first step has no unique name; nothing more was changed")
                break
            origin_index, origin_step = found[0], 1
            forward = (requested_index - origin_index) % count
            backward = (origin_index - requested_index) % count
            direction = "next" if forward <= backward else "prev"
            planned_steps = 1 + min(forward, backward)
            if planned_steps > max_steps:
                after["index"] = origin_index
                warnings.append("the requested preset is %d steps away, more than max_navigation_steps" % planned_steps)
                break
        if (
            not fallback_mode
            and requested_index is not None
            and origin_index is not None
            and direction in ("next", "prev")
        ):
            delta = (steps - origin_step) * (1 if direction == "next" else -1)
            path_index = (origin_index + delta) % count
            expected_path_name = names.get(path_index)
            if expected_path_name is None or after["name"] != expected_path_name:
                warnings.append(
                    "preset navigation path readback did not match the "
                    "deterministic indexed preset path"
                )
                return {
                    "command": "plugin.select_preset",
                    **before_observation,
                    "preset_count": count,
                    "requested_preset_name": requested_name,
                    "requested_preset_index": requested_index,
                    "before": before,
                    "after": after,
                    "outcome": "unknown",
                    "verified": False,
                    "navigation_direction": direction,
                    "navigation_steps": steps,
                    "max_navigation_steps": max_steps,
                    "settle_tick_limit": settle_ticks,
                    "undo_point_created": undone,
                    "session_fingerprint": SESSION_FINGERPRINT,
                    "session_precondition_applied": a.get("session_fingerprint") is not None,
                    "expected_before_applied": expected_name is not None or expected_index is not None,
                "project_saved": False,
                "warnings": warnings,
            }
            after["index"] = path_index
        if names:
            if path_index is None:
                matches_after = [
                    preset_index for preset_index, name in names.items()
                    if name == after["name"]
                ]
                if len(matches_after) == 1:
                    after["index"] = matches_after[0]
                elif len(matches_after) > 1:
                    after["identity_status"] = "ambiguous"
        if fallback_mode and after["name"] == requested_name:
            fallback_target_hits += 1
            if fallback_first_match is None:
                fallback_first_match = steps
                fallback_completion_step = steps + count
            elif fallback_completion_step is not None and steps < fallback_completion_step:
                warnings.append(
                    "bounded fallback observed the requested name more than once; "
                    "preset identity is ambiguous"
                )
                return {
                    "command": "plugin.select_preset",
                    **before_observation,
                    "preset_count": count,
                    "requested_preset_name": requested_name,
                    "requested_preset_index": requested_index,
                    "before": before,
                    "after": after,
                    "outcome": "unknown",
                    "verified": False,
                    "navigation_direction": direction,
                    "navigation_steps": steps,
                    "max_navigation_steps": max_steps,
                    "settle_tick_limit": settle_ticks,
                    "undo_point_created": undone,
                    "session_fingerprint": SESSION_FINGERPRINT,
                    "session_precondition_applied": a.get("session_fingerprint") is not None,
                    "expected_before_applied": expected_name is not None or expected_index is not None,
                    "project_saved": False,
                    "warnings": warnings,
                }
            elif (
                fallback_completion_step is not None
                and steps == fallback_completion_step
                and fallback_target_hits == 2
            ):
                return {
                    "command": "plugin.select_preset",
                    **before_observation,
                    "preset_count": count,
                    "requested_preset_name": requested_name,
                    "requested_preset_index": requested_index,
                    "before": before,
                    "after": after,
                    "outcome": "verified",
                    "verified": True,
                    "navigation_direction": direction,
                    "navigation_steps": steps,
                    "max_navigation_steps": max_steps,
                    "settle_tick_limit": settle_ticks,
                    "undo_point_created": undone,
                    "session_fingerprint": SESSION_FINGERPRINT,
                    "session_precondition_applied": a.get("session_fingerprint") is not None,
                    "expected_before_applied": expected_name is not None or expected_index is not None,
                    "project_saved": False,
                    "warnings": warnings,
                }
        if not fallback_mode and after["name"] == requested_name and (
            requested_index is None or after.get("index") == requested_index
        ):
            return {
                "command": "plugin.select_preset",
                **before_observation,
                "preset_count": count,
                "requested_preset_name": requested_name,
                "requested_preset_index": requested_index,
                "before": before,
                "after": after,
                "outcome": "verified",
                "verified": True,
                "navigation_direction": direction,
                "navigation_steps": steps,
                "max_navigation_steps": max_steps,
                "settle_tick_limit": settle_ticks,
                "undo_point_created": undone,
                "session_fingerprint": SESSION_FINGERPRINT,
                "session_precondition_applied": a.get("session_fingerprint") is not None,
                "expected_before_applied": expected_name is not None or expected_index is not None,
                "project_saved": False,
                "warnings": warnings,
            }

    warnings.append("bounded preset navigation did not reach the requested exact preset")
    return {
        "command": "plugin.select_preset",
        **before_observation,
        "preset_count": count,
        "requested_preset_name": requested_name,
        "requested_preset_index": requested_index,
        "before": before,
        "after": after,
        "outcome": "not_reached",
        "verified": False,
        "navigation_direction": direction,
        "navigation_steps": steps,
        "max_navigation_steps": max_steps,
        "settle_tick_limit": settle_ticks,
        "undo_point_created": undone,
        "session_fingerprint": SESSION_FINGERPRINT,
        "session_precondition_applied": a.get("session_fingerprint") is not None,
        "expected_before_applied": expected_name is not None or expected_index is not None,
        "project_saved": False,
        "warnings": warnings,
    }


def cmd_plugin_scan_params(a):
    """De-pad a whole plug-in inside FL and answer in one round trip.

    `plugin.params` pages, so a client that wants the real parameter map of a
    VST has to ask for page after page. FL reports a padded maximum for a VST3
    - not a count - which can run to thousands of slots, with the real controls
    sparse inside it, clustered at low indices and in scattered pockets. Paging
    that at 128 per request is roughly a thousand SysEx round trips and over a
    minute of latency the first time the plug-in is touched. This walks the
    same range here, on FL's own thread, drops the padding before it ever goes
    on the wire, and replies once.

    Reality is decided by `_is_padding`, the same helper whose verdict
    `plugin.params` counts into `padding_skipped`. The two commands share that
    one rule so they can never disagree about which indices are real.

    Each real parameter comes back with its display string as well as its
    normalised value, because the display is what identifies a control: 0.6855
    says nothing, "20 ms" says which knob this is.

    Arguments, all bounds optional:
        track         mixer track index
        slot          effect slot index, 0..9
        start         first index to examine (default 0)
        end           exclusive last index to examine (default: FL's count)
        max_indices   stop after examining this many indices
        max_results   stop after collecting this many real parameters

    A scan that did not examine every index FL reports comes back with
    truncated=true and truncated_by naming the bound that stopped it, so a
    partial map is never mistaken for a complete one.

    A read. It calls nothing that changes FL, which is why it sits in
    READ_ONLY_COMMANDS next to plugin.params and needs no write flag.
    """
    target = _plugin_target(a)
    track = target["index"]
    slot = target["slot"]
    use_global = target["use_global_index"]
    if not _safe(lambda: plugins.isValid(track, slot, use_global), False):
        raise ValueError("no plugin at requested %s target" % target["target_kind"])
    # What FL claims. For a VST this is a padded maximum and never a count of
    # the parameters that exist, which is the whole reason this command exists.
    map_session = SESSION_FINGERPRINT
    map_observation = _parameter_map_observation(target)
    reported_count = map_observation["param_count"]

    start = int(a.get("start", 0))
    if start < 0:
        raise ValueError("parameter scan start must be non-negative")
    end = a.get("end")
    end = reported_count if end is None else int(end)
    if end < 0:
        raise ValueError("parameter scan end must be non-negative")
    end = min(end, reported_count)

    max_indices = a.get("max_indices")
    if max_indices is None:
        max_indices = MAX_PARAM_INDEX_SCAN
    max_indices = int(max_indices)
    if max_indices < 1 or max_indices > MAX_PARAM_INDEX_SCAN:
        raise ValueError(
            "max_indices must be 1..%d" % MAX_PARAM_INDEX_SCAN
        )
    max_results = a.get("max_results")
    if max_results is not None:
        max_results = int(max_results)
        if max_results < 1:
            raise ValueError("max_results must be at least 1")

    params = []
    padding = 0
    examined = 0
    highest = None
    stopped_by = None

    for p in range(start, end):
        if examined >= max_indices:
            stopped_by = "max_indices"
            break
        pname = _safe(
            lambda: plugins.getParamName(p, track, slot, use_global), ""
        ) or ""
        pdisp = _safe(
            lambda: plugins.getParamValueString(p, track, slot, use_global), ""
        ) or ""
        examined += 1
        highest = p
        if _is_padding(pname, pdisp):
            padding += 1
        else:
            params.append(
                {
                    "index": p,
                    "name": pname,
                    "value": _safe(
                        lambda: plugins.getParamValue(p, track, slot, use_global), None
                    ),
                    "display": pdisp,
                }
            )
            if max_results is not None and len(params) >= max_results:
                stopped_by = "max_results"
                break
        # Hand FL's thread back on indices examined, not on results kept. A
        # padded map is mostly empty, so counting kept results would run
        # thousands of indices in one callback before the count ever lined up.
        # Two or three API calls per index keeps a chunk well inside the tick.
        if examined % PARAMS_PER_TICK == 0:
            yield
            _check_parameter_map_identity(target, map_session, map_observation)

    if stopped_by is None:
        # The walk finished on its own; it is still incomplete if a bound kept
        # it away from either end of the range FL reports.
        if end < reported_count:
            stopped_by = "end"
        elif start > 0:
            stopped_by = "start"

    _check_parameter_map_identity(target, map_session, map_observation)
    return {
        "command": "plugin.scan_params",
        **_plugin_target_report(target),
        **map_observation,
        "session_fingerprint": map_session,
        "map_identity_guard_version": 1,
        "target_fingerprint_stable": True,
        "reported_count": reported_count,
        "scan_start": start,
        "scan_end": end,
        "examined": examined,
        "highest_index_examined": highest,
        "real": len(params),
        "padding_skipped": padding,
        "truncated": stopped_by is not None,
        "truncated_by": stopped_by,
        "params": params,
    }


CHANNEL_TYPE_NAMES = {
    0: "sampler",
    1: "hybrid",
    2: "generator_plugin",
    3: "layer",
    4: "audio_clip",
    5: "automation_clip",
}


def _sha256_json(value):
    encoded = json.dumps(
        value, ensure_ascii=True, separators=(",", ":"), sort_keys=True
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _channel_index(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("channel must be an integer global index")
    index = value
    count = int(channels.channelCount(True))
    if index < 0 or index >= count:
        raise ValueError(
            "global channel index %d is outside the live range 0..%d"
            % (index, max(0, count - 1))
        )
    return index


def _require_global_scope(a):
    if a.get("index_scope") != "global":
        raise ValueError(
            "channel commands require explicit index_scope='global'; grouped "
            "or implicit indices are not accepted"
        )


def _channel_summary(i):
    name = _safe(lambda: channels.getChannelName(i, True), "") or ""
    type_code = _safe(lambda: channels.getChannelType(i, True), None)
    color = _fl_color_word(
        _safe(lambda: channels.getChannelColor(i, True), None)
    )
    destination = _safe(lambda: channels.getTargetFxTrack(i, True), None)
    plugin_name = _safe(lambda: plugins.getPluginName(i, -1, False, True), "") or ""
    plugin_user_name = _safe(
        lambda: plugins.getPluginName(i, -1, True, True), ""
    ) or ""
    param_count = _safe(lambda: plugins.getParamCount(i, -1, True), None)
    material = {
        "channel_index": i,
        "channel_type_code": type_code,
        "color": color,
        "generator_name": plugin_name or None,
        "mixer_destination": destination,
        "name": name,
        "scope": "global",
    }
    muted = _safe(lambda: channels.isChannelMuted(i, True), None)
    solo = _safe(lambda: channels.isChannelSolo(i, True), None)
    selected = _safe(lambda: channels.isChannelSelected(i, True), None)
    midi_port_fn = getattr(channels, "getChannelMidiInPort", None)
    return {
        "index": i,
        "index_scope": "global",
        "name": name,
        "midi_in_port": _safe(lambda: midi_port_fn(i, True), None) if callable(midi_port_fn) else None,
        "volume": _safe(lambda: channels.getChannelVolume(i, 0, True), None),
        "pan": _safe(lambda: channels.getChannelPan(i, True), None),
        "pitch": _safe(lambda: channels.getChannelPitch(i, 0, True), None),
        "pitch_semitones": _safe(
            lambda: channels.getChannelPitch(i, 1, True), None
        ),
        "pitch_range": _safe(lambda: channels.getChannelPitch(i, 2, True), None),
        "muted": None if muted is None else bool(muted),
        "solo": None if solo is None else bool(solo),
        "selected": None if selected is None else bool(selected),
        "type": type_code,
        "type_name": CHANNEL_TYPE_NAMES.get(type_code, "unknown"),
        "mixer_track": destination,
        "color": color,
        "plugin": plugin_name,
        "plugin_user_name": plugin_user_name,
        "reported_parameter_count": param_count,
        # Keep this digest tied to the same global Channel Rack target and
        # live product fields used by _plugin_observation. It is deliberately
        # absent only when the public getters themselves fail (the helper
        # still returns a canonical digest for the values FL did report).
        "target_fingerprint": _plugin_target_fingerprint(
            {
                "target_kind": "channel_generator",
                "channel": i,
                "slot": -1,
                "use_global_index": True,
                "index_scope": "global",
            },
            plugin_name,
            plugin_user_name,
            param_count,
        ),
        "channel_fingerprint": _sha256_json(material),
    }


def cmd_channels_list(a):
    if a and set(a) - {"global_count"}:
        raise ValueError("channels.list accepts only global_count=true")
    if a.get("global_count", True) is not True:
        raise ValueError("channels.list exposes global channel indices only")
    n = channels.channelCount(True)
    out = []
    for i in range(n):
        out.append(_channel_summary(i))
        # A channel summary makes roughly ten FL API calls. Large racks must
        # not perform all of those synchronously inside one UI-thread callback.
        if (i + 1) % CHANNELS_PER_TICK == 0 and i + 1 < n:
            yield
    graph_vis_fn = getattr(channels, "isGraphEditorVisible", None)
    sel_ch_fn = getattr(channels, "selectedChannel", None)
    ch_num_fn = getattr(channels, "channelNumber", None)
    return {
        "command": "channels.list",
        "channel_count": n,
        "partial": False,
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
        "graph_editor_visible": _fl_bool(_safe(lambda: graph_vis_fn(), None)) if callable(graph_vis_fn) else None,
        "displayed_group_selected_channel": _safe(lambda: sel_ch_fn(), None) if callable(sel_ch_fn) else None,
        "displayed_group_channel_number": _safe(lambda: ch_num_fn(), None) if callable(ch_num_fn) else None,
        "channels": out,
    }


def _pattern_bounds():
    count = _strict_integer(
        _safe(lambda: patterns.patternCount(), None), "pattern count"
    )
    maximum = _strict_integer(
        _safe(lambda: patterns.patternMax(), None), "maximum pattern number"
    )
    if count < 0 or count > MAX_PATTERN_NUMBER:
        raise ValueError("FL reported pattern count outside 0..999")
    if maximum < 1 or maximum > MAX_PATTERN_NUMBER:
        raise ValueError("FL reported maximum pattern number outside 1..999")
    return count, maximum


def _pattern_index(value):
    index = _strict_integer(value, "pattern number")
    _count, maximum = _pattern_bounds()
    if index < 1 or index > maximum:
        raise ValueError(
            "pattern number must be within 1..%d (got %r)" % (maximum, index)
        )
    return index


def _pattern_summary(index):
    current = _safe(lambda: patterns.patternNumber(), None)
    return {
        "pattern": index,
        "name": _safe(lambda: patterns.getPatternName(index), "") or "",
        "color": _fl_color_word(
            _safe(lambda: patterns.getPatternColor(index), None)
        ),
        "length": _safe(lambda: patterns.getPatternLength(index), None),
        "current": current == index,
        "selected": _safe(lambda: patterns.isPatternSelected(index), None),
        "default": _safe(lambda: patterns.isPatternDefault(index), None),
    }


def cmd_patterns_list(a):
    if a:
        raise ValueError("patterns.list accepts no arguments")
    count, maximum = _pattern_bounds()
    current = _strict_integer(
        _safe(lambda: patterns.patternNumber(), None), "current pattern number"
    )
    rows = []
    for index in range(1, count + 1):
        rows.append(_pattern_summary(index))
        if index % PATTERNS_PER_TICK == 0 and index < count:
            yield
    # patternCount() counts patterns, it is not the highest number: after a
    # pattern is deleted the numbers have a gap and the last ones lie above it.
    used = sum(1 for row in rows if not row["default"])
    scanned = count
    limit = min(maximum, count + PATTERN_GAP_SCAN)
    while used < count and scanned < limit:
        scanned += 1
        if not bool(_safe(lambda: patterns.isPatternDefault(scanned), True)):
            rows.append(_pattern_summary(scanned))
            used += 1
        if scanned % PATTERNS_PER_TICK == 0 and scanned < limit:
            yield
    return {
        "command": "patterns.list",
        "scanned_to": scanned,
        "current_pattern": current,
        "pattern_count": count,
        "pattern_max": maximum,
        "patterns": rows,
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
    }


def cmd_patterns_find_empty(a):
    allowed = {"start"}
    unknown = set(a) - allowed
    if unknown:
        raise ValueError(
            "patterns.find_empty received unsupported arguments: %s"
            % ", ".join(sorted(unknown))
        )
    _count, maximum = _pattern_bounds()
    start = _strict_integer(a.get("start", 1), "start pattern number")
    if start < 1 or start > maximum:
        raise ValueError("start pattern number must be within 1..%d" % maximum)
    before_current = _strict_integer(
        _safe(lambda: patterns.patternNumber(), None), "current pattern number"
    )
    found = None
    scanned = 0
    for index in range(start, maximum + 1):
        scanned += 1
        if bool(_safe(lambda index=index: patterns.isPatternDefault(index), False)):
            found = index
            break
        if scanned % PATTERNS_PER_TICK == 0 and index < maximum:
            yield
    after_current = _safe(lambda: patterns.patternNumber(), None)
    return {
        "command": "patterns.find_empty",
        "start": start,
        "empty_pattern": found,
        "scanned": scanned,
        "current_pattern_before": before_current,
        "current_pattern_after": after_current,
        "current_pattern_unchanged": after_current == before_current,
        "playing": bool(_safe(lambda: transport.isPlaying(), True)) or bool(_safe(lambda: transport.isRecording(), True)),
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
    }


def _playlist_track_count():
    count = _strict_integer(
        _safe(lambda: playlist.trackCount(), None), "Playlist track count"
    )
    if count < 0 or count > 10000:
        raise ValueError("FL reported an invalid Playlist track count")
    return count


def _playlist_track_index(value):
    index = _strict_integer(value, "Playlist track index")
    count = _playlist_track_count()
    if index < 1 or index > count:
        raise ValueError(
            "Playlist track index must be within 1..%d (got %r)" % (count, index)
        )
    return index


def _playlist_track_summary(index):
    mute_lock_fn = getattr(playlist, "isTrackMuteLock", None)
    return {
        "track": index,
        "name": _safe(lambda: playlist.getTrackName(index), "") or "",
        "color": _fl_color_word(
            _safe(lambda: playlist.getTrackColor(index), None)
        ),
        "muted": _fl_bool(_safe(lambda: playlist.isTrackMuted(index), None)),
        "mute_locked": _fl_bool(_safe(lambda: mute_lock_fn(index), None)) if callable(mute_lock_fn) else None,
        "solo": _fl_bool(_safe(lambda: playlist.isTrackSolo(index), None)),
        "selected": _fl_bool(
            _safe(lambda: playlist.isTrackSelected(index), None)
        ),
        "activity": _safe(lambda: playlist.getTrackActivityLevel(index), None),
    }


def cmd_playlist_list(a):
    if a:
        raise ValueError("playlist.list accepts no arguments")
    count = _playlist_track_count()
    rows = []
    for index in range(1, count + 1):
        rows.append(_playlist_track_summary(index))
        if index % PLAYLIST_TRACKS_PER_TICK == 0 and index < count:
            yield
    song_start_fn = getattr(playlist, "getSongStartTickPos", None)
    arr_cur_time_fn = getattr(arrangement, "currentTime", None)
    return {
        "command": "playlist.list",
        "track_count": count,
        "tracks": rows,
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
        "song_start_tick": _safe(lambda: song_start_fn(), None) if callable(song_start_fn) else None,
        "arrangement_current_time_ticks": _safe(lambda: arr_cur_time_fn(0), None) if callable(arr_cur_time_fn) else None,
    }


# ---------------------------------------------------------------------------
# lean verified write surface (current bridge session write gate)
#
# Bounded commands, each changing one narrowly scoped state or dispatching one
# live note. Persistent changes read FL back to say what actually happened.
# Shared rules:
#
# * Track 0 is the master bus and is refused unless the caller passes
#   allow_master=True. Nothing here decides on its own that the master is what
#   the user meant.
# * Every reply is {requested, before, after, verified} plus enough context to
#   identify what was touched. `verified` is always an observation - a numeric
#   readback for the mixer controls, the parameter's display string for a
#   plug-in parameter. A setter's return code is never evidence: FL's setters
#   report success whether or not anything moved.
# * FL accepting a write and changing nothing is a real outcome, so it comes
#   back as verified=false. An exception means FL refused the call outright,
#   which is a different thing and stays an error.
# * One undo point is requested per call and the reply reports whether FL's
#   undo history demonstrably changed. The project is never saved.
# ---------------------------------------------------------------------------

# Most mixer setters store the float they are handed, so this only has to absorb
# float round-tripping - it is not slack for a curve.
MIXER_READBACK_TOLERANCE = 1e-4
# FL Studio quantizes the mixer stereo-separation knob to 1/64-unit
# increments even though the scripting API accepts a float.  Half a step
# therefore distinguishes the nearest representable setting from a missed
# write while still rejecting a neighbouring control position.
STEREO_SEPARATION_READBACK_TOLERANCE = (1.0 / 128.0) + 1e-6
# How close a plug-in parameter's readback has to be to count as sitting on the
# requested value when its display text never changed.
PARAM_NOOP_TOLERANCE = 1e-4
# One retry: on live FL a single mixer write lands, but a retry costs one API
# call and turns a dropped write into a landed one instead of a report.
WRITE_ATTEMPTS = 2


def _lean_track(a):
    """Resolve the target mixer track, refusing the master bus by default."""
    index = _mixer_track_index(a["track"])
    allow_master = a.get("allow_master", False)
    if type(allow_master) is not bool:
        raise ValueError("allow_master must be true or false")
    if index == 0 and not allow_master:
        raise ValueError(
            "refusing to write to mixer track 0 (master); pass "
            "allow_master=true to target the master bus deliberately"
        )
    return index


def _lean_value(a, key, low, high):
    value = a.get(key)
    if value is None:
        raise ValueError("%s is required" % key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number" % key)
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("%s must be a finite number" % key)
    if value < low or value > high:
        raise ValueError(
            "%s must be within %g..%g (got %r)" % (key, low, high, value)
        )
    return value


def _lean_bool(a, key):
    value = a.get(key)
    if type(value) is not bool:
        raise ValueError("%s is required and must be true or false" % key)
    return value


def _lean_finite_number(a, key, low=None, high=None):
    value = a.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s is required and must be a number" % key)
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("%s must be a finite number" % key)
    if low is not None and number < low:
        raise ValueError("%s must be at least %g" % (key, low))
    if high is not None and number > high:
        raise ValueError("%s must be at most %g" % (key, high))
    return number


def _lean_parameter_selector(a):
    value = a.get("param")
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("param is required and must be an integer index or text")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("parameter index must be 0 or greater")
    elif not value.strip():
        raise ValueError("parameter name to resolve must not be empty")
    return value


def _near(value, target, tol):
    if value is None:
        return False
    try:
        return abs(float(value) - float(target)) <= tol
    except (TypeError, ValueError):
        return False


def _check_session_precondition(a):
    """Refuse a write observed against a different project or bridge epoch."""
    if "session_fingerprint" not in a or a.get("session_fingerprint") is None:
        return
    expected = a.get("session_fingerprint")
    if not isinstance(expected, str) or expected != SESSION_FINGERPRINT:
        raise ValueError(
            "session precondition failed: the project changed, the bridge "
            "reloaded, or the fingerprint is invalid; re-read the project before writing"
        )


def _expected_before(a):
    """Return (present, value) without confusing an omitted guard with null."""
    return "expected_before" in a and a.get("expected_before") is not None, a.get(
        "expected_before"
    )


def _expect_number(a, actual, label, tol=MIXER_READBACK_TOLERANCE):
    present, expected = _expected_before(a)
    if not present:
        return
    if isinstance(expected, bool) or not isinstance(expected, (int, float)):
        raise ValueError("expected_before for %s must be a number" % label)
    if not math.isfinite(float(expected)):
        raise ValueError("expected_before for %s must be finite" % label)
    if not _near(actual, expected, tol):
        raise ValueError(
            "expected_before precondition failed for %s: expected %r, found %r; "
            "nothing was changed" % (label, expected, actual)
        )


def _expect_bool(a, actual, label):
    present, expected = _expected_before(a)
    if not present:
        return
    if type(expected) is not bool:
        raise ValueError("expected_before for %s must be true or false" % label)
    if actual is None or bool(actual) != expected:
        raise ValueError(
            "expected_before precondition failed for %s: expected %r, found %r; "
            "nothing was changed" % (label, expected, actual)
        )


def _expect_text(a, actual, label):
    present, expected = _expected_before(a)
    if not present:
        return
    if not isinstance(expected, str):
        raise ValueError("expected_before for %s must be text" % label)
    if actual != expected:
        raise ValueError(
            "expected_before precondition failed for %s: expected %r, found %r; "
            "nothing was changed" % (label, expected, actual)
        )


def _expect_color(a, actual, label):
    present, expected = _expected_before(a)
    if not present:
        return
    if _fl_color_word(expected) is None or expected < 0:
        raise ValueError(
            "expected_before for %s must be an integer within 0..4294967295"
            % label
        )
    if not _fl_colors_equivalent(actual, expected):
        raise ValueError(
            "expected_before precondition failed for %s: expected %r, found %r; "
            "nothing was changed" % (label, expected, actual)
        )


def _expect_eq(a, actual):
    present, expected = _expected_before(a)
    if not present:
        return
    if not isinstance(expected, dict):
        raise ValueError("expected_before for an EQ band must be an object")
    allowed = {"gain_normalized", "frequency_normalized"}
    unknown = set(expected) - allowed
    supplied = [key for key in allowed if expected.get(key) is not None]
    if unknown or not supplied:
        raise ValueError(
            "expected_before for an EQ band accepts gain_normalized and/or "
            "frequency_normalized only"
        )
    checks = (
        ("gain_normalized", "gain"),
        ("frequency_normalized", "freq"),
    )
    for public, raw in checks:
        if public not in expected or expected[public] is None:
            continue
        value = expected[public]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("expected_before.%s must be a number" % public)
        if not math.isfinite(float(value)):
            raise ValueError("expected_before.%s must be finite" % public)
        if not _near(actual.get(raw), value, MIXER_READBACK_TOLERANCE):
            raise ValueError(
                "expected_before precondition failed for EQ %s: expected %r, "
                "found %r; nothing was changed"
                % (public, value, actual.get(raw))
            )


def _expect_plugin(a, value, display):
    present, expected = _expected_before(a)
    if not present:
        return
    if not isinstance(expected, dict):
        raise ValueError("expected_before for a plug-in parameter must be an object")
    allowed = {"normalized_value", "display_text", "target_fingerprint", "parameter_name"}
    unknown = set(expected) - allowed
    supplied = [key for key in allowed if expected.get(key) is not None]
    if unknown or not supplied:
        raise ValueError(
            "expected_before for a plug-in parameter accepts normalized_value "
            "and/or display_text with optional target_fingerprint and parameter_name"
        )
    if expected.get("normalized_value") is not None:
        wanted = expected["normalized_value"]
        if isinstance(wanted, bool) or not isinstance(wanted, (int, float)):
            raise ValueError("expected_before.normalized_value must be a number")
        if not math.isfinite(float(wanted)):
            raise ValueError("expected_before.normalized_value must be finite")
        if not _near(value, wanted, PARAM_NOOP_TOLERANCE):
            raise ValueError(
                "expected_before precondition failed for plug-in normalized_value: "
                "expected %r, found %r; nothing was changed" % (wanted, value)
            )
    if expected.get("display_text") is not None:
        wanted = expected["display_text"]
        if not isinstance(wanted, str):
            raise ValueError("expected_before.display_text must be text")
        if display != wanted:
            raise ValueError(
                "expected_before precondition failed for plug-in display_text: "
                "expected %r, found %r; nothing was changed" % (wanted, display)
            )


def _precondition_report(a):
    return {
        "session_fingerprint": SESSION_FINGERPRINT,
        "session_precondition_applied": a.get("session_fingerprint") is not None,
        "expected_before_applied": a.get("expected_before") is not None,
    }


def _failure_text(error):
    try:
        return str(error)[:1024]
    except Exception:
        return '<exception text unavailable>'


def _report_value(value, depth=0):
    if depth > 6:
        return None
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        try:
            return value if math.isfinite(value) else None
        except (OverflowError, ValueError):
            return None
    if isinstance(value, str):
        return value[:1024]
    if isinstance(value, dict):
        return {k: _report_value(v, depth+1) for k, v in value.items() if isinstance(k, str)}
    if isinstance(value, list):
        return [_report_value(v, depth+1) for v in value[:6]]
    return None


class _ParameterProgress:
    """Operation-local evidence; never read a replacement while reporting failure."""
    def __init__(self, command):
        self.data = dict(schema_version="1.0", command=command, verified=False,
            status="interrupted", outcome="unknown", original_target_state="unknown",
            original_session=SESSION_FINGERPRINT, target=None, target_fingerprint=None,
            parameter_index=None, parameter_name=None, before=None, last_observed_probe=None,
            last_requested_value=None, setter_calls_started=0, setter_calls_returned=0,
            restore_calls_started=0, restore_attempted=False, restore_verified=None,
            undo_point_created=None, stage="validation", error_chain=[])
        self.restoring = False

    def probe(self, value, display):
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
            value = None
        self.data['last_observed_probe'] = dict(value=value, display=str(display)[:512])

    def write(self, value, index, target, guard):
        self.data['stage'] = 'restore' if self.restoring else 'setter'
        guard(index)
        self.data['setter_calls_started'] += 1
        self.data['restore_calls_started'] += int(self.restoring)
        self.data['last_requested_value'] = value
        plugins.setParamValue(value, index, target['index'], target['slot'], PICKUP_NONE, target['use_global_index'])
        self.data['setter_calls_returned'] += 1

    def readback(self, target, index, guard):
        self.data['stage'] = 'restore_readback' if self.restoring else 'readback'
        guard(index)
        value, display = _param_state(target['index'], target['slot'], index, target['use_global_index'])
        guard(index)
        self.probe(value, display)
        return value, display

    def failure(self, error):
        self.data['restore_attempted'] = self.restoring
        seen = set()
        chain = []
        while error is not None and id(error) not in seen and len(chain) < 6:
            seen.add(id(error))
            chain.append(dict(type=type(error).__name__, message=_failure_text(error)))
            error = error.__cause__ or error.__context__
        self.data['error_chain'] = list(reversed(chain))
        return _report_value(self.data)


def _parameter_operation(command):
    def decorate(handler):
        def run(a):
            progress = a.get('_parameter_progress')
            if not isinstance(progress, _ParameterProgress):
                progress = _ParameterProgress(command)
            arguments = dict(a, _parameter_progress=progress)
            try:
                return (yield from handler(arguments))
            except Exception as error:
                error.parameter_outcome = progress.failure(error)
                raise
        return run
    return decorate


class ParameterIdentityChanged(ValueError):
    """Stop a parameter operation without writing/restoring into a new target."""


def _parameter_identity_guard(a, target):
    """Capture once, then check before EVERY mutation and after EVERY yield.

    Public address/product/count/name metadata, not an instance UUID or preset hash.
    """
    session = SESSION_FINGERPRINT
    progress = a['_parameter_progress']
    progress.data['target'] = _plugin_target_report(target)
    fingerprint = _plugin_observation(target)['target_fingerprint']
    progress.data['target_fingerprint'] = fingerprint
    expected = a.get('expected_before') or {}
    wanted_fp = expected.get('target_fingerprint') if isinstance(expected, dict) else None
    wanted_name = expected.get('parameter_name') if isinstance(expected, dict) else None
    names = {}

    def check(index=None):
        if SESSION_FINGERPRINT != session:
            raise ParameterIdentityChanged('parameter identity changed: project session changed; no further write or restore')
        _check_session_precondition(a)
        current = _plugin_observation(target)['target_fingerprint']
        if current != fingerprint or (wanted_fp is not None and current != wanted_fp):
            raise ParameterIdentityChanged('parameter identity changed: plugin fingerprint mismatch; no further write or restore')
        if index is not None:
            name = _safe(lambda: plugins.getParamName(index, target['index'], target['slot'], target['use_global_index']), None)
            if not isinstance(name, str):
                raise ParameterIdentityChanged('parameter identity unavailable; no further write or restore')
            if (index in names and names[index] != name) or (wanted_name is not None and wanted_name != name):
                raise ParameterIdentityChanged('parameter identity changed: parameter name mismatch; no further write or restore')
            names[index] = name
            progress.data.update(parameter_index=index, parameter_name=name)

    def proof(index):
        check(index)
        return dict(plugin_parameter_identity_guard_version=1,
                    parameter_identity_precondition_applied=wanted_fp is not None or wanted_name is not None,
                    parameter_identity_stable=True, parameter_target_fingerprint=fingerprint,
                    parameter_name_at_write=names[index])
    check()
    return check, proof


def _write_and_read_back(write, read, matches, attempts=WRITE_ATTEMPTS):
    """Write, let FL settle one idle tick, then read back. A generator.

    Returns (value_now, verified) via ``yield from``. Nothing here trusts what
    the setter returned; only the readback decides.

    The yield is load-bearing, not politeness. Reading in the same idle tick
    as the write returns FL's *previous* value: observed live, a mixer volume
    set to 0.65 read back as the old 0.80 and reported unverified, while the
    next command's read showed 0.65 -- the write had landed all along. Plug-in
    display strings lag the same way, by a whole operation. Handing FL's
    thread back before reading is what makes the readback mean anything.
    """
    current = None
    for _ in range(max(1, attempts)):
        write()
        yield  # let FL run an idle tick; an immediate read is stale
        current = read()
        if matches(current):
            return current, True
    return current, False


def _write_once_and_read_back(write, read, matches, attempts=WRITE_ATTEMPTS):
    """Call the setter once, then retry only the read. A generator.

    For writes guarded by expected_before: a second setter call would overwrite
    a change made by someone else after the check.
    """
    write()
    current = None
    for _ in range(max(1, attempts)):
        yield  # let FL run an idle tick; an immediate read is stale
        current = read()
        if matches(current):
            return current, True
    return current, False


def _eq_band_state(track, band):
    return {
        "gain": _safe(lambda: mixer.getEqGain(track, band), None),
        "gain_db": _safe(lambda: mixer.getEqGain(track, band, 1), None),
        "freq": _safe(lambda: mixer.getEqFrequency(track, band), None),
        "freq_hz": _safe(lambda: mixer.getEqFrequency(track, band, 1), None),
    }


MIXER_EXECUTION_COMMANDS = frozenset({
    'mixer.set_volume', 'mixer.set_volume_db', 'mixer.set_pan', 'mixer.set_mute',
    'mixer.set_solo', 'mixer.set_arm', 'mixer.set_color', 'mixer.set_stereo_separation',
    'mixer.select_track', 'mixer.set_eq', 'mixer.set_name', 'mixer.set_send',
    'mixer.set_send_level', 'channel.route_to_mixer',
    'mixer.set_slot_enabled', 'mixer.set_slot_mix',
    'mixer.set_eq_bandwidth', 'mixer.set_polarity',
    'mixer.set_swap_channels', 'mixer.set_slots_enabled',
    'mixer.set_track_input',
    'mixer.set_enabled',
    'mixer.set_slot_color',
})

# Effect-slot handlers: handler name -> the slot property they change.
_SLOT_PROPERTIES = {
    'cmd_mixer_set_slot_enabled': 'enabled',
    'cmd_mixer_set_slot_mix': 'mix_level',
    'cmd_mixer_set_slot_color': 'color',
}


def _slot_value(track, slot, prop):
    """Live on/off state or mix level of one effect slot; raises when FL will not say."""
    if prop == 'enabled':
        value = _fl_bool(mixer.getPluginMuteState(track, slot))
    elif prop == 'color':
        value = _fl_color_word(mixer.getSlotColor(track, slot))
    else:
        value = mixer.getPluginMixLevel(track, slot)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value)):
            value = None
    if value is None:
        raise ValueError("FL did not report the effect slot %s; nothing was changed" % prop)
    return value


def _slot_preflight(a, prop):
    """Every check of an effect-slot write, using reads only.

    Returns (track, slot, wanted, current, plug-in fingerprint). An empty slot,
    another plug-in in the slot and a stale value are all refused.
    """
    track = _lean_track(a)
    slot = _effect_slot_index(a.get('slot'), track)
    if prop == 'enabled':
        wanted = _lean_bool(a, 'enabled')
    elif prop == 'color':
        _fl_color_argument(a.get('color'))
        wanted = _fl_color_word(a['color'])
    else:
        wanted = _lean_value(a, 'value', 0.0, 1.0)
    before = a.get('expected_before')
    if not isinstance(before, dict) or set(before) != {'value', 'target_fingerprint'}:
        raise ValueError('effect slot writes require expected_before value, mixer_target and target_fingerprint')
    expected = before['value']
    if prop == 'enabled':
        if type(expected) is not bool:
            raise ValueError('expected_before.value must be true or false')
    elif prop == 'color':
        if type(expected) is not int or not 0 <= expected <= 0xFFFFFFFF:
            raise ValueError('expected_before.value must be a color within 0..4294967295')
    elif (isinstance(expected, bool) or not isinstance(expected, (int, float))
            or not math.isfinite(expected)):
        raise ValueError('expected_before.value must be a finite number')
    if not plugins.isValid(track, slot, False):
        raise ValueError('effect slot %d of track %d is empty; nothing was changed' % (slot, track))
    fingerprint = _plugin_observation(_slot_plugin_target(track, slot))['target_fingerprint']
    if before['target_fingerprint'] != fingerprint:
        raise ValueError('target_fingerprint precondition failed: another plug-in is in the slot; nothing was changed')
    current = _slot_value(track, slot, prop)
    if prop == 'enabled':
        matches = current is expected
    elif prop == 'color':
        matches = _fl_colors_equivalent(current, expected)
    else:
        matches = _near(current, expected, MIXER_READBACK_TOLERANCE)
    if not matches:
        raise ValueError(
            'expected_before precondition failed for effect slot %s: expected %r, found %r; '
            'nothing was changed' % (prop, expected, current))
    return track, slot, wanted, current, fingerprint


def _slot_plugin_target(track, slot):
    return {'target_kind': 'mixer_effect', 'index': track, 'track': track,
            'slot': slot, 'use_global_index': False}


class _MixerProgress:
    """Counts generator entries, never claims a number of native setters."""
    def __init__(self, command):
        self.command = command
        self.session = SESSION_FINGERPRINT
        self.started = 0
        self.yielded = 0

    def failure(self, error):
        refused = self.started == 0
        return dict(schema_version='1.0', command=self.command, verified=False,
            status='refused' if refused else 'interrupted',
            outcome='not_executed' if refused else 'unknown',
            original_session=self.session, request_id=None,
            handler_steps_started=self.started, handler_yields_completed=self.yielded,
            stage='before_handler' if refused else 'handler_entered',
            message=_failure_text(error)[:2048])


def _mixer_failure_boundary(command, handler):
    def run(a):
        progress = a.get('_mixer_progress')
        if not isinstance(progress, _MixerProgress):
            progress = _MixerProgress(command)
        try:
            return (yield from handler(dict(a, _mixer_progress=progress)))
        except Exception as error:
            error.mixer_outcome = progress.failure(error)
            raise
    return run


def _mixer_anchor(index, ignore=()):
    """Strict public track metadata, not an instance UUID or effect-state hash."""
    index = _mixer_track_index(index)
    name = mixer.getTrackName(index)
    color = mixer.getTrackColor(index)
    if not isinstance(name, str) or type(color) is not int:
        raise ValueError("mixer target metadata unavailable")
    return (index, None if 'name' in ignore else name,
            None if 'color' in ignore else _fl_color_word(color))


def _mixer_operation(*, send=False, channel_route=False, ignore=()):
    """Bind optional caller metadata before entry and pin it across ticks.

    Never resume a search/retry/readback on changed public track metadata.
    An interruption may follow successful writes: no rollback or replay.
    The operation's own name/color edit is excluded from its anchor.
    """
    def decorate(handler):
        # Calling a true generator function cannot execute its body. Reject
        # eager factories before they can perform work outside the counter.
        if not isinstance(handler, types.FunctionType) or not (handler.__code__.co_flags & 0x20):
            raise TypeError('mixer execution guard requires a generator function')
        def run(a):
            _check_session_precondition(a)
            session = SESSION_FINGERPRINT
            if channel_route:
                channel = _channel_write_target(a)
                def channel_anchor():
                    name = channels.getChannelName(channel, True)
                    color = channels.getChannelColor(channel, True)
                    kind = channels.getChannelType(channel, True)
                    if (not isinstance(name, str) or type(color) is not int
                            or type(kind) is not int):
                        raise ValueError('channel route source metadata unavailable')
                    # Sampler/audio channels need not expose a plug-in API.
                    return (channel, name, _fl_color_word(color), kind)
                observed_channel = channel_anchor()
                # -1 is FL's unassigned destination, with no mixer identity.
                destination = _strict_integer(a.get('destination'), 'destination')
                anchors = [] if destination == -1 else [(destination, ())]
            else:
                index = _lean_track(a)
                anchors = [(index, ignore)]
                if send:
                    anchors.append((_send_destination(a, index), ()))
            observed = [(index, excluded, _mixer_anchor(index, excluded))
                        for index, excluded in anchors]
            before = a.get('expected_before')
            planned = before.get('mixer_target') if isinstance(before, dict) else None
            planned_destination = before.get('mixer_destination_target') if isinstance(before, dict) else None
            target_at_start = None
            destination_at_start = None

            def check_plan(identity, index):
                if (not isinstance(identity, dict) or set(identity) != {'track_index', 'name', 'color_rgba'}
                        or type(identity['track_index']) is not int or not isinstance(identity['name'], str)
                        or type(identity['color_rgba']) is not int or not 0 <= identity['color_rgba'] <= 0xFFFFFFFF):
                    raise ValueError('invalid planned mixer identity')
                actual = _mixer_anchor(index)
                if (identity['track_index'] != index or identity['name'] != actual[1]
                        or not _fl_colors_equivalent(identity['color_rgba'], actual[2])):
                    raise ValueError('planned mixer target precondition failed; no handler step executed')
                return dict(track_index=index, name=actual[1], color_rgba=actual[2])

            slot_property = _SLOT_PROPERTIES.get(handler.__name__)
            if slot_property is not None and planned is None:
                raise ValueError('effect slot writes require expected_before value, mixer_target and target_fingerprint')

            if planned is not None or planned_destination is not None:
                if a.get('session_fingerprint') is None:
                    raise ValueError('planned mixer identity requires an explicit observed session')
                if not observed:
                    raise ValueError('unassigned routing has no mixer identity')
                # Name/color are checked in full BEFORE the operation changes
                # them. Only the across-tick anchor excludes its own edit.
                target_at_start = check_plan(planned, observed[0][0])
                if send:
                    destination_at_start = check_plan(planned_destination, observed[1][0])
                elif planned_destination is not None:
                    raise ValueError('this operation has no send destination')
                if slot_property is not None:
                    a = dict(a, expected_before={k: v for k, v in before.items() if k != 'mixer_target'})
                    # Refused here, before the handler is entered: not_executed.
                    _slot_preflight(a, slot_property)
                elif handler.__name__ not in ('cmd_mixer_set_volume_db', 'cmd_channel_route_to_mixer', 'cmd_mixer_set_eq'):
                    if set(before) - {'value', 'mixer_target', 'mixer_destination_target'} or 'value' not in before:
                        raise ValueError('planned scalar before-state requires value and mixer_target')
                    if handler.__name__ == 'cmd_mixer_set_name' and before['value'] != planned['name']:
                        raise ValueError('planned old name contradicts mixer identity')
                    if handler.__name__ == 'cmd_mixer_set_color' and (type(before['value']) is not int
                            or not _fl_colors_equivalent(before['value'], planned['color_rgba'])):
                        raise ValueError('planned old color contradicts mixer identity')
                    a = dict(a, expected_before=before['value'])
                elif handler.__name__ == 'cmd_mixer_set_eq':
                    a = dict(a, expected_before={k: v for k, v in before.items() if k != 'mixer_target'})

            def guard():
                if _project_loading or session != SESSION_FINGERPRINT:
                    raise ValueError('project session changed during mixer operation; outcome may be partial')
                if channel_route and channel_anchor() != observed_channel:
                    raise ValueError('channel source metadata changed during routing; outcome may be partial')
                for index, excluded, before in observed:
                    if _mixer_anchor(index, excluded) != before:
                        raise ValueError('mixer target metadata changed during operation; outcome may be partial; no retry or rollback')

            generator = handler(a)
            try:
                while True:
                    guard()
                    try:
                        a['_mixer_progress'].started += 1
                        chunk = next(generator)
                    except StopIteration as done:
                        guard()
                        result = done.value
                        result.update(mixer_plan_guard_version=2,
                            mixer_plan_precondition_applied=planned is not None,
                            mixer_target_at_start=target_at_start,
                            mixer_destination_at_start=destination_at_start)
                        return result
                    guard()
                    a['_mixer_progress'].yielded += 1
                    yield chunk
            finally:
                generator.close()
        command = ('channel.route_to_mixer' if channel_route else
                   'mixer.' + handler.__name__[10:])
        return _mixer_failure_boundary(command, run)
    return decorate


@_mixer_operation()
def cmd_mixer_set_volume(a):
    """Set one mixer fader, normalised 0..1 (0.8 is FL's 0 dB default)."""
    i = _lean_track(a)
    value = _lean_value(a, "value", 0.0, 1.0)
    _check_session_precondition(a)
    before = _safe(lambda: mixer.getTrackVolume(i), None)
    before_db = _safe_db(lambda: mixer.getTrackVolume(i, 1))
    _expect_number(a, before, "mixer volume")
    undone = _save_undo("Universal Bridge: volume track %d" % i)
    after, verified = yield from _write_once_and_read_back(
        # Pass pickup mode explicitly.  Some FL builds do not apply the
        # documented default consistently when the optional argument is
        # omitted, which can leave a fader waiting for pickup while the
        # setter still returns successfully.
        lambda: mixer.setTrackVolume(i, value, PICKUP_NONE),
        lambda: _safe(lambda: mixer.getTrackVolume(i), None),
        lambda got: _near(got, value, MIXER_READBACK_TOLERANCE),
    )
    return {
        "command": "mixer.set_volume",
        "undo_point_created": undone,
        "track": i,
        "requested": value,
        "before": before,
        "after": after,
        "before_db": before_db,
        "after_db": _safe_db(lambda: mixer.getTrackVolume(i, 1)),
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_volume_db(a):
    """Set a fader by its authoritative dB readback, not a guessed curve."""
    i = _lean_track(a)
    wanted = _finite_number(a.get("volume_db"), "volume_db", -60.0, 6.0)
    tolerance = _finite_number(a.get("tolerance_db", 0.1), "tolerance_db", 0.01, 1.0)
    _check_session_precondition(a)
    before = _safe(lambda: mixer.getTrackVolume(i), None)
    before_db = _safe_db(lambda: mixer.getTrackVolume(i, 1))

    present, expected = _expected_before(a)
    if present:
        if not isinstance(expected, dict):
            raise ValueError("expected_before for mixer volume dB must be an object")
        unknown = set(expected) - {"volume_normalized", "volume_db", "mixer_target"}
        supplied = [key for key in ('volume_normalized', 'volume_db') if expected.get(key) is not None]
        if unknown or not supplied:
            raise ValueError(
                "expected_before for mixer volume dB accepts volume_normalized "
                "and/or volume_db"
            )
        if expected.get("volume_normalized") is not None:
            value = _finite_number(
                expected["volume_normalized"], "expected_before.volume_normalized",
                0.0, 1.0
            )
            if before is None or not _near(float(before), value, MIXER_READBACK_TOLERANCE):
                _precondition_failure("mixer volume", value, before)
        if expected.get("volume_db") is not None:
            value = _finite_number(
                expected["volume_db"], "expected_before.volume_db", -200.0, 12.0
            )
            if before_db is None or not _near(float(before_db), value, tolerance):
                _precondition_failure("mixer volume dB", value, before_db)

    iterations = 0
    undone = False
    after = before
    after_db = before_db
    if before_db is None or not _near(float(before_db), wanted, tolerance):
        undone = _save_undo(
            "Universal Bridge: volume track %d to %.2f dB" % (i, wanted)
        )
        low = 0.0
        high = 1.0
        for _step in range(16):
            candidate = (low + high) / 2.0
            # See cmd_mixer_set_volume: an explicit no-pickup mode is required
            # for reliable scripted fader writes on all supported FL builds.
            mixer.setTrackVolume(i, candidate, PICKUP_NONE)
            iterations += 1
            yield
            observed_db = _safe_db(lambda: mixer.getTrackVolume(i, 1))
            observed = _safe(lambda: mixer.getTrackVolume(i), None)
            after = observed
            after_db = observed_db
            if observed_db is None:
                break
            if _near(float(observed_db), wanted, tolerance):
                break
            if float(observed_db) < wanted:
                low = candidate
            else:
                high = candidate
    else:
        # Preserve the later-idle-tick proof even for a no-op request.
        yield
        after = _safe(lambda: mixer.getTrackVolume(i), None)
        after_db = _safe_db(lambda: mixer.getTrackVolume(i, 1))

    verified = after_db is not None and _near(float(after_db), wanted, tolerance)
    return {
        "command": "mixer.set_volume_db",
        "undo_point_created": undone,
        "track": i,
        "requested_db": wanted,
        "tolerance_db": tolerance,
        "before": before,
        "after": after,
        "before_db": before_db,
        "after_db": after_db,
        "search_iterations": iterations,
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_pan(a):
    """Set one mixer pan, -1.0 hard left to 1.0 hard right."""
    i = _lean_track(a)
    value = _lean_value(a, "value", -1.0, 1.0)
    _check_session_precondition(a)
    before = _safe(lambda: mixer.getTrackPan(i), None)
    _expect_number(a, before, "mixer pan")
    undone = _save_undo("Universal Bridge: pan track %d" % i)
    after, verified = yield from _write_once_and_read_back(
        lambda: mixer.setTrackPan(i, value),
        lambda: _safe(lambda: mixer.getTrackPan(i), None),
        lambda got: _near(got, value, MIXER_READBACK_TOLERANCE),
    )
    return {
        "command": "mixer.set_pan",
        "undo_point_created": undone,
        "track": i,
        "requested": value,
        "before": before,
        "after": after,
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_mute(a):
    """Mute or unmute one mixer track. Never a toggle: state is stated."""
    i = _lean_track(a)
    want = _lean_bool(a, "muted")
    _check_session_precondition(a)
    before = _safe(lambda: mixer.isTrackMuted(i), None)
    _expect_bool(a, before, "mixer mute state")
    undone = _save_undo("Universal Bridge: mute track %d" % i)
    after, verified = yield from _write_once_and_read_back(
        # muteTrack toggles when its value argument is left at -1, so the
        # wanted state is always passed explicitly.
        lambda: mixer.muteTrack(i, 1 if want else 0),
        lambda: _safe(lambda: mixer.isTrackMuted(i), None),
        lambda got: got is not None and bool(got) == want,
    )
    return {
        "command": "mixer.set_mute",
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": None if before is None else bool(before),
        "after": None if after is None else bool(after),
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_solo(a):
    """Solo or unsolo one track using FL's explicit state argument."""
    i = _lean_track(a)
    want = _lean_bool(a, "soloed")
    _check_session_precondition(a)
    before = _safe(lambda: mixer.isTrackSolo(i), None)
    _expect_bool(a, before, "mixer solo state")
    undone = _save_undo("Universal Bridge: solo track %d" % i)
    after, verified = yield from _write_once_and_read_back(
        lambda: mixer.soloTrack(i, 1 if want else 0),
        lambda: _safe(lambda: mixer.isTrackSolo(i), None),
        lambda got: got is not None and bool(got) == want,
    )
    return {
        "command": "mixer.set_solo",
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": None if before is None else bool(before),
        "after": None if after is None else bool(after),
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_arm(a):
    """Arm or disarm one track without ever replaying FL's toggle-only call."""
    i = _lean_track(a)
    want = _lean_bool(a, "armed")
    _check_session_precondition(a)
    before = _safe(lambda: mixer.isTrackArmed(i), None)
    _expect_bool(a, before, "mixer recording-arm state")
    if before is None:
        raise ValueError("FL did not report the mixer recording-arm state")
    changing = bool(before) != want
    undone = (
        _save_undo("Universal Bridge: record arm track %d" % i)
        if changing
        else False
    )
    if changing:
        # armTrack has no explicit value argument. One call is the entire
        # mutation budget: a retry could undo a successful first call.
        mixer.armTrack(i)
    yield
    after = _safe(lambda: mixer.isTrackArmed(i), None)
    verified = after is not None and bool(after) == want
    return {
        "command": "mixer.set_arm",
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": bool(before),
        "after": None if after is None else bool(after),
        "verified": verified,
        "toggle_dispatched": changing,
        **_precondition_report(a),
    }


@_mixer_operation(ignore=('color',))
def cmd_mixer_set_color(a):
    """Set one track color and compare only FL's controllable RGB bits."""
    i = _lean_track(a)
    requested = a.get("color")
    color_arg = _fl_color_argument(requested)
    want = _fl_color_word(requested)
    _check_session_precondition(a)
    before = _fl_color_word(_safe(lambda: mixer.getTrackColor(i), None))
    _expect_color(a, before, "mixer color")
    undone = _save_undo("Universal Bridge: color track %d" % i)
    after, verified = yield from _write_once_and_read_back(
        lambda: mixer.setTrackColor(i, color_arg),
        lambda: _fl_color_word(_safe(lambda: mixer.getTrackColor(i), None)),
        lambda got: _fl_colors_equivalent(got, want),
    )
    return {
        "command": "mixer.set_color",
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": before,
        "after": after,
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_stereo_separation(a):
    """Set one track's stereo-separation control in FL's -1..1 range."""
    i = _lean_track(a)
    want = _lean_value(a, "stereo_separation", -1.0, 1.0)
    _check_session_precondition(a)
    before = _safe(lambda: mixer.getTrackStereoSep(i), None)
    _expect_number(a, before, "mixer stereo separation")
    undone = _save_undo("Universal Bridge: stereo separation track %d" % i)
    after, verified = yield from _write_once_and_read_back(
        lambda: mixer.setTrackStereoSep(i, want),
        lambda: _safe(lambda: mixer.getTrackStereoSep(i), None),
        lambda got: _near(got, want, STEREO_SEPARATION_READBACK_TOLERANCE),
    )
    return {
        "command": "mixer.set_stereo_separation",
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": before,
        "after": after,
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_select_track(a):
    """Make one mixer track active and verify the active-track getter."""
    i = _lean_track(a)
    _check_session_precondition(a)
    before = _safe(lambda: mixer.trackNumber(), None)
    _expect_number(a, before, "active mixer track", tol=0.0)
    after, verified = yield from _write_once_and_read_back(
        lambda: mixer.setActiveTrack(i),
        lambda: _safe(lambda: mixer.trackNumber(), None),
        lambda got: got == i and type(got) is int,
    )
    return {
        "command": "mixer.select_track",
        # Active selection is transient UI state, not an undoable project edit.
        "undo_point_created": None,
        "track": i,
        "requested": i,
        "before": before,
        "after": after,
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_eq(a):
    """Set gain and/or frequency on one band of a track's built-in EQ.

    Both are normalised 0..1; the reply carries the dB and Hz FL shows for
    them so the caller can see what those normalised numbers mean.
    """
    i = _lean_track(a)
    band = _strict_integer(a.get("band"), "eq band")
    band_count = _safe(lambda: mixer.getEqBandCount(), 3) or 3
    if band < 0 or band >= band_count:
        raise ValueError("eq band must be 0..%d" % (band_count - 1))
    requested = {}
    if a.get("gain") is not None:
        requested["gain"] = _lean_value(a, "gain", 0.0, 1.0)
    if a.get("freq") is not None:
        requested["freq"] = _lean_value(a, "freq", 0.0, 1.0)
    if not requested:
        raise ValueError("mixer.set_eq needs gain, freq, or both")

    _check_session_precondition(a)
    before = _eq_band_state(i, band)
    _expect_eq(a, before)
    undone = _save_undo("Universal Bridge: EQ band %d track %d" % (band, i))
    fields = {}
    if "gain" in requested:
        want = requested["gain"]
        _unused, fields["gain"] = yield from _write_once_and_read_back(
            lambda: mixer.setEqGain(i, band, want),
            lambda: _safe(lambda: mixer.getEqGain(i, band), None),
            lambda got: _near(got, want, MIXER_READBACK_TOLERANCE),
        )
    if "freq" in requested:
        want = requested["freq"]
        _unused, fields["freq"] = yield from _write_once_and_read_back(
            lambda: mixer.setEqFrequency(i, band, want),
            lambda: _safe(lambda: mixer.getEqFrequency(i, band), None),
            lambda got: _near(got, want, MIXER_READBACK_TOLERANCE),
        )
    return {
        "command": "mixer.set_eq",
        "undo_point_created": undone,
        "track": i,
        "band": band,
        "requested": requested,
        "before": before,
        "after": _eq_band_state(i, band),
        "verified": all(fields.values()),
        "verified_fields": fields,
        **_precondition_report(a),
    }


def _require_mixer_api(command, setter_name, getter_name):
    """Return (setter, getter) from ``mixer`` or refuse when the FL build lacks either."""
    setter = getattr(mixer, setter_name, None)
    getter = getattr(mixer, getter_name, None)
    if not callable(setter) or not callable(getter):
        raise ValueError(
            "%s is not supported by this FL Studio version: missing mixer.%s or mixer.%s"
            % (command, setter_name, getter_name)
        )
    return setter, getter


@_mixer_operation()
def cmd_mixer_set_eq_bandwidth(a):
    """Set bandwidth (normalized 0..1) on one band of a track's built-in EQ.

    Uses _write_once_and_read_back so a setter call is never sent twice.
    """
    i = _lean_track(a)
    band = _strict_integer(a.get("band"), "eq band")
    band_count = _safe(lambda: mixer.getEqBandCount(), 3) or 3
    if band < 0 or band >= band_count:
        raise ValueError("eq band must be 0..%d" % (band_count - 1))
    want = _lean_value(a, "bandwidth", 0.0, 1.0)
    _check_session_precondition(a)
    setter, getter = _require_mixer_api(
        "mixer.set_eq_bandwidth", "setEqBandwidth", "getEqBandwidth"
    )
    before = _safe(lambda: getter(i, band), None)
    _expect_number(a, before, "mixer EQ bandwidth")
    undone = _save_undo("Universal Bridge: EQ bandwidth band %d track %d" % (band, i))
    after, verified = yield from _write_once_and_read_back(
        lambda: setter(i, band, want),
        lambda: _safe(lambda: getter(i, band), None),
        lambda got: _near(got, want, MIXER_READBACK_TOLERANCE),
    )
    return {
        "command": "mixer.set_eq_bandwidth",
        "undo_point_created": undone,
        "track": i,
        "band": band,
        "requested": want,
        "before": before,
        "after": after,
        "verified": verified,
        **_precondition_report(a),
    }


def _mixer_set_bool_control(a, command, arg_key, setter_name, getter_name, label):
    """Set one explicit boolean mixer track switch without ever sending twice."""
    i = _lean_track(a)
    want = _lean_bool(a, arg_key)
    _check_session_precondition(a)
    setter, getter = _require_mixer_api(command, setter_name, getter_name)
    before = _safe(lambda: getter(i), None)
    _expect_bool(a, before, label)
    undone = _save_undo("Universal Bridge: %s track %d" % (command, i))
    # Pass explicit 1/0 (never -1 toggle) and send strictly once.
    after, verified = yield from _write_once_and_read_back(
        lambda: setter(i, 1 if want else 0),
        lambda: _safe(lambda: getter(i), None),
        lambda got: got is not None and bool(got) == want,
    )
    return {
        "command": command,
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": None if before is None else bool(before),
        "after": None if after is None else bool(after),
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_polarity(a):
    """Reverse or restore polarity on one mixer track (explicit 1/0, never toggle)."""
    return (yield from _mixer_set_bool_control(
        a, "mixer.set_polarity", "reversed",
        "revTrackPolarity", "isTrackRevPolarity", "mixer polarity state",
    ))


@_mixer_operation()
def cmd_mixer_set_swap_channels(a):
    """Swap or restore L/R channels on one mixer track (explicit 1/0, never toggle)."""
    return (yield from _mixer_set_bool_control(
        a, "mixer.set_swap_channels", "swapped",
        "swapTrackChannels", "isTrackSwapChannels", "mixer swap-channels state",
    ))


@_mixer_operation()
def cmd_mixer_set_slots_enabled(a):
    """Enable or disable all FX slots on one mixer track (explicit 1/0, never toggle)."""
    return (yield from _mixer_set_bool_control(
        a, "mixer.set_slots_enabled", "enabled",
        "enableTrackSlots", "isTrackSlotsEnabled", "mixer slots-enabled state",
    ))


def _set_slot(a, prop):
    """Change one effect slot's on/off switch or mix level, with read-back."""
    _check_session_precondition(a)
    track, slot, wanted, before, fingerprint = _slot_preflight(a, prop)
    target = _slot_plugin_target(track, slot)

    def check_plugin():
        if (not plugins.isValid(track, slot, False)
                or _plugin_observation(target)['target_fingerprint'] != fingerprint):
            raise ValueError('plug-in in the effect slot changed during operation; outcome may be partial')

    label = {'enabled': 'on/off', 'color': 'color'}.get(prop, 'mix level')
    undone = _save_undo("Universal Bridge: track %d slot %d %s" % (track, slot, label))

    def write():
        check_plugin()
        if prop == 'enabled':
            mixer.setPluginMuteState(track, slot, 1 if wanted else 0)
        elif prop == 'color':
            mixer.setSlotColor(track, slot, _fl_color_argument(a['color']))
        else:
            mixer.setPluginMixLevel(track, slot, wanted)

    after, verified = yield from _write_once_and_read_back(
        write,
        lambda: _safe(lambda: _slot_value(track, slot, prop), None),
        (lambda got: got is wanted) if prop == 'enabled'
        else (lambda got: got is not None and _fl_colors_equivalent(got, wanted)) if prop == 'color'
        else (lambda got: _near(got, wanted, MIXER_READBACK_TOLERANCE)),
    )
    check_plugin()
    return {
        "command": {'enabled': "mixer.set_slot_enabled", 'color': "mixer.set_slot_color"}.get(prop, "mixer.set_slot_mix"),
        "undo_point_created": undone,
        "track": track,
        "slot": slot,
        "target_fingerprint": fingerprint,
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_slot_enabled(a):
    """Switch one effect slot on or off. A state, never a toggle."""
    return (yield from _set_slot(a, 'enabled'))


@_mixer_operation()
def cmd_mixer_set_slot_mix(a):
    """Set the mix (wet) level of one effect slot, normalised 0..1."""
    return (yield from _set_slot(a, 'mix_level'))


@_parameter_operation('plugin.set_param')
def cmd_plugin_set_param(a):
    """Set one plug-in parameter by index, normalised 0..1.

    The write itself goes through `_set_param_verified`, which repeats the
    parameter write and checks FL's readback. Whether it landed is decided
    here from what was observed rather than from a setter return value:

    * the display string changing is proof the parameter moved, and it is the
      only proof of movement available, because getParamValue can keep
      reporting the old number for a tick after a write that did work;
    * if the display did not change, the parameter still counts as verified
      when it now *reads* as the requested value, which is the case where it
      was already there and there was nothing to observe. FL's stale readback
      lags behind a write, so it can only show the requested number when the
      parameter already held it;
    * anything else is verified=false, including FL accepting the write and
      leaving the parameter where it was.

    The before reading is reported but deliberately does not decide anything:
    it is the reading most likely to be a tick stale. A change too small to
    alter the displayed text and too small to show in the readback therefore
    reports verified=false, which is the right direction to be wrong in.
    """
    target = _plugin_target(a, writing=True)
    i = target["index"]
    slot = target["slot"]
    use_global = target["use_global_index"]
    if not _safe(lambda: plugins.isValid(i, slot, use_global), False):
        raise ValueError("no plugin at requested %s target" % target["target_kind"])
    index = _strict_integer(a.get("index"), "parameter index")
    # FL pads VST parameter lists out to a fixed size, so getParamCount is an
    # upper bound and never a count of the parameters that really exist. It is
    # used here only to reject an index FL could not address at all.
    reported_count = _safe(
        lambda: plugins.getParamCount(i, slot, use_global), 0
    ) or 0
    if index < 0 or (reported_count and index >= reported_count):
        raise ValueError(
            "parameter index %d is outside the 0..%d FL reports for this "
            "%s target" % (index, max(0, reported_count - 1), target["target_kind"])
        )
    value = _lean_value(a, "value", 0.0, 1.0)

    _check_session_precondition(a)
    guard, identity_proof = _parameter_identity_guard(a, target)
    guard(index)
    if _expected_before(a)[0]:
        # Some plug-ins lag getParamValue/getParamValueString by one idle
        # callback. Settle before treating a read as a concurrency guard.
        yield
    guard(index)
    before_value, before_display = _param_state(i, slot, index, use_global)
    guard(index)
    _expect_plugin(a, before_value, before_display)
    progress = a['_parameter_progress']
    progress.data['before'] = dict(value=before_value, display=before_display)
    progress.data['stage'] = 'undo'
    undone = _save_undo(
        "Universal Bridge: %s param %d"
        % (_safe(
            lambda: plugins.getPluginName(i, slot, False, use_global), "plugin"
        ), index)
    )
    progress.data['undo_point_created'] = undone
    # The helper's own verdict is not taken: it decides from the numbers it
    # happened to read last. This handler judges from the before and after it
    # captured itself.
    after_value, after_display, _helper_verdict = _set_param_verified(
        i, slot, index, value, use_global_index=use_global, guard=lambda: guard(index),
        write=lambda v: progress.write(v, index, target, guard)
    )
    # Same staleness as the mixer controls: the display string read in the
    # write's own tick lags by a whole operation. Observed live -- restoring a
    # parameter to 0.6855 ("20 ms") reported "78 ms", the display belonging to
    # the value set just before it. Give FL a tick, then re-read, so
    # display_changed describes this write rather than the previous one.
    yield
    progress.data['stage'] = 'readback'
    guard(index)
    after_value, after_display = _param_state(i, slot, index, use_global)
    guard(index)
    progress.probe(after_value, after_display)
    display_changed = after_display != before_display
    reads_at_value = _near(after_value, value, PARAM_NOOP_TOLERANCE)
    # There are three outcomes here, not two, and collapsing them into one
    # boolean overclaims. When the value readback agrees with the request the
    # destination is confirmed. When it does not, a changed display still
    # proves the control *moved* -- but not that it moved *here*, because
    # getParamValue keeps returning the previous number even across ticks and
    # so cannot be used to cross-check the destination. Callers that need the
    # destination guaranteed should use plugin.set_param_display, which
    # searches on the display and therefore knows where it landed.
    basis = ("value_readback" if reads_at_value
             else "display_change_only" if display_changed
             else "none")
    return {
        "command": "plugin.set_param",
        "undo_point_created": undone,
        **_plugin_target_report(target),
        "index": index,
        "plugin": _safe(
            lambda: plugins.getPluginName(i, slot, False, use_global), ""
        ),
        "name": _safe(
            lambda: plugins.getParamName(index, i, slot, use_global), ""
        ),
        "requested": value,
        "before": {"value": before_value, "display": before_display},
        "after": {"value": after_value, "display": after_display},
        "verified": reads_at_value or display_changed,
        "verification_basis": basis,
        "display_changed": display_changed,
        "reads_at_value": reads_at_value,
        **_precondition_report(a),
        **identity_proof(index),
    }


@_mixer_operation(ignore=('name',))
def cmd_mixer_set_name(a):
    """Name one mixer track.

    An empty name is not an empty label: FL restores the track's default
    ("Insert 8" for track 8), so the readback compares against what FL
    reports rather than against the empty string it was handed.
    """
    i = _lean_track(a)
    if a.get("name") is None:
        raise ValueError("name is required (pass \"\" to restore the default)")
    if not isinstance(a.get("name"), str):
        raise ValueError("name must be text")
    want = a["name"]
    _check_session_precondition(a)
    before = _safe(lambda: mixer.getTrackName(i), None)
    _expect_text(a, before, "mixer track name")
    undone = _save_undo("Universal Bridge: name track %d" % i)
    after, verified = yield from _write_once_and_read_back(
        lambda: mixer.setTrackName(i, want),
        lambda: _safe(lambda: mixer.getTrackName(i), None),
        # An empty request asks for whatever default FL chooses, so any
        # non-empty answer is the write landing. A named request must match.
        lambda got: bool(got) if want == "" else got == want,
    )
    return {
        "command": "mixer.set_name",
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": before,
        "after": after,
        "restored_default": want == "",
        "verified": verified,
        **_precondition_report(a),
    }


def _send_destination(a, source):
    """Resolve the destination of a send, refusing a track that feeds itself."""
    dest = _mixer_track_index(a["to"])
    if dest == source:
        raise ValueError("a mixer track cannot send to itself (track %d)" % source)
    return dest


@_mixer_operation(send=True)
def cmd_mixer_set_send(a):
    """Route one mixer track to another, or stop routing it there.

    A state, never a toggle. Master is a legitimate destination -- every track
    routes there by default -- so only the *source* is refused by _lean_track.
    """
    i = _lean_track(a)
    dest = _send_destination(a, i)
    want = _lean_bool(a, "enabled")
    _check_session_precondition(a)
    before = _safe(lambda: mixer.getRouteSendActive(i, dest), None)
    _expect_bool(a, before, "mixer send state")
    undone = _save_undo("Universal Bridge: route track %d to %d" % (i, dest))

    def write():
        mixer.setRouteTo(i, dest, 1 if want else 0)
        # FL does not rebuild its routing graph until it is told the routing
        # changed; without this the send is set but not audible.
        _safe(lambda: mixer.afterRoutingChanged(), None)

    after, verified = yield from _write_once_and_read_back(
        write,
        lambda: _safe(lambda: mixer.getRouteSendActive(i, dest), None),
        lambda got: got is not None and bool(got) == want,
    )
    return {
        "command": "mixer.set_send",
        "undo_point_created": undone,
        "track": i,
        "to": dest,
        "requested": want,
        "before": None if before is None else bool(before),
        "after": None if after is None else bool(after),
        # Only readable while the route is active; FL raises otherwise, which
        # is why this is a _safe read that reports None for a route just torn
        # down rather than a fabricated zero.
        "level": _safe(lambda: mixer.getRouteToLevel(i, dest), None),
        "verified": verified,
        **_precondition_report(a),
    }


@_mixer_operation(send=True)
def cmd_mixer_set_send_level(a):
    """Set how much of one track is sent to another, normalised 0..1.

    0.8 is unity, the same convention as the fader, so a send at 0.484 is
    below unity rather than near half.

    The route has to exist first. FL's `getRouteToLevel` raises "Index out of
    range" for a route that is not active rather than reporting zero, so a
    level set on a route that was never created could not be read back and
    would be reported unverified forever. Refusing up front, and naming the
    command that creates the route, is the honest answer.
    """
    i = _lean_track(a)
    dest = _send_destination(a, i)
    value = _lean_value(a, "value", 0.0, 1.0)
    _check_session_precondition(a)
    if not _safe(lambda: mixer.getRouteSendActive(i, dest), False):
        raise ValueError(
            "track %d does not send to track %d, so its level cannot be set; "
            "create the route first with mixer.set_send" % (i, dest)
        )
    before = _safe(lambda: mixer.getRouteToLevel(i, dest), None)
    _expect_number(a, before, "mixer send level")
    undone = _save_undo("Universal Bridge: send level track %d to %d" % (i, dest))
    after, verified = yield from _write_once_and_read_back(
        lambda: mixer.setRouteToLevel(i, dest, value),
        lambda: _safe(lambda: mixer.getRouteToLevel(i, dest), None),
        lambda got: _near(got, value, MIXER_READBACK_TOLERANCE),
    )
    active = _safe(lambda: mixer.getRouteSendActive(i, dest), None)
    return {
        "command": "mixer.set_send_level",
        "undo_point_created": undone,
        "track": i,
        "to": dest,
        "requested": value,
        "before": before,
        "after": after,
        "send_active": None if active is None else bool(active),
        "verified": verified,
        **_precondition_report(a),
    }


# How far past the last real-looking parameter a name search keeps walking
# before concluding the rest is padding. The plug-ins measured so far cluster
# every real control inside the first hundred or so indices with scattered
# gaps, and 256 tolerates those gaps without walking thousands of empty slots.
# That sample is narrow: a plug-in that leaves a wider gap loses whatever sits
# past it. See docs/plugin-support.md before trusting this on an untested VST.
PARAM_SEARCH_RUN = 256
PARAM_AMBIGUITY_LIMIT = 8


def _one_parameter_match(query, matches, matched_on):
    """Return one match or fail with a bounded, index-addressable list."""
    unique = []
    seen = set()
    for index, label in matches:
        if index not in seen:
            seen.add(index)
            unique.append((index, label))
    if not unique:
        return None
    if len(unique) == 1:
        index, text = unique[0]
        return index, matched_on, text
    shown = unique[:PARAM_AMBIGUITY_LIMIT]
    candidates = ", ".join(
        "%d (%r)" % (index, str(label)[:80]) for index, label in shown
    )
    if len(unique) > len(shown):
        candidates += ", ... and %d more" % (len(unique) - len(shown))
    raise ValueError(
        "ambiguous parameter %r matched %d controls by %s: %s. Pass a "
        "parameter index to disambiguate."
        % (str(query)[:80], len(unique), matched_on, candidates)
    )


def _resolve_named_param(track, slot, query, use_global_index=False):
    """Find a parameter by name or by displayed value. A generator.

    A naive name-only search walks every index FL reports, which for a VST can
    be thousands of mostly-empty slots in one idle callback. Two things make
    that unusable here. Some controls have an empty name and carry their
    identity in the display string instead -- a control can be called nothing
    at all and identify itself only by displaying "Auto mode" -- and the walk
    has to hand FL's thread back.

    Matching runs in four passes over what was collected, most specific
    first: exact name, exact display, name substring, display substring. An
    exact hit on either wins over a substring hit on the other, so asking for
    "Key" cannot be captured by "Key Mapper" while "vibrato rate" and
    "auto mode" both still resolve.

    Returns (index, matched_on, matched_text). Raises when nothing matches,
    naming what was searched so a caller can scan and look for itself.
    """
    if isinstance(query, int) and not isinstance(query, bool):
        return query, "index", None
    wanted = str(query).strip().lower()
    if not wanted:
        raise ValueError("parameter name to resolve must not be empty")

    reported = int(
        _safe(
            lambda: plugins.getParamCount(track, slot, use_global_index), 0
        ) or 0
    )
    limit = min(reported, MAX_PARAM_INDEX_SCAN)
    found = []          # (index, lowered name, lowered display)
    since_real = 0
    examined = 0

    for p in range(limit):
        pname = _safe(
            lambda: plugins.getParamName(p, track, slot, use_global_index), ""
        ) or ""
        pdisp = _safe(
            lambda: plugins.getParamValueString(p, track, slot, use_global_index), ""
        ) or ""
        examined += 1
        if _is_padding(pname, pdisp):
            since_real += 1
            # A long unbroken run of padding means the real list ended. Without
            # this the search walks every padded index for every lookup.
            if since_real >= PARAM_SEARCH_RUN:
                break
        else:
            since_real = 0
            found.append((p, pname.strip().lower(), pdisp.strip().lower()))
        if examined % PARAMS_PER_TICK == 0:
            yield

    passes = (
        ("name", [(i, name) for i, name, _display in found if name == wanted]),
        (
            "display",
            [(i, display) for i, _name, display in found if display == wanted],
        ),
        (
            "name_substring",
            [(i, name) for i, name, _display in found if name and wanted in name],
        ),
        (
            "display_substring",
            [
                (i, display)
                for i, _name, display in found
                if display and wanted in display
            ],
        ),
    )
    for matched_on, matches in passes:
        match = _one_parameter_match(query, matches, matched_on)
        if match is not None:
            return match

    raise ValueError(
        "no parameter matching %r on track %d slot %d; searched %d indices "
        "and found %d real controls. Use plugin.scan_params to see them."
        % (query, track, slot, examined, len(found))
    )


def _solve_across_ticks(read, write, target, tol, iters=SOLVE_ITERATIONS):
    """Search a normalized control while yielding between probes.

    The write-write-read grouping inside one probe is deliberate and stays
    intact: FL ignores a lone parameter write, so each probe point is written
    twice and only then read. What changes is that the twenty-odd probes no
    longer all land in a single OnIdle callback.
    """
    lo, hi = 0.0, 1.0

    def probe(value):
        """Write a probe point and read it back on a *later* tick.

        Both halves are load-bearing. FL ignores a lone parameter write, so
        the value is written twice; and FL's readback in the write's own tick
        is a whole operation behind, so reading without yielding first returns
        the previous probe's number and sends the search the wrong way. A
        generator, so the yield reaches the caller's caller.
        """
        write(value)
        write(value)
        yield
        return read()

    v_lo = yield from probe(0.4)
    v_hi = yield from probe(0.6)
    if v_hi == v_lo:
        # Nothing moved between the middle probes; widen once before assuming
        # the usual ascending mapping.
        v_lo = yield from probe(0.15)
        v_hi = yield from probe(0.85)
    ascending = v_hi >= v_lo

    best, best_err = None, None
    for _ in range(iters):
        mid = (lo + hi) / 2.0
        current = yield from probe(mid)
        err = abs(current - target)
        if best_err is None or err < best_err:
            best, best_err = mid, err
        if err <= tol:
            return mid, current, True
        if (current < target) == ascending:
            lo = mid
        else:
            hi = mid

    final = yield from probe(best)
    return best, final, best_err is not None and best_err <= tol


def _sweep_options(track, slot, index, steps, use_global_index=False, write=None, guard=None, observe=None):
    """Walk a control across 0..1 and record what it displays. A generator.

    An enumerated control -- a musical Key or Scale, an input-type selector --
    shows text rather than a number, so there is nothing to binary-search on.
    Its options
    do occupy contiguous stretches of the normalised range, though, so walking
    the range at a fixed resolution finds all of them and shows where each one
    lives.

    Returns [(value, display)] in ascending order. The control is left wherever
    the last probe put it; restoring it is the caller's job.
    """
    seen = []
    if write is None:
        write = lambda value: plugins.setParamValue(value, index, track, slot, PICKUP_NONE, use_global_index)
    for step in range(steps):
        value = step / float(steps - 1) if steps > 1 else 0.0
        write(value)
        write(value)
        yield
        if guard is not None:
            guard()
        display = _safe(
            lambda: plugins.getParamValueString(
                index, track, slot, use_global_index
            ), "") or ""
        if observe is not None:
            observe(_safe(lambda: plugins.getParamValue(index, track, slot, use_global_index), None), display.strip())
        seen.append((value, display.strip()))
    return seen


def _option_runs(seen):
    """Collapse a sweep into one entry per option, keeping a central value.

    Boundaries between options are where rounding bites, so each option is
    represented by the middle of the contiguous run that produced it rather
    than by the first value that happened to show it.
    """
    runs = []
    for value, display in seen:
        if runs and runs[-1][0] == display:
            runs[-1][1].append(value)
        else:
            runs.append((display, [value]))
    return [(display, values[len(values) // 2]) for display, values in runs]


@_parameter_operation('plugin.set_param_option')
def cmd_plugin_set_param_option(a):
    """Set an enumerated plug-in parameter to a named option.

    `plugin.set_param_display` searches on the number a control shows, which
    is exactly what an enumeration does not have: a Key control can display
    "A", a Scale control "Chromatic", and an Input Type control "Low Male".
    Text-valued controls therefore need their own route.

    There is no way to ask FL what options a control has. This finds out the
    only way available -- by walking the control across its range and reading
    what it displays -- and so it necessarily moves the control while looking.
    If the wanted option is not there, the original value is put back before
    raising, and the error names every option that was found.

    The reply carries `options`, the whole enumeration in order, so one call
    is enough to learn what a control can be set to.

    Arguments:
        track, slot   where the plug-in is
        param         index, or a name/display string
        option        the exact option text to land on, matched
                      case-insensitively
        steps         sweep resolution, 2..256 (default 64)
    """
    target_info = _plugin_target(a, writing=True)
    track = target_info["index"]
    slot = target_info["slot"]
    use_global = target_info["use_global_index"]
    if not _safe(lambda: plugins.isValid(track, slot, use_global), False):
        raise ValueError(
            "no plugin at requested %s target" % target_info["target_kind"]
        )
    parameter = _lean_parameter_selector(a)
    wanted = a.get("option")
    if not isinstance(wanted, str) or not wanted.strip():
        raise ValueError("option is required (the display text to land on)")
    wanted = wanted.strip()
    steps = _strict_integer(a.get("steps", OPTION_SWEEP_STEPS), "steps")
    if steps < 2 or steps > MAX_OPTION_SWEEP_STEPS:
        raise ValueError("steps must be 2..%d" % MAX_OPTION_SWEEP_STEPS)

    _check_session_precondition(a)
    guard, identity_proof = _parameter_identity_guard(a, target_info)
    if isinstance(parameter, int) and 0 <= parameter < int(_safe(lambda: plugins.getParamCount(track, slot, use_global), 0) or 0):
        guard(parameter)
    index, matched_on, matched_text = yield from _resolve_named_param(
        track, slot, parameter, use_global
    )
    reported_count = int(
        _safe(lambda: plugins.getParamCount(track, slot, use_global), 0) or 0
    )
    if index < 0 or index >= reported_count:
        raise ValueError(
            "parameter index %d is outside the range this plug-in reports" % index
        )
    if _expected_before(a)[0]:
        yield
    guard(index)
    def write(value):
        a['_parameter_progress'].write(value, index, target_info, guard)
    original = _safe(
        lambda: plugins.getParamValue(index, track, slot, use_global), None
    )
    before_display = _safe(
        lambda: plugins.getParamValueString(index, track, slot, use_global), ""
    ) or ""
    _expect_plugin(a, original, before_display)

    progress = a['_parameter_progress']
    progress.data['before'] = dict(value=original, display=before_display)
    progress.data['stage'] = 'undo'
    undone = _save_undo(
        "Universal Bridge: %s param %d"
        % (_safe(
            lambda: plugins.getPluginName(track, slot, False, use_global), "plugin"
        ), index)
    )
    progress.data['undo_point_created'] = undone
    seen = yield from _sweep_options(
        track, slot, index, steps, use_global, write=write, guard=lambda: guard(index), observe=progress.probe
    )
    options = _option_runs(seen)

    low = wanted.lower()
    target = None
    for display, value in options:
        if display.lower() == low:
            target = (display, value)
            break

    if target is None:
        # The sweep moved the control to look. Putting it back is not enough:
        # an unverified restore is the same unfounded claim this whole surface
        # exists to avoid, and a caller that gets only an exception has no way
        # to learn the control was left somewhere it never asked for. So the
        # restore is read back on a later tick like any other write, and the
        # error says which of the two happened.
        offered = ", ".join(repr(d) for d, _ in options) or "nothing"
        if original is None:
            raise ValueError(
                "no option matching %r on parameter %d; it offers %s. The "
                "sweep moved this control and its original value could not be "
                "read, so it is NOT restored." % (wanted, index, offered)
            )
        progress.restoring = True
        _, restored = yield from _write_and_read_back(
            lambda: [
                write(original), write(original),
            ],
            lambda: progress.readback(target_info, index, guard)[0],
            lambda got: _near(got, original, PARAM_NOOP_TOLERANCE),
        )
        progress.data['restore_verified'] = restored
        if not restored:
            now = _safe(
                lambda: plugins.getParamValueString(
                    index, track, slot, use_global
                ), "") or ""
            raise ValueError(
                "no option matching %r on parameter %d; it offers %s. The "
                "sweep moved this control and FL did not accept the restore, "
                "so it is LEFT AT %r instead of its original value %.6f."
                % (wanted, index, offered, now.strip(), original)
            )
        raise ValueError(
            "no option matching %r on parameter %d; it offers %s. The control "
            "was moved to look and has been restored, verified."
            % (wanted, index, offered)
        )

    chosen_display, chosen_value = target
    after, verified = yield from _write_and_read_back(
        lambda: [
            write(chosen_value), write(chosen_value),
        ],
        lambda: (progress.readback(target_info, index, guard)[1] or '').strip(),
        lambda got: got.lower() == chosen_display.lower(),
    )
    return {
        "command": "plugin.set_param_option",
        **identity_proof(index),
        "undo_point_created": undone,
        **_plugin_target_report(target_info),
        "index": index,
        "plugin": _safe(
            lambda: plugins.getPluginName(track, slot, False, use_global), ""
        ),
        "name": _safe(
            lambda: plugins.getParamName(index, track, slot, use_global), ""
        ),
        "matched_on": matched_on,
        "matched_text": matched_text,
        "requested": wanted,
        "selected": chosen_display,
        "normalised": chosen_value,
        "steps": steps,
        "options": [d for d, _ in options],
        "before": {"value": original, "display": before_display.strip()},
        "after": {
            "value": _safe(
                lambda: plugins.getParamValue(index, track, slot, use_global), None
            ),
            "display": after,
        },
        "verified": verified,
        **_precondition_report(a),
    }


@_parameter_operation('plugin.set_param_display')
def cmd_plugin_set_param_display(a):
    """Set a plug-in parameter to a value in the units the plug-in displays.

    `plugin.set_param` takes a normalised 0..1 with no published mapping to
    anything a musician would say. This takes the number the plug-in itself
    shows -- 20 for "20 ms", -18 for "-18.0 dB" -- and
    searches the control until its own readback says that is where it is.
    The curve is never assumed; FL's readback is the authority.

    The parameter may be given as an index or as text, and the text is matched
    against names *and* display strings, because plenty of real third-party
    controls have no name at all.

    Arguments:
        track, slot   where the plug-in is
        param         index, or a name/display string
        target        the number to land on, in the plug-in's own units
        tolerance     optional; defaults to 2% of the target, floor 0.01
        target_unit   optional; normalizes Hz/kHz and ms/seconds displays

    Only the numeric part of a display is matched, so this cannot set a
    control whose display is pure text ("Chromatic", "Low Male"). Those are
    enumerations; set them with plugin.set_param_option.
    """
    target_info = _plugin_target(a, writing=True)
    track = target_info["index"]
    slot = target_info["slot"]
    use_global = target_info["use_global_index"]
    if not _safe(lambda: plugins.isValid(track, slot, use_global), False):
        raise ValueError(
            "no plugin at requested %s target" % target_info["target_kind"]
        )
    parameter = _lean_parameter_selector(a)
    target = _lean_finite_number(a, "target", -1e6, 1e6)
    target_unit = _normalize_display_unit(a.get("target_unit"))
    tol = a.get("tolerance")
    tol = (
        max(0.01, abs(target) * 0.02)
        if tol is None
        else _lean_finite_number(a, "tolerance", 0.0, 1e6)
    )

    _check_session_precondition(a)
    guard, identity_proof = _parameter_identity_guard(a, target_info)
    if isinstance(parameter, int) and 0 <= parameter < int(_safe(lambda: plugins.getParamCount(track, slot, use_global), 0) or 0):
        guard(parameter)
    index, matched_on, matched_text = yield from _resolve_named_param(
        track, slot, parameter, use_global
    )
    if _expected_before(a)[0]:
        yield
    if index < 0 or index >= int(
        _safe(lambda: plugins.getParamCount(track, slot, use_global), 0) or 0
    ):
        raise ValueError(
            "parameter index %d is outside the range this plug-in reports" % index
        )

    guard(index)
    def write(value):
        a['_parameter_progress'].write(value, index, target_info, guard)

    def read():
        guard(index)
        text = _safe(
            lambda: plugins.getParamValueString(
                index, track, slot, use_global
            ), ""
        ) or ""
        number = _display_value_in_unit(text, target_unit) if target_unit is not None else _first_float(text)
        if number is None:
            raise ValueError(
                "parameter %d displays %r, which has no number to search on; "
                "use plugin.set_param_option for an enumerated control"
                % (index, text)
            )
        a['_parameter_progress'].probe(_safe(lambda: plugins.getParamValue(index, track, slot, use_global), None), text)
        return number

    before_value = _safe(
        lambda: plugins.getParamValue(index, track, slot, use_global), None
    )
    before_display = _safe(
        lambda: plugins.getParamValueString(index, track, slot, use_global), ""
    ) or ""
    read()  # fail before touching anything if this control has no number
    _expect_plugin(a, before_value, before_display)

    progress = a['_parameter_progress']
    progress.data['before'] = dict(value=before_value, display=before_display)
    progress.data['stage'] = 'undo'
    undone = _save_undo(
        "Universal Bridge: %s param %d"
        % (_safe(
            lambda: plugins.getPluginName(track, slot, False, use_global), "plugin"
        ), index)
    )
    progress.data['undo_point_created'] = undone
    try:
        normalised, landed, within = yield from _solve_across_ticks(
            read,
            lambda v: write(max(0.0, min(1.0, v))),
            target,
            tol,
        )
        yield
        guard(index)
        after_display = _safe(
            lambda: plugins.getParamValueString(index, track, slot, use_global), ""
        ) or ""
        if target_unit is not None:
            landed = _display_value_in_unit(after_display, target_unit)
            within = abs(landed - target) <= tol
    except ParameterIdentityChanged:
        raise
    except ValueError as error:
        if before_value is None:
            raise
        # A control may switch to an unsupported text/unit mode while being
        # probed. Restore its original normalized value and report that result.
        progress.restoring = True
        unused, restored = yield from _write_and_read_back(
            lambda: [
                write(before_value), write(before_value),
            ],
            lambda: progress.readback(target_info, index, guard)[0],
            lambda got: _near(got, before_value, PARAM_NOOP_TOLERANCE),
        )
        progress.data['restore_verified'] = restored
        raise ValueError("%s; original control value %s after the search stopped" % (error, "restored" if restored else "could not be restored"))
    return {
        "command": "plugin.set_param_display",
        **identity_proof(index),
        "undo_point_created": undone,
        **_plugin_target_report(target_info),
        "index": index,
        "plugin": _safe(
            lambda: plugins.getPluginName(track, slot, False, use_global), ""
        ),
        "name": _safe(
            lambda: plugins.getParamName(index, track, slot, use_global), ""
        ),
        "matched_on": matched_on,
        "matched_text": matched_text,
        "requested": target,
        "requested_unit": target_unit,
        "tolerance": tol,
        "landed_on": landed,
        "normalised": normalised,
        "before": {"value": before_value, "display": before_display},
        "after": {
            "value": _safe(
                lambda: plugins.getParamValue(index, track, slot, use_global), None
            ),
            "display": after_display,
        },
        "verified": bool(within),
        **_precondition_report(a),
    }


# ---------------------------------------------------------------------------
# Track B performance and Channel Rack surface
# ---------------------------------------------------------------------------

MAX_CHANNEL_NAME_LENGTH = 64
MAX_STEP_COUNT = 512
MAX_VERIFIED_STEP_COUNT = 256
STEP_GRID_RESOLUTION = "sixteenth_note"
STEP_DIGEST_ALGORITHM = "sha256-canonical-json-v1"
# A guarded step write has to re-read the complete grid without yielding, then
# create its undo point and apply the whole batch without yielding. Keep that
# atomic section below the repository's 400-call ceiling with explicit
# headroom for the request pump that runs earlier in the same OnIdle callback.
SEQUENCER_WRITE_CALL_BUDGET = 320
SEQUENCER_WRITE_FIXED_CALLS = 8
TEMPO_READBACK_TOLERANCE = 1e-3


def _finite_number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number" % label)
    number = float(value)
    if not math.isfinite(number) or number < low or number > high:
        raise ValueError("%s must be within %g..%g" % (label, low, high))
    return number


def _strict_bool_arg(a, key):
    value = a.get(key)
    if type(value) is not bool:
        raise ValueError("%s must be true or false" % key)
    return value


def _track_b_expected(a, allowed, label):
    present, expected = _expected_before(a)
    if not present:
        return None
    if not isinstance(expected, dict):
        raise ValueError("expected_before for %s must be an object" % label)
    unknown = set(expected) - set(allowed)
    if unknown:
        raise ValueError(
            "expected_before for %s has unsupported fields: %s"
            % (label, ", ".join(sorted(unknown)))
        )
    if not expected:
        raise ValueError("expected_before for %s must not be empty" % label)
    return expected


def _precondition_failure(label, expected, actual):
    raise ValueError(
        "expected_before precondition failed for %s: expected %r, found %r; "
        "nothing was changed" % (label, expected, actual)
    )


def _expect_track_b_value(expected, key, actual, label, tolerance=None):
    if expected is None or key not in expected:
        return
    wanted = expected[key]
    if key in ("playing", "recording", "enabled", "muted") and type(wanted) is not bool:
        raise ValueError("expected_before.%s must be true or false" % key)
    if key in (
        "color", "mixer_destination", "numerator", "position", "count",
        "last_position", "effect_count", "channel_count", "project_dirty_flag"
    ) and (
        isinstance(wanted, bool) or not isinstance(wanted, int)
    ):
        raise ValueError("expected_before.%s must be an integer" % key)
    if key in ("name", "loop_mode", "channel_fingerprint", "track_name") and not isinstance(
        wanted, str
    ):
        raise ValueError("expected_before.%s must be text" % key)
    if tolerance is not None:
        if isinstance(wanted, bool) or not isinstance(wanted, (int, float)):
            raise ValueError("expected_before.%s must be a number" % key)
        if actual is None or not _near(float(actual), float(wanted), tolerance):
            _precondition_failure(label, wanted, actual)
    elif wanted != actual:
        _precondition_failure(label, wanted, actual)


def _transport_loop_mode():
    raw = _safe(lambda: transport.getLoopMode(), None)
    return "pattern" if raw == 0 else "song" if raw == 1 else None


def cmd_transport_set_playing(a):
    wanted = _strict_bool_arg(a, "playing")
    _check_session_precondition(a)
    before = _safe(lambda: bool(transport.isPlaying()), None)
    expected = _track_b_expected(a, {"playing"}, "transport playing")
    _expect_track_b_value(expected, "playing", before, "transport playing")

    if before != wanted:
        if wanted:
            transport.start()
        else:
            transport.stop()
    yield
    after = _safe(lambda: bool(transport.isPlaying()), None)
    return {
        "command": "transport.set_playing",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after is wanted,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_transport_stop(a):
    allowed = {"playing", "position", "session_fingerprint", "expected_before"}
    unknown = set(a) - allowed
    if unknown:
        raise ValueError(
            "transport.stop received unsupported arguments: %s"
            % ", ".join(sorted(unknown))
        )
    position = _finite_number(a.get("position"), "position", 0.0, 0.0)
    if a.get("playing") is not False or position != 0.0:
        raise ValueError(
            "transport.stop is absolute and requires playing=false and position=0.0"
        )
    _check_session_precondition(a)
    before = {
        "playing": _safe(lambda: bool(transport.isPlaying()), None),
        "position": _safe(lambda: transport.getSongPos(), None),
    }
    expected = _track_b_expected(
        a, {"playing", "song_position_normalized"}, "transport stop state"
    )
    _expect_track_b_value(expected, "playing", before["playing"], "playing")
    _expect_track_b_value(
        expected, "song_position_normalized", before["position"],
        "song position", 1e-4
    )

    transport.stop()
    transport.setSongPos(0.0)
    yield
    after = {
        "playing": _safe(lambda: bool(transport.isPlaying()), None),
        "position": _safe(lambda: transport.getSongPos(), None),
    }
    fields = {
        "playing": after["playing"] is False,
        "position": after["position"] is not None
        and _near(float(after["position"]), 0.0, 1e-4),
    }
    return {
        "command": "transport.stop",
        "requested": {"playing": False, "position": 0.0},
        "before": before,
        "after": after,
        "verified_fields": fields,
        "verified": all(fields.values()),
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_transport_set_song_position(a):
    position = _finite_number(a.get("position"), "position", 0.0, 1.0)
    # FL rounds the position: 0.5 became 0.50033 in a song of a few bars
    tolerance = _finite_number(a.get("tolerance", 0.005), "tolerance", 0.0, 0.05)
    _check_session_precondition(a)
    if _safe(lambda: bool(transport.isPlaying()), False):
        raise ValueError(
            "transport.set_song_position refuses while playback is running; "
            "stop first so the readback has one stable meaning"
        )
    before = _safe(lambda: transport.getSongPos(), None)
    expected = _track_b_expected(
        a, {"song_position_normalized"}, "song position"
    )
    _expect_track_b_value(
        expected, "song_position_normalized", before, "song position", tolerance
    )
    transport.setSongPos(position)
    yield
    after = _safe(lambda: transport.getSongPos(), None)
    return {
        "command": "transport.set_song_position",
        "requested": position,
        "tolerance": tolerance,
        "before": before,
        "after": after,
        "verified": after is not None and _near(float(after), position, tolerance),
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_transport_set_loop_mode(a):
    wanted = a.get("loop_mode")
    if wanted not in ("pattern", "song"):
        raise ValueError("loop_mode must be 'pattern' or 'song'")
    _check_session_precondition(a)
    before = _transport_loop_mode()
    expected = _track_b_expected(a, {"loop_mode"}, "transport loop mode")
    _expect_track_b_value(expected, "loop_mode", before, "transport loop mode")
    if before != wanted:
        transport.setLoopMode()
    yield
    after = _transport_loop_mode()
    return {
        "command": "transport.set_loop_mode",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after == wanted,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_transport_set_tempo(a):
    wanted = _finite_number(a.get("tempo_bpm"), "tempo_bpm", 10.0, 522.0)
    _check_session_precondition(a)
    if _safe(lambda: bool(transport.isRecording()), False):
        raise ValueError("transport.set_tempo refuses while recording is active")
    if _safe(lambda: bool(transport.isPlaying()), False):
        raise ValueError(
            "transport.set_tempo refuses while playback is running; stop first "
            "so the later-tick BPM readback has one stable meaning"
        )
    before = _bpm()
    expected = _track_b_expected(a, {"tempo_bpm"}, "tempo")
    _expect_track_b_value(
        expected, "tempo_bpm", before, "tempo", TEMPO_READBACK_TOLERANCE
    )
    undone = _save_undo("Universal Bridge: tempo %.4g BPM" % wanted)
    # Image-Line's bundled MCP tool passes ordinary BPM with the explicit mode
    # flag. That flag avoids the legacy raw BPM*1000 form; current FL releases
    # also accept a float here, which preserves this contract's fractional BPM.
    mixer.setCurrentTempo(wanted, True)
    yield
    after = _bpm()
    return {
        "command": "transport.set_tempo",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after is not None and _near(
            float(after), wanted, TEMPO_READBACK_TOLERANCE
        ),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_transport_set_recording(a):
    wanted = _strict_bool_arg(a, "recording")
    _check_session_precondition(a)
    before = _safe(lambda: bool(transport.isRecording()), None)
    expected = _track_b_expected(a, {"recording"}, "transport recording")
    _expect_track_b_value(expected, "recording", before, "transport recording")
    if before != wanted:
        # FL exposes record as a toggle. Dispatch it at most once and never
        # retry it after an ambiguous transport outcome.
        transport.record()
    yield
    after = _safe(lambda: bool(transport.isRecording()), None)
    return {
        "command": "transport.set_recording",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after is wanted,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def _set_transport_toggle(a, command, argument, getter, transport_command):
    wanted = _strict_bool_arg(a, "enabled")
    _check_session_precondition(a)
    before = getter()
    expected = _track_b_expected(a, {"enabled"}, argument)
    _expect_track_b_value(expected, "enabled", before, argument)
    if before != wanted:
        # These are button commands, not setters. One edge is safe only after
        # reading the absolute state and must never be replayed.
        # Image-Line's third argument is pmeflags, not the global-transport
        # routing flags.  Pass both explicitly: PME_System authorizes ordinary
        # transport buttons and GT_Global sends the command to FL itself.
        transport.globalTransport(
            transport_command, 1, midi.PME_System, midi.GT_Global
        )
    yield
    after = getter()
    return {
        "command": command,
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after is wanted,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_transport_set_metronome(a):
    return (yield from _set_transport_toggle(
        a,
        "transport.set_metronome",
        "transport metronome",
        _metronome_state,
        midi.FPT_Metronome,
    ))


def cmd_transport_set_precount(a):
    return (yield from _set_transport_toggle(
        a,
        "transport.set_precount",
        "transport recording precount",
        _precount_state,
        midi.FPT_CountDown,
    ))


def cmd_transport_set_wait_for_input(a):
    """FL's "wait for input to start playing": playback starts with the first note."""
    return (yield from _set_transport_toggle(
        a,
        "transport.set_wait_for_input",
        "transport wait for input",
        _wait_for_input_state,
        midi.FPT_WaitForInput,
    ))


def cmd_transport_arm_playing(a):
    """Press Play while FL waits for input: FL stays stopped until the first note and starts with it."""
    if _strict_bool_arg(a, "armed") is not True:
        raise ValueError("armed must be true; use transport.stop to stop")
    _check_session_precondition(a)
    before = _safe(lambda: bool(transport.isPlaying()), None)
    expected = _track_b_expected(a, {"playing"}, "transport playing")
    _expect_track_b_value(expected, "playing", before, "transport playing")
    if before is not False:
        raise ValueError("FL is already playing; nothing was changed")
    if _wait_for_input_state() is not True:
        raise ValueError("FL's wait for input is off; nothing was changed")
    if not _safe(lambda: bool(transport.isRecording()), False):
        raise ValueError("FL's record mode is off; nothing was changed")
    transport.start()
    yield
    after = _safe(lambda: bool(transport.isPlaying()), None)
    waiting = _wait_for_input_state()
    return {
        "command": "transport.arm_playing",
        "requested": True,
        "before": before,
        "after": after,
        "wait_for_input": waiting,
        "verified": waiting is True and after is False,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_project_set_time_signature_numerator(a):
    wanted = _strict_integer(a.get("numerator"), "time-signature numerator")
    if wanted < 1 or wanted > 32:
        raise ValueError("time-signature numerator must be within 1..32")
    _check_session_precondition(a)
    if _safe(lambda: bool(transport.isPlaying()), False):
        raise ValueError("time-signature changes require stopped playback")
    if _safe(lambda: bool(transport.isRecording()), False):
        raise ValueError("time-signature changes require recording to be off")
    before = _time_signature_snapshot()
    expected = _track_b_expected(a, {"numerator"}, "time signature")
    _expect_track_b_value(
        expected, "numerator", before["numerator"], "time-signature numerator"
    )
    undone = False
    if before["numerator"] != wanted:
        undone = _save_undo(
            "Universal Bridge: time signature numerator %d" % wanted
        )
        general.setNumerator(wanted)
    yield
    after = _time_signature_snapshot()
    return {
        "command": "project.set_time_signature_numerator",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after["numerator"] == wanted,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def _move_project_history(a, direction):
    _check_session_precondition(a)
    before = _history_snapshot()
    expected = _track_b_expected(
        a, {"position", "count", "last_position", "project_dirty_flag"}, "project history"
    )
    for key in ("position", "count", "last_position", "project_dirty_flag"):
        _expect_track_b_value(expected, key, before[key], "history " + key)
    if direction == "undo":
        if not before["can_undo"]:
            raise ValueError("project undo refused because no earlier history level exists")
        target = before["last_position"] + 1
    else:
        if not before["can_redo"]:
            raise ValueError("project redo refused because no later history level exists")
        target = before["last_position"] - 1
    # NOT setUndoHistoryPos: it only throws the newest history entries away and
    # undoes nothing (measured live). general.undo() toggles, so it is no step.
    fn = _require_api(general, "undoUp" if direction == "undo" else "undoDown", "general.undoUp/undoDown")
    try:
        fn()
        yield
        after = _history_snapshot()
    except Exception as exc:
        raise _unknown_after_native("general.undoUp/undoDown", exc)
    return {
        "command": "project." + direction,
        "direction": direction,
        "requested_position": target,
        "before": before,
        "after": after,
        "verified": after["last_position"] == target and after["count"] == before["count"],
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_project_undo(a):
    return (yield from _move_project_history(a, "undo"))


def cmd_project_redo(a):
    return (yield from _move_project_history(a, "redo"))


def _channel_mix_snapshot(index):
    summary = _channel_summary(index)
    return {
        "volume": summary["volume"],
        "pan": summary["pan"],
        "muted": summary["muted"],
        "channel_fingerprint": summary["channel_fingerprint"],
    }


def _channel_identity_snapshot(index):
    summary = _channel_summary(index)
    return {
        "name": summary["name"],
        "color": summary["color"],
        "channel_fingerprint": summary["channel_fingerprint"],
    }


def _channel_route_snapshot(index):
    summary = _channel_summary(index)
    return {
        "mixer_destination": summary["mixer_track"],
        "channel_fingerprint": summary["channel_fingerprint"],
    }


def _channel_solo_snapshot(index):
    summary = _channel_summary(index)
    return {
        "soloed": summary["solo"],
        "channel_fingerprint": summary["channel_fingerprint"],
    }


def _channel_pitch_snapshot(index):
    summary = _channel_summary(index)
    return {
        "pitch": summary["pitch"],
        "pitch_semitones": summary["pitch_semitones"],
        "pitch_range": summary["pitch_range"],
        "channel_fingerprint": summary["channel_fingerprint"],
    }


def _selected_channels():
    count = int(channels.channelCount(True))
    return [
        index for index in range(count)
        if bool(_safe(lambda index=index: channels.isChannelSelected(index, True), False))
    ]


def _expect_channel(a, before, fields, label):
    if label == 'channel route' and isinstance(a.get('expected_before'), dict):
        a = dict(a, expected_before={k: v for k, v in a['expected_before'].items() if k != 'mixer_target'})
    expected = _track_b_expected(
        a, {field[0] for field in fields} | {"channel_fingerprint"}, label
    )
    if expected is None:
        return
    _expect_track_b_value(
        expected, "channel_fingerprint", before.get("channel_fingerprint"),
        "channel fingerprint"
    )
    for public, actual, tolerance in fields:
        if public == "color" and public in expected:
            wanted = expected[public]
            if (
                isinstance(wanted, bool)
                or not isinstance(wanted, int)
                or wanted < 0
                or wanted > 0xFFFFFFFF
            ):
                raise ValueError(
                    "expected_before.color must be an integer within "
                    "0..4294967295"
                )
            observed = before.get(actual)
            if not _fl_colors_equivalent(wanted, observed):
                _precondition_failure(
                    "%s %s" % (label, public), wanted, observed
                )
            continue
        _expect_track_b_value(
            expected, public, before.get(actual), "%s %s" % (label, public),
            tolerance
        )


def _displayed_group_position(channel):
    """(position, checked): where a GLOBAL channel index sits in the channel group the Channel Rack displays.

    Proven live (FL 26.1.7): channels.selectOneChannel(index, True) silently selects nothing when the channel is
    outside the displayed group, while channels.getRecEventId(index, True) takes the global index (without True it counts inside the group).
    Read-only: channels.channelCount(False) and channels.getChannelIndex(position). checked is False when the
    mapping cannot be read (the caller then keeps the old behaviour); position is None when the channel is not in
    the displayed group."""
    if not hasattr(channels, "getChannelIndex"):
        return None, False
    try:
        shown = int(channels.channelCount(False))
        mapping = [int(channels.getChannelIndex(position)) for position in range(shown)]
    except Exception:
        return None, False
    if shown < 1 or len(set(mapping)) != len(mapping):
        return None, False
    return (mapping.index(channel) if channel in mapping else None), True


def _require_displayed_channel(channel, label):
    """Refuse before any change when the channel is provably outside the displayed channel group."""
    position, checked = _displayed_group_position(channel)
    if checked and position is None:
        raise ValueError(
            "CHANNEL_NOT_IN_DISPLAYED_GROUP: channel %d is not in the channel group the Channel Rack shows, and FL "
            "cannot select it there (%s); nothing was changed. Show the group \"All\" in FL first" % (channel, label)
        )
    return position, checked


def _channel_write_target(a):
    _require_global_scope(a)
    return _channel_index(a.get("channel"))


def cmd_channel_set_mix(a):
    index = _channel_write_target(a)
    requested = {}
    if "volume" in a:
        requested["volume"] = _finite_number(a["volume"], "volume", 0.0, 1.0)
    if "pan" in a:
        requested["pan"] = _finite_number(a["pan"], "pan", -1.0, 1.0)
    if "muted" in a:
        requested["muted"] = _strict_bool_arg(a, "muted")
    if not requested:
        raise ValueError("channel.set_mix requires volume, pan, muted, or a combination")
    _check_session_precondition(a)
    before = _channel_mix_snapshot(index)
    _expect_channel(
        a, before,
        (("volume_normalized", "volume", 1e-4),
         ("pan", "pan", 1e-4), ("muted", "muted", None)),
        "channel mix"
    )
    undone = _save_undo("Universal Bridge: channel %d mix" % index)
    if "volume" in requested:
        channels.setChannelVolume(index, requested["volume"], PICKUP_NONE, True)
    if "pan" in requested:
        channels.setChannelPan(index, requested["pan"], PICKUP_NONE, True)
    if "muted" in requested:
        channels.muteChannel(index, int(requested["muted"]), True)
    yield
    after = _channel_mix_snapshot(index)
    fields = {}
    if "volume" in requested:
        fields["volume"] = after["volume"] is not None and _near(
            float(after["volume"]), requested["volume"], 1e-4
        )
    if "pan" in requested:
        fields["pan"] = after["pan"] is not None and _near(
            float(after["pan"]), requested["pan"], 1e-4
        )
    if "muted" in requested:
        fields["muted"] = after["muted"] is requested["muted"]
    return {
        "command": "channel.set_mix",
        "channel": index,
        "index_scope": "global",
        "requested": requested,
        "before": before,
        "after": after,
        "verified_fields": fields,
        "verified": all(fields.values()),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_channel_set_solo(a):
    index = _channel_write_target(a)
    wanted = _strict_bool_arg(a, "soloed")
    _check_session_precondition(a)
    before = _channel_solo_snapshot(index)
    _expect_channel(
        a, before,
        (("soloed", "soloed", None),),
        "channel solo"
    )
    undone = _save_undo("Universal Bridge: channel %d solo" % index)
    channels.soloChannel(index, int(wanted), True)
    yield
    after = _channel_solo_snapshot(index)
    return {
        "command": "channel.set_solo",
        "channel": index,
        "index_scope": "global",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after["soloed"] is wanted,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_channel_set_pitch(a):
    index = _channel_write_target(a)
    wanted = _finite_number(a.get("pitch"), "pitch", -1.0, 1.0)
    _check_session_precondition(a)
    before = _channel_pitch_snapshot(index)
    _expect_channel(
        a, before,
        (("pitch_normalized", "pitch", 1e-4),),
        "channel pitch"
    )
    undone = _save_undo("Universal Bridge: channel %d pitch" % index)
    channels.setChannelPitch(index, wanted, 0, PICKUP_NONE, True)
    yield
    after = _channel_pitch_snapshot(index)
    return {
        "command": "channel.set_pitch",
        "channel": index,
        "index_scope": "global",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after["pitch"] is not None and _near(
            float(after["pitch"]), wanted, 1e-4
        ),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_channel_select(a):
    index = _channel_write_target(a)
    if a.get("exclusive") is not True:
        raise ValueError("channel.select requires exclusive=true")
    _check_session_precondition(a)
    before = _selected_channels()
    expected = _track_b_expected(
        a, {"selected_channel_indices"}, "channel selection"
    )
    if expected is not None:
        wanted_before = expected.get("selected_channel_indices")
        if (
            not isinstance(wanted_before, list)
            or any(type(value) is not int or value < 0 for value in wanted_before)
            or wanted_before != sorted(set(wanted_before))
        ):
            raise ValueError(
                "expected_before.selected_channel_indices must be sorted, unique "
                "non-negative integers"
            )
        if wanted_before != before:
            _precondition_failure(
                "channel selection", wanted_before, before
            )
    _group_position, group_checked = _require_displayed_channel(index, "channel.select")
    channels.selectOneChannel(index, True)
    yield
    after = _selected_channels()
    return {
        "command": "channel.select",
        "displayed_group_checked": group_checked,
        "channel": index,
        "index_scope": "global",
        "exclusive": True,
        "requested": index,
        "before": before,
        "after": after,
        "verified": after == [index],
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_channel_set_identity(a):
    index = _channel_write_target(a)
    requested = {}
    if "name" in a:
        name = a["name"]
        if not isinstance(name, str):
            raise ValueError("name must be text")
        if len(name) > MAX_CHANNEL_NAME_LENGTH:
            raise ValueError("name must be at most %d characters" % MAX_CHANNEL_NAME_LENGTH)
        requested["name"] = name
    if "color" in a:
        color = a["color"]
        # Validate the public unsigned spelling now. Conversion back to FL's
        # signed Python integer happens only at the API call boundary below.
        _fl_color_argument(color)
        requested["color"] = color
    if not requested:
        raise ValueError("channel.set_identity requires name, color, or both")
    _check_session_precondition(a)
    before = _channel_identity_snapshot(index)
    _expect_channel(
        a, before, (("name", "name", None), ("color", "color", None)),
        "channel identity"
    )
    undone = _save_undo("Universal Bridge: channel %d identity" % index)
    if "name" in requested:
        channels.setChannelName(index, requested["name"], True)
    if "color" in requested:
        channels.setChannelColor(
            index, _fl_color_argument(requested["color"]), True
        )
    yield
    after = _channel_identity_snapshot(index)
    fields = {}
    if "name" in requested:
        fields["name"] = after["name"] == requested["name"]
    if "color" in requested:
        fields["color"] = _fl_colors_equivalent(
            after["color"], requested["color"]
        )
    return {
        "command": "channel.set_identity",
        "channel": index,
        "index_scope": "global",
        "requested": requested,
        "before": before,
        "after": after,
        "verified_fields": fields,
        "verified": all(fields.values()),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


@_mixer_operation(channel_route=True)
def cmd_channel_route_to_mixer(a):
    index = _channel_write_target(a)
    destination = a.get("destination")
    if isinstance(destination, bool) or not isinstance(destination, int):
        raise ValueError("destination must be an integer")
    last_insert = min(
        int(mixer.getTrackInfo(midi.TN_LastIns)),
        _mixer_track_count() - 1,
    )
    if last_insert < 0:
        raise ValueError("FL did not report a valid last mixer insert")
    if destination < -1 or destination > last_insert:
        raise ValueError(
            "destination must be -1 or a live mixer track within 0..%d"
            % last_insert
        )
    _check_session_precondition(a)
    before = _channel_route_snapshot(index)
    _expect_channel(
        a, before, (("mixer_destination", "mixer_destination", None),),
        "channel route"
    )
    undone = _save_undo("Universal Bridge: channel %d route" % index)
    channels.setTargetFxTrack(index, destination, True)
    yield
    after = _channel_route_snapshot(index)
    return {
        "command": "channel.route_to_mixer",
        "channel": index,
        "index_scope": "global",
        "requested": destination,
        "before": before,
        "after": after,
        "verified": after["mixer_destination"] == destination,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def _pattern_identity_snapshot(index):
    summary = _pattern_summary(index)
    return {"name": summary["name"], "color": summary["color"]}


def cmd_pattern_select(a):
    index = _pattern_index(a.get("pattern"))
    _check_session_precondition(a)
    before = _safe(lambda: patterns.patternNumber(), None)
    expected = _track_b_expected(
        a, {"current_pattern_number"}, "current pattern"
    )
    if expected is not None:
        _expect_track_b_value(
            expected, "current_pattern_number", before, "current pattern"
        )
    patterns.jumpToPattern(index)
    yield
    after = _safe(lambda: patterns.patternNumber(), None)
    return {
        "command": "pattern.select",
        "requested": index,
        "before": before,
        "after": after,
        "verified": after == index,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_project_save_new_version(a):
    """One documented FL global command. Host verifies the resulting new file."""
    if set(a) != {"session_fingerprint"}:
        raise ValueError("save_new_version requires only a session_fingerprint")
    _check_session_precondition(a)
    if not general.safeToEdit():
        raise ValueError("FL is not safely editable; save was not dispatched")
    if transport.isPlaying() or transport.isRecording():
        raise ValueError("Stop playback/recording before saving a diagnostic version")
    if not hasattr(midi, "FPT_SaveNew"):
        raise ValueError("This FL API does not expose FPT_SaveNew")
    # No Save fallback: never silently overwrite the active project.
    result = transport.globalTransport(
        midi.FPT_SaveNew, 1, midi.PME_System, midi.GT_Global
    )
    yield
    return {"command": "project.save_new_version", "dispatched": True,
            "transport_result": result, "project_saved": False,
            "verification_required": "host_new_file_and_clean_flag",
            **_precondition_report(a)}


def cmd_pattern_set_identity(a):
    index = _pattern_index(a.get("pattern"))
    requested = {}
    if "name" in a:
        name = a["name"]
        if not isinstance(name, str):
            raise ValueError("pattern name must be text")
        if len(name) > MAX_PATTERN_NAME_LENGTH:
            raise ValueError("pattern name must be at most 64 characters")
        requested["name"] = name
    if "color" in a:
        _fl_color_argument(a["color"])
        requested["color"] = a["color"]
    if not requested:
        raise ValueError("pattern.set_identity requires name, color, or both")
    _check_session_precondition(a)
    before = _pattern_identity_snapshot(index)
    expected = _track_b_expected(a, {"name", "color"}, "pattern identity")
    if expected is not None:
        if "name" in expected and expected["name"] != before["name"]:
            _precondition_failure("pattern name", expected["name"], before["name"])
        if "color" in expected:
            wanted_color = expected["color"]
            _fl_color_argument(wanted_color)
            if not _fl_colors_equivalent(wanted_color, before["color"]):
                _precondition_failure(
                    "pattern color", wanted_color, before["color"]
                )
    undone = _save_undo("Universal Bridge: pattern %d identity" % index)
    if "name" in requested:
        patterns.setPatternName(index, requested["name"])
    if "color" in requested:
        patterns.setPatternColor(index, _fl_color_argument(requested["color"]))
    yield
    after = _pattern_identity_snapshot(index)
    fields = {}
    if "name" in requested:
        fields["name"] = after["name"] == requested["name"]
    if "color" in requested:
        fields["color"] = _fl_colors_equivalent(
            after["color"], requested["color"]
        )
    return {
        "command": "pattern.set_identity",
        "pattern": index,
        "requested": requested,
        "before": before,
        "after": after,
        "verified_fields": fields,
        "verified": all(fields.values()),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_pattern_set_length(a):
    index = _pattern_index(a.get("pattern"))
    length = _strict_integer(a.get("length"), "pattern length")
    if length < 1 or length > MAX_PATTERN_LENGTH_BEATS:
        raise ValueError("pattern length must be within 1..4096 beats")
    _check_session_precondition(a)
    before = _safe(lambda: patterns.getPatternLength(index), None)
    expected = _track_b_expected(a, {"length_beats"}, "pattern length")
    if expected is not None:
        _expect_track_b_value(
            expected, "length_beats", before, "pattern length"
        )
    undone = _save_undo("Universal Bridge: pattern %d length" % index)
    patterns.setPatternLength(index, length)
    yield
    after = _safe(lambda: patterns.getPatternLength(index), None)
    return {
        "command": "pattern.set_length",
        "pattern": index,
        "requested": length,
        "before": before,
        "after": after,
        "verified": after == length,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def _playlist_identity_snapshot(index):
    summary = _playlist_track_summary(index)
    return {"name": summary["name"], "color": summary["color"]}


def _playlist_state_snapshot(index):
    summary = _playlist_track_summary(index)
    return {
        "muted": None if summary["muted"] is None else bool(summary["muted"]),
        "soloed": None if summary["solo"] is None else bool(summary["solo"]),
        "selected": None
        if summary["selected"] is None else bool(summary["selected"]),
    }


def cmd_playlist_set_identity(a):
    index = _playlist_track_index(a.get("track"))
    requested = {}
    if "name" in a:
        name = a["name"]
        if not isinstance(name, str):
            raise ValueError("Playlist track name must be text")
        if len(name) > MAX_PLAYLIST_TRACK_NAME_LENGTH:
            raise ValueError("Playlist track name must be at most 64 characters")
        requested["name"] = name
    if "color" in a:
        _fl_color_argument(a["color"])
        requested["color"] = a["color"]
    if not requested:
        raise ValueError("playlist.set_identity requires name, color, or both")
    _check_session_precondition(a)
    before = _playlist_identity_snapshot(index)
    expected = _track_b_expected(a, {"name", "color"}, "Playlist identity")
    if expected is not None:
        if "name" in expected and expected["name"] != before["name"]:
            _precondition_failure(
                "Playlist track name", expected["name"], before["name"]
            )
        if "color" in expected:
            _fl_color_argument(expected["color"])
            if not _fl_colors_equivalent(expected["color"], before["color"]):
                _precondition_failure(
                    "Playlist track color", expected["color"], before["color"]
                )
    undone = _save_undo("Universal Bridge: Playlist track %d identity" % index)
    if "name" in requested:
        playlist.setTrackName(index, requested["name"])
    if "color" in requested:
        playlist.setTrackColor(index, _fl_color_argument(requested["color"]))
    yield
    after = _playlist_identity_snapshot(index)
    fields = {}
    if "name" in requested:
        fields["name"] = after["name"] == requested["name"]
    if "color" in requested:
        fields["color"] = _fl_colors_equivalent(
            after["color"], requested["color"]
        )
    return {
        "command": "playlist.set_identity",
        "track": index,
        "requested": requested,
        "before": before,
        "after": after,
        "verified_fields": fields,
        "verified": all(fields.values()),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_playlist_set_state(a):
    index = _playlist_track_index(a.get("track"))
    requested = {}
    for public in ("muted", "soloed", "selected"):
        if public in a:
            requested[public] = _strict_bool_arg(a, public)
    if not requested:
        raise ValueError(
            "playlist.set_state requires muted, soloed, selected, or a combination"
        )
    _check_session_precondition(a)
    before = _playlist_state_snapshot(index)
    expected = _track_b_expected(
        a, {"muted", "soloed", "selected"}, "Playlist track state"
    )
    if expected is not None:
        for field in ("muted", "soloed", "selected"):
            if field in expected and expected[field] != before[field]:
                _precondition_failure(
                    "Playlist track %s" % field, expected[field], before[field]
                )
    undone = (
        _save_undo("Universal Bridge: Playlist track %d state" % index)
        if "muted" in requested or "soloed" in requested
        else None
    )
    if "muted" in requested:
        playlist.muteTrack(index, int(requested["muted"]), 0)
    if "soloed" in requested:
        playlist.soloTrack(index, int(requested["soloed"]), 0)
    if "selected" in requested and before["selected"] is not requested["selected"]:
        # Playlist selection exposes only a toggle. It is issued at most once
        # and never enters the generic retry helper.
        playlist.selectTrack(index)
    yield
    after = _playlist_state_snapshot(index)
    fields = {
        field: after[field] is wanted for field, wanted in requested.items()
    }
    return {
        "command": "playlist.set_state",
        "track": index,
        "requested": requested,
        "before": before,
        "after": after,
        "verified_fields": fields,
        "verified": all(fields.values()),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def _step_count(pattern):
    count = _safe(lambda: patterns.getPatternLength(pattern), None)
    if isinstance(count, bool) or not isinstance(count, int):
        raise ValueError("FL did not report an integer step count for pattern %d" % pattern)
    if count < 1 or count > MAX_STEP_COUNT:
        raise ValueError(
            "pattern %d step count must be within 1..%d (got %r)"
            % (pattern, MAX_STEP_COUNT, count)
        )
    return count


def _step_digest(pattern, channel, cells):
    return _sha256_json({
        "cells": [1 if value else 0 for value in cells],
        "channel_index": channel,
        "grid_resolution": STEP_GRID_RESOLUTION,
        "pattern_number": pattern,
        "step_count": len(cells),
    })


def _step_snapshot(pattern, channel):
    current = _safe(lambda: patterns.patternNumber(), None)
    if current != pattern:
        raise ValueError(
            "step-grid APIs are current-pattern-only: requested pattern %d, "
            "current pattern %r; nothing was changed" % (pattern, current)
        )
    count = _step_count(pattern)
    cells = []
    for position in range(count):
        cells.append(bool(channels.getGridBit(channel, position, True)))
        if (position + 1) % PARAMS_PER_TICK == 0:
            yield
    after_current = _safe(lambda: patterns.patternNumber(), None)
    if after_current != pattern:
        raise ValueError(
            "current pattern changed during the step-grid observation; "
            "discard the result and retry the read"
        )
    return {
        "pattern": pattern,
        "current_pattern": after_current,
        "channel": channel,
        "index_scope": "global",
        "step_count": count,
        "grid_resolution": STEP_GRID_RESOLUTION,
        "cells": cells,
        "digest_algorithm": STEP_DIGEST_ALGORITHM,
        "digest": _step_digest(pattern, channel, cells),
    }


def _step_snapshot_immediate(pattern, channel):
    """Capture the whole current grid without yielding before a mutation.

    The ordinary snapshot is deliberately chunked so a read does not monopolize
    FL's UI thread. A write precondition has a different requirement: after the
    last yield, re-read every cell in this one callback so a change to an early
    chunk cannot race the digest and then be overwritten by the batch.
    """
    current = _safe(lambda: patterns.patternNumber(), None)
    if current != pattern:
        raise ValueError("current pattern changed immediately before mutation")
    count = _step_count(pattern)
    cells = [
        bool(channels.getGridBit(channel, position, True))
        for position in range(count)
    ]
    if _safe(lambda: patterns.patternNumber(), None) != pattern:
        raise ValueError("current pattern changed immediately before mutation")
    return {
        "pattern": pattern,
        "current_pattern": pattern,
        "channel": channel,
        "index_scope": "global",
        "step_count": count,
        "grid_resolution": STEP_GRID_RESOLUTION,
        "cells": cells,
        "digest_algorithm": STEP_DIGEST_ALGORITHM,
        "digest": _step_digest(pattern, channel, cells),
    }


def _sequence_target(a):
    _require_global_scope(a)
    pattern = a.get("pattern")
    if isinstance(pattern, bool) or not isinstance(pattern, int) or pattern < 1:
        raise ValueError("pattern must be an integer of 1 or greater")
    channel = _channel_index(a.get("channel"))
    return pattern, channel


def cmd_sequencer_get(a):
    if set(a) - {"pattern", "channel", "index_scope"}:
        raise ValueError("sequencer.get received unsupported arguments")
    pattern, channel = _sequence_target(a)
    result = yield from _step_snapshot(pattern, channel)
    result["command"] = "sequencer.get"
    result["unsaved_changes"] = _safe(lambda: general.getChangedFlag(), None)
    result["warnings"] = [
        "FL's grid-bit API addresses the current pattern only; this read "
        "refused to switch patterns implicitly."
    ]
    return result


def cmd_sequencer_set(a):
    if "expected_before" in a:
        raise ValueError(
            "sequencer.set does not accept generic expected_before; its required "
            "expected_digest is the one authoritative concurrency guard"
        )
    pattern, channel = _sequence_target(a)
    _check_session_precondition(a)
    expected_digest = a.get("expected_digest")
    if (
        not isinstance(expected_digest, str)
        or len(expected_digest) != 64
        or any(ch not in "0123456789abcdef" for ch in expected_digest)
    ):
        raise ValueError("expected_digest must be 64 lowercase hex characters")
    updates = a.get("updates")
    if (
        not isinstance(updates, list)
        or not updates
        or len(updates) > MAX_VERIFIED_STEP_COUNT
    ):
        raise ValueError(
            "updates must contain 1..%d cells" % MAX_VERIFIED_STEP_COUNT
        )
    parsed = []
    seen = set()
    for item in updates:
        if not isinstance(item, dict) or set(item) != {"step_index", "enabled"}:
            raise ValueError("each update must contain only step_index and enabled")
        step = item["step_index"]
        enabled = item["enabled"]
        if isinstance(step, bool) or not isinstance(step, int) or step < 0:
            raise ValueError("step_index must be a non-negative integer")
        if type(enabled) is not bool:
            raise ValueError("enabled must be true or false")
        if step in seen:
            raise ValueError("updates must not contain duplicate step indices")
        seen.add(step)
        parsed.append({"step_index": step, "enabled": enabled})

    before = yield from _step_snapshot(pattern, channel)
    if any(item["step_index"] >= before["step_count"] for item in parsed):
        raise ValueError("step_index is outside the pattern's absolute step grid")
    if before["digest"] != expected_digest:
        raise ValueError(
            "expected_digest conflict: the current step grid changed; nothing "
            "was written and the batch was not retried"
        )
    step_count = before["step_count"]
    if step_count > MAX_VERIFIED_STEP_COUNT:
        raise ValueError(
            "verified step writes support at most %d cells so the atomic "
            "digest check stays within FL's idle-tick budget (got %d); "
            "nothing was changed"
            % (MAX_VERIFIED_STEP_COUNT, step_count)
        )
    atomic_calls = step_count + len(parsed) + SEQUENCER_WRITE_FIXED_CALLS
    if atomic_calls > SEQUENCER_WRITE_CALL_BUDGET:
        max_updates = max(
            0,
            SEQUENCER_WRITE_CALL_BUDGET
            - SEQUENCER_WRITE_FIXED_CALLS
            - step_count,
        )
        raise ValueError(
            "step batch is too large for one atomic FL idle tick: pattern "
            "length %d permits at most %d updates (got %d); split the batch "
            "and refresh the digest between calls"
            % (step_count, max_updates, len(parsed))
        )
    # The chunked observation above yielded between cell ranges. Re-read the
    # full grid without yielding immediately before mutation so an edit to an
    # already-read cell cannot slip between the digest guard and this batch.
    # This unconditional boundary also prevents the final read chunk from
    # sharing a callback with the atomic recheck/write section.
    yield
    immediate_before = _step_snapshot_immediate(pattern, channel)
    if immediate_before["digest"] != expected_digest:
        raise ValueError(
            "expected_digest conflict immediately before mutation: the current "
            "step grid changed; nothing was written and the batch was not retried"
        )
    before = immediate_before
    undone = _save_undo(
        "Universal Bridge: pattern %d channel %d steps" % (pattern, channel)
    )
    for item in parsed:
        channels.setGridBit(
            channel, item["step_index"], int(item["enabled"]), True
        )
    yield
    after = yield from _step_snapshot(pattern, channel)
    verified_cells = []
    for item in parsed:
        actual = after["cells"][item["step_index"]]
        verified_cells.append({
            "step_index": item["step_index"],
            "requested_enabled": item["enabled"],
            "after_enabled": actual,
            "verified": actual is item["enabled"],
        })
    fields_ok = all(item["verified"] for item in verified_cells)
    report = _precondition_report(a)
    report["expected_before_applied"] = True
    return {
        "command": "sequencer.set",
        "pattern": pattern,
        "channel": channel,
        "index_scope": "global",
        "expected_digest": expected_digest,
        "requested_updates": parsed,
        "before": before,
        "after": after,
        "verified_cells": verified_cells,
        "verified": fields_ok,
        "undo_point_created": undone,
        **report,
    }


# Step parameters: name -> (midi.p* number, lowest, highest accepted value).
# pShift (7) is read only: its range depends on the project PPQ.
STEP_PARAMS = {
    "pitch": (0, 0, 127), "velocity": (1, 0, 127), "release": (2, 0, 127),
    "fine_pitch": (3, 0, 240), "pan": (4, 0, 127), "mod_x": (5, 0, 255),
    "mod_y": (6, 0, 255),
}
STEP_PARAM_SHIFT = 7


def _step_state(pattern, channel, step):
    """One step of the current pattern: grid bit, parameters and their digest."""
    current = _safe(lambda: patterns.patternNumber(), None)
    if current != pattern:
        raise ValueError(
            "step APIs are current-pattern-only: requested pattern %d, "
            "current pattern %r; nothing was changed" % (pattern, current)
        )
    if step >= _step_count(pattern):
        raise ValueError("step_index is outside the pattern's step grid")
    enabled = bool(channels.getGridBit(channel, step, True))
    numbers = {name: spec[0] for name, spec in STEP_PARAMS.items()}
    numbers["shift"] = STEP_PARAM_SHIFT
    params = {}
    for name, number in numbers.items():
        value = channels.getCurrentStepParam(channel, step, number, True)
        if type(value) is not int:
            raise ValueError("FL did not report an integer step parameter %s" % name)
        params[name] = value
    state = {
        "pattern": pattern,
        "channel": channel,
        "channel_name": channels.getChannelName(channel, True),
        "channel_fingerprint": _channel_summary(channel)["channel_fingerprint"],
        "step_index": step,
        "enabled": enabled,
        "params": params,
    }
    state["digest"] = _sha256_json(state)
    state["digest_algorithm"] = STEP_DIGEST_ALGORITHM
    state["index_scope"] = "global"
    return state


def _step_index_arg(a):
    step = _strict_integer(a.get("step_index"), "step_index")
    if step < 0:
        raise ValueError("step_index must be a non-negative integer")
    return step


def cmd_sequencer_step_get(a):
    if set(a) - {"pattern", "channel", "index_scope", "step_index"}:
        raise ValueError("sequencer.step_get received unsupported arguments")
    pattern, channel = _sequence_target(a)
    result = _step_state(pattern, channel, _step_index_arg(a))
    result["command"] = "sequencer.step_get"
    result["unsaved_changes"] = _safe(lambda: general.getChangedFlag(), None)
    return result


def cmd_sequencer_step_set(a):
    """Set one parameter of one step that is already on."""
    if "expected_before" in a:
        raise ValueError(
            "sequencer.step_set does not accept expected_before; expected_digest is its guard"
        )
    pattern, channel = _sequence_target(a)
    _check_session_precondition(a)
    step = _step_index_arg(a)
    param = a.get("param")
    if not isinstance(param, str) or param not in STEP_PARAMS:
        raise ValueError("param must be one of: %s" % ", ".join(sorted(STEP_PARAMS)))
    number, low, high = STEP_PARAMS[param]
    value = _strict_integer(a.get("value"), "value")
    if value < low or value > high:
        raise ValueError("%s must be within %d..%d" % (param, low, high))
    expected_digest = a.get("expected_digest")
    before = _step_state(pattern, channel, step)
    if not isinstance(expected_digest, str) or before["digest"] != expected_digest:
        raise ValueError("expected_digest conflict: the step changed; nothing was changed")
    if not before["enabled"]:
        raise ValueError("the step is off; switch it on with sequencer.set first; nothing was changed")
    undone = _save_undo(
        "Universal Bridge: pattern %d channel %d step %d %s" % (pattern, channel, step, param)
    )
    channels.setStepParameterByIndex(channel, pattern, step, number, value, True)
    yield
    after = _step_state(pattern, channel, step)
    return {
        "command": "sequencer.step_set",
        "pattern": pattern,
        "channel": channel,
        "index_scope": "global",
        "step_index": step,
        "param": param,
        "requested": value,
        "expected_digest": expected_digest,
        "before": before,
        "after": after,
        "verified": (after["channel_fingerprint"] == before["channel_fingerprint"]
                     and after["enabled"] and after["params"][param] == value),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def _release_active_note(active):
    """Send one registered note-off, retaining failures for deinit cleanup."""
    if (
        active.get("project_invalidated")
        or active.get("session_fingerprint", SESSION_FINGERPRINT)
        != SESSION_FINGERPRINT
    ):
        # Channel indices may now refer to instruments in another project.
        # Discard old cleanup debt instead of sending note-offs to that target.
        try:
            _active_notes.remove(active)
        except ValueError:
            pass
        active["project_invalidated"] = True
        active["release_pending"] = False
        return False
    try:
        channels.midiNoteOn(
            active["channel"], active["note"], 0, active["midi_channel"]
        )
    except Exception:
        active["release_pending"] = True
        return False
    try:
        _active_notes.remove(active)
    except ValueError:
        pass
    active["note_off_sent"] = True
    active["release_pending"] = False
    return True


def _cleanup_active_notes(force_all=False):
    """Retry due note-offs, or release every note while the script unloads."""
    for active in list(_active_notes):
        if (
            force_all
            or active.get("release_pending")
            or active.get("due_tick", _idle_tick + 1) <= _idle_tick
        ):
            _release_active_note(active)


def cmd_channel_trigger_note(a):
    index = _channel_write_target(a)
    note = a.get("note")
    velocity = a.get("velocity")
    duration = a.get("duration_ms", 250)
    midi_channel = a.get("midi_channel", -1)
    for value, label, low, high in (
        (note, "note", 0, 127),
        (velocity, "velocity", 1, 127),
        (duration, "duration_ms", 20, 5000),
        (midi_channel, "midi_channel", -1, 15),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError("%s must be an integer within %d..%d" % (label, low, high))
    _check_session_precondition(a)
    before = _channel_summary(index)
    expected = _track_b_expected(a, {"channel_fingerprint"}, "channel note target")
    _expect_track_b_value(
        expected, "channel_fingerprint", before["channel_fingerprint"],
        "channel fingerprint"
    )

    # MIDI note-off has no voice identifier. A second overlapping audition of
    # the same target/note/channel would be cut short when the earlier job sent
    # its off, so refuse that ambiguous overlap before dispatching another on.
    for pending in _active_notes:
        if (
            not pending.get("note_off_sent")
            and pending.get("channel") == index
            and pending.get("note") == note
            and pending.get("midi_channel") == midi_channel
        ):
            raise ValueError(
                "the same channel/note/MIDI-channel audition is already active; "
                "wait for its note-off before retrying"
            )

    active = {
        "session_fingerprint": SESSION_FINGERPRINT,
        "channel": index,
        "note": note,
        "midi_channel": midi_channel,
        "due_tick": None,
        "note_off_sent": False,
        "release_pending": False,
    }
    sent_on = False
    note_off_sent = False
    # channels.getActivityLevel(index, useGlobalIndex) is the only documented trace of a channel having played.
    activity_reader = vars(channels).get("getActivityLevel")

    def activity():
        if not callable(activity_reader):
            return None
        value = _safe(lambda: activity_reader(index, True), None)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        return float(value)

    activity_before = activity()
    activity_peak = None
    try:
        channels.midiNoteOn(index, note, velocity, midi_channel)
        sent_on = True
        active["due_tick"] = _idle_tick + max(
            1, int(math.ceil(float(duration) / NOTE_TICK_MS))
        )
        _active_notes.append(active)
        # Every active note is checked once per global OnIdle callback. This
        # job can therefore be resumed round-robin with scans and other notes
        # without multiplying its audible duration by the number of jobs.
        while not active["note_off_sent"] and _idle_tick < active["due_tick"]:
            yield
            level = activity()
            if level is not None and (activity_peak is None or level > activity_peak):
                activity_peak = level
    finally:
        if sent_on and not active["note_off_sent"] and not active["release_pending"]:
            active["release_pending"] = True
            note_off_sent = _release_active_note(active)
        else:
            note_off_sent = active["note_off_sent"]
    return {
        "command": "channel.trigger_note",
        "channel": index,
        "index_scope": "global",
        "note": note,
        "velocity": velocity,
        "duration_ms": duration,
        "midi_channel": midi_channel,
        "dispatched": sent_on,
        "note_off_sent": note_off_sent,
        "activity_before": activity_before,
        "activity_peak": activity_peak,
        "activity_rose": (
            None if activity_before is None or activity_peak is None else activity_peak > activity_before
        ),
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_channels_reroll_loop_starter_loop(a):
    """Dispatch one explicit Loop Starter reroll with a channel guard.

    FL exposes no public identity getter for the newly selected loop. The
    operation therefore never enters the preset-selection proof path and
    always reports dispatch-only semantics. In particular, an exception after
    the API call is not retried: the caller must re-read the channel.
    """
    allowed = {
        "channel", "index_scope", "session_fingerprint", "expected_before",
    }
    unknown = set(a) - allowed
    if unknown:
        raise ValueError(
            "channels.rerollLoopStarterLoop received unknown arguments: %s"
            % ", ".join(sorted(unknown))
        )
    index = _channel_write_target(a)
    _check_session_precondition(a)
    before = _channel_summary(index)
    expected = _track_b_expected(
        a, {"channel_fingerprint"}, "Loop Starter channel target"
    )
    _expect_track_b_value(
        expected,
        "channel_fingerprint",
        before.get("channel_fingerprint"),
        "Loop Starter channel fingerprint",
    )
    undone = _save_undo("Universal Bridge: reroll Loop Starter channel %d" % index)
    dispatched = False
    warnings = [
        "FL exposes no authoritative identity readback for the rerolled Loop Starter loop; "
        "the sound choice is not verified.",
    ]
    try:
        channels.rerollLoopStarterLoop(index, True)
        dispatched = True
    except Exception as exc:
        warnings.append(
            "Loop Starter reroll dispatch outcome is unknown: %s" % exc
        )
    after = _safe(lambda: _channel_summary(index), {})
    return {
        "command": "channels.rerollLoopStarterLoop",
        "channel": index,
        "index_scope": "global",
        "before_channel_fingerprint": before.get("channel_fingerprint"),
        "after_channel_fingerprint": after.get("channel_fingerprint"),
        "dispatched": dispatched,
        "identity_verified": False,
        "verified": False,
        "verification_basis": "dispatch_only_no_identity_readback",
        "undo_point_created": undone,
        "session_fingerprint": SESSION_FINGERPRINT,
        "session_precondition_applied": a.get("session_fingerprint") is not None,
        "expected_before_applied": a.get("expected_before") is not None,
        "project_saved": False,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Creative targeting, section markers, and public REC-event automation
# ---------------------------------------------------------------------------


def _arrangement_marker_names():
    """Read the contiguous public marker-name index without inventing times."""
    names = []
    for index in range(MAX_ARRANGEMENT_MARKERS_SCANNED):
        name = _safe(lambda index=index: arrangement.getMarkerName(index), "")
        if not isinstance(name, str) or not name:
            break
        names.append(name)
    return names


def _marker_jump_state():
    """What can be read around a marker jump: playhead ticks, selection ends and transport flags."""
    return {
        "song_pos_ticks": _safe(lambda: transport.getSongPos(midi.SONGLENGTH_ABSTICKS), None),
        "selection_start": _safe(lambda: arrangement.selectionStart(), None),
        "selection_end": _safe(lambda: arrangement.selectionEnd(), None),
        "playing": _safe(lambda: bool(transport.isPlaying()), None),
        "recording": _safe(lambda: bool(transport.isRecording()), None),
    }


def cmd_arrangement_jump_to_marker(a):
    """Move to the previous or next marker: one arrangement.jumpToMarker(delta, select) call.

    FL has no marker-time getter, so which marker was reached cannot be checked. verified is true
    when the playhead moved and null when it did not (one marker, already on it), never false.
    """
    if set(a) - {"delta", "select", "session_fingerprint", "expected_before"}:
        raise ValueError("arrangement.jump_to_marker received unsupported arguments")
    delta = _strict_integer(a.get("delta"), "delta")
    if delta not in (-1, 1):
        raise ValueError("delta must be -1 (previous marker) or 1 (next marker)")
    select = _lean_bool(a, "select")
    _check_session_precondition(a)
    before = _marker_jump_state()
    if before["playing"] is not False or before["recording"] is not False:
        raise ValueError("arrangement.jump_to_marker requires stopped playback and recording off; nothing was changed")
    if not _arrangement_marker_names():
        raise ValueError("the arrangement has no markers; nothing was changed")
    expected = _track_b_expected(a, {"song_pos_ticks"}, "marker jump")
    _expect_track_b_value(expected, "song_pos_ticks", before["song_pos_ticks"], "song position in ticks")
    arrangement.jumpToMarker(delta, 1 if select else 0)
    yield
    after = _marker_jump_state()
    moved = (before["song_pos_ticks"] is not None and after["song_pos_ticks"] is not None
             and after["song_pos_ticks"] != before["song_pos_ticks"]
             # a running transport moves the playhead by itself
             and after["playing"] is False and after["recording"] is False)
    return {
        "command": "arrangement.jump_to_marker",
        "requested": {"delta": delta, "select": select},
        "before": before,
        "after": after,
        "verified": True if moved else None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_creative_piano_roll_target(a):
    """Observe the current editor target without changing selection or notes."""
    if a:
        raise ValueError("creative.piano_roll_target accepts no arguments")
    window_id = getattr(midi, "widPianoRoll", None)
    return {
        "channel_indices": _selected_channels(),
        "pattern_number": _strict_integer(patterns.patternNumber(), "current pattern"),
        "piano_roll_visible": _safe(lambda: bool(ui.getVisible(window_id)), None),
        "session_fingerprint": SESSION_FINGERPRINT,
    }


def cmd_creative_prepare_piano_roll(a):
    """Select one global channel/pattern and focus the Piano Roll.

    This changes transient UI targeting only. The host-side creative subsystem
    writes and triggers the separate Piano Roll script after this receipt.
    """
    _require_global_scope(a)
    channel = _channel_index(a.get("channel"))
    pattern = _strict_integer(a.get("pattern"), "pattern")
    maximum = _strict_integer(patterns.patternMax(), "maximum pattern number")
    if pattern < 1 or pattern > maximum:
        raise ValueError("pattern must be within the live range 1..%d" % maximum)
    _check_session_precondition(a)
    expected_target_fingerprint = a.get("target_fingerprint")
    if expected_target_fingerprint is not None:
        if (
            not isinstance(expected_target_fingerprint, str)
            or len(expected_target_fingerprint) != 64
            or any(c not in "0123456789abcdef" for c in expected_target_fingerprint)
        ):
            raise ValueError("target_fingerprint must be 64 lowercase hex characters")
        target = {
            "target_kind": "channel_generator",
            "index": channel,
            "channel": channel,
            "slot": -1,
            "use_global_index": True,
            "index_scope": "global",
        }
        observation = _plugin_observation(target)
        if observation["target_fingerprint"] != expected_target_fingerprint:
            raise ValueError(
                "target fingerprint precondition failed; re-read the plug-in target"
            )
    group_position, group_checked = _require_displayed_channel(channel, "creative.prepare_piano_roll")
    # channels.getRecEventId takes the GLOBAL index (proven live 15.11.2026: with the position in the displayed
    # group the Piano Roll of another channel opened and FL selected that channel).
    before_channels = _selected_channels()
    before_pattern = _strict_integer(patterns.patternNumber(), "current pattern")
    window_id = getattr(midi, "widPianoRoll", None)
    can_open_event_editor = (
        hasattr(ui, "openEventEditor")
        and hasattr(channels, "getRecEventId")
        and hasattr(midi, "REC_Chan_PianoRoll")
        and hasattr(midi, "EE_PR")
    )
    if not can_open_event_editor and (
        window_id is None or not hasattr(ui, "showWindow")
    ):
        raise ValueError("FL does not expose ui.showWindow(midi.widPianoRoll)")
    before_visible = _safe(lambda: bool(ui.getVisible(window_id)), None)
    already_visible_target = (
        before_visible is True
        and before_channels == [channel]
        and before_pattern == pattern
    )
    patterns.jumpToPattern(pattern)
    channels.selectOneChannel(channel, True)
    # openEventEditor is a toggle in some FL builds.  Calling it again for an
    # already-visible target therefore closes the Piano Roll, which is
    # especially harmful between a note apply and its read-only persistence
    # check.  Selection above is idempotent; leave the visible matching editor
    # alone and only open it when the target or visibility actually differs.
    if can_open_event_editor and not already_visible_target:
        ui.openEventEditor(
            channels.getRecEventId(channel, True) + midi.REC_Chan_PianoRoll,
            midi.EE_PR,
        )
    elif not can_open_event_editor and not already_visible_target:
        ui.showWindow(window_id)
    yield
    # A build may report the event editor as closed after openEventEditor even
    # though the target selection succeeded.  Recover the transient UI state
    # with the non-toggle showWindow call before reporting the receipt.
    after_visible = _safe(lambda: bool(ui.getVisible(window_id)), None)
    if (
        after_visible is False
        and window_id is not None
        and hasattr(ui, "showWindow")
    ):
        ui.showWindow(window_id)
        yield
    if expected_target_fingerprint is not None:
        after_observation = _plugin_observation(target)
        if after_observation["target_fingerprint"] != expected_target_fingerprint:
            raise ValueError(
                "target fingerprint changed while preparing the Piano Roll"
            )
    after_channels = _selected_channels()
    after_pattern = _strict_integer(patterns.patternNumber(), "current pattern")
    after_visible = _safe(lambda: bool(ui.getVisible(window_id)), None)
    return {
        "command": "creative.prepare_piano_roll",
        "channel_index": channel,
        "displayed_group_checked": group_checked,
        "displayed_group_position": group_position,
        "target_fingerprint": (
            expected_target_fingerprint
            if expected_target_fingerprint is not None
            else None
        ),
        "pattern_number": pattern,
        "before_channel_indices": before_channels,
        "after_channel_indices": after_channels,
        "before_pattern_number": before_pattern,
        "after_pattern_number": after_pattern,
        "piano_roll_visible_before": before_visible,
        "piano_roll_visible_after": after_visible,
        "selected_target_verified": (
            after_channels == [channel] and after_pattern == pattern
        ),
        "piano_roll_visibility_verified": (
            None if after_visible is None else bool(after_visible)
        ),
        "session_fingerprint": SESSION_FINGERPRINT,
        "session_precondition_applied": a.get("session_fingerprint") is not None,
        "project_saved": False,
    }


def cmd_arrangement_add_markers(a):
    """Add bounded absolute timeline markers and verify their names appeared.

    Image-Line exposes marker names by index but no marker-time getter. The
    response therefore proves name-count growth after a later idle tick and
    reports requested time plus its FL hint, while explicitly leaving time
    verification unavailable.
    """
    values = a.get("markers")
    if not isinstance(values, list) or not (
            1 <= len(values) <= MAX_ARRANGEMENT_MARKERS_PER_WRITE):
        raise ValueError(
            "markers must contain 1..%d entries"
            % MAX_ARRANGEMENT_MARKERS_PER_WRITE
        )
    parsed = []
    for index, value in enumerate(values):
        if not isinstance(value, dict) or set(value) != {"time_ticks", "name"}:
            raise ValueError(
                "marker %d must contain exactly time_ticks and name" % index
            )
        ticks = _strict_integer(value.get("time_ticks"), "marker time_ticks")
        name = value.get("name")
        if ticks < 0 or ticks > 0x7FFFFFFF:
            raise ValueError("marker time_ticks must be within 0..2147483647")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("marker name must be non-empty text")
        if len(name) > MAX_ARRANGEMENT_MARKER_NAME_LENGTH:
            raise ValueError(
                "marker name must be at most %d characters"
                % MAX_ARRANGEMENT_MARKER_NAME_LENGTH
            )
        parsed.append((ticks, name))
    _check_session_precondition(a)
    if _safe(lambda: bool(transport.isPlaying()), False):
        raise ValueError("arrangement marker writes require stopped playback")
    if _safe(lambda: bool(transport.isRecording()), False):
        raise ValueError("arrangement marker writes require recording to be off")
    before = _arrangement_marker_names()
    before_counts = {name: before.count(name) for _ticks, name in parsed}
    undone = _save_undo("Universal Bridge: add arrangement markers")
    requested = []
    for ticks, name in parsed:
        arrangement.addAutoTimeMarker(ticks, name)
        requested.append({
            "time_ticks": ticks,
            "name": name,
            "time_hint": _safe(
                lambda ticks=ticks: arrangement.currentTimeHint(1, ticks), ""
            ) or "",
        })
    yield
    after = _arrangement_marker_names()
    names_verified = all(
        after.count(name) >= before_counts[name] + sum(
            1 for _ticks, requested_name in parsed if requested_name == name
        )
        for name in before_counts
    )
    return {
        "command": "arrangement.add_markers",
        "requested": requested,
        "before_marker_names": before,
        "after_marker_names": after,
        "names_verified": names_verified,
        "times_verified": False,
        "verification_status": (
            "name_count_verified_time_unobservable"
            if names_verified else "marker_name_readback_unverified"
        ),
        # The public API has no marker-time readback. Never roll a partial
        # observation into the kernel's fully verified meaning.
        "verified": False,
        "undo_point_created": undone,
        "session_fingerprint": SESSION_FINGERPRINT,
        "session_precondition_applied": a.get("session_fingerprint") is not None,
        "project_saved": False,
    }


def _automation_target(a):
    kind = a.get("target_kind")
    prop = a.get("property")
    index = a.get("target_index")
    if kind not in ("mixer", "channel"):
        raise ValueError("target_kind must be mixer or channel")
    if kind == "mixer":
        track_args = {
            "track": index,
            "allow_master": a.get("allow_master", False),
        }
        index = _lean_track(track_args)
        definitions = {
            "volume": (
                getattr(midi, "REC_Mixer_Vol"),
                lambda: mixer.getTrackVolume(index),
                lambda value: value,
            ),
            "pan": (
                getattr(midi, "REC_Mixer_Pan"),
                lambda: mixer.getTrackPan(index),
                lambda value: (float(value) + 1.0) / 2.0,
            ),
            "stereo_separation": (
                getattr(midi, "REC_Mixer_SS"),
                lambda: mixer.getTrackStereoSep(index),
                lambda value: (float(value) + 1.0) / 2.0,
            ),
        }
        if prop not in definitions:
            raise ValueError(
                "mixer automation property must be volume, pan, or stereo_separation"
            )
        base, getter, normalize = definitions[prop]
        event_id = int(base) + int(mixer.getTrackPluginId(index, 0))
    else:
        _require_global_scope(a)
        index = _channel_index(index)
        definitions = {
            "volume": (
                getattr(midi, "REC_Chan_Vol"),
                lambda: channels.getChannelVolume(index, 0, True),
                lambda value: value,
            ),
            "pan": (
                getattr(midi, "REC_Chan_Pan"),
                lambda: channels.getChannelPan(index, True),
                lambda value: (float(value) + 1.0) / 2.0,
            ),
        }
        if prop not in definitions:
            raise ValueError("channel automation property must be volume or pan")
        base, getter, normalize = definitions[prop]
        event_id = int(base) + int(channels.getRecEventId(index, True))
    return kind, index, prop, event_id, getter, normalize


def cmd_automation_record_value(a):
    """Dispatch one documented REC event while FL is actively recording.

    The controlled value is read back later. FL exposes no automation-point
    getter, so event capture itself remains explicitly unobservable.
    """
    normalized = _lean_value(a, "value_normalized", 0.0, 1.0)
    _check_session_precondition(a)
    kind, index, prop, event_id, getter, normalize = _automation_target(a)
    if not _safe(lambda: bool(transport.isPlaying()), False):
        raise ValueError("automation capture requires active playback")
    if not _safe(lambda: bool(transport.isRecording()), False):
        raise ValueError("automation capture requires FL recording to be enabled")
    before_native = _safe(getter, None)
    before = None if before_native is None else normalize(before_native)
    expected = a.get("expected_before")
    if expected is not None:
        if isinstance(expected, bool) or not isinstance(expected, (int, float)):
            raise ValueError("expected_before must be a normalized number")
        if not math.isfinite(float(expected)) or not 0.0 <= float(expected) <= 1.0:
            raise ValueError("expected_before must be within 0..1")
        if not _near(before, float(expected), 1e-4):
            _precondition_failure("automation target", expected, before)
    before_position = _safe(
        lambda: transport.getSongPos(midi.SONGLENGTH_ABSTICKS), None
    )
    undone = _save_undo(
        "Universal Bridge: record %s %d %s automation" % (kind, index, prop)
    )
    maximum = int(getattr(midi, "FromMIDI_Max", 65536))
    controller_value = int(round(normalized * maximum))
    flags = int(getattr(midi, "REC_MIDIController"))
    event_result = general.processRECEvent(event_id, controller_value, flags)
    yield
    after_native = _safe(getter, None)
    after = None if after_native is None else normalize(after_native)
    after_position = _safe(
        lambda: transport.getSongPos(midi.SONGLENGTH_ABSTICKS), None
    )
    value_verified = _near(after, normalized, 2e-3)
    capture_conditions_held = bool(
        _safe(lambda: bool(transport.isPlaying()), False)
        and _safe(lambda: bool(transport.isRecording()), False)
    )
    return {
        "command": "automation.record_value",
        "target_kind": kind,
        "target_index": index,
        "property": prop,
        "event_id": event_id,
        "controller_value": controller_value,
        "process_rec_event_result": event_result,
        "requested_normalized": normalized,
        "before_normalized": before,
        "after_normalized": after,
        "control_value_verified": value_verified,
        "capture_conditions_held": capture_conditions_held,
        "song_position_before_ticks": before_position,
        "song_position_after_ticks": after_position,
        "automation_event_recorded": None,
        "automation_event_verification": "unavailable_no_public_point_getter",
        "verified": False,
        "undo_point_created": undone,
        "session_fingerprint": SESSION_FINGERPRINT,
        "session_precondition_applied": a.get("session_fingerprint") is not None,
        "expected_before_applied": expected is not None,
        "project_saved": False,
    }


# ---------------------------------------------------------------------------
# Read-only extensions (fork of the vendored script; see docs/VENDORED.md)
# ---------------------------------------------------------------------------

# Fixed allow-list for api.inventory: only API modules this script already
# imports. Any other module name is refused.
API_INVENTORY_MODULES = (
    "arrangement", "channels", "device", "general", "midi", "mixer",
    "patterns", "playlist", "plugins", "transport", "ui",
)
API_INVENTORY_DEFAULT_LIMIT = 200
API_INVENTORY_MAX_LIMIT = 500


def cmd_api_inventory(a):
    """List the public names of one allow-listed FL API module, paged.

    Names only, like api.candidates: the module namespace is read as a dict
    and nothing in it is ever called or looked up through getattr. Plain int
    constants (midi.REC_*) also report their value.
    """
    unknown = set(a) - {"module", "offset", "limit"}
    if unknown:
        raise ValueError("api.inventory accepts only module, offset and limit")
    modules = {
        "arrangement": arrangement, "channels": channels, "device": device,
        "general": general, "midi": midi, "mixer": mixer,
        "patterns": patterns, "playlist": playlist, "plugins": plugins,
        "transport": transport, "ui": ui,
    }
    name = a.get("module")
    if not isinstance(name, str) or name not in modules:
        raise ValueError(
            "module must be one of: %s" % ", ".join(API_INVENTORY_MODULES)
        )
    offset = _strict_integer(a.get("offset", 0), "offset")
    limit = _strict_integer(
        a.get("limit", API_INVENTORY_DEFAULT_LIMIT), "limit"
    )
    if offset < 0:
        raise ValueError("offset must not be negative")
    if limit < 1 or limit > API_INVENTORY_MAX_LIMIT:
        raise ValueError(
            "limit must be within 1..%d" % API_INVENTORY_MAX_LIMIT
        )
    namespace = vars(modules[name])
    public = sorted(
        key for key in namespace
        if isinstance(key, str) and not key.startswith("_")
    )
    entries = []
    for key in public[offset:offset + limit]:
        value = namespace[key]
        entry = {"name": key, "callable": bool(callable(value))}
        if type(value) is int:
            entry["value"] = value
        entries.append(entry)
    end = offset + len(entries)
    return {
        "schema_version": "1.0", "scope": "names_only", "module": name,
        "total": len(public), "offset": offset, "limit": limit,
        "returned": len(entries),
        "next_offset": end if end < len(public) else None,
        "names": entries,
        "session_fingerprint": SESSION_FINGERPRINT,
        "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "semantics_verified": False, "project_modified": False,
    }


def cmd_arrangement_markers(a):
    """Read arrangement marker names and their count; never changes FL.

    Uses the same arrangement.getMarkerName walk that arrangement.add_markers
    uses for its readback. No marker-time getter is known to exist, so none is
    guessed at: times are reported as unavailable.
    """
    if a:
        raise ValueError("arrangement.markers accepts no arguments")
    session = SESSION_FINGERPRINT
    names = _arrangement_marker_names()
    if SESSION_FINGERPRINT != session:
        raise ValueError("session changed during observation; discard the read")
    return {
        "schema_version": "1.0", "scope": "marker_names",
        "count": len(names), "names": names,
        "getter_used": "arrangement.getMarkerName",
        "scan_limit": MAX_ARRANGEMENT_MARKERS_SCANNED,
        "truncated": len(names) >= MAX_ARRANGEMENT_MARKERS_SCANNED,
        "contiguous_until_first_blank": True,
        "times_available": False,
        "has_markers": bool(names),
        **_marker_jump_state(),
        "session_fingerprint": session,
        "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "semantics_verified": False, "project_modified": False,
    }


MAIN_SHUFFLE_NATIVE_MAX = 128


def cmd_general_main_shuffle_rec(a):
    """Read main shuffle through a REC event with the read flag only.

    general.processRECEvent(REC_MainShuffle, 0, REC_GetValue); no write or
    update flag is passed. The unit (0..FromMIDI_Max) is not yet checked
    against FL's Main Swing display, hence semantics_verified False.
    """
    if a:
        raise ValueError("general.main_shuffle_rec accepts no arguments")
    reader = vars(general).get("processRECEvent")
    event = vars(midi).get("REC_MainShuffle")
    flag = vars(midi).get("REC_GetValue")
    for item in (event, flag):
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError(
                "midi.REC_MainShuffle/REC_GetValue are unavailable; nothing was changed"
            )
    # Live values (FL 26.1.7 inventory, docs/evidence/raw/bridge-reads-20261115.json):
    # REC_MainShuffle 1073741825 (0x40000001), REC_GetValue 2. Any other value
    # could make processRECEvent write, so nothing is called then.
    if event != 1073741825 or flag != 2:
        raise ValueError(
            "midi.REC_MainShuffle/REC_GetValue differ from the documented live "
            "values (1073741825, 2); nothing was changed"
        )
    if not callable(reader):
        raise ValueError(
            "general.processRECEvent is unavailable; nothing was changed"
        )
    maximum = int(getattr(midi, "FromMIDI_Max", 65536))
    session = SESSION_FINGERPRINT
    first, second = reader(event, 0, flag), reader(event, 0, flag)
    for value in (first, second):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
            raise ValueError("FL returned an invalid REC main shuffle value")
    if first != second or SESSION_FINGERPRINT != session:
        raise ValueError("main shuffle/session changed during observation; discard the read")
    # Experiment E1 (16.11.2026, FL 26.1.7): the raw value equals FLP event 11 of the loaded file (native units,
    # not 0..FromMIDI_Max). MAIN_SHUFFLE_NATIVE_MAX is the file format's top value; it is not proven as a limit.
    # channels.getSwing() takes no arguments in this FL (proven live); it is read as a second observation and
    # reported as is: whether it is the same main swing is for the caller to compare.
    swing_getter = vars(channels).get("getSwing")
    get_swing, get_swing_error = None, None
    if callable(swing_getter):
        try:
            get_swing = swing_getter()
        except Exception as exc:
            get_swing_error = "%s: %s" % (type(exc).__name__, exc)
        if isinstance(get_swing, bool) or not isinstance(get_swing, (int, float)) or not math.isfinite(get_swing):
            if get_swing_error is None:
                get_swing_error = "non-numeric value of type %s" % type(get_swing).__name__
            get_swing = None
    else:
        get_swing_error = "channels.getSwing is unavailable"
    return {
        "schema_version": "1.1", "scope": "channel_rack_main_rec",
        "raw_value": second, "from_midi_max": maximum,
        "native_max_assumed": MAIN_SHUFFLE_NATIVE_MAX,
        "shuffle_normalized": float(second) / float(MAIN_SHUFFLE_NATIVE_MAX),
        "get_swing": get_swing, "get_swing_error": get_swing_error,
        "observation_basis": "two_equal_REC_GetValue_reads",
        "semantics_verified": False,
        "session_fingerprint": session,
        "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "project_modified": False,
    }


# ---------------------------------------------------------------------------
# Phase 2 of the maintained fork (docs/VENDORED.md): pattern clone/move, channel
# swing (write + read) and a plain project save. Every FL function used here is
# listed in the live API inventory (docs/evidence/raw/bridge-reads-20261115.json).
# The inventory has no signatures, so each handler that calls a function of
# uncertain signature says so, probes the accepted call form only through a
# TypeError (raised before FL runs anything) and verifies its own effect by
# reading state before and after.
# ---------------------------------------------------------------------------

SAVE_POLL_TICKS = 25


def _require_api(module, name, label):
    function = vars(module).get(name)
    if not callable(function):
        raise ValueError("%s is unavailable in this FL; nothing was changed" % label)
    return function


def _only_args(a, allowed, command):
    unknown = set(a) - set(allowed)
    if unknown:
        raise ValueError(
            "%s accepts only %s; nothing was changed"
            % (command, ", ".join(sorted(allowed)))
        )


def _pattern_keys_snapshot():
    """Ordered (name, color, length) of patterns 1..count; spans idle ticks."""
    count, _maximum = _pattern_bounds()
    rows = []
    for index in range(1, count + 1):
        rows.append((
            _safe(lambda index=index: patterns.getPatternName(index), "") or "",
            _fl_color_word(_safe(lambda index=index: patterns.getPatternColor(index), None)),
            _safe(lambda index=index: patterns.getPatternLength(index), None),
        ))
        if index % PATTERNS_PER_TICK == 0 and index < count:
            yield
    return rows


def _without_positional_names(rows):
    """The rows with FL's positional default name ("Pattern N" at position N) replaced by an empty name."""
    return [
        ("" if name == "Pattern %d" % (position + 1) else name, color, length)
        for position, (name, color, length) in enumerate(rows)
    ]


def _guard_pattern_name(index):
    """The name a guard compares with. A name FL does not give is refused: it must not pass as an empty name."""
    name = _safe(lambda: patterns.getPatternName(index), None)
    if not isinstance(name, str):
        raise ValueError("FL did not give the name of pattern %d; nothing was changed" % index)
    return name


def _expect_pattern_state(a, count, source_name, label):
    expected = _track_b_expected(a, {"pattern_count", "name"}, label)
    if expected is None:
        return
    if "pattern_count" in expected:
        wanted = expected["pattern_count"]
        if isinstance(wanted, bool) or not isinstance(wanted, int):
            raise ValueError("expected_before.pattern_count must be an integer")
        if wanted != count:
            _precondition_failure("pattern count", wanted, count)
    if "name" in expected:
        if not isinstance(expected["name"], str):
            raise ValueError("expected_before.name must be text")
        if expected["name"] != source_name:
            _precondition_failure("source pattern name", expected["name"], source_name)


class NativeOutcomeUnknown(RuntimeError):
    """Raised by a phase-2 write handler for ANY failure once a native mutating FL API has been entered.

    Whatever went wrong (a TypeError from a wrong signature included), FL may or may not have changed, so the
    handler never reports "refused"/"failed" and never retries another signature. Validation errors raised before
    the native call stay plain ValueErrors (nothing was changed)."""


def _unknown_after_native(label, exc):
    return NativeOutcomeUnknown(
        "outcome unknown: %s raised %s after the native FL call was entered (%s); FL may or may not have "
        "changed and the call was not retried" % (label, type(exc).__name__, _failure_text(exc))
    )


def cmd_pattern_clone(a):
    """Clone one pattern with ONE native call: patterns.clonePattern(source).

    Documented signature: clonePattern(index[, destIndex]). The handler passes only the explicit source index (no
    jumpToPattern, no no-argument fallback, no destination). FL itself may move the current-pattern selection to the
    clone (seen live); the result reports the pattern number before and after instead of assuming. Where
    the clone lands is not assumed: the ordered (name, color, length) list is read before and after and the
    insertion point is derived from the difference. verified = the count grew by exactly one AND every old pattern
    is still there in the same order. That proves only that an extra pattern exists, NOT that it is a copy of the
    source; the host lists "clone content" as never independently checked. Any exception once clonePattern was
    entered (or while reading back) is outcome unknown (NativeOutcomeUnknown).
    """
    _only_args(a, ("pattern", "session_fingerprint", "expected_before"), "pattern.clone")
    source = _pattern_index(a.get("pattern"))
    count, _maximum = _pattern_bounds()
    if source > count:
        raise ValueError(
            "pattern %d does not exist (the project has %d patterns); nothing was changed"
            % (source, count)
        )
    if count >= MAX_PATTERN_NUMBER:
        raise ValueError(
            "the project already has the maximum of %d patterns; nothing was changed"
            % MAX_PATTERN_NUMBER
        )
    clone = _require_api(patterns, "clonePattern", "patterns.clonePattern")
    _check_session_precondition(a)
    before_rows = yield from _pattern_keys_snapshot()
    _expect_pattern_state(a, count, before_rows[source - 1][0], "pattern clone")
    previous_current = _safe(lambda: patterns.patternNumber(), None)
    undone = _save_undo("Universal Bridge: clone pattern %d" % source)
    try:
        clone(source)
        yield
        after_rows = yield from _pattern_keys_snapshot()
    except Exception as exc:
        raise _unknown_after_native("patterns.clonePattern", exc)
    after_current = _safe(lambda: patterns.patternNumber(), None)
    after_count = len(after_rows)
    # Proven live (FL 26.1.7): the clone is inserted next to the source and FL names unnamed patterns by POSITION
    # ("Pattern N"), so every default name behind the insertion point shifts. Positional default names are therefore
    # compared as "no name"; real names, colors and lengths must still line up.
    plain_before = _without_positional_names(before_rows)
    plain_after = _without_positional_names(after_rows)
    candidates = [
        k + 1 for k in range(after_count)
        if plain_after[:k] + plain_after[k + 1:] == plain_before
    ] if after_count == count + 1 else []
    count_ok = after_count == count + 1
    others_ok = bool(candidates)
    new_index = candidates[0] if len(candidates) == 1 else None
    return {
        "command": "pattern.clone",
        "pattern": source,
        "call_form": "explicit_index",
        "requested": source,
        "before": {"pattern_count": count, "name": before_rows[source - 1][0]},
        "after": {"pattern_count": after_count},
        "before_count": count,
        "after_count": after_count,
        "new_pattern_index": new_index,
        "new_pattern_name": after_rows[new_index - 1][0] if new_index else None,
        "new_pattern_determinable": new_index is not None,
        "new_pattern_candidates": candidates,
        "previous_current_pattern": previous_current,
        "after_current_pattern": after_current,
        "selection_changed": (
            None if previous_current is None or after_current is None
            else previous_current != after_current
        ),
        "count_verified": count_ok,
        "others_preserved": others_ok,
        "content_verified": False,
        "verified": count_ok and others_ok,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def _picker_selection(count):
    """Pattern numbers selected in the Picker (1..count); spans idle ticks. None when FL cannot say."""
    reader = vars(patterns).get("isPatternSelected")
    if not callable(reader):
        return None
    selected = []
    for index in range(1, count + 1):
        value = reader(index)
        if isinstance(value, bool) or isinstance(value, int):
            if value:
                selected.append(index)
        else:
            return None
        if index % PATTERNS_PER_TICK == 0 and index < count:
            yield
    return selected


PATTERN_GROUP_ALL = -1


def _picker_selection_now(maximum):
    """The Picker selection over the WHOLE pattern domain 1..maximum, read in one go (no idle tick in between).

    Used directly before patterns.movePattern: a selection assembled across idle ticks could miss a pattern the
    user selected in a range that was already read. Returns None when FL cannot say."""
    reader = vars(patterns).get("isPatternSelected")
    if not callable(reader):
        return None
    selected = []
    for index in range(1, maximum + 1):
        value = reader(index)
        if not isinstance(value, (bool, int)):
            return None
        if value:
            selected.append(index)
    return selected


def _all_patterns_group():
    """True only when FL reports the pattern group "All patterns" (index -1) as active; None when it cannot say."""
    getter = vars(patterns).get("getActivePatternGroup")
    if not callable(getter):
        return None
    value = _safe(getter, None)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value == PATTERN_GROUP_ALL


def cmd_pattern_move(a):
    """Move ONE pattern by one step with patterns.movePattern(direction), after pinning the Picker selection.

    patterns.movePattern(direction) moves the patterns SELECTED in the Picker (official manual, API 39). The
    handler therefore makes the selection exactly {pattern} first (deselectAll, selectPattern(pattern, 1)), reads
    the whole domain 1..patternMax back with isPatternSelected in the same callback as the move, and only then
    calls movePattern once. It refuses unless the "All patterns" group is active. Which neighbour "1" and "-1" mean is not
    proven live (E5): 1 = next number, -1 = previous; the result still reports where the selection went.
    Side effect that is NOT restored: the Picker selection (reported as previous_selection).
    """
    _only_args(a, ("pattern", "direction", "session_fingerprint", "expected_before"), "pattern.move")
    source = _pattern_index(a.get("pattern"))
    direction = _strict_integer(a.get("direction"), "direction")
    if direction not in (1, -1):
        raise ValueError("direction must be 1 or -1; nothing was changed")
    count, maximum = _pattern_bounds()
    if source < 1 or source > count:
        raise ValueError("pattern %d is outside the existing patterns 1..%d; nothing was changed" % (source, count))
    if _all_patterns_group() is not True:
        raise ValueError(
            "pattern.move needs the pattern group \"All patterns\" to be active in the Picker (pattern numbers "
            "and movePattern follow the active group); nothing was changed"
        )
    # Experiment E5 (16.11.2026, FL 26.1.7): direction 1 moves the pattern to the next number (2 -> 3), -1 to the
    # previous one; the Picker selection and the current pattern follow it.
    target = source + direction
    if target < 1 or target > count:
        raise ValueError(
            "pattern %d cannot move by %d: the existing patterns are 1..%d; nothing was changed"
            % (source, direction, count)
        )
    mover = _require_api(patterns, "movePattern", "patterns.movePattern")
    selector = _require_api(patterns, "selectPattern", "patterns.selectPattern")
    deselect = _require_api(patterns, "deselectAll", "patterns.deselectAll")
    _require_api(patterns, "isPatternSelected", "patterns.isPatternSelected")
    _check_session_precondition(a)
    before_rows = yield from _pattern_keys_snapshot()
    _expect_pattern_state(a, count, before_rows[source - 1][0], "pattern move")
    previous_selection = yield from _picker_selection(maximum)
    if previous_selection is None:
        raise ValueError("the Picker selection cannot be read; nothing was changed")
    previous_current = _safe(lambda: patterns.patternNumber(), None)
    try:
        deselect()
        selector(source, 1)
        yield
    except Exception as exc:
        raise _unknown_after_native("patterns.selectPattern", exc)
    undone = _save_undo("Universal Bridge: move pattern %d" % source)
    # The last checks and the move run in ONE callback, with no idle tick between them: the whole pattern domain
    # 1..maximum is read again, so a selection the user added meanwhile cannot ride along unnoticed. What cannot be
    # excluded: a change FL applies between this read and the call inside the same callback (none is known).
    try:
        pinned = _picker_selection_now(maximum)
        still_all = _all_patterns_group()
        count_now = _safe(lambda: patterns.patternCount(), None)
    except Exception as exc:
        raise _unknown_after_native("patterns.isPatternSelected", exc)
    if pinned != [source] or still_all is not True or count_now != count:
        raise NativeOutcomeUnknown(
            "outcome unknown for the Picker selection only: it could not be pinned to pattern %d just before the "
            "move (selected %r, all-patterns group %r, pattern count %r, expected %d); patterns.movePattern was NOT "
            "called, no pattern was moved" % (source, pinned, still_all, count_now, count)
        )
    try:
        mover(direction)
        yield
        after_rows = yield from _pattern_keys_snapshot()
        after_selection = yield from _picker_selection(maximum)
    except Exception as exc:
        raise _unknown_after_native("patterns.movePattern", exc)
    plain_before = _without_positional_names(before_rows)
    plain_after = _without_positional_names(after_rows)
    moved_to = after_selection[0] if after_selection is not None and len(after_selection) == 1 else None
    expected = None
    if moved_to == target and len(after_rows) == count:
        expected = list(plain_before)
        expected.insert(moved_to - 1, expected.pop(source - 1))
    order_matches = expected is not None and plain_after == expected
    distinguishable = (
        moved_to is not None and 1 <= moved_to <= count and plain_before[source - 1] != plain_before[moved_to - 1]
    )
    return {
        "command": "pattern.move",
        "pattern": source,
        "direction": direction,
        "requested": {"pattern": source, "direction": direction},
        "before": {"pattern_count": count, "name": before_rows[source - 1][0]},
        "after": {"pattern_count": len(after_rows)},
        "moved_to": moved_to,
        "previous_selection": previous_selection,
        "after_selection": after_selection,
        "previous_current_pattern": previous_current,
        "after_current_pattern": _safe(lambda: patterns.patternNumber(), None),
        "order_unchanged": plain_after == plain_before,
        "order_matches_one_step": order_matches,
        "rows_distinguishable": distinguishable,
        "picker_selection_changed": True,
        # True: the row order shows the swap. None: the selection moved to the target but the two patterns have
        # the same name, color and length, so the order cannot show it. False: anything else.
        "verified": (True if order_matches and distinguishable else None if order_matches else False),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_channel_swing_get(a):
    """Read one channel's swing mix through a REC event with the read flag only.

    channels.getSwing() takes no arguments in FL 26.1.7 (proven live 15.11.2026), so the per-channel value is read
    as general.processRECEvent(channels.getRecEventId(channel, True) + midi.REC_Chan_SwingMix, 0, REC_GetValue).
    getRecEventId takes the GLOBAL channel index (proven live with REC_Chan_PianoRoll). No write or update flag is
    passed; the unit is FL's native one and is reported raw (semantics_verified False until checked against a file).
    """
    unknown = set(a) - {"channel", "index_scope"}
    if unknown:
        raise ValueError("channel.swing_get accepts only channel and index_scope")
    index = _channel_write_target(a)
    offset = vars(midi).get("REC_Chan_SwingMix")
    flag = vars(midi).get("REC_GetValue")
    invalid = vars(midi).get("REC_InvalidID")
    for item in (offset, flag):
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("midi.REC_Chan_SwingMix/REC_GetValue are unavailable; nothing was changed")
    # REC_GetValue is 2 in the live inventory; any other value could make processRECEvent write.
    if flag != 2:
        raise ValueError("midi.REC_GetValue differs from the documented live value (2); nothing was changed")
    reader = vars(general).get("processRECEvent")
    if not callable(reader):
        raise ValueError("general.processRECEvent is unavailable; nothing was changed")
    event = _swing_mix_event(index)  # the same resolver as the write: valid base, offset pinned to 12
    session = SESSION_FINGERPRINT
    first, second = reader(event, 0, flag), reader(event, 0, flag)
    for value in (first, second):
        if isinstance(value, bool) or not isinstance(value, int) or value == invalid:
            raise ValueError("FL returned an invalid REC swing mix value")
    if first != second or SESSION_FINGERPRINT != session or _swing_mix_event(index) != event:
        raise ValueError("channel swing/session changed during observation; discard the read")
    return {
        "schema_version": "1.0", "scope": "channel_swing_mix_rec",
        "channel": index, "index_scope": "global",
        "raw_value": second, "rec_offset": offset,
        "observation_basis": "two_equal_REC_GetValue_reads",
        "semantics_verified": False,
        "session_fingerprint": session,
        "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "project_modified": False,
    }


def _rec_api():
    """(reader, read_flag, write_flags, invalid_id); refuses unless the flag constants have the proven live values."""
    reader = vars(general).get("processRECEvent")
    get_flag = vars(midi).get("REC_GetValue")
    update_value = vars(midi).get("REC_UpdateValue")
    update_control = vars(midi).get("REC_UpdateControl")
    if not callable(reader):
        raise ValueError("general.processRECEvent is unavailable; nothing was changed")
    # Live inventory (FL 26.1.7, its Shared/Python/Lib/midi.py): REC_UpdateValue 1, REC_GetValue 2,
    # REC_UpdateControl 16. The public manual numbers the flags differently (16 = UpdatePlugLabel, 32 =
    # UpdateControl), so the literal 17 must never be carried to another version: any difference refuses here.
    # The flags say nothing about the dirty flag, undo or automation recording.
    if (get_flag, update_value, update_control) != (2, 1, 16) or any(
        isinstance(item, bool) for item in (get_flag, update_value, update_control)
    ):
        raise ValueError("midi.REC_* flags differ from the proven live values (2, 1, 16); nothing was changed")
    return reader, get_flag, update_value | update_control, vars(midi).get("REC_InvalidID")


def _rec_read_twice(reader, event, get_flag, invalid, label):
    first, second = reader(event, 0, get_flag), reader(event, 0, get_flag)
    for value in (first, second):
        if isinstance(value, bool) or not isinstance(value, int) or value == invalid:
            raise ValueError("FL returned an invalid REC value for %s" % label)
    if first != second:
        raise ValueError("%s changed during observation; discard the read" % label)
    return second


REC_CHAN_SWING_MIX_OFFSET = 12
SWINGLESS_CHANNEL_TYPES = (4, 5)  # midi.CT_AudioClip, midi.CT_AutoClip
CHANNEL_KNOB_READ_SPECS = (
    ("fcut", "REC_Chan_FCut", 2),
    ("fres", "REC_Chan_FRes", 3),
    ("ftype", "REC_Chan_FType", 5),
    ("ofs_pan", "REC_Chan_OfsPan", 16),
    ("ofs_vol", "REC_Chan_OfsVol", 17),
    ("ofs_pitch", "REC_Chan_OfsPitch", 18),
    ("ofs_fcut", "REC_Chan_OfsFCut", 19),
    ("ofs_fres", "REC_Chan_OfsFRes", 20),
    ("vol", "REC_Chan_Vol", 0),
    ("pan", "REC_Chan_Pan", 1),
    ("pitch", "REC_Chan_Pitch", 4),
)
CHANNEL_KNOB_WRITE_SPECS = {
    "fcut": ("REC_Chan_FCut", 2),
    "fres": ("REC_Chan_FRes", 3),
}
# Live 28.12.2026: 256 is the fully open filter. FL itself does not clamp (it took and kept 1000), so the limit is ours.
CHANNEL_KNOB_MIN_RAW = 0
CHANNEL_KNOB_MAX_RAW = 256


def _channel_rec_base(index):
    base_reader = vars(channels).get("getRecEventId")
    invalid = vars(midi).get("REC_InvalidID")
    if not callable(base_reader):
        raise ValueError("channels.getRecEventId is unavailable; nothing was changed")
    if isinstance(invalid, bool) or not isinstance(invalid, int):
        raise ValueError("midi.REC_InvalidID is unavailable; nothing was changed")
    base = base_reader(index, True)
    if isinstance(base, bool) or not isinstance(base, int) or base < 0 or base == invalid:
        raise ValueError("FL returned no valid REC event base for channel %d; nothing was changed" % index)
    return base, invalid


def _channel_knob_event(index, knob):
    spec = CHANNEL_KNOB_WRITE_SPECS.get(knob)
    if spec is None:
        raise ValueError("knob must be 'fcut' or 'fres'")
    const_name, expected_offset = spec
    offset = vars(midi).get(const_name)
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ValueError("midi.%s is unavailable; nothing was changed" % const_name)
    if offset != expected_offset:
        raise ValueError(
            "midi.%s differs from the documented value (%d); nothing was changed"
            % (const_name, expected_offset)
        )
    base, invalid = _channel_rec_base(index)
    if base + offset == invalid:
        raise ValueError("FL returned an invalid REC event id for channel %d knob %s" % (index, knob))
    return base + offset, offset


def _channel_knob_all(reader, get_flag, invalid, knob):
    """Raw value of one knob across every channel (global order); spans idle ticks."""
    values = []
    count = int(channels.channelCount(True))
    for index in range(count):
        values.append(_safe(
            lambda index=index: _rec_read_twice(
                reader, _channel_knob_event(index, knob)[0], get_flag, invalid, "knob %s" % knob
            ),
            None,
        ))
        if (index + 1) % (CHANNELS_PER_TICK * 8) == 0 and index + 1 < count:
            yield
    return values


def cmd_channel_knobs(a):
    """Read raw REC values of channel knobs for one GLOBAL channel index (REC_GetValue only).

    Verifies midi.REC_GetValue == 2, all documented REC_Chan_* offsets, and two equal reads per knob.
    """
    unknown = set(a) - {"channel", "index_scope"}
    if unknown:
        raise ValueError("channel.knobs accepts only channel and index_scope")
    index = _channel_write_target(a)
    flag = vars(midi).get("REC_GetValue")
    if isinstance(flag, bool) or not isinstance(flag, int) or flag != 2:
        raise ValueError("midi.REC_GetValue differs from the documented live value (2); nothing was changed")
    reader = vars(general).get("processRECEvent")
    if not callable(reader):
        raise ValueError("general.processRECEvent is unavailable; nothing was changed")
    resolved = []
    for name, const_name, expected_offset in CHANNEL_KNOB_READ_SPECS:
        offset = vars(midi).get(const_name)
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise ValueError("midi.%s is unavailable; nothing was changed" % const_name)
        if offset != expected_offset:
            raise ValueError(
                "midi.%s differs from the documented value (%d); nothing was changed"
                % (const_name, expected_offset)
            )
        resolved.append((name, const_name, offset))
    base, invalid = _channel_rec_base(index)
    session = SESSION_FINGERPRINT
    knobs = {}
    rec_offsets = {}
    for name, _const_name, offset in resolved:
        event = base + offset
        if event == invalid:
            raise ValueError("FL returned an invalid REC event id for channel %d knob %s" % (index, name))
        first, second = reader(event, 0, flag), reader(event, 0, flag)
        for value in (first, second):
            if isinstance(value, bool) or not isinstance(value, int) or value == invalid:
                raise ValueError("FL returned an invalid REC value for channel %d knob %s" % (index, name))
        if first != second:
            raise ValueError("channel knob %s changed during observation; discard the read" % name)
        knobs[name] = second
        rec_offsets[name] = offset
    check_base, _ = _channel_rec_base(index)
    if SESSION_FINGERPRINT != session or check_base != base:
        raise ValueError("channel/session changed during observation; discard the read")
    return {
        "schema_version": "1.0",
        "scope": "channel_knobs",
        "channel": index,
        "index_scope": "global",
        "rec_event_id": base,
        "knobs": knobs,
        "knob_rows": [{"knob": name, "raw_value": knobs[name]} for name in rec_offsets],
        "rec_offsets": rec_offsets,
        "observation_basis": "two_equal_REC_GetValue_reads",
        "semantics_verified": False,
        "session_fingerprint": session,
        "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "project_modified": False,
    }


def cmd_channel_set_knob(a):
    """Set FCut or FRes of ONE channel through general.processRECEvent (sent once).

    Raw 0..256; FL does not clamp, so values outside are refused here. Compares all other channels before and after.
    """
    _only_args(a, ("channel", "index_scope", "knob", "raw_value", "session_fingerprint", "expected_before"),
               "channel.set_knob")
    index = _channel_write_target(a)
    knob = a.get("knob")
    if not isinstance(knob, str) or knob not in CHANNEL_KNOB_WRITE_SPECS:
        raise ValueError("knob must be 'fcut' or 'fres'")
    raw = a.get("raw_value")
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError("raw_value must be an integer")
    if not CHANNEL_KNOB_MIN_RAW <= raw <= CHANNEL_KNOB_MAX_RAW:
        raise ValueError(
            "raw_value must be within %d..%d"
            % (CHANNEL_KNOB_MIN_RAW, CHANNEL_KNOB_MAX_RAW)
        )
    reader, get_flag, write_flags, invalid = _rec_api()
    _check_session_precondition(a)
    event, offset = _channel_knob_event(index, knob)
    before_raw = _rec_read_twice(reader, event, get_flag, invalid, "channel knob %s" % knob)
    before_summary = _channel_summary(index)
    before_fp = before_summary.get("channel_fingerprint")
    expected = _track_b_expected(a, {"raw_value", "channel_fingerprint"}, "channel knob")
    _expect_track_b_value(expected, "raw_value", before_raw, "channel knob %s (raw)" % knob)
    if expected is not None and "channel_fingerprint" in expected:
        if expected["channel_fingerprint"] != before_fp:
            raise ValueError(
                "expected_before precondition failed for channel_fingerprint; nothing was changed"
            )
    others_before = yield from _channel_knob_all(reader, get_flag, invalid, knob)
    unreadable = [number for number, value in enumerate(others_before) if value is None]
    unexplained = [
        number for number in unreadable
        if _safe(lambda number=number: channels.getChannelType(number, True), None) not in SWINGLESS_CHANNEL_TYPES
    ]
    if index in unreadable or unexplained:
        raise ValueError(
            "knob %s of channel(s) %s cannot be read and they are not audio or automation clips, so the "
            "write could not be shown to leave them untouched; nothing was changed"
            % (knob, ", ".join(str(number) for number in (unexplained or [index])))
        )
    undone = _save_undo("Universal Bridge: channel %d knob %s" % (index, knob))
    if _channel_knob_event(index, knob)[0] != event or _rec_read_twice(
        reader, event, get_flag, invalid, "channel knob %s" % knob
    ) != before_raw or _channel_summary(index).get("channel_fingerprint") != before_fp:
        raise ValueError("the channel, its REC event or knob value changed during the scan; nothing was changed")
    try:
        reader(event, raw, write_flags)
        yield
        after_raw = _rec_read_twice(reader, event, get_flag, invalid, "channel knob %s" % knob)
        others_after = yield from _channel_knob_all(reader, get_flag, invalid, knob)
        after_summary = _channel_summary(index)
    except Exception as exc:
        raise _unknown_after_native("general.processRECEvent(channel knob %s)" % knob, exc)
    after_fp = after_summary.get("channel_fingerprint")
    others_ok = len(others_before) == len(others_after) and all(
        number == index
        or (number in unreadable and others_after[number] is None)
        or (others_after[number] is not None and others_before[number] == others_after[number])
        for number in range(len(others_before))
    )
    return {
        "command": "channel.set_knob",
        "channel": index,
        "index_scope": "global",
        "knob": knob,
        "rec_offset": offset,
        "requested_raw": raw,
        "raw_bounds": [CHANNEL_KNOB_MIN_RAW, CHANNEL_KNOB_MAX_RAW],
        "before": {"raw_value": before_raw, "channel_fingerprint": before_fp},
        "after": {"raw_value": after_raw, "channel_fingerprint": after_fp},
        "other_channels_unchanged": others_ok,
        "channels_without_knob": unreadable,
        "verified": bool(after_raw == raw and others_ok and after_fp == before_fp),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def _swing_mix_event(index):
    """REC event id of one channel's swing mix; one resolver for the read and the write.

    midi.REC_Chan_SwingMix must have the proven live value 12 (FL 26.1.7) and channels.getRecEventId (GLOBAL
    index) must return a valid base: not negative and not midi.REC_InvalidID (a positive MaxInt)."""
    offset = vars(midi).get("REC_Chan_SwingMix")
    invalid = vars(midi).get("REC_InvalidID")
    base_reader = vars(channels).get("getRecEventId")
    if isinstance(offset, bool) or not isinstance(offset, int) or not callable(base_reader):
        raise ValueError("midi.REC_Chan_SwingMix/channels.getRecEventId are unavailable; nothing was changed")
    if offset != REC_CHAN_SWING_MIX_OFFSET:
        raise ValueError("midi.REC_Chan_SwingMix differs from the proven live value (12); nothing was changed")
    if isinstance(invalid, bool) or not isinstance(invalid, int):
        raise ValueError("midi.REC_InvalidID is unavailable; nothing was changed")
    # Live 19.11.2026: WITHOUT the second argument getRecEventId counts inside the displayed channel group
    # ("Index out of range" for global indices beyond it, and another channel wherever the two numberings
    # differ). The explicit useGlobalIndex=True form is the only one used.
    base = base_reader(index, True)
    if isinstance(base, bool) or not isinstance(base, int) or base < 0 or base == invalid or base + offset == invalid:
        raise ValueError("FL returned no valid REC event base for channel %d; nothing was changed" % index)
    return base + offset


def _swing_mix_all(reader, get_flag, invalid):
    """Raw swing mix of every channel (global order); spans idle ticks. None where FL gives no value."""
    values = []
    count = int(channels.channelCount(True))
    for index in range(count):
        values.append(_safe(
            lambda index=index: _rec_read_twice(reader, _swing_mix_event(index), get_flag, invalid, "swing"), None
        ))
        if (index + 1) % (CHANNELS_PER_TICK * 8) == 0 and index + 1 < count:
            yield
    return values


def _swing_raw(a):
    wanted = _finite_number(a.get("swing"), "swing", 0.0, 1.0)
    return wanted, int(round(wanted * MAIN_SHUFFLE_NATIVE_MAX))


def cmd_channel_swing(a):
    """Set ONE channel's swing mix through its REC event (channels.setSwing has no per-channel form in FL 26.1.7).

    general.processRECEvent(channels.getRecEventId(channel, True) + midi.REC_Chan_SwingMix, raw, REC_UpdateValue |
    REC_UpdateControl) with raw = round(swing * 128) (native unit, the same scale as the main swing: experiment E1).
    Read back through the same event with REC_GetValue only; every other channel's swing mix is read before and
    after and must not move.
    """
    _only_args(a, ("channel", "index_scope", "swing", "session_fingerprint", "expected_before"), "channel.swing")
    index = _channel_write_target(a)
    wanted, raw = _swing_raw(a)
    reader, get_flag, write_flags, invalid = _rec_api()
    _check_session_precondition(a)
    event = _swing_mix_event(index)
    before_raw = _rec_read_twice(reader, event, get_flag, invalid, "channel swing")
    expected = _track_b_expected(a, {"swing_raw"}, "channel swing")
    _expect_track_b_value(expected, "swing_raw", before_raw, "channel swing (raw)")
    before_summary = _channel_summary(index)
    others_before = yield from _swing_mix_all(reader, get_flag, invalid)
    # Live 19.11.2026: some channels have no readable swing mix at all. That is accepted only for the channel
    # types that have no swing (audio clips and automation clips); an unreadable channel of any other type cannot
    # be shown to stay untouched, so the write is refused.
    unreadable = [number for number, value in enumerate(others_before) if value is None]
    unexplained = [
        number for number in unreadable
        if _safe(lambda number=number: channels.getChannelType(number, True), None) not in SWINGLESS_CHANNEL_TYPES
    ]
    if index in unreadable or unexplained:
        raise ValueError(
            "the swing mix of channel(s) %s cannot be read and they are not audio or automation clips, so the "
            "write could not be shown to leave them untouched; nothing was changed"
            % ", ".join(str(number) for number in (unexplained or [index]))
        )
    undone = _save_undo("Universal Bridge: channel %d swing" % index)
    # After the multi-tick scan: the target event and its value are resolved again in the same callback as the write.
    if _swing_mix_event(index) != event or _rec_read_twice(reader, event, get_flag, invalid, "channel swing") != before_raw:
        raise ValueError("the channel's REC event or swing changed during the scan; nothing was changed")
    try:
        reader(event, raw, write_flags)
        yield
        after_raw = _rec_read_twice(reader, event, get_flag, invalid, "channel swing")
        others_after = yield from _swing_mix_all(reader, get_flag, invalid)
        after_summary = _channel_summary(index)
    except Exception as exc:
        raise _unknown_after_native("general.processRECEvent(channel swing)", exc)
    # A failed read after the write proves nothing: None counts as "unchanged" only for the clip channels that
    # had no readable swing before either.
    others_ok = len(others_before) == len(others_after) and all(
        number == index
        or (number in unreadable and others_after[number] is None)
        or (others_after[number] is not None and others_before[number] == others_after[number])
        for number in range(len(others_before))
    )
    return {
        "command": "channel.swing",
        "channel": index,
        "index_scope": "global",
        "requested": wanted,
        "requested_raw": raw,
        "before": {"swing_raw": before_raw},
        "after": {"swing_raw": after_raw},
        "other_channels_unchanged": others_ok,
        "channels_without_swing": unreadable,
        "verified": bool(
            after_raw == raw and others_ok
            and after_summary.get("channel_fingerprint") == before_summary.get("channel_fingerprint")
        ),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_general_main_shuffle_set(a):
    """Set the Channel Rack's main swing through REC_MainShuffle (native unit 0..128, experiment E1).

    general.processRECEvent(midi.REC_MainShuffle, raw, REC_UpdateValue | REC_UpdateControl); read back through
    the same event with REC_GetValue only, and through channels.getSwing() where FL has it (normalised, E2).
    """
    _only_args(a, ("swing", "session_fingerprint", "expected_before"), "general.main_shuffle_set")
    wanted, raw = _swing_raw(a)
    reader, get_flag, write_flags, invalid = _rec_api()
    event = vars(midi).get("REC_MainShuffle")
    if event != 1073741825 or isinstance(event, bool):
        raise ValueError("midi.REC_MainShuffle differs from the proven live value (1073741825); nothing was changed")
    _check_session_precondition(a)
    before_raw = _rec_read_twice(reader, event, get_flag, invalid, "main swing")
    expected = _track_b_expected(a, {"swing_raw"}, "main swing")
    _expect_track_b_value(expected, "swing_raw", before_raw, "main swing (raw)")
    undone = _save_undo("Universal Bridge: main swing")
    try:
        reader(event, raw, write_flags)
        yield
        after_raw = _rec_read_twice(reader, event, get_flag, invalid, "main swing")
        getter = vars(channels).get("getSwing")
        get_swing = getter() if callable(getter) else None
    except Exception as exc:
        raise _unknown_after_native("general.processRECEvent(main swing)", exc)
    getter_agrees = None
    if isinstance(get_swing, (int, float)) and not isinstance(get_swing, bool):
        getter_agrees = abs(float(get_swing) - raw / float(MAIN_SHUFFLE_NATIVE_MAX)) < 0.5 / MAIN_SHUFFLE_NATIVE_MAX
    return {
        "command": "general.main_shuffle_set",
        "requested": wanted,
        "requested_raw": raw,
        "before": {"swing_raw": before_raw},
        "after": {"swing_raw": after_raw, "get_swing": get_swing},
        "getter_agrees": getter_agrees,
        "verified": bool(after_raw == raw and getter_agrees is not False),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_project_save(a):
    """Plain save (FL global command FPT_Save). OVERWRITES the project file. Disabled on the host side until
    the file path can be bound to the concrete FL session (see fl_studio/project_save.py).

    LIMIT: the script cannot tell an untitled, never-saved project from a
    saved one (general.getProjectTitle is the Project Info title, empty on
    saved projects too; ui.getProgTitle is the fixed program name; FL exposes
    no project path). For an untitled project FPT_Save would open a Save As
    dialog. The host must therefore pin the file (project_flp, content
    signature) before sending; here only these refusals exist: confirm_overwrite
    must be true, the transport must be idle, FL must be safely editable, and
    the project must have unsaved changes (flag 1) so that the flag going to 0
    is evidence. verified = the unsaved-changes flag read 0 after the save
    (polled for up to SAVE_POLL_TICKS idle ticks). Any exception once the native save was entered is outcome
    unknown (NativeOutcomeUnknown).
    """
    _only_args(a, ("confirm_overwrite", "session_fingerprint"), "project.save")
    if a.get("confirm_overwrite") is not True:
        raise ValueError(
            "project.save overwrites the project file and requires "
            "confirm_overwrite=true; nothing was saved"
        )
    _check_session_precondition(a)
    if not general.safeToEdit():
        raise ValueError("FL is not safely editable; save was not dispatched")
    if transport.isPlaying() or transport.isRecording():
        raise ValueError("Stop playback/recording before saving; nothing was saved")
    fpt_save = vars(midi).get("FPT_Save")
    if isinstance(fpt_save, bool) or not isinstance(fpt_save, int):
        raise ValueError("This FL API does not expose midi.FPT_Save; nothing was saved")
    before_flag = _safe(lambda: general.getChangedFlag(), None)
    if before_flag is None:
        raise ValueError("FL did not report the unsaved-changes flag; nothing was saved")
    if not before_flag:
        raise ValueError(
            "the project has no unsaved changes, so a save could not be verified "
            "and is pointless; nothing was saved"
        )
    after_flag = before_flag
    polled = 0
    try:
        result = transport.globalTransport(fpt_save, 1, midi.PME_System, midi.GT_Global)
        for polled in range(1, SAVE_POLL_TICKS + 1):
            yield
            after_flag = _safe(lambda: general.getChangedFlag(), None)
            if after_flag is not None and not after_flag:
                break
    except Exception as exc:
        raise _unknown_after_native("transport.globalTransport(FPT_Save)", exc)
    saved = after_flag is not None and not after_flag
    return {
        "command": "project.save",
        "dispatched": True,
        "transport_result": result,
        "before_unsaved_changes": before_flag,
        "after_unsaved_changes": after_flag,
        "polled_ticks": polled,
        "project_saved": saved,
        "verified": saved,
        "overwrites_project_file": True,
        "untitled_project_detectable": False,
        "verification_required": "host_file_stat_and_signature",
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_playlist_get(a):
    """One track of playlist.list, by 1-based index (read-only). An index outside the playlist gives an empty list."""
    if set(a) != {"index"}:
        raise ValueError("playlist.get accepts exactly: index")
    index = _strict_integer(a["index"], "Playlist track index")
    count = _playlist_track_count()
    return {
        "command": "playlist.get",
        "track_count": count,
        "partial": True,
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
        "tracks": [_playlist_track_summary(index)] if 1 <= index <= count else [],
    }


def cmd_channels_get(a):
    """One channel of channels.list, by global index (read-only). An index outside the rack gives an empty list."""
    if set(a) != {"index"}:
        raise ValueError("channels.get accepts exactly: index")
    index = _strict_integer(a["index"], "channel index")
    n = channels.channelCount(True)
    return {
        "command": "channels.get",
        "channel_count": n,
        "partial": True,
        "unsaved_changes": _safe(lambda: general.getChangedFlag(), None),
        "channels": [_channel_summary(index)] if 0 <= index < n else [],
    }


def cmd_mixer_inputs(a):
    """Read-only summary of FL 26.2+ mixer slot count and audio input ports."""
    if a:
        raise ValueError("mixer.inputs accepts no arguments")
    slot_count, slot_sig = _mixer_slot_count_info()
    get_count = getattr(mixer, "getInputCount", None)
    get_name = getattr(mixer, "getInputName", None)
    get_track_input = getattr(mixer, "getTrackInput", None)
    input_count = _safe(lambda: get_count(), None) if callable(get_count) else None
    inputs = []
    if isinstance(input_count, int) and not isinstance(input_count, bool) and input_count >= 0 and callable(get_name):
        for idx in range(min(input_count, 256)):
            inputs.append({
                "index": idx,
                "name": _safe(lambda idx=idx: get_name(idx), "") or "",
            })
            if (idx + 1) % 32 == 0 and idx + 1 < min(input_count, 256):
                yield
    return {
        "command": "mixer.inputs",
        "slot_count": slot_count,
        "slot_count_signature": slot_sig,
        "input_count": input_count,
        "inputs": inputs,
        "track_input_available": callable(get_track_input),
        "session_fingerprint": SESSION_FINGERPRINT,
    }


def cmd_pattern_clear(a):
    """Clear all notes/events of one pattern with ONE native call: patterns.clearPattern(pattern).

    Destructive operation: requires explicit expected_before {name, length}.
    Never called automatically inside notes.record.
    """
    _only_args(a, ("pattern", "session_fingerprint", "expected_before"), "pattern.clear")
    index = _pattern_index(a.get("pattern"))
    # The count is not the highest number (numbers may have gaps): ask FL itself.
    if bool(_safe(lambda: patterns.isPatternDefault(index), True)):
        raise ValueError("pattern %d is empty; nothing was changed" % index)
    expected = a.get("expected_before")
    if not isinstance(expected, dict) or set(expected) != {"name", "length"}:
        raise ValueError("pattern.clear requires expected_before with exact keys name and length")
    if not isinstance(expected["name"], str):
        raise ValueError("expected_before.name must be text")
    if isinstance(expected["length"], bool) or not isinstance(expected["length"], int):
        raise ValueError("expected_before.length must be an integer")
    clear_fn = _require_api(patterns, "clearPattern", "patterns.clearPattern")
    _check_session_precondition(a)
    before_name = _guard_pattern_name(index)
    before_length = _safe(lambda: patterns.getPatternLength(index), None)
    before_default = _safe(lambda: patterns.isPatternDefault(index), None)
    if expected["name"] != before_name:
        _precondition_failure("pattern name", expected["name"], before_name)
    if expected["length"] != before_length:
        _precondition_failure("pattern length", expected["length"], before_length)
    undone = _save_undo("Universal Bridge: clear pattern %d" % index)
    try:
        clear_fn(index)
        yield
        after_name = _safe(lambda: patterns.getPatternName(index), "") or ""
        after_length = _safe(lambda: patterns.getPatternLength(index), None)
        after_default = _safe(lambda: patterns.isPatternDefault(index), None)
    except Exception as exc:
        raise _unknown_after_native("patterns.clearPattern", exc)
    return {
        "command": "pattern.clear",
        "pattern": index,
        "before": {"name": before_name, "length": before_length, "default": before_default},
        "after": {"name": after_name, "length": after_length, "default": after_default},
        "content_verified": False,
        # A cleared pattern that keeps its name or color may still count as used.
        "verified": True if after_default else None,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_ui_set_step_edit_mode(a):
    """Toggle FL Studio Step Edit Mode (hypothesis handler; live proof pending)."""
    _only_args(a, ("enabled", "session_fingerprint", "expected_before"), "ui.set_step_edit_mode")
    wanted = _lean_bool(a, "enabled")
    expected = a.get("expected_before")
    if not isinstance(expected, dict) or set(expected) != {"enabled"} or type(expected["enabled"]) is not bool:
        raise ValueError("ui.set_step_edit_mode requires expected_before {enabled: bool}")
    get_fn = _require_api(ui, "getStepEditMode", "ui.getStepEditMode")
    set_fn = _require_api(ui, "setStepEditMode", "ui.setStepEditMode")
    _check_session_precondition(a)
    before = bool(_safe(lambda: get_fn(), False))
    if before is not expected["enabled"]:
        _precondition_failure("step edit mode", expected["enabled"], before)
    undone = _save_undo("Universal Bridge: step edit mode %s" % ("on" if wanted else "off"))
    try:
        set_fn(1 if wanted else 0)
        yield
        after = bool(_safe(lambda: get_fn(), None))
    except Exception as exc:
        raise _unknown_after_native("ui.setStepEditMode", exc)
    return {
        "command": "ui.set_step_edit_mode",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": after is wanted,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


# ---------------------------------------------------------------------------
# Part 29 additions (evidence: documented until proven live on FL 26.2.3).
# Note: mixer.armTrack is already implemented as mixer.set_arm above.
# ---------------------------------------------------------------------------

CHANNEL_REC_PARAM_SPECS = (
    ("porta_time", "REC_Chan_PortaTime", 6),
    ("gate_time", "REC_Chan_GateTime", 9),
    ("crossfade", "REC_Chan_Crossfade", 10),
    ("time_ofs", "REC_Chan_TimeOfs", 11),
    ("smp_ofs", "REC_Chan_SmpOfs", 13),
    ("stretch_time", "REC_Chan_StretchTime", 14),
)
CHANNEL_REC_PARAM_WRITE_SPECS = {
    name: (const_name, offset) for name, const_name, offset in CHANNEL_REC_PARAM_SPECS
}
CHANNEL_REC_PARAM_MIN_RAW = 0
CHANNEL_REC_PARAM_MAX_RAW = 65535

UI_WINDOW_SPECS = {
    "mixer": ("widMixer", 0),
    "channel_rack": ("widChannelRack", 1),
    "playlist": ("widPlaylist", 2),
    "piano_roll": ("widPianoRoll", 3),
}
UI_WINDOW_ACTIONS = ("show", "focus", "show_and_focus")
UI_ZOOM_AXES = ("horizontal", "vertical")
UI_ZOOM_MAX_DELTA = 32


def cmd_mixer_recording_file(a):
    """Read-only mixer track recording filename plus armed and input state."""
    _only_args(a, ("track",), "mixer.recording_file")
    track = _mixer_track_index(a.get("track"))
    fn = _require_api(mixer, "getTrackRecordingFileName", "mixer.getTrackRecordingFileName")
    raw_name = _safe(lambda: fn(track), None)
    recording_file = raw_name if isinstance(raw_name, str) else None
    get_in = getattr(mixer, "getTrackInput", None)
    return {
        "command": "mixer.recording_file",
        "track": track,
        "recording_file": recording_file,
        "armed": _safe(lambda: bool(mixer.isTrackArmed(track)), None),
        "input_index": _safe(lambda: get_in(track), None) if callable(get_in) else None,
        "session_fingerprint": SESSION_FINGERPRINT,
    }


def _channel_rec_param_event(index, param):
    spec = CHANNEL_REC_PARAM_WRITE_SPECS.get(param)
    if spec is None:
        raise ValueError(
            "param must be one of: %s" % ", ".join(sorted(CHANNEL_REC_PARAM_WRITE_SPECS))
        )
    const_name, expected_offset = spec
    offset = vars(midi).get(const_name)
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ValueError("midi.%s is unavailable; nothing was changed" % const_name)
    if offset != expected_offset:
        raise ValueError(
            "midi.%s differs from the documented value (%d); nothing was changed"
            % (const_name, expected_offset)
        )
    base, invalid = _channel_rec_base(index)
    if base + offset == invalid:
        raise ValueError(
            "FL returned an invalid REC event id for channel %d param %s" % (index, param)
        )
    return base + offset, offset


def _channel_rec_param_all(reader, get_flag, invalid, param):
    """Raw value of one REC channel parameter across every channel (global order)."""
    values = []
    count = int(channels.channelCount(True))
    for index in range(count):
        values.append(_safe(
            lambda index=index: _rec_read_twice(
                reader, _channel_rec_param_event(index, param)[0], get_flag, invalid,
                "param %s" % param,
            ),
            None,
        ))
        if (index + 1) % (CHANNELS_PER_TICK * 8) == 0 and index + 1 < count:
            yield
    return values


def cmd_channel_rec_params(a):
    """Read raw REC values of Part 29 channel params (REC_GetValue only, two equal reads)."""
    _only_args(a, ("channel", "index_scope"), "channel.rec_params")
    index = _channel_write_target(a)
    flag = vars(midi).get("REC_GetValue")
    if isinstance(flag, bool) or not isinstance(flag, int) or flag != 2:
        raise ValueError("midi.REC_GetValue differs from the documented live value (2); nothing was changed")
    reader = vars(general).get("processRECEvent")
    if not callable(reader):
        raise ValueError("general.processRECEvent is unavailable; nothing was changed")
    resolved = []
    for name, const_name, expected_offset in CHANNEL_REC_PARAM_SPECS:
        offset = vars(midi).get(const_name)
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise ValueError("midi.%s is unavailable; nothing was changed" % const_name)
        if offset != expected_offset:
            raise ValueError(
                "midi.%s differs from the documented value (%d); nothing was changed"
                % (const_name, expected_offset)
            )
        resolved.append((name, const_name, offset))
    base, invalid = _channel_rec_base(index)
    session = SESSION_FINGERPRINT
    params = {}
    rec_offsets = {}
    for name, _const_name, offset in resolved:
        event = base + offset
        if event == invalid:
            raise ValueError("FL returned an invalid REC event id for channel %d param %s" % (index, name))
        first, second = reader(event, 0, flag), reader(event, 0, flag)
        for value in (first, second):
            if isinstance(value, bool) or not isinstance(value, int) or value == invalid:
                raise ValueError("FL returned an invalid REC value for channel %d param %s" % (index, name))
        if first != second:
            raise ValueError("channel param %s changed during observation; discard the read" % name)
        params[name] = second
        rec_offsets[name] = offset
    check_base, _ = _channel_rec_base(index)
    if SESSION_FINGERPRINT != session or check_base != base:
        raise ValueError("channel/session changed during observation; discard the read")
    return {
        "schema_version": "1.0",
        "command": "channel.rec_params",
        "scope": "channel_rec_params",
        "channel": index,
        "index_scope": "global",
        "rec_event_id": base,
        "params": params,
        "param_rows": [{"param": name, "raw_value": params[name]} for name in rec_offsets],
        "rec_offsets": rec_offsets,
        "observation_basis": "two_equal_REC_GetValue_reads",
        "semantics_verified": False,
        "session_fingerprint": session,
        "bridge_source_sha256": BRIDGE_SOURCE_SHA256,
        "project_modified": False,
    }


def _bar_pulses():
    """PPQ and pulses of one bar; unlike _time_signature_snapshot it also holds bars such as 3/8."""
    ppq = _strict_integer(general.getRecPPQ(), "project PPQ")
    bar = _strict_integer(general.getRecPPB(), "pulses per bar")
    if ppq < 1 or bar < 1:
        raise ValueError("FL reported no usable PPQ or pulses per bar; nothing was changed")
    return {"ppq": ppq, "pulses_per_bar": bar}


def cmd_project_set_time_signature_denominator(a):
    """Set project time-signature denominator via general.setDenominator(denominator)."""
    _only_args(
        a,
        ("denominator", "session_fingerprint", "expected_before"),
        "project.set_time_signature_denominator",
    )
    wanted = _strict_integer(a.get("denominator"), "time-signature denominator")
    if wanted not in (2, 4, 8, 16):
        raise ValueError("time-signature denominator must be 2, 4, 8 or 16")
    set_fn = _require_api(general, "setDenominator", "general.setDenominator")
    _check_session_precondition(a)
    if _safe(lambda: bool(transport.isPlaying()), None) is not False:
        raise ValueError("time-signature changes require stopped playback")
    if _safe(lambda: bool(transport.isRecording()), None) is not False:
        raise ValueError("time-signature changes require recording to be off")
    before = _bar_pulses()
    expected = _track_b_expected(a, {"pulses_per_bar"}, "time signature")
    _expect_track_b_value(expected, "pulses_per_bar", before["pulses_per_bar"], "pulses per bar")
    undone = _save_undo(
        "Universal Bridge: time signature denominator %d" % wanted
    )
    try:
        set_fn(wanted)
        yield
        after = _bar_pulses()
        get_denom = getattr(general, "getDenominator", None)
        after_denom = (
            _safe(lambda: _strict_integer(get_denom(), "time-signature denominator"), None)
            if callable(get_denom)
            else None
        )
    except Exception as exc:
        raise _unknown_after_native("general.setDenominator", exc)
    verified = (after_denom == wanted) if after_denom is not None else None
    # A bar is numerator * 4 * PPQ / denominator pulses: with the new denominator this gives the numerator.
    beats = after["pulses_per_bar"] * wanted
    return {
        "command": "project.set_time_signature_denominator",
        "after_numerator": beats // (4 * after["ppq"]) if beats % (4 * after["ppq"]) == 0 else None,
        "requested": wanted,
        "before": before,
        "after": after,
        "after_denominator": after_denom,
        "verified": verified,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_channel_set_rec_param(a):
    """Set one Part 29 REC_Chan_* parameter through general.processRECEvent (sent once)."""
    _only_args(
        a,
        ("channel", "index_scope", "param", "raw_value", "session_fingerprint", "expected_before"),
        "channel.set_rec_param",
    )
    index = _channel_write_target(a)
    param = a.get("param")
    if not isinstance(param, str) or param not in CHANNEL_REC_PARAM_WRITE_SPECS:
        raise ValueError(
            "param must be one of: %s" % ", ".join(sorted(CHANNEL_REC_PARAM_WRITE_SPECS))
        )
    raw = a.get("raw_value")
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError("raw_value must be an integer")
    if not CHANNEL_REC_PARAM_MIN_RAW <= raw <= CHANNEL_REC_PARAM_MAX_RAW:
        raise ValueError(
            "raw_value must be within %d..%d"
            % (CHANNEL_REC_PARAM_MIN_RAW, CHANNEL_REC_PARAM_MAX_RAW)
        )
    reader, get_flag, write_flags, invalid = _rec_api()
    _check_session_precondition(a)
    event, offset = _channel_rec_param_event(index, param)
    before_raw = _rec_read_twice(reader, event, get_flag, invalid, "channel param %s" % param)
    before_summary = _channel_summary(index)
    before_fp = before_summary.get("channel_fingerprint")
    expected = _track_b_expected(a, {"raw_value", "channel_fingerprint"}, "channel rec param")
    _expect_track_b_value(expected, "raw_value", before_raw, "channel param %s (raw)" % param)
    if expected is not None and "channel_fingerprint" in expected:
        if expected["channel_fingerprint"] != before_fp:
            raise ValueError(
                "expected_before precondition failed for channel_fingerprint; nothing was changed"
            )
    others_before = yield from _channel_rec_param_all(reader, get_flag, invalid, param)
    unreadable = [number for number, value in enumerate(others_before) if value is None]
    unexplained = [
        number for number in unreadable
        if _safe(lambda number=number: channels.getChannelType(number, True), None) not in SWINGLESS_CHANNEL_TYPES
    ]
    if index in unreadable or unexplained:
        raise ValueError(
            "param %s of channel(s) %s cannot be read and they are not audio or automation clips, so the "
            "write could not be shown to leave them untouched; nothing was changed"
            % (param, ", ".join(str(number) for number in (unexplained or [index])))
        )
    undone = _save_undo("Universal Bridge: channel %d param %s" % (index, param))
    if _channel_rec_param_event(index, param)[0] != event or _rec_read_twice(
        reader, event, get_flag, invalid, "channel param %s" % param
    ) != before_raw or _channel_summary(index).get("channel_fingerprint") != before_fp:
        raise ValueError("the channel, its REC event or param value changed during the scan; nothing was changed")
    try:
        reader(event, raw, write_flags)
        yield
        after_raw = _rec_read_twice(reader, event, get_flag, invalid, "channel param %s" % param)
        others_after = yield from _channel_rec_param_all(reader, get_flag, invalid, param)
        after_summary = _channel_summary(index)
    except Exception as exc:
        raise _unknown_after_native("general.processRECEvent(channel param %s)" % param, exc)
    after_fp = after_summary.get("channel_fingerprint")
    others_ok = len(others_before) == len(others_after) and all(
        number == index
        or (number in unreadable and others_after[number] is None)
        or (others_after[number] is not None and others_before[number] == others_after[number])
        for number in range(len(others_before))
    )
    return {
        "command": "channel.set_rec_param",
        "channel": index,
        "index_scope": "global",
        "param": param,
        "rec_offset": offset,
        "requested_raw": raw,
        "raw_bounds": [CHANNEL_REC_PARAM_MIN_RAW, CHANNEL_REC_PARAM_MAX_RAW],
        "before": {"raw_value": before_raw, "channel_fingerprint": before_fp},
        "after": {"raw_value": after_raw, "channel_fingerprint": after_fp},
        "other_channels_unchanged": others_ok,
        "channels_without_param": unreadable,
        "verified": bool(after_raw == raw and others_after[index] == raw and others_ok and after_fp == before_fp),
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_channel_quick_quantize(a):
    """Quick-quantize notes of one channel via channels.quickQuantize(index, startOnly, True)."""
    _only_args(
        a,
        ("channel", "index_scope", "pattern", "start_only", "session_fingerprint", "expected_before"),
        "channel.quick_quantize",
    )
    index = _channel_write_target(a)
    start_only = _strict_bool_arg(a, "start_only") if "start_only" in a else True
    pattern = _pattern_index(a.get("pattern"))
    fn = _require_api(channels, "quickQuantize", "channels.quickQuantize")
    _check_session_precondition(a)
    if _safe(lambda: patterns.patternNumber(), None) != pattern:
        raise ValueError("pattern %d is not the current pattern; nothing was changed" % pattern)
    before_fp = _channel_summary(index).get("channel_fingerprint")
    expected = _track_b_expected(a, {"channel_fingerprint"}, "channel quick_quantize")
    if expected is not None and "channel_fingerprint" in expected:
        if expected["channel_fingerprint"] != before_fp:
            raise ValueError(
                "expected_before precondition failed for channel_fingerprint; nothing was changed"
            )
    undone = _save_undo("Universal Bridge: quick quantize channel %d" % index)
    try:
        fn(index, 1 if start_only else 0, True)
        yield
        after_fp = _channel_summary(index).get("channel_fingerprint")
    except Exception as exc:
        raise _unknown_after_native("channels.quickQuantize", exc)
    return {
        "command": "channel.quick_quantize",
        "channel": index,
        "pattern": pattern,
        "index_scope": "global",
        "start_only": start_only,
        "before": {"channel_fingerprint": before_fp},
        "after": {"channel_fingerprint": after_fp},
        "content_verified": False,
        "verified": None,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_pattern_burn_loop(a):
    """Burn step/loop data of one pattern into Piano Roll notes via patterns.burnLoop."""
    _only_args(
        a,
        ("pattern", "store_undo", "update_ui", "session_fingerprint", "expected_before"),
        "pattern.burn_loop",
    )
    index = _pattern_index(a.get("pattern"))
    if bool(_safe(lambda: patterns.isPatternDefault(index), True)):
        raise ValueError("pattern %d is empty; nothing was changed" % index)
    store_undo = _strict_bool_arg(a, "store_undo") if "store_undo" in a else True
    update_ui = _strict_bool_arg(a, "update_ui") if "update_ui" in a else True
    fn = _require_api(patterns, "burnLoop", "patterns.burnLoop")
    _check_session_precondition(a)
    before_name = _guard_pattern_name(index)
    before_length = _safe(lambda: patterns.getPatternLength(index), None)
    before_default = _safe(lambda: patterns.isPatternDefault(index), None)
    expected = _track_b_expected(a, {"name", "length"}, "pattern")
    _expect_track_b_value(expected, "name", before_name, "pattern name")
    _expect_track_b_value(expected, "length", before_length, "pattern length")
    undone = _save_undo("Universal Bridge: burn loop pattern %d" % index)
    try:
        fn(index, 1 if store_undo else 0, 1 if update_ui else 0)
        yield
        after_name = _safe(lambda: patterns.getPatternName(index), "") or ""
        after_length = _safe(lambda: patterns.getPatternLength(index), None)
        after_default = _safe(lambda: patterns.isPatternDefault(index), None)
    except Exception as exc:
        raise _unknown_after_native("patterns.burnLoop", exc)
    return {
        "command": "pattern.burn_loop",
        "pattern": index,
        "store_undo": store_undo,
        "update_ui": update_ui,
        "before": {"name": before_name, "length": before_length, "default": before_default},
        "after": {"name": after_name, "length": after_length, "default": after_default},
        "content_verified": False,
        "verified": None,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_track_input(a):
    """Set audio input port of one mixer track via mixer.setTrackInput(index, input).

    Note: -1 clears the input. FL documentation notes that selecting an input also arms the track.
    """
    _only_args(
        a,
        ("track", "input", "session_fingerprint", "expected_before", "_mixer_progress"),
        "mixer.set_track_input",
    )
    i = _lean_track(a)
    want = _strict_integer(a.get("input"), "mixer track input")
    set_fn = _require_api(mixer, "setTrackInput", "mixer.setTrackInput")
    get_fn = _require_api(mixer, "getTrackInput", "mixer.getTrackInput")
    count_fn = _require_api(mixer, "getInputCount", "mixer.getInputCount")
    input_count = _strict_integer(count_fn(), "mixer input count")
    if input_count < 0:
        raise ValueError("FL reported a negative mixer input count; nothing was changed")
    if want < -1 or want >= input_count:
        raise ValueError(
            "mixer track input must be -1 or within 0..%d (got %d); nothing was changed"
            % (input_count - 1, want)
        )
    _check_session_precondition(a)
    before = _safe(lambda: get_fn(i), None)
    before_armed = _safe(lambda: bool(mixer.isTrackArmed(i)), None)
    expected = a.get("expected_before")
    if expected is not None:
        if isinstance(expected, bool) or not isinstance(expected, int):
            raise ValueError("expected_before value must be an integer")
        if before is None or expected != before:
            _precondition_failure("mixer track input", expected, before)
    undone = _save_undo("Universal Bridge: track %d input %d" % (i, want))
    try:
        set_fn(i, want)
        yield
        after = _safe(lambda: get_fn(i), None)
        after_armed = _safe(lambda: bool(mixer.isTrackArmed(i)), None)
    except Exception as exc:
        raise _unknown_after_native("mixer.setTrackInput", exc)
    verified = not isinstance(after, bool) and isinstance(after, int) and after == want
    return {
        "command": "mixer.set_track_input",
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": before,
        "after": after,
        "before_armed": before_armed,
        "after_armed": after_armed,
        "input_count": input_count,
        "verified": verified,
        **_precondition_report(a),
    }


def cmd_ui_zoom(a):
    """Apply relative horizontal or vertical zoom to the focused FL window."""
    _only_args(a, ("axis", "delta", "session_fingerprint"), "ui.zoom")
    axis = a.get("axis")
    if not isinstance(axis, str) or axis not in UI_ZOOM_AXES:
        raise ValueError("axis must be 'horizontal' or 'vertical'")
    delta = _strict_integer(a.get("delta"), "zoom delta")
    if delta == 0 or delta < -UI_ZOOM_MAX_DELTA or delta > UI_ZOOM_MAX_DELTA:
        raise ValueError("delta must be a non-zero integer within -%d..%d" % (UI_ZOOM_MAX_DELTA, UI_ZOOM_MAX_DELTA))
    fn_name = "horZoom" if axis == "horizontal" else "verZoom"
    fn = _require_api(ui, fn_name, "ui." + fn_name)
    _check_session_precondition(a)
    focused_before = _safe(lambda: ui.getFocusedFormCaption(), None)
    try:
        ret = fn(delta)
        yield
        focused_after = _safe(lambda: ui.getFocusedFormCaption(), None)
    except Exception as exc:
        raise _unknown_after_native("ui." + fn_name, exc)
    return {
        "command": "ui.zoom",
        "axis": axis,
        "delta": delta,
        "api_return": ret,
        "focused_window_before": focused_before,
        "focused_window_after": focused_after,
        "verified": None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_ui_window(a):
    """Show and/or focus one of FL's core windows (mixer, channel_rack, playlist, piano_roll)."""
    _only_args(a, ("window", "action", "session_fingerprint"), "ui.window")
    window = a.get("window")
    spec = UI_WINDOW_SPECS.get(window) if isinstance(window, str) else None
    if spec is None:
        raise ValueError("window must be one of: %s" % ", ".join(sorted(UI_WINDOW_SPECS)))
    action = a.get("action", "show_and_focus")
    if not isinstance(action, str) or action not in UI_WINDOW_ACTIONS:
        raise ValueError("action must be one of: %s" % ", ".join(UI_WINDOW_ACTIONS))
    const_name, expected_id = spec
    wid = vars(midi).get(const_name)
    if isinstance(wid, bool) or not isinstance(wid, int) or wid != expected_id:
        raise ValueError(
            "midi.%s differs from the documented value (%d); nothing was changed"
            % (const_name, expected_id)
        )
    get_vis = _require_api(ui, "getVisible", "ui.getVisible")
    get_foc = _require_api(ui, "getFocused", "ui.getFocused")
    show_fn = _require_api(ui, "showWindow", "ui.showWindow") if action in ("show", "show_and_focus") else None
    focus_fn = _require_api(ui, "setFocused", "ui.setFocused") if action in ("focus", "show_and_focus") else None
    _check_session_precondition(a)
    before_vis = _safe(lambda: bool(get_vis(wid)), None)
    before_foc = _safe(lambda: bool(get_foc(wid)), None)
    try:
        if show_fn is not None:
            show_fn(wid)
        if focus_fn is not None:
            focus_fn(wid)
        yield
        after_vis = _safe(lambda: bool(get_vis(wid)), None)
        after_foc = _safe(lambda: bool(get_foc(wid)), None)
    except Exception as exc:
        raise _unknown_after_native("ui.window(%s)" % action, exc)
    if action == "show":
        verified = after_vis is True
    elif action == "focus":
        verified = after_foc is True
    else:
        verified = after_vis is True and after_foc is True
    return {
        "command": "ui.window",
        "window": window,
        "window_id": wid,
        "action": action,
        "before": {"visible": before_vis, "focused": before_foc},
        "after": {"visible": after_vis, "focused": after_foc},
        "verified": verified,
        "undo_point_created": None,
        **_precondition_report(a),
    }


# ---------------------------------------------------------------------------
# Part 30 additions (evidence: documented until proven live on FL 26.2.3).
# Undocumented signatures (selectionSet/Clear/IsActive, setChannelLoop,
# getChannelLoopStyle, setLoopStarterRootNote) are intentionally omitted.
# ---------------------------------------------------------------------------

PLAYLIST_TOOL_SPECS = {
    "pencil": ("EETool_Pencil", 0),
    "brush": ("EETool_Brush", 1),
    "delete": ("EETool_Del", 2),
    "interpolate": ("EETool_IP", 3),
    "select": ("EETool_Sel", 4),
    "zoom": ("EETool_Zoom", 5),
    "cut": ("EETool_Cut", 6),
    "play": ("EETool_Play", 7),
    "slip": ("EETool_Slip", 8),
    "mute": ("EETool_Mute", 9),
    "step": ("EETool_Step", 10),
}
UI_SNAP_MODES = (0, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14)


def cmd_channel_live(a):
    """Read playing notes, MIDI input port and optional step parameters for one channel."""
    _only_args(
        a,
        ("channel", "index_scope", "step", "offset", "start_pos", "pads_stride", "note_feedback"),
        "channel.live",
    )
    index = _channel_write_target(a)
    port_fn = getattr(channels, "getChannelMidiInPort", None)
    midi_in_port = _safe(lambda: port_fn(index, True), None) if callable(port_fn) else None
    step_out = None
    if "step" in a:
        step = _strict_integer(a["step"], "step")
        if step < 0:
            raise ValueError("step must be >= 0")
        numbers = {name: spec[0] for name, spec in STEP_PARAMS.items()}
        numbers["shift"] = STEP_PARAM_SHIFT
        cur_fn = getattr(channels, "getCurrentStepParam", None)
        current_params = None
        if callable(cur_fn):
            current_params = {
                name: _safe(lambda n=num: cur_fn(index, step, n, True), None)
                for name, num in numbers.items()
            }
        step_params = None
        if "offset" in a or "start_pos" in a:
            if "offset" not in a or "start_pos" not in a:
                raise ValueError("offset and start_pos must be supplied together")
            offset = _strict_integer(a["offset"], "offset")
            start_pos = _strict_integer(a["start_pos"], "start_pos")
            pads_stride = _strict_integer(a.get("pads_stride", 16), "pads_stride")
            if offset < 0 or start_pos < 0 or pads_stride < 1 or pads_stride > 64:
                raise ValueError("offset/start_pos must be >= 0 and pads_stride within 1..64")
            gp_fn = _require_api(channels, "getStepParam", "channels.getStepParam")
            step_params = {
                name: _safe(
                    lambda n=num: gp_fn(step, n, offset, start_pos, pads_stride, True),
                    None,
                )
                for name, num in numbers.items()
            }
        step_out = {
            "step": step,
            "current_params": current_params,
            "step_params": step_params,
        }
    feedback = None
    if "note_feedback" in a:   # a switch of this script only; the project does not change
        feedback = _strict_bool_arg(a, "note_feedback")
        _require_api(channels, "setNoteFeedback", "channels.setNoteFeedback")(index, 1 if feedback else 0, True)
    playing_fn = getattr(channels, "getPlayingNotes", None)
    playing_notes = None
    if callable(playing_fn):
        raw_notes = _safe(lambda: playing_fn(index, True), None)
        if isinstance(raw_notes, (list, tuple)):
            parsed = []
            for pair in raw_notes:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    parsed.append([int(pair[0]), int(pair[1])])
            # FL answers with an empty tuple both for silence and while note
            # feedback is off for this script, so empty does not mean silence.
            playing_notes = parsed or None
    return {
        "command": "channel.live",
        "channel": index,
        "index_scope": "global",
        "playing_notes": playing_notes,
        "note_feedback_set": feedback,
        "midi_in_port": midi_in_port,
        "step": step_out,
        "session_fingerprint": SESSION_FINGERPRINT,
    }


def cmd_patterns_groups(a):
    """Read user-defined pattern groups, active group and member pattern numbers."""
    if a:
        raise ValueError("patterns.groups accepts no arguments")
    count_fn = _require_api(patterns, "getPatternGroupCount", "patterns.getPatternGroupCount")
    name_fn = _require_api(patterns, "getPatternGroupName", "patterns.getPatternGroupName")
    pats_fn = _require_api(patterns, "getPatternsInGroup", "patterns.getPatternsInGroup")
    active_fn = getattr(patterns, "getActivePatternGroup", None)
    count = _strict_integer(count_fn(), "pattern group count")
    if count < 0:
        raise ValueError("FL reported a negative pattern group count")
    active_group = _safe(lambda: active_fn(), None) if callable(active_fn) else None
    groups = []
    for idx in range(min(count, 256)):
        raw_pats = _safe(lambda idx=idx: pats_fn(idx), ()) or ()
        groups.append({
            "index": idx,
            "name": _safe(lambda idx=idx: name_fn(idx), "") or "",
            "patterns": list(raw_pats),
        })
    return {
        "command": "patterns.groups",
        "group_count": count,
        "active_group": active_group,
        "groups": groups,
        "session_fingerprint": SESSION_FINGERPRINT,
    }


def cmd_playlist_performance(a):
    """Read Performance Mode state, live track modes, mute locks and live block status."""
    _only_args(a, ("track", "max_blocks"), "playlist.performance")
    perf_fn = _require_api(playlist, "getPerformanceModeState", "playlist.getPerformanceModeState")
    perf_on = _fl_bool(_safe(lambda: perf_fn(), None))
    max_blocks = _strict_integer(a.get("max_blocks", 16), "max_blocks")
    if max_blocks < 1 or max_blocks > 64:
        raise ValueError("max_blocks must be within 1..64")
    live_status_fn = getattr(playlist, "getLiveStatus", None)
    loop_mode_fn = getattr(playlist, "getLiveLoopMode", None)
    trig_mode_fn = getattr(playlist, "getLiveTriggerMode", None)
    pos_snap_fn = getattr(playlist, "getLivePosSnap", None)
    trig_snap_fn = getattr(playlist, "getLiveTrigSnap", None)
    mute_lock_fn = getattr(playlist, "isTrackMuteLock", None)
    if "track" in a:
        track = _playlist_track_index(a["track"])
        block_status_fn = getattr(playlist, "getLiveBlockStatus", None)
        block_color_fn = getattr(playlist, "getLiveBlockColor", None)
        blocks = []
        if callable(block_status_fn):
            for blk in range(max_blocks):
                status = _safe(lambda b=blk: block_status_fn(track, b), None)
                if status:
                    blocks.append({
                        "block": blk,
                        "status": status,
                        "color": _fl_color_word(
                            _safe(lambda b=blk: block_color_fn(track, b), None)
                        ) if callable(block_color_fn) else None,
                    })
        return {
            "command": "playlist.performance",
            "performance_mode": perf_on,
            "track": track,
            "live_status": _safe(lambda: live_status_fn(track), None) if callable(live_status_fn) else None,
            "loop_mode": _safe(lambda: loop_mode_fn(track), None) if callable(loop_mode_fn) else None,
            "trigger_mode": _safe(lambda: trig_mode_fn(track), None) if callable(trig_mode_fn) else None,
            "pos_snap": _safe(lambda: pos_snap_fn(track), None) if callable(pos_snap_fn) else None,
            "trig_snap": _safe(lambda: trig_snap_fn(track), None) if callable(trig_snap_fn) else None,
            "mute_locked": _fl_bool(_safe(lambda: mute_lock_fn(track), None)) if callable(mute_lock_fn) else None,
            "blocks_scanned": max_blocks,
            "blocks": blocks,
            "session_fingerprint": SESSION_FINGERPRINT,
        }
    total = _playlist_track_count()
    limit = min(total, 64)
    tracks = []
    for track in range(1, limit + 1):
        status = _safe(lambda t=track: live_status_fn(t), None) if callable(live_status_fn) else None
        locked = _fl_bool(_safe(lambda t=track: mute_lock_fn(t), None)) if callable(mute_lock_fn) else None
        if status or locked:
            tracks.append({
                "track": track,
                "live_status": status,
                "loop_mode": _safe(lambda t=track: loop_mode_fn(t), None) if callable(loop_mode_fn) else None,
                "trigger_mode": _safe(lambda t=track: trig_mode_fn(t), None) if callable(trig_mode_fn) else None,
                "pos_snap": _safe(lambda t=track: pos_snap_fn(t), None) if callable(pos_snap_fn) else None,
                "trig_snap": _safe(lambda t=track: trig_snap_fn(t), None) if callable(trig_snap_fn) else None,
                "mute_locked": locked,
            })
        if track % PLAYLIST_TRACKS_PER_TICK == 0 and track < limit:
            yield
    return {
        "command": "playlist.performance",
        "performance_mode": perf_on,
        "track_count": total,
        "scanned": limit,
        "tracks": tracks,
        "session_fingerprint": SESSION_FINGERPRINT,
    }


def cmd_mixer_event_info(a):
    """Read event name, raw value and optional linked details (normalised value, readable text)."""
    _only_args(a, ("event_id", "control_id", "short_name", "include_linked"), "mixer.event_info")
    has_ev = "event_id" in a
    has_ctrl = "control_id" in a
    if has_ev == has_ctrl:
        raise ValueError("supply exactly one of event_id or control_id")
    control_id = None
    if has_ctrl:
        control_id = _strict_integer(a["control_id"], "control_id")
        if control_id < 0:
            raise ValueError("control_id must be >= 0")
        find_fn = _require_api(device, "findEventID", "device.findEventID")
        invalid = vars(midi).get("REC_InvalidID")
        event_id = find_fn(control_id)
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 0 or event_id == invalid:
            raise ValueError("no event is linked to control_id %d" % control_id)
    else:
        event_id = _strict_integer(a["event_id"], "event_id")
        if event_id < 0:
            raise ValueError("event_id must be >= 0")
    short_name = _strict_bool_arg(a, "short_name") if "short_name" in a else False
    include_linked = _strict_bool_arg(a, "include_linked") if "include_linked" in a else True
    name_fn = _require_api(mixer, "getEventIDName", "mixer.getEventIDName")
    val_fn = _require_api(mixer, "getEventValue", "mixer.getEventValue")
    name = _safe(lambda: name_fn(event_id, 1 if short_name else 0), None)
    value = _safe(lambda: val_fn(event_id), None)
    linked = None
    if include_linked:
        lv_fn = getattr(device, "getLinkedValue", None)
        lvs_fn = getattr(device, "getLinkedValueString", None)
        lpn_fn = getattr(device, "getLinkedParamName", None)
        lc_fn = getattr(device, "getLinkedChannel", None)
        li_fn = getattr(device, "getLinkedInfo", None)
        linked = {
            "value": _safe(lambda: lv_fn(event_id), None) if callable(lv_fn) else None,
            "value_string": _safe(lambda: lvs_fn(event_id), None) if callable(lvs_fn) else None,
            "param_name": _safe(lambda: lpn_fn(event_id), None) if callable(lpn_fn) else None,
            "channel": _safe(lambda: lc_fn(event_id), None) if callable(lc_fn) else None,
            "info": _safe(lambda: li_fn(event_id), None) if callable(li_fn) else None,
        }
    return {
        "command": "mixer.event_info",
        "event_id": event_id,
        "control_id": control_id,
        "name": name,
        "value": value,   # raw; the readable text is linked.value_string
        "linked": linked,
        "session_fingerprint": SESSION_FINGERPRINT,
    }


def cmd_pattern_duplicate_data(a):
    """Double one pattern: FL repeats its notes once more behind themselves (16 steps become 32)."""
    _only_args(a, ("pattern", "session_fingerprint", "expected_before"), "pattern.duplicate_data")
    index = _pattern_index(a.get("pattern"))
    if bool(_safe(lambda: patterns.isPatternDefault(index), True)):
        raise ValueError("pattern %d is empty; nothing was changed" % index)
    fn = _require_api(patterns, "duplicatePatternData", "patterns.duplicatePatternData")
    _check_session_precondition(a)
    if (_safe(lambda: bool(transport.isPlaying()), None) is not False
            or _safe(lambda: bool(transport.isRecording()), None) is not False):
        raise ValueError("duplicating pattern data requires stopped playback and recording off; nothing was changed")
    before_name = _guard_pattern_name(index)
    before_length = _safe(lambda: patterns.getPatternLength(index), None)
    expected = _track_b_expected(a, {"name", "length"}, "pattern")
    _expect_track_b_value(expected, "name", before_name, "pattern name")
    _expect_track_b_value(expected, "length", before_length, "pattern length")
    undone = _save_undo("Universal Bridge: duplicate pattern data %d" % index)
    try:
        fn(index)
        yield
        after_name = _safe(lambda: patterns.getPatternName(index), "") or ""
        after_length = _safe(lambda: patterns.getPatternLength(index), None)
    except Exception as exc:
        raise _unknown_after_native("patterns.duplicatePatternData", exc)
    return {
        "command": "pattern.duplicate_data",
        "pattern": index,
        "before": {"name": before_name, "length": before_length},
        "after": {"name": after_name, "length": after_length},
        "content_verified": False,
        "verified": None,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_playlist_set_mute_lock(a):
    """Lock or unlock mute state of one playlist track without replaying FL's toggle-only call."""
    _only_args(a, ("track", "locked", "session_fingerprint", "expected_before"), "playlist.set_mute_lock")
    track = _playlist_track_index(a.get("track"))
    want = _lean_bool(a, "locked")
    get_fn = _require_api(playlist, "isTrackMuteLock", "playlist.isTrackMuteLock")
    toggle_fn = _require_api(playlist, "muteTrackLock", "playlist.muteTrackLock")
    _check_session_precondition(a)
    before = _fl_bool(_safe(lambda: get_fn(track), None))
    if before is None:
        raise ValueError("FL did not report the playlist track mute-lock state; nothing was changed")
    expected = _track_b_expected(a, {"locked"}, "playlist track mute lock")
    _expect_track_b_value(expected, "locked", before, "playlist mute_locked")
    changing = before != want
    undone = _save_undo("Universal Bridge: playlist track %d mute lock" % track) if changing else False
    if changing:
        try:
            toggle_fn(track)
        except Exception as exc:
            raise _unknown_after_native("playlist.muteTrackLock", exc)
    yield
    after = _fl_bool(_safe(lambda: get_fn(track), None))
    return {
        "command": "playlist.set_mute_lock",
        "track": track,
        "requested": want,
        "before": before,
        "after": after,
        "verified": after is want,
        "toggle_dispatched": changing,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def cmd_playlist_trigger_live_clip(a):
    """Trigger or stop a Performance Mode live clip via playlist.triggerLiveClip."""
    _only_args(
        a,
        ("track", "block_num", "flags", "velocity", "session_fingerprint"),
        "playlist.trigger_live_clip",
    )
    track = _playlist_track_index(a.get("track"))
    block_num = _strict_integer(a.get("block_num"), "block_num")
    if block_num < -1:
        raise ValueError("block_num must be >= -1")
    flags = _strict_integer(a.get("flags"), "flags")
    if flags < 0:
        raise ValueError("flags must be >= 0")
    if block_num == -1:   # stop the track: FL documents this only together with TLC_Fill
        fill = vars(midi).get("TLC_Fill")
        if type(fill) is not int or not flags & fill:
            raise ValueError("block_num -1 (stop) needs the TLC_Fill flag (2); nothing was changed")
    velocity = a.get("velocity", -1.0)
    if isinstance(velocity, bool) or not isinstance(velocity, (int, float)) or not math.isfinite(velocity):
        raise ValueError("velocity must be a finite number")
    velocity = float(velocity)
    if velocity != -1.0 and not (0.0 <= velocity <= 1.0):
        raise ValueError("velocity must be -1 or within 0.0..1.0")
    perf_fn = _require_api(playlist, "getPerformanceModeState", "playlist.getPerformanceModeState")
    fn = _require_api(playlist, "triggerLiveClip", "playlist.triggerLiveClip")
    _check_session_precondition(a)
    if not _fl_bool(_safe(lambda: perf_fn(), False)):
        raise ValueError("Playlist is not in Performance Mode; nothing was changed")
    try:
        fn(track, block_num, flags, velocity)
        yield
    except Exception as exc:
        raise _unknown_after_native("playlist.triggerLiveClip", exc)
    return {
        "command": "playlist.trigger_live_clip",
        "track": track,
        "block_num": block_num,
        "flags": flags,
        "velocity": velocity,
        "verified": None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_playlist_select_tool(a):
    """Select active Playlist/Piano Roll tool via playlist.selectTool(index)."""
    _only_args(a, ("tool", "session_fingerprint"), "playlist.select_tool")
    tool = a.get("tool")
    spec = PLAYLIST_TOOL_SPECS.get(tool) if isinstance(tool, str) else None
    if spec is None:
        raise ValueError("tool must be one of: %s" % ", ".join(sorted(PLAYLIST_TOOL_SPECS)))
    const_name, expected_id = spec
    tool_id = vars(midi).get(const_name)
    if isinstance(tool_id, bool) or not isinstance(tool_id, int) or tool_id != expected_id:
        raise ValueError(
            "midi.%s differs from the documented value (%d); nothing was changed"
            % (const_name, expected_id)
        )
    fn = _require_api(playlist, "selectTool", "playlist.selectTool")
    _check_session_precondition(a)
    try:
        fn(tool_id)
        yield
    except Exception as exc:
        raise _unknown_after_native("playlist.selectTool", exc)
    return {
        "command": "playlist.select_tool",
        "tool": tool,
        "tool_id": tool_id,
        "verified": None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_enabled(a):
    """Enable or disable one mixer track without replaying FL's toggle-only enableTrack call."""
    _only_args(
        a,
        ("track", "enabled", "session_fingerprint", "expected_before", "_mixer_progress"),
        "mixer.set_enabled",
    )
    i = _lean_track(a)
    want = _lean_bool(a, "enabled")
    get_fn = _require_api(mixer, "isTrackEnabled", "mixer.isTrackEnabled")
    toggle_fn = _require_api(mixer, "enableTrack", "mixer.enableTrack")
    _check_session_precondition(a)
    before = _fl_bool(_safe(lambda: get_fn(i), None))
    _expect_bool(a, before, "mixer track enabled state")
    if before is None:
        raise ValueError("FL did not report the mixer track enabled state; nothing was changed")
    changing = before != want
    undone = _save_undo("Universal Bridge: enable track %d" % i) if changing else False
    if changing:
        try:
            toggle_fn(i)
        except Exception as exc:
            raise _unknown_after_native("mixer.enableTrack", exc)
    yield
    after = _fl_bool(_safe(lambda: get_fn(i), None))
    return {
        "command": "mixer.set_enabled",
        "undo_point_created": undone,
        "track": i,
        "requested": want,
        "before": before,
        "after": after,
        "verified": after is want,
        "toggle_dispatched": changing,
        **_precondition_report(a),
    }


@_mixer_operation()
def cmd_mixer_set_slot_color(a):
    """Set the color of one occupied mixer effect slot (low 24 bits, 0xRRGGBB)."""
    _require_api(mixer, "setSlotColor", "mixer.setSlotColor")
    _require_api(mixer, "getSlotColor", "mixer.getSlotColor")
    return (yield from _set_slot(a, "color"))


def cmd_channel_show_editor(a):
    """Show or hide the plugin editor window of one channel via channels.showEditor."""
    _only_args(
        a,
        ("channel", "index_scope", "visible", "session_fingerprint", "expected_before"),
        "channel.show_editor",
    )
    ch = _channel_write_target(a)
    visible = _lean_bool(a, "visible")
    fn = _require_api(channels, "showEditor", "channels.showEditor")
    _check_session_precondition(a)
    before_fp = _channel_summary(ch).get("channel_fingerprint")
    expected = _track_b_expected(a, {"channel_fingerprint"}, "channel show editor")
    if expected is not None and "channel_fingerprint" in expected:
        if expected["channel_fingerprint"] != before_fp:
            raise ValueError(
                "expected_before precondition failed for channel_fingerprint; nothing was changed"
            )
    try:
        fn(ch, 1 if visible else 0, True)
        yield
    except Exception as exc:
        raise _unknown_after_native("channels.showEditor", exc)
    return {
        "command": "channel.show_editor",
        "channel": ch,
        "index_scope": "global",
        "requested": visible,
        "verified": None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def _only_empty_pattern(index):
    default = _safe(lambda: patterns.isPatternDefault(index), None)
    if default is None:
        raise ValueError("FL does not say whether pattern %d is empty; nothing was changed" % index)
    if not bool(default):
        raise ValueError("pattern %d is not empty; nothing was changed" % index)


def cmd_arrangement_live_selection(a):
    """Select a time range of the Playlist via arrangement.liveSelection(time, stop); Song mode then loops it."""
    _only_args(
        a,
        ("start_tick", "end_tick", "session_fingerprint", "expected_before"),
        "arrangement.live_selection",
    )
    start = _strict_integer(a.get("start_tick"), "start_tick")
    end = _strict_integer(a.get("end_tick"), "end_tick")
    if start < 0 or end <= start or end > 0x7FFFFFFF:
        raise ValueError("0 <= start_tick < end_tick is required; nothing was changed")
    fn = _require_api(arrangement, "liveSelection", "arrangement.liveSelection")
    start_fn = _require_api(arrangement, "selectionStart", "arrangement.selectionStart")
    end_fn = _require_api(arrangement, "selectionEnd", "arrangement.selectionEnd")
    _check_session_precondition(a)
    before = {"selection_start": start_fn(), "selection_end": end_fn()}
    expected = _track_b_expected(a, {"selection_start", "selection_end"}, "playlist selection")
    _expect_track_b_value(expected, "selection_start", before["selection_start"], "selection start")
    _expect_track_b_value(expected, "selection_end", before["selection_end"], "selection end")
    try:
        fn(start, 0)
        fn(end, 1)
        yield
        after = {"selection_start": start_fn(), "selection_end": end_fn()}
    except Exception as exc:
        raise _unknown_after_native("arrangement.liveSelection", exc)
    return {
        "command": "arrangement.live_selection",
        "start_tick": start,
        "end_tick": end,
        "before": before,
        "after": after,
        "verified": after == {"selection_start": start, "selection_end": end},
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_pattern_capture_played(a):
    """Write the notes played during the last seconds into the current EMPTY pattern via general.dumpScoreLog.

    FL opens a modal "Warning" window (and stops answering) when the pattern already holds data, so a pattern that
    is not empty is refused here. The log holds live input, notes sent by scripts and played song notes.
    """
    _only_args(
        a,
        ("pattern", "seconds", "session_fingerprint", "expected_before"),
        "pattern.capture_played",
    )
    index = _pattern_index(a.get("pattern"))
    seconds = _strict_integer(a.get("seconds"), "seconds")
    if seconds < 1 or seconds > 600:
        raise ValueError("seconds must be within 1..600")
    fn = _require_api(general, "dumpScoreLog", "general.dumpScoreLog")
    _check_session_precondition(a)
    if patterns.patternNumber() != index:
        raise ValueError("pattern %d is not the current pattern; nothing was changed" % index)
    _only_empty_pattern(index)
    if bool(transport.isPlaying()) or bool(transport.isRecording()):
        raise ValueError("stop playback and recording first; nothing was changed")
    before_length = _safe(lambda: patterns.getPatternLength(index), None)
    expected = _track_b_expected(a, {"current_pattern"}, "pattern")
    _expect_track_b_value(expected, "current_pattern", index, "current pattern")
    undone = _save_undo("Universal Bridge: write played notes to pattern %d" % index)
    try:
        fn(seconds, 1)
        yield
        still_empty = _safe(lambda: patterns.isPatternDefault(index), None)
        after_length = _safe(lambda: patterns.getPatternLength(index), None)
    except Exception as exc:
        raise _unknown_after_native("general.dumpScoreLog", exc)
    return {
        "command": "pattern.capture_played",
        "pattern": index,
        "seconds": seconds,
        "before": {"empty": True, "length": before_length},
        "after": {"empty": None if still_empty is None else bool(still_empty), "length": after_length},
        # nothing played is a normal answer, not a failed write
        "notes_written": None if still_empty is None else not bool(still_empty),
        "verified": None,
        "undo_point_created": undone,
        **_precondition_report(a),
    }


def _loaded_effects(track):
    """[slot, plug-in name] of every used effect slot of one mixer track. An FL error is raised, never read as a free slot."""
    return [[s, _safe(lambda: plugins.getPluginName(track, s, False), "") or ""]
            for s in range(_mixer_slot_count(track)) if plugins.isValid(track, s)]


def cmd_mixer_load_preset(a):
    """Load one plug-in preset file (.fst) into the open project via ui.launchAudioEditor.

    FL puts an effect into the next free slot of the mixer track, and an instrument into a new channel that is
    routed to the track. Only a path relative to FL's Data/System folder works; FL ignores an absolute one. A track
    outside the live range crashes FL (seen in 26.2.3), so the index is checked against the live range first.
    """
    _only_args(a, ("track", "file", "kind", "session_fingerprint", "expected_before"), "mixer.load_preset")
    track = _mixer_track_index(a.get("track"))
    path, kind = a.get("file"), a.get("kind")
    if not isinstance(path, str) or not path.startswith("..") or len(path) > 400 or not path.lower().endswith(".fst") \
            or ":" in path or any(ord(ch) < 32 for ch in path):
        raise ValueError("file must be the path of a .fst file relative to FL's Data/System folder; nothing was changed")
    if kind not in ("effect", "generator"):
        raise ValueError("kind must be effect or generator; nothing was changed")
    fn = _require_api(ui, "launchAudioEditor", "ui.launchAudioEditor")
    _check_session_precondition(a)
    if bool(transport.isPlaying()) or bool(transport.isRecording()):
        raise ValueError("stop playback and recording first; nothing was changed")
    before = {"track_name": mixer.getTrackName(track), "effects": _loaded_effects(track),
              "channel_count": channels.channelCount(True)}
    keys = {"track_name", "effect_count", "channel_count"}
    expected = _track_b_expected(a, keys, "mixer load preset")
    if not a.get("session_fingerprint") or expected is None or set(expected) != keys:
        raise ValueError("session_fingerprint and expected_before with %s are mandatory; nothing was changed" % ", ".join(sorted(keys)))
    _expect_track_b_value(expected, "track_name", before["track_name"], "track name")
    _expect_track_b_value(expected, "effect_count", len(before["effects"]), "effect count")
    _expect_track_b_value(expected, "channel_count", before["channel_count"], "channel count")
    if kind == "effect" and len(before["effects"]) >= _mixer_slot_count(track):
        raise ValueError("every effect slot of mixer track %d is used; nothing was changed" % track)
    try:
        fn(False, "", track, path, "")
        yield
        after = {"effects": _loaded_effects(track), "channel_count": channels.channelCount(True)}
    except Exception as exc:
        raise _unknown_after_native("ui.launchAudioEditor", exc)
    new = [row for row in after["effects"] if row not in before["effects"]]
    kept = all(row in after["effects"] for row in before["effects"])
    added = after["channel_count"] - before["channel_count"]
    return {
        "command": "mixer.load_preset",
        "track": track,
        "kind": kind,
        "before": before,
        "after": after,
        "new_effects": new,
        "new_channels": added,
        "verified": kept and (len(new), added) == ((1, 0) if kind == "effect" else (0, 1)),
        **_precondition_report(a),
    }


def _wait_until(ready, seconds):
    """Yields until ready() is true or the time is over; the generator's value says which."""
    end = time.time() + seconds
    while time.time() < end:
        if ready():
            return True
        yield
    return bool(ready())


def _pause(seconds):
    return _wait_until(lambda: False, seconds)


def _press(name):
    """One press of a toolbar button of FL (count-in, wait for input)."""
    transport.globalTransport(getattr(midi, name), 1, midi.PME_System, midi.GT_Global)


def cmd_playlist_record_clip(a):
    """Put a clip of one pattern on the Playlist at a bar, the way FL does it itself while recording.

    FL's script API has no call for a clip. When FL records a note in Song mode, and the pattern plays nowhere before
    that place, FL puts a clip of the pattern at the start of the bar. The recorded note is then undone; FL's undo takes
    the note away and leaves the clip. A range selected on the timeline would send the clip to a wrong place, so it is
    cleared first.
    """
    _only_args(a, ("pattern", "tick", "session_fingerprint", "expected_before"), "playlist.record_clip")
    index = _pattern_index(a.get("pattern"))
    tick = _strict_integer(a.get("tick"), "tick")
    bar = int(general.getRecPPB())
    if tick < 0 or bar < 1 or tick % bar:
        raise ValueError("tick must be the start of a bar; nothing was changed")
    undo = _require_api(general, "undoUp", "general.undoUp")
    clear = _require_api(arrangement, "selectionClear", "arrangement.selectionClear")
    _check_session_precondition(a)
    count = patterns.patternCount()
    expected = _track_b_expected(a, {"pattern_count"}, "playlist record clip")
    if not a.get("session_fingerprint") or expected is None or set(expected) != {"pattern_count"}:
        raise ValueError("session_fingerprint and expected_before with pattern_count are mandatory; nothing was changed")
    _expect_track_b_value(expected, "pattern_count", count, "pattern count")
    if bool(transport.isPlaying()) or bool(transport.isRecording()):
        raise ValueError("stop playback and recording first; nothing was changed")
    if channels.channelCount(True) < 1:
        raise ValueError("the project has no channel; nothing was changed")
    if any(mixer.isTrackArmed(t) for t in range(mixer.trackCount())):
        raise ValueError("a mixer track is armed for recording; nothing was changed")
    was = {"pattern": patterns.patternNumber(), "loop_mode": transport.getLoopMode(),
           "count_in": bool(ui.isPrecountEnabled()), "wait": bool(_wait_for_input_state())}
    beat, tempo = int(general.getRecPPQ()), _finite_number(_bpm(), "tempo", 10, 999)
    history = lambda: (general.getUndoHistoryCount(), str(general.getUndoLevelHint()))
    recorded = undone = held = False
    problem = None
    try:
        clear()
        if was["loop_mode"] != 1:
            transport.setLoopMode()
        if was["count_in"]:
            _press("FPT_CountDown")
        if was["wait"]:
            _press("FPT_WaitForInput")
        patterns.jumpToPattern(index)
        transport.setSongPos(tick, 2)
        yield from _pause(0.2)
        start = int(transport.getSongPos(2))        # FL stops at the end of the song
        if patterns.patternNumber() != index or transport.getLoopMode() != 1 or ui.isPrecountEnabled() or _wait_for_input_state():
            problem = "FL did not take the pattern, Song mode or the recording settings"
        elif start > tick + 2 or tick - start > bar + 2:
            problem = "FL's song position did not reach the bar (it stands at tick %d)" % start
        else:
            before = history()
            transport.record()
            yield
            if not transport.isRecording():
                problem = "FL did not switch recording on"
            else:
                transport.start()
                late = max(0, tick - start)
                begun = time.time()
                if late:                            # past the end the position is not reported, so the clock decides
                    yield from _pause((late + beat / 4.0) * 60.0 / tempo / beat)
                else:
                    yield from _wait_until(lambda: transport.getSongPos(2) >= start + beat // 16, 2.0)
                played = (time.time() - begun) * tempo * beat / 60.0
                if not transport.isPlaying():
                    problem = "FL did not play"
                elif played >= late + bar - beat / 4.0:
                    problem = "FL was too slow to answer within the bar"
                else:
                    held = True
                    channels.midiNoteOn(0, 60, 1)
                    yield from _pause(0.05)
                    channels.midiNoteOn(0, 60, 0)
                    held = False
                    yield from _pause(0.05)
            transport.stop()
            if transport.isRecording():
                transport.record()
            yield from _pause(0.2)
            recorded = history() != before
            if recorded:
                undo()
                undone = True
                yield from _pause(0.1)
    except Exception as exc:
        raise _unknown_after_native("the recording of a clip", exc)
    finally:
        if held:
            _safe(lambda: channels.midiNoteOn(0, 60, 0), None)
        if _safe(lambda: transport.isPlaying(), 0):
            _safe(lambda: transport.stop(), None)
        if _safe(lambda: transport.isRecording(), 0):
            _safe(lambda: transport.record(), None)
        if _safe(lambda: transport.getLoopMode(), None) != was["loop_mode"]:
            _safe(lambda: transport.setLoopMode(), None)
        if bool(_safe(lambda: ui.isPrecountEnabled(), was["count_in"])) != was["count_in"]:
            _safe(lambda: _press("FPT_CountDown"), None)
        if bool(_safe(lambda: _wait_for_input_state(), was["wait"])) != was["wait"]:
            _safe(lambda: _press("FPT_WaitForInput"), None)
        _safe(lambda: patterns.jumpToPattern(was["pattern"]), None)
    return {
        "command": "playlist.record_clip",
        "pattern": index,
        "tick": tick,
        "note_recorded": recorded,
        "note_undone": undone,
        "still_running": bool(_safe(lambda: transport.isPlaying(), 1)) or bool(_safe(lambda: transport.isRecording(), 1)),
        "problem": problem,
        "verified": None,                           # FL's script API cannot read clips; the caller reads the saved file
        **_precondition_report(a),
    }


CLIP_ACTIONS = ("copy", "paste", "delete")


def cmd_playlist_edit_clips(a):
    """Copy, paste or delete clips in the Playlist window with FL's own commands (ui.copy, ui.paste, ui.delete).

    With clips selected FL takes those, else every clip that touches the range start_tick..end_tick. Pasted clips begin
    at the first bar in view, keep their tracks, and are the selected ones afterwards. FL sends these commands to the
    window in front, so nothing is sent unless that is the Playlist.
    """
    _only_args(a, ("action", "start_tick", "end_tick", "bar", "session_fingerprint"), "playlist.edit_clips")
    action = a.get("action")
    if action not in CLIP_ACTIONS:
        raise ValueError("action must be one of: %s; nothing was changed" % ", ".join(CLIP_ACTIONS))
    ranged = "start_tick" in a or "end_tick" in a
    if ranged:
        first, last = _strict_integer(a.get("start_tick"), "start_tick"), _strict_integer(a.get("end_tick"), "end_tick")
        if action == "paste" or first < 0 or last <= first:
            raise ValueError("a range belongs to copy or delete, with 0 <= start_tick < end_tick; nothing was changed")
    elif action == "copy":
        raise ValueError("copy needs start_tick and end_tick; nothing was changed")
    bar = _strict_integer(a["bar"], "bar") if "bar" in a else None
    if (bar is not None) != (action == "paste") or (bar is not None and not 1 <= bar <= 9999):
        raise ValueError("bar (1..9999) belongs to paste, and paste needs it; nothing was changed")
    if vars(midi).get("widPlaylist") != 2:
        raise ValueError("midi.widPlaylist differs from the documented value (2); nothing was changed")
    fn = _require_api(ui, action, "ui.%s" % action)
    if not a.get("session_fingerprint"):
        raise ValueError("session_fingerprint is mandatory; nothing was changed")
    _check_session_precondition(a)
    if bool(transport.isPlaying()) or bool(transport.isRecording()):
        raise ValueError("stop playback and recording first; nothing was changed")
    before = general.getUndoHistoryCount()
    length = transport.getSongLength(2)
    ui.showWindow(2)
    ui.setFocused(2)
    arrangement.selectionClear()
    if ranged:
        arrangement.selectionSet(first, last)
    if bar is not None:
        ui.scrollWindow(2, bar, 1)
    problem = None
    try:
        yield from _pause(0.25)
        if not ui.getFocused(2) or ui.isInPopupMenu():
            problem = "the Playlist did not come to the front; the command was not sent"
        elif ranged and (arrangement.selectionStart() != first or arrangement.selectionEnd() != last):
            problem = "FL did not take the range; the command was not sent"
        else:
            fn()
            yield from _pause(0.25)
    except Exception as exc:
        raise _unknown_after_native("ui.%s" % action, exc)
    finally:
        _safe(lambda: arrangement.selectionClear(), None)
    return {
        "command": "playlist.edit_clips",
        "action": action,
        "undo_steps": general.getUndoHistoryCount() - before,
        "song_ticks": [length, transport.getSongLength(2)],
        "problem": problem,
        "verified": None,                           # FL's script API cannot read clips; the caller reads the saved file
        **_precondition_report(a),
    }


def cmd_channel_show_settings(a):
    """Open or close the Channel settings window (the plug-in window of a plug-in) via channels.showCSForm."""
    _only_args(
        a,
        ("channel", "index_scope", "visible", "session_fingerprint", "expected_before"),
        "channel.show_settings",
    )
    ch = _channel_write_target(a)
    visible = _lean_bool(a, "visible")
    fn = _require_api(channels, "showCSForm", "channels.showCSForm")
    _check_session_precondition(a)
    before_fp = _channel_summary(ch).get("channel_fingerprint")
    expected = _track_b_expected(a, {"channel_fingerprint"}, "channel show settings")
    if expected is not None and "channel_fingerprint" in expected:
        if expected["channel_fingerprint"] != before_fp:
            raise ValueError(
                "expected_before precondition failed for channel_fingerprint; nothing was changed"
            )
    try:
        fn(ch, 1 if visible else 0, True)
        yield
        focused = _safe(lambda: ui.getFocusedFormCaption(), None)
    except Exception as exc:
        raise _unknown_after_native("channels.showCSForm", exc)
    return {
        "command": "channel.show_settings",
        "channel": ch,
        "index_scope": "global",
        "requested": visible,
        "focused_window_after": focused,
        "verified": None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_ui_scroll_playlist(a):
    """Bring a bar and/or a track of the Playlist into view via ui.scrollWindow(widPlaylist, value, direction)."""
    _only_args(a, ("bar", "track", "session_fingerprint"), "ui.scroll_playlist")
    if "bar" not in a and "track" not in a:
        raise ValueError("give bar and/or track; nothing was changed")
    bar = _strict_integer(a["bar"], "bar") if "bar" in a else None
    if bar is not None and (bar < 1 or bar > 9999):
        raise ValueError("bar must be within 1..9999")
    track = _playlist_track_index(a["track"]) if "track" in a else None
    if vars(midi).get("widPlaylist") != 2:
        raise ValueError("midi.widPlaylist differs from the documented value (2); nothing was changed")
    fn = _require_api(ui, "scrollWindow", "ui.scrollWindow")
    _check_session_precondition(a)
    visible = bool(ui.getVisible(2))   # a hidden Playlist scrolls too, the caller just does not see it
    try:
        if track is not None:
            fn(2, track, 0)
        if bar is not None:
            fn(2, bar, 1)
        yield
    except Exception as exc:
        raise _unknown_after_native("ui.scrollWindow", exc)
    return {
        "command": "ui.scroll_playlist",
        "bar": bar,
        "track": track,
        "playlist_visible": visible,
        "verified": None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_ui_set_snap_mode(a):
    """Set global snap mode via ui.setSnapMode(snap_mode) and read back via ui.getSnapMode()."""
    _only_args(a, ("snap_mode", "session_fingerprint", "expected_before"), "ui.set_snap_mode")
    wanted = _strict_integer(a.get("snap_mode"), "snap_mode")
    if wanted not in UI_SNAP_MODES:
        raise ValueError("snap_mode must be one of: %s" % ", ".join(str(m) for m in UI_SNAP_MODES))
    get_fn = _require_api(ui, "getSnapMode", "ui.getSnapMode")
    set_fn = _require_api(ui, "setSnapMode", "ui.setSnapMode")
    _check_session_precondition(a)
    before = _safe(lambda: get_fn(), None)
    expected = _track_b_expected(a, {"snap_mode"}, "ui snap mode")
    _expect_track_b_value(expected, "snap_mode", before, "snap_mode")
    try:
        set_fn(wanted)
        yield
        after = _safe(lambda: get_fn(), None)
    except Exception as exc:
        raise _unknown_after_native("ui.setSnapMode", exc)
    verified = not isinstance(after, bool) and isinstance(after, int) and after == wanted
    return {
        "command": "ui.set_snap_mode",
        "requested": wanted,
        "before": before,
        "after": after,
        "verified": verified,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_ui_hide_window(a):
    """Hide one of FL's core windows (mixer, channel_rack, playlist, piano_roll)."""
    _only_args(a, ("window", "session_fingerprint"), "ui.hide_window")
    window = a.get("window")
    spec = UI_WINDOW_SPECS.get(window) if isinstance(window, str) else None
    if spec is None:
        raise ValueError("window must be one of: %s" % ", ".join(sorted(UI_WINDOW_SPECS)))
    const_name, expected_id = spec
    wid = vars(midi).get(const_name)
    if isinstance(wid, bool) or not isinstance(wid, int) or wid != expected_id:
        raise ValueError(
            "midi.%s differs from the documented value (%d); nothing was changed"
            % (const_name, expected_id)
        )
    get_vis = _require_api(ui, "getVisible", "ui.getVisible")
    hide_fn = _require_api(ui, "hideWindow", "ui.hideWindow")
    _check_session_precondition(a)
    before_vis = _safe(lambda: bool(get_vis(wid)), None)
    try:
        hide_fn(wid)
        yield
        after_vis = _safe(lambda: bool(get_vis(wid)), None)
    except Exception as exc:
        raise _unknown_after_native("ui.hideWindow", exc)
    return {
        "command": "ui.hide_window",
        "window": window,
        "window_id": wid,
        "before_visible": before_vis,
        "after_visible": after_vis,
        "verified": after_vis is False,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_transport_set_playback_speed(a):
    """Set global playback speed multiplier (0.25..4.0) via transport.setPlaybackSpeed."""
    _only_args(a, ("speed", "session_fingerprint"), "transport.set_playback_speed")
    speed = _finite_number(a.get("speed"), "playback speed", 0.25, 4.0)
    fn = _require_api(transport, "setPlaybackSpeed", "transport.setPlaybackSpeed")
    _check_session_precondition(a)
    try:
        fn(speed)
        yield
    except Exception as exc:
        raise _unknown_after_native("transport.setPlaybackSpeed", exc)
    return {
        "command": "transport.set_playback_speed",
        "requested": speed,
        "verified": None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_mixer_focus_editor(a):
    """Focus a mixer effect plugin editor window via mixer.focusEditor(track, slot)."""
    _only_args(a, ("track", "slot", "session_fingerprint"), "mixer.focus_editor")
    track = _mixer_track_index(a.get("track"))
    slot_count, _sig = _mixer_slot_count_info()
    slot = _strict_integer(a.get("slot"), "slot")
    if slot < 0 or slot >= slot_count:
        raise ValueError("slot must be in 0..%d" % (slot_count - 1))
    focus_fn = _require_api(mixer, "focusEditor", "mixer.focusEditor")
    _check_session_precondition(a)
    try:
        focus_fn(track, slot)
        yield
    except Exception as exc:
        raise _unknown_after_native("mixer.focusEditor", exc)
    active_fx_fn = getattr(mixer, "getActiveEffectIndex", None)
    return {
        "command": "mixer.focus_editor",
        "track": track,
        "slot": slot,
        "active_effect_index": _safe(lambda: active_fx_fn(), None) if callable(active_fx_fn) else None,
        "verified": None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_ui_snap_on_off(a):
    """Toggle global snap on/off via ui.snapOnOff()."""
    _only_args(a, ("session_fingerprint",), "ui.snap_on_off")
    toggle_fn = _require_api(ui, "snapOnOff", "ui.snapOnOff")
    get_fn = getattr(ui, "getSnapMode", None)
    _check_session_precondition(a)
    before = _safe(lambda: get_fn(), None) if callable(get_fn) else None
    try:
        toggle_fn()
        yield
        after = _safe(lambda: get_fn(), None) if callable(get_fn) else None
    except Exception as exc:
        raise _unknown_after_native("ui.snapOnOff", exc)
    return {
        "command": "ui.snap_on_off",
        "before_snap_mode": before,
        "after_snap_mode": after,
        "verified": (before != after) if (before is not None and after is not None) else None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


def cmd_channel_graph_editor(a):
    """Open or close the step graph editor via channels.showGraphEditor/closeGraphEditor."""
    _only_args(
        a,
        ("channel", "index_scope", "visible", "param", "step", "temporary", "session_fingerprint"),
        "channel.graph_editor",
    )
    visible = _lean_bool(a, "visible")
    param = _strict_integer(a.get("param", 0), "param")
    step = _strict_integer(a.get("step", 0), "step")
    temporary = a.get("temporary", (False if visible else True))
    if type(temporary) is not bool:
        raise ValueError("temporary must be true or false")
    if param < 0 or param > 32:
        raise ValueError("param must be in 0..32")
    if step < 0 or step > 255:
        raise ValueError("step must be in 0..255")
    if visible:
        ch = _channel_write_target(a)
        fn = _require_api(channels, "showGraphEditor", "channels.showGraphEditor")
    else:
        if "channel" in a or "index_scope" in a:
            ch = _channel_write_target(a)
        else:
            ch = None
        fn = _require_api(channels, "closeGraphEditor", "channels.closeGraphEditor")
    vis_fn = getattr(channels, "isGraphEditorVisible", None)
    _check_session_precondition(a)
    before = _fl_bool(_safe(lambda: vis_fn(), None)) if callable(vis_fn) else None
    try:
        if visible:
            fn(temporary, param, step, ch, True)
        else:
            fn(temporary)
        yield
        after = _fl_bool(_safe(lambda: vis_fn(), None)) if callable(vis_fn) else None
    except Exception as exc:
        raise _unknown_after_native(
            "channels.showGraphEditor" if visible else "channels.closeGraphEditor", exc
        )
    return {
        "command": "channel.graph_editor",
        "channel": ch,
        "index_scope": "global" if ch is not None else None,
        "temporary": temporary,
        "requested": visible,
        "before_visible": before,
        "after_visible": after,
        # an editor that was open already may show another channel: only its opening or closing is proof
        "verified": (after is visible) if isinstance(after, bool) and not (visible and before is not False) else None,
        "undo_point_created": None,
        **_precondition_report(a),
    }


HANDLERS = {
    "ping": cmd_ping,
    "api.candidates": cmd_api_candidates,
    "channels.main_shuffle": cmd_main_shuffle,
    "session.set_write_mode": cmd_session_set_write_mode,
    "project.info": cmd_project_info,
    "project.history": cmd_project_history,
    "arrangement.selection": cmd_arrangement_selection,
    "mixer.list": cmd_mixer_list,
    "mixer.peaks": cmd_mixer_peaks,
    "mixer.track": cmd_mixer_track,
    "transport.set_playing": cmd_transport_set_playing,
    "transport.stop": cmd_transport_stop,
    "transport.set_song_position": cmd_transport_set_song_position,
    "transport.set_loop_mode": cmd_transport_set_loop_mode,
    "transport.set_tempo": cmd_transport_set_tempo,
    "transport.set_recording": cmd_transport_set_recording,
    "transport.set_metronome": cmd_transport_set_metronome,
    "transport.set_precount": cmd_transport_set_precount,
    "transport.set_wait_for_input": cmd_transport_set_wait_for_input,
    "transport.arm_playing": cmd_transport_arm_playing,
    "project.set_time_signature_numerator": cmd_project_set_time_signature_numerator,
    "project.undo": cmd_project_undo,
    "project.redo": cmd_project_redo,
    # The lean verified write surface; reachable only while the bridge session
    # reports write_test mode, see LEAN_WRITE_COMMANDS in _dispatch.
    "mixer.set_volume": cmd_mixer_set_volume,
    "mixer.set_volume_db": cmd_mixer_set_volume_db,
    "mixer.set_pan": cmd_mixer_set_pan,
    "mixer.set_mute": cmd_mixer_set_mute,
    "mixer.set_solo": cmd_mixer_set_solo,
    "mixer.set_arm": cmd_mixer_set_arm,
    "mixer.set_color": cmd_mixer_set_color,
    "mixer.set_stereo_separation": cmd_mixer_set_stereo_separation,
    "mixer.select_track": cmd_mixer_select_track,
    "mixer.set_eq": cmd_mixer_set_eq,
    "mixer.set_eq_bandwidth": cmd_mixer_set_eq_bandwidth,
    "mixer.set_polarity": cmd_mixer_set_polarity,
    "mixer.set_swap_channels": cmd_mixer_set_swap_channels,
    "mixer.set_slots_enabled": cmd_mixer_set_slots_enabled,
    "mixer.set_name": cmd_mixer_set_name,
    "mixer.set_send": cmd_mixer_set_send,
    "mixer.set_slot_enabled": cmd_mixer_set_slot_enabled,
    "mixer.set_slot_mix": cmd_mixer_set_slot_mix,
    "sequencer.step_get": cmd_sequencer_step_get,
    "sequencer.step_set": cmd_sequencer_step_set,
    "mixer.set_send_level": cmd_mixer_set_send_level,
    "plugin.set_param": cmd_plugin_set_param,
    "plugin.set_param_display": cmd_plugin_set_param_display,
    "plugin.set_param_option": cmd_plugin_set_param_option,
    "plugin.params": cmd_plugin_params,
    "plugin.preset_count": cmd_plugin_preset_count,
    "plugin.presets": cmd_plugin_presets,
    "plugin.current_preset": cmd_plugin_current_preset,
    "plugin.pad_map": cmd_plugin_pad_map,
    "plugin.select_preset": cmd_plugin_select_preset,
    "plugin.scan_params": cmd_plugin_scan_params,
    "channels.list": cmd_channels_list, "channels.get": cmd_channels_get,
    "patterns.list": cmd_patterns_list,
    "patterns.find_empty": cmd_patterns_find_empty,
    "playlist.list": cmd_playlist_list, "playlist.get": cmd_playlist_get,
    "channel.set_mix": cmd_channel_set_mix,
    "channel.set_solo": cmd_channel_set_solo,
    "channel.set_pitch": cmd_channel_set_pitch,
    "channel.select": cmd_channel_select,
    "pattern.select": cmd_pattern_select,
    "project.save_new_version": cmd_project_save_new_version,
    "pattern.set_identity": cmd_pattern_set_identity,
    "pattern.set_length": cmd_pattern_set_length,
    "playlist.set_identity": cmd_playlist_set_identity,
    "playlist.set_state": cmd_playlist_set_state,
    "channel.set_identity": cmd_channel_set_identity,
    "channel.route_to_mixer": cmd_channel_route_to_mixer,
    "sequencer.get": cmd_sequencer_get,
    "sequencer.set": cmd_sequencer_set,
    "channel.trigger_note": cmd_channel_trigger_note,
    "channels.rerollLoopStarterLoop": cmd_channels_reroll_loop_starter_loop,
    "creative.prepare_piano_roll": cmd_creative_prepare_piano_roll,
    "creative.piano_roll_target": cmd_creative_piano_roll_target,
    "arrangement.add_markers": cmd_arrangement_add_markers,
    "arrangement.jump_to_marker": cmd_arrangement_jump_to_marker,
    "automation.record_value": cmd_automation_record_value,
    "api.inventory": cmd_api_inventory,
    "arrangement.markers": cmd_arrangement_markers,
    "general.main_shuffle_rec": cmd_general_main_shuffle_rec,
    "channel.swing_get": cmd_channel_swing_get,
    "channel.knobs": cmd_channel_knobs,
    "channel.set_knob": cmd_channel_set_knob,
    "pattern.clone": cmd_pattern_clone,
    "pattern.move": cmd_pattern_move,
    "channel.swing": cmd_channel_swing,
    "general.main_shuffle_set": cmd_general_main_shuffle_set,
    "project.save": cmd_project_save,
    "mixer.inputs": cmd_mixer_inputs,
    "pattern.clear": cmd_pattern_clear,
    "ui.set_step_edit_mode": cmd_ui_set_step_edit_mode,
    "mixer.recording_file": cmd_mixer_recording_file,
    "channel.rec_params": cmd_channel_rec_params,
    "project.set_time_signature_denominator": cmd_project_set_time_signature_denominator,
    "channel.set_rec_param": cmd_channel_set_rec_param,
    "channel.quick_quantize": cmd_channel_quick_quantize,
    "pattern.burn_loop": cmd_pattern_burn_loop,
    "mixer.set_track_input": cmd_mixer_set_track_input,
    "ui.zoom": cmd_ui_zoom,
    "ui.window": cmd_ui_window,
    "channel.live": cmd_channel_live,
    "patterns.groups": cmd_patterns_groups,
    "playlist.performance": cmd_playlist_performance,
    "mixer.event_info": cmd_mixer_event_info,
    "mixer.load_preset": cmd_mixer_load_preset,
    "playlist.record_clip": cmd_playlist_record_clip,
    "playlist.edit_clips": cmd_playlist_edit_clips,
    "pattern.duplicate_data": cmd_pattern_duplicate_data,
    "playlist.set_mute_lock": cmd_playlist_set_mute_lock,
    "playlist.trigger_live_clip": cmd_playlist_trigger_live_clip,
    "playlist.select_tool": cmd_playlist_select_tool,
    "mixer.set_enabled": cmd_mixer_set_enabled,
    "mixer.set_slot_color": cmd_mixer_set_slot_color,
    "channel.show_editor": cmd_channel_show_editor,
    "ui.set_snap_mode": cmd_ui_set_snap_mode,
    "ui.hide_window": cmd_ui_hide_window,
    "transport.set_playback_speed": cmd_transport_set_playback_speed,
    "arrangement.live_selection": cmd_arrangement_live_selection,
    "pattern.capture_played": cmd_pattern_capture_played,
    "channel.show_settings": cmd_channel_show_settings,
    "ui.scroll_playlist": cmd_ui_scroll_playlist,
    "mixer.focus_editor": cmd_mixer_focus_editor,
    "ui.snap_on_off": cmd_ui_snap_on_off,
    "channel.graph_editor": cmd_channel_graph_editor,
}


class _Job:
    """A command that spreads its work over several idle ticks."""

    def __init__(self, handle, rid, gen, cmd, client_session=None,
                 request_token=None, parameter_progress=None, mixer_progress=None):
        self.parameter_progress = parameter_progress
        self.mixer_progress = mixer_progress
        self.handle = handle
        self.rid = rid
        self.gen = gen
        self.cmd = cmd
        self.client_session = client_session
        self.request_token = request_token
        self.session_fingerprint = SESSION_FINGERPRINT
        self.chunks = 0


_previous_sessions = []
MAX_PREVIOUS_SESSIONS = 16


def _correlated(response, client_session=None, request_token=None, bridge_session=None):
    """Echo transport correlation without changing legacy command results."""
    if BRIDGE_SOURCE_SHA256:
        response["response_identity_version"] = 1
        response["bridge_session"] = SESSION_FINGERPRINT if bridge_session is None else bridge_session
        response["bridge_source_sha256"] = BRIDGE_SOURCE_SHA256
    if client_session is not None:
        response["client_session"] = client_session
    if request_token is not None:
        response["request_token"] = request_token
    return response


def _valid_target_session(target):
    return (isinstance(target, str) and len(target) == 32
            and all(ch in "0123456789abcdef" for ch in target))


def _request_for_other_session(req):
    if not isinstance(req, dict):
        return False
    target = req.get("target_session")
    return (_valid_target_session(target) and target != SESSION_FINGERPRINT
            and target not in _previous_sessions)


def _dispatch(req):
    """Run a command.

    Returns a response dict, or a `_Job` when the handler is a generator that
    wants to be resumed across ticks.
    """
    if not isinstance(req, dict):
        return {
            "id": None,
            "ok": False,
            "error": "bridge request must be a JSON object",
        }
    rid = req.get("id")
    client_session = req.get("client_session")
    request_token = req.get("request_token")

    if (client_session is None) != (request_token is None):
        return {
            "id": rid,
            "ok": False,
            "error": "client_session and request_token must be supplied together",
        }
    if client_session is not None and (
            not isinstance(client_session, str)
            or len(client_session) != 32
            or any(c not in "0123456789abcdef" for c in client_session)):
        return {"id": rid, "ok": False,
                "error": "client_session must be 32 lowercase hex characters"}
    if request_token is not None and (
            not isinstance(request_token, str)
            or len(request_token) < 34
            or len(request_token) > 64
            or not request_token.startswith(client_session + "-")):
        return _correlated(
            {"id": rid, "ok": False,
             "error": "request_token is invalid for client_session"},
            client_session,
        )

    def response(value):
        return _correlated(value, client_session, request_token)

    target_session = req.get("target_session")
    if target_session is not None:
        if not _valid_target_session(target_session):
            return response({"id": rid, "ok": False, "error": "invalid target_session"})
        if target_session != SESSION_FINGERPRINT:
            if target_session in _previous_sessions:
                # Attribute this refusal to our own old epoch. Never disclose
                # another instance's history or enter a command handler.
                value = {"id": rid, "ok": False,
                         "error": "stale_target_session: project epoch changed; explicit ping required",
                         "stale_target_session": {"version": 1, "command": req.get("cmd", ""),
                             "target_session": target_session, "handler_entered": False}}
                if req.get("cmd") in MIXER_EXECUTION_COMMANDS:
                    progress = _MixerProgress(req["cmd"])
                    progress.session = target_session
                    value["mixer_outcome"] = dict(progress.failure(RuntimeError(value["error"])), request_id=rid)
                return _correlated(value, client_session, request_token, target_session)
            # Another modern instance on the shared MIDI bus must neither
            # execute nor race the addressed instance with an error reply.
            return None

    cmd = req.get("cmd", "")
    args = req.get("args", {})
    if not isinstance(args, dict):
        return response({
            "id": rid,
            "ok": False,
            "error": "bridge request args must be a JSON object",
        })
    if _project_loading and cmd != "ping":
        return response({
            "id": rid,
            "ok": False,
            "error": "FL Studio is loading a project; wait for loading to finish and read the connection again",
        })
    allowed = READ_ONLY_COMMANDS | SESSION_CONTROL_COMMANDS | NAVIGATION_COMMANDS
    lock_reason = "bridge is locked read-only for project edits; editor navigation is available"
    if LEAN_WRITES_ENABLED:
        allowed = allowed | LEAN_WRITE_COMMANDS
        lock_reason = (
            "bridge exposes only read commands, session control, and verified "
            "writes"
        )
    available = sorted(allowed)
    if cmd not in allowed:
        return response({
            "id": rid,
            "ok": False,
            "error": "%s; command %r is prohibited" % (lock_reason, cmd),
            "available": available,
        })
    handler = HANDLERS.get(cmd)
    if handler is None:
        return response(
            {"id": rid, "ok": False, "error": "unknown command %r" % cmd,
             "available": available}
        )
    progress = _ParameterProgress(cmd) if cmd in ('plugin.set_param', 'plugin.set_param_display', 'plugin.set_param_option') else None
    if progress is not None:
        args = dict(args, _parameter_progress=progress)
    mixer_progress = _MixerProgress(cmd) if cmd in MIXER_EXECUTION_COMMANDS else None
    if mixer_progress is not None:
        args = dict(args, _mixer_progress=mixer_progress)
    try:
        result = handler(args)
        if isinstance(result, types.GeneratorType):
            return _Job(
                None, rid, result, cmd, client_session, request_token, progress, mixer_progress
            )
        return response({"id": rid, "ok": True, "result": result})
    except Exception as e:
        return response(
            {"id": rid, "ok": False,
             "error": "%s: %s" % (type(e).__name__, _failure_text(e)),
             "trace": traceback.format_exc(limit=6)}
        )


def _advance_jobs():
    """Run one long-command chunk per idle tick, round-robin."""
    if not _jobs:
        return
    job = _jobs.pop(0)
    if _project_loading or job.session_fingerprint != SESSION_FINGERPRINT:
        try:
            job.gen.close()
        except Exception:
            pass
        _queue(job.handle, _correlated(
            {"id": job.rid, "ok": False,
             "error": "the project changed while this command was pending; its outcome is unknown and it was not resumed",
             "parameter_outcome": (dict(job.parameter_progress.failure(
                 RuntimeError('project session changed during pending operation')), request_id=job.rid)
                 if job.parameter_progress is not None else None),
             "mixer_outcome": (dict(job.mixer_progress.failure(
                 RuntimeError('project session changed during pending operation')), request_id=job.rid)
                 if job.mixer_progress is not None else None)},
            job.client_session, job.request_token, job.session_fingerprint,
        ))
        return
    if not _transport.alive(job.handle):
        try:
            job.gen.close()
        except Exception:
            pass
        return                         # requester vanished mid-scan
    try:
        next(job.gen)
        job.chunks += 1
        _jobs.append(job)
    except StopIteration as e:
        value = e.value if e.value is not None else {}
        _queue(job.handle, _correlated(
            {"id": job.rid, "ok": True, "result": value},
            job.client_session,
            job.request_token,
        ))
    except Exception as e:
        _queue(job.handle, _correlated({
            "id": job.rid, "ok": False,
            "error": "%s: %s" % (type(e).__name__, _failure_text(e)),
            "trace": traceback.format_exc(limit=6),
            "parameter_outcome": (dict(e.parameter_outcome, request_id=job.rid)
                if getattr(e, "parameter_outcome", None) is not None else None),
            "mixer_outcome": (dict(e.mixer_outcome, request_id=job.rid)
                if getattr(e, "mixer_outcome", None) is not None else None)},
            job.client_session,
            job.request_token,
        ))


def _queue(handle, resp):
    try:
        json.dumps(resp, default=str)
    except Exception as e:
        source = resp if isinstance(resp, dict) else {}
        resp = _correlated(
            {"id": source.get("id"), "ok": False,
             "error": "unserialisable result: %s" % e},
            source.get("client_session"),
            source.get("request_token"),
        )
    _transport.respond(handle, resp)


# ---------------------------------------------------------------------------
# transports
# ---------------------------------------------------------------------------
#
# TCP is preferred, but FL Studio runs device scripts in a sub-interpreter
# where `_socket` is unusable: it is a single-phase-init C extension, so the
# process-wide extension cache hands this interpreter a socket type owned by
# the host, and constructing one fails with
#
#     slot wrapper '__init__' of '_socket.socket' objects
#     returned NULL without setting an exception
#
# Re-importing does not help, because the cache is keyed per process rather
# than per interpreter. In the validated FL host, plain file writes are also
# blocked, so MIDI SysEx is the production transport. TCP and the file mailbox
# remain useful fallbacks for hosts and deterministic tests where they work.


class _SocketTransport:
    """Loopback TCP. Fast, but unavailable inside FL Studio."""

    name = "tcp"

    def __init__(self):
        self.server = None
        self.clients = []

    def start(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((HOST, PORT))
        s.listen(MAX_CLIENTS)
        s.setblocking(False)
        self.server = s
        return "listening on %s:%d" % (HOST, PORT)

    def alive(self, handle):
        return handle in self.clients

    def poll(self):
        self._accept()
        out = []
        for c in list(self.clients):
            try:
                r, _w, _x = select.select([c.sock], [], [], 0)
            except Exception:
                self._drop(c)
                continue
            if r:
                try:
                    chunk = c.sock.recv(65536)
                except BlockingIOError:
                    chunk = b""
                except Exception:
                    self._drop(c)
                    continue
                if chunk == b"":
                    self._drop(c)
                    continue
                if len(c.inbox) + len(chunk) > MAX_TRANSPORT_REQUEST_BYTES:
                    # A sender that never terminates a line would otherwise
                    # grow this buffer until the interpreter died. There is no
                    # partial request worth keeping, so drop the connection.
                    self.respond(c, {"id": None, "ok": False,
                                     "error": "request exceeds the transport "
                                              "size limit"})
                    self._drop(c)
                    continue
                c.inbox += chunk
            n = 0
            while n < MAX_COMMANDS_PER_TICK and b"\n" in c.inbox:
                line, c.inbox = c.inbox.split(b"\n", 1)
                n += 1
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append((c, json.loads(line.decode("utf-8"))))
                except Exception as e:
                    self.respond(c, {"id": None, "ok": False,
                                     "error": "bad JSON: %s" % e})
        return out

    def respond(self, handle, resp):
        handle.outbox += (json.dumps(resp, default=str) + "\n").encode("utf-8")

    def flush(self):
        for c in list(self.clients):
            if not c.outbox:
                continue
            try:
                sent = c.sock.send(c.outbox[:MAX_SEND_PER_TICK])
                c.outbox = c.outbox[sent:]
            except BlockingIOError:
                pass
            except Exception:
                self._drop(c)

    def _accept(self):
        if self.server is None:
            return
        while True:
            try:
                conn, _addr = self.server.accept()
            except (BlockingIOError, OSError):
                return
            if len(self.clients) >= MAX_CLIENTS:
                try:
                    conn.close()
                except Exception:
                    pass
                continue
            self.clients.append(_Client(conn))
            _log("client connected (%d total)" % len(self.clients))

    def _drop(self, c):
        c.close()
        if c in self.clients:
            self.clients.remove(c)
            _log("client disconnected (%d left)" % len(self.clients))

    def project_changed(self):
        # Disconnect buffered requests/replies for the old project while
        # keeping the listener available for a fresh handshake.
        for client in list(self.clients):
            self._drop(client)

    def close(self):
        for c in list(self.clients):
            c.close()
        self.clients = []
        if self.server is not None:
            try:
                self.server.close()
            except Exception:
                pass
            self.server = None


class _FileTransport:
    """A mailbox directory, using nothing but `os` and builtins.

    The MCP server drops `req-<token>.json` in; this picks them up on idle
    ticks and writes `resp-<token>.json` back. Both sides write to a temporary
    name and rename into place, so a reader never sees a half-written file.
    """

    name = "files"

    def __init__(self, root=None):
        # MAILBOX pins the directory when set; otherwise search the candidates.
        self.root = root or MAILBOX
        self.ticks = 0

    def start(self):
        # FL sandboxes the script interpreter: calls that alter the machine
        # fail by returning NULL with no exception set, which surfaces as
        # "<built-in function mkdir> returned NULL without setting an
        # exception". So never create a directory - only ever use one that
        # already exists, and prove it is writable before relying on it.
        candidates = [self.root] if self.root else _mailbox_candidates()
        problems = []
        for directory in candidates:
            if not directory or not os.path.isdir(directory):
                problems.append("%s (does not exist)" % directory)
                continue
            try:
                self._verify_writable(directory)
            except Exception as e:
                problems.append("%s (%s)" % (directory, e))
                continue
            self.root = directory
            self._clear_stale()
            self._touch_alive()
            return "mailbox in %s" % directory

        for p in problems:
            _log("  mailbox candidate unusable: %s" % p)
        raise IOError("no writable directory among %d candidates"
                      % len(candidates))

    def _verify_writable(self, directory):
        probe = os.path.join(directory, PREFIX + "probe.tmp")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        with open(probe, encoding="utf-8") as fh:
            if fh.read() != "ok":
                raise IOError("read back wrong data")
        os.remove(probe)

    def _clear_stale(self):
        try:
            names = os.listdir(self.root)
        except OSError:
            return
        for n in names:
            if n.startswith(PREFIX):
                try:
                    os.remove(os.path.join(self.root, n))
                except OSError:
                    pass

    def alive(self, handle):
        return True          # a request file has no connection to lose

    def project_changed(self):
        self._clear_stale()

    def poll(self):
        out = []
        try:
            names = sorted(n for n in os.listdir(self.root)
                           if n.startswith(REQ_PREFIX) and n.endswith(".json"))
        except OSError:
            return out
        for name in names[:MAX_COMMANDS_PER_TICK]:
            path = os.path.join(self.root, name)
            token = name[len(REQ_PREFIX):-5]
            try:
                # Check the size before reading: os.path.getsize is a stat, so
                # an oversized request never reaches memory at all.
                if os.path.getsize(path) > MAX_TRANSPORT_REQUEST_BYTES:
                    os.remove(path)
                    self.respond(token, {
                        "id": None, "ok": False,
                        "error": "request exceeds the transport size limit"})
                    continue
                with open(path, encoding="utf-8") as fh:
                    body = fh.read(MAX_TRANSPORT_REQUEST_BYTES + 1)
                os.remove(path)
            except OSError:
                continue
            try:
                out.append((token, json.loads(body)))
            except Exception as e:
                self.respond(token, {"id": None, "ok": False,
                                     "error": "bad JSON: %s" % e})
        return out

    def respond(self, handle, resp):
        self._write_atomic(RESP_PREFIX + "%s.json" % handle,
                           json.dumps(resp, default=str))

    def flush(self):
        # Refresh the liveness marker about once a second; the MCP server
        # reads its mtime to tell "FL is not running" from "FL is busy".
        self.ticks += 1
        if self.ticks % 50 == 0:
            self._touch_alive()

    def _touch_alive(self):
        self._write_atomic(ALIVE_NAME,
                           json.dumps({"protocol": PROTOCOL_VERSION,
                                       "transport": self.name,
                                       "ticks": self.ticks}))

    def _write_atomic(self, name, text):
        tmp = os.path.join(self.root, PREFIX + "tmp-" + name)
        final = os.path.join(self.root, name)
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, final)
        except OSError as e:
            _log("could not write %s - %s" % (name, e))

    def close(self):
        for n in (ALIVE_NAME,):
            try:
                os.remove(os.path.join(self.root, n))
            except OSError:
                pass


def _midi_output_assignment():
    """Inspect only from MIDI callbacks; assignment still requires a handshake."""
    try:
        assigned = device.isAssigned()
    except Exception as exc:
        return False, "linked_output_probe_failed:%s" % type(exc).__name__
    if type(assigned) not in (bool, int) or assigned not in (0, 1):
        return False, "linked_output_probe_failed:unexpected_type"
    if not assigned:
        return False, "linked_output_unavailable"
    output_probe = getattr(device, "isMidiOutAssigned", None)
    if output_probe is None:
        return True, "ready"
    try:
        output = output_probe()
    except Exception as exc:
        return False, "midi_output_probe_failed:%s" % type(exc).__name__
    if type(output) not in (bool, int) or output not in (0, 1):
        return False, "midi_output_probe_failed:unexpected_type"
    if not output:
        return False, "midi_output_unavailable"
    return True, "ready"


class _MidiTransport:
    """Carry the protocol over MIDI SysEx, using only FL's own device module.

    FL sandboxes the script interpreter: sockets and every filesystem write
    fail by returning NULL with no exception set. MIDI is the one channel
    left, because it goes through FL's API rather than the OS.

    Frame layout, every byte 7-bit as SysEx requires:

        F0 7D TAG  ID_HI ID_LO  SEQ_HI SEQ_LO  TOT_HI TOT_LO  <payload> F7

    TAG separates the two directions. The IAC bus echoes to every subscriber,
    including the sender, so each side must ignore its own traffic. Payload is
    JSON with ensure_ascii, which is 7-bit clean by construction.
    """

    name = "midi"

    def __init__(self):
        # msg id -> {total, parts, bytes, updated_tick}. Both the number of
        # slots and their aggregate retained payload are independently capped.
        self.partial = {}
        self.partial_bytes = 0
        self.ready = []         # assembled (handle, request) pairs
        self.outbox = []        # frames still to go out
        self.ticks = 0
        self.out_assigned = None

    # -- lifecycle --------------------------------------------------------

    def start(self):
        ready, reason = _midi_output_assignment()
        if not ready:
            raise IOError("%s; check the linked MIDI output is active and "
                          "shares the input Port number" % reason)
        self.out_assigned = _safe(lambda: device.isMidiOutAssigned(), None)
        if self.out_assigned is False:
            raise IOError(
                "MIDI output is not assigned - in Options > MIDI settings give "
                "the output device the same Port number as the input")
        self._send(TAG_RESPONSE, 0, [self._hello()])
        return "MIDI SysEx"

    def _hello(self):
        return json.dumps({
            "hello": True,
            "protocol": PROTOCOL_VERSION,
            MIDI_WIRE_PROTOCOL_FIELD: MIDI_WIRE_PROTOCOL_VERSION,
            "transport": self.name,
        })

    def close(self):
        self.partial = {}
        self.partial_bytes = 0
        self.ready = []
        self.outbox = []

    # -- receiving --------------------------------------------------------

    def _drop_partial(self, mid):
        slot = self.partial.pop(mid, None)
        if slot is not None:
            self.partial_bytes = max(
                0, self.partial_bytes - int(slot.get("bytes", 0)))
        return slot

    def _expire_partial(self):
        expired = [
            mid for mid, slot in self.partial.items()
            if self.ticks - int(slot.get("updated_tick", self.ticks))
            > SYSEX_PARTIAL_TTL_TICKS
        ]
        for mid in expired:
            self._drop_partial(mid)

    def feed(self, data):
        """Called from OnSysEx with the raw bytes of one message."""
        self._expire_partial()
        if (len(data) < 10 or len(data) > MAX_SYSEX_INPUT_FRAME_BYTES
                or data[0] != 0xF0 or data[1] != SYSEX_ID):
            return
        if data[2] != TAG_REQUEST:
            return                      # our own echo, or someone else's
        try:
            header = [int(value) for value in data[1:9]]
        except Exception:
            return
        if any(value < 0 or value > 0x7F for value in header):
            return
        end = len(data) - 1 if data[-1] == 0xF7 else len(data)
        mid = (header[2] << 7) | header[3]
        seq = (header[4] << 7) | header[5]
        total = (header[6] << 7) | header[7]
        if (mid < 1 or total < 1 or total > MAX_SYSEX_REQUEST_PARTS
                or seq < 0 or seq >= total):
            return
        try:
            text = bytes(data[9:end]).decode("ascii")
        except Exception:
            return

        slot = self.partial.get(mid)
        if slot is None:
            if len(self.partial) >= MAX_SYSEX_PARTIAL_MESSAGES:
                return
            slot = {"total": total, "parts": {}, "bytes": 0,
                    "updated_tick": self.ticks}
            self.partial[mid] = slot
        elif slot["total"] != total:
            self._drop_partial(mid)
            return

        previous = slot["parts"].get(seq)
        if previous is not None:
            if previous != text:
                self._drop_partial(mid)
            else:
                slot["updated_tick"] = self.ticks
            return

        added = len(text)
        if (slot["bytes"] + added > MAX_SYSEX_REQUEST_BYTES
                or self.partial_bytes + added > MAX_SYSEX_PARTIAL_BYTES):
            self._drop_partial(mid)
            return
        slot["parts"][seq] = text
        slot["bytes"] += added
        slot["updated_tick"] = self.ticks
        self.partial_bytes += added
        if len(slot["parts"]) < total:
            return

        if not all(i in slot["parts"] for i in range(total)):
            self._drop_partial(mid)
            return
        slot = self._drop_partial(mid)
        body = "".join(slot["parts"][i] for i in range(total))
        try:
            request = json.loads(body)
        except Exception as e:
            self.respond(mid, {"id": None, "ok": False,
                               "error": "bad JSON over sysex: %s" % e})
            return
        if not isinstance(request, dict):
            self.respond(mid, {"id": None, "ok": False,
                               "error": "SysEx request must be a JSON object"})
            return
        if len(self.ready) >= MAX_SYSEX_READY_MESSAGES:
            self.respond(mid, _correlated(
                {"id": request.get("id"), "ok": False,
                 "error": "bridge MIDI request queue is full"},
                request.get("client_session"),
                request.get("request_token"),
            ))
            return
        self.ready.append((mid, request))

    def poll(self):
        out = self.ready[:MAX_COMMANDS_PER_TICK]
        del self.ready[:len(out)]
        return out

    # -- sending ----------------------------------------------------------

    def alive(self, handle):
        return True

    def respond(self, handle, resp):
        text = json.dumps(resp, default=str)
        if len(text) > MAX_SYSEX_RESPONSE_WIRE_BYTES:
            source = resp if isinstance(resp, dict) else {}
            text = json.dumps(_correlated(
                {
                    "id": source.get("id"),
                    "ok": False,
                    "error": (
                        "bridge response exceeds the MIDI size limit "
                        "compatible with v0.12 receivers"
                    ),
                },
                source.get("client_session"),
                source.get("request_token"),
            ))
        chunks = [text[i:i + SYSEX_CHUNK]
                  for i in range(0, len(text), SYSEX_CHUNK)] or [""]
        self._send(TAG_RESPONSE, handle, chunks)

    def abandon_pending_responses(self):
        """Drop frames for a requester that no longer owns the MIDI bus."""
        self.outbox = []

    def project_changed(self):
        # An assembled request, unfinished SysEx request, or old response must
        # not survive into the new project, even when its wire ID is reused.
        self.partial = {}
        self.partial_bytes = 0
        self.ready = []
        self.outbox = []

    def _send(self, tag, mid, chunks):
        total = len(chunks)
        if (total < 1 or total > MAX_SYSEX_RESPONSE_PARTS
                or any(len(chunk) > SYSEX_CHUNK for chunk in chunks)
                or len(self.outbox) + total > MAX_SYSEX_OUTBOX_FRAMES):
            return False
        for seq, chunk in enumerate(chunks):
            frame = [0xF0, SYSEX_ID, tag,
                     (mid >> 7) & 0x7F, mid & 0x7F,
                     (seq >> 7) & 0x7F, seq & 0x7F,
                     (total >> 7) & 0x7F, total & 0x7F]
            frame.extend(ord(c) & 0x7F for c in chunk)
            frame.append(0xF7)
            self.outbox.append(bytes(frame))
        return True

    def flush(self):
        sent = 0
        while self.outbox and sent < MAX_SYSEX_PER_TICK:
            frame = self.outbox.pop(0)
            try:
                device.midiOutSysex(frame)
            except Exception as e:
                _log("sysex send failed - %s" % e)
                self.outbox = []
                return
            sent += 1

        # Heartbeat, so the MCP server can tell a live bridge from a dead one.
        self.ticks += 1
        self._expire_partial()
        if self.ticks % 50 == 0 and not self.outbox:
            self._send(TAG_RESPONSE, 0, [self._hello()])


def _start_server():
    """Bring up the best transport that works in this interpreter."""
    global _transport
    for transport in (_SocketTransport(), _FileTransport(),
                      _MidiTransport()):
        try:
            detail = transport.start()
        except Exception as e:
            _log("%s transport unavailable - %s" % (transport.name, e))
            continue
        _transport = transport
        _log("ready: %s (%s transport)" % (detail, transport.name))
        return
    _transport = _NullTransport()
    _log("FAILED: no usable transport. The MCP server cannot reach FL Studio.")


class _NullTransport:
    name = "none"

    def alive(self, handle):
        return False

    def poll(self):
        return []

    def respond(self, handle, resp):
        pass

    def flush(self):
        pass

    def close(self):
        pass


_transport = _NullTransport()
_next_midi_retry = 0.0
_midi_retry_attempts = 0
_last_midi_assignment_status = None


def _recover_unassigned_midi():
    """Recover only a failed startup, never restart a live transport or replay work.

    FL may invoke OnInit before the configured MIDI port is assigned. Checking
    for that assignment is cheap and does not call AI. Actual failed starts
    back off and stop after eight attempts; Reload script starts a fresh budget.
    Loss of an already active port is intentionally outside this recovery path.
    """
    global _transport, _next_midi_retry, _midi_retry_attempts, _last_midi_assignment_status
    if _transport.name != 'none' or _project_loading or _jobs:
        return
    now = time.monotonic()
    if now < _next_midi_retry:
        return
    _next_midi_retry = now + 1.0
    ready, reason = _midi_output_assignment()
    if reason != _last_midi_assignment_status:
        _last_midi_assignment_status = reason
        _log("MIDI startup assignment: %s" % reason)
    if not ready or _midi_retry_attempts >= 8:
        # Keep diagnosis alive after exhaustion, but do not silently reset the budget.
        return
    candidate = _MidiTransport()
    _midi_retry_attempts += 1
    try:
        detail = candidate.start()
    except Exception as exc:
        candidate.close()
        _next_midi_retry = now + min(30.0, 2.0 ** _midi_retry_attempts)
        if _midi_retry_attempts == 8:
            _log('MIDI startup recovery stopped after 8 attempts: %s' % exc)
        return
    _transport.close()
    _transport = candidate
    _log('MIDI startup recovered: %s; client handshake still required' % detail)


def _pump():
    for handle, req in _transport.poll():
        # Check addressing before abandoning any in-flight jobs/replies.
        if _request_for_other_session(req):
            continue
        target_session = req.get("target_session") if isinstance(req, dict) else None
        if target_session is not None and not _valid_target_session(target_session):
            _queue(handle, _dispatch(req))
            continue
        if target_session in _previous_sessions:
            _queue(handle, _dispatch(req))
            continue
        if (
            getattr(_transport, "name", None) == "midi"
            and isinstance(req, dict)
            and req.get("client_session") is not None
            and req.get("request_token") is not None
        ):
            # The native endpoint ownership lock serializes MIDI clients. A
            # new correlated request means any older job/reply was abandoned
            # by a timed-out or exited process. Do not let that old response
            # collide with the successor's 14-bit wire ID.
            for abandoned in list(_jobs):
                try:
                    abandoned.gen.close()
                except Exception:
                    pass
            del _jobs[:]
            _transport.abandon_pending_responses()
        resp = _dispatch(req)
        if resp is None:
            continue
        if isinstance(resp, _Job):
            if len(_jobs) >= MAX_PENDING_JOBS:
                try:
                    resp.gen.close()
                except Exception:
                    pass
                _queue(handle, _correlated(
                    {
                        "id": resp.rid,
                        "ok": False,
                        "error": "bridge command queue is full",
                    },
                    resp.client_session,
                    resp.request_token,
                ))
            else:
                resp.handle = handle
                _jobs.append(resp)  # first chunk runs on the next tick
        else:
            _queue(handle, resp)
    _transport.flush()


# ---------------------------------------------------------------------------
# FL Studio callbacks
# ---------------------------------------------------------------------------


def OnInit():
    global _next_midi_retry, _midi_retry_attempts, _last_midi_assignment_status
    _next_midi_retry = 0.0
    _midi_retry_attempts = 0
    _last_midi_assignment_status = None
    _start_server()
    try:
        ui.setHintMsg("Universal Bridge ready (%s)" % _transport.name)
    except Exception:
        pass


def _rotate_project_epoch():
    global SESSION_FINGERPRINT, _project_epoch
    _previous_sessions.append(SESSION_FINGERPRINT)
    del _previous_sessions[:-MAX_PREVIOUS_SESSIONS]
    _project_epoch += 1
    SESSION_FINGERPRINT = "%016x%016x" % (
        os.getpid() & 0xFFFFFFFFFFFFFFFF,
        (_SESSION_NONCE + _project_epoch) & 0xFFFFFFFFFFFFFFFF,
    )


def OnProjectLoad(status):
    """Invalidate pending work when FL starts or finishes loading a project.

    Image-Line documents PL_Start=0, PL_LoadOk=100 and PL_LoadError=101:
    https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/midi_scripting.htm#OnProjectLoadStatus
    Loading failure also changes the epoch: the surviving project may be
    partial, so old target observations cannot establish its current state.
    """
    global _project_loading, LEAN_WRITES_ENABLED, WRITE_MODE_ORIGIN
    if type(status) is not int or status not in (0, 100, 101):
        return
    try:
        _project_loading = True
        LEAN_WRITES_ENABLED = False
        WRITE_MODE_ORIGIN = "disabled"
        abandoned = list(_jobs)
        del _jobs[:]
        if status != 0:
            # If FL sends a completion without this script seeing PL_Start,
            # generator cleanup must not touch indices in the loaded project.
            _rotate_project_epoch()
        for job in abandoned:
            try:
                job.gen.close()
            except Exception:
                pass
        if status == 0:
            # Close live auditions while the departing project is still at
            # the start of its transition. Never carry a failed note-off into
            # the next project's reused channel indices.
            _cleanup_active_notes(force_all=True)
        for active in list(_active_notes):
            active["project_invalidated"] = True
        del _active_notes[:]
        if status == 0:
            _rotate_project_epoch()
        reset_transport = getattr(_transport, "project_changed", None)
        if reset_transport is not None:
            reset_transport()
        for job in abandoned:
            try:
                _queue(job.handle, _correlated(
                    {"id": job.rid, "ok": False,
                     "error": "the project changed while this command was in flight; its outcome is unknown and it was not resumed",
                     "parameter_outcome": (dict(job.parameter_progress.failure(
                         RuntimeError('project load interrupted pending parameter operation')), request_id=job.rid)
                         if job.parameter_progress is not None else None),
                     "mixer_outcome": (dict(job.mixer_progress.failure(
                         RuntimeError('project load interrupted pending mixer operation')), request_id=job.rid)
                         if job.mixer_progress is not None else None)},
                    job.client_session, job.request_token, job.session_fingerprint,
                ))
            except Exception:
                pass
        _project_loading = status == 0
    except Exception:
        # Leave loading active if cleanup fails; ping stays available and a
        # later load completion can establish a fresh usable project epoch.
        _log(traceback.format_exc(limit=4))


def OnDeInit():
    for job in list(_jobs):
        try:
            job.gen.close()
        except Exception:
            pass
    del _jobs[:]
    # Closing live-note generators normally sends their note-offs. The
    # registry catches any job that was cancelled elsewhere, plus a note-off
    # API call that failed and needs one final best-effort retry on unload.
    _cleanup_active_notes(force_all=True)
    try:
        _transport.close()
    except Exception:
        pass
    _log("stopped")


def OnIdle():
    global _idle_tick
    try:
        _idle_tick += 1
        _recover_unassigned_midi()
        _pump()
        # Only records whose scheduled/finally note-off failed are retried;
        # notes whose duration has not elapsed remain registered but untouched.
        _cleanup_active_notes()
        _advance_jobs()
    except Exception:
        # Never let an exception escape a callback; FL disables the script.
        _log(traceback.format_exc(limit=4))


def OnMidiMsg(event):
    # The bridge does not consume ordinary MIDI; let it through to FL.
    event.handled = False


def OnSysEx(event):
    """Feed SysEx to the transport when that is how we are talking."""
    try:
        feed = getattr(_transport, "feed", None)
        if feed is None:
            return
        data = getattr(event, "sysex", None)
        if data:
            feed(data)
            event.handled = True
    except Exception:
        _log(traceback.format_exc(limit=4))
