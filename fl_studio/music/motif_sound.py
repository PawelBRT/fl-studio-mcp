"""A plain built-in sound for hearing notes without FL Studio: soft detuned saws, a bass, a kick and a hat. A sketch, not the sound of the track."""
from __future__ import annotations

import numpy as np

RATE = 44100


def _tone(key: int, seconds: float, detune: tuple[float, ...], bright: float, fade: float, release: float) -> np.ndarray:
    """Harmonics that die away the faster the higher they are, like a closing filter."""
    t = np.arange(round((seconds + release) * RATE)) / RATE
    out = np.zeros(len(t))
    base = 440 * 2 ** ((key - 69) / 12)
    for voice, cents in enumerate(detune):
        pitch = base * 2 ** (cents / 1200)
        for harmonic in range(1, min(28, int(9000 / pitch)) + 1):
            level = np.exp(-harmonic / bright) / harmonic * (0.35 + 0.65 * np.exp(-t * fade * harmonic ** 0.7))
            out += level * np.sin(2 * np.pi * pitch * harmonic * t + voice * 1.7 + harmonic * 0.6)
    attack = max(1, round(0.006 * RATE))
    out[:attack] *= np.linspace(0, 1, attack)
    tail = min(len(t), round(release * RATE))
    out[-tail:] *= np.linspace(1, 0, tail) ** 2
    return out / len(detune)


def _put(target: np.ndarray, at: float, sound: np.ndarray, level: float) -> None:
    start = round(at * RATE)
    end = min(len(target), start + len(sound))
    if end > start:
        target[start:end] += sound[:end - start] * level


def play(notes: list[dict], bass: list[dict], beats: float, bpm: float, drums: bool = True) -> np.ndarray:
    """Stereo audio of the phrase with a short tail."""
    beat = 60 / bpm
    size = round((beats * beat + 1.6) * RATE)
    lead, low, kicks, hats = (np.zeros(size) for _ in range(4))
    cache: dict[tuple, np.ndarray] = {}
    for rows, target, options in ((notes, lead, ((-9.0, 0.0, 8.0), 14.0, 1.8, 0.16)), (bass, low, ((0.0, 5.0), 5.0, 5.0, 0.05))):
        for note in rows:
            key = (note["key"], round(note["length_beats"], 3), options)
            if key not in cache:
                cache[key] = _tone(note["key"], note["length_beats"] * beat, *options)
            _put(target, note["start_beats"] * beat, cache[key], (note["velocity"] / 127) ** 1.3)
    if drums:
        t = np.arange(round(0.28 * RATE)) / RATE
        kick = np.sin(2 * np.pi * (48 * t + 5.2 * (1 - np.exp(-t * 32)))) * np.exp(-t * 13)
        t = np.arange(round(0.05 * RATE)) / RATE
        noise = np.diff(np.random.default_rng(1).standard_normal(len(t) + 1)) * np.exp(-t * 90)
        for at in range(int(np.ceil(beats))):
            _put(kicks, at * beat, kick, 1.0)
            _put(hats, (at + 0.5) * beat, noise, 1.0)
        step = np.arange(size) / RATE / beat % 1
        duck = np.where(np.arange(size) < beats * beat * RATE, 0.45 + 0.55 * np.clip(step / 0.45, 0, 1), 1.0)
        low *= duck
        lead *= 0.6 + 0.4 * duck
    room = np.random.default_rng(2).standard_normal((round(1.1 * RATE), 2)) * np.exp(-np.arange(round(1.1 * RATE)) / RATE * 5.5)[:, None]
    room = np.stack([np.convolve(room[:, side], np.ones(6) / 6, "same") for side in (0, 1)], axis=1)
    length = size + len(room)
    spectrum = np.fft.rfft(lead, length)
    wet = np.stack([np.fft.irfft(spectrum * np.fft.rfft(room[:, side], length), length)[:size] for side in (0, 1)], axis=1)
    out = np.stack([lead, lead], axis=1) * 0.5 + wet * 0.011
    for turn, side in ((1, 0), (2, 1), (3, 0)):               # an echo on every third half of a beat, left and right in turn
        shift = round(0.75 * beat * turn * RATE)
        if shift < size:
            out[shift:, side] += lead[:-shift] * 0.5 * 0.34 ** turn
    out += (low * 0.55 + kicks * 0.62 + hats * 0.05)[:, None]
    peak = float(np.abs(out).max(initial=0.0))
    return out if peak < 1e-9 else np.tanh(out / peak * 1.25) / np.tanh(1.25) * 0.8
