"""Where a sampler channel's sample may come from, and how its path is written into an FLP.

See docs/FLP-SAMPLE-SWAP.md. FL stores a sample as a UTF-16LE path (event 196) in one of two forms:
``%FLStudioFactoryData%\\Data\\...`` for files below the FL install, else an absolute Windows path.
``resolve_sample`` accepts a workspace-relative path, an absolute path or the factory form and allows
only files that resolve inside the workspace root or the FL factory-data root; ``wav_info`` reads the
WAV header without numpy (PCM 8..32-bit, IEEE float, WAVE_FORMAT_EXTENSIBLE) and hashes the file.
"""
from __future__ import annotations

import hashlib
import os
import struct
from pathlib import Path, PureWindowsPath

FACTORY_TOKEN = "%FLStudioFactoryData%"
DEFAULT_FACTORY_ROOT = Path(r"C:\Program Files\Image-Line\FL Studio 2026")
FACTORY_ENV = "FL_FACTORY_DATA_ROOT"
WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
MAX_SAMPLE_PATH_CHARS = 259  # a Windows MAX_PATH sample path; FL files hold nothing longer
_FORMAT_PCM, _FORMAT_FLOAT, _FORMAT_EXTENSIBLE = 1, 3, 0xFFFE


class SampleError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def factory_root() -> Path:
    """Directory that ``%FLStudioFactoryData%`` stands for (the folder holding ``Data``)."""
    return Path(os.environ.get(FACTORY_ENV) or DEFAULT_FACTORY_ROOT)


def resolve_sample(value: object, workspace_root: Path | None = None) -> tuple[Path, str]:
    """Return (resolved file, path text to write into the FLP) or raise SampleError.

    The text is the factory form when the file lies below the factory root (what FL itself writes
    for factory samples), else the absolute path with backslashes.
    """
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise SampleError("SAMPLE_INVALID", "sample must be a non-empty path string")
    if not value.lower().endswith(".wav"):
        raise SampleError("SAMPLE_INVALID", "sample must be a .wav path")
    workspace = (Path(workspace_root) if workspace_root else WORKSPACE_ROOT).resolve()
    factory = factory_root()
    if value.upper().startswith(FACTORY_TOKEN.upper() + "\\") or value.upper().startswith(FACTORY_TOKEN.upper() + "/"):
        candidate = factory / PureWindowsPath(value[len(FACTORY_TOKEN) + 1:])
    else:
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = workspace / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise SampleError("SAMPLE_NOT_FOUND", f"sample not found: {value}") from None
    if not resolved.is_file():
        raise SampleError("SAMPLE_NOT_FOUND", f"sample is not a file: {value}")
    in_factory = _inside(resolved, factory)
    if not in_factory and not _inside(resolved, workspace):
        raise SampleError("SAMPLE_OUTSIDE_ALLOWED_ROOTS",
                          "sample resolves outside the workspace root and the FL factory-data root")
    if in_factory:
        text = FACTORY_TOKEN + "\\" + str(resolved.relative_to(factory.resolve())).replace("/", "\\")
    else:
        text = str(resolved).replace("/", "\\")
    if len(text) > MAX_SAMPLE_PATH_CHARS:
        raise SampleError("SAMPLE_INVALID", f"sample path is longer than {MAX_SAMPLE_PATH_CHARS} characters")
    return resolved, text


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.is_relative_to(root.resolve())
    except OSError:
        return False


def wav_info(path: Path) -> dict:
    """Header facts and sha256 of a readable PCM / IEEE-float WAV; SampleError otherwise."""
    data = Path(path).read_bytes()
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise SampleError("SAMPLE_UNREADABLE", "not a RIFF/WAVE file")
    fmt = None
    frames = None
    pos = 12
    while pos + 8 <= len(data):
        chunk, size = data[pos:pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
        body = pos + 8
        if chunk == b"fmt ":
            if size < 16 or body + size > len(data):
                raise SampleError("SAMPLE_UNREADABLE", "truncated fmt chunk")
            fmt = struct.unpack_from("<HHIIHH", data, body)
            if fmt[0] == _FORMAT_EXTENSIBLE:
                if size < 26:
                    raise SampleError("SAMPLE_UNREADABLE", "truncated extensible fmt chunk")
                sub = struct.unpack_from("<H", data, body + 24)[0]
                fmt = (sub,) + fmt[1:]
        elif chunk == b"data":
            if fmt is None:
                raise SampleError("SAMPLE_UNREADABLE", "data chunk before fmt chunk")
            available = len(data) - body
            if size > available:  # truncated file: FL would play only what exists, so refuse
                raise SampleError("SAMPLE_UNREADABLE", "data chunk is longer than the file")
            block = fmt[4]
            if block == 0 or size % block:
                raise SampleError("SAMPLE_UNREADABLE", "data chunk is not a whole number of frames")
            frames = size // block
            break
        pos = body + size + (size & 1)
    if fmt is None or frames is None:
        raise SampleError("SAMPLE_UNREADABLE", "no fmt/data chunk")
    tag, channels, rate, _bps, block, bits = fmt
    if tag == _FORMAT_PCM and bits in (8, 16, 24, 32):
        kind = "pcm"
    elif tag == _FORMAT_FLOAT and bits in (32, 64):
        kind = "float"
    else:
        raise SampleError("SAMPLE_UNREADABLE", f"unsupported WAV format tag {tag} / {bits} bit")
    if channels < 1 or rate < 1 or frames < 1 or block != channels * bits // 8:
        raise SampleError("SAMPLE_UNREADABLE", "inconsistent or empty WAV header")
    return {"format": kind, "channels": channels, "sample_rate": rate, "bits": bits, "frames": frames,
            "sha256": hashlib.sha256(data).hexdigest()}
