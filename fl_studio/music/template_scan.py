"""Turn any saved FLP into a MusicPlan template descriptor (a draft, then a saved file).

``scan`` reads an FLP (read-only) and returns ``{"descriptor": draft, "report": ...}``; the report says
WHY each role, kind, pattern slot, track and insert was chosen and lists ``blockers``: what the
arrangement builder (``fl_studio.flp.build``) would refuse. ``save`` writes the descriptor to
``<workspace>/templates/<id>.template.json`` (searched before the packaged descriptors, see
``plan.find_template``), but only after a dry-run build of a tiny generated plan was accepted.
Never overwrites a descriptor, never touches the FLP, never starts FL Studio. See docs/TEMPLATES.md.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from ..flp import build as flp_build
from ..flp.format import FlpError, Project
from ..sample_paths import FACTORY_TOKEN, factory_root
from . import plan as music_plan

SCHEMA_VERSION = "1.0"
ROLE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
GENERATOR_TYPES = (0, 2)  # sampler, plugin generator: what the builder accepts as note destination
TYPE_NAMES = {0: "sampler", 2: "plugin", 4: "audio_clip", 5: "automation"}
DRUM_FAMILIES = ("kick", "clap", "snare", "hat", "perc")
PITCHED_FAMILIES = ("arp", "stabs", "lead", "pad", "bass")
KEY_RANGES = {"bass": (28, 60)}
DEFAULT_KEY_RANGE = (48, 96)
DRUM_KEY = 60
MAX_FLP_BYTES = 128 * 1024 * 1024

# (family, whole-word tokens, substrings of the joined name). Order matters: first family that matches wins.
_FAMILIES: tuple[tuple[str, frozenset, tuple], ...] = (
    ("kick", frozenset({"kick", "kik", "bd"}), ("kick", "bassdrum")),
    ("clap", frozenset({"clap", "claps", "clp"}), ("clap",)),
    ("snare", frozenset({"snare", "snares", "snr"}), ("snare",)),
    ("hat", frozenset({"hat", "hats", "hh", "hihat", "hihats", "ohat", "chat"}), ("hihat", "openhat", "closedhat")),
    ("perc", frozenset({"perc", "percussion", "tom", "toms", "conga", "bongo", "shaker", "tamb", "tambourine",
                        "cowbell", "rim", "rimshot", "clave"}), ("percuss",)),
    ("arp", frozenset({"arp", "arps", "arpeggio", "arpeggiator", "pluck", "plucks", "seq", "sequence"}), ("arpegg",)),
    ("stabs", frozenset({"stab", "stabs", "chord", "chords", "keys", "piano", "organ"}), ("stab",)),
    ("lead", frozenset({"lead", "leads", "mono"}), ()),
    ("pad", frozenset({"pad", "pads", "string", "strings", "atmos", "atmosphere", "drone", "choir"}), ()),
    ("bass", frozenset({"bass", "bas", "sub", "reese"}), ("bassline",)),
    ("fx", frozenset({"fx", "sfx", "riser", "sweep", "impact", "noise", "effect", "effects", "transition",
                      "uplifter", "downlifter", "crash", "reverse", "whoosh"}), ()),
)


class TemplateError(ValueError):
    """A refusal with a stable ``code``; ``extra`` is merged into the tool's error result."""

    def __init__(self, code: str, message: str, **extra: object):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.extra = code, message, extra


# ------------------------------------------------------------------------------ reading

def _tokens(text: str) -> tuple[list[str], str]:
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    words = re.findall(r"[a-z]+|\d+", spaced.lower())
    return words, "".join(words)


def classify(text: str) -> tuple[str | None, str | None]:
    """(family, matched word) of a name; (None, None) when no keyword matches."""
    words, joined = _tokens(text)
    for family, exact, substrings in _FAMILIES:
        for word in words:
            if word in exact:
                return family, word
        for sub in substrings:
            if sub in joined:
                return family, sub
    return None, None


def slug(text: str, fallback: str) -> str:
    """Role-name slug: a-z0-9 and dashes, at most 32 characters."""
    value = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32].strip("-")
    return value or fallback


def _text(value: bytes) -> str:
    return value.decode("utf-16-le", "replace").rstrip("\x00")


def _meter(project: Project) -> tuple[int, int]:
    num = den = None
    for eid, value in project.events:
        if eid == 17 and num is None:
            num = value[0]
        elif eid == 18 and den is None:
            den = value[0]
    return num or 4, den or 4


def _pattern_scores(project: Project) -> dict[int, dict]:
    """Pattern number -> {"name", "blocks"}: score blocks (event 224) per pattern header (event 65)."""
    out: dict[int, dict] = {}
    current = None
    for eid, value in project.events:
        if eid == 65:
            current = int.from_bytes(value, "little")
            out.setdefault(current, {"name": "", "blocks": 0})
        elif eid == 64:
            break
        elif current is not None and eid == 224:
            out[current]["blocks"] += 1
        elif current is not None and eid == 193:
            out[current]["name"] = _text(value)
    return out


def _plugin_names(project: Project) -> dict[int, str]:
    """Channel index -> plug-in name (event 201 of the channel block; empty for samplers)."""
    out = {}
    for index, start, end in project._channel_blocks():
        for eid, value in project.events[start:end]:
            if eid == 201:
                out[index] = _text(value)
                break
    return out


def _mask(text: str, root: Path) -> str:
    """A sample path safe to print: factory form and workspace paths as they are, any other as ``<path>\\name``."""
    if not text:
        return ""
    if text.upper().startswith(FACTORY_TOKEN.upper()):
        return text
    try:
        resolved = Path(text).resolve()
        if resolved.is_relative_to(root.resolve()):
            return resolved.relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        pass
    return "<path>\\" + PureWindowsPath(text).name


def _sample_file(text: str, flp_dir: Path, root: Path) -> Path | None:
    """The file a sample path names on this machine (factory token, absolute, or relative), or None."""
    if not text:
        return None
    if text.upper().startswith(FACTORY_TOKEN.upper()):
        candidate = factory_root() / PureWindowsPath(text[len(FACTORY_TOKEN):].lstrip("\\/"))
        return candidate if candidate.is_file() else None
    path = Path(text)
    options = [path] if path.is_absolute() else [flp_dir / path, root / path]
    return next((p for p in options if p.is_file()), None)


@dataclass
class Facts:
    """Everything read from one FLP; nothing here is a decision yet."""

    project: Project
    sha256: str
    rel: str
    bpm: float | None
    ppq: int
    meter: tuple[int, int]
    version: str | None
    channels: dict[int, dict]
    slots: dict[int, dict]
    tracks: dict[int, dict]
    clips: list
    blockers: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    any_notes: bool = False
    bad_tracks: set = field(default_factory=set)  # tracks whose record holds several labels: the builder cannot rename them

    def blocked(self, channel: int) -> list[dict]:
        return [b for b in self.blockers if b.get("channel") == channel]


def _blocker(code: str, message: str, channel: int | None = None) -> dict:
    return {"code": code, "scope": "file" if channel is None else "channel", "channel": channel, "message": message}


def read_facts(flp_path: Path, root: Path) -> Facts:
    """Read an FLP inside ``root`` (read-only) and gather channels, slots, playlist and blockers."""
    root = Path(root).resolve()
    path = Path(flp_path)
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root):
        raise TemplateError("PATH_OUTSIDE_WORKSPACE", "the FLP must lie inside the workspace root")
    if path.suffix.lower() != ".flp" or not path.is_file():
        raise TemplateError("FILE_NOT_FOUND", "flp must be an existing .flp file")
    if path.stat().st_size > MAX_FLP_BYTES:
        raise TemplateError("FLP_UNSUPPORTED", "FLP is larger than 128 MB")
    data = path.read_bytes()
    try:
        project = Project.parse(data)
        info = project.channel_info()
        plugins = _plugin_names(project)
        patterns = project.patterns()
    except (FlpError, ValueError, IndexError) as exc:
        raise TemplateError("FLP_UNSUPPORTED", f"cannot read the FLP: {exc}") from exc
    facts = Facts(project=project, sha256=hashlib.sha256(data).hexdigest(), rel=path.relative_to(root).as_posix(),
                  bpm=project.tempo, ppq=project.ppq, meter=_meter(project), version=project.version,
                  channels={}, slots={}, tracks={}, clips=[])
    _read_playlist(facts)
    _read_slots(facts, patterns)
    _read_channels(facts, info, plugins, patterns, path.parent, root)
    _file_blockers(facts)
    return facts


def _ambiguous_tracks(project: Project) -> set[int]:
    """Playlist tracks whose record (event 238) is followed by more than one label (event 239)."""
    labels: dict[int, int] = {}
    current = None
    for eid, value in project.events:
        if eid == 238 and len(value) >= 4:
            current = int.from_bytes(value[:4], "little")
            labels[current] = 0
        elif eid == 239 and current is not None:
            labels[current] += 1
    return {track for track, count in labels.items() if count > 1}


def _read_playlist(facts: Facts) -> None:
    try:
        facts.clips = facts.project.playlist()
        facts.tracks = facts.project.playlist_tracks()
        facts.bad_tracks = _ambiguous_tracks(facts.project)
        if facts.bad_tracks:
            facts.warnings.append(f"playlist tracks {sorted(facts.bad_tracks)} carry several labels; the builder refuses "
                                  "to rename them, so no role is put on them")
    except FlpError as exc:
        facts.blockers.append(_blocker("PLAYLIST_UNSUPPORTED", f"the builder cannot read the playlist: {exc}"))
        return
    if not facts.clips:
        facts.blockers.append(_blocker("NO_PLAYLIST_CLIP", "the playlist has no clip; the builder copies the flags of an "
                                       "existing clip, so put at least one pattern clip in the playlist and save"))


def _read_slots(facts: Facts, patterns: dict[int, list]) -> None:
    scores = _pattern_scores(facts.project)
    track_of: dict[int, set[int]] = {}
    for clip in facts.clips:
        if clip.pattern is not None:
            track_of.setdefault(clip.pattern, set()).add(clip.track + 1)
    for number in sorted(set(patterns) | set(scores)):
        notes = patterns.get(number, [])
        blocks = scores.get(number, {}).get("blocks", 0)
        channels = sorted({n.channel for n in notes})
        facts.slots[number] = {
            "slot": number, "name": scores.get(number, {}).get("name", ""), "score_blocks": blocks,
            "notes": len(notes), "channels": channels,
            "replaceable": blocks == 1 or (blocks == 0 and not notes),  # builder: one block, or an empty native slot
            "pure_channel": channels[0] if len(channels) == 1 and blocks == 1 else None,
            "tracks": sorted(track_of.get(number, set())),
        }
    facts.any_notes = any(slot["notes"] for slot in facts.slots.values())


def _read_channels(facts: Facts, info: dict[int, dict], plugins: dict[int, str], patterns: dict[int, list],
                   flp_dir: Path, root: Path) -> None:
    project = facts.project
    names: dict[str, int] = {}
    for channel in info.values():
        names[channel.get("name", "")] = names.get(channel.get("name", ""), 0) + 1
    for index, channel in sorted(info.items()):
        kind = channel.get("type")
        name = channel.get("name", "")
        notes = [n for number in sorted(patterns) for n in patterns[number] if n.channel == index]
        insert = channel.get("mixer_insert")
        valid_insert = isinstance(insert, int) and 1 <= insert <= 125
        sample = channel.get("sample", "")
        entry = {
            "index": index, "name": name, "type": TYPE_NAMES.get(kind, f"other({kind})"), "type_code": kind,
            "plugin": (plugins.get(index) or None) if kind == 2 else None,
            "sample": _mask(sample, Path(root)) if kind in (0, 4) else None,
            "sample_status": None, "insert": insert if valid_insert else None,
            "insert_name": project.mixer_insert_name(insert) if valid_insert else None,
            "volume_raw": None, "notes": len(notes), "key_span": [min(n.key for n in notes), max(n.key for n in notes)] if notes else None,
            "patterns_with_notes": sorted({number for number in patterns if any(n.channel == index for n in patterns[number])}),
            "role": None, "blockers": [],
        }
        try:
            entry["volume_raw"] = project.channel_volume_raw(index)
        except FlpError:
            pass
        if kind in (0, 4):
            found = _sample_file(sample, flp_dir, Path(root)) if sample else None
            entry["sample_status"] = "found" if found else ("missing" if sample else "none")
        facts.channels[index] = entry
        if kind not in GENERATOR_TYPES:
            continue
        if not name:
            facts.blockers.append(_blocker("EMPTY_CHANNEL_NAME", f"channel {index} has no name; the builder identifies "
                                           "channels by name", index))
        elif names[name] > 1:
            facts.blockers.append(_blocker("DUPLICATE_CHANNEL_NAME", f"channel {index}: the name {name!r} is used by "
                                           f"{names[name]} channels; the builder needs a unique name (rename the "
                                           "channels in FL and save)", index))
        if kind == 0 and entry["sample_status"] != "found":
            facts.blockers.append(_blocker("SAMPLE_MISSING", f"sampler channel {index} ({name!r}): its sample is "
                                           f"{entry['sample_status']} on this machine, so the render would be silent", index))
        if insert is not None and not valid_insert:
            facts.warnings.append(f"channel {index}: routed to insert {insert} (master or unrouted); no insert in the descriptor")
        if valid_insert and entry["insert_name"] is None:
            entry["insert"] = None
            facts.warnings.append(f"channel {index}: insert {insert} has no block in the file; no insert in the descriptor")
        if entry["volume_raw"] is None:
            facts.warnings.append(f"channel {index}: no readable channel volume; part 'level' will be refused for it")
    for index, entry in facts.channels.items():
        entry["blockers"] = [b["code"] for b in facts.blocked(index)]


def _file_blockers(facts: Facts) -> None:
    if facts.bpm is None:
        facts.blockers.append(_blocker("TEMPO_MISSING", "the file has no tempo event"))
    num, den = facts.meter
    if facts.ppq * num * 4 % den:
        facts.blockers.append(_blocker("METER_NOT_WHOLE_TICKS", f"the meter {num}/{den} does not resolve to whole ticks"))
    if any(c.get("type") == 5 and "tempo" in (c.get("name") or "").lower() for c in facts.project.channel_info().values()):
        facts.blockers.append(_blocker("TEMPO_AUTOMATION", "the builder refuses a template with tempo automation"))
    if not any(c["type_code"] in GENERATOR_TYPES for c in facts.channels.values()):
        facts.blockers.append(_blocker("NO_GENERATOR_CHANNELS", "no sampler or plug-in generator channel to play notes"))
    if facts.clips and facts.tracks == {}:
        facts.blockers.append(_blocker("NO_TRACK_RECORDS", "the playlist has no track records the builder could name"))


# ---------------------------------------------------------------------------------- draft

def _hints(facts: Facts, index: int) -> tuple[str | None, str]:
    """(family, why) for a channel from its name, sample, pure pattern names and their playlist track names."""
    channel = facts.channels[index]
    family, word = classify(channel["name"])
    if family:
        return family, f"channel name {channel['name']!r} contains {word!r}"
    if channel["type_code"] == 0 and channel["sample"]:
        family, word = classify(PureWindowsPath(channel["sample"]).stem)
        if family:
            return family, f"sample file name contains {word!r}"
    for slot in facts.slots.values():
        if slot["pure_channel"] != index:
            continue
        family, word = classify(slot["name"])
        if family:
            return family, f"pattern {slot['slot']} holds only this channel and is named {slot['name']!r} ({word!r})"
        for track in slot["tracks"]:
            label = facts.tracks.get(track, {}).get("name", "")
            family, word = classify(label)
            if family:
                return family, (f"pattern {slot['slot']} holds only this channel and sits on playlist track {track} "
                                f"named {label!r} ({word!r})")
    return None, "no keyword in channel name, sample, pattern or playlist track names"


def _role_object(facts: Facts, index: int, family: str | None, role: str) -> tuple[dict, list[str]]:
    """Role skeleton (no slot/track yet) and the reasons for kind, key range and insert."""
    channel = facts.channels[index]
    why: list[str] = []
    sampler = channel["type_code"] == 0
    keys = channel["key_span"]
    if sampler and family in DRUM_FAMILIES:
        kind, reason = "drum", f"sampler channel with the drum family {family!r}"
    elif sampler and family in PITCHED_FAMILIES:
        kind, reason = "pitched", f"sampler channel, but family {family!r} is played with pitch"
    elif sampler and keys and keys[0] != keys[1]:
        kind, reason = "pitched", f"sampler channel whose existing notes span keys {keys[0]}..{keys[1]}"
    elif sampler:
        kind, reason = "drum", "sampler channel (one-shot) with no pitched evidence"
    else:
        kind, reason = "pitched", "plug-in generator channel"
    why.append(f"kind {kind}: {reason}")
    out: dict = {"channel": channel["index"], "channel_name": channel["name"]}
    if channel["insert"] is not None:
        out["insert"], out["insert_name"] = channel["insert"], channel["insert_name"]
        why.append(f"insert {channel['insert']} {channel['insert_name']!r}: the channel's routing in the file")
    else:
        why.append("no insert: the channel is unrouted, routed to master, or its insert has no block")
    out["pattern_slot"], out["track"], out["kind"] = None, None, kind
    if kind == "drum":
        out["key"] = DRUM_KEY
        why.append(f"key {DRUM_KEY}: the one key a drum role plays")
    else:
        low, high = KEY_RANGES.get(family, DEFAULT_KEY_RANGE)
        out["key_min"], out["key_max"] = low, high
        why.append(f"keys {low}..{high}: conservative range for {family or 'an unknown family'}")
        if keys and (keys[0] < low or keys[1] > high):
            why.append(f"warning: existing notes span {keys[0]}..{keys[1]}, outside {low}..{high}; widen it with a roles override")
    return out, why


def draft(facts: Facts, overrides: dict | None = None) -> dict:
    """Propose roles, slots, tracks. Returns {"roles", "why", "not_proposed", "blockers", "problems"}.

    ``overrides``: role name -> channel index (int), a full role object (kept as given) or None (drop it).
    """
    overrides = overrides or {}
    roles: dict[str, dict] = {}
    why: dict[str, list[str]] = {}
    not_proposed: list[dict] = []
    problems: list[str] = []
    claimed: set[int] = set()

    def skip(index: int, reason: str) -> None:
        not_proposed.append({"channel": index, "name": facts.channels[index]["name"], "why": reason})

    for role, value in overrides.items():
        if not isinstance(role, str) or not ROLE_NAME.fullmatch(role):
            problems.append(f"override role name {role!r} must match [a-z0-9][a-z0-9-]{{0,31}}")
        elif value is None:
            continue
        elif isinstance(value, dict):
            roles[role], why[role] = dict(value), ["role object given by the caller (kept as it is)"]
            if type(value.get("channel")) is int:
                claimed.add(value["channel"])
        elif type(value) is int and value in facts.channels and facts.channels[value]["type_code"] in GENERATOR_TYPES:
            blocked = facts.blocked(value)
            if blocked:
                problems.append(f"override {role!r}: channel {value} is blocked ({blocked[0]['code']})")
                continue
            family, _ = classify(role)
            roles[role], notes = _role_object(facts, value, family, role)
            why[role] = [f"channel {value} given by the caller for role {role!r}"] + notes
            claimed.add(value)
        else:
            problems.append(f"override {role!r}: {value!r} is not a generator channel index or a role object")
    dropped = {role for role, value in overrides.items() if value is None}

    candidates = []
    for index, channel in sorted(facts.channels.items()):
        if channel["type_code"] not in GENERATOR_TYPES or index in claimed:
            continue
        if facts.blocked(index):
            skip(index, "blocked: " + ", ".join(b["code"] for b in facts.blocked(index)))
            continue
        family, reason = _hints(facts, index)
        candidates.append((index, family, reason))
    pure = {slot["pure_channel"] for slot in facts.slots.values() if slot["pure_channel"] is not None}
    candidates.sort(key=lambda c: (c[0] not in pure, -facts.channels[c[0]]["notes"], c[0]))
    for index, family, reason in candidates:
        used = facts.channels[index]["notes"] > 0
        base = family or slug(facts.channels[index]["name"], f"ch{index}")
        if facts.any_notes and not used and (family is None or base in roles):
            skip(index, ("duplicate family " + repr(family) if family else "unknown role") + " and no notes in any pattern; "
                 "add it with a roles override if you want it")
            continue
        role, number = base, 1
        while role in roles:
            number += 1
            role = f"{base[:28]}-{number}"
        roles[role], notes = _role_object(facts, index, family, role)
        why[role] = [f"role {role!r}: {reason}" if family else f"role {role!r}: {reason}; using a slug of the channel name"]
        if number > 1:
            why[role].append(f"suffix -{number}: the role {base!r} is already taken by another channel")
        why[role] += notes
        if used:
            why[role].append(f"channel plays {facts.channels[index]['notes']} notes in patterns "
                             f"{facts.channels[index]['patterns_with_notes']}")
    for role in dropped:
        roles.pop(role, None)
        why.pop(role, None)
    _assign_slots(facts, roles, why)
    _assign_tracks(facts, roles, why, problems)
    ordered = dict(sorted(roles.items(), key=lambda kv: (kv[1].get("pattern_slot") is None,
                                                         kv[1].get("pattern_slot") or 0, kv[1].get("channel", 0))))
    for index, channel in facts.channels.items():
        channel["role"] = next((r for r, spec in ordered.items() if spec.get("channel") == index), None)
    return {"roles": ordered, "why": {r: why[r] for r in ordered}, "not_proposed": not_proposed, "problems": problems}


def _assign_slots(facts: Facts, roles: dict, why: dict) -> None:
    taken = {spec["pattern_slot"] for spec in roles.values() if spec.get("pattern_slot") is not None}
    by_channel = {spec.get("channel"): role for role, spec in roles.items()}
    for number, slot in sorted(facts.slots.items()):
        role = by_channel.get(slot["pure_channel"]) if slot["pure_channel"] is not None else None
        if role is None or roles[role].get("pattern_slot") is not None or number in taken:
            continue
        roles[role]["pattern_slot"] = number
        taken.add(number)
        why[role].append(f"pattern_slot {number}: lowest pattern that holds only this channel's notes "
                         f"({slot['notes']} notes, one score block)")
    for role, spec in roles.items():
        if spec.get("pattern_slot") is None and "pattern_slot" in spec:
            why[role].append("pattern_slot null: no free pattern holds only this channel's notes; the first part of the "
                             "role becomes a plain new pattern (no schema 1.2 needed for that one; more parts need 1.2)")


def _assign_tracks(facts: Facts, roles: dict, why: dict, problems: list[str]) -> None:
    taken = {spec["track"] for spec in roles.values() if spec.get("track") is not None}
    free = [t for t, rec in sorted(facts.tracks.items())
            if rec["enabled"] and t not in taken and t not in facts.bad_tracks]
    order = sorted((r for r in roles if roles[r].get("track") is None),
                   key=lambda r: (roles[r].get("pattern_slot") is None, roles[r].get("pattern_slot") or 0,
                                  roles[r].get("channel", 0)))
    for role in order:
        if not free:
            problems.append(f"role {role!r}: no free enabled playlist track left (the file has {len(facts.tracks)} track records)")
            continue
        roles[role]["track"] = free.pop(0)
        why[role].append(f"track {roles[role]['track']}: next free enabled playlist track")


# ------------------------------------------------------------------------------- descriptor

def validate_descriptor(desc: object) -> list[str]:
    """Structural problems of a descriptor (empty list = fine). Pure; reads no file."""
    if not isinstance(desc, dict):
        return ["descriptor must be an object"]
    out = []
    for key in ("schema_version", "id", "flp", "sha256", "bpm", "ppq", "time_signature", "roles"):
        if key not in desc:
            out.append(f"missing field {key!r}")
    if out:
        return out
    if not isinstance(desc["id"], str) or not music_plan.TEMPLATE_ID.fullmatch(desc["id"]):
        out.append("id must match [a-z0-9][a-z0-9-]*")
    if not isinstance(desc["sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", desc["sha256"]):
        out.append("sha256 must be 64 hex characters")
    if isinstance(desc["bpm"], bool) or not isinstance(desc["bpm"], (int, float)) or desc["bpm"] <= 0:
        out.append("bpm must be a positive number")
    if type(desc["ppq"]) is not int or desc["ppq"] <= 0:
        out.append("ppq must be a positive integer")
    meter = desc["time_signature"]
    if not (isinstance(meter, list) and len(meter) == 2 and all(type(v) is int and v > 0 for v in meter)):
        out.append("time_signature must be [numerator, denominator]")
    roles = desc["roles"]
    if not isinstance(roles, dict) or not roles:
        return out + ["roles must be a non-empty object"]
    seen: dict[str, dict] = {"channel": {}, "pattern_slot": {}, "track": {}}
    for role, spec in roles.items():
        where = f"roles.{role}"
        if not ROLE_NAME.fullmatch(role):
            out.append(f"{where}: role name must match [a-z0-9][a-z0-9-]{{0,31}}")
        if not isinstance(spec, dict):
            out.append(f"{where}: must be an object")
            continue
        if type(spec.get("channel")) is not int or spec["channel"] < 0:
            out.append(f"{where}.channel must be a non-negative integer")
        if not isinstance(spec.get("channel_name"), str) or not spec.get("channel_name"):
            out.append(f"{where}.channel_name must be a non-empty string")
        if spec.get("kind") == "drum":
            if type(spec.get("key")) is not int or not 0 <= spec["key"] <= 127:
                out.append(f"{where}.key must be an integer 0..127 for a drum role")
        elif spec.get("kind") == "pitched":
            low, high = spec.get("key_min"), spec.get("key_max")
            if not (type(low) is int and type(high) is int and 0 <= low <= high <= 127):
                out.append(f"{where}: key_min/key_max must be integers with 0 <= key_min <= key_max <= 127")
        else:
            out.append(f"{where}.kind must be 'drum' or 'pitched'")
        if type(spec.get("track")) is not int or not 1 <= spec["track"] <= 500:
            out.append(f"{where}.track must be an integer 1..500")
        slot = spec.get("pattern_slot")
        if slot is not None and (type(slot) is not int or slot < 1):
            out.append(f"{where}.pattern_slot must be a positive integer or null")
        if "insert" in spec and (type(spec["insert"]) is not int or spec["insert"] < 1
                                 or not isinstance(spec.get("insert_name"), str)):
            out.append(f"{where}: insert must be a positive integer and insert_name a string")
        for key in seen:
            value = spec.get(key)
            if value is not None and value in seen[key]:
                out.append(f"{where}.{key} {value!r} is already used by role {seen[key][value]!r}")
            elif value is not None:
                seen[key][value] = role
    return out


def _descriptor(facts: Facts, template_id: str, roles: dict) -> dict:
    return {
        "schema_version": SCHEMA_VERSION, "id": template_id, "flp": facts.rel, "sha256": facts.sha256,
        "bpm": facts.bpm, "ppq": facts.ppq, "time_signature": list(facts.meter), "roles": roles,
    }


def scan(flp_path: str | Path, root: str | Path, overrides: dict | None = None) -> dict:
    """Read-only scan: ``{"descriptor": draft, "report": {...}}``. Writes nothing."""
    facts = read_facts(Path(flp_path), Path(root))
    result = draft(facts, overrides)
    problems = result["problems"]
    blockers = list(facts.blockers)
    channel_blockers = [b for b in blockers if b["scope"] == "channel"]
    descriptor = _descriptor(facts, slug(Path(facts.rel).stem, "template"), result["roles"])
    descriptor_problems = validate_descriptor(descriptor)
    if not result["roles"] and not any(b["code"] == "NO_GENERATOR_CHANNELS" for b in blockers):
        blockers.append(_blocker("NO_PROPOSABLE_ROLES", "no channel could be proposed as a role "
                                 f"({len(channel_blockers)} channel blockers)"))
    if result["roles"] and not any(spec.get("pattern_slot") is not None for spec in result["roles"].values()):
        facts.warnings.append("NO_REPLACEABLE_SLOT: no pattern holds only one channel's notes, so every role starts from a "
                              "plain new pattern (works; the template's own patterns are dropped with the playlist)")
    file_blockers = [b for b in blockers if b["scope"] == "file"]
    usable = bool(result["roles"]) and not file_blockers and not problems and not descriptor_problems
    report = {
        "file": facts.rel, "sha256": facts.sha256, "bpm": facts.bpm, "ppq": facts.ppq,
        "time_signature": list(facts.meter), "fl_version": facts.version,
        "channels": [facts.channels[i] for i in sorted(facts.channels)],
        "patterns": [{**{k: v for k, v in slot.items() if k != "pure_channel"},
                      "assigned_role": next((r for r, s in result["roles"].items() if s.get("pattern_slot") == slot["slot"]), None)}
                     for slot in facts.slots.values()],
        "playlist": {"clips": len(facts.clips), "tracks_in_use": sorted({c.track + 1 for c in facts.clips}),
                     "track_records": len(facts.tracks),
                     "tracks_enabled": sum(1 for t in facts.tracks.values() if t["enabled"])},
        "roles": {role: {"channel": spec["channel"], "why": result["why"][role]} for role, spec in result["roles"].items()},
        "not_proposed": result["not_proposed"], "blockers": blockers,
        "warnings": facts.warnings, "problems": problems + descriptor_problems, "usable": usable,
    }
    return {"descriptor": descriptor, "report": report}


def list_donor_channels(flp_path: str | Path, root: str | Path) -> dict:
    """Read-only: the generator channels of an FLP that ``clone_channel_from`` / plan ``donor_channels`` can copy.

    Each row has index, name, type, plug-in name (event 201, plug-ins), masked sample path with its existence on
    this machine (samplers), mixer insert, raw volume, the block's event 0 (``enabled``), ``usable`` and, when not
    usable, ``problems`` (the reason ``clone_channel_from`` refuses it, found by a real trial clone on a copy).
    The ``sha256`` and ``file`` are what a donor reference needs. Writes nothing.
    """
    root = Path(root).resolve()
    facts = read_facts(Path(flp_path), root)
    project = facts.project
    rows = []
    for index, entry in sorted(facts.channels.items()):
        if entry["type_code"] not in GENERATOR_TYPES:
            continue
        problems = []
        if not entry["name"]:
            problems.append("EMPTY_CHANNEL_NAME: the donor reference needs the channel's name")
        if entry["type_code"] == 0 and entry["sample_status"] != "found":
            problems.append(f"SAMPLE_MISSING: the sample is {entry['sample_status']} on this machine")
        enabled = None
        try:
            start, end = project._channel_span(index)
            flags = [v for eid, v in project.events[start:end] if eid == 0]
            enabled = flags[0] == b"" if len(flags) == 1 else None
            trial = Project.parse(project.serialize())
            trial.clone_channel_from(trial, index, name="donor-trial", mixer_insert=0)
        except FlpError as exc:
            problems.append(f"CLONE_REFUSED: {exc}")
        rows.append({"index": index, "name": entry["name"], "type": entry["type"], "plugin": entry["plugin"],
                     "sample": entry["sample"], "sample_status": entry["sample_status"], "insert": entry["insert"],
                     "insert_name": entry["insert_name"], "volume_raw": entry["volume_raw"], "enabled": enabled,
                     "duplicate_name": bool(entry["name"]) and sum(1 for c in facts.channels.values()
                                                                   if c["name"] == entry["name"]) > 1,
                     "usable": not problems, "problems": problems})
    return {"file": facts.rel, "sha256": facts.sha256, "fl_version": facts.version,
            "channel_count": len(facts.channels), "donors": rows,
            "note": "usable = a trial clone on a copy succeeded; the effects on the donor's mixer insert are never copied"}


# ------------------------------------------------------------------------------ dry run

def _probe_plan(template: dict, role: str, extra: dict) -> dict:
    spec = template["roles"][role]
    key = spec["key"] if spec["kind"] == "drum" else min(max(60, spec["key_min"]), spec["key_max"])
    return {"schema_version": "1.1", "title": "template dry run", "template": template["id"], "bpm": template["bpm"],
            "key": {"tonic": "C", "mode": "minor"}, "bars": 1,
            "parts": [{"role": role, "pattern_bars": 1, **extra,
                       "notes": [{"start_beats": 0.0, "length_beats": 0.25, "key": key, "velocity": 100}]}],
            "sections": [{"role": role, "bar_start": 1, "bars": 1}]}


def _try_build(template: dict, plan: dict, root: Path, only: list[str] | None) -> str | None:
    """Dry-run one plan through the real builder; None when accepted, else the refusal text."""
    result = music_plan.validate(plan, template, root)
    if not result.ok:
        return f"{result.errors[0]['code']}: {result.errors[0]['message']}"
    try:
        arrangement = music_plan.to_arrangement_plan(plan, template, root / "templates" / "_dry-run.flp", root, only_roles=only)
        arrangement["dry_run"] = True
        flp_build.build(arrangement, base_dir=root, workspace_root=root)
    except flp_build.PlanError as exc:
        return f"{exc.code}: {exc.message}"
    except (ValueError, OSError, FlpError, KeyError) as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def dry_run(template: dict, root: Path) -> dict:
    """Dry-run build of a tiny one-bar plan per role and of all roles together; nothing is written.

    ``ok`` needs every plain build accepted. ``level`` and ``mix_level`` probes (optional features)
    are recorded per role but never block.
    """
    root = Path(root).resolve()
    checks, ok = [], True
    for role, spec in template["roles"].items():
        plain = _try_build(template, _probe_plan(template, role, {}), root, [role])
        entry = {"role": role, "plain": plain or "accepted",
                 "level": _try_build(template, _probe_plan(template, role, {"level": 1.0}), root, [role]) or "accepted"}
        if "insert" in spec:
            entry["mix_level"] = _try_build(template, _probe_plan(template, role, {"mix_level": 1.0}), root, [role]) or "accepted"
        checks.append(entry)
        ok = ok and plain is None
    together = None
    if ok:
        parts = [_probe_plan(template, role, {})["parts"][0] for role in template["roles"]]
        plan = {**_probe_plan(template, next(iter(template["roles"])), {}), "parts": parts,
                "sections": [{"role": role, "bar_start": 1, "bars": 1} for role in template["roles"]]}
        together = _try_build(template, plan, root, None)
        ok = together is None
        if together:
            return {"ok": False, "roles": checks, "all_roles_together": together}
    return {"ok": ok, "roles": checks, "all_roles_together": "accepted" if ok else "not run"}


# -------------------------------------------------------------------------------- save

def save(flp_path: str | Path, template_id: object, root: str | Path, overrides: dict | None = None) -> dict:
    """Write ``<root>/templates/<id>.template.json`` after a validated dry run; never overwrites."""
    root = Path(root).resolve()
    if not isinstance(template_id, str) or not music_plan.TEMPLATE_ID.fullmatch(template_id) or len(template_id) > 40:
        raise TemplateError("INVALID_TEMPLATE_ID", "id must match [a-z0-9][a-z0-9-]* and have at most 40 characters")
    target = root / music_plan.USER_TEMPLATE_DIR / f"{template_id}.template.json"
    if music_plan.find_template(template_id, root) is not None or target.exists():
        raise TemplateError("DESCRIPTOR_EXISTS", f"a descriptor with id {template_id!r} already exists "
                            "(user-made or packaged); choose another id, nothing is overwritten")
    found = scan(flp_path, root, overrides)
    report = found["report"]
    descriptor = {**found["descriptor"], "id": template_id}
    if report["blockers"] and any(b["scope"] == "file" for b in report["blockers"]):
        raise TemplateError("TEMPLATE_BLOCKED", "the builder would refuse this file: "
                            + "; ".join(b["code"] for b in report["blockers"] if b["scope"] == "file"), blockers=report["blockers"])
    if not descriptor["roles"]:
        raise TemplateError("NO_ROLES", "no role could be proposed", blockers=report["blockers"], warnings=report["warnings"])
    problems = validate_descriptor(descriptor) + [p for p in report["problems"] if p.startswith(("override", "role "))]
    if problems:
        raise TemplateError("DESCRIPTOR_INVALID", "; ".join(problems), problems=problems)
    check = dry_run(descriptor, root)
    if not check["ok"]:
        raise TemplateError("DRY_RUN_REJECTED", "the builder refused a generated one-bar plan; nothing was written",
                            dry_run=check)
    target.parent.mkdir(exist_ok=True)
    try:
        with open(target, "x", encoding="utf-8", newline="\n") as handle:  # exclusive create: never overwrite
            json.dump(descriptor, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
    except FileExistsError:
        raise TemplateError("DESCRIPTOR_EXISTS", f"a descriptor with id {template_id!r} already exists") from None
    if music_plan.load_template(target) != descriptor or music_plan.find_template(template_id, root) != target:
        raise TemplateError("SAVE_VERIFY_FAILED", "the written descriptor does not read back as written; check the file")
    return {"id": template_id, "path": target.relative_to(root).as_posix(), "descriptor": descriptor,
            "dry_run": check, "report": report}
