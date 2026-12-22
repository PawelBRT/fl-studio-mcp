# Exercise 01 — eight bars: harmony, motif and two basses

An original educational example, 19.10.2026. Not a transcription or a melody of any
of the analysed artists. Related: T01, T02, T03, T06 from chapter 20.
Material to be realised and listened to; not a tested FLP file/preset.

## Units and assumptions

136 BPM, 4/4, eight bars = 32 quarter notes = about 14.12 s. `start_beats`
is counted from zero, the unit is a quarter note. MIDI numbers are authoritative,
because FL and other applications may label octaves differently: MIDI 60 is middle C.
Velocity in this example uses the MIDI scale 1–127; an adapter may require a different scale.
Do not send these numbers without reading the proper contract.

## Chords and voice leading

| Bars | Start in beats | Length | Chord | MIDI numbers |
|---|---:|---:|---|---|
| 1–2 | 0 | 8 | Am | 57, 60, 64 |
| 3–4 | 8 | 8 | F/A | 57, 60, 65 |
| 5–6 | 16 | 8 | C/G | 55, 60, 64 |
| 7–8 | 24 | 8 | G | 55, 59, 62 |

The pad may hold each chord e.g. 7.75 beats, velocity 72; compare with full
legato and adjust the release. The bass plays the roots A–F–C–G, so after adding the bass the name
of the whole sonority need not indicate the inversion of the pad part itself.

Variant for comparison: the same chords in root position, in a similar register,
without changing the rhythm. First judge the movement of the top voice, then the whole harmony.

## Original motif and its answer

| Bar | Events: global start / MIDI / length in beats |
|---|---|
| 1 | 0 / 76 / 1; 1.5 / 72 / 0.5 |
| 2 | 4 / 71 / 0.5; 4.5 / 72 / 0.5; 5 / 69 / 1 |
| 3 | 8 / 69 / 1; 9.5 / 72 / 0.5 |
| 4 | 12 / 76 / 0.5; 12.5 / 77 / 0.5; 13 / 72 / 1 |
| 5 | 16 / 67 / 1; 17.5 / 76 / 0.5 |
| 6 | 20 / 74 / 0.5; 20.5 / 76 / 0.5; 21 / 72 / 1 |
| 7 | 24 / 74 / 1; 25.5 / 71 / 0.5 |
| 8 | 28 / 69 / 0.5; 28.5 / 71 / 0.5; 29 / 67 / 1 |

Starting velocity 88. Keep the written rests. B over Am, E over F, D over C
and A over G are here deliberate short tensions/passing tones — check them
by listening, do not remove them automatically because they are not part of the triad.
The phrase ends on G in the G chord; the return to Am starts the next cycle.
This is not a full cadence resolved to the tonic at the end of the eighth bar.

## Kick and bass A/B

Kick: at starts 0, 1, 2, 3 of each bar. One chosen sample, constant level.
We assume no MIDI percussion mapping: in the Channel Rack the kick may be a separate
Sampler, not GM note 36 in a percussion instrument.

Bass roots for successive pairs of bars: **45, 41, 36, 43** (A, F, C, G).

- **A — offbeat:** in each bar local starts 0.5; 1.5; 2.5; 3.5,
  length 0.35 beat, velocity 90. 32 notes in total over eight bars.
- **B — rolling:** local starts 0.5; 0.75; 1.5; 1.75; 2.5; 2.75; 3.5; 3.75,
  length 0.18 beat; velocity 90/68 alternating. 64 notes in total.

Choose the variant in the context of the kick. A different number of notes changes energy and level,
so the comparison requires loudness matching. These note times do not yet account for
the preset's release; setting the MIDI length does not guarantee silence in the audio.

## Order of execution by the model

Read the project and the identity of the targets. On a copy prepare separate patterns/roles,
keeping your own numbers assigned by the current session. Do not assume FLEX on
channel 5 or empty inserts. Read the schema of the note/pattern tool.
Enter the chords, motif and one bass variant; read the notes back. Save the second bass
version as independent material, not layered on top of A at the same time.

Initial palette: neutral piano/pad, simple mono bass, short lead.
Do not pick the first FLEX preset without justification. Only after judging the music
apply T13. Play A/B separately, keeping the same kick and comparison level.

## Criteria for completing the exercise

Exact starts/lengths/pitches read back; roles have correct routing;
no bass version accidentally plays in parallel. The version was saved and the FLP
compared within the supported scope. Listening and a separate assessment are attached: whether the motif,
harmony, rests and the kick-to-bass relation work. Without listening the status is
"data prepared", not "professional track completed".
