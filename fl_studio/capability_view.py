"""Three sizes of the ``capabilities`` answer, so no reply outgrows a client's tool-result limit.

``overview`` (no arguments, under OVERVIEW_MAX characters), ``tool_view`` (one row per operation of one MCP tool,
under TOOL_VIEW_MAX) and ``operation_view`` (everything about one operation). ``detail`` without a filter is
refused. The size limits are asserted against the real registry in the test suite.
"""
from __future__ import annotations

import json
from typing import Any

from . import registry

OVERVIEW_MAX = 12_500  # characters
TOOL_VIEW_MAX = 20_500  # characters
HOW_TO = ("call capabilities(tool=...) for the operation list with evidence, "
          "capabilities(operation=...) for arguments and guards")
LEGEND = ("operations: short names (fl_set/fl_patterns/fl_transport take them as 'operation', fl_state as 'scope', "
          "other tools as 'action' or by full name). usable_now: operations with a route whose predicates hold and "
          "evidence above 'documented'. blocked: {predicates that do not hold now, or evidence:documented: operations} "
          "(refused). predicates: live values of the route conditions.")


def _error(code: str, message: str, **extra: Any) -> dict:
    return {"ok": False, "code": code, "message": message, **extra}


def size(result: dict) -> int:
    """Characters of the result as compact JSON (what a client has to hold)."""
    return len(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


def _state(item: dict) -> tuple[bool, list[str]]:
    """(usable now, reasons it is not). Usable = some route available with evidence above 'documented'."""
    unmet: list[str] = []
    for route in item["routes"]:
        if route["evidence"] == "documented":
            unmet.append("evidence:documented")
        elif route["available"]:
            return True, []
        else:
            unmet.extend(name for name in route["unmet"] if name not in unmet)
    return False, unmet or ["no route"]


def _best_evidence(item: dict) -> str:
    return max((route["evidence"] for route in item["routes"]), key=registry.EVIDENCE_ORDER.index)


def overview(predicates: registry.Predicates | None = None, latch: Any = None) -> dict:
    """Per MCP tool: short operation names, how many are usable now and what blocks the rest."""
    tools: dict[str, dict] = {}
    for item in registry.describe(predicates):
        entry = tools.setdefault(item["tool"], {"tool": item["tool"], "operations": [], "usable_now": 0, "blocked": {}})
        short = registry.short_name(item["name"])
        entry["operations"].append(short)
        usable, unmet = _state(item)
        if usable:
            entry["usable_now"] += 1
        else:
            entry["blocked"].setdefault(",".join(unmet), []).append(short)
    return {"ok": True, "tools": list(tools.values()), "legend": LEGEND,
            "predicates": registry.predicate_values(predicates),
            "write_latch": {"present": bool(latch)}, "how_to": HOW_TO}


def _row(item: dict) -> dict:
    usable, unmet = _state(item)
    specs = item.get("args", {})
    required = [name for name, spec in specs.items() if spec.get("required")]
    row: dict[str, Any] = {"name": registry.short_name(item["name"]), "command": item.get("command", ""),
                           "evidence": _best_evidence(item), "available": usable,
                           "guards": [key for key, value in item.get("guards", {}).items() if value],
                           "args": {"required": required, "optional": [name for name in specs if name not in required]}}
    if not usable:
        row["unmet"] = unmet
    if item.get("evidence_reason"):
        row["evidence_reason"] = item["evidence_reason"]
    return row


def tool_view(tool: str, predicates: registry.Predicates | None = None) -> dict:
    parts = {op.name for op in registry.operations() if (op.rules or {}).get("only_through")}     # nobody can call these on their own
    rows = [_row(item) for item in registry.describe(predicates) if item["tool"] == tool and item["name"] not in parts]
    return {"ok": True, "tool": tool, "operations": rows,
            "how_to": "capabilities(operation=<name>) for argument ranges, guards, verify rule and routes"}


def operation_view(operation: registry.Operation, predicates: registry.Predicates | None = None) -> dict:
    return {"ok": True, "operation": registry.describe_operation(operation, predicates)}


def _once(predicates: registry.Predicates | None) -> registry.Predicates:
    """Each live condition is evaluated at most once per answer.

    The overview asks about every route; ``fl_running`` alone lists the processes, so asking it per route took
    about 100 s and the client gave up. A failing check stays unmet, as in ``registry``.
    """
    source = registry.DEFAULT_PREDICATES if predicates is None else predicates
    seen: dict[str, bool] = {}

    def lazy(name: str, check):
        def evaluate() -> bool:
            if name not in seen:
                try:
                    seen[name] = bool(check())
                except Exception:  # noqa: BLE001 - a predicate that cannot answer is unmet
                    seen[name] = False
            return seen[name]
        return evaluate

    checks = {name: lazy(name, check) for name, check in source.items()}
    if "fl_closed" in checks and "fl_running" in checks and predicates is None:
        checks["fl_closed"] = lambda: not checks["fl_running"]()       # one process listing answers both
    return checks


def capabilities(tool: str | None = None, operation: str | None = None, detail: bool = False, *,
                 predicates: registry.Predicates | None = None, latch: Any = None) -> dict:
    """Dispatch on the arguments (see the module docstring). ``detail`` only matters without a filter."""
    predicates = _once(predicates)
    known_tools = sorted({op.tool for op in registry.operations()})
    if not all(value is None or isinstance(value, str) for value in (tool, operation)):
        return _error("INVALID_ARGUMENT", "tool and operation must be strings")
    if tool is not None and tool not in known_tools:
        return _error("UNKNOWN_TOOL", f"unknown tool {tool!r}", tools=known_tools)
    if operation is not None:
        found = registry.find_operation(operation, tool)
        if found is None:
            names = sorted(registry.short_name(op.name) for op in registry.operations()
                           if tool is None or op.tool == tool)
            return _error("UNKNOWN_OPERATION", f"unknown or ambiguous operation {operation!r}"
                          + ("" if tool else "; pass tool=... or the full name"),
                          operations=names, tools=known_tools)
        return operation_view(found, predicates)
    if tool is not None:
        return tool_view(tool, predicates)
    if detail:
        return _error("DETAIL_NEEDS_FILTER", "detail=true needs tool or operation; the full dump is never returned",
                      tools=known_tools)
    return overview(predicates, latch)
