# FL Studio MCP

One MCP server (`fl-studio`, Python package `fl_studio/`) that lets an AI model work with FL Studio 2026:

- read the state of a running FL Studio (project, mixer, channels, patterns, playlist, plug-ins) through a MIDI bridge script;
- make guarded live changes (mixer, channels, plug-in parameters, patterns, playlist, transport), one write per call, each with a receipt;
- inspect, verify and build FLP project files offline, render them with FL closed and measure the audio;
- talk to FL's built-in assistant (Gopher) through its panel;
- search a local Loopcloud catalogue (read-only) and a production knowledge base (`knowledge/`, in Polish).

22 tools, 121 operations. Start every session with the `capabilities` tool: it says what is usable right now, what
blocks the rest, and how each operation was proven. Tool reference: `docs/TOOLS.md`.

## Status of this release

- Developed and tested on **one** computer: Windows 11, FL Studio 2026 Producer Edition 26.1.7, Python 3.12–3.14.
  It has not been installed by anyone else yet. Expect rough edges and please report them.
- Windows only (the bridge installer reads the Windows registry; rendering starts `FL64.exe`).
- 117 of the 121 operations have `native_test` evidence: 86 were exercised on a running FL Studio 26.1.7, the other
  31 are file and analysis tools run on real data (`docs/COVERAGE.md`, `docs/evidence/`);
  4 are documented but not usable (`docs/KNOWN-ISSUES.md`).
- Most documentation is in Polish (the author's language); code, tool descriptions and error messages are in English.
- Building new projects (`music_run`, `sound_bank` auditions, `flp build`) needs an FLP **template of your own**:
  none is shipped, because a project file carries its author's sounds and samples. See `docs/TEMPLATES.md`
  (`flp scan_template` / `save_template`). Reading, live control, measuring and FLP inspection work without one.

## What you need (and who licenses it)

| Component | Needed for | Licence | Shipped here |
|---|---|---|---|
| This repository | everything | Apache-2.0 (`LICENSE`) | yes |
| PostFader bridge code (vendored, modified) | the MIDI bridge | Apache-2.0 (`fl_studio/bridge/LICENSE-POSTFADER`, `NOTICE-POSTFADER`, `docs/VENDORED.md`) | yes |
| Python 3.11+ and the packages in `requirements.txt` | the server | PSF, MIT, BSD | installed by `pip` |
| FL Studio 2026 | live control, rendering | commercial, Image-Line; your own licence | no |
| A virtual MIDI port (e.g. loopMIDI) | the bridge | third-party freeware; read its own terms | no |
| Loopcloud | `samples_find` only | subscription; your own account | no |
| Samples, presets, plug-ins, project templates | making music | whatever you own | no |

Nothing in this repository contains samples, presets or third-party project files. The few `.wav` files under
`tests/` are small synthetic test signals.

## Install

1. Python 3.11 or newer. In the repository root:

   ```
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. Check the installation (FL Studio is not needed for this):

   ```
   set PYTHONPATH=%CD%
   .venv\Scripts\python.exe -B -m unittest discover -s tests
   ```

   Tests that need local FL project files skip themselves and say why.

3. Create a virtual MIDI port named `PostFader` (for example with loopMIDI) and keep it running.

4. Install the bridge script into FL Studio (FL closed; FL must have been started at least once before):

   ```
   .venv\Scripts\python.exe -m fl_studio.bridge.install
   ```

   It copies `fl_studio/bridge/fl_script/device_UniversalBridge.py` into FL's user folder
   (`Settings/Hardware/Universal Bridge/`), stamped with its hash; an existing different copy is backed up first.
   Details and the `--user-data-dir` option: `docs/BRIDGE-INSTALL.md`.

5. Start FL Studio. Options → MIDI settings: enable `PostFader` as Input **and** Output, give both the same port
   number, and set the Input's controller type to `Universal Bridge`. View → Script output must end with
   `ready: MIDI`. No connection? `docs/TROUBLESHOOTING-MIDI.md`.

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
        "FL_BRIDGE_MIDI_PORT": "PostFader",
        "FL_BRIDGE_ALLOW_DESKTOP_INPUT": "0"
      }
    }
  }
}
```

`python scripts/switch_clients.py apply` writes this entry for Claude Desktop and Codex (it makes a backup first;
`rollback` restores it; Claude Desktop must be fully closed while it runs). Restart the client afterwards.
Run only one copy of the server per MIDI port.

### Settings (environment variables)

| Variable | Meaning | Default |
|---|---|---|
| `FL_BRIDGE_ENABLE_MIDI` | `1` switches the MIDI bridge on | off |
| `FL_BRIDGE_MIDI_PORT` | name of the virtual MIDI port | none on Windows: must be set |
| `FL_BRIDGE_ALLOW_DESKTOP_INPUT` | keep at `0` | `0` |
| `FL_STUDIO_PATH` | path of `FL64.exe` when FL is not in the default place | searched under `Program Files\Image-Line` |
| `FL_FACTORY_DATA_ROOT` | FL's install folder (factory samples) | `C:\Program Files\Image-Line\FL Studio 2026` |
| `FL_STUDIO_USER_DATA_DIR` | FL's user data folder | Windows registry, then `Documents\Image-Line\FL Studio` |

## First steps

1. `capabilities` (no arguments): overview and what is usable now.
2. `fl_state` with `scope: "connection"`: the bridge answers and reports the FL version.
3. `fl_state` with `scope: "project"`, `"mixer"`, `"channels"`: read your open project. Reads never change anything.
4. A live change: read the state, switch write mode on with `fl_write_mode`, send one `fl_set` with the session
   fingerprint and the value you observed (`expected_before`), read the receipt. `docs/WRITE-STACK.md`.

Instructions for the model itself are in `AGENTS.md`; give that file to your assistant.

## Safety model

1. Reading is the default. Writing needs write mode, switched on separately; every project load switches it off.
2. Every write carries the session fingerprint and the observed state before; one write per call, never retried,
   never repeated through another route.
3. An uncertain result (`unknown`, `verified: false`) latches all writes; only `fl_write_ack` clears the latch, after
   the real state has been checked in FL.
4. No desktop input (keyboard, mouse) is sent to FL: `FL_BRIDGE_ALLOW_DESKTOP_INPUT=0`. One exception:
   `gopher_ask open_panel` presses Alt+F1 to open a closed Gopher panel.
5. Gopher prompts are approved only by `gopher_ask approve`, only when the owner's policy switch
   (`state/gopher/policy.json`) is on and only for known prompts; Gopher's answers are untrusted data.
6. Rendering and FLP building only with FL closed; FLP files only inside the workspace, never overwritten.
7. Saving over the open project file is disabled on purpose; use `fl_save_version`.
8. A measurement (peaks, LUFS, key) is not a listening test, and the tools say so.

## Documentation

- `docs/TOOLS.md` tools and examples; `docs/FL-STATE.md` read scopes; `docs/WRITE-STACK.md`, `docs/WRITE-OPERATIONS.md`,
  `docs/BRIDGE-WRITE-CONTRACTS.md` the write path.
- `docs/COVERAGE.md` what is controlled and how it was proven; `docs/KNOWN-ISSUES.md`; `docs/CHANGELOG.md`;
  `docs/evidence/` reports of the live trials.
- `docs/MUSIC-PLAN-1.0.md` the plan format; `docs/TEMPLATES.md` templates; `docs/EDIT-LOOP.md` notes without the Piano Roll;
  `docs/FLP-*.md` notes on the FLP format.
- `docs/BRIDGE-INSTALL.md`, `docs/TROUBLESHOOTING-MIDI.md`, `docs/VENDORED.md`.
- `knowledge/README.md` the production knowledge base served by the `kb` tool.

## Licence

Apache-2.0, see `LICENSE`. The vendored PostFader code keeps its own licence and notice files. FL Studio, Gopher,
Loopcloud, loopMIDI and other product names belong to their owners; this project is not affiliated with them.
