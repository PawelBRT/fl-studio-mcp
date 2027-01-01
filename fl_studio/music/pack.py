"""A finished music_run as one folder to hand over: track, loop, stems of equal length, MIDI per part, project and a short description."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from pathlib import Path, PureWindowsPath

from .. import midi_files
from ..flp.format import FlpError, Project
from . import plan as music_plan

FOLDER = Path("projects") / "_packs"
FACTORY = "%flstudiofactorydata%"
RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?")


class PackError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _name(title: object) -> str:
    text = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(title or ""))).strip(" .")[:60].strip(" .")
    return f"Track {text}".strip() if not text or RESERVED.fullmatch(text) else text


def _inside(run: Path, relative: object, suffix: str) -> Path:
    path = run / str(relative)
    if not isinstance(relative, str) or Path(relative).is_absolute() or path.suffix.casefold() != suffix or not path.is_file() or not path.resolve().is_relative_to(run):
        raise PackError("RUN_INCOMPLETE", f"a {suffix} file named in run.json is not in the run folder")
    return path


def _audio(sources: list[tuple[Path, Path]]) -> tuple[float, list[str]]:
    """Copy WAVs as 24 bit, all as long as the longest one, so that they line up from the first sample."""
    import numpy as np
    import soundfile as sf
    facts = [sf.info(str(source)) for source, _ in sources]
    if len({fact.samplerate for fact in facts}) != 1:
        raise PackError("RUN_CHANGED", "the WAV files of the run have different sample rates, so they do not come from one run")
    frames = max(fact.frames for fact in facts)
    loud, rate = [], 44100
    for source, target in sources:
        audio, rate = sf.read(str(source), dtype="float64", always_2d=True)
        peak = float(np.abs(audio).max(initial=0.0))
        audio = np.concatenate([audio, np.zeros((frames - len(audio), audio.shape[1]))])
        sf.write(str(target), audio, rate, format="WAV", subtype="FLOAT" if peak > 1 else "PCM_24")
        if peak > 1:
            loud.append(target.name)
    return frames / rate, loud


def _midi(plan: dict, bar: float, meter: tuple[int, int], folder: Path) -> tuple[list[str], list[str]]:
    """One MIDI file per role with the notes where they sound in the song; (written, roles with too many notes for one file)."""
    roles: dict[str, list[dict]] = {}
    for part_id, part in music_plan._part_ids(plan).items():
        for clip in music_plan._clips_for_part(plan, part_id, part["pattern_bars"], 1):
            start, length = (clip["bar_start"] - 1) * bar, clip["bars"] * bar
            for note in part["notes"]:
                if note["start_beats"] < length:
                    roles.setdefault(part["role"], []).append({
                        "start_beats": start + note["start_beats"], "length_beats": min(note["length_beats"], length - note["start_beats"]), "key": note["key"],
                        "velocity": music_plan.scaled_velocity(note["velocity"], part.get("velocity_scale", 1.0))})
    written, skipped = [], []
    for at, (role, notes) in enumerate(roles.items()):
        target = folder / f"{at + 1:02d} {_name(role)}.mid"
        if len(notes) > midi_files.MAX_WRITE_NOTES:
            skipped.append(role)
            continue
        folder.mkdir(exist_ok=True)
        midi_files.write_midi(target, sorted(notes, key=lambda row: (row["start_beats"], row["key"])), bpm=plan["bpm"], time_signature=meter, track_name=role)
        written.append(target.name)
    return written, skipped


def _move(work: Path, target: Path) -> None:
    """Rename the finished folder; Windows refuses while a virus scanner or the indexer still reads the new files."""
    for wait in (0.2, 0.5, 1, 2, 4, 8):
        try:
            return work.rename(target)
        except PermissionError:
            if target.exists():
                raise
            time.sleep(wait)
    work.rename(target)


def make(run_dir: Path, root: Path) -> dict:
    """Write ``projects/_packs/<run name>/``; the run stays as it is, an existing pack is never touched."""
    run = Path(run_dir).resolve()
    try:
        record, plan = (json.loads((run / name).read_text(encoding="utf-8")) for name in ("run.json", "plan.json"))
        flp_row, renders = record["flp"]["mix"], record["render"]
        flp, mix = _inside(run, flp_row["file"], ".flp"), _inside(run, renders["mix"]["wav"], ".wav")
        stems = {name.removeprefix("stem-"): _inside(run, row["wav"], ".wav") for name, row in renders.items() if name != "mix" and "wav" in row}
        missing = sorted(name.removeprefix("stem-") for name, row in renders.items() if name != "mix" and "wav" not in row)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, PackError):
            raise
        raise PackError("RUN_INCOMPLETE", "this is not a finished music_run folder (run.json, plan.json, mix.flp and the render are needed)") from exc
    if record.get("status") not in ("ok", "needs_attention"):
        raise PackError("RUN_INCOMPLETE", f"the run ended with status {record.get('status')!r}")
    failed = [f"{row.get('name')}: {row.get('detail')}" for row in record.get("checks") or [] if isinstance(row, dict) and row.get("passed") is False]
    data = flp.read_bytes()
    if hashlib.sha256(data).hexdigest() != flp_row.get("sha256"):
        raise PackError("RUN_CHANGED", "mix.flp was changed after the render, so the audio no longer belongs to it: render it again")
    target = root / FOLDER / run.name
    for folder in (root / "projects", root / FOLDER):
        if not folder.resolve().is_relative_to(root):
            raise PackError("PATH_OUTSIDE_WORKSPACE", "projects/_packs resolves outside the workspace")
    if target.exists():
        raise PackError("OUTPUT_EXISTS", f"{(FOLDER / run.name).as_posix()} already exists; nothing is overwritten")
    work = target.with_name(target.name + ".partial")
    try:
        work.mkdir(parents=True)
    except FileExistsError:
        raise PackError("OUTPUT_EXISTS", f"{(FOLDER / work.name).as_posix()} is left from an interrupted pack; look at it and remove it") from None
    try:
        title = _name(plan.get("title"))
        project = Project.parse(data)
        meter = project.meter()
        bar = meter[0] * 4 / meter[1]
        files = [(mix, work / f"{title}.wav")]
        for at, (role, source) in enumerate(stems.items()):
            (work / "Stems").mkdir(exist_ok=True)
            files.append((source, work / "Stems" / f"{at + 1:02d} {_name(role)}.wav"))
        seconds, loud = _audio(files)
        loop = run / "loop.wav"
        if record.get("loop") and loop.is_file():
            loud += _audio([(loop, work / f"{title} (loop).wav")])[1]
        shutil.copyfile(flp, work / f"{title}.flp")
        midi, no_midi = _midi(plan, bar, meter, work / "MIDI")
        sounds, own = [], []
        for index, row in project.channel_info().items():
            sample = row.get("sample")
            if sample:
                name = PureWindowsPath(sample).name
                sounds.append(f"{row['name']}: {name}")
                if not sample.casefold().startswith(FACTORY):
                    own.append(name)
            elif row.get("type") == 2:
                sounds.append(f"{row['name']}: {project.channel_plugin_name(index)}")
        analysis = ((record.get("measurements") or {}).get("mix") or {}).get("analysis") or {}
        key = plan.get("key") or {}
        lines = [title, "", f"Tempo: {plan['bpm']:g} BPM", f"Key: {key.get('tonic', '?')} {key.get('mode', '')}".rstrip(), f"Meter: {meter[0]}/{meter[1]}",
                 f"Length: {plan['bars']} bars, {seconds:.1f} s with the end ringing out",
                 *([f"Loudness: {analysis['lufs_integrated']} LUFS, true peak {analysis['true_peak_dbtp']} dBTP"] if "lufs_integrated" in analysis and "true_peak_dbtp" in analysis else []),
                 "", "All WAV files start at bar 1. The stems are as long as the track; effects on the Master may make their sum differ from it.",
                 "", "Sounds:", *(f"- {row}" for row in sounds)]
        if own:
            lines += ["", "Samples that do not come with FL Studio. They are not in this folder; the project looks for them where they were:", *(f"- {name}" for name in own)]
        if failed:
            lines += ["", "Checks of the render that did not pass. Listen before you use it:", *(f"- {row}" for row in failed)]
        if loud:
            lines += ["", "Above 0 dBFS, therefore 32-bit float: turn down before exporting to 16 or 24 bit:", *(f"- {name}" for name in loud)]
        (work / "README.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        _move(work, target)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)         # made by this call a moment ago
        raise
    return {"folder": (FOLDER / run.name).as_posix(), "files": sorted(path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file()),
            "stems": len(stems), "midi": len(midi), "own_samples": own, "above_0_dbfs": loud,
            **({"failed_checks": failed} if failed else {}), **({"stems_missing": missing} if missing else {}),
            **({"no_midi": no_midi, "midi_note": "Too many notes for one MIDI file; they are in the project."} if no_midi else {}),
            **({} if stems else {"note": "No stems: they exist only when music_run was called with stems=true."})}
