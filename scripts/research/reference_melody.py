"""How is the melody of a reference track built and distributed? Tempo, key, form, and the leading line per 16th.

Usage: python scripts/research/reference_melody.py <out_dir> <audio file> [<audio file> ...]
Each file is decoded in memory with ffmpeg (mono, 22050 Hz); only numbers are written (<out_dir>/<slug>.json).
Per 8-bar block: level, low end (is the kick/bass in?), top end, and how melodic the 250-2500 Hz band is (tonal
share, number of distinct leading pitches, how often the leading pitch changes). From the most melodic blocks:
scale degrees used (relative to the estimated tonic), range, note lengths, steps vs leaps, repetition period.
A measurement, not a listening and not a transcription: in a full mix the "leading pitch" of a 16th is the
strongest partial in the band, which may be a chord tone or a pad. Trends over many bars are meaningful; single
notes are not. Nothing here reproduces a melody.
"""
import json
import math
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
from scipy import signal

SR = 22050
NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
DEGREE = ["1", "b2", "2", "b3", "3", "4", "#4", "5", "b6", "6", "b7", "7"]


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


def tempo_and_phase(x):
    hop = 256
    low = band(x, 30, 120)
    frames = len(low) // hop
    env = np.sqrt((low[: frames * hop].reshape(frames, hop) ** 2).mean(axis=1))
    onset = np.maximum(np.diff(env, prepend=env[0]), 0)
    rate = SR / hop
    best = (0, 0, 0)
    for bpm in np.arange(118.0, 146.0, 0.02):
        period = 60.0 / bpm * rate
        steps = int(len(onset) / period) - 1
        for phase in np.linspace(0, period, 16, endpoint=False):
            score = onset[(phase + np.arange(steps) * period).astype(int)].sum()
            if score > best[0]:
                best = (score, bpm, phase / rate)
    return round(float(best[1]), 1), float(best[2])


def key_of(x):
    part = band(x, 55, 2000)[: SR * 300]
    spectrum = np.abs(np.fft.rfft(part)) ** 2
    freqs = np.fft.rfftfreq(len(part), 1 / SR)
    valid = (freqs > 55) & (freqs < 2000)
    chroma = np.zeros(12)
    np.add.at(chroma, np.round(69 + 12 * np.log2(freqs[valid] / 440.0)).astype(int) % 12, spectrum[valid])
    chroma /= chroma.sum()
    scores = sorted(((float(np.corrcoef(np.roll(profile, t), chroma)[0, 1]), t, mode)
                     for t in range(12) for mode, profile in (("minor", MINOR), ("major", MAJOR))), reverse=True)
    return scores[0][1], scores[0][2], round(scores[0][0], 2), "%s %s" % (NOTES[scores[1][1]], scores[1][2])


def db(v):
    return round(10 * math.log10(max(float(v), 1e-12)), 1)


def analyse(path):
    x = decode(path)
    bpm, phase = tempo_and_phase(x)
    tonic, mode, confidence, second = key_of(x)
    beat = 60.0 / bpm
    sixteenth = beat / 4
    low, top, mid = band(x, 30, 100), band(x, 6000, SR / 2), band(x, 250, 2500)
    size = 2048
    freqs = np.fft.rfftfreq(size, 1 / SR)
    keep = (freqs >= 250) & (freqs <= 2500)
    midi_of = 69 + 12 * np.log2(freqs[keep] / 440.0)
    count = int((len(x) / SR - phase) / sixteenth) - 2
    pitch = np.zeros(count, dtype=int)
    tonal = np.zeros(count)
    for i in range(count):
        s = int((phase + i * sixteenth) * SR)
        frame = mid[s:s + size]
        if len(frame) < size:
            pitch[i], tonal[i] = pitch[i - 1], 0
            continue
        spectrum = np.abs(np.fft.rfft(frame * np.hanning(size)))[keep] ** 2
        pitch[i] = int(round(midi_of[int(np.argmax(spectrum))]))
        tonal[i] = np.sort(spectrum)[-6:].sum() / (spectrum.sum() + 1e-18)
    blocks = []
    per_block = 128                                         # 8 bars of sixteenths
    for b in range(count // per_block):
        a_s, b_s = int((phase + b * per_block * sixteenth) * SR), int((phase + (b + 1) * per_block * sixteenth) * SR)
        seq = pitch[b * per_block:(b + 1) * per_block]
        changes = int((np.diff(seq) != 0).sum())
        blocks.append({"block": b + 1, "time": "%d:%02d" % divmod(int(phase + b * per_block * sixteenth), 60),
                       "rms_db": db((x[a_s:b_s] ** 2).mean()), "low_db": db((low[a_s:b_s] ** 2).mean()),
                       "top_db": db((top[a_s:b_s] ** 2).mean()), "mid_db": db((mid[a_s:b_s] ** 2).mean()),
                       "tonal": round(float(tonal[b * per_block:(b + 1) * per_block].mean()), 2),
                       "pitches": int(len(set(seq.tolist()))), "changes": changes})
    low_levels = np.array([blk["low_db"] for blk in blocks])
    full = float(np.percentile(low_levels, 75))
    for blk in blocks:
        blk["low_out"] = bool(blk["low_db"] < full - 8)      # kick and bass are away: a break or the intro/outro edge
    # the melodic material: blocks with the highest tonal share times mid level
    score = np.array([blk["tonal"] * 10 ** (blk["mid_db"] / 20) for blk in blocks])
    chosen = [int(i) for i in np.argsort(score)[::-1][:max(4, len(blocks) // 5)]]
    notes = np.concatenate([pitch[i * per_block:(i + 1) * per_block] for i in sorted(chosen)])
    runs, start = [], 0
    for i in range(1, len(notes) + 1):
        if i == len(notes) or notes[i] != notes[start]:
            runs.append((int(notes[start]), i - start))
            start = i
    lengths = np.array([r[1] for r in runs])
    moves = np.abs(np.diff([r[0] for r in runs]))
    degrees = np.zeros(12)
    for value, length in runs:
        degrees[(value - tonic) % 12] += length
    degrees /= degrees.sum()
    periods = {}
    for bars in (1, 2, 4, 8):
        lag = bars * 16
        same = [float((pitch[i * per_block:(i + 1) * per_block - lag] % 12 == pitch[i * per_block + lag:(i + 1) * per_block] % 12).mean())
                for i in chosen if lag < per_block]
        if same:
            periods["%d_bar" % bars] = round(float(np.mean(same)), 2)
    order = np.argsort(degrees)[::-1]
    return {
        "file": path.name, "seconds": round(len(x) / SR, 1), "bpm": bpm,
        "key": "%s %s" % (NOTES[tonic], mode), "key_correlation": confidence, "second_key": second,
        "blocks_of_8_bars": blocks, "melodic_blocks": sorted(i + 1 for i in chosen),
        "melody": {
            "degrees": {DEGREE[i]: round(float(degrees[i]), 2) for i in order[:7]},
            "range_semitones": int(np.percentile(notes, 95) - np.percentile(notes, 5)),
            "median_note_16ths": float(np.median(lengths)), "share_of_time_in_notes_of_4_16ths_or_longer":
                round(float(lengths[lengths >= 4].sum() / lengths.sum()), 2),
            "longest_note_16ths": int(lengths.max()),
            "moves": {"step_1_2": round(float(((moves >= 1) & (moves <= 2)).mean()), 2),
                      "leap_3_4": round(float(((moves >= 3) & (moves <= 4)).mean()), 2),
                      "leap_5_7": round(float(((moves >= 5) & (moves <= 7)).mean()), 2),
                      "octave_or_more": round(float((moves >= 8).mean()), 2)},
            "same_pitch_class_after": periods,
        },
    }


def timeline(result):
    """One character per 8-bar block: lower case = kick/bass away; m/M = melodic, - = not."""
    scores = [blk["tonal"] * 10 ** (blk["mid_db"] / 20) for blk in result["blocks_of_8_bars"]]
    high, mid = np.percentile(scores, 75), np.percentile(scores, 45)
    out = []
    for blk, score in zip(result["blocks_of_8_bars"], scores):
        mark = "M" if score >= high else "m" if score >= mid else "-"
        out.append(("(%s)" % mark) if blk["low_out"] else " %s " % mark)
    return "".join(out)


def main():
    out_dir = Path(sys.argv[1])
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in sys.argv[2:]:
        path = Path(name)
        result = analyse(path)
        result["timeline"] = timeline(result)
        slug = re.sub(r"[^a-z0-9]+", "-", path.stem.lower()).strip("-")[:70]
        (out_dir / f"{slug}-melody.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
        m = result["melody"]
        print(result["file"])
        print("  %s BPM | %s (r=%.2f; next: %s) | %d:%02d | %d blocks of 8 bars" % (
            result["bpm"], result["key"], result["key_correlation"], result["second_key"],
            *divmod(int(result["seconds"]), 60), len(result["blocks_of_8_bars"])))
        print("  form  " + result["timeline"])
        print("  degrees %s | range %d st | median note %.0f/16, long notes %d%% of time, longest %d/16" % (
            " ".join("%s:%d%%" % (k, round(v * 100)) for k, v in m["degrees"].items()), m["range_semitones"],
            m["median_note_16ths"], round(m["share_of_time_in_notes_of_4_16ths_or_longer"] * 100), m["longest_note_16ths"]))
        print("  moves %s | repeats %s" % (m["moves"], m["same_pitch_class_after"]))


if __name__ == "__main__":
    main()
