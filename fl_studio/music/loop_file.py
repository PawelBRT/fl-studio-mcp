"""A loop out of a rendered track: exactly the planned bars, with the sound that rings on after them laid over the beginning."""
from __future__ import annotations

from pathlib import Path


def make(wav: Path, target: Path, bpm: float, bars: int, beats_per_bar: float = 4.0) -> dict:
    """Write ``target`` (never over a file) and describe it. ``wav`` stays as it is."""
    import numpy as np
    import soundfile as sf
    audio, rate = sf.read(str(wav), dtype="float64", always_2d=True)
    frames = round(bars * beats_per_bar * 60 / bpm * rate)
    if len(audio) < frames:
        raise ValueError(f"the render has {len(audio)} frames, {bars} bars need {frames}")
    loop, tail = audio[:frames].copy(), audio[frames:]
    for start in range(0, len(tail), frames):          # a tail longer than the loop goes round again
        part = tail[start:start + frames]
        loop[:len(part)] += part
    with target.open("xb") as file:
        sf.write(file, loop, rate, format="WAV", subtype="FLOAT")
    peak = float(np.abs(loop).max())
    return {"seconds": round(frames / rate, 3), "frames": frames, "sample_rate": rate, "tail_seconds": round(len(tail) / rate, 3), "peak": round(peak, 3),
            **({"warning": "The peak is above 0 dBFS (kept, 32-bit float): turn the file down before a 16 or 24 bit export."} if peak > 1 else {})}
