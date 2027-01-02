# MCP tools of the `fl_studio.server` server

Start: `python -m fl_studio.server` (stdio). Every tool returns a JSON object.
An error is `{"ok": false, "code": "...", "message": "..."}` (`music_validate` lists all problems of a plan in `errors` instead); a MIDI bridge error
additionally has `outcome` (`refused`, `failed`, `unknown`) and is never retried.
Evidence: `documented` = documentation or code only (the operation is not selectable by default), `synthetic_test` = tested on fakes, `native_test` = checked on a running FL or, for file and analysis tools, on real files.

| Tool | Scope | Writes |
|---|---|---|
| `capabilities` | overview; `tool` = operations with evidence; `operation` = arguments, guards, evidence | no |
| `fl_state` | read FL state through the MIDI bridge | no |
| `music_validate` | MusicPlan validation | no |
| `music_run` | plan, FLP, render, measurement (FL closed) | `projects/_runs/` |
| `music_measure` | measure a WAV file | no |
| `project_render` | render a saved FLP of the workspace (FL closed) and measure it, optionally with stems + null test or a reference | `projects/_runs/` |
| `kb` | music knowledge: general chapters and one base per style or kind of work | no |
| `kb_note` | the user's own bases of knowledge: create, card, add, status | `knowledge/my-notes/<base>/` |
| `samples_find` | Loopcloud catalogue (read-only) | no |
| `guide` | read-only workflow recipes (`setup`, `start`, `whole_song`, `new_track`, `remix_from_audio`, `plan_format`, `edit_open_project`, `add_notes`, `sounds_and_presets`, `arrange`, `mix`, `fix_the_sound`, `master`, `listen_and_measure`, `automation`, `layers_and_groups`, `compose_loop`, `build_style_base`, `develop_motif`, `midi_files`, `recover`) | no |
| `audio_prepare` | splitting a song into stems (`separate`), decoding MP3/FLAC/OGG and FL factory samples to WAV (`to_wav`), slicing, preparing and normalizing samples; recording what FL plays now (`listen`) | `projects/_prepared/` |
| `fl_write_mode` | bridge write mode switch (separate, never on by default) | bridge state |
| `fl_set` | live writes to mixer, channels and plug-ins (including the composites `channel.solo_safe`, `automation.record`, `channel.listen`, `notes.record`, `master.loudness` and `master.tone`, plus `channel.swing` and `general.main_swing` (main Channel Rack swing), both selectable) | open FL project |
| `fl_patterns` | writes to patterns, playlist and step sequencer and `pattern.clone`, `pattern.move` (one step) and navigation `creative.prepare_piano_roll` (`prepare_piano_roll` only for channels of the displayed group) | open FL project |
| `fl_transport` | transport, tempo, time signature, undo/redo, marker jump, playlist range | open FL project |
| `fl_apply` | up to 32 writes of `fl_set` / `fl_patterns` / `fl_transport` in one call, stopped at the first doubt | open FL project |
| `fl_save_version` | save a new version of the project | new FLP file |
| `fl_save_project` | ordinary save of the open project: OVERWRITES the project file (`project.save`, `documented`: PERMANENTLY DISABLED, always refused through MCP as `EVIDENCE_TOO_LOW`, disabled by design; to save, use `fl_save_version`, which never overwrites); only at the user's explicit request, never on the owner's project to remove an unexpected state (AGENTS.md rule 1) | project FLP file |
| `fl_open_project` | open a saved FLP in FL by starting `FL64.exe "<file>"` (no desktop input) | open FL project |
| `fl_edit_project` | notes and playlist clips in the open project: save a version, edit the file, reopen (`docs/EDIT-LOOP.md`) | two new FLP files, open FL project |
| `fl_window_image` | a picture of one window of FL (a plug-in, the Mixer, the Playlist, a message) for a model that can see; `title` = part of the window title, `max_side`. Only FL's windows, no click, no focus change. The main window also shows the project and account name | no |
| `fl_write_ack` | release the write block (latch) after a doubtful result | `state/` |
| `gopher_ask` | Gopher panel through the accessibility tree (status, question/action, reply, new chat, closing, opening the panel) | Gopher chat; in action mode the FL project |
| `flp` | inspect / notes / verify / build / scan_template / starter_template / list_donor_channels / save_template of FLP files inside the workspace | new FLP file on `build` with `dry_run: false` and on `starter_template` (in `templates/`, never overwrites); `save_template` writes a new descriptor in `templates/` |
| `midi` | inspect / read / write of Standard MIDI Files (`.mid`/`.midi`) inside the workspace; FL's own scores (`.fsc`) | new MIDI file only on `write` (never overwrites) |
| `presets` | read-only scan and metadata inspection of FL Studio `.fst` plugin/preset files (FL native, VST2, VST3) | no |
| `plan_check` | resource preflight, harmony review, bar structure | no |
| `audio_analyze` | WAV measurements: bars, loudness, comparison, masking, tempo and key | no |
| `pads` | the user's pads and mixer setups: list, make, delete, press | `projects/setups/`; `press`: open FL project |
| `settings` | ordinary settings of this program: list, set; never permissions | `state/` |
| `sound_bank` | sound bank: list, read, audition (FL closed), owner verdicts, choice for a role (`docs/SOUND-BANK.md`) | `sounds/bank.json`, `projects/_bank/` |

## capabilities

Three levels, each fitting within the client's tool result limit (tests enforce the size on the real
registry: overview < 12 000 characters, one tool < 15 000):

1. `{}`: overview. For every MCP tool: `operations` (short names), `usable_now`, `blocked`
   (`{unmet conditions: [operations]}`); plus `predicates` (live values of the conditions), `write_latch.present`, `legend`, `how_to`.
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

## Operations the owner turned off

The settings window (`python -m fl_studio.control`) can turn off any operation that changes something. It then answers `NO_ROUTE` with `unmet: ["owner:turned_off"]`, and
`capabilities` shows it as blocked. A damaged `state/operations/policy.json` blocks everything that changes something. Operations that only read stay on.

## Sharing the MIDI port between clients

Every MCP client starts its own server process, and only one process at a time can hold the
MIDI port (and the ownership lock). So the bridge releases the port after `FL_BRIDGE_IDLE_RELEASE_S` seconds without a
call (default 15, `0` = never) and never between the steps of an operation holding the mutation lock (read before, write,
read after, `fl_open_project`, `fl_edit_project`, `channel.solo_safe`). The next call connects again and does a `ping`
(the FL session is recognized the same way as before: reads report the new session, writes compare the fingerprint with
the caller's). When another process holds the port and nothing has been sent, a read or the first step of a write waits
and retries every `FL_BRIDGE_PORT_POLL_S` (1 s) up to `FL_BRIDGE_PORT_WAIT_S` (20 s), then returns `PORT_OWNED` with the
waiting time. After a write has been sent there are no retries. Two operations do not run at once: the later one waits.

## fl_state

`scope` (required) and `args` (depend on the scope, unknown keys are rejected).
Scopes: connection, project, history, selection, mixer, mixer_track, mixer_inputs, recording_file, event_info, peaks, channels, channel,
channel_knobs, channel_swing, channel_rec_params, channel_live, patterns, pattern_groups, empty_pattern, playlist, playlist_track, performance,
markers, sequencer, sequencer_step, shuffle, shuffle_rec, plugin_params, plugin_scan, preset_count, presets, current_preset, pad_map,
piano_roll_target, api_candidates, api_inventory.
Requires a running FL with the current Universal Bridge script; with an old copy the newer scopes return `BRIDGE_SCRIPT_OUTDATED`
(`docs/BRIDGE-INSTALL.md`). Arguments and results: `docs/FL-STATE.md`.

```json
{"scope": "mixer_track", "args": {"track": 3}}
```

## music_validate

`plan` (required): MusicPlan, see `docs/MUSIC-PLAN-1.0.md`. Returns `ok`, `errors`, `warnings`.

```json
{"plan": {"schema_version": "1.0", "title": "Demo", "template": "techno-base", "bpm": 136, "key": {"tonic": "A", "mode": "minor"},
          "bars": 4, "parts": [{"role": "kick", "pattern_bars": 4, "notes": [{"start_beats": 0, "length_beats": 0.25, "key": 60, "velocity": 106}]}],
          "sections": [{"role": "kick", "bar_start": 1, "bars": 4}]}}
```

## music_run

`plan` (required), `stems` (bool, default false). Requires FL closed and a working CLI
renderer. Creates `projects/_runs/<title>-<UTC>/` with `plan.json`, `run.json` and the results.

```json
{"plan": {"schema_version": "1.0", "title": "Demo", "template": "techno-base", "bpm": 136, "key": {"tonic": "A", "mode": "minor"},
          "bars": 4, "parts": [{"role": "kick", "pattern_bars": 4, "notes": [{"start_beats": 0, "length_beats": 0.25, "key": 60, "velocity": 106}]}],
          "sections": [{"role": "kick", "bar_start": 1, "bars": 4}]}, "stems": false}
```

## project_render

`path` (`.flp` inside the workspace), optional `bpm` (default: the project's tempo), `bars` (default: up to the end of
the last playlist clip, else the whole bars of the rendered audio; `bars_from` says which), `reference` (WAV inside the
workspace), `max_chars`, `stems` (1..16 objects `{"name": str, "inserts": [int, ...]}` with disjoint mixer inserts >= 1),
`master_effects` (bool, only valid with `stems`, default `false`: the mix is then rendered without the Master's effects too, quieter than the song; render the finished song without `stems`). Requires FL closed (`FL_RUNNING` or `NO_ROUTE`
otherwise): next to an open FL a second one ends at once and writes no file. For a WAV of the OPEN project use
`fl_set song.check` (in real time; it includes unsaved changes; peaks above 0 dBFS are cut off). One render attempt per file, never retried; the source is not changed; a new `projects/_runs/<name>-<UTC>/`
holds `run.json` and the WAVs.

With `stems`, each requested stem gets a scratch `.flp` under `run_dir/stems/` where non-selected audio sends
(`event 235` + `event 225` `b5=0x20`, `level_raw > 0`) are disconnected while sidechain-only sends (`level_raw == 0`)
stay intact; volume automation clips on inserts do not defeat routing disconnection. Automated or remote-linked sends
that would be disconnected are refused before rendering. `master_effects: false` disables Master FX slots
(`slots_enabled = false`) on both the reference mix copy and every stem copy so the sum/null test is linear.
`record.null_test` measures `mix - sum(stems)` in dB below the mix (threshold `-60 dB`). `matched`: the stems give the
mix. `cannot_match`: they do not, for a cause known beforehand (active Master FX with `master_effects: true`, channels
straight on Master, active inserts left out of `stems`, buses with channels of their own). `mix_not_repeatable`: a second
render of the same mix differs from the first one too (random or free-running sounds), so the test proves nothing about
the stems; `mix_repeat_residual_db` says by how much. `residual_too_high`: a difference with no known cause. FL ends a render when
its tail has died away; silence is added so that all stems have one length. Shared unclaimed return buses with active FX and empty requested inserts are warned in
`record.routing_analysis.warnings`.

`record.measurements.mix` is the `music_measure` measurement plus `analysis` (LUFS, true peak, range) when the backend is
available; `record.comparison` is the `audio_analyze` `compare` result (`comparison_error` if it fails). Statuses: `ok`,
`needs_attention` (silent, clipped, measurement, alignment, null-test or comparison failed), `render_failed`,
`render_unknown` (check by hand; remaining stems are not rendered and are listed in `not_rendered`). The measurement
assumes a constant tempo.

```json
{"path": "projects/demo/song.flp", "reference": "projects/demo/reference.wav"}
```

## music_measure

`path` (WAV inside the workspace), `bpm` (>0), `bars` (>=1). Measures RMS, peaks, bands
and clipping per bar. This is not listening.

`peak_db` (overall and in every bar) is the true sample peak across ALL channels; `mono_peak_db` is the peak of the
mono mix (channel average), which can be lower. `rms_db` and the bands come from the mono mix. `clipped_samples` counts
samples >= 0.999 in all channels. `bars` does not limit the list of bars (the rows cover the whole file); `tail`
(`seconds`, `rms_db`, `silent`) describes the material AFTER the declared bars, so a quiet tail is visible
(`silent_bars` covers only bars up to `bars`).

```json
{"path": "projects/_runs/demo-20261113T080509/mix.wav", "bpm": 130, "bars": 16}
```

## kb

`action`: `bases` (the bases by style, kind of work or source of sounds), `open` (one base: its card, what the user liked and rejected, the list of entries; `techno/T003` = one entry),
`search` (a query; `base` = only that base and the general chapters) or `read` (a chapter path, with or without `knowledge/`), `query_or_id`. `search` ignores letter case
and diacritics (in both query and text; `melodie` finds "mélodie"); `limit` = number of hits returned (default 8,
max 50), the result gives `total_matches` and `returned`. `read` is paged (`offset`, `limit` in characters). An unknown
chapter (no such file, not `.md`, outside `knowledge/`) gives `KB_ERROR` with a separate message and a `chapters` list
(identifiers that can be read).

```json
{"action": "read", "query_or_id": "09-production-decisions.md"}
```

## kb_note

Writes into the user's own bases, `knowledge/my-notes/<base>/` (updates do not touch them; the settings window, page Knowledge, shows and edits them). `request.action`:

| Action | Fields |
|---|---|
| `create` | `base` (small letters, digits, hyphens), `card` (starts with `# <name>`, at most 2400 characters), `sources`? (addresses) |
| `card` | `base`, `card`: a new version; the old one is kept in `old/` |
| `add` | `base`, `title`, `text` (one technique, at most 900 characters), `status`? (`read`, `tried`, `liked`, `rejected`), `quote`?, `sources`? |
| `status` | `base`, `id` (`T101` and up; the shipped entries stay as they are), `status`, `quote`? |

`liked` and `rejected` are refused without `quote`, the user's words (`NEEDS_THE_USERS_WORDS`); addresses only in `sources`. A base with the name of a shipped one (`techno`, `house`, `remix`) adds to it.
Nothing is deleted. Recipe: `guide(task="build_style_base")`.

## samples_find

Loopcloud catalogue, read-only; this is Loopcloud metadata and analysis, not listening and not
Jamahook. One argument, `query`, with an `action` field. Field names: find, similar, details, packs, tags, stats (see `capabilities`); unknown keys and wrong types give `INVALID_ARGUMENT`.
Requires the catalogue (`loopcloud_catalogue_present`), otherwise `NO_ROUTE`.

| `action` | Fields |
|---|---|
| `find` | query, genre, instrument, content_type, key, compatible_keys, allow_half_double, min_duration_s, max_duration_s, tags (list), bpm (20-400), bpm_tolerance (0-50), local_only, sort_by, limit (1-50), kind (`audio`, `midi`, `preset`) |
| `similar` | id (required), same_instrument, match_bpm, bpm_tolerance, allow_half_double, local_only, limit |
| `details` | id (required) |
| `packs` | query, genre, content_type (`MIDI`, `Synth Presets`, `Loops`, `One Shots`, ...), in_library, limit (1-50) |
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

MIDI files and synth presets: `find` with `kind` and, for files that are not on disk yet, `local_only=false`. The user gets a file in Loopcloud;
after that `midi read` takes its `local_path`. A preset for Serum and the like (`.SerumPreset`, `.fxp`) is opened in the plug-in by the user; `plugin.add` takes
`.fst` presets and the sounds of Loopcloud Play and Drum (see `presets`). `packs` searches Loopcloud's own list of packs on this computer; `in_library` = at least one file of the pack is in
the account's catalogue. Nothing is bought or downloaded.

### Splice

`{"action": "splice", "query": "vocal", "local_only": true}` searches your own Splice library: what the Splice app on this computer knows. It is only
read, offline. A downloaded sample goes into the open project with `sample.add` and `splice:<id>`. Presets in `Splice/presets` are found by `presets`
(Serum 2).

To search all of Splice, add Splice's own MCP server to your client: `https://mcp.splice.com/mcp`
([guide by Splice](https://support.splice.com/en/articles/14442749-getting-started-with-the-splice-mcp-server-beta)). You sign in there with your
account. Searching is free; a download needs a paid plan and uses a credit. Save the sound into `sounds/` of this workspace and use `sample.add` with its path.

## audio_prepare

Writes only NEW files: by default in a new folder
`projects/_prepared/<source>-<UTC>/`, or in `output_dir` (must point inside the
workspace, otherwise `PATH_OUTSIDE_WORKSPACE`). Never overwrites (`OUTPUT_EXISTS`),
the source is read-only and may lie outside the workspace.

`action: "to_wav"`: `source` (`.mp3`, `.flac`, `.ogg`, or an FL factory `.wav` that holds Ogg Vorbis), `max_seconds` (1-600, default 600),
`output_dir`. Whole-file decode to 24-bit WAV `converted.wav` via existing FFmpeg (a factory `.wav` needs no FFmpeg); never overwrites
or modifies the source. For MP3, reports `mp3_delay` (`source_start_time_s`, `encoder_delay_samples`,
`ffmpeg_gapless_trimmed`, `sf_frame_diff`).

`action: "separate"`: `source` (WAV, MP3, FLAC, OGG; up to 600 s), `split` (`vocals` = vocals and instrumental, the default; `four` = drums,
bass, other, vocals), `start_s`, `end_s`, `wait_s` (0-50, default 40), `output_dir`. Splits a song into stems in the background with low
priority, one job at a time, in about the time the song lasts or less; `separate_status` (`job`, `wait_s`) gives the state and, when done,
the files. It uses the `audio-separator` package of an installed Python (`FL_SEPARATOR_PYTHON`, else it looks for one) and models in
`state/separation-models` (`FL_SEPARATOR_MODELS`). It never downloads: `SEPARATOR_MISSING` names what is absent. `sum_error_db` tells how well
the stems add up to the song again. A model makes the stems, so some sound of the others remains in each. Install both yourself:
`pip install "audio-separator[cpu]"`, and the model files (`vocals`: `Kim_Vocal_2.onnx`; `four`: `htdemucs.yaml` and `955717e8-8726e21a.th`) with the
three lists `download_checks.json`, `mdx_model_data.json` and `vr_model_data.json`, which the package
downloads when you use it on its own. All these files must lie in `state/separation-models` (or in the folder named by `FL_SEPARATOR_MODELS`): copy them there.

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

`action: "listen"`: `seconds` (1-60), `measure` (default true), `output_dir`. Records what the RUNNING FL plays now into
`listen.wav` and measures it (LUFS, true peak, spectrum, dynamics): only the sound of the FL process, through Windows, with no
plug-in and no change in FL. It does not start playback: use `fl_transport` (`transport.song_position`, `transport.playing`), then
listen. To compare two settings, play the SAME place both times. `silent: true` = nothing was heard (not playing, muted, or an
audio driver that bypasses Windows). When the peak reaches 0 dBFS the output is probably clipped and the overshoot is hidden
(warning): lower the master, listen again and add the difference. FL's slider in the Windows volume mixer can change the level.
Errors: `FL_NOT_RUNNING`, `FL_AMBIGUOUS` (two copies of FL), `LISTEN_FAILED`, `LISTEN_TIMEOUT`.

```json
{"request": {"action": "listen", "seconds": 8}}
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

`action: "pitch"`: `source`, `semitones` (-24..24, fractions allowed), `keep` (`chords`, the default: smooth;
`attacks`: drums, vocals and single notes, every attack stays exactly in its place), `start_s`, `end_s`, `output_dir`. The same length and tempo,
another pitch: `pitched.wav`, up to 600 s. `action: "straighten"`: `source`, `beats` (seconds of each beat, from `audio_analyze beat_grid`
with `include_beats`), `target_bpm`, `beats_per_step`. Puts a recording whose tempo drifts onto a steady grid: `straightened.wav` (`action: "reverse"`: `source`, `start_s?`, `end_s?` gives `reversed.wav`, up to 120 s), up to
120 s, from the first to the last beat; a beat that would be stretched more than two times is refused. Both need FFmpeg; `gain_db` below 0
means the result was lowered so that it does not clip. `straighten` puts every given beat on
its grid frame exactly. Measured on test tones and clicks, not judged by ear.

```json
{"request": {"action": "pitch", "source": "projects/_prepared/vocals.wav", "semitones": -2}}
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

### Own version of a Serum 2 preset, ready FL scripts

`{"action": "serum_preset", "source": "serum2/<name>", "name": "Darker bass", "changes": {"VoiceFilter0.kParamFreq": 0.3}}` writes a changed copy
into `projects/serum-presets/`; its id `serum2/My presets/<name>` works in `plugin.add` at once. `presets` `{"action": "inspect", "id": ..., "values": true}`
lists the knobs a preset sets, with Serum's own names. Values must lie within the range the presets on this computer use for that knob; the first
call reads them all (a few seconds). The source is never changed. Serum must be installed and activated.

`{"action": "fl_script"}` lists ready scripts: Piano Roll (humanize, strum, scale, arpeggio, velocity ramp, filter, insert notes), Edison (trim, fade,
normalize, DC offset, slices) and VFX Script (velocity curve, scale, chords, LFO). With `environment`, `template` and `params` one is written into the
workspace. Copy a `.pyscript` into the folder named in `install_hint` yourself; a VFX script comes as a preset (`.fst`).

## pads

The user's pads on the page "Tools" of the settings window. `request.action`:

- `list`: own and ready pads with their steps and the track names they need, the mixer setups, the group pad.
- `make` (`name`, `steps`, `replace`): a pad; it appears in the open window within a few seconds, marked "from the assistant". `replace` only when the user wants that pad changed; the old one is kept in
  `projects/setups/deleted`.
- `make_setup` (`name`, `way` = `tracks`, `bus` or `send`, and either `project` + `track` of a saved `.flp` in the workspace, 0 = Master, or `effects`: `[{preset, mix?, on?}]`, ids of the `presets` tool,
  FL's own effects): a chain under a name, for the step `setup`.
- `delete` (`name` or `setup`): only when the user asks for it; the file moves to `projects/setups/deleted`. A setup that a pad uses stays.
- `press` (`name`, `session_fingerprint`, `tracks`: `{needed name: number}`, `skip`; for `ready/group` `groups`: `{drums, bass, music, vocal: [numbers]}` and `effects`): changes the open project, only when the
  user asked. Write mode ON, FL stopped. Steps run one after another, each with its own guards; it ends at the first one that is not done, and `done: true` then says that a part is in the project.
  `TRACKS_NEEDED` lists the tracks and a guess.

Steps: `{do: "setup", setup, way, tracks: [ref]}`, `{do: "sound", what: instrument|effect|sample, id, name, fit, track: ref}`, `{do: "sidechain", source: ref, track: ref, strength: strong|light}`,
`{do: "set", what: level_db|pan|width, value, track: ref}`, `{do: "loudness", lufs}` (the Master; the Emphasizer is added when it is missing; at most 12 dB are added, `quieter: {lufs, heard}` in the answer means that it stayed more than 1 dB under the target: raise the mix and press again), `{do: "form", sections: [{name, bars}]}` (markers from bar 1; refused when other
markers are there), `{do: "fade", in, out, track: ref}` (bars; one automation clip over the whole song; saves a new version and loads it, so only for a project in the folder `projects`),
`{do: "curve", of: level|low_pass|high_pass, points: [[place 0..1, value 0..1], ...], repeat: once|beat|bar, bars, at, track: ref}` (`at`: `{before: "Drop"}` or `{from: "Drop"}` = every marker of that name, also "Drop 2"; `{bar: 9}`;
`{here: true}` = the playhead in Song mode, or `bar` of `press`; `{whole: true}` with `bars: 0`; `level` 1 = the level the track has; for the filters a Fruity Free Filter is added and rests open (on the Master in front of the limiter; an effect there that has automation is not moved, and then the filter stands behind it), and it stays there when a later check refuses; one curve of a kind per track),
`{do: "lay", sections: [{name, bars, patterns: ["exact name", "role:kick", "role:rest"]}]}` (lays the patterns by their names, each on its own playlist track; replaces the pattern clips that are there, refuses a playlist
with audio or automation clips), `{do: "save"}`. `lay`, `curve` and `fade` stand last: together they save one new version and load it once, about a minute.
`ref`: `{name: "Kick"}`, `{name: "role:kick"}` (asked at every press: kick, clap, hats, bass, pad, vocal, lead), `{master: true}`, `{free: true}` (sounds), `{made: 0}` (the track filled by that step).
Pressing twice: effects, buses, sidechains, levels and markers that are there already stay as they are; sounds are added again.

## settings

Ordinary settings of this program, only when the user asks. `list`; `set` (`name`, `value`; empty = back to automatic, except for the language): `language` (`en`, `pl`: an open settings window changes within seconds), `FL_EXTRA_PRESET_ROOTS`,
`FL_FACTORY_DATA_ROOT`, `FL_LOOPCLOUD_HOME`, `FL_BRIDGE_MIDI_BACKEND` (these work after the assistant's program is started again). Permissions (Pause, operations turned off, Gopher, Piano Roll keys, FL's window), paths of
programs and network folders: `OWNER_ONLY`, the user changes them in the settings window.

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
{"request": {"action": "verdict", "id": "bass-example-000001", "status": "keep",
             "decided_by": "owner", "roles": ["bass"], "quote": "this bass stays"}}
```

Blind comparison: after `audition` of several sounds of the same role (same test phrase), give their preview WAVs to
`audio_prepare` `ab_pack`. The owner listens to `A.wav`, `B.wav`, …; `key.json` is opened only after the choice, and the verdict
is recorded by `sound_bank` `verdict`.

Trials of loops: `trial` (`plans`: 2 or 3 plans as for `music_run`, up to 60 s each; `reference` as in `plan_check`; `genre`; `several_differences`) renders with FL CLOSED through the real
sounds, levels the loops, mixes their order and writes one file to hear into `projects/_trials/<id>/listen/`. The plans must differ in one thing (the sound of one part, the notes of one part, ...), otherwise
`SEVERAL_DIFFERENCES`; what the user said or an accepted plan contradicts is refused with `NOT_LIKE_THE_REFERENCE` before any render. A failed render is not repeated. `answer` (`trial` + `choice` A, B, C, several of them (`"B, C"`) or none; or `run` +
`verdict` for a loop that was played outside a trial; `words`, `decided_by` = `"owner"`) stores the answer in `projects/_trials/answers.jsonl`; `examples` (`genre`, `limit`) gives the kept loops with their first two bars and the rejected ones.
 Result: `{"ok", "action", "result", "route"}`; a large list
is visibly truncated (`truncated`, `max_chars` as in `samples_find`). Codes: `UNKNOWN_SOUND`, `FL_RUNNING`,
`VERDICT_NEEDS_OWNER`, `VERDICT_NEEDS_QUOTE`, `NO_ROUTE` (audition without FL closed or without the renderer).

## What to do next (all tools)

Every refusal with a known way out carries `next_step`. After wrong arguments the answer also carries `expects`: the right tool, the arguments with ranges
and the `expected_before` keys of that operation. After `outcome: unknown` it always says not to repeat the call.

`fl_save_version` reports a save only when FL's window shows the new file name (`saved_as`). `SAVE_DIALOG_OPEN`: FL opened a Save As window instead;
`SAVE_NOT_SEEN`: the name did not change; `FL_DIALOG_OPEN`: FL waits in a dialog, nothing was sent;
`OPEN_FILE_UNKNOWN`: the open file cannot be told (two FL windows, a project without a file), nothing was sent. The first two have the outcome `unknown` and latch writes.

## Not loading the project again and again

Every real run of `fl_edit_project` ends with a load of the project in FL. So a real run is refused before anything is sent when
- all of it can be changed live: `LIVE_ROUTE_EXISTS`, with the live operations in `live_instead` (levels, filter knobs, mixer volume, pan, EQ, sends, effect mix, insert names);
- this tool loaded the project less than 10 minutes ago: `RELOAD_TOO_SOON`. Collect the changes and send them as one request.

`allow_reload: true` in the request overrides both; use it only when the user wants the load. A dry run says in `reload` whether a load is needed.
`fl_open_project` refuses a file that this server already opened in the present session and that has no unsaved changes (`ALREADY_OPEN`).

## Saving by itself (the owner's choice, page "Saving" of the settings window)

Off until the user turns it on; no tool can change it. One minute after the last applied write the server saves the open project: as a new
version, or the open file itself (like Ctrl+S; needs FL's own copies switched on and a file name in FL's title). Nothing is saved while FL plays
or records, during a latch or a pause, with write mode off, or when another project was opened meanwhile. `fl_state` (`connection`, `project`)
then shows `saved_by_itself` with the time and `file`: after a new version that is the name of the open file. `guide` says which way is on and
warns when FL makes no copies. The same page sets how often FL copies the project, only while FL is closed.

## Live writes (fl_set, fl_patterns, fl_transport, fl_save_version, fl_write_mode, fl_write_ack)

Design: `docs/WRITE-OPERATIONS.md`. The list of operations, required guards, independent read-back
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
the reason for each is in `evidence_reason` (`capabilities`). Piano roll notes are not a
live write: `music_run`.

`fl_set plugin.param_option` (selects an option of a plug-in parameter by scanning `steps` points, default 64):
`param` only as an index (number), `option` (text), `steps` (2-256), plug-in target as for `plugin.param`;
`expected_before` requires `target_fingerprint`, `parameter_name` and `display_text` (current text, checked before
sending with a `plugin.params` read). `verified` = an independent `plugin.params` read shows text equal to the option
(case-insensitive); execution proof as for `plugin.param`. Proven on one two-state
parameter.
The bridge client waits 30 s of idle time by default (hard limit 5x, at most 180 s); for this operation
`FL_BRIDGE_TIMEOUT` >= 120 is recommended. An `unknown` result sets the latch, without retries.

More pattern, swing and marker operations:
- `fl_patterns pattern.clone` `{pattern}` + `expected_before {pattern_count, name of the source}` (both required): one native call
  `patterns.clonePattern(source)` with an explicit index (live trial: the clone is inserted right after the source, default names "Pattern N" depend on position and shift, FL may move the selection to the clone; the receipt gives `selection_changed`); `verified` = an independent `patterns.list`
  shows one more pattern, but does not prove it is a copy: the receipt has `verified_complete: false` and
  `not_independently_checked: ["clone content"]`. An exception after entering the native API is `unknown` with a latch.
- `fl_patterns pattern.move` `{pattern, direction}` + `expected_before {pattern_count, name of the source}` (both required): the script
  moves ONE pattern by one position (`direction` 1 = next number, -1 = previous; proven live on a copy).
  It first sets the selection in the Picker to exactly this pattern (`deselectAll`, `selectPattern`, one idle tick, an undo point), then
  calls `patterns.movePattern(direction)` once. It requires the "All patterns" group to be active in the Picker
  (pattern numbers and `movePattern` follow the active group); otherwise it refuses before any change. The last check and `movePattern` run in ONE call, without
  yielding control: it reads the selection again across the WHOLE domain 1..`patternMax` (not only 1..pattern count), the group must still be "All patterns" and the pattern count
  the same; otherwise the result is unknown with a message that `movePattern` was NOT called. It does not move when the selection cannot be established; a target outside 1..pattern count is rejected before any change. SIDE EFFECT, NOT RESTORED: the Picker selection and the current pattern
  follow the moved pattern (receipt: `previous_selection`, `previous_current_pattern`). The old `destination` argument no longer
  exists. `verified` = an independent `patterns.list` shows two adjacent rows swapped (name, colour, length); when those two
  rows look the same, the order cannot show the move and the result is `null`, never `true`.
- `fl_set channel.swing` `{channel, index_scope: "global", swing}` + optional `expected_before {swing_raw}` and the read
  `fl_state channel_swing`: the swing of one channel through a REC event (`REC_Chan_SwingMix`), native FL unit 0..128
  (`swing` 0..1 is raw / 128, `raw = round(swing * 128)`). The read returns `raw_value`. read and write share one way of determining the event: `REC_Chan_SwingMix` must be 12,
  `REC_InvalidID` must exist, and `channels.getRecEventId(channel, True)` (explicit global index; without `True` FL counts within the displayed channel group and gives "Index out of range") must return a valid base.
  Before writing the script reads the swing of every channel; a channel without a read is allowed only for audio clips and automation clips (types 4 and 5; the result has `channels_without_swing`), for any other the write is refused with no changes. The script refuses without a call when the constants
  `REC_GetValue`, `REC_UpdateValue`, `REC_UpdateControl` do not have the proven values (2, 1, 16). `verified` = a repeated
  `channel_swing` read gives `raw_value == round(swing * 128)` and the bridge reports `other_channels_unchanged` (the swing of the other channels
  did not move; a channel that changed between readable and unreadable after the write also gives `false`); the event and the target value are determined once more in the same call as the write;
  the meaning of the unit relative to the UI is not checked.
- `fl_set general.main_swing` `{swing}` + optional `expected_before {swing_raw}` (bridge command `general.main_shuffle_set`): main
  Channel Rack swing through `REC_MainShuffle`, same unit. `verified` = `fl_state shuffle_rec` gives `raw_value == round(swing * 128)`
  (the bridge additionally compares `channels.getSwing()`: `getter_agrees`).
- Swing reads: `fl_state shuffle` reads `channels.getShuffle()`, and when it is absent (FL 26.1.7), `channels.getSwing()`
  (`observation_basis`); `shuffle_rec` (schema 1.1) returns `raw_value`, `shuffle_normalized` = raw / 128 (`native_max_assumed`: 128,
  not proven as a limit) and `get_swing` from `channels.getSwing()` as a second observation.
- `pattern.move`: rows that look the same cannot be told apart, so `verified` may be `null`. A target out of range is reported as an
  unknown result with a latch.
- `channel.trigger_note` has an activity trace in the bridge result (`activity_before`, `activity_peak`, `activity_rose` from
  `channels.getActivityLevel`, observed inside the handler; live 0.0 -> 0.5). This is not an independent host read: `verified`
  stays `null`.
- `fl_patterns creative.prepare_piano_roll` `{channel, index_scope, pattern, target_fingerprint?}` (no `expected_before`):
  opens the Piano Roll for a channel and pattern (navigation: moves the pattern and channel selection); write mode must be on (stricter than
  the bridge gate); `verified` = `piano_roll_target` shows `channel_indices == [channel]`, `pattern_number` and a visible window.
  Limitation (live proof): works only for channels of the channel group displayed in the Channel Rack; a channel outside it
  is rejected by the handler before any change (`CHANNEL_NOT_IN_DISPLAYED_GROUP`, a refusal: nothing changed, no latch); the same applies to
  `channel.select`. the Piano Roll event goes through `channels.getRecEventId(channel, True)` (explicit global index); re-proven live (channel 4). Show the "All" group in FL (the FL API has no function to change the group).
- `arrangement.add_markers` has an independent read after the write (`fl_state markers`): the number of names
  grew by the number added, names after the write = names before + added (as a multiset: FL may sort markers by time);
  times stay unchecked (`verified_complete: false`, `not_independently_checked: ["time_ticks"]`); the bridge's hard-coded
  `verified=false` is set aside by the rule `bridge_verified_ignored_when` (proof `names_verified`).
- `fl_save_project` `{session_fingerprint, project_flp, confirm_overwrite: true}` (operation `project.save`): always refused. FL does not tell which file is open, so a save could overwrite a different one. Save with `fl_save_version`.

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
restored: a write outside recording changes the live value, not the saved events).

### `master.loudness` (fl_set)

`fl_set("master.loudness", {"slot": 9, "position": 0.42, "target_lufs": -9, "ceiling_dbtp": -1, "seconds": 8, "max_steps": 3,
"max_gain_db": 9, "keep": true}, session_fingerprint, {"target_fingerprint": ...})`

Plays one passage of the open project, records FL's own sound (`audio_prepare listen`), measures LUFS and true peak, moves input and output
gain of the maximizer on the Master, and plays the same passage again (up to `max_steps`, 1-5). Take `target_fingerprint` from `fl_state
mixer_track` with `track: 0`. Choose the loudest passage: only that one is measured. Write mode ON, FL stopped.

- The maximizer must already be on the Master: FL's Emphasizer, Bypass and Level matching off. `fl_edit_project` `mixer_fx_chains` can copy it
  from a donor project, for example FL's own template "Basic with limiter" (copy the file into the workspace first).
- `reached` says whether a pass hit the target within 0.5 LU under the ceiling; `settings_now_reach_target` whether FL is left that way.
  `passes` has every measurement, `undo` the earlier values. `keep: false` = a trial, everything is put back.
- The settings are also put back when the last pass was not the best one; `NO_PASS_UNDER_CEILING` when none was under the ceiling.
  When the way back is not proven, writes are latched (`RESTORE_FAILED`).
- The song position stays at the passage (also after `master.tone`).
- Watch `peak_to_loudness_db`: the more it falls, the more punch is lost. The project is not saved. A measurement is not an audition.
- Takes minutes.

### `master.tone` (fl_set)

`fl_set("master.tone", {"reference": "refs/track.wav", "reference_start_s": 0, "slot": 4, "position": 0.42, "seconds": 8, "max_change_db": 3, "max_steps": 3, "keep": true}, session_fingerprint, {"target_fingerprint": ...})`

Plays one passage of the open project, records FL's own sound (`audio_prepare listen`), compares its loudness-invariant 7-band spectral shape with the same-length slice of a workspace `.wav` reference (`reference`, optional `reference_start_s`), adjusts only the band gains of `Fruity Parametric EQ 2` on the Master (smoothed across adjacent active bands, damped, clamped within `max_change_db` up to 6 dB from the original value, ignoring quiet bands; never moves frequency or width), and plays the same passage again (up to `max_steps`, 1-4). Take `target_fingerprint` from `fl_state mixer_track` with `track: 0`. Write mode ON, FL stopped.

- Placement guard: refuses `EQ_AFTER_MAXIMIZER` when an active maximizer (`Emphasizer`, `Fruity Limiter`, `Maximus`) sits in an earlier Master slot. When no maximizer sits in any later slot, runs with a warning that peaks may rise.
- Which EQ band is moved: the one that acts in the measured band now, by its live frequency and type (low shelf, peaking, high shelf), never by its number. Bands of other types stay as they are, and a measured band without a control is named in `warnings`. With fewer than three usable bands, or a gain that is not readable in dB: `CONTROL_UNREADABLE`.
- Keeps a step only when total band-shape difference shrinks; otherwise restores best (`keep: true`) or original (`keep: false` or no improvement) gains. On error, stop failure, restore failure, or interruption, stops playback, restores each modified band independently, and latches writes whenever recovery is not proven (re-raising interrupts after cleanup).
- Reports before/after difference per band, true peak before/after, and every recording path in `passes`. A measurement is not an audition, and matching a spectral balance does not make a track sound good.
- Takes minutes.

### `song.check` (fl_set)

`fl_set("song.check", {"from_bar": 1, "to_bar": 32, "section_bars": 8, "project_flp": "projects/song.flp"}, session_fingerprint)`

Plays the open project in Song mode (FL stopped, write mode ON), records FL's own sound to disk (up to 10 minutes), stops playback, and puts the song position back. Changes nothing in the project. Takes no `expected_before` (omit or `{}`).

- Sectioning: pass either `project_flp` (the saved file of the project that is OPEN: FL does not tell which file that is, so only the tempo is compared) or explicit `markers: [{time_s, name?}]` (mutually exclusive); otherwise partitions the recording into fixed `section_bars` (default 8) blocks.
- Reports whole-song and per-section integrated LUFS, true peak (dBTP), loudness range (LU), loudest 3 s short-term moment and peak sample moment, clipping count, silent regions/stream gaps, low-end (<120 Hz) mono correlation and mid/side ratio, and named `weak_places` (`CLIPPING`, `TRUE_PEAK_HIGH`, `LOW_END_PHASE`, `SILENCE_OR_GAP`, `LOUDNESS_JUMP`).
- Safety: separate guarded cleanup steps stop playback and restore `song_pos` even on error or `KeyboardInterrupt` (re-raising interrupts after cleanup); latches writes if playback cannot be proven stopped.
- The recorder starts before playback, so the first bar is measured too. While FL plays, the song position is compared with the clock every
  10 s; when it was moved, stopped, or the tempo changes, the result is `PLAYBACK_DISTURBED`. Do not touch FL until it is over.
- `range.timing_uncertainty_s`: how exactly the sections are placed (about 0.02 s, up to 1 s while Windows is locked).
- A measurement is not an audition. Takes as long as the passage.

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
(argv list, no shell, detached, without waiting). Checked live: a running FL
takes over the file. When FL is running, the tool refuses until the live project is clean:
`PROJECT_DIRTY` (`unsaved_changes != 0`; FL would show a save dialog), `TRANSPORT_BUSY` (playing or
recording), `SESSION_CHANGED`, `GUARD_MISSING`, `WRITES_LATCHED`, `PROJECT_STATE_UNKNOWN`. FL closed:
`FL_NOT_RUNNING`, unless `allow_start=true`. `CLIENT_WOULD_CLOSE_FL`: this assistant program ends every program started from it when it
disconnects or crashes, and unsaved work would be lost, so FL is not started; the user opens the project by hand. Other refusals: `FL_EXECUTABLE_NOT_FOUND`, `FLP_INVALID`,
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

## Notes, plug-ins and samples of the open project, one channel alone, mixer inputs

- `fl_set("notes.record", {channel, pattern, notes [{beat, length_beats, key, velocity?}], midi_channel?, allow_nonempty?}, session_fingerprint, expected_before {channel_fingerprint, pattern_name, pattern_length})`: records MIDI notes live into the open project via the bridge MIDI pass-through output. The first note must be at beat 0: FL waits for it ("wait for input to start playing") and the take starts exactly at the pattern start. Refuses slow bridges (`> 2.5 s`), non-empty patterns (unless `allow_nonempty=true`), and stale identities. Always sends Note Off for active notes and restores `recording`/`playing`/`wait_for_input`/`precount`/`loop_mode`. Always returns `verified: null`; verify with `fl_save_version` + `flp notes`.
- `fl_set("plugin.add", {preset, track}, session_fingerprint, {track_name})` puts an effect or an instrument into the open project without loading it again (about 4 s). Write mode ON, FL stopped.
  - `preset` is an `id` from `presets` (`list` with `plugin`, `kind`, `source`): a preset with its sound, or the plug-in with its defaults (`user_database/Installed/...`). FL's own plug-ins, VST2, VST3 and CLAP; a VST or CLAP plug-in that is not installed is refused.
  - An effect goes into the next free slot of the mixer track `track` (0 = Master). An instrument makes a new channel, named after the preset file and routed to `track`; it has no notes yet (`notes.edit`, `notes.record`, `fl_edit_project`).
  - The answer gives the slot, or the channel with its `channel_fingerprint`, read back from FL. `project.undo` takes an effect away; FL's undo does **not** take a new channel away, the user deletes it in FL.
  - A plug-in may open its own window (licence, sign-in): that is for the user. The preset's sound is not judged.
- `fl_set("sample.add", {sample, track, name?, fit?, source_bpm?, key?, source_key?, semitones?, keep?}, session_fingerprint, {track_name})` puts a WAV into the open project as a new Sampler channel, routed to the mixer track, without loading the project again (about 4 s). `sample` is a path in the workspace, `%FLStudioFactoryData%\...` or in the allowed sample folders (`FL_EXTRA_SAMPLE_ROOTS`). The channel's name, type and routing are read back; the sample path itself is visible only in a saved file. FL's undo does not take the channel away.
  - `sample: "loopcloud:<id>"` takes a sample of the Loopcloud catalogue by the id from `samples_find`; it must be downloaded.
  - `fit: true` makes a copy that has the project's tempo, unless the sample already fits (read from FL; the source tempo from the catalogue, else `source_bpm`). `key: "F minor"` moves it to that key by the shortest way (source key from the catalogue, else `source_key`), or give `semitones`. A relative key (A minor for C major) needs no move. `keep`: `attacks` (drums) or `chords`; one-shots keep their length. The original file stays as it is, the copy goes to `projects/_prepared/`; `fit` in the answer says what was changed and how many beats the copy has. Needs FFmpeg for the tempo. The catalogue's tempo and key are its own claim: listen.
- `fl_set("sidechain.add", {source, track, strength?}, session_fingerprint, {source_name, track_name})` lets one mixer track duck under another in the open project, e.g. the bass (`track`) under the kick (`source`): sends the source to the track and sets that send to level 0 (its sound is not heard there; if the level cannot be set, the answer is `unknown` and tells you to switch the send off) and puts a Fruity Limiter compressor, keyed by that send, into the track's next free slot. `strength`: `strong` (default) or `light`; fine tuning with `plugin.param_display` (Comp threshold, Comp ratio, Comp release time). Refused when the source already sends its sound to the track (`SEND_EXISTS`). A stem of the track alone (`project_render` with `stems`) keeps the ducking.
- `fl_set("playlist.clips", {action, project_flp, ...}, session_fingerprint)`: pattern clips on the Playlist of the open project, nothing is loaded again. Bars count from 1. `project_flp` is the open file without unsaved changes; the result is read back from a new saved version (`project_flp` in the answer, `before_flp` is the old one). Write mode ON, FL stopped. Needs the current bridge script in FL.
  - `action: "add"`, `{pattern, bar, times?, bars?}`: FL records one very quiet note and makes a clip on a track it chooses; the note is undone. `times` clips, one every `bars` bars (`bars` is needed when `times` is above 1). Only where the pattern plays nowhere before that bar, and at the latest right after the last clip of the song. Works with FL in the background.
  - `action: "copy"`, `{bar, bars, to_bar, times?}`: every clip in these bars again from `to_bar`, on the same tracks; the places there must be free, and the first clip must begin at a bar line (else the call is refused). `action: "clear"`, `{bar, bars}`: takes the clips of these bars away, under the same rule. `whole: true` also takes clips that reach over the edge.
  - FL obeys copy and clear only while its window is in front and the screen is not locked; otherwise `FL_NOT_IN_FRONT`. Refused before the first step, nothing is changed; if FL loses the front in the middle, the answer can be `outcome: "unknown"`: look at the Playlist, then clear the latch. The owner can allow the server to bring FL to the front for these two actions; it then tries to put the previous window back: `python scripts/fl_front_switch.py on` (off by default). It does not do so while the user is typing or moving the mouse, and Windows may refuse; then the answer is `FL_NOT_IN_FRONT` as well. FL's undo takes copy and clear back, a clip made by `add` is taken away with `clear`.
- `fl_set("notes.edit", {channel, pattern, add? [{key, beat, length_beats, velocity? 1..127, pan? 0..127, slide?, muted?}], change? [{key, beat, all?, set {key, beat, length_beats, velocity, pan, slide, muted}}], delete? [{key, beat, all?}], clear?, dry_run? (default true)}, session_fingerprint, expected_before {channel_fingerprint, notes_digest})`: reads and edits notes of the open project in place, nothing is loaded again. First call with `dry_run: true` (needs only `channel_fingerprint`): returns the notes and `notes_digest`. Then `dry_run: false` with that digest and write mode on. A changed note keeps every property that was not named. The result is read back from FL (`verified: true`); a difference latches. FL is stopped, Windows only.
  - It runs a Piano Roll script of its own, `zz MCP notes`: each call starts it from the Tools menu of the Piano Roll (the menu shows for a moment), the runs right after it use Ctrl+Alt+Y. Everything goes to FL's window only: the mouse does not move and no window comes to the front. **Off by default**: the owner turns it on with `python scripts/piano_roll_switch.py on` (`off` to take it back).
  - FL reads the list of scripts when it starts, so start FL again after the switch is turned on for the first time.
  - Before the script is started, the marked row of the menu is checked. If it is not the expected one, or another script may stand after `zz MCP notes` in the list, the menu is closed (the message says so if it stayed open: press Esc in FL), nothing runs and the call returns `MENU_NOT_USED`: use `fl_edit_project` then. FL's undo takes an edit back.
- `fl_set("channel.listen", {channel, position 0..1, seconds? 4..30}, session_fingerprint, expected_before {channel_fingerprint})`: hears one channel alone. Solos it, plays from `position`, records and measures FL's own sound (a new WAV in `projects/_prepared/`), stops and puts every mute back. The channel is heard through its mixer insert and the Master. FL must be stopped and no channel soloed; `silent: true` means nothing was heard there. The song position stays at the passage. A measurement is not an audition.
- `fl_state("mixer_inputs")`: reads FL 26.2+ mixer FX slot count (`mixer.getSlotCount`, both signatures supported, fallback `10`) and audio input ports (`getInputCount`/`getInputName`).
- `pattern.clear` is in the bridge script but not offered: FL opens a "Confirm" window and waits for a click. Use `fl_edit_project clear_patterns`.

## Mixer track switches and EQ width

Four `fl_set` operations for one insert. `expected_before` = `{value, mixer_target}` like the other mixer operations (`value` is `true`/`false` for
the switches); the Master needs `allow_master: true`. The value is set, never toggled: sending the same value again changes nothing. Each is
read back. `mixer.slots_enabled` switches all effects of the insert off and on again, for an A/B comparison.
Proven on a running FL Studio 26.2.3; an older FL without these functions refuses.

| Operation | Bridge command | FL Studio API setter (exact signature) | Read-back getter (`mixer.track` field) | Arguments |
|---|---|---|---|---|
| `mixer.eq_bandwidth` | `mixer.set_eq_bandwidth` | `mixer.setEqBandwidth(index, band, value)` (API 35+, `0.0..1.0`) | `mixer.getEqBandwidth(index, band)` (`eq.bands[band=@band].bandwidth`) | `track`, `band` (`0..band_count-1`), `bandwidth` (`0.0..1.0`), `allow_master?` |
| `mixer.polarity` | `mixer.set_polarity` | `mixer.revTrackPolarity(index, value)` (`1` or `0`, never `-1` toggle) | `mixer.isTrackRevPolarity(index)` (`polarity_reversed`) | `track`, `reversed` (`bool`), `allow_master?` |
| `mixer.swap_channels` | `mixer.set_swap_channels` | `mixer.swapTrackChannels(index, value)` (`1` or `0`, never `-1` toggle) | `mixer.isTrackSwapChannels(index)` (`channels_swapped`) | `track`, `swapped` (`bool`), `allow_master?` |
| `mixer.slots_enabled` | `mixer.set_slots_enabled` | `mixer.enableTrackSlots(index, value)` (`1` or `0`, never `-1` toggle) | `mixer.isTrackSlotsEnabled(index)` (`slots_enabled`) | `track`, `enabled` (`bool`), `allow_master?` |

`mixer.enableTrack` is deliberately omitted: the FL Studio Python API stubs document it as functionally equivalent to `muteTrack` (`isTrackEnabled(i)` is `not isTrackMuted(i)`), which is already exposed as `mixer.mute`.

## Channel knobs

- `fl_state channel_knobs {"channel": <global index>, "index_scope": "global"}`: raw values of one channel: `fcut` (filter cutoff, 0..256, 256 fully
  open), `fres` (resonance), `ftype`, the level offsets `ofs_*`, and `vol` (12800 = 1.0), `pan` (6400 = middle), `pitch` (cents).
- `fl_set channel.knob {"channel", "index_scope": "global", "knob": "fcut" | "fres", "raw_value": 0..256}` with `expected_before`
  `{"raw_value", "channel_fingerprint"}`. Sent once, read back separately, the other channels are compared. FL itself does not limit the value,
  so anything above 256 is refused here.

## Views, playlist range and played notes

Small live controls with the usual guards (`capabilities(operation=...)` shows arguments and `expected_before`). None of them needs a new load of the project.

| Operation | Tool | What it does |
|---|---|---|
| `playlist.select_range` | `fl_transport` | selects `start_tick`..`end_tick` in the Playlist; Song mode then plays that part in a loop. One bar of 4/4 = 4 x PPQ ticks. `expected_before {selection_start, selection_end}` = `second_raw_start` / `second_raw_end` of `fl_state selection` (-1 = nothing selected) |
| `pattern.capture_played` | `fl_patterns` | writes the notes played in the last `seconds` into the current, EMPTY pattern (stop FL first; select the pattern with `pattern.select`). `notes_written` says whether there was anything. Notes of a song that was playing are in it too |
| `ui.scroll_playlist` | `fl_set` | brings a `bar` and/or a `track` into view. Bars are counted in the project's own meter, so after a meter change the number on the ruler differs |
| `channel.show_settings`, `channel.show_editor` | `fl_set` | opens or closes the settings window or the plug-in window of a channel |
| `ui.window`, `ui.hide_window`, `ui.zoom`, `ui.snap_mode` | `fl_set` | main windows, zoom of the focused window, snap |
| `playlist.mute_lock`, `playlist.select_tool`, `pattern.duplicate_data`, `channel.quick_quantize` | `fl_patterns` | mute lock of a track, mouse tool, double a pattern's content, quantize the notes of a channel in the current pattern |
| `mixer.enabled`, `mixer.slot_color`, `mixer.track_input`, `channel.rec_param` | `fl_set` | insert on/off, colour of an effect slot, recording input of an insert (FL also arms the track), sampler times as raw values (`stretch_time` only on a channel with a sample: FL ignores it on a synth and the answer is `verified: false`) |
| `project.time_signature_denominator`, `transport.playback_speed` | `fl_transport` | 2, 4, 8 or 16; playback speed 0.25..4 |

Notes sounding right now: `fl_state channel_live {channel, index_scope: "global", note_feedback: true}`, then read again while FL plays. Notes that began before the first read are not
reported, and a read takes about half a second, so short notes are missed: use it to see WHAT a channel plays, not to write notes down.

## fl_edit_project

Notes and playlist clips in the OPEN project without the Piano Roll shortcut: `fl_edit_project(request, session_fingerprint)`.
Design and rules: `docs/EDIT-LOOP.md`. Registry `fl.project.edit_notes`, route `midi+files+process` /
`native_test` (requires `fl_running`, `bridge_importable`, `fl_executable_found`). One full live loop.

`request`: `project_flp` (workspace path of the file currently open in FL), `patterns`
`[{id, channel_name (exact channel name from FL), notes [{start_beats, length_beats, key, velocity?}] | midi {path, track?, midi_channel?},
transpose? (-48..48), replace_pattern? (existing number), name? (written as event 193), channel_only? (with replace_pattern: keep other channels' notes byte-for-byte)}]`, `clips`
`[{pattern (id from the list or an existing number), track, bar_start, bars}]` (at least one), `replace_playlist`
(default false: existing clips stay), `dry_run` (default TRUE). Notes and clips are validated by the builder
(`flp.build`, schema 1.3; whole ticks). An unknown channel name: `CHANNEL_NOT_FOUND` with the list of names.

Further changes (all optional; with any of them `patterns` and `clips` may be left out):

| Field | Entries |
|---|---|
| `clear_patterns` | `{pattern, expected_name, expected_note_count, channel?, expected_channel_name?, remove_automation?}`: empty notes of a pattern (all channels or one channel, keeping other channels byte-for-byte), keeping pattern number, name (`193`) and playlist clips (`233`); guarded by `expected_name` and `expected_note_count`; a whole-pattern clear refuses recorded automation (`223`) unless `remove_automation: true`, clearing one channel leaves it untouched; refuses duplicate `(pattern, channel)`, mixing whole-pattern and single-channel clears on the same pattern, and overlapping `delete_patterns`, `replace_pattern` or `delete_channels`. FL itself leaves an emptied pattern without a name out of the next file it saves (its clips stay, and `replace_pattern` with that number fills it again); without clips the number becomes free |
| `delete_patterns` | `{pattern, expected_name, remove_clips?, remove_automation?}`: delete patterns without renumbering (FL allows gaps; final live check checks exact `pattern_count`) |
| `delete_channels` | `{channel, expected_name, remove_notes?, remove_clips?, remove_automation?, remove_from_layer?}`: delete channels and renumber survivors `0..M-1` (`64`, `94`, `224`, `233`, `227`, `216`, `223`); refuses deleting a Layer channel itself (`type 3`), `event 94` on non-Layer channels or with length != 2, out-of-range/self Layer child refs, deleting a child of a surviving Layer unless `remove_from_layer: true`, `227` with `src_id != 0`, `238` Instrument Track links (or non-70B `238`), channel-targeted `226` remote links, and combining with channel-index edits or `channel_groups` in one call; renumbers surviving Layer `event 94` `<H` children and runs mandatory round-trip post-check |
| `channel_groups` | `{action: "add"\|"rename"\|"assign", ...}`: edit channel groups (events `231` UTF-16LE names, `145` per-channel index; `146` active filter untouched). `add`: `{action: "add", name}` (appends after last `231`, keeping all existing `145`/`146` indices intact; UI sort order on FL load is unverified); `rename`: `{action: "rename", group, expected_group_name, new_name}`; `assign`: `{action: "assign", channel, expected_channel_name, group, expected_group_name}`. No `delete` action. Refuses reserved built-in names (`All`, `Unsorted`, `Audio`, `Automation`, case-insensitive) as source or target, duplicate names, missing/non-UTF-16LE/non-contiguous `231`, missing/OOB `145`/`146`, stale names, and combining with `delete_channels` |
| `layer_create` | `{name, donor_flp, donor_channel, expected_donor_channel_name, donor_sha256?, group?, expected_group_name?, children?, expected_child_names?}`: create a new Layer channel (`type 3`) by cloning a donor Layer channel from a workspace `.flp`. Strips all donor `event 94` child references (never carries over donor indices), maps `event 145` to the explicit `group` (`group` and `expected_group_name` required together) or to the target project's matching group name / `Unsorted` (to assign a group created by `channel_groups` in the same call, use `channel_groups` `assign`). Writes only the requested target `children` (`event 94 <H`). Refuses non-Layer/disabled donors, missing/duplicate/self children, name clashes, stray `event 94`, and combining with `delete_channels`. Tried in FL. |
| `layer_children` | `{action: "add"\|"remove"\|"set", channel, expected_name, children, expected_children?, expected_child_names?}`: add, remove, or replace `event 94` child references on an existing (or newly created) Layer channel. Refuses non-Layer targets, stale `expected_name`/`expected_children`/`expected_child_names`, missing children, duplicates, empty `children` for `add`/`remove`, adding an existing child, removing a non-child, self-references, direct or transitive Layer cycles, stray `event 94`, and combining with `delete_channels`. A Layer inside a Layer is refused: FL drops it when it saves. |
| `tempo_bpm` | 10..522: a new project tempo together with other changes (alone: `fl_transport transport.tempo`). Clips made with `source_bpm`, patterns and automation follow; a clip at its own speed keeps its seconds and gets longer or shorter in bars. Refused when the project automates its tempo |
| `audio_clips` | `{name, sample, mixer_insert?, source_bpm?, pitch_semitones?, stretch_mode?, places: [{track, bar_start, bars, source_start_s?}]}`: a WAV as a new audio clip channel, placed on one or more playlist places. Works in a project without any audio clip. With `source_bpm` (the tempo of the recording) FL stretches it to the project tempo and it follows later tempo changes; `pitch_semitones` -24..24; `stretch_mode` `auto` (default), `e3_generic`, `e3_mono`, `resample` (pitch moves with the speed, so without `pitch_semitones`). Any of the three fields makes the clip follow the tempo; without `source_bpm` the recording counts as made at the project tempo. Limits: `source_bpm` 10-999, speed 0.25-4 times, projects with 96 PPQ. A fragment longer than the sample is refused (`SOURCE_OUT_OF_RANGE`). Occupied or disabled tracks are refused |
| `channel_levels` | `{channel_name, level}`: generator channel, `level` 0.1-4.0 multiplies the current volume |
| `channel_params` | `{channel, expected_channel_name, expected_before, filter_cutoff_raw?, filter_resonance_raw?}`: raw event `219` filter cutoff (`@12`, `0..256`) and resonance (`@16`, `0..256`), guarded by `expected_before` and `216`/`223`/`226`/`227` automation checks (all other bytes unchanged; refuses type-5 channels and combining with `delete_channels`, `channel_filter_cutoff` clip, or `channel_filter_resonance` clip on the same channel) |
| `channel_envelopes` | `{channel, expected_channel_name, expected_before, envelope?, enabled?, predelay?, attack?, hold?, decay?, sustain?, release?, amount?, lfo_predelay?, lfo_attack?, lfo_amount?, lfo_speed?, lfo_shape?, attack_tension?, decay_tension?, release_tension?}`: sampler channel envelope/LFO (event `218`; `envelope`: `volume` (default, slot 1), `pan` (slot 0), `cutoff` (slot 2), `resonance` (slot 3), `pitch` (slot 4); one channel may appear once per envelope; `pan` takes only the `lfo_` fields, its envelope part was silent in FL renders; `cutoff`, `resonance` and `pitch` envelopes do nothing without `enabled`; `cutoff` `amount` 1 = 2 of the knob's 256 units). Limits and sources: `enabled` bool (`-1`/`0`, FL-saved & FL 26.2.3), time fields (`predelay`, `attack`, `hold`, `decay`, `release`, `lfo_predelay`, `lfo_attack`, `lfo_speed`) `100..65536` (FL-saved min 100; shared curve `0.064 * 1000^(raw/65536) - 0.0587` s measured in FL 26.2.3), `sustain` `0..128` (measured `raw/128`), `amount` and `lfo_amount` `-128..128` (measured in FL 26.2.3), `lfo_shape` `0..2` (measured `0` sine, `1` triangle, `2` square), tensions (`attack_tension`, `decay_tension`, `release_tension`) `-101..100` (attack measured `-100..100`, `-101` in FL-saved volume `release_tension`). Current values: `flp inspect` (`envelopes_raw`, plus `channel_envelope_defaults`, or `include_envelopes: true`). Refuses other channel types, automation of an unknown control of the channel, and `delete_channels` |
| `mixer_levels` | `{insert, expected_insert_name, level}`: same multiplier; never the master |
| `mixer_slots` | `{insert, expected_insert_name, slot, expected_plugin, mix_raw (0-12800), allow_master?}`: set FX slot mix on an occupied slot (refuses automated slot mix and unrecognized automation clips; no `enabled` field) |
| `mixer_params` | `{insert, expected_insert_name, expected_before, volume_raw?, pan_raw?, stereo_separation_raw?, polarity?, swap_channels?, slots_enabled?, eq?, allow_master?}`: raw insert volume (`0..16000`), signed pan (`-6400..6400`), stereo separation (`-64..64`), event `236` second `u32` switches (`polarity` bit `0`, `swap_channels` bit `1`, `slots_enabled` bit `2`; all other bits preserved verbatim; refuses events shorter than 8 bytes), and/or 3-band `eq` (`low`/`mid`/`high`: `gain_raw` `-1800..1800`, `freq_raw` `0..65536`, `width_raw` `0..65536`, live-calibrated `raw = value * 65536`), guarded by nested `expected_before` and automation checks |
| `mixer_sends` | `{insert, to_insert, expected_insert_name, expected_to_insert_name, enabled, expected_before, level_raw? (0-16000)}`: enable, adjust or disable sends (`235` + `225` `b5=0x20`; default `12800` omits the `b5=0x20` record); refuses Master source, self-sends, direct/indirect routing cycles, automated sends and unrecognized automation clips |
| `mixer_fx_chains` | `{donor_flp, donor_insert, expected_donor_insert_name, target_insert, expected_target_insert_name, donor_sha256?, allow_master?, replace_chain?, copy_eq?, copy_stereo_separation?, allow_wrappers?}`: copy one insert's FX chain (and its slot enabled/mix records) from a donor FLP; `allow_wrappers` defaults to `false` (when `true`, requires same machine event `200` and locally installed plugin binary, returning zero filesystem paths); refuses cross-major-version donors, Master without `allow_master`, occupied targets without `replace_chain`, empty donors, non-empty slots missing event `201`, unknown slot event IDs, unrecognized automation clips, and targets with `216`/`223`/`227` automation on copied controls (FX slots, plus EQ/`stereo_separation` when those flags are set); reports `donor_automation_excluded`; never copies event `235`, sends or automation |
| `automation_clips` | `{channel, expected_name, points: [{beat, value, tension?, shape?}]}`: replaces all points of an existing automation clip. `beat` counts from the clip start (first point 0), `value` 0..1, `shape` `curve` (default) or `hold`, the way TO that point. `flp inspect` lists the present points. A clip that is not on the playlist gives a warning: FL will not play it. |
| `new_automation_clips` | `{name, target, points, track, bar_start, bars, allow_master?, donor_flp + donor_channel + expected_donor_channel_name + donor_sha256?}` (without the donor fields a plain clip is used): creates a new type-5 automation clip channel cloned from a donor FLP, binds it with event `227` (`flags=0, src_id=0, u12=8, u16=469`) to `target` (`mixer_volume`, `mixer_pan`, `mixer_slot_mix`, `mixer_fx_param` `0..4095`, channel targets `channel_volume`, `channel_pan`, `channel_pitch`, `channel_filter_cutoff`, `channel_filter_resonance` with `{kind, channel, expected_channel_name}` and `control_id = (channel << 16) \| offset` using offsets `0`, `1`, `4`, `2`, `3`, or `channel_plugin_param` with `{kind, channel, expected_channel_name, expected_plugin, param_index}` for `0..4095` encoded as `(channel << 16) \| (0x8000 + param_index)`), and places one playlist clip (`start_offset=0.0`, `end_offset` in beats). For channel targets: volume 0..1 is the knob, pan 0 left / 1 right, cutoff 0 closed / 1 open; pitch 0.5 no change and 1/96 per semitone. Refuses already automated/linked controls (`216`/`223`/`226`/`227`), missing/mismatched or type-5 automation-clip channels, unknown targets, Master without `allow_master`, disabled tracks, occupied track ranges, and combining with `delete_channels`. Parameters of plug-ins by other makers work too: `expected_plugin` is the plug-in's own name (`Surge XT`), never `Fruity Wrapper`; compare `param_index` with `fl_state plugin_params` first, a number that does not exist does nothing. |
| `markers` | `{action: "add"\|"rename"\|"move"\|"delete", bar \| ticks, name \| (expected_name, new_name?) \| (expected_name, new_bar \| new_ticks)}` or `{action: "add_time_signature", bar \| ticks, numerator, denominator}` (`bar` always counts in the project's own meter; behind a meter change give `ticks`): offline arrangement markers in single-arrangement projects (strictly between events `233` and `238`). Only `normal` (type `0`) markers are editable; names must be trimmed, `1..64` characters, with no NUL, control chars, or UTF-16 surrogates. Reports `read_only_marker_types`: `marker_loop`, `skip`, `pause`, `loop`, `start`, `pattern_length`, `time_signature`, `pattern_loop` — all non-`normal` markers stay read-only and byte-identical. Refuses multi-arrangement files, pattern-block `148` confusion, collisions, and missing/mismatched markers. |
| `mixer_inputs` | `{insert, expected_insert_name, expected_input, record_input}`: the audio input an insert records from (event `154`; `-1` = none, `0` = the first). Alone it goes live with `mixer.track_input`, which also arms the insert; the file does not arm it |
| `playlist_tracks` | `{track, expected_name, new_name?, color?, icon?, height?, enabled?, grouped?, mute_locked?}`: look and state of a playlist track. `color` `#RRGGBB`, `height` 0.25..4 (1 = normal), `grouped` joins it to the track above, `expected_name` is `""` for an unnamed track. Name, color, mute and lock alone go live with `fl_patterns` |
| `mixer_names` | `{insert, expected_insert_name, new_name}`: name an insert (event `204`; not the Master, 1..64 characters). Applied last: every other entry of the request uses the names from before the edit |
| `mix_setup` | `{kind, inserts: [{insert, expected_insert_name, level_raw?}], bus?, name?}`: ready-made setups with FL's own effects, spelled out into `mixer_fx_chains`, `mixer_sends` and `mixer_names`. `drum_bus`, `vocal_bus`, `music_bus`, `bass_bus`: a free insert (chosen automatically, or `bus`) becomes the bus and the inserts go to it instead of the Master. `reverb_send`, `delay_send`: a free insert becomes the return; the inserts keep their route and send `level_raw` (default 5120). `vocal_chain`, `bass_chain`, `kick_chain`, `lead_chain`: effects straight on inserts that have none (existing effects are never replaced). The receipt's `mix_setup` lists the inserts and effects used. Starting settings, not a finished mix: the compressor threshold depends on the level of the sound |
| `mixer_fx_slots` | `{action: "remove"|"move"|"add", ...}`: single-slot FX edits; `add` to a slot above the insert's count gives the insert more slots (up to 25, FL 26.2 files), otherwise the count stays (`remove`: `insert, expected_insert_name, slot, expected_plugin, allow_master?`; `move`: `insert, expected_insert_name, from_slot, to_slot, expected_plugin, swap?, expected_to_plugin?, allow_master?`; `add`: `donor_flp, donor_insert, expected_donor_insert_name, donor_slot, expected_donor_plugin, target_insert, expected_target_insert_name, target_slot, donor_sha256?, allow_master?, replace_slot?, expected_target_plugin?, allow_wrappers?}`); guarded by event `216`/`223`/`227` automation checks and event `225` enabled/mix transfer |
| `channel_samples` | `{channel_name, sample}`: sampler channel; WAV inside the workspace or the FL factory data (FL's own compressed samples too) |
| `channel_sampler` | `{channel_name, reverse?, normalize?, remove_dc?, invert_phase?, swap_stereo?, start?, length?, stretch_beats?, stretch_ratio?, stretch_mode?, pitch_semitones?, loop?, loop_ping_pong?, mono?, portamento?, slide_time?}`: sampler settings; the last three also on plug-in channels. `loop`: `"off"`, `"file"` (the loop written in the WAV) or `{start, end}` in frames of the sample file: that part repeats while the note is held |
| `channel_presets` | `{channel_name, preset}`: another preset of the same plug-in on an existing channel; only its state changes |
| `instruments` | `{name, preset, mixer_insert?}`: a new channel with a synth preset, `preset` being an id from the `presets` tool or a workspace `.fst` path (it needs a saved state; a wrapped plug-in must be installed). Or `{name, donor_flp, donor_channel, expected_donor_channel_name, donor_sha256?, mixer_insert?}`: new channel cloned from a donor FLP; `patterns` may play it by `name`; insert effects are not copied |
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
nothing may differ outside the requested patterns and clips, including events other than `65`/`224`; with levels, samples, instruments, mixer FX chains or automation the comparison is against the saved version with exactly those changes applied); (d)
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
or a disabled send button, gives `not_executed` (the draft may stay in the field). A panel that is not pinned slides away when the
question is written; `ask` and `reply` then open it again (Alt+F1, only when closed, under the mutation lock), the button is pressed once, and
`panel_opened_again` says so. Route:
`gopher` / `native_test` for `status`, `ask`, `reply`, `approve`, `open_panel` (live), `deny`, `new_chat`, `resolve`; requires `fl_running` and `gopher_backend_available` (Windows, PowerShell, the script).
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

`approve` presses the button only through InvokePattern (no focus, keys or mouse)
and only when: (1) `state/gopher/policy.json` has `"auto_approve": true` (set by the owner with the script
`scripts/gopher_policy.py on|off|status`; no file = off, `APPROVAL_NOT_PERMITTED`); (2) the write latch is
released (`WRITES_LATCHED`); (3) the prompt text is on the list `fl_studio/data/gopher_prompts.json`
(`UNKNOWN_PROMPT`, initially "Allow review of project state?"); (4) the recorded request is in the state
`awaiting_approval` and has the same `request_id` (`NOT_AWAITING_APPROVAL`, `REQUEST_MISMATCH`); (5) the panel shows our whole
message before the prompt (`MESSAGE_NOT_VISIBLE`); (6) the visible prompt equals `expected_prompt` after trimming
(`PROMPT_MISMATCH`) and no other text stands below it (`TEXT_AFTER_PROMPT`); (7) the Gopher document has exactly one enabled button of type Button with the accessibility name
Approve / Allow or their Polish equivalents (case-insensitive; `NO_MATCHING_BUTTON`, `AMBIGUOUS_BUTTON`,
`INVOKE_PATTERN_UNAVAILABLE`). It runs under the shared mutation lock (`BUSY`), every attempt that reached the script
goes to `state/write-log.jsonl` (`kind: gopher_approval`: request_id, prompt, button, result). After the click the panel is
read again, the result is the new `status` with `answer_lines`; `unknown` sets the write latch (`latch_id`).
`deny` (buttons Deny / Reject or the Polish equivalent) has the same matching rules, but no policy, no prompt list and no
latch. With a non-matching button name the script clicks nothing and returns `enabled_buttons` and
`same_name_elements` (control type). `set_approval_policy` is not an MCP tool.
`open_panel`: FL 2026 does not remember an open Gopher panel, and its API and toolbar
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
| `inspect` | path, optional `include_mixer` (bool, default false), optional `include_envelopes` (bool, default false); result: version, tempo, PPQ, `channel_groups` (`supported`, `groups` with counts, `active_group`, `active_group_name`), channels (index, name, type, sample, mixer_insert, `group_index`/`group_name` when valid, `layer_children` for Layer type `3`, `filter_cutoff_raw`, `filter_resonance_raw` for channel types 0/2/4; for sampler channels `envelopes_raw` holds only non-default envelopes unless `include_envelopes: true`, with `channel_envelope_defaults` at top level when omitted), patterns with note counts, playlist clips (total and per track), `markers` (ticks, time_s, bar, name, type; unknown types as raw int), and with `include_mixer: true` adds `mixer` (inserts with `*_raw` params, sends, FX slot metadata without wrapper paths, `skipped_default_inserts`; legacy `0x2000` layout reports `supported: false` instead of guessing) |
| `notes` | path; filters pattern, channel, from_beat, to_beat (by note start, end exclusive), key_min, key_max; offset, limit (default 200, max 5000; follow `next_offset`); read-only. A note also shows `pan`, `pitch_cents`, `release`, `mod_x`, `mod_y`, `color`, `slide`, `porta` and `mute` when they are not normal; `fl_edit_project` takes the same fields. `groups` = (pattern, channel, channel_name, notes `{start_beats, length_beats, key, velocity 1-127}`), the note shape of `build` `new_patterns` and `fl_edit_project` (beats of the time-signature denominator). A note with `writable_back: false` (key 128-131 or velocity 0; counted in `notes_not_writable_back`) keeps the file values and cannot be built: do not replace its pattern without deciding what to do with it. Writing back: `replace_pattern` replaces the pattern's whole score, all channels (see `patterns[].channels`), and resets pan, slide and other note properties (`notes_with_other_properties` counts the selected notes on all pages that have them); velocity may differ by one file step. If `max_chars` cut the reply (`truncated`), lower `limit` or raise `max_chars` before writing back |
| `verify` | expected_flp, actual_flp, expected_sha256, actual_sha256, require_opaque_equal, ignore_elapsed_time (both default to the strict choice); `verified` at the top level, full comparison in `result`; `differences.changed_channels` names each channel that was added, removed or changed (and whether its plug-in state differs). Compares the saved semantics, not the render or musical quality. Always, even without `require_opaque_equal`, it also checks the decoded `channel_levels` (channel volume, raw 0-12800), `mixer_levels` (insert volume) and `channel_samples` (sampler sample paths); a difference gives `mismatch` and a readable list `differences.level_changes` (channel/insert, name, before, after). `require_opaque_equal` still watches the rest at byte level |
| `build` | plan (arrangement plan 1.3; an `automation` field without `pattern` requires `automation_lane: {bars, track?, name?}`, `docs/MUSIC-PLAN-1.0.md`; without `track` the first free unnamed track is taken, a track with clips in these bars is refused, and a named track is renamed only when `name` is given; `template_flp` and `output_flp` inside the workspace), dry_run (default true; `status: validated`); `dry_run: false` writes a NEW file (`status: built`), never overwrites (`OUTPUT_EXISTS`) |
| `scan_template` | flp; read-only: a draft MusicPlan template descriptor (`descriptor`) and a report (`report`: channels, patterns, roles with the reason `why`, `blockers`, `usable`); writes nothing |
| `list_donor_channels` | flp; read-only: the generator channels (sampler, plug-in) of this FLP that can be cloned as a plan's `donor_channels` or MusicPlan 1.3 `instruments`: index, name, type, plugin, sample (+ existence), insert, volume_raw, `usable` with the reason (trial clone on a copy), the file's `sha256` for reference. |
| `starter_template` | id, bpm (default 128), sounds (optional `{role: preset id, or .wav path for a drum}`); a first project and its template for a user without one: `templates/<id>.flp` and `templates/<id>.template.json` with kick, clap, hat, open-hat, bass, stabs, pad and lead, and the layers snare, perc, sub, bass-2, arp and keys for which `sounds` gives a sound, made from the factory samples and FL's own plug-ins of this computer, with ready mixer chains. Never overwrites. The plug-in Harmless must belong to the user's edition of FL, else give others in `sounds` |
| `save_template` | flp, id (`[a-z0-9][a-z0-9-]*`, up to 40 characters), roles (optional overrides: role -> channel index, a full role object or null); writes `templates/<id>.template.json` only after a dry-run build of a small plan per role; never overwrites (`DESCRIPTOR_EXISTS`); a bad or missing `id` gives `INVALID_TEMPLATE_ID` (with `path: args.id`); errors `INVALID_TEMPLATE_ID`, `TEMPLATE_BLOCKED`, `DESCRIPTOR_INVALID`, `DRY_RUN_REJECTED`. Description: `docs/TEMPLATES.md` |

```json
{"request": {"action": "inspect", "path": "projects/_runs/demo-20261113T080509/mix.flp"}}
```

## midi

Standard MIDI Files (`.mid` / `.midi`) inside the workspace (`PATH_OUTSIDE_WORKSPACE`). Evidence: `native_test`.
A beat here is always a quarter note, as in the MIDI format; `fl_edit_project` notes use the beat of the project meter
(an eighth note in 6/8).

| `action` | Fields |
|---|---|
| `inspect` | path; read-only: SMF format, PPQ, track count, tempo(s), time signatures, key signatures, per-track names/channels/key ranges/note counts, `duration_beats`, `warnings` (for example non-standard running status recovered after a Meta event) |
| `read` | path; optional filters `track`, `midi_channel` (0-15), `from_beat`, `to_beat`; paging `offset`, `limit` (default 200, max 2000; follow `next_offset`); read-only notes `{start_beats, length_beats, key, velocity, track, midi_channel}` |
| `scores` | optional `query` (every word must fit), `offset`, `limit` (default 50, max 200); read-only list of the Piano Roll scores (`.fsc`) that FL installs (chords, arpeggios, scales, grooves) or the user saved: `factory/...`, `user/...` |
| `develop` | a short motif of the user (2 to 48 notes, 1, 2 or 4 bars) as 1 to 8 phrases that differ: give `notes`, `path` (a `.mid`; from a hummed or played WAV take the notes of `audio_analyze transcribe_mono`) or `like` `{id, version}` for more in the direction of a version. Options: `bpm`, `bars` 4, 8 or 16, `key` (else guessed, `key_guessed`), `chords` (else common orders in the key), `beats_per_chord`, `versions`, `forms` (question, climb, fall, mirror, echo, broken_up, stretched, backwards, pushed, sparse). Writes `projects/_motifs/<id>/`: MIDI and bass MIDI of each version, a sound file of each and `all-versions` with a `timeline`; the sound is a built-in sketch, FL is not needed. Nothing here says which version is good |
| `chosen` | the owner's choice after listening: `id`, `keep` and `reject` (version numbers), `words`, `decided_by` `owner`. Ways of developing that were kept come first for the next motif, rejected ones later |
| `write_score` | a new `.fsc` for the Piano Roll (open it there with "Open score"): path in the workspace, `notes` `[{start_beats, length_beats, key, velocity? 0..127, pan? 0..128, fine_pitch? 0..240, release?, mod_x?, mod_y?, midi_channel?, slide?, porta?}]`, `ppq?` (96); never overwrites. Not opened in FL yet |
| `read_score` | path: an id of `scores`, or an `.fsc` in the workspace; `offset`, `limit`; read-only notes `{start_beats, length_beats, key, velocity 0..128, pan 0..128, slide?}`, `keys` (lowest, highest), `length_beats` |
| `write` | path (inside workspace, never overwrites: `OUTPUT_EXISTS`), `notes` (1-16384 `{start_beats, length_beats, key, velocity?, midi_channel?}`), `bpm` (10-522), `ppq` (24-1920), `time_signature` (`[num, den]`), `track_name`, `midi_channel` (0-15); writes Format 0 SMF; two overlapping notes on one key and channel are refused (`OVERLAPPING_NOTES`) |

```json
{"request": {"action": "write", "path": "projects/_midi/chords.mid", "bpm": 132, "notes": [{"start_beats": 0, "length_beats": 4, "key": 60, "velocity": 100}]}}
```

## presets

Read-only scanner for FL Studio `.fst` plugin and preset files (FL native, VST2, VST3). Searches installed user/factory
plugin databases and preset folders plus optional `FL_EXTRA_PRESET_ROOTS` (drive roots and the home directory are ignored).
Preset and plugin names never prove how a preset sounds. Raw binary paths inside wrapper record 55 are never returned.
Evidence: `native_test`.

| `action` | Fields |
|---|---|
| `list` | optional `query`, `plugin`, `kind` (`generator` / `effect`), `format` (`fl_native` / `vst3` / `vst2` / `wrapper` / `unknown`), `source`, `offset`, `limit` (default 50, max 200); returns binary-verified `plugin`, `vendor`, `format`, `has_plugin_state` on every row plus `note` |
| `inspect` | `id` (`<source>/<relative_path>` or a workspace `.fst` path); returns metadata, `wrapper_bytes`, `state_bytes`, `sha256` and `note`; refuses `..` traversal |
| `similar` | `id` as above; optional `plugin`, `source`, `limit` (default 12, max 50): presets of the same kind of sound (bass, pad, lead, kick...), closest words of the name, folder and tags first. `shared` names what they have in common; an empty `shared` means only the kind is the same. When the name does not tell the kind, only the words count. With `plugin` you find a stand-in for a preset of a plug-in the user does not have. Nothing is listened to |

```json
{"request": {"action": "list", "plugin": "Scaler", "limit": 20}}
```

Sounds of Loopcloud Play and kits of Loopcloud Drum that lie on this disk are listed as `loopcloud_play/<name>` and `loopcloud_drum/<name>`
(`source`). `fl_set plugin.add` puts one into the open project as a new channel of the plug-in, already with that sound; `fl_edit_project`
`instruments` takes them too. The plug-in must be installed (VST3) and signed in once, and it loads the samples itself: if it stays silent, start the
Loopcloud application. FL keeps showing the default knob values until a knob is moved; the sound itself is the chosen one.

`FL_LOOPCLOUD_HOME`: set it when you chose another content folder in Loopcloud Play or Drum; it is searched too (a whole drive is ignored).

Serum 2: with `source: "serum2"` the presets of Serum 2 on this disk are searched by name, folder, author, tags and description, every word of `query`
must fit. `plugin.add`, `instruments` of `fl_edit_project` and `sounds` of `flp starter_template` take their ids like any other preset. Serum 2 (VST3) must be
installed and activated: its demo reads no state from a project and stays on the default sound. The preset file itself is only read.

## plan_check

Pure checks of a production plan, without a DAW and without artistic judgement (`musical_acceptance: not_assessed`).
Code in `fl_studio/music/`.

| `action` | Fields |
|---|---|
| `preflight` | target_bpm (20-300), assets (1-128 objects `{id, path (in the workspace), kind vocal/loop/one_shot/midi, bpm, anchors}`); reports blockers (missing file, tempo to be prepared, vocal anchors); BPM and anchors are declarations |
| `harmony` | notes (`{start_beats, length_beats, key}`), chords (`{start_beats, length_beats, keys, name}`); candidates for review: long notes outside the chord, coverage gaps |
| `reference` | plan (a MusicPlan), and any of: reference (`{path}` = a recording the user gave, or `{run}` = a loop they kept), genre, targets (`{bpm, drums: four|broken, bass_notes, layers, voices}`: what the user said); says in words what differs: tempo, drums, a wandering bass, too many layers. `must: true` only for what the user said or an accepted plan holds. The tempo read from a short recording can be a third off: ask the user |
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
| `beat_grid` | path, optional `expected_bpm`, `tempo_range` (`[lo, hi]`), `beats_per_bar` (1-16, default 4), `max_seconds` (1-600, default 180), `include_beats` (default true). A beat is always a quarter note (same as `midi`). Separates `beat_phase_confidence` from `downbeat_confidence`; returns `first_downbeat_s: null` and empty `bars_s` with a warning whenever bar 1 cannot be established reliably (never guesses) |
| `transcribe_mono` | path, optional `role` (`auto` 55-1760 Hz, `bass` 30-300 Hz with an elongated unbiased window, from 20 Hz when the recording holds tones below 30 Hz (the answer's `fmin_hz` says which), `lead` 110-1760 Hz), `bpm`, `first_downbeat_s` (without it `first_downbeat_source: "assumed_zero"` + warning), `quantize_grid_beats` (default 0.25 quarter note), `minimum_note_seconds` (default 0.08), `fmin_hz`, `fmax_hz`, `max_seconds` (1-600, default 120), `allow_full_mix` (default false). Screens active frames for full-mix (`FULL_MIX_DETECTED`) and chordal/polyphonic audio (`POLYPHONIC_AUDIO_DETECTED`). When `bpm` is omitted and tempo is uncertain or octave-ambiguous, `start_beats`/`length_beats` are `null` while raw `start_s`/`length_s` remain. Each note includes `start_s`, raw `length_s`, `confidence`, `uncertain` (`< 0.58`); `repeated_notes_split` counts all notes separated inside one pitch; `repeats_from_grid` = how many of them begin with a strike heard on the tempo grid (needs a tempo, so pass `bpm`; a tied repeat stays one note, and a wide, free-running unison sound can still join fast repeats); with a known tempo, notes before `first_downbeat_s` get `before_downbeat: true` and a warning; their `start_beats` is negative, or 0 when it rounds to the downbeat |
| `transcribe_drums` | path, optional `role` (`kit` default; `kick`, `snare_clap` or `hat` when the stem holds only that drum: recommended, the classes are frequency bands and one bright drum can look like two), `bpm`, `first_downbeat_s`, `quantize_grid_beats` (default 0.25 quarter note), `minimum_gap_s` (0.02-0.5, default 0.05), `max_seconds` (1-600, default 120), `allow_full_mix` (default false). Independent band flux detectors for `kick` (GM 36), `snare_clap` (GM 38) and `hat` (GM 42) so simultaneous hits emit multiple classes at the same timestamp; unmatched strong hits stay `drum_class: "uncertain"`, `key: null`. A low hit without an attack of its own (rumble or delay inside the kick sample) has `echo: true` and is uncertain. In `kit` a class that always sounds with another at one level ratio is dropped with a warning. Full-mix refusal requires both broadband energy and sustained tonal activity |
| `transcribe_chords` | path, optional `bpm`, `first_downbeat_s`, `step_beats` (2 or 4, default 4), `beats_per_bar` (1-16, default 4), `voicing_octave` (2-6, default 4), `max_seconds` (1-600, default 120), `allow_full_mix` (default false). One chord label per bar/half-bar from 12-bin chroma of 65-1000 Hz; a seventh is named only when it is stronger than the overtones of the triad (not full polyphonic transcription). A single note is not a chord (`reason: "one_note"`). Silent, weak or ambiguous windows return `chord: null`, `keys: []`, `uncertain: true` |
| `stem_plan` | `stems` (1-16 objects `{id, kind: "mono"|"drums"|"chords", path, channel_name?, pattern_name?, role?, key?, track?, step_beats?, midi_channel?, fmin_hz?, fmax_hz?, minimum_note_seconds?, minimum_gap_s?, voicing_octave?, allow_full_mix?}`), optional `bpm`, `grid_path`, `first_downbeat_s`, `quantize_grid_beats`, `beats_per_bar`, `include_uncertain` (default false: uncertain notes are omitted and counted), `project_flp`, `max_seconds` (1-300, default 90). `id` must be unique (letters, digits, space, `_`, `-`); `track` is the playlist track of the clip (default: numbered from 1, so give empty tracks in a project that has clips); `key` puts all hits of a drum stem on one key (60 for one FL sampler, otherwise GM 36/38/42 sound transposed). Read-only aggregator returning sanitized `midi_write_request` dicts (no negative starts, no overlapping same-key notes at PPQ 480) and a combined `fl_edit_project_request` with `dry_run: true` |

### Local models for beats and chords

`beat_grid` and `transcribe_chords` use two small local models that come with the program: Beat This! hears beats and bar starts, Basic Pitch hears
which pitches sound. Nothing is sent anywhere. `engine`: `auto` (default: the model when it can run), `basic` (without models), `model` (refuses with
`EAR_MODEL_MISSING` or `EAR_MODEL_FAILED` when it cannot run). The files lie in `fl_studio/data/models`; a file is used only when its sha256 is the
expected one. `FL_EAR_MODELS` names another folder. The models need the free Microsoft Visual C++ Redistributable (x64), which most computers already have;
without it the older reading is used and the check list of the window names it.

Licences, next to the files: Beat This! is MIT (code and weights), by the Institute of Computational Perception, JKU Linz; its authors say that part of
the training recordings were copyrighted; the ONNX file was converted by a third party (huggingface.co/jenila-ai/beat-this-small0-onnx). Basic Pitch is
Apache-2.0, by Spotify (github.com/spotify/basic-pitch). onnxruntime is MIT. These licences, not ours, hold for the models.

The results are estimates. The tempo may be half or double, and a steady tempo is assumed.

Measurement error codes: `INVALID_ARGUMENT`, `UNKNOWN_ACTION`, `PATH_OUTSIDE_WORKSPACE`, `FILE_NOT_FOUND`, `NO_ROUTE`,
`MEASURE_FAILED` (`bars`), `ANALYSIS_FAILED`, `SAMPLE_RATE_MISMATCH`, `OVERLAP_TOO_SHORT` (`masking`),
`FULL_MIX_DETECTED`, (`transcribe_mono`, `transcribe_drums`, `transcribe_chords`), `POLYPHONIC_AUDIO_DETECTED` (only `transcribe_mono`). Other file tools:
`FLP_ERROR` (`flp`), `PLAN_CHECK_FAILED` (`plan_check`), `KB_ERROR` (`kb`), `CATALOGUE_ERROR` (`samples_find`),
`BANK_ERROR` and bank codes (`sound_bank`), `RUN_ERROR` (`music_run`), `UNKNOWN_SCOPE` (`fl_state`).

`music_run` with `loop: true` also writes `loop.wav` into the run directory: exactly the planned bars, with the sound that rings on after the last bar laid over the
beginning, so it repeats without a gap (32-bit float; the render itself stays whole; described in `record.loop`).

`audio_prepare` with `{"action": "pack", "run_dir": "projects/_runs/<run>"}` puts a finished `music_run` into one new folder, `projects/_packs/<run>/`: the track and the stems
as 24-bit WAV files of equal length (a file above 0 dBFS stays 32-bit float and is named), the loop, one MIDI file per role (a role with more than 16384 notes is named in `no_midi` instead), the project, and a `README.txt` with tempo, key,
loudness and the sounds used. Samples that do not come with FL Studio are named, not copied. Refused when `mix.flp` was changed after the render (`RUN_CHANGED`).

`music_run` additionally writes `measurements.mix.analysis` (`lufs_integrated`, `true_peak_dbtp`,
`loudness_range_lu`) when the backend is available; an analysis error goes to `analysis_error` and does not spoil the run.

```json
{"request": {"action": "loudness", "path": "projects/_runs/demo-20261113T080509/mix.wav"}}
```

### `plan_check` `chords`

`{"action": "chords", "chords": ["Am9", "Fmaj7", "C/E"], "key": {"tonic": "A", "mode": "minor"}, "suggest": true, "center": 62}`. Per chord: `keys`, `steps` (for a part of a MusicPlan),
`bass`, `moved` (semitones of all voices together), `common` notes, `top` (step of the highest voice), `outside_key`. `notes` names a chord whose top voice or bass jumps more than 5 semitones,
`back_to_start` is the way back when it loops, `next` (with `suggest` and `key`) lists chords that could follow. A chord with a ninth leaves the root to the bass.
Known chords: triads, sevenths, `6`, `69`, `9`, `11`, `13`, `add9`, `add11`, `sus`, and the altered ones (`7b9`, `7#9`, `7#11`, `7b13`, `13b9`, `7alt`, `maj9#11`, `m7b9`, ...). From the ninth on a chord has four upper notes as a player takes them; the root is in the bass.
`style` (`pad`, `keys` or `broken`) with `beats_per_chord` (1 to 16, default 4) adds `notes_for_part`: the chords as a player would play them, ready as `notes` of a part. Not an audition.
