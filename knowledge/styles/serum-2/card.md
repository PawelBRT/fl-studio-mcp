# Serum 2

A source of sounds, not a style: open the base of the style beside this one. Needs Serum 2 (VST3) installed and activated; the demo stays on its default sound.

## First
presets list with source serum2. The folder in the query finds more than an adjective: Bass/Acid, Bass/Reese, Bass/Sub, Bass/Hard, Pluck, Chord, Pad, Lead, Organ, Keyboard, Seq, Arp, Drum. Style words (techno, rave, stab) find little. Ask for 50 rows at a time.

## Order
1. Role first: one preset per role, two or three ids to choose from. A name proves nothing; the user listens.
2. Put it in with plugin.add (open project), or as a sound of starter_template (new song).
3. Play the real part, then judge. Level first: factory sounds often come out far too quiet beside sampled drums. Measure the part alone (stems) and raise its level before you change the sound. A sound that is rich alone is often too much in the mix.
4. Change little: presets inspect with values, then audio_prepare serum_preset for an own copy. One to three knobs, then listen again.

## Knobs, as the files name them
Numbers begin at 0: Env0 is the first envelope, as a rule the loudness. Env0.kParamAttack, Decay, Sustain, Release. VoiceFilter0.kParamFreq (0 to 1) and Reso. Oscillator0 to 2 are the main ones, 3 is noise, 4 the sub; each has kParamVolume and kParamEnable. Effects: FXRack0.FX.<place>.FXReverb.kParamWet, FXDelay, FXDistortion. Which knob to turn for which wish: entry T001.

## Avoid
Presets with the tag Clip (marked plays_by_itself): they can sound through the whole song without a single note. Arp, Seq and Loop under a written part: they play a rhythm of their own. Long reverb inside a bass. Wide unison in the sub. A new preset for every complaint: first try the knob.

## More
Sound design: kb read 05-sound-design.md. Mix: kb read 06-mixing.md.
