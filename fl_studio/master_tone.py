"""``fl_set master.tone``: nudge the Master EQ toward a reference WAV's tonal balance by listening.

Play one passage, record FL's own sound (``audio_prepare listen``), compare the 7-band spectral
shape (loudness-invariant) with the same length of a reference WAV inside the workspace, adjust
only the band gains of ``Fruity Parametric EQ 2`` on the Master, and play the same passage again.
A measurement is not an audition, and matching a spectral balance does not make a track sound good.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Callable

from . import argspec, file_tools, registry
from .audio import audio
from .composite import _Failure, _info, _sent, _step_row, _truthy
from .providers import midi
from .write import MutationBusy

OPERATION = "fl.composite.master.tone"
SHORT = "master.tone"

DEFAULT_SECONDS = 8.0
DEFAULT_MAX_CHANGE_DB = 3.0
MAX_CHANGE_DB_LIMIT = 6.0
DEFAULT_MAX_STEPS = 3
DAMPING = 0.6
DONE_DIFF_DB = 0.5
IMPROVE_MARGIN_DB = 0.05
MIN_STEP_DB = 0.15
MIN_BAND_SHARE = 3e-5  # -45 dB of the whole; the top band of ordinary music lies near -35 dB, so not higher
LISTEN_LATE_S = 0.5
SLICE_SHORT_S = 0.1   # a recording of 12 s comes out as 11.98 s; that much may be missing at the end
NORM_TOLERANCE = 0.002
DISPLAY_VERIFY_TOL_DB = 0.35

BAND_ORDER = tuple(name for name, _, _ in audio.BANDS)
MAXIMIZER_PLUGINS = frozenset({"emphasizer", "fruity limiter", "maximus"})
HONEST_NOTE = (
    "A measurement is not an audition, and matching a spectral balance does not make a track sound good."
)

# Read live from FL Studio 26.2.3 on 27.12.2026: "Band N level" ("-1.4dB"), "Band N freq" ("114Hz"), "Band N type"
# ("Low shelf", "Peaking", "High shelf"). The bands are NOT in frequency order and the user can move them, so each
# measured band gets the control that acts there now. Never touches frequency, width or type.
PLUGINS: dict[str, dict[str, Any]] = {   # keys in lower case: FL and the project file spell the name differently
    "fruity parametric eq 2": {"controls": 7, "gain_range_db": (-18.0, 18.0)},
}
MIN_CONTROLS = 3   # with fewer usable bands there is no balance to shape
LOW_SHELF_MAX_HZ, HIGH_SHELF_MIN_HZ = 250.0, 3000.0

_DB_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*dB\s*$", re.IGNORECASE)
_HZ_RE = re.compile(r"^\s*(\d+(?:\.\d*)?)\s*(k?)Hz\s*$", re.IGNORECASE)
_WORKSPACE_ROOT = Path(__file__).resolve().parents[1]


def _result(ok: bool, outcome: str, **extra: Any) -> dict:
    return {"ok": ok, "kind": "composite", "operation": OPERATION, "outcome": outcome, **extra}


def _refused(code: str, message: str, **extra: Any) -> dict:
    return _result(False, "refused", code=code, message=message, **extra)


class _Stop(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _parse_db(text: object) -> float | None:
    if text is None or isinstance(text, bool):
        return None
    match = _DB_RE.fullmatch(str(text))
    if match is None:
        return None
    value = float(match.group(1))
    return value if math.isfinite(value) else None


def _parse_hz(text: object) -> float | None:
    match = _HZ_RE.fullmatch(str(text))
    return float(match.group(1)) * (1000.0 if match.group(2) else 1.0) if match else None


def assign_controls(rows: dict[str, dict[str, Any]], count: int) -> dict[str, str]:
    """{measured band: "Band N level"} from the live frequency and type of each EQ band. A low shelf takes the lowest
    band, a high shelf the highest, a peak the band it lies in (the one nearest its middle); other types are left alone."""
    limits = {name: (low, high) for name, low, high in audio.BANDS}
    found: dict[str, tuple[float, str]] = {}
    for number in range(1, count + 1):
        level = f"Band {number} level"
        hertz = _parse_hz((rows.get(f"Band {number} freq") or {}).get("display"))
        kind = str((rows.get(f"Band {number} type") or {}).get("display") or "").strip().lower()
        if level not in rows or not hertz:
            continue
        if kind == "low shelf" and hertz <= LOW_SHELF_MAX_HZ:
            band, distance = BAND_ORDER[0], -1.0   # a shelf covers the whole end of the range: before any peak
        elif kind == "high shelf" and hertz >= HIGH_SHELF_MIN_HZ:
            band, distance = BAND_ORDER[-1], -1.0
        elif kind == "peaking":
            band = next((name for name, (low, high) in limits.items() if low <= hertz < high), "")
            if not band:
                continue
            distance = abs(math.log2(hertz / math.sqrt(limits[band][0] * limits[band][1])))
        else:
            continue
        if band not in found or distance < found[band][0]:
            found[band] = (distance, level)
    return {band: found[band][1] for band in BAND_ORDER if band in found}


def _is_finite_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _round_within_bounds(value: float, low: float, high: float, anchor: float) -> float:
    """Round to 0.1 dB without ever stepping outside [low, high] around anchor."""
    clamped = min(max(value, low), high)
    rounded = round(clamped, 1)
    if rounded > high + 1e-9:
        rounded = math.floor(high * 10 + 1e-9) / 10
    elif rounded < low - 1e-9:
        rounded = math.ceil(low * 10 - 1e-9) / 10
    # Guard against tiny binary float drift at exact anchor caps.
    if rounded > high:
        rounded = high
    if rounded < low:
        rounded = low
    if rounded == 0.0:
        return 0.0
    if abs(rounded - anchor) > max(abs(high - anchor), abs(anchor - low)) + 1e-9:
        return anchor
    return rounded


def load_audio_slice(path: Path, start_s: float, seconds: float) -> dict[str, Any]:
    """Read an exact-length slice from a WAV file and measure spectrum and loudness using ``audio.py``."""
    if not _is_finite_number(start_s) or start_s < 0.0:
        raise _Stop("INVALID_ARGUMENT", "reference_start_s: must be a non-negative finite number")
    if not _is_finite_number(seconds) or seconds <= 0.0:
        raise _Stop("INVALID_ARGUMENT", "seconds: must be a positive finite number")
    try:
        info = audio.sf.info(str(path))
    except Exception as exc:  # noqa: BLE001
        raise _Stop("AUDIO_READ_FAILED", f"could not read audio header: {type(exc).__name__}") from exc
    rate = int(info.samplerate)
    channels = max(1, int(info.channels))
    source_frames = int(info.frames)
    if rate <= 0 or source_frames <= 0:
        raise _Stop("AUDIO_READ_FAILED", "audio file contains no frames")
    start_frame = int(round(float(start_s) * rate))
    want_frames = int(round(float(seconds) * rate))
    if start_frame < 0 or want_frames <= 0:
        raise _Stop("INVALID_ARGUMENT", "audio slice bounds must be positive")
    end_frame = start_frame + want_frames
    if end_frame > source_frames:
        if end_frame - source_frames <= max(1, int(SLICE_SHORT_S * rate)) and source_frames > start_frame:
            want_frames = source_frames - start_frame
        else:
            duration = source_frames / rate
            raise _Stop(
                "INVALID_ARGUMENT",
                f"requested slice [{start_s:.2f}s, {start_s + seconds:.2f}s] exceeds file length ({duration:.2f}s)",
            )
    per_frame_bytes = (channels + 1) * 8
    if want_frames * per_frame_bytes > audio.MAX_DECODED_AUDIO_BYTES:
        raise _Stop("AUDIO_READ_FAILED", "audio slice exceeds the decoded memory limit")
    try:
        data, read_rate = audio.sf.read(
            str(path), start=start_frame, frames=want_frames, always_2d=True, dtype="float64"
        )
    except Exception as exc:  # noqa: BLE001
        raise _Stop("AUDIO_READ_FAILED", f"could not decode audio slice: {type(exc).__name__}") from exc
    if data.size == 0:
        raise _Stop("AUDIO_READ_FAILED", "audio slice contains no samples")
    mono = data.mean(axis=1)
    stereo = data[:, :2] if data.shape[1] >= 2 else None
    loaded = audio.Loaded(
        path=str(path),
        samples=mono,
        stereo=stereo,
        rate=int(read_rate),
        channels=int(data.shape[1]),
        duration=len(mono) / int(read_rate),
        meta={"start_s": float(start_s), "seconds": float(seconds)},
        channel_samples=data,
    )
    spectrum = audio.measure_spectrum(loaded)
    loudness = audio.measure_loudness(loaded)
    max_abs = float(audio.np.max(audio.np.abs(mono))) if mono.size else 0.0
    return {"spectrum": spectrum, "loudness": loudness, "max_abs": max_abs, "duration_s": loaded.duration}


def band_shares_from_spectrum(spectrum: dict[str, Any]) -> dict[str, float]:
    """Extract raw ``energy_share`` values (never ``level_db``, which audio.py sets to 0.0 on silence)."""
    bands = spectrum.get("bands")
    if not isinstance(bands, dict):
        raise _Stop("BAD_RECORDING", "spectrum measurement is missing band data")
    shares: dict[str, float] = {}
    for name in BAND_ORDER:
        entry = bands.get(name)
        if not isinstance(entry, dict) or not _is_finite_number(entry.get("energy_share")):
            raise _Stop("BAD_RECORDING", f"spectrum measurement is missing energy_share for band {name!r}")
        share = float(entry["energy_share"])
        if share < 0.0:
            raise _Stop("BAD_RECORDING", f"spectrum energy_share for band {name!r} is negative")
        shares[name] = share
    return shares


def compare_band_shapes(ref_shares: dict[str, float], cur_shares: dict[str, float]) -> dict[str, Any]:
    """Compute loudness-invariant per-band dB shape differences (``ref_shape - cur_shape``)."""
    active = [b for b in BAND_ORDER if ref_shares[b] >= MIN_BAND_SHARE and cur_shares[b] >= MIN_BAND_SHARE]
    ignored = [b for b in BAND_ORDER if b not in active]
    if not active:
        raise _Stop("NO_ACTIVE_BANDS", "no frequency bands had enough signal in both reference and mix")
    ref_raw = {b: 10.0 * math.log10(ref_shares[b]) for b in active}
    cur_raw = {b: 10.0 * math.log10(cur_shares[b]) for b in active}
    ref_mean = sum(ref_raw.values()) / len(active)
    cur_mean = sum(cur_raw.values()) / len(active)
    diff: dict[str, float | None] = {}
    for b in BAND_ORDER:
        if b in ref_raw:
            diff[b] = round((ref_raw[b] - ref_mean) - (cur_raw[b] - cur_mean), 3)
        else:
            diff[b] = None
    total = sum(abs(diff[b]) for b in active if diff[b] is not None) / len(active)
    return {
        "active_bands": active,
        "ignored_bands": ignored,
        "diff_db": diff,
        "total_diff_db": round(total, 3),
    }


def plan_band_gains(
    diff_db: dict[str, float | None],
    current_db: dict[str, float],
    original_db: dict[str, float],
    max_change_db: float,
    gain_range_db: tuple[float, float],
) -> dict[str, float]:
    """Smooth across adjacent active bands, damp, clamp around original gains, and skip tiny moves."""
    gain_min, gain_max = gain_range_db
    targets: dict[str, float] = {}
    for idx, band in enumerate(BAND_ORDER):
        if diff_db.get(band) is None or band not in current_db:   # nothing heard there, or no control for it
            continue
        weighted_sum = 0.0
        weight_total = 0.0
        for offset, weight in ((-1, 0.25), (0, 0.5), (1, 0.25)):
            pos = idx + offset
            if 0 <= pos < len(BAND_ORDER):
                neighbor_diff = diff_db.get(BAND_ORDER[pos])
                if neighbor_diff is not None:
                    weighted_sum += weight * neighbor_diff
                    weight_total += weight
        if weight_total <= 0.0:
            continue
        smoothed = weighted_sum / weight_total
        delta = smoothed * DAMPING
        orig = original_db[band]
        cur = current_db[band]
        low = max(gain_min, orig - max_change_db)
        high = min(gain_max, orig + max_change_db)
        target = _round_within_bounds(cur + delta, low, high, orig)
        if abs(target - cur) >= MIN_STEP_DB:
            targets[band] = target
    return targets


class _Run:
    def __init__(
        self,
        args: dict[str, Any],
        session: str,
        fingerprint: str,
        writer: Any,
        bridge: Any,
        listen: Callable[[float], dict],
        workspace: Path,
        ref_rel: str,
        ref_shares: dict[str, float],
    ) -> None:
        self.args = args
        self.session = session
        self.fingerprint = fingerprint
        self.writer = writer
        self.bridge = bridge
        self.listen = listen
        self.workspace = workspace
        self.ref_rel = ref_rel
        self.ref_shares = ref_shares
        self.slot = int(args["slot"])
        self.seconds = float(args.get("seconds", DEFAULT_SECONDS))
        self.max_change_db = float(args.get("max_change_db", DEFAULT_MAX_CHANGE_DB))
        self.max_steps = int(args.get("max_steps", DEFAULT_MAX_STEPS))
        self.keep = bool(args.get("keep", True))
        self.target = {"target_kind": "mixer_effect", "track": 0, "slot": self.slot}
        self.steps: list[dict] = []
        self.passes: list[dict] = []
        self.warnings: list[str] = []
        self.plugin = ""
        self.plugin_spec: dict[str, Any] = {}
        self.band_map: dict[str, str] = {}
        self.original_norm: dict[str, float] = {}
        self.original_db: dict[str, float] = {}
        self.indices: dict[str, int] = {}
        self.current_norm: dict[str, float] = {}
        self.current_db: dict[str, float] = {}
        self.touched_bands: set[str] = set()
        self.by_hand: dict[str, float] = {}   # bands somebody moved in FL meanwhile: theirs, never put back
        self.started = False

    def read_ping(self) -> dict[str, Any]:
        try:
            answer = self.bridge.read("ping")
        except midi.BridgeError as exc:
            raise _Stop("PREREAD_FAILED", f"ping: {exc.code}: {exc.message}") from exc
        if (answer.get("session") or {}).get("session_fingerprint") != self.session:
            raise _Stop("SESSION_CHANGED", "the live session changed; read the state again")
        result = answer.get("result")
        return result if isinstance(result, dict) else {}

    def read_master_track(self) -> dict[str, Any]:
        try:
            answer = self.bridge.read("mixer.track", {"track": 0})
        except midi.BridgeError as exc:
            raise _Stop("PREREAD_FAILED", f"mixer.track: {exc.code}: {exc.message}") from exc
        if (answer.get("session") or {}).get("session_fingerprint") != self.session:
            raise _Stop("SESSION_CHANGED", "the live session changed; read the state again")
        result = answer.get("result")
        if not isinstance(result, dict):
            raise _Stop("PREREAD_FAILED", "mixer.track returned an unexpected payload")
        return result

    def read_params(self) -> dict[str, dict[str, Any]]:
        try:
            answer = self.bridge.read(
                "plugin.params",
                {**self.target, "limit": 128, "offset": 0, "skip_padding": True},
            )
        except midi.BridgeError as exc:
            raise _Stop("PREREAD_FAILED", f"plugin.params: {exc.code}: {exc.message}") from exc
        if (answer.get("session") or {}).get("session_fingerprint") != self.session:
            raise _Stop("SESSION_CHANGED", "the live session changed; read the state again")
        result = answer.get("result") or {}
        if result.get("target_fingerprint") != self.fingerprint:
            raise _Stop("STALE_EXPECTATION", "another plug-in is in this slot than the one the caller observed")
        self.plugin = str(result.get("plugin") or "")
        out: dict[str, dict[str, Any]] = {}
        for row in result.get("params") or []:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                continue
            out[row["name"]] = {**row, "db": _parse_db(row.get("display"))}
        return out

    def bind_eq_params(self, rows: dict[str, dict[str, Any]]) -> None:
        spec = PLUGINS.get(self.plugin.strip().lower())
        if spec is None:
            raise _Stop(
                "PLUGIN_UNSUPPORTED",
                f"slot {self.slot} of the Master holds {self.plugin!r}; supported: Fruity Parametric EQ 2",
            )
        self.plugin_spec = spec
        self.band_map = assign_controls(rows, spec["controls"])
        if len(self.band_map) < MIN_CONTROLS:
            raise _Stop("CONTROL_UNREADABLE", f"only {len(self.band_map)} EQ bands could be read and used; "
                                              f"at least {MIN_CONTROLS} peaking or shelf bands are needed")
        missing = [band for band in BAND_ORDER if band not in self.band_map]
        if missing:
            self.warnings.append("no EQ band acts in: " + ", ".join(missing) + "; these stay as they are")
        for band, param_name in self.band_map.items():
            row = rows[param_name]
            index = row.get("index")
            value = row.get("value")
            db = row.get("db")
            if type(index) is not int or index < 0:
                raise _Stop("CONTROL_UNREADABLE", f"{param_name!r} has no valid parameter index")
            if not _is_finite_number(value) or not (0.0 <= float(value) <= 1.0):
                raise _Stop("CONTROL_UNREADABLE", f"{param_name!r} has no valid normalized value")
            if db is None:
                raise _Stop("CONTROL_UNREADABLE", f"{param_name!r} is not readable in dB (got {row.get('display')!r})")
            self.indices[band] = index
            self.original_norm[band] = float(value)
            self.original_db[band] = float(db)
        self.current_norm = dict(self.original_norm)
        self.current_db = dict(self.original_db)

    def check_master_placement(self, master: dict[str, Any]) -> None:
        plugins = master.get("plugins") or []
        for entry in plugins:
            if not isinstance(entry, dict):
                continue
            if entry.get("slot") == self.slot and entry.get("enabled") is False:
                raise _Stop("PLUGIN_SETTING", f"slot {self.slot} on the Master is disabled")
            mix = entry.get("mix_level")
            if entry.get("slot") == self.slot and _is_finite_number(mix):
                if mix < 0.01:   # found live: every gain moved and nothing was heard
                    raise _Stop("PLUGIN_SETTING", f"slot {self.slot} on the Master has its mix level at 0, so the EQ "
                                                  "is not heard; raise it with fl_set mixer.slot_mix first")
                if mix < 0.99:
                    self.warnings.append(f"the EQ's slot mix level is {mix:.2f}: its changes are heard only in part")
        active_maximizers = [
            entry
            for entry in plugins
            if isinstance(entry, dict)
            and entry.get("enabled") is not False
            and str(entry.get("name") or "").strip().lower() in MAXIMIZER_PLUGINS
            and type(entry.get("slot")) is int
        ]
        earlier = [entry for entry in active_maximizers if entry["slot"] < self.slot]
        if earlier:
            names = ", ".join(f"{e.get('name')} (slot {e['slot']})" for e in earlier)
            raise _Stop(
                "EQ_AFTER_MAXIMIZER",
                f"EQ on Master slot {self.slot} sits after maximizer {names}; move EQ before the maximizer first",
            )
        later = [entry for entry in active_maximizers if entry["slot"] > self.slot]
        if not later:
            self.warnings.append(
                "No maximizer follows this EQ on the Master; boosting bands may raise peaks."
            )

    def write(self, name: str, operation: str, args: dict[str, Any], before: dict[str, Any] | None, tool: str) -> dict:
        receipt = self.writer.write(operation, args, self.session, before, tool=tool)
        self.steps.append(_step_row(name, receipt))
        return receipt

    def stop_playback(self) -> bool:
        if not self.started:
            return True
        try:
            playing = _truthy(_info(self.bridge, self.session).get("playing"))
        except Exception:  # noqa: BLE001 - unreadable state means attempt to stop
            playing = True
        if playing:
            try:
                receipt = self.write(
                    "stop", "transport.playing", {"playing": False}, {"playing": True}, "fl_transport"
                )
            except Exception:  # noqa: BLE001
                return False
            if not receipt.get("ok"):
                return False
        self.started = False
        return True

    def _extract_measurement(self, heard: dict[str, Any]) -> tuple[dict[str, float], float | None]:
        measurement = heard.get("measurement") if isinstance(heard.get("measurement"), dict) else {}
        spectrum = measurement.get("spectrum") if isinstance(measurement.get("spectrum"), dict) else None
        loudness = measurement.get("loudness") if isinstance(measurement.get("loudness"), dict) else None
        if spectrum is not None and isinstance(spectrum.get("bands"), dict):
            shares = band_shares_from_spectrum(spectrum)
            peak = loudness.get("true_peak_dbtp") if loudness else None
            return shares, float(peak) if _is_finite_number(peak) else None
        rec_path = heard.get("path")
        if isinstance(rec_path, str) and rec_path:
            resolved = file_tools.resolve_in_workspace(rec_path, self.workspace, suffix=".wav")
            if isinstance(resolved, Path):
                measured = load_audio_slice(resolved, 0.0, self.seconds)
                shares = band_shares_from_spectrum(measured["spectrum"])
                peak = measured["loudness"].get("true_peak_dbtp")
                return shares, float(peak) if _is_finite_number(peak) else None
        raise _Stop("BAD_RECORDING", "recording measurement is missing spectral band data")

    def hear(self, pass_index: int) -> dict[str, Any]:
        info = _info(self.bridge, self.session)
        pos_receipt = self.write(
            "position",
            "transport.song_position",
            {"position": float(self.args["position"]), "tolerance": 0.002},
            {"song_position_normalized": info.get("song_pos")},
            "fl_transport",
        )
        if not pos_receipt.get("ok"):
            raise _Stop("TRANSPORT_FAILED", "the song position could not be set")
        self.started = True
        play_receipt = self.write(
            "play", "transport.playing", {"playing": True}, {"playing": False}, "fl_transport"
        )
        if not play_receipt.get("ok"):
            raise _Stop("TRANSPORT_FAILED", "playback could not be started")
        try:
            answer = self.listen(self.seconds)
        finally:
            stopped = self.stop_playback()
        if not stopped:
            raise _Stop("STILL_PLAYING", "playback could not be stopped; stop FL yourself")
        if not isinstance(answer, dict) or not answer.get("ok"):
            raise _Stop(
                str((answer or {}).get("code") or "LISTEN_FAILED"),
                str((answer or {}).get("message") or "listening failed"),
            )
        heard = answer.get("result") or {}
        if heard.get("silent"):
            raise _Stop(
                "NOTHING_HEARD",
                "nothing was heard at this position (silence, a muted Master, or an audio driver bypassing Windows)",
            )
        if heard.get("gaps") or float(heard.get("sound_from_s") or 0.0) > LISTEN_LATE_S:
            raise _Stop("BAD_RECORDING", "the recording has gaps or a late start; the passes would not be comparable")
        self.check_untouched()
        shares, peak = self._extract_measurement(heard)
        cmp = compare_band_shapes(self.ref_shares, shares)
        row = {
            "pass": pass_index,
            "path": heard.get("path"),
            "gains_db": {b: round(value, 2) for b, value in self.current_db.items()},
            "band_diff_db": cmp["diff_db"],
            "active_bands": cmp["active_bands"],
            "ignored_bands": cmp["ignored_bands"],
            "total_diff_db": cmp["total_diff_db"],
            "true_peak_dbtp": round(peak, 2) if peak is not None else None,
        }
        self.passes.append(row)
        return row

    def check_untouched(self) -> None:
        """Somebody may turn an EQ knob while we listen: the passes are then not comparable and the knob is theirs."""
        rows = self.read_params()
        for band, name in self.band_map.items():
            value = (rows.get(name) or {}).get("value")
            if not _is_finite_number(value):
                raise _Stop("CONTROL_UNREADABLE", f"{name!r} could not be read after listening")
            if abs(float(value) - self.current_norm[band]) > NORM_TOLERANCE:
                self.by_hand[band] = float(value)
        if self.by_hand:
            raise _Stop("CHANGED_IN_FL", "moved in FL during the recording and left as set there: "
                        + ", ".join(self.band_map[band] for band in self.by_hand))

    def apply_targets(self, targets: dict[str, float]) -> None:
        for band, target_db in targets.items():
            param_name = self.band_map[band]
            before_norm = self.current_norm[band]
            self.touched_bands.add(band)
            receipt = self.write(
                f"{param_name} {target_db:+.1f} dB",
                "plugin.param_display",
                {
                    **self.target,
                    "allow_master": True,
                    "param": param_name,
                    "target": target_db,
                    "target_unit": "dB",
                    "tolerance": 0.15,
                },
                {
                    "target_fingerprint": self.fingerprint,
                    "parameter_name": param_name,
                    "normalized_value": before_norm,
                },
                "fl_set",
            )
            if not receipt.get("ok") or receipt.get("outcome") != "applied":
                raise _Stop(
                    str(receipt.get("code") or "CONTROL_FAILED"),
                    f"{param_name}: {receipt.get('code') or receipt.get('outcome')}: {receipt.get('message')}",
                )
        rows = self.read_params()
        for band, target_db in targets.items():
            param_name = self.band_map[band]
            row = rows.get(param_name)
            if row is None or row.get("db") is None or not _is_finite_number(row.get("value")):
                raise _Stop("CONTROL_UNREADABLE", f"{param_name!r} could not be re-read in dB after write")
            if abs(float(row["db"]) - target_db) > DISPLAY_VERIFY_TOL_DB:
                raise _Stop(
                    "CONTROL_FAILED",
                    f"{param_name} reads {row['db']} dB after {target_db:.1f} dB was written",
                )
            self.current_norm[band] = float(row["value"])
            self.current_db[band] = float(row["db"])

    def restore_to(self, want_norm: dict[str, float]) -> bool:
        """Restore every touched band independently so one failure never skips remaining bands."""
        bands = [band for band in BAND_ORDER if band in self.touched_bands and band not in self.by_hand]
        if not bands:
            return True
        try:
            now_rows = self.read_params()
        except Exception:  # noqa: BLE001
            now_rows = {}
        all_ok = True
        for band in bands:
            target_norm = want_norm[band]
            param_name = self.band_map[band]
            index = self.indices[band]
            try:
                cur = now_rows.get(param_name)
                if cur is not None and _is_finite_number(cur.get("value")):
                    if abs(float(cur["value"]) - target_norm) <= 1e-4:
                        continue
                    before_norm = float(cur["value"])
                else:
                    before_norm = self.current_norm[band]
                receipt = self.write(
                    f"restore {param_name}",
                    "plugin.param",
                    {**self.target, "allow_master": True, "index": index, "value": target_norm},
                    {
                        "target_fingerprint": self.fingerprint,
                        "parameter_name": param_name,
                        "normalized_value": before_norm,
                    },
                    "fl_set",
                )
                all_ok = all_ok and bool(receipt.get("ok"))
            except Exception:  # noqa: BLE001 - continue restoring other bands
                all_ok = False
        try:
            after_rows = self.read_params()
        except Exception:  # noqa: BLE001
            return False
        verified = True
        for band in bands:
            param_name = self.band_map[band]
            row = after_rows.get(param_name)
            if row is None or not _is_finite_number(row.get("value")):
                verified = False
                continue
            if abs(float(row["value"]) - want_norm[band]) > NORM_TOLERANCE:
                verified = False
            else:
                self.current_norm[band] = float(row["value"])
                if row.get("db") is not None:
                    self.current_db[band] = float(row["db"])
        return all_ok and verified

    def undo_map(self) -> dict[str, dict[str, Any]]:
        return {
            self.band_map[b]: {
                "band": b,
                "index": self.indices[b],
                "value": self.original_norm[b],
                "db": self.original_db[b],
            }
            for b in BAND_ORDER
            if b in self.indices
        }


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "pass": row["pass"],
        "total_diff_db": row["total_diff_db"],
        "true_peak_dbtp": row["true_peak_dbtp"],
        "band_diff_db": row["band_diff_db"],
        "gains_db": row["gains_db"],
    }


def _run(
    args: dict[str, Any],
    session: str,
    fingerprint: str,
    writer: Any,
    bridge: Any,
    listen: Callable[[float], dict],
    workspace: Path,
    ref_rel: str,
    ref_shares: dict[str, float],
) -> dict[str, Any]:
    latch = writer.latch()
    if latch is not None:
        return _refused(
            "WRITES_LATCHED",
            "a previous write left its outcome in doubt; inspect FL and clear the latch with fl_write_ack",
            latch_id=latch.get("latch_id"),
        )
    run = _Run(args, session, fingerprint, writer, bridge, listen, workspace, ref_rel, ref_shares)
    try:
        ping = run.read_ping()
        if ping.get("verified_writes_enabled") is not True:
            return _refused("WRITE_MODE_OFF", "write mode is off; enable it with fl_write_mode")
        info = _info(bridge, session)
        if _truthy(info.get("playing")) or _truthy(info.get("recording")):
            return _refused("NOT_STOPPED", "FL is playing or recording; stop it first")
        if info.get("safe_to_edit") not in (True, 1):
            return _refused("NOT_SAFE_TO_EDIT", "FL does not report the project as safe to edit")
        master = run.read_master_track()
        run.check_master_placement(master)
        rows = run.read_params()
        run.bind_eq_params(rows)
    except _Failure as failure:
        return _refused(failure.result.get("code", "PREREAD_FAILED"), str(failure.result.get("message")))
    except _Stop as stop:
        return _refused(stop.code, stop.message)

    try:
        first = run.hear(0)
        best = first
        best_norm = dict(run.original_norm)
        best_db = dict(run.original_db)
        current_pass = first
        capped = False

        for step_idx in range(1, run.max_steps + 1):
            if best["total_diff_db"] <= DONE_DIFF_DB:
                break
            targets = plan_band_gains(
                current_pass["band_diff_db"],
                run.current_db,
                run.original_db,
                run.max_change_db,
                run.plugin_spec["gain_range_db"],
            )
            if not targets:
                capped = True
                break
            run.apply_targets(targets)
            heard = run.hear(step_idx)
            current_pass = heard
            if heard["total_diff_db"] < best["total_diff_db"] - IMPROVE_MARGIN_DB:
                best = heard
                best_norm = dict(run.current_norm)
                best_db = dict(run.current_db)
            else:
                break

        improved = best["pass"] > 0
        want_norm = best_norm if (run.keep and improved) else run.original_norm
        want_pass = best["pass"] if (run.keep and improved) else 0
        last_pass = run.passes[-1]["pass"]

        if run.touched_bands and last_pass != want_pass:
            if not run.restore_to(want_norm):
                latch = writer.latch_now(
                    _result(False, "unknown", code="RESTORE_FAILED"),
                    "master.tone could not prove that the EQ band gains were restored",
                )
                return _result(
                    False,
                    "unknown",
                    code="RESTORE_FAILED",
                    latch_id=latch["latch_id"],
                    verified=False,
                    message="the EQ gains may still be changed; compare them with `undo`",
                    plugin=run.plugin,
                    slot=run.slot,
                    reference=run.ref_rel,
                    reference_start_s=float(args.get("reference_start_s", 0.0)),
                    seconds=run.seconds,
                    passes=run.passes,
                    steps=run.steps,
                    undo=run.undo_map(),
                    warnings=run.warnings,
                    note=HONEST_NOTE,
                )

        if run.keep and improved:
            after = best
            changed = True
            note = HONEST_NOTE
        elif not run.keep and improved:
            after = first
            changed = False
            note = f"Trial only (keep=false): original EQ gains restored. {HONEST_NOTE}"
        elif capped:
            after = first
            changed = False
            note = f"Gain limit ({run.max_change_db:.1f} dB) or minimum step reached; original EQ gains restored. {HONEST_NOTE}"
        else:
            after = first
            changed = False
            note = f"No improvement over baseline; original EQ gains restored. {HONEST_NOTE}"

        return _result(
            True,
            "applied",
            verified=True,
            plugin=run.plugin,
            slot=run.slot,
            controls=run.band_map,
            reference=run.ref_rel,
            reference_start_s=float(args.get("reference_start_s", 0.0)),
            seconds=run.seconds,
            changed=changed,
            improved=improved,
            kept_pass=want_pass,
            active_bands=first["active_bands"],
            ignored_bands=first["ignored_bands"],
            before=_summary(first),
            after=_summary(after),
            best=_summary(best),
            passes=run.passes,
            undo=run.undo_map(),
            steps=run.steps,
            warnings=run.warnings,
            note=note,
        )
    except BaseException as exc:  # noqa: BLE001 - clean up and re-raise BaseException (e.g. KeyboardInterrupt)
        interrupted = None if isinstance(exc, Exception) else exc
        if isinstance(exc, _Failure):
            code, message = exc.result.get("code", "PREREAD_FAILED"), str(exc.result.get("message"))
        elif isinstance(exc, _Stop):
            code, message = exc.code, exc.message
        else:
            code, message = "INTERNAL_ERROR", type(exc).__name__

        stopped = True
        if run.started:
            try:
                stopped = run.stop_playback()
            except Exception:  # noqa: BLE001
                stopped = False
        restored = True
        if run.touched_bands:
            try:
                restored = run.restore_to(run.original_norm)
            except Exception:  # noqa: BLE001
                restored = False
        latch = writer.latch()
        if not (stopped and restored) and latch is None:
            latch = writer.latch_now(
                _result(False, "unknown", code=code),
                "master.tone could not prove that playback stopped and the EQ gains were restored",
            )
        if interrupted is not None:
            raise interrupted
        if not stopped:
            message += "; FL MAY STILL BE PLAYING: stop it yourself"
        if not restored:
            message += "; the EQ gains may still be changed: compare them with undo"
        sent = any(_sent(row) for row in run.steps)
        return _result(
            False,
            "unknown" if latch else ("applied" if sent else "refused"),
            code=code,
            message=message,
            verified=None if latch else True,
            latch_id=latch.get("latch_id") if latch else None,
            playback_stopped=stopped,
            controls_restored=restored,
            passes=run.passes,
            steps=run.steps,
            undo=run.undo_map(),
            warnings=run.warnings,
            note=HONEST_NOTE,
        )


def call(
    args: Any,
    session: Any,
    expected_before: Any,
    writer: Any,
    listen: Callable[[float], dict],
    *,
    bridge: Any = None,
    workspace: Path | None = None,
) -> dict[str, Any]:
    """``fl_set("master.tone", args, session, {"target_fingerprint": ...})``."""
    try:
        registry.select_route(OPERATION, predicates=writer.predicates)
    except registry.NoRoute as exc:
        return _refused("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(args, dict):
        return _refused("INVALID_ARGUMENT", "args: must be an object")
    if not isinstance(session, str) or not session:
        return _refused("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory")
    if (
        not isinstance(expected_before, dict)
        or set(expected_before) != {"target_fingerprint"}
        or not isinstance(expected_before["target_fingerprint"], str)
        or not expected_before["target_fingerprint"]
    ):
        return _refused(
            "GUARD_MISSING",
            "expected_before: must be {target_fingerprint} of Fruity Parametric EQ 2 on the Master "
            "(fl_state mixer_track, track 0)",
        )
    spec = next(op.args for op in registry.operations() if op.name == OPERATION)
    violation = argspec.validate_args(args, spec)
    if violation:
        return _refused("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])

    root = (Path(workspace) if workspace else _WORKSPACE_ROOT).resolve()
    ref_resolved = file_tools.resolve_in_workspace(args["reference"], root, suffix=".wav")
    if isinstance(ref_resolved, dict):
        return _refused(ref_resolved.get("code", "INVALID_ARGUMENT"), str(ref_resolved.get("message")))
    ref_rel = ref_resolved.relative_to(root).as_posix()
    seconds = float(args.get("seconds", DEFAULT_SECONDS))
    ref_start_s = float(args.get("reference_start_s", 0.0))
    try:
        ref_measured = load_audio_slice(ref_resolved, ref_start_s, seconds)
        if ref_measured["max_abs"] < 1e-6 or ref_measured["loudness"].get("lufs_integrated") is None:
            return _refused("REFERENCE_SILENT", "the requested reference slice is silent")
        ref_shares = band_shares_from_spectrum(ref_measured["spectrum"])
        if not any(share >= MIN_BAND_SHARE for share in ref_shares.values()):
            return _refused("REFERENCE_SILENT", "no frequency band in the reference slice has enough signal")
    except _Stop as stop:
        return _refused(stop.code, stop.message)

    try:
        with writer.mutation():
            return _run(
                args,
                session,
                expected_before["target_fingerprint"],
                writer,
                bridge or writer.bridge,
                listen,
                root,
                ref_rel,
                ref_shares,
            )
    except MutationBusy as exc:
        return _refused("BUSY", f"another mutation is in progress: {exc}")
