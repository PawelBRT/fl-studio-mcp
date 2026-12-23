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
# automation.record: the order that worked live (docs/evidence/LIVE-ACCEPTANCE-20261115.md) as one guarded operation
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
              "(docs/FLP-AUTOMATION-EVENTS.md)")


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
