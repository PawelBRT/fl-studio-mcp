"""Sixth live trial: the fork phase-2 operations (markers post-read, pattern clone,
Piano Roll navigation) on a SCRATCH copy.

Usage: python scripts/live_trial6.py <out.json> --project-flp PATH [--only m,p,r] [--keep-going]
NOT RUN by the author of this file; the supervisor runs it. SCRATCH COPY ONLY: a copy of a project under
projects/_live-tests/<date>/ that is open in FL with the NEW Universal Bridge script installed (docs/BRIDGE-INSTALL.md;
`fl_state connection` must report the hash of the phase-2 script). Never run it on the owner's project (AGENTS.md
rule 1). FL must be running, stopped (not playing, not recording). No desktop input.

Every operation here is registered at evidence `documented` (not selectable through MCP); the script reaches it through
the writer's in-process min_evidence="documented" path (no MCP tool exposes it) exactly like scripts/live_trial5.py
section b. Nothing is retried; the first refused / unknown / unverified result stops the section (a latch stops the run).

Sections (each skippable with --only, which lists the sections to RUN):
  m MARKERS   add two markers with arrangement.add_markers (documented path) and check that the receipt is verified
              through the NEW independent post-read (`arrangement.markers`): verified true, verified_complete false with
              "time_ticks" listed as not independently checked, bridge_verified_ignored.applies true, no latch. Then reads
              `markers` (names and count) and tries project.undo twice (only when the undo count grew by 2) so the copy
              is tidy; the marker TIMES cannot be read back and are not checked. Leaves (if the undo does not remove
              them): two markers named MCP-T6-A / MCP-T6-B.
  p PATTERNS  pattern.clone of the first pattern (expected_before pattern_count and name), checks the count and that the
              old patterns kept their order, finds the new pattern by comparing the lists. The receipt must be verified
              true with verified_complete false ("clone content" is never checked: the read cannot show that the new
              pattern is a copy). The copy keeps one extra pattern (no delete exists in this FL version). pattern.move is
              DISABLED (patterns.movePattern(direction) moves the Picker selection; it cannot be pinned) and is not run.
  r PIANO_ROLL creative.prepare_piano_roll for the first channel and a pattern (documented path); checks the receipt and
              the independent `piano_roll_target` read (channel_indices == [channel], pattern_number, piano_roll_visible).
              Selection (current pattern, selected channel) is put back with pattern.select / channel.select.

Rules as in trials 2-5: write mode is switched off at the start and at the end, nothing is retried after unknown (rule 3),
the first unexpected step stops the section; one failed section stops the run unless --keep-going (a latch always stops
it). Helpers come from scripts/live_trial2.py.

BINDING (mandatory, before the first mutation and before write mode is touched): --project-flp names the scratch copy
(a .flp under projects/_live-tests/). The run refuses unless exactly one FL64.exe runs, its command line names that
file, a visible window title of that process contains the file's stem, and the live project matches the file by content
signature. The session fingerprint read at that moment is pinned: every later write uses a fresh fingerprint that must
equal it, otherwise the run stops. There is no save section: --save and the letter v are rejected while parsing
(project.save stays disabled until a file can be bound to a session by the product itself).

Exact command line (from the repo root, FL started with the scratch copy, PYTHONPATH = repo root and scripts):
  .venv/Scripts/python.exe scripts/live_trial6.py out.json --project-flp projects/_live-tests/<date>/<copy>.flp [--only m]
"""
import json
import sys
import time
from pathlib import Path

import live_trial2 as t2
from live_trial2 import StepStop, check, finish, log, read, state, step, tools, unwind

import ctypes
import subprocess

from fl_studio.flp import format as flp_format
from fl_studio.open_project import compare_loaded

SECTIONS = "mpr"
DEFAULT_SECTIONS = "mpr"
RESULTS = {}
ROWS = ["m.add_markers_post_read", "m.markers_read", "p.clone", "r.piano_roll"]
log["script_verified"] = {}
ROOT = Path(__file__).resolve().parent.parent
SCRATCH_PARENT = ("projects", "_live-tests")
MARKER_NAMES = ("MCP-T6-A", "MCP-T6-B")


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
    if read("connection").get("verified_writes_enabled") is not True:
        step("enable write mode", tools.fl_write_mode(True, session()))
    state["write_mode_on"] = True


def latch():
    return tools.fl_write_ack(None).get("latch")


def writer():
    return tools._get_default_writer()


def truthy(value):
    return value in (True, 1)


def is_scratch(path, root=ROOT):
    """True only for a file under <root>/projects/_live-tests/ (resolved, so no '..' trick leaves the folder)."""
    try:
        resolved = Path(path)
        resolved = (resolved if resolved.is_absolute() else root / resolved).resolve()
        return resolved.is_relative_to((root / Path(*SCRATCH_PARENT)).resolve()) and resolved.suffix.lower() == ".flp"
    except (OSError, ValueError):
        return False


def guarded(label, operation, tool, args, before, *, row=None):
    """ONE write through the writer's documented path. Never retried; stops on the first non-ok result."""
    receipt = writer().write(operation, args, session(), before, tool=tool, min_evidence="documented")
    show(f"{label} RECEIPT", receipt)
    log["steps"].append({"step": label, "as_expected": bool(receipt.get("ok")), "result": receipt})
    if receipt.get("outcome") == "unknown" or receipt.get("verified") is False or latch():
        if row:
            mark(row, f"STOPPED: outcome={receipt.get('outcome')} code={receipt.get('code')} verified="
                      f"{receipt.get('verified')} latch={bool(latch())}")
        raise StepStop(f"{label}: outcome={receipt.get('outcome')} verified={receipt.get('verified')}")
    if not receipt.get("ok"):
        if row:
            mark(row, f"refused: code={receipt.get('code')} {(receipt.get('message') or '')[:160]}")
        raise StepStop(f"{label}: refused {receipt.get('code')}")
    return receipt


def idle_or_skip(rows):
    project = read("project")
    if truthy(project.get("playing")) or truthy(project.get("recording")):
        for row in rows:
            skip(row, "FL is playing or recording; stop it first")
        return None
    if latch():
        for row in rows:
            skip(row, "write latch is set: clear it first")
        return None
    return project


def pattern_keys(listing):
    return [(p["name"], p["color"], p["length"]) for p in listing["patterns"]]


# ------------------------------------------------------------------ m) MARKERS

def section_markers(found, opts):
    project = idle_or_skip(["m.add_markers_post_read", "m.markers_read"])
    if project is None:
        return
    before_markers = read("markers")
    show("markers before", before_markers)
    log["sections"]["m_markers"] = {"before": before_markers}
    if before_markers.get("truncated"):
        skip("m.add_markers_post_read", "the marker scan is truncated")
        skip("m.markers_read", "the marker scan is truncated")
        return
    ppq = project.get("pulses_per_bar") or (project.get("ppq") or 96) * 4
    markers = [{"time_ticks": 0, "name": MARKER_NAMES[0]}, {"time_ticks": int(ppq), "name": MARKER_NAMES[1]}]
    history = read("history")
    ensure_write_mode()
    RESULTS["m.add_markers_post_read"] = "in progress"
    receipt = guarded("arrangement.add_markers", "arrangement.add_markers", "fl_patterns", {"markers": markers}, None,
                      row="m.add_markers_post_read")
    post = receipt.get("postread") or {}
    ignored = receipt.get("bridge_verified_ignored") or {}
    ok = (receipt.get("verified") is True and receipt.get("verified_complete") is False
          and "time_ticks" in (post.get("not_independently_checked") or []) and ignored.get("applies") is True
          and not receipt.get("latch_id") and not latch())
    verified("m_markers", "receipt verified through the independent marker read, times listed as unchecked", ok,
             verified=receipt.get("verified"), verified_complete=receipt.get("verified_complete"),
             not_independently_checked=post.get("not_independently_checked"), bridge_verified_ignored=ignored.get("applies"))
    mark("m.add_markers_post_read", f"outcome={receipt.get('outcome')} verified={receipt.get('verified')} complete="
         f"{receipt.get('verified_complete')} unchecked={post.get('not_independently_checked')} ignored="
         f"{ignored.get('applies')} checks_ok={ok}")
    after = read("markers")
    show("markers after", after)
    names_ok = (after["count"] == before_markers["count"] + 2
                and all(after["names"].count(n) == before_markers["names"].count(n) + 1 for n in MARKER_NAMES))
    verified("m_markers", "independent read: two more markers, both names present", names_ok, before=before_markers["count"],
             after=after["count"])
    mark("m.markers_read", f"count {before_markers['count']} -> {after['count']}; names_ok={names_ok}; times_available="
         f"{after.get('times_available')}")
    log["sections"]["m_markers"].update({"receipt": receipt, "after": after})
    if not ok or not names_ok:
        raise StepStop("marker post-read did not give the expected verified result")
    # tidy: undo the two undo points the handler created (only when the history shows exactly that)
    now = read("history")
    grew = (now.get("count") or 0) - (history.get("count") or 0)
    log["sections"]["m_markers"]["undo_points_added"] = grew
    if grew == 2:
        for number in (1, 2):
            position = read("history").get("position")
            undone = tools.fl_transport("project.undo", {}, session(), {"position": position})
            show(f"undo {number}", undone)
            log["steps"].append({"step": f"project.undo {number}", "result": undone})
            if not undone.get("ok"):
                print("NOTE m: undo did not succeed; the two markers stay in the scratch copy")
                break
        print("NOTE m: markers after undo:", read("markers"))
    else:
        print(f"NOTE m: undo history grew by {grew}, not 2: no undo attempted; two markers stay in the scratch copy")


# ------------------------------------------------------------------ p) PATTERNS

def find_new_pattern(before_rows, after_rows):
    """1-based index of the pattern that appears in after_rows but not in before_rows (None when ambiguous)."""
    found = new_pattern_candidates(before_rows, after_rows)
    return found[0] if len(found) == 1 else None


def plain_rows(rows):
    """Rows with FL's positional default name ("Pattern N" at position N) blanked: FL renames those when a clone shifts them."""
    return [("" if name == "Pattern %d" % (position + 1) else name, color, length)
            for position, (name, color, length) in enumerate(rows)]


def new_pattern_candidates(before_rows, after_rows):
    before, after = plain_rows(before_rows), plain_rows(after_rows)
    return [k + 1 for k in range(len(after)) if after[:k] + after[k + 1:] == before]


def section_patterns(found, opts):
    if idle_or_skip(["p.clone"]) is None:
        return
    listing = read("patterns")
    rows = listing["patterns"]
    if not rows:
        skip("p.clone", "the project has no pattern")
        return
    source = rows[0]["pattern"]
    count, keys_before = listing["pattern_count"], pattern_keys(listing)
    log["sections"]["p_patterns"] = {"before": listing}
    ensure_write_mode()
    RESULTS["p.clone"] = "in progress"
    receipt = guarded("pattern.clone", "pattern.clone", "fl_patterns", {"pattern": source},
                      {"pattern_count": count, "name": rows[0]["name"]}, row="p.clone")
    result = receipt.get("bridge_result") or {}
    after = read("patterns")
    keys_after = pattern_keys(after)
    new_index = find_new_pattern(keys_before, keys_after)
    candidates = new_pattern_candidates(keys_before, keys_after)
    ok = (after["pattern_count"] == count + 1 and bool(candidates) and result.get("verified") is True
          and receipt.get("verified") is True and receipt.get("verified_complete") is False)
    verified("p_patterns", "independent read: exactly one new pattern, the old ones kept their order", ok,
             count_before=count, count_after=after["pattern_count"], new_index=new_index, candidates=candidates,
             call_form=result.get("call_form"), selection_changed=result.get("selection_changed"),
             bridge_new_pattern_index=result.get("new_pattern_index"))
    log["sections"]["p_patterns"].update({"clone_receipt": receipt, "after_clone": after})
    mark("p.clone", f"outcome={receipt.get('outcome')} verified={receipt.get('verified')} call_form={result.get('call_form')} "
         f"new_index={new_index} (handler said {result.get('new_pattern_index')}, name {result.get('new_pattern_name')!r}) "
         f"verified_complete={receipt.get('verified_complete')} selection_changed={result.get('selection_changed')} "
         f"previous_current={result.get('previous_current_pattern')} after_current={result.get('after_current_pattern')} "
         f"bridge_new_pattern_index={result.get('new_pattern_index')} candidates={candidates} checks_ok={ok}")
    if not ok:
        raise StepStop("pattern.clone: the independent read does not show exactly one new pattern")
    mark_note = "the scratch copy keeps one extra pattern; pattern.move is disabled and not run"
    log["sections"]["p_patterns"]["note"] = mark_note


# ------------------------------------------------------------------ r) PIANO_ROLL

def section_piano_roll(found, opts):
    if idle_or_skip(["r.piano_roll"]) is None:
        return
    channels, patterns = found["channels"], read("patterns")
    if not channels or not patterns["patterns"]:
        skip("r.piano_roll", "no channel or no pattern")
        return
    channel = next((c["index"] for c in channels if c["type_name"] != "sampler" and c.get("plugin")), channels[0]["index"])
    before_target = read("piano_roll_target")
    pattern = patterns["patterns"][-1]["pattern"] if patterns["patterns"][-1]["pattern"] != before_target["pattern_number"] \
        else patterns["patterns"][0]["pattern"]
    log["sections"]["r_piano_roll"] = {"before": before_target, "channel": channel, "pattern": pattern}
    print("NOTE r: target before:", before_target, "-> channel", channel, "pattern", pattern)
    ensure_write_mode()
    t2.undo_stack.append(("restore pattern selection (r)", lambda: tools.fl_patterns(
        "pattern.select", {"pattern": before_target["pattern_number"]}, session(),
        {"current_pattern_number": read("piano_roll_target")["pattern_number"]})))
    RESULTS["r.piano_roll"] = "in progress"
    receipt = guarded("creative.prepare_piano_roll", "creative.prepare_piano_roll", "fl_patterns",
                      {"channel": channel, "index_scope": "global", "pattern": pattern}, None, row="r.piano_roll")
    target = read("piano_roll_target")
    ok = (target["channel_indices"] == [channel] and target["pattern_number"] == pattern
          and target["piano_roll_visible"] is True and receipt.get("verified") is True)
    verified("r_piano_roll", "independent piano_roll_target read matches", ok, target=target)
    log["sections"]["r_piano_roll"].update({"receipt": receipt, "after": target})
    mark("r.piano_roll", f"outcome={receipt.get('outcome')} verified={receipt.get('verified')} target={target} checks_ok={ok}")
    # put the selection back (best effort; the Piano Roll stays open)
    t2.undo_stack.pop()
    back = tools.fl_patterns("pattern.select", {"pattern": before_target["pattern_number"]}, session(),
                             {"current_pattern_number": target["pattern_number"]})
    log["steps"].append({"step": "r: pattern.select back", "result": back})
    if before_target["channel_indices"]:
        chan = tools.fl_set("channel.select", {"channel": before_target["channel_indices"][0], "index_scope": "global",
                                               "exclusive": True}, session(),
                            {"selected_channel_indices": read("piano_roll_target")["channel_indices"]})
        log["steps"].append({"step": "r: channel.select back", "result": chan})
    if not ok:
        raise StepStop("prepare_piano_roll: the independent read does not match")


# ------------------------------------------------------------------ main

SECTION_FUNCTIONS = {"m": ("MARKERS", section_markers), "p": ("PATTERNS", section_patterns),
                     "r": ("PIANO_ROLL", section_piano_roll)}


def print_table():
    width = max(len(r) for r in ROWS)
    print("\nrow".ljust(width + 2) + " -> result")
    for row in ROWS:
        print(f"{row.ljust(width)} -> {RESULTS.get(row, 'not reached')}")
    log["table"] = {row: RESULTS.get(row, "not reached") for row in ROWS}


def parse(flags):
    """(options, sections to run); exits with the usage text on any problem. --project-flp is mandatory; the save
    section is gone: --save and the letter v are rejected here, before anything connects to FL."""
    known = {"--keep-going", "--only", "--project-flp"}
    skip_next = False
    for flag in flags:
        if skip_next:
            skip_next = False
            continue
        if flag == "--save":
            print("--save is not available: project.save stays disabled until the file can be bound to the session")
            sys.exit(1)
        if flag in ("--only", "--project-flp"):
            skip_next = True
        elif flag not in known:
            print("unknown option", flag)
            print(__doc__)
            sys.exit(1)
    opts = {"keep_going": "--keep-going" in flags, "project_flp": None}
    if "--project-flp" in flags:
        position = flags.index("--project-flp") + 1
        if position >= len(flags) or flags[position].startswith("--"):
            print("--project-flp takes a path")
            sys.exit(1)
        opts["project_flp"] = flags[position]
    if not opts["project_flp"] or not is_scratch(opts["project_flp"]):
        print("--project-flp PATH is mandatory and must be a .flp under projects/_live-tests/: scratch copies only")
        sys.exit(1)
    only = DEFAULT_SECTIONS
    if "--only" in flags:
        position = flags.index("--only") + 1
        if position >= len(flags):
            print("--only takes letters from", SECTIONS)
            sys.exit(1)
        only = "".join(part.strip() for part in flags[position].split(","))
        if not only or set(only) - set(SECTIONS):
            print("--only takes letters from", SECTIONS, "(the save section v and the swing section s do not exist any more)")
            sys.exit(1)
    return opts, only


# ------------------------------------------------------------------ binding the run to the scratch copy

FL_PROCESS_QUERY = ("@(Get-CimInstance Win32_Process -Filter \"Name='FL64.exe'\" | "
                    "Select-Object ProcessId,CommandLine) | ConvertTo-Json -Compress")


def fl_processes():
    """Running FL64.exe processes as dicts with ProcessId and CommandLine (read-only query)."""
    done = subprocess.run(["powershell", "-NoProfile", "-Command", FL_PROCESS_QUERY],
                          capture_output=True, text=True, timeout=60)
    data = json.loads(done.stdout.strip() or "[]")
    return data if isinstance(data, list) else [data]


def window_titles(pid):
    """Titles of the visible top-level windows of one process (read-only; no focus, no input)."""
    user32 = ctypes.windll.user32
    titles = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(handle, _extra):
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(ctypes.c_void_p(handle), ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(ctypes.c_void_p(handle)):
            buffer = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(ctypes.c_void_p(handle), buffer, 512)
            if buffer.value:
                titles.append(buffer.value)
        return True

    user32.EnumWindows(each, None)
    return titles


def launch_proof(path, processes, titles_of):
    """Is this scratch copy the project FL was started with and still shows? Every row must hold:
    exactly one FL64.exe; its command line names this very file; a visible window title of that process contains
    the file's stem. Returns {"ok", "rows", "pid"}; anything unclear is a failure (no proof = refuse)."""
    resolved = str(Path(path).resolve()).lower()
    stem = Path(path).stem.lower()
    rows = {"one_fl_process": len(processes) == 1, "command_line_names_file": False, "window_title_names_file": False}
    pid = None
    if rows["one_fl_process"]:
        pid = processes[0].get("ProcessId")
        command = str(processes[0].get("CommandLine") or "").lower().replace("/", chr(92))
        rows["command_line_names_file"] = resolved in command
        if isinstance(pid, int):
            rows["window_title_names_file"] = any(stem in title.lower() for title in titles_of(pid))
    return {"ok": all(rows.values()), "rows": rows, "pid": pid}


def bind_to_scratch(path):
    """Refuse (StepStop) unless the open project is provably this scratch copy; returns the pinned fingerprint."""
    resolved = (Path(path) if Path(path).is_absolute() else ROOT / path).resolve()
    if not resolved.is_file():
        raise StepStop("--project-flp does not exist")
    proof = launch_proof(resolved, fl_processes(), window_titles)
    log["binding"] = {"launch": proof["rows"]}
    print("binding: launch proof", proof["rows"])
    if not proof["ok"]:
        raise StepStop("no proof that FL runs this scratch copy; nothing was changed")
    first = tools.fl_state("project")
    channels = tools.fl_state("channels")
    if not (first.get("ok") and channels.get("ok")):
        raise StepStop("binding reads failed; nothing was changed")
    fingerprint = first["session"]["session_fingerprint"]
    if channels["session"]["session_fingerprint"] != fingerprint:
        raise StepStop("the session changed during the binding reads; nothing was changed")
    signature = compare_loaded(first["result"], channels["result"],
                               flp_format.Project.parse(resolved.read_bytes()), resolved.stem)
    log["binding"]["signature_match"] = signature["signature_match"]
    print("binding: content signature match =", signature["signature_match"])
    if not signature["signature_match"]:
        raise StepStop("the live project does not match the scratch file by content signature; nothing was changed")
    again = launch_proof(resolved, fl_processes(), window_titles)
    if not again["ok"] or again["pid"] != proof["pid"]:
        raise StepStop("the launch proof did not hold after the reads; nothing was changed")
    return fingerprint


PINNED = {"fingerprint": None}
_fresh_session = t2.session


def session():
    """A fresh session fingerprint that must equal the one pinned by bind_to_scratch (else the run stops)."""
    current = _fresh_session()
    if PINNED["fingerprint"] is None or current != PINNED["fingerprint"]:
        raise StepStop("the FL session is not the one bound to the scratch copy; no further writes")
    return current


t2.session = session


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
        PINNED["fingerprint"] = bind_to_scratch(opts["project_flp"])
        step("start with write mode off", tools.fl_write_mode(False, session()))
        before = read("project")
        log["before"] = {k: before.get(k) for k in ("unsaved_changes", "undo_history_count", "tempo_bpm", "playing",
                                                    "recording", "channel_count", "pattern_count")}
        log["bridge_source_sha256"] = conn["session"].get("bridge_source_sha256")
        found = t2.discover()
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
            except Exception as exc:  # noqa: BLE001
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
            if not result.get("ok"):
                exit_code = 2
        except Exception as exc:  # noqa: BLE001
            print(f"STOP final disable write mode failed: {type(exc).__name__}: {exc}")
            exit_code = 2
        try:
            after = read("project")
            log["after"] = {k: after.get(k) for k in ("unsaved_changes", "undo_history_count", "tempo_bpm", "playing",
                                                      "recording", "channel_count", "pattern_count")}
            print("after:", log["after"], "latch:", tools.fl_write_ack(None))
        except Exception as exc:  # noqa: BLE001
            print(f"final read failed: {type(exc).__name__}: {exc}")
        print_table()
    finish(exit_code)


if __name__ == "__main__":
    main()
