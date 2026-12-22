# Production process from idea to master

The order of stages and which MCP tool handles each of them. Every stage ends with a **gate**: if it is not met, you do not move on.

## 0. Brief (before anything else)
Settle with the owner in one paragraph:
- genre and references (1–3 tracks);
- BPM and key (or the source material);
- length and purpose (YouTube/streaming or club/DJ);
- what should stay from the source material and what should be new.

For a remix change at least two dimensions: drums and bass, tempo, harmony, sound palette or structure.

**Gate:** the brief is written in the project note.

## 1. Analysis of references and source
- `postfader/audio_estimate_tempo_and_key` gives BPM and key. Confirm them by ear.
- `local/analyze_structure` gives sections, energy per bar and bands over time.
- `postfader/audio_analyze_file` gives LUFS, true peak, spectrum bands, stereo and dynamics.
- `postfader/audio_transcribe_melody` gives a melody sketch (always check the result).

**Gate:** a section map of the reference (`09-analiza-referencji.md`) and target numbers (LUFS, band balance).

## 2. Composition (core, 8–16 bars)
- Progression (`02-harmonia.md`), then the bass that follows from it (`03-melodia-bas-groove.md`), then the hook or motif.
- PostFader tools: `compose_chord_progression`, `compose_bassline`, `compose_melody`, `compose_drums`. These are sketches that you always correct to fit the brief and the owner's style.
- Writing notes live: `piano_roll_write_notes` (requires activating the Piano Roll bridge), drums `fl_set_step_sequence`.
- Writing notes into a file (offline): `arrangement_build` 1.2, `new_patterns` with notes or from a .mid file. The pattern plays the generator channel from the template.

**Gate:** an 8-bar loop sounds good when the owner listens to it. Build the strongest section first, then the rest.

## 3. Sounds
- Synthesis according to `05-sound-design.md`. Pick drum samples in Loopcloud (`find_samples` and `find_similar` with key and BPM matching).
- Audio channels from stems and samples are added by `local/arrangement_build` (field `new_channels`).

## 4. Arrangement
- Section sketch: `local/arrangement_plan` (bars → times).
- Building the Playlist: `local/arrangement_build` (patterns and audio fragments in bars; a new .flp file from a template).
- The rules for phrases, energy and transitions are in `04-aranzacja.md`.

**Gate:** the whole track plays from start to end without holes, and every section brings a change.

## 5. Mix
- `mix_create_gain_stage_plan`, then `mix_create_plan`, `mix_doctor`, `mix_masking_recommendations`. Changes are carried out by `fl_set_mixer_volume_db`, `fl_set_track_eq`, `fl_set_plugin_param`, `plugins_load`.
- The rules are in `06-miks.md`. Compare with the reference at matched loudness: `audio_compare_files`, `mix_reference_recommendations`.

**Gate:** a premaster without clipping, with headroom (peak around −6 dBFS), without a limiter on the master bus.

## 6. Mastering
- The chain, levels and measurement loop are in `07-mastering.md`. Measure after every change (`audio_analyze_file`).
- Two versions if needed: for streaming/YouTube and for the club.

**Gate:** true peak ≤ −1 dBTP, LUFS in the target range, no audible distortion, A/B with the reference at matched loudness.

## 7. Render and delivery
- Export through the FL UI (Ctrl+R, “Full song”). Stems through “Split mixer tracks”. The render CLI does not work while FL is open.
- Final measurement and recording of the results in the project note.

## Overriding rule
Every change in FL requires **independent verification**: a PostFader read, a render or a measurement. A task status of “completed” only means that the steps were executed, not that the track is good.
