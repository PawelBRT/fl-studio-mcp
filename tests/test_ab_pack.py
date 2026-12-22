"""The blind listening pack: equal loudness, hidden order, nothing overwritten."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

from fl_studio import tools
from fl_studio.audio import audio as measure

RATE = 44100


def tone(path, amplitude, seconds=2.0):
    t = np.arange(int(RATE * seconds)) / RATE
    sf.write(str(path), amplitude * np.sin(2 * np.pi * 440 * t), RATE, subtype="PCM_16")


class TestAbPack(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        tone(self.root / "loud.wav", 0.8)
        tone(self.root / "quiet.wav", 0.2)

    def pack(self, sources=("loud.wav", "quiet.wav"), output="pack"):
        return tools.audio_prepare({"action": "ab_pack", "sources": list(sources), "output_dir": output},
                                   root=self.root)

    def test_copies_are_equally_loud_and_the_key_is_not_in_the_answer(self):
        reply = self.pack()
        self.assertTrue(reply["ok"], reply)
        files = [Path(f) for f in reply["result"]["files"]]
        self.assertEqual([f.name for f in files], ["A.wav", "B.wav"])
        loudness = [measure.measure_loudness(measure.load(str(f)))["lufs_integrated"] for f in files]
        self.assertAlmostEqual(loudness[0], loudness[1], delta=0.1)
        self.assertNotIn("loud.wav", json.dumps(reply))
        key = json.loads(Path(reply["result"]["key_file"]).read_text(encoding="utf-8"))
        self.assertEqual(sorted(item["source_name"] for item in key.values()), ["loud.wav", "quiet.wav"])
        self.assertEqual(max(item["gain_db"] for item in key.values()), 0)

    def test_refusals(self):
        self.assertTrue(self.pack()["ok"])
        self.assertEqual(self.pack()["code"], "OUTPUT_EXISTS")
        self.assertEqual(self.pack(("loud.wav",), "one")["code"], "AUDIO_PREPARE_REJECTED")
        self.assertEqual(self.pack(("loud.wav", "loud.wav"), "twice")["code"], "AUDIO_PREPARE_REJECTED")
        self.assertEqual(self.pack(("loud.wav", "absent.wav"), "absent")["code"], "FILE_NOT_FOUND")
        sf.write(str(self.root / "silent.wav"), np.zeros(RATE), RATE)
        self.assertEqual(self.pack(("loud.wav", "silent.wav"), "silent")["code"], "AUDIO_PREPARE_REJECTED")

    def test_a_failed_write_leaves_nothing(self):
        real, calls = sf.write, []

        def failing(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise OSError("disk full at a private path")
            return real(*args, **kwargs)

        with mock.patch.object(sf, "write", failing):
            reply = self.pack()
        self.assertEqual((reply["code"], reply["message"]), ("AUDIO_PREPARE_FAILED", "OSError"))
        self.assertFalse((self.root / "pack").exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".audio-ab-")], [])

    def test_a_float_source_above_full_scale_is_not_clipped(self):
        t = np.arange(RATE) / RATE
        sf.write(str(self.root / "hot.wav"), 2.0 * np.sin(2 * np.pi * 440 * t), RATE, subtype="FLOAT")
        sf.write(str(self.root / "hot2.wav"), 1.8 * np.sin(2 * np.pi * 440 * t), RATE, subtype="FLOAT")
        reply = self.pack(("hot.wav", "hot2.wav"), "hot")
        self.assertTrue(reply["ok"], reply)
        for name in reply["result"]["files"]:
            self.assertLessEqual(np.abs(sf.read(name)[0]).max(), 1.0)
            samples = sf.read(name)[0]
            self.assertAlmostEqual(np.abs(samples).max() / np.sqrt(np.mean(samples ** 2)), np.sqrt(2), delta=0.01)  # still a sine

    def test_the_default_folder_has_a_neutral_name(self):
        reply = tools.audio_prepare({"action": "ab_pack", "sources": ["loud.wav", "quiet.wav"]}, root=self.root)
        self.assertTrue(reply["ok"], reply)
        self.assertTrue(Path(reply["result"]["key_file"]).parent.name.startswith("ab-pack-"))


if __name__ == "__main__":
    unittest.main()
