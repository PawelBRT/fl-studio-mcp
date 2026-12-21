"""Live trial of fl_edit_project (docs/EDIT-LOOP.md): notes and a playlist clip in the OPEN project.

Usage: python scripts/live_edit_loop.py <out.json> --project <the .flp that is open in FL, inside the workspace>
NOT RUN by the author of this file; the supervisor runs it. Needs FL running with the Universal Bridge script and the
project open, SAVED (a project file on disk) and idle (transport stopped). Use a COPY under projects/_live-tests/, never
the owner's project: the run saves a new version next to it, writes an edited file next to that and LOADS the edited
file into the running FL (undo history is lost, plug-in windows close, the session fingerprint changes).

Steps: connect; enable write mode; dry run (offline, touches nothing); real run (one 1-bar pattern of four notes
on the first plug-in generator channel with a unique name + one clip on a free playlist track); print the receipt;
disable write mode at the end. The first unexpected result stops the run. Nothing is retried; after an unknown outcome
the write latch is shown and left alone for the supervisor.
"""
import json
import sys
import time
from pathlib import Path

from fl_studio import tools
from fl_studio.flp import format as flp_format

log = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": []}


def finish(code):
    json.dump(log, open(sys.argv[1], "w", encoding="utf-8"), indent=1, default=str)
    sys.exit(code)


def record(name, result, ok):
    log["steps"].append({"step": name, "as_expected": ok, "result": result})
    print(f"{'PASS' if ok else 'STOP'} {name}: ok={result.get('ok')} outcome={result.get('outcome')} "
          f"code={result.get('code')} verified={result.get('verified')} {(result.get('message') or '')[:200]}")
    return ok


def read(scope, args=None):
    answer = tools.fl_state(scope, args, None)  # full result: internal inspection, not a model-facing view
    if not answer.get("ok"):
        record(f"read {scope}", answer, False)
        finish(2)
    return answer


def session():
    return read("connection")["session"]["session_fingerprint"]


def main():
    argv = sys.argv[1:]
    if len(argv) != 3 or argv[1] != "--project":
        print(__doc__)
        sys.exit(64)
    project_path = Path(argv[2])
    root = tools.WORKSPACE_ROOT
    flp = flp_format.Project.parse((project_path if project_path.is_absolute() else root / project_path).read_bytes())
    used_tracks = {item.track + 1 for item in flp.playlist()}
    free_track = max(used_tracks, default=0) + 1
    exit_code = 0
    try:
        before = read("project")["result"]
        log["before"] = {k: before.get(k) for k in ("project_title", "unsaved_changes", "playing", "recording",
                                                    "safe_to_edit", "channel_count", "pattern_count", "tempo_bpm")}
        print("before:", log["before"])
        channels = read("channels")["result"]["channels"]
        names = [c["name"] for c in channels]
        generator = next((c for c in channels if c.get("type_name") != "sampler" and c.get("plugin")
                          and names.count(c["name"]) == 1), None)
        if generator is None:
            record("find a plug-in generator channel", {"ok": False, "message": "no uniquely named generator"}, False)
            finish(2)
        print(f"generator channel: index {generator['index']} (name hidden in the log), free track {free_track}")
        log["target"] = {"channel_index": generator["index"], "free_track": free_track}
        request = {"project_flp": str(project_path), "dry_run": True,
                   "patterns": [{"id": "p1", "channel_name": generator["name"],
                                 "notes": [{"start_beats": b, "length_beats": 1, "key": 60 + 2 * b, "velocity": 100}
                                           for b in range(4)]}],
                   "clips": [{"pattern": "p1", "track": free_track, "bar_start": 1, "bars": 1}]}
        # 1. write mode ON (saving needs it; the load at the end switches it off again)
        mode = tools.fl_write_mode(True, session())
        if not record("enable write mode", mode, bool(mode.get("ok"))):
            finish(2)
        # 2. dry run
        dry = tools.fl_edit_project(request, session())
        print("DRY RUN RECEIPT (verbatim):", json.dumps(dry, default=str, ensure_ascii=False))
        if not record("dry run", dry, bool(dry.get("ok")) and dry.get("outcome") == "dry_run"):
            finish(2)
        # 3. the real run
        started = session()
        real = tools.fl_edit_project(dict(request, dry_run=False), started)
        print("REAL RUN RECEIPT (verbatim):", json.dumps(real, default=str, ensure_ascii=False))
        ok = bool(real.get("ok")) and real.get("outcome") == "applied" and real.get("verified") is not False
        record("real run", real, ok)
        if not ok:
            exit_code = 2
        else:
            after = read("project")["result"]
            log["after_load"] = {k: after.get(k) for k in ("project_title", "unsaved_changes", "channel_count",
                                                           "pattern_count", "tempo_bpm")}
            print("after load:", log["after_load"], "| session changed:", session() != started,
                  "| write mode after load:", real.get("write_mode_after_load"))
    except Exception as exc:  # noqa: BLE001 - report, never retry
        exit_code = 2
        print(f"ERROR {type(exc).__name__}: {exc}")
    finally:
        try:
            result = tools.fl_write_mode(False, session())
            log["steps"].append({"step": "final: disable write mode", "result": result})
            print(f"final disable write mode: ok={result.get('ok')} code={result.get('code')} "
                  "(a refusal is fine when the load already switched it off)")
        except Exception as exc:  # noqa: BLE001
            print(f"final disable write mode failed: {type(exc).__name__}: {exc}")
        try:
            print("latch:", tools.fl_write_ack(None))
        except Exception as exc:  # noqa: BLE001
            print(f"latch read failed: {type(exc).__name__}: {exc}")
    finish(exit_code)


if __name__ == "__main__":
    main()
