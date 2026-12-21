"""Mixer insert volume in the FLP (event 225, id 0xC0) and MusicPlan ``mix_level``. No FL is started.

Reads the real template read-only; every write happens on in-memory copies or in temp dirs.
Run: python -B tests/test_mixer_levels.py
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
from fl_studio.flp.format import FlpError, Project  # noqa: E402
from fl_studio.music import plan as music_plan  # noqa: E402
import test_pipeline as tp  # noqa: E402

TEMPLATE = music_plan.load_template(ROOT / "fl_studio" / "templates" / "rhythm-techno-v4.template.json")
DEFAULT_RAW = 12800  # docs/FLP-MIXER-LEVELS.md: FL's 0.8 / 0 dB
V10 = ROOT / "projects" / "rhythm-techno-01" / "Rhythm-Techno-Extended-v10-premix.flp"
# live readings of projects/rhythm-techno-01/v10-live-evidence.json (volume_normalized) per insert
V10_LIVE = {2: 0.6484375, 3: 0.6484375, 4: 0.6484375, 5: 0.6015625, 6: 0.582, 7: 0.6484375, 8: 0.6484375}


def template_project() -> Project:
    return Project.parse(TEMPLATE_FLP.read_bytes())


def mix_plan(**levels):
    plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
    plan["schema_version"] = "1.1"
    for part in plan["parts"]:
        if part["role"] in levels:
            part["mix_level"] = levels[part["role"]]
    return plan


def codes(plan, template=TEMPLATE):
    return {e["code"] for e in music_plan.validate(plan, template, ROOT).errors}


class TestProofAgainstLiveReadings(unittest.TestCase):
    @unittest.skipUnless(V10.is_file(), "needs the user's v10-premix FLP (projects/ is not in git)")
    def test_v10_saved_values_equal_the_live_readings(self):
        project = Project.parse(V10.read_bytes())
        for insert, live in V10_LIVE.items():
            self.assertAlmostEqual(project.mixer_volume_raw(insert) / 16000, live, places=9, msg=insert)
        self.assertEqual(project.mixer_volume_raw(1), DEFAULT_RAW)  # untouched insert: live 0.8
        self.assertEqual(project.mixer_volume_raw(9), DEFAULT_RAW)


@needs_template
class TestReader(unittest.TestCase):
    def test_template_inserts_are_at_the_default(self):
        project = template_project()
        for insert in range(0, 17):
            self.assertEqual(project.mixer_volume_raw(insert), DEFAULT_RAW, insert)
        self.assertIsNone(project.mixer_volume_raw(100))  # no such insert

    def test_insert_names_match_the_live_names(self):
        project = template_project()
        self.assertEqual([project.mixer_insert_name(i) for i in range(0, 9)],
                         ["", "Lead Vocal", "Withoul Vocal 1", "Withoul Vocal 2", "Withoul Vocal 3",
                          "Lead Vocal Removed", "", "", ""])
        self.assertIsNone(project.mixer_insert_name(99))

    def test_descriptor_inserts_match_the_file(self):
        project = template_project()
        info = project.channel_info()
        for role, spec in TEMPLATE["roles"].items():
            self.assertEqual(info[spec["channel"]]["mixer_insert"], spec["insert"], role)
            self.assertEqual(project.mixer_insert_name(spec["insert"]), spec["insert_name"], role)
        inserts = [spec["insert"] for spec in TEMPLATE["roles"].values()]
        self.assertEqual(len(inserts), len(set(inserts)))  # no two roles share an insert


@needs_template
class TestWriter(unittest.TestCase):
    def test_changes_exactly_the_value_bytes_of_one_record(self):
        project = template_project()
        before = project.serialize()
        self.assertEqual(before, TEMPLATE_FLP.read_bytes())
        project.set_mixer_volume_raw(3, 9600)
        after = project.serialize()
        self.assertEqual(len(after), len(before))
        diff = [k for k, (a, b) in enumerate(zip(before, after)) if a != b]
        self.assertTrue(1 <= len(diff) <= 2 and diff[-1] - diff[0] <= 1)  # 0x3200 -> 0x2580: two bytes
        old, new = Project.parse(before), Project.parse(after)
        changed = [k for k, (x, y) in enumerate(zip(old.events, new.events)) if x != y]
        self.assertEqual(len(changed), 1)
        old_data, new_data = old.events[changed[0]][1], new.events[changed[0]][1]
        self.assertEqual(old.events[changed[0]][0], 225)
        offsets = [o for o in range(0, len(old_data), 12) if old_data[o:o + 12] != new_data[o:o + 12]]
        self.assertEqual(len(offsets), 1)
        o = offsets[0]
        self.assertEqual(old_data[o:o + 8], new_data[o:o + 8])  # reserved, id, slot untouched
        self.assertEqual(struct.unpack_from("<BBH", new_data, o + 4), (0xC0, 0x1F, 0x7000 + 3 * 64))
        self.assertEqual(struct.unpack_from("<I", new_data, o + 8)[0], 9600)
        self.assertEqual(new.mixer_volume_raw(3), 9600)
        self.assertEqual(new.mixer_volume_raw(2), DEFAULT_RAW)

    def test_everything_else_survives_and_noop_is_byte_identical(self):
        project = template_project()
        notes, items, info = project.patterns(), project.playlist(), project.channel_info()
        project.set_mixer_volume_raw(7, 6400)
        again = Project.parse(project.serialize())
        self.assertEqual((again.patterns(), again.playlist(), again.channel_info()), (notes, items, info))
        self.assertEqual(again.channel_volume_raw(15), 10000)  # channel level untouched
        same = template_project()
        same.set_mixer_volume_raw(7, DEFAULT_RAW)
        self.assertEqual(same.serialize(), TEMPLATE_FLP.read_bytes())

    def test_range_types_and_master(self):
        project = template_project()
        for bad in (-1, 12801, 16000, 1.5, True, "1", None):
            with self.assertRaises(FlpError, msg=repr(bad)):
                project.set_mixer_volume_raw(3, bad)
        for bad in (-1, 127, 1.0, True, None):
            with self.assertRaises(FlpError, msg=repr(bad)):
                project.set_mixer_volume_raw(bad, 100)
        with self.assertRaises(FlpError):
            project.set_mixer_volume_raw(0, 6400)  # master is refused ...
        project.set_mixer_volume_raw(0, 6400, allow_master=True)  # ... unless allowed explicitly
        self.assertEqual(project.mixer_volume_raw(0), 6400)

    def test_refuses_unknown_layouts(self):
        base = template_project()
        at = next(k for k, (eid, _) in enumerate(base.events) if eid == 225)
        data = base.events[at][1]
        odd = template_project()
        odd.events[at] = (225, data[:-5])
        with self.assertRaises(FlpError):
            odd.set_mixer_volume_raw(3, 100)
        with self.assertRaises(FlpError):
            odd.mixer_volume_raw(3)
        twice = template_project()
        twice.events.insert(at, twice.events[at])
        with self.assertRaises(FlpError):
            twice.set_mixer_volume_raw(3, 100)
        missing = template_project()
        del missing.events[at]
        with self.assertRaises(FlpError):
            missing.set_mixer_volume_raw(3, 100)
        # the volume record of insert 3 twice
        slot = struct.pack("<IBBH", 0, 0xC0, 0x1F, 0x7000 + 3 * 64)
        offset = next(o for o in range(0, len(data), 12) if data[o:o + 8] == slot)
        dup = template_project()
        dup.events[at] = (225, data + data[offset:offset + 12])
        with self.assertRaises(FlpError):
            dup.set_mixer_volume_raw(3, 100)
        # an insert without a record: reader None, writer FlpError
        self.assertIsNone(template_project().mixer_volume_raw(100))
        with self.assertRaises(FlpError):
            template_project().set_mixer_volume_raw(100, 100)


@needs_template
@needs_m1
class TestPlanValidation(unittest.TestCase):
    def test_descriptor_has_the_derived_insert_for_every_role(self):
        self.assertEqual({r: (s["insert"], s["insert_name"]) for r, s in TEMPLATE["roles"].items()},
                         {"kick": (7, ""), "clap": (2, "Withoul Vocal 1"), "hat": (3, "Withoul Vocal 2"),
                          "bass": (6, ""), "stabs": (5, "Lead Vocal Removed"), "arp": (8, "")})

    def test_mix_level_valid_and_versions(self):
        self.assertTrue(music_plan.validate(mix_plan(kick=0.5, hat=1.0), TEMPLATE, ROOT).ok)
        plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
        plan["parts"][0]["mix_level"] = 1.0
        self.assertEqual(codes(plan), {"LEVEL_NEEDS_1_1"})

    def test_range_and_type(self):
        for bad, code in ((0.09, "OUT_OF_RANGE"), (4.01, "OUT_OF_RANGE"), ("1", "WRONG_TYPE"),
                          (True, "WRONG_TYPE"), (float("nan"), "NOT_FINITE")):
            self.assertEqual(codes(mix_plan(kick=bad)), {code}, bad)

    def test_above_the_proven_maximum_is_an_error(self):
        # inserts sit at the proven maximum 12800, so nothing above 1.0 is allowed
        result = music_plan.validate(mix_plan(hat=1.01), TEMPLATE, ROOT)
        self.assertEqual([e["code"] for e in result.errors], ["MIX_LEVEL_EXCEEDS_MAX"])
        self.assertIn("1.0000", result.errors[0]["message"])
        self.assertTrue(music_plan.validate(mix_plan(hat=1.0), TEMPLATE, ROOT).ok)
        self.assertEqual(codes(mix_plan(hat=4.0)), {"MIX_LEVEL_EXCEEDS_MAX"})
        self.assertTrue(music_plan.validate(mix_plan(hat=4.0), TEMPLATE).errors == [])  # needs the root

    def test_role_without_insert_in_the_descriptor(self):
        template = copy.deepcopy(TEMPLATE)
        del template["roles"]["hat"]["insert"]
        self.assertEqual(codes(mix_plan(hat=0.5), template), {"MIX_LEVEL_NO_INSERT"})

    def test_descriptor_name_that_does_not_match_the_file(self):
        template = copy.deepcopy(TEMPLATE)
        template["roles"]["hat"]["insert_name"] = "Hi-hat"
        self.assertEqual(codes(mix_plan(hat=0.5), template), {"MIX_TEMPLATE_MISMATCH"})

    def test_roles_sharing_an_insert_must_agree(self):
        template = copy.deepcopy(TEMPLATE)
        template["roles"]["clap"].update(insert=3, insert_name="Withoul Vocal 2")  # clap now on the hat's insert
        self.assertEqual(codes(mix_plan(hat=0.5, clap=0.6), template), {"MIX_LEVEL_CONFLICT"})
        self.assertTrue(music_plan.validate(mix_plan(hat=0.5, clap=0.5), template, ROOT).ok)
        converted = music_plan.to_arrangement_plan(mix_plan(hat=0.5, clap=0.5), template, ROOT / "x.flp", ROOT)
        self.assertEqual(converted["mixer_levels"],
                         [{"insert": 3, "expected_insert_name": "Withoul Vocal 2", "level": 0.5}])

    def test_unreadable_template_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = music_plan.validate(mix_plan(hat=0.5), TEMPLATE, Path(tmp))
        self.assertEqual([e["code"] for e in result.errors], ["MIX_TEMPLATE_UNREADABLE"])

    def test_conversion_emits_mixer_levels_only_when_asked(self):
        plan = mix_plan(hat=0.5, kick=0.25)
        converted = music_plan.to_arrangement_plan(plan, TEMPLATE, ROOT / "x.flp", ROOT)
        self.assertEqual(converted["mixer_levels"],
                         [{"insert": 7, "expected_insert_name": "", "level": 0.25},
                          {"insert": 3, "expected_insert_name": "Withoul Vocal 2", "level": 0.5}])
        self.assertNotIn("channel_levels", converted)
        stem = music_plan.to_arrangement_plan(plan, TEMPLATE, ROOT / "x.flp", ROOT, only_roles=["hat"])
        self.assertEqual([e["insert"] for e in stem["mixer_levels"]], [3])
        self.assertNotIn("mixer_levels", music_plan.to_arrangement_plan(mix_plan(), TEMPLATE, ROOT / "x.flp", ROOT))

    def test_input_plan_is_not_mutated(self):
        plan = mix_plan(hat=0.5)
        snapshot = copy.deepcopy(plan)
        music_plan.to_arrangement_plan(plan, TEMPLATE, ROOT / "x.flp", ROOT)
        self.assertEqual(plan, snapshot)


@needs_template
@needs_m1
class TestBuilder(unittest.TestCase):
    def build(self, tmp, levels, version="1.3"):
        plan = music_plan.to_arrangement_plan(mix_plan(), TEMPLATE, Path(tmp) / "out.flp", ROOT)
        plan["schema_version"] = version
        if levels is not None:
            plan["mixer_levels"] = levels
        return arrangement_build.build(plan, base_dir=ROOT)

    GOOD = {"insert": 3, "expected_insert_name": "Withoul Vocal 2", "level": 0.75}

    def test_builder_applies_and_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self.build(tmp, [self.GOOD])
            self.assertEqual(report["mixer_levels"], [{"insert": 3, "name": "Withoul Vocal 2", "level": 0.75,
                                                       "raw_before": 12800, "raw_after": 9600}])
            built = Project.parse(Path(report["output_flp"]).read_bytes())
            self.assertEqual(built.mixer_volume_raw(3), 9600)
            self.assertEqual(built.mixer_volume_raw(2), DEFAULT_RAW)
            self.assertEqual(built.channel_volume_raw(2), 10000)  # channel level is a separate lever

    def test_without_mixer_levels_the_output_is_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = self.build(tmp, None)
            self.assertEqual(plain["mixer_levels"], [])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.build(tmp, [])["output_sha256"], plain["output_sha256"])

    def test_builder_refuses_bad_entries(self):
        cases = [
            ({**self.GOOD, "level": 1.01}, "LEVEL_EXCEEDS_MAX"),
            ({**self.GOOD, "level": 0.05}, "INVALID_VALUE"),
            ({**self.GOOD, "level": True}, "INVALID_VALUE"),
            ({**self.GOOD, "insert": 0, "expected_insert_name": ""}, "INVALID_VALUE"),  # master
            ({**self.GOOD, "insert": 2}, "INSERT_IDENTITY_MISMATCH"),
            ({**self.GOOD, "expected_insert_name": "nope"}, "INSERT_IDENTITY_MISMATCH"),
            ({**self.GOOD, "expected_insert_name": 5}, "INVALID_VALUE"),
            ({**self.GOOD, "insert": 90, "expected_insert_name": ""}, "INSERT_IDENTITY_MISMATCH"),
            ({"insert": 3, "level": 0.5}, "INVALID_VALUE"),
        ]
        for entry, code in cases:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
                self.build(tmp, [entry])
            self.assertEqual(ctx.exception.code, code, entry)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
            self.build(tmp, [self.GOOD, self.GOOD])
        self.assertEqual(ctx.exception.code, "INVALID_VALUE")
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(arrangement_build.PlanError) as ctx:
            self.build(tmp, [self.GOOD], version="1.2")
        self.assertIn(ctx.exception.code, {"UNSUPPORTED_FEATURE", "INVALID_VALUE"})


@unittest.skipIf(tp.np is None, "numpy not installed")
@needs_template
@needs_m1
class TestPipelineMixerLevels(tp.PipelineCase):
    def setUp(self):
        super().setUp()
        self.plan = mix_plan(kick=0.5, hat=0.8)
        self.write_plan(self.plan)

    def test_run_records_applied_mixer_levels_and_writes_them_into_the_flps(self):
        record = self.run_pipeline(tp.FakeRenderer(self.plan), stems=True)
        self.assertEqual(record["status"], "ok", record["checks"])
        expected = [{"roles": ["kick"], "insert": 7, "insert_name": "", "level": 0.5,
                     "raw_before": 12800, "raw_after": 6400},
                    {"roles": ["hat"], "insert": 3, "insert_name": "Withoul Vocal 2", "level": 0.8,
                     "raw_before": 12800, "raw_after": 10240}]
        self.assertEqual(sorted(record["mixer_levels"], key=lambda e: e["insert"]),
                         sorted(expected, key=lambda e: e["insert"]))
        self.assertEqual(self.run_json()["mixer_levels"], record["mixer_levels"])
        self.assertEqual(record["levels"], [])  # channel levels are independent
        mix = Project.parse((self.out / "mix.flp").read_bytes())
        self.assertEqual((mix.mixer_volume_raw(7), mix.mixer_volume_raw(3)), (6400, 10240))
        hat = Project.parse((self.out / "stem-hat.flp").read_bytes())
        self.assertEqual((hat.mixer_volume_raw(3), hat.mixer_volume_raw(7)), (10240, DEFAULT_RAW))
        self.assertEqual([e["roles"] for e in record["flp"]["stem-hat"]["mixer_levels"]], [["hat"]])
        self.assertEqual(record["flp"]["stem-bass"]["mixer_levels"], [])

    def test_plan_without_mix_level_records_an_empty_list(self):
        plan = json.loads(tp.M1_PLAN.read_text(encoding="utf-8"))
        self.write_plan(plan)
        record = self.run_pipeline(tp.FakeRenderer(plan))
        self.assertEqual(record["mixer_levels"], [])
        mix = Project.parse((self.out / "mix.flp").read_bytes())
        self.assertEqual(mix.mixer_volume_raw(3), DEFAULT_RAW)

    def test_a_mix_level_over_the_maximum_is_rejected_before_any_build(self):
        plan = mix_plan(hat=1.2)
        self.write_plan(plan)
        renderer = tp.FakeRenderer(plan)
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "rejected")
        self.assertEqual([e["code"] for e in record["validation"]["errors"]], ["MIX_LEVEL_EXCEEDS_MAX"])
        self.assertEqual(renderer.calls, [])
        self.assertFalse((self.out / "mix.flp").exists())


if __name__ == "__main__":
    unittest.main()
