"""Plain save of the OPEN project (operation ``project.save``): it OVERWRITES the project file.

PERMANENTLY DISABLED (evidence ``documented``; disabled by design after a review): through MCP
this operation is always refused (``EVIDENCE_TOO_LOW``). Reason: the session binding records which file the server
OPENED, not which file FL has open now. The server opens ``A\\Mix.flp``; the user does "Save as" to ``B\\Mix.flp`` by hand
(same session fingerprint, same file name, same content, same window title); a save requested for A passes every check
and FPT_Save overwrites B, and the host notices only afterwards. FL's API gives no way to track a path change, and a new
epoch with a matching content signature is not causal proof that FL opened the path that was handed over. The supported
way to save is ``fl_save_version`` ("save new version", which never overwrites). The code and its guards stay (reachable
only in-process through ``min_evidence``, e.g. the live trials on scratch copies); ``tests`` document the hole.

``tools.fl_save_project`` is the thin MCP-facing wrapper; the logic lives here so that an in-process caller can pass ``min_evidence`` while no MCP tool can (same arrangement as
``fl_studio.composite``).

FL exposes no project path and the bridge script cannot tell an untitled project (whose save would open a Save As
dialog) from a saved one (docs/VENDORED.md, ``cmd_project_save``). The host therefore pins the file before anything
is sent: ``project_flp`` (a workspace path of the .flp that is open in FL, named the way ``fl_edit_project`` names
it) must match the live project by content signature (``open_project.compare_loaded``), ``confirm_overwrite`` must
be true, the transport must be idle and the live project must have unsaved changes (the unsaved flag going to 0 is
the bridge's only evidence). After an applied save the file on disk must have changed (size or sha256);
a finished save with an unchanged file (or a file that cannot be read) is an unknown outcome and latches writes.

Guards (necessary conditions, NOT proof; see the paragraph above): ``project_flp`` must resolve to the path
``session_binding`` recorded for the caller's session fingerprint (the load ``fl_open_project`` requested); before the
send the ONE running FL must show ``<file name>.flp`` at the start of a window title (``fl_window.shows_file``; an
untitled project shows no file name; "Save new version" or "Save as" to another name fails here) and the live project
must match the file by content signature. After the send the same window proof must still hold for the same process,
the file CONTENT must have changed (sha256 or size; a new mtime alone proves nothing), and the SAVED file must match
the live project by content signature. Any post-send doubt is an explicit ``unknown`` outcome with the write latch
set and the binding record cleared (never ``applied``; no exception escapes). "Save as" to the same name in another
folder inside the epoch is the case none of this can see.

Use only for an explicit user request, never on the owner's project to clear an unexpected state (AGENTS.md rule 1).
"""
from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any, Callable

from . import file_tools, fl_window, session_binding, write
from .flp import format as flp_format
from .open_project import compare_loaded

_SESSION = re.compile(r"[0-9a-f]{32}")


def file_state(path: Path) -> dict:
    """mtime, size and sha256 of one file (what a save has to change)."""
    stat = path.stat()
    return {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def content(state: dict) -> tuple:
    """What counts as a changed file: its bytes (size and sha256). A new mtime alone proves nothing."""
    return state["size"], state["sha256"]


def save_project(session_fingerprint: str, project_flp: str, confirm_overwrite: bool, *, root: Path,
                 writer: write.GuardedWriter, state: Callable[[str], dict],
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 file_timeout_s: float = 10.0, min_evidence: str | None = None,
                 window_proof: Callable[[str], dict] | None = None) -> dict:
    """Run the guarded overwrite save; always returns a receipt-shaped dict (``outcome`` refused / applied / unknown).

    ``state(scope)`` is ``fl_state`` bound to the bridge (reads ``project`` and ``channels``).
    ``window_proof(file_name)`` returns ``{"ok", "rows", "pid"}`` (default ``fl_window.shows_file``)."""
    base = root.resolve()
    prove = window_proof or fl_window.shows_file

    def refuse(code: str, message: str, **extra: Any) -> dict:
        return {"kind": "write", "operation": "fl.write.project.save", "outcome": write.REFUSED, "ok": False,
                "code": code, "message": message, "summary": f"refused ({code}): nothing was saved", "verified": None,
                **extra}

    if confirm_overwrite is not True:
        return refuse("CONFIRM_REQUIRED", "confirm_overwrite must be true: this save overwrites the project file")
    if not isinstance(session_fingerprint, str) or not _SESSION.fullmatch(session_fingerprint):
        return refuse("GUARD_MISSING", "session_fingerprint: the observed session fingerprint (32 lowercase hex "
                                       "characters) is mandatory")
    source = file_tools.resolve_in_workspace(project_flp, base, suffix=".flp")
    if isinstance(source, dict):
        return refuse(source["code"], source["message"])
    try:
        data = source.read_bytes()
        if data[:4] != b"FLhd":
            return refuse("FLP_INVALID", "project_flp does not start with the FLhd header")
        flp = flp_format.Project.parse(data)
    except Exception as exc:  # noqa: BLE001 - nothing can be pinned without a readable file
        return refuse("FLP_INVALID", f"{type(exc).__name__}: {exc}")
    try:
        with writer.mutation():
            def read(scope: str) -> tuple[dict | None, dict | None]:
                answer = state(scope)
                if not answer.get("ok"):
                    return None, {"code": "PREREAD_FAILED",
                                  "message": f"{scope}: {answer.get('code')}: {answer.get('message')}"}
                if (answer.get("session") or {}).get("session_fingerprint") != session_fingerprint:
                    return None, {"code": "SESSION_CHANGED", "message": f"{scope} came from a different session than "
                                  "the one the caller observed; read the state again"}
                return answer, None

            info, bad = read("project")
            if bad:
                return refuse(bad["code"], bad["message"])
            live = info["result"] if isinstance(info.get("result"), dict) else {}
            if live.get("playing") or live.get("recording"):
                return refuse("TRANSPORT_BUSY", "FL is playing or recording; stop the transport first")
            if not live.get("unsaved_changes"):
                return refuse("NOTHING_TO_SAVE", "the live project has no unsaved changes: a save could not be "
                              "verified (the unsaved flag is the bridge's only evidence)")
            channels, bad = read("channels")
            if bad:
                return refuse(bad["code"], bad["message"])
            signature = compare_loaded(live, channels["result"], flp, source.stem)
            if not signature["signature_match"]:
                return refuse("PROJECT_FILE_MISMATCH", "the live project does not match project_flp by content "
                              "signature; nothing was saved. Pass the file that is actually open in FL",
                              comparison=[row for row in signature["table"] if row["ok"] is not True])
            recorded = session_binding.bound_path(writer.state_dir, session_fingerprint)
            if recorded is None or recorded != source.resolve():
                return refuse("SESSION_NOT_BOUND", "this FL session was not opened from project_flp by "
                              "fl_open_project (no record of the full path for this session fingerprint, or it "
                              "names another file); open the file with fl_open_project first; nothing was saved",
                              binding={"path_recorded_for_session": recorded is not None,
                                       "path_matches": False})
            bound = prove(source.name)
            if not bound.get("ok"):
                return refuse("SESSION_NOT_BOUND", "no proof that the one running FL shows this file: exactly one "
                              "FL64.exe must run and a window title must start with the file name (an untitled "
                              "project shows none); nothing was saved", binding=bound.get("rows"))
            try:
                before_file = file_state(source)
            except OSError as exc:
                return refuse("FILE_UNREADABLE", f"{type(exc).__name__}: {exc}; nothing was sent")
            receipt = writer.write("project.save", {"confirm_overwrite": True}, session_fingerprint, None,
                                   tool="fl_save_project", min_evidence=min_evidence)
            receipt["project_flp"] = str(source.relative_to(base)) if source.is_relative_to(base) else str(source)
            receipt["signature_before_save"] = {"signature_match": True, "identity_proof": signature["identity_proof"]}
            receipt["binding_before_save"] = bound.get("rows")
            receipt["file_before"] = before_file
            if receipt.get("outcome") != write.APPLIED:
                return receipt

            def unknown(code: str, message: str) -> dict:
                """After the send nothing may escape and nothing may stay 'applied' without proof: unknown + latch."""
                receipt.update(outcome=write.UNKNOWN, ok=False, verified=False, code=code, message=message,
                               summary=f"unknown ({code}): the save may or may not have reached the file; writes are latched")
                try:      # the record can no longer be trusted; a failing clear must never change the outcome
                    session_binding.clear(writer.state_dir)
                    receipt["session_binding_cleared"] = True
                except Exception:  # noqa: BLE001
                    receipt["session_binding_cleared"] = False
                if not receipt.get("latch_id"):
                    try:
                        receipt["latch_id"] = writer.latch_now(receipt, message)["latch_id"]
                    except Exception as latch_exc:  # noqa: BLE001 - the answer must still say unknown
                        receipt["latch_error"] = f"{type(latch_exc).__name__}: {latch_exc}"
                return receipt

            try:
                deadline = clock() + file_timeout_s
                after_file = file_state(source)
                while content(after_file) == content(before_file) and clock() < deadline:
                    sleep(0.25)
                    after_file = file_state(source)
            except Exception as exc:  # noqa: BLE001 - the file cannot be read after the send: outcome in doubt
                return unknown("FILE_CHECK_FAILED", f"the project file could not be read after the send "
                                                    f"({type(exc).__name__}: {exc})")
            receipt["file_after"] = after_file
            receipt["file_changed"] = content(after_file) != content(before_file)
            if not receipt["file_changed"]:
                receipt["file_note"] = ("neither size nor sha256 of the file changed within "
                                        f"{file_timeout_s:g} s (mtime alone is not counted)")
                return unknown("FILE_UNCHANGED", "the bridge reported a finished save but the project file did not change")
            again = prove(source.name)
            receipt["binding_after_save"] = again.get("rows")
            if not again.get("ok") or again.get("pid") != bound.get("pid"):
                return unknown("SESSION_NOT_BOUND", "after the save the running FL no longer shows this file name "
                                                    "(or it is another process)")
            try:
                saved = flp_format.Project.parse(source.read_bytes())
                info_after, bad_after = read("project")
                channels_after, bad_channels = (None, None) if bad_after else read("channels")
                if bad_after or bad_channels:
                    problem = bad_after or bad_channels
                    return unknown("POSTREAD_FAILED", f"the live project could not be read after the save "
                                                      f"({problem['code']}: {problem['message']})")
                after_signature = compare_loaded(info_after["result"], channels_after["result"], saved, source.stem)
            except Exception as exc:  # noqa: BLE001 - the saved file cannot be compared: outcome in doubt
                return unknown("FILE_CHECK_FAILED", f"the saved file could not be compared with the live project "
                                                    f"({type(exc).__name__}: {exc})")
            receipt["signature_after_save"] = {"signature_match": after_signature["signature_match"]}
            if not after_signature["signature_match"]:
                return unknown("FILE_CONTENT_MISMATCH", "the file changed, but its content does not match the live "
                                                        "project by content signature")
            return receipt
    except write.MutationBusy as exc:
        return refuse("BUSY", f"another mutation is in progress: {exc}")


def save_open_file(session_fingerprint: str, *, writer: write.GuardedWriter, look: Callable[[], dict],
                   copies: Callable[[], dict]) -> dict:
    """Ctrl+S on the project that is open, whichever file that is: only for ``keep_safe``, when the owner chose to work on the main
    file (consent of 1.01.2027). Unlike ``save_project`` no file is named, so there is none to mistake for another: FL overwrites
    the file it has open, which is what the owner asked for. Needs a file name in FL's title (a project that was never saved would
    open a Save As window) and FL's own copies switched on, because they hold the file as it was."""
    def refuse(code: str, message: str) -> dict:
        return {"kind": "write", "operation": "fl.write.project.save", "outcome": write.REFUSED, "ok": False, "code": code, "message": message}

    if copies().get("every") in (None, "never"):
        return refuse("FL_COPIES_OFF", "FL Studio's own copies are off or unknown, so the overwritten file could not be brought back")
    try:
        with writer.mutation():
            before = look()
            if before.get("dialog"):
                return refuse("FL_DIALOG_OPEN", "FL shows a dialog window and waits for the user")
            if not before.get("file"):
                return refuse("OPEN_FILE_UNKNOWN", "FL's title shows no project file: it was never saved, or it cannot be read")
            receipt = writer.write("project.save", {"confirm_overwrite": True}, session_fingerprint, None,
                                   tool="fl_save_project", min_evidence="documented")
            if receipt.get("outcome") != write.APPLIED or receipt.get("ok") is not True:
                return receipt
            after = look()
            receipt["open_file"] = after.get("file")
            if after.get("file") != before["file"] or after.get("dialog"):
                receipt.update(outcome=write.UNKNOWN, ok=False, verified=False, code="SAVE_NOT_SEEN",
                               message="after the save FL shows another file or a dialog window")
                receipt["latch_id"] = writer.latch_now(receipt, receipt["message"])["latch_id"]
            return receipt
    except write.MutationBusy as exc:
        return refuse("BUSY", f"another mutation is in progress: {exc}")
