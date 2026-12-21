"""Tests for measure on synthetic WAVs. Run: python -B tests/test_measure.py (needs numpy)."""
import hashlib
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import _paths  # noqa: F401  (puts the repo root on sys.path)
try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None
from fl_studio.music import measure  # noqa: E402

RATE = 44100
BPM = 120.0  # one bar = 2.0 s, which keeps the arithmetic obvious


def write_wav(path: Path, mono, channels=2, rate=RATE):
    """Write a 16-bit PCM WAV with the same signal on every channel."""
    pcm = np.clip(np.round(np.asarray(mono) * 32768), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.repeat(pcm[:, None], channels, axis=1).tobytes())


def sine(seconds, freq=440.0, amp=0.5):
    t = np.arange(int(RATE * seconds)) / RATE
    return amp * np.sin(2 * np.pi * freq * t)


@unittest.skipIf(np is None, "numpy not installed")
class TestMeasure(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_sine_levels_and_fields(self):
        path = self.tmp / "sine.wav"
        write_wav(path, sine(4.0, 440.0, 0.5))
        m = measure.measure_wav(path, BPM, 2)
        self.assertEqual((m["sample_rate"], m["channels"]), (RATE, 2))
        self.assertAlmostEqual(m["duration_s"], 4.0, places=3)
        self.assertEqual(m["expected_music_s"], 4.0)
        self.assertAlmostEqual(m["peak_db"], -6.0, delta=0.1)
        self.assertAlmostEqual(m["rms_db"], -9.0, delta=0.1)
        self.assertEqual(m["clipped_samples"], 0)
        self.assertEqual(len(m["sha256"]), 64)
        self.assertEqual([row["bar"] for row in m["bars"]], [1, 2])
        self.assertEqual(m["silent_bars"], [])

    def test_band_energy_lands_in_the_right_band(self):
        path = self.tmp / "bass.wav"
        write_wav(path, sine(2.0, 100.0, 0.5))
        row = measure.measure_wav(path, BPM, 1)["bars"][0]
        self.assertGreater(row["bass_60_250"], row["mid_250_4k"] + 30)
        self.assertGreater(row["bass_60_250"], row["high_4k_up"] + 30)
        self.assertAlmostEqual(row["bass_60_250"], -9.0, delta=1.5)

    def test_silence(self):
        path = self.tmp / "silence.wav"
        write_wav(path, np.zeros(RATE * 4))
        m = measure.measure_wav(path, BPM, 2)
        self.assertEqual(m["silent_bars"], [1, 2])
        self.assertLessEqual(m["rms_db"], -100)
        self.assertEqual(m["clipped_samples"], 0)

    def test_one_silent_bar_between_sound(self):
        path = self.tmp / "gap.wav"
        write_wav(path, np.concatenate([sine(2.0), np.zeros(RATE * 2), sine(2.0)]))
        self.assertEqual(measure.measure_wav(path, BPM, 3)["silent_bars"], [2])

    def test_silent_bars_ignore_the_tail_beyond_the_music(self):
        path = self.tmp / "tail.wav"
        write_wav(path, np.concatenate([sine(2.0), np.zeros(RATE * 2)]))
        m = measure.measure_wav(path, BPM, 1)
        self.assertEqual(len(m["bars"]), 2)
        self.assertEqual(m["silent_bars"], [])

    def test_clipped(self):
        path = self.tmp / "clip.wav"
        write_wav(path, np.ones(RATE * 2))
        m = measure.measure_wav(path, BPM, 1)
        self.assertEqual(m["clipped_samples"], RATE * 2 * 2)
        self.assertGreater(m["peak_db"], -0.1)

    def test_short_final_bar_is_measured(self):
        path = self.tmp / "short.wav"
        write_wav(path, sine(3.0))
        m = measure.measure_wav(path, BPM, 2)
        self.assertEqual(len(m["bars"]), 2)
        self.assertLess(m["duration_s"], m["expected_music_s"] + 1)

    def test_stdlib_fallback_matches_soundfile_path(self):
        path = self.tmp / "sine.wav"
        write_wav(path, sine(2.0))
        expected = measure.measure_wav(path, BPM, 1)
        samples, rate = measure._read_pcm_wave(np, path.read_bytes(), path)
        self.assertEqual((samples.shape, rate), ((RATE * 2, 2), RATE))
        self.assertAlmostEqual(float(np.abs(samples).max()), 0.5, places=3)
        self.assertAlmostEqual(expected["peak_db"], -6.0, delta=0.1)

    def test_24_bit_pcm_in_stdlib_reader(self):
        path = self.tmp / "pcm24.wav"
        ints = (sine(1.0) * (1 << 23)).astype(np.int32)
        raw = b"".join(int(v & 0xFFFFFF).to_bytes(3, "little") for v in ints)
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(3)
            handle.setframerate(RATE)
            handle.writeframes(raw)
        samples, _ = measure._read_pcm_wave(np, path.read_bytes(), path)
        self.assertAlmostEqual(float(np.abs(samples).max()), 0.5, places=3)

    def test_hash_and_samples_come_from_one_read(self):
        path = self.tmp / "one.wav"
        write_wav(path, sine(2.0, 440.0, 0.5))
        first = path.read_bytes()
        reads = []
        real = Path.read_bytes

        def read_then_swap(self_path):
            data = real(self_path)
            reads.append(self_path)
            write_wav(path, sine(2.0, 440.0, 0.1))  # file changes right after the single read
            return data

        with mock.patch.object(Path, "read_bytes", read_then_swap):
            m = measure.measure_wav(path, BPM, 1)
        self.assertEqual(len(reads), 1)
        self.assertEqual(m["sha256"], hashlib.sha256(first).hexdigest())
        self.assertAlmostEqual(m["peak_db"], -6.0, delta=0.1)  # samples of the first version, not -20 dB

    def test_missing_file_raises_oserror_family(self):
        with self.assertRaises((OSError, RuntimeError)):
            measure.measure_wav(self.tmp / "nope.wav", BPM, 1)


if __name__ == "__main__":
    unittest.main()
