"""Tests for fl_studio.providers.analysis, the analysis field of run.json and the new argspec type."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import json
import unittest
from pathlib import Path

from fl_studio import argspec, registry
from fl_studio.music import pipeline
from fl_studio.providers import analysis
from test_file_tools import FakeModel, fake_backend, write_wav
from test_pipeline import FakeRenderer, PipelineCase, np

import tempfile

LOUD = {"loudness": {"lufs_integrated": -9.5, "true_peak_dbtp": -0.4, "loudness_range_lu": 2.0, "rms_db": -12.0}}


class TestProvider(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.backend = fake_backend(self.calls)

    def test_functions_return_plain_json(self):
        self.assertEqual(analysis.analyze("a.wav", backend=self.backend)["loudness"]["rms_db"], None)
        self.assertEqual(analysis.compare("r.wav", "c.wav", backend=self.backend), {"comparison_ready": True})
        self.assertEqual(analysis.masking("v.wav", "i.wav", backend=self.backend), {"context_ready": False})
        keyed = analysis.tempo_key("a.wav", backend=self.backend)
        self.assertEqual(keyed["key"]["name"], "A minor")
        json.dumps(keyed, allow_nan=False)

    def test_arguments_reach_the_backend_with_the_module_defaults(self):
        analysis.analyze("a.wav", backend=self.backend)
        analysis.compare("r.wav", "c.wav", max_seconds=20, backend=self.backend)
        analysis.masking("v.wav", "i.wav", backend=self.backend)
        analysis.tempo_key("a.wav", backend=self.backend)
        self.assertEqual(self.calls[0][1:], (("a.wav",), {"include_pitch": False, "max_seconds": 600}))
        self.assertEqual(self.calls[1][1:], (("r.wav", "c.wav"), {"max_seconds": 20}))
        self.assertEqual(self.calls[2][1:], (("v.wav", "i.wav"), {"max_seconds": 600}))
        self.assertEqual(self.calls[3][1:], (("a.wav",), {"max_seconds": 300}))

    def test_plain_handles_models_numpy_and_non_finite_numbers(self):
        value = analysis._plain({"m": FakeModel({"x": float("nan")}), "t": (1, 2), "n": float("inf"), "o": object})
        self.assertEqual(value["m"], {"x": None})
        self.assertEqual((value["t"], value["n"]), ([1, 2], None))
        if np is not None:
            self.assertEqual(analysis._plain({"a": np.float32(1.5), "b": np.arange(2)}), {"a": 1.5, "b": [0, 1]})

    def test_missing_backend_raises_a_clear_error_and_the_predicate_says_no(self):
        original = analysis._backend
        self.addCleanup(setattr, analysis, "_backend", original)
        analysis._backend = None
        self.assertFalse(analysis.backend_importable())
        with self.assertRaises(RuntimeError):
            analysis.analyze("a.wav")
        self.assertFalse(registry.DEFAULT_PREDICATES["analysis_backend_importable"]())

    def test_loudness_summary(self):
        self.assertEqual(analysis.loudness_summary(LOUD), {"lufs_integrated": -9.5, "true_peak_dbtp": -0.4,
                                                           "loudness_range_lu": 2.0})
        self.assertEqual(analysis.loudness_summary({}), {"lufs_integrated": None, "true_peak_dbtp": None,
                                                         "loudness_range_lu": None})

    @unittest.skipIf(np is None or not analysis.backend_importable(), "analysis backend not importable")
    def test_real_backend_measures_a_synthetic_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = write_wav(Path(tmp) / "t.wav", 4, rate=44100)
            result = analysis.analyze(str(wav))
        json.dumps(result, allow_nan=False)
        self.assertLess(result["loudness"]["lufs_integrated"], 0)
        self.assertIn("true_peak_dbtp", result["loudness"])
        self.assertTrue(registry.DEFAULT_PREDICATES["analysis_backend_importable"]())


@unittest.skipIf(np is None, "numpy not installed")
class TestRunRecord(PipelineCase):
    def test_injected_analyser_adds_the_loudness_summary(self):
        seen = []
        record = self.run_pipeline(FakeRenderer(self.plan), analyser=lambda wav: seen.append(wav) or LOUD)
        self.assertEqual(record["status"], "ok")
        self.assertEqual(self.run_json()["measurements"]["mix"]["analysis"],
                         {"lufs_integrated": -9.5, "true_peak_dbtp": -0.4, "loudness_range_lu": 2.0})
        self.assertEqual([p.name for p in seen], ["mix.wav"])
        self.assertNotIn("analysis_error", self.run_json()["measurements"]["mix"])

    def test_analyser_failure_is_recorded_and_does_not_fail_the_run(self):
        def boom(wav):
            raise ValueError("cannot decode")
        record = self.run_pipeline(FakeRenderer(self.plan), analyser=boom)
        mix = self.run_json()["measurements"]["mix"]
        self.assertEqual(record["status"], "ok")
        self.assertEqual(mix["analysis_error"], "ValueError: cannot decode")
        self.assertNotIn("analysis", mix)

    def test_no_importable_backend_means_no_analysis_fields(self):
        original = analysis._backend
        self.addCleanup(setattr, analysis, "_backend", original)
        analysis._backend = None
        record = self.run_pipeline(FakeRenderer(self.plan))
        mix = self.run_json()["measurements"]["mix"]
        self.assertEqual(record["status"], "ok")
        self.assertNotIn("analysis", mix)
        self.assertNotIn("analysis_error", mix)

    def test_default_analyser_is_the_real_one_when_importable(self):
        original = analysis._backend
        self.addCleanup(setattr, analysis, "_backend", original)
        analysis._backend = None
        self.assertIsNone(pipeline._default_analyser())
        analysis._backend = fake_backend([])
        self.assertIs(pipeline._default_analyser(), analysis.analyze)

    def test_stem_measurements_get_no_analysis(self):
        self.run_pipeline(FakeRenderer(self.plan), stems=True, analyser=lambda wav: LOUD)
        for name, measured in self.run_json()["measurements"].items():
            self.assertEqual("analysis" in measured, name == "mix", name)


class TestListSpec(unittest.TestCase):
    SPEC = {"items": {"type": "list", "min": 1, "max": 2}}

    def test_list_type_checks_length_only(self):
        self.assertIsNone(argspec.validate_args({"items": [1, "a"]}, self.SPEC))
        self.assertEqual(argspec.validate_args({"items": []}, self.SPEC)[0], "args.items")
        self.assertEqual(argspec.validate_args({"items": [1, 2, 3]}, self.SPEC)[0], "args.items")
        self.assertEqual(argspec.validate_args({"items": "ab"}, self.SPEC)[0], "args.items")
        self.assertEqual(argspec.validate_args({"items": {"a": 1}}, self.SPEC)[0], "args.items")


if __name__ == "__main__":
    unittest.main()
