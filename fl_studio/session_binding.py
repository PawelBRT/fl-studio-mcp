"""A RECORD of the load this package requested for the current FL session (epoch). Not proof of the open path.

``fl_open_project`` starts FL's executable with one resolved workspace path and then observes a NEW session
fingerprint whose project matches that file by content signature. That pair (new session fingerprint, full resolved
path) is recorded here. It says what this server ASKED FL to open when the epoch began, nothing more:

- It is a necessary condition for ``project.save`` (a session FL was started with by hand, or a same-name copy in
  another folder, never matches), NOT authoritative proof of which file FL has open now.
- The scenario that defeats it (second Codex review, 19.11.2026): the server opens ``A\\Mix.flp``; the user does "Save
  as" to ``B\\Mix.flp`` by hand. The session fingerprint, the file name, the window title and the content are all
  unchanged, so a save requested for A passes every check while FPT_Save overwrites B. FL exposes no project path and no
  event for a path change.
- A new epoch with a matching content signature is not causal proof either: the signature shows that the loaded
  project looks like the file, not that FL opened that very path.

For that reason ``project.save`` is permanently disabled through MCP (see ``project_save``). The record is invalidated
explicitly (``clear``) before a "save new version" is sent and whenever a save ends unknown.

One record is kept (the latest load), in the writer's private state directory (never in the repository).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

FILE_NAME = "session-binding.json"


def record(state_dir: Path | str, session_fingerprint: str, path: Path | str) -> dict:
    """Remember that ``session_fingerprint`` began with a load of ``path`` (replaces any earlier record)."""
    entry = {"session_fingerprint": session_fingerprint, "path": str(Path(path).resolve()),
             "recorded_at": datetime.now(timezone.utc).isoformat()}
    folder = Path(state_dir)
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / (FILE_NAME + ".tmp")
    temporary.write_text(json.dumps(entry, indent=1) + "\n", encoding="utf-8")
    os.replace(temporary, folder / FILE_NAME)
    return entry


def bound_path(state_dir: Path | str, session_fingerprint: str) -> Path | None:
    """The path recorded for exactly this session fingerprint, or None (no record, another session, unreadable)."""
    try:
        entry = json.loads((Path(state_dir) / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or not isinstance(session_fingerprint, str) or not session_fingerprint:
        return None
    if entry.get("session_fingerprint") != session_fingerprint or not isinstance(entry.get("path"), str):
        return None
    return Path(entry["path"])


def clear(state_dir: Path | str) -> bool:
    """Remove the record (a missing file is fine). Never raises; True when no record remains."""
    try:
        (Path(state_dir) / FILE_NAME).unlink(missing_ok=True)
        return not (Path(state_dir) / FILE_NAME).exists()
    except Exception:  # noqa: BLE001 - invalidation must never change the outcome of the caller
        return False
