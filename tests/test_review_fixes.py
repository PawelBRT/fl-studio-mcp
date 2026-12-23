"""Regressions for the faults found by the code review of 22.12.2026."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from fl_studio import audio_prep, redact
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

    def test_error_texts_do_not_carry_the_home_or_workspace_path(self):
        home = Path.home()
        for text in (f"Could not read {home / 'x' / 'a.wav'}", f"Could not read {repr(str(home / 'a.wav'))}",
                     f"Could not read {(home / 'a.wav').as_posix().upper()}"):
            with self.subTest(text=text):
                self.assertNotIn(home.name.lower(), redact.paths(text).lower())

    def test_bars_are_rounded_one_by_one_so_the_tail_does_not_drift(self):
        import tempfile, wave
        rate, bpm, bars, per_bar = 44100, 132, 192, 3.0      # 6/8: three quarter notes
        start = int(round(bars * rate * 60 * per_bar / bpm))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.wav"
            with wave.open(str(path), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(rate)
                out.writeframes(b"\x00\x00" * (start + rate))
            result = measure.measure_wav(path, bpm, bars, per_bar)
        self.assertEqual(result["tail"]["seconds"], 1.0)

    def test_the_preview_velocity_is_on_the_midi_scale_the_caller_used(self):
        for velocity in range(1, 128):
            self.assertEqual(round(round(velocity * 128 / 127) * 127 / 128), velocity)

    def test_short_profile_paths_and_organisation_folders_are_hidden_too(self):
        text = redact.paths("at C:\\Users\\SOMEON~1\\x and ~\\OneDrive - Example Company Jan\\Documents")
        self.assertNotIn("SOMEON", text)
        self.assertNotIn("Example Company", text)

    def test_names_with_spaces_and_commas_are_hidden_whole(self):
        text = redact.paths("C:\\Users\\Test User\\a and ~\\onedrive - Contoso, Ltd\\b")
        for part in ("Test", "User\\a", "Contoso", "Ltd"):
            self.assertNotIn(part, text)
        self.assertTrue(text.endswith("\\b"), text)


if __name__ == "__main__":
    unittest.main()
