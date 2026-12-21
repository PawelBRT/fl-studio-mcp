"""Channel volume in the FLP (event 219) and MusicPlan 1.1 ``level``. No FL is started.

Reads the real template read-only; every write happens on in-memory copies or in temp dirs.
Run: python -B tests/test_channel_levels.py
"""
import copy
import json
import struct
import tempfile
import unittest
from pathlib import Path

import _paths  # noqa: F401  (puts the repo root on sys.path)
from _paths import TEMPLATE_FLP, needs_m1, needs_template  # noqa: E402
from fl_studio.flp import build as arrangement_build  # noqa: E402
from fl_studio.flp.format import FlpError, Project  # noqa: E402
from fl_studio.music import pipeline, plan as music_plan  # noqa: E402
import test_pipeline as tp  # noqa: E402  (fake renderer, M1 plan path)

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = music_plan.load_template(ROOT / "fl_studio" / "templates" / "rhythm-techno-v4.template.json")
# docs/FLP-CHANNEL-LEVELS.md table: every channel of the template holds the default 10000 except the
# automation clip (channel 13), whose layout is deliberately not supported.
DEFAULT_RAW = 10000
VOLUME_CHANNELS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 17]


def template_project() -> Project:
    return Project.parse(TEMPLATE_FLP.read_bytes())


def level_plan(**levels):
    """The M1 plan as schema 1.1 with ``level`` on the named roles."""
    plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
    plan["schema_version"] = "1.1"
    for part in plan["parts"]:
        if part["role"] in levels:
            part["level"] = levels[part["role"]]
    return plan


def codes(plan):
    return {e["code"] for e in music_plan.validate(plan, TEMPLATE, ROOT).errors}


@needs_template
@needs_m1
class TestReader(unittest.TestCase):
    def test_template_values_match_the_documented_table(self):
        project = template_project()
        for index in VOLUME_CHANNELS:
            self.assertEqual(project.channel_volume_raw(index), DEFAULT_RAW, index)
            self.assertEqual(project.channel_volume(index), 0.78125, index)  # live volume_normalized

    def test_role_channels_are_all_covered(self):
        project = template_project()
        for spec in TEMPLATE["roles"].values():
            self.assertEqual(project.channel_volume_raw(spec["channel"]), DEFAULT_RAW)

    def test_missing_channel_is_none_and_automation_is_refused(self):
        project = template_project()
        self.assertIsNone(project.channel_volume(99))
        with self.assertRaises(FlpError):
            project.channel_volume(13)  # automation clip: type without a validated layout


@needs_template
@needs_m1
class TestWriter(unittest.TestCase):
    def test_changes_exactly_four_bytes_of_one_event(self):
        project = template_project()
        before = project.serialize()
        self.assertEqual(before, TEMPLATE_FLP.read_bytes())
        project.set_channel_volume_raw(2, 12800)
        after = project.serialize()
        self.assertEqual(len(after), len(before))
        diff = [k for k, (a, b) in enumerate(zip(before, after)) if a != b]
        self.assertEqual(len(diff), 2)  # 10000 = 0x2710 -> 12800 = 0x3200: two bytes differ
        self.assertEqual(diff[1] - diff[0], 1)
        # the differing bytes sit inside bytes 4..8 of the hi-hat's 24-byte event 219
        again = Project.parse(after)
        old = Project.parse(before)
        changed = [k for k, (x, y) in enumerate(zip(old.events, again.events)) if x != y]
        self.assertEqual(len(changed), 1)
        eid, old_value = old.events[changed[0]]
        new_value = again.events[changed[0]][1]
        self.assertEqual(eid, 219)
        self.assertEqual(old_value[:4] + old_value[8:], new_value[:4] + new_value[8:])
        self.assertEqual(struct.unpack_from("<I", new_value, 4)[0], 12800)
        self.assertEqual(len(old.events), len(again.events))

    def test_everything_else_survives_the_reparse(self):
        project = template_project()
        old_notes, old_items, old_info = project.patterns(), project.playlist(), project.channel_info()
        project.set_channel_volume_raw(2, 12800)
        project.set_channel_volume(15, 0.5)
        again = Project.parse(project.serialize())
        self.assertEqual(again.patterns(), old_notes)
        self.assertEqual(again.playlist(), old_items)
        self.assertEqual(again.channel_info(), old_info)
        self.assertEqual((again.fmt, again.channels, again.ppq), (project.fmt, project.channels, project.ppq))
        self.assertEqual(again.channel_volume_raw(2), 12800)
        self.assertEqual(again.channel_volume_raw(15), 6400)
        self.assertEqual(again.channel_volume_raw(1), DEFAULT_RAW)

    def test_writing_the_current_value_is_a_byte_identical_noop(self):
        project = template_project()
        project.set_channel_volume_raw(4, DEFAULT_RAW)
        self.assertEqual(project.serialize(), TEMPLATE_FLP.read_bytes())

    def test_value_range_and_types(self):
        project = template_project()
        for bad in (-1, 12801, 1.5, True, "100", None):
            with self.assertRaises(FlpError, msg=repr(bad)):
                project.set_channel_volume_raw(0, bad)
        for bad in (-0.01, 1.01, float("nan"), float("inf"), True, "1"):
            with self.assertRaises(FlpError, msg=repr(bad)):
                project.set_channel_volume(0, bad)
        self.assertEqual(project.serialize(), TEMPLATE_FLP.read_bytes())  # refusals changed nothing

    def test_refuses_unknown_layouts(self):
        base = template_project()

        def starts(eid_filter):
            return [k for k, (eid, _) in enumerate(base.events) if eid_filter(eid)]

        # wrong size of event 219 in channel 2's block
        _, first, end = [b for b in base._channel_blocks() if b[0] == 2][0]
        at = next(k for k in range(first, end) if base.events[k][0] == 219)
        short = template_project()
        short.events[at] = (219, short.events[at][1][:20])
        with self.assertRaises(FlpError):
            short.set_channel_volume_raw(2, 5000)
        with self.assertRaises(FlpError):
            short.channel_volume_raw(2)
        # event 219 missing
        missing = template_project()
        del missing.events[at]
        with self.assertRaises(FlpError):
            missing.set_channel_volume_raw(2, 5000)
        # event 219 twice
        twice = template_project()
        twice.events.insert(at, twice.events[at])
        with self.assertRaises(FlpError):
            twice.set_channel_volume_raw(2, 5000)
        # unknown channel and automation channel
        project = template_project()
        for index in (99, 13):
            with self.assertRaises(FlpError):
                project.set_channel_volume_raw(index, 5000)
        self.assertEqual(len(starts(lambda eid: eid == 219)), 18)


@needs_template
@needs_m1
class TestPlanValidation(unittest.TestCase):
    def test_level_on_schema_1_1_is_valid(self):
        result = music_plan.validate(level_plan(kick=0.5, hat=1.25), TEMPLATE, ROOT)
        self.assertTrue(result.ok, result.errors)

    def test_schema_1_0_stays_valid_and_rejects_level(self):
        plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
        self.assertEqual(plan["schema_version"], "1.0")
        self.assertTrue(music_plan.validate(plan, TEMPLATE, ROOT).ok)
        self.assertTrue(music_plan.validate(plan, TEMPLATE).ok)
        plan["parts"][0]["level"] = 1.0
        self.assertEqual(codes(plan), {"LEVEL_NEEDS_1_1"})

    def test_unknown_schema_version(self):
        plan = level_plan()
        plan["schema_version"] = "1.6"
        self.assertEqual(codes(plan), {"UNSUPPORTED_VERSION"})

    def test_level_range_and_type(self):
        for bad, code in ((0.09, "OUT_OF_RANGE"), (4.01, "OUT_OF_RANGE"), (0, "OUT_OF_RANGE"), (-1, "OUT_OF_RANGE"),
                          ("1", "WRONG_TYPE"), (True, "WRONG_TYPE"), (float("nan"), "NOT_FINITE")):
            self.assertEqual(codes(level_plan(kick=bad)), {code}, bad)
        for good in (0.1, 1, 1.0, 0.5):
            self.assertTrue(music_plan.validate(level_plan(kick=good), TEMPLATE, ROOT).ok, good)

    def test_level_on_an_unknown_role_is_the_unknown_role_error(self):
        plan = level_plan(kick=1.0)
        plan["parts"][0]["role"] = "cowbell"
        self.assertIn("UNKNOWN_ROLE", codes(plan))

    def test_exceeding_the_raw_maximum_is_an_error_not_a_clamp(self):
        # 10000 * 1.28 = 12800 is the largest allowed; 1.2801 rounds to 12801
        self.assertTrue(music_plan.validate(level_plan(hat=1.28), TEMPLATE, ROOT).ok)
        result = music_plan.validate(level_plan(hat=1.3), TEMPLATE, ROOT)
        self.assertEqual([e["code"] for e in result.errors], ["LEVEL_EXCEEDS_MAX"])
        self.assertIn("1.28", result.errors[0]["message"])
        self.assertTrue(result.errors[0]["path"].endswith(".level"))

    def test_the_maximum_needs_the_template_root(self):
        # without a root only the 0.1..4.0 range can be checked
        self.assertTrue(music_plan.validate(level_plan(hat=4.0), TEMPLATE).ok)
        self.assertEqual(codes(level_plan(hat=4.0)), {"LEVEL_EXCEEDS_MAX"})

    def test_unreadable_template_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = music_plan.validate(level_plan(hat=1.0), TEMPLATE, Path(tmp))
        self.assertEqual([e["code"] for e in result.errors], ["LEVEL_TEMPLATE_UNREADABLE"])

    def test_conversion_emits_channel_levels_only_when_asked(self):
        plan = level_plan(hat=1.25, kick=0.5)
        converted = music_plan.to_arrangement_plan(plan, TEMPLATE, ROOT / "x.flp", ROOT)
        self.assertEqual(converted["channel_levels"],
                         [{"channel": 15, "expected_channel_name": "Kick STCU091", "level": 0.5},
                          {"channel": 2, "expected_channel_name": "808 HiHat", "level": 1.25}])
        stem = music_plan.to_arrangement_plan(plan, TEMPLATE, ROOT / "x.flp", ROOT, only_roles=["hat"])
        self.assertEqual([e["channel"] for e in stem["channel_levels"]], [2])
        plain = music_plan.to_arrangement_plan(level_plan(), TEMPLATE, ROOT / "x.flp", ROOT)
        self.assertNotIn("channel_levels", plain)

    def test_input_plan_is_not_mutated(self):
        plan = level_plan(hat=1.25)
        snapshot = copy.deepcopy(plan)
        music_plan.to_arrangement_plan(plan, TEMPLATE, ROOT / "x.flp", ROOT)
        self.assertEqual(plan, snapshot)


@needs_template
@needs_m1
class TestBuilder(unittest.TestCase):
    def build(self, tmp, levels, version="1.3"):
        plan = music_plan.to_arrangement_plan(level_plan(), TEMPLATE, Path(tmp) / "out.flp", ROOT)
        plan["schema_version"] = version
        if levels is not None:
            plan["channel_levels"] = levels
        return arrangement_build.build(plan, base_dir=ROOT)

    def test_builder_applies_and_reports_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.build(tmp, [{"channel": 2, "expected_channel_name": "808 HiHat", "level": 1.2}])
            self.assertEqual(report["channel_levels"], [{"channel": 2, "name": "808 HiHat", "level": 1.2,
                                                         "raw_before": 10000, "raw_after": 12000}])
            built = Project.parse(Path(report["output_flp"]).read_bytes())
            self.assertEqual(built.channel_volume_raw(2), 12000)
            self.assertEqual(built.channel_volume_raw(15), DEFAULT_RAW)

    def test_without_levels_the_output_is_identical_to_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = self.build(tmp, None)
            self.assertEqual(plain["channel_levels"], [])
        with tempfile.TemporaryDirectory() as tmp:
            empty = self.build(tmp, [])
            self.assertEqual(empty["output_sha256"], plain["output_sha256"])

    def test_builder_refuses_bad_entries(self):
        good = {"channel": 2, "expected_channel_name": "808 HiHat", "level": 1.0}
        cases = [
            ({**good, "level": 1.3}, "LEVEL_EXCEEDS_MAX"),
            ({**good, "level": 0.05}, "INVALID_VALUE"),
            ({**good, "level": True}, "INVALID_VALUE"),
            ({**good, "channel": 1}, "CHANNEL_IDENTITY_MISMATCH"),
            ({**good, "expected_channel_name": "nope"}, "CHANNEL_IDENTITY_MISMATCH"),
            ({"channel": 2, "level": 1.0}, "INVALID_VALUE"),
        ]
        for entry, code in cases:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
                self.build(tmp, [entry])
            self.assertEqual(ctx.exception.code, code, entry)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
            self.build(tmp, [good, good])
        self.assertEqual(ctx.exception.code, "INVALID_VALUE")
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
            self.build(tmp, [good], version="1.2")
        self.assertIn(ctx.exception.code, {"UNSUPPORTED_FEATURE", "INVALID_VALUE"})


@unittest.skipIf(tp.np is None, "numpy not installed")
class TestPipelineLevels(tp.PipelineCase):
    def setUp(self):
        super().setUp()
        self.plan = level_plan(hat=1.2, kick=0.5)
        self.write_plan(self.plan)

    def test_run_records_applied_levels_and_writes_them_into_the_flps(self):
        record = self.run_pipeline(tp.FakeRenderer(self.plan), stems=True)
        self.assertEqual(record["status"], "ok", record["checks"])
        expected = [{"role": "kick", "channel": 15, "level": 0.5, "raw_before": 10000, "raw_after": 5000},
                    {"role": "hat", "channel": 2, "level": 1.2, "raw_before": 10000, "raw_after": 12000}]
        self.assertEqual(sorted(record["levels"], key=lambda e: e["role"]), sorted(expected, key=lambda e: e["role"]))
        self.assertEqual(self.run_json()["levels"], record["levels"])
        mix = Project.parse((self.out / "mix.flp").read_bytes())
        self.assertEqual((mix.channel_volume_raw(15), mix.channel_volume_raw(2)), (5000, 12000))
        hat = Project.parse((self.out / "stem-hat.flp").read_bytes())
        self.assertEqual(hat.channel_volume_raw(2), 12000)  # only_roles stems keep the same level
        self.assertEqual([e["role"] for e in record["flp"]["stem-hat"]["levels"]], ["hat"])
        self.assertEqual(record["flp"]["stem-bass"]["levels"], [])
        bass = Project.parse((self.out / "stem-bass.flp").read_bytes())
        self.assertEqual(bass.channel_volume_raw(2), DEFAULT_RAW)

    def test_plan_without_level_records_an_empty_list(self):
        plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
        self.write_plan(plan)
        record = self.run_pipeline(tp.FakeRenderer(plan))
        self.assertEqual(record["levels"], [])
        mix = Project.parse((self.out / "mix.flp").read_bytes())
        self.assertEqual(mix.channel_volume_raw(2), DEFAULT_RAW)

    def test_a_level_over_the_maximum_is_rejected_before_any_build(self):
        plan = level_plan(hat=2.0)
        self.write_plan(plan)
        renderer = tp.FakeRenderer(plan)
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "rejected")
        self.assertEqual([e["code"] for e in record["validation"]["errors"]], ["LEVEL_EXCEEDS_MAX"])
        self.assertEqual(renderer.calls, [])
        self.assertFalse((self.out / "mix.flp").exists())


if __name__ == "__main__":
    unittest.main()
