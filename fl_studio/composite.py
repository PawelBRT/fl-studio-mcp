"""Composite writes: several guarded writes behind one ``fl_set`` operation name.

``channel.solo_safe``: FL's raw ``channels.soloChannel`` mutes the other channels, and un-soloing does not give
them back their earlier mute state (live finding 2026-11-14). The composite
  * on solo ON reads every channel's mute/solo state, stores it in ``state/solo-memory.json`` (keyed by the
    session fingerprint), then performs the raw solo;
  * on solo OFF performs the raw un-solo, restores each channel whose mute state differs from the stored one with
    ``channel.mix`` writes (guards from fresh reads), verifies the final state equals the stored state and only
    then deletes the memory entry. Without memory for the session it refuses (``NO_SOLO_MEMORY``).
The whole composite runs inside the writer's shared mutation lock (refusal ``BUSY`` when it is taken).
Every raw write goes through ``GuardedWriter`` (latch, guards, receipts). The raw ``channel.set_solo`` is
``documented`` evidence; only this module lowers the floor for that one command (``allow_documented_for``), no MCP
tool can. Any doubt after the first write latches all writes.

``automation.record`` (section at the end of this module) is the second composite: the proven live order for
recording automation values as one guarded operation.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from . import argspec, registry
from .providers import midi
from .write import MutationBusy

OPERATION = "fl.composite.channel.solo_safe"
OPERATION_SHORT = "channel.solo_safe"
SOLO_COMMAND = "channel.set_solo"  # the one command whose documented evidence this module may use
MEMORY_NAME = "solo-memory.json"


def _result(ok: bool, outcome: str, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": OPERATION, "outcome": outcome, **extra}


def _refused(code: str, message: str, **extra: Any) -> dict:
    return _result(False, "refused", code=code, message=message, **extra)


# ------------------------------------------------------------------ memory file

def _memory_path(writer: Any, override: Path | str | None) -> Path:
    return Path(override) if override else writer.state_dir / MEMORY_NAME


def _load_memory(path: Path) -> dict:
    """The memory document; a missing file is empty, an unreadable one raises ValueError (fail closed)."""
    if not path.exists():
        return {"version": 1, "entries": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path.name} cannot be read: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        raise ValueError(f"{path.name} has an unexpected shape")
    return data


def _save_memory(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def _states(rows: list[dict]) -> dict[str, dict]:
    """Channel index -> {muted, solo} as plain bools (FL reports some flags as 0/1)."""
    return {str(row["index"]): {"muted": bool(row.get("muted")), "solo": bool(row.get("solo"))}
            for row in rows if isinstance(row, dict) and isinstance(row.get("index"), int)}


def _fingerprints(rows: list[dict]) -> dict[str, str]:
    """Channel index -> identity digest (name, type, colour, plug-in, routing; not mute or solo)."""
    return {str(row["index"]): row.get("channel_fingerprint") for row in rows
            if isinstance(row, dict) and isinstance(row.get("index"), int)}


# ------------------------------------------------------------------ the composite

class _Failure(Exception):
    def __init__(self, result: dict):
        self.result = result


def _read_channels(bridge: Any, session: str) -> tuple[list[dict], str | None]:
    """(channel rows, session fingerprint the bridge reported); raises _Failure on a read error."""
    try:
        answer = bridge.read("channels.list", {})
    except midi.BridgeError as exc:
        raise _Failure(_refused("PREREAD_FAILED", f"{exc.code}: {exc.message}", bridge_outcome=exc.outcome))
    rows = answer["result"].get("channels") if isinstance(answer.get("result"), dict) else None
    if not isinstance(rows, list):
        raise _Failure(_refused("PREREAD_FAILED", "channels.list returned no channel list"))
    live = (answer.get("session") or {}).get("session_fingerprint")
    if live != session:
        raise _Failure(_refused("SESSION_CHANGED", "the live session differs from the one the caller observed "
                                                   "(or the bridge reports none); read the state again"))
    return rows, live


def channel_solo_safe(channel: Any, soloed: Any, session_fingerprint: Any, *, writer: Any, bridge: Any = None,
                      memory_path: Path | str | None = None) -> dict:
    """Solo or un-solo one channel and keep every channel's mute state. Returns a composite result with the
    receipts of each raw write in ``steps``; ``ok`` only when the final state was verified."""
    if isinstance(channel, bool) or not isinstance(channel, int) or channel < 0:
        return _refused("INVALID_ARGUMENT", "args.channel: must be a non-negative integer")
    if not isinstance(soloed, bool):
        return _refused("INVALID_ARGUMENT", "args.soloed: must be a boolean")
    if not isinstance(session_fingerprint, str) or not session_fingerprint:
        return _refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    try:
        with writer.mutation():   # the whole composite, reads and raw writes included, is one critical section
            return _run(channel, soloed, session_fingerprint, writer, bridge, memory_path)
    except MutationBusy as exc:
        return _refused("BUSY", f"another mutation is in progress: {exc}")


def _run(channel: int, soloed: bool, session_fingerprint: str, writer: Any, bridge: Any,
         memory_path: Path | str | None) -> dict:
    latch = writer.latch()
    if latch is not None:
        return _refused("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the "
                        "latch with fl_write_ack", latch_id=latch.get("latch_id"))
    bridge = bridge or writer.bridge
    path = _memory_path(writer, memory_path)
    steps: list[dict] = []
    try:
        if soloed:
            return _solo_on(channel, session_fingerprint, writer, bridge, path, steps)
        return _solo_off(channel, session_fingerprint, writer, bridge, path, steps)
    except _Failure as failure:
        failure.result.setdefault("steps", steps)
        return failure.result


def _raw_solo(writer: Any, channel: int, flag: bool, session: str, row: dict) -> dict:
    return writer.write(
        "channel.solo", {"channel": channel, "index_scope": "global", "soloed": flag}, session,
        {"channel_fingerprint": row["channel_fingerprint"], "soloed": bool(row.get("solo"))},
        tool="fl_set", allow_documented_for=SOLO_COMMAND)


def _row(rows: list[dict], channel: int) -> dict | None:
    return next((r for r in rows if isinstance(r, dict) and r.get("index") == channel), None)


def _solo_on(channel: int, session: str, writer: Any, bridge: Any, path: Path, steps: list[dict]) -> dict:
    rows, _ = _read_channels(bridge, session)
    target = _row(rows, channel)
    if target is None or not isinstance(target.get("channel_fingerprint"), str):
        return _refused("CHANNEL_NOT_FOUND", f"channel {channel} is not in the channel rack")
    try:
        memory = _load_memory(path)
    except ValueError as exc:
        return _refused("MEMORY_UNREADABLE", str(exc))
    if session in memory["entries"]:
        return _refused("SOLO_ALREADY_ACTIVE", "a solo is already remembered for this session; un-solo first "
                        "(soloed=false) so the stored mute states are not overwritten")
    memory["entries"][session] = {"channel": channel, "states": _states(rows), "fingerprints": _fingerprints(rows)}
    try:
        _save_memory(path, memory)
    except OSError as exc:
        return _refused("MEMORY_WRITE_FAILED", f"{type(exc).__name__}: {exc}; nothing was sent")
    receipt = _raw_solo(writer, channel, True, session, target)
    steps.append(receipt)
    if receipt["outcome"] == "refused":  # nothing changed: nothing to remember
        memory["entries"].pop(session, None)
        try:
            _save_memory(path, memory)
        except OSError:
            pass  # a stale entry is only refused later (SOLO_ALREADY_ACTIVE) and removable by hand
    # applied or unknown: the memory stays; the writer has latched when in doubt
    return _result(bool(receipt.get("ok")), receipt["outcome"], verified=receipt.get("verified"), steps=steps,
                   **({"code": receipt["code"], "message": receipt.get("message")} if receipt.get("code") else {}),
                   **({"latch_id": receipt["latch_id"]} if receipt.get("latch_id") else {}),
                   remembered_channels=len(memory["entries"].get(session, {}).get("states", {})))


def _fail_after_change(writer: Any, steps: list[dict], code: str, message: str, **extra: Any) -> dict:
    """The raw un-solo changed FL but the restore did not finish or verify: latch, keep the memory."""
    result = _result(False, "unknown", code=code, message=message, verified=False, steps=steps, **extra)
    latch = writer.latch_now(result, message)
    result["latch_id"] = latch["latch_id"]
    return result


def _solo_off(channel: int, session: str, writer: Any, bridge: Any, path: Path, steps: list[dict]) -> dict:
    try:
        memory = _load_memory(path)
    except ValueError as exc:
        return _refused("MEMORY_UNREADABLE", str(exc))
    entry = memory["entries"].get(session)
    if not isinstance(entry, dict) or not isinstance(entry.get("states"), dict):
        return _refused("NO_SOLO_MEMORY", "no solo was remembered for this session (it was not started with "
                        "channel.solo_safe, or the project was reloaded); nothing was changed")
    stored = entry["states"]
    if entry.get("channel") != channel:
        return _refused("SOLO_CHANNEL_MISMATCH", f"the remembered solo is of channel {entry.get('channel')}, not "
                        f"{channel}; nothing was sent")
    rows, _ = _read_channels(bridge, session)
    target = _row(rows, channel)
    if target is None or not isinstance(target.get("channel_fingerprint"), str):
        return _refused("CHANNEL_NOT_FOUND", f"channel {channel} is not in the channel rack")
    known, now = entry.get("fingerprints"), _fingerprints(rows)
    if not isinstance(known, dict):
        return _refused("NO_SOLO_MEMORY", "the remembered solo has no channel identities, so the stored mute states "
                        "cannot be matched safely; nothing was sent")
    if known != now:   # the states are stored by index: a moved channel would get another's
        return _refused("CHANNELS_CHANGED", "channels were added, removed, moved or changed since the solo; the stored "
                        "mute states no longer match by position. Nothing was sent: put the channel rack back (undo) "
                        "and repeat, or set the mute states by hand",
                        changed_channels=sorted(key for key in set(known) | set(now) if known.get(key) != now.get(key)))
    receipt = _raw_solo(writer, channel, False, session, target)
    steps.append(receipt)
    if receipt["outcome"] != "applied" or receipt.get("verified") is False:
        # refused: still soloed, memory kept for a retry; unknown / contradicted: the writer latched
        return _result(False, receipt["outcome"], verified=receipt.get("verified"), steps=steps,
                       code=receipt.get("code"), message=receipt.get("message"),
                       **({"latch_id": receipt["latch_id"]} if receipt.get("latch_id") else {}))

    restored: list[int] = []
    try:
        rows, _fp = _read_channels(bridge, session)
        if _fingerprints(rows) != known:
            return _fail_after_change(writer, steps, "CHANNELS_CHANGED", "the channel rack changed during the restore")
        for row in sorted(rows, key=lambda r: r.get("index", -1)):
            index, want = row.get("index"), stored.get(str(row.get("index")))
            if want is None or bool(row.get("muted")) == want["muted"]:
                continue
            fresh_rows, _fp = _read_channels(bridge, session)  # the guard comes from a fresh read
            if _fingerprints(fresh_rows) != known:   # a moved channel would get another channel's mute state
                return _fail_after_change(writer, steps, "CHANNELS_CHANGED",
                                          "the channel rack changed during the restore", restored_channels=restored)
            fresh = _row(fresh_rows, index)
            if fresh is None or not isinstance(fresh.get("channel_fingerprint"), str):
                return _fail_after_change(writer, steps, "RESTORE_FAILED", f"channel {index} vanished while restoring")
            step = writer.write("channel.mix", {"channel": index, "index_scope": "global", "muted": want["muted"]},
                                session, {"channel_fingerprint": fresh["channel_fingerprint"],
                                          "muted": bool(fresh.get("muted"))}, tool="fl_set")
            steps.append(step)
            if not step.get("ok"):
                return _fail_after_change(writer, steps, "RESTORE_FAILED",
                                          f"restoring the mute state of channel {index} failed "
                                          f"({step.get('code') or step.get('outcome')})", failed_channel=index)
            restored.append(index)
        final_rows, _fp = _read_channels(bridge, session)
    except _Failure as failure:
        return _fail_after_change(writer, steps, "RESTORE_READ_FAILED",
                                  "the un-solo was applied but the state could not be read to restore or verify it",
                                  cause=failure.result.get("code"))
    if _fingerprints(final_rows) != known:
        return _fail_after_change(writer, steps, "CHANNELS_CHANGED", "the channel rack changed during the restore",
                                  restored_channels=restored)
    final = _states(final_rows)
    differing = sorted(key for key in set(stored) | set(final) if final.get(key) != stored.get(key))
    if differing:
        return _fail_after_change(writer, steps, "SOLO_STATE_MISMATCH",
                                  "the final mute/solo states differ from the stored ones",
                                  differing_channels=differing, restored_channels=restored)
    memory["entries"].pop(session, None)
    try:
        _save_memory(path, memory)
    except OSError as exc:
        return _result(True, "applied", verified=True, steps=steps, restored_channels=restored,
                       warning=f"restored and verified, but the memory entry could not be deleted: {exc}")
    return _result(True, "applied", verified=True, steps=steps, restored_channels=restored)


# ------------------------------------------------------------------ the fl_set entry point

def solo_safe_call(args: Any, session_fingerprint: Any, expected_before: Any, writer: Any) -> dict:
    """``fl_set("channel.solo_safe", args, session)``: validate like any operation, then run the composite."""
    try:
        registry.select_route(OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return _refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return _refused("INVALID_ARGUMENT", "args: must be an object")
    if expected_before is not None:
        return _refused("GUARD_FORBIDDEN", "expected_before: channel.solo_safe reads its own guards; pass none")
    spec = next(op.args for op in registry.operations() if op.name == OPERATION)
    violation = argspec.validate_args(args, spec)
    if violation:
        return _refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    return channel_solo_safe(args["channel"], args["soloed"], session_fingerprint, writer=writer)


# =====================================================================================================
# automation.record: the order that worked live as one guarded operation
# =====================================================================================================
#
# precount off -> play -> record on (while playing) -> for each value: pause, check playing+recording, raw
# ``automation.record_value`` -> record off -> stop -> precount restored. The whole run holds the writer's mutation lock.
# The raw command is ``documented`` evidence; this module alone may use it (``allow_documented_for``), and the writer
# sets aside the bridge's hard-coded ``verified: false`` only when the rule ``bridge_verified_ignored_when`` of
# ``write_rules.json`` holds (the bridge's own proofs). Otherwise the writer latches as for any doubtful write; the
# cleanup steps are then refused by that latch (rule 3 of AGENTS.md) and reported as pending.

AUTOMATION_OPERATION = "fl.composite.automation.record"
AUTOMATION_SHORT = "automation.record"
RECORD_COMMAND = "automation.record_value"  # the one command whose documented evidence this composite may use
MAX_VALUES = 16
MAX_WAIT_S = 10.0
MAX_TOTAL_WAIT_S = 60.0
CONTROL_TOLERANCE = 2e-3      # same as the bridge's own readback tolerance for the control
EXPECTED_TOLERANCE = 1e-4     # stale-expectation check, same as the bridge's
# property -> (key in the independent read ``mixer.track``, normalised by (x + 1) / 2 as the bridge does)
_CONTROL_READ = {"volume": ("volume", False), "pan": ("pan", True), "stereo_separation": ("stereo_sep", True)}
_STEP_KEYS = ("operation", "outcome", "verified", "ok", "code", "message", "latch_id", "summary")  # [3:] = optional
_FILE_NOTE = ("only a saved file shows the recorded events: save a new version and read events 223 (recorded points) "
              "and 216 (initial values) with fl_studio.flp.format.Project.automation_events "
              "")


def _auto(ok: bool, outcome: str, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": AUTOMATION_OPERATION, "outcome": outcome, **extra}


def _auto_refused(code: str, message: str, **extra: Any) -> dict:
    return _auto(False, "refused", code=code, message=message, **extra)


def _truthy(value: Any) -> bool:
    return bool(value) and value not in ("0", "false")


def _info(bridge: Any, session: str) -> dict:
    """project.info of the guarded session; raises _Failure when it cannot be read or the session differs."""
    try:
        answer = bridge.read("project.info", {})
    except midi.BridgeError as exc:
        raise _Failure(_auto_refused("PREREAD_FAILED", f"project.info: {exc.code}: {exc.message}",
                                     bridge_outcome=exc.outcome))
    result = answer.get("result")
    if not isinstance(result, dict):
        raise _Failure(_auto_refused("PREREAD_FAILED", "project.info returned no object"))
    if (answer.get("session") or {}).get("session_fingerprint") != session:
        raise _Failure(_auto_refused("SESSION_CHANGED", "the live session differs from the one the caller observed "
                                                        "(or the bridge reports none); read the state again"))
    return result


def _read_control(bridge: Any, session: str, index: int, prop: str) -> float | None:
    """The control's normalised value by an independent read (mixer.track); None when it cannot be read."""
    key, bipolar = _CONTROL_READ[prop]
    try:
        answer = bridge.read("mixer.track", {"track": index})
    except midi.BridgeError:
        return None
    if (answer.get("session") or {}).get("session_fingerprint") != session:
        return None
    raw = answer["result"].get(key) if isinstance(answer.get("result"), dict) else None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return (float(raw) + 1.0) / 2.0 if bipolar else float(raw)


def _step_row(name: str, receipt: dict) -> dict:
    row = {"step": name, "outcome": receipt.get("outcome"), "verified": receipt.get("verified"), "ok": receipt.get("ok"),
           **{key: receipt[key] for key in _STEP_KEYS[3:] if receipt.get(key) is not None}}
    for key in ("bridge_verified_ignored", "args"):
        if key in receipt:
            row[key] = receipt[key]
    return row


def _sent(receipt: dict) -> bool:
    """True when the write may have reached FL (anything but a refusal)."""
    return receipt.get("outcome") != "refused"


def automation_record(target_index: int, prop: str, values: list[dict], restore_initial: bool,
                      session_fingerprint: str, expected_value: float, *, writer: Any, bridge: Any = None,
                      sleep: Any = None, target_kind: str = "mixer") -> dict:
    """Record ``values`` as automation of one mixer control while FL plays. See the section comment above."""
    sleep = sleep or time.sleep
    try:
        with writer.mutation():   # reads, raw writes and the pauses between them are one critical section
            return _run_record(target_kind, target_index, prop, values, restore_initial, session_fingerprint,
                               expected_value, writer, bridge or writer.bridge, sleep)
    except MutationBusy as exc:
        return _auto_refused("BUSY", f"another mutation is in progress: {exc}")


def _run_record(kind: str, index: int, prop: str, values: list[dict], restore_initial: bool, session: str,
                expected: float, writer: Any, bridge: Any, sleep: Any) -> dict:
    latch = writer.latch()
    if latch is not None:
        return _auto_refused("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the "
                             "latch with fl_write_ack", latch_id=latch.get("latch_id"))
    try:
        info = _info(bridge, session)
    except _Failure as failure:
        return failure.result
    if _truthy(info.get("playing")) or _truthy(info.get("recording")):
        return _auto_refused("NOT_STOPPED", "FL is playing or recording; stop it first (the composite starts and "
                             "ends with a stopped, not recording transport)")
    if info.get("safe_to_edit") not in (True, 1):
        return _auto_refused("NOT_SAFE_TO_EDIT", f"FL does not report the project as safe to edit "
                             f"(safe_to_edit={info.get('safe_to_edit')!r})")
    initial = _read_control(bridge, session, index, prop)
    if initial is None:
        return _auto_refused("PREREAD_FAILED", f"the {prop} of mixer insert {index} cannot be read")
    if abs(initial - expected) > EXPECTED_TOLERANCE:
        return _auto_refused("STALE_EXPECTATION", f"expected_before.value {expected} differs from the live "
                             f"{prop} {initial}; nothing was sent")
    precount_before = _truthy(info.get("precount"))
    run = {"steps": [], "recorded": [], "turned": {"precount": False, "playing": False, "recording": False},
           "initial": initial, "undo_before": info.get("undo_history_count")}
    try:
        failure = _record_sequence(kind, index, prop, values, session, writer, bridge, sleep, precount_before, run)
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, the cleanup below must still run
        failure = {"code": "INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}"}
    cleanup = _cleanup(writer, bridge, session, run, precount_before)   # whatever happened above
    return _record_result(failure, cleanup, run, writer, bridge, session, index, prop, restore_initial)


def _transport(writer: Any, run: dict, name: str, operation: str, args: dict, session: str, before: dict | None) -> dict:
    receipt = writer.write(operation, args, session, before, tool="fl_transport")
    run["steps"].append(_step_row(name, receipt))
    return receipt


def _setup(writer: Any, run: dict, name: str, flag: str, operation: str, args: dict, session: str,
           before: dict) -> dict | None:
    receipt = _transport(writer, run, name, operation, args, session, before)
    if _sent(receipt):
        run["turned"][flag] = True  # may have reached FL: the cleanup looks at the live state
    if receipt.get("ok"):
        return None
    return {"code": "SETUP_FAILED", "step": name, "latch_id": receipt.get("latch_id"),
            "message": f"{name} did not succeed ({receipt.get('code') or receipt.get('outcome')})"}


def _record_sequence(kind: str, index: int, prop: str, values: list[dict], session: str, writer: Any, bridge: Any,
                     sleep: Any, precount_before: bool, run: dict) -> dict | None:
    """The setup, then one raw write per value. Returns None on success or {code, message, ...}."""
    if precount_before:
        failed = _setup(writer, run, "precount off", "precount", "transport.precount", {"enabled": False}, session,
                        {"enabled": True})
        if failed:
            return failed
    for name, flag, operation, args, before in (
            ("play", "playing", "transport.playing", {"playing": True}, {"playing": False}),
            ("record on", "recording", "transport.recording", {"recording": True}, {"recording": False})):
        failed = _setup(writer, run, name, flag, operation, args, session, before)
        if failed:
            return failed
    last = run["initial"]
    for number, item in enumerate(values):
        wait = item.get("wait_s", 0)
        if wait:
            sleep(wait)
        try:
            info = _info(bridge, session)
        except _Failure as exc:
            return {"code": exc.result.get("code", "PREREAD_FAILED"), "message": exc.result.get("message"),
                    "value_index": number}
        if not _truthy(info.get("playing")):
            return {"code": "PLAYBACK_ENDED", "value_index": number, "message": (
                f"FL is no longer playing (the song ended?): value {number} and the rest were not sent")}
        if not _truthy(info.get("recording")):
            return {"code": "RECORDING_OFF", "value_index": number, "message": (
                f"FL is no longer recording: value {number} and the rest were not sent")}
        live = _read_control(bridge, session, index, prop)
        failure = _record_one(kind, index, prop, number, item["value_normalized"], live if live is not None else last,
                              session, writer, bridge, run)
        if failure:
            return failure
        last = run["recorded"][-1]["control_value"]
    return None


def _record_one(kind: str, index: int, prop: str, number: int, value: float, before: float, session: str,
                writer: Any, bridge: Any, run: dict) -> dict | None:
    receipt = writer.write(RECORD_COMMAND, {"target_kind": kind, "target_index": index, "property": prop,
                                            "value_normalized": value}, session, {"value": before},
                           tool="fl_set", allow_documented_for=RECORD_COMMAND)
    run["steps"].append(_step_row(f"record value {number}", receipt))
    bad = {"value_index": number, "latch_id": receipt.get("latch_id")}
    if receipt["outcome"] == "refused":
        return {"code": "RECORD_REFUSED", "message": f"value {number} was refused ({receipt.get('code')}): "
                                                     f"{receipt.get('message')}; nothing was recorded for it", **bad}
    if receipt["outcome"] == "unknown":
        return {"code": "RECORD_UNKNOWN", "message": f"value {number}: the outcome is unknown; writes are latched", **bad}
    if not receipt.get("ok"):
        return {"code": "PROOFS_NOT_HELD", "message": (
            f"value {number}: the bridge's own proofs do not hold (see bridge_verified_ignored); writes are latched"),
            **bad}
    result = receipt["bridge_result"]
    control = _read_control(bridge, session, index, prop)
    entry = {"value_index": number, "requested": value, "control_before": before,
             "bridge_after_normalized": result.get("after_normalized"), "control_value": control,
             "control_verified": control is not None and abs(control - value) <= CONTROL_TOLERANCE,
             "song_position_before_ticks": result.get("song_position_before_ticks"),
             "song_position_after_ticks": result.get("song_position_after_ticks"),
             "bridge_control_value_verified": result.get("control_value_verified"),
             "bridge_capture_conditions_held": result.get("capture_conditions_held"),
             "event_id": result.get("event_id"), "undo_point_created": result.get("undo_point_created")}
    run["recorded"].append(entry)
    if not entry["control_verified"]:
        reason = f"value {number}: the independent read of the control ({control}) does not match {value}"
        latch = writer.latch_now(_auto(False, "unknown", code="CONTROL_MISMATCH", message=reason, verified=False),
                                 reason)
        return {"code": "CONTROL_MISMATCH", "message": reason + "; writes are latched", "value_index": number,
                "latch_id": latch["latch_id"]}
    return None


def _cleanup(writer: Any, bridge: Any, session: str, run: dict, precount_before: bool) -> dict:
    """Recording off, stop, precount restore: each runs whatever happened before and reports its own result.

    A latch left by a doubtful raw step makes the writer refuse these (WRITES_LATCHED); they are then pending."""
    def live() -> dict | None:
        try:
            return _info(bridge, session)
        except _Failure:
            return None

    def status(receipt: dict) -> dict:
        if receipt.get("ok"):
            return {"status": "done"}
        code = receipt.get("code") or receipt.get("outcome")
        return {"status": "pending_latch" if code == "WRITES_LATCHED" else "failed", "code": code,
                "message": receipt.get("message")}

    out: dict[str, dict] = {}
    info = live()
    if info is not None and not _truthy(info.get("recording")):
        out["recording_off"] = {"status": "skipped", "note": "recording is off"}
    elif info is not None or run["turned"]["recording"]:   # unreadable state: still try when we switched it on
        out["recording_off"] = status(_transport(
            writer, run, "record off", "transport.recording", {"recording": False}, session,
            {"recording": True} if info is not None else None))
    else:
        out["recording_off"] = {"status": "skipped", "note": "recording was never switched on"}
    info = live()
    if info is not None and not _truthy(info.get("playing")):
        out["stop"] = {"status": "skipped", "note": "not playing (the song ended or was stopped)"}
    elif info is not None or run["turned"]["playing"]:
        # the guard is only `playing`, never the moving song position
        out["stop"] = status(_transport(writer, run, "stop", "transport.stop", {"playing": False, "position": 0.0},
                                        session, {"playing": True} if info is not None else None))
    else:
        out["stop"] = {"status": "skipped", "note": "playback was never started"}
    if not precount_before:
        out["precount_restore"] = {"status": "skipped", "note": "the precount was already off before"}
    else:
        info = live()
        if info is not None and _truthy(info.get("precount")):
            out["precount_restore"] = {"status": "skipped", "note": "the precount is already on"}
        else:
            out["precount_restore"] = status(_transport(
                writer, run, "precount restore", "transport.precount", {"enabled": True}, session,
                {"enabled": False} if info is not None else None))
    return out


def _record_result(failure: dict | None, cleanup: dict, run: dict, writer: Any, bridge: Any, session: str, index: int,
                   prop: str, restore_initial: bool) -> dict:
    recorded = run["recorded"]
    try:
        final_info = _info(bridge, session)
    except _Failure:
        final_info = {}
    final_value = _read_control(bridge, session, index, prop)
    cleanup_ok = all(row["status"] in ("done", "skipped") for row in cleanup.values())
    latch = writer.latch()
    control_verified = all(item["control_verified"] for item in recorded) if recorded else None
    extra: dict[str, Any] = dict(
        verified=control_verified, control_verified=control_verified, automation_event_verified=None,
        verified_complete=False, automation_event_note=_FILE_NOTE, steps=run["steps"], recorded=recorded,
        recorded_count=len(recorded), cleanup=cleanup, cleanup_ok=cleanup_ok,
        final_state={key: final_info.get(key) for key in ("playing", "recording", "precount")} if final_info else None,
        control={"target": f"mixer insert {index} {prop}", "initial_value": run["initial"], "final_value": final_value},
        undo_history_count={"before": run["undo_before"], "after": final_info.get("undo_history_count")},
        project_now_contains=(f"an initial value ({run['initial']:.4f} normalised) and {len(recorded)} recorded "
                              f"event(s) for this control; {_FILE_NOTE}"),
        restore={"requested": restore_initial, "performed": False, "initial_value": run["initial"],
                 "current_value": final_value,
                 "note": ("the control value was NOT written back: writing it back while FL is not recording changes "
                          "the live value but not the recorded events, which stay in the project; use the mixer "
                          "write (fl_set mixer.volume / mixer.pan, expected_before from a fresh read) if the live "
                          "value should return to the initial one")})
    if latch is not None:
        extra["latch_id"] = latch.get("latch_id")
        if not cleanup_ok:
            extra["cleanup_note"] = ("a latch from a doubtful write blocks the cleanup writes: inspect FL with "
                                     "fl_state, clear the latch with fl_write_ack, then fl_transport set_recording "
                                     "false and stop (steps marked pending_latch)")
    if failure is None and cleanup_ok:
        return _auto(True, "applied", **extra)
    # "refused" means FL was not changed: only when no step of this run may have reached it
    outcome = "unknown" if latch is not None else (
        "applied" if recorded or any(_sent(row) for row in run["steps"]) else "refused")
    code = failure["code"] if failure else "CLEANUP_INCOMPLETE"
    message = failure["message"] if failure else "the values were recorded but a cleanup step did not complete"
    detail = {key: value for key, value in (failure or {}).items() if key not in ("code", "message", "latch_id")}
    return _auto(False, outcome, code=code, message=message, **detail, **extra)


def automation_record_call(args: Any, session_fingerprint: Any, expected_before: Any, writer: Any, *,
                           sleep: Any = None) -> dict:
    """``fl_set("automation.record", args, session, expected_before)``: validate, then run the composite."""
    try:
        registry.select_route(AUTOMATION_OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return _auto_refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return _auto_refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session_fingerprint, str) or not session_fingerprint:
        return _auto_refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    if (not isinstance(expected_before, dict) or set(expected_before) != {"value"}
            or isinstance(expected_before["value"], bool) or not isinstance(expected_before["value"], (int, float))
            or not 0.0 <= expected_before["value"] <= 1.0):
        return _auto_refused("GUARD_MISSING", "expected_before: must be {value: <the control's current normalised "
                                              "value, 0..1>}")
    spec = next(op.args for op in registry.operations() if op.name == AUTOMATION_OPERATION)
    violation = argspec.validate_args(args, spec)
    if violation:
        return _auto_refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    items, total = args["values"], 0.0
    for number, item in enumerate(items):
        path = f"values[{number}]"
        if not isinstance(item, dict) or set(item) - {"value_normalized", "wait_s"} or "value_normalized" not in item:
            return _auto_refused("INVALID_ARGUMENT", f"{path}: must be {{value_normalized, wait_s?}}", path=path)
        for key, low, high in (("value_normalized", 0.0, 1.0), ("wait_s", 0.0, MAX_WAIT_S)):
            value = item.get(key, 0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                return _auto_refused("INVALID_ARGUMENT", f"{path}.{key}: must be a number within {low}..{high}",
                                     path=f"{path}.{key}")
        total += item.get("wait_s", 0)
    if total > MAX_TOTAL_WAIT_S:
        return _auto_refused("INVALID_ARGUMENT", f"values: the waits add up to {total} s, the limit is "
                                                 f"{MAX_TOTAL_WAIT_S} s", path="values")
    return automation_record(args["target_index"], args["property"], items, args.get("restore_initial", True),
                             session_fingerprint, float(expected_before["value"]), writer=writer, sleep=sleep,
                             target_kind=args["target_kind"])


# =====================================================================================================
# notes.record: live Piano Roll note recording over the bridge's own MIDI pass-through port
# =====================================================================================================
#
# Live proof (FL 26.2.3, 27.12.2026): OnMidiMsg leaves ordinary MIDI unhandled, so Note On/Off sent on
# the bridge MIDI output land in the selected channel and record into the active pattern while FL plays
# in record mode (timing exact, velocity preserved). FL's "wait for input to start playing" makes the take
# start at tick 0 with the first note. Without it the notes landed about 12 bars late: in an empty pattern
# the reported song position stops at the pattern end while the recorder counts on, so it is no anchor.
# This composite holds one mutation lock, runs the note clock completely outside bridge calls, guarantees
# Note Off for every sent note even on error, and restores recording/transport/wait-for-input/precount/
# loop_mode in cleanup. Result is always verified=None; verify by saving a new version with
# fl_save_version and reading back with flp notes.

NOTES_OPERATION = "fl.composite.notes.record"
NOTES_SHORT = "notes.record"
MAX_RECORD_NOTES = 128
MAX_RECORD_SECONDS = 60.0
MAX_BRIDGE_RTT_S = 2.5
ARM_COMMAND = "transport.arm_playing"  # Play pressed while FL waits for the first note; only this composite may send it
MAX_SEND_LATE_S = 0.03   # a note sent later than this would be recorded in the wrong place
_NOTES_FILE_HINT = (
    "live note content cannot be read back from FL: save a new version with fl_save_version and verify "
    "the pattern with flp notes"
)


def _notes_result(ok: bool, outcome: str, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": NOTES_OPERATION, "outcome": outcome, **extra}


def _notes_refused(code: str, message: str, **extra: Any) -> dict:
    return _notes_result(False, "refused", code=code, message=message, **extra)


def _find_midi_out(bridge: Any) -> Any | None:
    """Locate the live MIDI output object backing ``bridge`` (same lookup as the live proof)."""
    client = getattr(bridge, "_client", None)
    if client is None:
        return None
    candidates: list[Any] = [client]
    transport = getattr(client, "_transport", None) or getattr(client, "transport", None)
    if transport is not None:
        candidates.append(transport)
    try:
        candidates.extend(vars(client).values())
    except TypeError:
        pass
    for obj in candidates:
        midi_out = getattr(obj, "midi_out", None)
        if midi_out is not None and callable(getattr(midi_out, "send_message", None)):
            return midi_out
    return None


def _hold_ctx(bridge: Any):
    import contextlib
    hold = getattr(bridge, "hold", None)
    return hold() if callable(hold) else contextlib.nullcontext()


def _read_pattern_row(bridge: Any, session: str, pattern: int) -> tuple[dict | None, dict | None]:
    try:
        answer = bridge.read("patterns.list", {})
    except midi.BridgeError as exc:
        return None, {"code": "PREREAD_FAILED", "message": f"patterns.list: {exc.code}: {exc.message}"}
    if (answer.get("session") or {}).get("session_fingerprint") != session:
        return None, {"code": "SESSION_CHANGED", "message": "patterns.list came from a different session"}
    result = answer.get("result") if isinstance(answer.get("result"), dict) else {}
    rows = result.get("patterns") if isinstance(result.get("patterns"), list) else []
    row = next((r for r in rows if isinstance(r, dict) and r.get("pattern") == pattern), None)
    if row is None:
        # A number FL does not list is a new, empty pattern - but only when every used pattern is accounted for.
        used = sum(1 for r in rows if isinstance(r, dict) and not r.get("default"))
        if used != result.get("pattern_count") and pattern > (result.get("scanned_to") or 0):
            return None, {"code": "PATTERN_NOT_FOUND", "message": f"pattern {pattern} is not in the live pattern list and "
                          "FL's list is incomplete, so it cannot be called empty"}
        row = {"pattern": pattern, "name": "", "length": 0, "default": 1}
    return {"row": row, "current_pattern": result.get("current_pattern")}, None


def _recording_target_problem(bridge: Any, session: str, channel: int, pattern: int, bpm: float) -> str | None:
    """Why notes sent now would not land as planned (other channel or pattern selected, other tempo), or None."""
    rows, _ = _read_channels(bridge, session)
    selected = [r.get("index") for r in rows if isinstance(r, dict) and r.get("selected")]
    if selected != [channel]:
        return f"the selected channel is {selected}, not {channel}"
    try:
        answer = bridge.read("patterns.list", {})
    except midi.BridgeError as exc:
        return f"the pattern could not be read ({exc.code})"
    current = (answer.get("result") or {}).get("current_pattern")
    if current != pattern:
        return f"the current pattern is {current}, not {pattern}"
    tempo = _info(bridge, session).get("tempo_bpm")
    if not isinstance(tempo, (int, float)) or abs(tempo - bpm) > 1e-3:
        return f"the tempo is {tempo}, not {bpm}"
    return None


def _build_note_events(notes: list[dict], bpm: float, midi_channel: int) -> tuple[list[tuple[float, int, list[int]]], float]:
    """Convert [{beat, length_beats, key, velocity}] to sorted (offset_s, order, [status, key, vel]) events."""
    sec_per_beat = 60.0 / bpm
    events: list[tuple[float, int, list[int]]] = []
    max_end = 0.0
    on_status = 0x90 | midi_channel
    off_status = 0x80 | midi_channel
    for n in notes:
        start_s = float(n["beat"]) * sec_per_beat
        end_s = (float(n["beat"]) + float(n["length_beats"])) * sec_per_beat
        key = int(n["key"])
        vel = int(n.get("velocity", 100))
        events.append((start_s, 1, [on_status, key, vel]))
        events.append((end_s, 0, [off_status, key, 0]))
        if end_s > max_end:
            max_end = end_s
    events.sort(key=lambda item: (item[0], item[1], item[2][1]))
    return events, max_end


def notes_record(
    channel: int,
    pattern: int,
    notes: list[dict],
    expected_before: dict,
    session_fingerprint: str,
    *,
    writer: Any,
    bridge: Any = None,
    midi_out: Any = None,
    midi_channel: int = 0,
    allow_nonempty: bool = False,
    sleep: Any = None,
    clock: Any = None,
    max_bridge_rtt_s: float = MAX_BRIDGE_RTT_S,
) -> dict:
    """Record MIDI notes into the open project's active pattern over the bridge MIDI output."""
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    try:
        with writer.mutation():
            return _run_notes_record(
                channel, pattern, notes, expected_before, session_fingerprint,
                writer, bridge or writer.bridge, midi_out, midi_channel,
                allow_nonempty, sleep, clock, max_bridge_rtt_s,
            )
    except MutationBusy as exc:
        return _notes_refused("BUSY", f"another mutation is in progress: {exc}")


def _run_notes_record(
    channel: int,
    pattern: int,
    notes: list[dict],
    expected_before: dict,
    session: str,
    writer: Any,
    bridge: Any,
    midi_out: Any,
    midi_channel: int,
    allow_nonempty: bool,
    sleep: Any,
    clock: Any,
    max_bridge_rtt_s: float,
) -> dict:
    latch = writer.latch()
    if latch is not None:
        return _notes_refused("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the "
                              "latch with fl_write_ack", latch_id=latch.get("latch_id"))
    t0 = clock()
    try:
        info = _info(bridge, session)
    except _Failure as failure:
        return _notes_refused(failure.result.get("code", "PREREAD_FAILED"), failure.result.get("message", ""))
    rtt = max(0.0, clock() - t0)
    out = midi_out if midi_out is not None else _find_midi_out(bridge)   # exists only after a first call
    if out is None:
        return _notes_refused("NO_MIDI_OUT", "no live MIDI output port is available on the bridge connection")
    if rtt > max_bridge_rtt_s:
        return _notes_refused("BRIDGE_TOO_SLOW", f"bridge round-trip {rtt:.2f}s exceeds limit {max_bridge_rtt_s:.2f}s")
    if _truthy(info.get("playing")) or _truthy(info.get("recording")):
        return _notes_refused("NOT_STOPPED", "FL is playing or recording; stop it first")
    if info.get("safe_to_edit") not in (True, 1):
        return _notes_refused("NOT_SAFE_TO_EDIT", f"FL reports safe_to_edit={info.get('safe_to_edit')!r}")
    bpm = info.get("tempo_bpm")
    if isinstance(bpm, bool) or not isinstance(bpm, (int, float)) or bpm <= 0:
        return _notes_refused("PREREAD_FAILED", "project.info did not report a valid tempo")
    bpm = float(bpm)
    if not notes or min(float(n["beat"]) for n in notes) > 1e-9:
        return _notes_refused("INVALID_ARGUMENT", "notes: the first note must be at beat 0, because FL starts recording "
                              "with it", path="notes")
    wait_before = info.get("wait_for_input")
    if not isinstance(wait_before, (bool, int)):
        return _notes_refused("PREREAD_FAILED", "FL did not report its 'wait for input' switch; the installed bridge script "
                              "may be older than this package")
    wait_before = bool(wait_before)
    events, duration_s = _build_note_events(notes, bpm, midi_channel)
    if duration_s > MAX_RECORD_SECONDS:
        return _notes_refused("RECORD_TOO_LONG", f"note span {duration_s:.2f}s exceeds limit {MAX_RECORD_SECONDS:.1f}s")
    try:
        ch_rows, _ = _read_channels(bridge, session)
    except _Failure as failure:
        return _notes_refused(failure.result.get("code", "PREREAD_FAILED"), failure.result.get("message", ""))
    target_ch = _row(ch_rows, channel)
    if target_ch is None or not isinstance(target_ch.get("channel_fingerprint"), str):
        return _notes_refused("CHANNEL_NOT_FOUND", f"channel {channel} is not in the channel rack")
    if target_ch["channel_fingerprint"] != expected_before["channel_fingerprint"]:
        return _notes_refused("STALE_EXPECTATION", "expected_before.channel_fingerprint does not match the live channel")
    pat_info, pat_err = _read_pattern_row(bridge, session, pattern)
    if pat_err:
        return _notes_refused(pat_err["code"], pat_err["message"])
    pat_row = pat_info["row"]
    live_name = pat_row.get("name") or ""
    live_len = pat_row.get("length")
    if live_name != expected_before["pattern_name"]:
        return _notes_refused("STALE_EXPECTATION", f"pattern {pattern} is named {live_name!r}, expected {expected_before['pattern_name']!r}")
    if live_len != expected_before["pattern_length"]:
        return _notes_refused("STALE_EXPECTATION", f"pattern {pattern} length is {live_len!r}, expected {expected_before['pattern_length']!r}")
    if not allow_nonempty and not _truthy(pat_row.get("default")):
        return _notes_refused("PATTERN_NOT_EMPTY", f"pattern {pattern} is not empty (default={pat_row.get('default')!r}); "
                              "pass allow_nonempty=true to overdub")

    precount_before = _truthy(info.get("precount"))
    loop_before_raw = info.get("loop_mode")
    loop_before = "song" if _truthy(loop_before_raw) else "pattern"
    sel_before = [r.get("index") for r in ch_rows if isinstance(r, dict) and r.get("selected") and isinstance(r.get("index"), int)]
    cur_pat_before = pat_info["current_pattern"]

    run: dict[str, Any] = {
        "steps": [],
        "turned": {"precount": False, "playing": False, "recording": False, "loop_mode": False,
                   "wait_for_input": False},
        "sent_notes": 0,
        "note_off_cleanup": 0,
        "timing": None,
    }
    active_keys: set[tuple[int, int]] = set()
    failure: dict | None = None
    try:
        # Select target channel and pattern, switch to pattern mode, disable precount.
        r_ch = writer.write(
            "channel.select", {"channel": channel, "index_scope": "global", "exclusive": True},
            session, {"selected_channel_indices": sel_before}, tool="fl_set",
        )
        run["steps"].append(_step_row("select channel", r_ch))
        run["turned"]["channel"] = _sent(r_ch)
        if not r_ch.get("ok"):
            failure = {"code": "SETUP_FAILED", "step": "select channel", "latch_id": r_ch.get("latch_id"),
                       "message": f"channel.select failed ({r_ch.get('code') or r_ch.get('outcome')})"}
        if failure is None:
            r_pat = writer.write(
                "pattern.select", {"pattern": pattern},
                session, {"current_pattern_number": cur_pat_before}, tool="fl_patterns",
            )
            run["steps"].append(_step_row("select pattern", r_pat))
            run["turned"]["pattern"] = _sent(r_pat)
            if not r_pat.get("ok"):
                failure = {"code": "SETUP_FAILED", "step": "select pattern", "latch_id": r_pat.get("latch_id"),
                           "message": f"pattern.select failed ({r_pat.get('code') or r_pat.get('outcome')})"}
        if failure is None and loop_before != "pattern":
            failure = _setup(writer, run, "pattern mode", "loop_mode", "transport.loop_mode",
                             {"loop_mode": "pattern"}, session, {"loop_mode": loop_before})
        if failure is None and precount_before:
            failure = _setup(writer, run, "precount off", "precount", "transport.precount",
                             {"enabled": False}, session, {"enabled": True})
        if failure is None:
            with _hold_ctx(bridge):
                if not wait_before:
                    failure = _setup(writer, run, "wait for input on", "wait_for_input", "transport.wait_for_input",
                                     {"enabled": True}, session, {"enabled": False})
                if failure is None:
                    failure = _setup(writer, run, "record on", "recording", "transport.recording",
                                     {"recording": True}, session, {"recording": False})
                if failure is None:
                    problem = _recording_target_problem(bridge, session, channel, pattern, bpm)
                    if problem:
                        raise RuntimeError(problem + "; nothing was played")
                    armed = writer.write(ARM_COMMAND, {"armed": True}, session, {"playing": False},
                                         tool="fl_transport", allow_documented_for=ARM_COMMAND)
                    run["steps"].append(_step_row("play, waiting for the first note", armed))
                    run["turned"]["playing"] = _sent(armed)
                    if not armed.get("ok"):
                        failure = {"code": "SETUP_FAILED", "step": "play, waiting for the first note",
                                   "latch_id": armed.get("latch_id"),
                                   "message": f"FL could not be armed ({armed.get('code') or armed.get('outcome')})"}
                if failure is None:
                    out = midi_out if midi_out is not None else _find_midi_out(bridge)   # the port may have been reopened
                    if out is None:
                        raise RuntimeError("the MIDI output is gone; nothing was played")
                    start_t = clock()   # FL starts at tick 0 with the first note, so any moment is the right one
                    run["timing"] = {"start": "first note at tick 0", "bpm": bpm}
                    worst_late = 0.0
                    for offset_s, order, msg in events:
                        target_t = start_t + offset_s
                        delay = target_t - clock()
                        if delay > 0:
                            sleep(delay)
                        late = clock() - target_t
                        worst_late = max(worst_late, late)
                        run["timing"]["worst_late_s"] = round(worst_late, 4)
                        if late > MAX_SEND_LATE_S:
                            raise RuntimeError(f"the computer was {late:.3f} s late with a note; the rest was not sent and "
                                               "the pattern holds a partial recording")
                        if order == 1:  # remembered before sending: a failing send may still have sounded
                            active_keys.add((midi_channel, msg[1]))
                        out.send_message(msg)
                        if order == 1:  # Note On
                            run["sent_notes"] += 1
                        else:  # Note Off
                            active_keys.discard((midi_channel, msg[1]))
                    # Plain MIDI follows FL's selection, which the mutation lock cannot hold: look again afterwards.
                    problem = _recording_target_problem(bridge, session, channel, pattern, bpm)
                    if problem:
                        failure = {"code": "TARGET_CHANGED", "message": problem + " while recording; notes may be in another "
                                   "channel or place, and one may still sound there"}
                    else:
                        state = _info(bridge, session)
                        if not (_truthy(state.get("playing")) and _truthy(state.get("recording"))):
                            failure = {"code": "NOT_RECORDED", "message": "FL was not playing and recording after the last "
                                       "note, so the notes were probably not recorded"}
    except Exception as exc:  # noqa: BLE001 - guarantee Note Off + cleanup
        failure = {"code": "RECORD_ERROR", "message": f"{type(exc).__name__}: {exc}"}
    finally:
        # Always send Note Off for every note still active (also on mid-stream error).
        for ch_idx, key in sorted(active_keys):
            try:
                out.send_message([0x80 | ch_idx, key, 0])
                run["note_off_cleanup"] += 1
            except Exception as exc:  # noqa: BLE001 - said in the result: the note may still sound
                run["steps"].append({"step": f"note off {key}", "outcome": "failed", "message": str(exc)})
                failure = {**(failure or {"code": "NOTE_OFF_FAILED"}), "message": (
                    f"{failure['message'] + '; ' if failure else ''}Note Off for key {key} could not be sent, "
                    "so it may still sound")}
    cleanup = _cleanup(writer, bridge, session, run, precount_before)

    def restored(receipt: dict) -> dict:
        if receipt.get("ok"):
            return {"status": "done"}
        code = receipt.get("code") or receipt.get("outcome")
        return {"status": "pending_latch" if code == "WRITES_LATCHED" else "failed", "code": code,
                "message": receipt.get("message")}

    if run["turned"]["wait_for_input"]:
        cleanup["wait_for_input_restore"] = restored(_transport(
            writer, run, "wait for input restore", "transport.wait_for_input", {"enabled": False}, session,
            {"enabled": True}))
    if run["turned"]["playing"]:
        # A Play still waiting for its first note stays pending although FL reports "stopped": the next note, whoever
        # plays it, would start FL (live 27.12.2026). So Stop is sent unless the cleanup above has already sent it.
        try:
            started = _truthy(_info(bridge, session).get("playing"))
        except _Failure:
            started = None
        if started or (started is False and cleanup["stop"]["status"] == "skipped"):
            cleanup["stop_again"] = restored(_transport(
                writer, run, "stop again", "transport.stop", {"playing": False, "position": 0.0}, session,
                {"playing": started}))
        elif started is None:
            cleanup["stop_again"] = {"status": "failed", "code": "PREREAD_FAILED",
                                     "message": "FL's state could not be read, so it is not known to be stopped"}
    if run["turned"]["loop_mode"]:
        r_loop = _transport(writer, run, "loop_mode restore", "transport.loop_mode",
                            {"loop_mode": loop_before}, session, {"loop_mode": "pattern"})
        cleanup["loop_mode_restore"] = restored(r_loop)
    # The user's next key press goes to the selected channel and pattern: give both back.
    if run["turned"].get("pattern") and cur_pat_before != pattern:
        back = writer.write("pattern.select", {"pattern": cur_pat_before}, session, {"current_pattern_number": pattern}, tool="fl_patterns")
        run["steps"].append(_step_row("pattern restore", back))
        cleanup["pattern_restore"] = restored(back)
    if run["turned"].get("channel") and sel_before != [channel]:
        if len(sel_before) == 1:
            back = writer.write("channel.select", {"channel": sel_before[0], "index_scope": "global", "exclusive": True}, session,
                                {"selected_channel_indices": [channel]}, tool="fl_set")
            run["steps"].append(_step_row("channel restore", back))
            cleanup["channel_restore"] = restored(back)
        else:
            cleanup["channel_restore"] = {"status": "skipped", "message": f"channels {sel_before} were selected before; now only {channel} is"}
    cleanup_ok = all(row["status"] in ("done", "skipped") for row in cleanup.values())
    latch_now = writer.latch()
    extra: dict[str, Any] = {
        "verified": None,
        "verified_complete": False,
        "content_verified": False,
        "evidence_hint": _NOTES_FILE_HINT,
        "bridge_rtt_s": round(rtt, 4),
        "channel": channel,
        "pattern": pattern,
        "sent_notes": run["sent_notes"],
        "note_off_cleanup": run["note_off_cleanup"],
        "timing": run["timing"],
        "cleanup": cleanup,
        "cleanup_ok": cleanup_ok,
        "steps": run["steps"],
    }
    if latch_now is not None:
        extra["latch_id"] = latch_now.get("latch_id")
    if failure is None and cleanup_ok:
        return _notes_result(True, "applied", **extra)
    outcome = "unknown" if latch_now is not None else (
        "applied" if run["sent_notes"] or any(_sent(r) for r in run["steps"]) else "refused"
    )
    code = failure["code"] if failure else "CLEANUP_INCOMPLETE"
    message = failure["message"] if failure else "notes were sent but a cleanup step did not complete"
    return _notes_result(False, outcome, code=code, message=message, **extra)


def notes_record_call(args: Any, session_fingerprint: Any, expected_before: Any, writer: Any, *,
                      midi_out: Any = None, sleep: Any = None, clock: Any = None) -> dict:
    """``fl_set("notes.record", args, session, expected_before)``: validate, then run the composite."""
    try:
        registry.select_route(NOTES_OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return _notes_refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return _notes_refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session_fingerprint, str) or not session_fingerprint:
        return _notes_refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    if (not isinstance(expected_before, dict)
            or set(expected_before) != {"channel_fingerprint", "pattern_name", "pattern_length"}
            or not isinstance(expected_before["channel_fingerprint"], str)
            or not expected_before["channel_fingerprint"]
            or not isinstance(expected_before["pattern_name"], str)
            or type(expected_before["pattern_length"]) is not int):
        return _notes_refused(
            "GUARD_MISSING",
            "expected_before: must be {channel_fingerprint: str, pattern_name: str, pattern_length: int}",
        )
    spec = next(op.args for op in registry.operations() if op.name == NOTES_OPERATION)
    violation = argspec.validate_args(args, spec)
    if violation:
        return _notes_refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    notes = args["notes"]
    for idx, n in enumerate(notes):
        path = f"notes[{idx}]"
        if not isinstance(n, dict) or set(n) - {"beat", "length_beats", "key", "velocity"} \
                or not {"beat", "length_beats", "key"} <= set(n):
            return _notes_refused("INVALID_ARGUMENT", f"{path}: must be {{beat, length_beats, key, velocity?}}", path=path)
        for fk, lo in (("beat", 0.0), ("length_beats", 1e-6)):
            v = n[fk]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < lo or v > 256.0:
                return _notes_refused("INVALID_ARGUMENT", f"{path}.{fk}: finite number >= {lo}", path=f"{path}.{fk}")
        if type(n["key"]) is not int or not 0 <= n["key"] <= 127:
            return _notes_refused("INVALID_ARGUMENT", f"{path}.key: integer 0..127", path=f"{path}.key")
        if "velocity" in n and (type(n["velocity"]) is not int or not 1 <= n["velocity"] <= 127):
            return _notes_refused("INVALID_ARGUMENT", f"{path}.velocity: integer 1..127", path=f"{path}.velocity")
    ends: dict[int, float] = {}
    for n in sorted(notes, key=lambda item: item["beat"]):
        if n["beat"] < ends.get(n["key"], 0.0) - 1e-9:
            return _notes_refused("INVALID_ARGUMENT", f"notes: two notes of key {n['key']} overlap at beat {n['beat']}",
                                  path="notes")
        ends[n["key"]] = n["beat"] + n["length_beats"]
    return notes_record(
        args["channel"], args["pattern"], notes, expected_before, session_fingerprint,
        writer=writer, midi_out=midi_out, midi_channel=args.get("midi_channel", 0),
        allow_nonempty=args.get("allow_nonempty", False),
        sleep=sleep, clock=clock,
    )
