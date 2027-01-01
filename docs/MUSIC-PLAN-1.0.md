# MusicPlan 1.0 and the build→render→measure pipeline

`techno-base` in the examples stands for a template of your own; numbers that belong to a template (channels, pattern numbers, levels) are examples.

## Why

`flp build` 1.3 speaks in FLP channel indexes and pattern slots. A
model writing music should speak in roles (kick, bass, stabs) and notes. The
pipeline turns one validated MusicPlan into an FLP, a WAV, measurements and a
receipt, in one call, without the desktop and only while FL is closed.

## Files

- `fl_studio/music/plan.py` — schema, validator, conversion.
- `fl_studio/music/measure.py` — per-bar WAV measurements.
- `fl_studio/music/pipeline.py` — orchestration and CLI.
- `fl_studio/providers/render.py` — default adapters (`native_render`, `fl_is_running`).

## Template descriptor

```json
{
  "schema_version": "1.0",
  "id": "techno-base",
  "flp": "projects/my-track/my-track.flp",
  "sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "bpm": 136.0, "ppq": 96, "time_signature": [4, 4],
  "roles": {
    "kick":  {"channel": 0, "channel_name": "My kick",       "pattern_slot": 1, "track": 1, "kind": "drum",    "key": 60},
    "clap":  {"channel": 1,  "channel_name": "808 Clap",           "pattern_slot": 2, "track": 2, "kind": "drum",    "key": 60},
    "hat":   {"channel": 2,  "channel_name": "808 HiHat",          "pattern_slot": 3, "track": 3, "kind": "drum",    "key": 60},
    "bass":  {"channel": 3, "channel_name": "My bass", "pattern_slot": 4, "track": 4, "kind": "pitched", "key_min": 36, "key_max": 67},
    "stabs": {"channel": 4,  "channel_name": "My stabs",     "pattern_slot": 5, "track": 5, "kind": "pitched", "key_min": 48, "key_max": 96},
    "arp":   {"channel": 5, "channel_name": "My arp",   "pattern_slot": 6, "track": 6, "kind": "pitched", "key_min": 48, "key_max": 108}
  }
}
```

`flp` is relative to the workspace root (parent of `fl_studio`).

Descriptors made by the owner live in `<workspace>/templates/<id>.template.json`. `flp` actions `scan_template` / `save_template` create them from any
saved FLP (docs/TEMPLATES.md). A role may carry `"pattern_slot": null`: its first part is then a plain new pattern
(no `replace_pattern`), numbered after the template's highest pattern.

## MusicPlan

```json
{
  "schema_version": "1.0",
  "title": "Eight bars",
  "template": "techno-base",
  "bpm": 136.0,
  "key": {"tonic": "A", "mode": "minor"},
  "bars": 8,
  "parts": [
    {"role": "kick", "pattern_bars": 4, "velocity_scale": 1.0,
     "notes": [{"start_beats": 0.0, "length_beats": 0.25, "key": 60, "velocity": 106}]}
  ],
  "sections": [{"role": "kick", "bar_start": 1, "bars": 4}]
}
```

Modes: major, minor (natural), dorian, phrygian, mixolydian, harmonic_minor.
Tonic: C, C#, Db … B.

## Short notation: `steps` instead of `notes`

Any schema version. A part may give `steps`, a text or a list of texts that follow one another; `music_validate` and `music_run` turn it into notes (the `plan.json` of the run has the notes).

- Drums, one character per step: `x` hit (96), `X` accent (118), `o` ghost (48), `.` nothing. Key 60.
- Pitched parts, one word per step: a MIDI number (`41`, velocity 94), `41!` (116), `41?` (52), a chord `57+60+64`, `-` holds the note before it, `.` is a rest.
- `|` and line breaks are ignored in drums and between words. The text repeats until `pattern_bars` is full; what does not fit is cut.
- `swing` 50..75 (default 50): where the second step of each pair falls, in per cent of the pair. `gate` 0.05..1 (default 0.9, drums 0.5): sounding share of the length.
  `step_beats` (default 0.25, a sixteenth). Positions are rounded to 1/96 beat.

```json
{"role": "bass", "pattern_bars": 4, "steps": ". . 33 . . 33 . . . . 33 . . 31 33 .", "swing": 57}
```

A mistake is `INVALID_STEPS` with the number of the step. Ready grooves in this notation: `knowledge/16-genre-starting-points.md`.

## Map of the song: one row per part instead of a list of `sections`

Any schema version. `x` = the part plays in this block, `.` = silent; spaces and `|` are ignored; a short row is silent to the end. The keys are part ids or roles. `block_bars` 1..64, default 8.

```json
"bars": 64, "sections": {"block_bars": 8, "rows": {"kick": "xxxx .xxx", "bass": "..xx .xxx", "pad": ".... xx.x"}}
```

Another version of a part (a kick with a gap before a change, a richer hat) is a part with its own `id` and row. A part's `pattern_bars` must fit into every run of blocks.

## Validation

`validate(plan, template) -> Result(errors, warnings)`. Collect **all**
problems, each as `{"path": "parts[2].notes[5].key", "code": "...", "message": "..."}`.
Never raise for bad plan content; raise only for programmer errors.

Errors:
- unknown or missing top-level fields; wrong types; `bool` is not a number;
  NaN/inf rejected; unknown extra keys rejected at every level.
- `template` differs from descriptor id; `bpm` outside 10..522.
  Another `bpm` than the template's is allowed (warning `TEMPO_CHANGED`): the project gets it.
- `bars` integer 1..512; `pattern_bars` integer 1..16.
- `role` not in descriptor; the same role in two parts; empty `notes`;
  more than 20000 notes in a part.
- note: `start_beats` >= 0 and < pattern length; `length_beats` > 0; start and
  length on whole ticks at descriptor PPQ (tolerance 1e-9 after multiplying);
  note end may not exceed pattern end; `key` int 0..127; `velocity` int 1..127.
- drum role: `key` must equal the role's `key`.
- pitched role: key outside `key_min..key_max`.
- two notes of one part with the same key overlapping in time.
- `velocity_scale` number in (0, 2]; the scaled velocity is clamped to 1..127.
- section: role must have a part; `bar_start` >= 1; `bars` >= 1 and a multiple
  of that part's `pattern_bars`; section end <= `bars`; sections of one role
  may not overlap.
- every part needs at least one section.

Warnings (never block):
- pitched note outside the declared scale (`OUT_OF_SCALE`), one warning per
  part with the count and the first three positions.
- a bar of the song with no section at all (`EMPTY_BAR`).
- a pattern whose last bar holds no note (`SHORT_PATTERN`): the builder derives
  pattern length from notes, so the clip may be shorter than intended.

## Conversion

`to_arrangement_plan(plan, template, output_flp, root, only_roles=None) -> dict`
returns an `flp build` 1.3 plan: `replace_playlist: true`, `song_mode: true` (FL renders the playlist also when the template was saved in Pattern mode),
`dry_run: false`, one `new_patterns` entry per part with
`replace_pattern = pattern_slot`, `expected_channel_name`, velocities scaled;
one clip per repetition (`bars` = `pattern_bars` as float), ids
`<role>-<bar_start>`; `tracks` from descriptor order with the role name
capitalised. `only_roles` keeps only those roles (for solo renders). The omitted roles get
no pattern and no clips, and `replace_playlist` removes the template's clips,
so they are silent.

Golden check: the conversion of a reference eight-bar music plan must
produce the same `new_patterns` notes and the same clips as
its hand-written build plan (order-insensitive on clips).

## Measurement

`measure.measure_wav(path, bpm, bars) -> dict` using `soundfile` + `numpy` if
importable, else stdlib `wave` for PCM 16/24 (float WAV then needs soundfile;
raise a clear error). Output: sample_rate, channels, duration_s,
expected_music_s, sha256, clipped_samples (|x| >= 0.999), peak_db, rms_db,
and per bar: rms_db, peak_db, sub_20_60, bass_60_250, mid_250_4k, high_4k_up
(the same maths for all of them). Plus
`silent_bars`: bars inside the music length with rms below −60 dB.

## Pipeline

`pipeline.run(plan_path, out_dir, *, stems=False, renderer=None, fl_running=None, root=None) -> dict`

1. Load plan and descriptor; verify the template file sha256.
2. Validate. On errors: write `run.json` with `status: "rejected"` and stop.
3. Refuse if `out_dir` already contains `run.json` (`OUTPUT_EXISTS`). Then reserve
   the directory: create `run.started.json` (started_at, plan path) with
   exclusive create. If it exists, return `rejected` / `RUN_IN_PROGRESS` and write
   nothing. The reservation is never deleted (a crashed run keeps blocking reuse).
4. Build `mix.flp` via `fl_studio.flp.build.build`; its sha256 is recorded.
5. Check FL is not running (`fl_running()` injectable; the default reuses the
   strict check of `fl_studio.render.saved_project` and otherwise a local
   strict `tasklist.exe` CSV parser; any refusal or unreadable list means
   running). If running: `status: "blocked_fl_running"`, keep the FLP, stop.
6. Render through `renderer(flp_path, out_dir) -> dict` with keys `wav`, `seconds`,
   `return_code`, `job_id`, `status`, `application_exit_observed`,
   `renderer_may_be_running` (the last four may be omitted by a fake and are then
   recorded as null). `_render` checks the FLP sha256 equals the build hash
   immediately before and after the render (`FLP_CHANGED`) and that the WAV
   resolves inside `out_dir` (`WAV_OUTSIDE_RUN`); `run.json` records job id, WAV
   path relative to `out_dir` and the status fields.
   Default renderer (`native_render`) imports `fl_studio.render.saved_project`
   lazily; deadline 300 s on `time.monotonic()`, each `jobs.wait` timeout is
   `min(20, remaining)`; after the deadline `jobs.cancel`, then it polls the status
   up to 30 s for a terminal state and returns the final status and flags.
   `jobs.shutdown(wait=False)` when the state is unknown, `wait=True` otherwise.
   A plain failure with confirmed exit: `status: "render_failed"`, **no retry**.
   State unknown (job not terminal, or `renderer_may_be_running`, or
   `application_exit_observed` false after a failure/timeout):
   `status: "render_unknown"`; the record says the renderer state is unconfirmed
   and a human must check it; no stems, no retry. Same rules for stem renders.
7. Measure. Checks: duration >= expected music length; no silent bars among
   bars that have a section; clipped_samples == 0. Each check is recorded as
   pass/fail; any fail gives `status: "needs_attention"`, else `"ok"`.
8. With `stems=True`: for each role build `stem-<role>.flp` (only that role),
   render, measure. A role whose stem is silent in every bar it should play is
   a failed check `ROLE_SILENT`. Stems stop at the first render failure.
9. Write `run.json`: schema_version, status, started/finished (UTC ISO),
   sha256 of plan, template, each FLP and WAV, validation warnings, checks,
   measurements, and `evidence_level: "native_render_closed_fl"` (or
   `"synthetic"` when a non-default renderer was injected).

CLI: `python -m fl_studio.music.pipeline <plan.json> <out_dir> [--stems]`, exit
code 0 for ok, 2 for needs_attention, 3 for rejected/blocked/render_failed/render_unknown.
Print a ten-line human summary.

Safety rules that must hold in code and tests:
- never writes outside `out_dir`; never touches the template file;
- never starts a render when FL is running;
- never retries a render; never deletes existing files (including `run.started.json`);
- hash and measurement of a WAV come from one read of its bytes (`measure_wav`).

## MusicPlan 1.1: per-part `level`

`schema_version` may be `"1.1"` (1.0 plans stay valid and unchanged). A 1.1 part may carry
`"level": <number>` in 0.1..4.0, a multiplier of the template channel's current volume (FLP
event 219, raw 0..12800, template default 10000). A level whose
result would exceed 12800 is the error `LEVEL_EXCEEDS_MAX` (not clamped); `level` in a 1.0 plan is
`LEVEL_NEEDS_1_1`. `validate(plan, template, root)` needs the workspace `root` for the maximum check.
`to_arrangement_plan` emits `channel_levels` (arrangement plan 1.3); `only_roles` stems keep the
levels of their roles. `run.json` records `levels`: role, channel, level, raw_before, raw_after.
The write effect on the rendered audio is unverified until a render check.

## MusicPlan 1.2: several parts per role

`schema_version` may be `"1.2"` (1.0 and 1.1 plans are validated and converted exactly as before).

- A part may carry `"id"` (`[a-z0-9][a-z0-9-]{0,31}`, unique in the plan; default is the role name,
  so a default id also counts for uniqueness: `DUPLICATE_PART_ID`, `INVALID_PART_ID`). Several parts
  may share a role. `id` in 1.0/1.1 is `ID_NEEDS_1_2`, and two parts of one role there stay `DUPLICATE_ROLE`.
- A section names a part with `"part": <id>` or, as before, `"role"`; exactly one of the two
  (`SECTION_PART_OR_ROLE`). `role` is valid only when the role has a single part (`SECTION_ROLE_AMBIGUOUS`).
  `part` in 1.0/1.1 is `PART_NEEDS_1_2`. A section length must be a multiple of its own part's `pattern_bars`.
- Sections of one ROLE may not overlap, whichever parts they play (`SECTION_OVERLAP`).
- `level` is per role: the parts of a role that carry one must all carry the same value
  (`LEVEL_CONFLICT`); one `channel_levels` entry per role is emitted.
- A part with no section is the warning `UNUSED_PART` (1.0/1.1 keep the error `PART_NO_SECTION`).
  `OUT_OF_SCALE`, `SHORT_PATTERN` and `EMPTY_BAR` work as before, per part.
- Conversion: the first part of a role (plan order) gets `replace_pattern = pattern_slot`; later parts
  are `new_patterns` without `replace_pattern`, which the builder appends as patterns numbered after the
  template's highest pattern. Pattern ids and clip ids use the part id (`<part id>-<bar_start>`).
  `only_roles` and the stems of `pipeline.run` cover every part of a role.
- Builder limit: at most 999 new patterns and pattern numbers up to 999 (`TOO_MANY_PATTERNS`;
  the second half is checked when the template FLP is readable).


## MusicPlan 1.1+: per-part `sample` (sampler roles)

A part of a role whose descriptor says `"kind": "drum"` (kick, clap, hat in the example above: sampler
channels) may carry `"sample": "<path>"`, which replaces the sample the role's channel loads
(only the path event 196 changes, the channel keeps its name). Same versions as
`level` (1.1, 1.2), one value per role (`SAMPLE_CONFLICT` when parts of a role differ).

- Path: workspace-relative, absolute, or `%FLStudioFactoryData%\Data\...`; it must resolve inside the
  workspace root or the FL factory root (`C:\Program Files\Image-Line\FL Studio 2026`, override with
  the environment variable `FL_FACTORY_DATA_ROOT`) and be a readable PCM/float WAV.
- Errors: `SAMPLE_NEEDS_1_1`, `SAMPLE_NEEDS_DRUM` (pitched/plugin roles), `SAMPLE_CONFLICT`,
  `SAMPLE_INVALID`, `SAMPLE_NOT_FOUND`, `SAMPLE_OUTSIDE_ALLOWED_ROOTS`, `SAMPLE_UNREADABLE` (the file
  checks need `root`, as the level maximum does; the builder repeats them).
- Conversion emits `channel_samples` (arrangement plan 1.3: `[{channel, expected_channel_name, sample}]`);
  `only_roles` stems keep the swap of their role.
- `run.json` records `samples`: role, channel, `sample_before`, `sample` (as written into the FLP),
  resolved `path`, `sha256` of the WAV, format, channels, sample_rate, bits, frames; stems under
  `flp.<name>.samples`.
- The FLP is the only place that names the sample: the WAV must stay where it is for any later open
  or render of the run's FLPs. The audible effect is unverified until a render check.

Quiet sample: `audio_prepare` action `normalize` writes a peak-normalised copy under
`projects/_prepared/` (docs/TOOLS.md), which the part then names as its `sample`. Example for the
template's hi-hat (peak -12.6 dBFS, so +11.6 dB at a -1 dBFS target):

```json
{"request": {"action": "normalize", "peak_dbfs": -1.0, "output_dir": "projects/_prepared/hat-808-norm",
             "source": "%FLStudioFactoryData%\\Data\\Patches\\Packs\\Legacy\\Drums\\Dance\\Basic 808 HiHat.wav"}}
```
```json
{"role": "hat", "pattern_bars": 1, "sample": "projects/_prepared/hat-808-norm/normalized.wav", "notes": [ ... ]}
```


## MusicPlan 1.3: `instruments` (new generator channels from a donor FLP)

`schema_version` may be `"1.3"`: everything of 1.2, plus an optional top-level `"instruments"`, so a plan is not
limited to the generators that exist in the template. Older versions are validated and converted exactly as before
(`instruments` there is `INSTRUMENTS_NEED_1_3`).

```json
"instruments": [
  {"role": "flex2", "kind": "pitched", "key_min": 36, "key_max": 96,
   "donor": {"flp": "projects/my-track/my-track.flp",
             "sha256": "<sha256 of that file>", "channel": 7, "channel_name": "Pluck"}},
  {"role": "snare2", "kind": "drum", "key": 60, "insert": 4, "name": "Snare 2",
   "donor": {"flp": "...", "sha256": "...", "channel": 3, "channel_name": "808 Snare"}}
]
```

- `role`: `[a-z0-9][a-z0-9-]{0,31}`, not a role of the template and not used twice (`INSTRUMENT_ROLE_CLASH`,
  `INVALID_ROLE`). Parts and sections use it like any template role (notes, `level`, `velocity_scale`, `mix_level`).
- `kind`: `drum` needs `key` and a **sampler** donor (`INSTRUMENT_KIND_MISMATCH`); `pitched` needs `key_min` and
  `key_max` (`INSTRUMENT_KEY` when missing, mixed, or reversed). Only drum roles accept a part `sample` swap.
- `donor`: `flp` inside the workspace, `sha256`, `channel` index and `channel_name` must all still match the file
  (`DONOR_UNKNOWN`, `DONOR_OUTSIDE_WORKSPACE`, `DONOR_SHA_MISMATCH`, `DONOR_CHANNEL_MISMATCH`,
  `DONOR_NOT_GENERATOR`); list candidates with `flp` action `list_donor_channels`.
- `insert` (optional, default 0 = Master): an existing insert of the template (`INSTRUMENT_INSERT_MISSING`); the donor's
  own insert and effects are not copied. `name` (optional, default `"<Role> (donor)"`): the new channel's name, unique
  in the file (`INSTRUMENT_NAME_CLASH`).
- Each instrument gets the next free channel index of the template (in plan order), the next free playlist track
  after the template's roles (`INSTRUMENT_NO_TRACK` when the template has no enabled record for it) and no pattern
  slot, so its parts are plain new patterns.
- Conversion (`to_arrangement_plan`) emits `donor_channels` (ids = roles) and the usual `new_patterns` / clips; every stem
  build keeps all donor channels so channel indexes do not move. `run.json` has `instruments`: role, channel,
  name, type, donor file, donor sha256, donor channel and name, mixer insert.
- `plan.effective_template(plan, template, root)` is the descriptor plus those roles; `validate` without `root` checks
  structure only.

Unverified until a render / opening in FL.

## MusicPlan 1.4: `"sound"` (sound-bank id)

`schema_version` may be `"1.4"`: everything of 1.3, plus an optional `"sound": "<id>"` on a part or an `instruments`
entry, resolved from `sounds/bank.json` (`docs/SOUND-BANK.md`) before validation (`plan.resolve_sounds`). Plans of
1.0-1.3 are validated and converted exactly as before (`sound` there is `SOUND_NEEDS_1_4`).

- Part: the id must be a **sample** sound; it becomes the part's `sample` (drum roles only; giving `sample` as well is
  `SOUND_AND_SAMPLE`; a donor sound there is `SOUND_NOT_SAMPLE`).
- Instrument: the id must be a **donor** sound; it becomes `kind` and `donor` (giving them as well is
  `SOUND_AND_DONOR`; a sample there is `SOUND_NOT_DONOR`). `key_min`/`key_max` (pitched) or `key` (drum) may still be
  given; the default is 12..108 (pitched) or 60 (drum). `role`, `insert` and `name` work as in 1.3.
- Errors: `SOUND_UNKNOWN` (not in the bank), `SOUND_BANK_UNREADABLE`, `SOUND_NEEDS_WORKSPACE` (validate without `root`),
  `WRONG_TYPE`. Warning `SOUND_NOT_KEPT`: the owner's verdict is not `keep` (including `untested`).
- `run.json` has `sounds`: id, name, kind, `used_as` (`part` / `instrument`), source, verdict at run time.


## MusicPlan 1.5: `automation` (mixer insert volume)

`schema_version` may be `"1.5"`: everything of 1.4, plus an optional top-level `automation` list. Plans of 1.0-1.4
are validated and converted exactly as before (`automation` there is `AUTOMATION_NEEDS_1_5`).

```json
"automation": [{
  "target": {"mixer_insert": 6, "property": "volume"},
  "initial": 0.8,
  "curve": "linear",
  "points": [{"bar": 1, "value": 0.8}, {"bar": 5, "value": 0.2}, {"bar": 8, "value": 0.8}]
}]
```

- `target.mixer_insert`: an insert of a role in the template descriptor (`AUTOMATION_UNKNOWN_INSERT` otherwise);
  `property`: only `"volume"` (`UNSUPPORTED_PROPERTY`; pan, stereo separation, channel controls have no FL-written reference).
- `initial` (0..1 normalised): the insert's volume before the first point. FL stores the project's volume and the
  initial value alike, so it must equal the template's insert volume after `mix_level` (`AUTOMATION_INITIAL_MISMATCH`).
- `points`: `bar` is 1-based, may be fractional, must land on a whole tick, strictly increasing (`OFF_GRID`,
  `NOT_INCREASING`); `value` 0..1. After the last point the value holds. Range: 1 <= bar <= `bars` of the plan for a
  song-level entry (`OUT_OF_RANGE`; a point at bar `bars`+1 would sit at the very end and never plays).
- `curve`: `"step"` (default) writes one event per point; `"linear"` writes an event every 1/16 note between
  neighbouring points (24 ticks at PPQ 96) and drops an event that repeats the previous value. At most 2000 events
  in all (`TOO_MANY_EVENTS`); one entry per insert and property (`AUTOMATION_DUPLICATE`).
- `part` (optional): a part id, see "Part-bound automation" below.

### The automation lane (entries without `part`)

FL applies written events 223; their ticks are PATTERN-RELATIVE; the events
replay with every clip of the pattern; events beyond the pattern's length never play; at each repeat the value jumps back to
the start value.
Song-level automation therefore gets its own pattern:

- ONE new pattern per plan, the **automation lane**, with no notes and only the events of all entries without `part`, at
  ABSOLUTE song ticks ((bar - 1) x ticks per bar). Its custom length (event 164) is the
  plan's `bars`, and ONE clip of it, at bar 1 with length = `bars`, sits on its own new playlist track after the role tracks,
  named "Automation" (builder field `automation_lane: {bars, track?, name?}` of the arrangement plan, filled by the conversion).
- The pattern number is the next free one (10 for the techno-base template). `AUTOMATION_LANE_TOO_LONG`: the lane would
  be longer than 65535 ticks (170 bars at 4/4 and PPQ 96; the writer's limit, event 148 holds a u16).
- **Stems** (`only_roles`): a stem carries the lane (pattern and clip) exactly when one of its role's inserts is automated; the
  lane then holds only that stem's entries. Other stems have neither pattern nor clip. `run.json` -> `automation_lane` lists
  the pattern number, `length_ticks`, `bars`, `track`, `name`, event and entry counts and `stems` (roles whose stem FLP has the
  lane); each `automation[]` entry has `lane: true` and the lane's pattern number; `flp.<name>.automation_lane` is the same
  object (or null) per FLP.
- **Assumption, not FL-written**: the lane pattern is a `65 <n>` header with `223` and without any note event (224), plus the
  pattern property block seen in a pair of FL-written files that differ in pattern length (length, name). No FL-written file shows a note-less
  pattern with automation; whether FL loads it as intended is part of the render check. Lengths above 4 bars are
  extrapolated from the proven unit (ticks).

### Part-bound automation (`part`)

`"part": "<part id>"` writes the events into that part's pattern, as before (pattern-relative ticks). Validation:
warning `AUTOMATION_REPEATS_WITH_PATTERN` (the events replay with every clip of that part, the value jumps back at each
repeat, points beyond the part's `pattern_bars` are ignored) and error `AUTOMATION_BEYOND_PATTERN` for a point at or after the
pattern's end (bar >= `pattern_bars` + 1). Use it only for automation meant to repeat with the pattern.

Conversion: `automation` goes into the arrangement plan (builder schema 1.3, field `automation`, `expected_insert_name`
from the descriptor; `automation_lane` when a lane entry is kept). The builder writes FL-style events 223 (points) and 216
(initial value) as FL wrote them for one recorded value; `flp.verify` still sees them only as opaque events. A stem keeps only
the automation of its role's insert. `run.json` has `automation` (roles, insert, name, property, curve, control id,
initial raw value, pattern, `lane`, `event_count`, every event `[tick, raw]`; raw = round(value * 16000)), stems under
`flp.<name>.automation`.

Render check (bass insert 6: 0.8 at bar 1, 0.2 at bar 5, 0.8 at bar 8) for an eight-bar plan: set
`"schema_version": "1.5"` and add the entry above (no `part`). The bass stem's per-bar RMS must fall through bar 5 and rise
again to bar 8, with no reset at bar 5.

