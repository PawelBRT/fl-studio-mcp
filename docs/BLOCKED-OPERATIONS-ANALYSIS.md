# Blocked and unproven FL operations: code analysis (15.11.2026)

Read-only analysis. Nothing was run against FL. Sources: bridge script `fl_studio/bridge/fl_script/device_UniversalBridge.py`
(`B:` line refs below, vendored, never edited), `fl_studio/bridge/client.py` (`C:`), `fl_studio/providers/midi.py` (`M:`),
`fl_studio/write.py` (`W:`), `fl_studio/data/write_rules.json`, live receipts in `docs/evidence/` and `archive/audit/restructure/`.
FL's own stubs on disk are only `Shared/Python/Lib/midi.py` and `utils.py` (constants, no function docs). Statements about FL
API functions that are NOT in this repo's script or in that `midi.py` are marked `[from memory]` and must be confirmed live.
Confidence tags: [code] read in source, [evidence] in a receipt, [inference] reasoned, [memory] unverified.

## 0. Cross-cutting facts that decide most outcomes

1. Documented operations are not selectable through MCP (`W:EVIDENCE_FLOOR = synthetic_test`, W:38). The only way to run them
   is an in-process script calling `GuardedWriter.write(..., min_evidence="documented")` as `scripts/live_trial4.py:255-259`
   does. `allow_documented_for` accepts only `channel.set_solo` (W:41). [code]
2. The stack latches writes whenever the bridge result says `verified: false` (W:798-801, W:673-676). Three handlers hard-code
   `verified: false` (add_markers B:6141, record_value B:6267, reroll B:5914), so a perfectly executed call ALWAYS latches. The
   latch is a stack decision, not evidence that FL misbehaved. [code]
3. A handler `ValueError` raised after the handler started (e.g. "automation capture requires active playback") has no typed
   proof, so `_classify_write_error` (M:177-250) returns `unknown`/BRIDGE_REJECTED and latches, even though the handler raised
   before `_save_undo` and changed nothing. Only `_GATE_LOADING` and the write-mode-gate text are accepted as refusal proof
   (M:111-125). [code, evidence: raw/automation-record-20261115.json shows `outcome: unknown`, latch set, for a pure refusal]
4. Timeouts: client idle deadline `FL_BRIDGE_TIMEOUT` (default 30 s, C:53) is reset ONLY by frames of the active reply
   (C:1077-1078, `mid == _active_request_id`); the bridge's heartbeat hello (mid 0, every 50 ticks, B:7112) does not count.
   Hard deadline `min(5*timeout, 180)` (C:157-158, 1145-1152). There is no per-call timeout in `MidiBridge` (M:285-514), only the
   process-wide env. The bridge sends nothing while a job runs: a generator `yield` sends no progress frame; the reply is
   produced once at `StopIteration` (B:6549-6555). [code]
5. A new correlated MIDI request makes the bridge `gen.close()` every pending job and clear the outbox (B:7207-7223). A
   timed-out sweep is therefore cut mid-way by the next request (the retry ping), with NO restore: the sweep has no `finally`
   and `_parameter_operation` catches `Exception`, not `GeneratorExit` (B:3092). [code]
6. Ticks: `OnIdle` ~20 ms nominal; ONE `next()` of ONE job per tick (B:7357-7367, 6517-6548); one SysEx frame per tick on Windows (B:160).
   A guarded write costs ~7 s with 4 MIDI calls (0.8-2 s each), so the real tick is probably 50-100 ms. [evidence + inference]
7. Independent reads available: `project.info` (`playing`, `recording`, `precount`, `undo_history_position/count`, unsaved flag,
   B:~915-940); `channels.list` `type_name` incl. `automation_clip` (B:2470-2549); `mixer.peaks` (`observed_idle_tick`, `playing`,
   `song_position`, `peak_l/r`, B:1034-1082). [code]
8. Latch handling in every experiment: after an expected latch the stack refuses ALL further writes (including `transport.stop`,
   `set_recording false`) with WRITES_LATCHED until `fl_write_ack` (needs `latch_id`). Plan the ack BEFORE the cleanup calls and
   only after reading FL state (AGENTS rule 3). Otherwise FL stays in playing+recording.

Safety frame for every experiment: scratch copy only in `projects/_live-tests/<date>/`, never the owner's open project
(AGENTS rule 1); write mode on only for the run; one write per step; after any `unknown` stop and read state.

---

## 1. `plugin.set_param_option` (FLEX param 37 "Delay", option "Off")

### 1.1 What the handler does (B:4183-4350)
1. Validate target, plugin present, `param`, `option` non-empty, `steps` 2..256 default 64 (4212-4223; B:112-113). `param` was the
   int 37, so `_resolve_named_param` returns at once without a scan (B:4016-4017). [code]
2. Session check; `_parameter_identity_guard` (plugin fingerprint; `check()` before EVERY write and after EVERY yield, B:3103-3141);
   `if expected_before: yield` (4239); read `original` value/display (4244-4249); `_expect_plugin`; `_save_undo` (4255: an undo
   point exists BEFORE any move). [code]
3. `_sweep_options` (B:4134-4164): `value = step/(steps-1)` for each step; `write(value)` TWICE (guard + `plugins.setParamValue`,
   B:3054-3061); `yield`; guard; read `getParamValueString`/`getParamValue`. 64 steps = 64 yields, 128 setter calls, ~128 getters,
   ~190 cheap identity guards (B:1291-1317). The control is walked 0.0 -> 1.0. [code]
4. `_option_runs` keeps the middle value of each run of equal text (4167-4180); match is case-insensitive equality (4267-4272).
   Not found: restore `original` twice, yield, read back, raise with the option list (4274-4312). Found: write the chosen value
   twice, yield, read display, up to `WRITE_ATTEMPTS`=2 cycles (3144-3164); `verified` = display equals option (4315-4348). [code]
5. Duration ~68 ticks: 1.4 s at 20 ms, ~3.5-7 s at the observed 50-100 ms tick. A healthy sweep ends far inside 30 s. No progress frame
   is sent (section 0.4). Only `steps` limits the sweep (the whole 0..1 range is always walked); `steps=2` probes 0.0 and 1.0. [inference]

### 1.2 What the live receipts really say
- Receipt `archive/audit/restructure/live-trial3-20261114-latch-param-option.json`†: write started 07:34:05.868, latch 07:34:37.377 =
  31.5 s = the 30 s idle timeout plus pre-reads. "TimeoutError: no MIDI reply progress within 30.0s", LINK_LOST, `bridge_error: {}`
  (the bridge never replied). Args: `param 37`, `option "Off"` (the CURRENT display, to learn the list; `scripts/live_trial3.py:476-483`),
  default 64 steps, `expected_before.normalized_value` 0.0. [evidence]
- Next, `live-trial3-20261114.json` (~2254-2302): two `read plugin_params` -> NOT_CONNECTED (all transports tried), StepStop, and the
  next write at 07:36:21 was refused by the latch. So the bridge was silent from ~07:34:07 to at least ~07:36:20 (~2.5 min, including
  fresh handshakes). [evidence]
- The "about 25 minutes of retries" (KNOWN-ISSUES, STATUS) is NOT supported by any receipt: that is roughly the whole trial-3 run
  (07:07 to 07:36). The failure is one 30 s timeout plus ~2 minutes of failed reconnects; nothing retried the call. [evidence]
- Not recorded: how the link came back. The trial-1 precedent (KNOWN-ISSUES row 19, F34/F42: link vanished, came back after restarting
  FL and loopMIDI) shows total silence can happen WITHOUT any sweep.

### 1.3 Was the link really lost?
Hypotheses ranked by fit:
- H1 (client timed out while FL still swept): rejected as sole cause. `_pump` runs every tick before `_advance_jobs` (B:7357-7366), so a
  slow sweep still answers the next ping within a tick, and any new request aborts the sweep (0.5). But the ping got NO answer for
  >2 min (NOT_CONNECTED). [inference]
- H2 (FL script thread stalled in a native call during the sweep; F35 "device getters can hang FL"): total silence including heartbeat
  and handshake is what a blocked `OnIdle` looks like. Candidate trigger: 128 rapid full-range writes to one FLEX control (the
  successful `set_param_display` search was similar but on a numeric attack control). Against it: the note "FL answered, the bridge
  did not". Moderate. [inference]
- H3 (loopMIDI/MIDI link dropped by coincidence; precedent in trial 1): explains total silence; coincidence with the single most
  unusual call is suspicious. Moderate. [inference]
- H4 (script disabled by FL): `OnIdle` catches `Exception` (B:7367-7369); only a native fault would. Low. [code]
Nothing in the repo separates H2 from H3 (no Script output log kept).

### 1.4 What would have to be true
Either the sweep does not stall FL for the chosen control (H2 false) or the link loss was unrelated (H3). Success = `ok:true`, `options`
non-empty, `selected` "Off", `verified:true`, `after.display` "Off", `undo_point_created:true`, within ~10 s.

### 1.5 State left when interrupted
The control stays at the last probe written (value = k/63 for the last completed step; likely between 0 and 1, i.e. NOT "Off"),
because there is no restore on `gen.close()`. One undo point exists (`_save_undo` ran before the sweep). Check on a scratch copy:
`plugin.params` filtered to index 37 (value/display) and `project.history` count vs. the pre-call count. Restore: `plugin.set_param`
to the original 0.0 (live-proven op) or `project.undo`. [code + inference]

### 1.6 SAFE experiment (scratch copy; all steps read-first)
Env for the run: `FL_BRIDGE_TIMEOUT=120` (idle 120 s, hard `min(600,180)=180` s) set before the client is created (script env, or
the MCP server env). This removes the client-timeout confound without code changes. Use an in-process script (documented floor).
```
R1 fl_state ranges project            -> record session_fingerprint, undo_history_count, playing=false, unsaved
R2 fl_state mixer.peaks x3 (about 5 s apart) -> observed_idle_tick delta / wall seconds = real tick period (ticks/s)
R3 fl_state plugin_params {target_kind:"channel_generator", channel:4, use_global_index:true, index_scope:"global",
   offset:37, limit:1}                 -> value 0.0, display "Off", target_fingerprint FP
W0 fl_write_mode on (guard: session_fingerprint)
E1 (control) plugin.set_param_option on a DIFFERENT enumeration, small:
   a mixer effect on an unused insert (scratch) whose param display is non-numeric (pick via R3-style scan using the
   `texty` filter of live_trial3.py:465); args {target_kind:"mixer_effect", track:T, slot:S, param:P, option:<current display>,
   steps:8}; guards session_fingerprint + expected_before{target_fingerprint, parameter_name, normalized_value}
E2 same on FLEX 37 with steps:2   -> probes only 0.0 and 1.0
E3 same on FLEX 37 with steps:8, then 16, then 64 (one per call, only if the previous returned ok:true)
```
After EVERY call: R1, R3 and a `ping` (link alive). Expected: ok:true, `options` list, `verified:true`, `after.display` == option.
- E1, E2, E3(64) all ok within 30 s -> trial-3 failure was H3 (link fluke); op provable.
- E1 ok, E2 stalls (no reply, then NOT_CONNECTED) -> a non-zero write to FLEX 37 stalls the script thread (H2, control specific):
  keep FLEX 37 refused, mixer effects may still be fine. E1 stalls -> the sweep itself is unsafe on this build.
- Reply only after >30 s with timeout 120 -> sweep is slow: per-call timeout (1.7a) and fewer steps.
Worst case: FL/script hangs: restart FL and loopMIDI by hand (scratch only), latch set (ack after reading state), control left
mid-range on the scratch copy. Never retry after `unknown`; stop at the first failure.

### 1.7 Our-side changes to make it selectable (no bridge edit)
a. Per-call timeout: `MidiBridge.write` has none. Add an optional `timeout_s` per command (e.g. 120 for
   `plugin.set_param_option`) applied to the client for that call (client `timeout` is read in `_MidiTransport.request`,
   C:1144-1151). Risk: the MCP client's own tool timeout (not visible here) may be shorter.
b. Rule restriction: in `write_rules.json` force a small `steps` (e.g. max 16) and require `expected_before.normalized_value`
   plus `parameter_name`, so a hung call leaves fewer applied steps; refuse FLEX param 37 until E2 passes.
c. Raise evidence to `synthetic_test` only after E1-E3; `verify` = `plugin.params` display of the index equals the option.

---

## 2. `automation.record_value`

### 2.1 What the handler does (B:6206-6273)
1. `_lean_value(a,"value_normalized",0..1)`, `_check_session_precondition`, `_automation_target` (B:6149-6203): target_kind
   mixer (volume, pan, stereo_separation) or channel (volume, pan, needs `index_scope: global`); builds `event_id` =
   `REC_Mixer_Vol/Pan/SS + mixer.getTrackPluginId(index,0)` or `REC_Chan_Vol/Pan + channels.getRecEventId(index,True)`. [code]
2. Refuses with ValueError if NOT `transport.isPlaying()` ("automation capture requires active playback") then if NOT
   `transport.isRecording()` ("... requires FL recording to be enabled") (6215-6218). Both refusals precede `_save_undo`: nothing
   changed. No check of precount, loop mode, song/pattern mode or record-mode target (not readable from the API). [code]
3. Read `before` via the getter, optional bare numeric `expected_before` within 1e-4 (6219-6228), record song position, `_save_undo`
   (6232), `controller_value = round(normalized * midi.FromMIDI_Max)` (local midi.py: 1073741824), `flags = midi.REC_MIDIController`
   (= UpdateValue|UpdateControl|ShowHint|InitStore|SetChanged|SetTouched|FromMIDI), and the ONE API call
   `general.processRECEvent(event_id, controller_value, flags)` (6235-6238). `yield` once, read the control back (tolerance 2e-3),
   read position and playing/recording again (6239-6249). [code]
4. Returns `control_value_verified`, `capture_conditions_held`, `process_rec_event_result`, positions, and hard-coded
   `verified:false`, `automation_event_recorded:null` ("unavailable_no_public_point_getter") (6250-6273). The hard-coding is
   deliberate: FL has no getter for automation points/clips in this API, so event capture cannot be proven by the handler. The
   control readback proves only that the REC event moved the live control, not that a point was stored. [code]

### 2.2 Live findings and probable causes
- 14.11: refused "requires active playback" (stopped). 15.11 06:43:46 (raw/automation-record-20261115.json): refused "requires FL
  recording to be enabled"; the playing check comes first (B:6215), so FL WAS playing, recording off. A pure pre-mutation refusal,
  yet stored as `outcome: unknown` + latch (section 0.3). [evidence]
- Then recording was enabled first and `transport.set_playing true` did not verify as playing (wrapper post-read of `project.info`
  or the bridge's `after`); latch; the next record_value got WRITES_LATCHED (raw/...-rec.json). No receipt of the set_playing step is
  archived. [evidence + doc text]
- Why `isPlaying()` may be false right after `transport.start()` with recording on [inference]: `cmd_transport_set_playing`
  (B:4604-4626) calls `transport.start()`, yields ONE tick, reads `isPlaying()`. (a) Precount: trial-3 project had precount on
  (live-trial3-20261114.json ~2279-2294); with record armed FL counts in first and `isPlaying()` is plausibly false for a bar; one
  tick is far shorter. Most probable. (b) "Wait for input to start playback" (`midi.FPT_WaitForInput`=111; reading it needs
  `ui.isStartOnInputEnabled` [memory]). (c) One tick too short when recording (record-off cases verified live with the same read).
- "Playing first, then recording on while playing" was NEVER tried; the 15.11 refusal proves playing-with-record-off is reachable.
  It avoids (a) and (b) if FL counts in only when playback STARTS armed [memory, to test].

### 2.3 What would have to be true
FL playing and recording at the instant of the call; the REC event accepted with `REC_FromMIDI` flags; recording of automation
enabled in FL's record target (not readable); the target not already driven by a clip. Then FL creates an automation clip (type
5 channel) and a playlist clip [memory].

### 2.4 Proposed order and guards (scratch copy, song mode)
Keep latch consequences in mind (cross-cutting 8); steps marked (S) = in-process script, (T) = MCP tool.
```
 0 (T) fl_state project               -> S0 = {playing:false, recording:false, precount:P0, undo count U0, unsaved}
 1 (T) fl_write_mode on               guard session_fingerprint
 2 (T) fl_transport set_precount {enabled:false} expected_before {enabled:P0}    (live-proven op; verify project.info.precount)
 3 (T) fl_transport set_loop_mode {loop_mode:"song"}   optional; expected_before {loop_mode:<current>}
 4 (T) fl_transport set_playing {playing:true}   expected_before {playing:false}   -> verified via project.info.playing
 5 (T) fl_transport set_recording {recording:true} expected_before {recording:false}  (while playing)
       PATH B (tests the precount hypothesis): swap 4 and 5 with precount OFF; compare with the 15.11 failure.
 6 (S) record_value, documented floor:
       args {target_kind:"mixer", target_index:T0, property:"volume", value_normalized:0.6}
       guards session_fingerprint, expected_before {value: <current normalized volume read in step 0>}
       T0 = an UNUSED insert (not 0, not an owner track); expected result: applied, bridge verified:false,
       control_value_verified:true, capture_conditions_held:true, song_position_after > before  -> stack latches (expected)
 7 (T) fl_state project + mixer_track T0 -> playing still true, recording true, volume ~0.6, undo count > U0
 8 (T) fl_write_ack {latch_id}        only after step 7 shows the expected state
 9 (T) fl_transport set_recording {recording:false} expected_before {recording:true}
10 (T) fl_transport stop {playing:false, position:0.0} expected_before {playing:true}   (NO position in expected_before)
11 (T) fl_transport set_precount {enabled:P0} expected_before {enabled:false}
12 (T) fl_state channels + project + fl_state playlist
```
Independent verification of capture (none is a point readback):
- `channels.list` after step 10: a new channel with `type_name == "automation_clip"` is strong evidence (Gopher probe 7 used channel
  count the same way). Also `undo_history_count` beyond the handler's +1 and `song_length_ms`. [inference]
- Best proof, and a donor for the missing FLP decoder (STATUS: needs FL-saved projects with known automation): after stop,
  `project.save_new_version` (needs stopped, B:5290), then diff event bytes against the pre-record save (`flp verify` lists
  automation `not_compared`, KNOWN-ISSUES row 40). Known value 0.6 and position make it a reference.
Failure signatures: step 4 `after:false` -> read state, do NOT retry; step 6 refusal -> state changed between steps; control moved but
no automation_clip -> FL did not record (record target not automation). Worst case: one scratch insert volume changed, one automation
clip + playlist clip in the copy, FL left playing+recording if the latch is not acked before cleanup (ack, then steps 9-11).
Undo via `project.undo` (live-proven) or discard the copy.

### 2.5 Our-side changes
a. Refusal allow-list in `M:_gate_refusal`: (command, exact text) pairs for guards that raise before any `_save_undo`: record_value
   (both texts), add_markers ("arrangement marker writes require stopped playback"/"... recording to be off"),
   `project.set_time_signature_numerator`; a test asserts each string exists in the vendored script before any mutation.
b. `bridge_verified_ignored: true` per-operation rule with mandatory `proof` (`control_value_verified`, `capture_conditions_held`):
   outcome `applied`, `verified: null`, `verified_complete: false`, `not_independently_checked: ["automation_point"]`, no latch.
   New branch at W:798 plus tests; independent read = `channels.list` automation_clip count (new check kind "count_increased").
c. Wrapper preflight: refuse locally (nothing sent) unless `project.info` shows playing and recording true.
d. Keep `documented` until 2.4 passes; then `synthetic_test` with the precount-off precondition noted.

---

## 3. `arrangement.add_markers`

### 3.1 Handler (B:6069-6146)
Validates 1..32 entries `{time_ticks 0..2^31-1, name<=64}`; refuses while playing/recording (6103-6106); `before` = names from
`arrangement.getMarkerName(i)` until a blank (B:5930-5938); `_save_undo`; per marker `arrangement.addAutoTimeMarker(ticks, name)` and
`arrangement.currentTimeHint(1, ticks)` (formats the REQUESTED ticks, not a read); `yield`; names again; `names_verified` = each
requested name's count grew accordingly. Always returns `times_verified:false`, `verified:false`. [code]

### 3.2 Why nothing reads markers back
Live (trial 4): executed, undo +2, `verified:false` => latch. The handler reads names twice, but only inside the write: no standalone
read exists (`getMarkerName` appears once in the script, B:5934) and the API has no marker-time getter. Latch cause = hard-coded
`verified:false` plus no `verify` rule. The 14.11 receipt probably carried `names_verified:true` (not archived; re-check). [code]

### 3.3 Indirect verification without changing the script
- Names: `after_marker_names`/`names_verified` ARE a later-tick handler readback; use them as proof of existence and name.
- Times: impossible with existing commands. `arrangement.selection` (B:949-987) shows selection endpoints only; moving the playhead to
  a marker needs `arrangement.jumpToMarker` [memory] or `FPT_MarkerJumpJog`(35) via `globalTransport`, neither exposed.
- File level: `project.save_new_version`, then diff the FLP event bytes (`fl_studio/flp` has no marker decoding, but the new events and
  stored time bytes are visible). Only route to verify TIMES today. Undo +2 is a weak "something changed" signal.
A new READ handler `arrangement.markers` (names, count, times if a getter exists [memory]) would be needed for live verification.

### 3.4 Safe experiment (scratch copy)
```
R: project.info (playing false, recording false, undo U0)  +  project.history
W0 fl_write_mode on
W1 (S, documented) arrangement.add_markers {markers:[{time_ticks:0,name:"MCP-TEST-A"}]}   guard session_fingerprint
   expect: applied, names_verified:true, after_marker_names includes MCP-TEST-A, verified:false (-> latch expected)
R: project.history (U0+2), project.info ; then fl_write_ack {latch_id} after reading
W2 (optional) 2 markers with the same name -> checks the multiplicity logic
W3 project.save_new_version (stopped) -> diff FLP bytes vs the save before W1 (events added)
Undo: project.undo x2 (live-proven), re-check names_verified is not reachable afterwards (no read) -> compare FLP
```
Worst case: 1-2 extra markers and undo entries in the scratch copy.

### 3.5 Our-side change
Rule `bridge_verified_ignored` + proof `names_verified: true` (2.5b): `verified: null`, `verified_complete:false`,
`not_independently_checked: ["time_ticks"]`; add the pre-mutation refusal strings (2.5a).

---

## 4. `channel.trigger_note`

### 4.1 Handler (B:5782-5860)
Validates note 0..127, velocity 1..127, `duration_ms` 20..5000 (default 250), `midi_channel` -1..15; session + `channel_fingerprint`;
refuses an overlapping same note; `channels.midiNoteOn(index, note, velocity, midi_channel)`; loops one yield per tick until
`idle_tick + ceil(duration/20)`; `finally` sends note-off (velocity 0). Returns `dispatched`, `note_off_sent`; no `verified` key, no
undo point. Unverifiable: FL has no voice/audio getter and the handler reads nothing. Trial 4 confirmed dispatch and note-off only. [code]

### 4.2 Can `mixer.peaks` be independent evidence?
- Not DURING the note: the job holds the bridge until its reply; any new correlated request (even a read) makes the bridge
  `gen.close()` the job, whose `finally` sends the note-off at once (section 0.5); the client also serialises calls. [code]
- Right AFTER the reply it can: peaks are live meter values (`mixer.getTrackPeaks`, B:1052-1053) that decay fast, so only a tail longer
  than the 1-2 s MIDI round trip shows (long release or reverb/delay on the insert; `duration_ms` 1000-2000). Insert =
  `channels.list[channel].mixer_track`; also read track 0. Transport stopped, everything else silent. [inference]
- Quality: peaks > 0 after the trigger (0 before) is good evidence the channel produced signal; 0 proves nothing. Not an audition.

### 4.3 Experiment
R0: `mixer.peaks {only_used:false}` for track 0 and the channel's insert T twice (baseline 0). W (script, documented):
`channel.trigger_note {channel:C, index_scope:"global", note:60, velocity:100, duration_ms:1500}`, guards session +
`expected_before{channel_fingerprint}` -> `dispatched:true`, `note_off_sent:true`. R1: `mixer.peaks` immediately (no call between),
R2 ~1 s later (decay). Success: R1 > 0 on T and 0, R0 == 0. R1 == 0 is inconclusive (tail too short): add a reverb tail and repeat
(`duration_ms` 5000 does not help, same latency). Worst case: an audible note up to 5 s, no project change, no undo point.

### 4.4 Our-side change
Result has no `verified`. A `verify` rule on `mixer.peaks` (peak on the channel's insert > 0, positive-only, never false) needs a new
check kind in `W:run_checks`. Low value; keep `documented` unless the owner asks.

---

## 5. `channels.rerollLoopStarterLoop`

### 5.1 Handler (B:5863-5922)
Synchronous (runs inside `_pump`). Args only `channel, index_scope, session_fingerprint, expected_before`; channel guard,
`channel_fingerprint` precondition, `_save_undo`, then `channels.rerollLoopStarterLoop(index, True)` in try/except (exception ->
warning, `dispatched:false`, never retried); reads the `after` fingerprint; returns `dispatched`, `identity_verified:false`,
`verified:false`, `verification_basis:"dispatch_only_no_identity_readback"`. [code]

### 5.2 Needs and verification
- Needs a Loop Starter channel (no type in `CHANNEL_TYPE_NAMES`; recognise it via `plugin`/`generator_name` in `channels.list`
  [memory]); none in the scratch projects.
- The API function is NOT proven to exist: `api.candidates` (B:703-726, live archive live-read-20261113.json) found
  `fillEachNSteps`, `rerollLoopStarterSample`, `rerollLoopStarterSteps` present and callable, but does not check
  `rerollLoopStarterLoop`. If absent, `AttributeError` becomes a warning with `dispatched:false` after an undo point was made. [evidence]
- Independent signals (not identity proof): `sequencer.get` before/after, `plugin.params`/`current_preset` before/after,
  `project.history` +1, unsaved flag.

### 5.3 Experiment (needs a project with a Loop Starter channel; owner or donor FLP supplies it)
R: `channels.list`, `sequencer.get`, `plugin.params`, `project.history`. W (script, documented): `channels.rerollLoopStarterLoop
{channel:C, index_scope:"global"}`, guards session + `expected_before{channel_fingerprint}`. Expect `dispatched:true`, `verified:false`
-> latch (expected); R again and diff; ack; `project.undo` to revert. Worst case: loop/steps of one channel changed (undoable).

### 5.4 Our-side change
`bridge_verified_ignored` with proof `dispatched: true`; verify rule comparing `sequencer.get` before/after. Selectable only after one
live run on a Loop Starter project shows `dispatched:true`.

---

## 6. `fl.state.shuffle` (F48: "channels.getShuffle is unavailable")

### 6.1 What the read does (B:729-747)
`vars(channels).get("getShuffle")`; if not callable -> ValueError "channels.getShuffle is unavailable; nothing was changed" (live on
FL 26.1.7 build 5654; archive F48: the engine binary has no `getShuffle` string; UI showed Main Swing 0%). Otherwise two immediate
reads must be equal and in 0..1. Result key `shuffle_normalized`. [code + evidence]

### 6.2 Another exposed call?
- No existing bridge command reads the main swing. FL's own `midi.py:260-262` defines `REC_MainShuffle` (also `REC_MainVol`,
  `REC_Tempo`, per-channel `REC_Chan_SwingMix`), and `general.processRECEvent(id, value, midi.REC_GetValue)` (`REC_GetValue` = 1<<1,
  midi.py:312) is the documented read route [memory: returns the normalized value as an int 0..FromMIDI_Max]. The bridge calls
  `processRECEvent` only with write flags (`automation.record_value`). Archive stage 3d (F48) designed this "bounded REC diagnostic"
  and never deployed it. Reading shuffle therefore needs a NEW read handler; units must be checked against the UI "Main Swing".
Status: known limitation; not runnable now.

---

## 7. Things with no route today

| Operation | Existing bridge commands | FL Python API support | Gopher (its own list) |
|---|---|---|---|
| Clone pattern | none (`pattern.select/set_length/set_identity`) | not in local stubs; `patterns.*` has no clone [memory]; `FPT_Copy/Paste` (midi.py 51-52) via `globalTransport` act on the FOCUSED window (UI state dependent) | declared NOT able ("does not clone or delete patterns") |
| Delete pattern | none | `FPT_Delete`(54) on focus only; no `patterns.delete` [memory] | declared NOT able |
| Reorder effect slots | none (`mixer.list` reads slots) | no slot-move call [memory] | declared NOT able |
| Remove a mixer effect | none | no `plugins.remove`/`mixer.removeSlot` known [memory] | ABLE ("adds and removes mixer effects"), only adding was probed live (probe 2) |
| Delete a channel | none | `channels.deleteChannel`? not confirmed [memory]; FPT_Delete only on focus | declared ABLE ("removing channels"), not probed |
| Load sample into sampler channel | none (`channel.route_to_mixer`, `set_identity` only) | no `channels.loadSample` known [memory] | probe 10 skipped, unknown |
| Save project (plain save) | `project.save_new_version` only (writes `name_N.flp`) | YES via `transport.globalTransport(midi.FPT_Save=92, 1, PME_System, GT_Global)`, same call pattern as the existing handler (B:5295-5297) | declared NOT able ("does not save") |
| Render/export from open session | none | NO: midi.py has no FPT export/render command | declared NOT able |
| Open piano roll for a channel | `creative.prepare_piano_roll` exists (B:5954-6066: `patterns.jumpToPattern`, `channels.selectOneChannel`, `ui.openEventEditor`/`ui.showWindow(widPianoRoll)`), but is excluded from `M:WRITE_COMMANDS` (M:40-43) | yes (functions used by the handler) | declared ABLE ("open Piano Roll of a channel") |
| Add playlist clips live | none (`playlist.set_state` only track state) | no `playlist` clip-create call known [memory]; `FPT_Paste` focus only | declared NOT able (probe 6 refused) |
| Automation clips | `automation.record_value` (REC events while recording, section 2) | only through recording; no creation call known | declared NOT able (probe 7 refused) |

Notes:
- Plain save: clone of `cmd_project_save_new_version` with `FPT_Save` (B:5294 deliberately has no Save fallback); verify via the unsaved
  flag in `project.info`; scratch copies only; untitled project may open a dialog. New handler needed.
- Open piano roll: wrapper/registry change only: add `creative.prepare_piano_roll` to `M:WRITE_COMMANDS` (navigation, allowed without
  write mode), a rule with `{channel, index_scope:"global", pattern, target_fingerprint}`, `verify` on `creative.piano_roll_target`
  (`channel_indices==[channel]`, `pattern_number`, `piano_roll_visible==true`). `openEventEditor` toggles in some builds (B:6009-6013;
  handled). Needs one live run; moves current pattern/selection.
- Clone/delete/reorder/remove/sample load/add clips: whether the 26.1.7 API has these is unknown (local stubs are constants only);
  a generalised read-only introspection handler (like `api.candidates`, B:703-726) would answer it. Realistic routes today:
  `fl_edit_project` file loop (live-proven 15.11), offline `music_run`/`flp build`, Gopher for effect/channel removal.

---

## 8. Prioritised conclusions

### A. Probably provable with a careful live run, NO code change (use an in-process script with `min_evidence="documented"`)
1. `plugin.set_param_option`: E1-E3 (section 1.6) with `FL_BRIDGE_TIMEOUT=120`; decisive and cheap. First measure the tick rate
   via `mixer.peaks` (R2) to know the true sweep duration.
2. `automation.record_value` via the order precount off -> play -> record on -> record_value -> ack -> record off -> stop ->
   precount restore (2.4). The stack will latch (hard-coded verified:false): ack before cleanup. Independent proof =
   `channels.list` automation_clip + saved-FLP diff.
3. `arrangement.add_markers`: execution plus names readback proven by the result (`names_verified`); times unverifiable (3.4).
4. `channel.trigger_note`: peaks-after-trigger experiment with a tail (4.3); yields positive-only evidence.
5. `channels.rerollLoopStarterLoop`: requires a project with a Loop Starter channel; first just confirm `dispatched:true` (5.3).

### B. Need a wrapper / rules / registry change (no bridge edit)
1. Refusal allow-list for pre-mutation handler guard texts (2.5a): stops needless latches on record_value/add_markers.
2. `bridge_verified_ignored` rule + proof checks, `verified: null`, `verified_complete:false` (record_value, add_markers, reroll,
   trigger_note): needed before any of the four can be selectable; new branch at W:798 plus tests.
3. Per-call timeout and `steps` cap for `plugin.set_param_option` (1.7).
4. Wrapper preflight for record_value (local refusal unless playing and recording per `project.info`).
5. Expose `creative.prepare_piano_roll` (open piano roll for a channel): `M:WRITE_COMMANDS`, rule, verify via `piano_roll_target`.
6. New check kinds in `W:run_checks`: "count_increased" (automation_clip), "changed" (sequencer before/after), positive-only peak.

### C. Need a NEW bridge handler (script change inside FL: out of scope now)
1. `channels.main_shuffle` via `processRECEvent(midi.REC_MainShuffle, 0, midi.REC_GetValue)` (read; F48).
2. A marker read (`arrangement.markers`: names, count, times if the API has a time getter).
3. Plain `project.save` (`FPT_Save`).
4. An automation/clip inspection read (nothing in the API as used; needs an API introspection probe first).
5. Any of: clone/delete pattern, delete channel, remove/reorder mixer effects, load sample into sampler, add playlist clips: first
   an API-introspection read handler (generalised `api.candidates`) to learn which functions exist on 26.1.7 build 5654.
6. Better sweep behaviour for `set_param_option` if H2 is confirmed (e.g. `max_steps`/chunked sweeps with progress frames); a
   progress-frame mechanism would also stop client idle timeouts.

### D. Impossible or not through this stack
- Reading automation points, marker times or loop identity from the live API (no getters; the hard-coded `verified:false` is correct).
- Render/export from the open session (no FPT command; desktop input is forbidden by policy).
- "Was it audible" for trigger_note beyond a positive-only meter reading (AGENTS rule 5: measurement, not audition).
- Clone/delete pattern, reorder effects, add clips live: neither bridge nor Gopher (Gopher says it cannot); use `fl_edit_project`
  or offline generation.

### Open questions
- Was FL's Script output log saved from the 14.11 failure (discriminates H2/H3)? Archive the next set_playing receipt in `docs/evidence/raw/`.

† Not included in the public release / poza wydaniem publicznym.
