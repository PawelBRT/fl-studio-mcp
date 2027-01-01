"""Record what FL Studio is playing right now: the sound of the FL process only, through Windows process loopback.

No plug-in, no driver, no change in FL and no desktop input. The WAV is what FL sends to Windows after its master
track, resampled by Windows to 48 kHz. It cannot start playback: the caller does that with ``fl_transport``.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

SCRIPT = Path(__file__).resolve().parent / "providers" / "fl_listen.ps1"
POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
START_UP_S = 20.0            # PowerShell start and compiling the small helper
SILENCE_PEAK = 10.0 ** (-70.0 / 20.0)
LIMITATIONS = [
    "The level is what Windows gets from FL: FL's own volume slider in the Windows volume mixer may change it.",
    "An audio driver that bypasses Windows (exclusive or hardware ASIO) gives silence here.",
    "Resampled to 48 kHz by Windows; use a render for final delivery measurements.",
    "A measurement is not an audition.",
]


class ListenError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _record(pid: int, seconds: float, path: Path, stop_file: Path | None = None) -> dict[str, Any]:
    command = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
               "-ProcessId", str(pid), "-Seconds", f"{seconds:.3f}", "-Out", str(path)]
    if stop_file is not None:
        command += ["-StopFile", str(stop_file)]
    try:
        done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=seconds + START_UP_S,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise ListenError("LISTEN_TIMEOUT", "the recorder did not finish in time") from exc
    lines = [line for line in done.stdout.decode("utf-8", "replace").splitlines() if line.startswith("{")]
    reply = json.loads(lines[-1]) if lines else {"ok": False, "error": f"no answer (exit {done.returncode})"}
    if not reply.get("ok"):
        raise ListenError("LISTEN_FAILED", str(reply.get("error"))[:300])
    return reply


def listen(path: Path, seconds: float, *, process_ids: Callable[[], list[int]],
           recorder: Callable[[int, float, Path], dict[str, Any]] = _record) -> dict[str, Any]:
    """Record ``seconds`` of the one running FL into the new file ``path``; ``silent`` says whether anything was heard."""
    import soundfile

    pids = process_ids()
    if len(pids) != 1:
        raise ListenError("FL_NOT_RUNNING" if not pids else "FL_AMBIGUOUS",
                          f"exactly one running FL Studio is needed, found {len(pids)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError("refusing to overwrite an existing recording")
    reply = recorder(pids[0], seconds, path)
    samples, rate = soundfile.read(str(path), dtype="float32", always_2d=True)
    loud = np.flatnonzero(np.abs(samples).max(axis=1) > SILENCE_PEAK) if len(samples) else np.array([], dtype=int)
    warnings = []
    if not len(loud):
        warnings.append("Nothing was heard: FL is not playing, is muted, or its audio driver bypasses Windows.")
    elif loud[0] > rate // 4 or loud[-1] < len(samples) - rate // 4:
        warnings.append("Part of the recording is silent: integrated loudness describes only what was heard.")
    gaps = int(reply.get("gaps", 0))
    if gaps:
        warnings.append(f"Windows reported {gaps} gap(s) in the stream; record again before trusting the numbers.")
    if len(samples) < 0.9 * seconds * rate:
        warnings.append("The recording is shorter than asked: Windows delivered less sound.")
    return {"path": str(path), "duration_s": round(len(samples) / rate, 3), "sample_rate": int(rate),
            "silent": not len(loud), "sound_from_s": round(float(loud[0]) / rate, 3) if len(loud) else None,
            "gaps": gaps, "warnings": warnings, "limitations": LIMITATIONS}


def listen_during(path: Path, max_seconds: float, during: Callable[[], None], *,
                  process_ids: Callable[[], list[int]],
                  recorder: Callable[..., dict[str, Any]] = _record) -> dict[str, Any]:
    """Record into the new file ``path`` while ``during()`` runs, so that nothing at its beginning is missed.

    ``during`` is called once the recorder runs; when it returns or raises, the recorder ends. ``started_at`` in the
    result is the clock time (``time.time()``) of the first sample. ``max_seconds`` is only the upper limit.
    """
    pids = process_ids()
    if len(pids) != 1:
        raise ListenError("FL_NOT_RUNNING" if not pids else "FL_AMBIGUOUS",
                          f"exactly one running FL Studio is needed, found {len(pids)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError("refusing to overwrite an existing recording")
    stop_file = path.with_name(path.name + ".stop")
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["reply"] = recorder(pids[0], max_seconds, path, stop_file)
        except BaseException as exc:  # noqa: BLE001 - handed to the caller below
            box["error"] = exc

    thread = threading.Thread(target=work, name="fl-listen", daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + START_UP_S
        while thread.is_alive() and not path.exists():
            if time.monotonic() > deadline:
                raise ListenError("LISTEN_TIMEOUT", "the recorder did not start in time")
            time.sleep(0.02)
        if thread.is_alive():
            time.sleep(0.2)      # the file is opened just before the stream starts
            during()
    finally:
        try:
            stop_file.touch()
        except OSError:
            pass                 # the recorder then ends by itself at ``max_seconds``
        thread.join(START_UP_S)
        stopped = not thread.is_alive()
        if stopped:
            stop_file.unlink(missing_ok=True)
    if "error" in box:
        raise box["error"]
    if not stopped or "reply" not in box:
        raise ListenError("LISTEN_TIMEOUT", "the recorder did not finish in time")
    reply = box["reply"]
    return {"path": str(path), "started_at": float(reply["started_at"]), "frames": int(reply.get("frames", 0)),
            "gaps": int(reply.get("gaps", 0)), "limitations": LIMITATIONS}
