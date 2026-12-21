"""Offline automation events (events 223 / 216) in the FLP writer, the builder and MusicPlan 1.5. No FL is started.

The golden tests need the two FL-written sample files (docs/evidence/samples, git-ignored local copies) and are
skipped when they are absent; everything else runs on the read-only template in memory or in temp dirs.
Run: python -B tests/test_automation.py
"""
import copy
import json
import struct
import tempfile
import unittest
from pathlib import Path

import _paths  # noqa: F401  (puts the repo root on sys.path)
from _paths import ROOT, TEMPLATE_FLP, needs_m1, needs_template  # noqa: E402
from fl_studio.flp import build as arrangement_build  # noqa: E402
from fl_studio.flp.format import (FlpError, Project, mixer_automation_control_id,  # noqa: E402
                                  mixer_volume_automation_raw)
from fl_studio.music import plan as music_plan  # noqa: E402
import test_pipeline as tp  # noqa: E402

SAMPLES = ROOT / "docs" / "evidence" / "samples"
BEFORE = SAMPLES / "automation-before-20261115.flp"
AFTER = SAMPLES / "automation-after-20261115.flp"
needs_samples = unittest.skipUnless(BEFORE.is_file() and AFTER.is_file(),
                                    "needs the FL-written automation samples (docs/evidence/samples, git-ignored)")
TEMPLATE = music_plan.load_template(ROOT / "fl_studio" / "templates" / "rhythm-techno-v4.template.json")
INSERT16_VOLUME = 0x74001FC0


def events_of(project, event_id):
    return [value for eid, value in project.events if eid == event_id]


class TestControlIds(unittest.TestCase):
    def test_formula_reproduces_the_fl_written_id(self):
        self.assertEqual(mixer_automation_control_id(16), INSERT16_VOLUME)
        self.assertEqual(mixer_automation_control_id(0), 0x70001FC0)  # midi.REC_Mixer_Vol itself
        self.assertEqual(mixer_automation_control_id(6), 0x70001FC0 + (6 << 22))
        self.assertEqual(mixer_automation_control_id(16, "pan"), INSERT16_VOLUME + 1)
        self.assertEqual(mixer_automation_control_id(16, "stereo_separation"), INSERT16_VOLUME + 2)

    def test_bad_arguments(self):
        for args in ((-1,), (127,), (True,), (1, "mute")):
            with self.assertRaises(FlpError, msg=args):
                mixer_automation_control_id(*args)

    def test_value_scale(self):
        self.assertEqual((mixer_volume_automation_raw(0.8), mixer_volume_automation_raw(0.5)), (12800, 8000))
        self.assertEqual((mixer_volume_automation_raw(0), mixer_volume_automation_raw(1)), (0, 16000))
        for bad in (-0.1, 1.1, True, "0.5", float("nan")):
            with self.assertRaises(FlpError, msg=bad):
                mixer_volume_automation_raw(bad)

    @needs_samples
    def test_id_equals_the_slot_encoding_of_the_mixer_event_in_an_fl_file(self):
        """Event 225 (FL-written) holds <u32 0, u32 id, u32 value> per control: the id of insert 16 volume is there."""
        data = events_of(Project.parse(AFTER.read_bytes()), 225)[0]
        ids = {struct.unpack_from("<I", data, o + 4)[0]: struct.unpack_from("<I", data, o + 8)[0]
               for o in range(0, len(data), 12)}
        for insert in range(0, 17):
            for prop in ("volume", "pan", "stereo_separation"):
                self.assertIn(mixer_automation_control_id(insert, prop), ids, (insert, prop))
        self.assertEqual(ids[mixer_automation_control_id(16)], 12800)
        self.assertEqual(ids[mixer_automation_control_id(7)], 12800)


@needs_samples
class TestSamples(unittest.TestCase):
    def test_reader_on_the_fl_written_file(self):
        found = Project.parse(AFTER.read_bytes()).automation_events()
        self.assertEqual(found["recorded"], [{"pattern": 1, "tick": 1346, "control_id": INSERT16_VOLUME, "value": 8000}])
        self.assertEqual(found["initial"], [{"tick": 0, "control_id": INSERT16_VOLUME, "value": 12800},
                                            {"tick": 0, "control_id": 0x71008000, "value": 1024}])

    def test_reader_on_the_file_before_the_recording(self):
        found = Project.parse(BEFORE.read_bytes()).automation_events()
        self.assertEqual(found["recorded"], [])
        self.assertEqual(found["initial"], [{"tick": 0, "control_id": 0x71008000, "value": 1024}])

    def test_golden_writer_reproduces_the_fl_written_events(self):
        project = Project.parse(BEFORE.read_bytes())
        report = project.add_automation_events(mixer_automation_control_id(16), 12800, [(1346, 8000)])
        after = Project.parse(AFTER.read_bytes())
        self.assertEqual(events_of(project, 223), events_of(after, 223))
        self.assertEqual(events_of(project, 216), events_of(after, 216))
        self.assertEqual(report, {"pattern": 1, "control_id": INSERT16_VOLUME, "initial_value": 12800, "points": 1,
                                  "initial_written": True})

    def test_event_202_is_the_project_folder_and_is_not_touched(self):
        before = Project.parse(BEFORE.read_bytes())
        project = Project.parse(BEFORE.read_bytes())
        project.add_automation_events(INSERT16_VOLUME, 12800, [(1346, 8000)])
        self.assertEqual(events_of(project, 202), events_of(before, 202))
        text = events_of(Project.parse(AFTER.read_bytes()), 202)[0].decode("utf-16-le")
        self.assertTrue(text.rstrip("\x00").endswith("\\"), text)  # a folder path: FL wrote another folder when saving

    def test_nothing_else_changes(self):
        before = Project.parse(BEFORE.read_bytes())
        project = Project.parse(BEFORE.read_bytes())
        project.add_automation_events(INSERT16_VOLUME, 12800, [(1346, 8000)])
        rest = [event for event in project.events if event[0] not in (216, 223)]
        self.assertEqual(rest, [event for event in before.events if event[0] not in (216, 223)])
        self.assertEqual(len(project.events), len(before.events) + 1)
        self.assertEqual(Project.parse(project.serialize()).events, project.events)

    def test_extending_keeps_one_event_ordered_by_tick(self):
        project = Project.parse(AFTER.read_bytes())
        project.add_automation_events(INSERT16_VOLUME, 12800, [(1400, 4000), (1000, 9000)])
        records = project.automation_events()["recorded"]
        self.assertEqual([r["tick"] for r in records], [1000, 1346, 1400])
        self.assertEqual(len(events_of(project, 223)), 1)
        self.assertEqual(len(project.automation_events()["initial"]), 2)  # the initial record is not repeated

    def test_second_control_goes_to_the_front_of_216(self):
        project = Project.parse(AFTER.read_bytes())
        other = mixer_automation_control_id(6)
        project.add_automation_events(other, 12800, [(0, 6400)])
        initial = project.automation_events()["initial"]
        self.assertEqual([r["control_id"] for r in initial], [other, INSERT16_VOLUME, 0x71008000])
        self.assertEqual([r["tick"] for r in project.automation_events()["recorded"]], [0, 1346])

    def test_other_pattern_block_and_refusals_change_nothing(self):
        project = Project.parse(BEFORE.read_bytes())
        project.add_automation_events(INSERT16_VOLUME, 12800, [(10, 8000)], pattern=4)
        self.assertEqual([r["pattern"] for r in project.automation_events()["recorded"]], [4])
        snapshot = copy.deepcopy(project.events)
        for kwargs in (dict(control_id=INSERT16_VOLUME, initial_value=999, points=[(1, 1)]),  # other initial
                       dict(control_id=1, initial_value=1, points=[]),
                       dict(control_id=1, initial_value=1, points=[(1, 1)], pattern=500),     # no such block
                       dict(control_id=-1, initial_value=1, points=[(1, 1)]),
                       dict(control_id=1, initial_value=2 ** 32, points=[(1, 1)]),
                       dict(control_id=1, initial_value=1, points=[(1.5, 1)]),
                       dict(control_id=1, initial_value=1, points=[(-1, 1)]),
                       dict(control_id=1, initial_value=1, points=[(1, 2 ** 32)])):
            with self.assertRaises(FlpError, msg=kwargs):
                project.add_automation_events(**kwargs)
            self.assertEqual(project.events, snapshot, kwargs)

    def test_empty_initial_event_is_not_guessed(self):
        project = Project.parse(BEFORE.read_bytes())
        at = project._automation_initial_index()
        project.events[at] = (216, b"")
        with self.assertRaises(FlpError):
            project.add_automation_events(INSERT16_VOLUME, 12800, [(1, 1)])


class TestExpansion(unittest.TestCase):
    def test_step_keeps_the_points(self):
        self.assertEqual(arrangement_build.expand_automation([(0, 12800), (1536, 3200)], "step", 24),
                         [(0, 12800), (1536, 3200)])

    def test_linear_ramp_is_on_the_grid_and_monotonic(self):
        events = arrangement_build.expand_automation([(0, 12800), (1536, 3200)], "linear", 24)
        ticks, values = [t for t, _ in events], [v for _, v in events]
        self.assertEqual(len(events), 1536 // 24 + 1)             # every 1/16 note, plus the end point
        self.assertEqual(ticks, list(range(0, 1537, 24)))
        self.assertTrue(all(b < a for a, b in zip(values, values[1:])))  # strictly falling
        self.assertEqual((values[0], values[-1]), (12800, 3200))
        self.assertEqual(values[32], 8000)                          # halfway

    def test_repeated_values_are_dropped(self):
        self.assertEqual(arrangement_build.expand_automation([(0, 100), (96, 100), (192, 200)], "linear", 24),
                         [(0, 100), (120, 125), (144, 150), (168, 175), (192, 200)])

    def test_rising_and_multi_segment(self):
        events = arrangement_build.expand_automation([(0, 0), (48, 480), (96, 0)], "linear", 24)
        self.assertEqual(events, [(0, 0), (24, 240), (48, 480), (72, 240), (96, 0)])


@needs_template
class TestBuilderAutomation(unittest.TestCase):
    GOOD = {"target": {"mixer_insert": 6, "property": "volume"}, "initial": 0.8, "curve": "linear",
            "points": [{"bar": 1, "value": 0.8}, {"bar": 5, "value": 0.2}, {"bar": 8, "value": 0.8}]}

    def build(self, tmp, entries, version="1.3", dry_run=False, lane=None):
        if lane is None and isinstance(entries, list) and any(isinstance(e, dict) and "pattern" not in e for e in entries):
            lane = {"bars": 8}
        plan = music_plan.to_arrangement_plan(json.loads(tp.M1_PLAN.read_text(encoding="utf-8")), TEMPLATE,
                                              Path(tmp) / "out.flp", ROOT)
        plan["schema_version"] = version
        plan["dry_run"] = dry_run
        if entries is not None:
            plan["automation"] = entries
        if lane is not None:
            plan["automation_lane"] = lane
        return arrangement_build.build(plan, base_dir=ROOT)

    @needs_m1
    def test_builds_events_and_reports_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.build(tmp, [self.GOOD])
            self.assertEqual(report["status"], "built")
            (entry,) = report["automation"]
            self.assertEqual((entry["insert"], entry["control_id"], entry["initial_raw"], entry["pattern"], entry["lane"]),
                             (6, mixer_automation_control_id(6), 12800, 10, True))   # the template has 9 patterns
            events = entry["events"]
            self.assertEqual(events[0], [0, 12800])
            self.assertIn([1536, 3200], events)       # bar 5 = tick 4 * 384
            self.assertEqual(events[-1], [2688, 12800])  # bar 8 = tick 7 * 384
            built = Project.parse(Path(report["output_flp"]).read_bytes())
            found = built.automation_events()
            self.assertEqual([[r["tick"], r["value"]] for r in found["recorded"]], events)
            self.assertEqual(found["initial"][0], {"tick": 0, "control_id": mixer_automation_control_id(6), "value": 12800})
            self.assertEqual(built.mixer_volume_raw(6), 12800)  # event 225 stays the initial value

    @needs_m1
    def test_lane_pattern_length_clip_and_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.build(tmp, [self.GOOD])
            lane = report["automation_lane"]
            self.assertEqual(lane, {"pattern": 10, "name": "Automation", "track": 7, "bars": 8, "length_ticks": 3072,
                                    "events": len(report["automation"][0]["events"]), "entries": 1})
            built = Project.parse(Path(report["output_flp"]).read_bytes())
            self.assertEqual(built.pattern_length(10), 3072)
            self.assertEqual(built.patterns()[10], [])                 # no notes
            self.assertEqual(sum(eid == 224 for eid, _ in built.events), len(built.patterns()) - 1)  # the lane has no 224
            clips = [i for i in built.playlist() if i.pattern == 10]
            self.assertEqual([(i.position, i.length, i.track) for i in clips], [(0, 3072, 6)])
            self.assertEqual(built.playlist_tracks()[7]["name"], "Automation")
            self.assertEqual([c for c in report["resolved_clips"] if c["id"] == "automation-lane"][0]["track"], 7)
            self.assertEqual(report["changes"]["patterns_added"], 1)   # the six parts replace slots; the lane is new
            ticks = [r["tick"] for r in built.automation_events()["recorded"]]
            self.assertEqual(max(ticks), 2688)                         # absolute song ticks, inside the lane
            self.assertTrue(all(r["pattern"] == 10 for r in built.automation_events()["recorded"]))

    @needs_m1
    def test_lane_options_and_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.build(tmp, [self.GOOD], lane={"bars": 9, "track": 20, "name": "Song automation"})
            self.assertEqual((report["automation_lane"]["track"], report["automation_lane"]["name"],
                              report["automation_lane"]["length_ticks"]), (20, "Song automation", 3456))
        cases = [
            (None, [self.GOOD], "AUTOMATION_LANE_REQUIRED", {"bars": None}),
            ({"bars": 8, "track": 4}, [self.GOOD], "INVALID_VALUE", None),        # a declared role track
            ({"bars": 8, "x": 1}, [self.GOOD], "AUTOMATION_LANE_REQUIRED", None),
            ({"bars": 4}, [self.GOOD], "AUTOMATION_BEYOND_LANE", None),           # last point at bar 8 is tick 2688
            ({"bars": 8}, [{**self.GOOD, "pattern": 1}], "INVALID_VALUE", None),  # lane given, nobody uses it
            ({"bars": 200}, [self.GOOD], "UNSUPPORTED_TEMPLATE", None),           # 76800 ticks > the u16 of event 148
        ]
        for lane, entries, code, _ in cases:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
                plan = music_plan.to_arrangement_plan(json.loads(tp.M1_PLAN.read_text(encoding="utf-8")), TEMPLATE,
                                                      Path(tmp) / "out.flp", ROOT)
                plan["automation"] = entries
                if lane is not None:
                    plan["automation_lane"] = lane
                arrangement_build.build(plan, base_dir=ROOT)
            self.assertEqual(ctx.exception.code, code, (lane, entries))

    @needs_m1
    def test_part_bound_entry_creates_no_lane(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.build(tmp, [{**self.GOOD, "pattern": "bass"}])
            self.assertIsNone(report["automation_lane"])
            self.assertFalse(report["automation"][0]["lane"])
            built = Project.parse(Path(report["output_flp"]).read_bytes())
            self.assertEqual(set(built.patterns()), set(range(1, 10)))

    @needs_m1
    def test_without_automation_the_output_is_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = self.build(tmp, None)
            self.assertEqual(plain["automation"], [])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.build(tmp, [])["output_sha256"], plain["output_sha256"])

    @needs_m1
    def test_pattern_can_be_a_new_pattern_id_or_a_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.build(tmp, [{**self.GOOD, "pattern": "bass"}])
            self.assertEqual(report["automation"][0]["pattern"], 4)     # the bass part replaces slot 4
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.build(tmp, [{**self.GOOD, "pattern": 2}])["automation"][0]["pattern"], 2)

    @needs_m1
    def test_refusals(self):
        good = self.GOOD
        cases = [
            ({**good, "initial": 0.5}, "AUTOMATION_INITIAL_MISMATCH"),
            ({**good, "target": {"mixer_insert": 6, "property": "pan"}}, "UNSUPPORTED_FEATURE"),
            ({**good, "target": {"mixer_insert": 0, "property": "volume"}}, "INVALID_VALUE"),
            ({**good, "target": {"mixer_insert": 100, "property": "volume"}}, "INSERT_IDENTITY_MISMATCH"),
            ({**good, "expected_insert_name": "nope"}, "INSERT_IDENTITY_MISMATCH"),
            ({**good, "curve": "smooth"}, "INVALID_VALUE"),
            ({**good, "points": []}, "INVALID_VALUE"),
            ({**good, "points": [{"bar": 2, "value": 0.8}, {"bar": 2, "value": 0.1}]}, "INVALID_VALUE"),
            ({**good, "points": [{"bar": 0.5, "value": 0.8}]}, "INVALID_VALUE"),
            ({**good, "points": [{"bar": 1.001, "value": 0.8}]}, "INVALID_VALUE"),
            ({**good, "points": [{"bar": 1, "value": 1.2}]}, "INVALID_VALUE"),
            ({**good, "points": [{"bar": 1, "value": 0.8, "x": 1}]}, "INVALID_VALUE"),
            ({**good, "pattern": "nope"}, "UNKNOWN_SOURCE"),
            ({**good, "pattern": 500}, "UNSUPPORTED_TEMPLATE"),
            ({**good, "surprise": 1}, "INVALID_VALUE"),
        ]
        for entry, code in cases:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
                self.build(tmp, [entry])
            self.assertEqual(ctx.exception.code, code, entry)
        for entries, code in (([good, good], "INVALID_VALUE"), ("x", "INVALID_VALUE")):
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
                self.build(tmp, entries)
            self.assertEqual(ctx.exception.code, code)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
            self.build(tmp, [good], version="1.2")
        self.assertEqual(ctx.exception.code, "UNSUPPORTED_FEATURE")

    @needs_m1
    def test_too_many_events(self):
        points = [{"bar": 1 + k / 8, "value": 0.8 if k % 2 else 0.1} for k in range(2001)]
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
            self.build(tmp, [{**self.GOOD, "points": points, "curve": "step"}])
        self.assertEqual(ctx.exception.code, "TOO_MANY_EVENTS")


def automation_plan(version="1.5", **overrides):
    plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
    plan["schema_version"] = version
    plan["automation"] = [{"target": {"mixer_insert": 6, "property": "volume"}, "initial": 0.8, "curve": "linear",
                           "points": [{"bar": 1, "value": 0.8}, {"bar": 5, "value": 0.2}, {"bar": 8, "value": 0.8}]}]
    plan.update(overrides)
    return plan


def codes(plan):
    return {e["code"] for e in music_plan.validate(plan, TEMPLATE, ROOT).errors}


@needs_template
@needs_m1
class TestMusicPlan15(unittest.TestCase):
    def test_valid_plan_and_versions(self):
        self.assertEqual(codes(automation_plan()), set())
        self.assertEqual(codes(automation_plan("1.4")), {"AUTOMATION_NEEDS_1_5"})
        self.assertEqual(codes(automation_plan("1.0")), {"AUTOMATION_NEEDS_1_5"})
        self.assertEqual(codes(automation_plan("1.6")), {"UNSUPPORTED_VERSION", "AUTOMATION_NEEDS_1_5"})

    def test_old_schema_versions_are_unchanged(self):
        plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
        for version in ("1.0", "1.1", "1.2", "1.3", "1.4"):
            plan["schema_version"] = version
            self.assertEqual(codes(plan), set(), version)
            converted = music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out.flp"), ROOT)
            self.assertNotIn("automation", converted)

    def test_validation_errors(self):
        base = automation_plan()["automation"][0]

        def with_entry(**changes):
            entry = copy.deepcopy(base)
            entry.update(changes)
            return automation_plan(automation=[entry])

        cases = [
            (with_entry(initial=0.5), "AUTOMATION_INITIAL_MISMATCH"),
            (with_entry(initial=1.5), "OUT_OF_RANGE"),
            (with_entry(target={"mixer_insert": 6, "property": "pan"}), "UNSUPPORTED_PROPERTY"),
            (with_entry(target={"mixer_insert": 99, "property": "volume"}), "AUTOMATION_UNKNOWN_INSERT"),
            (with_entry(target={"mixer_insert": 6}), "MISSING_FIELD"),
            (with_entry(curve="smooth"), "INVALID_VALUE"),
            (with_entry(part="nope"), "UNKNOWN_PART"),
            (with_entry(points=[]), "WRONG_TYPE"),
            (with_entry(points=[{"bar": 1, "value": 2}]), "OUT_OF_RANGE"),
            (with_entry(points=[{"bar": 0, "value": 0.5}]), "OUT_OF_RANGE"),
            (with_entry(points=[{"bar": 10, "value": 0.5}]), "OUT_OF_RANGE"),   # plan has 8 bars: 1..9
            (with_entry(points=[{"bar": 1.0001, "value": 0.5}]), "OFF_GRID"),
            (with_entry(points=[{"bar": 3, "value": 0.5}, {"bar": 2, "value": 0.5}]), "NOT_INCREASING"),
            (with_entry(points=[{"bar": 1, "value": 0.5, "x": 1}]), "UNKNOWN_FIELD"),
            (with_entry(extra=1), "UNKNOWN_FIELD"),
            (automation_plan(automation={}), "WRONG_TYPE"),
            (automation_plan(automation=[base, base]), "AUTOMATION_DUPLICATE"),
        ]
        for plan, code in cases:
            self.assertIn(code, codes(plan), plan["automation"])

    def test_event_limit(self):
        points = [{"bar": 1 + k / 8, "value": 0.8 if k % 2 else 0.1} for k in range(2001)]
        plan = automation_plan(bars=512)
        plan["automation"][0].update(points=points, curve="step")
        self.assertIn("TOO_MANY_EVENTS", codes(plan))

    def test_mix_level_moves_the_expected_initial(self):
        plan = automation_plan(schema_version="1.5")
        for part in plan["parts"]:
            if part["role"] == "bass":
                part["mix_level"] = 0.5
        self.assertIn("AUTOMATION_INITIAL_MISMATCH", codes(plan))
        plan["automation"][0]["initial"] = 0.4
        plan["automation"][0]["points"][0]["value"] = 0.4
        self.assertEqual(codes(plan), set())

    def test_conversion(self):
        converted = music_plan.to_arrangement_plan(automation_plan(), TEMPLATE, Path("out.flp"), ROOT)
        self.assertEqual(converted["schema_version"], "1.3")
        (entry,) = converted["automation"]
        self.assertEqual(entry["expected_insert_name"], "")
        self.assertEqual(entry["target"], {"mixer_insert": 6, "property": "volume"})
        self.assertNotIn("pattern", entry)
        stem = music_plan.to_arrangement_plan(automation_plan(), TEMPLATE, Path("out.flp"), ROOT, only_roles=["bass"])
        self.assertEqual(len(stem["automation"]), 1)
        other = music_plan.to_arrangement_plan(automation_plan(), TEMPLATE, Path("out.flp"), ROOT, only_roles=["kick"])
        self.assertNotIn("automation", other)   # another role's stem carries no bass automation

    def test_part_binds_the_events_to_that_pattern(self):
        plan = automation_plan()
        plan["automation"][0].update(part="bass", points=[{"bar": 1, "value": 0.8}, {"bar": 3, "value": 0.2}])
        converted = music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out.flp"), ROOT)
        self.assertEqual(converted["automation"][0]["pattern"], "bass")
        self.assertNotIn("automation_lane", converted)
        stem = music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out.flp"), ROOT, only_roles=["kick"])
        self.assertNotIn("automation", stem)

    def test_part_bound_automation_warns_and_errors_beyond_the_pattern(self):
        plan = automation_plan()
        plan["automation"][0].update(part="bass", points=[{"bar": 1, "value": 0.8}, {"bar": 3, "value": 0.2}])
        result = music_plan.validate(plan, TEMPLATE, ROOT)
        self.assertEqual(result.errors, [])
        (warning,) = [w for w in result.warnings if w["code"] == "AUTOMATION_REPEATS_WITH_PATTERN"]
        self.assertEqual(warning["path"], "automation[0].part")
        self.assertIn("pattern_bars (4)", warning["message"])
        self.assertIn("replay with every clip", warning["message"])
        plan["automation"][0]["points"] = [{"bar": 1, "value": 0.8}, {"bar": 4.5, "value": 0.2}]    # inside bar 4
        self.assertEqual(codes(plan), set())
        for bar in (5, 8):   # bar 5 = the first tick after a 4-bar pattern
            plan["automation"][0]["points"] = [{"bar": 1, "value": 0.8}, {"bar": bar, "value": 0.2}]
            self.assertIn("AUTOMATION_BEYOND_PATTERN", codes(plan), bar)
        plan["automation"][0].pop("part")   # a lane entry: no warning, the whole song is the range
        plan["automation"][0]["points"] = [{"bar": 1, "value": 0.8}, {"bar": 8, "value": 0.2}]
        result = music_plan.validate(plan, TEMPLATE, ROOT)
        self.assertEqual((result.errors, [w for w in result.warnings if w["code"] == "AUTOMATION_REPEATS_WITH_PATTERN"]),
                         ([], []))

    def test_lane_entries_stay_inside_the_song(self):
        plan = automation_plan()
        plan["automation"][0]["points"] = [{"bar": 1, "value": 0.8}, {"bar": 9, "value": 0.2}]   # bar 9 = song end
        self.assertIn("OUT_OF_RANGE", codes(plan))

    def test_lane_conversion_and_stems(self):
        plan = automation_plan()
        converted = music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out.flp"), ROOT)
        self.assertEqual(converted["automation_lane"], {"bars": 8, "track": 7, "name": "Automation"})
        self.assertEqual([t["index"] for t in converted["tracks"]], [1, 2, 3, 4, 5, 6])   # the lane track is the builder's
        # a second automated insert (kick, insert 7): every stem keeps only its own entries and the lane iff it has any
        plan["automation"].append({"target": {"mixer_insert": 7, "property": "volume"}, "initial": 0.8,
                                   "points": [{"bar": 2, "value": 0.5}]})
        for role, inserts in (("bass", [6]), ("kick", [7]), ("clap", None)):
            stem = music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out.flp"), ROOT, only_roles=[role])
            if inserts is None:
                self.assertNotIn("automation", stem, role)
                self.assertNotIn("automation_lane", stem, role)
            else:
                self.assertEqual([e["target"]["mixer_insert"] for e in stem["automation"]], inserts, role)
                self.assertEqual(stem["automation_lane"], {"bars": 8, "track": 7, "name": "Automation"}, role)
        full = music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out.flp"), ROOT)
        self.assertEqual(len(full["automation"]), 2)
        self.assertIn("automation_lane", full)

    def test_lane_too_long_is_refused(self):
        plan = automation_plan(bars=512)
        plan["automation"][0]["points"] = [{"bar": 1, "value": 0.8}, {"bar": 2, "value": 0.2}]
        self.assertIn("AUTOMATION_LANE_TOO_LONG", codes(plan))

    def test_input_plan_is_not_mutated(self):
        plan = automation_plan()
        before = copy.deepcopy(plan)
        music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out.flp"), ROOT)
        self.assertEqual(plan, before)


@needs_template
@needs_m1
@unittest.skipIf(tp.np is None, "numpy not installed")
class TestPipelineAutomation(tp.PipelineCase):
    def setUp(self):
        super().setUp()
        self.plan = automation_plan()
        self.write_plan(self.plan)

    def test_run_records_the_automation_and_writes_it_into_the_flps(self):
        record = self.run_pipeline(tp.FakeRenderer(self.plan), stems=True)
        self.assertEqual(record["status"], "ok", record["checks"])
        (entry,) = record["automation"]
        self.assertEqual((entry["roles"], entry["insert"], entry["property"], entry["curve"], entry["pattern"],
                          entry["lane"]), (["bass"], 6, "volume", "linear", 10, True))
        self.assertEqual(record["automation_lane"], {"pattern": 10, "name": "Automation", "track": 7, "bars": 8,
                                                     "length_ticks": 3072, "events": entry["event_count"], "entries": 1,
                                                     "stems": ["bass"]})
        self.assertEqual(self.run_json()["automation_lane"], record["automation_lane"])
        self.assertIsNone(record["flp"]["stem-kick"]["automation_lane"])
        self.assertEqual(record["flp"]["stem-bass"]["automation_lane"]["pattern"], 10)
        stem = Project.parse((self.out / "stem-bass.flp").read_bytes())
        self.assertEqual(stem.pattern_length(10), 3072)
        self.assertEqual(sum(1 for i in stem.playlist() if i.pattern == 10), 1)
        kick_flp = Project.parse((self.out / "stem-kick.flp").read_bytes())
        self.assertNotIn(10, kick_flp.patterns())
        self.assertEqual(entry["control_id"], "0x71801FC0")
        self.assertEqual((entry["initial_raw"], entry["event_count"]), (12800, len(entry["events"])))
        self.assertEqual(entry["events"][0], [0, 12800])
        self.assertEqual(self.run_json()["automation"], record["automation"])
        mix = Project.parse((self.out / "mix.flp").read_bytes())
        self.assertEqual([[r["tick"], r["value"]] for r in mix.automation_events()["recorded"]], entry["events"])
        self.assertEqual(len(record["flp"]["stem-bass"]["automation"]), 1)
        self.assertEqual(record["flp"]["stem-kick"]["automation"], [])
        kick = Project.parse((self.out / "stem-kick.flp").read_bytes())
        self.assertEqual(kick.automation_events()["recorded"], [])

    def test_old_plan_has_no_automation_key(self):
        plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
        self.write_plan(plan)
        record = self.run_pipeline(tp.FakeRenderer(plan))
        self.assertNotIn("automation", record)
        self.assertEqual(record["flp"]["mix"]["automation"], [])

    def test_invalid_automation_is_rejected_before_any_build(self):
        plan = automation_plan()
        plan["automation"][0]["initial"] = 0.3
        self.write_plan(plan)
        renderer = tp.FakeRenderer(plan)
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "rejected")
        self.assertEqual([e["code"] for e in record["validation"]["errors"]], ["AUTOMATION_INITIAL_MISMATCH"])
        self.assertEqual(renderer.calls, [])


if __name__ == "__main__":
    unittest.main()
