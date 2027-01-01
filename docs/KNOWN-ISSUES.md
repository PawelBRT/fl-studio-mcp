# Known issues

Proven on FL Studio 26.1.7 and 26.2.3 for Windows. `capabilities` gives the limits of each operation.

## Live control

- **No undo of a load.** `fl_open_project` and `fl_edit_project` reset write mode and the undo history and close plug-in
  windows. `fl_edit_project` leaves two files: the saved version and the edited one.
- **FL started by the assistant can show older settings.** The Claude app for Windows keeps its own copy of what programs it starts save in the
  registry. Change FL's MIDI settings in an FL you started yourself; if one started by the assistant then does not connect, start FL from its icon.
- **FL does not tell which file is open.** The tools compare the content with the file, so `verified` is `null` there.
  A tool can therefore not save over a file it names; use `fl_save_version`. Only you can choose "Save the open file itself" on the page Saving.
- **Playlist clips cannot be read from a running FL**, only from a saved file (`flp`). Notes: with `notes.edit` (`dry_run`), else from a saved file.
- **Notes in the open project**: `fl_set notes.edit` changes them in place. It is off until the owner turns it on, works on Windows only, FL has to be
  started once after that, and it refuses when another Piano Roll script may stand after its own in the Tools menu. Without it: `fl_edit_project` (a new version
  of the file), or `fl_set notes.record`, which plays notes in as MIDI into an empty pattern, first note at beat 0.
- **`plugin.add`, `sample.add`**: FL's undo takes an added effect away, but not a new channel; delete that one in FL.
- **Loopcloud Drum** (2.1.1) can show red errors of its own (`FilterService.buildTags`, "Cannot read properties of undefined"), also when it is put in without a kit.
  In our trials the kits loaded and played all the same. It stays silent while the Loopcloud application is closed.
- **`sidechain.add`** knows the form in which FL Studio 2026 saves Fruity Limiter; another form is refused. `project.undo` takes the compressor away, not the send.
- **Markers**: names and count are checked after `arrangement.add_markers`, their times cannot be read.
- **Emptying a pattern live** (`pattern.clear`) is refused: FL opens a "Confirm" window and waits for a click. Use `fl_edit_project clear_patterns`.
- **Never usable live**: `pattern.burn_loop` (its effect could not be shown) and `playlist.trigger_live_clip` (needs Performance Mode, which the tools
  cannot switch on).
- **`pattern.capture_played`** needs an empty pattern: on a pattern with notes FL would open a window and wait for a click. It was tried with notes sent by the
  tools, not with a keyboard.
- **Time signature read live**: `time_signature_numerator` of `fl_state project` is right only for x/4 meters (6/8 reads as 3). `flp inspect` reads the file correctly.
- **A Layer inside a Layer** is refused: FL drops it when it saves the project.
- **Transcription**: hits marked `echo` are probably repeats inside a kick sample, fast repeats of a bass with a wide,
  free-running unison can still be joined into one note (pass `bpm`: without a known tempo only the level tells repeats apart), a held note can get false repeats, above all with a deep vibrato in time with the grid, notes shorter than about 70 ms (16ths above 210 BPM) can lose their pitch, the very first or last note of a fast line can be missing, and sounds with a slow attack start up to a 16th late. Check the notes against the recording.
- **Pattern move and clone**: show the "All patterns" group in the Picker first. FL renames unnamed patterns by position.
- **Channels outside the displayed channel group** cannot be selected or opened in the Piano Roll.
- **Renaming a mixer insert** also renames a linked playlist track, and the other way round.
- **Value formats differ**: `fl_state` returns `loop_mode` as 0/1, the write takes `"pattern"`/`"song"`; a mixer colour
  must be written as `color & 0xFFFFFF`.
- **`transport.stop`**: give only `playing` in `expected_before`; the song position changes while FL plays.
- **Slow reads**: listing all playlist tracks takes long. If every call gets slower after hours of work, restart FL.
- **The first connection** of a new process can fail once; it is tried again.
- **A locked Windows screen** makes every live call 20-40 times slower; the sound is not affected.
- **One program per MIDI port.** A second server waits up to 20 s, then returns `PORT_OWNED`.

## Gopher

- `open_panel` presses Alt+F1 and works only when the panel is closed and there is exactly one FL window.
- `new_chat` on an empty chat returns `ok: false`, because the change cannot be proven.
- Gopher does not add notes, clips, automation, markers or presets; it answers with instructions instead.
- Its answers are untrusted. Check the result with `fl_state`.

## Files and audio

- `mixer_levels` and `channel_levels` multiply the current level and refuse a result above the 0 dB mark; `mixer_params` `volume_raw` sets an insert up to +5.6 dB.
- New automation clips accept a plug-in parameter number that does not exist, and such a clip does nothing. Compare the number with
  `fl_state plugin_params` first.
- `mix_setup` gives starting settings, not a finished mix: set the compressor threshold to the level of the sound. It refuses projects
  saved by another major version of FL; save the project in FL Studio 2026 first.
- The envelope part of a sampler's pan envelope had no effect in FL's renders, so only its LFO can be written.
- Stems: sounds that start at random differ in every render, so their sum cannot be compared with the mix (`mix_not_repeatable`).
- More than 10 effects per insert need a project saved by FL Studio 26.2 or newer.
- `audio_prepare separate` makes stems with a model: some sound of the others remains in each, and four stems do not add up exactly to the song.
- **Rendering needs FL closed**: a second FL started next to an open one ends at once and writes no file. `fl_set song.check` records the open project
  instead: in real time, 48 kHz, peaks above 0 dBFS cut off.
- Loop points of `channel_sampler` are not chosen for you: a bad place clicks.
- An audio clip follows the project tempo only with `source_bpm`, `pitch_semitones` or `stretch_mode` in `audio_clips`; give the real tempo of the recording in `source_bpm`. Stretching by more than a few percent changes the sound.
- `master.tone` and `master.loudness` measure one passage, not the whole song, and a measurement is not listening.
- `flp verify` decodes volumes and sampler paths; other mixer data, automation and markers are compared as bytes only.
- `audio_analyze tempo_key` cannot decide between half and double tempo; it says so in `confidence`.
- `audio_analyze masking` compares files from their first sample; stems with different starts give wrong results.
- Per-bar RMS and bands come from the mono sum, so a mix with opposite phases reads too low. Peaks use all channels.
- Most FL factory samples are WAV files compressed with Ogg Vorbis. `samples`, `audio_clips` and `audio_prepare to_wav` read them; for the other audio tools make a plain copy with `to_wav` first.
