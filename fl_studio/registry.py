"""Declarative registry of operations, their routes and the predicates guarding each route.

Selection only: ``select_route`` picks the first route whose predicates all hold and whose
evidence is strong enough. There is no retry or fallback after a failed call.

Evidence levels, weakest first: ``documented`` (written down only), ``synthetic_test``
(tested with fakes), ``native_test`` (exercised against the real backend).
"""
from __future__ import annotations

import json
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


# ------------------------------------------------------------------ predicates

def _fl_running() -> bool:
    from .providers.render import fl_is_running
    return fl_is_running()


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
    "slot": {"type": "int", "min": -1, "max": 9},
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
    ("shuffle_rec", "general.main_shuffle_rec",
     "Main swing through a REC_MainShuffle read (REC_GetValue only): raw_value in FL's native unit (FLP event 11, 0..128), shuffle_normalized = raw_value / 128 (native_max_assumed 128), plus get_swing from channels.getSwing() as a second observation (schema 1.1). Unit not checked against the UI.",
     _NO_ARGS),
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
      "local_only": _LOCAL, "sort_by": {"type": "str", "enum": sorted(SORT_FIELDS)}, "limit": _LIMIT}),
    ("similar", "Samples similar to one sample id, by Loopcloud's own audio analysis.",
     {"id": _SAMPLE_ID, "same_instrument": {"type": "bool"}, "match_bpm": {"type": "bool"},
      "bpm_tolerance": _BPM_TOL, "allow_half_double": {"type": "bool"}, "local_only": _LOCAL, "limit": _LIMIT}),
    ("details", "All catalogue data of one sample id.", {"id": _SAMPLE_ID}),
    ("tags", "Top-level tag categories, or the values under one category.", {"category": {"type": "str"}}),
    ("stats", "Catalogue size and how many samples are available locally.", _NO_ARGS),
)

_SAMPLE_OPERATIONS = tuple(
    Operation(f"samples.{action}", summary, "samples_find",
              (Route("files", "synthetic_test", ("loopcloud_catalogue_present",)),),
              command=action, args=spec)
    for action, summary, spec in _SAMPLE_ACTIONS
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
    Operation("audio.normalize", "Write a peak-normalised copy of a short WAV (one constant gain).",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="normalize",
              args={"source": {"type": "str", "required": True},
                    "peak_dbfs": {"type": "number", "min": -60, "max": 0},
                    "output_dir": {"type": "str"}}),
    Operation("audio.ab_pack", "Loudness-matched copies of 2..8 WAVs in random order for a blind comparison.",
              "audio_prepare", (Route("files", "synthetic_test", ("always",)),), command="ab_pack",
              args={"sources": {"type": "str_list", "required": True}, "output_dir": {"type": "str"}}),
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
    Operation("flp.inspect", "Summary of an FLP: tempo, PPQ, channels, patterns with note counts, playlist clips.",
              "flp", _FILES, command="inspect", args={"path": _PATH}),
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
    Operation("plan.preflight", "Check declared source tempo, files and vocal anchors before arranging.",
              "plan_check", _FILES, command="preflight",
              args={"target_bpm": {"type": "number", "required": True, "min": 20, "max": 300},
                    "assets": {"type": "list", "required": True, "min": 1, "max": 128}}),
    Operation("plan.harmony", "Flag sustained non-chord tones of declared notes against timed chords.",
              "plan_check", _FILES, command="harmony",
              args={"notes": {"type": "list", "required": True, "min": 1, "max": 20000},
                    "chords": {"type": "list", "required": True, "min": 1, "max": 2000}}),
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
              "against a reference WAV; no stems.", "project_render",
              (Route("files+render", "synthetic_test", ("fl_closed", "render_backend_importable")),), command="render",
              args={"path": {"type": "str", "required": True, "min_len": 1},
                    "bpm": {"type": "number", "min": 10, "max": 999}, "bars": {"type": "int", "min": 1, "max": 2000},
                    "reference": {"type": "str", "min_len": 1}}),
    Operation("fl.project.open", "Open a saved FLP in FL: starts the FL executable with the file (a running FL is "
              "expected to take it over); refuses unless the live project is clean and idle.",
              "fl_open_project", (Route("process", _midi_evidence("fl.project.open", "synthetic_test"), ("fl_executable_found",)),),
              command="open",
              args={"path": {"type": "str", "required": True, "min_len": 1},
                    "session_fingerprint": {"type": "str"}, "allow_start": {"type": "bool"}}),
    Operation("fl.project.edit_notes", "Notes and playlist clips in the OPEN project without the Piano Roll: save a "
              "new version, edit that file offline with the FLP builder, open the edited file (docs/EDIT-LOOP.md). "
              "Needs write mode ON (saving); the load switches it off. args: project_flp (the open file), patterns "
              "[{id, channel_name, notes, replace_pattern?, name?}], clips [{pattern, track, bar_start, bars}], "
              "replace_playlist, dry_run (default true); also channel_levels, channel_samples, mixer_levels, "
              "instruments (from a donor FLP), automation + automation_lane (mixer volume).",
              "fl_edit_project", (Route("midi+files+process", _midi_evidence("fl.project.edit_notes", "synthetic_test"),
                                        ("fl_running", "bridge_importable", "fl_executable_found")),),
              command="edit",
              args={"project_flp": {"type": "str", "required": True, "min_len": 1},
                    "patterns": {"type": "list", "max": 32}, "clips": {"type": "list", "max": 256},
                    "channel_levels": {"type": "list", "max": 64}, "channel_samples": {"type": "list", "max": 64},
                    "mixer_levels": {"type": "list", "max": 64}, "instruments": {"type": "list", "max": 16},
                    "automation": {"type": "list", "max": 16}, "automation_lane": {"type": "object"},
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
    Operation("bank.pick", "Sounds for a role: the owner's keepers first, then maybes; untested only on request.",
              "sound_bank", (Route("files", "synthetic_test", ("always",)),), command="pick",
              args={"role": {"type": "str", "required": True, "min_len": 1, "max_len": 32},
                    "include_untested": {"type": "bool"}, "limit": {"type": "int", "min": 1, "max": 200}}),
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
) + (_SAMPLE_OPERATIONS + _AUDIO_OPERATIONS + _STATE_OPERATIONS + _WRITE_OPERATIONS
                  + _GOPHER_OPERATIONS + _FILE_ANALYSIS_OPERATIONS
                  + _PROJECT_OPERATIONS + _BATCH_OPERATIONS + _COMPOSITE_OPERATIONS + _BANK_OPERATIONS)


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
    routes = []
    for route in operation.routes:
        unmet = _unmet(route, predicates)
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
    return [_describe_one(operation, predicates) for operation in _OPERATIONS]


def select_route(name: str, min_evidence: str = "synthetic_test",
                 predicates: Predicates | None = None) -> Route:
    """First route of ``name`` with all predicates holding and evidence >= ``min_evidence``."""
    if min_evidence not in EVIDENCE_ORDER:
        raise ValueError(f"unknown evidence level: {min_evidence}")
    predicates = DEFAULT_PREDICATES if predicates is None else predicates
    operation = _find(name)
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
