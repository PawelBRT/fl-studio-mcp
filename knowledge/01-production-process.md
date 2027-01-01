# Production process from idea to master

The order of stages and which MCP tool handles each of them. Every stage ends with a **gate**: if it is not met, you do not move on.

## 0. Brief (before anything else)
Settle with the user in one paragraph:
- genre and references (1–3 tracks);
- BPM and key (or the source material);
- length and purpose (YouTube/streaming or club/DJ);
- what should stay from the source material and what should be new.

For a remix change at least two dimensions: drums and bass, tempo, harmony, sound palette or structure.

**Gate:** the brief is written in the project note.

## 1. Analysis of references and source
- `audio_analyze` `tempo_key` gives BPM and key. Confirm them by ear.
- `plan_check` `structure` gives sections, energy per bar and bands over time.
- `audio_analyze` `loudness` gives LUFS, true peak, spectrum bands, stereo and dynamics.

**Gate:** a section map of the reference (`08-reference-analysis.md`) and target numbers (LUFS, band balance).

## 2. Composition (core, 8–16 bars)
- Progression (`02-harmony.md`), then the bass that follows from it (`03-melody-bass-groove.md`), then the hook or motif.
- Write the notes yourself and put them into a file: a MusicPlan (`music_run`) or `flp` `build`, both with FL closed. In an open project use `fl_edit_project`; drum steps can be set live with `fl_patterns`.

**Gate:** an 8-bar loop sounds good when the user listens to it. Build the strongest section first, then the rest.

## 3. Sounds
- Synthesis according to `05-sound-design.md`. Pick drum samples in Loopcloud (`samples_find` with key and BPM).
- `flp` `build` adds audio channels from samples and stems (field `new_channels`).

## 4. Arrangement
- `flp` `build` places patterns and audio clips in bars and writes a new .flp file.
- The rules for phrases, energy and transitions are in `04-arrangement.md`.

**Gate:** the whole track plays from start to end without holes, and every section brings a change.

## 5. Mix
- Set levels first, then remove conflicts (`audio_analyze` `masking`). Changes are made with `fl_set`.
- The rules are in `06-mixing.md`. Compare with the reference at matched loudness: `audio_analyze` `compare`.

**Gate:** a premaster without clipping, with headroom (peak around −6 dBFS), without a limiter on the master bus.

## 6. Mastering
- The chain, levels and measurement loop are in `07-mastering.md`. Measure after every change (`audio_analyze` `loudness`).
- Two versions if needed: for streaming/YouTube and for the club.

**Gate:** true peak ≤ −1 dBTP, LUFS in the target range, no audible distortion, A/B with the reference at matched loudness.

## 7. Render and delivery
- `project_render` renders a saved project while FL is closed; otherwise export from FL (Ctrl+R, “Full song”).
- Final measurement and recording of the results in the project note.

## Overriding rule
Every change in FL requires **independent verification**: a read of the state, a render or a measurement. A task status of “completed” only means that the steps were executed, not that the track is good.
