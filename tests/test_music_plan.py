"""Tests for music_plan. Run: python -B tests/test_music_plan.py (no FL needed)."""
import copy
import json
import sys
import unittest
from pathlib import Path

import _paths  # noqa: F401  (puts the repo root on sys.path)
from _paths import needs_m1, needs_m1_golden  # noqa: E402
from fl_studio.music import plan as music_plan  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = music_plan.load_template(ROOT / "fl_studio" / "templates" / "rhythm-techno-v4.template.json")
M1 = ROOT / "projects" / "m1-eight-bars"


def note(start=0.0, length=0.25, key=60, velocity=100):
    return {"start_beats": start, "length_beats": length, "key": key, "velocity": velocity}


def base_plan():
    """Two bars: a one-bar kick pattern played twice and a one-bar A minor bass played twice."""
    return {
        "schema_version": "1.0", "title": "t", "template": "rhythm-techno-v4", "bpm": 136.0,
        "key": {"tonic": "A", "mode": "minor"}, "bars": 2,
        "parts": [
            {"role": "kick", "pattern_bars": 1, "velocity_scale": 1.0,
             "notes": [note(b) for b in range(4)]},
            {"role": "bass", "pattern_bars": 1, "notes": [note(0.0, 0.5, 57, 90), note(3.0, 0.5, 60, 90)]},
        ],
        "sections": [{"role": "kick", "bar_start": 1, "bars": 2}, {"role": "bass", "bar_start": 1, "bars": 1},
                     {"role": "bass", "bar_start": 2, "bars": 1}],
    }


def check(plan):
    return music_plan.validate(plan, TEMPLATE)


class ValidateCase(unittest.TestCase):
    def assertError(self, plan, code, path=None):
        result = check(plan)
        found = [e for e in result.errors if e["code"] == code and (path is None or e["path"] == path)]
        self.assertTrue(found, f"{code} at {path} not in {result.errors}")
        return found[0]

    def assertWarning(self, plan, code, path=None):
        result = check(plan)
        found = [w for w in result.warnings if w["code"] == code and (path is None or w["path"] == path)]
        self.assertTrue(found, f"{code} at {path} not in {result.warnings}")
        return found[0]


class TestValid(ValidateCase):
    def test_base_plan_is_valid_without_warnings(self):
        result = check(base_plan())
        self.assertEqual((result.errors, result.warnings), ([], []))

    def test_never_raises_on_garbage(self):
        for bad in (None, 5, [], "x", {"parts": 3, "sections": {}, "key": []}):
            self.assertFalse(check(bad).ok)

    def test_collects_all_problems(self):
        plan = base_plan()
        plan["bars"] = 0
        plan["parts"][0]["notes"][0]["key"] = 61
        plan["parts"][1]["role"] = "kick"
        self.assertGreaterEqual(len(check(plan).errors), 3)

    def test_messages_name_path_and_value(self):
        plan = base_plan()
        plan["parts"][0]["notes"][0]["key"] = 61
        error = self.assertError(plan, "DRUM_KEY_MISMATCH", "parts[0].notes[0].key")
        self.assertIn("parts[0].notes[0].key", error["message"])
        self.assertIn("61", error["message"])


class TestTopLevel(ValidateCase):
    def test_unknown_top_level_field(self):
        plan = base_plan()
        plan["extra"] = 1
        self.assertError(plan, "UNKNOWN_FIELD", "$.extra")

    def test_missing_field(self):
        plan = base_plan()
        del plan["bars"]
        self.assertError(plan, "MISSING_FIELD", "$.bars")

    def test_unknown_field_in_note_part_section_key(self):
        for mutate, path in (
            (lambda p: p["parts"][0]["notes"][0].update(x=1), "parts[0].notes[0].x"),
            (lambda p: p["parts"][0].update(x=1), "parts[0].x"),
            (lambda p: p["sections"][0].update(x=1), "sections[0].x"),
            (lambda p: p["key"].update(x=1), "key.x"),
        ):
            plan = base_plan()
            mutate(plan)
            self.assertError(plan, "UNKNOWN_FIELD", path)

    def test_missing_field_in_note(self):
        plan = base_plan()
        del plan["parts"][0]["notes"][0]["velocity"]
        self.assertError(plan, "MISSING_FIELD", "parts[0].notes[0].velocity")

    def test_unsupported_version(self):
        plan = base_plan()
        plan["schema_version"] = "2.0"
        self.assertError(plan, "UNSUPPORTED_VERSION", "schema_version")

    def test_title_must_be_text(self):
        plan = base_plan()
        plan["title"] = ""
        self.assertError(plan, "WRONG_TYPE", "title")

    def test_template_and_bpm_mismatch(self):
        plan = base_plan()
        plan["template"], plan["bpm"] = "other", 120.0
        self.assertError(plan, "TEMPLATE_MISMATCH", "template")
        self.assertError(plan, "BPM_MISMATCH", "bpm")

    def test_bool_is_not_a_number(self):
        plan = base_plan()
        plan["bpm"] = True
        self.assertError(plan, "WRONG_TYPE", "bpm")
        plan = base_plan()
        plan["bars"] = True
        self.assertError(plan, "WRONG_TYPE", "bars")
        plan = base_plan()
        plan["parts"][0]["notes"][0]["velocity"] = True
        self.assertError(plan, "WRONG_TYPE", "parts[0].notes[0].velocity")

    def test_nan_and_inf_rejected(self):
        for value in (float("nan"), float("inf")):
            plan = base_plan()
            plan["parts"][0]["notes"][0]["start_beats"] = value
            self.assertError(plan, "NOT_FINITE", "parts[0].notes[0].start_beats")

    def test_bars_range(self):
        for value in (0, 513):
            plan = base_plan()
            plan["bars"] = value
            self.assertError(plan, "OUT_OF_RANGE", "bars")

    def test_key_values(self):
        plan = base_plan()
        plan["key"] = {"tonic": "H", "mode": "lydian"}
        self.assertError(plan, "INVALID_VALUE", "key.tonic")
        self.assertError(plan, "INVALID_VALUE", "key.mode")


class TestParts(ValidateCase):
    def test_pattern_bars_range(self):
        for value in (0, 17):
            plan = base_plan()
            plan["parts"][0]["pattern_bars"] = value
            self.assertError(plan, "OUT_OF_RANGE", "parts[0].pattern_bars")

    def test_unknown_role(self):
        plan = base_plan()
        plan["parts"][1]["role"] = "cowbell"
        self.assertError(plan, "UNKNOWN_ROLE", "parts[1].role")

    def test_duplicate_role(self):
        plan = base_plan()
        plan["parts"][1]["role"] = "kick"
        self.assertError(plan, "DUPLICATE_ROLE", "parts[1].role")

    def test_empty_parts_and_empty_notes(self):
        plan = base_plan()
        plan["parts"] = []
        self.assertError(plan, "EMPTY_PARTS", "parts")
        plan = base_plan()
        plan["parts"][0]["notes"] = []
        self.assertError(plan, "EMPTY_NOTES", "parts[0].notes")

    def test_too_many_notes(self):
        plan = base_plan()
        plan["parts"][0]["notes"] = [note()] * (music_plan.MAX_NOTES_PER_PART + 1)
        self.assertError(plan, "TOO_MANY_NOTES", "parts[0].notes")

    def test_velocity_scale_range(self):
        for value in (0, -1, 2.5):
            plan = base_plan()
            plan["parts"][0]["velocity_scale"] = value
            self.assertError(plan, "OUT_OF_RANGE", "parts[0].velocity_scale")
        plan = base_plan()
        plan["parts"][0]["velocity_scale"] = 2
        self.assertTrue(check(plan).ok)


class TestNotes(ValidateCase):
    def mutate(self, **changes):
        plan = base_plan()
        plan["parts"][0]["notes"][1].update(changes)
        return plan

    def test_start_out_of_pattern(self):
        for value in (-0.25, 4.0):
            self.assertError(self.mutate(start_beats=value), "START_OUT_OF_PATTERN", "parts[0].notes[1].start_beats")

    def test_length_must_be_positive(self):
        self.assertError(self.mutate(length_beats=0), "OUT_OF_RANGE", "parts[0].notes[1].length_beats")

    def test_off_grid(self):
        self.assertError(self.mutate(start_beats=1.3333), "OFF_GRID", "parts[0].notes[1].start_beats")
        self.assertError(self.mutate(length_beats=0.1), "OFF_GRID", "parts[0].notes[1].length_beats")

    def test_fine_grid_values_are_accepted(self):
        self.assertTrue(check(self.mutate(start_beats=1.0 + 1 / 96, length_beats=0.125)).ok)

    def test_note_past_pattern_end(self):
        self.assertError(self.mutate(start_beats=3.5, length_beats=1.0), "NOTE_PAST_PATTERN_END")

    def test_key_and_velocity_range(self):
        self.assertError(self.mutate(key=128), "OUT_OF_RANGE", "parts[0].notes[1].key")
        self.assertError(self.mutate(velocity=0), "OUT_OF_RANGE", "parts[0].notes[1].velocity")
        self.assertError(self.mutate(velocity=128), "OUT_OF_RANGE", "parts[0].notes[1].velocity")

    def test_drum_key_mismatch(self):
        self.assertError(self.mutate(key=61), "DRUM_KEY_MISMATCH", "parts[0].notes[1].key")

    def test_pitched_key_out_of_range(self):
        for value in (35, 68):
            plan = base_plan()
            plan["parts"][1]["notes"][0]["key"] = value
            self.assertError(plan, "KEY_OUT_OF_RANGE", "parts[1].notes[0].key")

    def test_overlap_same_key(self):
        plan = base_plan()
        plan["parts"][1]["notes"] = [note(0.0, 1.0, 57), note(0.5, 0.5, 57)]
        self.assertError(plan, "NOTE_OVERLAP", "parts[1].notes[1]")

    def test_touching_notes_and_chords_are_fine(self):
        plan = base_plan()
        plan["parts"][1]["notes"] = [note(0.0, 1.0, 57), note(1.0, 1.0, 57), note(0.0, 1.0, 60)]
        self.assertTrue(check(plan).ok)


class TestSections(ValidateCase):
    def test_section_without_part(self):
        plan = base_plan()
        plan["sections"].append({"role": "arp", "bar_start": 1, "bars": 1})
        self.assertError(plan, "SECTION_NO_PART", "sections[3].role")

    def test_bar_start_and_bars_range(self):
        plan = base_plan()
        plan["sections"][0]["bar_start"] = 0
        self.assertError(plan, "OUT_OF_RANGE", "sections[0].bar_start")
        plan = base_plan()
        plan["sections"][0]["bars"] = 0
        self.assertError(plan, "OUT_OF_RANGE", "sections[0].bars")

    def test_bars_multiple_of_pattern(self):
        plan = base_plan()
        plan["parts"][0]["pattern_bars"] = 2
        plan["parts"][0]["notes"] = [note(b) for b in range(8)]
        plan["sections"][0]["bars"] = 3
        self.assertError(plan, "SECTION_NOT_MULTIPLE", "sections[0].bars")

    def test_section_past_end(self):
        plan = base_plan()
        plan["sections"][0]["bars"] = 3
        self.assertError(plan, "SECTION_PAST_END", "sections[0].bars")

    def test_sections_overlap_per_role_only(self):
        plan = base_plan()
        plan["sections"].append({"role": "kick", "bar_start": 2, "bars": 1})
        self.assertError(plan, "SECTION_OVERLAP", "sections[3]")
        self.assertTrue(check(base_plan()).ok)  # kick and bass share bars without a problem

    def test_part_without_section(self):
        plan = base_plan()
        plan["sections"] = plan["sections"][:1]
        self.assertError(plan, "PART_NO_SECTION", "parts[1]")


class TestWarnings(ValidateCase):
    def test_out_of_scale_one_warning_per_part(self):
        plan = base_plan()
        plan["parts"][1]["notes"] = [note(b, 0.5, 58) for b in range(4)]  # A# is not in A minor
        result = check(plan)
        found = [w for w in result.warnings if w["code"] == "OUT_OF_SCALE"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["path"], "parts[1]")
        self.assertIn("4 notes", found[0]["message"])
        self.assertEqual(found[0]["message"].count("parts[1].notes["), 3)  # first three only
        self.assertTrue(result.ok)

    def test_drums_are_never_out_of_scale(self):
        self.assertFalse([w for w in check(base_plan()).warnings if w["code"] == "OUT_OF_SCALE"])

    def test_empty_bar(self):
        plan = base_plan()
        plan["bars"] = 3
        self.assertWarning(plan, "EMPTY_BAR", "bars[3]")
        self.assertTrue(check(plan).ok)

    def test_short_pattern(self):
        plan = base_plan()
        plan["parts"][0]["pattern_bars"] = 2
        plan["sections"][0]["bars"] = 2
        self.assertWarning(plan, "SHORT_PATTERN", "parts[0]")


class TestConversion(unittest.TestCase):
    def convert(self, plan, **kwargs):
        return music_plan.to_arrangement_plan(plan, TEMPLATE, Path("out/mix.flp"), ROOT, **kwargs)

    def test_structure(self):
        out = self.convert(base_plan())
        self.assertEqual((out["schema_version"], out["dry_run"], out["replace_playlist"]), ("1.3", False, True))
        self.assertEqual(out["template_sha256"], TEMPLATE["sha256"])
        self.assertEqual(out["time_signature_expected"], {"numerator": 4, "denominator": 4})
        pattern = out["new_patterns"][1]
        self.assertEqual((pattern["id"], pattern["channel"], pattern["replace_pattern"], pattern["expected_channel_name"]),
                         ("bass", 14, 4, "Bass (BAS Dark SW)"))
        self.assertEqual([c["id"] for c in out["clips"]], ["kick-1", "kick-2", "bass-1", "bass-2"])
        self.assertEqual(out["clips"][0]["bars"], 1.0)
        self.assertEqual([t["name"] for t in out["tracks"]], ["Kick", "Clap", "Hat", "Bass", "Stabs", "Arp"])

    def test_quarter_beats_become_the_builders_beats_in_six_eight(self):
        template = dict(TEMPLATE, time_signature=[6, 8])
        plan = base_plan()
        plan["parts"][0]["notes"] = [note(start=1.0, length=0.5)]
        for part in plan["parts"][1:]:      # a 6/8 bar holds three quarter notes, not four
            part["notes"] = [dict(n, start_beats=0.0) for n in part["notes"][:1]]
        out = music_plan.to_arrangement_plan(plan, template, Path("out/mix.flp"), ROOT, only_roles=["kick"])
        [converted] = out["new_patterns"][0]["notes"]
        self.assertEqual((converted["start_beats"], converted["length_beats"]), (2.0, 1.0))

    def test_velocity_scaling_and_clamp(self):
        plan = base_plan()
        plan["parts"][0]["velocity_scale"] = 0.01
        plan["parts"][1]["velocity_scale"] = 2.0
        out = self.convert(plan)
        self.assertEqual({n["velocity"] for n in out["new_patterns"][0]["notes"]}, {1})
        self.assertEqual({n["velocity"] for n in out["new_patterns"][1]["notes"]}, {127})

    def test_only_roles(self):
        out = self.convert(base_plan(), only_roles=["bass"])
        self.assertEqual([p["id"] for p in out["new_patterns"]], ["bass"])
        self.assertEqual({c["source"]["new_pattern"] for c in out["clips"]}, {"bass"})
        self.assertTrue(out["replace_playlist"])

    def test_invalid_input_raises(self):
        with self.assertRaises(ValueError):
            self.convert(base_plan(), only_roles=["cowbell"])
        bad = base_plan()
        bad["bars"] = 0
        with self.assertRaises(ValueError):
            self.convert(bad)

    @needs_m1
    @needs_m1_golden
    def test_golden_m1_matches_the_built_r3_plan(self):
        plan = json.loads((M1 / "music-plan.json").read_text(encoding="utf-8"))
        golden = json.loads((M1 / "r3" / "plan.json").read_text(encoding="utf-8"))
        self.assertTrue(check(plan).ok)
        out = self.convert(plan)
        self.assertEqual(out["new_patterns"], golden["new_patterns"])
        by_id = lambda clip: clip["id"]  # noqa: E731
        self.assertEqual(sorted(out["clips"], key=by_id), sorted(golden["clips"], key=by_id))
        for field in ("template_sha256", "bpm_expected", "ppq_expected", "time_signature_expected",
                      "dry_run", "replace_playlist"):
            self.assertEqual(out[field], golden[field])
        # The golden plan was built on another checkout path; compare the path below the workspace.
        self.assertEqual(Path(out["template_flp"]).parts[-3:], Path(golden["template_flp"]).parts[-3:])

    @needs_m1
    def test_m1_plan_has_only_the_leading_tone_warning(self):
        plan = json.loads((M1 / "music-plan.json").read_text(encoding="utf-8"))
        self.assertEqual([w["code"] for w in check(plan).warnings], ["OUT_OF_SCALE"])

    def test_input_plan_not_mutated(self):
        plan = base_plan()
        before = copy.deepcopy(plan)
        self.convert(plan)
        self.assertEqual(plan, before)


if __name__ == "__main__":
    unittest.main()
