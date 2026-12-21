"""``sounds/bank.json``: the catalogue of candidate sounds and the owner's verdicts about them.

Standard library only. Every change is read-modify-write under a lock and written atomically (temp file +
``os.replace``), and ``update`` refuses a result that lost an entry. A verdict (keep / reject / maybe) is only what
the OWNER said after listening: ``set_verdict`` refuses anything but ``decided_by == "owner"`` and needs his note or
quote. Measurements and preset names are not a verdict (knowledge/12-brzmienia-presety-template.md).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

SCHEMA_VERSION = "1.0"
BANK_FILE = Path("sounds") / "bank.json"
KINDS = ("drum", "pitched")
STATUSES = ("untested", "keep", "reject", "maybe")
OWNER_STATUSES = ("keep", "reject", "maybe")
SOURCE_TYPES = ("donor", "sample")
ID_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_NOTE = 1000

_lock = threading.RLock()


class BankError(ValueError):
    """A refused bank operation; ``code`` is stable, ``message`` says why."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def empty() -> dict:
    return {"schema_version": SCHEMA_VERSION, "sounds": []}


def default_path(root: Path) -> Path:
    return Path(root) / BANK_FILE


# ------------------------------------------------------------------------------ ids and entries

def slug(text: object, limit: int = 24) -> str:
    """Lowercase a-z0-9 and dashes, at most ``limit`` characters, "x" when nothing is left."""
    out = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") if isinstance(text, str) else ""
    return out[:limit].strip("-") or "x"


def source_hash(source: dict) -> str:
    """The hash an id carries: the sample's sha256, or sha256 of "<flp sha256>:<channel>" for a donor channel."""
    if source.get("type") == "donor":
        return hashlib.sha256(f"{source['sha256']}:{source['channel']}".encode()).hexdigest()
    return str(source["sha256"])


def make_id(role: str, name: str, source: dict) -> str:
    """Stable id: role prefix + short name + 6 hex of the source hash (e.g. ``kick-909-kick-1a2b3c``)."""
    return f"{slug(role, 12)}-{slug(name)}-{source_hash(source)[:6]}"


def new_entry(name: str, kind: str, proposed_roles: list[str], source: dict, caveats: list[str] | None = None) -> dict:
    """A fresh entry: no auditions, verdict "untested". The id comes from the first proposed role."""
    entry = {"id": make_id(proposed_roles[0] if proposed_roles else kind, name, source), "name": name, "kind": kind,
             "proposed_roles": list(proposed_roles), "source": source, "caveats": list(caveats or []),
             "auditions": [], "verdict": {"status": "untested", "roles": [], "note": "", "decided_by": None,
                                          "date": None},
             "history": []}
    check_entry(entry)
    return entry


def check_entry(entry: object) -> None:
    """Raise BankError when ``entry`` does not have the shape of the schema (structure only)."""
    if not isinstance(entry, dict):
        raise BankError("BAD_ENTRY", "an entry must be an object")
    sid = entry.get("id")
    if not isinstance(sid, str) or not ID_PATTERN.fullmatch(sid) or len(sid) > 60:
        raise BankError("BAD_ENTRY", f"id {sid!r} must be a lowercase slug")
    if not isinstance(entry.get("name"), str) or not entry["name"].strip():
        raise BankError("BAD_ENTRY", f"{sid}: name must be a non-empty string")
    if entry.get("kind") not in KINDS:
        raise BankError("BAD_ENTRY", f"{sid}: kind must be one of {KINDS}")
    roles = entry.get("proposed_roles")
    if not isinstance(roles, list) or not roles or not all(isinstance(r, str) and r for r in roles):
        raise BankError("BAD_ENTRY", f"{sid}: proposed_roles must be a non-empty list of strings")
    source = entry.get("source")
    if not isinstance(source, dict) or source.get("type") not in SOURCE_TYPES:
        raise BankError("BAD_ENTRY", f"{sid}: source.type must be one of {SOURCE_TYPES}")
    needed = ("flp", "sha256", "channel", "channel_name") if source["type"] == "donor" else ("path", "sha256")
    missing = [key for key in needed if key not in source]
    if missing:
        raise BankError("BAD_ENTRY", f"{sid}: source misses {missing}")
    for key in ("caveats", "auditions", "history"):
        if not isinstance(entry.get(key), list):
            raise BankError("BAD_ENTRY", f"{sid}: {key} must be a list")
    verdict = entry.get("verdict")
    if not isinstance(verdict, dict) or verdict.get("status") not in STATUSES:
        raise BankError("BAD_ENTRY", f"{sid}: verdict.status must be one of {STATUSES}")


# ------------------------------------------------------------------------------ load, save, update

def load(path: Path) -> dict:
    """The bank at ``path``; an empty bank when the file does not exist. Raises ValueError on a bad file."""
    path = Path(path)
    if not path.is_file():
        return empty()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("sounds"), list):
        raise ValueError(f"{path}: not a sound bank of schema {SCHEMA_VERSION}")
    return data


def _replace(temp: str, path: Path, attempts: int = 20) -> None:
    """``os.replace`` with a short retry: on Windows a scanner or indexer may hold the target for a moment."""
    for attempt in range(attempts):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05)


def save(data: dict, path: Path) -> None:
    """Atomic write (temp file in the same folder, then ``os.replace``)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    handle, temp = tempfile.mkstemp(prefix=".bank-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        _replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def update(path: Path, change: Callable[[dict], object]) -> object:
    """Read the bank, let ``change`` edit it in place, check no entry was lost, write atomically.

    Returns what ``change`` returns. When ``change`` raises, nothing is written."""
    with _lock:
        data = load(path)
        before = {entry["id"] for entry in data["sounds"]}
        result = change(data)
        ids = [entry["id"] for entry in data["sounds"]]
        if len(ids) != len(set(ids)):
            raise BankError("DUPLICATE_ID", "the change produced a duplicate id")
        if not before <= set(ids):
            raise BankError("ENTRY_LOST", f"the change would drop {sorted(before - set(ids))}")
        save(data, path)
        return result


def find(data: dict, sound_id: str) -> dict | None:
    return next((entry for entry in data["sounds"] if entry["id"] == sound_id), None)


def _need(data: dict, sound_id: str) -> dict:
    entry = find(data, sound_id)
    if entry is None:
        raise BankError("UNKNOWN_SOUND", f"{sound_id!r} is not in the bank")
    return entry


# ------------------------------------------------------------------------------ operations

def add(path: Path, entry: dict) -> dict:
    """Add an entry; ``ALREADY_EXISTS`` when the id is taken (nothing is replaced)."""
    check_entry(entry)

    def change(data: dict) -> dict:
        if find(data, entry["id"]) is not None:
            raise BankError("ALREADY_EXISTS", f"{entry['id']!r} is already in the bank")
        data["sounds"].append(copy.deepcopy(entry))
        return entry

    return update(path, change)


def add_audition(path: Path, sound_id: str, audition: dict) -> dict:
    """Append one audition (successful or failed) to an entry. Never touches the verdict."""
    def change(data: dict) -> dict:
        entry = _need(data, sound_id)
        entry["auditions"].append(copy.deepcopy(audition))
        return entry

    return update(path, change)


def set_verdict(path: Path, sound_id: str, status: object, *, decided_by: object, roles: object = None,
                note: object = "", quote: object = "", date: str | None = None) -> dict:
    """Record the OWNER's verdict. Refused unless ``decided_by == "owner"`` and a note or quote is given.

    The previous verdict (when it was not the untouched "untested") is appended to the entry's ``history``."""
    if decided_by != "owner":
        raise BankError("VERDICT_NEEDS_OWNER", 'a verdict is only what the owner said: decided_by must be "owner"')
    if status not in OWNER_STATUSES:
        raise BankError("INVALID_STATUS", f"status must be one of {OWNER_STATUSES}")
    if not isinstance(note, str) or not isinstance(quote, str):
        raise BankError("INVALID_ARGUMENT", "note and quote must be strings")
    if not (note.strip() or quote.strip()):
        raise BankError("VERDICT_NEEDS_QUOTE", "give the owner's words (quote) or a note of what he said")
    if len(note) > MAX_NOTE or len(quote) > MAX_NOTE:
        raise BankError("INVALID_ARGUMENT", f"note and quote are limited to {MAX_NOTE} characters")
    roles = [] if roles is None else roles
    if not isinstance(roles, list) or not all(isinstance(role, str) and role for role in roles):
        raise BankError("INVALID_ARGUMENT", "roles must be a list of strings")
    stamp = date or today()

    def change(data: dict) -> dict:
        entry = _need(data, sound_id)
        old = entry["verdict"]
        if old.get("status") != "untested" or old.get("note") or old.get("decided_by"):
            entry["history"].append({**copy.deepcopy(old), "replaced_on": stamp})
        entry["verdict"] = {"status": status, "roles": list(roles), "note": note.strip(),
                            **({"quote": quote.strip()} if quote.strip() else {}),
                            "decided_by": "owner", "date": stamp}
        return entry

    return update(path, change)


def list_entries(data: dict, *, role: str | None = None, kind: str | None = None,
                 status: str | None = None) -> list[dict]:
    """Entries filtered by a role (a proposed role or one of the owner's verdict roles), kind and verdict status."""
    out = []
    for entry in data["sounds"]:
        if kind is not None and entry["kind"] != kind:
            continue
        if status is not None and entry["verdict"]["status"] != status:
            continue
        if role is not None and role not in entry["proposed_roles"] and role not in entry["verdict"].get("roles", []):
            continue
        out.append(entry)
    return out


def pick(data: dict, role: str, include_untested: bool = False) -> list[dict]:
    """Sounds for a role, best first: owner's "keep", then "maybe"; "untested" only with ``include_untested``.

    A kept sound counts for the roles the owner named in his verdict, else for its proposed roles. Rejected
    sounds are never offered."""
    order = ["keep", "maybe"] + (["untested"] if include_untested else [])
    out = []
    for entry in data["sounds"]:
        status = entry["verdict"]["status"]
        if status not in order:
            continue
        roles = entry["verdict"].get("roles") or entry["proposed_roles"]
        if role in roles:
            out.append(entry)
    return sorted(out, key=lambda entry: order.index(entry["verdict"]["status"]))
