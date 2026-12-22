# Production technique cards — instructions and suggestions

Version 1.0, 19.10.2026. Synthesis of 13 chat analyses.
All the steps and values below are our exercises/adaptations, not
original artist presets. The origin of attributions is described in chapter 22.
Each card has a variant and an evaluation criterion; it does not apply to every track.
Execution status via MCP is established separately for the current installation.

## T01 — Composition before preset: harmony and motif

**When:** the track has striking timbres but no memorable idea. Lead:
Guetta (composition), Ottaviani (melody), Armin (theme and variations).

1. Write 4–8 bars on a neutral piano or a simple synthesizer.
2. Choose a tonal centre; name the chords and assign their durations.
3. Build one motif with rests. Note chord tones, passing tones and intentional tensions.
4. Only after judging the phrase, try two timbres on identical MIDI.

**Example:** Am–F–C–G, two bars each, inversions and specific MIDI in
[exercise 01](przyklady/01-harmonia-i-groove.md). Variant: the same bass A as
a pedal point through two chords — check the new function of the sonorities.
**Evaluation:** the motif can be recognised without delay/reverb. Check the end of the phrase
and every long note over a chord change. `harmony_review` points out places to
judge; it does not automatically settle dissonance or compositional quality.

## T02 — Question and answer and an independent countermelody

**When:** lead and arp fight for attention or the second drop copies the first.
Lead: themes of Ottaviani's official course, Armin's arrangement research.

1. Split eight bars into two phrases. The first asks the question, the second changes
   the ending or rhythm and gives a recognisable point of arrival.
2. Place the countermelody first only in the lead's rests, with a different register/attack.
3. In variant B keep the theme notes and change the rhythm of the answer.
4. Compare the theme alone, the answer alone and their sum; cut unnecessary doublings.

**Evaluation:** one main voice is heard. The new line brings a function, not just
loudness. With polyphony check the overlap of release and delay, not only note onsets.

## T03 — Kick and bass: rhythm, envelope, and only then processors

**When:** the low end is muddy or pumping takes the punch out of the kick.
Lead: research on Guetta, Armin and Ottaviani; general production practice.

1. Listen to the kick with the bass at several pitches. Measure/inspect the kick's tail.
2. Make an offbeat variant and a denser variant on the same chord notes.
3. Compare a shorter release with shifting the notes. Do not touch EQ,
   presets, rhythm and levels at the same time — you will lose the information about what helped.
4. If still needed, add ducking. Determine whether it is triggered by the real kick
   or an inaudible ghost trigger. Behaviour in a kick break will differ.
5. In FL: a correct sidechain send → Fruity Limiter COMP → the right input.
   Routing alone without choosing the detector does not prove that ducking works.

**Example:** at 136 BPM a quarter note lasts about 441.18 ms, an eighth 220.59 ms.
This is a time reference, not an automatic compressor release. Compare mono,
transient and sum in the full mix. Do not require matching phase across the whole line
of a pitch-changing bass, or tuning every kick to the tonic.

## T04 — Breakbeat keeping its character

**When:** jungle/DnB, rave or a quiet break layer under techno.
Lead: DJ Hype, Howlett's sampling; our exercise.

1. Identify the transients, original tempo, first downbeat and ghost notes.
2. Keep the original. In a copy in Slicex/Fruity Slicer or prepared audio
   name the slices KICK, SNARE, HAT, GHOST, not only 001–016.
3. Create two bars A/B. B has one changed snare answer or accent.
4. Do not automatically quantise all slices. First compare their timing.
5. If you add a new sub/kick, limit the competing low end of the break and check the sum.

**Evaluation:** no clicks at the boundaries; a readable main snare; ghost notes
stay quieter; the rhythm works at the target tempo. One global stretch does not
fix a varying tempo and drifted transients. MCP `slice_wav` is not
automatically a hit detector or a controller of Slicex regions.

## T05 — Reverse/womp bass as a sound experiment

**When:** a rhythmic “suction” in tech-trance instead of yet another long sub.
Lead: Picotto talks about reverse bass in “Lizard”; the synthesis below is ours.

1. Prepare a short saw/pulse with a filter and light saturation.
2. Variant A: render your own note, reverse the WAV, shape the ends.
3. Variant B: make a volume/filter swell in the synthesizer without reverse audio.
4. Insert between kick hits and fit it to the kick's real tail.
5. Test two notes a few semitones apart — transposing a sample can
   change its length; stretch and pitch are separate decisions.

**Evaluation:** the swelling effect is audible, the ends do not click, the kick still has
attack. Reversing a sample is not proof of recreating the original instrument.

## T06 — Layering by function

**When:** the lead needs attack, body or space, not another copy.
Lead: Ottaviani/Armin; functional adaptation.

1. Choose one base timbre. Name what is missing: attack, body, width or answer.
2. Add only the layer that fills the gap. Variant A stays without it.
3. Set the register, envelope, width and level of each role. The sub does not have to
   inherit stereo from the lead; the width layer does not have to play low.
4. Test the mono sum and muting each layer at comparable loudness.

**Evaluation:** you can justify every layer. If only a level increase makes the difference,
improve the base timbre. Two independent melodies are T02, not ordinary layering.

## T07 — Resampling your own material

**When:** we want our own sound instead of a factory loop.
Lead: Bangalter's direct interview about processing/bounce, research on Daft Punk,
Howlett and Bicep. We do not recreate a hardware session 1:1.

1. Record your own two-bar chords, riff or percussion. Save the source MIDI/preset.
2. Make three prints: dry, filter+phaser, filter+saturation. Match the loudness for comparison.
3. Pick an interesting fragment and play a new rhythm with it. Keep the slice map.
4. A second pass may process the first, but must not overwrite it.
5. Record tempo, root note, length, effect versions and source origin.

**Evaluation:** the new audio brings a specific quality; there are no accidentally cut
tails or level changes mistaken for improvement. Rendering for resampling requires
a working export path; do not declare it based on the plan alone.

## T08 — Filter and layer presence as arrangement

**When:** a hypnotic groove should develop without swapping the instrumentation.
Lead: research on Daft Punk, Picotto, Hawtin; original experiment.

Lay out 32 bars from one palette. 1–8: limited top end of the motif; 9–16: gradual
filter opening; 17–24: full timbre and an extra accent; 25–32: withdrawing one
role and a short echo at the end. Change one main parameter per phrase.

**Evaluation:** a change of direction is audible despite the same melody. Resonance and saturation
do not cause an unintended jump in level. Do not copy a fixed cutoff
frequency between plug-ins — their ranges/scales differ.

## T09 — Micro-editing and a transition without a new riser

**When:** the last bar of a phrase should announce a change.
Lead: BT and sampling in the research; our recipe, not a transcription.

In the last bar use an existing hit: two eighth-note repeats,
two sixteenth-note ones, then a rest or a ring-out. Keep a clear phrase boundary.
In another variant remove only the final eighth of the kick; do not change all the percussion.
For audio apply suitable short fades, leaving the natural transient.

**Evaluation:** the groove returns at the intended spot; no clicks and no
overlapping tails. Shortening a clip does not guarantee silence in send effects.
In a Pattern Clip offsets are ticks, in an Audio Clip they have different semantics — do not mix them up.

## T10 — Announcing the theme and climax through contrast

**When:** all elements appear from the start or the drop changes nothing.
Lead: Armin's public lesson “Arranging”; Guetta in the research.

1. Show the rhythm/bass notes of the progression without the full lead.
2. In the next section reveal a fragment of the pluck. Leave the full theme for later.
3. Before the climax take away one role or limit the band/tail of effects.
4. In variant B change the moment of harmonic resolution instead of pushing the Master.

**Evaluation:** the climax restores musical information or contrast, not just
a higher level. Do not permanently apply −2/−4 dB, 95 Hz or the same chord:
these are examples from specific sessions, not rules for all genres.

## T11 — A recorded jam and editing instead of programming every change

**When:** the groove works but the arrangement is mechanical.
Lead: Cox's direct interview from 2022; research on Hawtin.

1. Prepare 4–6 roles with a working balance and several percussion variants.
2. Set a limited take time, e.g. 3 minutes; record separate sources or
   automation to keep editability. Do not confuse MIDI clock and audio with notes.
3. Perform mutes, filter and accent changes. Do not fix every small unevenness.
4. Mark the 2–3 best fragments and edit a sketch, only then refine the DJ form.

**Evaluation:** the recording routing creates no feedback loop; the tracks share a start;
valuable unexpected changes stay. Do not assume automatic recording
via MCP unless there is a confirmed tool and an actual output file.

## T12 — A sampled voice as a rhythmic answer

**When:** a short vocal hook, jungle, French house or an original transition.
Lead: Hype's rhythmic approach to scratching; research on Daft Punk.

Record your own two to four words. Cut the syllables, keeping consonants and breath
if they serve the phrase. Lay out the answer in a gap of the bass/snare. A second variant may
use a vocoder: a separate voice source (modulator) and a synthesizer with notes (carrier).
Scratch, talkbox, vocoder and pitch correction are different processes.

**Evaluation:** text/rhythm works in context; no unintended drift of tempo,
key and formants. A whole vocal needs anchors at the start, middle and end
of the phrase, not only setting the clip start on the grid.

## T13 — Choosing a timbre and a functional plug-in substitute

**When:** a preset inherited from an old project does not fit the new role.
Lead: the plug-ins chat; an earlier real Astronomic/Growler mistake.

1. Describe the role, range, mono/poly, attack/release, brightness, modulations and context.
2. Read the local instrument/preset. A product atlas does not prove installation.
3. Choose two candidates, use the same phrase and match listening levels.
4. Keep the user's deliberate choices within their scope. Do not change presets
   just because a recommendation from history has a better ranking score.

**Examples of functions:** wavetable/modulations → local Vital/Surge or another
checked instrument; simple sub → 3xOsc; ducking → Limiter COMP or explicit
volume automation; reverb/delay → local native effects. A native FL tool
is not a “free VST”, and its availability depends on the licence/edition.
TDR Nova is not a full Trackspacer, Supermassive is not a faithful replacement for
VintageVerb, 3xOsc does not automatically reproduce the behaviour of the TB-303 sequencer.

**Evaluation:** the timbre fits the mix, the feature set is sufficient, the preset can be
reloaded. Buy something new only after the missing function has been identified.

## T14 — Reference, balance, mastering and honest evaluation

**When:** a finished sketch needs evaluation or preparation for mastering.

Choose a specific reference version and the role of the comparison: low end, density, structure,
space. Listen outside your own mastering chain and at matched
loudness. Check mono, transients, bass, tails and readability of the motif/vocal.
Spectrum/LUFS/peak analysis describes the signal, not the quality of composition or a VST's identity.
Record the true peak measurement method; do not describe an estimate as a certified result.

**Evaluation:** file, mix and music have separate statuses. A fixed −14 LUFS or
a −6 dBFS premix are not universal targets. If export/mastering does not yet
work in a given environment, do not mark the task as ready for release.
