"""flp notes and project_render, on a synthetic FLP with a fake renderer (no FL, no real render)."""
import _paths  # noqa: F401
import math
import os
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from fl_studio import file_tools, tools
from fl_studio.flp.format import Note, Project

OK = {"always": lambda: True, "fl_closed": lambda: True, "render_backend_importable": lambda: True}


def make_flp(path: Path) -> None:
    notes = [Note(0, 24, 60, 0, velocity=101), Note(96, 48, 64, 0, velocity=128), Note(48, 24, 36, 1, pan=10)]
    events = [(199, b"26.1.7.1\x00"), (156, struct.pack("<I", 120000)), (17, b"\x04"), (18, b"\x04"),
              (65, struct.pack("<H", 1)), (224, b"".join(n.encode() for n in notes))]
    for index, name in enumerate(("Lead", "Bass")):
        events += [(64, struct.pack("<H", index)), (21, b"\x02"), (203, (name + "\0").encode("utf-16-le"))]
    path.write_bytes(Project(0, 2, 96, events + [(51, b"\x00")]).serialize())


def fake_renderer(flp: Path, out_dir: Path) -> dict:
    wav = out_dir / "out.wav"
    with wave.open(str(wav), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 5))) for i in range(8000 * 4)))
    return {"wav": str(wav), "seconds": 1.0, "return_code": 0, "status": "completed"}


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        make_flp(self.root / "song.flp")


class TestNotes(Base):
    def read(self, **args):
        return file_tools.flp({"action": "notes", "path": "song.flp", **args}, root=self.root)

    def test_units_filters_and_paging(self):
        result = self.read()["result"]
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["patterns"], [{"pattern": 1, "notes": 3, "channels": [0, 1]}])
        lead = result["groups"][0]
        self.assertEqual((lead["channel_name"], lead["notes"][0]),
                         ("Lead", {"start_beats": 0.0, "length_beats": 0.25, "key": 60, "velocity": 100}))
        self.assertEqual(lead["notes"][1]["velocity"], 127)
        self.assertEqual(result["notes_with_other_properties"], 1)
        self.assertEqual(self.read(channel=0, from_beat=1)["result"]["total"], 1)
        self.assertEqual(self.read(key_max=40)["result"]["groups"][0]["channel"], 1)
        page = self.read(limit=2)["result"]
        self.assertEqual((page["returned"], page["next_offset"]), (2, 2))

    def test_notes_build_cannot_take_keep_their_values_and_are_marked(self):
        path = self.root / "song.flp"
        project = Project.parse(path.read_bytes())
        notes = [Note(0, 24, 130, 0, velocity=100), Note(24, 24, 60, 0, velocity=0), Note(48, 24, 61, 0, velocity=1)]
        events = [(number, b"".join(n.encode() for n in notes) if number == 224 else value)
                  for number, value in project.events]
        path.write_bytes(Project(0, 2, 96, events).serialize())
        result = self.read()["result"]
        self.assertEqual([(n["key"], n["velocity"], n.get("writable_back", True))
                          for n in result["groups"][0]["notes"]],
                         [(130, 99, False), (60, 0, False), (61, 1, True)])
        self.assertEqual(result["notes_not_writable_back"], 2)

    def test_refusals(self):
        self.assertEqual(self.read(limit=0)["code"], "INVALID_ARGUMENT")
        self.assertEqual(file_tools.flp({"action": "notes", "path": "../x.flp"}, root=self.root)["code"],
                         "PATH_OUTSIDE_WORKSPACE")


class TestProjectRender(Base):
    def run_render(self, renderer=fake_renderer, **kwargs):
        kwargs.setdefault("fl_running", lambda: False)
        return tools.project_render(kwargs.pop("path", "song.flp"), root=self.root, renderer=renderer,
                                    predicates=OK, analyser=lambda wav: {"loudness": {"lufs_integrated": -10}},
                                    **kwargs)

    def test_render_measure_and_never_overwrite(self):
        first, second = self.run_render(), self.run_render()
        self.assertTrue(first["ok"], first)
        self.assertNotEqual(first["run_dir"], second["run_dir"])
        self.assertTrue(first["run_dir"].startswith("projects/_runs/song-"))
        record = first["record"]
        self.assertEqual((record["bpm"], record["bars"], record["bars_from"]), (120, 2, "wav_duration"))
        self.assertTrue((self.root / first["run_dir"] / "run.json").is_file())

    def test_silent_and_truncated_audio_is_flagged(self):
        def silent_short(flp, out_dir):
            wav = out_dir / "out.wav"
            with wave.open(str(wav), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(8000)
                handle.writeframes(bytes(8000))   # 0.5 s of silence, shorter than one bar
            return {"wav": str(wav), "seconds": 0.5, "return_code": 0, "status": "completed"}

        result = self.run_render(renderer=silent_short, bars=4)
        passed = {check["name"]: check["passed"] for check in result["record"]["checks"]}
        self.assertEqual((result["status"], passed["DURATION"], passed["NOT_SILENT"]),
                         ("needs_attention", False, False))

    def test_a_runs_folder_leading_outside_creates_nothing(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name).resolve()
        link = self.root / "projects"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(os.rmdir, link)
        else:
            link.symlink_to(target, target_is_directory=True)
        result = self.run_render(renderer=lambda *a: self.fail("rendered"))
        self.assertEqual(result["code"], "RUN_ERROR", result)
        self.assertEqual(list(target.iterdir()), [])

    def test_refuses_while_fl_runs_and_writes_nothing(self):
        result = self.run_render(fl_running=lambda: True, renderer=lambda *a: self.fail("rendered"))
        self.assertEqual(result["code"], "FL_RUNNING")
        self.assertFalse((self.root / "projects").exists())

    def test_failure_is_recorded_and_not_retried(self):
        calls = []

        def broken(flp, out_dir):
            calls.append(flp)
            raise OSError("boom")

        result = self.run_render(renderer=broken)
        self.assertEqual((result["status"], len(calls)), ("render_failed", 1))

    def test_comparison_and_bad_arguments(self):
        fake_renderer(None, self.root)

        class Backend:
            class audio:
                @staticmethod
                def compare(reference, candidate, max_seconds=None):
                    return {"comparison_ready": True}

        result = self.run_render(reference="out.wav", backend=Backend, bars=1)
        self.assertEqual(result["record"]["comparison"], {"comparison_ready": True})
        self.assertEqual(self.run_render(reference="no.wav")["code"], "FILE_NOT_FOUND")
        self.assertEqual(self.run_render(path="../a.flp")["code"], "PATH_OUTSIDE_WORKSPACE")
        self.assertEqual(self.run_render(bars=0)["code"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()
