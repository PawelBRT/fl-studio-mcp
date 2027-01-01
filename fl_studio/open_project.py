"""``fl_open_project``: hand a saved FLP to FL Studio by starting FL's own executable with the file.

No desktop input is used. It relies on this:
``FL64.exe "<file.flp>"`` started while FL already runs forwards the file to the running instance. Because FL
would otherwise ask whether to save the open project (a dialog this stack must not answer), the tool refuses
unless the live project is clean and idle. Every attempt appends one line to the write log; an unobserved load
latches all writes, like any write of unknown outcome.

The whole attempt, from the latch check to the final proof, runs inside the writer's shared mutation lock
(``GuardedWriter.mutation``), so no write, second open, ack or latch can interleave with it; a busy lock is the
refusal ``BUSY``. That lock does not stop a manual change inside FL. FL exposes no read of the loaded project's PATH
(``project.info`` reports title, tempo, ppq and object counts only), so a load is never ``verified: true``: the
receipt says ``identity_proof: "none"`` and reports whether a content signature matched
(``signature_match``); a copy of the file with the same content is indistinguishable.

Core logic only: ``fl_studio.tools.fl_open_project`` supplies the real seams (process check, executable finder,
launcher, ``fl_state``) and the tests supply fakes.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from . import file_tools, redact, registry, session_binding
from .write import MutationBusy
from .flp import format as flp_format
from .providers import launcher

OPERATION = "fl.project.open"
TEMPO_TOLERANCE_BPM = 0.01
_SESSION = re.compile(r"[0-9a-f]{32}")


def _is_flag(value: object) -> bool:
    """True for a boolean or exactly the ints 0 and 1 (live FL reports safe_to_edit as 1, not True)."""
    return isinstance(value, bool) or (type(value) is int and value in (0, 1))


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _family(code: object) -> str | None:
    """Channel type codes both numbering schemes agree on (layer 3, automation clip 5); everything else is ambiguous
    between the FLP file and the live API (plug-in generator 2 / 4, audio clip 4 / sampler 0) and is not compared."""
    return {3: "layer", 5: "automation"}.get(code) if type(code) is int else None


def compare_loaded(project: dict, channels: dict, flp: flp_format.Project, stem: str,
                   playlist: dict | None = None) -> dict:
    """Compare the live project (``project.info``, ``channels.list`` and optionally ``playlist.list`` results) with
    the FLP file's content: a SIGNATURE, not an identity proof.

    Required rows (a failing one means the loaded project is not this file): tempo, ppq, channel count, channel
    names in channel-rack order (the file's named channels must appear live as an ordered subsequence; exactly equal
    when every channel is named), channel types where the type is unambiguous (layer / automation clip) and the
    names of renamed playlist tracks. Rows that cannot be evaluated (the file or the live side lacks the field) are
    ``ok: None`` and neither pass nor fail. Informational rows never fail. Returns ``signature_match`` (True only when
    at least one required row was evaluated and all passed) and ``verified``: False on a mismatch, otherwise None,
    never True (see the module docstring).
    """
    rows: list[dict] = []

    def row(check: str, expected: Any, actual: Any, ok: bool | None, required: bool = True, note: str = "") -> None:
        rows.append({"check": check, "file": expected, "live": actual, "ok": ok, "required": required,
                     **({"note": note} if note else {})})

    file_tempo, live_tempo = flp.tempo, project.get("tempo_bpm")
    if file_tempo is None:
        row("tempo_bpm", None, live_tempo, None, note="the file stores no tempo event")
    else:
        good = (isinstance(live_tempo, (int, float)) and not isinstance(live_tempo, bool)
                and abs(live_tempo - file_tempo) <= TEMPO_TOLERANCE_BPM)
        row("tempo_bpm", file_tempo, live_tempo, good)

    live_ppq = project.get("ppq")
    if type(live_ppq) is int and type(flp.ppq) is int:
        row("ppq", flp.ppq, live_ppq, live_ppq == flp.ppq)
    else:
        row("ppq", flp.ppq, live_ppq, None, note="the live project did not report a ppq")

    info = flp.channel_info()
    ordered = [info[key] for key in sorted(info)]
    live_rows = [item for item in (channels.get("channels") or []) if isinstance(item, dict)]
    live_count = project.get("channel_count")
    if live_count is None and isinstance(channels, dict):
        live_count = channels.get("channel_count")
    row("channel_count", len(info), live_count, live_count == len(info))

    file_names = [entry["name"] for entry in ordered if entry.get("name")]
    live_names = [item.get("name") for item in live_rows]
    if len(file_names) == len(ordered) == len(live_names):
        in_order = file_names == live_names
    else:  # unnamed file channels show a default name live: the named ones must still appear in the same order
        position, in_order = 0, True
        for name in file_names:
            try:
                position = live_names.index(name, position) + 1
            except ValueError:
                in_order = False
                break
    missing = sorted((Counter(file_names) - Counter(live_names)).elements())
    row("channel_names", file_names, [n for n in live_names if n], in_order and not missing,
        note=("names missing live: " + ", ".join(missing)) if missing else
        ("names are present but not in the file's order" if not in_order else ""))

    typed = [(index, _family(entry.get("type"))) for index, entry in enumerate(ordered)]
    typed = [(index, family) for index, family in typed if family]
    if typed:
        good = all(index < len(live_rows) and _family(live_rows[index].get("type")) == family
                   for index, family in typed)
        row("channel_types", [family for _, family in typed],
            [_family(live_rows[index].get("type")) if index < len(live_rows) else None for index, _ in typed], good,
            note="only layer and automation-clip channels are compared; the other FLP type codes are not proven to "
                 "share the live API's numbering")
    else:
        row("channel_types", [], [], None, note="no layer or automation-clip channel in the file to compare")

    named_tracks = {key: value["name"] for key, value in sorted(flp.playlist_tracks().items()) if value.get("name")}
    if named_tracks:
        live_tracks = {item.get("track"): item.get("name") for item in ((playlist or {}).get("tracks") or [])
                       if isinstance(item, dict)}
        if playlist is None:
            row("playlist_track_names", named_tracks, None, None, note="the live playlist was not read")
        else:
            row("playlist_track_names", named_tracks, {key: live_tracks.get(key) for key in named_tracks},
                all(live_tracks.get(key) == name for key, name in named_tracks.items()))

    noted = len(flp.patterns())
    live_patterns = project.get("pattern_count")
    row("pattern_count", noted, live_patterns,
        isinstance(live_patterns, int) and live_patterns >= noted, required=False,
        note="file side counts only patterns that hold notes; live side counts every pattern")
    row("project_title", stem, project.get("project_title"), project.get("project_title") == stem, required=False)

    required = [item for item in rows if item["required"] and item["ok"] is not None]
    match = bool(required) and all(item["ok"] for item in required)
    return {"verified": None if match else False, "signature_match": match, "identity_proof": "none", "table": rows}


IDENTITY_NOTE = ("no FL read exposes the loaded project's path, so this is a content signature (tempo, ppq, channel "
                 "names, types and count, renamed playlist tracks), not an identity proof: a copy of the file with the "
                 "same content is indistinguishable")


def _session_of(answer: dict) -> object:
    session = answer.get("session")
    return session.get("session_fingerprint") if isinstance(session, dict) else None


def open_project(path: object, session_fingerprint: object, allow_start: object, *, root: Path,
                 writer: Any, state: Callable[..., dict], runner: Callable[[list[str]], Any],
                 find_exe: Callable[[], Path | None], fl_running: Callable[[], bool],
                 sleep: Callable[[float], None] | None = None, clock: Callable[[], float] | None = None,
                 poll_interval_s: float = 2.0, poll_timeout_s: float = 180.0) -> dict:
    """Open ``path`` in FL. Always returns a receipt (also logged): outcome refused / applied / unknown."""
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    receipt: dict[str, Any] = {
        "kind": "project_open", "time": _now(), "operation": OPERATION, "command": "open",
        "args": {"path": path if isinstance(path, str) else None, "allow_start": allow_start},
        "guards": {"session_fingerprint": session_fingerprint}, "outcome": "refused", "verified": None,
        "latch_id": None}

    def finish() -> dict:
        outcome = receipt["outcome"]
        if outcome == "unknown" or (outcome == "applied" and receipt.get("verified") is False):
            reason = ("outcome unknown: FL was asked to open the file but the load was not observed"
                      if outcome == "unknown" else "FL loaded a project that differs from the file")
            receipt["latch_id"] = writer.latch_now(receipt, reason)["latch_id"]
        receipt["ok"] = outcome == "applied" and receipt.get("verified") is not False
        return writer.record(receipt)

    def refuse(code: str, message: str, **extra: Any) -> dict:
        receipt.update(outcome="refused", code=code, message=message, **extra)
        return finish()

    # ---- the file (read-only, outside the lock)
    if not isinstance(allow_start, bool):
        return refuse("INVALID_ARGUMENT", "allow_start must be a boolean")
    if session_fingerprint is not None and not (isinstance(session_fingerprint, str)
                                                and _SESSION.fullmatch(session_fingerprint)):
        return refuse("GUARD_INVALID", "session_fingerprint must be 32 lowercase hex characters")
    target = file_tools.resolve_in_workspace(path, root, suffix=".flp")
    if isinstance(target, dict):
        return refuse(target["code"], target["message"])
    try:
        data = target.read_bytes()
        if data[:4] != b"FLhd":
            return refuse("FLP_INVALID", "the file does not start with the FLhd header")
        flp = flp_format.Project.parse(data)
        needs_playlist = any(value.get("name") for value in flp.playlist_tracks().values())
    except Exception as exc:  # noqa: BLE001 - any parse failure means we cannot verify what FL loads
        return refuse("FLP_INVALID", f"{type(exc).__name__}: {exc}")
    receipt["args"]["path"] = str(target.relative_to(root))

    def idle_project(session: str) -> tuple[dict | None, tuple[str, str, dict] | None]:
        """A fresh project.info bound to ``session``; (project, None) only when it is clean, idle and safe to edit."""
        info = state("project")
        if not info.get("ok"):
            return None, ("PREREAD_FAILED", f"{info.get('code')}: {info.get('message')}", {})
        if _session_of(info) != session:
            return None, ("SESSION_CHANGED", "the project read came from a different session than the one the caller "
                                             "observed; read the state again", {})
        live = info.get("result")
        live = live if isinstance(live, dict) else {}
        before = {key: live.get(key) for key in ("unsaved_changes", "playing", "recording", "safe_to_edit")}
        receipt["before"] = before
        if any(before[key] is None for key in ("unsaved_changes", "playing", "recording")) \
                or not _is_flag(before["safe_to_edit"]):
            return None, ("PROJECT_STATE_UNKNOWN", "project.info did not report unsaved_changes, playing, recording "
                          "and safe_to_edit; refusing to risk a save dialog", {"before": before})
        if before["unsaved_changes"] != 0:
            return None, ("PROJECT_DIRTY", "the live project has unsaved changes; FL would ask to save them. "
                          "Save or close the project yourself first", {"before": before})
        if before["playing"] or before["recording"]:
            return None, ("TRANSPORT_BUSY", "FL is playing or recording; stop the transport first", {"before": before})
        if before["safe_to_edit"] not in (True, 1) or type(before["safe_to_edit"]) not in (bool, int):
            return None, ("NOT_SAFE_TO_EDIT", "FL reports the project is not safe to edit (a dialog or a load is "
                          "in progress)", {"before": before})
        return live, None

    def attempt() -> dict:
        latch = writer.latch()
        if latch is not None:
            return refuse("WRITES_LATCHED", "a previous write left its outcome in doubt; inspect FL and clear the "
                          "latch with fl_write_ack", latch_id=latch.get("latch_id"))
        exe = find_exe()
        if exe is None:
            return refuse("FL_EXECUTABLE_NOT_FOUND", "the FL Studio executable was not found")

        # ---- what FL is doing now
        old_fp: str | None = None
        running = bool(fl_running())
        receipt["fl_was_running"] = running
        if not running:
            if not allow_start:
                return refuse("FL_NOT_RUNNING", "FL is not running; pass allow_start=true to start it with the file")
        else:
            if session_fingerprint is None:
                return refuse("GUARD_MISSING", "session_fingerprint: the observed session fingerprint is mandatory "
                              "while FL runs")
            conn = state("connection")
            if not conn.get("ok"):
                return refuse("PREREAD_FAILED", f"{conn.get('code')}: {conn.get('message')}")
            old_fp = _session_of(conn)
            if old_fp != session_fingerprint:
                return refuse("SESSION_CHANGED", "the live session differs from the one the caller observed; read the "
                              "state again")
            _, bad = idle_project(session_fingerprint)
            if bad:
                return refuse(bad[0], bad[1], **bad[2])
            if session_binding.bound_path(writer.state_dir, session_fingerprint) == target:
                return refuse("ALREADY_OPEN", "this server opened this very file in the present session and nothing in it is unsaved; "
                              "loading it again changes nothing")
            # immediately before the launch: a fresh read bound to the same session (a manual change in FL can
            # still happen after it; nothing here can exclude that)
            _, bad = idle_project(session_fingerprint)
            if bad:
                return refuse(bad[0], bad[1], **bad[2])

        # ---- FL must not be lost with its unsaved work when the assistant program disconnects, is closed or crashes
        if running and not fl_running():
            return refuse("FL_NOT_RUNNING", "FL Studio was closed in the meantime; nothing was started")
        if not running and launcher.closes_with_client():
            return refuse("CLIENT_WOULD_CLOSE_FL", "FL Studio was not started: this assistant program ends every program started "
                          "from it when it disconnects, is closed or crashes, and FL would close without saving")

        # ---- hand the file over (one launch, never repeated)
        argv = [str(exe), str(target)]
        try:
            receipt["pid"] = runner(argv)
        except Exception as exc:  # noqa: BLE001 - the process was not started
            return refuse("LAUNCH_FAILED", f"{type(exc).__name__}: {exc}")
        receipt["launched"] = {"executable": exe.name, "file": target.name}

        # From here on FL may be loading the file: any failure below is an unobserved outcome, never a refusal.
        try:
            return observe(old_fp)
        except Exception as exc:  # noqa: BLE001 - a bug or a raising seam after the launch must not look like success
            receipt.update(outcome="unknown", code="POST_LAUNCH_ERROR", verified=None,
                           message=f"{type(exc).__name__}: {exc}; the file was handed to FL and the load is not "
                                   f"confirmed")
            return finish()

    def loaded_set(old_fp: str | None) -> tuple[tuple | None, dict | None]:
        """One consistent observation of the (new) session: ping, project, channels, [playlist], ping again, all
        from the same fingerprint. (observation, None), (None, error) for a failed read or (None, None) when the
        fingerprint has not changed yet."""
        conn = state("connection")
        if not conn.get("ok"):
            return None, conn
        fingerprint = _session_of(conn)
        if not isinstance(fingerprint, str) or not fingerprint or fingerprint == old_fp:
            return None, None
        answers = [conn]
        for scope in ("project", "channels") + (("playlist",) if needs_playlist else ()):
            answer = state(scope)
            if not answer.get("ok"):
                return None, answer
            answers.append(answer)
        closing = state("connection")
        if not closing.get("ok"):
            return None, closing
        answers.append(closing)
        if {_session_of(item) for item in answers} != {fingerprint}:
            return None, {"code": "SESSION_INCONSISTENT",
                          "message": "the reads of one observation came from different sessions (a load is still "
                                     "in progress)"}
        by_scope = {item.get("scope"): item["result"] for item in answers[1:-1]}
        return (fingerprint, by_scope["project"], by_scope["channels"], by_scope.get("playlist")), None

    def observe(old_fp: str | None) -> dict:
        deadline = clock() + poll_timeout_s
        last_error: dict | None = None
        loaded = None
        while True:
            sleep(max(0.0, min(poll_interval_s, deadline - clock())))
            if last_error is not None and clock() >= deadline:
                break   # no new observation after the limit; one already running may end later
            loaded, error = loaded_set(old_fp)
            if loaded is not None:
                break
            last_error = error or last_error
            if clock() >= deadline:
                break
        if loaded is None:
            receipt.update(outcome="unknown", code="LOAD_NOT_OBSERVED",
                           message=f"the session fingerprint did not change and a consistent observation of the "
                                   f"project was not possible within {poll_timeout_s:g} s; FL may be showing a "
                                   f"dialog or still loading",
                           last_error=last_error and {"code": last_error.get("code"),
                                                      "message": redact.paths(last_error.get("message"))})
            return finish()
        fingerprint, project, channels, playlist = loaded
        result = compare_loaded(project, channels, flp, target.stem, playlist)
        receipt.update(outcome="applied", verified=result["verified"], signature_match=result["signature_match"],
                       identity_proof=result["identity_proof"], identity_note=IDENTITY_NOTE,
                       comparison=result["table"], new_session_fingerprint=fingerprint,
                       note="a project load resets the bridge's write mode; enable it again with fl_write_mode")
        if result["verified"] is False:
            receipt.update(code="LOADED_PROJECT_DIFFERS", message="the live project does not match the file")
        elif result["signature_match"] is True:
            # The epoch this load began: the only place a full project path can be tied to an FL session
            # (project.save needs it). A failure to record never turns a successful load into an error.
            try:
                session_binding.record(writer.state_dir, fingerprint, target)
                receipt["session_binding_recorded"] = True
            except Exception as exc:  # noqa: BLE001
                receipt["session_binding_recorded"] = False
                receipt["session_binding_error"] = f"{type(exc).__name__}: {exc}"
        return finish()

    try:
        with writer.mutation():
            if registry.owner_off("fl.project.open"):       # paused while this call waited for the lock
                return refuse("NO_ROUTE", "the owner turned this off", unmet=[registry.TURNED_OFF])
            return attempt()
    except MutationBusy as exc:
        return refuse("BUSY", f"another mutation is in progress (a write, a second open or an ack): {exc}")
