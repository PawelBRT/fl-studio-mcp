"""Tests for channel.solo_safe (fl_studio.composite) and for keeping the lowered evidence floor away from MCP tools.

Fake client under the real MidiBridge and GuardedWriter; no FL, no MIDI port.
"""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import asyncio
import inspect
import json
import threading
import unittest
from unittest import mock
from pathlib import Path

from fl_studio import composite, server, tools, write
from test_write import SESSION, OTHER_SESSION, WriterCase

ROOT = Path(__file__).resolve().parents[1]


class Rack:
    """A channel rack that behaves like the live finding: solo mutes the others, un-solo unmutes everyone."""

    def __init__(self, client, muted=(1,), count=4):
        self.client = client
        self.rows = [{"index": i, "name": f"ch{i}", "muted": int(i in muted), "solo": 0,
                      "channel_fingerprint": f"{i:02x}" * 32} for i in range(count)]
        client.reads["channels.list"] = lambda args: {"channel_count": len(self.rows), "channels": [dict(r) for r in self.rows]}
        client.reads["channels.get"] = lambda args: dict(
            client.reads["channels.list"]({}), channels=[dict(r) for r in self.rows if r["index"] == args["index"]])
        client.writes["channel.set_solo"] = self.set_solo
        client.writes["channel.set_mix"] = self.set_mix
        self.on_solo = None

    def row(self, index):
        return self.rows[index]

    def set_solo(self, args):
        if self.on_solo:
            self.on_solo(args)
        for row in self.rows:
            if args["soloed"]:
                row["solo"], row["muted"] = int(row["index"] == args["channel"]), int(row["index"] != args["channel"])
            elif row["index"] == args["channel"]:
                row["solo"] = 0
        if not args["soloed"]:
            for row in self.rows:
                row["muted"] = 0  # FL does not remember the earlier mute states
        return {"command": "channel.set_solo", "verified": True}

    def set_mix(self, args):
        self.row(args["channel"])["muted"] = int(args["muted"])
        return {"command": "channel.set_mix", "verified": True}

    def snapshot(self):
        return {r["index"]: (bool(r["muted"]), bool(r["solo"])) for r in self.rows}


class SoloCase(WriterCase):
    def setUp(self):
        super().setUp()
        self.rack = Rack(self.client)
        self.memory = self.root / "state" / "solo-memory.json"

    def solo(self, channel=2, soloed=True, session=SESSION, writer=None):
        return composite.channel_solo_safe(channel, soloed, session, writer=writer or self.writer)

    def memory_entries(self):
        return json.loads(self.memory.read_text(encoding="utf-8"))["entries"] if self.memory.exists() else {}


class TestSoloSafe(SoloCase):
    def test_on_then_off_restores_the_mute_states(self):
        before = self.rack.snapshot()
        self.assertEqual(before[1], (True, False))
        seen = {}
        self.rack.on_solo = lambda args: seen.update(memory=self.memory_entries())  # memory exists BEFORE the raw solo
        on = self.solo(2, True)
        self.assertTrue(on["ok"], on)
        self.assertEqual(seen["memory"][SESSION]["states"]["1"], {"muted": True, "solo": False})
        self.assertEqual(on["steps"][0]["evidence_floor"], "documented")
        self.assertEqual(on["steps"][0]["evidence"], "documented")
        self.assertEqual(self.rack.snapshot()[0], (True, False))  # others muted while soloed
        self.assertIn(SESSION, self.memory_entries())

        off = self.solo(2, False)
        self.assertTrue(off["ok"], off)
        self.assertEqual((off["verified"], off["restored_channels"]), (True, [1]))
        self.assertEqual(self.rack.snapshot(), before)
        self.assertEqual(self.memory_entries(), {})
        self.assertEqual([len(self.client.sent(c)) for c in ("channel.set_solo", "channel.set_mix")], [2, 1])
        self.assertEqual(self.client.sent("channel.set_mix")[0]["muted"], True)
        self.assertEqual(self.client.sent("channel.set_mix")[0]["expected_before"],
                         {"channel_fingerprint": "01" * 32, "muted": False})  # guard from a fresh read
        self.assertIsNone(self.writer.latch())
        self.assertTrue(all(line["kind"] == "write" for line in self.log))
        self.assertEqual(len(self.log), 3)  # one receipt per raw write
        json.dumps(off)

    def test_off_after_the_rack_changed_sends_nothing_and_keeps_the_memory(self):
        self.assertTrue(self.solo(2, True)["ok"])
        self.rack.row(3)["channel_fingerprint"] = "ff" * 32
        off = self.solo(2, False)
        self.assertEqual((off["outcome"], off["code"], off["changed_channels"]), ("refused", "CHANNELS_CHANGED", ["3"]))
        self.assertEqual(len(self.client.sent("channel.set_solo")), 1)
        self.assertIn(SESSION, self.memory_entries())

    def test_off_for_another_channel_sends_nothing(self):
        self.assertTrue(self.solo(2, True)["ok"])
        off = self.solo(3, False)
        self.assertEqual((off["outcome"], off["code"]), ("refused", "SOLO_CHANNEL_MISMATCH"))
        self.assertEqual(len(self.client.sent("channel.set_solo")), 1)

    def test_a_rack_reordered_during_the_restore_stops_before_the_next_write_and_latches(self):
        self.assertTrue(self.solo(2, True)["ok"])
        def reorder(args):
            if not args["soloed"]:
                self.rack.row(3)["channel_fingerprint"] = "ff" * 32
        self.rack.on_solo = reorder
        off = self.solo(2, False)
        self.assertEqual((off["outcome"], off["code"]), ("unknown", "CHANNELS_CHANGED"))
        self.assertEqual(self.client.sent("channel.set_mix"), [])
        self.assertIsNotNone(self.writer.latch())

    def test_a_second_doubt_keeps_the_first_latch(self):
        first = self.writer.latch_now({"operation": "first"}, "first doubt")
        second = self.writer.latch_now({"operation": "second \ud83d"}, "second doubt")
        self.assertEqual(second["latch_id"], first["latch_id"])
        latch = self.writer.latch()
        self.assertEqual((latch["operation"], latch["further"][0]["reason"]), ("first", "second doubt"))
        self.assertTrue(self.writer.ack(first["latch_id"])["ok"])

    def test_off_without_memory_is_refused_and_sends_nothing(self):
        off = self.solo(2, False)
        self.assertEqual((off["ok"], off["outcome"], off["code"]), (False, "refused", "NO_SOLO_MEMORY"))
        self.assertEqual(self.client.sent("channel.set_solo"), [])
        other = self.solo(2, True)
        self.assertTrue(other["ok"])
        self.client._peer_identity = (OTHER_SESSION, self.client._peer_identity[1])  # a project reload
        self.assertEqual(self.solo(2, False, session=OTHER_SESSION)["code"], "NO_SOLO_MEMORY")

    def test_second_solo_does_not_overwrite_the_memory(self):
        self.assertTrue(self.solo(2, True)["ok"])
        again = self.solo(3, True)
        self.assertEqual(again["code"], "SOLO_ALREADY_ACTIVE")
        self.assertEqual(self.memory_entries()[SESSION]["states"]["0"], {"muted": False, "solo": False})
        self.assertEqual(len(self.client.sent("channel.set_solo")), 1)

    def test_latch_blocks_before_anything(self):
        self.writer.latch_now({"operation": "x"}, "test")
        result = self.solo(2, True)
        self.assertEqual((result["outcome"], result["code"]), ("refused", "WRITES_LATCHED"))
        self.assertEqual(self.memory_entries(), {})
        self.assertEqual(self.client.sent("channel.set_solo"), [])

    def test_refused_raw_solo_forgets_the_memory(self):
        self.client.write_mode = False
        result = self.solo(2, True)
        self.assertEqual((result["ok"], result["outcome"], result["code"]), (False, "refused", "WRITE_MODE_OFF"))
        self.assertEqual(self.memory_entries(), {})
        self.assertIsNone(self.writer.latch())

    def test_unknown_raw_solo_latches_and_keeps_the_memory(self):
        self.client.writes["channel.set_solo"] = TimeoutError("no answer")
        result = self.solo(2, True)
        self.assertEqual((result["ok"], result["outcome"]), (False, "unknown"))
        self.assertIsNotNone(self.writer.latch())
        self.assertIn(SESSION, self.memory_entries())
        self.assertEqual(len(self.client.sent("channel.set_solo")), 1)

    def test_the_whole_composite_runs_inside_the_shared_mutation_lock(self):
        held = lambda: write._HELD["depth"] > 0
        seen = []
        self.rack.on_solo = lambda args: seen.append(held())   # inside the raw solo write
        original = self.client.reads["channels.list"]
        self.client.reads["channels.list"] = lambda args: (seen.append(held()), original(args))[1]
        self.assertTrue(self.solo(2, True)["ok"])
        self.assertTrue(seen and all(seen), "every read and write of the composite happens while the lock is held")
        self.assertFalse(held())
        self.assertTrue(self.solo(2, False)["ok"])
        self.assertFalse(held())

    def test_busy_while_another_thread_holds_the_lock(self):
        held, release = threading.Event(), threading.Event()

        def holder():
            with self.writer.mutation():
                held.set()
                release.wait(5)
        thread = threading.Thread(target=holder)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(5))
        with mock.patch.object(write, "MUTATION_WAIT_S", 0.3):
            result = self.solo(2, True)
        self.assertEqual((result["ok"], result["outcome"], result["code"]), (False, "refused", "BUSY"))
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.memory_entries(), {})
        release.set()
        thread.join()

    def test_a_write_from_another_thread_cannot_interleave_with_the_composite(self):
        entered, gate = threading.Event(), threading.Event()

        def slow_solo(args):
            entered.set()
            gate.wait(5)
        self.rack.on_solo = slow_solo
        results = {}
        thread = threading.Thread(target=lambda: results.setdefault("solo", self.solo(2, True)))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(gate.set)
        self.assertTrue(entered.wait(5))
        with mock.patch.object(write, "MUTATION_WAIT_S", 0.3):
            other = self.writer.write("channel.mix", {"channel": 0, "index_scope": "global", "muted": True}, SESSION,
                                      {"channel_fingerprint": "00" * 32, "muted": True}, tool="fl_set")
        self.assertEqual((other["outcome"], other["code"]), ("refused", "BUSY"))
        gate.set()
        thread.join()
        self.assertTrue(results["solo"]["ok"], results["solo"])
        self.assertEqual(self.client.sent("channel.set_mix"), [])

    def test_restore_write_failure_latches(self):
        self.assertTrue(self.solo(2, True)["ok"])
        self.client.writes["channel.set_mix"] = TimeoutError("no answer")
        result = self.solo(2, False)
        self.assertEqual((result["ok"], result["outcome"], result["code"]), (False, "unknown", "RESTORE_FAILED"))
        self.assertIsNotNone(self.writer.latch())
        self.assertEqual(result["latch_id"], self.writer.latch()["latch_id"])
        self.assertIn(SESSION, self.memory_entries())
        self.assertEqual(len(self.client.sent("channel.set_mix")), 1)

    def test_final_state_mismatch_latches(self):
        self.assertTrue(self.solo(2, True)["ok"])
        original = self.rack.set_solo

        def odd(args):
            result = original(args)
            self.rack.row(3)["solo"] = 1
            return result
        self.client.writes["channel.set_solo"] = odd
        result = self.solo(2, False)
        self.assertEqual((result["ok"], result["code"], result["differing_channels"]), (False, "SOLO_STATE_MISMATCH", ["3"]))
        self.assertIsNotNone(self.writer.latch())
        self.assertIn(SESSION, self.memory_entries())

    def test_session_mismatch_and_bad_arguments(self):
        self.assertEqual(self.solo(2, True, session=OTHER_SESSION)["code"], "SESSION_CHANGED")
        self.assertEqual(self.memory_entries(), {})
        self.assertEqual(self.solo(99, True)["code"], "CHANNEL_NOT_FOUND")
        self.assertEqual(self.solo("2", True)["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.solo(2, "yes")["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.solo(2, True, session=None)["code"], "GUARD_MISSING")
        self.assertEqual(self.client.sent("channel.set_solo"), [])

    def test_unreadable_memory_fails_closed(self):
        self.memory.parent.mkdir(parents=True, exist_ok=True)
        self.memory.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.solo(2, True)["code"], "MEMORY_UNREADABLE")
        self.assertEqual(self.solo(2, False)["code"], "MEMORY_UNREADABLE")
        self.assertEqual(self.client.sent("channel.set_solo"), [])

    def test_through_fl_set(self):
        on = tools.fl_set("channel.solo_safe", {"channel": 2, "soloed": True}, SESSION, writer=self.writer)
        self.assertTrue(on["ok"], on)
        self.assertEqual(on["operation"], composite.OPERATION)
        off = tools.fl_set("channel.solo_safe", {"channel": 2, "soloed": False}, SESSION, writer=self.writer)
        self.assertTrue(off["ok"], off)
        for bad, code in (({"channel": 2, "soloed": True, "x": 1}, "INVALID_ARGUMENT"),
                          ({"channel": 2}, "INVALID_ARGUMENT"), ("no", "INVALID_ARGUMENT")):
            self.assertEqual(tools.fl_set("channel.solo_safe", bad, SESSION, writer=self.writer)["code"], code)
        self.assertEqual(tools.fl_set("channel.solo_safe", {"channel": 2, "soloed": True}, SESSION,
                                      {"channel_fingerprint": "a" * 64}, writer=self.writer)["code"], "GUARD_FORBIDDEN")


class TestEvidenceFloorStaysInternal(WriterCase):
    ARGS = {"channel": 0, "index_scope": "global", "soloed": True}
    BEFORE = {"channel_fingerprint": "00" * 32}   # the fingerprint of channel 0 in the Rack fake

    def setUp(self):
        super().setUp()
        self.rack = Rack(self.client)

    def test_documented_operation_is_refused_by_default_and_through_the_tool(self):
        for call in (lambda: self.writer.write("channel.solo", self.ARGS, SESSION, self.BEFORE),
                     lambda: tools.fl_set("channel.solo", self.ARGS, SESSION, self.BEFORE, writer=self.writer)):
            receipt = call()
            self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "EVIDENCE_TOO_LOW"))
        self.assertEqual(self.client.sent("channel.set_solo"), [])

    def test_allow_documented_for_is_limited_to_the_solo_command(self):
        ok = self.writer.write("channel.solo", self.ARGS, SESSION, self.BEFORE, allow_documented_for="channel.set_solo")
        self.assertEqual(ok["outcome"], "applied")
        for operation, args, before in (
                ("channel.trigger_note", {"channel": 0, "index_scope": "global", "note": 60, "velocity": 100},
                 self.BEFORE),
                ("arrangement.add_markers", {"markers": [{"time_ticks": 0, "name": "m"}]}, None)):
            receipt = self.writer.write(operation, args, SESSION, before, allow_documented_for="channel.set_solo")
            self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "DOCUMENTED_NOT_ALLOWED"), operation)
            receipt = self.writer.write(operation, args, SESSION, before, allow_documented_for=operation)
            self.assertEqual(receipt["code"], "DOCUMENTED_NOT_ALLOWED", operation)  # not in the allowed set
        mixed = self.writer.write("channel.mix", {"channel": 0, "index_scope": "global", "muted": True}, SESSION,
                                  self.BEFORE, allow_documented_for="channel.set_solo")
        self.assertEqual(mixed["code"], "DOCUMENTED_NOT_ALLOWED")  # right word, wrong command
        self.assertEqual(self.client.sent("channel.trigger_note"), [])
        self.assertEqual(self.client.sent("channel.set_mix"), [])

    def test_min_evidence_sets_the_floor_for_in_process_callers_only(self):
        # channel.trigger_note passed the acceptance run on 16.11.2026; the raw channel.solo is still documented
        args = self.ARGS
        self.assertEqual(self.writer.write("channel.solo", args, SESSION, self.BEFORE)["code"], "EVIDENCE_TOO_LOW")
        self.assertEqual(self.writer.write("channel.solo", args, SESSION, self.BEFORE,
                                           min_evidence="nonsense")["code"], "INVALID_ARGUMENT")
        receipt = self.writer.write("channel.solo", args, SESSION, self.BEFORE, min_evidence="documented")
        self.assertEqual((receipt["outcome"], receipt["evidence_floor"]), ("applied", "documented"))
        self.assertEqual(len(self.client.sent("channel.set_solo")), 1)

    def test_no_mcp_tool_can_pass_them(self):
        for function in (tools.fl_set, tools.fl_patterns, tools.fl_transport, tools.fl_save_version,
                         tools.fl_write_mode, tools.fl_open_project, tools.fl_edit_project, tools.fl_apply):
            names = set(inspect.signature(function).parameters)
            self.assertFalse(names & {"min_evidence", "allow_documented_for"}, function.__name__)
        for tool in asyncio.run(server.build_server().list_tools()):
            self.assertFalse(set(tool.input_schema.get("properties", {})) & {"min_evidence", "allow_documented_for"},
                             tool.name)
        for module in (tools, server):  # the tool layer never names either keyword
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn("min_evidence", source, module.__name__)
            self.assertNotIn("allow_documented_for", source, module.__name__)
        # a caller cannot smuggle them in through the operation arguments
        for key in ("min_evidence", "allow_documented_for"):
            receipt = tools.fl_set("channel.trigger_note", dict({"channel": 0, "index_scope": "global", "note": 60,
                                                                 "velocity": 100}, **{key: "documented"}),
                                   SESSION, self.BEFORE, writer=self.writer)
            self.assertEqual(receipt["outcome"], "refused")
        self.assertEqual(self.client.sent("channel.trigger_note"), [])
        self.assertEqual(write.DOCUMENTED_ALLOWED, frozenset({"channel.set_solo", "automation.record_value"}))


if __name__ == "__main__":
    unittest.main()
