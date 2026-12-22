# Craft basics: rhythm, harmony, sound, mix

A supplement to the topic chapters, for learning and for planning by the model.
The examples are our own exercises, not transcriptions of commercial tracks.

## Rhythm and time

Tempo describes the speed of the pulse, meter its grouping. BPM and meter are not the
same. In 4/4 a quarter note lasts 60/BPM seconds; a sixteenth is a quarter of that value.
At 120 BPM this gives 0.5 s and 0.125 s. For 6/8 state whether BPM means an eighth,
a quarter or a dotted quarter before you convert MIDI and audio.

Syncopation accents a weaker part of the pulse. Swing shifts selected subdivisions; it is not
simply random displacement of all notes. Micro-timing and velocity should
preserve the relationship of roles: bass, kick, snare/clap, hats and percussion.
A pick-up belongs to the phrase although it starts before its strong “one”.

Exercise: 4 bars of kick on quarters, clap on 2 and 4, hat off the quarter.
Add bass first off the kick, then with one note shared with the kick. Compare
a shorter gate and ducking. Judge groove and clarity, not the number of layers.

## Harmony and voices

An interval is a relationship of pitches, a scale is pitch material, a key is a system
of references around a centre, and a chord is a simultaneity. A scale does not solve the whole
harmonization. A melody may contain passing notes, suspensions and notes outside the scale.

Triads and sevenths are in chapters 02/11. Choose extensions (9, 11, 13)
to fit the melody and register. Do not add all possible extensions at once.
Dense intervals in a low register tend to be less clear because of the interaction of
partials; higher voices and omitting unimportant doublings are arrangement options.

Am–F–C–G exercise:
- variant A: every chord in root position;
- variant B: common tones kept, smallest movement of the other voices;
- variant C: a new top-voice melody and the bass as a separate line.

Write down concrete notes, not just symbols. Use a polyphonic instrument and the
same dynamics. Choose the variant for the vocal/theme, not on the basis of the “popularity
of the progression”. You can also start harmonization from the melody and only then choose chords.

## Motif and form

A motif can be rhythmic, melodic or timbral. Repetition builds recognition;
variation and contrast give direction. Not every section has to get a new melody.
Movement through filter, register, a pause, instrumentation or note length may be enough.
Sections of 8/16/32 bars are a convention, not a law covering all music.

Exercise: from an 8-bar loop prepare three sections, keeping the same parts
but changing the density and the role of the leading element. Then add one harmonic
contrast. Check whether the listener recognizes the return, not just a new loudness.

## Synthesis and articulation

- Subtractive: harmonic source → filter → envelopes/modulation.
- FM: frequency modulation gives a partial structure that depends on the frequency
  and intensity. It can be harmonic or metallic; the name “FM” alone does not choose the timbre.
- Wavetable: choosing and moving between waveforms. Table movement does not replace a note envelope.
- Additive/resynthesis: building or approximating partials; the result still depends on the analysis.
- Sampling/granular: playing back or rebuilding audio fragments with their own articulation.

Attack/decay/sustain/release of amplitude and of the filter are separate parameters. MIDI gate,
release and reverb together determine the real length. Unison and detune increase
density, but may weaken the mono core. Check phase and listen in the mix.

## Level, frequency and dynamics

For amplitude the relation is dB = 20 log10(A2/A1); for power = 10 log10(P2/P1).
Doubling the amplitude is about +6 dB, not a universal “twice as loud”.
RMS, peak, true peak, LUFS and LRA measure different properties. Do not swap their names.

Masking depends on frequency, time, level and material. Before EQ check
the arrangement, octave, envelope and level. Compression changes dynamics; sidechain
makes the control depend on another signal. Ducking time follows from rhythm and envelope,
not from a mandatory value assigned to a whole genre.

Stereo correlation is not the only assessment of space. Since the streaming version
our structure analyzer averages channel power, so as not to mistake anti-phase for silence;
this does not replace a mono compatibility check.

## Digital audio and delivery

Sample rate states the number of samples per second; bit depth concerns the representation
of amplitude. MP3/AAC are lossy codecs, so you will not recover source data
by saving such a file as WAV. For later stages of work prefer as good a
source as possible and limit repeated lossy encoding.

Prepare every publication according to the recipient's requirements. Consider dither when reducing
resolution to a fixed-point format; do not add it again on every
intermediate render. Complete master measurements by listening to the start/end, transitions,
tails and the file after export. Save the project version and dependent samples.

## How the model should learn from the work

Every experiment: hypothesis → A/B variant → the same listening conditions → measurement
→ decision and scope. Also record failures and their cause. Link remarks such as “too harsh”,
“vocal too late” or “kick too long” to a fragment and parameters. A conclusion
from one mix is not a rule that applies to all users.
