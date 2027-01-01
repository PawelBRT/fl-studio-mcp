# fl_state: reading FL state through the MIDI bridge 

The MCP tool `fl_state(scope, args)` sends to the bridge in FL **only** read commands
(`READ_COMMANDS` in `fl_studio/providers/midi.py`, a subset of the bridge script's `READ_ONLY_COMMANDS`;
a test compares them through `ast`). There is no write path. Requires a running FL with the
Universal Bridge script. One process holds the MIDI port at a time; several MCP clients share it in turns (`docs/TOOLS.md`, Sharing the MIDI port).
The client (`fl_studio.bridge.client.get_client()`) is created at the first read; creating it
does not open the port by itself, the port and the ownership lock open at the first call.

Arguments are checked before sending (unknown keys rejected, strict types, `bool` is not `int`).
Error: `INVALID_ARGUMENT` with `path` (e.g. `args.track`). Additional rules (e.g. channel range against
the live project) are enforced by the bridge, which returns them as `BRIDGE_REJECTED`.

## Scopes

| scope | bridge command | arguments (optional unless marked) | result |
|---|---|---|---|
| `connection` | `ping` | none | handshake: versions, `session_fingerprint`, `bridge_source_sha256`, write mode, `fl_version` |
| `project` | `project.info` | none | title, tempo, transport state, position, numbers of channels/patterns/tracks, unsaved changes, undo |
| `history` | `project.history` | none | position and number of undo history entries |
| `selection` | `arrangement.selection` | none | raw ends of the playlist selection (read twice), PPQ, time hints |
| `mixer` | `mixer.list` | `only_used` bool (default true), `peaks` bool, `max_tracks` int >=1 | `track_count`, `scanned`, tracks with plug-in slots |
| `mixer_track` | `mixer.track` | **`track`** int 0..125 | one track: slots, EQ, routing, peaks |
| `peaks` | `mixer.peaks` | `only_used` bool, `max_tracks` int 1..126 | a peak frame (L/R, volume, mute), `partial`, session fingerprint |
| `channels` | `channels.list` | `global_count` bool (true only) | `channel_count` and a list of channels with global indexes |
| `channel` | `channels.get` | **`index`** int >=0 (global) | the same row for one channel (`partial: true`; an empty list outside the rack); needs the current bridge script |
| `channel_knobs` | `channel.knobs` | **`channel`** int >=0, **`index_scope`**="global" | raw filter cutoff, resonance and type, level offsets, volume, pan and pitch of one channel |
| `channel_rec_params` | `channel.rec_params` | **`channel`** int >=0, **`index_scope`**="global" | raw REC values of PortaTime, GateTime, Crossfade, TimeOfs, SmpOfs and StretchTime of one channel (Part 29; not yet proven live) |
| `channel_live` | `channel.live` | **`channel`** int >=0, **`index_scope`**="global", `step` int >=0, `offset` int >=0, `start_pos` int >=0, `pads_stride` int 1..64, `note_feedback` bool | playing notes (only after `note_feedback: true`), MIDI input port and optional step parameters; `playing_notes` null = silence or not reported |
| `channel_swing` | `channel.swing_get` | **`channel`** int >=0, **`index_scope`**="global" | swing mix of one channel, raw 0..128 |
| `event_info` | `mixer.event_info` | `event_id` int >=0 or `control_id` int >=0, `short_name` bool, `include_linked` bool | event name, raw value, and `linked`: normalised value, readable text, parameter name |
| `mixer_inputs` | `mixer.inputs` | none | number of effect slots per insert and the audio input ports (FL 26.2+) |
| `pattern_groups` | `patterns.groups` | none | user-defined pattern groups, active group and member pattern numbers (tried only on a project without groups) |
| `performance` | `playlist.performance` | `track` int >=1, `max_blocks` int 1..64 | Performance Mode state, live track modes, mute locks and live blocks (tried only with Performance Mode off) |
| `recording_file` | `mixer.recording_file` | **`track`** int 0..125 | recording filename, armed state and input port index of one mixer track (Part 29; not yet proven live) |
| `patterns` | `patterns.list` | none | `current_pattern`, `pattern_count`, list of patterns |
| `empty_pattern` | `patterns.find_empty` | `start` int 1..999 (default 1) | `empty_pattern` (the first default one) and a check that the current pattern did not change |
| `playlist` | `playlist.list` | none | `track_count` and playlist tracks |
| `playlist_track` | `playlist.get` | **`index`** int >=1 | the same row for one playlist track (`partial: true`; an empty list outside the playlist); needs the current bridge script |
| `sequencer_step` | `sequencer.step_get` | **`pattern`** int >=1, **`channel`** int >=0, **`index_scope`**="global", **`step_index`** int >=0 | grid bit, parameters and digest of one step of the current pattern (fork read) |
| `sequencer` | `sequencer.get` | **`pattern`** int >=1, **`channel`** int >=0, **`index_scope`**="global" | step grid of the channel in the current pattern (the bridge does not switch the pattern) |
| `plugin_params` | `plugin.params` | plug-in target + `limit` 1..512 (128), `offset` >=0, `filter` str, `skip_padding` bool | a page of parameters: index, name, value, text; `param_count`, `padding_skipped` |
| `plugin_scan` | `plugin.scan_params` | plug-in target + `start`, `end` >=0, `max_indices` 1..8192, `max_results` >=1 | the whole real parameter map in one call, `truncated`/`truncated_by` |
| `preset_count` | `plugin.preset_count` | plug-in target | `preset_count` |
| `presets` | `plugin.presets` | plug-in target + `allow_master`, `start` >=0, `limit` 1..256 (64), `include_current`, `include_empty_names` | a page of preset names, current preset |
| `current_preset` | `plugin.current_preset` | plug-in target + `allow_master` | name/index of the current preset and recognition status |
| `pad_map` | `plugin.pad_map` | plug-in target + `allow_master` | pad map (or explicit information that the API is unavailable) |
| `piano_roll_target` | `creative.piano_roll_target` | none | selected channels, current pattern, Piano Roll visibility |
| `shuffle` | `channels.main_shuffle` | none | normalized main shuffle (two equal reads) |
| `api_candidates` | `api.candidates` | none | presence of a few FL API names (never calls them) |
| `api_inventory` | `api.inventory` | **`module`** one of: arrangement, channels, device, general, midi, mixer, patterns, playlist, plugins, transport, ui; `offset` >=0, `limit` 1..500 (200) | sorted public names of the module: `name`, `callable`, `value` for int constants; `total`, `next_offset`. Names only, nothing is called. A large page comes back as a `truncated` view (lower `limit`) |
| `markers` | `arrangement.markers` | none | `count`, `names` (FL index order, up to the first empty name, limit 512), `times_available: false` (no time getter), `has_markers`, `song_pos_ticks`, `selection_start` / `selection_end` (raw), `playing`, `recording` |
| `shuffle_rec` | `general.main_shuffle_rec` | none | `raw_value`, `from_midi_max`, `shuffle_normalized` from `processRECEvent(REC_MainShuffle, 0, REC_GetValue)` (two equal reads); `semantics_verified: false` (unit not checked against "Main Swing" in the UI) |

The last three scopes exist only in the bridge script of this project, evidence `native_test`. When FL runs with an old
copy of the script, they come back with `ok: false`, `code: BRIDGE_SCRIPT_OUTDATED`, `outcome: refused` (nothing changed in FL).

**Plug-in target** (common `plugin.*` keys): `target_kind` (`mixer_effect` | `channel_generator` |
`legacy`), `track` int 0..125, `channel` int >=0, `slot` int -1..9, `use_global_index` bool,
`index_scope` `"global"`. The bridge requires: for `mixer_effect` `track` and `slot` 0..9 (no `channel`);
for `channel_generator` `channel`, `use_global_index=true`, `index_scope="global"` and `slot` =-1
(if given, no `track`). These dependencies between fields are not duplicated in the schema.

Argument certainty: all names, types and ranges come from the handler code. Uncertain points:
`mixer.list` does not check unknown keys or types (the bridge casts `max_tracks` with `int`);
`project.info` reads no arguments, so the schema is empty; `plugin.current_preset` passes
`**args` to `plugin.presets` (start/limit are overwritten anyway), hence no `start`/`limit` here.

## Response

```json
{"ok": true, "scope": "project", "result": { ...bridge JSON unchanged... },
 "session": {"session_fingerprint": "<32 hex>", "bridge_source_sha256": "<64 hex>",
             "fl_version": "...", "bridge_protocol": 2, "transport": "midi"},
 "route": {"provider": "midi", "evidence": "synthetic_test"}}
```

`session`: the identity bound by the client after the handshake (`ping`); fields are empty (`null`) when the bridge does
not report them (a copy without the installer stamp). The first read of a connection is preceded by `ping`. After a project
load the bridge rejects reads as `STALE_TARGET` (nothing was executed) until `fl_state("connection")`
binds the session again. The session fingerprint then changes together with the project epoch.

## Errors

`{"ok": false, "code", "message"}`; bridge errors also have `outcome`. Nothing is retried in this
module (the postfader client itself repeats an idempotent read once after a dropped link).

| code | outcome | meaning |
|---|---|---|
| `UNKNOWN_SCOPE` (+`scopes`), `INVALID_ARGUMENT` (+`path`), `NO_ROUTE` (+`unmet`) | none | rejected before sending |
| `COMMAND_NOT_ALLOWED`, `BRIDGE_IMPORT_FAILED`, `PORT_OWNED`, `STALE_TARGET`, `PROTOCOL_MISMATCH` | `refused` | nothing executed in FL |
| `NOT_CONNECTED`, `BRIDGE_REJECTED` | `failed` | no connectivity / FL rejected the command |
| `IDENTITY_MISMATCH`, `TIMEOUT`, `TRANSPORT_ERROR`, `UNEXPECTED_ERROR` | `unknown` | the response cannot be attributed or the link broke in the middle; do not repeat blindly |

## When there is no contact with FL

A failed `scope="connection"` returns, next to the error, a `diagnosis` field: `checks` (MIDI enabled, port name, libraries,
port visibility, FL process, installed script), `cause` and `next_step`. The diagnostics only read.

