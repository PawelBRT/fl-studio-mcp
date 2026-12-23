# Edit loop: notes and clips in the open project (`fl_edit_project`)

The gap: live Piano Roll notes require a desktop shortcut, which the policy does not allow. The loop works around this with files:

1. the live project is saved as a NEW version through the bridge (`project.save_new_version`, GuardedWriter);
2. the saved file is edited OFFLINE with the FLP builder (new or replaced patterns with notes on existing channels,
   new playlist clips) into another new file next to it: `<saved>-edit-<UTC>.flp`, never overwrites;
3. comparison of the saved version with the edited one: nothing differs outside the requested patterns and clips;
4. the edited file is opened in the running FL through `fl_open_project` (project clean and idle);
5. check of the result.

The whole thing (from the latch check to the final check) runs under one shared mutation lock (`GuardedWriter.mutation`),
bound to `session_fingerprint`. Code: `fl_studio/edit_loop.py`; tests: `tests/test_edit_loop.py`; tool
`tools.fl_edit_project`; call description: `docs/TOOLS.md`. State: one full loop checked on live FL on 15.11.2026; otherwise tests on fakes.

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
  used in the template's playlist; notes and clips in whole ticks; pattern names are not saved (`name` is a label).

## Changes other than notes and clips (`fl_studio/edit_extras.py`)

Levels, sampler samples, donor instruments and mixer volume automation go through the same loop. The difference check
builds a baseline: the saved version with exactly the requested changes, derived from the request and applied with the
narrow `flp.format` setters (existing channel and insert values are read back and must differ only as requested). The
edited file is then compared with that baseline by the rule for notes and clips; the automation lane must have exactly
its one clip. Tested on the template and donor fixtures and by dry runs on FL-saved 26.1.7 copies. Not tried live: that
FL loads each of these edits as intended (donor clones and a note-less automation pattern have no live proof).

Not offered: tempo automation, automation of anything but mixer insert volume, master level or automation, merging with
existing automation, copying a donor's mixer effects, audio clip channels.

## Limitations (tell the user)

- Loading the project changes the session fingerprint and **turns write mode off** (the tool does not turn it on again).
- **The undo history is lost**; plug-in windows close.
- The state of plug-ins that do not serialize fully may differ between the live session and the file.
- Every edit leaves **two files**: the saved version `_<n>` and the edited `-edit-<time>`.
- Note content cannot be read from live FL: the proof is the file and the number/length of patterns (`final_check`). No listening.
- If a change in FL happens between the read and the load, the lock does not rule it out.

## Assumptions checked by the first live run (`scripts/live_edit_loop.py`, 15.11)

The first run passed the full loop (matching signature, version save, comparison, open, patterns 11 -> 12, write mode off). The report does not break down points 1-6 separately; points 2, 3 and 6 follow from the successful comparison and open, the rest remain assumptions.

1. FL names the saved version `<stem>_<n>.flp` next to the file (proof: `live-trial2-scratch_2.flp`) also when the project has a name
   with `_<n>` or with the `-edit-...` suffix; the save finishes within 30 s.
2. A file saved by FL parses and serializes with the builder without changing events other than `65`/`224` (otherwise
   `EDIT_DIFFERS_OUTSIDE_REQUEST`; then diagnose by `comparison.opaque_changed_event_ids`).
3. The signature of the saved version matches the live project right after the save, and `unsaved_changes` is 0 then.
4. `fl_state patterns`: `length` in beats, number of patterns ≥ the number of the highest edited one, length = whole bars of
   the note range (informational row).
5. After the load `ping.verified_writes_enabled` is false (write mode reset) and the session fingerprint changes.
6. The empty pattern slot used by `replace_pattern` and `add_pattern` in a file saved by FL (not in the template)
   is accepted by the builder.

## Change preview

A dry run (`dry_run` is true by default) returns `preview`: for every changed pattern the number of notes before and after
and the lists of added and removed notes (a changed note is one removed and one added), and for the playlist the added
and removed clips. Positions are bar:beat, note names as in FL (60 = C5), at most 16 rows per list. The preview
is built from the `project_flp` file, so it does not see unsaved changes in the open FL.

