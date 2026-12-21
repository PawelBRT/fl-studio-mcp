"""Experiments E3-E6 (writes, scratch copy only): contracts of the new bridge handlers, before the host rules exist.

Usage: python scripts/research/writes_lab.py <out.json> <scratch.flp under projects/_live-tests/> [e3,e4,e5,e6]
FL must already run that scratch copy. The script binds to it (launch proof + content signature), turns write mode
on, sends each command ONCE straight through the MIDI provider (no host rule exists yet, so the guarded writer is
not used), reads the state back with fl_state after every command, and turns write mode off. A failed or unknown
command is never repeated; the experiment that owns it stops.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import live_trial6 as t6  # noqa: E402
from fl_studio import tools  # noqa: E402

record = {"experiments": {}}


def state(scope, args=None):
    reply = tools.fl_state(scope, args) if args else tools.fl_state(scope)
    return reply.get("result") if reply.get("ok") else {"error": reply.get("code"), "message": reply.get("message")}


def send(command, args):
    """One send. Returns (ok, result-or-error)."""
    payload = dict(args, session_fingerprint=t6.session())
    try:
        answer = t6.writer()._bridge.write(command, payload)
        return True, answer.get("result")
    except Exception as exc:  # BridgeError and anything else: report, never retry
        return False, {"error": type(exc).__name__, "code": getattr(exc, "code", None),
                       "outcome": getattr(exc, "outcome", None), "message": str(exc)[:400]}


def swing_reads():
    main = state("shuffle_rec")
    return {"main_raw": main.get("raw_value"), "main_get_swing": main.get("get_swing"),
            "channels": {str(i): state("channel_swing", {"channel": i, "index_scope": "global"}).get("raw_value")
                         for i in (0, 1, 4)}}


def patterns_view():
    rows = state("patterns").get("patterns") or []
    return [{"n": row.get("pattern"), "name": row.get("name"), "selected": row.get("selected"),
             "length": row.get("length_beats", row.get("length"))} for row in rows]


def e3():
    """Main swing: REC write of raw 32, read back, restore 0."""
    out = {"before": swing_reads()}
    ok, out["write"] = send("general.main_shuffle_set", {"swing": 0.25, "expected_before": {"swing_raw": out["before"]["main_raw"]}})
    out["after"] = swing_reads()
    if ok:
        _ok, out["restore"] = send("general.main_shuffle_set", {"swing": out["before"]["main_raw"] / 128.0})
        out["restored"] = swing_reads()
    return out


def e4():
    """Channel 0 swing mix: REC write of raw 64, other channels unchanged, restore."""
    out = {"before": swing_reads()}
    target = {"channel": 0, "index_scope": "global"}
    ok, out["write"] = send("channel.swing", dict(target, swing=0.5, expected_before={"swing_raw": out["before"]["channels"]["0"]}))
    out["after"] = swing_reads()
    if ok:
        _ok, out["restore"] = send("channel.swing", dict(target, swing=out["before"]["channels"]["0"] / 128.0))
        out["restored"] = swing_reads()
    return out


def e5():
    """pattern.move: pattern 2, direction 1; then the same pattern back with direction -1."""
    out = {"before": patterns_view()}
    names = {row["n"]: row["name"] for row in out["before"]}
    count = len(out["before"])
    ok, out["move_1"] = send("pattern.move", {"pattern": 2, "direction": 1,
                                               "expected_before": {"pattern_count": count, "name": names.get(2)}})
    out["after_1"] = patterns_view()
    moved_to = (out["move_1"] or {}).get("moved_to") if ok else None
    if ok and moved_to:
        _ok, out["move_back"] = send("pattern.move", {"pattern": moved_to, "direction": -1})
        out["after_back"] = patterns_view()
    return out


def e5b():
    """pattern.move on distinguishable rows: pattern 7 (64) and 8 (16); out-of-range refusals first."""
    out = {"before": patterns_view()}
    count = len(out["before"])
    _ok, out["refuse_first_down"] = send("pattern.move", {"pattern": 1, "direction": -1})
    _ok, out["refuse_last_up"] = send("pattern.move", {"pattern": count, "direction": 1})
    out["after_refusals"] = patterns_view() == out["before"]
    ok, out["move_1"] = send("pattern.move", {"pattern": 7, "direction": 1})
    out["after_1"] = [(row["n"], row["length"], row["selected"]) for row in patterns_view()]
    if ok and (out["move_1"] or {}).get("moved_to") == 8:
        _ok, out["move_back"] = send("pattern.move", {"pattern": 8, "direction": -1})
        out["after_back"] = [(row["n"], row["length"], row["selected"]) for row in patterns_view()]
    return out


def e6():
    """trigger_note on channels 0 and 1: does getActivityLevel rise?"""
    out = {}
    for channel in (0, 1):
        _ok, out["channel_%d" % channel] = send("channel.trigger_note", {
            "channel": channel, "index_scope": "global", "note": 60, "velocity": 100, "duration_ms": 400})
    return out


def main():
    out, flp = sys.argv[1], sys.argv[2]
    chosen = (sys.argv[3] if len(sys.argv) > 3 else "e3,e4,e5,e6").split(",")
    if not t6.is_scratch(flp):
        print("refused: not a scratch copy under projects/_live-tests/")
        return 1
    t6.PINNED["fingerprint"] = t6.bind_to_scratch(flp)
    record["file"] = Path(flp).name
    t6.ensure_write_mode()
    try:
        for name, run in (("e3", e3), ("e4", e4), ("e5", e5), ("e5b", e5b), ("e6", e6)):
            if name in chosen:
                try:
                    record["experiments"][name] = run()
                except Exception as exc:
                    record["experiments"][name] = {"stopped": "%s: %s" % (type(exc).__name__, str(exc)[:300])}
    finally:
        try:
            record["write_mode_off"] = tools.fl_write_mode(False, t6.session()).get("ok")
        except Exception as exc:
            record["write_mode_off"] = "failed: %s" % str(exc)[:200]
        record["latch"] = t6.latch()
        Path(out).write_text(json.dumps(record, indent=1, default=str) + "\n", encoding="utf-8")
        print(json.dumps(record, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
