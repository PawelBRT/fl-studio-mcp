"""MusicPlan 1.2: several parts per role. Run: python -B tests/test_music_plan_12.py (no FL needed)."""
import copy
import tempfile
import unittest
from pathlib import Path

import _paths  # noqa: F401  (puts the repo root on sys.path)
from _paths import needs_template  # noqa: E402
from fl_studio.flp import build as arrangement_build  # noqa: E402
from fl_studio.music import plan as music_plan  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = music_plan.load_template(ROOT / "fl_studio" / "templates" / "rhythm-techno-v4.template.json")


def note(start=0.0, length=0.25, key=60, velocity=100):
    return {"start_beats": start, "length_beats": length, "key": key, "velocity": velocity}


def plan12():
    """8 bars: kick (1 part), bass with 2 parts, arp with 3 parts; 1-bar patterns."""
    return {
        "schema_version": "1.2", "title": "t", "template": "rhythm-techno-v4", "bpm": 136.0,
        "key": {"tonic": "A", "mode": "minor"}, "bars": 8,
        "parts": [
            {"role": "kick", "pattern_bars": 1, "notes": [note(b) for b in range(4)]},
            {"role": "bass", "id": "bass-a", "pattern_bars": 1, "notes": [note(0.0, 0.5, 57), note(3.0, 0.5, 60)]},
            {"role": "arp", "id": "arp-a", "pattern_bars": 1, "notes": [note(0.0, 0.25, 69), note(3.0, 0.25, 72)]},
            {"role": "bass", "id": "bass-b", "pattern_bars": 1, "notes": [note(0.0, 0.5, 52), note(3.5, 0.5, 55)]},
            {"role": "arp", "id": "arp-b", "pattern_bars": 1, "notes": [note(1.0, 0.25, 76), note(3.0, 0.25, 79)]},
            {"role": "arp", "id": "arp-c", "pattern_bars": 1, "notes": [note(0.0, 0.25, 81), note(2.0, 0.25, 84)]},
        ],
        "sections": [
            {"role": "kick", "bar_start": 1, "bars": 8},
            {"part": "bass-a", "bar_start": 1, "bars": 4}, {"part": "bass-b", "bar_start": 5, "bars": 4},
            {"part": "arp-a", "bar_start": 1, "bars": 2}, {"part": "arp-b", "bar_start": 3, "bars": 3},
            {"part": "arp-c", "bar_start": 6, "bars": 3},
        ],
    }


def check(plan):
    return music_plan.validate(plan, TEMPLATE, ROOT)


def errors(plan):
    return {e["code"] for e in check(plan).errors}


class TestValidation12(unittest.TestCase):
    def test_valid_plan_has_no_problems(self):
        result = check(plan12())
        self.assertEqual((result.errors, result.warnings), ([], []))

    def test_part_id_default_is_role_and_must_be_unique(self):
        plan = plan12()
        plan["parts"][5]["id"] = "bass-a"
        self.assertIn("DUPLICATE_PART_ID", errors(plan))
        plan = plan12()
        plan["parts"].append({"role": "arp", "pattern_bars": 1, "notes": [note(0, 0.25, 69)]})
        plan["parts"].append({"role": "arp", "pattern_bars": 1, "notes": [note(0, 0.25, 70)]})  # default id "arp" twice
        self.assertIn("DUPLICATE_PART_ID", errors(plan))
        plan = plan12()
        plan["parts"][1]["id"] = "arp"
        plan["parts"].append({"role": "arp", "pattern_bars": 1, "notes": [note(0, 0.25, 69)]})  # default id clashes
        self.assertIn("DUPLICATE_PART_ID", errors(plan))

    def test_part_id_shape(self):
        for bad in ("Bass", "-a", "a_b", "", "x" * 33, 5):
            plan = plan12()
            plan["parts"][1]["id"] = bad
            self.assertIn("INVALID_PART_ID", errors(plan), bad)
        plan = plan12()
        plan["parts"][1]["id"] = "x" * 32
        plan["sections"][1]["part"] = "x" * 32
        self.assertEqual(errors(plan), set())

    def test_section_needs_exactly_one_of_part_and_role(self):
        plan = plan12()
        plan["sections"][1]["role"] = "bass"
        self.assertIn("SECTION_PART_OR_ROLE", errors(plan))
        plan = plan12()
        del plan["sections"][1]["part"]
        self.assertIn("SECTION_PART_OR_ROLE", errors(plan))

    def test_role_reference_must_be_unambiguous(self):
        plan = plan12()
        plan["sections"][1] = {"role": "bass", "bar_start": 1, "bars": 4}
        self.assertIn("SECTION_ROLE_AMBIGUOUS", errors(plan))
        plan = plan12()
        plan["sections"].append({"role": "clap", "bar_start": 1, "bars": 1})
        self.assertIn("SECTION_NO_PART", errors(plan))

    def test_unknown_part_reference(self):
        plan = plan12()
        plan["sections"][1]["part"] = "nope"
        self.assertIn("SECTION_NO_PART", errors(plan))

    def test_sections_of_one_role_may_not_overlap_across_parts(self):
        plan = plan12()
        plan["sections"][2]["bar_start"] = 4  # bass-b 4..7 overlaps bass-a 1..4
        self.assertIn("SECTION_OVERLAP", errors(plan))

    def test_section_length_follows_its_own_part(self):
        plan = plan12()
        plan["parts"][1]["pattern_bars"] = 2
        plan["parts"][1]["notes"] = [note(0.0, 0.5, 57), note(7.0, 0.5, 60)]
        plan["sections"][1]["bars"] = 3
        self.assertIn("SECTION_NOT_MULTIPLE", errors(plan))

    @needs_template
    def test_level_is_per_role(self):
        plan = plan12()
        plan["parts"][1]["level"] = 0.8
        self.assertEqual(errors(plan), set())  # on one part only
        plan["parts"][3]["level"] = 0.8
        self.assertEqual(errors(plan), set())  # equal on all
        plan["parts"][3]["level"] = 0.7
        self.assertIn("LEVEL_CONFLICT", errors(plan))

    def test_unused_part_is_a_warning(self):
        plan = plan12()
        del plan["sections"][4]  # arp-b
        result = check(plan)
        self.assertEqual(result.errors, [])
        self.assertEqual([w["path"] for w in result.warnings if w["code"] == "UNUSED_PART"], ["parts[4]"])

    def test_warnings_stay_per_part(self):
        plan = plan12()
        plan["parts"][1]["notes"].append(note(1.0, 0.25, 58))  # A#: out of scale
        plan["parts"][3]["pattern_bars"] = 2  # no note in bar 2
        plan["sections"][2]["bars"] = 4
        result = check(plan)
        self.assertEqual(result.errors, [])
        paths = {(w["code"], w["path"]) for w in result.warnings}
        self.assertIn(("OUT_OF_SCALE", "parts[1]"), paths)
        self.assertIn(("SHORT_PATTERN", "parts[3]"), paths)
        plan["bars"] = 10
        self.assertIn("EMPTY_BAR", {w["code"] for w in check(plan).warnings})

    def test_more_patterns_than_the_builder_allows(self):
        plan = plan12()
        plan["parts"] = [{"role": "arp", "id": f"a{i}", "pattern_bars": 1, "notes": [note(0, 0.25, 69)]}
                         for i in range(1000)]
        plan["sections"] = [{"part": "a0", "bar_start": 1, "bars": 1}]
        self.assertIn("TOO_MANY_PATTERNS", errors(plan))

    def test_1_2_fields_need_1_2(self):
        for version in ("1.0", "1.1"):
            plan = plan12()
            plan["schema_version"] = version
            plan["parts"] = plan["parts"][:2]
            plan["sections"] = [{"role": "kick", "bar_start": 1, "bars": 8}]
            self.assertIn("ID_NEEDS_1_2", errors(plan))
            plan["parts"][1].pop("id")
            plan["sections"].append({"part": "bass", "bar_start": 1, "bars": 4})
            self.assertIn("PART_NEEDS_1_2", errors(plan))

    def test_1_0_and_1_1_still_reject_two_parts_per_role_and_unused_parts(self):
        for version in ("1.0", "1.1"):
            plan = {"schema_version": version, "title": "t", "template": "rhythm-techno-v4", "bpm": 136.0,
                    "key": {"tonic": "A", "mode": "minor"}, "bars": 1,
                    "parts": [{"role": "kick", "pattern_bars": 1, "notes": [note()]},
                              {"role": "kick", "pattern_bars": 1, "notes": [note()]},
                              {"role": "bass", "pattern_bars": 1, "notes": [note(0, 0.5, 57)]}],
                    "sections": [{"role": "kick", "bar_start": 1, "bars": 1}]}
            self.assertEqual(errors(plan), {"DUPLICATE_ROLE", "PART_NO_SECTION"})

    def test_level_in_1_0_still_needs_1_1(self):
        plan = plan12()
        plan["schema_version"] = "1.0"
        plan["parts"] = plan["parts"][:1]
        plan["sections"] = [{"role": "kick", "bar_start": 1, "bars": 8}]
        plan["parts"][0]["level"] = 0.6
        self.assertEqual(errors(plan), {"LEVEL_NEEDS_1_1"})


class TestConversion12(unittest.TestCase):
    def convert(self, plan, **kwargs):
        return music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out/mix.flp"), ROOT, **kwargs)

    @needs_template
    def test_first_part_replaces_the_slot_and_the_rest_are_new_patterns(self):
        out = self.convert(plan12())
        by_id = {p["id"]: p for p in out["new_patterns"]}
        self.assertEqual(list(by_id), ["kick", "bass-a", "arp-a", "bass-b", "arp-b", "arp-c"])
        self.assertEqual(by_id["bass-a"]["replace_pattern"], 4)
        self.assertEqual(by_id["arp-a"]["replace_pattern"], 6)
        for extra in ("bass-b", "arp-b", "arp-c"):
            self.assertNotIn("replace_pattern", by_id[extra])
        self.assertEqual({by_id[i]["channel"] for i in ("bass-a", "bass-b")}, {14})
        self.assertEqual({by_id[i]["channel"] for i in ("arp-a", "arp-b", "arp-c")}, {17})
        clips = {c["id"]: c for c in out["clips"]}
        self.assertEqual(clips["bass-b-5"]["source"], {"new_pattern": "bass-b"})
        self.assertEqual({c["track"] for c in out["clips"] if c["id"].startswith("bass")}, {4})
        self.assertEqual(len(out["clips"]), 8 + 4 + 4 + 2 + 3 + 3)
        self.assertEqual(len({c["id"] for c in out["clips"]}), len(out["clips"]))

    @needs_template
    def test_stems_keep_every_part_of_a_role(self):
        out = self.convert(plan12(), only_roles=["arp"])
        self.assertEqual([p["id"] for p in out["new_patterns"]], ["arp-a", "arp-b", "arp-c"])
        self.assertEqual(sum(1 for p in out["new_patterns"] if "replace_pattern" in p), 1)
        self.assertEqual({c["track"] for c in out["clips"]}, {6})

    @needs_template
    def test_level_is_emitted_once_per_role(self):
        plan = plan12()
        plan["parts"][0]["level"] = 0.6
        plan["parts"][1]["level"] = 0.8
        plan["parts"][3]["level"] = 0.8
        out = self.convert(plan)
        self.assertEqual([(e["channel"], e["level"]) for e in out["channel_levels"]], [(15, 0.6), (14, 0.8)])
        self.assertEqual([e["channel"] for e in self.convert(plan, only_roles=["bass"])["channel_levels"]], [14])

    @needs_template
    def test_role_reference_resolves_for_a_single_part_role(self):
        out = self.convert(plan12())
        self.assertIn("kick-1", {c["id"] for c in out["clips"]})

    @needs_template
    def test_builder_accepts_the_plan_in_a_dry_run(self):
        plan = plan12()
        plan["parts"][0]["level"] = 0.6
        with tempfile.TemporaryDirectory() as tmp:
            out = self.convert(plan)
            out["output_flp"] = str(Path(tmp) / "mix.flp")
            out["dry_run"] = True
            report = arrangement_build.build(out, base_dir=ROOT)
        patterns = report["new_patterns"]
        self.assertEqual(set(patterns), {"kick", "bass-a", "arp-a", "bass-b", "arp-b", "arp-c"})
        self.assertEqual(len({p["pattern"] for p in patterns.values()}), 6)
        self.assertEqual((patterns["bass-a"]["pattern"], patterns["arp-a"]["pattern"]), (4, 6))
        self.assertTrue(all(patterns[i]["pattern"] > 6 for i in ("bass-b", "arp-b", "arp-c")))

    def test_input_plan_not_mutated(self):
        plan = plan12()
        before = copy.deepcopy(plan)
        self.convert(plan)
        self.assertEqual(plan, before)

    @needs_template
    def test_1_1_conversion_is_unchanged(self):
        plan = plan12()
        plan["schema_version"] = "1.1"
        plan["parts"] = [{k: v for k, v in p.items() if k != "id"} for p in plan["parts"][:2]]
        plan["sections"] = [{"role": "kick", "bar_start": 1, "bars": 8}, {"role": "bass", "bar_start": 1, "bars": 4}]
        plan["parts"][1]["level"] = 0.9
        out = self.convert(plan)
        self.assertEqual([p["id"] for p in out["new_patterns"]], ["kick", "bass"])
        self.assertTrue(all("replace_pattern" in p for p in out["new_patterns"]))
        self.assertEqual(out["channel_levels"][0]["level"], 0.9)


if __name__ == "__main__":
    unittest.main()
