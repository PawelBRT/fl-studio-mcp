"""Bar-level structure analysis of a rendered or reference audio file.

Claude, 2026-10-18. Read-only: opens the audio file, writes nothing.
Measures per bar: RMS level and five band levels; proposes section boundaries
where the music changes on phrase boundaries; labels are HYPOTHESES.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

BANDS = {"sub": (20, 60), "bass": (60, 250), "mid": (250, 2000), "high": (2000, 8000), "air": (8000, 20000)}


def _db(x: float) -> float:
    return round(10 * math.log10(max(x, 1e-12)), 1)


def analyze_structure(path: str, bpm: float, first_downbeat_s: float = 0.0,
                      beats_per_bar: int = 4, phrase_bars: int = 8,
                      change_db: float = 3.0, max_seconds: float = 900.0) -> dict:
    import soundfile as sf
    src = Path(path).resolve(strict=True)
    if not math.isfinite(bpm) or not 20 <= bpm <= 300:
        raise ValueError("bpm must be 20..300")
    if phrase_bars not in (4, 8, 16):
        raise ValueError("phrase_bars must be 4, 8 or 16")
    if type(beats_per_bar) is not int or not 1 <= beats_per_bar <= 16:
        raise ValueError("beats_per_bar must be 1..16")
    if not math.isfinite(first_downbeat_s) or first_downbeat_s < 0:
        raise ValueError("first_downbeat_s must be finite and nonnegative")
    if not math.isfinite(max_seconds) or not 0 < max_seconds <= 3600:
        raise ValueError("max_seconds must be 0..3600")
    if not math.isfinite(change_db) or change_db <= 0:
        raise ValueError("change_db must be positive")
    info = sf.info(str(src))
    rate = info.samplerate
    frames = min(info.frames, int(max_seconds * rate))
    bar_s = 60.0 / bpm * beats_per_bar
    start = int(round(first_downbeat_s * rate))
    n_bars = int(math.floor((frames-start)/(bar_s*rate)))
    if n_bars < 2:
        raise ValueError("audio too short for this tempo/offset")
    nfft = 1 << int(math.ceil(math.log2(math.ceil(bar_s*rate))))
    freqs = np.fft.rfftfreq(nfft, 1.0 / rate)
    bars = []
    feats = []   # per bar, dB: used for boundary detection, percentiles and medians only
    powers = []  # per bar, LINEAR power: section levels are power means of these, never means of dB values
    # Stream one bar instead of loading an entire high-rate multichannel track.
    # Average channel POWERS; folding waveforms to mono first erased antiphase audio.
    with sf.SoundFile(str(src)) as audio:
        for b in range(n_bars):
            left=start+round(b*bar_s*rate)
            right=start+round((b+1)*bar_s*rate)
            audio.seek(left)
            seg=audio.read(right-left,dtype="float32",always_2d=True)
            if len(seg)!=right-left or not np.isfinite(seg).all():
                raise ValueError("audio has truncated or non-finite samples")
            rms=float(np.mean(seg.astype(np.float64)**2))
            win=np.hanning(len(seg)).astype(np.float32)[:,None]
            spec=(np.abs(np.fft.rfft(seg*win,nfft,axis=0))**2).mean(axis=1)
            total=float(spec.sum()) or 1e-12
            lv={}
            lin=[rms]
            for name,(lo,hi) in BANDS.items():
                mask=(freqs>=lo)&(freqs<hi)
                part=float(spec[mask].sum())/total*rms
                lin.append(part)
                lv[name]=_db(part)
            powers.append(lin)
            bars.append({"bar":b+1,"start_s":round(first_downbeat_s+b*bar_s,3),
                         "rms_db":_db(rms),**{f"{k}_db":v for k,v in lv.items()}})
            feats.append([_db(rms)]+[lv[k] for k in BANDS])
    F = np.array(feats)
    P = np.array(powers)
    # Boundary candidates: phrase starts where the mean of the next phrase differs
    # from the previous phrase by >= change_db in level or any band. This is a trend heuristic on the mean of the
    # per-bar dB values (deliberately kept: a single loud bar must not outweigh a whole quiet phrase); the section
    # LEVELS reported below are true power means.
    bounds = [0]
    for b in range(phrase_bars, n_bars - 1, phrase_bars):
        prev = F[max(0, b - phrase_bars):b].mean(axis=0)
        nxt = F[b:min(n_bars, b + phrase_bars)].mean(axis=0)
        diff = np.abs(nxt - prev)
        if diff.max() >= change_db:
            bounds.append(b)
    bounds.append(n_bars)
    top = float(np.percentile(F[:, 0], 90))
    sub_med = float(np.median(F[:, 1]))
    sections = []
    for i in range(len(bounds) - 1):
        a, z = bounds[i], bounds[i + 1]
        m = 10 * np.log10(np.maximum(P[a:z].mean(axis=0), 1e-12))  # power mean of the bars, then dB
        energy = int(max(1, min(10, round(10 + (m[0] - top) / 2.0))))
        last = i == len(bounds) - 2
        if m[0] < top - 20:
            label = "silence/near-silence"
        elif m[0] >= top - 3:
            label = "main/drop"
        elif i == 0:
            label = "intro"
        elif last:
            label = "outro"
        elif m[1] < sub_med - 8:
            label = "breakdown (low end out)"
        else:
            label = "build/verse"
        sections.append({"bars": [a + 1, z], "n_bars": z - a,
                         "start_s": round(first_downbeat_s + a * bar_s, 2),
                         "end_s": round(first_downbeat_s + z * bar_s, 2),
                         "energy_1_10": energy, "rms_db": round(float(m[0]), 1),
                         "bands_db": {k: round(float(v), 1) for k, v in zip(BANDS, m[1:])},
                         "label_hypothesis": label})
    return {"file": str(src), "sample_rate": rate, "analysed_s": round(frames / rate, 2),
            "truncated": info.frames > frames, "bpm": bpm, "first_downbeat_s": first_downbeat_s,
            "bar_s": round(bar_s, 4), "bars_analysed": n_bars, "phrase_bars": phrase_bars,
            "sections": sections, "bars": bars,
            "method": "per-bar streaming RMS and FFT band levels (channel-power average, Hann); boundaries on phrase "
                      f"starts where level or a band changes by >= {change_db} dB between adjacent phrases",
            "limitations": ["Section rms_db and bands_db are power means of the bars (true section RMS), not means of dB values.",
                            "Labels are hypotheses from energy only; confirm by listening.",
                            "Assumes constant tempo; a wrong first_downbeat_s shifts every bar.",
                            "Band levels are relative to each bar's spectrum, not calibrated SPL.",
                            "Channel-power averages do not assess mono compatibility; measure correlation separately."],
            "interpretation": "measurements_only"}
