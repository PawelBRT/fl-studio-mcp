# Sound design from synthesis

This chapter covers synthesis, when it suits the brief. It does not set a global ban on samples. The values are suggestions to be judged by ear; which parameters are available depends on the instrument. Check the installation, polyphony and preset. Do not assume that FLEX or any other instrument will let you edit every stage of synthesis. Do not change unprofiled parameters “blind”. See `12-brzmienia-presety-template.md`.

## Bass: sub + saturated saw
- Sub layer: sine or triangle, an octave lower, mono, no stereo effects.
- Mid layer: saw (1–2 oscillators, light detune 5–10 cents), low-pass 300–800 Hz with an envelope (fast attack, decay 100–250 ms), saturation or distortion after the filter.
- High-pass the mid layer around 100–150 Hz so that it does not double the sub.
- Glide or portamento 20–60 ms in legato lines.

## Supersaw / trance lead
- 7–9 saw voices, moderate detune, wide stereo spread.
- Open low-pass with light resonance, envelope with 5–20 ms attack.
- Chorus or unison, then reverb (send, long) and 1/8 or 3/16 delay (send).
- High-pass the lead around 150–250 Hz to make room for the bass.

## Pluck
- Saw or square, filter envelope with 150–400 ms decay, sustain 0.
- Synced delay (dotted 1/8) and a short reverb.

## Pad
- 2 oscillators (saw and square or wavetable), slow attack (300–1500 ms), long release.
- Low-pass with a slow LFO (0.1–0.5 Hz) or filter automation between sections.
- High-pass around 200–300 Hz when mixed with bass.

## Modular arpeggio (TEKFOLK)
- Short sound (pluck, filtered saw), 1/16 or 1/8 triplet pattern, filter movement from an LFO synced to bars (2–8 bars per cycle).
- Change note length and filter opening between sections instead of adding new instruments.

## “Violin” ostinato without a sample
- Saw with a formant or band-pass filter (1–3 kHz), 5–6 Hz vibrato with delay, short glides between notes.
- Alternative: a violin sample from Loopcloud, if it fits the current brief.

## Drums
- Kick: choose one in Loopcloud (`find_samples` with kick tags, key from `02-harmonia.md`) or synthesize it (sine with a pitch envelope, 150 Hz → 45–55 Hz in 30–80 ms, plus a click).
- Tune the kick to the key (`06-miks.md`). Layer clap and snare with a short reverb.
- Hi-hats: high-passed noise or samples. Vary velocity and add swing.

## Tape saturation / analog character
- Light saturation on groups (drums, bass, synths), not heavy saturation on the master bus.
- Wow/flutter only on individual elements and audibly on purpose.
