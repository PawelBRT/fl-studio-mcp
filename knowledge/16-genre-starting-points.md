# Genre starting points: exact grooves to build on

Eight short grooves with exact steps, bass notes, chords and sounds of FL Studio, in the notation that `music_validate` and `music_run` read (`steps`).
They were written for this project from common practice; where a page gave a number, it stands in the sources at the end. Each one was built, rendered and measured with this server (drum and bass before its last change, see there); a measurement is not a listening verdict.

**A groove here is a place to start, not a track.** Before you show anything to the user, change at least three things: the bass rhythm, the chords or the key, one drum
sound, the place of the ghosts, the figure on top. Two tracks for the same user never start from the same block unchanged.

## How to use a block

1. Read the brief and choose the nearest block. Take the drums and the idea of the bass; write the figure on top yourself.
2. `flp starter_template` with the tempo and the `sounds` of the block (or your own template), then `music_validate`, then `music_run` with `loop: true`.
3. Let the user hear the loop first. Only an accepted loop grows into a track (`04-arrangement.md`): the same material, taken away and brought back in blocks of 8 bars.

## The notation

One step is a sixteenth; quarter notes are steps 1, 5, 9 and 13. The text repeats until the pattern is full, `|` and spaces between bars are ignored.

| Text | Meaning |
|---|---|
| `x` `X` `o` `.` | drums: hit, accent, ghost, nothing |
| `41` `41!` `41?` | pitched parts, one word per step: a MIDI number, loud, quiet (60 is middle C, C5 in FL Studio) |
| `57+60+64` | a chord |
| `-` | holds the note before it; `.` is a rest |

A part in a plan: `{"role": "hat", "pattern_bars": 4, "steps": "..x...x...x...x.", "swing": 57}`. Options of a part with `steps`: `swing` 50 to 75 (where the second sixteenth of each
pair falls: 50 straight, 66 triplet), `gate` (how much of its steps a note sounds: 0.9, drums 0.5), `step_beats` (0.25; 0.125 for hi-hat rolls, 1/6 for triplets). A figure of 3 or 5 steps drifts against the bar by itself.

## House, 124 BPM

The open hi-hat between the kicks carries it; the chords answer the kick instead of doubling it, and four notes on top make the question and the answer. Swing goes on hats and chords, never on the kick.

```groove
tempo 124 | swing 57 | key A minor | bars 4
sounds | kick=Kicks/909 Kick | clap=Percussion/909 Clap | hat=Hats/909 CH 2 | open-hat=Hats/909 OH | bass=Harmless/Basses/Little Twangy AG | stabs=Harmless/Keyboards/Electric Organ 3 GOL | lead=Harmless/Keyboards/Pluck 2 GOL
level | clap 0.51 | hat 0.19 | open-hat 0.18 | bass 0.49 | stabs 0.34 | lead 0.69
kick | x...x...x...x...
clap | ....x.......x... | ....x.......x... | ....x.......x... | ....x.......x..o
hat | o..xo..xo..xo.ox
open-hat | ..x...x...x...x.
bass | . . 33 . . 33 . . . . 33 . . 31 33 . | . . 28 . . 28 . . . . 28 . . 28 31? . | . . 29 . . 29 . . . . 29 . . 28 29 . | . . 26 . . 26 . . . . 26 . . 28 31? .
stabs | . . . 59+60+64+67 . . 59+60+64+67? . . . . 59+60+64+67 . . . . | . . . 59+62+64+67 . . 59+62+64+67? . . . . . . 59+62+64+67? . . | . . . 57+60+64+65 . . 57+60+64+65? . . . . 57+60+64+65 . . . . | . . . 57+60+62+65 . . . . . 57+60+62+65? . . 57+60+62+65 . . .
lead | 76 . . 74 . . 72 . . . . . . . . . | . . . . . . . . 71 . . 72 . . 74? . | 76 . . 74 . . 72 . . . . . . . 69? . | . . . . . . . . 72 . . 71 . . . .
```

Try: move the clap a few milliseconds early; take the first kick of bar 4 away before a change; a filter on the chords that opens over 16 bars.

## Two-step garage, 130 BPM

The missing kick on beats 2 and 4 is the style. Heavy swing on everything but the kick and the snare; the bass plays in the holes.

```groove
tempo 130 | swing 62 | key D minor | bars 4
sounds | kick=Kicks/707 Kick | clap=Snares/909 Rim | hat=Hats/707 CH | open-hat=Hats/808 OH | bass=Sytrus/Bass/Sub bass 2 | stabs=Harmless/Keyboards/LoFi Organ GOL
level | clap 0.32 | hat 0.24 | open-hat 0.23 | bass 0.97 | stabs 0.82
kick | x.........x..... | x......x..x..... | x.........x..... | ...x......x..x..
clap | ....X..o....X... | ....X..o....X.o.
hat | o.xo.ox.o.xo.ox.
open-hat | ................ | ..............x. | ................ | ......x.........
bass | 38 - - . . . . 38 . . 41 - . . . . | . . . 36 . . 38 - - . . . . . 33 . | 34 - - . . . . 34 . . 38 - . . . . | . . . 33 . . 36 - - . . . . 33 36? .
stabs | . . . 60+65+69 . . . . . . . . . . 60+65+69? . | . . . . . . 60+65+69 . . . . . . . . . | . . . 58+62+65 . . . . . . . . . . 58+62+65? . | . . . . . . 60+64+67 . . . . . . . . .
```

Try: a shaker on all sixteenths with uneven velocities, low in the mix; one chopped voice as an answer in bars 2 and 4.

## Drum and bass, 174 BPM

Two hits of the kick in a bar, a third in the last one, a snare on 2 and 4, ghosts around them. The bass stops and starts between them with an accent on the first beat; a short figure on top
answers every second bar. This is the least proven of the eight: its bass and pad were exchanged for sounds that are in tune, with levels worked out from
measurements in another track, so check the balance first. For a softer, liquid version hold the bass notes for half a bar and leave the figure out.

```groove
tempo 174 | swing 50 | key F minor | bars 4
sounds | kick=Kicks/Grv Kick 11 | clap=Snares/909 Snare | hat=Hats/Jung Hat 1 | open-hat=Cymbals/Jung Ride | bass=Sytrus/X SeamlessR/SeamlessR - Reese | pad=Harmless/Pads/EpicPad NUC | lead=Harmless/Keyboards/Pluck 3 GOL
level | clap 0.32 | hat 0.24 | open-hat 1.01 | bass 0.76 | pad 0.48 | lead 0.76
kick | x.........x..... | x.........x..... | x.........x..... | x..x......x.....
clap | ....X..o.o..X... | ....X..o.o..X..o | ....X..o.o..X... | ....X..o.o..X.oo
hat | x.o.x.o.x.o.x.o.
open-hat | ................ | ................ | ................ | ..............o.
bass | 41! - - . 41 . . 44 - . 41 - . 39 41? . | 41! - - . 41 . . . . . 39 - . 39 36 - | 37! - - . 37 . . 41 - . 37 - . 36 37? . | 39! - - . 39 . . . . . 36 - - . 39? -
pad | 60+65+68 - - - - - - - - - - - - - - - | - - - - - - - - - - - - - - - - | 61+65+68 - - - - - - - - - - - - - - - | 60+63+67 - - - - - - - - - - - - - - -
lead | 72 . . . . . 68 . . . 67 . . . . . | . . . . . . . . . . 68 . 67 . 65 . | 72 . . . . . 68 . . . 67 . . . . . | . . . . . . . . . . 63 . 65 . 67? .
```

Try: a real break quietly under the programmed drums, its lows cut; a clean low sine an octave under a bass that moves its filter.

## Boom bap, 90 BPM

A firm snare, plain hats, swing on the hits between the eighths. The bass follows the kick; the sample or the keys leave room for a voice.

```groove
tempo 90 | swing 62 | key C minor | bars 4
sounds | kick=Kicks/Grv Kick Acoustic 01 | clap=Snares/Linn Snare | hat=Hats/Linn CH | open-hat=Hats/Linn OH | bass=Harmless/Basses/Typical E-Bass 1 FG | stabs=Harmless/Keyboards/E-Piano B NUC
level | clap 0.35 | hat 0.26 | open-hat 0.25 | bass 0.54 | stabs 0.58
kick | x......x..x..... | x..x......x..... | x......x..x..... | x..x......x....x
clap | ....X.......X... | ....X.......X..o
hat | x.x.x.x.x.x.x.x. | x.x.x.xox.x.x...
open-hat | ................ | ..............x.
bass | 36 - - . . . . 36 . . 39 - . . . . | 36 - . 36 . . . . . . 39 - . . 43 - | 44 - - . . . . 44 . . 43 - . . . . | 43 - . 43 . . . . . . 38 - . . 35? -
stabs | 58+60+63+67 - - - - - . . . . . . . . . . | . . . . . . 58+60+63+67? - - . . . . . . . | 56+60+63+67 - - - - - . . . . . . . . . . | 59+62+65+67 - - - - - . . . . . . . . . .
```

Try: move all the hats 5 to 15 ms late for a looser feel (the notation cannot do that; write the hats as `notes`, one or two ticks late); play the keys once, render them, and cut the recording into new places; turn everything but the kick down for the first beat of bar 1.

## Lo-fi, 78 BPM

The hits on the beat are exact here; the swing moves only what lies between them. The second kick of odd bars comes a sixteenth after beat 3, in even bars an eighth after it. Dull hats, chords with sevenths and ninths.

```groove
tempo 78 | swing 60 | key C major | bars 4
sounds | kick=Kicks/Filtered Kick | clap=Snares/14in Rim | hat=Hats/Pap CH | open-hat=Hats/Pap OH | bass=Sytrus/Bass/Deep3 | stabs=Sytrus/X Saif Sameer/Plucks/Lounge E.Piano
level | clap 0.56 | hat 0.22 | open-hat 0.98 | bass 0.52 | stabs 0.61
kick | x........x.....o | x.........x..... | x........x.....o | x.........x.....
clap | ....x.......x...
hat | x.o.x.o.x.o.x.o. | x.o.x.o.x.o.x...
open-hat | ................ | ..............o.
bass | 38 - - - . . . . . 38 - - . . . . | 43 - - - . . . . . . 43 - . . 47? - | 36 - - - . . . . . 36 - - . . . . | 45 - - - . . . . . . 43 - . . 40? -
stabs | 53+57+60+64 - - - - - - - - - . . . . . . | . . 53+57+59+64 - - - - - - - . . . . . . | 52+55+59+62 - - - - - - - - - . . . . . . | . . 52+55+57+60 - - - - - - - . . . . . .
```

Try: noise of a record or a room very low under all of it, ducked by the kick; a low pass around 8 kHz on the whole group instead of dull samples.

## Trap, 140 BPM (felt as 70)

The snare falls on beat 3 of every bar. The long 808 is bass and melody at once, so no other part holds notes below 150 Hz; keep the kick short, or duck the 808 under it. The hats tell the story: rolls just before the snare or the bar line.

```groove
tempo 140 | swing 50 | key E minor | bars 4
sounds | kick=Kicks/808 Kick | clap=Snares/808 Snare | hat=Hats/808 CH | open-hat=Hats/808 OH | bass=Sytrus/X Saif Sameer/Basses/Transient Sub | lead=Harmless/Keyboards/Pluck 2 GOL
level | kick 0.8 | clap 0.3 | hat 0.13 | open-hat 0.9 | bass 0.7 | lead 0.6
kick | x.........x..... | x.....x......... | x.........x..x.. | x.....x.........
clap | ........X.......
hat 0.125 | x...x...x...x...x...x...x.x.x.x. | x...x...x.x.xoxox...x...x...x... | x...x...x...x...x...x...x.x.x.x. | x...x...x...x...x.x.x.x.xoxoxoxX
open-hat | ................ | ................ | ................ | ..............o.
bass | 28 - - - - - - . . . 28 - - - - . | 28 - - - - . 31 - - - - - - - . . | 24 - - - - - - . . . 24 - - 26 - . | 26 - - - - . 26 - - - - - - 24? - .
lead | 64 . . . . . 67? . . . . . 66 . . . | 64 . . . . . . . . . . . 59? . . . | 64 . . . . . 67? . . . . . 66 . . . | 62 . . . . . . . . . . . . . . .
```

Try: slide the last note of the 808 into the next one (`porta` or `slide` in `fl_edit_project`); one bar without hats every eight bars.

## Trance, 138 BPM

Kick on the beat, bass between the kicks: three sixteenths of every beat, the first one empty. The chords carry the feeling, the pluck breaks them up.

```groove
tempo 138 | swing 50 | key A minor | bars 4
sounds | kick=Kicks/909 Kick | clap=Percussion/909 Clap | hat=Hats/909 CH 1 | open-hat=Hats/909 OH | bass=Sytrus/X Olbaid/Bass/Bajo Trance 1 | pad=Harmless/Pads/EpicPad NUC | lead=Harmless/Keyboards/Pluck 3 GOL
level | clap 0.51 | hat 0.2 | open-hat 0.18 | bass 0.85 | pad 0.31 | lead 0.57
kick | x...x...x...x...
clap | ....x.......x...
hat | o.oxo.oxo.oxo.ox
open-hat | ..x...x...x...x.
bass | . 33? 33 33? . 33? 33 33? . 33? 33 33? . 33? 33 33? | . 29? 29 29? . 29? 29 29? . 29? 29 29? . 29? 29 29? | . 36? 36 36? . 36? 36 36? . 36? 36 36? . 36? 36 36? | . 31? 31 31? . 31? 31 31? . 31? 31 31? . 31? 31 35?
pad | 57+60+64 - - - - - - - - - - - - - - - | 57+60+65 - - - - - - - - - - - - - - - | 55+60+64 - - - - - - - - - - - - - - - | 55+59+62 - - - - - - - - - - - - - - -
lead | 76! . . 72 . . 69 . 76 . . 72 . . 69? . | 77! . . 72 . . 69 . 77 . . 72 . . 69? . | 76! . . 72 . . 67 . 76 . . 72 . . 67? . | 74! . . 71 . . 67 . 74 . . 71 . . 67? .
```

The pluck plays 3 + 3 + 2 sixteenths: steady, but not square. Try: its filter opens over 32 bars; the kick and the bass stop for 16 bars while the pad stays; the full lead comes only after that.

## Hypnotic techno, 132 BPM

The bass stays on one pitch; a stab with the half step above it, three steps long, slides over the bar; small changes in the hats. No chords, no melody.

```groove
tempo 132 | swing 52 | key F phrygian | bars 6
sounds | kick=Kicks/909 Kick | clap=Percussion/909 Clap | hat=Hats/909 CH 1 | open-hat=Hats/909 OH | bass=Harmless/Basses/Industrial FG | stabs=Harmless/Keyboards/Dancer Pluck FG
level | clap 0.51 | hat 0.2 | open-hat 0.18 | bass 0.43 | stabs 0.51
kick | x...x...x...x...
clap | ................ | ....o.......x...
hat | ..x.o.x...x.o.xo | ..x.o.x.o.x...x.
open-hat | ................ | ................ | ......x.........
bass | . . 29! 29? . . 29 29? . . 29! 29? . 29? 29 .
stabs | 53 . 54?
```

The stab repeats after 3 steps and meets the bar line again only after 3 bars. Try 5 or 7 steps; change one step every 8 bars; let a filter or the reverb send do the rest.

## Chords: names first, then voicings

A chord that suddenly lies lower or higher than its neighbours sticks out, even when it is the right chord. Do not write inversions by hand: `plan_check` with
`{"action": "chords", "chords": ["Am9", "Em7", "Fmaj7", "Dm7"], "key": {"tonic": "A", "mode": "minor"}, "suggest": true}` gives

- `steps`: the notes of each chord, ready for a part, placed so that every voice moves as little as possible, and a `bass` note without big jumps;
- `moved` and `common`: how far the voices went and how many stayed; `notes` names a chord that will stand out;
- `next`: chords that could follow, the nearest first, with what they do; those outside the key come last.

One chord from outside the key per phrase is a colour; several that point to the same other key start to sound like a change of key. A chord plug-in works too: let the user build the progression in it, save it as a MIDI file into the
workspace (Scaler 3: MIDI Capture, Save) and read it with `midi`; then bass and melody are written to those chords.

## Why it sounds like a sketch, and what to add

The right notes struck together four times are still a sketch. What finished tracks do on top of that:

- **Chords are played, not struck.** The same call with `"style": "keys"`, `"broken"` or `"pad"` and `beats_per_chord` returns `notes_for_part`: an open position instead of
  one lump, voices one after another, a softer second touch, a passing note on the way to the next chord. `pad` keeps the common notes down and moves only the others, one by one.
  Use two layers: a pad that holds, and keys or a figure that move above it.
- **The bass is two sounds.** A clean low one with long notes, and a dirty one an octave above it, short, with its own rhythm. The dirty one leaves the lowest octave alone.
  Two dirty sounds that answer each other every bar say more than one that never rests.
- **A figure against the bar.** Three notes, each three eighths long, cut off after four bars so that it starts again with the phrase: until then it begins at another place in the bar each time. Doubled an octave
  above and below, both much softer than the middle.
- **Drums in layers.** Two snares, one for the weight and one for the crack; ghost hits at a fifth to a third of the loudness; hats with four different strengths, not one.
- **A lead that sings.** Short plucks alone sound like an exercise. Hold some notes for three or four beats, move by small steps, let one phrase end higher than it began, and give
  it space: a send to an echo of three sixteenths and one to a reverb. Between the phrases a few single high notes, louder in the echo than dry.
- **A way into the next part.** Two bars before it: a reversed cymbal with noise that climbs, a snare roll that gets louder, the hats stop, then a cymbal on the first beat.
- **Nothing rubs.** `music_validate` warns `SEMITONE_CLASH` when two notes a semitone apart are held together, also in two different parts: change it before you render, unless it is a colour you chose, such as the seventh and the root side by side in a major seventh chord. Plain triads and a
  melody that rests on their notes beat rich chords in three layers. Some bass presets sound a second note of their own; let one play a single C and listen before writing for it.
- **Something changes every four bars**: a layer comes in, a layer leaves, the last snare is doubled.

`flp starter_template` has roles for this: `snare`, `perc`, `sub`, `bass-2`, `arp` and `keys` are added when `sounds` names a sound for them.

To learn a genre from a finished track, open one of FL's demo songs (`Data/Demo projects`) and look at how many layers play at once, where they rest and how long the notes are.
Take the way of working, not the melody.

## Levels to start from

The `level` line of a block is the `level` of each part (`schema_version` 1.1), a multiplier of the volume in the starter project; the kick stays at 1, except where kick and 808 sound together (trap). The values come from a measurement:
at equal levels most blocks went above 0 dBFS, with hats and chords as loud as the kick. They place, against the kick,

- the clap or snare 5 dB lower and the hats 13 dB lower (peak level);
- the bass 3 dB, chords 7 dB, a pad or a lead 9 dB lower (average level).

They fit these sounds only. With other sounds render once with `stems: true`, compare the parts in the same way, correct `level`, render again. Then listen at a very low volume: kick, bass
and the leading figure must still be there. The ear of the user has the last word.

## Settings that several sources agree on

| Job | Start here |
|---|---|
| Compressor on a drum group | about 2:1, slow enough to let the hit through, 2 to 4 dB of reduction |
| Keep the punch of one drum | attack 3 to 10 ms, release over before the next hit |
| Bass ducked by the kick | fast attack, quick release, a few dB per hit; or leave the first sixteenth of the beat empty |
| Voice | corrective EQ, fast compressor about 4:1, de-esser, finishing EQ, in this order; delay and reverb on sends |
| Rumble under a techno kick | send of the kick to a dark reverb, distortion, low pass (100 to 200 Hz), ducked by the kick, mono |
| Low cut | rumble below 30 Hz off the bass; snare from about 100 Hz |
| More than 8 to 10 dB of reduction | stop and look for the cause in the sound or the notes |
| Before a drop | fewer lows, less movement in the melody, more reverb send; everything dry again on the first beat |
| Change in the arrangement | add or remove one part every 16 bars; the drop usually lasts 16 |

## Sources (read 31 December 2026; facts only, in our own words)

- House: musicradar.com, "Beat Building: how to make a classic house beat" (open hat between the kicks, quiet late hats); attackmagazine.com, "Soulful Deep House" (swing 55 to 60), "Deep Tech House" (60 to 65).
- Garage: attackmagazine.com, "Rolling 2-Step" (swing 60 to 65, no kick on the first step of bar 2; our block keeps it in bar 2 and drops it in bar 4).
- Lo-fi: musicradar.com, "How to make fresh lo-fi beats" (places of the kicks). Techno: musicradar.com, "14 tips for producing better techno", "The definitive guide to producing techno".
- Bass: attackmagazine.com, "Low-End Theory: Eight Common Bassline Styles", "Warehouse-Style Rolling Techno Basslines". Rumble: musicradar.com, "Create a rumbling techno kick".
- Mix: musicradar.com, "The beginner's guide to compression", "A mixing chain that'll work on any vocal", "9 ways to create better drum mixes", "Arrangement 101".
- Drum and bass, boom bap, trap and trance: common practice; the pages we read gave no exact steps.
