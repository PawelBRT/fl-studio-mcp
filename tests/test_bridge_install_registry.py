"""The installer's default FL data folder reads the Windows registry value "Shared data" (a moved FL data folder).

A fake registry reader and temporary directories only; no real registry is read and no resolved path is printed."""
import _paths  # noqa: F401
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fl_studio.bridge import host_config, install


class TestRegistryDefault(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="flmcp-registry-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.environ = {}   # no FL_STUDIO_USER_DATA_DIR

    def shared(self, name="shared", create=True) -> Path:
        shared = self.root / name
        if create:
            (shared / "FL Studio").mkdir(parents=True)
        return shared

    def resolve(self, reader, override=None, environ=None):
        return install.user_data_dir(override, registry_reader=reader, environ=self.environ if environ is None else environ)

    def test_the_registry_value_plus_fl_studio_is_the_default(self):
        shared = self.shared()
        self.assertEqual(self.resolve(lambda: os.fspath(shared)), shared / "FL Studio")

    def test_a_trailing_separator_and_surrounding_spaces_are_tolerated(self):
        shared = self.shared()
        self.assertEqual(self.resolve(lambda: "  " + os.fspath(shared) + os.sep + " "), shared / "FL Studio")

    def test_target_and_hardware_dir_follow_the_registry_default(self):
        shared = self.shared()
        with mock.patch.object(install, "read_shared_data_value", lambda: os.fspath(shared)), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FL_STUDIO_USER_DATA_DIR", None)
            self.assertEqual(install.hardware_dir(), shared / "FL Studio" / "Settings" / "Hardware")
            self.assertEqual(install.target_path().name, install.BRIDGE_FILENAME)
            self.assertTrue(str(install.target_path()).startswith(str(shared)))

    def test_falls_back_to_the_documents_default(self):
        default = host_config.default_fl_studio_user_data_dir()
        for label, reader in (("no value", lambda: None), ("empty", lambda: ""), ("blank", lambda: "   "),
                              ("not text", lambda: 7), ("relative", lambda: "relative/shared"),
                              ("missing folder", lambda: os.fspath(self.shared("gone", create=False))),
                              ("no FL Studio subfolder", lambda: os.fspath(self.shared("bare", create=False)))):
            with self.subTest(label=label):
                (self.root / "bare").mkdir(exist_ok=True)
                self.assertEqual(self.resolve(reader), default)

    def test_a_file_named_fl_studio_is_not_a_folder(self):
        shared = self.shared("file-case", create=False)
        shared.mkdir()
        (shared / "FL Studio").write_text("x")
        self.assertEqual(self.resolve(lambda: os.fspath(shared)), host_config.default_fl_studio_user_data_dir())

    def test_explicit_argument_and_environment_beat_the_registry(self):
        shared, explicit, configured = self.shared(), self.root / "explicit", self.root / "configured"
        reader = lambda: os.fspath(shared)  # noqa: E731
        self.assertEqual(self.resolve(reader, override=os.fspath(explicit)), explicit)
        self.assertEqual(self.resolve(reader, environ={"FL_STUDIO_USER_DATA_DIR": os.fspath(configured)}), configured)
        self.assertEqual(self.resolve(reader, override=os.fspath(explicit),
                                      environ={"FL_STUDIO_USER_DATA_DIR": os.fspath(configured)}), explicit)

    def test_a_blank_override_is_no_override(self):
        shared = self.shared()
        self.assertEqual(self.resolve(lambda: os.fspath(shared), override="  "), shared / "FL Studio")

    def test_the_reader_is_not_asked_when_something_is_configured(self):
        calls = []
        self.resolve(lambda: calls.append(1), override=os.fspath(self.root / "x"))
        self.resolve(lambda: calls.append(1), environ={"FL_STUDIO_USER_DATA_DIR": os.fspath(self.root / "y")})
        self.assertEqual(calls, [])

    def test_expand_strings_are_expanded(self):
        shared = self.shared()
        with mock.patch.dict(os.environ, {"FLMCP_TEST_SHARED": os.fspath(shared)}):
            self.assertEqual(self.resolve(lambda: "%FLMCP_TEST_SHARED%"), shared / "FL Studio")

    def test_the_real_reader_is_read_only_and_survives_a_missing_key(self):
        with mock.patch.object(install.sys, "platform", "linux"):
            self.assertIsNone(install.read_shared_data_value())
        if install.sys.platform.startswith("win"):
            with mock.patch("winreg.OpenKey", side_effect=FileNotFoundError):
                self.assertIsNone(install.read_shared_data_value())
            with mock.patch("winreg.OpenKey") as opened, mock.patch("winreg.QueryValueEx", return_value=(12, 4)):
                opened.return_value.__enter__.return_value = object()
                self.assertIsNone(install.read_shared_data_value())
            with mock.patch("winreg.OpenKey") as opened, mock.patch("winreg.QueryValueEx",
                                                                    return_value=("shared-value", 1)) as query:
                opened.return_value.__enter__.return_value = "key"
                self.assertEqual(install.read_shared_data_value(), "shared-value")
                self.assertEqual(query.call_args.args, ("key", "Shared data"))
                self.assertEqual(opened.call_args.args[1], r"Software\Image-Line\Shared\Paths")

    def test_deploy_uses_the_registry_default_without_touching_other_folders(self):
        shared = self.shared()
        hardware = shared / "FL Studio" / "Settings" / "Hardware"
        hardware.mkdir(parents=True)
        with mock.patch.object(install, "read_shared_data_value", lambda: os.fspath(shared)), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FL_STUDIO_USER_DATA_DIR", None)
            outcome = install.deploy()
        self.assertEqual(outcome["target"], hardware / install.CONTROLLER_DIR_NAME / install.BRIDGE_FILENAME)
        self.assertTrue(outcome["target"].is_file())


if __name__ == "__main__":
    unittest.main()
