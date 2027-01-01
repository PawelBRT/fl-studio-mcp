"""Where a sampler channel's sample may come from, and how its path is written into an FLP.

FL stores a sample as a UTF-16LE path (event 196) in one of two forms:
``%FLStudioFactoryData%\\Data\\...`` for files below the FL install, else an absolute Windows path.
``resolve_sample`` accepts a workspace-relative path, an absolute path or the factory form and allows
only files that resolve inside the workspace root or the FL factory-data root; ``wav_info`` reads the
WAV header without numpy (PCM 8..32-bit, IEEE float, WAVE_FORMAT_EXTENSIBLE) and hashes the file.
"""
from __future__ import annotations

import hashlib
import io
import os
import struct
from pathlib import Path, PureWindowsPath
from xml.etree import ElementTree as ET

FACTORY_TOKEN = "%FLStudioFactoryData%"
DEFAULT_FACTORY_ROOT = Path(r"C:\Program Files\Image-Line\FL Studio 2026")
FACTORY_ENV = "FL_FACTORY_DATA_ROOT"
EXTRA_ROOTS_ENV = "FL_EXTRA_SAMPLE_ROOTS"
WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
MAX_SAMPLE_PATH_CHARS = 259  # a Windows MAX_PATH sample path; FL files hold nothing longer
_OGG_TAGS = frozenset({0x674F, 0x6750, 0x6751, 0x676F, 0x6770, 0x6771})  # Ogg Vorbis modes 1-3, with and without "+"
MAX_OGG_BYTES = 256 * 1024 * 1024
_FORMAT_PCM, _FORMAT_FLOAT, _FORMAT_EXTENSIBLE = 1, 3, 0xFFFE


class SampleError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def factory_root() -> Path:
    """Directory that ``%FLStudioFactoryData%`` stands for (the folder holding ``Data``)."""
    return Path(os.environ.get(FACTORY_ENV) or DEFAULT_FACTORY_ROOT)


def _loopcloud_library_from_options() -> Path | None:
    try:
        appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        root = ET.parse(appdata / "Loopcloud" / "app_options.xml").getroot()
        value = root.attrib.get("libraryLocation", "").strip()
        return Path(value) if value else None
    except (OSError, ValueError, ET.ParseError):  # ParseError is a SyntaxError, not a ValueError
        return None


def extra_sample_roots() -> list[Path]:
    """Configured external sample roots (``FL_EXTRA_SAMPLE_ROOTS`` plus existing Loopcloud and Splice folders).

    A drive root and the user's home folder (or a folder above it) are never accepted: they would open the whole disk.
    """
    home = Path.home().resolve()
    candidates: list[Path] = []
    for raw in os.environ.get(EXTRA_ROOTS_ENV, "").split(os.pathsep):
        if raw.strip():
            candidates.append(Path(raw.strip()))
    lc_lib = os.environ.get("LOOPCLOUD_MCP_LIBRARY", "").strip()
    if lc_lib:
        candidates.append(Path(lc_lib))
    for raw in os.environ.get("LOOPCLOUD_MCP_EXTRA_ROOTS", "").split(";"):
        if raw.strip():
            candidates.append(Path(raw.strip()))
    detected = _loopcloud_library_from_options()
    if detected is not None:
        candidates.append(detected)
    candidates += [Path("C:/Loopcloud"), Path.home() / "Music" / "Loopcloud Exports"]
    from .providers import splice
    candidates += splice.library_roots()
    roots: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved == Path(resolved.anchor) or home.is_relative_to(resolved):
            continue
        if resolved.is_dir() and resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return roots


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
        candidate = factory / PureWindowsPath(value[len(FACTORY_TOKEN) + 1:].lstrip("\\/"))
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
    in_extra = any(_inside(resolved, root) for root in extra_sample_roots())
    if not in_factory and not _inside(resolved, workspace) and not in_extra:
        raise SampleError("SAMPLE_OUTSIDE_ALLOWED_ROOTS",
                          "sample resolves outside the workspace root, FL factory-data root and configured extra sample roots")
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


def ogg_payload(path: Path | str) -> bytes | None:
    """The Ogg Vorbis file inside a WAV (most FL factory samples are packed like this), or None for any other file.
    SampleError when the header says Ogg Vorbis but the file is cut or holds something else. Reads the header first."""
    try:
        with open(path, "rb") as handle:
            return _ogg_from(handle)
    except OSError:
        return None


def _ogg_from(handle) -> bytes | None:
    total = handle.seek(0, 2)
    handle.seek(0)
    head = handle.read(12)
    if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    tag = None
    while len(chunk := handle.read(8)) == 8:
        size, body = struct.unpack_from("<I", chunk, 4)[0], handle.tell()
        if chunk[:4] == b"fmt " and size >= 2 and body + 2 <= total:
            tag = struct.unpack("<H", handle.read(2))[0]
        elif chunk[:4] == b"data":
            if tag not in _OGG_TAGS:
                return None
            if not 4 < size <= MAX_OGG_BYTES or body + size > total:
                raise SampleError("SAMPLE_UNREADABLE", "the Ogg Vorbis data in the WAV is cut, empty or too long")
            payload = handle.read(size)
            if payload[:4] != b"OggS":
                raise SampleError("SAMPLE_UNREADABLE", "the WAV says Ogg Vorbis but holds something else")
            return payload
        handle.seek(body + size + (size & 1))
    if tag in _OGG_TAGS:
        raise SampleError("SAMPLE_UNREADABLE", "the Ogg Vorbis WAV has no data chunk")
    return None


def _ogg_info(payload: bytes, whole: bytes) -> dict:
    import soundfile as sf

    try:
        info = sf.info(io.BytesIO(payload))
    except (sf.LibsndfileError, RuntimeError) as exc:
        raise SampleError("SAMPLE_UNREADABLE", f"the Ogg Vorbis sound inside the WAV cannot be read: {exc}") from None
    if info.frames < 1:
        raise SampleError("SAMPLE_UNREADABLE", "the Ogg Vorbis sound inside the WAV is empty")
    return {"format": "ogg_in_wav", "channels": int(info.channels), "sample_rate": int(info.samplerate), "bits": 16,
            "frames": int(info.frames), "sha256": hashlib.sha256(whole).hexdigest()}


def wav_info(path: Path) -> dict:
    """Header facts and sha256 of a PCM, IEEE-float or Ogg-Vorbis-in-WAV sample; SampleError otherwise."""
    data = Path(path).read_bytes()   # read once: the facts and the digest belong to the same bytes
    payload = _ogg_from(io.BytesIO(data))
    if payload is not None:
        return _ogg_info(payload, data)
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
