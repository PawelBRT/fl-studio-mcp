# Blueprints — from instructions to future FL Studio templates

19.10.2026. Status: **conceptual specifications and exercises, not finished FLP/FST files**.
Synthesis of the analyses from chapter 19. These are not original projects or exact maps of
artists' tracks. The goal is a reproducible organisation and the ability to change the music,
not an identical hook in every new track. The examples assume 4/4 and a constant tempo.

The data of the six section maps is also stored in [blueprinty-1.0.json](przyklady/blueprinty-1.0.json)
for further use. It is a documentation format, **not** input for
`arrangement_build` or a runnable broker recipe. It is still necessary to
connect real assets, patterns, targets and available operations.

## Three separate layers

1. **Studio Base:** channel roles, verified routing, reference, saving and measurement.
   Without a mandatory key, melody, chosen sound or limiter.
2. **Arrangement blueprint:** section lengths and functions, role palette, variations,
   transition methods. Can be applied to existing material.
3. **Educational example:** specific own notes/audio and settings for comparisons.
   It is not loaded into every project by default.

## Shared technical base

Roles: KICK, DRUMS, PERC, SUB, MID_BASS, CHORDS, LEAD, RESPONSE, PAD, VOCAL,
ATMOS, FX. Not every one is needed in every project. Channel/insert numbers
are assigned only after checking the session; a Playlist number is not a mixer number.

Example graph: sources → DRUM/BASS/MUSIC/VOCAL BUS → PREMASTER → MASTER.
FX returns also have one explicit path to the sum. A source routed to a BUS
should not unknowingly play a second time straight to Master. A ghost sidechain
drives the detector but does not reach the output audibly. The reference should bypass
the processing of your own track and must not accidentally enter the export.
If processors are on Master, sending the reference output to Master will not bypass them:
you must use another verified monitoring path or move your own
processing to PREMASTER, leaving a safe listening path.

## B01 — Melodic extended trance

Method inspirations: Ottaviani + Armin, T01/T02/T03/T06/T10. An original shortening
to 176 bars instead of automatically using every 192-bar example.
136 BPM → **310.59 s, about 5:11**, without the render tail.

| Bars | Function | Development |
|---|---|---|
| 1–16 | DJ intro | rhythm, little dominant harmony |
| 17–48 | Groove | bass, a hint of notes/progression, short pluck |
| 49–64 | Theme A | recognisable phrase, without all layers at once |
| 65–96 | Breakdown | harmony, fuller theme, contrast of register and density |
| 97–112 | Tension | answer/pulse, controlled space tail |
| 113–144 | Climax | full groove, theme and a later variant of the answer |
| 145–176 | DJ outro | removing melody, a clear rhythm remains |

Test: the theme works without FX; lead and answer have separate functions; intro/outro
leave room for the second record. Does not force artists' tunings or presets.

## B02 — Groove techno / tech-trance

Method inspirations: Cox — jam, Picotto — bass character and contrast,
T03/T05/T08/T09/T11. 134 BPM, **192 bars, 343.88 s ≈ 5:44**.

| Bars | Function | Development |
|---|---|---|
| 1–16 | Intro | kick and selected accents |
| 17–32 | Bass | one characteristic rhythm |
| 33–64 | Groove A | riff, filtering, micro-changes |
| 65–96 | Evolution | percussion or envelope variant, not another random lead |
| 97–112 | Reduction | deliberate limiting of one role, movement preserved |
| 113–144 | Groove B | best fragment of the variant/jam |
| 145–176 | Mutation | new accent or answer of an existing motif |
| 177–192 | Outro | rhythmic space for mixing |

Test: a fragment without the lead sustains the groove on its own. The tech-trance variant may have
a longer break and womp, but this is not required for groove techno.

## B03 — French house / sample laboratory

Method inspirations: different eras of Daft Punk; we do not mix them automatically.
T07/T08/T09/T12. 128 BPM, **176 bars, 330 s = 5:30**.

| Bars | Function |
|---|---|
| 1–16 | Percussion intro |
| 17–32 | Bass and groove |
| 33–64 | Main sampled motif, filter evolution |
| 65–80 | Break, change of source combination |
| 81–112 | Return with a different answer or articulation |
| 113–128 | Rhythm/slice variant |
| 129–144 | Groove finale |
| 145–176 | DJ outro |

Test: samples come from named sources, slices are reproducible, filter and
compression do not take away the rhythm. An organic variant keeps the performance dynamics;
it does not require heavy pumping just because the inspiration is Daft Punk.

## B04 — Jungle / breakbeat remix

Method inspiration: Hype, T04/T09/T12. 174 BPM, **224 bars, 308.97 s ≈ 5:09**.

| Bars | Function |
|---|---|
| 1–32 | Break/percussion intro |
| 33–48 | Bass and sample teaser |
| 49–96 | Main section A, break A/B |
| 97–112 | Variation, snare/scratch answers |
| 113–128 | Contrast |
| 129–176 | Section B, different bass phrasing |
| 177–192 | Slice variation |
| 193–224 | Percussion outro |

Test: break tempo and half/double-time checked; ghost notes and attacks
preserved; short vocals answer the rhythm instead of covering the main snare.

## B05 — Dark club / future-rave study

Method inspiration: research on Guetta, T01/T03/T06/T10. **128 BPM, 160 bars,
300 s = 5:00**. This is an original map, not “Titanium” copied onto the Playlist.

| Bars | Function |
|---|---|
| 1–16 | DJ intro |
| 17–32 | Groove and short motif |
| 33–48 | Breakdown |
| 49–64 | Tension through rhythm/harmony |
| 65–80 | Drop A |
| 81–96 | Articulation variant |
| 97–112 | Main contrast |
| 113–128 | Drop B with a defined change |
| 129–160 | DJ outro |

Test: controlled dry/wet, the large space does not hide the attack. Cutting the kick
does not have to switch off ghost ducking; record which behaviour was chosen.

## B06 — Longer vocal trance, Playa de Ibiza reference

Only a proposal from a chat about a specific Extended Mix. **138 BPM, 240 bars,
417.39 s ≈ 6:57**. A matching length does not prove an identical map.

| Bars | Function |
|---|---|
| 1–32 | Intro |
| 33–64 | Groove |
| 65–80 | Motif announcement |
| 81–112 | Breakdown and vocal |
| 113–128 | Return of the pulse |
| 129–160 | Climax A |
| 161–176 | Contrast |
| 177–208 | Climax B |
| 209–240 | Outro |

Test: identity of the reference version and the grid confirmed on audio; the vocal has
anchors at start/middle/end and an assessment of its relation to the chords. Do not assign it
Spire or Fm as a certain feature of the original without suitable evidence.

## Conversion and adaptation rules

For 4/4 and constant BPM: `seconds = number_of_bars × 4 × 60 / BPM`.
Start of bar N: `(N−1) × 4 × 60 / BPM`. The end of the range 17–32 falls at
the start of bar 33. An export adds any effect tail.
A tempo change, pickup or tempo map requires a different calculation.
The 1–10 energy scale in old charts is a conceptual model, not LUFS.

Do not try to shorten a track solely by raising BPM. When extending the form,
plan the phrase development; duplicating a clip will not compose new material.

## Link to MCP — check the contract before execution

| Stage | Existing entry point | What still needs confirming |
|---|---|---|
| Finding instructions | local/kb_search and kb_read | the card fits the brief |
| Discovering functions | local/capability_search, studio_tools | platform, schema and live evidence |
| Material/tempo/anchors | production_preflight, audio_prepare | declared BPM and anchors are not a measurement |
| Harmony | harmony_review | resolving tensions by listening |
| Palette | sound_selection_inventory/plan/apply | actual target, preset and listening |
| Offline arrangement | local/arrangement_build | does not open the FLP file itself; separate validation |
| Saving the next version | postfader/fl_save_new_version | active session/bridge, save conditions |
| FLP comparison | local/project_verify | explicit not_compared; does not judge music |
| Listening/export | the currently confirmed path of the given workstation | opening/rendering without the desktop still needs work; do not mark as done |

These are navigation points, not ready JSON to send or a new broker
recipe. Patcher/Slicex/Project Bones and specialised Loopcloud functions
may require an additional adapter. Do not equate a catalogue search of
samples with running Jamahook AI Search in the application.

## When a blueprint becomes a ready template

Required: FL and plug-in versions, a manifest of dependencies/assets, preset sources,
a routing graph without doublings, maps of actual targets/parameters and macros,
working save–open–playback on the target workstation, a short control render,
a compliance and listening report. A test in a new folder/user shows no
dependencies on private absolute paths. In addition, no samples without
an appropriate licence, no missing plug-ins and no unintended trial versions.

Proposed package: FLP + presets in native formats + own test MIDI
and audio + manifest + README + results. Do not produce a fake FST file by
changing the JSON extension. Order: a light Studio Base, one tested blueprint,
then variants; not six unverified FLPs at once.
