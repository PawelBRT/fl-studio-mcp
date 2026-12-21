"""Bar-by-bar layer map of a reference track: which layers play in every 4-bar block, and what the melodic layer does.

Usage: python scripts/research/reference_layers.py <audio file> <bpm> <first_beat_s> <out.json>
(bpm and first beat come from reference_analyze.py.) Decoded in memory with ffmpeg; numbers only are written.
Per 4-bar block: kick (share of beats with a low-band hit), low sustain between the beats (bass), hats (energy above
8 kHz), mid level (250 Hz-3 kHz) and, for that mid band, how TONAL it is (energy in the strongest spectral peaks
against the rest), how many distinct pitch classes lead, and how often the leading pitch changes (melodic motion).
A measurement, not a listening: it shows when a melodic layer is present and how busy it is, not what it sounds like.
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


def decode(path):
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         check=True, capture_output=True).stdout
    x = np.frombuffer(raw, dtype=np.float32).astype(np.float64)
    return x / (np.abs(x).max() + 1e-12)


def band(x, low, high):
    if high >= SR / 2:
        sos = signal.butter(4, low, "high", fs=SR, output="sos")
    else:
        sos = signal.butter(4, [low, high], "band", fs=SR, output="sos")
    return signal.sosfilt(sos, x)


def db(v):
    return round(10 * math.log10(max(float(v), 1e-12)), 1)


def main():
    path, bpm, first, out = Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3]), Path(sys.argv[4])
    x = decode(path)
    beat = 60.0 / bpm
    low, highs, mid = band(x, 35, 110), band(x, 8000, SR / 2), band(x, 250, 3000)
    blocks = []
    start, index = first, 0
    size = 4096
    freqs = np.fft.rfftfreq(size, 1 / SR)
    keep = (freqs >= 250) & (freqs <= 3000)
    pitch_of = (np.round(69 + 12 * np.log2(freqs[keep] / 440.0)).astype(int)) % 12
    while start + 16 * beat <= len(x) / SR:
        a, b = int(start * SR), int((start + 16 * beat) * SR)
        hits, between = 0, []
        for k in range(16):
            s = int((start + k * beat) * SR)
            head = (low[s:s + int(0.07 * SR)] ** 2).mean()
            tail = (low[s + int(0.55 * beat * SR):s + int(0.95 * beat * SR)] ** 2).mean()
            between.append(tail)
            hits += head > 4.0 * tail and head > 3e-5
        # the mid band in eighth-note frames: tonal share and the leading pitch class of each eighth
        leaders, tonal = [], []
        for e in range(32):
            s = int((start + e * beat / 2) * SR)
            frame = mid[s:s + size]
            if len(frame) < size:
                break
            spectrum = np.abs(np.fft.rfft(frame * np.hanning(size)))[keep] ** 2
            total = spectrum.sum() + 1e-18
            chroma = np.zeros(12)
            np.add.at(chroma, pitch_of, spectrum)
            leaders.append(int(np.argmax(chroma)))
            tonal.append(float(np.sort(spectrum)[-8:].sum() / total))
        changes = sum(1 for i in range(1, len(leaders)) if leaders[i] != leaders[i - 1])
        counts = np.bincount(leaders, minlength=12)
        main_pitches = [NOTES[i] for i in np.argsort(counts)[::-1] if counts[i] >= 3][:5]
        blocks.append({"block": index + 1, "bars": [index * 4 + 1, index * 4 + 4], "time": "%d:%02d" % divmod(int(start), 60),
                       "kick_16": int(hits), "bass_between_db": db(np.mean(between)), "hats_db": db((highs[a:b] ** 2).mean()),
                       "mid_db": db((mid[a:b] ** 2).mean()), "mid_tonal": round(float(np.mean(tonal)), 2),
                       "pitch_changes_32": changes, "lead_pitches": main_pitches,
                       "sequence": "".join(NOTES[i].ljust(2, "-") for i in leaders[:16])})
        start += 16 * beat
        index += 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"file": path.name, "bpm": bpm, "blocks_of_4_bars": blocks}, indent=1) + "\n", encoding="utf-8")
    print(path.name, "bpm", bpm)
    print("blk bars     time kick bass   hats   mid   tonal chg pitches            first 2 bars in eighths")
    for r in blocks:
        print("%3d %3d-%-3d %5s %2d/16 %6.1f %6.1f %6.1f %5.2f %3d %-18s %s" % (
            r["block"], r["bars"][0], r["bars"][1], r["time"], r["kick_16"], r["bass_between_db"], r["hats_db"], r["mid_db"],
            r["mid_tonal"], r["pitch_changes_32"], ",".join(r["lead_pitches"]), r["sequence"]))


if __name__ == "__main__":
    main()
