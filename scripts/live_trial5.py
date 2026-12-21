"""Fifth live trial: automation.record composite, stepped plugin.param_option experiment, Gopher deny + resolve.

Usage: python scripts/live_trial5.py <out.json> [--only a,b,c] [--gopher] [--keep-going] [--change-only (b: only the change_to_other/change_back rows)]
NOT RUN by the author of this file; the supervisor runs it. SCRATCH COPY ONLY: a copy of a project under
projects/_live-tests/20261115/ that is open in FL (Universal Bridge script running). Never run it on the owner's
project (AGENTS.md rule 1). FL must be running; no desktop input is used except Gopher open_panel (the owner's
single exception, section c only, only when the panel is closed).

Environment: FL_BRIDGE_TIMEOUT=120 (set by the supervisor; section b logs the value and warns when it is missing).
PYTHONPATH must contain the repo root and scripts/ (scripts/ is added automatically when run as a script).

Sections (each skippable with --only, which lists the sections to RUN; c also needs --gopher):
  a AUTOMATION  the fl_set "automation.record" composite ONCE on a mixer insert volume (scratch insert; value 0.5, or
                0.3 when the insert already sits near 0.5). Needs: FL stopped (not playing, not recording),
                safe_to_edit, no write latch. Order inside the composite: precount off (only if on) -> play -> record on
                -> record_value -> record off -> stop -> precount restore. The whole receipt and each step are logged.
                Afterwards: transport, recording, precount and insert volume are read back. If the stack latched
                (record_value cannot be read back by the bridge) the latch is logged and cleared with fl_write_ack ONLY
                when the independent reads match expectations; otherwise the script stops. The insert volume is put back
                (mixer.volume), then fl_save_version writes a NEW version (never overwrites) and the new file path is
                logged so the supervisor can diff event 223 offline. Leaves: a dirty-then-saved project, one automation
                clip in the playlist, a new .flp file.
  b PARAM_OPTION  stepped plugin.param_option experiment of docs/BLOCKED-OPERATIONS-ANALYSIS.md section 1.6. Reaches the
                operation through the writer's in-process min_evidence="documented" path (no MCP tool exposes it).
                Target: first channel generator that reports a parameter whose display is text (FLEX param 37 preferred);
                control E1 first on a mixer effect with a text parameter when one exists (steps 8), then the channel
                parameter with steps 2, 8, 16, 64 (each only when the previous one returned ok and the display matched).
                Before and after every call: bridge ping + parameter read; every call is timed. The first timeout /
                unknown / non-verified result stops the section (nothing is retried, nothing restored). The original
                value is put back (plugin.param) after a verified step. Leaves: undo points, a possibly changed
                parameter if a step failed (write latch set, FL possibly needing a manual restart of FL and loopMIDI).
  c GOPHER      only with --gopher: status; open_panel if closed; new_chat; ONE ask in action mode that renames mixer
                insert 20 (or the scratch insert) to "T5" so that the permission prompt appears; the prompt is DENIED
                (never approved); status after; fl_state proves insert name, unsaved_changes and undo count unchanged;
                then `resolve` (closes and archives the recorded request after project_checked=true). Needs: write
                latch clear, no unresolved earlier Gopher request, FL not playing. Bounded waits (<= 90 s each).
                Leaves: a closed Gopher request record (archived), a fresh Gopher chat, the panel open.

Rules as in trials 2-4: write mode is switched off at the start and at the end, nothing is retried after unknown (rule
3), the first unexpected step stops the section (best-effort restore), every section is wrapped so one failure does
not stop the others only with --keep-going (without it the run stops after the first failed section; a latch always
stops the run). Helpers come from scripts/live_trial2.py.
"""
import json
import os
import sys
import time
from pathlib import Path

import live_trial2 as t2
from live_trial2 import (StepStop, W, check, discover, finish, log, read, session, state, step, tools, track,
                         undo_stack, unwind)

SECTIONS = "abc"
RESULTS = {}
ROWS = ["a.automation_record", "a.save_version", "b.E1_mixer_effect_steps8", "b.steps2", "b.steps8", "b.steps16",
        "b.steps64", "b.change_to_other", "b.change_back", "c.gopher_deny", "c.gopher_resolve"]
log["script_verified"] = {}
ROOT = Path(__file__).resolve().parent.parent
GOPHER_WAIT_S = 30
GOPHER_MAX_POLLS = 3  # 3 x 30 s = 90 s per wait


# ------------------------------------------------------------------ helpers

def mark(row, value):
    RESULTS[row] = value
    print(f"RESULT {row}: {value}")


def skip(row, reason):
    mark(row, f"skipped({reason})")


def verified(group, name, condition, **info):
    log["script_verified"].setdefault(group, []).append({"check": name, "script_verified": bool(condition), **info})
    return check(f"{group}: {name}", condition, **info)


def show(label, value):
    print(f"{label} (verbatim):", json.dumps(value, default=str, ensure_ascii=False))


def ensure_write_mode():
    """A project load resets the bridge's write mode, so every writing block asks first."""
    if read("connection").get("verified_writes_enabled") is not True:
        step("enable write mode", tools.fl_write_mode(True, session()))
    state["write_mode_on"] = True


def latch():
    return tools.fl_write_ack(None).get("latch")


def project():
    return read("project")


def ping():
    """A fresh handshake/ping; the bridge must answer."""
    answer = tools.fl_state("connection")
    return bool(answer.get("ok")), answer.get("code")


def truthy(value):
    return value in (True, 1)


def writer():
    return tools._get_default_writer()


# ------------------------------------------------------------------ a) AUTOMATION

def pick_insert(found):
    if found.get("scratch") is not None:
        return found["scratch"]
    return next((t["index"] for t in found["mixer"] if t["index"] >= 1), None)


def flp_files():
    out = {}
    for path in (ROOT / "projects").rglob("*.flp"):
        try:
            out[str(path)] = path.stat().st_mtime
        except OSError:
            pass
    return out


def section_automation(found, opts):
    s = pick_insert(found)
    if s is None:
        skip("a.automation_record", "no mixer insert found")
        skip("a.save_version", "no automation recorded")
        return
    RESULTS["a.automation_record"] = "in progress"
    before = project()
    pre = {k: before.get(k) for k in ("playing", "recording", "precount", "safe_to_edit", "unsaved_changes",
                                      "undo_history_count")}
    log["sections"]["a_automation"] = {"insert": s, "before": pre}
    print("NOTE a: project before:", pre)
    if truthy(before.get("playing")) or truthy(before.get("recording")):
        skip("a.automation_record", "FL is playing or recording; stop it first")
        skip("a.save_version", "no automation recorded")
        return
    if latch():
        skip("a.automation_record", "write latch is set: clear it first")
        skip("a.save_version", "no automation recorded")
        return
    info = track(s)
    old = info["volume"]
    new = 0.5 if abs(old - 0.5) > 0.02 else 0.3
    log["sections"]["a_automation"].update({"volume_before": old, "value_requested": new, "name_before": info["name"]})
    print(f"NOTE a: insert {s} volume {old:.4f}; recording {new}")
    ensure_write_mode()
    args = {"target_kind": "mixer", "target_index": s, "property": "volume",
            "values": [{"value_normalized": new, "wait_s": 1.0}], "restore_initial": True}
    undo_stack.append(("stop transport (cleanup)", lambda: tools.fl_transport(
        "transport.stop", {"playing": False, "position": 0.0}, session(), {"playing": True})
        if truthy(project().get("playing")) else {"ok": True, "note": "not playing"}))
    receipt = tools.fl_set("automation.record", args, session(), {"value": old})  # ONE call, never retried
    undo_stack.pop()
    show("AUTOMATION RECEIPT", receipt)
    log["sections"]["a_automation"]["receipt"] = receipt
    for row in receipt.get("steps") or []:
        print("  composite step:", json.dumps(row, default=str, ensure_ascii=False))
    print("  cleanup:", json.dumps(receipt.get("cleanup"), default=str, ensure_ascii=False))
    order = [row.get("name") or row.get("step") for row in receipt.get("steps") or []]
    log["sections"]["a_automation"]["step_order"] = order
    print("  step order:", order)
    log["steps"].append({"step": "automation.record", "as_expected": bool(receipt.get("recorded_count")), "result": receipt})

    # independent reads
    after = project()
    now = track(s)["volume"]
    reads = {k: after.get(k) for k in ("playing", "recording", "precount", "unsaved_changes", "undo_history_count")}
    reads["volume_now"] = now
    log["sections"]["a_automation"]["after_reads"] = reads
    print("NOTE a: independent reads after:", reads)
    stopped = not truthy(after.get("playing")) and not truthy(after.get("recording"))
    precount_same = truthy(after.get("precount")) == truthy(pre["precount"])
    volume_ok = abs(now - old) <= 0.02  # after stop at 0 FL replays the initial value: the pre-recording value is expected
    verified("a_automation", "transport stopped and not recording", stopped, playing=after.get("playing"),
             recording=after.get("recording"))
    verified("a_automation", "precount equals the value before", precount_same, before=pre["precount"],
             after=after.get("precount"))
    verified("a_automation", "insert volume reads the value from BEFORE the recording (FL replays the initial value)",
             volume_ok, now=now, before=old, recorded=new)
    held = latch()
    if held:
        log["sections"]["a_automation"]["latch"] = held
        show("LATCH SET after automation.record", held)
        print("  fl_state project:", reads)
        if stopped and precount_same and volume_ok:
            acked = tools.fl_write_ack(held.get("latch_id"))
            log["steps"].append({"step": "fl_write_ack after independent reads matched", "result": acked})
            show("ACK", acked)
            if not acked.get("ok") or latch():
                mark("a.automation_record", "latched; ack failed")
                skip("a.save_version", "latch not cleared")
                raise StepStop("write latch could not be cleared")
        else:
            mark("a.automation_record", "latched; independent reads do NOT match: stopped, latch kept")
            skip("a.save_version", "latch kept")
            print("!!! STOP: FL may still be playing/recording or the control is wrong. Inspect FL by hand; the writes "
                  "stay latched.")
            raise StepStop("latched and the independent reads do not match")
    ok_reads = stopped and precount_same and volume_ok
    mark("a.automation_record", f"outcome={receipt.get('outcome')} code={receipt.get('code') or 'ok'} "
         f"recorded_count={receipt.get('recorded_count')} cleanup_ok={receipt.get('cleanup_ok')} verified="
         f"{receipt.get('verified')} latched={bool(held)} independent_reads_ok={ok_reads}")
    if not ok_reads:
        skip("a.save_version", "independent reads did not match")
        raise StepStop("independent reads after automation.record do not match")

    # put the live control back (the composite never does), then save a NEW version
    if abs(now - old) > 5e-3:
        info = track(s)
        step(f"restore insert {s} volume", W(tools.fl_set, "mixer.volume", {"track": s, "value": old},
                                             {"value": info["volume"], "mixer_target": t2.mixer_target(info)}))
        verified("a_automation", "volume restored", abs(track(s)["volume"] - old) <= 5e-3, now=track(s)["volume"], was=old)
    files_before = flp_files()
    saved = tools.fl_save_version(session())
    show("SAVE RECEIPT", saved)
    log["sections"]["a_automation"]["save_receipt"] = saved
    log["steps"].append({"step": "fl_save_version", "as_expected": bool(saved.get("ok")), "result": saved})
    time.sleep(1.5)
    files_after = flp_files()
    new_files = sorted(p for p in files_after if p not in files_before or files_after[p] != files_before[p])
    log["sections"]["a_automation"]["new_or_changed_flp"] = new_files
    path = tools._saved_path(saved.get("bridge_result")) or saved.get("saved_flp")
    print("NEW VERSION FILE:", path or new_files or "not found (look for the newest .flp beside the scratch project)")
    mark("a.save_version", f"outcome={saved.get('outcome')} ok={saved.get('ok')} file={path or new_files}")
    if not saved.get("ok"):
        raise StepStop("fl_save_version did not succeed")


# ------------------------------------------------------------------ b) PARAM_OPTION

import re  # noqa: E402

NUMERIC = re.compile(r"-?\d")


def texty_params(listing):
    return [p for p in listing if p.get("name") and p.get("display") and not NUMERIC.search(p["display"])
            and isinstance(p.get("value"), (int, float))]


def find_option_target(found):
    """First channel generator with a text-display parameter (FLEX 37 preferred), plus a mixer-effect control."""
    chosen = None
    for channel in found["channels"]:
        if channel["type_name"] == "sampler" or not channel.get("plugin"):
            continue
        target = {"target_kind": "channel_generator", "channel": channel["index"], "use_global_index": True,
                  "index_scope": "global"}
        try:
            page = read("plugin_params", dict(target, limit=512))
        except StepStop:
            continue
        rows = texty_params(page["params"])
        if not rows:
            continue
        pick = next((p for p in rows if p["index"] == 37), rows[0])
        chosen = {"target": target, "channel": channel["index"], "plugin": page.get("plugin"), "param": pick,
                  "kind": "channel"}
        break
    control = None
    effect = found.get("mixer_effect")
    if effect:
        target = dict(target_kind="mixer_effect", **effect)
        try:
            page = read("plugin_params", dict(target, limit=512))
            rows = texty_params(page["params"])
            if rows:
                control = {"target": target, "plugin": page.get("plugin"), "param": rows[0], "kind": "mixer_effect"}
        except StepStop:
            pass
    return chosen, control


def section_param_option(found, opts):
    timeout_env = os.environ.get("FL_BRIDGE_TIMEOUT")
    log["sections"]["b_param_option"] = {"FL_BRIDGE_TIMEOUT": timeout_env}
    print(f"NOTE b: FL_BRIDGE_TIMEOUT={timeout_env!r}")
    if timeout_env != "120":
        print("WARNING: FL_BRIDGE_TIMEOUT is not 120; the client timeout confound the experiment must remove is present")
    chosen, control = find_option_target(found)
    log["sections"]["b_param_option"]["chosen"] = chosen and {
        "channel": chosen["channel"], "plugin": chosen["plugin"], "param": chosen["param"]}
    log["sections"]["b_param_option"]["control"] = control and {"plugin": control["plugin"], "target": control["target"],
                                                                "param": control["param"]}
    if chosen is None and control is None:
        for row in ROWS[2:9]:
            skip(row, "no plugin parameter with a text display (options/steps) found")
        return
    print("NOTE b: channel target:", chosen and (chosen["channel"], chosen["plugin"], chosen["param"]["index"],
                                                   chosen["param"]["name"], chosen["param"]["display"]))
    print("NOTE b: mixer-effect control:", control and (control["target"], control["plugin"], control["param"]["index"],
                                                        control["param"]["name"], control["param"]["display"]))
    if latch():
        for row in ROWS[2:9]:
            skip(row, "write latch is set")
        return
    ensure_write_mode()
    if opts.get("change_only"):
        for row in ROWS[2:7]:
            skip(row, "--change-only")
        if chosen is None:
            skip("b.change_to_other", "no channel plugin target")
            skip("b.change_back", "no channel plugin target")
            return
        change_option(chosen)
        return
    for row in ROWS[7:9]:
        skip(row, "only with --change-only")
    plan = []
    if control:
        plan.append(("b.E1_mixer_effect_steps8", control, 8))
    if chosen:
        plan += [(f"b.steps{n}", chosen, n) for n in (2, 8, 16, 64)]
    else:
        for n in (2, 8, 16, 64):
            skip(f"b.steps{n}", "no channel plugin target")
    for row, target_info, steps in plan:
        try:
            go_on = option_step(row, target_info, steps)
        except StepStop:
            mark(row, RESULTS.get(row, "stopped"))
            raise
        if not go_on:
            for later in [r for r, *_ in plan if r not in RESULTS]:
                skip(later, f"stopped after {row}")
            return


def change_option(info):
    """b.change_to_other / b.change_back: learn a second option name with plugin.param, then switch with param_option."""
    target, index, name = info["target"], info["param"]["index"], info["param"]["name"]

    def one():
        page = read("plugin_params", dict(target, offset=index, limit=1, skip_padding=False))
        prow = page["params"][0]
        check(f"b: parameter {index} still named {name!r}", prow["index"] == index and prow["name"] == name)
        return prow, page["target_fingerprint"]

    def set_value(value, label):
        prow, fp = one()
        receipt = W(tools.fl_set, "plugin.param", dict(target, index=index, value=value),
                    {"target_fingerprint": fp, "parameter_name": name, "normalized_value": prow["value"]})
        show(label, receipt)
        step(label, receipt)  # StepStop on a refusal / unknown; plugin.param is live-proven
        if receipt.get("verified") is False:
            raise StepStop(f"{label}: not verified")
        return one()[0]

    def option_call(row, option, steps):
        alive, code = ping()
        if not alive:
            mark(row, f"not run: bridge not answering ({code})")
            raise StepStop(f"{row}: bridge not responsive before")
        prow, fp = one()
        RESULTS[row] = "in progress"
        started = time.monotonic()
        receipt = writer().write("plugin.param_option", dict(target, param=index, option=option, steps=steps), session(),
                                 {"target_fingerprint": fp, "parameter_name": name, "normalized_value": prow["value"],
                                  "display_text": prow["display"]}, tool="fl_set", min_evidence="documented")
        elapsed = round(time.monotonic() - started, 2)
        show(f"{row} RECEIPT ({elapsed} s)", receipt)
        log["steps"].append({"step": row, "elapsed_s": elapsed, "as_expected": bool(receipt.get("ok")), "result": receipt})
        alive, code = ping()
        if (not receipt.get("ok")) or receipt.get("outcome") != "applied" or receipt.get("verified") is False or not alive:
            mark(row, f"STOPPED: outcome={receipt.get('outcome')} code={receipt.get('code')} verified="
                 f"{receipt.get('verified')} after {elapsed} s; bridge alive={alive}; NOT retried, NOT restored")
            raise StepStop(f"{row}: not applied/verified")
        return one()[0], elapsed

    original, _fp = one()
    orig_value, orig_display = original["value"], original["display"].strip()
    log["sections"]["b_param_option"]["change"] = {"index": index, "name": name, "original_value": orig_value,
                                                   "original_display": orig_display}
    other_value = other_display = None
    for candidate in (1.0, 0.5):
        moved = set_value(candidate, f"b: plugin.param {candidate} (discovery)")
        if moved["display"].strip().lower() != orig_display.lower():
            other_value, other_display = candidate, moved["display"].strip()
        back = set_value(orig_value, "b: plugin.param restore original (discovery)")
        restored = abs(back["value"] - orig_value) <= 0.005
        verified("b_param_option", "original value restored after discovery", restored, now=back["value"], was=orig_value)
        if not restored:
            skip("b.change_to_other", "restore after discovery failed")
            skip("b.change_back", "not reached")
            raise StepStop("original value not restored after discovery")
        if other_display:
            break
    log["sections"]["b_param_option"]["change"].update({"other_value": other_value, "other_display": other_display})
    if other_display is None:
        skip("b.change_to_other", "display at 1.0 and 0.5 equals the original display; no second option learned")
        skip("b.change_back", "not reached")
        return
    print(f"NOTE b: second option learned: value {other_value} shows {other_display!r} (original {orig_display!r})")
    now, elapsed = option_call("b.change_to_other", other_display, 8)
    ok_to = now["display"].strip().lower() == other_display.lower() and abs(now["value"] - orig_value) > 0.005
    verified("b_param_option", "b.change_to_other: display == option and value changed", ok_to,
             display=now["display"], value=now["value"], was=orig_value)
    mark("b.change_to_other", f"applied in {elapsed} s; display matches and value changed={ok_to}")
    if not ok_to:
        skip("b.change_back", "change did not show; stopped (no retry)")
        raise StepStop("b.change_to_other: display/value check failed")
    now, elapsed = option_call("b.change_back", orig_display, 8)
    ok_back = now["display"].strip().lower() == orig_display.lower() and abs(now["value"] - orig_value) <= 0.005
    verified("b_param_option", "b.change_back: display and value back to the original", ok_back, display=now["display"],
             value=now["value"], was=orig_value)
    mark("b.change_back", f"applied in {elapsed} s; back to original={ok_back}")
    if not ok_back:
        raise StepStop("b.change_back: display/value not back")


def option_step(row, info, steps):
    """One stepped plugin.param_option call. Returns True to continue, False to stop the section."""
    target, index, name = info["target"], info["param"]["index"], info["param"]["name"]

    def one():
        page = read("plugin_params", dict(target, offset=index, limit=1, skip_padding=False))
        prow = page["params"][0]
        check(f"b: parameter {index} still named {name!r}", prow["index"] == index and prow["name"] == name)
        return prow, page["target_fingerprint"]

    alive, code = ping()
    if not alive:
        mark(row, f"not run: bridge not answering before the call ({code})")
        raise StepStop(f"{row}: bridge not responsive before")
    prow, fingerprint = one()
    original_value = info.setdefault("original_value", prow["value"])
    option = prow["display"].strip()
    before_project = project()
    undo_before = before_project.get("undo_history_count")
    print(f"--- {row}: {info['kind']} param {index} {name!r} value={prow['value']} display={option!r} steps={steps}")
    RESULTS[row] = "in progress"
    started = time.monotonic()
    receipt = writer().write("plugin.param_option", dict(target, param=index, option=option, steps=steps), session(),
                             {"target_fingerprint": fingerprint, "parameter_name": name,
                              "normalized_value": prow["value"], "display_text": prow["display"]},
                             tool="fl_set", min_evidence="documented")
    elapsed = round(time.monotonic() - started, 2)
    show(f"{row} RECEIPT ({elapsed} s)", receipt)
    log["steps"].append({"step": row, "elapsed_s": elapsed, "as_expected": bool(receipt.get("ok")), "result": receipt})
    entry = {"row": row, "elapsed_s": elapsed, "steps": steps, "outcome": receipt.get("outcome"),
             "code": receipt.get("code"), "ok": receipt.get("ok"), "verified": receipt.get("verified"),
             "bridge_options": (receipt.get("bridge_result") or {}).get("options")}
    log["sections"]["b_param_option"].setdefault("calls", []).append(entry)
    outcome = receipt.get("outcome")
    alive, code = ping()
    entry["bridge_alive_after"] = alive
    if outcome == "unknown" or receipt.get("verified") is False or not receipt.get("ok") and outcome != "refused":
        mark(row, f"STOPPED: outcome={outcome} code={receipt.get('code')} verified={receipt.get('verified')} "
             f"after {elapsed} s; bridge alive={alive}; writes latched={bool(latch())}; NOT retried, NOT restored")
        print("!!! the parameter may be left mid-range on the scratch copy; inspect FL, then fl_write_ack by hand.")
        return False
    if outcome == "refused":
        mark(row, f"refused({receipt.get('code')}): {(receipt.get('message') or '')[:160]}")
        return False
    if not alive:
        mark(row, f"applied in {elapsed} s but the bridge no longer answers ({code}); stopped")
        return False
    back, _fp = one()
    undo_after = project().get("undo_history_count")
    matches = back["display"].strip().lower() == option.lower()
    entry.update(display_after=back["display"], value_after=back["value"], undo_before=undo_before, undo_after=undo_after)
    verified("b_param_option", f"{row}: display after equals the option", matches, display_after=back["display"],
             option=option, elapsed_s=elapsed)
    fast = elapsed <= 30
    if not fast:
        print(f"NOTE: the call took {elapsed} s (> 30 s: the old client timeout would have fired)")
    restored = None
    if abs(back["value"] - original_value) > 0.005:  # only after a verified applied outcome
        info_row, fp = back, _fp
        step(f"{row}: restore the original value", W(tools.fl_set, "plugin.param", dict(target, index=index,
                                                                                         value=original_value),
                                                     {"target_fingerprint": fp, "parameter_name": name,
                                                      "normalized_value": info_row["value"]}))
        end, _ = one()
        restored = abs(end["value"] - original_value) <= 0.005
        verified("b_param_option", f"{row}: original value restored", restored, now=end["value"], was=original_value)
    mark(row, f"applied in {elapsed} s; verified={receipt.get('verified')}; display matches={matches}; "
         f"restored={restored}; bridge alive={alive}")
    return bool(matches and (restored is not False))


# ------------------------------------------------------------------ c) GOPHER

def section_gopher(found, opts):
    if not opts.get("gopher"):
        skip("c.gopher_deny", "needs --gopher")
        skip("c.gopher_resolve", "needs --gopher")
        return
    if latch():
        skip("c.gopher_deny", "write latch is set")
        skip("c.gopher_resolve", "write latch is set")
        return
    wanted = 20
    mixer = {t["index"]: t for t in found["mixer"]}
    idx = wanted if wanted in mixer else found.get("scratch")
    if idx is None:
        skip("c.gopher_deny", "no mixer insert to name")
        skip("c.gopher_resolve", "no mixer insert to name")
        return
    name_before = track(idx)["name"]
    if name_before == "T5":
        skip("c.gopher_deny", f"insert {idx} is already named T5, the check would prove nothing")
        skip("c.gopher_resolve", "not reached")
        return
    marks_before = {k: project().get(k) for k in ("unsaved_changes", "undo_history_count")}
    log["sections"]["c_gopher"] = {"insert": idx, "name_before": name_before, "marks_before": marks_before}
    print(f"NOTE c: insert {idx} is named {name_before!r} (will not be printed again); marks {marks_before}")

    def g(request, label):
        result = tools.gopher_ask(request)
        show(label, result)
        log["steps"].append({"step": label, "result": result})
        return result

    status = g({"action": "status"}, "gopher status")
    if not status.get("ok"):
        skip("c.gopher_deny", f"status failed: {status.get('code')}")
        skip("c.gopher_resolve", "not reached")
        return
    if not status.get("panel_open"):
        opened = g({"action": "open_panel"}, "gopher open_panel")
        time.sleep(2)
        status = g({"action": "status"}, "gopher status after open_panel")
        if not opened.get("ok") or not status.get("panel_open"):
            skip("c.gopher_deny", f"panel could not be opened (open_panel ok={opened.get('ok')}, "
                                  f"code={opened.get('code')})")
            skip("c.gopher_resolve", "not reached")
            return
    fresh = g({"action": "new_chat"}, "gopher new_chat")
    if not fresh.get("ok"):
        skip("c.gopher_deny", f"new_chat failed: {fresh.get('code')} (an unresolved request? use resolve first)")
        skip("c.gopher_resolve", "not reached")
        return
    RESULTS["c.gopher_deny"] = "in progress"
    answer = g({"action": "ask", "mode": "action", "confirm_user_requested_change": True, "timeout_s": GOPHER_WAIT_S,
                "message": f'Rename mixer insert {idx} to "T5".'}, "gopher ask (action mode)")
    request_id = answer.get("request_id")
    polls = 0
    while answer.get("ok") and answer.get("status") == "pending" and polls < GOPHER_MAX_POLLS:
        polls += 1
        answer = g({"action": "reply", "wait_s": GOPHER_WAIT_S, **({"request_id": request_id} if request_id else {})},
                   f"gopher reply poll {polls}")
    print("UNTRUSTED GOPHER TEXT:", json.dumps(answer.get("answer_lines"), default=str, ensure_ascii=False))
    request_id = request_id or answer.get("request_id")
    if answer.get("status") == "unknown" or answer.get("code") == "UNKNOWN":
        mark("c.gopher_deny", "UNKNOWN outcome of the action ask; writes latched; stopped")
        skip("c.gopher_resolve", "unknown outcome: inspect FL, then resolve by hand")
        raise StepStop("gopher ask outcome unknown")
    denied = None
    if answer.get("status") == "awaiting_approval":
        texts = answer.get("approval_texts") or []
        print("NOTE c: prompt shown by Gopher:", texts)
        if not texts or not request_id:
            mark("c.gopher_deny", "awaiting approval but no prompt text/request id: nothing pressed; decide in the panel")
            skip("c.gopher_resolve", "not reached")
            raise StepStop("no prompt text to deny against")
        denied = g({"action": "deny", "request_id": request_id, "expected_prompt": texts[0], "timeout_s": 20},
                   "gopher deny")
        if denied.get("status") == "unknown" or denied.get("code") == "UNKNOWN":
            mark("c.gopher_deny", "deny outcome UNKNOWN; stopped")
            skip("c.gopher_resolve", "not reached")
            raise StepStop("deny outcome unknown")
        if denied.get("ok") and denied.get("status") in ("pending", None):
            denied = g({"action": "reply", "wait_s": GOPHER_WAIT_S, "request_id": request_id}, "gopher reply after deny")
    else:
        print(f"NOTE c: no permission prompt appeared (status={answer.get('status')}); nothing to deny")
    after_status = g({"action": "status"}, "gopher status after")
    name_after = track(idx)["name"]
    after = project()
    marks_after = {k: after.get(k) for k in marks_before}
    unchanged = name_after == name_before and marks_after == marks_before
    verified("c_gopher", "insert name, unsaved_changes and undo count unchanged", unchanged,
             name_changed=name_after != name_before, marks_before=marks_before, marks_after=marks_after)
    mark("c.gopher_deny", f"ask status={answer.get('status')}; deny={'ok' if denied and denied.get('ok') else denied and denied.get('code')}; "
         f"prompt_seen={answer.get('status') == 'awaiting_approval'}; project_unchanged={unchanged}")
    if not unchanged:
        skip("c.gopher_resolve", "project changed: NOT resolved; inspect FL")
        raise StepStop("project changed during the denied Gopher action")
    if not request_id:
        skip("c.gopher_resolve", "no request id was recorded")
        return
    resolved = g({"action": "resolve", "request_id": request_id, "project_checked": True,
                  "note": "live_trial5: permission prompt denied; insert name, unsaved_changes and undo count compared"},
                 "gopher resolve")
    mark("c.gopher_resolve", f"ok={resolved.get('ok')} previous_status={resolved.get('previous_status')} "
         f"code={resolved.get('code')}")
    log["sections"]["c_gopher"]["status_after"] = after_status


# ------------------------------------------------------------------ main

SECTION_FUNCTIONS = {"a": ("AUTOMATION", section_automation), "b": ("PARAM_OPTION", section_param_option),
                     "c": ("GOPHER", section_gopher)}


def print_table():
    width = max(len(r) for r in ROWS)
    print("\nrow".ljust(width + 2) + " -> result")
    for row in ROWS:
        print(f"{row.ljust(width)} -> {RESULTS.get(row, 'not reached')}")
    log["table"] = {row: RESULTS.get(row, "not reached") for row in ROWS}


def parse(flags):
    known = {"--gopher", "--keep-going", "--only", "--change-only"}
    skip_next = False
    for number, flag in enumerate(flags):
        if skip_next:
            skip_next = False
            continue
        if flag == "--only":
            skip_next = True
        elif flag not in known:
            print("unknown option", flag)
            print(__doc__)
            sys.exit(1)
    opts = {"gopher": "--gopher" in flags, "keep_going": "--keep-going" in flags,
            "change_only": "--change-only" in flags}
    only = SECTIONS
    if "--only" in flags:
        position = flags.index("--only") + 1
        if position >= len(flags):
            print("--only takes letters from", SECTIONS)
            sys.exit(1)
        only = "".join(part.strip() for part in flags[position].split(","))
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
    log["env"] = {"FL_BRIDGE_TIMEOUT": os.environ.get("FL_BRIDGE_TIMEOUT")}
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
                                                    "playing", "recording", "precount", "channel_count")}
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
                if not opts["keep_going"] or latch():
                    break
            except Exception as exc:  # noqa: BLE001 - one failing section must not stop the others (with --keep-going)
                exit_code = 2
                log["sections"][f"{letter}_status"] = f"error: {type(exc).__name__}: {exc}"
                print(f"SECTION {letter} ERROR {type(exc).__name__}: {exc}")
                unwind()
                if not opts["keep_going"] or latch():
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
            if not result.get('ok'):
                exit_code = 2
        except Exception as exc:  # noqa: BLE001
            print(f"STOP final disable write mode failed: {type(exc).__name__}: {exc}")
            exit_code = 2
        try:
            after = read("project")
            log["after"] = {k: after.get(k) for k in ("project_title", "unsaved_changes", "undo_history_count", "tempo_bpm",
                                                      "playing", "recording", "precount", "channel_count")}
            print("after:", log["after"], "latch:", tools.fl_write_ack(None))
        except Exception as exc:  # noqa: BLE001
            print(f"final read failed: {type(exc).__name__}: {exc}")
        print_table()
    finish(exit_code)


if __name__ == "__main__":
    main()
