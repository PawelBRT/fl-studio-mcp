"""Effect-slot on/off and mix level, and step parameters: bridge handlers against the fake FL API (with working
setters patched in), and the host writer against a fake bridge. No MIDI port, no FL."""
import _paths  # noqa: F401
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

from fl_studio import write, write_rules
from test_midi_provider import BRIDGE_SOURCE, SESSION, FakeClient, make_bridge

FAKEFL = Path(__file__).resolve().parent / "vendored" / "fakefl"
NAMES = [path.stem for path in FAKEFL.glob("*.py")]


def load_bridge():
    """A private copy of the script with writes on and its own fake FL modules (sys.modules is restored)."""
    saved_modules = {name: sys.modules.pop(name) for name in NAMES if name in sys.modules}
    saved_env = dict(os.environ)
    os.environ["FL_BRIDGE_ENABLE_WRITES"] = "1"
    sys.path.insert(0, str(FAKEFL))
    try:
        spec = importlib.util.spec_from_file_location("bridge_slot_step", BRIDGE_SOURCE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        state = sys.modules["_state"]
    finally:
        sys.path.remove(str(FAKEFL))
        os.environ.clear()
        os.environ.update(saved_env)
        for name in NAMES:
            sys.modules.pop(name, None)
        sys.modules.update(saved_modules)
    return module, state


def dispatch(module, cmd, args):
    response = module._dispatch({"id": 1, "cmd": cmd, "args": args})
    if not isinstance(response, module._Job):
        return response
    while True:
        try:
            module._idle_tick += 1
            next(response.gen)
        except StopIteration as stopped:
            return {"ok": True, "result": stopped.value}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "mixer_outcome": getattr(exc, "mixer_outcome", None)}


class SlotCase(unittest.TestCase):
    def setUp(self):
        self.bridge, self.state = load_bridge()
        self.state.reset()
        mixer = self.bridge.mixer
        self.calls = []

        def set_enabled(track, slot, value):
            self.calls.append(("enabled", value))
            self.state.TRACKS[track].slot_enabled[slot] = value

        def set_mix(track, slot, level):
            self.calls.append(("mix", level))
            self.state.TRACKS[track].slot_mix[slot] = level

        self.defective = (mixer.setPluginMuteState, mixer.setPluginMixLevel)
        mixer.setPluginMuteState, mixer.setPluginMixLevel = set_enabled, set_mix

    def rows(self):
        return dispatch(self.bridge, "mixer.track", {"track": 3})["result"]

    def args(self, value, current, **extra):
        track = self.rows()
        row = next(item for item in track["plugins"] if item["slot"] == 1)
        args = dict(track=3, slot=1, session_fingerprint=self.bridge.SESSION_FINGERPRINT, expected_before={
            "value": current, "target_fingerprint": row["target_fingerprint"],
            "mixer_target": {"track_index": 3, "name": track["name"], "color_rgba": track["color"] & 0xFFFFFFFF}})
        args.update(value)
        args.update(extra)
        return args

    def refused(self, cmd, args):
        response = dispatch(self.bridge, cmd, args)
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["mixer_outcome"]["outcome"], "not_executed", response)
        self.assertEqual((self.calls, self.state.UNDO), ([], []))
        return response["error"]

    def test_off_and_on_again_with_read_back_and_undo(self):
        for wanted in (False, True):
            result = dispatch(self.bridge, "mixer.set_slot_enabled",
                              self.args({"enabled": wanted}, not wanted))["result"]
            self.assertEqual((result["verified"], result["after"], result["mixer_plan_precondition_applied"]),
                             (True, wanted, True))
            self.assertIs(next(r for r in self.rows()["plugins"] if r["slot"] == 1)["enabled"], wanted)
        self.assertEqual(len(self.state.UNDO), 2)

    def test_mix_level(self):
        result = dispatch(self.bridge, "mixer.set_slot_mix", self.args({"value": 0.25}, 1.0))["result"]
        self.assertEqual((result["verified"], result["before"], result["after"]), (True, 1.0, 0.25))

    def test_refusals_happen_before_any_change(self):
        cmd = "mixer.set_slot_enabled"
        good = self.args({"enabled": False}, True)
        self.assertIn("empty", self.refused(cmd, dict(good, slot=2)))
        before = good["expected_before"]
        self.assertIn("another plug-in", self.refused(cmd, dict(good, expected_before=dict(
            before, target_fingerprint="0" * 64))))
        self.assertIn("precondition", self.refused(cmd, dict(good, expected_before=dict(before, value=False))))
        for key in ("value", "mixer_target", "target_fingerprint"):
            self.refused(cmd, dict(good, expected_before={k: v for k, v in before.items() if k != key}))
        self.refused(cmd, {k: v for k, v in good.items() if k != "expected_before"})
        self.refused(cmd, dict(good, enabled=1))
        self.refused(cmd, dict(good, track=0))
        self.refused("mixer.set_slot_mix", self.args({"value": 1.5}, 1.0))

    def test_an_external_change_is_not_overwritten_by_a_second_set(self):
        for cmd, args, attr, name, other in (
                ("mixer.set_slot_mix", self.args({"value": 0.25}, 1.0), "slot_mix", "setPluginMixLevel", 0.7),
                ("mixer.set_slot_enabled", self.args({"enabled": False}, True), "slot_enabled",
                 "setPluginMuteState", True)):
            setter = getattr(self.bridge.mixer, name)

            def then_changed(track, slot, value, setter=setter, attr=attr, other=other):
                setter(track, slot, value)
                getattr(self.state.TRACKS[track], attr)[slot] = other   # someone else, right after the write

            setattr(self.bridge.mixer, name, then_changed)
            del self.calls[:]
            result = dispatch(self.bridge, cmd, args)["result"]
            self.assertEqual((result["verified"], result["after"], len(self.calls)), (False, other, 1))

    def test_a_setter_that_does_nothing_is_reported_unverified(self):
        """The vendored fake keeps the behaviour upstream reported for real FL: mute is one way, mix is ignored."""
        self.bridge.mixer.setPluginMuteState, self.bridge.mixer.setPluginMixLevel = self.defective
        result = dispatch(self.bridge, "mixer.set_slot_mix", self.args({"value": 0.5}, 1.0))["result"]
        self.assertFalse(result["verified"])
        self.assertTrue(dispatch(self.bridge, "mixer.set_slot_enabled", self.args({"enabled": False}, True))["result"]["verified"])
        result = dispatch(self.bridge, "mixer.set_slot_enabled", self.args({"enabled": True}, False))["result"]
        self.assertEqual((result["verified"], result["after"]), (False, False))


class StepCase(unittest.TestCase):
    def setUp(self):
        self.bridge, self.state = load_bridge()
        self.state.reset()
        self.grid, self.params, self.calls = {0}, {}, []
        channels = self.bridge.channels
        defaults = {0: 60, 1: 100, 2: 64, 3: 120, 4: 64, 5: 128, 6: 128, 7: 0}
        channels.getGridBit = lambda channel, step, use_global=False: int(step in self.grid)
        channels.getCurrentStepParam = lambda channel, step, param, use_global=False: self.params.get(
            (channel, step, param), defaults[param])

        def set_param(channel, pattern, step, param, value, use_global=False):
            self.calls.append((channel, pattern, step, param, value, use_global))
            self.params[(channel, step, param)] = value

        channels.setStepParameterByIndex = set_param
        self.target = {"pattern": self.state.CURRENT_PATTERN, "channel": 0, "index_scope": "global", "step_index": 0}

    def get(self):
        return dispatch(self.bridge, "sequencer.step_get", dict(self.target))["result"]

    def set(self, **changes):
        args = dict(self.target, param="velocity", value=80, expected_digest=self.get()["digest"],
                    session_fingerprint=self.bridge.SESSION_FINGERPRINT)
        args.update(changes)
        return dispatch(self.bridge, "sequencer.step_set", args)

    def test_read_write_and_read_back(self):
        self.assertEqual(self.get()["params"]["velocity"], 100)
        result = self.set()["result"]
        self.assertEqual((result["verified"], result["before"]["params"]["velocity"], result["after"]["params"]["velocity"]),
                         (True, 100, 80))
        self.assertEqual(self.calls, [(0, self.target["pattern"], 0, 1, 80, True)])
        self.assertEqual(len(self.state.UNDO), 1)
        self.assertTrue(self.set(param="fine_pitch", value=240)["result"]["verified"])
        self.assertTrue(self.set(param="mod_x", value=255)["result"]["verified"])
        self.assertFalse(self.set(param="mod_y", value=256)["ok"])

    def test_another_channel_at_the_index_is_not_verified(self):
        names = ["Lead"]
        self.bridge.channels.getChannelName = lambda channel, use_global=False: names[0]
        setter = self.bridge.channels.setStepParameterByIndex

        def set_then_replace(*args):
            setter(*args)
            names[0] = "Other"

        self.bridge.channels.setStepParameterByIndex = set_then_replace
        result = self.set()["result"]
        self.assertEqual((result["verified"], result["after"]["params"]["velocity"]), (False, 80))

    def test_independent_verification_compares_the_channel(self):
        rule = write_rules._read(write_rules.RULES_FILE)["operations"]["sequencer.step_set"]["verify"]
        self.assertTrue(rule["baseline"])
        read = {"channel_fingerprint": "a" * 64, "enabled": True, "params": {"velocity": 80}}
        args = dict(HostWriterCase.ARGS)
        for after, ok in (("a" * 64, True), ("b" * 64, False)):
            checks = write.run_checks(rule, dict(read, channel_fingerprint=after), args, None, read)
            self.assertEqual(all(row["ok"] for row in checks), ok, checks)

    def test_refusals_happen_before_any_change(self):
        for changes in ({"expected_digest": "0" * 64}, {"param": "shift"}, {"value": 128}, {"value": -1},
                        {"value": True}, {"step_index": 999}, {"pattern": self.target["pattern"] + 1},
                        {"session_fingerprint": "0" * 32}, {"expected_before": {}}):
            self.assertFalse(self.set(**changes)["ok"], changes)
        self.target["step_index"] = 1   # this step is off
        response = self.set()
        self.assertIn("the step is off", response["error"])
        self.assertEqual((self.calls, self.state.UNDO), ([], []))

    def test_host_ranges_equal_the_script(self):
        self.assertEqual(write.STEP_PARAM_RANGES,
                         {name: (low, high) for name, (_, low, high) in self.bridge.STEP_PARAMS.items()})


class HostWriterCase(unittest.TestCase):
    """The writer: slot_enabled refused through MCP while documented, local range and stale checks send nothing."""

    ARGS = {"pattern": 1, "channel": 0, "index_scope": "global", "step_index": 0, "param": "velocity", "value": 80,
            "expected_digest": "d"}

    def write(self, operation, args, read=None, **kwargs):
        client = FakeClient({"ping": {"pong": True, "session_fingerprint": SESSION, "verified_writes_enabled": True,
                                      "bridge_source_sha256": write_rules.source_sha256()}, **(read or {})},
                            peer=(SESSION, write_rules.source_sha256()))
        bridge = make_bridge(client)[0]
        with tempfile.TemporaryDirectory() as raw:
            writer = write.GuardedWriter(bridge, workspace=Path(raw), predicates={
                "fl_running": lambda: True, "bridge_importable": lambda: True})
            receipt = writer.write(operation, args, SESSION, kwargs.pop("before", None), **kwargs)
        return receipt, [name for name, _ in client.calls]

    def test_not_selectable_before_a_live_trial(self):
        receipt, calls = self.write("mixer.slot_enabled", {"track": 3, "slot": 1, "enabled": True})
        self.assertEqual((receipt["code"], calls), ("EVIDENCE_TOO_LOW", []))

    def test_range_and_off_step_send_nothing(self):
        receipt, calls = self.write("sequencer.step_set", dict(self.ARGS, value=200), min_evidence="documented")
        self.assertEqual((receipt["code"], calls), ("INVALID_ARGUMENT", []))
        receipt, calls = self.write("sequencer.step_set", self.ARGS, min_evidence="documented",
                                    read={"sequencer.step_get": {"digest": "d", "enabled": False}})
        self.assertEqual(receipt["code"], "STALE_EXPECTATION", receipt)
        self.assertNotIn("sequencer.step_set", calls)

    def test_empty_slot_sends_nothing(self):
        before = {"value": True, "target_fingerprint": "a" * 64,
                  "mixer_target": {"track_index": 3, "name": "n", "color_rgba": 0}}
        receipt, calls = self.write("mixer.slot_enabled", {"track": 3, "slot": 2, "enabled": False}, before=before,
                                    min_evidence="documented", read={"mixer.track": {"plugins": []}})
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "PREREAD_FAILED"), receipt)
        self.assertNotIn("mixer.set_slot_enabled", calls)


if __name__ == "__main__":
    unittest.main()
