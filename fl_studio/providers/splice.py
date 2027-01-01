"""Read-only access to the local Splice sample/preset library (``sounds.db``).

Guarantees:
  * never writes to Splice data (SQLite is opened strictly read-only, falling
    back to a private temporary copy when locked by the Splice desktop app);
  * never uses the network;
  * never exposes raw user home paths, absolute ``local_path`` values, or the
    Splice account folder name (``users/<account>/``) in any returned dict or
    error message;
  * only reports ``downloaded=True`` and resolves files via ``resolve_file()``
    when the target file exists inside one of the allowed Splice roots.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..bridge import host_config
from . import loopcloud

DB_ENV = "SPLICE_MCP_DB"
LIBRARY_ENV = "SPLICE_MCP_LIBRARY"
ALT_ROOT_ENV = "FL_SPLICE_ROOT"
DEFAULT_LIMIT = 20
MAX_LIMIT = loopcloud.MAX_LIMIT
REFRESH_CHECK_SECONDS = loopcloud.REFRESH_CHECK_SECONDS
KINDS = loopcloud.KINDS
SOUND_NOTE = "Splice catalogue metadata only; names and tags do not prove how a sound fits."


def _safe_root(path: Path, home: Path) -> Path | None:
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved == Path(resolved.anchor) or home.is_relative_to(resolved):
        return None
    return resolved


def default_config(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Locate local Splice ``sounds.db`` and safe library root directories."""
    env = os.environ if environ is None else environ
    userprofile = env.get("USERPROFILE")
    home = Path(userprofile).resolve() if userprofile else Path.home().resolve()
    local_app_data = Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else (home / "AppData" / "Local")

    database: Path | None = None
    explicit_db = env.get(DB_ENV, "").strip()
    if explicit_db:
        cand = Path(explicit_db)
        if cand.is_file():
            database = cand
    else:
        users_dir = local_app_data / "SpliceSettings" / "users"
        if users_dir.is_dir():
            found: list[tuple[int, Path]] = []
            try:
                for cand in users_dir.rglob("sounds.db"):
                    try:
                        if cand.is_file():
                            found.append((cand.stat().st_mtime_ns, cand))
                    except OSError:
                        continue
            except OSError:
                found = []
            if found:
                found.sort(key=lambda row: row[0], reverse=True)
                database = found[0][1]

    return {"database": database, "roots": library_roots(env)}


def library_roots(environ: Mapping[str, str] | None = None) -> list[Path]:
    """Folders with downloaded samples: never a drive, the user's home or a folder above it."""
    env = os.environ if environ is None else environ
    environ = None if env is os.environ else environ
    userprofile = env.get("USERPROFILE")
    home = Path(userprofile).resolve() if userprofile else Path.home().resolve()
    candidates: list[Path] = []
    for var in (LIBRARY_ENV, ALT_ROOT_ENV):
        raw = env.get(var, "").strip()
        if raw:
            for part in raw.split(os.pathsep):
                if part.strip():
                    candidates.append(Path(part.strip()))
    documents = host_config.windows_known_documents_dir() if environ is None else None       # may be moved into a cloud folder
    candidates += [home / "Documents" / "Splice", *([documents / "Splice"] if documents else []), home / "Splice"]

    roots: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        safe = _safe_root(cand, home)
        if safe is not None and safe.is_dir() and safe not in seen:
            seen.add(safe)
            roots.append(safe)
    return roots


def catalogue_present(environ: Mapping[str, str] | None = None) -> bool:
    """True when a readable local Splice ``sounds.db`` file is found."""
    db = default_config(environ).get("database")
    return db is not None and Path(db).is_file()


@contextmanager
def _open_readonly(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open ``db_path`` read-only; copy to a private temp dir if locked."""
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0, check_same_thread=False)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
    except sqlite3.OperationalError:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
            conn = None
        with loopcloud.private_temp_dir("fl_studio_splice_") as tmp_dir:
            copied = Path(tmp_dir) / "sounds.db"
            shutil.copy2(db_path, copied)
            for suffix in ("-wal", "-shm"):
                side = Path(str(db_path) + suffix)
                if side.is_file():
                    shutil.copy2(side, Path(str(copied) + suffix))
            tmp_conn = sqlite3.connect(
                copied.resolve().as_uri() + "?mode=ro",
                uri=True,
                timeout=2.0,
                check_same_thread=False,
            )
            tmp_conn.execute("PRAGMA query_only = ON")
            try:
                yield tmp_conn
            finally:
                tmp_conn.close()
        return
    try:
        yield conn
    finally:
        conn.close()


def _parse_tags(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()]
    text = str(raw).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(t).strip() for t in parsed if str(t).strip()]
        except ValueError:
            pass
    return [part.strip() for part in text.split(",") if part.strip()]


def _parse_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _finite_nonneg(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative finite number")
    num = float(value)
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return num


def _strict_limit(value: Any, max_limit: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"limit must be an integer in 1..{max_limit}")
    return min(value, max_limit)


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}
    except sqlite3.Error:
        return set()


def _resolve_in_roots(raw_path: Any, rel_dir: Any, filename: str, roots: list[Path]) -> tuple[Path | None, str | None]:
    """Return ``(resolved_path, relative_posix)`` only when the file exists inside ``roots``."""
    if not roots:
        return None, None
    candidates: list[Path] = []
    if isinstance(raw_path, str) and raw_path.strip() and "\x00" not in raw_path:
        p = Path(raw_path.strip())
        if p.is_absolute():
            candidates.append(p)
        else:
            for root in roots:
                candidates.append(root / p)
                candidates.append(root / "Samples" / p)
                candidates.append(root / "presets" / p)
    if isinstance(rel_dir, str) and rel_dir.strip() and filename and "\x00" not in rel_dir and "\x00" not in filename:
        d = Path(rel_dir.strip())
        if d.is_absolute():
            candidates.append(d / filename)
        else:
            for root in roots:
                candidates.append(root / d / filename)
                candidates.append(root / "Samples" / d / filename)
                candidates.append(root / "presets" / d / filename)

    for cand in candidates:
        try:
            resolved = cand.resolve(strict=False)
        except (OSError, RuntimeError):
            continue
        for root in roots:
            try:
                if resolved.is_relative_to(root) and resolved.is_file():
                    return resolved, resolved.relative_to(root).as_posix()
            except (OSError, RuntimeError):
                continue
    return None, None


class SpliceCatalogue:
    """Read-only, signature-cached view over a local Splice ``sounds.db``."""

    def __init__(self, database: Path, roots: list[Path]):
        self.database = Path(database)
        safe_roots: list[Path] = []
        seen: set[Path] = set()
        for r in roots:
            try:
                resolved = Path(r).resolve()
            except (OSError, RuntimeError):
                continue
            if resolved == Path(resolved.anchor) or resolved in seen:
                continue
            seen.add(resolved)
            safe_roots.append(resolved)
        self.roots = safe_roots
        self._lock = threading.Lock()
        self._loaded_signature: tuple[Any, ...] | None = None
        self._last_check = 0.0
        self._items: list[dict[str, Any]] = []
        self._by_id: dict[str, dict[str, Any]] = {}
        self._paths: dict[str, Path] = {}
        self._packs: list[dict[str, Any]] = []

    def _signature(self) -> tuple[Any, ...]:
        parts: list[Any] = []
        for suffix in ("", "-wal"):
            target = Path(str(self.database) + suffix)
            try:
                st = target.stat()
                parts.append((st.st_mtime_ns, st.st_size))
            except OSError:
                parts.append(None)
        return tuple(parts)

    def ensure_loaded(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self._loaded_signature is not None and now - self._last_check < REFRESH_CHECK_SECONDS:
                return
            sig = self._signature()
            if self._loaded_signature is not None and sig == self._loaded_signature:
                self._last_check = now
                return
            self._load()
            self._loaded_signature = sig
            self._last_check = time.monotonic()

    def _load(self) -> None:
        with _open_readonly(self.database) as conn:
            sample_cols = _table_columns(conn, "samples")
            pack_cols = _table_columns(conn, "packs")
            if not sample_cols:
                self._items, self._by_id, self._paths, self._packs = [], {}, {}, []
                return

            def scol(name: str) -> str:
                return f's."{name}"' if name in sample_cols else "NULL"

            def pcol(name: str) -> str:
                return f'p."{name}"' if name in pack_cols else "NULL"

            id_expr = 's."id"' if "id" in sample_cols else "s.rowid"
            join_sql = (
                'LEFT JOIN packs p ON p.uuid = s.pack_uuid'
                if ("pack_uuid" in sample_cols and "uuid" in pack_cols)
                else ""
            )
            sql = (
                f"SELECT {id_expr}, {scol('local_path')}, {scol('dir')}, {scol('filename')}, "
                f"{scol('audio_key')}, {scol('bpm')}, {scol('chord_type')}, {scol('duration')}, "
                f"{scol('genre')}, {scol('pack_uuid')}, {scol('sample_type')}, {scol('tags')}, "
                f"{scol('provider_name')}, {pcol('name')}, {pcol('genre')}, {pcol('description')} "
                f"FROM samples s {join_sql}"
            )
            rows = conn.execute(sql).fetchall()

            pack_rows: list[tuple[Any, ...]] = []
            if pack_cols:
                psql = f"SELECT {pcol('uuid')}, {pcol('name')}, {pcol('genre')}, {pcol('description')}, {pcol('provider_name')} FROM packs p"
                pack_rows = conn.execute(psql).fetchall()

        items: list[dict[str, Any]] = []
        by_id: dict[str, dict[str, Any]] = {}
        paths: dict[str, Path] = {}
        pack_counts: Counter[str] = Counter()
        pack_dl_counts: Counter[str] = Counter()

        for row in rows:
            (
                raw_id, raw_local_path, raw_dir, raw_filename,
                raw_key, raw_bpm, raw_chord, raw_duration,
                raw_genre, raw_pack_uuid, raw_sample_type, raw_tags,
                raw_provider, pack_name, pack_genre, _pack_desc,
            ) = row
            item_id = f"splice:{raw_id}"
            filename = str(raw_filename or "").strip()
            if not filename and isinstance(raw_local_path, str):
                filename = Path(raw_local_path).name
            resolved, rel_posix = _resolve_in_roots(raw_local_path, raw_dir, filename, self.roots)
            downloaded = resolved is not None
            kind = loopcloud.file_kind(filename or (rel_posix or ""))
            parsed_key = loopcloud.parse_key(str(raw_key)) if raw_key else None
            if parsed_key is not None and not parsed_key[1] and str(raw_chord).strip().lower() in ("major", "minor"):
                parsed_key = (parsed_key[0], str(raw_chord).strip().lower())       # Splice keeps the note and major/minor apart
            key_label = None
            camelot_label = None
            if parsed_key is not None:
                pc, mode = parsed_key
                key_label = f"{loopcloud.NOTE_NAMES[pc]} {mode}".strip() if mode else loopcloud.NOTE_NAMES[pc]
                camelot_label = loopcloud.camelot(pc, mode) if mode else None
            bpm_val = _parse_number(raw_bpm)
            duration_s = _parse_number(raw_duration)
            if duration_s is not None:
                duration_s = round(duration_s / 1000.0, 3)         # whole milliseconds
            genre = str(raw_genre or pack_genre or "").strip() or None
            pack_uid = str(raw_pack_uuid or "").strip() or None
            item = {
                "id": item_id,
                "name": filename or item_id,
                "kind": kind,
                "downloaded": downloaded,
                "availability": "downloaded" if downloaded else "not_downloaded",
                "relative_path": rel_posix,
                "pack": str(pack_name).strip() if pack_name else None,
                "pack_uuid": pack_uid,
                "genre": genre,
                "sample_type": str(raw_sample_type).strip() if raw_sample_type else None,
                "bpm": round(bpm_val, 3) if bpm_val is not None else None,
                "key": key_label,
                "camelot": camelot_label,
                "chord_type": str(raw_chord).strip() if raw_chord else None,
                "duration_s": duration_s,
                "tags": _parse_tags(raw_tags),
                "provider_name": str(raw_provider).strip() if raw_provider else None,
                "_parsed_key": parsed_key,
            }
            items.append(item)
            by_id[item_id] = item
            if resolved is not None:
                paths[item_id] = resolved
            if pack_uid:
                pack_counts[pack_uid] += 1
                if downloaded:
                    pack_dl_counts[pack_uid] += 1

        packs: list[dict[str, Any]] = []
        for prow in pack_rows:
            p_uuid, p_name, p_genre, p_desc, p_prov = prow
            uid = str(p_uuid or "").strip()
            if not uid:
                continue
            packs.append({
                "uuid": uid,
                "name": str(p_name or "").strip() or uid,
                "genre": str(p_genre).strip() if p_genre else None,
                "description": str(p_desc).strip() if p_desc else None,
                "provider_name": str(p_prov).strip() if p_prov else None,
                "item_count": pack_counts.get(uid, 0),
                "downloaded_count": pack_dl_counts.get(uid, 0),
            })
        packs.sort(key=lambda row: row["name"].casefold())

        self._items = items
        self._by_id = by_id
        self._paths = paths
        self._packs = packs

    @staticmethod
    def _public(item: dict[str, Any]) -> dict[str, Any]:
        return {k: (list(v) if isinstance(v, list) else v) for k, v in item.items() if not k.startswith("_")}

    def find(
        self,
        *,
        query: str | None = None,
        genre: str | None = None,
        sample_type: str | None = None,
        kind: str | None = None,
        key: str | None = None,
        compatible_keys: bool = False,
        bpm: float | None = None,
        bpm_tolerance: float = 3.0,
        allow_half_double: bool = False,
        min_duration_s: float | None = None,
        max_duration_s: float | None = None,
        tags: list[str] | None = None,
        pack: str | None = None,
        local_only: bool = False,
        limit: int = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        self.ensure_loaded()
        cap = _strict_limit(limit, MAX_LIMIT)
        bpm_val = _finite_nonneg(bpm, "bpm") if bpm is not None else None
        tol_val = _finite_nonneg(bpm_tolerance, "bpm_tolerance")
        min_dur = _finite_nonneg(min_duration_s, "min_duration_s") if min_duration_s is not None else None
        max_dur = _finite_nonneg(max_duration_s, "max_duration_s") if max_duration_s is not None else None

        words = query.casefold().split() if isinstance(query, str) and query.strip() else []
        genre_q = genre.casefold().strip() if isinstance(genre, str) and genre.strip() else None
        stype_q = sample_type.casefold().strip() if isinstance(sample_type, str) and sample_type.strip() else None
        pack_q = pack.casefold().strip() if isinstance(pack, str) and pack.strip() else None
        kind_q = kind.casefold().strip() if isinstance(kind, str) and kind.strip() else None
        if kind_q is not None and kind_q not in KINDS:
            raise ValueError(f"kind must be one of: {', '.join(KINDS)}")
        wanted_key = loopcloud.parse_key(key) if key else None
        if key and wanted_key is None:
            raise ValueError("key: a name such as F minor, Ab major or 8A")
        wanted_tags = [t.casefold().strip() for t in (tags or []) if isinstance(t, str) and t.strip()]

        matched: list[dict[str, Any]] = []
        for item in self._items:
            if local_only and not item["downloaded"]:
                continue
            if kind_q and item["kind"] != kind_q:
                continue
            if genre_q and genre_q not in (item["genre"] or "").casefold():
                continue
            if stype_q and stype_q not in (item["sample_type"] or "").casefold():
                continue
            if pack_q and pack_q not in (item["pack"] or "").casefold() and pack_q != (item["pack_uuid"] or "").casefold():
                continue
            if wanted_tags:
                item_tags = {t.casefold() for t in item["tags"]}
                if not all(any(wt in it for it in item_tags) for wt in wanted_tags):
                    continue
            if wanted_key is not None:
                if not loopcloud.key_matches(item["_parsed_key"], wanted_key, compatible_keys):
                    continue
            if bpm_val is not None:
                dist = loopcloud.bpm_distance(item["bpm"], bpm_val, allow_half_double)
                if dist is None or dist > tol_val:
                    continue
            if min_dur is not None and (item["duration_s"] is None or item["duration_s"] < min_dur):
                continue
            if max_dur is not None and (item["duration_s"] is None or item["duration_s"] > max_dur):
                continue
            if words:
                haystack = " ".join([
                    item["name"],
                    item["pack"] or "",
                    item["genre"] or "",
                    item["sample_type"] or "",
                    item["provider_name"] or "",
                    *item["tags"],
                ]).casefold()
                if not all(w in haystack for w in words):
                    continue
            matched.append(item)

        if bpm_val is not None:
            matched.sort(key=lambda it: (loopcloud.bpm_distance(it["bpm"], bpm_val, allow_half_double), it["name"].casefold()))
        else:
            matched.sort(key=lambda it: (not it["downloaded"], it["name"].casefold()))

        return {
            "source": "splice",
            "total": len(matched),
            "returned": min(len(matched), cap),
            "items": [self._public(it) for it in matched[:cap]],
            "note": SOUND_NOTE,
        }

    def details(self, sample_id: str) -> dict[str, Any] | None:
        self.ensure_loaded()
        item = self._by_id.get(sample_id)
        return self._public(item) if item is not None else None

    def resolve_file(self, sample_id: str) -> Path | None:
        """Return the real file path inside an allowed Splice root, or None if unavailable."""
        self.ensure_loaded()
        path = self._paths.get(sample_id)
        if path is None:
            return None
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if not resolved.is_file():
            return None
        if not any(resolved.is_relative_to(root) for root in self.roots):
            return None
        return resolved

    def stats(self) -> dict[str, Any]:
        self.ensure_loaded()
        by_kind = Counter(item["kind"] for item in self._items)
        downloaded = sum(1 for item in self._items if item["downloaded"])
        return {
            "source": "splice",
            "database_present": self.database.is_file(),
            "total_items": len(self._items),
            "downloaded": downloaded,
            "not_downloaded": len(self._items) - downloaded,
            "by_kind": dict(by_kind),
            "pack_count": len(self._packs),
            "note": SOUND_NOTE,
        }


_default: SpliceCatalogue | None = None
_default_lock = threading.Lock()


def default_catalogue() -> SpliceCatalogue:
    global _default
    config = default_config()
    if config["database"] is None:
        raise FileNotFoundError("no Splice library on this computer")
    with _default_lock:
        if _default is None or _default.database != config["database"] or _default.roots != config["roots"]:
            _default = SpliceCatalogue(config["database"], config["roots"])
        return _default
