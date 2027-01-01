"""``fl_set song.check``: play the open project in Song mode, record FL's output, and report mastering diagnostics.

Records directly through the existing Windows process-loopback recorder (streamed to disk in O(1) RAM) without
changing any project setting. Reports whole-song and per-section LUFS, true peak, loudness range, loudest moment,
silence/gaps, clipping, low-end mono compatibility, and named weak places. Always stops playback and restores
the song position using independent guarded cleanup steps; latches writes if stopping cannot be proven.
A measurement is not an audition.
"""
from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pyloudnorm as pyln
from scipy import signal

from . import argspec, file_tools, registry
from .audio import audio
from .composite import _Failure, _info, _step_row, _truthy
from .flp.format import FlpError, Project
from .providers import midi
from .write import MutationBusy

OPERATION = "fl.composite.song.check"
SHORT = "song.check"

MAX_SECONDS = 600.0  # 10 min @ 48 kHz stereo float32 = ~220 MiB WAV, ~691 MiB decoded float64 (< 2 GiB cap)
MIN_SECONDS = 1.0
SPARE_S = 60.0          # for a slow bridge: the recorder is stopped as soon as the passage has been played
MAX_RECORDING_S = MAX_SECONDS + SPARE_S
TAIL_S = 0.3
LOOK_EVERY_S = 10.0     # how often the song position is compared with the clock while it plays
START_TOLERANCE_S = 0.1
DEFAULT_SECTION_BARS = 8
LOW_END_HZ = 120.0
SILENCE_THRESHOLD_DB = -65.0
SILENCE_MIN_DURATION_S = 0.5
LOW_END_MIN_CORR = 0.5
TRUE_PEAK_WARN_DBTP = -1.0
SECTION_JUMP_WARN_LU = 6.0
HONEST_NOTE = (
    "A measurement is not an audition; listen to every flagged section in context before changing the mix."
)

_WORKSPACE_ROOT = Path(__file__).resolve().parents[1]


def _result(ok: bool, outcome: str, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": OPERATION, "outcome": outcome, **extra}


def _refused(code: str, message: str, **extra: Any) -> dict:
    return _result(False, "refused", code=code, message=message, **extra)


class _Stop(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _is_finite_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def measure_low_end_mono(loaded: audio.Loaded, cutoff_hz: float = LOW_END_HZ) -> dict[str, Any]:
    """Measure stereo correlation and mid/side ratio strictly below ``cutoff_hz``."""
    if loaded.stereo is None:
        return {
            "cutoff_hz": cutoff_hz,
            "correlation": 1.0,
            "mid_side_ratio": 0.0,
            "mono_compatible": True,
            "note": "mono signal",
        }
    left = np.asarray(loaded.stereo[:, 0], dtype=np.float64)
    right = np.asarray(loaded.stereo[:, 1], dtype=np.float64)
    if left.size >= 32 and cutoff_hz < loaded.rate / 2.0:
        sos = signal.butter(4, cutoff_hz / (loaded.rate / 2.0), btype="low", output="sos")
        try:
            left_lo = signal.sosfiltfilt(sos, left)
            right_lo = signal.sosfiltfilt(sos, right)
        except ValueError:
            left_lo, right_lo = left, right
    else:
        left_lo, right_lo = left, right
    le = float(np.sum(left_lo ** 2))
    re_ = float(np.sum(right_lo ** 2))
    if le + re_ < 1e-12:
        return {
            "cutoff_hz": cutoff_hz,
            "correlation": 1.0,
            "mid_side_ratio": 0.0,
            "mono_compatible": True,
            "note": "negligible low-end energy",
        }
    denom = math.sqrt(le * re_)
    corr = float(np.sum(left_lo * right_lo) / denom) if denom > 0 else 0.0
    mid = (left_lo + right_lo) * 0.5
    side = (left_lo - right_lo) * 0.5
    mid_e = float(np.sum(mid ** 2))
    side_e = float(np.sum(side ** 2))
    ms_ratio = side_e / (mid_e + 1e-20)
    return {
        "cutoff_hz": cutoff_hz,
        "correlation": round(corr, 4),
        "mid_side_ratio": round(ms_ratio, 4),
        "mono_compatible": bool(corr >= LOW_END_MIN_CORR),
    }


def _bar_at(time_s: float, bar_seconds: float) -> float:
    return round(1.0 + max(0.0, time_s) / bar_seconds, 2) if bar_seconds > 0 else 1.0


def find_loudest_moment(loaded: audio.Loaded, start_s: float, bar_seconds: float) -> tuple[dict | None, dict | None]:
    """Find the loudest 3 s short-term LUFS window and the single highest sample peak moment."""
    channels = audio._channel_data(loaded)
    meter_audio = channels[:, 0] if channels.shape[1] == 1 else channels[:, :2]
    rate = loaded.rate
    win = min(len(meter_audio), int(round(3.0 * rate)))
    hop = max(1, int(round(1.0 * rate)))
    loudest: dict | None = None
    if win >= max(1, int(round(0.4 * rate))):
        meter = pyln.Meter(rate)
        best_lufs = float("-inf")
        best_start = 0
        starts = list(range(0, len(meter_audio) - win + 1, hop)) or [0]
        for s in starts:
            chunk = meter_audio[s:s + win]
            try:
                val = float(meter.integrated_loudness(chunk))
            except Exception:  # noqa: BLE001
                continue
            if math.isfinite(val) and val > best_lufs:
                best_lufs = val
                best_start = s
        if math.isfinite(best_lufs):
            t_abs = start_s + best_start / rate
            loudest = {
                "time_s": round(t_abs, 2),
                "bar": _bar_at(t_abs, bar_seconds),
                "lufs_short_term": round(best_lufs, 2),
            }
    peak_moment: dict | None = None
    if len(channels):
        abs_max = np.abs(channels).max(axis=1)
        peak_idx = int(np.argmax(abs_max))
        peak_val = float(abs_max[peak_idx])
        if peak_val > 0:
            t_abs = start_s + peak_idx / rate
            peak_moment = {
                "time_s": round(t_abs, 2),
                "bar": _bar_at(t_abs, bar_seconds),
                "sample_peak_db": round(20.0 * math.log10(peak_val), 2),
            }
    return loudest, peak_moment


def find_silent_regions(
    loaded: audio.Loaded,
    start_s: float,
    *,
    threshold_db: float = SILENCE_THRESHOLD_DB,
    min_duration_s: float = SILENCE_MIN_DURATION_S,
) -> list[dict[str, float]]:
    """Locate contiguous regions whose 100 ms peak stays below ``threshold_db`` for >= ``min_duration_s``."""
    channels = audio._channel_data(loaded)
    if len(channels) == 0:
        return []
    frame = max(1, int(round(0.1 * loaded.rate)))
    thresh = 10.0 ** (threshold_db / 20.0)
    n_frames = len(channels) // frame
    regions: list[dict[str, float]] = []
    run_start: int | None = None
    for idx in range(n_frames):
        chunk = channels[idx * frame:(idx + 1) * frame]
        is_silent = float(np.max(np.abs(chunk))) < thresh
        if is_silent and run_start is None:
            run_start = idx
        elif not is_silent and run_start is not None:
            dur = (idx - run_start) * frame / loaded.rate
            if dur >= min_duration_s:
                t0 = start_s + run_start * frame / loaded.rate
                t1 = start_s + idx * frame / loaded.rate
                regions.append({"start_s": round(t0, 2), "end_s": round(t1, 2), "duration_s": round(dur, 2)})
            run_start = None
    if run_start is not None:
        dur = (n_frames - run_start) * frame / loaded.rate
        if dur >= min_duration_s:
            t0 = start_s + run_start * frame / loaded.rate
            t1 = start_s + n_frames * frame / loaded.rate
            regions.append({"start_s": round(t0, 2), "end_s": round(t1, 2), "duration_s": round(dur, 2)})
    return regions


def build_sections(
    start_s: float,
    end_s: float,
    bar_seconds: float,
    section_bars: int,
    markers: list[dict[str, Any]] | None,
    marker_source: str,
) -> tuple[list[dict[str, Any]], str]:
    """Partition ``[start_s, end_s)`` by valid markers, or else fixed ``section_bars`` blocks."""
    usable: list[tuple[float, str]] = []
    for row in markers or []:
        if not isinstance(row, dict):
            continue
        t = row.get("time_s")
        if _is_finite_number(t) and start_s - 0.05 <= float(t) < end_s - 0.05:
            label = str(row.get("name") or "").strip() or f"Marker {_bar_at(float(t), bar_seconds)}"
            usable.append((max(start_s, float(t)), label))
    if usable:
        usable.sort(key=lambda pair: pair[0])
        deduped: list[tuple[float, str]] = []
        for t, label in usable:
            if not deduped or t - deduped[-1][0] >= 0.05:
                deduped.append((t, label))
        if deduped[0][0] > start_s + 0.05:
            deduped.insert(0, (start_s, "Start"))
        sections: list[dict[str, Any]] = []
        for i, (t0, label) in enumerate(deduped):
            t1 = deduped[i + 1][0] if i + 1 < len(deduped) else end_s
            if t1 - t0 > 0.05:
                sections.append({
                    "name": label,
                    "start_s": round(t0, 2),
                    "end_s": round(t1, 2),
                    "start_bar": _bar_at(t0, bar_seconds),
                    "end_bar": _bar_at(t1, bar_seconds),
                })
        if sections:
            return sections, marker_source
    chunk_s = section_bars * bar_seconds
    sections = []
    cur = start_s
    while cur < end_s - 0.05:
        nxt = min(end_s, cur + chunk_s)
        b1 = int(round(1.0 + cur / bar_seconds))
        b2 = max(b1, int(round(nxt / bar_seconds)))
        sections.append({
            "name": f"Bars {b1}-{b2}",
            "start_s": round(cur, 2),
            "end_s": round(nxt, 2),
            "start_bar": _bar_at(cur, bar_seconds),
            "end_bar": _bar_at(nxt, bar_seconds),
        })
        cur = nxt
    return sections, "fixed_bars"


def _slice_loaded(loaded: audio.Loaded, rel_start_s: float, rel_end_s: float) -> audio.Loaded:
    i0 = max(0, min(len(loaded.samples), int(round(rel_start_s * loaded.rate))))
    i1 = max(i0, min(len(loaded.samples), int(round(rel_end_s * loaded.rate))))
    stereo = loaded.stereo[i0:i1] if loaded.stereo is not None else None
    ch = loaded.channel_samples[i0:i1] if loaded.channel_samples is not None else None
    return audio.Loaded(
        path=loaded.path,
        samples=loaded.samples[i0:i1],
        stereo=stereo,
        rate=loaded.rate,
        channels=loaded.channels,
        duration=(i1 - i0) / loaded.rate,
        meta=loaded.meta,
        channel_samples=ch,
    )


def analyze_recording(
    wav_path: Path,
    *,
    start_s: float,
    bar_seconds: float,
    section_bars: int = DEFAULT_SECTION_BARS,
    markers: list[dict[str, Any]] | None = None,
    marker_source: str = "fixed_bars",
    gaps: int = 0,
    skip_s: float = 0.0,
    seconds: float | None = None,
) -> dict[str, Any]:
    """Load the recording once and produce whole-song + per-section mastering diagnostics.

    ``skip_s`` is where the passage begins in the file, ``seconds`` how long it is.
    """
    loaded = audio.load(str(wav_path))
    if skip_s or seconds is not None:
        loaded = _slice_loaded(loaded, skip_s, loaded.duration if seconds is None else skip_s + seconds)
    if len(loaded.samples) == 0:
        raise ValueError("the recording does not contain the passage")
    silent_flag = float(np.max(np.abs(audio._channel_data(loaded)))) < 10.0 ** (SILENCE_THRESHOLD_DB / 20.0)
    end_s = start_s + loaded.duration
    loudness = audio.measure_loudness(loaded)
    stereo = audio.measure_stereo(loaded)
    low_mono = measure_low_end_mono(loaded)
    loudest, peak_moment = find_loudest_moment(loaded, start_s, bar_seconds)
    silent_regions = find_silent_regions(loaded, start_s)

    sec_defs, used_source = build_sections(start_s, end_s, bar_seconds, section_bars, markers, marker_source)
    sections_out: list[dict[str, Any]] = []
    weak_places: list[dict[str, Any]] = []
    prev_lufs: float | None = None

    for sec in sec_defs:
        rel0 = max(0.0, sec["start_s"] - start_s)
        rel1 = min(loaded.duration, sec["end_s"] - start_s)
        sub = _slice_loaded(loaded, rel0, rel1)
        if len(sub.samples) == 0:
            continue
        sec_loud = audio.measure_loudness(sub)
        sec_low = measure_low_end_mono(sub)
        sec_max = float(np.max(np.abs(audio._channel_data(sub)))) if len(sub.samples) else 0.0
        sec_silent = sec_max < 10.0 ** (SILENCE_THRESHOLD_DB / 20.0)
        issues: list[str] = []
        clipped = int(sec_loud.get("clipped_samples") or 0)
        tp = sec_loud.get("true_peak_dbtp")
        lufs_i = sec_loud.get("lufs_integrated")
        if clipped > 0:
            issues.append("CLIPPING")
            weak_places.append({
                "issue": "CLIPPING",
                "section": sec["name"],
                "start_s": sec["start_s"],
                "end_s": sec["end_s"],
                "detail": f"{clipped} clipped samples",
            })
        elif _is_finite_number(tp) and float(tp) > TRUE_PEAK_WARN_DBTP:
            issues.append("TRUE_PEAK_HIGH")
            weak_places.append({
                "issue": "TRUE_PEAK_HIGH",
                "section": sec["name"],
                "start_s": sec["start_s"],
                "end_s": sec["end_s"],
                "detail": f"true peak {tp} dBTP (> {TRUE_PEAK_WARN_DBTP} dBTP)",
            })
        if not sec_silent and not sec_low["mono_compatible"]:
            issues.append("LOW_END_PHASE")
            weak_places.append({
                "issue": "LOW_END_PHASE",
                "section": sec["name"],
                "start_s": sec["start_s"],
                "end_s": sec["end_s"],
                "detail": f"low-end correlation {sec_low['correlation']} (< {LOW_END_MIN_CORR})",
            })
        if sec_silent:
            issues.append("SILENCE")
            weak_places.append({
                "issue": "SILENCE_OR_GAP",
                "section": sec["name"],
                "start_s": sec["start_s"],
                "end_s": sec["end_s"],
                "detail": "section is silent (below -65 dBFS)",
            })
        if not sec_silent and prev_lufs is not None and _is_finite_number(lufs_i):
            jump = float(lufs_i) - prev_lufs
            if abs(jump) >= SECTION_JUMP_WARN_LU:
                issues.append("LOUDNESS_JUMP")
                weak_places.append({
                    "issue": "LOUDNESS_JUMP",
                    "section": sec["name"],
                    "start_s": sec["start_s"],
                    "end_s": sec["end_s"],
                    "detail": f"loudness shifted {jump:+.1f} LU from previous section",
                })
        if not sec_silent and _is_finite_number(lufs_i):
            prev_lufs = float(lufs_i)
        sections_out.append({
            **sec,
            "lufs_integrated": lufs_i,
            "true_peak_dbtp": tp,
            "loudness_range_lu": sec_loud.get("loudness_range_lu"),
            "clipped_samples": clipped,
            "silent": sec_silent,
            "low_end_mono": sec_low,
            "issues": issues,
        })

    if gaps > 0:
        weak_places.append({
            "issue": "SILENCE_OR_GAP",
            "section": "whole_song",
            "start_s": round(start_s, 2),
            "end_s": round(end_s, 2),
            "detail": f"Windows reported {gaps} gap(s) in the capture stream",
        })
    for reg in silent_regions:
        weak_places.append({
            "issue": "SILENCE_OR_GAP",
            "section": f"Bars {_bar_at(reg['start_s'], bar_seconds)}-{_bar_at(reg['end_s'], bar_seconds)}",
            "start_s": reg["start_s"],
            "end_s": reg["end_s"],
            "detail": f"silent region lasting {reg['duration_s']} s",
        })
    if silent_flag:
        weak_places.append({
            "issue": "SILENCE_OR_GAP",
            "section": "whole_song",
            "start_s": round(start_s, 2),
            "end_s": round(end_s, 2),
            "detail": "entire recording was silent",
        })

    return {
        "whole_song": {
            "duration_s": round(loaded.duration, 3),
            "lufs_integrated": loudness.get("lufs_integrated"),
            "true_peak_dbtp": loudness.get("true_peak_dbtp"),
            "sample_peak_db": loudness.get("sample_peak_db"),
            "loudness_range_lu": loudness.get("loudness_range_lu"),
            "clipped_samples": int(loudness.get("clipped_samples") or 0),
            "loudest_moment": loudest,
            "peak_moment": peak_moment,
            "low_end_mono": low_mono,
            "stereo": stereo,
            "silent": bool(silent_flag),
            "gaps": int(gaps),
            "silent_regions": silent_regions,
        },
        "sections": sections_out,
        "marker_source": used_source,
        "weak_places": weak_places,
    }


def _read_markers_from_flp(project_flp: str, workspace: Path) -> tuple[list[dict[str, Any]], float]:
    """The markers of the file and its tempo."""
    resolved = file_tools.resolve_in_workspace(project_flp, workspace, suffix=".flp")
    if isinstance(resolved, dict):
        raise _Stop(resolved.get("code", "INVALID_ARGUMENT"), str(resolved.get("message")))
    try:
        proj = Project.parse(resolved.read_bytes())
        return proj.markers(), float(proj.tempo)
    except (OSError, FlpError, ValueError) as exc:
        raise _Stop("FLP_READ_FAILED", f"could not read markers from project_flp: {type(exc).__name__}") from exc


def _validate_markers_arg(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > 256:
        raise _Stop("INVALID_ARGUMENT", "markers: must be a list of at most 256 objects")
    out: list[dict[str, Any]] = []
    for idx, row in enumerate(raw):
        if not isinstance(row, dict) or "time_s" not in row or set(row) - {"time_s", "name"}:
            raise _Stop("INVALID_ARGUMENT", f"markers[{idx}]: must be {{time_s, name?}}")
        if not _is_finite_number(row["time_s"]) or float(row["time_s"]) < 0.0:
            raise _Stop("INVALID_ARGUMENT", f"markers[{idx}].time_s: non-negative finite number")
        name = row.get("name", "")
        if not isinstance(name, str):
            raise _Stop("INVALID_ARGUMENT", f"markers[{idx}].name: must be text")
        out.append({"time_s": float(row["time_s"]), "name": name})
    return out


def _read_ping(bridge: Any, session: str) -> dict[str, Any]:
    try:
        answer = bridge.read("ping")
    except midi.BridgeError as exc:
        raise _Stop("PREREAD_FAILED", f"ping: {exc.code}: {exc.message}") from exc
    if (answer.get("session") or {}).get("session_fingerprint") != session:
        raise _Stop("SESSION_CHANGED", "the live session changed; read the state again")
    result = answer.get("result")
    return result if isinstance(result, dict) else {}


def _run(
    args: dict[str, Any],
    session: str,
    writer: Any,
    bridge: Any,
    listen: Callable[[float, Callable[[], None]], dict],
    workspace: Path,
    markers: list[dict[str, Any]] | None,
    marker_source: str,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    file_bpm: float | None = None,
) -> dict[str, Any]:
    latch = writer.latch()
    if latch is not None:
        return _refused(
            "WRITES_LATCHED",
            "a previous write left its outcome in doubt; inspect FL and clear the latch with fl_write_ack",
            latch_id=latch.get("latch_id"),
        )
    try:
        ping = _read_ping(bridge, session)
        if ping.get("verified_writes_enabled") is not True:
            return _refused("WRITE_MODE_OFF", "write mode is off; enable it with fl_write_mode")
        info = _info(bridge, session)
    except _Failure as failure:
        return _refused(failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
    except _Stop as stop:
        return _refused(stop.code, stop.message)

    if _truthy(info.get("playing")) or _truthy(info.get("recording")):
        return _refused("NOT_STOPPED", "FL is playing or recording; stop it first")
    if info.get("safe_to_edit") not in (True, 1):
        return _refused("NOT_SAFE_TO_EDIT", "FL does not report the project as safe to edit")
    if info.get("loop_mode") != 1:
        return _refused("NOT_SONG_MODE", "FL is not in Song mode; switch to Song mode before running song.check")

    tempo_bpm = info.get("tempo_bpm")
    song_length_ms = info.get("song_length_ms")
    ppq = info.get("ppq")
    ppb = info.get("pulses_per_bar")
    orig_pos = info.get("song_pos")
    for label, val in (
        ("tempo_bpm", tempo_bpm),
        ("song_length_ms", song_length_ms),
        ("ppq", ppq),
        ("pulses_per_bar", ppb),
    ):
        if not _is_finite_number(val) or float(val) <= 0.0:
            return _refused("PROJECT_STATE_UNKNOWN", f"project.info is missing a positive {label}")
    if not _is_finite_number(orig_pos) or not (0.0 <= float(orig_pos) <= 1.0):
        return _refused("PROJECT_STATE_UNKNOWN", "project.info is missing a valid song_pos")

    if file_bpm is not None and abs(file_bpm - float(tempo_bpm)) > 0.01:
        return _refused("OTHER_PROJECT", f"project_flp has {file_bpm:g} BPM, the open project {float(tempo_bpm):g}: "
                                         "give the file that is open in FL")

    bar_seconds = (float(ppb) / float(ppq)) * (60.0 / float(tempo_bpm))
    song_length_s = float(song_length_ms) / 1000.0
    from_bar = int(args.get("from_bar", 1))
    to_bar = args.get("to_bar")
    section_bars = int(args.get("section_bars", DEFAULT_SECTION_BARS))
    if to_bar is not None and int(to_bar) < from_bar:
        return _refused("INVALID_ARGUMENT", "to_bar must be >= from_bar")
    start_s = (from_bar - 1) * bar_seconds
    if start_s >= song_length_s:
        return _refused("INVALID_ARGUMENT", f"from_bar {from_bar} starts past the end of the song ({song_length_s:.2f}s)")
    end_s = song_length_s if to_bar is None else min(song_length_s, int(to_bar) * bar_seconds)
    seconds = end_s - start_s
    if seconds < MIN_SECONDS:
        return _refused("INVALID_ARGUMENT", f"requested passage is shorter than {MIN_SECONDS:.1f}s ({seconds:.2f}s)")
    if seconds > MAX_SECONDS:
        return _refused(
            "TOO_LONG",
            f"requested passage is {seconds:.1f}s, exceeding the {MAX_SECONDS:.0f}s (10 min) limit; "
            "narrow it with from_bar and to_bar",
        )

    target_pos = min(max(start_s / song_length_s, 0.0), 1.0)
    steps: list[dict] = []
    started = False
    timing: dict[str, float] = {}
    heard: dict[str, Any] | None = None
    problem: tuple[str, str] | None = None
    interrupted: BaseException | None = None

    def write(name: str, operation: str, values: dict, before: dict) -> bool:
        receipt = writer.write(operation, values, session, before, tool="fl_transport")
        steps.append(_step_row(name, receipt))
        return bool(receipt.get("ok"))

    def anchor() -> tuple[float, float]:
        """(clock time at which the passage began, half of the time the reading took)."""
        before = clock()
        now = _info(bridge, session)
        after = clock()
        if not _truthy(now.get("playing")) or not _is_finite_number(now.get("song_pos")):
            raise _Stop("PLAYBACK_DISTURBED", "FL stopped playing before the passage was over")
        # The request waits for FL's next call of the script, which reads the position and answers at once: the reading
        # belongs to the end of the wait (measured live: with the middle of a 0.7 s wait the passage began 0.38 s early).
        return after - (float(now["song_pos"]) * song_length_s - start_s), (after - before) / 2.0

    def play_passage() -> None:
        """Runs while the recorder already records: play, find out when the passage began, wait for its end."""
        nonlocal started
        started = True
        if not write("play", "transport.playing", {"playing": True}, {"playing": False}):
            raise _Stop("TRANSPORT_FAILED", "playback could not be started")
        rows = []
        while len(rows) < 5 and (not rows or clock() < rows[0][0] + 0.5 * seconds):
            rows.append(anchor())
        rows.sort(key=lambda row: row[1])
        timing["began_at"], timing["uncertainty_s"] = rows[0]
        end_at = timing["began_at"] + seconds
        near_end = end_at - 1.0 - 4.0 * timing["uncertainty_s"]
        while near_end > clock():
            sleep(min(LOOK_EVERY_S, near_end - clock()))
            again, doubt = anchor()
            if abs(again - timing["began_at"]) > 0.3 + doubt + timing["uncertainty_s"]:
                raise _Stop("PLAYBACK_DISTURBED", "the song position does not follow the clock: it was moved, or the "
                                                  "project changes its tempo; choose bars with one tempo")
        sleep(max(0.0, end_at + TAIL_S - clock()))
        timing["played"] = 1.0

    try:
        if abs(target_pos - float(orig_pos)) > 1e-4:
            if not write(
                "position",
                "transport.song_position",
                {"position": target_pos, "tolerance": min(0.002, START_TOLERANCE_S / song_length_s)},
                {"song_position_normalized": float(orig_pos)},
            ):
                raise _Stop("TRANSPORT_FAILED", "the song position could not be set")
        answer = listen(seconds + SPARE_S, play_passage)
        if not isinstance(answer, dict) or not answer.get("ok"):
            raise _Stop(
                str((answer or {}).get("code") or "LISTEN_FAILED"),
                str((answer or {}).get("message") or "listening failed"),
            )
        if "played" not in timing:
            raise _Stop("LISTEN_FAILED", "the recorder ended before the passage was played")
        heard = answer.get("result") or {}
    except _Stop as stop:
        problem = (stop.code, stop.message)
    except _Failure as failure:
        problem = (failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
    except BaseException as exc:  # noqa: BLE001 - clean up and re-raise BaseException (e.g. KeyboardInterrupt)
        problem = ("INTERNAL_ERROR", type(exc).__name__)
        interrupted = None if isinstance(exc, Exception) else exc

    # Separate guarded cleanup steps so one failure never skips the next.
    stopped = True
    if started:
        try:
            playing = _truthy(_info(bridge, session).get("playing"))
        except BaseException as exc:  # noqa: BLE001 - unreadable means attempt stop
            playing = True
            interrupted = interrupted or (None if isinstance(exc, Exception) else exc)
        try:
            stopped = not playing or write("stop", "transport.playing", {"playing": False}, {"playing": True})
        except BaseException as exc:  # noqa: BLE001
            stopped = False
            interrupted = interrupted or (None if isinstance(exc, Exception) else exc)

    position_restored = stopped      # a song that still plays cannot be put back
    if steps and stopped:
        try:
            cur_pos = _info(bridge, session).get("song_pos")
            if not _is_finite_number(cur_pos):
                position_restored = False
            elif abs(float(cur_pos) - float(orig_pos)) > 1e-3:
                position_restored = write(
                    "restore position",
                    "transport.song_position",
                    {"position": float(orig_pos), "tolerance": 0.002},
                    {"song_position_normalized": float(cur_pos)},
                )
        except BaseException as exc:  # noqa: BLE001
            position_restored = False
            interrupted = interrupted or (None if isinstance(exc, Exception) else exc)

    latch = writer.latch()
    if not stopped and latch is None:
        latch = writer.latch_now(
            _result(False, "unknown", code="STILL_PLAYING"),
            "song.check could not prove that playback stopped",
        )
    if interrupted is not None:
        raise interrupted

    if not stopped:
        msg = (problem[1] if problem else "recording finished") + "; FL MAY STILL BE PLAYING: stop it yourself"
        return _result(
            False,
            "unknown",
            code="STILL_PLAYING",
            message=msg,
            latch_id=latch.get("latch_id") if latch else None,
            verified=None,
            playback_stopped=False,
            position_restored=position_restored,
            project_changed=False,
            steps=steps,
            note=HONEST_NOTE,
        )
    if problem is not None:
        return _result(
            False,
            "unknown" if latch else "applied" if steps else "refused",
            code=problem[0],
            message=problem[1],
            latch_id=latch.get("latch_id") if latch else None,
            verified=None if latch else True,
            playback_stopped=True,
            position_restored=position_restored,
            project_changed=False,
            steps=steps,
            note=HONEST_NOTE,
        )

    assert heard is not None
    raw_path = heard.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return _result(
            False,
            "applied",
            code="BAD_RECORDING",
            message="recorder returned no WAV path",
            playback_stopped=True,
            position_restored=position_restored,
            project_changed=False,
            steps=steps,
            note=HONEST_NOTE,
        )
    wav_candidate = Path(raw_path)
    wav_path = (wav_candidate if wav_candidate.is_absolute() else workspace / wav_candidate).resolve()
    if not wav_path.is_file():
        return _result(
            False,
            "applied",
            code="BAD_RECORDING",
            message="recorded WAV file was not found",
            playback_stopped=True,
            position_restored=position_restored,
            project_changed=False,
            steps=steps,
            note=HONEST_NOTE,
        )
    skip_s = timing["began_at"] - float(heard["started_at"])
    try:
        report = analyze_recording(
            wav_path,
            start_s=start_s,
            bar_seconds=bar_seconds,
            section_bars=section_bars,
            markers=markers,
            marker_source=marker_source,
            gaps=int(heard.get("gaps") or 0),
            skip_s=max(0.0, skip_s),
            seconds=seconds,
        )
    except Exception as exc:  # noqa: BLE001
        return _result(
            False,
            "applied",
            code="ANALYSIS_FAILED",
            message=f"could not analyze recording: {type(exc).__name__}",
            playback_stopped=True,
            position_restored=position_restored,
            project_changed=False,
            steps=steps,
            note=HONEST_NOTE,
        )

    warnings = list(heard.get("warnings") or [])
    if skip_s < 0:
        warnings.append(f"The first {-skip_s:.2f} s of the passage are missing in the recording.")
    missing = seconds - report["whole_song"]["duration_s"]
    if missing > 0.1:
        warnings.append(f"The recording is {missing:.2f} s shorter than the passage.")
    if report["whole_song"]["silent"]:
        warnings.append("Nothing was heard: FL is muted, the passage is empty, or its audio driver bypasses Windows.")
    if gaps := int(heard.get("gaps") or 0):
        warnings.append(f"Windows reported {gaps} gap(s) in the stream; record again before trusting the numbers.")
    if not position_restored:
        warnings.append("Could not prove that song_pos was restored to its original value.")
    rec_display = wav_path.relative_to(workspace).as_posix() if wav_path.is_relative_to(workspace) else wav_path.name
    return _result(
        True,
        "applied",
        verified=True,
        project_changed=False,
        recording_path=rec_display,
        range={
            "from_bar": from_bar,
            "to_bar": to_bar,
            "start_s": round(start_s, 3),
            "end_s": round(end_s, 3),
            "seconds": round(seconds, 3),
            "tempo_bpm": round(float(tempo_bpm), 3),
            "bar_seconds": round(bar_seconds, 4),
            "timing_uncertainty_s": round(timing["uncertainty_s"], 3),
            "starts_in_recording_s": round(skip_s, 3),
        },
        **report,
        playback_stopped=True,
        position_restored=position_restored,
        steps=steps,
        warnings=warnings,
        note=HONEST_NOTE,
    )


def call(
    args: Any,
    session: Any,
    expected_before: Any,
    writer: Any,
    listen: Callable[[float, Callable[[], None]], dict],
    *,
    bridge: Any = None,
    workspace: Path | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """``fl_set("song.check", args, session, expected_before=None)``."""
    try:
        registry.select_route(OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return _refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return _refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session, str) or not session:
        return _refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    if expected_before is not None and (not isinstance(expected_before, dict) or expected_before):
        return _refused("GUARD_INVALID", "expected_before: song.check takes no expected_before (omit or pass {})")
    spec = next(op.args for op in registry.operations() if op.name == OPERATION)
    violation = argspec.validate_args(args, spec)
    if violation:
        return _refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    if "project_flp" in args and "markers" in args:
        return _refused("INVALID_ARGUMENT", "pass either project_flp or markers, not both")

    root = (Path(workspace) if workspace else _WORKSPACE_ROOT).resolve()
    markers: list[dict[str, Any]] | None = None
    marker_source = "fixed_bars"
    file_bpm: float | None = None
    try:
        if "project_flp" in args:
            markers, file_bpm = _read_markers_from_flp(args["project_flp"], root)
            marker_source = "project_flp"
        elif "markers" in args:
            markers = _validate_markers_arg(args["markers"])
            marker_source = "argument"
    except _Stop as stop:
        return _refused(stop.code, stop.message)

    try:
        with writer.mutation():
            return _run(args, session, writer, bridge or writer.bridge, listen, root, markers, marker_source, clock, sleep, file_bpm)
    except MutationBusy as exc:
        return _refused("BUSY", f"another mutation is in progress: {exc}")
