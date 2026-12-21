# Ported from PostFader tests/test_creative.py (Apache-2.0, pinned commit 480bedd1cde98fe272c5e02f66efd7aa83315d0b):
# the tempo and key half of test_tempo_key_and_monophonic_transcription_use_decoded_audio, assertions unchanged.
# The monophonic transcription half is not ported: it needs the unvendored creative module. See docs/VENDORED.md.
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from fl_studio.audio.music_analysis import analyze_tempo_and_key


class MusicAnalysisTests(unittest.TestCase):
    def test_tempo_and_key_use_decoded_audio(self) -> None:
        rate = 22050
        with tempfile.TemporaryDirectory() as directory:
            analysis_path = str(Path(directory) / "tempo-key.wav")
            duration = 8
            audio = np.zeros(rate * duration, dtype=np.float64)
            for onset in np.arange(0, duration, 0.5):
                start = int(onset * rate)
                audio[start:start + 600] += np.hanning(600)
            timeline = np.arange(len(audio)) / rate
            audio += 0.08 * np.sin(2 * np.pi * 261.625 * timeline)
            audio += 0.06 * np.sin(2 * np.pi * 329.628 * timeline)
            audio += 0.05 * np.sin(2 * np.pi * 391.995 * timeline)
            audio /= np.max(np.abs(audio))
            sf.write(analysis_path, audio, rate)
            report = analyze_tempo_and_key(analysis_path, max_seconds=8)
            self.assertTrue(report.tempo.available)
            self.assertLess(abs(report.tempo.bpm - 120.0), 7.0)
            self.assertEqual(report.key.key, "C major")
            self.assertIn(report.key.confidence, {"medium", "high"})


if __name__ == "__main__":
    unittest.main()
