"""``fl_edit_project``: notes and playlist clips in the OPEN project without the Piano Roll hotkey (docs/EDIT-LOOP.md).

A guarded loop, all inside the writer's shared mutation lock:

  1. the live project is saved as a new version through the bridge (``project.save_new_version`` via GuardedWriter);
  2. that saved file is edited OFFLINE by the FLP builder (new or replaced patterns with notes on existing channels,
     new playlist clips) into another new file next to it, never overwriting;
  3. the edited file is compared with the saved version: nothing outside the request may differ;
  4. the edited file is opened in the running FL with ``fl_open_project`` (clean, idle project only);
  5. the result is checked (content signature, pattern count / lengths, write mode).

FL exposes no project path, so the caller names the file that is open (``project_flp``); a content signature of the
live project must match it BEFORE anything is saved (``PROJECT_FILE_MISMATCH``). The saved version is found by listing
the folder before and after the save: exactly one new, stable, version-named ``.flp`` must appear, otherwise the
outcome is unknown and all writes are latched. ``verified`` follows ``fl_studio.open_project``: never true (the loaded
project's identity cannot be proven), false on a contradiction, otherwise null with ``signature_match``.

Core logic only; ``fl_studio.tools.fl_edit_project`` supplies the real seams and the tests supply fakes.
"""
from __future__ import annotations

import copy
import hashlib
import math
import re
import dataclasses
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import edit_extras, edit_preview, file_tools, session_binding
from .flp import build as flp_build, format as flp_format, verify as flp_verify
from .open_project import IDENTITY_NOTE, _SESSION, _is_flag, compare_loaded
from .write import MutationBusy

OPERATION = "fl.project.edit_notes"
SAVE_TIME_SLACK_S = 2.0          # file timestamps are compared with the call start; FAT/NTFS rounding and clock slack
REQUEST_FIELDS = {"project_flp", "patterns", "clips", "replace_playlist", "dry_run"} | edit_extras.EXTRA_REQUEST_FIELDS
PATTERN_FIELDS = {"id", "channel_name", "replace_pattern", "name", "notes"}
CLIP_FIELDS = {"pattern", "track", "bar_start", "bars"}
ALLOWED_EVENT_IDS = {"65", "224"}   # pattern header and note block: all that a pattern edit may touch outside the playlist
MAX_PATTERNS, MAX_CLIPS, MAX_NAMES_LISTED = 32, 256, 64

UNVERIFIED = (
    "the notes' content cannot be read from live FL: only the file's own content (pattern notes in the edited FLP) "
    "and the live pattern count / length prove them",
    "the loaded project's identity is not proven (FL exposes no project path): signature_match is a content "
    "signature, not an identity proof",
    "pattern names given in the request are not written (the builder cannot name patterns)",
    "plug-in state that does not serialise completely may differ between the live session and the saved version",
)


class _Invalid(Exception):
    def __init__(self, code: str, message: str, **extra: Any):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.extra = code, message, extra


def _now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_int(value: object, minimum: int | None = None) -> bool:
    return type(value) is int and (minimum is None or value >= minimum)


def _session_of(answer: dict) -> object:
    session = answer.get("session")
    return session.get("session_fingerprint") if isinstance(session, dict) else None


# ------------------------------------------------------------------ the request

def validate_request(request: object) -> dict:
    """Shape checks only (note and clip values are checked by the builder). Raises ``_Invalid``."""
    if not isinstance(request, dict):
        raise _Invalid("INVALID_ARGUMENT", "request must be an object")
    unknown = sorted(set(request) - REQUEST_FIELDS)
    if unknown:
        raise _Invalid("INVALID_ARGUMENT", f"request: unknown fields {unknown}")
    if not isinstance(request.get("project_flp"), str) or not request["project_flp"]:
        raise _Invalid("INVALID_ARGUMENT", "request.project_flp: the workspace path of the FLP that is open in FL "
                                           "is mandatory")
    for key in ("replace_playlist", "dry_run"):
        if key in request and not isinstance(request[key], bool):
            raise _Invalid("INVALID_ARGUMENT", f"request.{key}: must be a boolean")
    patterns, clips = request.get("patterns", []), request.get("clips", [])
    if not isinstance(patterns, list) or len(patterns) > MAX_PATTERNS:
        raise _Invalid("INVALID_ARGUMENT", f"request.patterns: a list of at most {MAX_PATTERNS} patterns")
    if not isinstance(clips, list) or len(clips) > MAX_CLIPS:
        raise _Invalid("INVALID_ARGUMENT", f"request.clips: a list of at most {MAX_CLIPS} clips")
    try:
        edit_extras.validate(request)
    except edit_extras.ExtraError as exc:
        raise _Invalid(exc.code, exc.message) from exc
    extras = edit_extras.has_extras(request)
    if not patterns and not extras:
        raise _Invalid("INVALID_ARGUMENT", f"request.patterns: a list of 1..{MAX_PATTERNS} patterns (may be left out "
                                           "only when levels, samples, instruments or automation change)")
    if not clips and (patterns or request.get("replace_playlist") or not extras):
        raise _Invalid("NO_CLIPS", "request.clips: at least one playlist clip is required (the builder refuses an "
                                   "empty clip list); a pattern edit alone is not supported")
    ids: set[str] = set()
    for position, item in enumerate(patterns):
        where = f"request.patterns[{position}]"
        if not isinstance(item, dict) or set(item) - PATTERN_FIELDS or not {"id", "channel_name", "notes"} <= set(item):
            raise _Invalid("INVALID_ARGUMENT", f"{where}: an object {{id, channel_name, notes, replace_pattern?, name?}}")
        if not isinstance(item["id"], str) or not item["id"] or item["id"] in ids:
            raise _Invalid("INVALID_ARGUMENT", f"{where}.id: a unique non-empty string")
        ids.add(item["id"])
        if not isinstance(item["channel_name"], str) or not item["channel_name"]:
            raise _Invalid("INVALID_ARGUMENT", f"{where}.channel_name: the exact live channel name")
        if "replace_pattern" in item and not _is_int(item["replace_pattern"], 1):
            raise _Invalid("INVALID_ARGUMENT", f"{where}.replace_pattern: an existing pattern number (integer >= 1)")
        if "name" in item and not isinstance(item["name"], str):
            raise _Invalid("INVALID_ARGUMENT", f"{where}.name: must be text")
        if not isinstance(item["notes"], list) or not item["notes"]:
            raise _Invalid("INVALID_ARGUMENT", f"{where}.notes: a non-empty list")
    for position, clip in enumerate(clips):
        where = f"request.clips[{position}]"
        if not isinstance(clip, dict) or set(clip) != CLIP_FIELDS:
            raise _Invalid("INVALID_ARGUMENT", f"{where}: exactly {{pattern, track, bar_start, bars}}")
        target = clip["pattern"]
        if isinstance(target, bool) or not isinstance(target, (int, str)):
            raise _Invalid("INVALID_ARGUMENT", f"{where}.pattern: a request pattern id or an existing pattern number")
        if isinstance(target, str) and target not in ids:
            raise _Invalid("UNKNOWN_PATTERN_ID", f"{where}.pattern: {target!r} is not an id in request.patterns")
        if isinstance(target, int) and target < 1:
            raise _Invalid("INVALID_ARGUMENT", f"{where}.pattern: an existing pattern number is >= 1")
    return {**request, "patterns": patterns, "clips": clips}


def _names(items: list[str]) -> list[str]:
    unique = sorted({name for name in items if name})
    return unique[:MAX_NAMES_LISTED] + (["..."] if len(unique) > MAX_NAMES_LISTED else [])


def resolve_channels(request: dict, flp: flp_format.Project, live_channels: list[dict] | None) -> dict[str, int]:
    """Pattern id -> channel index in the FILE, by exact name. Unknown, ambiguous and non-generator names are
    errors listing the names that exist (in the file, or live when ``live_channels`` is given)."""
    info = flp.channel_info()
    live_names = [row.get("name") for row in (live_channels or []) if isinstance(row, dict)]
    result: dict[str, int] = {}
    new = [item["name"] for item in request.get("instruments", [])]
    for name in new:
        if name in live_names or any(entry.get("name") == name for entry in info.values()):
            raise _Invalid("CHANNEL_NAME_AMBIGUOUS", f"instruments: a channel named {name!r} already exists")

    def index_of(name: str) -> int:
        if live_channels is not None and live_names.count(name) != 1:
            raise _Invalid("CHANNEL_NOT_FOUND" if name not in live_names else "CHANNEL_NAME_AMBIGUOUS",
                           f"channel {name!r}: found {live_names.count(name)} times in the live channel rack",
                           live_channel_names=_names(live_names))
        matches = [entry for entry in info.values() if entry.get("name") == name]
        if len(matches) != 1:
            raise _Invalid("CHANNEL_NOT_FOUND" if not matches else "CHANNEL_NAME_AMBIGUOUS",
                           f"channel {name!r}: found {len(matches)} times in the project file",
                           file_channel_names=_names([entry.get("name", "") for entry in info.values()]),
                           **({"live_channel_names": _names(live_names)} if live_channels is not None else {}))
        if matches[0].get("type") not in flp_build.GENERATOR_TYPES:
            raise _Invalid("NOT_A_GENERATOR", f"channel {name!r} is not a sampler or plug-in generator")
        return matches[0]["index"]

    for item in request["patterns"]:
        name = item["channel_name"]   # a new instrument is appended after the existing channels
        result[item["id"]] = len(info) + new.index(name) if name in new else index_of(name)
    for field in ("channel_levels", "channel_samples"):
        for item in request.get(field, []):
            index_of(item["channel_name"])
    return result


def make_plan(request: dict, flp: flp_format.Project, indexes: dict[str, int], template: Path, template_sha: str,
              output: Path, dry_run: bool, root: Path) -> dict:
    """The builder plan (schema 1.3) that carries the request: new/replaced patterns with notes and the clips. The
    plan shares no object with ``request``, which stays the reference of the difference check."""
    request = copy.deepcopy(request)
    num, den = flp_build._project_meter(flp)
    new_patterns = []
    for item in request["patterns"]:
        entry = {"id": item["id"], "channel": indexes[item["id"]], "expected_channel_name": item["channel_name"],
                 "notes": item["notes"]}
        if "replace_pattern" in item:
            entry["replace_pattern"] = item["replace_pattern"]
        new_patterns.append(entry)
    clips = []
    for position, clip in enumerate(request["clips"]):
        target = clip["pattern"]
        clips.append({"id": f"clip{position + 1}", "track": clip["track"], "bar_start": clip["bar_start"],
                      "bars": clip["bars"],
                      "source": {"new_pattern": target} if isinstance(target, str) else {"pattern": target}})
    tracks = sorted({clip["track"] for clip in request["clips"] if _is_int(clip["track"])})
    names = {entry.get("name"): index for index, entry in flp.channel_info().items()}
    try:
        extra = edit_extras.plan_fields(request, flp, names.__getitem__, root)
    except edit_extras.ExtraError as exc:
        raise _Invalid(exc.code, exc.message, stage="build") from exc
    return {"schema_version": "1.3", "template_flp": str(template), "template_sha256": template_sha,
            "output_flp": str(output), "bpm_expected": flp.tempo, "ppq_expected": flp.ppq,
            "time_signature_expected": {"numerator": num, "denominator": den}, "dry_run": dry_run,
            "replace_playlist": bool(request.get("replace_playlist", False)),
            "tracks": [{"index": track} for track in tracks], "new_patterns": new_patterns, "clips": clips, **extra}


def run_builder(plan: dict, root: Path) -> dict:
    """The builder's report; ``_Invalid`` on any rejection (its own code is kept)."""
    try:
        return flp_build.build(plan, base_dir=root, workspace_root=root)
    except flp_build.PlanError as exc:
        raise _Invalid(exc.code, exc.message, stage="build", **({"clip": exc.clip} if exc.clip else {})) from exc
    except (flp_format.FlpError, OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        raise _Invalid("BUILD_FAILED", f"{type(exc).__name__}: {exc}", stage="build") from exc


def _other_changes(report: dict) -> dict:
    """The builder's rows for everything that is not a note or a clip (only the non-empty ones)."""
    keys = ("donor_channels", "channel_samples", "channel_levels", "mixer_levels", "automation", "automation_lane")
    found = {key: report[key] for key in keys if report.get(key)}
    return {"other_changes": found} if found else {}


def _preview(before: flp_format.Project, edited: Path) -> dict | None:
    """The readable before/after of a dry run; None when it cannot be made (the comparison still stands)."""
    try:
        return edit_preview.preview(before, flp_format.Project.parse(edited.read_bytes()))
    except Exception:  # noqa: BLE001 - a missing preview must not turn a good dry run into a failure
        return None


# ------------------------------------------------------------------ comparison saved version vs edited file

def _clip_key(item: flp_format.PlaylistItem) -> tuple:
    return (item.pattern, item.channel, item.track, item.position, item.length, item.start_offset, item.end_offset)


def _foreign_clip_bytes(saved: flp_format.Project, edited: flp_format.Project, replace_playlist: bool) -> bool:
    """True when an added clip differs, in a byte no decoded field covers, from one made of the saved version's own
    clip record (the same choice of record as flp/build.py)."""
    items = saved.playlist()
    record = next((i.template for i in items if i.pattern is not None), next((i.template for i in items), None))
    added = Counter(i.template for i in edited.playlist())
    if not replace_playlist:
        added -= Counter(i.template for i in items)
    for raw in added:
        item = flp_format.PlaylistItem.decode(raw)
        if record is None or item.pattern is None or dataclasses.replace(item, template=record).encode() != raw:
            return True
    return False


def _requested_content(saved: flp_format.Project, request: dict) -> dict:
    """What the request alone says the edited file must hold, computed from the saved version (not from the builder's
    plan or report): every pattern's notes, the added clips and the automation lane."""
    num, den = flp_build._project_meter(saved)
    beat_ticks, bar_ticks = saved.ppq * 4 // den, saved.ppq * num * 4 // den
    indexes = resolve_channels(request, saved, None)
    notes = {number: sorted(n.encode().hex() for n in rows) for number, rows in saved.patterns().items()}
    top = max(notes, default=0)
    numbers = {}
    for item in request["patterns"]:
        number = item.get("replace_pattern")
        if number is None:
            number = top = top + 1
        numbers[item["id"]] = number
        notes[number] = sorted(flp_format.Note(
            round(n["start_beats"] * beat_ticks), round(n["length_beats"] * beat_ticks), int(n["key"]),
            indexes[item["id"]], velocity=round(n.get("velocity", 100) * 128 / 127)).encode().hex()
            for n in item["notes"])
    clips: Counter = Counter()
    for clip in request["clips"]:
        pattern = numbers[clip["pattern"]] if isinstance(clip["pattern"], str) else clip["pattern"]
        position = int((clip["bar_start"] - 1) * bar_ticks)
        length = int(round(clip["bars"] * bar_ticks))
        clips[(pattern, None, int(clip["track"]) - 1, position, length, 0, length)] += 1
    lane = None
    if request.get("automation"):
        spec = request["automation_lane"]
        lane = {"pattern": top + 1, "track": spec["track"], "length_ticks": int(spec["bars"]) * bar_ticks}
        notes[lane["pattern"]] = []
        clips[(lane["pattern"], None, lane["track"] - 1, 0, lane["length_ticks"], 0, lane["length_ticks"])] += 1
    return {"numbers": numbers, "notes": notes, "clips": clips, "lane": lane}

def edit_differences(saved: Path, edited: Path, report: dict, replace_playlist: bool, clip_count: int,
                     request: dict | None = None, root: Path | None = None) -> dict:
    """Compare the saved version with the edited file (``flp_verify.compare_projects``) and judge it against the
    request: the requested patterns must hold exactly the requested notes, the added clips must be exactly the
    requested ones, and nothing else may differ. ``report`` is used only without ``request``. ``ok`` is False when anything
    else does (channels, plugin states, tempo, meter, playlist tracks, other patterns, existing clips). With levels,
    samples, instruments or automation in ``request``, the edited file is compared with ``edit_extras.baseline``
    (the saved version with exactly those changes) by the same rule."""
    lane = None if request is not None else report.get("automation_lane")
    lane_problem = wanted = None
    try:
        saved_project = flp_format.Project.parse(saved.read_bytes())
        edited_project = flp_format.Project.parse(edited.read_bytes())
        saved_clips, edited_clips = len(saved_project.playlist()), len(edited_project.playlist())
        if request is not None:
            wanted = _requested_content(saved_project, request)
            lane = wanted["lane"]
            edited_notes = {number: sorted(n.encode().hex() for n in rows)
                            for number, rows in edited_project.patterns().items()}
            added_keys = Counter(map(_clip_key, edited_project.playlist()))
            if not replace_playlist:
                added_keys -= Counter(map(_clip_key, saved_project.playlist()))
            foreign = _foreign_clip_bytes(saved_project, edited_project, replace_playlist)
        if request is not None and edit_extras.has_extras(request):
            expected = edit_extras.baseline(saved_project, request, lane["pattern"] if lane else None, root)
            with tempfile.TemporaryDirectory(prefix="fl-edit-base-") as tmp:
                base = Path(tmp) / "baseline.flp"
                base.write_bytes(expected.serialize())
                cmp = flp_verify.compare_projects(str(base), str(edited))
            cmp["expected_file"]["sha256"] = _sha(saved)
        else:
            cmp = flp_verify.compare_projects(str(saved), str(edited))
        if lane:
            lane_problem = edit_extras.lane_clip_problem(edited_project, lane)
            clip_count += 1
    except (edit_extras.ExtraError, _Invalid) as exc:
        return {"ok": False, "unexpected": [f"comparison not possible: {exc}"]}
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, IndexError, flp_format.FlpError) as exc:
        return {"ok": False, "unexpected": [f"comparison not possible: {type(exc).__name__}: {exc}"]}
    numbers = (wanted["numbers"].values() if wanted
               else (info["pattern"] for info in report["new_patterns"].values()))
    touched = {str(number) for number in numbers}
    unexpected: list[str] = [lane_problem] if lane_problem else []
    free = {"pattern_notes", "clips", "playlist_record_preservation"}   # these may differ, judged below
    unexpected += [f"{field} differs" for field, same in cmp["checks"].items() if field not in free and not same]
    diff = cmp["differences"]
    extra_patterns = sorted(set(diff["changed_patterns"]) - touched, key=int)
    if extra_patterns:
        unexpected.append(f"patterns not in the request changed: {extra_patterns}")
    if wanted:
        wrong = sorted(number for number in set(wanted["notes"]) | set(edited_notes)
                       if wanted["notes"].get(number) != edited_notes.get(number))
        if wrong:
            unexpected.append(f"notes differ from the request in patterns: {wrong}")
        if added_keys != wanted["clips"]:
            unexpected.append("the added playlist clips are not the requested ones (pattern, track, start, length)")
        if foreign:
            unexpected.append("an added playlist clip carries settings the request did not ask for")
    stray = [event for event in cmp["opaque_preservation"]["changed_event_ids"] if str(event) not in ALLOWED_EVENT_IDS]
    if stray:   # catches what the decoded checks do not see (mixer, automation, channel settings, markers...)
        unexpected.append(f"event ids outside the pattern notes changed: {stray}")
    removed, added = diff["removed_clip_count"], diff["added_clip_count"]
    if replace_playlist:
        if edited_clips != clip_count:
            unexpected.append(f"playlist has {edited_clips} clips, the request asked for exactly {clip_count}")
    else:
        if removed:
            unexpected.append(f"{removed} existing playlist clip(s) changed or were removed")
        if edited_clips != saved_clips + clip_count:
            unexpected.append(f"playlist has {edited_clips} clips, expected {saved_clips} + {clip_count}")
    return {"ok": not unexpected, "unexpected": unexpected, "checks": cmp["checks"],
            "changed_patterns": diff["changed_patterns"], "requested_patterns": sorted(touched, key=int),
            "unchanged_requested_patterns": sorted(touched - set(diff["changed_patterns"]), key=int),
            "clips": {"saved": saved_clips, "edited": edited_clips, "added_records": added, "removed_records": removed},
            "opaque_changed_event_ids": cmp["opaque_preservation"]["changed_event_ids"],
            "not_compared": cmp["not_compared"], "basis": cmp["verification_basis"],
            "saved_sha256": cmp["expected_file"]["sha256"], "edited_sha256": cmp["actual_file"]["sha256"]}


# ------------------------------------------------------------------ the saved version file

def _flp_files(folder: Path) -> dict[str, tuple[int, int]]:
    """name -> (size, mtime_ns) of every .flp directly in ``folder``."""
    found = {}
    for entry in folder.iterdir():
        if entry.is_file() and entry.suffix.lower() == ".flp":
            stat = entry.stat()
            found[entry.name] = (stat.st_size, stat.st_mtime_ns)
    return found


def _version_name(stem: str) -> re.Pattern:
    """FL's save-new-version naming: ``<stem without a trailing _n>_<n>.flp``."""
    return re.compile(re.escape(re.sub(r"_\d+$", "", stem)) + r"_\d+\.flp", re.IGNORECASE)


# ------------------------------------------------------------------ the loop

def edit_project(request: object, session_fingerprint: object, *, root: Path, writer: Any,
                 state: Callable[..., dict], open_fn: Callable[[str, str], dict],
                 find_exe: Callable[[], Path | None], fl_running: Callable[[], bool],
                 sleep: Callable[[float], None] | None = None, clock: Callable[[], float] | None = None,
                 wall: Callable[[], float] | None = None, now: Callable[[], datetime] | None = None,
                 save_timeout_s: float = 30.0, save_poll_s: float = 0.5) -> dict:
    """Run the loop. Always returns a receipt; a real run (``dry_run`` false) is also appended to the write log."""
    sleep, clock, wall = sleep or time.sleep, clock or time.monotonic, wall or time.time
    stamp = lambda: (now or (lambda: datetime.now(timezone.utc)))().strftime("%Y%m%dT%H%M%SZ")  # noqa: E731
    root = Path(root).resolve()
    try:
        request = copy.deepcopy(validate_request(request))   # the snapshot every later check is judged against
    except _Invalid as exc:
        return {"ok": False, "kind": "project_edit", "operation": OPERATION, "outcome": "refused", "code": exc.code,
                "message": exc.message, **exc.extra}
    dry_run = request.get("dry_run", True)
    replace = bool(request.get("replace_playlist", False))
    receipt: dict[str, Any] = {
        "kind": "project_edit", "time": _now_text(), "operation": OPERATION, "command": "edit", "dry_run": dry_run,
        "args": {"project_flp": request["project_flp"], "replace_playlist": replace, "dry_run": dry_run,
                 "patterns": [{"id": p["id"], "channel_name": p["channel_name"], "notes": len(p["notes"]),
                               **({"replace_pattern": p["replace_pattern"]} if "replace_pattern" in p else {})}
                              for p in request["patterns"]],
                 "clips": request["clips"],
                 **{key: request[key] for key in sorted(edit_extras.EXTRA_REQUEST_FIELDS) if key in request}},
        "guards": {"session_fingerprint": session_fingerprint}, "outcome": "refused", "verified": None,
        "latch_id": None, "steps": [], "files": {}, "unverified": list(UNVERIFIED)}

    def step(name: str, status: str, /, **extra: Any) -> None:
        receipt["steps"].append({"step": name, **extra, "outcome": status})

    def finish(outcome: str, code: str | None = None, message: str | None = None, **extra: Any) -> dict:
        receipt.update(outcome=outcome, **extra)
        if code:
            receipt.update(code=code, message=message)
        if outcome == "unknown" or (outcome == "applied" and receipt.get("verified") is False):
            if writer.latch() is None:
                reason = ("outcome unknown: " + (message or code or "") if outcome == "unknown"
                          else "the live project contradicts the edited file")
                receipt["latch_id"] = writer.latch_now(receipt, reason)["latch_id"]
            else:
                receipt["latch_id"] = receipt["latch_id"] or writer.latch().get("latch_id")
        receipt["ok"] = (outcome in ("applied", "dry_run") and receipt.get("verified") is not False
                         and not (outcome == "dry_run" and code))
        if not dry_run:
            writer.record(receipt)
        return receipt

    def refuse(code: str, message: str, **extra: Any) -> dict:
        return finish("refused", code, message, **extra)

    def files_now() -> None:
        for key, path in list(receipt["files"].items()):
            if isinstance(path, dict) and path.get("full_path"):
                target = Path(path["full_path"])
                path["exists"] = target.is_file()
                if path["exists"] and "sha256" not in path:
                    path["sha256"] = _sha(target)

    def note_file(key: str, path: Path) -> None:
        receipt["files"][key] = {"path": str(path.relative_to(root)) if path.is_relative_to(root) else str(path),
                                 "full_path": str(path), "sha256": _sha(path), "exists": True}

    # ---- the project file (read-only)
    source = file_tools.resolve_in_workspace(request["project_flp"], root, suffix=".flp")
    if isinstance(source, dict):
        return refuse(source["code"], source["message"])
    if not dry_run and (not isinstance(session_fingerprint, str) or not _SESSION.fullmatch(session_fingerprint)):
        return refuse("GUARD_MISSING", "session_fingerprint: the observed session fingerprint (32 lowercase hex "
                                       "characters) is mandatory for a real run")
    try:
        data = source.read_bytes()
        if data[:4] != b"FLhd":
            return refuse("FLP_INVALID", "project_flp does not start with the FLhd header")
        source_flp = flp_format.Project.parse(data)
    except Exception as exc:  # noqa: BLE001 - any parse failure means nothing can be verified
        return refuse("FLP_INVALID", f"{type(exc).__name__}: {exc}")
    note_file("project_flp", source)

    # ---- dry run: everything offline, nothing sent to FL
    if dry_run:
        try:
            indexes = resolve_channels(request, source_flp, None)
            with tempfile.TemporaryDirectory(prefix="fl-edit-dry-") as tmp:
                out = Path(tmp) / f"{source.stem}-edit-dry.flp"
                report = run_builder(make_plan(request, source_flp, indexes, source, _sha(source), out, False, root), root)
                differences = edit_differences(source, out, report, replace, len(request["clips"]), request, root)
                changes = _preview(source_flp, out)
        except _Invalid as exc:
            step("validate_and_build", "refused", code=exc.code)
            return refuse(exc.code, exc.message, **exc.extra)
        step("validate_and_build", "ok", changes=report["changes"])
        receipt["comparison"] = differences
        receipt["preview"] = changes
        receipt["plan"] = {
            "would_save": f"a new version next to {source.name} (FL's <stem>_<n>.flp)",
            "would_build": f"{source.stem}_<n>-edit-<UTC time>.flp in the same folder, from THAT saved version "
                           f"(this dry run built from {source.name}; unsaved changes in the live project are not "
                           f"part of it)",
            "would_open": "the edited file with fl_open_project (clean, idle project only; write mode is reset by "
                          "the load)", "new_patterns": report["new_patterns"], "changes": report["changes"],
            "replace_playlist": replace, **_other_changes(report)}
        if not differences["ok"]:
            return finish("dry_run", "EDIT_DIFFERS_OUTSIDE_REQUEST", "the edit would change more than requested",
                          verified=None)
        return finish("dry_run")

    # ---- a real run, from the latch check to the final proof, in one critical section
    sent = {"save": False}
    try:
        with writer.mutation():
            env = {"root": root, "writer": writer, "state": state, "open_fn": open_fn, "find_exe": find_exe,
                   "fl_running": fl_running, "sleep": sleep, "clock": clock, "wall": wall, "step": step,
                   "finish": finish, "refuse": refuse, "files_now": files_now, "note_file": note_file,
                   "stamp": stamp, "save_timeout_s": save_timeout_s, "save_poll_s": save_poll_s}
            return _real_run(request, session_fingerprint, source, source_flp, replace, receipt, sent, env)
    except MutationBusy as exc:
        return refuse("BUSY", f"another mutation is in progress: {exc}")
    except Exception as exc:  # noqa: BLE001 - a bug or a raising seam must not look like success
        files_now()
        if sent["save"]:
            return finish("unknown", "POST_SAVE_ERROR", f"{type(exc).__name__}: {exc}; the bridge was asked to save, "
                          f"inspect the files and FL")
        return refuse("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}; nothing was saved or opened")


def _real_run(request: dict, session: str, source: Path, source_flp: flp_format.Project, replace: bool,
              receipt: dict, sent: dict, env: dict) -> dict:
    """The locked part. ``env`` holds the seams and the receipt helpers of ``edit_project`` (one dict instead of a
    long argument list)."""
    root, writer, state, open_fn = env["root"], env["writer"], env["state"], env["open_fn"]
    find_exe, fl_running, sleep, clock, wall = env["find_exe"], env["fl_running"], env["sleep"], env["clock"], env["wall"]
    step, finish, refuse, files_now, note_file, stamp = (env[k] for k in
                                                         ("step", "finish", "refuse", "files_now", "note_file", "stamp"))
    save_timeout_s, save_poll_s = env["save_timeout_s"], env["save_poll_s"]
    clip_count = len(request["clips"])
    needs_playlist = any(value.get("name") for value in source_flp.playlist_tracks().values())

    def stop(code: str, message: str, state_note: str, outcome: str = "stopped", **extra: Any) -> dict:
        files_now()
        receipt["fl_state"] = state_note
        return finish(outcome, code, message, **extra)

    def read(scope: str) -> tuple[dict | None, dict | None]:
        answer = state(scope)
        if not answer.get("ok"):
            return None, {"code": "PREREAD_FAILED", "message": f"{scope}: {answer.get('code')}: {answer.get('message')}"}
        if _session_of(answer) != session:
            return None, {"code": "SESSION_CHANGED", "message": f"{scope} came from a different session than the one "
                                                              "the caller observed; read the state again"}
        return answer, None

    def idle(project_answer: dict) -> tuple[dict | None, tuple[str, str] | None]:
        live = project_answer.get("result") if isinstance(project_answer.get("result"), dict) else {}
        before = {key: live.get(key) for key in ("unsaved_changes", "playing", "recording", "safe_to_edit")}
        receipt["before"] = before
        if any(before[key] is None for key in ("unsaved_changes", "playing", "recording")) \
                or not _is_flag(before["safe_to_edit"]):
            return None, ("PROJECT_STATE_UNKNOWN", "project.info did not report unsaved_changes, playing, recording "
                                                   "and safe_to_edit")
        if before["playing"] or before["recording"]:
            return None, ("TRANSPORT_BUSY", "FL is playing or recording; stop the transport first")
        if before["safe_to_edit"] not in (True, 1):
            return None, ("NOT_SAFE_TO_EDIT", "FL reports the project is not safe to edit (a dialog or a load is in "
                                              "progress)")
        return live, None

    # ---- preconditions (nothing is sent before all hold)
    latch = writer.latch()
    if latch is not None:
        return refuse("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the latch "
                      "with fl_write_ack", latch_id=latch.get("latch_id"))
    if find_exe() is None:
        return refuse("FL_EXECUTABLE_NOT_FOUND", "the FL Studio executable was not found")
    if not fl_running():
        return refuse("FL_NOT_RUNNING", "FL is not running; this tool edits the OPEN project")
    conn, bad = read("connection")
    if bad:
        return refuse(bad["code"], bad["message"])
    if (conn.get("result") or {}).get("verified_writes_enabled") is not True:
        return refuse("WRITE_MODE_OFF", "write mode is off; saving needs it. Enable it with fl_write_mode (never done "
                      "implicitly). The load at the end of this loop switches it off again")
    info, bad = read("project")
    if bad:
        return refuse(bad["code"], bad["message"])
    live, problem = idle(info)
    if problem:
        return refuse(problem[0], problem[1], before=receipt.get("before"))
    channels, bad = read("channels")
    if bad:
        return refuse(bad["code"], bad["message"])
    playlist = None
    if needs_playlist:
        playlist, bad = read("playlist")
        if bad:
            return refuse(bad["code"], bad["message"])
    signature = compare_loaded(live, channels["result"], source_flp, source.stem,
                               playlist["result"] if playlist else None)
    receipt["signature_before_save"] = {"signature_match": signature["signature_match"],
                                        "identity_proof": signature["identity_proof"]}
    if not signature["signature_match"]:
        return refuse("PROJECT_FILE_MISMATCH", "the live project does not match project_flp by content signature; "
                      "nothing was saved. Pass the file that is actually open in FL",
                      comparison=[row for row in signature["table"] if row["ok"] is not True])
    try:
        indexes = resolve_channels(request, source_flp, channels["result"].get("channels"))
        step("validate_request", "ok", live_channels=len(channels["result"].get("channels") or []))
        run_builder_dry = make_plan(request, source_flp, indexes, source, _sha(source),
                                    source.with_name(source.stem + "-edit-validate.flp"), True, root)
        report = run_builder(run_builder_dry, root)   # dry_run: writes nothing
    except _Invalid as exc:
        step("validate_request", "refused", code=exc.code)
        return refuse(exc.code, exc.message, **exc.extra)
    step("validate_against_project_flp", "ok", changes=report["changes"])

    # ---- (a) save a new version through the guarded writer
    folder = source.parent
    before_files = _flp_files(folder)
    started = wall()
    sent["save"] = True
    try:  # the new version renames FL's active file: drop the load record (a failure changes nothing)
        session_binding.clear(writer.state_dir)
    except Exception:  # noqa: BLE001
        pass
    save = writer.write("project.save_new_version", {}, session, None, tool="fl_save_version")
    summary = {key: save.get(key) for key in ("outcome", "code", "message", "latch_id", "verified", "ok")}
    if save.get("outcome") == "refused":
        sent["save"] = False
        step("save_new_version", "refused", **summary)
        return refuse(save.get("code") or "SAVE_REFUSED", save.get("message") or "the save was refused; nothing "
                      "changed", save_receipt=summary)
    if save.get("outcome") != "applied" or save.get("verified") is False:
        step("save_new_version", save.get("outcome") or "unknown", **summary)
        files_now()
        receipt["fl_state"] = "the save may or may not have happened; FL's active file name may have changed"
        return finish("unknown", save.get("code") or "SAVE_UNKNOWN", save.get("message") or "the save outcome is not "
                      "known", save_receipt=summary)
    step("save_new_version", "applied", **summary)

    saved = _locate_saved(folder, before_files, source.stem, started, wall, clock, sleep, save_timeout_s, save_poll_s)
    if isinstance(saved, tuple):
        step("locate_saved_file", "unknown", code=saved[0])
        files_now()
        receipt["fl_state"] = ("the bridge was asked to save; the saved file was not identified, so FL's active "
                               "project is probably a new version nobody has verified")
        return finish("unknown", saved[0], saved[1], new_files=saved[2])
    note_file("saved_version", saved)
    step("locate_saved_file", "ok", file=saved.name, sha256=receipt["files"]["saved_version"]["sha256"])
    receipt["fl_state"] = (f"FL's active project is now the saved version {saved.name} (save_new_version renames "
                           f"it); it is clean and nothing has been opened yet")

    # ---- the live project after the save: still this session, clean, and the saved version's signature
    try:
        saved_flp = flp_format.Project.parse(saved.read_bytes())
    except Exception as exc:  # noqa: BLE001
        return stop("SAVED_FILE_UNREADABLE", f"{type(exc).__name__}: {exc}", receipt["fl_state"])
    info, bad = read("project")
    if bad:
        return stop(bad["code"], bad["message"], receipt["fl_state"])
    live, problem = idle(info)
    if problem:
        return stop(problem[0], problem[1], receipt["fl_state"])
    if live["unsaved_changes"] != 0:
        return stop("PROJECT_DIRTY_AFTER_SAVE", "the live project still has unsaved changes after the save (or "
                    "changed since); not opening anything. Both files are kept", receipt["fl_state"],
                    before=receipt["before"])
    channels, bad = read("channels")
    if bad:
        return stop(bad["code"], bad["message"], receipt["fl_state"])
    playlist = None
    if any(v.get("name") for v in saved_flp.playlist_tracks().values()):
        playlist, bad = read("playlist")
        if bad:
            return stop(bad["code"], bad["message"], receipt["fl_state"])
    after_save = compare_loaded(live, channels["result"], saved_flp, saved.stem,
                                playlist["result"] if playlist else None)
    if not after_save["signature_match"]:
        return stop("SAVED_VERSION_MISMATCH", "the saved version does not match the live project by content "
                    "signature; nothing was built or opened", receipt["fl_state"],
                    comparison=[row for row in after_save["table"] if row["ok"] is not True])
    step("live_after_save", "ok", signature_match=True)

    # ---- (b) build the edited file from THAT saved version
    edited = saved.with_name(f"{saved.stem}-edit-{stamp()}.flp")
    for attempt in range(2, 10):
        if not edited.exists():
            break
        edited = saved.with_name(f"{saved.stem}-edit-{stamp()}-{attempt}.flp")
    try:
        indexes = resolve_channels(request, saved_flp, channels["result"].get("channels"))
        report = run_builder(make_plan(request, saved_flp, indexes, saved, _sha(saved), edited, False, root), root)
    except _Invalid as exc:
        step("build_edited", "refused", code=exc.code)
        return stop(exc.code, exc.message, receipt["fl_state"], **exc.extra)
    note_file("edited_version", edited)
    step("build_edited", "ok", file=edited.name, sha256=report["output_sha256"], changes=report["changes"])

    # ---- (c) offline comparison: nothing outside the request may differ
    differences = edit_differences(saved, edited, report, replace, clip_count, request, root)
    receipt["comparison"] = differences
    step("compare_saved_vs_edited", "ok" if differences["ok"] else "failed", unexpected=differences["unexpected"])
    if not differences["ok"]:
        return stop("EDIT_DIFFERS_OUTSIDE_REQUEST", "the edited file differs from the saved version in more than the "
                    "request: " + "; ".join(differences["unexpected"]) + ". Nothing was opened; both files are kept",
                    receipt["fl_state"])

    # ---- (d) open it: re-check the project is clean first
    info, bad = read("project")
    if bad:
        return stop(bad["code"], bad["message"], receipt["fl_state"])
    live, problem = idle(info)
    if problem:
        return stop(problem[0], problem[1], receipt["fl_state"])
    if live["unsaved_changes"] != 0:
        return stop("PROJECT_DIRTY_AFTER_SAVE", "the live project became dirty before the load; FL would ask to "
                    "save. Nothing was opened; both files are kept", receipt["fl_state"], before=receipt["before"])
    opened = open_fn(str(edited), session)
    receipt["open"] = {key: opened.get(key) for key in (
        "outcome", "ok", "code", "message", "verified", "signature_match", "identity_proof", "new_session_fingerprint",
        "latch_id", "comparison") if key in opened}
    step("open_project", opened.get("outcome") or "unknown", code=opened.get("code"))
    if opened.get("outcome") == "refused":
        return stop("OPEN_REFUSED", f"fl_open_project refused ({opened.get('code')}: {opened.get('message')}); the "
                    "file was not handed to FL", receipt["fl_state"])
    if opened.get("outcome") != "applied":
        files_now()
        receipt["fl_state"] = ("the edited file was handed to FL but the load was not observed; FL may be loading "
                               "it or showing a dialog")
        return finish("unknown", opened.get("code") or "LOAD_NOT_OBSERVED", opened.get("message"),
                      latch_id=opened.get("latch_id"))

    # ---- (e) the final check on the new session
    new_session = opened.get("new_session_fingerprint")
    if edit_extras.has_extras(request):
        receipt["unverified"].append("levels, sample paths, instrument settings and automation are proven only in the "
                                     "edited file, not read back from live FL (only channel names and count are)")
    final = _final_check(state, new_session, report, saved_flp)
    receipt["final_check"] = final
    verified = opened.get("verified")
    code = message = None
    if verified is False:
        code, message = "LOADED_PROJECT_DIFFERS", "the live project does not match the edited file"
    elif final["patterns_ok"] is False:
        verified, code, message = False, "LIVE_PATTERNS_MISSING", "the live pattern list lacks the edited patterns"
    files_now()
    receipt["fl_state"] = (f"FL has the edited project {edited.name} loaded (a new session); write mode is "
                           f"{final['write_mode_after_load']} and is not re-enabled by this tool")
    receipt.update(verified=verified, signature_match=opened.get("signature_match"), identity_proof="none",
                   identity_note=IDENTITY_NOTE, new_session_fingerprint=new_session,
                   write_mode_after_load=final["write_mode_after_load"],
                   remaining_files=("both files stay on disk: the saved version and the edited file; every edit "
                                    "leaves two files"))
    return finish("applied", code, message)


def _locate_saved(folder: Path, before: dict[str, tuple[int, int]], stem: str, started: float,
                  wall: Callable[[], float], clock: Callable[[], float], sleep: Callable[[float], None],
                  timeout_s: float, poll_s: float) -> Path | tuple[str, str, list[str]]:
    """The one new stable version file, or ``(code, message, new names)`` when none / several / an unexpected one."""
    deadline = clock() + timeout_s
    previous: tuple[str, tuple[int, int]] | None = None
    naming = _version_name(stem)
    while True:
        sleep(poll_s)
        now_files = _flp_files(folder)
        new = sorted(name for name in now_files if name not in before)
        if len(new) > 1:
            return ("AMBIGUOUS_SAVED_FILES", f"{len(new)} new .flp files appeared after the save: {new}; which one "
                    "is the saved version is unknown", new)
        if new:
            name = new[0]
            if not naming.fullmatch(name):
                return ("SAVED_FILE_UNEXPECTED_NAME", f"the new file {name} does not follow FL's <stem>_<n>.flp "
                        f"naming for {stem}", new)
            path = folder / name
            size, mtime_ns = now_files[name]
            old_enough = mtime_ns / 1e9 >= started - SAVE_TIME_SLACK_S
            if old_enough and size > 0 and previous == (name, (size, mtime_ns)):
                try:
                    if path.read_bytes()[:4] == b"FLhd":
                        return path
                except OSError:
                    pass
            previous = (name, (size, mtime_ns))
            if not old_enough:
                return ("SAVED_FILE_NOT_NEW", f"{name} appeared but its timestamp is older than the save call", new)
        if clock() >= deadline:
            return ("SAVED_FILE_NOT_FOUND", f"no new stable .flp appeared next to the project within "
                    f"{timeout_s:g} s of the save", new)


def _final_check(state: Callable[..., dict], new_session: object, report: dict,
                 saved_flp: flp_format.Project) -> dict:
    """Live reads on the new session: pattern count, edited patterns' presence and length, write mode."""
    out: dict[str, Any] = {"patterns_ok": None, "write_mode_after_load": "unknown", "rows": []}
    num, den = flp_build._project_meter(saved_flp)

    def row(check: str, expected: Any, live: Any, ok: bool | None, required: bool = True, note: str = "") -> None:
        out["rows"].append({"check": check, "expected": expected, "live": live, "ok": ok, "required": required,
                            **({"note": note} if note else {})})

    answer = state("patterns")
    if not answer.get("ok") or _session_of(answer) != new_session:
        out["patterns_note"] = ("the live pattern list could not be read on the new session"
                                if not answer.get("ok") else "the pattern read came from another session")
    else:
        result = answer.get("result") if isinstance(answer.get("result"), dict) else {}
        live_rows = {item.get("pattern"): item for item in (result.get("patterns") or []) if isinstance(item, dict)}
        numbers = sorted(info["pattern"] for info in report["new_patterns"].values())
        ok = []
        if numbers:
            top = max(numbers)
            count = result.get("pattern_count")
            row("pattern_count", f">= {top}", count, isinstance(count, int) and count >= top,
                note="live count of patterns; every edited pattern number must exist")
            ok = [out["rows"][-1]["ok"]]
        lane = report.get("automation_lane")
        if lane:
            row(f"automation lane pattern {lane['pattern']} present", True, lane["pattern"] in live_rows,
                lane["pattern"] in live_rows, required=False, note="informational")
        for info in report["new_patterns"].values():
            number = info["pattern"]
            live_row = live_rows.get(number)
            ok.append(live_row is not None)
            row(f"pattern {number} present", True, live_row is not None, live_row is not None)
            if live_row is not None:
                bars = max(1, math.ceil(info["span_ticks"] / (saved_flp.ppq * num * 4 // den)))
                expected = bars * num
                length = live_row.get("length")
                row(f"pattern {number} length (beats)", expected, length, length == expected if isinstance(length, int)
                    else None, required=False, note="assumes FL's natural length (whole bars of the note span) and "
                    "length in beats; informational")
        out["patterns_ok"] = all(ok) if ok else None
    mode = state("connection")
    if mode.get("ok") and _session_of(mode) == new_session:
        flag = (mode.get("result") or {}).get("verified_writes_enabled")
        out["write_mode_after_load"] = "off" if flag is False else "ON" if flag is True else "unknown"
    return out
