"""fl_studio.session_binding: which file did fl_open_project hand to the current FL session."""
import _paths  # noqa: F401
import json
import tempfile
import unittest
from pathlib import Path

from fl_studio import session_binding

A, B = "a" * 32, "b" * 32


class TestSessionBinding(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "state"
        self.flp = Path(self._tmp.name) / "projects" / "one.flp"
        self.flp.parent.mkdir()
        self.flp.write_bytes(b"x")

    def test_record_and_bound_path_round_trip(self):
        entry = session_binding.record(self.state, A, self.flp)
        self.assertEqual(session_binding.bound_path(self.state, A), self.flp.resolve())
        self.assertEqual((entry["session_fingerprint"], entry["path"]), (A, str(self.flp.resolve())))
        self.assertTrue((self.state / session_binding.FILE_NAME).exists())
        self.assertFalse((self.state / (session_binding.FILE_NAME + ".tmp")).exists())

    def test_another_fingerprint_gets_nothing(self):
        session_binding.record(self.state, A, self.flp)
        self.assertIsNone(session_binding.bound_path(self.state, B))
        for bad in ("", None, 5):
            self.assertIsNone(session_binding.bound_path(self.state, bad))

    def test_missing_file_gives_none(self):
        self.assertIsNone(session_binding.bound_path(self.state, A))

    def test_corrupt_or_wrong_shaped_file_gives_none(self):
        self.state.mkdir()
        target = self.state / session_binding.FILE_NAME
        for text in ("{not json", "", "[]", "null", json.dumps({"session_fingerprint": A}),
                     json.dumps({"session_fingerprint": A, "path": 5})):
            with self.subTest(text=text):
                target.write_text(text, encoding="utf-8")
                self.assertIsNone(session_binding.bound_path(self.state, A))
        target.write_bytes(b"\xff\xfe\x00bad")
        self.assertIsNone(session_binding.bound_path(self.state, A))

    def test_a_new_record_replaces_the_earlier_one(self):
        other = self.flp.with_name("two.flp")
        other.write_bytes(b"y")
        session_binding.record(self.state, A, self.flp)
        session_binding.record(self.state, B, other)
        self.assertIsNone(session_binding.bound_path(self.state, A))
        self.assertEqual(session_binding.bound_path(self.state, B), other.resolve())

    def test_clear_removes_the_record_and_never_raises(self):
        session_binding.record(self.state, A, self.flp)
        self.assertTrue(session_binding.clear(self.state))
        self.assertIsNone(session_binding.bound_path(self.state, A))
        self.assertFalse((self.state / session_binding.FILE_NAME).exists())
        self.assertTrue(session_binding.clear(self.state))                     # a missing file is fine
        self.assertTrue(session_binding.clear(self.state / "no-such-folder"))   # so is a missing folder
        self.assertFalse(session_binding.clear(None))                          # garbage is False, not an exception

    def test_a_record_after_a_clear_works_again(self):
        session_binding.record(self.state, A, self.flp)
        session_binding.clear(self.state)
        session_binding.record(self.state, B, self.flp)
        self.assertEqual(session_binding.bound_path(self.state, B), self.flp.resolve())

    def test_the_path_is_stored_resolved(self):
        indirect = self.flp.parent / ".." / "projects" / "one.flp"
        entry = session_binding.record(self.state, A, indirect)
        self.assertEqual(entry["path"], str(self.flp.resolve()))
        self.assertNotIn("..", entry["path"])
        self.assertEqual(session_binding.bound_path(self.state, A), self.flp.resolve())


if __name__ == "__main__":
    unittest.main()
