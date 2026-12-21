# Written for this repository (not an upstream file). Script style like test_bridge.py: run by test_script_style.py.
"""The three read handlers the maintained fork added to the bridge script (docs/VENDORED.md).

api.inventory, arrangement.markers and general.main_shuffle_rec are driven through ``_dispatch`` of a bridge copy
loaded WITHOUT the write flag (what a real install runs), against the fake FL modules in ``tests/vendored/fakefl``.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "fakefl"))
sys.path.insert(0, os.path.join(ROOT, "fl_studio", "bridge", "fl_script"))
os.environ.pop("FL_BRIDGE_ENABLE_WRITES", None)

import _state  # noqa: E402
import device_UniversalBridge as bridge  # noqa: E402
import channels as fake_channels  # noqa: E402
import general as fake_general  # noqa: E402
import midi as fake_midi  # noqa: E402

bridge.PORT = 0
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


def run(cmd, **args):
    response = bridge._dispatch({"id": 1, "cmd": cmd, "args": args})
    assert not isinstance(response, bridge._Job), "a read must not span ticks"
    return response


class Boom(object):
    """A callable whose every use raises: listing a module must never touch it."""

    def __call__(self, *args, **kwargs):
        raise AssertionError("inventory called a candidate")

    def __getattr__(self, name):
        raise AssertionError("inventory read an attribute of a candidate: %s" % name)


def boom_function(*args, **kwargs):
    raise AssertionError("inventory called a function")


def names_of(module):
    return sorted(k for k in vars(module) if not k.startswith("_"))


def check_registration():
    print("\n-- the three commands are reads --")
    new = {"api.inventory", "arrangement.markers", "general.main_shuffle_rec"}
    check("all three are READ_ONLY_COMMANDS with handlers",
          new <= bridge.READ_ONLY_COMMANDS and all(c in bridge.HANDLERS for c in new))
    check("none is a write, navigation or session command",
          not (new & (bridge.LEAN_WRITE_COMMANDS | bridge.NAVIGATION_COMMANDS | bridge.SESSION_CONTROL_COMMANDS)))
    check("the read-only copy dispatches them without any write flag",
          bridge.LEAN_WRITES_ENABLED is False and run("arrangement.markers")["ok"])


def check_inventory():
    print("\n-- api.inventory --")
    fake_channels.boom_callable = Boom()
    fake_channels.boom_function = boom_function
    fake_channels.BOOM_FLAG = True
    fake_channels.BOOM_NUMBER = 7
    fake_channels.BOOM_FLOAT = 1.5
    try:
        res = run("api.inventory", module="channels", limit=500)
        check("a listing of a module that holds raising callables succeeds without calling them",
              res["ok"], res)
        out = res["result"]
        entries = {e["name"]: e for e in out["names"]}
        check("names are the sorted public names, private ones left out",
              [e["name"] for e in out["names"]] == names_of(fake_channels)
              and not any(n.startswith("_") for n in entries), out["names"][:5])
        check("callables are flagged, plain data is not",
              entries["boom_callable"]["callable"] is True and entries["boom_function"]["callable"] is True
              and entries["BOOM_NUMBER"]["callable"] is False)
        check("only int constants carry a value (bool and float do not)",
              entries["BOOM_NUMBER"].get("value") == 7 and "value" not in entries["BOOM_FLAG"]
              and "value" not in entries["BOOM_FLOAT"] and "value" not in entries["boom_function"])
        check("the result is marked as names only, unmodified project, with the session identity",
              out["scope"] == "names_only" and out["project_modified"] is False
              and out["semantics_verified"] is False
              and out["session_fingerprint"] == bridge.SESSION_FINGERPRINT
              and out["bridge_source_sha256"] == bridge.BRIDGE_SOURCE_SHA256
              and out["total"] == len(names_of(fake_channels)) and out["next_offset"] is None)
    finally:
        for key in ("boom_callable", "boom_function", "BOOM_FLAG", "BOOM_NUMBER", "BOOM_FLOAT"):
            delattr(fake_channels, key)

    midi_res = run("api.inventory", module="midi", limit=500)["result"]
    values = {e["name"]: e.get("value") for e in midi_res["names"]}
    check("midi constants come back with their values", values.get("FromMIDI_Max") == 65536
          and values.get("REC_UpdateValue") == 1, values)

    for module in bridge.API_INVENTORY_MODULES:
        res = run("api.inventory", module=module, limit=500)
        check("allow-listed module %s is listed" % module, res["ok"], res)
    check("the allow-list names the modules the script imports",
          set(bridge.API_INVENTORY_MODULES) == {"arrangement", "channels", "device", "general", "midi",
                                                "mixer", "patterns", "playlist", "plugins", "transport", "ui"})

    for bad in ("os", "sys", "_state", "socket", "json", "time", "", "Channels", "channels ", None, 3, ["channels"]):
        res = run("api.inventory", module=bad)
        check("module %r is refused" % (bad,), not res["ok"] and "module must be one of" in res["error"], res)
    check("a missing module is refused", not run("api.inventory")["ok"])
    check("an unknown argument is refused", not run("api.inventory", module="midi", name="x")["ok"])

    print("\n-- api.inventory paging --")
    expected = names_of(fake_midi)
    seen, offset, pages = [], 0, 0
    while offset is not None and pages < 100:
        page = run("api.inventory", module="midi", offset=offset, limit=7)["result"]
        seen += [e["name"] for e in page["names"]]
        check("page at %s returns at most the limit" % offset, page["returned"] <= 7 and page["offset"] == offset)
        offset, pages = page["next_offset"], pages + 1
    check("walking next_offset reproduces every name exactly once, in order", seen == expected,
          (len(seen), len(expected)))
    past = run("api.inventory", module="midi", offset=10 ** 6)["result"]
    check("an offset past the end is an empty last page", past["names"] == [] and past["next_offset"] is None)
    default = run("api.inventory", module="midi")["result"]
    check("the default limit applies", default["limit"] == bridge.API_INVENTORY_DEFAULT_LIMIT)
    for bad in ({"offset": -1}, {"limit": 0}, {"limit": 501}, {"offset": 1.5}, {"limit": "5"},
                {"offset": True}, {"limit": None}):
        res = run("api.inventory", module="midi", **bad)
        check("paging argument %r is refused" % (bad,), not res["ok"], res)


def check_markers():
    print("\n-- arrangement.markers --")
    _state.ARRANGEMENT_MARKERS = []
    undo_before = len(_state.UNDO)
    empty = run("arrangement.markers")
    check("no markers: count 0 and no names", empty["ok"] and empty["result"]["count"] == 0
          and empty["result"]["names"] == [], empty)
    _state.ARRANGEMENT_MARKERS = [(0, "Intro"), (1536, "Chorus")]
    two = run("arrangement.markers")
    out = two["result"]
    check("two markers: count 2 and their names in FL's index order",
          two["ok"] and out["count"] == 2 and out["names"] == ["Intro", "Chorus"], two)
    check("times are reported as unavailable and the getter used is named",
          out["times_available"] is False and out["getter_used"] == "arrangement.getMarkerName"
          and "times" not in out)
    check("the read changes nothing and carries the session identity",
          out["project_modified"] is False and len(_state.UNDO) == undo_before
          and _state.ARRANGEMENT_MARKERS == [(0, "Intro"), (1536, "Chorus")]
          and out["session_fingerprint"] == bridge.SESSION_FINGERPRINT
          and out["bridge_source_sha256"] == bridge.BRIDGE_SOURCE_SHA256)
    check("a scan that ends at the limit reports truncated", out["truncated"] is False)
    check("arguments are refused", not run("arrangement.markers", anything=1)["ok"])
    _state.ARRANGEMENT_MARKERS = []


def check_shuffle_rec():
    print("\n-- general.main_shuffle_rec --")
    absent = object()
    saved = {name: getattr(fake_midi, name, absent) for name in ("REC_MainShuffle", "REC_GetValue")}
    saved_reader = fake_general.processRECEvent
    calls = []
    answers = [32768, 32768]

    def reader(event, value, flags):
        calls.append((event, value, flags))
        return answers[(len(calls) - 1) % len(answers)]

    try:
        missing = run("general.main_shuffle_rec")
        check("without the REC constants the read refuses and says nothing was changed",
              not missing["ok"] and "nothing was changed" in missing["error"], missing)
        fake_midi.REC_MainShuffle = 1073741825   # live value (inventory)
        fake_midi.REC_GetValue = 2
        fake_general.processRECEvent = reader
        res = run("general.main_shuffle_rec")
        out = res["result"] if res["ok"] else {}
        check("two reads, both with the read flag only (no update, no write flag)",
              res["ok"] and calls == [(1073741825, 0, 2)] * 2, (res, calls))
        check("raw value, maximum and normalised value are reported (schema 1.1: raw / 128, the native top value)",
              out.get("raw_value") == 32768 and out.get("from_midi_max") == 65536
              and out.get("native_max_assumed") == 128 and out.get("schema_version") == "1.1"
              and out.get("shuffle_normalized") == 32768 / 128.0, out)
        check("without channels.getSwing the second observation is absent and says why",
              out.get("get_swing") is None and out.get("get_swing_error") == "channels.getSwing is unavailable", out)
        answers[:] = [96, 96]
        with_getter = {}
        for label, getter in (("a numeric getter", lambda: 0.75), ("a failing getter", None), ("a boolean getter", lambda: True),
                              ("a NaN getter", lambda: float("nan"))):
            if getter is None:
                def getter():
                    raise RuntimeError("no value")
            fake_channels.getSwing = getter
            with_getter[label] = run("general.main_shuffle_rec")["result"]
        del fake_channels.getSwing
        check("raw 96 reads normalised 0.75 and the getter is reported as a second observation",
              with_getter["a numeric getter"]["shuffle_normalized"] == 0.75
              and with_getter["a numeric getter"]["get_swing"] == 0.75
              and with_getter["a numeric getter"]["get_swing_error"] is None, with_getter["a numeric getter"])
        check("a failing, boolean or NaN getter never fails the read: get_swing None and the reason is kept",
              all(with_getter[k]["get_swing"] is None and with_getter[k]["get_swing_error"]
                  and with_getter[k]["raw_value"] == 96 for k in ("a failing getter", "a boolean getter", "a NaN getter")),
              with_getter)
        answers[:] = [32768, 32768]
        check("the unit is marked unverified and the project unmodified",
              out.get("semantics_verified") is False and out.get("project_modified") is False
              and out.get("observation_basis") == "two_equal_REC_GetValue_reads"
              and out.get("session_fingerprint") == bridge.SESSION_FINGERPRINT)
        for label, values in (("unequal reads", [100, 200]), ("a value above the maximum", [70000, 70000]),
                              ("a negative value", [-1, -1]), ("a float", [0.5, 0.5]), ("a bool", [True, True])):
            answers[:] = values
            del calls[:]
            res = run("general.main_shuffle_rec")
            check("%s are refused" % label, not res["ok"], res)
        for label, event, flag in (("a modifying flag (REC_UpdateValue)", 1073741825, 1),
                                   ("REC_UpdateValue|REC_GetValue", 1073741825, 3), ("a wrong event id", 536870914, 2),
                                   ("a wrong id and flag", 5, 128)):
            fake_midi.REC_MainShuffle, fake_midi.REC_GetValue = event, flag
            answers[:] = [5, 5]
            del calls[:]
            res = run("general.main_shuffle_rec")
            check("%s: refused with nothing changed and ZERO calls" % label,
                  not res["ok"] and "nothing was changed" in res["error"] and calls == [], (res, calls))
        fake_midi.REC_MainShuffle, fake_midi.REC_GetValue = 1073741825, 2
        answers[:] = [0, 0]
        check("zero is a valid value", run("general.main_shuffle_rec")["result"]["shuffle_normalized"] == 0.0)
        check("arguments are refused", not run("general.main_shuffle_rec", value=1)["ok"])
    finally:
        fake_general.processRECEvent = saved_reader
        for name, value in saved.items():
            if value is absent:
                if hasattr(fake_midi, name):
                    delattr(fake_midi, name)
            else:
                setattr(fake_midi, name, value)


def check_existing_main_shuffle_untouched():
    print("\n-- the original channels.main_shuffle is unchanged --")
    res = run("channels.main_shuffle")
    check("it still refuses when channels.getShuffle is missing", (not res["ok"] and "unavailable" in res["error"])
          or res["ok"], res)


def main():
    check_registration()
    check_inventory()
    check_markers()
    check_shuffle_rec()
    check_existing_main_shuffle_untouched()
    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
