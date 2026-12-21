"""Audition: one sound, one test phrase, one render through the existing MusicPlan pipeline, a level-matched preview.

An audition builds a MusicPlan 1.4 in code (template ``rhythm-techno-v4``; ``replace_playlist`` of the pipeline means
only the auditioned sound plays) and runs ``fl_studio.music.pipeline.run`` with an injectable renderer (FL must be
closed). A donor sound becomes an ``instruments`` entry plus one part; a sample sound goes through the template's
matching sampler role (kick, clap, hat; snare falls back to the clap role) as a ``sound`` on a part. No stems.
Afterwards: measurements of the render (a description, never a verdict), an RMS-matched preview (MP3 when ffmpeg is
on PATH, else WAV) and an audition record on the entry. A failed render is recorded and never retried.
``audition_batch`` runs sounds one after another and writes the listening sheet with one concatenated MP3 per role.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ..music import pipeline, plan as music_plan
from ..providers import analysis as analysis_provider
from ..providers.render import fl_is_running
from . import phrases, store

TEMPLATE_ID = "rhythm-techno-v4"
BANK_DIR = Path("projects") / "_bank"
RUNS_DIR = BANK_DIR / "runs"
PREVIEWS_DIR = BANK_DIR / "previews"
AUDITION_BARS = 4  # the phrase repeats to fill this many bars (about 7 s at 136 bpm)
PREVIEW_TARGET_RMS_DB = -20.0  # whole-file RMS of the preview
PREVIEW_PEAK_CEILING_DB = -1.0  # the gain never pushes the preview's peak above this
GROUP_GAP_S = 0.7
INSTRUMENT_ROLE = "sound"
KEY = {"tonic": "A", "mode": "minor"}
TEMPLATE_DRUM_ROLES = {"kick": "kick", "clap": "clap", "snare": "clap", "hat": "hat"}  # no snare sampler in the template
FAILED_RUNS = ("rejected", "blocked_fl_running", "render_failed", "render_unknown")

Analyser = Callable[[Path], dict]
Renderer = pipeline.Renderer


def _stamp(now: Callable[[], datetime] | None) -> datetime:
    return (now or (lambda: datetime.now(timezone.utc)))()


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


# ------------------------------------------------------------------------------ the plan

def _load_template(root: Path) -> dict:
    descriptor = music_plan.find_template(TEMPLATE_ID, root, pipeline.TEMPLATE_DIR)
    if descriptor is None:
        raise store.BankError("TEMPLATE_MISSING", f"template {TEMPLATE_ID!r} has no descriptor")
    return music_plan.load_template(descriptor)


def choose_phrase(entry: dict, phrase_id: str | None = None) -> dict:
    """The test phrase for an entry: ``phrase_id``, else the phrase of its first proposed role that has one."""
    if phrase_id is not None:
        phrase = phrases.get(phrase_id)
        if phrase is None:
            raise store.BankError("UNKNOWN_PHRASE", f"{phrase_id!r} is not a test phrase: {sorted(phrases.PHRASES)}")
    else:
        phrase = next((p for p in map(phrases.for_role, entry["proposed_roles"]) if p is not None), None)
        if phrase is None:
            raise store.BankError("NO_PHRASE", f"no test phrase serves the roles {entry['proposed_roles']}")
    if phrase["kind"] != entry["kind"]:
        raise store.BankError("PHRASE_KIND", f"phrase {phrase['id']!r} is {phrase['kind']}, the sound is {entry['kind']}")
    return phrase


def build_plan(entry: dict, phrase: dict, template: dict) -> tuple[dict, str, str]:
    """(MusicPlan 1.4, template/instrument role that plays, route text) for one sound and one phrase."""
    base = {"schema_version": "1.4", "title": f"bank {entry['id']}"[:60], "template": template["id"],
            "bpm": template["bpm"], "key": dict(KEY), "bars": AUDITION_BARS}
    source = entry["source"]
    notes = [dict(note) for note in phrase["notes"]]
    if source["type"] == "donor":
        role = INSTRUMENT_ROLE
        route = "a new channel cloned from the donor, routed to the Master insert (the donor's insert effects are not copied)"
        extra = {"instruments": [{"role": role, "sound": entry["id"]}]}
    else:
        wanted = next((r for r in entry["proposed_roles"] if r in TEMPLATE_DRUM_ROLES), None)
        if wanted is None:
            raise store.BankError("NO_TEMPLATE_ROLE", f"no sampler role of the template serves {entry['proposed_roles']}")
        role = TEMPLATE_DRUM_ROLES[wanted]
        if role not in template["roles"] or template["roles"][role]["kind"] != "drum":
            raise store.BankError("NO_TEMPLATE_ROLE", f"the template has no sampler role {role!r}")
        route = f"the template's {role!r} sampler channel and its mixer insert (sample swapped)"
        if wanted != role:
            route += f"; the template has no {wanted} sampler, so the {role} channel plays it"
        extra = {}
    part = {"role": role, "pattern_bars": phrase["bars"], "notes": notes}
    if source["type"] == "sample":
        part["sound"] = entry["id"]
    plan = {**base, **extra, "parts": [part], "sections": [{"role": role, "bar_start": 1, "bars": AUDITION_BARS}]}
    return plan, role, route


# ------------------------------------------------------------------------------ measurements and preview

def measurements_from(result: dict) -> dict:
    """The few fields of ``providers.analysis.analyze`` an audition keeps (only those that exist)."""
    loud, spec, stereo = (result.get(key) or {} for key in ("loudness", "spectrum", "stereo"))
    wanted = (("lufs_integrated", loud.get("lufs_integrated")), ("true_peak_dbtp", loud.get("true_peak_dbtp")),
              ("rms_db", loud.get("rms_db")), ("peak_db", loud.get("sample_peak_db")),
              ("crest_factor_db", loud.get("crest_factor_db")),
              ("spectral_centroid_hz", spec.get("spectral_centroid_hz")), ("sub_share", spec.get("sub_40hz_share")),
              ("stereo_width", stereo.get("mid_side_ratio")), ("stereo_correlation", stereo.get("correlation")))
    return {key: value for key, value in wanted if value is not None}


def rms_normalise(source: Path, target: Path, target_db: float = PREVIEW_TARGET_RMS_DB,
                  ceiling_db: float = PREVIEW_PEAK_CEILING_DB) -> dict:
    """Write a NEW 24-bit WAV whose whole-file RMS is ``target_db``, one constant gain, never above ``ceiling_db`` peak.

    Plain RMS matching: it makes the previews of one role about equally loud so timbre can be compared; it is not
    loudness (LUFS) matching. Returns the gain and the levels before; refuses an existing ``target`` or silence."""
    import numpy as np
    import soundfile as sf
    if Path(target).exists():
        raise FileExistsError(f"{target} already exists")
    data, rate = sf.read(str(source), dtype="float64", always_2d=True)
    peak = float(np.abs(data).max()) if data.size else 0.0
    rms = float(np.sqrt(np.mean(np.square(data)))) if data.size else 0.0
    if peak <= 0 or rms <= 0:
        raise ValueError("the render is silent; nothing to level")
    rms_db, peak_db = 20 * np.log10(rms), 20 * np.log10(peak)
    gain_db = target_db - rms_db
    limited = peak_db + gain_db > ceiling_db
    if limited:
        gain_db = ceiling_db - peak_db
    out = np.clip(data * 10 ** (gain_db / 20), -1.0, 1.0)
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(target), out, rate, subtype="PCM_24", format="WAV")
    return {"gain_db": round(float(gain_db), 2), "peak_limited": bool(limited), "rms_db": round(float(rms_db), 2),
            "peak_db": round(float(peak_db), 2), "sample_rate": int(rate), "frames": int(len(data))}


def to_mp3(wav: Path, mp3: Path, ffmpeg: str) -> str | None:
    """Convert with ffmpeg (never overwrites). None on success, else the reason."""
    try:
        done = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-n", "-i", str(wav),
                               "-codec:a", "libmp3lame", "-q:a", "2", str(mp3)], capture_output=True, timeout=120,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{type(exc).__name__}: {exc}"
    if done.returncode or not Path(mp3).is_file():
        return f"ffmpeg returned {done.returncode}: {done.stderr.decode('utf-8', 'replace')[-300:]}"
    return None


def _free(path: Path) -> Path:
    """``path``, or ``stem-2``, ``stem-3`` ... when it exists (nothing is ever overwritten)."""
    candidate, number = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
        number += 1
    return candidate


def _publish_preview(wav: Path, target_base: Path, ffmpeg: str | None) -> tuple[Path, str | None]:
    """The preview file in the previews folder: MP3 when ffmpeg works, else a copy of the WAV (and the reason)."""
    target_base.parent.mkdir(parents=True, exist_ok=True)
    reason = "ffmpeg is not on PATH: the preview stays a WAV"
    if ffmpeg:
        mp3 = _free(target_base.with_suffix(".mp3"))
        reason = to_mp3(wav, mp3, ffmpeg)
        if reason is None:
            return mp3, None
        reason = f"mp3 conversion failed ({reason}): the preview stays a WAV"
    copy = _free(target_base.with_suffix(".wav"))
    shutil.copyfile(wav, copy)
    return copy, reason


# ------------------------------------------------------------------------------ one audition

def _default_analyser() -> Analyser | None:
    return analysis_provider.analyze if analysis_provider.backend_importable() else None


def _rel(path: Path, root: Path) -> str:
    return path.resolve().relative_to(Path(root).resolve()).as_posix()


def _check_fl_closed(fl_running: Callable[[], bool]) -> None:
    if fl_running():
        raise store.BankError("FL_RUNNING", "FL Studio is running; an audition renders only with FL closed")


def audition_sound(sound_id: str, *, root: Path, number: int = 1, phrase_id: str | None = None,
                   renderer: Renderer | None = None, fl_running: Callable[[], bool] | None = None,
                   analyser: Analyser | None = None, ffmpeg: str | None | bool = True,
                   now: Callable[[], datetime] | None = None) -> dict:
    """Audition one sound and record the result on its entry; returns ``{"ok", "id", "audition", ...}``.

    Raises ``BankError`` (nothing recorded) for an unknown sound, FL running, no phrase or no template role.
    A render that fails is recorded as an audition with status "failed" and ``ok`` False; it is not retried.
    ``ffmpeg``: True = look on PATH, False/None = none, a string = that executable."""
    root = Path(root).resolve()
    bank_path = store.default_path(root)
    entry = store.find(store.load(bank_path), sound_id)
    if entry is None:
        raise store.BankError("UNKNOWN_SOUND", f"{sound_id!r} is not in the bank")
    fl_running = fl_running or fl_is_running
    _check_fl_closed(fl_running)
    template = _load_template(root)
    phrase = choose_phrase(entry, phrase_id)
    plan, role, route = build_plan(entry, phrase, template)
    stamp = _stamp(now)
    run_dir = _free(root / RUNS_DIR / f"{stamp.strftime('%Y%m%dT%H%M%S')}-{number:02d}-{sound_id}"[:200])
    run_dir.mkdir(parents=True)
    plan_path = run_dir / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=1), encoding="utf-8")
    ffmpeg_exe = find_ffmpeg() if ffmpeg is True else (ffmpeg or None)
    audition = {"date": stamp.date().isoformat(), "run_dir": _rel(run_dir, root), "preview": None, "wav_sha256": None,
                "phrase": phrase["id"], "tempo_bpm": template["bpm"], "status": "failed", "route": route,
                "measurements": {}, "level_normalised": False}
    captured: dict = {}
    chosen = analyser or _default_analyser()

    def capturing(wav: Path) -> dict:
        captured["analysis"] = chosen(wav)
        return captured["analysis"]

    try:
        record = pipeline.run(plan_path, run_dir, renderer=renderer, fl_running=fl_running, root=root,
                              analyser=capturing if chosen else None)
        _fill_audition(audition, record, run_dir, role, number, sound_id, root, captured, chosen, ffmpeg_exe)
    except Exception as exc:  # noqa: BLE001 - any failure of this sound is recorded; the batch goes on
        audition.update(status="failed", error_code=getattr(exc, "code", type(exc).__name__),
                        error=f"{type(exc).__name__}: {exc}")
    store.add_audition(bank_path, sound_id, audition)
    return {"ok": audition["status"] == "ok", "id": sound_id, "number": number, "role": role, "audition": audition}


def _fill_audition(audition: dict, record: dict, run_dir: Path, role: str, number: int, sound_id: str, root: Path,
                   captured: dict, chosen: Analyser | None, ffmpeg_exe: str | None) -> None:
    audition["pipeline_status"] = record["status"]
    audition["resolved_sounds"] = [s["id"] for s in record.get("sounds", [])]
    if record["status"] in FAILED_RUNS:
        audition.update(error_code=record.get("error_code") or record.get("code") or record["status"],
                        error=record.get("error") or record.get("message") or
                        (record.get("validation", {}).get("errors") or [{"message": record["status"]}])[0]["message"],
                        unknown=record["status"] == "render_unknown")
        return
    wav = run_dir / record["render"]["mix"]["wav"]
    audition["wav_sha256"] = record["measurements"]["mix"]["sha256"] if "mix" in record["measurements"] else None
    audition["failed_checks"] = [c["name"] for c in record["checks"] if not c["passed"]]
    measured = captured.get("analysis")
    if measured is not None:
        audition["measurements"] = measurements_from(measured)
    else:
        audition["analysis_error"] = (record["measurements"].get("mix", {}).get("analysis_error")
                                      or "the analysis backend is not importable")
    preview_wav = run_dir / "preview.wav"
    levelled = rms_normalise(wav, preview_wav)
    audition["measurements"].setdefault("rms_db", levelled["rms_db"])
    audition["measurements"].setdefault("peak_db", levelled["peak_db"])
    audition.update(level_normalised=True, preview_gain_db=levelled["gain_db"],
                    preview_peak_limited=levelled["peak_limited"], preview_target_rms_db=PREVIEW_TARGET_RMS_DB)
    published, reason = _publish_preview(preview_wav, root / PREVIEWS_DIR / f"{number:02d}-{role}-{sound_id}", ffmpeg_exe)
    audition["preview"] = _rel(published, root)
    if reason:
        audition["preview_note"] = reason
    audition["status"] = "ok"


# ------------------------------------------------------------------------------ batch and listening sheet

def audition_batch(ids: list[str], *, root: Path, renderer: Renderer | None = None,
                   fl_running: Callable[[], bool] | None = None, analyser: Analyser | None = None,
                   ffmpeg: str | None | bool = True, now: Callable[[], datetime] | None = None) -> dict:
    """Audition ``ids`` one after another, then write the listening sheet and the per-role group files.

    Refuses (BankError, nothing rendered) when FL runs or an id is unknown. A failed sound is recorded and the
    batch continues with the next one; a render left in an unknown state (``render_unknown``) stops the batch,
    because another render could collide with a renderer that may still be running."""
    root = Path(root).resolve()
    fl_running = fl_running or fl_is_running
    _check_fl_closed(fl_running)
    data = store.load(store.default_path(root))
    unknown = [sid for sid in ids if store.find(data, sid) is None]
    if unknown:
        raise store.BankError("UNKNOWN_SOUND", f"not in the bank: {unknown}")
    if len(set(ids)) != len(ids):
        raise store.BankError("DUPLICATE_ID", "an id appears twice in the batch")
    results, stopped = [], None
    for number, sound_id in enumerate(ids, 1):
        result = audition_sound(sound_id, root=root, number=number, renderer=renderer, fl_running=fl_running,
                                analyser=analyser, ffmpeg=ffmpeg, now=now)
        results.append(result)
        if result["audition"].get("unknown"):
            stopped = f"stopped after {sound_id}: the renderer state is unknown, a human must check it"
            break
    sheet = write_listening_sheet(root, results, store.load(store.default_path(root)), ffmpeg=ffmpeg, now=now)
    compact = [{"nr": r["number"], "id": r["id"], "ok": r["ok"], "preview": r["audition"]["preview"],
                **({"error_code": r["audition"].get("error_code")} if not r["ok"] else {})} for r in results]
    return {"ok": all(r["ok"] for r in results) and stopped is None, "sounds": len(ids), "rendered": len(results),
            "failed": [r["id"] for r in results if not r["ok"]], "stopped": stopped, "results": compact, **sheet}


def _short_source(source: dict) -> str:
    """Source for the sheet without private folders: file names only (and the channel of a donor)."""
    if source["type"] == "donor":
        name = re.split(r"[\\/]", source["flp"])[-1]
        plugin = f", {source['plugin']}" if source.get("plugin") else ""
        return f"dawca: {name}, kanał {source['channel']} ({source['channel_name']}{plugin})"
    path = source["path"]
    factory = "fabryczna, " if path.upper().startswith("%FLSTUDIOFACTORYDATA%") else ""
    file_name = re.split(r"[\\/]", path)[-1]
    return f"próbka: {file_name} ({factory}{source['sha256'][:8]})"


def _clock(seconds: float) -> str:
    minutes, rest = divmod(seconds, 60)
    return f"{int(minutes)}:{rest:04.1f}"


def _build_group(root: Path, role: str, items: list[tuple[int, Path]], date: str,
                 ffmpeg: str | None) -> tuple[Path, list[tuple[int, float]]] | None:
    """Concatenate preview WAVs (numbered order, 0.7 s of silence between). Returns (file, [(nr, start s)])."""
    import numpy as np
    import soundfile as sf
    pieces, offsets, rate, position = [], [], None, 0.0
    for number, wav in items:
        data, clip_rate = sf.read(str(wav), dtype="float64", always_2d=True)
        if rate is None:
            rate = clip_rate
        if clip_rate != rate or (pieces and data.shape[1] != pieces[0].shape[1]):
            continue  # a clip with another rate or channel count cannot join this file
        if pieces:
            pieces.append(np.zeros((int(round(GROUP_GAP_S * rate)), data.shape[1])))
            position += GROUP_GAP_S
        offsets.append((number, position))
        pieces.append(data)
        position += len(data) / rate
    if not offsets:
        return None
    base = root / PREVIEWS_DIR / f"GROUP-{role}-{date}"
    base.parent.mkdir(parents=True, exist_ok=True)
    temp = _free(base.with_name(base.name + "-tmp.wav"))
    sf.write(str(temp), np.concatenate(pieces), rate, subtype="PCM_24", format="WAV")
    final = None
    if ffmpeg:
        mp3 = _free(base.with_suffix(".mp3"))
        if to_mp3(temp, mp3, ffmpeg) is None:
            final = mp3
    if final is None:
        final = _free(base.with_suffix(".wav"))
        temp.replace(final)
    else:
        temp.unlink()
    return final, offsets


def write_listening_sheet(root: Path, results: list[dict], data: dict, *, ffmpeg: str | None | bool = True,
                          now: Callable[[], datetime] | None = None) -> dict:
    """``projects/_bank/LISTEN-<date>.md`` (Polish) and the ``GROUP-<role>-<date>`` previews. Returns their paths."""
    root = Path(root).resolve()
    date = _stamp(now).date().isoformat()
    exe = find_ffmpeg() if ffmpeg is True else (ffmpeg or None)
    entries = {entry["id"]: entry for entry in data["sounds"]}
    rows, groups = [], {}
    for result in results:
        entry = entries[result["id"]]
        audition = result["audition"]
        notes = list(entry["caveats"])
        if audition["status"] != "ok":
            notes.insert(0, f"RENDER NIEUDANY: {audition.get('error_code')}")
        elif audition.get("failed_checks"):
            notes.insert(0, f"kontrole techniczne niezaliczone: {', '.join(audition['failed_checks'])}")
        if audition.get("preview_note"):
            notes.append(audition["preview_note"])
        notes.append(f"trasa: {audition['route']}")
        role = entry["proposed_roles"][0]
        rows.append((result["number"], role, entry["name"], _short_source(entry["source"]),
                     Path(audition["preview"]).name if audition["preview"] else "-", "; ".join(notes)))
        if audition["status"] == "ok":
            wav = root / audition["run_dir"] / "preview.wav"
            if wav.is_file():
                groups.setdefault(role, []).append((result["number"], wav))
    built = {}
    for role, items in groups.items():
        made = _build_group(root, role, items, date, exe)
        if made:
            built[role] = made
    lines = [f"# Lista odsłuchowa {date}", "",
             "Pomiary opisują nagranie, nie oceniają go. Decyzję (zostaje / odpada / może) podajesz Ty po odsłuchu, "
             "odpowiadając numerami, np. „bas 13 zostaje, 14 odpada”. Podglądy mają wyrównane RMS (-20 dBFS, szczyt "
             "do -1 dBFS), więc porównujesz brzmienie, nie głośność; to nie jest wyrównanie LUFS.", "",
             "| nr | proponowana rola | nazwa | źródło | plik podglądu | uwagi |", "|---|---|---|---|---|---|"]
    for number, role, name, source, preview, notes in rows:
        cells = [str(number), role, name, source, preview, notes]
        lines.append("| " + " | ".join(cell.replace("|", "/") for cell in cells) + " |")
    lines += ["", "## Pliki zbiorcze według roli", ""]
    if not built:
        lines.append("Brak udanych podglądów.")
    for role, (path, offsets) in built.items():
        lines.append(f"### {role}: `{path.name}` (przerwa {GROUP_GAP_S} s między podglądami)")
        lines += [f"- {role} nr {number}: od {_clock(start)}" for number, start in offsets]
        lines.append("")
    sheet = _free(root / BANK_DIR / f"LISTEN-{date}.md")
    sheet.parent.mkdir(parents=True, exist_ok=True)
    sheet.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"sheet": _rel(sheet, root),
            "groups": [{"role": role, "file": _rel(path, root),
                        "order": [{"nr": number, "start_s": round(start, 2)} for number, start in offsets]}
                       for role, (path, offsets) in built.items()]}
