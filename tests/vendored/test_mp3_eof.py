# Ported from PostFader tests/test_mp3_eof.py (Apache-2.0, pinned commit 480bedd1cde98fe272c5e02f66efd7aa83315d0b);
# changes: import paths, ROOT/path constants and skip markers only. See docs/VENDORED.md.
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from fl_studio.audio import audio
# (import of advisory.AudioFileDescription removed: advisory not vendored; its only test is skipped)


class MP3EndOfFile(unittest.TestCase):
    def load_fake(self, fmt, seconds=None):
        with tempfile.NamedTemporaryFile() as f:
            info=SimpleNamespace(samplerate=1000,channels=2,frames=2000,format=fmt,subtype='test')
            def decode(path, frames, **kwargs):
                return np.ones((min(1800, frames),2))*.01,1000
            with patch.object(audio.sf,'info',return_value=info),patch.object(audio.sf,'read',side_effect=decode):
                return audio.load(f.name,max_seconds=seconds)

    def test_mp3_decoder_eof_is_not_a_time_limit(self):
        a=self.load_fake('MP3',seconds=600)
        self.assertEqual(a.meta['source_frames'],1800)
        self.assertEqual(a.meta['header_frames'],2000)
        self.assertFalse(a.meta['truncated'])
        self.assertIsNone(a.meta['truncated_by'])

    def test_actual_time_limit_still_reported(self):
        a=self.load_fake('MP3',seconds=1)
        self.assertTrue(a.meta['truncated'])
        self.assertEqual(a.meta['truncated_by'],'max_seconds')

    def test_pcm_short_read_not_silently_accepted(self):
        self.assertTrue(self.load_fake('WAV').meta['truncated'])

    @unittest.skip("needs advisory.AudioFileDescription (not vendored)")

    def test_eof_metadata_fits_public_response_contract(self):
        a = self.load_fake('MP3', seconds=600)
        result = AudioFileDescription(
            path='test.mp3', duration_sec=a.duration, sample_rate=a.rate,
            channels=a.channels, sha256='0' * 64, **a.meta,
        )
        self.assertEqual(result.header_frames, 2000)
        self.assertEqual(result.source_frames, 1800)
        self.assertTrue(result.compressed_eof)
        self.assertFalse(result.truncated)


if __name__=='__main__': unittest.main()
