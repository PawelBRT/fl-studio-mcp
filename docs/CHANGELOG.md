# Changelog

## 0.3.1 (2026-12-23)

Install the current bridge script and restart FL after updating.

- Faster channel writes: one channel is read (`channels.get`) before and after instead of the whole rack.

- New, not yet tried on a live FL and therefore refused: `transport.marker_jump` (previous or next playlist marker).
  `fl_state markers` now also reports the playhead position, the selection ends and the transport flags. Setting a time
  selection is not offered: FL does not document it.
- Faster playlist writes: new read `fl_state playlist_track` reads one track before and after `playlist.identity` /
  `playlist.state`; the checks are unchanged (about 6 s per write instead of about 2 minutes in a live test).
- New: `fl_edit_project` also changes channel and mixer volume levels and sampler samples, adds instruments cloned from
  a donor FLP and writes mixer volume automation; patterns and clips may be left out then. Anything else that would
  differ is refused.
- Fixed: effect slot writes call the setter once and retry only the read, so a change made meanwhile is not
  overwritten; `sequencer.step_set` is not verified when another channel is at the index afterwards (the step read and
  its digest now carry `channel_fingerprint`).
- Fixed: `project_render` flags a silent or shorter-than-the-music WAV; run folders are not created through a junction
  that leaves the workspace; `flp` `notes` marks notes that cannot be written back (`writable_back: false`).
- New: `fl_apply` runs up to 32 writes of `fl_set` / `fl_patterns` / `fl_transport` in order through the same write
  guard. The list is validated first; it stops at the first step that is not applied and verified and lists the steps
  never sent.
- New: `project_render` renders a saved project of the workspace (FL closed, one attempt, no stems), measures the WAV and
  can compare it with a reference.
- New: `flp` action `notes` reads the notes of a saved FLP by pattern and channel, in the units `flp build` and
  `fl_edit_project` accept.
- New: `mixer.slot_mix` (mix level of one effect slot), `sequencer.step_set` (velocity, pan, pitch and other
  parameters of one step) and the read `fl_state sequencer_step`.
  For an effect A/B set the slot mix to 0 and back.
- `mixer.slot_enabled` is listed but not usable: FL did not switch a disabled slot back on from a script.
- Fixed: a colour copied from `fl_state` (signed) as `expected_before` was rejected by the script and latched writes.
- Fixed: the edit preview showed velocity on the file scale (90 appeared as 91).
- Fixed: opening a project on a slow rack reported an unknown load after 60 s (now waits 180 s); error texts hide
  short profile paths and organisation folder names.
- Gopher: a button is never pressed again after an unknown outcome; an interrupted send that was never recorded can
  be resolved instead of blocking until a restart.
- `samples_find`: a damaged Loopcloud catalogue returns `CATALOGUE_ERROR` instead of crashing.
- Error messages no longer contain the user profile or workspace path; unknown scope and action names are cut short.
- Gopher: the "never press again" mark now survives later reads, restarts and other processes.
- `channel.solo_safe`: un-solo checks the channel identities at every step of the restore and refuses another channel.
- Fixed: huge `bars` values crashed; rendering measurements drifted by rounding each bar length; connection diagnosis
  and `fl_state` errors could contain a user path.

## 0.3.0 (2026-12-22)

- `fl_state` scope `connection`: a failed call returns a `diagnosis` with the checks, the likely cause and the next step.
- `audio_prepare` action `ab_pack`: loudness-matched copies of 2..8 files in random order for a blind comparison.
- `fl_edit_project` dry run returns a `preview` of the notes and clips that would appear and disappear.
- Safety: un-solo refuses when the channel rack changed since the solo; a second doubt no longer replaces the first
  write latch; `automation.record` no longer reports `refused` after it sent something.
- Fixed: MusicPlan and render measurement in meters other than 4/4; a new audio channel could copy pattern metadata;
  out-of-range clips, regions and `key` values crashed instead of being refused; messages named commands that do not
  exist.
- The documentation is now in English.
- The release no longer contains the internal trial records and research notes of earlier versions.

## 0.2.2 (2026-12-22)

- `capabilities` no longer times out: every live condition is checked once per answer (the overview listed the
  processes once per route and took about 100 s; now 1-2 s).

## 0.2.1 (2026-12-22)

- README: corrected the evidence figures (86 operations on a running FL Studio, 31 file and analysis tools) and the
  description of the test fixtures.
- References to files that are not part of the public release are marked with a dagger.

## 0.2.0 (2026-12-21) - first public release

- One MCP server, `fl-studio` (`python -m fl_studio.server`), with 22 tools and 121 registered operations. Start with `capabilities`, which lists every operation with its evidence level, guards and arguments.
- 117 of the 121 operations have `native_test` evidence: 86 exercised on a running FL Studio 26.1.7 (build 5654) and 31 file and analysis tools run on real workspace data. See `docs/COVERAGE.md`.
- Guarded live writes to the open project: every write reads the state first, checks the expected value, and returns a receipt (`refused`, `applied` or `unknown`, with `verified`). Writes are never retried.
- A write latch: after an `unknown` result or an unverified write, all further writes are blocked until the state is inspected and cleared with `fl_write_ack`. Write mode is a separate switch and is reset by every project load.
- FLP tools (`flp`): inspect, verify and build FLP files inside the workspace; build is a dry run unless asked otherwise. `fl_edit_project` edits notes and playlist clips of the open project through a saved copy.
- Music from a plan file (`music_run`, format in `docs/MUSIC-PLAN-1.0.md`): render and measurement run with FL Studio closed and write only under `projects/_runs/`.
- Audio measurement and preparation (`audio_analyze`, `audio_prepare`, `plan_check`): loudness, tempo and key, comparison. Measurements are not a listening test.
- Gopher panel access (`gopher_ask`): ask, read and, under an owner-controlled policy switch, approve known prompts.
- Loopcloud catalogue search (`samples_find`, local metadata only, read-only).
- A sound bank (`sound_bank`) for candidate sounds with listening verdicts, and a Polish music knowledge base (`kb`).
- `project.save` is deliberately disabled; use `fl_save_version`, which saves a new version without overwriting the open file.
- The test suite runs without FL Studio; tests that need private project files are skipped when those files are absent.
