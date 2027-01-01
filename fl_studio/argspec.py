"""Argument specs shared by the read and write tools: one checker, no per-operation code.

A spec is ``{"type": ..., "required": bool, "min": n, "max": n, "enum": [...]}``; only ``type`` is
mandatory. Types: ``int``, ``number`` (finite, not bool), ``bool``, ``str`` (optional ``min_len``,
``max_len``, ``regex``), ``int_or_str``, ``object`` (a JSON object), ``str_list``, ``number_list``, ``list`` (any JSON list; ``min``/``max`` = length, items are checked by the operation), ``region_list``
(audio.slice), ``mixer_identity`` ({track_index, name, color_rgba}), ``sorted_int_list`` and ``object_list`` (``min``/``max`` = list length, ``items`` = exact key -> spec).
Any spec may carry ``error_code``: the documented code returned instead of ``INVALID_ARGUMENT`` for a violation of
that argument (see ``violation_code``).
"""
from __future__ import annotations

import math
import re
from typing import Any


def check_arg(value: Any, spec: dict) -> str | None:
    """Return a problem description for ``value`` against one arg spec, or None."""
    kind = spec["type"]
    if kind == "bool":
        if not isinstance(value, bool):
            return "must be a boolean"
        return None if "const" not in spec or value is spec["const"] else f"must be {str(spec['const']).lower()}"
    if kind == "object":
        return None if isinstance(value, dict) else "must be an object"
    if kind == "int_or_str":
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            return "must be an integer or a string"
        kind = "int" if isinstance(value, int) else "str"
    if kind == "str":
        if not isinstance(value, str):
            return "must be a string"
        if len(value) < spec.get("min_len", 0):
            return f"must have at least {spec['min_len']} characters"
        if len(value) > spec.get("max_len", len(value)):
            return f"must have at most {spec['max_len']} characters"
        if "regex" in spec and not re.fullmatch(spec["regex"], value):
            return f"must match {spec['regex']}"
    elif kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return "must be an integer"
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return "must be a finite number"
    elif kind == "str_list":
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return "must be a list of strings"
        return None
    elif kind == "number_list":
        if (not isinstance(value, list) or not spec.get("min", 0) <= len(value) <= spec.get("max", 1 << 30)
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)):
            return f"must be a list of {spec.get('min', 0)}..{spec.get('max', 'n')} numbers"
        return None
    elif kind == "list":
        if not isinstance(value, list) or not spec.get("min", 0) <= len(value) <= spec.get("max", 1 << 30):
            return f"must be a list of {spec.get('min', 0)}..{spec.get('max', 'n')} items"
        return None
    elif kind == "region_list":
        if not isinstance(value, list) or not 1 <= len(value) <= 128:
            return "must be a list of 1..128 regions"
        for item in value:
            if (not isinstance(item, dict) or set(item) != {"start_s", "end_s"}
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                           for v in item.values())
                    or item["start_s"] < 0 or item["end_s"] <= 0):
                return "each region must be {start_s >= 0, end_s > 0} with finite numbers"
        return None
    elif kind == "mixer_identity":  # bridge check_plan, device_UniversalBridge.py L3269
        if (not isinstance(value, dict) or set(value) != {"track_index", "name", "color_rgba"}
                or isinstance(value["track_index"], bool) or not isinstance(value["track_index"], int)
                or not isinstance(value["name"], str) or isinstance(value["color_rgba"], bool)
                or not isinstance(value["color_rgba"], int) or not 0 <= value["color_rgba"] <= 0xFFFFFFFF):
            return "must be {track_index: int, name: str, color_rgba: int 0..4294967295}"
        return None
    elif kind == "sorted_int_list":  # sorted, unique, non-negative (channel.select expected_before)
        if (not isinstance(value, list) or any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in value)
                or value != sorted(set(value))):
            return "must be a sorted list of unique non-negative integers"
        return None
    elif kind == "object_list":
        if not isinstance(value, list) or not spec.get("min", 1) <= len(value) <= spec.get("max", 1 << 30):
            return f"must be a list of {spec.get('min', 1)}..{spec.get('max', 'n')} objects"
        items = spec["items"]
        for position, item in enumerate(value):
            if not isinstance(item, dict) or set(item) != set(items):
                return f"item {position} must be an object with exactly the keys {sorted(items)}"
            for key, rule in items.items():
                problem = check_arg(item[key], rule)
                if problem:
                    return f"item {position}.{key} {problem}"
        return None
    else:  # a registry bug, not a caller mistake
        raise ValueError(f"unknown spec type {kind!r}")
    if "enum" in spec and value not in spec["enum"]:
        return f"must be one of {spec['enum']}"
    if kind == "int" or kind == "number":
        if "min" in spec and value < spec["min"]:
            return f"must be >= {spec['min']}"
        if "max" in spec and value > spec["max"]:
            return f"must be <= {spec['max']}"
    return None


def violation_code(spec: dict, path: str) -> str:
    """The error code for a violation at ``path`` ("args.<name>"): the spec's optional ``error_code`` (a documented,
    more specific code such as ``INVALID_TEMPLATE_ID``) or ``INVALID_ARGUMENT``."""
    rule = spec.get(path.removeprefix("args."))
    return rule.get("error_code", "INVALID_ARGUMENT") if isinstance(rule, dict) else "INVALID_ARGUMENT"


def validate_args(args: object, spec: dict) -> tuple[str, str] | None:
    """First violation as (path, message): unknown keys, missing required, then type and range."""
    if not isinstance(args, dict):
        return "args", "must be an object"
    for key in args:
        if key not in spec:
            return f"args.{key}", f"unknown argument; allowed: {sorted(spec)}"
    for key, rule in spec.items():
        if rule.get("required") and key not in args:
            return f"args.{key}", "is required"
    for key, value in args.items():
        problem = check_arg(value, spec[key])
        if problem:
            return f"args.{key}", problem
    return None
