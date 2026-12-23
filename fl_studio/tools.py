"""Plain functions behind the MCP tools, testable without MCP.

Every function returns a JSON-serialisable dict. Failures are structured results
(``{"ok": False, "code": ..., "message": ...}``), never raw tracebacks.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import wave
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Callable
from xml.etree import ElementTree

from . import (argspec, batch, session_binding, audio_prep, capability_view, composite, edit_loop, diagnose, redact, knowledge, limits, open_project,
               project_save, registry, sample_paths, write, write_rules)
from .bank import audition as bank_audition, store as bank_store
from .file_tools import audio_analyze, plan_check  # noqa: F401  (tools served by fl_studio.server)
from .file_tools import flp as _flp, resolve_in_workspace
from .flp import build as flp_build, format as flp_format, verify as flp_verify
from .music import measure, pipeline, plan as music_plan
from .providers import analysis, gopher, launcher, loopcloud, midi, render

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
SLUG_MAX = 40


def _error(code: str, message: str, **extra: Any) -> dict:
    return {"ok": False, "code": code, "message": message, **extra}


def slugify(title: object) -> str:
    """Lowercase a-z0-9 and dashes, at most 40 characters, "run" when nothing is left."""
    text = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") if isinstance(title, str) else ""
    return text[:SLUG_MAX].strip("-") or "run"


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


def music_run(plan: dict, stems: bool = False, *, root: Path | None = None,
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
        text = json.dumps(plan, indent=2, ensure_ascii=False)
        run_dir = _new_run_dir(root, plan.get("title"), stamp)
        (run_dir / "plan.json").write_text(text, encoding="utf-8")
        record = pipeline.run(run_dir / "plan.json", run_dir, stems=stems, renderer=renderer,
                              fl_running=fl_running, root=root, analyser=analyser)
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


def project_render(path: str, bpm: float | None = None, bars: int | None = None, reference: str | None = None,
                   max_chars: int = limits.DEFAULT_MAX_CHARS, *, root: Path | None = None,
                   renderer: pipeline.Renderer | None = None, fl_running: Callable[[], bool] | None = None,
                   predicates: registry.Predicates | None = None, now: Callable[[], datetime] | None = None,
                   analyser: pipeline.Analyser | None = None, backend: Any | None = None) -> dict:
    """Render a saved FLP (FL closed, one attempt) into a new projects/_runs/ directory and measure the WAV."""
    given = {"path": path, "bpm": bpm, "bars": bars, "reference": reference}
    spec = registry.find_operation("project.render").args
    violation = argspec.validate_args({k: v for k, v in given.items() if v is not None}, spec)
    if violation:
        return _error("INVALID_ARGUMENT", f"{violation[0]}: {violation[1]}")
    if limits.check_max_chars(max_chars):
        return _error("INVALID_ARGUMENT", limits.check_max_chars(max_chars))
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
        return _error("FL_RUNNING", "FL Studio is running; nothing was rendered")
    try:
        data = source.read_bytes()
        project = flp_format.Project.parse(data)
        numerator, denominator = flp_build._project_meter(project)
    except (OSError, ValueError) as exc:
        return _error("FLP_UNSUPPORTED", redact.paths(f"{type(exc).__name__}: {exc}", root))
    tempo = bpm if bpm is not None else project.tempo
    if not tempo:
        return _error("INVALID_ARGUMENT", "the project states no tempo: give bpm")
    beats_per_bar = numerator * 4 / denominator
    bars_from = "argument"
    if bars is None:
        bars, bars_from = _playlist_bars(project, project.ppq * beats_per_bar), "playlist"
    try:
        run_dir = _new_run_dir(root, source.stem, (now or (lambda: datetime.now(timezone.utc)))())
        record: dict = {"started_at": pipeline._now(), "project": source.relative_to(root).as_posix(),
                        "project_sha256": hashlib.sha256(data).hexdigest(),
                        "evidence_level": "native_render_closed_fl" if renderer is None else "synthetic",
                        "bpm": tempo, "time_signature": [numerator, denominator], "render": {},
                        "measurements": {}, "checks": []}
        info, failure = pipeline._render(renderer or render.native_render, source, run_dir, record["project_sha256"])
        if failure:
            failure["message"] = redact.paths(failure["message"], root)
            record = pipeline._fail_run(record, run_dir, failure)
        else:
            record["render"]["mix"] = pipeline._render_record(info)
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
            failed = any(not check["passed"] for check in record["checks"]) or "comparison_error" in record
            record = pipeline._finish(record, run_dir, "needs_attention" if failed else "ok")
    except (RuntimeError, TypeError, ValueError, OSError, ImportError) as exc:
        return _error("RUN_ERROR", redact.paths(f"{type(exc).__name__}: {exc}", root))
    result = {"ok": record["status"] == "ok", "status": record["status"],
              "run_dir": run_dir.relative_to(root).as_posix(), "record": record,
              "note": "measurements of the render, not an audition"}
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


def kb(action: str, query_or_id: str, offset: int = 0, limit: int | None = None) -> dict:
    """Search the knowledge base (``search``) or read one chapter by its path (``read``), paged by characters
    (``offset``, ``limit``; default page 20000, the result says ``next_offset`` when more follows). For ``search``
    ``limit`` is the number of hits (default 8, max 50) and the result says ``total_matches``."""
    if action not in ("search", "read"):
        return _error("INVALID_ARGUMENT", "action must be 'search' or 'read'")
    try:
        found = (knowledge.kb_search(query_or_id, limit) if action == "search"
                 else knowledge.kb_read(query_or_id, None, offset, limit))
    except knowledge.KbError as exc:
        return _error("KB_ERROR", str(exc), **exc.extra)
    except (ValueError, OSError) as exc:
        return _error("KB_ERROR", str(exc))
    return {"ok": True, **found}


# ------------------------------------------------------------------ fl_state (live reads, MIDI bridge)

_STATE_PREFIX = "fl.state."
_default_bridge: midi.MidiBridge | None = None
_default_bridge_lock = threading.Lock()


def _get_default_bridge() -> midi.MidiBridge:
    """The process-wide bridge, created on first use; creating it opens no port."""
    global _default_bridge
    with _default_bridge_lock:
        if _default_bridge is None:
            _default_bridge = midi.MidiBridge()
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


def _script_outdated_proof(message: str, command: str, live_bridge: midi.MidiBridge) -> bool:
    """Proof that the running script is older than the catalogued one: the dispatch gate's refusal text for an
    unknown command, or a reported source hash outside write_rules.accepted_source_hashes(). A "project is loading"
    refusal alone is neither (it is a normal refused/busy result)."""
    if midi.unknown_command_refusal(message, command):
        return True
    try:
        reported = live_bridge.read("ping")["session"].get("bridge_source_sha256")
    except Exception:  # noqa: BLE001 - no answer is no proof
        return False
    return isinstance(reported, str) and bool(reported) and reported not in write_rules.accepted_source_hashes()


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
    except midi.BridgeError as exc:
        if (exc.code == "BRIDGE_REJECTED" and operation.command in midi.EXTENSION_READ_COMMANDS
                and _script_outdated_proof(exc.message, operation.command, bridge or _get_default_bridge())):
            return _error("BRIDGE_SCRIPT_OUTDATED",
                          f"the running bridge script does not know {operation.command!r}: FL still runs an older "
                          "installed copy of device_UniversalBridge.py. Install the current script and restart FL "
                          "(or reload the script); see docs/BRIDGE-INSTALL.md. Nothing was changed in FL.",
                          outcome="refused")
        return failure(exc.code, redact.paths(exc.message), outcome=exc.outcome)
    reply = {"ok": True, "scope": scope, "result": answer["result"], "session": answer["session"],
             "route": {"provider": route.provider, "evidence": route.evidence}}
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
        source = catalogue or _get_default_catalogue()
        if action == "find":
            result = source.search(**args)
        elif action == "similar":
            result = source.similar(args.pop("id"), **args)
        elif action == "details":
            result = source.details(args["id"])
        elif action == "tags":
            result = source.tag_values(args.get("category"))
        else:
            result = source.stats()
    except ValueError as exc:
        return _error("INVALID_ARGUMENT", str(exc))
    except (RuntimeError, OSError, TimeoutError, sqlite3.Error, ElementTree.ParseError) as exc:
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


def audio_prepare(request: dict, *, root: Path | None = None, now: Callable[[], datetime] | None = None,
                  predicates: registry.Predicates | None = None) -> dict:
    """Prepare or slice a WAV into NEW files under the workspace. Sources are read-only, nothing is overwritten.

    ``request["action"]`` is ``prepare`` (tempo-adjust one fragment, needs FFmpeg), ``slice`` (cut
    regions) or ``normalize`` (peak-normalised copy of a short WAV; the source may also be written as
    the ``%FLStudioFactoryData%`` form. Output goes to ``output_dir`` (must resolve inside the workspace) or, by default, a new
    folder under projects/_prepared/.
    """
    if not isinstance(request, dict):
        return _error("INVALID_ARGUMENT", "request must be an object")
    action = request.get("action")
    if action not in ("prepare", "slice", "normalize", "ab_pack"):
        return _error("UNKNOWN_ACTION", f"unknown action {str(action)[:80]!r}", actions=["prepare", "slice", "normalize", "ab_pack"])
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
    if action == "ab_pack":
        return _ab_pack(args, root, (now or (lambda: datetime.now(timezone.utc)))())
    source = Path(args["source"])
    if action == "normalize" and args["source"].upper().startswith(sample_paths.FACTORY_TOKEN.upper() + "\\"):
        factory = sample_paths.factory_root()
        source = factory / PureWindowsPath(args["source"][len(sample_paths.FACTORY_TOKEN) + 1:])
        if not source.is_file() or not source.resolve().is_relative_to(factory.resolve()):
            return _error("FILE_NOT_FOUND", "source is not a file below the FL factory-data root")
    source = source if source.is_absolute() else root / source
    if not source.is_file():
        return _error("FILE_NOT_FOUND", "source is not a file")
    source = source.resolve()
    stamp = (now or (lambda: datetime.now(timezone.utc)))()
    folder = _prepared_output_dir(root, args.pop("output_dir", None), source, stamp)
    if isinstance(folder, tuple):
        return _error(*folder)
    produced = {"prepare": "prepared.wav", "slice": "slices", "normalize": "normalized.wav"}[action]
    if (folder / produced).exists():
        return _error("OUTPUT_EXISTS", "refusing to overwrite an existing output")
    args["source"] = str(source)
    try:
        if action == "prepare":
            result = audio_prep.prepare(args.pop("source"), args.pop("source_bpm"), args.pop("target_bpm"),
                                        args.pop("start_s"), args.pop("end_s"), folder, **args)
        elif action == "normalize":
            result = audio_prep.normalize_copy(args.pop("source"), folder, args.pop("peak_dbfs", -1.0))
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


def _ab_pack(args: dict, root: Path, stamp: datetime) -> dict:
    sources = [Path(item) if Path(item).is_absolute() else root / item for item in args["sources"]]
    if not sources or not all(source.is_file() for source in sources):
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


# ------------------------------------------------------------------ guarded writes (docs/WRITE-STACK.md)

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


def fl_set(operation: str, args: dict, session_fingerprint: str, expected_before: dict | None = None, *,
           writer: write.GuardedWriter | None = None) -> dict:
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
    return _tool_receipt("fl_set", operation, args, session_fingerprint, expected_before, writer)


def fl_open_project(path: str, session_fingerprint: str | None = None, allow_start: bool = False, *,
                    root: Path | None = None, writer: write.GuardedWriter | None = None,
                    bridge: midi.MidiBridge | None = None, runner: Callable[[list[str]], Any] | None = None,
                    sleep: Callable[[float], None] | None = None, clock: Callable[[], float] | None = None,
                    fl_running: Callable[[], bool] | None = None, find_exe: Callable[[], Path | None] | None = None,
                    predicates: registry.Predicates | None = None, poll_interval_s: float = 2.0,
                    poll_timeout_s: float = 180.0) -> dict:
    """Open a saved FLP (inside the workspace) in FL by starting FL's executable with the file.

    While FL runs it needs the observed ``session_fingerprint`` and refuses (PROJECT_DIRTY, TRANSPORT_BUSY,
    SESSION_CHANGED, WRITES_LATCHED) unless the live project is clean and idle; FL not running needs
    ``allow_start=true``. After the launch it waits (every 2 s, up to 60 s) for the session fingerprint to
    change and compares the loaded project with the file. An unobserved load latches all writes.
    """
    try:
        registry.select_route("fl.project.open", predicates=predicates)
    except registry.NoRoute as exc:
        return _error("NO_ROUTE", str(exc), unmet=exc.unmet)
    writer = writer or _get_default_writer()
    live_bridge = bridge or writer.bridge
    return open_project.open_project(
        path, session_fingerprint, allow_start, root=(Path(root) if root else WORKSPACE_ROOT).resolve(),
        writer=writer, state=lambda scope: fl_state(scope, None, None, bridge=live_bridge, predicates=predicates),
        runner=runner or launcher.launch, find_exe=find_exe or launcher.find_fl_executable,
        fl_running=fl_running or render.fl_is_running, sleep=sleep, clock=clock,
        poll_interval_s=poll_interval_s, poll_timeout_s=poll_timeout_s)


def fl_edit_project(request: dict, session_fingerprint: str, *, root: Path | None = None,
                    writer: write.GuardedWriter | None = None, bridge: midi.MidiBridge | None = None,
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


def fl_save_version(session_fingerprint: str, reference_flp: str | None = None, saved_flp: str | None = None, *,
                    writer: write.GuardedWriter | None = None) -> dict:
    """Save a new project version (never overwrites). After an applied save the saved file is compared with
    ``reference_flp`` when both files are known; otherwise ``content_verified`` is null with the reason."""
    writer = writer or _get_default_writer()
    # "Save new version" renames FL's active file: the record of the file fl_open_project requested is no longer
    # meaningful. Cleared BEFORE the send, whatever the writer then decides (a failing clear changes nothing).
    try:
        session_binding.clear(writer.state_dir)
    except Exception:  # noqa: BLE001 - invalidation must never change the outcome of the save
        pass
    receipt = writer.write("project.save_new_version", {}, session_fingerprint, None, tool="fl_save_version")
    if receipt.get("outcome") != write.APPLIED:
        return receipt
    receipt.update(_content_check(receipt, reference_flp, saved_flp))
    if receipt["content_verified"] is False:
        latch = writer.latch_now(receipt, "the saved file differs from the reference")
        receipt.update(ok=False, latch_id=latch["latch_id"])
    return receipt


def fl_save_project(session_fingerprint: str, project_flp: str, confirm_overwrite: bool = False, *,
                    root: Path | None = None, writer: write.GuardedWriter | None = None,
                    bridge: midi.MidiBridge | None = None, predicates: registry.Predicates | None = None,
                    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                    file_timeout_s: float = 10.0, window_proof: Callable[[str], dict] | None = None) -> dict:
    """DISABLED BY DESIGN: always refused through MCP (operation ``project.save`` is permanently non-selectable,
    owner's decision 19.11.2026 after the second Codex review). Use ``fl_save_version``, which never overwrites.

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
                mutation_held=write.mutation_held)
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
    """The sound bank: ``request["action"]`` is list, get, audition, verdict or pick (docs/SOUND-BANK.md).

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
                              analyser=analyser, ffmpeg=ffmpeg, now=now)
    except bank_store.BankError as exc:
        return _error(exc.code, exc.message)
    except (OSError, ValueError) as exc:
        return _error("BANK_ERROR", f"{type(exc).__name__}: {exc}")
    reply = {"ok": True, "action": action, "result": result,
             "route": {"provider": route.provider, "evidence": route.evidence}}
    return limits.limit(reply, max_chars, "more rows than fit in max_chars: add filters (role, kind, status), "
                        "lower limit or raise max_chars; 'omitted' says how many are left", field="result")


def _bank_action(action: str, args: dict, root: Path, path: Path, **audition_kwargs: Any) -> dict:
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
                                                                    for e in found[:limit]]}
    found = bank_store.list_entries(data, role=args.get("role"), kind=args.get("kind"), status=args.get("status"))
    return {"count": len(found), "sounds": [_bank_row(e) for e in found[:limit]]}
