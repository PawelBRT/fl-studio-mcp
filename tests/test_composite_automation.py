"""Tests for the automation.record composite (fl_studio.composite) and the writer rule behind it.

A fake FL (transport + mixer insert) under the real MidiBridge and GuardedWriter; no FL, no MIDI port, no sleeping.
"""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import threading
import unittest
from unittest import mock

from fl_studio import composite, registry, tools, write, write_rules
from test_write import SESSION, WriterCase

INSERT = 16
ARGS = {"target_kind": "mixer", "target_index": INSERT, "property": "volume",
        "values": [{"value_normalized": 0.5, "wait_s": 1.5}, {"value_normalized": 0.3, "wait_s": 2}]}
BEFORE = {"value": 0.8}


class FakeFL:
    """Transport and one mixer insert, behaving like the live run: record_value needs playing AND recording."""

    def __init__(self, client, precount=True, volume=0.8):
        self.client = client
        self.state = {"playing": 0, "recording": 0, "precount": int(precount), "safe_to_edit": 1,
                      "undo_history_count": 7, "song_pos": 0.0}
        self.volume, self.record_calls, self.lock_seen = volume, [], []
        self.proofs = {"control_value_verified": True, "capture_conditions_held": True}
        self.after_override = None      # make the bridge report another after_normalized
        self.volume_override = None     # make the independent read disagree
        self.on_record = None
        self.song_ticks = 1340
        client.reads["project.info"] = lambda args: self._seen(dict(self.state))
        client.reads["mixer.track"] = lambda args: self._seen({"volume": self.volume if self.volume_override is None
                                                               else self.volume_override, "pan": 0.0})
        client.writes["transport.set_precount"] = lambda a: self._set("precount", a["enabled"], "transport.set_precount")
        client.writes["transport.set_playing"] = lambda a: self._set("playing", a["playing"], "transport.set_playing")
        client.writes["transport.set_recording"] = lambda a: self._set("recording", a["recording"], "transport.set_recording")
        client.writes["transport.stop"] = self.stop
        client.writes["automation.record_value"] = self.record_value

    def _seen(self, value):
        self.lock_seen.append(write.mutation_held())
        return value

    def _set(self, key, flag, command):
        self.lock_seen.append(write.mutation_held())
        self.state[key] = int(flag)
        return {"command": command, "verified": True}

    def stop(self, args):
        self.lock_seen.append(write.mutation_held())
        self.state.update(playing=0, song_pos=0.0)
        return {"command": "transport.stop", "verified": True}

    def record_value(self, args):
        self.lock_seen.append(write.mutation_held())
        self.record_calls.append(args)
        if not (self.state["playing"] and self.state["recording"]):
            raise RuntimeError("automation capture requires active playback")  # the real handler's ValueError
        before, self.volume = self.volume, args["value_normalized"]
        self.song_ticks += 10
        result = {"command": "automation.record_value", "event_id": 1946165184, "requested_normalized": args["value_normalized"],
                  "before_normalized": before,
                  "after_normalized": self.volume if self.after_override is None else self.after_override,
                  **self.proofs, "song_position_before_ticks": self.song_ticks - 10,
                  "song_position_after_ticks": self.song_ticks, "automation_event_recorded": None,
                  "verified": False, "undo_point_created": True}
        self.state["undo_history_count"] += 1
        if self.on_record:
            self.on_record(self, len(self.record_calls))
        return result


class AutomationCase(WriterCase):
    def setUp(self):
        super().setUp()
        self.fl = FakeFL(self.client)
        self.sleeps = []

    def record(self, args=None, before=BEFORE, session=SESSION, writer=None):
        return composite.automation_record_call(ARGS if args is None else args, session, before, writer or self.writer,
                                                sleep=self.sleeps.append)

    def names(self, result):
        return [step["step"] for step in result["steps"]]


class TestHappyPath(AutomationCase):
    def test_two_values_in_the_proven_order(self):
        result = self.record()
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["outcome"], result["operation"]), ("applied", "fl.composite.automation.record"))
        self.assertEqual(self.names(result), ["precount off", "play", "record on", "record value 0", "record value 1",
                                              "record off", "stop", "precount restore"])
        self.assertEqual(self.sleeps, [1.5, 2])
        writes = {"transport.set_precount", "transport.set_playing", "transport.set_recording",
                  "automation.record_value", "transport.stop"}
        sent = [name for name, _ in self.client.calls if name in writes]
        self.assertEqual(sent, ["transport.set_precount", "transport.set_playing", "transport.set_recording",
                                "automation.record_value", "automation.record_value", "transport.set_recording",
                                "transport.stop", "transport.set_precount"])
        self.assertEqual([call["value_normalized"] for call in self.fl.record_calls], [0.5, 0.3])
        self.assertEqual(self.fl.record_calls[0]["expected_before"], 0.8)   # bare number, from the independent read
        self.assertEqual(self.fl.record_calls[1]["expected_before"], 0.5)   # the control value after value 0
        self.assertEqual(self.fl.record_calls[0]["target_kind"], "mixer")
        self.assertEqual(self.fl.state, {"playing": 0, "recording": 0, "precount": 1, "safe_to_edit": 1,
                                         "undo_history_count": 9, "song_pos": 0.0})
        self.assertIsNone(self.writer.latch())

    def test_receipt_content(self):
        result = self.record()
        first, second = result["recorded"]
        self.assertEqual((first["requested"], first["control_value"], first["control_verified"]), (0.5, 0.5, True))
        self.assertEqual((first["song_position_before_ticks"], first["song_position_after_ticks"]), (1340, 1350))
        self.assertEqual((second["song_position_before_ticks"], second["song_position_after_ticks"]), (1350, 1360))
        self.assertEqual((first["bridge_control_value_verified"], first["bridge_capture_conditions_held"]), (True, True))
        self.assertEqual(result["control"], {"target": "mixer insert 16 volume", "initial_value": 0.8, "final_value": 0.3})
        self.assertEqual(result["undo_history_count"], {"before": 7, "after": 9})
        self.assertEqual((result["verified"], result["control_verified"], result["automation_event_verified"],
                          result["verified_complete"]), (True, True, None, False))
        self.assertIn("events 223", result["automation_event_note"])
        self.assertIn("216", result["automation_event_note"])
        self.assertIn("2 recorded event(s)", result["project_now_contains"])
        self.assertFalse(result["restore"]["performed"])
        self.assertTrue(result["restore"]["requested"])
        self.assertIn("NOT written back", result["restore"]["note"])
        self.assertEqual(self.client.sent("mixer.set_volume"), [])   # nothing wrote the control back
        self.assertEqual({k: v["status"] for k, v in result["cleanup"].items()},
                         {"recording_off": "done", "stop": "done", "precount_restore": "done"})
        record_step = result["steps"][3]
        self.assertEqual((record_step["outcome"], record_step["verified"], record_step["ok"]), ("applied", None, True))
        self.assertTrue(record_step["bridge_verified_ignored"]["applies"])
        self.assertNotIn("latch_id", result)

    def test_the_raw_step_is_logged_with_the_documented_floor_and_the_set_aside_rule(self):
        self.record()
        raw = [line for line in self.log if line.get("command") == "automation.record_value"]
        self.assertEqual(len(raw), 2)
        self.assertTrue(all(line["evidence_floor"] == "documented" and line["bridge_verified"] is False
                            and line["outcome"] == "applied" and line["verified_complete"] is False for line in raw))
        self.assertEqual(raw[0]["postread"]["not_independently_checked"], ["automation_point"])

    def test_precount_already_off(self):
        self.fl.state["precount"] = 0
        result = self.record()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.names(result), ["play", "record on", "record value 0", "record value 1", "record off", "stop"])
        self.assertEqual(result["cleanup"]["precount_restore"]["status"], "skipped")
        self.assertEqual(self.client.sent("transport.set_precount"), [])
        self.assertEqual(self.fl.state["precount"], 0)

    def test_the_lock_is_held_for_every_read_and_write_and_busy_refuses(self):
        self.record()
        self.assertTrue(self.fl.lock_seen and all(self.fl.lock_seen))
        self.assertFalse(write.mutation_held())
        ready, release = threading.Event(), threading.Event()

        def hold():
            with self.writer.mutation():
                ready.set()
                release.wait(5)
        holder = threading.Thread(target=hold)
        holder.start()
        self.addCleanup(holder.join)
        self.addCleanup(release.set)
        ready.wait(5)
        fresh = FakeFL(self.client)
        with mock.patch.object(write, "MUTATION_WAIT_S", 0.3):
            busy = self.record()
        self.assertEqual((busy["ok"], busy["outcome"], busy["code"]), (False, "refused", "BUSY"))
        self.assertEqual(fresh.record_calls, [])


class TestFailuresAndCleanup(AutomationCase):
    def test_playback_ends_before_the_second_value(self):
        def ended(fl, count):
            if count == 1:
                fl.state["playing"] = 0     # the song ended; recording stays armed
        self.fl.on_record = ended
        result = self.record()
        self.assertEqual((result["ok"], result["outcome"], result["code"]), (False, "applied", "PLAYBACK_ENDED"))
        self.assertEqual(result["value_index"], 1)
        self.assertEqual(len(self.fl.record_calls), 1)            # the second value was never sent
        self.assertEqual(result["recorded_count"], 1)
        self.assertEqual({k: v["status"] for k, v in result["cleanup"].items()},
                         {"recording_off": "done", "stop": "skipped", "precount_restore": "done"})
        self.assertEqual((self.fl.state["recording"], self.fl.state["playing"], self.fl.state["precount"]), (0, 0, 1))
        self.assertIsNone(self.writer.latch())                    # a clean stop is no doubt

    def test_recording_dropped_before_the_first_value(self):
        def user_stops_recording(seconds):
            self.fl.state["recording"] = 0      # the owner switches recording off during the pause
        result = composite.automation_record_call(ARGS, SESSION, BEFORE, self.writer, sleep=user_stops_recording)
        self.assertEqual((result["code"], result["outcome"], result["value_index"]), ("RECORDING_OFF", "refused", 0))
        self.assertEqual(self.fl.record_calls, [])
        self.assertEqual({k: v["status"] for k, v in result["cleanup"].items()},
                         {"recording_off": "skipped", "stop": "done", "precount_restore": "done"})
        self.assertEqual((self.fl.state["playing"], self.fl.state["precount"]), (0, 1))   # stopped, precount restored

    def test_missing_proofs_latch_and_the_cleanup_is_pending(self):
        self.fl.proofs = {"control_value_verified": True, "capture_conditions_held": False}
        result = self.record()
        self.assertEqual((result["ok"], result["outcome"], result["code"]), (False, "unknown", "PROOFS_NOT_HELD"))
        latch = self.writer.latch()
        self.assertIsNotNone(latch)
        self.assertEqual(result["latch_id"], latch["latch_id"])
        self.assertEqual(len(self.fl.record_calls), 1)
        raw = result["steps"][3]
        self.assertEqual((raw["outcome"], raw["verified"], raw["ok"]), ("applied", False, False))
        self.assertFalse(raw["bridge_verified_ignored"]["applies"])
        self.assertEqual({k: v["status"] for k, v in result["cleanup"].items()},
                         {"recording_off": "pending_latch", "stop": "pending_latch", "precount_restore": "pending_latch"})
        self.assertFalse(result["cleanup_ok"])
        self.assertIn("fl_write_ack", result["cleanup_note"])
        self.assertEqual((self.fl.state["playing"], self.fl.state["recording"]), (1, 1))   # untouched, honestly reported
        self.assertEqual(self.record()["code"], "WRITES_LATCHED")  # and nothing more is sent
        self.assertEqual(len(self.fl.record_calls), 1)

    def test_proofs_absent_from_the_bridge_result_latch(self):
        self.fl.proofs = {}
        result = self.record()
        self.assertEqual(result["code"], "PROOFS_NOT_HELD")
        self.assertIsNotNone(self.writer.latch())

    def test_bridge_after_value_far_from_the_request_latches(self):
        self.fl.after_override = 0.9
        result = self.record()
        self.assertEqual(result["code"], "PROOFS_NOT_HELD")
        self.assertFalse(result["steps"][3]["bridge_verified_ignored"]["applies"])
        self.assertIsNotNone(self.writer.latch())

    def test_independent_read_disagrees_although_the_proofs_hold(self):
        self.fl.volume_override = None
        original = self.client.reads["mixer.track"]
        state = {"reads": 0}

        def track(args):
            state["reads"] += 1
            data = original(args)
            return {**data, "volume": 0.9} if state["reads"] >= 3 else data   # after the first raw write
        self.client.reads["mixer.track"] = track
        result = self.record()
        self.assertEqual((result["outcome"], result["code"]), ("unknown", "CONTROL_MISMATCH"))
        self.assertIsNotNone(self.writer.latch())
        self.assertFalse(result["recorded"][0]["control_verified"])
        self.assertEqual((result["verified"], len(self.fl.record_calls)), (False, 1))

    def test_a_bug_in_the_sequence_still_runs_the_cleanup(self):
        def boom(seconds):
            raise RuntimeError("sleep exploded")
        result = composite.automation_record_call(ARGS, SESSION, BEFORE, self.writer, sleep=boom)
        self.assertEqual((result["ok"], result["code"]), (False, "INTERNAL_ERROR"))
        self.assertIn("sleep exploded", result["message"])
        self.assertEqual({k: v["status"] for k, v in result["cleanup"].items()},
                         {"recording_off": "done", "stop": "done", "precount_restore": "done"})
        self.assertEqual((self.fl.state["playing"], self.fl.state["recording"], self.fl.state["precount"]), (0, 0, 1))

    def test_a_setup_failure_cleans_up_what_was_switched(self):
        self.client.writes["transport.set_recording"] = lambda a: {"command": "transport.set_recording", "verified": True}
        # recording never turns on: the writer's own read-after finds recording=0 and latches (verified false)
        result = self.record()
        self.assertEqual((result["ok"], result["code"]), (False, "SETUP_FAILED"))
        self.assertEqual(result["step"], "record on")
        self.assertEqual(self.fl.record_calls, [])
        self.assertEqual(result["cleanup"]["precount_restore"]["status"], "pending_latch")   # the latch blocks it

    def test_refusals_send_nothing(self):
        cases = [
            (dict(args={**ARGS, "values": []}), "INVALID_ARGUMENT"),
            (dict(args={**ARGS, "values": [{"value_normalized": 1.5}]}), "INVALID_ARGUMENT"),
            (dict(args={**ARGS, "values": [{"value_normalized": 0.5, "wait_s": 11}]}), "INVALID_ARGUMENT"),
            (dict(args={**ARGS, "values": [{"value_normalized": 0.5, "wait_s": 10}] * 7}), "INVALID_ARGUMENT"),
            (dict(args={**ARGS, "values": [{"value_normalized": 0.5, "x": 1}]}), "INVALID_ARGUMENT"),
            (dict(args={**ARGS, "target_kind": "channel"}), "INVALID_ARGUMENT"),
            (dict(args={**ARGS, "target_index": 0}), "INVALID_ARGUMENT"),
            (dict(args={**ARGS, "property": "mute"}), "INVALID_ARGUMENT"),
            (dict(args={**ARGS, "restore_initial": "yes"}), "INVALID_ARGUMENT"),
            (dict(args="x"), "INVALID_ARGUMENT"),
            (dict(before=None), "GUARD_MISSING"),
            (dict(before={"value": 0.8, "extra": 1}), "GUARD_MISSING"),
            (dict(before={"value": True}), "GUARD_MISSING"),
            (dict(session=None), "GUARD_MISSING"),
            (dict(before={"value": 0.5}), "STALE_EXPECTATION"),
            (dict(session="d" * 32), "SESSION_CHANGED"),
        ]
        for kwargs, code in cases:
            result = self.record(**kwargs)
            self.assertEqual((result["outcome"], result["code"]), ("refused", code), kwargs)
        self.assertEqual([n for n, _ in self.client.calls if n.startswith(("transport.", "automation."))], [])

    def test_state_preconditions(self):
        for key, value, code in (("playing", 1, "NOT_STOPPED"), ("recording", 1, "NOT_STOPPED"),
                                 ("safe_to_edit", 0, "NOT_SAFE_TO_EDIT"), ("safe_to_edit", None, "NOT_SAFE_TO_EDIT")):
            fl = FakeFL(self.client)
            fl.state[key] = value
            self.assertEqual(self.record()["code"], code, (key, value))
        self.assertEqual(self.client.sent("automation.record_value"), [])

    def test_a_standing_latch_refuses_everything(self):
        self.writer.latch_now({"operation": "x"}, "test")
        self.assertEqual(self.record()["code"], "WRITES_LATCHED")


class TestAllowanceStaysNarrow(AutomationCase):
    ARGS = {"target_kind": "mixer", "target_index": INSERT, "property": "volume", "value_normalized": 0.5}

    def test_the_raw_command_is_refused_without_the_allowance(self):
        self.fl.state.update(playing=1, recording=1)
        for call in (lambda: self.writer.write("automation.record_value", self.ARGS, SESSION, BEFORE),
                     lambda: tools.fl_set("automation.record_value", self.ARGS, SESSION, BEFORE, writer=self.writer)):
            receipt = call()
            self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "EVIDENCE_TOO_LOW"))
        self.assertEqual(self.fl.record_calls, [])

    def test_the_allowance_for_this_command_cannot_unlock_anything_else(self):
        self.assertEqual(write.DOCUMENTED_ALLOWED, frozenset({"channel.set_solo", "automation.record_value"}))
        for operation, args, before in (
                ("channel.trigger_note", {"channel": 0, "index_scope": "global", "note": 60, "velocity": 100},
                 {"channel_fingerprint": "00" * 32}),
                ("arrangement.add_markers", {"markers": [{"time_ticks": 0, "name": "m"}]}, None),
                ("channel.solo", {"channel": 0, "index_scope": "global", "soloed": True},
                 {"channel_fingerprint": "00" * 32, "soloed": False}),
                ("mixer.volume", {"track": 3, "value": 0.5}, {"value": 0.8})):
            receipt = self.writer.write(operation, args, SESSION, before, allow_documented_for="automation.record_value")
            self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "DOCUMENTED_NOT_ALLOWED"), operation)
        self.assertEqual(self.client.sent("channel.set_solo"), [])
        self.assertEqual(self.client.sent("channel.trigger_note"), [])
        # and the solo allowance does not unlock the automation command
        self.fl.state.update(playing=1, recording=1)
        receipt = self.writer.write("automation.record_value", self.ARGS, SESSION, BEFORE, allow_documented_for="channel.set_solo")
        self.assertEqual(receipt["code"], "DOCUMENTED_NOT_ALLOWED")
        self.assertEqual(self.fl.record_calls, [])

    def test_the_set_aside_rule_belongs_to_one_command_and_demands_its_proofs(self):
        rules = {op["command"]: op["rules"] for op in write_rules.load()}
        owners = [command for command, rule in rules.items() if "bridge_verified_ignored_when" in rule]
        self.assertEqual(owners, ["arrangement.add_markers", "automation.record_value"])
        markers = [row["key"] for row in rules["arrangement.add_markers"]["bridge_verified_ignored_when"]["requires"]]
        self.assertEqual(markers, ["names_verified"])
        self.assertEqual(rules["arrangement.add_markers"]["bridge_verified_ignored_when"]["unchecked"], ["time_ticks"])
        keys = [row["key"] for row in rules["automation.record_value"]["bridge_verified_ignored_when"]["requires"]]
        self.assertEqual(keys, ["control_value_verified", "capture_conditions_held", "after_normalized"])

    def test_a_bridge_false_without_a_rule_still_latches(self):
        self.client.writes["transport.set_playing"] = lambda a: {"command": "transport.set_playing", "verified": False}
        receipt = self.writer.write("transport.playing", {"playing": True}, SESSION, {"playing": False}, tool="fl_transport")
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
        self.assertIsNotNone(self.writer.latch())

    def test_the_registry_entry_and_the_tool_route(self):
        op = next(op for op in registry.operations() if op.name == "fl.composite.automation.record")
        self.assertEqual((op.tool, op.command, op.routes[0].evidence), ("fl_set", "automation.record", "native_test"))
        receipt = tools.fl_set("automation.record", ARGS, SESSION, BEFORE, writer=self.writer)
        self.assertEqual(receipt["operation"], "fl.composite.automation.record")
        self.assertTrue(receipt["ok"], receipt)


if __name__ == "__main__":
    unittest.main()
