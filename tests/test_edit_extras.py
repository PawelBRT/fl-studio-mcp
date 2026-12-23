"""fl_edit_project beyond notes and clips (fl_studio.edit_extras): levels, sample swap, donor instruments and mixer
volume automation, on temp copies of the real template and donor FLPs (skipped without them). No FL."""
import _paths  # noqa: F401
import shutil
import struct
import unittest
import wave
from unittest import mock

from _paths import ROOT, TEMPLATE_FLP
from fl_studio import edit_loop
from fl_studio.flp.format import Project
from test_edit_loop import Case, OLD

DONOR = ROOT / "projects" / "rhythm-techno-01" / "Rhythm-FutureRave-v11-working.flp"


class Extras(Case):
    def setUp(self):
        super().setUp()
        info = self.flp.channel_info()
        names = [e.get("name") for e in info.values()]
        self.sampler = next((e["name"] for e in info.values()
                             if e.get("type") == 0 and e.get("name") and names.count(e["name"]) == 1), None)
        self.insert = next(i for i in range(1, 20) if self.flp.mixer_volume_raw(i))
        self.insert_name = self.flp.mixer_insert_name(self.insert)
        tracks = self.flp.playlist_tracks()
        used = {item.track + 1 for item in self.flp.playlist()} | {8}
        self.lane_track = next(k for k, v in sorted(tracks.items()) if not v["name"] and v["enabled"] and k not in used)
        with wave.open(str(self.root / "hit.wav"), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(44100)
            out.writeframes(struct.pack("<h", 0) * 100)

    def only(self, **extra):
        return {"project_flp": str(self.project), "dry_run": False, **extra}

    def levels(self):
        return {"channel_levels": [{"channel_name": self.generator, "level": 0.5}],
                "mixer_levels": [{"insert": self.insert, "expected_insert_name": self.insert_name, "level": 0.5}]}

    def automation(self):
        return {"automation": [{"insert": self.insert, "expected_insert_name": self.insert_name, "curve": "linear",
                                "points": [{"bar": 1, "value": 0.2}, {"bar": 3, "value": 0.6}]}],
                "automation_lane": {"bars": 4, "track": self.lane_track}}

    def donor(self):
        if not DONOR.is_file():
            self.skipTest("needs the donor FLP")
        shutil.copyfile(DONOR, self.root / "donor.flp")
        donor = Project.parse(DONOR.read_bytes())
        taken = {e.get("name", "").casefold() for e in self.flp.channel_info().values()}
        for index, entry in sorted(donor.channel_info().items()):
            if entry.get("type") in (0, 2) and entry.get("name"):
                try:
                    Project.parse(TEMPLATE_FLP.read_bytes()).clone_channel_from(donor, index, name="New one")
                except ValueError:
                    continue
                assert "new one" not in taken
                return {"name": "New one", "donor_flp": "donor.flp", "donor_channel": index,
                        "expected_donor_channel_name": entry["name"]}
        self.skipTest("the donor has no clonable channel")

    def applied(self, request):
        receipt = self.call(request)
        self.assertEqual((receipt["outcome"], receipt["ok"]), ("applied", True), receipt)
        return receipt, Project.parse((self.folder / self.edited_name()).read_bytes())

    def test_levels_and_sample_only(self):
        extra = self.levels()
        if self.sampler:
            extra["channel_samples"] = [{"channel_name": self.sampler, "sample": "hit.wav"}]
        receipt, edited = self.applied(self.only(**extra))
        index = next(i for i, e in edited.channel_info().items() if e.get("name") == self.generator)
        self.assertEqual(edited.channel_volume_raw(index), round(self.flp.channel_volume_raw(index) * 0.5))
        self.assertEqual(edited.mixer_volume_raw(self.insert), round(self.flp.mixer_volume_raw(self.insert) * 0.5))
        self.assertEqual(edited.playlist(), self.flp.playlist())
        self.assertIsNone(receipt["final_check"]["patterns_ok"])

    def test_instrument_with_notes(self):
        item = self.donor()
        notes = [{"start_beats": 0, "length_beats": 1, "key": 60}]
        request = self.request(instruments=[item],
                               patterns=[{"id": "p1", "channel_name": "New one", "notes": notes}])
        receipt, edited = self.applied(request)
        self.assertEqual(len(edited.channel_info()), len(self.flp.channel_info()) + 1)
        self.assertTrue(receipt["comparison"]["ok"])

    def test_automation_with_notes(self):
        receipt, edited = self.applied(self.request(**self.automation()))
        self.assertTrue(edited.automation_events()["recorded"])
        self.assertEqual(receipt["comparison"]["clips"]["edited"], len(self.flp.playlist()) + 2)

    def test_dry_run_reports_the_other_changes(self):
        receipt = self.call({**self.only(**self.levels(), **self.automation()), "dry_run": True,
                             "mixer_levels": []})
        self.assertEqual((receipt["outcome"], receipt["ok"]), ("dry_run", True), receipt)
        self.assertEqual(sorted(receipt["plan"]["other_changes"]),
                         ["automation", "automation_lane", "channel_levels"])
        self.assertEqual(self.flps(), ["song.flp"])

    def test_an_unrequested_change_is_refused(self):
        original = edit_loop.make_plan
        cases = {"level": lambda plan: plan["mixer_levels"][0].update(level=0.25),
                 "extra": lambda plan: plan.update(channel_levels=[])}

        for name, tamper in cases.items():
            with self.subTest(name):
                def make(*args, **kw):
                    plan = original(*args, **kw)
                    tamper(plan)
                    return plan
                with mock.patch.object(edit_loop, "make_plan", make):
                    receipt = self.call({**self.only(**self.levels()), "dry_run": True})
                self.assertEqual(receipt["code"], "EDIT_DIFFERS_OUTSIDE_REQUEST", receipt)

    def test_an_unrequested_automation_point_is_refused(self):
        original = edit_loop.make_plan

        def make(*args, **kw):
            plan = original(*args, **kw)
            plan["automation"] = [dict(plan["automation"][0], points=[{"bar": 2, "value": 0.1}])]
            return plan
        with mock.patch.object(edit_loop, "make_plan", make):
            receipt = self.call({**self.only(**self.automation()), "dry_run": True})
        self.assertEqual(receipt["code"], "EDIT_DIFFERS_OUTSIDE_REQUEST", receipt)

    def tampered(self, tamper, request):
        original = edit_loop.make_plan

        def make(*args, **kw):
            plan = original(*args, **kw)
            tamper(plan)
            return plan
        with mock.patch.object(edit_loop, "make_plan", make):
            receipt = self.call({**request, "dry_run": True})
        self.assertEqual(receipt.get("code"), "EDIT_DIFFERS_OUTSIDE_REQUEST", receipt)

    def test_a_moved_clip_is_refused(self):
        self.tampered(lambda plan: plan["clips"][0].update(bar_start=2), self.request())

    def test_replaced_notes_are_refused(self):
        self.tampered(lambda plan: plan["new_patterns"][0].update(
            notes=[{"start_beats": 0, "length_beats": 1, "key": 40}]), self.request())

    def test_an_automation_point_changed_in_place_is_refused(self):
        self.tampered(lambda plan: plan["automation"][0]["points"][0].update(value=0.9),
                      self.only(**self.automation()))

    def test_a_note_changed_in_place_is_refused(self):
        self.tampered(lambda plan: plan["new_patterns"][0]["notes"][0].update(key=40), self.request())

    def test_an_added_clip_with_other_hidden_bytes_is_refused(self):
        clip = next(c for c in self.flp.playlist() if c.pattern is not None)
        raw = bytearray(clip.encode())
        raw[18] ^= 1
        other = type(clip).decode(bytes(raw))
        edited = mock.Mock(playlist=lambda: self.flp.playlist() + [other])
        same = mock.Mock(playlist=lambda: self.flp.playlist() + [clip])
        self.assertTrue(edit_loop._foreign_clip_bytes(self.flp, edited, False))
        self.assertFalse(edit_loop._foreign_clip_bytes(self.flp, same, False))

    def test_refusals(self):
        item = {"insert": self.insert, "expected_insert_name": self.insert_name, "level": 0.5}
        busy = self.automation()
        busy["automation_lane"]["track"] = self.flp.playlist()[0].track + 1
        cases = [(self.only(mixer_levels=[dict(item, expected_insert_name="nope")]), "INSERT_IDENTITY_MISMATCH"),
                 (self.only(mixer_levels=[item], automation=self.automation()["automation"],
                            automation_lane=self.automation()["automation_lane"]), "INVALID_ARGUMENT"),
                 (self.only(channel_levels=[{"channel_name": "nope", "level": 0.5}]), "CHANNEL_NOT_FOUND"),
                 (self.only(**busy), "LANE_TRACK_IN_USE"),
                 (self.only(instruments=[{"name": self.generator, "donor_flp": "x.flp", "donor_channel": 0,
                                          "expected_donor_channel_name": "a"}]), "CHANNEL_NAME_AMBIGUOUS"),
                 (self.only(instruments=[{"name": "Fresh", "donor_flp": "../x.flp", "donor_channel": 0,
                                          "expected_donor_channel_name": "a"}]), "DONOR_MISSING"),
                 (self.only(**self.levels(), replace_playlist=True), "NO_CLIPS")]
        for request, code in cases:
            with self.subTest(code):
                self.assertRefusedBeforeSave(self.call(request), code)



if __name__ == "__main__":
    unittest.main()
