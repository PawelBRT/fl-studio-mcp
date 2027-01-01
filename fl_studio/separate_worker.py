"""Splits one song into stems in a separate Python that has ``audio-separator``. Started by ``fl_studio.separate``.

Runs alone (``python -I separate_worker.py <job folder> <lock file>``): it must not import anything of this package.
It never downloads: the parent refuses a job whose model files are missing.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def take_lock(path):
    """An open file locked for as long as this process lives, or None when another job holds it."""
    handle = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def no_network(tool):
    """The library deletes a model whose checksum differs and downloads it again: here a file is used as it is or refused."""
    import requests

    def refuse(*_args, **_kwargs):
        raise RuntimeError("a download was needed and refused")

    def local_only(_url, path, *_args, **_kwargs):
        if not Path(path).is_file():
            raise RuntimeError(f"the model file {Path(path).name} is missing; nothing is downloaded")

    requests.sessions.Session.request = refuse
    tool.download_file_if_not_exists = local_only


def publish(source, target, published):
    """Put a finished file in place without ever replacing one; ``published`` gets every file made here."""
    try:
        os.link(source, target)
        published.append(target)
    except FileExistsError:
        raise
    except OSError:   # exFAT and some network drives know no hard links; mode x refuses an existing file as well
        with open(target, "xb") as out:
            published.append(target)
            with open(source, "rb") as data:
                shutil.copyfileobj(data, out)


def main(folder, lock):
    folder = Path(folder)
    job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    started = time.time()

    def status(state, **more):
        text = json.dumps({"status": state, "elapsed_s": round(time.time() - started, 1), **more})
        part = folder / "status.part"
        part.write_text(text, encoding="utf-8")
        for _ in range(50):   # a reader may hold the file open for a moment
            try:
                os.replace(part, folder / "status.json")
                return
            except PermissionError:
                time.sleep(0.05)

    held = take_lock(lock)
    for _ in range(20):   # the caller looks at the lock for a moment to see whether a job is alive
        if held is not None:
            break
        time.sleep(0.1)
        held = take_lock(lock)
    if held is None:
        status("failed", code="BUSY", message="another separation is running")
        return 1
    work, made, published = folder / "work", False, []
    try:
        status("running", stage="reading the song")
        work.mkdir()
        made = True
        mix = work / "mix.wav"
        cut = ["-ss", str(job["start_s"])] if job["start_s"] else []
        length = ["-t", str(job["seconds"])]
        subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-loglevel", "error", *cut, "-i", job["source"], *length, "-map", "0:a:0",
                        "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s24le", str(mix)], check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        status("running", stage="loading the model")
        from audio_separator.separator import Separator
        import numpy as np
        import soundfile as sf
        tool = Separator(model_file_dir=job["model_dir"], output_dir=str(work), output_format="WAV", log_level=40,
                         normalization_threshold=1.0)
        no_network(tool)
        tool.load_model(job["model_file"])
        status("running", stage="separating")
        tool.separate(str(mix))
        status("running", stage="checking")
        song, rate = sf.read(str(mix), dtype="float32", always_2d=True)
        rest, stems = song.copy(), {}
        for name in job["stems"]:
            found = [p for p in work.glob("*.wav") if "_(" + name + ")_" in p.name.lower()]
            if len(found) != 1:
                raise RuntimeError(f"the model gave no single {name!r} file")
            data, stem_rate = sf.read(str(found[0]), dtype="float32", always_2d=True)
            if stem_rate != rate or abs(len(data) - len(song)) > rate // 100:
                raise RuntimeError(f"{name}: other length or sample rate than the song")
            data = np.pad(data, ((0, max(0, len(song) - len(data))), (0, 0)))[:len(song)]
            rest -= data
            level = float(np.sqrt((data ** 2).mean()))
            sf.write(str(work / f"{name}.wav"), data, rate, subtype="PCM_24")
            stems[name] = {"file": f"{name}.wav", "rms_db": round(20 * float(np.log10(max(level, 1e-9))), 1)}
        for name in stems:
            publish(work / f"{name}.wav", folder / f"{name}.wav", published)
        whole = max(float(np.sqrt((song ** 2).mean())), 1e-9)
        left = 20 * float(np.log10(max(float(np.sqrt((rest ** 2).mean())), 1e-9) / whole))
        status("done", stems=stems, sample_rate=rate, seconds=round(len(song) / rate, 3), sum_error_db=round(left, 1))
        return 0
    except Exception as exc:  # noqa: BLE001 - the reason goes to the caller through the status file
        for file in published:   # only the files this job made
            try:
                file.unlink(missing_ok=True)
            except OSError:   # open in another program: it stays, the reason below still reaches the caller
                pass
        status("failed", code="SEPARATION_FAILED", message=f"{type(exc).__name__}: {exc}"[:500])
        return 1
    finally:
        if made:
            shutil.rmtree(work, ignore_errors=True)
        held.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
