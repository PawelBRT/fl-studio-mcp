# MCP tools of the `fl_studio.server` server

Start: `python -m fl_studio.server` (stdio). Every tool returns a JSON object.
An error is always `{"ok": false, "code": "...", "message": "..."}`; a MIDI bridge error
additionally has `outcome` (`refused`, `failed`, `unknown`) and is never retried.
Evidence: `documented` = documentation or code only (the operation is not selectable by default), `synthetic_test` = tested on fakes, `native_test` = checked live.

| Tool | Scope | Writes |
|---|---|---|
| `capabilities` | overview; `tool` = operations with evidence; `operation` = arguments, guards, evidence | no |
| `fl_state` | read FL state through the MIDI bridge | no |
| `music_validate` | MusicPlan validation | no |
| `music_run` | plan, FLP, render, measurement (FL closed) | `projects/_runs/` |
| `music_measure` | measure a WAV file | no |
| `project_render` | render a saved FLP of the workspace (FL closed) and measure it, optionally against a reference | `projects/_runs/` |
| `kb` | knowledge base | no |
| `samples_find` | Loopcloud catalogue (read-only) | no |
| `audio_prepare` | slicing, preparing and normalizing samples | `projects/_prepared/` |
| `fl_write_mode` | bridge write mode switch (separate, never on by default) | bridge state |
| `fl_set` | live writes to mixer, channels and plug-ins (30 operations, including the composite `channel.solo_safe` and `automation.record`, plus `channel.swing` and `general.main_swing` (main Channel Rack swing), both selectable since 16.11.2026) | open FL project |
| `fl_patterns` | writes to patterns, playlist and step sequencer (7) and, since script phase 2, `pattern.clone`, `pattern.move` (one step, selectable since 16.11.2026) and navigation `creative.prepare_piano_roll` (3; `prepare_piano_roll` only for channels of the displayed group) | open FL project |
| `fl_transport` | transport, tempo, time signature, undo/redo, marker jump (12) | open FL project |
| `fl_apply` | up to 32 writes of `fl_set` / `fl_patterns` / `fl_transport` in one call, stopped at the first doubt | open FL project |
| `fl_save_version` | save a new version of the project | new FLP file |
| `fl_save_project` | ordinary save of the open project: OVERWRITES the project file (`project.save`, `documented`: PERMANENTLY DISABLED, always refused through MCP as `EVIDENCE_TOO_LOW`, owner decision 19.11.2026; to save, use `fl_save_version`, which never overwrites); only at the user's explicit request, never on the owner's project to remove an unexpected state (AGENTS.md rule 1) | project FLP file |
| `fl_open_project` | open a saved FLP in FL by starting `FL64.exe "<file>"` (no desktop input) | open FL project |
| `fl_edit_project` | notes and playlist clips in the open project: save a version, edit the file, reopen (`docs/EDIT-LOOP.md`) | two new FLP files, open FL project |
| `fl_write_ack` | release the write block (latch) after a doubtful result | `state/` |
| `gopher_ask` | Gopher panel through the accessibility tree (status, question/action, reply, new chat, closing, opening the panel) | Gopher chat; in action mode the FL project |
| `flp` | inspect / notes / verify / build / scan_template / list_donor_channels / save_template of FLP files inside the workspace | new FLP file only on `build` with `dry_run: false`; `save_template` writes a new descriptor in `templates/` |
| `plan_check` | resource preflight, harmony review, bar structure | no |
| `audio_analyze` | WAV measurements: bars, loudness, comparison, masking, tempo and key | no |
| `sound_bank` | sound bank: list, read, audition (FL closed), owner verdicts, choice for a role (`docs/SOUND-BANK.md`) | `sounds/bank.json`, `projects/_bank/` |

## capabilities

Three levels, each fitting within the client's tool result limit (tests enforce the size on the real
registry: overview < 12 000 characters, one tool < 15 000):

1. `{}`: overview. For every MCP tool: `operations` (short names), `usable_now`, `blocked`
   (`operation`, `unmet`); plus `predicates` (live values of the conditions), `write_latch.present`, `legend`, `how_to`.
2. `{"tool": "fl_set"}`: one row per operation: `name`, `command`, `evidence`, `available`, `guards` (names),
   `args.required` / `args.optional` (names without ranges), `unmet`, `evidence_reason`.
3. `{"operation": "mixer.volume_db"}` (short or full name, e.g. `fl.write.mixer.volume_db`): full description of one
   operation: `args` with ranges and enumerations, `guards`, `before_checks`, `verify`, `proof`, routes with `unmet`,
   `evidence` (level, source and date of the live proof).

`detail: true` without `tool` and `operation` gives `DETAIL_NEEDS_FILTER` (the full dump is not returned). An unknown
tool or operation: `UNKNOWN_TOOL` / `UNKNOWN_OPERATION` with a list of valid names.

```json
{"tool": "fl_set"}
```

## Response size limits

`fl_state` (`max_chars`, default 20000, 1000..200000), `samples_find`, `flp` and `gopher_ask` (`max_chars` as a
request field) return an oversized result as a view: `truncated: true`, `total_chars`, list lengths
(`length`, `first`, `omitted`), truncated texts marked `[+N chars]` and a `hint` (how to narrow: range arguments
from the registry or a higher `max_chars`). Nothing is cut silently. `kb` `read` is paged: `offset`,
`limit` (default 20000 characters), the result gives `next_offset`.

## Sharing the MIDI port between clients

Every MCP client (Claude Desktop, Codex) starts its own server process, and only one process at a time can hold the
MIDI port (and the ownership lock). So the bridge releases the port after `FL_BRIDGE_IDLE_RELEASE_S` seconds without a
call (default 15, `0` = never) and never between the steps of an operation holding the mutation lock (read before, write,
read after, `fl_open_project`, `fl_edit_project`, `channel.solo_safe`). The next call connects again and does a `ping`
(the FL session is recognized the same way as before: reads report the new session, writes compare the fingerprint with
the caller's). When another process holds the port and nothing has been sent, a read or the first step of a write waits
and retries every `FL_BRIDGE_PORT_POLL_S` (1 s) up to `FL_BRIDGE_PORT_WAIT_S` (20 s), then returns `PORT_OWNED` with the
waiting time. After a write has been sent there are no retries. Two operations do not run at once: the later one waits.

## fl_state

`scope` (required) and `args` (depend on the scope, unknown keys are rejected).
Scopes: connection, project, history, selection, mixer, mixer_track, peaks, channels,
patterns, empty_pattern, playlist, playlist_track, sequencer, plugin_params, plugin_scan, preset_count,
presets, current_preset, pad_map, piano_roll_target, shuffle, api_candidates, api_inventory, markers, shuffle_rec.
Requires a running FL with the Universal Bridge script. The last three scopes require the new script (fork, `docs/BRIDGE-INSTALL.md`);
with an old copy they return `BRIDGE_SCRIPT_OUTDATED`. Details: `docs/FL-STATE.md`.

```json
{"scope": "mixer_track", "args": {"track": 3}}
```

## music_validate

`plan` (required): MusicPlan, see `docs/MUSIC-PLAN-1.0.md`. Returns `ok`, `errors`, `warnings`.

```json
{"plan": {"template": "techno-basic", "title": "Demo", "bpm": 130}}
```

## music_run

`plan` (required), `stems` (bool, default false). Requires FL closed and a working CLI
renderer. Creates `projects/_runs/<title>-<UTC>/` with `plan.json`, `run.json` and the results.

```json
{"plan": {"template": "techno-basic", "title": "Demo", "bpm": 130}, "stems": false}
```

## project_render

`path` (`.flp` inside the workspace), optional `bpm` (default: the project's tempo), `bars` (default: up to the end of
the last playlist clip, else the whole bars of the rendered audio; `bars_from` says which), `reference` (WAV inside the
workspace), `max_chars`. Requires FL closed (`FL_RUNNING` or `NO_ROUTE` otherwise). One render attempt, never retried;
the source is not changed; a new `projects/_runs/<name>-<UTC>/` holds `run.json` and the WAV.

`record.measurements.mix` is the `music_measure` measurement plus `analysis` (LUFS, true peak, range) when the backend is
available; `record.comparison` is the `audio_analyze` `compare` result (`comparison_error` if it fails). Statuses: `ok`,
`needs_attention` (silent, clipped, measurement or comparison failed), `render_failed`, `render_unknown` (check by hand).
No stems: FL's command-line export writes one mix. The measurement assumes a constant tempo.

```json
{"path": "projects/demo/song.flp", "reference": "projects/demo/reference.wav"}
```

## music_measure

`path` (WAV inside the workspace), `bpm` (>0), `bars` (>=1). Measures RMS, peaks, bands
and clipping per bar. This is not listening.

`peak_db` (overall and in every bar) is the true sample peak across ALL channels; `mono_peak_db` is the peak of the
mono mix (channel average), which can be lower. `rms_db` and the bands come from the mono mix. `clipped_samples` counts
samples >= 0,999 in all channels. `bars` does not limit the list of bars (the rows cover the whole file); `tail`
(`seconds`, `rms_db`, `silent`) describes the material AFTER the declared bars, so a quiet tail is visible
(`silent_bars` covers only bars up to `bars`).

```json
{"path": "projects/_runs/demo-20261113T080509/mix.wav", "bpm": 130, "bars": 16}
```

## kb

`action`: `search` (a query) or `read` (a chapter path), `query_or_id`. `search` ignores letter case
and diacritics (in both query and text; `aranzacja` finds "aranżacja"); `limit` = number of hits returned (default 8,
max 50), the result gives `total_matches` and `returned`. `read` is paged (`offset`, `limit` in characters). An unknown
chapter (no such file, not `.md`, outside `knowledge/`) gives `KB_ERROR` with a separate message and a `chapters` list
(identifiers that can be read).

```json
{"action": "read", "query_or_id": "11-decyzje-produkcyjne.md"}
```

## samples_find

Loopcloud catalogue, read-only; this is Loopcloud metadata and analysis, not listening and not
Jamahook. One argument, `query`, with an `action` field. Field names: find, similar, details, tags, stats (see `capabilities`); unknown keys and wrong types give `INVALID_ARGUMENT`.
Requires the catalogue (`loopcloud_catalogue_present`), otherwise `NO_ROUTE`.

| `action` | Fields |
|---|---|
| `find` | query, genre, instrument, content_type, key, compatible_keys, allow_half_double, min_duration_s, max_duration_s, tags (list), bpm (20-400), bpm_tolerance (0-50), local_only, sort_by, limit (1-50) |
| `similar` | id (required), same_instrument, match_bpm, bpm_tolerance, allow_half_double, local_only, limit |
| `details` | id (required) |
| `tags` | category (optional) |
| `stats` | none |

```json
{"query": {"action": "find", "instrument": "Kick", "key": "F minor", "bpm": 130, "limit": 5}}
```

Result: `{"ok": true, "action": "find", "result": {...}, "route": {...}}`. `find` always gives `filters_applied`
(including the defaults: `local_only` = true, `sort_by`, `limit`), `catalogue_matches` (in the catalogue), `matched_total`
(after `local_only`), `returned` and, when fewer than `limit` were returned, `not_returned_reason` (e.g. only some hits
have a file on disk: `local_only=false` shows the rest). A tag search expands the tag hierarchy (`Techno` also catches
`Hard Techno`), while `tags` counts only items with exactly that tag, so the numbers differ; `count_basis` in both
results says so. `tags` returns `[name, count]` pairs.

## audio_prepare

Writes only NEW files: by default in a new folder
`projects/_prepared/<source>-<UTC>/`, or in `output_dir` (must point inside the
workspace, otherwise `PATH_OUTSIDE_WORKSPACE`). Never overwrites (`OUTPUT_EXISTS`),
the source is read-only and may lie outside the workspace.

`action: "prepare"`: `source`, `source_bpm`, `target_bpm` (20-300), `start_s`, `end_s`
(a fragment up to 120 s), `fade_in_ms`, `fade_out_ms` (0-1000), `output_dir`. Tempo change without
pitch change (FFmpeg, 24-bit WAV `prepared.wav`).

```json
{"request": {"action": "prepare", "source": "D:/samples/loop.wav", "source_bpm": 120,
             "target_bpm": 130, "start_s": 0, "end_s": 8}}
```

`action: "slice"`: `source` (WAV), `regions` (1-128 objects `{start_s, end_s}`),
`fade_in_ms`, `fade_out_ms`, `output_dir`. Files `slices/slice_001.wav`, ...; no transient
detection.

```json
{"request": {"action": "slice", "source": "D:/samples/loop.wav",
             "regions": [{"start_s": 0, "end_s": 1}, {"start_s": 2, "end_s": 3}], "fade_out_ms": 10}}
```

`action: "normalize"`: `source` (WAV up to 120 s; also in the form `%FLStudioFactoryData%\Data\...`, only under
the FL directory), `peak_dbfs` (-60..0, default -1), `output_dir`. A copy `normalized.wav` with constant gain
to the given peak (no limiter or filters; 8/16-bit saved as 24-bit; silence is rejected). The result gives
`peak_before_dbfs`, `peak_after_dbfs`, `gain_db`, sha256 of the source and the copy. Use: the `sample` of a percussion role
in MusicPlan 1.1+ (`docs/MUSIC-PLAN-1.0.md`).

```json
{"request": {"action": "normalize", "peak_dbfs": -1.0, "output_dir": "projects/_prepared/hat-808-norm",
             "source": "%FLStudioFactoryData%\\Data\\Patches\\Packs\\Legacy\\Drums\\Dance\\Basic 808 HiHat.wav"}}
```

Rejections: `AUDIO_PREPARE_REJECTED` (bad content, e.g. a region outside the file), `FILE_NOT_FOUND`,
`AUDIO_PREPARE_FAILED` (e.g. an FFmpeg error).

`action: "ab_pack"`: `sources` (2..8 WAV files, mono or stereo, up to 120 s), `output_dir`. Creates `A.wav`, `B.wav`, …
in random order, each with constant gain to a common integrated loudness (that of the quietest file, and lower still for
float files above full scale; no limiter), plus `key.json` saying which letter is which
file. The result folder must not exist: it is created whole or not at all. The call result does not say this: do not read the key before choosing.

```json
{"request": {"action": "ab_pack", "sources": ["projects/a.wav", "projects/b.wav"]}}
```

## sound_bank

`request` (required), `request.action`: `list` (`role`, `kind`, `status`, `limit`: compact rows), `get` (`id`:
the whole entry with auditions), `pick` (`role`, `include_untested`, `limit`: `keep` first, then `maybe`, `reject` never),
`audition` (`ids`, 1-40: render the test phrase of each sound with FL CLOSED, RMS-matched previews, a listening
list and group files in `projects/_bank/`; also records the auditions in `sounds/bank.json`), `verdict` (`id`,
`status` keep/reject/maybe, `decided_by` = `"owner"`, `roles`, `note`, `quote`). The model records a verdict only as
what the owner said after listening; without `decided_by: "owner"` and their words (`quote` or `note`) it is rejected.
The measurements in an audition describe the recording and judge nothing. Result: `{"ok", "action", "result", "route"}`; a large list
is visibly truncated (`truncated`, `max_chars` as in `samples_find`). Codes: `UNKNOWN_SOUND`, `FL_RUNNING`,
`VERDICT_NEEDS_OWNER`, `VERDICT_NEEDS_QUOTE`, `NO_ROUTE` (audition without FL closed or without the renderer).

```json
{"request": {"action": "verdict", "id": "bass-bas-hugando-v10-premix-974517", "status": "keep",
             "decided_by": "owner", "roles": ["bass"], "quote": "ten bas zostaje"}}
```

Blind comparison: after `audition` of several sounds of the same role (same test phrase), give their preview WAVs to
`audio_prepare` `ab_pack`. The owner listens to `A.wav`, `B.wav`, …; `key.json` is opened only after the choice, and the verdict
is recorded by `sound_bank` `verdict`.

## Live writes (fl_set, fl_patterns, fl_transport, fl_save_version, fl_write_mode, fl_write_ack)

Design: `docs/WRITE-STACK.md`. The list of operations, required guards, independent read-back
rules and evidence: `docs/WRITE-OPERATIONS.md` (generated; `python -m fl_studio.write_rules --write`).
`capabilities(tool="fl_set")` shows a tool's operations, `capabilities(operation="mixer.volume_db")` the full `args` and `guards`. Requires FL with the
Universal Bridge script, write mode (`fl_write_mode`) and a bridge with a source hash from the contract
catalogue (`BRIDGE_SOURCE_MISMATCH` otherwise; nothing is sent).

Shape of a `fl_set` / `fl_patterns` / `fl_transport` call:
`operation` (short name, e.g. `mixer.volume_db`, `channel.mix`, `pattern.select`, `transport.tempo`),
`args` (the operation's arguments, unknown keys rejected), `session_fingerprint` (ALWAYS, the one you
observed in `fl_state connection`), `expected_before` (an object with the observed state; required
where the operation accepts it, with the identity keys from `guards`, e.g. `mixer_target`
`{track_index, name, color_rgba}`, `channel_fingerprint`, `target_fingerprint` + `parameter_name`).
An operation of another tool: `WRONG_TOOL`.

```json
{"operation": "mixer.volume", "args": {"track": 3, "value": 0.5},
 "session_fingerprint": "<32 hex>",
 "expected_before": {"value": 0.8, "mixer_target": {"track_index": 3, "name": "Kick", "color_rgba": 255}}}
```

Receipt: one write per call, no retries. The response is a receipt (one line also goes to
`state/write-log.jsonl`): `outcome` `refused` (nothing changed; local codes: `GUARD_MISSING`,
`GUARD_INVALID`, `GUARD_FORBIDDEN`, `INVALID_ARGUMENT`, `EVIDENCE_TOO_LOW`, `NO_ROUTE`,
`SESSION_CHANGED`, `WRITE_MODE_OFF`, `BRIDGE_SOURCE_MISMATCH`, `WRITES_LATCHED`, `WRONG_TOOL`,
`UNKNOWN_OPERATION`, `LOG_UNWRITABLE`, `PREREAD_FAILED`, `STALE_EXPECTATION` (the expected `expected_before` differs from
a fresh read before sending; `before_check` shows expected and current, no latch), `BUSY` (the shared mutation
lock is taken); or a bridge rejection with TYPED evidence in `proof`: the handler's error text is not evidence),
`applied` or `unknown`; `verified` `true` / `false` / `null` (`null` = no independent read,
reason in `postread.note`; `verified_complete: false` = only part of the arguments was checked, the rest is in
`postread.not_independently_checked`, and `summary` says "partially verified"). `ok` is true only for `applied`
with `verified != false`. For operations with a `proof` section, a bridge response without execution proof (guard version, target at
start, plug-in fingerprint and parameter name) or with proof for a different target is `unknown` (`PROOF_MISSING` /
`PROOF_MISMATCH`) with a latch; the receipt carries `execution_proof`.
`unknown` or `applied` with `verified: false` sets `state/write-latch.json`: all writes
give `WRITES_LATCHED`, reads work. Only `fl_write_ack` with the `latch_id` from the receipt removes it
(without `latch_id` it shows the latch and changes nothing). Operations with `documented` evidence
(`automation.record_value`, `channels.rerollLoopStarterLoop`, raw `channel.solo` and `project.save`) are refused (`EVIDENCE_TOO_LOW`);
the reason for each is in `evidence_reason` (`capabilities`) and in `docs/COVERAGE.md`. Piano roll notes are not a
live write: `music_run`.

`fl_set plugin.param_option` (selects an option of a plug-in parameter by scanning `steps` points, default 64):
`param` only as an index (number), `option` (text), `steps` (2-256), plug-in target as for `plugin.param`;
`expected_before` requires `target_fingerprint`, `parameter_name` and `display_text` (current text, checked before
sending with a `plugin.params` read). `verified` = an independent `plugin.params` read shows text equal to the option
(case-insensitive); execution proof as for `plugin.param`. `native_test` evidence from one two-state
parameter (FLEX, 15.11); an earlier unexplained connection drop (about 2,5 min) did not recur.
The bridge client waits 30 s of idle time by default (hard limit 5x, at most 180 s); for this operation
`FL_BRIDGE_TIMEOUT` >= 120 is recommended. An `unknown` result sets the latch, without retries.

Phase 2 operations of the bridge script (15.11.2026, extended 16.11.2026; `pattern.clone`, `pattern.move`, `channel.swing` and `general.main_swing` passed the trial (selectable), `project.save` stays `documented` and is PERMANENTLY not selectable through MCP (decision 19.11.2026, see `fl_save_project` below)):
- `fl_patterns pattern.clone` `{pattern}` + `expected_before {pattern_count, name of the source}` (both required): one native call
  `patterns.clonePattern(source)` with an explicit index (live trial 15.11.2026: the clone is inserted right after the source, default names "Pattern N" depend on position and shift, FL may move the selection to the clone; the receipt gives `selection_changed`); `verified` = an independent `patterns.list`
  shows one more pattern, but does not prove it is a copy: the receipt has `verified_complete: false` and
  `not_independently_checked: ["clone content"]`. An exception after entering the native API is `unknown` with a latch.
- `fl_patterns pattern.move` `{pattern, direction}` + `expected_before {pattern_count, name of the source}` (both required): since 16.11.2026
  the script moves ONE pattern by one position (`direction` 1 = next number, -1 = previous; proven live on a copy).
  It first sets the selection in the Picker to exactly this pattern (`deselectAll`, `selectPattern`, one idle tick, an undo point), then
  calls `patterns.movePattern(direction)` once. Since 19.11.2026 (fix after a Codex review) it requires the "All patterns" group to be active in the Picker
  (pattern numbers and `movePattern` follow the active group); otherwise it refuses before any change. The last check and `movePattern` run in ONE call, without
  yielding control: it reads the selection again across the WHOLE domain 1..`patternMax` (not only 1..pattern count), the group must still be "All patterns" and the pattern count
  the same; otherwise the result is unknown with a message that `movePattern` was NOT called. It does not move when the selection cannot be established; a target outside 1..pattern count is rejected before any change. SIDE EFFECT, NOT RESTORED: the Picker selection and the current pattern
  follow the moved pattern (receipt: `previous_selection`, `previous_current_pattern`). The old `destination` argument no longer
  exists. `verified` = an independent `patterns.list` shows two adjacent rows swapped (name, colour, length); when those two
  rows look the same, the order cannot show the move and the result is `null`, never `true`.
- `fl_set channel.swing` `{channel, index_scope: "global", swing}` + optional `expected_before {swing_raw}` and the read
  `fl_state channel_swing`: since 16.11.2026 the swing of one channel through a REC event (`REC_Chan_SwingMix`), native FL unit 0..128
  (`swing` 0..1 is raw / 128, `raw = round(swing * 128)`). The read returns `raw_value`. Since 19.11.2026 read and write share one way of determining the event: `REC_Chan_SwingMix` must be 12,
  `REC_InvalidID` must exist, and `channels.getRecEventId(channel, True)` (explicit global index; without `True` FL counts within the displayed channel group and gives "Index out of range") must return a valid base.
  Before writing the script reads the swing of every channel; a channel without a read is allowed only for audio clips and automation clips (types 4 and 5; the result has `channels_without_swing`), for any other the write is refused with no changes. The script refuses without a call when the constants
  `REC_GetValue`, `REC_UpdateValue`, `REC_UpdateControl` do not have the proven values (2, 1, 16). `verified` = a repeated
  `channel_swing` read gives `raw_value == round(swing * 128)` and the bridge reports `other_channels_unchanged` (the swing of the other channels
  did not move; a channel that changed between readable and unreadable after the write also gives `false`); the event and the target value are determined once more in the same call as the write;
  the meaning of the unit relative to the UI is not checked.
- `fl_set general.main_swing` `{swing}` + optional `expected_before {swing_raw}` (bridge command `general.main_shuffle_set`): main
  Channel Rack swing through `REC_MainShuffle`, same unit. `verified` = `fl_state shuffle_rec` gives `raw_value == round(swing * 128)`
  (the bridge additionally compares `channels.getSwing()`: `getter_agrees`).
- Swing reads (since 16.11.2026): `fl_state shuffle` reads `channels.getShuffle()`, and when it is absent (FL 26.1.7), `channels.getSwing()`
  (`observation_basis`); `shuffle_rec` (schema 1.1) returns `raw_value`, `shuffle_normalized` = raw / 128 (`native_max_assumed`: 128,
  not proven as a limit) and `get_swing` from `channels.getSwing()` as a second observation.
- Evidence state of these four writes (`pattern.move`, `channel.swing`, `general.main_swing`, `channel.trigger_note`): the acceptance trial
  by the write guard on 16.11.2026 on a working copy passed, so they are proven and selectable (`native_test`). `pattern.move`: 7->8 and back `verified` true
  (`verified_complete` false), 2->3 and back `null` (rows indistinguishable), an out-of-range target rejected by the bridge, which the host reports
  as an unknown result with a latch. The `pattern_moved` check compares rows ignoring FL's positional default names
  ("Pattern N" at position N). The reads `shuffle`, `shuffle_rec`, `channel_swing` are also `native_test`.
  Fixes after the Codex review (19.11.2026, working copies) were checked live: opening through `fl_open_project` with the binding recorded, `channel.swing`,
  `pattern.move` both ways, save refused for a copy with the same name in another folder, save of the bound file verified. Two earlier attempts revealed
  channels without a swing read; a swing survey without `True` gave "Index out of range" for channels 9..19, with `True` all 20 were readable;
  a swing write on channel 15, outside the displayed group, changed only channel 15. The new script safeguards have synthetic tests (evidence level unchanged).
- `channel.trigger_note` has an activity trace in the bridge result (`activity_before`, `activity_peak`, `activity_rose` from
  `channels.getActivityLevel`, observed inside the handler; live 0.0 -> 0.5). This is not an independent host read: `verified`
  stays `null`.
- `fl_patterns creative.prepare_piano_roll` `{channel, index_scope, pattern, target_fingerprint?}` (no `expected_before`):
  opens the Piano Roll for a channel and pattern (navigation: moves the pattern and channel selection); write mode must be on (stricter than
  the bridge gate); `verified` = `piano_roll_target` shows `channel_indices == [channel]`, `pattern_number` and a visible window.
  Limitation (live proof 15.11.2026): works only for channels of the channel group displayed in the Channel Rack; a channel outside it
  is rejected by the handler before any change (`CHANNEL_NOT_IN_DISPLAYED_GROUP`, the host reports an unknown result with a latch); the same applies to
  `channel.select`. Since 19.11.2026 the Piano Roll event goes through `channels.getRecEventId(channel, True)` (explicit global index); re-proven live 19.11.2026 (channel 4). Show the "All" group in FL (the FL API has no function to change the group).
- `arrangement.add_markers` (still `documented`) has had an independent read after the write since phase 2 (`fl_state markers`): the number of names
  grew by the number added, names after the write = names before + added (as a multiset: FL may sort markers by time);
  times stay unchecked (`verified_complete: false`, `not_independently_checked: ["time_ticks"]`); the bridge's hard-coded
  `verified=false` is set aside by the rule `bridge_verified_ignored_when` (proof `names_verified`).
- `fl_save_project` `{session_fingerprint, project_flp, confirm_overwrite: true}` (operation `project.save`): REMOVED FROM THE PROJECT (permanently, decision 19.11.2026): always refused through MCP; save with `fl_save_version`.
  Reason (owner decision 19.11.2026 after the second Codex review): the binding records which file the server OPENED, not which file FL has open now. The server opens `A\Mix.flp`, the user manually does "Save as" to `B\Mix.flp` (same session fingerprint, same name, same content, same window title); a save for A passes all checks, and `FPT_Save` overwrites B. FL exposes neither the path nor a path-change event, and a new epoch with a matching content signature is not causal proof that FL opened exactly this file. The code and its safeguards remain only for in-process use (trials on working copies); the description below concerns those safeguards, which are necessary conditions, NOT proof. OVERWRITES the project
  file. Requires: `confirm_overwrite` exactly `true`, write mode, `.flp` files in the workspace matching the live project
  (content signature as in `fl_edit_project`; FL gives no path, and the script cannot tell an unnamed project, which would open
  the "Save as" dialog), unsaved changes and an idle transport. Binding to the session (16.11.2026, `fl_studio/fl_window.py`, only
  reading processes and window titles) and, since 19.11.2026 after the Codex review, the full file path from a controlled open: after a successful load (matching content signature) `fl_open_project` records
  the pair (new session fingerprint, full resolved path) in the file `session-binding.json` in the private state directory (`fl_studio/session_binding.py`; open receipt: `session_binding_recorded`),
  and the save is refused with `SESSION_NOT_BOUND` if `project_flp` is not exactly that path for the session fingerprint you call it with (a manually started session is never bound; a copy with the same name in another folder is not either).
  Then as before: exactly one `FL64.exe` runs before sending, and its window title starts with the file name with `.flp` and
  ` - FL Studio` (an unnamed project shows no file; otherwise `SESSION_NOT_BOUND`, nothing sent). After sending, the proof must hold for the
  same process, the file content must change (size or sha256; a new modification date alone means nothing), and the SAVED file must match the live project by content signature; otherwise the result is unknown
  (`SESSION_NOT_BOUND`, `FILE_CONTENT_MISMATCH`, `POSTREAD_FAILED`, `FILE_CHECK_FAILED`) with a latch. The receipt adds `file_before`, `file_after`,
  `file_changed`, `binding_before_save`, `binding_after_save`, `signature_after_save` (without window titles). The binding was proven live on 16.11.2026 and, after the fix, on 19.11.2026 (a copy with the same name in another folder refused with `SESSION_NOT_BOUND`; the bound file saved and verified); the safeguards work for the cases they cover, but the operation stays `documented` permanently.
  What cannot be seen: "Save as" under the same name in another folder during the session (see above; the `KNOWN_HOLE` test in `tests/test_write_phase2.py` documents it). The binding record is cleared (`session_binding.clear`) before sending `fl_save_version` (also when the save is later rejected) and on every unknown result of `project.save`; a failed clear never changes the result.
  A completed save with an unchanged file is an unknown result and a latch. Only at the user's explicit request.

`fl_write_mode`: `enabled` (bool), `session_fingerprint`. The result is confirmed by a second `ping`
(`verified`), not an echo of the command. Enabling with an active latch is refused, disabling always works.

`fl_save_version`: `session_fingerprint`, optionally `reference_flp` and `saved_flp` (absolute
paths). The bridge does not give the path of the saved file, so without both files
`content_verified` is `null` with a reason; with both, `flp.verify` compares semantics (a difference sets the latch).

### `channel.solo_safe` (fl_set)

Composite operation `fl_set("channel.solo_safe", {"channel": n, "soloed": true|false}, session_fingerprint)`
(no `expected_before`; it reads its guards itself). Raw `channel.solo`, when turned off, leaves muted
channels unmuted (live observation 14.11), so it has `documented` evidence and is unavailable
through `fl_set`. Composition: with `soloed=true` it reads mute/solo of all channels, stores them in
`state/solo-memory.json` (key: session fingerprint), then does the raw solo; with `soloed=false` it does
the raw un-solo, restores differing mutes through `channel.mix` (guard from a fresh read),
checks that the final state equals the stored one, and deletes the entry. No memory for the session:
`NO_SOLO_MEMORY` (nothing sent). A second solo while one is active: `SOLO_ALREADY_ACTIVE`. An error after FL
changed (`RESTORE_FAILED`, `SOLO_STATE_MISMATCH`, `RESTORE_READ_FAILED`) sets the write latch, the memory entry
stays. Result: `ok`, `outcome`, `verified`, `steps` (receipts of the raw writes), `restored_channels`.
Only the module `fl_studio/composite.py` has the lowered evidence threshold (`allow_documented_for`), and only for
`channel.set_solo`; no MCP tool accepts it.

### `automation.record` (fl_set)

Composite automation recording operation, order proven live on 15.11:
`fl_set("automation.record", {"target_kind": "mixer", "target_index": n, "property": "volume"|"pan"|"stereo_separation",
"values": [{"value_normalized": 0..1, "wait_s": 0..10}], "restore_initial": true}, session_fingerprint,
{"value": <current control value, 0..1>})`. FL must be stopped (not playing, not recording, `safe_to_edit`); 1-16 values,
total pauses up to 60 s. All of it under the mutation lock: precount off (if it was on), play, record while
playing, for each value a `wait_s` pause, a check that it is playing and recording (otherwise `PLAYBACK_ENDED` /
`RECORDING_OFF`, nothing sent), raw `automation.record_value`, then recording off, stop (guard only
`playing`), precount restored. Cleanup runs after every error and reports each step separately (`cleanup`).
The raw command has `documented` evidence; only this module lowers the threshold (`allow_documented_for`, only for this command).
The bridge always reports `verified: false`; the stack sets that aside only when its own proofs hold
(`control_value_verified`, `capture_conditions_held`, `after_normalized` close to the requested value; rule
`bridge_verified_ignored_when` in `write_rules.json`), and an independent `mixer.track` read confirms the value.
Otherwise the ordinary latch (the latch then also blocks cleanup: steps `pending_latch`, see `cleanup_note`).
Result: `steps`, `recorded` (value, song positions from the bridge, independent read), `control` (initial and final),
`undo_history_count`, `control_verified`, `automation_event_verified: null` (the event is visible only in a saved file,
events 223 and 216), `project_now_contains`, `restore` (the value is NOT
restored: a write outside recording changes the live value, not the saved events). Evidence: `synthetic_test`
until the supervisor's live trial.

## fl_apply

`steps` (1-32 items `{operation, args, expected_before?}`), `session_fingerprint`, `allow_unverifiable` (default false).
Operations are the short names of `fl_set`, `fl_patterns` and `fl_transport`, with the same arguments and guards.
Composites (`channel.solo_safe`, `automation.record`), write mode and project open / edit / save cannot be batched.

The whole list is checked first (names, selectable, argument and guard shapes); one bad step refuses the batch
(`{ok: false, code, step}`, nothing sent). Then each step is one ordinary guarded write (own line in the write log,
same latch), sent once, while the mutation lock is held for the whole list. It stops at the first step that is not
`applied` with `verified: true`; `allow_unverifiable: true` also passes applied steps with `verified: null` or partially
verified ones (`not_checked`). Nothing is filled in: a later step that touches the same value needs an
`expected_before` describing the state after the earlier steps. Not atomic: applied steps stay applied.

Result: `ok` (every step accepted), `total`, `applied`, `stopped` (`{index, reason}` or null; reason `refused`,
`unknown`, `verified_false`, `unverifiable`, `log_error`), `steps` (`index`, `operation`, `outcome`, `verified`, and when
present `code`, `message`, `latch_id`, `not_checked`), `not_sent` (steps never attempted). A step with outcome
`refused` changed nothing.

```json
{"session_fingerprint": "<32 hex>", "steps": [
  {"operation": "mixer.volume", "args": {"track": 3, "value": 0.5},
   "expected_before": {"value": 0.8, "mixer_target": {"track_index": 3, "name": "Kick", "color_rgba": 255}}}]}
```

## fl_open_project

`path` (required, `.flp` with a `FLhd` header inside the workspace), `session_fingerprint`
(required when FL is running), `allow_start` (bool, default false). Starts `FL64.exe "<file>"`
(argv list, no shell, detached, without waiting). Checked live (14.11.2026): a running FL
takes over the file. When FL is running, the tool refuses until the live project is clean:
`PROJECT_DIRTY` (`unsaved_changes != 0`; FL would show a save dialog), `TRANSPORT_BUSY` (playing or
recording), `SESSION_CHANGED`, `GUARD_MISSING`, `WRITES_LATCHED`, `PROJECT_STATE_UNKNOWN`. FL closed:
`FL_NOT_RUNNING`, unless `allow_start=true`. Other refusals: `FL_EXECUTABLE_NOT_FOUND`, `FLP_INVALID`,
`PATH_OUTSIDE_WORKSPACE`, `FILE_NOT_FOUND`, `LAUNCH_FAILED`, `NO_ROUTE`, `BUSY` (the shared mutation lock is taken:
a write, another open, ack or solo is in progress; nothing started). Before starting (inside the lock) it reads `project` twice,
each read bound to the session from the call, and requires `unsaved_changes == 0`, no playing or recording and
`safe_to_edit == true` (`NOT_SAFE_TO_EDIT`, `PROJECT_STATE_UNKNOWN`); a race with a manual change in FL is still possible. After
starting it polls `fl_state connection` every 2 s up to 180 s until the session fingerprint changes; then it reads `project`,
`channels` (and `playlist` when the file names tracks) and a closing `connection`, all from the same fingerprint
(otherwise it keeps waiting, `SESSION_INCONSISTENT`). FL offers no way to read the path of the loaded project
(`project.info` gives only title, tempo, ppq and counters), so the result is NEVER `verified: true`:
`verified: null`, `identity_proof: "none"`, `signature_match: true|false` (signature: tempo, ppq, channel count, channel
names in order, channel type layer/automation, names of renamed playlist tracks; pattern count and title
only informational) and `identity_note`: a copy of the file with the same content is indistinguishable. A mismatched signature:
`verified: false`, `LOADED_PROJECT_DIFFERS` and a latch. No change of the fingerprint or no consistent read:
`outcome: unknown`, `LOAD_NOT_OBSERVED` and a write latch (a dialog may be open); any error or exception
after starting (read, comparison): `unknown`, `POST_LAUNCH_ERROR`, latch. Every attempt is one line
in `state/write-log.jsonl` (`kind: project_open`). Loading a project resets the bridge write mode
(`fl_write_mode` again), the result gives `new_session_fingerprint`.

## fl_edit_project

Notes and playlist clips in the OPEN project without the Piano Roll shortcut: `fl_edit_project(request, session_fingerprint)`.
Design and rules: `docs/EDIT-LOOP.md`. Registry `fl.project.edit_notes`, route `midi+files+process` /
`native_test` (requires `fl_running`, `bridge_importable`, `fl_executable_found`). One full live loop on 15.11.2026.

`request`: `project_flp` (workspace path of the file currently open in FL), `patterns`
`[{id, channel_name (exact channel name from FL), notes [{start_beats, length_beats, key, velocity?}],
replace_pattern? (existing number), name? (report label only, not saved)}]`, `clips`
`[{pattern (id from the list or an existing number), track, bar_start, bars}]` (at least one), `replace_playlist`
(default false: existing clips stay), `dry_run` (default TRUE). Notes and clips are validated by the builder
(`flp.build`, schema 1.3; whole ticks). An unknown channel name: `CHANNEL_NOT_FOUND` with the list of names.

Further changes (all optional; with any of them `patterns` and `clips` may be left out):

| Field | Entries |
|---|---|
| `channel_levels` | `{channel_name, level}`: generator channel, `level` 0.1-4.0 multiplies the current volume |
| `mixer_levels` | `{insert, expected_insert_name, level}`: same multiplier; never the master |
| `channel_samples` | `{channel_name, sample}`: sampler channel; WAV inside the workspace or the FL factory data |
| `instruments` | `{name, donor_flp, donor_channel, expected_donor_channel_name, donor_sha256?, mixer_insert?}`: new channel cloned from a donor FLP; `patterns` may play it by `name`; insert effects are not copied |
| `automation` | `{insert, expected_insert_name, points [{bar, value 0-0.8}], curve? step/linear}`: mixer insert volume |
| `automation_lane` | `{bars, track, name?}`: required with `automation`; `track` must have no name and no clips |

Levels and samples apply to the saved version (the live values at that moment), so repeating a call multiplies again.
Refused: `LANE_TRACK_IN_USE`, `AUTOMATION_EXISTS` (the insert already has automation data; nothing is merged), one insert
both levelled and automated, a new instrument name that already exists, and the builder's codes. A dry run lists these
changes in `plan.other_changes`. They are not read back from live FL.

`dry_run: true`: offline only (does not touch FL, does not log): validation against `project_flp`, build into a temporary
directory, comparison, plan (`plan.would_save/would_build/would_open`). A real run (`dry_run: false`), inside one
mutation lock: refusals before the save `WRITE_MODE_OFF` (never enabled implicitly), `WRITES_LATCHED`, `GUARD_MISSING`,
`SESSION_CHANGED`, `TRANSPORT_BUSY`, `NOT_SAFE_TO_EDIT`, `PROJECT_STATE_UNKNOWN`, `FL_NOT_RUNNING`,
`FL_EXECUTABLE_NOT_FOUND`, `PROJECT_FILE_MISMATCH` (content signature of the live project differs from `project_flp`), `BUSY`; then
(a) `project.save_new_version` through GuardedWriter and finding the saved file (directory listing before/after: exactly
one new, stable `<stem>_<n>.flp`, not older than the call; otherwise `unknown` + latch:
`SAVED_FILE_NOT_FOUND`, `AMBIGUOUS_SAVED_FILES`, `SAVED_FILE_NOT_NEW`, `SAVED_FILE_UNEXPECTED_NAME`); (b) build of
`<saved>-edit-<UTC>.flp` from THAT version; (c) comparison of the saved version with the edited one (`EDIT_DIFFERS_OUTSIDE_REQUEST`:
nothing may differ outside the requested patterns and clips, including events other than `65`/`224`; with levels, samples, instruments or automation the comparison is against the saved version with exactly those changes applied); (d)
`PROJECT_DIRTY_AFTER_SAVE` or `fl_open_project` (`OPEN_REFUSED`, `LOAD_NOT_OBSERVED` with a latch,
`LOADED_PROJECT_DIFFERS`); (e) final check (`final_check`: number and length of patterns, write mode after load;
requested patterns missing live: `LIVE_PATTERNS_MISSING`, `verified: false`, latch).

Result: `outcome` `dry_run` / `refused` (nothing saved) / `stopped` (after the save, nothing opened; files and FL state in
`files`, `fl_state`) / `applied` / `unknown` (latch). `verified` as in `fl_open_project`: never true (`null` +
`signature_match`, `identity_proof: "none"`), false on a contradiction. `steps`, `files` (names, sha256), `comparison`,
`unverified` (what stays unchecked: note content cannot be read from live FL), `write_mode_after_load`. Every
real run is a `kind: project_edit` line in `state/write-log.jsonl`.

## gopher_ask

The Gopher panel (the assistant built into FL Studio 2026), only through the Value/Invoke patterns of the
accessibility tree (`fl_studio/providers/gopher_uia.ps1`): no window focus, keyboard shortcuts or mouse; the only exception is
the explicit action `open_panel` (below). No panel,
or a disabled send button, gives `not_executed` (the draft may stay in the field). Route:
`gopher` / `native_test` for `status`, `ask`, `reply`, `approve`, `open_panel` (live 14.11.2026), `synthetic_test` for `deny`, `new_chat`, `resolve`; requires `fl_running` and `gopher_backend_available` (Windows, PowerShell, the script).
The request state and the process lock live in `state/gopher/`; on first use
state left by an older installation is copied over, so that an unresolved
request is not forgotten. Two processes of this server do not talk to Gopher at once. Gopher's replies are untrusted data (`untrusted_reply: true`).

| `action` | Fields |
|---|---|
| `status` | none: whether FL is running, the panel is open, the state of Gopher's tool bridge |
| `ask` | message (1-2000), mode `question` (default) or `action`, confirm_user_requested_change, timeout_s (0-35, default 25) |
| `reply` | wait_s (0-35), request_id; reads the reply to the last message, never sends |
| `new_chat` | none: clears the Gopher chat (not the project); refused with an unresolved request |
| `resolve` | request_id, project_checked (must be true), note; closes and archives the request, undoes nothing in FL |
| `approve` | request_id, expected_prompt (prompt text exactly as shown), timeout_s (0-35, default 20); presses Approve for the recorded request, only when all the conditions below are met |
| `deny` | the same fields and matching rules; no policy switch, sets no latch |
| `open_panel` | none: presses Alt+F1 to open a CLOSED panel (desktop input, the only exception, see below) |

`question` precedes the message with a request not to change anything in the project (it is a request, not a guarantee:
Gopher keeps its tools, so check the project with `fl_state`). `action` requires
`confirm_user_requested_change: true` (`CONFIRMATION_REQUIRED`), is refused with an active write
latch (`WRITES_LATCHED`) and, when the send result is `unknown`, sets the same write latch that
`fl_write_ack` removes (`latch_id` in the response). After `unknown` the message is never sent again:
further `ask` and `new_chat` give `UNRESOLVED_REQUEST` (also when the state saved in the file is sending, pending,
awaiting_approval or unknown), until `resolve` after checking the project. `ask` and `reply` never click
buttons; an `awaiting_approval` result carries `approval_hint` (how to approve when the policy allows, or what the
user has to click) and `approval_prompt_shown`.

`approve` (owner consent of 14.11.2026) presses the button only through InvokePattern (no focus, keys or mouse)
and only when: (1) `state/gopher/policy.json` has `"auto_approve": true` (set by the owner with the script
`scripts/gopher_policy.py on|off|status`; no file = off, `APPROVAL_NOT_PERMITTED`); (2) the write latch is
released (`WRITES_LATCHED`); (3) the prompt text is on the list `fl_studio/data/gopher_prompts.json`
(`UNKNOWN_PROMPT`, initially "Allow review of project state?"); (4) the recorded request is in the state
`awaiting_approval` and has the same `request_id` (`NOT_AWAITING_APPROVAL`, `REQUEST_MISMATCH`); (5) the panel shows our whole
message before the prompt (`MESSAGE_NOT_VISIBLE`); (6) the visible prompt equals `expected_prompt` after trimming
(`PROMPT_MISMATCH`); (7) the Gopher document has exactly one enabled button of type Button with the accessibility name
Approve / Allow / Zezwól / Zatwierdź (case-insensitive; `NO_MATCHING_BUTTON`, `AMBIGUOUS_BUTTON`,
`INVOKE_PATTERN_UNAVAILABLE`). It runs under the shared mutation lock (`BUSY`), every attempt that reached the script
goes to `state/write-log.jsonl` (`kind: gopher_approval`: request_id, prompt, button, result). After the click the panel is
read again, the result is the new `status` with `answer_lines`; `unknown` sets the write latch (`latch_id`).
`deny` (buttons Deny / Reject / Odmów) has the same matching rules, but no policy, no prompt list and no
latch. With a non-matching button name the script clicks nothing and returns `enabled_buttons` and
`same_name_elements` (control type). `set_approval_policy` is not an MCP tool.
`open_panel` (owner consent of 14.11.2026): FL 2026 does not remember an open Gopher panel, and its API and toolbar
(invisible to UI Automation) give no way to open it, so the only way is the Alt+F1 shortcut. This is the ONLY exception to
the "no desktop input" rule; the shortcut is a toggle, so it is never sent with the panel open. Conditions checked
right before every key and returned in `preconditions`: mutation lock held for the whole action (`BUSY`,
`MUTATION_LOCK_NOT_HELD`), write latch released (`WRITES_LATCHED`), no unresolved Gopher request
(`UNRESOLVED_REQUEST`), a successful `status` read (`STATUS_UNAVAILABLE`), no "Create New Chat" Confirm/Cancel dialog
(`PANEL_DIALOG_OPEN`; detected by accessibility name, as the missing `chat-input` then imitates a closed panel), no Gopher
document without an input field (`PANEL_STATE_UNCERTAIN`), exactly one FL main window belonging to the FL process
(`FL_WINDOW_NOT_UNIQUE`). Panel open: `ok`, `already_open: true`, nothing sent. Tier A (no focus change,
`input_method: postmessage`): `PostMessage` WM_SYSKEYDOWN Alt, WM_SYSKEYDOWN F1 (Alt bit in lParam),
WM_SYSKEYUP F1, WM_SYSKEYUP Alt go to the FL main window (`gopher_keys.TIER_A_MESSAGES`); then about 4 s of repeated `status` reads. Tier B (only
when A did not open the panel and `FL_GOPHER_ALLOW_FOCUS_KEYS` equals "1"; default "0", i.e. tier B off in line with rule 2 of AGENTS.md): another `status` read, remembering the foreground
window, `ShowWindow` only when minimized, `SetForegroundWindow`, check that FL is in the foreground (otherwise
`FOCUS_NOT_OBTAINED`, nothing sent), one `SendInput` Alt+F1, restoring the previous window (`input_method:
sendinput_foreground`; after both tiers `postmessage+sendinput_foreground`). Each tier sends the shortcut at most once. Results:
`ok` (panel open, `tier_opened`), `PANEL_NOT_OPENED` (the key was sent, the panel did not appear; do not retry), `unknown`
(the `status` read failed after the key was sent; nothing more sent, check the panel by eye). The result carries
`input_policy: desktop_input_alt_f1_open_gopher_panel_only_when_closed`, `tiers` and `outcome`; every call (also a refusal and
`BUSY`) is a `kind: gopher_open_panel` line in `state/write-log.jsonl`. `ask` with a closed panel returns `not_executed` with
`open_panel_hint`, but does not open the panel itself.
Other codes: `BUSY` (another assistant is talking to Gopher, nothing sent), `READ_TIMEOUT` (the read can be
repeated), `INVALID_ARGUMENT`.

```json
{"request": {"action": "ask", "message": "Which plug-in is on the Lead channel?", "mode": "question"}}
```

## flp

FLP files; every path must point inside the workspace (`PATH_OUTSIDE_WORKSPACE`), extension `.flp`.
The parser is a guard: an unsupported layout gives `FLP_UNSUPPORTED`.

| `action` | Fields |
|---|---|
| `inspect` | path; result: version, tempo, PPQ, channels (index, name, type, sample, mixer_insert), patterns with note counts, playlist clips (total and per track) |
| `notes` | path; filters pattern, channel, from_beat, to_beat (by note start, end exclusive), key_min, key_max; offset, limit (default 200, max 5000; follow `next_offset`); read-only. `groups` = (pattern, channel, channel_name, notes `{start_beats, length_beats, key, velocity 1-127}`), the note shape of `build` `new_patterns` and `fl_edit_project` (beats of the time-signature denominator). A note with `writable_back: false` (key 128-131 or velocity 0; counted in `notes_not_writable_back`) keeps the file values and cannot be built: do not replace its pattern without deciding what to do with it. Writing back: `replace_pattern` replaces the pattern's whole score, all channels (see `patterns[].channels`), and resets pan, slide and other note properties (`notes_with_other_properties` counts notes on this page that have them); velocity may differ by one file step. If `max_chars` cut the reply (`truncated`), lower `limit` or raise `max_chars` before writing back |
| `verify` | expected_flp, actual_flp, expected_sha256, actual_sha256, require_opaque_equal, ignore_elapsed_time (like the broker's `project_verify`); `verified` at the top level, full comparison in `result`. Compares the saved semantics, not the render or musical quality. Always, even without `require_opaque_equal`, it also checks the decoded `channel_levels` (channel volume, raw 0-12800), `mixer_levels` (insert volume) and `channel_samples` (sampler sample paths); a difference gives `mismatch` and a readable list `differences.level_changes` (channel/insert, name, before, after). `require_opaque_equal` still watches the rest at byte level |
| `build` | plan (arrangement plan 1.3; an `automation` field without `pattern` requires `automation_lane: {bars, track?, name?}`, `docs/MUSIC-PLAN-1.0.md`; `template_flp` and `output_flp` inside the workspace), dry_run (default true; `status: validated`); `dry_run: false` writes a NEW file (`status: built`), never overwrites (`OUTPUT_EXISTS`) |
| `scan_template` | flp; read-only: a draft MusicPlan template descriptor (`descriptor`) and a report (`report`: channels, patterns, roles with the reason `why`, `blockers`, `usable`); writes nothing |
| `list_donor_channels` | flp; read-only: the generator channels (sampler, plug-in) of this FLP that can be cloned as a plan's `donor_channels` or MusicPlan 1.3 `instruments`: index, name, type, plugin, sample (+ existence), insert, volume_raw, `usable` with the reason (trial clone on a copy), the file's `sha256` for reference. |
| `save_template` | flp, id (`[a-z0-9][a-z0-9-]*`, up to 40 characters), roles (optional overrides: role -> channel index, a full role object or null); writes `templates/<id>.template.json` only after a dry-run build of a small plan per role; never overwrites (`DESCRIPTOR_EXISTS`); a bad or missing `id` gives `INVALID_TEMPLATE_ID` (with `path: args.id`); errors `INVALID_TEMPLATE_ID`, `TEMPLATE_BLOCKED`, `DESCRIPTOR_INVALID`, `DRY_RUN_REJECTED`. Description: `docs/TEMPLATES.md` |

```json
{"request": {"action": "inspect", "path": "projects/_runs/demo-20261113T080509/mix.flp"}}
```

## plan_check

Pure checks of a production plan, without a DAW and without artistic judgement (`musical_acceptance: not_assessed`).
Code in `fl_studio/music/`.

| `action` | Fields |
|---|---|
| `preflight` | target_bpm (20-300), assets (1-128 objects `{id, path (in the workspace), kind vocal/loop/one_shot/midi, bpm, anchors}`); reports blockers (missing file, tempo to be prepared, vocal anchors); BPM and anchors are declarations |
| `harmony` | notes (`{start_beats, length_beats, key}`), chords (`{start_beats, length_beats, keys, name}`); candidates for review: long notes outside the chord, coverage gaps |
| `structure` | path (WAV in the workspace), bpm (20-300), first_downbeat_s, beats_per_bar, phrase_bars (4/8/16), change_db, max_seconds, include_bars; sections, energy 1-10, labels as hypotheses. A section's `rms_db` and `bands_db` are the mean of bar POWER (the true RMS of the section), not the mean of dB values; section boundaries are detected by a heuristic on the mean of bar dB (on purpose) |

## audio_analyze

Measurements of WAV files inside the workspace; this is not listening. `bars` always works (it is the `music_measure` measurement);
the other actions require the analysis backend (`analysis_backend_importable`: `fl_studio.audio`,
numpy, scipy, pyloudnorm, soundfile), otherwise `NO_ROUTE`. The code (copied from PostFader, `docs/VENDORED.md`) is imported lazily
by `fl_studio/providers/analysis.py`. Only safe parameters are exposed, the rest use the module defaults.

| `action` | Fields |
|---|---|
| `bars` | path, bpm, bars: RMS, peaks, bands, clipping per bar; `peak_db` = sample peak across all channels, `mono_peak_db`, `tail` (see `music_measure`) |
| `loudness` | path, include_pitch, max_seconds (1-3600): LUFS, true peak, loudness range, spectrum, dynamics, stereo, limitations |
| `compare` | reference, candidate, max_seconds: alignment, loudness matching, `comparison_ready` |
| `masking` | a (vocal/lead), b (instrumental), max_seconds: spectral overlap and level margins. The wrapper trims both signals to the shorter one (`alignment`: `aligned_frames`, `dropped_frames` from each side; stems of one run have different lengths), refuses on different sample rates (`SAMPLE_RATE_MISMATCH`) and on an overlap shorter than 1 s (`OVERLAP_TOO_SHORT`). Frames in which the band of either signal is below -70 dB do not enter the margins; a band without enough frames is `not_applicable` with a reason (the vendored function divides by power + 1e-20, hence +90 dB on a quiet band). `masking.main_overlap_band` = the band with the highest score |
| `tempo_key` | path, max_seconds, tempo_range (`[lo, hi]`, default 90-180 BPM), expected_bpm: `tempo.tempo_bpm_raw` = the estimator's answer, `tempo.tempo_bpm` (and `bpm`) = that value folded by octaves into the range, only when the estimator lists a candidate at that value. When raw and folded differ or the range holds a half/double-tempo rival, `confidence` = `ambiguous_octave` (`estimator_confidence` keeps the estimator's answer) and `note` gives both values. `expected_bpm` picks the octave explicitly (within 3 % of a candidate) and `note` says so. Sound does not settle the octave: listen or give `expected_bpm` |

Measurement error codes: `INVALID_ARGUMENT`, `UNKNOWN_ACTION`, `PATH_OUTSIDE_WORKSPACE`, `FILE_NOT_FOUND`, `NO_ROUTE`,
`MEASURE_FAILED` (`bars`), `ANALYSIS_FAILED`, `SAMPLE_RATE_MISMATCH`, `OVERLAP_TOO_SHORT` (`masking`). Other file tools:
`FLP_ERROR` (`flp`), `PLAN_CHECK_FAILED` (`plan_check`), `KB_ERROR` (`kb`), `CATALOGUE_ERROR` (`samples_find`),
`BANK_ERROR` and bank codes (`sound_bank`), `RUN_ERROR` (`music_run`), `UNKNOWN_SCOPE` (`fl_state`).

`music_run` additionally writes `measurements.mix.analysis` (`lufs_integrated`, `true_peak_dbtp`,
`loudness_range_lu`) when the backend is available; an analysis error goes to `analysis_error` and does not spoil the run.

```json
{"request": {"action": "loudness", "path": "projects/_runs/demo-20261113T080509/mix.wav"}}
```
