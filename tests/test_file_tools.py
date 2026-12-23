"""Tests for the flp, plan_check and audio_analyze tools. Synthetic FLPs and WAVs in a temp workspace."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import json
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

from fl_studio import file_tools, tools
from fl_studio.music import pipeline, plan as music_plan
from _paths import M1_PLAN, TEMPLATE_FLP, needs_m1, needs_template
from test_pipeline import np

ALL = {"always": lambda: True, "analysis_backend_importable": lambda: True}
NO_EARS = {"always": lambda: True, "analysis_backend_importable": lambda: False}


def write_wav(path: Path, seconds: float, rate: int = 8000, amp: float = 0.3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(seconds * rate)) / rate
    pcm = np.round(np.sin(2 * np.pi * 220 * t) * amp * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())
    return path


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, True)

    def put_template(self) -> Path:
        target = self.root / "projects" / "rhythm-techno-01" / TEMPLATE_FLP.name
        if not target.exists():
            target.parent.mkdir(parents=True)
            shutil.copy(TEMPLATE_FLP, target)
        return target

    def arrangement(self, name: str = "a.flp") -> dict:
        self.put_template()
        plan = json.loads(M1_PLAN.read_text(encoding="utf-8"))
        template = music_plan.load_template(pipeline.TEMPLATE_DIR / f"{plan['template']}.template.json")
        return music_plan.to_arrangement_plan(plan, template, self.root / "projects" / "out" / name, self.root)


@unittest.skipIf(np is None, "numpy not installed")
class TestFlp(WorkspaceCase):
    def flp(self, request):
        return file_tools.flp(request, root=self.root)

    @needs_template
    @needs_m1
    def test_build_is_a_dry_run_by_default(self):
        plan = self.arrangement()
        plan.pop("dry_run", None)
        result = self.flp({"action": "build", "plan": plan})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "validated")
        self.assertFalse((self.root / "projects" / "out" / "a.flp").exists())

    @needs_template
    @needs_m1
    def test_build_writes_a_new_file_and_never_overwrites(self):
        plan = self.arrangement()
        built = self.flp({"action": "build", "plan": plan, "dry_run": False})
        self.assertEqual(built["status"], "built", built)
        self.assertTrue((self.root / "projects" / "out" / "a.flp").is_file())
        again = self.flp({"action": "build", "plan": plan, "dry_run": False})
        self.assertEqual((again["ok"], again["code"]), (False, "OUTPUT_EXISTS"))

    @needs_template
    @needs_m1
    def test_build_refuses_template_and_output_outside_the_workspace(self):
        plan = self.arrangement()
        for field in ("template_flp", "output_flp"):
            bad = dict(plan, **{field: str(self.outside / "x.flp")})
            result = self.flp({"action": "build", "plan": bad, "dry_run": False})
            self.assertEqual(result["code"], "PATH_OUTSIDE_WORKSPACE", field)
        self.assertEqual(list(self.outside.iterdir()), [])
        bad = self.flp({"action": "build", "plan": dict(plan, output_flp="projects/out/a.txt")})
        self.assertEqual(bad["code"], "INVALID_ARGUMENT")

    def test_build_reports_a_bad_plan_as_rejected(self):
        result = self.flp({"action": "build", "plan": {"schema_version": "1.3", "template_flp": "t.flp",
                                                        "output_flp": "o.flp"}})
        self.assertEqual((result["ok"], result["status"]), (False, "rejected"))
        self.assertEqual(self.flp({"action": "build", "plan": {}})["code"], "INVALID_ARGUMENT")

    @needs_template
    @needs_m1
    def test_inspect_summarises_a_built_file(self):
        self.flp({"action": "build", "plan": self.arrangement(), "dry_run": False})
        result = self.flp({"action": "inspect", "path": "projects/out/a.flp"})
        info = result["result"]
        self.assertTrue(result["ok"], result)
        self.assertEqual((info["tempo"], info["ppq"]), (136.0, 96))
        self.assertTrue(info["channels"] and all("index" in c for c in info["channels"]))
        self.assertTrue(any(p["notes"] > 0 for p in info["patterns"]))
        self.assertGreater(info["playlist"]["clips"], 0)
        json.dumps(result)

    def test_inspect_errors(self):
        self.assertEqual(self.flp({"action": "inspect", "path": "missing.flp"})["code"], "FILE_NOT_FOUND")
        self.assertEqual(self.flp({"action": "inspect", "path": str(self.outside / "x.flp")})["code"],
                         "PATH_OUTSIDE_WORKSPACE")
        (self.root / "x.txt").write_text("a")
        self.assertEqual(self.flp({"action": "inspect", "path": "x.txt"})["code"], "INVALID_ARGUMENT")
        (self.root / "bad.flp").write_bytes(b"not an flp")
        self.assertFalse(self.flp({"action": "inspect", "path": "bad.flp"})["ok"])

    @needs_template
    @needs_m1
    def test_verify_matches_a_copy_and_detects_a_difference(self):
        self.flp({"action": "build", "plan": self.arrangement(), "dry_run": False})
        shutil.copy(self.root / "projects" / "out" / "a.flp", self.root / "copy.flp")
        same = self.flp({"action": "verify", "expected_flp": "projects/out/a.flp", "actual_flp": "copy.flp"})
        self.assertTrue(same["ok"] and same["verified"], same)
        template = self.put_template()
        differs = self.flp({"action": "verify", "expected_flp": str(template), "actual_flp": "projects/out/a.flp"})
        self.assertTrue(differs["ok"], differs)
        self.assertFalse(differs["verified"])
        self.assertEqual(differs["result"]["status"], "mismatch")

    def test_verify_arguments_and_paths(self):
        outside = self.flp({"action": "verify", "expected_flp": str(self.outside / "a.flp"), "actual_flp": "b.flp"})
        self.assertEqual(outside["code"], "PATH_OUTSIDE_WORKSPACE")
        self.assertEqual(self.flp({"action": "verify", "expected_flp": "a.flp", "actual_flp": "b.flp"})["code"],
                         "FILE_NOT_FOUND")
        self.assertEqual(self.flp({"action": "verify", "expected_flp": "a.flp"})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.flp({"action": "verify", "expected_flp": "a.flp", "actual_flp": "b.flp",
                                   "expected_sha256": "zz"})["code"], "INVALID_ARGUMENT")

    def test_unknown_action_and_non_object(self):
        unknown = self.flp({"action": "delete"})
        self.assertEqual((unknown["code"], unknown["actions"]), ("UNKNOWN_ACTION", ["build", "inspect", "list_donor_channels", "notes", "save_template", "scan_template", "verify"]))
        self.assertEqual(file_tools.flp("x", root=self.root)["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.flp({"action": "inspect", "path": "a.flp", "extra": 1})["code"], "INVALID_ARGUMENT")

    def test_tools_module_exposes_the_same_functions(self):
        self.assertIs(tools._flp, file_tools.flp)  # tools.flp wraps it with the max_chars guard
        self.assertIs(tools.plan_check, file_tools.plan_check)
        self.assertIs(tools.audio_analyze, file_tools.audio_analyze)


NOTES = [{"start_beats": 0, "length_beats": 2, "key": 60}, {"start_beats": 2, "length_beats": 2, "key": 61}]
CHORDS = [{"name": "C", "start_beats": 0, "length_beats": 4, "keys": [60, 64, 67]}]


@unittest.skipIf(np is None, "numpy not installed")
class TestPlanCheck(WorkspaceCase):
    def check(self, request):
        return file_tools.plan_check(request, root=self.root)

    def test_harmony_flags_the_sustained_non_chord_tone(self):
        result = self.check({"action": "harmony", "notes": NOTES, "chords": CHORDS})
        self.assertTrue(result["ok"], result)
        found = result["result"]
        self.assertEqual(found["status"], "review_required")
        self.assertEqual([c["key"] for c in found["candidates"]], [61])
        self.assertEqual(found["musical_acceptance"], "not_assessed")

    def test_harmony_rejects_malformed_input_and_overlapping_chords(self):
        self.assertEqual(self.check({"action": "harmony", "notes": [{"key": 60}], "chords": CHORDS})["code"],
                         "INVALID_ARGUMENT")
        overlap = CHORDS + [{"start_beats": 2, "length_beats": 4, "keys": [60]}]
        self.assertEqual(self.check({"action": "harmony", "notes": NOTES, "chords": overlap})["code"],
                         "PLAN_CHECK_FAILED")
        self.assertEqual(self.check({"action": "harmony", "notes": [], "chords": CHORDS})["code"], "INVALID_ARGUMENT")

    def test_preflight_reports_blockers(self):
        write_wav(self.root / "loops" / "v.wav", 1)
        assets = [{"id": "v", "path": "loops/v.wav", "kind": "vocal", "bpm": 100},
                  {"id": "gone", "path": "loops/gone.wav", "kind": "one_shot"}]
        result = self.check({"action": "preflight", "target_bpm": 120, "assets": assets})
        self.assertTrue(result["ok"], result)
        codes = {(f["asset"], f["code"]) for f in result["result"]["findings"]}
        self.assertIn(("v", "TEMPO_PREPARATION_REQUIRED"), codes)
        self.assertIn(("v", "VOCAL_PHRASE_ANCHORS_REQUIRED"), codes)
        self.assertIn(("gone", "ASSET_MISSING"), codes)
        self.assertEqual(result["result"]["status"], "blocked")

    def test_preflight_passes_a_clean_one_shot_and_refuses_bad_input(self):
        write_wav(self.root / "k.wav", 1)
        ok = self.check({"action": "preflight", "target_bpm": 120,
                         "assets": [{"id": "k", "path": "k.wav", "kind": "one_shot"}]})
        self.assertEqual(ok["result"]["status"], "technical_preflight_passed")
        outside = self.check({"action": "preflight", "target_bpm": 120,
                              "assets": [{"id": "k", "path": str(self.outside / "k.wav"), "kind": "one_shot"}]})
        self.assertEqual(outside["code"], "PATH_OUTSIDE_WORKSPACE")
        self.assertIn("assets[0]", outside["message"])
        dup = self.check({"action": "preflight", "target_bpm": 120,
                          "assets": [{"id": "k", "path": "k.wav", "kind": "one_shot"}] * 2})
        self.assertEqual(dup["code"], "PLAN_CHECK_FAILED")
        bad = self.check({"action": "preflight", "target_bpm": 120, "assets": [{"id": "k", "path": "k.wav"}]})
        self.assertEqual(bad["code"], "INVALID_ARGUMENT")

    def test_structure_finds_sections_and_hides_bars_by_default(self):
        rate = 8000  # 120 bpm, 4/4: a bar is 2 s, a phrase 16 s
        loud = np.sin(2 * np.pi * 220 * np.arange(int(8 * 2.0 * rate)) / rate) * 0.5
        signal = np.concatenate([loud * 0.05, loud, loud * 0.05])
        with wave.open(str(self.root / "s.wav"), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(np.round(signal * 32767).astype("<i2").tobytes())
        result = self.check({"action": "structure", "path": "s.wav", "bpm": 120})
        self.assertTrue(result["ok"], result)
        self.assertNotIn("bars", result["result"])
        self.assertEqual(len(result["result"]["sections"]), 3)
        self.assertEqual(result["result"]["interpretation"], "measurements_only")
        full = self.check({"action": "structure", "path": "s.wav", "bpm": 120, "include_bars": True})
        self.assertEqual(len(full["result"]["bars"]), 24)

    def test_structure_errors(self):
        write_wav(self.root / "short.wav", 1)
        self.assertEqual(self.check({"action": "structure", "path": "short.wav", "bpm": 120})["code"],
                         "PLAN_CHECK_FAILED")
        self.assertEqual(self.check({"action": "structure", "path": str(self.outside / "s.wav"), "bpm": 120})["code"],
                         "PATH_OUTSIDE_WORKSPACE")
        self.assertEqual(self.check({"action": "structure", "path": "short.wav", "bpm": 10})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.check({"action": "structure", "path": "short.wav", "bpm": 120,
                                     "phrase_bars": 5})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.check({"action": "nope"})["code"], "UNKNOWN_ACTION")


class FakeModel:
    """Stands in for a pydantic model."""

    def __init__(self, data):
        self.data = data

    def model_dump(self, mode="python"):
        return dict(self.data)


def fake_backend(calls):
    def record(name, result):
        def call(*args, **kwargs):
            calls.append((name, args, kwargs))
            return result
        return call
    loud = {"lufs_integrated": -14.2, "true_peak_dbtp": -1.0, "loudness_range_lu": 3.5, "rms_db": float("-inf")}
    return SimpleNamespace(
        audio=SimpleNamespace(analyze=record("analyze", {"loudness": loud, "spectrum": {"bands": []}}),
                              compare=record("compare", {"comparison_ready": True}),
                              analyze_masking=record("masking", {"context_ready": False})),
        music_analysis=SimpleNamespace(analyze_tempo_and_key=record("tempo_key", FakeModel(
            {"tempo": {"bpm": 120.0}, "key": {"name": "A minor"}}))))


@unittest.skipIf(np is None, "numpy not installed")
class TestAudioAnalyze(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.calls = []
        self.backend = fake_backend(self.calls)
        write_wav(self.root / "a.wav", 1)
        write_wav(self.root / "b.wav", 1)

    def ask(self, request, predicates=ALL):
        return file_tools.audio_analyze(request, root=self.root, backend=self.backend, predicates=predicates)

    def test_bars_is_the_music_measure_measurement(self):
        result = self.ask({"action": "bars", "path": "a.wav", "bpm": 120, "bars": 1}, NO_EARS)  # needs no backend
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"], tools.music_measure("a.wav", 120, 1, root=self.root)["measurement"])

    def test_loudness_serialises_and_passes_only_safe_options(self):
        result = self.ask({"action": "loudness", "path": "a.wav", "include_pitch": True, "max_seconds": 30})
        self.assertTrue(result["ok"], result)
        self.assertIsNone(result["result"]["loudness"]["rms_db"])  # -inf is not JSON
        json.dumps(result, allow_nan=False)
        _name, args, kwargs = self.calls[0]
        self.assertEqual(Path(args[0]), self.root / "a.wav")
        self.assertEqual((kwargs["include_pitch"], kwargs["max_seconds"]), (True, 30))

    def test_compare_masking_and_tempo_key(self):
        compared = self.ask({"action": "compare", "reference": "a.wav", "candidate": "b.wav"})
        self.assertEqual(compared["result"], {"comparison_ready": True})
        masked = self.ask({"action": "masking", "a": "a.wav", "b": "b.wav"})
        self.assertEqual(masked["result"], {"context_ready": False})
        self.assertEqual([Path(c[1][0]).name for c in self.calls], ["a.wav", "a.wav"])
        self.assertEqual([Path(c[1][1]).name for c in self.calls], ["b.wav", "b.wav"])
        keyed = self.ask({"action": "tempo_key", "path": "a.wav"})
        self.assertEqual(keyed["result"]["key"], {"name": "A minor"})  # model_dump
        tempo = keyed["result"]["tempo"]  # the estimator's answer plus the folding fields (tests/test_file_tools_fixes.py)
        self.assertEqual((tempo["bpm"], tempo["tempo_bpm_raw"], tempo["tempo_bpm"]), (120.0, 120.0, 120.0))

    def test_every_path_must_be_inside_the_workspace(self):
        for request in ({"action": "loudness", "path": str(self.outside / "x.wav")},
                        {"action": "compare", "reference": "a.wav", "candidate": str(self.outside / "x.wav")},
                        {"action": "masking", "a": "../x.wav", "b": "b.wav"},
                        {"action": "tempo_key", "path": "../x.wav"},
                        {"action": "bars", "path": "../x.wav", "bpm": 120, "bars": 1}):
            self.assertEqual(self.ask(request)["code"], "PATH_OUTSIDE_WORKSPACE", request)
        self.assertEqual(self.ask({"action": "loudness", "path": "gone.wav"})["code"], "FILE_NOT_FOUND")
        self.assertEqual(self.calls, [])

    def test_no_route_without_the_backend_and_argument_checks(self):
        result = self.ask({"action": "loudness", "path": "a.wav"}, NO_EARS)
        self.assertEqual((result["code"], result["unmet"]), ("NO_ROUTE", ["analysis_backend_importable"]))
        self.assertEqual(self.ask({"action": "loudness", "path": "a.wav", "target_lufs": -9})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.ask({"action": "loudness"})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.ask({"action": "loudness", "path": "a.wav", "max_seconds": 0})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.ask({"action": "x"})["code"], "UNKNOWN_ACTION")
        self.assertEqual(self.ask(5)["code"], "INVALID_ARGUMENT")

    def test_backend_failures_are_structured(self):
        def boom(*args, **kwargs):
            raise RuntimeError("decode failed")
        self.backend.audio.analyze = boom
        result = self.ask({"action": "loudness", "path": "a.wav"})
        self.assertEqual((result["ok"], result["code"]), (False, "ANALYSIS_FAILED"))
        self.assertIn("decode failed", result["message"])


if __name__ == "__main__":
    unittest.main()
