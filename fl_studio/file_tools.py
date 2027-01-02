"""File-based tools: ``audio_analyze``, ``flp`` and ``plan_check`` (re-exported by ``fl_studio.tools``).

All paths must resolve inside the workspace root; nothing here writes except ``flp`` action ``build``
(new FLP inside the workspace, never overwriting, dry run unless asked). Failures are structured results
``{"ok": False, "code", "message"}``.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import argspec, midi_files, preset_scan, preset_similar, redact, registry, sample_paths, scores
from .flp import build as flp_build, format as flp_format, verify as flp_verify
from .music import motif as motif_module
from .music import measure, production, starter, structure, template_scan
from .providers import analysis

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]


def _error(code: str, message: str, **extra: Any) -> dict:
    return {"ok": False, "code": code, "message": message, **extra}


def resolve_in_workspace(path: object, root: Path, *, suffix: str | tuple[str, ...] | None = None,
                         must_exist: bool = True) -> Path | dict:
    """The resolved path inside ``root``, or an error dict (``PATH_OUTSIDE_WORKSPACE``, ``FILE_NOT_FOUND``...)."""
    if not isinstance(path, str) or not path:
        return _error("INVALID_ARGUMENT", "path must be a non-empty string")
    target = Path(path)
    target = (target if target.is_absolute() else root / target).resolve()
    if not target.is_relative_to(root):
        return _error("PATH_OUTSIDE_WORKSPACE", f"{path} resolves outside the workspace root")
    if suffix:
        allowed = (suffix,) if isinstance(suffix, str) else suffix
        if target.suffix.lower() not in allowed:
            return _error("INVALID_ARGUMENT", f"{path} must end with {' or '.join(allowed)}")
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
    """Measure audio files inside the workspace. ``request["action"]``: bars, loudness, compare, masking, tempo_key, beat_grid, transcribe_mono, transcribe_drums, transcribe_chords, stem_plan."""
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
    if action == "stem_plan":
        raw_stems = args.get("stems")
        if not isinstance(raw_stems, list) or not (1 <= len(raw_stems) <= 16):
            return _error("INVALID_ARGUMENT", "stems: must be a list of 1..16 objects", path="stems")
        resolved_stems = []
        for idx, spec in enumerate(raw_stems):
            if not isinstance(spec, dict) or not isinstance(spec.get("id"), str) or not spec["id"]:
                return _error("INVALID_ARGUMENT", f"stems[{idx}].id must be a non-empty string", path=f"stems[{idx}].id")
            if spec.get("kind") not in ("mono", "drums", "chords"):
                return _error("INVALID_ARGUMENT", f"stems[{idx}].kind must be 'mono', 'drums' or 'chords'", path=f"stems[{idx}].kind")
            found_stem = resolve_in_workspace(spec.get("path"), root)
            if isinstance(found_stem, dict):
                return {**found_stem, "message": f"stems[{idx}].path: {found_stem['message']}"}
            resolved_stems.append({**spec, "path": str(found_stem)})
        options = {key: value for key, value in args.items() if key != "stems"}
        if "grid_path" in options:
            found_grid = resolve_in_workspace(options["grid_path"], root)
            if isinstance(found_grid, dict):
                return {**found_grid, "message": f"grid_path: {found_grid['message']}"}
            options["grid_path"] = str(found_grid)
        if "project_flp" in options:
            found_flp = resolve_in_workspace(options["project_flp"], root, suffix=".flp", must_exist=False)
            if isinstance(found_flp, dict):
                return {**found_flp, "message": f"project_flp: {found_flp['message']}"}
            options["project_flp"] = str(found_flp)
        try:
            return {"ok": True, "action": action,
                    "result": analysis.stem_plan(resolved_stems, backend=backend, root=root, **options),
                    "note": "read-only note plan from audio files, not an audition"}
        except analysis.AnalysisRefused as exc:
            return _error(exc.code, exc.message, **exc.details)
        except (RuntimeError, OSError, ValueError, TypeError, KeyError) as exc:
            return _error("ANALYSIS_FAILED", redact.paths(f"{type(exc).__name__}: {exc}"))
    names = {"loudness": ("path",), "tempo_key": ("path",), "beat_grid": ("path",),
             "transcribe_mono": ("path",), "transcribe_drums": ("path",), "transcribe_chords": ("path",),
             "compare": ("reference", "candidate"), "masking": ("a", "b")}[action]
    found = _resolve_all(args, names, root)
    if "paths" not in found:
        return found
    files = {name: str(path) for name, path in found["paths"].items()}
    options = {key: value for key, value in args.items() if key not in names}
    if action in ("tempo_key", "beat_grid") and "tempo_range" in options:
        bounds = options["tempo_range"]
        if (any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in bounds)
                or not 0 < bounds[0] or bounds[1] < 2 * bounds[0]):
            return _error("INVALID_ARGUMENT", "args.tempo_range: must be [lo, hi] numbers with 0 < lo and hi >= 2 * lo",
                          path="args.tempo_range")
    call: Callable[[], dict] = {
        "loudness": lambda: analysis.analyze(files["path"], backend=backend, **options),
        "tempo_key": lambda: analysis.tempo_key(files["path"], backend=backend, **options),
        "beat_grid": lambda: analysis.beat_grid(files["path"], backend=backend, root=root, **options),
        "transcribe_mono": lambda: analysis.transcribe_mono(files["path"], backend=backend, **options),
        "transcribe_drums": lambda: analysis.transcribe_drums(files["path"], backend=backend, **options),
        "transcribe_chords": lambda: analysis.transcribe_chords(files["path"], backend=backend, root=root, **options),
        "compare": lambda: analysis.compare(files["reference"], files["candidate"], backend=backend, **options),
        "masking": lambda: analysis.masking(files["a"], files["b"], backend=backend, **options),
    }[action]
    try:
        return {"ok": True, "action": action, "result": call(),
                "note": "measurements of the file(s), not an audition"}
    except analysis.AnalysisRefused as exc:
        return _error(exc.code, exc.message, **exc.details)
    except (RuntimeError, OSError, ValueError, TypeError, KeyError) as exc:
        return _error("ANALYSIS_FAILED", redact.paths(f"{type(exc).__name__}: {exc}"))


# ------------------------------------------------------------------ flp

def _automation_clips(project: flp_format.Project, channels: list[dict]) -> list[dict]:
    """Every automation clip channel with its points, or the reason why they cannot be read."""
    try:
        placed = [item.channel for item in project.playlist()]
    except flp_format.FlpError:
        placed = None
    out = []
    for row in channels:
        if row.get("type") != flp_format.AUTOMATION_CLIP_CHANNEL_TYPE:
            continue
        entry = {"channel": row["index"], "name": row.get("name", ""),
                 "playlist_clips": None if placed is None else placed.count(row["index"])}
        try:
            entry["points"] = project.automation_clip_points(row["index"])
        except flp_format.FlpError as exc:
            entry.update(points=None, reason=str(exc))
        out.append(entry)
    return out


def inspect_flp(path: Path, *, include_mixer: bool = False, include_envelopes: bool = False) -> dict:
    """Summary of one FLP: tempo, PPQ, channel_groups, channels (name, type, sample, group_index, group_name,
    layer_children for Layer channels, filter_cutoff_raw, filter_resonance_raw,
    non-default envelopes_raw or all 5 when ``include_envelopes=True``), patterns with name, note count and clip count,
    playlist clips, markers (ticks, time_s, bar, name, type), automation clips with their points. With ``include_mixer=True``, adds ``mixer`` (inserts,
    raw params, sends and FX slot metadata; no wrapper paths)."""
    project = flp_format.Project.parse(path.read_bytes())
    channel_groups = project.channel_groups()
    group_names = (
        [g["name"] for g in channel_groups["groups"]]
        if channel_groups.get("supported")
        else None
    )
    channels = []
    has_sampler = False
    for index, info in sorted(project.channel_info().items()):
        row = {"index": index, **{key: value for key, value in info.items() if key != "index"}}
        try:
            g_idx = project.channel_group_index(index)
        except flp_format.FlpError:
            g_idx = None
        if g_idx is not None:
            row["group_index"] = g_idx
            if group_names is not None and 0 <= g_idx < len(group_names):
                row["group_name"] = group_names[g_idx]
        if info.get("type") == flp_format.LAYER_CHANNEL_TYPE:
            try:
                row["layer_children"] = project.layer_children(index)
            except flp_format.FlpError as exc:
                row["layer_children"] = None
                row["layer_children_error"] = str(exc)
        if info.get("type") in flp_format.CHANNEL_VOLUME_TYPES:
            try:
                filt = project.channel_filter_raw(index)
            except flp_format.FlpError:
                filt = None
            if filt is not None:
                row.update(filt)
        if info.get("type") in flp_format.CHANNEL_ENVELOPE_TYPES:
            has_sampler = True
            try:
                envs = project.channel_envelopes_raw(index, include_defaults=include_envelopes)
            except flp_format.FlpError:
                envs = None
            if envs:
                row["envelopes_raw"] = envs
                if "volume" in envs:
                    vol = envs["volume"]
                    row["volume_envelope_raw"] = {k: vol[k] for k in flp_format.CHANNEL_ENVELOPE_VOLUME_FIELDS}
                    row["volume_envelope_seconds_approx"] = {
                        k: round(flp_format.envelope_seconds(vol[k]), 3)
                        for k in ("attack", "hold", "decay", "release")
                    }
        if info.get("type") == 2:
            row["plugin"] = project.channel_wrapped_plugin(index) or project.channel_plugin_name(index)
        channels.append(row)
    names = project.pattern_names()
    clips_by_pattern: dict[int, int] | None = None
    try:
        clips = project.playlist()
        per_track: dict[int, int] = {}
        clips_by_pattern = {}
        for clip in clips:
            per_track[clip.track] = per_track.get(clip.track, 0) + 1
            if clip.pattern is not None:
                clips_by_pattern[clip.pattern] = clips_by_pattern.get(clip.pattern, 0) + 1
        playlist_info: dict[str, Any] = {
            "clips": len(clips),
            "per_track": {str(k): v for k, v in sorted(per_track.items())},
        }
    except flp_format.FlpError as exc:
        if not include_mixer:
            raise
        playlist_info = {"supported": False, "reason": str(exc)}
    patterns = [
        {
            "pattern": number,
            "name": names.get(number, ""),
            "notes": len(notes),
            "clips": clips_by_pattern.get(number, 0) if clips_by_pattern is not None else None,
        }
        for number, notes in sorted(project.patterns().items())
    ]
    out: dict[str, Any] = {
        "file": str(path), "bytes": path.stat().st_size, "version": project.version, "tempo": project.tempo,
        "ppq": project.ppq, "channel_groups": channel_groups, "channels": channels, "patterns": patterns, "playlist": playlist_info,
        "markers": project.markers(),
        "automation_clips": _automation_clips(project, channels),
    }
    if has_sampler and not include_envelopes:
        out["channel_envelope_defaults"] = {
            "volume": dict(flp_format.CHANNEL_ENVELOPE_DEFAULTS["volume"]),
            "other": dict(flp_format.CHANNEL_ENVELOPE_DEFAULTS["pan"]),
        }
    if include_mixer:
        out["mixer"] = project.mixer_info()
    return out


NOTES_DEFAULT_LIMIT = 200


def _writable_back(note: flp_format.Note) -> bool:
    """flp build takes keys 0..127 and velocity 1..127; the file can hold more (key 131, velocity 0, unknown marks)."""
    return flp_format.note_is_writable(note)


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
                "key": note.key, "velocity": min(127, round(note.velocity * 127 / 128)), **flp_format.note_details(note)}
        if not _writable_back(note):   # the values stay as in the file; build refuses the extra key
            item["writable_back"] = False
        group["notes"].append(item)
    end = offset + len(page)
    return {"ppq": project.ppq, "tempo": project.tempo, "time_signature": [numerator, denominator],
            "beat_ticks": beat_ticks, "total": len(selected), "returned": len(page), "offset": offset,
            "next_offset": end if end < len(selected) else None,
            "notes_not_writable_back": sum(not _writable_back(n) for _, n in selected),
            "notes_with_other_properties": sum(
                any(getattr(n, key) != getattr(plain, key) for key in extras) for _, n in selected),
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
            seen = inspect_flp(found["paths"]["path"], include_mixer=bool(args.get("include_mixer", False)),
                               include_envelopes=bool(args.get("include_envelopes", False)))
            seen["file"] = found["paths"]["path"].relative_to(root).as_posix()
            return {"ok": True, "action": action, "result": seen}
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
        if action == "starter_template":
            return {"ok": True, "action": action, **starter.make(args["id"], root, args.get("bpm", 128), args.get("sounds"))}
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
        return _error("FLP_ERROR", redact.paths(f"{type(exc).__name__}: {exc}", root))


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
    report = flp_build.build(plan, base_dir=root, workspace_root=root)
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


def _reference(args: dict, root: Path) -> dict:
    """The plan against the user's reference, in words the assistant can act on."""
    from .bank import store, trial
    from .music import reference
    try:
        card = trial.reference_card(args["reference"], root) if "reference" in args else {"targets": {}, "notes": []}
        _plan, found = trial.read_plan(args["plan"], root)
    except store.BankError as exc:
        return _error(exc.code, exc.message)
    rows = reference.compare(found, card)
    must = any(row["must"] for row in rows)
    return {"ok": True, "action": "reference", "result": {
        "fits": not rows, "fix_first": must, "findings": rows, "reference": card["targets"], "plan": found, **({"notes": card["notes"]} if card["notes"] else {}),
        "next": "Correct the plan and check again, at most three times; then a trial (sound_bank trial). Findings without must are advice: keep the difference when it is meant."
                if rows else "Nothing stands out on paper. That does not mean it sounds good: let the user hear it (sound_bank trial)."}}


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
        if action == "reference":
            return _reference(args, root)
        if action == "chords":
            from .music import chords
            return {"ok": True, "action": action, "result": chords.progression(args["chords"], args.get("key"), args.get("center", 62), args.get("suggest", False),
                                                                                    args.get("style"), args.get("beats_per_chord", 4))}
        problem = _schema_problem(args, schemas["harmony_review"])
        if problem:
            return _error("INVALID_ARGUMENT", f"args.{problem}")
        return {"ok": True, "action": action, "result": production.harmony_review(args["notes"], args["chords"])}
    except (ValueError, OSError, TypeError, KeyError, RuntimeError) as exc:
        return _error("PLAN_CHECK_FAILED", f"{type(exc).__name__}: {exc}")


# ------------------------------------------------------------------ midi

def _resolve_midi(path: Any, root: Path) -> dict:
    """A MIDI file to READ: in the workspace, or in an allowed sample folder (Loopcloud's, FL_EXTRA_SAMPLE_ROOTS)."""
    if isinstance(path, str) and Path(path).suffix.lower() in (".mid", ".midi") and Path(path).is_absolute():
        try:
            real = Path(path).resolve(strict=True)
        except (OSError, RuntimeError):
            real = None
        if real is not None and real.is_file() and real.suffix.lower() in (".mid", ".midi") \
                and any(real.is_relative_to(folder.resolve()) for folder in sample_paths.extra_sample_roots()):
            return {"paths": {"path": real}}
    return _resolve_all({"path": path}, ("path",), root, suffix=(".mid", ".midi"))


def _develop(args: dict, root: Path) -> dict:
    """The motif comes from notes, from a MIDI file or from an earlier set (``like``)."""
    if sum(name in args for name in ("notes", "path", "like")) != 1:
        return _error("INVALID_ARGUMENT", "give the motif once: notes, path (a MIDI file) or like {id, version}")
    options = {name: args[name] for name in ("bars", "beats_per_bar", "key", "chords", "beats_per_chord", "versions", "forms", "bpm") if name in args}
    name = "motif"
    if "like" in args:
        if set(args["like"]) != {"id", "version"} or type(args["like"]["version"]) is not int:
            return _error("INVALID_ARGUMENT", "like is {id, version} of an earlier develop")
        before = motif_module.load(root, args["like"]["id"])
        row = next((row for row in before["versions"] if row["version"] == args["like"]["version"]), None)
        if row is None:
            return _error("INVALID_ARGUMENT", f"that set has versions 1 to {len(before['versions'])}")
        notes, name = before["motif"], before["id"].split("-")[0]
        kept = {"bpm": before["bpm"], "bars": before["bars"], "beats_per_bar": before["beats_per_bar"], "key": before["key"], "forms": [row["form"]]}
        if before["chords_from"] == "you" and "chords" not in options:
            kept.update(chords=row["chords"], beats_per_chord=row["beats_per_chord"])
        options = {**kept, **options, "skip": [[{"start": n["start_beats"], "length": n["length_beats"], "key": n["key"]} for n in old["notes"]]
                                              for old in before["versions"]]}
    elif "path" in args:
        found = _resolve_midi(args["path"], root)
        if "paths" not in found:
            return found
        path = found["paths"]["path"]
        read = midi_files.read_midi(path, limit=512, **({"track": args["track"]} if "track" in args else {}))
        notes = [{field: note[field] for field in ("start_beats", "length_beats", "key", "velocity")} for note in read["notes"]]
        if "bpm" not in options:
            if read["tempo_bpm"] and 60 <= read["tempo_bpm"] <= 220:
                options["bpm"] = read["tempo_bpm"]
        name = "".join(letter for letter in path.stem if letter.isascii() and letter.isalnum())[:24] or "motif"
    else:
        notes = args["notes"]
    made = motif_module.write(motif_module.develop(notes, lean=motif_module.leaning(root), **options), root, f"{name}-{datetime.now():%Y%m%d-%H%M%S}")
    for row in made["versions"]:                             # the notes are in the files; the answer stays short
        for field in ("notes", "bass", "shifts"):
            row.pop(field)
    made.pop("motif")
    made["next"] = "let the owner hear the sound file and choose; then chosen {id, keep, reject, words, decided_by: owner}, or develop with like {id, version}"
    return {"ok": True, "action": "develop", "result": made}


def midi(request: dict, *, root: Path | None = None, predicates: registry.Predicates | None = None) -> dict:
    """Standard MIDI files inside the workspace, and FL's own scores. ``request["action"]``: inspect, read, write, scores, read_score, write_score, develop, chosen."""
    prepared = _prepare(request, "midi", "midi.", root, predicates)
    if isinstance(prepared, dict):
        return prepared
    operation, args, root = prepared
    action = operation.command
    try:
        if action == "inspect":
            found = _resolve_midi(args["path"], root)
            if "paths" not in found:
                return found
            return {"ok": True, "action": action, "result": midi_files.inspect_midi(found["paths"]["path"])}
        if action == "read":
            found = _resolve_midi(args["path"], root)
            if "paths" not in found:
                return found
            options = {key: value for key, value in args.items() if key != "path"}
            return {"ok": True, "action": action, "result": midi_files.read_midi(found["paths"]["path"], **options)}
        if action == "scores":
            return {"ok": True, "action": action, "result": scores.catalogue(**args)}
        if action == "read_score":
            path = scores.locate(args["path"]) or resolve_in_workspace(args["path"], root, suffix=".fsc")
            if isinstance(path, dict):
                return {**path, "message": f"{path['message']}; ids come from action scores"}
            return {"ok": True, "action": action, "result": scores.read(path, **{key: value for key, value in args.items() if key != "path"})}
        if action == "write_score":
            target = resolve_in_workspace(args["path"], root, suffix=".fsc", must_exist=False)
            if isinstance(target, dict):
                return {**target, "message": f"path: {target['message']}"}
            result = scores.write(
                target,
                args["notes"],
                ppq=args.get("ppq", scores.DEFAULT_PPQ),
                version=args.get("version", scores.DEFAULT_VERSION),
            )
            result["path"] = target.relative_to(root).as_posix()
            return {"ok": True, "action": action, "result": result}
        if action == "develop":
            return _develop(args, root)
        if action == "chosen":
            return {"ok": True, "action": action, "result": motif_module.choose(root, args["id"], args.get("keep") or [], args.get("reject") or [], args["words"])}
        target = resolve_in_workspace(args["path"], root, suffix=(".mid", ".midi"), must_exist=False)
        if isinstance(target, dict):
            return {**target, "message": f"path: {target['message']}"}
        ts = args.get("time_signature", [4, 4])
        result = midi_files.write_midi(
            target, args["notes"],
            bpm=args.get("bpm", 120.0), ppq=args.get("ppq", 480),
            time_signature=ts, track_name=args.get("track_name"),
            midi_channel=args.get("midi_channel", 0),
        )
        result["path"] = target.relative_to(root).as_posix()
        return {"ok": True, "action": action, "result": result}
    except (midi_files.MidiFileError, scores.ScoreError) as exc:
        return _error(exc.code, exc.message)
    except motif_module.MotifError as exc:
        return _error(exc.code, exc.message)
    except flp_format.FlpError as exc:
        return _error("MIDI_INVALID", str(exc))
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        return _error("MIDI_ERROR", redact.paths(f"{type(exc).__name__}: {exc}", root))


# ------------------------------------------------------------------ presets

def presets(request: dict, *, root: Path | None = None, predicates: registry.Predicates | None = None,
            roots: list[dict[str, Any]] | None = None) -> dict:
    """Read-only FL Studio .fst preset scanner. ``request["action"]``: list, inspect, similar."""
    prepared = _prepare(request, "presets", "presets.", root, predicates)
    if isinstance(prepared, dict):
        return prepared
    operation, args, root = prepared
    action = operation.command
    try:
        if action == "list":
            options = {key: value for key, value in args.items()}
            if "format" in options:
                options["fmt"] = options.pop("format")
            result = preset_scan.list_presets(roots=roots, **options)
            return {"ok": True, "action": action, "result": result}
        if action == "similar":
            return {"ok": True, "action": action, "result": preset_similar.similar(args.pop("id"), roots=roots, workspace_root=root, **args)}
        result = preset_scan.inspect_preset(args["id"], roots=roots, workspace_root=root, **({"values": True} if args.get("values") else {}))
        return {"ok": True, "action": action, "result": result}
    except preset_scan.PresetScanError as exc:
        return _error(exc.code, exc.message)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return _error("PRESET_SCAN_ERROR", redact.paths(f"{type(exc).__name__}: {exc}", root))
