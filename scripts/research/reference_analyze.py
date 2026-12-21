"""Measure the build of a reference track the owner pointed at: tempo, key estimate, energy per 8-bar block.

Usage: python scripts/research/reference_analyze.py <audio file> <out.json>
The file is decoded with ffmpeg straight into memory (mono, 22050 Hz); nothing is copied or written next to it.
The output holds numbers only (no audio). This is a measurement, not a listening: it shows WHEN layers enter and
leave (kick, low end, highs, mids), not what they sound like.
"""
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
from scipy import signal

SR = 22050
NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


def decode(path):
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32).astype(np.float64)


def band(x, low, high):
    if low <= 0:
        sos = signal.butter(4, high, "low", fs=SR, output="sos")
    elif high >= SR / 2:
        sos = signal.butter(4, low, "high", fs=SR, output="sos")
    else:
        sos = signal.butter(4, [low, high], "band", fs=SR, output="sos")
    return signal.sosfilt(sos, x)


def envelope(x, hop=256):
    frames = len(x) // hop
    return np.sqrt((x[: frames * hop].reshape(frames, hop) ** 2).mean(axis=1))


def tempo_and_phase(x):
    """Tempo from the low band's onset envelope (comb search 110-150 BPM, 0.01 steps) and the beat phase."""
    hop = 256
    low = envelope(band(x, 30, 120), hop)
    onset = np.maximum(np.diff(low, prepend=low[0]), 0)
    rate = SR / hop
    best = (0, 0, 0)
    for bpm in np.arange(110.0, 150.0, 0.01):
        period = 60.0 / bpm * rate
        steps = int(len(onset) / period) - 1
        score_best, phase_best = 0, 0
        for phase in np.linspace(0, period, 24, endpoint=False):
            index = (phase + np.arange(steps) * period).astype(int)
            score = onset[index].sum()
            if score > score_best:
                score_best, phase_best = score, phase
        if score_best > best[0]:
            best = (score_best, bpm, phase_best / rate)
    return round(float(best[1]), 2), float(best[2])


def key_estimate(x):
    spectrum = np.abs(np.fft.rfft(band(x, 55, 2000)[: SR * 240] * 1.0)) ** 2
    freqs = np.fft.rfftfreq(min(len(x), SR * 240), 1 / SR)
    chroma = np.zeros(12)
    valid = (freqs > 55) & (freqs < 2000)
    pitch = np.round(69 + 12 * np.log2(freqs[valid] / 440.0)).astype(int) % 12
    np.add.at(chroma, pitch, spectrum[valid])
    chroma = chroma / chroma.sum()
    scores = []
    for tonic in range(12):
        for name, profile in (("major", MAJOR), ("minor", MINOR)):
            scores.append((float(np.corrcoef(np.roll(profile, tonic), chroma)[0, 1]), NOTES[tonic] + " " + name))
    scores.sort(reverse=True)
    strongest = [NOTES[i] for i in np.argsort(chroma)[::-1][:4]]
    return scores[:3], strongest


def db(value):
    return round(10 * math.log10(max(float(value), 1e-12)), 1)


def main():
    path, out = Path(sys.argv[1]), Path(sys.argv[2])
    x = decode(path)
    x = x / (np.abs(x).max() + 1e-12)
    bpm, phase = tempo_and_phase(x)
    beat = 60.0 / bpm
    keys, strongest = key_estimate(x)
    bands = {"sub_30_90": band(x, 30, 90), "bass_90_250": band(x, 90, 250), "mid_250_2k": band(x, 250, 2000),
             "upper_2k_6k": band(x, 2000, 6000), "high_6k_up": band(x, 6000, SR / 2)}
    low = bands["sub_30_90"]
    block_beats = 32                                      # 8 bars
    blocks = []
    start = phase
    index = 0
    while start + block_beats * beat <= len(x) / SR:
        a, b = int(start * SR), int((start + block_beats * beat) * SR)
        # kick presence: share of beats whose first 60 ms carry clearly more low energy than the rest of the beat
        hits = 0
        for k in range(block_beats):
            s = int((start + k * beat) * SR)
            head = (low[s:s + int(0.06 * SR)] ** 2).mean()
            rest = (low[s + int(0.2 * SR):s + int(beat * SR)] ** 2).mean() + 1e-12
            hits += head > 2.0 * rest and head > 1e-5
        row = {"block": index + 1, "bars": [index * 8 + 1, index * 8 + 8], "time": "%d:%02d" % divmod(int(start), 60),
               "rms_db": db((x[a:b] ** 2).mean()), "kick_beats_of_32": int(hits)}
        row.update({name: db((data[a:b] ** 2).mean()) for name, data in bands.items()})
        blocks.append(row)
        start += block_beats * beat
        index += 1
    result = {"file": path.name, "seconds": round(len(x) / SR, 1), "bpm": bpm, "first_beat_s": round(phase, 3),
              "key_candidates": [{"key": name, "correlation": round(score, 3)} for score, name in keys],
              "strongest_pitch_classes": strongest, "blocks_of_8_bars": blocks,
              "note": "bar numbers count from the first detected beat; the true bar 1 may be shifted by 1-3 beats"}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(result["file"], "| seconds", result["seconds"], "| bpm", bpm, "| key", result["key_candidates"], strongest)
    print("blk bars      time  rms   kick  sub   bass  mid   upper high")
    for row in blocks:
        print("%3d %3d-%-3d  %5s %5.1f  %2d/32 %5.1f %5.1f %5.1f %5.1f %5.1f" % (
            row["block"], row["bars"][0], row["bars"][1], row["time"], row["rms_db"], row["kick_beats_of_32"],
            row["sub_30_90"], row["bass_90_250"], row["mid_250_2k"], row["upper_2k_6k"], row["high_6k_up"]))


if __name__ == "__main__":
    main()
