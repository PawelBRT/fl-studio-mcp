"""Experiment E10 (scratch copy only): channels.rerollLoopStarterLoop on a copy of FL's factory template
"Launch Loop Starter.flp".

Usage: <out.json> <scratch.flp under projects/_live-tests/> [reroll]
Without "reroll": read-only survey (project, channels with their types and names, patterns).
With "reroll": additionally ONE reroll per sampler/audio channel through the guarded writer (in-process evidence
override, as in the other acceptance runs), with the channel list read before and after. Nothing is retried.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import live_trial6 as t6  # noqa: E402
from fl_studio import tools  # noqa: E402

KEYS = ("index", "type", "type_name", "name", "plugin", "selected", "muted", "volume", "channel_fingerprint")


def channels():
    reply = tools.fl_state("channels")
    return [{key: row.get(key) for key in KEYS} for row in reply["result"]["channels"]] if reply.get("ok") else reply


def main():
    out, flp = sys.argv[1], sys.argv[2]
    reroll = len(sys.argv) > 3 and sys.argv[3] == "reroll"
    if not t6.is_scratch(flp):
        print("refused: not a scratch copy")
        return 1
    record = {"file": Path(flp).name, "steps": []}
    try:
        t6.PINNED["fingerprint"] = t6.bind_to_scratch(flp)
        project = tools.fl_state("project")["result"]
        record["project"] = {key: project.get(key) for key in ("channel_count", "pattern_count", "tempo_bpm",
                                                               "unsaved_changes", "playing")}
        record["channels_before"] = channels()
        print("project:", record["project"])
        for row in record["channels_before"]:
            print("channel:", {k: v for k, v in row.items() if k != "channel_fingerprint"})
        if reroll:
            t6.ensure_write_mode()
            for row in record["channels_before"]:
                receipt = t6.writer().write(
                    "channels.rerollLoopStarterLoop", {"channel": row["index"], "index_scope": "global"},
                    t6.session(), {"channel_fingerprint": row["channel_fingerprint"]}, tool="fl_set",
                    min_evidence="documented")
                bridge = receipt.get("bridge_result") or {}
                step = {"channel": row["index"], "outcome": receipt.get("outcome"), "code": receipt.get("code"),
                        "verified": receipt.get("verified"), "message": (receipt.get("message") or "")[:300],
                        "dispatched": bridge.get("dispatched"), "warnings": bridge.get("warnings"),
                        "fingerprint_changed": bridge.get("before_channel_fingerprint") != bridge.get("after_channel_fingerprint")}
                record["steps"].append(step)
                print("reroll:", step)
                if receipt.get("outcome") == "unknown" or t6.latch():
                    break
            record["channels_after"] = channels()
        record["completed"] = True
    except Exception as exc:
        record["stopped"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
    finally:
        try:
            record["write_mode_off"] = tools.fl_write_mode(False, t6.session()).get("ok")
        except Exception as exc:
            record["write_mode_off"] = "failed: %s" % str(exc)[:150]
        record["latch"] = t6.latch()
        Path(out).write_text(json.dumps(record, indent=1, default=str) + "\n", encoding="utf-8")
        print("completed:", record.get("completed"), "stopped:", record.get("stopped"), "latch:", bool(record["latch"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
