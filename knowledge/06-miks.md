# Mix

## Order of work (practice; order after beatstorapon)
1. **Level and panorama balance** without plug-ins. Start with kick and bass, then the leading element (lead or vocal), then the rest.
2. **Choose the owner of the low end**: kick or bass dominates at 40–60 Hz, the other one gives way.
3. **Cut only proven conflicts** (`mix_masking_recommendations`, `audio_analyze_masking`). Do not EQ everything as a precaution.
4. **Dynamics control**: compression and sidechain.
5. **Space**: reverb and delay through sends.
6. **Comparison with the reference at matched loudness.**
7. **Leave headroom for mastering**: avoid unintended clipping. −6 dBFS is a possible working point, not a mandatory standard. Note which master bus processors are part of the intended sound.

## Gain staging (practice)
- Tracks around −18 dBFS RMS (about −12 dBFS peak) give headroom and let hardware-modelling plug-ins work properly.
- Tool: `mix_create_gain_stage_plan`. Changes are applied by `fl_set_mixer_volume_db`, always with a read after the change.
- Master: peaks from −6 to −3 dBFS before mastering.

## Frequency map (Produce Like A Pro, practice)
| Range | Character | Typical action |
|---|---|---|
| < 30 Hz | rumble, inaudible | remove unwanted rumble after checking; do not filter every track automatically |
| 40–60 Hz | “bottom” of kick and sub | one owner |
| 50–80 Hz | “bottom” of bass and kick | |
| 120–240 Hz | fullness, snare “fatness” | |
| 200–500 Hz | mud, booming, “boxy” (kick ~400 Hz “hollow”) | narrow cuts on too many tracks |
| 500 Hz–1 kHz | “honk”, nasality | |
| 2–5 kHz | presence, clarity; kick attack 3–5 kHz | carefully, harshness comes easily |
| 4–8 kHz | sibilants (vocal 4–7 kHz), harshness | de-esser, dynamic EQ |
| 6–10 kHz | hi-hat sizzle | |
| 10–15 kHz | air | wide, gentle shelf |

Match the width and size of a correction to the problem. The direction of an EQ move does not follow from the table or from an “always cut narrow” rule. Compare at matched loudness.

## Kick and bass (Armada Music University)
- **Mono low end.** Kick in mono. On the bass, EQ in mid/side mode with a low cut on the side channel at 120 Hz. The 50–120 Hz core stays in the middle.
- **Sidechain.** A compressor on the bass keyed by the kick, hard attack, release such that the bass returns as the kick decays. The alternative is an LFO or volume shaper with a 4/4 pattern, or manual automation. In FL: on the kick channel enable a “sidechain” send to the bass channel, and in Fruity Limiter (COMP mode) on the bass select that sidechain as the input.
- **Tuning a tonal kick** is worth considering if its long tail collides with the bass. A short or noisy kick does not require tuning.
- **Trimming and crossfades** where kick and bass overlap. Do not cut off the whole sub tail of the kick.
- **Phase.** Check with an oscilloscope or mono correlation. To align, prefer a small delay over flipping the phase.

## Compression (practice)
- Drum groups: 2–4:1, attack 10–30 ms (to let the transient through), release to tempo, 2–4 dB reduction.
- Bass: 3–4:1, 3–6 dB reduction plus sidechain.
- Vocal: 3–4:1, 3–6 dB reduction, sometimes two compressors in series at 2–3 dB each.
- Parallel (New York) compression on drums: heavy compression on a send blended in at 20–40%.

## Stereo and depth
- Mono: kick, sub, bass (low end), lead vocal, snare.
- Wide: pads, supersaws, reverbs, percussion. Hi-hats slightly to the side.
- Check mono compatibility: `audio_analyze_file` reports `stereo.correlation`. A value below about 0.3 is a warning sign.
- Depth: brightness, transients and loudness bring things closer; a low-pass, more reverb and lower level push them back.
- Reverb and delay as sends with a high-pass (200–400 Hz) and a low-pass (6–10 kHz) on the return, so they do not muddy the mix.

## MCP tools for mixing
- Diagnosis: `mix_doctor`, `mix_masking_recommendations`, `audio_analyze_masking`, `mix_reference_recommendations`.
- Plan: `mix_create_plan`, `mix_create_gain_stage_plan`, `processing_plan`.
- Execution (write mode, with a read after the change): `fl_set_mixer_volume_db`, `fl_set_mixer_pan`, `fl_set_track_eq`, `fl_route_channel_to_mixer`, `fl_set_mixer_send`, `plugins_load`, `fl_set_plugin_param`.
- Peak monitoring during playback: `mix_start_peak_watch` and `mix_get_peak_watch`.

## Mix checklist
- [ ] No clipping on channels or master, and the master peaks around −6 dBFS.
- [ ] Mono low end, positive stereo correlation.
- [ ] Kick and bass audible separately on a small speaker (check the master in mono and with a 100 Hz low cut).
- [ ] The leading element is clear in every section.
- [ ] Comparison with the reference at matched loudness (no mastering on the mix).
