"""Per-bar technical measurements of a rendered WAV.

Same maths as ``projects/m1-eight-bars/measure.py``. numpy is required for the
analysis; soundfile is used when installed, otherwise the stdlib ``wave``
module reads 16/24-bit PCM. These are technical numbers, not a musical verdict.
"""
from __future__ import annotations

import hashlib
import io
import wave
from pathlib import Path

SILENT_BAR_DB = -60.0
CLIP_LEVEL = 0.999
DB_FLOOR = 1e-9
BANDS = (("sub_20_60", 20, 60), ("bass_60_250", 60, 250),
         ("mid_250_4k", 250, 4000), ("high_4k_up", 4000, 20000))


def _numpy():
    try:
        import numpy
    except ImportError as exc:
        raise RuntimeError("measure needs numpy, which is not installed") from exc
    return numpy


def _read_wav(np, data: bytes, path: Path):
    """Decode WAV bytes: (samples as float array shaped (frames, channels), sample rate)."""
    try:
        import soundfile
    except ImportError:
        return _read_pcm_wave(np, data, path)
    samples, rate = soundfile.read(io.BytesIO(data), always_2d=True)
    return samples, rate


def _read_pcm_wave(np, data: bytes, path: Path):
    """Stdlib fallback: 16- and 24-bit PCM only. ``path`` is only used in messages."""
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            channels, width, rate = handle.getnchannels(), handle.getsampwidth(), handle.getframerate()
            raw = handle.readframes(handle.getnframes())
    except wave.Error as exc:
        raise RuntimeError(f"{path}: soundfile is not installed and wave cannot read it ({exc}); "
                           "float WAV needs soundfile") from exc
    if width == 2:
        values = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    elif width == 3:
        packed = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        ints = packed[:, 0] | (packed[:, 1] << 8) | (packed[:, 2] << 16)
        ints = np.where(ints >= 1 << 23, ints - (1 << 24), ints)
        values = ints.astype(np.float64) / (1 << 23)
    else:
        raise RuntimeError(f"{path}: sample width {width} bytes needs soundfile, which is not installed")
    return values.reshape(-1, channels), rate


def _db(np, value: float) -> float:
    return round(float(20 * np.log10(max(value, DB_FLOOR))), 1)


def _bar_row(np, index: int, segment, rate: int, channels) -> dict:
    """One bar. ``segment`` is the mono downmix (levels, bands); ``channels`` the same frames, all channels (peak)."""
    spectrum = np.abs(np.fft.rfft(segment * np.hanning(len(segment)))) ** 2
    freqs = np.fft.rfftfreq(len(segment), 1 / rate)
    row = {"bar": index, "rms_db": _db(np, float(np.sqrt((segment ** 2).mean()))),
           "peak_db": _db(np, float(np.abs(channels).max())),
           "mono_peak_db": _db(np, float(np.abs(segment).max()))}
    for name, low, high in BANDS:
        energy = spectrum[(freqs >= low) & (freqs < high)].sum()
        row[name] = _db(np, float(np.sqrt(energy) / len(segment) * 2))
    return row


def measure_wav(path: str | Path, bpm: float, bars: int, beats_per_bar: float = 4.0) -> dict:
    """Measure a WAV: overall levels, clipping, per-bar bands and silent bars.

    Bars are ``240 / bpm`` seconds (4/4). ``silent_bars`` lists bars within the
    expected music length whose RMS is below -60 dB. ``peak_db`` (overall and per bar) is the true maximum
    absolute sample over ALL channels; ``mono_peak_db`` is the peak of the mono downmix (mean of the channels),
    which can be lower. ``rms_db`` and the band levels are of the mono downmix. ``clipped_samples`` counts samples
    at or above 0.999 in every channel. ``tail`` describes the audio after the declared ``bars``: ``seconds``,
    mono ``rms_db`` and ``silent`` (below -60 dB), so a quiet tail is visible although ``bars`` does not limit
    ``bars`` (the per-bar rows cover the whole file).
    """
    np = _numpy()
    path = Path(path)
    data = path.read_bytes()  # one read: the hash and the samples describe the same bytes
    samples, rate = _read_wav(np, data, path)
    mono = samples.mean(axis=1)
    frames_per_bar = rate * 60 * beats_per_bar / bpm      # not rounded: each boundary is rounded on its own
    edges = [0]
    while edges[-1] < len(mono):
        edges.append(int(round(len(edges) * frames_per_bar)))
    rows = [_bar_row(np, i + 1, mono[start:end], rate, samples[start:end])
            for i, (start, end) in enumerate(zip(edges, edges[1:]))]
    tail_mono = mono[int(round(bars * frames_per_bar)):]
    tail_rms = _db(np, float(np.sqrt((tail_mono ** 2).mean()))) if len(tail_mono) else None
    tail = {"seconds": round(len(tail_mono) / rate, 3), "rms_db": tail_rms,
            "silent": tail_rms is not None and tail_rms < SILENT_BAR_DB}
    return {
        "sample_rate": int(rate), "channels": int(samples.shape[1]),
        "duration_s": round(len(mono) / rate, 3), "expected_music_s": round(bars * 60 * beats_per_bar / bpm, 3),
        "sha256": hashlib.sha256(data).hexdigest(),
        "clipped_samples": int((np.abs(samples) >= CLIP_LEVEL).sum()),
        "peak_db": _db(np, float(np.abs(samples).max())) if len(mono) else _db(np, 0.0),
        "mono_peak_db": _db(np, float(np.abs(mono).max())) if len(mono) else _db(np, 0.0),
        "rms_db": _db(np, float(np.sqrt((mono ** 2).mean()))) if len(mono) else _db(np, 0.0),
        "tail": tail, "bars": rows,
        "silent_bars": [row["bar"] for row in rows if row["bar"] <= bars and row["rms_db"] < SILENT_BAR_DB],
    }
