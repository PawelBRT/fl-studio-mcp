"""Acceptance run 8 (scratch copy only): the fixes after the Codex review of ebb6846.

Usage: python scripts/research/acceptance8.py <out.json> <scratch.flp under projects/_live-tests/> <same-name copy in another folder>
FL must NOT run: the script opens the scratch copy with fl_open_project (allow_start), which records the session
binding that project.save now requires. Then, through the guarded writer: channel.swing, pattern.move (both
directions), project.save with the same-name copy from another folder (must refuse), project.save of the bound file.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import live_trial6 as t6  # noqa: E402
import acceptance7 as a7  # noqa: E402
from fl_studio import project_save, tools  # noqa: E402

record = a7.record


def main():
    out, flp, twin = sys.argv[1], sys.argv[2], sys.argv[3]
    if not (t6.is_scratch(flp) and t6.is_scratch(twin)):
        print("refused: not scratch copies under projects/_live-tests/")
        return 1
    opened = tools.fl_open_project(flp, None, True)
    record["open"] = {key: opened.get(key) for key in ("outcome", "ok", "code", "verified", "signature_match",
                                                       "session_binding_recorded", "message")}
    print("open:", record["open"])
    try:
        if opened.get("outcome") != "applied" or opened.get("session_binding_recorded") is not True:
            raise a7.Stop("the scratch copy was not opened and bound")
        t6.PINNED["fingerprint"] = t6.bind_to_scratch(flp)
        record["file"] = Path(flp).name
        t6.ensure_write_mode()
        target = {"channel": 1, "index_scope": "global"}
        before = a7.swing(1)
        a7.write("channel 1 swing 0.25", "channel.swing", "fl_set", dict(target, swing=0.25), {"swing_raw": before})
        a7.write("channel 1 swing restore", "channel.swing", "fl_set", dict(target, swing=before / 128.0), {"swing_raw": 32})
        rows = a7.state("patterns")["patterns"]
        count = len(rows)
        a7.write("move 7 -> 8", "pattern.move", "fl_patterns", {"pattern": 7, "direction": 1},
                 {"pattern_count": count, "name": rows[6]["name"]})
        rows = a7.state("patterns")["patterns"]
        a7.write("move 8 -> 7 (back)", "pattern.move", "fl_patterns", {"pattern": 8, "direction": -1},
                 {"pattern_count": count, "name": rows[7]["name"]})
        state = lambda scope: tools.fl_state(scope, None, None)  # noqa: E731
        a7.note("save naming the same-name copy in another folder (must refuse)", project_save.save_project(
            t6.session(), twin, True, root=ROOT, writer=t6.writer(), state=state, min_evidence="documented"))
        a7.note("save the bound scratch copy", project_save.save_project(
            t6.session(), flp, True, root=ROOT, writer=t6.writer(), state=state, min_evidence="documented"))
        record["unsaved_after_save"] = a7.state("project").get("unsaved_changes")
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
