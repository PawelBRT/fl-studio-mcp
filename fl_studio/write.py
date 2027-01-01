"""One guarded write path to FL Studio (docs/WRITE-OPERATIONS.md, rules 1-9).

``GuardedWriter.write`` is the only place that turns an operation of the registry into a bridge write.
Operations are data (``fl_studio.write_rules``); this module holds no per-command function. Every attempt
appends exactly one JSON line to the write log, including local refusals. After an unknown outcome, or an
applied write whose independent read disagrees, a latch file blocks all further writes until
``ack(latch_id)``; reads and ``set_write_mode(False)`` keep working.

Every mutating path (write, set_write_mode, ack, latch_now, the composite solo, Gopher action sends, a project
open) takes ONE shared mutation lock (``mutation_lock``); past a short bounded wait the caller is refused with
``BUSY``. A failed write is "refused" only on a TYPED bridge proof (``providers.midi._classify_write_error``); a
stale caller expectation is caught by a local pre-check (``before_checks`` in write_rules.json) before anything
is sent. Every read used as evidence (pre-check, post-read) must come from the guarded session and an accepted
bridge source.
"""
from __future__ import annotations

import difflib
import contextlib
from collections import Counter
import json
import math
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import argspec, registry, screen, write_rules
from .providers import midi

REFUSED, APPLIED, UNKNOWN = "refused", "applied", "unknown"
_SESSION = re.compile(r"[0-9a-f]{32}")
_MISSING = object()
_SEGMENT = re.compile(r"(\w+)(?:\[(\w+)=@(\w+)\])?")
WRITE_MODE_OPERATION = write_rules.PREFIX + "session.write_mode"
EVIDENCE_FLOOR = "synthetic_test"  # `documented` operations are never selectable through an MCP tool
# The only operation whose documented evidence an INTERNAL caller (fl_studio.composite) may use, by bridge command.
# No MCP tool passes ``allow_documented_for`` or ``min_evidence`` (checked by tests).
# Each entry may be used by an in-process composite for that very command only (the writer compares the two).
INSTEAD = {"channel.set_solo": "channel.solo_safe", "automation.record_value": "automation.record"}   # proven live, same effect
DOCUMENTED_ALLOWED = frozenset({"channel.set_solo", "automation.record_value", "transport.arm_playing"})


def nearest_operations(name: object, tool: str | None, limit: int = 3) -> list[str]:
    """Writes of this tool that the caller may have meant: the words of ``name`` are looked for in names and argument names
    ("channel.mute" -> "channel.mix", which takes ``muted``)."""
    words = [w for w in re.split(r"[^a-z]+", str(name or "").lower()) if len(w) > 2 and w not in ("set", "get", "write")]
    scored = []
    for op in registry.operations():
        short = op.name.removeprefix(write_rules.PREFIX)
        if short == op.name or op.tool != tool or op.command not in midi.WRITE_COMMANDS or (op.rules or {}).get("only_through"):
            continue
        hits = sum(2 * (w in short) or any(w in arg for arg in op.args) for w in words)
        if hits >= 2:
            scored.append((-hits, -difflib.SequenceMatcher(None, str(name), short).ratio(), short))
    best = min(scored)[0] if scored else 0
    return [short for hits, _ratio, short in sorted(scored)[:limit] if hits == best]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ------------------------------------------------------------------ the shared mutation lock

MUTATION_WAIT_S = 5.0        # bounded wait for the lock; past it the caller is refused with BUSY, never blocked
LOCK_FILE_NAME = "mutation.lock"
PENDING_FILE_NAME = "write-pending.json"      # there only between a send and its receipt
_LOCK_POLL_S = 0.02
_PROCESS_LOCK = threading.RLock()   # one per process, shared by every writer, every thread
_HELD: dict[str, Any] = {"depth": 0, "fd": None}  # touched only while _PROCESS_LOCK is held


class MutationBusy(Exception):
    """The mutation lock could not be taken within the bounded wait."""


if os.name == "nt":
    import msvcrt

    def _try_lock(fd: int) -> None:
        """Non-blocking exclusive lock of byte 0 (msvcrt locks from the current position); OSError when taken."""
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _open_and_lock(path: Path, deadline: float) -> int:
    """Open (create if missing, never delete, never truncate before the lock is held) and OS-lock the lock file.
    The operating system drops the lock when the process ends, so there is no stale-lock handling. Returns the fd."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
    except OSError as exc:
        raise MutationBusy(f"cannot open {path.name}: {type(exc).__name__}: {exc}") from exc
    try:
        while True:
            try:
                _try_lock(fd)
                break
            except OSError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MutationBusy(f"{path.name} is held by another process") from None
                time.sleep(min(_LOCK_POLL_S, remaining))
        try:   # diagnostics only: nobody reads this back
            os.lseek(fd, 0, os.SEEK_SET)
            data = json.dumps({"pid": os.getpid(), "locked": _now()}).encode("utf-8")
            os.write(fd, data)
            os.ftruncate(fd, len(data))
        except OSError:
            pass
        return fd
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _release_fd(fd: int) -> None:
    try:
        _unlock(fd)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)   # closing drops the OS lock in any case
        except OSError:
            pass


@contextlib.contextmanager
def mutation_lock(state_dir: Path | str, wait_s: float | None = None):
    """The one lock every mutating path takes: a process-wide re-entrant lock plus an OS advisory lock on byte 0 of
    ``state/mutation.lock`` (msvcrt on Windows, flock elsewhere; the OS releases it if the process dies, so there is no
    stale detection, no PID check and the file is never deleted). Re-entrant inside one thread (only the outermost
    entry takes the OS lock), so a composite can call ``GuardedWriter.write`` while it holds it. Raises
    ``MutationBusy`` when it cannot be taken within ``wait_s`` (default ``MUTATION_WAIT_S``, a hard deadline). Another
    process that does not use this lock, and a manual change inside FL, are not excluded by it."""
    wait = MUTATION_WAIT_S if wait_s is None else wait_s
    deadline = time.monotonic() + wait
    if not _PROCESS_LOCK.acquire(timeout=max(wait, 0)):
        raise MutationBusy("another mutation is in progress in this process")
    try:
        if _HELD["depth"] == 0:
            _HELD["fd"] = _open_and_lock(Path(state_dir) / LOCK_FILE_NAME, deadline)
        _HELD["depth"] += 1
        try:
            yield
        finally:
            _HELD["depth"] -= 1
            if _HELD["depth"] == 0:
                fd, _HELD["fd"] = _HELD["fd"], None
                _release_fd(fd)
    finally:
        _PROCESS_LOCK.release()


def mutation_held() -> bool:
    """True while some thread of this process is inside ``mutation_lock`` (callers that need the lock check this)."""
    return _HELD["depth"] > 0


# ------------------------------------------------------------------ guard validation (pure)

def _plugin_target_problem(args: dict) -> str | None:
    """Cross-field rules of the bridge's _plugin_target (device_UniversalBridge.py L1190-1239)."""
    kind = args.get("target_kind", "mixer_effect")
    if kind == "mixer_effect":
        if "channel" in args:
            return "mixer_effect targets use track and slot, never channel"
        if args.get("use_global_index", False) is not False:
            return "mixer_effect targets require use_global_index=false"
        if "track" not in args or not isinstance(args.get("slot"), int) or not 0 <= args["slot"] <= 24:
            return "mixer_effect targets need track and slot 0..24 (above 9 only where the insert has more than 10 slots)"
        return None
    if "track" in args:
        return "channel_generator targets use channel, never track"
    if args.get("use_global_index") is not True or args.get("index_scope") != "global" or "channel" not in args:
        return "channel_generator targets need channel, use_global_index=true and index_scope='global'"
    if "slot" in args and args["slot"] != -1:
        return "channel_generator targets need slot -1 or no slot"
    return None


# sequencer.step_set: accepted value range per parameter (bridge STEP_PARAMS; a test keeps them equal). Checked here
# because a range refusal by the script would count as an unknown outcome and latch writes.
STEP_PARAM_RANGES = {"pitch": (0, 127), "velocity": (0, 127), "release": (0, 127), "fine_pitch": (0, 240),
                     "pan": (0, 127), "mod_x": (0, 255), "mod_y": (0, 255)}


def _args_problem(operation: registry.Operation, args: object) -> tuple[str, str, str] | None:
    """(code, path, message) for the first problem with the operation's own arguments, or None."""
    if not isinstance(args, dict):
        return "INVALID_ARGUMENT", "args", "must be an object"
    for name, spec in operation.args.items():  # missing identity arguments are guard failures
        if spec.get("required") and name in write_rules.IDENTITY_NAMES and name not in args:
            return "GUARD_MISSING", f"args.{name}", "identity argument is mandatory"
    violation = argspec.validate_args(args, operation.args)
    if violation:
        return "INVALID_ARGUMENT", violation[0], violation[1]
    for group in operation.rules.get("args_any_of", []):
        if not any(name in args for name in group):
            return "INVALID_ARGUMENT", "args", f"at least one of {group} is required"
    if operation.rules.get("cross") == "plugin_target":
        problem = _plugin_target_problem(args)
        if problem:
            return "INVALID_ARGUMENT", "args", problem
    if operation.rules.get("cross") == "step_param":
        low, high = STEP_PARAM_RANGES[args["param"]]
        if not low <= args["value"] <= high:
            return "INVALID_ARGUMENT", "args.value", f"{args['param']} must be within {low}..{high}"
    return None


def _guard_problem(operation: registry.Operation, args: dict, session: object,
                   expected_before: object) -> tuple[str, str, str] | None:
    """(code, path, message) for the first missing or malformed guard, or None."""
    if session is None or session == "":
        return "GUARD_MISSING", "session_fingerprint", "the observed session fingerprint is mandatory"
    if not isinstance(session, str) or not _SESSION.fullmatch(session):
        return "GUARD_INVALID", "session_fingerprint", "must be 32 lowercase hex characters"
    rule = operation.rules.get("expected_before")
    if rule is None:
        if expected_before is not None:
            return "GUARD_FORBIDDEN", "expected_before", "this command does not accept expected_before"
        return None
    if expected_before is None:
        return "GUARD_MISSING", "expected_before", "the observed before-state is mandatory for this operation"
    if not isinstance(expected_before, dict):
        return "GUARD_INVALID", "expected_before", "must be an object"
    if not expected_before:
        return "GUARD_MISSING", "expected_before", "an empty object observes nothing; pass the before-state"
    for key, value in expected_before.items():
        if key not in rule["keys"]:
            return "GUARD_INVALID", f"expected_before.{key}", f"unknown key; allowed: {sorted(rule['keys'])}"
        problem = argspec.check_arg(value, rule["keys"][key])
        if problem:
            return "GUARD_INVALID", f"expected_before.{key}", problem
    for key in rule["required"]:
        if key not in expected_before:
            return "GUARD_MISSING", f"expected_before.{key}", "mandatory for this operation"
    if rule["any_of"] and not any(key in expected_before for key in rule["any_of"]):
        return "GUARD_MISSING", "expected_before", f"at least one of {rule['any_of']} is required"
    for key, names in (("mixer_target", ("track", "destination")), ("mixer_destination_target", ("to",))):
        if key in expected_before:  # the identity must describe the track the command addresses
            index = next((args[name] for name in names if name in args), None)
            if expected_before[key]["track_index"] != index:
                return "GUARD_INVALID", f"expected_before.{key}", "track_index must equal the addressed track"
    return None


# ------------------------------------------------------------------ independent read (pure)

def _resolve(data: Any, path: str, args: dict) -> Any:
    """Walk ``a.b[key=@arg].c`` through a read result; ``_MISSING`` when something is absent."""
    for segment in path.split("."):
        if segment.startswith("@"):   # the key is the value of an argument
            segment = str(args.get(segment[1:]))
        match = _SEGMENT.fullmatch(segment)
        if match is None or not isinstance(data, dict) or match.group(1) not in data:
            return _MISSING
        data = data[match.group(1)]
        if match.group(2):
            key, wanted = match.group(2), args.get(match.group(3))
            if not isinstance(data, list):
                return _MISSING
            data = next((item for item in data if isinstance(item, dict) and key in item
                         and item[key] == wanted and type(item[key]) is type(wanted)), _MISSING)
            if data is _MISSING:
                return _MISSING
    return data


def _read_args(rule: dict, args: dict) -> dict:
    out: dict[str, Any] = {}
    for name, source in rule["args"].items():
        if "const" in source:
            out[name] = source["const"]
        elif source["arg"] in args:
            out[name] = args[source["arg"]]
        elif not source.get("optional"):
            raise KeyError(source["arg"])
    return out


def _expected(check: dict, args: dict, before: dict | None, baseline: Any = None) -> Any:
    if "const" in check:
        return check["const"]
    if "from_baseline" in check:  # the field the independent read showed BEFORE the send, plus what was added
        base = _resolve(baseline, check["from_baseline"], args) if isinstance(baseline, dict) else _MISSING
        if check["kind"] == "text":   # an identity that must be unchanged
            return base if isinstance(base, str) else _MISSING
        if base is _MISSING or not _num(base):
            return _MISSING
        grown = len(args.get(check["add_len_of_arg"], [])) if "add_len_of_arg" in check else 0
        return base + grown + check.get("add", 0)
    if "from_expected_before" in check:
        base = (before or {}).get(check["from_expected_before"], _MISSING)
        return base if base is _MISSING or "add" not in check else base + check["add"]
    value = args.get(check["arg"], _MISSING)
    if value is not _MISSING and "scale" in check:   # native raw unit: round(arg * scale), as the bridge rounds
        return round(value * check["scale"]) if _num(value) else _MISSING
    return check["map"][value] if value is not _MISSING and "map" in check else value


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _compare(check: dict, actual: Any, expected: Any, args: dict) -> bool:
    kind = check["kind"]
    if actual is _MISSING:
        return kind == "present" and expected is False
    if kind == "number":
        tol = check["tol"] if "tol" in check else args.get(check["tol_arg"], check["tol_default"])
        return _num(actual) and _num(expected) and abs(actual - expected) <= tol
    if kind == "exact":
        return isinstance(actual, bool) == isinstance(expected, bool) and actual == expected
    if kind == "bool":
        # FL reports some flags as 0/1 ints (mixer muted/solo/armed, project playing/recording; live 13.11):
        # exactly the ints 0 and 1 count as the bool they stand for; any other value never matches.
        flag = actual if isinstance(actual, bool) else (bool(actual) if type(actual) is int and actual in (0, 1) else None)
        return flag is not None and flag is expected
    if kind == "text":
        return isinstance(actual, str) and actual == expected
    if kind == "text_ci":   # the bridge's own option rule: display stripped and lower-cased equals the option
        return (isinstance(actual, str) and isinstance(expected, str)
                and actual.strip().lower() == expected.strip().lower())
    if kind == "color24":
        return (isinstance(actual, int) and not isinstance(actual, bool)
                and (actual & 0xFFFFFF) == (expected & 0xFFFFFF))
    if kind == "present":
        return expected is True
    if kind == "singleton_list":   # a list that holds exactly the one expected int (selected channel indices)
        return (isinstance(actual, list) and len(actual) == 1 and type(actual[0]) is int
                and type(expected) is int and actual[0] == expected)
    return False


def _unsigned_colours(op: registry.Operation, before: Any) -> Any:
    """``before`` with colours FL reports as signed 32-bit ints (``fl_state``) as the unsigned value the script
    requires: the same bits. Without this a value copied from a read is rejected by the script, which counts as an
    unknown outcome and latches writes."""
    if not isinstance(before, dict):
        return before
    spec = op.rules.get("before_checks") or {}
    colours = {key for key, check in (spec.get("keys") or {}).items() if check.get("kind") == "color24"}

    def unsigned(value: Any) -> Any:
        return value & 0xFFFFFFFF if type(value) is int and -(1 << 31) <= value < 0 else value

    out = {}
    for key, value in before.items():
        if key in colours:
            value = unsigned(value)
        elif isinstance(value, dict) and "color_rgba" in value:
            value = dict(value, color_rgba=unsigned(value["color_rgba"]))
        out[key] = value
    return out


def _read_made(answer: dict, command: str, read_args: dict) -> dict:
    """``read`` and ``args`` for a receipt: the command actually sent, plus the refused one after a fallback."""
    made = answer.get("read_fallback") if isinstance(answer, dict) else None
    if not made:
        return {"read": command, "args": read_args}
    return {"read": made["command"], "args": made["args"], "fallback_from": made["refused"]}


def _row_key(row: Any) -> tuple | None:
    """Name, colour and length of one patterns.list row: what tells two patterns apart without an id."""
    return (row.get("name"), row.get("color"), row.get("length")) if isinstance(row, dict) else None


def _plain_row_keys(rows: list) -> list:
    """Row keys with FL's positional default name ("Pattern N" at position N) replaced by an empty name.

    FL names an unnamed pattern by its POSITION, so after a move the default names stay in place while colour,
    length and content travel (live 16.11.2026: moving pattern 7 next to a shorter pattern 8 swapped the lengths and
    left the names "Pattern 7" / "Pattern 8" where they were). The bridge script compares the same way."""
    keys = []
    for position, item in enumerate(rows, start=1):
        key = _row_key(item)
        keys.append(("",) + key[1:] if key and key[0] == f"Pattern {position}" else key)
    return keys


def _structural_check(check: dict, data: Any, args: dict, baseline: Any) -> dict | None:
    """The checks that compare with the baseline read (kinds ``markers_added``, ``pattern_moved`` and ``moved``);
    None for every other kind."""
    kind = check["kind"]
    if kind not in ("markers_added", "pattern_moved", "moved"):
        return None
    row: dict[str, Any] = {"path": check["path"], "kind": kind, "ok": False}
    if not isinstance(baseline, dict) or not isinstance(data, dict):
        row["note"] = "no baseline read was taken before the send"
        return row
    if kind == "moved":   # a number that must differ from the baseline; unchanged proves nothing either way
        after, base = data.get(check["path"]), baseline.get(check["path"])
        if not (_num(after) and _num(base)):
            row["note"] = "the field is missing from a read"
            return row
        if data.get("playing") is not False or data.get("recording") is not False:
            # a running (or unknown) transport moves the playhead by itself: proves nothing either way
            row.update(ok=False, indeterminate=True, note="the transport is running or its state is unknown")
            return row
        row.update(expected={"differs_from": base}, actual=after, ok=after != base,
                   indeterminate=after == base)
        return row
    if kind == "markers_added":
        after, base = data.get("names"), baseline.get("names")
        added = [item.get("name") for item in args.get("markers", []) if isinstance(item, dict)]
        if (not isinstance(after, list) or not isinstance(base, list) or data.get("truncated") is not False
                or baseline.get("truncated") is not False):
            row["note"] = "marker names missing or the scan was truncated"
            return row
        # FL may order markers by time, so the added names are checked as a multiset, not as a tail
        expected = Counter(base) + Counter(added)
        row.update(expected={"added": added, "names_before": len(base)}, actual={"names_after": len(after)},
                   ok=Counter(after) == expected)
        return row
    after_rows, base_rows = data.get("patterns"), baseline.get("patterns")
    if not isinstance(after_rows, list) or not isinstance(base_rows, list):
        row["note"] = "pattern lists missing"
        return row
    source, direction = args.get("pattern"), args.get("direction")
    destination = source + direction if type(source) is int and type(direction) is int and direction in (1, -1) else None
    if not (destination is not None and 1 <= source <= len(base_rows) and 1 <= destination <= len(base_rows)):
        row["note"] = "source or target (pattern + direction) outside the baseline list"
        return row
    plain_base = _plain_row_keys(base_rows)
    wanted = list(plain_base)
    wanted.insert(destination - 1, wanted.pop(source - 1))
    actual = _plain_row_keys(after_rows)
    row.update(expected=[list(key) for key in wanted if key], actual=[list(key) for key in actual if key],
               ok=actual == wanted)
    if wanted == plain_base:
        # the expected order equals the baseline: no observable difference between "moved" and "did nothing".
        # Never verified; when the order is still the baseline the verdict is null (the read cannot tell), not false.
        row.update(ok=False, indeterminate=actual == wanted,
                   note="the move is indistinguishable by (name, colour, length): the expected order equals "
                        "the order before the send, so no read can prove that it happened")
        return row
    if len(set(wanted)) != len(wanted):
        row["partial"] = "pattern_order_among_identical_patterns"
    return row


def run_checks(rule: dict, data: Any, args: dict, before: dict | None, baseline: Any = None) -> list[dict]:
    """Evaluate the applicable checks of a verify rule against a read result. ``baseline`` is the result of the
    same read taken before the send (rules with ``verify.baseline``)."""
    results = []
    for check in rule["checks"]:
        structural = _structural_check(check, data, args, baseline)
        if structural is not None:
            results.append(structural)
            continue
        expected = _expected(check, args, before, baseline)
        if expected is _MISSING:
            if check.get("optional"):
                continue  # the argument was not part of this write
            results.append({"path": check["path"], "kind": check["kind"], "ok": False, "note": "no expected value"})
            continue
        if check["kind"] == "exclusive_true":
            rows = data.get(check["path"]) if isinstance(data, dict) else None
            flagged = ({row.get(check["key"]) for row in rows if isinstance(row, dict) and row.get(check["field"])}
                       if isinstance(rows, list) else None)
            results.append({"path": check["path"], "kind": "exclusive_true", "expected": [expected],
                            "actual": None if flagged is None else sorted(flagged), "ok": flagged == {expected}})
            continue
        actual = _resolve(data, check["path"], args)
        if check["kind"] == "step_updates":
            cells = actual if isinstance(actual, list) else []
            ok = isinstance(actual, list) and all(
                item["step_index"] < len(cells) and bool(cells[item["step_index"]]) == item["enabled"]
                for item in expected)
            results.append({"path": check["path"], "kind": "step_updates", "ok": ok})
            continue
        results.append({"path": check["path"], "kind": check["kind"], "expected": expected,
                        "actual": None if actual is _MISSING else actual,
                        "ok": _compare(check, actual, expected, args)})
    return results


def before_mismatches(spec: dict, data: Any, args: dict, before: dict | None) -> list[dict]:
    """Compare the caller's expected_before (or, with ``from: arg``, an argument) with a fresh independent read.

    ``spec`` is an operation's ``before_checks``: only keys the caller supplied are compared, with the same
    comparison kinds and tolerances the verify rule uses. A row is ``readable: False`` when the field is absent."""
    rows = []
    for key, check in spec["keys"].items():
        expected = args.get(check.get("arg", key), _MISSING) if check.get("from") == "arg" else (before or {}).get(key, _MISSING)
        if "const" in check:   # a state the handler needs whatever the caller sent (read only when a key applies)
            expected = check["const"]
        if expected is not _MISSING and "map" in check:
            expected = check["map"].get(expected, _MISSING)
        if expected is _MISSING:
            continue
        actual = _resolve(data, check["path"], args)
        rows.append({"key": key, "path": check["path"], "expected": expected,
                     "actual": None if actual is _MISSING else actual, "readable": actual is not _MISSING or check["kind"] == "present",
                     "ok": _compare(check, actual, expected, args)})
    return rows


def _identity_equal(actual: Any, wanted: Any) -> bool:
    """mixer_identity equality as the old stack checked it (write_policy.mixer_proof_matches): strict ints, exact
    name, colour compared on its 24 RGB bits."""
    return (isinstance(actual, dict) and isinstance(wanted, dict)
            and type(actual.get("track_index")) is int and actual["track_index"] == wanted.get("track_index")
            and isinstance(actual.get("name"), str) and actual["name"] == wanted.get("name")
            and type(actual.get("color_rgba")) is int and 0 <= actual["color_rgba"] <= 0xFFFFFFFF
            and type(wanted.get("color_rgba")) is int
            and (actual["color_rgba"] & 0xFFFFFF) == (wanted["color_rgba"] & 0xFFFFFF))


def check_proof(rule: dict, result: dict, before: dict | None, args: dict | None = None) -> tuple[str | None, list[dict]]:
    """Evaluate an operation's ``proof`` section (or a ``bridge_verified_ignored_when`` section) against the bridge result.

    Returns (code, rows): ``PROOF_MISSING`` when a required key is absent or null where a value is needed,
    ``PROOF_MISMATCH`` when it contradicts the request, None when every row holds. ``args`` are the request's
    arguments (kind ``near_arg``: the number is within ``tol`` of ``args[row["arg"]]``)."""
    rows, missing, mismatch = [], False, False
    for row in rule["requires"]:
        key, kind = row["key"], row["kind"]
        value = result.get(key, _MISSING)
        absent = value is _MISSING or (value is None and kind != "null")
        if kind == "null":
            ok, state = value is _MISSING or value is None, "present"
        elif absent:
            ok, state = False, "missing"
        elif kind == "int_equals":
            ok, state = type(value) is int and value == row["value"], "present"
        elif kind == "int_in":
            ok, state = type(value) is int and value in row["values"], "present"
        elif kind == "true":
            ok, state = value is True, "present"
        elif kind == "near_arg":
            wanted = (args or {}).get(row["arg"])
            ok = (_num(value) and _num(wanted) and abs(value - wanted) <= row["tol"])
            state = "present"
        else:
            expected = (before or {}).get(row["expected"], _MISSING)
            if expected is _MISSING:
                ok, state = False, "no expected value"
            elif kind == "identity_matches":
                ok, state = _identity_equal(value, expected), "present"
            elif kind == "equals_expected":
                ok, state = isinstance(value, str) and value == expected, "present"
            else:
                ok, state = False, f"unknown proof kind {kind!r}"
        rows.append({"key": key, "kind": kind, "ok": ok, **({} if state == "present" else {"note": state}),
                     "actual": None if value is _MISSING else value})
        if not ok:
            if state == "missing":
                missing = True
            else:
                mismatch = True
    return ("PROOF_MISSING" if missing else "PROOF_MISMATCH" if mismatch else None), rows


def _summary(receipt: dict) -> str:
    """One line for the caller: what happened and how far it is confirmed."""
    outcome, code = receipt["outcome"], receipt.get("code")
    if outcome == REFUSED:
        return f"refused ({code}): the write did not change FL"
    if outcome == UNKNOWN:
        return f"unknown ({code}): the write may or may not have reached FL; writes are latched"
    verified = receipt.get("verified")
    skipped = (receipt.get("postread") or {}).get("not_independently_checked")
    if verified is False:
        return "applied, but the independent read DISAGREES with the request; writes are latched"
    if verified is None:
        return "applied; not independently verified (" + str((receipt.get("postread") or {}).get("note", "no read")) + ")"
    if skipped:
        return ("applied; partially verified: the checked part matches, not independently checked: "
                + ", ".join(skipped))
    return "applied; verified by an independent read"


# ------------------------------------------------------------------ the writer

class GuardedWriter:
    """Executes registry write operations through a ``MidiBridge`` (or anything with read/write)."""

    def __init__(self, bridge: Any, *, workspace: Path | str | None = None, latch_path: Path | str | None = None,
                 log_path: Path | str | None = None, predicates: registry.Predicates | None = None,
                 expected_source_sha256: str | None = None, clock: Callable[[], str] | None = None):
        root = Path(workspace) if workspace else Path(__file__).resolve().parents[1]
        self._bridge = bridge
        self._latch_path = Path(latch_path) if latch_path else root / "state" / "write-latch.json"
        self._log_path = Path(log_path) if log_path else root / "state" / "write-log.jsonl"
        self._predicates = predicates
        self._source_shas = (frozenset({expected_source_sha256}) if expected_source_sha256
                             else write_rules.accepted_source_hashes())
        self._clock = clock or _now
        self._lock = threading.Lock()
        self.on_receipt: Callable[[dict], None] | None = None     # the server's keep_safe.Keeper; nothing in tests and scripts
        self.by: str | None = None              # "owner" when a button of the settings window writes
        self._memory_latch: dict | None = None  # fail-closed copy when the latch file cannot be written

    @property
    def bridge(self) -> Any:
        """The bridge this writer sends through (reads for callers that compose several writes)."""
        return self._bridge

    @property
    def predicates(self) -> registry.Predicates | None:
        return self._predicates

    @property
    def state_dir(self) -> Path:
        """Directory of the latch and log files (``state/`` of the workspace)."""
        return self._latch_path.parent

    @contextlib.contextmanager
    def mutation(self, wait_s: float | None = None):
        """The shared mutation lock (see ``mutation_lock``); re-entrant, raises ``MutationBusy``. Also holds the
        bridge's MIDI port open (``MidiBridge.hold``, when the bridge has one) so that no idle release falls between
        the steps of a guarded operation, and the screen on (a locked Windows makes FL very slow)."""
        with mutation_lock(self.state_dir, wait_s), registry.owner_decision():
            hold = getattr(self._bridge, "hold", None)
            with (hold() if callable(hold) else contextlib.nullcontext()), (
                    screen.awake() if _HELD["depth"] == 1 else contextlib.nullcontext()):
                if _HELD["depth"] == 1:
                    self._recover()
                yield

    @property
    def _pending_path(self) -> Path:
        return self.state_dir / PENDING_FILE_NAME

    def _recover(self) -> None:
        """A mark that is still there while nobody holds the lock: the program was ended between a send and its receipt, so
        FL may hold a change that no receipt tells about. That is a doubt like any other."""
        if self._memory_latch is not None:       # this doubt is known here; the mark tells other processes
            return
        try:
            left = json.loads(self._pending_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):  # none, or cut off before anything was sent
            return
        except OSError:                          # there, but not readable: a doubt too
            left = {"operation": None}
        if isinstance(left, dict):
            with self._lock:
                self._latch_now({**left, "outcome": UNKNOWN, "verified": None},
                                "the server was ended while it waited for FL's answer: the write may or may not have reached FL")
        self._unmark()

    def _unmark(self) -> None:
        if self._memory_latch is not None:       # the latch could not be saved: the mark has to stay for other processes
            return
        try:
            self._pending_path.unlink(missing_ok=True)
        except OSError:                          # held by another program for a moment: empty counts as none
            with contextlib.suppress(OSError):
                self._pending_path.write_text("", encoding="utf-8")

    def record(self, receipt: dict) -> dict:
        """Append a receipt of an operation that is not a bridge write (e.g. a project open) to the write log."""
        with self._lock:
            error = self._append(receipt)
            if error:
                receipt["log_error"] = error
            return receipt

    # -------------------------------------------------------------- latch
    def latch(self) -> dict | None:
        """The active latch (from the file, so another instance's latch counts) or None."""
        if self._latch_path.exists():
            try:
                data = json.loads(self._latch_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("latch_id"), str):
                    return data
            except (OSError, ValueError):
                pass
            return {"latch_id": None, "corrupt": True,
                    "reason": f"{self._latch_path.name} exists but cannot be read; remove it by hand after inspection"}
        return self._memory_latch

    def _set_latch(self, receipt: dict, reason: str) -> dict:
        active = self.latch()
        if active is not None and active.get("latch_id") is not None:
            # A later doubt must not hide the first one: its id and receipt stay, the new reason is added.
            latch = dict(active, further=list(active.get("further", [])) + [
                {"time": self._clock(), "reason": reason, "operation": receipt.get("operation"),
                 "outcome": receipt.get("outcome")}])
        else:
            latch = {"latch_id": uuid.uuid4().hex, "created_at": self._clock(), "reason": reason,
                     "operation": receipt.get("operation"), "command": receipt.get("command"),
                     "outcome": receipt.get("outcome"), "verified": receipt.get("verified"), "receipt": receipt}
        try:
            self._latch_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self._latch_path.with_suffix(".tmp")
            temp.write_text(json.dumps(latch, ensure_ascii=True, indent=1, default=str), encoding="utf-8")
            os.replace(temp, self._latch_path)
        except OSError as exc:
            self._memory_latch = latch
            receipt["latch_error"] = f"{type(exc).__name__}: {exc}; writes stay refused in this process"
        return latch

    def ack(self, latch_id: object) -> dict:
        """Clear the latch. Needs its exact id (shown in the receipt that caused it)."""
        try:
            with self.mutation(), self._lock:
                if registry.owner_off("fl.write.ack"):
                    return {"ok": False, "code": "NO_ROUTE", "unmet": [registry.TURNED_OFF],
                            "message": "the owner paused the assistant; the latch stays"}
                return self._ack(latch_id)
        except MutationBusy as exc:
            return {"ok": False, "code": "BUSY", "message": str(exc)}

    def _ack(self, latch_id: object) -> dict:
        latch = self.latch()
        if latch is None:
            return {"ok": False, "code": "NO_LATCH", "message": "no latch is active"}
        if latch.get("latch_id") is None:
            return {"ok": False, "code": "LATCH_UNREADABLE", "message": latch["reason"]}
        if latch_id != latch["latch_id"]:
            return {"ok": False, "code": "LATCH_ID_MISMATCH", "message": "latch_id does not match the active latch"}
        try:
            self._latch_path.unlink(missing_ok=True)
        except OSError as exc:
            return {"ok": False, "code": "LATCH_NOT_CLEARED", "message": f"{type(exc).__name__}: {exc}"}
        self._memory_latch = None
        self._unmark()
        self._append({"kind": "ack", "time": self._clock(), "latch_id": latch_id,
                      "cleared_operation": latch.get("operation")})
        return {"ok": True, "cleared": latch_id, "operation": latch.get("operation")}

    def latch_now(self, receipt: dict, reason: str) -> dict:
        """Latch after the caller found a doubt the writer could not see (e.g. a saved file that differs).

        Takes the mutation lock when it can; a busy lock never prevents a latch (latching only removes risk)."""
        try:
            with self.mutation(), self._lock:
                return self._latch_now(receipt, reason)
        except MutationBusy:
            with self._lock:
                return self._latch_now(receipt, reason + " (the mutation lock was busy)")

    def _latch_now(self, receipt: dict, reason: str) -> dict:
        latch = self._set_latch(receipt, reason)
        self._append({"kind": "latch", "time": self._clock(), "latch_id": latch["latch_id"], "reason": reason,
                      "operation": receipt.get("operation")})
        return latch

    # -------------------------------------------------------------- log
    def _append(self, line: dict) -> str | None:
        """Append one JSON line; return an error text instead of raising."""
        if self.by:
            line = {**line, "by": self.by}
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._log_path, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(line, ensure_ascii=True, default=str) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            return f"{type(exc).__name__}: {exc}"
        return None

    def _log_writable(self) -> bool:
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._log_path, "a", encoding="utf-8"):
                return True
        except OSError:
            return False

    # -------------------------------------------------------------- shared steps
    def _resolve_operation(self, name: object) -> registry.Operation | None:
        if not isinstance(name, str):
            return None
        full = name if name.startswith(write_rules.PREFIX) else write_rules.PREFIX + name
        return next((op for op in registry.operations() if op.name == full), None)

    def _preread(self, session: str) -> tuple[dict | None, tuple[str, str] | None]:
        """Ping and compare with the caller's session and the catalogue's bridge source hash."""
        try:
            answer = self._bridge.read("ping")
        except midi.BridgeError as exc:
            return None, ("PREREAD_FAILED", f"{exc.code}: {exc.message}")
        ping = answer["result"] if isinstance(answer.get("result"), dict) else {}
        live = answer.get("session", {})
        pre = {"session_fingerprint": live.get("session_fingerprint"),
               "bridge_source_sha256": live.get("bridge_source_sha256"),
               "verified_writes_enabled": ping.get("verified_writes_enabled"),
               "write_mode_origin": ping.get("write_mode_origin"), "fl_version": live.get("fl_version")}
        if pre["session_fingerprint"] != session:
            return pre, ("SESSION_CHANGED", "the live session differs from the one the caller observed "
                                            "(or the bridge reports none); read the state again")
        if pre["bridge_source_sha256"] not in self._source_shas:
            return pre, ("BRIDGE_SOURCE_MISMATCH", "the running bridge script is not the one the write contracts were "
                                                   "extracted from (if FL still runs an older installed copy, "
                                                   "install the current script and restart FL, see "
                                                   "docs/BRIDGE-INSTALL.md); nothing was sent")
        return pre, None

    def _verify(self, operation: registry.Operation, args: dict, before: dict | None,
                result: dict, session: str | None = None, baseline: Any = None) -> tuple[bool | None, dict]:
        """Independent post-read: (verified, details). None means no derivable independent read."""
        rule = operation.verify
        if rule is None:
            return None, {"note": operation.rules.get("verify_null_reason", "no independent read")}
        try:
            read_args = _read_args(rule["read"], args)
        except KeyError as exc:
            return False, {"note": f"post-read arguments incomplete: {exc}"}
        answer, bad = self._bound_read(rule["read"]["command"], read_args, session)
        if bad:
            code, message = bad
            return False, {"code": "POSTREAD_FAILED" if code == "READ_FAILED" else f"POSTREAD_{code}",
                           "note": message}
        checks = run_checks(rule, answer["result"], args, before, baseline)
        details: dict[str, Any] = {**_read_made(answer, rule["read"]["command"], read_args), "checks": checks}
        skipped = ([name for name in rule.get("unchecked", []) if name in args] + list(rule.get("unchecked_always", []))
                   + [item["partial"] for item in checks if item.get("partial")])
        if skipped:
            details["not_independently_checked"] = skipped
        if not checks:
            details["note"] = "no check applies to the supplied arguments"
            return None, details
        if all(item["ok"] or item.get("indeterminate") for item in checks) and any(item.get("indeterminate") for item in checks):
            details["note"] = "the read cannot prove the change (the rows involved look the same); not verified"
            return None, details
        return all(item["ok"] for item in checks), details

    def _bound_read(self, command: str, read_args: dict, session: str) -> tuple[dict | None, tuple[str, str] | None]:
        """One read whose envelope must come from the guarded session and an accepted bridge source.

        Returns (answer, None) or (None, (code, message)); never evidence from another session, even when the
        client re-handshook after an error.

        ``channels.get`` / ``playlist.get`` refused as an unknown command (older installed script) is read as
        ``channels.list`` / ``playlist.list``; no other failure falls back."""
        try:
            answer = self._bridge.read(command, read_args)
        except midi.BridgeError as exc:
            listing = {"channels.get": "channels.list", "playlist.get": "playlist.list"}.get(command)
            if (listing and exc.code == "BRIDGE_REJECTED"
                    and midi.unknown_command_refusal(exc.message, command)):
                answer, bad = self._bound_read(listing, {}, session)
                if answer is not None:   # the receipt must name the read that was really made
                    answer = dict(answer, read_fallback={"command": listing, "args": {}, "refused": command})
                return answer, bad
            return None, ("READ_FAILED", f"{exc.code}: {exc.message}")
        live = answer.get("session") if isinstance(answer, dict) else None
        live = live if isinstance(live, dict) else {}
        if live.get("session_fingerprint") != session:
            return None, ("SESSION_CHANGED", "the read came from a different session than the one the write is "
                                             "guarded with (or reports none)")
        if live.get("bridge_source_sha256") not in self._source_shas:
            return None, ("BRIDGE_SOURCE_MISMATCH", "the read came from a bridge script that is not the catalogued one")
        return answer, None

    def _before_check(self, operation: registry.Operation, args: dict, before: dict | None, session: str,
                      receipt: dict) -> tuple[str, str] | None:
        """Local pre-check: the caller's expectation against a fresh read. (code, message) to refuse, or None.

        Nothing has been sent when this refuses, so a merely stale expectation never latches."""
        spec, rule = operation.rules.get("before_checks"), operation.verify
        read = (spec or {}).get("read") or (rule or {}).get("read")   # its own read when nothing can be verified after
        if not spec or read is None:
            return None
        if not any((check.get("arg", key) in args) if check.get("from") == "arg" else (isinstance(before, dict) and key in before)
                   for key, check in spec["keys"].items()):
            return None   # nothing the caller supplied maps onto a field of the read: no read is spent
        try:
            read_args = _read_args(read, args)
        except KeyError as exc:
            return "PREREAD_FAILED", f"pre-check read arguments incomplete: {exc}"
        answer, bad = self._bound_read(read["command"], read_args, session)
        if bad:
            code, message = bad
            return (code, message) if code != "READ_FAILED" else ("PREREAD_FAILED", message)
        rows = before_mismatches(spec, answer["result"], args, before)
        receipt["before_check"] = {**_read_made(answer, read["command"], read_args), "checks": rows}
        unreadable = [row["key"] for row in rows if not row["readable"] and not row["ok"]]
        if unreadable:
            return "PREREAD_FAILED", f"the pre-check read does not report the field for: {', '.join(unreadable)}"
        wrong = [row for row in rows if not row["ok"]]
        if wrong:
            return "STALE_EXPECTATION", "; ".join(
                f"{row['key']}: expected {row['expected']!r}, FL reports {row['actual']!r}" for row in wrong)
        return None

    def _finish(self, receipt: dict) -> dict:
        """Latch when in doubt, log exactly once, return the receipt."""
        if receipt["outcome"] == UNKNOWN or (receipt["outcome"] == APPLIED and receipt.get("verified") is False):
            reason = ("outcome unknown: the write may or may not have reached FL" if receipt["outcome"] == UNKNOWN
                      else "applied, but the independent read disagrees with the request")
            receipt["latch_id"] = self._set_latch(receipt, reason)["latch_id"]
        receipt["ok"] = receipt["outcome"] == APPLIED and receipt.get("verified") is not False
        receipt["summary"] = _summary(receipt)
        error = self._append(receipt)
        if error:
            receipt["log_error"] = error
        if self.on_receipt is not None:
            try:
                self.on_receipt(receipt)
            except Exception:  # noqa: BLE001 - what follows a write never changes its outcome
                pass
        return receipt

    # -------------------------------------------------------------- write
    @staticmethod
    def _bridge_false_ignored(op: registry.Operation, args: dict, before: Any, result: dict,
                              receipt: dict) -> dict | None:
        """The operation's ``bridge_verified_ignored_when`` rule: the section when the bridge's hard-coded
        verified=false may be set aside because every listed proof holds, else None (the doubt stands and latches).
        The evaluated rows are recorded in ``receipt["bridge_verified_ignored"]`` either way."""
        rule = op.rules.get("bridge_verified_ignored_when")
        if not rule:
            return None
        code, rows = check_proof(rule, result, before if isinstance(before, dict) else None, args)
        receipt["bridge_verified_ignored"] = {"applies": code is None, "checks": rows}
        if code is not None:
            return None
        return {"requires": [row["key"] for row in rows], "unchecked": rule.get("unchecked", [])}

    def write(self, operation: str, args: dict, session_fingerprint: str | None,
              expected_before: dict | None = None, *, tool: str | None = None,
              allow_documented_for: str | None = None, min_evidence: str | None = None) -> dict:
        """Run one write operation once. Always returns a receipt; ``ok`` is True only for an applied,
        not-contradicted write. ``outcome`` is refused / applied / unknown. ``tool`` (the MCP tool name the
        call came through) makes the writer refuse an operation that another tool serves.

        ``allow_documented_for`` and ``min_evidence`` are for in-process callers only (fl_studio.composite,
        live trial scripts); no MCP tool exposes them. ``allow_documented_for`` lowers the evidence floor to
        ``documented`` for exactly one bridge command and only if it is in ``DOCUMENTED_ALLOWED``;
        ``min_evidence`` sets the floor explicitly. Default: ``EVIDENCE_FLOOR``."""
        op = self._resolve_operation(operation)
        receipt: dict[str, Any] = {
            "kind": "write", "time": self._clock(), "operation": getattr(op, "name", operation),
            "command": getattr(op, "command", None), "args": args,
            "guards": {"session_fingerprint": session_fingerprint, "expected_before": expected_before},
            "outcome": REFUSED, "verified": None, "latch_id": None}
        try:
            with self.mutation(), self._lock:
                state = {"sent": False, "marked": False}
                try:
                    self._attempt(op, receipt, args, session_fingerprint, expected_before, state, tool,
                                  allow_documented_for, min_evidence)
                except Exception as exc:  # noqa: BLE001 - a bug here must not hide a possible write
                    receipt.update(outcome=UNKNOWN if state["sent"] else REFUSED, code="WRITER_ERROR",
                                   message=f"{type(exc).__name__}: {exc}")
                done = self._finish(receipt)
                if state["marked"]:
                    self._unmark()
                return done
        except MutationBusy as exc:
            receipt.update(outcome=REFUSED, code="BUSY", message=f"another mutation is in progress: {exc}")
            with self._lock:
                return self._finish(receipt)

    def _attempt(self, op: registry.Operation | None, receipt: dict, args: Any, session: Any,
                 before: Any, state: dict, tool: str | None, allow_documented_for: str | None = None,
                 min_evidence: str | None = None) -> None:
        def refuse(code: str, message: str, **extra: Any) -> None:
            receipt.update(outcome=REFUSED, code=code, message=message, **extra)

        if op is None or op.command not in midi.WRITE_COMMANDS or not op.name.startswith(write_rules.PREFIX):
            near = nearest_operations(receipt["operation"], tool)
            return refuse("UNKNOWN_OPERATION", f"unknown write operation {receipt['operation']!r}"
                          + (f"; nearest: {', '.join(near)}" if near else ""), **({"nearest": near} if near else {}))
        owner = (op.rules or {}).get("only_through")       # a command whose arguments only its composite may choose
        if owner and tool != owner:
            return refuse("USE_COMPOSITE", f"{op.name} runs only as a part of fl_set {owner}; call that instead")
        if tool is not None and op.tool != tool and tool != owner:
            return refuse("WRONG_TOOL", f"{op.name} is served by the tool {op.tool}, not {tool}", correct_tool=op.tool)
        latch = self.latch()
        if latch is not None:
            return refuse("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the "
                          "latch with fl_write_ack", latch_id=latch.get("latch_id"))
        if op.name == WRITE_MODE_OPERATION:
            return refuse("USE_SET_WRITE_MODE", "write mode is changed only by fl_write_mode")
        floor = EVIDENCE_FLOOR
        if min_evidence is not None:
            if min_evidence not in registry.EVIDENCE_ORDER:
                return refuse("INVALID_ARGUMENT", f"min_evidence: unknown evidence level {min_evidence!r}")
            floor = min_evidence
        if allow_documented_for is not None:
            if allow_documented_for not in DOCUMENTED_ALLOWED or allow_documented_for != op.command:
                return refuse("DOCUMENTED_NOT_ALLOWED", f"documented evidence may be used only for "
                              f"{sorted(DOCUMENTED_ALLOWED)} and only for that command, not for {op.command!r}")
            floor = "documented"
        if floor != EVIDENCE_FLOOR:
            receipt["evidence_floor"] = floor
        try:
            route = registry.select_route(op.name, min_evidence=floor, predicates=self._predicates)
        except registry.NoRoute as exc:
            code = "EVIDENCE_TOO_LOW" if any(item.startswith("evidence:") for item in exc.unmet) else "NO_ROUTE"
            use = INSTEAD.get(op.command) if code == "EVIDENCE_TOO_LOW" else None
            return refuse(code, str(exc) + (f". FL does not do this by itself; use {use}, which does the same" if use else ""), unmet=exc.unmet,
                          **({"use_instead": use} if use else {}))
        receipt["evidence"] = route.evidence
        before = _unsigned_colours(op, before)
        problem = _args_problem(op, args) or _guard_problem(op, args, session, before)
        if problem:
            return refuse(problem[0], f"{problem[1]}: {problem[2]}", path=problem[1])
        if not self._log_writable():
            return refuse("LOG_UNWRITABLE", f"cannot append to {self._log_path.name}; nothing is sent without a receipt")
        pre, bad = self._preread(session)
        receipt["preread"] = pre
        if bad:
            return refuse(*bad)
        if pre["verified_writes_enabled"] is not True:
            return refuse("WRITE_MODE_OFF", "write mode is off; enable it with fl_write_mode")
        send = dict(args, session_fingerprint=session)
        if op.rules.get("expected_before") is not None:
            send["expected_before"] = before["value"] if op.rules.get("bare_expected_before") else before
        stale = self._before_check(op, args, before, session, receipt)  # nothing is sent when this refuses
        if stale:
            return refuse(stale[0], stale[1])
        baseline = None
        if (op.verify or {}).get("baseline"):   # the verify read, taken once BEFORE the send, is the reference
            try:
                base_args = _read_args(op.verify["read"], args)
            except KeyError as exc:
                return refuse("PREREAD_FAILED", f"baseline read arguments incomplete: {exc}")
            answer, bad = self._bound_read(op.verify["read"]["command"], base_args, session)
            if bad:
                return refuse("PREREAD_FAILED" if bad[0] == "READ_FAILED" else bad[0], bad[1])
            baseline = answer["result"]
            receipt["baseline_read"] = {"read": op.verify["read"]["command"], "taken": True}
        try:
            self._pending_path.parent.mkdir(parents=True, exist_ok=True)
            self._pending_path.write_text(json.dumps({"operation": op.name, "command": op.command, "args": args, "time": receipt["time"]},
                                                     default=str), encoding="utf-8")
        except OSError as exc:
            return refuse("LOG_UNWRITABLE", f"cannot write {PENDING_FILE_NAME} ({type(exc).__name__}); nothing is sent without a mark")
        state["sent"] = state["marked"] = True
        try:
            answer = self._bridge.write(op.command, send)
        except midi.BridgeError as exc:
            state["sent"] = exc.outcome != REFUSED
            receipt.update(outcome=exc.outcome if exc.outcome in (REFUSED, UNKNOWN) else UNKNOWN, code=exc.code,
                           message=exc.message, proof=exc.details.get("proof"),
                           bridge_error={key: value for key, value in exc.details.items() if key != "proof"})
            return
        result = answer["result"]
        receipt["bridge_result"] = result
        if not isinstance(result, dict):
            return receipt.update(outcome=UNKNOWN, code="MALFORMED_RESULT", message="the bridge result is not an object")
        want = op.rules.get("result_outcome_must_be")
        if want and result.get("outcome") != want:
            return receipt.update(outcome=UNKNOWN, code="OUTCOME_NOT_VERIFIED",
                                  message=f"the bridge reports outcome {result.get('outcome')!r}, not {want!r}")
        proof_rule = op.rules.get("proof")
        if proof_rule:
            code, rows = check_proof(proof_rule, result, before)
            receipt["execution_proof"] = {"ok": code is None, "checks": rows}
            if code:
                bad_rows = [row["key"] for row in rows if not row["ok"]]
                return receipt.update(outcome=UNKNOWN, code=code, message=(
                    "the bridge answered ok but its execution proof is " +
                    ("incomplete" if code == "PROOF_MISSING" else "contradicting") +
                    f" ({', '.join(bad_rows)}); the write may have hit another target"))
        receipt.update(outcome=APPLIED, bridge_verified=result.get("verified"))
        verified, details = self._verify(op, args, before, result, session, baseline)
        receipt["postread"] = details
        if result.get("verified") is False:
            ignored = self._bridge_false_ignored(op, args, before, result, receipt)
            if ignored is not None:
                details["note"] = ("the bridge reports verified=false because it cannot read what it wrote; its own "
                                   "proofs hold (" + ", ".join(ignored["requires"]) + ")")
                details["not_independently_checked"] = list(ignored["unchecked"])
            else:
                verified = False
                details.setdefault("note", "the bridge's own readback reports verified=false")
        receipt["verified"] = verified
        receipt["verified_complete"] = (False if details.get("not_independently_checked")
                                        else None if verified is None else verified is True)

    # -------------------------------------------------------------- write mode
    def set_write_mode(self, enabled: object, session_fingerprint: str | None) -> dict:
        """Switch the bridge's global write mode; confirmed by a second ping, not by the command echo.

        Enabling needs the observed session (it is refused while the latch is set); disabling is always
        allowed because it only removes risk. Never called by ``write``.
        """
        op = self._resolve_operation(WRITE_MODE_OPERATION)
        receipt: dict[str, Any] = {
            "kind": "write_mode", "time": self._clock(), "operation": op.name, "command": op.command,
            "args": {"enabled": enabled}, "guards": {"session_fingerprint": session_fingerprint,
                                                     "expected_before": None},
            "outcome": REFUSED, "verified": None, "latch_id": None}
        try:
            with self.mutation(), self._lock:
                state = {"sent": False}
                try:
                    self._attempt_mode(op, receipt, enabled, session_fingerprint, state)
                except Exception as exc:  # noqa: BLE001
                    receipt.update(outcome=UNKNOWN if state["sent"] else REFUSED, code="WRITER_ERROR",
                                   message=f"{type(exc).__name__}: {exc}")
                return self._finish(receipt)
        except MutationBusy as exc:
            receipt.update(outcome=REFUSED, code="BUSY", message=f"another mutation is in progress: {exc}")
            with self._lock:
                return self._finish(receipt)

    def _attempt_mode(self, op: registry.Operation, receipt: dict, enabled: Any, session: Any, state: dict) -> None:
        def refuse(code: str, message: str, **extra: Any) -> None:
            receipt.update(outcome=REFUSED, code=code, message=message, **extra)

        if not isinstance(enabled, bool):
            return refuse("INVALID_ARGUMENT", "args.enabled: must be a boolean")
        latch = self.latch()
        if latch is not None and enabled:
            return refuse("WRITES_LATCHED", "writes are latched; clear the latch with fl_write_ack before enabling "
                          "write mode", latch_id=latch.get("latch_id"))
        try:
            route = registry.select_route(op.name, min_evidence=EVIDENCE_FLOOR, predicates=self._predicates,
                                          ask_owner=enabled)      # switching off only removes risk, also while paused
        except registry.NoRoute as exc:
            return refuse("NO_ROUTE", str(exc), unmet=exc.unmet)
        receipt["evidence"] = route.evidence
        problem = _guard_problem(op, {}, session, None)
        if problem:
            return refuse(problem[0], f"{problem[1]}: {problem[2]}", path=problem[1])
        if not self._log_writable():
            return refuse("LOG_UNWRITABLE", f"cannot append to {self._log_path.name}; nothing is sent without a receipt")
        pre, bad = self._preread(session)
        receipt["preread"] = pre
        if bad:
            return refuse(*bad)
        state["sent"] = True
        try:
            # confirm_user_present is a required bridge argument; nothing at the bridge verifies a human.
            # It is true only when enabling; the caller is the dedicated fl_write_mode tool.
            answer = self._bridge.write(op.command, {"enabled": enabled, "confirm_user_present": enabled,
                                                     "session_fingerprint": session})
        except midi.BridgeError as exc:
            state["sent"] = exc.outcome != REFUSED
            receipt.update(outcome=exc.outcome if exc.outcome in (REFUSED, UNKNOWN) else UNKNOWN, code=exc.code,
                           message=exc.message, proof=exc.details.get("proof"),
                           bridge_error={key: value for key, value in exc.details.items() if key != "proof"})
            return
        receipt.update(outcome=APPLIED, bridge_result=answer["result"])
        verified, details = self._verify(op, {"enabled": enabled}, None, answer["result"], session)
        receipt["postread"], receipt["verified"] = details, verified
