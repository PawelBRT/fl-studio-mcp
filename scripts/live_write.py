"""Live acceptance of the guarded write stack on a SCRATCH project (see docs/evidence/).

Usage: python scripts/live_write.py <out.json>. Every write is restored; stops at the first doubt.
"""
import json, sys, time
from fl_studio import tools

log = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": []}

def step(name, result, expect_ok=None, expect_code=None):
    ok = (expect_ok is None or result.get("ok") is expect_ok) and (expect_code is None or result.get("code") == expect_code)
    log["steps"].append({"step": name, "as_expected": ok, "result": result})
    print(f"{'PASS' if ok else 'STOP'} {name}: ok={result.get('ok')} outcome={result.get('outcome')} "
          f"code={result.get('code')} verified={result.get('verified')} {(result.get('message') or '')[:160]}")
    if not ok:
        finish(2)
    return result

def finish(code):
    json.dump(log, open(sys.argv[1], "w", encoding="utf-8"), indent=1, default=str)
    sys.exit(code)

def read(scope, args=None):
    answer = tools.fl_state(scope, args, None)  # full result: internal inspection, not a model-facing view
    if not answer.get("ok"):
        step(f"read {scope}", answer, expect_ok=True)
    return answer

conn = None
for attempt in range(1, 6):  # a fresh process can miss the bridge's hello; reads are safe to repeat
    conn = tools.fl_state("connection")
    log["steps"].append({"step": f"connect attempt {attempt}", "as_expected": bool(conn.get("ok")), "code": conn.get("code")})
    print(f"connect attempt {attempt}: ok={conn.get('ok')} {conn.get('code') or ''}")
    if conn.get("ok"):
        break
    time.sleep(3)
if not conn.get("ok"):
    finish(2)
session = conn["session"]["session_fingerprint"]
step("start with write mode off", tools.fl_write_mode(False, session), expect_ok=True)
before_project = read("project")["result"]
log["project_title_check"] = {"unsaved_changes": before_project["unsaved_changes"], "undo": before_project["undo_history_count"]}
track = read("mixer_track", {"track": 1})["result"]
target = {"track_index": 1, "name": track["name"], "color_rgba": track["color"] & 0xFFFFFFFF}
eb = {"volume_db": track["volume_db"], "mixer_target": target}

step("write refused while write mode is off",
     tools.fl_set("mixer.volume_db", {"track": 1, "volume_db": -3.0}, session, eb), expect_ok=False, expect_code="WRITE_MODE_OFF")
step("enable write mode", tools.fl_write_mode(True, session), expect_ok=True)
step("wrong expected_before is refused",
     tools.fl_set("mixer.volume_db", {"track": 1, "volume_db": -3.0}, session, dict(eb, volume_db=-20.0)), expect_ok=False)
unchanged = read("mixer_track", {"track": 1})["result"]["volume_db"]
step("value unchanged after refusal", {"ok": abs(unchanged - track["volume_db"]) < 0.05, "value": unchanged}, expect_ok=True)
step("mixer volume_db 0 -> -3", tools.fl_set("mixer.volume_db", {"track": 1, "volume_db": -3.0}, session, eb), expect_ok=True)
step("mixer volume_db restore", tools.fl_set("mixer.volume_db", {"track": 1, "volume_db": track["volume_db"]}, session,
                                             {"volume_db": -3.0, "mixer_target": target}), expect_ok=True)
tempo = before_project["tempo_bpm"]
step("tempo +1", tools.fl_transport("transport.tempo", {"tempo_bpm": tempo + 1}, session, {"tempo_bpm": tempo}), expect_ok=True)
step("tempo restore", tools.fl_transport("transport.tempo", {"tempo_bpm": tempo}, session, {"tempo_bpm": tempo + 1}), expect_ok=True)
channel = read("channels")["result"]["channels"][0]
ceb = {"channel_fingerprint": channel["channel_fingerprint"], "volume_normalized": channel["volume"]}
step("channel volume -> 0.5", tools.fl_set("channel.mix", {"channel": 0, "index_scope": "global", "volume": 0.5}, session, ceb), expect_ok=True)
changed = read("channels")["result"]["channels"][0]  # the fingerprint may cover the volume: read it again
step("channel volume restore", tools.fl_set("channel.mix", {"channel": 0, "index_scope": "global", "volume": channel["volume"]}, session,
                                            {"channel_fingerprint": changed["channel_fingerprint"], "volume_normalized": changed["volume"]}), expect_ok=True)
step("disable write mode", tools.fl_write_mode(False, session), expect_ok=True)
after = read("project")["result"]
log["after"] = {"unsaved_changes": after["unsaved_changes"], "undo": after["undo_history_count"], "tempo": after["tempo_bpm"]}
print("after:", log["after"], "latch:", tools.fl_write_ack(None))
finish(0)
