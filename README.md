# Selekta MCP Studio FL Community

The free MCP server for FL Studio, with its source code open to read and change (not for commercial use of the code; the music you make with it is yours to sell). Up to version 0.9.0 it was called FL Studio MCP; the repository address, the server name
`fl-studio` and the Python package stay the same, so an existing installation keeps its settings.
After an update restart your MCP client. If you come from a version before 0.15.1, also install the bridge script again (step 4 below, or "First steps" in the settings window) and restart FL Studio.

> **Use it at your own risk.** This is young software and it can contain errors, and an AI assistant can make mistakes too. It changes projects, plug-in
> settings and files. It comes without any warranty, and the author is not responsible for lost work or other damage, as far as the law allows (see `LICENSE`).
> **Test it first** in a virtual machine or on a test computer, with copies of projects or projects made only for trying it. Never let it work on the only copy of a song, and keep backups.

![The page Tools of the settings window: pads that do several things with one click](docs/images/window-tools.png)

One MCP server (`fl-studio`, Python package `fl_studio/`) that lets an AI model work with FL Studio 2026:

- read the state of a running FL Studio (project, mixer, channels, patterns, playlist, plug-ins) through a MIDI bridge script;
- make guarded live changes (mixer, channels, plug-in parameters, patterns, playlist, transport), one write per call (or an ordered series with `fl_apply`), each with a receipt;
- listen to what FL plays now, measure it, and move the loudness and tone of the Master towards a target;
- put effects, instruments, samples and sidechain compression into the open project, and edit its notes, without loading it again;
- change the open project through a new version of its file: notes, clips, automation clips, effects, EQ, sends, patterns, channels;
- set up a drum, vocal, music or bass bus, an effect chain, a reverb or delay send with one request;
- inspect, verify and build FLP project files offline, render them with FL closed and measure the audio;
- talk to FL's built-in assistant (Gopher) through its panel;
- split a song into stems with a separation model that you install yourself;
- search a local Loopcloud catalogue (samples, MIDI files, synth presets, packs; read-only) and a production knowledge base (`knowledge/`);
- find the sounds of Loopcloud Play and the kits of Loopcloud Drum that are on your disk and put them into the open project;
- find the presets of Serum 2 on your disk by name, tag or author and load them, when Serum 2 is installed and activated.

**It also tells the assistant how to work on music.** The files in `knowledge/` cover harmony, melody, arrangement, sound design, mixing and
mastering, and [What to fix first](knowledge/15-what-to-fix-first.md) leads from "it is muddy" or "it is boring" to the likely cause and the first
thing to try. They are written in our own words from common studio practice. Your ears decide, not the text.

**Hear an example:** [Umbra Pulse](examples/umbra-pulse/), an 8-bar techno loop that an AI model made from one sentence, with nothing but this server,
and the whole track (2:52) that a second model made of it. The folder has the prompt, the plans and the MP3 files, so you can make them again.

31 tools, 233 operations. Start every session with the `guide` tool: it says whether this computer is ready and gives
step-by-step recipes. `capabilities` then says what is usable right now, what blocks the rest, and how each operation was proven. Tool reference: `docs/TOOLS.md`.

## Status of this release

- Developed and tested on **one** computer: Windows 11, FL Studio 2026 26.1.7 and 26.2.3, Python 3.12–3.14.
  Expect rough edges and please report them.
- Windows only (the bridge installer reads the Windows registry; rendering starts `FL64.exe`).
- 211 of the 233 operations have `native_test` evidence: 142 were exercised on a running FL Studio 2026, the other
  69 are file and analysis tools run on real data;
  8 are documented but not offered, 8 were tested only in part, 6 (the bases of knowledge) by tests and a trial without FL. `capabilities` shows which is which.
- Installation on a second computer with FL Studio has not been tested.
- Documentation, code, tool descriptions and error messages are in English.
- Building new projects (`music_run`, `flp build`) starts from a template: `flp starter_template` makes a first one out of the sounds FL Studio
  installs, or use a project of your own (`flp scan_template` / `save_template`). See `docs/TEMPLATES.md`.

## What you need (and who licenses it)

| Component | Needed for | Licence | Shipped here |
|---|---|---|---|
| This repository | everything | PolyForm Noncommercial 1.0.0 with a permission for music (`LICENSE`, `NOTICE`) | yes |
| PostFader bridge code (vendored, modified) | the MIDI bridge | Apache-2.0 (`fl_studio/bridge/LICENSE-POSTFADER`, `NOTICE-POSTFADER`, `docs/VENDORED.md`) | yes |
| Beat This! (small, as ONNX) and Basic Pitch models, unmodified by us | bars and chords in `audio_analyze` | MIT, Apache-2.0 (`fl_studio/data/models/LICENSE-*`, `NOTICE-BASIC-PITCH`) | yes |
| Python 3.12+ and the packages in `requirements.txt` | the server | PSF, MIT, BSD, Apache-2.0; libsndfile inside `soundfile`: LGPL | in the Windows installer (list: `THIRD-PARTY.txt`); else installed by `pip` |
| FL Studio 2026 | live control, rendering | commercial, Image-Line; your own licence | no |
| A virtual MIDI port (e.g. loopMIDI) | the bridge | third-party freeware; read its own terms | no |
| FFmpeg | decoding MP3, tempo change, stems | LGPL/GPL | no |
| `audio-separator` and its models | `audio_prepare separate` only | MIT; the models have terms of their own | no |
| Loopcloud, with Loopcloud Play and Drum | `samples_find`; their sounds in `presets` and `plugin.add` | subscription; your own account | no |
| Samples, presets, plug-ins, project templates | making music | whatever you own | no |

No samples or sound presets are shipped, and one short piece of music: the example below. The only project file is `fl_studio/data/mix_chains.flp`: an empty project with
mixer chains of FL Studio's own effects, used by `mix_setup`.

## Install

**Windows installer (new in 0.15.0):** download the file ending in `-setup.exe` from the
[releases page](https://github.com/PawelBRT/fl-studio-mcp/releases). It brings its own Python, needs no administrator rights and opens the settings
window on "First steps", which leads through the rest: the virtual MIDI port (you install loopMIDI yourself), the bridge script, FL's MIDI settings
and the entry in your assistant. The file is not code-signed, so Windows may warn about an unknown publisher; compare it with `SHA256SUMS.txt`
(`certutil -hashfile <file> SHA256`). It was tried on a clean Windows Server 2022, not yet on a second computer with FL Studio. An existing
installation from the source keeps working; do not register both in the same assistant.

**Guided, from the source:** with Python 3.12 or newer, in the repository root run `py install.py`. It asks before every step: packages, the
bridge script for FL (FL closed), the entry in the MCP clients it finds (shown first, with a backup). It downloads only the
Python packages. You make the virtual MIDI port, set FL's MIDI settings (step 5) and install FFmpeg yourself.
`py install.py --check` changes nothing and says what is missing. Undo the client entry:
`.venv\Scripts\python.exe -m fl_studio.client_setup --undo`.

**By hand:**

1. Python 3.12 or newer. In the repository root:

   ```
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. Check the installation (FL Studio is not needed for this); it starts the server and lists its tools:

   ```
   .venv\Scripts\python.exe scripts/smoke_mcp.py
   ```

   Optional: put FFmpeg on the `PATH`. Reading MP3, tempo changes and splitting a song into stems need it.

3. Create a virtual MIDI port named `Selekta MCP Studio FL Community` (for example with loopMIDI) and keep it running. Updating from an older version? Your port
   (`Selekta MCP`, `PostFader`, or the name you chose) keeps working, nothing has to be renamed; read that name wherever this page says `Selekta MCP Studio FL Community`.

4. Install the bridge script into FL Studio (FL closed; FL must have been started at least once before):

   ```
   .venv\Scripts\python.exe -m fl_studio.bridge.install
   ```

   It copies `fl_studio/bridge/fl_script/device_UniversalBridge.py` into FL's user folder
   (`Settings/Hardware/Universal Bridge/`), stamped with its hash; an existing different copy is backed up first.
   Details and the `--user-data-dir` option: `docs/BRIDGE-INSTALL.md`.

5. Start FL Studio. Options → MIDI settings: enable `Selekta MCP Studio FL Community` as Input **and** Output, give both the same port
   number, and set the Input's controller type to `Universal Bridge`. View → Script output must end with
   `ready: MIDI`. No connection? `docs/TROUBLESHOOTING-MIDI.md`.

## The settings window

`.venv\Scripts\pythonw.exe -m fl_studio.control` (from the installer: the Start menu) opens a window in English or Polish with an icon next to the clock.
It shows what is ready, what the assistant changed, and the knowledge base with your own notes; it sets folders, extra permissions and single
operations on or off. "Keep the screen on" stops Windows from turning the screen off while the window or its icon runs. "Tell me about new versions" asks the releases page once a day whether a newer version is out and shows a button; it installs nothing. **Pause** lets the assistant only read. The window is optional: the server works without it. Its page **Tools** has buttons for you, without an
assistant: check your song, compare versions blind, find a sound and put it into the project, set a ready or your own mixer setup, make buttons of your own, set up a sidechain, save a new version.
The page **Saving** protects your work: after the assistant's changes save a new version (song_2, song_3 ...) or the open file by itself, and choose how
often FL Studio copies the project. Saving by itself is off until you turn it on.

| Start | Saving | Switches |
| --- | --- | --- |
| ![Start page](docs/images/window-start.png) | ![Saving](docs/images/window-saving.png) | ![Switches](docs/images/window-switches.png) |

## Register the server in your MCP client

Any MCP client that starts a local stdio server works. The entry (JSON form; use absolute paths of your clone):

```json
{
  "mcpServers": {
    "fl-studio": {
      "command": "C:\\path\\to\\fl-studio-mcp\\.venv\\Scripts\\python.exe",
      "args": ["-B", "-m", "fl_studio.server"],
      "env": {
        "PYTHONPATH": "C:\\path\\to\\fl-studio-mcp",
        "FL_BRIDGE_ENABLE_MIDI": "1",
        "FL_BRIDGE_MIDI_PORT": "Selekta MCP Studio FL Community",
        "FL_BRIDGE_ALLOW_DESKTOP_INPUT": "0"
      }
    }
  }
}
```

Restart the client afterwards.
Only one copy of the server can hold the MIDI port at a time; copies started by several clients take turns.

### Settings window

`.venv\Scripts\pythonw.exe -m fl_studio.control` (in the repository root) opens a window with an icon next to the clock, in English or Polish. There you
see what is ready, turn the owner's switches on or off, turn single operations off, set folders, register the server in your assistants, and write your own
notes for the knowledge base (`knowledge/my-notes/`). `--hidden` starts it with the icon only. A list shows every change, also of a switch changed
outside the window. The window is for you, not for the assistant; it is not a lock against a program that may write files on your computer.

### Settings (environment variables)

The paths and the MIDI backend can also be set in the settings window (`state/settings.json`); a value in the client's entry wins.

| Variable | Meaning | Default |
|---|---|---|
| `FL_BRIDGE_ENABLE_MIDI` | `1` switches the MIDI bridge on | off |
| `FL_BRIDGE_MIDI_PORT` | name of the virtual MIDI port | none on Windows: must be set |
| `FL_BRIDGE_MIDI_BACKEND` | `rtmidi`, `winmm` (Windows' own MIDI functions) or `auto`: `winmm` only when `python-rtmidi` is missing | `auto` |
| `FL_EXTRA_PRESET_ROOTS` | more folders with `.SerumPreset` files, separated by `;` | none |
| `FL_BRIDGE_ALLOW_DESKTOP_INPUT` | keep at `0` | `0` |
| `FL_STUDIO_PATH` | path of `FL64.exe` when FL is not in the default place | searched under `Program Files\Image-Line` |
| `FL_SEPARATOR_PYTHON`, `FL_SEPARATOR_MODELS` | Python with `audio-separator`; folder of its models | the server's Python, then `%LOCALAPPDATA%\Programs\Python`; `state/separation-models` |
| `FL_FACTORY_DATA_ROOT` | FL's install folder (factory samples) | `C:\Program Files\Image-Line\FL Studio 2026` |
| `FL_LOOPCLOUD_HOME` | content folder of Loopcloud Play and Drum, when you chose another one in the plug-in | their usual folders |
| `FL_STUDIO_USER_DATA_DIR` | FL's user data folder | Windows registry, then `Documents\Image-Line\FL Studio` |

## First steps

1. `guide` (no arguments): what is ready or missing on this computer, and the recipes. `capabilities`: what is usable now.
2. `fl_state` with `scope: "connection"`: the bridge answers and reports the FL version.
3. `fl_state` with `scope: "project"`, `"mixer"`, `"channels"`: read your open project. Reads never change anything.
4. A live change: read the state, switch write mode on with `fl_write_mode`, send one `fl_set` with the session
   fingerprint and the value you observed (`expected_before`), read the receipt. `docs/TOOLS.md`.

Instructions for the model itself are in `AGENTS.md`; give that file to your assistant.

## Two assistants on one project (optional): AI Bridge

This server works with one assistant. If you use more than one (for example Claude, Codex, GitHub Copilot or Antigravity),
a separate project by the same author lets their chats talk to each other, wake each other and hold a council, while you
watch and approve in one window: **[AI Bridge for Windows](https://github.com/PawelBRT/AI-Bridge-Releases)**
([download the latest release](https://github.com/PawelBRT/AI-Bridge-Releases/releases/latest)).

How two assistants can share the work in FL Studio:

1. Register `fl-studio` in both clients (see above) and install AI Bridge.
2. Type the same line in both chats, as the whole message: `aibridge pair flstudio`.
3. Give them different roles, for example: "You write the bass line and the chords as notes. The other assistant checks
   them, puts them into a copy of my project and measures the result. Agree through AI Bridge."
4. Let only **one** of them make live changes in FL Studio. The other reads, proposes and reviews. Each client starts its own copy of the server, and the copies take turns on the MIDI port (it is released after 15 s without use; until then the other one waits or gets `PORT_OWNED`),
   and two assistants changing one project make its state unpredictable for each other.

AI Bridge is not needed for anything in this repository. It is an alpha version, not open source, free for noncommercial
use under its own licence; read its warnings before you install it.

## Safety model

1. Reading is the default. Writing needs write mode, switched on separately; every project load switches it off.
2. Every write carries the session fingerprint and, where the operation takes one, the observed state before; one write per call
   (`fl_apply`: up to 32 in order, stopped at the first doubt), never retried,
   never repeated through another route.
3. An uncertain result (`unknown`, `verified: false`) latches all writes; only `fl_write_ack` clears the latch, after
   the real state has been checked in FL.
4. No desktop input (keyboard, mouse) is sent to FL: `FL_BRIDGE_ALLOW_DESKTOP_INPUT=0`. Three exceptions:
   `gopher_ask open_panel` presses Alt+F1 to open a closed Gopher panel, and `notes.edit` starts its own Piano Roll script from FL's
   Tools menu and with Ctrl+Alt+Y; it is off until you turn it on (`python scripts/piano_roll_switch.py on`). `playlist.clips` may bring
   FL's window to the front to copy or clear clips; also off until you turn it on (`python scripts/fl_front_switch.py on`).
5. Gopher prompts are approved only by `gopher_ask approve`, only when the owner's policy switch
   (`state/gopher/policy.json`) is on and only for known prompts; Gopher's answers are untrusted data.
6. Rendering and FLP building only with FL closed (changes to the open project go through `fl_edit_project`); FLP files only inside the workspace, never overwritten.
7. No tool saves over the open project file; use `fl_save_version`. Only you can choose that in the settings window (page Saving), off by default.
8. A measurement (peaks, LUFS, key) is not a listening test, and the tools say so.

## Documentation

- `docs/TOOLS.md` tools and examples; `docs/FL-STATE.md` read scopes; `docs/WRITE-OPERATIONS.md` the write path.
- `docs/KNOWN-ISSUES.md`; `docs/CHANGELOG.md`.
- `docs/MUSIC-PLAN-1.0.md` the plan format; `docs/TEMPLATES.md` templates; `docs/EDIT-LOOP.md` notes without the Piano Roll.
- `docs/BRIDGE-INSTALL.md`, `docs/TROUBLESHOOTING-MIDI.md`, `docs/VENDORED.md`.
- `knowledge/README.md` the production knowledge base served by the `kb` tool.

## Made for the FL Studio community

This project grows step by step. Some parts work well, others are still simple, and the knowledge bases (techno, house, remix, Serum 2, Splice, Loopcloud) are first versions
with plenty of room to grow. Your experience can make them better:

- Know a technique, a groove or a way of working that helps? Send it in your own words and it may become part of the knowledge base, with your name if you like.
- Found an error, or have an idea? Tell me what you did and what happened. Every suggestion is welcome.

[Write here](https://github.com/PawelBRT/fl-studio-mcp/issues). Please send only what you wrote yourself and agree to share under the licence of this project.

## Support the project

If you like this project, you can buy the author a coffee: **[ko-fi.com/pawelbrt](https://ko-fi.com/pawelbrt)**.
It is a voluntary gift, not a purchase: it gives nothing in return (no support, features or priority).

I build this in my own time and pay for the AI tools it is developed with myself, so that is where donations go first. They are welcome and never expected.

**Sponsorship does not have to be money.** If you make or sell tools for musicians, these are very welcome too:

- a free or test licence (NFR) for a plug-in that works in FL Studio, an instrument or an effect,
- a licence for another music program or tool,
- a membership or subscription, for example to a sample library or a course.

They let me test this project with more of what musicians use and, where it is possible, add support for it. What I add and when stays my decision, and a
sponsor is named here only if they want it. Write to me through [Ko-fi](https://ko-fi.com/pawelbrt) or [open an issue](https://github.com/PawelBRT/fl-studio-mcp/issues).

## Licence

Copyright 2026-2027 PawelBRT. PolyForm Noncommercial License 1.0.0 with an additional permission for music; the full text in `LICENSE` is what counts. In short:

- **You may** use it for free, read and change the code, and pass it on for free, changed or not, with the same licence and the notices in `LICENSE` and `NOTICE`.
- **Music is free of this limit:** make it, get paid for it, sell it. This project claims nothing in your songs; the terms of the samples and plug-ins you use still apply.
- **You may not** sell the software or anything built on its code, put it into a paid product, or offer it as a paid service. Would you like to? Ask first ([open an issue](https://github.com/PawelBRT/fl-studio-mcp/issues)).

These limits do not cover the code taken from PostFader: it stays under Apache-2.0 with its own licence and notice files. FL Studio, Gopher,
Loopcloud, loopMIDI and other product names belong to their owners; this project is not affiliated with them.
