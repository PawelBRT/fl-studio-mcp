"""Plug-in presets (.fst files) for ``fl_edit_project``: each one is put into a small donor project.

An .fst file holds the events a project keeps for a plug-in (201 name, 212 window, 213 state). ``expand`` writes them
into a copy of the FL-made ``data/mix_chains.flp``, on a plug-in channel or in an effect slot, and turns ``preset`` into
the ordinary donor fields. From there the existing donor path does all the work and all the checks.
"""
from __future__ import annotations

import copy
import hashlib
import os
import struct
import tempfile
from pathlib import Path

from . import loopcloud_sounds, preset_scan, serum_presets
from .flp import build as flp_build
from .flp.format import MAX_CHANNELS, FlpError, Project, _validate_wrapper_slot, plugin_channel_events
from .sample_paths import factory_root

FOLDER = Path("projects/_prepared/preset-donors")
CHANNEL, CHANNEL_NAME, INSERT, INSERT_NAME, SLOT = 1, "Preset", 1, "Drum Bus", 0
MAX_PRESET_BYTES = 64 * 1024 * 1024
WRAPPER = "Fruity Wrapper"
_CHANNEL_DONOR = {"donor_flp", "donor_channel", "expected_donor_channel_name", "donor_sha256"}
_SLOT_DONOR = {"donor_flp", "donor_insert", "expected_donor_insert_name", "donor_slot", "expected_donor_plugin",
               "donor_sha256", "allow_wrappers"}


class PresetDonorError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def _wide(value: bytes) -> bytes:
    """Old preset files store the plug-in name in one byte per letter; projects need UTF-16."""
    if len(value) >= 4 and value[1] == 0 and value[-2:] == b"\x00\x00":
        return value
    return (value.rstrip(b"\x00").decode("latin-1") + "\x00").encode("utf-16-le")


def read_preset(preset: str, root: Path) -> tuple[dict[int, bytes], str]:
    """({201, 212, 213}, "generator" or "effect") of a preset given by its ``presets`` id or a workspace path."""
    try:
        path, source, relative = preset_scan.locate_preset(preset, workspace_root=root)
    except preset_scan.PresetScanError as exc:
        raise PresetDonorError(exc.code, exc.message) from exc
    if path.stat().st_size > MAX_PRESET_BYTES:
        raise PresetDonorError("PRESET_UNSUPPORTED", f"{path.name} is larger than 64 MB")
    try:
        rows = Project.parse(preset_scan.preset_bytes(path, source)).events
        events = dict(rows)
        if 201 in events:
            events[201] = _wide(events[201])
            plugin = events[201].decode("utf-16-le").rstrip("\x00")
    except preset_scan.PresetScanError as exc:
        raise PresetDonorError(exc.code, exc.message) from exc
    except (FlpError, ValueError, struct.error, IndexError) as exc:
        raise PresetDonorError("PRESET_UNSUPPORTED", f"{path.name} is not a readable FL preset") from exc
    if 201 in events and not plugin.strip():
        raise PresetDonorError("PRESET_UNSUPPORTED", f"{path.name} does not name its plug-in")
    if any([event for event, _ in rows].count(wanted) > 1 for wanted in (201, 212, 213)):
        raise PresetDonorError("PRESET_UNSUPPORTED", f"{path.name} holds more than one plug-in")
    if not {201, 212, 213} <= set(events) or len(events[212]) != 52 or not events[213]:
        raise PresetDonorError("PRESET_HAS_NO_STATE", f"{path.name} names a plug-in but holds no saved state; choose a real preset")
    found = {event: events[event] for event in (201, 212, 213)}
    if source == serum_presets.SOURCE:
        kind = serum_presets.preset_info(path)["kind"]
    elif source in loopcloud_sounds.SOURCES:
        kind = "generator"
    else:
        kind = preset_scan._kind_from_rel(Path(relative).parent.parts)
    if plugin.casefold() == WRAPPER.casefold():
        found[201] = (WRAPPER + "\x00").encode("utf-16-le")
        try:
            _validate_wrapper_slot([(213, found[213])], path.name)
        except FlpError as exc:
            raise PresetDonorError("PLUGIN_NOT_INSTALLED", str(exc)) from exc
    else:   # FL's own plug-ins: the program folder says what they are
        plugins = factory_root() / "Plugins" / "Fruity"
        kinds = [k for k, folder in (("generator", "Generators"), ("effect", "Effects")) if plugin and (plugins / folder / plugin).is_dir()]
        if len(kinds) == 1:
            kind = kinds[0]
    if kind == "unknown":
        raise PresetDonorError("PRESET_KIND_UNKNOWN", f"{path.name}: cannot tell an instrument from an effect; keep the file "
                                                      "in a folder named Generators or Effects")
    return found, kind


def donor_bytes(events: dict[int, bytes], kind: str, project: Project) -> bytes:
    """A donor project with the preset on channel 1 (instrument) or in slot 0 of insert 1 (effect)."""
    donor = Project.parse(flp_build.BUNDLED_FX_BANK.read_bytes())
    machine = dict(project.events).get(200)
    if machine is not None:      # the preset lies on this machine and read_preset has checked that its plug-in is installed here
        donor.events = [(event, machine if event == 200 else value) for event, value in donor.events]
    if kind == "generator":
        _start, end = donor._channel_span(CHANNEL - 1)
        rows = [(event, struct.pack("<H", CHANNEL) if event == 64 else events.get(event, value) if event in (201, 212, 213) else value)
                for event, value in plugin_channel_events()]
        donor.events[end:end] = rows
        donor.channels = CHANNEL + 1
    else:
        start, end = donor._mixer_insert_slot_span(INSERT)
        for i in range(start, end):
            event = donor.events[i][0]
            if event == 98:      # the end of slot 0
                break
            if event in events:
                donor.events[i] = (event, struct.pack("<II", INSERT, SLOT) + events[212][8:] if event == 212 else events[event])
    data = donor.serialize()
    check = Project.parse(data)
    if kind == "generator" and check.channel_info().get(CHANNEL, {}).get("name") != CHANNEL_NAME:
        raise PresetDonorError("PRESET_UNSUPPORTED", "the donor project does not read back")
    return data


def _store(data: bytes, root: Path) -> tuple[str, str]:
    """Write the donor once, under its own hash; (workspace path, sha256)."""
    sha = hashlib.sha256(data).hexdigest()
    folder = (Path(root).resolve() / FOLDER).resolve()
    if not folder.is_relative_to(Path(root).resolve()):
        raise PresetDonorError("PATH_OUTSIDE_WORKSPACE", "the folder for preset donors leaves the workspace")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sha[:24]}.flp"
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
        handle, name = tempfile.mkstemp(dir=folder, suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
    return (FOLDER / path.name).as_posix(), sha


def _entries(request: dict):
    for field, donor_keys in (("instruments", _CHANNEL_DONOR), ("channel_presets", _CHANNEL_DONOR), ("mixer_fx_slots", _SLOT_DONOR)):
        rows = request.get(field)
        for position, item in enumerate(rows if isinstance(rows, list) else []):
            if isinstance(item, dict) and "preset" in item:
                where = f"request.{field}[{position}]"
                if not isinstance(item["preset"], str) or not item["preset"].strip():
                    raise PresetDonorError("INVALID_ARGUMENT", f"{where}.preset: the id of a preset from the presets tool")
                clash = sorted(donor_keys & set(item))
                if clash:
                    raise PresetDonorError("INVALID_ARGUMENT", f"{where}: preset replaces {clash}; give one or the other")
                if field == "mixer_fx_slots" and item.get("action") != "add":
                    raise PresetDonorError("INVALID_ARGUMENT", f"{where}: preset goes with action 'add'")
                yield field, where, item


def _donor_fields(field: str, path: str, sha: str, plugin: str) -> dict:
    if field == "mixer_fx_slots":
        return {"donor_flp": path, "donor_sha256": sha, "donor_insert": INSERT, "expected_donor_insert_name": INSERT_NAME,
                "donor_slot": SLOT, "expected_donor_plugin": plugin, "allow_wrappers": plugin == WRAPPER}
    fields = {"donor_flp": path, "donor_sha256": sha, "donor_channel": CHANNEL}
    return {**fields, "expected_donor_channel_name": CHANNEL_NAME} if field == "instruments" else fields


def placeholder(request: dict) -> dict:
    """The request with stand-in donor fields instead of presets, for checks of its shape only."""
    out = copy.deepcopy(request)
    for field, _where, item in _entries(out):
        del item["preset"]
        item.update(_donor_fields(field, "preset.flp", "0" * 64, "preset"))
    return out


def expand(request: dict, project: Project, root: Path) -> dict:
    """The request with every ``preset`` turned into a donor file made for ``project``."""
    if not any(True for _ in _entries(request)):
        return request
    out = copy.deepcopy(request)
    if len(project.channel_info()) >= MAX_CHANNELS and out.get("instruments"):
        raise PresetDonorError("DONOR_CLONE_REFUSED", f"at most {MAX_CHANNELS} channels")
    for field, where, item in _entries(out):
        events, kind = read_preset(item.pop("preset"), root)
        wanted = "effect" if field == "mixer_fx_slots" else "generator"
        if kind != wanted:
            raise PresetDonorError("PRESET_WRONG_KIND", f"{where}: this preset is for an {'effect' if kind == 'effect' else 'instrument'}")
        path, sha = _store(donor_bytes(events, kind, project), root)
        item.update(_donor_fields(field, path, sha, events[201].decode("utf-16-le").rstrip("\x00")))
    return out
