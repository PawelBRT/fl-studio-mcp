"""Experiment E9 (scratch copy): channel.swing on a channel OUTSIDE the displayed channel group (global index 15).

Usage: <out.json> <scratch.flp>. Through the guarded writer; every channel's swing is read before, after and after
the restore, so a write that hit another channel (group-relative indexing) would show.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import live_trial6 as t6  # noqa: E402
import acceptance7 as a7  # noqa: E402
from fl_studio import tools  # noqa: E402


def survey():
    return [a7.swing(row["index"]) for row in a7.state("channels")["channels"]]


out, flp = sys.argv[1], sys.argv[2]
t6.PINNED["fingerprint"] = t6.bind_to_scratch(flp)
record = a7.record
t6.ensure_write_mode()
try:
    record["before"] = survey()
    target = {"channel": 15, "index_scope": "global"}
    a7.write("channel 15 swing 0.5", "channel.swing", "fl_set", dict(target, swing=0.5), {"swing_raw": record["before"][15]})
    record["after"] = survey()
    a7.write("channel 15 restore", "channel.swing", "fl_set", dict(target, swing=record["before"][15] / 128.0), {"swing_raw": 64})
    record["restored"] = survey()
    record["only_channel_15_changed"] = [i for i, (x, y) in enumerate(zip(record["before"], record["after"])) if x != y] == [15]
    record["completed"] = True
except Exception as exc:
    record["stopped"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
finally:
    record["write_mode_off"] = tools.fl_write_mode(False, t6.session()).get("ok")
    record["latch"] = t6.latch()
    Path(out).write_text(json.dumps(record, indent=1, default=str) + "\n", encoding="utf-8")
    print({key: record.get(key) for key in ("after", "only_channel_15_changed", "completed", "stopped", "latch")})
