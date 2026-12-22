"""Tests for fl_edit_project (fl_studio.edit_loop): fake bridge, fake launcher, real builder and verify on temp copies
of the real template FLP (skipped without it). No FL, no MIDI, no process."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import asyncio
import json
import math
import os
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from _paths import TEMPLATE_FLP, needs_template
from fl_studio import edit_loop, registry, server, tools, write
from fl_studio.flp.format import Project
from fl_studio.providers import midi

OLD, NEW, SOURCE = "a" * 32, "b" * 32, write.write_rules.source_sha256()
LIVE = {"always": lambda: True, "fl_running": lambda: True, "bridge_importable": lambda: True,
        "fl_executable_found": lambda: True}
EXE = Path("C:/fake/FL64.exe")
NOW = datetime(2026, 11, 14, 12, 30, 15, tzinfo=timezone.utc)


def live_view(path: Path, unsaved=0):
    """What the bridge would report for the project in ``path``: project.info, channels.list, playlist.list, patterns."""
    flp = Project.parse(path.read_bytes())
    info = flp.channel_info()
    channels = [{"index": index, "name": entry.get("name") or "", "type": entry.get("type")}
                for index, entry in sorted(info.items())]
    project = {"unsaved_changes": unsaved, "playing": 0, "recording": 0, "safe_to_edit": 1, "tempo_bpm": flp.tempo,
               "ppq": flp.ppq, "channel_count": len(channels), "pattern_count": len(flp.patterns()),
               "project_title": path.stem}
    playlist = [{"track": key, "name": value["name"]} for key, value in sorted(flp.playlist_tracks().items())]
    patterns = []
    for number, notes in sorted(flp.patterns().items()):
        span = max((n.position + n.length for n in notes), default=0)
        patterns.append({"pattern": number, "name": f"Pattern {number}",
                         "length": max(1, math.ceil(span / (flp.ppq * 4))) * 4})
    return project, channels, playlist, patterns


class FakeBridge:
    """Reads like MidiBridge.read; ``save_new_version`` copies the active file to ``<stem>_2.flp``; a launch (see
    Case.sleep) 'loads' the edited file: new session, write mode off."""

    def __init__(self, active: Path):
        self.fp, self.active, self.write_mode, self.down = OLD, active, True, False
        self.view = live_view(active)
        self.reads, self.writes, self.held = [], [], []
        self.save_mode = "ok"        # ok | none | two | old | badname | dirty
        self.pattern_override = None  # replace the live pattern rows after the load

    def load(self, path: Path):
        self.fp, self.active, self.write_mode = NEW, path, False
        self.view = live_view(path)
        if self.pattern_override is not None:
            self.view = (*self.view[:3], self.pattern_override)

    def read(self, command, args=None):
        self.reads.append(command)
        self.held.append(write.mutation_held())
        if self.down:
            raise midi.BridgeError("NOT_CONNECTED", "no bridge", "failed")
        session = {"session_fingerprint": self.fp, "bridge_source_sha256": SOURCE}
        project, channels, playlist, patterns = self.view
        if command == "ping":
            return {"result": {"pong": True, "verified_writes_enabled": self.write_mode}, "session": session}
        if command == "project.info":
            return {"result": dict(project), "session": session}
        if command == "channels.list":
            return {"result": {"channel_count": len(channels), "channels": [dict(c) for c in channels]},
                    "session": session}
        if command == "playlist.list":
            return {"result": {"track_count": len(playlist), "tracks": list(playlist)}, "session": session}
        if command == "patterns.list":
            return {"result": {"pattern_count": len(patterns), "patterns": [dict(p) for p in patterns]},
                    "session": session}
        raise AssertionError(command)

    def write(self, command, args=None):
        self.held.append(write.mutation_held())
        self.writes.append((command, dict(args or {})))
        if command != "project.save_new_version":
            raise AssertionError(f"unexpected bridge write {command}")
        folder, stem = self.active.parent, self.active.stem
        if self.save_mode != "none":
            target = folder / f"{stem}_2.flp"
            shutil.copyfile(self.active, target)
            if self.save_mode == "two":
                shutil.copyfile(self.active, folder / f"{stem}_3.flp")
            if self.save_mode == "old":
                os.utime(target, (time.time() - 3600, time.time() - 3600))
            if self.save_mode == "badname":
                target.rename(folder / "other-name.flp")
        dirty = 1 if self.save_mode == "dirty" else 0
        self.view = (dict(self.view[0], unsaved_changes=dirty), *self.view[1:])
        return {"result": {"command": command, "dispatched": True, "project_saved": False},
                "session": {"session_fingerprint": self.fp, "bridge_source_sha256": SOURCE}}


NOTES = [{"start_beats": b, "length_beats": 1, "key": 60 + b, "velocity": 100} for b in range(4)]


@needs_template
class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.folder = self.root / "projects" / "_live-tests"
        self.folder.mkdir(parents=True)
        self.project = self.folder / "song.flp"
        shutil.copyfile(TEMPLATE_FLP, self.project)
        self.flp = Project.parse(self.project.read_bytes())
        names = [entry.get("name") for entry in self.flp.channel_info().values()]
        self.generator = next(entry["name"] for entry in self.flp.channel_info().values()
                              if entry.get("type") == 2 and entry.get("name") and names.count(entry["name"]) == 1)
        self.bridge = FakeBridge(self.project)
        self.writer = write.GuardedWriter(self.bridge, workspace=self.root, predicates=LIVE,
                                          expected_source_sha256=SOURCE, clock=lambda: "2026-11-14T00:00:00.000000Z")
        self.now, self.sleeps, self.launches = 0.0, [], []
        self.load_after = 2           # polls until the "load" shows; None = never
        self.running, self.launch_error = True, None

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        if self.launches and self.load_after is not None and self.launches_polls() >= self.load_after:
            if self.bridge.fp == OLD:
                self.bridge.load(Path(self.launches[-1][1]))

    def launches_polls(self):
        return len(self.sleeps) - self.sleeps_at_launch

    sleeps_at_launch = 0

    def runner(self, argv):
        if self.launch_error:
            raise self.launch_error
        self.bridge.held.append(write.mutation_held())
        self.launches.append(argv)
        self.sleeps_at_launch = len(self.sleeps)
        return 4242

    def request(self, **over):
        item = {"id": "p1", "channel_name": self.generator, "notes": NOTES}
        base = {"project_flp": str(self.project), "patterns": [item],
                "clips": [{"pattern": "p1", "track": 8, "bar_start": 1, "bars": 1}], "dry_run": False}
        base.update(over)
        return base

    def call(self, request=None, session=OLD, **kw):
        return tools.fl_edit_project(
            request if request is not None else self.request(), session, root=self.root, writer=self.writer, bridge=self.bridge,
            runner=self.runner, sleep=self.sleep, clock=lambda: self.now, now=lambda: NOW,
            fl_running=lambda: self.running, find_exe=lambda: EXE, predicates=LIVE,
            save_timeout_s=kw.pop("save_timeout_s", 5.0), **kw)

    def flps(self):
        return sorted(p.name for p in self.folder.glob("*.flp"))

    @property
    def log(self):
        path = self.root / "state" / "write-log.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def assertRefusedBeforeSave(self, receipt, code):
        self.assertEqual((receipt["outcome"], receipt.get("code"), receipt["ok"]), ("refused", code, False), receipt)
        self.assertEqual(self.bridge.writes, [])
        self.assertEqual(self.launches, [])
        self.assertEqual(self.flps(), ["song.flp"])
        self.assertIsNone(self.writer.latch())

    def edited_name(self):
        return "song_2-edit-20261114T123015Z.flp"


class TestHappyPath(Case):
    def test_save_edit_compare_open_and_check(self):
        receipt = self.call()
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["identity_proof"]), ("applied", None, "none"))
        self.assertTrue(receipt["signature_match"])
        self.assertEqual(self.flps(), sorted(["song.flp", "song_2.flp", self.edited_name()]))
        self.assertEqual([name for name, _ in self.bridge.writes], ["project.save_new_version"])
        self.assertEqual(self.bridge.writes[0][1], {"session_fingerprint": OLD})
        edited = self.folder / self.edited_name()
        self.assertEqual(self.launches, [[str(EXE), str(edited)]])
        steps = {s["step"]: s for s in receipt["steps"]}
        for name in ("validate_request", "save_new_version", "locate_saved_file", "live_after_save", "build_edited",
                     "compare_saved_vs_edited", "open_project"):
            self.assertIn(name, steps)
        self.assertEqual(steps["locate_saved_file"]["file"], "song_2.flp")
        self.assertEqual(set(receipt["files"]), {"project_flp", "saved_version", "edited_version"})
        self.assertTrue(all(f["exists"] and len(f["sha256"]) == 64 for f in receipt["files"].values()))
        # the edited file holds the new pattern and one more clip; everything else equals the saved version
        saved, built = (Project.parse((self.folder / n).read_bytes()) for n in ("song_2.flp", self.edited_name()))
        new = max(built.patterns())
        self.assertEqual(new, max(saved.patterns()) + 1)
        self.assertEqual(len(built.patterns()[new]), 4)
        self.assertEqual(len(built.playlist()), len(saved.playlist()) + 1)
        self.assertTrue(receipt["comparison"]["ok"], receipt["comparison"])
        self.assertEqual(receipt["comparison"]["changed_patterns"], [str(new)])
        # the final check: write mode is off after the load, patterns are there
        self.assertEqual(receipt["write_mode_after_load"], "off")
        self.assertTrue(receipt["final_check"]["patterns_ok"])
        lengths = [r for r in receipt["final_check"]["rows"] if "length" in r["check"]]
        self.assertEqual(lengths[0]["expected"], 4)
        self.assertTrue(lengths[0]["ok"])
        self.assertIn("unverified", receipt)
        self.assertTrue(any("notes" in item for item in receipt["unverified"]))
        self.assertIsNone(self.writer.latch())
        kinds = [line["kind"] for line in self.log]
        self.assertIn("project_edit", kinds)
        self.assertEqual(kinds.count("project_open"), 1)

    def test_the_lock_is_held_for_every_bridge_call_launch_and_read(self):
        self.assertFalse(write.mutation_held())
        receipt = self.call()
        self.assertTrue(receipt["ok"], receipt)
        self.assertTrue(self.bridge.held and all(self.bridge.held), "a bridge call or launch ran outside the lock")
        self.assertFalse(write.mutation_held())

    def test_replace_pattern_and_existing_pattern_clip(self):
        slot = min(self.flp.patterns())
        request = self.request(patterns=[{"id": "p1", "channel_name": self.generator, "notes": NOTES,
                                          "replace_pattern": slot}],
                               clips=[{"pattern": slot, "track": 8, "bar_start": 1, "bars": 1}])
        receipt = self.call(request)
        self.assertTrue(receipt["ok"], receipt)
        built = Project.parse((self.folder / self.edited_name()).read_bytes())
        self.assertEqual(len(built.patterns()[slot]), 4)
        self.assertEqual(receipt["comparison"]["changed_patterns"], [str(slot)])
        self.assertEqual(len(built.patterns()), len(self.flp.patterns()))

    def test_replace_playlist_keeps_only_the_new_clips(self):
        receipt = self.call(self.request(replace_playlist=True))
        self.assertTrue(receipt["ok"], receipt)
        built = Project.parse((self.folder / self.edited_name()).read_bytes())
        self.assertEqual(len(built.playlist()), 1)
        self.assertEqual(receipt["comparison"]["clips"]["edited"], 1)


class TestDryRun(Case):
    def test_default_is_a_dry_run_and_touches_nothing(self):
        request = self.request()
        del request["dry_run"]
        receipt = self.call(request, session=None)
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual((receipt["outcome"], receipt["dry_run"]), ("dry_run", True))
        self.assertEqual(self.bridge.reads, [])
        self.assertEqual(self.bridge.writes, [])
        self.assertEqual(self.launches, [])
        self.assertEqual(self.flps(), ["song.flp"])
        self.assertEqual(list(self.root.glob("state/*")), [], "a dry run logs nothing")
        self.assertTrue(receipt["comparison"]["ok"])
        self.assertIn("would_save", receipt["plan"])
        self.assertEqual(receipt["plan"]["changes"]["patterns_added"], 1)

    def test_preview_lists_the_new_notes_and_the_new_clip(self):
        receipt = self.call(self.request(dry_run=True), session=None)
        preview = receipt["preview"]
        [pattern] = preview["patterns"]
        self.assertEqual((pattern["notes_before"], pattern["notes_after"]), (0, len(NOTES)))
        self.assertEqual(pattern["added"]["count"], len(NOTES))
        self.assertEqual(pattern["removed"]["count"], 0)
        self.assertTrue(pattern["added"]["rows"][0].startswith("1:1 "), pattern["added"]["rows"])
        self.assertEqual(preview["clips_added"]["count"], 1)
        self.assertIn("track 8 from 1:1, 1 bars", preview["clips_added"]["rows"][0])
        self.assertEqual(preview["clips_removed"]["count"], 0)

    def test_unknown_channel_lists_the_names_that_exist(self):
        receipt = self.call(self.request(dry_run=True, patterns=[{"id": "p1", "channel_name": "Nope", "notes": NOTES}]))
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "CHANNEL_NOT_FOUND"))
        self.assertIn(self.generator, receipt["file_channel_names"])

    def test_builder_rejections_pass_through(self):
        bad = [{"start_beats": 0.3333, "length_beats": 1, "key": 60}]
        receipt = self.call(self.request(dry_run=True, patterns=[{"id": "p1", "channel_name": self.generator,
                                                                  "notes": bad}]))
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "INVALID_VALUE"))
        self.assertIn("whole ticks", receipt["message"])


class TestValidation(Case):
    def test_request_shapes(self):
        cases = [({"patterns": []}, "INVALID_ARGUMENT"),
                 ({"clips": []}, "NO_CLIPS"),
                 ({"clips": [{"pattern": "zz", "track": 8, "bar_start": 1, "bars": 1}]}, "UNKNOWN_PATTERN_ID"),
                 ({"clips": [{"pattern": "p1", "track": 8}]}, "INVALID_ARGUMENT"),
                 ({"extra": 1}, "INVALID_ARGUMENT"), ({"dry_run": "yes"}, "INVALID_ARGUMENT"),
                 ({"patterns": [{"id": "p1", "channel_name": "x", "notes": NOTES, "replace_pattern": 0}]},
                  "INVALID_ARGUMENT")]
        for over, code in cases:
            with self.subTest(over=over):
                receipt = edit_loop.edit_project(self.request(**over), OLD, root=self.root, writer=self.writer,
                                                 state=lambda s: {}, open_fn=lambda *a: {}, find_exe=lambda: EXE,
                                                 fl_running=lambda: True)
                self.assertEqual((receipt["ok"], receipt["code"]), (False, code))

    def test_tool_layer_checks_arguments_and_route(self):
        self.assertEqual(self.call({"project_flp": "x.flp"})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call([])["code"], "INVALID_ARGUMENT")
        no_exe = tools.fl_edit_project(self.request(), OLD, root=self.root, writer=self.writer, bridge=self.bridge,
                                       predicates=dict(LIVE, fl_executable_found=lambda: False))
        self.assertEqual(no_exe["code"], "NO_ROUTE")
        self.assertIn("fl_executable_found", no_exe["unmet"])

    def test_file_problems(self):
        self.assertEqual(self.call(self.request(project_flp="projects/_live-tests/none.flp"))["code"], "FILE_NOT_FOUND")
        outside = self.call(self.request(project_flp=str(Path(self._tmp.name).parent / "x.flp")))
        self.assertEqual(outside["code"], "PATH_OUTSIDE_WORKSPACE")
        (self.folder / "junk.flp").write_bytes(b"not an flp")
        self.assertEqual(self.call(self.request(project_flp=str(self.folder / "junk.flp")))["code"], "FLP_INVALID")
        self.assertEqual(self.bridge.writes, [])


class TestRefusals(Case):
    def test_write_mode_off_is_never_switched_on(self):
        self.bridge.write_mode = False
        self.assertRefusedBeforeSave(self.call(), "WRITE_MODE_OFF")

    def test_latch(self):
        self.writer.latch_now({"operation": "fl.write.x"}, "a doubt")
        receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "WRITES_LATCHED"))
        self.assertEqual((self.bridge.writes, self.launches, self.flps()), ([], [], ["song.flp"]))

    def test_session_changed_and_missing(self):
        self.assertRefusedBeforeSave(self.call(session="c" * 32), "SESSION_CHANGED")
        self.assertRefusedBeforeSave(self.call(session=None), "GUARD_MISSING")

    def test_transport_busy_and_not_safe_and_unknown_state(self):
        for patch, code in (({"playing": 1}, "TRANSPORT_BUSY"), ({"recording": 1}, "TRANSPORT_BUSY"),
                            ({"safe_to_edit": 0}, "NOT_SAFE_TO_EDIT"), ({"unsaved_changes": None}, "PROJECT_STATE_UNKNOWN")):
            with self.subTest(patch=patch):
                self.bridge.view = (dict(live_view(self.project)[0], **patch), *live_view(self.project)[1:])
                self.assertRefusedBeforeSave(self.call(), code)

    def test_fl_not_running_and_no_executable(self):
        self.running = False
        self.assertRefusedBeforeSave(self.call(), "FL_NOT_RUNNING")
        self.running = True
        receipt = tools.fl_edit_project(self.request(), OLD, root=self.root, writer=self.writer, bridge=self.bridge,
                                        fl_running=lambda: True, find_exe=lambda: None, predicates=LIVE)
        self.assertEqual(receipt["code"], "FL_EXECUTABLE_NOT_FOUND")

    def test_project_file_mismatch_by_signature(self):
        project, channels, playlist, patterns = live_view(self.project)
        self.bridge.view = (dict(project, tempo_bpm=99.0), channels, playlist, patterns)
        receipt = self.call()
        self.assertRefusedBeforeSave(receipt, "PROJECT_FILE_MISMATCH")
        self.assertTrue(any(row["check"] == "tempo_bpm" for row in receipt["comparison"]))

    def test_unknown_live_channel_lists_live_names(self):
        receipt = self.call(self.request(patterns=[{"id": "p1", "channel_name": "Nope", "notes": NOTES}]))
        self.assertRefusedBeforeSave(receipt, "CHANNEL_NOT_FOUND")
        self.assertIn(self.generator, receipt["live_channel_names"])

    def test_a_sampler_channel_is_not_a_generator_target_name_clash_is_reported(self):
        sampler = next(e["name"] for e in self.flp.channel_info().values() if e.get("type") == 4)
        receipt = self.call(self.request(patterns=[{"id": "p1", "channel_name": sampler, "notes": NOTES}]))
        self.assertEqual(receipt["outcome"], "refused")
        self.assertIn(receipt["code"], ("NOT_A_GENERATOR", "CHANNEL_NAME_AMBIGUOUS"))
        self.assertEqual(self.bridge.writes, [])

    def test_busy_when_another_thread_holds_the_lock(self):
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
        with mock.patch.object(write, "MUTATION_WAIT_S", 0.1):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "BUSY"))
        self.assertEqual((self.bridge.writes, self.launches, self.flps()), ([], [], ["song.flp"]))


class TestSavedFile(Case):
    def assertUnknownAndLatched(self, receipt, code):
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", code, False), receipt)
        self.assertIsNotNone(receipt["latch_id"])
        self.assertEqual(self.writer.latch()["latch_id"], receipt["latch_id"])
        self.assertEqual(self.launches, [])
        self.assertNotIn("edited_version", receipt["files"])
        self.assertIn("fl_state", receipt)

    def test_zero_new_files(self):
        self.bridge.save_mode = "none"
        receipt = self.call(save_timeout_s=3.0)
        self.assertUnknownAndLatched(receipt, "SAVED_FILE_NOT_FOUND")
        self.assertEqual(self.flps(), ["song.flp"])

    def test_two_new_files(self):
        self.bridge.save_mode = "two"
        receipt = self.call()
        self.assertUnknownAndLatched(receipt, "AMBIGUOUS_SAVED_FILES")
        self.assertEqual(self.flps(), ["song.flp", "song_2.flp", "song_3.flp"])

    def test_old_file_is_not_the_saved_one(self):
        self.bridge.save_mode = "old"
        self.assertUnknownAndLatched(self.call(), "SAVED_FILE_NOT_NEW")

    def test_unexpected_name(self):
        self.bridge.save_mode = "badname"
        self.assertUnknownAndLatched(self.call(), "SAVED_FILE_UNEXPECTED_NAME")

    def test_save_refused_by_the_writer_changes_nothing(self):
        with mock.patch.object(self.writer, "write", return_value={"outcome": "refused", "code": "STALE", "message": "m"}):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "STALE"))
        self.assertIsNone(self.writer.latch())
        self.assertEqual(self.flps(), ["song.flp"])

    def test_save_unknown_latches_through_the_writer(self):
        with mock.patch.object(self.bridge, "write", side_effect=midi.BridgeError("TIMEOUT", "no answer", "unknown")):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["ok"]), ("unknown", False))
        self.assertIsNotNone(self.writer.latch())
        self.assertEqual(self.launches, [])

    def test_dirty_after_save_stops_before_building(self):
        self.bridge.save_mode = "dirty"
        receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("stopped", "PROJECT_DIRTY_AFTER_SAVE", False))
        self.assertEqual(self.flps(), ["song.flp", "song_2.flp"])
        self.assertTrue(receipt["files"]["saved_version"]["exists"])
        self.assertEqual(self.launches, [])
        self.assertIn("song_2.flp", receipt["fl_state"])
        self.assertIsNone(self.writer.latch())


class TestComparisonAndOpen(Case):
    def tampered_plan(self, extra):
        original = edit_loop.make_plan

        def make(*args, **kw):
            plan = original(*args, **kw)
            plan.update(extra(plan))
            return plan
        return mock.patch.object(edit_loop, "make_plan", make)

    def test_a_difference_outside_the_request_stops_before_the_open(self):
        mixer = {"mixer_levels": [{"insert": 1, "expected_insert_name": Project.parse(self.project.read_bytes())
                                   .mixer_insert_name(1), "level": 0.5}]}
        with self.tampered_plan(lambda plan: mixer):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("stopped", "EDIT_DIFFERS_OUTSIDE_REQUEST", False))
        self.assertFalse(receipt["comparison"]["ok"])
        self.assertEqual(self.launches, [])
        self.assertEqual(self.flps(), sorted(["song.flp", "song_2.flp", self.edited_name()]))
        self.assertTrue(receipt["files"]["edited_version"]["exists"])
        self.assertIsNone(self.writer.latch())

    def test_edit_differences_judges_untouched_content(self):
        saved = self.project
        other = self.folder / "other.flp"
        shutil.copyfile(saved, other)
        report = {"new_patterns": {"p1": {"pattern": 99}}}
        same = edit_loop.edit_differences(saved, other, report, False, 0)
        self.assertTrue(same["ok"], same)
        wrong_count = edit_loop.edit_differences(saved, other, report, False, 1)
        self.assertFalse(wrong_count["ok"])

    def test_builder_rejection_after_the_save_keeps_the_saved_file(self):
        real, calls = edit_loop.run_builder, []

        def run(plan, root):
            calls.append(plan["dry_run"])
            if len(calls) == 2:   # the first call validates against project_flp, the second builds from the saved file
                raise edit_loop._Invalid("INVALID_VALUE", "rejected on the saved version")
            return real(plan, root)
        with mock.patch.object(edit_loop, "run_builder", run):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("stopped", "INVALID_VALUE"))
        self.assertEqual(self.flps(), ["song.flp", "song_2.flp"])
        self.assertEqual(self.launches, [])
        self.assertTrue(receipt["files"]["saved_version"]["exists"])

    def test_launch_failure_is_a_stop_not_a_latch(self):
        self.launch_error = OSError("cannot start")
        receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("stopped", "OPEN_REFUSED", False))
        self.assertEqual(receipt["open"]["code"], "LAUNCH_FAILED")
        self.assertIsNone(self.writer.latch())
        self.assertEqual(self.flps(), sorted(["song.flp", "song_2.flp", self.edited_name()]))
        self.assertIn("song_2.flp", receipt["fl_state"])

    def test_an_unobserved_load_is_unknown_and_latches(self):
        self.load_after = None
        receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", "LOAD_NOT_OBSERVED", False))
        self.assertIsNotNone(receipt["latch_id"])
        self.assertEqual(self.writer.latch()["latch_id"], receipt["latch_id"])
        self.assertEqual(len(self.launches), 1, "never launched twice")
        self.assertEqual(self.flps(), sorted(["song.flp", "song_2.flp", self.edited_name()]))

    def test_dirty_before_the_open_stops(self):
        original = self.bridge.read
        state = {"projects": 0}

        def read(command, args=None):
            answer = original(command, args)
            if command == "project.info":
                state["projects"] += 1
                if state["projects"] >= 3:   # reads: precondition, after the save, then the re-check before the open
                    answer["result"]["unsaved_changes"] = 1
            return answer
        with mock.patch.object(self.bridge, "read", read):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("stopped", "PROJECT_DIRTY_AFTER_SAVE"))
        self.assertEqual(self.launches, [])
        self.assertEqual(self.flps(), sorted(["song.flp", "song_2.flp", self.edited_name()]))

    def test_a_loaded_project_that_differs_is_verified_false_and_latches(self):
        original = self.bridge.load

        def load(path):
            original(path)
            self.bridge.view = (dict(self.bridge.view[0], tempo_bpm=70.0), *self.bridge.view[1:])
        with mock.patch.object(self.bridge, "load", load):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["ok"]), ("applied", False, False))
        self.assertEqual(receipt["code"], "LOADED_PROJECT_DIFFERS")
        self.assertIsNotNone(self.writer.latch())

    def test_missing_live_patterns_contradict_the_edit_and_latch(self):
        self.bridge.pattern_override = [{"pattern": 1, "name": "x", "length": 4}]
        receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["code"], receipt["ok"]),
                         ("applied", False, "LIVE_PATTERNS_MISSING", False))
        self.assertIsNotNone(self.writer.latch())

    def test_an_exception_after_the_save_is_unknown_and_latches(self):
        with mock.patch.object(edit_loop, "edit_differences", side_effect=RuntimeError("boom")):
            receipt = self.call()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("unknown", "POST_SAVE_ERROR", False))
        self.assertIsNotNone(self.writer.latch())
        self.assertTrue(receipt["files"]["saved_version"]["exists"])
        self.assertEqual(self.launches, [])


class TestLargePlaylist(Case):
    """Regression (found live 2026-11-15): the content-signature checks read the playlist through fl_state, which cuts
    replies above max_chars into a view; renamed playlist tracks were then missing (PROJECT_FILE_MISMATCH).
    Here the live playlist has 500 tracks (about 55 KB) and the file's renamed tracks come first."""

    def setUp(self):
        super().setUp()
        base = FakeBridge.read
        self.named = [row for row in live_view(self.project)[2] if row["name"]]
        self.assertGreaterEqual(len(self.named), 3)  # the template renames playlist tracks
        self.sizes = []

        def read(bridge, command, args=None):
            answer = base(bridge, command, args)
            if command == "playlist.list":
                rows = [dict(row, color=0, note="x" * 50) for row in answer["result"]["tracks"]]
                rows += [{"track": n, "name": f"Track {n}", "color": 0, "note": "x" * 50}
                         for n in range(max(r["track"] for r in rows) + 1,
                                        max(r["track"] for r in rows) + 1 + max(0, 500 - len(rows)))]
                answer = {**answer, "result": {"track_count": len(rows), "tracks": rows}}
                self.sizes.append(len(json.dumps(answer["result"])))
            return answer
        patcher = mock.patch.object(FakeBridge, "read", read)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_real_run_matches_the_signature_and_reaches_the_open(self):
        receipt = self.call()
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["signature_match"]), ("applied", None, True))
        self.assertEqual([name for name, _ in self.bridge.writes], ["project.save_new_version"])
        self.assertEqual(len(self.launches), 1)
        self.assertIsNone(self.writer.latch())
        self.assertTrue(self.sizes and min(self.sizes) > 50_000, self.sizes)  # the big reply really was served

    def test_dry_run_does_not_read_the_live_playlist_at_all(self):
        receipt = self.call(self.request(dry_run=True))
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(self.sizes, [])

    def test_a_renamed_track_is_still_a_mismatch(self):
        row0 = self.named[0]
        original = FakeBridge.read

        def read(bridge, command, args=None):
            answer = original(bridge, command, args)
            if command == "playlist.list":
                for row in answer["result"]["tracks"]:
                    if row["track"] == row0["track"]:
                        row["name"] = "Renamed live"
            return answer
        with mock.patch.object(FakeBridge, "read", read):
            self.assertRefusedBeforeSave(self.call(), "PROJECT_FILE_MISMATCH")


class TestSurface(unittest.TestCase):
    def test_registered(self):
        op = next(o for o in registry.operations() if o.name == "fl.project.edit_notes")
        self.assertEqual((op.tool, op.routes[0].provider, op.routes[0].evidence),
                         ("fl_edit_project", "midi+files+process", "native_test"))
        self.assertEqual(set(op.routes[0].requires), {"fl_running", "bridge_importable", "fl_executable_found"})
        listed = {t.name: t for t in asyncio.run(server.build_server().list_tools())}
        self.assertIn("fl_edit_project", listed)
        self.assertEqual(sorted(listed["fl_edit_project"].input_schema["required"]), ["request", "session_fingerprint"])
        self.assertIn("fl_edit_project", server.INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()
