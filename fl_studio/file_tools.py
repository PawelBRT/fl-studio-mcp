"""File-based tools: ``audio_analyze``, ``flp`` and ``plan_check`` (re-exported by ``fl_studio.tools``).

All paths must resolve inside the workspace root; nothing here writes except ``flp`` action ``build``
(new FLP inside the workspace, never overwriting, dry run unless asked). Failures are structured results
``{"ok": False, "code", "message"}``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from . import argspec, redact, registry
from .flp import build as flp_build, format as flp_format, verify as flp_verify
from .music import measure, production, structure, template_scan
from .providers import analysis

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]


def _error(code: str, message: str, **extra: Any) -> dict:
    return {"ok": False, "code": code, "message": message, **extra}


def resolve_in_workspace(path: object, root: Path, *, suffix: str | None = None,
                         must_exist: bool = True) -> Path | dict:
    """The resolved path inside ``root``, or an error dict (``PATH_OUTSIDE_WORKSPACE``, ``FILE_NOT_FOUND``...)."""
    if not isinstance(path, str) or not path:
        return _error("INVALID_ARGUMENT", "path must be a non-empty string")
    target = Path(path)
    target = (target if target.is_absolute() else root / target).resolve()
    if not target.is_relative_to(root):
        return _error("PATH_OUTSIDE_WORKSPACE", f"{path} resolves outside the workspace root")
    if suffix and target.suffix.lower() != suffix:
        return _error("INVALID_ARGUMENT", f"{path} must end with {suffix}")
    if must_exist and not target.is_file():
        return _error("FILE_NOT_FOUND", f"{path} is not a file")
    return target


def _prepare(request: object, tool: str, prefix: str, root: Path | None,
             predicates: registry.Predicates | None) -> tuple[registry.Operation, dict, Path] | dict:
    """Common front half of an action tool: pick the operation, validate its args, check the route."""
    if not isinstance(request, dict):
        return _error("INVALID_ARGUMENT", "request must be an object")
    operations = {op.command: op for op in registry.operations() if op.name.startswith(prefix)}
    action = request.get("action")
    operation = operations.get(action) if isinstance(action, str) else None
    if operation is None:
        return _error("UNKNOWN_ACTION", f"unknown action {action!r}", actions=sorted(operations))
    args = {key: value for key, value in request.items() if key != "action"}
    violation = argspec.validate_args(args, operation.args)
    if violation:
        return _error(argspec.violation_code(operation.args, violation[0]), f"{violation[0]}: {violation[1]}",
                      path=violation[0])
    try:
        registry.select_route(operation.name, predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    return operation, args, (Path(root) if root else WORKSPACE_ROOT).resolve()


def _resolve_all(args: dict, names: tuple[str, ...], root: Path, **kwargs: Any) -> dict:
    """Resolve the named path arguments inside the workspace; the first error dict wins."""
    resolved = {}
    for name in names:
        value = resolve_in_workspace(args[name], root, **kwargs)
        if isinstance(value, dict):
            return {**value, "message": f"{name}: {value['message']}"}
        resolved[name] = value
    return {"paths": resolved}


# ------------------------------------------------------------------ audio_analyze

def audio_analyze(request: dict, *, root: Path | None = None, backend: Any | None = None,
                  predicates: registry.Predicates | None = None) -> dict:
    """Measure audio files inside the workspace. ``request["action"]``: bars, loudness, compare, masking, tempo_key."""
    prepared = _prepare(request, "audio_analyze", "audio.", root, predicates)
    if isinstance(prepared, dict):
        return prepared
    operation, args, root = prepared
    action = operation.command
    if action == "bars":
        found = _resolve_all(args, ("path",), root)
        if "paths" not in found:
            return found
        try:
            return {"ok": True, "action": action, "result": measure.measure_wav(found["paths"]["path"], args["bpm"], args["bars"])}
        except (RuntimeError, OSError, ValueError, TypeError) as exc:
            return _error("MEASURE_FAILED", f"{type(exc).__name__}: {exc}")
    names = {"loudness": ("path",), "tempo_key": ("path",), "compare": ("reference", "candidate"),
             "masking": ("a", "b")}[action]
    found = _resolve_all(args, names, root)
    if "paths" not in found:
        return found
    files = {name: str(path) for name, path in found["paths"].items()}
    options = {key: value for key, value in args.items() if key not in names}
    if action == "tempo_key" and "tempo_range" in options:
        bounds = options["tempo_range"]
        if (any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in bounds)
                or not 0 < bounds[0] or bounds[1] < 2 * bounds[0]):
            return _error("INVALID_ARGUMENT", "args.tempo_range: must be [lo, hi] numbers with 0 < lo and hi >= 2 * lo",
                          path="args.tempo_range")
    call: Callable[[], dict] = {
        "loudness": lambda: analysis.analyze(files["path"], backend=backend, **options),
        "tempo_key": lambda: analysis.tempo_key(files["path"], backend=backend, **options),
        "compare": lambda: analysis.compare(files["reference"], files["candidate"], backend=backend, **options),
        "masking": lambda: analysis.masking(files["a"], files["b"], backend=backend, **options),
    }[action]
    try:
        return {"ok": True, "action": action, "result": call(),
                "note": "measurements of the file(s), not an audition"}
    except analysis.AnalysisRefused as exc:
        return _error(exc.code, exc.message)
    except (RuntimeError, OSError, ValueError, TypeError, KeyError) as exc:
        return _error("ANALYSIS_FAILED", redact.paths(f"{type(exc).__name__}: {exc}"))


# ------------------------------------------------------------------ flp

def inspect_flp(path: Path) -> dict:
    """Summary of one FLP: tempo, PPQ, channels (name, type, sample), patterns with note counts, playlist clips."""
    project = flp_format.Project.parse(path.read_bytes())
    channels = [{"index": index, **{key: value for key, value in info.items() if key != "index"}}
                for index, info in sorted(project.channel_info().items())]
    patterns = [{"pattern": number, "notes": len(notes)} for number, notes in sorted(project.patterns().items())]
    clips = project.playlist()
    per_track: dict[int, int] = {}
    for clip in clips:
        per_track[clip.track] = per_track.get(clip.track, 0) + 1
    return {"file": str(path), "bytes": path.stat().st_size, "version": project.version, "tempo": project.tempo,
            "ppq": project.ppq, "channels": channels, "patterns": patterns,
            "playlist": {"clips": len(clips), "per_track": {str(k): v for k, v in sorted(per_track.items())}}}


NOTES_DEFAULT_LIMIT = 200


def _writable_back(note: flp_format.Note) -> bool:
    """flp build takes keys 0..127 and velocity 1..127; the file can hold keys up to 131 and velocity 0."""
    return note.key <= 127 and note.velocity > 0


def read_notes(path: Path, *, pattern: int | None = None, channel: int | None = None, from_beat: float | None = None,
               to_beat: float | None = None, key_min: int = 0, key_max: int = 131, offset: int = 0,
               limit: int = NOTES_DEFAULT_LIMIT) -> dict:
    """Notes of a saved FLP, grouped by (pattern, channel), in the units flp build / fl_edit_project take:
    start_beats and length_beats (beats of the time-signature denominator), MIDI key, velocity 1..127. A note build cannot take (key 128..131,
    velocity 0) keeps its values and has ``writable_back: false``. Filters apply
    before ``offset``/``limit``; ``from_beat``/``to_beat`` select by note start (to_beat exclusive)."""
    project = flp_format.Project.parse(path.read_bytes())
    numerator, denominator = flp_build._project_meter(project)
    beat_ticks = project.ppq * 4 // denominator
    info = project.channel_info()
    plain = flp_format.Note(0, 0, 0, 0)
    extras = ("pan", "fine_pitch", "release", "flags", "group", "midi_channel", "mod_x", "mod_y")
    patterns, selected = [], []
    for number, notes in sorted(project.patterns().items()):
        if pattern is not None and number != pattern:
            continue
        patterns.append({"pattern": number, "notes": len(notes), "channels": sorted({n.channel for n in notes})})
        for note in sorted(notes, key=lambda n: (n.channel, n.position, n.key)):
            start = note.position / beat_ticks
            if ((channel is None or note.channel == channel) and key_min <= note.key <= key_max
                    and (from_beat is None or start >= from_beat) and (to_beat is None or start < to_beat)):
                selected.append((number, note))
    page = selected[offset:offset + limit]
    groups: dict[tuple[int, int], dict] = {}
    for number, note in page:
        group = groups.setdefault((number, note.channel), {
            "pattern": number, "channel": note.channel,
            "channel_name": info.get(note.channel, {}).get("name"), "notes": []})
        item = {"start_beats": note.position / beat_ticks, "length_beats": note.length / beat_ticks,
                "key": note.key, "velocity": min(127, round(note.velocity * 127 / 128))}
        if not _writable_back(note):   # the values stay as in the file; build refuses the extra key
            item["writable_back"] = False
        group["notes"].append(item)
    end = offset + len(page)
    return {"ppq": project.ppq, "tempo": project.tempo, "time_signature": [numerator, denominator],
            "beat_ticks": beat_ticks, "total": len(selected), "returned": len(page), "offset": offset,
            "next_offset": end if end < len(selected) else None,
            "notes_not_writable_back": sum(not _writable_back(n) for _, n in page),
            "notes_with_other_properties": sum(
                any(getattr(n, key) != getattr(plain, key) for key in extras) for _, n in page),
            "patterns": patterns, "groups": list(groups.values())}


def flp(request: dict, *, root: Path | None = None, predicates: registry.Predicates | None = None) -> dict:
    """FLP files inside the workspace. ``request["action"]``: inspect, verify (compare two files), build (dry run by
    default), scan_template (draft descriptor + report, writes nothing), save_template (writes templates/<id>.template.json),
    list_donor_channels (generator channels of an FLP that can be cloned into a plan; read-only), notes (read the notes
    of a saved FLP; read-only)."""
    prepared = _prepare(request, "flp", "flp.", root, predicates)
    if isinstance(prepared, dict):
        return prepared
    operation, args, root = prepared
    action = operation.command
    try:
        if action == "inspect":
            found = _resolve_all(args, ("path",), root, suffix=".flp")
            if "paths" not in found:
                return found
            return {"ok": True, "action": action, "result": inspect_flp(found["paths"]["path"])}
        if action == "verify":
            found = _resolve_all(args, ("expected_flp", "actual_flp"), root, suffix=".flp")
            if "paths" not in found:
                return found
            options = {key: value for key, value in args.items() if key not in found["paths"]}
            comparison = flp_verify.compare_projects(str(found["paths"]["expected_flp"]),
                                                     str(found["paths"]["actual_flp"]), **options)
            return {"ok": True, "action": action, "verified": comparison["verified"], "result": comparison}
        if action == "notes":
            found = _resolve_all(args, ("path",), root, suffix=".flp")
            if "paths" not in found:
                return found
            options = {key: value for key, value in args.items() if key != "path"}
            return {"ok": True, "action": action, "result": read_notes(found["paths"]["path"], **options)}
        if action in ("scan_template", "save_template"):
            return _template_action(action, args, root)
        if action == "list_donor_channels":
            found = _resolve_all(args, ("flp",), root, suffix=".flp")
            if "paths" not in found:
                return found
            return {"ok": True, "action": action, "result": template_scan.list_donor_channels(found["paths"]["flp"], root)}
        return _build(args, root)
    except template_scan.TemplateError as exc:
        return _error(exc.code, exc.message, **exc.extra)
    except flp_build.PlanError as exc:
        return _error(exc.code, exc.message, status="rejected")
    except flp_format.FlpError as exc:
        return _error("FLP_UNSUPPORTED", str(exc))
    except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError) as exc:
        return _error("FLP_ERROR", f"{type(exc).__name__}: {exc}")


def _template_action(action: str, args: dict, root: Path) -> dict:
    """scan_template: draft + report, nothing written. save_template: descriptor written only after a dry-run build."""
    found = _resolve_all(args, ("flp",), root, suffix=".flp")
    if "paths" not in found:
        return found
    if action == "scan_template":
        return {"ok": True, "action": action, **template_scan.scan(found["paths"]["flp"], root)}
    saved = template_scan.save(found["paths"]["flp"], args["id"], root, args.get("roles"))
    return {"ok": True, "action": action, **saved}


def _build(args: dict, root: Path) -> dict:
    """Run flp.build on an arrangement plan whose template and output both resolve inside the workspace."""
    plan = dict(args["plan"])
    if "dry_run" in args:
        plan["dry_run"] = args["dry_run"]
    plan.setdefault("dry_run", True)
    for field in ("template_flp", "output_flp"):
        value = plan.get(field)
        if not isinstance(value, str) or not value:
            return _error("INVALID_ARGUMENT", f"plan.{field} must be a non-empty string")
        found = resolve_in_workspace(value, root, suffix=".flp", must_exist=False)
        if isinstance(found, dict):
            return {**found, "message": f"plan.{field}: {found['message']}"}
    report = flp_build.build(plan, base_dir=root)
    return {"ok": True, "action": "build", "status": report.get("status"), "result": report}


# ------------------------------------------------------------------ plan_check

def _schema_problem(value: dict, schema: dict) -> str | None:
    """First JSON-schema violation, or None (jsonschema ships with mcp; without it the callee's own checks run)."""
    try:
        import jsonschema
    except ImportError:
        return None
    error = jsonschema.Draft202012Validator(schema).iter_errors(value)
    first = next(error, None)
    return None if first is None else f"{'.'.join(str(p) for p in first.absolute_path) or '$'}: {first.message}"


def plan_check(request: dict, *, root: Path | None = None, predicates: registry.Predicates | None = None) -> dict:
    """Pure checks on a production plan. ``request["action"]``: preflight (assets), harmony (notes vs chords), structure (WAV)."""
    prepared = _prepare(request, "plan_check", "plan.", root, predicates)
    if isinstance(prepared, dict):
        return prepared
    operation, args, root = prepared
    action = operation.command
    schemas = {tool["name"]: tool["inputSchema"] for tool in production.PRODUCTION_TOOLS}
    try:
        if action == "structure":
            found = _resolve_all(args, ("path",), root, suffix=".wav")
            if "paths" not in found:
                return found
            options = {key: value for key, value in args.items() if key not in ("path", "include_bars")}
            result = structure.analyze_structure(str(found["paths"]["path"]), **options)
            if not args.get("include_bars", False):
                result.pop("bars", None)
            return {"ok": True, "action": action, "result": result}
        if action == "preflight":
            problem = _schema_problem(args, schemas["production_preflight"])
            if problem:
                return _error("INVALID_ARGUMENT", f"args.{problem}")
            assets = []
            for position, asset in enumerate(args["assets"]):
                found = _resolve_all(asset, ("path",), root, must_exist=False)
                if "paths" not in found:
                    return {**found, "message": f"assets[{position}].{found['message']}"}
                assets.append({**asset, "path": str(found["paths"]["path"])})
            result = production.preflight(args["target_bpm"], assets)
            return {"ok": True, "action": action, "result": result}
        problem = _schema_problem(args, schemas["harmony_review"])
        if problem:
            return _error("INVALID_ARGUMENT", f"args.{problem}")
        return {"ok": True, "action": action, "result": production.harmony_review(args["notes"], args["chords"])}
    except (ValueError, OSError, TypeError, KeyError, RuntimeError) as exc:
        return _error("PLAN_CHECK_FAILED", f"{type(exc).__name__}: {exc}")
