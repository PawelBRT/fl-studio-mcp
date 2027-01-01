"""The pads and setups of the page "Tools", for an assistant: list, make, delete and press them.

The same files as in the window and the same function that presses them; no second logic. A pad that is made here appears in the open
window by itself. Nothing is deleted for good: a pad or setup goes to ``projects/setups/deleted``.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from . import my_buttons, owner_tools, preset_scan, setups
from .setups import SetupError

DELETED = Path("projects/setups/deleted")
MAX_EFFECTS = 10


def _own(path: Path, root: Path) -> Path:
    """Inside projects/setups of this workspace, also after a link was followed."""
    if not path.resolve().is_relative_to(root.resolve() / "projects" / "setups"):
        raise SetupError("PATH_OUTSIDE_WORKSPACE", "the folder of the pads leads to another place")
    return path


def _inside(path: Path, root: Path) -> Path:
    if not path.resolve().is_relative_to(root.resolve()):
        raise SetupError("PATH_OUTSIDE_WORKSPACE", "the file or folder lies outside the workspace")
    return path


def needs(steps: list[dict]) -> list[str]:
    return my_buttons.names(steps)


def listing(root: Path) -> dict:
    ready = [my_buttons.get(my_buttons.PREFIX + short, root) for short in my_buttons.READY]
    return {"pads": [{"name": row["name"], "own": not row["name"].startswith(my_buttons.PREFIX), "needs": needs(row["steps"]), "steps": row["steps"]}
                     for row in [*my_buttons.listing(root), *ready]],
            "setups": [{"id": row["id"], "way": row["way"], "effects": [effect["plugin"] for effect in row["effects"]]} for row in setups.listing(root)],
            "group_pad": {"name": my_buttons.GROUP, "groups": list(my_buttons.GROUPS)}}


def _known(steps: list[dict], root: Path) -> None:
    """Setups and sounds that are not there are refused when the pad is made, not at its first press."""
    from .sample_paths import SampleError, resolve_sample
    for at, step in enumerate(steps):
        try:
            if step["do"] == "setup":
                setups.get(step["setup"], root)
            elif step["do"] == "sound" and step["what"] != "sample":
                preset_scan.locate_preset(step["id"], workspace_root=root)
            elif step["do"] == "sound" and not step["id"].startswith(("loopcloud:", "splice:")):
                resolve_sample(step["id"], root)
        except (SetupError, preset_scan.PresetScanError, SampleError) as exc:
            raise SetupError(getattr(exc, "code", "SAMPLE_NOT_FOUND"), f"steps[{at}]: {exc}") from exc


def make(root: Path, name: str, steps: list[dict], replace: bool = False) -> dict:
    _own(root / my_buttons.FOLDER, root)
    if name.strip().startswith(my_buttons.PREFIX):
        raise SetupError("SETUP_NAME", "a ready pad stays as it is; give another name")
    name = setups.good_name(name)
    _known(my_buttons.check(steps), root)
    old = None
    try:
        old = my_buttons.get(name, root)
    except SetupError as exc:
        if exc.code != "BUTTON_GONE":
            raise
    if old and not replace:
        raise SetupError("BUTTON_EXISTS", "there is a pad with this name; replace: true only when the user wants that one changed")
    if old:
        _put_away(root / my_buttons.FOLDER / f"{old['name']}.json", root)
    my_buttons.save(name, steps, root, by="assistant")
    made = my_buttons.get(name, root)
    return {"name": made["name"], "needs": needs(made["steps"]), "steps": len(made["steps"]), **({"replaced": True} if old else {}),
            "next": "It is on the page Tools, tab Pads, within a few seconds. Tell the user what it does and that they are asked before the first change."}


def _put_away(path: Path, root: Path) -> str:
    folder = _own(root / DELETED, root)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d-%H%M%S-%f}"
    target = folder / (f"{path.stem} {stamp}{path.suffix}" if path.is_file() else f"{path.name} {stamp}")
    try:
        os.replace(path, target)
    except OSError as exc:
        raise SetupError("SETUP_NOT_WRITTEN", f"{type(exc).__name__}: it could not be moved away") from exc
    return target.relative_to(root).as_posix()


def delete(root: Path, name: str | None = None, setup: str | None = None) -> dict:
    if (name is None) == (setup is None):
        raise SetupError("INVALID_ARGUMENT", "give the name of a pad or the id of a setup")
    if name is not None:
        if name.startswith(my_buttons.PREFIX):
            raise SetupError("SETUP_READY", "a ready pad stays")
        path = root / my_buttons.FOLDER / f"{my_buttons.get(name, root)['name']}.json"
    else:
        found = setups.get(setup, root)
        if not found["own"]:
            raise SetupError("SETUP_READY", "a ready setup stays")
        used = [row["name"] for row in my_buttons.listing(root) if any(step.get("setup") == setup for step in row["steps"])]
        if used:
            raise SetupError("SETUP_IN_USE", f"these pads use it: {', '.join(used[:10])}")
        path = root / setups.FOLDERS[setups.OWN] / "Effects" / found["name"]
    return {"deleted": name or setup, "kept_in": _put_away(_own(path, root), root)}


def make_setup(root: Path, name: str, way: str, project: str | None = None, track: int | None = None, effects: list[dict] | None = None) -> dict:
    """An own chain: from a mixer track (0 = Master) of a saved project, or of effect presets in their order."""
    _own(root / setups.FOLDERS[setups.OWN] / "Effects", root)
    if (effects is None) == (project is None) or (project is None) != (track is None):
        raise SetupError("INVALID_ARGUMENT", "give either project and track, or effects")
    if project is not None:
        return {**setups.save(_inside(root / project, root), track, name, way, root), "next": _NEXT}
    if not 1 <= len(effects) <= MAX_EFFECTS:
        raise SetupError("INVALID_ARGUMENT", f"effects: 1 to {MAX_EFFECTS}")
    rows = []
    for at, effect in enumerate(effects):
        if not isinstance(effect, dict) or set(effect) - {"preset", "mix", "on"} or not isinstance(effect.get("preset"), str) \
                or type(effect.get("on", True)) is not bool or type(effect.get("mix", 1.0)) not in (int, float) or not 0 <= effect.get("mix", 1.0) <= 1:
            raise SetupError("INVALID_ARGUMENT", f"effects[{at}]: {{preset (an id of the presets tool), mix? 0..1, on?}}")
        rows.append((effect["preset"], float(effect.get("mix", 1.0)), effect.get("on", True)))
    return {**setups.save_presets(name, way, rows, root), "next": _NEXT}


_NEXT = "Use it in a pad: {do: 'setup', setup: <this id>, way, tracks}."


def press(tools: Any, root: Path, session: str, name: str, tracks: dict | None = None, skip: list[str] | None = None, groups: dict | None = None,
          effects: bool = False, bar: int | None = None) -> dict:
    """``tracks``: {name the pad needs: number of the mixer track}; a name that the project has exactly once may be left out.
    ``bar``: where a curve starts that the pad puts at the playhead."""
    with owner_tools.assistant():
        seen = owner_tools.look(tools)
        rows = {row["number"]: {"number": row["number"], "name": row["name"]} for row in seen["tracks"]}

        def row_of(number: Any) -> dict:
            if type(number) is not int or number not in rows:
                raise SetupError("INVALID_ARGUMENT", f"no used mixer track has the number {number!r}")
            return rows[number]
        if name == my_buttons.GROUP:
            if not isinstance(groups, dict) or not all(isinstance(chosen, list) for chosen in groups.values()):
                raise SetupError("INVALID_ARGUMENT", "groups: {drums|bass|music|vocal: [numbers of mixer tracks]}")
            request = {"name": name, "groups": {group: [row_of(number) for number in chosen] for group, chosen in groups.items()}, "plain": not effects}
        else:
            pad = my_buttons.get(name, root)
            steps = my_buttons.without(pad["steps"], skip or [])
            places, missing = {}, []
            for wanted in my_buttons.names(steps):
                same = [row for row in rows.values() if row["name"] == wanted]
                if wanted in (tracks or {}):
                    places[wanted] = row_of(tracks[wanted])
                elif len(same) == 1:
                    places[wanted] = same[0]
                else:
                    missing.append(wanted)
            if missing:
                guesses = {wanted: found["number"] for wanted in missing if (found := my_buttons.guess(wanted, list(rows.values())))}
                raise SetupError("TRACKS_NEEDED", f"say which mixer track is meant: {', '.join(missing)}. By the names it could be {guesses or 'none'}; "
                                                  f"ask the user when in doubt. Tracks: {', '.join(f'{n} {row['name']}' for n, row in rows.items())}"[:1500])
            request = {"name": name, "sha": pad["sha"], "places": places, "skipped": skip or [], "at_bar": bar}
        answer = owner_tools.press(tools, {"session": session, **request, "looked": seen}, threading.Event())
    answer.pop("seen", None)
    return answer
