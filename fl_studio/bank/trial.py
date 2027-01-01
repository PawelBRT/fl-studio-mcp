"""Listening trials: two or three short loops that differ in ONE thing, played by FL with their real sounds, and the user's answer.

``make`` renders each plan through ``music_run`` (FL closed, never retried), levels the loops and mixes their order (``audio_prep.ab_pack``).
``answer`` stores what the user said, for a trial or for any plan that was played to them; ``examples`` gives it back before the next loop is written.
Everything lies in ``projects/_trials/``. Only the user's words count as a verdict.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ..music import motif, pipeline, plan as music_plan, reference, steps
from . import audition, store

FOLDER = ("projects", "_trials")
ANSWERS = "answers.jsonl"
GAP_S = 1.0
MAX_SECONDS = 60.0
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}")
SHOWN_BARS = 2
VERDICTS = ("keep", "reject")


def _error(code: str, message: str) -> store.BankError:
    return store.BankError(code, message)


def _base(root: Path) -> Path:
    base = root.joinpath(*FOLDER)
    if not base.resolve().is_relative_to(root.resolve()):
        raise _error("PATH_OUTSIDE_WORKSPACE", "projects/_trials resolves outside the workspace")
    return base


# ------------------------------------------------------------------ plans

def read_plan(plan: object, root: Path) -> tuple[dict, dict]:
    """(the plan with notes, its counted features); BankError when it is not a plan that can be rendered."""
    if not isinstance(plan, dict):
        raise _error("INVALID_PLAN", "a plan is the same JSON object that music_run takes")
    found = music_plan.find_template(plan.get("template"), root, pipeline.TEMPLATE_DIR)
    if found is None:
        raise _error("INVALID_PLAN", f"template {str(plan.get('template'))[:60]!r} was not found; run music_validate")
    try:
        template = music_plan.load_template(found)
        beats, pitched = music_plan.beats_per_bar(template), steps.pitched_roles(plan, template)
        plan = steps.expand(plan, beats, pitched=pitched)
        problems = music_plan.validate(plan, template, root).errors
    except steps.StepsError as exc:
        raise _error("INVALID_PLAN", f"{exc.path}: {exc.message}") from None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise _error("INVALID_PLAN", f"{type(exc).__name__}: {exc}"[:300]) from None
    if problems:
        raise _error("INVALID_PLAN", f"{problems[0]['message']} ({len(problems)} problem(s); run music_validate)"[:400])
    return plan, {**_features(plan, beats, pitched), "beats_per_bar": beats}


def _features(plan: dict, beats: float, pitched: set[str] | None) -> dict:
    try:
        return reference.features(plan, beats, pitched)
    except reference.CardError as exc:
        raise _error(exc.code, exc.message) from None


def _sounds(plan: dict) -> dict[str, dict]:
    """Role or part -> what makes its sound."""
    out = {item["role"]: {"instrument": item} for item in plan.get("instruments") or []}
    for part in plan["parts"]:
        name = part.get("id", part["role"])
        out[name] = {**out.get(part["role"], {}), **{field: part[field] for field in ("sound", "sample") if field in part}}
    return out


def differences(one: dict, other: dict) -> list[str]:
    """What sets two plans apart, in words: one entry per thing that changes."""
    first, second = ({part.get("id", part["role"]): part for part in plan["parts"]} for plan in (one, other))
    sounds = _sounds(one), _sounds(other)
    found = [name for name in ("template", "bpm", "automation") if (one.get(name) or None) != (other.get(name) or None)]
    moved = one.get("key") != other.get("key")
    if moved:
        found.append("key")
    for name in sorted(first.keys() ^ second.keys()):
        found.append(f"part {name}")
    for name in sorted(first.keys() & second.keys()):
        a, b = first[name], second[name]
        new_sound = sounds[0].get(name) != sounds[1].get(name) or a["role"] != b["role"]
        if new_sound:
            found.append(f"sound of {name}")
        tune = [[(n["start_beats"], n["length_beats"], n["key"], n["velocity"]) for n in part["notes"]] for part in (a, b)]
        if (sorted(tune[0]) != sorted(tune[1]) or a["pattern_bars"] != b["pattern_bars"]) and not moved:
            found.append(f"notes of {name}")
        if not new_sound and any(a.get(field) != b.get(field) for field in ("level", "mix_level", "velocity_scale")):
            found.append(f"level of {name}")        # another sound needs another level: then it is not a second difference
    shared = first.keys() & second.keys()

    def places(plan: dict, parts: dict) -> list:
        only = {part["role"]: name for name, part in parts.items()}
        rows = ((section.get("part") or only.get(section.get("role")), section["bar_start"], section["bars"]) for section in plan["sections"])
        return sorted(row for row in rows if row[0] in shared)
    if one["bars"] != other["bars"] or places(one, first) != places(other, second):
        found.append("arrangement")
    return found


def reference_card(wanted: dict, root: Path) -> dict:
    """The card for ``reference``: path (a recording), like (the folder of a run the user accepted), genre, targets."""
    unknown = set(wanted) - {"path", "like", "genre", "targets"}
    if unknown or not all(isinstance(wanted[name], str) and wanted[name].strip() for name in ("path", "like", "genre") if name in wanted) \
            or not isinstance(wanted.get("targets", {}), dict):
        raise _error("INVALID_ARGUMENT", "reference holds path, like and genre (texts) and targets (an object: bpm, drums, bass_notes, layers, voices)")
    audio, like = None, None
    if "path" in wanted:
        audio = (root / wanted["path"]).resolve()
        if not audio.is_relative_to(root.resolve()):
            raise _error("PATH_OUTSIDE_WORKSPACE", "reference.path lies outside the workspace; copy the file into projects/ first")
        if audio.suffix.lower() not in (".wav", ".mp3", ".flac", ".ogg") or not audio.is_file():
            raise _error("FILE_NOT_FOUND", "reference.path is not a wav, mp3, flac or ogg file")
    if "like" in wanted:
        folder = (root / wanted["like"]).resolve()
        if not (folder / "plan.json").resolve().is_relative_to(root.resolve()):
            raise _error("PATH_OUTSIDE_WORKSPACE", "reference.like lies outside the workspace")
        like = _count(_read_json(folder / "plan.json", "plan.json of reference.like"), root)
    try:
        return reference.card(audio=audio, genre=wanted.get("genre"), like=like, targets=wanted.get("targets"))
    except reference.CardError as exc:
        raise _error(exc.code, exc.message) from None


# ------------------------------------------------------------------ the trial

def _folder(base: Path, title: str, stamp: datetime) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    name = f"{store.slug(title) or 'trial'}-{stamp:%Y%m%d-%H%M%S}"
    for number in range(1, 100):
        folder = base / (name if number == 1 else f"{name}-{number}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue
    raise _error("OUTPUT_EXISTS", f"no free folder name for {name}")


def _one_file(files: list[Path], target: Path) -> Path:
    """A, a pause, B, a pause, C: one file to send to a phone."""
    import numpy as np
    import soundfile as sf
    pieces, rate = [], None
    for path in files:
        data, own = sf.read(str(path), dtype="float64", always_2d=True)
        if rate not in (None, own):
            raise ValueError("the loops have different sample rates")
        rate = own
        if data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        pieces += [data, np.zeros((round(rate * GAP_S), 2))]
    sf.write(str(target), np.concatenate(pieces[:-1]), rate, subtype="PCM_24", format="WAV")
    return target


def make(plans: list, *, root: Path, run: Callable[..., dict], check: Callable[[dict], dict] | None = None, genre: str | None = None,
         several_differences: bool = False, fl_running: Callable[[], bool] | None = None, ffmpeg: str | None | bool = True,
         now: Callable[[], datetime] | None = None, seed: int | None = None) -> dict:
    """``run(plan)`` renders one plan (music_run with loop). ``check(features)`` gives the findings against the user's reference."""
    from .. import audio_prep
    if not 2 <= len(plans) <= 3:
        raise _error("INVALID_ARGUMENT", "a trial compares 2 or 3 plans; more tires the listener")
    read = [read_plan(plan, root) for plan in plans]
    for number, (plan, found) in enumerate(read, 1):
        if plan["bars"] * found["beats_per_bar"] * 60 / plan["bpm"] > MAX_SECONDS:
            raise _error("TOO_LONG", f"plan {number} lasts over {MAX_SECONDS:g} s; a trial is a short loop, for example 8 bars")
    pairs = [differences(read[a][0], read[b][0]) for a in range(len(read)) for b in range(a + 1, len(read))]
    if not all(pairs):
        raise _error("SAME_PLANS", "two of the plans are the same; change one thing in one of them")
    differ = sorted({name for pair in pairs for name in pair})
    if len(differ) > 1 and not several_differences:
        raise _error("SEVERAL_DIFFERENCES", f"the plans differ in {len(differ)} things: {', '.join(differ[:12])}. Then the answer does not say what was liked. "
                                            "Change one thing only, or give several_differences: true when the plans are meant to be different ideas")
    findings = [check(found) if check else [] for _plan, found in read]
    for number, rows in enumerate(findings, 1):
        must = [row["say"] for row in rows if row["must"]]
        if must:
            raise _error("NOT_LIKE_THE_REFERENCE", f"plan {number}, nothing was rendered: {' '.join(must)}"[:1500])
    if (fl_running or audition.fl_is_running)():
        raise _error("FL_RUNNING", "FL Studio is running; a trial renders only with FL closed")
    stamp = audition._stamp(now)
    folder = _folder(_base(root), str(plans[0].get("title") or "trial"), stamp)
    record = {"id": folder.name, "at": stamp.isoformat(timespec="seconds"), "status": "started", "genre": genre, "differ_in": differ,
              "plans": [{"features": found, "sounds": _names(plan), "findings": rows} for (plan, found), rows in zip(read, findings)]}

    def keep(status: str, **extra: object) -> dict:
        record.update(status=status, **extra)
        store.save(record, folder / "trial.json")
        return record
    keep("started")
    loops = []
    for number, plan in enumerate(plans):
        try:
            made = run(plan)
        except Exception as exc:
            keep("failed", failed_plan=number + 1, reason=type(exc).__name__)
            raise
        directory = Path(made["run_dir"]) if made.get("run_dir") else None
        if directory is None or made.get("status") not in ("ok", "needs_attention") or not (directory / "loop.wav").is_file():
            reason = str(made.get("message") or (made.get("record") or {}).get("error") or made.get("status"))[:300]
            keep("failed", failed_plan=number + 1, reason=reason)
            raise _error("RENDER_FAILED", f"plan {number + 1} was not rendered ({reason}). Nothing was tried again; look at it before a new trial")
        record["plans"][number]["run"] = directory.resolve().relative_to(root.resolve()).as_posix()
        if made["status"] == "needs_attention":
            record["plans"][number]["checks"] = [row["name"] for row in made["record"].get("checks", []) if not row["passed"]]
        loops.append(directory / "loop.wav")
    try:
        pack = audio_prep.ab_pack(loops, folder / "listen", seed)
        files = [Path(name) for name in pack["files"]]
        whole = _one_file(files, folder / "listen" / "all.wav")
        if ffmpeg is True:
            ffmpeg = audition.find_ffmpeg()
        shown = []
        for path in (whole, *files):
            small = path.with_suffix(".mp3")
            shown.append(small if ffmpeg and audition.to_mp3(path, small, ffmpeg) is None else path)
    except (OSError, ValueError, RuntimeError) as exc:
        keep("failed", reason=f"{type(exc).__name__}: {exc}"[:300])
        raise _error("PACK_FAILED", f"the loops were rendered, but not put side by side: {exc}"[:400]) from None
    keep("waiting_for_the_user")
    lengths = [_seconds(path) for path in files]
    at, timeline = 0.0, []
    for path, seconds in zip(files, lengths):
        timeline.append({"at": f"{int(at // 60)}:{int(at % 60):02d}", "what": path.stem})
        at += seconds + GAP_S
    advice = [{"say": row["say"]} for row in _unique(findings)]
    checks = sorted({name for row in record["plans"] for name in row.get("checks", [])})
    return {"id": folder.name, "folder": folder.resolve().relative_to(root.resolve()).as_posix(), "listen_to_all": shown[0].name,
            "files": [path.name for path in shown[1:]], "timeline": timeline, "differ_in": differ, **({"advice": advice} if advice else {}),
            **({"render_checks": checks} if checks else {}),
            "next": "Let the user hear the file and ask only: A, B" + (", C" if len(files) == 3 else "") + " or none? Do not say which is which before the answer "
                    "(listen/key.json holds it). Then sound_bank answer with their words."}


def _seconds(path: Path) -> float:
    import soundfile as sf
    return float(sf.info(str(path)).duration)


def _unique(findings: list[list[dict]]) -> list[dict]:
    seen: dict[str, dict] = {}
    for rows in findings:
        for row in rows:
            seen.setdefault(row["say"], row)
    return list(seen.values())


def _names(plan: dict) -> dict[str, str]:
    """Role -> a short name of its sound, for the memory."""
    out = {}
    for item in plan.get("instruments") or []:
        donor = item.get("donor") or {}
        out[item["role"]] = str(item.get("sound") or item.get("name") or donor.get("channel_name") or "")[:80]
    for part in plan["parts"]:
        sample = part.get("sample")
        if part.get("sound") or sample:
            text = str(part.get("sound") or (sample.get("path") if isinstance(sample, dict) else sample))
            out[part.get("id", part["role"])] = re.split(r"[\\/]", text)[-1][:80]
    return out


# ------------------------------------------------------------------ the answer

def _read_json(path: Path, what: str) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(found, dict):
            return found
    except (OSError, ValueError):
        pass
    raise _error("FILE_NOT_FOUND", f"{what} was not found or cannot be read")


def _rows(root: Path) -> list[dict]:
    path = _base(root) / ANSWERS
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("verdict") in VERDICTS and isinstance(row.get("run"), str):
            rows.append(row)
    return rows


def _remember(root: Path, rows: list[dict]) -> None:
    base = _base(root)
    base.mkdir(parents=True, exist_ok=True)
    target = base / ANSWERS
    if not target.resolve().is_relative_to(root.resolve()):
        raise _error("PATH_OUTSIDE_WORKSPACE", "the file of answers lies outside the workspace")
    with target.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def answer(root: Path, *, words: str, decided_by: str, trial: str | None = None, choice: str | None = None, run: str | None = None,
           verdict: str | None = None, genre: str | None = None, now: Callable[[], datetime] | None = None) -> dict:
    """For a trial: ``choice`` A, B, C or none. For a loop played outside a trial: ``run`` (its folder in projects/) and ``verdict``."""
    if decided_by != "owner" or not words.strip():
        raise _error("VERDICT_NEEDS_OWNER", "only what the user said after listening is stored: decided_by owner and their words")
    at = audition._stamp(now).isoformat(timespec="seconds")
    common = {"at": at, "words": words.strip(), "decided_by": "owner"}
    if (trial is None) == (run is None):
        raise _error("INVALID_ARGUMENT", "give either trial and choice, or run and verdict")
    if trial is not None:
        if verdict is not None or choice is None:
            raise _error("INVALID_ARGUMENT", "a trial is answered with choice: A, B, C, several of them or none")
        if not NAME.fullmatch(trial):
            raise _error("INVALID_ARGUMENT", "trial is the id that the trial returned")
        folder = _base(root) / trial
        if not folder.resolve().is_relative_to(_base(root).resolve()):
            raise _error("PATH_OUTSIDE_WORKSPACE", "the trial lies outside the workspace")
        record = _read_json(folder / "trial.json", f"trial {trial}")
        if record.get("status") not in ("waiting_for_the_user", "answered"):
            raise _error("TRIAL_NOT_READY", "this trial was not finished, so there is nothing to answer")
        key = _read_json(folder / "listen" / "key.json", "the key of the trial")
        try:
            order = {letter: record["plans"][row["source_index"]] for letter, row in key.items()}
            chosen = sorted(set(re.split(r"[\s,+]+", choice.strip().upper())))
            if chosen != ["NONE"] and not set(chosen) <= set(order):
                raise _error("INVALID_ARGUMENT", f"choice is {', '.join(sorted(order))}, several of them (\"B, C\") or none")
            number = 1 + max((int(row.get("answer") or 0) for row in _rows(root) if row.get("trial") == trial), default=0)
            rows = [{**common, "trial": trial, "answer": number, "differ_in": record["differ_in"], "genre": genre or record.get("genre"), "run": row["run"],
                     "verdict": "keep" if letter in chosen else "reject", "features": row["features"], "sounds": row["sounds"]}
                    for letter, row in sorted(order.items()) if chosen == ["NONE"] or letter in chosen]
        except (KeyError, TypeError, IndexError, AttributeError, ValueError) as exc:
            if isinstance(exc, store.BankError):
                raise
            raise _error("FILE_NOT_FOUND", "the files of this trial are damaged") from None
        _remember(root, rows)
        record.update(status="answered", answers=number, choice=", ".join(chosen) if chosen != ["NONE"] else "none", words=words.strip())
        store.save(record, folder / "trial.json")
        return {"trial": trial, "choice": record["choice"], "was": {letter: {"plan": key[letter]["source_index"] + 1, "sounds": row["sounds"]} for letter, row in sorted(order.items())},
                "differ_in": record["differ_in"], "remembered": len(rows),
                "next": "A kept loop may grow into a track from the same material. None: change another thing than the one just tried."}
    if choice is not None or verdict not in VERDICTS:
        raise _error("INVALID_ARGUMENT", "a run is answered with verdict: keep or reject")
    folder = (root / run).resolve()
    if not folder.is_relative_to(root.resolve()) or not (folder / "plan.json").resolve().is_relative_to(root.resolve()):
        raise _error("PATH_OUTSIDE_WORKSPACE", "the run lies outside the workspace")
    plan = _read_json(folder / "plan.json", "plan.json of that run")
    row = {**common, "genre": genre, "run": folder.relative_to(root.resolve()).as_posix(), "verdict": verdict, "features": _count(plan, root), "sounds": _names(plan)}
    _remember(root, [row])
    return {"run": row["run"], "verdict": verdict, "remembered": 1}


def _count(plan: dict, root: Path) -> dict:
    """Features of a plan that was rendered before; its template may be gone by now."""
    try:
        return read_plan(plan, root)[1]
    except store.BankError:
        return _features(plan, 4.0, None)


# ------------------------------------------------------------------ before the next loop

def _grid(part: dict, beats: float) -> str:
    """The first bars of a part in the ``steps`` notation, on sixteenths (finer notes fall to the nearest one)."""
    total = round(min(part["pattern_bars"], SHOWN_BARS) * beats * 4)
    cells: list[set[int]] = [set() for _ in range(total)]
    held = [0] * total
    for note in part["notes"]:
        at = int(note["start_beats"] * 4 + 0.5)
        if at < total:
            cells[at].add(note["key"])
            held[at] = max(held[at], round(note["length_beats"] * 4))
    words, left = [], 0
    for keys, length in zip(cells, held):
        if keys:
            words.append("+".join(map(str, sorted(keys))))
            left = length - 1
        else:
            words.append("-" if left > 0 else ".")
            left -= 1
    bar = round(beats * 4)
    if {key for keys in cells for key in keys} <= {60}:
        words = ["x" if word == "60" else "." for word in words]
        return " | ".join("".join(words[at:at + bar]) for at in range(0, total, bar))
    return " | ".join(" ".join(words[at:at + bar]) for at in range(0, total, bar))


def examples(root: Path, *, genre: str | None = None, limit: int = 4) -> dict:
    """The newest answer per loop: what the user kept (with its first bars) and what they rejected, with their words."""
    found = _rows(root)
    newest = {row["trial"]: row.get("answer") for row in found if row.get("trial")}     # a changed mind replaces the first answer
    latest: dict[str, dict] = {}
    for row in found:
        if row.get("trial") and row.get("answer") != newest[row["trial"]]:
            continue
        latest.pop(row["run"], None)
        latest[row["run"]] = row
    rows = [row for row in reversed(latest.values()) if genre is None or str(row.get("genre") or "").casefold() == genre.strip().casefold()]
    out: dict[str, list] = {"kept": [], "rejected": []}
    for row in rows:
        group = out["kept" if row["verdict"] == "keep" else "rejected"]
        if len(group) >= limit:
            continue
        shown = {name: row.get(name) for name in ("run", "genre", "words", "features", "sounds", "differ_in") if row.get(name)}
        if row["verdict"] == "keep":
            try:
                path = (root / row["run"] / "plan.json").resolve()
                if path.is_relative_to(root.resolve()):
                    plan = _read_json(path, "plan")
                    beats = float((row.get("features") or {}).get("beats_per_bar") or 4)
                    shown["first_bars"] = {part.get("id", part["role"]): _grid(part, beats) for part in plan["parts"][:12] if part.get("notes")}
            except (store.BankError, KeyError, TypeError, ValueError, AttributeError):
                pass
        group.append(shown)
    motifs = [{name: row[name] for name in ("keep", "reject", "words") if row.get(name)} for row in motif.answers(root)[-2:]]
    known = sorted({str(row["genre"]) for row in latest.values() if row.get("genre")})
    return {"answers": len(latest), **out, "genres_with_answers": known, **({"motif_answers": motifs} if motifs else {}),
            "use": "Learn from them how dense, how steady and with which sounds; do not rebuild them: the user notices an old loop in a new dress. Write new notes."
                   if rows else "No answers yet" + (f" for {genre}" if genre and latest else "") + ". Start from the user's reference (plan_check reference), then a short trial."}
