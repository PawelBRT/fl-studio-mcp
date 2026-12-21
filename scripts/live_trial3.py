"""Third live trial of the guarded write stack on a SCRATCH project (follows scripts/live_trial2.py).

Usage: python scripts/live_trial3.py <out.json> [--only a,b,c,d,e] [--keep-going]

Covers the 19 write operations that had no native evidence after trial 2.
Sections (each skippable with --only, which lists the sections to RUN):
  a CHANNEL    channel.identity, channel.pitch, channel.select, channel.solo
  b MIXER      mixer.volume, mixer.color, mixer.arm, mixer.solo, mixer.select_track (verify rule null)
  c PLAYLIST   playlist.identity, playlist.state on a high, unused, default-named track
  d PLUGIN     plugin.param_display, plugin.param_option on the FLEX generator (refusals are recorded, not fatal)
  e TRANSPORT  transport.precount, transport.recording, transport.stop, project.time_signature_numerator,
               and LAST project.undo then project.redo

Rules (as trial 2): write mode is switched off at the start and at the end; every write is restored and the
restore is read back independently; the first unexpected result stops the section, which then restores what it
changed (best effort) and, unless --keep-going, the run. Nothing is saved. Run it only on a scratch copy.
Operations whose registry verify rule is null get an explicit independent read ("script_verified" in the log).
The helpers are imported from scripts/live_trial2.py (it is import-safe: main() is guarded).
"""
import json
import re
import sys
import time

import live_trial2 as t2
from live_trial2 import (StepStop, W, change, check, discover, finish, generator_target, log, mixer_target, read,
                         session, state, step, tools, track, undo_stack, unwind)

SECTIONS = "abcde"
OPERATIONS = ["channel.identity", "channel.pitch", "channel.select", "channel.solo",
              "mixer.volume", "mixer.color", "mixer.arm", "mixer.solo", "mixer.select_track",
              "playlist.identity", "playlist.state",
              "plugin.param_display", "plugin.param_option",
              "transport.precount", "transport.recording", "transport.stop",
              "project.time_signature_numerator", "project.undo", "project.redo"]
RESULTS = {}
log["script_verified"] = {}
RGB = 0xFFFFFF


# ------------------------------------------------------------------ helpers specific to this trial

def run_op(op, function, *args):
    """Run one operation block and record applied / refused(code) / skipped(reason) for the final table."""
    RESULTS[op] = "in progress"
    try:
        function(*args)
        if RESULTS[op] == "in progress":
            RESULTS[op] = "applied"
    except StepStop:
        last = log["steps"][-1]
        result = last.get("result") or {}
        if RESULTS[op] == "in progress":
            if last["step"].endswith(" restore"):
                RESULTS[op] = "applied; RESTORE FAILED (" + str(result.get("code")) + ")"
            elif result.get("code"):
                RESULTS[op] = f"refused({result['code']})"
            else:
                RESULTS[op] = "stopped at: " + last["step"]
        raise
    except Exception as exc:  # noqa: BLE001
        RESULTS[op] = f"error: {type(exc).__name__}: {exc}"
        raise


def skip(op, reason):
    RESULTS[op] = f"skipped({reason})"
    print(f"NOTE {op}: skipped - {reason}")
    return True


def verified(op, name, condition, **info):
    """An independent read made by this script (the registry verify rule is null or weak for the operation)."""
    log["script_verified"].setdefault(op, []).append({"check": name, "script_verified": bool(condition), **info})
    return check(f"{op}: {name}", condition, **info)


def soft(label, do):
    """One guarded write whose refusal is recorded, not raised (the caller decides what a refusal means)."""
    result = do()
    log["steps"].append({"step": label, "as_expected": bool(result.get("ok")), "result": result})
    print(f"{'PASS' if result.get('ok') else 'NOTE'} {label}: ok={result.get('ok')} outcome={result.get('outcome')} "
          f"code={result.get('code')} verified={result.get('verified')} {(result.get('message') or '')[:200]}")
    return result


def rgb_equal(a, b):
    return isinstance(a, int) and isinstance(b, int) and (a & RGB) == (b & RGB)


def shifted(color):
    """A different colour with the same alpha word; FL decides which bits it keeps."""
    return (color & 0xFFFFFFFF) ^ 0x00203040


def channel_row(index):
    return next(c for c in read("channels")["channels"] if c["index"] == index)


def channel_guard(index, **more):
    row = channel_row(index)
    return dict({"channel_fingerprint": row["channel_fingerprint"]}, **more), row


# ------------------------------------------------------------------ a) CHANNEL

def section_channel(found):
    target = found["sampler"]
    if target is None:
        for op in OPERATIONS[:4]:
            skip(op, "no sampler channel in the project")
        return
    index = target["index"]
    log["sections"]["a_channel"] = {"channel": index, "type": target["type_name"]}
    print(f"NOTE channel section: scratch channel {index} ({target['type_name']})")

    # --- channel.identity: rename + colour and back
    def identity_block():
        old = channel_row(index)
        old_name, old_color = old["name"], old["color"]

        def go(name, color):
            def run():
                guard, _row = channel_guard(index)
                row = _row
                return W(tools.fl_set, "channel.identity",
                         {"channel": index, "index_scope": "global", "name": name, "color": color},
                         dict(guard, name=row["name"], color=row["color"]))
            return run
        change("channel.identity rename+colour", go("LT3 channel", shifted(old_color)), go(old_name, old_color))
        now = channel_row(index)
        verified("channel.identity", "name and colour restored", now["name"] == old_name and rgb_equal(now["color"], old_color),
                 name_now=now["name"], name_before=old_name, color_now=now["color"], color_before=old_color)
    run_op("channel.identity", identity_block)

    # --- channel.pitch: small change and back
    def pitch_block():
        old = channel_row(index)["pitch"]
        if not isinstance(old, (int, float)) or isinstance(old, bool):
            skip("channel.pitch", f"pitch read as {old!r}")
            return
        new = old + 0.05 if old <= 0.9 else old - 0.05

        def go(value):
            def run():
                row = channel_row(index)
                return W(tools.fl_set, "channel.pitch", {"channel": index, "index_scope": "global", "pitch": value},
                         {"channel_fingerprint": row["channel_fingerprint"], "pitch_normalized": row["pitch"]})
            return run
        change("channel.pitch +0.05", go(new), go(old))
        now = channel_row(index)["pitch"]
        verified("channel.pitch", "pitch restored", abs(now - old) <= 1e-3, now=now, was=old)
    run_op("channel.pitch", pitch_block)

    # --- channel.select: only restorable when exactly one channel is selected now (exclusive select)
    def select_block():
        rows = read("channels")["channels"]
        selected = sorted(c["index"] for c in rows if c.get("selected"))
        others = [c["index"] for c in rows if c["index"] not in selected]
        if len(selected) != 1:
            skip("channel.select", f"{len(selected)} channels selected; an exclusive select could not restore that")
            return
        if not others:
            skip("channel.select", "only one channel in the rack")
            return
        original, other = selected[0], others[0]

        def go(wanted):
            def run():
                now = sorted(c["index"] for c in read("channels")["channels"] if c.get("selected"))
                return W(tools.fl_set, "channel.select", {"channel": wanted, "index_scope": "global", "exclusive": True},
                         {"selected_channel_indices": now})
            return run
        change(f"channel.select {original} -> {other}", go(other), go(original))
        now = sorted(c["index"] for c in read("channels")["channels"] if c.get("selected"))
        verified("channel.select", "original selection restored", now == [original], now=now, was=[original])
    run_op("channel.select", select_block)

    # --- channel.solo: on and off; every channel's solo and mute state must return
    def solo_block():
        def states():
            return {c["index"]: (c.get("solo"), c.get("muted")) for c in read("channels")["channels"]}
        before = states()
        old = bool(before[index][0])

        def go(flag):
            def run():
                row = channel_row(index)
                return W(tools.fl_set, "channel.solo", {"channel": index, "index_scope": "global", "soloed": flag},
                         {"channel_fingerprint": row["channel_fingerprint"], "soloed": bool(row["solo"])})
            return run
        step("channel.solo on", go(not old)())
        undo_stack.append(("channel.solo restore", go(old)))
        during = states()
        side = sorted(i for i in before if i != index and during.get(i) != before[i])
        log["sections"]["a_channel"]["solo_changed_other_channels"] = side
        print(f"NOTE channel.solo: other channels whose solo/mute changed while soloed: {side}")
        verified("channel.solo", "target reads solo while on", bool(during[index][0]) == (not old), now=during[index])
        step("channel.solo off", go(old)())
        undo_stack.pop()
        after = states()
        verified("channel.solo", "all channels' solo/mute state returned", after == before,
                 differing=sorted(i for i in before if after.get(i) != before[i]))
    run_op("channel.solo", solo_block)
    log["sections"]["a_channel"]["done"] = True


# ------------------------------------------------------------------ b) MIXER

def section_mixer(found):
    s = found["scratch"]
    ops = OPERATIONS[4:9]
    if s is None:
        for op in ops:
            skip(op, "no default-named, plugin-free, unrouted insert")
        return
    log["sections"]["b_mixer"] = {"scratch_insert": s}
    print(f"NOTE mixer section: scratch insert {s}")

    def volume_block():
        old = track(s)["volume"]
        new = old - 0.1 if old >= 0.15 else old + 0.1

        def go(value):
            def run():
                info = track(s)
                return W(tools.fl_set, "mixer.volume", {"track": s, "value": value},
                         {"value": info["volume"], "mixer_target": mixer_target(info)})
            return run
        change(f"mixer.volume {old:.3f} -> {new:.3f}", go(new), go(old))
        now = track(s)["volume"]
        verified("mixer.volume", "fader restored", abs(now - old) <= 0.005, now=now, was=old)
    run_op("mixer.volume", volume_block)

    def color_block():
        old = track(s)["color"] & 0xFFFFFFFF

        def go(value):
            def run():
                info = track(s)
                return W(tools.fl_set, "mixer.color", {"track": s, "color": value},
                         {"value": info["color"] & 0xFFFFFFFF, "mixer_target": mixer_target(info)})
            return run
        change("mixer.color", go(shifted(old)), go(old))
        now = track(s)["color"] & 0xFFFFFFFF
        verified("mixer.color", "colour restored", rgb_equal(now, old), now=now, was=old)
    run_op("mixer.color", color_block)

    def arm_block():
        old = bool(track(s)["armed"])

        def go(flag):
            def run():
                info = track(s)
                return W(tools.fl_set, "mixer.arm", {"track": s, "armed": flag},
                         {"value": bool(info["armed"]), "mixer_target": mixer_target(info)})
            return run
        change("mixer.arm toggle", go(not old), go(old))
        now = bool(track(s)["armed"])
        verified("mixer.arm", "arm state restored", now == old, now=now, was=old)
    run_op("mixer.arm", arm_block)

    def solo_block():
        def solos():
            return {t["index"]: bool(t.get("solo")) for t in read("mixer", {"only_used": False})["tracks"]}
        before = solos()

        def go(flag):
            def run():
                info = track(s)
                return W(tools.fl_set, "mixer.solo", {"track": s, "soloed": flag},
                         {"value": bool(info["solo"]), "mixer_target": mixer_target(info)})
            return run
        old = before[s]
        step("mixer.solo on", go(not old)())
        undo_stack.append(("mixer.solo restore", go(old)))
        during = solos()
        side = sorted(i for i in before if i != s and during.get(i) != before[i])
        log["sections"]["b_mixer"]["solo_changed_other_tracks"] = side
        print(f"NOTE mixer.solo: other tracks whose solo changed while soloed: {side}")
        verified("mixer.solo", "target reads solo while on", during[s] == (not old), now=during[s])
        step("mixer.solo off", go(old)())
        undo_stack.pop()
        after = solos()
        verified("mixer.solo", "every track's solo state returned", after == before,
                 differing=sorted(i for i in before if after.get(i) != before[i]))
    run_op("mixer.solo", solo_block)

    def select_block():
        rows = read("mixer", {"only_used": False})["tracks"]
        marked = [t["index"] for t in rows if t.get("selected")]
        log["sections"]["b_mixer"]["selected_before"] = marked
        if len(marked) != 1:
            skip("mixer.select_track", f"{len(marked)} tracks report selected; the active track is not readable "
                                       "(expected_before.value needs mixer.trackNumber)")
            return
        original = marked[0]
        if original == s:
            skip("mixer.select_track", "the scratch insert is already the selected track")
            return

        def go(destination, current):
            def run():
                args = {"track": destination}
                if destination == 0:
                    args["allow_master"] = True
                return W(tools.fl_set, "mixer.select_track", args,
                         {"value": current, "mixer_target": mixer_target(track(destination))})
            return run
        step(f"mixer.select_track {original} -> {s}", go(s, original)())
        undo_stack.append(("mixer.select_track restore", go(original, s)))
        now = [t["index"] for t in read("mixer", {"only_used": False})["tracks"] if t.get("selected")]
        # selected = isTrackSelected, the handler verified mixer.trackNumber: record what is observable either way
        verified("mixer.select_track", "read shows the scratch track selected", now == [s], observed_selected=now)
        step("mixer.select_track restore", go(original, s)())
        undo_stack.pop()
        back = [t["index"] for t in read("mixer", {"only_used": False})["tracks"] if t.get("selected")]
        verified("mixer.select_track", "original track selected again", back == [original], observed_selected=back)
    run_op("mixer.select_track", select_block)
    log["sections"]["b_mixer"]["done"] = True


# ------------------------------------------------------------------ c) PLAYLIST

def section_playlist(found):
    ops = OPERATIONS[9:11]
    listing = read("playlist")
    tracks = listing["tracks"]
    pick = next((t for t in sorted(tracks, key=lambda t: t["track"], reverse=True)
                 if t["name"] == f"Track {t['track']}" and not t.get("muted") and not t.get("solo")), None)
    if pick is None:
        for op in ops:
            skip(op, "no default-named, unmuted, unsoloed playlist track found")
        return
    n = pick["track"]
    log["sections"]["c_playlist"] = {"track": n, "track_count": listing["track_count"]}
    print(f"NOTE playlist section: scratch track {n} of {listing['track_count']}")

    def row():
        return next(t for t in read("playlist")["tracks"] if t["track"] == n)

    def identity_block():
        old = row()

        def go(name, color):
            def run():
                now = row()
                return W(tools.fl_patterns, "playlist.identity", {"track": n, "name": name, "color": color},
                         {"name": now["name"], "color": now["color"]})
            return run
        change("playlist.identity", go("LT3 track", shifted(old["color"])), go(old["name"], old["color"]))
        now = row()
        verified("playlist.identity", "name and colour restored", now["name"] == old["name"] and rgb_equal(now["color"], old["color"]),
                 name_now=now["name"], color_now=now["color"], color_before=old["color"])
    run_op("playlist.identity", identity_block)

    def state_block():
        old = row()

        def go(field, key, flag):
            def run():
                now = row()
                return W(tools.fl_patterns, "playlist.state", {"track": n, field: flag},
                         {"muted": bool(now["muted"]), "soloed": bool(now["solo"]), "selected": bool(now["selected"])})
            return run
        # selected is toggle-only and affects the UI selection: left alone on purpose
        change("playlist.state muted", go("muted", "muted", not bool(old["muted"])), go("muted", "muted", bool(old["muted"])))
        now = row()
        verified("playlist.state", "mute restored", bool(now["muted"]) == bool(old["muted"]), now=now["muted"])
        change("playlist.state soloed", go("soloed", "solo", not bool(old["solo"])), go("soloed", "solo", bool(old["solo"])))
        now = row()
        verified("playlist.state", "solo and selection unchanged", bool(now["solo"]) == bool(old["solo"])
                 and bool(now["selected"]) == bool(old["selected"]), solo=now["solo"], selected=now["selected"])
    run_op("playlist.state", state_block)
    log["sections"]["c_playlist"]["done"] = True


# ------------------------------------------------------------------ d) PLUGIN

NUMERIC = re.compile(r"-?\d")
CONTINUOUS = re.compile(r"(volume|level|cutoff|gain|attack|release|decay|mix)", re.I)


def section_plugin(found):
    ops = OPERATIONS[11:13]
    if not found["generator"]:
        for op in ops:
            skip(op, "no plugin generator channel")
        return
    target = generator_target(found)
    log["sections"]["d_plugin"] = {}

    def params(**more):
        return read("plugin_params", dict(target, **more))

    def one(index, name):
        page = params(offset=index, limit=1, skip_padding=False)
        row = page["params"][0]
        check(f"parameter {index} still named {name!r}", row["index"] == index and row["name"] == name)
        return row, page["target_fingerprint"]

    def put_back(index, name, value):
        """Restore a parameter with plugin.param (proved in trial 2) and read it back."""
        row, fp = one(index, name)
        return W(tools.fl_set, "plugin.param", dict(target, index=index, value=value),
                 {"target_fingerprint": fp, "parameter_name": name, "normalized_value": row["value"]})

    page = params(limit=512)
    listing = page["params"]
    conn = tools.fl_state("connection")
    units = bool((conn.get("result") or {}).get("plugin_display_units"))
    log["sections"]["d_plugin"].update({"plugin": page["plugin"], "param_count": page["param_count"],
                                        "ping_plugin_display_units": units})

    # --- plugin.param_display
    def display_block():
        if not units:
            skip("plugin.param_display", "ping does not report plugin_display_units")
            return
        numeric = [p for p in listing if isinstance(p.get("value"), (int, float)) and 0.1 <= p["value"] <= 0.9
                   and p.get("display") and NUMERIC.search(p["display"])]
        pick = next((p for p in numeric if CONTINUOUS.search(p["name"])), numeric[0] if numeric else None)
        if pick is None:
            skip("plugin.param_display", "no mid-range parameter with a numeric display")
            return
        index, name, old_value, old_display = pick["index"], pick["name"], pick["value"], pick["display"]
        number = float(re.search(r"-?\d+(?:\.\d+)?", old_display).group())
        wanted = number + (5.0 if abs(number) < 80 else -5.0)
        print(f"NOTE plugin.param_display: parameter {index} {name!r} shows {old_display!r}, asking for {wanted}")
        log["sections"]["d_plugin"]["display_param"] = {"index": index, "name": name, "value": old_value,
                                                         "display": old_display, "target": wanted}

        def apply():
            row, fp = one(index, name)
            return W(tools.fl_set, "plugin.param_display", dict(target, param=index, target=wanted),
                     {"target_fingerprint": fp, "parameter_name": name, "normalized_value": row["value"]})
        undo_stack.append(("plugin.param_display restore", lambda: put_back(index, name, old_value)))
        result = soft("plugin.param_display set", apply)
        now_row = one(index, name)[0]
        moved = abs(now_row["value"] - old_value) > 1e-4
        log["sections"]["d_plugin"]["display_param"]["after"] = {"value": now_row["value"], "display": now_row["display"]}
        if result.get("ok"):
            print(f"NOTE plugin.param_display: display now {now_row['display']!r}")
        back = None
        if moved or result.get("outcome") == "unknown":
            back = put_back(index, name, old_value)
            step("plugin.param_display restore", back)
        undo_stack.pop()
        end = one(index, name)[0]
        restored = abs(end["value"] - old_value) <= 0.005
        log["script_verified"].setdefault("plugin.param_display", []).append(
            {"check": "value restored", "script_verified": restored, "now": end["value"], "was": old_value})
        check("plugin.param_display: parameter restored", restored, now=end["value"], was=old_value, display=end["display"])
        if not result.get("ok"):
            RESULTS["plugin.param_display"] = f"refused({result.get('code')}): {(result.get('message') or '')[:120]}"
        else:
            log["script_verified"]["plugin.param_display"].append(
                {"check": "display moved", "script_verified": moved, "display_after": now_row["display"]})
            if not moved:
                RESULTS["plugin.param_display"] = "applied but the parameter did not move (check display)"
    run_op("plugin.param_display", display_block)

    # --- plugin.param_option: needs a parameter that displays text only
    def option_block():
        texty = [p for p in listing if p.get("name") and p.get("display") and not NUMERIC.search(p["display"])
                 and isinstance(p.get("value"), (int, float))]
        if not texty:
            RESULTS["plugin.param_option"] = "skipped(no option parameter found)"
            print("NOTE plugin.param_option: no option parameter found")
            return
        pick = texty[0]
        index, name, old_value, old_display = pick["index"], pick["name"], pick["value"], pick["display"].strip()
        log["sections"]["d_plugin"]["option_param"] = {"index": index, "name": name, "value": old_value, "display": old_display}
        print(f"NOTE plugin.param_option: parameter {index} {name!r} shows {old_display!r}")

        def apply(option):
            def run():
                row, fp = one(index, name)
                return W(tools.fl_set, "plugin.param_option", dict(target, param=index, option=option),
                         {"target_fingerprint": fp, "parameter_name": name, "normalized_value": row["value"]})
            return run
        undo_stack.append(("plugin.param_option restore", lambda: put_back(index, name, old_value)))
        first = soft("plugin.param_option set (current option, learns the list)", apply(old_display))
        options = (first.get("bridge_result") or {}).get("options") or []
        log["sections"]["d_plugin"]["option_param"]["options"] = options
        second = None
        other = next((o for o in options if o.strip().lower() != old_display.lower()), None)
        if first.get("ok") and other:
            second = soft(f"plugin.param_option set ({other!r})", apply(other))
            now = one(index, name)[0]
            log["script_verified"].setdefault("plugin.param_option", []).append(
                {"check": "display shows requested option", "script_verified": now["display"].strip().lower() == other.lower(),
                 "display_after": now["display"]})
        end = one(index, name)[0]
        if abs(end["value"] - old_value) > 0.005:
            step("plugin.param_option restore", put_back(index, name, old_value))
            end = one(index, name)[0]
        undo_stack.pop()
        restored = abs(end["value"] - old_value) <= 0.005
        log["script_verified"].setdefault("plugin.param_option", []).append(
            {"check": "value restored", "script_verified": restored, "now": end["value"], "was": old_value})
        check("plugin.param_option: parameter restored", restored, now=end["value"], was=old_value, display=end["display"])
        applied = [r for r in (first, second) if r and r.get("ok")]
        if not applied:
            RESULTS["plugin.param_option"] = f"refused({first.get('code')}): {(first.get('message') or '')[:120]}"
        elif second is None:
            RESULTS["plugin.param_option"] = f"applied (current option only; options found: {options})"
        elif not second.get("ok"):
            RESULTS["plugin.param_option"] = f"applied for the current option; refused({second.get('code')}) for another"
    run_op("plugin.param_option", option_block)
    log["sections"]["d_plugin"]["done"] = True


# ------------------------------------------------------------------ e) TRANSPORT / PROJECT

def section_transport(found):
    def info():
        return read("project")

    def history():
        return read("history")

    if info()["playing"] or info()["recording"]:
        step("project is neither playing nor recording", {"ok": False, "playing": info()["playing"], "recording": info()["recording"]})
    p0 = info()["song_pos"]

    def position(value):
        def run():
            return W(tools.fl_transport, "transport.song_position", {"position": value, "tolerance": 0.02},
                     {"song_position_normalized": info()["song_pos"]})
        return run

    def precount_block():
        old = bool(info()["precount"])

        def go(flag):
            return lambda: W(tools.fl_transport, "transport.precount", {"enabled": flag}, {"enabled": bool(info()["precount"])})
        change("transport.precount toggle", go(not old), go(old))
        verified("transport.precount", "precount restored", bool(info()["precount"]) == old, now=info()["precount"], was=old)
    run_op("transport.precount", precount_block)

    def recording_block():
        def go(flag):
            return lambda: W(tools.fl_transport, "transport.recording", {"recording": flag}, {"recording": bool(info()["recording"])})
        step("transport.recording on", go(True)())
        undo_stack.append(("transport.recording off", go(False)))
        verified("transport.recording", "project read reports recording", bool(info()["recording"]), now=info()["recording"])
        step("transport.recording off", go(False)())
        undo_stack.pop()
        verified("transport.recording", "project read reports recording OFF (must end off)", not info()["recording"],
                 now=info()["recording"])
        if info()["playing"]:  # some FL versions start playback with record
            print("NOTE transport.recording: playback started with record; stopping it")
            step("stop playback after record", W(tools.fl_transport, "transport.playing", {"playing": False},
                                                 {"playing": True}))
    run_op("transport.recording", recording_block)

    def stop_block():
        def playing(flag):
            return lambda: W(tools.fl_transport, "transport.playing", {"playing": flag}, {"playing": bool(info()["playing"])})

        def stop():
            now = info()
            return W(tools.fl_transport, "transport.stop", {"playing": False, "position": 0.0},
                     {"playing": bool(now["playing"])})  # the position moves while playing: not a usable guard
        step("transport.playing start (to have something to stop)", playing(True)())
        undo_stack.append(("playing stop", playing(False)))
        time.sleep(1)
        verified("transport.stop", "project plays before the stop", bool(info()["playing"]))
        step("transport.stop", stop())
        undo_stack.pop()
        now = info()
        verified("transport.stop", "project stopped at position 0", not now["playing"] and abs(now["song_pos"]) <= 1e-3,
                 playing=now["playing"], song_pos=now["song_pos"])
        if abs(now["song_pos"] - p0) > 0.02:
            step("song_position back after stop", position(p0)())
        verified("transport.stop", "song position restored", abs(info()["song_pos"] - p0) <= 0.02, now=info()["song_pos"], was=p0)
    run_op("transport.stop", stop_block)

    def signature_block():
        old = info()["time_signature_numerator"]
        if not isinstance(old, int):
            skip("project.time_signature_numerator", f"numerator read as {old!r}")
            return
        new = 3 if old != 3 else 4
        if info()["playing"] or info()["recording"]:
            step("stopped before a time-signature change", {"ok": False})  # the contract refuses while playing/recording

        def go(value):
            return lambda: W(tools.fl_transport, "project.time_signature_numerator", {"numerator": value},
                             {"numerator": info()["time_signature_numerator"]})
        change(f"project.time_signature_numerator {old} -> {new}", go(new), go(old))
        verified("project.time_signature_numerator", "numerator restored", info()["time_signature_numerator"] == old,
                 now=info()["time_signature_numerator"], was=old)
    run_op("project.time_signature_numerator", signature_block)

    # LAST: undo then redo. They move the undo cursor over whatever the run did last; the project state is
    # compared before the undo and after the redo, and the cursor must move by exactly one and come back.
    def undo_redo_block():
        h0 = history()
        if not h0.get("can_undo"):
            skip("project.undo", f"history position {h0['position']} of {h0['count']}: nothing to undo")
            skip("project.redo", "no undo was possible")
            return
        snap0 = {k: info().get(k) for k in ("time_signature_numerator", "tempo_bpm", "playing", "recording")}

        def move(op):
            def run():
                h = history()
                guard = {"position": h["position"], "count": h["count"]}
                if h.get("project_dirty_flag") is not None:
                    guard["project_dirty_flag"] = int(h["project_dirty_flag"])
                return W(tools.fl_transport, op, {}, guard)
            return run
        RESULTS["project.redo"] = "in progress"
        step("project.undo", move("project.undo")())
        undo_stack.append(("project.redo (after undo)", move("project.redo")))
        h1 = history()
        log["sections"]["e_transport"] = {"history_before": h0, "history_after_undo": h1,
                                          "project_after_undo": {k: info().get(k) for k in snap0}}
        RESULTS["project.undo"] = "in progress"
        verified("project.undo", "history position moved by exactly one", h1["position"] == h0["position"] - 1
                 and h1["count"] == h0["count"], before=h0["position"], after=h1["position"], count=h1["count"])
        step("project.redo", move("project.redo")())
        undo_stack.pop()
        h2 = history()
        snap2 = {k: info().get(k) for k in snap0}
        verified("project.redo", "history position back where it was", h2["position"] == h0["position"]
                 and h2["count"] == h0["count"], before=h0["position"], after=h2["position"])
        verified("project.redo", "project state equal to before the undo", snap2 == snap0, before=snap0, after=snap2)
        RESULTS["project.undo"] = "applied"
        RESULTS["project.redo"] = "applied"
    try:
        undo_redo_block()
    except StepStop:
        last = log["steps"][-1]
        code = (last.get("result") or {}).get("code")
        for op in ("project.undo", "project.redo"):
            if RESULTS.get(op) in (None, "in progress"):
                RESULTS[op] = f"refused({code})" if code else "stopped at: " + last["step"]
        raise
    log["sections"].setdefault("e_transport", {})["done"] = True


SECTION_FUNCTIONS = {"a": ("CHANNEL", section_channel), "b": ("MIXER", section_mixer), "c": ("PLAYLIST", section_playlist),
                     "d": ("PLUGIN", section_plugin), "e": ("TRANSPORT", section_transport)}


def print_table():
    width = max(len(op) for op in OPERATIONS)
    print("\noperation".ljust(width + 2) + " -> result")
    for op in OPERATIONS:
        print(f"{op.ljust(width)} -> {RESULTS.get(op, 'not reached')}")
    log["table"] = {op: RESULTS.get(op, "not reached") for op in OPERATIONS}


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
                         "tempo": before["tempo_bpm"], "playing": before["playing"], "recording": before["recording"],
                         "numerator": before["time_signature_numerator"], "precount": before["precount"]}
        found = discover()
        log["discovered"] = {"sampler": found["sampler"] and found["sampler"]["index"],
                             "generator": found["generator"] and (found["generator"]["index"], found["generator"]["plugin"]),
                             "scratch_insert": found["scratch"]}
        print("discovered:", log["discovered"])
        for letter in only:
            name, function = SECTION_FUNCTIONS[letter]
            print(f"=== section {letter} {name}")
            if not state["write_mode_on"]:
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
                if not keep_going:
                    break
            except Exception as exc:  # noqa: BLE001 - a script bug or a missing key must not leave state changed
                exit_code = 2
                log["sections"][f"{letter}_status"] = f"error: {type(exc).__name__}: {exc}"
                print(f"SECTION {letter} ERROR {type(exc).__name__}: {exc}")
                unwind()
                if not keep_going:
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
                            "tempo": after["tempo_bpm"], "playing": after["playing"], "recording": after["recording"],
                            "numerator": after["time_signature_numerator"], "precount": after["precount"]}
            print("after:", log["after"], "latch:", tools.fl_write_ack(None))
        except Exception as exc:  # noqa: BLE001
            print(f"final read failed: {type(exc).__name__}: {exc}")
        print_table()
    finish(exit_code)


if __name__ == "__main__":
    main()
