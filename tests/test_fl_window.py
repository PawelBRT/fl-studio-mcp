"""fl_studio/fl_window.py with injected process and title queries only (the real Windows queries are never called)."""
import _paths  # noqa: F401
import unittest

from fl_studio import fl_window


class TestTitleNamesFile(unittest.TestCase):
    def test_exact_file_name_at_the_start(self):
        self.assertTrue(fl_window.title_names_file("scratch.flp - FL Studio 2026", "scratch.flp"))
        self.assertTrue(fl_window.title_names_file("Scratch.FLP - FL Studio 2026", "scratch.flp"))
        self.assertTrue(fl_window.title_names_file("scratch.flp - FL Studio", "SCRATCH.flp"))

    def test_everything_else_is_refused(self):
        for title, name in (("my scratch.flp - FL Studio 2026", "scratch.flp"),   # longer name that merely ends with it
                            ("scratch.flp - FL Studio 2026", "scratch"),             # stem without .flp
                            ("scratch.flp - FL Studio 2026", ""),                    # empty name
                            ("FL Studio 2026", "scratch.flp"),                       # no file name in the title
                            ("FL Studio 2026", ".flp"),
                            ("scratch.flp2 - FL Studio 2026", "scratch.flp"),
                            ("scratch.flp", "scratch.flp"),                          # no separator
                            ("", "scratch.flp")):
            with self.subTest(title=title, name=name):
                self.assertFalse(fl_window.title_names_file(title, name))


class TestShowsFile(unittest.TestCase):
    def shows(self, pids, titles):
        return fl_window.shows_file("scratch.flp", process_ids=lambda: pids, titles_of=lambda pid: titles)

    def test_one_process_with_a_matching_title(self):
        out = self.shows([4242], ["Something", "scratch.flp - FL Studio 2026"])
        self.assertEqual((out["ok"], out["pid"]), (True, 4242))
        self.assertEqual(out["rows"], {"one_fl_process": True, "window_title_names_file": True})

    def test_zero_or_two_processes_are_not_ok(self):
        for pids in ([], [1, 2]):
            out = self.shows(pids, ["scratch.flp - FL Studio 2026"])
            self.assertFalse(out["ok"], pids)
            self.assertFalse(out["rows"]["one_fl_process"])

    def test_one_process_without_a_matching_title_is_not_ok(self):
        out = self.shows([4242], ["FL Studio 2026", "other.flp - FL Studio 2026"])
        self.assertEqual((out["ok"], out["pid"]), (False, 4242))
        self.assertEqual(out["rows"], {"one_fl_process": True, "window_title_names_file": False})

    def test_an_exception_from_either_query_is_not_ok_with_an_error(self):
        def boom(*args):
            raise OSError("denied")
        out = fl_window.shows_file("scratch.flp", process_ids=boom, titles_of=lambda pid: [])
        self.assertFalse(out["ok"])
        self.assertIn("OSError", out["error"])
        out = fl_window.shows_file("scratch.flp", process_ids=lambda: [7], titles_of=boom)
        self.assertFalse(out["ok"])
        self.assertIn("error", out)

    def test_the_result_never_contains_a_window_title(self):
        title = "SecretClientProject.flp - FL Studio 2026"
        out = fl_window.shows_file("SecretClientProject.flp", process_ids=lambda: [7], titles_of=lambda pid: [title])
        self.assertTrue(out["ok"])
        self.assertNotIn("SecretClientProject", repr(out))


if __name__ == "__main__":
    unittest.main()
