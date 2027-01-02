"""Beat-grid estimation and monophonic transcription (read-only, pure numpy/scipy).

Reuses the vendored ``fl_studio.audio`` loader and estimators without modifying them
(docs/VENDORED.md). Measurements describe a decoded file only; they never modify FL
Studio or write audio/MIDI files. A beat is always a quarter note, matching ``midi``.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import numpy as np
from scipy import ndimage, signal

from . import open_ear

# Thresholds calibrated on synthetic signals (see the test suite),
# not tuned on any specific song.
ROLE_RANGES_HZ: dict[str, tuple[float, float]] = {
    "auto": (55.0, 1760.0),
    "bass": (30.0, 300.0),
    "lead": (110.0, 1760.0),
}
SUB_FMIN_HZ = 20.0            # the bass role goes down to here when the recording has tones below 30 Hz
SUB_MIN_LEVEL = 0.2          # a tone below 30 Hz against the strongest one at 30-300 Hz (-14 dB)
SUB_MIN_SHARE = 0.2          # of the sounding time
DEFAULT_MAX_SECONDS_GRID = 180.0
DEFAULT_MAX_SECONDS_MONO = 120.0
UNCERTAIN_NOTE_THRESHOLD = 0.58
PHASE_HIGH_SCORE = 0.45
PHASE_MEDIUM_SCORE = 0.24
PHASE_HIGH_ACTIVE_SHARE = 0.50
PHASE_MEDIUM_ACTIVE_SHARE = 0.30
DOWNBEAT_HIGH_MARGIN = 0.22
DOWNBEAT_MEDIUM_MARGIN = 0.10
FULL_MIX_BAND_RATIO = 0.03
POLYPHONY_SECOND_PEAK_DB = -14.0
POLYPHONY_FRAME_SHARE = 0.30
REPEAT_RISE_RATIO = 1.5      # +3.5 dB within REPEAT_RISE_S inside one held pitch = the same note struck again
REPEAT_RISE_S = 0.025
GRID_REPEAT_MIN_SCORE = 0.71  # held synthetic sounds reach 0.65, real repeated bass notes 0.75 and more
GRID_REPEAT_MIN_PLACES = 12
GRID_MIN_STRIKE = 0.11         # strike signal of a typical note: real lines 0.16 and more, tremolo and vibrato in time with the grid mostly below 0.1
GRID_SURE_SHARE = 0.6          # share of grid places struck above everything between them: real lines 0.75-1.0, held sounds up to 0.27
GRID_FITTED_SHARE = 0.4        # the same for the detector fitted to the recording, without the strongest of the four places in a beat:
                               # real lines 0.42-1.0, held sounds up to 0.36
FITTED_MIN_STRIKE = 0.35        # a strike against the strong ones of the same recording
FITTED_MAX_SCORE = 0.97         # smooth real lines 0.77-0.96, an exactly repeating test tone up to 1.0
FITTED_MIN_RISE = 0.6          # log units, mean of the three clearest signs: new notes 0.69 and more, a 40 % tremolo up to 0.55
FITTED_MIN_SPREAD = 0.1         # log units: smaller changes are arithmetic, not notes, and are not blown up
CELL_PITCH_MAX_ERROR = 0.25    # how far one struck note may be from a repeating wave to have its pitch read alone
WEAK_STRIKE = 0.35              # of a typical strike in the recording: below it a repeat of the same pitch needs a clear rise of the level
DOUBTFUL_STRIKE = 0.45          # up to here a repeat of the same pitch counts only when the level rises
OCTAVE_ODD_DROP = 0.35          # the odd partials of a note against the usual share at that pitch in the same recording
OCTAVE_CLEAR_SHARE = 0.85       # only where the odd partials rule: elsewhere a moving filter changes them as much
OCTAVE_MIN_NOTES = 4            # notes read at one pitch before its usual share is known
SNAP_TO_START_S = 0.03          # a grid this little before the file start begins with the file
MAX_NOTES = 4096


class TranscriptionRefused(Exception):
    """Structured refusal raised before returning unreliable transcription output."""

    def __init__(self, code: str, message: str, **details: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _onset_time_offset_s(rate: int) -> float:
    """Exact center time (in seconds) of index 0 of ``music_analysis._onset_envelope`` (diff of unpadded STFT)."""
    nperseg = 2048 if rate >= 16000 else 1024
    hop = nperseg // 4
    # Frame 0 is centered at nperseg/2; np.diff shifts index 0 to frame 1 (+hop).
    return (nperseg * 0.5 + hop) / float(rate)


def _low_band_onset_envelope(mono: np.ndarray, rate: int, target_hop_s: float) -> tuple[np.ndarray, float]:
    """Sub/kick-band (20-160 Hz) spectral-flux onset envelope aligned to ``target_hop_s``."""
    nperseg = 2048 if rate >= 16000 else 1024
    hop = max(1, int(round(target_hop_s * rate)))
    if len(mono) < nperseg * 2:
        return np.zeros(0, dtype=np.float64), hop / rate
    freqs, _times, spec = signal.stft(
        mono, fs=rate, window="hann", nperseg=nperseg, noverlap=max(0, nperseg - hop),
        boundary=None, padded=False,
    )
    band = (freqs >= 20.0) & (freqs <= 160.0)
    if not np.any(band):
        return np.zeros(spec.shape[1], dtype=np.float64), hop / rate
    mag = np.log1p(100.0 * np.abs(spec[band]))
    flux = np.sum(np.maximum(np.diff(mag, axis=1), 0.0), axis=0)
    if flux.size < 3:
        return flux.astype(np.float64), hop / rate
    kernel = min(31, flux.size if flux.size % 2 else flux.size - 1)
    floor = signal.medfilt(flux, kernel_size=max(3, kernel)) if kernel >= 3 else 0.0
    env = np.maximum(flux - floor, 0.0)
    scale = float(np.percentile(env, 95)) if np.any(env) else 0.0
    if scale > 0:
        env /= scale
    return env.astype(np.float64), hop / rate


def _spectral_change_envelope(mono: np.ndarray, rate: int, target_hop_s: float) -> np.ndarray:
    """Mid/harmonic spectral novelty (160-4000 Hz) to spot bar-boundary chord/bass changes."""
    nperseg = 2048 if rate >= 16000 else 1024
    hop = max(1, int(round(target_hop_s * rate)))
    if len(mono) < nperseg * 2:
        return np.zeros(0, dtype=np.float64)
    freqs, _times, spec = signal.stft(
        mono, fs=rate, window="hann", nperseg=nperseg, noverlap=max(0, nperseg - hop),
        boundary=None, padded=False,
    )
    band = (freqs >= 160.0) & (freqs <= 4000.0)
    if not np.any(band):
        return np.zeros(0, dtype=np.float64)
    mag = np.abs(spec[band])
    col_norm = np.linalg.norm(mag, axis=0, keepdims=True) + 1e-12
    chroma_like = mag / col_norm
    diff = np.linalg.norm(np.diff(chroma_like, axis=1), axis=0)
    scale = float(np.percentile(diff, 95)) if diff.size and np.any(diff) else 0.0
    if scale > 0:
        diff /= scale
    return diff.astype(np.float64)


def _sample_env(
    env: np.ndarray, hop_s: float, times_s: np.ndarray, radius_s: float = 0.025, offset_s: float = 0.0
) -> np.ndarray:
    """Local max-pooled envelope samples around each timestamp (handles small jitter and STFT offset)."""
    if env.size == 0 or times_s.size == 0:
        return np.zeros(times_s.size, dtype=np.float64)
    rad = max(0, int(round(radius_s / hop_s)))
    centers = np.rint((times_s - offset_s) / hop_s).astype(int)
    out = np.zeros(times_s.size, dtype=np.float64)
    n = env.size
    for i, c in enumerate(centers):
        lo = max(0, c - rad)
        hi = min(n, c + rad + 1)
        if hi > lo:
            out[i] = float(np.max(env[lo:hi]))
    return out


def _refine_bpm_and_phase(
    env: np.ndarray, hop_s: float, offset_s: float, rough_bpm: float, duration_s: float
) -> tuple[float, float, float, float, Literal["high", "medium", "low"]]:
    """Refine quantized lag BPM (±2%) and beat phase together against the onset envelope."""
    if env.size < 8 or rough_bpm <= 0 or float(np.max(env, initial=0.0)) < 1e-6:
        return rough_bpm, 0.0, 0.0, 0.0, "low"
    # Fast coarse phase search at rough_bpm.
    def _best_phase_for(bpm: float, n_ph: int = 48, rad_s: float = 0.018) -> tuple[float, float, float]:
        period = 60.0 / bpm
        phases = np.linspace(0.0, period, n_ph, endpoint=False)
        n_b = max(1, int(math.floor((duration_s - period) / period)) + 1)
        b_idx = np.arange(n_b, dtype=np.float64) * period
        vals = np.array([float(np.mean(_sample_env(env, hop_s, phi + b_idx, radius_s=rad_s, offset_s=offset_s))) for phi in phases])
        idx = int(np.argmax(vals))
        return float(phases[idx]), float(vals[idx]), float(np.median(vals))

    # Refine BPM using narrow-window max-pooled phase score so true tempo beats quantized STFT lag.
    span = max(1.0, rough_bpm * 0.04)
    bpm_grid = np.linspace(max(20.0, rough_bpm - span), min(300.0, rough_bpm + span), 25)
    best_bpm, best_score = rough_bpm, -1.0
    for cand_bpm in bpm_grid:
        _ph, sc, _med = _best_phase_for(float(cand_bpm), n_ph=32, rad_s=0.012)
        if sc > best_score:
            best_score = sc
            best_bpm = float(cand_bpm)
    # Fine BPM + phase around best_bpm.
    fine_bpms = np.linspace(max(20.0, best_bpm - span / 8.0), min(300.0, best_bpm + span / 8.0), 13)
    best_phi = 0.0
    for cand_bpm in fine_bpms:
        ph, sc, _med = _best_phase_for(float(cand_bpm), n_ph=48, rad_s=0.012)
        if sc > best_score:
            best_score = sc
            best_bpm = float(cand_bpm)
            best_phi = ph

    period_s = 60.0 / best_bpm
    n_phases = max(36, min(120, int(round(period_s / 0.005))))
    phases = np.linspace(0.0, period_s, n_phases, endpoint=False)
    n_beats = max(1, int(math.floor((duration_s - period_s) / period_s)) + 1)
    beat_idx = np.arange(n_beats, dtype=np.float64) * period_s
    scores = np.array([float(np.mean(_sample_env(env, hop_s, phi + beat_idx, radius_s=0.016, offset_s=offset_s))) for phi in phases])
    best_idx = int(np.argmax(scores))
    best_phi = float(phases[best_idx])
    median_score = float(np.median(scores))
    step = period_s / n_phases
    fine = np.linspace(max(0.0, best_phi - step), min(period_s, best_phi + step), 13)
    fine_scores = [float(np.mean(_sample_env(env, hop_s, phi + beat_idx, radius_s=0.016, offset_s=offset_s))) for phi in fine]
    fine_best = int(np.argmax(fine_scores))
    best_phi = float(fine[fine_best]) % period_s
    final_score = float(fine_scores[fine_best])

    contrast = max(0.0, (final_score - median_score) / (final_score + 1e-9))
    hit_samples = _sample_env(env, hop_s, best_phi + beat_idx, radius_s=0.025, offset_s=offset_s)
    onset_thresh = max(0.15, float(np.percentile(env, 70)))
    active_share = float(np.mean(hit_samples >= onset_thresh)) if hit_samples.size else 0.0
    far_mask = np.minimum(np.abs(phases - best_phi), period_s - np.abs(phases - best_phi)) > period_s * 0.20
    rival_score = float(np.max(scores[far_mask])) if np.any(far_mask) else 0.0
    peak_margin = max(0.0, (final_score - rival_score) / (final_score + 1e-9))

    phase_score = round(max(0.0, min(1.0, 0.50 * contrast + 0.50 * peak_margin)), 4)
    if phase_score >= PHASE_HIGH_SCORE and active_share >= PHASE_HIGH_ACTIVE_SHARE:
        conf: Literal["high", "medium", "low"] = "high"
    elif phase_score >= PHASE_MEDIUM_SCORE and active_share >= PHASE_MEDIUM_ACTIVE_SHARE:
        conf = "medium"
    else:
        conf = "low"
    return round(best_bpm, 3), best_phi, phase_score, round(active_share, 4), conf


def _fit_grid(env: np.ndarray, hop_s: float, offset_s: float, bpm: float, phase_s: float,
              duration_s: float, snap: bool = True) -> tuple[float, float]:
    """Least-squares tempo and phase through the onsets found near the grid beats.

    A search over a few tempo values leaves an error that adds up over minutes; the straight line through all beat
    onsets does not. Returns the input when too few onsets support a line or the line leaves the search range."""
    period = 60.0 / bpm
    reach = max(1, int(round(min(0.06, period * 0.15) / hop_s)))
    floor = max(0.15, float(np.percentile(env, 70)))
    index, times = [], []
    for k in range(int(max(0.0, duration_s - phase_s) / period) + 1):
        centre = int(round((phase_s + k * period - offset_s) / hop_s))
        lo, hi = max(1, centre - reach), min(env.size - 1, centre + reach + 1)
        if hi <= lo:
            continue
        i = lo + int(np.argmax(env[lo:hi]))
        a, b, c = float(env[i - 1]), float(env[i]), float(env[i + 1])
        if b < floor or b < a or b < c:
            continue
        bend = a - 2.0 * b + c
        index.append(k)
        times.append(offset_s + (i + (0.5 * (a - c) / bend if bend else 0.0)) * hop_s)
    x, y = np.array(index, dtype=np.float64), np.array(times)
    for _ in range(3):
        if x.size < 8 or x[-1] - x[0] < 8:
            return bpm, phase_s
        slope, start = np.polyfit(x, y, 1)
        error = np.abs(y - (start + slope * x))
        keep = error <= max(0.008, 2.5 * float(np.median(error)))
        if keep.all():
            break
        x, y = x[keep], y[keep]
    if x.size < 8 or not 0.98 <= slope / period <= 1.02:
        return bpm, phase_s
    phase = float(start) % float(slope)
    if snap and slope - phase < SNAP_TO_START_S:      # an onset a few ms before the file start is the first beat, not the last of a period
        phase = 0.0
    return round(60.0 / float(slope), 3), phase


def _attack_phase(mono: np.ndarray, rate: int, env: np.ndarray, hop_s: float, offset_s: float, bpm: float, phase_s: float,
                  duration_s: float) -> tuple[float, float] | None:
    """(tempo, beat phase) moved to the attack of the hits, read from the waveform.

    The onset envelopes see 93 ms at once, and the low tone of a kick with a falling pitch swells only 30-40 ms after the hit.
    Around every beat the moment is taken when the fast part of the sound first reaches half of its local peak. The grid moves
    only when most beats lie on one straight line; soft sounds do not, and a sound that only
    swells later than the envelopes say is no attack: None."""
    period = 60.0 / bpm
    fitted_bpm, fitted = _fit_grid(env, hop_s, offset_s, bpm, phase_s, duration_s, snap=False)
    shift = (fitted - phase_s + period / 2.0) % period - period / 2.0
    near = shift if abs(fitted_bpm / bpm - 1.0) <= 0.0005 and abs(shift) <= 0.06 else 0.0
    fast = np.abs(np.diff(mono.astype(np.float64), prepend=float(mono[0]) if len(mono) else 0.0))
    reach = min(0.03, period / 12.0)
    beats = int(max(0.0, duration_s - phase_s) / period) + 1
    parts = []
    for k in range(beats):
        centre = phase_s + near + k * period
        lo, hi = int((centre - reach) * rate), int((centre + reach) * rate)
        if lo < 0 or hi > fast.size:
            continue
        part = fast[lo:hi]
        peak = float(np.max(part, initial=0.0))
        if peak > 0.0:
            parts.append((k, part, peak))
    loud = float(np.median([peak for _, _, peak in parts])) if parts else 0.0
    found = []
    for k, part, peak in parts:
        at = int(np.argmax(part >= 0.5 * peak))
        # A real attack: much quieter just before it.
        if peak >= 0.25 * loud and at > 0.004 * rate and float(np.max(part[:at - int(0.001 * rate)])) < 0.35 * peak:
            found.append((k, near - reach + at / rate))
    if len(found) < 16:
        return None
    index, late = np.array(found, dtype=np.float64).T
    middle = float(np.median(index))
    drift, start = 0.0, float(np.median(late))
    keep = np.ones(index.size, dtype=bool)
    for _ in range(4):
        error = np.abs(late - start - drift * (index - middle))
        keep = error <= max(0.003, 2.0 * float(np.median(error)))
        if np.count_nonzero(keep) < 16 or np.ptp(index[keep]) < 16:
            return None
        drift, start = (float(v) for v in np.polyfit(index[keep] - middle, late[keep], 1))
    error = np.abs(late - start - drift * (index - middle))
    if np.ptp(index[keep]) < 0.5 * beats:   # a few beats in one place say nothing about the tempo of the whole track
        return None
    if float(np.mean(error <= 0.004)) < 0.6 or not -0.065 <= start <= 0.012 or abs(drift) > 0.005 * period:
        return None
    period += drift
    moved = (phase_s + start - drift * middle) % period
    return round(60.0 / period, 3), 0.0 if period - moved < 0.012 else moved


def _estimate_downbeat(
    env: np.ndarray,
    low_env: np.ndarray,
    spec_env: np.ndarray,
    hop_s: float,
    offset_s: float,
    period_s: float,
    phase_s: float,
    beats_per_bar: int,
    duration_s: float,
    phase_conf: str,
) -> tuple[float | None, float, Literal["high", "medium", "low"]]:
    """Return (first_downbeat_s_or_None, downbeat_margin, downbeat_confidence)."""
    if beats_per_bar <= 1:
        return None, 0.0, "low"
    max_beats = int(math.floor(max(0.0, duration_s - phase_s) / period_s)) + 1
    if max_beats < beats_per_bar * 2:
        return None, 0.0, "low"
    all_beats = phase_s + np.arange(max_beats, dtype=np.float64) * period_s
    full_hits = _sample_env(env, hop_s, all_beats, radius_s=0.025, offset_s=offset_s)
    low_hits = _sample_env(low_env, hop_s, all_beats, radius_s=0.025, offset_s=offset_s)
    spec_hits = _sample_env(spec_env, hop_s, all_beats, radius_s=0.030, offset_s=offset_s)

    def _pos_scores(vec: np.ndarray) -> np.ndarray:
        if vec.size == 0 or float(np.max(vec, initial=0.0)) < 1e-6:
            return np.zeros(beats_per_bar, dtype=np.float64)
        return np.array([float(np.mean(vec[d::beats_per_bar])) for d in range(beats_per_bar)], dtype=np.float64)

    s_full = _pos_scores(full_hits)
    s_low = _pos_scores(low_hits)
    s_spec = _pos_scores(spec_hits)
    combined = 0.40 * s_full + 0.35 * s_low + 0.25 * s_spec
    total = float(np.sum(combined))
    if total <= 1e-6:
        return None, 0.0, "low"
    order = np.argsort(combined)[::-1]
    best_d, runner_d = int(order[0]), int(order[1])
    best_val, runner_val = float(combined[best_d]), float(combined[runner_d])
    margin = round(max(0.0, (best_val - runner_val) / (best_val + 1e-9)), 4)

    if margin >= DOWNBEAT_HIGH_MARGIN and phase_conf == "high":
        conf: Literal["high", "medium", "low"] = "high"
    elif margin >= DOWNBEAT_MEDIUM_MARGIN and phase_conf in ("high", "medium"):
        conf = "medium"
    else:
        conf = "low"
    if conf == "low":
        return None, margin, "low"

    # Skip leading silent bars so leading silence is not reported as bar 1.
    bar_starts = phase_s + np.arange(best_d, max_beats, beats_per_bar, dtype=np.float64) * period_s
    bar_hits = _sample_env(env, hop_s, bar_starts, radius_s=0.040, offset_s=offset_s)
    bar_thresh = max(0.08, float(np.percentile(bar_hits, 90)) * 0.12) if bar_hits.size else 0.08
    first_idx = next((i for i, val in enumerate(bar_hits) if val >= bar_thresh), 0)
    return round(float(bar_starts[first_idx]), 4), margin, conf


def refine_tempo_bpm(loaded: Any, rough_bpm: float, backend: Any) -> dict[str, Any]:
    """Refine a quantized STFT-lag BPM estimate against the onset envelope using ``beat_grid``'s solver."""
    ma = backend.music_analysis
    mono, rate = ma._analysis_mono(loaded)
    env, hop_s = ma._onset_envelope(mono, rate)
    offset_s = _onset_time_offset_s(rate)
    low_env, _ = _low_band_onset_envelope(mono, rate, hop_s)
    if low_env.size == env.size and float(np.max(low_env, initial=0.0)) > 0.25:
        phase_env = 0.65 * low_env + 0.35 * env
    else:
        phase_env = env
    duration_s = float(loaded.duration)
    refined_bpm, phase_s, phase_score, active_share, phase_conf = _refine_bpm_and_phase(
        phase_env, hop_s, offset_s, float(rough_bpm), duration_s
    )
    if phase_conf != "low":
        refined_bpm, phase_s = _fit_grid(phase_env, hop_s, offset_s, refined_bpm, phase_s, duration_s)
    return {
        "bpm": round(float(refined_bpm), 3),
        "phase_confidence": phase_conf,
        "phase_score": phase_score,
        "active_share": active_share,
        "method": "onset-refined-grid-fit" if phase_conf != "low" else "onset-lock-failed",
    }


def estimate_beat_grid(
    path: str,
    *,
    expected_bpm: float | None = None,
    tempo_range: Any = None,
    beats_per_bar: int = 4,
    max_seconds: float | None = DEFAULT_MAX_SECONDS_GRID,
    include_beats: bool = True,
    backend: Any | None = None,
    fold_tempo_fn: Any = None,
    engine: str = "auto",
    root: Path | None = None,
) -> dict:
    """Estimate tempo, beat phase, downbeat and bar grid for one WAV file.

    Returns ``first_downbeat_s: null`` with a warning whenever the downbeat cannot be
    established reliably (never guesses). Beat phase and downbeat confidence are reported
    separately. A beat is always a quarter note, matching ``midi``. ``engine``: ``basic`` reads
    the onsets, ``model`` the local beat model, ``auto`` the model when it is installed.
    """
    if type(beats_per_bar) is not int or not 1 <= beats_per_bar <= 16:
        raise ValueError("beats_per_bar must be an integer within 1..16")
    if max_seconds is not None and not (1.0 <= float(max_seconds) <= 600.0):
        raise ValueError("max_seconds must be within 1..600")
    use_model = _use_model(engine, "beats", root)
    loaded = backend.audio.load(path, max_seconds=max_seconds)
    ma = backend.music_analysis
    warning = None
    if use_model:
        try:
            beats, downbeats = open_ear.hear_beats(loaded.samples, loaded.rate, root)
        except Exception as exc:  # noqa: BLE001 - onnxruntime raises its own error types
            warning = _model_failed(engine, "beat", exc)
        else:
            result = _model_beat_grid(loaded, ma, beats, downbeats, expected_bpm=expected_bpm, tempo_range=tempo_range,
                                      beats_per_bar=beats_per_bar, include_beats=include_beats)
            if result["bpm"] is not None or engine == "model":
                return result
            warning = _NO_STEADY_BEAT + " This result comes from the basic reading and is therefore uncertain."
    result = _basic_beat_grid(loaded, ma, expected_bpm=expected_bpm, tempo_range=tempo_range, beats_per_bar=beats_per_bar,
                              include_beats=include_beats, fold_tempo_fn=fold_tempo_fn)
    result["engine"] = "basic"
    if warning:
        result["warnings"].append(warning)
        if warning.startswith(_NO_STEADY_BEAT) and result["confidence"] in ("high", "medium"):
            result["confidence"] = "low"
            result["confidence_score"] = min(result["confidence_score"], 0.54)
    return result


def _use_model(engine: str, part: str, root: Path | None) -> bool:
    if engine not in ("auto", "basic", "model"):
        raise ValueError("engine must be 'auto', 'basic' or 'model'")
    if engine == "basic":
        return False
    missing = open_ear.available(root)[part]
    if missing and engine == "model":
        raise TranscriptionRefused(
            "EAR_MODEL_MISSING", "engine 'model' needs " + " and ".join(missing) + ". Nothing was downloaded: ask the user "
            "before installing or downloading it, or use engine 'basic'.", missing=missing)
    return not missing


def _model_failed(engine: str, which: str, exc: Exception) -> str:
    """Refuse for ``model``, otherwise the warning; only the error type is named, its message may hold a path."""
    what = f"The local {which} model failed ({type(exc).__name__})"
    if engine == "model":
        raise TranscriptionRefused("EAR_MODEL_FAILED", what + "; use engine 'basic'.") from None
    return what + "; this result comes from the basic reading."


_NO_STEADY_BEAT = "The local beat model heard no steady beat."


def _model_beat_grid(loaded: Any, ma: Any, beats: np.ndarray, downbeats: np.ndarray, *, expected_bpm: float | None,
                     tempo_range: Any, beats_per_bar: int, include_beats: bool) -> dict:
    """The beat_grid answer from the heard beats; ``bpm`` is None when they follow no steady tempo."""
    if tempo_range:
        low, high = float(tempo_range[0]), float(tempo_range[1])
        if low <= 0 or high < 2 * low * 0.999:
            raise ValueError("tempo_range must be [lo, hi] with 0 < lo and hi >= 2 * lo so an octave always fits")
    duration_s = float(loaded.duration)
    warnings: list[str] = []
    result: dict[str, Any] = {
        "path": loaded.path,
        "sha256": ma._sha256(loaded.path),
        "analyzed_duration_s": round(duration_s, 4),
        "truncated": bool(loaded.meta.get("truncated", False)),
        "bpm": None,
        "tempo_bpm_raw": None,
        "tempo_confidence": "unavailable",
        "beats_per_bar": beats_per_bar,
        "beat_unit": "quarter_note",
        "first_beat_s": None,
        "first_downbeat_s": None,
        "beat_phase_score": 0.0,
        "beat_phase_active_share": 0.0,
        "beat_phase_confidence": "unavailable",
        "downbeat_margin": 0.0,
        "downbeat_confidence": "unavailable",
        "confidence": "unavailable",
        "confidence_score": 0.0,
        "beat_count": 0,
        "bar_count": 0,
        "bars_s": [],
        "tempo_detail": {},
        "warnings": warnings,
        "limitations": [
            "Assumes a steady tempo across the analysed range; tempo drift or live rubato shifts grid positions.",
            "Beats and bar starts are estimates of a local model; the tempo may be half or double.",
            "A beat is a quarter note (same convention as midi); no FL project was read or modified.",
        ],
        "engine": "model",
        "tempo_alternatives": [],
        "model_detail": {"beats_heard": int(len(beats)), "downbeats_heard": int(len(downbeats))},
    }
    if include_beats:
        result["beats_s"] = []
    grid = open_ear.straight_grid(beats, downbeats, duration_s, beats_per_bar)
    if grid is not None:
        result["model_detail"].update(agreement=round(grid["agreement"], 4), bar_votes=round(grid["bar_votes"], 4),
                                      bpm_heard=round(grid["bpm"], 3))
    if grid is None or grid["agreement"] < 0.5:
        warnings.append(_NO_STEADY_BEAT + " The beat grid is null.")
        result["confidence"] = "low"
        return result

    raw = grid["bpm"]
    factor = 1.0
    if expected_bpm is not None:
        factor = min((1.0, 0.5, 2.0), key=lambda k: abs(math.log(raw * k / float(expected_bpm))))
    elif tempo_range:
        while raw * factor < low and raw * factor * 2 <= high * 1.0001:
            factor *= 2
        while raw * factor > high and raw * factor / 2 >= low * 0.9999:
            factor /= 2
    for _ in range(int(round(abs(math.log2(factor))))):
        grid = open_ear.change_octave(grid, downbeats, 2.0 if factor > 1 else 0.5, beats_per_bar)
    bpm, period_s, first = grid["bpm"], grid["period_s"], grid["first_beat_s"]
    if expected_bpm is not None and abs(bpm / float(expected_bpm) - 1) > 0.03:
        warnings.append(f"expected_bpm={float(expected_bpm):g} differs from the heard tempo {bpm:.3f}; verify which one is right.")
    result["tempo_alternatives"] = [round(value, 3) for value in (bpm / 2, bpm * 2) if 50.0 <= value <= 220.0]
    if expected_bpm is None and not tempo_range and (bpm < 95 or bpm > 150):
        warnings.append(f"The tempo the producer used may be half or double of {bpm:.3f} BPM; pass expected_bpm if known.")

    agreement, votes = grid["agreement"], grid["bar_votes"]
    phase_conf = "high" if agreement >= 0.9 else "medium" if agreement >= 0.7 else "low"
    if phase_conf == "low":
        warnings.append("The heard beats agree only loosely with a steady tempo; verify the grid before using it.")
    downbeat_s = grid["first_downbeat_s"] if len(downbeats) >= 2 and votes >= 0.4 else None
    db_conf = "low" if downbeat_s is None or votes < 0.5 else "high" if votes >= 0.7 else "medium"

    origin = downbeat_s if downbeat_s is not None else first
    beats_s = [round(origin + i * period_s, 4) for i in range(max(0, int(math.floor((duration_s - origin) / period_s)) + 1))]
    if include_beats:
        result["beats_s"] = beats_s
    if downbeat_s is not None:
        bar_s = period_s * beats_per_bar
        n_bars = max(0, int(math.floor((duration_s - downbeat_s) / bar_s)) + 1)
        result["bars_s"] = [round(downbeat_s + i * bar_s, 4) for i in range(n_bars)]
        result["bar_count"] = n_bars
    else:
        warnings.append(
            "Downbeat (bar 1) could not be separated reliably from other beats "
            f"(bar votes {votes:.3f}); first_downbeat_s is null and bars_s is empty."
        )
    overall, score = _grid_confidence(phase_conf, phase_conf, db_conf, downbeat_s is not None)
    result.update(
        bpm=round(bpm, 3), tempo_bpm_raw=round(raw, 3), tempo_confidence=phase_conf, first_beat_s=round(first, 4),
        first_downbeat_s=None if downbeat_s is None else round(downbeat_s, 4), beat_phase_score=round(agreement, 4),
        beat_phase_active_share=round(min(1.0, len(beats) / max(1, len(beats_s))), 4), beat_phase_confidence=phase_conf,
        downbeat_margin=round(votes, 4), downbeat_confidence=db_conf, confidence=overall, confidence_score=score,
        beat_count=len(beats_s),
        tempo_detail={"bpm": round(bpm, 3), "tempo_bpm": round(bpm, 3), "tempo_bpm_raw": round(raw, 3),
                      "confidence": phase_conf, "source": "model"},
    )
    return result


def _grid_confidence(tempo_conf: str, phase_conf: str, db_conf: str, has_downbeat: bool) -> tuple[Literal["high", "medium", "low"], float]:
    tempo_wt = {"high": 1.0, "medium": 0.72, "ambiguous_octave": 0.55, "low": 0.35}.get(tempo_conf, 0.3)
    phase_wt = {"high": 1.0, "medium": 0.70, "low": 0.25}.get(phase_conf, 0.25)
    db_wt = {"high": 1.0, "medium": 0.72, "low": 0.35}.get(db_conf, 0.3)
    score = round(max(0.0, min(1.0, 0.40 * tempo_wt + 0.35 * phase_wt + 0.25 * db_wt)), 4)
    if not has_downbeat or tempo_conf in ("low", "ambiguous_octave"):
        return ("medium" if score >= 0.58 else "low"), score
    return ("high" if score >= 0.80 else "medium" if score >= 0.55 else "low"), score


def _basic_beat_grid(loaded: Any, ma: Any, *, expected_bpm: float | None, tempo_range: Any, beats_per_bar: int,
                     include_beats: bool, fold_tempo_fn: Any) -> dict:
    """The beat_grid answer from the onsets of the recording."""
    raw_tempo = ma.estimate_tempo(loaded)
    raw_dict = raw_tempo.model_dump(mode="json") if hasattr(raw_tempo, "model_dump") else dict(raw_tempo)
    tempo = fold_tempo_fn(raw_dict, tempo_range, expected_bpm)
    warnings: list[str] = []
    limitations = [
        "Assumes constant tempo across the analysed range; tempo drift or live rubato shifts grid positions.",
        "Downbeat detection uses low-band/full-band accents and spectral change; uniform loops without accents yield first_downbeat_s: null.",
        "A beat is a quarter note (same convention as midi); no FL project was read or modified.",
    ]
    bpm = tempo.get("tempo_bpm")
    tempo_conf = str(tempo.get("confidence") or "unavailable")
    duration_s = float(loaded.duration)
    sha = ma._sha256(loaded.path)
    base: dict[str, Any] = {
        "path": loaded.path,
        "sha256": sha,
        "analyzed_duration_s": round(duration_s, 4),
        "truncated": bool(loaded.meta.get("truncated", False)),
        "bpm": bpm,
        "tempo_bpm_raw": tempo.get("tempo_bpm_raw"),
        "tempo_confidence": tempo_conf,
        "beats_per_bar": beats_per_bar,
        "beat_unit": "quarter_note",
        "first_beat_s": None,
        "first_downbeat_s": None,
        "beat_phase_score": 0.0,
        "beat_phase_active_share": 0.0,
        "beat_phase_confidence": "unavailable",
        "downbeat_margin": 0.0,
        "downbeat_confidence": "unavailable",
        "confidence": "unavailable",
        "confidence_score": 0.0,
        "beat_count": 0,
        "bar_count": 0,
        "bars_s": [],
        "tempo_detail": tempo,
        "warnings": warnings,
        "limitations": limitations,
    }
    if include_beats:
        base["beats_s"] = []
    if not isinstance(bpm, (int, float)) or bpm <= 0 or tempo_conf == "unavailable":
        warnings.append("Tempo could not be estimated; beat grid and first_downbeat_s are null.")
        return base
    if tempo_conf == "low" and expected_bpm is None:
        warnings.append("Tempo confidence is low; beat grid and first_downbeat_s are left null. Pass expected_bpm if known.")
        base["confidence"] = "low"
        return base
    if tempo_conf == "ambiguous_octave" and expected_bpm is None:
        warnings.append(
            f"Tempo octave is ambiguous ({tempo.get('tempo_bpm_raw')} raw vs {bpm} folded); "
            "pass expected_bpm to lock the octave before relying on beat numbers."
        )

    mono, rate = ma._analysis_mono(loaded)
    env, hop_s = ma._onset_envelope(mono, rate)
    offset_s = _onset_time_offset_s(rate)
    low_env, _ = _low_band_onset_envelope(mono, rate, hop_s)
    # Full-band spectral flux favours broadband off-beat hi-hats over kicks (many high bins vs few low bins);
    # blend in the low-band onset envelope for beat phase when the signal has meaningful low-band transients.
    if low_env.size == env.size and float(np.max(low_env, initial=0.0)) > 0.25:
        phase_env = 0.65 * low_env + 0.35 * env
    else:
        phase_env = env
    refined_bpm, phase_s, phase_score, active_share, phase_conf = _refine_bpm_and_phase(
        phase_env, hop_s, offset_s, float(bpm), duration_s
    )
    if phase_conf != "low":
        refined_bpm, fitted_s = _fit_grid(phase_env, hop_s, offset_s, refined_bpm, phase_s, duration_s, snap=False)
        attack = _attack_phase(mono, rate, env, hop_s, offset_s, refined_bpm, fitted_s, duration_s)
        if attack is not None:
            refined_bpm, phase_s = attack
        else:
            phase_s = 0.0 if fitted_s != phase_s and 60.0 / refined_bpm - fitted_s < SNAP_TO_START_S else fitted_s
    period_s = 60.0 / float(refined_bpm)
    base["bpm"] = refined_bpm
    raw = tempo.get("tempo_bpm_raw")
    if raw and min(abs(refined_bpm / (raw * k) - 1) for k in (0.5, 1, 2)) > 0.005:
        warnings.append(f"tempo_bpm_raw ({raw}) is only the first rough estimate; use bpm ({refined_bpm}), which was fitted to the beats.")
    base["beat_phase_score"] = phase_score
    base["beat_phase_active_share"] = active_share
    base["beat_phase_confidence"] = phase_conf

    if phase_conf == "low":
        warnings.append("Beat phase could not be locked cleanly onto onsets; first_beat_s and first_downbeat_s are null.")
        base["confidence"] = "low"
        base["confidence_score"] = round(0.3 * phase_score, 4)
        return base

    base["first_beat_s"] = round(phase_s, 4)
    spec_env = _spectral_change_envelope(mono, rate, hop_s)
    downbeat_s, db_margin, db_conf = _estimate_downbeat(
        env, low_env, spec_env, hop_s, offset_s, period_s, phase_s, beats_per_bar, duration_s, phase_conf
    )
    base["downbeat_margin"] = db_margin
    base["downbeat_confidence"] = db_conf
    base["first_downbeat_s"] = downbeat_s

    beat_origin = downbeat_s if downbeat_s is not None else phase_s
    n_beats = max(0, int(math.floor((duration_s - beat_origin) / period_s)) + 1)
    beats_s = [round(beat_origin + i * period_s, 4) for i in range(n_beats)]
    base["beat_count"] = len(beats_s)
    if include_beats:
        base["beats_s"] = beats_s

    if downbeat_s is not None:
        bar_s = period_s * beats_per_bar
        n_bars = max(0, int(math.floor((duration_s - downbeat_s) / bar_s)) + 1)
        base["bars_s"] = [round(downbeat_s + i * bar_s, 4) for i in range(n_bars)]
        base["bar_count"] = n_bars
    else:
        warnings.append(
            "Downbeat (bar 1) could not be separated reliably from other beats "
            f"(margin {db_margin:.3f}); first_downbeat_s is null and bars_s is empty."
        )

    base["confidence"], base["confidence_score"] = _grid_confidence(tempo_conf, phase_conf, db_conf, downbeat_s is not None)
    return base


# ------------------------------------------------------------------ full-mix & polyphony screen

def _screen_source(mono: np.ndarray, rate: int, fmin_hz: float, fmax_hz: float) -> dict:
    """Detect likely full-mix or polyphonic/chordal material on active STFT frames.

    A pure monophonic harmonic tone (sine/saw/square) explains all prominent partials
    as integer multiples of one fundamental. A triad or dense mix leaves strong peaks
    unexplained by any single harmonic series or spans kick+mid+hat simultaneously.
    """
    nperseg = 4096 if rate >= 16000 else 2048
    hop = nperseg // 2
    if len(mono) < nperseg:
        return {
            "full_mix_detected": False, "polyphony_detected": False,
            "active_frames": 0, "broadband_active_share": 0.0,
            "polyphonic_frame_share": 0.0, "mean_band_energies": {},
            "note": "clip too short for full-mix/polyphony screening",
        }
    freqs, _times, spec = signal.stft(
        mono, fs=rate, window="hann", nperseg=nperseg, noverlap=nperseg - hop,
        boundary=None, padded=False,
    )
    mag = np.abs(spec)
    power = mag ** 2
    total_per_frame = np.sum(power, axis=0)
    max_power = float(np.max(total_per_frame, initial=0.0))
    if max_power <= 1e-12:
        return {
            "full_mix_detected": False, "polyphony_detected": False,
            "active_frames": 0, "broadband_active_share": 0.0,
            "polyphonic_frame_share": 0.0, "mean_band_energies": {},
        }
    active = total_per_frame >= max_power * 0.01  # within -20 dB of loudest frame
    n_active = int(np.sum(active))
    if n_active == 0:
        return {
            "full_mix_detected": False, "polyphony_detected": False,
            "active_frames": 0, "broadband_active_share": 0.0,
            "polyphonic_frame_share": 0.0, "mean_band_energies": {},
        }

    # Broadband check: simultaneous low (20-180), mid (250-2500), and high (4000-11000).
    lo_m = (freqs >= 20.0) & (freqs < 180.0)
    mid_m = (freqs >= 250.0) & (freqs < 2500.0)
    hi_m = (freqs >= 4000.0) & (freqs < min(11000.0, rate * 0.49))
    e_lo = np.sum(power[lo_m][:, active], axis=0)
    e_mid = np.sum(power[mid_m][:, active], axis=0)
    e_hi = np.sum(power[hi_m][:, active], axis=0)
    e_tot = total_per_frame[active] + 1e-20
    r_lo, r_mid, r_hi = e_lo / e_tot, e_mid / e_tot, e_hi / e_tot
    broadband = (r_lo >= FULL_MIX_BAND_RATIO) & (r_mid >= FULL_MIX_BAND_RATIO) & (r_hi >= FULL_MIX_BAND_RATIO)
    broadband_share = float(np.mean(broadband))

    # Polyphony check: prominent local peaks unexplained by a single harmonic series.
    pitch_lo = max(30.0 if fmin_hz >= 30.0 else 20.0, fmin_hz * 0.85)
    pitch_hi = min(float(rate) * 0.45, max(fmax_hz * 1.5, 2500.0))
    pmask = (freqs >= pitch_lo) & (freqs <= pitch_hi)
    pfreqs = freqs[pmask]
    pmag = mag[pmask][:, active]
    bin_hz = float(freqs[1] - freqs[0]) if freqs.size > 1 else 1.0
    poly_count = 0
    # Subsample if very long to keep screening fast.
    frame_step = max(1, n_active // 120)
    checked = 0
    amp_ratio_thresh = 10.0 ** (POLYPHONY_SECOND_PEAK_DB / 20.0)
    for col_idx in range(0, n_active, frame_step):
        col = pmag[:, col_idx]
        peak_max = float(np.max(col, initial=0.0))
        if peak_max <= 1e-9:
            continue
        checked += 1
        pks, _ = signal.find_peaks(col, height=peak_max * amp_ratio_thresh, distance=max(2, int(round(18.0 / bin_hz))))
        if pks.size < 2:
            continue
        cand_freqs = pfreqs[pks]
        cand_amps = col[pks]
        # Sort by frequency (lowest strong peak is the best single-fundamental hypothesis),
        # also test strongest peak and subharmonics f/2, f/3 (handles missing fundamental).
        strongest_f = float(cand_freqs[int(np.argmax(cand_amps))])
        lowest_f = float(cand_freqs[0])
        hypotheses = [lowest_f, strongest_f]
        for div in (2.0, 3.0, 4.0):
            if strongest_f / div >= pitch_lo:
                hypotheses.append(strongest_f / div)
            if lowest_f / div >= pitch_lo:
                hypotheses.append(lowest_f / div)

        def _unexplained_energy(f0: float) -> float:
            if f0 <= 0:
                return 1.0
            total_pk = float(np.sum(cand_amps ** 2)) + 1e-20
            bad_pk = 0.0
            for pf, pa in zip(cand_freqs, cand_amps):
                ratio = float(pf) / f0
                nearest = round(ratio)
                tol = max(0.035, (2.0 * bin_hz) / f0)
                if nearest < 1 or nearest > 16 or abs(ratio - nearest) > tol:
                    bad_pk += float(pa) ** 2
            return bad_pk / total_pk

        min_unexplained = min(_unexplained_energy(h) for h in hypotheses)
        if min_unexplained >= 0.16:
            poly_count += 1

    poly_share = float(poly_count / checked) if checked > 0 else 0.0
    full_mix_detected = broadband_share >= 0.35
    polyphony_detected = (not full_mix_detected) and poly_share >= POLYPHONY_FRAME_SHARE
    return {
        "full_mix_detected": bool(full_mix_detected),
        "polyphony_detected": bool(polyphony_detected),
        "active_frames": n_active,
        "checked_frames": checked,
        "broadband_active_share": round(broadband_share, 4),
        "polyphonic_frame_share": round(poly_share, 4),
        "mean_band_energies": {
            "low_20_180hz": round(float(np.mean(r_lo)), 4),
            "mid_250_2500hz": round(float(np.mean(r_mid)), 4),
            "high_4000_11000hz": round(float(np.mean(r_hi)), 4),
        },
    }


# ------------------------------------------------------------------ pitch frames with strength

def _f0_with_strength(frame: np.ndarray, rate: int, fmin: float, fmax: float, *, unbiased: bool) -> tuple[float, float]:
    """Fundamental and autocorrelation peak strength (0..1); (0.0, 0.0) when unvoiced."""
    x = frame - np.mean(frame)
    if float(np.max(np.abs(x))) < 1e-4:
        return 0.0, 0.0
    win = np.hanning(len(x))
    xw = x * win
    corr = signal.fftconvolve(xw, xw[::-1], mode="full")[len(xw) - 1:]
    if corr[0] <= 0:
        return 0.0, 0.0
    corr = corr / corr[0]
    if unbiased:
        wcorr = signal.fftconvolve(win, win[::-1], mode="full")[len(win) - 1:]
        if wcorr[0] > 0:
            wcorr = np.maximum(wcorr / wcorr[0], 0.05)
            corr = np.clip(corr / wcorr, -1.0, 1.0)
    lag_min = max(1, int(rate / fmax))
    lag_max = min(int(rate / fmin), len(corr) - 1)
    if lag_max <= lag_min:
        return 0.0, 0.0
    seg = corr[lag_min:lag_max]
    peak_local = int(np.argmax(seg))
    peak = peak_local + lag_min
    strength = float(corr[peak])
    if strength < 0.35:
        return 0.0, strength
    # A periodic tone correlates about equally at T0, 2*T0, 3*T0...: take the first peak close to the highest one.
    peaks, _ = signal.find_peaks(seg, height=max(0.35, strength * 0.90))
    if peaks.size > 0:
        peak = int(peaks[0]) + lag_min
        strength = float(corr[peak])
    if 0 < peak < len(corr) - 1:
        a0, b0, c0 = corr[peak - 1], corr[peak], corr[peak + 1]
        denom = a0 - 2.0 * b0 + c0
        if denom != 0:
            peak = peak + 0.5 * (a0 - c0) / denom
    if peak <= 0:
        return 0.0, 0.0
    return float(rate / peak), max(0.0, min(1.0, strength))


def _has_sub_tones(mono: np.ndarray, rate: int) -> bool:
    """Whether the recording holds real tones between 20 and 30 Hz. Looking that low in every recording would turn
    higher notes into their sub-harmonics, so the range is widened only on evidence."""
    step = max(1, rate // 2000)
    low = signal.resample_poly(mono.astype(np.float64), 1, step) if step > 1 else mono.astype(np.float64)
    low_rate = rate / step
    size = int(0.37 * low_rate)
    if len(low) < size:
        return False
    freqs, _, spec = signal.stft(low, fs=low_rate, nperseg=size, noverlap=size * 3 // 4, nfft=8192, boundary=None, padded=False)
    level = np.abs(spec[freqs < 300.0])
    freqs = freqs[freqs < 300.0]
    loudest = np.max(level, axis=0)
    if float(np.max(loudest)) <= 1e-6:
        return False
    band = (freqs >= SUB_FMIN_HZ - 1.0) & (freqs < 29.6)
    below = level[band]
    at = np.argmax(below, axis=0)
    after = level[int(np.count_nonzero(freqs < 29.6))]     # the first place above the band
    peak = (at > 0) & (np.max(below, axis=0) > after)      # a peak of its own, not the edge of rumble or of a higher note
    strong = np.max(below, axis=0) > SUB_MIN_LEVEL * np.max(level[freqs >= 30.0], axis=0)
    active = loudest > 0.1 * np.max(loudest)
    return float(np.mean((peak & strong)[active])) >= SUB_MIN_SHARE


def _pitch_frames_bass_aware(
    mono: np.ndarray, rate: int, *, fmin: float, fmax: float, hop_s: float = 0.010
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """Pitch tracker supporting sub-bass down to 20 Hz via an elongated window and unbiased ACF."""
    # For 30 Hz sub-bass, period = 33.3 ms -> ~0.12 s window holds ~3.6 periods.
    win_s = max(0.055, min(0.145, 3.6 / fmin)) if fmin < 55.0 else 0.055
    win = max(1024, int(round(win_s * rate)))
    hop = max(1, int(round(hop_s * rate)))
    if len(mono) < win * 2:
        raise ValueError("audio is too short for monophonic transcription")
    starts = np.arange(0, len(mono) - win + 1, hop, dtype=int)
    rms = np.array(
        [math.sqrt(float(np.mean(mono[s:s + win] ** 2))) for s in starts],
        dtype=np.float64,
    )
    p95 = float(np.percentile(rms, 95))
    active_threshold = max(
        1e-4,
        min(float(np.percentile(rms, 25)) * 1.5, p95 * 0.10),
        p95 * 0.035,
    )
    midi = np.full(len(starts), -1, dtype=int)
    tune_conf = np.zeros(len(starts), dtype=np.float64)
    acf_strength = np.zeros(len(starts), dtype=np.float64)
    unbiased = fmin < 55.0
    for idx, s in enumerate(starts):
        if rms[idx] < active_threshold:
            continue
        freq, strength = _f0_with_strength(mono[s:s + win], rate, fmin, fmax, unbiased=unbiased)
        if freq <= 0:
            continue
        val = 69.0 + 12.0 * math.log2(freq / 440.0)
        nearest = int(round(val))
        if not 0 <= nearest <= 127:
            continue
        midi[idx] = nearest
        tune_conf[idx] = max(0.0, 1.0 - abs(val - nearest))
        acf_strength[idx] = strength
    voiced = midi >= 0
    if np.any(voiced):
        filled = np.where(voiced, midi, 0)
        smoothed = signal.medfilt(filled, kernel_size=5)
        midi[voiced] = smoothed[voiced]
    # Report exact frame-center offset (win / 2 / rate) so elongated bass windows do not shift note starts early.
    return midi, rms, tune_conf, acf_strength, hop / rate, (win * 0.5) / float(rate)


def _repeat_onsets(mono: np.ndarray, rate: int, start_s: float, end_s: float, pitch: int,
                   min_gap_s: float) -> list[float]:
    """Times inside one same-pitch segment at which the level jumps up again: the note was struck again.

    The level is measured over whole periods of the note, so that the waveform itself does not look like a jump."""
    period = 1.0 / (440.0 * 2.0 ** ((pitch - 69) / 12.0))
    win = max(8, int(round(max(0.012, period) * rate)))
    hop = max(1, int(round(0.004 * rate)))
    lo = max(0, int(start_s * rate))
    part = mono[lo:min(len(mono), int(end_s * rate))].astype(np.float64)
    if len(part) < win * 3:
        return []
    total = np.concatenate(([0.0], np.cumsum(part ** 2)))
    begins = np.arange(0, len(part) - win + 1, hop)
    level = np.sqrt((total[begins + win] - total[begins]) / win)
    ahead = max(2, int(math.ceil(max(REPEAT_RISE_S, win / rate) * rate / hop)))
    if len(level) <= ahead:
        return []
    floor = 0.05 * float(np.max(level))
    rise = level[ahead:] / np.maximum(level[:-ahead], floor + 1e-9)
    peaks, _ = signal.find_peaks(np.concatenate(([0.0], rise, [0.0])), height=REPEAT_RISE_RATIO,
                                 distance=max(1, int(min_gap_s * rate / hop)))
    found = []
    for peak in peaks - 1:
        jump = np.diff(level[peak:peak + ahead + 1])
        at = lo / rate + (begins[peak + int(np.argmax(jump))] + win * 0.5) / rate
        if at - start_s >= min_gap_s and end_s - at >= min_gap_s * 0.5 and (not found or at - found[-1] >= min_gap_s):
            found.append(at)
    return found


def _drop_overtone_attacks(midi: np.ndarray, mono: np.ndarray, rate: int, hop_s: float, offset_s: float) -> np.ndarray:
    """The first moments of a bright bass note can read as one of its overtones. A short run far above the steady pitch beside
    it takes that pitch when the low tone really sounds there; a run of a few frames counts as a lost pitch."""
    out = midi.copy()
    edges = np.flatnonzero(np.diff(out)) + 1
    runs = [(int(a), int(b), int(out[a])) for a, b in zip(np.r_[0, edges], np.r_[edges, len(out)]) if b > a]
    longest, steady = int(round(0.16 / hop_s)), max(1, int(round(0.05 / hop_s)))
    half = int(0.04 * rate)

    def tone(centre: int, key: int) -> float:
        lo = max(0, centre - half)
        part = mono[lo:centre + half]
        if len(part) < half:
            return 0.0
        turn = np.exp(-2j * np.pi * 440.0 * 2.0 ** ((key - 69) / 12.0) * np.arange(len(part)) / rate)
        return float(abs(np.sum(part * np.hanning(len(part)) * turn)))

    for n, (a, b, key) in enumerate(runs):
        if key < 0 or b - a > longest:
            continue
        near = [r for r in runs[n + 1:n + 6] if r[2] >= 0 and r[1] - r[0] >= steady and r[2] <= key - 19 and r[0] - b <= longest]
        if near:
            low = near[0][2]
            centres = [int((offset_s + i * hop_s) * rate) for i in range(a, b)]
            sounding = [tone(c, low) >= 0.5 * tone(c, key) for c in centres]
            if np.mean(sounding) >= 0.5:
                out[a:b] = low
                continue
        if b - a <= 3 and 0 < n < len(runs) - 1:
            out[a:b] = -1
    return out


def _fill_lost_pitch(midi: np.ndarray, rms: np.ndarray, max_frames: int) -> tuple[np.ndarray, int]:
    """Loud frames in which the pitch was lost for a moment (wide or beating sounds) get the pitch found on both sides."""
    out = midi.copy()
    sounding = rms[rms > 1e-4]   # silence must not pull the limit down
    if sounding.size == 0:
        return out, 0
    floor = max(1e-4, 0.15 * float(np.percentile(sounding, 95)))
    known = np.flatnonzero(midi >= 0)
    filled = 0
    for a, b in zip(known, known[1:]):
        if 1 < b - a <= max_frames and midi[a] == midi[b]:
            loud = np.arange(a + 1, b)[rms[a + 1:b] >= floor]
            out[loud] = midi[a]
            filled += len(loud)
    return out, filled


def _strike_signal(mono: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray]:
    """(times, how much each moment looks like a new note): the wave breaks (the phase is not where the steady sound would
    have it) and the overtones rise at the same time. Beating, noise, vibrato and pumping do only one of the two at once."""
    size = max(64, int(rate * 0.046))
    hop = max(1, int(rate * 0.004))
    if len(mono) < size * 2 + 12 * hop:
        return np.zeros(0), np.zeros(0)
    back, rise = 5, 3   # 20 ms and 12 ms
    lead = size + 12 * hop   # silence in front, so that a note at the very start is seen beginning
    padded = np.concatenate((np.zeros(lead), mono))
    frames = 1 + (len(padded) - size) // hop
    block = 5000   # 20 s at a time: ten minutes at once would need gigabytes

    def spectra() -> Iterator[tuple[int, int, np.ndarray]]:
        for first in range(0, frames, block):
            early = max(0, first - 2 * back)
            last = min(frames, first + block)
            freqs, _times, spec = signal.stft(padded[early * hop:(last - 1) * hop + size], fs=rate, window="hann", nperseg=size,
                                              noverlap=size - hop, nfft=max(1024, size), boundary=None, padded=False)
            yield early, first, spec[(freqs >= 150.0) & (freqs < 3000.0)]

    top = most = 0.0
    for _early, _first, spec in spectra():
        mag = np.abs(spec)
        top = max(top, float(np.max(mag, initial=0.0)))
        most = max(most, float(np.max(mag.sum(axis=0), initial=0.0)))
    if top <= 0.0:
        return np.zeros(0), np.zeros(0)
    strike = np.zeros(frames)
    for early, first, spec in spectra():
        mag = np.abs(spec)
        count = mag.shape[1]
        if count <= 2 * back:
            continue
        turn = spec / np.maximum(mag, 1e-12)
        total = mag.sum(axis=0)
        steady = mag[:, back:-back] * turn[:, back:-back] ** 2 * np.conj(turn[:, :-2 * back])
        broken = np.zeros(count)
        broken[2 * back:] = np.abs(spec[:, 2 * back:] - steady).sum(axis=0) / (total[2 * back:] + total[back:-back] + 0.01 * most)
        logs = np.log(mag + 1e-3 * top)
        louder = np.zeros(count)
        louder[rise:] = np.maximum(logs[:, rise:] - logs[:, :-rise], 0.0).mean(axis=0)
        strike[first:early + count] = (broken * louder)[first - early:]
    times = (np.arange(frames) * hop + size / 2 - lead) / rate
    return times, strike


def _grid_repeats(mono: np.ndarray, rate: int, held: list[tuple[float, float]], step_s: float, origin_s: float,
                  *, with_starts: bool = False, heard: tuple[np.ndarray, np.ndarray] | None = None,
                  strength: dict[float, float] | None = None) -> tuple[list[float], float]:
    """(times, share of the grid places struck above everything between them): times at which a held pitch was struck again although the level shows nothing (a fast bass line on one note).

    The strike signal is compared on the grid and between its lines. Only when it is clearly stronger on the grid
    (a held sound does not know the grid) are the grid places with a clear strike taken."""
    if step_s < 0.06:
        return [], 0.0
    times, change = _strike_signal(mono, rate) if heard is None else heard
    places = [origin_s + k * step_s for a, b in held
              for k in range(math.ceil((a + (-0.7 if with_starts else 0.6) * step_s - origin_s) / step_s), math.floor((b - 0.5 * step_s - origin_s) / step_s) + 1)]
    if times.size == 0:
        return [], 0.0

    def peak(at: float) -> float:
        lo, hi = np.searchsorted(times, (at - 0.012, at + 0.012))
        return float(np.max(change[lo:hi], initial=0.0))

    def level(a: float, b: float) -> float:
        part = mono[max(0, int(a * rate)):max(0, int(b * rate))]
        return math.sqrt(float(np.mean(part.astype(np.float64) ** 2))) if len(part) else 0.0

    # A place where the sound dies away (a rest) says nothing about repeats.
    half = 0.4 * step_s
    kept = [(p, level(p + 0.03, p + 0.03 + half), level(p - half, p)) for p in places]
    loud = 0.05 * max((after for _p, after, _b in kept), default=0.0)
    kept = [k for k in kept if k[1] > loud]   # nothing sounds there
    places = [p for p, after, before in kept if after >= 0.6 * before]
    softer = [p for p, after, before in kept if 0.4 * before <= after < 0.6 * before] if with_starts else []
    if len(places) < GRID_REPEAT_MIN_PLACES:
        return [], 0.0
    tried: list[tuple[float, float, np.ndarray, np.ndarray]] = []
    for shift in np.arange(-0.020, 0.041, 0.004):
        on = np.array([peak(p + shift) for p in places])
        off = np.array([peak(p + shift + q * step_s) for p in places for q in (0.35, 0.5, 0.65)])
        score = float(np.mean(np.searchsorted(np.sort(off), on))) / len(off)
        tried.append((score, float(shift), on, off))
    # Several shifts can separate the lines equally well: take the middle of those that hold the strikes whole, not the first.
    most = max(t[0] for t in tried)
    tried = [t for t in tried if t[0] >= most - 0.002]
    whole = max(float(np.median(t[2])) for t in tried)
    tried = [t for t in tried if float(np.median(t[2])) >= 0.98 * whole]
    score, shift, on, off = tried[len(tried) // 2]
    between = float(np.percentile(off, 95))
    share = float(np.mean(on > 1.2 * between))
    heard_ones = on[on > between]
    # A wobble in time with the grid marks every line, but faintly: the numbers are regular, the strikes are not there.
    faint = heard_ones.size == 0 or float(np.median(heard_ones)) < GRID_MIN_STRIKE
    if (share < GRID_SURE_SHARE or faint) and with_starts:
        fitted = _fitted_strikes(mono, rate, places, step_s, origin_s)
        if fitted:
            return fitted, 1.0
    if score < GRID_REPEAT_MIN_SCORE or faint:
        return [], 0.0
    limit = max(float(np.percentile(off, 80)), math.sqrt(float(np.median(off)) * float(np.percentile(on, 75))))
    if share >= GRID_SURE_SHARE:
        limit = between
        places += softer   # once the grid is sure, a quieter note after a loud one counts too
        on = np.append(on, [peak(p + shift) for p in softer])
        if with_starts and step_s >= 0.12:
            # A strike as strong as those on the grid may also sit halfway between two lines.
            firm = 0.6 * float(np.median(on[on > between]))
            halves = [p + 0.5 * step_s for p in places]
            found = [(p, peak(p + shift)) for p in halves]
            found = [(p, v) for p, v in found if v > firm and v > 1.5 * max(peak(p + shift - 0.25 * step_s), peak(p + shift + 0.25 * step_s))]
            struck = {p for p, _v in found}
            if struck:   # these are notes, not what lies between them
                free = np.repeat([p not in struck for p in halves[:len(off) // 3]], 3)
                if free.any():
                    limit = min(limit, float(np.percentile(off[free], 95)))
            places += [p for p, _v in found]
            on = np.append(on, [v for _p, v in found])
    if strength is not None:   # for the caller: how strong each strike is
        strength.update({max(0.0, p + shift): float(value) for p, value in zip(places, on) if value > limit})
    return sorted(max(0.0, p + shift) for p, value in zip(places, on) if value > limit), share



STRIKE_VIEWS = ((0.046, 150.0, 3000.0), (0.09, 150.0, 3000.0), (0.09, 1000.0, 4000.0), (0.023, 1000.0, 8000.0),
                (0.012, 25.0, 400.0), (0.09, 25.0, 400.0))   # window s, from Hz, to Hz


def _strike_features(mono: np.ndarray, rate: int, hop_s: float) -> np.ndarray:
    """(features, moments): phase break, rising overtones and rising level in each view of the sound, the highest within 12 ms."""
    moments = int(len(mono) / rate / hop_s) + 1
    grid = np.arange(moments) * hop_s
    hop = max(1, int(rate * hop_s))
    back, rise, block = 5, 3, 5000
    rows = []
    for window_s, low, high in STRIKE_VIEWS:
        size = max(64, int(rate * window_s))
        lead = size + 12 * hop
        padded = np.concatenate((np.zeros(lead), mono))
        frames = 1 + (len(padded) - size) // hop
        values = np.zeros((3, frames))
        # Loudness limits come from the whole recording, so the blocks fit together.
        parts = [(max(0, first - 2 * back), first, min(frames, first + block)) for first in range(0, frames, block)]

        def spectrum(early: int, last: int) -> np.ndarray:
            freqs, _t, spec = signal.stft(padded[early * hop:(last - 1) * hop + size], fs=rate, window="hann", nperseg=size,
                                          noverlap=size - hop, nfft=max(1024, size), boundary=None, padded=False)
            loudest[0] = max(loudest[0], float(np.max(np.abs(spec), initial=0.0)))
            return spec[(freqs >= low) & (freqs < high)]

        loudest = [0.0]
        top = most = 0.0
        for early, _first, last in parts:
            mag = np.abs(spectrum(early, last))
            top = max(top, float(np.max(mag, initial=0.0)))
            most = max(most, float(np.max(mag.sum(axis=0), initial=0.0)))
        if top < 0.003 * loudest[0]:   # an empty band holds only the leakage of the window
            continue
        if top <= 0.0:
            continue
        for early, first, last in parts:
            spec = spectrum(early, last)
            mag = np.abs(spec)
            count = mag.shape[1]
            if count <= 2 * back:
                continue
            turn = spec / np.maximum(mag, 1e-12)
            total = mag.sum(axis=0)
            steady = mag[:, back:-back] * turn[:, back:-back] ** 2 * np.conj(turn[:, :-2 * back])
            broken, louder, jump = np.zeros(count), np.zeros(count), np.zeros(count)
            broken[2 * back:] = np.abs(spec[:, 2 * back:] - steady).sum(axis=0) / (total[2 * back:] + total[back:-back] + 0.01 * most)
            logs = np.log(mag + 1e-3 * top)
            louder[rise:] = np.maximum(logs[:, rise:] - logs[:, :-rise], 0.0).mean(axis=0)
            level = np.log(total + 1e-3 * most)
            jump[rise:] = level[rise:] - level[:-rise]
            values[:, first:last] = np.stack((np.log(broken + 0.02), np.log(louder + 0.01), np.clip(jump, -0.3, 2.0)))[:, first - early:]
        times = (np.arange(frames) * hop + size / 2 - lead) / rate
        rows.extend(np.interp(grid, times, v) for v in values)
    return ndimage.maximum_filter1d(np.array(rows), 7, axis=1) if rows else np.zeros((0, moments))


def _fit_grid_detector(features: np.ndarray, hop_s: float, spots: np.ndarray, step_s: float) -> tuple[float, float, np.ndarray, float]:
    """(how well the lines differ from the moments between them, shift, value of each line, the value 95 % of the moments stay below)."""
    folds = 5
    fold = np.arange(len(spots)) * folds // len(spots)
    many = features.shape[0]

    def at(times: np.ndarray) -> np.ndarray:
        return features[:, np.clip(np.round(times / hop_s).astype(int), 0, features.shape[1] - 1)].T

    best = (-1.0, 0.0, np.zeros(len(spots)), 0.0)
    for shift in np.arange(-0.020, 0.045, 0.008):
        on = at(spots + shift)
        off = np.stack([at(spots + shift + q * step_s) for q in (0.35, 0.5, 0.65)], axis=1)
        both = np.concatenate((on, off.reshape(-1, many)))
        middle, spread = both.mean(axis=0), np.maximum(both.std(axis=0), FITTED_MIN_SPREAD)
        on, off = (on - middle) / spread, (off - middle) / spread
        value, between = np.zeros(len(spots)), np.zeros((len(spots), 3))
        for part in range(folds):
            learn = fold != part
            yes, no = on[learn], off[learn].reshape(-1, many)
            # A new note only adds: a sign that is weaker on the lines says nothing about one, so no weight may be negative.
            gap = yes.mean(axis=0) - no.mean(axis=0)
            use = gap > 0.0
            weights = np.zeros(many)
            while np.any(use):
                joint = (np.cov(yes[:, use].T) + np.cov(no[:, use].T)) / 2.0
                found = np.linalg.solve(np.atleast_2d(joint) + 0.3 * np.eye(int(use.sum())), gap[use])
                weights[:] = 0.0
                weights[use] = np.maximum(found, 0.0)
                if np.all(found >= 0.0):
                    break
                use = weights > 0.0
            known = no @ weights
            centre, wide = float(known.mean()), float(known.std()) + 1e-9
            value[~learn] = (on[~learn] @ weights - centre) / wide
            between[~learn] = (off[~learn] @ weights - centre) / wide
        ranked = np.sort(between.ravel())
        score = float(np.mean(np.searchsorted(ranked, value))) / len(ranked)
        if score > best[0]:
            best = (score, float(shift), value, float(np.percentile(between, 95)))
    return best


def _fitted_strikes(mono: np.ndarray, rate: int, places: list[float], step_s: float, origin_s: float) -> list[float]:
    """Strikes in a sound where no single sign is clear: a linear detector learns, in this recording, what tells the grid places from
    the moments between them. Each place is judged by a detector that did not see its fifth of the recording, so a sound that does
    not know the grid cannot be learned. [] = not sure."""
    if len(places) < 2 * GRID_REPEAT_MIN_PLACES:
        return []
    hop_s = 0.004
    features = _strike_features(mono, rate, hop_s)
    if not len(features):
        return []
    spots = np.array(sorted(places))
    score, shift, value, limit = _fit_grid_detector(features, hop_s, spots, step_s)
    limit = max(limit, FITTED_MIN_STRIKE * float(np.percentile(value, 90)))   # a smooth, clean sound has almost nothing between the lines
    struck = value > limit
    # A held sound that pumps or opens once a beat marks one of the four places; notes mark the others too.
    place_in_beat = np.round((spots - origin_s) / step_s).astype(int) % 4
    shares = [float(np.mean(struck[place_in_beat == n])) if np.any(place_in_beat == n) else -1.0 for n in range(4)]
    others = struck[place_in_beat != int(np.argmax(shares))]
    # Notes that stand out this evenly are heard by the first, plain test. Here it means a clean tone that repeats itself exactly.
    if score > FITTED_MAX_SCORE:
        return []
    if len(others) < GRID_REPEAT_MIN_PLACES or float(np.mean(others)) < GRID_FITTED_SHARE:
        return []
    # A gentle tremolo in time with the grid is regular too, but its signs rise far less than a new note does.
    def at(times: np.ndarray) -> np.ndarray:
        return features[:, np.clip(np.round(times / hop_s).astype(int), 0, features.shape[1] - 1)]

    between = np.concatenate([at(spots + shift + q * step_s) for q in (0.35, 0.5, 0.65)], axis=1)
    # Every second line is looked at alone: a tremolo of two waves a beat rises on one and falls on the next.
    for some in (struck, struck & (place_in_beat % 2 == 0), struck & (place_in_beat % 2 == 1)):
        if np.count_nonzero(some) >= 5:
            rises = np.sort(np.median(at(spots[some] + shift), axis=1) - np.median(between, axis=1))
            if float(np.mean(rises[-3:])) < FITTED_MIN_RISE:
                return []
    # Triplets meet every fourth line of this grid too: when a triplet grid fits better, these lines are not where the notes are.
    third = step_s * 4.0 / 3.0
    numbers = np.arange(math.ceil((spots[0] - origin_s) / third - 1e-6), math.floor((spots[-1] - origin_s) / third + 1e-6) + 1)
    triplets = origin_s + numbers * third
    after = np.clip(np.searchsorted(spots, triplets), 1, len(spots) - 1)
    triplets = triplets[np.minimum(np.abs(triplets - spots[after - 1]), np.abs(spots[after] - triplets)) < 0.7 * step_s]
    if len(triplets) >= 2 * GRID_REPEAT_MIN_PLACES and _fit_grid_detector(features, hop_s, triplets, third)[0] > score:
        return []
    return [max(0.0, float(p + shift)) for p, v in zip(spots, value) if v > 0.6 * limit]


def _sounding(rms: np.ndarray, hop_s: float, offset_s: float) -> list[tuple[float, float]]:
    if rms.size == 0:
        return []
    loud = np.r_[False, rms > 0.1 * float(np.percentile(rms, 95)), False]
    edges = np.flatnonzero(np.diff(loud.astype(int)))
    return [(offset_s + a * hop_s, offset_s + b * hop_s) for a, b in zip(edges[::2], edges[1::2])]


def _cell_pitch(part: np.ndarray, rate: int, fmin: float, fmax: float) -> tuple[int, float]:
    """(midi key, error) of one short note read as a whole: the shift at which the wave repeats itself best (as in YIN)."""
    size = len(part)
    longest = min(int(rate / fmin), int(size * 0.6))
    window = size - longest
    shortest = max(2, int(rate / fmax))
    if window < int(0.02 * rate) or longest <= shortest + 2:
        return -1, 1.0
    part = part.astype(np.float64)
    part = part - np.mean(part)
    head = part[:window]
    energy = np.concatenate(([0.0], np.cumsum(part ** 2)))
    lags = np.arange(longest + 1)
    differ = energy[window] + energy[lags + window] - energy[lags] - 2.0 * signal.fftconvolve(part, head[::-1], "valid")[:longest + 1]
    differ[0] = 0.0
    if energy[-1] <= 1e-12:
        return -1, 1.0
    error = differ * lags / np.maximum(np.cumsum(differ), 1e-12)
    low = np.flatnonzero(error[shortest:] < CELL_PITCH_MAX_ERROR)
    at = shortest + (int(low[0]) if low.size else int(np.argmin(error[shortest:])))
    while at + 1 < len(error) and error[at + 1] < error[at]:
        at += 1
    if at == shortest and error[at - 1] < error[at]:   # still falling below the shortest shift: the tone lies above fmax
        return -1, 1.0
    lag = float(at)
    if at + 1 < len(error):
        bend = error[at - 1] - 2.0 * error[at] + error[at + 1]
        if abs(bend) > 1e-12:
            lag += min(0.5, max(-0.5, 0.5 * float(error[at - 1] - error[at + 1]) / float(bend)))
    if error[at] > 2.0 * CELL_PITCH_MAX_ERROR or not 0.97 * fmin <= rate / lag <= 1.03 * fmax:
        return -1, 1.0
    return int(round(69 + 12 * math.log2(rate / lag / 440.0))), float(error[at])


def _first_look(strikes: list[float], mono: np.ndarray, rate: int, step_s: float, fmin: float, fmax: float) -> tuple[dict[int, int], dict[int, int]]:
    """({note: key read on its own}, {note: key an octave up, where the note before hid it})."""
    read: dict[int, int] = {}
    pieces: dict[int, np.ndarray] = {}
    for n, at in enumerate(strikes):
        until = strikes[n + 1] if n + 1 < len(strikes) else len(mono) / rate
        part = mono[int((at + 0.012) * rate):int(min(until, at + step_s) * rate)]
        key, error = _cell_pitch(part, rate, fmin, fmax)
        if key >= 0 and error < CELL_PITCH_MAX_ERROR:
            read[n], pieces[n] = key, part
    return read, _raise_masked_octaves(read, pieces, rate, fmax)


def _drop_held(strikes: list[float], strength: dict[float, float], mono: np.ndarray, rate: int, step_s: float,
               fmin: float, fmax: float) -> list[float]:
    """The strikes without those that only mark the grid inside a held note: much weaker than the others, the same pitch as the
    note before, no rise of the level."""
    if len(strikes) < GRID_REPEAT_MIN_PLACES or any(at not in strength for at in strikes):
        return strikes
    typical = float(np.median([strength[at] for at in strikes]))
    if min(strength[at] for at in strikes) >= DOUBTFUL_STRIKE * typical:
        return strikes

    def level(a: float, b: float) -> float:
        part = mono[max(0, int(a * rate)):max(0, int(b * rate))].astype(np.float64)
        return math.sqrt(float(np.mean(part ** 2))) if len(part) else 0.0

    read, raised = _first_look(strikes, mono, rate, step_s, fmin, fmax)
    kept: list[float] = []
    previous = -1
    for n, at in enumerate(strikes):
        share = strength[at] / max(typical, 1e-12)
        now = raised.get(n, read.get(n, -1))
        if kept and share < DOUBTFUL_STRIKE and now == previous and now >= 0:
            needed = REPEAT_RISE_RATIO if share < WEAK_STRIKE else 1.06
            if level(at + 0.01, at + 0.05) < needed * level(at - 0.045, at - 0.005):
                continue
        previous = now
        kept.append(at)
    return kept


def _odd_share(part: np.ndarray, rate: int, key: int) -> float:
    """How much of the first eight partials of this key is in the odd ones: a note an octave higher has none of its own there."""
    size = max(1 << 15, len(part))
    spec = np.abs(np.fft.rfft(part.astype(np.float64) * np.hanning(len(part)), size))
    f0 = 440.0 * 2.0 ** ((key - 69) / 12.0)

    def partial(n: int) -> float:
        lo, hi = int(f0 * n * 0.985 * size / rate), int(f0 * n * 1.015 * size / rate) + 2
        return float(np.max(spec[lo:hi], initial=0.0)) ** 2

    odd = sum(partial(n) for n in (1, 3, 5, 7))
    both = odd + sum(partial(n) for n in (2, 4, 6, 8))
    return odd / both if both > 0.0 else 1.0


def _raise_masked_octaves(keys: dict[int, int], pieces: dict[int, np.ndarray], rate: int, fmax: float) -> dict[int, int]:
    """{note: key an octave up} for the notes read an octave too low because the note before still rings under them.

    Read as the low note, such a note has far less in the odd partials than the notes of that key usually have in this recording."""
    by_key: dict[int, list[int]] = {}
    for n, key in keys.items():
        by_key.setdefault(key, []).append(n)
    raised: dict[int, int] = {}
    for key, members in by_key.items():
        if len(members) < OCTAVE_MIN_NOTES or 440.0 * 2.0 ** ((key + 12 - 69) / 12.0) > fmax:
            continue
        # Only a note after another one of the same key (or lower octaves of it) can be masked by it.
        doubtful = [n for n in members if n - 1 in keys and keys[n - 1] <= key and (key - keys[n - 1]) % 12 == 0]
        if not doubtful:
            continue
        usual = float(np.median([_odd_share(pieces[n], rate, key) for n in members[::max(1, len(members) // 60)]]))
        if usual < OCTAVE_CLEAR_SHARE:
            continue
        raised.update({n: key + 12 for n in doubtful if _odd_share(pieces[n], rate, key) < OCTAVE_ODD_DROP * usual})
    return raised


def _struck_segments(midi: np.ndarray, rms: np.ndarray, mono: np.ndarray, rate: int, hop_s: float, offset_s: float,
                     strikes: list[float], step_s: float, fmin: float, fmax: float,
                     minimum_s: float) -> tuple[np.ndarray, list[tuple[int, int, int]], dict[int, float], int, set[int]]:
    """(pitch per frame, notes in frames, strike time of the notes that begin with one, strikes left out because no pitch could be
    read, notes that took the pitch of the note before them for the same reason).

    The pitch window is longer than a fast note, so fast notes blur together. With sure strikes a note runs from its strike to
    the next one or to where the sound dies, and its first grid step is read on its own."""
    out = midi.copy()
    frames = len(out)

    def frame(at: float) -> int:
        return min(frames, max(0, int(round((at - offset_s) / hop_s))))

    slot = max(1, int(rate * 0.01))
    count = len(mono) // slot
    level = np.sqrt(np.mean(mono[:count * slot].astype(np.float64).reshape(count, slot) ** 2, axis=1))
    begins: dict[int, float] = {}
    covered = np.zeros(frames, dtype=bool)
    previous, unread = -1, 0
    guessed: set[int] = set()
    spaced: list[float] = []
    for at in strikes:
        if not spaced or at - spaced[-1] >= 0.75 * minimum_s - 0.001:
            spaced.append(at)
    strikes = spaced
    read, raised = _first_look(strikes, mono, rate, step_s, fmin, fmax)
    for n, at in enumerate(strikes):
        until = strikes[n + 1] if n + 1 < len(strikes) else len(mono) / rate
        first = min(until, at + step_s)
        near = level[int(at * rate / slot):max(int(at * rate / slot) + 1, int(first * rate / slot))]
        if near.size == 0:
            continue
        quiet = np.flatnonzero(level[int((at + 0.04) * rate / slot):int(until * rate / slot)] < 0.1 * float(np.max(near)))
        end = min(until, at + 0.04 + float(quiet[0]) * slot / rate) if quiet.size else until
        a, b, c = frame(at), frame(end), frame(min(first, end))
        if b <= a or a in begins:
            continue
        piece = mono[int((at + 0.012) * rate):int(min(first, end) * rate)]
        key, error = _cell_pitch(piece, rate, fmin, fmax)
        if error >= CELL_PITCH_MAX_ERROR:   # the note before may still ring at the start
            later = _cell_pitch(piece[int(0.05 * rate):], rate, fmin, fmax)
            if later[0] >= 0 and later[1] < error:
                key, error = later
        if key < 0 or error >= CELL_PITCH_MAX_ERROR:
            heard = out[a:c][out[a:c] >= 0]
            if heard.size and np.max(np.bincount(heard)) >= 0.5 * max(1, c - a):
                key = int(np.argmax(np.bincount(heard)))
            elif key < 0 and previous >= 0:
                key = previous
                guessed.add(a)
        if key < 0:
            unread += 1
            continue
        lifted = n in raised and key == read.get(n)
        if lifted:
            key = raised[n]
        previous = key
        out[a:c] = key
        # Later in a long note only a steady other pitch counts (a slide, a tied change).
        rest = out[c:b]
        edges = np.flatnonzero(np.diff(rest)) + 1
        for x, y in zip(np.r_[0, edges].astype(int), np.r_[edges, len(rest)].astype(int)):
            # A semitone off without a strike is vibrato or a drifting tone when it is short; a beat or longer is a note.
            wobble = y > x and abs(int(rest[x]) - key) == 1 and (y - x) * hop_s < (4.0 if np.any(rest[y:] == key) else 2.0) * step_s
            if y > x and (rest[x] < 0 or (lifted and rest[x] == key - 12) or wobble or (y - x) * hop_s < max(minimum_s, 0.6 * step_s)):
                rest[x:y] = key
        begins[a] = at
        covered[a:b] = True
    # What the long window hears just before a strike or just after the end of a note belongs to that note.
    edges = np.flatnonzero(np.diff(np.r_[1, covered.astype(int), 1]))
    for x, y in zip(edges[::2], edges[1::2]):
        if (y - x) * hop_s < 1.2 * step_s:
            out[x:y] = -1
    segments: list[tuple[int, int, int]] = []
    start = 0
    for i in range(1, frames + 1):
        if i == frames or out[i] != out[start] or i in begins:
            if out[start] >= 0 and (start in begins or (i - start) * hop_s >= max(minimum_s, 0.6 * step_s)):
                segments.append((start, i, int(out[start])))
            start = i
    return out, segments, begins, unread, guessed


def _attack_before(mono: np.ndarray, rate: int, start_s: float, earliest_s: float) -> float:
    """The pitch is found only once the sound is steady; go back to where the level jumped up."""
    lo = max(0.0, start_s - 0.11, earliest_s)
    hop = max(1, int(rate * 0.004))
    begin = int(lo * rate)
    part = np.abs(mono[begin:int((start_s + 0.03) * rate)])
    count = len(part) // hop
    if count < 6:
        return start_s
    level = part[:count * hop].reshape(count, hop).max(axis=1)
    top = float(np.max(level))
    before = np.array([float(np.max(level[max(0, i - 5):i])) for i in range(2, count)])
    after = np.array([float(np.max(level[i:i + 5])) for i in range(2, count)])
    jumps = np.flatnonzero((after >= 2.5 * before) & (after >= 0.35 * top))
    if jumps.size == 0:
        return start_s
    first = int(jumps[0]) + 2
    while first < count - 1 and level[first] < 0.25 * top:
        first += 1
    return min(start_s, (begin + first * hop) / rate)


def transcribe_monophonic_detailed(
    path: str,
    *,
    role: Literal["auto", "bass", "lead"] = "auto",
    bpm: float | None = None,
    first_downbeat_s: float | None = None,
    quantize_grid_beats: float | None = 0.25,
    minimum_note_seconds: float = 0.08,
    fmin_hz: float | None = None,
    fmax_hz: float | None = None,
    max_seconds: float | None = DEFAULT_MAX_SECONDS_MONO,
    allow_full_mix: bool = False,
    backend: Any | None = None,
    fold_tempo_fn: Any = None,
) -> dict:
    """Transcribe one monophonic pitched stem with per-note confidence and honest guards."""
    if role not in ROLE_RANGES_HZ:
        raise ValueError(f"role must be one of {sorted(ROLE_RANGES_HZ)}")
    default_fmin, default_fmax = ROLE_RANGES_HZ[role]
    lo_hz = float(default_fmin if fmin_hz is None else fmin_hz)
    hi_hz = float(default_fmax if fmax_hz is None else fmax_hz)
    if not (20.0 <= lo_hz < hi_hz <= 4000.0):
        raise ValueError("pitch range must satisfy 20 <= fmin_hz < fmax_hz <= 4000")
    if bpm is not None and not (10.0 <= float(bpm) <= 522.0):
        raise ValueError("bpm must be within 10..522")
    if first_downbeat_s is not None and (not math.isfinite(float(first_downbeat_s)) or float(first_downbeat_s) < 0.0):
        raise ValueError("first_downbeat_s must be finite and >= 0")
    if not (0.03 <= float(minimum_note_seconds) <= 2.0):
        raise ValueError("minimum_note_seconds must be within 0.03..2.0")
    if quantize_grid_beats is not None and not (0.03125 <= float(quantize_grid_beats) <= 4.0):
        raise ValueError("quantize_grid_beats must be null or within 0.03125..4.0")
    if max_seconds is not None and not (1.0 <= float(max_seconds) <= 600.0):
        raise ValueError("max_seconds must be within 1..600")

    audio_mod = backend.audio
    ma = backend.music_analysis
    loaded = audio_mod.load(path, max_seconds=max_seconds)
    mono, rate = ma._analysis_mono(loaded, target_rate=22050)
    if role == "bass" and fmin_hz is None and hi_hz > SUB_FMIN_HZ and _has_sub_tones(mono, rate):
        lo_hz = SUB_FMIN_HZ
    warnings: list[str] = []
    limitations = [
        "Designed for one monophonic pitched source at a time; chords and full mixes degrade or invalidate output.",
        "Repeated notes of one pitch are separated only when the level rises again; an even, tied repeat stays one note. With bpm given, new strikes on the grid are used as well; sounds with a wide, free-running unison can still join fast repeats.",
        "Autocorrelation can still produce octave errors on sub-harmonics, heavy distortion or resonant filters.",
        "A beat is a quarter note (same convention as midi); no FL project or MIDI file was written.",
    ]

    screen = _screen_source(mono, rate, lo_hz, hi_hz)
    if screen["full_mix_detected"]:
        msg = (
            "Audio looks like a full mix (simultaneous low, mid and high energy in "
            f"{screen['broadband_active_share'] * 100:.0f}% of active frames). Pass an isolated monophonic stem, "
            "or set allow_full_mix=true to force an unreliable attempt."
        )
        if not allow_full_mix:
            raise TranscriptionRefused("FULL_MIX_DETECTED", msg, full_mix_check=screen)
        warnings.append(msg)
    elif screen["polyphony_detected"]:
        msg = (
            "Audio looks polyphonic / chordal (non-harmonic concurrent peaks in "
            f"{screen['polyphonic_frame_share'] * 100:.0f}% of checked active frames). A bass stem needs role='bass'; "
            "chords go to transcribe_chords (kind chords). Otherwise pass a monophonic stem, or set allow_full_mix=true to force an unreliable attempt."
        )
        if not allow_full_mix:
            raise TranscriptionRefused("POLYPHONIC_AUDIO_DETECTED", msg, full_mix_check=screen)
        warnings.append(msg)

    # First downbeat source honesty.
    if first_downbeat_s is not None:
        db_s = float(first_downbeat_s)
        db_source: Literal["argument", "assumed_zero"] = "argument"
    else:
        db_s = 0.0
        db_source = "assumed_zero"
        warnings.append("first_downbeat_s was not provided; assumed 0.0 s for beat alignment.")

    # Tempo honesty: without a caller bpm and with a low, ambiguous or missing estimate the beat fields stay null.
    tempo_bpm_used, tempo_source, tempo_warnings = _resolve_bpm_for_stem(loaded, bpm, backend, fold_tempo_fn)
    warnings.extend(tempo_warnings)

    midi_arr, rms, tune_conf, acf_strength, hop_s, frame_offset_s = _pitch_frames_bass_aware(
        mono, rate, fmin=lo_hz, fmax=hi_hz
    )
    midi_arr = _drop_overtone_attacks(midi_arr, mono, rate, hop_s, frame_offset_s)
    grid_times: list[float] = []
    strength: dict[float, float] = {}
    sure = False
    if tempo_bpm_used is not None and quantize_grid_beats is not None:
        step_s = float(quantize_grid_beats) * 60.0 / tempo_bpm_used
        heard = _strike_signal(mono, rate) if step_s >= 0.06 else None
        grid_times, clear = _grid_repeats(mono, rate, _sounding(rms, hop_s, frame_offset_s), step_s, db_s,
                                           with_starts=True, heard=heard, strength=strength)
        sure = clear >= GRID_SURE_SHARE
        if sure and strength:
            grid_times = _drop_held(grid_times, strength, mono, rate, step_s, lo_hz, hi_hz)
    midi_arr, filled_frames = _fill_lost_pitch(midi_arr, rms, int(round(0.6 / hop_s)))
    # Segment contiguous equal-pitch voiced frames.
    raw_segments: list[tuple[int, int, int]] = []
    start_idx: int | None = None
    cur_pitch = -1
    for i, pitch in enumerate(np.append(midi_arr, -1)):
        if pitch >= 0 and start_idx is None:
            start_idx, cur_pitch = i, int(pitch)
        elif start_idx is not None and pitch != cur_pitch:
            if (i - start_idx) * hop_s >= minimum_note_seconds:
                raw_segments.append((start_idx, i, cur_pitch))
            start_idx = i if pitch >= 0 else None
            cur_pitch = int(pitch)

    # Merge same-pitch segments split by a tiny unvoiced dip (<= 50 ms).
    merged: list[tuple[int, int, int]] = []
    max_gap = max(1, int(round(0.05 / hop_s)))
    for seg in raw_segments:
        if merged and seg[2] == merged[-1][2] and seg[0] - merged[-1][1] <= max_gap:
            merged[-1] = (merged[-1][0], seg[1], seg[2])
        else:
            merged.append(seg)
    begins: dict[int, float] = {}
    guessed: set[int] = set()
    if sure:
        midi_arr, merged, begins, unread, guessed = _struck_segments(midi_arr, rms, mono, rate, hop_s, frame_offset_s, grid_times, step_s,
                                                                     lo_hz, hi_hz, float(minimum_note_seconds))
        if unread:
            warnings.append(f"{unread} struck note(s) are left out: no pitch between {lo_hz:g} and {hi_hz:g} Hz could be read there; "
                            "another fmin_hz or fmax_hz may help.")
        if guessed:
            warnings.append(f"{len(guessed)} struck note(s) had no readable pitch and took the pitch of the note before; marked uncertain.")

    # The pitch does not change when a note is repeated: split where the level jumps up again.
    split: list[tuple[int, int, int]] = []
    weakest = WEAK_STRIKE * float(np.median(list(strength.values()))) if sure and strength else 0.0
    if not sure and tempo_bpm_used is not None and quantize_grid_beats is not None:
        grid_times, _clear = _grid_repeats(mono, rate, [(frame_offset_s + a * hop_s, frame_offset_s + b * hop_s) for a, b, _p in merged],
                                   step_s, db_s, heard=heard)
    grid_split = 0
    for s_idx, e_idx, pitch in merged:
        cuts = [s_idx]
        for at in _repeat_onsets(mono, rate, frame_offset_s + s_idx * hop_s, frame_offset_s + e_idx * hop_s, pitch,
                                 float(minimum_note_seconds)):
            if sure and min(abs(at - t) for t in grid_times) < 0.6 * step_s:
                continue
            if weakest > 0.0 and heard is not None:   # the level of a held note may swell; a new note also has a strike
                near = heard[1][np.searchsorted(heard[0], at - 0.03):np.searchsorted(heard[0], at + 0.03)]
                if float(np.max(near, initial=0.0)) < weakest:
                    continue
            cuts.append(min(e_idx - 1, max(cuts[-1] + 1, int(round((at - frame_offset_s) / hop_s)))))
        apart = max(1, int(round(float(minimum_note_seconds) * 0.75 / hop_s)))
        for at in () if sure else grid_times:
            place = int(round((at - frame_offset_s) / hop_s))
            if s_idx + apart <= place <= e_idx - apart and all(abs(place - c) >= apart for c in cuts):
                cuts.append(place)
                grid_split += 1
        cuts.sort()
        split.extend((a, b, pitch) for a, b in zip(cuts, cuts[1:] + [e_idx]) if b > a)
    repeats_split = len(split) - len(merged)
    if sure:
        repeated = [b for a, b in zip(split, split[1:]) if a[2] == b[2] and b[0] - a[1] <= max_gap]
        repeats_split = len(repeated)
        grid_split = sum(1 for note in repeated if note[0] in begins)
    merged = split
    if len(merged) > MAX_NOTES:
        warnings.append(f"only the first {MAX_NOTES} of {len(merged)} notes are returned; shorten max_seconds.")

    if grid_split:
        warnings.append(f"{grid_split} repeated note(s) were separated by strikes heard on the tempo grid; "
                        "wrong when bpm or first_downbeat_s is wrong.")
    p95 = max(1e-9, float(np.percentile(rms, 95))) if rms.size else 1.0
    previous_end_s = 0.0
    notes: list[dict[str, Any]] = []
    before_downbeat_count = 0
    uncertain_count = 0
    spb = 60.0 / tempo_bpm_used if tempo_bpm_used is not None else None
    for s_idx, e_idx, pitch in merged[:MAX_NOTES]:
        found_s = frame_offset_s + s_idx * hop_s
        start_s = max(0.0, begins[s_idx]) if s_idx in begins else _attack_before(mono, rate, found_s, previous_end_s)
        length_s = max(float(minimum_note_seconds), (e_idx - s_idx) * hop_s + found_s - start_s)
        previous_end_s = frame_offset_s + e_idx * hop_s - 0.02
        seg_rms = float(np.median(rms[s_idx:e_idx])) if e_idx > s_idx else 0.0
        vel_norm = max(0.2, min(1.0, 0.2 + 0.8 * math.sqrt(seg_rms / p95)))
        velocity = max(1, min(127, int(round(vel_norm * 127))))
        seg_tune = float(np.median(tune_conf[s_idx:e_idx])) if e_idx > s_idx else 0.0
        seg_acf = float(np.median(acf_strength[s_idx:e_idx])) if e_idx > s_idx else 0.0
        seg_agree = float(np.mean(midi_arr[s_idx:e_idx] == pitch)) if e_idx > s_idx else 0.0
        note_conf = round(max(0.0, min(1.0, 0.45 * seg_acf + 0.30 * seg_agree + 0.25 * seg_tune)), 4)
        if s_idx in guessed:
            note_conf = min(note_conf, 0.3)
        uncertain = note_conf < UNCERTAIN_NOTE_THRESHOLD
        if uncertain:
            uncertain_count += 1
        start_beats: float | None = None
        length_beats: float | None = None
        before_db = False
        if spb is not None:
            raw_sb = (start_s - db_s) / spb
            raw_lb = length_s / spb
            if raw_sb < -1e-6:
                before_db = True
                before_downbeat_count += 1
            if quantize_grid_beats is not None:
                grid = float(quantize_grid_beats)
                start_beats = round(round(raw_sb / grid) * grid, 6)
                length_beats = round(max(grid, round(raw_lb / grid) * grid), 6)
            else:
                start_beats = round(raw_sb, 6)
                length_beats = round(max(1e-4, raw_lb), 6)
            if start_beats < 0.0 and not before_db:
                start_beats = 0.0
        notes.append({
            "start_s": round(start_s, 4),
            "length_s": round(length_s, 4),
            "start_beats": start_beats,
            "length_beats": length_beats,
            "key": int(pitch),
            "velocity": velocity,
            "confidence": note_conf,
            "uncertain": uncertain,
            **({"before_downbeat": True} if before_db else {}),
        })

    by_time = sorted(notes, key=lambda n: n["start_s"])
    for cur, nxt in zip(by_time, by_time[1:]):
        apart_s = nxt["start_s"] - cur["start_s"]
        if 0.0 < apart_s < cur["length_s"]:
            cur["length_s"] = round(apart_s, 4)

    # Keep output monophonic after quantization when beat times exist (never cross zero wrongly).
    if spb is not None:
        notes.sort(key=lambda n: (n["start_beats"], n["start_s"]))
        same_step = sum(1 for a, b in zip(notes, notes[1:]) if a["start_beats"] == b["start_beats"])
        if same_step:
            warnings.append(f"{same_step} note(s) share a grid step with the note before them after quantization; "
                            "use a finer quantize_grid_beats before writing them.")
        for i in range(len(notes) - 1):
            cur, nxt = notes[i], notes[i + 1]
            if cur["start_beats"] is None or nxt["start_beats"] is None:
                continue
            end_b = cur["start_beats"] + cur["length_beats"]
            if end_b > nxt["start_beats"]:
                avail = nxt["start_beats"] - cur["start_beats"]
                if avail > 1e-4:
                    cur["length_beats"] = round(avail, 6)
    else:
        notes.sort(key=lambda n: (n["start_s"], n["key"]))

    if before_downbeat_count > 0:
        warnings.append(
            f"{before_downbeat_count} note(s) start before first_downbeat_s={db_s:g} s "
            "(kept with before_downbeat=true and start_beats of 0 or less; trim or shift before midi write)."
        )
    if uncertain_count > 0:
        warnings.append(f"{uncertain_count} of {len(notes)} note(s) are marked uncertain (confidence < {UNCERTAIN_NOTE_THRESHOLD}).")

    voiced = midi_arr >= 0
    confs = [n["confidence"] for n in notes]
    return {
        "path": loaded.path,
        "sha256": ma._sha256(loaded.path),
        "analyzed_duration_s": round(float(loaded.duration), 4),
        "truncated": bool(loaded.meta.get("truncated", False)),
        "role": role,
        "fmin_hz": lo_hz,
        "fmax_hz": hi_hz,
        "beat_unit": "quarter_note",
        "tempo_bpm_used": tempo_bpm_used,
        "tempo_source": tempo_source,
        "first_downbeat_s": db_s,
        "first_downbeat_source": db_source,
        "quantize_grid_beats": quantize_grid_beats if tempo_bpm_used is not None else None,
        "voiced_frame_share": round(float(np.mean(voiced)), 4) if voiced.size else 0.0,
        "median_note_confidence": round(float(np.median(confs)), 4) if confs else 0.0,
        "note_count": len(notes),
        "confident_note_count": len(notes) - uncertain_count,
        "uncertain_note_count": uncertain_count,
        "repeated_notes_split": repeats_split,
        "repeats_from_grid": grid_split,
        "lost_pitch_filled_s": round(filled_frames * hop_s, 3),
        "notes_before_downbeat_count": before_downbeat_count,
        "notes": notes,
        "full_mix_check": screen,
        "warnings": warnings,
        "limitations": limitations,
    }


# shared grid helper

DEFAULT_MAX_SECONDS_DRUMS = 120.0
DEFAULT_MAX_SECONDS_CHORDS = 120.0
DEFAULT_MAX_SECONDS_PLAN = 90.0
UNCERTAIN_DRUM_THRESHOLD = 0.55
UNCERTAIN_ONE_DRUM_THRESHOLD = 0.40   # a stem with one named drum: a quieter hit is still that drum
DRUM_FULL_MIX_TONAL_SHARE = 0.35
DRUM_CLASSES: tuple[tuple[str, float, float, int], ...] = (
    ("kick", 25.0, 150.0, 36),
    ("snare_clap", 300.0, 2600.0, 38),
    ("hat", 5000.0, 10500.0, 42),
)
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
CHORD_TEMPLATES: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("maj", (0, 4, 7)),
    ("min", (0, 3, 7)),
    ("5", (0, 7)),
    ("sus2", (0, 2, 7)),
    ("sus4", (0, 5, 7)),
    ("min7", (0, 3, 7, 10)),
    ("maj7", (0, 4, 7, 11)),
    ("7", (0, 4, 7, 10)),
    ("dim", (0, 3, 6)),
)
CHORD_MIN_SIMILARITY = 0.68
CHORD_MIN_MARGIN = 0.035
CHORD_ONE_NOTE_SHARE = 0.92   # one pitch class this strong (of a vector of length 1) is a single note, not a chord
CHORD_MAX_HZ = 1000.0        # above this a chord stem holds mostly overtones, which name notes nobody played
# In a sawtooth triad the 3rd and 7th harmonics alone put about 0.4 of the triad tones' level on the seventh.
CHORD_EXTRA_TONE_RATIO = 0.6
PLAN_PPQ = 480
STEM_FIELDS = {"id", "kind", "path", "role", "channel_name", "pattern_name", "midi_channel", "allow_full_mix", "key",
               "minimum_note_seconds", "fmin_hz", "fmax_hz", "minimum_gap_s", "step_beats", "voicing_octave", "track"}
PLAN_MAX_BEATS = 100_000.0


def _resolve_bpm_for_stem(
    loaded: Any,
    bpm: float | None,
    backend: Any,
    fold_tempo_fn: Any,
) -> tuple[float | None, Literal["caller", "estimated", "ambiguous", "unavailable"], list[str]]:
    """Return (bpm_or_None, source, warnings), refining estimated tempo with ``_fit_grid``."""
    if bpm is not None:
        return float(bpm), "caller", []
    ma = backend.music_analysis
    raw_tempo = ma.estimate_tempo(loaded)
    raw_dict = raw_tempo.model_dump(mode="json") if hasattr(raw_tempo, "model_dump") else dict(raw_tempo)
    folded = fold_tempo_fn(raw_dict, None, None) if fold_tempo_fn else raw_dict
    t_conf = str(folded.get("confidence") or "unavailable")
    est_bpm = folded.get("tempo_bpm", folded.get("bpm"))
    if isinstance(est_bpm, (int, float)) and t_conf in ("high", "medium"):
        mono, rate = ma._analysis_mono(loaded)
        env, hop_s = ma._onset_envelope(mono, rate)
        offset_s = _onset_time_offset_s(rate)
        low_env, _ = _low_band_onset_envelope(mono, rate, hop_s)
        if low_env.size == env.size and float(np.max(low_env, initial=0.0)) > 0.25:
            phase_env = 0.65 * low_env + 0.35 * env
        else:
            phase_env = env
        duration_s = float(loaded.duration)
        refined_bpm, phase_s, _ps, _act, phase_conf = _refine_bpm_and_phase(
            phase_env, hop_s, offset_s, float(est_bpm), duration_s
        )
        if phase_conf != "low":
            refined_bpm, _phase_s = _fit_grid(phase_env, hop_s, offset_s, refined_bpm, phase_s, duration_s)
        return float(refined_bpm), "estimated", []
    if t_conf == "ambiguous_octave":
        return None, "ambiguous", [
            "Estimated tempo has octave ambiguity; start_beats and length_beats are null. "
            "Provide bpm explicitly to quantize onto beats."
        ]
    return None, "unavailable", [
        "Tempo could not be estimated reliably; start_beats and length_beats are null. "
        "Provide bpm explicitly to quantize onto beats."
    ]


def _band_flux_envelope(
    spec_mag: np.ndarray, freqs: np.ndarray, lo_hz: float, hi_hz: float
) -> tuple[np.ndarray, np.ndarray]:
    """Return (normalized spectral flux envelope, frame band RMS-like energy) for one band."""
    mask = (freqs >= lo_hz) & (freqs < hi_hz)
    if not np.any(mask):
        zeros = np.zeros(max(0, spec_mag.shape[1] - 1), dtype=np.float64)
        return zeros, np.zeros(spec_mag.shape[1], dtype=np.float64)
    band_mag = spec_mag[mask]
    # True band RMS amplitude (Parseval sum, not per-bin mean which distorts wide vs narrow bands).
    band_energy = np.sqrt(np.sum(band_mag ** 2, axis=0))
    log_mag = np.log1p(100.0 * band_mag)
    flux = np.sum(np.maximum(np.diff(log_mag, axis=1), 0.0), axis=0)
    if flux.size >= 3:
        kernel = min(21, flux.size if flux.size % 2 else flux.size - 1)
        floor = signal.medfilt(flux, kernel_size=max(3, kernel)) if kernel >= 3 else 0.0
        env = np.maximum(flux - floor, 0.0)
    else:
        env = np.maximum(flux, 0.0)
    scale = float(np.percentile(env, 95)) if env.size and np.any(env) else 0.0
    if scale > 0:
        env = env / scale
    return env.astype(np.float64), band_energy.astype(np.float64)


def _tonal_frame_share(mono: np.ndarray, rate: int) -> float:
    """Share of active frames that show strong sustained periodicity (110-1200 Hz)."""
    win = max(512, int(round(0.046 * rate)))
    hop = max(256, int(round(0.046 * rate)))
    if len(mono) < win * 2:
        return 0.0
    starts = np.arange(0, len(mono) - win + 1, hop, dtype=int)
    if starts.size > 160:
        starts = starts[::max(1, starts.size // 160)]
    rms = np.array([math.sqrt(float(np.mean(mono[s:s + win] ** 2))) for s in starts], dtype=np.float64)
    peak_rms = float(np.max(rms, initial=0.0))
    if peak_rms <= 1e-5:
        return 0.0
    active_idx = np.flatnonzero(rms >= peak_rms * 0.15)
    if active_idx.size == 0:
        return 0.0
    tonal = 0
    for idx in active_idx:
        s = int(starts[idx])
        freq, strength = _f0_with_strength(mono[s:s + win], rate, 110.0, 1200.0, unbiased=False)
        if freq > 0.0 and strength >= 0.60:
            tonal += 1
    return float(tonal / active_idx.size)


def _drop_shadow_classes(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Remove a class that is only another drum's own spectrum (a bright kick attack also fills the snare band).

    Two classes that always sound together, at a constant level ratio, cannot be told from one drum: the weaker is dropped."""
    warnings: list[str] = []
    for weak, _lo, _hi, _key in DRUM_CLASSES:
        for strong, _lo2, _hi2, _key2 in DRUM_CLASSES:
            a = [e for e in events if e["drum_class"] == weak]
            b = [e for e in events if e["drum_class"] == strong]
            if weak == strong or len(a) < 4 or len(b) < 4:
                continue
            times = np.array([e["start_s"] for e in b])
            ratios = []
            for e in a:
                i = int(np.argmin(np.abs(times - e["start_s"])))
                if abs(times[i] - e["start_s"]) <= 0.030:
                    ratios.append(20.0 * math.log10((e["energy"] + 1e-12) / (b[i]["energy"] + 1e-12)))
            if len(ratios) < 0.9 * len(a) or len(ratios) < 0.9 * len(b) or float(np.median(ratios)) >= 0.0:
                continue
            spread = float(np.percentile(ratios, 90) - np.percentile(ratios, 10))
            if spread <= 4.0:
                events = [e for e in events if e["drum_class"] != weak]
                warnings.append(f"{len(a)} {weak} hit(s) were dropped: they always sound together with {strong} at the same "
                                "level ratio, so they are most likely that drum's own sound.")
    return events, warnings


def _mark_echoes(events: list[dict[str, Any]], mono: np.ndarray, rate: int) -> int:
    """Kick hits without the attack that the loud kicks have (rumble, delay) are marked as echoes, not removed."""
    kicks = [e for e in events if e["drum_class"] == "kick"]
    if len(kicks) < 4 or rate < 7000:
        return 0
    attack = signal.sosfilt(signal.butter(4, [150.0, 3000.0], btype="bandpass", fs=rate, output="sos"), mono)

    def height(at: float) -> float:
        part = attack[max(0, int((at - 0.015) * rate)):int((at + 0.050) * rate)]
        return float(np.max(np.abs(part), initial=0.0)) + 1e-9

    heights = np.array([height(e["start_s"]) for e in kicks])
    energies = np.array([e["energy"] for e in kicks])
    full = float(np.median(heights[energies >= 0.7 * float(np.max(energies))]))
    marked = 0
    for event, value in zip(kicks, heights):
        others = any(e["drum_class"] != "kick" and abs(e["start_s"] - event["start_s"]) <= 0.03 for e in events)
        if value < 0.18 * full and event["energy"] < 0.75 * float(np.max(energies)) and not others:
            event.update(echo=True, uncertain=True, confidence=min(event["confidence"], 0.4))
            marked += 1
    return marked


def transcribe_drums(
    path: str,
    *,
    role: str = "kit",
    bpm: float | None = None,
    first_downbeat_s: float | None = None,
    quantize_grid_beats: float | None = 0.25,
    minimum_gap_s: float = 0.05,
    max_seconds: float | None = DEFAULT_MAX_SECONDS_DRUMS,
    allow_full_mix: bool = False,
    backend: Any | None = None,
    fold_tempo_fn: Any = None,
) -> dict:
    """Detect drum hit onsets in kick / snare_clap / hat / uncertain classes (read-only).

    Kick, snare/clap and hi-hat detectors run independently so simultaneous hits emit
    multiple classes at the same timestamp. Strong full-band hits that match none of the
    three bands are emitted as ``drum_class="uncertain"``, ``key=None`` rather than guessed.
    ``role`` names the only drum of a stem (kick, snare_clap, hat): then just its detector runs.
    """
    if role != "kit" and role not in {row[0] for row in DRUM_CLASSES}:
        raise ValueError("role must be kit, kick, snare_clap or hat")
    if bpm is not None and not (10.0 <= float(bpm) <= 522.0):
        raise ValueError("bpm must be within 10..522")
    if first_downbeat_s is not None and (not math.isfinite(float(first_downbeat_s)) or float(first_downbeat_s) < 0.0):
        raise ValueError("first_downbeat_s must be finite and >= 0")
    if not (0.02 <= float(minimum_gap_s) <= 0.5):
        raise ValueError("minimum_gap_s must be within 0.02..0.5")
    if quantize_grid_beats is not None and not (0.03125 <= float(quantize_grid_beats) <= 4.0):
        raise ValueError("quantize_grid_beats must be null or within 0.03125..4.0")
    if max_seconds is not None and not (1.0 <= float(max_seconds) <= 600.0):
        raise ValueError("max_seconds must be within 1..600")

    audio_mod = backend.audio
    ma = backend.music_analysis
    loaded = audio_mod.load(path, max_seconds=max_seconds)
    mono, rate = ma._analysis_mono(loaded, target_rate=22050)
    warnings: list[str] = []
    limitations = [
        "Three coarse frequency classes only (kick, snare_clap, hat); toms/perc/rimshots become drum_class='uncertain' with key=null.",
        "Simultaneous hits share the same timestamp (separate detectors per band); overlapping hits inside one band closer than minimum_gap_s merge.",
        "A kick echo that has its own attack (a delay with highs) still counts as a hit.",
        "A beat is a quarter note (same convention as midi); no FL project or MIDI file was written.",
    ]

    # Full-mix screen for drums: a pure drum bus is broadband, so require sustained tonal content as well.
    base_screen = _screen_source(mono, rate, 55.0, 1760.0)
    tonal_share = _tonal_frame_share(mono, rate) if base_screen["broadband_active_share"] >= 0.40 else 0.0
    drum_full_mix = bool(base_screen["broadband_active_share"] >= 0.40 and tonal_share >= DRUM_FULL_MIX_TONAL_SHARE)
    full_mix_check = {
        **base_screen,
        "full_mix_detected": drum_full_mix,
        "tonal_frame_share": round(tonal_share, 4),
    }
    if drum_full_mix:
        msg = (
            "Audio looks like a full mix (broadband energy in "
            f"{base_screen['broadband_active_share'] * 100:.0f}% of active frames and sustained tonal content in "
            f"{tonal_share * 100:.0f}%). Pass an isolated drum stem, or set allow_full_mix=true to force an unreliable attempt."
        )
        if not allow_full_mix:
            raise TranscriptionRefused("FULL_MIX_DETECTED", msg, full_mix_check=full_mix_check)
        warnings.append(msg)

    if first_downbeat_s is not None:
        db_s = float(first_downbeat_s)
        db_source: Literal["argument", "assumed_zero"] = "argument"
    else:
        db_s = 0.0
        db_source = "assumed_zero"
        warnings.append("first_downbeat_s was not provided; assumed 0.0 s for beat alignment.")

    tempo_bpm_used, tempo_source, tempo_warnings = _resolve_bpm_for_stem(loaded, bpm, backend, fold_tempo_fn)
    warnings.extend(tempo_warnings)

    nperseg = 1024 if rate >= 16000 else 512
    hop = nperseg // 4
    events_raw: list[dict[str, Any]] = []
    if len(mono) >= nperseg * 2 and float(np.max(np.abs(mono), initial=0.0)) > 1e-5:
        # Silence in front: a drum on the very first sample of the stem has no "before" and would be missed.
        freqs, _times, spec = signal.stft(
            np.concatenate((np.zeros(nperseg), mono)), fs=rate, window="hann", nperseg=nperseg,
            noverlap=nperseg - hop, boundary=None, padded=False,
        )
        spec_mag = np.abs(spec)
        hop_s = hop / float(rate)
        offset_s = (nperseg * 0.5 + hop - nperseg) / float(rate)
        min_dist = max(1, int(math.ceil(float(minimum_gap_s) / hop_s)))

        # Frame-level total energy (Parseval sum) matching _band_flux_envelope.
        frame_tot = np.sqrt(np.sum(spec_mag ** 2, axis=0)) + 1e-12
        max_tot = float(np.max(frame_tot, initial=0.0))
        class_times: list[float] = []

        for drum_class, lo_hz, hi_hz, gm_key in DRUM_CLASSES:
            if role not in ("kit", drum_class):
                continue
            hi_eff = min(hi_hz, rate * 0.48)
            flux, band_energy = _band_flux_envelope(spec_mag, freqs, lo_hz, hi_eff)
            if flux.size < 3 or float(np.max(flux, initial=0.0)) < 1e-6:
                continue
            band_peak_e = float(np.max(band_energy, initial=0.0))
            if band_peak_e < max_tot * 0.08:
                continue
            thresh = max(0.35, float(np.percentile(flux, 80)) * 1.15)
            peaks, props = signal.find_peaks(flux, height=thresh, prominence=0.28, distance=min_dist)
            peak_flux_max = float(np.max(flux, initial=1.0)) or 1.0
            last_class_t = -1e9
            for idx, p in enumerate(peaks):
                f_idx = int(p) + 1  # flux index p corresponds to spec frame p+1
                e_at = float(band_energy[min(f_idx, band_energy.size - 1)])
                hi_f = min(band_energy.size, f_idx + 3)
                e_win = float(np.max(band_energy[f_idx:hi_f])) if hi_f > f_idx else e_at
                tot_win = float(np.max(frame_tot[f_idx:hi_f])) if hi_f > f_idx else float(frame_tot[min(f_idx, frame_tot.size - 1)])
                e_ratio = e_win / (tot_win + 1e-12)
                # Also require energy to rise over the pre-onset frame (rejects decaying body sweeps).
                prev_e = float(band_energy[max(0, f_idx - 2)]) if f_idx > 0 else 0.0
                if e_win < max_tot * 0.06 or e_win < band_peak_e * 0.14 or e_win <= prev_e * 1.05:
                    continue
                if drum_class == "kick" and e_ratio < 0.35:
                    continue
                if drum_class == "snare_clap" and (e_ratio < 0.08 or e_win < band_peak_e * 0.55):
                    continue
                if drum_class == "hat" and e_ratio < 0.08:
                    continue
                # Refine onset timestamp with parabolic interpolation on flux.
                t_idx = float(p)
                if 0 < p < flux.size - 1:
                    a0, b0, c0 = float(flux[p - 1]), float(flux[p]), float(flux[p + 1])
                    denom = a0 - 2.0 * b0 + c0
                    if denom != 0:
                        t_idx += max(-0.5, min(0.5, 0.5 * (a0 - c0) / denom))
                start_s = max(0.0, offset_s + t_idx * hop_s)
                if start_s - last_class_t < float(minimum_gap_s):
                    continue
                last_class_t = start_s
                prom = float(props["prominences"][idx]) if "prominences" in props else 0.3
                flux_norm = min(1.0, float(flux[p]) / peak_flux_max)
                prom_norm = min(1.0, prom / max(0.5, peak_flux_max * 0.7))
                ratio_norm = min(1.0, e_ratio / 0.55)
                conf = round(max(0.0, min(1.0, 0.40 * flux_norm + 0.35 * prom_norm + 0.25 * ratio_norm)), 4)
                uncertain = conf < (UNCERTAIN_DRUM_THRESHOLD if role == "kit" else UNCERTAIN_ONE_DRUM_THRESHOLD)
                vel = max(1, min(127, int(round((0.25 + 0.75 * min(1.0, e_win / (max_tot + 1e-12))) * 127))))
                class_times.append(start_s)
                events_raw.append({
                    "drum_class": drum_class,
                    "key": gm_key,
                    "energy": e_win,
                    "start_s": start_s,
                    "length_s": 0.06,
                    "velocity": vel,
                    "confidence": conf,
                    "uncertain": uncertain,
                })

        # Unmatched strong full-band hits (e.g. toms, perc, rimshot) -> drum_class="uncertain", key=None.
        full_flux, _ = _band_flux_envelope(spec_mag, freqs, 25.0, rate * 0.48)
        if role == "kit" and full_flux.size >= 3 and float(np.max(full_flux, initial=0.0)) > 1e-6:
            f_thresh = max(0.45, float(np.percentile(full_flux, 85)) * 1.25)
            f_peaks, _ = signal.find_peaks(full_flux, height=f_thresh, prominence=0.35, distance=min_dist)
            for p in f_peaks:
                start_s = max(0.0, offset_s + float(p) * hop_s)
                if any(abs(start_s - ct) <= 0.030 for ct in class_times):
                    continue
                f_idx = min(frame_tot.size - 1, int(p) + 1)
                e_win = float(np.max(frame_tot[f_idx:min(frame_tot.size, f_idx + 3)]))
                if e_win < max_tot * 0.12:
                    continue
                vel = max(1, min(127, int(round((0.25 + 0.75 * min(1.0, e_win / (max_tot + 1e-12))) * 127))))
                events_raw.append({
                    "drum_class": "uncertain",
                    "key": None,
                    "start_s": start_s,
                    "length_s": 0.06,
                    "velocity": vel,
                    "confidence": 0.30,
                    "uncertain": True,
                })

    echoes = _mark_echoes(events_raw, mono, rate)
    if echoes:
        warnings.append(f"{echoes} low hit(s) have no attack of their own (echo or rumble inside the kick sample): marked echo=true and "
                        "uncertain. Leave them out when you write the kick; the sample brings them itself.")
    if role == "kit":
        events_raw, dropped = _drop_shadow_classes(events_raw)
        warnings.extend(dropped)
        if len({e["drum_class"] for e in events_raw} - {"uncertain"}) > 1:
            warnings.append("Classes come from frequency bands: one bright drum can be reported as two. For a stem with "
                            "a single drum pass role=kick, snare_clap or hat.")
    events_raw.sort(key=lambda e: (e["start_s"], e["drum_class"]))
    if len(events_raw) > MAX_NOTES:
        warnings.append(f"only the first {MAX_NOTES} of {len(events_raw)} drum hit(s) are returned; shorten max_seconds.")
    events_raw = events_raw[:MAX_NOTES]

    spb = 60.0 / tempo_bpm_used if tempo_bpm_used is not None else None
    hits: list[dict[str, Any]] = []
    before_downbeat_count = 0
    uncertain_count = 0
    per_class: dict[str, int] = {"kick": 0, "snare_clap": 0, "hat": 0, "uncertain": 0}
    for ev in events_raw:
        if ev["uncertain"]:
            uncertain_count += 1
        per_class[ev["drum_class"]] = per_class.get(ev["drum_class"], 0) + 1
        start_beats: float | None = None
        length_beats: float | None = None
        before_db = False
        if spb is not None:
            raw_sb = (ev["start_s"] - db_s) / spb
            raw_lb = ev["length_s"] / spb
            if raw_sb < -1e-6:
                before_db = True
                before_downbeat_count += 1
            if quantize_grid_beats is not None:
                grid = float(quantize_grid_beats)
                start_beats = round(round(raw_sb / grid) * grid, 6)
                length_beats = round(max(grid, round(raw_lb / grid) * grid), 6)
            else:
                start_beats = round(raw_sb, 6)
                length_beats = round(max(1e-4, raw_lb), 6)
            if start_beats < 0.0 and not before_db:
                start_beats = 0.0
        hits.append({
            "drum_class": ev["drum_class"],
            "key": ev["key"],
            "start_s": round(ev["start_s"], 4),
            "length_s": round(ev["length_s"], 4),
            "start_beats": start_beats,
            "length_beats": length_beats,
            "velocity": ev["velocity"],
            "confidence": ev["confidence"],
            "uncertain": ev["uncertain"],
            **({"echo": True} if ev.get("echo") else {}),
            **({"before_downbeat": True} if before_db else {}),
        })

    # Count simultaneous multi-class hit groups (within 25 ms).
    sim_groups = 0
    i = 0
    while i < len(hits):
        j = i + 1
        classes_at = {hits[i]["drum_class"]}
        while j < len(hits) and hits[j]["start_s"] - hits[i]["start_s"] <= 0.025:
            classes_at.add(hits[j]["drum_class"])
            j += 1
        if len(classes_at) > 1:
            sim_groups += 1
        i = j

    if before_downbeat_count > 0:
        warnings.append(
            f"{before_downbeat_count} hit(s) start before first_downbeat_s={db_s:g} s "
            "(kept with before_downbeat=true and start_beats of 0 or less; trim or shift before midi write)."
        )
    if uncertain_count > 0:
        warnings.append(f"{uncertain_count} of {len(hits)} hit(s) are marked uncertain.")

    return {
        "path": loaded.path,
        "sha256": ma._sha256(loaded.path),
        "analyzed_duration_s": round(float(loaded.duration), 4),
        "truncated": bool(loaded.meta.get("truncated", False)),
        "role": role,
        "beat_unit": "quarter_note",
        "tempo_bpm_used": tempo_bpm_used,
        "tempo_source": tempo_source,
        "first_downbeat_s": db_s,
        "first_downbeat_source": db_source,
        "quantize_grid_beats": quantize_grid_beats if tempo_bpm_used is not None else None,
        "hit_count": len(hits),
        "confident_hit_count": len(hits) - uncertain_count,
        "uncertain_hit_count": uncertain_count,
        "hits_before_downbeat_count": before_downbeat_count,
        "simultaneous_hit_groups": sim_groups,
        "counts_by_class": per_class,
        "hits": hits,
        "full_mix_check": full_mix_check,
        "warnings": warnings,
        "limitations": limitations,
    }


def _build_chord_matrix() -> tuple[list[tuple[str, str, tuple[int, ...]]], np.ndarray]:
    meta: list[tuple[str, str, tuple[int, ...]]] = []
    rows: list[np.ndarray] = []
    for root in range(12):
        for quality, intervals in CHORD_TEMPLATES:
            vec = np.zeros(12, dtype=np.float64)
            for iv in intervals:
                vec[(root + iv) % 12] = 1.0
            vec /= np.linalg.norm(vec)
            meta.append((NOTE_NAMES[root], quality, tuple((root + iv) % 12 for iv in intervals)))
            rows.append(vec)
    return meta, np.vstack(rows)


_CHORD_META, _CHORD_MATRIX = _build_chord_matrix()


def _choose_chord(chroma: np.ndarray, sims: np.ndarray) -> tuple[int, int]:
    """(chosen, best rival) template rows: a seventh must be played, not only heard as an overtone of the triad.

    A template holding all tones of the chosen chord, or only some of them, names the same sound and is no rival."""
    best = int(np.argmax(sims))
    root, quality, pcs = _CHORD_META[best]
    if len(pcs) == 4 and chroma[pcs[3]] < CHORD_EXTRA_TONE_RATIO * float(np.mean(chroma[list(pcs[:3])])):
        best = next(i for i, row in enumerate(_CHORD_META) if row[2] == pcs[:3] and row[0] == root)
    chosen = set(_CHORD_META[best][2])
    rival = next(int(i) for i in np.argsort(sims)[::-1]
                 if not (chosen <= set(_CHORD_META[i][2]) or chosen >= set(_CHORD_META[i][2])))
    return best, rival


def _peak_chroma(seg: np.ndarray, rate: int) -> np.ndarray:
    """12 pitch classes from the peaks of the spectrum (65-1000 Hz). Whole bins would let one loud note leak into its neighbours."""
    size = 4096 if rate >= 16000 else 2048
    if len(seg) < size:
        seg = np.pad(seg, (0, size - len(seg)))
    freqs, _, spec = signal.stft(seg, fs=rate, window="hann", nperseg=size, noverlap=size * 3 // 4, nfft=size * 4,
                                 boundary=None, padded=False)
    mag = np.sqrt(np.mean(np.abs(spec) ** 2, axis=1))
    mag[(freqs < 65.0) | (freqs > min(CHORD_MAX_HZ, rate * 0.48))] = 0.0
    chroma = np.zeros(12, dtype=np.float64)
    top = float(np.max(mag, initial=0.0))
    if top <= 0.0:
        return chroma
    for k in signal.find_peaks(mag, height=top * 0.02, distance=5)[0]:
        chroma[int(round(69.0 + 12.0 * math.log2(float(freqs[k]) / 440.0))) % 12] += float(mag[k])
    return chroma


def transcribe_chords(
    path: str,
    *,
    bpm: float | None = None,
    first_downbeat_s: float | None = None,
    step_beats: int = 4,
    beats_per_bar: int = 4,
    voicing_octave: int = 4,
    max_seconds: float | None = DEFAULT_MAX_SECONDS_CHORDS,
    allow_full_mix: bool = False,
    backend: Any | None = None,
    fold_tempo_fn: Any = None,
    engine: str = "auto",
    root: Path | None = None,
) -> dict:
    """Estimate one chord label per bar or half-bar from windowed chroma (read-only).

    Silent, weak or ambiguous windows emit ``chord=None``, ``keys=[]`` and ``uncertain=True``
    rather than guessing. Not full polyphonic note transcription. ``engine`` as in ``estimate_beat_grid``:
    with the model the chroma comes from the notes the local pitch model hears.
    """
    if bpm is not None and not (10.0 <= float(bpm) <= 522.0):
        raise ValueError("bpm must be within 10..522")
    if first_downbeat_s is not None and (not math.isfinite(float(first_downbeat_s)) or float(first_downbeat_s) < 0.0):
        raise ValueError("first_downbeat_s must be finite and >= 0")
    if step_beats not in (2, 4):
        raise ValueError("step_beats must be 2 or 4")
    if type(beats_per_bar) is not int or not 1 <= beats_per_bar <= 16:
        raise ValueError("beats_per_bar must be an integer within 1..16")
    if type(voicing_octave) is not int or not 2 <= voicing_octave <= 6:
        raise ValueError("voicing_octave must be an integer within 2..6")
    if max_seconds is not None and not (1.0 <= float(max_seconds) <= 600.0):
        raise ValueError("max_seconds must be within 1..600")
    use_model = _use_model(engine, "chords", root)

    audio_mod = backend.audio
    ma = backend.music_analysis
    loaded = audio_mod.load(path, max_seconds=max_seconds)
    mono, rate = ma._analysis_mono(loaded, target_rate=22050)
    warnings: list[str] = []
    limitations = [
        "One chord label per bar or half-bar from 12-bin chroma; not full polyphonic note transcription.",
        "Only 65-1000 Hz is read: chords voiced entirely above C6 are not seen.",
        "Extensions, inversions, bass movement and fast passing chords are collapsed to the closest template.",
        "A beat is a quarter note (same convention as midi); no FL project or MIDI file was written.",
    ]

    # Do NOT refuse polyphony (chords are polyphonic); refuse full mix unless explicitly allowed.
    screen = _screen_source(mono, rate, 65.0, 2000.0)
    if screen["full_mix_detected"]:
        msg = (
            "Audio looks like a full mix (simultaneous low, mid and high energy in "
            f"{screen['broadband_active_share'] * 100:.0f}% of active frames). Pass an isolated chord/pad/stab stem, "
            "or set allow_full_mix=true to force an unreliable attempt."
        )
        if not allow_full_mix:
            raise TranscriptionRefused("FULL_MIX_DETECTED", msg, full_mix_check=screen)
        warnings.append(msg)

    if first_downbeat_s is not None:
        db_s = float(first_downbeat_s)
        db_source: Literal["argument", "assumed_zero"] = "argument"
    else:
        db_s = 0.0
        db_source = "assumed_zero"
        warnings.append("first_downbeat_s was not provided; assumed 0.0 s for bar/half-bar alignment.")
    if beats_per_bar % step_beats and step_beats % beats_per_bar:
        warnings.append(f"windows of {step_beats} beats do not line up with bars of {beats_per_bar} beats.")

    tempo_bpm_used, tempo_source, tempo_warnings = _resolve_bpm_for_stem(loaded, bpm, backend, fold_tempo_fn)
    warnings.extend(tempo_warnings)

    if tempo_bpm_used is None:
        return {
            "path": loaded.path,
            "sha256": ma._sha256(loaded.path),
            "analyzed_duration_s": round(float(loaded.duration), 4),
            "truncated": bool(loaded.meta.get("truncated", False)),
            "beat_unit": "quarter_note",
            "tempo_bpm_used": None,
            "tempo_source": tempo_source,
            "first_downbeat_s": db_s,
            "first_downbeat_source": db_source,
            "step_beats": step_beats,
            "beats_per_bar": beats_per_bar,
            "voicing_octave": voicing_octave,
            "window_count": 0,
            "detected_chord_count": 0,
            "null_window_count": 0,
            "chords": [],
            "full_mix_check": screen,
            "warnings": warnings,
            "limitations": limitations,
            "engine": "model" if use_model else "basic",
        }

    activity = None
    if use_model:
        try:
            activity = open_ear.pitch_activity(loaded.samples, loaded.rate, root)
        except Exception as exc:  # noqa: BLE001 - onnxruntime raises its own error types
            warnings.append(_model_failed(engine, "pitch", exc))
        else:
            limitations[:2] = [
                "One chord label per bar or half-bar from the notes a local model heard, reduced to 12 pitch classes; "
                "the notes themselves are not transcribed.",
                "Notes below C2 (MIDI 36) do not count; the model can miss notes or hear some that were not played.",
            ]

    spb = 60.0 / tempo_bpm_used
    win_dur_s = float(step_beats) * spb
    duration_s = float(loaded.duration)
    base_midi = (voicing_octave + 1) * 12

    # Global active RMS floor so silent bars return chord=None.
    win_rms_list: list[float] = []
    windows: list[tuple[int, float, float]] = []
    idx = 0
    while True:
        s_s = db_s + idx * win_dur_s
        e_s = s_s + win_dur_s
        if s_s >= duration_s - 0.05:
            break
        s_n = max(0, int(round(s_s * rate)))
        e_n = min(len(mono), int(round(e_s * rate)))
        if e_n - s_n < max(512, int(0.08 * rate)):
            break
        seg = mono[s_n:e_n]
        win_rms_list.append(math.sqrt(float(np.mean(seg ** 2))))
        windows.append((idx, s_s, min(e_s, duration_s)))
        idx += 1

    peak_rms = max(win_rms_list, default=0.0)
    silence_floor = max(1e-4, peak_rms * 0.12)
    chords: list[dict[str, Any]] = []
    detected = 0
    null_count = 0
    for (w_idx, s_s, e_s), w_rms in zip(windows, win_rms_list):
        start_beats = round(float(w_idx * step_beats), 6)
        length_beats = round(float(step_beats), 6)
        if w_rms < silence_floor:
            null_count += 1
            chords.append({
                "start_s": round(s_s, 4),
                "length_s": round(e_s - s_s, 4),
                "start_beats": start_beats,
                "length_beats": length_beats,
                "chord": None,
                "root": None,
                "quality": None,
                "keys": [],
                "similarity": 0.0,
                "margin": 0.0,
                "runner_up": None,
                "confidence": 0.0,
                "uncertain": True,
                "reason": "silent",
                **({} if activity is None else {"pitch_names": []}),
            })
            continue
        seg = mono[int(round(s_s * rate)):min(len(mono), int(round(e_s * rate)))]
        if activity is None:
            chroma, heard = _peak_chroma(seg, rate), {}
        else:
            chroma = open_ear.pitch_classes(*activity, s_s, e_s)
            strongest = np.argsort(-chroma, kind="stable")
            heard = {"pitch_names": [NOTE_NAMES[pc] for pc in strongest if chroma[pc] >= 0.25]}
        norm = float(np.linalg.norm(chroma))
        if norm <= 1e-12:
            null_count += 1
            chords.append({
                "start_s": round(s_s, 4),
                "length_s": round(e_s - s_s, 4),
                "start_beats": start_beats,
                "length_beats": length_beats,
                "chord": None, "root": None, "quality": None, "keys": [],
                "similarity": 0.0, "margin": 0.0, "runner_up": None,
                "confidence": 0.0, "uncertain": True, "reason": "no_chroma", **heard,
            })
            continue
        chroma /= norm
        sims = _CHORD_MATRIX @ chroma
        best_i, runner_i = _choose_chord(chroma, sims)
        best_sim, runner_sim = float(sims[best_i]), float(sims[runner_i])
        margin = max(0.0, best_sim - runner_sim)
        r_name, r_qual, _r_pcs = _CHORD_META[runner_i]
        runner_label = f"{r_name} {r_qual}"
        one_note = float(np.max(chroma)) >= CHORD_ONE_NOTE_SHARE
        if one_note or best_sim < CHORD_MIN_SIMILARITY or margin < CHORD_MIN_MARGIN:
            null_count += 1
            chords.append({
                "start_s": round(s_s, 4),
                "length_s": round(e_s - s_s, 4),
                "start_beats": start_beats,
                "length_beats": length_beats,
                "chord": None,
                "root": None,
                "quality": None,
                "keys": [],
                "similarity": round(best_sim, 4),
                "margin": round(margin, 4),
                "runner_up": runner_label,
                "confidence": round(max(0.0, min(1.0, best_sim * 0.5)), 4),
                "uncertain": True,
                "reason": "one_note" if one_note else "ambiguous_or_weak",
                **heard,
            })
            continue
        b_name, b_qual, b_pcs = _CHORD_META[best_i]
        # Build ascending close voicing starting from root in voicing_octave.
        root_pc = NOTE_NAMES.index(b_name)
        keys = [base_midi + root_pc]
        for pc in b_pcs[1:]:
            offset = (pc - root_pc) % 12
            keys.append(base_midi + root_pc + offset)
        keys = [k for k in keys if 0 <= k <= 127]
        conf = round(max(0.0, min(1.0, 0.55 * best_sim + 0.45 * min(1.0, margin / 0.18))), 4)
        detected += 1
        chords.append({
            "start_s": round(s_s, 4),
            "length_s": round(e_s - s_s, 4),
            "start_beats": start_beats,
            "length_beats": length_beats,
            "chord": f"{b_name} {b_qual}",
            "root": b_name,
            "quality": b_qual,
            "keys": keys,
            "similarity": round(best_sim, 4),
            "margin": round(margin, 4),
            "runner_up": runner_label,
            "confidence": conf,
            "uncertain": False,
            **heard,
        })

    if null_count > 0:
        warnings.append(f"{null_count} of {len(chords)} window(s) returned chord=null (silent, weak or ambiguous).")
    return {
        "path": loaded.path,
        "sha256": ma._sha256(loaded.path),
        "analyzed_duration_s": round(duration_s, 4),
        "truncated": bool(loaded.meta.get("truncated", False)),
        "beat_unit": "quarter_note",
        "tempo_bpm_used": tempo_bpm_used,
        "tempo_source": tempo_source,
        "first_downbeat_s": db_s,
        "first_downbeat_source": db_source,
        "step_beats": step_beats,
        "beats_per_bar": beats_per_bar,
        "voicing_octave": voicing_octave,
        "window_count": len(chords),
        "detected_chord_count": detected,
        "null_window_count": null_count,
        "chords": chords,
        "full_mix_check": screen,
        "warnings": warnings,
        "limitations": limitations,
        "engine": "basic" if activity is None else "model",
    }


def _sanitize_notes_for_midi(
    raw_notes: list[dict[str, Any]],
    *,
    include_uncertain: bool,
    ppq: int = PLAN_PPQ,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Filter and trim notes so ``midi write`` never hits negative starts or OVERLAPPING_NOTES."""
    stats = {
        "input_count": len(raw_notes),
        "omitted_uncertain_count": 0,
        "omitted_no_key_count": 0,
        "omitted_before_downbeat_count": 0,
        "omitted_out_of_range_count": 0,
        "deduped_same_tick_count": 0,
        "trimmed_overlaps_count": 0,
    }
    by_key: dict[int, list[dict[str, Any]]] = {}
    for n in raw_notes:
        if n.get("uncertain") and not include_uncertain:
            stats["omitted_uncertain_count"] += 1
            continue
        key = n.get("key")
        if type(key) is not int or not (0 <= key <= 127):
            stats["omitted_no_key_count"] += 1
            continue
        sb = n.get("start_beats")
        lb = n.get("length_beats")
        if not isinstance(sb, (int, float)) or not isinstance(lb, (int, float)):
            stats["omitted_before_downbeat_count"] += 1
            continue
        if sb < 0.0:
            stats["omitted_before_downbeat_count"] += 1
            continue
        if sb > PLAN_MAX_BEATS or lb <= 0.0:
            stats["omitted_out_of_range_count"] += 1
            continue
        start_tick = int(round(float(sb) * ppq))
        len_tick = max(1, int(round(float(lb) * ppq)))
        vel = max(1, min(127, int(round(float(n.get("velocity", 100))))))
        conf = float(n.get("confidence", 0.5))
        by_key.setdefault(key, []).append({
            "key": key,
            "start_tick": start_tick,
            "len_tick": len_tick,
            "velocity": vel,
            "confidence": conf,
        })

    cleaned: list[dict[str, Any]] = []
    for key in sorted(by_key):
        items = sorted(by_key[key], key=lambda x: (x["start_tick"], -x["confidence"], -x["velocity"]))
        deduped: list[dict[str, Any]] = []
        for item in items:
            if deduped and item["start_tick"] == deduped[-1]["start_tick"]:
                stats["deduped_same_tick_count"] += 1
                continue
            deduped.append(item)
        for i in range(len(deduped) - 1):
            cur, nxt = deduped[i], deduped[i + 1]
            if cur["start_tick"] + cur["len_tick"] > nxt["start_tick"]:
                new_len = nxt["start_tick"] - cur["start_tick"]
                if new_len >= 1:
                    cur["len_tick"] = new_len
                    stats["trimmed_overlaps_count"] += 1
        for item in deduped:
            cleaned.append({
                "start_beats": round(item["start_tick"] / float(ppq), 6),
                "length_beats": round(item["len_tick"] / float(ppq), 6),
                "key": item["key"],
                "velocity": item["velocity"],
            })
    cleaned.sort(key=lambda n: (n["start_beats"], n["key"]))
    if len(cleaned) > MAX_NOTES:
        stats["omitted_out_of_range_count"] += len(cleaned) - MAX_NOTES
        cleaned = cleaned[:MAX_NOTES]
    return cleaned, stats


def build_stem_plan(
    stems: list[dict[str, Any]],
    *,
    bpm: float | None = None,
    grid_path: str | None = None,
    first_downbeat_s: float | None = None,
    quantize_grid_beats: float | None = 0.25,
    beats_per_bar: int = 4,
    include_uncertain: bool = False,
    project_flp: str | None = None,
    max_seconds: float | None = DEFAULT_MAX_SECONDS_PLAN,
    backend: Any | None = None,
    fold_tempo_fn: Any = None,
    root: Path | None = None,
) -> dict:
    """Build a read-only multi-stem note plan ready for ``midi write`` and ``fl_edit_project`` (dry_run=true)."""
    if not isinstance(stems, list) or not (1 <= len(stems) <= 16):
        raise ValueError("stems must be a list of 1..16 objects")
    if bpm is not None and not (10.0 <= float(bpm) <= 522.0):
        raise ValueError("bpm must be within 10..522")
    if first_downbeat_s is not None and (not math.isfinite(float(first_downbeat_s)) or float(first_downbeat_s) < 0.0):
        raise ValueError("first_downbeat_s must be finite and >= 0")
    if type(beats_per_bar) is not int or not 1 <= beats_per_bar <= 16:
        raise ValueError("beats_per_bar must be an integer within 1..16")
    if max_seconds is not None and not (1.0 <= float(max_seconds) <= 300.0):
        raise ValueError("max_seconds must be within 1..300")

    seen: set[str] = set()
    for idx, spec in enumerate(stems):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,63}", str(spec.get("id"))) or spec["id"].lower() in seen:
            raise ValueError(f"stems[{idx}].id must be unique and use only letters, digits, space, _ and - (it names a file)")
        seen.add(spec["id"].lower())
        unknown = set(spec) - STEM_FIELDS
        if unknown:
            raise ValueError(f"stems[{idx}] has unknown fields: {sorted(unknown)}")
        if "track" in spec and (type(spec["track"]) is not int or not 1 <= spec["track"] <= 500):
            raise ValueError(f"stems[{idx}].track must be a playlist track, 1..500")
        if "key" in spec and (spec["kind"] != "drums" or type(spec["key"]) is not int or not 0 <= spec["key"] <= 127):
            raise ValueError(f"stems[{idx}].key is for drums only, an integer within 0..127")
    warnings: list[str] = []
    grid_info: dict[str, Any] | None = None
    tempo_used = float(bpm) if bpm is not None else None
    tempo_source: str = "caller" if bpm is not None else "unavailable"
    db_s = float(first_downbeat_s) if first_downbeat_s is not None else None
    db_source = "argument" if first_downbeat_s is not None else "assumed_zero"

    if tempo_used is None or db_s is None:
        g_target = grid_path or str(stems[0]["path"])
        grid_info = estimate_beat_grid(
            g_target, expected_bpm=bpm, beats_per_bar=beats_per_bar,
            max_seconds=max_seconds, include_beats=False,
            backend=backend, fold_tempo_fn=fold_tempo_fn, root=root,
        )
        if tempo_used is None and isinstance(grid_info.get("bpm"), (int, float)) and grid_info.get("tempo_confidence") in ("high", "medium"):
            tempo_used = float(grid_info["bpm"])
            tempo_source = "beat_grid"
        elif tempo_used is None:
            warnings.append("Beat grid could not establish a reliable BPM; stem plans may have null beat times.")
        if db_s is None:
            if isinstance(grid_info.get("first_downbeat_s"), (int, float)):
                db_s = float(grid_info["first_downbeat_s"])
                db_source = "beat_grid"
            else:
                db_s = 0.0
                db_source = "assumed_zero"
                warnings.append("first_downbeat_s could not be determined from beat_grid; assumed 0.0 s.")

    stem_results: list[dict[str, Any]] = []
    edit_patterns: list[dict[str, Any]] = []
    edit_clips: list[dict[str, Any]] = []
    total_notes = 0
    total_omitted_uncertain = 0
    for idx, spec in enumerate(stems):
        stem_id = str(spec["id"])
        kind = str(spec["kind"])
        stem_path = str(spec["path"])
        ch_name = str(spec.get("channel_name") or stem_id)
        pat_name = str(spec.get("pattern_name") or stem_id)
        midi_ch = int(spec.get("midi_channel", 9 if kind == "drums" else min(15, idx)))
        allow_fm = bool(spec.get("allow_full_mix", False))
        try:
            if kind == "mono":
                raw = transcribe_monophonic_detailed(
                    stem_path, role=spec.get("role", "auto"), bpm=tempo_used, first_downbeat_s=db_s,
                    quantize_grid_beats=quantize_grid_beats,
                    minimum_note_seconds=float(spec.get("minimum_note_seconds", 0.08)),
                    fmin_hz=spec.get("fmin_hz"), fmax_hz=spec.get("fmax_hz"),
                    max_seconds=max_seconds, allow_full_mix=allow_fm,
                    backend=backend, fold_tempo_fn=fold_tempo_fn,
                )
                raw_notes = list(raw["notes"])
                stem_warnings = list(raw["warnings"])
            elif kind == "drums":
                raw = transcribe_drums(
                    stem_path, role=spec.get("role", "kit"), bpm=tempo_used, first_downbeat_s=db_s,
                    quantize_grid_beats=quantize_grid_beats,
                    minimum_gap_s=float(spec.get("minimum_gap_s", 0.05)),
                    max_seconds=max_seconds, allow_full_mix=allow_fm,
                    backend=backend, fold_tempo_fn=fold_tempo_fn,
                )
                raw_notes = list(raw["hits"])
                stem_warnings = list(raw["warnings"])
                if "key" in spec:       # one sampler channel plays its sample untuned on one key (C5 = 60)
                    raw_notes = [{**hit, "key": spec["key"]} for hit in raw_notes if hit["key"] is not None]
                elif raw_notes:
                    stem_warnings.append("Keys are General MIDI drums (36, 38, 42); an FL sampler channel would play them "
                                         "transposed: pass key=60 for a stem that goes to one sampler.")
            elif kind == "chords":
                raw = transcribe_chords(
                    stem_path, bpm=tempo_used, first_downbeat_s=db_s,
                    step_beats=int(spec.get("step_beats", 4)),
                    beats_per_bar=beats_per_bar,
                    voicing_octave=int(spec.get("voicing_octave", 4)),
                    max_seconds=max_seconds, allow_full_mix=allow_fm,
                    backend=backend, fold_tempo_fn=fold_tempo_fn, root=root,
                )
                raw_notes = []
                for ch in raw["chords"]:
                    if ch.get("chord") is None:
                        continue
                    for key in ch["keys"]:
                        raw_notes.append({
                            "start_beats": ch["start_beats"],
                            "length_beats": ch["length_beats"],
                            "key": int(key),
                            "velocity": 96,
                            "confidence": ch["confidence"],
                            "uncertain": ch["uncertain"],
                        })
                stem_warnings = list(raw["warnings"])
            else:
                raise ValueError(f"stems[{idx}].kind must be 'mono', 'drums' or 'chords'")
        except TranscriptionRefused as exc:
            stem_results.append({
                "id": stem_id, "kind": kind, "path": stem_path, "ok": False,
                "code": exc.code, "message": exc.message, "details": exc.details,
                "note_count": 0, "omitted_uncertain_count": 0,
            })
            warnings.append(f"stem '{stem_id}' refused: {exc.code}")
            continue

        cleaned, stats = _sanitize_notes_for_midi(raw_notes, include_uncertain=include_uncertain)
        total_notes += len(cleaned)
        total_omitted_uncertain += stats["omitted_uncertain_count"]
        midi_req: dict[str, Any] | None = None
        if cleaned and tempo_used is not None:
            midi_req = {
                "action": "write",
                "path": f"projects/_midi/{stem_id}.mid",
                "bpm": round(tempo_used, 3),
                "ppq": PLAN_PPQ,
                "time_signature": [beats_per_bar, 4],
                "track_name": pat_name,
                "midi_channel": midi_ch,
                "notes": cleaned,
            }
            max_end_beats = max(n["start_beats"] + n["length_beats"] for n in cleaned)
            bars_needed = max(1, int(math.ceil(max_end_beats / float(beats_per_bar))))
            edit_patterns.append({
                "id": stem_id,
                "channel_name": ch_name,
                "name": pat_name,
                "notes": cleaned,
            })
            edit_clips.append({
                "pattern": stem_id,
                "track": spec.get("track", idx + 1),
                "bar_start": 1,
                "bars": bars_needed,
            })
        stem_results.append({
            "id": stem_id,
            "kind": kind,
            "path": raw["path"],
            "ok": True,
            "note_count": len(cleaned),
            "omitted_uncertain_count": stats["omitted_uncertain_count"],
            "stats": stats,
            "warnings": stem_warnings,
            "midi_write_request": midi_req,
        })

    edit_req: dict[str, Any] | None = None
    if edit_patterns:
        if any("track" not in spec for spec in stems):
            warnings.append("Playlist tracks were numbered from 1; if the project already has clips there, give each stem "
                            "an empty track.")
        edit_req = {
            "project_flp": project_flp or "projects/<open-project>.flp",
            "patterns": edit_patterns,
            "clips": edit_clips,
            "replace_playlist": False,
            "dry_run": True,
        }
    return {
        "beat_unit": "quarter_note",
        "tempo_bpm_used": tempo_used,
        "tempo_source": tempo_source,
        "first_downbeat_s": db_s,
        "first_downbeat_source": db_source,
        "beats_per_bar": beats_per_bar,
        "include_uncertain": bool(include_uncertain),
        "stem_count": len(stem_results),
        "total_note_count": total_notes,
        "total_omitted_uncertain_count": total_omitted_uncertain,
        "grid": grid_info,
        "stems": stem_results,
        "fl_edit_project_request": edit_req,
        "warnings": warnings,
        "limitations": [
            "Read-only plan only: no MIDI file, FLP file or live FL state was modified.",
            "Uncertain notes are omitted by default (include_uncertain=false); review omitted counts before writing.",
            "Check channel_name values and run fl_edit_project with dry_run=true first.",
        ],
    }
