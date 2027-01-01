"""Read-only access to the Selekta MCP Studio FL Community knowledge base (the knowledge folder).

Pure file reads under ROOT/knowledge; no network, no writes.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1] / "knowledge"
MAX_READ = 60000  # upper bound of one page
DEFAULT_PAGE = 20000  # default page of kb read (characters)
DEFAULT_SEARCH_LIMIT = 8
MAX_SEARCH_LIMIT = 50


class KbError(ValueError):
    """A refused request; ``extra`` is merged into the structured error (e.g. the readable chapter ids)."""

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.extra = extra


def _fold(text: str) -> str:
    """Lower-case text without diacritics ("mélodie" -> "melodie"), for matching only."""
    text = text.lower().replace("ł", "l")
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def chapter_ids() -> list[str]:
    """The readable chapter ids (paths below knowledge/), compact."""
    return [_rel(p) for p in _files()]


def _files():
    if not KB_DIR.is_dir():
        return []
    root = KB_DIR.resolve()
    return sorted(p for p in KB_DIR.rglob("*.md")
                  if p.is_file() and p.resolve().is_relative_to(root))


def _rel(p: Path) -> str:
    return p.relative_to(KB_DIR).as_posix()


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def kb_list() -> dict:
    out = []
    for p in _files():
        text = p.read_text(encoding="utf-8", errors="replace")
        out.append({"path": _rel(p), "title": _title(text, p.stem), "bytes": len(text.encode())})
    return {"knowledge_dir": str(KB_DIR), "files": out,
            "hint": "Start with README.md. Use the current project brief; personal preferences require explicit scope and confirmation."}


def _sections(text: str):
    """Split markdown into (heading, body) chunks on #/##/### headings."""
    heading, buf, out = "", [], []
    for line in text.splitlines():
        if re.match(r"^#{1,3} ", line):
            if buf:
                out.append((heading, "\n".join(buf).strip()))
            heading, buf = line.lstrip("#").strip(), []
        else:
            buf.append(line)
    if buf:
        out.append((heading, "\n".join(buf).strip()))
    return out


def _base_of(path: str) -> str | None:
    """The name of the base a file belongs to (knowledge/styles/<name>/, knowledge/my-notes/<name>/), else None."""
    parts = path.split("/")
    return parts[1] if len(parts) > 2 and parts[0] in ("styles", "my-notes") else None


def kb_search(query: str, limit: int | None = DEFAULT_SEARCH_LIMIT, base: str | None = None) -> dict:
    """Search headings and bodies, ignoring case and diacritics on both sides. ``limit`` 1..50 (default 8);
    ``base``: only the general chapters and the base of that name, not the other styles. ``total_matches`` counts every matching section, ``results`` holds the best ``limit`` of them."""
    limit = DEFAULT_SEARCH_LIMIT if limit is None else limit
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_SEARCH_LIMIT:
        raise KbError(f"limit must be an integer 1..{MAX_SEARCH_LIMIT}")
    terms = [t for t in re.findall(r"\w+", _fold(query)) if len(t) > 1]
    if not terms:
        raise KbError("query needs at least one word")
    hits = []
    for p in _files():
        if base is not None and _base_of(_rel(p)) not in (None, base):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for heading, body in _sections(text):
            hay = _fold(heading + "\n" + body)
            score = sum(hay.count(t) for t in terms) + 3 * sum(t in _fold(heading) for t in terms)
            if score and all(t in hay for t in terms[:1]):
                hits.append({"path": _rel(p), "section": heading, "score": score,
                             "excerpt": body[:700] + ("…" if len(body) > 700 else "")})
    hits.sort(key=lambda h: -h["score"])
    return {"query": query, "limit": limit, "total_matches": len(hits), "returned": min(limit, len(hits)),
            "results": hits[:limit],
            "note": "Excerpts only; use kb with action 'read' and the path for the full chapter."
                    + (f" {len(hits) - limit} more matching sections: raise limit (max {MAX_SEARCH_LIMIT})."
                       if len(hits) > limit else "")}


def kb_read(path: str, section: str | None = None, offset: int = 0, limit: int | None = None) -> dict:
    path = re.sub(r"^(?:\./)?knowledge/", "", path.replace("\\", "/"))       # the recipes and the chapters write it with the folder
    target = (KB_DIR / path).resolve()
    ids = chapter_ids()
    if KB_DIR.resolve() not in target.parents:
        raise KbError(f"{path!r} is outside knowledge/; give one of the chapter ids", chapters=ids)
    if target.suffix != ".md":
        raise KbError(f"{path!r} is not a .md chapter; give one of the chapter ids", chapters=ids)
    if not target.is_file():
        raise KbError(f"no chapter {path!r}; give one of the chapter ids", chapters=ids)
    text = target.read_text(encoding="utf-8", errors="replace")
    if section:
        chunks = [(h, b) for h, b in _sections(text) if section.lower() in h.lower()]
        if not chunks:
            raise KbError(f"section {section!r} not found in {path}")
        text = "\n\n".join(f"## {h}\n{b}" for h, b in chunks)
    limit = DEFAULT_PAGE if limit is None else limit
    if (isinstance(offset, bool) or not isinstance(offset, int) or offset < 0
            or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_READ):
        raise KbError(f"offset must be an integer >= 0 and limit 1..{MAX_READ} characters")
    page = text[offset:offset + limit]
    end = offset + len(page)
    truncated = end < len(text)
    result = {"path": target.relative_to(KB_DIR.resolve()).as_posix(), "content": page, "offset": offset, "total_chars": len(text),
              "truncated": truncated}
    if truncated:
        result["next_offset"] = end
        result["hint"] = f"{len(text) - end} more characters: call again with offset={end}"
    return result
