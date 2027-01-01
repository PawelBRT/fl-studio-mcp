"""Keeps Windows from turning the screen off by itself (SetThreadExecutionState). FL answers 20-40 times slower while
Windows is locked. It cannot stop a lock by the user or by a policy, and it wakes nothing that is off already.

The wish belongs to the thread that asked: Windows forgets it when that thread ends, so nothing is left after a crash."""
from __future__ import annotations

import contextlib
import ctypes
import sys
from typing import Iterator

CONTINUOUS, SYSTEM, DISPLAY = 0x80000000, 0x1, 0x2


def _tell(flags: int) -> int:
    """The state this thread had before; 0 = refused or not Windows."""
    if sys.platform != "win32":
        return 0
    try:
        call = ctypes.WinDLL("kernel32").SetThreadExecutionState
        call.argtypes, call.restype = (ctypes.c_uint32,), ctypes.c_uint32
        return call(flags)
    except (AttributeError, OSError):
        return 0


def hold(on: bool) -> bool:
    """Until this thread says otherwise or ends. False: Windows did not take it."""
    return bool(_tell(CONTINUOUS | SYSTEM | DISPLAY if on else CONTINUOUS))


@contextlib.contextmanager
def awake() -> Iterator[None]:
    """On during the block; afterwards the idle time counts from zero, so the screen stays on between two steps too."""
    before = _tell(CONTINUOUS | SYSTEM | DISPLAY)
    try:
        yield
    finally:
        if before:
            _tell(SYSTEM | DISPLAY)
            _tell(before | CONTINUOUS)
