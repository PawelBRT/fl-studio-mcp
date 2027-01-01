"""``audio_prepare separate``: split a song into stems with a separation model installed on this computer.

The model runs in its own Python (``FL_SEPARATOR_PYTHON``, or an installed Python with the ``audio-separator`` package) in the
background with low priority, one job at a time. Nothing is ever downloaded here: a missing part is named and refused.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .separate_worker import take_lock

WORKER = Path(__file__).with_name("separate_worker.py")
MAX_SECONDS = 600.0
# what a caller asks for -> model file, every file it needs, the stems it gives
MODELS = {
    "vocals": {"file": "Kim_Vocal_2.onnx", "needs": ("Kim_Vocal_2.onnx",), "stems": ("vocals", "instrumental"),
               "download": "Kim_Vocal_2 (about 67 MB)"},
    "four": {"file": "htdemucs.yaml", "needs": ("htdemucs.yaml", "955717e8-8726e21a.th"), "stems": ("drums", "bass", "other", "vocals"),
             "download": "Demucs 4 htdemucs (about 85 MB)"},
}
LISTS = ("download_checks.json", "mdx_model_data.json", "vr_model_data.json")


class SeparateError(Exception):
    def __init__(self, code: str, message: str, **more):
        super().__init__(message)
        self.code, self.message, self.more = code, message, more


def find_python() -> str | None:
    given = os.environ.get("FL_SEPARATOR_PYTHON", "").strip()
    if given:
        return given if Path(given).is_file() else None
    homes = [Path(sys.executable).parent]
    if os.name == "nt":
        homes += sorted((Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python").glob("Python3*"), reverse=True)
    for home in homes:
        for exe, packages in ((home / "python.exe", home / "Lib" / "site-packages"), (home / "python.exe", home.parent / "Lib" / "site-packages")):
            if exe.is_file() and (packages / "audio_separator").is_dir():
                return str(exe)
    return None


def model_dir(root: Path) -> Path:
    given = os.environ.get("FL_SEPARATOR_MODELS", "").strip()
    return Path(given) if given else root / "state" / "separation-models"


def available(root: Path) -> dict:
    """Which splits can run now, and what is missing for the others."""
    python, models = find_python(), model_dir(root)
    missing = [] if python else ["the Python package audio-separator"]
    missing += [] if shutil.which("ffmpeg") else ["FFmpeg"]
    return {name: missing + ([] if all((models / f).is_file() for f in (*m["needs"], *LISTS)) else ["the model " + m["download"]])
            for name, m in MODELS.items()}


def start(source: Path, folder: Path, root: Path, split: str = "vocals", start_s: float = 0.0, end_s: float | None = None) -> dict:
    model, missing = MODELS[split], available(root)[split]
    if missing:
        ready = [name for name, lacks in available(root).items() if not lacks]
        raise SeparateError("SEPARATOR_MISSING", f"split {split!r} needs " + " and ".join(missing) + ". Nothing was downloaded: ask the "
                            "user before installing or downloading it." + (f" Ready now: split {ready[0]!r}." if ready else "")
                            + " Or the user can run 'Extract stems from sample' in FL Studio.", missing=missing, ready=ready)
    if end_s is not None and end_s <= start_s:
        raise SeparateError("INVALID_ARGUMENT", "end_s must be after start_s")
    seconds = audio_seconds(source) - start_s
    if end_s is not None:
        seconds = min(seconds, end_s - start_s)
    if seconds < 1 or seconds > MAX_SECONDS:
        raise SeparateError("INVALID_ARGUMENT", f"the chosen part lasts {seconds:.1f} s; allowed: 1..{MAX_SECONDS:.0f} s (use start_s and end_s)")
    lock = root / "state" / "separation.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    held = take_lock(lock)
    if held is None:
        raise SeparateError("BUSY", "another separation is running; wait for it (separate_status)")
    held.close()
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "job.json").write_text(json.dumps({"source": str(source), "start_s": start_s, "seconds": seconds, "split": split,
                                                 "model_file": model["file"], "model_dir": str(model_dir(root)), "stems": model["stems"],
                                                 "started_at": time.time()}), encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    subprocess.Popen([find_python(), "-I", str(WORKER), str(folder), str(lock)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(folder), creationflags=flags)
    return {"expected_s": round(20 + seconds)}


def audio_seconds(source: Path) -> float:
    import soundfile as sf
    try:
        return float(sf.info(str(source)).duration)
    except Exception as exc:  # noqa: BLE001 - libsndfile raises its own error types
        raise SeparateError("AUDIO_PREPARE_REJECTED", "the source is not a readable WAV, MP3, FLAC or OGG file") from exc


def read(folder: Path, root: Path, wait_s: float = 0.0) -> dict:
    """The state of a job; waits up to ``wait_s`` for its end. A job whose process is gone is reported as failed."""
    try:
        job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
        begun, stems = float(job["started_at"]), job["stems"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SeparateError("JOB_NOT_FOUND", "no separation job in this folder: pass the job value that separate returned") from exc
    until = time.monotonic() + wait_s
    while True:
        try:
            state = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {"status": "running", "stage": "starting"}
        if state["status"] != "running":
            break
        held = take_lock(root / "state" / "separation.lock")
        if held is not None:
            held.close()
            if time.time() - begun > 30 and not _finished(folder):
                state = {"status": "failed", "code": "SEPARATION_FAILED", "message": "the separation stopped before it was done"}
                break
        if time.monotonic() >= until:
            break
        time.sleep(0.5)
    out = {**state, "split": job["split"], "elapsed_s": state.get("elapsed_s") if state["status"] != "running" else round(time.time() - begun, 1)}
    if state["status"] == "done" and any(not (folder / f"{name}.wav").is_file() for name in stems):
        raise SeparateError("SEPARATION_FAILED", "a stem file is missing")
    return out


def _finished(folder: Path) -> bool:
    try:
        return json.loads((folder / "status.json").read_text(encoding="utf-8"))["status"] != "running"
    except (OSError, ValueError, KeyError):
        return False
