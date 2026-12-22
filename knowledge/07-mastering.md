# Mastering

## Loudness targets and scope of sources

Playback normalization is not a universal standard for artistic mastering. Choose the level according to the material, purpose and A/B listening; do not apply one value to all genres or automatically make a separate master for every platform.

Checked 2026-10-18: [Spotify for Artists](https://support.spotify.com/nl-en/artists/article/loudness-normalization/) describes Normal −14 LUFS, Loud −11 and Quiet −19. It recommends −14 LUFS integrated and TP below −1 dBTP; for louder masters TP below −2 dBTP. Normalization happens during playback and does not cover all devices/modes. This is Spotify's specific recommendation, not proof of a mandatory level for all music.

The earlier table for other platforms came from a secondary write-up. Do not use it as a current delivery specification without checking the recipient's documentation. Also do not attribute a specific publishing platform to the user without a brief.

Set the working point from short comparisons: preserved transients, clear bass/vocal, no pumping or distortion, correct tails. Measure integrated and short-term LUFS, TP and dynamics; complete this by listening. A club version and a streaming version make sense when the goal and audible differences call for them, not merely different platform names.

## True peak and codecs (Mastering The Mix)
- Sample meters in a DAW do not show inter-sample peaks. After reconstruction in the converter and after encoding to AAC, MP3 or Opus the peak grows.
- Good practice is −1 dBTP. Hits from the loudness war era had +1 to +3 dBTP, and distortion is audible in them.
- In FL set the limiter ceiling so that the **measured** true peak (`audio_analyze_file` → `loudness.true_peak_dbtp`) is ≤ −1 dBTP. A −0.2 dB ceiling alone (as in some guides) is not enough when publishing to streaming.

## Example processors in FL — pick only what is needed
1. **Parametric EQ 2**: correction of a confirmed problem. Do not add a high-pass or a top boost automatically; check the effect on phase, transients and balance.
2. **Saturation** (Fruity Blood Overdrive or Soundgoodizer at a small mix): very light.
3. **Compression** (Maximus multiband or Fruity Limiter in COMP mode): 2:1, 1–2 dB reduction. Faster attack and release in the highs, slower in the lows and mids.
4. **Tonal correction** (Parametric EQ 2): wide, gentle moves, for example an air shelf.
5. **Stereo** (Stereo Shaper): only if needed, never widen the low end.
6. **Limiter** (Fruity Limiter or Maximus): gain to the target LUFS, ceiling set so that the measured true peak is ≤ −1 dBTP.

Loading and parameters: `plugins_load` on Master (requires `allow_master`), parameter map through `plugins_scan_parameters`, changes through `fl_set_plugin_param` and `fl_set_plugin_param_display`. Always one at a time, with a read after every change.

## Mastering loop (procedure for the model)
1. Render the premaster and measure it (`audio_analyze_file`): LUFS, TP, bands, correlation, crest factor.
2. Measure the reference with the same tool (`audio_compare_files`).
3. State the goal in one sentence, for example “−12 LUFS, TP −1, about 1 dB less at 200–400 Hz, low end like the reference”.
4. Make **one** change, render and measure.
5. Listen at matched loudness (turn the reference down to the master's level), not louder-is-better.
6. Compare the variants and stop iterating if there is no improvement. Set a budget of attempts and keep the ability to undo changes; matching LUFS does not replace musical judgement.
7. Record the final numbers in the project note: LUFS, TP, LRA, crest, correlation and the file's sha256.

## Red flags
- `clipped_samples` > 0, TP > −1 dBTP (for streaming), low correlation or a small crest factor that need judging in context (not universal proof of an error), sudden short-term LUFS jumps between sections that do not match the arrangement.
