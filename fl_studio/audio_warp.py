"""Another pitch at the same length, and a recording with a drifting tempo put onto a steady grid.

Same contract as ``fl_studio.audio_prep``: sources are read-only and hashed again afterwards, results are written whole and
never overwrite a file, FL Studio is not involved and nothing here judges how the result sounds.

``straighten`` copies short pieces of the recording (WSOLA): the piece at every beat is taken exactly at that beat, so an
attack lands on the grid to the sample, and the pieces between are moved by a few milliseconds to join smoothly.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Sequence

from .audio_prep import digest, positive

MAX_REGION_SECONDS = 120.0
MAX_PITCH_SECONDS = 600.0  # a whole song
MAX_OUTPUT_SECONDS = 240.0
MAX_SAMPLES = 60_000_000  # frames x channels in one pass: 10 minutes of stereo at 48 kHz
MAX_SEMITONES = 24.0
DEFAULT_MIN_RATIO = 0.5
DEFAULT_MAX_RATIO = 2.0
MAX_BEATS = 512
MIN_SEGMENT_SECONDS = 0.02

_RUBBERBAND_CACHE: dict[str, bool] = {}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _find_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise ValueError("FFmpeg unavailable; no processing attempted")
    return exe


def has_rubberband(ffmpeg_exe: str | None = None) -> bool:
    """Return True when the local FFmpeg build includes the ``rubberband`` audio filter."""
    exe = ffmpeg_exe or _find_ffmpeg()
    cached = _RUBBERBAND_CACHE.get(exe)
    if cached is not None:
        return cached
    try:
        res = subprocess.run(
            [exe, "-hide_banner", "-filters"],
            capture_output=True,
            timeout=15,
            creationflags=_NO_WINDOW,
        )
        ok = res.returncode == 0 and bool(
            re.search(r"^\s*\S+\s+rubberband\s+A->A", res.stdout.decode("utf-8", "replace"), re.MULTILINE)
        )
    except (OSError, subprocess.SubprocessError):
        ok = False
    _RUBBERBAND_CACHE[exe] = ok
    return ok


def _rubberband_filter(tempo_ratio: float, pitch_ratio: float) -> str:
    return (
        f"rubberband=tempo={tempo_ratio:.12g}:pitch={pitch_ratio:.12g}"
        ":transients=crisp:detector=compound:phase=laminar:window=standard:smoothing=off:pitchq=quality"
    )


def _run_ffmpeg_wav(ffmpeg: str, src_wav: Path, dst_wav: Path, filters: list[str], *, timeout: int = 300) -> None:
    args = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
        "-i", str(src_wav), "-map", "0:a:0", "-vn",
        "-af", ",".join(filters),
        "-c:a", "pcm_f32le", str(dst_wav),
    ]
    try:
        res = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"FFmpeg did not finish within {timeout} s; no output published") from None
    if res.returncode:
        raise RuntimeError(
            "FFmpeg failed; no output published: " + res.stderr.decode("utf-8", "replace")[-500:]
        )


def _fit_frames(data: Any, target_frames: int) -> Any:
    """Trim or zero-pad ``(frames, channels)`` float32 audio to exactly ``target_frames``."""
    import numpy as np

    cur = data.shape[0]
    if cur == target_frames:
        return data
    if cur > target_frames:
        return data[:target_frames]
    pad = np.zeros((target_frames - cur, data.shape[1]), dtype=np.float32)
    return np.vstack([data, pad])


def _fit_level(data: Any) -> float:
    """Gain that keeps the result below full scale (new peaks appear when phases move); never cuts them off."""
    peak = float(abs(data).max()) if data.size else 0.0
    return 0.999 / peak if peak > 0.999 else 1.0


def _apply_fades(data: Any, rate: int, fade_in_ms: float, fade_out_ms: float) -> Any:
    import numpy as np

    out = data.copy()
    n = out.shape[0]
    fi = int(round(fade_in_ms * rate / 1000.0))
    fo = int(round(fade_out_ms * rate / 1000.0))
    if fi > 1:
        env = np.linspace(0.0, 1.0, fi, dtype=np.float32)
        out[:fi] *= env[:, None]
    if fo > 1:
        env = np.linspace(1.0, 0.0, fo, dtype=np.float32)
        out[n - fo :] *= env[:, None]
    return out


def _read_region_exact(source: Path, start_s: float, end_s: float | None) -> tuple[Any, int, int, int, int]:
    """Read exact ``[start_frame, end_frame)`` float32 2D audio from ``source``."""
    import numpy as np
    import soundfile as sf

    with sf.SoundFile(str(source)) as src:
        rate = int(src.samplerate)
        total = int(len(src))
        if total <= 0:
            raise ValueError("Source contains no audio")
        actual_end_s = float(total) / rate if end_s is None else float(end_s)
        if actual_end_s <= start_s:
            raise ValueError("end_s must be greater than start_s")
        if actual_end_s - start_s > MAX_PITCH_SECONDS:
            raise ValueError(f"Select a fragment of 0..{int(MAX_PITCH_SECONDS)} seconds")
        if actual_end_s > float(total) / rate + 1.0 / rate:
            raise ValueError("Region exceeds source duration")
        start_frame = int(round(start_s * rate))
        end_frame = min(total, int(round(actual_end_s * rate)))
        if end_frame <= start_frame:
            raise ValueError("Region is empty after rounding to sample frames")
        _check_size(end_frame - start_frame, src.channels)
        src.seek(start_frame)
        data = src.read(end_frame - start_frame, dtype="float32", always_2d=True)
        if data.shape[0] != end_frame - start_frame:
            raise RuntimeError("Unexpected short read from source audio")
        if not np.isfinite(data).all():
            raise ValueError("Source contains non-finite audio samples")
        return data, rate, start_frame, end_frame, total


def _check_size(frames: int, channels: int, limit: int | None = None) -> None:
    if frames * channels > (limit or MAX_SAMPLES):
        raise ValueError("the fragment is too large for one pass at this sample rate; use start_s and end_s, or a 44.1/48 kHz copy")


def _copy_in_pieces(audio: Any, rate: int, marks: Sequence[tuple[int, int]]) -> Any:
    """Time-stretch by copying pieces. ``marks`` = (output frame, source frame) of the points that must meet exactly; between
    them the source position runs evenly. Pitch does not change; equal lengths give an exact copy."""
    import numpy as np

    join, body, reach = (max(8, int(rate * t)) for t in (0.012, 0.040, 0.012))
    total = audio.shape[0]
    mono = audio.mean(axis=1)
    out = np.zeros((marks[-1][0], audio.shape[1]), dtype=np.float32)
    rise = (0.5 - 0.5 * np.cos(np.pi * (np.arange(join, dtype=np.float32) + 0.5) / join))[:, None].astype(np.float32)

    def piece(start: int, length: int) -> Any:
        got = audio[max(0, start) : max(0, min(total, start + length))]
        before = min(length, max(0, -start))
        after = length - before - got.shape[0]
        return np.pad(got, ((before, after), (0, 0))) if before or after else got

    follow = None  # where the source would simply go on
    for (out_a, src_a), (out_b, src_b) in zip(marks, marks[1:]):
        step = (src_b - src_a) / (out_b - out_a)
        at = out_a
        while at < out_b:
            # at most half of the source part, so that no piece holds both its attack and the next one
            size = min(body, out_b - at, max(1, (src_b - src_a) // 2) if step < 1 else body)
            last = max(src_a, src_b - size)  # never read past the next mark: its attack would be heard twice
            wanted = min(last, src_a + int(round((at - out_a) * step)))
            if at > out_a and follow is not None and wanted != follow:
                low, high = max(join, src_a + join + 1, wanted - reach), min(last, wanted + reach)
                if low <= follow <= high:
                    wanted = follow  # still close enough: no join at all
                elif join <= follow <= total and high > low:
                    model = mono[follow - join : follow]
                    field = mono[low - join : high]
                    match = np.correlate(field, model, mode="valid")
                    power = np.concatenate(([0.0], np.cumsum(field.astype(np.float64) ** 2)))
                    energy = np.sqrt(np.maximum(power[join:] - power[:-join], 1e-12))
                    wanted = low + int(np.argmax(match / energy))
            if at and wanted != follow:
                n = min(join, at)
                if at > out_a:
                    n = max(1, min(n, wanted - src_a - 1))  # the attack at the mark itself must not be faded in again
                out[at - n : at] = out[at - n : at] * (1.0 - rise[-n:]) + piece(wanted - n, n) * rise[-n:]
            out[at : at + size] = piece(wanted, size)
            at, follow = at + size, wanted + size
    return out


def _attacks(audio: Any, rate: int) -> list[int]:
    """Frames where the sound starts suddenly: these must not be lost or doubled when pieces are copied."""
    import numpy as np

    hop = max(1, int(rate * 0.004))
    mono = np.abs(audio).max(axis=1)
    count = len(mono) // hop
    level = mono[: count * hop].reshape(count, hop).max(axis=1) if count else np.zeros(0, dtype=np.float32)
    found: list[int] = []
    for k in range(count):
        before = level[max(0, k - 6) : k].max() if k else 0.0
        if level[k] > 0.02 and level[k] > 2.5 * before and (not found or k * hop - found[-1] > int(rate * 0.028)):
            inside = mono[k * hop : (k + 1) * hop]
            found.append(k * hop + int(np.argmax(inside > 0.5 * level[k])))
    return found


def _filter_delay(ffmpeg: str, folder: Path, rate: int, filters: list[str]) -> int:
    """How many frames the filter moves the sound, measured with a single click on its own (the music cannot disturb it)."""
    import numpy as np
    import soundfile as sf

    at = rate // 2
    signal = np.zeros((2 * rate, 1), dtype=np.float32)
    signal[at] = 0.5
    sf.write(str(folder / "click.wav"), signal, rate, subtype="FLOAT", format="WAV")
    _run_ffmpeg_wav(ffmpeg, folder / "click.wav", folder / "click_out.wav", filters)
    energy = sf.read(str(folder / "click_out.wav"), dtype="float32", always_2d=True)[0][:, 0].astype(np.float64) ** 2
    if energy.size == 0 or energy.sum() <= 0:
        raise RuntimeError("the pitch filter returned silence for the test click; use keep=attacks")
    return int(round(float((energy * np.arange(energy.size)).sum() / energy.sum()))) - at


def pitch_shift(
    source: str | Path,
    output: str | Path,
    semitones: float,
    start_s: float = 0.0,
    end_s: float | None = None,
    *,
    fade_in_ms: float = 0.0,
    fade_out_ms: float = 0.0,
    keep: str = "chords",
    force_fallback: bool = False,
) -> dict[str, Any]:
    """Shift pitch by ``semitones`` (-24..24, fractions allowed) keeping duration and tempo identical.

    ``keep="chords"`` (smooth, for chords and full mixes) uses FFmpeg ``rubberband`` when available; ``keep="attacks"`` (drums,
    vocals, single notes; every attack stays exactly in its place), or an FFmpeg without that filter, uses
    a stretch by copied pieces followed by ``asetrate + aresample``. Writes ``output/pitched.wav`` atomically (never overwrites).
    """
    import numpy as np
    import soundfile as sf

    if keep not in ("chords", "attacks"):
        raise ValueError("keep must be chords or attacks")
    if isinstance(semitones, bool) or not isinstance(semitones, (int, float)) or not math.isfinite(semitones):
        raise ValueError("semitones must be finite")
    if not -MAX_SEMITONES <= float(semitones) <= MAX_SEMITONES:
        raise ValueError(f"semitones must be within -{int(MAX_SEMITONES)}..{int(MAX_SEMITONES)}")
    positive(start_s, "start_s", allow_zero=True)
    if end_s is not None:
        positive(end_s, "end_s", allow_zero=False)
    positive(fade_in_ms, "fade_in_ms", allow_zero=True)
    positive(fade_out_ms, "fade_out_ms", allow_zero=True)

    src_path = Path(source).resolve(strict=True)
    ffmpeg = _find_ffmpeg()
    out_dir = Path(output)
    destination = out_dir / "pitched.wav"
    if destination.exists():
        raise FileExistsError("Pitched output already exists")

    before = digest(src_path)
    data, rate, start_frame, end_frame, _total = _read_region_exact(src_path, float(start_s), end_s)
    target_frames = data.shape[0]
    duration_s = target_frames / float(rate)
    if max(fade_in_ms, fade_out_ms) / 1000.0 > duration_s / 2.0:
        raise ValueError("Fade too long for fragment")

    if target_frames < 0.05 * rate:
        raise ValueError("Select at least 0.05 seconds")
    pitch_ratio = 2.0 ** (float(semitones) / 12.0)
    use_rb = keep == "chords" and (not force_fallback) and has_rubberband(ffmpeg)
    if use_rb and target_frames < 0.25 * rate:
        use_rb = False  # too short for the smooth method: the sound would fade away before the end
    method = "ffmpeg rubberband" if use_rb else "copied pieces + ffmpeg asetrate+aresample"

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".audio-pitch-", dir=out_dir) as tmp:
        tmp_dir = Path(tmp)
        staging = tmp_dir / "pitched.wav"
        if float(semitones) == 0.0:
            processed = data
            method = "copy (0 semitones)"
        else:
            in_wav = tmp_dir / "in.wav"
            ff_out = tmp_dir / "ff_out.wav"
            pad = int(0.5 * rate)  # silence around the fragment: the filter's start and end stay outside of it
            if use_rb:
                padded = np.pad(data, ((pad, pad), (0, 0)))
                sf.write(str(in_wav), padded, rate, subtype="FLOAT", format="WAV")
                filters = [_rubberband_filter(1.0, pitch_ratio)]
                skip = pad
            else:
                # longer or shorter first (pitch kept), then played faster or slower
                new_rate = int(round(rate * pitch_ratio))  # the whole number FFmpeg uses: the lengths must follow it
                longer = int(round((target_frames + 2 * pad) * new_rate / rate))
                _check_size(longer, data.shape[1], 2 * MAX_SAMPLES)
                padded = np.pad(data, ((pad, pad), (0, 0)))
                scale = longer / padded.shape[0]
                marks = [(0, 0), *((int(round(k * scale)), k) for k in _attacks(padded, rate)), (longer, padded.shape[0])]
                sf.write(str(in_wav), _copy_in_pieces(padded, rate, marks), rate, subtype="FLOAT", format="WAV")
                filters = [f"asetrate={new_rate}", f"aresample={rate}"]
                skip = pad
            _run_ffmpeg_wav(ffmpeg, in_wav, ff_out, filters)
            processed, out_rate = sf.read(str(ff_out), dtype="float32", always_2d=True)
            if out_rate != rate:
                raise RuntimeError(f"Unexpected output sample rate {out_rate} (expected {rate})")
            if processed.shape[1] != data.shape[1]:
                raise RuntimeError("Output channel count mismatch")
            if use_rb:
                skip += _filter_delay(ffmpeg, tmp_dir, rate, filters)
                missing = skip + target_frames - processed.shape[0]
                if 0 < missing <= pad:
                    processed = np.pad(processed, ((0, missing), (0, 0)))
            if skip < 0 or processed.shape[0] < skip + target_frames:
                raise RuntimeError("FFmpeg returned less audio than it was given; no output published")
            processed = processed[skip : skip + target_frames]

        if fade_in_ms or fade_out_ms:
            processed = _apply_fades(processed, rate, float(fade_in_ms), float(fade_out_ms))
        gain = _fit_level(processed)
        processed = processed * gain
        sf.write(str(staging), processed, rate, subtype="PCM_24", format="WAV")

        measured = sf.info(str(staging))
        if measured.frames != target_frames or measured.samplerate != rate or measured.channels != data.shape[1]:
            raise RuntimeError("Pitched output failed exact sample-count verification")
        if digest(src_path) != before:
            raise RuntimeError("Source changed during processing; result not published")
        output_sha = digest(staging)
        os.link(staging, destination)

    return dict(
        status="pitched",
        path=str(destination.resolve()),
        source=str(src_path),
        source_sha256=before,
        output_sha256=output_sha,
        semitones=float(semitones),
        pitch_ratio=round(pitch_ratio, 8),
        gain_db=round(20 * math.log10(gain), 3),
        source_region_s=[round(start_frame / rate, 6), round(end_frame / rate, 6)],
        sample_rate=rate,
        channels=int(data.shape[1]),
        frames=int(measured.frames),
        expected_frames=int(target_frames),
        duration_s=round(float(measured.duration), 6),
        method=method,
        **({"timing_note": "attacks may move by a few milliseconds (up to about 10 at an octave, 20 at two); keep=attacks holds them exactly"} if use_rb and method.startswith("ffmpeg rubberband") else {}),
        verification="file_and_frame_count",
        musical_acceptance="not_assessed",
        fl_project_changed=False,
    )


def _validate_beats(beats: Sequence[float], duration_s: float, rate: int) -> list[float]:
    if not isinstance(beats, (list, tuple)) or len(beats) < 2:
        raise ValueError("beats must be a list of at least 2 timestamps in seconds")
    if len(beats) > MAX_BEATS:
        raise ValueError(f"beats must contain at most {MAX_BEATS} timestamps")
    clean: list[float] = []
    for idx, val in enumerate(beats):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError(f"beats[{idx}] must be a finite number")
        fv = float(val)
        if fv < 0.0:
            raise ValueError(f"beats[{idx}] must be >= 0")
        if clean and fv <= clean[-1]:
            raise ValueError(f"beats must be strictly increasing (beats[{idx}]={fv} <= {clean[-1]})")
        if fv > duration_s + 1.0 / rate:
            raise ValueError(f"beats[{idx}] ({fv:.4f} s) exceeds source duration ({duration_s:.4f} s)")
        clean.append(fv)
    return clean


def straighten(
    source: str | Path,
    output: str | Path,
    beats: Sequence[float],
    target_bpm: float,
    beats_per_step: float = 1,
    *,
    min_ratio: float = DEFAULT_MIN_RATIO,
    max_ratio: float = DEFAULT_MAX_RATIO,
) -> dict[str, Any]:
    """Put a recording whose tempo drifts onto a steady ``target_bpm`` grid, from the first to the last given beat.

    Every beat lands exactly on its grid frame and the pitch stays. Refuses a beat that would have to be stretched beyond
    ``min_ratio``..``max_ratio``. Writes ``output/straightened.wav`` (never overwrites).
    """
    import numpy as np
    import soundfile as sf

    positive(target_bpm, "target_bpm", allow_zero=False)
    if not 20.0 <= float(target_bpm) <= 300.0:
        raise ValueError("target_bpm must be within 20..300")
    positive(beats_per_step, "beats_per_step", allow_zero=False)
    if not 0.125 <= float(beats_per_step) <= 16.0:
        raise ValueError("beats_per_step must be within 0.125..16")
    positive(min_ratio, "min_ratio", allow_zero=False)
    positive(max_ratio, "max_ratio", allow_zero=False)
    if not (0.25 <= float(min_ratio) < float(max_ratio) <= 4.0):
        raise ValueError("stretch ratio limits must satisfy 0.25 <= min_ratio < max_ratio <= 4.0")
    src_path = Path(source).resolve(strict=True)
    out_dir = Path(output)
    destination = out_dir / "straightened.wav"
    if destination.exists():
        raise FileExistsError("Straightened output already exists")

    before = digest(src_path)
    with sf.SoundFile(str(src_path)) as src:
        rate = int(src.samplerate)
        total = int(len(src))
        channels = int(src.channels)
        duration_s = total / float(rate)
        if total <= 0:
            raise ValueError("Source contains no audio")
        clean_beats = _validate_beats(beats, duration_s, rate)
        if clean_beats[-1] - clean_beats[0] > MAX_REGION_SECONDS:
            raise ValueError(f"Span between first and last beat exceeds {int(MAX_REGION_SECONDS)} seconds")

        target_step_s = float(beats_per_step) * 60.0 / float(target_bpm)
        n_segs = len(clean_beats) - 1
        total_out_s = n_segs * target_step_s
        if total_out_s > MAX_OUTPUT_SECONDS:
            raise ValueError(f"Straightened output ({total_out_s:.2f} s) exceeds {int(MAX_OUTPUT_SECONDS)} seconds")

        ratios: list[float] = []
        src_bounds: list[tuple[int, int]] = []
        tgt_bounds: list[tuple[int, int]] = []
        for i in range(n_segs):
            seg_s = clean_beats[i + 1] - clean_beats[i]
            if seg_s < MIN_SEGMENT_SECONDS:
                raise ValueError(f"Segment {i} is too short ({seg_s:.4f} s < {MIN_SEGMENT_SECONDS} s)")
            ratio = seg_s / target_step_s
            if not (float(min_ratio) - 1e-6 <= ratio <= float(max_ratio) + 1e-6):
                raise ValueError(
                    f"Segment {i} stretch ratio {ratio:.3f} outside allowed [{min_ratio:g}, {max_ratio:g}]"
                )
            ratios.append(ratio)
            a = int(round(clean_beats[i] * rate))
            b = min(total, int(round(clean_beats[i + 1] * rate)))
            if b <= a:
                raise ValueError(f"Segment {i} is empty after sample rounding")
            src_bounds.append((a, b))
            ta = int(round(i * target_step_s * rate))
            tb = int(round((i + 1) * target_step_s * rate))
            tgt_bounds.append((ta, tb))

        # a little real audio on both sides, so that the first and the last piece join to what was there
        first_frame = max(0, src_bounds[0][0] - rate // 4)
        last_frame = min(total, src_bounds[-1][1] + rate // 4)
        expected_frames = tgt_bounds[-1][1]
        _check_size(max(last_frame - first_frame, expected_frames), channels)
        src.seek(first_frame)
        full_data = src.read(last_frame - first_frame, dtype="float32", always_2d=True)
        if not np.isfinite(full_data).all():
            raise ValueError("Source contains non-finite audio samples")

    marks = [(ta, a - first_frame) for (a, _b), (ta, _tb) in zip(src_bounds, tgt_bounds)]
    marks.append((expected_frames, src_bounds[-1][1] - first_frame))
    canvas = _copy_in_pieces(full_data, rate, marks)
    method = "copied pieces (WSOLA), exact at every beat"

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".audio-straighten-", dir=out_dir) as tmp:
        tmp_dir = Path(tmp)
        staging = tmp_dir / "straightened.wav"
        gain = _fit_level(canvas)
        sf.write(str(staging), canvas * gain, rate, subtype="PCM_24", format="WAV")
        measured = sf.info(str(staging))
        if measured.frames != expected_frames or measured.samplerate != rate or measured.channels != channels:
            raise RuntimeError("Straightened output failed exact sample-count verification")
        if digest(src_path) != before:
            raise RuntimeError("Source changed during processing; result not published")
        output_sha = digest(staging)
        os.link(staging, destination)

    return dict(
        status="straightened",
        path=str(destination.resolve()),
        source=str(src_path),
        source_sha256=before,
        output_sha256=output_sha,
        target_bpm=float(target_bpm),
        beats_per_step=float(beats_per_step),
        gain_db=round(20 * math.log10(gain), 3),
        input_beats=len(clean_beats),
        segments={
            "count": n_segs,
            "min_ratio": round(min(ratios), 4),
            "max_ratio": round(max(ratios), 4),
            "target_step_s": round(target_step_s, 6),
        },
        sample_rate=rate,
        channels=channels,
        frames=int(measured.frames),
        expected_frames=int(expected_frames),
        duration_s=round(float(measured.duration), 6),
        method=method,
        verification="file_and_frame_count",
        musical_acceptance="not_assessed",
        fl_project_changed=False,
    )
