"""Local ONNX models for two read-only readings: beats and bar starts (Beat This!), sounding pitches (Basic Pitch).

The model files lie in data/models with their licences; nothing is ever downloaded and a file is loaded only with the expected sha256.
numpy, scipy and onnxruntime are imported inside functions, so ``doctor`` can ask what is missing on a bare installation.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import threading
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

HASHES = {
    "beat_this_small0.onnx": "1dbbac9e2410debf083d4002f2c2b12b61a42b3cde9b0f6fb27cc9e1b61e7517",
    "mel-filterbank.bin": "1ee975d96f44ccf2c3bfe37825c1c1f0b089f5703c7a12a84b1f0a3bce004533",
    "nmp.onnx": "2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec",
}
FILES = {"beats": ("beat_this_small0.onnx", "mel-filterbank.bin"), "chords": ("nmp.onnx",)}
PACKAGED = Path(__file__).with_name("data") / "models"
RATE = 22050
MAX_SECONDS = 600
# Beat This!: 50 spectrogram frames per second, read in overlapping pieces
_N_FFT, _HOP, _MELS = 1024, 441, 128
_CHUNK, _BORDER = 1500, 6
# Basic Pitch: windows of just under 2 s that overlap by 30 frames
_BP_HOP, _BP_WINDOW, _BP_OVERLAP = 256, 22050 * 2 - 256, 30

_sessions: dict[str, tuple[tuple, Any]] = {}
_lock = threading.Lock()


def model_dir(root: Path | None) -> Path | None:
    """FL_EAR_MODELS, a folder of the workspace's own, else the files that come with the program."""
    given = os.environ.get("FL_EAR_MODELS", "").strip()
    if given:
        return Path(given)
    own = Path(root) / "state" / "ear-models" if root is not None else None
    return own if own is not None and own.is_dir() else PACKAGED


@lru_cache(maxsize=16)
def _digest(path: str, size: int, mtime_ns: int) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _lacks(folder: Path | None, name: str) -> str | None:
    """Why the model file cannot be used, or None."""
    label = f"the model file {name}"
    if folder is None:
        return label
    try:
        path = folder / name
        stat = path.stat()
        if _digest(str(path), stat.st_size, stat.st_mtime_ns) == HASHES[name]:
            return None
    except OSError:
        return label
    return label + " (the file there is not the expected one: its sha256 differs)"


@lru_cache(maxsize=1)
def _runtime_lacks() -> list[str]:
    if not importlib.util.find_spec("onnxruntime"):
        return ["the Python package onnxruntime"]
    try:
        importlib.import_module("onnxruntime")
    except ImportError:   # Windows without the C++ runtime that most programs bring along
        return ["the free Microsoft Visual C++ Redistributable (x64)"]
    return []


def available(root: Path | None) -> dict:
    """What is missing for each reading; an empty list means it can run now."""
    runtime = _runtime_lacks()
    folder = model_dir(root)
    return {part: runtime + [why for name in names if (why := _lacks(folder, name))] for part, names in FILES.items()}


def _verified(root: Path | None, name: str) -> Path:
    folder = model_dir(root)
    why = _lacks(folder, name)
    if why:
        raise RuntimeError("missing: " + why)
    return folder / name


def _session(root: Path | None, name: str) -> Any:
    path = _verified(root, name)
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    with _lock:
        held = _sessions.get(name)
        if held is None or held[0] != key:
            import onnxruntime
            options = onnxruntime.SessionOptions()
            # few threads: the user may be making music at the same time
            options.intra_op_num_threads = max(1, min(4, (os.cpu_count() or 2) // 2))
            options.log_severity_level = 3
            _sessions[name] = held = (key, onnxruntime.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"]))
    return held[1]


def _resampled(mono: np.ndarray, rate: int) -> np.ndarray:
    import numpy as np
    from scipy import signal
    sound = np.asarray(mono)
    if sound.ndim == 2:
        sound = sound.mean(axis=1)
    sound = sound[:int(MAX_SECONDS * rate)]
    if int(rate) != RATE and sound.size:
        common = int(np.gcd(int(rate), RATE))
        sound = signal.resample_poly(sound, RATE // common, int(rate) // common)
    return np.asarray(sound, dtype=np.float32)


def _log_mel(sound: np.ndarray, bank: np.ndarray) -> np.ndarray:
    """(frames, 128): centred magnitude STFT scaled by 1/sqrt(n_fft), mel filters, log1p(1000 x)."""
    import numpy as np
    from scipy import signal
    padded = np.pad(sound, _N_FFT // 2, mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(padded, _N_FFT)[::_HOP]
    window = signal.get_window("hann", _N_FFT).astype(np.float32)
    out = np.empty((len(frames), _MELS), dtype=np.float32)
    for at in range(0, len(frames), 2000):
        magnitude = np.abs(np.fft.rfft(frames[at:at + 2000] * window, axis=1)) / np.sqrt(_N_FFT)
        out[at:at + 2000] = np.log1p(1000.0 * (magnitude @ bank))
    return out


def _beat_logits(session: Any, spect: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Beat and downbeat logits per frame; where pieces overlap the earlier one wins."""
    import numpy as np
    total = len(spect)
    starts = list(range(-_BORDER, total - _BORDER, _CHUNK - 2 * _BORDER))
    if total > _CHUNK - 2 * _BORDER:
        starts[-1] = total - (_CHUNK - _BORDER)
    entry = session.get_inputs()[0]
    names = [o.name for o in session.get_outputs()]
    down = next((i for i, name in enumerate(names) if "down" in name.lower()), 1)
    order = [names[1 - down], names[down]]
    out = np.full((2, total), -1000.0, dtype=np.float32)
    for start in reversed(starts):
        piece = spect[max(start, 0):min(start + _CHUNK, total)]
        left, right = max(0, -start), max(0, min(_BORDER, start + _CHUNK - total))
        piece = np.pad(piece, ((left, right), (0, 0)))
        length = len(piece)
        if length < _CHUNK:   # the graph takes whole pieces only
            piece = np.pad(piece, ((0, _CHUNK - length), (0, 0)))
        answers = session.run(order, {entry.name: piece[None]})
        inner = slice(start + _BORDER, min(start + length - _BORDER, total))
        for row, answer in enumerate(answers):
            out[row, inner] = np.asarray(answer).reshape(-1)[_BORDER:_BORDER + inner.stop - inner.start]
    return out[0], out[1]


def _peak_times(logits: np.ndarray) -> np.ndarray:
    """Seconds of the local maxima above 0 (within +-70 ms); neighbouring frames are one peak."""
    import numpy as np
    from scipy import ndimage
    top = ndimage.maximum_filter1d(logits, 7, mode="constant", cval=-1000.0)
    peaks: list[float] = []
    count = 0
    for frame in np.flatnonzero((logits == top) & (logits > 0)):
        if peaks and frame - peaks[-1] <= 1:
            count += 1
            peaks[-1] += (frame - peaks[-1]) / count
        else:
            peaks.append(float(frame))
            count = 1
    return np.asarray(peaks, dtype=np.float64) * _HOP / RATE


def hear_beats(mono: np.ndarray, rate: int, root: Path | None) -> tuple[np.ndarray, np.ndarray]:
    """(beats_s, downbeats_s) as the model hears them; at most the first 600 s."""
    import numpy as np
    bank = np.frombuffer(_verified(root, "mel-filterbank.bin").read_bytes(), dtype="<f4").reshape(_N_FFT // 2 + 1, _MELS)
    session = _session(root, "beat_this_small0.onnx")
    sound = _resampled(mono, rate)
    if sound.size < 2:
        return np.zeros(0), np.zeros(0)
    beat, down = _beat_logits(session, _log_mel(sound, bank))
    beats, downbeats = _peak_times(beat), _peak_times(down)
    if beats.size and downbeats.size:   # a bar starts on a beat
        downbeats = np.unique(beats[np.argmin(np.abs(downbeats[:, None] - beats[None, :]), axis=1)])
    return beats, downbeats


def _from_zero(position: float, step: float) -> float:
    """The earliest grid position >= 0; one just before the start (within 50 ms) is the start."""
    position %= step
    return 0.0 if step - position <= 0.05 else position


def _bar_phase(downbeats: np.ndarray, first_beat_s: float, period_s: float, beats_per_bar: int) -> tuple[float | None, float]:
    """(first downbeat, share of all heard downbeats that vote for it); a downbeat off the grid does not vote."""
    import numpy as np
    steps = (downbeats - first_beat_s) / period_s
    index = np.rint(steps)
    on_grid = np.abs(steps - index) < 0.25
    if not on_grid.any():
        return None, 0.0
    votes = np.bincount(np.mod(index[on_grid], beats_per_bar).astype(int), minlength=beats_per_bar)
    winner = int(np.argmax(votes))
    return _from_zero(first_beat_s + winner * period_s, period_s * beats_per_bar), float(votes[winner]) / len(downbeats)


def _mean_phasor(beats: np.ndarray, periods: np.ndarray) -> np.ndarray:
    import numpy as np
    return np.concatenate([np.exp(2j * np.pi * beats[None, :] / periods[at:at + 256, None]).mean(axis=1)
                           for at in range(0, len(periods), 256)])


def straight_grid(beats: Any, downbeats: Any, duration_s: float, beats_per_bar: int) -> dict | None:
    """One steady tempo through the heard beats; None with fewer than 8 beats.

    ``agreement`` is the resultant length of the beats' phases: 1 = all on one grid, near 0 = no steady beat.
    """
    import numpy as np
    beats = np.sort(np.asarray(beats, dtype=np.float64))
    beats = beats[beats <= duration_s + 0.1]
    downbeats = np.asarray(downbeats, dtype=np.float64)
    downbeats = downbeats[downbeats <= duration_s + 0.1]
    if beats.size < 8:
        return None
    rough = float(np.median(np.diff(beats)))
    if rough <= 0:
        return None
    periods = np.arange(rough * 0.95, rough * 1.05, 0.00005)
    best = float(periods[np.argmax(np.abs(_mean_phasor(beats, periods)))])
    periods = np.arange(best - 0.00005, best + 0.00005, 0.000001)
    phasors = _mean_phasor(beats, periods)
    at = int(np.argmax(np.abs(phasors)))
    period = float(periods[at])
    first = _from_zero(float(np.angle(phasors[at])) / (2 * np.pi) * period, period)
    downbeat, share = _bar_phase(downbeats, first, period, beats_per_bar)
    return {"bpm": 60.0 / period, "period_s": period, "first_beat_s": first, "first_downbeat_s": downbeat,
            "agreement": float(np.abs(phasors[at])), "bar_votes": share, "beats_heard": int(beats.size),
            "downbeats_heard": int(downbeats.size)}


def change_octave(grid: dict, downbeats: Any, factor: float, beats_per_bar: int) -> dict:
    """The grid at double (``factor`` 2) or half (0.5) tempo; halving keeps the beats on which the heard downbeats fall."""
    import numpy as np
    downbeats = np.asarray(downbeats, dtype=np.float64)
    period, first = grid["period_s"], grid["first_beat_s"]
    if factor < 1 and downbeats.size:
        odd = np.mod(np.rint((downbeats - first) / period), 2)
        if np.mean(odd) > 0.5:
            first += period
    period /= factor
    first = _from_zero(first, period)
    downbeat, share = _bar_phase(downbeats, first, period, beats_per_bar)
    return {**grid, "bpm": 60.0 / period, "period_s": period, "first_beat_s": first, "first_downbeat_s": downbeat, "bar_votes": share}


def pitch_activity(mono: np.ndarray, rate: int, root: Path | None) -> tuple[np.ndarray, np.ndarray]:
    """(times_s, activations [n, 88]) of the notes sounding; column q is MIDI q + 21; at most the first 600 s."""
    import numpy as np
    session = _session(root, "nmp.onnx")
    sound = _resampled(mono, rate)
    padded = np.concatenate([np.zeros(_BP_OVERLAP * _BP_HOP // 2, dtype=np.float32), sound])
    name = session.get_inputs()[0].name
    edge, hop = _BP_OVERLAP // 2, _BP_WINDOW - _BP_OVERLAP * _BP_HOP
    pieces, times = [], []
    for start in range(0, len(padded), hop):
        window = padded[start:start + _BP_WINDOW]
        window = np.pad(window, (0, _BP_WINDOW - len(window)))
        # "StatefulPartitionedCall:1" is the note output (the others: contour and onset)
        notes = session.run(["StatefulPartitionedCall:1"], {name: window[None, :, None]})[0]
        pieces.append(np.asarray(notes)[0, edge:-edge])
        # a window gives slightly more frames than its hop is long, so each one is timed from its own start
        times.append((start + np.arange(len(pieces[-1])) * _BP_HOP) / RATE)
    clock = np.concatenate(times)
    later = np.minimum.accumulate(np.append(clock[1:], np.inf)[::-1])[::-1]
    inside = (clock < len(sound) / RATE) & (clock < later)   # where two windows meet, the later one counts
    return clock[inside], np.concatenate(pieces)[inside]


def pitch_classes(times: np.ndarray, frames: np.ndarray, start_s: float, end_s: float) -> np.ndarray:
    """12 pitch classes (C first) of the notes from MIDI 36 up that sound in [start_s, end_s), the strongest = 1."""
    import numpy as np
    part = frames[(times >= start_s) & (times < end_s)]
    energy = (np.where(part < 0.3, 0.0, part).astype(np.float64) ** 2).sum(axis=0)
    low = 36 - 21
    classes = np.bincount((np.arange(low, 88) + 21) % 12, weights=energy[low:], minlength=12)
    top = float(classes.max())
    return classes / top if top > 0 else classes
