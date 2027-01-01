"""``fl_set playlist.clips``: pattern clips on the Playlist of the OPEN project, without loading it again.

FL's script API can neither place nor read a clip. What works:
  add    FL records one very quiet note in Song mode and makes the clip itself; its undo takes the note away and leaves the clip.
         Only where the pattern plays nowhere before that bar, else FL makes the earlier clip longer; so several go in from the last to the first.
  copy   FL's own copy and paste, which FL obeys only while its window is in front: every clip that touches the bars, pasted at the first bar in view, on the same tracks.
  clear  FL's own delete (also only in front) for every clip that touches the bars.
Before and after, the truth is the project file: the plan is worked out from the file that is open (saved, no changes), a new version is
saved at the end, and its clips and notes have to be exactly the planned ones.
"""
from __future__ import annotations

import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from . import argspec, registry
from .composite import _Failure, _info, _truthy
from .flp.format import FlpError, PlaylistItem, Project
from .providers import midi
from .write import MutationBusy

OPERATION = "fl.composite.playlist.clips"
SHORT = "playlist.clips"
GROWS = 2                       # the step after which the song has to be longer
RECORD, EDIT = "playlist.record_clip", "playlist.edit_clips"
NEEDS = {"add": {"pattern", "bar"}, "copy": {"bar", "bars", "to_bar"}, "clear": {"bar", "bars"}}
MAY = {"add": {"times", "bars"}, "copy": {"times", "whole"}, "clear": {"whole"}}


class Problem(Exception):
    def __init__(self, code: str, message: str, doubt: bool = False, **extra: Any):
        super().__init__(message)
        self.code, self.message, self.doubt, self.extra = code, message, doubt, extra


def _key(item: PlaylistItem) -> tuple:
    return item.position, item.length, item.track, item.pattern, item.channel, item.start_offset, item.end_offset


def _end(item: PlaylistItem) -> int:
    return item.position + item.length


def _content(project: Project) -> dict:
    return {number: sorted(map(repr, notes)) for number, notes in project.patterns().items()}


def _read(path: Path) -> tuple[Project, list[PlaylistItem], int]:
    """(project, clips, ticks of a bar)"""
    try:
        project = Project.parse(path.read_bytes())
        top, under = project.meter()
        bar, clips = project.ppq * top * 4 // under, project.playlist()
        if any(marker.get("type") == "time_signature" for marker in project.markers()):
            raise Problem("METER_CHANGES", "the time signature changes in the song; bars cannot be counted safely here. Use fl_edit_project")
        return project, clips, bar
    except (OSError, FlpError) as exc:
        raise Problem("PROJECT_NOT_READ", f"the project file could not be read: {exc}") from exc


def _shown(clips: list, bar: int) -> list[dict]:
    out = [{"bar": c[0] / bar + 1, "bars": c[1] / bar, "track": c[2] + 1, **({"pattern": c[3]} if c[3] is not None else {"channel": c[4]})}
           for c in sorted(clips, key=lambda c: (c[0], c[2]))]
    return out[:40]


def plan(args: dict, project: Project, clips: list[PlaylistItem], bar: int) -> dict:
    """{"steps", "gone", "new"} for the clips of the file; Problem when FL would do something else than asked."""
    start = (args["bar"] - 1) * bar
    if args["action"] == "add":
        number = args["pattern"]
        if not project.patterns().get(number):
            raise Problem("PATTERN_EMPTY", f"pattern {number} holds no notes in the file")
        earlier = [c for c in clips if c.pattern == number and c.position < start]
        if earlier:
            last = max(earlier, key=lambda c: c.position)
            raise Problem("PATTERN_PLAYS_EARLIER", f"pattern {number} already plays from bar {last.position // bar + 1}; FL would make that clip longer instead of adding one. "
                          "Repeat it with action copy, add from the last place to the first, or use fl_edit_project")
        if args.get("times", 1) > 1 and "bars" not in args:
            raise Problem("INVALID_ARGUMENT", "bars: with times, give the distance from one clip to the next in bars")
        starts = [start + n * args.get("bars", 1) * bar for n in range(args.get("times", 1))]
        for place in starts:
            if any(c.pattern == number and c.position < place + bar and _end(c) > place for c in clips):
                raise Problem("ALREADY_THERE", f"pattern {number} already plays in bar {place // bar + 1}")
        end = max((_end(c) for c in clips), default=0)
        limit = -(-end // bar) * bar
        if starts[-1] > limit:
            raise Problem("AFTER_THE_END", f"a new clip can start in bar {limit // bar + 1} at the latest, right after the last clip of the song", last_bar=limit // bar + 1)
        return {"steps": [(RECORD, {"pattern": number, "tick": place}) for place in reversed(starts)], "gone": [], "new": None, "starts": starts, "pattern": number}
    end = start + args["bars"] * bar
    chosen = [c for c in clips if c.position < end and _end(c) > start]
    if not chosen:
        raise Problem("NO_CLIPS", "no clip plays in these bars")
    crossing = [_key(c) for c in chosen if c.position < start or _end(c) > end]
    if crossing and not args.get("whole"):
        raise Problem("CLIPS_CROSS", "clips reach over the edge of these bars and FL takes only whole clips; choose other bars, or whole: true to take them whole",
                      clips=_shown(crossing, bar))
    first = min(c.position for c in chosen)
    if first % bar:
        raise Problem("STARTS_INSIDE_A_BAR", "the first of these clips starts inside a bar, so the place of the copy is not certain; use fl_edit_project")
    span = {"start_tick": start, "end_tick": end}
    # clips the user has selected would be taken instead of the range: copy, paste after the end and delete leave nothing selected.
    # The song gets longer with that paste (GROWS), which proves that the delete takes the pasted clips and nothing else.
    spare = -(-max(_end(c) for c in clips) // bar) + 2
    if spare > 9999:
        raise Problem("OUTSIDE", "the song is too long")
    steps = [(EDIT, {"action": "copy", **span}), (EDIT, {"action": "paste", "bar": spare}), (EDIT, {"action": "delete"})]
    if args["action"] == "clear":
        return {"steps": steps + [(EDIT, {"action": "delete", **span})], "gone": [_key(c) for c in chosen], "new": []}
    new, places = [], []
    for n in range(args.get("times", 1)):
        shift = (args["to_bar"] - args["bar"] + n * args["bars"]) * bar
        places.append((first + shift) // bar + 1)
        new += [(c.position + shift, *_key(c)[1:]) for c in chosen]
    if min(places) < 1 or max(places) > 9999:
        raise Problem("OUTSIDE", "a copy would start before bar 1 or after bar 9999")
    taken = sorted([(*_key(c)[:3], False) for c in clips] + [(*c[:3], True) for c in new], key=lambda c: (c[2], c[0]))
    ends: dict[int, tuple] = {}
    for position, length, track, fresh in taken:
        last = ends.get(track)
        if last and position < last[0] and (fresh or last[1]):
            raise Problem("TRACK_TAKEN", f"in bar {position // bar + 1} a copy would lie on another clip of playlist track {track + 1}; clear these bars first or choose others")
        if not last or position + length >= last[0]:
            ends[track] = (position + length, fresh)
    return {"steps": steps + [(EDIT, {"action": "copy", **span})] + [(EDIT, {"action": "paste", "bar": place}) for place in places], "gone": [], "new": new}


def check(todo: dict, before: tuple, after: tuple) -> list[tuple]:
    """The new clips of the saved version; Problem when it holds anything else than planned."""
    old, now = Counter(map(_key, before[1])), Counter(map(_key, after[1]))
    more, less = now - old, old - now
    if _content(before[0]) != _content(after[0]):
        raise Problem("NOTES_CHANGED", "the notes of a pattern are not the same as before", doubt=True)
    if todo["new"] is None:          # FL chooses the track and the length
        found = list(more.elements())
        good = not less and sorted(c[0] for c in found) == todo["starts"] and all(c[3] == todo["pattern"] and c[1] > 0 for c in found)
        if not good and not more and not less:
            raise Problem("NOT_PLACED", "FL made no clip; the arrangement is the same as before")
    else:
        found, good = todo["new"], more == Counter(todo["new"]) - Counter(todo["gone"]) and less == Counter(todo["gone"]) - Counter(todo["new"])
    if not good:
        bar = before[2]
        raise Problem("NOT_AS_PLANNED", "the Playlist holds something else than planned", doubt=True,
                      appeared=_shown(list(more.elements()), bar), gone=_shown(list(less.elements()), bar))
    return found


def _shown_path(path: Path, root: Path) -> str:
    root = root.resolve()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def _send(steps: list, info: dict, session: str, writer: Any, in_front: Callable[[], bool] | None) -> None:
    sent = 0
    for command, values in steps:
        if in_front and not in_front():
            raise Problem("FL_NOT_IN_FRONT", "FL's window did not stay in front; look at the Playlist" if sent else "FL's window did not stay in front", doubt=sent > 0, steps_done=sent)
        guard = {"pattern_count": info.get("pattern_count")} if command == RECORD else None
        receipt = writer.write(command, values, session, guard, tool=SHORT)
        result = receipt.get("bridge_result") or receipt.get("result") or {}
        problem = result.get("problem") if isinstance(result, dict) else None
        if not receipt.get("ok") or problem:
            doubt = sent > 0 or receipt.get("outcome") not in ("refused", "applied") or receipt.get("verified") is False
            raise Problem(receipt.get("code") or "NOT_DONE", str(problem or receipt.get("message") or "FL did not take the command"), doubt=doubt,
                          latch_id=receipt.get("latch_id"), steps_done=sent)
        sent += 1
        if result.get("still_running"):
            raise Problem("STILL_RUNNING", "FL did not stop playing or recording; the user stops it in FL", doubt=True)
        if sent == GROWS and command == EDIT:
            ticks = result.get("song_ticks") or [0, 0]
            if not ticks[1] > ticks[0]:
                raise Problem("NOT_PASTED", "FL did not paste the clips, so nothing was deleted (its window has to stay in front); look at the Playlist", doubt=True)


def _run(args: dict, session: str, writer: Any, save: Callable[[], dict], open_file: Callable[[], dict], front: Any, root: Path) -> dict:
    latch = writer.latch()
    if latch is not None:
        raise Problem("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the latch with fl_write_ack", latch_id=latch.get("latch_id"))
    path = (root / args["project_flp"]).resolve()          # an absolute path stays as it is
    if path.suffix.lower() != ".flp" or not path.is_file():
        raise Problem("PROJECT_NOT_FOUND", "project_flp: this file does not exist")
    window = open_file()
    if window.get("dialog"):
        raise Problem("FL_DIALOG_OPEN", "FL shows a dialog window and waits for the user")
    if str(window.get("file") or "").casefold() != path.name.casefold():
        raise Problem("PROJECT_FILE_MISMATCH", "project_flp is not the file that FL shows in its title; pass the one that is open (fl_save_version gives its name in saved_as)")
    info = _info(writer.bridge, session)
    if _truthy(info.get("playing")) or _truthy(info.get("recording")):
        raise Problem("NOT_STOPPED", "FL is playing or recording; stop it first")
    if _truthy(info.get("unsaved_changes")):
        raise Problem("UNSAVED_CHANGES", "the project has changes that are not in the file; call fl_save_version first and pass the new file")
    if info.get("safe_to_edit") not in (True, 1):
        raise Problem("NOT_SAFE_TO_EDIT", "FL does not report the project as safe to edit")
    if _truthy(info.get("performance_mode")):
        raise Problem("PERFORMANCE_MODE", "the Playlist is in Performance mode; the user switches it off in FL")
    before = _read(path)
    if info.get("ppq") != before[0].ppq or info.get("pulses_per_bar") not in (None, before[2]):
        raise Problem("PROJECT_FILE_MISMATCH", "the time base of the open project is not that of the file")
    if info.get("channel_count") not in (None, len(before[0].channel_info())):
        raise Problem("PROJECT_FILE_MISMATCH", "the open project has another number of channels than the file")
    todo = plan(args, *before)
    if args["action"] == "add":
        _send(todo["steps"], info, session, writer, None)
        returned = None
    else:
        reason = front.take()
        if reason:
            raise Problem("FL_NOT_IN_FRONT", f"FL copies and deletes clips only while its window is in front, and {reason}. Ask the user to click into FL, then call again. "
                          "action add works without that (times for repeats), fl_edit_project too")
        try:
            _send(todo["steps"], info, session, writer, front.in_front)
        finally:
            returned = front.give_back()
    there = {name.name.casefold() for name in path.parent.iterdir()}
    saved = save()
    if saved.get("outcome") != "applied" or not saved.get("saved_as"):
        raise Problem("NOT_VERIFIED", f"FL took the commands, but no new version could be saved to check them: {saved.get('message') or saved.get('code')}", doubt=True,
                      latch_id=saved.get("latch_id"))
    new = path.with_name(saved["saved_as"])
    if new.name.casefold() in there or not new.is_file():
        raise Problem("PROJECT_FILE_MISMATCH", "the new version is not in the folder of project_flp: FL holds a project of the same name from another folder, and that one was changed",
                      doubt=True)
    try:
        found = check(todo, before, _read(new))
    except Problem as exc:
        raise Problem(exc.code, exc.message, doubt=exc.doubt or exc.code == "PROJECT_NOT_READ", project_flp=_shown_path(new, root), before_flp=_shown_path(path, root), **exc.extra) from exc
    out = {"action": args["action"], "project_flp": _shown_path(new, root), "before_flp": _shown_path(path, root)}
    if args["action"] == "clear":
        out |= {"removed": len(todo["gone"]), "clips": _shown(todo["gone"], before[2])}
    else:
        out |= {"added": len(found), "clips": _shown(found, before[2])}
        if todo["new"] is None and any(c.track == n[2] and c.position < n[0] + n[1] and _end(c) > n[0] for c in before[1] for n in found):
            out["warning"] = "FL laid the new clip over another one on the same playlist track; the user may move it to a free track"
    if returned is False:
        out["window"] = "FL was brought to the front and Windows did not give the other window back"
    return out | {"note": "read back from the saved version; use project_flp from now on. "
                  + ("FL's undo does not take the new clip away, clear does" if args["action"] == "add" else "before_flp is the state before")}


def call(args: Any, session: Any, expected_before: Any, writer: Any, save: Callable[[], dict], open_file: Callable[[], dict],
         front: Any, root: Path) -> dict:
    def result(ok: bool, outcome: str, **extra: Any) -> dict:
        return {"ok": ok, "kind": "composite", "operation": OPERATION, "outcome": outcome, **extra}

    def refused(code: str, message: str, **extra: Any) -> dict:
        return result(False, "refused", code=code, message=message, **extra)
    try:
        registry.select_route(OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session, str) or not session:
        return refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    if expected_before is not None:
        return refused("INVALID_ARGUMENT", "expected_before: not used here; project_flp says what the project holds")
    violation = argspec.validate_args(args, next(op.args for op in registry.operations() if op.name == OPERATION))
    if violation:
        return refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    given = set(args) - {"action", "project_flp"}
    if not NEEDS[args["action"]] <= given or given - NEEDS[args["action"]] - MAY[args["action"]]:
        return refused("INVALID_ARGUMENT", f"action {args['action']} takes {', '.join(sorted(NEEDS[args['action']]))}"
                       + (f" and may take {', '.join(sorted(MAY[args['action']]))}" if MAY[args["action"]] else ""))
    try:
        with writer.mutation():
            try:
                receipt = result(True, "applied", verified=True, **_run(args, session, writer, save, open_file, front, root))
            except Problem as problem:
                receipt = result(False, "unknown" if problem.doubt else "refused", code=problem.code, message=problem.message, **problem.extra)
            except _Failure as failure:
                receipt = refused(failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
            except midi.BridgeError as exc:
                receipt = refused("READ_FAILED", f"{exc.code}: {exc.message}")
            except Exception as exc:  # noqa: BLE001 - not foreseen: clips may have been changed, so it is a doubt
                receipt = result(False, "unknown", code="UNEXPECTED", message=f"{type(exc).__name__}: {exc}")
            if receipt["outcome"] == "unknown" and not receipt.get("latch_id"):
                receipt["latch_id"] = writer.latch_now(receipt, receipt["message"])["latch_id"]
            writer.record({**receipt, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "session_fingerprint": session, "args": args})
            return receipt
    except MutationBusy as exc:
        return refused("BUSY", f"another mutation is in progress: {exc}")
