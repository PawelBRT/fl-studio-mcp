"""The ``.SerumPreset`` files of Serum 2 on this disk: search by name, author, tags and description, and the state FL loads for one.

The files are only read. A file starts with ``XferJson``, a length and a JSON text; then the sizes and a Zstandard frame with one CBOR map.
Serum saves the same entries in a project in two such containers: one for the sound, one for its window (``WINDOW``; ``BOTH`` stand in
the two). ``state`` sorts them so. The demo of Serum 2 takes no state from a project: there the sound stays Serum's default.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import loopcloud_sounds, zstd_read
from .bridge import host_config

SOURCE = "serum2"
PLUGIN = "Serum 2"
FX_PLUGIN = "Serum 2 FX"
OWN_NAME = "Serum2"
FX_OWN_NAME = "Serum2FX"
SUPPORTED_PRODUCTS: dict[str, tuple[str, str]] = {
    OWN_NAME: ("generator", PLUGIN),
    FX_OWN_NAME: ("effect", FX_PLUGIN),
}
EXTRA_PRESET_ROOTS_ENV = "FL_EXTRA_PRESET_ROOTS"
MAGIC = b"XferJson\0"
MAX_HEAD = 64 * 1024
MAX_FILES = 20000
NOT_ON_DISK = 0x400000 | 0x1000         # a cloud drive would have to download the file first
MAX_FILE = 32 * 1024 * 1024
MAX_CONTENT = 64 * 1024 * 1024
MAX_DEPTH = 64
BOTH = re.compile(r"(ArpClip|MidiClip|FXRack|LFO|VoicePanel)\d+")
WINDOW = {"ClipPlayer", "Filter", "GranularOsc", "MultiSampleOsc", "Osc", "SerumGUI", "SpectralOsc", "WTOsc", "arpBankDisplayName", "clipBankDisplayName"}
ABOUT = ("product", "productVersion", "url", "vendor", "version")
HOW_TO_USE = "loads like any preset: plugin.add, instruments of fl_edit_project, sounds of flp starter_template; needs Serum 2 (VST3) installed and activated: its demo stays on the default sound"
FX_HOW_TO_USE = "loads like any effect preset: plugin.add (mixer track), mixer_fx_slots of fl_edit_project; needs Serum 2 FX (VST3) installed and activated"
OWN = Path(__file__).resolve().parents[1] / "projects" / "serum-presets"      # made here; listed as serum2/My presets/<name>
OWN_PREFIX = "My presets"
_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


def folders(environ: Mapping[str, str] | None = None) -> list[Path]:
    env = os.environ if environ is None else environ
    found = [Path(env["USERPROFILE"]) / "Documents"] if env.get("USERPROFILE") else []
    documents = host_config.windows_known_documents_dir() if environ is None else None
    if documents is not None and documents not in found:
        found.append(documents)
    return [path / "Xfer" / "Serum 2 Presets" / "Presets" for path in found]


def extra_folders(environ: Mapping[str, str] | None = None) -> list[Path]:
    """Additional roots that may hold ``.SerumPreset`` files: only what ``FL_EXTRA_PRESET_ROOTS`` names, because every search walks them."""
    env = os.environ if environ is None else environ
    candidates: list[Path] = []
    for raw in env.get(EXTRA_PRESET_ROOTS_ENV, "").split(os.pathsep):
        if raw.strip():
            candidates.append(Path(raw.strip()))
    if environ is None:
        documents = host_config.windows_known_documents_dir()
        candidates += [folder / "Splice" / "presets" for folder in (Path.home() / "Documents", documents) if folder]       # where the Splice app puts presets
    home = Path.home().resolve()
    primary = set()
    for path in folders(environ):
        try:
            primary.add(path.resolve())
        except (OSError, RuntimeError):
            continue
    out: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved == Path(resolved.anchor) or home.is_relative_to(resolved):
            continue
        if resolved.is_dir() and resolved not in primary and resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


def _extra_namespace(folder: Path) -> str:
    label = folder.name.strip() or "extra"
    lower = label.casefold()
    if folder.parent.name.casefold() == "splice":
        return "Splice"
    if "loopcloud" in lower or "loopmasters" in lower:
        return "Loopcloud"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_") or "extra"
    return f"External/{safe}"


def sounds(environ: Mapping[str, str] | None = None) -> dict[str, Path]:
    """{path below the preset folder without suffix: file}, by name (including Loopcloud/extra preset roots)."""
    out: dict[str, Path] = {}
    for folder in folders(environ):
        try:
            top = folder.resolve()
            files = sorted(folder.rglob("*.SerumPreset")) if folder.is_dir() else []
        except (OSError, RuntimeError):
            continue
        for path in files[:MAX_FILES]:
            try:
                if path.is_file() and path.resolve().is_relative_to(top):
                    out.setdefault(path.relative_to(folder).with_suffix("").as_posix(), path)
            except (OSError, RuntimeError):
                continue
    remaining = max(0, MAX_FILES - len(out))
    for folder in extra_folders(environ):
        if remaining <= 0:
            break
        try:
            top = folder.resolve()
            files = sorted(folder.rglob("*.SerumPreset")) if folder.is_dir() else []
        except (OSError, RuntimeError):
            continue
        prefix = _extra_namespace(folder)
        for path in files[:remaining]:
            try:
                if path.is_file() and path.resolve().is_relative_to(top):
                    rel = path.relative_to(folder).with_suffix("").as_posix()
                    key = f"{prefix}/{rel}"
                    if key not in out:
                        out[key] = path
                        remaining -= 1
            except (OSError, RuntimeError):
                continue
    if environ is None and OWN.is_dir():
        for path in sorted(OWN.glob("*.SerumPreset")):
            if path.is_file() and path.resolve().is_relative_to(OWN.resolve()):
                out.setdefault(f"{OWN_PREFIX}/{path.stem}", path)
    return dict(sorted(out.items(), key=lambda item: item[0].casefold()))


def roots(*, only: str | None = None) -> list[dict[str, Any]]:
    found = sounds() if only in (None, SOURCE) else {}
    return [{"source": SOURCE, "path": None, "sounds": found}] if found else []


def _text(value: Any, limit: int) -> str | None:
    text = " ".join("".join(c if c.isprintable() else " " for c in value).split())[:limit] if isinstance(value, str) else ""
    return text or None


def _read_header_from_bytes(data: bytes) -> dict[str, Any] | None:
    try:
        if len(data) < len(MAGIC) + 8:
            return None
        length = struct.unpack_from("<Q", data, len(MAGIC))[0]
        if data[:len(MAGIC)] != MAGIC or length > MAX_HEAD or len(MAGIC) + 8 + length > len(data):
            return None
        head = json.loads(data[len(MAGIC) + 8:len(MAGIC) + 8 + length].decode("utf-8"))
    except (ValueError, RecursionError, struct.error):
        return None
    if not isinstance(head, dict) or head.get("fileType") != "SerumPreset":
        return None
    tags = head.get("tags") if isinstance(head.get("tags"), list) else []
    product = head.get("product") if isinstance(head.get("product"), str) else OWN_NAME
    kind, plugin = SUPPORTED_PRODUCTS.get(product, ("generator", PLUGIN))
    return {
        "author": _text(head.get("presetAuthor"), 80),
        "description": _text(head.get("presetDescription"), 200),
        "tags": [text for tag in tags[:32] if (text := _text(tag, 40))],
        "product": product,
        "kind": kind,
        "plugin": plugin,
    }


def _read_header(path: Path) -> dict[str, Any] | None:
    try:
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        if key in _CACHE:
            return _CACHE[key]
        if getattr(stat, "st_file_attributes", 0) & NOT_ON_DISK:
            return {"on_this_disk": False}
        with path.open("rb") as handle:
            start = handle.read(len(MAGIC) + 8)
            if len(start) < len(MAGIC) + 8:
                return None
            length = struct.unpack("<Q", start[len(MAGIC):])[0]
            if start[:len(MAGIC)] != MAGIC or length > MAX_HEAD:
                return None
            raw_head = handle.read(length)
    except (OSError, ValueError, struct.error):
        return None
    info = _read_header_from_bytes(start + raw_head)
    if info is None:
        return None
    _CACHE[key] = info
    return info


def preset_info(path: Path) -> dict[str, Any]:
    """Full header summary including ``product``, ``kind`` (generator|effect) and ``plugin``."""
    info = _read_header(path)
    if info is None:
        return {"author": None, "description": None, "tags": [], "product": OWN_NAME, "kind": "generator", "plugin": PLUGIN}
    if info.get("on_this_disk") is False:
        return {"author": None, "description": None, "tags": [], "product": OWN_NAME, "kind": "generator", "plugin": PLUGIN, "on_this_disk": False}
    return dict(info)


# Heard in a render: an acid bass with a clip sounded through the whole song on a channel without one note.
PLAYS = "holds a clip of its own that can sound while FL plays, even without notes; for a written part take another preset"


def details(path: Path) -> dict[str, Any]:
    """{author, description, tags}; empty values when the file is not here, broken or of another form."""
    empty: dict[str, Any] = {"author": None, "description": None, "tags": []}
    info = _read_header(path)
    if info is None:
        return empty
    if info.get("on_this_disk") is False:
        return {**empty, "on_this_disk": False}
    return {"author": info["author"], "description": info["description"], "tags": list(info["tags"]), **({"plays_by_itself": PLAYS} if "Clip" in info["tags"] else {})}


def metadata(*, plugin: str = PLUGIN) -> dict[str, Any]:
    return {"plugin": plugin, "vendor": "Xfer Records", "format": "serum_preset", "has_plugin_state": True, "wrapper_bytes": 0, "state_bytes": 0}


def matches(name: str, path: Path, query: str) -> bool:
    """Every word of the query stands in the name, folder, plugin, author, tags or description."""
    about = preset_info(path)
    text = " ".join([SOURCE, name, about["plugin"], about["author"] or "", about["description"] or "", *about["tags"]]).casefold()
    return all(word in text for word in query.casefold().split())


def _end(data: bytes, at: int, depth: int = 0) -> int:
    """Where the CBOR item at ``at`` ends."""
    head = data[at]
    kind, short, at = head >> 5, head & 31, at + 1
    if depth > MAX_DEPTH or 27 < short < 31:
        raise ValueError("a CBOR item of an unknown form")
    if short == 31:
        if kind not in (2, 3, 4, 5):
            raise ValueError("a CBOR item of an unknown form")
        while data[at] != 0xFF:
            at = _end(data, at, depth + 1)
        return at + 1
    number = short
    if short > 23:
        wide = 1 << (short - 24)
        number, at = int.from_bytes(data[at:at + wide], "big"), at + wide
    if kind in (2, 3):
        at += number
    elif kind in (4, 5):
        for _ in range(number * (kind - 3)):
            at = _end(data, at, depth + 1)
    elif kind == 6:
        at = _end(data, at, depth + 1)
    if at > len(data):
        raise ValueError("a CBOR item that is cut off")
    return at


class CborFloat16(float):
    """IEEE 754 half-precision float preserving CBOR major 7 / additional info 25."""


class CborFloat32(float):
    """IEEE 754 single-precision float preserving CBOR major 7 / additional info 26."""


@dataclass(frozen=True)
class CborTag:
    """CBOR semantic tag (major type 6) preserving the exact tag number and payload."""
    tag: int
    value: Any


@dataclass(frozen=True)
class CborSimple:
    """CBOR simple value (major type 7, other than bool/null/undefined)."""
    code: int


def _head(kind: int, number: int) -> bytes:
    if number < 24:
        return bytes([kind << 5 | number])
    if number < 256:
        return bytes([kind << 5 | 24, number])
    if number < 65536:
        return bytes([kind << 5 | 25]) + number.to_bytes(2, "big")
    if number < (1 << 32):
        return bytes([kind << 5 | 26]) + number.to_bytes(4, "big")
    if number < (1 << 64):
        return bytes([kind << 5 | 27]) + number.to_bytes(8, "big")
    raise ValueError("CBOR integer exceeds 64-bit unsigned range")


def _require_finite(value: float) -> float:
    fval = float(value)
    if not math.isfinite(fval):
        raise ValueError("non-finite float is not permitted in CBOR preset data")
    return fval


def cbor_encode(value: Any) -> bytes:
    """Encode a Python value into RFC 8949 CBOR bytes, preserving float widths and tags."""
    if value is None:
        return b"\xf6"
    if isinstance(value, bool):
        return b"\xf5" if value else b"\xf4"
    if isinstance(value, CborSimple):
        if not isinstance(value.code, int) or isinstance(value.code, bool) or not (0 <= value.code <= 255):
            raise ValueError("CBOR simple value code must be an integer in 0..255")
        if 24 <= value.code <= 31:
            raise ValueError(f"reserved CBOR simple value code: {value.code}")
        return _head(7, value.code)
    if isinstance(value, CborTag):
        if not isinstance(value.tag, int) or isinstance(value.tag, bool) or value.tag < 0:
            raise ValueError("CBOR tag must be a non-negative integer")
        return _head(6, value.tag) + cbor_encode(value.value)
    if isinstance(value, CborFloat16):
        fval = _require_finite(value)
        return b"\xf9" + struct.pack(">e", fval)
    if isinstance(value, CborFloat32):
        fval = _require_finite(value)
        return b"\xfa" + struct.pack(">f", fval)
    if isinstance(value, int):
        if value >= 0:
            return _head(0, value)
        return _head(1, -1 - value)
    if isinstance(value, float):
        fval = _require_finite(value)
        return b"\xfb" + struct.pack(">d", fval)
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return _head(2, len(raw)) + raw
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return _head(3, len(raw)) + raw
    if isinstance(value, (list, tuple)):
        return _head(4, len(value)) + b"".join(cbor_encode(elem) for elem in value)
    if isinstance(value, Mapping):
        parts = [cbor_encode(k) + cbor_encode(v) for k, v in value.items()]
        return _head(5, len(parts)) + b"".join(parts)
    raise TypeError(f"unsupported CBOR value type: {type(value).__name__}")


def _cbor_decode_at(data: bytes, at: int, depth: int = 0) -> tuple[Any, int]:
    if depth > MAX_DEPTH:
        raise ValueError("CBOR nesting exceeds MAX_DEPTH")
    if at >= len(data):
        raise ValueError("truncated CBOR item")
    head = data[at]
    kind, short, at = head >> 5, head & 31, at + 1
    if kind == 7:
        if short == 20:
            return False, at
        if short == 21:
            return True, at
        if short in (22, 23):
            return None, at
        if short == 24:
            if at >= len(data):
                raise ValueError("truncated CBOR simple value")
            return CborSimple(data[at]), at + 1
        if short == 25:
            if at + 2 > len(data):
                raise ValueError("truncated CBOR float16")
            return CborFloat16(struct.unpack_from(">e", data, at)[0]), at + 2
        if short == 26:
            if at + 4 > len(data):
                raise ValueError("truncated CBOR float32")
            return CborFloat32(struct.unpack_from(">f", data, at)[0]), at + 4
        if short == 27:
            if at + 8 > len(data):
                raise ValueError("truncated CBOR float64")
            return struct.unpack_from(">d", data, at)[0], at + 8
        if short < 20:
            return CborSimple(short), at
        raise ValueError(f"unsupported CBOR simple/float value: {short}")
    if short == 31:
        if kind == 2:
            chunks: list[bytes] = []
            while at < len(data) and data[at] != 0xFF:
                part, at = _cbor_decode_at(data, at, depth + 1)
                if not isinstance(part, bytes):
                    raise ValueError("non-bytes chunk in indefinite CBOR byte string")
                chunks.append(part)
            if at >= len(data):
                raise ValueError("unterminated indefinite CBOR byte string")
            return b"".join(chunks), at + 1
        if kind == 3:
            text_chunks: list[str] = []
            while at < len(data) and data[at] != 0xFF:
                part, at = _cbor_decode_at(data, at, depth + 1)
                if not isinstance(part, str):
                    raise ValueError("non-str chunk in indefinite CBOR text string")
                text_chunks.append(part)
            if at >= len(data):
                raise ValueError("unterminated indefinite CBOR text string")
            return "".join(text_chunks), at + 1
        if kind == 4:
            items: list[Any] = []
            while at < len(data) and data[at] != 0xFF:
                val, at = _cbor_decode_at(data, at, depth + 1)
                items.append(val)
            if at >= len(data):
                raise ValueError("unterminated indefinite CBOR array")
            return items, at + 1
        if kind == 5:
            mapping: dict[Any, Any] = {}
            while at < len(data) and data[at] != 0xFF:
                key, at = _cbor_decode_at(data, at, depth + 1)
                val, at = _cbor_decode_at(data, at, depth + 1)
                mapping[key] = val
            if at >= len(data):
                raise ValueError("unterminated indefinite CBOR map")
            return mapping, at + 1
        raise ValueError("invalid indefinite-length CBOR item")
    if short > 27:
        raise ValueError(f"reserved CBOR additional info: {short}")
    if short < 24:
        number = short
    else:
        wide = 1 << (short - 24)
        if at + wide > len(data):
            raise ValueError("truncated CBOR integer")
        number = int.from_bytes(data[at:at + wide], "big")
        at += wide
    if kind == 0:
        return number, at
    if kind == 1:
        return -1 - number, at
    if kind == 2:
        if at + number > len(data):
            raise ValueError("truncated CBOR byte string")
        return data[at:at + number], at + number
    if kind == 3:
        if at + number > len(data):
            raise ValueError("truncated CBOR text string")
        return data[at:at + number].decode("utf-8"), at + number
    if kind == 4:
        arr: list[Any] = []
        for _ in range(number):
            val, at = _cbor_decode_at(data, at, depth + 1)
            arr.append(val)
        return arr, at
    if kind == 5:
        obj: dict[Any, Any] = {}
        for _ in range(number):
            key, at = _cbor_decode_at(data, at, depth + 1)
            val, at = _cbor_decode_at(data, at, depth + 1)
            obj[key] = val
        return obj, at
    if kind == 6:
        val, at = _cbor_decode_at(data, at, depth + 1)
        return CborTag(number, val), at
    raise ValueError(f"unknown CBOR major type: {kind}")


def cbor_decode(data: bytes) -> Any:
    """Decode exactly one RFC 8949 CBOR value from ``data``, preserving float widths and tags."""
    if not data:
        raise ValueError("empty CBOR buffer")
    value, at = _cbor_decode_at(data, 0)
    if at != len(data):
        raise ValueError("trailing bytes after CBOR value")
    return value


def _item(value: Any) -> bytes:
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return _head(3, len(raw)) + raw
    if isinstance(value, bool):
        return b"\xf5" if value else b"\xf4"
    return b"\xfb" + struct.pack(">d", float(value))


def _entries(data: bytes) -> dict[str, bytes]:
    """{name: the CBOR bytes of its value} of the one map in ``data``."""
    if data[0] >> 5 != 5:
        raise ValueError("no CBOR map")
    count, at = data[0] & 31, 1
    if 24 <= count < 26:
        wide = count - 23
        count, at = int.from_bytes(data[1:1 + wide], "big"), 1 + wide
    elif count > 25:
        raise ValueError("a CBOR map of an unknown form")
    out = {}
    for _ in range(count):
        end = _end(data, at)
        start = at + (1 if data[at] & 31 < 24 else 2)
        if data[at] >> 5 != 3 or data[at] & 31 > 24:
            raise ValueError("a name that is no short text")
        name, at = data[start:end].decode("utf-8"), _end(data, end)
        out[name] = data[end:at]
    if at != len(data):
        raise ValueError("more after the CBOR map")
    return out


def _container(head: dict[str, Any], entries: dict[str, bytes]) -> bytes:
    raw = _head(5, len(entries)) + b"".join(_item(name) + value for name, value in entries.items())
    packed = zstd_read.store(raw)
    text = json.dumps({**head, "hash": hashlib.md5(packed).hexdigest()}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    data = MAGIC + struct.pack("<Q", len(text)) + text + struct.pack("<II", len(raw), 2) + packed
    return struct.pack("<Q", len(data)) + data


def state(path: Path) -> bytes:
    """What FL saves for Serum 2 with this preset in it. SoundError when the file has another form."""
    try:
        return _state(path)
    except loopcloud_sounds.SoundError:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError, struct.error) as exc:
        raise loopcloud_sounds.SoundError(f"the preset could not be read ({type(exc).__name__}); open it in Serum itself") from exc


def _read_raw_preset_bytes(data: bytes) -> tuple[dict[str, Any], dict[str, bytes]]:
    if len(data) < len(MAGIC) + 8:
        raise ValueError("not a Serum preset")
    length = struct.unpack_from("<Q", data, len(MAGIC))[0]
    at = len(MAGIC) + 8 + length
    if data[:len(MAGIC)] != MAGIC or length > MAX_HEAD or at + 8 > len(data):
        raise ValueError("not a Serum preset")
    head = json.loads(data[at - length:at].decode("utf-8"))
    size, form = struct.unpack_from("<II", data, at)
    if not isinstance(head, dict) or head.get("fileType") != "SerumPreset" or head.get("product") not in SUPPORTED_PRODUCTS or form != 2 or size > MAX_CONTENT:
        raise ValueError("a preset of another form")
    entries = _entries(zstd_read.read(data[at + 8:], size))
    return head, entries


def _read_raw_preset(path: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    stat = path.stat()
    if getattr(stat, "st_file_attributes", 0) & NOT_ON_DISK:
        raise loopcloud_sounds.SoundError("the preset is not on this disk yet; open its folder so that the cloud drive downloads it")
    if stat.st_size > MAX_FILE:
        raise loopcloud_sounds.SoundError("the preset is too large")
    return _read_raw_preset_bytes(path.read_bytes())


def _state_from_bytes(data: bytes, *, stem: str) -> bytes:
    head, entries = _read_raw_preset_bytes(data)
    about = {name: head[name] for name in ABOUT}
    plain = {name: _item(value) for name, value in about.items()}
    names = {name: str(head.get(name) or "") for name in ("presetAuthor", "presetDescription")} | {"presetComment": "", "presetName": str(head.get("presetName") or stem)}
    skip = {"fileType", "component", *ABOUT, *names}
    sound = {name: value for name, value in entries.items() if name not in WINDOW | skip} | plain | {"component": _item("processor")}
    window = {name: value for name, value in entries.items() if name not in skip and (name in WINDOW or BOTH.fullmatch(name))} | plain \
        | {"component": _item("controller"), "presetHasBeenEdited": _item(False)} | {name: _item(value) for name, value in names.items()}
    return loopcloud_sounds.HEAD + _container({**about, "component": "processor"}, dict(sorted(sound.items()))) + struct.pack("<I", 2) \
        + _container({**about, **names, "component": "controller"}, dict(sorted(window.items())))


def _state(path: Path) -> bytes:
    stat = path.stat()
    if getattr(stat, "st_file_attributes", 0) & NOT_ON_DISK:
        raise loopcloud_sounds.SoundError("the preset is not on this disk yet; open its folder so that the cloud drive downloads it")
    if stat.st_size > MAX_FILE:
        raise loopcloud_sounds.SoundError("the preset is too large")
    return _state_from_bytes(path.read_bytes(), stem=path.stem)


def _write_exclusive(destination: Path, payload: bytes) -> None:
    """Write ``payload`` to ``destination`` without ever overwriting an existing file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=destination.parent, suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp_path, destination)
        except FileExistsError as exc:
            raise loopcloud_sounds.SoundError(f"destination already exists: {destination.name}") from exc
        except OSError:
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
            try:
                out_fd = os.open(destination, flags, 0o666)
            except FileExistsError as exc:
                raise loopcloud_sounds.SoundError(f"destination already exists: {destination.name}") from exc
            with os.fdopen(out_fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
    finally:
        tmp_path.unlink(missing_ok=True)


def write_preset(
    source: Path,
    destination: Path,
    *,
    preset_name: str | None = None,
    author: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
    set_entries: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a new ``.SerumPreset`` derived from ``source`` without overwriting ``destination``.

    Preserves CBOR numeric widths (float16/float32/float64) and semantic tags on
    untouched keys, validates round-trip state/header in memory before writing,
    and creates ``destination`` exclusively.
    """
    source = Path(source)
    destination = Path(destination)
    if destination.exists():
        raise loopcloud_sounds.SoundError(f"destination already exists: {destination.name}")
    try:
        head, entries = _read_raw_preset(source)
    except loopcloud_sounds.SoundError:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError, struct.error) as exc:
        raise loopcloud_sounds.SoundError(f"the source preset could not be read ({type(exc).__name__})") from exc

    updated_head = dict(head)
    updated_entries = dict(entries)
    modified: list[str] = []

    if preset_name is not None:
        if not isinstance(preset_name, str) or not preset_name.strip():
            raise ValueError("preset_name must be a non-empty string")
        updated_head["presetName"] = preset_name
        updated_entries["presetName"] = cbor_encode(preset_name)
        modified.append("presetName")
    if author is not None:
        if not isinstance(author, str):
            raise ValueError("author must be a string")
        updated_head["presetAuthor"] = author
        updated_entries["presetAuthor"] = cbor_encode(author)
        modified.append("presetAuthor")
    if description is not None:
        if not isinstance(description, str):
            raise ValueError("description must be a string")
        updated_head["presetDescription"] = description
        updated_entries["presetDescription"] = cbor_encode(description)
        modified.append("presetDescription")
    if tags is not None:
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ValueError("tags must be a list of strings")
        updated_head["tags"] = list(tags)
        modified.append("tags")

    if set_entries is not None:
        if not isinstance(set_entries, Mapping):
            raise ValueError("set_entries must be a mapping")
        for key, value in set_entries.items():
            if not isinstance(key, str) or not key:
                raise ValueError("entry keys must be non-empty strings")
            updated_entries[key] = cbor_encode(value)
            modified.append(key)

    ordered = dict(sorted(updated_entries.items()))
    raw = _head(5, len(ordered)) + b"".join(cbor_encode(name) + value for name, value in ordered.items())
    if len(raw) > MAX_CONTENT:
        raise loopcloud_sounds.SoundError("the resulting preset exceeds MAX_CONTENT")
    packed = zstd_read.store(raw)
    updated_head["hash"] = hashlib.md5(packed).hexdigest()
    head_bytes = json.dumps(updated_head, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(head_bytes) > MAX_HEAD:
        raise loopcloud_sounds.SoundError("the resulting preset header exceeds MAX_HEAD")
    payload = MAGIC + struct.pack("<Q", len(head_bytes)) + head_bytes + struct.pack("<II", len(raw), 2) + packed

    # Pre-write round-trip validation in memory so failures leave no file behind.
    try:
        _ = _state_from_bytes(payload, stem=destination.stem)
        written_details = _read_header_from_bytes(payload)
        if written_details is None:
            raise ValueError("generated header failed validation")
        check_head, check_entries = _read_raw_preset_bytes(payload)
        for key in modified:
            if key == "tags":
                if check_head.get("tags") != updated_head.get("tags"):
                    raise ValueError("tags did not round-trip")
            elif key not in check_entries:
                raise ValueError(f"entry {key!r} missing after round-trip")
    except loopcloud_sounds.SoundError:
        raise
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError, struct.error) as exc:
        raise loopcloud_sounds.SoundError(f"generated preset failed round-trip validation ({type(exc).__name__})") from exc

    _write_exclusive(destination, payload)
    product = updated_head["product"]
    kind, plugin = SUPPORTED_PRODUCTS[product]
    return {
        "path": str(destination),
        "preset_name": updated_head.get("presetName"),
        "author": written_details["author"],
        "description": written_details["description"],
        "tags": list(written_details["tags"]),
        "product": product,
        "kind": kind,
        "plugin": plugin,
        "bytes_written": len(payload),
        "entries_modified": sorted(set(modified)),
    }
