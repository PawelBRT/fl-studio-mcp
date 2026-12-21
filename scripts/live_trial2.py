"""Second live trial of the guarded write stack on a SCRATCH project (follows scripts/live_write.py).

Usage: python scripts/live_trial2.py <out.json> [--only a,b,c,d,e,f,g] [--save] [--keep-going]

Sections (each skippable with --only, which lists the sections to RUN):
  a READS      all 21 fl_state scopes, plugin scopes with real targets (generator and, if any, mixer effect)
  b PATTERNS   pattern.identity, pattern.length, pattern.select, each changed and put back
  c SEQUENCER  sequencer.get / sequencer.set of two steps with expected_digest, then restored
  d MIXER      scratch insert: pan, mute, name, eq, send + send_level, stereo_separation; channel route
  e PLUGIN     plugin.params map, one parameter changed and put back, preset read and (if > 1) next and back
  f TRANSPORT  song position, loop mode, metronome, play 1 s then stop (undo/redo are NOT exercised)
  g SAVE       only with --save: project.save_new_version, result reported verbatim, nothing after it

Rules: write mode is switched off at the start and at the end; every write is restored; the first
unexpected result stops the section, which then restores what it changed (best effort) and, unless
--keep-going, the run. The project is never saved except in section g. Run it only on a scratch copy.
"""
import json
import re
import sys
import time

from fl_studio import tools

SECTIONS = "abcdefg"
log = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": [], "sections": {}}
undo_stack = []  # (label, callable) of restores not yet done, newest last
state = {"write_mode_on": False}


class StepStop(Exception):
    """A step gave an unexpected result."""


def finish(code):
    json.dump(log, open(sys.argv[1], "w", encoding="utf-8"), indent=1, default=str)
    sys.exit(code)


def step(name, result, expect_ok=True, expect_code=None):
    """Record and print one PASS/STOP line; raise StepStop on an unexpected result."""
    ok = (expect_ok is None or result.get("ok") is expect_ok) and (expect_code is None or result.get("code") == expect_code)
    log["steps"].append({"step": name, "as_expected": ok, "result": result})
    print(f"{'PASS' if ok else 'STOP'} {name}: ok={result.get('ok')} outcome={result.get('outcome')} "
          f"code={result.get('code')} verified={result.get('verified')} {(result.get('message') or '')[:160]}")
    if not ok:
        raise StepStop(name)
    return result


def check(name, condition, **info):
    return step(name, dict(info, ok=bool(condition)))


def read(scope, args=None):
    answer = tools.fl_state(scope, args, None)  # full result: internal inspection, not a model-facing view
    if not answer.get("ok"):
        step(f"read {scope}", answer)
    return answer["result"]


def session():
    conn = tools.fl_state("connection")
    if not conn.get("ok"):
        step("fresh session", conn)
    return conn["session"]["session_fingerprint"]


def W(tool, operation, args, expected_before=None):
    """One guarded write with a FRESH session fingerprint; the caller builds expected_before from a fresh read."""
    return tool(operation, args, session(), expected_before)


def change(label, do, undo):
    """Apply ``do`` (a step), remember ``undo``, run it as the restore step, then forget it."""
    step(label, do())
    undo_stack.append((label + " (restore)", undo))
    step(label + " restore", undo())
    undo_stack.pop()


def unwind():
    """Best-effort restore of everything still pending, newest first; never raises."""
    while undo_stack:
        label, undo = undo_stack.pop()
        try:
            result = undo()
            log["steps"].append({"step": "cleanup " + label, "result": result})
            print(f"CLEANUP {label}: ok={result.get('ok')} code={result.get('code')} {(result.get('message') or '')[:120]}")
        except Exception as exc:  # noqa: BLE001
            log["steps"].append({"step": "cleanup " + label, "error": f"{type(exc).__name__}: {exc}"})
            print(f"CLEANUP {label}: FAILED {type(exc).__name__}: {exc}")


def mixer_target(info):
    """expected_before.mixer_target of a mixer_track read."""
    return {"track_index": info["index"], "name": info["name"], "color_rgba": info["color"] & 0xFFFFFFFF}


def track(index):
    return read("mixer_track", {"track": index})


# ------------------------------------------------------------------ discovery shared by the sections

def discover():
    found = {}
    project = read("project")
    found["project"] = project
    channels = read("channels")["channels"]
    found["channels"] = channels
    found["sampler"] = next((c for c in channels if c["type_name"] == "sampler"), None)
    generators = [c for c in channels if c["type_name"] != "sampler" and c.get("plugin")]
    found["generator"] = next((c for c in generators if c["plugin"] == "FLEX"), generators[0] if generators else None)
    mixer = read("mixer", {"only_used": False})["tracks"]
    found["mixer"] = mixer
    used = {c["mixer_track"] for c in channels}
    free = [t for t in mixer if t["index"] >= 1 and t["name"] == f"Insert {t['index']}" and not t["plugins"]
            and t["index"] not in used]
    free.sort(key=lambda t: t["index"], reverse=True)
    found["scratch"], found["scratch2"] = (free[0]["index"] if free else None), (free[1]["index"] if len(free) > 1 else None)
    with_plugin = next((t for t in mixer if t["index"] >= 1 and t["plugins"]), None)
    found["mixer_effect"] = ({"track": with_plugin["index"], "slot": with_plugin["plugins"][0]["slot"]}
                             if with_plugin else None)
    found["patterns"] = read("patterns")
    return found


def generator_target(found):
    g = found["generator"]
    return {"target_kind": "channel_generator", "channel": g["index"], "use_global_index": True, "index_scope": "global"}


# ------------------------------------------------------------------ a) READS

def section_reads(found):
    failures = []
    current = found["patterns"]["current_pattern"]
    sampler = found["sampler"]["index"] if found["sampler"] else 0
    base = {"mixer": {"only_used": True}, "mixer_track": {"track": 1},
            "sequencer": {"pattern": current, "channel": sampler, "index_scope": "global"}}
    gen = generator_target(found) if found["generator"] else None
    effect = dict(target_kind="mixer_effect", **found["mixer_effect"]) if found["mixer_effect"] else None
    extra = {"plugin_params": {"limit": 64}, "plugin_scan": {"max_indices": 256}, "presets": {"limit": 16}}
    plugin_scopes = ("plugin_params", "plugin_scan", "preset_count", "presets", "current_preset", "pad_map")
    scopes = tools.fl_state("?")["scopes"]  # an unknown scope answers with the full list (no second import needed)
    if len(scopes) != 21:
        step("21 read scopes registered", {"ok": False, "scopes": scopes})
    results = {}
    for scope in scopes:
        runs = []
        if scope in plugin_scopes:
            runs += [("generator", gen)] if gen else [("generator", None)]
            if effect:
                runs.append(("mixer_effect", effect))
        else:
            runs.append((None, base.get(scope, {})))
        for kind, args in runs:
            label = scope if kind is None else f"{scope}[{kind}]"
            if args is None:
                results[label] = {"ok": None, "code": "SKIPPED_NO_TARGET"}
                print(f"NOTE {label}: no target of this kind in the project")
                continue
            if kind:
                args = dict(args, **extra.get(scope, {}))
            answer = tools.fl_state(scope, args, None)  # full result: internal inspection, not a model-facing view
            results[label] = {"ok": answer.get("ok"), "code": answer.get("code"), "message": (answer.get("message") or "")[:200]}
            if answer.get("ok"):
                results[label]["bytes"] = len(json.dumps(answer.get("result"), default=str))
            expected_refusal = scope == "shuffle"  # known F48: channels.getShuffle is unavailable
            good = bool(answer.get("ok")) or expected_refusal
            log["steps"].append({"step": f"read {label}", "as_expected": good, "result": results[label]})
            print(f"{'PASS' if good else 'STOP'} read {label}: ok={answer.get('ok')} code={answer.get('code')} "
                  f"{'(known F48 refusal) ' if expected_refusal and not answer.get('ok') else ''}"
                  f"{(answer.get('message') or '')[:120]}")
            if not good:
                failures.append(label)
    log["sections"]["a_reads"] = results
    if failures:
        raise StepStop("reads failed: " + ", ".join(failures))


# ------------------------------------------------------------------ b) PATTERNS

def section_patterns(found):
    listing = read("patterns")
    rows = listing["patterns"]
    if not rows:
        print("NOTE patterns: the project has no pattern; section skipped")
        log["sections"]["b_patterns"] = "skipped: no pattern"
        return
    first = rows[0]["pattern"]
    original_current = listing["current_pattern"]

    def row(number):
        return next(r for r in read("patterns")["patterns"] if r["pattern"] == number)

    def rename(new):
        return lambda: W(tools.fl_patterns, "pattern.identity", {"pattern": first, "name": new}, {"name": row(first)["name"]})
    old_name = row(first)["name"]
    change("pattern.identity rename", rename("LIVE-TRIAL2"), rename(old_name))
    check("pattern name restored", row(first)["name"] == old_name, name_now=row(first)["name"], name_before=old_name)

    old_length = row(first)["length"]
    if isinstance(old_length, int) and not isinstance(old_length, bool) and 1 <= old_length < 4096:
        def length(new):
            return lambda: W(tools.fl_patterns, "pattern.length", {"pattern": first, "length": new},
                             {"length_beats": row(first)["length"]})
        change("pattern.length +1", length(old_length + 1), length(old_length))
        check("pattern length restored", row(first)["length"] == old_length, length_now=row(first)["length"])
    else:
        print(f"NOTE pattern.length: length {old_length!r} is not a plain integer; not exercised")

    other = next((r["pattern"] for r in rows if r["pattern"] != original_current), None)
    if other is None:
        print("NOTE pattern.select: only one pattern; not exercised")
    else:
        def select(number):
            return lambda: W(tools.fl_patterns, "pattern.select", {"pattern": number},
                             {"current_pattern_number": read("patterns")["current_pattern"]})
        change("pattern.select other", select(other), select(original_current))
        check("current pattern restored", read("patterns")["current_pattern"] == original_current)
    log["sections"]["b_patterns"] = "done"


# ------------------------------------------------------------------ c) SEQUENCER

def section_sequencer(found):
    if not found["sampler"] or not found["patterns"]["patterns"]:
        print("NOTE sequencer: needs a sampler channel and a pattern; section skipped")
        log["sections"]["c_sequencer"] = "skipped"
        return
    channel = found["sampler"]["index"]

    def grid():
        current = read("patterns")["current_pattern"]
        return read("sequencer", {"pattern": current, "channel": channel, "index_scope": "global"})

    original = grid()
    cells = [bool(c) for c in original["cells"]]
    if len(cells) < 2:
        step("sequencer grid has two steps", {"ok": False, "step_count": len(cells)})

    def apply(values):
        def go():
            now = grid()
            updates = [{"step_index": i, "enabled": v} for i, v in values]
            return W(tools.fl_patterns, "sequencer.set", {"pattern": now["pattern"], "channel": channel, "index_scope": "global",
                                                         "updates": updates, "expected_digest": now["digest"]})
        return go
    toggled = [(0, not cells[0]), (1, not cells[1])]
    change("sequencer.set toggle steps 0 and 1", apply(toggled), apply([(0, cells[0]), (1, cells[1])]))
    after = grid()
    check("sequencer cells restored", [bool(c) for c in after["cells"]] == cells, digest_before=original["digest"],
          digest_after=after["digest"])
    log["sections"]["c_sequencer"] = "done"


# ------------------------------------------------------------------ d) MIXER

def section_mixer(found):
    s, d = found["scratch"], found["scratch2"]
    if s is None or d is None:
        print("NOTE mixer: need two default-named, plugin-free, unrouted inserts; section skipped")
        log["sections"]["d_mixer"] = "skipped"
        return
    log["sections"]["d_mixer"] = {"scratch_insert": s, "destination_insert": d}
    start = track(s)

    def simple(op, arg, field, new, cast=lambda v: v):
        def go(value):
            def run():
                info = track(s)
                return W(tools.fl_set, op, {"track": s, arg: value}, {"value": cast(info[field]), "mixer_target": mixer_target(info)})
            return run
        old = cast(start[field]) if field != "name" else start[field]
        change(f"{op} {old!r} -> {new!r}", go(new), go(old))
        now = track(s)[field]
        same = (abs(now - old) <= 0.01 if isinstance(old, float) else cast(now) == old)
        check(f"{op} restored", same, now=now, was=old)

    simple("mixer.pan", "value", "pan", 0.25 if abs(start["pan"] - 0.25) > 0.01 else -0.25)
    simple("mixer.mute", "muted", "muted", not bool(start["muted"]), cast=bool)
    simple("mixer.name", "name", "name", "LT2 scratch")
    simple("mixer.stereo_separation", "stereo_separation", "stereo_sep", 0.5 if abs(start["stereo_sep"] - 0.5) > 0.05 else -0.5)

    bands = start["eq"]["bands"]
    old_gain = bands[0]["gain"]
    new_gain = old_gain + 0.05 if old_gain <= 0.9 else old_gain - 0.05

    def eq(gain):
        def run():
            info = track(s)
            return W(tools.fl_set, "mixer.eq", {"track": s, "band": 0, "gain": gain},
                     {"gain_normalized": info["eq"]["bands"][0]["gain"], "mixer_target": mixer_target(info)})
        return run
    change("mixer.eq band 0 gain", eq(new_gain), eq(old_gain))
    check("eq gain restored", abs(track(s)["eq"]["bands"][0]["gain"] - old_gain) <= 0.005)

    if any(r["to"] == d for r in start["routes"]):
        print(f"NOTE send: insert {s} already sends to {d}; send block skipped")
    else:
        def targets():
            return mixer_target(track(s)), mixer_target(track(d))

        def send(enabled):
            def run():
                src, dst = targets()
                routes = track(s)["routes"]
                return W(tools.fl_set, "mixer.send", {"track": s, "to": d, "enabled": enabled},
                         {"value": any(r["to"] == d for r in routes), "mixer_target": src, "mixer_destination_target": dst})
            return run

        def level(value):
            def run():
                src, dst = targets()
                route = next(r for r in track(s)["routes"] if r["to"] == d)
                return W(tools.fl_set, "mixer.send_level", {"track": s, "to": d, "value": value},
                         {"value": route["level"], "mixer_target": src, "mixer_destination_target": dst})
            return run
        step("mixer.send enable", send(True)())
        undo_stack.append(("mixer.send disable", send(False)))
        route = next(r for r in track(s)["routes"] if r["to"] == d)
        original_level = route["level"]
        change("mixer.send_level", level(0.5 if abs(original_level - 0.5) > 0.01 else 0.6), level(original_level))
        step("mixer.send disable", send(False)())
        undo_stack.pop()
        check("send removed", not any(r["to"] == d for r in track(s)["routes"]))

    sampler = found["sampler"]
    if sampler is None or sampler["mixer_track"] in (None, -1, 0):
        print("NOTE channel.route_to_mixer: no sampler with a normal insert; not exercised")
    else:
        index, home = sampler["index"], sampler["mixer_track"]

        def channel_row():
            return next(c for c in read("channels")["channels"] if c["index"] == index)

        def route(dest):
            def run():
                row = channel_row()
                return W(tools.fl_set, "channel.route_to_mixer", {"channel": index, "index_scope": "global", "destination": dest},
                         {"channel_fingerprint": row["channel_fingerprint"], "mixer_target": mixer_target(track(dest)),
                          "mixer_destination": row["mixer_track"]})
            return run
        change(f"channel.route_to_mixer {home} -> {s}", route(s), route(home))
        check("channel routing restored", channel_row()["mixer_track"] == home, now=channel_row()["mixer_track"])
    log["sections"]["d_mixer"]["done"] = True


# ------------------------------------------------------------------ e) PLUGIN

CONTINUOUS = re.compile(r"(volume|level|cutoff|gain|attack|release|decay|mix)", re.I)


def section_plugin(found):
    if not found["generator"]:
        print("NOTE plugin: no plugin generator channel; section skipped")
        log["sections"]["e_plugin"] = "skipped"
        return
    target = generator_target(found)

    def params(**more):
        return read("plugin_params", dict(target, **more))
    page = params(limit=512)
    fingerprint = page["target_fingerprint"]
    listing = page["params"]
    candidates = [p for p in listing if isinstance(p.get("value"), (int, float)) and 0.1 <= p["value"] <= 0.9 and p["display"]]
    pick = next((p for p in candidates if CONTINUOUS.search(p["name"])), candidates[0] if candidates else None)
    log["sections"]["e_plugin"] = {"plugin": page["plugin"], "param_count": page["param_count"], "returned": page["returned"],
                                   "chosen": pick and {"index": pick["index"], "name": pick["name"], "value": pick["value"]}}
    if pick is None:
        print("NOTE plugin.param: no continuous mid-range parameter found; not exercised")
    else:
        index, name = pick["index"], pick["name"]
        print(f"NOTE plugin.param: using parameter {index} {name!r} value {pick['value']}")

        def one():
            rows = params(offset=index, limit=1, skip_padding=False)
            row = rows["params"][0]
            check(f"parameter {index} still named {name!r}", row["index"] == index and row["name"] == name)
            return row, rows["target_fingerprint"]

        def setter(value):
            def run():
                row, fp = one()
                return W(tools.fl_set, "plugin.param", dict(target, index=index, value=value),
                         {"target_fingerprint": fp, "parameter_name": name, "normalized_value": row["value"]})
            return run
        old = pick["value"]
        new = old + 0.05 if old <= 0.9 else old - 0.05
        step("plugin.param set", setter(new)())
        undo_stack.append(("plugin.param restore", setter(old)))
        moved = one()[0]["value"]
        check("parameter read back near the request", abs(moved - new) <= 0.01, requested=new, read=moved)
        step("plugin.param restore", setter(old)())
        undo_stack.pop()
        back = one()[0]["value"]
        check("parameter restored", abs(back - old) <= 0.005, was=old, now=back)

    count = read("preset_count", target)["preset_count"]
    current = read("current_preset", target)
    log["sections"]["e_plugin"]["preset"] = {"count": count, "current": current["current_preset_name"],
                                             "index": current["current_preset_index"], "status": current["current_preset_status"]}
    index_now = current["current_preset_index"]
    if not (isinstance(count, int) and count > 1 and isinstance(index_now, int)):
        print(f"NOTE plugin.select_preset: preset_count={count!r}, current index={index_now!r}; not exercised")
        return
    nxt = (index_now + 1) % count
    page = read("presets", dict(target, start=nxt, limit=1))
    if not page["presets"]:
        print("NOTE plugin.select_preset: next preset has no readable name; not exercised")
        return
    next_name, old_name = page["presets"][0]["name"], current["current_preset_name"]

    def select(index, preset_name, from_name):
        def run():
            now = read("current_preset", target)
            return W(tools.fl_set, "plugin.select_preset",
                     dict(target, target_fingerprint=now["target_fingerprint"], preset_index=index, preset_name=preset_name),
                     {"current_preset_name": now["current_preset_name"], "current_preset_index": now["current_preset_index"]})
        return run
    change(f"plugin.select_preset {index_now} -> {nxt}", select(nxt, next_name, old_name), select(index_now, old_name, next_name))
    check("preset restored", read("current_preset", target)["current_preset_name"] == old_name)


# ------------------------------------------------------------------ f) TRANSPORT

def section_transport(found):
    def info():
        return read("project")

    def position(value):
        def run():
            return W(tools.fl_transport, "transport.song_position", {"position": value, "tolerance": 0.02},
                     {"song_position_normalized": info()["song_pos"]})
        return run
    p0 = info()["song_pos"]
    change("song_position", position(0.1 if abs(p0 - 0.1) > 0.05 else 0.2), position(p0))
    check("song position restored", abs(info()["song_pos"] - p0) <= 0.02, now=info()["song_pos"], was=p0)

    def loop(mode):
        def run():
            now = "song" if info()["loop_mode"] == 1 else "pattern"
            return W(tools.fl_transport, "transport.loop_mode", {"loop_mode": mode}, {"loop_mode": now})
        return run
    old_loop = "song" if info()["loop_mode"] == 1 else "pattern"
    change("loop_mode toggle", loop("pattern" if old_loop == "song" else "song"), loop(old_loop))

    def metro(enabled):
        def run():
            return W(tools.fl_transport, "transport.metronome", {"enabled": enabled}, {"enabled": bool(info()["metronome"])})
        return run
    old_metro = bool(info()["metronome"])
    change("metronome toggle", metro(not old_metro), metro(old_metro))
    check("metronome restored", bool(info()["metronome"]) == old_metro)

    def playing(flag):
        def run():
            return W(tools.fl_transport, "transport.playing", {"playing": flag}, {"playing": bool(info()["playing"])})
        return run
    if info()["playing"]:
        step("project is already playing", {"ok": False})
    step("playing start", playing(True)())
    undo_stack.append(("playing stop", playing(False)))
    time.sleep(1)
    check("project reports playing", bool(info()["playing"]))
    step("playing stop", playing(False)())
    undo_stack.pop()
    check("project reports stopped", not info()["playing"])
    step("song_position back after playback", position(p0)())  # playback moved the cursor
    check("song position after playback restored", abs(info()["song_pos"] - p0) <= 0.02, now=info()["song_pos"], was=p0)
    log["sections"]["f_transport"] = "done"


# ------------------------------------------------------------------ g) SAVE

def section_save(found):
    receipt = tools.fl_save_version(session())
    log["sections"]["g_save"] = receipt
    print("SAVE RESULT (verbatim):", json.dumps(receipt, default=str, ensure_ascii=False))
    step("project.save_new_version", receipt, expect_ok=None)  # reported, not judged here; nothing is written after it


SECTION_FUNCTIONS = {"a": ("READS", section_reads, False), "b": ("PATTERNS", section_patterns, True),
                     "c": ("SEQUENCER", section_sequencer, True), "d": ("MIXER", section_mixer, True),
                     "e": ("PLUGIN", section_plugin, True), "f": ("TRANSPORT", section_transport, True),
                     "g": ("SAVE", section_save, True)}


def main():
    argv = sys.argv[1:]
    if not argv or argv[0].startswith("--"):
        print(__doc__)
        sys.exit(1)
    flags = argv[1:]
    only = SECTIONS
    if "--only" in flags:
        only = "".join(part.strip() for part in flags[flags.index("--only") + 1].split(","))
        if not only or set(only) - set(SECTIONS):
            print("--only takes letters from", SECTIONS)
            sys.exit(1)
    if "g" in only and "--save" not in flags:
        only = only.replace("g", "")
    if "--save" in flags and "--only" not in flags:
        only = SECTIONS
    keep_going = "--keep-going" in flags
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
        log["before"] = {"unsaved_changes": before["unsaved_changes"], "undo": before["undo_history_count"],
                         "tempo": before["tempo_bpm"], "playing": before["playing"]}
        found = discover()
        log["discovered"] = {"sampler": found["sampler"] and found["sampler"]["index"],
                             "generator": found["generator"] and (found["generator"]["index"], found["generator"]["plugin"]),
                             "scratch_insert": found["scratch"], "destination_insert": found["scratch2"],
                             "mixer_effect": found["mixer_effect"], "pattern_count": len(found["patterns"]["patterns"])}
        print("discovered:", log["discovered"])
        for letter in only:
            name, function, writes = SECTION_FUNCTIONS[letter]
            print(f"=== section {letter} {name}")
            if writes and not state["write_mode_on"]:
                step("enable write mode", tools.fl_write_mode(True, session()))
                state["write_mode_on"] = True
            try:
                function(found)
                log["sections"].setdefault(f"{letter}_status", "ok")
            except StepStop as exc:
                exit_code = 2
                log["sections"][f"{letter}_status"] = f"stopped at: {exc}"
                print(f"SECTION {letter} STOPPED at: {exc}")
                unwind()
                if not keep_going and writes:
                    break
            except Exception as exc:  # noqa: BLE001 - a script bug or a missing key must not leave state changed
                exit_code = 2
                log["sections"][f"{letter}_status"] = f"error: {type(exc).__name__}: {exc}"
                print(f"SECTION {letter} ERROR {type(exc).__name__}: {exc}")
                unwind()
                if not keep_going and writes:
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
            log["after"] = {"unsaved_changes": after["unsaved_changes"], "undo": after["undo_history_count"],
                            "tempo": after["tempo_bpm"], "playing": after["playing"]}
            print("after:", log["after"], "latch:", tools.fl_write_ack(None))
        except Exception as exc:  # noqa: BLE001
            print(f"final read failed: {type(exc).__name__}: {exc}")
    finish(exit_code)


if __name__ == "__main__":
    main()
