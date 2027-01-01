"""Sounds of Loopcloud Play and kits of Loopcloud Drum as presets: their files, put into the state FL keeps for the plug-in.

A ``.lcpk`` (Play) or ``.lcdk`` (Drum) file is JSON. The plug-in saves the same JSON under ``kit`` in the state of a project
(seen in projects saved by FL 26.2.3), so a preset can be made from FL's own database entry of the plug-in and one of these
files. Only files on this disk are listed; nothing is downloaded and Loopcloud's account files are not read.
"""
from __future__ import annotations

import json
import os
import struct
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .bridge import host_config
from .flp.format import FlpError, Project

VENDOR = "Loopmasters"
HOME_ENV = "FL_LOOPCLOUD_HOME"               # the folder chosen under "Content home, Set folder" in the plug-in
SOURCES = {                                 # source: plug-in, file suffix, the lists and objects a file must hold, the rest of the state
    "loopcloud_play": ("Loopcloud Play", ".lcpk", {"samples": list, "sound": dict}, {}),
    "loopcloud_drum": ("Loopcloud Drum", ".lcdk", {"pads": list, "effects": dict},
                       {"outputs": [-19] * 16, "loadTogglers": {"soundParams": True, "effects": True, "patterns": True, "muteSolo": True,
                                                                "samples": True}, "view": {"store": False, "library": False, "edit": False}}),
}
MAX_BYTES = 4 * 1024 * 1024
MAX_FILES = 5000
STATE = 53                                                     # the record of FL's plug-in wrapper that holds the state
# FL's frame around a VST3 state, the end of the plug-in's own part (bypass off), and an empty controller part
HEAD = struct.pack("<4I", 1, 1, 64, 0) + struct.pack("<2I", 1, 0) + bytes(56) + struct.pack("<I", 3)
TAIL = bytes(8) + b"JUCEPrivateData\0\1\1Bypass\0\1\1\3\0" + struct.pack("<Q", 29) + b"JUCEPrivateData"
CONTROLLER = struct.pack("<IQ", 4, 0)
OUTPUTS = {30: struct.pack("<4I", 0, 1, 0, 0), 32: struct.pack("<3I", 0x80000001, 1, 0)}


class SoundError(ValueError):
    pass


def folders(source: str, environ: Mapping[str, str] | None = None) -> list[Path]:
    plugin = SOURCES[source][0]
    env = os.environ if environ is None else environ
    found = []
    if env.get("PROGRAMDATA"):
        found.append(Path(env["PROGRAMDATA"]) / VENDOR / plugin / "assets")
    if env.get("USERPROFILE"):
        found += [Path(env["USERPROFILE"]) / part / VENDOR / plugin for part in ("Documents", "OneDrive/Documents")]
    documents = host_config.windows_known_documents_dir() if environ is None else None      # the folder may have been moved
    if documents is not None and documents / VENDOR / plugin not in found:
        found.append(documents / VENDOR / plugin)
    if env.get("APPDATA"):
        try:
            found += sorted(path for path in (Path(env["APPDATA"]) / VENDOR / plugin).glob("*/downloaded"))
        except OSError:
            pass
    chosen = Path(env[HOME_ENV].strip()) if env.get(HOME_ENV, "").strip() else None
    if chosen is not None and chosen.is_absolute() and chosen != Path(chosen.anchor):      # not a whole drive
        found += [chosen / plugin, chosen / VENDOR / plugin]
    return found


def sounds(source: str, environ: Mapping[str, str] | None = None) -> dict[str, Path]:
    """{name: file}, by name; the first of two files with the same name counts."""
    out: dict[str, Path] = {}
    seen: set[str] = set()
    for folder in folders(source, environ):
        try:
            files = sorted(folder.rglob("*" + SOURCES[source][1])) if folder.is_dir() else []
        except OSError:
            continue
        for path in files[:MAX_FILES]:
            try:
                inside = path.resolve().is_relative_to(folder.resolve())      # a link may lead out of the library
            except (OSError, RuntimeError):
                continue
            if inside and path.stem == path.stem.strip() and path.stem.casefold() not in seen and path.is_file():      # an id is read without outer spaces
                seen.add(path.stem.casefold())
                out[path.stem] = path
    return dict(sorted(out.items(), key=lambda item: item[0].casefold()))


def roots(environ: Mapping[str, str] | None = None, *, only: str | None = None) -> list[dict[str, Any]]:
    """The entries for ``preset_scan``: sources without a folder of ``.fst`` files. ``only``: look for one source; another name finds none."""
    found = [(source, sounds(source, environ)) for source in SOURCES if only in (None, source)]
    return [{"source": source, "path": None, "sounds": files} for source, files in found if files]


def metadata(source: str) -> dict[str, Any]:
    return {"plugin": SOURCES[source][0], "vendor": VENDOR, "format": "vst3", "has_plugin_state": True, "wrapper_bytes": 0, "state_bytes": 0}


def read_kit(path: Path, source: str) -> dict:
    try:
        if path.stat().st_size > MAX_BYTES:
            raise SoundError("the sound file is larger than any known one")
        kit = json.loads(path.read_bytes().decode("utf-8-sig"))
    except OSError as exc:
        raise SoundError(f"{type(exc).__name__}: the sound file could not be read") from exc
    except (ValueError, RecursionError) as exc:
        raise SoundError("the sound file is not readable JSON") from exc
    plugin, _suffix, parts, _rest = SOURCES[source]
    if not isinstance(kit, dict) or any(not isinstance(kit.get(key), kind) for key, kind in parts.items()):
        raise SoundError(f"the file is not a sound of {plugin}")
    return kit


def state(kit: dict, source: str) -> bytes:
    whole = {"kit": kit, **SOURCES[source][3], "additionalState": {"midiAssignments": []}}
    try:
        body = json.dumps(whole, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8") + TAIL
    except (ValueError, RecursionError) as exc:      # characters or numbers that are not valid JSON
        raise SoundError("the sound file holds text or numbers the plug-in cannot read") from exc
    return HEAD + struct.pack("<Q", len(body)) + body + CONTROLLER


def preset(entry: bytes, kit: dict, source: str) -> bytes:
    """A ``.fst`` file: FL's database entry of the plug-in (``entry``) with the state of ``kit``."""
    return with_state(entry, SOURCES[source][0], state(kit, source))


def with_state(entry: bytes, plugin: str, content: bytes) -> bytes:
    """FL's database entry of a VST3 instrument with ``content`` as its saved state."""
    try:
        project = Project.parse(entry)
        places = [n for n, (event, _value) in enumerate(project.events) if event == 213]
        blob = project.events[places[0]][1] if len(places) == 1 else b""
        records, pos = [], 4
        while pos < len(blob):
            kind, size = struct.unpack_from("<IQ", blob, pos)
            if pos + 12 + size > len(blob):
                raise SoundError("FL's entry of the plug-in ends in the middle of a record")
            records.append((kind, blob[pos + 12:pos + 12 + size]))
            pos += 12 + size
    except (FlpError, struct.error, IndexError) as exc:
        raise SoundError("FL's entry of the plug-in could not be read") from exc
    kinds = [kind for kind, _value in records]
    if dict(records).get(54, b"").rstrip(b"\0") != plugin.encode() or 52 not in kinds or len(set(kinds)) != len(kinds):
        raise SoundError(f"FL's entry is not the VST3 version of {plugin}")
    rows = [row for row in records if row[0] not in (STATE, *OUTPUTS)]
    rows[1:1] = list(OUTPUTS.items())
    rows.append((STATE, content))
    project.events[places[0]] = (213, blob[:4] + b"".join(struct.pack("<IQ", kind, len(value)) + value for kind, value in rows))
    return project.serialize()
