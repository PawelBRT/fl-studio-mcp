"""Bases of knowledge by subject: one folder per style or kind of work (techno, disco, remix), read only when the user works on it.

Shipped ones stand in ``knowledge/styles/<name>/`` and change with an update. The user's own stand in ``knowledge/my-notes/<name>/``, which no update
touches; with the same name as a shipped one they add to it. A base is ``card.md`` (short, read first), ``tricks.md`` (one entry per technique, with what
became of it) and ``sources.md`` (addresses). The limits are kept here, not by a request to the model: the card stays short, an opinion needs the user's words.
"""
from __future__ import annotations

import contextlib
import os
import re
import time
from pathlib import Path
from typing import Iterator

from . import knowledge, write
from .control.store import _RESERVED, _write

NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?")
ENTRY = re.compile(r"(?m)^## (T\d{3}) \| (read|tried|liked|rejected) \| (\d{4}-\d\d-\d\d) \| (.+)$")
CARD, TITLE, TEXT, QUOTE, ENTRIES, SHOWN = 2400, 90, 900, 300, 300, 40
STATUS = ("read", "tried", "liked", "rejected")
ADDRESS = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


class BaseError(ValueError):
    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code, self.extra = code, extra


def _own() -> Path:
    return knowledge.KB_DIR / "my-notes"


def _shipped() -> Path:
    return knowledge.KB_DIR / "styles"


def _name(name: object) -> str:
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in _RESERVED:
        raise BaseError("INVALID_ARGUMENT", "the name of a base is small letters, digits and hyphens, at most 40: techno, tech-house, remix")
    return name


def _folder(parent: Path, name: str) -> Path | None:
    """The folder of a base, never through a link that leads elsewhere."""
    folder = parent / name
    return folder if folder.is_dir() and folder.resolve() == parent.resolve() / name else None


def _text(folder: Path | None, file: str) -> str:
    path = folder / file if folder else None
    if path is None or not path.is_file() or path.resolve().parent != folder.resolve():
        return ""
    return path.read_text(encoding="utf-8-sig", errors="replace")


def entries(text: str) -> list[dict]:
    found = list(ENTRY.finditer(text))
    return [{"id": m[1], "status": m[2], "date": m[3], "title": m[4].strip(), "text": text[m.end():(found[i + 1].start() if i + 1 < len(found) else len(text))].strip()}
            for i, m in enumerate(found)]


def _about(card: str, name: str) -> tuple[str, str]:
    """Title and first sentence-line of a card."""
    rows = [row.strip() for row in card.splitlines() if row.strip()]
    title = next((row[2:].strip() for row in rows if row.startswith("# ")), name)
    return title, next((row for row in rows if not row.startswith("#")), "")[:160]


def listing() -> list[dict]:
    rows = []
    names = {path.name for parent in (_own(), _shipped()) if parent.is_dir() for path in parent.iterdir() if NAME.fullmatch(path.name)}
    for name in sorted(names):
        own, shipped = _folder(_own(), name), _folder(_shipped(), name)
        mine, ready = _text(own, "card.md"), _text(shipped, "card.md")
        if mine or ready:
            title, about = _about(mine or ready, name)
            rows.append({"base": name, "title": title, "about": about, "own": bool(mine), "shipped": bool(ready), "entries": len(entries(_text(own, "tricks.md")))})
    return rows


def _must(name: object) -> tuple[str, Path | None, Path | None]:
    name = _name(name)
    own, shipped = _folder(_own(), name), _folder(_shipped(), name)
    if not (_text(own, "card.md") or _text(shipped, "card.md")):
        raise BaseError("NO_BASE", f"there is no base {name!r}", bases=[row["base"] for row in listing()],
                        next_step="Ask the user whether to make one: guide(task='build_style_base'). Without it work from the general chapters.")
    return name, own, shipped


def opened(which: object) -> dict:
    """The card and the list of entries of a base (``disco``), or one entry (``disco/T003``)."""
    name, _, entry = which.partition("/") if isinstance(which, str) else (which, "", "")
    name, own, shipped = _must(name)
    rows = [{**row, "from": "shipped"} for row in entries(_text(shipped, "tricks.md"))] + [{**row, "from": "own"} for row in entries(_text(own, "tricks.md"))]
    if entry:
        found = [row for row in rows if row["id"] == entry.upper()]
        if not found:
            raise BaseError("NO_ENTRY", f"no entry {entry[:20]!r} in {name}", entries=[row["id"] for row in rows][:SHOWN])
        return {"base": name, "entries": found}
    order = {"liked": 0, "tried": 1, "read": 2, "rejected": 3}
    rows.sort(key=lambda row: row["id"], reverse=True)
    rows.sort(key=lambda row: order[row["status"]])
    judged = [row for row in rows if row["status"] in ("liked", "rejected")]
    return {"base": name, **({"card": _text(shipped, "card.md")} if shipped else {}), **({"own_card": _text(own, "card.md")} if _text(own, "card.md") else {}),
            "taste": [f"{row['status']}: {row['title']}" for row in judged[:SHOWN]],
            "entries": [f"{row['id']} | {row['status']} | {row['title']}" for row in rows[:SHOWN]], "entries_total": len(rows),
            "how": f"One entry: kb(action='open', query_or_id='{name}/T001'). Never do again what is marked rejected. What was learnt today: kb_note add."}


@contextlib.contextmanager
def _alone(name: str) -> Iterator[Path]:
    """One writer at a time over all assistants; the operating system drops the lock when a process ends."""
    parent = _own()
    parent.mkdir(parents=True, exist_ok=True)
    if parent.resolve() != knowledge.KB_DIR.resolve() / parent.name:
        raise BaseError("INVALID_ARGUMENT", "knowledge/my-notes is a link to another place; nothing was written")
    try:
        fd = write._open_and_lock(parent / ".bases.lock", time.monotonic() + 10)
    except write.MutationBusy:
        raise BaseError("BUSY", "another assistant is writing into the bases; try again in a moment") from None
    try:
        folder = parent / name
        if folder.exists() and _folder(parent, name) is None:
            raise BaseError("INVALID_ARGUMENT", f"{name} is not an ordinary folder")
        for file in ("card.md", "tricks.md", "sources.md", "old"):
            path = folder / file
            if path.is_symlink() or (path.exists() and path.resolve().parent != folder.resolve()):
                raise BaseError("INVALID_ARGUMENT", f"{file} is a link; nothing was written")
        yield folder
    except OSError as exc:
        raise BaseError("WRITE_FAILED", f"the base could not be written: {type(exc).__name__}") from None
    finally:
        with contextlib.suppress(OSError):
            write._unlock(fd)
        os.close(fd)


def _plain(value: object, what: str, limit: int, line: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BaseError("INVALID_ARGUMENT", f"{what} is missing", path=what)
    text = " ".join(value.split()) if line else "\n".join(value.splitlines()).strip()
    if len(text) > limit:
        raise BaseError("TOO_LONG", f"{what} has {len(text)} characters, the limit is {limit}: keep what changes a decision", path=what)
    if ADDRESS.search(text):
        raise BaseError("ADDRESS_IN_TEXT", f"{what} holds an address; give it in sources", path=what)
    return text


def _card(value: object) -> str:
    text = _plain(value, "card", CARD)
    if not text.startswith("# ") or ENTRY.search(text):
        raise BaseError("INVALID_ARGUMENT", "a card begins with '# <name of the style>', then one line that says what it is", path="card")
    return text + "\n"


def _sources(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 20 or not all(isinstance(row, str) and re.fullmatch(r"https?://[^\s<>\"]{4,400}", row.strip()) for row in value):
        raise BaseError("INVALID_ARGUMENT", "sources is a list of at most 20 addresses that begin with https://", path="sources")
    return [row.strip() for row in value]


def _add_sources(folder: Path, name: str, rows: list[str], mark: str) -> None:
    if rows:
        text = _text(folder, "sources.md") or f"# {name}: sources\n\n"
        _write(folder / "sources.md", text.rstrip("\n") + "\n" + "".join(f"- {mark}{row}\n" for row in rows))


def _judged(status: object, quote: object) -> tuple[str, str]:
    if status not in STATUS:
        raise BaseError("INVALID_ARGUMENT", f"status is one of {', '.join(STATUS)}", path="status")
    words = _plain(quote, "quote", QUOTE, line=True) if quote is not None else ""
    if status in ("liked", "rejected") and not words:
        raise BaseError("NEEDS_THE_USERS_WORDS", "liked and rejected need quote: what the user said after listening. A measurement or your own opinion is not enough.", path="quote")
    return status, words


def note(action: str, base: str, card: str | None = None, title: str | None = None, text: str | None = None, id: str | None = None,
         status: str | None = None, quote: str | None = None, sources: list | None = None) -> dict:
    """create (base, card, sources?), card (base, card: a new version, the old one is kept), add (base, title, text, status?, quote?, sources?) or
    status (base, id, status, quote?)."""
    name, day, rows = _name(base), time.strftime("%Y-%m-%d"), _sources(sources)
    if action in ("create", "card"):
        words = _card(card)
        with _alone(name) as folder:
            old = _text(folder if folder.is_dir() else None, "card.md")
            if action == "create" and old:
                raise BaseError("BASE_EXISTS", f"{name} is there already; read it with kb open and use action 'card' to change its card")
            if action == "card" and not old and not _folder(_shipped(), name):
                raise BaseError("NO_BASE", f"there is no base {name!r}; use action 'create'")
            if old and old != words:
                stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9:09d}"
                _write(folder / "old" / f"card-{stamp}.txt", old)
            _write(folder / "card.md", words)
            _add_sources(folder, name, rows, "")
        return {"base": name, "file": f"knowledge/my-notes/{name}/card.md", "old_card_kept": bool(old and old != words)}
    _must(name)
    if action == "add":
        title, text = _plain(title, "title", TITLE, line=True).replace("|", "/"), _plain(text, "text", TEXT)
        if re.search(r"(?m)^#{1,3} ", text):
            raise BaseError("INVALID_ARGUMENT", "text holds no headings; one entry is one technique", path="text")
        status, words = _judged(status or "read", quote)
        with _alone(name) as folder:
            kept = _text(folder if folder.is_dir() else None, "tricks.md")
            mine = entries(kept)
            same = [row["id"] for row in mine + entries(_text(_folder(_shipped(), name), "tricks.md")) if row["title"].casefold() == title.casefold()]
            if same:
                raise BaseError("ENTRY_EXISTS", f"{same[0]} has this title; change its status or give the new thing its own title", id=same[0])
            if len(mine) >= ENTRIES:
                raise BaseError("TOO_MANY", f"{ENTRIES} entries in {name}; the user can tidy it up in the settings window, page Knowledge")
            number = max([int(row["id"][1:]) for row in mine] + [100]) + 1            # 001-100 belong to the shipped entries
            one = f"## T{number} | {status} | {day} | {title}\n{text}\n" + (f"User: \"{words}\"\n" if words else "")
            _write(folder / "tricks.md", (kept.rstrip("\n") + "\n\n" if kept else f"# {name}: tricks\n\n") + one)
            _add_sources(folder, name, rows, f"T{number}: ")
        return {"base": name, "id": f"T{number}", "status": status}
    status, words = _judged(status, quote)
    with _alone(name) as folder:
        kept = _text(folder if folder.is_dir() else None, "tricks.md")
        found = next((m for m in ENTRY.finditer(kept) if m[1] == str(id).upper()), None)
        if found is None:
            raise BaseError("NO_ENTRY", f"no own entry {str(id)[:20]!r} in {name}; a shipped one (below T101) is not changed: add an own entry instead", entries=[row["id"] for row in entries(kept)][:SHOWN])
        after = ENTRY.search(kept, found.end())
        end = after.start() if after else len(kept)
        body = kept[found.end():end].rstrip("\n") + (f"\nUser, {day}: \"{words}\"" if words else "")
        _write(folder / "tricks.md", kept[:found.start()] + f"## {found[1]} | {status} | {day} | {found[4]}" + body + "\n" + ("\n" + kept[end:] if after else ""))
    return {"base": name, "id": found[1], "status": status}
