"""The owner's own buttons: a name and up to ``MAX_STEPS`` steps of the page "Tools", in one small file each.

Data only, never code. A step names its mixer tracks, it does not number them, so a button works in every project:
``{"name": "Kick"}``, ``{"master": true}``, ``{"free": true}`` (an untouched track at the moment of the click) or
``{"made": 0}`` (the track that the step with this index has filled).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from . import setups, song_steps
from .setups import ROOT, SetupError

FOLDER = Path("projects/setups/buttons")
MAX_STEPS, MAX_BUTTONS, MAX_BYTES = 32, 60, 64 << 10
FIELDS = {"sound": {"what", "id", "name", "fit", "track"}, "setup": {"setup", "way", "tracks"},
          "sidechain": {"source", "track", "strength"}, "save": set(),
          "set": {"what", "value", "track"}, "loudness": {"lufs"},
          "form": {"sections"}, "fade": {"in", "out", "track"},
          "curve": {"of", "points", "repeat", "bars", "at", "track"}, "lay": {"sections"}}
IN_FILE = ("lay", "curve", "fade")                       # one new version and one load for all of them, so they stand at the end
SETS = {"level_db": (-60.0, 6.0), "pan": (-1.0, 1.0), "width": (-1.0, 1.0)}       # of a mixer track


# Ready ones. Their tracks are parts of a song ("role:kick"); the owner says at the press which track that is.
ROLE, PREFIX = "role:", "ready/"
KICK, CLAP, HATS, BASS, PAD, VOCAL, LEAD = ({"name": ROLE + part} for part in ("kick", "clap", "hats", "bass", "pad", "vocal", "lead"))
WORDS = {"kick": ("kick", "stopa", "bassdrum", "bass drum"), "clap": ("clap", "snare", "werbel", "klask"), "hats": ("hat", "hh", "talerz"),
         "bass": ("bass", "808", "sub", "bas"), "pad": ("pad", "chord", "akord", "strings"), "vocal": ("vocal", "vox", "wokal", "voice"),
         "lead": ("lead", "melod", "synth", "arp")}


def _setup(name: str, way: str, *tracks: dict) -> dict:
    return {"do": "setup", "setup": f"{setups.READY}/{name}", "way": way, "tracks": list(tracks)}


def _duck(track: dict, strength: str) -> dict:
    return {"do": "sidechain", "source": KICK, "track": track, "strength": strength}


def _form(*sections: tuple[str, int]) -> dict:
    return {"do": "form", "sections": [{"name": name, "bars": bars} for name, bars in sections]}


def _club(name: str, bars: int, *parts: str) -> dict:
    return {"name": name, "bars": bars, "patterns": [ROLE + part for part in parts]}


_ALL = ("kick", "clap", "hats", "bass", "pad", "vocal", "lead", "rest")
_LAY = {"club": [_club("Intro", 32, "kick", "hats"), _club("Groove", 32, "kick", "clap", "hats", "bass"), _club("Break", 16, "hats", "pad", "vocal", "lead"),
                 _club("Drop", 32, *_ALL), _club("Break 2", 16, "hats", "pad", "vocal", "lead"), _club("Drop 2", 32, *_ALL), _club("Outro", 32, "kick", "hats")],
        "dnb": [_club("Intro", 32, "hats", "pad", "vocal"), _club("Build", 16, "clap", "hats", "pad", "vocal"), _club("Drop", 64, *_ALL),
                _club("Break", 32, "hats", "pad", "vocal", "lead"), _club("Drop 2", 64, *_ALL), _club("Outro", 32, "kick", "clap", "hats")]}


READY = {"start": [_setup("Drum Bus", "bus", KICK, CLAP, HATS), _setup("Bass Chain", "tracks", BASS), _duck(BASS, "light")],
         "bass": [_duck(BASS, "light")], "pump": [_duck(PAD, "strong")],
         "drums": [_setup("Drum Bus", "bus", KICK, CLAP, HATS)],
         "vocal": [_setup("Vocal Chain", "tracks", VOCAL), _setup("Reverb Send", "send", VOCAL), _setup("Delay Send", "send", VOCAL)],
         "space": [_setup("Reverb Send", "send", LEAD), _setup("Delay Send", "send", LEAD)],
         "master": [{"do": "loudness", "lufs": -10}],
         "fade": [{"do": "fade", "in": 0, "out": 8, "track": {"master": True}}],
         "form_club": [_form(("Intro", 32), ("Groove", 32), ("Break", 16), ("Drop", 32), ("Break 2", 16), ("Drop 2", 32), ("Outro", 32))],
         "form_dnb": [_form(("Intro", 32), ("Build", 16), ("Drop", 64), ("Break", 32), ("Drop 2", 64), ("Outro", 32))],
         "form_song": [_form(("Intro", 4), ("Verse", 16), ("Chorus", 8), ("Verse 2", 16), ("Chorus 2", 8), ("Bridge", 8), ("Chorus 3", 16), ("Outro", 4))],
         **{f"lay_{form}": [_form(*((row["name"], row["bars"]) for row in rows)), {"do": "lay", "sections": rows}] for form, rows in _LAY.items()},
         "build": [{"do": "curve", "of": "high_pass", "points": [[0, 0], [1, 0.4]], "repeat": "once", "bars": 8, "at": {"before": "Drop"}, "track": {"master": True}}],
         "open": [{"do": "curve", "of": "low_pass", "points": [[0, 0.3], [1, 1]], "repeat": "once", "bars": 8, "at": {"here": True}, "track": LEAD}],
         "pulse": [{"do": "curve", "of": "level", "points": [[0, 0.2], [0.35, 0.75], [0.7, 1], [1, 1]], "repeat": "beat", "bars": 0, "at": {"whole": True}, "track": PAD}]}


# The pad "Group tracks": not a list of steps but a question, which track belongs to which group.
GROUP = PREFIX + "group"
GROUPS = {"drums": "Drum Bus", "bass": "Bass Bus", "music": "Music Bus", "vocal": "Vocal Bus"}
GROUP_WORDS = {"drums": (*WORDS["kick"], *WORDS["clap"], *WORDS["hats"], "drum", "perc", "tom", "ride", "crash", "cymbal", "rim", "shaker", "perk", "b\u0119b"),
               "vocal": WORDS["vocal"], "bass": WORDS["bass"],
               "music": (*WORDS["pad"], *WORDS["lead"], "stab", "key", "piano", "pluck", "guitar", "gitar", "organ", "brass", "bell", "keys", "melody", "music")}


def group_guess(name: str) -> str | None:
    """The group a mixer track sounds like by its name; None for a bus, a send and everything unknown."""
    said = name.casefold()
    if said.endswith(" bus") or "send" in said or "master" in said:
        return None
    return next((group for group, words in GROUP_WORDS.items() if any(word in said for word in words)), None)


def grouped(groups: Any, plain: Any) -> tuple[list[dict], dict]:
    """(steps, places) for ``{"drums": [{number, name}, ...]}``: every group becomes one shared track."""
    rows = [row for chosen in groups.values() for row in chosen] if isinstance(groups, dict) and set(groups) <= set(GROUPS) else []
    if not rows or not all(groups.values()) or len({row["number"] for row in rows}) != len(rows) or any(row["number"] == 0 for row in rows):
        raise SetupError("BUTTON_NO_TRACK", "every group needs a track, and every track belongs to one group")
    steps = [{**_setup(GROUPS[group], "bus", *({"name": f"track:{row['number']}"} for row in groups[group])), "plain": plain is True}
             for group in GROUPS if group in groups]
    return steps, {f"track:{row['number']}": {"number": row["number"], "name": row["name"]} for row in rows}


def setup_plan(step: dict, rows: list[dict], tracks: list[dict]) -> dict:
    """What a setup step still has to do in this project: ``there`` = the bus or return that stands already, ``tracks`` = those that need the step.
    So a project that has the chain does not get it twice."""
    setup, effects = setups.get(step["setup"]), {row["number"]: row.get("effects") or [] for row in rows}
    if step.get("plain"):
        setup = {**setup, "effects": []}
    if step["way"] == "tracks":
        return {"there": None, "tracks": [row for row in tracks if not setups.holds_somewhere(setup, effects.get(row["number"], []))]}
    return {"there": setups.standing(setup, rows, [row["number"] for row in tracks]), "tracks": tracks}


def optional(steps: list[dict]) -> set[str]:
    """Parts a song may lack: they stand only beside others in a setup."""
    needed = {ref["name"] for step in steps for ref in refs(step) if "name" in ref and len(step.get("tracks", ())) < 2}
    return set(names(steps)) - needed


def without(steps: list[dict], skipped: Any) -> list[dict]:
    """The steps without the parts the owner left out."""
    if not isinstance(skipped, list) or not all(isinstance(name, str) for name in skipped) or not set(skipped) <= optional(steps):
        raise SetupError("BUTTON_UNREADABLE", "a part that is needed was left out")
    out = [{**step, "tracks": [ref for ref in step["tracks"] if ref.get("name") not in skipped]} if "tracks" in step else step for step in steps]
    if any(step.get("tracks") == [] for step in out):
        raise SetupError("BUTTON_NO_TRACK", "no track is left for a step")
    return out


def guess(name: str, rows: list[dict]) -> dict | None:
    """The track whose name sounds like the part; the owner sees it and can choose another one."""
    part = name.removeprefix(ROLE)
    for word in WORDS.get(part, ()):
        for row in rows:
            said = row["name"].casefold()
            if word in said and not any(other in said for other in (" bus", "send", *(("bass drum", "bassdrum") if part == "bass" else ()))):
                return row
    return None


def _text(value: Any, longest: int = 400) -> bool:
    return isinstance(value, str) and 0 < len(value) <= longest and value.isprintable()


def refs(step: dict) -> list[dict]:
    return [*step.get("tracks", []), *(step[key] for key in ("source", "track") if key in step)]


def makes(step: dict) -> bool:
    """Whether the step fills a free track, which a later step may then mean."""
    return step["do"] == "setup" and step["way"] != "tracks" or step["do"] == "sound" and step["track"] == {"free": True}


def check(steps: Any) -> list[dict]:
    def bad() -> SetupError:
        return SetupError("BUTTON_UNREADABLE", "a button is a list of known steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise bad()
    for at, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get("do"), str) or set(step) - {"do"} != FIELDS.get(step["do"]):
            raise bad()
        fine = {"sound": lambda: step["what"] in ("instrument", "effect", "sample") and _text(step["id"]) and _text(step["name"])
                and type(step["fit"]) is bool,
                "setup": lambda: _text(step["setup"]) and step["way"] in setups.WAYS and isinstance(step["tracks"], list)
                and 1 <= len(step["tracks"]) <= 125,
                "sidechain": lambda: step["strength"] in ("strong", "light"), "save": lambda: True,
                "set": lambda: isinstance(step["what"], str) and step["what"] in SETS and type(step["value"]) in (int, float)
                and SETS[step["what"]][0] <= step["value"] <= SETS[step["what"]][1],
                "loudness": lambda: type(step["lufs"]) in (int, float) and -24 <= step["lufs"] <= -5,
                "form": lambda: isinstance(step["sections"], list) and 1 <= len(step["sections"]) <= 32 and all(
                    isinstance(row, dict) and set(row) == {"name", "bars"} and _text(row["name"], 64) and type(row["bars"]) is int and 1 <= row["bars"] <= 256
                    for row in step["sections"]),
                "lay": lambda: isinstance(step["sections"], list) and 1 <= len(step["sections"]) <= 32 and all(
                    isinstance(row, dict) and set(row) == {"name", "bars", "patterns"} and _text(row["name"], 64) and type(row["bars"]) is int and 1 <= row["bars"] <= 256
                    and isinstance(row["patterns"], list) and 1 <= len(row["patterns"]) <= 64
                    and all(_text(name) and (not name.startswith(ROLE) or name[len(ROLE):] in (*song_steps.PARTS, "rest")) for name in row["patterns"])
                    for row in step["sections"]),
                "curve": lambda: isinstance(step["of"], str) and step["of"] in song_steps.OF and song_steps.good_points(step["points"]) and step["repeat"] in song_steps.REPEAT
                and song_steps.good_place(step["at"]) and type(step["bars"]) is int and (step["bars"] == 0 if "whole" in step["at"] else 1 <= step["bars"] <= 256),
                "fade": lambda: type(step["in"]) is int and type(step["out"]) is int and 0 <= step["in"] <= 64 and 0 <= step["out"] <= 64
                and step["in"] + step["out"] > 0}[step["do"]]()
        if not fine or step["do"] in IN_FILE and any(
                not isinstance(later, dict) or later.get("do") not in IN_FILE or later["do"] == step["do"] == "lay" for later in steps[at + 1:]):
            raise bad()
        for ref in refs(step):
            if ref == {"free": True} and step["do"] == "sound" or ref == {"master": True}:
                continue
            made = ref.get("made") if isinstance(ref, dict) and len(ref) == 1 else None
            if not (isinstance(ref, dict) and set(ref) == {"name"} and _text(ref["name"])
                    or type(made) is int and 0 <= made < at and makes(steps[made])):
                raise bad()
    return steps


def names(steps: list[dict]) -> list[str]:
    """The track names a button needs in the project, each once, in the order of the steps."""
    return list(dict.fromkeys(ref["name"] for step in steps for ref in refs(step) if "name" in ref))


# ------------------------------------------------------------------ from what was just done on the page

def from_done(rows: list[dict]) -> list[dict]:
    """``rows``: {"request": what the page sent, "made": number of the track it filled or None, "name": of a sound}."""
    steps: list[dict] = []
    known: dict[tuple, int] = {}                         # (session, name) -> number: a name has to mean one track
    filled: dict[tuple, int] = {}                        # (session, number of the track) -> the step that filled it

    def ref(session: str, number: int, name: str) -> dict:
        if number == 0:
            return {"master": True}
        if (session, number) not in filled and known.setdefault((session, name), number) != number:
            raise SetupError("BUTTON_AMBIGUOUS", "two mixer tracks with one name")
        return {"made": filled[session, number]} if (session, number) in filled else {"name": name}

    for row in rows:
        sent, made = row["request"], row.get("made")
        session, action = sent["session"], sent["action"]
        if action == "insert":
            step = {"do": "sound", "what": sent["what"], "id": sent["id"], "name": row["name"], "fit": bool(sent["fit"]),
                    "track": {"free": True} if made is not None else ref(session, sent["track"], sent["track_name"])}
        elif action == "setup_put":
            step = {"do": "setup", "setup": sent["setup"], "way": sent["way"],
                    "tracks": [ref(session, track["number"], track["name"]) for track in sent["tracks"]]}
        elif action == "sidechain":
            step = {"do": "sidechain", "source": ref(session, sent["source"], sent["source_name"]),
                    "track": ref(session, sent["track"], sent["track_name"]), "strength": sent["strength"]}
        else:
            step = {"do": "save"}
        if made is not None:
            filled[session, made] = len(steps)
        steps.append(step)
    return check(steps)


# ------------------------------------------------------------------ files

def _file(name: Any, root: Path) -> Path:
    return root / FOLDER / f"{setups.good_name(name)}.json"


def get(name: Any, root: Path = ROOT) -> dict:
    """{"name", "steps", "sha"}; the hash says later that it is still the button the owner agreed to."""
    if isinstance(name, str) and name.startswith(PREFIX):
        steps = READY.get(name.removeprefix(PREFIX))
        if steps is None:
            raise SetupError("BUTTON_GONE", "this button is not there any more")
        return {"name": name, "steps": check(steps), "sha": hashlib.sha256(json.dumps(steps).encode()).hexdigest()}
    try:
        with open(_file(name, root), "rb") as file:
            data = file.read(MAX_BYTES + 1)
        value = json.loads(data.decode("utf-8")) if len(data) <= MAX_BYTES else {}
    except FileNotFoundError:
        raise SetupError("BUTTON_GONE", "this button is not there any more") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError("BUTTON_UNREADABLE", type(exc).__name__) from exc
    if not isinstance(value, dict) or value.get("format") != 1:
        raise SetupError("BUTTON_UNREADABLE", "unknown form")
    return {"name": name, "steps": check(value.get("steps")), "sha": hashlib.sha256(data).hexdigest(),
            **({"by": "assistant"} if value.get("by") == "assistant" else {})}


def listing(root: Path = ROOT) -> list[dict]:
    """Every readable button."""
    found = []
    top = root / FOLDER
    for path in sorted(top.glob("*.json"), key=lambda p: p.name.casefold())[:MAX_BUTTONS] if top.is_dir() else []:
        try:
            found.append(get(path.stem, root))
        except SetupError:
            continue
    return found


def save(name: Any, steps: list[dict], root: Path = ROOT, by: str | None = None) -> None:
    path, data = _file(name, root), json.dumps({"format": 1, "steps": check(steps), **({"by": by} if by else {})}, ensure_ascii=False, indent=1).encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if len(list(path.parent.glob("*.json"))) >= MAX_BUTTONS:
            raise SetupError("BUTTONS_FULL", f"at most {MAX_BUTTONS} buttons")
        with open(path, "xb") as file:
            file.write(data)
    except FileExistsError:
        raise SetupError("BUTTON_EXISTS", "there is a button with this name") from None
    except OSError as exc:
        raise SetupError("SETUP_NOT_WRITTEN", type(exc).__name__) from exc


def delete(name: Any, sha: str, root: Path = ROOT) -> None:
    if get(name, root)["sha"] != sha:
        raise SetupError("BUTTON_CHANGED", "another button has this name now")
    try:
        _file(name, root).unlink(missing_ok=True)
    except OSError as exc:
        raise SetupError("SETUP_NOT_WRITTEN", type(exc).__name__) from exc
