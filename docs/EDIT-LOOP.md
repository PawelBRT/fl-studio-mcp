# Edit loop: notes and clips in the open project (`fl_edit_project`)

The gap: live Piano Roll notes require a desktop shortcut, which the policy does not allow. The loop works around this with files:

1. the live project is saved as a NEW version through the bridge (`project.save_new_version`, GuardedWriter);
2. the saved file is edited OFFLINE with the FLP builder (new or replaced patterns with notes on existing channels,
   new playlist clips) into another new file next to it: `<saved>-edit-<UTC>.flp`, never overwrites;
3. comparison of the saved version with the edited one: nothing differs outside the requested patterns and clips;
4. the edited file is opened in the running FL through `fl_open_project` (project clean and idle);
5. check of the result.

The whole thing (from the latch check to the final check) runs under one shared mutation lock (`GuardedWriter.mutation`),
bound to `session_fingerprint`. Code: `fl_studio/edit_loop.py`; tool
`tools.fl_edit_project`; call description: `docs/TOOLS.md`.

In `patterns` an entry may carry `steps` instead of `notes`: the short notation of `docs/MUSIC-PLAN-1.0.md` (`x...x...` for drums, `41 - . 57+60` for pitches), with `length_beats` = length of the
pattern in quarter notes (one bar of 4/4 = 4) and optionally `swing`, `gate`, `step_beats`. The text repeats until the pattern is full. Refused with `INVALID_STEPS` before anything is sent to FL.

## Decisions

- **Which file is open.** FL does not give the project path (`project.info`: title, tempo, ppq, counters; there is no
  "saved" flag). The caller gives `project_flp`; the tool compares the content signature of the live project with that file
  (`open_project.compare_loaded`: tempo, ppq, number and names of channels, layer/automation types, playlist track names)
  BEFORE the save; a mismatch: `PROJECT_FILE_MISMATCH`. The save requires an already saved project (bridge contract), otherwise
  the bridge refuses. This is a signature, not proof of identity.
- **Saved version.** The `*.flp` list in the directory of `project_flp` before and after `save_new_version`. Exactly
  one new file named `<stem>_<n>.flp` must appear (stem = the name without a trailing `_<n>`), not older than the call (2 s margin for
  clock and rounding), with unchanged size and time in two consecutive reads (every 0,5 s, up to 30 s) and with the
  `FLhd` header. Zero, two or more, old or differently named: result `unknown` + write latch. The file is also compared with
  the live project by signature (`SAVED_VERSION_MISMATCH`).
- **Edit from the saved version, not from `project_flp`.** The saved version also holds the unsaved changes of the live project.
  Template: the saved version with its sha256, tempo and ppq from it.
- **Comparison** (`flp.verify.compare_projects` + assessment against the request): header, tempo, ppq, time signature, playlist
  metadata, channels, plug-in states (hash of events 213), notes of patterns outside the request, existing clips (without
  `replace_playlist`; number of clips = saved + requested), and also the identifiers of events that changed outside
  `65`/`224` (mix, automation, channel settings, markers). A difference: `EDIT_DIFFERS_OUTSIDE_REQUEST`, nothing is
  opened, both files stay.
- **`verified`** as in `fl_open_project`: never true; `null` + `signature_match` + `identity_proof: "none"`; false on a
  contradiction (signature, missing live patterns); unknown and applied+false set the latch.
- **Dry run** (default): offline only, does not touch FL, does not take the lock, logs nothing; builds from `project_flp` into
  a temporary directory (live, unsaved changes are not in this plan).
- Builder limits that carry straight through: at least one clip when patterns are given; an existing `source.pattern` must be
  used in the template's playlist; notes and clips in whole ticks; `name` is saved as the pattern name.

## Changes other than notes and clips (`fl_studio/edit_extras.py`)

Levels, samples, donor instruments, automation, the mixer, envelopes, markers, names and deletions go through the same loop
(all fields: `docs/TOOLS.md`, `fl_edit_project`). The difference check
builds a baseline: the saved version with exactly the requested changes, derived from the request and applied with the
narrow `flp.format` setters (existing channel and insert values are read back and must differ only as requested). The
edited file is then compared with that baseline by the rule for notes and clips; the automation lane must have exactly
its one clip.

Not offered here: tempo automation, merging with existing automation.

Every real run loads the project in FL again. `LIVE_ROUTE_EXISTS` and `RELOAD_TOO_SOON` refuse loads that are not needed; `allow_reload: true`
overrides them (`docs/TOOLS.md`).

## Limitations (tell the user)

- Loading the project changes the session fingerprint and **turns write mode off** (the tool does not turn it on again).
- **The undo history is lost**; plug-in windows close.
- The state of plug-ins that do not serialize fully may differ between the live session and the file.
- Every edit leaves **two files**: the saved version `_<n>` and the edited `-edit-<time>`.
- Note content cannot be read from live FL: the proof is the file and the number/length of patterns (`final_check`). No listening.
- If a change in FL happens between the read and the load, the lock does not rule it out.

