"""Knowledge files as the window shows them: titles, search, blocks of simple Markdown and aligned tables. No window here."""
from __future__ import annotations

import re
import textwrap

_INLINE = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\([^)]*\)")
_HEADING = re.compile(r"(#{1,6})\s+(.*)")
_ITEM = re.compile(r"(\s*)(?:([-*+])|(\d+[.)]))\s+(.*)")
_RULE_CELL = re.compile(r":?-+:?")
TABLE_WIDTH = 84                                     # characters


def title_of(text: str, name: str) -> str:
    """The first ``# `` heading outside code, else ``name``."""
    code = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            code = not code
        elif not code and line.startswith("# ") and line[2:].strip():
            return "".join(part for part, _style in inline(line[2:].strip()))
    return name


def matches(entry: dict, query: str) -> bool:
    wanted = query.strip().casefold()
    return wanted in entry["title"].casefold() or wanted in entry["text"].casefold()


def inline(text: str) -> list[tuple[str, str]]:
    """``(words, style)``; style is "", "bold" or "code". A link keeps only its words."""
    parts, at = [], 0
    for found in _INLINE.finditer(text):
        if found.start() > at:
            parts.append((text[at:found.start()], ""))
        bold, code, link = found.groups()
        parts.append((bold, "bold") if bold else (code, "code") if code else (link, ""))
        at = found.end()
    if at < len(text):
        parts.append((text[at:], ""))
    return parts


def _cells(line: str) -> list[str]:
    line = line.strip().removeprefix("|")
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line)]


def blocks(text: str) -> list[tuple[str, object]]:
    """``("h1"|"h2"|"h3"|"para"|"item"|"code", str)``, ``("table", rows)`` or ``("blank", "")``."""
    found: list[tuple[str, object]] = []
    code: list[str] | None = None
    open_text = False                                # may the next line continue the last block?
    for line in text.splitlines():
        bare = line.strip()
        if bare.startswith("```"):
            if code is None:
                code = []
            else:
                found.append(("code", "\n".join(code)))
                code = None
            open_text = False
        elif code is not None:
            code.append(line)
        elif bare.startswith("|"):
            cells = _cells(bare)
            if not found or found[-1][0] != "table":
                found.append(("table", []))
            if not all(_RULE_CELL.fullmatch(cell) for cell in cells):
                found[-1][1].append(cells)
            open_text = False
        elif not bare:
            found.append(("blank", ""))
            open_text = False
        elif heading := _HEADING.match(line):
            found.append((f"h{min(len(heading[1]), 3)}", heading[2].strip()))
            open_text = False
        elif item := _ITEM.match(line):
            mark = "•" if item[2] else item[3]
            found.append(("item", f"{' ' * len(item[1])}{mark} {item[4]}"))
            open_text = True
        elif open_text:
            found[-1] = (found[-1][0], f"{found[-1][1]} {bare}")
        else:
            found.append(("para", bare))
            open_text = True
    if code is not None:
        found.append(("code", "\n".join(code)))
    return found


def table_lines(rows: list[list[str]], width: int = TABLE_WIDTH) -> list[str]:
    """Text lines with aligned columns for a fixed-width font; a long cell goes on in the next line. Row 0 is the head."""
    if not rows:
        return []
    count = max(len(row) for row in rows)
    plain = [["".join(part for part, _style in inline(cell)) for cell in row] + [""] * (count - len(row)) for row in rows]
    sizes = [max(1, *(len(row[at]) for row in plain)) for at in range(count)]
    while sum(sizes) + 2 * (count - 1) > width and max(sizes) > 8:
        sizes[sizes.index(max(sizes))] -= 1
    lines = []
    for number, row in enumerate(plain):
        wrapped = [textwrap.wrap(cell, size) or [""] for cell, size in zip(row, sizes)]
        for at in range(max(len(cell) for cell in wrapped)):
            lines.append("  ".join((cell[at] if at < len(cell) else "").ljust(size)
                                   for cell, size in zip(wrapped, sizes)).rstrip())
        if number == 0 and len(plain) > 1:
            lines.append("  ".join("─" * size for size in sizes))
    return lines
