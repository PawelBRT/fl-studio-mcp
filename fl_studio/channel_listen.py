"""``fl_set channel.listen``: hear ONE channel of the open project, then put every mute and solo back.

Solo the channel (the composite that remembers all mute states), play a passage, record FL's own sound
(``audio_prepare listen``), stop, un-solo and check the states. The channel is heard as FL plays it: through its mixer
insert and the Master, their effects included. A measurement is not an audition.
"""
from __future__ import annotations

from typing import Any, Callable

from . import argspec, composite, registry
from .composite import _Failure, _info, _read_channels, _row, _sent, _step_row, _truthy
from .write import MutationBusy

OPERATION = "fl.composite.channel.listen"
SHORT = "channel.listen"
DEFAULT_SECONDS = 8


def _result(ok: bool, outcome: str, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": OPERATION, "outcome": outcome, **extra}


def _refused(code: str, message: str, **extra: Any) -> dict:
    return _result(False, "refused", code=code, message=message, **extra)


class _Stop(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _run(args: dict, session: str, fingerprint: str, writer: Any, bridge: Any, listen: Callable[[float], dict]) -> dict:
    latch = writer.latch()
    if latch is not None:
        return _refused("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the latch "
                        "with fl_write_ack", latch_id=latch.get("latch_id"))
    channel = args["channel"]
    try:
        info = _info(bridge, session)
        rows, _ = _read_channels(bridge, session)
    except _Failure as failure:
        return _refused(failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
    if _truthy(info.get("playing")) or _truthy(info.get("recording")):
        return _refused("NOT_STOPPED", "FL is playing or recording; stop it first")
    if info.get("safe_to_edit") not in (True, 1):
        return _refused("NOT_SAFE_TO_EDIT", "FL does not report the project as safe to edit")
    target = _row(rows, channel)
    if target is None:
        return _refused("CHANNEL_NOT_FOUND", f"channel {channel} is not in the channel rack")
    if target.get("channel_fingerprint") != fingerprint:
        return _refused("STALE_EXPECTATION", "another channel is at this index than the one the caller observed")
    soloed = [row.get("index") for row in rows if isinstance(row, dict) and _truthy(row.get("solo"))]
    if soloed and len(rows) > 1:
        return _refused("SOLO_ACTIVE", f"channel(s) {soloed} are already soloed; un-solo them first")

    steps: list[dict] = []
    started = False
    heard: dict | None = None
    problem: tuple[str, str] | None = None
    interrupted: BaseException | None = None

    def write(name: str, operation: str, values: dict, before: dict) -> bool:
        receipt = writer.write(operation, values, session, before, tool="fl_transport")
        steps.append(_step_row(name, receipt))
        return bool(receipt.get("ok"))

    def alone() -> list[tuple]:
        now, _ = _read_channels(bridge, session)
        return [(row.get("index"), _truthy(row.get("muted")), _truthy(row.get("solo"))) for row in now]

    on = composite._run(channel, True, session, writer, bridge, None)
    steps.append(_step_row("solo on", on))
    if on["outcome"] == "refused":
        return _refused(on.get("code", "SOLO_FAILED"), str(on.get("message")), steps=steps)
    try:
        if not on.get("ok"):
            raise _Stop("SOLO_FAILED", f"the solo was not confirmed ({on.get('code') or on.get('outcome')})")
        if not write("position", "transport.song_position", {"position": args["position"], "tolerance": 0.002},
                     {"song_position_normalized": info.get("song_pos")}):
            raise _Stop("TRANSPORT_FAILED", "the song position could not be set")
        isolated = alone()
        started = True
        if not write("play", "transport.playing", {"playing": True}, {"playing": False}):
            raise _Stop("TRANSPORT_FAILED", "playback could not be started")
        answer = listen(float(args.get("seconds", DEFAULT_SECONDS)))
        if not answer.get("ok"):
            raise _Stop(str(answer.get("code")), str(answer.get("message")))
        heard = answer["result"]
        if alone() != isolated:   # somebody clicked in FL: the recording may hold other channels
            raise _Stop("ISOLATION_LOST", "mutes or solos changed in FL during the recording, so it may hold other channels")
    except _Stop as stop:
        problem = (stop.code, stop.message)
    except _Failure as failure:
        problem = (failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
    except BaseException as exc:  # noqa: BLE001 - whatever went wrong, playback and the solo are put back below
        problem = ("INTERNAL_ERROR", type(exc).__name__)
        interrupted = None if isinstance(exc, Exception) else exc

    stopped = True
    if started:
        try:
            playing = _truthy(_info(bridge, session).get("playing"))
        except Exception:  # noqa: BLE001 - an unreadable state means: try to stop it
            playing = True
        try:
            stopped = not playing or write("stop", "transport.playing", {"playing": False}, {"playing": True})
        except Exception:  # noqa: BLE001 - not proven stopped; the solo below is still put back
            stopped = False
    try:
        off = composite._run(channel, False, session, writer, bridge, None)
        steps.append(_step_row("solo off, mutes restored", off))
        restored = bool(off.get("ok"))
    except Exception:  # noqa: BLE001
        restored = False
    latch = writer.latch()
    if not (stopped and restored) and latch is None:
        latch = writer.latch_now(_result(False, "unknown", code="RESTORE_FAILED"),
                                 "channel.listen could not prove that playback stopped and the mutes were put back")
    if interrupted is not None:
        raise interrupted
    extra = dict(channel=channel, channel_name=target.get("name"), plays="song" if _truthy(info.get("loop_mode")) else "pattern",
                 position_before=info.get("song_pos"), playback_stopped=stopped, mutes_restored=restored, steps=steps)
    if heard is not None:
        extra["heard"] = heard
    if problem is None and stopped and restored:
        return _result(True, "applied", verified=True, silent=bool(heard.get("silent")), **extra)
    code, message = problem or ("RESTORE_FAILED", "the sound was recorded, but FL was not put back")
    if not stopped:
        message += "; FL MAY STILL BE PLAYING: stop it yourself"
    if not restored:
        message += ("; the channel may still be soloed: inspect FL, clear the latch with fl_write_ack, then fl_set "
                    "channel.solo_safe with soloed=false")
    sent = any(_sent(row) for row in steps)
    return _result(False, "unknown" if latch else "applied" if sent else "refused", code=code, message=message,
                   verified=None if latch else True, latch_id=latch.get("latch_id") if latch else None, **extra)


def call(args: Any, session: Any, expected_before: Any, writer: Any, listen: Callable[[float], dict], *,
         bridge: Any = None) -> dict:
    """``fl_set("channel.listen", {channel, position, seconds?}, session, {"channel_fingerprint": ...})``."""
    try:
        registry.select_route(OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return _refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return _refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session, str) or not session:
        return _refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    if (not isinstance(expected_before, dict) or set(expected_before) != {"channel_fingerprint"}
            or not isinstance(expected_before["channel_fingerprint"], str) or not expected_before["channel_fingerprint"]):
        return _refused("GUARD_MISSING", "expected_before: must be {channel_fingerprint} of the channel (fl_state channels)")
    spec = next(op.args for op in registry.operations() if op.name == OPERATION)
    violation = argspec.validate_args(args, spec)
    if violation:
        return _refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    try:
        with writer.mutation():
            return _run(args, session, expected_before["channel_fingerprint"], writer, bridge or writer.bridge, listen)
    except MutationBusy as exc:
        return _refused("BUSY", f"another mutation is in progress: {exc}")
