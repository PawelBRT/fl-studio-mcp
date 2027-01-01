# MusicPlan templates from your own projects

The music pipeline (`MusicPlan` -> FLP -> WAV) is not tied to a single template. Any saved FLP can be turned
into a template descriptor: the file `templates/<id>.template.json` in the workspace root. Descriptors from `templates/`
are used by name; no template is shipped, because a project file carries its author's sounds. A plan names the template with the field
`"template": "<id>"` (`id`: `[a-z0-9][a-z0-9-]*`).

## No project yet: a starter

`{"request": {"action": "starter_template", "id": "first", "bpm": 128}}` makes `templates/first.flp` and its descriptor out of what FL Studio installs:
909 drums, a bass, chords, a pad and a lead from FL's own plug-ins, each on a mixer strip. Then `"template": "first"` works in a plan. Other sounds:
`"sounds": {"bass": "<id from presets>", "kick": "<path of a .wav>"}`. The sounds are an ordinary beginning, not a choice for your style.

## How to make a template from your project

1. Save the project in FL (FL closed or the project saved; the tool only reads the file) and put it in the workspace.
2. Call `flp` with the action `scan_template` (writes nothing):
   `{"request": {"action": "scan_template", "flp": "projects/my-track/my-track.flp"}}`.
   Result: `descriptor` (a draft) and `report`. The report says WHY each role, kind (`kind`), pattern slot,
   playlist track and insert were chosen (`report.roles.<role>.why`), what was left out (`not_proposed`) and
   the `blockers`. `report.usable` is `true` when there is no file-level blocker and there is at least one role.
3. Correct, if needed, with role overrides: `"roles": {"stabs": 4}` (role `stabs` = channel 4), `{"lead": null}`
   (remove the role), or a full role object (stays unchanged and is validated).
4. Save: `{"request": {"action": "save_template", "flp": "...", "id": "my-template", "roles": {...}}}`.
   The descriptor is created only after a successful dry run: for every role a small one-bar plan is built by the real builder
   (`fl_studio.flp.build`, `dry_run`), then all roles together. Nothing is written
   to the FLP; an error = `DRY_RUN_REJECTED` and no file. An existing descriptor is never
   overwritten (`DESCRIPTOR_EXISTS`); use another `id` if you want a new version.
5. Use `"template": "my-template"` in a plan; `music_validate` and `pipeline` find the descriptor themselves.

## What the scan detects

- Generator channels (sampler, plugin): name, type, plug-in name (event 201), sample (masked: paths outside
  the workspace and FL as `<path>\file.wav`) with an existence check, mixer insert and its name, raw volume.
- Roles: from the channel name, then the sample name, the pattern name, the name of the playlist track holding a pattern of only that
  channel (kick, clap, snare, hat, perc, bass, lead, pad, stabs, arp, fx; unknown = slug of the channel name).
  `kind`: a sampler with a percussion role = `drum` (`key` 60), the rest `pitched` (bass 28..60, others 48..96).
  The range is conservative; when existing notes go outside it, the report warns (widen it with your own role object).
- Channels without notes, when the file has notes somewhere, and a repeat of a role family: skipped (`not_proposed`); a repeat
  with notes gets the suffix `-2`.
- `pattern_slot`: the lowest pattern with one score block in which only that channel's notes play. None =
  `null`: the first part of this role becomes an ordinary NEW pattern (numbered after the template's highest pattern),
  without schema 1.2; further parts of this role require, as always, schema 1.2.
- `track`: the next free, enabled playlist tracks from 1 (tracks with several labels are skipped).

## Blockers (what the builder will not accept)

File level (the whole template drops out): `TEMPO_AUTOMATION`,
`PLAYLIST_UNSUPPORTED` (FL version outside the validated profiles), `TEMPO_MISSING`, `METER_NOT_WHOLE_TICKS`,
`NO_GENERATOR_CHANNELS`, `NO_TRACK_RECORDS`. Channel level (that channel's role drops out):
`DUPLICATE_CHANNEL_NAME` (the builder looks a channel up by name, the name must be unique in the whole file; a separate insert does not
help), `EMPTY_CHANNEL_NAME`, `SAMPLE_MISSING` (a sampler without a file on this computer, the render would be silent).
Too few free playlist tracks is in the report's `problems` and a refusal on save.

## Limits

- This is a draft from heuristics, not listening: a channel name does not prove the sound of a preset, note ranges are a cautious
  approximation. A dry run proves only that the builder accepts the plan, not that the result sounds good.
- Percussion roles are samplers (one note, sample swap works); plug-ins are always `pitched`.
- A template is pinned to the sha256 of the file: after the project is saved again in FL the descriptor stops matching
  (`TEMPLATE_HASH_MISMATCH`); make a new scan and a new `id`.
- The FLP file must lie in the workspace. Protected projects are not changed: the scan and dry run only read.
