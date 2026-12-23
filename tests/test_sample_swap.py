"""Sampler sample swap (event 196), builder ``channel_samples``, MusicPlan part ``sample`` and the
``normalize`` action of audio_prepare. docs/FLP-SAMPLE-SWAP.md. No FL is started; the real template is read
only, every write goes to temp dirs.

Run: python -B tests/test_sample_swap.py
"""
import copy
import json
import os
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import _paths  # noqa: F401  (puts the repo root on sys.path)
from _paths import ROOT, TEMPLATE_FLP, needs_m1, needs_template  # noqa: E402
from fl_studio import audio_prep, sample_paths, tools  # noqa: E402
from fl_studio.flp import build as arrangement_build  # noqa: E402
from fl_studio.flp.format import FlpError, Project  # noqa: E402
from fl_studio.music import pipeline, plan as music_plan  # noqa: E402
import test_pipeline as tp  # noqa: E402

try:
    import numpy as np
    import soundfile as sf
except ImportError:  # pragma: no cover
    np = sf = None

TEMPLATE = music_plan.load_template(ROOT / "fl_studio" / "templates" / "rhythm-techno-v4.template.json")
FACTORY_PREFIX = "%FLStudioFactoryData%\\Data\\Patches\\Packs\\Legacy\\Drums\\Dance\\"
ALWAYS = {"always": lambda: True}


def write_wav(path: Path, frames=2000, rate=44100, channels=2, width=2, amplitude=0.25) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = 2 ** (8 * width - 1) - 1
    value = round(amplitude * peak)
    raw = b"".join(int(value if (i // 20) % 2 else -value).to_bytes(width, "little", signed=True)
                   for i in range(frames) for _ in range(channels))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(raw)
    return path


def synthetic_project(sampler_path="C:\\a\\one.wav") -> Project:
    """Three channels: sampler 0, plugin 1, audio clip 2 (events as in FL blocks, only what the code reads)."""
    def block(index, kind, sample):
        out = [(64, struct.pack("<H", index)), (21, bytes([kind])), (203, "name\x00".encode("utf-16-le")),
               (219, struct.pack("<6I", 6400, 10000, 0, 256, 0, 0)), (104, struct.pack("<H", 1))]
        if sample is not None:
            out.append((196, (sample + "\x00").encode("utf-16-le")))
        return out + [(170, b"\x01\x02\x03\x04"), (51, b"\x00")]
    events = block(0, 0, sampler_path) + block(1, 2, None) + block(2, 4, "C:\\a\\clip.wav")
    return Project(fmt=0, channels=3, ppq=96, events=events)


class TestFormatSynthetic(unittest.TestCase):
    def test_read_and_write_change_only_the_path_event(self):
        project = synthetic_project()
        self.assertEqual(project.channel_sample_path(0), "C:\\a\\one.wav")
        before = list(project.events)
        longer = "D:\\much\\longer folder\\with ünïcode\\sample.wav"
        project.set_channel_sample_path(0, longer)
        self.assertEqual(project.channel_sample_path(0), longer)
        changed = [k for k, (a, b) in enumerate(zip(before, project.events)) if a != b]
        self.assertEqual(len(changed), 1)
        self.assertEqual(project.events[changed[0]][0], 196)
        self.assertEqual(len(before), len(project.events))
        again = Project.parse(project.serialize())  # length varint recomputed, file re-parses
        self.assertEqual(again.events, project.events)
        self.assertEqual(again.channel_sample_path(0), longer)
        project.set_channel_sample_path(0, "C:\\a\\one.wav")  # shorter again: byte-identical to the start
        self.assertEqual(project.serialize(), synthetic_project().serialize())

    def test_a_cloned_audio_channel_does_not_copy_pattern_metadata_between_blocks(self):
        project = synthetic_project()
        metadata = [(65, struct.pack("<H", 1)), (193, "Intro\x00".encode("utf-16-le"))]   # FL can keep these between blocks
        last = [(64, struct.pack("<H", 3)), (21, b"\x00"), (170, b"\x01\x02\x03\x04"), (51, b"\x00")]
        project.events += metadata + last
        project.channels = 4
        new_index = project.add_audio_channel(2, "clone", "C:\\a\\other.wav")
        self.assertEqual(new_index, 4)
        self.assertEqual([eid for eid, _ in project.events].count(193), 1)
        self.assertEqual([eid for eid, _ in project.events].count(196), 3)   # the source clip keeps its own path

    def test_refuses_other_channel_types(self):
        project = synthetic_project()
        for index in (1, 2):  # plugin generator, audio clip
            with self.assertRaises(FlpError):
                project.set_channel_sample_path(index, "C:\\x.wav")
            with self.assertRaises(FlpError):
                project.channel_sample_path(index)
        automation = synthetic_project()
        automation.events[1] = (21, b"\x05")
        with self.assertRaises(FlpError):
            automation.set_channel_sample_path(0, "C:\\x.wav")
        self.assertIsNone(project.channel_sample_path(9))  # missing channel reads as None
        with self.assertRaises(FlpError):
            project.set_channel_sample_path(9, "C:\\x.wav")

    def test_refuses_bad_values_and_layouts(self):
        project = synthetic_project()
        for bad in ("", "a\x00b", "x" * 260, None, 5, b"x"):
            with self.assertRaises(FlpError, msg=repr(bad)):
                project.set_channel_sample_path(0, bad)
        self.assertEqual(project.serialize(), synthetic_project().serialize())  # nothing changed
        no_path = synthetic_project()
        del no_path.events[5]
        with self.assertRaises(FlpError):
            no_path.set_channel_sample_path(0, "C:\\x.wav")
        two = synthetic_project()
        two.events.insert(5, two.events[5])
        with self.assertRaises(FlpError):
            two.set_channel_sample_path(0, "C:\\x.wav")
        unterminated = synthetic_project()
        unterminated.events[5] = (196, "C:\\x.wav".encode("utf-16-le"))
        with self.assertRaises(FlpError):
            unterminated.channel_sample_path(0)


@needs_template
class TestFormatTemplate(unittest.TestCase):
    def project(self):
        return Project.parse(TEMPLATE_FLP.read_bytes())

    def test_reads_the_template_paths(self):
        project = self.project()
        self.assertEqual(project.channel_sample_path(2), FACTORY_PREFIX + "Basic 808 HiHat.wav")
        self.assertEqual(project.channel_sample_path(1), FACTORY_PREFIX + "Basic 808 Clap.wav")
        self.assertTrue(project.channel_sample_path(15).endswith("Kick_STCU091_hit_fade.wav"))

    def test_every_other_event_is_byte_identical_and_the_file_reparses(self):
        project = self.project()
        original = self.project()
        for new in ("D:\\x\\h.wav", FACTORY_PREFIX + "Basic 808 Kick.wav", "D:\\" + "a" * 200 + ".wav"):
            project.set_channel_sample_path(2, new)
            self.assertEqual(len(project.events), len(original.events))
            changed = [k for k, (a, b) in enumerate(zip(original.events, project.events)) if a != b]
            self.assertEqual([project.events[k][0] for k in changed], [196])
            data = project.serialize()
            again = Project.parse(data)
            self.assertEqual(again.events, project.events)
            self.assertEqual(again.channel_sample_path(2), new)
            self.assertEqual((again.fmt, again.channels, again.ppq), (original.fmt, original.channels, original.ppq))
            self.assertEqual(again.playlist(), original.playlist())
            self.assertEqual(again.patterns(), original.patterns())
        delta = len(project.serialize()) - len(TEMPLATE_FLP.read_bytes())
        self.assertTrue(delta > 0)

    def test_refuses_plugin_audio_and_automation_channels(self):
        project = self.project()
        info = project.channel_info()
        types = {i: c.get("type") for i, c in info.items()}
        for index, kind in types.items():
            if kind == 0:
                continue
            with self.assertRaises(FlpError, msg=f"channel {index} type {kind}"):
                project.set_channel_sample_path(index, "D:\\x\\h.wav")
        self.assertEqual({0, 2, 4, 5} & set(types.values()), {0, 2, 4, 5})  # the template has all four kinds


class TestSamplePaths(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.ws = self.tmp / "ws"
        self.factory = self.tmp / "factory"
        write_wav(self.ws / "samples" / "a.wav")
        write_wav(self.factory / "Data" / "Patches" / "f.wav")
        write_wav(self.tmp / "elsewhere" / "o.wav")
        patcher = mock.patch.dict(os.environ, {sample_paths.FACTORY_ENV: str(self.factory)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def code(self, value):
        with self.assertRaises(sample_paths.SampleError) as caught:
            sample_paths.resolve_sample(value, self.ws)
        return caught.exception.code

    def test_forms_and_what_is_written(self):
        absolute = str(self.ws / "samples" / "a.wav")
        for given in ("samples/a.wav", "samples\\a.wav", absolute):
            file, text = sample_paths.resolve_sample(given, self.ws)
            self.assertEqual(file, self.ws / "samples" / "a.wav")
            self.assertEqual(text, absolute.replace("/", "\\"))
        file, text = sample_paths.resolve_sample(f"{sample_paths.FACTORY_TOKEN}\\Data\\Patches\\f.wav", self.ws)
        self.assertEqual((file, text), (self.factory / "Data" / "Patches" / "f.wav",
                                        "%FLStudioFactoryData%\\Data\\Patches\\f.wav"))
        _, same = sample_paths.resolve_sample(str(self.factory / "Data" / "Patches" / "f.wav"), self.ws)
        self.assertEqual(same, text)  # an absolute path below the factory root is written in factory form

    def test_refusals(self):
        self.assertEqual(self.code(str(self.tmp / "elsewhere" / "o.wav")), "SAMPLE_OUTSIDE_ALLOWED_ROOTS")
        self.assertEqual(self.code("../elsewhere/o.wav"), "SAMPLE_OUTSIDE_ALLOWED_ROOTS")
        self.assertEqual(self.code("%FLStudioFactoryData%\\..\\elsewhere\\o.wav"), "SAMPLE_OUTSIDE_ALLOWED_ROOTS")
        self.assertEqual(self.code("samples/missing.wav"), "SAMPLE_NOT_FOUND")
        self.assertEqual(self.code("samples"), "SAMPLE_INVALID")  # no .wav suffix
        for bad in ("", "   ", None, 5, "a\x00.wav"):
            self.assertEqual(self.code(bad), "SAMPLE_INVALID", repr(bad))
        (self.ws / "samples" / "dir.wav").mkdir()
        self.assertEqual(self.code("samples/dir.wav"), "SAMPLE_NOT_FOUND")

    def test_wav_info(self):
        info = sample_paths.wav_info(self.ws / "samples" / "a.wav")
        self.assertEqual((info["format"], info["channels"], info["sample_rate"], info["bits"], info["frames"]),
                         ("pcm", 2, 44100, 16, 2000))
        self.assertEqual(len(info["sha256"]), 64)
        bad = self.ws / "samples" / "bad.wav"
        bad.write_bytes(b"not a wav at all")
        with self.assertRaises(sample_paths.SampleError):
            sample_paths.wav_info(bad)
        good = (self.ws / "samples" / "a.wav").read_bytes()
        cut = self.ws / "samples" / "cut.wav"
        cut.write_bytes(good[:-100])  # data chunk longer than the file
        with self.assertRaises(sample_paths.SampleError):
            sample_paths.wav_info(cut)

    @unittest.skipIf(np is None, "numpy/soundfile not installed")
    def test_wav_info_float_and_24_bit(self):
        target = self.ws / "samples" / "f32.wav"
        sf.write(str(target), np.zeros((100, 1)) + 0.1, 48000, subtype="FLOAT")
        self.assertEqual(sample_paths.wav_info(target)["format"], "float")
        target24 = self.ws / "samples" / "p24.wav"
        sf.write(str(target24), np.zeros((100, 2)) + 0.1, 48000, subtype="PCM_24")
        info = sample_paths.wav_info(target24)
        self.assertEqual((info["format"], info["bits"], info["channels"]), ("pcm", 24, 2))


def arrangement(output: Path, **extra) -> dict:
    """Smallest valid builder plan on the real template: one hat note in slot 3."""
    return {"schema_version": "1.3", "template_flp": str(TEMPLATE_FLP), "template_sha256": TEMPLATE["sha256"],
            "output_flp": str(output), "bpm_expected": 136.0, "ppq_expected": 96,
            "time_signature_expected": {"numerator": 4, "denominator": 4}, "dry_run": False,
            "replace_playlist": True, "tracks": [{"index": 3, "name": "Hat"}],
            "new_patterns": [{"id": "hat", "channel": 2, "expected_channel_name": "808 HiHat", "transpose": 0,
                              "replace_pattern": 3,
                              "notes": [{"start_beats": 0.0, "length_beats": 0.25, "key": 60, "velocity": 100}]}],
            "clips": [{"id": "hat-1", "track": 3, "bar_start": 1, "bars": 1.0, "source": {"new_pattern": "hat"}}],
            **extra}


@needs_template
class TestBuilder(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.ws = self.tmp / "ws"
        self.wav = write_wav(self.ws / "samples" / "hat.wav")
        self.factory = self.tmp / "factory"
        write_wav(self.factory / "Data" / "Patches" / "f.wav")
        patcher = mock.patch.dict(os.environ, {sample_paths.FACTORY_ENV: str(self.factory)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.n = 0

    def build(self, samples, **kw):
        self.n += 1
        plan = arrangement(self.ws / f"out{self.n}.flp", channel_samples=samples, **kw)
        return arrangement_build.build(plan, self.ws, workspace_root=self.ws)

    def code(self, samples, **kw):
        with self.assertRaises(arrangement_build.PlanError) as caught:
            self.build(samples, **kw)
        return caught.exception.code

    def entry(self, sample="samples/hat.wav", channel=2, name="808 HiHat"):
        return {"channel": channel, "expected_channel_name": name, "sample": sample}

    def test_a_clip_beyond_the_32_bit_tick_range_is_refused_even_in_a_dry_run(self):
        for bar_start, bars in ((1000000000, 1.0), (1, 1e308), (1e308, 1.0)):
            clips = [{"id": "hat-1", "track": 3, "bar_start": bar_start, "bars": bars, "source": {"new_pattern": "hat"}}]
            for dry_run in (True, False):
                with self.subTest(bar_start=bar_start, bars=bars, dry_run=dry_run):
                    self.assertEqual(self.code([self.entry()], clips=clips, dry_run=dry_run), "INVALID_VALUE")
        self.assertEqual(list(self.ws.glob("*.flp")), [])

    def test_swaps_only_the_path_and_records_it(self):
        report = self.build([self.entry()])
        self.assertEqual(report["status"], "built")
        item = report["channel_samples"][0]
        self.assertEqual(item["sample_before"], FACTORY_PREFIX + "Basic 808 HiHat.wav")
        self.assertEqual(item["sample"], str(self.wav).replace("/", "\\"))
        self.assertEqual((item["channels"], item["sample_rate"], item["bits"], item["frames"]), (2, 44100, 16, 2000))
        built = Project.parse(Path(report["output_flp"]).read_bytes())
        self.assertEqual(built.channel_sample_path(2), item["sample"])
        # a build with no sample entry, same plan: every event except the swapped one is identical
        plain = arrangement_build.build(arrangement(self.ws / "plain.flp"), self.ws)
        other = Project.parse(Path(plain["output_flp"]).read_bytes())
        self.assertEqual(len(other.events), len(built.events))
        differing = [k for k, (a, b) in enumerate(zip(other.events, built.events)) if a != b]
        self.assertEqual([built.events[k][0] for k in differing], [196])
        self.assertEqual(other.channel_sample_path(15), built.channel_sample_path(15))

    def test_factory_sample_is_written_in_factory_form(self):
        report = self.build([self.entry(f"{sample_paths.FACTORY_TOKEN}\\Data\\Patches\\f.wav")])
        self.assertEqual(report["channel_samples"][0]["sample"], "%FLStudioFactoryData%\\Data\\Patches\\f.wav")

    def test_dry_run_reports_and_writes_nothing(self):
        plan = arrangement(self.ws / "dry.flp", channel_samples=[self.entry()])
        plan["dry_run"] = True
        report = arrangement_build.build(plan, self.ws, workspace_root=self.ws)
        self.assertEqual(report["status"], "validated")
        self.assertEqual(len(report["channel_samples"]), 1)
        self.assertFalse((self.ws / "dry.flp").exists())

    def test_refusals(self):
        self.assertEqual(self.code([self.entry("samples/none.wav")]), "SAMPLE_NOT_FOUND")
        outside = write_wav(self.tmp / "elsewhere" / "o.wav")
        self.assertEqual(self.code([self.entry(str(outside))]), "SAMPLE_OUTSIDE_ALLOWED_ROOTS")
        junk = self.ws / "samples" / "junk.wav"
        junk.write_bytes(b"RIFF....nope")
        self.assertEqual(self.code([self.entry("samples/junk.wav")]), "SAMPLE_UNREADABLE")
        self.assertEqual(self.code([self.entry(), self.entry()]), "INVALID_VALUE")  # channel twice
        self.assertEqual(self.code([self.entry(name="808 Clap")]), "CHANNEL_IDENTITY_MISMATCH")
        self.assertEqual(self.code([self.entry(channel=4, name="808 Astronomic")]), "UNSUPPORTED_CHANNEL")  # plugin
        self.assertEqual(self.code([{"channel": 2, "sample": "samples/hat.wav"}]), "INVALID_VALUE")
        self.assertEqual(self.code("samples/hat.wav"), "INVALID_VALUE")
        old = arrangement(self.ws / "old.flp", channel_samples=[self.entry()])
        old["schema_version"] = "1.2"
        with self.assertRaises(arrangement_build.PlanError) as caught:
            arrangement_build.build(old, self.ws, workspace_root=self.ws)
        self.assertEqual(caught.exception.code, "UNSUPPORTED_FEATURE")
        self.assertFalse(list(self.ws.glob("out*.flp")))  # a refused build leaves no file

    def test_audio_clip_channel_is_not_a_generator(self):
        names = {c["index"]: c["name"] for c in Project.parse(TEMPLATE_FLP.read_bytes()).channel_info().values()
                 if c.get("type") == 4}
        index, name = next(iter(names.items()))
        self.assertEqual(self.code([self.entry(channel=index, name=name)]), "CHANNEL_IDENTITY_MISMATCH")


def hat_plan(sample="samples/hat.wav", version="1.1", **extra) -> dict:
    parts = [{"role": "kick", "pattern_bars": 1, "notes": [
                 {"start_beats": 0.0, "length_beats": 0.25, "key": 60, "velocity": 110}]},
             {"role": "hat", "pattern_bars": 1, "sample": sample,
              "notes": [{"start_beats": 0.5, "length_beats": 0.25, "key": 60, "velocity": 90}]}]
    plan = {"schema_version": version, "title": "swap", "template": "rhythm-techno-v4", "bpm": 136.0,
            "key": {"tonic": "A", "mode": "minor"}, "bars": 1, "parts": parts,
            "sections": [{"role": "kick", "bar_start": 1, "bars": 1}, {"role": "hat", "bar_start": 1, "bars": 1}]}
    plan["parts"][1].update(extra)
    return plan


class TestMusicPlanSample(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.ws = self.tmp / "ws"
        write_wav(self.ws / "samples" / "hat.wav")
        write_wav(self.ws / "samples" / "hat2.wav")
        self.factory = self.tmp / "factory"
        patcher = mock.patch.dict(os.environ, {sample_paths.FACTORY_ENV: str(self.factory)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def codes(self, plan, root=True):
        return {e["code"] for e in music_plan.validate(plan, TEMPLATE, self.ws if root else None).errors}

    def test_valid_and_converted(self):
        self.assertEqual(self.codes(hat_plan()), set())
        arrangement_plan = music_plan.to_arrangement_plan(hat_plan(), TEMPLATE, self.ws / "o.flp", self.ws)
        self.assertEqual(arrangement_plan["channel_samples"],
                         [{"channel": 2, "expected_channel_name": "808 HiHat", "sample": "samples/hat.wav"}])
        solo = music_plan.to_arrangement_plan(hat_plan(), TEMPLATE, self.ws / "o.flp", self.ws, only_roles=["kick"])
        self.assertNotIn("channel_samples", solo)
        plain = hat_plan()
        del plain["parts"][1]["sample"]
        self.assertNotIn("channel_samples", music_plan.to_arrangement_plan(plain, TEMPLATE, self.ws / "o.flp", self.ws))

    def test_versions_and_roles(self):
        self.assertEqual(self.codes(hat_plan(version="1.0")), {"SAMPLE_NEEDS_1_1"})
        plan = hat_plan()
        plan["parts"][0]["sample"] = "samples/hat.wav"  # kick is a drum: allowed
        self.assertEqual(self.codes(plan), set())
        plan = hat_plan()
        plan["parts"].append({"role": "bass", "pattern_bars": 1, "sample": "samples/hat.wav",
                              "notes": [{"start_beats": 0.0, "length_beats": 1.0, "key": 45, "velocity": 100}]})
        plan["sections"].append({"role": "bass", "bar_start": 1, "bars": 1})
        self.assertEqual(self.codes(plan), {"SAMPLE_NEEDS_DRUM"})  # bass is a plugin generator

    def test_file_checks_need_the_root(self):
        self.assertEqual(self.codes(hat_plan("samples/none.wav")), {"SAMPLE_NOT_FOUND"})
        self.assertEqual(self.codes(hat_plan("samples/none.wav"), root=False), set())  # nothing to check against
        self.assertEqual(self.codes(hat_plan(str(self.tmp / "x.wav"))), {"SAMPLE_NOT_FOUND"})
        write_wav(self.tmp / "elsewhere" / "o.wav")
        self.assertEqual(self.codes(hat_plan(str(self.tmp / "elsewhere" / "o.wav"))), {"SAMPLE_OUTSIDE_ALLOWED_ROOTS"})
        for bad in ("", 5, None, ["a"]):
            self.assertIn(self.codes(hat_plan(bad)), ({"WRONG_TYPE"}, {"WRONG_TYPE", "SAMPLE_INVALID"}), repr(bad))

    def test_sample_is_per_role_in_1_2(self):
        plan = hat_plan(version="1.2", id="hat-a")
        plan["parts"].append({"role": "hat", "id": "hat-b", "pattern_bars": 1, "sample": "samples/hat2.wav",
                              "notes": [{"start_beats": 1.5, "length_beats": 0.25, "key": 60, "velocity": 90}]})
        plan["sections"] = [{"role": "kick", "bar_start": 1, "bars": 1}, {"part": "hat-a", "bar_start": 1, "bars": 1}]
        self.assertEqual(self.codes(plan), {"SAMPLE_CONFLICT"})
        plan["parts"][2]["sample"] = "samples/hat.wav"
        self.assertEqual(self.codes(plan), set())
        arrangement_plan = music_plan.to_arrangement_plan(plan, TEMPLATE, self.ws / "o.flp", self.ws)
        self.assertEqual(len(arrangement_plan["channel_samples"]), 1)  # one entry per role


@needs_template
@needs_m1
@unittest.skipIf(np is None, "numpy not installed")
class TestPipelineSamples(tp.PipelineCase):
    def setUp(self):
        super().setUp()
        self.factory = self.tmp / "factory"
        write_wav(self.factory / "Data" / "Patches" / "hat-soft.wav", frames=4000)
        patcher = mock.patch.dict(os.environ, {sample_paths.FACTORY_ENV: str(self.factory)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_run_record_lists_the_sample_with_its_sha256_and_stems_keep_it(self):
        self.plan["schema_version"] = "1.1"
        hat = next(p for p in self.plan["parts"] if p["role"] == "hat")
        hat["sample"] = "%FLStudioFactoryData%\\Data\\Patches\\hat-soft.wav"
        self.write_plan(self.plan)
        record = self.run_pipeline(tp.FakeRenderer(self.plan), stems=True)
        self.assertIn(record["status"], ("ok", "needs_attention"), record.get("validation"))
        [item] = record["samples"]
        self.assertEqual((item["role"], item["channel"]), ("hat", 2))
        self.assertEqual(item["sample"], "%FLStudioFactoryData%\\Data\\Patches\\hat-soft.wav")
        self.assertEqual(item["sample_before"], FACTORY_PREFIX + "Basic 808 HiHat.wav")
        self.assertEqual(item["sha256"], tp.file_hash(self.factory / "Data" / "Patches" / "hat-soft.wav"))
        self.assertEqual(item["frames"], 4000)
        self.assertEqual(Project.parse((self.out / "mix.flp").read_bytes()).channel_sample_path(2), item["sample"])
        stems = record["flp"]
        self.assertEqual(stems["stem-hat"]["samples"][0]["sha256"], item["sha256"])  # the stem keeps the swap
        self.assertEqual(stems["stem-kick"]["samples"], [])
        self.assertEqual(Project.parse((self.out / "stem-hat.flp").read_bytes()).channel_sample_path(2), item["sample"])
        self.assertEqual(Project.parse((self.out / "stem-kick.flp").read_bytes()).channel_sample_path(2),
                         FACTORY_PREFIX + "Basic 808 HiHat.wav")

    def test_missing_sample_rejects_the_run_before_any_render(self):
        self.plan["schema_version"] = "1.1"
        next(p for p in self.plan["parts"] if p["role"] == "hat")["sample"] = "projects/_prepared/not-there.wav"
        self.write_plan(self.plan)
        renderer = tp.FakeRenderer(self.plan)
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(renderer.calls, [])
        self.assertIn("SAMPLE_NOT_FOUND", {e["code"] for e in record["validation"]["errors"]})


@unittest.skipIf(np is None, "numpy/soundfile not installed")
class TestNormalize(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.root = self.tmp / "ws"
        self.root.mkdir()
        self.src = write_wav(self.tmp / "src" / "quiet.wav", frames=4410, amplitude=0.05)  # about -26 dBFS peak

    def call(self, request):
        stamp = lambda: __import__("datetime").datetime(2026, 11, 13, 9, 0, 0)  # noqa: E731
        return tools.audio_prepare(request, root=self.root, now=stamp, predicates=ALWAYS)

    def peak_db(self, path):
        data, _ = sf.read(str(path), dtype="float64", always_2d=True)
        return 20 * np.log10(np.abs(data).max())

    def test_helper_writes_a_peak_normalised_copy_without_touching_the_source(self):
        before = self.src.read_bytes()
        out = self.tmp / "out"
        result = audio_prep.normalize_copy(self.src, out, -1.0)
        self.assertEqual(self.src.read_bytes(), before)
        target = Path(result["path"])
        self.assertEqual(target, (out / "normalized.wav").resolve())
        self.assertAlmostEqual(self.peak_db(target), -1.0, delta=0.01)
        self.assertAlmostEqual(result["peak_after_dbfs"], -1.0, delta=0.01)
        self.assertGreater(result["gain_db"], 20)
        self.assertEqual((result["sample_rate"], result["channels"], result["frames"]), (44100, 2, 4410))
        self.assertEqual(result["subtype_before"], "PCM_16")
        self.assertEqual(result["subtype_after"], "PCM_24")  # 16-bit gain would requantise; stored as 24-bit
        self.assertEqual(sample_paths.wav_info(target)["frames"], 4410)
        with self.assertRaises(FileExistsError):  # never overwrites
            audio_prep.normalize_copy(self.src, out, -1.0)

    def test_other_targets_and_float_source(self):
        result = audio_prep.normalize_copy(self.src, self.tmp / "o3", -3.0)
        self.assertAlmostEqual(self.peak_db(result["path"]), -3.0, delta=0.01)
        flt = self.tmp / "src" / "f.wav"
        sf.write(str(flt), np.full((500, 1), 0.1), 48000, subtype="FLOAT")
        result = audio_prep.normalize_copy(flt, self.tmp / "o4", -6.0)
        self.assertEqual(result["subtype_after"], "FLOAT")
        self.assertAlmostEqual(self.peak_db(result["path"]), -6.0, delta=0.01)

    def test_refusals(self):
        silent = self.tmp / "src" / "silent.wav"
        sf.write(str(silent), np.zeros((100, 1)), 44100, subtype="PCM_16")
        with self.assertRaises(ValueError):
            audio_prep.normalize_copy(silent, self.tmp / "o5", -1.0)
        for bad in (0.5, -61, True, float("nan"), "x", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                audio_prep.normalize_copy(self.src, self.tmp / "o6", bad)
        notwav = self.tmp / "src" / "x.flac"
        sf.write(str(notwav), np.full((100, 1), 0.1), 44100, format="FLAC")
        with self.assertRaises(ValueError):
            audio_prep.normalize_copy(notwav, self.tmp / "o7", -1.0)
        long = self.tmp / "src" / "long.wav"
        sf.write(str(long), np.full((8000 * 121, 1), 0.1), 8000, subtype="PCM_16")
        with self.assertRaises(ValueError):
            audio_prep.normalize_copy(long, self.tmp / "o8", -1.0)
        self.assertFalse((self.tmp / "o6" / "normalized.wav").exists())

    def test_tool_action_default_folder_inside_the_workspace(self):
        result = self.call({"action": "normalize", "source": str(self.src)})
        self.assertTrue(result["ok"], result)
        path = Path(result["result"]["path"])
        self.assertTrue(path.is_relative_to(self.root / "projects" / "_prepared"))
        self.assertAlmostEqual(self.peak_db(path), -1.0, delta=0.01)
        again = self.call({"action": "normalize", "source": str(self.src), "peak_dbfs": -2.0})
        self.assertTrue(again["ok"], again)  # a fresh folder, never an overwrite
        self.assertNotEqual(again["result"]["path"], result["result"]["path"])
        json.dumps(result)

    def test_tool_action_refusals(self):
        self.assertEqual(self.call({"action": "normalize", "source": str(self.src), "peak_dbfs": 3})["code"],
                         "INVALID_ARGUMENT")
        self.assertEqual(self.call({"action": "normalize", "source": str(self.tmp / "nope.wav")})["code"],
                         "FILE_NOT_FOUND")
        self.assertEqual(self.call({"action": "normalize", "source": str(self.src),
                                    "output_dir": str(self.tmp / "outside")})["code"], "PATH_OUTSIDE_WORKSPACE")
        self.assertEqual(self.call({"action": "normalize", "source": str(self.src), "bogus": 1})["code"],
                         "INVALID_ARGUMENT")
        self.assertEqual(self.call({"action": "mangle", "source": str(self.src)})["code"], "UNKNOWN_ACTION")
        silent = self.tmp / "src" / "s.wav"
        sf.write(str(silent), np.zeros((100, 1)), 44100, subtype="PCM_16")
        self.assertEqual(self.call({"action": "normalize", "source": str(silent)})["code"], "AUDIO_PREPARE_REJECTED")

    def test_factory_token_source(self):
        factory = self.tmp / "factory"
        write_wav(factory / "Data" / "Patches" / "hat.wav", frames=1000, amplitude=0.1)
        with mock.patch.dict(os.environ, {sample_paths.FACTORY_ENV: str(factory)}):
            result = self.call({"action": "normalize", "source": "%FLStudioFactoryData%\\Data\\Patches\\hat.wav"})
            self.assertTrue(result["ok"], result)
            escape = self.call({"action": "normalize", "source": "%FLStudioFactoryData%\\..\\src\\quiet.wav"})
            self.assertEqual(escape["code"], "FILE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
