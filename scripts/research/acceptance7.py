"""Acceptance run 7 (scratch copy only): the 16.11.2026 operations through the GUARDED writer.

Usage: python scripts/research/acceptance7.py <out.json> <scratch.flp under projects/_live-tests/>
FL must already run that scratch copy. Each write goes once through GuardedWriter.write (session fingerprint,
expected_before, send once, independent post-read, latch) with min_evidence="documented" (in-process only), the
same way live_trial6 does. After an unknown outcome the run stops; nothing is retried. project.save is last: it
overwrites the scratch copy itself.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import live_trial6 as t6  # noqa: E402
from fl_studio import project_save, tools  # noqa: E402

record = {"steps": []}
KEEP = ("outcome", "ok", "code", "verified", "verified_complete", "message", "summary", "latch_id",
        "file_changed", "binding_before_save", "binding_after_save", "signature_after_save")


class Stop(Exception):
    pass


def state(scope, args=None):
    reply = tools.fl_state(scope, args) if args else tools.fl_state(scope)
    if not reply.get("ok"):
        raise Stop("read %s failed: %s" % (scope, reply.get("code")))
    return reply["result"]


def note(name, receipt, extra=None):
    row = {"step": name, **{key: receipt.get(key) for key in KEEP if key in receipt}}
    bridge = receipt.get("bridge_result") or {}
    row["bridge"] = {key: bridge.get(key) for key in (
        "verified", "moved_to", "after_current_pattern", "other_channels_unchanged", "getter_agrees",
        "activity_before", "activity_peak", "activity_rose", "requested_raw", "before", "after") if key in bridge}
    if extra:
        row.update(extra)
    record["steps"].append(row)
    print(json.dumps(row, default=str)[:700])
    if receipt.get("outcome") == "unknown" or t6.latch():
        raise Stop("unknown outcome or latch after %s" % name)
    return receipt


def write(name, operation, tool, args, expected=None, extra=None):
    return note(name, t6.writer().write(operation, args, t6.session(), expected, tool=tool,
                                        min_evidence="documented"), extra)


def swing(channel):
    return state("channel_swing", {"channel": channel, "index_scope": "global"})["raw_value"]


def trigger():
    """channel.trigger_note with the mandatory before-state (the channel fingerprint read just before)."""
    row = [item for item in state("channels")["channels"] if item.get("index") == 0][0]
    write("trigger note channel 0", "channel.trigger_note", "fl_set",
          {"channel": 0, "index_scope": "global", "note": 60, "velocity": 100, "duration_ms": 300},
          {"channel_fingerprint": row["channel_fingerprint"]})


def run(flp):
    main_before = state("shuffle_rec")["raw_value"]
    write("main swing 0.375", "general.main_swing", "fl_set", {"swing": 0.375}, {"swing_raw": main_before})
    record["main_after"] = state("shuffle_rec")["raw_value"], state("shuffle")["shuffle_normalized"]
    write("main swing stale expectation", "general.main_swing", "fl_set", {"swing": 0.5}, {"swing_raw": 7})
    write("main swing restore", "general.main_swing", "fl_set", {"swing": main_before / 128.0}, {"swing_raw": 48})

    target = {"channel": 1, "index_scope": "global"}
    before = swing(1)
    write("channel 1 swing 0.25", "channel.swing", "fl_set", dict(target, swing=0.25), {"swing_raw": before})
    record["channel_swing_after"] = {str(i): swing(i) for i in (0, 1, 4)}
    write("channel 1 swing restore", "channel.swing", "fl_set", dict(target, swing=before / 128.0), {"swing_raw": 32})

    rows = state("patterns")["patterns"]
    names = {row["pattern"]: row["name"] for row in rows}
    count = len(rows)
    write("move 7 -> 8 (distinguishable)", "pattern.move", "fl_patterns", {"pattern": 7, "direction": 1},
          {"pattern_count": count, "name": names[7]})
    names = {row["pattern"]: row["name"] for row in state("patterns")["patterns"]}
    write("move 8 -> 7 (back)", "pattern.move", "fl_patterns", {"pattern": 8, "direction": -1},
          {"pattern_count": count, "name": names[8]})
    names = {row["pattern"]: row["name"] for row in state("patterns")["patterns"]}
    write("move 2 -> 3 (indistinguishable)", "pattern.move", "fl_patterns", {"pattern": 2, "direction": 1},
          {"pattern_count": count, "name": names[2]})
    names = {row["pattern"]: row["name"] for row in state("patterns")["patterns"]}
    write("move 3 -> 2 (back)", "pattern.move", "fl_patterns", {"pattern": 3, "direction": -1},
          {"pattern_count": count, "name": names[3]})

    trigger()

    # project.save: the copy now has unsaved changes (undo history), FL shows its file name.
    wrong = project_save.save_project(t6.session(), "projects/_live-tests/20261116/swing-000.flp", True,
                                      root=ROOT, writer=t6.writer(), state=lambda scope: tools.fl_state(scope, None, None),
                                      min_evidence="documented")
    note("save with another file (must refuse)", wrong)
    saved = project_save.save_project(t6.session(), flp, True, root=ROOT, writer=t6.writer(),
                                      state=lambda scope: tools.fl_state(scope, None, None), min_evidence="documented")
    note("save the scratch copy", saved)
    record["unsaved_after_save"] = state("project").get("unsaved_changes")

    # Last, because a refusal raised inside the FL handler is reported as unknown and latches (host policy):
    # the state is inspected, compared with the read before, and only then acknowledged.
    before_rows = state("patterns")["patterns"]
    receipt = t6.writer().write("pattern.move", {"pattern": 1, "direction": -1}, t6.session(),
                                {"pattern_count": count, "name": before_rows[0]["name"]}, tool="fl_patterns",
                                min_evidence="documented")
    unchanged = state("patterns")["patterns"] == before_rows
    row = {"step": "move 1 down (out of range)", "outcome": receipt.get("outcome"), "code": receipt.get("code"),
           "message": (receipt.get("message") or "")[:200], "state_unchanged": unchanged}
    latch = t6.latch()
    if latch and unchanged:
        row["acknowledged"] = tools.fl_write_ack(latch["latch_id"]).get("ok")
    record["steps"].append(row)
    print(json.dumps(row))


def main():
    out, flp = sys.argv[1], sys.argv[2]
    if not t6.is_scratch(flp):
        print("refused: not a scratch copy under projects/_live-tests/")
        return 1
    t6.PINNED["fingerprint"] = t6.bind_to_scratch(flp)
    record["file"] = Path(flp).name
    t6.ensure_write_mode()
    try:
        if len(sys.argv) > 3 and sys.argv[3] == "trigger":
            trigger()
        else:
            run(flp)
        record["completed"] = True
    except Exception as exc:
        record["stopped"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
    finally:
        try:
            record["write_mode_off"] = tools.fl_write_mode(False, t6.session()).get("ok")
        except Exception as exc:
            record["write_mode_off"] = "failed: %s" % str(exc)[:200]
        record["latch"] = t6.latch()
        Path(out).write_text(json.dumps(record, indent=1, default=str) + "\n", encoding="utf-8")
        print("completed:", record.get("completed"), "stopped:", record.get("stopped"), "latch:", record["latch"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
