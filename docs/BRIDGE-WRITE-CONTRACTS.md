# Bridge write contracts (extracted from code, read-only)

> Note: `audit/` paths in this catalogue (for example in the native evidence notes) refer to the local archive
> (`archive/`, not in git). They are historical and cannot be opened from the repository; current live proof is in
> `docs/evidence/` and `fl_studio/data/native_evidence.json`.

Source of truth: `postfader/fl_studio_mcp/_bridge/device_UniversalBridge.py`
(7388 lines, sha256 `22fcaeed08f40b18e60db48274dbb02bb0bc5dece1f59e4e1852a5932d72b79c`; the repository copy has an empty
`BRIDGE_SOURCE_SHA256` placeholder, the installed copy carries the injected hash). Line numbers below refer to that file.
Since 15.11.2026 the script is a maintained fork (docs/VENDORED.md): three read handlers were added before `HANDLERS`; the
line numbers below are those of the upstream text and still hold for every handler described here. The pinned hash in the
JSON twin is the fork's.
Machine-readable twin: `fl_studio/data/bridge_write_contracts.json` (schema 1.0; extra keys `effect`, `refusal`, `undo`,
`python_caller_today`, `doubt` are additive). Everything here is derived from code and docs; nothing was run against FL.
This document is historical: the twin is the current catalogue. Since 16.11.2026 the twin describes `pattern.move` (args `pattern`,
`direction`), `channel.swing` (REC write, `expected_before.swing_raw`) and the new command `general.main_shuffle_set` (host operation
`general.main_swing`) as enabled, 52 write commands in all; `channel.trigger_note` reports an activity trace that is not an
independent read (see `docs/VENDORED.md`, section "Changes of 16.11.2026"). The per-command text for those commands below is the
upstream-era text and is superseded. The same holds for the changes of 19.11.2026 (`pattern.move` needs the All patterns group and a same-callback final check, `channel.swing` and `creative.prepare_piano_roll` use `getRecEventId(channel, True)`, `project.save` is permanently disabled through MCP, its binding record being a necessary condition only): see the twin and `docs/VENDORED.md`.

Surface: 68 HANDLERS (L6276-6347) = 21 READ_ONLY_COMMANDS (L250-274) + 1 SESSION_CONTROL (`session.set_write_mode`)
+ 1 NAVIGATION (`creative.prepare_piano_roll`) + 45 LEAN_WRITE_COMMANDS (L281-327) (+ 0 others; `mixer.eq_get` etc are helpers, not handlers).
47 non-read commands are documented below.

## Top findings (read these first)

1. **Write mode is the only bridge-wide gate and is global to the loaded script**, checked once in `_dispatch` (L6474-6489), not in handlers.
   `creative.prepare_piano_roll` and `session.set_write_mode` bypass it by design.
2. **At the bridge, `session_fingerprint` and `expected_before` are optional almost everywhere** (omitted => skipped, never refused).
   The guard layers are separate (each statement checked against the script):
   - the shared `_check_session_precondition` (L2857) skips a missing or `null` `session_fingerprint` and refuses a non-string or mismatching one;
   - `session.set_write_mode` does NOT use it: its own check (L809-814) requires a string equal to the live fingerprint;
   - `sequencer.set` requires `expected_digest` (L5627-5633) and refuses the generic `expected_before` (L5620); its own `session_fingerprint`
     goes through the shared helper, so it stays optional in the handler;
   - `project.save_new_version` requires the KEY `session_fingerprint` (args must be exactly that set, L5285), but the shared helper then lets an
     explicit `null` through;
   - the host guard (our `GuardedWriter` pre-read, the old `VerifiedWriter._call_guarded`) and the request-envelope header `target_session`
     (client.py `_call_once`; a previous epoch is answered `stale_target_session`, `handler_entered:false`, L6440-6455) are different layers from
     the `session_fingerprint` ARGUMENT and from each other.
   The Python layers (`VerifiedWriter._call_guarded`, `TrackBController._call`, `creative._writable_preflight`) close the session gap by ALWAYS binding
   the fresh handshake session; the observation-bound `expected_before` stays optional there too. Only the broker (`studio_mcp/write_policy.py`) makes
   session + `expected_before` (+ channel_fingerprint / mixer_target / target_fingerprint+parameter_name) mandatory.
3. **Two always-on identity guards exist regardless of caller args**: the mixer anchor (index, name, colour of the target - and of destination/channel source -
   captured at entry and re-checked before/after every tick; L3216-3337) and the plug-in parameter identity guard (live target fingerprint + parameter name
   captured at entry and re-checked before every write/readback; L3103-3141). They detect drift DURING an operation; they pin to the caller's earlier observation
   only when `mixer_target` / `target_fingerprint` / `parameter_name` are supplied.
4. **Refusal != zero-entry in general.** Only mixer commands report a structured `mixer_outcome` (status refused / outcome not_executed iff the handler generator was
   never entered; per-handler validation errors count as "entered" => `interrupted/unknown` although nothing changed). Parameter commands report `parameter_outcome`
   (always status interrupted/unknown; use `setter_calls_started==0`). `plugin.set_param_option` can refuse AFTER having moved the control (sweep) and
   `plugin.select_preset` returns `ok:true` with `outcome unknown|not_reached`. Track-B commands return plain `{ok:false,error,trace}`.
5. **Verification strength differs**: `arrangement.add_markers`, `automation.record_value` and `channels.rerollLoopStarterLoop` hard-code `verified:false`;
   `plugin.set_param` may report verified on `display_change_only`; `project.save_new_version` has no readback; `channel.trigger_note` reports delivery only.
6. **Undo**: most persistent writes call `_save_undo` (L669-695) first and report `undo_point_created` True/False/None (None = FL would not say). Transport, selection,
   `project.undo/redo` and `channel.select`/`pattern.select`/`mixer.select_track` create none.

## Common mechanics

### Write mode (`session.set_write_mode`, L791-853; gate L6474-6489)
- Args (exactly): `enabled` (bool), `confirm_user_present` (bool), `session_fingerprint` (REQUIRED, must equal the live fingerprint). Unknown args refused.
- "User confirmed" in code = the boolean `confirm_user_present == True` when `enabled` is true (L815-819). Nothing at the bridge verifies a human; the Python layer
  (`WriteModeManager.set_write_mode`) requires the flag from its caller and then PROVES the state by a second ping (does not trust the command echo).
- State: global `LEAN_WRITES_ENABLED` / `WRITE_MODE_ORIGIN` ("runtime_request" | "disabled" | "startup_environment"). Startup: `FL_BRIDGE_ENABLE_WRITES=1` env enables at load.
- Duration: until (a) `session.set_write_mode(enabled=false)` (refused while any LEAN_WRITE_COMMANDS job is still in `_jobs`, L824-833), (b) ANY `OnProjectLoad` status
  0/100/101 which sets `LEAN_WRITES_ENABLED=False`, origin "disabled" (L7286-7292) - this also cancels env-enabled mode; reload of the script re-reads the env, or
  (c) script reload/FL restart (module globals reset). Write mode is not persisted anywhere.
- Gate effect: when off, any command outside READ_ONLY | SESSION_CONTROL | NAVIGATION is refused with `... is locked read-only ... command 'x' is prohibited` plus the `available` list,
  before the handler is called. `ping` reports `verified_writes_enabled`, `bridge_mode` (write_test|read_only), `write_mode_origin`, `startup_write_mode_enabled`,
  `plugin_parameter_identity_guard_version` (1), `mixer_plan_guard_version` (2), `project_load_epoch`, `piano_roll_navigation`, `plugin_display_units`.

### Session fingerprint / epoch (L227-236, L6267-6335)
- `SESSION_FINGERPRINT` = 32 hex = `%016x(pid)` + `%016x(time_ns nonce + project_epoch)`. Stable until a project load event; `_rotate_project_epoch` runs on
  PL_Start (status 0, after cleanup) and on PL_LoadOk/PL_LoadError (100/101); the previous 16 fingerprints are kept (`_previous_sessions`).
- During loading (`_project_loading`) every command except `ping` is refused. In-flight generators are closed and their clients get
  "the project changed while this command was in flight; its outcome is unknown and it was not resumed" (with `mixer_outcome` / `parameter_outcome` interrupted/unknown).
  Pending jobs whose captured `job.session_fingerprint` no longer matches are closed in `_advance_jobs` (L6522-6538).
- The fingerprint identifies a bridge/project epoch. It does NOT prove the FLP path, and edits by the user inside the same project do not change it.
- Per-command `session_fingerprint` arg: `_check_session_precondition` (L2857): omitted/null => skipped; non-string or mismatch => ValueError "session precondition failed".
- Transport-level `target_session` (request envelope): validated as 32 hex; for a PREVIOUS epoch the bridge answers `stale_target_session` (`handler_entered:false`) without
  running anything; for an unknown/other live instance it stays silent (shared MIDI bus); equal => runs. `BridgeClient` sets it from the ping identity for every non-ping call.

### Request token / response identity (L6371-6381, L6413-6435; client L1447-1508)
- Envelope: `{id, cmd, args, client_session (32 lowercase hex), request_token ("<client_session>-<n>", 34..64 chars), [target_session]}`. `client_session` and `request_token`
  must be supplied together; otherwise refused. Both are echoed in the response. When `BRIDGE_SOURCE_SHA256` is injected the response also carries
  `response_identity_version:1`, `bridge_session`, `bridge_source_sha256` (absent in the repository copy).
- Client rejects replies whose id/client_session/request_token differ, or whose identity differs from the ping-bound peer (`BridgeResponseIdentityError`: dropped, never replayed).
- On MIDI, a NEW correlated request makes the bridge abandon every pending job (`del _jobs[:]`, generators closed) and clear the outbox (L7207-7223): a still-running write
  from an earlier timed-out client is cut off mid-operation (no rollback).

### Per-tick budget and chunked jobs
- `OnIdle` (~20 ms): `_pump` (at most `MAX_COMMANDS_PER_TICK=8` requests polled; MIDI responses 1 frame/tick on Windows, `MAX_SYSEX_PER_TICK`), `_cleanup_active_notes`, then
  `_advance_jobs` = ONE `next()` of ONE job per tick, round-robin (L6517-6567). `MAX_PENDING_JOBS=32` (else "bridge command queue is full"); MIDI ready queue 16.
- A handler that is a generator is wrapped in `_Job`; its body does not start until the NEXT tick. Every `yield` hands FL one idle tick; writes are therefore read back on a
  later tick (`_write_and_read_back` L3144: write -> yield -> read; WRITE_ATTEMPTS=2). Non-generator handlers (`session.set_write_mode`,
  `channels.rerollLoopStarterLoop`) run completely inside `_pump`.
- Bounds: 1 job chunk/tick; scans `TRACKS_PER_TICK=12`, `PARAMS_PER_TICK=64`, `CHANNELS_PER_TICK=8`, `PATTERNS_PER_TICK=64`, `PLAYLIST_TRACKS_PER_TICK=32`, `PRESETS_PER_TICK=32`;
  `sequencer.set` atomic section <= `SEQUENCER_WRITE_CALL_BUDGET=320` API calls; request <= 256 KiB, response <= 4 MiB.
- Errors in a job become `{ok:false,error:"Type: msg",trace,parameter_outcome|mixer_outcome}`; unserialisable results become an error (`_queue`).

### Client behaviour for writes (`bridge_client.py`)
- `BridgeClient.call` serialises all calls with one lock (L1334). Only `IDEMPOTENT_READ_COMMANDS` (the 21 read commands, L165-187) may be replayed (max 1 reconnect).
  Every other command (all writes, `session.set_write_mode`, `creative.prepare_piano_roll`) is sent exactly once: a link failure/timeout/malformed envelope => transport dropped and
  `BridgeUnavailableError("... not replayed because it is not an allowlisted idempotent read; its outcome may be unknown")` (L1400-1405).
- Command-level rejection (`ok:false`) => `BridgeError` carrying `parameter_outcome` / `mixer_outcome` (kept only if `command` and `request_id` match, L1499-1506); a stale target =>
  `BridgeStaleTargetError`; identity mismatch => `BridgeResponseIdentityError`. None is retried.
- Timeouts: `FL_BRIDGE_TIMEOUT` default 30 s (TCP/file deadline; MIDI = idle deadline reset by reply progress, hard deadline `min(5*timeout, 180)` s). A timeout is treated as UNKNOWN for writes.
  `check_budget()` (request_budget) aborts before dispatch when the RPC budget is spent.
- Python writer layers add: fresh `ping` per write, write-mode check, session binding (`session_binding_source`), echo checks (session/applied flags/command), capability checks
  (plan guard v1/v2, identity guard v1, display units), proof checks (`mixer_identity.proof_metadata`, `parameter_identity.proof_metadata`), and never retry.
- Broker (`studio_mcp/write_policy.py` `validate`, audit/WRITE-GUARDS.md): for tools exposing `session_fingerprint` -> explicit 32-hex session; `expected_before`/`expected_current` mandatory and
  non-empty (0/False/"" count as values); `target_fingerprint` (64 hex) mandatory where the schema has it; channel mix/solo/pitch/identity/route need `expected_before.channel_fingerprint`;
  parameter writes need `expected_before.target_fingerprint` + `parameter_name` and runtime guard v1; the 14 mixer/route tools need `expected_before.mixer_target` (+ `mixer_destination_target` for sends,
  guard v2); batch items need per-item guards; one job cannot mix sessions; checked at submit and again before dispatch; an unknown outcome stops dependent work.

### Piano-roll note writing is NOT a bridge command (`creative.py`)
The bridge only has `creative.prepare_piano_roll` (navigation: select channel + pattern, open/show Piano Roll; no undo, no project change; allowed without write mode) and
`creative.piano_roll_target` (read). Notes are written by a separate FL Piano-Roll Python script:
1. **Arm once (`PIANO_ROLL.bridge_action`, L2178-2244)**: `prepare` atomically (ASCII, `tempfile`+`os.replace`, L1287) writes the fixed `Postfader_Apply.pyscript` bootstrap into
   `<FL user data>/Settings/Piano roll scripts/Postfader/` (override `POSTFADER_PIANO_ROLL_SCRIPTS_DIR`, L1273) containing a request id and an HMAC secret. The USER must open a Piano Roll and run
   Scripts > Postfader > Postfader Apply once; `confirm(confirm_user_ran_script=true)` waits for an authenticated arming receipt file. Armed state lasts for the MCP process only.
2. **Write (`write_piano_roll_notes`, L2475-2716)** under `_PIANO_ROLL_DISPATCH_LOCK`: `require_armed` -> `_target_piano_roll` (the `creative.prepare_piano_roll` bridge call with the fresh/caller
   session and optional `target_fingerprint`, after `_writable_preflight` => write mode must be ON) -> generate `_notes_script` (notes literal, mode append|replace, request id, requested digest,
   receipt path, secret; <=2048 notes) and atomically overwrite the SAME script file -> `_trigger_piano_roll_shortcut`.
3. **Trigger = desktop input**: `_trigger_piano_roll_shortcut` (L2340-2472) returns `hotkey_dispatched=false, error="Desktop input is disabled by policy"` unless env `FL_BRIDGE_ALLOW_DESKTOP_INPUT == "1"`
   (also disabled when `FL_BRIDGE_SANDBOXED=1`). The broker starts the PostFader backend with `FL_BRIDGE_ALLOW_DESKTOP_INPUT='0'` (studio_mcp/server.py L48), so through the broker NOTHING is typed and notes are
   not applied. When enabled: Windows enumerates windows for a title containing "FL Studio", `ShowWindow`, Alt-key trick + `SetForegroundWindow`, verifies foreground, then `keybd_event` Ctrl+Alt+Y (global focus
   and keyboard); macOS uses `osascript` System Events. `auto_trigger=False` only writes the script and returns `prepared_for_manual_run` (nothing applied, nothing verified).
4. **Receipts**: the FL script (`flpianoroll`) clears (replace) or appends notes with `score.addNote`, recomputes the score signature digest and writes an HMAC-SHA256 receipt JSON (`xb` create-only). The host
   waits `PIANO_ROLL_RECEIPT_WAIT_SECONDS=2.0` (`_await_piano_roll_receipt`), validates envelope/HMAC/request id/digests/counts, then writes a read-only persistence script, re-targets the editor, fires the hotkey
   AGAIN and requires a second authenticated receipt (`_await_persistence_receipt`). Only both together give `status=script_runtime_verified`, `application_verified=true`; otherwise
   `hotkey_dispatched_unverified` / `hotkey_not_dispatched` with "Do not issue another Piano Roll mutation". No undo point is created by the host; no bridge write-mode command is involved in the note write itself.
5. `transform_piano_roll` (L2719+) follows the same script/hotkey/receipt pattern.

## Per-command contracts
### `arrangement.add_markers`
Handler `cmd_arrangement_add_markers` (L6069-6146).
- **args**
  - `markers` (list[{time_ticks:int, name:str}]; required; range 1..32) - L6077-6101: 1..32 entries each exactly {time_ticks, name}; time_ticks int 0..2147483647; name non-blank text <=64
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: none; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted
  - omitted `expected_before`: not supported - silently ignored (never read)
  - omitted `state`: refused while playing or recording
- **effect**: arrangement.addAutoTimeMarker(ticks, name) per marker after _save_undo
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; only the name count is verified; marker TIMES cannot be read back; verified is hard-coded False. Result keys: command, requested[{time_ticks,name,time_hint}], before_marker_names, after_marker_names, names_verified, times_verified(False), verification_status, verified(False ALWAYS), undo_point_created, session_fingerprint, session_precondition_applied, project_saved
- **refusal**: zero_entry: validation, playing/recording checks precede _save_undo; error_shape {ok:false,error,trace} | failed_after_mutation: names_verified=false in a successful reply
- **independent_read**: none
- **undo**: yes (_save_undo)
- **python_caller_today**: creative.add_section_markers (creative.py L3069): 1..32 markers, _writable_preflight, project.info for ppq/pulses_per_bar/numerator, converts bar/beat to ticks, sends session, validates echoed session; no replay
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)
- **doubt**: no independent read command for markers was found in READ_ONLY_COMMANDS.

### `automation.record_value`
Handler `cmd_automation_record_value` (L6206-6273).
- **args**
  - `target_kind` (str; required; enum ['mixer', 'channel']) - _automation_target L6153
  - `target_index` (int; required) - mixer: via _lean_track (master refused unless allow_master); channel: _channel_index
  - `property` (str; required; enum ['mixer: volume|pan|stereo_separation', 'channel: volume|pan']) - L6178, L6199
  - `index_scope` (str; optional; enum ['global']) - required (must be 'global') for target_kind=channel
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `value_normalized` (number; required; range 0.0..1.0) - _lean_value L6212
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (number|null; optional; range 0.0..1.0) - L6221-6228: a normalized number (NOT an object), tol 1e-4 against the control's normalized value (pan/stereo mapped (v+1)/2)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"shape": "bare number 0..1, tol 1e-4"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped
  - omitted `expected_before`: skipped
  - omitted `state`: REFUSED unless transport is playing AND recording (L6215-6218)
- **effect**: general.processRECEvent(event_id, round(value*FromMIDI_Max(65536)), REC_MIDIController) where event_id = REC base + mixer.getTrackPluginId(track,0) / channels.getRecEventId(ch,True); after _save_undo
- **readback**: by_handler=True; tolerance=0.002; spans idle ticks=True; reads the controlled value back (control_value_verified); the automation clip/point itself is unobservable; verified hard-coded False. Result keys: command, target_kind, target_index, property, event_id, controller_value, process_rec_event_result, requested_normalized, before_normalized, after_normalized, control_value_verified, capture_conditions_held, song_position_before_ticks, song_position_after_ticks, automation_event_recorded(None), automation_event_verification, verified(False ALWAYS), undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied, project_saved
- **refusal**: zero_entry: validation, transport state and expected_before precede _save_undo; error_shape {ok:false,error,trace} | failed_after_mutation: n/a: success reply always verified=false
- **independent_read**: `mixer.track | channels.list` -> volume / pan / stereo_sep (mixer) or volume / pan (channel); pan mapped (v+1)/2 in this command's normalised numbers (args: {'track/channel': 'target_index'})
- **undo**: yes (_save_undo) for the control value; the recorded clip is not observable
- **python_caller_today**: creative.record_automation_value (creative.py ~L3140-3196): arg validation, _writable_preflight, sends session (+index_scope global for channel, allow_master), expected_before only as a bare float; validates echoed session
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)
- **doubt**: automation point existence cannot be read back.

### `channel.route_to_mixer`
Handler `cmd_channel_route_to_mixer` (L5213-5250); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `destination` (int; required; range -1..min(mixer.getTrackInfo(TN_LastIns), trackCount-1)) - L5216-5229: strict int; -1 = unassigned; else live mixer track up to last insert
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - keys mixer_destination (int exact), channel_fingerprint, mixer_target ({track_index,name,color_rgba} of the DESTINATION track; needs session_fingerprint; refused for destination -1)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["mixer_destination", "channel_fingerprint", "mixer_target"], "rules": "mixer_target stripped before _expect_channel (L4968); mixer_destination_target is refused ('this operation has no send destination')"}; identity args: ['expected_before.channel_fingerprint', 'expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped; mixer_target without session => refused (L3282)
  - omitted `expected_before / channel_fingerprint / mixer_target`: skipped
  - omitted `always_on`: _mixer_operation pins the channel source (name,colour,type) and destination mixer track (index,name,colour) across ticks regardless of caller args (guard L3305-3312)
- **effect**: channels.setTargetFxTrack(ch, destination, True)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, channel, index_scope, requested, before{mixer_destination,channel_fingerprint}, after, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: as mixer commands: failures in the outer wrapper (session, channel anchor, destination anchor, planned identity) => mixer_outcome status refused/not_executed; validation in the handler body => status interrupted/unknown although nothing was changed. | failed_after_mutation: anchor drift during the tick => 'channel source metadata changed during routing; outcome may be partial' | error_shape: mixer_outcome as for mixer.*
- **independent_read**: `channels.list` -> mixer_track (== mixer destination) (channels[i]; i == channel; pass global_count=true or no args) (args: {'channel': 'channels[].index'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.route_channel_to_mixer (performance.py L2614) -> _call (L1544-1592): fresh handshake session always bound, mixer_identity checks + proof; broker requires expected_before.channel_fingerprint AND mixer_target (write_policy.py: CHANNEL_IDENTITY_TOOLS, LEGACY_MIXER_PLAN_TOOLS)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru'). (channel route row)

### `channel.select`
Handler `cmd_channel_select` (L5118-5156).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `exclusive` (bool; required; enum [True]) - L5120: must be exactly True
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {selected_channel_indices: sorted unique non-negative int list} must equal live selection exactly
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["selected_channel_indices"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `note`: no channel_fingerprint support here
- **effect**: channels.selectOneChannel(ch, True)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; verified = selected channel list == [channel]. Result keys: command, channel, index_scope, exclusive, requested, before(list), after(list), verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `channels.list` -> selected (set of true) (channels[i]; i == channel; pass global_count=true or no args) (args: {'channel': 'channels[].index'})
- **undo**: no
- **python_caller_today**: performance.TrackBController.select_channel (performance.py L2479) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `channel.set_identity`
Handler `cmd_channel_set_identity` (L5159-5210).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `name` (str; optional) - L5163-5168: text, len<=64 (MAX_CHANNEL_NAME_LENGTH)
  - `color` (int; optional; range 0..4294967295) - _fl_color_argument
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - keys name (exact text), color (low 24 bits), channel_fingerprint
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["name", "color", "channel_fingerprint"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated); channel_fingerprint (text) compared first (_expect_channel L4967-5001)"}; identity args: ['expected_before.channel_fingerprint']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `args`: name and/or color required (L5175)
  - omitted `expected_before.channel_fingerprint`: skipped (only checked when present in expected_before); channel_fingerprint = sha256 of canonical JSON {channel_index, channel_type_code, color, generator_name, mixer_destination, name, scope} (L2522-2571). It does NOT cover volume/pan/mute/solo/pitch.
- **effect**: channels.setChannelName(ch, name, True) / channels.setChannelColor(ch, signed32, True)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, channel, index_scope, requested, before{name,color,channel_fingerprint}, after, verified_fields, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `channels.list` -> name / color (channels[i]; i == channel; pass global_count=true or no args) (args: {'channel': 'channels[].index'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.set_channel_identity (performance.py L2522) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `channel.set_mix`
Handler `cmd_channel_set_mix` (L5009-5059).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `volume` (number; optional; range 0.0..1.0) - _finite_number L5013; only if key present
  - `pan` (number; optional; range -1.0..1.0) - L5015
  - `muted` (bool; optional) - L5017
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - keys volume_normalized (tol 1e-4 vs channel volume), pan (1e-4), muted (bool), channel_fingerprint
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["volume_normalized", "pan", "muted", "channel_fingerprint"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated); channel_fingerprint (text) compared first (_expect_channel L4967-5001)"}; identity args: ['expected_before.channel_fingerprint']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `args`: at least one of volume/pan/muted required (L5018)
  - omitted `expected_before.channel_fingerprint`: skipped (only checked when present in expected_before); channel_fingerprint = sha256 of canonical JSON {channel_index, channel_type_code, color, generator_name, mixer_destination, name, scope} (L2522-2571). It does NOT cover volume/pan/mute/solo/pitch.
- **effect**: channels.setChannelVolume(ch, v, PICKUP_NONE, True) / setChannelPan(ch, p, PICKUP_NONE, True) / muteChannel(ch, int, True); one setter each, single write (no retry); after _save_undo
- **readback**: by_handler=True; tolerance=0.0001; spans idle ticks=True; single yield then channels.listing summary; verified = all requested fields match. Result keys: command, channel, index_scope, requested, before{volume,pan,muted,channel_fingerprint}, after{...}, verified_fields, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `channels.list` -> volume (normalized), pan, muted (channels[i]; i == channel; pass global_count=true or no args) (args: {'channel': 'channels[].index'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.set_channel_mix (performance.py L2281) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `channel.set_pitch`
Handler `cmd_channel_set_pitch` (L5089-5115).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `pitch` (number; required; range -1.0..1.0) - _finite_number L5091 (normalized)
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - keys pitch_normalized (tol 1e-4), channel_fingerprint
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["pitch_normalized", "channel_fingerprint"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated); channel_fingerprint (text) compared first (_expect_channel L4967-5001)"}; identity args: ['expected_before.channel_fingerprint']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `expected_before.channel_fingerprint`: skipped (only checked when present in expected_before); channel_fingerprint = sha256 of canonical JSON {channel_index, channel_type_code, color, generator_name, mixer_destination, name, scope} (L2522-2571). It does NOT cover volume/pan/mute/solo/pitch.
- **effect**: channels.setChannelPitch(ch, pitch, 0, PICKUP_NONE, True)
- **readback**: by_handler=True; tolerance=0.0001; spans idle ticks=True. Result keys: command, channel, index_scope, requested, before{pitch,pitch_semitones,pitch_range,channel_fingerprint}, after, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `channels.list` -> pitch (normalized), pitch_semitones, pitch_range (channels[i]; i == channel; pass global_count=true or no args) (args: {'channel': 'channels[].index'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.set_channel_pitch (performance.py L2430) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `channel.set_solo`
Handler `cmd_channel_set_solo` (L5062-5086).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `soloed` (bool; required) - _strict_bool_arg L5064
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - keys soloed (bool), channel_fingerprint
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["soloed", "channel_fingerprint"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated); channel_fingerprint (text) compared first (_expect_channel L4967-5001)"}; identity args: ['expected_before.channel_fingerprint']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `expected_before.channel_fingerprint`: skipped (only checked when present in expected_before); channel_fingerprint = sha256 of canonical JSON {channel_index, channel_type_code, color, generator_name, mixer_destination, name, scope} (L2522-2571). It does NOT cover volume/pan/mute/solo/pitch.
- **effect**: channels.soloChannel(ch, int(soloed), True) (single write)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, channel, index_scope, requested, before{soloed,channel_fingerprint}, after, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `channels.list` -> solo (channels[i]; i == channel; pass global_count=true or no args) (args: {'channel': 'channels[].index'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.set_channel_solo (performance.py L2385) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `channel.trigger_note`
Handler `cmd_channel_trigger_note` (L5782-5860).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `note` (int; required; range 0..127) - L5788-5795 strict int
  - `velocity` (int; required; range 1..127)
  - `duration_ms` (int; optional; default 250; range 20..5000)
  - `midi_channel` (int; optional; default -1; range -1..15)
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {channel_fingerprint: text exact} only
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["channel_fingerprint"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `overlap`: refused if the same channel/note/midi_channel audition is still sounding (L5807-5817)
- **effect**: channels.midiNoteOn(ch, note, velocity, midi_channel) then, after duration ticks (20 ms/tick), channels.midiNoteOn(ch, note, 0, midi_channel) as note-off; note-off guaranteed by a finally block and registry (_cleanup_active_notes, OnDeInit, project load)
- **readback**: by_handler=False; tolerance=None; spans idle ticks=True; reports delivery of note-on/off only; no audio/state readback. Not a project mutation. Result keys: command, channel, index_scope, note, velocity, duration_ms, midi_channel, dispatched, note_off_sent, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: none
- **undo**: no; audible side effect only, no project change
- **python_caller_today**: performance.TrackBController.trigger_note (performance.py L3456) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)
- **doubt**: no independent read exists (live audition); peaks via mixer.peaks could show signal but is not a contract.

### `channels.rerollLoopStarterLoop`
Handler `cmd_channels_reroll_loop_starter_loop` (L5863-5922).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {channel_fingerprint: text exact} only
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["channel_fingerprint"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: ['expected_before.channel_fingerprint']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `unknown_args`: refused (L5871-5879)
- **effect**: channels.rerollLoopStarterLoop(ch, True) after _save_undo; dispatch only (exception after the call is swallowed into warnings, never retried)
- **readback**: by_handler=False; tolerance=None; spans idle ticks=None; synchronous (non-generator): no idle-tick separation; verified is ALWAYS false. Result keys: command, channel, index_scope, before_channel_fingerprint, after_channel_fingerprint, dispatched, identity_verified(False), verified(False always), verification_basis('dispatch_only_no_identity_readback'), undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied, project_saved, warnings
- **refusal**: zero_entry: validation/fingerprint errors precede _save_undo | failed_after_mutation: dispatch exception => ok:true with dispatched=false and a warning 'outcome is unknown' (a call-site exception does not become an error response) | error_shape: {ok:false,error,trace}
- **independent_read**: `channels.list` -> channels[i].channel_fingerprint (sound identity itself is NOT observable) (args: {'channel': 'channel'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.reroll_loop_starter_loop (performance.py L1775) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found live; audit/REMOTE-NATIVE-RECHECK-20261024.md and STAGE1R-NATIVE-REVIEW.md discuss it as dispatch-only; findings.json F09 'implemented_indirect_unverified'
- **doubt**: sound choice cannot be verified; fingerprint does not cover loop identity.

### `creative.prepare_piano_roll`
Handler `cmd_creative_prepare_piano_roll` (L5954-6066).
- **args**
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `pattern` (int; required; range 1..patterns.patternMax()) - L5962-5965 strict int
  - `target_fingerprint` (str|null; optional) - L5967-5987: 64 lowercase hex; compared with _plugin_observation(channel_generator).target_fingerprint before AND after (L6033-6038); omitted => skipped
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
- **guards**: write_mode=False; session arg `session_fingerprint`; expected_before: none; identity args: ['target_fingerprint']; omitted guard => **skipped**
  - omitted `write_mode`: NOT required: command is in NAVIGATION_COMMANDS (allowed while bridge is read-only)
  - omitted `session_fingerprint`: skipped when omitted
  - omitted `target_fingerprint`: skipped when omitted; result.target_fingerprint is then null
  - omitted `note`: expected_before is silently ignored (not read)
- **effect**: patterns.jumpToPattern(p); channels.selectOneChannel(ch, True); ui.openEventEditor(channels.getRecEventId(ch, True)+REC_Chan_PianoRoll, EE_PR) (explicit global index since 19.11.2026; skipped when already the visible matching target) else ui.showWindow(widPianoRoll); recovery ui.showWindow if still hidden. Transient UI state only - no undo point, project not modified
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; selected_target_verified = after_channels==[channel] and after_pattern==pattern. Result keys: command, channel_index, target_fingerprint, pattern_number, before_channel_indices, after_channel_indices, before_pattern_number, after_pattern_number, piano_roll_visible_before, piano_roll_visible_after, selected_target_verified, piano_roll_visibility_verified, session_fingerprint, session_precondition_applied, project_saved
- **refusal**: zero_entry: all validation before jumpToPattern; fingerprint changed during prepare => error after selection already changed (selection is transient UI state) | error_shape: {ok:false,error,trace}
- **independent_read**: `creative.piano_roll_target` -> channel_indices, pattern_number, piano_roll_visible (args: {})
- **undo**: no (UI selection only)
- **python_caller_today**: creative._target_piano_roll (creative.py L2289-2337): validates channel>=0, pattern 1..999, optional 64-hex target_fingerprint; either navigation_only (ping + piano_roll_navigation flag, no write mode needed) or _writable_preflight (write mode + session); always sends the fresh session, index_scope='global'; validates receipt (PianoRollTargetReceipt) and echoed target_fingerprint
- **native_evidence**: audit/SYSTEM-STATUS-20261107.md row 'Nuty w aktywnym Piano Roll' (live note writing + independent read; activation of the script after start required)

### `mixer.select_track`
Handler `cmd_mixer_select_track` (L3630-3652); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (int|object|null; optional) - _expect_number tol=0.0 against mixer.trackNumber() (currently active track)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "int exact equal to currently active track (tol 0)", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.setActiveTrack(track)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; verified = mixer.trackNumber() == track (int). Result keys: command, undo_point_created(None), track, requested, before, after, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> selected (isTrackSelected; see doubt) (args: {'track': 'track'})
- **undo**: no: undo_point_created=None (transient UI state, no _save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.select_mixer_track -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_select_mixer_track (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').
- **doubt**: independent read of the ACTIVE track number is not verified; mixer.track.selected reflects isTrackSelected which may differ.

### `mixer.set_arm`
Handler `cmd_mixer_set_arm` (L3540-3573); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `armed` (bool; required) - _lean_bool
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (bool|object|null; optional) - _expect_bool
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "bool equal to mixer.isTrackArmed", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.armTrack(track) - TOGGLE-ONLY native call, issued exactly once and only when live state differs from `armed`; never retried (L3556-3559)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; one yield then single read; no second attempt. Result keys: command, undo_point_created, track, requested, before, after, verified, toggle_dispatched, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}} | extra: Live arm state unreadable => ValueError 'FL did not report the mixer recording-arm state' (L3549). No-op when already in requested state (no FL call, no undo point, toggle_dispatched=false).
- **independent_read**: `mixer.track` -> armed (args: {'track': 'track'})
- **undo**: yes only when it toggles; otherwise undo_point_created=False
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_arm -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_arm (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_color`
Handler `cmd_mixer_set_color` (L3576-3601); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `color` (int; required; range 0..4294967295) - _fl_color_argument L459-464 (L3581): strict int, 0..0xFFFFFFFF, converted to signed 32-bit for FL
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (int|object|null; optional) - _expect_color: int 0..0xFFFFFFFF; compares only low 24 bits (0x00BBGGRR); high byte owned by FL
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "colour int, low 24 bits compared", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279). value must equal mixer_target.color_rgba (low 24 bits) else refused (L3298)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
  - omitted `anchor_note`: this command's own colour edit is excluded from the cross-tick anchor (ignore=('color',))
- **effect**: mixer.setTrackColor(track, signed32 colour)
- **readback**: by_handler=True; tolerance=RGB 24 bits exact; spans idle ticks=True. Result keys: command, undo_point_created, track, requested, before, after, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> color (FL raw int; compare low 24 bits) (args: {'track': 'track'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_color -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_color (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_eq`
Handler `cmd_mixer_set_eq` (L3655-3705); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `band` (int; required; range 0..band_count-1 (mixer.getEqBandCount, default 3)) - L3663-3666 strict int
  - `gain` (number|null; optional; range 0.0..1.0) - L3668
  - `freq` (number|null; optional; range 0.0..1.0) - L3670
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - _expect_eq L2933-2964: dict with only gain_normalized and/or freq_normalized (tol 1e-4 each); unknown key / neither => refused; planned form is the same dict plus mixer_target (stripped before check, L3303)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["gain_normalized", "frequency_normalized", "mixer_target"], "tolerance": 0.0001}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.setEqGain(track, band, gain) and/or mixer.setEqFrequency(track, band, freq); at least one of gain/freq required (L3672)
- **readback**: by_handler=True; tolerance=0.0001; spans idle ticks=True; each field its own write+yield+read; verified = all(fields). Result keys: command, undo_point_created, track, band, requested, before, after, verified, verified_fields, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> eq.bands[band].gain / .freq (normalized) and gain_db / freq_hz (args: {'track': 'track'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_track_eq -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_track_eq (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_mute`
Handler `cmd_mixer_set_mute` (L3486-3511); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `muted` (bool; required) - _lean_bool L2815: must be a real bool
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (bool|object|null; optional) - _expect_bool: must be bool, compared by equality; unknown (None) live state => refused
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "bool equal to mixer.isTrackMuted", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.muteTrack(track, 1|0) explicit state (never toggle)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, undo_point_created, track, requested, before, after, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> muted (args: {'track': 'track'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_mute -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_mute (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_name`
Handler `cmd_mixer_set_name` (L3827-3862); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `name` (str; required) - L3836-3840: required, must be str; '' restores FL default name
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (str|object|null; optional) - _expect_text exact equality to live name; planned form needs value == mixer_target.name (L3296)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "exact string equal to mixer.getTrackName", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
  - omitted `anchor_note`: own name edit excluded from anchor (ignore=('name',)); no max length enforced by handler
- **effect**: mixer.setTrackName(track, name)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; '' => any non-empty answer counts. Result keys: command, undo_point_created, track, requested, before, after, restored_default, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> name (args: {'track': 'track'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_name -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_name (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_pan`
Handler `cmd_mixer_set_pan` (L3460-3483); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `value` (number; required; range -1.0..1.0) - _lean_value L3464
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (number|object|null; optional) - _expect_number tol 1e-4 / planned form
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "number tol 1e-4 on getTrackPan", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.setTrackPan(track, value)
- **readback**: by_handler=True; tolerance=0.0001; spans idle ticks=True. Result keys: command, undo_point_created, track, requested, before, after, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> pan (-1..1) (args: {'track': 'track'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_pan -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_pan (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_send`
Handler `cmd_mixer_set_send` (L3873-3913); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `to` (int; required; range 0..125) - _send_destination L3865: strict int, live range, must not equal source track; master (0) allowed as destination
  - `enabled` (bool; required) - _lean_bool
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (bool|object|null; optional) - _expect_bool on getRouteSendActive; planned form may add mixer_destination_target (checked at L3289-3290)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "bool", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
  - omitted `anchors`: both source and destination (index,name,colour) are pinned across ticks
- **effect**: mixer.setRouteTo(track, to, 1|0) then mixer.afterRoutingChanged()
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, undo_point_created, track, to, requested, before, after, level, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> routes[] (entry with to==dest present => active) and routes[].level (args: {'track': 'track', 'to': 'routes[].to'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_send -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_send (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_send_level`
Handler `cmd_mixer_set_send_level` (L3916-3958); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `to` (int; required; range 0..125) - _send_destination L3865: strict int, live range, must not equal source track; master (0) allowed as destination
  - `value` (number; required; range 0.0..1.0) - _lean_value L3931 (0.8 unity)
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (number|object|null; optional) - _expect_number tol 1e-4 on getRouteToLevel; planned form optionally with mixer_destination_target
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "number tol 1e-4", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.setRouteToLevel(track, to, value); refused if route not active ('create the route first with mixer.set_send', L3933-3937)
- **readback**: by_handler=True; tolerance=0.0001; spans idle ticks=True. Result keys: command, undo_point_created, track, to, requested, before, after, send_active, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> routes[].level where routes[].to == to (args: {'track': 'track', 'to': 'to'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_send_level -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_send_level (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_solo`
Handler `cmd_mixer_set_solo` (L3514-3537); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `soloed` (bool; required) - _lean_bool
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (bool|object|null; optional) - _expect_bool
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "bool equal to mixer.isTrackSolo", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.soloTrack(track, 1|0)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, undo_point_created, track, requested, before, after, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> solo (args: {'track': 'track'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_solo -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_solo (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_stereo_separation`
Handler `cmd_mixer_set_stereo_separation` (L3604-3627); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `stereo_separation` (number; required; range -1.0..1.0) - _lean_value L3608
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (number|object|null; optional) - _expect_number tol 1e-4 (note: readback tolerance is wider)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "number tol 1e-4 (MIXER_READBACK_TOLERANCE) on getTrackStereoSep", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.setTrackStereoSep(track, value)
- **readback**: by_handler=True; tolerance=0.0078135; spans idle ticks=True; STEREO_SEPARATION_READBACK_TOLERANCE = 1/128+1e-6 because FL quantizes to 1/64 steps (L2776). Result keys: command, undo_point_created, track, requested, before, after, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> stereo_sep (args: {'track': 'track'})
- **undo**: yes (_save_undo)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_stereo_separation -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_stereo_separation (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_volume`
Handler `cmd_mixer_set_volume` (L3340-3370); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `value` (number; required; range 0.0..1.0) - _lean_value L2799-2812: bool refused, must be finite, within 0..1 else refused
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (number|object|null; optional) - L2876 _expect_number (tol 1e-4 on normalized volume) or MIXER_PLAN planned form {value, mixer_target}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"bare": "number, |live-expected|<=1e-4 (MIXER_READBACK_TOLERANCE) on mixer.getTrackVolume normalized", "planned": "{'value': <scalar>, 'mixer_target': {'track_index':int,'name':str,'color_rgba':int}, optional 'mixer_destination_target' (send cmds only)}; exactly these keys (L3293-3295). mixer_target must equal live (index, name, colour RGB bits) else refused 'planned mixer target precondition failed; no handler step executed' (L3270-3279)."}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: mixer.setTrackVolume(track, value, PICKUP_NONE=0) after general.saveUndo via _save_undo
- **readback**: by_handler=True; tolerance=0.0001; spans idle ticks=True; _write_and_read_back L3144: write, yield 1 idle tick, read mixer.getTrackVolume; up to WRITE_ATTEMPTS=2 write+read cycles; verified = |after-requested|<=1e-4. Result keys: command, undo_point_created, track, requested, before, after, before_db, after_db, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> volume (normalized 0..1; 0.8 = 0 dB) and volume_db (args: {'track': 'track'})
- **undo**: yes: _save_undo('Universal Bridge: volume track N') -> undo_point_created True/False/None (None = FL would not say)
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_volume -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_volume (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `mixer.set_volume_db`
Handler `cmd_mixer_set_volume_db` (L3373-3457); wrapped by _mixer_operation (L3227-3337).
- **args**
  - `track` (int; required; range 0..125) - _lean_track L2785 -> _mixer_track_index L489: strict int (bool/float/str refused), 0..live count-1 (<=125); index 0 (master) refused unless allow_master=true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `volume_db` (number; required; range -60.0..6.0) - _finite_number L4533 (L3377)
  - `tolerance_db` (number; optional; default 0.1; range 0.01..1.0) - L3378
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - L3383-3406: object with only keys volume_normalized (0..1, tol 1e-4), volume_db (-200..12, tol=tolerance_db), mixer_target; at least one of the first two; unknown key or neither => refused
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["volume_normalized", "volume_db", "mixer_target"], "tolerance": {"volume_normalized": 0.0001, "volume_db": "tolerance_db (default 0.1 dB)"}, "planned": "same dict incl. mixer_target (key left in place, L3293)"}; identity args: ['expected_before.mixer_target']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped (guard only applied when supplied)
  - omitted `expected_before`: skipped
  - omitted `expected_before.mixer_target`: skipped; BUT the handler always captures the live track anchor (index,name,color) at entry and re-checks it before/after every tick (_mixer_operation guard L3305-3312), so a change of that track's name/colour mid-operation aborts it regardless of caller args
  - omitted `planned_identity_requires_session`: mixer_target / mixer_destination_target supplied WITHOUT session_fingerprint => refused 'planned mixer identity requires an explicit observed session' (L3282-3283)
- **effect**: binary search (16 steps max) of mixer.setTrackVolume(track, candidate, PICKUP_NONE) with one yield per probe, reading mixer.getTrackVolume(track, 1) (dB) each tick; skipped (only one verifying yield) when already within tolerance
- **readback**: by_handler=True; tolerance=tolerance_db; spans idle ticks=True; verified = after_db finite and within tolerance_db of volume_db; -inf dB is reported as null => verified false. Result keys: command, undo_point_created, track, requested_db, tolerance_db, before, after, before_db, after_db, search_iterations, verified, session_fingerprint, session_precondition_applied, expected_before_applied, mixer_plan_guard_version, mixer_plan_precondition_applied, mixer_target_at_start, mixer_destination_at_start
- **refusal**: zero_entry: Refused before the handler generator is entered (mixer_outcome status=refused, outcome=not_executed, handler_steps_started=0): session_fingerprint mismatch (L2862), bad/absent track or master without allow_master (L2785-2796), planned mixer_target/destination mismatch or malformed (L3270-3300), send destination invalid / equals source (L3865-3870), project loading (L6468), write mode off (L6483). | after_entry_before_mutation: Per-handler validation (value range, wrong type, expected_before scalar mismatch, 'route does not exist') runs after the generator is entered, so mixer_outcome reports status=interrupted/outcome=unknown (started>=1) even though the message says 'nothing was changed' - the bridge's own label is conservative. Mutation (the FL setter) always comes AFTER _save_undo and all of these checks. | failed_after_mutation: ValueError 'mixer target metadata changed during operation; outcome may be partial; no retry or rollback' (L3312) or 'project session changed during mixer operation' (L3307); verified=false in the result (NOT an error) when readback never matched after WRITE_ATTEMPTS=2 writes. Pending job lost to project load => error 'outcome is unknown and it was not resumed' (L6529). | error_shape: {ok:false,error:'ValueError: ...',trace,mixer_outcome:{schema_version,command,verified:false,status,outcome,original_session,request_id,handler_steps_started,handler_yields_completed,stage,message}}
- **independent_read**: `mixer.track` -> volume_db (dB) and volume (normalized) (args: {'track': 'track'})
- **undo**: yes, only when a change is attempted (not when already within tolerance): undo_point_created False in no-op case
- **python_caller_today**: verified_writer.VerifiedWriter.set_mixer_volume_db -> _call_guarded (verified_writer.py L650-686); adds: local arg validation (_index/_normalized/_boolean, master refusal), fresh ping + write-mode check + compatibility check (_require_writable L613-641), ALWAYS sends the fresh handshake session_fingerprint (binding_source caller_supplied|fresh_handshake), mixer_identity.require_supported (planned target needs session from same observation, index match, plan guard v1/v2 advertised by ping), validates echoed session/applied flags/track echo, mixer_identity.proof_metadata (receipt must carry the planned identity), never retries. Broker tool name: fl_set_mixer_volume_db (studio_mcp/write_policy.py: planned mixer_target mandatory)
- **native_evidence**: audit/STAGE1O-NATIVE-MIXER.md (live FL 26.1.7.5654/API45 on a saved test copy, Studio MCP 0.4.22, bridge source 77a899b5...; success + later independent read + restore, plus native refusals with 0 handler entries) and audit/SYSTEM-STATUS-20261107.md row 'Mikser i routing'. That run used an earlier bridge source than the file hashed here; not re-run on this sha. Not race-tested (see doc 'Granice odbioru').

### `pattern.select`
Handler `cmd_pattern_select` (L5258-5280).
- **args**
  - `pattern` (int; required; range 1..patterns.patternMax() (<=999)) - _pattern_index L2611 strict int, 1..patternMax
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {current_pattern_number: int exact}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["current_pattern_number"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
- **effect**: patterns.jumpToPattern(pattern)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, requested, before, after, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `patterns.list` -> current_pattern (args: {})
- **undo**: no
- **python_caller_today**: performance.TrackBController.select_pattern (performance.py L2664) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `pattern.set_identity`
Handler `cmd_pattern_set_identity` (L5305-5357).
- **args**
  - `pattern` (int; required; range 1..patterns.patternMax() (<=999)) - _pattern_index L2611 strict int, 1..patternMax
  - `name` (str; optional) - text <=64 L5312
  - `color` (int; optional; range 0..4294967295)
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - keys name (exact), color (low 24 bits)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["name", "color"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `args`: name and/or color required
- **effect**: patterns.setPatternName / patterns.setPatternColor
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, pattern, requested, before{name,color}, after, verified_fields, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `patterns.list` -> patterns[pattern-1? i.e. entry with pattern==N].name / color (args: {'pattern': 'patterns[].pattern'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.set_pattern_identity (performance.py L2713) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: audit/SYSTEM-STATUS-20261107.md row 'Patterny i kroki perkusji' ('wczesniejsze live przygotowanie patternu'; general, no per-command record)

### `pattern.set_length`
Handler `cmd_pattern_set_length` (L5360-5385).
- **args**
  - `pattern` (int; required; range 1..patterns.patternMax() (<=999)) - _pattern_index L2611 strict int, 1..patternMax
  - `length` (int; required; range 1..4096) - L5362-5364 beats (MAX_PATTERN_LENGTH_BEATS)
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {length_beats: int exact}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["length_beats"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
- **effect**: patterns.setPatternLength(pattern, length)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, pattern, requested, before, after, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `patterns.list` -> patterns[].length where pattern==N (args: {'pattern': 'patterns[].pattern'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.set_pattern_length (performance.py L2808) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: audit/SYSTEM-STATUS-20261107.md row 'Patterny i kroki perkusji' ('wczesniejsze live przygotowanie patternu'; general, no per-command record)

### `playlist.set_identity`
Handler `cmd_playlist_set_identity` (L5403-5456).
- **args**
  - `track` (int; required; range 1..playlist.trackCount()) - _playlist_track_index L2704 strict int 1..count
  - `name` (str; optional) - text <=64 L5410
  - `color` (int; optional; range 0..4294967295)
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - keys name (exact), color (low 24 bits)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["name", "color"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `args`: name and/or color required
- **effect**: playlist.setTrackName / playlist.setTrackColor
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, track, requested, before{name,color}, after, verified_fields, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `playlist.list` -> tracks[].name / color where track==N (args: {'track': 'tracks[].track'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.set_playlist_track_identity (performance.py L2861) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `playlist.set_state`
Handler `cmd_playlist_set_state` (L5459-5508).
- **args**
  - `track` (int; required; range 1..playlist.trackCount()) - _playlist_track_index L2704 strict int 1..count
  - `muted` (bool; optional)
  - `soloed` (bool; optional)
  - `selected` (bool; optional)
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - keys muted, soloed, selected (bool exact)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["muted", "soloed", "selected"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `args`: at least one of muted/soloed/selected required
- **effect**: playlist.muteTrack(t, int, 0), playlist.soloTrack(t, int, 0); selection uses the TOGGLE-only playlist.selectTrack(t), issued once only when the live value differs
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, track, requested, before, after, verified_fields, verified, undo_point_created (None if only 'selected' requested), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `playlist.list` -> tracks[].muted / solo / selected (args: {'track': 'tracks[].track'})
- **undo**: yes for muted/soloed; none when only selected
- **python_caller_today**: performance.TrackBController.set_playlist_track_state (performance.py L2944) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `plugin.select_preset`
Handler `cmd_plugin_select_preset` (L1778-2328).
- **args**
  - `target_kind` (str; optional; default 'mixer_effect'; enum ['mixer_effect', 'channel_generator', 'legacy(=mixer_effect)']) - _plugin_target L1190-1239
  - `track` (int; optional; range 0..125) - required for mixer_effect (writing=True => _lean_track: master refused unless allow_master); forbidden for channel_generator
  - `slot` (int; optional; default -1; range 0..9) - mixer_effect: _effect_slot_index L501 (0..MIXER_SLOTS-1=9); the default -1 is itself invalid, so slot is effectively required. channel_generator: only -1 accepted (or omitted)
  - `channel` (int; optional) - channel_generator only: _channel_index; also needs use_global_index=true and global scope (_require_global_scope)
  - `use_global_index` (bool; optional; default False) - mixer_effect: must be false; channel_generator: must be true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `preset_name` (str|null; optional) - _preset_selection_request L1733: alias `name`; non-empty text <=256; if both given must agree and resolve to the same preset
  - `preset_index` (int|null; optional; range 0..None) - alias `index`; strict int >=0 and < preset_count; at least one of name/index required
  - `expected_current` (object|null; optional) - _preset_expected_current L1755: alias `expected_before`; keys name|current_preset_name (text<=256), index|current_preset_index (int>=0); unknown key refused
  - `expected_before` (object|null; optional) - alias of expected_current (expected_current wins when both)
  - `target_fingerprint` (str|null; optional) - L1818-1829: 64 lowercase hex; must equal live target fingerprint (sha256 of target address + plugin name + param_count) else refused; omitted => skipped. NOTE: top-level arg here, not inside expected_before
  - `max_navigation_steps` (int; optional; default 64; range 0..256) - L1802-1812
  - `settle_tick_limit` (int; optional; default 1; range 1..8) - L1805-1816
  - `index_scope` (str|null; optional; enum ['global']) - needed for channel_generator
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["name|current_preset_name", "index|current_preset_index"], "rules": "alias of expected_current; compared exactly against the live current preset name/index (index resolvable only when the name is unique in the catalog); unknown key => refused"}; identity args: ['target_fingerprint']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted; if supplied it is re-checked before every nextPreset/prevPreset dispatch and before every readback (L2035, L2097)
  - omitted `target_fingerprint`: skipped when omitted; the handler still compares the live fingerprint before/after every navigation step and returns outcome 'unknown' if it changes
  - omitted `expected_current/expected_before`: skipped
  - omitted `unknown_args`: any unlisted argument => refused (L1780-1791)
  - omitted `stable_identity`: refused if plug-in exposes no stable current preset name, or preset count <1 (L1832-1838)
- **effect**: plugins.nextPreset(idx, slot, use_global) or plugins.prevPreset(...), one dispatch per step (shortest wrap-around path, up to max_navigation_steps), each followed by settle_tick_limit idle ticks and a current-preset readback; fallback_next mode cycles the whole catalogue when indexed names are unreadable
- **readback**: by_handler=True; tolerance=exact preset name (and path-derived index) equality; spans idle ticks=True; verified only when the current-preset NAME read after the last step equals the requested name AND (for index requests) the deterministic path index matches. Duplicate names make an index request depend on the path proof.. Result keys: command, target_kind, slot, use_global_index, track|channel, plugin, plugin_user_name, param_count, mix_level, target_fingerprint, preset_count, requested_preset_name, requested_preset_index, before{name,index,identity_status}, after{...}, outcome (verified|not_reached|unknown), verified, navigation_direction (none|next|prev|fallback_next), navigation_steps, max_navigation_steps, settle_tick_limit, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied, project_saved, warnings
- **refusal**: zero_entry: ValueError before any nextPreset: bad target, unknown arg, session mismatch, target fingerprint mismatch, ambiguous/absent name, expected_current mismatch, navigation distance > max_navigation_steps ('shortest preset navigation exceeds max_navigation_steps'). Already-selected preset returns outcome verified with undo_point_created False and no dispatch. | failed_after_mutation: NOT an exception: ok:true result with outcome 'unknown' (dispatch/readback failure, session/target changed mid-navigation, unstable readback, path mismatch) or 'not_reached'. A caller must read `outcome`/`verified`, not just ok. No rollback of partial navigation. | error_shape: {ok:false,error,trace} (no parameter_outcome: this command is not wrapped by _parameter_operation)
- **independent_read**: `plugin.current_preset` -> current_preset_name, current_preset_index, current_preset_status, target_fingerprint (args: {'target_kind': 'target_kind', 'track': 'track', 'slot': 'slot', 'channel': 'channel', 'use_global_index': 'use_global_index', 'index_scope': 'index_scope'})
- **undo**: yes (_save_undo before first dispatch); warning notes preset navigation may create more than one undo level
- **python_caller_today**: performance.TrackBController.select_plugin_preset (L1594): validates name/index/steps, target normalisation, verifies outcome in {verified,not_reached,unknown}, treats unknown as stop
- **native_evidence**: audit/SYSTEM-STATUS-20261107.md row 'Presety' (earlier live FLEX selection + readback; not a per-command job record)
- **doubt**: expected_before here uses preset name/index keys, NOT the parameter-identity keys of plugin.set_param*.

### `plugin.set_param`
Handler `cmd_plugin_set_param` (L3708-3824); wrapped by _parameter_operation (L3083).
- **args**
  - `target_kind` (str; optional; default 'mixer_effect'; enum ['mixer_effect', 'channel_generator', 'legacy(=mixer_effect)']) - _plugin_target L1190-1239
  - `track` (int; optional; range 0..125) - required for mixer_effect (writing=True => _lean_track: master refused unless allow_master); forbidden for channel_generator
  - `slot` (int; optional; default -1; range 0..9) - mixer_effect: _effect_slot_index L501 (0..MIXER_SLOTS-1=9); the default -1 is itself invalid, so slot is effectively required. channel_generator: only -1 accepted (or omitted)
  - `channel` (int; optional) - channel_generator only: _channel_index; also needs use_global_index=true and global scope (_require_global_scope)
  - `use_global_index` (bool; optional; default False) - mixer_effect: must be false; channel_generator: must be true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `index` (int; required; range 0..reported param_count-1 (plugins.getParamCount)) - _strict_integer L3738; rejected if >= reported_count when count nonzero (L3745)
  - `value` (number; required; range 0.0..1.0) - _lean_value L3750
  - `expected_before` (object|null; optional) - _expect_plugin L2967-3000
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["normalized_value", "display_text", "target_fingerprint", "parameter_name"], "rules": "object; unknown key refused; at least one key non-null (L2970-2980). normalized_value compared with tol PARAM_NOOP_TOLERANCE=1e-4 (L2987); display_text exact string; target_fingerprint and parameter_name are checked continuously by _parameter_identity_guard (not by _expect_plugin).", "settle": "when any expected_before is supplied the handler yields one idle tick before reading the before-state (L3755-3758)"}; identity args: ['expected_before.target_fingerprint', 'expected_before.parameter_name']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped; (if supplied it is re-checked before EVERY mutation and after every yield via check() L3121)
  - omitted `expected_before`: skipped entirely
  - omitted `expected_before.target_fingerprint`: skipped as a CALLER guard (wanted_fp None), BUT the guard always captures the live fingerprint (sha256 of target address + plugin product name + param_count) at entry and aborts with ParameterIdentityChanged if it changes before any later write/readback (L3103-3141). result.parameter_identity_precondition_applied=false in that case
  - omitted `expected_before.parameter_name`: skipped as caller guard; live parameter name is still captured per index and must stay stable; result.parameter_identity_precondition_applied=false if both fp and name omitted
  - omitted `note`: the identity guard therefore detects drift DURING the operation but does not pin the target to what the caller observed earlier unless target_fingerprint/parameter_name are supplied
- **effect**: plugins.setParamValue(value, index, target, slot, PICKUP_NONE, use_global_index) issued twice per attempt (FL drops a lone write), up to 4 attempts inside _set_param_verified (L625-666) with identity guard() before each write; _save_undo precedes
- **readback**: by_handler=True; tolerance=0.0001; spans idle ticks=True; after the write loop the handler yields one tick and re-reads value+display; verified = reads_at_value (|after-requested|<=1e-4) OR display string changed. WEAK: a changed display proves the control moved, not that it moved TO the requested value (verification_basis='display_change_only').. Result keys: command, undo_point_created, target_kind, slot, use_global_index, track|channel, index, plugin, name, requested, before{value,display}, after{value,display}, verified, verification_basis (value_readback|display_change_only|none), display_changed, reads_at_value, session_fingerprint, session_precondition_applied, expected_before_applied, plugin_parameter_identity_guard_version, parameter_identity_precondition_applied, parameter_identity_stable, parameter_target_fingerprint, parameter_name_at_write
- **refusal**: zero_entry: Errors raised in validation before any FL call: bad target_kind/track/slot (L1190-1239), no plugin at target (L4212/L3736), bad index/param/value types (L3738-3750), session mismatch (L2862), identity guard initial check() (L3140): ParameterIdentityChanged. parameter_outcome in the error response is built by _ParameterProgress.failure: status 'interrupted', outcome 'unknown' by default, setter_calls_started==0 means no setter call was issued (stage tells where). | after_entry_before_mutation: expected_before mismatch (L3762 / _expect_plugin) and 'no parameter matching' (L4076) -> error text says 'nothing was changed'; setter_calls_started==0 in parameter_outcome. | failed_after_mutation: ParameterIdentityChanged mid-run ('parameter identity changed: ...; no further write or restore') - writes already done are NOT rolled back; parameter_outcome has setter_calls_started/returned, last_requested_value, restore_attempted/restore_verified, undo_point_created. verified=false (not an error) when value/display did not confirm. | error_shape: {ok:false,error,trace,parameter_outcome:{schema_version,command,verified:false,status,outcome,original_target_state,original_session,target,target_fingerprint,parameter_index,parameter_name,before,last_observed_probe,last_requested_value,setter_calls_started,setter_calls_returned,restore_calls_started,restore_attempted,restore_verified,undo_point_created,stage,error_chain}}
- **independent_read**: `plugin.params` -> params[].value (normalized) and params[].display where params[].index == index; target_fingerprint in the same result to confirm identity (args: {'target_kind': 'target_kind', 'track': 'track', 'slot': 'slot', 'channel': 'channel', 'use_global_index': 'use_global_index', 'offset/filter': 'use offset=index,limit=1 or filter=name'})
- **undo**: yes (_save_undo, midi.UF_Plugin) -> undo_point_created
- **python_caller_today**: verified_writer.VerifiedWriter.set_plugin_parameter (L1687) via _call_guarded; also performance.TrackBController.set_plugin_parameter (L3031); adds: parameter_identity.require_supported (running bridge must advertise plugin_parameter_identity_guard_version==1 when target_fingerprint/parameter_name supplied), proof_metadata (reply must echo version 1, identity_stable true, applied==requested, fingerprint+name equal expected), plugin target normalisation. Broker (write_policy.py PARAMETER_TOOLS) REQUIRES expected_before.target_fingerprint (64 hex) and exact parameter_name, session, and runtime guard v1
- **native_evidence**: audit/STAGE1I-NATIVE.md (guard-move/restore, wrong-target refusal jobs) and audit/STAGE1J-MAPS-AND-MIDI.md (FLEX attack 0.5->0.52 map-bound write, independent read, restore) and audit/PARAMETER-IDENTITY.md; findings.json F29 'native_v1_basic_proof_passed_mid_tick_race_acceptance_pending'

### `plugin.set_param_display`
Handler `cmd_plugin_set_param_display` (L4353-4512); wrapped by _parameter_operation (L3083).
- **args**
  - `target_kind` (str; optional; default 'mixer_effect'; enum ['mixer_effect', 'channel_generator', 'legacy(=mixer_effect)']) - _plugin_target L1190-1239
  - `track` (int; optional; range 0..125) - required for mixer_effect (writing=True => _lean_track: master refused unless allow_master); forbidden for channel_generator
  - `slot` (int; optional; default -1; range 0..9) - mixer_effect: _effect_slot_index L501 (0..MIXER_SLOTS-1=9); the default -1 is itself invalid, so slot is effectively required. channel_generator: only -1 accepted (or omitted)
  - `channel` (int; optional) - channel_generator only: _channel_index; also needs use_global_index=true and global scope (_require_global_scope)
  - `use_global_index` (bool; optional; default False) - mixer_effect: must be false; channel_generator: must be true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `param` (int|str; required) - _lean_parameter_selector L2836 (same as set_param_option)
  - `target` (number; required; range -1000000.0..1000000.0) - _lean_finite_number L4387; number in the plug-in's own display units
  - `tolerance` (number|null; optional; default 'max(0.01, abs(target)*0.02)'; range 0.0..1000000.0) - L4389-4394
  - `target_unit` (str|null; optional) - _normalize_display_unit L1134 (Hz/kHz, ms/s normalisation); semantics in _display_value_in_unit L1142
  - `expected_before` (object|null; optional) - _expect_plugin
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["normalized_value", "display_text", "target_fingerprint", "parameter_name"], "rules": "object; unknown key refused; at least one key non-null (L2970-2980). normalized_value compared with tol PARAM_NOOP_TOLERANCE=1e-4 (L2987); display_text exact string; target_fingerprint and parameter_name are checked continuously by _parameter_identity_guard (not by _expect_plugin).", "settle": "when any expected_before is supplied the handler yields one idle tick before reading the before-state (L3755-3758)"}; identity args: ['expected_before.target_fingerprint', 'expected_before.parameter_name']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped; (if supplied it is re-checked before EVERY mutation and after every yield via check() L3121)
  - omitted `expected_before`: skipped entirely
  - omitted `expected_before.target_fingerprint`: skipped as a CALLER guard (wanted_fp None), BUT the guard always captures the live fingerprint (sha256 of target address + plugin product name + param_count) at entry and aborts with ParameterIdentityChanged if it changes before any later write/readback (L3103-3141). result.parameter_identity_precondition_applied=false in that case
  - omitted `expected_before.parameter_name`: skipped as caller guard; live parameter name is still captured per index and must stay stable; result.parameter_identity_precondition_applied=false if both fp and name omitted
  - omitted `note`: the identity guard therefore detects drift DURING the operation but does not pin the target to what the caller observed earlier unless target_fingerprint/parameter_name are supplied
- **effect**: plugins.setParamValue over a binary search (_solve_across_ticks L4083: probes 0.4,0.6 [0.15,0.85], then up to SOLVE_ITERATIONS=24 bisections, each probe written twice + yield + read of getParamValueString numeric part)
- **readback**: by_handler=True; tolerance=tolerance (units of the display); spans idle ticks=True; verified = |landed_on-target|<=tolerance where landed_on is the numeric part of the display text re-read after one final yield. The control display is the authority, not getParamValue.. Result keys: command, plugin_parameter_identity_guard_version, parameter_identity_precondition_applied, parameter_identity_stable, parameter_target_fingerprint, parameter_name_at_write, undo_point_created, target_kind, slot, use_global_index, track|channel, index, plugin, name, matched_on, matched_text, requested, requested_unit, tolerance, landed_on, normalised, before, after, verified, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: Errors raised in validation before any FL call: bad target_kind/track/slot (L1190-1239), no plugin at target (L4212/L3736), bad index/param/value types (L3738-3750), session mismatch (L2862), identity guard initial check() (L3140): ParameterIdentityChanged. parameter_outcome in the error response is built by _ParameterProgress.failure: status 'interrupted', outcome 'unknown' by default, setter_calls_started==0 means no setter call was issued (stage tells where). | after_entry_before_mutation: expected_before mismatch (L3762 / _expect_plugin) and 'no parameter matching' (L4076) -> error text says 'nothing was changed'; setter_calls_started==0 in parameter_outcome. | failed_after_mutation: ParameterIdentityChanged mid-run ('parameter identity changed: ...; no further write or restore') - writes already done are NOT rolled back; parameter_outcome has setter_calls_started/returned, last_requested_value, restore_attempted/restore_verified, undo_point_created. verified=false (not an error) when value/display did not confirm. | error_shape: {ok:false,error,trace,parameter_outcome:{schema_version,command,verified:false,status,outcome,original_target_state,original_session,target,target_fingerprint,parameter_index,parameter_name,before,last_observed_probe,last_requested_value,setter_calls_started,setter_calls_returned,restore_calls_started,restore_attempted,restore_verified,undo_point_created,stage,error_chain}} | extra: Pure-text displays are refused before mutation ('use plugin.set_param_option'); with target_unit a mid-search unit switch restores the original normalised value (restore verified reported in error text).
- **independent_read**: `plugin.params` -> params[].value (normalized) and params[].display where params[].index == index; target_fingerprint in the same result to confirm identity (args: {'target_kind': 'target_kind', 'track': 'track', 'slot': 'slot', 'channel': 'channel', 'use_global_index': 'use_global_index', 'offset/filter': 'use offset=index,limit=1 or filter=name'})
- **undo**: yes (_save_undo, before the search)
- **python_caller_today**: verified_writer.VerifiedWriter.set_plugin_display (L1099) / TrackBController.set_plugin_parameter_display (L3126); adds: parameter_identity.require_supported (running bridge must advertise plugin_parameter_identity_guard_version==1 when target_fingerprint/parameter_name supplied), proof_metadata (reply must echo version 1, identity_stable true, applied==requested, fingerprint+name equal expected), plugin target normalisation. Broker (write_policy.py PARAMETER_TOOLS) REQUIRES expected_before.target_fingerprint (64 hex) and exact parameter_name, session, and runtime guard v1
- **native_evidence**: audit/SYSTEM-STATUS-20261107.md row 'Parametry wtyczek' (live FLEX map -> guarded change -> independent readback, units/display and identity); no per-command job file for display/units found beyond discovery lists; audit/STAGE1I-NATIVE.md (guard-move/restore, wrong-target refusal jobs) and audit/STAGE1J-MAPS-AND-MIDI.md (FLEX attack 0.5->0.52 map-bound write, independent read, restore) and audit/PARAMETER-IDENTITY.md; findings.json F29 'native_v1_basic_proof_passed_mid_tick_race_acceptance_pending'

### `plugin.set_param_option`
Handler `cmd_plugin_set_param_option` (L4183-4350); wrapped by _parameter_operation (L3083).
- **args**
  - `target_kind` (str; optional; default 'mixer_effect'; enum ['mixer_effect', 'channel_generator', 'legacy(=mixer_effect)']) - _plugin_target L1190-1239
  - `track` (int; optional; range 0..125) - required for mixer_effect (writing=True => _lean_track: master refused unless allow_master); forbidden for channel_generator
  - `slot` (int; optional; default -1; range 0..9) - mixer_effect: _effect_slot_index L501 (0..MIXER_SLOTS-1=9); the default -1 is itself invalid, so slot is effectively required. channel_generator: only -1 accepted (or omitted)
  - `channel` (int; optional) - channel_generator only: _channel_index; also needs use_global_index=true and global scope (_require_global_scope)
  - `use_global_index` (bool; optional; default False) - mixer_effect: must be false; channel_generator: must be true
  - `allow_master` (bool; optional; default False) - _lean_track L2789: type must be bool else refused
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `param` (int|str; required) - _lean_parameter_selector L2836: int >=0 or non-empty text; text resolved via _resolve_named_param across ticks (name, display, name-substring, display-substring; ambiguity => refused, PARAM_AMBIGUITY_LIMIT=8)
  - `option` (str; required) - L4217-4220 non-empty text; matched case-insensitively against displays found in the sweep
  - `steps` (int; optional; default 64; range 2..256) - L4221-4223 (OPTION_SWEEP_STEPS=64, MAX_OPTION_SWEEP_STEPS=256)
  - `expected_before` (object|null; optional) - _expect_plugin
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["normalized_value", "display_text", "target_fingerprint", "parameter_name"], "rules": "object; unknown key refused; at least one key non-null (L2970-2980). normalized_value compared with tol PARAM_NOOP_TOLERANCE=1e-4 (L2987); display_text exact string; target_fingerprint and parameter_name are checked continuously by _parameter_identity_guard (not by _expect_plugin).", "settle": "when any expected_before is supplied the handler yields one idle tick before reading the before-state (L3755-3758)"}; identity args: ['expected_before.target_fingerprint', 'expected_before.parameter_name']; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped; (if supplied it is re-checked before EVERY mutation and after every yield via check() L3121)
  - omitted `expected_before`: skipped entirely
  - omitted `expected_before.target_fingerprint`: skipped as a CALLER guard (wanted_fp None), BUT the guard always captures the live fingerprint (sha256 of target address + plugin product name + param_count) at entry and aborts with ParameterIdentityChanged if it changes before any later write/readback (L3103-3141). result.parameter_identity_precondition_applied=false in that case
  - omitted `expected_before.parameter_name`: skipped as caller guard; live parameter name is still captured per index and must stay stable; result.parameter_identity_precondition_applied=false if both fp and name omitted
  - omitted `note`: the identity guard therefore detects drift DURING the operation but does not pin the target to what the caller observed earlier unless target_fingerprint/parameter_name are supplied
- **effect**: sweeps the control with plugins.setParamValue over `steps` points (each written twice + yield) to learn options, then writes the chosen option's mid value twice; if option not found the original value is written back and read back (restore verified or error says LEFT AT ...)
- **readback**: by_handler=True; tolerance=display text equality (case-insens.); spans idle ticks=True; verified = after display (stripped, lowercase) == chosen option display; compare progress.readback. Result keys: command, plugin_parameter_identity_guard_version, parameter_identity_precondition_applied, parameter_identity_stable, parameter_target_fingerprint, parameter_name_at_write, undo_point_created, target_kind, slot, use_global_index, track|channel, index, plugin, name, matched_on, matched_text, requested, selected, normalised, steps, options, before, after, verified, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: Errors raised in validation before any FL call: bad target_kind/track/slot (L1190-1239), no plugin at target (L4212/L3736), bad index/param/value types (L3738-3750), session mismatch (L2862), identity guard initial check() (L3140): ParameterIdentityChanged. parameter_outcome in the error response is built by _ParameterProgress.failure: status 'interrupted', outcome 'unknown' by default, setter_calls_started==0 means no setter call was issued (stage tells where). | after_entry_before_mutation: expected_before mismatch (L3762 / _expect_plugin) and 'no parameter matching' (L4076) -> error text says 'nothing was changed'; setter_calls_started==0 in parameter_outcome. | failed_after_mutation: ParameterIdentityChanged mid-run ('parameter identity changed: ...; no further write or restore') - writes already done are NOT rolled back; parameter_outcome has setter_calls_started/returned, last_requested_value, restore_attempted/restore_verified, undo_point_created. verified=false (not an error) when value/display did not confirm. | error_shape: {ok:false,error,trace,parameter_outcome:{schema_version,command,verified:false,status,outcome,original_target_state,original_session,target,target_fingerprint,parameter_index,parameter_name,before,last_observed_probe,last_requested_value,setter_calls_started,setter_calls_returned,restore_calls_started,restore_attempted,restore_verified,undo_point_created,stage,error_chain}} | extra: Option not found => ValueError after the sweep MOVED the control; error says restored verified, or 'LEFT AT <display>' if restore failed, or 'NOT restored' if original unreadable. i.e. a refusal does NOT guarantee zero-entry here: the control was moved and (hopefully) restored (parameter_outcome.restore_attempted/restore_verified).
- **independent_read**: `plugin.params` -> params[].value (normalized) and params[].display where params[].index == index; target_fingerprint in the same result to confirm identity (args: {'target_kind': 'target_kind', 'track': 'track', 'slot': 'slot', 'channel': 'channel', 'use_global_index': 'use_global_index', 'offset/filter': 'use offset=index,limit=1 or filter=name'})
- **undo**: yes (_save_undo before the sweep)
- **python_caller_today**: verified_writer.VerifiedWriter.set_plugin_option (L1196) / TrackBController.set_plugin_parameter_option (L3236); adds: parameter_identity.require_supported (running bridge must advertise plugin_parameter_identity_guard_version==1 when target_fingerprint/parameter_name supplied), proof_metadata (reply must echo version 1, identity_stable true, applied==requested, fingerprint+name equal expected), plugin target normalisation. Broker (write_policy.py PARAMETER_TOOLS) REQUIRES expected_before.target_fingerprint (64 hex) and exact parameter_name, session, and runtime guard v1
- **native_evidence**: none found specific to set_param_option (only capability discovery lists, audit/stage1*/discovery.json); parameter guard family evidence: audit/STAGE1I-NATIVE.md (guard-move/restore, wrong-target refusal jobs) and audit/STAGE1J-MAPS-AND-MIDI.md (FLEX attack 0.5->0.52 map-bound write, independent read, restore) and audit/PARAMETER-IDENTITY.md; findings.json F29 'native_v1_basic_proof_passed_mid_tick_race_acceptance_pending'
- **doubt**: not a zero-entry refusal when option is absent: the sweep mutates the control before the error.

### `project.redo`
Handler `cmd_project_redo` (L4910-4911).
- **args**
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {position:int, count:int, project_dirty_flag:int} exact equality (subset allowed)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["position", "count", "project_dirty_flag"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `state`: REFUSED when no earlier (undo: position<=1) / later (redo: position>=count) history level exists
- **effect**: general.setUndoHistoryPos(position + 1) (absolute, not Ctrl+Z)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; verified = after.position == target. Result keys: command, direction, requested_position, before{position,count,last_position,level_hint,project_dirty_flag,can_undo,can_redo}, after{...}, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.history` -> position / count / project_dirty_flag (args: {})
- **undo**: itself moves along the FL undo history; no new undo point
- **python_caller_today**: performance.TrackBController.redo (performance.py L2269) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `project.save_new_version`
Handler `cmd_project_save_new_version` (L5283-5302).
- **args**
  - `session_fingerprint` (str; required) - L5285: args must be EXACTLY {'session_fingerprint'}; extra or missing key => refused (missing key => 'requires only a session_fingerprint'). Value then checked by _check_session_precondition: a null value is SKIPPED (explicit None passes the key check)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: none; identity args: none; omitted guard => **refused**
  - omitted `session_fingerprint`: key must be present (refused otherwise); a null value is not compared (skipped)
  - omitted `state`: refused unless general.safeToEdit() true and not playing/recording; midi.FPT_SaveNew must exist
- **effect**: transport.globalTransport(midi.FPT_SaveNew, 1, midi.PME_System, midi.GT_Global) - FL 'Save new version' global command (changes the active project filename)
- **readback**: by_handler=False; tolerance=None; spans idle ticks=True; NO readback by the handler; the host must verify the new file and clean flag. Result keys: command, dispatched, transport_result, project_saved(False), verification_required('host_new_file_and_clean_flag'), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: all checks before the dispatch; an unknown outcome after dispatch must stop dependent live mutations (broker rule) | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> unsaved_changes (getChangedFlag) and project_title; verify the new .flp on disk host-side (args: {})
- **undo**: no
- **python_caller_today**: project_versions.save_new_version (project_versions.py L63-123): requires absolute existing project dir + expected_source_name .flp; snapshots *.flp signatures; _writable_preflight; refuses unless project.info safe_to_edit==1 and not playing/recording; ONE dispatch (client.call('project.save_new_version', session_fingerprint=session)); then polls the directory up to timeout (1..30 s) for exactly one new stable version-named FLP (+ _complete_flp check) and project.info unsaved_changes==0; otherwise status 'unknown', no replay
- **native_evidence**: audit/SYSTEM-STATUS-20261107.md row 'Zapis nowej wersji' (earlier live execution + saved-copy comparison); audit/stage1i/preserve-job.json, gopher-baseline-save-job.json
- **doubt**: project_title change after save-new-version is not confirmed by the handler; file check is host side.

### `project.set_time_signature_numerator`
Handler `cmd_project_set_time_signature_numerator` (L4840-4870).
- **args**
  - `numerator` (int; required; range 1..32) - L4841-4843 strict int
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {numerator: int exact}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["numerator"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `state`: REFUSED while playing (L4845) or recording (L4847)
- **effect**: general.setNumerator(n) after _save_undo, only if differing
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; numerator derived = getRecPPB // getRecPPQ (L866-882); denominator not available. Result keys: command, requested, before{numerator,ppq,pulses_per_bar,denominator_available}, after{...}, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> time_signature_numerator (args: {})
- **undo**: yes only when it changes (False when already equal)
- **python_caller_today**: performance.TrackBController.set_time_signature_numerator (performance.py L2168) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `project.undo`
Handler `cmd_project_undo` (L4906-4907).
- **args**
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {position:int, count:int, project_dirty_flag:int} exact equality (subset allowed)
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["position", "count", "project_dirty_flag"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `state`: REFUSED when no earlier (undo: position<=1) / later (redo: position>=count) history level exists
- **effect**: general.setUndoHistoryPos(position - 1) (absolute, not Ctrl+Z)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; verified = after.position == target. Result keys: command, direction, requested_position, before{position,count,last_position,level_hint,project_dirty_flag,can_undo,can_redo}, after{...}, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.history` -> position / count / project_dirty_flag (args: {})
- **undo**: itself moves along the FL undo history; no new undo point
- **python_caller_today**: performance.TrackBController.undo (performance.py L2257) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `sequencer.set`
Handler `cmd_sequencer_set` (L5619-5736).
- **args**
  - `pattern` (int; required; range 1..None) - _sequence_target L5596: strict int >=1; must be the CURRENT pattern (step-grid API is current-pattern-only, L5535)
  - `channel` (int; required; range 0..channels.channelCount(True)-1) - _channel_index L2489: strict int global index within live range
  - `index_scope` (str; required; enum ['global']) - _require_global_scope L2502: must be exactly 'global' else refused
  - `expected_digest` (str; required) - L5627-5633: exactly 64 lowercase hex = sequencer.get digest (sha256-canonical-json-v1 over cells,channel_index,grid_resolution,pattern_number,step_count)
  - `updates` (list[{step_index:int>=0, enabled:bool}]; required; range 1..256) - L5634-5657: 1..MAX_VERIFIED_STEP_COUNT=256 items, each exactly {step_index, enabled}, no duplicates
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` ((forbidden); optional) - L5620: presence of the key (even null) => refused; expected_digest is the only concurrency guard
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: none; identity args: ['expected_digest']; omitted guard => **refused**
  - omitted `expected_digest`: REQUIRED - omitted/malformed => refused
  - omitted `session_fingerprint`: skipped when omitted
  - omitted `expected_before`: forbidden
  - omitted `digest`: checked twice: after chunked read (L5662) and again after an unconditional yield with an immediate un-yielded full re-read just before the writes (L5694-5700)
  - omitted `budget`: step_count+len(updates)+8 <= SEQUENCER_WRITE_CALL_BUDGET=320 else refused; step_count must be <=256
- **effect**: channels.setGridBit(ch, step, int(enabled), True) per update, in one atomic section after _save_undo
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; full grid re-read via chunked _step_snapshot after a yield; after.digest is the new guard value. Result keys: command, pattern, channel, index_scope, expected_digest, requested_updates, before, after, verified_cells[{step_index,requested_enabled,after_enabled,verified}], verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied(True)
- **refusal**: zero_entry: digest conflicts / limits / pattern != current => ValueError containing 'nothing was written' / 'nothing was changed' before any setGridBit. NOTE: no progress/outcome object; error_shape {ok:false,error,trace} | failed_after_mutation: verified=false in result if some cells did not read back; no retry
- **independent_read**: `sequencer.get` -> cells[] and digest (args: pattern, channel, index_scope='global') (args: {'pattern': 'pattern', 'channel': 'channel'})
- **undo**: yes (_save_undo)
- **python_caller_today**: performance.TrackBController.set_step_sequence (performance.py L3341) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate); sends expected_before=None (digest is the guard), verifies echoed digest/before-grid/per-cell proofs; requires bridge to report expected_before_applied
- **native_evidence**: audit/SYSTEM-STATUS-20261107.md row 'Patterny i kroki perkusji' (earlier live pattern preparation and sequence; general statement), audit/CURRENT-STATUS.md L794 references the existing sequencer.set digest/session path

### `session.set_write_mode`
Handler `cmd_session_set_write_mode` (L791-853).
- **args**
  - `enabled` (bool; required) - _lean_bool L807
  - `confirm_user_present` (bool; required) - _lean_bool L808; must be true when enabled=true (L815-819); ignored value when enabled=false but still must be a bool
  - `session_fingerprint` (str; required) - L809-814: REQUIRED here; missing/non-str/mismatch => refused
- **guards**: write_mode=False; session arg `session_fingerprint`; expected_before: none; identity args: none; omitted guard => **refused**
  - omitted `session_fingerprint`: refused (required)
  - omitted `unknown args`: refused: only enabled, confirm_user_present, session_fingerprint accepted (L795-806)
  - omitted `disable_with_pending`: disabling is refused while any LEAN_WRITE_COMMANDS job is still in _jobs (L824-833)
- **effect**: sets bridge globals LEAN_WRITES_ENABLED and WRITE_MODE_ORIGIN ('runtime_request'|'disabled'); no FL API call, no project change
- **readback**: by_handler=True; tolerance=None; spans idle ticks=None; synchronous (not a generator). Result keys: command, requested_enabled, before_enabled, after_enabled, changed, bridge_mode (write_test|read_only), write_mode_origin, runtime_write_mode_control, confirmation_required, confirmation_applied, session_fingerprint, session_precondition_applied, session_only, startup_default_enabled, project_saved
- **refusal**: zero_entry: all validation errors raise before the globals are touched; always zero-entry
- **independent_read**: `ping` -> verified_writes_enabled / bridge_mode / write_mode_origin (args: {})
- **undo**: n/a (no project change)
- **python_caller_today**: verified_writer.WriteModeManager.set_write_mode (L433-557) via WriteModeGateway: requires confirm_user_present==True for enable, ping before and AFTER (second handshake is the proof; echo fields must match), never replays, warns when FL_BRIDGE_ENABLE_WRITES=1 would re-enable on reload
- **native_evidence**: used by every live acceptance run (audit/stage1i/*-job.json, STAGE1O) - not separately reported

### `transport.set_loop_mode`
Handler `cmd_transport_set_loop_mode` (L4711-4731).
- **args**
  - `loop_mode` (str; required; enum ['pattern', 'song']) - L4713
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {loop_mode: 'pattern'|'song' exact text}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["loop_mode"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
- **effect**: transport.setLoopMode() (toggle-type call; issued only when live mode differs)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; mapping raw getLoopMode 0->pattern, 1->song (L4599). Result keys: command, requested, before, after, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> loop_mode (RAW int: 0=pattern, 1=song) (args: {})
- **undo**: no
- **python_caller_today**: performance.TrackBController.set_loop_mode (performance.py L1969) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `transport.set_metronome`
Handler `cmd_transport_set_metronome` (L4820-4827).
- **args**
  - `enabled` (bool; required) - _strict_bool_arg via _set_transport_toggle L4793
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {enabled: bool}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["enabled"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
- **effect**: transport.globalTransport(midi.FPT_Metronome, 1, midi.PME_System, midi.GT_Global) - a button edge, issued only when live state differs; never replayed (L4798-4806)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, requested, before, after, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> metronome (args: {})
- **undo**: no
- **python_caller_today**: performance.TrackBController.set_metronome (performance.py L2118) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `transport.set_playing`
Handler `cmd_transport_set_playing` (L4604-4626).
- **args**
  - `playing` (bool; required) - _strict_bool_arg L4542
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {playing: bool} exact
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["playing"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
- **effect**: transport.start() or transport.stop() only if live state differs (no-op otherwise)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True; one yield then transport.isPlaying(); verified = after is wanted. Result keys: command, requested, before, after, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> playing (args: {})
- **undo**: no (undo_point_created None)
- **python_caller_today**: performance.TrackBController.set_playing (performance.py L1833) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `transport.set_precount`
Handler `cmd_transport_set_precount` (L4830-4837).
- **args**
  - `enabled` (bool; required) - _strict_bool_arg via _set_transport_toggle L4793
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {enabled: bool}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["enabled"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
- **effect**: transport.globalTransport(midi.FPT_CountDown, 1, midi.PME_System, midi.GT_Global) - a button edge, issued only when live state differs; never replayed (L4798-4806)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, requested, before, after, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> precount (args: {})
- **undo**: no
- **python_caller_today**: performance.TrackBController.set_precount (performance.py L2143) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `transport.set_recording`
Handler `cmd_transport_set_recording` (L4769-4789).
- **args**
  - `recording` (bool; required) - _strict_bool_arg
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {recording: bool}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["recording"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
- **effect**: transport.record() - toggle-only; dispatched at most once, only when live state differs; never retried (L4775-4778)
- **readback**: by_handler=True; tolerance=None; spans idle ticks=True. Result keys: command, requested, before, after, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> recording (args: {})
- **undo**: no
- **python_caller_today**: performance.TrackBController.set_recording (performance.py L2049) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `transport.set_song_position`
Handler `cmd_transport_set_song_position` (L4680-4708).
- **args**
  - `position` (number; required; range 0.0..1.0) - _finite_number L4681 (normalized song position)
  - `tolerance` (number; optional; default 0.0001; range 0.0..0.05) - L4682
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {song_position_normalized: number, compared with the request's tolerance}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["song_position_normalized"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `playback`: REFUSED while playing (L4684-4688)
- **effect**: transport.setSongPos(position)
- **readback**: by_handler=True; tolerance=tolerance arg; spans idle ticks=True. Result keys: command, requested, tolerance, before, after, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> song_pos (normalized 0..1); song_pos_hint is display text (args: {})
- **undo**: no
- **python_caller_today**: performance.TrackBController.set_song_position (performance.py L1924) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

### `transport.set_tempo`
Handler `cmd_transport_set_tempo` (L4734-4766).
- **args**
  - `tempo_bpm` (number; required; range 10.0..522.0) - _finite_number L4735
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {tempo_bpm: number, tol TEMPO_READBACK_TOLERANCE=1e-3}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["tempo_bpm"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `state`: REFUSED while recording (L4737) or playing (L4739)
- **effect**: mixer.setCurrentTempo(bpm, True) after _save_undo
- **readback**: by_handler=True; tolerance=0.001; spans idle ticks=True; read via _bpm() (L431: raw/1000 when raw>1000 else rounded raw). Result keys: command, requested, before, after, verified, undo_point_created, session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> tempo_bpm (args: {})
- **undo**: yes (_save_undo 'Universal Bridge: tempo ...')
- **python_caller_today**: performance.TrackBController.set_tempo (performance.py L2008) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: audit/CURRENT-STATUS.md mentions a clean copy read at stopped transport; no write acceptance record found

### `transport.stop`
Handler `cmd_transport_stop` (L4629-4677).
- **args**
  - `playing` (bool; required; enum [False]) - L4638: must be exactly False
  - `position` (number; required; range 0.0..0.0) - _finite_number(.., 0.0, 0.0) L4637: must be 0.0
  - `session_fingerprint` (str|null; optional) - _check_session_precondition L2857-2866: omitted/null => skipped; non-str or != SESSION_FINGERPRINT => refused
  - `expected_before` (object|null; optional) - {playing: bool exact, song_position_normalized: number tol 1e-4}
- **guards**: write_mode=True; session arg `session_fingerprint`; expected_before: {"keys": ["playing", "song_position_normalized"], "rules": "_track_b_expected L4549-4563: must be a non-empty object, unknown key refused; each given key compared via _expect_track_b_value L4573-4596 (bool keys must be bool; int keys must be int; text keys must be str; tolerance only where stated)"}; identity args: none; omitted guard => **skipped**
  - omitted `session_fingerprint`: skipped when omitted/null (L2857)
  - omitted `expected_before`: skipped when omitted/null (L2869-2873, null == omitted)
  - omitted `unknown_args`: any arg other than playing, position, session_fingerprint, expected_before => refused (L4630-4636)
- **effect**: transport.stop() then transport.setSongPos(0.0) (always, not conditional)
- **readback**: by_handler=True; tolerance=0.0001; spans idle ticks=True. Result keys: command, requested{playing,position}, before{playing,position}, after{playing,position}, verified_fields{playing,position}, verified, undo_point_created(None), session_fingerprint, session_precondition_applied, expected_before_applied
- **refusal**: zero_entry: All validation, session precondition and expected_before comparison happen inside the generator BEFORE the FL setter (no progress object; errors come back as {ok:false,error:'ValueError: ...'} with no *_outcome field). Error text of expected_before failures says 'nothing was changed'. Also refused earlier by _dispatch (write mode off / project loading). | failed_after_mutation: No error is raised for a missed write: result.verified=false. Project load during the pending tick => error 'outcome is unknown and it was not resumed' (L6529). No rollback anywhere. | error_shape: {ok:false,error,trace}
- **independent_read**: `project.info` -> playing and song_pos (normalized 0..1) (args: {})
- **undo**: no
- **python_caller_today**: performance.TrackBController.stop (performance.py L1872) -> _call (L1544-1592); adds: strict local arg typing, fresh ping + write-mode + session check (_require_writable L693-724), ALWAYS binds dispatch to the fresh session (session_binding_source caller_supplied|fresh_handshake), echoed command/session/applied-flag consistency checks (L1568-1586), per-field verified consistency (_require_verified_value), warnings; never retries. Broker: session_fingerprint + expected_before (or expected_current) mandatory (write_policy.validate)
- **native_evidence**: none found (listed only in capability discovery/inventory files such as audit/stage1o/discovery.json; no live acceptance record)

## Guard coverage (bridge level)

Legend: write_mode = refused by `_dispatch` unless session write mode is on; optional = skipped when omitted. Always-on pinned guards (mixer anchor, parameter fingerprint) are noted in the identity column. Weakest at the bridge: arrangement.add_markers, automation.record_value, channel.trigger_note, channels.rerollLoopStarterLoop, project.save_new_version (no handler readback / hard-coded verified=false), and every command called without expected_before/session_fingerprint.

| command | write_mode | session_fingerprint | expected_before | identity guard | readback by handler | verified can be false-positive / weak |
|---|---|---|---|---|---|---|
| arrangement.add_markers | yes (dispatch) | optional | n/a | none | yes | verified hard-coded false (times unobservable) |
| automation.record_value | yes (dispatch) | optional | optional | none | yes | verified hard-coded false (automation point unobservable) |
| channel.route_to_mixer | yes (dispatch) | optional | optional | expected_before.channel_fingerprint, expected_before.mixer_target (+always-on anchor) | yes | ok |
| channel.select | yes (dispatch) | optional | optional | none | yes |  |
| channel.set_identity | yes (dispatch) | optional | optional | expected_before.channel_fingerprint | yes |  |
| channel.set_mix | yes (dispatch) | optional | optional | expected_before.channel_fingerprint | yes |  |
| channel.set_pitch | yes (dispatch) | optional | optional | expected_before.channel_fingerprint | yes |  |
| channel.set_solo | yes (dispatch) | optional | optional | expected_before.channel_fingerprint | yes |  |
| channel.swing (fork phase 2, rewritten 16.11.2026, hardened 19.11.2026) | yes (dispatch) | optional | optional (only `swing_raw`, int 0..128) | none | yes | one REC write (raw = round(swing * 128), flags pinned to 1/16 and read flag 2); the read-back uses the same REC event; other channels' swing mix is read before and after (`other_channels_unchanged`); since 19.11.2026 one resolver for read and write (`REC_Chan_SwingMix` must be 12, `REC_InvalidID` must exist, `getRecEventId(channel, True)` must give a valid base), an unreadable channel is accepted only for audio and automation clips (types 4, 5; `channels_without_swing`), otherwise the write is refused, and the event and value are resolved again in the write's own callback; unit is FL's native one, not checked against the UI; an exception after the write is unknown |
| general.main_shuffle_set (new 16.11.2026, operation `general.main_swing`) | yes (dispatch) | optional | optional (only `swing_raw`, int 0..128) | none | yes | one REC_MainShuffle write with the same flag pinning; read-back through the same event plus `channels.getSwing()` (`getter_agrees`); an exception after the write is unknown |
| channel.trigger_note | yes (dispatch) | optional | optional | none | NO | no state readback possible |
| channels.rerollLoopStarterLoop | yes (dispatch) | optional | optional | expected_before.channel_fingerprint | NO | dispatch only; verified always false |
| creative.prepare_piano_roll | NO | optional | n/a | target_fingerprint | yes | target_fingerprint and session optional at bridge |
| mixer.select_track | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | no undo; weak independent read |
| mixer.set_arm | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | toggle-only native call, single shot |
| mixer.set_color | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_eq | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_mute | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_name | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_pan | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_send | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_send_level | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_solo | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_stereo_separation | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| mixer.set_volume | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | bare scalar guard has no identity; verified = readback within 1e-4 |
| mixer.set_volume_db | yes (dispatch) | optional | optional | expected_before.mixer_target (+always-on anchor) | yes | overall strong (anchor always on); expected_before optional at bridge; legacy bare scalar has no identity |
| pattern.clone (fork phase 2) | yes (dispatch) | optional | optional | expected_before.name | yes | one clonePattern(source) call; the read proves only that a pattern was added, not that it is a copy |
| pattern.move (fork phase 2, enabled 16.11.2026) | yes (dispatch) | optional | optional | expected_before.name | yes | args `pattern`, `direction` (1 or -1); refused unless the pattern group All patterns is active (since 19.11.2026); pins the Picker selection to the pattern first (not restorable side effect: selection and current pattern follow it), then the whole domain 1..patternMax, the group and the pattern count are checked again in the same callback as the one movePattern(direction); a selection that cannot be pinned (or a changed group or count) is unknown and movePattern is not called; verified None when the two rows look the same |
| pattern.select | yes (dispatch) | optional | optional | none | yes |  |
| pattern.set_identity | yes (dispatch) | optional | optional | none | yes |  |
| pattern.set_length | yes (dispatch) | optional | optional | none | yes |  |
| playlist.set_identity | yes (dispatch) | optional | optional | none | yes |  |
| playlist.set_state | yes (dispatch) | optional | optional | none | yes | selection is a toggle |
| plugin.select_preset | yes (dispatch) | optional | optional | target_fingerprint | yes | ok:true with outcome unknown/not_reached is possible - caller must inspect outcome |
| plugin.set_param | yes (dispatch) | optional | optional | expected_before.target_fingerprint, expected_before.parameter_name (+always-on pinned fingerprint) | yes | verified may rest on display change only (verification_basis); identity guard only pins to caller's observation if fp/name supplied |
| plugin.set_param_display | yes (dispatch) | optional | optional | expected_before.target_fingerprint, expected_before.parameter_name (+always-on pinned fingerprint) | yes | search moves the control through many probe values |
| plugin.set_param_option | yes (dispatch) | optional | optional | expected_before.target_fingerprint, expected_before.parameter_name (+always-on pinned fingerprint) | yes | sweep mutates the control before the 'option not found' refusal |
| project.redo | yes (dispatch) | optional | optional | none | yes |  |
| project.save (fork phase 2, host-disabled PERMANENTLY, decision 19.11.2026) | yes (dispatch) | optional | n/a | none | yes (unsaved flag) | overwrites the project file; the script does not know the path: the host's record of the load `fl_open_project` requested (`session_binding`) is a necessary condition only, not proof of the open path (a manual Save as to a same-named file in another folder redirects the overwrite), so the operation stays disabled through MCP; an exception after the call is unknown |
| project.save_new_version | yes (dispatch) | key required (null skipped) | n/a | none | NO | no readback at the bridge; host verifies the file |
| project.set_time_signature_numerator | yes (dispatch) | optional | optional | none | yes |  |
| project.undo | yes (dispatch) | optional | optional | none | yes |  |
| sequencer.set | yes (dispatch) | optional (skipped) | forbidden; expected_digest REQUIRED | expected_digest | yes |  |
| session.set_write_mode | NO | REQUIRED | n/a | none | yes | confirm_user_present is only a boolean argument; nothing at the bridge proves a human is present |
| transport.set_loop_mode | yes (dispatch) | optional | optional | none | yes | toggle-type native call |
| transport.set_metronome | yes (dispatch) | optional | optional | none | yes |  |
| transport.set_playing | yes (dispatch) | optional | optional | none | yes |  |
| transport.set_precount | yes (dispatch) | optional | optional | none | yes |  |
| transport.set_recording | yes (dispatch) | optional | optional | none | yes | toggle-only native call |
| transport.set_song_position | yes (dispatch) | optional | optional | none | yes |  |
| transport.set_tempo | yes (dispatch) | optional | optional | none | yes |  |
| transport.stop | yes (dispatch) | optional | optional | none | yes |  |
