"""Tests for the sound bank: store, phrases, audition (fake renderer), batch sheet, seeding, tool, MusicPlan 1.4.

No FL, no real renderer, no MIDI. Tests that build FLPs copy the template into a temp workspace and are skipped
without it (``needs_template``)."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import asyncio
import importlib.util
import json
import shutil
import tempfile
import unittest
import wave
from datetime import datetime, timezone
from pathlib import Path

from fl_studio import server, tools
from fl_studio.bank import audition, phrases, store
from fl_studio.music import pipeline, plan as music_plan
from _paths import ROOT, TEMPLATE_FLP, needs_template

try:
    import numpy as np
    import soundfile  # noqa: F401
except ImportError:  # pragma: no cover
    np = None

NOW = lambda: datetime(2026, 11, 15, 9, 30, 0, tzinfo=timezone.utc)  # noqa: E731
ALL_OK = {"always": lambda: True, "fl_closed": lambda: True, "fl_running": lambda: False,
          "render_backend_importable": lambda: True}
FL_RUNS = ALL_OK | {"fl_closed": lambda: False}
RATE = 8000
BAR_S = 240 / 136.0
SAMPLE_SHA = "ab" * 32


def sample_source(path="samples/k.wav", sha=SAMPLE_SHA):
    return {"type": "sample", "path": path, "sha256": sha}


def donor_source(sha="cd" * 32, channel=14, name="Bass (BAS Dark SW)", flp="projects/donor/donor.flp"):
    return {"type": "donor", "flp": flp, "sha256": sha, "channel": channel, "channel_name": name, "plugin": "FLEX"}


def sample_entry(name="Kick A", role="kick", sha=SAMPLE_SHA, path="samples/k.wav"):
    return store.new_entry(name, "drum", [role], sample_source(path, sha), ["a caveat"])


class FakeAnalyser:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, 0

    def __call__(self, wav):
        self.calls += 1
        if self.fail:
            raise RuntimeError("analysis exploded")
        return {"loudness": {"lufs_integrated": -18.5, "true_peak_dbtp": -3.2, "rms_db": -22.0,
                             "sample_peak_db": -4.0, "crest_factor_db": 9.0, "loudness_range_lu": 1.0},
                "spectrum": {"spectral_centroid_hz": 1234.5, "sub_40hz_share": 0.01},
                "stereo": {"mid_side_ratio": 0.2, "correlation": 0.9}}


class FakeRenderer:
    """Writes a synthetic WAV for the plan that sits next to the FLP. Never starts FL."""

    def __init__(self, amplitude=0.3, fail_on=(), provenance=None):
        self.amplitude, self.fail_on, self.provenance = amplitude, set(fail_on), provenance or {}
        self.calls: list[Path] = []

    def __call__(self, flp_path, out_dir):
        self.calls.append(Path(flp_path))
        plan = json.loads((Path(out_dir) / "plan.json").read_text(encoding="utf-8"))
        failing = plan["title"].split()[-1] in self.fail_on
        bar = int(round(RATE * BAR_S))
        signal = np.zeros(bar * plan["bars"] + RATE // 10)
        signal[:bar * plan["bars"]] = self.amplitude * np.sin(2 * np.pi * 220 * np.arange(bar * plan["bars"]) / RATE)
        wav = Path(out_dir) / f"{Path(flp_path).stem}.wav"
        with wave.open(str(wav), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(np.round(signal * 32767).astype("<i2").tobytes())
        return {"wav": str(wav), "seconds": 0.1, "return_code": 1 if failing else 0, "job_id": "fake",
                "status": "completed", "application_exit_observed": True, "renderer_may_be_running": False,
                **self.provenance}


def write_wav(path: Path, frames=2000, rate=44100):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x10\x00\x20\x00" * frames)


class BankCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.path = store.default_path(self.root)

    def add(self, *entries):
        for entry in entries:
            store.add(self.path, entry)

    def entry(self, sound_id):
        return store.find(store.load(self.path), sound_id)


class TestStore(BankCase):
    def test_id_has_role_prefix_slug_and_six_hex_of_the_source_hash(self):
        entry = sample_entry("Kick A!", "kick", sha="0123456789abcdef" * 4)
        self.assertEqual(entry["id"], "kick-kick-a-012345")
        donor = store.new_entry("Bass X", "pitched", ["bass"], donor_source())
        self.assertRegex(donor["id"], r"^bass-bass-x-[0-9a-f]{6}$")
        self.assertEqual(donor["verdict"]["status"], "untested")
        self.assertEqual(donor["auditions"], [])

    def test_save_is_atomic_and_leaves_no_temp_files(self):
        self.add(sample_entry())
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["bank.json"])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["schema_version"], "1.0")

    def test_failed_write_keeps_the_old_file(self):
        self.add(sample_entry())
        before = self.path.read_bytes()
        with self.assertRaises(TypeError):
            store.save({"schema_version": "1.0", "sounds": [object()]}, self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["bank.json"])

    def test_duplicate_and_lost_entries_are_refused(self):
        entry = sample_entry()
        self.add(entry)
        with self.assertRaises(store.BankError) as caught:
            store.add(self.path, entry)
        self.assertEqual(caught.exception.code, "ALREADY_EXISTS")
        before = self.path.read_bytes()
        with self.assertRaises(store.BankError) as caught:
            store.update(self.path, lambda data: data["sounds"].clear())
        self.assertEqual(caught.exception.code, "ENTRY_LOST")
        self.assertEqual(self.path.read_bytes(), before)

    def test_bad_entries_and_files(self):
        for bad in ({}, dict(sample_entry(), kind="loop"), dict(sample_entry(), proposed_roles=[]),
                    dict(sample_entry(), source={"type": "sample"}), dict(sample_entry(), id="Bad Id")):
            with self.assertRaises(store.BankError):
                store.check_entry(bad)
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"schema_version": "9"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            store.load(self.path)

    def test_missing_file_is_an_empty_bank(self):
        self.assertEqual(store.load(self.path), {"schema_version": "1.0", "sounds": []})

    def test_verdict_needs_the_owner_and_his_words(self):
        entry = sample_entry()
        self.add(entry)
        sid = entry["id"]
        for kwargs, code in (({"decided_by": "model", "note": "x"}, "VERDICT_NEEDS_OWNER"),
                             ({"decided_by": None, "note": "x"}, "VERDICT_NEEDS_OWNER"),
                             ({"decided_by": "owner"}, "VERDICT_NEEDS_QUOTE"),
                             ({"decided_by": "owner", "note": "  ", "quote": ""}, "VERDICT_NEEDS_QUOTE")):
            with self.assertRaises(store.BankError) as caught:
                store.set_verdict(self.path, sid, "keep", **kwargs)
            self.assertEqual(caught.exception.code, code)
        with self.assertRaises(store.BankError) as caught:
            store.set_verdict(self.path, sid, "untested", decided_by="owner", note="x")
        self.assertEqual(caught.exception.code, "INVALID_STATUS")
        self.assertEqual(self.entry(sid)["verdict"]["status"], "untested")  # nothing changed

    def test_verdict_is_recorded_and_changes_go_to_history(self):
        entry = sample_entry()
        self.add(entry)
        sid = entry["id"]
        store.set_verdict(self.path, sid, "keep", decided_by="owner", roles=["kick"], quote="ten kick jest ok",
                          date="2026-11-15")
        first = self.entry(sid)
        self.assertEqual((first["verdict"]["status"], first["verdict"]["decided_by"], first["verdict"]["date"]),
                         ("keep", "owner", "2026-11-15"))
        self.assertEqual((first["verdict"]["quote"], first["verdict"]["roles"], first["history"]), ("ten kick jest ok", ["kick"], []))
        store.set_verdict(self.path, sid, "reject", decided_by="owner", note="za miękki", date="2026-11-16")
        second = self.entry(sid)
        self.assertEqual(second["verdict"]["status"], "reject")
        self.assertEqual([(h["status"], h["replaced_on"]) for h in second["history"]], [("keep", "2026-11-16")])

    def test_unknown_sound(self):
        with self.assertRaises(store.BankError) as caught:
            store.set_verdict(self.path, "nope", "keep", decided_by="owner", note="x")
        self.assertEqual(caught.exception.code, "UNKNOWN_SOUND")

    def test_filters_and_pick_order(self):
        kick_a, kick_b, kick_c = (sample_entry(f"K{i}", sha=f"{i}{i}" * 32) for i in "123")
        bass = store.new_entry("Bass", "pitched", ["bass"], donor_source())
        self.add(kick_a, kick_b, kick_c, bass)
        store.set_verdict(self.path, kick_b["id"], "maybe", decided_by="owner", note="może")
        store.set_verdict(self.path, kick_c["id"], "keep", decided_by="owner", note="tak")
        data = store.load(self.path)
        self.assertEqual(len(store.list_entries(data)), 4)
        self.assertEqual([e["name"] for e in store.list_entries(data, role="kick")], ["K1", "K2", "K3"])
        self.assertEqual([e["name"] for e in store.list_entries(data, kind="pitched")], ["Bass"])
        self.assertEqual([e["name"] for e in store.list_entries(data, status="maybe")], ["K2"])
        self.assertEqual([e["name"] for e in store.pick(data, "kick")], ["K3", "K2"])  # keep first, untested never
        self.assertEqual([e["name"] for e in store.pick(data, "kick", include_untested=True)], ["K3", "K2", "K1"])
        store.set_verdict(self.path, kick_c["id"], "reject", decided_by="owner", note="nie")
        self.assertEqual([e["name"] for e in store.pick(store.load(self.path), "kick")], ["K2"])  # rejected: never


class TestPhrases(unittest.TestCase):
    def template(self):
        return music_plan.load_template(pipeline.TEMPLATE_DIR / "rhythm-techno-v4.template.json")

    def test_every_phrase_is_on_the_tick_grid_and_inside_its_bars(self):
        template = self.template()
        for phrase in phrases.PHRASES.values():
            self.assertEqual(phrases.check(phrase, template["ppq"]), [], phrase["id"])
            self.assertIn(phrase["bars"], (2, 4))
            self.assertTrue(phrase["describes"].strip() and phrase["roles"] and phrase["notes"])

    def test_each_role_of_the_batch_has_a_phrase(self):
        for role in ("kick", "clap", "snare", "hat", "bass", "lead", "pluck", "pad", "stab"):
            self.assertIsNotNone(phrases.for_role(role), role)
        self.assertEqual(phrases.for_role("snare")["id"], phrases.for_role("clap")["id"])

    def test_drum_phrases_use_the_template_drum_key_and_validate_as_plans(self):
        template = self.template()
        for role, phrase in (("kick", phrases.for_role("kick")), ("clap", phrases.for_role("clap")),
                             ("hat", phrases.for_role("hat"))):
            self.assertEqual({n["key"] for n in phrase["notes"]}, {template["roles"][role]["key"]})
            plan = {"schema_version": "1.4", "title": "t", "template": template["id"], "bpm": template["bpm"],
                    "key": {"tonic": "A", "mode": "minor"}, "bars": 4,
                    "parts": [{"role": role, "pattern_bars": phrase["bars"], "notes": phrase["notes"]}],
                    "sections": [{"role": role, "bar_start": 1, "bars": 4}]}
            self.assertEqual(music_plan.validate(plan, template).errors, [], role)

    def test_pitched_phrase_ranges(self):
        template = self.template()
        low, high = music_plan.SOUND_DEFAULT_KEYS["key_min"], music_plan.SOUND_DEFAULT_KEYS["key_max"]
        for phrase in phrases.PHRASES.values():
            if phrase["kind"] == "pitched":
                keys = [n["key"] for n in phrase["notes"]]
                self.assertTrue(low <= min(keys) and max(keys) <= high, phrase["id"])
        keys = lambda pid: [n["key"] for n in phrases.get(pid)["notes"]]  # noqa: E731
        stabs, arp = template["roles"]["stabs"], template["roles"]["arp"]
        self.assertTrue(stabs["key_min"] <= min(keys("pad-stab-triad")) and max(keys("pad-stab-triad")) <= stabs["key_max"])
        self.assertTrue(arp["key_min"] <= min(keys("lead-pluck-motif")) and max(keys("lead-pluck-motif")) <= arp["key_max"])
        bass = keys("bass-a1-a2")  # A1-A2 (MIDI 33-45) lies below the template bass role (36..67): donors get their own range
        self.assertEqual((min(bass), max(bass)), (33, 45))

    def test_phrase_shapes(self):
        starts = lambda pid, key: [n["start_beats"] for n in phrases.get(pid)["notes"] if n["key"] == key]  # noqa: E731
        kick = phrases.get("kick-4x4-2bar")["notes"]
        self.assertEqual([n["start_beats"] for n in kick], [float(i) for i in range(8)])
        self.assertGreater(len({n["velocity"] for n in kick}), 1)
        clap = phrases.get("clap-snare-2-4")["notes"]
        self.assertEqual(sorted(n["velocity"] for n in clap)[0], 45)  # the ghost note
        self.assertEqual(len(clap), 5)
        hat = phrases.get("hat-8-16-open")["notes"]
        self.assertEqual(max(n["length_beats"] for n in hat), 0.5)  # the open-length note
        self.assertEqual(len([n for n in hat if n["start_beats"] < 4]), 8)
        bass = phrases.get("bass-a1-a2")["notes"]
        self.assertIn(3.0, [n["length_beats"] for n in bass])
        self.assertIn(0.25, [n["length_beats"] for n in bass])
        pad = phrases.get("pad-stab-triad")["notes"]
        self.assertEqual(len([n for n in pad if n["length_beats"] == 8.0]), 3)
        self.assertEqual(len({n["start_beats"] for n in pad if n["length_beats"] < 1}), 3)

    def test_check_finds_problems(self):
        bad = {"bars": 1, "kind": "drum", "notes": [
            {"start_beats": 0.3, "length_beats": 1.0, "key": 60, "velocity": 100},
            {"start_beats": 3.5, "length_beats": 1.0, "key": 61, "velocity": 100}]}
        self.assertEqual(len(phrases.check(bad)), 3)  # off grid, past the end, wrong drum key


class BankRunCase(BankCase):
    """A temp workspace with a copy of the template, a sample and a donor copy of the template."""

    def setUp(self):
        super().setUp()
        template = self.root / "projects" / "rhythm-techno-01" / TEMPLATE_FLP.name
        template.parent.mkdir(parents=True)
        shutil.copy(TEMPLATE_FLP, template)
        donor = self.root / "projects" / "donor" / "donor.flp"
        donor.parent.mkdir(parents=True)
        shutil.copy(TEMPLATE_FLP, donor)
        self.donor_sha = __import__("hashlib").sha256(donor.read_bytes()).hexdigest()
        write_wav(self.root / "samples" / "k.wav")
        write_wav(self.root / "samples" / "c.wav")
        self.analyser = FakeAnalyser()

    def kick(self, name="Kick A", sha=SAMPLE_SHA):
        entry = sample_entry(name, "kick", sha, "samples/k.wav")
        self.add(entry)
        return entry["id"]

    def clap(self, name="Clap A"):
        entry = sample_entry(name, "clap", "ef" * 32, "samples/c.wav")
        self.add(entry)
        return entry["id"]

    def donor(self, name="Bass X"):
        entry = store.new_entry(name, "pitched", ["bass"], donor_source(sha=self.donor_sha), ["donor caveat"])
        self.add(entry)
        return entry["id"]

    def run_one(self, sound_id, renderer=None, **kwargs):
        return audition.audition_sound(sound_id, root=self.root, renderer=renderer or FakeRenderer(),
                                       fl_running=lambda: False, analyser=self.analyser, ffmpeg=False, now=NOW, **kwargs)


@needs_template
@unittest.skipIf(np is None, "numpy/soundfile not installed")
class TestAudition(BankRunCase):
    def test_sample_audition_records_everything_and_plays_only_that_sound(self):
        sid = self.kick()
        renderer = FakeRenderer()
        result = self.run_one(sid, renderer)
        self.assertTrue(result["ok"], result)
        self.assertEqual([c.name for c in renderer.calls], ["mix.flp"])  # one render, no stems
        record = self.entry(sid)["auditions"][0]
        self.assertEqual((record["status"], record["phrase"], record["tempo_bpm"], record["level_normalised"]),
                         ("ok", "kick-4x4-2bar", 136.0, True))
        self.assertEqual(record["date"], "2026-11-15")
        self.assertTrue(record["run_dir"].startswith("projects/_bank/runs/"))
        preview = self.root / record["preview"]
        self.assertTrue(preview.is_file())
        self.assertEqual(preview.parent, self.root / "projects" / "_bank" / "previews")
        self.assertRegex(preview.name, r"^01-kick-kick-kick-a-")
        self.assertEqual(len(record["wav_sha256"]), 64)
        self.assertEqual(record["measurements"]["lufs_integrated"], -18.5)
        self.assertEqual(record["measurements"]["spectral_centroid_hz"], 1234.5)
        self.assertEqual(record["measurements"]["sub_share"], 0.01)
        self.assertEqual(record["measurements"]["stereo_width"], 0.2)
        run = json.loads((self.root / record["run_dir"] / "run.json").read_text(encoding="utf-8"))
        self.assertEqual([s["id"] for s in run["sounds"]], [sid])  # the run record lists the resolved sound
        self.assertEqual([s["role"] for s in run["samples"]], ["kick"])
        plan = json.loads((self.root / record["run_dir"] / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual((plan["schema_version"], plan["template"], len(plan["parts"])), ("1.4", "rhythm-techno-v4", 1))
        self.assertEqual(plan["parts"][0]["sound"], sid)
        self.assertEqual(self.entry(sid)["verdict"]["status"], "untested")  # an audition never sets a verdict

    def test_donor_audition_uses_an_instrument(self):
        sid = self.donor()
        result = self.run_one(sid)
        self.assertTrue(result["ok"], result)
        record = self.entry(sid)["auditions"][0]
        self.assertEqual(record["phrase"], "bass-a1-a2")
        run = json.loads((self.root / record["run_dir"] / "run.json").read_text(encoding="utf-8"))
        self.assertEqual([i["role"] for i in run["instruments"]], ["sound"])
        self.assertEqual(run["instruments"][0]["donor_channel"], 14)
        self.assertEqual(run["sounds"][0]["used_as"], "instrument")
        self.assertIn("Master", record["route"])

    def test_snare_falls_back_to_the_clap_role(self):
        entry = sample_entry("Snare A", "snare", "12" * 32, "samples/c.wav")
        self.add(entry)
        record = self.run_one(entry["id"])["audition"]
        self.assertEqual(record["status"], "ok")
        self.assertIn("clap", record["route"])
        self.assertIn("no snare sampler", record["route"])
        self.assertEqual(record["phrase"], "clap-snare-2-4")

    def test_analysis_failure_is_recorded_and_the_audition_still_works(self):
        sid = self.kick()
        self.analyser = FakeAnalyser(fail=True)
        record = self.run_one(sid)["audition"]
        self.assertEqual(record["status"], "ok")
        self.assertIn("analysis_error", record)
        self.assertIn("rms_db", record["measurements"])  # our own level reading is still there
        self.assertNotIn("lufs_integrated", record["measurements"])

    def test_failed_render_is_recorded_and_not_retried(self):
        sid = self.kick()
        renderer = FakeRenderer(fail_on={sid})
        result = self.run_one(sid, renderer)
        self.assertFalse(result["ok"])
        self.assertEqual(len(renderer.calls), 1)
        record = self.entry(sid)["auditions"][0]
        self.assertEqual((record["status"], record["error_code"], record["preview"]), ("failed", "RENDER_ERROR", None))
        self.assertEqual(self.entry(sid)["verdict"]["status"], "untested")

    def test_refused_while_fl_runs_and_for_unknown_sounds(self):
        sid = self.kick()
        renderer = FakeRenderer()
        with self.assertRaises(store.BankError) as caught:
            audition.audition_sound(sid, root=self.root, renderer=renderer, fl_running=lambda: True,
                                    analyser=self.analyser, ffmpeg=False)
        self.assertEqual(caught.exception.code, "FL_RUNNING")
        with self.assertRaises(store.BankError) as caught:
            audition.audition_sound("nope", root=self.root, renderer=renderer, fl_running=lambda: False)
        self.assertEqual(caught.exception.code, "UNKNOWN_SOUND")
        self.assertEqual(renderer.calls, [])
        self.assertFalse((self.root / "projects" / "_bank").exists())
        self.assertEqual(self.entry(sid)["auditions"], [])

    def test_previews_are_level_matched(self):
        quiet, loud = self.kick("Quiet", "aa" * 32), self.kick("Loud", "bb" * 32)
        self.run_one(quiet, FakeRenderer(amplitude=0.02), number=1)
        self.run_one(loud, FakeRenderer(amplitude=0.6), number=2)
        import soundfile as sf
        levels = []
        for sid in (quiet, loud):
            record = self.entry(sid)["auditions"][0]
            data, _ = sf.read(str(self.root / record["run_dir"] / "preview.wav"))
            levels.append(20 * np.log10(np.sqrt(np.mean(np.square(data)))))
            self.assertLessEqual(20 * np.log10(np.abs(data).max()), audition.PREVIEW_PEAK_CEILING_DB + 0.01)
        self.assertAlmostEqual(levels[0], levels[1], delta=0.1)
        self.assertAlmostEqual(levels[0], audition.PREVIEW_TARGET_RMS_DB, delta=0.1)

    def test_preview_is_mp3_when_ffmpeg_is_present_else_wav(self):
        sid = self.kick("Mp3")
        exe = audition.find_ffmpeg()
        result = audition.audition_sound(sid, root=self.root, renderer=FakeRenderer(), fl_running=lambda: False,
                                         analyser=self.analyser, ffmpeg=exe or False, now=NOW)
        record = result["audition"]
        self.assertTrue(record["preview"].endswith(".mp3" if exe else ".wav"), record)
        self.assertEqual(("preview_note" in record), exe is None)


@unittest.skipIf(np is None, "numpy/soundfile not installed")
class TestRmsNormalise(BankCase):
    def write(self, name, signal):
        import soundfile as sf
        path = self.root / name
        sf.write(str(path), signal, 8000, subtype="PCM_16")
        return path

    def test_quiet_is_raised_to_the_target(self):
        source = self.write("q.wav", 0.01 * np.sin(np.arange(8000) / 5))
        info = audition.rms_normalise(source, self.root / "out.wav")
        self.assertGreater(info["gain_db"], 0)
        self.assertFalse(info["peak_limited"])

    def test_peaky_signal_is_limited_by_the_ceiling(self):
        signal = np.zeros(8000)
        signal[100] = 0.9  # a click: its RMS is tiny, matching RMS would clip
        info = audition.rms_normalise(self.write("p.wav", signal), self.root / "out.wav")
        self.assertTrue(info["peak_limited"])
        import soundfile as sf
        self.assertLessEqual(float(np.abs(sf.read(str(self.root / "out.wav"))[0]).max()), 10 ** (-1 / 20) + 1e-3)

    def test_silence_and_existing_target_are_refused(self):
        with self.assertRaises(ValueError):
            audition.rms_normalise(self.write("s.wav", np.zeros(800)), self.root / "o.wav")
        (self.root / "o2.wav").write_bytes(b"x")
        with self.assertRaises(FileExistsError):
            audition.rms_normalise(self.write("t.wav", 0.1 * np.ones(80)), self.root / "o2.wav")


@needs_template
@unittest.skipIf(np is None, "numpy/soundfile not installed")
class TestBatch(BankRunCase):
    def batch(self, ids, renderer=None, **kwargs):
        return audition.audition_batch(ids, root=self.root, renderer=renderer or FakeRenderer(),
                                       fl_running=lambda: False, analyser=self.analyser, ffmpeg=False, now=NOW, **kwargs)

    def test_sheet_and_group_files(self):
        k1, k2 = self.kick("Kick A", "aa" * 32), self.kick("Kick B", "bb" * 32)
        c1 = self.clap()
        result = self.batch([k1, c1, k2])
        self.assertTrue(result["ok"], result)
        self.assertEqual([r["nr"] for r in result["results"]], [1, 2, 3])
        sheet = (self.root / result["sheet"]).read_text(encoding="utf-8")
        self.assertEqual(result["sheet"], "projects/_bank/LISTEN-2026-11-15.md")
        self.assertIn("| nr | proponowana rola | nazwa | źródło | plik podglądu | uwagi |", sheet)
        rows = [line for line in sheet.splitlines() if line.startswith("| ") and line[2].isdigit()]
        self.assertEqual([row.split("|")[1].strip() for row in rows], ["1", "2", "3"])
        self.assertEqual([row.split("|")[2].strip() for row in rows], ["kick", "clap", "kick"])
        self.assertIn("próbka: k.wav", sheet)
        self.assertNotIn(str(self.root), sheet)  # no private paths
        self.assertIn("a caveat", sheet)
        self.assertIn("trasa:", sheet)
        groups = {g["role"]: g for g in result["groups"]}
        self.assertEqual(set(groups), {"kick", "clap"})
        self.assertEqual([o["nr"] for o in groups["kick"]["order"]], [1, 3])  # numbered order inside the role group
        import soundfile as sf
        group = self.root / groups["kick"]["file"]
        self.assertEqual(group.name, "GROUP-kick-2026-11-15.wav")
        data, rate = sf.read(str(group))
        first = sf.info(str(self.root / self.entry(k1)["auditions"][0]["run_dir"] / "preview.wav"))
        second = sf.info(str(self.root / self.entry(k2)["auditions"][0]["run_dir"] / "preview.wav"))
        self.assertEqual(len(data), first.frames + int(round(0.7 * rate)) + second.frames)
        self.assertEqual(groups["kick"]["order"][0]["start_s"], 0.0)
        self.assertAlmostEqual(groups["kick"]["order"][1]["start_s"], first.frames / rate + 0.7, places=2)
        self.assertIn("kick nr 3: od 0:", sheet)

    def test_failed_sound_is_recorded_and_the_batch_continues(self):
        k1, k2 = self.kick("Kick A", "aa" * 32), self.kick("Kick B", "bb" * 32)
        renderer = FakeRenderer(fail_on={k1})
        result = self.batch([k1, k2], renderer)
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed"], [k1])
        self.assertEqual(len(renderer.calls), 2)  # one render each, the failed one is not retried
        self.assertEqual(self.entry(k1)["auditions"][0]["status"], "failed")
        self.assertEqual(self.entry(k2)["auditions"][0]["status"], "ok")
        sheet = (self.root / result["sheet"]).read_text(encoding="utf-8")
        self.assertIn("RENDER NIEUDANY", sheet)
        self.assertEqual([o["nr"] for o in result["groups"][0]["order"]], [2])

    def test_unknown_renderer_state_stops_the_batch(self):
        k1, k2 = self.kick("Kick A", "aa" * 32), self.kick("Kick B", "bb" * 32)
        renderer = FakeRenderer(provenance={"renderer_may_be_running": True})
        result = self.batch([k1, k2], renderer)
        self.assertEqual(len(renderer.calls), 1)
        self.assertEqual(result["rendered"], 1)
        self.assertIn("unknown", result["stopped"])
        self.assertFalse(result["ok"])

    def test_refusals_render_nothing(self):
        k1 = self.kick()
        renderer = FakeRenderer()
        for kwargs, code in (({"fl_running": lambda: True}, "FL_RUNNING"),):
            with self.assertRaises(store.BankError) as caught:
                audition.audition_batch([k1], root=self.root, renderer=renderer, analyser=self.analyser, **kwargs)
            self.assertEqual(caught.exception.code, code)
        for ids, code in ((["nope"], "UNKNOWN_SOUND"), ([k1, k1], "DUPLICATE_ID")):
            with self.assertRaises(store.BankError) as caught:
                self.batch(ids, renderer)
            self.assertEqual(caught.exception.code, code)
        self.assertEqual(renderer.calls, [])


@unittest.skipUnless((ROOT / "scripts" / "bank_seed.py").is_file(),
                     "needs scripts/bank_seed.py (seeds the bank from the owner's projects; not in the public release)")
class TestSeed(BankCase):
    def seed_module(self):
        spec = importlib.util.spec_from_file_location("bank_seed", ROOT / "scripts" / "bank_seed.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def scan(self, flp, root):
        return {"sha256": "1234567890" * 6 + "1234", "donors": [
            {"index": 3, "name": "Pluck One", "type": "plugin", "plugin": "FLEX", "usable": True, "problems": [],
             "duplicate_name": False},
            {"index": 4, "name": "Broken", "type": "plugin", "plugin": "FLEX", "usable": False,
             "problems": ["CLONE_REFUSED: no"], "duplicate_name": False},
            {"index": 5, "name": "Twin", "type": "plugin", "plugin": "FLEX", "usable": True, "problems": [],
             "duplicate_name": True}]}

    def test_seed_verifies_sources_and_skips_with_reasons(self):
        seed = self.seed_module()
        write_wav(self.root / "samples" / "ok.wav")
        vorbis = bytearray((self.root / "samples" / "ok.wav").read_bytes())
        vorbis[20:22] = (0x674F).to_bytes(2, "little")  # FL's Ogg-Vorbis-in-WAV format tag
        (self.root / "samples" / "vorbis.wav").write_bytes(bytes(vorbis))
        (self.root / "projects").mkdir()
        (self.root / "projects" / "d.flp").write_bytes(b"x")
        batch = [
            seed._sample(1, "kick", "Good Kick", "samples/ok.wav", "why"),
            seed._sample(2, "snare", "Gone Snare", "samples/missing.wav", "why"),
            seed._sample(10, "hat", "Vorbis Hat", "samples/vorbis.wav", "why"),
            seed._donor(3, ["pluck"], "Pluck", "projects/d.flp", 3, "Pluck One", "why", "1234567890"),
            seed._donor(4, ["pluck"], "Wrong name", "projects/d.flp", 3, "Other", "why"),
            seed._donor(5, ["pluck"], "Old sha", "projects/d.flp", 3, "Pluck One", "why", "ffffffffff"),
            seed._donor(6, ["pluck"], "Broken", "projects/d.flp", 4, "Broken", "why"),
            seed._donor(7, ["pluck"], "Twin", "projects/d.flp", 5, "Twin", "why"),
            seed._donor(8, ["pluck"], "No file", "projects/none.flp", 3, "Pluck One", "why"),
            seed._donor(9, ["pluck"], "No channel", "projects/d.flp", 9, "Pluck One", "why"),
        ]
        result = seed.seed(self.root, batch, scan=self.scan)
        self.assertEqual(len(result["added"]), 2)
        self.assertEqual(sorted(number for number, _, _ in result["skipped"]), [2, 4, 5, 6, 7, 8, 9, 10])
        reasons = " ".join(reason for _, _, reason in result["skipped"])
        for text in ("SAMPLE_NOT_FOUND", "expected 'Other'", "changed since the inventory", "not usable",
                     "not unique", "not found", "no generator channel", "only PCM/float WAV"):
            self.assertIn(text, reasons)
        data = store.load(self.path)
        self.assertEqual({e["verdict"]["status"] for e in data["sounds"]}, {"untested"})
        kick = next(e for e in data["sounds"] if e["name"] == "Good Kick")
        self.assertEqual(kick["source"]["type"], "sample")
        self.assertEqual(len(kick["source"]["sha256"]), 64)
        self.assertIn("auditioned through the template channel of role kick and its mixer insert", kick["caveats"])
        donor = next(e for e in data["sounds"] if e["name"] == "Pluck")
        self.assertEqual((donor["source"]["channel"], donor["source"]["plugin"]), (3, "FLEX"))
        self.assertTrue(any("insert effects" in c for c in donor["caveats"]))
        again = seed.seed(self.root, batch, scan=self.scan)  # a second run changes nothing
        self.assertEqual((len(again["added"]), len(again["already_in_bank"])), (0, 2))

    def test_the_batch_is_the_24_sounds_of_the_inventory(self):
        seed = self.seed_module()
        self.assertEqual([item["number"] for item in seed.BATCH], list(range(1, 25)))
        self.assertEqual(sum(item["type"] == "sample" for item in seed.BATCH), 12)
        entries, skipped = seed.build_entries(seed.BATCH, ROOT / "no-such-root", scan=self.scan)
        self.assertGreaterEqual(len(skipped), 13)  # 12 donors and the workspace sample do not verify in an empty workspace
        self.assertEqual(len(entries) + len(skipped), 24)
        snare = next(item for item in seed.BATCH if item["roles"] == ["snare"])
        self.assertEqual(snare["type"], "sample")


@needs_template
class TestTool(BankRunCase):
    def call(self, request, **kwargs):
        return tools.sound_bank(request, root=self.root, predicates=kwargs.pop("predicates", ALL_OK), **kwargs)

    def fill(self):
        a, b = sample_entry("A", "kick", "aa" * 32), sample_entry("B", "kick", "bb" * 32)
        bass = store.new_entry("Bass", "pitched", ["bass"], donor_source())
        self.add(a, b, bass)
        return a["id"], b["id"], bass["id"]

    def test_list_get_pick(self):
        a, b, bass = self.fill()
        listed = self.call({"action": "list"})
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["result"]["count"], 3)
        row = listed["result"]["sounds"][0]
        self.assertEqual(set(row), {"id", "name", "kind", "roles", "source", "status", "auditions", "preview"})
        self.assertEqual([r["id"] for r in self.call({"action": "list", "kind": "pitched"})["result"]["sounds"]], [bass])
        self.assertEqual(self.call({"action": "list", "role": "kick", "limit": 1})["result"]["count"], 2)
        self.assertEqual(len(self.call({"action": "list", "role": "kick", "limit": 1})["result"]["sounds"]), 1)
        self.assertEqual(self.call({"action": "get", "id": a})["result"]["entry"]["name"], "A")
        self.assertEqual(self.call({"action": "get", "id": "nope"})["code"], "UNKNOWN_SOUND")
        self.assertEqual(self.call({"action": "pick", "role": "kick"})["result"]["count"], 0)  # untested: never
        self.assertEqual(self.call({"action": "pick", "role": "kick", "include_untested": True})["result"]["count"], 2)

    def test_verdict_needs_the_owner(self):
        a, b, _ = self.fill()
        refused = [
            {"action": "verdict", "id": a, "status": "keep", "note": "x"},  # decided_by missing
            {"action": "verdict", "id": a, "status": "keep", "decided_by": "claude", "note": "x"},
            {"action": "verdict", "id": a, "status": "untested", "decided_by": "owner", "note": "x"},
            {"action": "verdict", "id": a, "status": "keep", "decided_by": "owner"},  # no words
        ]
        for request in refused:
            self.assertFalse(self.call(request)["ok"], request)
        self.assertEqual(self.entry(a)["verdict"]["status"], "untested")
        done = self.call({"action": "verdict", "id": a, "status": "keep", "decided_by": "owner", "roles": ["kick"],
                          "quote": "ten zostaje"})
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["result"]["verdict"]["status"], "keep")
        self.call({"action": "verdict", "id": b, "status": "maybe", "decided_by": "owner", "note": "może"})
        self.assertEqual([r["id"] for r in self.call({"action": "pick", "role": "kick"})["result"]["sounds"]], [a, b])
        self.assertEqual(self.call({"action": "list", "status": "keep"})["result"]["count"], 1)

    def test_bad_requests(self):
        self.assertEqual(self.call({"action": "nope"})["code"], "UNKNOWN_ACTION")
        self.assertEqual(self.call([])["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call({"action": "list", "colour": "red"})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call({"action": "list", "kind": "loop"})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call({"action": "list", "max_chars": 3})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call({"action": "audition"})["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call({"action": "audition", "ids": []})["code"], "INVALID_ARGUMENT")

    def test_long_lists_are_cut_visibly(self):
        for i in range(120):
            self.add(sample_entry(f"Sound number {i}", "kick", f"{i:02x}" * 32))
        reply = self.call({"action": "list", "max_chars": 2000})
        self.assertTrue(reply["truncated"])
        self.assertLessEqual(len(json.dumps(reply)), 2600)

    def test_audition_needs_fl_closed_and_the_render_backend(self):
        a, _, _ = self.fill()
        renderer = FakeRenderer()
        refused = self.call({"action": "audition", "ids": [a]}, predicates=FL_RUNS, renderer=renderer)
        self.assertEqual((refused["code"], refused["unmet"]), ("NO_ROUTE", ["fl_closed"]))
        refused = self.call({"action": "audition", "ids": [a]}, predicates=ALL_OK | {"render_backend_importable": lambda: False})
        self.assertEqual(refused["unmet"], ["render_backend_importable"])
        self.assertEqual(renderer.calls, [])
        # the route allows it but the process check still refuses (same predicate as music.run)
        reply = self.call({"action": "audition", "ids": [a]}, renderer=renderer, fl_running=lambda: True)
        self.assertEqual(reply["code"], "FL_RUNNING")
        self.assertEqual(self.call({"action": "audition", "ids": ["nope"]}, renderer=renderer,
                                   fl_running=lambda: False)["code"], "UNKNOWN_SOUND")

    @needs_template
    @unittest.skipIf(np is None, "numpy/soundfile not installed")
    def test_audition_through_the_tool(self):
        entry = sample_entry("Tool Kick", "kick", "77" * 32, "samples/k.wav")
        self.add(entry)
        reply = self.call({"action": "audition", "ids": [entry["id"]]}, renderer=FakeRenderer(),
                          fl_running=lambda: False, analyser=self.analyser, ffmpeg=False, now=NOW)
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["result"]["results"][0]["ok"], True)
        self.assertEqual(self.call({"action": "list"})["result"]["sounds"][0]["auditions"], 1)

    def test_registry_and_server(self):
        from fl_studio import registry
        ops = {op.name: op for op in registry.operations() if op.tool == "sound_bank"}
        self.assertEqual(set(ops), {"bank.list", "bank.get", "bank.audition", "bank.verdict", "bank.pick"})
        audition_route = ops["bank.audition"].routes[0]
        self.assertEqual((audition_route.evidence, audition_route.requires),
                         ("native_test", ("fl_closed", "render_backend_importable")))  # exercised for real 15.11 (file tool)
        self.assertTrue(all(op.routes[0].evidence == "native_test" for op in ops.values()))
        listed = {t.name: t for t in asyncio.run(server.build_server().list_tools())}
        description = listed["sound_bank"].description
        self.assertIn("owner", description)
        self.assertIn("decided_by", description)
        self.assertEqual(listed["sound_bank"].input_schema["required"], ["request"])
        self.assertIn("owner", server.INSTRUCTIONS)


@needs_template
class TestMusicPlan14(BankRunCase):
    def template(self):
        return music_plan.load_template(pipeline.TEMPLATE_DIR / "rhythm-techno-v4.template.json")

    def plan(self, **parts):
        notes = [{"start_beats": 0.0, "length_beats": 0.5, "key": 60, "velocity": 100}]
        part = {"role": "kick", "pattern_bars": 1, "notes": notes, **parts}
        return {"schema_version": "1.4", "title": "t", "template": "rhythm-techno-v4", "bpm": 136.0,
                "key": {"tonic": "A", "mode": "minor"}, "bars": 1, "parts": [part],
                "sections": [{"role": "kick", "bar_start": 1, "bars": 1}]}

    def codes(self, result):
        return sorted(e["code"] for e in result.errors), sorted(w["code"] for w in result.warnings)

    def test_sample_sound_resolves_and_warns_until_the_owner_keeps_it(self):
        sid = self.kick()
        result = music_plan.validate(self.plan(sound=sid), self.template(), self.root)
        self.assertEqual(self.codes(result), ([], ["SOUND_NOT_KEPT"]))
        resolved, sounds, _ = music_plan.resolve_sounds(self.plan(sound=sid), self.root)
        self.assertEqual(resolved["parts"][0]["sample"], "samples/k.wav")
        self.assertNotIn("sound", resolved["parts"][0])
        self.assertEqual([(s["id"], s["used_as"], s["verdict"]) for s in sounds], [(sid, "part", "untested")])
        store.set_verdict(self.path, sid, "keep", decided_by="owner", note="tak")
        result = music_plan.validate(self.plan(sound=sid), self.template(), self.root)
        self.assertEqual(self.codes(result), ([], []))
        store.set_verdict(self.path, sid, "reject", decided_by="owner", note="nie")
        self.assertEqual(self.codes(music_plan.validate(self.plan(sound=sid), self.template(), self.root))[1],
                         ["SOUND_NOT_KEPT"])

    def test_errors(self):
        sid = self.kick()
        template = self.template()
        self.assertEqual(self.codes(music_plan.validate(self.plan(sound="nope"), template, self.root))[0], ["SOUND_UNKNOWN"])
        old = self.plan(sound=sid)
        old["schema_version"] = "1.3"
        self.assertEqual(self.codes(music_plan.validate(old, template, self.root))[0], ["SOUND_NEEDS_1_4"])
        self.assertEqual(self.codes(music_plan.validate(self.plan(sound=sid, sample="samples/c.wav"), template, self.root))[0],
                         ["SOUND_AND_SAMPLE"])
        self.assertEqual(self.codes(music_plan.validate(self.plan(sound=sid), template))[0], ["SOUND_NEEDS_WORKSPACE"])
        self.assertEqual(self.codes(music_plan.validate(self.plan(sound=5), template, self.root))[0], ["WRONG_TYPE"])
        donor = self.donor()
        self.assertEqual(self.codes(music_plan.validate(self.plan(sound=donor), template, self.root))[0], ["SOUND_NOT_SAMPLE"])
        plan = self.plan()
        plan["instruments"] = [{"role": "sound", "sound": sid}]
        self.assertEqual(self.codes(music_plan.validate(plan, template, self.root))[0], ["SOUND_NOT_DONOR"])
        self.path.write_text("not json", encoding="utf-8")
        self.assertEqual(self.codes(music_plan.validate(self.plan(sound=sid), template, self.root))[0],
                         ["SOUND_BANK_UNREADABLE"])

    def test_old_plans_are_untouched(self):
        plan = self.plan()
        plan["schema_version"] = "1.3"
        self.assertEqual(self.codes(music_plan.validate(plan, self.template(), self.root)), ([], []))
        plan["schema_version"] = "1.6"
        self.assertEqual(self.codes(music_plan.validate(plan, self.template(), self.root))[0], ["UNSUPPORTED_VERSION"])
        unresolved, sounds, result = music_plan.resolve_sounds(plan, self.root)
        self.assertIs(unresolved, plan)
        self.assertEqual((sounds, result.errors), ([], []))

    @needs_template
    def test_instrument_sound_resolves_and_converts(self):
        donor = self.donor()
        plan = {"schema_version": "1.4", "title": "t", "template": "rhythm-techno-v4", "bpm": 136.0,
                "key": {"tonic": "A", "mode": "minor"}, "bars": 1,
                "instruments": [{"role": "sound", "sound": donor, "key_min": 30, "key_max": 70}],
                "parts": [{"role": "sound", "pattern_bars": 1,
                           "notes": [{"start_beats": 0.0, "length_beats": 0.5, "key": 33, "velocity": 100}]}],
                "sections": [{"role": "sound", "bar_start": 1, "bars": 1}]}
        template = self.template()
        result = music_plan.validate(plan, template, self.root)
        self.assertEqual(self.codes(result), ([], ["SOUND_NOT_KEPT"]))
        arrangement = music_plan.to_arrangement_plan(plan, template, self.root / "out.flp", self.root)
        self.assertEqual(arrangement["donor_channels"][0]["donor_channel"], 14)
        self.assertEqual(arrangement["donor_channels"][0]["donor_sha256"], self.donor_sha)
        resolved = music_plan.resolve_sounds(plan, self.root)[0]
        self.assertEqual((resolved["instruments"][0]["kind"], resolved["instruments"][0]["key_min"]), ("pitched", 30))
        sample_part = self.plan(sound=self.kick())
        arrangement = music_plan.to_arrangement_plan(sample_part, template, self.root / "out2.flp", self.root)
        self.assertEqual(arrangement["channel_samples"][0]["sample"], "samples/k.wav")
        self.assertEqual(arrangement["channel_samples"][0]["expected_channel_name"], "Kick STCU091")


if __name__ == "__main__":
    unittest.main()
