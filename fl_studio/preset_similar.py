"""Presets that may be close to a given one, judged by kind of sound, words of the name, folder and tags.

Nothing here listens: the answer is a short list to try, never a claim about the sound.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from . import preset_scan, serum_presets

DEFAULT_LIMIT, MAX_LIMIT = 12, 50
NOTE = "Compared by kind, words and tags, not by sound. Try two or three of them in the project (plugin.add) and listen."

# kind of sound -> words that name it, and the short codes sound designers put before or after a name (only in capitals)
KINDS = {
    "bass": ("bass basses bas bajo reese 808 subbass", "BA BS BL"),
    "pad": ("pad pads atmos atmosphere atmospheric ambient", "PD ATM"),
    "lead": ("lead leads led", "LD"),
    "pluck": ("pluck plucks plucked pizzicato", "PL"),
    "keys": ("keys key keyboard keyboards piano pianos ep rhodes organ organs clavinet harpsichord", "KY KEY KBD KB"),
    "arp": ("arp arps arpeggio arpeggios sequence sequences seq", "SQ ARP SEQ"),
    "strings": ("string strings violin cello viola orchestra", "STR"),
    "brass": ("brass brasses trumpet trombone horn horns", "BR"),
    "wind": ("flute flutes wind sax saxophone clarinet oboe", ""),
    "bell": ("bell bells chime chimes mallet marimba vibraphone glockenspiel", ""),
    "guitar": ("guitar guitars harp sitar banjo", "GT"),
    "voice": ("vox voice voices choir choirs vocal vocals", "VOX"),
    "chord": ("chord chords stab stabs", "CH"),
    "kick": ("kick kicks bassdrum bd", "BD"),
    "snare": ("snare snares rim rimshot", "SD"),
    "clap": ("clap claps snap", ""),
    "hat": ("hat hats hihat hihats", "HH"),
    "cymbal": ("cymbal cymbals crash ride gong", ""),
    "tom": ("tom toms lotom midtom hitom", ""),
    "percussion": ("percussion percussions perc percs conga bongo shaker tambourine", "PRC PERC"),
    "effect": ("fx sfx sweep sweeps riser risers noise impact effects", "FX SFX"),
}
GROUPS = ("warm soft smooth mellow gentle silk silky", "dark deep gloomy night black", "bright shiny glass crystal clear",
          "hard dirty distorted aggressive angry evil growl hardcore", "analog analogue vintage retro classic old", "fat big huge massive thick phat",
          "acid 303", "sub low", "space spacey spacious cosmic wide stereo", "short staccato", "detuned detune supersaw hypersaw unison",
          "saw saws sawtooth", "digital fm synthetic metallic")
IGNORED = frozenset("factory bank default preset presets sound sounds the and of in my new best misc vol multi synth synths syn synthesizer fl fruity vst "
                    "generators xenos soundworks preview embedded data mono poly wavetable".split())
DRUM_KINDS = frozenset(("kick", "snare", "clap", "hat", "cymbal", "tom", "percussion"))
DRUM_PLUGINS = ("drumaxx", "drumpad", "fpc", "loopcloud drum", "bassdrum")
WORD_KIND = {word: kind for kind, (words, _) in KINDS.items() for word in words.split()}
CODE_KIND = {code: kind for kind, (_, codes) in KINDS.items() for code in codes.split()}
GROUP = {word: row.split()[0] for row in GROUPS for word in row.split()}


def describe(name: str, category: str, tags: tuple[str, ...] = ()) -> tuple[frozenset[str], frozenset[str]]:
    """(kinds of sound, other words) of one preset. The name decides the kind; the folder only when the name is silent."""
    def read(text: str) -> tuple[set[str], set[str]]:
        parts = re.findall(r"[^\W\d_]+|\d{3}", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text))
        kinds, words = set(), set()
        for at, part in enumerate(parts):
            low = part.casefold()
            if low in WORD_KIND:
                kinds.add(WORD_KIND[low])
            elif part.isupper() and len(part) <= 4 and at in (0, len(parts) - 1):      # "PD Warm Pad", "Warm Pad NUC": a code or the author's mark
                if part in CODE_KIND:
                    kinds.add(CODE_KIND[part])
                elif low in GROUP:
                    words.add(GROUP[low])
            elif len(low) > 2 and low not in IGNORED:
                words.add(GROUP.get(low, low))
        return kinds, words
    kinds, words = read(name)
    folder_kinds, folder_words = read(category.rpartition("/")[2])
    for tag in tags:
        tag_kinds, tag_words = read(tag)
        words |= tag_words
        folder_kinds |= tag_kinds
    return frozenset(kinds or folder_kinds), frozenset(words | {word for word in folder_words if word in GROUP.values()})


def _tags(entry: dict[str, Any]) -> tuple[str, ...]:
    return tuple(serum_presets.details(entry["_path"]).get("tags") or ()) if entry["source"] == serum_presets.SOURCE else ()


def _plugin(entry: dict[str, Any]) -> str:
    """The plug-in by the folder, without opening thousands of files; the rows of the answer are read from the file."""
    if entry["_meta"]:
        return entry["_meta"]["plugin"] or ""
    parts = entry["category"].split("/")
    return parts[1] if len(parts) > 1 else parts[0]


def similar(preset_id: str, *, plugin: str | None = None, source: str | None = None, limit: int = DEFAULT_LIMIT,
            roots: list[dict[str, Any]] | None = None, workspace_root: Path | None = None) -> dict[str, Any]:
    """The presets closest to ``preset_id`` by name, folder and tags, best first; the same kind only."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise preset_scan.PresetScanError("INVALID_ARGUMENT", f"limit must be an integer within 1..{MAX_LIMIT}")
    reference = preset_scan.inspect_preset(preset_id, roots=roots, workspace_root=workspace_root)
    kinds, words = describe(reference["name"], reference.get("category") or "", tuple(reference.get("tags") or ()))
    found = {"reference": {"id": reference.get("id", preset_id), "plugin": reference.get("plugin"), "name": reference["name"], "sound": sorted(kinds), "words": sorted(words)},
             "note": NOTE}
    if not kinds and not words:
        return {**found, "compared": 0, "presets": [], "hint": "The name says nothing about the sound: use presets list with a word such as \"dark pad\"."}
    entries, _ = preset_scan.collect(plugin=plugin, kind=reference.get("kind"), source=source, roots=roots)
    own = (reference.get("plugin") or "").casefold()
    rows, seen = [], Counter()
    for entry in entries:
        if entry["id"].casefold() == str(found["reference"]["id"]).casefold():
            continue
        if plugin and plugin.casefold() not in _plugin(entry).casefold():       # list also accepts the word in the name of a preset
            continue
        its_kinds, its_words = describe(entry["name"], entry["category"], _tags(entry))
        if kinds and (not kinds & its_kinds or not kinds & DRUM_KINDS and _plugin(entry).casefold() in DRUM_PLUGINS):
            continue
        seen.update(its_words)
        rows.append((entry, its_kinds, its_words))
    weight = {word: math.log(1 + len(rows) / (1 + seen[word])) for word in words}
    total = sum(weight.values()) or 1.0
    scored, names = [], {(reference["name"].casefold(), own)}       # a copy of the reference is no suggestion
    for entry, its_kinds, its_words in rows:
        shared = words & its_words
        name = entry["name"].casefold()
        if (name, _plugin(entry).casefold()) in names:          # the same preset in the database and in the factory folder
            continue
        names.add((name, _plugin(entry).casefold()))
        score = 0.7 * sum(weight[word] for word in shared) / total + 0.2 * len(kinds & its_kinds) / max(1, len(kinds | its_kinds))
        scored.append((score + 0.1 * (_plugin(entry).casefold() == own), entry, shared))
    scored.sort(key=lambda row: (-row[0], row[1]["id"]))
    close = [row for row in scored if row[2]][:limit]
    rest, per_plugin = [], Counter()
    for row in scored if kinds and len(close) < limit else ():            # the same kind only: a few of every plug-in, not forty of one
        if not row[2] and (plugin or per_plugin[_plugin(row[1])] < 2):
            per_plugin[_plugin(row[1])] += 1
            rest.append(row)
    out = []
    for score, entry, shared in (close + rest)[:limit]:
        row = preset_scan.describe_entry(entry)
        out.append({"id": row["id"], "plugin": row["plugin"], "name": row["name"], "category": row["category"], "score": round(score, 2), "shared": sorted(shared)})
    return {**found, "compared": len(rows), "presets": out}
