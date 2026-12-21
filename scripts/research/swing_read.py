"""Experiment E1 (read-only): what do the two main-shuffle reads return for a project whose FLP event 11 is known?

Usage: python scripts/research/swing_read.py <out.json> <scratch.flp under projects/_live-tests/>
FL must already run that scratch copy (launched with the file). Nothing is written to FL: the script binds to the
copy (launch proof + content signature), leaves write mode off and issues reads only.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import live_trial6 as t6  # noqa: E402
from fl_studio import tools  # noqa: E402
from fl_studio.flp.format import Project  # noqa: E402


def main():
    out, flp = sys.argv[1], sys.argv[2]
    if not t6.is_scratch(flp):
        print("refused: not a scratch copy under projects/_live-tests/")
        return 1
    path = (Path(flp) if Path(flp).is_absolute() else ROOT / flp).resolve()
    file_events = [value[0] for event, value in Project.parse(path.read_bytes()).events if event == 11]
    fingerprint = t6.bind_to_scratch(flp)
    record = {"experiment": "E1 main shuffle semantics", "file": path.name, "file_event_11": file_events,
              "bound": True, "reads": {}}
    for label, scope, args in (("shuffle_rec", "shuffle_rec", None), ("shuffle", "shuffle", None),
                               ("channel_swing_0", "channel_swing", {"channel": 0, "index_scope": "global"}),
                               ("channel_swing_1", "channel_swing", {"channel": 1, "index_scope": "global"}),
                               ("channel_swing_4", "channel_swing", {"channel": 4, "index_scope": "global"})):
        reply = tools.fl_state(scope, args) if args else tools.fl_state(scope)
        result = reply.get("result") or {}
        record["reads"][label] = {
            "ok": reply.get("ok"), "code": reply.get("code"), "message": (reply.get("message") or "")[:200],
            "result": {key: result.get(key) for key in ("raw_value", "from_midi_max", "native_max_assumed",
                                                        "shuffle_normalized", "get_swing", "get_swing_error",
                                                        "rec_offset", "channel", "observation_basis", "scope")
                       if key in result},
            "same_session": (reply.get("session") or {}).get("session_fingerprint") == fingerprint,
        }
    Path(out).write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(record, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
