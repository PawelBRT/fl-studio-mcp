"""How well does a loop fit a track? Length in bars, pitch content, and the best transposition into a scale.

Usage: python scripts/research/loop_fit.py <tonic> <scale> <file> [<file> ...]
  tonic: note name (G);  scale: phrygian_dominant | phrygian | minor | harmonic_minor
The BPM is read from the file name (first number between 60 and 200). Files are decoded in memory with ffmpeg.
For every transposition from -6 to +6 semitones the share of the loop's pitched energy (70-2500 Hz) that lands on
notes of the scale is computed; the table shows the best one and the one that puts the loop's strongest note on the
tonic. A measurement, not a listening: slides, detuned layers and noise blur the pitch-class picture.
"""
import math
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

SR = 44100
NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
SCALES = {"phrygian_dominant": (0, 1, 4, 5, 7, 8, 10), "phrygian": (0, 1, 3, 5, 7, 8, 10),
          "minor": (0, 2, 3, 5, 7, 8, 10), "harmonic_minor": (0, 2, 3, 5, 7, 8, 11)}


def measure(path):
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         check=True, capture_output=True).stdout
    x = np.frombuffer(raw, dtype=np.float32).astype(np.float64)
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    freqs = np.fft.rfftfreq(len(x), 1 / SR)
    pitched = (freqs > 70) & (freqs < 2500)
    classes = np.round(69 + 12 * np.log2(freqs[pitched] / 440.0)).astype(int) % 12
    energy = np.zeros(12)
    np.add.at(energy, classes, spectrum[pitched])
    energy /= energy.sum()
    total = spectrum[freqs > 20].sum()
    return {"seconds": len(x) / SR, "energy": energy, "low": spectrum[(freqs > 20) & (freqs < 150)].sum() / total,
            "high": spectrum[freqs > 4000].sum() / total,
            "rms_db": 20 * math.log10(np.sqrt((x ** 2).mean()) + 1e-12)}


def main():
    tonic, scale = NOTES.index(sys.argv[1]), SCALES[sys.argv[2]]
    allowed = {(tonic + step) % 12 for step in scale}
    for name in sys.argv[3:]:
        path = Path(name)
        numbers = [int(n) for n in re.findall(r"(?<!\d)(\d{2,3})(?!\d)", path.stem) if 60 <= int(n) <= 200]
        bpm = numbers[0] if numbers else None
        m = measure(path)
        energy = m["energy"]
        order = np.argsort(energy)[::-1]
        fits = []
        for shift in range(-6, 7):
            inside = sum(energy[pc] for pc in range(12) if (pc + shift) % 12 in allowed)
            fits.append((inside, -abs(shift), shift))
        best = max(fits)
        to_tonic = (tonic - int(order[0]) + 6) % 12 - 6
        tonic_fit = next(f for f in fits if f[2] == to_tonic)
        bars = m["seconds"] / (240.0 / bpm) if bpm else None
        print(path.name)
        print("   bpm %s | %.2f s | bars %s | rms %.1f dB | below 150 Hz %d %% | above 4 kHz %d %%" % (
            bpm, m["seconds"], "%.2f" % bars if bars else "?", m["rms_db"], round(100 * m["low"]), round(100 * m["high"])))
        print("   notes:", ", ".join("%s %d%%" % (NOTES[i], round(100 * energy[i])) for i in order[:6]))
        print("   strongest note to tonic: %+d st -> %d%% in scale | best: %+d st -> %d%% in scale" % (
            to_tonic, round(100 * tonic_fit[0]), best[2], round(100 * best[0])))


if __name__ == "__main__":
    main()
