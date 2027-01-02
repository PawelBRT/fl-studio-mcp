"""What is ready on this computer and what is missing, with one way to fix each gap: ``python -m fl_studio.doctor``.

Reads only: nothing is installed, downloaded, sent to FL or written, and no MIDI port is opened. The same answer goes to a
model through ``guide()`` (short) and ``guide(task="setup")`` (full). It carries no user paths.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Callable

from . import diagnose, open_ear, redact, separate
from .music import plan
from .providers import launcher

PACKAGES = {"numpy": "numpy", "scipy": "scipy", "soundfile": "soundfile", "pyloudnorm": "pyloudnorm", "jsonschema": "jsonschema",
            "rtmidi": "python-rtmidi", "anyio": "anyio", "pydantic": "pydantic", "mcp.server.mcpserver": "mcp"}
LIVE = "reading and changing an open project"
# check name of fl_studio.diagnose -> not a gap of the installation when FL is simply closed
_MOMENTARY = {"fl_running"}


def _no_paths(text: str) -> str:
    """A port name comes from a setting: whatever looks like a path in it is not repeated."""
    return re.sub(r"(?:[A-Za-z]:|\\\\|/)[\\/][^'\"\]]*", "<path>", redact.paths(text))


def _packages() -> tuple[bool, str, str]:
    def there(module: str) -> bool:
        try:
            return importlib.util.find_spec(module) is not None
        except ImportError:
            return False

    gone = [name for module, name in PACKAGES.items() if not there(module)]
    return not gone, "all packages are installed" if not gone else "missing: " + ", ".join(gone), \
        "in the repository folder run: .venv\\Scripts\\python.exe -m pip install -r requirements.txt"


def _python() -> tuple[bool, str, str]:
    return sys.version_info >= (3, 12), "Python " + ".".join(str(n) for n in sys.version_info[:3]), \
        "install Python 3.12 or newer and create .venv again (README.md, Install)"


def _fl_installed() -> tuple[bool, str, str]:
    ok = launcher.find_fl_executable() is not None
    return ok, "FL Studio is installed" if ok else "FL64.exe was not found", \
        "install FL Studio 2026, or set FL_STUDIO_PATH to FL64.exe in the server's env"


def _ffmpeg() -> tuple[bool, str, str]:
    ok = shutil.which("ffmpeg") is not None
    return ok, "FFmpeg is on the PATH" if ok else "FFmpeg is not on the PATH", \
        "the user installs FFmpeg (https://ffmpeg.org/download.html), puts it on the PATH and restarts the client"


def _templates(root: Path) -> tuple[bool, str, str]:
    names = {p.name for folder in (root / plan.USER_TEMPLATE_DIR, plan.PACKAGED_TEMPLATE_DIR) if folder.is_dir()
             for p in folder.glob("*.template.json")}
    return bool(names), f"{len(names)} project template(s)", \
        "flp starter_template makes a first one from FL's own sounds; or from a project of the user: flp scan_template, then flp save_template (docs/TEMPLATES.md)"


def _stems(root: Path) -> tuple[bool, str, str]:
    splits = separate.available(root)
    ready = [name for name, missing in splits.items() if not missing]
    if ready:
        return True, "ready: " + ", ".join(ready), ""
    return False, "missing: " + ", ".join(dict.fromkeys(m for missing in splits.values() for m in missing)), \
        "optional; the user installs it (docs/TOOLS.md, audio_prepare separate). Ask before any download"


def _music_reading(root: Path) -> tuple[bool, str, str]:
    readings = open_ear.available(root)
    ready = [name for name, missing in readings.items() if not missing]
    if ready:
        return True, "ready: " + ", ".join(ready), ""
    return False, "missing: " + ", ".join(dict.fromkeys(m for missing in readings.values() for m in missing)), \
        "comes with the program; install what is missing (Visual C++ from Microsoft's own site), then start the application again. The older reading works meanwhile. Ask before any download"


def examine(root: Path, *, connection: Callable[[], dict] | None = None, probes: dict | None = None) -> dict:
    """``{"ready", "missing", "checks", "next_step"}``. A check that cannot run has ``ok`` None and never raises."""
    given = probes or {}
    plan_of_checks = (
        ("python", "everything", True, _python), ("packages", "everything", True, _packages),
        ("fl_installed", "rendering and " + LIVE, True, _fl_installed), ("ffmpeg", "MP3, tempo change, stems", False, _ffmpeg),
        ("template", "building a new track (music_run)", False, lambda: _templates(root)),
        ("stem_separation", "splitting a song into stems", False, lambda: _stems(root)),
        ("music_reading", "finding bars and chords in a recording", False, lambda: _music_reading(root)),
    )
    rows: list[dict] = []
    for name, needed_for, required, probe in plan_of_checks:
        try:
            ok, detail, fix = given.get(name, probe)()
        except Exception as exc:  # noqa: BLE001 - a check must never stop the others
            ok, detail, fix = None, f"could not check ({type(exc).__name__})", ""
        rows.append({"check": name, "ok": ok, "needed_for": needed_for, "required": required, "detail": redact.paths(detail),
                     **({"fix": fix} if ok is False else {})})
    try:
        link = (connection or diagnose.diagnose)()
        advice = link.get("advice") or {}
        link = {"advice": {str(k): redact.paths(str(v)) for k, v in advice.items()},
                "checks": [{"check": str(r["check"]), "ok": r["ok"], "detail": _no_paths(str(r["detail"]))} for r in link["checks"]]}
    except Exception as exc:  # noqa: BLE001
        link = {"checks": [{"check": "connection", "ok": None, "detail": f"could not check ({type(exc).__name__})"}], "advice": {}}
    for row in link["checks"]:
        fix = (link.get("advice") or {}).get(row["check"])
        rows.append({"check": row["check"], "ok": row["ok"], "needed_for": LIVE, "required": row["check"] not in _MOMENTARY,
                     "detail": row["detail"], **({"fix": fix} if row["ok"] is False and fix else {})})

    failed = [row for row in rows if row["ok"] is False]
    lasting = [row for row in failed if row["check"] not in _MOMENTARY]
    first = next((row for row in lasting if row["required"]), None)
    state = {row["check"]: row["ok"] for row in rows}
    works = lambda *names: all(state.get(name) is True for name in names)  # noqa: E731
    unsure = [row["check"] for row in rows if row["ok"] is None and row["required"]]
    base = works("python", "packages")
    live = base and works("fl_installed", *(row["check"] for row in link["checks"]))
    ready = {
        "live_control": live, "project_files": base, "render": base and works("fl_installed"),
        "new_track": base and works("fl_installed", "template"), "mp3_and_tempo": base and works("ffmpeg"),
        "stem_separation": base and works("stem_separation"),
    }
    if first:
        step = f"{first['check']}: {first.get('fix') or first['detail']}"
    elif unsure:
        step = "Could not check: " + ", ".join(unsure) + ". Try once more; if it stays so, tell the user what could not be checked."
    elif state.get("fl_running") is False:
        step = "The installation is complete. For live work the user starts FL Studio; files, renders and measurements work with FL closed."
    else:
        step = "Ready. Pick the recipe of the job with guide(task=...)."
    return {"ready": ready, "missing": [row["check"] for row in lasting], "not_checked": unsure, "checks": rows, "next_step": step}


def short(answer: dict) -> dict:
    """The part a model needs at the start of a session."""
    return {"ready": answer["ready"], "missing": answer["missing"], "next_step": answer["next_step"],
            **({"not_checked": answer["not_checked"]} if answer["not_checked"] else {}),
            **({"more": "guide(task='setup') tells how to fix each gap"} if answer["missing"] else {})}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    in_client = "FL_BRIDGE_MIDI_PORT" in os.environ
    def connection() -> dict:
        found = diagnose.diagnose()
        if not in_client:  # these two live in the client's env; a plain window cannot judge them
            found["checks"] = [row for row in found["checks"] if row["check"] not in ("midi_enabled", "port_configured")]
        return found

    answer = examine(Path(__file__).resolve().parents[1], connection=connection)
    for row in answer["checks"]:
        mark = {True: "OK     ", False: "MISSING", None: "?      "}[row["ok"]]
        print(f"{mark} {row['check']}: {row['detail']}" + ("" if row["required"] or row["ok"] else "  [optional]"))
        if row.get("fix"):
            print(f"        -> {row['fix']}")
    if not in_client:
        print("\nThe MIDI settings (FL_BRIDGE_...) belong to the env of the MCP client; this window does not have them.")
    print("\nNext step: " + answer["next_step"])
    return 0 if not any(row["ok"] is not True and row["required"] for row in answer["checks"]) else 1


if __name__ == "__main__":
    sys.exit(main())
