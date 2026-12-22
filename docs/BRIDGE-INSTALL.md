# Installing the bridge script in FL (fork since 2026-11-15)

The script `fl_studio/bridge/fl_script/device_UniversalBridge.py` runs inside FL, not in this repository. FL runs a
copy from its own user folder, so a change in the repository has no effect until that copy is replaced and the script
is loaded again. Nothing in the repository does this by itself (the tests use a temporary folder, the MCP server
installs nothing).

## Where the installed copy is

`<FL data folder>/Settings/Hardware/Universal Bridge/device_UniversalBridge.py` (by default
`<Documents>/Image-Line/FL Studio/...`; with a moved data folder it follows the registry, see below).

`<Documents>` is the user's Documents folder (Windows: Known Folder). When the FL data has been moved, the default
folder comes from the Windows registry (since 2026-11-15): the value `Shared data` in
`HKCU\Software\Image-Line\Shared\Paths` plus `FL Studio`, if that folder exists; otherwise it falls back to the default
`<Documents>/Image-Line/FL Studio`. Order of precedence: `--user-data-dir`, the variable `FL_STUDIO_USER_DATA_DIR`,
the registry, Documents. Code: `fl_studio/bridge/install.py` (`user_data_dir`, `registry_user_data_dir`,
`target_path`, `deploy`; test with a fake registry: `tests/test_bridge_install_registry.py`). The installer still only
copies a file; the registry is only read.

## The installer

```
.venv/Scripts/python.exe -m fl_studio.bridge.install                  # copies and stamps
.venv/Scripts/python.exe -m fl_studio.bridge.install --print-source   # only the source path
```

`deploy()`:

1. requires an existing `Settings/Hardware` folder (FL creates it on first start), otherwise it fails;
2. puts the SHA-256 of the original file into the copy, in place of the empty
   `BRIDGE_SOURCE_SHA256 = ""  # injected-by-install` (the script cannot compute it itself: FL does not let it read
   files);
3. if a different copy is already at the target, first saves it as `device_UniversalBridge.py.bak-<date-time>`;
4. writes the new copy. If the installed copy is already identical byte for byte, it does nothing (`changed: false`).

The installed hash is the SHA-256 of the bytes of the file in the repository. That file has LF line endings
(`.gitattributes`: `-text`), so the hash is the LF one; a copy built from a CRLF checkout reports the CRLF hash, which
the host also accepts (`write_rules.accepted_source_hashes()`: exactly these two versions of the new script, and no
other).

## FL must be restarted after installing

FL loads controller scripts at start and when a MIDI port assignment changes. After replacing the file, restart FL
(or, if the script only needs reloading, use `View > Script output > Reload script` in the open FL). A restart closes
the current project, so only the owner of the session does it (or a supervisor with the owner's consent), after saving
the project; the MCP server does not do it, and the owner's session must not be closed to "repair" a state
(rule 1 in `AGENTS.md`).

The MIDI port and the `Universal Bridge` assignment stay as they are (see `README.md`, step 3). The Script output view ends
with `ready: MIDI`.

## What the host does while FL still runs the old copy

| Situation | Behavior |
|---|---|
| The earlier `fl_state` reads (21 scopes) | work as before; reads are not restricted by the hash |
| `fl_state` scopes `api_inventory`, `markers`, `shuffle_rec` | `ok: false`, code `BRIDGE_SCRIPT_OUTDATED`, `outcome: refused`; the message says FL has an older copy and points to this document; nothing was changed in FL |
| Every write (`fl_set`, `fl_patterns`, `fl_transport`, `fl_save_version`, `fl_write_mode`) | refused before sending: `BRIDGE_SOURCE_MISMATCH` ("the running bridge script is not the one the write contracts were extracted from ... install the current script and restart FL"), nothing sent, no latch set |
| A read after a write during an operation | `POSTREAD_BRIDGE_SOURCE_MISMATCH` (does not happen in a correct run: the write never started) |

So after the host code is deployed and before the script is installed, FL can only be read. Writes return after
installation.

## Verification after the restart

1. `fl_state connection`: `session.bridge_source_sha256` equals the LF hash of the new script (see
   `docs/CHANGELOG.md` of 2026-11-15 or `fl_studio/data/bridge_write_contracts.json`, `source_sha256`) or its CRLF
   version.
2. `fl_state api_inventory {"module": "midi"}` and `fl_state markers` return `ok: true`; `fl_state shuffle_rec` returns
   `raw_value` (the unit is compared with "Main Swing" in the UI only in a live trial).
3. Only then do writes (`fl_write_mode`) pass the hash check again.
