"""The cross-process mutation lock: an OS advisory lock on state/mutation.lock (no stale detection, no unlink)."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fl_studio import write

HELPER = str(Path(__file__).with_name("_lock_helper.py"))


class LockCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.lock_file = self.state / write.LOCK_FILE_NAME
        self.procs = []
        self.addCleanup(self.reap)

    def reap(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            for stream in (proc.stdin, proc.stdout):
                if stream:
                    stream.close()

    def holder(self):
        proc = subprocess.Popen([sys.executable, "-B", HELPER, "hold", str(self.state)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        self.procs.append(proc)
        self.assertEqual(proc.stdout.readline().strip(), "locked")
        return proc

    def try_lock(self, wait):
        start = time.monotonic()
        try:
            with write.mutation_lock(self.state, wait):
                return True, time.monotonic() - start
        except write.MutationBusy:
            return False, time.monotonic() - start


class TestTwoProcesses(LockCase):
    def test_busy_while_another_process_holds_then_acquired_after_release(self):
        proc = self.holder()
        ok, took = self.try_lock(0.5)
        self.assertFalse(ok)
        self.assertGreaterEqual(took, 0.45)
        self.assertLess(took, 0.5 + 1)
        proc.stdin.write("go\n")
        proc.stdin.flush()
        self.assertEqual(proc.stdout.readline().strip(), "released")
        proc.wait(5)
        self.assertTrue(self.try_lock(2)[0])

    def test_a_killed_holder_releases_the_lock_without_any_recovery(self):
        proc = self.holder()
        self.assertFalse(self.try_lock(0.2)[0])
        proc.kill()
        proc.wait(5)
        self.assertTrue(self.try_lock(2)[0])

    def test_six_processes_never_interleave_their_sections(self):
        log = self.state.parent / "log.txt"
        self.state.mkdir()
        procs = [subprocess.Popen([sys.executable, "-B", HELPER, "section", str(self.state), str(log), "20"])
                 for _ in range(6)]
        self.procs.extend(procs)
        for proc in procs:
            self.assertEqual(proc.wait(30), 0)
        lines = log.read_text(encoding="utf-8").split()
        events = list(zip(lines[0::2], lines[1::2]))
        self.assertEqual(len(events), 12, lines)
        for index in range(0, 12, 2):
            (kind1, pid1), (kind2, pid2) = events[index], events[index + 1]
            self.assertEqual((kind1, kind2, pid1), ("enter", "exit", pid2), events)
        self.assertEqual(len({pid for _, pid in events}), 6)


class TestDeadlinesAndReentrancy(LockCase):
    def test_a_failing_os_lock_returns_busy_at_the_hard_deadline(self):
        with mock.patch.object(write, "_try_lock", side_effect=OSError("taken")):
            ok, took = self.try_lock(0.3)
        self.assertFalse(ok)
        self.assertGreaterEqual(took, 0.28)
        self.assertLess(took, 1.3)
        self.assertEqual((write._HELD["depth"], write._HELD["fd"]), (0, None))
        self.assertTrue(self.try_lock(1)[0], "the in-process lock was not left held")

    def test_an_unlock_error_does_not_leave_the_process_lock_held(self):
        with mock.patch.object(write, "_unlock", side_effect=OSError("unlock failed")):
            with write.mutation_lock(self.state, 1):
                pass
        self.assertEqual((write._HELD["depth"], write._HELD["fd"]), (0, None))
        result = []
        thread = threading.Thread(target=lambda: result.append(self.try_lock(1)[0]))
        thread.start()
        thread.join(5)
        self.assertEqual(result, [True])

    def test_a_close_error_does_not_leave_the_process_lock_held(self):
        real_close = os.close

        def failing_close(fd):
            real_close(fd)
            raise OSError("close failed")
        with mock.patch.object(write.os, "close", side_effect=failing_close):
            with write.mutation_lock(self.state, 1):
                pass
        self.assertEqual(write._HELD["depth"], 0)
        result = []
        thread = threading.Thread(target=lambda: result.append(self.try_lock(1)[0]))
        thread.start()
        thread.join(5)
        self.assertEqual(result, [True])

    def test_reentrancy_takes_the_os_lock_once(self):
        with mock.patch.object(write, "_try_lock", wraps=write._try_lock) as lock:
            with write.mutation_lock(self.state, 1):
                with write.mutation_lock(self.state, 0.1):
                    with write.mutation_lock(self.state, 0.1):
                        self.assertEqual(write._HELD["depth"], 3)
            self.assertEqual(lock.call_count, 1)
        self.assertEqual(write._HELD["depth"], 0)

    def test_a_thread_waiting_for_the_process_lock_gets_busy_at_the_deadline(self):
        held, release = threading.Event(), threading.Event()

        def hold():
            with write.mutation_lock(self.state, 1):
                held.set()
                release.wait(10)
        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(5))
        ok, took = self.try_lock(0.3)
        self.assertFalse(ok)
        self.assertLess(took, 1.3)
        release.set()
        thread.join()


class TestLockFile(LockCase):
    def test_the_file_is_never_deleted_and_a_leftover_with_any_content_does_not_block(self):
        self.state.mkdir()
        self.lock_file.write_bytes(b'{"pid": 4, "x": 1} \xff\x00 not json' * 10)   # left by a dead process
        self.assertTrue(self.try_lock(1)[0])
        self.assertTrue(self.lock_file.exists())
        self.assertTrue(self.try_lock(1)[0])
        self.assertTrue(self.lock_file.exists())

    def test_the_file_is_created_when_missing(self):
        self.assertFalse(self.lock_file.exists())
        self.assertTrue(self.try_lock(1)[0])
        self.assertTrue(self.lock_file.exists())


if __name__ == "__main__":
    unittest.main()
