# Vendored PostFader code

`fl_studio` is self-contained: the parts of the PostFader FL Studio MCP server (Apache-2.0, upstream commit
`480bedd1cde98fe272c5e02f66efd7aa83315d0b`, "PostFader V10, 2026-09-13", pinned commit recorded here) that
it needs are copied here, so the old `postfader/` tree can be moved out of the repository. The licence and
notice are in `fl_studio/bridge/LICENSE-POSTFADER` and `NOTICE-POSTFADER`. Every vendored Python file starts with
a two-line header comment (origin, pinned commit, what was modified); the headers shift line numbers by 2
against upstream. Nothing else was reformatted, renamed or refactored: the code has live evidence on real FL.

## Files

| Here | Upstream (`postfader/fl_studio_mcp/`) | Edits |
|---|---|---|
| `fl_studio/bridge/client.py` | `bridge_client.py` | imports |
| `fl_studio/bridge/request_budget.py` | `request_budget.py` | none |
| `fl_studio/bridge/host_config.py` | `host_config.py` | none |
| `fl_studio/bridge/mixer_failure.py` | `mixer_failure.py` | none |
| `fl_studio/bridge/parameter_failure.py` | `parameter_failure.py` | none |
| `fl_studio/bridge/stamp.py` | `bridge_stamp.py` | none |
| `fl_studio/bridge/install.py` | `bridge_install.py` | import, script directory name; from 15.11.2026 the default FL data folder reads the Windows registry value "Shared data" (fork phase 2, see below) |
| `fl_studio/bridge/fl_script/device_UniversalBridge.py` | `_bridge/device_UniversalBridge.py` | MAINTAINED FORK since 15.11.2026 (decision of the owner): diverged from upstream sha256 `22fcaeed08f40b18e60db48274dbb02bb0bc5dece1f59e4e1852a5932d72b79c` (7388 lines); phase 1: three read handlers; phase 2: one more read and four write handlers, see the section "The bridge script is a maintained fork" below. No header (the file must stay pure ASCII), `.gitattributes` marks it `-text` |
| `fl_studio/render/saved_project.py` | `saved_project_render.py` | none |
| `fl_studio/audio/audio.py` | `audio.py` | none |
| `fl_studio/audio/contracts.py` | `contracts.py` | none (needed by `music_analysis` for `ContractModel`, `SCHEMA_VERSION`) |
| `fl_studio/audio/music_analysis.py` | `music_analysis.py` | removed one import |

`__init__.py` of the three packages are new one-line files. The FL-side script was never edited until 15.11.2026 (now a maintained fork, next section); the installer
(`install.py`, never run against a real FL folder by the tests) stamps a copy of it with its own hash when deploying to FL (`docs/BRIDGE-INSTALL.md`).

## The bridge script is a maintained fork (from 15.11.2026)

Until 15.11.2026 `device_UniversalBridge.py` was byte-identical to upstream (sha256 `22fcaeed...b79c`). By decision of
the owner it may now be extended; phase 1 (read handlers) and phase 2 (below) are the only changes. The fork diverged from that upstream hash and
changed nothing else: `git diff` shows 141 added lines and one changed line (the `READ_ONLY_COMMANDS` entry
`"creative.piano_roll_target",` gained three names on the same line, so no existing line number moved before the new
block). No existing handler body, write command or `HANDLERS` entry was touched; the three new handlers sit directly
before `HANDLERS` and are registered in it.

| Command | Handler | What it does |
|---|---|---|
| `api.inventory` | `cmd_api_inventory` | `{module, offset?, limit?}`: sorted public names of one module of a fixed allow-list (arrangement, channels, device, general, midi, mixer, patterns, playlist, plugins, transport, ui) with a `callable` flag and, for plain int constants, `value`. Reads the module dict only; never calls anything. Default page 200, at most 500 names; `next_offset` pages on. Other module names are refused. |
| `arrangement.markers` | `cmd_arrangement_markers` | marker names and `count` through the same `arrangement.getMarkerName` walk as the readback of `arrangement.add_markers` (stops at the first blank name, scan cap 512). `times_available: false`: no marker-time getter is known, none is guessed. |
| `general.main_shuffle_rec` | `cmd_general_main_shuffle_rec` | `general.processRECEvent(midi.REC_MainShuffle, 0, midi.REC_GetValue)` twice (read flag only, no update or write flag); equal, int, within 0..`FromMIDI_Max`; returns `raw_value`, `from_midi_max`, `shuffle_normalized` (since 16.11.2026, schema 1.1: raw / 128, plus `native_max_assumed`, `get_swing`, `get_swing_error`), `semantics_verified: false`. Needed because `channels.main_shuffle` (`channels.getShuffle`) refuses on FL 26.1.7 (F48). |

Host side: the new hash pins the catalogue (`fl_studio/data/bridge_write_contracts.json` `source_sha256`,
`write_rules.json` `contracts_source_sha256`); `write_rules.accepted_source_hashes()` accepts exactly the LF hash and the
CRLF form of the new script, so the old upstream hash is no longer accepted for writes. `fl_studio/bridge/client.py`
(vendored) got the three commands in `IDEMPOTENT_READ_COMMANDS` so a lost read reply may be replayed. Line references
(`L....`) in the catalogue point to the upstream text and are valid for every
handler that existed before; only lines after `HANDLERS` moved (by 141 after phase 1; the phase-2 block is also before `HANDLERS`, so lines after `HANDLERS` moved by a further 410 and the catalogue entries of phase 2 carry line 0).
Tests: `tests/vendored/test_bridge_reads_ext.py` (72 checks, fake FL), `tests/test_bridge_fork.py`.

### `channels.get` (23.12.2026): one channel

`cmd_channels_get` (`{index}`, global) returns the `channels.list` row of one channel with `partial: true`; an index outside the
rack gives an empty list. The single-channel writes read it before and after; `channel.select` and `channel.solo_safe` keep the
whole list. An older installed script refuses the command at its dispatch gate and the writer reads `channels.list` instead.
Therefore `compatible_source_sha256` in the catalogue also accepts the LF and CRLF hashes of the previous script, which
differs only by lacking this command. Empty that list with any other change of the script. Not yet tried on a live FL.

### `playlist.get` (23.12.2026): one playlist track

`cmd_playlist_get` (`{index}`, 1-based) returns the `playlist.list` row of one track with `partial: true`; an index outside
the playlist gives an empty list. `playlist.set_identity` and `playlist.set_state` read it before and after. An older
installed script refuses the command and the writer reads `playlist.list` instead; because `compatible_source_sha256` is
empty, such a script is still refused for writes. Not yet tried on a live FL.

### Effect slots and step parameters (23.12.2026)

`mixer.set_slot_enabled` / `mixer.set_slot_mix` (`mixer.getPluginMuteState` 1 = enabled, `setPluginMuteState(track, slot, 0|1)`,
`get/setPluginMixLevel`, range 0..1) and `sequencer.step_get` / `sequencer.step_set`
(`channels.getCurrentStepParam`, `setStepParameterByIndex`; `pShift` read only). `mixer.track` slot rows got `enabled`.
The script changed, so `compatible_source_sha256` is empty now: an older installed script is refused for writes.
Upstream reported (FL 26.1.3/26.1.4) that a script mute could not be undone and the mix setter was ignored
(`tests/vendored/fakefl/mixer.py` still models that). Live trial 23.12.2026: slot mix and step parameters proven and selectable;
`slot_enabled` stays `documented` (a disabled slot was not re-enabled), so A/B = slot mix 0 and back. `mod_x`/`mod_y`
are 0..255 (default reads 128).
Tests: `tests/test_slot_step.py`.

`arrangement.jump_to_marker` (one `arrangement.jumpToMarker(delta, select)`; stopped, not recording, at least one
marker) and the extra fields of `arrangement.markers` (`has_markers`, `song_pos_ticks`, `selection_start`,
`selection_end`, `playing`, `recording`): fake API only, `documented` until a live trial. Tests:
`tests/test_marker_jump.py`.

### Phase 2 (15.11.2026): one read and four write handlers

Same rules as phase 1: every FL function used is listed in the live API inventory
(taken 15.11.2026), no existing handler body, write command set entry or `HANDLERS` entry was
touched. `git diff --stat` against the phase-1 script: 410 added lines and two changed lines (the two constant lines that
gained names on the same line, so no existing line number moved: `READ_ONLY_COMMANDS` got `"channel.swing_get"` and
`LEAN_WRITE_COMMANDS` got the four writes). The new block sits directly before `HANDLERS`; the script is now 7937 lines.
The inventory has no signatures, so the handlers probe the accepted call form through a `TypeError` (raised before FL runs
anything), say so in their docstrings and verify their own effect by reading state before and after. All four writes follow
the existing conventions: members of `LEAN_WRITE_COMMANDS` (write-mode gate), `session_fingerprint` precondition,
`expected_before` compared before any FL call, `_save_undo` point (not for the save), typed refusals raised before any
mutation with "nothing was changed" (or "nothing was saved") texts, `**_precondition_report(a)` in the result.

| Command | Handler | FL functions | What it does and what is uncertain |
|---|---|---|---|
| `pattern.clone` | `cmd_pattern_clone` | `patterns.clonePattern(source)`, reads `patterns.patternCount/getPatternName/getPatternColor/getPatternLength` | `{pattern, expected_before? {pattern_count, name}}`. ONE native call with the explicit source index (documented signature `clonePattern(index[, destIndex])`); no `jumpToPattern`, no no-argument fallback. Proven live 15.11.2026: the clone is inserted right after the source, FL names unnamed patterns by POSITION ("Pattern N") so default names behind the insertion point shift, and FL may move the current-pattern selection to the clone (reported as `previous_current_pattern`, `after_current_pattern`, `selection_changed`). Where the clone lands is derived from the ordered (name, color, length) lists before and after, with positional default names compared as unnamed. `verified` = count grew by exactly one and the old patterns kept their order; that proves only that an extra pattern exists, not that it is a copy (the host reports `verified_complete: false`, "clone content"). Any exception after the call was entered is outcome unknown (`NativeOutcomeUnknown`). |
| `pattern.move` | `cmd_pattern_move` | `patterns.deselectAll/selectPattern/isPatternSelected/movePattern(direction)`, reads `patterns.patternCount/patternNumber/getPatternName/getPatternColor/getPatternLength` | ENABLED 16.11.2026 (was disabled on 15.11.2026). `{pattern, direction (1 or -1), expected_before? {pattern_count, name}}`. Pins the Picker selection to exactly `pattern` (deselectAll, selectPattern(pattern, 1), read back with isPatternSelected; a selection that cannot be pinned is `NativeOutcomeUnknown` and `movePattern` is NOT called), then ONE `movePattern(direction)`; direction 1 = next number, -1 = previous (live, experiment E5, FL 26.1.7). A target outside 1..patternCount is refused before any change. Side effect NOT restored: the Picker selection and the current pattern follow the moved pattern (reported as `previous_selection`, `after_selection`, `previous_current_pattern`, `after_current_pattern`, `picker_selection_changed: true`). `verified` = True when the row order shows the swap and the two rows differ, None when they have the same name, color and length (the order cannot show it), False otherwise. The old `destination` argument is gone. |
| `channel.swing_get` (read) | `cmd_channel_swing_get` | `general.processRECEvent(channels.getRecEventId(channel, True) + midi.REC_Chan_SwingMix, 0, REC_GetValue)` twice (global flag since 19.11.2026) | ENABLED 16.11.2026. Returns `raw_value` (native 0..128, the main-swing scale), `rec_offset`, `channel`, `semantics_verified: false`. Read flag only; refuses unless `REC_GetValue == 2`. |
| `channel.swing` | `cmd_channel_swing` | the same REC event with `REC_UpdateValue | REC_UpdateControl`, reads of every channel's swing mix | ENABLED 16.11.2026. `{channel, index_scope: "global", swing 0..1, expected_before? {swing_raw}}`: `raw = round(swing * 128)`. Refuses with zero REC calls unless `REC_GetValue`, `REC_UpdateValue`, `REC_UpdateControl` are exactly 2, 1, 16. Result: `requested_raw`, `before/after.swing_raw`, `other_channels_unchanged`, `verified` (False when another channel moved). An exception after the write was entered is `NativeOutcomeUnknown`. |
| `general.main_shuffle_set` | `cmd_general_main_shuffle_set` | `general.processRECEvent(midi.REC_MainShuffle, raw, REC_UpdateValue | REC_UpdateControl)`, `channels.getSwing()` | NEW 16.11.2026 (host operation `general.main_swing`). `{swing 0..1, expected_before? {swing_raw}}`, same flag pinning and `REC_MainShuffle == 1073741825`. Result: `requested_raw`, `before/after.swing_raw`, `after.get_swing`, `getter_agrees`, `verified`. |
| `project.save` | `cmd_project_save` | `transport.globalTransport(midi.FPT_Save, 1, midi.PME_System, midi.GT_Global)` (call pattern of `project.save_new_version`), `general.getChangedFlag/safeToEdit`, `transport.isPlaying/isRecording` | `{confirm_overwrite: true}`; OVERWRITES the project file. Refuses unless `confirm_overwrite` is exactly true, FL is safely editable, the transport is idle and the unsaved-changes flag is set. `verified` = the flag reads 0 within 25 idle ticks; any exception after the native save was entered is outcome unknown. PERMANENTLY not selectable on the host side (`documented`; owner's decision 19.11.2026 after the second Codex review): the record `fl_open_project` leaves says which file the server opened, not which file FL has open now, so a manual Save as redirects the overwrite undetected. Use `project.save_new_version` (`fl_save_version`). LIMIT: the script cannot detect an untitled project (see below). |

`general.main_shuffle_rec` (phase 1) now refuses with zero FL calls unless `midi.REC_MainShuffle == 1073741825` and `midi.REC_GetValue == 2` (live inventory values), so no modifying flag can reach `processRECEvent`; it stays in the client's idempotent-read list. `fl_state` reports `BRIDGE_SCRIPT_OUTDATED` only on proof (the gate's unknown-command text or a reported hash outside `accepted_source_hashes()`); a "project is loading" refusal is a normal `BRIDGE_REJECTED`.

Untitled projects: `general.getProjectTitle` is the Project Info title (empty on saved projects too, live), `ui.getProgTitle` is
the fixed program name and FL exposes no project path, so the script cannot tell a never-saved project (whose `FPT_Save`
would open a Save As dialog) from a saved one. The host therefore pins the file: `tools.fl_save_project` /
`fl_studio.project_save` need `project_flp` (a workspace .flp, matched to the live project by content signature like
`fl_edit_project`) and compare the file before and after.

### Changes of 19.11.2026 (fixes after the Codex review of commit ebb6846)

Proven live on scratch copies on 19.11.2026 (FL 26.1.7):

- `pattern.move` refuses unless the pattern group "All patterns" is active (`patterns.getActivePatternGroup() == -1`). The Picker selection is read over the whole
  domain 1..`patternMax`. After `deselectAll`, `selectPattern`, one idle tick and the undo point, the final check (selection == the one pattern, group still
  All, `patternCount` unchanged) and `patterns.movePattern(direction)` run in ONE callback with no yield between them; a failed final check is
  `NativeOutcomeUnknown` saying that `movePattern` was NOT called.
- `channel.swing` / `channel.swing_get` use one resolver (`_swing_mix_event`): `midi.REC_Chan_SwingMix` must be 12, `midi.REC_InvalidID` must exist,
  `channels.getRecEventId(index, True)` must return a valid base. The explicit global flag is required: without it FL counts inside the displayed channel
  group (live: channels 9..19 "Index out of range"). Before the write every channel's swing mix is read; an unreadable channel is accepted only for the types 4 and 5
  (audio clip, automation clip), otherwise the write is refused with nothing changed; the target event and its value are resolved again in the write's own
  callback; the result has `channels_without_swing`, and `other_channels_unchanged` is false when a channel changed between readable and unreadable.
- `creative.prepare_piano_roll` calls `channels.getRecEventId(channel, True)`.
- Host (`project.save` is permanently disabled through MCP since the second review; the record is a necessary condition only and is cleared before a save-new-version and after any unknown save): `project.save` needs the record `fl_open_project` leaves (`fl_studio/session_binding.py`, file `session-binding.json` in the writer's state directory):
  session fingerprint -> resolved path; refused `SESSION_NOT_BOUND` otherwise. "File changed" means size or sha256, not mtime.

Hashes of the script after this change: LF `6038340d7982d7c8cd9b127dd828d915f3f5dfa0c6749199ec0c773039df0a22`, CRLF `788779bfea69f12519c93a5540ac5d8b8e787434bbd326814e33d34496e26a4b`. Both pins (`source_sha256` in `bridge_write_contracts.json`,
`contracts_source_sha256` in `write_rules.json`) carry the LF hash. Tests: `tests/vendored/test_bridge_phase2.py`, `tests/vendored/test_bridge.py`,
`tests/test_session_binding.py`, `tests/test_open_project.py`, `tests/test_write_phase2.py`.

### Changes of 16.11.2026 (swing, pattern.move, activity trace)

Proven live on scratch copies on 16.11.2026 (FL 26.1.7;
through the research harness, not through the guarded writer): `pattern.move`, `channel.swing` and `channel.swing_get` are
enabled and `general.main_shuffle_set` is new (table above); `general.main_shuffle_rec` is schema 1.1 (`native_max_assumed` 128,
`shuffle_normalized` = raw / 128, `get_swing`, `get_swing_error`); `channels.main_shuffle` falls back to `channels.getSwing()` when
`getShuffle` is missing (`observation_basis` says which); `channel.trigger_note` reports `activity_before`, `activity_peak`,
`activity_rose` from `channels.getActivityLevel(index, True)` (a trace seen inside the handler, not an independent host read).
Hashes of the script after this change (SUPERSEDED on 19.11.2026, see the section below): LF `7ade68ee13f2f0fe7827bb28caefc2990ef4a14ccd8760dd7158c5b7f64f19dc`, CRLF
`34d83b5870457b66de96e0029aa5df253c7d0fa783b62cfc48c4cec27abea100`. Host side: `midi.WRITE_COMMANDS` gained `general.main_shuffle_set`
(52 commands), the catalogue entries of the changed commands were rewritten, the new operation is `general.main_swing`; the four
writes `pattern.move`, `channel.swing`, `general.main_swing` and `channel.trigger_note` stay `documented` until the acceptance run
through the guarded writer. Tests: `tests/vendored/test_bridge_phase2.py` (script level, fake FL), `tests/vendored/test_bridge_reads_ext.py`,
`tests/vendored/test_bridge.py` (activity trace), `tests/test_write_phase2.py` (host).

Host side (hashes after the live trial of 15.11.2026: clone positional-name fix, swing disabled; superseded by the hashes above): old hashes (LF `ade7470e50202f2461ca0b5fd130a652d0d1c38fc05f993d0dbd52a16e660ba9`, CRLF `6291cbe509af52502d8c919cdf3a9b916ef4b422f7635c2de80beb224f4be46b`) pinned the catalogue and the rules; `fl_studio/bridge/client.py` lists
`channel.swing_get` in `IDEMPOTENT_READ_COMMANDS`; `midi.WRITE_COMMANDS` gained the four writes and
`creative.prepare_piano_roll`. Tests: `tests/vendored/test_bridge_phase2.py` (script level, fake FL), `tests/test_write_phase2.py`
(host), `tests/test_bridge_install_registry.py`.

## Not from PostFader: the Gopher UI-automation script

`fl_studio/providers/gopher_uia.ps1` is this project's own earlier code (the PowerShell adapter of the retired
stand-alone Gopher server), not PostFader. It was copied byte-identical (sha256
`bcf939f8c1debdcc4a89b09dfb7496e16be2651cfbc8474de415272924d71357`, CRLF line endings kept by `.gitattributes`) from
`gopher_mcp/gopher_uia.ps1`. It uses accessibility Value/Invoke patterns only. Provider state and lock now live in
`state/gopher/` (see `docs/TOOLS.md`, `gopher_ask`).

## Edits (everything that is not a header comment)

| File | Line here | Before | After | Why |
|---|---|---|---|---|
| `fl_studio/bridge/client.py` | 31 (upstream 29) | `from fl_studio_mcp.request_budget import check_budget, deadline_after, remaining` | `from fl_studio.bridge.request_budget import check_budget, deadline_after, remaining` | import path |
| `fl_studio/bridge/client.py` | 33 (upstream 31) | `from fl_studio_mcp.host_config import (` | `from fl_studio.bridge.host_config import (` | import path |
| `fl_studio/bridge/install.py` | 30 (upstream 28) | `from .bridge_stamp import BridgeStampError, read_stamped_bridge_source` | `from .stamp import BridgeStampError, read_stamped_bridge_source` | import path |
| `fl_studio/bridge/install.py` | 50 (upstream 48) | `path = Path(__file__).resolve().parent / "_bridge" / BRIDGE_FILENAME` | `path = Path(__file__).resolve().parent / "fl_script" / BRIDGE_FILENAME` | directory of the FL-side script is fl_script/ here (path, not an import) |
| `fl_studio/bridge/client.py` | 167-180 | `IDEMPOTENT_READ_COMMANDS` without the three fork reads | plus `api.inventory`, `arrangement.markers`, `general.main_shuffle_rec` | lost replies of the new reads may be replayed (15.11.2026, fork) |
| `fl_studio/audio/music_analysis.py` | 24 (upstream 22) | `from .creative import CreativeNote, NoteSequence, make_sequence` | `# (import of .creative removed: melody transcription is not vendored; see docs/VENDORED.md)` | removed import of module not vendored |

`bridge/mixer_failure.py` and `parameter_failure.py` keep their relative-free, lazy `from mcp.types import ...`;
`bridge/client.py` keeps its lazy `from .mixer_failure` / `.parameter_failure` imports, which resolve inside the
new package unchanged.

### Not vendored

* `creative.py` (3196 lines; pulls in `performance`, `verified_writer`, `readonly_inspector`, `sound_selection`,
  `creation_pipeline`, ...). `music_analysis.py` imported `CreativeNote`, `NoteSequence`, `make_sequence` from it
  only for `transcribe_monophonic` (melody to note sequence) and the `MelodyTranscription` model. `fl_studio`
  calls only `analyze_tempo_and_key`. With the import removed `MelodyTranscription` stays an unresolved pydantic
  model and `transcribe_monophonic` raises `NameError` when called; nothing in `fl_studio` calls them. Do not call
  them without vendoring `creative`'s note models.
* `connection_health`, `mixer_identity`, `parameter_identity`, `diagnostics`, `advisory`, `readonly_inspector`:
  not imported by the vendored modules on any path `fl_studio` uses.

## Dependencies

`requirements.txt` pins the versions taken from the upstream virtualenv at vendoring time: mcp, anyio, jsonschema, numpy, scipy, soundfile,
pyloudnorm, pydantic, python-rtmidi (used by `bridge/client.py` for the real MIDI transport; importing the client
does not import it).

## Ported tests (`tests/vendored/`)

Copied from upstream `tests/` with only import paths, ROOT/path constants and skip markers changed (each file has a
header). `tests/vendored/fakefl/` is the fake FL API harness; `tests/vendored/fixtures/audio/` holds the three
upstream WAV fixtures (768 KB each, `.gitignore` re-includes them).

Unittest style: `test_bridge_client_recovery`, `test_midi_framing`, `test_midi_handshake`,
`test_transport_deadlines`, `test_response_identity`, `test_bridge_stamp`, `test_bridge_install`,
`test_startup_recovery`, `test_bridge_project_save`, `test_saved_project_render`, `test_mp3_eof`, `test_fixtures`.
Script style (run by `test_script_style.py` in subprocesses, exit code 0): `test_audio`, `test_bridge` (493 checks,
the bridge-script handlers against fakefl), `test_file_transport`, `test_midi_transport`, `test_tick_budget`.
`test_midi_transport.py` skips itself without `FL_BRIDGE_MIDI_PORT` (it would open a real port; the wrapper strips
every `FL_BRIDGE_*` variable). `test_music_analysis.py` is the tempo and key half of upstream
`test_creative.test_tempo_key_and_monophonic_transcription_use_decoded_audio`, assertions unchanged.

Other edits to ported tests: `test_bridge_install` asserts directory names `fl_script` / `bridge` (were `_bridge` /
`fl_studio_mcp`); `test_response_identity` takes `bridge` from `test_midi_framing` (was `test_readonly`, which needs
the unvendored inspector); `test_mp3_eof` lost the advisory import.

Skipped (marked `unittest.skip`, with reason): `test_bridge_install`: `test_missing_windows_endpoint_is_refused_without_a_native_probe`,
`test_user_data_override_reaches_every_runtime_consumer` (diagnostics/advisory), `test_clone_installer_uses_shared_paths_without_overwriting_client_config`
(the upstream install script); `test_mp3_eof`: `test_eof_metadata_fits_public_response_contract` (advisory).

Not ported, because they need modules that are not vendored: `test_request_budget` (budget_server), `test_mixer_failure`,
`test_parameter_failure`, `test_mixer_execution_guard`, `test_idle_race_harness`, `test_channel_session_races`
(all import `test_readonly`: inspector, verified_writer, performance), `test_connection_health`, `test_creative`
(transcription half), and everything about sound selection, atlas, creation review and production runs.
No fixture over 2 MB was needed; `tests/fixtures/creation_review/` was not copied.
