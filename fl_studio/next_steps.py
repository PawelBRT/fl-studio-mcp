"""What to do after a refusal or a finished step: one sentence in ``next_step`` added to the answers of all tools.

A model that gets only an error code tends to repeat the call or to give up; both were seen live. For a call with wrong
arguments the answer also carries ``expects``: the arguments and guards of that operation, so no second question is needed.
"""
from __future__ import annotations

import re

from . import edit_fields, registry

_READ_AGAIN = ("Read the state again (fl_state connection for session_fingerprint, then the scope of the thing you change) and send "
               "the call once more with the values you just read.")
_DO_NOT_REPEAT = "Do not repeat the call. "

STEPS = {
    "GUARD_MISSING": "Call fl_state connection for session_fingerprint and read the current value of what you change; pass them as "
                     "session_fingerprint and expected_before.",
    "GUARD_INVALID": _READ_AGAIN,
    "STALE_EXPECTATION": "The value is not the one you read: the user may have changed it by hand. Read it again with fl_state. Send the change with "
                         "the new value only if it still does what the user asked; if the user set it, ask before you overwrite it.",
    "SESSION_CHANGED": "FL has loaded or saved another project since you read it. Do not send the change yet: read fl_state project and channels, "
                       "and go on only when it is surely the project the user meant; otherwise ask the user.",
    "OPEN_FILE_UNKNOWN": "Ask the user whether a second FL Studio is open (close one) and whether the project has a file yet (if not, they save it once "
                         "in FL). Then call again.",
    "WRITE_MODE_OFF": "Only if the user asked for this change: call fl_write_mode with enabled=true and the current session_fingerprint, then send the same call. Loading a "
                      "project turns write mode off again.",
    "WRITES_LATCHED": "Look at the thing the earlier write changed with fl_state, tell the user what you see, then clear the latch: "
                      "fl_write_ack() shows it, fl_write_ack(latch_id) clears it.",
    "BUSY": "Something else is still running. Wait for it, then send the call once more.",
    "PORT_OWNED": "Another program uses the connection to FL. Wait 20 seconds and try once more; then ask the user.",
    "TURNED_OFF": "The owner turned this off in the settings window. Tell the user; do not reach the same result another way. Only they turn it on again "
                  "(python -m fl_studio.control).",
    "FL_RUNNING": "This needs FL Studio closed. Ask the user to save and close it; never close it yourself. Or use a tool for the open "
                  "project (fl_edit_project, fl_set). For a WAV of the project open in FL: fl_set song.check records the song as it plays "
                  "(real time, FL stopped first).",
    "FL_NOT_RUNNING": "Ask the user to start FL Studio, or use fl_open_project with allow_start=true for a file of this workspace.",
    "LIVE_ROUTE_EXISTS": "Send these changes with the operations in live_instead (several at once: fl_apply). The project stays open, with its undo "
                         "history. Send allow_reload=true only if the user prefers a new file.",
    "RELOAD_TOO_SOON": "Do not load again for one more change. Do what can be done live (fl_set, fl_patterns, fl_apply), collect the rest, and "
                       "send it as ONE request. Send allow_reload=true only when the user wants the change in FL now.",
    "ALREADY_OPEN": "Go on with the open project. fl_state shows its present state; no load is needed to refresh it.",
    "PROJECT_DIRTY": "The open project has unsaved changes. Ask the user what to do with them. Only if they agree, save with "
                     "fl_save_version; otherwise stop.",
    "TRANSPORT_BUSY": "FL plays or records. Stop it with fl_transport transport.playing (only if you started it), or ask the user.",
    "NOT_STOPPED": "FL plays or records. Stop it with fl_transport transport.playing (only if you started it), or ask the user.",
    "PATTERN_MODE": "Open the project, fl_transport transport.loop_mode song, fl_save_version, ask the user to close FL (never "
                    "close it yourself), then render the new file.",
    "NOT_SONG_MODE": "Call fl_transport transport.loop_mode with loop_mode=song, then try again.",
    "PROJECT_FILE_MISMATCH": "project_flp must be the file that is open in FL now: the newest one, named in the last answer of "
                             "fl_open_project, fl_save_version (saved_as) or fl_edit_project.",
    "SESSION_NOT_BOUND": "Open the project with fl_open_project first, so the server knows which file FL has open.",
    "PATH_OUTSIDE_WORKSPACE": "Use a path inside the workspace, for example projects/<folder>/<file>.",
    "FILE_NOT_FOUND": "Check the path. Relative paths start at the workspace folder.",
    "OUTPUT_EXISTS": "Nothing is ever overwritten. Leave output_dir out, or give a new folder.",
    "SOURCE_OUT_OF_RANGE": "Use fewer bars, or first make the WAV longer or fit it to the project tempo with audio_prepare prepare.",
    "TRACK_OCCUPIED": "Choose a free playlist track or other bars.",
    "CLIENT_WOULD_CLOSE_FL": "Ask the user to open the project in FL Studio by hand, then go on with fl_state('connection'). "
                             "Opening further projects with this tool works once FL runs.",
    "UNKNOWN_OPERATION": "Call capabilities(tool=...) for the operations of this tool.",
    "UNKNOWN_SCOPE": "Use one of the scopes in this answer.",
    "FULL_MIX_DETECTED": "Split the song first with audio_prepare separate and give this action one stem.",
    "POLYPHONIC_AUDIO_DETECTED": "Split the song first with audio_prepare separate, or use transcribe_chords.",
    "EAR_MODEL_MISSING": "Use engine basic, or ask the user to install what the message names (docs/TOOLS.md); download nothing unasked.",
    "EAR_MODEL_FAILED": "Use engine basic; if the user wants the local models, they install the model files and onnxruntime again.",
    "LOAD_NOT_OBSERVED": _DO_NOT_REPEAT + "Ask the user what FL shows: it may wait in a dialog window or still be loading.",
    "TIMEOUT": _DO_NOT_REPEAT + "Read the state with fl_state to see whether it happened.",
}
_ARGUMENT_CODES = {"INVALID_ARGUMENT", "INVALID_VALUE", "UNKNOWN_FIELD", "MISSING_FIELD", "WRONG_TOOL"}
_GUIDES = {"fl_edit_project": "edit_open_project", "music_validate": "plan_format", "music_run": "plan_format", "midi": "midi_files"}


def _operation(tool: str, args: dict) -> registry.Operation | None:
    request = args.get("request") if isinstance(args.get("request"), dict) else {}
    name = args.get("operation") or request.get("action") or args.get("scope")
    rows = registry.operations()
    named = [op for op in rows if name and name in (op.name, registry.short_name(op.name), op.command)]
    own = [op for op in named if op.tool == tool] or (named if args.get("operation") else [])
    if own:
        return own[0]
    only = [op for op in rows if op.tool == tool]
    return only[0] if len(only) == 1 else None


def _brief(spec: dict) -> str:
    text = spec.get("type", "any")
    if spec.get("enum"):
        text += " " + "|".join(str(v) for v in spec["enum"][:12])
    if "min" in spec or "max" in spec:
        text += f" {spec.get('min', '')}..{spec.get('max', '')}"
    return text + (" (required)" if spec.get("required") else "")


def expects(tool: str, args: dict) -> dict | None:
    """The tool, arguments and guards of the operation the caller meant; None when it cannot be told."""
    op = _operation(tool, args)
    if op is None or not op.args:
        return None
    out: dict = {"tool": op.tool, "operation": registry.short_name(op.name), "args": {key: _brief(spec) for key, spec in op.args.items()}}
    guard = (getattr(op, "guards", None) or {}).get("expected_before") or {}
    if guard.get("keys") or guard.get("required_keys"):
        must = guard.get("required_keys") or []
        out["expected_before"] = [key + (" (required)" if key in must else "") for key in dict.fromkeys([*must, *(guard.get("keys") or [])])]
    return out


def _edit_fields(args: dict, answer: dict) -> dict | None:
    """The full text of the request fields the refusal names (at most two)."""
    request = args.get("request")
    named = f"{answer.get('path', '')} {answer.get('message', '')}"
    hit = [field for field in edit_fields.FIELDS if isinstance(request, dict) and field in request
           and re.search(rf"\b{field}\b", named)]
    return {field: edit_fields.FIELDS[field] for field in hit[:2]} or None


def add(tool: str, args: dict, answer: object) -> object:
    """The same answer, with ``next_step`` (and ``expects``) where they help. Never changes or removes a field."""
    if not isinstance(answer, dict) or "next_step" in answer:
        return answer
    code = answer.get("code")
    if answer.get("ok") is False:
        if answer.get("outcome") == "unknown":
            return {**answer, "next_step": _DO_NOT_REPEAT + STEPS["WRITES_LATCHED"]}
        if code in _ARGUMENT_CODES:
            more = expects(tool, args) if tool != "fl_edit_project" else _edit_fields(args, answer)
            step = f"Correct what the message names and send the call again; guide('{_GUIDES[tool]}') shows a full example." \
                if tool in _GUIDES else "Correct what the message names and send the call again" + ("; expects lists what is allowed." if more else ".")
            return {**answer, "next_step": step, **({"expects": more} if more else {})}
        step = STEPS.get(code) if isinstance(code, str) else None
        if step is None and code == "NO_ROUTE":
            unmet = [str(u) for u in answer.get("unmet") or []]
            step = STEPS["TURNED_OFF"] if "owner:turned_off" in unmet else STEPS["FL_RUNNING"] if "fl_closed" in unmet else STEPS["FL_NOT_RUNNING"] if "fl_running" in unmet else None
        return {**answer, "next_step": step} if step else answer
    if tool == "fl_edit_project" and answer.get("ok") is True:
        return {**answer, "next_step": "Nothing is changed yet. Tell the user what will change. If they asked for it or agree, turn fl_write_mode ON, then send the same request with "
                "dry_run=false. One real run is one load of the project in FL: first put everything you plan into this request." if answer.get("dry_run") else "FL now has the edited file open: use it as project_flp from now on, and read "
                "session_fingerprint again. Write mode is off."}
    return answer
