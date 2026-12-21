"""Read every fl_state scope from a running FL Studio (read-only) and save the answers.

Usage: python scripts/live_read.py <out.json>   (needs FL_BRIDGE_ENABLE_MIDI=1 and FL_BRIDGE_MIDI_PORT)
"""
import json, sys, time
from fl_studio import tools, registry, write_rules

ARGS = {  # minimal arguments for scopes that need a target
    "mixer_track": {"track": 1}, "sequencer": {"pattern": 1, "channel": 0, "index_scope": "global"},
}
out = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "catalogue_sha256": write_rules.source_sha256(), "scopes": {}}
first = tools.fl_state("connection")
out["scopes"]["connection"] = first
print("connection", first.get("ok"), first.get("code"), (first.get("message") or "")[:200])
if first.get("ok"):
    print(" session", first["session"])
    scopes = [op.name.split("fl.state.")[1] for op in registry.operations() if op.name.startswith("fl.state.")]
    for scope in scopes:
        if scope == "connection":
            continue
        answer = tools.fl_state(scope, ARGS.get(scope), None)
        out["scopes"][scope] = answer
        size = len(json.dumps(answer.get("result"), default=str)) if answer.get("ok") else 0
        print(f"{scope:18} ok={answer.get('ok')} {answer.get('code') or ''} {(answer.get('message') or '')[:110]} bytes={size}")
json.dump(out, open(sys.argv[1], "w", encoding="utf-8"), indent=1, default=str)
