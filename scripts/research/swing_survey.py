"""Read-only survey: which channels have a readable swing mix, by channel type. Usage: <out.json> <scratch.flp>"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import live_trial6 as t6  # noqa: E402
from fl_studio import tools  # noqa: E402

out, flp = sys.argv[1], sys.argv[2]
t6.bind_to_scratch(flp)
rows = []
for channel in tools.fl_state("channels")["result"]["channels"]:
    reply = tools.fl_state("channel_swing", {"channel": channel["index"], "index_scope": "global"})
    rows.append({"index": channel["index"], "type": channel.get("type"), "type_name": channel.get("type_name"),
                 "swing_raw": (reply.get("result") or {}).get("raw_value"),
                 "error": None if reply.get("ok") else (reply.get("message") or "")[-150:]})
    print(rows[-1])
Path(out).write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
