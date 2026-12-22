"""Regression tests for the eight defects of docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md (fixed 2026-11-15).

Synthetic data everywhere; the real m1/m2 files under projects/ are used when present (skipped otherwise). The
Loopcloud tests use a synthetic catalogue only. No FL, no render, no MIDI.
"""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import tempfile
import unittest
import wave
from pathlib import Path

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

from _paths import ROOT, TEMPLATE_FLP, needs_template
from fl_studio import file_tools, knowledge, tools
from fl_studio.flp import format as flp_format, verify
from fl_studio.flp.format import FlpError
from fl_studio.music import measure, structure
from fl_studio.providers import analysis

M1 = ROOT / "projects" / "m1-eight-bars"
M2 = ROOT / "projects" / "m2-study-32"


def first(pattern: str, base: Path) -> Path | None:
    found = sorted(base.glob(pattern)) if base.is_dir() else []
    return found[0] if found else None


def needs(path_or_none, what):
    return unittest.skipUnless(path_or_none is not None and Path(path_or_none).exists(),
                               f"needs {what} (projects/ is the user's music and is not in git)")


def write_pcm(path: Path, channels_data, rate=44100):
    """16-bit PCM WAV from a (frames, channels) float array."""
    data = np.atleast_2d(np.asarray(channels_data, dtype=np.float64))
    if data.shape[0] < data.shape[1]:
        data = data.T
    pcm = np.clip(np.round(data * 32767), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(pcm.shape[1])
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())
    return path


def sine(seconds, freq, amp, rate=44100):
    t = np.arange(int(seconds * rate)) / rate
    return amp * np.sin(2 * np.pi * freq * t)


# ------------------------------------------------------------------ 1. tempo


class TestTempoFolding(unittest.TestCase):
    CANDIDATES = [{"bpm": 68.0, "periodicity_score": 0.9, "relation": "primary"},
                  {"bpm": 34.0, "periodicity_score": 0.81, "relation": "half_time"},
                  {"bpm": 135.999, "periodicity_score": 0.81, "relation": "double_time"}]

    def tempo(self, bpm=68.0, confidence="high", candidates=None):
        return {"bpm": bpm, "confidence": confidence, "candidates": list(self.CANDIDATES if candidates is None else candidates)}

    def test_half_time_answer_is_folded_and_never_high(self):
        out = analysis.fold_tempo(self.tempo())
        self.assertEqual((out["tempo_bpm_raw"], out["tempo_bpm"]), (68.0, 135.999))
        self.assertEqual((out["confidence"], out["estimator_confidence"]), ("ambiguous_octave", "high"))
        self.assertIn("68", out["note"])
        self.assertIn("135.999", out["note"])

    def test_no_fold_without_a_candidate_at_the_folded_value(self):
        out = analysis.fold_tempo(self.tempo(candidates=[{"bpm": 68.0, "periodicity_score": 0.9, "relation": "primary"}]))
        self.assertEqual(out["tempo_bpm"], 68.0)
        self.assertIn("outside the working range", out["note"])

    def test_in_range_answer_without_rival_keeps_its_confidence(self):
        out = analysis.fold_tempo(self.tempo(136.0, "medium", [
            {"bpm": 136.0, "periodicity_score": 0.8, "relation": "primary"},
            {"bpm": 68.0, "periodicity_score": 0.7, "relation": "half_time"},
            {"bpm": 272.0, "periodicity_score": 0.7, "relation": "double_time"}]))
        self.assertEqual((out["tempo_bpm"], out["confidence"]), (136.0, "medium"))
        self.assertNotIn("note", out)

    def test_in_range_rival_octave_is_ambiguous(self):
        out = analysis.fold_tempo(self.tempo(100.0, "high", [
            {"bpm": 100.0, "periodicity_score": 0.8, "relation": "primary"},
            {"bpm": 200.0, "periodicity_score": 0.72, "relation": "double_time"}]), [80, 220])
        self.assertEqual((out["tempo_bpm"], out["confidence"]), (100.0, "ambiguous_octave"))

    def test_expected_bpm_picks_the_octave_and_says_so(self):
        out = analysis.fold_tempo(self.tempo(), None, 68)
        self.assertEqual((out["tempo_bpm"], out["octave_source"]), (68.0, "expected_bpm"))
        self.assertIn("expected_bpm", out["note"])
        out = analysis.fold_tempo(self.tempo(), None, 136)
        self.assertEqual((out["tempo_bpm"], out["octave_source"], out["confidence"]), (135.999, "expected_bpm", "ambiguous_octave"))
        out = analysis.fold_tempo(self.tempo(), None, 150)  # no candidate near 150: not applied
        self.assertIn("matches no estimator candidate", out["note"])
        self.assertEqual(out["tempo_bpm"], 135.999)

    def test_custom_range_and_bad_range(self):
        out = analysis.fold_tempo(self.tempo(), [60, 120])
        self.assertEqual(out["tempo_bpm"], 68.0)
        with self.assertRaises(ValueError):
            analysis.fold_tempo(self.tempo(), [100, 150])

    def test_tool_passes_the_new_arguments_and_validates_the_range(self):
        from test_file_tools import fake_backend, write_wav
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            write_wav(root / "a.wav", 1)
            calls = []
            ask = lambda request: file_tools.audio_analyze(request, root=root, backend=fake_backend(calls),  # noqa: E731
                                                           predicates={"always": lambda: True, "analysis_backend_importable": lambda: True})
            result = ask({"action": "tempo_key", "path": "a.wav", "tempo_range": [80, 160], "expected_bpm": 120})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["result"]["tempo"]["tempo_range"], [80.0, 160.0])
            for bad in ([100, 150], [0, 10], ["a", "b"], [1]):
                self.assertEqual(ask({"action": "tempo_key", "path": "a.wav", "tempo_range": bad})["code"], "INVALID_ARGUMENT", bad)

    @needs(first("p2/render/mix*/mix.wav", M1), "the m1 mixes")
    @unittest.skipUnless(analysis.backend_importable(), "analysis backend not importable")
    def test_real_m1_mixes_come_back_as_136_not_certain(self):
        mixes = [first(f"{run}/render/mix*/mix.wav", M1) for run in ("p2", "p3-levels", "p5-hatswap", "p6-donor")]
        for mix in [m for m in mixes if m]:
            tempo = analysis.tempo_key(str(mix))["tempo"]
            self.assertEqual(tempo["tempo_bpm_raw"], 68.0, mix)
            self.assertAlmostEqual(tempo["tempo_bpm"], 136.0, delta=0.1)
            self.assertEqual(tempo["confidence"], "ambiguous_octave")
            self.assertEqual(tempo["estimator_confidence"], "high")
            self.assertIn("note", tempo)

    @needs(first("p2/render/mix*/mix.wav", M2), "the m2 mix")
    @unittest.skipUnless(analysis.backend_importable(), "analysis backend not importable")
    def test_real_m2_mix_is_unchanged(self):
        tempo = analysis.tempo_key(str(first("p2/render/mix*/mix.wav", M2)))["tempo"]
        self.assertAlmostEqual(tempo["tempo_bpm"], 136.0, delta=0.1)
        self.assertEqual(tempo["tempo_bpm"], tempo["tempo_bpm_raw"])
        self.assertNotEqual(tempo["confidence"], "ambiguous_octave")


# ------------------------------------------------------------------ 4. masking


@unittest.skipIf(np is None or not analysis.backend_importable(), "analysis backend not importable")
class TestMaskingAlignment(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def bursts(self, seconds):
        """100 Hz plus 3 kHz bursts every half second: a lead with energy in two bands."""
        sig = sine(seconds, 100, 0.2)
        gate = (np.arange(len(sig)) // 11025) % 2 == 0
        return sig + sine(seconds, 3000, 0.2) * gate

    def test_unequal_lengths_are_trimmed_and_reported(self):
        a = write_pcm(self.tmp / "a.wav", self.bursts(4.0))
        b = write_pcm(self.tmp / "b.wav", sine(3.0, 100, 0.2))
        result = analysis.masking(str(a), str(b))
        self.assertTrue(result["context_ready"], result["readiness_reasons"])
        alignment = result["alignment"]
        self.assertEqual(alignment["aligned_frames"], 3 * 44100)
        self.assertEqual(alignment["dropped_frames"], {"a": 44100, "b": 0})
        self.assertIn("masking", result)

    def test_silent_band_is_not_applicable_never_a_huge_ratio(self):
        a = write_pcm(self.tmp / "a.wav", self.bursts(4.0))
        b = write_pcm(self.tmp / "b.wav", sine(4.0, 100, 0.2))  # nothing above 100 Hz: quantisation noise only
        result = analysis.masking(str(a), str(b))
        bands = result["masking"]["bands"]
        self.assertTrue(bands["high_mid"]["not_applicable"], bands["high_mid"])
        self.assertIn("high_mid", result["masking"]["not_applicable_bands"])
        for name, band in bands.items():
            for key, value in band.items():
                if key.endswith("_db"):
                    self.assertLess(abs(value), 60, (name, key, value))
        self.assertLess(abs(result["balance"]["vocal_minus_instrument_active_median_db"]), 60)
        self.assertEqual(result["masking"]["main_overlap_band"], "low")

    def test_sample_rate_mismatch_and_short_overlap_are_refused_with_codes(self):
        a = write_pcm(self.tmp / "a.wav", sine(3.0, 100, 0.2), rate=44100)
        b = write_pcm(self.tmp / "b.wav", sine(3.0, 100, 0.2, 48000), rate=48000)
        short = write_pcm(self.tmp / "short.wav", sine(0.5, 100, 0.2))
        with self.assertRaises(analysis.AnalysisRefused) as ctx:
            analysis.masking(str(a), str(b))
        self.assertEqual(ctx.exception.code, "SAMPLE_RATE_MISMATCH")
        with self.assertRaises(analysis.AnalysisRefused) as ctx:
            analysis.masking(str(a), str(short))
        self.assertEqual(ctx.exception.code, "OVERLAP_TOO_SHORT")
        predicates = {"always": lambda: True, "analysis_backend_importable": lambda: True}
        result = file_tools.audio_analyze({"action": "masking", "a": "a.wav", "b": "short.wav"}, root=self.tmp.resolve(),
                                          predicates=predicates)
        self.assertEqual((result["ok"], result["code"]), (False, "OVERLAP_TOO_SHORT"))

    @needs(first("p2/render/stem-kick*/stem-kick.wav", M1), "the m1 kick and bass stems")
    def test_real_kick_vs_bass_stems(self):
        kick = first("p2/render/stem-kick*/stem-kick.wav", M1)
        bass = first("p2/render/stem-bass*/stem-bass.wav", M1)
        if bass is None:
            self.skipTest("no bass stem")
        result = analysis.masking(str(kick), str(bass))
        self.assertTrue(result["context_ready"])
        self.assertGreater(result["alignment"]["aligned_frames"], 44100)
        self.assertTrue(any(result["alignment"]["dropped_frames"].values()))  # stems of one run differ in length
        for band in result["masking"]["bands"].values():
            for key, value in band.items():
                if key.endswith("_db"):
                    self.assertLess(abs(value), 60, (key, value))
        self.assertIn(result["masking"]["main_overlap_band"], ("sub", "low", "low_mid"))


# ------------------------------------------------------------------ 5. measure peak / tail


@unittest.skipIf(np is None, "numpy not installed")
class TestMeasurePeakAndTail(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_peak_is_the_true_sample_peak_over_all_channels(self):
        left = sine(4.0, 440, 0.9)
        path = write_pcm(self.tmp / "lr.wav", np.stack([left, np.zeros_like(left)], axis=1))
        result = measure.measure_wav(path, 120.0, 2)
        self.assertAlmostEqual(result["peak_db"], -0.9, delta=0.1)       # 20 log10(0.9)
        self.assertAlmostEqual(result["mono_peak_db"], -6.9, delta=0.1)  # the mono mean has half the peak
        self.assertAlmostEqual(result["bars"][0]["peak_db"], -0.9, delta=0.1)
        self.assertAlmostEqual(result["bars"][0]["mono_peak_db"], -6.9, delta=0.1)

    def test_clipping_in_one_channel_is_counted(self):
        left = np.ones(44100 * 2) * 0.9995
        path = write_pcm(self.tmp / "clip.wav", np.stack([left, np.zeros_like(left)], axis=1))
        self.assertEqual(measure.measure_wav(path, 120.0, 1)["clipped_samples"], 44100 * 2)

    def test_tail_beyond_the_declared_bars_is_reported(self):
        audio = np.concatenate([sine(2.0, 440, 0.5), np.zeros(44100 * 2)])  # bar 1 audible, bar 2 digital silence
        path = write_pcm(self.tmp / "tail.wav", audio)
        result = measure.measure_wav(path, 120.0, 1)
        self.assertEqual(result["tail"]["seconds"], 2.0)
        self.assertTrue(result["tail"]["silent"])
        self.assertLess(result["tail"]["rms_db"], -60)
        loud = measure.measure_wav(write_pcm(self.tmp / "tail2.wav", sine(4.0, 440, 0.5)), 120.0, 1)
        self.assertFalse(loud["tail"]["silent"])
        exact = measure.measure_wav(path, 120.0, 2)
        self.assertEqual(exact["tail"], {"seconds": 0.0, "rms_db": None, "silent": False})

    @needs(first("p6-donor/render/mix*/mix.wav", M1), "the m1 p6 mix")
    def test_real_p6_mix_peak_is_the_sample_peak(self):
        wav = first("p6-donor/render/mix*/mix.wav", M1)
        result = measure.measure_wav(wav, 136.0, 8)
        import soundfile
        samples, _ = soundfile.read(str(wav), always_2d=True)
        self.assertAlmostEqual(result["peak_db"], 20 * np.log10(np.abs(samples).max()), delta=0.06)
        self.assertGreaterEqual(result["peak_db"], result["mono_peak_db"])
        self.assertIn("tail", result)


# ------------------------------------------------------------------ 3. structure rms


@unittest.skipIf(np is None, "numpy not installed")
class TestStructureRms(unittest.TestCase):
    def test_section_rms_is_the_power_mean_not_the_mean_of_db(self):
        # 120 BPM: a bar is 2 s. Bars 1-2 loud (0.5), bars 3-4 very quiet (0.0005): one section (phrase_bars 4).
        audio = np.concatenate([sine(4.0, 440, 0.5), sine(4.0, 440, 0.0005)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "uneven.wav"
            write_pcm(path, audio)
            result = structure.analyze_structure(str(path), 120.0, phrase_bars=4)
        section = result["sections"][0]
        power = np.mean(audio ** 2)
        self.assertAlmostEqual(section["rms_db"], 10 * np.log10(power), delta=0.2)
        db_mean = np.mean([bar["rms_db"] for bar in result["bars"]])
        self.assertGreater(section["rms_db"] - db_mean, 10)  # the old mean of dB values was 20+ dB too low
        self.assertEqual(result["bars_analysed"], 4)

    @needs(first("p2/render/mix*/mix.wav", M2), "the m2 mix")
    def test_real_m2_sections_match_the_power_rms(self):
        import soundfile
        wav = first("p2/render/mix*/mix.wav", M2)
        result = structure.analyze_structure(str(wav), 136.0)
        samples, rate = soundfile.read(str(wav), always_2d=True)
        bar = 240 / 136.0
        for section in result["sections"]:
            lo, hi = int(round((section["bars"][0] - 1) * bar * rate)), int(round(section["bars"][1] * bar * rate))
            expected = 10 * np.log10(np.mean(samples[lo:hi] ** 2))
            self.assertAlmostEqual(section["rms_db"], expected, delta=0.3, msg=section["bars"])


# ------------------------------------------------------------------ 6. kb


class TestKnowledgeBase(unittest.TestCase):
    def test_search_ignores_diacritics_and_case(self):
        plain = knowledge.kb_search("arrangement", 50)
        accented = knowledge.kb_search("ÁRRANGEMENT", 50)
        self.assertEqual(plain["total_matches"], accented["total_matches"])
        self.assertIn("04-aranzacja.md", [hit["path"] for hit in plain["results"]])

    def test_limit_and_total_matches(self):
        everything = knowledge.kb_search("sidechain", 50)
        self.assertGreater(everything["total_matches"], 8)
        default = knowledge.kb_search("sidechain")
        self.assertEqual((default["limit"], len(default["results"]), default["total_matches"]),
                         (8, 8, everything["total_matches"]))
        self.assertIn("more matching sections", default["note"])
        one = tools.kb("search", "sidechain", limit=1)
        self.assertEqual((one["ok"], one["returned"], len(one["results"])), (True, 1, 1))
        for bad in (0, 51, "3", True):
            self.assertEqual(tools.kb("search", "sidechain", limit=bad)["code"], "KB_ERROR", bad)

    def test_unknown_id_lists_the_chapters_and_never_names_kb_list(self):
        messages = set()
        for path in ("no-such.md", "../README.md", "README.txt"):
            result = tools.kb("read", path)
            self.assertEqual(result["code"], "KB_ERROR")
            self.assertIn("04-aranzacja.md", result["chapters"])
            self.assertNotIn("kb_list", result["message"])
            self.assertNotIn("kb_read", result["message"])
            messages.add(result["message"])
        self.assertEqual(len(messages), 3)  # missing, outside knowledge/, not a chapter: three different reasons
        self.assertNotIn("kb_read", knowledge.kb_search("sidechain")["note"])


# ------------------------------------------------------------------ 2. flp.verify levels


class TestVerifyLevels(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def write(self, name, project):
        path = self.tmp / name
        path.write_bytes(project.serialize())
        return str(path)

    def compare(self, a, b, **kwargs):
        return verify.compare_projects(a, b, **kwargs)

    @needs_template
    def test_channel_volume_change_is_a_mismatch_by_default(self):
        base = flp_format.Project.parse(TEMPLATE_FLP.read_bytes())
        changed = flp_format.Project.parse(TEMPLATE_FLP.read_bytes())
        changed.set_channel_volume_raw(2, 3000)
        result = self.compare(self.write("a.flp", base), self.write("b.flp", changed))
        self.assertEqual((result["status"], result["verified"]), ("mismatch", False))
        self.assertFalse(result["checks"]["channel_levels"])
        rows = result["differences"]["level_changes"]["channel_levels"]
        self.assertEqual([(r["channel"], r["before"], r["after"]) for r in rows], [(2, 10000, 3000)])
        self.assertIn("name", rows[0])

    @needs_template
    def test_mixer_volume_change_is_a_mismatch_by_default(self):
        base = flp_format.Project.parse(TEMPLATE_FLP.read_bytes())
        changed = flp_format.Project.parse(TEMPLATE_FLP.read_bytes())
        insert = next((i for i in range(1, 10) if changed.mixer_volume_raw(i) is not None), None)
        if insert is None:
            self.skipTest("template has no insert volume record")
        changed.set_mixer_volume_raw(insert, 6000)
        result = self.compare(self.write("a.flp", base), self.write("b.flp", changed))
        self.assertFalse(result["verified"])
        self.assertFalse(result["checks"]["mixer_levels"])
        rows = result["differences"]["level_changes"]["mixer_levels"]
        self.assertEqual([(r["insert"], r["after"]) for r in rows], [(insert, 6000)])

    @needs_template
    def test_sampler_sample_path_change_is_a_mismatch_by_default(self):
        base = flp_format.Project.parse(TEMPLATE_FLP.read_bytes())
        changed = flp_format.Project.parse(TEMPLATE_FLP.read_bytes())
        sampler = None
        for index, _, _ in changed._channel_blocks():
            try:
                if changed.channel_sample_path(index) is not None:
                    sampler = index
                    break
            except FlpError:
                continue
        if sampler is None:
            self.skipTest("template has no sampler channel")
        changed.set_channel_sample_path(sampler, "C:\\elsewhere\\other.wav")
        result = self.compare(self.write("a.flp", base), self.write("b.flp", changed))
        self.assertFalse(result["verified"])
        self.assertFalse(result["checks"]["channel_samples"])
        rows = result["differences"]["level_changes"]["channel_samples"]
        self.assertEqual((rows[0]["channel"], rows[0]["after"]), (sampler, "C:\\elsewhere\\other.wav"))

    @needs_template
    def test_identical_files_still_match_and_opaque_semantics_are_kept(self):
        base = flp_format.Project.parse(TEMPLATE_FLP.read_bytes())
        a, b = self.write("a.flp", base), self.write("b.flp", base)
        result = self.compare(a, b)
        self.assertEqual((result["status"], result["verified"]), ("matched", True))
        self.assertFalse(result["opaque_preservation"]["required"])
        self.assertTrue(all(result["checks"][k] for k in ("channel_levels", "mixer_levels", "channel_samples")))

    @needs(M1 / "p3-levels" / "mix.flp", "the m1 p2 and p3-levels FLPs")
    def test_real_p2_vs_p3_levels(self):
        result = file_tools.flp({"action": "verify", "expected_flp": str(M1 / "p2" / "mix.flp"),
                                 "actual_flp": str(M1 / "p3-levels" / "mix.flp")})
        self.assertFalse(result["verified"])
        self.assertEqual(result["result"]["status"], "mismatch")
        rows = result["result"]["differences"]["level_changes"]["channel_levels"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all({"channel", "name", "before", "after"} <= set(r) for r in rows))
        strict = file_tools.flp({"action": "verify", "expected_flp": str(M1 / "p2" / "mix.flp"),
                                 "actual_flp": str(M1 / "p3-levels" / "mix.flp"), "require_opaque_equal": True})
        self.assertFalse(strict["verified"])


# ------------------------------------------------------------------ 7. samples.find (synthetic catalogue)


class TestSamplesFindCounts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_loopcloud_provider as lc
        cls.lc = lc
        cls._tmp = lc.cat.private_temp_dir("fl_studio_loopcloud_fix_")
        base = cls._tmp.__enter__()
        # Add a CHILD tag under Techno ("Hard Techno"), carried by one extra file that has no plain Techno tag.
        lc.TAGS[lc.U(4)] = (lc.U(3), "Hard Techno")
        lc.FILES.append((13, "Hard_132_F.wav", 132, [4, 6, 7, 11, 14], (0.9, 60)))
        cls.addClassCleanup(lambda: (lc.TAGS.pop(lc.U(4), None), lc.FILES.pop()))
        cls.catalogue = lc.build_catalogue(base)
        # One file is not on disk: local_only (the default) drops it and the result must say so.
        (base / "Loopcloud" / "Test Pack (abcdef123456)" / "Kick_131_F.wav").unlink()

    @classmethod
    def tearDownClass(cls):
        cls._tmp.__exit__(None, None, None)

    def find(self, **query):
        return tools.samples_find({"action": "find", **query}, catalogue=self.catalogue, predicates=self.lc.PRESENT)["result"]

    def test_tag_search_includes_child_tags_and_says_so(self):
        listed = dict(tools.samples_find({"action": "tags", "category": "Genres"}, catalogue=self.catalogue,
                                         predicates=self.lc.PRESENT)["result"]["values"])
        found = self.find(tags=["Techno"], local_only=False)
        self.assertEqual(listed["Techno"], 3)             # items carrying exactly Techno
        self.assertEqual(found["catalogue_matches"], 4)   # plus the item carrying only its child tag
        self.assertIn("CHILD tag", found["count_basis"])
        self.assertIn("exactly", tools.samples_find({"action": "tags", "category": "Genres"}, catalogue=self.catalogue,
                                                    predicates=self.lc.PRESENT)["result"]["count_basis"])

    def test_filters_applied_include_defaults_and_the_shortfall_is_explained(self):
        found = self.find(tags=["Techno"], limit=50)
        self.assertTrue(found["filters_applied"]["local_only"])
        self.assertEqual((found["filters_applied"]["tags"], found["filters_applied"]["limit"]), (["Techno"], 50))
        self.assertEqual((found["catalogue_matches"], found["matched_total"], found["returned"]), (4, 3, 3))
        self.assertIn("local_only is true", found["not_returned_reason"])
        self.assertIn("3 of the 4 catalogue matches", found["not_returned_reason"])
        everything = self.find(tags=["Techno"], limit=50, local_only=False)
        self.assertEqual((everything["matched_total"], everything["returned"]), (4, 4))
        self.assertIn("only 4 items match", everything["not_returned_reason"])

    def test_limit_reached_is_explained_and_no_reason_when_exactly_filled(self):
        found = self.find(tags=["Techno"], limit=2, local_only=False)
        self.assertEqual(found["returned"], 2)
        self.assertIn("limit=2 reached", found["not_returned_reason"])
        exact = self.find(tags=["Techno"], limit=4, local_only=False)
        self.assertIsNone(exact["not_returned_reason"])


# ------------------------------------------------------------------ 8. documented error codes


class TestDocumentedErrorCodes(unittest.TestCase):
    def test_flp_save_template_bad_id_is_invalid_template_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "song.flp").write_bytes(b"x")
            for request in ({"action": "save_template", "flp": "song.flp", "id": "Bad Id"},
                            {"action": "save_template", "flp": "song.flp", "id": "a" * 41},
                            {"action": "save_template", "flp": "song.flp"}):
                result = file_tools.flp(request, root=root)
                self.assertEqual((result["code"], result["path"]), ("INVALID_TEMPLATE_ID", "args.id"), request)

    def test_bank_verdict_without_the_owner_is_verdict_needs_owner(self):
        for extra in ({}, {"decided_by": "claude"}):
            result = tools.sound_bank({"action": "verdict", "id": "x", "status": "keep", "note": "n", **extra},
                                      predicates={"always": lambda: True})
            self.assertEqual((result["code"], result["path"]), ("VERDICT_NEEDS_OWNER", "args.decided_by"), extra)

    def test_missing_template_message_has_no_absolute_path_and_preflight_names_audio_prepare(self):
        result = tools.music_validate({"template": "no-such-template"})
        message = result["errors"][0]["message"]
        self.assertEqual(result["errors"][0]["code"], "TEMPLATE_MISSING")
        self.assertNotIn(str(ROOT), message)
        from fl_studio.music import production
        self.assertNotIn("local/", Path(production.__file__).read_text(encoding="utf-8").split("tool=")[1][:30])


if __name__ == "__main__":
    unittest.main()
