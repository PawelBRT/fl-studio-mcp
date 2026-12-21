"""Helper process for tests/test_mutation_lock.py (not a test). Usage:
    _lock_helper.py hold <state_dir>                    take the lock, print "locked", release when a line arrives on stdin
    _lock_helper.py section <state_dir> <log> <wait_s>  take the lock, log enter/exit around a short sleep
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fl_studio import write  # noqa: E402


def _append(log: str, text: str) -> None:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(text + "\n")
        handle.flush()


def main() -> int:
    mode, state_dir = sys.argv[1], sys.argv[2]
    if mode == "hold":
        with write.mutation_lock(state_dir, 10):
            print("locked", flush=True)
            sys.stdin.readline()
        print("released", flush=True)
        return 0
    log, wait = sys.argv[3], float(sys.argv[4])
    try:
        with write.mutation_lock(state_dir, wait):
            _append(log, f"enter {os.getpid()}")
            time.sleep(0.05)
            _append(log, f"exit {os.getpid()}")
    except write.MutationBusy:
        _append(log, f"busy {os.getpid()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
