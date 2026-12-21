"""Runs the script-style upstream tests (``check()`` functions, exit code 1 on failure) in subprocesses.

Each file is run exactly as upstream runs it (``python file.py``) with PYTHONPATH set to the repository
root. Every ``FL_BRIDGE_*`` variable is removed from the child environment so that no test can reach a
real MIDI port or mailbox. Written for this repository (not an upstream file).
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCRIPTS = ("test_audio.py", "test_bridge.py", "test_bridge_reads_ext.py", "test_bridge_phase2.py", "test_file_transport.py", "test_midi_transport.py",
           "test_tick_budget.py")


class ScriptStyleTests(unittest.TestCase):
    def run_script(self, name: str) -> subprocess.CompletedProcess:
        env = {key: value for key, value in os.environ.items() if not key.startswith("FL_BRIDGE_")}
        env["PYTHONPATH"] = str(ROOT)
        return subprocess.run([sys.executable, "-B", str(HERE / name)], cwd=str(ROOT), env=env,
                              capture_output=True, text=True, timeout=300)


def _make(name):
    def test(self):
        done = self.run_script(name)
        self.assertEqual(done.returncode, 0, (done.stdout[-3000:] + done.stderr[-3000:]))
        if "skipping" in done.stdout.lower() and "passed" not in done.stdout:
            self.skipTest(done.stdout.strip().splitlines()[-1])
    return test


for _name in SCRIPTS:
    setattr(ScriptStyleTests, "test_" + _name[len("test_"):-3], _make(_name))

if __name__ == "__main__":
    unittest.main()
