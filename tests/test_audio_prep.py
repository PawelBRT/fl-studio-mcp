"""audio_prepare / audio_prep on synthetic WAVs in temp dirs: slicing, path-escape and overwrite refusals."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

try:
    import numpy as np
    import soundfile as sf
except ImportError:  # pragma: no cover
    np = sf = None

from fl_studio import audio_prep, tools

STAMP = lambda: datetime(2026, 11, 13, 8, 5, 9, tzinfo=timezone.utc)  # noqa: E731
ALWAYS = {"always": lambda: True}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@unittest.skipIf(np is None, "numpy/soundfile not installed")
class AudioCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / "ws"
        self.root.mkdir()
        self.outside = Path(self._tmp.name).resolve() / "outside"
        self.outside.mkdir()
        self.wav = self.outside / "src.wav"  # the source lives outside the workspace, as library files do
        t = np.arange(48000 * 4) / 48000
        sf.write(str(self.wav), 0.5 * np.sin(2 * np.pi * 220 * t), 48000, subtype="PCM_24")

    def call(self, request, **kw):
        return tools.audio_prepare(request, root=self.root, now=STAMP, predicates=ALWAYS, **kw)


class TestSlice(AudioCase):
    def test_slice_writes_new_files_under_projects_prepared(self):
        before = sha(self.wav)
        result = self.call({"action": "slice", "source": str(self.wav),
                            "regions": [{"start_s": 0, "end_s": 1}, {"start_s": 1.5, "end_s": 2.5}],
                            "fade_in_ms": 5, "fade_out_ms": 10})
        self.assertTrue(result["ok"], result)
        slices = result["result"]["slices"]
        self.assertEqual([s["frames"] for s in slices], [48000, 48000])
        folder = self.root / "projects" / "_prepared" / "src-20261113T080509" / "slices"
        for item in slices:
            self.assertTrue(Path(item["path"]).resolve().is_relative_to(folder))
            self.assertTrue(Path(item["path"]).is_file())
        self.assertEqual(sha(self.wav), before)
        json.dumps(result)

    def test_second_identical_call_gets_a_new_folder_never_overwrites(self):
        request = {"action": "slice", "source": str(self.wav), "regions": [{"start_s": 0, "end_s": 1}]}
        first, second = self.call(request), self.call(request)
        self.assertTrue(first["ok"] and second["ok"])
        self.assertNotEqual(first["result"]["slices"][0]["path"], second["result"]["slices"][0]["path"])

    def test_existing_slices_in_explicit_folder_refused_and_untouched(self):
        request = {"action": "slice", "source": str(self.wav), "regions": [{"start_s": 0, "end_s": 1}],
                   "output_dir": "projects/_prepared/mine"}
        first = self.call(request)
        self.assertTrue(first["ok"], first)
        target = Path(first["result"]["slices"][0]["path"])
        digest = sha(target)
        second = self.call(request)
        self.assertEqual((second["ok"], second["code"]), (False, "OUTPUT_EXISTS"))
        self.assertEqual(sha(target), digest)

    def test_rejections_are_structured_and_leave_no_wav(self):
        bad = self.call({"action": "slice", "source": str(self.wav), "regions": [{"start_s": 3, "end_s": 9}]})
        self.assertEqual((bad["ok"], bad["code"]), (False, "AUDIO_PREPARE_REJECTED"))
        self.assertEqual(list(self.root.rglob("*.wav")), [])
        fades = self.call({"action": "slice", "source": str(self.wav), "regions": [{"start_s": 0, "end_s": 0.01}],
                           "fade_in_ms": 8, "fade_out_ms": 8})
        self.assertEqual(fades["code"], "AUDIO_PREPARE_REJECTED")

    def test_not_a_wav_is_rejected(self):
        flac = self.outside / "s.flac"
        sf.write(str(flac), np.zeros(4800), 48000, format="FLAC")
        result = self.call({"action": "slice", "source": str(flac), "regions": [{"start_s": 0, "end_s": 0.05}]})
        self.assertEqual(result["code"], "AUDIO_PREPARE_REJECTED")


class TestPathsAndValidation(AudioCase):
    def test_output_dir_outside_workspace_refused(self):
        for target in (str(self.outside / "o"), "../outside/o", str(self.root.parent)):
            result = self.call({"action": "slice", "source": str(self.wav),
                                "regions": [{"start_s": 0, "end_s": 1}], "output_dir": target})
            self.assertEqual((result["ok"], result["code"]), (False, "PATH_OUTSIDE_WORKSPACE"), target)
        self.assertEqual(list(self.outside.glob("o*")), [])

    def test_missing_source(self):
        result = self.call({"action": "slice", "source": "nope.wav", "regions": [{"start_s": 0, "end_s": 1}]})
        self.assertEqual(result["code"], "FILE_NOT_FOUND")

    def test_argument_validation(self):
        one = [{"start_s": 0, "end_s": 1}]
        cases = [({"action": "slice", "source": "a"}, "args.regions"),
                 ({"action": "slice", "source": "a", "regions": []}, "args.regions"),
                 ({"action": "slice", "source": "a", "regions": [{"start_s": 0}]}, "args.regions"),
                 ({"action": "slice", "source": "a", "regions": one, "x": 1}, "args.x"),
                 ({"action": "slice", "source": "a", "regions": one, "fade_in_ms": 5000}, "args.fade_in_ms"),
                 ({"action": "prepare", "source": "a", "source_bpm": 120, "target_bpm": 130, "start_s": 0},
                  "args.end_s"),
                 ({"action": "prepare", "source": "a", "source_bpm": 5, "target_bpm": 130, "start_s": 0,
                   "end_s": 1}, "args.source_bpm")]
        for request, path in cases:
            result = self.call(request)
            self.assertEqual((result["code"], result["path"]), ("INVALID_ARGUMENT", path), request)

    def test_unknown_action(self):
        self.assertEqual(self.call({"action": "delete"})["code"], "UNKNOWN_ACTION")
        self.assertEqual(self.call([])["code"], "INVALID_ARGUMENT")


@unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg not installed")
class TestPrepare(AudioCase):
    def request(self, **extra):
        return {"action": "prepare", "source": str(self.wav), "source_bpm": 120, "target_bpm": 132,
                "start_s": 0, "end_s": 2, **extra}

    def test_prepare_then_refuse_overwrite(self):
        before = sha(self.wav)
        result = self.call(self.request(output_dir="projects/_prepared/p1"))
        self.assertTrue(result["ok"], result)
        out = Path(result["result"]["path"])
        self.assertEqual(out, self.root / "projects" / "_prepared" / "p1" / "prepared.wav")
        self.assertAlmostEqual(result["result"]["duration_s"], 2 * 120 / 132, places=2)
        digest = sha(out)
        again = self.call(self.request(output_dir="projects/_prepared/p1"))
        self.assertEqual(again["code"], "OUTPUT_EXISTS")
        self.assertEqual((sha(out), sha(self.wav)), (digest, before))

    def test_region_beyond_source_rejected(self):
        result = self.call(self.request(end_s=60))
        self.assertEqual(result["code"], "AUDIO_PREPARE_REJECTED")


class TestAudioPrepModule(unittest.TestCase):
    def test_positive_accepts_finite_numbers_only(self):
        self.assertEqual(audio_prep.positive(1.5, "x"), 1.5)
        for bad in (True, float("nan"), -1, 0, "1"):
            with self.assertRaises(ValueError):
                audio_prep.positive(bad, "x")
        self.assertEqual(audio_prep.positive(0, "x", True), 0)


if __name__ == "__main__":
    unittest.main()
