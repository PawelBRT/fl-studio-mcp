"""Tests for fl_studio.music.template_scan, the user-template lookup and the flp scan/save_template actions.

Synthetic FLPs are written into a temp workspace (no FL, no renderer). The one test against the real
template is guarded by ``needs_template``.
"""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _paths import ROOT, TEMPLATE_FLP, needs_template
from fl_studio import file_tools
from fl_studio.flp import build as flp_build
from fl_studio.flp.format import PATTERN_BASE, MAX_TRACK, Note, PlaylistItem, Project
from fl_studio.music import pipeline, plan as music_plan, template_scan

VERSION = "26.1.7.5653"


def _utf16(text: str) -> bytes:
    return (text + "\x00").encode("utf-16-le")


def channel_block(index, kind, name, sample=None, insert=1, plugin=None):
    out = [(64, struct.pack("<H", index)), (21, bytes([kind]))]
    if plugin is not None:
        out.append((201, _utf16(plugin)))
    out += [(203, _utf16(name)), (219, struct.pack("<6I", 6400, 10000, 0, 256, 0, 0)), (104, struct.pack("<H", insert))]
    if sample is not None:
        out.append((196, _utf16(sample)))
    return out + [(170, b"\x01\x02\x03\x04"), (51, b"\x00")]


def synthetic_flp(path: Path, channels, patterns, clips=((1, 1),), tracks=8, tempo=136.0, inserts=("", "Drums", "Bus"),
                  disabled_tracks=(), double_label_tracks=()) -> Path:
    """channels: dicts (index, type, name, sample, insert, plugin). patterns: number -> list of blocks, each a list of
    (channel, key). clips: (pattern, track) pairs of the playlist. Returns the written path."""
    events = [(199, (VERSION + "\x00").encode("ascii")), (156, struct.pack("<I", int(tempo * 1000)))]
    for number, blocks in sorted(patterns.items()):
        events.append((65, struct.pack("<H", number)))
        for block in blocks:
            events.append((224, b"".join(Note(i * 24, 12, key, ch).encode() for i, (ch, key) in enumerate(block))))
    for spec in channels:
        events += channel_block(spec["index"], spec["type"], spec["name"], spec.get("sample"), spec.get("insert", 1),
                                spec.get("plugin"))
    template = bytes(88)
    items = [PlaylistItem(i * 384, 384, track - 1, pattern=pattern, counter=i + 1, template=template).encode()
             for i, (pattern, track) in enumerate(clips)]
    events.append((233, b"".join(items)))
    for track in range(1, tracks + 1):
        record = bytearray(32)
        struct.pack_into("<I", record, 0, track)
        record[12] = 0 if track in disabled_tracks else 1
        events += [(238, bytes(record)), (239, _utf16(f"Track {track}" if track != 1 else "Drums"))]
        if track in double_label_tracks:
            events.append((239, _utf16("second label")))
    mixer = bytearray()
    for insert in range(1, len(inserts) + 1):
        mixer += struct.pack("<IBBHI", 0, 0xC0, 0x1F, 0x7000 + insert * 64, 12800)
    events.append((225, bytes(mixer)))
    for name in ("",) + tuple(inserts):  # master, then one block per insert; the name event precedes the header
        if name:
            events.append((204, _utf16(name)))
        events.append((236, b"\x00" * 8))
    project = Project(fmt=0, channels=len(channels), ppq=96, events=events)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(project.serialize())
    return path


def basic_channels(sample):
    return [
        {"index": 0, "type": 0, "name": "Kick One", "sample": str(sample), "insert": 1},
        {"index": 1, "type": 0, "name": "Clap One", "sample": str(sample), "insert": 2},
        {"index": 2, "type": 2, "name": "Sub Bass", "plugin": "FLEX", "insert": 3},
        {"index": 3, "type": 2, "name": "Mystery Synth", "plugin": "FLEX", "insert": 0},
    ]


class Workspace(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.sample = self.root / "samples" / "hit.wav"
        self.sample.parent.mkdir()
        self.sample.write_bytes(b"RIFF")

    def make(self, name="song.flp", **kw):
        channels = kw.pop("channels", basic_channels(self.sample))
        patterns = kw.pop("patterns", {1: [[(0, 60)]], 2: [[(1, 60)]], 3: [[(2, 36)]], 4: [[(3, 60), (2, 40)]]})
        return synthetic_flp(self.root / "projects" / name, channels, patterns, **kw)


class TestClassify(unittest.TestCase):
    def test_families(self):
        cases = {"Kick STCU091": "kick", "808 Clap": "clap", "Bass Drum": "kick", "Hi-Hat": "hat", "808 HiHat": "hat",
                 "OpenHat": "hat", "BAS Dark SW": "bass", "Sub Bass": "bass", "Rimshot": "perc", "Super Lead": "lead",
                 "Warm Pad": "pad", "Arp (Astronomic)": "arp", "Chord Stab": "stabs", "Riser FX": "fx",
                 "Snare 2": "snare", "808 Astronomic": None, "Plain": None}
        for text, family in cases.items():
            self.assertEqual(template_scan.classify(text)[0], family, text)

    def test_slug(self):
        self.assertEqual(template_scan.slug("808 Astronomic!", "x"), "808-astronomic")
        self.assertEqual(template_scan.slug("!!!", "ch4"), "ch4")
        self.assertLessEqual(len(template_scan.slug("a" * 80, "x")), 32)


class TestScan(Workspace):
    def test_roles_kinds_slots_tracks_and_why(self):
        path = self.make()
        before = path.read_bytes()
        found = template_scan.scan(path, self.root)
        desc, report = found["descriptor"], found["report"]
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(desc["bpm"], 136.0)
        self.assertEqual(desc["ppq"], 96)
        self.assertEqual(desc["time_signature"], [4, 4])
        self.assertEqual(desc["flp"], "projects/song.flp")
        roles = desc["roles"]
        self.assertEqual(list(roles), ["kick", "clap", "bass", "mystery-synth"])
        self.assertEqual((roles["kick"]["kind"], roles["kick"]["key"], roles["kick"]["pattern_slot"], roles["kick"]["track"]),
                         ("drum", 60, 1, 1))
        self.assertEqual((roles["clap"]["pattern_slot"], roles["clap"]["track"]), (2, 2))
        self.assertEqual((roles["bass"]["kind"], roles["bass"]["key_min"], roles["bass"]["key_max"]), ("pitched", 28, 60))
        self.assertEqual(roles["bass"]["pattern_slot"], 3)
        self.assertEqual(roles["bass"]["insert"], 3)
        mystery = roles["mystery-synth"]  # unknown family: slug of the name; pattern 4 is shared, so no slot
        self.assertEqual((mystery["kind"], mystery["key_min"], mystery["key_max"]), ("pitched", 48, 96))
        self.assertIsNone(mystery["pattern_slot"])
        self.assertNotIn("insert", mystery)  # routed to the master
        self.assertEqual(mystery["track"], 4)
        self.assertNotIn("why", json.dumps(desc))
        self.assertTrue(all(report["roles"][r]["why"] for r in roles))
        self.assertTrue(any("pattern_slot null" in line for line in report["roles"]["mystery-synth"]["why"]))
        self.assertTrue(report["usable"], report["blockers"])
        self.assertEqual(template_scan.validate_descriptor(desc), [])
        self.assertEqual([c["role"] for c in report["channels"]], ["kick", "clap", "bass", "mystery-synth"])
        self.assertEqual(report["patterns"][3]["channels"], [2, 3])

    def test_sampler_with_pitched_family_is_pitched(self):
        channels = [{"index": 0, "type": 0, "name": "Reese Bass", "sample": str(self.sample)}]
        found = template_scan.scan(self.make(channels=channels, patterns={1: [[(0, 20), (0, 44)]]}), self.root)
        spec = found["descriptor"]["roles"]["bass"]
        self.assertEqual(spec["kind"], "pitched")
        self.assertEqual((spec["key_min"], spec["key_max"]), (28, 60))
        self.assertTrue(any(line.startswith("warning: existing notes span 20..44") for line in found["report"]["roles"]["bass"]["why"]))

    def test_unused_duplicate_is_skipped_and_used_duplicate_is_suffixed(self):
        channels = [{"index": 0, "type": 0, "name": "Kick A", "sample": str(self.sample), "insert": 1},
                    {"index": 1, "type": 0, "name": "Kick B", "sample": str(self.sample), "insert": 2},
                    {"index": 2, "type": 0, "name": "Kick C", "sample": str(self.sample), "insert": 3}]
        patterns = {1: [[(1, 60)]], 2: [[(2, 60)]]}
        report = template_scan.scan(self.make(channels=channels, patterns=patterns), self.root)
        self.assertEqual({r: s["channel"] for r, s in report["descriptor"]["roles"].items()}, {"kick": 1, "kick-2": 2})
        self.assertEqual([n["channel"] for n in report["report"]["not_proposed"]], [0])

    def test_empty_template_proposes_every_channel(self):
        channels = [{"index": 0, "type": 0, "name": "Kick A", "sample": str(self.sample)},
                    {"index": 1, "type": 0, "name": "Kick B", "sample": str(self.sample)}]
        found = template_scan.scan(self.make(channels=channels, patterns={1: [[]]}), self.root)
        self.assertEqual(sorted(found["descriptor"]["roles"]), ["kick", "kick-2"])

    def test_role_without_slot_is_a_warning_not_a_blocker(self):
        found = template_scan.scan(self.make(patterns={1: [[(0, 60), (1, 60)]]}), self.root)
        self.assertTrue(all(s["pattern_slot"] is None for s in found["descriptor"]["roles"].values()))
        self.assertTrue(any("NO_REPLACEABLE_SLOT" in w for w in found["report"]["warnings"]))
        self.assertTrue(found["report"]["usable"])

    def test_pattern_with_two_score_blocks_is_not_replaceable(self):
        found = template_scan.scan(self.make(patterns={1: [[(0, 60)], [(0, 62)]], 2: [[(1, 60)]]}), self.root)
        self.assertFalse(found["report"]["patterns"][0]["replaceable"])
        self.assertIsNone(found["descriptor"]["roles"]["kick"]["pattern_slot"])
        self.assertEqual(found["descriptor"]["roles"]["clap"]["pattern_slot"], 2)

    def test_hints_from_pattern_and_track_names(self):
        channels = [{"index": 0, "type": 2, "name": "Synth 1", "plugin": "FLEX"}]
        path = self.make(channels=channels, patterns={1: [[(0, 60)]]}, clips=((1, 2),))
        found = template_scan.scan(path, self.root)
        self.assertEqual(list(found["descriptor"]["roles"]), ["synth-1"])  # "Track 2" says nothing
        facts = template_scan.read_facts(path, self.root)
        facts.tracks[2]["name"] = "Fat Bass"
        self.assertEqual(template_scan._hints(facts, 0)[0], "bass")

    def test_overrides(self):
        path = self.make()
        found = template_scan.scan(path, self.root, {"stabs": 3, "bass": None, "lead": 2})
        roles = found["descriptor"]["roles"]
        self.assertEqual((roles["stabs"]["channel"], roles["lead"]["channel"]), (3, 2))
        self.assertNotIn("bass", roles)  # dropped by name; channel 2 now plays "lead"
        self.assertNotIn("mystery-synth", roles)  # channel 3 was claimed by "stabs"
        bad = template_scan.scan(path, self.root, {"x": 99, "Bad Name": 0})
        self.assertEqual(len([p for p in bad["report"]["problems"] if p.startswith("override")]), 2)
        self.assertFalse(bad["report"]["usable"])
        full = {"channel": 0, "channel_name": "Kick One", "pattern_slot": 7, "track": 5, "kind": "drum", "key": 61}
        kept = template_scan.scan(path, self.root, {"boom": full})["descriptor"]["roles"]
        self.assertEqual(kept["boom"], full)
        self.assertNotIn("kick", kept)  # channel 0 is claimed

    def test_no_private_paths_in_the_report(self):
        channels = [{"index": 0, "type": 0, "name": "Kick A", "sample": "C:\\Users\\someone\\Music\\kick.wav"}]
        found = template_scan.scan(self.make(channels=channels, patterns={1: [[(0, 60)]]}), self.root)
        text = json.dumps(found)
        self.assertNotIn("someone", text)
        self.assertEqual(found["report"]["channels"][0]["sample"], "<path>\\kick.wav")
        self.assertEqual(found["report"]["channels"][0]["sample_status"], "missing")


class TestBlockers(Workspace):
    def codes(self, **kw):
        found = template_scan.scan(self.make(**kw), self.root)
        return {b["code"] for b in found["report"]["blockers"]}, found

    def test_missing_sample_blocks_that_channel_only(self):
        channels = basic_channels(self.sample)
        channels[0]["sample"] = str(self.root / "samples" / "gone.wav")
        codes, found = self.codes(channels=channels)
        self.assertIn("SAMPLE_MISSING", codes)
        self.assertNotIn("kick", found["descriptor"]["roles"])
        self.assertTrue(found["report"]["usable"])  # the other roles still work
        self.assertEqual(found["report"]["channels"][0]["blockers"], ["SAMPLE_MISSING"])

    def test_duplicate_and_empty_names(self):
        channels = basic_channels(self.sample)
        channels[1]["name"] = "Kick One"
        channels[3]["name"] = ""
        codes, found = self.codes(channels=channels)
        self.assertEqual(codes, {"DUPLICATE_CHANNEL_NAME", "EMPTY_CHANNEL_NAME"})
        self.assertEqual(list(found["descriptor"]["roles"]), ["bass"])

    def test_no_playlist_clip(self):
        codes, found = self.codes(clips=())
        self.assertIn("NO_PLAYLIST_CLIP", codes)
        self.assertFalse(found["report"]["usable"])

    def test_tempo_automation(self):
        channels = basic_channels(self.sample) + [{"index": 4, "type": 5, "name": "Tempo", "insert": 0}]
        codes, found = self.codes(channels=channels)
        self.assertIn("TEMPO_AUTOMATION", codes)
        self.assertFalse(found["report"]["usable"])

    def test_no_generators(self):
        codes, found = self.codes(channels=[{"index": 0, "type": 4, "name": "Audio", "sample": str(self.sample)}],
                                  patterns={1: [[]]})
        self.assertIn("NO_GENERATOR_CHANNELS", codes)

    def test_too_few_tracks_and_disabled_tracks(self):
        found = template_scan.scan(self.make(tracks=2), self.root)
        self.assertFalse(found["report"]["usable"])
        self.assertTrue(any("no free enabled playlist track" in p for p in found["report"]["problems"]))
        found = template_scan.scan(self.make(name="b.flp", tracks=5, disabled_tracks=(2,)), self.root)
        self.assertEqual([s["track"] for s in found["descriptor"]["roles"].values()], [1, 3, 4, 5])

    def test_tracks_with_several_labels_are_not_used(self):
        found = template_scan.scan(self.make(tracks=8, double_label_tracks=(1, 2)), self.root)
        self.assertEqual([s["track"] for s in found["descriptor"]["roles"].values()], [3, 4, 5, 6])
        self.assertTrue(any("carry several labels" in w for w in found["report"]["warnings"]))
        saved = template_scan.save(self.root / "projects" / "song.flp", "labels", self.root)  # the dry run agrees
        self.assertTrue(saved["dry_run"]["ok"])

    def test_unreadable_files(self):
        with self.assertRaises(template_scan.TemplateError) as ctx:
            template_scan.scan(self.root / "nope.flp", self.root)
        self.assertEqual(ctx.exception.code, "FILE_NOT_FOUND")
        bad = self.root / "bad.flp"
        bad.write_bytes(b"not an flp at all, really not")
        with self.assertRaises(template_scan.TemplateError) as ctx:
            template_scan.scan(bad, self.root)
        self.assertEqual(ctx.exception.code, "FLP_UNSUPPORTED")
        outside = Path(tempfile.mkdtemp()) / "x.flp"
        self.addCleanup(lambda: outside.parent.rmdir() if not any(outside.parent.iterdir()) else None)
        with self.assertRaises(template_scan.TemplateError) as ctx:
            template_scan.scan(outside, self.root)
        self.assertEqual(ctx.exception.code, "PATH_OUTSIDE_WORKSPACE")


class TestSave(Workspace):
    def test_save_writes_a_loadable_descriptor_after_a_dry_run(self):
        path = self.make()
        saved = template_scan.save(path, "my-song", self.root)
        target = self.root / "templates" / "my-song.template.json"
        self.assertEqual(saved["path"], "templates/my-song.template.json")
        self.assertTrue(saved["dry_run"]["ok"])
        self.assertEqual(music_plan.load_template(target), saved["descriptor"])
        self.assertEqual(saved["descriptor"]["id"], "my-song")
        self.assertEqual(music_plan.find_template("my-song", self.root), target)
        self.assertEqual([p.name for p in (self.root / "projects").iterdir()], ["song.flp"])  # nothing else written
        self.assertEqual({c["plain"] for c in saved["dry_run"]["roles"]}, {"accepted"})

    def test_invalid_ids(self):
        path = self.make()
        for bad in ("", "Upper", "-lead", "has space", "a/b", "..", "x" * 41, None, 5):
            with self.assertRaises(template_scan.TemplateError, msg=repr(bad)) as ctx:
                template_scan.save(path, bad, self.root)
            self.assertEqual(ctx.exception.code, "INVALID_TEMPLATE_ID")
        self.assertFalse((self.root / "templates").exists())

    def test_never_overwrites(self):
        path = self.make()
        template_scan.save(path, "my-song", self.root)
        target = self.root / "templates" / "my-song.template.json"
        before = target.read_bytes()
        with self.assertRaises(template_scan.TemplateError) as ctx:
            template_scan.save(path, "my-song", self.root, {"kick": None})
        self.assertEqual(ctx.exception.code, "DESCRIPTOR_EXISTS")
        self.assertEqual(target.read_bytes(), before)
        with self.assertRaises(template_scan.TemplateError) as ctx:  # a packaged id would be shadowed: refused too
            template_scan.save(path, "rhythm-techno-v4", self.root)
        self.assertEqual(ctx.exception.code, "DESCRIPTOR_EXISTS")

    def test_dry_run_gate(self):
        path = self.make()
        with mock.patch.object(flp_build, "build", side_effect=flp_build.PlanError("UNSUPPORTED_TEMPLATE", "nope")):
            with self.assertRaises(template_scan.TemplateError) as ctx:
                template_scan.save(path, "gated", self.root)
        self.assertEqual(ctx.exception.code, "DRY_RUN_REJECTED")
        self.assertIn("UNSUPPORTED_TEMPLATE", json.dumps(ctx.exception.extra["dry_run"]))
        self.assertFalse((self.root / "templates" / "gated.template.json").exists())

    def test_dry_run_catches_what_the_scan_cannot_see(self):
        path = self.make()
        wrong = {"kick": {"channel": 0, "channel_name": "Not The Name", "pattern_slot": 1, "track": 1, "kind": "drum", "key": 60}}
        with self.assertRaises(template_scan.TemplateError) as ctx:
            template_scan.save(path, "wrong", self.root, wrong)
        self.assertEqual(ctx.exception.code, "DRY_RUN_REJECTED")
        self.assertIn("CHANNEL_IDENTITY_MISMATCH", json.dumps(ctx.exception.extra["dry_run"]))
        slot = {"kick": {"channel": 0, "channel_name": "Kick One", "pattern_slot": 99, "track": 1, "kind": "drum", "key": 60}}
        with self.assertRaises(template_scan.TemplateError) as ctx:
            template_scan.save(path, "wrong", self.root, slot)
        self.assertEqual(ctx.exception.code, "DRY_RUN_REJECTED")
        self.assertFalse((self.root / "templates").exists())

    def test_refuses_blocked_files_and_bad_overrides(self):
        with self.assertRaises(template_scan.TemplateError) as ctx:
            template_scan.save(self.make(clips=()), "blocked", self.root)
        self.assertEqual(ctx.exception.code, "TEMPLATE_BLOCKED")
        with self.assertRaises(template_scan.TemplateError) as ctx:
            template_scan.save(self.make(name="b.flp"), "bad", self.root, {"x": 99})
        self.assertEqual(ctx.exception.code, "DESCRIPTOR_INVALID")
        with self.assertRaises(template_scan.TemplateError) as ctx:  # two roles on one slot
            clash = {"a": {"channel": 0, "channel_name": "Kick One", "pattern_slot": 1, "track": 1, "kind": "drum", "key": 60},
                     "b": {"channel": 1, "channel_name": "Clap One", "pattern_slot": 1, "track": 2, "kind": "drum", "key": 60}}
            template_scan.save(self.make(name="c.flp"), "clash", self.root, clash)
        self.assertEqual(ctx.exception.code, "DESCRIPTOR_INVALID")

    def test_a_role_without_a_slot_builds_a_plain_new_pattern(self):
        path = self.make()
        saved = template_scan.save(path, "no-slot", self.root)
        template = saved["descriptor"]
        self.assertIsNone(template["roles"]["mystery-synth"]["pattern_slot"])
        plan = {"schema_version": "1.0", "title": "t", "template": "no-slot", "bpm": 136.0,
                "key": {"tonic": "C", "mode": "minor"}, "bars": 1,
                "parts": [{"role": "mystery-synth", "pattern_bars": 1,
                           "notes": [{"start_beats": 0.0, "length_beats": 1.0, "key": 60, "velocity": 100}]},
                          {"role": "kick", "pattern_bars": 1,
                           "notes": [{"start_beats": 0.0, "length_beats": 0.25, "key": 60, "velocity": 100}]}],
                "sections": [{"role": "mystery-synth", "bar_start": 1, "bars": 1}, {"role": "kick", "bar_start": 1, "bars": 1}]}
        arrangement = music_plan.to_arrangement_plan(plan, template, self.root / "out" / "a.flp", self.root)
        by_id = {p["id"]: p for p in arrangement["new_patterns"]}
        self.assertNotIn("replace_pattern", by_id["mystery-synth"])
        self.assertEqual(by_id["kick"]["replace_pattern"], 1)
        report = flp_build.build(arrangement, base_dir=self.root, workspace_root=self.root)
        self.assertEqual(report["status"], "built")
        self.assertEqual(report["changes"]["patterns_added"], 1)
        self.assertEqual(report["changes"]["patterns_replaced"], 1)
        self.assertEqual(report["new_patterns"]["mystery-synth"]["pattern"], 5)  # after the template's highest pattern (4)


class TestLookup(Workspace):
    def test_user_descriptor_is_searched_before_the_packaged_one(self):
        packaged = self.root / "packaged"
        user = self.root / "templates"
        packaged.mkdir()
        user.mkdir()
        (packaged / "both.template.json").write_text("{}", encoding="utf-8")
        (user / "both.template.json").write_text("{}", encoding="utf-8")
        (packaged / "only-packaged.template.json").write_text("{}", encoding="utf-8")
        (user / "only-user.template.json").write_text("{}", encoding="utf-8")
        self.assertEqual(music_plan.find_template("both", self.root, packaged), user / "both.template.json")
        self.assertEqual(music_plan.find_template("only-packaged", self.root, packaged), packaged / "only-packaged.template.json")
        self.assertEqual(music_plan.find_template("only-user", self.root, packaged), user / "only-user.template.json")
        self.assertIsNone(music_plan.find_template("missing", self.root, packaged))
        for bad in ("../x", "A", "", None, 3):
            self.assertIsNone(music_plan.find_template(bad, self.root, packaged))

    def test_packaged_template_is_still_found_by_default(self):
        found = music_plan.find_template("rhythm-techno-v4", self.root)
        self.assertEqual(found, ROOT / "fl_studio" / "templates" / "rhythm-techno-v4.template.json")

    def test_pipeline_and_validate_use_a_saved_descriptor(self):
        template_scan.save(self.make(), "my-song", self.root)
        plan = {"schema_version": "1.0", "title": "t", "template": "my-song", "bpm": 136.0,
                "key": {"tonic": "C", "mode": "minor"}, "bars": 1,
                "parts": [{"role": "kick", "pattern_bars": 1,
                           "notes": [{"start_beats": 0.0, "length_beats": 0.25, "key": 60, "velocity": 100}]}],
                "sections": [{"role": "kick", "bar_start": 1, "bars": 1}]}
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        loaded, template, _raw, errors = pipeline._load_inputs(plan_path, self.root)
        self.assertEqual(errors, [])
        self.assertEqual(template["id"], "my-song")
        self.assertTrue(music_plan.validate(loaded, template, self.root).ok)
        plan["template"] = "unknown-one"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        _plan, none, _raw, errors = pipeline._load_inputs(plan_path, self.root)
        self.assertIsNone(none)
        self.assertEqual(errors[0]["code"], "TEMPLATE_MISSING")


class TestTool(Workspace):
    def flp(self, request):
        return file_tools.flp(request, root=self.root)

    def test_scan_writes_nothing_and_save_writes_the_descriptor(self):
        path = self.make()
        scanned = self.flp({"action": "scan_template", "flp": "projects/song.flp"})
        self.assertTrue(scanned["ok"], scanned)
        self.assertEqual(list(scanned["descriptor"]["roles"]), ["kick", "clap", "bass", "mystery-synth"])
        self.assertFalse((self.root / "templates").exists())
        saved = self.flp({"action": "save_template", "flp": "projects/song.flp", "id": "tool-made",
                          "roles": {"mystery-synth": None}})
        self.assertTrue(saved["ok"], saved)
        self.assertNotIn("mystery-synth", saved["descriptor"]["roles"])
        self.assertTrue((self.root / "templates" / "tool-made.template.json").is_file())
        again = self.flp({"action": "save_template", "flp": "projects/song.flp", "id": "tool-made"})
        self.assertEqual((again["ok"], again["code"]), (False, "DESCRIPTOR_EXISTS"))
        self.assertEqual(path.read_bytes(), (self.root / "projects" / "song.flp").read_bytes())

    def test_argument_and_path_errors(self):
        self.make()
        self.assertEqual(self.flp({"action": "save_template", "flp": "projects/song.flp", "id": "Bad Id"})["code"], "INVALID_TEMPLATE_ID")
        self.assertEqual(self.flp({"action": "save_template", "flp": "projects/song.flp"})["code"], "INVALID_TEMPLATE_ID")
        self.assertEqual(self.flp({"action": "scan_template", "flp": "projects/none.flp"})["code"], "FILE_NOT_FOUND")
        self.assertEqual(self.flp({"action": "scan_template", "flp": "../x.flp"})["code"], "PATH_OUTSIDE_WORKSPACE")
        blocked = self.flp({"action": "save_template", "flp": self.make(name="nc.flp", clips=()).as_posix(), "id": "nc"})
        self.assertEqual(blocked["code"], "TEMPLATE_BLOCKED")
        self.assertTrue(blocked["blockers"])


@needs_template
class TestRealTemplate(unittest.TestCase):
    def test_scan_proposes_the_six_hand_written_roles(self):
        hand = music_plan.load_template(ROOT / "fl_studio" / "templates" / "rhythm-techno-v4.template.json")
        found = template_scan.scan(TEMPLATE_FLP, ROOT)
        roles = found["descriptor"]["roles"]
        self.assertEqual(found["descriptor"]["sha256"], hand["sha256"])
        self.assertEqual(found["descriptor"]["flp"], hand["flp"])
        for name, spec in hand["roles"].items():
            self.assertIn(name, roles)
            for key in ("channel", "channel_name", "insert", "insert_name", "kind", "pattern_slot", "track"):
                self.assertEqual(roles[name][key], spec[key], f"{name}.{key}")
        self.assertTrue(found["report"]["usable"], found["report"]["blockers"])
        self.assertNotIn("<path>", json.dumps(found["descriptor"]))
        # differences by design: key ranges are conservative by family (bass 28..60 vs 36..67, arp 48..96 vs 48..108)
        self.assertEqual((roles["bass"]["key_min"], roles["bass"]["key_max"]), (28, 60))


if __name__ == "__main__":
    unittest.main()
