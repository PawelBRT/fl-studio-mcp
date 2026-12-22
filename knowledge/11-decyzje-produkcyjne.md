# Production decisions: from brief to verified listening

Status: a general guide and quality specification, not a report of finished MCP features.
The procedures below are an engineering/musical proposal. The model should carry out the supported
stages and point out missing evidence, instead of announcing a professional result on the basis
of a completed status alone.

## 1. Separate three kinds of knowledge

- Theory and craft: intervals, chords, voice leading, rhythm, instrumentation,
  synthesis, arrangement, mixing. Common to all projects.
- Example/reference: a specific file, version, full hash, measurement tool and
  parameters, phrase map and uncertainties. This describes a recording, it is not a universal recipe.
- Brief/profile: the goal of the track and the user's conscious preferences. Confirm the scope;
  an earlier stylistic experiment is not a favourite genre.

The arrangement can be modelled on the functions of the reference's sections: tension, number of layers,
vocal–instrument relationship, phrase lengths. Proportions must be fitted to the new melody
and lyrics. Do not automatically carry over all the bars of one track.

## 2. Build harmony that supports the melody

Implementation notation: international names B/Bb (Polish H/B), MIDI C4=60.
Count an interval as the difference of MIDI numbers; the octave FL displays may have a different label.

| Chord | Semitones from the root | Example on C |
|---|---|---|
| major | 0, 4, 7 | C E G |
| minor | 0, 3, 7 | C Eb G |
| diminished | 0, 3, 6 | C Eb Gb |
| sus2 / sus4 | 0, 2, 7 / 0, 5, 7 | C D G / C F G |
| maj7 / m7 / 7 | 0,4,7,11 / 0,3,7,10 / 0,4,7,10 | C E G B / C Eb G Bb / C E G Bb |

1. Settle the melody or motif and its long/accented notes. Key detection
   gives candidates, not an obligation to use all the chords of one scale.
2. Propose 2–3 progressions with a tension/resolution function and harmonic rhythm.
   When a vocal already exists, start from its important notes during each chord.
3. Passing tones, suspensions and chromaticism are permitted. Compatibility does not
   mean forcing every melody note to be a member of the current triad.
4. Write out concrete voices and registers. Am A3–C4–E4 → F A3–C4–F4 keeps A/C
   and moves one voice by a semitone. This is an example of economical movement, not the only option.
5. Inversions change the lowest note of the chord; open/close voicing changes
   the spacing of voices. Choose spacing to fit register and timbre; do not always force a tight pad.
6. The bass may play the root, an inversion, a pedal or a passing line. Check its relationship with
   the kick and vocal. “In the same key” does not guarantee a good combination.
7. Check instrument monophony, preset transposition, range and polyphony before
   rendering. A chord on a monophonic bass is not a test of a correct chord pad.

Source for chord basics and further lessons (inversions/voicing):
[Ableton Learning Music](https://learningmusic.ableton.com/chords/chords.html).
The numeric examples above are our own theory examples to be reproduced in MIDI.

## 3. Seat the vocal as a phrase, not an arbitrary snippet

This stage is required before duplicating the vocal across the whole arrangement.

1. Identify the exact version of the source and stems. A track title does not prove that
   two files come from the same generation or have the same tempo or tuning.
2. Listen to a complete musical sentence. Mark its start, pick-up, accented
   syllable, end and decay. The start of the file need not be the start of a bar.
3. Set several corresponding rhythmic points: at the start,
   in the middle and at the end of the phrase. A constant offset suggests a position error;
   a growing error suggests a different tempo; a varying error requires local warping.
4. For a constant tempo the starting map is:
   `t_target = anchor_target + (t_source - anchor_source) * BPM_source / BPM_target`.
   This is a map calculation, not the execution of a stretch. A variable tempo needs a
   multi-anchor map. Do not rigidly quantize every syllable to the grid.
5. Fit the vocal melody to the course of the chords, not only to the global key.
   Consider changing the harmonization or fragment before aggressive pitch correction.
6. Keep time stretching separate from transposition. After processing check formants,
   consonants and sibilants. Place cuts and gentle fades with the phrase in mind;
   do not cut off a breath or the end of a word just to get a full bar.
7. Mute the original mix and unnecessary copies of the vocal. Check bleed of bass,
   chords and drums in the stem, and unintended clip overlaps.
8. Render a short fragment of “vocal + new harmony + rhythm” and listen to it in
   context. Only then make the full arrangement. Save the anchors and parameters.

FL has tools for stretch/pitch/formants, but their presence in the program does not
mean automatic control through our MCP. Check the executor and the verification.
Source: [Image-Line — Stretch / Pitch](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/plugins/editortool_stretch.htm).

## 4. Quality gate before moving on

| Stage | Required evidence | What is not enough |
|---|---|---|
| analysis | file/method, anchors, uncertainty | a BPM/key label alone |
| harmony | notes and voices, relationship to melody, listening | a progression name or Camelot |
| sound | correct preset, range/polyphony, short render | the synthesizer being present |
| vocal | phrase, timing at several points, harmonic compatibility | a clip in the “right” bar |
| arrangement | readable section functions, contrasts, control of repetition | number of clips and FLP length |
| mix/master | A/B listening, measurements, no unintended artifacts | LUFS or spectrum alone |

Do not assume that theory picks the only correct music. Record variants and the reason for
the choice. A render that nobody has listened to is an artifact to be judged, not a finished success.

## 5. From guide to enforced workflow

The target application should keep a project manifest: the brief and its version,
files and full hashes, a tempo/key map with uncertainty, a chord and phrase grid,
instrument roles, processing parameters and test evidence. Critical stages
must be controlled by code (preflight and report), because merely reading Markdown
does not stop a model from fitting a vocal wrongly. This manifest and all
automatic gates are a development plan, not a current feature of `arrangement_build`.
