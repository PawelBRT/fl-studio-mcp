# Sampling, audio, MIDI and reconstruction

## Sampling and synthesis

A sampler plays back a recorded fragment, a synthesizer generates it with an algorithm.
You can sample a synthesizer, build a multisampled instrument or turn audio
into a wavetable. In a finished mix the boundaries between these categories may be inaudible.
For reconstruction choose the route that preserves the needed musical function.

## A good slice

Settle the transient/phrase, the real start (silence in a file is not bar 1),
the decay and the role. A kick cut before the end of its tail may click or lose low end.
A zero crossing and short fades help; every case and length of material
needs checking. Too long a fade-in removes the attack. Keep the original and metadata.

`slice_wav` is for exact cutting. `audio_prepare` creates a new 24-bit WAV
from a fragment of up to 120 s, changes a constant tempo without intended transposition and adds
fades. The result includes hashes, the method and a length check. It is not an automatic
warp of variable tempo, nor proof of the absence of audible artifacts.

Source of the mechanism: [FFmpeg atempo and afade](https://ffmpeg.org/ffmpeg-filters.html#atempo).
The tool uses the existing FFmpeg, it does not install applications. The reported input BPM
comes from the caller; measure it before processing.

## Tempo and pitch

- Changing playback speed without compensation changes time and pitch together.
- Time stretch keeps the intended pitch while changing time, but may create artifacts.
- Pitch shift changes pitch; preserving formants is a separate decision.
- At a constant tempo the length after processing = input length × source BPM / target BPM.
- With drift you need an anchor map and local stretching, not a single factor.

FL source: [Image-Line Stretch/Pitch](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/plugins/editortool_stretch.htm).

## Audio → notes

Distinguish transcription of monophonic material, of a single polyphonic instrument,
of drums and of a full mix. Lumping them together as “audio-to-MIDI” hides
different levels of difficulty. First choose or extract the needed part, then
transcribe and compare rhythm/notes. Stem bleed can produce false notes.

PostFader exposes `audio_transcribe_melody` for monophonic audio.
An additional candidate: [Spotify Basic Pitch](https://github.com/spotify/basic-pitch).
The authors describe polyphonic transcription, best on one instrument at a time.
It does not recognize original presets. It is not installed in our
3.13 runtime; the declared environment compatibility requires a separate worker, not
installing packages blindly into a working PostFader.

## Kick and bass

Check the roles first: length of the kick's low tail, bass attack, note overlap,
pitch envelope and phase behaviour. Bass after the kick/off-beat is an arrangement variant,
not a universal rule. Ducking can also work with notes that start
together with the kick. Match the recovery time to the envelope and rhythm, not to an artist's name.

For a cited producer technique record the exact tutorial and timestamp, the type of
track, the parameters and the situations in which the technique does not work. Measuring peaks
and comparing at matched loudness check something different from the drawing of the waveform alone.
If the user does not remember a name, record candidates as unconfirmed;
do not attribute a source to them on the basis of a similar description of the tip.

## Completion condition for a reconstruction

Tempo/phrases, rhythm, MIDI voices, articulation, register and routing are checked separately.
Judge timbral similarity on an identical phrase, solo and in the mix. The original
preset is not necessary for a similar sound function, but do not call just any
imitation a faithful reproduction without comparison. The report states the scope of fidelity.
