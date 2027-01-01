# Umbra Pulse

An 8-bar techno loop, 134 BPM, F Phrygian, made by an AI model (Codex) on 31 December 2026. It had only the tools of this server: no source code, no
shell, no help on the way. `umbra-pulse.mp3` plays the loop four times;
`umbra-pulse-full.mp3` is the whole track that grew out of it (2:52).

## The prompt

> Make me a short techno loop, 8 bars, dark and hypnotic, around 134 BPM, as an FL Studio project and a WAV file. Use only the fl-studio MCP tools; do not
> read the source code of the server and do not use the shell. FL Studio is closed and I am not at the computer, so decide everything yourself.

## What the model did

It read the recipe `new_track`, searched the knowledge base, made a starter project with sounds of its choice, wrote the plan, corrected it twice after
`music_validate` (overlapping bass notes, a melody that wandered) and rendered it once. That took about three minutes.

- drums: the 909 sounds of FL Studio, a steady kick, small changes in the hats, a gap at the end of bar 8;
- bass: two pitches, always beside the kick;
- one short motif on three pitches with the dark half step of the Phrygian mode.

## From the loop to a track

Another model (Claude, which also develops this server) unfolded the loop into 96 bars with `music_run`. The motif, the bass and the drum sounds are those of the loop;
a clap roll for the build-up and quiet held chords (the pad) are new. `plan-full.json` has blocks of 8 bars:

| Time | What happens |
|---|---|
| 0:00 | kick and a soft hi-hat |
| 0:14 | a simple bass, then claps |
| 0:29 | the full bass and the first hints of the motif |
| 0:43 | the whole loop, then busier hats and a small answer in the motif |
| 1:26 | break without kick and bass: the motif and the pad |
| 1:40 | build-up on the claps |
| 1:55 | everything returns |
| 2:23 | fewer layers, only hints of the motif |
| 2:38 | down to kick, hi-hat and a simple bass |

One correction was made after measuring the first render: the break was 13 dB quieter than the rest, so the pad came up. There is no mastering; the MP3 is only 2.5 dB
louder than the render.

## Make it again

FL Studio must be closed, and your edition needs the plug-in Harmless. Ask your assistant to do this, or call the tools yourself:

1. `flp` with the request below makes the template.

   ```json
   {
     "request": {
       "action": "starter_template",
       "id": "umbra-pulse-134",
       "bpm": 134,
       "sounds": {
         "bass": "factory_presets/Generators/Harmless/Basses/Plucky Moogish AG",
         "stabs": "factory_presets/Generators/Harmless/Keyboards/Pluck 2 GOL"
       }
     }
   }
   ```

2. `music_run` with the contents of `plan.json` as `plan`, and `loop: true`. For the whole track use `plan-full.json`, without `loop`.

`umbra-pulse.mp3` is the `loop.wav` of such a run: the same notes and sounds as in the first version, with a seamless repeat.
