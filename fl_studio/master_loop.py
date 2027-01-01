"""``fl_set master.loudness``: bring the open project to a loudness and a true-peak ceiling, by listening.

Play one passage, record FL's own sound (``audio_prepare listen``), measure, move the maximizer that is already on the
Master, play the SAME passage again. It changes two controls only (input gain and output gain) and puts them back when
the result is doubtful, over the ceiling, no better, or when ``keep`` is false. A measurement is not an audition.
"""
from __future__ import annotations

import math
import re
from typing import Any, Callable

from . import argspec, registry
from .composite import _Failure, _info, _sent, _step_row, _truthy
from .providers import midi
from .write import MutationBusy

OPERATION = "fl.composite.master.loudness"
SHORT = "master.loudness"
# plug-in -> the controls used, and controls that must stand at a given display for the loop to make sense
PLUGINS = {"Emphasizer": {"gain": "Input gain", "output": "Output gain",
                          "needs": {"Bypass": "Off", "Level matching": "Off"}}}
TOLERANCE_LU = 0.5
PEAK_SPARE_DB = 0.1          # added when a pass goes over the ceiling, so that the next one lands under it
OUTPUT_MARGIN_DB = 0.5        # first guess of how far true peaks rise over the maximizer's output level
LISTEN_LATE_S = 0.3
_DB = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*dB\s*$", re.IGNORECASE)


def _result(ok: bool, outcome: str, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": OPERATION, "outcome": outcome, **extra}


def _refused(code: str, message: str, **extra: Any) -> dict:
    return _result(False, "refused", code=code, message=message, **extra)


class _Stop(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class _Run:
    def __init__(self, args: dict, session: str, fingerprint: str, writer: Any, bridge: Any,
                 listen: Callable[[float], dict]) -> None:
        self.args, self.session, self.fingerprint = args, session, fingerprint
        self.writer, self.bridge, self.listen = writer, bridge, listen
        self.slot = args["slot"]
        self.target = {"target_kind": "mixer_effect", "track": 0, "slot": self.slot}
        self.steps: list[dict] = []
        self.passes: list[dict] = []
        self.plugin = ""
        self.map: dict = {}
        self.started = self.touched = False

    def params(self) -> dict[str, dict]:
        """name -> {index, value, display, db} of the maximizer, from a fresh read bound to the session."""
        try:
            answer = self.bridge.read("plugin.params", dict(self.target))
        except midi.BridgeError as exc:
            raise _Stop("PREREAD_FAILED", f"plugin.params: {exc.code}: {exc.message}") from exc
        result = answer.get("result") or {}
        if (answer.get("session") or {}).get("session_fingerprint") != self.session:
            raise _Stop("SESSION_CHANGED", "the live session changed; read the state again")
        if result.get("target_fingerprint") != self.fingerprint:
            raise _Stop("STALE_EXPECTATION", "another plug-in is in this slot than the one the caller observed")
        self.plugin = str(result.get("plugin"))
        out = {}
        for row in result.get("params") or []:
            found = _DB.match(str(row.get("display")))
            out[row["name"]] = {**row, "db": float(found.group(1)) if found else None}
        return out

    def write(self, name: str, operation: str, args: dict, before: dict | None, tool: str) -> dict:
        receipt = self.writer.write(operation, args, self.session, before, tool=tool)
        self.steps.append(_step_row(name, receipt))
        return receipt

    def set_db(self, control: str, db: float) -> None:
        now = self.params()[control]
        self.touched = True
        receipt = self.write(f"{control} {db:+.1f} dB", "plugin.param_display",
                             {**self.target, "allow_master": True, "param": control, "target": round(db, 1),
                              "tolerance": 0.1, "target_unit": "dB"}, self.guard(now), "fl_set")
        if not receipt.get("ok"):
            raise _Stop("CONTROL_FAILED", f"{control}: {receipt.get('code') or receipt.get('outcome')}: "
                                          f"{receipt.get('message')}")
        shown = self.params()[control]["db"]
        if shown is None or abs(shown - db) > 0.15:
            raise _Stop("CONTROL_FAILED", f"{control} reads {shown} dB after {db:.1f} dB was written")

    def guard(self, row: dict) -> dict:
        return {"target_fingerprint": self.fingerprint, "parameter_name": row["name"], "normalized_value": row["value"]}

    def stop_playback(self) -> bool:
        if not self.started:
            return True
        try:
            playing = _truthy(_info(self.bridge, self.session).get("playing"))
        except Exception:  # noqa: BLE001 - an unreadable state means: try to stop it
            playing = True
        if playing and not self.write("stop", "transport.playing", {"playing": False}, {"playing": True},
                                      "fl_transport").get("ok"):
            return False
        self.started = False
        return True

    def hear(self, label: str) -> dict:
        """One pass over the same passage: position, play, listen, stop. Returns lufs, true_peak and the controls."""
        info = _info(self.bridge, self.session)
        if not self.write("position", "transport.song_position",
                          {"position": self.args["position"], "tolerance": 0.002},
                          {"song_position_normalized": info.get("song_pos")}, "fl_transport").get("ok"):
            raise _Stop("TRANSPORT_FAILED", "the song position could not be set")
        self.started = True
        if not self.write("play", "transport.playing", {"playing": True}, {"playing": False}, "fl_transport").get("ok"):
            raise _Stop("TRANSPORT_FAILED", "playback could not be started")
        try:
            answer = self.listen(float(self.args.get("seconds", 8)))
        finally:
            stopped = self.stop_playback()
        if not stopped:
            raise _Stop("STILL_PLAYING", "playback could not be stopped; stop FL yourself")
        if not answer.get("ok"):
            raise _Stop(str(answer.get("code")), str(answer.get("message")))
        heard = answer["result"]
        level = (heard.get("measurement") or {}).get("loudness") or {}
        lufs, peak = level.get("lufs_integrated"), level.get("true_peak_dbtp")
        if heard.get("silent") or not all(isinstance(value, (int, float)) for value in (lufs, peak)):
            raise _Stop("NOTHING_HEARD", "nothing was heard at this position (silence, a muted Master, or an audio "
                                         "driver that bypasses Windows)")
        if heard.get("gaps") or (heard.get("sound_from_s") or 0.0) > LISTEN_LATE_S:
            raise _Stop("BAD_RECORDING", "the recording has gaps or a late start; the passes would not be comparable")
        now = self.params()
        row = {"pass": label, "lufs": round(lufs, 2), "true_peak_dbtp": round(peak, 2),
               "peak_to_loudness_db": round(peak - lufs, 2), "input_gain_db": now[self.map["gain"]]["db"],
               "output_gain_db": now[self.map["output"]]["db"], "recording": heard.get("path")}
        self.passes.append(row)
        return row

    def restore(self, original: dict[str, dict]) -> bool:
        """Both controls back to their exact earlier values; False when any of it is not proven."""
        done = True
        for key in ("gain", "output"):
            old = original[self.map[key]]
            try:
                now = self.params()[self.map[key]]
            except _Stop:
                return False
            if abs(now["value"] - old["value"]) <= 1e-4:
                continue
            receipt = self.write(f"restore {old['name']}", "plugin.param",
                                 {**self.target, "allow_master": True, "index": old["index"], "value": old["value"]},
                                 self.guard(now), "fl_set")
            done = done and bool(receipt.get("ok"))
        now = self.params()   # the write itself is not proof: both must read their earlier values
        return done and all(abs(now[self.map[key]]["value"] - original[self.map[key]]["value"]) <= 1e-3
                            for key in ("gain", "output"))

    def put_back(self, original: dict[str, dict]) -> bool:
        """``restore`` that never raises: anything unexpected is "not proven"."""
        try:
            return self.restore(original)
        except Exception:  # noqa: BLE001
            return False


def _loop(run: _Run, original: dict[str, dict]) -> dict:
    """Up to max_steps corrections; returns {first, best, reached, note}."""
    args = run.args
    target, ceiling = float(args["target_lufs"]), float(args.get("ceiling_dbtp", -1.0))
    limit = math.floor(float(args.get("max_gain_db", 9.0)) * 10 + 1e-6) / 10   # the controls move in 0.1 dB
    gain0 = original[run.map["gain"]]["db"]
    low, high = min(gain0, 0.0), max(gain0, limit)
    gain, output = gain0, original[run.map["output"]]["db"]
    first = heard = run.hear("before")
    best, reached, note = None, False, ""

    def fits(row: dict) -> bool:
        return row["true_peak_dbtp"] <= ceiling

    def off(row: dict) -> float:
        return abs(row["lufs"] - target)

    if fits(first):
        best = first
        if off(first) <= TOLERANCE_LU:
            return {"first": first, "best": first, "reached": True, "note": "already at the target; nothing changed"}
    margin, slope = OUTPUT_MARGIN_DB, 1.0   # slope: LU gained per dB of input gain; it falls as the maximizer works harder
    for number in range(1, int(args.get("max_steps", 3)) + 1):
        new_output = min(0.0, round(ceiling - margin, 1))
        wanted = gain + (target - heard["lufs"] + output - new_output) / slope
        new_gain = round(min(max(wanted, low), high), 1)
        if (new_gain, new_output) == (gain, output):
            note = ("the gain limit is reached" if wanted > high else
                    "the passage is louder than the target without any extra gain" if wanted < low else
                    "no finer step is possible")
            break
        # quieter first, so that no pass is louder than either setting
        order = (("output", new_output), ("gain", new_gain)) if new_output <= output else (
            ("gain", new_gain), ("output", new_output))
        for key, value in order:
            if value != (output if key == "output" else gain):
                run.set_db(run.map[key], value)
        before, moved = heard["lufs"] - output, new_gain - gain
        gain, output = new_gain, new_output
        heard = run.hear(f"step {number}")
        if abs(moved) >= 0.5:
            slope = min(max((heard["lufs"] - output - before) / moved, 0.3), 1.0)
        over = heard["true_peak_dbtp"] - ceiling
        margin += over + PEAK_SPARE_DB if over > 0 else 0.0
        if fits(heard) and (best is None or off(heard) < off(best)):
            best = heard
        if fits(heard) and off(heard) <= TOLERANCE_LU:
            reached = True
            break
    if not reached and not note:
        note = "the target was not reached in max_steps"
    return {"first": first, "best": best, "reached": reached, "note": note}


def _finish(run: _Run, found: dict, original: dict[str, dict]) -> dict:
    keep, first, best = run.args.get("keep", True), found["first"], found["best"]
    last = run.passes[-1]
    outcome = {"plugin": run.plugin, "passes": run.passes, "reached": found["reached"],
               "settings_now_reach_target": found["reached"] and (last is first or (keep and best is last)), "note": found["note"],
               "steps": run.steps}
    if best is first and last is first:
        return _result(True, "applied", verified=True, changed=False, **outcome)
    if keep and best is last:
        return _result(True, "applied", verified=True, changed=True, kept=best, **outcome,
                       undo={run.map[key]: original[run.map[key]]["value"] for key in ("gain", "output")},
                       next_step="listen to it at the same loudness as before (audio_prepare ab_pack); FL's project is "
                                 "not saved")
    if not run.put_back(original):
        latch = run.writer.latch_now(_result(False, "unknown", code="RESTORE_FAILED"),
                                     "master.loudness could not prove that the maximizer was put back")
        return _result(False, "unknown", code="RESTORE_FAILED", latch_id=latch["latch_id"], verified=False,
                       message="the maximizer's controls may still be changed; compare them with `undo`", **outcome,
                       undo={run.map[key]: original[run.map[key]]["value"] for key in ("gain", "output")})
    if best is None:
        return _result(False, "applied", code="NO_PASS_UNDER_CEILING", verified=True, changed=False, **outcome,
                       message="no pass stayed under the ceiling; the earlier settings are back. Lower target_lufs or "
                               "allow more steps")
    message = ("a trial: the earlier settings are back" if not keep else
               "the last pass was not the best one within the ceiling: the earlier settings are back")
    return _result(True, "applied", verified=True, changed=False, best=best, message=message, **outcome)


def _run(args: dict, session: str, fingerprint: str, writer: Any, bridge: Any, listen: Callable[[float], dict]) -> dict:
    latch = writer.latch()
    if latch is not None:
        return _refused("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the latch "
                        "with fl_write_ack", latch_id=latch.get("latch_id"))
    run = _Run(args, session, fingerprint, writer, bridge, listen)
    try:
        info = _info(bridge, session)
        if _truthy(info.get("playing")) or _truthy(info.get("recording")):
            return _refused("NOT_STOPPED", "FL is playing or recording; stop it first")
        if info.get("safe_to_edit") not in (True, 1):
            return _refused("NOT_SAFE_TO_EDIT", "FL does not report the project as safe to edit")
        original = run.params()
        if run.plugin not in PLUGINS:
            return _refused("PLUGIN_UNSUPPORTED", f"slot {run.slot} of the Master holds {run.plugin!r}; supported: "
                            + ", ".join(PLUGINS) + " (fl_edit_project mixer_fx_chains can copy one from a donor project)")
        run.map = PLUGINS[run.plugin]
        for key in ("gain", "output"):
            if (original.get(run.map[key]) or {}).get("db") is None:
                return _refused("CONTROL_UNREADABLE", f"{run.map[key]} is not readable in dB")
        wrong = {name: (original.get(name) or {}).get("display") for name, value in run.map["needs"].items()
                 if (original.get(name) or {}).get("display") != value}
        if wrong:
            return _refused("PLUGIN_SETTING", f"these must be {run.map['needs']} for the loudness to follow: {wrong}")
    except _Failure as failure:
        return _refused(failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
    except _Stop as stop:
        return _refused(stop.code, stop.message)
    try:
        return _finish(run, _loop(run, original), original)
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, playback and the controls are put back below
        if isinstance(exc, _Failure):
            code, message = exc.result.get("code", "PREREAD_FAILED"), str(exc.result.get("message"))
        elif isinstance(exc, _Stop):
            code, message = exc.code, exc.message
        else:
            code, message = "INTERNAL_ERROR", type(exc).__name__
        stopped = run.stop_playback()
        restored = run.put_back(original) if run.touched else True
        latch = writer.latch()
        if not (stopped and restored) and latch is None:
            latch = writer.latch_now(_result(False, "unknown", code=code),
                                     "master.loudness could not prove that playback and the maximizer were put back")
        if not stopped:
            message += "; FL MAY STILL BE PLAYING: stop it yourself"
        if not restored:
            message += "; the maximizer may still be changed: compare it with undo"
        sent = any(_sent(row) for row in run.steps)
        return _result(False, "unknown" if latch else "applied" if sent else "refused", code=code, message=message,
                       verified=None if latch else True, latch_id=latch.get("latch_id") if latch else None,
                       playback_stopped=stopped, controls_restored=restored, passes=run.passes, steps=run.steps,
                       undo={run.map[key]: original[run.map[key]]["value"] for key in ("gain", "output")})


def call(args: Any, session: Any, expected_before: Any, writer: Any, listen: Callable[[float], dict], *,
         bridge: Any = None) -> dict:
    """``fl_set("master.loudness", args, session, {"target_fingerprint": ...})``."""
    try:
        registry.select_route(OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return _refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return _refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session, str) or not session:
        return _refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    if (not isinstance(expected_before, dict) or set(expected_before) != {"target_fingerprint"}
            or not isinstance(expected_before["target_fingerprint"], str) or not expected_before["target_fingerprint"]):
        return _refused("GUARD_MISSING", "expected_before: must be {target_fingerprint} of the maximizer on the Master "
                                         "(fl_state mixer_track, track 0)")
    spec = next(op.args for op in registry.operations() if op.name == OPERATION)
    violation = argspec.validate_args(args, spec)
    if violation:
        return _refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    try:
        with writer.mutation():
            return _run(args, session, expected_before["target_fingerprint"], writer, bridge or writer.bridge, listen)
    except MutationBusy as exc:
        return _refused("BUSY", f"another mutation is in progress: {exc}")
