"""Default render and process-check adapters for the pipeline.

``native_render`` drives ``fl_studio.render.saved_project`` (vendored from PostFader) and is imported lazily:
nothing here needs that package until a render is requested. ``fl_is_running`` is the strict
"FL may be running" check. Both are injectable seams in ``fl_studio.music.pipeline``.
"""
from __future__ import annotations

import csv
import io
import os
import subprocess
import time
from pathlib import Path
from typing import Callable

from ..flp.format import Project

RENDER_LIMIT_S = 300.0
POLL_TIMEOUT_S = 20
CANCEL_SETTLE_S = 30.0
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "timed_out"}
FL_IMAGE_NAMES = {"fl64.exe", "fl.exe"}


def _load_spr():
    """The vendored render module, or None when it is not importable (numpy, soundfile or pydantic missing)."""
    try:
        from fl_studio.render import saved_project as saved_project_render
    except ImportError:
        return None
    return saved_project_render


def _tasklist_rows() -> list[list[str]]:
    """Strict local reader: system tasklist.exe, return code 0, at least one 5-field CSV record."""
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tasklist.exe"
    listing = subprocess.run([str(exe), "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             errors="replace", timeout=30, check=True).stdout
    rows = [row for row in csv.reader(io.StringIO(listing)) if len(row) == 5]
    if not rows:
        raise ValueError("process list could not be parsed")
    return rows


def fl_is_running() -> bool:
    """True when FL runs. A list that cannot be read is read once more; then any doubt counts as running."""
    spr = _load_spr()
    for _ in range(2):
        try:
            if spr is not None:
                spr._require_windows_fl_closed()  # raises when FL runs or the list cannot be verified
                return False
            return any(row[0].casefold() in FL_IMAGE_NAMES for row in _tasklist_rows())
        except Exception as exc:  # noqa: BLE001
            if spr is not None and exc.__cause__ is None:       # FL was seen; an unreadable list has a cause
                return True
    return True


def unknown_state(status: str | None, may_run: bool | None, exit_observed: bool | None) -> bool:
    """True when the renderer's final state is unconfirmed. None (not reported) never counts."""
    if status is not None and status not in TERMINAL_STATUSES:
        return True
    if may_run:
        return True
    return status not in (None, "completed") and exit_observed is False


def _wait_step(jobs, job_id: str, budget: float):
    """One wait bounded by the remaining budget; a wait timeout just re-reads the status."""
    try:
        return jobs.wait(job_id, timeout=min(POLL_TIMEOUT_S, budget))
    except TimeoutError:
        return jobs.status(job_id)


def _job_info(job, started: float, clock: Callable[[], float], **override: object) -> dict:
    info = {"wav": job.result.path if job.result else None, "seconds": round(clock() - started, 1),
            "return_code": job.process_return_code, "job_id": job.job_id, "status": job.status,
            "application_exit_observed": job.application_exit_observed,
            "renderer_may_be_running": job.renderer_may_be_running, "error": job.error}
    return info | override


PATTERN_WARNING = "The project was saved in Pattern mode: FL renders the selected pattern, not the playlist."


def _pattern_warning(flp_path: Path) -> dict:
    """For callers below project_render, which refuses such a project by itself."""
    try:
        return {"warning": PATTERN_WARNING} if Project.parse(Path(flp_path).read_bytes()).pattern_mode() else {}
    except (OSError, ValueError):       # not readable by our parser: FL may still render it
        return {}


def native_render(flp_path: Path, out_dir: Path, *, clock: Callable[[], float] = time.monotonic) -> dict:
    """Render a saved FLP with FL closed; report the job's final state instead of raising on failure."""
    spr = _load_spr()
    if spr is None:
        raise RuntimeError("fl_studio.render.saved_project is not importable (numpy, soundfile and pydantic are required)")
    jobs = spr.SavedProjectRenderJobs()
    unknown = True  # until the final state is read, shutdown must not block
    started = clock()
    deadline = started + RENDER_LIMIT_S
    job = None
    try:
        job = jobs.start(spr.SavedProjectRenderRequest(
            project_path=str(flp_path), output_directory=str(out_dir / "render"),
            timeout_seconds=int(RENDER_LIMIT_S)))
        while not job.terminal and deadline - clock() > 0:
            job = _wait_step(jobs, job.job_id, deadline - clock())
        if not job.terminal:  # deadline: request cancellation, then confirm it for a bounded time
            job = jobs.cancel(job.job_id)
            settle = clock() + CANCEL_SETTLE_S
            while not job.terminal and settle - clock() > 0:
                job = _wait_step(jobs, job.job_id, settle - clock())
        info = _job_info(job, started, clock, **_pattern_warning(flp_path))
        unknown = unknown_state(info["status"], info["renderer_may_be_running"],
                                 info["application_exit_observed"])
        return info
    except Exception as exc:  # noqa: BLE001 - once a job exists its process state is unconfirmed
        if job is None:
            raise
        return _job_info(job, started, clock, renderer_may_be_running=True,
                         error=f"{type(exc).__name__}: {exc}")
    finally:
        jobs.shutdown(wait=not unknown)
