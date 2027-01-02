"""Audio analysis ("ears"): a thin, lazy adapter over the vendored ``fl_studio.audio`` modules.

The modules are vendored from PostFader (docs/VENDORED.md). The backend is imported on first use (numpy, scipy, pyloudnorm
and soundfile are heavy and optional); ``backend_importable`` is the registry predicate. Every function
returns a plain JSON-serialisable dict and takes an optional ``backend`` (anything with ``audio`` and
``music_analysis`` attributes) so tests never need the real analyser. Paths are checked by the caller.
Measurements describe a file; they are not an audition.
"""
from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_UNSET = object()
_backend: Any = _UNSET


def load_backend() -> Any | None:
    """The real analyser modules, or None when they cannot be imported (cached)."""
    global _backend
    if _backend is _UNSET:
        try:
            from fl_studio.audio import audio, music_analysis
            _backend = SimpleNamespace(audio=audio, music_analysis=music_analysis)
        except Exception:  # noqa: BLE001 - any import failure means "not available"
            _backend = None
    return _backend


def backend_importable() -> bool:
    """Registry predicate ``analysis_backend_importable``."""
    return load_backend() is not None


def _plain(value: Any) -> Any:
    """JSON-safe plain data: pydantic models via ``model_dump(mode="json")``, non-finite floats as None."""
    if hasattr(value, "model_dump"):
        return _plain(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if hasattr(value, "tolist"):  # numpy scalars and arrays
        return _plain(value.tolist())
    return str(value)


def _need(backend: Any | None) -> Any:
    backend = backend if backend is not None else load_backend()
    if backend is None:
        raise RuntimeError("the audio analysis backend (fl_studio.audio) is not importable")
    return backend


def analyze(path: str, *, include_pitch: bool = False, max_seconds: float | None = 600,
            backend: Any | None = None) -> dict:
    """Loudness (LUFS, true peak, range), spectrum, dynamics and stereo of one file, with limitations."""
    return _plain(_need(backend).audio.analyze(path, include_pitch=include_pitch, max_seconds=max_seconds))


def compare(reference: str, candidate: str, *, max_seconds: float | None = 600, backend: Any | None = None) -> dict:
    """Aligned, loudness-matched comparison of a candidate with a reference; writes nothing."""
    return _plain(_need(backend).audio.compare(reference, candidate, max_seconds=max_seconds))


class AnalysisRefused(Exception):
    """A request the wrapper refuses before analysing (``code`` is the structured error code)."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}


MASKING_FLOOR_DB = -70.0   # STFT band power below this is "silent" (see ``masking``)
MIN_OVERLAP_S = 1.0        # shortest overlap of two stems that is analysed


def masking(a: str, b: str, *, max_seconds: float | None = 600, backend: Any | None = None,
            floor_db: float = MASKING_FLOOR_DB) -> dict:
    """Masking between two synchronised renders: ``a`` is the vocal/lead, ``b`` the instrumental.

    Wrapper over the vendored ``fl_studio.audio.audio`` (docs/VENDORED.md). Differences, all reported:
    both signals are trimmed to the shorter length (``alignment``: ``aligned_frames`` and the frames dropped from
    each; real stems of one run differ in length); different sample rates or an overlap shorter than 1 s are refused
    (``SAMPLE_RATE_MISMATCH``, ``OVERLAP_TOO_SHORT``); and the dB margins ignore frames where either signal's band
    power is below ``floor_db`` (STFT band power, roughly dBFS), because the vendored margin divides by
    ``power + 1e-20`` and a silent band then gives +90 dB and more. Bands with too few valid frames are
    ``not_applicable``. A backend without ``audio.load`` (test fakes) is called unchanged.
    """
    backend = _need(backend)
    if not hasattr(backend.audio, "load"):
        return _plain(backend.audio.analyze_masking(a, b, max_seconds=max_seconds))
    return _plain(_masking_aligned(backend.audio, a, b, max_seconds, float(floor_db)))


def _masking_aligned(audio: Any, a: str, b: str, max_seconds: float | None, floor_db: float) -> dict:
    import dataclasses

    import numpy as np
    la, lb = audio.load(a, max_seconds=max_seconds), audio.load(b, max_seconds=max_seconds)
    prov_a, prov_b = audio._file_provenance(la), audio._file_provenance(lb)
    if la.rate != lb.rate:
        raise AnalysisRefused("SAMPLE_RATE_MISMATCH", f"sample rates differ ({la.rate} Hz vs {lb.rate} Hz); "
                              "resample one stem first (audio_prepare); no alignment is attempted")
    rate = int(la.rate)
    data_a, data_b = audio._channel_data(la), audio._channel_data(lb)
    frames = min(len(data_a), len(data_b))
    if frames < rate * MIN_OVERLAP_S:
        raise AnalysisRefused("OVERLAP_TOO_SHORT", f"the overlap of the two stems is {frames / rate:.2f} s; "
                              f"at least {MIN_OVERLAP_S:g} s is needed")
    alignment = {"rule": "both signals trimmed to the shorter length, starting at frame 0 (no offset search)",
                 "aligned_frames": int(frames), "aligned_duration_s": round(frames / rate, 3),
                 "dropped_frames": {"a": int(len(data_a) - frames), "b": int(len(data_b) - frames)},
                 "dropped_s": {"a": round((len(data_a) - frames) / rate, 3),
                               "b": round((len(data_b) - frames) / rate, 3)}}
    data_a, data_b = data_a[:frames], data_b[:frames]
    base = {"vocal": prov_a, "instrumental": prov_b, "context_ready": True, "readiness_reasons": [],
            "alignment": alignment,
            "provenance": {"analyzer_version": audio.ANALYZER_VERSION,
                           "masking_analyzer_version": audio.MASKING_ANALYSIS_VERSION + "+aligned-floor-1",
                           "parameters": {"max_seconds": max_seconds, "stft_window_frames": 2048,
                                          "silence_floor_db": floor_db}},
            "limitations": audio._masking_limitations() + [
                f"Frames where either signal's band power is below {floor_db:g} dB are left out of the dB margins; "
                "a band with fewer than 3 such frames is not_applicable (no ratio is invented).",
                "Signals are aligned only by trimming to the shorter one from frame 0."]}
    freqs, _, power_a = audio._channel_power_spectrogram(data_a, rate)
    _, _, power_b = audio._channel_power_spectrogram(data_b, rate)
    voice = (freqs >= 80.0) & (freqs < 12000.0)
    frame_db = 10.0 * np.log10(np.maximum(power_a[voice].sum(axis=0), 1e-20))
    threshold = max(float(frame_db.max()) - 45.0, float(np.percentile(frame_db, 30)))
    active = frame_db > threshold
    if int(active.sum()) < 3:
        base.update(context_ready=False, readiness_reasons=["fewer than three active analysis frames were detected"])
        return base
    floor = 10.0 ** (floor_db / 10.0)

    def stats(lo: float, hi: float) -> dict:
        mask = (freqs >= lo) & (freqs < hi)
        pa, pb = power_a[mask].sum(axis=0)[active], power_b[mask].sum(axis=0)[active]
        ok = (pa >= floor) & (pb >= floor)
        valid, total = int(ok.sum()), int(active.sum())
        if valid < 3:
            silent = [name for name, p in (("a", pa), ("b", pb)) if float(p.mean()) < floor]
            why = (f"{' and '.join(silent)} below {floor_db:g} dB in this band" if silent else
                   f"fewer than 3 active frames have both signals above {floor_db:g} dB")
            return {"range_hz": [lo, hi], "not_applicable": True, "reason": why, "valid_frames": valid,
                    "active_frames": total}
        marg = 10.0 * np.log10(pa[ok] / pb[ok])
        sa, sb = power_a[mask][:, active].mean(axis=1), power_b[mask][:, active].mean(axis=1)
        overlap = float(np.minimum(sa / (sa.sum() + 1e-20), sb / (sb.sum() + 1e-20)).sum())
        conflict = float(np.mean(marg <= 6.0))
        return {"range_hz": [lo, hi], "vocal_minus_instrument_median_db": round(float(np.median(marg)), 2),
                "vocal_minus_instrument_p10_db": round(float(np.percentile(marg, 10)), 2),
                "vocal_minus_instrument_p90_db": round(float(np.percentile(marg, 90)), 2),
                "instrument_within_6db_share": round(conflict, 4), "spectral_overlap": round(overlap, 4),
                "possible_masking_score": round(max(0.0, min(1.0, overlap * conflict)), 4),
                "valid_frames": valid, "active_frames": total}

    bands = {name: stats(lo, hi) for name, lo, hi in audio.BANDS}
    overall = stats(80, 12000)
    applicable = {n: m for n, m in bands.items() if not m.get("not_applicable")}
    ranked = sorted(applicable, key=lambda n: applicable[n]["possible_masking_score"], reverse=True)

    def trimmed(loaded: Any) -> Any:
        def cut(x: Any) -> Any:
            return None if x is None else x[:frames]
        return dataclasses.replace(loaded, samples=loaded.samples[:frames], stereo=cut(loaded.stereo),
                                   channel_samples=cut(loaded.channel_samples), duration=frames / rate)

    lufs_a = audio.measure_loudness(trimmed(la)).get("lufs_integrated")
    lufs_b = audio.measure_loudness(trimmed(lb)).get("lufs_integrated")
    finite = lufs_a is not None and lufs_b is not None and math.isfinite(lufs_a) and math.isfinite(lufs_b)
    base.update({
        "vocal_activity": {"active_frame_count": int(active.sum()), "total_frame_count": int(len(active)),
                           "active_share": round(float(active.mean()), 4),
                           "threshold_db_relative_to_stft_power": round(threshold, 2)},
        "balance": {"vocal_lufs_integrated": lufs_a, "instrumental_lufs_integrated": lufs_b,
                    "vocal_minus_instrument_lu": round(float(lufs_a - lufs_b), 2) if finite else None,
                    "vocal_minus_instrument_active_median_db": overall.get("vocal_minus_instrument_median_db")},
        "masking": {"frequency_scope_hz": [80, 12000], "spectral_overlap": overall.get("spectral_overlap"),
                    "instrument_within_6db_share": overall.get("instrument_within_6db_share"),
                    "possible_masking_index": overall.get("possible_masking_score"),
                    "valid_frames": overall["valid_frames"],
                    "overall_not_applicable": overall.get("reason"),
                    "main_overlap_band": ranked[0] if ranked else None,
                    "candidate_bands": [n for n in ranked if applicable[n]["possible_masking_score"] >= 0.35],
                    "not_applicable_bands": [n for n, m in bands.items() if m.get("not_applicable")],
                    "bands": bands},
        "readings": ["Possible masking is spectral overlap multiplied by the share of valid active frames where the "
                     "instrumental is within 6 dB of the vocal; main_overlap_band is the band with the highest score.",
                     "Candidate bands are diagnostic listening targets, not automatic EQ or ducking instructions."]})
    return base


_RANGE = (90.0, 180.0)
_OCTAVE_TOLERANCE = 0.03


def _near(value: float, target: float) -> bool:
    return abs(value - target) <= _OCTAVE_TOLERANCE * target


def tempo_key(path: str, *, max_seconds: float | None = 300, tempo_range: Any = None,
              expected_bpm: float | None = None, backend: Any | None = None) -> dict:
    """Tempo and global key estimates, with the tempo folded into a declared working range and onset-refined.

    The estimator's answer stays in ``tempo.tempo_bpm_raw`` (its ``confidence`` in ``estimator_confidence``);
    ``tempo.tempo_bpm`` (also ``tempo.bpm``) is folded into ``tempo_range`` (default 90..180 BPM) and, when
    the real audio loader is available, refined against the onset envelope using the same solver as
    ``beat_grid``. When onset refinement fails (``low``), confidence is downgraded instead of claiming ``high``.
    """
    be = _need(backend)
    result = _plain(be.music_analysis.analyze_tempo_and_key(path, max_seconds=max_seconds))
    tempo = result.get("tempo")
    if isinstance(tempo, dict):
        tempo = fold_tempo(tempo, tempo_range, expected_bpm)
        coarse_bpm = tempo.get("bpm")
        if (hasattr(be.audio, "load") and isinstance(coarse_bpm, (int, float))
                and coarse_bpm > 0 and tempo.get("confidence") != "unavailable"):
            from fl_studio import audio_transcribe
            loaded = be.audio.load(path, max_seconds=max_seconds)
            ref = audio_transcribe.refine_tempo_bpm(loaded, float(coarse_bpm), be)
            tempo["tempo_coarse_bpm"] = coarse_bpm
            tempo["tempo_refinement"] = ref
            phase_conf = ref["phase_confidence"]
            if float(loaded.duration) < 30.0:
                # Measured on real 15-18 s renders of a 136 BPM project: up to 0.24 BPM off; full tracks within 0.01.
                tempo["precision_note"] = "under 30 s of audio: up to about 0.3 BPM off; use the project tempo or a longer file for a grid"
            if phase_conf in ("high", "medium"):
                tempo["tempo_bpm_refined"] = ref["bpm"]
                if abs(float(ref["bpm"]) - float(coarse_bpm)) > 0.05:
                    tempo["bpm"] = tempo["tempo_bpm"] = ref["bpm"]
                if tempo.get("confidence") == "high" and phase_conf == "medium":
                    tempo["confidence"] = "medium"
            else:
                if tempo.get("confidence") in ("high", "medium"):
                    tempo["confidence"] = "low"
                note = "onset refinement could not lock onto beats; run beat_grid and verify BPM"
                tempo["note"] = f"{tempo['note']}; {note}" if tempo.get("note") else note
        result["tempo"] = tempo
    return result


def transcribe_monophonic(path: str, *, tempo_bpm: float | None = None, fmin_hz: float = 55.0,
                          fmax_hz: float = 1760.0, minimum_note_seconds: float = 0.08,
                          quantize_grid_beats: float | None = 0.25, max_seconds: float | None = 180.0,
                          backend: Any | None = None) -> dict:
    """Transcribe a single monophonic pitched source into quantized note dicts; writes nothing."""
    return _plain(_need(backend).music_analysis.transcribe_monophonic(
        path, tempo_bpm=tempo_bpm, fmin_hz=fmin_hz, fmax_hz=fmax_hz,
        minimum_note_seconds=minimum_note_seconds, quantize_grid_beats=quantize_grid_beats,
        max_seconds=max_seconds))


def beat_grid(path: str, *, expected_bpm: float | None = None, tempo_range: Any = None,
              beats_per_bar: int = 4, max_seconds: float | None = 180.0,
              include_beats: bool = True, backend: Any | None = None, engine: str = "auto",
              root: Path | None = None) -> dict:
    """Estimate tempo, beat phase, first downbeat (null when uncertain) and bar grid; writes nothing."""
    from fl_studio import audio_transcribe
    try:
        return _plain(audio_transcribe.estimate_beat_grid(
            path, expected_bpm=expected_bpm, tempo_range=tempo_range,
            beats_per_bar=beats_per_bar, max_seconds=max_seconds,
            include_beats=include_beats, backend=_need(backend), fold_tempo_fn=fold_tempo, engine=engine, root=root))
    except audio_transcribe.TranscriptionRefused as exc:
        raise AnalysisRefused(exc.code, exc.message, exc.details) from None


def transcribe_mono(path: str, *, role: str = "auto", bpm: float | None = None,
                    first_downbeat_s: float | None = None, quantize_grid_beats: float | None = 0.25,
                    minimum_note_seconds: float = 0.08, fmin_hz: float | None = None,
                    fmax_hz: float | None = None, max_seconds: float | None = 120.0,
                    allow_full_mix: bool = False, backend: Any | None = None) -> dict:
    """Transcribe a monophonic stem with per-note confidence and full-mix/polyphony screening; writes nothing."""
    from fl_studio import audio_transcribe
    try:
        return _plain(audio_transcribe.transcribe_monophonic_detailed(
            path, role=role, bpm=bpm, first_downbeat_s=first_downbeat_s,
            quantize_grid_beats=quantize_grid_beats, minimum_note_seconds=minimum_note_seconds,
            fmin_hz=fmin_hz, fmax_hz=fmax_hz, max_seconds=max_seconds,
            allow_full_mix=allow_full_mix, backend=_need(backend), fold_tempo_fn=fold_tempo))
    except audio_transcribe.TranscriptionRefused as exc:
        raise AnalysisRefused(exc.code, exc.message, exc.details) from None


def transcribe_drums(path: str, *, role: str = "kit", bpm: float | None = None, first_downbeat_s: float | None = None,
                     quantize_grid_beats: float | None = 0.25, minimum_gap_s: float = 0.05,
                     max_seconds: float | None = 120.0, allow_full_mix: bool = False,
                     backend: Any | None = None) -> dict:
    """Detect drum hit onsets in kick / snare_clap / hat / uncertain classes; writes nothing."""
    from fl_studio import audio_transcribe
    try:
        return _plain(audio_transcribe.transcribe_drums(
            path, role=role, bpm=bpm, first_downbeat_s=first_downbeat_s,
            quantize_grid_beats=quantize_grid_beats, minimum_gap_s=minimum_gap_s,
            max_seconds=max_seconds, allow_full_mix=allow_full_mix,
            backend=_need(backend), fold_tempo_fn=fold_tempo))
    except audio_transcribe.TranscriptionRefused as exc:
        raise AnalysisRefused(exc.code, exc.message, exc.details) from None


def transcribe_chords(path: str, *, bpm: float | None = None, first_downbeat_s: float | None = None,
                      step_beats: int = 4, beats_per_bar: int = 4, voicing_octave: int = 4,
                      max_seconds: float | None = 120.0, allow_full_mix: bool = False,
                      backend: Any | None = None, engine: str = "auto", root: Path | None = None) -> dict:
    """Estimate one chord label per bar or half-bar from windowed chroma; writes nothing."""
    from fl_studio import audio_transcribe
    try:
        return _plain(audio_transcribe.transcribe_chords(
            path, bpm=bpm, first_downbeat_s=first_downbeat_s, step_beats=step_beats,
            beats_per_bar=beats_per_bar, voicing_octave=voicing_octave,
            max_seconds=max_seconds, allow_full_mix=allow_full_mix,
            backend=_need(backend), fold_tempo_fn=fold_tempo, engine=engine, root=root))
    except audio_transcribe.TranscriptionRefused as exc:
        raise AnalysisRefused(exc.code, exc.message, exc.details) from None


def stem_plan(stems: list, *, bpm: float | None = None, grid_path: str | None = None,
              first_downbeat_s: float | None = None, quantize_grid_beats: float | None = 0.25,
              beats_per_bar: int = 4, include_uncertain: bool = False,
              project_flp: str | None = None, max_seconds: float | None = 90.0,
              backend: Any | None = None, root: Path | None = None) -> dict:
    """Build a read-only multi-stem note plan ready for midi write and fl_edit_project (dry_run=true)."""
    from fl_studio import audio_transcribe
    try:
        return _plain(audio_transcribe.build_stem_plan(
            stems, bpm=bpm, grid_path=grid_path, first_downbeat_s=first_downbeat_s,
            quantize_grid_beats=quantize_grid_beats, beats_per_bar=beats_per_bar,
            include_uncertain=include_uncertain, project_flp=project_flp,
            max_seconds=max_seconds, backend=_need(backend), fold_tempo_fn=fold_tempo, root=root))
    except audio_transcribe.TranscriptionRefused as exc:
        raise AnalysisRefused(exc.code, exc.message, exc.details) from None


def fold_tempo(tempo: dict, tempo_range: Any = None, expected_bpm: float | None = None) -> dict:
    """Add ``tempo_bpm_raw``, ``tempo_bpm``, ``estimator_confidence`` and ``note`` to a tempo estimate dict.

    ``confidence`` becomes ``ambiguous_octave`` whenever the reported value differs from the raw one or a
    half/double-time candidate inside the working range competes with it (the vendored estimator adds the
    half/double candidates by construction, at 0.9 x the primary score, so they are never independent evidence).
    ``expected_bpm`` picks the candidate nearest to it (within 3 %), and the note says so.
    """
    out = dict(tempo)
    lo, hi = (float(tempo_range[0]), float(tempo_range[1])) if tempo_range else _RANGE
    if lo <= 0 or hi < 2 * lo * 0.999:
        raise ValueError("tempo_range must be [lo, hi] with 0 < lo and hi >= 2 * lo so an octave always fits")
    raw = tempo.get("bpm")
    out["estimator_confidence"] = tempo.get("confidence")
    out["tempo_range"] = [lo, hi]
    if not isinstance(raw, (int, float)):
        out["tempo_bpm_raw"] = out["tempo_bpm"] = None
        return out
    raw = float(raw)
    candidates = [float(c["bpm"]) for c in tempo.get("candidates") or [] if isinstance(c.get("bpm"), (int, float))]
    out["tempo_bpm_raw"] = raw

    def listed(value: float) -> float | None:
        return next((c for c in candidates if _near(c, value)), None)

    folded, note, source, expected_note = raw, None, "estimator", None
    if expected_bpm is not None:
        pool = sorted(set(candidates + [raw]), key=lambda c: abs(c - expected_bpm))
        if pool and _near(pool[0], float(expected_bpm)):
            folded, source = pool[0], "expected_bpm"
            note = (f"octave chosen by expected_bpm={float(expected_bpm):g}: {folded:g} BPM"
                    + ("" if folded == raw else f" instead of the estimator's {raw:g} BPM"))
        else:
            expected_note = (f"expected_bpm={float(expected_bpm):g} matches no estimator candidate "
                             f"({', '.join(f'{c:g}' for c in sorted(set(candidates)))}); not applied")
    if source == "estimator":
        while folded < lo and listed(folded * 2) is not None and folded * 2 <= hi * 1.0001:
            folded = listed(folded * 2)
        while folded > hi and listed(folded / 2) is not None and folded / 2 >= lo * 0.9999:
            folded = listed(folded / 2)
        if not lo <= folded <= hi:
            note = (f"estimate {raw:g} BPM is outside the working range {lo:g}..{hi:g} and the estimator lists no "
                    "candidate inside it; reported unchanged")
            folded = raw
    rivals = [c for c in candidates if not _near(c, folded) and (_near(c, folded * 2) or _near(c, folded / 2))
              and lo <= c <= hi]
    out["tempo_bpm"] = out["bpm"] = round(folded, 3)
    differs = not _near(folded, raw)
    if differs and source == "estimator":
        note = (f"estimator answered {raw:g} BPM; reported {folded:g} BPM (octave) because it is the listed candidate "
                f"inside {lo:g}..{hi:g}; the octave is not decided by the audio, audition it or pass expected_bpm")
    elif rivals and source == "estimator":
        note = (f"{folded:g} BPM has a half/double-time candidate {', '.join(f'{c:g}' for c in rivals)} inside "
                f"{lo:g}..{hi:g}; the octave is not decided by the audio")
    if differs or (rivals and source == "estimator"):
        out["confidence"] = "ambiguous_octave"
    if source == "estimator" and expected_note and note and note is not expected_note:
        note = f"{note}; {expected_note}"
    elif source == "estimator" and expected_note:
        note = expected_note
    if note:
        out["note"] = note
    out["octave_source"] = source
    return out


def loudness_summary(analysis: dict) -> dict:
    """The few numbers a run record keeps: integrated LUFS, true peak (dBTP) and loudness range (LU)."""
    loud = analysis.get("loudness") or {}
    return {"lufs_integrated": loud.get("lufs_integrated"), "true_peak_dbtp": loud.get("true_peak_dbtp"),
            "loudness_range_lu": loud.get("loudness_range_lu")}

