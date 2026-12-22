# Research of references, sheet music, MIDI and original sounds

A procedure for models and people learning production. It requires real research;
merely generating queries is not searching for sources.

## What we settle before analysis

Artist, title, exact version (radio/extended/remix/remaster), file or URL,
timestamp and the trait the user is interested in. Different releases may have
a different tempo, structure, vocal, tuning and master. A full hash identifies a local file.

## Two parallel tracks

1. Analysis of the recording: phrases, groove, notes, harmony, bass, envelope, register,
   brightness, modulation and effects. Record the uncertainty of transcription and separation.
2. Source research: release and publisher credits, producer/engineer interview,
   official breakdown, published project/stems/MIDI, sheet music, educational remake.

Example queries: artist + title + version + "producer interview", "making of",
"project breakdown", "MIDI", "sheet music", "synth preset". Also use the artist's
language and producers' names. In the `reference_research_plan` tool you get
a brief for selected fragments; the model performs the search in a browser.

## Hierarchy of evidence

- An author's statement about a specific track/preset, or the original project: strong evidence
  for that version, but note the date and exact scope of the statement.
- Credits confirm authorship/performance on a given release, not all the equipment.
- A remake/tutorial shows a way to get a similar sound, it does not prove
  the instrument of the original recording.
- A list of studio/artist gear does not prove that every device was used on this track.
- Recognizing a sound by ear/model is a hypothesis to be compared A/B.

For a claim record: content, source and fragment/timestamp, date checked,
track version, confirmed/reported/hypothesis/unknown, and what would refute it.
Keep conflicting information with its provenance; do not pick the one that sounds confident.

## Can the exact plug-in be named from an MP3?

You can describe traits and narrow down the sound family. The same waveform can arise
in different synthesizers, be a sample or a layer; effects, the mix and a lossy codec
remove some of the clues. An MP3 alone carries no unambiguous plug-in identifier.
Exact identification requires additional evidence. A report should separate:

1. a source confirmed by a document;
2. the synthesis family and traits estimated from the sound;
3. a proposed locally available instrument and method of reconstruction;
4. the degree of similarity by ear and the remaining differences.

Example sound brief: a short bright chord, fast attack, falling filter,
slightly detuned components, accents off the beat. That is enough for a sensible
search for a patch; it does not justify naming a specific hardware model.

## MIDI and sheet music from the internet

Check the source and download terms; do not buy without being asked. A MIDI backing track,
a fan transcription and an original session export are different materials. Before importing:

- agreement of version, meter, tempo and phrase start;
- mapping of tracks, channels, drums, program changes and transposition;
- whether the file contains chords/melody/bass, or only one voice;
- wrong/duplicated notes, velocity, sustain, pitch bend and lengths;
- listening to the motif at the expected place in the reference.

MIDI does not automatically contain the original preset, effects or real
vocal. The current FLP importer does not preserve every possible automation/CC from SMF;
check the supported scope and record omitted information.

## Creatively combining three or four references

State the range and role: A 00:35–00:51 groove, B 01:10–01:26 tension, C 02:00–02:16
bass timbre, D 00:45–01:00 counter-melody function. Then build a coherent new brief:
one target tempo, a harmony/melody relationship, one rhythmic core and a palette of roles.
First a short variant, then the full form. Do not layer unchanged fragments
just because they have a similar BPM/Camelot. An “inspiration” goal requires your own musical
decisions; a “reconstruction” goal requires an explicit scope of fidelity.
