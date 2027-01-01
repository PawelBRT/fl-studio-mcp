"""Size guard for tool results: a reply larger than ``max_chars`` becomes a structured, visibly truncated view.

Never silent: the view carries ``truncated: true``, the total size and a hint how to get the rest. The view keeps
every top-level key; lists become ``{"length": n, "first": [...], "omitted": n - k}``; long strings are cut with a
``...[+N chars]`` marker; a nested object that still does not fit is reduced to its key names.
"""
from __future__ import annotations

import json
from typing import Any

DEFAULT_MAX_CHARS = 20_000
MIN_MAX_CHARS = 1_000
MAX_MAX_CHARS = 200_000
_STRING_CAPS = (4000, 1500, 500, 200)


def size(value: Any) -> int:
    """Characters of ``value`` as compact JSON."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str))


def check_max_chars(value: object) -> str | None:
    """None when ``value`` is a usable max_chars, else the reason."""
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_MAX_CHARS <= value <= MAX_MAX_CHARS:
        return f"max_chars must be an integer {MIN_MAX_CHARS}..{MAX_MAX_CHARS}"
    return None


def _shrink(value: Any, items: int, string_cap: int, depth: int, keys_only_from: int) -> Any:
    if isinstance(value, str):
        return value if len(value) <= string_cap else f"{value[:string_cap]}...[+{len(value) - string_cap} chars]"
    if isinstance(value, list):
        shown = [_shrink(item, items, string_cap, depth + 1, keys_only_from) for item in value[:items]]
        return value if len(shown) == len(value) and shown == value else {
            "length": len(value), "first": shown, "omitted": len(value) - len(shown)}
    if isinstance(value, dict):
        if depth >= keys_only_from:
            return {"keys": list(value)[:50], "key_count": len(value)}
        return {key: _shrink(item, items, string_cap, depth + 1, keys_only_from) for key, item in value.items()}
    return value


def shrink(value: Any, max_chars: int) -> Any:
    """The largest view of ``value`` that serialises within ``max_chars`` (best effort: top-level keys are kept)."""
    most = 1
    stack = [value]
    while stack:  # longest list anywhere bounds the search
        item = stack.pop()
        if isinstance(item, list):
            most = max(most, len(item))
            stack.extend(item[:200])
        elif isinstance(item, dict):
            stack.extend(item.values())
    for keys_only_from in (99, 2, 1):
        for string_cap in _STRING_CAPS:
            low, high, best = 0, most, None
            while low <= high:
                middle = (low + high) // 2
                view = _shrink(value, middle, string_cap, 0, keys_only_from)
                if size(view) <= max_chars:
                    best, low = view, middle + 1
                else:
                    high = middle - 1
            if best is not None:
                return best
    return {"keys": list(value)[:50] if isinstance(value, dict) else [], "note": "too large even as a key list"}


def limit(result: dict, max_chars: int, hint: str, *, keep: tuple[str, ...] = ("ok",), field: str | None = None) -> dict:
    """``result`` unchanged when it fits; else the same dict with a shrunk body and the truncation markers.

    With ``field`` only ``result[field]`` is shrunk (the rest is kept, and must be small); without it everything
    except the ``keep`` keys is shrunk."""
    total = size(result)
    if total <= max_chars:
        return result
    if field is not None:
        body = result[field]
        kept = {key: value for key, value in result.items() if key != field}
        budget = max(MIN_MAX_CHARS // 2, max_chars - size(kept) - 400)
        shrunk = {**kept, field: shrink(body, budget)}
    else:
        kept = {key: value for key, value in result.items() if key in keep}
        rest = {key: value for key, value in result.items() if key not in keep}
        budget = max(MIN_MAX_CHARS // 2, max_chars - size(kept) - 400)
        shrunk = {**kept, **shrink(rest, budget)}
    return {**shrunk, "truncated": True, "total_chars": total, "max_chars": max_chars, "hint": hint}
