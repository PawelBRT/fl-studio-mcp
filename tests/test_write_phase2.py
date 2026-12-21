"""Host side of fork phase 2: pattern.clone, pattern.move, channel.swing, project.save (+ fl_save_project), the
creative.prepare_piano_roll navigation and the independent post-read of arrangement.add_markers.

Fake bridge only. These operations are registered at evidence ``documented`` (not selectable through MCP until a live
run), so every call here lowers the evidence floor the way the in-process live trial does (``min_evidence``); the
default floor is checked separately.
"""
import _paths  # noqa: F401
import inspect
import json
import os
import unittest
from unittest import mock

from fl_studio import project_save, registry, session_binding, tools, write, write_rules
from fl_studio.providers import midi
from test_write import LIVE, SESSION, BridgeError, Client, WriterCase, seq

FINGERPRINT = "b" * 64
FLOOR = "documented"
GOOD_PROOF = {"ok": True, "rows": {"one_fl_process": True, "window_title_names_file": True}, "pid": 4242}


def rows(*names, colors=None):
    return {"patterns": [{"pattern": i, "name": n, "color": (colors or {}).get(i, 1), "length": 16}
                         for i, n in enumerate(names, 1)], "pattern_count": len(names)}


class TestPhase2Registration(unittest.TestCase):
    def test_not_selectable_without_live_proof(self):
        by_name = {op.name: op for op in registry.operations()}
        for name in ("project.save",):
            op = by_name["fl.write." + name]
            self.assertEqual(op.routes[0].evidence, "documented", name)
            with self.assertRaises(registry.NoRoute):
                registry.select_route(op.name, min_evidence=write.EVIDENCE_FLOOR, predicates=LIVE)
            registry.select_route(op.name, min_evidence="documented", predicates=LIVE)
        # proven live on 15.11.2026 (live_trial6): selectable at the default floor, verified only partially
        # pattern.move, channel.swing, general.main_swing, channel.trigger_note: acceptance run 16.11.2026
        for name in ("pattern.clone", "arrangement.add_markers", "creative.prepare_piano_roll", "pattern.move",
                     "channel.swing", "general.main_swing", "channel.trigger_note"):
            self.assertEqual(by_name["fl.write." + name].routes[0].evidence, "native_test", name)
            registry.select_route("fl.write." + name, min_evidence=write.EVIDENCE_FLOOR, predicates=LIVE)

    def test_tool_assignment(self):
        by_name = {op.command: op for op in registry.operations() if op.name.startswith(write_rules.PREFIX)}
        self.assertEqual({c: by_name[c].tool for c in ("pattern.clone", "pattern.move", "creative.prepare_piano_roll",
                                                       "channel.swing", "general.main_shuffle_set", "project.save")},
                         {"pattern.clone": "fl_patterns", "pattern.move": "fl_patterns",
                          "creative.prepare_piano_roll": "fl_patterns", "channel.swing": "fl_set",
                          "general.main_shuffle_set": "fl_set", "project.save": "fl_save_project"})
        # the operation name differs from the command-derived one (rules entry "short")
        self.assertEqual(by_name["general.main_shuffle_set"].name, "fl.write.general.main_swing")

    def test_no_mcp_tool_passes_min_evidence_and_the_new_tool_is_registered(self):
        self.assertFalse({"min_evidence", "allow_documented_for"} & set(inspect.signature(tools.fl_save_project).parameters))
        self.assertIn("min_evidence", inspect.signature(project_save.save_project).parameters)


class TestDefaultFloor(WriterCase):
    def test_the_default_floor_refuses_them_and_sends_nothing(self):
        for operation, args, before in (
                                        ("project.save", {"confirm_overwrite": True}, None),):
            with self.subTest(operation=operation):
                receipt = self.writer.write(operation, args, SESSION, before)
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "EVIDENCE_TOO_LOW"))
        self.assertEqual([c for c in self.client.calls if c[0] != "ping"], [])


class TestClone(WriterCase):
    def clone(self, reads, before=None, **extra):
        self.client.reads["patterns.list"] = seq(*reads)
        self.client.writes["pattern.clone"] = lambda a: {"command": "pattern.clone", "verified": True}
        return self.writer.write("pattern.clone", {"pattern": 2}, SESSION,
                                 before or {"pattern_count": 3, "name": "b"}, min_evidence=FLOOR, **extra)

    def test_applied_and_verified_by_the_independent_count(self):
        receipt = self.clone([rows("a", "b", "c"), rows("a", "b", "b2", "c")])
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["ok"]), ("applied", True, True))
        self.assertIs(receipt["verified_complete"], False)
        self.assertEqual(receipt["postread"]["not_independently_checked"], ["clone content"])
        self.assertIn("clone content", receipt["summary"])
        sent = self.client.sent("pattern.clone")[0]
        self.assertEqual((sent["pattern"], sent["session_fingerprint"], sent["expected_before"]),
                         (2, SESSION, {"pattern_count": 3, "name": "b"}))
        self.assertEqual([c["expected"] for c in receipt["postread"]["checks"]], [4])

    def test_a_count_that_did_not_grow_is_verified_false_and_latches(self):
        receipt = self.clone([rows("a", "b", "c"), rows("a", "b", "c")])
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["ok"]), ("applied", False, False))
        self.assertIsNotNone(self.latch_file.exists() and receipt["latch_id"])
        again = self.writer.write("pattern.clone", {"pattern": 1}, SESSION, {"pattern_count": 3, "name": "a"},
                                  min_evidence=FLOOR)
        self.assertEqual(again["code"], "WRITES_LATCHED")

    def test_two_new_patterns_are_verified_false(self):
        receipt = self.clone([rows("a", "b", "c"), rows("a", "b", "b2", "b3", "c")])
        self.assertEqual(receipt["verified"], False)

    def test_stale_count_or_name_is_refused_before_the_send(self):
        for before in ({"pattern_count": 9, "name": "b"}, {"pattern_count": 3, "name": "zzz"}):
            with self.subTest(before=before):
                receipt = self.clone([rows("a", "b", "c"), rows("a", "b", "b2", "c")], before=before)
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "STALE_EXPECTATION"))
                self.assertEqual(self.client.sent("pattern.clone"), [])
        self.assertFalse(self.latch_file.exists())

    def test_guards_are_mandatory(self):
        for before, code in ((None, "GUARD_MISSING"), ({}, "GUARD_MISSING"), ({"pattern_count": 3}, "GUARD_MISSING"),
                             ({"name": "b"}, "GUARD_MISSING"), ({"pattern_count": "3", "name": "b"}, "GUARD_INVALID"),
                             ({"pattern_count": 3, "name": "b", "x": 1}, "GUARD_INVALID")):
            with self.subTest(before=before):
                receipt = self.writer.write("pattern.clone", {"pattern": 2}, SESSION, before, min_evidence=FLOOR)
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", code))
        for args in ({}, {"pattern": 0}, {"pattern": True}, {"pattern": 2, "x": 1}):
            receipt = self.writer.write("pattern.clone", args, SESSION, {"pattern_count": 3, "name": "b"},
                                        min_evidence=FLOOR)
            self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "INVALID_ARGUMENT"))
        self.assertEqual(self.client.sent("pattern.clone"), [])

    def test_a_handler_rejection_is_unknown_and_latches(self):
        from test_write import BridgeError
        self.client.reads["patterns.list"] = seq(rows("a", "b", "c"))
        self.client.writes["pattern.clone"] = BridgeError("ValueError: pattern 2 does not exist; nothing was changed")
        receipt = self.writer.write("pattern.clone", {"pattern": 2}, SESSION, {"pattern_count": 3, "name": "b"},
                                    min_evidence=FLOOR)
        self.assertEqual(receipt["outcome"], "unknown")
        self.assertIsNotNone(receipt["latch_id"])

    def test_through_the_tool(self):
        self.client.reads["patterns.list"] = seq(rows("a", "b", "c"), rows("a", "b", "b2", "c"))
        self.client.writes["pattern.clone"] = lambda a: {"command": "pattern.clone", "verified": True}
        receipt = tools.fl_patterns("pattern.clone", {"pattern": 2}, SESSION, {"pattern_count": 3, "name": "b"},
                                    writer=self.writer)
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["verified_complete"]),
                         ("applied", True, False))   # native_test since 15.11: selectable at the default floor
        refused = tools.fl_patterns("pattern.move", {"pattern": 1, "direction": 1}, SESSION,
                                    {"pattern_count": 3, "name": "a"}, writer=self.writer)
        self.assertNotEqual(refused["code"], "EVIDENCE_TOO_LOW")   # promoted 16.11.2026: selectable (here: stale guard)


class TestMove(WriterCase):
    def move(self, before_rows, after_rows, args=None):
        # reads: the pre-check, the baseline, the post-read
        self.client.reads["patterns.list"] = seq(before_rows, before_rows, after_rows)
        self.client.writes["pattern.move"] = lambda a: {"command": "pattern.move", "verified": True}
        args = args or {"pattern": 3, "direction": -1}
        name = before_rows["patterns"][args["pattern"] - 1]["name"]   # the source pattern's own name, so no stale refusal
        return self.writer.write("pattern.move", args, SESSION, {"pattern_count": 3, "name": name}, min_evidence=FLOOR)

    def test_the_expected_permutation_is_verified_against_the_baseline(self):
        # one step: pattern 3 takes the previous number, so the rows 2 and 3 swap
        receipt = self.move(rows("a", "b", "c"), rows("a", "c", "b"))
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["verified_complete"]), ("applied", True, True))
        self.assertEqual(receipt["baseline_read"], {"read": "patterns.list", "taken": True})
        self.assertEqual([c for c in self.client.calls if c[0] == "patterns.list"].__len__(), 3)

    def test_the_wrong_order_or_no_move_is_verified_false(self):
        for after in (rows("a", "b", "c"), rows("c", "a", "b"), rows("b", "c", "a")):
            with self.subTest(after=[r["name"] for r in after["patterns"]]):
                self.setUp()
                receipt = self.move(rows("a", "b", "c"), after)
                self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
                self.assertIsNotNone(receipt["latch_id"])

    def test_identical_patterns_make_it_partial(self):
        receipt = self.move(rows("a", "a", "c"), rows("a", "c", "a"))
        self.assertEqual((receipt["verified"], receipt["verified_complete"]), (True, False))
        self.assertEqual(receipt["postread"]["not_independently_checked"], ["pattern_order_among_identical_patterns"])
        self.assertIn("partially verified", receipt["summary"])

    def test_a_move_that_metadata_cannot_tell_from_no_move_is_never_verified(self):
        # a and a' are identical by (name, colour, length): moving one over the other changes nothing observable
        for before, after, args in ((rows("a", "a", "c"), rows("a", "a", "c"), {"pattern": 2, "direction": -1}),
                                    (rows("a", "a", "c"), rows("a", "a", "c"), {"pattern": 1, "direction": 1}),
                                    (rows("a", "b", "c"), rows("a", "b", "c"), {"pattern": 1, "direction": -1})):
            with self.subTest(args=args):
                self.setUp()
                receipt = self.move(before, after, args)
                self.assertNotEqual((receipt.get("outcome"), receipt.get("verified")), ("applied", True))
                self.assertNotEqual(receipt.get("verified_complete"), True)
        row = write._structural_check({"path": "patterns", "kind": "pattern_moved"}, rows("a", "a", "c"),
                                      {"pattern": 2, "direction": -1}, rows("a", "a", "c"))
        self.assertFalse(row["ok"])
        self.assertIn("indistinguishable", row["note"])

    def test_indistinguishable_rows_give_null_not_false_and_a_changed_order_gives_false(self):
        # null: the rows look the same, the order is still the baseline; no latch, no verdict
        receipt = self.move(rows("a", "a", "c"), rows("a", "a", "c"), {"pattern": 2, "direction": -1})
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["verified_complete"]), ("applied", None, None))
        self.assertIsNone(receipt["latch_id"])
        self.assertIn("not independently verified", receipt["summary"])
        # false: the rows look the same but something else changed
        self.setUp()
        receipt = self.move(rows("a", "a", "c"), rows("a", "c", "a"), {"pattern": 2, "direction": -1})
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
        self.assertIsNotNone(receipt["latch_id"])
        # a bridge that reports verified true cannot lift the host's null into true
        self.setUp()
        self.client.reads["patterns.list"] = seq(rows("a", "a", "c"), rows("a", "a", "c"), rows("a", "a", "c"))
        self.client.writes["pattern.move"] = lambda a: {"command": "pattern.move", "verified": True}
        receipt = self.writer.write("pattern.move", {"pattern": 1, "direction": 1}, SESSION,
                                    {"pattern_count": 3, "name": "a"}, min_evidence=FLOOR)
        self.assertIsNone(receipt["verified"])

    def test_the_check_is_one_step_and_refuses_targets_outside_the_list(self):
        check = {"path": "patterns", "kind": "pattern_moved"}
        base = rows("a", "b", "c")
        self.assertTrue(write._structural_check(check, rows("b", "a", "c"), {"pattern": 1, "direction": 1}, base)["ok"])
        self.assertFalse(write._structural_check(check, rows("a", "c", "b"), {"pattern": 1, "direction": 1}, base)["ok"])
        for args in ({"pattern": 1, "direction": -1}, {"pattern": 3, "direction": 1}, {"pattern": 1, "direction": 2},
                     {"pattern": 1, "destination": 2}):
            with self.subTest(args=args):
                row = write._structural_check(check, base, args, base)
                self.assertFalse(row["ok"])
                self.assertIn("outside", row["note"])

    def test_a_different_colour_tells_equal_names_apart(self):
        receipt = self.move(rows("a", "a", "c", colors={2: 5}), rows("a", "c", "a", colors={3: 5}))
        self.assertEqual((receipt["verified"], receipt["verified_complete"]), (True, True))

    def test_a_failing_baseline_read_refuses_before_the_send(self):
        from test_write import BridgeError
        self.client.reads["patterns.list"] = seq(rows("a", "b", "c"), BridgeError("read failed"))

        def second_read_fails(args, state={"n": 0}):
            state["n"] += 1
            if state["n"] == 2:
                raise BridgeError("read failed")
            return rows("a", "b", "c")
        self.client.reads["patterns.list"] = second_read_fails
        receipt = self.writer.write("pattern.move", {"pattern": 3, "direction": -1}, SESSION,
                                    {"pattern_count": 3, "name": "c"}, min_evidence=FLOOR)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "PREREAD_FAILED"))
        self.assertEqual(self.client.sent("pattern.move"), [])
        self.assertFalse(self.latch_file.exists())

    def test_guards_and_arguments(self):
        good = {"pattern_count": 3, "name": "c"}
        for args, before, code in (({"pattern": 3}, good, "INVALID_ARGUMENT"),
                                   ({"pattern": 3, "direction": 0}, good, "INVALID_ARGUMENT"),
                                   ({"pattern": 3, "direction": 2}, good, "INVALID_ARGUMENT"),
                                   ({"pattern": 3, "direction": True}, good, "INVALID_ARGUMENT"),
                                   ({"pattern": 3, "destination": 1}, good, "INVALID_ARGUMENT"),
                                   ({"pattern": 3, "direction": 1}, None, "GUARD_MISSING"),
                                   ({"pattern": 3, "direction": 1}, {"pattern_count": 3}, "GUARD_MISSING")):
            with self.subTest(args=args, before=before):
                receipt = self.writer.write("pattern.move", args, SESSION, before, min_evidence=FLOOR)
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", code))
        self.assertEqual(self.client.sent("pattern.move"), [])

    def test_a_stale_source_name_is_refused(self):
        self.client.reads["patterns.list"] = seq(rows("a", "b", "c"))
        receipt = self.writer.write("pattern.move", {"pattern": 3, "direction": -1}, SESSION,
                                    {"pattern_count": 3, "name": "a"}, min_evidence=FLOOR)
        self.assertEqual(receipt["code"], "STALE_EXPECTATION")
        self.assertEqual(self.client.sent("pattern.move"), [])


class TestSwing(WriterCase):
    ARGS = {"channel": 2, "index_scope": "global", "swing": 0.6}    # round(0.6 * 128) = 77

    def swing(self, reads, args=None, before=None):
        self.client.reads["channel.swing_get"] = seq(*reads)
        self.client.writes["channel.swing"] = lambda a: {"command": "channel.swing", "verified": True}
        return self.writer.write("channel.swing", args or self.ARGS, SESSION,
                                 before or {"swing_raw": 32}, min_evidence=FLOOR)

    def read(self, raw):
        return {"raw_value": raw, "rec_offset": 12, "channel": 2, "index_scope": "global"}

    def test_applied_and_verified_by_the_swing_read(self):
        receipt = self.swing([self.read(32), self.read(77)])
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["ok"]), ("applied", True, True))
        self.assertEqual(self.client.sent("channel.swing_get")[0], {"channel": 2, "index_scope": "global"})
        self.assertEqual(self.client.sent("channel.swing")[0]["expected_before"], {"swing_raw": 32})

    def test_a_swing_that_did_not_move_is_verified_false(self):
        receipt = self.swing([self.read(32), self.read(32)])
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
        self.assertIsNotNone(receipt["latch_id"])

    def test_the_comparison_is_exact_in_native_units_and_rounds_like_the_bridge(self):
        self.assertTrue(self.swing([self.read(32), self.read(77)])["verified"])
        for off in (76, 78):
            self.setUp()
            self.assertFalse(self.swing([self.read(32), self.read(off)])["verified"], off)
        # 0.5 / 128 is exactly half a step: Python's round() (also the bridge's) gives 0
        self.setUp()
        args = dict(self.ARGS, swing=0.5 / 128)
        self.assertTrue(self.swing([self.read(32), self.read(0)], args=args)["verified"])
        self.setUp()
        self.assertTrue(self.swing([self.read(32), self.read(128)], args=dict(self.ARGS, swing=1.0))["verified"])

    def test_a_bridge_that_reports_other_channels_moved_is_not_verified(self):
        self.client.reads["channel.swing_get"] = seq(self.read(32), self.read(77))
        self.client.writes["channel.swing"] = lambda a: {"command": "channel.swing", "verified": False,
                                                         "other_channels_unchanged": False}
        receipt = self.writer.write("channel.swing", self.ARGS, SESSION, {"swing_raw": 32}, min_evidence=FLOOR)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
        self.assertIsNotNone(receipt["latch_id"])

    def test_the_expected_before_is_optional_in_its_keys_but_not_empty(self):
        self.client.reads["channel.swing_get"] = seq(self.read(32), self.read(77))
        self.client.writes["channel.swing"] = lambda a: {"command": "channel.swing", "verified": True}
        receipt = self.writer.write("channel.swing", self.ARGS, SESSION, {}, min_evidence=FLOOR)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "GUARD_MISSING"))

    def test_stale_swing_is_refused_before_the_send(self):
        receipt = self.swing([self.read(32), self.read(77)], before={"swing_raw": 99})
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "STALE_EXPECTATION"))
        self.assertEqual(self.client.sent("channel.swing"), [])

    def test_guards_and_ranges(self):
        good = {"swing_raw": 32}
        for args, before, code in (
                (dict(self.ARGS, swing=1.5), good, "INVALID_ARGUMENT"), (dict(self.ARGS, swing=-0.1), good, "INVALID_ARGUMENT"),
                (dict(self.ARGS, swing=True), good, "INVALID_ARGUMENT"), ({"channel": 2, "swing": 0.5}, good, "INVALID_ARGUMENT"),
                (dict(self.ARGS, index_scope="group"), good, "INVALID_ARGUMENT"),
                (self.ARGS, None, "GUARD_MISSING"), (self.ARGS, {}, "GUARD_MISSING"),
                (self.ARGS, {"swing_raw": 129}, "GUARD_INVALID"), (self.ARGS, {"swing_raw": -1}, "GUARD_INVALID"),
                (self.ARGS, {"swing_raw": 1.5}, "GUARD_INVALID"), (self.ARGS, {"swing_raw": True}, "GUARD_INVALID"),
                (self.ARGS, {"swing": 0.25}, "GUARD_INVALID"),
                (self.ARGS, {"swing_raw": 32, "channel_fingerprint": FINGERPRINT}, "GUARD_INVALID")):
            with self.subTest(args=args, before=before):
                receipt = self.writer.write("channel.swing", args, SESSION, before, min_evidence=FLOOR)
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", code))
        self.assertEqual(self.client.sent("channel.swing"), [])

    def test_the_new_read_scope_is_a_fl_state_scope(self):
        from fl_studio.providers.midi import MidiBridge
        client = Client()
        client.reads["channel.swing_get"] = {"raw_value": 38, "rec_offset": 12, "channel": 1}
        out = tools.fl_state("channel_swing", {"channel": 1, "index_scope": "global"},
                             bridge=MidiBridge(lambda: client), predicates=LIVE)
        self.assertEqual((out["ok"], out["result"]["raw_value"]), (True, 38))
        self.assertEqual(tools.fl_state("channel_swing", {"channel": 1}, bridge=MidiBridge(lambda: client),
                                        predicates=LIVE)["code"], "INVALID_ARGUMENT")


class TestMainSwing(WriterCase):
    ARGS = {"swing": 0.75}    # round(0.75 * 128) = 96

    def main_swing(self, reads, args=None, before=None, tool="fl_set"):
        self.client.reads["general.main_shuffle_rec"] = seq(*reads)
        self.client.writes["general.main_shuffle_set"] = lambda a: {"command": "general.main_shuffle_set", "verified": True}
        return self.writer.write("general.main_swing", args or self.ARGS, SESSION, before or {"swing_raw": 0},
                                 min_evidence=FLOOR, tool=tool)

    @staticmethod
    def read(raw):
        return {"raw_value": raw, "native_max_assumed": 128, "shuffle_normalized": raw / 128, "get_swing": raw / 128}

    def test_applied_and_verified_by_the_main_shuffle_read(self):
        receipt = self.main_swing([self.read(0), self.read(96)])
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["ok"]), ("applied", True, True))
        self.assertEqual(receipt["command"], "general.main_shuffle_set")
        sent = self.client.sent("general.main_shuffle_set")[0]
        self.assertEqual((sent["swing"], sent["expected_before"]), (0.75, {"swing_raw": 0}))
        self.assertEqual(self.client.sent("general.main_shuffle_rec")[0], {})

    def test_wrong_or_unmoved_value_is_verified_false(self):
        for after in (0, 95, 97, 128):
            with self.subTest(after=after):
                self.setUp()
                receipt = self.main_swing([self.read(0), self.read(after)])
                self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
                self.assertIsNotNone(receipt["latch_id"])

    def test_stale_before_is_refused_and_nothing_is_sent(self):
        receipt = self.main_swing([self.read(0), self.read(96)], before={"swing_raw": 64})
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "STALE_EXPECTATION"))
        self.assertEqual(self.client.sent("general.main_shuffle_set"), [])

    def test_a_bridge_that_says_the_getter_disagrees_is_not_verified(self):
        self.client.reads["general.main_shuffle_rec"] = seq(self.read(0), self.read(96))
        self.client.writes["general.main_shuffle_set"] = lambda a: {"command": "general.main_shuffle_set",
                                                                    "verified": False, "getter_agrees": False}
        receipt = self.writer.write("general.main_swing", self.ARGS, SESSION, {"swing_raw": 0}, min_evidence=FLOOR)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))

    def test_guards_ranges_and_tool(self):
        good = {"swing_raw": 0}
        for args, before, code in ((self.ARGS, None, "GUARD_MISSING"), (self.ARGS, {}, "GUARD_MISSING"),
                                   (self.ARGS, {"swing_raw": 200}, "GUARD_INVALID"),
                                   (self.ARGS, {"swing": 0.1}, "GUARD_INVALID"),
                                   ({"swing": 1.5}, good, "INVALID_ARGUMENT"), ({"swing": -0.1}, good, "INVALID_ARGUMENT"),
                                   ({}, good, "INVALID_ARGUMENT"), ({"swing": 0.5, "channel": 1}, good, "INVALID_ARGUMENT")):
            with self.subTest(args=args, before=before):
                receipt = self.writer.write("general.main_swing", args, SESSION, before, min_evidence=FLOOR)
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", code))
        receipt = self.writer.write("general.main_swing", self.ARGS, SESSION, good, tool="fl_patterns", min_evidence=FLOOR)
        self.assertEqual(receipt["code"], "WRONG_TOOL")
        self.assertEqual(self.client.sent("general.main_shuffle_set"), [])

    def test_it_is_selectable_at_the_default_floor(self):
        self.client.reads["general.main_shuffle_rec"] = seq(self.read(0), self.read(96))
        self.client.writes["general.main_shuffle_set"] = lambda a: {"command": "general.main_shuffle_set", "verified": True}
        receipt = self.writer.write("general.main_swing", self.ARGS, SESSION, {"swing_raw": 0})
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))


class TestTriggerNoteRule(unittest.TestCase):
    def test_verify_stays_null_and_the_reason_says_the_trace_is_not_an_independent_read(self):
        op = next(o for o in registry.operations() if o.name == "fl.write.channel.trigger_note")
        self.assertIsNone(op.verify)
        reason = op.rules["verify_null_reason"]
        self.assertIn("activity", reason)
        self.assertIn("NOT an independent read", reason)
        self.assertEqual(op.routes[0].evidence, "native_test")   # promoted 16.11.2026, verified stays null


class TestPlainRowKeysAndMove(WriterCase):
    """pattern_moved with FL's positional default names ("Pattern N" at position N), live 16.11.2026."""
    CHECK = {"path": "patterns", "kind": "pattern_moved"}

    @staticmethod
    def table(*items):
        return {"patterns": [{"pattern": i, "name": n, "color": 1, "length": ln} for i, (n, ln) in enumerate(items, 1)],
                "pattern_count": len(items)}

    def test_default_names_stay_in_place_while_the_length_travels(self):
        before = self.table(("Pattern 1", 16), ("Pattern 2", 24), ("Pattern 3", 32))
        swapped = self.table(("Pattern 1", 16), ("Pattern 2", 32), ("Pattern 3", 24))   # lengths swapped, names stay
        row = write._structural_check(self.CHECK, swapped, {"pattern": 2, "direction": 1}, before)
        self.assertTrue(row["ok"])
        self.assertNotIn("indeterminate", row)
        self.assertEqual(write._plain_row_keys(before["patterns"])[1][0], "")

    def test_the_same_lists_without_the_swap_are_not_verified(self):
        before = self.table(("Pattern 1", 16), ("Pattern 2", 24), ("Pattern 3", 32))
        row = write._structural_check(self.CHECK, before, {"pattern": 2, "direction": 1}, before)
        self.assertFalse(row["ok"])
        self.assertFalse(row.get("indeterminate"))

    def test_named_patterns_still_compare_by_name(self):
        before = self.table(("Drums", 16), ("Bass", 16), ("Lead", 16))
        args = {"pattern": 2, "direction": 1}
        self.assertTrue(write._structural_check(self.CHECK, self.table(("Drums", 16), ("Lead", 16), ("Bass", 16)),
                                                args, before)["ok"])
        self.assertFalse(write._structural_check(self.CHECK, self.table(("Drums", 16), ("Bass", 16), ("Lead", 16)),
                                                 args, before)["ok"])
        # a real name that merely looks positional but sits at another position is a real name
        keys = write._plain_row_keys(self.table(("Pattern 2", 16), ("Bass", 16))["patterns"])
        self.assertEqual(keys[0][0], "Pattern 2")

    def test_through_the_writer(self):
        base = self.table(("Pattern 1", 16), ("Pattern 2", 24), ("Pattern 3", 32))
        after = self.table(("Pattern 1", 16), ("Pattern 2", 32), ("Pattern 3", 24))
        self.client.reads["patterns.list"] = seq(base, base, after)
        self.client.writes["pattern.move"] = lambda a: {"command": "pattern.move", "verified": True}
        receipt = self.writer.write("pattern.move", {"pattern": 2, "direction": 1}, SESSION,
                                    {"pattern_count": 3, "name": "Pattern 2"})
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))


class TestPianoRoll(WriterCase):
    ARGS = {"channel": 1, "index_scope": "global", "pattern": 2}

    def test_navigation_is_verified_by_the_piano_roll_target_read(self):
        self.client.reads["creative.piano_roll_target"] = {"channel_indices": [1], "pattern_number": 2,
                                                           "piano_roll_visible": True}
        self.client.writes["creative.prepare_piano_roll"] = lambda a: {"command": "creative.prepare_piano_roll",
                                                                       "selected_target_verified": True}
        receipt = self.writer.write("creative.prepare_piano_roll", self.ARGS, SESSION, None, min_evidence=FLOOR)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))
        self.assertNotIn("expected_before", self.client.sent("creative.prepare_piano_roll")[0])

    def test_wrong_target_or_hidden_roll_is_verified_false(self):
        for read in ({"channel_indices": [0], "pattern_number": 2, "piano_roll_visible": True},
                     {"channel_indices": [1, 2], "pattern_number": 2, "piano_roll_visible": True},
                     {"channel_indices": [1], "pattern_number": 3, "piano_roll_visible": True},
                     {"channel_indices": [1], "pattern_number": 2, "piano_roll_visible": False},
                     {"channel_indices": [1], "pattern_number": 2, "piano_roll_visible": None}):
            with self.subTest(read=read):
                self.setUp()
                self.client.reads["creative.piano_roll_target"] = read
                receipt = self.writer.write("creative.prepare_piano_roll", self.ARGS, SESSION, None, min_evidence=FLOOR)
                self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))

    def test_it_still_needs_write_mode_and_valid_arguments(self):
        self.client.write_mode = False
        receipt = self.writer.write("creative.prepare_piano_roll", self.ARGS, SESSION, None, min_evidence=FLOOR)
        self.assertEqual(receipt["code"], "WRITE_MODE_OFF")
        self.client.write_mode = True
        for args in ({"channel": 1, "pattern": 2}, dict(self.ARGS, pattern=0), dict(self.ARGS, target_fingerprint="zz")):
            receipt = self.writer.write("creative.prepare_piano_roll", args, SESSION, None, min_evidence=FLOOR)
            self.assertEqual(receipt["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.client.sent("creative.prepare_piano_roll"), [])

    def test_it_is_reachable_through_fl_patterns_only(self):
        receipt = tools.fl_set("creative.prepare_piano_roll", self.ARGS, SESSION, None, writer=self.writer)
        self.assertEqual(receipt["code"], "WRONG_TOOL")


class TestMarkers(WriterCase):
    ADD = {"markers": [{"time_ticks": 0, "name": "MCP-A"}, {"time_ticks": 96, "name": "MCP-B"}]}

    def add(self, before_names, after_names, bridge=None, truncated=False, min_evidence="documented"):
        state = {"n": 0}

        def read(args):
            state["n"] += 1
            names = before_names if state["n"] == 1 else after_names
            return {"count": len(names), "names": names, "truncated": truncated}
        self.client.reads["arrangement.markers"] = read
        self.client.writes["arrangement.add_markers"] = lambda a: bridge or {
            "command": "arrangement.add_markers", "names_verified": True, "times_verified": False, "verified": False}
        kw = {} if min_evidence is None else {"min_evidence": min_evidence}
        return self.writer.write("arrangement.add_markers", self.ADD, SESSION, None, **kw)

    def test_names_present_and_count_grown_is_verified_with_times_unchecked(self):
        receipt = self.add(["x"], ["x", "MCP-A", "MCP-B"])
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["verified_complete"]), ("applied", True, False))
        self.assertEqual(receipt["postread"]["not_independently_checked"], ["time_ticks"])
        self.assertTrue(receipt["bridge_verified_ignored"]["applies"])
        self.assertTrue(receipt["ok"])
        self.assertFalse(self.latch_file.exists())
        self.assertEqual([c["kind"] for c in receipt["postread"]["checks"]], ["exact", "markers_added"])

    def test_the_order_among_other_markers_is_not_assumed(self):
        # FL may keep markers sorted by time: the added names need not be at the end
        self.assertTrue(self.add(["x", "y"], ["MCP-A", "x", "MCP-B", "y"])["verified"])

    def test_a_missing_name_or_wrong_count_is_verified_false_and_latches(self):
        for after in (["x", "MCP-A"], ["x", "MCP-A", "MCP-A"], ["x", "MCP-A", "MCP-B", "extra"], ["x"]):
            with self.subTest(after=after):
                self.setUp()
                receipt = self.add(["x"], after)
                self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
                self.assertIsNotNone(receipt["latch_id"])

    def test_the_bridge_proof_is_still_required_to_set_its_false_aside(self):
        receipt = self.add(["x"], ["x", "MCP-A", "MCP-B"],
                           bridge={"command": "arrangement.add_markers", "names_verified": False, "verified": False})
        self.assertEqual(receipt["verified"], False)
        self.assertFalse(receipt["bridge_verified_ignored"]["applies"])

    def test_a_truncated_scan_is_not_trusted(self):
        self.assertFalse(self.add(["x"], ["x", "MCP-A", "MCP-B"], truncated=True)["verified"])

    def test_it_is_selectable_at_the_default_floor_but_only_partially_verified(self):
        # native_test since the live run of 15.11.2026: count and names verified, times not
        receipt = self.add(["x"], ["x", "MCP-A", "MCP-B"], min_evidence=None)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))
        self.assertIs(receipt["verified_complete"], False)


class TestSave(WriterCase):
    def setUp(self):
        super().setUp()
        self.flp = self.root / "projects" / "_live-tests" / "t" / "scratch.flp"
        self.flp.parent.mkdir(parents=True)
        self.flp.write_bytes(b"FLhd-original")
        # project.save needs the record fl_open_project leaves (session fingerprint -> full path)
        session_binding.record(self.writer.state_dir, SESSION, self.flp)
        self.info = {"unsaved_changes": 1, "playing": 0, "recording": 0, "safe_to_edit": 1}
        self.client.reads["channels.list"] = {"channels": []}
        self.clock = iter(range(0, 1000, 4))
        patcher = mock.patch.object(project_save.flp_format.Project, "parse", return_value=object())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.match = {"signature_match": True, "identity_proof": "none", "table": []}
        self.proofs = []
        self.proof_answers = []   # answers in turn; the last repeats; empty = ok with pid 4242

        def fake_proof(name):
            self.proofs.append(name)
            index = min(len(self.proofs) - 1, len(self.proof_answers) - 1)
            return self.proof_answers[index] if self.proof_answers else dict(GOOD_PROOF)
        self.fake_proof = fake_proof
        patcher = mock.patch.object(project_save, "compare_loaded", side_effect=lambda *a, **k: self.match)
        patcher.start()
        self.addCleanup(patcher.stop)

    def bridge(self):
        return midi.MidiBridge(lambda: self.client)

    def run_save(self, **kw):
        return project_save.save_project(
            SESSION, kw.pop("flp", str(self.flp)), kw.pop("confirm", True), root=self.root, writer=self.writer,
            state=lambda scope: tools.fl_state(scope, None, None, bridge=self.bridge(), predicates=LIVE),
            sleep=lambda s: None, clock=lambda: next(self.clock), min_evidence=FLOOR,
            window_proof=kw.pop("window_proof", self.fake_proof), **kw)

    def prime(self, post_unsaved=0, writes_file=True):
        self.client.reads["project.info"] = seq(self.info, {"unsaved_changes": post_unsaved})

        def do_save(args):
            if writes_file:
                self.flp.write_bytes(b"FLhd-saved-longer")
            return {"command": "project.save", "verified": post_unsaved == 0, "dispatched": True}
        self.client.writes["project.save"] = do_save

    def test_no_binding_record_is_refused_and_sends_nothing(self):
        self.prime()
        (self.writer.state_dir / session_binding.FILE_NAME).unlink()
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("refused", "SESSION_NOT_BOUND", False))
        self.assertEqual(receipt["binding"], {"path_recorded_for_session": False, "path_matches": False})
        self.assertEqual(self.client.sent("project.save"), [])
        self.assertEqual(self.proofs, [])             # refused before the window proof
        self.assertIsNone(self.writer.latch())

    def test_a_record_for_another_path_with_the_same_file_name_is_refused(self):
        self.prime()
        twin = self.root / "projects" / "_live-tests" / "other-folder" / "scratch.flp"
        twin.parent.mkdir(parents=True)
        twin.write_bytes(b"FLhd-original")
        session_binding.record(self.writer.state_dir, SESSION, twin)       # FL was given the twin, not self.flp
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "SESSION_NOT_BOUND"))
        self.assertEqual(receipt["binding"], {"path_recorded_for_session": True, "path_matches": False})
        self.assertEqual(self.client.sent("project.save"), [])
        self.assertEqual(self.flp.read_bytes(), b"FLhd-original")
        self.assertIsNone(self.writer.latch())
        # the window title would have matched the file name: that proof alone must not be enough
        self.assertEqual(self.proofs, [])

    def test_a_record_for_another_session_fingerprint_is_refused(self):
        self.prime()
        session_binding.record(self.writer.state_dir, "c" * 32, self.flp)
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "SESSION_NOT_BOUND"))
        self.assertEqual(receipt["binding"], {"path_recorded_for_session": False, "path_matches": False})
        self.assertEqual(self.client.sent("project.save"), [])

    def test_a_corrupt_record_is_refused(self):
        self.prime()
        (self.writer.state_dir / session_binding.FILE_NAME).write_text("{broken", encoding="utf-8")
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "SESSION_NOT_BOUND"))
        self.assertEqual(self.client.sent("project.save"), [])

    def test_a_new_mtime_alone_is_an_unchanged_file_unknown_and_latches(self):
        self.client.reads["project.info"] = seq(self.info, {"unsaved_changes": 0})

        def touch_only(args):
            stat = self.flp.stat()
            os.utime(self.flp, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))   # same bytes, newer mtime
            return {"command": "project.save", "verified": True, "dispatched": True}
        self.client.writes["project.save"] = touch_only
        receipt = self.run_save(file_timeout_s=8.0)
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"], receipt["file_changed"]),
                         ("unknown", "FILE_UNCHANGED", False, False))
        self.assertNotEqual(receipt["file_before"]["mtime_ns"], receipt["file_after"]["mtime_ns"])
        self.assertEqual(receipt["file_before"]["sha256"], receipt["file_after"]["sha256"])
        self.assertIsNotNone(receipt["latch_id"])
        self.assertEqual(self.writer.latch()["latch_id"], receipt["latch_id"])
        self.assertEqual(len(self.client.sent("project.save")), 1)

    def test_what_counts_as_a_changed_file_is_size_or_sha256_not_mtime(self):
        base = {"mtime_ns": 1, "size": 3, "sha256": "x"}
        self.assertEqual(project_save.content(base), project_save.content(dict(base, mtime_ns=99)))
        self.assertNotEqual(project_save.content(base), project_save.content(dict(base, size=4)))
        self.assertNotEqual(project_save.content(base), project_save.content(dict(base, sha256="y")))

    def test_a_matching_record_lets_the_save_through_whatever_the_path_spelling(self):
        self.prime()
        self.assertEqual(session_binding.bound_path(self.writer.state_dir, SESSION), self.flp.resolve())
        receipt = self.run_save(flp=str(self.flp.parent / ".." / "t" / "scratch.flp"))
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["file_changed"]), ("applied", True, True))
        self.assertEqual(len(self.client.sent("project.save")), 1)

    def test_an_unknown_outcome_clears_the_binding_record(self):
        self.prime(writes_file=False)
        self.assertIsNotNone(session_binding.bound_path(self.writer.state_dir, SESSION))
        receipt = self.run_save(file_timeout_s=8.0)
        self.assertEqual(receipt["code"], "FILE_UNCHANGED")
        self.assertIs(receipt["session_binding_cleared"], True)
        self.assertIsNone(session_binding.bound_path(self.writer.state_dir, SESSION))
        self.assertFalse((self.writer.state_dir / session_binding.FILE_NAME).exists())

    def test_a_failing_clear_does_not_change_the_unknown_outcome(self):
        self.prime(writes_file=False)
        with mock.patch.object(session_binding, "clear", side_effect=RuntimeError("boom")):
            receipt = self.run_save(file_timeout_s=8.0)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "FILE_UNCHANGED"))
        self.assertIs(receipt["session_binding_cleared"], False)
        self.assertIsNotNone(receipt["latch_id"])

    def test_an_applied_and_verified_save_keeps_the_record(self):
        self.prime()
        receipt = self.run_save()
        self.assertEqual(receipt["outcome"], "applied")
        self.assertNotIn("session_binding_cleared", receipt)
        self.assertEqual(session_binding.bound_path(self.writer.state_dir, SESSION), self.flp.resolve())

    def test_KNOWN_HOLE_a_manual_save_as_to_another_folder_is_invisible_to_the_host(self):
        """Documents the hole that makes project.save permanently disabled (second Codex review, 19.11.2026).

        The server opened A\\scratch.flp (the record). The user then does "Save as" to B\\scratch.flp by hand: same
        session fingerprint, same file name (so the same window title), same content (so the same signature). Every
        host guard is satisfied by the record for A, so the save for A goes through in-process while FL would
        overwrite B. The fakes below stand for exactly that state; nothing here can tell A from B."""
        self.prime()
        folder_b = self.root / "projects" / "_live-tests" / "b"
        folder_b.mkdir(parents=True)
        (folder_b / "scratch.flp").write_bytes(b"FLhd-original")           # B: the file FL really has open now
        receipt = self.run_save()                                           # the caller still names A
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))
        self.assertEqual(len(self.client.sent("project.save")), 1)
        self.assertEqual(self.proofs, ["scratch.flp", "scratch.flp"])     # the proof is by NAME only

    def test_project_save_is_refused_through_the_tool_and_the_reason_names_the_save_as_scenario(self):
        self.prime()
        by_name = {op.name: op for op in registry.operations()}
        op = by_name["fl.write.project.save"]
        self.assertEqual(op.routes[0].evidence, "documented")
        with self.assertRaises(registry.NoRoute):
            registry.select_route(op.name, min_evidence=write.EVIDENCE_FLOOR, predicates=LIVE)
        receipt = tools.fl_save_project(SESSION, str(self.flp), True, root=self.root, writer=self.writer,
                                        bridge=self.bridge(), predicates=LIVE, window_proof=self.fake_proof)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "EVIDENCE_TOO_LOW"))
        self.assertEqual(self.client.sent("project.save"), [])
        reason = op.rules["evidence_reason"]
        self.assertIn("Save as", reason)
        self.assertIn("not the file FL has open", reason)
        self.assertIn("fl_save_version", reason)
        self.assertIn("PERMANENTLY DISABLED", project_save.__doc__)
        self.assertIn("DISABLED BY DESIGN", tools.fl_save_project.__doc__)

    def test_the_default_tool_floor_refuses_a_synthetic_operation(self):
        self.prime()
        receipt = tools.fl_save_project(SESSION, str(self.flp), True, root=self.root, writer=self.writer,
                                        bridge=self.bridge(), predicates=LIVE, window_proof=self.fake_proof)
        self.assertEqual(receipt["code"], "EVIDENCE_TOO_LOW")
        self.assertEqual(self.client.sent("project.save"), [])

    def test_a_save_that_cleared_the_flag_and_changed_the_file_is_verified(self):
        self.prime()
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["file_changed"]), ("applied", True, True))
        self.assertTrue(receipt["ok"])
        self.assertNotEqual(receipt["file_before"]["sha256"], receipt["file_after"]["sha256"])
        self.assertEqual(self.client.sent("project.save"), [{"confirm_overwrite": True, "session_fingerprint": SESSION}])
        self.assertEqual(receipt["signature_before_save"]["signature_match"], True)
        self.assertEqual(receipt["binding_before_save"], GOOD_PROOF["rows"])
        self.assertEqual(receipt["binding_after_save"], GOOD_PROOF["rows"])
        self.assertEqual(receipt["signature_after_save"], {"signature_match": True})
        self.assertEqual(self.proofs, ["scratch.flp", "scratch.flp"])

    def test_no_window_proof_before_the_send_is_refused_and_sends_nothing(self):
        self.prime()
        self.proof_answers = [{"ok": False, "rows": {"one_fl_process": True, "window_title_names_file": False}, "pid": 4242}]
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "SESSION_NOT_BOUND"))
        self.assertEqual(receipt["binding"], {"one_fl_process": True, "window_title_names_file": False})
        self.assertEqual(self.client.sent("project.save"), [])
        self.assertIsNone(self.writer.latch())

    def test_proof_lost_or_another_process_after_the_save_is_unknown_and_latches(self):
        lost = {"ok": False, "rows": {"one_fl_process": True, "window_title_names_file": False}, "pid": 4242}
        other = {"ok": True, "rows": GOOD_PROOF["rows"], "pid": 999}
        for label, after in (("lost", lost), ("other pid", other)):
            with self.subTest(label):
                self.setUp()
                self.prime()
                self.proof_answers = [dict(GOOD_PROOF), after]
                receipt = self.run_save()
                self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", "SESSION_NOT_BOUND", False))
                self.assertIsNotNone(receipt["latch_id"])
                self.assertIsNotNone(self.writer.latch())
                self.assertEqual(len(self.client.sent("project.save")), 1)

    def test_a_saved_file_that_does_not_match_the_live_project_is_unknown_and_latches(self):
        self.prime()
        answers = iter([{"signature_match": True, "identity_proof": "none", "table": []},
                        {"signature_match": False, "identity_proof": "none", "table": []}])
        with mock.patch.object(project_save, "compare_loaded", side_effect=lambda *a, **k: next(answers)):
            receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", "FILE_CONTENT_MISMATCH", False))
        self.assertEqual(receipt["signature_after_save"], {"signature_match": False})
        self.assertIsNotNone(receipt["latch_id"])
        self.assertIsNotNone(self.writer.latch())

    def test_a_post_read_failure_after_the_save_is_unknown_and_latches(self):
        self.prime()
        state = {"n": 0}

        def info(args):
            state["n"] += 1
            if state["n"] <= 1:
                return self.info
            if state["n"] == 2:
                return {"unsaved_changes": 0}      # the writer's own post-read
            raise BridgeError("read failed")        # the save binding's re-read
        self.client.reads["project.info"] = info
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", "POSTREAD_FAILED", False))
        self.assertIsNotNone(receipt["latch_id"])
        self.assertEqual(len(self.client.sent("project.save")), 1)

    def test_the_unsaved_flag_still_set_after_the_save_is_verified_false(self):
        self.prime(post_unsaved=1)
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
        self.assertIsNotNone(receipt["latch_id"])

    def test_a_finished_save_with_an_unchanged_file_is_unknown_and_latches(self):
        self.prime(writes_file=False)
        receipt = self.run_save(file_timeout_s=8.0)
        self.assertEqual((receipt["ok"], receipt["file_changed"], receipt["verified"]), (False, False, False))
        self.assertIsNotNone(receipt["latch_id"])
        self.assertIsNotNone(self.writer.latch())

    def test_a_file_stat_error_after_the_send_is_unknown_and_latches(self):
        self.prime()
        real = project_save.file_state
        calls = {"n": 0}

        def flaky(path):
            calls["n"] += 1
            if calls["n"] >= 2:   # the first call is the pre-send state
                raise PermissionError("locked")
            return real(path)
        with mock.patch.object(project_save, "file_state", side_effect=flaky):
            receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"], receipt["verified"]),
                         ("unknown", "FILE_CHECK_FAILED", False, False))
        self.assertIsNotNone(receipt["latch_id"])
        self.assertIsNotNone(self.writer.latch())
        self.assertEqual(len(self.client.sent("project.save")), 1)

    def test_an_unchanged_file_after_the_send_is_unknown_and_latches(self):
        self.prime(writes_file=False)
        receipt = self.run_save(file_timeout_s=8.0)
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"], receipt["file_changed"]),
                         ("unknown", "FILE_UNCHANGED", False, False))
        self.assertIsNotNone(receipt["latch_id"])
        self.assertEqual(self.writer.latch()["latch_id"], receipt["latch_id"])
        self.assertIn("unknown", receipt["summary"])

    def test_an_unreadable_file_before_the_send_is_refused_and_sends_nothing(self):
        self.prime()
        with mock.patch.object(project_save, "file_state", side_effect=PermissionError("locked")):
            receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "FILE_UNREADABLE"))
        self.assertEqual(self.client.sent("project.save"), [])
        self.assertIsNone(self.writer.latch())

    def test_confirm_overwrite_is_required_everywhere(self):
        self.prime()
        for confirm in (False, None, "true", 1):
            with self.subTest(confirm=confirm):
                receipt = self.run_save(confirm=confirm)
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "CONFIRM_REQUIRED"))
        receipt = self.writer.write("project.save", {}, SESSION, None, min_evidence=FLOOR)
        self.assertEqual(receipt["code"], "INVALID_ARGUMENT")
        for value in (False, "true", 1, None):
            receipt = self.writer.write("project.save", {"confirm_overwrite": value}, SESSION, None, min_evidence=FLOOR)
            self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "INVALID_ARGUMENT"), value)
        receipt = self.writer.write("project.save", {"confirm_overwrite": True}, SESSION, {"x": 1}, min_evidence=FLOOR)
        self.assertEqual(receipt["code"], "GUARD_FORBIDDEN")
        self.assertEqual(self.client.sent("project.save"), [])

    def test_the_file_guard_refuses_before_any_send(self):
        self.prime()
        outside = self.root.parent / "elsewhere.flp"
        for flp, code in (("../elsewhere.flp", "PATH_OUTSIDE_WORKSPACE"), ("projects/missing.flp", "FILE_NOT_FOUND"),
                          ("projects/_live-tests/t/readme.txt", "INVALID_ARGUMENT"), ("", "INVALID_ARGUMENT")):
            with self.subTest(flp=flp):
                receipt = self.run_save(flp=flp)
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", code))
        del outside
        self.flp.write_bytes(b"not an flp")
        self.assertEqual(self.run_save()["code"], "FLP_INVALID")
        self.assertEqual(self.client.sent("project.save"), [])

    def test_a_project_that_does_not_match_the_file_is_refused(self):
        self.prime()
        self.match = {"signature_match": False, "identity_proof": "none",
                      "table": [{"check": "tempo_bpm", "ok": False}, {"check": "ppq", "ok": True}]}
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "PROJECT_FILE_MISMATCH"))
        self.assertEqual(receipt["comparison"], [{"check": "tempo_bpm", "ok": False}])
        self.assertEqual(self.client.sent("project.save"), [])

    def test_state_refusals(self):
        for patch, code in (({"unsaved_changes": 0}, "NOTHING_TO_SAVE"), ({"unsaved_changes": None}, "NOTHING_TO_SAVE"),
                            ({"playing": 1}, "TRANSPORT_BUSY"), ({"recording": 1}, "TRANSPORT_BUSY")):
            with self.subTest(patch=patch):
                self.prime()
                self.info = dict(self.info, **patch)
                self.client.reads["project.info"] = seq(self.info)
                receipt = self.run_save()
                self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", code))
        self.assertEqual(self.client.sent("project.save"), [])

    def test_a_read_from_another_session_is_refused(self):
        self.prime()
        client = Client(session="d" * 32)
        client.reads = self.client.reads
        self.client = client
        receipt = self.run_save()
        self.assertEqual(receipt["code"], "SESSION_CHANGED")

    def test_write_mode_off_refuses_through_the_writer(self):
        self.prime()
        self.client.write_mode = False
        receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "WRITE_MODE_OFF"))
        self.assertEqual(self.flp.read_bytes(), b"FLhd-original")

    def test_the_mutation_lock_is_held_and_busy_is_reported(self):
        self.prime()
        with mock.patch.object(self.writer, "mutation", side_effect=write.MutationBusy("held")):
            receipt = self.run_save()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "BUSY"))


class TestDocsAndRulesFiles(unittest.TestCase):
    def test_hashes_agree_with_the_script(self):
        import hashlib
        from test_midi_provider import BRIDGE_SOURCE
        body = BRIDGE_SOURCE.read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        self.assertEqual(write_rules.source_sha256(), digest)
        self.assertIn(hashlib.sha256(body.replace(b"\n", b"\r\n")).hexdigest(), write_rules.accepted_source_hashes())
        contracts = json.loads(write_rules.CONTRACTS_FILE.read_text(encoding="utf-8"))
        for command in ("pattern.clone", "pattern.move", "channel.swing", "general.main_shuffle_set", "project.save"):
            self.assertIn(command, contracts["commands"])
            self.assertIn(command, midi.WRITE_COMMANDS)
        self.assertIn("channel.swing_get", midi.READ_COMMANDS)

    def test_the_documented_operations_say_what_they_do_and_why_they_wait(self):
        by_name = {op.name: op for op in registry.operations()}
        move = by_name["fl.write.pattern.move"]
        self.assertEqual(move.routes[0].evidence, "native_test")   # promoted 16.11.2026
        self.assertNotIn("DISABLED", move.rules["args_note"])
        self.assertIn("Picker selection", move.rules["args_note"])
        self.assertIn("not restored", move.rules["args_note"])
        for name in ("pattern.move", "channel.swing", "general.main_swing", "channel.trigger_note"):
            reason = by_name["fl.write." + name].rules["evidence_reason"]
            self.assertIn("live run 2026-11-16", reason, name)
            self.assertIn("acceptance7-", reason, name)
        for name in ("channel.swing", "general.main_swing"):
            self.assertIn("SIDE EFFECTS", by_name["fl.write." + name].rules["args_note"], name)
        save = by_name["fl.write.project.save"]
        self.assertIn("Session binding", save.rules["args_note"])
        self.assertIn("identity_proof none", save.rules["args_note"])
        self.assertIn("permanently non-selectable", save.rules["evidence_reason"])
        self.assertIn("Save as", save.rules["evidence_reason"])
        self.assertIn("fl_save_version", save.rules["evidence_reason"])
        self.assertIn("acceptance8-c-20261119", save.rules["evidence_reason"])
        clone = by_name["fl.write.pattern.clone"]
        self.assertEqual(clone.rules["verify"]["unchecked_always"], ["clone content"])

    def test_the_documentation_names_the_overwrite_limit(self):
        for op in registry.operations():
            if op.name in ("fl.write.project.save",):
                self.assertIn("OVERWRITES", op.rules["args_note"])
                self.assertIn("never on the owner's project", op.rules["args_note"])


if __name__ == "__main__":
    unittest.main()
