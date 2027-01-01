"""MusicPlan -> FLP -> WAV -> measurements -> run.json, in one call.

Standard library only (numpy for measuring; the vendored analyser is optional); the renderer, the FL
process check and the analyser are injectable. ``measurements.mix.analysis`` holds integrated LUFS, true
peak and loudness range when the analyser is importable, else nothing; a failure is ``analysis_error``.
Safety rules: writes only inside ``out_dir``, never touches the template,
never renders while FL runs, never retries a render, never overwrites files.

``levels`` in the record lists the applied channel volumes (role, channel, level, raw_before,
raw_after) of the mix; each stem keeps the same entries for its own role under ``flp.<name>.levels``.
``mixer_levels`` lists the applied mixer-insert volumes the same way (roles, insert, insert name, level,
raw_before, raw_after), stems under ``flp.<name>.mixer_levels``.
``automation`` (MusicPlan 1.5, only when the plan has it) lists the written automation: roles, insert, insert name,
property, curve, control id, initial raw value, pattern holding the events, and every event [tick, raw value]
; stems under ``flp.<name>.automation``. ``automation_lane`` (only when an entry has no
``part``) lists the lane: pattern number, length in ticks and bars, playlist track, name, event and entry counts, and
(with stems) ``stems``, the roles whose stem FLP carries the lane (those whose own insert is automated).
``samples`` lists the replaced sampler samples (role, channel, sample as written in the FLP, resolved
path, sha256 of the WAV, format facts), stems under ``flp.<name>.samples``.
``instruments`` (MusicPlan 1.3) lists the channels cloned from donor FLPs (role, new channel index, name,
type, donor file, donor sha256, donor channel and name, mixer insert).
``sounds`` (MusicPlan 1.4, only when the plan names bank sounds) lists them: id, name, kind, source, owner verdict.

Renderer contract: ``renderer(flp_path, out_dir) -> dict`` with keys wav, seconds,
return_code and optionally job_id, status, application_exit_observed,
renderer_may_be_running, error (an omitted optional field is recorded as null).

CLI: python -m fl_studio.music.pipeline <plan.json> <out_dir> [--stems]
Exit code 0 ok, 2 needs_attention, 3 rejected / blocked_fl_running /
render_failed / render_unknown.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ..flp import build as arrangement_build
from ..providers.render import fl_is_running, native_render, unknown_state
from . import plan as music_plan

SCHEMA_VERSION = "1.0"
DEFAULT_ROOT = Path(__file__).resolve().parents[2]  # workspace root, parent of fl_studio/
TEMPLATE_DIR = DEFAULT_ROOT / "fl_studio" / "templates"
EXIT_CODES = {"ok": 0, "needs_attention": 2}
TEMPLATE_ID = music_plan.TEMPLATE_ID
PROVENANCE_KEYS = ("job_id", "status", "application_exit_observed", "renderer_may_be_running")

Renderer = Callable[[Path, Path], dict]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------- run steps

def _load_inputs(plan_path: Path, root: Path) -> tuple[dict | None, dict | None, bytes, list[dict]]:
    """Read the plan and its template descriptor; return (plan, template, plan bytes, errors)."""
    try:
        raw = Path(plan_path).read_bytes()
        plan = json.loads(raw)
    except (OSError, ValueError) as exc:
        return None, None, b"", [{"path": "$", "code": "PLAN_UNREADABLE", "message": f"{plan_path}: {exc}"}]
    template_id = plan.get("template") if isinstance(plan, dict) else None
    if not isinstance(template_id, str) or not TEMPLATE_ID.fullmatch(template_id):
        return plan, None, raw, [{"path": "template", "code": "TEMPLATE_MISMATCH",
                                  "message": f"template: {template_id!r} is not a usable template id"}]
    descriptor = (music_plan.find_template(template_id, root, TEMPLATE_DIR)
                  or TEMPLATE_DIR / f"{template_id}.template.json")
    try:
        template = music_plan.load_template(descriptor)
        flp_bytes = (root / template["flp"]).read_bytes()
    except (OSError, ValueError, KeyError) as exc:
        return plan, None, raw, [{"path": "template", "code": "TEMPLATE_MISSING", "message": f"{descriptor}: {exc}"}]
    if _sha256(flp_bytes) != template["sha256"]:
        return plan, None, raw, [{"path": "template", "code": "TEMPLATE_HASH_MISMATCH",
                                  "message": f"{root / template['flp']}: sha256 is {_sha256(flp_bytes)}, "
                                             f"descriptor says {template['sha256']}"}]
    return plan, template, raw, []


def _build_flp(plan: dict, template: dict, flp: Path, root: Path, roles: list[str] | None) -> dict:
    """Build one FLP; raises arrangement_build.PlanError when the builder refuses."""
    arrangement = music_plan.to_arrangement_plan(plan, template, flp, root, only_roles=roles)
    report = arrangement_build.build(arrangement, base_dir=root, workspace_root=root)
    if report.get("status") != "built":
        raise arrangement_build.PlanError("BUILD_NOT_BUILT", f"{flp}: builder returned status {report.get('status')!r}")
    roles_by_channel = {spec["channel"]: role for role, spec in template["roles"].items()}
    levels = [{"role": roles_by_channel[entry["channel"]], "channel": entry["channel"], "level": entry["level"],
               "raw_before": entry["raw_before"], "raw_after": entry["raw_after"]}
              for entry in report.get("channel_levels", [])]
    roles_by_insert: dict[int, list[str]] = {}
    for role, spec in template["roles"].items():
        roles_by_insert.setdefault(spec.get("insert"), []).append(role)
    mixer_levels = [{"roles": roles_by_insert.get(entry["insert"], []), "insert": entry["insert"],
                     "insert_name": entry["name"], "level": entry["level"],
                     "raw_before": entry["raw_before"], "raw_after": entry["raw_after"]}
                    for entry in report.get("mixer_levels", [])]
    automation = [{"roles": roles_by_insert.get(entry["insert"], []), "insert": entry["insert"],
                   "insert_name": entry["name"], "property": entry["property"], "curve": entry["curve"],
                   "control_id": f"0x{entry['control_id']:08X}", "initial_raw": entry["initial_raw"],
                   "pattern": entry["pattern"], "lane": entry.get("lane", False),
                   "event_count": len(entry["events"]), "events": entry["events"]}
                  for entry in report.get("automation", [])]
    samples = [{"role": roles_by_channel[entry["channel"]], "channel": entry["channel"],
                "sample_before": entry["sample_before"], "sample": entry["sample"], "path": entry["path"],
                "sha256": entry["sha256"], "format": entry["format"], "channels": entry["channels"],
                "sample_rate": entry["sample_rate"], "bits": entry["bits"], "frames": entry["frames"]}
               for entry in report.get("channel_samples", [])]
    instruments = [{"role": roles_by_channel.get(entry["channel"]), "channel": entry["channel"], "name": entry["name"],
                    "type": entry["type"], "donor_flp": entry["donor_flp"], "donor_sha256": entry["donor_sha256"],
                    "donor_channel": entry["donor_channel"], "donor_channel_name": entry["donor_channel_name"],
                    "mixer_insert": entry["mixer_insert"]}
                   for entry in report.get("donor_channels", [])]
    lane = report.get("automation_lane")
    return {"file": flp.name, "sha256": report["output_sha256"], "levels": levels, "mixer_levels": mixer_levels,
            "automation": automation, "automation_lane": lane, "samples": samples, "instruments": instruments}


def _failure(code: str, message: str, *, unknown: bool = False, provenance: dict | None = None) -> dict:
    return {"code": code, "message": message, "unknown": unknown, "provenance": provenance}


def _flp_changed(flp: Path, expected: str, when: str) -> dict | None:
    try:
        actual = _sha256(flp.read_bytes())
    except OSError as exc:
        return _failure("FLP_CHANGED", f"{flp.name}: unreadable {when} the render ({exc})")
    if actual != expected:
        return _failure("FLP_CHANGED", f"{flp.name}: sha256 is {actual} {when} the render, built as {expected}")
    return None


def _render(renderer: Renderer, flp: Path, out_dir: Path, expected_sha256: str) -> tuple[dict | None, dict | None]:
    """Run the renderer once. Returns (render info, None) or (None, failure dict)."""
    failure = _flp_changed(flp, expected_sha256, "before")
    if failure:
        return None, failure
    try:
        info = renderer(flp, out_dir)
    except Exception as exc:  # noqa: BLE001 - any renderer failure is recorded, never retried
        return None, _failure("RENDER_ERROR", f"{flp.name}: {type(exc).__name__}: {exc}")
    provenance = {key: info.get(key) for key in PROVENANCE_KEYS}
    status = provenance["status"]
    if unknown_state(status, provenance["renderer_may_be_running"], provenance["application_exit_observed"]):
        return None, _failure(
            "RENDER_UNKNOWN", f"{flp.name}: renderer state is unconfirmed (job {provenance['job_id']}, "
            f"status {status}, may_be_running {provenance['renderer_may_be_running']}, exit observed "
            f"{provenance['application_exit_observed']}); a human must check it; no stems, no retry",
            unknown=True, provenance=provenance)
    failure = _flp_changed(flp, expected_sha256, "after")
    if failure:
        return None, failure | {"provenance": provenance}
    if status not in (None, "completed"):
        return None, _failure("RENDER_ERROR", f"{flp.name}: render {status}: {info.get('error')}", provenance=provenance)
    if info["return_code"] != 0:
        return None, _failure("RENDER_ERROR", f"{flp.name}: renderer return code {info['return_code']}", provenance=provenance)
    wav = Path(info["wav"]) if info.get("wav") else None
    if wav is None or not wav.is_file():
        return None, _failure("WAV_MISSING", f"{flp.name}: renderer reported {wav}, which does not exist", provenance=provenance)
    try:
        relative = wav.resolve().relative_to(out_dir.resolve())
    except ValueError:
        return None, _failure("WAV_OUTSIDE_RUN", f"{flp.name}: {wav} is not inside {out_dir}", provenance=provenance)
    return {"wav": wav.resolve(), "wav_relative": relative.as_posix(), "seconds": info["seconds"],
            "return_code": info["return_code"], **provenance}, None


def _measure(wav: Path, bpm: float, bars: int, beats_per_bar: float = 4.0) -> tuple[dict | None, str | None]:
    from . import measure  # lazy: numpy is only needed once there is audio
    try:
        return measure.measure_wav(wav, bpm, bars, beats_per_bar), None
    except (RuntimeError, OSError, ValueError) as exc:
        return None, f"{wav}: {exc}"


Analyser = Callable[[Path], dict]  # analyser(wav) -> result of providers.analysis.analyze (a dict with "loudness")


def _default_analyser() -> Analyser | None:
    """The vendored analyser when it can be imported, else None (the run then has no ``analysis``)."""
    from ..providers import analysis
    return analysis.analyze if analysis.backend_importable() else None


def _add_analysis(measured: dict, wav: Path, analyser: Analyser | None) -> None:
    """Add ``analysis`` (integrated LUFS, true peak, loudness range) or ``analysis_error``; never fails the run."""
    try:
        analyser = analyser or _default_analyser()
        if analyser is None:
            return
        from ..providers import analysis
        measured["analysis"] = analysis.loudness_summary(analyser(wav))
    except Exception as exc:  # noqa: BLE001 - the analysis is extra evidence; a failure is recorded only
        measured["analysis_error"] = f"{type(exc).__name__}: {exc}"


def _check(name: str, passed: bool, detail: str, **extra: object) -> dict:
    return {"name": name, "passed": passed, "detail": detail, **extra}


def _mix_checks(measured: dict, covered: set[int]) -> list[dict]:
    silent = sorted(set(measured["silent_bars"]) & covered)
    return [
        _check("DURATION", measured["duration_s"] >= measured["expected_music_s"],
               f"{measured['duration_s']} s rendered, {measured['expected_music_s']} s expected"),
        _check("NO_SILENT_BARS", not silent, f"silent bars with a section: {silent}"),
        _check("NO_CLIPPING", measured["clipped_samples"] == 0, f"{measured['clipped_samples']} clipped samples"),
    ]


def _stem_check(role: str, measured: dict, covered: set[int], bars: int) -> dict:
    # a stem may end before the song does; a bar that is not in the file is as silent as one without sound
    one = measured["expected_music_s"] / bars
    silent = all(bar in measured["silent_bars"] or (bar - 1) * one >= measured["duration_s"] for bar in covered)
    return _check("ROLE_SILENT", not silent, f"{role}: silent in every bar it should play" if silent
                  else f"{role}: audible", role=role)


def _run_stems(plan: dict, template: dict, out_dir: Path, root: Path, renderer: Renderer,
               fl_running: Callable[[], bool], record: dict) -> dict | None:
    """Render and measure one stem per role; stop at the first failure (no retry).

    Returns the failure dict when a stem render left an unknown renderer state."""
    for role in dict.fromkeys(part["role"] for part in plan["parts"]):  # one stem per role, all its parts
        if not music_plan.section_bars(plan, role):     # a part that no section plays (warning UNUSED_PART) has nothing to render
            continue
        failure = _stem(plan, template, out_dir, root, renderer, fl_running, record, role)
        if failure:
            record["checks"].append(_check("STEM_FAILED", False, failure["message"], role=role))
            return failure if failure["unknown"] else None
    return None


def _stem(plan: dict, template: dict, out_dir: Path, root: Path, renderer: Renderer,
          fl_running: Callable[[], bool], record: dict, role: str) -> dict | None:
    """Build, render and measure one stem. Returns a failure dict on failure."""
    name = f"stem-{role}"
    try:
        record["flp"][name] = _build_flp(plan, template, out_dir / f"{name}.flp", root, [role])
    except arrangement_build.PlanError as exc:
        return _failure("BUILD_FAILED", f"build: {exc}")
    if fl_running():
        return _failure("FL_RUNNING", "FL Studio is running, or the list of programs could not be read; stem not rendered")
    render, failure = _render(renderer, out_dir / f"{name}.flp", out_dir, record["flp"][name]["sha256"])
    if failure:
        if failure["provenance"]:
            record["render"][name] = failure["provenance"]
        return failure
    record["render"][name] = _render_record(render)
    measured, error = _measure(render["wav"], plan["bpm"], plan["bars"], music_plan.beats_per_bar(template))
    if error:
        return _failure("MEASURE_FAILED", error)
    record["measurements"][name] = measured
    record["checks"].append(_stem_check(role, measured, music_plan.section_bars(plan, role), plan["bars"]))
    return None


def _render_record(render: dict) -> dict:
    return {"wav": render["wav_relative"], "seconds": render["seconds"], "return_code": render["return_code"],
            **{key: render[key] for key in PROVENANCE_KEYS}}


def _finish(record: dict, out_dir: Path, status: str, **extra: object) -> dict:
    """Stamp, write run.json exclusively and return the record."""
    record.update(status=status, finished_at=_now(), **extra)
    with open(out_dir / "run.json", "x", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, default=str)
    return record


def _fail_run(record: dict, out_dir: Path, failure: dict) -> dict:
    """Finish a run whose mix render failed: render_unknown or render_failed."""
    if failure["provenance"]:
        record["render"]["mix"] = failure["provenance"]
    return _finish(record, out_dir, "render_unknown" if failure["unknown"] else "render_failed",
                   error=failure["message"], error_code=failure["code"])


def run(plan_path: str | Path, out_dir: str | Path, *, stems: bool = False,
        renderer: Renderer | None = None, fl_running: Callable[[], bool] | None = None,
        root: str | Path | None = None, analyser: Analyser | None = None, loop: bool = False) -> dict:
    """Run the whole pipeline and return (and write) the run record.

    Statuses: ok, needs_attention, rejected, blocked_fl_running, render_failed, render_unknown.
    """
    root = Path(root) if root else DEFAULT_ROOT
    out_dir = Path(out_dir).resolve()
    if (out_dir / "run.json").exists():
        return {"status": "rejected", "code": "OUTPUT_EXISTS",
                "message": f"{out_dir / 'run.json'} already exists; choose a new out_dir"}
    out_dir.mkdir(parents=True, exist_ok=True)
    try:  # reservation: never deleted, so a crashed run also blocks reuse of the directory
        with open(out_dir / "run.started.json", "x", encoding="utf-8") as handle:
            json.dump({"started_at": _now(), "plan": str(plan_path)}, handle)
    except FileExistsError:
        return {"status": "rejected", "code": "RUN_IN_PROGRESS",
                "message": f"{out_dir / 'run.started.json'} exists; another run owns this out_dir"}
    plan, template, raw, errors = _load_inputs(Path(plan_path), root)
    record: dict = {
        "schema_version": SCHEMA_VERSION, "started_at": _now(),
        "evidence_level": "native_render_closed_fl" if renderer is None else "synthetic",
        "plan_sha256": _sha256(raw), "template_sha256": template["sha256"] if template else None,
        "validation": {"errors": errors, "warnings": []},
        "flp": {}, "render": {}, "measurements": {}, "checks": [],
    }
    if template is not None:
        result = music_plan.validate(plan, template, root)
        record["validation"] = {"errors": result.errors, "warnings": result.warnings}
        errors = result.errors
        if not errors:
            template = music_plan.effective_template(plan, template, root)  # adds the plan's instruments as roles
    if errors:
        return _finish(record, out_dir, "rejected")
    sounds = music_plan.resolve_sounds(plan, root)[1]  # MusicPlan 1.4: the bank sounds the plan uses
    if sounds:
        record["sounds"] = sounds
    fl_running = fl_running or fl_is_running
    renderer = renderer or native_render
    try:
        record["flp"]["mix"] = _build_flp(plan, template, out_dir / "mix.flp", root, None)
        record["levels"] = record["flp"]["mix"]["levels"]
        record["mixer_levels"] = record["flp"]["mix"]["mixer_levels"]
        if record["flp"]["mix"]["automation"]:
            record["automation"] = record["flp"]["mix"]["automation"]
        if record["flp"]["mix"]["automation_lane"]:
            record["automation_lane"] = dict(record["flp"]["mix"]["automation_lane"])
        record["samples"] = record["flp"]["mix"]["samples"]
        record["instruments"] = record["flp"]["mix"]["instruments"]
    except arrangement_build.PlanError as exc:
        record["validation"]["errors"] = [{"path": "$", "code": exc.code, "message": exc.message}]
        return _finish(record, out_dir, "rejected")
    if fl_running():
        return _finish(record, out_dir, "blocked_fl_running",
                       error="FL Studio is running; mix.flp was kept, nothing was rendered")
    render, failure = _render(renderer, out_dir / "mix.flp", out_dir, record["flp"]["mix"]["sha256"])
    if failure:
        return _fail_run(record, out_dir, failure)
    record["render"]["mix"] = _render_record(render)
    measured, error = _measure(render["wav"], plan["bpm"], plan["bars"], music_plan.beats_per_bar(template))
    if error:
        record["checks"].append(_check("MEASURE_FAILED", False, error))
    else:
        _add_analysis(measured, Path(render["wav"]), analyser)
        record["measurements"]["mix"] = measured
        covered = {bar for part in plan["parts"] for bar in music_plan.section_bars(plan, part["role"])}
        record["checks"].extend(_mix_checks(measured, covered))
        if loop:
            try:
                from . import loop_file  # lazy: numpy, as in _measure
                record["loop"] = {"wav": "loop.wav", **loop_file.make(Path(render["wav"]), out_dir / "loop.wav", plan["bpm"], plan["bars"],
                                                                      music_plan.beats_per_bar(template))}
            except (ImportError, OSError, ValueError, RuntimeError) as exc:
                record["checks"].append(_check("LOOP_FAILED", False, f"loop.wav: {exc}"))
        if stems:
            unknown = _run_stems(plan, template, out_dir, root, renderer, fl_running, record)
            if "automation_lane" in record:   # which stems carry the lane: those that automate their own insert
                record["automation_lane"]["stems"] = [name[len("stem-"):] for name, flp in record["flp"].items()
                                                      if name.startswith("stem-") and flp.get("automation_lane")]
            if unknown:
                return _fail_run(record, out_dir, unknown)
    failed = any(not check["passed"] for check in record["checks"])
    return _finish(record, out_dir, "needs_attention" if failed else "ok")


# ------------------------------------------------------------------------- CLI

def summary_lines(record: dict) -> list[str]:
    """At most ten human-readable lines describing a run record."""
    lines = [f"status: {record['status']}"]
    if "code" in record:
        lines.append(f"{record['code']}: {record['message']}")
    for error in record.get("validation", {}).get("errors", [])[:3]:
        lines.append(f"error {error['code']}: {error['message']}")
    if record.get("error"):
        lines.append(f"error: {record['error']}")
    for name, flp in record.get("flp", {}).items():
        lines.append(f"{name}: {flp['file']}")
    for check in record.get("checks", []):
        lines.append(f"{'pass' if check['passed'] else 'FAIL'} {check['name']}: {check['detail']}")
    warnings = record.get("validation", {}).get("warnings", [])
    if warnings:
        lines.append(f"{len(warnings)} validation warnings")
    return lines[:10]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build, render and measure a MusicPlan (FL must be closed).")
    parser.add_argument("plan")
    parser.add_argument("out_dir")
    parser.add_argument("--stems", action="store_true")
    args = parser.parse_args(argv)
    record = run(args.plan, args.out_dir, stems=args.stems)
    print("\n".join(summary_lines(record)))
    return EXIT_CODES.get(record["status"], 3)


if __name__ == "__main__":
    sys.exit(main())
