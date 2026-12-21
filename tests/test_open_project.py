"""Tests for fl_open_project (fl_studio.open_project, providers/launcher): fake bridge, fake runner, no FL."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import asyncio
import json
import os
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from fl_studio import registry, server, session_binding, tools, write
from fl_studio.flp.format import Project
from fl_studio.providers import launcher, midi

OLD, NEW, SOURCE = "a" * 32, "b" * 32, write.write_rules.source_sha256()
LIVE = {"always": lambda: True, "fl_running": lambda: True, "bridge_importable": lambda: True,
        "fl_executable_found": lambda: True}
EXE = Path("C:/fake/FL64.exe")


def flp_bytes(tempo=128.0, names=("Kick", "Snare"), pattern=1, types=None, tracks=None) -> bytes:
    events = [(156, int(tempo * 1000).to_bytes(4, "little"))]
    for index, name in enumerate(names):
        kind = (types or {}).get(index, 2)
        events += [(64, struct.pack("<H", index)), (21, bytes([kind])), (203, name.encode("utf-16-le") + b"\0\0")]
    events.append((65, struct.pack("<H", pattern)))
    for number, name in (tracks or {}).items():  # renamed playlist tracks: record 238 (id, ..., enabled at 12), label 239
        events += [(238, struct.pack("<I", number) + bytes(9)), (239, name.encode("utf-16-le") + b"\0\0")]
    return Project(0, len(names), 96, events).serialize()


class FakeBridge:
    """Answers reads like MidiBridge.read; a later 'load' swaps the session and project."""

    def __init__(self):
        self.fp = OLD
        self.project = {"unsaved_changes": 0, "playing": 0, "recording": 0, "safe_to_edit": True, "tempo_bpm": 90.0,
                        "ppq": 96, "channel_count": 5, "pattern_count": 3, "project_title": "scratch-a"}
        self.channels = [{"index": 0, "name": "Old"}]
        self.playlist = [{"track": 1, "name": "Track 1"}]
        self.reads, self.down = [], False
        self.session_for = {}          # command -> session the answer claims (to simulate drift)
        self.explode_after_load = False
        self.project_script = []       # project.info answers (dicts) used before the default one

    def load(self, project, channels, playlist=None):
        self.fp, self.project, self.channels = NEW, project, channels
        if playlist is not None:
            self.playlist = playlist

    def read(self, command, args=None):
        self.reads.append(command)
        if self.down:
            raise midi.BridgeError("NOT_CONNECTED", "no bridge", "failed")
        if self.explode_after_load and self.fp == NEW:
            raise RuntimeError("seam exploded")
        session = {"session_fingerprint": self.session_for.get(command, self.fp)}
        if command == "ping":
            return {"result": {"pong": True}, "session": session}
        if command == "project.info":
            return {"result": dict(self.project_script.pop(0) if self.project_script else self.project),
                    "session": session}
        if command == "channels.list":
            return {"result": {"channel_count": len(self.channels), "channels": list(self.channels)},
                    "session": session}
        if command == "playlist.list":
            return {"result": {"track_count": len(self.playlist), "tracks": list(self.playlist)}, "session": session}
        raise AssertionError(command)

    def write(self, command, args=None):
        raise AssertionError("fl_open_project must never send a bridge write")


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.bridge = FakeBridge()
        self.writer = write.GuardedWriter(self.bridge, workspace=self.root, predicates=LIVE,
                                          expected_source_sha256=SOURCE, clock=lambda: "2026-11-14T00:00:00.000000Z")
        self.file = self.root / "projects" / "_live-tests" / "b.flp"
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(flp_bytes())
        self.now, self.sleeps, self.launches = 0.0, [], []
        self.switch_after = 2            # polls until the "load" is visible; None = never
        self.loaded = ({"unsaved_changes": 0, "playing": 0, "recording": 0, "safe_to_edit": True, "tempo_bpm": 128.0,
                        "ppq": 96, "channel_count": 2, "pattern_count": 4, "project_title": "b"},
                       [{"index": 0, "name": "Kick"}, {"index": 1, "name": "Snare"}])

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        if self.switch_after is not None and len(self.sleeps) >= self.switch_after and self.launches:
            self.bridge.load(*self.loaded)

    def runner(self, argv):
        self.launches.append(argv)
        return 4242

    def call(self, path=None, session=OLD, allow_start=False, *, running=True, exe=EXE, **kw):
        return tools.fl_open_project(
            str(path or self.file), session, allow_start, root=self.root, writer=self.writer, bridge=self.bridge,
            runner=kw.pop("runner", self.runner), sleep=lambda s: self.sleep(s), clock=lambda: self.now,
            fl_running=lambda: running, find_exe=lambda: exe, predicates=LIVE, **kw)

    @property
    def log(self):
        path = self.root / "state" / "write-log.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def assertRefused(self, receipt, code):
        self.assertEqual((receipt["outcome"], receipt.get("code"), receipt["ok"]), ("refused", code, False), receipt)
        self.assertEqual(self.launches, [])
        self.assertIsNone(self.writer.latch())
        self.assertEqual(self.log[-1]["code"], code)


class TestOpen(Case):
    def test_running_clean_project_is_opened_with_a_matching_signature_but_no_identity_proof(self):
        receipt = self.call()
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["new_session_fingerprint"]),
                         ("applied", None, NEW))
        self.assertEqual((receipt["identity_proof"], receipt["signature_match"]), ("none", True))
        self.assertIn("indistinguishable", receipt["identity_note"])
        self.assertEqual(self.launches, [[str(EXE), str(self.file)]])
        self.assertEqual(self.sleeps, [2.0, 2.0])
        self.assertEqual(receipt["before"]["safe_to_edit"], True)
        checks = {row["check"]: row for row in receipt["comparison"]}
        self.assertEqual((checks["tempo_bpm"]["ok"], checks["channel_count"]["ok"], checks["channel_names"]["ok"],
                          checks["ppq"]["ok"]), (True, True, True, True))
        self.assertFalse(checks["pattern_count"]["required"])
        self.assertIn("write mode", receipt["note"])
        self.assertIsNone(self.writer.latch())
        self.assertEqual(len(self.log), 1)
        self.assertEqual((self.log[0]["kind"], self.log[0]["operation"]), ("project_open", "fl.project.open"))

    def test_an_applied_load_with_a_signature_match_records_the_session_binding(self):
        self.assertIsNone(session_binding.bound_path(self.writer.state_dir, NEW))
        receipt = self.call()
        self.assertTrue(receipt["ok"], receipt)
        self.assertIs(receipt["session_binding_recorded"], True)
        self.assertEqual(session_binding.bound_path(self.writer.state_dir, NEW), self.file.resolve())
        self.assertIsNone(session_binding.bound_path(self.writer.state_dir, OLD))

    def test_a_differing_project_records_nothing(self):
        self.loaded[0]["tempo_bpm"] = 100.0
        receipt = self.call()
        self.assertEqual(receipt["code"], "LOADED_PROJECT_DIFFERS")
        self.assertNotIn("session_binding_recorded", receipt)
        self.assertIsNone(session_binding.bound_path(self.writer.state_dir, NEW))
        self.assertFalse((self.writer.state_dir / session_binding.FILE_NAME).exists())

    def test_a_load_that_is_never_observed_records_nothing(self):
        self.switch_after = None
        receipt = self.call(poll_interval_s=2.0, poll_timeout_s=10.0)
        self.assertEqual(receipt["outcome"], "unknown")
        self.assertNotIn("session_binding_recorded", receipt)
        self.assertFalse((self.writer.state_dir / session_binding.FILE_NAME).exists())

    def test_an_exception_after_the_launch_records_nothing(self):
        with mock.patch("fl_studio.open_project.compare_loaded", side_effect=ValueError("bad table")):
            receipt = self.call()
        self.assertEqual(receipt["code"], "POST_LAUNCH_ERROR")
        self.assertFalse((self.writer.state_dir / session_binding.FILE_NAME).exists())

    def test_a_recording_failure_does_not_turn_the_load_into_an_error(self):
        with mock.patch.object(session_binding, "record", side_effect=OSError("disk full")):
            receipt = self.call()
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual((receipt["outcome"], receipt["signature_match"]), ("applied", True))
        self.assertIs(receipt["session_binding_recorded"], False)
        self.assertIn("OSError", receipt["session_binding_error"])
        self.assertIsNone(self.writer.latch())

    def test_loaded_project_that_differs_is_not_verified_and_latches(self):
        self.loaded[0]["tempo_bpm"] = 100.0
        receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["ok"], receipt["signature_match"]),
                         ("applied", False, False, False))
        self.assertEqual(receipt["code"], "LOADED_PROJECT_DIFFERS")
        self.assertIsNotNone(self.writer.latch())
        self.assertEqual(receipt["latch_id"], self.writer.latch()["latch_id"])

    def test_missing_channel_name_fails_the_comparison(self):
        self.loaded = (self.loaded[0], [{"index": 0, "name": "Kick"}, {"index": 1, "name": "Other"}])
        receipt = self.call()
        row = next(r for r in receipt["comparison"] if r["check"] == "channel_names")
        self.assertFalse(row["ok"])
        self.assertIn("Snare", row["note"])
        self.assertIs(receipt["verified"], False)

    def test_fingerprint_never_changes_is_unknown_and_latches(self):
        self.switch_after = None
        receipt = self.call(poll_interval_s=2.0, poll_timeout_s=10.0)
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", "LOAD_NOT_OBSERVED", False))
        self.assertEqual(len(self.sleeps), 5)  # bounded: 10 s at 2 s
        self.assertEqual(len(self.launches), 1)  # never launched twice
        self.assertIsNotNone(self.writer.latch())
        self.assertEqual(self.call()["code"], "WRITES_LATCHED")  # and the next attempt is blocked
        self.assertEqual(len(self.launches), 1)

    def test_bridge_down_during_load_keeps_polling_then_succeeds(self):
        original = self.sleep
        self.bridge.down = False

        def sleep(seconds):
            original(seconds)
            self.bridge.down = len(self.sleeps) < 3  # down after the launch for two polls
        self.sleep = sleep
        self.switch_after = 3
        receipt = self.call()
        self.assertTrue(receipt["ok"], receipt)
        self.assertGreaterEqual(len(self.sleeps), 3)

    def test_dirty_project_refused(self):
        self.bridge.project["unsaved_changes"] = 1
        self.assertRefused(self.call(), "PROJECT_DIRTY")

    def test_playing_or_recording_refused(self):
        self.bridge.project["playing"] = 1
        self.assertRefused(self.call(), "TRANSPORT_BUSY")
        self.bridge.project.update(playing=0, recording=True)
        self.assertEqual(self.call()["code"], "TRANSPORT_BUSY")

    def test_unreported_state_refused(self):
        self.bridge.project["unsaved_changes"] = None
        self.assertRefused(self.call(), "PROJECT_STATE_UNKNOWN")

    def test_session_guard(self):
        self.assertRefused(self.call(session=NEW), "SESSION_CHANGED")
        self.assertEqual(self.call(session=None)["code"], "GUARD_MISSING")
        self.assertEqual(self.call(session="xyz")["code"], "GUARD_INVALID")

    def test_latch_blocks(self):
        self.writer.latch_now({"operation": "x"}, "test")
        receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "WRITES_LATCHED"))
        self.assertEqual(self.launches, [])

    def test_bridge_read_failure_refuses(self):
        self.bridge.down = True
        self.assertRefused(self.call(), "PREREAD_FAILED")

    def test_fl_not_running(self):
        self.assertRefused(self.call(running=False), "FL_NOT_RUNNING")
        self.assertEqual(self.bridge.reads, [])  # no bridge access at all

    def test_start_allowed_when_fl_is_closed(self):
        original, self.bridge.down = self.sleep, True  # FL is closed: the bridge answers only after the load

        def sleep(seconds):
            original(seconds)
            self.bridge.down = self.bridge.fp != NEW
        self.sleep = sleep
        receipt = self.call(running=False, allow_start=True, session=None)
        self.assertTrue(receipt["ok"], receipt)
        self.assertFalse(receipt["fl_was_running"])
        self.assertEqual(len(self.launches), 1)

    def test_launch_failure_is_a_refusal(self):
        def boom(argv):
            raise OSError("nope")
        receipt = self.call(runner=boom)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "LAUNCH_FAILED"))
        self.assertIsNone(self.writer.latch())

    def test_executable_missing(self):
        self.assertRefused(self.call(exe=None), "FL_EXECUTABLE_NOT_FOUND")

    def test_no_route_without_predicate(self):
        result = tools.fl_open_project(str(self.file), OLD, writer=self.writer, bridge=self.bridge, root=self.root,
                                       predicates=dict(LIVE, fl_executable_found=lambda: False))
        self.assertEqual((result["ok"], result["code"]), (False, "NO_ROUTE"))
        self.assertEqual(self.launches, [])

    def test_allow_start_must_be_bool(self):
        self.assertRefused(self.call(allow_start="yes"), "INVALID_ARGUMENT")

    # ------------------------------------------------------------ identity: a signature is not a proof
    def test_a_foreign_project_with_the_same_signature_is_never_verified_true(self):
        """Another project with the same tempo, ppq, channel names and count: FL exposes no path, so the receipt must
        not claim identity (the old comparison said verified=true here)."""
        foreign = ({"unsaved_changes": 0, "playing": 0, "recording": 0, "safe_to_edit": True, "tempo_bpm": 128.0,
                    "ppq": 96, "channel_count": 2, "pattern_count": 40, "project_title": "someone else's song"},
                   [{"index": 0, "name": "Kick"}, {"index": 1, "name": "Snare"}])
        self.loaded = foreign
        receipt = self.call()
        self.assertIsNot(receipt["verified"], True)
        self.assertIsNone(receipt["verified"])
        self.assertEqual((receipt["identity_proof"], receipt["signature_match"]), ("none", True))
        self.assertIn("a copy of the file with the same content is indistinguishable", receipt["identity_note"])
        self.assertTrue(receipt["ok"], "applied and not contradicted, but explicitly unproven")

    def test_ppq_difference_is_a_mismatch(self):
        self.loaded[0]["ppq"] = 192
        receipt = self.call()
        self.assertEqual((receipt["verified"], receipt["signature_match"]), (False, False))
        self.assertIsNotNone(self.writer.latch())

    def test_channel_order_matters(self):
        self.loaded = (self.loaded[0], [{"index": 0, "name": "Snare"}, {"index": 1, "name": "Kick"}])
        receipt = self.call()
        row = next(r for r in receipt["comparison"] if r["check"] == "channel_names")
        self.assertFalse(row["ok"])
        self.assertIn("order", row["note"])
        self.assertIs(receipt["verified"], False)

    def test_layer_channel_type_is_compared_other_codes_are_not(self):
        self.file.write_bytes(flp_bytes(types={0: 3}))
        self.loaded = (self.loaded[0], [{"index": 0, "name": "Kick", "type": 0}, {"index": 1, "name": "Snare", "type": 2}])
        receipt = self.call()
        self.assertIs(receipt["verified"], False)
        self.assertEqual(next(r for r in receipt["comparison"] if r["check"] == "channel_types")["ok"], False)
        self.setUp()
        self.file.write_bytes(flp_bytes(types={0: 3}))
        self.loaded = (self.loaded[0], [{"index": 0, "name": "Kick", "type": 3}, {"index": 1, "name": "Snare", "type": 4}])
        self.assertIsNone(self.call()["verified"])

    def test_renamed_playlist_tracks_are_compared(self):
        self.file.write_bytes(flp_bytes(tracks={1: "Drums"}))
        self.bridge.playlist = [{"track": 1, "name": "Track 1"}]
        self.loaded = (self.loaded[0], self.loaded[1], [{"track": 1, "name": "Track 1"}])
        receipt = self.call()
        self.assertIs(receipt["verified"], False)
        self.assertIn("playlist.list", self.bridge.reads)
        self.setUp()
        self.file.write_bytes(flp_bytes(tracks={1: "Drums"}))
        self.loaded = (self.loaded[0], self.loaded[1], [{"track": 1, "name": "Drums"}])
        receipt = self.call()
        self.assertEqual((receipt["verified"], receipt["signature_match"]), (None, True))

    def test_no_playlist_read_when_the_file_names_no_track(self):
        self.call()
        self.assertNotIn("playlist.list", self.bridge.reads)

    # ------------------------------------------------------------ consistency of the observed session
    def test_reads_of_the_new_session_must_agree_on_the_fingerprint(self):
        self.bridge.session_for["channels.list"] = "c" * 32   # the channel read claims another session
        receipt = self.call(poll_timeout_s=6.0)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "LOAD_NOT_OBSERVED"))
        self.assertEqual(receipt["last_error"]["code"], "SESSION_INCONSISTENT")
        self.assertIsNotNone(self.writer.latch())

    def test_closing_ping_must_agree_too(self):
        reads = []
        original = self.bridge.read

        def read(command, args=None):
            answer = original(command, args)
            reads.append(command)
            if command == "ping" and reads.count("ping") >= 4 and self.bridge.fp == NEW:
                answer = {"result": answer["result"], "session": {"session_fingerprint": "d" * 32}}
            return answer
        self.bridge.read = read
        receipt = self.call(poll_timeout_s=4.0)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "LOAD_NOT_OBSERVED"))

    # ------------------------------------------------------------ failures after the launch are unknown
    def test_exception_after_launch_is_unknown_and_latches(self):
        original = self.runner

        def runner(argv):
            pid = original(argv)
            self.bridge.explode_after_load = True
            self.bridge.load(*self.loaded)
            return pid
        receipt = self.call(runner=runner)
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", "POST_LAUNCH_ERROR", False))
        self.assertIn("RuntimeError", receipt["message"])
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(receipt["latch_id"], self.writer.latch()["latch_id"])
        self.assertEqual(self.log[-1]["outcome"], "unknown")

    def test_comparator_error_after_launch_is_unknown_and_latches(self):
        with mock.patch("fl_studio.open_project.compare_loaded", side_effect=ValueError("bad table")):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", "POST_LAUNCH_ERROR", False))
        self.assertIsNotNone(self.writer.latch())

    def test_a_failed_read_that_never_recovers_is_unknown_not_a_refusal(self):
        original = self.sleep

        def sleep(seconds):
            original(seconds)
            self.bridge.down = True       # the bridge answers nothing after the launch
        self.sleep = sleep
        receipt = self.call(poll_timeout_s=6.0)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "LOAD_NOT_OBSERVED"))
        self.assertIsNotNone(self.writer.latch())

    # ------------------------------------------------------------ the pre-launch reads
    def test_project_read_from_another_session_refuses(self):
        self.bridge.session_for["project.info"] = NEW
        self.assertRefused(self.call(), "SESSION_CHANGED")

    def test_safe_to_edit_must_be_a_true_flag(self):
        # Live FL reports safe_to_edit as the int 1 (seen 2026-11-14), so 1 counts as true and 0 as false;
        # anything that is not a boolean or exactly 0/1 is an unknown state.
        self.bridge.project["safe_to_edit"] = 1
        self.assertEqual(self.call()["outcome"], "applied")
        for value, code in ((False, "NOT_SAFE_TO_EDIT"), (0, "NOT_SAFE_TO_EDIT"), (None, "PROJECT_STATE_UNKNOWN"),
                            (2, "PROJECT_STATE_UNKNOWN"), (1.0, "PROJECT_STATE_UNKNOWN"),
                            ("yes", "PROJECT_STATE_UNKNOWN")):
            with self.subTest(value=value):
                self.setUp()
                self.bridge.project["safe_to_edit"] = value
                self.assertRefused(self.call(), code)

    def test_the_project_is_read_again_immediately_before_the_launch(self):
        dirty = dict(self.bridge.project, unsaved_changes=1)
        self.bridge.project_script = [dict(self.bridge.project), dirty]   # clean at the first read, dirty at the second
        self.assertRefused(self.call(), "PROJECT_DIRTY")
        self.assertEqual(self.bridge.reads.count("project.info"), 2)

    # ------------------------------------------------------------ one lock for every mutating path
    def test_a_second_open_and_a_write_are_refused_busy_while_an_open_is_in_progress(self):
        gate, started = threading.Event(), threading.Event()
        original = self.runner

        def slow(argv):
            started.set()
            gate.wait(5)
            return original(argv)
        results = {}
        with mock.patch.object(write, "MUTATION_WAIT_S", 0.3):
            first = threading.Thread(target=lambda: results.setdefault("first", self.call(runner=slow)))
            first.start()
            self.addCleanup(first.join)
            self.addCleanup(gate.set)
            self.assertTrue(started.wait(5))
            second = self.call()
            self.assertEqual((second["outcome"], second["code"]), ("refused", "BUSY"))
            attempt = self.writer.write("mixer.volume", {"track": 3, "value": 0.5}, OLD,
                                        {"value": 0.8, "mixer_target": {"track_index": 3, "name": "k", "color_rgba": 1}})
            self.assertEqual((attempt["outcome"], attempt["code"]), ("refused", "BUSY"))
            self.assertEqual(self.writer.set_write_mode(True, OLD)["code"], "BUSY")
            self.assertEqual(self.writer.ack("0" * 32)["code"], "BUSY")
            gate.set()
            first.join()
        self.assertTrue(results["first"]["ok"], results["first"])
        self.assertEqual(len(self.launches), 1, "exactly one launch")
        self.assertEqual([line.get("code") for line in self.log if line["kind"] == "project_open"], ["BUSY", None])

    def test_a_latch_set_while_the_open_waits_for_the_lock_stops_the_open(self):
        holding, release = threading.Event(), threading.Event()

        def holder():
            with self.writer.mutation():
                holding.set()
                release.wait(5)
                self.writer.latch_now({"operation": "fl.write.x"}, "a write left a doubt")
        thread = threading.Thread(target=holder)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(holding.wait(5))
        results = {}
        waiter = threading.Thread(target=lambda: results.setdefault("open", self.call()))
        waiter.start()
        release.set()
        waiter.join()
        thread.join()
        self.assertEqual((results["open"]["outcome"], results["open"]["code"]), ("refused", "WRITES_LATCHED"))
        self.assertEqual(self.launches, [])

    def test_the_lock_is_released_after_every_open(self):
        self.call()
        self.assertEqual(write._HELD["depth"], 0)
        self.call(path=self.root / "none.flp")
        self.assertEqual(write._HELD["depth"], 0)


def big_playlist(named: dict, total: int = 500) -> list:
    """A live playlist of ``total`` tracks (about 55 KB as JSON): the renamed tracks first, then default ones."""
    rows = [{"track": number, "name": name, "color": 0, "enabled": 1} for number, name in sorted(named.items())]
    rows += [{"track": number, "name": f"Track {number}", "color": 0, "enabled": 1, "note": "x" * 50}
             for number in range(len(rows) + 1, total + 1)]
    return rows


class TestLargePlaylist(Case):
    """Regression (found live 2026-11-15): fl_state cuts replies above max_chars into a view, and the internal
    content-signature read of the playlist got that view (tracks as {length, first, omitted}), so renamed playlist
    tracks looked missing. The internal reads must see the whole reply."""
    NAMED = {n: name for n, name in enumerate(["Kick", "Clap", "Hat", "Bass", "Chords", "Hook", "Fx", "Snare"], 1)}

    def setUp(self):
        super().setUp()
        self.file.write_bytes(flp_bytes(tracks=self.NAMED))
        self.bridge.playlist = big_playlist(self.NAMED)
        self.assertGreater(len(json.dumps(self.bridge.playlist)), 50_000)

    def test_open_matches_the_signature_on_a_playlist_larger_than_the_default_limit(self):
        receipt = self.call()
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["signature_match"]), ("applied", None, True))
        row = next(r for r in receipt["comparison"] if r["check"] == "playlist_track_names")
        self.assertTrue(row["ok"], row)
        self.assertEqual(row["live"], self.NAMED)
        self.assertIsNone(self.writer.latch())

    def test_a_really_renamed_track_still_fails_on_the_big_playlist(self):
        self.bridge.playlist = big_playlist({**self.NAMED, 3: "Other"})
        receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["code"]),
                         ("applied", False, "LOADED_PROJECT_DIFFERS"))
        self.assertIsNotNone(self.writer.latch())


class TestPathRules(Case):
    def test_outside_workspace(self):
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / "x.flp"
            outside.write_bytes(flp_bytes())
            self.assertRefused(self.call(path=outside), "PATH_OUTSIDE_WORKSPACE")

    def test_not_flp_missing_or_bad_header(self):
        (self.root / "a.txt").write_text("x")
        self.assertRefused(self.call(path=self.root / "a.txt"), "INVALID_ARGUMENT")
        self.assertEqual(self.call(path=self.root / "none.flp")["code"], "FILE_NOT_FOUND")
        bad = self.root / "bad.flp"
        bad.write_bytes(b"RIFFxxxx")
        self.assertEqual(self.call(path=bad)["code"], "FLP_INVALID")
        trunc = self.root / "trunc.flp"
        trunc.write_bytes(b"FLhd\x06\x00\x00\x00")
        self.assertEqual(self.call(path=trunc)["code"], "FLP_INVALID")
        self.assertEqual(self.launches, [])


class TestLauncherAndServer(unittest.TestCase):
    def test_find_fl_executable_reuses_the_render_module(self):
        spr = mock.Mock()
        spr.resolve_fl_studio_path.return_value = ("windows", Path("C:/x/FL64.exe"))
        with mock.patch("fl_studio.providers.render._load_spr", return_value=spr):
            self.assertEqual(launcher.find_fl_executable(), Path("C:/x/FL64.exe"))
        with mock.patch("fl_studio.providers.render._load_spr", return_value=None):
            self.assertIsNone(launcher.find_fl_executable())
        spr.resolve_fl_studio_path.side_effect = RuntimeError("not found")
        with mock.patch("fl_studio.providers.render._load_spr", return_value=spr):
            self.assertIsNone(launcher.find_fl_executable())

    def test_launch_is_detached_listed_argv_without_shell_and_not_waited_for(self):
        with mock.patch.dict(os.environ, {"FL_BRIDGE_SANDBOXED": "0"}), \
                mock.patch("fl_studio.providers.launcher.subprocess.Popen") as popen:
            popen.return_value.pid = 77
            self.assertEqual(launcher.launch(["C:/x/FL64.exe", "C:/p/a.flp"]), 77)
        args, kwargs = popen.call_args
        self.assertEqual(args[0], ["C:/x/FL64.exe", "C:/p/a.flp"])
        self.assertIs(kwargs["shell"], False)
        popen.return_value.wait.assert_not_called()

    def test_launch_refused_in_the_sandboxed_environment(self):
        with mock.patch.dict(os.environ, {"FL_BRIDGE_SANDBOXED": "1"}), \
                mock.patch("fl_studio.providers.launcher.subprocess.Popen") as popen:
            with self.assertRaises(OSError):
                launcher.launch(["x"])
            popen.assert_not_called()

    def test_registry_and_server(self):
        op = next(o for o in registry.operations() if o.name == "fl.project.open")
        self.assertEqual((op.tool, op.routes[0].provider, op.routes[0].evidence, op.routes[0].requires),
                         ("fl_open_project", "process", "native_test", ("fl_executable_found",)))
        listed = {t.name: t for t in asyncio.run(server.build_server().list_tools())}
        tool = listed["fl_open_project"]
        self.assertTrue(tool.annotations.destructive_hint)
        self.assertEqual(tool.input_schema["required"], ["path"])
        self.assertEqual(set(tool.input_schema["properties"]), {"path", "session_fingerprint", "allow_start"})


if __name__ == "__main__":
    unittest.main()
