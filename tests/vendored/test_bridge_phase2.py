# Written for this repository (not an upstream file). Script style like test_bridge.py: run by test_script_style.py.
"""Phase 2 write handlers of the maintained bridge fork (docs/VENDORED.md): pattern.clone, pattern.move,
channel.swing (+ the read channel.swing_get), general.main_shuffle_set and project.save, against the fake FL modules.
Since 16.11.2026 pattern.move, channel.swing, channel.swing_get and general.main_shuffle_set are enabled (proven live
on scratch copies); the tests pin their guards: the REC flag constants, the Picker selection, the range refusals and
the unknown outcome after a native call was entered.

The fake FL has none of clonePattern, movePattern, selectPattern, deselectAll, getSwing, REC_GetValue or FPT_Save, its
REC_UpdateControl differs from the live value (32 against 16) and its processRECEvent only knows volume and pan,
so every case installs its own stand-in and removes it again.
"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "fakefl"))
sys.path.insert(0, os.path.join(ROOT, "fl_studio", "bridge", "fl_script"))
os.environ.pop("FL_BRIDGE_ENABLE_WRITES", None)

import _state  # noqa: E402
import channels as fake_channels  # noqa: E402
import general as fake_general  # noqa: E402
import midi as fake_midi  # noqa: E402
import patterns as fake_patterns  # noqa: E402
import transport as fake_transport  # noqa: E402

PATH = os.path.join(ROOT, "fl_studio", "bridge", "fl_script", "device_UniversalBridge.py")


def load(flag):
    saved = dict(os.environ)
    if flag:
        os.environ["FL_BRIDGE_ENABLE_WRITES"] = "1"
    else:
        os.environ.pop("FL_BRIDGE_ENABLE_WRITES", None)
    try:
        spec = importlib.util.spec_from_file_location("device_UniversalBridge_p2_%s" % flag, PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    module.PORT = 0
    return module


bridge = load(True)
readonly = load(False)

PASS = 0
FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % label)
    else:
        FAIL += 1
        print("  FAIL %s  %s" % (label, detail))


def call(module, cmd, **args):
    response = module._dispatch({"id": 1, "cmd": cmd, "args": args})
    if not isinstance(response, module._Job):
        return response
    while True:
        try:
            module._idle_tick += 1
            next(response.gen)
        except StopIteration as stopped:
            return {"id": response.rid, "ok": True, "result": stopped.value}
        except Exception as exc:
            return {"id": response.rid, "ok": False, "error": str(exc)}


def run(cmd, **args):
    return call(bridge, cmd, **args)


SESSION = bridge.SESSION_FINGERPRINT


class Stub(object):
    """Install attributes on fake FL modules; remove them again."""

    def __init__(self, *items):
        self.items = items
        self.saved = []

    def __enter__(self):
        for module, name, value in self.items:
            self.saved.append((module, name, getattr(module, name, None), hasattr(module, name)))
            setattr(module, name, value)
        return self

    def __exit__(self, *exc):
        for module, name, old, had in reversed(self.saved):
            if had:
                setattr(module, name, old)
            elif hasattr(module, name):
                delattr(module, name)
        self.saved = []   # the same Stub may be entered again (module-level constants)


def reset(names=None):
    _state.reset()
    _state.PATTERNS = {}
    for number, name in enumerate(names or ["Drums", "Bass", "Lead", "Fill"], 1):
        pattern = _state.Pattern(number)
        pattern.name = name
        _state.PATTERNS[number] = pattern
    _state.CURRENT_PATTERN = 1


def order():
    return [_state.PATTERNS[n].name for n in sorted(_state.PATTERNS)]


def renumber(items):
    _state.PATTERNS = {}
    for number, pattern in enumerate(items, 1):
        pattern.number = number
        _state.PATTERNS[number] = pattern


def fake_clone_current():
    """clonePattern() on the current pattern; the clone is inserted right after it."""
    items = [_state.PATTERNS[n] for n in sorted(_state.PATTERNS)]
    at = _state.CURRENT_PATTERN
    copy = _state.Pattern(0)
    copy.name = items[at - 1].name + " clone"
    copy.color, copy.length = items[at - 1].color, items[at - 1].length
    items.insert(at, copy)
    renumber(items)


def fake_clone_indexed(index):
    items = [_state.PATTERNS[n] for n in sorted(_state.PATTERNS)]
    copy = _state.Pattern(0)
    copy.name = items[index - 1].name + " copy"
    copy.color, copy.length = items[index - 1].color, items[index - 1].length
    items.append(copy)
    renumber(items)


def fake_move(source, destination):
    items = [_state.PATTERNS[n] for n in sorted(_state.PATTERNS)]
    items.insert(destination - 1, items.pop(source - 1))
    renumber(items)


def undo_count():
    return len(_state.UNDO)


# ------------------------------------------------------------------ REC and Picker stand-ins (16.11.2026)

SWING_OFFSET = 12        # the proven live value of midi.REC_Chan_SwingMix; the resolver refuses any other
INVALID_ID = 2147483647  # midi.REC_InvalidID is a positive MaxInt live (not -1)
MAIN_EVENT = 1073741825


def swing_event(index):
    return index * 1024 + SWING_OFFSET        # the fake getRecEventId is index * 1024


REC_CONSTANTS = Stub((fake_midi, "REC_GetValue", 2), (fake_midi, "REC_UpdateValue", 1),
                     (fake_midi, "REC_UpdateControl", 16), (fake_midi, "REC_Chan_SwingMix", SWING_OFFSET),
                     (fake_midi, "REC_MainShuffle", MAIN_EVENT), (fake_midi, "REC_InvalidID", INVALID_ID))


class Rec(object):
    """general.processRECEvent stand-in: a value store; flag 2 reads, flag 17 (UpdateValue|UpdateControl) writes."""

    def __init__(self, store=None):
        self.store = dict(store or {})
        self.calls = []
        self.on_write = None        # callable(event, value) replacing the default store update
        self.fail_write = None      # exception raised instead of writing
        self.fail_read_after_write = None
        self.written = False
        self.read_hook = None       # callable(event) run before every read

    def __call__(self, event, value, flags):
        self.calls.append((event, value, flags))
        if flags == 2:
            if self.read_hook is not None:
                self.read_hook(event)
            if self.written and self.fail_read_after_write is not None:
                raise self.fail_read_after_write
            return self.store.get(event, 0)
        if self.fail_write is not None:
            raise self.fail_write
        self.written = True
        if self.on_write is not None:
            self.on_write(event, value)
        else:
            self.store[event] = value
        return value

    def writes(self):
        return [c for c in self.calls if c[2] != 2]


def swing_rec(raw=32, others=None):
    rec = Rec({swing_event(i): (others or {}).get(i, raw if i == 1 else 10 + i) for i in range(3)})
    return rec


def check_swing_read():
    print("\n-- channel.swing_get (raw REC read, read flag only) --")
    reset()
    rec = swing_rec()
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        res = run("channel.swing_get", channel=1, index_scope="global")
        out = res.get("result", {})
        check("two reads of the channel's swing mix event, both with REC_GetValue only",
              res["ok"] and rec.calls == [(swing_event(1), 0, 2)] * 2, (res, rec.calls))
        check("raw_value, rec_offset and channel are reported; the unit is marked unverified",
              out.get("raw_value") == 32 and out.get("rec_offset") == SWING_OFFSET and out.get("channel") == 1
              and out.get("index_scope") == "global" and out.get("semantics_verified") is False
              and out.get("project_modified") is False and out.get("scope") == "channel_swing_mix_rec", out)
        del rec.calls[:]
        for label, args in (("a missing index_scope", {"channel": 1}), ("a channel out of range", {"channel": 9, "index_scope": "global"}),
                            ("an extra argument", {"channel": 1, "index_scope": "global", "swing": 0.5})):
            res = run("channel.swing_get", **args)
            check("%s is refused with no REC call" % label, not res["ok"] and rec.calls == [], (res, rec.calls))
        flips = iter([32, 33, 33, 33])
        with Stub((fake_general, "processRECEvent", lambda event, value, flags: next(flips))):
            res = run("channel.swing_get", channel=1, index_scope="global")
        check("two unequal reads are refused", not res["ok"] and "changed during observation" in res["error"], res)
    for label, items in (("REC_GetValue differing from 2", [(fake_midi, "REC_GetValue", 3)]),
                         ("REC_GetValue missing", [(fake_midi, "REC_GetValue", None)])):
        rec = swing_rec()
        with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), *items):
            res = run("channel.swing_get", channel=1, index_scope="global")
        check("%s: refused with ZERO REC calls" % label, not res["ok"] and rec.calls == [], (res, rec.calls))


def check_swing():
    print("\n-- channel.swing (REC write, flags pinned, other channels watched) --")
    reset()
    args = dict(channel=1, index_scope="global", swing=0.6, session_fingerprint=SESSION, expected_before={"swing_raw": 32})
    rec = swing_rec()
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        undo = undo_count()
        res = run("channel.swing", **args)
        out = res.get("result", {})
        check("exactly one write: the channel's swing mix event, raw = round(0.6 * 128) = 77, flags 1|16",
              res["ok"] and rec.writes() == [(swing_event(1), 77, 17)], (res, rec.writes()))
        check("every other REC call uses the read flag only", all(c[2] == 2 for c in rec.calls if c[2] != 17), rec.calls)
        check("the result carries the raw units and verifies", out["requested"] == 0.6 and out["requested_raw"] == 77
              and out["before"] == {"swing_raw": 32} and out["after"] == {"swing_raw": 77}
              and out["other_channels_unchanged"] is True and out["verified"] is True, out)
        check("an undo point and the precondition report", out["undo_point_created"] is True and undo_count() == undo + 1
              and out["session_precondition_applied"] is True and out["expected_before_applied"] is True, out)
        for swing, raw in ((0.0, 0), (1.0, 128), (0.5, 64), (0.5 / 128, 0)):
            del rec.calls[:]
            res = run("channel.swing", channel=1, index_scope="global", swing=swing)
            check("swing %r writes raw %d" % (swing, raw), res["ok"] and rec.writes()[-1][1] == raw
                  and res["result"]["requested_raw"] == raw and res["result"]["verified"] is True, (res, rec.writes()))

    print("\n-- channel.swing: a write that missed, or that moved another channel, is not verified --")
    rec = swing_rec()
    rec.on_write = lambda event, value: None
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        out = run("channel.swing", channel=1, index_scope="global", swing=0.6)["result"]
        check("a write FL ignored is verified false", out["verified"] is False and out["after"]["swing_raw"] == 32
              and out["other_channels_unchanged"] is True, out)
    rec = swing_rec()

    def also_moves_channel_two(event, value):
        rec.store[event] = value
        rec.store[swing_event(2)] = 99
    rec.on_write = also_moves_channel_two
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        out = run("channel.swing", channel=1, index_scope="global", swing=0.6)["result"]
        check("another channel's swing mix that moved makes other_channels_unchanged false and verified false",
              out["after"]["swing_raw"] == 77 and out["other_channels_unchanged"] is False and out["verified"] is False, out)

    print("\n-- channel.swing: an exception once the REC write was entered is outcome unknown --")
    rec = swing_rec()
    rec.fail_write = RuntimeError("boom")
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        res = run("channel.swing", **args)
        check("an exception from the write is outcome unknown, not refused, and the write is not retried",
              not res["ok"] and "outcome unknown" in res["error"] and "nothing was changed" not in res["error"]
              and len(rec.writes()) == 1, (res, rec.calls))
    rec = swing_rec()
    rec.fail_read_after_write = RuntimeError("read failed")
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        res = run("channel.swing", **args)
        check("an exception while reading back after the write is outcome unknown",
              not res["ok"] and "outcome unknown" in res["error"] and len(rec.writes()) == 1, (res, rec.calls))

    print("\n-- channel.swing refusals: nothing is called --")
    cases = [
        ("a stale expected swing_raw", dict(args, expected_before={"swing_raw": 33}), "nothing was changed"),
        ("an old swing key", dict(args, expected_before={"swing": 0.25}), "unsupported fields"),
        ("an empty expected_before", dict(args, expected_before={}), "must not be empty"),
        ("a stale session", dict(args, session_fingerprint="0" * 32), "session precondition"),
        ("a swing above 1", dict(args, swing=1.5), "swing"),
        ("a boolean swing", dict(args, swing=True), "swing"),
        ("a text swing", dict(args, swing="0.5"), "swing"),
        ("a missing swing", {k: v for k, v in args.items() if k != "swing"}, "swing"),
        ("a missing index_scope", {k: v for k, v in args.items() if k != "index_scope"}, "index_scope"),
        ("a channel out of range", dict(args, channel=9), "channel"),
        ("an unknown argument", dict(args, x=1), "accepts only"),
    ]
    rec = swing_rec()
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        snapshot = (undo_count(), dict(rec.store))
        for label, bad, text in cases:
            del rec.calls[:]
            res = run("channel.swing", **bad)
            check("%s is refused" % label, not res["ok"] and text in res["error"] and "outcome unknown" not in res["error"]
                  and rec.writes() == [], (res, rec.writes()))
        check("nothing changed: store and undo history", (undo_count(), rec.store) == snapshot)

    print("\n-- channel.swing: the REC flag constants are pinned, refusal with ZERO REC calls --")
    for label, name, value in (("REC_GetValue", "REC_GetValue", 3), ("REC_UpdateValue", "REC_UpdateValue", 2),
                               ("REC_UpdateControl (the fake value 32)", "REC_UpdateControl", 32),
                               ("REC_GetValue missing", "REC_GetValue", None), ("REC_UpdateValue as a bool", "REC_UpdateValue", True)):
        rec = swing_rec()
        with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_midi, name, value)):
            res = run("channel.swing", **args)
        check("%s differing from the live value refuses with nothing called" % label,
              not res["ok"] and rec.calls == [] and "nothing was changed" in res["error"], (res, rec.calls))
    rec = swing_rec()
    with Stub((fake_general, "processRECEvent", rec)):   # no REC constants at all (the fake's own midi module)
        res = run("channel.swing", **args)
    check("the fake's own constants (REC_UpdateControl 32, no REC_GetValue) are refused", not res["ok"] and rec.calls == [], res)
    rec = swing_rec()
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", None)):
        res = run("channel.swing", **args)
    check("a missing processRECEvent is refused", not res["ok"] and "nothing was changed" in res["error"], res)


def check_main_swing():
    print("\n-- general.main_shuffle_set (REC_MainShuffle, getSwing as the second observation) --")
    reset()
    args = dict(swing=0.75, session_fingerprint=SESSION, expected_before={"swing_raw": 0})

    def getter_for(rec):
        return lambda: rec.store.get(MAIN_EVENT, 0) / 128.0
    rec = Rec({MAIN_EVENT: 0})
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_channels, "getSwing", getter_for(rec))):
        undo = undo_count()
        res = run("general.main_shuffle_set", **args)
        out = res.get("result", {})
        check("exactly one write: REC_MainShuffle, raw = round(0.75 * 128) = 96, flags 1|16",
              res["ok"] and rec.writes() == [(MAIN_EVENT, 96, 17)], (res, rec.writes()))
        check("the result carries raw units, the getter observation and verifies",
              out["requested"] == 0.75 and out["requested_raw"] == 96 and out["before"] == {"swing_raw": 0}
              and out["after"] == {"swing_raw": 96, "get_swing": 0.75} and out["getter_agrees"] is True
              and out["verified"] is True and out["undo_point_created"] is True and undo_count() == undo + 1, out)
    rec = Rec({MAIN_EVENT: 0})
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_channels, "getSwing", lambda: 0.1)):
        out = run("general.main_shuffle_set", **args)["result"]
        check("a getter that disagrees with the written raw value makes getter_agrees false and verified false",
              out["after"]["swing_raw"] == 96 and out["getter_agrees"] is False and out["verified"] is False, out)
    rec = Rec({MAIN_EVENT: 0})
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_channels, "getSwing", None)):
        out = run("general.main_shuffle_set", **args)["result"]
        check("without getSwing the agreement is unknown (None) and the REC readback alone verifies",
              out["getter_agrees"] is None and out["after"]["get_swing"] is None and out["verified"] is True, out)
    rec = Rec({MAIN_EVENT: 0})
    rec.on_write = lambda event, value: None
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_channels, "getSwing", getter_for(rec))):
        out = run("general.main_shuffle_set", **args)["result"]
        check("a write FL ignored is verified false", out["after"]["swing_raw"] == 0 and out["verified"] is False, out)
    for swing, raw in ((0.0, 0), (1.0, 128), (0.5 / 128, 0)):
        rec = Rec({MAIN_EVENT: 5})
        with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_channels, "getSwing", getter_for(rec))):
            out = run("general.main_shuffle_set", swing=swing)["result"]
            check("swing %r writes raw %d" % (swing, raw), out["requested_raw"] == raw and out["verified"] is True, out)

    print("\n-- general.main_shuffle_set: an exception once the REC write was entered is outcome unknown --")
    for label, setup in (("the write", lambda r: setattr(r, "fail_write", RuntimeError("boom"))),
                         ("the readback", lambda r: setattr(r, "fail_read_after_write", RuntimeError("late")))):
        rec = Rec({MAIN_EVENT: 0})
        setup(rec)
        with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
            res = run("general.main_shuffle_set", **args)
        check("an exception from %s is outcome unknown and not retried" % label,
              not res["ok"] and "outcome unknown" in res["error"] and len(rec.writes()) == 1, (res, rec.calls))
    rec = Rec({MAIN_EVENT: 0})

    def exploding_getter():
        raise RuntimeError("getter")
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_channels, "getSwing", exploding_getter)):
        res = run("general.main_shuffle_set", **args)
    check("an exception from getSwing after the write is outcome unknown", not res["ok"] and "outcome unknown" in res["error"], res)

    print("\n-- general.main_shuffle_set refusals: nothing is called --")
    cases = [("a stale expected swing_raw", dict(args, expected_before={"swing_raw": 1}), "nothing was changed"),
             ("a stale session", dict(args, session_fingerprint="0" * 32), "session precondition"),
             ("a swing below 0", dict(args, swing=-0.1), "swing"), ("a boolean swing", dict(args, swing=True), "swing"),
             ("a missing swing", {k: v for k, v in args.items() if k != "swing"}, "swing"),
             ("an unknown argument", dict(args, channel=1), "accepts only"),
             ("an old expected key", dict(args, expected_before={"swing": 0.0}), "unsupported fields")]
    rec = Rec({MAIN_EVENT: 0})
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        for label, bad, text in cases:
            del rec.calls[:]
            res = run("general.main_shuffle_set", **bad)
            check("%s is refused" % label, not res["ok"] and text in res["error"] and rec.writes() == []
                  and "outcome unknown" not in res["error"], (res, rec.calls))
    for label, name, value in (("REC_GetValue", "REC_GetValue", 3), ("REC_UpdateValue", "REC_UpdateValue", 2),
                               ("REC_UpdateControl", "REC_UpdateControl", 32), ("REC_MainShuffle", "REC_MainShuffle", 536870914),
                               ("REC_MainShuffle missing", "REC_MainShuffle", None)):
        rec = Rec({MAIN_EVENT: 0})
        with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_midi, name, value)):
            res = run("general.main_shuffle_set", **args)
        check("%s differing from the live value refuses with nothing called" % label,
              not res["ok"] and rec.calls == [] and "nothing was changed" in res["error"], (res, rec.calls))


def check_main_shuffle_reads():
    print("\n-- channels.main_shuffle falls back to getSwing --")
    reset()
    res = run("channels.main_shuffle")
    check("neither getShuffle nor getSwing: refused", not res["ok"] and "unavailable" in res["error"], res)
    with Stub((fake_channels, "getSwing", lambda: 0.75)):
        res = run("channels.main_shuffle")
        out = res.get("result", {})
        check("without getShuffle the main swing is read through getSwing and says so",
              res["ok"] and out["shuffle_normalized"] == 0.75 and out["observation_basis"] == "two_equal_immediate_getSwing_reads", res)
    with Stub((fake_channels, "getShuffle", lambda: 0.25), (fake_channels, "getSwing", lambda: 0.75)):
        out = run("channels.main_shuffle")["result"]
        check("getShuffle still wins when FL has it", out["shuffle_normalized"] == 0.25
              and out["observation_basis"] == "two_equal_immediate_getShuffle_reads", out)
    values = iter([0.5, 0.6, 0.6, 0.6])
    with Stub((fake_channels, "getSwing", lambda: next(values))):
        res = run("channels.main_shuffle")
        check("two unequal getSwing reads are refused", not res["ok"] and "changed during observation" in res["error"], res)
    with Stub((fake_channels, "getSwing", lambda: True)):
        check("a boolean getSwing value is refused", not run("channels.main_shuffle")["ok"])
    check("arguments are refused", not run("channels.main_shuffle", x=1)["ok"])


# ------------------------------------------------------------------ pattern.move

class Picker(object):
    """selectPattern / deselectAll / movePattern stand-ins on the fake patterns; movePattern moves the ONE selected
    pattern by `direction` and the selection and the current pattern follow it (the live finding, E5)."""

    def __init__(self):
        self.calls = []
        self.pin_fails = False        # selectPattern does nothing
        self.move_noop = False        # movePattern does nothing
        self.move_wrong = False       # movePattern moves the other way
        self.fail_select = None
        self.fail_move = None
        self.fail_after_move = None
        self.group = -1               # the active pattern group; -1 is "All patterns"
        self.after_select = None      # callable run right after selectPattern (the selection changes during the idle tick)

    def deselect(self):
        self.calls.append(("deselectAll",))
        for pattern in _state.PATTERNS.values():
            pattern.selected = False

    def select(self, index, value=-1, *rest):
        self.calls.append(("selectPattern", index, value))
        if self.fail_select is not None:
            raise self.fail_select
        if not self.pin_fails:
            _state.PATTERNS[index].selected = True
        if self.after_select is not None:
            self.after_select()

    def move(self, direction):
        self.calls.append(("movePattern", direction))
        if self.fail_move is not None:
            raise self.fail_move
        if self.move_noop:
            return
        items = [_state.PATTERNS[n] for n in sorted(_state.PATTERNS)]
        selected = [i for i, p in enumerate(items, 1) if p.selected]
        if len(selected) != 1:
            return
        source = selected[0]
        target = source + (-direction if self.move_wrong else direction)
        if 1 <= target <= len(items):
            items.insert(target - 1, items.pop(source - 1))
            renumber(items)
            _state.CURRENT_PATTERN = target
        if self.fail_after_move is not None:
            raise self.fail_after_move

    def stubs(self):
        return Stub((fake_patterns, "deselectAll", self.deselect), (fake_patterns, "selectPattern", self.select),
                    (fake_patterns, "movePattern", self.move),
                    (fake_patterns, "getActivePatternGroup", lambda: self.group))

    def native(self, name):
        return [c for c in self.calls if c[0] == name]


def selected():
    return [n for n in sorted(_state.PATTERNS) if _state.PATTERNS[n].selected]


def check_move():
    print("\n-- pattern.move: one step, Picker selection pinned first --")
    reset()
    _state.PATTERNS[1].selected, _state.PATTERNS[4].selected = True, True      # a multi-selection to be replaced
    picker = Picker()
    args = dict(pattern=3, direction=-1, session_fingerprint=SESSION, expected_before={"pattern_count": 4, "name": "Lead"})
    with picker.stubs():
        undo = undo_count()
        res = run("pattern.move", **args)
        out = res.get("result", {})
        check("selection pinned (deselectAll, selectPattern(3, 1)) and ONE movePattern(-1) call, in that order",
              res["ok"] and picker.calls == [("deselectAll",), ("selectPattern", 3, 1), ("movePattern", -1)], (res, picker.calls))
        check("pattern 3 took the previous number: Drums, Lead, Bass, Fill",
              order() == ["Drums", "Lead", "Bass", "Fill"] and out["moved_to"] == 2, (order(), out))
        check("it verifies: the order matches the one-step move and the two rows differ",
              out["verified"] is True and out["order_matches_one_step"] is True and out["rows_distinguishable"] is True
              and out["order_unchanged"] is False, out)
        check("the Picker side effects are reported and not restored",
              out["previous_selection"] == [1, 4] and out["after_selection"] == [2] and selected() == [2]
              and out["previous_current_pattern"] == 1 and out["after_current_pattern"] == 2
              and out["picker_selection_changed"] is True, out)
        check("counts, undo point and the precondition report", out["before"] == {"pattern_count": 4, "name": "Lead"}
              and out["after"] == {"pattern_count": 4} and out["requested"] == {"pattern": 3, "direction": -1}
              and out["undo_point_created"] is True and undo_count() == undo + 1
              and out["session_precondition_applied"] is True and out["expected_before_applied"] is True, out)
    reset()
    picker = Picker()
    with picker.stubs():
        out = run("pattern.move", pattern=2, direction=1)["result"]
        check("direction 1 moves the pattern to the next number", order() == ["Drums", "Lead", "Bass", "Fill"]
              and out["moved_to"] == 3 and out["verified"] is True, (order(), out))
        out = run("pattern.move", pattern=1, direction=1)["result"]
        check("the first pattern can move up one", order() == ["Lead", "Drums", "Bass", "Fill"] and out["moved_to"] == 2, order())
        out = run("pattern.move", pattern=4, direction=-1)["result"]
        check("the last pattern can move down one", order() == ["Lead", "Drums", "Fill", "Bass"] and out["moved_to"] == 3, order())

    print("\n-- pattern.move: rows that cannot show the move give None, never True --")
    reset(["A", "A", "C", "D"])
    picker = Picker()
    with picker.stubs():
        out = run("pattern.move", pattern=1, direction=1)["result"]
        check("two patterns with the same name, color and length: the order cannot show it, verified None",
              out["verified"] is None and out["order_matches_one_step"] is True and out["rows_distinguishable"] is False
              and out["moved_to"] == 2 and out["order_unchanged"] is True, out)
    reset(["A", "A", "C", "D"])
    _state.PATTERNS[2].color = 0x112233
    picker = Picker()
    with picker.stubs():
        out = run("pattern.move", pattern=1, direction=1)["result"]
        check("a different color tells equal names apart: verified True", out["verified"] is True
              and out["rows_distinguishable"] is True, out)

    print("\n-- pattern.move: a move that did not happen, or went elsewhere, is verified False --")
    for label, flag, expected_to in (("movePattern did nothing", "move_noop", 3), ("movePattern went the other way", "move_wrong", 1)):
        reset()
        picker = Picker()
        setattr(picker, flag, True)
        with picker.stubs():
            out = run("pattern.move", pattern=3, direction=-1 if flag == "move_noop" else 1)["result"]
        check("%s: verified False" % label, out["verified"] is False and out["order_matches_one_step"] is False, out)

    print("\n-- pattern.move: a selection that cannot be pinned is outcome unknown and movePattern is NOT called --")
    reset()
    picker = Picker()
    picker.pin_fails = True
    with picker.stubs():
        res = run("pattern.move", **args)
        check("selectPattern ignored: unknown, movePattern not called, nothing moved",
              not res["ok"] and "could not be pinned" in res["error"] and "nothing was changed" not in res["error"]
              and picker.native("movePattern") == [] and order() == ["Drums", "Bass", "Lead", "Fill"], (res, picker.calls))
    reset()
    picker = Picker()
    picker.fail_select = RuntimeError("select failed")
    with picker.stubs():
        res = run("pattern.move", **args)
        check("an exception from selectPattern is outcome unknown and movePattern is not called",
              not res["ok"] and "outcome unknown" in res["error"] and picker.native("movePattern") == [], (res, picker.calls))
    reset()
    picker = Picker()
    with picker.stubs(), Stub((fake_patterns, "isPatternSelected", lambda index: "yes")):
        res = run("pattern.move", **args)
        check("an unreadable Picker selection is refused before anything is called", not res["ok"]
              and "nothing was changed" in res["error"] and picker.calls == [], (res, picker.calls))

    print("\n-- pattern.move: an exception once the native call was entered is outcome unknown --")
    for label, setup in (("movePattern raising before it moved", lambda p: setattr(p, "fail_move", RuntimeError("boom"))),
                         ("movePattern raising after it moved", lambda p: setattr(p, "fail_after_move", RuntimeError("late")))):
        reset()
        picker = Picker()
        setup(picker)
        with picker.stubs():
            res = run("pattern.move", **args)
            check("%s: outcome unknown, one call, no retry" % label, not res["ok"] and "outcome unknown" in res["error"]
                  and len(picker.native("movePattern")) == 1, (res, picker.calls))

    print("\n-- pattern.move refusals (range and guards): no selection, no move --")
    reset()
    picker = Picker()
    with picker.stubs():
        snapshot = (order(), undo_count(), _state.CURRENT_PATTERN, selected())
        cases = [
            ("pattern 1 down", {"pattern": 1, "direction": -1}, "cannot move"),
            ("the last pattern up", {"pattern": 4, "direction": 1}, "cannot move"),
            ("a pattern that does not exist", {"pattern": 9, "direction": 1}, "outside the existing patterns"),
            ("pattern 0", {"pattern": 0, "direction": 1}, "pattern number must be within"),
            ("direction 0", {"pattern": 2, "direction": 0}, "direction must be 1 or -1"),
            ("direction 2", {"pattern": 2, "direction": 2}, "direction must be 1 or -1"),
            ("a boolean direction", {"pattern": 2, "direction": True}, "must be an integer"),
            ("a text direction", {"pattern": 2, "direction": "1"}, "must be an integer"),
            ("no direction", {"pattern": 2}, "direction"),
            ("the old destination argument", {"pattern": 2, "destination": 3}, "accepts only"),
            ("a text pattern", {"pattern": "2", "direction": 1}, "must be an integer"),
            ("a stale session", {"pattern": 2, "direction": 1, "session_fingerprint": "0" * 32}, "session precondition"),
            ("a stale pattern count", {"pattern": 2, "direction": 1, "expected_before": {"pattern_count": 3}}, "nothing was changed"),
            ("a wrong source name", {"pattern": 2, "direction": 1, "expected_before": {"name": "Drums"}}, "nothing was changed"),
            ("an unknown expected key", {"pattern": 2, "direction": 1, "expected_before": {"x": 1}}, "unsupported fields"),
            ("an empty expected_before", {"pattern": 2, "direction": 1, "expected_before": {}}, "must not be empty"),
        ]
        for label, bad, text in cases:
            res = run("pattern.move", **bad)
            check("%s is refused" % label, not res["ok"] and text in res["error"] and "outcome unknown" not in res["error"], res)
        check("no native call was made and nothing changed (order, undo, current pattern, selection)",
              picker.calls == [] and (order(), undo_count(), _state.CURRENT_PATTERN, selected()) == snapshot, picker.calls)
    reset()
    with Stub((fake_patterns, "getActivePatternGroup", lambda: -1)):      # the group check comes first; this case is about the missing natives
        res = run("pattern.move", pattern=2, direction=1)
    check("a missing movePattern/selectPattern is refused with nothing changed", not res["ok"]
          and "unavailable" in res["error"] and "nothing was changed" in res["error"], res)
    handler = open(PATH, encoding="utf-8").read().split("def cmd_pattern_move")[1].split("def cmd_channel_swing_get")[0]
    check("the handler takes no destination any more", "destination" not in handler)
    reset()


def call_steps(cmd, steps, **args):
    """Like run(), but counts the generator steps (idle ticks) in steps[0]; the bridge runs one step per tick."""
    response = bridge._dispatch({"id": 1, "cmd": cmd, "args": args})
    if not isinstance(response, bridge._Job):
        return response
    while True:
        try:
            bridge._idle_tick += 1
            steps[0] += 1
            next(response.gen)
        except StopIteration as stopped:
            return {"id": response.rid, "ok": True, "result": stopped.value}
        except Exception as exc:
            return {"id": response.rid, "ok": False, "error": str(exc)}


def check_move_hardening():
    print("\n-- pattern.move (19.11.2026): All patterns only, the whole domain checked in the move's own callback --")
    args = dict(pattern=3, direction=-1, session_fingerprint=SESSION, expected_before={"pattern_count": 4, "name": "Lead"})
    untouched = ["Drums", "Bass", "Lead", "Fill"]

    for label, group in (("another pattern group is active", 2), ("the first group (0) is active", 0)):
        reset()
        picker = Picker()
        picker.group = group
        with picker.stubs():
            snapshot = (undo_count(), selected())
            res = run("pattern.move", **args)
            check("%s: refused, nothing called, nothing changed" % label,
                  not res["ok"] and "All patterns" in res["error"] and "nothing was changed" in res["error"]
                  and picker.calls == [] and (undo_count(), selected()) == snapshot and order() == untouched, (res, picker.calls))
    for label, value in (("getActivePatternGroup missing", None), ("getActivePatternGroup returns a bool", True),
                         ("getActivePatternGroup returns text", "-1")):
        reset()
        picker = Picker()
        replacement = None if value is None else (lambda value=value: value)
        with picker.stubs(), Stub((fake_patterns, "getActivePatternGroup", replacement)):
            res = run("pattern.move", **args)
            check("%s: refused, nothing called" % label,
                  not res["ok"] and "nothing was changed" in res["error"] and picker.calls == [], (res, picker.calls))
    reset()
    picker = Picker()

    def raising():
        raise RuntimeError("group unreadable")
    with picker.stubs(), Stub((fake_patterns, "getActivePatternGroup", raising)):
        res = run("pattern.move", **args)
        check("getActivePatternGroup raising: refused, nothing called", not res["ok"] and picker.calls == [], (res, picker.calls))

    extra = {}

    def hooked_reader(action):
        """isPatternSelected stand-in; `action` runs once, when the first (chunked) read reaches the last number."""
        state = {"fired": False}

        def reader(index):
            if index == 999 and not state["fired"]:
                state["fired"] = True
                action()
            pattern = _state.PATTERNS.get(index)
            return extra.get(index, False) if pattern is None else pattern.selected
        return reader

    def unknown_case(label, action, expect_text):
        reset()
        extra.clear()
        picker = Picker()
        picker.after_select = lambda: action(picker)      # runs right after selectPattern, before the idle tick and the final check
        with picker.stubs(), Stub((fake_patterns, "isPatternSelected", hooked_reader(lambda: None))):
            res = run("pattern.move", **args)
        check("%s: unknown, movePattern NOT called" % label,
              not res["ok"] and "outcome unknown" in res["error"] and expect_text in res["error"]
              and "was NOT called" in res["error"] and picker.native("movePattern") == []
              and order()[:4] == untouched, (res, picker.calls))

    def select_earlier(picker):
        _state.PATTERNS[1].selected = True            # an EARLIER index than the pinned pattern, after the first read
    unknown_case("a selection added to an earlier index between the first read and the final check", select_earlier, "selected [1, 3]")

    def select_later(picker):
        _state.PATTERNS[4].selected = True
    unknown_case("a selection added to a later index", select_later, "selected [3, 4]")

    def select_above_count(picker):
        extra[900] = True                             # above patternCount (4) but inside patternMax (999)
    unknown_case("a selected pattern above patternCount but within patternMax (added late)", select_above_count, "selected [3, 900]")

    def change_group(picker):
        picker.group = 5
    unknown_case("the pattern group changed before the final check", change_group, "all-patterns group False")

    def add_pattern(picker):
        _state.PATTERNS[5] = _state.Pattern(5)
        _state.PATTERNS[5].selected = False
    unknown_case("the pattern count changed before the final check", add_pattern, "pattern count 5")

    reset()
    picker = Picker()
    extra.clear()
    extra[900] = True                                 # selected from the start; deselectAll never clears it
    with picker.stubs(), Stub((fake_patterns, "isPatternSelected", hooked_reader(lambda: None))):
        res = run("pattern.move", **args)
        check("a selection above patternCount (900) that stays selected is seen: unknown, no move",
              not res["ok"] and "outcome unknown" in res["error"] and "selected [3, 900]" in res["error"]
              and picker.native("movePattern") == [], (res, picker.calls))
    extra.clear()

    print("\n-- pattern.move: the final check and movePattern run in ONE callback (no yield between them) --")
    reset()
    picker = Picker()
    steps = [0]
    log = []
    real_reader = fake_patterns.isPatternSelected

    def logging_reader(index):
        if index == 999:
            log.append(("read-end", steps[0]))
        return real_reader(index)

    def logging_move(direction):
        log.append(("move", steps[0]))
        return picker.move(direction)

    def logging_group():
        log.append(("group", steps[0]))
        return -1
    with picker.stubs(), Stub((fake_patterns, "isPatternSelected", logging_reader), (fake_patterns, "movePattern", logging_move),
                              (fake_patterns, "getActivePatternGroup", logging_group)):
        res = call_steps("pattern.move", steps, **args)
    names = [entry[0] for entry in log]
    moves = [entry[1] for entry in log if entry[0] == "move"]
    before = log[:names.index("move")] if "move" in names else []
    ends = [entry[1] for entry in before if entry[0] == "read-end"]
    groups = [entry[1] for entry in before if entry[0] == "group"]
    check("the move succeeded with one movePattern call", res["ok"] and len(moves) == 1, (res, log))
    check("the last whole-domain read (to 999), the last group read and movePattern happen in the same step (no yield)",
          len(moves) == 1 and ends and groups and ends[-1] == moves[0] and groups[-1] == moves[0], log)
    check("the earlier chunked read to 999 happened in an earlier step than the final check",
          len(ends) >= 2 and ends[0] < ends[-1], log)
    reset()


def check_swing_hardening():
    print("\n-- channel.swing / channel.swing_get (19.11.2026): one resolver, global index, unreadable channels --")
    reset()

    def raises(fn, text):
        try:
            fn()
        except ValueError as exc:
            return text in str(exc)
        return False

    base = lambda index, g=False: index * 1024
    with REC_CONSTANTS, Stub((fake_channels, "getRecEventId", base)):
        check("the resolver returns base + 12 for a valid channel", bridge._swing_mix_event(1) == 1024 + 12)
        with Stub((fake_midi, "REC_Chan_SwingMix", 24)):
            check("an offset other than 12 is refused", raises(lambda: bridge._swing_mix_event(1), "differs from the proven live value"))
        with Stub((fake_midi, "REC_Chan_SwingMix", None)):
            check("a missing offset is refused", raises(lambda: bridge._swing_mix_event(1), "unavailable"))
        with Stub((fake_midi, "REC_InvalidID", None)):
            check("a missing REC_InvalidID is refused", raises(lambda: bridge._swing_mix_event(1), "REC_InvalidID"))
        with Stub((fake_midi, "REC_InvalidID", True)):
            check("a boolean REC_InvalidID is refused", raises(lambda: bridge._swing_mix_event(1), "REC_InvalidID"))
        with Stub((fake_channels, "getRecEventId", lambda i, g=False: INVALID_ID)):
            check("a base equal to REC_InvalidID is refused", raises(lambda: bridge._swing_mix_event(1), "no valid REC event base"))
        with Stub((fake_channels, "getRecEventId", lambda i, g=False: INVALID_ID - SWING_OFFSET)):
            check("a base whose event would equal REC_InvalidID is refused", raises(lambda: bridge._swing_mix_event(1), "no valid REC event base"))
        with Stub((fake_channels, "getRecEventId", lambda i, g=False: -5)):
            check("a negative base is refused", raises(lambda: bridge._swing_mix_event(1), "no valid REC event base"))
        with Stub((fake_channels, "getRecEventId", lambda i, g=False: True)):
            check("a boolean base is refused", raises(lambda: bridge._swing_mix_event(1), "no valid REC event base"))
        with Stub((fake_channels, "getRecEventId", None)):
            check("a missing getRecEventId is refused", raises(lambda: bridge._swing_mix_event(1), "unavailable"))

    print("\n-- getRecEventId is always called with (index, True) --")
    seen = []

    def recording(index, *rest):
        seen.append((index, rest))
        return index * 1024
    rec = swing_rec()
    with REC_CONSTANTS, Stub((fake_channels, "getRecEventId", recording), (fake_general, "processRECEvent", rec)):
        run("channel.swing_get", channel=1, index_scope="global")
        check("channel.swing_get: every call is (index, True)", seen and all(c == (1, (True,)) for c in seen), seen)
        del seen[:]
        res = run("channel.swing", channel=1, index_scope="global", swing=0.5)
        check("channel.swing: every call (the scan of all channels included) passes True",
              res["ok"] and seen and all(c[1] == (True,) for c in seen) and {c[0] for c in seen} == {0, 1, 2}, (res, seen))
    import ui as fake_ui
    del seen[:]
    with Stub((fake_channels, "getRecEventId", recording), (fake_midi, "REC_Chan_PianoRoll", 2048), (fake_midi, "EE_PR", 77),
              (fake_ui, "openEventEditor", lambda *a: None)):
        res = run("creative.prepare_piano_roll", channel=2, pattern=1, index_scope="global", session_fingerprint=SESSION)
        check("creative.prepare_piano_roll: getRecEventId(2, True)", res["ok"] and seen == [(2, (True,))], (res, seen))

    print("\n-- channel.swing: unreadable channels --")
    reset()
    args = dict(channel=1, index_scope="global", swing=0.6)

    def types(mapping):
        return Stub((fake_channels, "getChannelType", lambda index, g=False: mapping.get(index, 2)))

    for ctype in (0, 2):
        rec = swing_rec()
        rec.store[swing_event(2)] = INVALID_ID
        with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)), types({2: ctype}):
            undo = undo_count()
            res = run("channel.swing", **args)
            check("an unreadable channel of type %d refuses the write, nothing written, no undo point" % ctype,
                  not res["ok"] and "cannot be read" in res["error"] and "nothing was changed" in res["error"]
                  and rec.writes() == [] and undo_count() == undo, (res, rec.writes()))
    rec = swing_rec()
    rec.store[swing_event(1)] = INVALID_ID
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)), types({1: 4}):
        res = run("channel.swing", **args)
        check("the target channel itself unreadable is refused even when it is a clip", not res["ok"] and rec.writes() == [], (res, rec.writes()))
    for ctype in (4, 5):
        rec = swing_rec()
        rec.store[swing_event(2)] = INVALID_ID
        with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)), types({2: ctype}):
            res = run("channel.swing", **args)
            out = res.get("result", {})
            check("an unreadable clip channel (type %d) is accepted and listed in channels_without_swing" % ctype,
                  res["ok"] and out["channels_without_swing"] == [2] and out["other_channels_unchanged"] is True
                  and out["verified"] is True and len(rec.writes()) == 1, (res, rec.writes()))
    rec = swing_rec()
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        out = run("channel.swing", **args)["result"]
        check("with all channels readable channels_without_swing is empty", out["channels_without_swing"] == [], out)

    print("\n-- channel.swing: a readability change caused by the write is not verified --")
    rec = swing_rec()
    rec.store[swing_event(2)] = INVALID_ID
    rec.on_write = lambda event, value: (rec.store.__setitem__(event, value), rec.store.__setitem__(swing_event(2), 9))
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)), types({2: 4}):
        out = run("channel.swing", **args)["result"]
        check("a clip channel that becomes readable after the write: other_channels_unchanged false, not verified",
              out["other_channels_unchanged"] is False and out["verified"] is False, out)
    rec = swing_rec()
    rec.on_write = lambda event, value: (rec.store.__setitem__(event, value), rec.store.__setitem__(swing_event(0), INVALID_ID))
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        out = run("channel.swing", **args)["result"]
        check("a readable channel that becomes unreadable after the write: other_channels_unchanged false, not verified",
              out["other_channels_unchanged"] is False and out["verified"] is False, out)

    print("\n-- channel.swing: the event or its value changing during the scan is refused before the write --")
    rec = swing_rec()
    state = {"hit": False}

    def change_value_during_scan(event):
        if event == swing_event(2) and not state["hit"]:
            state["hit"] = True
            rec.store[swing_event(1)] = 40
    rec.read_hook = change_value_during_scan
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec)):
        res = run("channel.swing", **args)
        check("the target value changing during the scan: refused, nothing written",
              not res["ok"] and "changed during the scan" in res["error"] and "nothing was changed" in res["error"]
              and rec.writes() == [], (res, rec.writes()))
    rec = swing_rec()
    shift = {"value": 0}

    def moving(index, g=False):
        if index == 2:
            shift["value"] = 8            # the event of channel 1 would now resolve elsewhere
        return index * 1024 + shift["value"]
    with REC_CONSTANTS, Stub((fake_general, "processRECEvent", rec), (fake_channels, "getRecEventId", moving)):
        res = run("channel.swing", **args)
        check("the target event changing during the scan: refused, nothing written",
              not res["ok"] and "changed during the scan" in res["error"] and rec.writes() == [], (res, rec.writes()))
    reset()


def check_registration():
    print("\n-- registration --")
    writes = {"pattern.clone", "pattern.move", "channel.swing", "general.main_shuffle_set", "project.save"}
    check("the five writes are LEAN_WRITE_COMMANDS with handlers",
          writes <= bridge.LEAN_WRITE_COMMANDS and all(c in bridge.HANDLERS for c in writes))
    check("channel.swing_get is a read with a handler",
          "channel.swing_get" in bridge.READ_ONLY_COMMANDS and "channel.swing_get" in bridge.HANDLERS)
    check("none of the writes is a read, navigation or session command",
          not (writes & (bridge.READ_ONLY_COMMANDS | bridge.NAVIGATION_COMMANDS | bridge.SESSION_CONTROL_COMMANDS)))
    check("the read-only copy refuses all five writes at the gate",
          all(not call(readonly, c)["ok"] and "prohibited" in call(readonly, c)["error"] for c in writes))
    reset()
    with REC_CONSTANTS:
        res = call(readonly, "channel.swing_get", channel=0, index_scope="global")
    check("the swing read is a read: it is allowed in the read-only copy", readonly.LEAN_WRITES_ENABLED is False
          and "prohibited" not in str(res.get("error", "")), res)


def check_clone():
    print("\n-- pattern.clone --")
    reset()
    calls = []

    def recording_clone(*args):
        calls.append(args)
        fake_clone_indexed(*args)
    jumps = []

    def spy_jump(index):
        jumps.append(index)
    with Stub((fake_patterns, "clonePattern", recording_clone), (fake_patterns, "jumpToPattern", spy_jump)):
        before_undo = undo_count()
        res = run("pattern.clone", pattern=2, session_fingerprint=SESSION,
                  expected_before={"pattern_count": 4, "name": "Bass"})
        out = res.get("result", {})
        check("exactly one native call clonePattern(source) with the explicit index, no jumpToPattern",
              calls == [(2,)] and jumps == [], (calls, jumps))
        check("it verifies the count and the order of the old patterns", res["ok"] and out["verified"]
              and out["call_form"] == "explicit_index" and out["before_count"] == 4 and out["after_count"] == 5, res)
        check("clone content is reported as not verified", out["content_verified"] is False)
        check("the insertion point is derived from the lists, not assumed",
              out["new_pattern_index"] == 5 and out["new_pattern_name"] == "Bass copy"
              and out["new_pattern_determinable"] is True and out["new_pattern_candidates"] == [5], out)
        check("the order is Drums, Bass, Lead, Fill, Bass copy", order() == ["Drums", "Bass", "Lead", "Fill", "Bass copy"])
        check("selection is untouched and the undo point is reported",
              out["selection_changed"] is False and _state.CURRENT_PATTERN == 1 and out["undo_point_created"] is True
              and undo_count() == before_undo + 1, out)
        check("the precondition report names the guards", out["session_precondition_applied"] is True
              and out["expected_before_applied"] is True)
    reset()
    with Stub((fake_patterns, "clonePattern", lambda *a: None)):
        out = run("pattern.clone", pattern=1)["result"]
        check("a clone that did nothing is verified false", out["verified"] is False and out["count_verified"] is False
              and out["after_count"] == 4, out)

    def two_clones(index):
        fake_clone_indexed(1)
        fake_clone_indexed(1)
    reset()
    with Stub((fake_patterns, "clonePattern", two_clones)):
        out = run("pattern.clone", pattern=1)["result"]
        check("two new patterns are verified false", out["verified"] is False and out["after_count"] == 6, out)

    def reorder_and_add(index):
        fake_clone_indexed(index)
        fake_move(1, 4)
    reset()
    with Stub((fake_patterns, "clonePattern", reorder_and_add)):
        out = run("pattern.clone", pattern=1)["result"]
        check("a count that grew by one while the old patterns were reordered is verified false",
              out["count_verified"] is True and out["others_preserved"] is False and out["verified"] is False, out)

    print("\n-- pattern.clone: an exception after the native call is entered is unknown --")
    for label, error in (("a TypeError", TypeError("takes 0 positional arguments")), ("a RuntimeError", RuntimeError("boom"))):
        reset()
        attempts = []

        def failing(*args, error=error):
            attempts.append(args)
            raise error
        with Stub((fake_patterns, "clonePattern", failing)):
            res = run("pattern.clone", pattern=1)
            check("%s from clonePattern is outcome unknown, not refused" % label,
                  not res["ok"] and "outcome unknown" in res["error"] and "nothing was changed" not in res["error"], res)
            check("%s is not retried with another signature" % label, attempts == [(1,)], attempts)
    reset()

    def failing_after_clone(index):
        fake_clone_indexed(index)
        raise ValueError("late")
    with Stub((fake_patterns, "clonePattern", failing_after_clone)):
        res = run("pattern.clone", pattern=1)
        check("an exception raised by clonePattern after it changed FL is unknown", not res["ok"]
              and "outcome unknown" in res["error"], res)

    print("\n-- pattern.clone refusals (before any mutation) --")
    reset()
    with Stub((fake_patterns, "clonePattern", fake_clone_indexed)):
        snapshot = (order(), undo_count(), _state.CURRENT_PATTERN)
        cases = [
            ("a pattern that does not exist", {"pattern": 9}, "does not exist"),
            ("pattern 0", {"pattern": 0}, "pattern number must be within"),
            ("a text pattern", {"pattern": "1"}, "must be an integer"),
            ("a boolean pattern", {"pattern": True}, "must be an integer"),
            ("an unknown argument", {"pattern": 1, "x": 1}, "accepts only"),
            ("a stale session", {"pattern": 1, "session_fingerprint": "0" * 32}, "session precondition"),
            ("a stale pattern count", {"pattern": 1, "expected_before": {"pattern_count": 3}}, "nothing was changed"),
            ("a wrong source name", {"pattern": 1, "expected_before": {"name": "Bass"}}, "nothing was changed"),
            ("a non-integer count", {"pattern": 1, "expected_before": {"pattern_count": "4"}}, "must be an integer"),
            ("an unknown expected key", {"pattern": 1, "expected_before": {"x": 1}}, "unsupported fields"),
            ("an empty expected_before", {"pattern": 1, "expected_before": {}}, "must not be empty"),
        ]
        for label, args, text in cases:
            res = run("pattern.clone", **args)
            check("%s is refused" % label, not res["ok"] and text in res["error"]
                  and "outcome unknown" not in res["error"], res)
        check("nothing changed: order, undo history and selection",
              (order(), undo_count(), _state.CURRENT_PATTERN) == snapshot)
    reset()
    res = run("pattern.clone", pattern=1)
    check("a missing clonePattern is refused", not res["ok"] and "unavailable" in res["error"]
          and "nothing was changed" in res["error"], res)
    reset(["P%d" % n for n in range(1, 1000)])
    with Stub((fake_patterns, "clonePattern", fake_clone_indexed)):
        res = run("pattern.clone", pattern=1)
        check("the 999-pattern ceiling is refused", not res["ok"] and "maximum" in res["error"], res)
    reset()


def positional_project(names, length=24, lengths=None):
    """Patterns whose default names are positional ("Pattern N"), all of one distinctive length (or `lengths`)."""
    _state.reset()
    _state.PATTERNS = {}
    for number, name in enumerate(names, 1):
        pattern = _state.Pattern(number)
        pattern.name = name
        pattern.length = lengths[number - 1] if lengths else length
        _state.PATTERNS[number] = pattern
    _state.CURRENT_PATTERN = 1


def positional_clone(source, copy_name=None, move_selection=False):
    """clonePattern(source) as seen live: the copy goes right after the source; unnamed patterns are renamed by position."""
    def clone(index):
        assert index == source
        items = [_state.PATTERNS[n] for n in sorted(_state.PATTERNS)]
        copy = _state.Pattern(0)
        copy.name = copy_name or "Pattern 0"
        copy.color, copy.length = items[index - 1].color, items[index - 1].length
        items.insert(index, copy)
        renumber(items)
        for position, pattern in enumerate(items, 1):
            if pattern.name.startswith("Pattern "):
                pattern.name = "Pattern %d" % position
        if move_selection:
            _state.CURRENT_PATTERN = index + 1
    return clone


def check_clone_positional():
    print("\n-- pattern.clone with positional default names --")
    positional_project(["Pattern 1", "Pattern 2", "Pattern 3", "Pattern 4"])
    with Stub((fake_patterns, "clonePattern", positional_clone(2))):
        res = run("pattern.clone", pattern=2, session_fingerprint=SESSION,
                  expected_before={"pattern_count": 4, "name": "Pattern 2"})
        out = res.get("result", {})
        check("default names that shift behind the insertion point still verify", res["ok"] and out["verified"] is True
              and out["others_preserved"] is True and out["count_verified"] is True and out["after_count"] == 5, res)
        check("identical rows make the new index ambiguous (None) but the candidates include source+1",
              out["new_pattern_index"] is None and out["new_pattern_determinable"] is False
              and 3 in out["new_pattern_candidates"], out)
        check("the selection did not move", out["selection_changed"] is False
              and out["previous_current_pattern"] == 1 and out["after_current_pattern"] == 1, out)
    positional_project(["Pattern 1", "Bass", "Pattern 3", "Pattern 4"])
    with Stub((fake_patterns, "clonePattern", positional_clone(2, copy_name="Bass 2"))):
        out = run("pattern.clone", pattern=2)["result"]
        check("a named source gives a determinable index == source + 1", out["verified"] is True
              and out["new_pattern_index"] == 3 and out["new_pattern_name"] == "Bass 2"
              and out["new_pattern_determinable"] is True, out)
    positional_project(["Pattern 1", "Pattern 2", "Pattern 3", "Pattern 4"])
    with Stub((fake_patterns, "clonePattern", positional_clone(3, move_selection=True))):
        out = run("pattern.clone", pattern=3)["result"]
        check("selection_changed is True when FL moves the current pattern to the clone",
              out["selection_changed"] is True and out["previous_current_pattern"] == 1
              and out["after_current_pattern"] == 4 and out["verified"] is True, out)

    def renaming(index):
        positional_clone(index)(index)
        _state.PATTERNS[4].name = "Renamed"
    positional_project(["Pattern 1", "Bass", "Pattern 3", "Lead"])
    with Stub((fake_patterns, "clonePattern", renaming)):
        out = run("pattern.clone", pattern=1)["result"]
        check("a really named pattern that changed its name is others_preserved false",
              out["count_verified"] is True and out["others_preserved"] is False and out["verified"] is False, out)

    def relength(index):
        positional_clone(index)(index)
        _state.PATTERNS[4].length = 99
    positional_project(["Pattern 1", "Pattern 2", "Pattern 3", "Pattern 4"], lengths=[24, 32, 40, 48])
    with Stub((fake_patterns, "clonePattern", relength)):
        out = run("pattern.clone", pattern=1)["result"]
        check("a changed length elsewhere is others_preserved false",
              out["count_verified"] is True and out["others_preserved"] is False and out["verified"] is False, out)
    reset()


class Flag(object):
    def __init__(self, value=1, clears_after=1):
        self.value = value
        self.clears_after = clears_after
        self.reads = 0
        self.saves = []

    def get(self):
        if self.saves:
            self.reads += 1
            if self.clears_after is not None and self.reads >= self.clears_after:
                self.value = 0
        return self.value

    def transport(self, command, value, pmeflags=2, flags=0):
        self.saves.append((command, value, pmeflags, flags))
        return 8


def check_save():
    print("\n-- project.save --")
    flag = Flag()
    with Stub((fake_midi, "FPT_Save", 92), (fake_general, "getChangedFlag", flag.get),
              (fake_transport, "globalTransport", flag.transport)):
        res = run("project.save", confirm_overwrite=True, session_fingerprint=SESSION)
        out = res.get("result", {})
        check("a save dispatches FPT_Save once with the same call pattern as save_new_version",
              res["ok"] and flag.saves == [(92, 1, fake_midi.PME_System, fake_midi.GT_Global)], res)
        check("the unsaved flag going 1 to 0 verifies it", out["verified"] is True and out["project_saved"] is True
              and out["before_unsaved_changes"] == 1 and out["after_unsaved_changes"] == 0, out)
        check("the result states the overwrite and the detection limit", out["overwrites_project_file"] is True
              and out["untitled_project_detectable"] is False
              and out["verification_required"] == "host_file_stat_and_signature", out)
    flag = Flag(clears_after=None)
    with Stub((fake_midi, "FPT_Save", 92), (fake_general, "getChangedFlag", flag.get),
              (fake_transport, "globalTransport", flag.transport)):
        out = run("project.save", confirm_overwrite=True)["result"]
        check("a flag that never clears is verified false after the poll window", out["verified"] is False
              and out["project_saved"] is False and out["polled_ticks"] == bridge.SAVE_POLL_TICKS
              and out["after_unsaved_changes"] == 1, out)
    flag = Flag(clears_after=6)
    with Stub((fake_midi, "FPT_Save", 92), (fake_general, "getChangedFlag", flag.get),
              (fake_transport, "globalTransport", flag.transport)):
        out = run("project.save", confirm_overwrite=True)["result"]
        check("a slow save is polled until the flag clears", out["verified"] is True and out["polled_ticks"] == 6, out)

    class Exploding(Flag):
        def transport(self, command, value, pmeflags=2, flags=0):
            self.saves.append((command, value, pmeflags, flags))
            raise RuntimeError("boom")
    flag = Exploding()
    with Stub((fake_midi, "FPT_Save", 92), (fake_general, "getChangedFlag", flag.get),
              (fake_transport, "globalTransport", flag.transport)):
        res = run("project.save", confirm_overwrite=True)
        check("an exception once the native save was entered is outcome unknown and is not retried",
              not res["ok"] and "outcome unknown" in res["error"] and len(flag.saves) == 1, res)

    print("\n-- project.save refusals (nothing dispatched) --")
    flag = Flag()
    with Stub((fake_midi, "FPT_Save", 92), (fake_general, "getChangedFlag", flag.get),
              (fake_transport, "globalTransport", flag.transport)):
        cases = [
            ("no confirm_overwrite", {}, "confirm_overwrite=true"),
            ("confirm_overwrite false", {"confirm_overwrite": False}, "confirm_overwrite=true"),
            ("confirm_overwrite as text", {"confirm_overwrite": "true"}, "confirm_overwrite=true"),
            ("confirm_overwrite as 1", {"confirm_overwrite": 1}, "confirm_overwrite=true"),
            ("an unknown argument", {"confirm_overwrite": True, "path": "x.flp"}, "accepts only"),
            ("a stale session", {"confirm_overwrite": True, "session_fingerprint": "3" * 32}, "session precondition"),
        ]
        for label, args, text in cases:
            res = run("project.save", **args)
            check("%s is refused" % label, not res["ok"] and text in res["error"], res)
        _state.PLAYING = True
        try:
            res = run("project.save", confirm_overwrite=True)
        finally:
            _state.PLAYING = False
        check("a save while playing is refused", not res["ok"] and "Stop playback" in res["error"], res)
        check("no refusal dispatched anything", flag.saves == [])
    with Stub((fake_general, "getChangedFlag", lambda: 0), (fake_midi, "FPT_Save", 92),
              (fake_transport, "globalTransport", flag.transport)):
        res = run("project.save", confirm_overwrite=True)
        check("a project without unsaved changes is refused (the flag could not prove anything)", not res["ok"]
              and "no unsaved changes" in res["error"] and flag.saves == [], res)
    with Stub((fake_general, "getChangedFlag", lambda: None), (fake_midi, "FPT_Save", 92),
              (fake_transport, "globalTransport", flag.transport)):
        res = run("project.save", confirm_overwrite=True)
        check("an unreadable flag is refused", not res["ok"] and "did not report" in res["error"], res)
    with Stub((fake_general, "getChangedFlag", lambda: 1), (fake_transport, "globalTransport", flag.transport)):
        res = run("project.save", confirm_overwrite=True)
        check("a missing FPT_Save is refused", not res["ok"] and "FPT_Save" in res["error"] and flag.saves == [], res)
    with Stub((fake_general, "getChangedFlag", lambda: 1), (fake_midi, "FPT_Save", 92),
              (fake_general, "safeToEdit", lambda: False), (fake_transport, "globalTransport", flag.transport)):
        res = run("project.save", confirm_overwrite=True)
        check("a project that is not safely editable is refused", not res["ok"] and "not safely editable" in res["error"]
              and flag.saves == [], res)
    check("save_new_version is untouched and still refuses extra arguments",
          not run("project.save_new_version", session_fingerprint=SESSION, x=1)["ok"])


def check_displayed_group():
    print("\n-- displayed channel group: channel.select and creative.prepare_piano_roll --")
    import ui as fake_ui
    reset()
    count = len(_state.CHANNELS)
    calls = []

    def spy(name, real):
        def wrapper(*args, **kwargs):
            calls.append((name, args))
            return real(*args, **kwargs)
        return wrapper

    def stubs(mapping, with_index=True):
        items = [(fake_channels, "channelCount", lambda global_count=False: len(mapping)),
                 (fake_channels, "selectOneChannel", spy("selectOneChannel", fake_channels.selectOneChannel)),
                 (fake_patterns, "jumpToPattern", spy("jumpToPattern", fake_patterns.jumpToPattern)),
                 (fake_ui, "showWindow", spy("showWindow", fake_ui.showWindow)),
                 (fake_ui, "openEventEditor", spy("openEventEditor", lambda *a: None)),
                 (fake_channels, "getRecEventId", spy("getRecEventId", lambda index, g=False: int(index) * 1024)),
                 (fake_midi, "REC_Chan_PianoRoll", 2048), (fake_midi, "EE_PR", 77)]
        if with_index:
            items.append((fake_channels, "getChannelIndex", lambda position, *a: mapping[position]))
        return Stub(*items)

    select = dict(channel=1, index_scope="global", exclusive=True)
    prepare = dict(channel=1, pattern=1, index_scope="global", session_fingerprint=SESSION)

    # (a) channel in the displayed group: works, reports the check
    del calls[:]
    with stubs([0, 1, 2]):
        res = run("channel.select", **select)
    check("channel.select in the displayed group works and reports displayed_group_checked",
          res["ok"] and res["result"]["displayed_group_checked"] is True and res["result"]["after"] == [1]
          and ("selectOneChannel", (1, True)) in calls, res)
    del calls[:]
    with stubs([2, 1, 0]):
        res = run("creative.prepare_piano_roll", **prepare)
    check("prepare_piano_roll in the displayed group reports the group position",
          res["ok"] and res["result"]["displayed_group_checked"] is True
          and res["result"]["displayed_group_position"] == 1, res)

    # (b) channel outside the group: refused before any native call
    for cmd, args in (("channel.select", select), ("creative.prepare_piano_roll", prepare)):
        del calls[:]
        with stubs([0, 2]):
            res = run(cmd, **args)
        check("%s outside the displayed group is refused with no native call" % cmd,
              not res["ok"] and res["error"].startswith("CHANNEL_NOT_IN_DISPLAYED_GROUP:") and calls == [], (res, calls))

    # (c) mapping not readable or not trustworthy: check skipped, old behaviour
    def broken(position, *a):
        raise RuntimeError("mapping unreadable")

    cases = (("getChannelIndex missing", stubs([0, 1, 2], with_index=False)),
             ("getChannelIndex raises", Stub((fake_channels, "getChannelIndex", broken),
                                             (fake_channels, "channelCount", lambda g=False: 3))),
             ("mapping with duplicates", stubs([0, 0, 2])))
    for label, context in cases:
        with context:
            res = run("channel.select", **select)
            res2 = run("creative.prepare_piano_roll", **prepare)
        check("check skipped (%s): channel.select as before" % label,
              res["ok"] and res["result"]["displayed_group_checked"] is False, res)
        check("check skipped (%s): prepare_piano_roll as before" % label,
              res2["ok"] and res2["result"]["displayed_group_checked"] is False
              and res2["result"]["displayed_group_position"] is None, res2)

    # (d) getRecEventId takes the GLOBAL index even when the group position differs
    del calls[:]
    with stubs([3, 2, 1, 0][:count]):
        args = dict(prepare, channel=2)
        res = run("creative.prepare_piano_roll", **args)
    rec = [c for c in calls if c[0] == "getRecEventId"]
    check("prepare_piano_roll calls getRecEventId with the global index, not the group position",
          res["ok"] and res["result"]["displayed_group_position"] == 1 and rec == [("getRecEventId", (2, True))]
          and ("selectOneChannel", (2, True)) in calls, (res, calls))


def main():
    check_registration()
    check_clone()
    check_move()
    check_move_hardening()
    check_swing_read()
    check_swing()
    check_swing_hardening()
    check_main_swing()
    check_main_shuffle_reads()
    check_clone_positional()
    check_save()
    check_displayed_group()
    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
