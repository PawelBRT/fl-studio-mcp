"""Regressions for the faults found by the code review of 22.12.2026."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from fl_studio import audio_prep
from fl_studio.music import measure, plan as music_plan


class TestMeterAndInputs(unittest.TestCase):
    def test_measurement_uses_the_beats_of_the_bar(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "waltz.wav"
            t = np.arange(44100 * 6) / 44100          # four bars of 3/4 at 120 bpm
            sf.write(str(wav), 0.5 * np.sin(2 * np.pi * 220 * t), 44100, subtype="PCM_16")
            result = measure.measure_wav(wav, 120.0, 4, 3.0)
            self.assertEqual((result["expected_music_s"], len(result["bars"]), result["silent_bars"]), (6.0, 4, []))

    def test_unhashable_key_values_are_errors_not_a_crash(self):
        result = music_plan.Result()
        self.assertIsNone(music_plan._check_key(result, {"tonic": ["C"], "mode": {"x": 1}}))
        self.assertEqual(sorted(e["path"] for e in result.errors), ["key.mode", "key.tonic"])

    def test_a_region_far_beyond_the_file_is_refused_and_leaves_no_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "a.wav"
            sf.write(str(wav), np.zeros(4410), 44100)
            out = Path(tmp) / "out"
            with self.assertRaises(ValueError):
                audio_prep.slice_wav(wav, [{"start_s": 0, "end_s": 1e308}], out)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
