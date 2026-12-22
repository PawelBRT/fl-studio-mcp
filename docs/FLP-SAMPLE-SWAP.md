# Replacing the sample of a sampler channel in the FLP

Claude Code (sub-agent), 13.11.2026. Evidence base: every `.flp` under `projects/` and `artifacts/`
(117 files, 570 sampler-channel blocks), parsed read-only with `fl_studio/flp/format.py`; the factory
WAVs and the groove-01 kick were opened read-only with `wave`. FL was not opened, nothing rendered.

## Question

Which events of a sampler channel (type 0, event 21) describe the loaded sample besides the path
(event 196)? If a sample-specific value (length, rate, loop points, cached envelope) sat in another
event, writing a new path alone would leave it stale.

## What the data shows

A sampler channel block has **47 events**, the same ids in the same order in 568 of 570 blocks (the
other two, channel 0 of two `native-acceptance` probe files, run on into pattern/arrangement events
because of where the block ends; they add no channel data and have the same 47 events first). Besides 196 the block holds: 64 index, 21 type, 203 name, 104 mixer insert, 128 colour,
212 (52 bytes), 215 (168 bytes), 219 level/pan, 229, 221, 143/144/145/132/155/20/41/0/201 small
fixed fields, the legacy words 69-97, 228, 218 x5, 170, 51. No event holds a frame count, sample
rate, sample hash or an envelope curve: the FLP never stores audio. FL re-reads the file named by 196
on load.

### Pairwise comparison inside the v4 template (FL-written, one file)

Sampler channels 0 (Basic 808 Kick), 1 (Clap), 2 (HiHat), 3 (Snare), all `%FLStudioFactoryData%`
WAVs, 16-bit stereo 44.1 kHz, frames 18595 / 11601 / 7023 / 8226; channel 15 is
`groove-01/samples/Kick_STCU091_hit_fade.wav`, 24-bit stereo 44.1 kHz, 19404 frames.

| pair | events that differ |
|---|---|
| kick (0) vs hi-hat (2) | **64 index, 104 mixer insert, 203 name, 212 (bytes 36..47), 196 path.** Nothing else. |
| kick (0) vs clap (1) | the above plus 215 (one byte, offset 8: 1 vs 0) and 143 (0x0b vs 0x03) |
| kick (0) vs snare (3) | same as clap |
| kick (0) vs STCU kick (15) | the above plus 215 (byte 156 = 1) and 143 (0x02), 145 (0 vs 2 ) |

Reading it:

- **Kick vs hi-hat is a proven FL-written pair of two sampler channels that differ only in the path
  plus identity/UI events** (index, insert, name, 212). The two samples differ in length
  (18595 vs 7023 frames) and content; format (16-bit stereo 44.1 kHz) is equal.
- Event 212: bytes 36..47 are two u32 that take the values (0x42,0x8e), (0x5a,0xae), (0x74,0xc8),
  (0x8e,0xe2), (0xa8,0xfc) in channel creation order: a UI / rack position. Identical across all files
  for a given channel, and identical for the STCU kick at index 6, 15 and 16 in three projects.
  Not sample data (it does not follow length or format).
- Event 143 and event 215 byte 8 / 156 differ between *groups of channels*: {Kick, HiHat} share
  (143=0x0b, 215 md5 672955), {Clap, Snare} share (0x03, 8be4b3), STCU kick has (0x02, 24d1b4). Kick
  and hat have different lengths yet equal values; clap and snare have different lengths yet equal values;
  all four have the same bit depth/channels/rate. So these values are **not** length, rate, bit depth or
  channel count. They could still depend on some content property or be per-channel settings (they are
  constant per channel across every file, so no file shows a change). Not decided by the data.
- Event 145 takes 0 or 2 for the same channel with the same sample in different files: FL channel
  state, not sample data.
- Across the 570 blocks there are only **5 distinct samples** (the four factory drums and the STCU
  kick) and each stays on its channel lineage in every file. There is **no FL-written file where one
  channel, otherwise unchanged, was given another sample** (no "before/after" pair from FL itself).

## Proven and inferred

Proven (FL-written files, read-only comparison):

1. Two different samples (different length, same format) on two sampler channels produce blocks that
   differ in no event except the path and the identity/UI events 64, 104, 203, 212.
2. Events 20, 21, 41, 48, 50, 69-97, 128, 131-132, 138-139, 144, 155, 201, 209, 218, 219 (apart from
   the level), 221, 228, 229 are identical across all 5 samples; no value in them tracks the sample.
3. FLP path events are always a UTF-16LE string with exactly one terminating NUL (1478 of 1478), in the
   two forms below.

Inferred (not provable from these files):

- That changing 196 alone gives a channel FL accepts and plays correctly when the new sample differs in
  bit depth, channel count (mono) or sample rate from the old one. Only same-format pairs exist.
- That events 143 / 215 are not derived from the sample content. They match groups of channels, not a
  measurable format property, so no stale-data risk is expected, but no FL-written pair separates "sample"
  from "channel" for them. The render check is the test.
- Time-stretch, loop points and "keep on disk" flags: the sampler block carries no event that the data
  tie to them, and no example in the files varies them. The kick/hat pair says a path swap is
  self-consistent; it does not prove FL will not re-derive something on load (it should, since it
  loads the file anyway).

## Path encodings FL writes

| form | count | example | notes |
|---|---|---|---|
| `%FLStudioFactoryData%\Data\...` | 468 | `%FLStudioFactoryData%\Data\Patches\Packs\Legacy\Drums\Dance\Basic 808 Clap.wav` | the factory-data macro; FL expands it to `C:\Program Files\Image-Line\FL Studio 2026` on this machine (verified: that tree holds the Basic 808 WAVs) |
| absolute Windows path | 1010 | `<repo>\projects\groove-01\samples\...wav` | drive letter, backslashes |

Both are UTF-16LE, **one NUL terminator included in the event length** (`len = 2 * (chars + 1)`;
e.g. 158 bytes = 78 chars + NUL). The event is variable-length (id >= 192), so a longer or shorter path
just changes the varint length; `Project.serialize` recomputes it for every such event, and no other
event stores an offset into the stream, so nothing else moves. No relative paths or other macros occur.

**The builder writes:** `%FLStudioFactoryData%\<rest>` when the resolved file lies under the factory
root (what FL itself writes, and what the template already uses), otherwise the absolute resolved path
with backslashes. This repository did not resolve `%FLStudioFactoryData%` anywhere before; it is
resolved in `fl_studio/sample_paths.py` (default `C:\Program Files\Image-Line\FL Studio 2026`,
override with the environment variable `FL_FACTORY_DATA_ROOT`).

## Decision and code

The path event is the only sample-specific event that can be shown to differ between FL-written
samples, so only it is replaced. Same-format swaps are the only case backed by data.

- `fl_studio/flp/format.py`: `Project.channel_sample_path(i)` (None for a missing channel) and
  `set_channel_sample_path(i, path)`: sampler channels only (audio clip, plugin, automation: `FlpError`),
  exactly one 196 per block, NUL-terminated UTF-16LE, at most 259 characters; the event keeps its place,
  `serialize` recomputes its length varint. Tests assert every other event is byte-identical and the file
  re-parses.
- `fl_studio/sample_paths.py`: `resolve_sample` (workspace-relative / absolute / factory form; allowed
  roots: workspace and factory root) and `wav_info` (PCM 8..32 bit, IEEE float, extensible; sha256).
- Builder (schema 1.3) `channel_samples: [{channel, expected_channel_name, sample}]`; report
  `channel_samples` with `sample_before`, `sample`, `path`, `sha256`, format facts. MusicPlan part
  `sample`: `docs/MUSIC-PLAN-1.0.md`.
- The channel keeps its name (e.g. "808 HiHat"), so a name no longer proves the sample; the run record
  does.
- Needs the render check: the supervisor must listen/measure that a swapped sample really sounds,
  that FL does not complain about the 143 / 215 values kept from the old sample, and that a mono or
  differently sampled WAV loads (not covered by FL-written evidence).

## Render check, 13.11.2026 (Claude Code)

Native render, `projects/m1-eight-bars/p5-hatswap/run.json`† against `p2`:
the hat channel pointed at a peak-normalised 24-bit copy of the same sample
(`audio_prepare` action `normalize`, +11.6 dB). FL loaded it without a
dialog; the hat stem went from −48.4 to −36.8 dB RMS (+11.6 dB) and peak
−23.8 to −12.2 dB; clap and kick stems are unchanged to 0.1 dB. This also
shows a 24-bit WAV loads in a channel that held a 16-bit sample. Mono and
other sample rates remain untested.

† Not included in the public release / poza wydaniem publicznym.
