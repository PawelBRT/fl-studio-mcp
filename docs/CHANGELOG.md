# Changelog

## 0.23.0 (2027-01-02)

- `beat_grid` and `transcribe_chords` use two small local models that come with the program (Beat This!, Basic Pitch): bar starts are found far more often, and each bar lists the notes heard. Estimates, not facts. Licences: `docs/TOOLS.md`.

## 0.22.0 (2027-01-01)

- First bases of knowledge for three sources of sounds: `serum-2`, `splice` and `loopcloud` (`kb open`). How to search, what to choose, which knob for which wish, what the licence of the samples allows.
- Serum 2 presets whose name ends with a space can be read and loaded; they were listed but not found.
- Serum 2 presets that hold a clip and can play without notes are marked `plays_by_itself` in `presets`.
- The README says which kinds of sponsorship are welcome.
- A list of running programs that Windows gives too slowly is read once more before a render is refused as `FL_RUNNING`.
- When a long list of presets is cut to fit, `next_offset` now leads to the first preset that was left out.

## 0.21.1 (2027-01-01)

- The bridge script says in its first lines that it comes from PostFader (Apache-2.0) and was changed here. Nothing else in it changed; the installed script keeps working.
- Every file taken from PostFader, and the list in `docs/VENDORED.md`, now says exactly what was changed in it.
- Copyright years 2026-2027.

## 0.21.0 (2027-01-01)

- **New licence.** From this version the code is under the PolyForm Noncommercial License 1.0.0: free to use, change and pass on, not to be sold or built into paid products.
  The music you make with it stays yours, also to sell. The code taken from PostFader stays under Apache-2.0.
- The README, the installer and the window say clearly: use at your own risk, test first on copies of projects.
- README: a licence or a subscription is another way to support the project.
- **The start text for assistants is new.** `guide()` says which recipe fits the wish, whether FL is open and which bases of knowledge there are; the new recipe `whole_song` leads
  from a wish to a finished song with three stops for the user: loop, arrangement, corrections.
- **Bases of knowledge by style.** We have started with `techno`, `house` and `remix`. These are first versions and we would like to develop them together with the community: suggestions are welcome. The assistant can also make bases with you (disco, garage ...), new tool `kb_note`, recipe `build_style_base`.
  They stay on your computer, updates do not touch them, and you can read and edit them in the settings window, page Knowledge.
- **A song as a map.** `sections` of a plan may be one row per part, one character per block of 8 bars.
- Fixed: a recipe named a chapter by a path that `kb` refused.
- The techno chapter describes techniques only and has a new list of production tricks (kick and bass, groove, tension, mix).

## 0.20.0 (2027-01-01)

- **New page "Saving" in the settings window, so that work is not lost.** One minute after the assistant's last change the open project can be
  saved by itself: as a new version (song_2, song_3 ...) or into the open file, like Ctrl+S. Off until you choose; the assistant cannot change it.
- **How often FL Studio copies your project** can be seen and changed there (never, 15, 10, 5 minutes), while FL is closed, and the folder with
  the copies opens with one button. You are warned when FL makes no copies at all.
- The installer reminds you to save when FL Studio is open. It does not close FL.

## 0.19.1 (2027-01-01)

- **FL Studio is not started where it would be lost together with the assistant**: some assistant programs end every program started from them when they disconnect, are closed or crash. There `fl_open_project` no longer starts FL; it asks you to open the project by hand (`CLIENT_WOULD_CLOSE_FL`).
- An unknown operation name is answered with the nearest ones.
- `fl_state mixer_track` gives the `mixer_target` value that mixer writes ask for, ready to copy.
- `project_render` with `stems` says plainly that the mix leaves out the effects of the Master.

## 0.19.0 (2027-01-01)

- **Tells you about new versions**: a button under the version number and one message from the icon by the clock. Once a day (an hour later if there was no connection) the program asks this project's GitHub page; the switch "Tell me about new versions" turns that off. Nothing is installed by itself. Your assistant hears of it through `guide`.
- **After installing, start FL Studio again**: the script inside FL has changed. With the old script everything but the next point still works.
- Presets by number (`plugin.select_preset`) now also work in a plug-in that shows no preset name because its sound was changed by hand, such as Harmless.
- **Gopher works with a panel that is not pinned**: FL 26.2.3 slides it away as soon as a question is written, so nothing was sent. The panel is opened again and the question goes out once.
- `stretch_time` on an instrument plug-in is refused before anything is sent (FL ignores it there); refused operations name the one that works.
- Pads: a filter on the Master now goes in front of the limiter, unless an effect there has automation. Behind it, it could raise the peaks and clip.
- Pads: when loudness stops below the target, the answer and the window say where it stopped.
- Selecting a channel that is not in the channel group shown in FL is now a plain refusal; it no longer blocks writing.

## 0.18.1 (2027-01-01)

- **The screen stays on while FL is being changed**, by a pad or by an assistant: FL answers 20 to 40 times slower while Windows is locked. "Keep the screen on" in the settings window keeps it on as long as the window or its icon runs. A lock you make yourself, or one set by your company, still works.
- Settings window: a button that opens the "Support the project" part of this project's page.

## 0.18.0 (2027-01-01)

- **Your motif, developed**: give a short idea (played, hummed or from a MIDI file) and `midi develop` makes up to 8 different phrases of it, each with a bass, as MIDI and as a sound file you can hear without FL Studio. Say which you keep (`midi chosen`), ask for more like it, and the next motif starts from your choices. Recipe: `guide develop_motif`.
- **Two or three loops to compare, in the real sounds** (`sound_bank trial`): plans that differ in one thing are rendered, levelled and mixed up, and you say which one is best. `sound_bank examples` then shows the assistant what you kept before it writes the next loop. Recipe: `guide compose_loop`.
- **A plan against a reference** (`plan_check reference`): a recording you give, a loop you kept, or what you said about tempo, drums and bass. It says in words what differs before anything is rendered.
- **Bigger chords**: `plan_check chords` now also knows 6/9, 11, 13, added and altered chords (`Dm11`, `G7alt`, `Cmaj9#11`), in the four notes a player would take.
- **New pad "Group tracks"**: choose mixer tracks and the group each belongs to (drums, bass, music, vocals); the names of the tracks give the first proposal. Without effects, unless you tick them.
- **Your assistant makes pads for you** (new tool `pads`): say what one click should do, and the pad appears in the open window within seconds. You press it whenever you like, without an assistant. It can also press one for you, when you ask.
- **More that a pad can do**: level, pan and width of a track, your own chain of effects (also for the Master), the whole song to a loudness, a song form as markers, fades at the start and the end.
- **Five new ready pads**: loud master, fade out at the end, and the song forms club, drum and bass, and song.
- **Curves as pads**: a filter that takes the lows away before every drop, a filter that opens, a level that pulses in time, or a curve of your own. A pad finds the marker by its name.
- **A song from your patterns in one click**: name the patterns after what they play (Kick, Hats, Bass, Pad, ...), press "Lay out: club" or "Lay out: drum and bass", and they are laid out in sections in a new version of the project.
- **Settings by word** (new tool `settings`): ask your assistant to change the language of the window or a folder. Permissions stay your own clicks.
- **Pressing again is safer and faster**: a sidechain or chain that is there is not added twice; with nothing left to do it takes about 3 seconds instead of 13.
- **Automation clips without a donor project** (`fl_edit_project new_automation_clips`): a plain clip comes with the program.
- **Pads use what is there**: a bus, a reverb or a chain that the project already has is used and not added twice, also when every mixer track is taken. If none is free, the message says what to do.

## 0.17.1 (2026-12-31)

- **Connecting assistants**: an empty settings file no longer stops it, a second assistant gets the MIDI port the first one already uses, and the window says what to do when Claude Desktop comes from the Microsoft Store.
- **Gopher**: `approve` presses nothing when other text stands below the known prompt. With FL closed, a message or approval is refused and no longer locks writing.
- With FL 20 and a newer FL on one computer, the newer one is started. Samples of FL's older projects (`%FLStudioData%`) are found.
- **`music_run`**: a stem that ends before its part begins is reported as silent; parts that no section plays get no stem; drum signs (`x..x`) on a melodic part are refused; warnings about clashing notes also for parts with their own id. `music_pack` names failed checks and missing stems.
- Closing the settings window asks about unsaved text before it stops a running action.

## 0.17.0 (2026-12-31)

- **The page "Tools" is now a set of pads**: large tiles, coloured by what they do, that show whether they work, are done or need a look. Four tabs instead of one long page: Pads, Sounds, Mix, Check. "Read tracks", "Save version" and "Stop" stay on top of every tab. Your own pads are deleted only after "Delete pads" is pressed. The settings window starts faster, because a tab is built when you first open it.
- **Your own versions of Serum 2 presets**: `presets inspect` with `values` lists the knobs a preset sets, `audio_prepare serum_preset` writes a changed copy that loads at once. Values stay within what the presets on your computer use.
- **Splice**: your downloaded Splice samples are found by `samples_find splice` and on the "Tools" page, and go into the open project with `sample.add`. The guide says how to use Splice's own MCP server beside this one.
- **Ready FL scripts** (`audio_prepare fl_script`): 16 templates for the Piano Roll, Edison and VFX Script.
- `capabilities` answers in a few seconds while FL is closed; it could take minutes.
- Three small window commands: show a mixer effect (`mixer.focus_editor`), turn snapping on or off (`ui.snap_on_off`), open the step graph editor (`channel.graph_editor`).
- `plugin.add` and `sample.add` now also close the empty "Slot 1" window on a track that still has its first name, and return the name FL gives that track.
- New bridge script with a few more reads. Install it for the three commands (`python -m fl_studio.bridge.install`, FL closed); for everything else the scripts since 0.14.0 still work.

## 0.16.0 (2026-12-31)

- **New page "Tools" in the settings window**, for you and without an assistant: check the open project or a WAV file (loudness, peaks, clipping, silence, bass in mono), compare two to eight versions blind at the same loudness, find a preset or a sample on this computer (samples can be heard first) and put it into the open project, let one mixer track duck under another, and save a new version. Every change asks first, uses the same guards as the assistant, and is shown as yours in "What the assistant did". Pause stops only the assistant.
- **Mixer setups by name**, on the same page: ten ready ones (drum, vocal, music and bass bus, chains for vocal, bass, kick and lead, reverb and delay send) and your own. Take your own from a mixer track of a saved project (up to 256 MB), give it a name, and set it later in any project: on the chosen tracks, on a bus they go through, or on a send beside them. It goes into the open project live, without loading it again. Your setups are kept in `projects/setups`.
- **Ready buttons**: start of a mix, bass under the kick, pumping pads, drums together, vocal for the mix, reverb and delay. You say which mixer track is the kick, the bass and so on; the program guesses from the names, and in the drums a part your song does not have can be left out.
- **My buttons**: do something on that page once (a sound, a mixer setup, a sidechain, a save), choose the steps, give them a name, and you have a button that does them all in any project. Tracks are found by name; when a name is missing you choose the track. All steps are shown before the first change, and it stops at the first one that does not work.
- **My sounds**: keep presets and samples you like in a list of your own.
- The installer ticks the desktop icon by default.

## 0.15.1 (2026-12-31)

Install the bridge script again (`python -m fl_studio.bridge.install`, FL closed) and restart FL and your MCP client. The script of 0.15.0 keeps working, but without the two script fixes below.

- **Bridge script**: a mixer change is sent to FL once; before, it was sent a second time when the first reading differed, which could undo your own move of the same fader. When a search by the displayed value stops with an error, the plug-in control is now put back also when no unit was given; the reply says whether that worked.
- **Project files**: the automation lane no longer covers clips of the playlist track it is put on, and renames a named track only when you give a name; deleting the first channel also removes its recorded volume automation (it used to pass to the next channel); a new audio clip channel no longer inherits the stretch of the clip it was copied from; effect slots and mixer settings of the same track can be changed in one request.
- The report says when a level is set on a volume that is automated, and when bars are counted past a meter change.
- `notes.record` selects your channel and pattern again when it is done (several selected channels are only reported).
- Transcription of a single melody or bass line without a given tempo uses the same refined tempo as the other modes.
- `music_run` with `loop: true` finishes with a clear message when the audio library is missing; a preset folder above your home folder is refused.
- The installer also closes a settings window that has only just been started; before, it could refuse the update. When you update from 0.15.0, let its window start fully first.
- **Pause also stops a running `fl_apply`**: the steps that are left are not sent.
- If the server is ended in the middle of a live write, the next one stops and asks you to look at FL first, instead of sending the change again.
- `playlist.clips` says `unknown`, not `refused`, when its first step reads back wrong; `project_flp` may be relative to the workspace.
- `fl_edit_project` no longer blocks further writes when FL could not even be asked to open the file (a dialog is open, or the operation is turned off).
- Replies and the write log show paths relative to the workspace in more places.
- The settings window can replace an assistant's entry that points to an older folder.

## 0.15.0 (2026-12-31)

Install the bridge script again (`python -m fl_studio.bridge.install`) and restart FL: `playlist.clips` needs it, the rest also works with the old one.

- New: a settings window with an icon next to the clock (`python -m fl_studio.control`), English and Polish: readiness, owner's switches, turning single operations off, folders, registering the server in assistants, own notes for the knowledge base, a list of changes.
- The window also shows the first steps of the setup, what the assistant changed in FL, and a report without private data for asking for help. **Pause** lets the assistant only read; it works at once, without a restart.
- New: a Windows installer that brings its own Python (loopMIDI is still installed separately). Tried on a clean Windows Server 2022; the way with FL Studio on a new computer has not been tried yet. It is not code-signed, so Windows may warn; compare the file with `SHA256SUMS.txt`.
- Effect presets of Serum 2 FX are found and loaded like the presets of Serum 2 (`presets` with `kind: "effect"`, `plugin.add`). `FL_EXTRA_PRESET_ROOTS` names more folders with `.SerumPreset` files.
- New `midi write_score`: writes notes as an FL score (`.fsc`).
- Without `python-rtmidi` the server uses Windows' own MIDI functions (`FL_BRIDGE_MIDI_BACKEND`: `auto`, `rtmidi`, `winmm`).
- New `fl_set playlist.clips`: adds, repeats and removes pattern clips on the Playlist of the open project without loading it again. Copy and clear need FL's window in front; `scripts/fl_front_switch.py on` lets the server do that itself (off by default).
- Fixed: `transport.song_position` could block further writes in a short song, because FL rounds the position.

## 0.14.0 (2026-12-31)

After the update restart your MCP client; the bridge script in FL is unchanged.

- **Serum 2 presets load**: `plugin.add`, `instruments` of `fl_edit_project` and `sounds` of `flp starter_template` take the ids found with `presets` and `source: "serum2"`. Needs an activated Serum 2; the demo stays on its default sound.
- **Grooves of eight genres** in `knowledge/16-genre-starting-points.md`: house, two-step garage, drum and bass, boom bap, lo-fi, trap, trance and hypnotic techno, with exact steps, notes, chords and sounds.
- **Chords**: `plan_check chords` turns names (`Am9`, `Fmaj7`, `C/E`) into voicings that move smoothly, with a bass, warns about a chord that will stick out, and suggests what could follow. With `style` it returns played notes: open position, voices one after another, passing notes.
- The overview of `capabilities` is about half as long: `blocked` groups the operations by the reason.
- `flp starter_template` takes six more roles as layers: `snare`, `perc`, `sub`, `bass-2`, `arp`, `keys`.
- `fl_edit_project` takes the short notation too: a pattern with `steps` and `length_beats` instead of `notes`.
- When FL does not answer, the diagnosis also finds two MIDI ports with the bridge script and the same port number.
- `notes.edit` no longer refuses a pattern with chords: FL lists notes that start together in another order each time.
- `plugin.add` closes the window FL opens for a new instrument (`window_closed`; open it with `channel.show_editor`). On Windows it and `sample.add` also close the empty window `Slot n` that FL opens beside it (`empty_window_closed`): one close message to that window only, no click, no key.
- `music_validate` warns `SEMITONE_CLASH` when notes a semitone, or an octave and a semitone, apart are held together, within a part or between parts.
- **Short notation**: a part of a MusicPlan takes `steps` (`"x...x...x...x..."`, `". . 41 - 57+60 ."`) with `swing` instead of a list of notes. Shorter to write, easier to get right.

## 0.13.1 (2026-12-31)

- **Fixed**: `audio_prepare pack` could fail with `PACK_ERROR` (access denied) while a virus scanner was still reading the new files; it now waits a moment and tries again.
- `project_render` with `bars` says in `warning` when a project with a playlist was saved in Pattern mode, so that only one pattern was rendered.
- The example `examples/umbra-pulse/` now also has the whole track (2:52) and its plan.

## 0.13.0 (2026-12-31)

- `presets similar`: other presets of the same kind of sound with close names and tags, also in another plug-in.
- **An example to hear**: `examples/umbra-pulse/`, a techno loop made by an AI model from one sentence, with the prompt and the plan.
- `audio_prepare pack` puts a finished track into one folder: WAV, loop, stems, one MIDI file per instrument, the project and a description.
- `music_run` with `loop: true` also writes `loop.wav`, which repeats without a gap.
- Clearer answers: `starter_template` says `written` (it said `dry_run`), an empty sound bank says that it is empty. The recipe for a new track needs fewer tokens.

## 0.12.1 (2026-12-31)

- **Fixed**: `music_run` with the starter project of 0.12.0, or with a template of your own saved in Pattern mode, rendered only one pattern. It now renders the
  whole song; a template you already made works without making it again.
- `flp verify` names the channels that differ between two versions of a project.

## 0.12.0 (2026-12-31)

- **Start without a project of your own**: `flp starter_template` makes a first project and template from the sounds FL Studio installs; then `music_run` works.
- **See FL**: `fl_window_image` gives the assistant a picture of a plug-in, the Mixer or a message of FL.
- **Samples that fit**: `sample.add` takes a Loopcloud sample by its id and, with `fit` and `key`, brings a copy to the tempo and key of the open project.
- **FL's own scores**: `midi` lists and reads the chords, arpeggios, scales and grooves (`.fsc`) that FL installs.
- Serum 2 presets on your disk can be searched by name, tag and author; you open them in Serum.
- **Safety**: network paths (`\\server\...`) in the arguments of a tool are refused before they are opened, because Windows would sign in to that server.
  A network folder with your samples works when it stands in `FL_EXTRA_SAMPLE_ROOTS`.
- `FL_LOOPCLOUD_HOME` for a content folder of your own; a project whose playlist is empty can be a template; faster answers from FL.

## 0.11.0 (2026-12-31)

New: sounds of Loopcloud Play and kits of Loopcloud Drum. `presets` lists the ones on your disk (`source` `loopcloud_play`, `loopcloud_drum`), and `plugin.add`
puts one into the open project, ready to play. The plug-in must be installed (VST3) and signed in once; Loopcloud Drum also needs the Loopcloud application running.

New in the knowledge base: `knowledge/15-what-to-fix-first.md`, from "it is muddy" or "it is boring" to what to check and what to try first. The recipe
`fix_the_sound` starts with it.

The bridge script has not changed since 0.10.0: update the files and restart your MCP client.

New installations: the virtual MIDI port now carries the full name, `Selekta MCP Studio FL Community`. An existing installation keeps the port it has
(`Selekta MCP`, `PostFader` or your own name); nothing has to be renamed.

## 0.10.0 (2026-12-31)

**Fixed: `project.undo` and `project.redo` did not undo or redo anything.** In every version up to 0.9.0 they threw the newest entries out of FL's
undo history, left the project as it was, and reported success. They now really undo and redo. `expected_before` needs `last_position` and `count` from
`fl_state history`. If you use an older version, do not call them: press Ctrl+Z in FL.

**The bridge script changed.** Install it again (`python -m fl_studio.bridge.install`), restart FL Studio, then restart your MCP client. Without
this, live writes are refused.

New: work in the open project without loading it again.

- `plugin.add` puts in an effect or an instrument with its preset: FL's own plug-ins, VST2, VST3 and CLAP;
- `sample.add` makes a Sampler channel from a WAV;
- `sidechain.add` lets one mixer track duck under another, for example the bass under the kick: the send and the compressor in one call;
- `notes.edit` reads, adds, changes and deletes notes in place. It runs its own Piano Roll script, which it starts by itself from the Tools menu of the
  Piano Roll and with Ctrl+Alt+Y, both sent only to FL's window. It is off until you turn it on: `python scripts/piano_roll_switch.py on`, then start FL again.

New name: **Selekta MCP Studio FL Community** (it was FL Studio MCP). The repository address, the server name `fl-studio` and the Python package stay the same.

New installations: the virtual MIDI port is now called `Selekta MCP`. An existing installation keeps its port `PostFader`; the setup never renames it.

Loopcloud: `samples_find` also finds MIDI files and synth presets (`kind`), the new action `packs` searches Loopcloud's list of packs, and `midi read`
reads files straight from the Loopcloud folder.

Audio: bass lines from a recording keep held notes whole and get the octave right more often; the beat grid now starts at the attack of the hits.

## 0.9.0 (2026-12-30)

**The bridge script changed.** Install it again (`python -m fl_studio.bridge.install`), press "Reload script" in FL Studio (View > Script output) or
restart FL Studio, then restart your MCP client. Without this, live writes are refused.

New in `fl_edit_project` (the open project) and `flp build`:

- presets: a `.fst` file goes straight into a new instrument, an effect slot or an existing channel (`preset`, `channel_presets`);
- notes: slide, porta, pan, fine pitch, release, two filter values, colour and mute; `transform` arpeggiates, strums, humanizes or quantizes them;
- `tempo_bpm`: a new tempo in the project file (a MusicPlan for `music_run` may now also have another tempo than its template);
- `channel_sampler`: reverse, normalize, start, length, stretching, pitch, glide and loop points;
- `playlist_tracks`: height, grouping, icon, colour, name, on/off and mute lock; `mixer_inputs`: the recording input of an insert;
- `markers` with `add_time_signature`.

New live controls:

- `playlist.select_range` selects a part of the song, which FL then loops;
- `pattern.capture_played` keeps what you have just played: it writes the notes into an empty pattern;
- `ui.scroll_playlist`, `ui.window`, `ui.hide_window`, `ui.zoom`, `ui.snap_mode`, `channel.show_editor` and `channel.show_settings` show you a place, a window or a plug-in;
- mixer track on/off, recording input, slot colour, playlist mute lock and tool, quick quantize, doubling a pattern, sampler times, playback speed, the lower number of the time signature;
- reads: the notes sounding on a channel, event values, pattern groups, Performance Mode.

Audio:

- a WAV of the OPEN project: `fl_set song.check` records it in real time, up to 10 minutes; the tools now say so where a render needs FL closed;
- `audio_prepare reverse`; bass lines are read down to 20 Hz.

Fixed: bar positions in project files whose meter is not x/4.

## 0.8.1 (2026-12-29)

The bridge script has not changed since 0.5.0: no new installation in FL Studio is needed.

Better bass lines from audio (`audio_analyze transcribe_mono` with `bpm`, and `stem_plan`):

- fast repeats on one note are found: on five test renders with a known bass line 96 of 96 notes, before 70 to 79;
- every struck note is read alone, so fast octave jumps get the right pitch;
- on 27 other synthesizer sounds, 1088 of 1323 notes are found (0.8.0: 797).

Still weak: 6 of those 27 sounds, mostly wide, free-running unison and ensemble sounds. A held note can get false repeats; a deep, bright vibrato
with exactly one wave per grid step is cut into notes.

New: a `NOTICE` file. Keep it, with the licence, when you pass this code or a part of it on.

## 0.8.0 (2026-12-29)

The bridge script has not changed since 0.5.0: no new installation in FL Studio is needed.

New:

- `audio_clips` in `fl_edit_project`: with `source_bpm` (the tempo of the recording) FL stretches the clip to the project tempo and it follows later
  tempo changes; `pitch_semitones` and `stretch_mode` choose the pitch and the method;
- `fl_set mixer.slot_enabled` switches one effect off and on in the running FL Studio;
- FL Studio's own factory samples, most of them Ogg Vorbis packed in a WAV, can be used as sampler samples and audio clips, and
  `audio_prepare to_wav` makes a plain copy for the other audio tools.

Better notes from audio:

- repeats inside a kick sample without an attack of their own are marked `echo` and left out of the plan by default; fast repeats on one bass note are found more often;
- arpeggios with wide sounds keep their notes; a single note is no longer reported as a chord; diminished chords have a name;
- quiet hits in a stem with one named drum are less often called uncertain.

Checked now: the mix level of effect slots above 10, and `audio_prepare separate` on two mixes with a real singer, one of them a whole song.

Not covered: installation on a second computer with FL Studio. Some fast repeats on one bass note are still joined into one note.

## 0.7.0 (2026-12-29)

Start and installation:

- `install.py`: one guided installation (`--check` only looks and changes nothing);
- `python -m fl_studio.doctor` says what is ready on this computer and what is missing; `guide` tells the model the same;
- `python -m fl_studio.client_setup` adds the server to Claude, Codex, Cursor and other clients: preview, backup and undo;
- shorter instructions for a model that sees the server for the first time, ready-made prompts, and a description of every `fl_edit_project` field.

New:

- `audio_prepare pitch`: another pitch at the same length; `audio_prepare straighten`: a recording with a drifting tempo onto a steady grid;
- proven on a running FL Studio and now available: jump between markers (`transport.marker_jump`), step edit mode (`ui.step_edit_mode`),
  `fl_apply` (several live changes in one call), reads of one channel, one playlist track and mixer inputs.

Corrected:

- a Layer inside a Layer is refused, because FL Studio drops it when it saves;
- `beat_grid` says which tempo to use when its first estimate differs.

Not covered: installation on a second computer with FL Studio, separation of a real song with singing.

## 0.6.0 (2026-12-29)

The bridge script has not changed since 0.5.0: no new installation in FL Studio is needed.

For the model that uses the server:

- new tool `guide`: step-by-step recipes for common jobs (new track, remix from a recording, mixing, mastering, arranging, recovery);
- a refusal says what to do next (`next_step`); after wrong arguments the answer lists the right ones (`expects`).

Audio:

- `audio_prepare separate`: splits a song into vocals and instrumental, or into drums, bass, other and vocals. It needs the
  `audio-separator` package and its models, which you install yourself; the tool downloads nothing (`docs/TOOLS.md`);
- `audio_prepare to_wav`: MP3, FLAC and OGG to WAV; `audio_analyze tempo_key` gives a more exact tempo.

Fewer loads of the open project:

- `fl_edit_project` refuses a load for changes that can be made live, and a second load within 10 minutes: the model collects its
  changes into one request (`allow_reload: true` overrides it when you want the load);
- `fl_open_project` does not open the file that is already open.

In project files (`fl_edit_project`):

- WAV files as audio clips on the playlist (`audio_clips`);
- channel groups, Layer channels, emptying a pattern (`clear_patterns`);
- more than 10 effects per mixer insert (FL Studio 26.2), and automation of effect parameters above number 255.

Corrected:

- `fl_save_version` reports a save only when FL shows the new file; before, it could say "applied" while FL waited in a Save As window;
- `project_render` refuses a project saved in Pattern mode, which would render only one pattern.

Not covered: installation on a second computer, separation of a real song with singing, Layers inside Layers on a running FL.

## 0.5.0 (2026-12-28)

Update the bridge script (`docs/BRIDGE-INSTALL.md`) and restart FL Studio: some new commands need it.

Mixer setups with one request (`fl_edit_project`, field `mix_setup`), made of FL Studio's own effects:

- buses for drums, vocals, music and bass; effect chains for vocal, bass, kick and lead; reverb and delay sends;
- a free insert is chosen and named automatically; effects that are already there are never replaced;
- these are starting settings: listen and adjust them.

In project files (`fl_edit_project`, `flp build`):

- new automation clips for channel volume, pan, pitch, filter cutoff and resonance, and for plug-ins by other makers;
- sampler channels: filter cutoff and resonance, the volume, cutoff, resonance and pitch envelopes, all LFOs;
- mixer: names of inserts, polarity, swapped sides, effects on or off, width of the EQ bands;
- arrangement markers: add, rename, move, delete.

Live, in the open project:

- `fl_set song.check`: plays the song, measures the whole and each section, and lists weak places;
- `fl_set channel.knob` (filter), `mixer.eq_bandwidth`, `mixer.polarity`, `mixer.swap_channels`, `mixer.slots_enabled`.

Rendering: `project_render` with `stems` writes parts of a mix as separate WAV files and checks that their sum gives the mix.

Not covered: installation on a second computer has not been tested.

## 0.4.0 (2026-12-27)

Update the bridge script (`docs/BRIDGE-INSTALL.md`) and restart FL Studio: several new commands need it.

Live, in the open project:

- `audio_prepare listen`: records what the running FL plays (only its own sound, no plug-in, no render) and measures loudness,
  true peak, spectrum and dynamics.
- `fl_set channel.listen`: hears one channel alone, then puts every mute back.
- `fl_set master.loudness`: plays a passage, listens and sets the maximizer on the Master for a target loudness and peak ceiling.
- `fl_set master.tone`: moves the bands of Fruity Parametric EQ 2 on the Master towards the balance of a reference WAV.
- `fl_set notes.record`: records notes by MIDI into an empty pattern of the open project.
- `fl_state mixer_inputs`; `fl_state patterns` lists all patterns when the numbers have a gap.

In project files (`fl_edit_project`, `flp build`):

- automation clips: new points for an existing clip, and new clips for mixer volume, pan, effect mix and parameters of FL's own effects;
- mixer: copy an effect chain, add, move or remove one effect, effect mix, volume above 0 dB, pan, stereo separation, EQ, sends;
- delete patterns and channels, name patterns, edit one channel of a pattern, notes straight from a MIDI file;
- `flp inspect` lists markers, pattern names, automation points and, with `include_mixer`, the mixer.

New tools: `midi` (read and write MIDI files) and `presets` (find installed FL presets). `audio_analyze` can read the beat grid,
single-voice lines, drums and chords from separate stems; check its result by ear.

FL Studio 2026 version 26.2.3 is supported. `fl_edit_project` refuses to change what an automation clip already controls.

Not covered: automation of channel knobs and of plug-ins by other makers, and installation on a second computer has not been tested.

## 0.3.2 (2026-12-26)

- Knowledge base chapters have English file names (`kb` paths changed accordingly).
- `sound_bank` auditions use your own template saved with the id `techno-base`; no template is shipped.
