# Changelog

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
