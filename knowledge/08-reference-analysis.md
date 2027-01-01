# Reference track analysis

Goal: understand how a good track is built and carry those lessons over to your own, not copy it.

## Procedure (MCP tools)
1. **File**: the highest quality, a purchased WAV or FLAC, not a capture from streaming. Lossy files sound about 0.8–1 dB louder (Sonarworks).
2. **Whole-track measurement**: `audio_analyze` `loudness` gives LUFS, TP, LRA, bands, stereo and dynamics.
3. **Tempo and key**: `audio_analyze` `tempo_key`, then confirmation by ear and noting the Camelot code.
4. **Structure**: `plan_check` `structure` with the given BPM and first-bar offset. The result is energy per bar, bands (sub, bass, mids, highs) per bar, section boundaries (energy changes on 8-bar boundaries) and suggested labels.
5. **Melody and hook**: write them down by ear.
6. **Reference map**: fill in the template below and save it in `references/<artist - title>.md`.

## What to listen for (Sonarworks, practice)
- **Low end**: who carries the sub (kick or bass), how they sit together, how much there is below 40 Hz.
- **Leading element**: on top or inside the mix, how bright.
- **Tonal balance**: bands relative to each other (compare `spectrum.bands`).
- **Width**: what is wide, what is mono.
- **Dynamics**: how much louder the drop is than the breakdown (short-term LUFS and energy per bar), how squashed the whole recording is (crest factor, LRA).
- **Arrangement**: what enters and leaves at the boundaries, how transitions are built (subtraction? filter? harmony?).

**Always compare at matched loudness.** A commercial master can be about 9 dB louder than a working mix (Sonarworks).

## Reference map template
```
# <Artist – Title>  (file, sha256)
BPM: ...   Key: ... (Camelot ...)   Length: ... bars
LUFS int: ...  TP: ...  LRA: ...  crest: ...  correlation: ...
Bands (energy_share): sub ... low ... low_mid ... mid ... high_mid ... presence ... air ...

| Bars | Section | Energy 1–10 | What plays / what changes | Transition |
|---|---|---|---|---|
| 1–16 | Intro | 3 | kick, hh | — |
...

Hook: (description, rhythm, range, how many bars)
Progression: (degrees)
Lessons to carry over (max 5):
1. ...
What NOT to copy: ...
```

## Pitfalls
- Too many references and losing your own vision. A reference should be a check, not a crutch.
- Judging “by eye” without measurement. Ear fatigue: take breaks and do short A/Bs.
- `plan_check` (bar structure) shows energy changes, not intent. Section labels are hypotheses to be confirmed by ear.
