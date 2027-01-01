"""``sample.add`` with a fit: a sample brought to the tempo and key of the open project, as a new file in the workspace.

The sample may be named by its number in the Loopcloud catalogue (``loopcloud:<id>``, the ``id`` of ``samples_find``) or in the Splice library (``splice:<id>``); tempo and key
then come from the catalogue unless they are given. The source file is only read.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import audio_prep, audio_warp
from .providers.loopcloud import parse_key
from .sample_paths import ogg_payload, wav_info

PREFIX = ("loopcloud:", "splice:")
ARGS = ("fit", "source_bpm", "key", "source_key", "semitones", "keep")
SAME_BPM = 0.01


class FitError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def seconds(path: Path) -> float:
    info = wav_info(path)
    return info["frames"] / info["sample_rate"]


def catalogue_item(text: str, catalogue: Callable[[], Any]) -> dict:
    """The catalogue entry of ``loopcloud:<id>`` or ``splice:<id>``, with a file on this disk. ``catalogue`` opens Loopcloud's, only when it is needed."""
    if text.startswith("splice:"):
        return _splice_item(text)
    number = re.fullmatch(r"loopcloud:(\d{1,12})", text)
    if number is None:
        raise FitError("INVALID_ARGUMENT", "sample: loopcloud:<id> or splice:<id>, the id of samples_find")
    try:
        item = catalogue().details(int(number[1]))
    except ValueError as exc:
        raise FitError("SAMPLE_NOT_FOUND", str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - the catalogue is another program's database
        raise FitError("CATALOGUE_NOT_READ", f"{type(exc).__name__}: the Loopcloud catalogue could not be read") from exc
    if not item.get("local_path"):
        raise FitError("NOT_DOWNLOADED", f"{item.get('name')} is not on this disk; the user downloads it in Loopcloud")
    if item.get("path_match") == "filename_only":
        raise FitError("SAMPLE_UNCERTAIN", f"only a file with the same name was found for {item.get('name')}, of another size; give its path instead")
    return item


def _splice_item(text: str) -> dict:
    from .providers import splice
    try:
        source = splice.default_catalogue()
        item, path = source.details(text), source.resolve_file(text)
    except Exception as exc:  # noqa: BLE001 - the library is another program's database
        raise FitError("CATALOGUE_NOT_READ", f"{type(exc).__name__}: the Splice library could not be read") from exc
    if item is None:
        raise FitError("SAMPLE_NOT_FOUND", "sample: splice:<id>, the id of samples_find action splice")
    if path is None:
        raise FitError("NOT_DOWNLOADED", f"{item['name']} is not on this disk; the user downloads it in Splice")
    one_shot = re.sub(r"[^a-z]", "", str(item["sample_type"] or "").lower()) == "oneshot"
    return {**item, "local_path": str(path), "key_name": item["key"], "content_type": ["One Shots"] if one_shot else []}


def shift_between(source: str, target: str) -> int:
    """The smallest move in semitones (-5..6) that brings ``source`` to ``target``. Major against minor goes to the relative key."""
    pair = [parse_key(text) if isinstance(text, str) else None for text in (source, target)]
    if None in pair:
        raise FitError("INVALID_ARGUMENT", "key: a name such as F minor, Ab major or 8A")
    (have, have_mode), (want, want_mode) = pair
    if have_mode and want_mode and have_mode != want_mode:
        want += 3 if want_mode == "minor" else -3
    return (want - have + 5) % 12 - 5


def plan(args: dict, item: dict | None, project_bpm: float) -> dict:
    """{source_bpm, semitones, keep} to work with; FitError when something needed is not known."""
    item = item or {}
    if "key" in args and "semitones" in args:
        raise FitError("INVALID_ARGUMENT", "give key or semitones, not both")
    if "source_key" in args and "key" not in args:
        raise FitError("INVALID_ARGUMENT", "source_key needs key, the key to move to")
    one_shot = "One Shots" in (item.get("content_type") or [])
    if "source_bpm" in args and args.get("fit") is False:
        raise FitError("INVALID_ARGUMENT", "source_bpm changes the tempo of the sample; that is fit: true")
    bpm = args.get("source_bpm")
    if bpm is None and args.get("fit"):
        bpm = item.get("bpm")
        if bpm is None and not one_shot:
            raise FitError("BPM_UNKNOWN", "fit: the tempo of the sample is not known; give source_bpm (audio_analyze tempo_key or beat_grid estimates it)")
        if one_shot:
            bpm = None                      # a single hit keeps its length
    shift = args.get("semitones", 0)
    if "key" in args:
        have = args.get("source_key") or item.get("key_name")
        if not have:
            raise FitError("KEY_UNKNOWN", "key: the key of the sample is not known; give source_key (audio_analyze tempo_key estimates it)")
        shift = shift_between(have, args["key"])
    if bpm is not None and abs(bpm - project_bpm) < SAME_BPM:
        bpm = None
    return {"source_bpm": bpm, "semitones": shift, "keep": args.get("keep") or ("attacks" if one_shot else "chords")}


def make(path: Path, work: dict, project_bpm: float, root: Path) -> tuple[Path, dict]:
    """(file to use, what was done). Without anything to do it is the source itself."""
    bpm, shift = work["source_bpm"], work["semitones"]
    done: dict[str, Any] = {"project_bpm": round(project_bpm, 3)}
    if bpm is None and not shift:
        return path, {**done, "changed": False}
    if ogg_payload(path) is not None:
        raise FitError("COMPRESSED_WAV", "this WAV holds Ogg Vorbis (an FL factory sample): make a plain copy with audio_prepare to_wav first")
    base = root / "projects" / "_prepared"
    folder = base / f"fit-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}"
    if not folder.resolve().is_relative_to(root.resolve()):
        raise FitError("PATH_OUTSIDE_WORKSPACE", "projects/_prepared resolves outside the workspace")
    try:
        if bpm is not None:
            length = seconds(path)
            path = Path(audio_prep.prepare(path, bpm, project_bpm, 0, length, folder, fade_in_ms=0, fade_out_ms=5)["path"])
            done["source_bpm"] = bpm
        if shift:
            audio_warp.pitch_shift(path, folder, shift, keep=work["keep"])
            path = folder / "pitched.wav"
            done |= {"semitones": shift, "keep": work["keep"]}
    except (ValueError, TypeError) as exc:
        raise FitError("FIT_REJECTED", str(exc)) from exc
    except (RuntimeError, OSError) as exc:
        raise FitError("FIT_FAILED", f"{type(exc).__name__}: the sample could not be brought to the project's tempo or key") from exc
    return path, {**done, "changed": True, "file": path.resolve().relative_to(root.resolve()).as_posix()}
