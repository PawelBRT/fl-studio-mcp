# Code taken from PostFader

Parts of `fl_studio/` come from the PostFader FL Studio MCP server (Apache-2.0, upstream commit
`480bedd1cde98fe272c5e02f66efd7aa83315d0b`). Its licence and notice are in `fl_studio/bridge/LICENSE-POSTFADER` and
`fl_studio/bridge/NOTICE-POSTFADER`. Each copied Python module names its origin and what was changed in its first lines.

| Here | Upstream (`fl_studio_mcp/`) | Changed |
|---|---|---|
| `fl_studio/bridge/client.py` | `bridge_client.py` | import paths; more read commands; a second MIDI backend (Windows, without python-rtmidi); three messages |
| `fl_studio/bridge/request_budget.py` | `request_budget.py` | only these two comment lines added |
| `fl_studio/bridge/host_config.py` | `host_config.py` | wording of one message |
| `fl_studio/bridge/mixer_failure.py` | `mixer_failure.py` | two more commands in the list (effect slot on/off and mix) |
| `fl_studio/bridge/parameter_failure.py` | `parameter_failure.py` | only these two comment lines added |
| `fl_studio/bridge/stamp.py` | `bridge_stamp.py` | only these two comment lines added |
| `fl_studio/bridge/install.py` | `bridge_install.py` | import paths and folder name; finds the FL data folder in the Windows registry and in this program's settings; messages |
| `fl_studio/bridge/fl_script/device_UniversalBridge.py` | `_bridge/device_UniversalBridge.py` | extended: a maintained fork with extra read and write handlers |
| `fl_studio/render/saved_project.py` | `saved_project_render.py` | compares FL versions by folder name only when it looks for FL64.exe |
| `fl_studio/audio/audio.py` | `audio.py` | import paths; reads Ogg Vorbis packed in a WAV |
| `fl_studio/audio/contracts.py` | `contracts.py` | only these two comment lines added |
| `fl_studio/audio/music_analysis.py` | `music_analysis.py` | the import of .creative replaced by three small note models written here (melody transcription is not included) |

Comments in the bridge script name some files of its original project and of the author's test records; they are not part of this repository.

Everything else here is not from PostFader. `fl_studio/data/mix_chains.flp` was saved by us in FL Studio and holds settings of its own plug-ins, no audio; the icon is our own drawing.
