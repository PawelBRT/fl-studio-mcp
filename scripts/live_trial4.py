"""Fourth live trial: fl_open_project, channel.solo_safe, the four documented-only operations, Gopher question mode.

Usage: python scripts/live_trial4.py <out.json> [--only a,b,c,d] [--open <b.flp>] [--back <a.flp>] [--gopher]
                                      [--keep-going]
NOT RUN by the author of this file; the supervisor runs it. Needs FL running with the Universal Bridge script, on a
SCRATCH project A that was freshly loaded and is CLEAN (unsaved_changes == 0). Never run it on the owner's project.

Sections (each skippable with --only, which lists the sections to RUN; d also needs --gopher):
  a OPEN        needs --open <scratch project B.flp> and --back <the .flp of the running project A> (both inside the
                workspace). fl_open_project B (expect a changed session fingerprint, signature_match=true and verified not false; verified stays null: FL exposes
                no project path), then A again,
                then LAST the refusal check: one guarded write (tempo +1) makes the project dirty, fl_open_project must
                answer PROJECT_DIRTY and launch nothing, the tempo is restored. The project STAYS dirty afterwards
                (it cannot be made clean without saving), so run section a first or accept that; b and c do not
                need a clean project.
  b SOLO_SAFE   mute one channel, channel.solo_safe on another (on, off); the muted channel must still be muted and
                every channel's mute/solo state must equal the state before the solo; the mute is then restored.
  c DOCUMENTED  the four documented-only operations through the writer's in-process min_evidence="documented" path
                (not reachable from any MCP tool): arrangement.add_markers (bar 5), channel.trigger_note,
                automation.record_value (mixer insert volume, restored), channels.rerollLoopStarterLoop (only when a
                Loop Starter channel exists). Each is wrapped so a failure does not stop the others; the full receipt
                is printed. add_markers has no read and no remove: discard the scratch project afterwards.
  d GOPHER      only with --gopher: status; when the panel is open, new_chat and ONE question (question mode), a bounded
                poll for the reply (printed as untrusted text), then fl_state project must show the same
                unsaved_changes and undo count. No action mode here.

Rules as in trials 2 and 3: write mode is switched off at the start and at the end, restores are read back, the first
unexpected step stops the section (best-effort restore), nothing is saved. Helpers come from scripts/live_trial2.py.
"""
import json
import sys
import time

import live_trial2 as t2
from live_trial2 import (StepStop, W, check, discover, finish, log, read, session, state, step, tools, track,
                         undo_stack, unwind)

SECTIONS = "abcd"
RESULTS = {}
ROWS = ["a.open_B", "a.open_A_back", "a.refuse_dirty", "b.solo_safe", "c.arrangement.add_markers",
        "c.channel.trigger_note", "c.automation.record_value", "c.channels.rerollLoopStarterLoop", "d.gopher_question"]
log["script_verified"] = {}


# ------------------------------------------------------------------ helpers

def mark(row, value):
    RESULTS[row] = value
    print(f"RESULT {row}: {value}")


def skip(row, reason):
    mark(row, f"skipped({reason})")


def verified(group, name, condition, **info):
    log["script_verified"].setdefault(group, []).append({"check": name, "script_verified": bool(condition), **info})
    return check(f"{group}: {name}", condition, **info)


def ensure_write_mode():
    """A project load resets the bridge's write mode, so every writing block asks first."""
    if read("connection").get("verified_writes_enabled") is not True:
        step("enable write mode", tools.fl_write_mode(True, session()))
    state["write_mode_on"] = True


def channels():
    return read("channels")["channels"]


def mixer_tracks():
    return read("mixer", {"only_used": True})["tracks"]


def strip_peaks(value):
    if isinstance(value, dict):
        return {k: strip_peaks(v) for k, v in value.items() if "peak" not in k.lower()}
    if isinstance(value, list):
        return [strip_peaks(v) for v in value]
    return value


def snapshot():
    """Everything the documented operations must not disturb (peaks removed)."""
    project = read("project")
    return {"project": {k: project.get(k) for k in ("unsaved_changes", "undo_history_count", "tempo_bpm", "playing",
                                                    "recording", "channel_count", "pattern_count")},
            "channels": strip_peaks(channels()), "mixer": strip_peaks(mixer_tracks())}


def diff(before, after):
    out = []
    for key in before:
        if json.dumps(before[key], sort_keys=True, default=str) != json.dumps(after[key], sort_keys=True, default=str):
            out.append(key)
    return out


def states():
    return {c["index"]: (bool(c.get("muted")), bool(c.get("solo"))) for c in channels()}


def channel_row(index):
    return next(c for c in channels() if c["index"] == index)


def describe_project():
    p = read("project")
    names = sorted(c["name"] for c in channels())
    return {"title": p.get("project_title"), "tempo": p.get("tempo_bpm"), "channels": p.get("channel_count"),
            "patterns": p.get("pattern_count"), "unsaved": p.get("unsaved_changes"), "names": names}


# ------------------------------------------------------------------ a) OPEN

def open_step(label, path, old_session):
    receipt = tools.fl_open_project(path, old_session)
    print("OPEN RECEIPT (verbatim):", json.dumps(receipt, default=str, ensure_ascii=False))
    step(label, receipt)  # expects ok=True (applied, content signature matches; identity itself is unproven)
    verified("a_open", f"{label}: session fingerprint changed", receipt.get("new_session_fingerprint") != old_session,
             old=old_session, new=receipt.get("new_session_fingerprint"))
    verified("a_open", f"{label}: content signature matches the file (verified stays null, identity_proof none)",
             receipt.get("signature_match") is True and receipt.get("verified") is None
             and receipt.get("identity_proof") == "none", comparison=receipt.get("comparison"))
    return receipt


def section_open(found, opts):
    if not opts.get("open") or not opts.get("back"):
        for row in ROWS[:3]:
            skip(row, "needs --open <B.flp> and --back <A.flp>")
        return
    project = read("project")
    check("a: start with a clean project A", project.get("unsaved_changes") == 0, unsaved=project.get("unsaved_changes"),
          note="load the scratch project A afresh; earlier trials leave it dirty")
    check("a: transport idle", not project.get("playing") and not project.get("recording"))
    start = describe_project()
    log["sections"]["a_open"] = {"A_before": start}
    print("A before:", start)
    old = session()

    RESULTS["a.open_B"] = "in progress"
    try:
        receipt = open_step("open B", opts["open"], old)
    except StepStop:
        mark("a.open_B", "FAILED: " + str(log["steps"][-1].get("result", {}).get("code")))
        raise
    mark("a.open_B", "applied; verified")
    b_state = describe_project()
    log["sections"]["a_open"]["B_live"] = b_state
    print("B live:", b_state)
    verified("a_open", "B differs from A (tempo, channels or names)",
             (b_state["tempo"], b_state["channels"], b_state["names"]) != (start["tempo"], start["channels"], start["names"]),
             a=start, b=b_state)

    RESULTS["a.open_A_back"] = "in progress"
    try:
        open_step("open A again", opts["back"], receipt["new_session_fingerprint"])
    except StepStop:
        mark("a.open_A_back", "FAILED: " + str(log["steps"][-1].get("result", {}).get("code")))
        raise
    back = describe_project()
    log["sections"]["a_open"]["A_after"] = back
    verified("a_open", "A reloaded equals A before", (back["tempo"], back["channels"], back["names"]) ==
             (start["tempo"], start["channels"], start["names"]), before=start, after=back)
    mark("a.open_A_back", "applied; verified")

    # refusal check LAST: the guarded write makes the project dirty for good
    RESULTS["a.refuse_dirty"] = "in progress"
    ensure_write_mode()
    old_tempo = read("project")["tempo_bpm"]

    def tempo(value):
        return lambda: W(tools.fl_transport, "transport.tempo", {"tempo_bpm": value}, {"tempo_bpm": read("project")["tempo_bpm"]})
    step("make the project dirty: tempo +1", tempo(old_tempo + 1)())
    undo_stack.append(("tempo restore", tempo(old_tempo)))
    reads_before = read("history")
    refusal = tools.fl_open_project(opts["open"], session())
    print("REFUSAL RECEIPT (verbatim):", json.dumps(refusal, default=str, ensure_ascii=False))
    ok = refusal.get("code") == "PROJECT_DIRTY" and refusal.get("outcome") == "refused"
    log["steps"].append({"step": "fl_open_project on a dirty project", "as_expected": ok, "result": refusal})
    after = read("project")
    verified("a_open", "nothing launched: same title and session", after.get("project_title") == start["title"]
             and session() == refusal["guards"]["session_fingerprint"], title=after.get("project_title"))
    step("restore tempo", undo_stack.pop()[1]())
    verified("a_open", "tempo restored", abs(read("project")["tempo_bpm"] - old_tempo) <= 1e-3)
    print(f"NOTE: the project now has unsaved changes (undo count {read('history')} vs {reads_before}); "
          "it stays dirty. Reload a scratch copy before the next trial.")
    mark("a.refuse_dirty", "refused(PROJECT_DIRTY)" if ok else f"UNEXPECTED {refusal.get('code')}")
    if not ok:
        raise StepStop("refusal check")


# ------------------------------------------------------------------ b) SOLO_SAFE

def section_solo(found, opts):
    found = discover()
    rows = found["channels"]
    free = [c["index"] for c in rows if not c.get("muted") and not c.get("solo")]
    if len(free) < 2 or len(rows) < 3:
        skip("b.solo_safe", "needs three channels with two unmuted ones")
        return
    muted_ch, solo_ch = free[0], free[-1]
    log["sections"]["b_solo"] = {"muted_channel": muted_ch, "solo_channel": solo_ch, "channels": len(rows)}
    print(f"NOTE solo section: mute channel {muted_ch}, solo channel {solo_ch}")
    ensure_write_mode()
    RESULTS["b.solo_safe"] = "in progress"
    before = states()

    def mute(flag):
        def run():
            row = channel_row(muted_ch)
            return W(tools.fl_set, "channel.mix", {"channel": muted_ch, "index_scope": "global", "muted": flag},
                     {"channel_fingerprint": row["channel_fingerprint"], "muted": bool(row["muted"])})
        return run

    def solo(flag):
        return lambda: tools.fl_set("channel.solo_safe", {"channel": solo_ch, "soloed": flag}, session())

    step(f"mute channel {muted_ch}", mute(True)())
    undo_stack.append(("unmute (restore)", mute(False)))
    mid = states()
    verified("b_solo", "the muted channel reads muted", mid[muted_ch][0] is True)
    on = solo(True)()
    print("SOLO ON RECEIPT (verbatim):", json.dumps(on, default=str, ensure_ascii=False))
    step("channel.solo_safe on", on)
    undo_stack.append(("solo_safe off (restore)", solo(False)))
    during = states()
    log["sections"]["b_solo"]["during_solo"] = {str(k): v for k, v in during.items()}
    verified("b_solo", "target reads solo while on", during[solo_ch][1] is True, now=during[solo_ch])
    off = solo(False)()
    print("SOLO OFF RECEIPT (verbatim):", json.dumps(off, default=str, ensure_ascii=False))
    step("channel.solo_safe off", off)
    undo_stack.pop()
    after = states()
    verified("b_solo", "muted channel still muted", after[muted_ch][0] is True, now=after[muted_ch])
    differing = sorted(i for i in mid if after.get(i) != mid[i])
    verified("b_solo", "every channel's mute/solo equals the state before the solo", not differing, differing=differing,
             mid={str(k): v for k, v in mid.items()}, after={str(k): v for k, v in after.items()})
    step(f"unmute channel {muted_ch}", mute(False)())
    undo_stack.pop()
    final = states()
    verified("b_solo", "all states equal the state before the section", final == before,
             differing=sorted(i for i in before if final.get(i) != before[i]))
    verified("b_solo", "solo memory entry deleted", not (tools._get_default_writer().state_dir / "solo-memory.json").exists()
             or session() not in json.loads((tools._get_default_writer().state_dir / "solo-memory.json")
                                            .read_text(encoding="utf-8"))["entries"])
    mark("b.solo_safe", "applied; verified")


# ------------------------------------------------------------------ c) DOCUMENTED operations

def documented(row, tool_name, operation, args, before, unchanged_check=True):
    """One documented-only write through the writer's in-process min_evidence path; full receipt printed."""
    RESULTS[row] = "in progress"
    snap = snapshot() if unchanged_check else None
    receipt = tools._get_default_writer().write(operation, args, session(), before, tool=tool_name,
                                                min_evidence="documented")
    print(f"{row} RECEIPT (verbatim):", json.dumps(receipt, default=str, ensure_ascii=False))
    log["steps"].append({"step": row, "as_expected": bool(receipt.get("ok")), "result": receipt})
    after = snapshot() if unchanged_check else None
    changed = diff(snap, after) if snap else None
    log["script_verified"].setdefault(row, []).append({"changed_groups_after": changed})
    print(f"{row}: outcome={receipt.get('outcome')} code={receipt.get('code')} verified={receipt.get('verified')} "
          f"changed_groups={changed}")
    return receipt, snap, after, changed


def c_markers(found):
    ppb = read("project").get("pulses_per_bar") or 4 * (read("project").get("ppq") or 96)
    ticks = 4 * ppb  # the start of bar 5
    receipt, snap, after, changed = documented("c.arrangement.add_markers", "fl_patterns", "arrangement.add_markers",
                                               {"markers": [{"time_ticks": ticks, "name": "LT4 marker"}]}, None)
    mark("c.arrangement.add_markers", f"{receipt.get('outcome')}({receipt.get('code') or 'ok'}); verified="
         f"{receipt.get('verified')}; bridge_verified={receipt.get('bridge_verified')}; changed={changed}; "
         f"undo {snap['project']['undo_history_count']}->{after['project']['undo_history_count']}; "
         f"no marker read exists, the marker stays in the scratch project")


def c_trigger(found):
    sampler = found["sampler"]
    if sampler is None:
        return skip("c.channel.trigger_note", "no sampler channel")
    row = channel_row(sampler["index"])
    receipt, *_rest, changed = documented(
        "c.channel.trigger_note", "fl_set", "channel.trigger_note",
        {"channel": row["index"], "index_scope": "global", "note": 60, "velocity": 90, "duration_ms": 200},
        {"channel_fingerprint": row["channel_fingerprint"]})
    mark("c.channel.trigger_note", f"{receipt.get('outcome')}({receipt.get('code') or 'ok'}); verified="
         f"{receipt.get('verified')}; changed={changed}; audible: not checked by this script")


def c_automation(found):
    s = found["scratch"]
    if s is None:
        return skip("c.automation.record_value", "no scratch insert")
    old = track(s)["volume"]
    new = old - 0.05 if old >= 0.1 else old + 0.05
    receipt, *_rest, changed = documented(
        "c.automation.record_value", "fl_set", "automation.record_value",
        {"target_kind": "mixer", "target_index": s, "property": "volume", "value_normalized": new}, {"value": old},
        unchanged_check=False)
    now = track(s)["volume"]
    moved = abs(now - old) > 1e-3
    print(f"NOTE automation.record_value: insert {s} volume {old:.4f} -> {now:.4f} (requested {new:.4f})")
    restored = None
    if moved:
        info = track(s)
        step(f"restore insert {s} volume", W(tools.fl_set, "mixer.volume", {"track": s, "value": old},
                                           {"value": info["volume"], "mixer_target": t2.mixer_target(info)}))
        restored = abs(track(s)["volume"] - old) <= 5e-3
        verified("c_automation", "volume restored", restored, now=track(s)["volume"], was=old)
    mark("c.automation.record_value", f"{receipt.get('outcome')}({receipt.get('code') or 'ok'}); verified="
         f"{receipt.get('verified')}; value_moved={moved}; restored={restored}")


def c_reroll(found):
    loop = next((c for c in found["channels"] if "loop starter" in json.dumps(c, default=str).lower()), None)
    if loop is None:
        return skip("c.channels.rerollLoopStarterLoop", "no Loop Starter channel in the project")
    row = channel_row(loop["index"])
    receipt, *_rest, changed = documented(
        "c.channels.rerollLoopStarterLoop", "fl_set", "channels.rerollLoopStarterLoop",
        {"channel": row["index"], "index_scope": "global"}, {"channel_fingerprint": row["channel_fingerprint"]})
    mark("c.channels.rerollLoopStarterLoop", f"{receipt.get('outcome')}({receipt.get('code') or 'ok'}); verified="
         f"{receipt.get('verified')}; changed={changed}; the loop itself is not observable here")


def section_documented(found, opts):
    found = discover()
    ensure_write_mode()
    for name, block in (("add_markers", c_markers), ("trigger_note", c_trigger), ("record_value", c_automation),
                        ("rerollLoopStarterLoop", c_reroll)):
        try:
            block(found)
        except Exception as exc:  # noqa: BLE001 - a failure must not stop the other operations
            row = next(r for r in ROWS if r.endswith(name))
            mark(row, f"error: {type(exc).__name__}: {exc}")
            log["steps"].append({"step": f"c {name} raised", "error": f"{type(exc).__name__}: {exc}"})
            if tools.fl_write_ack(None).get("latch"):
                print("NOTE: the write latch is set; the remaining documented operations will be refused")


# ------------------------------------------------------------------ d) GOPHER (question mode only)

def section_gopher(found, opts):
    if not opts.get("gopher"):
        return skip("d.gopher_question", "needs --gopher")
    status = tools.gopher_ask({"action": "status"})
    print("GOPHER STATUS (verbatim):", json.dumps(status, default=str, ensure_ascii=False))
    log["steps"].append({"step": "gopher status", "result": status})
    if not status.get("ok") or not status.get("panel_open"):
        return skip("d.gopher_question", f"panel not available (ok={status.get('ok')} panel_open={status.get('panel_open')})")
    before = read("project")
    marks = {k: before.get(k) for k in ("unsaved_changes", "undo_history_count")}
    fresh = tools.gopher_ask({"action": "new_chat"})
    print("GOPHER NEW CHAT:", json.dumps(fresh, default=str, ensure_ascii=False))
    log["steps"].append({"step": "gopher new_chat", "result": fresh})
    if not fresh.get("ok"):
        return mark("d.gopher_question", f"new_chat failed: {fresh.get('code')}")
    answer = tools.gopher_ask({"action": "ask", "mode": "question", "timeout_s": 30,
                               "message": "How many channels are in this project? Do not change anything."})
    print("GOPHER ASK (verbatim):", json.dumps(answer, default=str, ensure_ascii=False))
    log["steps"].append({"step": "gopher ask", "result": answer})
    request_id = answer.get("request_id")
    polls = 0
    while answer.get("ok") and answer.get("status") == "pending" and polls < 4:  # bounded: 4 x 30 s
        polls += 1
        answer = tools.gopher_ask({"action": "reply", "wait_s": 30, **({"request_id": request_id} if request_id else {})})
        print(f"GOPHER REPLY poll {polls}:", json.dumps(answer, default=str, ensure_ascii=False))
        log["steps"].append({"step": f"gopher reply {polls}", "result": answer})
    print("UNTRUSTED GOPHER TEXT:", json.dumps(answer.get("answer_lines") or answer.get("answer") or answer.get("reply"),
                                               default=str, ensure_ascii=False))
    after = read("project")
    unchanged = {k: after.get(k) for k in marks} == marks
    verified("d_gopher", "unsaved_changes and undo count unchanged", unchanged, before=marks,
             after={k: after.get(k) for k in marks})
    if answer.get("status") == "awaiting_approval":
        print("NOTE: Gopher waits for an approval; this script never clicks it. The user must decide in the panel.")
    elif request_id and answer.get("status") in ("completed", "failed") and unchanged:
        resolved = tools.gopher_ask({"action": "resolve", "request_id": request_id, "project_checked": True,
                                     "note": "live_trial4 question; project state compared"})
        log["steps"].append({"step": "gopher resolve", "result": resolved})
        print("GOPHER RESOLVE:", json.dumps(resolved, default=str, ensure_ascii=False))
    mark("d.gopher_question", f"status={answer.get('status')}; project_unchanged={unchanged}")
    if not unchanged:
        raise StepStop("project changed during a Gopher question")


# ------------------------------------------------------------------ main

SECTION_FUNCTIONS = {"a": ("OPEN", section_open), "b": ("SOLO_SAFE", section_solo), "c": ("DOCUMENTED", section_documented),
                     "d": ("GOPHER", section_gopher)}


def print_table():
    width = max(len(r) for r in ROWS)
    print("\nrow".ljust(width + 2) + " -> result")
    for row in ROWS:
        print(f"{row.ljust(width)} -> {RESULTS.get(row, 'not reached')}")
    log["table"] = {row: RESULTS.get(row, "not reached") for row in ROWS}


def parse(flags):
    opts = {"gopher": "--gopher" in flags, "keep_going": "--keep-going" in flags}
    for name in ("open", "back"):
        if f"--{name}" in flags:
            index = flags.index(f"--{name}") + 1
            if index >= len(flags) or flags[index].startswith("--"):
                print(f"--{name} needs a path")
                sys.exit(1)
            opts[name] = flags[index]
    only = SECTIONS
    if "--only" in flags:
        only = "".join(part.strip() for part in flags[flags.index("--only") + 1].split(","))
        if not only or set(only) - set(SECTIONS):
            print("--only takes letters from", SECTIONS)
            sys.exit(1)
    return opts, only


def main():
    argv = sys.argv[1:]
    if not argv or argv[0].startswith("--"):
        print(__doc__)
        sys.exit(1)
    opts, only = parse(argv[1:])
    log["sections_run"] = only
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
    exit_code = 0
    try:
        step("start with write mode off", tools.fl_write_mode(False, session()))
        before = read("project")
        log["before"] = {k: before.get(k) for k in ("project_title", "unsaved_changes", "undo_history_count", "tempo_bpm",
                                                    "playing", "recording", "channel_count")}
        found = discover()
        for letter in only:
            name, function = SECTION_FUNCTIONS[letter]
            print(f"=== section {letter} {name}")
            try:
                function(found, opts)
                log["sections"].setdefault(f"{letter}_status", "ok")
            except StepStop as exc:
                exit_code = 2
                log["sections"][f"{letter}_status"] = f"stopped at: {exc}"
                print(f"SECTION {letter} STOPPED at: {exc}")
                unwind()
                if not opts["keep_going"]:
                    break
            except Exception as exc:  # noqa: BLE001 - a script bug must not leave state changed
                exit_code = 2
                log["sections"][f"{letter}_status"] = f"error: {type(exc).__name__}: {exc}"
                print(f"SECTION {letter} ERROR {type(exc).__name__}: {exc}")
                unwind()
                if not opts["keep_going"]:
                    break
    except StepStop as exc:
        exit_code = 2
        print("STOPPED at:", exc)
        unwind()
    except Exception as exc:  # noqa: BLE001
        exit_code = 2
        print(f"ERROR {type(exc).__name__}: {exc}")
        unwind()
    finally:
        try:
            result = tools.fl_write_mode(False, session())
            log["steps"].append({"step": "final: disable write mode", "result": result})
            print(f"{'PASS' if result.get('ok') else 'STOP'} final disable write mode: ok={result.get('ok')} code={result.get('code')}")
            if not result.get("ok"):
                exit_code = 2
        except Exception as exc:  # noqa: BLE001
            print(f"STOP final disable write mode failed: {type(exc).__name__}: {exc}")
            exit_code = 2
        try:
            after = read("project")
            log["after"] = {k: after.get(k) for k in ("project_title", "unsaved_changes", "undo_history_count", "tempo_bpm",
                                                      "playing", "recording", "channel_count")}
            print("after:", log["after"], "latch:", tools.fl_write_ack(None))
        except Exception as exc:  # noqa: BLE001
            print(f"final read failed: {type(exc).__name__}: {exc}")
        print_table()
    finish(exit_code)


if __name__ == "__main__":
    main()
