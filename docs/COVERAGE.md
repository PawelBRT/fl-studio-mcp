# Coverage: what the server controls, how that was proven, and what cannot be controlled (15.11.2026)

Final report of the "FL control" stage. Registry state: 24 tools, 132 operations: 120 with `native_test` evidence
(89 checked on a live FL 26.1.7, build 5654, and 31 file and analysis tools really used on real
workspace data), 6 with `synthetic_test` evidence (`audio.ab_pack`, the reads `fl_state channel` and `fl_state playlist_track`, `project_render`, `flp notes` and `fl_apply`, tests only for now), 6 with `documented` evidence (they are not selectable: `transport.marker_jump` (tests only, not yet tried live), `mixer.slot_enabled` (live 23.12.2026: a disabled slot could not be re-enabled; for A/B set `mixer.slot_mix` to 0 and back), raw `channel.solo`, `automation.record_value`, `channels.rerollLoopStarterLoop` and `project.save`; for `project.save` the binding to the session (title of the window of the only FL plus the signature of the saved file) was proven live on 16.11.2026 on a working copy, but the operation is PERMANENTLY disabled (owner's decision 19.11.2026 after the second Codex review: the binding records which file the server opened, not which one FL has open; a manual "Save as" changes the target without a trace; save with `fl_save_version`)). The acceptance trial of 16.11.2026 through the write guard proved and made selectable `pattern.move` (one step; `verified` true where the rows differ, `null` for indistinguishable ones), `channel.swing`, `general.main_swing` and `channel.trigger_note` (`verified` stays `null` by design), and the reads `shuffle`, `shuffle_rec` and `channel_swing` have live evidence (the swing unit is not checked in the interface). `pattern.clone` and `arrangement.add_markers` passed a live trial on 15.11 and are selectable, but only partially verified; `creative.prepare_piano_roll` passed a trial on 15.11 and is selectable, but only for channels of the group displayed in the Channel Rack, the others are refused before any change. Selectable live writes: 50 of 55 (`mixer.slot_mix` and `sequencer.step_set` proven 23.12.2026). Glossary: **live evidence** = a trial on a running FL through this server, with its date;
**evidence on real data** (file tools, no FL) = a call through the MCP tool functions on files from the
workspace and a comparison with an independent computation or a pinned value (first run 15.11.2026, re-checked after fixes); this is not a listening test; **fakes** = only tests with a fake bridge or files; **cannot be done** = there is no route or
the route has not been proven. A measurement (peaks, LUFS) and a metadata match are not a listening test.

## a) Summary by area

| Area | Route | State | Evidence |
|---|---|---|---|
| Reading FL state (`fl_state`, 28 scopes) | MIDI | live: 26 of 28 (`channel` and `playlist_track` not yet) (`api_inventory` and `markers` read live 15.11; `channel_swing`, `shuffle` and `shuffle_rec` live 16.11, swing unit not checked in the interface) | live check 13.11.2026, 14.11.2026 |
| Writing mixer, channels, plug-ins (parameter, preset), patterns, step sequencer, transport, tempo, time signature, undo/redo | MIDI | live: 50 of 56 write operations (including `arrangement.add_markers` and `pattern.clone`, only partially verified, and `creative.prepare_piano_roll` only for channels of the displayed group), with session fingerprint, read before and after | live check 13.11.2026, 14.11.2026 (trials 2, 3, 4, correction after review) |
| Solo without losing mutes (`channel.solo_safe`) | MIDI (composite) | live | live check 14.11.2026 (trial 4) |
| Saving a new project version (`fl_save_version`) | MIDI | live; file content compared with `flp verify`, the plug-in state difference not separated | live check 14.11.2026 (trial 2) |
| Opening a saved FLP in a running FL (`fl_open_project`) | file + starting `FL64.exe` | live; `verified` always `null` (FL does not give the project path, there is only a content signature) | live check 14.11.2026 (trial 4 and correction after review) |
| Notes and playlist clips in the open project (`fl_edit_project`) | file + open | live, one full loop: 11 → 12 patterns, write mode off after loading; note content cannot be read from FL, the evidence is the file | live check 15.11.2026 |
| Gopher: `status`, `ask` (question and action), `reply` | Gopher | live | live check 14.11.2026 (trial 4) |
| Gopher: `approve` | Gopher | live (one request "Allow review of project state?"), only with the owner's policy switch | live check 14.11.2026 (supplement) |
| Gopher: `open_panel` (Alt+F1) | Gopher (PostMessage to the FL window) | live, no focus change; level B (SendInput) not needed, not checked | live check 14.11.2026 (night trials) |
| Gopher: `deny`, `new_chat`, `resolve` | Gopher | live (15.11; `new_chat` on an empty chat returns `ok: false`) | live check 15.11.2026 |
| Gopher in action mode: channel with a plug-in, effect in a mixer slot, routing, sequencer | Gopher | live, confirmed by a MIDI read | live check 14.11.2026 (probes 2, 3, 5) |
| Gopher in action mode: notes, playlist clips, automation, markers, preset | Gopher | cannot be done (Gopher refuses and gives manual instructions) | live check 14.11.2026 (probes 4, 6, 7, 8, supplement) |
| Plan, FLP, render, measurement (`music_run`), including donor instruments (MusicPlan 1.3) | render with FL closed | live (native FL render) | live check 14.11.2026 (donor, at night; M1/M2 on 13.11) |
| Offline FLP build (`flp build`), sample swap, offline levels | files | a render confirms levels and the swap; `flp build` additionally: the file from plan m1 is byte for byte equal to the file from the render of 13.11 | live check 13.11.2026 |
| Loopcloud catalogue (`samples_find`), `audio_prepare`, `audio_analyze`, `plan_check`, `kb`, `music_measure`, `music_validate`, `flp` (inspect, verify, build, scan_template, list_donor_channels, save_template), `sound_bank` (list, get, pick, verdict, audition) | files / analysis | on real workspace data (no FL): 31 operations; the first trial on 15.11 found eight bugs, after fixes it was repeated and passed (`bank.verdict` only on a copy of the bank, `bank.audition` one render on a copy of the bank) | live check 15.11.2026 |
| Piano Roll notes, playlist clips, automation clips, markers directly on the live project | MIDI / Gopher | cannot be done (see section c) | section c |

## b) Full operation table (from the registry)

Generated: `python scripts/gen_coverage.py` (`--write` refreshes the block below, `--check` verifies it). The test
`tests/test_coverage_doc.py` makes sure the pasted block is current. "Selectable" means the evidence is higher than
`documented` (the operation is not refused with `EVIDENCE_TOO_LOW`); the conditions of the moment (FL running, bridge) are checked by
`capabilities`.

<!-- COVERAGE-TABLE:BEGIN (generated by scripts/gen_coverage.py, do not edit by hand) -->
| Operation | Tool | Evidence | Proven live on | Selectable | Reason if not |
|---|---|---|---|---|---|
| `music.validate` | `music_validate` | native_test | 2026-11-15 | yes |  |
| `music.run` | `music_run` | native_test | native FL render, see section a | yes |  |
| `music.measure` | `music_measure` | native_test | 2026-11-15 | yes |  |
| `kb.search` | `kb` | native_test | 2026-11-15 | yes |  |
| `kb.read` | `kb` | native_test | 2026-11-15 | yes |  |
| `samples.find` | `samples_find` | native_test | 2026-11-15 | yes |  |
| `samples.similar` | `samples_find` | native_test | 2026-11-15 | yes |  |
| `samples.details` | `samples_find` | native_test | 2026-11-15 | yes |  |
| `samples.tags` | `samples_find` | native_test | 2026-11-15 | yes |  |
| `samples.stats` | `samples_find` | native_test | 2026-11-15 | yes |  |
| `audio.prepare` | `audio_prepare` | native_test | 2026-11-15 | yes |  |
| `audio.slice` | `audio_prepare` | native_test | 2026-11-15 | yes |  |
| `audio.normalize` | `audio_prepare` | native_test | 2026-11-15 | yes |  |
| `audio.ab_pack` | `audio_prepare` | synthetic_test |  | yes |  |
| `connection` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `project` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `history` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `selection` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `mixer` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `mixer_track` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `peaks` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `channels` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `channel` | `fl_state` | synthetic_test |  | yes |  |
| `patterns` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `empty_pattern` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `playlist` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `playlist_track` | `fl_state` | synthetic_test |  | yes |  |
| `sequencer` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `sequencer_step` | `fl_state` | native_test | 2026-12-23 | yes |  |
| `plugin_params` | `fl_state` | native_test | 2026-11-14 | yes |  |
| `plugin_scan` | `fl_state` | native_test | 2026-11-14 | yes |  |
| `preset_count` | `fl_state` | native_test | 2026-11-14 | yes |  |
| `presets` | `fl_state` | native_test | 2026-11-14 | yes |  |
| `current_preset` | `fl_state` | native_test | 2026-11-14 | yes |  |
| `pad_map` | `fl_state` | native_test | 2026-11-14 | yes |  |
| `piano_roll_target` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `shuffle` | `fl_state` | native_test | 2026-11-16 | yes |  |
| `api_candidates` | `fl_state` | native_test | 2026-11-13 | yes |  |
| `api_inventory` | `fl_state` | native_test | 2026-11-15 | yes |  |
| `markers` | `fl_state` | native_test | 2026-11-15 | yes |  |
| `channel_swing` | `fl_state` | native_test | 2026-11-16 | yes |  |
| `shuffle_rec` | `fl_state` | native_test | 2026-11-16 | yes |  |
| `mixer.volume` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.pan` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.mute` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.solo` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.arm` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.color` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.name` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.stereo_separation` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.send` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.send_level` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.volume_db` | `fl_set` | native_test | 2026-11-13 | yes |  |
| `mixer.eq` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `mixer.select_track` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `channel.mix` | `fl_set` | native_test | 2026-11-13 | yes |  |
| `channel.solo` | `fl_set` | documented |  | no | live run 2026-11-14: un-soloing does not restore the previous mute state of other channels (channel 16 differed); not selectable until the side effect is handled |
| `channel.pitch` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `channel.identity` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `channel.select` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `channel.route_to_mixer` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `pattern.select` | `fl_patterns` | native_test | 2026-11-14 | yes |  |
| `pattern.identity` | `fl_patterns` | native_test | 2026-11-14 | yes |  |
| `pattern.length` | `fl_patterns` | native_test | 2026-11-14 | yes |  |
| `playlist.identity` | `fl_patterns` | native_test | 2026-11-14 | yes |  |
| `playlist.state` | `fl_patterns` | native_test | 2026-11-14 | yes |  |
| `sequencer.set` | `fl_patterns` | native_test | 2026-11-14 | yes |  |
| `transport.playing` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `transport.stop` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `transport.song_position` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `transport.loop_mode` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `transport.tempo` | `fl_transport` | native_test | 2026-11-13 | yes |  |
| `transport.recording` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `transport.metronome` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `transport.precount` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `project.time_signature_numerator` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `project.undo` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `project.redo` | `fl_transport` | native_test | 2026-11-14 | yes |  |
| `plugin.param` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `plugin.param_display` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `plugin.param_option` | `fl_set` | native_test | 2026-11-15 | yes |  |
| `plugin.select_preset` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `project.save_new_version` | `fl_save_version` | native_test | 2026-11-14 | yes |  |
| `session.write_mode` | `fl_write_mode` | native_test | 2026-11-13 | yes |  |
| `arrangement.add_markers` | `fl_patterns` | native_test | 2026-11-15 | yes |  |
| `automation.record_value` | `fl_set` | documented |  | no | live run 2026-11-15: the handler refuses unless FL is BOTH playing and in record mode ('automation capture requires active playback', then 'requires FL recording to be enabled'); with record mode on, starting playback through the bridge did not verify as playing (the precount countdown is the likely cause, unconfirmed) and the stack latched. The handler also hard-codes verified=false and the automation point is unobservable. Not proven; not selectable through any MCP tool. Update 2026-11-15: with the order precount off, playing, recording on while playing, the call worked once; only fl_studio.composite (fl_set automation.record) may use it, with the narrow documented allowance, and ignores the hard-coded verified=false only when the proofs in bridge_verified_ignored_when hold |
| `channel.trigger_note` | `fl_set` | native_test | 2026-11-16 | yes |  |
| `channels.rerollLoopStarterLoop` | `fl_set` | documented |  | no | live run 2026-11-20 on a copy of FL's factory template 'Launch Loop Starter.flp': the template holds one plain sampler and FL answers channels.rerollLoopStarterLoop(0, True) with 'Index out of range'; nothing changed. Loop Starter loops come into being only through the Loop Starter panel (no API creates or detects them), so the operation cannot be proven without manual setup in FL; non-selectable |
| `pattern.clone` | `fl_patterns` | native_test | 2026-11-15 | yes |  |
| `pattern.move` | `fl_patterns` | native_test | 2026-11-19 | yes |  |
| `channel.swing` | `fl_set` | native_test | 2026-11-19 | yes |  |
| `general.main_swing` | `fl_set` | native_test | 2026-11-16 | yes |  |
| `project.save` | `fl_save_project` | documented |  | no | permanently non-selectable (decision 2026-11-19 after the second Codex review): the binding records the file the server opened, not the file FL has open; a manual Save as inside the same session changes the target without a trace and FPT_Save would overwrite it; FL exposes no project path. Live runs on scratch copies show the guards working for the cases they cover. Use fl_save_version. |
| `creative.prepare_piano_roll` | `fl_patterns` | native_test | 2026-11-19 | yes |  |
| `mixer.slot_enabled` | `fl_set` | documented |  | no | live trial 2026-12-23 on a scratch copy: on a disabled slot, enabled=true was accepted but the read stayed false (verified false, latched); not selectable. For A/B set the slot mix to 0 and back (mixer.slot_mix) |
| `mixer.slot_mix` | `fl_set` | native_test | 2026-12-23 | yes |  |
| `sequencer.step_set` | `fl_patterns` | native_test | 2026-12-23 | yes |  |
| `transport.marker_jump` | `fl_transport` | documented |  | no | not yet tried on a running FL: whether jumpToMarker moves the playhead and what it selects is unproven |
| `gopher.status` | `gopher_ask` | native_test | 2026-11-14 | yes |  |
| `gopher.ask` | `gopher_ask` | native_test | 2026-11-14 | yes |  |
| `gopher.reply` | `gopher_ask` | native_test | 2026-11-14 | yes |  |
| `gopher.new_chat` | `gopher_ask` | native_test | 2026-11-15 | yes |  |
| `gopher.resolve` | `gopher_ask` | native_test | 2026-11-15 | yes |  |
| `gopher.approve` | `gopher_ask` | native_test | 2026-11-14 | yes |  |
| `gopher.open_panel` | `gopher_ask` | native_test | 2026-11-14 | yes |  |
| `gopher.deny` | `gopher_ask` | native_test | 2026-11-15 | yes |  |
| `audio.bars` | `audio_analyze` | native_test | 2026-11-15 | yes |  |
| `audio.loudness` | `audio_analyze` | native_test | 2026-11-15 | yes |  |
| `audio.compare` | `audio_analyze` | native_test | 2026-11-15 | yes |  |
| `audio.masking` | `audio_analyze` | native_test | 2026-11-15 | yes |  |
| `audio.tempo_key` | `audio_analyze` | native_test | 2026-11-15 | yes |  |
| `flp.inspect` | `flp` | native_test | 2026-11-15 | yes |  |
| `flp.notes` | `flp` | synthetic_test |  | yes |  |
| `flp.verify` | `flp` | native_test | 2026-11-15 | yes |  |
| `flp.build` | `flp` | native_test | 2026-11-15 | yes |  |
| `flp.scan_template` | `flp` | native_test | 2026-11-15 | yes |  |
| `flp.list_donor_channels` | `flp` | native_test | 2026-11-15 | yes |  |
| `flp.save_template` | `flp` | native_test | 2026-11-15 | yes |  |
| `plan.preflight` | `plan_check` | native_test | 2026-11-15 | yes |  |
| `plan.harmony` | `plan_check` | native_test | 2026-11-15 | yes |  |
| `plan.structure` | `plan_check` | native_test | 2026-11-15 | yes |  |
| `project.render` | `project_render` | synthetic_test |  | yes |  |
| `open` | `fl_open_project` | native_test | 2026-11-14 | yes |  |
| `edit_notes` | `fl_edit_project` | native_test | 2026-11-15 | yes |  |
| `apply` | `fl_apply` | synthetic_test |  | yes |  |
| `channel.solo_safe` | `fl_set` | native_test | 2026-11-14 | yes |  |
| `automation.record` | `fl_set` | native_test | 2026-11-15 | yes |  |
| `bank.list` | `sound_bank` | native_test | 2026-11-15 | yes |  |
| `bank.get` | `sound_bank` | native_test | 2026-11-15 | yes |  |
| `bank.audition` | `sound_bank` | native_test | 2026-11-15 | yes |  |
| `bank.verdict` | `sound_bank` | native_test | 2026-11-15 | yes |  |
| `bank.pick` | `sound_bank` | native_test | 2026-11-15 | yes |  |
<!-- COVERAGE-TABLE:END -->

Decision of 15.11 on `channel.trigger_note`: the bridge confirmed sending the note and turning it off (trial 4, 14.11), but
the effect cannot be read, so `verified` would always be `null`. It stays `documented` (not selectable), because it only produces
sound in the open project, which the model will not hear, and admitting it proves nothing. To be changed only
at the owner's explicit request.

## c) What cannot be controlled

| What | Why | Closest workaround |
|---|---|---|
| Piano Roll notes live | they need a desktop keyboard shortcut; the policy (`FL_BRIDGE_ALLOW_DESKTOP_INPUT=0`) disables it; Gopher refuses (probe 4) | `fl_edit_project`: save a new version, edit the file, reopen (proof 15.11), or `music_run` with FL closed |
| Playlist clips live | no bridge command; Gopher refuses (probe 6); `fl_state playlist` reads only the track list | `fl_edit_project` (clips in the file) |
| Automation clips | no proven route for clips (format of events 234 and 227 unknown); automation events 223 and 216 were read from one pair of files saved by FL and are written offline, a render will decide whether FL applies them; Gopher refuses (probe 7) | render of the saved file with MusicPlan 1.5 `automation` |
| `automation.record_value` | the handler refuses until FL is playing AND in record mode; the order precount off, playing, recording on while playing worked on 15.11; `fl_set automation.record` composes it into one operation (live trial 15.11, `native_test`); the bridge hard-codes `verified=false`, so the event is visible only in a saved file | a live trial by the supervisor |
| Marker times (`arrangement.add_markers`) | the write works and is selectable (live trial 15.11: count and names confirmed by reading `fl_state markers`; the undo history grew by 3, not 2, so undo was not tried); marker TIMES cannot be read, `verified_complete` is false | none for times; Gopher also refuses (probe 8) |
| Rendering the open session | FL does not render from the bridge, neither does Gopher; a render needs FL closed | save a new version (`fl_save_version`), then `music_run`/render of the saved file with FL closed |
| Reordering and removing effect slots, removing patterns, removing channels, loading a sample into a channel, playlist clips, marker times | the FL 26.1.7 API inventory (checked live 15.11.2026) has no such functions (see `KNOWN-ISSUES.md`); pattern cloning (`pattern.clone`) was added by script phase 2 and works live (15.11, count and order of existing patterns, copy content not checked); `pattern.move` has worked since 16.11 as one step by one position (trial through the guard on a copy 16.11) | by hand in FL; in a file: build the project again |
| Mixer insert volume above the default, offline | only downward scaling is proven in the file (raw/16000, 12800 = 0 dB); no proof of values above | `audio_prepare normalize` (a louder sample) or a live write of `mixer.volume` |
| Raw `channel.solo` | removing the solo does not restore earlier mutes (channel 16) | `channel.solo_safe` |
| `channels.rerollLoopStarterLoop` | trial 20.11 on a copy of the factory template "Launch Loop Starter": FL answers `Index out of range`; Loop Starter loops are created only in its panel, the API neither creates nor detects them | by hand in FL (the dice button in Loop Starter) |
| `shuffle` in `fl_state` | no `channels.getShuffle` in FL 26.1.7 (F48); the read goes through `channels.getSwing()` (since 16.11) | `shuffle_rec` shows the native value |
| FL Remote | not a separate route: it is the same script MIDI API, and keyboard shortcuts are global desktop input | none |

## d) Costs and limits

- One guarded write takes about 7 s (ping, read before, write, read after; each MIDI call 0.8-2 s).
- One mutation at a time across processes: the system lock `state/mutation.lock`; a busy one gives `BUSY`.
- The MIDI port is shared: released after 15 s idle (`FL_BRIDGE_IDLE_RELEASE_S`) and never during
  a multi-step operation; a busy port is waited for up to 20 s (`FL_BRIDGE_PORT_WAIT_S`), then `PORT_OWNED`.
- Every project load resets the bridge write mode (after `fl_open_project` and `fl_edit_project` `fl_write_mode`
  must be turned on again) and the undo history; plug-in windows are closed.
- `fl_edit_project` leaves two files (the saved version and the edited one) and needs a saved and clean project.
- Replies of `fl_state`, `samples_find`, `flp` and `gopher_ask` larger than `max_chars` (default 20000) come back as
  a view with `truncated=true`; the server's internal checks read the full result (bug of 15.11 fixed, see
  `KNOWN-ISSUES.md`).
- Approving Gopher requests (`approve`) works only with the owner's policy switch on
  (`state/gopher/policy.json`) and only for prompts on the list `fl_studio/data/gopher_prompts.json`.
- FL 2026 does not remember an open Gopher panel between runs; `gopher_ask open_panel` serves that.
- The identity of the open project cannot be proven: `fl_open_project` and `fl_edit_project` return `verified: null`,
  `identity_proof: "none"` and `signature_match` (content signature).
- The content of notes and playlist clips is not readable from a live FL: the evidence is the file and the pattern count.
- After an `unknown` result or `applied` with `verified: false` all writes are blocked until `fl_write_ack`.

## e) What is needed from the owner for the next stage

1. Two or three projects saved by FL (not built offline) with simple, known automation: e.g. a volume clip
   of a mixer insert from 0 to 1 over one bar, the same for another insert, and a clip with three points; state
   exactly what was drawn. Without them automation cannot be written into a file.
2. A listening assessment of the studies (the model measures but does not listen) and the remarks that should go into the feedback loop.
3. A choice of presets and samples from listening for the sound bank, and template projects (including Growler).
