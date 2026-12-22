# Automation events in the FLP (events 223 and 216)

Claude Code (sub-agent), 15.11.2026. Read-only research on two FL-written files and every FLP under `projects/`
(165 files), with `fl_studio/flp/format.py`. **FL was not started and nothing was rendered.** Every claim is marked
PROVEN (seen in an FL-written file), CODE (read from a source file) or INFERRED / UNPROVEN.

## The two FL-written samples

Local copies, git-ignored (`*.flp`): `docs/evidence/samples/automation-before-20261115.flp`† and
`automation-after-20261115.flp`. FL saved the second one after one live recording
(`docs/evidence/LIVE-ACCEPTANCE-20261115.md`): mixer insert 16 volume 0.8 -> 0.5, PPQ 96, FL 26.1.7.5654. They are the
ONLY FL-written files that hold a recorded event (165 FLPs scanned; event 223 appears in no other file).

## Byte diff, every difference

2365 events before, 2366 after. Aligned with `difflib` on (id, bytes); everything not listed here is byte-identical.

| Event (index before -> after) | Before | After | Meaning |
|---|---|---|---|
| 199 (0 -> 0) | `26.1.7.5653` | `26.1.7.5654` | FL version string: the "before" file was built by this project from a 5653 template, FL 5654 saved the other. Unrelated. |
| 159 (1 -> 1) | `0x1615` | `0x1616` | FL build number (5653 -> 5654). Unrelated. |
| 192 (5 -> 5) | "FL Studio 26.1.7.5653.5653" | "...5654.5654" (UTF-16) | The same version stamp. Unrelated. |
| **202** (24 -> 24) | 112 bytes, UTF-16 `<repo>\projects\rhythm-techno-01\` | 120 bytes, `...\projects\_live-tests\20261115\` | **The project's own folder** (data folder path). It changed because the copy was saved in another folder: 8 bytes longer path, nothing to do with automation. PROVEN by decoding both values. |
| 237 (28 -> 28) | two doubles `46311.3414`, `0.062143` | `46311.3414`, `0.064173` | Project time stamps: creation date (same) and time spent in the project, days (+0.00203 d = 2.9 min). Unrelated. |
| **216** (33 -> 33) | 12 bytes: `(0, 0x71008000, 1024)` | 24 bytes: `(0, 0x74001FC0, 12800)` then `(0, 0x71008000, 1024)` | **Initial control values.** One new record, the recorded control with the value it had before recording (12800 = 0.8). Placed at the FRONT. |
| **223** (new, 35) | absent | 12 bytes `(1346, 0x74001FC0, 8000)` | **The recorded automation event**: tick, control id, value (8000 = 0.5 * 16000). It sits INSIDE the block of pattern 1, directly after that pattern's event 65 and before its event 224 (notes). |
| 213 (913 -> 914) | 2707 bytes | 2707 bytes, 23 bytes differ (offsets 2114..2282) | One plug-in state blob (a preset named "Melodic Techno"); states drift on every FL save. Not analysed, unrelated (same size, no new events). |
| 233 playlist (1002 -> 1003) | 14 items in builder order, counters 522..535 | same 14 items, FL order (position, then pattern descending at tick 0, ascending at 1536), counters 1..14 | FL re-sorts the playlist and renumbers the per-item counters on save. Unrelated to automation (the clips are the same). |
| 43 / 238 (1026) | `43` before `238` for one pair | `238` before `43` | Order of two 1-byte/70-byte events in the arrangement area, the same kind of save normalisation. Unrelated. |
| 133 (last, 2362 -> 2363) | `306` | `366` | The last event of the file (a counter that grew by 60 on this save). Meaning not established; unrelated. |
| 225 (2361 -> 2362) | 6924 bytes | identical | The mixer event is byte-identical in both files: **the insert's volume record still holds 12800**, not the recorded 0.5. 225 stores the project's initial state, 216/223 the automation. |

Number of events: +1, exactly the new 223. Nothing else was added or removed.

### Event 202 is not an automation field

The task suspected a count or a table of automated controls. It is neither: it is the UTF-16 path of the project's
data folder, ending in a backslash (PROVEN: both values decode to folder names). The 8 bytes are the longer folder
name. Event 202 is NEVER touched by the writer.

### Event 216: initial values

`<u32 tick = 0, u32 control id, u32 value>`, 12 bytes per control. It exists in 156 of 165 files with exactly
the one default record `(0, 0x71008000, 1024)` (8 files hold it empty) and grew by one record in the sample. `0x71008000` is the control driven by the default automation clip that 128 files carry
(event 227, bytes `00 80 00 71`, `docs/FLP-DONOR-CHANNELS.md`†), so INFERRED: 216 lists the initial value of every
control that has automation (a clip, or recorded events). New record in front is PROVEN for ONE new record; the
order for several (newest first vs sorted by descending id: both agree on the sample) is UNPROVEN.

The record layout is the same as event 225's (`u32 0, u32 id, u32 value`), see below.

### Event 223: recorded points

`<u32 tick, u32 control id, u32 value>`, 12 bytes per recorded point (PROVEN for one record). Location: inside a
pattern block, after event 65. PROVEN only that it is pattern 1 here. Three explanations agree on the sample and cannot
be told apart: the FIRST pattern block of the file; the CURRENT pattern (event 67 = 1, in both files); the pattern whose
playlist clip is under the song position (pattern 1 plays on track 499 at tick 0..1536, the event is at 1346).
Whether the tick is absolute song time or relative to the pattern is also unproven (pattern 1's first clip starts at 0, so both are
1346; its second clip starts at 1536). The reported song positions of the bridge (1349 before, 1359 after the call) are
slightly later than the stored tick 1346 (FL stores the event a few ticks before the call returns).
Order of several records (by tick, which is time order, for one control) is INFERRED.

## The control id (CODE, verified)

`cmd_automation_record_value` -> `_automation_target` (`device_UniversalBridge.py` 6149-6203):
`event_id = int(midi.REC_Mixer_Vol|Pan|SS) + int(mixer.getTrackPluginId(index, 0))` for target kind `mixer`;
`midi.REC_Chan_Vol|Pan + channels.getRecEventId(index, True)` for `channel`. The handler knows no `plugin` kind (only
mixer and channel). FL's `midi.py`:

```
REC_Plug_First = 0x7000 * REC_ItemRange (0x10000)  = 0x70000000
REC_Plug_General_First = REC_Plug_First + 0x2000 - 0x100
REC_Mixer_First = REC_Plug_General_First + 0x40
REC_Mixer_Vol = REC_Mixer_First + 0x80  = 0x70001FC0      REC_Mixer_Pan = +1      REC_Mixer_SS = +2
```

So for the mixer: **`id = 0x70001FC0 + property_offset + plugin_id(insert, slot 0)`**, volume 0, pan 1, stereo separation 2.
`getTrackPluginId(track, slot)` is not in `midi.py`; the sample proves `getTrackPluginId(16, 0) = 0x04000000`, that is
`(track << 6 | slot) << 16`, i.e. **`insert << 22`** for slot 0:

```
id(insert, volume) = 0x70001FC0 + (insert << 22)       insert 16: 0x70001FC0 + 0x4000000 = 0x74001FC0  (the FL-written value, PROVEN)
```

Second, independent check: event 225 (mixer state, FL-written) has records `(0, id, value)` whose `id` field is
`id | slot << 16` with slot `0x7000 + insert*64` (`docs/FLP-MIXER-LEVELS.md`†). For every insert 0..16 of the sample
that u32 equals `mixer_automation_control_id(insert, prop)` for volume, pan and stereo separation (checked in
`tests/test_automation.py`), so the formula holds for all 17 inserts and all three mixer properties as a CONTROL ID.
Only insert 16 volume is proven as an automation record id; other inserts are the same formula (strong inference).

Not proven by any FL-written file (formulas read from the source only):
channel volume/pan `REC_Chan_Vol/Pan + channels.getRecEventId(index, True)` (`getRecEventId` is not in `midi.py`; FL's
usual value is the channel number times 0x10000, unconfirmed); plug-in parameters (no handler route).

## Value scales

| Control | Scale | Status |
|---|---|---|
| mixer insert volume | `raw = round(normalised * 16000)`; 12800 = 0.8 (the default, 0 dB), 8000 = 0.5 | PROVEN at 0.8 and 0.5 (the sample, 216 and 223). `docs/FLP-MIXER-LEVELS.md`† agrees (event 225: `raw / 16000`, 12800 default). Above 0.8 only extrapolated. |
| mixer pan, stereo separation | the bridge normalises (pan + 1) / 2; 225's raw defaults are 0 | raw automation scale UNPROVEN, not implemented |
| channel volume / pan | bridge: volume as is, pan (x + 1) / 2; event 219 volume uses 12800 = 1.0 | UNPROVEN for automation |

The bridge's own call sends `controller_value = round(normalised * 2**30)`; FL converted it to 8000 (0.5 * 16000).

## All FL-written examples under `projects/`

| What | Result |
|---|---|
| FLPs scanned (read-only, recursive) | 165, all parse |
| with event 223 | 1 (`_live-tests/20261115/blocked-ops-scratch_2.flp`, the "after" sample) |
| with event 216 | 165: 156 with the default record `(0, 0x71008000, 1024)` only, 8 with empty 216, 1 with two records (the sample) |
| second control, several events, other order | none exists |

So: one control, one event. Ordering rules (by tick, by control, new 216 record first) are not shown by more than this one case.

## What is proven, what is not

PROVEN (the sample pair): record layouts of 223 and 216; the new 216 record is in front; the 223 sits right after the
pattern's event 65; control id of insert 16 volume; volume scale at 0.8 and 0.5; event 202 is a folder path; 225 does not
change when a value is recorded.

PROVEN by code and 225: the mixer control-id formula for volume, pan and stereo separation of every insert.

INFERRED: which pattern gets the 223 (first / current / under the cursor), absolute vs pattern-relative ticks, record
order with several controls, 216 as "initial values of every automated control", values above 0.8.

UNPROVEN and needing a render in FL: that FL **uses** events written into a file (honours 223 on load, with the
playlist of a built arrangement, with no automation clip, which clips of the pattern are affected); whether a file with
a 216 record and no clip/controller link plays them; what FL does with a pattern that holds the event but is not on the
playlist. The writer reproduces the sample byte for byte (`tests/test_automation.py`), it does not know FL's reading side.

## Implementation (`fl_studio/flp/format.py`, `fl_studio/flp/build.py`)

- `Project.automation_events()` returns `{"initial": [...], "recorded": [...]}` (tick, control_id, value, pattern).
- `Project.add_automation_events(control_id, initial_value, [(tick, raw)], pattern=None)`: new 216 record at the front
  (needs a non-empty 216; an existing record of the control must carry the same value), 223 right after the pattern's
  event 65 (default: the first pattern block), records merged by tick, event 202 untouched. Golden test: the result equals
  the FL-written events 223 and 216 byte for byte (the other differences of the pair are the unrelated rows above).
- `mixer_automation_control_id(insert, prop)`, `mixer_volume_automation_raw(normalised)`.
- Builder (schema 1.3) field `automation` and MusicPlan 1.5: `docs/MUSIC-PLAN-1.0.md`. Mixer insert VOLUME only.

## Długość patternu (pattern length) and the automation lane

Claude Code (sub-agent), 15.11.2026. Read-only research on the FL-written pair `docs/evidence/samples/patlen-before-20261115.flp`†
/ `patlen-after-20261115.flp` (pattern 6 changed from 64 to 32 steps through the bridge, then saved; PPQ 96) and on all
185 FLPs under `projects/` and `docs/evidence/samples/`. FL was not started.

### Render findings that led to the lane design (supervisor, native renders)

PROVEN by render: FL honours written events 223; ticks are PATTERN-RELATIVE; the events replay with every clip of the pattern;
events beyond the pattern's length (bars 5-8 of a 4-bar pattern) never play; at each repeat the value jumps back to the start
value. Events in the kick pattern do not act in the bass stem (that pattern is not on the stem's playlist). So song-level
automation needs its own pattern spanning the song, placed once, and present in every stem that should hear it.

### The pair, event by event (before 2266 events, after 2283)

Walked in order (`difflib` on (id, bytes)). Everything is identical except:

| Where | Change | Meaning |
|---|---|---|
| index 0, 1, 5 | 199, 159, 192 | FL version stamps 5653 -> 5654 (the "before" file was built from a 5653 template). Unrelated. |
| 24 | 202, 112 -> 120 bytes | project folder path (UTF-16) of the other folder the copy was saved in. Unrelated (see above). |
| 28 | 237 | time spent in the project. Unrelated. |
| 904 -> 921 | 233 playlist | FL renumbers the clip counters and re-sorts on save. Unrelated. |
| **inserted at index 103** | 17 new events: `65 0600`, 150, 157, 158, 148, 33, 34, 46, 45, 168, 101, 205, 164, 52, 171, 252, 253 | **ONE property block for pattern 6**, after the first channel block (the last event before it is channel 0's `51`) and directly before the `64` that starts channel 1 |

So 65 went 9 -> 10 because the block opens with its own event 65 (the 9 notes-section headers at indices 34..50 are unchanged), and
every other "new" event of the supervisor's list (33, 34, 45, 46, 52, 101, 148, 150, 157, 158, 164, 168, 171, 205, 252, 253)
is inside this block. The block, as FL wrote it (values after the change):

| Event | Bytes | Reading |
|---|---|---|
| 65 | `0600` | header: pattern 6 |
| 193 | UTF-16 name | only when the pattern is named (trial files: "Pattern 1", right after the 65); absent for pattern 6 |
| 150 | `48 51 56 00` | colour (same in all 5 blocks) |
| 157, 158 | `ff ff ff ff` each | constant -1 in all 5 blocks, meaning unknown |
| **148** | `00 03 00 06` = u16 **768**, u16 1536 | the length again (first u16) and a constant 1536 (second u16, also 1536 in the 3 blocks of the 4-bar patterns) |
| 33, 34 | `04`, `04` | probably the pattern's time signature 4/4 (INFERRED, constant) |
| 46, 45, 168, 101, 52, 171, 252 | zeros | constant in all blocks |
| 205 | UTF-16 "Length" | constant in all blocks; meaning unknown |
| **164** | u32 `00 03 00 00` = **768** | **the pattern length in ticks** |
| 253 | UTF-16 "0,0,0,0,0,0,0,0,0,0,0,0" | constant |

### What carries the length: PROVEN vs INFERRED

PROVEN: event **164** (u32, ticks). 768 = 2 bars x 384 ticks at PPQ 96 = 32 steps of 24 ticks (the live read said 32 steps).
Evidence: the pair (pattern 6, 64 -> 32 steps: the block appears with 164 = 768; the supervisor's `patlen-scratch_2.flp` is the same
state); 3 further FL-written files (live-trial2 and one autosave each of live-open-B and live-rereview-B) hold the same block for a
4-bar pattern with 164 = **1536** (pattern 1, named "Pattern 1", natural span 1464 ticks); the sample before the change has no block.
In all, 5 files hold a block (5 FL-written files, 3 sessions). Event 148's first u16 equals
164 in all 5 blocks, so the writer sets both; which of the two FL reads is NOT separable (they only ever agree).

PROVEN: when a pattern has its natural length and no custom name/colour, **no block exists and no length is stored**: 1680 note
patterns without a block in the 185 files have natural lengths of 1, 2, 4 and 8 bars (156 / 110 / 1368 / 46 patterns, natural =
`ceil(note span / 384)` bars, minimum 1) and none of them has event 164. The block for a pattern of default length exists only
because the pattern is named (trial files) or its length was changed (pair). Block position: the same index (between channel 0
and channel 1) in all 5 files; they hold one block each, so the order of several blocks is INFERRED to be ascending by pattern number.

INFERRED / UNPROVEN: the unit outside PPQ 96 (all 185 files are PPQ 96; written as ticks); lengths above 4 bars written through
this block (only 768 and 1536 are FL-written; patterns of 8 bars exist without a block); the meaning of 148's second u16, 157/158,
33/34, 205 (copied verbatim); that FL accepts a pattern whose 65 header in the notes section has NO event 224.

### Note-less pattern and automation events (ASSUMPTION)

No FL-written file shows a pattern with automation events and no notes. The builder writes, for the lane, `65 <n>` + `223` in the
notes section (the position proven for 223: right after the 65) and no 224, plus the property block above with the song length
(and name "Automation"). Whether FL loads that is part of the render check.

### Implementation

`Project.pattern_length(pattern)` (ticks from event 164, None when there is no block), `Project.set_pattern_length(pattern,
ticks | bars=, name=)` (existing block: only 164 and the first word of 148 change; no block: the golden block is inserted before
the second channel start, after lower blocks, before higher ones; whole 1/16 notes, at most 65535 ticks because 148 holds a u16),
`Project.add_empty_pattern()` (a 65 header without 224). Golden test `tests/test_pattern_length.py`: the change applied to
`patlen-before` equals `patlen-after` event for event (same index 103, same bytes) apart from the unrelated rows above; the
named 1536 block of `live-trial2-scratch_2.flp` is reproduced from a copy with the block removed.

### Automation lane (builder / MusicPlan 1.5)

An entry WITHOUT `part` / `pattern` no longer goes into pattern 1. The builder (`automation_lane: {bars, track?, name?}`) adds ONE
new pattern (next free number), no notes, length = `bars` x ticks per bar, holding the events of all such entries at ABSOLUTE
song ticks, and one clip of it at bar 1 (length = song bars) on a new playlist track (default: highest declared + 1, "Automation").
MusicPlan passes `bars` = the plan's bars and the track after the last role track. A stem includes the lane (with only its own
entries) exactly when one of its role's inserts is automated; other stems have neither pattern nor clip. Entries WITH `part` keep
writing into that part's pattern (warning `AUTOMATION_REPEATS_WITH_PATTERN`, error `AUTOMATION_BEYOND_PATTERN` for a point at or
after the pattern's end).

† Not included in the public release / poza wydaniem publicznym.
