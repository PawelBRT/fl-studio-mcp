"""The fl_studio package is self-contained: its CLI runs as a module and it never edits sys.path."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import re
import subprocess
import sys
import unittest

from _paths import ROOT


def run_py(*args: str, cwd) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", *args], cwd=cwd, capture_output=True, text=True, timeout=120)


class TestPackageHygiene(unittest.TestCase):
    def test_pipeline_cli_module_runs(self):
        done = run_py("-m", "fl_studio.music.pipeline", "--help", cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--stems", done.stdout)

    def test_pyproject_lists_every_subpackage(self):
        found = {".".join(path.parent.relative_to(ROOT).parts) for path in (ROOT / "fl_studio").rglob("__init__.py")
                 if "__pycache__" not in path.parts}
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        block = re.search(r"packages\s*=\s*\[(.*?)\]", text, re.S).group(1)
        listed = set(re.findall(r'"([^"]+)"', block))
        self.assertEqual(found, listed)

    def test_package_has_no_sys_path_hacks(self):
        for path in (ROOT / "fl_studio").rglob("*.py"):
            self.assertNotIn("sys.path", path.read_text(encoding="utf-8"), path)

    def test_package_does_not_point_into_retired_folders(self):
        banned = re.compile(r"(?<![A-Za-z_])(gopher_mcp|studio_mcp|loopcloud_mcp)")
        for path in (ROOT / "fl_studio").rglob("*.py"):
            if path.name == "gopher.py":  # names the legacy state folders it migrates from, on purpose
                continue
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(banned.search(text), f"{path} mentions a retired folder")


if __name__ == "__main__":
    unittest.main()
