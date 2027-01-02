"""Declarative registry of operations, their routes and the predicates guarding each route.

Selection only: ``select_route`` picks the first route whose predicates all hold and whose
evidence is strong enough. There is no retry or fallback after a failed call.

Evidence levels, weakest first: ``documented`` (written down only), ``synthetic_test``
(tested with fakes), ``native_test`` (exercised against the real backend).
"""
from __future__ import annotations

import contextlib
import json
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Mapping

from . import write_rules
from .providers.loopcloud import MAX_LIMIT, SORT_FIELDS

EVIDENCE_ORDER = ("documented", "synthetic_test", "native_test")
Predicates = Mapping[str, Callable[[], bool]]


# Per-operation argument spec: name -> {"type": "int"|"str"|"bool"|"number", "required": bool,
# "min": n, "max": n, "enum": [...]}; only "type" is mandatory. "str_list" is a list of strings and
# "region_list" a list of {"start_s", "end_s"} objects (audio.slice).
ArgSpec = Mapping[str, Mapping[str, object]]


@dataclass(frozen=True)
class Route:
    """One way to serve an operation: a provider, how well it is proven, what must hold."""

    provider: str
    evidence: str
    requires: tuple[str, ...] = ()


@dataclass(frozen=True)
class Operation:
    """A named operation, the MCP tool that serves it and its candidate routes in priority order."""

    name: str
    summary: str
    tool: str
    routes: tuple[Route, ...]
    command: str = ""  # provider command the operation sends, e.g. a bridge command
    args: dict = field(default_factory=dict, hash=False, compare=False)  # name -> spec, see ArgSpec
    # Write operations only (see fl_studio.write_rules): mandatory guards, independent-read rule (None =
    # none derivable), the rules entry the writer executes and the catalogue's native evidence note.
    guards: dict = field(default_factory=dict, hash=False, compare=False)
    verify: dict | None = field(default=None, hash=False, compare=False)
    rules: dict = field(default_factory=dict, hash=False, compare=False)
    native_evidence: str = field(default="", hash=False, compare=False)


class NoRoute(Exception):
    """No route of an operation is usable now; ``unmet`` lists what is missing."""

    def __init__(self, operation: str, unmet: list[str]):
        self.operation = operation
        self.unmet = unmet
        super().__init__(f"no usable route for {operation}: {', '.join(unmet) or 'no routes'}")


OWNER_OFF: Callable[[str], bool] | None = None      # the server sets it: did the owner turn this operation off in the settings window?
TURNED_OFF = "owner:turned_off"
_DECIDED = threading.local()


def owner_off(name: str) -> bool:
    off = getattr(_DECIDED, "off", None) or OWNER_OFF
    return bool(off and off(name))


@contextlib.contextmanager
def owner_decision():
    """What the owner allows is read once for a whole mutation: a pause or a turn-off that comes in the middle stops the next
    operation, never the steps of this one that put solo, playback or a mute back."""
    if getattr(_DECIDED, "off", None) is not None or OWNER_OFF is None:
        yield
        return
    now = getattr(OWNER_OFF, "now", None)
    _DECIDED.off = now() if now else OWNER_OFF
    try:
        yield
    finally:
        _DECIDED.off = None


# ------------------------------------------------------------------ predicates

def _fl_running() -> bool:
    from . import fl_window
    from .providers.render import fl_is_running
    try:
        if fl_window.fl_process_ids():       # a process that is there is proof enough and takes no second to find
            return True
    except OSError:
        pass
    return fl_is_running()                   # "not running" needs the strict check


def _fl_closed() -> bool:
    return not _fl_running()


def _render_backend_importable() -> bool:
    from .providers.render import _load_spr
    return _load_spr() is not None


def _bridge_importable() -> bool:
    from .providers.midi import bridge_importable
    return bridge_importable()


def _fl_executable_found() -> bool:
    from .providers.launcher import find_fl_executable
    return find_fl_executable() is not None


def _loopcloud_catalogue_present() -> bool:
    from .providers.loopcloud import catalogue_present
    return catalogue_present()


def _splice_library_present() -> bool:
    from .providers.splice import catalogue_present
    return catalogue_present()


def _gopher_backend_available() -> bool:
    from .providers.gopher import backend_available
    return backend_available()


def _analysis_backend_importable() -> bool:
    from .providers.analysis import backend_importable
    return backend_importable()


DEFAULT_PREDICATES: dict[str, Callable[[], bool]] = {
    "always": lambda: True,
    "fl_running": _fl_running,
    "fl_closed": _fl_closed,
    "render_backend_importable": _render_backend_importable,
    "fl_executable_found": _fl_executable_found,
    "bridge_importable": _bridge_importable,
    "loopcloud_catalogue_present": _loopcloud_catalogue_present,
    "splice_library_present": _splice_library_present,
    "gopher_backend_available": _gopher_backend_available,
    "analysis_backend_importable": _analysis_backend_importable,
}


def _holds(name: str, predicates: Predicates) -> bool:
    """Evaluate one predicate now; an unknown name or any exception counts as not holding."""
    check = predicates.get(name)
    if check is None:
        return False
    try:
        return bool(check())
    except Exception:  # noqa: BLE001 - a predicate that cannot answer is unmet
        return False


def _unmet(route: Route, predicates: Predicates) -> list[str]:
    return [name for name in route.requires if not _holds(name, predicates)]


# ------------------------------------------------------------------ operations

_NONNEG = {"type": "int", "min": 0}
_TRACK = {"type": "int", "min": 0, "max": 125}  # the bridge addresses 126 mixer tracks
_NO_ARGS: dict = {}

# Plug-in target shared by every plugin.* read (bridge _plugin_target). Cross-field rules stay in
# the bridge: mixer_effect needs track and slot 0..9; channel_generator needs channel,
# use_global_index=true and index_scope="global" (slot, when given, must be -1).
_PLUGIN_TARGET: dict = {
    "target_kind": {"type": "str", "enum": ["mixer_effect", "channel_generator", "legacy"]},
    "track": _TRACK,
    "channel": _NONNEG,
    "slot": {"type": "int", "min": -1, "max": 24},
    "use_global_index": {"type": "bool"},
    "index_scope": {"type": "str", "enum": ["global"]},
}
_ALLOW_MASTER = {"allow_master": {"type": "bool"}}
# FL API modules the bridge script may list (device_UniversalBridge.py API_INVENTORY_MODULES; a test keeps them equal)
API_INVENTORY_MODULES = ("arrangement", "channels", "device", "general", "midi", "mixer",
                         "patterns", "playlist", "plugins", "transport", "ui")

# (scope, bridge command, summary, argument spec)
_STATE_READS: tuple[tuple[str, str, str, dict], ...] = (
    ("connection", "ping", "Bridge handshake: version, session fingerprint, write mode.", _NO_ARGS),
    ("project", "project.info", "Title, tempo, transport state and object counts.", _NO_ARGS),
    ("history", "project.history", "Undo history position and count.", _NO_ARGS),
    ("selection", "arrangement.selection", "Raw playlist selection endpoints (read twice).", _NO_ARGS),
    ("mixer", "mixer.list", "Mixer tracks with slots, optionally only those in use.",
     {"only_used": {"type": "bool"}, "peaks": {"type": "bool"}, "max_tracks": {"type": "int", "min": 1}}),
    ("mixer_track", "mixer.track", "One mixer track: slots, EQ, routes, peaks.",
     {"track": _TRACK | {"required": True}}),
    ("peaks", "mixer.peaks", "One lightweight frame of mixer peaks.",
     {"only_used": {"type": "bool"}, "max_tracks": {"type": "int", "min": 1, "max": 126}}),
    ("channels", "channels.list", "Channel rack with global indices.", {"global_count": {"type": "bool"}}),
    ("channel", "channels.get", "One channel of the rack by global index (fork read; partial result).",
     {"index": {"type": "int", "required": True, "min": 0}}),
    ("patterns", "patterns.list", "Patterns with the current one.", _NO_ARGS),
    ("empty_pattern", "patterns.find_empty", "First default (empty) pattern from a start number.",
     {"start": {"type": "int", "min": 1, "max": 999}}),
    ("playlist", "playlist.list", "Playlist tracks.", _NO_ARGS),
    ("playlist_track", "playlist.get", "One playlist track by 1-based index (fork read; partial result).",
     {"index": {"type": "int", "required": True, "min": 1}}),
    ("sequencer", "sequencer.get", "Step grid of one channel in the current pattern.",
     {"pattern": {"type": "int", "required": True, "min": 1},
      "channel": {"type": "int", "required": True, "min": 0},
      "index_scope": {"type": "str", "required": True, "enum": ["global"]}}),
    ("sequencer_step", "sequencer.step_get", "Parameters of one step (current pattern) and their digest.",
     {"pattern": {"type": "int", "required": True, "min": 1},
      "channel": {"type": "int", "required": True, "min": 0},
      "index_scope": {"type": "str", "required": True, "enum": ["global"]},
      "step_index": {"type": "int", "required": True, "min": 0}}),
    ("plugin_params", "plugin.params", "One page of a plug-in's parameters.",
     _PLUGIN_TARGET | {"limit": {"type": "int", "min": 1, "max": 512}, "offset": _NONNEG,
                       "filter": {"type": "str"}, "skip_padding": {"type": "bool"}}),
    ("plugin_scan", "plugin.scan_params", "Whole real parameter map of a plug-in in one call.",
     _PLUGIN_TARGET | {"start": _NONNEG, "end": _NONNEG,
                       "max_indices": {"type": "int", "min": 1, "max": 8192},
                       "max_results": {"type": "int", "min": 1}}),
    ("preset_count", "plugin.preset_count", "Number of presets of a plug-in.", dict(_PLUGIN_TARGET)),
    ("presets", "plugin.presets", "One page of preset names.",
     _PLUGIN_TARGET | _ALLOW_MASTER | {"start": _NONNEG, "limit": {"type": "int", "min": 1, "max": 256},
                                       "include_current": {"type": "bool"},
                                       "include_empty_names": {"type": "bool"}}),
    ("current_preset", "plugin.current_preset", "Current preset identity of a plug-in.",
     _PLUGIN_TARGET | _ALLOW_MASTER),
    ("pad_map", "plugin.pad_map", "Pad map of a plug-in with explicit unsupported values.",
     _PLUGIN_TARGET | _ALLOW_MASTER),
    ("piano_roll_target", "creative.piano_roll_target",
     "Selected channels, current pattern, Piano Roll visibility.", _NO_ARGS),
    ("shuffle", "channels.main_shuffle", "Channel rack main swing as channels.getShuffle() or, when FL has none, channels.getSwing() reports it: a normalised number 0..1 (raw / 128 in FL 26.1.7); observation_basis names the getter.", _NO_ARGS),
    ("api_candidates", "api.candidates", "Presence of a few FL API names; never calls them.", _NO_ARGS),
    # reads of the maintained bridge fork (docs/VENDORED.md); an older installed script refuses them
    ("api_inventory", "api.inventory", "Sorted public names of one FL API module, paged; never calls them.",
     {"module": {"type": "str", "required": True, "enum": list(API_INVENTORY_MODULES)},
      "offset": _NONNEG, "limit": {"type": "int", "min": 1, "max": 500}}),
    ("markers", "arrangement.markers", "Arrangement marker names and count (no times: FL has no getter).", _NO_ARGS),
    ("channel_swing", "channel.swing_get",
     "One channel's swing mix through its REC event (REC_GetValue only): raw_value in FL's native unit 0..128 (swing = raw / 128, the main-swing scale), rec_offset, channel. Unit not checked against the UI.",
     {"channel": {"type": "int", "required": True, "min": 0},
      "index_scope": {"type": "str", "required": True, "enum": ["global"]}}),
    ("channel_knobs", "channel.knobs",
     "Raw REC values of one channel's FCut, FRes, FType, OfsPan, OfsVol, OfsPitch, OfsFCut, OfsFRes, Vol, Pan, Pitch and getRecEventId(channel, True) (REC_GetValue only, two equal reads).",
     {"channel": {"type": "int", "required": True, "min": 0},
      "index_scope": {"type": "str", "required": True, "enum": ["global"]}}),
    ("shuffle_rec", "general.main_shuffle_rec",
     "Main swing through a REC_MainShuffle read (REC_GetValue only): raw_value in FL's native unit (FLP event 11, 0..128), shuffle_normalized = raw_value / 128 (native_max_assumed 128), plus get_swing from channels.getSwing() as a second observation (schema 1.1). Unit not checked against the UI.",
     _NO_ARGS),
    ("mixer_inputs", "mixer.inputs",
     "Mixer FX slot count and audio input ports (FL 26.2+).",
     _NO_ARGS),
    ("recording_file", "mixer.recording_file",
     "Audio recording filename of one mixer track plus armed and input state (Part 29; not yet proven live).",
     {"track": _TRACK | {"required": True}}),
    ("channel_rec_params", "channel.rec_params",
     "Raw REC values of one channel's PortaTime, GateTime, Crossfade, TimeOfs, SmpOfs and StretchTime (REC_GetValue only, two equal reads; Part 29, not yet proven live).",
     {"channel": {"type": "int", "required": True, "min": 0},
      "index_scope": {"type": "str", "required": True, "enum": ["global"]}}),
    ("channel_live", "channel.live",
     "Notes sounding now on one channel (send note_feedback=true first, then read again while it plays; note_feedback=false ends it), MIDI input port and optional step parameters.",
     {"channel": {"type": "int", "required": True, "min": 0},
      "index_scope": {"type": "str", "required": True, "enum": ["global"]},
      "step": {"type": "int", "min": 0},
      "offset": {"type": "int", "min": 0},
      "start_pos": {"type": "int", "min": 0},
      "pads_stride": {"type": "int", "min": 1, "max": 64},
      "note_feedback": {"type": "bool"}}),
    ("pattern_groups", "patterns.groups",
     "User-defined pattern groups, active group and member pattern numbers (answered live, but no project with groups was tried).",
     _NO_ARGS),
    ("performance", "playlist.performance",
     "Playlist Performance Mode state, live track modes, mute locks and live blocks (answered live with Performance Mode off).",
     {"track": {"type": "int", "min": 1},
      "max_blocks": {"type": "int", "min": 1, "max": 64}}),
    ("event_info", "mixer.event_info",
     "Event name, value, value string and optional linked controller details by event_id or control_id.",
     {"event_id": {"type": "int", "min": 0},
      "control_id": {"type": "int", "min": 0},
      "short_name": {"type": "bool"},
      "include_linked": {"type": "bool"}}),
)

_NATIVE_EVIDENCE_FILE = Path(__file__).resolve().parent / "data" / "native_evidence.json"


def check_native_evidence(overrides: Mapping[str, object], known: set[str]) -> dict[str, dict]:
    """Validate the per-operation native-evidence overrides: every name must be a registered operation."""
    unknown = sorted(set(overrides) - known)
    if unknown:
        raise ValueError(f"native_evidence.json names operations that do not exist: {unknown}")
    for name, entry in overrides.items():
        if not isinstance(entry, dict) or not entry.get("date") or not entry.get("source"):
            raise ValueError(f"native_evidence.json: {name} needs a date and a source")
    return dict(overrides)  # type: ignore[arg-type]


def _load_native_evidence() -> dict[str, dict]:
    if not _NATIVE_EVIDENCE_FILE.is_file():
        return {}
    return json.loads(_NATIVE_EVIDENCE_FILE.read_text(encoding="utf-8"))


_NATIVE = _load_native_evidence()


def _midi_evidence(name: str, default: str) -> str:
    """Evidence of any route: ``native_test`` when native_evidence.json lists the operation (live proof)."""
    return "native_test" if name in _NATIVE else default


_STATE_OPERATIONS = tuple(
    Operation(f"fl.state.{scope}", summary, "fl_state",
              (Route("midi", _midi_evidence(f"fl.state.{scope}", "synthetic_test"), ("fl_running", "bridge_importable")),),
              command=command, args=spec)
    for scope, command, summary, spec in _STATE_READS
)


_SAMPLE_ID = {"type": "int", "required": True}
_LOCAL = {"type": "bool"}
_BPM_TOL = {"type": "number", "min": 0, "max": 50}
_LIMIT = {"type": "int", "min": 1, "max": MAX_LIMIT}

# (action, summary, argument spec); the arguments mirror the Loopcloud catalogue operations
_SAMPLE_ACTIONS: tuple[tuple[str, str, dict], ...] = (
    ("find", "Search the Loopcloud catalogue by name, tags, key, BPM and duration.",
     {"query": {"type": "str"}, "genre": {"type": "str"}, "instrument": {"type": "str"},
      "content_type": {"type": "str"}, "key": {"type": "str"}, "compatible_keys": {"type": "bool"},
      "allow_half_double": {"type": "bool"}, "min_duration_s": {"type": "number", "min": 0},
      "max_duration_s": {"type": "number", "min": 0}, "tags": {"type": "str_list"},
      "bpm": {"type": "number", "min": 20, "max": 400}, "bpm_tolerance": _BPM_TOL,
      "local_only": _LOCAL, "sort_by": {"type": "str", "enum": sorted(SORT_FIELDS)}, "limit": _LIMIT,
      "kind": {"type": "str", "enum": ["audio", "midi", "preset"]}}),
    ("similar", "Samples similar to one sample id, by Loopcloud's own audio analysis.",
     {"id": _SAMPLE_ID, "same_instrument": {"type": "bool"}, "match_bpm": {"type": "bool"},
      "bpm_tolerance": _BPM_TOL, "allow_half_double": {"type": "bool"}, "local_only": _LOCAL, "limit": _LIMIT}),
    ("details", "All catalogue data of one sample id.", {"id": _SAMPLE_ID}),
    ("packs", "Packs that exist in Loopcloud, by name, genre and content (MIDI, Synth Presets, Loops, ...).",
     {"query": {"type": "str"}, "genre": {"type": "str"}, "content_type": {"type": "str"},
      "in_library": {"type": "bool"}, "limit": _LIMIT}),
    ("tags", "Top-level tag categories, or the values under one category.", {"category": {"type": "str"}}),
    ("stats", "Catalogue size and how many samples are available locally.", _NO_ARGS),
)

_SAMPLE_OPERATIONS = tuple(
    Operation(f"samples.{action}", summary, "samples_find",
              (Route("files", "synthetic_test", ("loopcloud_catalogue_present",)),),
              command=action, args=spec)
    for action, summary, spec in _SAMPLE_ACTIONS
) + (
    Operation("samples.splice", "The user's own Splice library on this computer: what the Splice app knows, by name, tags, key, tempo and pack. Offline; to search all of Splice use Splice's own MCP server.",
              "samples_find", (Route("files", "synthetic_test", ("splice_library_present",)),), command="splice",
              args={"query": {"type": "str"}, "genre": {"type": "str"}, "sample_type": {"type": "str"}, "pack": {"type": "str"}, "key": {"type": "str"},
                    "compatible_keys": {"type": "bool"}, "allow_half_double": {"type": "bool"}, "min_duration_s": {"type": "number", "min": 0},
                    "max_duration_s": {"type": "number", "min": 0}, "tags": {"type": "str_list"}, "bpm": {"type": "number", "min": 20, "max": 400},
                    "bpm_tolerance": _BPM_TOL, "local_only": _LOCAL, "limit": _LIMIT, "kind": {"type": "str", "enum": ["audio", "midi", "preset"]}}),
)

_AUDIO_OPERATIONS = (
    Operation("audio.prepare", "Tempo-adjust one fragment of a WAV into a new 24-bit WAV (FFmpeg).",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="prepare",
              args={"source": {"type": "str", "required": True},
                    "source_bpm": {"type": "number", "required": True, "min": 20, "max": 300},
                    "target_bpm": {"type": "number", "required": True, "min": 20, "max": 300},
                    "start_s": {"type": "number", "required": True, "min": 0},
                    "end_s": {"type": "number", "required": True, "min": 0},
                    "fade_in_ms": {"type": "number", "min": 0, "max": 1000},
                    "fade_out_ms": {"type": "number", "min": 0, "max": 1000},
                    "output_dir": {"type": "str"}}),
    Operation("audio.slice", "Cut frame-accurate regions of a WAV into new files.",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="slice",
              args={"source": {"type": "str", "required": True},
                    "regions": {"type": "region_list", "required": True},
                    "fade_in_ms": {"type": "number", "min": 0, "max": 1000},
                    "fade_out_ms": {"type": "number", "min": 0, "max": 1000},
                    "output_dir": {"type": "str"}}),
    Operation("audio.pitch", "Move a recording up or down by semitones; length and tempo stay (FFmpeg). keep: attacks for a voice, drums or single notes; chords (default) for chords and whole mixes.",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="pitch",
              args={"source": {"type": "str", "required": True},
                    "semitones": {"type": "number", "required": True, "min": -24, "max": 24},
                    "keep": {"type": "str", "enum": ["chords", "attacks"]},
                    "start_s": {"type": "number", "min": 0}, "end_s": {"type": "number", "min": 0},
                    "fade_in_ms": {"type": "number", "min": 0, "max": 1000},
                    "fade_out_ms": {"type": "number", "min": 0, "max": 1000},
                    "output_dir": {"type": "str"}}),
    Operation("audio.straighten", "Put a recording whose tempo drifts onto a steady grid, beat by beat; also changes a steady tempo.",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="straighten",
              args={"source": {"type": "str", "required": True},
                    "beats": {"type": "number_list", "required": True, "min": 2, "max": 512},
                    "target_bpm": {"type": "number", "required": True, "min": 20, "max": 300},
                    "beats_per_step": {"type": "number", "min": 0.125, "max": 16},
                    "output_dir": {"type": "str"}}),
    Operation("audio.normalize", "Write a peak-normalised copy of a short WAV (one constant gain).",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="normalize",
              args={"source": {"type": "str", "required": True},
                    "peak_dbfs": {"type": "number", "min": -60, "max": 0},
                    "output_dir": {"type": "str"}}),
    Operation("audio.serum_preset", "A changed copy of a Serum 2 preset: named knobs get new values within the range the presets on this computer use. The source stays; needs Serum 2.",
              "audio_prepare", (Route("files", "native_test", ("always",)),), command="serum_preset",
              args={"source": {"type": "str", "required": True, "min_len": 1}, "name": {"type": "str", "required": True, "min_len": 1, "max_len": 60},
                    "changes": {"type": "object", "required": True}, "description": {"type": "str", "max_len": 200}}),
    Operation("audio.fl_script", "A ready script for the Piano Roll, Edison or VFX Script from a list of templates; without template the list. Written into the workspace, never into FL's folders.",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="fl_script",
              args={"environment": {"type": "str", "enum": ["piano_roll", "edison", "vfx"]}, "template": {"type": "str", "min_len": 1},
                    "params": {"type": "object"}, "output_dir": {"type": "str"}}),
    Operation("audio.pack", "A finished music_run as one folder: 24-bit track, loop, stems, MIDI per part, project and a description.",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="pack",
              args={"run_dir": {"type": "str", "required": True, "min_len": 1}}),
    Operation("audio.ab_pack", "Loudness-matched copies of 2..8 WAVs in random order for a blind comparison.",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="ab_pack",
              args={"sources": {"type": "str_list", "required": True}, "output_dir": {"type": "str"}}),
    Operation("audio.listen", "Record what the running FL plays (its own sound only, no plug-in, no change in FL) and "
              "measure it.", "audio_prepare", (Route("windows_audio", "synthetic_test", ("fl_running",)),), command="listen",
              args={"seconds": {"type": "number", "required": True, "min": 1, "max": 60}, "measure": {"type": "bool"},
                    "output_dir": {"type": "str"}}),
    Operation("audio.separate", "Split a song into stems (vocals and instrumental, or drums, bass, other and vocals) with a model "
              "installed on this computer; runs in the background, never downloads.",
              "audio_prepare", (Route("files", "native_test", ("always",)),), command="separate",
              args={"source": {"type": "str", "required": True}, "split": {"type": "str", "enum": ["vocals", "four"]},
                    "start_s": {"type": "number", "min": 0}, "end_s": {"type": "number", "min": 0},
                    "wait_s": {"type": "number", "min": 0, "max": 50}, "output_dir": {"type": "str"}}),
    Operation("audio.separate_status", "State of a separation started by separate, and its files when done.",
              "audio_prepare", (Route("files", "native_test", ("always",)),), command="separate_status",
              args={"job": {"type": "str", "required": True}, "wait_s": {"type": "number", "min": 0, "max": 50}}),
    Operation("audio.to_wav", "Decode a whole MP3, FLAC, OGG or FL factory sample (Ogg in WAV) into a new 24-bit WAV (max 600 s).",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="to_wav",
              args={"source": {"type": "str", "required": True},
                    "max_seconds": {"type": "number", "min": 1, "max": 600},
                    "output_dir": {"type": "str"}}),
    Operation("audio.reverse", "Write a time-reversed copy of a short WAV (preserves sample rate, channels and subtype; never overwrites).",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="reverse",
              args={"source": {"type": "str", "required": True},
                    "start_s": {"type": "number", "min": 0},
                    "end_s": {"type": "number", "min": 0},
                    "output_dir": {"type": "str"}}),
)


_REQUEST_ID = {"type": "str", "min_len": 1, "max_len": 64}
_NOTE = {"type": "str", "max_len": 500}

# (action, summary, argument spec); the arguments mirror the eight Gopher operations
_GOPHER_ACTIONS: tuple[tuple[str, str, dict], ...] = (
    ("status", "Whether FL runs, the Gopher panel is open and its tool bridge status.", _NO_ARGS),
    ("ask", "Send one message to Gopher and wait for its reply (question mode, or action mode with confirmation).",
     {"message": {"type": "str", "required": True, "min_len": 1, "max_len": 2000},
      "mode": {"type": "str", "enum": ["question", "action"]},
      "confirm_user_requested_change": {"type": "bool"},
      "timeout_s": {"type": "int", "min": 0, "max": 35}}),
    ("reply", "Read (and optionally wait for) the reply to the last message; never resends.",
     {"wait_s": {"type": "int", "min": 0, "max": 35}, "request_id": _REQUEST_ID}),
    ("new_chat", "Start a new Gopher chat; refused while a request is unresolved.", _NO_ARGS),
    ("resolve", "Close the recorded request after the project was checked; undoes nothing in FL.",
     {"request_id": _REQUEST_ID | {"required": True}, "project_checked": {"type": "bool", "required": True},
      "note": _NOTE}),
    ("approve", "Press Gopher's Approve button for the recorded request: only with the owner's policy switch on, "
                "a known prompt, the exact prompt text echoed, the mutation lock; an unknown outcome latches writes.",
     {"request_id": _REQUEST_ID | {"required": True},
      "expected_prompt": {"type": "str", "required": True, "min_len": 1, "max_len": 300},
      "timeout_s": {"type": "int", "min": 0, "max": 35}}),
    ("open_panel", "Open the Gopher panel with Alt+F1 when it is closed (the owner's single desktop-input exception; "
                   "tier A posts the keys to FL's window, tier B focuses FL and uses SendInput; never when open).",
     _NO_ARGS),
    ("deny", "Press Gopher's Deny button for the recorded request (same matching rules; no policy switch).",
     {"request_id": _REQUEST_ID | {"required": True},
      "expected_prompt": {"type": "str", "required": True, "min_len": 1, "max_len": 300},
      "timeout_s": {"type": "int", "min": 0, "max": 35}}),
)

_GOPHER_OPERATIONS = tuple(
    Operation(f"gopher.{action}", summary, "gopher_ask",
              (Route("gopher", _midi_evidence(f"gopher.{action}", "synthetic_test"),
                    ("fl_running", "gopher_backend_available")),),
              command=action, args=spec)
    for action, summary, spec in _GOPHER_ACTIONS
)

_PATH = {"type": "str", "required": True, "min_len": 1}
_MAX_SECONDS = {"type": "number", "min": 1, "max": 3600}
_SHA256 = {"type": "str", "regex": "[a-f0-9]{64}"}

# (name, tool, summary, routes, argument spec): file tools and the ears; every path resolves inside the workspace.
_FILES = (Route("files", "synthetic_test", ("always",)),)
_EARS = (Route("analysis", "synthetic_test", ("analysis_backend_importable",)),)
_FILE_ANALYSIS_OPERATIONS = (
    Operation("audio.bars", "Per-bar RMS, peaks, bands and clipping of a WAV (the music_measure measurement).",
              "audio_analyze", _FILES, command="bars",
              args={"path": _PATH, "bpm": {"type": "number", "required": True, "min": 1, "max": 1000},
                    "bars": {"type": "int", "required": True, "min": 1}}),
    Operation("audio.loudness", "Integrated LUFS, true peak, loudness range, spectrum and dynamics of one file.",
              "audio_analyze", _EARS, command="loudness",
              args={"path": _PATH, "include_pitch": {"type": "bool"}, "max_seconds": _MAX_SECONDS}),
    Operation("audio.compare", "Compare a candidate render with a reference after alignment and loudness matching.",
              "audio_analyze", _EARS, command="compare",
              args={"reference": _PATH, "candidate": _PATH, "max_seconds": _MAX_SECONDS}),
    Operation("audio.masking", "Spectral overlap and level margins between two synchronised renders.",
              "audio_analyze", _EARS, command="masking",
              args={"a": _PATH, "b": _PATH, "max_seconds": _MAX_SECONDS}),
    Operation("audio.tempo_key", "Estimated tempo (raw and folded into a working range, octave ambiguity flagged) and "
              "global key of one file (estimates, not facts).",
              "audio_analyze", _EARS, command="tempo_key",
              args={"path": _PATH, "max_seconds": _MAX_SECONDS, "tempo_range": {"type": "list", "min": 2, "max": 2},
                    "expected_bpm": {"type": "number", "min": 20, "max": 300}}),
    Operation("audio.beat_grid", "Estimate tempo, beat phase, first downbeat (null when uncertain) and bar grid "
              "(quarter-note beats; read-only).",
              "audio_analyze", _EARS, command="beat_grid",
              args={"path": _PATH, "expected_bpm": {"type": "number", "min": 20, "max": 300},
                    "tempo_range": {"type": "list", "min": 2, "max": 2},
                    "beats_per_bar": {"type": "int", "min": 1, "max": 16},
                    "max_seconds": {"type": "number", "min": 1, "max": 600},
                    "include_beats": {"type": "bool"}, "engine": {"type": "str", "enum": ["auto", "basic", "model"]}}),
    Operation("audio.transcribe_mono", "Transcribe one monophonic stem (bass/lead/auto) into notes with raw "
              "seconds, optional quantized quarter-note beats, per-note confidence and full-mix/polyphony screening.",
              "audio_analyze", _EARS, command="transcribe_mono",
              args={"path": _PATH, "role": {"type": "str", "enum": ["auto", "bass", "lead"]},
                    "bpm": {"type": "number", "min": 10, "max": 522},
                    "first_downbeat_s": {"type": "number", "min": 0},
                    "quantize_grid_beats": {"type": "number", "min": 0.03125, "max": 4},
                    "minimum_note_seconds": {"type": "number", "min": 0.03, "max": 2},
                    "fmin_hz": {"type": "number", "min": 20, "max": 3999},
                    "fmax_hz": {"type": "number", "min": 26, "max": 4000},
                    "max_seconds": {"type": "number", "min": 1, "max": 600},
                    "allow_full_mix": {"type": "bool"}}),
    Operation("audio.transcribe_drums", "Detect drum hit onsets in kick / snare_clap / hat / uncertain classes "
              "(simultaneous hits allowed; unmatched hits stay uncertain with key null; read-only).",
              "audio_analyze", _EARS, command="transcribe_drums",
              args={"path": _PATH, "role": {"type": "str", "enum": ["kit", "kick", "snare_clap", "hat"]},
                    "bpm": {"type": "number", "min": 10, "max": 522},
                    "first_downbeat_s": {"type": "number", "min": 0},
                    "quantize_grid_beats": {"type": "number", "min": 0.03125, "max": 4},
                    "minimum_gap_s": {"type": "number", "min": 0.02, "max": 0.5},
                    "max_seconds": {"type": "number", "min": 1, "max": 600},
                    "allow_full_mix": {"type": "bool"}}),
    Operation("audio.transcribe_chords", "Estimate one chord label per bar or half-bar from 12-bin chroma "
              "(null when silent, weak or ambiguous; not full polyphonic transcription; read-only).",
              "audio_analyze", _EARS, command="transcribe_chords",
              args={"path": _PATH, "bpm": {"type": "number", "min": 10, "max": 522},
                    "first_downbeat_s": {"type": "number", "min": 0},
                    "step_beats": {"type": "int", "enum": [2, 4]},
                    "beats_per_bar": {"type": "int", "min": 1, "max": 16},
                    "voicing_octave": {"type": "int", "min": 2, "max": 6},
                    "max_seconds": {"type": "number", "min": 1, "max": 600},
                    "allow_full_mix": {"type": "bool"}, "engine": {"type": "str", "enum": ["auto", "basic", "model"]}}),
    Operation("audio.stem_plan", "Build a read-only multi-stem note plan ready for midi write (no overlaps, "
              "no negative starts, uncertain omitted by default) and fl_edit_project (dry_run=true).",
              "audio_analyze", _EARS, command="stem_plan",
              args={"stems": {"type": "list", "required": True, "min": 1, "max": 16},
                    "bpm": {"type": "number", "min": 10, "max": 522},
                    "grid_path": {"type": "str", "min_len": 1},
                    "first_downbeat_s": {"type": "number", "min": 0},
                    "quantize_grid_beats": {"type": "number", "min": 0.03125, "max": 4},
                    "beats_per_bar": {"type": "int", "min": 1, "max": 16},
                    "include_uncertain": {"type": "bool"},
                    "project_flp": {"type": "str", "min_len": 1},
                    "max_seconds": {"type": "number", "min": 1, "max": 300}}),
    Operation("flp.inspect", "Summary of an FLP: tempo, PPQ, channel_groups, channels (group_index/group_name, layer_children for Layer channels, non-default envelopes_raw, or all with include_envelopes), patterns with name, note count and clip count, playlist clips, markers (ticks, time_s, bar, name, type), optional mixer inserts/FX summary (include_mixer).",
              "flp", _FILES, command="inspect", args={"path": _PATH, "include_mixer": {"type": "bool"}, "include_envelopes": {"type": "bool"}}),
    Operation("flp.notes", "Read the notes of a saved FLP, grouped by pattern and channel, in the units flp build and "
              "fl_edit_project take; filtered and paged.", "flp", _FILES, command="notes",
              args={"path": _PATH, "pattern": {"type": "int", "min": 1, "max": 999},
                    "channel": {"type": "int", "min": 0}, "from_beat": {"type": "number", "min": 0},
                    "to_beat": {"type": "number", "min": 0}, "key_min": {"type": "int", "min": 0, "max": 131},
                    "key_max": {"type": "int", "min": 0, "max": 131}, "offset": {"type": "int", "min": 0},
                    "limit": {"type": "int", "min": 1, "max": 5000}}),
    Operation("flp.verify", "Compare two saved FLPs semantically (notes, clips, channels, plug-in state).",
              "flp", _FILES, command="verify",
              args={"expected_flp": _PATH, "actual_flp": _PATH, "expected_sha256": _SHA256,
                    "actual_sha256": _SHA256, "require_opaque_equal": {"type": "bool"},
                    "ignore_elapsed_time": {"type": "bool"}}),
    Operation("flp.build", "Build an FLP from an arrangement plan; dry run by default, never overwrites.",
              "flp", _FILES, command="build",
              args={"plan": {"type": "object", "required": True}, "dry_run": {"type": "bool"}}),
    Operation("flp.scan_template", "Read-only scan of a saved FLP: a draft MusicPlan template descriptor plus a report "
              "(roles, why, blockers); writes nothing.",
              "flp", _FILES, command="scan_template", args={"flp": _PATH}),
    Operation("flp.list_donor_channels", "Read-only list of the sampler and plug-in generator channels of an FLP that a "
              "plan's donor_channels / MusicPlan 1.3 instruments can clone (index, name, type, plug-in, sample "
              "existence, insert, usable + reason, sha256 for the reference); writes nothing.",
              "flp", _FILES, command="list_donor_channels", args={"flp": _PATH}),
    Operation("flp.save_template", "Save a scanned FLP as templates/<id>.template.json after a dry-run build of a "
              "generated one-bar plan per role; never overwrites.",
              "flp", _FILES, command="save_template",
              args={"flp": _PATH, "id": {"type": "str", "required": True, "min_len": 1, "max_len": 40,
                                         "regex": "[a-z0-9][a-z0-9-]*",
                                         "error_code": "INVALID_TEMPLATE_ID"},
                    "roles": {"type": "object"}}),
    Operation("flp.starter_template", "Make a first project and its MusicPlan template out of FL Studio's own factory samples and plug-in "
              "presets: kick, clap, hat, open-hat, bass, stabs, pad, lead with mixer chains. For a user without a project of their own; "
              "never overwrites.",
              "flp", _FILES, command="starter_template",
              args={"id": {"type": "str", "required": True, "min_len": 1, "max_len": 40, "regex": "[a-z0-9][a-z0-9-]*",
                           "error_code": "INVALID_TEMPLATE_ID"},
                    "bpm": {"type": "number", "min": 20, "max": 300}, "sounds": {"type": "object"}}),
    Operation("plan.preflight", "Check declared source tempo, files and vocal anchors before arranging.",
              "plan_check", _FILES, command="preflight",
              args={"target_bpm": {"type": "number", "required": True, "min": 20, "max": 300},
                    "assets": {"type": "list", "required": True, "min": 1, "max": 128}}),
    Operation("plan.harmony", "Flag sustained non-chord tones of declared notes against timed chords.",
              "plan_check", _FILES, command="harmony",
              args={"notes": {"type": "list", "required": True, "min": 1, "max": 20000},
                    "chords": {"type": "list", "required": True, "min": 1, "max": 2000}}),
    Operation("plan.chords", "Chord names to smooth voicings and a calm bass, how far the voices move, and what could come next in the key.",
              "plan_check", _FILES, command="chords",
              args={"chords": {"type": "list", "required": True, "min": 1, "max": 64}, "key": {"type": "object"},
                    "center": {"type": "int", "min": 48, "max": 84}, "suggest": {"type": "bool"},
                    "style": {"type": "str", "enum": ["pad", "keys", "broken"]}, "beats_per_chord": {"type": "number", "min": 1, "max": 16}}),
    Operation("plan.reference", "Compare a MusicPlan with what the user wants to hear (a recording, an accepted loop, a genre, or what they said): tempo, drums, bass, "
              "too many parts at once. Advice before anybody listens.",
              "plan_check", _FILES, command="reference",
              args={"plan": {"type": "object", "required": True}, "reference": {"type": "object"}}),
    Operation("plan.structure", "Bar-level structure of a WAV: sections, energy, label hypotheses.",
              "plan_check", _FILES, command="structure",
              args={"path": _PATH, "bpm": {"type": "number", "required": True, "min": 20, "max": 300},
                    "first_downbeat_s": {"type": "number", "min": 0}, "beats_per_bar": {"type": "int", "min": 1, "max": 16},
                    "phrase_bars": {"type": "int", "enum": [4, 8, 16]}, "change_db": {"type": "number", "min": 0.1},
                    "max_seconds": _MAX_SECONDS, "include_bars": {"type": "bool"}}),
)

# Write operations (guarded writes over the MIDI bridge), generated from the catalogue and write_rules.json.
_WRITE_OPERATIONS = tuple(
    Operation(entry["name"], entry["summary"], entry["tool"],
              (Route("midi", _midi_evidence(entry["name"], entry["evidence"]), ("fl_running", "bridge_importable")),),
              command=entry["command"], args=entry["args"], guards=entry["guards"], verify=entry["verify"],
              rules=entry["rules"], native_evidence=entry["native_evidence"])
    for entry in write_rules.load()
)


# fl_open_project: hands an FLP to FL by starting FL's own executable with the file (no desktop input).
# fl_running / fl_closed are decided inside the tool, not as route predicates.
_PROJECT_OPERATIONS = (
    Operation("project.render", "Render a saved FLP of the workspace to WAV (FL closed) and measure it, optionally "
              "against a reference WAV or with stems (1..16 mixer-insert groups rendered sequentially by disconnecting "
              "non-selected audio sends, checked with a sum/null test; master_effects defaults to false with stems).",
              "project_render",
              (Route("files+render", "synthetic_test", ("fl_closed", "render_backend_importable")),), command="render",
              args={"path": {"type": "str", "required": True, "min_len": 1},
                    "bpm": {"type": "number", "min": 10, "max": 999}, "bars": {"type": "int", "min": 1, "max": 2000},
                    "reference": {"type": "str", "min_len": 1},
                    "stems": {"type": "list", "min": 1, "max": 16},
                    "master_effects": {"type": "bool"}}),
    Operation("fl.project.open", "Open a saved FLP in FL: starts the FL executable with the file (a running FL is "
              "expected to take it over); refuses unless the live project is clean and idle.",
              "fl_open_project", (Route("process", _midi_evidence("fl.project.open", "synthetic_test"), ("fl_executable_found",)),),
              command="open",
              args={"path": {"type": "str", "required": True, "min_len": 1},
                    "session_fingerprint": {"type": "str"}, "allow_start": {"type": "bool"}}),
    Operation("fl.project.edit_notes", "Notes (inline or from MIDI), names (event 193), per-channel edits in multi-channel patterns and playlist clips in the OPEN project without the Piano Roll: save a "
              "new version, edit that file offline with the FLP builder, open the edited file (docs/EDIT-LOOP.md). "
              "Needs write mode ON (saving); the load switches it off. args: project_flp (the open file), patterns "
              "[{id, channel_name, notes | midi, transpose?, replace_pattern?, name?, channel_only?}], clips [{pattern, track, bar_start, bars}], "
              "replace_playlist, dry_run (default true); also clear_patterns, delete_patterns, delete_channels (with remove_from_layer for Layer children; surviving Layers renumbered), channel_groups (add/rename/assign; no delete; reserved names refused), layer_create (clone a Layer donor, strip donor children, set name/group/children), layer_children (add/remove/set Layer event 94 children; refuses self/duplicates and a Layer as a child: FL drops it), channel_levels, channel_params (filter cutoff and resonance, raw 0..256), channel_envelopes (pan/volume/cutoff/resonance/pitch envelope & LFO of a sampler channel, raw), channel_samples, channel_sampler (reverse, normalize, start, length, stretching, pitch, glide), mixer_levels, mixer_slots (mix_raw 0..12800, no enabled), mixer_params (volume_raw 0..16000, pan_raw, stereo_separation_raw, eq gain_raw/freq_raw with expected_before), mixer_sends (enabled, level_raw 0..16000), mixer_fx_chains (allow_wrappers default false, same machine + local binary), mixer_fx_slots (remove/move/add, also straight from a preset), mixer_names (name an insert), mix_setup (ready-made: "
              "drum/vocal/music/bass bus, vocal/bass/kick/lead effect chain, reverb/delay send), "
              "instruments (a synth preset from the presets tool, or a channel of a donor FLP), channel_presets (another preset of the same plug-in), automation + automation_lane (mixer volume), automation_clips (new points for existing automation clips), new_automation_clips (create new type-5 clips linked via event 227), audio_clips (WAV files as audio clips on the playlist), markers (add/rename/move/delete normal arrangement markers; add_time_signature).",
              "fl_edit_project", (Route("midi+files+process", _midi_evidence("fl.project.edit_notes", "synthetic_test"),
                                        ("fl_running", "bridge_importable", "fl_executable_found")),),
              command="edit",
              args={"project_flp": {"type": "str", "required": True, "min_len": 1},
                    "patterns": {"type": "list", "max": 32}, "clips": {"type": "list", "max": 2048},
                    "clear_patterns": {"type": "list", "max": 32},
                    "delete_patterns": {"type": "list", "max": 32},
                    "delete_channels": {"type": "list", "max": 32},
                    "channel_groups": {"type": "list", "max": 64},
                    "layer_create": {"type": "list", "max": 16},
                    "layer_children": {"type": "list", "max": 64},
                    "channel_levels": {"type": "list", "max": 64}, "channel_samples": {"type": "list", "max": 64},
                    "channel_presets": {"type": "list", "max": 64}, "channel_sampler": {"type": "list", "max": 64},
                    "mixer_levels": {"type": "list", "max": 64}, "mixer_slots": {"type": "list", "max": 64},
                    "mixer_params": {"type": "list", "max": 64}, "channel_params": {"type": "list", "max": 64},
                    "channel_envelopes": {"type": "list", "max": 64}, "mixer_sends": {"type": "list", "max": 64}, "mixer_names": {"type": "list", "max": 64}, "mixer_inputs": {"type": "list", "max": 64}, "playlist_tracks": {"type": "list", "max": 64}, "mix_setup": {"type": "list", "min": 1, "max": 8},
                    "mixer_fx_chains": {"type": "list", "max": 16},
                    "mixer_fx_slots": {"type": "list", "max": 32},
                    "instruments": {"type": "list", "max": 16},
                    "automation": {"type": "list", "max": 16}, "automation_lane": {"type": "object"},
                    "automation_clips": {"type": "list", "max": 32},
                    "new_automation_clips": {"type": "list", "max": 16},
                    "audio_clips": {"type": "list", "max": 32},
                    "markers": {"type": "list", "max": 64}, "allow_reload": {"type": "bool"},
                    "tempo_bpm": {"type": "number", "min": 10, "max": 522},
                    "replace_playlist": {"type": "bool"}, "dry_run": {"type": "bool"}}),
)

# Batched writes: fl_apply runs writes of other tools one at a time (fl_studio.batch); no write of its own.
_BATCH_OPERATIONS = (
    Operation("fl.batch.apply", "Up to 32 writes of fl_set / fl_patterns / fl_transport in order, each through the "
              "write guard; the list is validated first and it stops at the first step that is not applied and "
              "verified. args: steps [{operation, args, expected_before?}], session_fingerprint, allow_unverifiable.",
              "fl_apply", (Route("midi", _midi_evidence("fl.batch.apply", "synthetic_test"),
                                 ("fl_running", "bridge_importable")),), command="apply",
              args={"steps": {"type": "list", "required": True, "min": 1, "max": 32},
                    "session_fingerprint": {"type": "str", "required": True},
                    "allow_unverifiable": {"type": "bool"}}),
)

# Composite writes: several guarded writes behind one fl_set operation name (fl_studio.composite).
_COMPOSITE_OPERATIONS = (
    Operation("fl.composite.channel.solo_safe",
              "channel.solo that remembers every channel's mute/solo state and restores it on un-solo "
              "(raw channel.set_solo does not). args: channel, soloed.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.channel.solo_safe", "synthetic_test"),
                    ("fl_running", "bridge_importable")),),
              command="channel.solo_safe",
              args={"channel": {"type": "int", "required": True, "min": 0},
                    "soloed": {"type": "bool", "required": True}}),
    Operation("fl.composite.automation.record",
              "Record automation values of one mixer control while FL plays (the order proven live 2026-11-15: "
              "precount off, play, record on, values, record off, stop, precount restored). Needs FL stopped and "
              "safe_to_edit; expected_before {value} of the control; session_fingerprint. args: target_kind "
              "(mixer), target_index (1..126), property (volume/pan/stereo_separation), values [{value_normalized "
              "0..1, wait_s 0..10: pause before the value}], restore_initial (the live value is never written back; "
              "the receipt says what the project contains). Only a saved file shows the events.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.automation.record", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="automation.record",
              args={"target_kind": {"type": "str", "required": True, "enum": ["mixer"]},
                    "target_index": {"type": "int", "required": True, "min": 1, "max": 126},
                    "property": {"type": "str", "required": True, "enum": ["volume", "pan", "stereo_separation"]},
                    "values": {"type": "list", "required": True, "min": 1, "max": 16},
                    "restore_initial": {"type": "bool"}}),
    Operation("fl.composite.master.loudness",
              "Bring the open project to a loudness by listening: plays one passage, records FL's sound, measures LUFS and "
              "true peak, moves input and output gain of the maximizer on the Master (FL's Emphasizer) and plays the same "
              "passage again, up to max_steps times. Stops FL, puts both controls back when the result is not better or over "
              "the ceiling, or when keep is false. max_gain_db (default 9) caps the input gain. Needs FL stopped; expected_before {target_fingerprint} of the "
              "maximizer. Several minutes. The project is not saved.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.master.loudness", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="master.loudness",
              args={"slot": {"type": "int", "required": True, "min": 0, "max": 24},
                    "position": {"type": "number", "required": True, "min": 0.0, "max": 1.0},
                    "target_lufs": {"type": "number", "required": True, "min": -24.0, "max": -5.0},
                    "ceiling_dbtp": {"type": "number", "min": -6.0, "max": 0.0},
                    "seconds": {"type": "number", "min": 4.0, "max": 30.0},
                    "max_steps": {"type": "int", "min": 1, "max": 5},
                    "max_gain_db": {"type": "number", "min": 0.0, "max": 12.0},
                    "keep": {"type": "bool"}}),
    Operation("fl.composite.master.tone",
              "Nudge Master Fruity Parametric EQ 2 band gains toward a reference WAV's tonal balance by listening: "
              "plays one passage, measures 7-band shape (loudness-invariant), adjusts only band gains (never "
              "frequency/width), plays again up to max_steps. Refuses EQ placed after a maximizer; warns when no "
              "maximizer follows. Restores best or original gains; each measured band uses the EQ band that acts "
              "there now (live frequency and type). Expected_before {target_fingerprint}. A measurement is not an audition; matching "
              "balance does not make a track sound good.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.master.tone", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="master.tone",
              args={"reference": {"type": "str", "required": True, "min_len": 1},
                    "reference_start_s": {"type": "number", "min": 0.0},
                    "slot": {"type": "int", "required": True, "min": 0, "max": 24},
                    "position": {"type": "number", "required": True, "min": 0.0, "max": 1.0},
                    "seconds": {"type": "number", "min": 4.0, "max": 30.0},
                    "max_change_db": {"type": "number", "min": 0.0, "max": 6.0},
                    "max_steps": {"type": "int", "min": 1, "max": 4},
                    "keep": {"type": "bool"}}),
    Operation("fl.composite.channel.listen",
              "Hear one channel alone: solo it, play a passage, record and measure FL's own sound, stop, put every mute "
              "back. Heard through its mixer insert and the Master. FL must be stopped; expected_before "
              "{channel_fingerprint}; a minute or more. The song position stays at the passage.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.channel.listen", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="channel.listen",
              args={"channel": {"type": "int", "required": True, "min": 0},
                    "position": {"type": "number", "required": True, "min": 0.0, "max": 1.0},
                    "seconds": {"type": "number", "min": 4.0, "max": 30.0}}),
    Operation("fl.composite.notes.record",
              "Record MIDI notes into an empty pattern through the bridge MIDI port; FL waits for the first note (it must be at beat 0), so the take starts at the pattern start; restores transport and sends Note Off on error. Verified via fl_save_version + flp notes. Needs FL stopped and expected_before.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.notes.record", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="notes.record",
              args={"channel": {"type": "int", "required": True, "min": 0},
                    "pattern": {"type": "int", "required": True, "min": 1, "max": 999},
                    "notes": {"type": "list", "required": True, "min": 1, "max": 128},
                    "midi_channel": {"type": "int", "min": 0, "max": 15},
                    "allow_nonempty": {"type": "bool"}}),
    Operation("fl.composite.notes.edit",
              "Read, add, change and delete notes of the open project in place, without loading it again. Runs a Piano Roll script of its own from FL's Tools menu, by messages to FL's window only; off until the owner's switch is on. dry_run (default true) changes no notes and returns them with notes_digest; the edit is read back from FL.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.notes.edit", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="notes.edit",
              args={"channel": {"type": "int", "required": True, "min": 0},
                    "pattern": {"type": "int", "required": True, "min": 1, "max": 999},
                    "add": {"type": "list", "max": 512},
                    "change": {"type": "list", "max": 512},
                    "delete": {"type": "list", "max": 512},
                    "clear": {"type": "bool"},
                    "dry_run": {"type": "bool"}}),
    Operation("fl.composite.plugin.add",
              "Put an effect or an instrument (FL's own, VST or CLAP, with a preset) into the open project without loading it again. preset is an id from the presets tool, also a sound of Loopcloud Play or a kit of Loopcloud Drum on this disk (loopcloud_play/<name>, loopcloud_drum/<name>). An effect goes into the next free slot of the mixer track, an instrument into a new channel routed to the track. Read back from FL; FL stopped; names do not prove sound.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.plugin.add", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="plugin.add",
              args={"preset": {"type": "str", "required": True}, "track": {"type": "int", "required": True, "min": 0, "max": 501}}),
    Operation("fl.composite.sample.add",
              "Put a WAV sample into the open project as a new Sampler channel, routed to a mixer track, without loading the project again. sample is a path or loopcloud:<id> (samples_find). fit true stretches a loop to the project's tempo (source_bpm when the catalogue does not know it), key or semitones moves its pitch; both work on a new copy in the workspace. The channel's name, type and routing are read back from FL; the sample path itself is visible only in a saved file. FL stopped.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.sample.add", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="sample.add",
              args={"sample": {"type": "str", "required": True}, "track": {"type": "int", "required": True, "min": 0, "max": 501},
                    "name": {"type": "str"}, "fit": {"type": "bool"}, "source_bpm": {"type": "number", "min": 20, "max": 300},
                    "key": {"type": "str", "min_len": 1}, "source_key": {"type": "str", "min_len": 1},
                    "semitones": {"type": "int", "min": -24, "max": 24}, "keep": {"type": "str", "enum": ["chords", "attacks"]}}),
    Operation("fl.composite.playlist.clips",
              "Place, repeat or remove pattern clips on the Playlist of the open project without loading it again; bars count from 1. action add {pattern, bar, times?, bars?}: a clip on a track FL chooses, times of them every bars bars, only where the pattern plays nowhere before. action copy {bar, bars, to_bar, times?}: every clip in these bars, on the same tracks, times in a row. action clear {bar, bars}. copy and clear need FL's window in front. whole true takes clips that reach over the edge. project_flp is the open file, without unsaved changes; the result is read back from a new saved version. FL stopped.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.playlist.clips", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="playlist.clips",
              args={"action": {"type": "str", "required": True, "enum": ["add", "copy", "clear"]}, "project_flp": {"type": "str", "required": True, "min_len": 5},
                    "pattern": {"type": "int", "min": 1, "max": 999}, "bar": {"type": "int", "required": True, "min": 1, "max": 9999},
                    "bars": {"type": "int", "min": 1, "max": 999}, "to_bar": {"type": "int", "min": 1, "max": 9999},
                    "times": {"type": "int", "min": 1, "max": 64}, "whole": {"type": "bool"}}),
    Operation("fl.composite.sidechain.add",
              "Let one mixer track duck under another in the open project (bass under the kick): sends the source to the track at level 0 and puts a Fruity Limiter compressor, keyed by that send, into its next free slot. FL stopped.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.sidechain.add", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="sidechain.add",
              args={"source": {"type": "int", "required": True, "min": 1, "max": 501}, "track": {"type": "int", "required": True, "min": 1, "max": 501},
                    "strength": {"type": "str", "enum": ["light", "strong"]}}),
    Operation("fl.composite.song.check",
              "Play the open project in Song mode, record FL's output in real time (streamed to disk, up to 10 min), "
              "and report mastering diagnostics (LUFS, true peak, LRA, loudest moment, silence/gaps, clipping, "
              "low-end mono compatibility, per-section breakdown by markers or fixed bars, and weak places). "
              "Changes nothing in the project; stops playback and puts song position back. A measurement is not an audition.",
              "fl_set", (Route("midi", _midi_evidence("fl.composite.song.check", "synthetic_test"),
                               ("fl_running", "bridge_importable")),),
              command="song.check",
              args={"from_bar": {"type": "int", "min": 1},
                    "to_bar": {"type": "int", "min": 1},
                    "section_bars": {"type": "int", "min": 1, "max": 64},
                    "project_flp": {"type": "str", "min_len": 1},
                    "markers": {"type": "list", "max": 256}}),
)


_BANK_STATUS = ["untested", "keep", "reject", "maybe"]
_BANK_ID = {"type": "str", "required": True, "min_len": 1, "max_len": 60}
# Sound bank (docs/SOUND-BANK.md): list / get / pick read sounds/bank.json, verdict writes ONLY the owner's words
# there, audition renders previews under projects/_bank/ with FL closed.
_BANK_OPERATIONS = (
    Operation("bank.list", "List sound-bank entries (compact rows), filtered by role, kind and verdict status.",
              "sound_bank", (Route("files", "synthetic_test", ("always",)),), command="list",
              args={"role": {"type": "str"}, "kind": {"type": "str", "enum": ["drum", "pitched"]},
                    "status": {"type": "str", "enum": _BANK_STATUS}, "limit": {"type": "int", "min": 1, "max": 200}}),
    Operation("bank.get", "One sound-bank entry in full: source, caveats, auditions with measurements, verdict, history.",
              "sound_bank", (Route("files", "synthetic_test", ("always",)),), command="get",
              args={"id": _BANK_ID}),
    Operation("bank.audition", "Render the sounds with their test phrase through the template (FL closed), write "
              "level-matched previews and the listening sheet under projects/_bank/.",
              "sound_bank", (Route("files+render", "synthetic_test", ("fl_closed", "render_backend_importable")),),
              command="audition", args={"ids": {"type": "str_list", "required": True}}),
    Operation("bank.verdict", "Record the OWNER's verdict (keep, reject, maybe) with his words; a model may only "
              "write down what the owner said after listening.",
              "sound_bank", (Route("files", "synthetic_test", ("always",)),), command="verdict",
              args={"id": _BANK_ID, "status": {"type": "str", "required": True, "enum": ["keep", "reject", "maybe"]},
                    "decided_by": {"type": "str", "required": True, "enum": ["owner"],
                                   "error_code": "VERDICT_NEEDS_OWNER"},
                    "roles": {"type": "str_list"}, "note": {"type": "str", "max_len": 1000},
                    "quote": {"type": "str", "max_len": 1000}}),
    Operation("pads.list", "The pads and mixer setups of the settings window, with the track names each pad needs.",
              "pads", (Route("files", "synthetic_test", ("always",)),), command="list"),
    Operation("pads.make", "Make a pad for the user: a name and up to 32 steps; it appears in the open settings window by itself.",
              "pads", (Route("files", "synthetic_test", ("always",)),), command="make",
              args={"name": {"type": "str", "required": True, "min_len": 1, "max_len": 40}, "steps": {"type": "list", "required": True, "min": 1, "max": 32},
                    "replace": {"type": "bool"}}),
    Operation("pads.make_setup", "Keep a chain of effects under a name: from a mixer track (0 = Master) of a saved project, or of effect presets.",
              "pads", (Route("files", "synthetic_test", ("always",)),), command="make_setup",
              args={"name": {"type": "str", "required": True, "min_len": 1, "max_len": 40}, "way": {"type": "str", "required": True, "enum": ["tracks", "bus", "send"]},
                    "project": {"type": "str", "min_len": 1, "max_len": 260}, "track": {"type": "int", "min": 0, "max": 125}, "effects": {"type": "list", "min": 1, "max": 10}}),
    Operation("pads.delete", "Take away one of the user's own pads or setups, only when they ask for it by name; the file goes to projects/setups/deleted.",
              "pads", (Route("files", "synthetic_test", ("always",)),), command="delete",
              args={"name": {"type": "str", "min_len": 1, "max_len": 60}, "setup": {"type": "str", "min_len": 1, "max_len": 80}}),
    Operation("pads.press", "Press a pad in the open project, step by step, each with its own guards; ends at the first step that is not done. The user must have asked.",
              "pads", (Route("midi", "synthetic_test", ("fl_running", "bridge_importable")),), command="press",
              args={"name": {"type": "str", "required": True, "min_len": 1, "max_len": 60}, "session_fingerprint": {"type": "str", "required": True, "min_len": 1, "max_len": 200},
                    "tracks": {"type": "object"}, "skip": {"type": "str_list"}, "groups": {"type": "object"}, "effects": {"type": "bool"},
                    "bar": {"type": "int", "min": 1, "max": 9999}}),
    Operation("settings.list", "The ordinary settings of this program an assistant may change, with their values, and which ones only the user changes.",
              "settings", (Route("files", "synthetic_test", ("always",)),), command="list"),
    Operation("settings.set", "Change one ordinary setting when the user asked: language of the window, folders to search, MIDI library. Never a permission.",
              "settings", (Route("files", "synthetic_test", ("always",)),), command="set",
              args={"name": {"type": "str", "required": True, "min_len": 1, "max_len": 60}, "value": {"type": "str", "max_len": 2000}}),
    Operation("bank.trial", "Render 2 or 3 short plans that differ in one thing with their real sounds (FL closed), level them and mix their order, for the user to choose A, B, C or none.",
              "sound_bank", (Route("files+render", "synthetic_test", ("fl_closed", "render_backend_importable")),), command="trial",
              args={"plans": {"type": "list", "required": True, "min": 2, "max": 3}, "reference": {"type": "object"}, "genre": {"type": "str", "min_len": 1, "max_len": 40},
                    "several_differences": {"type": "bool"}}),
    Operation("bank.answer", "Remember what the user said after a trial (choice) or about another rendered loop (run, verdict), with their words.",
              "sound_bank", (Route("files", "synthetic_test", ("always",)),), command="answer",
              args={"trial": {"type": "str", "min_len": 1, "max_len": 81}, "choice": {"type": "str", "min_len": 1, "max_len": 10},
                    "run": {"type": "str", "min_len": 1, "max_len": 260}, "verdict": {"type": "str", "enum": ["keep", "reject"]},
                    "words": {"type": "str", "required": True, "min_len": 1, "max_len": 1000}, "genre": {"type": "str", "min_len": 1, "max_len": 40},
                    "decided_by": {"type": "str", "required": True, "enum": ["owner"], "error_code": "VERDICT_NEEDS_OWNER"}}),
    Operation("bank.examples", "Loops the user kept (with their first bars) and rejected, with their words: to read before writing a new one.",
              "sound_bank", (Route("files", "synthetic_test", ("always",)),), command="examples",
              args={"genre": {"type": "str", "min_len": 1, "max_len": 40}, "limit": {"type": "int", "min": 1, "max": 10}}),
    Operation("bank.pick", "Sounds for a role: the owner's keepers first, then maybes; untested only on request.",
              "sound_bank", (Route("files", "synthetic_test", ("always",)),), command="pick",
              args={"role": {"type": "str", "required": True, "min_len": 1, "max_len": 32},
                    "include_untested": {"type": "bool"}, "limit": {"type": "int", "min": 1, "max": 200}}),
)


_MIDI_OPERATIONS = (
    Operation("midi.inspect", "Inspect a Standard MIDI File inside the workspace: tracks, tempo, meter, key signatures, note ranges and warnings.",
              "midi", (Route("files", "synthetic_test", ("always",)),), command="inspect",
              args={"path": {"type": "str", "required": True, "min_len": 1}}),
    Operation("midi.read", "Read paginated notes from a Standard MIDI File inside the workspace in beat units.",
              "midi", (Route("files", "synthetic_test", ("always",)),), command="read",
              args={"path": {"type": "str", "required": True, "min_len": 1},
                    "track": {"type": "int", "min": 0},
                    "midi_channel": {"type": "int", "min": 0, "max": 15},
                    "from_beat": {"type": "number", "min": 0},
                    "to_beat": {"type": "number", "min": 0},
                    "offset": {"type": "int", "min": 0},
                    "limit": {"type": "int", "min": 1, "max": 2000}}),
    Operation("midi.scores", "List the Piano Roll scores (.fsc) that FL Studio installs or the user saved: chords, arpeggios, grooves, scales.",
              "midi", (Route("files", "synthetic_test", ("always",)),), command="scores",
              args={"query": {"type": "str"}, "offset": {"type": "int", "min": 0}, "limit": {"type": "int", "min": 1, "max": 200}}),
    Operation("midi.read_score", "Notes of one .fsc score in beat units, by an id of midi.scores or a workspace path.",
              "midi", (Route("files", "synthetic_test", ("always",)),), command="read_score",
              args={"path": {"type": "str", "required": True, "min_len": 1}, "offset": {"type": "int", "min": 0},
                    "limit": {"type": "int", "min": 1, "max": 2000}}),
    Operation("midi.write_score", "Write a new FL Studio Piano Roll score (.fsc) inside the workspace (never overwrites).",
              "midi", (Route("files", "synthetic_test", ("always",)),), command="write_score",
              args={"path": {"type": "str", "required": True, "min_len": 1},
                    "notes": {"type": "list", "required": True, "min": 1, "max": 16384},
                    "ppq": {"type": "int", "min": 24, "max": 960}, "version": {"type": "str", "min_len": 3, "max_len": 24}}),
    Operation("midi.develop", "One short motif developed into 1..8 phrases that differ (question, climb, mirror, echo, ...): MIDI and a sound file of each under "
              "projects/_motifs/. Which one is good is for the owner to hear.",
              "midi", (Route("files", "synthetic_test", ("always",)),), command="develop",
              args={"notes": {"type": "list", "min": 2, "max": 512}, "path": {"type": "str", "min_len": 1}, "track": {"type": "int", "min": 0},
                    "like": {"type": "object"},
                    "bpm": {"type": "number", "min": 60, "max": 220}, "bars": {"type": "int", "enum": [4, 8, 16]},
                    "beats_per_bar": {"type": "int", "min": 2, "max": 7},
                    "key": {"type": "object"},
                    "chords": {"type": "list", "min": 1, "max": 64}, "beats_per_chord": {"type": "number", "min": 0.5, "max": 64},
                    "versions": {"type": "int", "min": 1, "max": 8}, "forms": {"type": "list", "min": 1, "max": 10}}),
    Operation("midi.chosen", "Remember which versions of a motif the owner kept or rejected after listening, with the owner's words; later motifs start from it.",
              "midi", (Route("files", "synthetic_test", ("always",)),), command="chosen",
              args={"id": {"type": "str", "required": True, "min_len": 1, "max_len": 81}, "keep": {"type": "list", "max": 8}, "reject": {"type": "list", "max": 8},
                    "words": {"type": "str", "required": True, "min_len": 1, "max_len": 1000},
                    "decided_by": {"type": "str", "required": True, "enum": ["owner"]}}),
    Operation("midi.write", "Write a new Format 0 Standard MIDI File inside the workspace (never overwrites).",
              "midi", (Route("files", "synthetic_test", ("always",)),), command="write",
              args={"path": {"type": "str", "required": True, "min_len": 1},
                    "notes": {"type": "list", "required": True, "min": 1, "max": 16384},
                    "bpm": {"type": "number", "min": 10, "max": 522},
                    "ppq": {"type": "int", "min": 24, "max": 1920},
                    "time_signature": {"type": "list", "min": 2, "max": 2},
                    "track_name": {"type": "str", "min_len": 1, "max_len": 128},
                    "midi_channel": {"type": "int", "min": 0, "max": 15}}),
)

_PRESET_OPERATIONS = (
    Operation("presets.list", "Read-only scan of installed FL Studio .fst plugin and preset files (FL native, VST2, VST3) and of the sounds of Loopcloud Play and Drum on this disk (source loopcloud_play, loopcloud_drum), and a search of Serum 2 presets by name, tag, author (source serum2). Names do not prove sound.",
              "presets", (Route("files", "synthetic_test", ("always",)),), command="list",
              args={"query": {"type": "str"},
                    "plugin": {"type": "str"},
                    "kind": {"type": "str", "enum": ["generator", "effect"]},
                    "format": {"type": "str", "enum": ["fl_native", "vst3", "vst2", "wrapper", "serum_preset", "unknown"]},
                    "source": {"type": "str"},
                    "offset": {"type": "int", "min": 0},
                    "limit": {"type": "int", "min": 1, "max": 200}}),
    Operation("presets.inspect", "Read-only metadata inspection of one .fst preset by <source>/<relative_path> or workspace path. Names do not prove sound.",
              "presets", (Route("files", "synthetic_test", ("always",)),), command="inspect",
              args={"id": {"type": "str", "required": True, "min_len": 1}, "values": {"type": "bool"}}),
    Operation("presets.similar", "Installed presets of the same kind of sound as a given one, closest names, folders and tags first. Nothing is listened to.",
              "presets", (Route("files", "synthetic_test", ("always",)),), command="similar",
              args={"id": {"type": "str", "required": True, "min_len": 1}, "plugin": {"type": "str"}, "source": {"type": "str"},
                    "limit": {"type": "int", "min": 1, "max": 50}}),
)

_OPERATIONS_DECLARED = (
    Operation("music.validate", "Validate a MusicPlan against its template.", "music_validate",
              (Route("files", "synthetic_test", ("always",)),)),
    Operation("music.run", "MusicPlan to FLP, render and measurement (FL closed).", "music_run",
              (Route("files+render", "native_test", ("fl_closed", "render_backend_importable")),)),
    Operation("music.measure", "Per-bar measurement of a WAV file.", "music_measure",
              (Route("files", "synthetic_test", ("always",)),)),
    Operation("kb.search", "Search the knowledge base.", "kb",
              (Route("files", "synthetic_test", ("always",)),)),
    Operation("kb.read", "Read a knowledge base chapter.", "kb",
              (Route("files", "synthetic_test", ("always",)),)),
    Operation("kb.bases", "List the bases of knowledge by style or kind of work.", "kb", (Route("files", "synthetic_test", ("always",)),)),
    Operation("kb.open", "The card and the entries of one base, or one entry.", "kb", (Route("files", "synthetic_test", ("always",)),)),
    Operation("note.create", "A new base of the user for a style or a kind of work.", "kb_note", (Route("files", "synthetic_test", ("always",)),), command="create",
              args={"base": {"type": "str", "required": True}, "card": {"type": "str", "required": True}, "sources": {"type": "str_list"}}),
    Operation("note.card", "A new version of the card of a base; the old one is kept.", "kb_note", (Route("files", "synthetic_test", ("always",)),), command="card",
              args={"base": {"type": "str", "required": True}, "card": {"type": "str", "required": True}, "sources": {"type": "str_list"}}),
    Operation("note.add", "One technique as an entry of a base.", "kb_note", (Route("files", "synthetic_test", ("always",)),), command="add",
              args={"base": {"type": "str", "required": True}, "title": {"type": "str", "required": True}, "text": {"type": "str", "required": True},
                    "status": {"type": "str", "enum": ["read", "tried", "liked", "rejected"]}, "quote": {"type": "str"}, "sources": {"type": "str_list"}}),
    Operation("note.status", "What became of an entry: tried, or liked and rejected with the user's words.", "kb_note", (Route("files", "synthetic_test", ("always",)),), command="status",
              args={"base": {"type": "str", "required": True}, "id": {"type": "str", "required": True},
                    "status": {"type": "str", "enum": ["read", "tried", "liked", "rejected"], "required": True}, "quote": {"type": "str"}}),
) + (_SAMPLE_OPERATIONS + _AUDIO_OPERATIONS + _STATE_OPERATIONS + _WRITE_OPERATIONS
                  + _GOPHER_OPERATIONS + _FILE_ANALYSIS_OPERATIONS
                  + _PROJECT_OPERATIONS + _BATCH_OPERATIONS + _COMPOSITE_OPERATIONS + _BANK_OPERATIONS
                  + _MIDI_OPERATIONS + _PRESET_OPERATIONS)


def _promoted(operation: Operation) -> Operation:
    """An operation listed in native_evidence.json has its ``synthetic_test`` routes raised to ``native_test``.

    For file and analysis tools the entry means "exercised for real on real workspace data and checked against an
    independent computation" (no live FL involved); the entry's note says so."""
    if operation.name not in _NATIVE:
        return operation
    return replace(operation, routes=tuple(replace(route, evidence="native_test") if route.evidence == "synthetic_test"
                                           else route for route in operation.routes))


_OPERATIONS = tuple(_promoted(operation) for operation in _OPERATIONS_DECLARED)


check_native_evidence(_NATIVE, {op.name for op in _OPERATIONS})  # fail at import on a stale name


def native_evidence_overrides() -> dict[str, dict]:
    """The operations proven live, with date and source (fl_studio/data/native_evidence.json)."""
    return dict(_NATIVE)


def operations() -> tuple[Operation, ...]:
    """All registered operations."""
    return _OPERATIONS


def _find(name: str) -> Operation:
    for operation in _OPERATIONS:
        if operation.name == name:
            return operation
    raise KeyError(f"unknown operation: {name}")


def _describe_one(operation: Operation, predicates: Predicates) -> dict:
    routes, off = [], owner_off(operation.name)
    for route in operation.routes:
        unmet = [TURNED_OFF] if off else _unmet(route, predicates)
        routes.append({"provider": route.provider, "evidence": route.evidence,
                       "requires": list(route.requires), "available": not unmet, "unmet": unmet})
    item = {"name": operation.name, "summary": operation.summary,
            "tool": operation.tool, "routes": routes}
    if operation.command:
        item["command"] = operation.command
        item["args"] = {name: dict(spec) for name, spec in operation.args.items()}
    if operation.guards:
        item["guards"] = operation.guards
        item["verify"] = (None if operation.verify is None else
                          {"read": operation.verify["read"]["command"],
                           "checks": [check["path"] for check in operation.verify["checks"]]})
    reason = (operation.rules or {}).get("evidence_reason")
    if reason:
        item["evidence_reason"] = reason
    return item


def describe(predicates: Predicates | None = None) -> list[dict]:
    """JSON-serialisable view of every operation with each route's predicates evaluated now."""
    predicates = DEFAULT_PREDICATES if predicates is None else predicates
    # each check once for the whole list: with FL closed "is FL running" takes a second, and most operations ask it
    answers: dict[str, bool] = {}

    def once(name: str) -> bool:
        if name not in answers:
            answers[name] = _holds(name, predicates)
        return answers[name]

    seen = {name: (lambda name=name: once(name)) for name in predicates}
    return [_describe_one(operation, seen) for operation in _OPERATIONS]


def select_route(name: str, min_evidence: str = "synthetic_test",
                 predicates: Predicates | None = None, ask_owner: bool = True) -> Route:
    """First route of ``name`` with all predicates holding and evidence >= ``min_evidence``."""
    if min_evidence not in EVIDENCE_ORDER:
        raise ValueError(f"unknown evidence level: {min_evidence}")
    predicates = DEFAULT_PREDICATES if predicates is None else predicates
    operation = _find(name)
    if ask_owner and owner_off(name):
        raise NoRoute(name, [TURNED_OFF])
    floor = EVIDENCE_ORDER.index(min_evidence)
    unmet: list[str] = []
    for route in operation.routes:
        if EVIDENCE_ORDER.index(route.evidence) < floor:
            unmet.append(f"evidence:{route.evidence}<{min_evidence}")
            continue
        missing = _unmet(route, predicates)
        if not missing:
            return route
        unmet.extend(item for item in missing if item not in unmet)
    raise NoRoute(name, unmet)


# ------------------------------------------------------------------ views for the capabilities tool

_SHORT_PREFIXES = ("fl.write.", "fl.state.", "fl.composite.", "fl.project.", "fl.batch.")


def short_name(name: str) -> str:
    """The name a caller passes (``mixer.volume_db``): the registry name minus its ``fl.write.``-style prefix."""
    for prefix in _SHORT_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


def find_operation(token: str, tool: str | None = None) -> Operation | None:
    """An operation by full or short name; a short name shared by several tools needs ``tool`` to be unique."""
    matches = [op for op in _OPERATIONS
               if (tool is None or op.tool == tool) and token in (op.name, short_name(op.name))]
    exact = [op for op in matches if op.name == token]
    pool = exact or matches
    return pool[0] if len(pool) == 1 else None


def predicate_values(predicates: Predicates | None = None) -> dict[str, bool]:
    """Every predicate evaluated now (an unknown or failing predicate is False)."""
    predicates = DEFAULT_PREDICATES if predicates is None else predicates
    return {name: _holds(name, predicates) for name in predicates}


def describe_operation(operation: Operation, predicates: Predicates | None = None) -> dict:
    """Everything known about one operation: args with ranges, guards, before_checks, verify rule, proof
    predicates, routes with their unmet predicates, evidence and its source/date."""
    item = _describe_one(operation, DEFAULT_PREDICATES if predicates is None else predicates)
    item["short_name"] = short_name(operation.name)
    rules = operation.rules or {}
    if operation.verify is not None:
        item["verify"] = operation.verify
    for key in ("before_checks", "proof", "expected_before"):
        if rules.get(key):
            item[key] = rules[key]
    item["evidence"] = {"level": max((route.evidence for route in operation.routes), key=EVIDENCE_ORDER.index),
                        "live_proof": _NATIVE.get(operation.name),  # {"date", "source"} or None
                        "note": operation.native_evidence or None,
                        "rules_evidence": rules.get("evidence")}
    return item
