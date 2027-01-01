"""Plain functions behind the MCP tools, testable without MCP.

Every function returns a JSON-serialisable dict. Failures are structured results
(``{"ok": False, "code": ..., "message": ...}``), never raw tracebacks.
"""
from __future__ import annotations

import hashlib
import json
import math
import subprocess
import re
import sqlite3
import sys
import threading
import time
import wave
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Callable
from xml.etree import ElementTree

from . import (argspec, automation_donor, doctor, fl_copies, keep_safe, fl_scripts, preset_scan, separate, serum_edit, serum_presets, fl_listen, fl_window, batch, session_binding, audio_prep, audio_warp, capability_view, composite, channel_listen, piano_roll, playlist_clips, master_loop, master_tone, plugin_add, song_check, edit_loop, diagnose, guide as guide_mod, redact, knowledge, limits, open_project,
               project_save, registry, sample_paths, stems as stems_mod, write, write_rules, updates)
from .bank import audition as bank_audition, store as bank_store, trial as bank_trial
from .control import store as st
from .file_tools import audio_analyze, plan_check  # noqa: F401  (tools served by fl_studio.server)
from .file_tools import flp as _flp, midi as _midi, presets as _presets, resolve_in_workspace
from .loopcloud_sounds import SoundError
from .flp import build as flp_build, format as flp_format, verify as flp_verify
from .music import measure, pipeline, plan as music_plan, reference as music_reference, steps
from .providers import analysis, fl_front, gopher, launcher, loopcloud, midi as _midi_provider, render, splice

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
SLUG_MAX = 40


def _error(code: str, message: str, **extra: Any) -> dict:
    return {"ok": False, "code": code, "message": message, **extra}


def slugify(title: object) -> str:
    """Lowercase a-z0-9 and dashes, at most 40 characters, "run" when nothing is left."""
    text = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") if isinstance(title, str) else ""
    return text[:SLUG_MAX].strip("-") or "run"


def _base_names() -> dict:
    """The bases by style for the first answer: names only, and only so many that the answer stays short."""
    from . import bases
    try:
        rows = bases.listing()
    except OSError:
        rows = []
    own, ready = [row["base"] for row in rows if row["own"]], [row["base"] for row in rows if not row["own"]]
    return {"made_by_the_user": own[:12], "included": ready[:12], "total": len(rows),
            "how": "Work in one of them: kb(action='open', query_or_id='<name>') before anything else; two fit together (remix and techno). The included ones are a beginning: add what works with kb_note. None fits: guide(task='build_style_base')."}


def _fl_runs() -> dict:
    """Whether FL is open now: closed for plans and renders, open for live changes."""
    try:
        return {"fl_running": registry.DEFAULT_PREDICATES["fl_running"]()}
    except Exception:       # noqa: BLE001  (the first answer never fails because of this)
        return {}


def guide(task: str | None = None) -> dict:
    """Short workflow recipes for models connected over MCP (read-only)."""
    if task is None or task == "":
        return {**guide_mod.guide(), "knowledge_bases": _base_names(), "computer": {**doctor.short(doctor.examine(WORKSPACE_ROOT)), **_fl_runs()},
                **updates.notice(WORKSPACE_ROOT), **_saving_notice()}
    if task == "setup":
        return {**guide_mod.guide(task), "computer": doctor.examine(WORKSPACE_ROOT)}
    return guide_mod.guide(task)


def capabilities(tool: str | None = None, operation: str | None = None, detail: bool = False, *,
                 predicates: registry.Predicates | None = None, writer: write.GuardedWriter | None = None) -> dict:
    """Three levels, so the answer always fits a client's tool-result limit (fl_studio.capability_view):
    no arguments = compact overview; ``tool`` = one row per operation of that tool; ``operation`` (short or full
    name) = everything about that operation. ``detail`` without tool or operation is refused."""
    latch = None
    if tool is None and operation is None and not detail:
        try:
            latch = (writer or _get_default_writer()).latch()
        except Exception:  # noqa: BLE001 - the overview must still answer; an unreadable latch counts as present
            latch = {"unreadable": True}
    return capability_view.capabilities(tool, operation, detail, predicates=predicates, latch=latch)


def flp(request: dict, **kwargs: Any) -> dict:
    """FLP inspect / verify / build (fl_studio.file_tools.flp) with the result size capped by ``max_chars``."""
    max_chars = limits.DEFAULT_MAX_CHARS
    if isinstance(request, dict) and "max_chars" in request:
        max_chars = request["max_chars"]
        reason = limits.check_max_chars(max_chars)
        if reason:
            return _error("INVALID_ARGUMENT", reason, path="max_chars")
        request = {key: value for key, value in request.items() if key != "max_chars"}
    result = _flp(request, **kwargs)
    return limits.limit(result, max_chars, "the FLP result is larger than max_chars: raise max_chars in the "
                        "request (up to 200000); 'omitted' says how many list items were left out",
                        keep=("ok", "action", "verified", "status", "code", "message"))


def midi(request: dict, **kwargs: Any) -> dict:
    """MIDI inspect / read / write (fl_studio.file_tools.midi) with the result size capped by ``max_chars``."""
    max_chars = limits.DEFAULT_MAX_CHARS
    if isinstance(request, dict) and "max_chars" in request:
        max_chars = request["max_chars"]
        reason = limits.check_max_chars(max_chars)
        if reason:
            return _error("INVALID_ARGUMENT", reason, path="max_chars")
        request = {key: value for key, value in request.items() if key != "max_chars"}
    result = _midi(request, **kwargs)
    return limits.limit(result, max_chars, "the MIDI result is larger than max_chars: narrow with track/midi_channel/"
                        "from_beat/to_beat/limit or raise max_chars (up to 200000)",
                        keep=("ok", "action", "code", "message"))


def presets(request: dict, **kwargs: Any) -> dict:
    """Read-only .fst preset scanner (fl_studio.file_tools.presets) with the result size capped by ``max_chars``."""
    max_chars = limits.DEFAULT_MAX_CHARS
    if isinstance(request, dict) and "max_chars" in request:
        max_chars = request["max_chars"]
        reason = limits.check_max_chars(max_chars)
        if reason:
            return _error("INVALID_ARGUMENT", reason, path="max_chars")
        request = {key: value for key, value in request.items() if key != "max_chars"}
    result = _presets(request, **kwargs)
    reply = limits.limit(result, max_chars, "the presets result is larger than max_chars: narrow with query/plugin/"
                         "kind/format/limit or raise max_chars (up to 200000)",
                         keep=("ok", "action", "code", "message"))
    page = reply.get("result")
    if reply.get("truncated") and isinstance(page, dict) and isinstance(page.get("presets"), dict) and "first" in page["presets"] and "offset" in page:
        page["next_offset"] = page["offset"] + len(page["presets"]["first"])       # the rows cut off come on the next page
    return reply


def music_validate(plan: dict) -> dict:
    """Validate a MusicPlan against the template it names."""
    template_id = plan.get("template") if isinstance(plan, dict) else None
    if not isinstance(template_id, str) or not pipeline.TEMPLATE_ID.fullmatch(template_id):
        return {"ok": False, "errors": [{"path": "template", "code": "TEMPLATE_MISMATCH",
                                         "message": f"template: {template_id!r} is not a usable template id"}],
                "warnings": []}
    descriptor = (music_plan.find_template(template_id, pipeline.DEFAULT_ROOT, pipeline.TEMPLATE_DIR)
                  or pipeline.TEMPLATE_DIR / f"{template_id}.template.json")
    try:
        template = music_plan.load_template(descriptor)
    except FileNotFoundError:   # no absolute path in the message: it names a local directory
        return {"ok": False, "errors": [{"path": "template", "code": "TEMPLATE_MISSING",
                                         "message": f"{template_id}: no template descriptor with this id (searched "
                                                    "templates/ and the packaged templates)"}], "warnings": []}
    except (OSError, ValueError) as exc:
        return {"ok": False, "errors": [{"path": "template", "code": "TEMPLATE_MISSING",
                                         "message": f"{template_id}: {exc}"}], "warnings": []}
    try:
        plan = steps.expand(plan, music_plan.beats_per_bar(template), pitched=steps.pitched_roles(plan, template))
    except steps.StepsError as exc:
        return {"ok": False, "errors": [{"path": exc.path, "code": "INVALID_STEPS", "message": f"{exc.path}: {exc.message}"}], "warnings": []}
    result = music_plan.validate(plan, template, pipeline.DEFAULT_ROOT)
    return {"ok": result.ok, "errors": result.errors, "warnings": result.warnings}


def _new_run_dir(root: Path, title: object, now: datetime) -> Path:
    """Create projects/_runs/<slug>-<UTC yyyymmddTHHMMSS>; a clash gets a numeric suffix."""
    base = root / "projects" / "_runs" / f"{slugify(title)}-{now.strftime('%Y%m%dT%H%M%S')}"
    workspace = root.resolve()
    for folder in (base.parent.parent, base.parent):   # before mkdir: a junction must not lead outside
        if not folder.resolve().is_relative_to(workspace):
            raise ValueError("projects/_runs resolves outside the workspace root")
    base.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 100):
        run_dir = base if attempt == 1 else base.with_name(f"{base.name}-{attempt}")
        try:
            run_dir.mkdir()
        except FileExistsError:
            continue
        return run_dir
    raise FileExistsError(f"no free run directory next to {base}")


def music_run(plan: dict, stems: bool = False, loop: bool = False, *, root: Path | None = None,
              renderer: pipeline.Renderer | None = None,
              fl_running: Callable[[], bool] | None = None,
              predicates: registry.Predicates | None = None,
              now: Callable[[], datetime] | None = None,
              analyser: pipeline.Analyser | None = None) -> dict:
    """Plan to FLP, render and measurement in a new run directory. Refuses when no route is usable."""
    try:
        registry.select_route("music.run", predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    if not isinstance(plan, dict):
        return _error("INVALID_PLAN", "plan must be a JSON object")
    root = Path(root) if root else WORKSPACE_ROOT
    stamp = (now or (lambda: datetime.now(timezone.utc)))()
    try:
        found = music_plan.find_template(plan.get("template"), root, pipeline.TEMPLATE_DIR)
        if found is not None:       # without a template the run itself says what is wrong
            template = music_plan.load_template(found)
            plan = steps.expand(plan, music_plan.beats_per_bar(template), pitched=steps.pitched_roles(plan, template))
    except steps.StepsError as exc:
        return _error("INVALID_PLAN", f"{exc.path}: {exc.message}")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        text = json.dumps(plan, indent=2, ensure_ascii=False)
        run_dir = _new_run_dir(root, plan.get("title"), stamp)
        (run_dir / "plan.json").write_text(text, encoding="utf-8")
        record = pipeline.run(run_dir / "plan.json", run_dir, stems=stems, renderer=renderer,
                              fl_running=fl_running, root=root, analyser=analyser, loop=loop)
    except (TypeError, ValueError, OSError) as exc:
        return _error("RUN_ERROR", redact.paths(f"{type(exc).__name__}: {exc}", root))
    return {"ok": record.get("status") == "ok", "status": record.get("status"),
            "run_dir": str(run_dir), "record": record}


def _playlist_bars(project: flp_format.Project, ticks_per_bar: float) -> int | None:
    """Bars up to the end of the last playlist clip; None when the playlist is empty or cannot be read."""
    try:
        end = max((clip.position + clip.length for clip in project.playlist()), default=0)
    except flp_format.FlpError:
        return None
    return math.ceil(end / ticks_per_bar) if end else None


def _rel_if_in_root(path_str: str | None, root: Path) -> str | None:
    if not path_str:
        return None
    candidate = Path(path_str).resolve()
    return candidate.relative_to(root).as_posix() if candidate.is_relative_to(root) else redact.paths(path_str, root)


def project_render(path: str, bpm: float | None = None, bars: int | None = None, reference: str | None = None,
                   max_chars: int = limits.DEFAULT_MAX_CHARS, stems: list | None = None,
                   master_effects: bool | None = None, *, root: Path | None = None,
                   renderer: pipeline.Renderer | None = None, fl_running: Callable[[], bool] | None = None,
                   predicates: registry.Predicates | None = None, now: Callable[[], datetime] | None = None,
                   analyser: pipeline.Analyser | None = None, backend: Any | None = None) -> dict:
    """Render a saved FLP (FL closed, one attempt) into a new projects/_runs/ directory and measure the WAV."""
    given = {"path": path, "bpm": bpm, "bars": bars, "reference": reference,
             "stems": stems, "master_effects": master_effects}
    spec = registry.find_operation("project.render").args
    violation = argspec.validate_args({k: v for k, v in given.items() if v is not None}, spec)
    if violation:
        return _error("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}")
    if limits.check_max_chars(max_chars):
        return _error("INVALID_ARGUMENT", limits.check_max_chars(max_chars))
    if stems is None and master_effects is not None:
        return _error("INVALID_ARGUMENT", "master_effects is only used when stems is provided")
    validated_stems: list[dict] | None = None
    use_master_fx = False
    if stems is not None:
        try:
            validated_stems = stems_mod.validate_stems_arg(stems)
        except ValueError as exc:
            return _error("INVALID_ARGUMENT", str(exc))
        use_master_fx = bool(master_effects)
    root = (Path(root) if root else WORKSPACE_ROOT).resolve()
    source = resolve_in_workspace(path, root, suffix=".flp")
    if isinstance(source, dict):
        return source
    if reference is not None:
        reference_path = resolve_in_workspace(reference, root, suffix=".wav")
        if isinstance(reference_path, dict):
            return reference_path
        if backend is None and not analysis.backend_importable():
            return _error("NO_ROUTE", "comparing needs the analysis backend", unmet=["analysis_backend_importable"])
    try:
        registry.select_route("project.render", predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    fl_running = fl_running or render.fl_is_running
    if fl_running():
        return _error("FL_RUNNING", "FL Studio is running; nothing was rendered (a second FL ends at once and writes no file)")
    try:
        data = source.read_bytes()
        project = flp_format.Project.parse(data)
        numerator, denominator = flp_build._project_meter(project)
        stem_plan = (stems_mod.analyze_stem_plan(project, validated_stems, master_effects=use_master_fx)
                     if validated_stems is not None else None)
    except (OSError, ValueError) as exc:
        return _error("FLP_UNSUPPORTED", redact.paths(f"{type(exc).__name__}: {exc}", root))
    tempo = bpm if bpm is not None else project.tempo
    if not tempo:
        return _error("INVALID_ARGUMENT", "the project states no tempo: give bpm")
    beats_per_bar = numerator * 4 / denominator
    bars_from = "argument"
    if bars is None:
        bars, bars_from = _playlist_bars(project, project.ppq * beats_per_bar), "playlist"
        if project.pattern_mode():
            return _error("PATTERN_MODE", "the project was saved in Pattern mode, so FL would render one pattern and not the "
                                          "playlist: open it, fl_transport transport.loop_mode song, save, render that file (or give bars "
                                          "to render the pattern on purpose)")
    try:
        run_dir = _new_run_dir(root, source.stem, (now or (lambda: datetime.now(timezone.utc)))())
        record: dict = {"started_at": pipeline._now(), "project": source.relative_to(root).as_posix(),
                        "project_sha256": hashlib.sha256(data).hexdigest(),
                        "evidence_level": "native_render_closed_fl" if renderer is None else "synthetic",
                        "bpm": tempo, "time_signature": [numerator, denominator], "render": {},
                        "measurements": {}, "checks": []}
        if project.pattern_mode():     # reached only with bars
            record["warning"] = render.PATTERN_WARNING
        render_fn = renderer or render.native_render
        mix_flp = source
        mix_sha256 = record["project_sha256"]
        mix_out_dir = run_dir
        built_stems: dict | None = None
        if stem_plan is not None:
            built_stems = stems_mod.build_stem_flps(data, stem_plan, run_dir)
            if built_stems["mix_flp"] is not None:
                mix_flp = built_stems["mix_flp"]
                mix_sha256 = built_stems["mix_sha256"]
            mix_out_dir = run_dir / "mix"
            mix_out_dir.mkdir(parents=True, exist_ok=False)
            record["master_effects"] = use_master_fx
            record["stems_requested"] = [
                {"name": s["name"], "slug": s["slug"], "inserts": s["inserts"]} for s in validated_stems or []
            ]
            record["routing_analysis"] = {
                "master_fx_active": stem_plan["master_fx_active"],
                "master_active_slot_count": stem_plan["master_active_slot_count"],
                "disable_master_slots": stem_plan["disable_master_slots"],
                "master_direct_channels": stem_plan["master_direct_channels"],
                "uncovered_active_inserts": stem_plan["uncovered_active_inserts"],
                "unclaimed_buses_with_channels": stem_plan["unclaimed_buses_with_channels"],
                "empty_inserts": stem_plan["empty_inserts"],
                "routed_into_other_stem": stem_plan["routed_into_other_stem"],
                "shared_unclaimed_returns": stem_plan["shared_unclaimed_returns"],
                "preserved_sidechains": stem_plan["preserved_sidechains"],
                "volume_automation_inserts": stem_plan["volume_automation_inserts"],
                "sum_can_match": stem_plan["sum_can_match"],
                "sum_cannot_match_reasons": stem_plan["sum_cannot_match_reasons"],
                "warnings": stem_plan["warnings"],
            }
        info, failure = pipeline._render(render_fn, mix_flp, mix_out_dir, mix_sha256)
        if failure:
            failure["message"] = redact.paths(failure["message"], root)
            if built_stems is not None:
                record["not_rendered"] = [s["name"] for s in built_stems["stems"]]
            record = pipeline._fail_run(record, run_dir, failure)
        else:
            mix_rec = pipeline._render_record(info)
            if built_stems is not None:
                mix_rec["wav"] = _rel_if_in_root(mix_rec.get("wav"), root)
            record["render"]["mix"] = mix_rec
            wav = Path(info["wav"])
            if bars is None:   # no readable arrangement: count the whole bars of the rendered audio
                bars_from = "wav_duration"
                try:
                    with wave.open(str(wav), "rb") as handle:
                        seconds = handle.getnframes() / handle.getframerate()
                except (wave.Error, OSError, EOFError):   # float WAV: the stdlib cannot read it
                    import soundfile
                    seconds = soundfile.info(str(wav)).duration
                bars = max(1, int(seconds / (beats_per_bar * 60 / tempo)))
            record.update(bars=bars, bars_from=bars_from)
            measured, problem = pipeline._measure(wav, tempo, bars, beats_per_bar)
            if problem:
                record["checks"].append(pipeline._check("MEASURE_FAILED", False, redact.paths(problem, root)))
            else:
                pipeline._add_analysis(measured, wav, analyser)
                record["measurements"]["mix"] = measured
                measured_bars = {row["bar"] for row in measured["bars"] if row["bar"] <= bars}
                record["checks"] += [
                    pipeline._check("DURATION", measured["duration_s"] >= measured["expected_music_s"],
                                    f"{measured['duration_s']} s rendered, {measured['expected_music_s']} s expected"),
                    pipeline._check("NOT_SILENT", bool(measured_bars - set(measured["silent_bars"])),
                                    f"{len(measured['silent_bars'])} of {bars} bars silent"),
                    pipeline._check("NO_CLIPPING", measured["clipped_samples"] == 0,
                                    f"{measured['clipped_samples']} clipped samples")]
            if reference is not None:
                try:
                    record["comparison"] = analysis.compare(str(reference_path), str(wav), backend=backend)
                except Exception as exc:  # noqa: BLE001 - the render stands; the failure is recorded
                    record["comparison_error"] = redact.paths(f"{type(exc).__name__}: {exc}", root)

            stem_failed = False
            if built_stems is not None:
                record["render"]["stems"] = {}
                record["stems"] = {}
                stem_wavs: dict[str, Path] = {}
                entries = built_stems["stems"]
                for idx, entry in enumerate(entries):
                    s_out = run_dir / "stems" / entry["slug"]
                    s_out.mkdir(parents=True, exist_ok=False)
                    s_info, s_failure = pipeline._render(render_fn, entry["flp"], s_out, entry["sha256"])
                    if s_failure:
                        s_failure["message"] = redact.paths(s_failure["message"], root)
                        record["not_rendered"] = [later["name"] for later in entries[idx + 1:]]
                        record = pipeline._fail_run(record, run_dir, s_failure)
                        stem_failed = True
                        break
                    s_rec = pipeline._render_record(s_info)
                    s_wav = Path(s_info["wav"])
                    s_rec["wav"] = _rel_if_in_root(str(s_wav), root)
                    record["render"]["stems"][entry["name"]] = s_rec
                    stem_wavs[entry["name"]] = s_wav
                if not stem_failed:
                    nt = stems_mod.null_test(
                        wav,
                        stem_wavs,
                        sum_can_match=stem_plan["sum_can_match"],
                        sum_cannot_match_reasons=stem_plan["sum_cannot_match_reasons"],
                    )
                    record["null_test"] = nt
                    if nt["verdict"] == "residual_too_high":
                        # Not a retry: a second render of the same mix tells whether the project itself repeats exactly.
                        control_dir = run_dir / "mix-control"
                        control_dir.mkdir(parents=True, exist_ok=False)
                        c_info, c_failure = pipeline._render(render_fn, mix_flp, control_dir, mix_sha256)
                        if c_failure:
                            nt["reasons"].append("the control render of the mix failed; the cause of the residual is unknown")
                        else:
                            control = stems_mod.null_test(wav, {"control": Path(c_info["wav"])}, sum_can_match=True,
                                                          sum_cannot_match_reasons=[])
                            nt["mix_repeat_residual_db"] = control["residual_db"]
                            if not control["passed"]:
                                nt["verdict"] = "mix_not_repeatable"
                                nt["reasons"].append(
                                    f"two renders of the same mix differ by {control['residual_db']} dB (random or free-running "
                                    "sounds or effects), so this test cannot prove or disprove the stems")
                    # FL ends a render when its tail has died away: give all stems one length.
                    longest = max(row["frames"] for row in nt["files"].values())
                    padded = {name: stems_mod.pad_wav(path, longest) for name, path in stem_wavs.items()}
                    for entry in entries:
                        meta = nt["files"].get(entry["name"], {})
                        record["stems"][entry["name"]] = {
                            "inserts": entry["inserts"],
                            "disconnected_send_count": entry["disconnected_send_count"],
                            "downstream_unclaimed": entry["downstream_unclaimed"],
                            "wav": _rel_if_in_root(str(stem_wavs[entry["name"]]), root),
                            "frames": longest,
                            "duration_s": round(longest / meta["sample_rate"], 6),
                            "silence_added_frames": padded[entry["name"]],
                        }
                    aligned = bool(nt["sample_rate_equal"] and nt["channels_equal"])
                    record["checks"].append(
                        pipeline._check(
                            "STEMS_ALIGNMENT",
                            aligned,
                            f"sr_equal={nt['sample_rate_equal']}, ch_equal={nt['channels_equal']}, "
                            f"all stems {longest} frames, silence added to {sum(1 for n in padded.values() if n)}",
                        )
                    )
                    if nt["verdict"] == "matched":
                        nt_detail = (
                            f"matched (exact_null={nt['exact_null']}, residual_db={nt['residual_db']})"
                        )
                    elif nt["verdict"] == "cannot_match":
                        nt_detail = (
                            f"cannot_match (residual_db={nt['residual_db']}): "
                            + "; ".join(nt["reasons"])
                        )
                    else:
                        nt_detail = (
                            f"{nt['verdict']} (residual_db={nt['residual_db']}): "
                            + "; ".join(nt["reasons"])
                        )
                    record["checks"].append(pipeline._check("STEMS_NULL_TEST", bool(nt["passed"]), nt_detail))
                    # Guard: source FLP must remain byte-identical.
                    src_after = hashlib.sha256(source.read_bytes()).hexdigest()
                    if src_after != record["project_sha256"]:
                        record["checks"].append(
                            pipeline._check("SOURCE_UNCHANGED", False, "source FLP changed during stem render")
                        )

            if not stem_failed:
                failed = any(not check["passed"] for check in record["checks"]) or "comparison_error" in record
                record = pipeline._finish(record, run_dir, "needs_attention" if failed else "ok")
    except (RuntimeError, TypeError, ValueError, OSError, ImportError) as exc:
        return _error("RUN_ERROR", redact.paths(f"{type(exc).__name__}: {exc}", root))
    result = {"ok": record["status"] == "ok", "status": record["status"],
              "run_dir": run_dir.relative_to(root).as_posix(), "record": record,
              "note": "measurements of the render, not an audition"}
    if record.get("master_effects") is False:
        result["note"] = ("with stems the mix is rendered WITHOUT the effects of the Master, so that the stems add up to it: it is "
                          "quieter than the song and may clip. For the finished song render without stems. " + result["note"].capitalize())
    return limits.limit(result, max_chars, "the full record is in run.json inside run_dir", field="record")


def music_measure(path: str, bpm: float, bars: int, *, root: Path | None = None) -> dict:
    """Per-bar measurement of a WAV that resolves inside the workspace root."""
    root = (Path(root) if root else WORKSPACE_ROOT).resolve()
    if not isinstance(path, str) or not path:
        return _error("INVALID_ARGUMENT", "path must be a non-empty string")
    if isinstance(bpm, bool) or not isinstance(bpm, (int, float)) or not math.isfinite(bpm) or bpm <= 0:
        return _error("INVALID_ARGUMENT", "bpm must be a positive number")
    if isinstance(bars, bool) or not isinstance(bars, int) or bars < 1:
        return _error("INVALID_ARGUMENT", "bars must be a positive integer")
    target = Path(path)
    target = (target if target.is_absolute() else root / target).resolve()
    if not target.is_relative_to(root):
        return _error("PATH_OUTSIDE_WORKSPACE", f"{path} resolves outside the workspace root")
    if not target.is_file():
        return _error("FILE_NOT_FOUND", f"{path} is not a file")
    try:
        return {"ok": True, "measurement": measure.measure_wav(target, bpm, bars)}
    except (RuntimeError, OSError, ValueError, TypeError) as exc:
        return _error("MEASURE_FAILED", f"{type(exc).__name__}: {exc}")


def kb(action: str, query_or_id: str = "", offset: int = 0, limit: int | None = None, base: str | None = None) -> dict:
    """Search the knowledge base (``search``) or read one chapter by its path (``read``), paged by characters
    (``offset``, ``limit``; default page 20000, the result says ``next_offset`` when more follows). For ``search``
    ``limit`` is the number of hits (default 8, max 50) and the result says ``total_matches``."""
    from . import bases
    if action not in ("search", "read", "bases", "open"):
        return _error("INVALID_ARGUMENT", "action must be 'search', 'read', 'bases' or 'open'")
    try:
        if action == "bases":
            found = {"bases": bases.listing(), "how": "kb(action='open', query_or_id='<base>') before you work in that style; no base: guide(task='build_style_base')"}
        elif action == "open":
            found = bases.opened(query_or_id)
        elif action == "search":
            found = knowledge.kb_search(query_or_id, limit, base)
        else:
            found = knowledge.kb_read(query_or_id, None, offset, limit)
    except bases.BaseError as exc:
        return _error(exc.code, str(exc), **exc.extra)
    except knowledge.KbError as exc:
        return _error("KB_ERROR", str(exc), **exc.extra)
    except (ValueError, OSError) as exc:
        return _error("KB_ERROR", str(exc))
    return {"ok": True, **found}


def kb_note(request: dict) -> dict:
    """Write into the user's own bases of knowledge: ``request["action"]`` is create, card, add or status (fl_studio/bases.py)."""
    from . import bases
    if not isinstance(request, dict):
        return _error("INVALID_ARGUMENT", "request must be an object")
    operations = {op.command: op for op in registry.operations() if op.tool == "kb_note"}
    action = request.get("action")
    operation = operations.get(action) if isinstance(action, str) else None
    if operation is None:
        return _error("UNKNOWN_ACTION", f"unknown action {str(action)[:80]!r}", actions=sorted(operations))
    args = {key: value for key, value in request.items() if key != "action"}
    violation = _validate_args(args, operation.args)
    if violation:
        path, message = violation
        return _error(argspec.violation_code(operation.args, path), f"{path}: {message}", path=path)
    try:
        registry.select_route(operation.name)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    try:
        return {"ok": True, "action": action, **bases.note(action, **args)}
    except bases.BaseError as exc:
        return _error(exc.code, str(exc), **exc.extra)


# ------------------------------------------------------------------ fl_state (live reads, MIDI bridge)

_STATE_PREFIX = "fl.state."
_default_bridge: _midi_provider.MidiBridge | None = None
_default_bridge_lock = threading.Lock()


def _get_default_bridge() -> _midi_provider.MidiBridge:
    """The process-wide bridge, created on first use; creating it opens no port."""
    global _default_bridge
    with _default_bridge_lock:
        if _default_bridge is None:
            _default_bridge = _midi_provider.MidiBridge()
        return _default_bridge


def _state_operations() -> dict[str, registry.Operation]:
    return {op.name[len(_STATE_PREFIX):]: op for op in registry.operations() if op.name.startswith(_STATE_PREFIX)}


_check_arg = argspec.check_arg  # shared with fl_studio.write
_validate_args = argspec.validate_args


def _narrow_hint(operation: registry.Operation, what: str) -> str:
    """How to get less (or more) of ``what``, from the operation's own argument specs; nothing is invented."""
    names = []
    for name, spec in operation.args.items():
        bounds = f" {spec['min']}..{spec['max']}" if "min" in spec and "max" in spec else ""
        names.append(f"{name}{bounds}")
    narrow = (f"narrow it with the scope's own args ({', '.join(names)}) or " if names
              else "this scope takes no narrowing args; ")
    return (f"{what} is larger than max_chars: {narrow}raise max_chars (up to {limits.MAX_MAX_CHARS}); "
            "the first items are shown, 'omitted' says how many are left")


def _script_outdated_proof(message: str, command: str, live_bridge: _midi_provider.MidiBridge) -> bool:
    """Proof that the running script is older than the catalogued one: the dispatch gate's refusal text for an
    unknown command, or a reported source hash outside write_rules.accepted_source_hashes(). A "project is loading"
    refusal alone is neither (it is a normal refused/busy result)."""
    if _midi_provider.unknown_command_refusal(message, command):
        return True
    try:
        reported = live_bridge.read("ping")["session"].get("bridge_source_sha256")
    except Exception:  # noqa: BLE001 - no answer is no proof
        return False
    return isinstance(reported, str) and bool(reported) and reported not in write_rules.accepted_source_hashes()


_COLOR_SCOPES = frozenset({"mixer", "mixer_track", "channels", "channel", "patterns", "playlist", "playlist_track"})


def _add_write_ready_fields(scope: str, data: object) -> object:
    """Add write-ready values (``loop_mode_name``, ``color_rgb``, one track's ``mixer_target`` guard) without altering raw FL values."""
    if scope == "project" and isinstance(data, dict):
        mode = data.get("loop_mode")
        if type(mode) is int and mode in (0, 1) and "loop_mode_name" not in data:
            return {**data, "loop_mode_name": "pattern" if mode == 0 else "song"}
        return data
    if scope not in _COLOR_SCOPES:
        return data

    def enrich(value: object) -> object:
        if isinstance(value, list):
            return [enrich(item) for item in value]
        if isinstance(value, dict):
            out = {key: enrich(item) for key, item in value.items()}
            if "color_rgb" not in out:
                for key in ("color", "color_rgba"):
                    raw = value.get(key)
                    if type(raw) is int:
                        out["color_rgb"] = raw & 0xFFFFFF
                        break
            return out
        return value

    out = enrich(data)
    if scope == "mixer_track" and isinstance(out, dict) and "mixer_target" not in out \
            and type(data.get("index")) is int and isinstance(data.get("name"), str) and type(data.get("color")) is int:
        out["mixer_target"] = {"track_index": data["index"], "name": data["name"], "color_rgba": data["color"] & 0xFFFFFFFF}
    return out


def fl_state(scope: str, args: dict | None = None, max_chars: int | None = limits.DEFAULT_MAX_CHARS, *,
             bridge: midi.MidiBridge | None = None, predicates: registry.Predicates | None = None,
             diagnoser: Callable[..., dict] | None = None) -> dict:
    """Read FL Studio state through the MIDI bridge. Reads only; nothing here can write.

    Returns ``{"ok": True, "scope", "result", "session", "route"}`` where ``result`` is the bridge's
    own JSON. Failures are ``{"ok": False, "code", "message"}``; a bridge failure also carries
    ``outcome`` ("refused" | "failed" | "unknown") and is never retried here. A result larger than ``max_chars``
    (default 20000) comes back as a structured view with ``truncated: true`` and a hint (see fl_studio.limits).
    A failed ``scope="connection"`` also carries ``diagnosis``: the checks, the likely cause and the next step
    (see fl_studio.diagnose; it opens no port and sends nothing).
    """
    def failure(code: str, message: str, **extra) -> dict:
        if scope == "connection":
            extra["diagnosis"] = (diagnoser or diagnose.diagnose)(code)
        return _error(code, message, **extra)

    reason = None if max_chars is None else limits.check_max_chars(max_chars)
    if reason:
        return _error("INVALID_ARGUMENT", reason, path="max_chars")
    operations = _state_operations()
    operation = operations.get(scope) if isinstance(scope, str) else None
    if operation is None:
        return _error("UNKNOWN_SCOPE", f"unknown scope {str(scope)[:80]!r}", scopes=sorted(operations))
    args = {} if args is None else args
    violation = _validate_args(args, operation.args)
    if violation:
        path, message = violation
        return _error("INVALID_ARGUMENT", f"{path}: {message}", path=path)
    try:
        route = registry.select_route(operation.name, predicates=predicates)
    except registry.NoRoute as exc:
        return failure("NO_ROUTE", str(exc), unmet=exc.unmet)
    try:
        answer = (bridge or _get_default_bridge()).read(operation.command, args)
    except _midi_provider.BridgeError as exc:
        if (exc.code == "BRIDGE_REJECTED" and operation.command in _midi_provider.EXTENSION_READ_COMMANDS
                and _script_outdated_proof(exc.message, operation.command, bridge or _get_default_bridge())):
            return _error("BRIDGE_SCRIPT_OUTDATED",
                          f"the running bridge script does not know {operation.command!r}: FL still runs an older "
                          "installed copy of device_UniversalBridge.py. Install the current script and restart FL "
                          "(or reload the script); see docs/BRIDGE-INSTALL.md. Nothing was changed in FL.",
                          outcome="refused")
        return failure(exc.code, redact.paths(exc.message), outcome=exc.outcome)
    reply = {"ok": True, "scope": scope, "result": _add_write_ready_fields(scope, answer["result"]),
             "session": answer["session"],
             "route": {"provider": route.provider, "evidence": route.evidence}}
    if scope in ("connection", "project"):
        reply.update(_saved_by_itself((answer["session"] or {}).get("session_fingerprint")))
    if max_chars is None:  # internal callers (signature checks) need the whole result, never a view
        return reply
    return limits.limit(reply, max_chars, _narrow_hint(operation, f"scope {scope}"), field="result")


# ------------------------------------------------------------------ samples_find (Loopcloud catalogue, read-only)

_SAMPLES_PREFIX = "samples."
_default_catalogue: loopcloud.Catalogue | None = None
_default_catalogue_lock = threading.Lock()


def _get_default_catalogue() -> loopcloud.Catalogue:
    """The process-wide catalogue, created on first use; creating it reads no rows."""
    global _default_catalogue
    with _default_catalogue_lock:
        if _default_catalogue is None:
            _default_catalogue = loopcloud.Catalogue(**loopcloud.default_config())
        return _default_catalogue


def samples_find(query: dict, *, catalogue: loopcloud.Catalogue | None = None,
                 predicates: registry.Predicates | None = None) -> dict:
    """Query the local Loopcloud catalogue. ``query["action"]``: find, similar, details, tags or stats.

    The other keys are the arguments of the matching Loopcloud operation (see docs/TOOLS.md); unknown
    keys are refused. Result: ``{"ok": True, "action", "result", "route"}``.
    """
    if not isinstance(query, dict):
        return _error("INVALID_ARGUMENT", "query must be an object")
    action = query.get("action")
    operations = {op.command: op for op in registry.operations() if op.name.startswith(_SAMPLES_PREFIX)}
    operation = operations.get(action) if isinstance(action, str) else None
    if operation is None:
        return _error("UNKNOWN_ACTION", f"unknown action {str(action)[:80]!r}", actions=sorted(operations))
    args = {key: value for key, value in query.items() if key not in ("action", "max_chars")}
    max_chars = query.get("max_chars", limits.DEFAULT_MAX_CHARS)
    reason = limits.check_max_chars(max_chars)
    if reason:
        return _error("INVALID_ARGUMENT", reason, path="max_chars")
    violation = _validate_args(args, operation.args)
    if violation:
        path, message = violation
        return _error("INVALID_ARGUMENT", f"{path}: {message}", path=path)
    try:
        route = registry.select_route(operation.name, predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    try:
        source = None if action == "splice" else catalogue or _get_default_catalogue()
        if action == "splice":
            library = splice.default_catalogue()
            result = {**library.find(**args), "library": {key: library.stats()[key] for key in ("total_items", "downloaded")}}
        elif action == "find":
            result = source.search(**args)
        elif action == "similar":
            result = source.similar(args.pop("id"), **args)
        elif action == "details":
            result = source.details(args["id"])
        elif action == "tags":
            result = source.tag_values(args.get("category"))
        elif action == "packs":
            result = source.packs(**args)
        else:
            result = source.stats()
    except ValueError as exc:
        return _error("INVALID_ARGUMENT", str(exc))
    except (RuntimeError, OSError, TimeoutError, sqlite3.Error, ElementTree.ParseError) as exc:
        if action == "splice" and not isinstance(exc, FileNotFoundError):        # its path holds the name of the user's Splice account
            return _error("CATALOGUE_ERROR", f"{type(exc).__name__}: the Splice library could not be read")
        return _error("CATALOGUE_ERROR", redact.paths(f"{type(exc).__name__}: {exc}"))
    reply = {"ok": True, "action": action, "result": result,
             "route": {"provider": route.provider, "evidence": route.evidence}}
    return limits.limit(reply, max_chars, "more results exist than fit in max_chars: lower limit, add filters "
                        "(query, genre, instrument, tags, bpm) or raise max_chars; 'omitted' says how many are left",
                        field="result")


# ------------------------------------------------------------------ audio_prepare (new WAV files only)

PREPARED_DIR = ("projects", "_prepared")


def _prepared_output_dir(root: Path, requested: object, source: Path, now: datetime) -> Path | tuple[str, str]:
    """Output folder inside the workspace: the caller's, or a fresh projects/_prepared/<source>-<stamp>."""
    if requested is None:
        base = root.joinpath(*PREPARED_DIR) / f"{slugify(source.stem)}-{now.strftime('%Y%m%dT%H%M%S')}"
        folder = base
        for attempt in range(2, 100):
            if not folder.exists():
                if not folder.resolve().is_relative_to(root):   # projects/_prepared may be a junction
                    return ("PATH_OUTSIDE_WORKSPACE", "the default output folder resolves outside the workspace root")
                return folder
            folder = base.with_name(f"{base.name}-{attempt}")
        return ("OUTPUT_EXISTS", f"no free output folder next to {base.name}")
    if not isinstance(requested, str) or not requested:
        return ("INVALID_ARGUMENT", "output_dir must be a non-empty string")
    folder = Path(requested)
    folder = (folder if folder.is_absolute() else root / folder).resolve()
    if not folder.is_relative_to(root):
        return ("PATH_OUTSIDE_WORKSPACE", "output_dir resolves outside the workspace root")
    return folder


def _serum_preset(args: dict, root: Path) -> dict:
    """A changed copy of a Serum 2 preset in projects/serum-presets; its id works in plugin.add at once."""
    try:
        path, source, _name = preset_scan.locate_preset(args["source"], workspace_root=root)
        if source != serum_presets.SOURCE:
            return _error("INVALID_ARGUMENT", "source: the id of a Serum 2 preset (presets list, source serum2)", path="source")
        made = serum_edit.write(path, args["name"], args["changes"], root=root, description=args.get("description"))
    except preset_scan.PresetScanError as exc:
        return _error(exc.code, exc.message)
    except (SoundError, ValueError) as exc:
        return _error("INVALID_ARGUMENT", str(exc))
    except (OSError, KeyError, IndexError, TypeError) as exc:
        return _error("PREPARE_ERROR", f"the preset could not be written ({type(exc).__name__})")
    return {"ok": True, "action": "serum_preset", **made, "listened_to": False, "next": "load it with plugin.add and listen"}


def _fl_script(args: dict, root: Path, stamp: datetime) -> dict:
    """A script from a template, or the list of templates."""
    try:
        if "template" not in args:
            return {"ok": True, "action": "fl_script", **fl_scripts.list_templates(args.get("environment"))}
        where, template = args.get("environment"), args["template"]
        plan = fl_scripts.generate(where, template, args.get("params"))
        folder = _prepared_output_dir(root, args.get("output_dir"), Path(template), stamp)
        if isinstance(folder, tuple):
            return _error(*folder)
        made = fl_scripts.generate(where, template, args.get("params"), dry_run=False, root=root,
                                   output_path=str(folder / f"{template}{'.fst' if where == 'vfx' else '.pyscript'}"))
    except fl_scripts.ScriptError as exc:
        return _error(exc.code, exc.message)
    except OSError as exc:
        return _error("PREPARE_ERROR", f"the script could not be written ({type(exc).__name__})")
    return {"ok": True, "action": "fl_script", "environment": where, "template": template, "path": made["path"], "sha256": plan["sha256"],
            "install_hint": made["install_hint"], "next": "copy it there yourself (a preset loads with plugin.add), then run it in FL"}


def audio_prepare(request: dict, *, root: Path | None = None, now: Callable[[], datetime] | None = None,
                  predicates: registry.Predicates | None = None, listen_seams: dict[str, Any] | None = None) -> dict:
    """Prepare or slice a WAV into NEW files under the workspace. Sources are read-only, nothing is overwritten.

    ``request["action"]`` is ``prepare`` (tempo-adjust one fragment, needs FFmpeg), ``slice`` (cut
    regions) or ``normalize`` (peak-normalised copy of a short WAV; the source may also be written as
    the ``%FLStudioFactoryData%`` form. Output goes to ``output_dir`` (must resolve inside the workspace) or, by default, a new
    folder under projects/_prepared/.
    """
    if not isinstance(request, dict):
        return _error("INVALID_ARGUMENT", "request must be an object")
    action = request.get("action")
    actions = ["to_wav", "prepare", "slice", "normalize", "pitch", "straighten", "ab_pack", "listen", "separate", "separate_status", "reverse", "pack", "serum_preset", "fl_script"]
    if action not in actions:
        return _error("UNKNOWN_ACTION", f"unknown action {str(action)[:80]!r}", actions=actions)
    operation = next(op for op in registry.operations() if op.name == f"audio.{action}")
    args = {key: value for key, value in request.items() if key != "action"}
    violation = _validate_args(args, operation.args)
    if violation:
        path, message = violation
        return _error("INVALID_ARGUMENT", f"{path}: {message}", path=path)
    try:
        registry.select_route(operation.name, predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    root = (Path(root) if root else WORKSPACE_ROOT).resolve()
    if action == "pack":
        return _pack(args["run_dir"], root)
    if action == "serum_preset":
        return _serum_preset(args, root)
    if action == "fl_script":
        return _fl_script(args, root, (now or (lambda: datetime.now(timezone.utc)))())
    if action == "ab_pack":
        return _ab_pack(args, root, (now or (lambda: datetime.now(timezone.utc)))())
    if action == "listen":
        return _listen(args, root, (now or (lambda: datetime.now(timezone.utc)))(), **(listen_seams or {}))
    if action == "separate_status":
        return _separate_status(args["job"], float(args.get("wait_s", 0)), root)
    source = _resolve_audio_source(args["source"], root)
    if isinstance(source, dict):
        return source
    stamp = (now or (lambda: datetime.now(timezone.utc)))()
    folder = _prepared_output_dir(root, args.pop("output_dir", None), source, stamp)
    if isinstance(folder, tuple):
        return _error(*folder)
    if action == "separate":
        return _separate(args, source, folder, root)
    produced = {"to_wav": "converted.wav", "prepare": "prepared.wav", "slice": "slices", "normalize": "normalized.wav",
                "pitch": "pitched.wav", "straighten": "straightened.wav", "reverse": "reversed.wav"}[action]
    if (folder / produced).exists():
        return _error("OUTPUT_EXISTS", "refusing to overwrite an existing output")
    args["source"] = str(source)
    try:
        if action != "to_wav" and sample_paths.ogg_payload(source) is not None:
            return _error("COMPRESSED_WAV", "this WAV holds Ogg Vorbis (an FL factory sample): make a plain copy with action to_wav first, "
                          "then use that copy as the source")
        if action == "to_wav":
            result = audio_prep.to_wav(args.pop("source"), folder, args.pop("max_seconds", audio_prep.MAX_TO_WAV_SECONDS))
        elif action == "prepare":
            result = audio_prep.prepare(args.pop("source"), args.pop("source_bpm"), args.pop("target_bpm"),
                                        args.pop("start_s"), args.pop("end_s"), folder, **args)
        elif action == "pitch":
            result = audio_warp.pitch_shift(args.pop("source"), folder, args.pop("semitones"), **args)
        elif action == "straighten":
            result = audio_warp.straighten(args.pop("source"), folder, args.pop("beats"), args.pop("target_bpm"), **args)
        elif action == "normalize":
            result = audio_prep.normalize_copy(args.pop("source"), folder, args.pop("peak_dbfs", -1.0))
        elif action == "reverse":
            result = audio_prep.reverse_wav(args.pop("source"), folder,
                                            start_s=args.pop("start_s", None), end_s=args.pop("end_s", None))
        else:
            result = audio_prep.slice_wav(args.pop("source"), args.pop("regions"), folder, **args)
    except FileExistsError as exc:
        return _error("OUTPUT_EXISTS", str(exc))
    except FileNotFoundError:
        return _error("FILE_NOT_FOUND", "source is not a file")
    except (ValueError, TypeError) as exc:
        return _error("AUDIO_PREPARE_REJECTED", str(exc))
    except (RuntimeError, OSError) as exc:
        return _error("AUDIO_PREPARE_FAILED", redact.paths(f"{type(exc).__name__}: {exc}", root))
    return {"ok": True, "action": action, "result": result}


def _separate(args: dict, source: Path, folder: Path, root: Path) -> dict:
    """Start a stem separation in the background and wait a little for it (docs/TOOLS.md, audio_prepare separate)."""
    try:
        begun = separate.start(source, folder, root, args.get("split", "vocals"), float(args.get("start_s", 0)), args.get("end_s"))
    except separate.SeparateError as exc:
        return _error(exc.code, exc.message, **exc.more)
    except FileExistsError:
        return _error("OUTPUT_EXISTS", "the output folder exists already; give a new one")
    except OSError as exc:
        return _error("AUDIO_PREPARE_FAILED", redact.paths(f"{type(exc).__name__}: {exc}", root))
    answer = _separate_status(folder.relative_to(root).as_posix(), float(args.get("wait_s", 40)), root)
    if answer["ok"]:
        answer = {**answer, "action": "separate", "result": {**answer["result"], **begun}}
    return answer


def _separate_status(job: str, wait_s: float, root: Path) -> dict:
    folder = (root / job).resolve()
    if not folder.is_relative_to(root):
        return _error("PATH_OUTSIDE_WORKSPACE", "job resolves outside the workspace root")
    try:
        state = separate.read(folder, root, wait_s)
    except separate.SeparateError as exc:
        return _error(exc.code, exc.message, **exc.more)
    name = folder.relative_to(root).as_posix()
    if state["status"] == "failed":
        return _error(state.get("code", "SEPARATION_FAILED"), redact.paths(str(state.get("message")), root), job=name)
    result = {**state, "job": name}
    if state["status"] == "running":
        result["next"] = "Not done yet. Call audio_prepare separate_status with this job and wait_s 40 until status is done."
    else:
        result["stems"] = {stem: {**row, "file": f"{name}/{row['file']}"} for stem, row in state["stems"].items()}
        result["next"] = ("All stems start at the start of the chosen part, so they stay in time with each other. Give every stem the same "
                          "treatment (audio_prepare prepare with the same start_s, end_s and tempo), then put them on the playlist with "
                          "fl_edit_project audio_clips. A model made these files: some sound of the other stems remains.")
    return {"ok": True, "action": "separate_status", "result": result}


def _resolve_audio_source(raw: str, root: Path) -> Path | dict:
    prefix = sample_paths.FACTORY_TOKEN.upper()
    if raw.upper().startswith(prefix + "\\") or raw.upper().startswith(prefix + "/"):
        factory = sample_paths.factory_root()
        candidate = factory / PureWindowsPath(raw[len(sample_paths.FACTORY_TOKEN) + 1:])
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            return _error("FILE_NOT_FOUND", "source is not a file below the FL factory-data root")
        if not resolved.is_file() or not resolved.is_relative_to(factory.resolve()):
            return _error("FILE_NOT_FOUND", "source is not a file below the FL factory-data root")
        return resolved
    source = Path(raw)
    source = source if source.is_absolute() else root / source
    if not source.is_file():
        return _error("FILE_NOT_FOUND", "source is not a file")
    return source.resolve()


def _listen(args: dict, root: Path, stamp: datetime, *, process_ids: Callable[[], list[int]] | None = None,
            **seams: Any) -> dict:
    """Record the running FL into a new listen.wav and measure it (docs/TOOLS.md, audio_prepare listen)."""
    folder = _prepared_output_dir(root, args.get("output_dir"), Path("listen"), stamp)
    if isinstance(folder, tuple):
        return _error(*folder)
    try:
        result = fl_listen.listen(folder / "listen.wav", float(args["seconds"]),
                                  process_ids=process_ids or fl_window.fl_process_ids, **seams)
    except FileExistsError:
        return _error("OUTPUT_EXISTS", "refusing to overwrite an existing output")
    except fl_listen.ListenError as exc:
        return _error(exc.code, redact.paths(exc.message, root))
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        return _error("LISTEN_FAILED", redact.paths(f"{type(exc).__name__}: {exc}", root))
    result["path"] = (folder / "listen.wav").relative_to(root).as_posix()
    if args.get("measure", True) and not result["silent"]:
        measured = audio_analyze({"action": "loudness", "path": result["path"]}, root=root)
        result["measurement"] = ({key: value for key, value in measured["result"].items() if key != "file"}
                                 if measured.get("ok") else measured)
        peak = (result["measurement"].get("loudness") or {}).get("sample_peak_db")
        if isinstance(peak, (int, float)) and peak >= -0.3:
            result["warnings"].append("The sound reaches the ceiling of the output: it may be clipped there, and how far it "
                                      "goes over is not visible. Lower the master, listen again and add the difference.")
    return {"ok": True, "action": "listen", "result": result}


def _pack(run_dir: str, root: Path) -> dict:
    from .music import pack
    folder = Path(run_dir)
    folder = (folder if folder.is_absolute() else root / folder).resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():
        return _error("FILE_NOT_FOUND", "run_dir must be a run folder in the workspace (run_dir in the answer of music_run)")
    try:
        return {"ok": True, "action": "pack", "result": pack.make(folder, root)}
    except pack.PackError as exc:
        return _error(exc.code, exc.message)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        return _error("PACK_ERROR", redact.paths(f"{type(exc).__name__}: {exc}", root))


def _ab_pack(args: dict, root: Path, stamp: datetime) -> dict:
    sources: list[Path] = []
    for item in args["sources"]:
        resolved = _resolve_audio_source(item, root)
        if isinstance(resolved, dict):
            return _error("FILE_NOT_FOUND", "every entry of sources must be a file")
        sources.append(resolved)
    if not sources:
        return _error("FILE_NOT_FOUND", "every entry of sources must be a file")
    # a neutral default name: the folder must not tell which source is inside
    folder = _prepared_output_dir(root, args.get("output_dir"), Path("ab-pack"), stamp)
    if isinstance(folder, tuple):
        return _error(*folder)
    try:
        result = audio_prep.ab_pack(sources, folder)
    except FileExistsError:
        return _error("OUTPUT_EXISTS", "the output folder exists already; give a new one")
    except (ValueError, TypeError) as exc:
        return _error("AUDIO_PREPARE_REJECTED", str(exc))
    except (RuntimeError, OSError) as exc:
        return _error("AUDIO_PREPARE_FAILED", type(exc).__name__)   # the text of an OSError names files
    return {"ok": True, "action": "ab_pack", "result": result}


# ------------------------------------------------------------------ guarded writes (docs/WRITE-OPERATIONS.md)

_default_writer: write.GuardedWriter | None = None
_default_writer_lock = threading.Lock()


def _get_default_writer() -> write.GuardedWriter:
    """The process-wide writer on the default bridge; creating it opens no port."""
    global _default_writer
    with _default_writer_lock:
        if _default_writer is None:
            _default_writer = write.GuardedWriter(_get_default_bridge(), workspace=WORKSPACE_ROOT)
        return _default_writer


def _tool_receipt(tool: str, operation: object, args: object, session_fingerprint: object,
                  expected_before: object, writer: write.GuardedWriter | None) -> dict:
    """Run one operation of ``tool`` (short name such as ``mixer.volume_db``) through the writer."""
    return (writer or _get_default_writer()).write(
        operation if isinstance(operation, str) else "", args, session_fingerprint, expected_before, tool=tool)


def _listen_long(seconds: float, during: Callable[[], None], root: Path | None = None) -> dict:
    """Stream FL's output directly to disk for ``song.check`` while ``during()`` plays the song.

    Keeps ``audio_prepare listen``'s 1..60 s cap untouched.
    """
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not (1.0 <= float(seconds) <= song_check.MAX_RECORDING_S):
        return _error("INVALID_ARGUMENT", f"seconds must be within 1..{song_check.MAX_RECORDING_S:g}")
    ws = (Path(root) if root else WORKSPACE_ROOT).resolve()
    folder = _prepared_output_dir(ws, None, Path("song-check"), datetime.now(timezone.utc))
    if isinstance(folder, tuple):
        return _error(*folder)
    try:
        result = fl_listen.listen_during(folder / "song.wav", float(seconds), during, process_ids=fl_window.fl_process_ids)
    except FileExistsError:
        return _error("OUTPUT_EXISTS", "refusing to overwrite an existing output")
    except fl_listen.ListenError as exc:
        return _error(exc.code, redact.paths(exc.message, ws))
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        return _error("LISTEN_FAILED", redact.paths(f"{type(exc).__name__}: {exc}", ws))
    result["path"] = (folder / "song.wav").relative_to(ws).as_posix()
    return {"ok": True, "action": "listen", "result": result}


def fl_set(operation: str, args: dict, session_fingerprint: str, expected_before: dict | None = None, *,
           writer: write.GuardedWriter | None = None, listen: Callable[[float], dict] | None = None,
           root: Path | None = None, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Mixer, channel and plug-in writes. Returns the receipt; see docs/WRITE-OPERATIONS.md.

    ``channel.solo_safe`` (args channel, soloed; no expected_before) is the composite solo that restores the
    other channels' mute states on un-solo (fl_studio.composite). ``automation.record`` (args target_kind, target_index,
    property, values [{value_normalized, wait_s}], restore_initial; expected_before {value}) records automation values
    while FL plays, the order proven live, with the cleanup (fl_studio.composite)."""
    if operation == composite.OPERATION_SHORT:
        return composite.solo_safe_call(args, session_fingerprint, expected_before, writer or _get_default_writer())
    if operation == composite.AUTOMATION_SHORT:
        return composite.automation_record_call(args, session_fingerprint, expected_before,
                                                writer or _get_default_writer())
    if operation == composite.NOTES_SHORT:
        return composite.notes_record_call(args, session_fingerprint, expected_before,
                                           writer or _get_default_writer())
    if operation == piano_roll.SHORT:   # notes in place, through a Piano Roll script; docs/TOOLS.md
        return piano_roll.call(args, session_fingerprint, expected_before, writer or _get_default_writer())
    if operation == "channel.rec_param" and writer is None and isinstance(args, dict) and args.get("param") == "stretch_time":
        rows = (fl_state("channels").get("result") or {}).get("channels") or []
        if any(row.get("index") == args.get("channel") and row.get("type") == 2 for row in rows):      # 2: a channel with a plug-in
            return _error("NOT_A_SAMPLE_CHANNEL", "stretch_time works on sample channels; FL ignores it on an instrument plug-in. Nothing was sent.",
                          operation="channel.rec_param", outcome="refused")
    if operation in plugin_add.OPERATIONS:   # effect, instrument, sample or sidechain into the open project; docs/TOOLS.md
        return plugin_add.call(args, session_fingerprint, expected_before, writer or _get_default_writer(), operation=operation,
                               catalogue=_get_default_catalogue)
    if operation == playlist_clips.SHORT:   # pattern clips on the open Playlist; docs/TOOLS.md
        writer = writer or _get_default_writer()
        return playlist_clips.call(args, session_fingerprint, expected_before, writer,
                                   lambda: _save_and_look(writer, session_fingerprint, None, None, fl_window.open_file, time.sleep), fl_window.open_file, fl_front.Front(writer.state_dir), WORKSPACE_ROOT)
    if operation == channel_listen.SHORT:   # solo, play, listen, stop, un-solo; docs/TOOLS.md
        return channel_listen.call(args, session_fingerprint, expected_before, writer or _get_default_writer(),
                                   listen or (lambda seconds: audio_prepare({"action": "listen", "seconds": seconds})))
    if operation == master_loop.SHORT:   # plays a passage and listens, up to six times; docs/TOOLS.md
        return master_loop.call(args, session_fingerprint, expected_before, writer or _get_default_writer(),
                                listen or (lambda seconds: audio_prepare({"action": "listen", "seconds": seconds})))
    if operation == master_tone.SHORT:   # nudges Master EQ 2 band gains toward reference balance; docs/TOOLS.md
        return master_tone.call(args, session_fingerprint, expected_before, writer or _get_default_writer(),
                                listen or (lambda seconds: audio_prepare({"action": "listen", "seconds": seconds},
                                                                         root=root)),
                                workspace=root or WORKSPACE_ROOT)
    if operation == song_check.SHORT:   # plays Song mode and measures whole song + sections; docs/TOOLS.md
        return song_check.call(args, session_fingerprint, expected_before, writer or _get_default_writer(),
                               listen or (lambda seconds, during: _listen_long(seconds, during, root)),
                               workspace=root or WORKSPACE_ROOT, sleep=sleep)
    return _tool_receipt("fl_set", operation, args, session_fingerprint, expected_before, writer)


def fl_open_project(path: str, session_fingerprint: str | None = None, allow_start: bool = False, *,
                    root: Path | None = None, writer: write.GuardedWriter | None = None,
                    bridge: _midi_provider.MidiBridge | None = None, runner: Callable[[list[str]], Any] | None = None,
                    sleep: Callable[[float], None] | None = None, clock: Callable[[], float] | None = None,
                    fl_running: Callable[[], bool] | None = None, find_exe: Callable[[], Path | None] | None = None,
                    predicates: registry.Predicates | None = None, poll_interval_s: float = 2.0,
                    poll_timeout_s: float = 180.0) -> dict:
    """Open a saved FLP (inside the workspace) in FL by starting FL's executable with the file.

    While FL runs it needs the observed ``session_fingerprint`` and refuses (PROJECT_DIRTY, TRANSPORT_BUSY,
    SESSION_CHANGED, WRITES_LATCHED) unless the live project is clean and idle; FL not running needs
    ``allow_start=true``. After the launch it waits (every 2 s, up to 180 s) for the session fingerprint to
    change and compares the loaded project with the file. An unobserved load latches all writes.
    """
    try:
        registry.select_route("fl.project.open", predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    writer = writer or _get_default_writer()
    blocked = _dialog_open(writer)
    if blocked:
        return blocked
    live_bridge = bridge or writer.bridge
    return open_project.open_project(
        path, session_fingerprint, allow_start, root=(Path(root) if root else WORKSPACE_ROOT).resolve(),
        writer=writer, state=lambda scope: fl_state(scope, None, None, bridge=live_bridge, predicates=predicates),
        runner=runner or launcher.launch, find_exe=find_exe or launcher.find_fl_executable,
        fl_running=fl_running or render.fl_is_running, sleep=sleep, clock=clock,
        poll_interval_s=poll_interval_s, poll_timeout_s=poll_timeout_s)


def fl_edit_project(request: dict, session_fingerprint: str, *, root: Path | None = None,
                    writer: write.GuardedWriter | None = None, bridge: _midi_provider.MidiBridge | None = None,
                    runner: Callable[[list[str]], Any] | None = None, sleep: Callable[[float], None] | None = None,
                    clock: Callable[[], float] | None = None, wall: Callable[[], float] | None = None,
                    now: Callable[[], datetime] | None = None, fl_running: Callable[[], bool] | None = None,
                    find_exe: Callable[[], Path | None] | None = None, predicates: registry.Predicates | None = None,
                    poll_interval_s: float = 2.0, poll_timeout_s: float = 180.0, save_timeout_s: float = 30.0,
                    save_poll_s: float = 0.5) -> dict:
    """Notes and playlist clips in the OPEN project (fl_studio.edit_loop, docs/EDIT-LOOP.md): save a new version,
    edit the saved file offline, open the edited file. ``request``: project_flp (the file open in FL), patterns
    [{id, channel_name, notes, replace_pattern?, name?}], clips [{pattern, track, bar_start, bars}],
    replace_playlist (default false), dry_run (default TRUE: offline plan only). A real run needs write mode ON, a
    quiet transport and a content signature that matches project_flp; the load at the end resets write mode."""
    try:
        registry.select_route("fl.project.edit_notes", predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    try:
        request = steps.expand_patterns(request)
    except steps.StepsError as exc:
        return _error("INVALID_STEPS", f"{exc.path}: {exc.message}", path=exc.path)
    request = automation_donor.expand(request, (Path(root) if root else WORKSPACE_ROOT).resolve())
    operation = next(op for op in registry.operations() if op.name == "fl.project.edit_notes")
    violation = _validate_args(request, operation.args) if isinstance(request, dict) else ("request", "must be an object")
    if violation:
        return _error("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}", path=violation[0])
    workspace = (Path(root) if root else WORKSPACE_ROOT).resolve()
    writer = writer or _get_default_writer()
    live_bridge = bridge or writer.bridge
    running = fl_running or render.fl_is_running
    exe_finder = find_exe or launcher.find_fl_executable

    def open_it(path: str, session: str) -> dict:
        return fl_open_project(path, session, False, root=workspace, writer=writer, bridge=live_bridge, runner=runner,
                               sleep=sleep, clock=clock, fl_running=running, find_exe=exe_finder,
                               predicates=predicates, poll_interval_s=poll_interval_s, poll_timeout_s=poll_timeout_s)

    return edit_loop.edit_project(
        request, session_fingerprint, root=workspace, writer=writer,
        state=lambda scope: fl_state(scope, None, None, bridge=live_bridge, predicates=predicates), open_fn=open_it,
        find_exe=exe_finder, fl_running=running, sleep=sleep, clock=clock, wall=wall, now=now,
        save_timeout_s=save_timeout_s, save_poll_s=save_poll_s)


def fl_patterns(operation: str, args: dict, session_fingerprint: str, expected_before: dict | None = None, *,
                writer: write.GuardedWriter | None = None) -> dict:
    """Pattern, playlist and step-sequencer writes. Returns the receipt."""
    return _tool_receipt("fl_patterns", operation, args, session_fingerprint, expected_before, writer)


def fl_transport(operation: str, args: dict, session_fingerprint: str, expected_before: dict | None = None, *,
                 writer: write.GuardedWriter | None = None) -> dict:
    """Transport, tempo, time signature and undo/redo. Returns the receipt."""
    return _tool_receipt("fl_transport", operation, args, session_fingerprint, expected_before, writer)


def fl_apply(steps: list, session_fingerprint: str, allow_unverifiable: bool = False, *,
             writer: write.GuardedWriter | None = None) -> dict:
    """Up to 32 writes of fl_set / fl_patterns / fl_transport, one at a time, stopped at the first doubt
    (fl_studio.batch)."""
    return batch.apply(steps, session_fingerprint, allow_unverifiable, writer or _get_default_writer())


def fl_write_mode(enabled: bool, session_fingerprint: str, *, writer: write.GuardedWriter | None = None) -> dict:
    """Switch the bridge's global write mode (never done implicitly); confirmed by a second ping."""
    return (writer or _get_default_writer()).set_write_mode(enabled, session_fingerprint)


def fl_write_ack(latch_id: str | None = None, *, writer: write.GuardedWriter | None = None) -> dict:
    """Clear the write latch with its id. Without an id: report the latch (if any) and change nothing."""
    writer = writer or _get_default_writer()
    if latch_id is None:
        latch = writer.latch()
        return {"ok": True, "latch": latch and {key: latch[key] for key in latch if key != "receipt"},
                "receipt": latch.get("receipt") if latch else None}
    return writer.ack(latch_id)


def _saved_path(result: object) -> str | None:
    """A saved .flp path the bridge result exposes (the current bridge does not), else None."""
    if isinstance(result, dict):
        for key in ("saved_path", "path", "flp_path", "file", "new_path"):
            value = result.get(key)
            if isinstance(value, str) and value.lower().endswith(".flp"):
                return value
    return None


def _content_check(receipt: dict, reference_flp: object, saved_flp: object) -> dict:
    """Compare the saved FLP with a reference FLP (flp.verify); null with the reason when it cannot be done."""
    saved = saved_flp if isinstance(saved_flp, str) else _saved_path(receipt.get("bridge_result"))
    if saved is None:
        return {"content_verified": None, "content_reason": "the bridge result does not expose the saved file's "
                "path and none was given as saved_flp; flp.verify needs a reference file and a saved file"}
    if not isinstance(reference_flp, str):
        return {"content_verified": None, "content_reason": "flp.verify compares two files; no reference_flp was given",
                "saved_flp": saved}
    try:
        comparison = flp_verify.compare_projects(reference_flp, saved)
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, IndexError) as exc:
        return {"content_verified": None, "content_reason": f"comparison not possible: {type(exc).__name__}: {exc}",
                "saved_flp": saved}
    return {"content_verified": bool(comparison["verified"]), "content_status": comparison["status"],
            "content_checks": comparison["checks"], "saved_flp": saved,
            "content_note": "semantic comparison of the saved file with the reference; not a listening test"}


def _dialog_open(writer: write.GuardedWriter) -> dict | None:
    """The refusal when the running FL shows a dialog: it would block FL until the user answers (3 minutes were lost live)."""
    if writer is _default_writer and fl_window.open_file().get("dialog"):
        return _error("FL_DIALOG_OPEN", "FL shows a dialog window and waits for the user; nothing was sent. Ask the user to close it.")
    return None


def _await_new_version(before: dict, look: Callable[[], dict], sleep: Callable[[float], None], seconds: float = 8.0) -> dict:
    """A saved new version always changes the file name in FL's title: ``saved_as``, or why it was not seen."""
    if not before:
        return {"saved_as": None, "saved_note": "FL's window was not looked at"}
    now: dict = {}
    for _ in range(int(seconds / 0.5)):
        now = look()
        if now.get("file") and now["file"] != before["file"]:
            return {"saved_as": now["file"], "saved_note": "in the same folder as the file that was open; use it as project_flp from now on"}
        if now.get("dialog"):
            return {"ok": False, "outcome": write.UNKNOWN, "code": "SAVE_DIALOG_OPEN", "saved_as": None,
                    "message": "NOT saved: FL opened a Save As window and waits. Ask the user to save or cancel there; do not call this "
                               "again and do not write to FL before it is closed."}
        sleep(0.5)
    shown = f"it still shows {now['file']}" if now.get("file") else "its window shows no project file"
    return {"ok": False, "outcome": write.UNKNOWN, "code": "SAVE_NOT_SEEN", "saved_as": None,
            "message": f"FL took the command, but {shown}: a new version is not confirmed. Do not repeat the save; ask the user to look in FL."}


def fl_save_version(session_fingerprint: str, reference_flp: str | None = None, saved_flp: str | None = None, *,
                    writer: write.GuardedWriter | None = None, look: Callable[[], dict] | None = None,
                    sleep: Callable[[float], None] = time.sleep) -> dict:
    """Save a new project version (never overwrites). After an applied save the saved file is compared with
    ``reference_flp`` when both files are known; otherwise ``content_verified`` is null with the reason."""
    writer = writer or _get_default_writer()
    look = look or (fl_window.open_file if writer is _default_writer else lambda: {})
    try:
        with writer.mutation():   # the save and the look at its result are one step: no other write in between
            return _save_and_look(writer, session_fingerprint, reference_flp, saved_flp, look, sleep)
    except write.MutationBusy as exc:
        return _error("BUSY", f"another mutation is in progress: {exc}")


def _save_and_look(writer: write.GuardedWriter, session_fingerprint: str, reference_flp: str | None, saved_flp: str | None,
                   look: Callable[[], dict], sleep: Callable[[float], None]) -> dict:
    before = look()
    for _ in range(3):   # a title can be unreadable for a moment
        if not before or before.get("file") or before.get("dialog"):
            break
        sleep(0.5)
        before = look()
    if before.get("dialog"):
        return _error("FL_DIALOG_OPEN", "FL shows a dialog window and waits for the user; nothing was sent. Ask the user to close it.")
    if before and not before.get("file"):
        return _error("OPEN_FILE_UNKNOWN", "It cannot be told which file is open: a second FL Studio runs, the project was never saved, or the window "
                      "title cannot be read. A save could not be confirmed, so nothing was sent.")
    # "Save new version" renames FL's active file: the record of the file fl_open_project requested is no longer
    # meaningful. Cleared BEFORE the send, whatever the writer then decides (a failing clear changes nothing).
    try:
        session_binding.clear(writer.state_dir)
    except Exception:  # noqa: BLE001 - invalidation must never change the outcome of the save
        pass
    receipt = writer.write("project.save_new_version", {}, session_fingerprint, None, tool="fl_save_version")
    if receipt.get("outcome") != write.APPLIED:
        return receipt
    receipt.update(_await_new_version(before, look, sleep))
    if receipt["outcome"] == write.UNKNOWN:
        receipt["latch_id"] = writer.latch_now(receipt, f"{receipt['code']}: {receipt['message']}")["latch_id"]
        return receipt
    receipt.update(_content_check(receipt, reference_flp, saved_flp))
    if receipt["content_verified"] is False:
        latch = writer.latch_now(receipt, "the saved file differs from the reference")
        receipt.update(ok=False, latch_id=latch["latch_id"])
    return receipt


def fl_save_project(session_fingerprint: str, project_flp: str, confirm_overwrite: bool = False, *,
                    root: Path | None = None, writer: write.GuardedWriter | None = None,
                    bridge: _midi_provider.MidiBridge | None = None, predicates: registry.Predicates | None = None,
                    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                    file_timeout_s: float = 10.0, window_proof: Callable[[str], dict] | None = None) -> dict:
    """DISABLED BY DESIGN: always refused through MCP (operation ``project.save`` is permanently non-selectable,
    disabled by design after a review). Use ``fl_save_version``, which never overwrites.

    Why: the session binding records the file the server OPENED, not the file FL has open now; a manual "Save as" to
    a same-named file in another folder inside the session changes the target without a trace and the save would
    overwrite it. The code below stays for in-process scratch-copy trials only (an evidence override that no MCP tool can pass).

    Plain save of the OPEN project: it OVERWRITES the project file (``fl_save_version`` never does).

    Only for an explicit user request to overwrite that file, never on the owner's project to clear an unexpected
    state (AGENTS.md rule 1). The host pins the file first (``project_flp`` must match the live project by content
    signature; FL exposes no project path and the bridge cannot tell an untitled project), ``confirm_overwrite`` must
    be true, write mode ON, unsaved changes present, transport idle. The receipt adds ``file_before`` / ``file_after``
    and ``file_changed``; a save the bridge reports as done while the file did not change latches writes.
    Logic: ``fl_studio.project_save``."""
    return project_save.save_project(
        session_fingerprint, project_flp, confirm_overwrite, root=root or WORKSPACE_ROOT,
        writer=writer or _get_default_writer(),
        state=lambda scope: fl_state(scope, None, None, bridge=bridge, predicates=predicates),
        sleep=sleep, clock=clock, file_timeout_s=file_timeout_s, window_proof=window_proof)


_keeper: keep_safe.Keeper | None = None


def keep_work_safe(root: Path | None = None) -> None:
    """For the server: from now on the open project is saved by itself after writes, the way the owner chose (off until then)."""
    global _keeper
    store = st.Store(root or WORKSPACE_ROOT)
    writer = _get_default_writer()

    def save(way: str, session: str) -> dict:
        if way == "main":
            version = re.search(r"v(\d{1,4})\.", str((fl_state("connection").get("session") or {}).get("fl_version")))
            return project_save.save_open_file(session, writer=writer, look=fl_window.open_file, copies=lambda: fl_copies.read(
                number=int(version[1]) if version else 0))      # the FL that runs, not the newest installed
        receipt = fl_save_version(session)
        return {**receipt, "open_file": receipt.get("saved_as")}

    _keeper = keep_safe.Keeper(store.after_changes, lambda scope: fl_state(scope, None, None), save, store.control / keep_safe.RECORD,
                               latched=writer.latch, alone=writer.mutation)
    writer.on_receipt = _keeper.touched


def _saving_notice() -> dict:
    """For ``guide``: how the open project is saved, and a warning when FL keeps no copies."""
    try:
        way, every = st.Store(WORKSPACE_ROOT).after_changes(), fl_copies.read()["every"]
    except Exception:  # noqa: BLE001 - a notice is never worth an error
        return {}
    found = {} if way == "off" else {"saved_by_itself": "a minute after your last change: " + (
        "a new version, so the open file gets a new name; fl_state('project') names it" if way == "version" else "the open file itself")}
    if every == "never":
        found["tell_the_user"] = ("FL Studio makes no copies of projects: unsaved work is lost when it closes unexpectedly. The user can "
                                  "turn them on in the settings window, page Saving, or in FL: Options > File settings.")
    return {"saving": found} if found else {}


def _saved_by_itself(session: str | None) -> dict:
    """For the model: the open file may have a new name since it looked."""
    if _keeper is None or not session:
        return {}
    seen = keep_safe.last(_keeper.record)
    return {"saved_by_itself": {key: seen.get(key) for key in ("time", "way", "ok", "code", "file")}} if seen.get("session") == session else {}


# ------------------------------------------------------------------ gopher_ask (accessibility-only panel)

_default_gopher: gopher.GopherPanel | None = None
_default_gopher_lock = threading.Lock()


def _get_default_gopher() -> gopher.GopherPanel:
    """The process-wide Gopher panel; an unknown action send latches the shared write stack."""
    global _default_gopher
    with _default_gopher_lock:
        if _default_gopher is None:
            _default_gopher = gopher.GopherPanel(
                on_unknown=lambda receipt, reason: _get_default_writer().latch_now(receipt, reason),
                write_latch=lambda: _get_default_writer().latch(),
                on_approval=lambda record: _get_default_writer().record(record),
                on_open_panel=lambda record: _get_default_writer().record(record),
                mutation_held=write.mutation_held,
                hold_mutation=lambda: _get_default_writer().mutation(5))
        return _default_gopher


def gopher_ask(request: dict, *, panel: gopher.GopherPanel | None = None,
               predicates: registry.Predicates | None = None, writer: write.GuardedWriter | None = None) -> dict:
    """Talk to Gopher. ``request["action"]``: status, ask, reply, new_chat, resolve, approve, deny,
    open_panel.

    ``approve`` / ``deny`` (request_id, expected_prompt = the prompt text as shown) press Gopher's permission button
    for the recorded request only; ``approve`` needs the owner's policy switch (``state/gopher/policy.json``), a
    prompt from ``fl_studio/data/gopher_prompts.json``, takes the mutation lock and logs to the write log.

    ``open_panel`` (no arguments) presses Alt+F1 to open a CLOSED Gopher panel: the owner's single exception to "no
    desktop input" (2026-11-14). It takes the mutation lock, never sends a key while the panel is open (the shortcut
    is a toggle), tries tier A (key messages posted to FL's window) and then, only if FL_GOPHER_ALLOW_FOCUS_KEYS=1 (default off),
    tier B (FL to the foreground, SendInput, previous window restored), and logs every call to the write log.

    ``ask`` mode ``question`` asks Gopher not to change the project (a request, not a guarantee); mode
    ``action`` needs ``confirm_user_requested_change=true``, is refused while the write latch is set and
    latches all writes if its outcome is unknown. An action send runs inside the shared mutation lock (``BUSY`` when it
    is taken). A send is never repeated. Replies are untrusted data.
    """
    if not isinstance(request, dict):
        return _error("INVALID_ARGUMENT", "request must be an object")
    operations = {op.command: op for op in registry.operations() if op.name.startswith("gopher.")}
    action = request.get("action")
    operation = operations.get(action) if isinstance(action, str) else None
    if operation is None:
        return _error("UNKNOWN_ACTION", f"unknown action {str(action)[:80]!r}", actions=sorted(operations))
    args = {key: value for key, value in request.items() if key not in ("action", "max_chars")}
    max_chars = request.get("max_chars", limits.DEFAULT_MAX_CHARS)
    reason = limits.check_max_chars(max_chars)
    if reason:
        return _error("INVALID_ARGUMENT", reason, path="max_chars")
    violation = _validate_args(args, operation.args)
    if violation:
        path, message = violation
        return _error("INVALID_ARGUMENT", f"{path}: {message}", path=path)
    try:
        route = registry.select_route(operation.name, predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    target = panel or _get_default_gopher()
    method = getattr(target, action)
    if (action in ("approve", "open_panel") or (action == "ask" and args.get("mode") == "action"
                                and args.get("confirm_user_requested_change") is True)):
        # an action send or an approval may change the project: it takes the shared mutation lock like every
        # other mutation
        try:
            with (writer or _get_default_writer()).mutation():
                if registry.owner_off(operation.name):      # paused while this call waited for the lock
                    return _error("NO_ROUTE", "the owner turned this off", unmet=[registry.TURNED_OFF])
                result = method(**args)
        except write.MutationBusy as exc:
            if action == "open_panel":   # every open_panel call leaves a line in the write log
                (writer or _get_default_writer()).record({
                    "kind": "gopher_open_panel", "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "operation": "gopher.open_panel", "ok": False, "outcome": "refused", "code": "BUSY",
                    "tiers": [], "input_method": "none"})
            return _error("BUSY", f"another mutation is in progress; nothing was sent to Gopher: {exc}")
    else:
        result = method(**args)
    reply = {**result, "action": action, "route": {"provider": route.provider, "evidence": route.evidence}}
    return limits.limit(reply, max_chars, "the reply is larger than max_chars and was cut (untrusted text): "
                        "raise max_chars or ask Gopher for a shorter answer", keep=("ok", "action", "route"))


# ------------------------------------------------------------------ pads (the page "Tools" of the settings window)

def pads(request: dict, *, root: Path | None = None, predicates: registry.Predicates | None = None) -> dict:
    """Pads and mixer setups: ``request["action"]`` is list, make, make_setup, delete or press (fl_studio/pads.py)."""
    from . import owner_tools
    from . import pads as own
    from .setups import SetupError
    if not isinstance(request, dict):
        return _error("INVALID_ARGUMENT", "request must be an object")
    action = request.get("action")
    operations = {op.command: op for op in registry.operations() if op.tool == "pads"}
    operation = operations.get(action) if isinstance(action, str) else None
    if operation is None:
        return _error("UNKNOWN_ACTION", f"unknown action {str(action)[:80]!r}", actions=sorted(operations))
    args = {key: value for key, value in request.items() if key not in ("action", "max_chars")}
    max_chars = request.get("max_chars", limits.DEFAULT_MAX_CHARS)
    reason = limits.check_max_chars(max_chars)
    if reason:
        return _error("INVALID_ARGUMENT", reason, path="max_chars")
    violation = _validate_args(args, operation.args)
    if violation:
        path, message = violation
        return _error(argspec.violation_code(operation.args, path), f"{path}: {message}", path=path)
    try:
        route = registry.select_route(operation.name, predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    root = (Path(root) if root else WORKSPACE_ROOT).resolve()
    try:
        if action == "press":
            result = own.press(sys.modules[__name__], root, args.pop("session_fingerprint"), **args)
            if not result.get("ok"):
                return {**result, "ok": False, "action": action, "next_step": "done: true means that a part is in the project. Read fl_state mixer, tell the user, do not press again blindly."}
        elif action == "list":
            result = own.listing(root)
        else:
            result = {"make": own.make, "make_setup": own.make_setup, "delete": own.delete}[action](root, **args)
    except (SetupError, owner_tools.Failed) as exc:
        return _error(exc.code, exc.message or exc.code)
    return limits.limit({"ok": True, "action": action, "result": result, "route": {"provider": route.provider, "evidence": route.evidence}}, max_chars,
                        "raise max_chars", field="result")


def settings(request: dict, *, root: Path | None = None) -> dict:
    """Ordinary settings of this program: ``request["action"]`` is list or set (fl_studio/own_settings.py)."""
    from . import own_settings
    from .control.store import StoreError
    if not isinstance(request, dict):
        return _error("INVALID_ARGUMENT", "request must be an object")
    operations = {op.command: op for op in registry.operations() if op.tool == "settings"}
    action = request.get("action")
    operation = operations.get(action) if isinstance(action, str) else None
    if operation is None:
        return _error("UNKNOWN_ACTION", f"unknown action {str(action)[:80]!r}", actions=sorted(operations))
    args = {key: value for key, value in request.items() if key != "action"}
    violation = _validate_args(args, operation.args)
    if violation:
        path, message = violation
        return _error(argspec.violation_code(operation.args, path), f"{path}: {message}", path=path)
    root = (Path(root) if root else WORKSPACE_ROOT).resolve()
    try:
        result = own_settings.listing(root) if action == "list" else own_settings.change(root, **args)
    except StoreError as exc:
        if exc.code == "owner_only":
            return _error("OWNER_ONLY", f"{exc.detail}: only the user changes this, in the settings window")
        return _error(f"SETTING_{exc.code.upper()}", exc.detail or exc.code)
    except OSError as exc:
        return _error("SETTING_WRITE_FAILED", type(exc).__name__)
    return {"ok": True, "action": action, "result": result, "route": {"provider": "files", "evidence": operation.routes[0].evidence}}


# ------------------------------------------------------------------ sound_bank (sounds/bank.json, docs/SOUND-BANK.md)

_BANK_PREFIX = "bank."
_BANK_MAX_IDS = 40


def _bank_row(entry: dict) -> dict:
    """One compact list row: no auditions' measurements, no source details."""
    done = [a for a in entry["auditions"] if a.get("status") == "ok" and a.get("preview")]
    return {"id": entry["id"], "name": entry["name"], "kind": entry["kind"], "roles": entry["proposed_roles"],
            "source": entry["source"]["type"], "status": entry["verdict"]["status"],
            "auditions": len(entry["auditions"]), "preview": done[-1]["preview"] if done else None}


def sound_bank(request: dict, *, root: Path | None = None, predicates: registry.Predicates | None = None,
               renderer: pipeline.Renderer | None = None, fl_running: Callable[[], bool] | None = None,
               analyser: Callable[[Path], dict] | None = None, ffmpeg: Any = True,
               now: Callable[[], datetime] | None = None) -> dict:
    """The sound bank: ``request["action"]`` is list, get, audition, verdict, pick, trial, answer or examples (docs/SOUND-BANK.md).

    ``verdict`` records only what the OWNER said after listening (``decided_by`` must be "owner", with his words);
    measurements and preset names are never a verdict. ``audition`` renders with FL closed and writes only under
    projects/_bank/ and to sounds/bank.json. Result: ``{"ok": True, "action", "result", "route"}``."""
    if not isinstance(request, dict):
        return _error("INVALID_ARGUMENT", "request must be an object")
    action = request.get("action")
    operations = {op.command: op for op in registry.operations() if op.name.startswith(_BANK_PREFIX)}
    operation = operations.get(action) if isinstance(action, str) else None
    if operation is None:
        return _error("UNKNOWN_ACTION", f"unknown action {str(action)[:80]!r}", actions=sorted(operations))
    args = {key: value for key, value in request.items() if key not in ("action", "max_chars")}
    max_chars = request.get("max_chars", limits.DEFAULT_MAX_CHARS)
    reason = limits.check_max_chars(max_chars)
    if reason:
        return _error("INVALID_ARGUMENT", reason, path="max_chars")
    violation = _validate_args(args, operation.args)
    if violation:
        path, message = violation
        return _error(argspec.violation_code(operation.args, path), f"{path}: {message}", path=path)
    try:
        route = registry.select_route(operation.name, predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    root = (Path(root) if root else WORKSPACE_ROOT).resolve()
    path = bank_store.default_path(root)
    try:
        result = _bank_action(action, args, root, path, renderer=renderer, fl_running=fl_running,
                              analyser=analyser, ffmpeg=ffmpeg, now=now, predicates=predicates)
    except bank_store.BankError as exc:
        return _error(exc.code, exc.message)
    except (OSError, ValueError) as exc:
        return _error("BANK_ERROR", f"{type(exc).__name__}: {exc}")
    reply = {"ok": True, "action": action, "result": result,
             "route": {"provider": route.provider, "evidence": route.evidence}}
    return limits.limit(reply, max_chars, "more rows than fit in max_chars: add filters (role, kind, status), "
                        "lower limit or raise max_chars; 'omitted' says how many are left", field="result")


def _bank_action(action: str, args: dict, root: Path, path: Path, *, predicates: registry.Predicates | None = None, **audition_kwargs: Any) -> dict:
    if action == "trial":
        check = None
        if "reference" in args:
            wanted = bank_trial.reference_card(args["reference"], root)
            check = lambda found: music_reference.compare(found, wanted)  # noqa: E731
        kept = {name: audition_kwargs[name] for name in ("renderer", "fl_running", "analyser", "now")}
        return bank_trial.make(args["plans"], root=root, run=lambda plan: music_run(plan, loop=True, root=root, predicates=predicates, **kept), check=check, genre=args.get("genre"),
                               several_differences=args.get("several_differences", False), fl_running=kept["fl_running"],
                               ffmpeg=audition_kwargs["ffmpeg"], now=kept["now"])
    if action == "answer":
        return bank_trial.answer(root, now=audition_kwargs["now"], **args)
    if action == "examples":
        return bank_trial.examples(root, **args)
    if action == "audition":
        ids = args["ids"]
        if not 1 <= len(ids) <= _BANK_MAX_IDS:
            raise bank_store.BankError("INVALID_ARGUMENT", f"ids: give 1..{_BANK_MAX_IDS} sound ids")
        return bank_audition.audition_batch(ids, root=root, **audition_kwargs)
    if action == "verdict":
        entry = bank_store.set_verdict(path, args["id"], args["status"], decided_by=args["decided_by"],
                                       roles=args.get("roles"), note=args.get("note", ""), quote=args.get("quote", ""))
        return {"id": entry["id"], "verdict": entry["verdict"], "history": len(entry["history"])}
    data = bank_store.load(path)
    if action == "get":
        entry = bank_store.find(data, args["id"])
        if entry is None:
            raise bank_store.BankError("UNKNOWN_SOUND", f"{args['id']!r} is not in the bank")
        return {"entry": entry}
    limit = args.get("limit", 200)
    if action == "pick":
        found = bank_store.pick(data, args["role"], args.get("include_untested", False))
        return {"role": args["role"], "count": len(found), "sounds": [_bank_row(e) | {"verdict_roles": e["verdict"]["roles"]}
                                                                    for e in found[:limit]],
                **({} if data["sounds"] else {"note": "The whole bank is empty, so do not ask for the other roles. Choose with samples_find and presets instead."})}
    found = bank_store.list_entries(data, role=args.get("role"), kind=args.get("kind"), status=args.get("status"))
    return {"count": len(found), "sounds": [_bank_row(e) for e in found[:limit]]}
