# What to fix first: from a complaint to a repair

A working guide for the model. The user says what is wrong in ordinary words; this chapter says what to check, in which
order, and when to stop. It is common studio practice written down for this project. The numbers are places to start, not
rules: the user's ears decide, a measurement only helps to find the cause.

## Five rules before any change

1. **Ask where.** "Which minute, which sound?" saves more time than any analysis. Save a version (`fl_save_version`) before the first change.
2. **Go through the causes in this order:** the sound itself, the notes and the key, the timing, how many parts play at once,
   the level, the frequencies, the dynamics, the master. A later step can hide an earlier fault, but seldom repairs it. If a check already points to one cause, start there.
3. **One change at a time**, then the same passage again. The user says whether it helped, not the meter; if it did not, put the old value back.
4. **Compare at equal loudness.** Louder nearly always seems better. `audio_prepare` `ab_pack` makes level-matched copies in random order.
5. **Two changes without success: stop.** Listen to the suspects once more, one by one; if no new cause shows, let the user choose between variants.

Alone or together? Correct the tuning first. Replace a damaged recording; layer a sound that lacks the attack it needs. A sound that is only thin or dull alone
may be right in the mix: judge it there.

A pattern that is used in several places changes in all of them. Make a copy of the pattern first when only one place should change.

## What the user says, what to check, what to try

| The user says | Check first | Then try, in this order |
|---|---|---|
| "It is muddy" | How many parts play below 300 Hz (`fl_set channel.listen` one by one, `audio_analyze` `masking`) | Mute or move one part an octave; shorten its notes or its reverb; a low cut on parts that need no bass; a small wide dip between 200 and 500 Hz |
| "The kick does not come through" | Does the bass sound at the same moment and pitch? | Shorten the bass note under the kick; `sidechain.add`; choose who owns the lowest octave; another kick; EQ last |
| "The bass disappears on a phone" | Is there anything above 150 Hz in it? | A quiet copy an octave higher, or saturation to make overtones; not more sub |
| "It is harsh, it hurts" | Which part is it: hats, lead, voice, a resonance at 2 to 6 kHz | Lower that part; close its filter a little; a narrow cut only at the ringing frequency; gentler saturation |
| "It is dull" | Is the arrangement too low, is a filter closed? | Open the filter of one part; add one bright part; a small wide shelf above 10 kHz |
| "It is thin" | Does it get weaker in mono? (`stereo.correlation` below 0 is a warning, not proof) | Fix the phase or remove a layer; give one part the octave below; less low cut |
| "It is flat, it does not hit" | Is everything compressed, does everything play all the time? | Remove a part before the strong moment; slower attack or less compression on drums; less limiting on the master |
| "It is boring" | Does anything change every 4 or 8 bars? Are all velocities equal? Is the main figure itself worth repeating? | Take something away, bring it back changed; a new last bar of the phrase; move a filter; new part last |
| "It is chaos" | How many parts have their own melody? | Keep one leading line; the others repeat, hold or rest; spread them over octaves |
| "It is out of tune" | Key of every loop and sample (`tempo_key`), chord by chord (`plan_check` `harmony`) | Transpose the sample; change the clashing note; tune a long kick or tom |
| "It is out of time" | Start of every sample and loop, tempo of the loop (`beat_grid`) | Trim silence at the start; `straighten` a loop that drifts; then swing |
| "It sounds like a machine" | Velocities and lengths all equal? | Accents on strong beats, quieter in between; quiet extra hits; small shifts on hats only; a change every fourth bar |
| "The voice does not fit" | Key, first beat of the phrase, breaths | Move the phrase so its stress falls on a strong beat; fewer parts behind it; duck pads under it; then EQ and compression |
| "It is quieter than other tracks" | Loudness and true peak (`loudness`), and how much bass eats the headroom | Tidy the low end first; a little compression in several places; the limiter last |

## Tools of the mix: how to set them

**Compressor.** Decide the job first: hold the level steady, or change the shape of the hit.
Set a high ratio and a low threshold so that you hear it work, find attack and release, then go back until the needle moves only a few dB.
A slow attack leaves the hit alone and holds the tail; a fast one softens the hit. A release that ends before the next beat keeps the groove, one that
is too short crackles on bass. Two gentle compressors usually sound more natural than one that works hard.

**Sidechain.** The depth decides how strong the pumping is, the release decides its groove: the bass should be back when the kick has died away.
Pads and reverbs can duck too. If the low end of the kick pulls a whole group down when it should not, filter the detector, not the sound.

**Parallel compression.** Crush a copy, bring it up from silence under the original until you miss it when it is muted. It adds body without killing the hit.

**Gate and expander.** Use a gate for gaps between drum hits; hold time and a lower closing threshold stop it from fluttering. For hiss under a voice a gentle
expander is less noticeable. In a project, shorter notes or a volume envelope often do the job better than either.

**Dynamic EQ or a multiband compressor.** If a frequency is a problem only now and then, turn it down only then. A fixed cut also removes it where it was good.

**Finding a ringing frequency.** Boost a narrow band, sweep until the problem jumps out, turn the boost into a small cut, bypass and compare.
Come back to it after a pause: after a minute of sweeping everything seems to ring.

**Delay and reverb.** On sends, with the lows cut on the return. Time the delay to the tempo. Raise it only on the last word or note of a phrase instead of leaving it on.

**Width.** Keep kick and low bass in the middle. A lead may be wide if its core stays clear in mono. If everything is wide, nothing is.

**Values to start from** (then adjust by ear): a bass that ducks by 4 to 8 dB and is back before the next kick; a gap of about a sixteenth between
the end of a bass note and the kick; a low cut on parts without bass between 100 and 200 Hz; a wide dip of 2 to 3 dB.

## Before the first note of a new track

- Turn the length into bars: bars in 4/4 = seconds x BPM / 240. One minute at 136 BPM is 34 bars; whole phrases (32 bars) usually matter more than the exact second, so say which you chose.
- Say in one line what you are going to make: style, length, the sound that carries it, the order of sections. Ask only if the user's words leave two very different tracks possible.
- `music_run` needs FL closed and makes the first version. Open it in FL afterwards for changes by ear, one at a time. If a project is already open, work in it with `notes.edit` and `fl_edit_project`.

## Writing: small moves that carry a track

- **Hook.** A short figure of two to five notes with a fixed rhythm. Repeat it; the third time keep the rhythm and change one pitch; the fourth time answer it.
- **Theme of rests.** A riff is remembered by where it is silent. Remove notes before adding any.
- **Register plan.** Spread the parts over octaves before touching an EQ. Two parts may share an octave when they do not play at the same moment. After moving a part, check the chord again.
- **Chord colour.** Turn one minor chord of the loop into major, or the other way round, and use it once per phrase; more often it loses its effect.
- **Strong part first.** Write the fullest eight bars, then make the other sections by taking parts away.
- **Tension.** Shorter repeats, an opening filter, a rising part and less bass; then a short silence or a missing kick. What was taken away makes the return big.
- **Contrast in the drop.** The dry, tight drop after a wide, wet break feels louder than the same drop turned up.
- **Drum fills.** A missing hit often works better than ten added ones.
- **Ghost notes and swing.** Move hats and quiet hits; leave kick and clap on the grid, or the floor falls out.

## Master: the last five per cent

1. Leave it for last, and fix in the mix whatever can be fixed there.
2. Usual order: clean the very bottom, small tone correction, a little compression, optional colour, mono lows, limiter. Leave out every step that has no reason.
3. Compare with a reference of the same style at the same loudness (`audio_analyze` `compare`, `fl_set master.tone`).
4. If the limiter makes quiet and loud sections equal, it does too much.
5. Listen on a second system and quietly. Bass problems show up there first.

## What to tell the user

Name the place, the one change, the value before and after, and what to listen for. Do not say that it sounds good: say what was changed and what was measured, and ask.
