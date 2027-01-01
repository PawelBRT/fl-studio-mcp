# Serum 2: tricks

## T001 | read | 2027-01-01 | From a wish to a knob
Darker or brighter: VoiceFilter0.kParamFreq down or up by 0.05 to 0.1, if VoiceFilter0.kParamEnable is 1 (measured: 0.1 down took 11 dB above 1 kHz from a bass and 6 dB from a pad). Shorter: Env0.kParamDecay and Release down, Sustain towards 0. Softer start: Env0.kParamAttack up a little. Drier: the kParamWet of every FXReverb and FXDelay down; one of them alone changed almost nothing in a lead, and a Wet of 0 in the list can still be moved by a macro. Less sharp: VoiceFilter0.kParamReso down. Calmer: fewer voices in Oscillator0.kParamUnison. If nothing is heard, a macro, an envelope or the second filter moves the same thing: try that one.

## T002 | read | 2027-01-01 | Shapes the factory presets share
Middle values of up to 30 presets a folder, read from the files, not a rule. Plucks: attack near 0, decay about 0.7, sustain 0, release about 0.5. Basses: sustain often 0 with a long decay, release about 0.1. Organs: sustain about 0.9, release about 0.14. Pads: attack about 0.15, release about 2. A sound far from the shape of its role is the first thing to look at.

## T003 | read | 2027-01-01 | One bass, two jobs
Keep the sub plain, in the middle and without effects; let a second sound an octave or two higher carry the movement and the dirt, with its lows cut. Both play the same rhythm, or the upper one rests.

## T004 | read | 2027-01-01 | Mono or chords
The tags say Mono or Poly. A Mono preset swallows the notes of a chord; a Poly one blurs overlapping bass notes. Global0.kParamMonoToggle is the switch.

## T005 | read | 2027-01-01 | Movement the listener follows
One slow change per section is enough: the filter opens over 8 or 16 bars, back at the start of the next part. Automate the knob in FL (or one macro of the preset) instead of adding a second sound.

## T006 | read | 2027-01-01 | Same family
Take the sounds of a song from two or three folders, close in brightness. After the first good one: presets similar, then choose the next.
