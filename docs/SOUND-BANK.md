# Sound bank

State: 15.11.2026. Code: `fl_studio/bank/` (`store.py`, `phrases.py`, `audition.py`), MCP tool `sound_bank`,
script `scripts/bank_audition.py`, data `sounds/bank.json`, results in
`projects/_bank/`. Evidence level: `synthetic_test` (fake renderer); a real render has not been
run yet.

## What for

To collect sounds that may go into a track (percussion samples, donor channels from the owner's projects), give each the same
short test phrase so that sounds of one role can be compared by ear, and record **the owner's** decision.

## Rule: only the owner's listening decides

A measurement (LUFS, peak, centroid, sub share) describes the recording; the name of a preset or channel proves nothing
(`AGENTS.md` rule 5). Therefore:

- every entry starts as `untested`; an automatic audition never changes the verdict,
- a `keep` / `reject` / `maybe` verdict is accepted only by `sound_bank` action `verdict` with `decided_by: "owner"` and the owner's
  words (`quote` or `note`); the model records what the owner said, never its own assessment from measurements,
- the previous verdict goes to the entry's `history` (date of replacement), nothing is overwritten without a trace.

## How to audition

FL must be closed (the same condition as `music_run`). Through the script (a real render, about 20-40 s per sound):

```
python scripts/bank_audition.py --untested            # all without an audition or verdict
python scripts/bank_audition.py --ids <id> <id>       # the given ones
python scripts/bank_audition.py --untested --limit 5 --dry-run
```

or `sound_bank {"action": "audition", "ids": [...]}`. Each sound:

1. A MusicPlan 1.4 plan built in code on the `rhythm-techno-v4` template; the pipeline's `replace_playlist` makes only
   this sound play. A sample goes through the template's sampler channel (kick, clap, hat; snare through the clap channel, because the template
   has no snare sampler) through `"sound"` in a part; a donor channel becomes an `instruments` entry (new channel, insert 0).
2. A test phrase from `phrases.py` (2 or 4 bars, repeated to 4 bars, about 7 s): `kick-4x4-2bar`, `clap-snare-2-4`,
   `hat-8-16-open`, `bass-a1-a2`, `lead-pluck-motif`, `pad-stab-triad`; each with a description of what it should reveal.
3. Render through the `music.pipeline.run` pipeline (without stems), then `providers.analysis` measurements: `lufs_integrated`,
   `true_peak_dbtp`, `rms_db`, `peak_db`, `crest_factor_db`, `spectral_centroid_hz`, `sub_share`, `stereo_width`,
   `stereo_correlation` (only the fields that exist; a missing analyzer is `analysis_error`).
4. An RMS-matched preview (-20 dBFS of the whole file, peak at most -1 dBFS, one constant gain): this is RMS matching,
   not LUFS; it serves to compare timbre, not loudness. MP3 through ffmpeg (if it is in PATH), otherwise WAV, in
   `projects/_bank/previews/<nn>-<role>-<id>.mp3`.
5. The audition is appended to the entry. A failed render is recorded as an audition with status `failed` and is not retried;
   the batch goes on. A `render_unknown` result stops the batch (the renderer might still be running).

After the batch: `projects/_bank/LISTEN-<date>.md` (a numbered table: no., proposed role, name, source without private
paths, preview file, remarks) and one `GROUP-<role>-<date>.mp3` file per role (previews in number order,
0,7 s of silence between them; the list has start times, so "bass no. 3" can be found by time).

## How to give verdicts

You reply in the chat with numbers from the list, e.g. "bass 13 stays, 14 is out, 15 maybe". The model turns this into
`sound_bank verdict` (`id`, `status`, `roles`, `note` / `quote` from your words, `decided_by: "owner"`). `pick` (role)
returns `keep` first, then `maybe`; `untested` only with `include_untested: true`; `reject` never.

## Use in a plan (MusicPlan 1.4)

`"sound": "<id>"` in a part (a sample sound, instead of `sample`) or in an `instruments` entry (a donor sound, instead of
`kind` and `donor`). An unknown id is the error `SOUND_UNKNOWN`; a verdict other than `keep` gives the warning `SOUND_NOT_KEPT`.
The run record (`run.json`) has a `sounds` list. Details: `docs/MUSIC-PLAN-1.0.md`, section 1.4.

## Limitations

- Insert effects of the donor project are not copied: a donor sound may sound different from how it does in its project.
- A sample plays through the template's channel and its insert; the level depends on that channel's volume (e.g. the stock hat is quiet).
- FLEX presets that exist only in packs cannot be auditioned offline until FL saves them in a
  project (the preset state is in the channel's event 213).
- A sample must be a PCM/float WAV (the sample swap checks this). Most FL factory samples (e.g. `909 Kick`,
  `Chromo Kick`, `909 Clap`) are WAVs compressed with Ogg Vorbis (format tag 0x674F): neither the tools nor
  `soundfile` nor ffmpeg read them, so they are skipped with a reason. Readable ones include `Basic 808 *`
  and about 80 kicks in `Drums\Kicks`.
- Measurements describe, they do not judge; there are no measurements of attack length, decay or 808 pitch drop (a gap from the inventory).
- The bass phrase plays A1-A2 (MIDI 33-45, C4 = 60), below the range of the template's `bass` role (36-67); a donor channel gets
  its own range 12-108.
