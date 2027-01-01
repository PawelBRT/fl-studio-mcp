"""``fl_apply``: a short list of guarded writes, one at a time, stopped at the first doubt (docs/WRITE-OPERATIONS.md).

No write capability of its own: every step is one ``GuardedWriter.write`` (same evidence floor, latch and log, one
attempt). The whole list is checked before anything is sent. The shared mutation lock is held for the whole list, so
no other fl_studio process writes between two steps (a manual change inside FL is not excluded). Nothing is filled
in for the caller: every guard of every step comes from the caller.
"""
from __future__ import annotations

from typing import Any

from . import registry, write, write_rules

MAX_STEPS = 32
# Tools whose writes may be batched. Project load / save / edit, write mode and Gopher are not writes of these tools.
TOOLS = ("fl_set", "fl_patterns", "fl_transport")
_STEP_KEYS = frozenset({"operation", "args", "expected_before"})
_MESSAGE_MAX = 400


def _refuse(code: str, message: str, writer: Any = None, **extra: Any) -> dict:
    result = {"ok": False, "code": code, "message": message + " Nothing was sent.", **extra}
    if writer is not None:
        writer.record({"kind": "batch_refused", "time": write._now(), **result})
    return result


def _step_problem(step: object, session: object) -> tuple[str, str] | None:
    """(code, message) when the step can be rejected without reading FL, else None."""
    if not isinstance(step, dict) or set(step) - _STEP_KEYS or "operation" not in step or "args" not in step:
        return "INVALID_ARGUMENT", "a step is {operation, args, expected_before?} and nothing else"
    name = step["operation"]
    if not isinstance(name, str):
        return "INVALID_ARGUMENT", "operation must be a string"
    full = name if name.startswith(write_rules.PREFIX) else write_rules.PREFIX + name
    op = next((item for item in registry.operations() if item.name == full), None)
    if op is None:
        return "UNKNOWN_OPERATION", (f"unknown write operation {name!r} (composites and project open, edit and save "
                                     "are not batchable)")
    if op.tool not in TOOLS or op.name == write.WRITE_MODE_OPERATION:
        return "NOT_BATCHABLE", f"{name} is served by {op.tool} and cannot be part of a batch"
    floor = registry.EVIDENCE_ORDER.index(write.EVIDENCE_FLOOR)
    if all(registry.EVIDENCE_ORDER.index(route.evidence) < floor for route in op.routes):
        return "EVIDENCE_TOO_LOW", f"{name} is not selectable (see capabilities)"
    before = write._unsigned_colours(op, step.get("expected_before"))
    problem = write._args_problem(op, step["args"]) or write._guard_problem(op, step["args"], session, before)
    if problem:
        return problem[0], f"{problem[1]}: {problem[2]}"
    return None


def _row(index: int, step: dict, receipt: dict) -> dict:
    row: dict[str, Any] = {"index": index, "operation": step["operation"], "outcome": receipt["outcome"],
                           "verified": receipt.get("verified")}
    unchecked = (receipt.get("postread") or {}).get("not_independently_checked")
    if unchecked:
        row["not_checked"] = unchecked
    for key in ("code", "message", "latch_id", "log_error", "latch_error"):
        if receipt.get(key):
            row[key] = str(receipt[key])[:_MESSAGE_MAX]
    return row


def _stop_reason(receipt: dict, allow_unverifiable: bool) -> str | None:
    """Why no further step may be sent after this receipt, or None."""
    if receipt["outcome"] != write.APPLIED:
        return receipt["outcome"]
    if receipt.get("log_error"):
        return "log_error"
    verified = receipt.get("verified")
    if verified is False:
        return "verified_false"
    complete = verified is True and receipt.get("verified_complete") is not False
    return None if complete or allow_unverifiable else "unverifiable"


def _turned_off(operation: str) -> bool:
    """Read afresh before every step: the steps are changes of their own, so a pause stops the rest of them."""
    off = registry.OWNER_OFF
    full = operation if operation.startswith(write_rules.PREFIX) else write_rules.PREFIX + operation
    return bool(off and (off("fl.batch.apply") or off(full)))


def apply(steps: object, session_fingerprint: object, allow_unverifiable: object, writer: Any) -> dict:
    """Validate the whole list, then write step by step. ``ok`` is True only when every step was accepted."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        return _refuse("INVALID_ARGUMENT", f"steps must be a list of 1..{MAX_STEPS} items.", writer)
    if not isinstance(allow_unverifiable, bool):
        return _refuse("INVALID_ARGUMENT", "allow_unverifiable must be true or false.", writer)
    for index, step in enumerate(steps):
        problem = _step_problem(step, session_fingerprint)
        if problem:
            return _refuse(problem[0], f"step {index}: {problem[1]}.", writer, step=index)
    if registry.owner_off("fl.batch.apply"):
        return _refuse("NO_ROUTE", "the owner turned fl_apply off", writer, unmet=[registry.TURNED_OFF])
    rows: list[dict] = []
    stopped = None
    try:
        with writer.mutation():
            for index, step in enumerate(steps):
                if index and _turned_off(step["operation"]):
                    stopped = {"index": index, "reason": "turned_off", "message": "the owner paused the assistant or turned this operation off meanwhile"}
                    break
                receipt = writer.write(step["operation"], step["args"], session_fingerprint,
                                       step.get("expected_before"))
                rows.append(_row(index, step, receipt))
                reason = _stop_reason(receipt, allow_unverifiable)
                if reason:
                    stopped = {"index": index, "reason": reason}
                    break
    except write.MutationBusy as exc:
        return _refuse("BUSY", f"another mutation is in progress: {exc}.", writer)
    applied = sum(row["outcome"] == write.APPLIED for row in rows)
    return {"ok": stopped is None, "total": len(steps), "applied": applied, "stopped": stopped, "steps": rows,
            "not_sent": [{"index": index, "operation": steps[index]["operation"]}
                         for index in range(len(rows), len(steps))]}
