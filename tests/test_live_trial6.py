"""scripts/live_trial6.py (never run by tests against FL): option parsing and the scratch-copy guard only."""
import _paths  # noqa: F401
import contextlib
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import live_trial6 as trial  # noqa: E402


def parse(*flags):
    return trial.parse(list(flags))


def refused(*flags):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit):
        try:
            trial.parse(list(flags))
        except SystemExit as exc:
            return exc.code
    return None


class TestScratchGuard(unittest.TestCase):
    def test_only_files_under_the_live_tests_folder(self):
        good = ROOT / "projects" / "_live-tests" / "20261115" / "copy.flp"
        self.assertTrue(trial.is_scratch(good))
        self.assertTrue(trial.is_scratch("projects/_live-tests/20261115/copy.flp"))
        for bad in ("projects/other/copy.flp", "copy.flp", "projects/_live-tests/../x.flp",
                    "projects/_live-tests/20261115/notes.txt", str(ROOT.parent / "elsewhere.flp"), "", "projects/_live-tests"):
            self.assertFalse(trial.is_scratch(bad), bad)


FLP = "projects/_live-tests/d/x.flp"


class TestOptions(unittest.TestCase):
    def test_the_scratch_file_is_mandatory(self):
        self.assertEqual(refused(), 1)
        self.assertEqual(refused("--only", "m"), 1)
        self.assertEqual(refused("--project-flp", "projects/elsewhere/x.flp"), 1)
        opts, only = parse("--project-flp", FLP)
        self.assertEqual((only, opts["project_flp"]), ("mpr", FLP))

    def test_save_is_rejected_while_parsing(self):
        self.assertEqual(refused("--save", "--project-flp", FLP), 1)
        self.assertEqual(refused("--only", "v", "--project-flp", FLP), 1)
        self.assertEqual(refused("--only", "s", "--project-flp", FLP), 1)
        self.assertEqual(refused("--only", "m,p,s", "--project-flp", FLP), 1)
        self.assertEqual(refused("--only", "v", "--save", "--project-flp", FLP), 1)
        self.assertNotIn("v", trial.SECTION_FUNCTIONS)
        self.assertFalse(hasattr(trial, "section_save"))
        self.assertNotIn("s", trial.SECTION_FUNCTIONS)
        self.assertFalse(hasattr(trial, "section_swing"))

    def test_bad_options_and_sections(self):
        for flags in (("--nope",), ("--only", "x"), ("--only",), ("--only", ""), ("--project-flp",)):
            self.assertEqual(refused(*flags, "--project-flp", FLP) if flags != ("--project-flp",) else refused(*flags),
                             1, flags)

    def test_the_documented_command_lines_parse(self):
        for letter in "mpr":
            self.assertEqual(parse("--project-flp", FLP, "--only", letter)[1], letter)
        self.assertFalse([row for row in trial.ROWS if row.startswith("s.")])
        self.assertIn("min_evidence", Path(trial.__file__).read_text(encoding="utf-8"))
        self.assertTrue(set(trial.ROWS) >= {"m.add_markers_post_read", "p.clone", "r.piano_roll"})


class TestBinding(unittest.TestCase):
    PATH = ROOT / "projects" / "_live-tests" / "d" / "unique-copy.flp"

    def proof(self, processes, titles=("unique-copy.flp - FL Studio",)):
        return trial.launch_proof(self.PATH, processes, lambda pid: list(titles))

    def process(self, path=None, pid=11):
        return {"ProcessId": pid, "CommandLine": '"C:/FL/FL64.exe" "%s"' % (path or self.PATH.resolve())}

    def test_proof_needs_one_process_its_command_line_and_its_title(self):
        self.assertTrue(self.proof([self.process()])["ok"])
        self.assertFalse(self.proof([])["ok"])
        self.assertFalse(self.proof([self.process(), self.process(pid=12)])["ok"])
        self.assertFalse(self.proof([self.process(path="D:/other/song.flp")])["ok"])
        self.assertFalse(self.proof([self.process()], titles=("song.flp - FL Studio",))["ok"])
        self.assertFalse(self.proof([self.process()], titles=())["ok"])
        self.assertFalse(self.proof([{"ProcessId": None, "CommandLine": None}])["ok"])

    def test_writes_stop_when_the_session_is_not_the_pinned_one(self):
        old_pin, old_fresh = trial.PINNED["fingerprint"], trial._fresh_session
        try:
            trial._fresh_session = lambda: "b" * 32
            trial.PINNED["fingerprint"] = None
            with self.assertRaises(trial.StepStop):
                trial.session()
            trial.PINNED["fingerprint"] = "a" * 32
            with self.assertRaises(trial.StepStop):
                trial.session()
            trial.PINNED["fingerprint"] = "b" * 32
            self.assertEqual(trial.session(), "b" * 32)
        finally:
            trial.PINNED["fingerprint"], trial._fresh_session = old_pin, old_fresh

    def test_main_binds_before_it_touches_write_mode(self):
        source = Path(trial.__file__).read_text(encoding="utf-8")
        body = source[source.index("def main():"):]
        self.assertLess(body.index("bind_to_scratch("), body.index("fl_write_mode("))


if __name__ == "__main__":
    unittest.main()
