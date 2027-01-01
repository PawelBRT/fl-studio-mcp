"""Read-only access to the local Loopcloud catalogue.

Part of Selekta MCP Studio FL Community.

Guarantees:
  * never writes to Loopcloud data (SQLite is opened read-only, or a private
    temporary copy is used when a read-only open is not possible);
  * never uses the network;
  * only returns file paths that exist inside the configured audio roots.

Improvements over the probe:
  * exact file paths rebuilt from the catalogue folder tree
    (C:/Loopcloud/<pack> (<pack-id>)/<sub folders>/<file>), with filename
    matching kept only as a fallback;
  * tag hierarchy resolved (e.g. "Deep House" -> "House" -> "Genres"), so a
    filter on "Techno" also finds "Hard Techno", "Melodic Techno", ...;
  * snapshot cached and refreshed only when local.db / WAL changes;
  * structured result fields (genres, key, instruments, content type, pack).
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import threading
import uuid
from contextlib import contextmanager
from contextlib import closing
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

from .. import redact

AUDIO_EXTENSIONS = {".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg", ".m4a"}
MIDI_EXTENSIONS = {".mid", ".midi"}
PRESET_EXTENSIONS = {".fxp", ".fxb", ".fst", ".serumpreset", ".vital", ".adv", ".nmsv", ".h2p", ".vstpreset", ".aupreset"}
KINDS = ("audio", "midi", "preset")
MAX_LIMIT = 50
REFRESH_CHECK_SECONDS = 30
FILE_INDEX_TTL_SECONDS = 120
SNAPSHOT_TIMEOUT_SECONDS = 8.0


class SnapshotAborted(TimeoutError):
    """A snapshot exhausted its budget or was explicitly cancelled."""

# audio_attributes columns exposed in results (Loopcloud's own analysis)
ANALYSIS_FIELDS = {
    "fileDuration": "duration_s",
    "averageRMS": "rms",
    "peakLevel": "peak",
    "stereoWidth": "stereo_width",
    "bassProportion": "bass",
    "trebleProportion": "treble",
    "transientStrength": "transients",
    "thumpStrength": "thump",
    "spectralCentroid": "brightness",
    "swing": "swing",
    "rhythmicDensity": "rhythmic_density",
}
SORT_FIELDS = {"bpm_distance", "name"} | set(ANALYSIS_FIELDS.values())

# Features used by find_similar (Loopcloud's own analysis); brightness is compared on a log scale.
SIMILARITY_FEATURES = ("bass", "treble", "brightness", "transients", "thump", "rms",
                       "stereo_width", "swing", "rhythmic_density")

# Items outside these formats (e.g. Serum presets) carry no audio analysis worth comparing

NOTE_INDEX = {"C": 0, "C#": 1, "DB": 1, "D": 2, "D#": 3, "EB": 3, "E": 4, "F": 5, "F#": 6, "GB": 6,
              "G": 7, "G#": 8, "AB": 8, "A": 9, "A#": 10, "BB": 10, "B": 11}
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# Camelot wheel: pitch class -> number, for minor (A) and major (B)
CAMELOT_MINOR = {8: 1, 3: 2, 10: 3, 5: 4, 0: 5, 7: 6, 2: 7, 9: 8, 4: 9, 11: 10, 6: 11, 1: 12}
CAMELOT_MAJOR = {11: 1, 6: 2, 1: 3, 8: 4, 3: 5, 10: 6, 5: 7, 0: 8, 7: 9, 2: 10, 9: 11, 4: 12}


def parse_key(text):
    """'F minor', 'Fm', 'F#min', 'Ab major', 'C', '8A' -> (pitch_class, mode) with mode 'minor'/'major'/None."""
    if not text:
        return None
    t = text.strip().replace("\u266f", "#").replace("\u266d", "b")
    import re as _re
    m = _re.fullmatch(r"(\d{1,2})\s*([ABab])", t)
    if m:
        num, letter = int(m.group(1)), m.group(2).upper()
        table = CAMELOT_MINOR if letter == "A" else CAMELOT_MAJOR
        for pc, n in table.items():
            if n == num:
                return pc, ("minor" if letter == "A" else "major")
        return None
    m = _re.fullmatch(r"([A-Ga-g])([#b]?)\s*(m|min|minor|moll|maj|major|dur)?", t, flags=_re.IGNORECASE)
    if not m:
        return None
    name = (m.group(1) + m.group(2)).upper()
    if name not in NOTE_INDEX:
        return None
    suffix = (m.group(3) or "").lower()
    mode = "minor" if suffix in ("m", "min", "minor", "moll") else "major" if suffix in ("maj", "major", "dur") else None
    return NOTE_INDEX[name], mode


def camelot(pc, mode):
    if mode == "minor":
        return f"{CAMELOT_MINOR[pc]}A"
    if mode == "major":
        return f"{CAMELOT_MAJOR[pc]}B"
    return None


def compatible_keys(pc, mode):
    """Harmonically compatible (pc, mode) set: same key, +-1 on the wheel, relative major/minor."""
    if mode is None:
        return {(pc, None), ((pc + 3) % 12, None), ((pc - 3) % 12, None)}
    out = {(pc, mode)}
    table = CAMELOT_MINOR if mode == "minor" else CAMELOT_MAJOR
    num = table[pc]
    for n in ((num % 12) + 1, ((num - 2) % 12) + 1):
        out |= {(p, mode) for p, k in table.items() if k == n}
    rel = (pc + 3) % 12 if mode == "minor" else (pc - 3) % 12
    out.add((rel, "major" if mode == "minor" else "minor"))
    return out


def key_matches(item_key, wanted, compatible):
    """item_key/wanted are (pc, mode|None). Unknown item mode matches on pitch class only."""
    if item_key is None:
        return False
    targets = compatible_keys(*wanted) if compatible else {wanted}
    ipc, imode = item_key
    for tpc, tmode in targets:
        if ipc == tpc and (imode is None or tmode is None or imode == tmode):
            return True
    return False


def bpm_distance(item_bpm, target, allow_half_double):
    if item_bpm is None or target is None:
        return None
    candidates = [item_bpm] + ([item_bpm * 2, item_bpm / 2] if allow_half_double else [])
    return min(abs(c - target) for c in candidates)


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name, "").strip()
    return Path(value) if value else None


def default_config() -> dict:
    """Resolve paths from environment variables, falling back to Windows defaults."""
    appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    db = _env_path("LOOPCLOUD_MCP_DB")
    if db is None:
        found = sorted((appdata / "Loopcloud").glob("*/local.db"))
        if len(found) != 1:
            raise RuntimeError(
                "Cannot pick a Loopcloud catalogue automatically "
                f"({len(found)} found). Set LOOPCLOUD_MCP_DB to the local.db path."
            )
        db = found[0]
    library = _env_path("LOOPCLOUD_MCP_LIBRARY") or _library_from_options(appdata) or Path("C:/Loopcloud")
    roots = [library, Path.home() / "Music" / "Loopcloud Exports"]
    extra = os.environ.get("LOOPCLOUD_MCP_EXTRA_ROOTS", "")
    roots += [Path(p) for p in extra.split(";") if p.strip()]
    return {"database": db, "tags_file": db.with_name("tags.cache"), "library": library, "roots": roots}


def catalogue_present() -> bool:
    """True when the configured catalogue database exists. Looks at the path only; reads no rows."""
    try:
        return Path(default_config()["database"]).is_file()
    except (RuntimeError, OSError):
        return False


def _library_from_options(appdata: Path) -> Path | None:
    """Read libraryLocation from Loopcloud's app_options.xml (read-only)."""
    try:
        root = ET.parse(appdata / "Loopcloud" / "app_options.xml").getroot()
        value = root.attrib.get("libraryLocation", "").strip()
        return Path(value) if value else None
    except (OSError, ET.ParseError):
        return None


def file_kind(name: str) -> str:
    """audio, midi, preset or other, from the file extension alone."""
    suffix = Path(name).suffix.lower()
    for kind, known in (("audio", AUDIO_EXTENSIONS), ("midi", MIDI_EXTENSIONS), ("preset", PRESET_EXTENSIONS)):
        if suffix in known:
            return kind
    return "other"


def _xml_values(text) -> list[str]:
    """The values of Loopcloud's little XML lists; an empty or broken one gives []."""
    try:
        return [el.text.strip() for el in ET.fromstring(text or "") if el.text and el.text.strip()]
    except ET.ParseError:
        return []


@contextmanager
def private_temp_dir(prefix: str = "fl_studio_lc_"):
    """Temporary folder created with plain mkdir (inherited permissions).

    tempfile.mkdtemp/TemporaryDirectory use mode 0o700, which Python 3.13 on Windows turns into a
    restrictive ACL that sandboxed processes (restricted tokens) cannot enter. Tries %TEMP%, then a
    ``state/tmp`` in the workspace."""
    made = None
    for parent in (Path(tempfile.gettempdir()), Path(__file__).resolve().parents[2] / "state" / "tmp"):
        cand = parent / f"{prefix}{uuid.uuid4().hex[:10]}"
        try:
            cand.mkdir(parents=True)
            (cand / ".probe").write_bytes(b"")
            (cand / ".probe").unlink()
            made = cand
            break
        except OSError:
            continue
    if made is None:
        raise RuntimeError("No writable temporary folder (tried %TEMP% and the server folder).")
    try:
        yield made
    finally:
        shutil.rmtree(made, ignore_errors=True)


def _snapshot(db_path: Path, *, timeout_seconds=SNAPSHOT_TIMEOUT_SECONDS,
              cancel_event=None) -> sqlite3.Connection:
    """Consistent in-memory copy of the catalogue. The source is never modified.

    1. SQLite online backup from a read-only connection (one consistent point in time), retried.
    2. Only if that is impossible: private copy of db + WAL, accepted only when both files were
       unchanged (size and mtime) before and after copying; otherwise retried, then refused.
    """
    import math
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError('snapshot timeout must be a positive finite number')
    deadline = time.monotonic() + timeout_seconds

    def check(*_):
        if cancel_event is not None and cancel_event.is_set():
            raise SnapshotAborted('Loopcloud snapshot cancelled; vendor database was not modified.')
        if time.monotonic() >= deadline:
            raise SnapshotAborted('Loopcloud snapshot deadline exceeded; vendor database was not modified.')

    def pause(seconds):
        check()
        duration = min(seconds, max(0, deadline-time.monotonic()))
        if cancel_event is not None:
            cancel_event.wait(duration)
        else:
            time.sleep(duration)
        check()

    def backup(source):
        check()
        memory = sqlite3.connect(':memory:', check_same_thread=False)
        try:
            source.backup(memory, pages=128, progress=check, sleep=.05)
            check()
            return memory
        except BaseException:
            memory.close()
            raise

    def copy_file(source, destination):
        # Avoid one unbounded shutil.copy2 call on a growing catalogue/WAL.
        check()
        with source.open('rb') as src, destination.open('xb') as dst:
            while True:
                check()
                block = src.read(1024*1024)
                if not block:
                    break
                dst.write(block)
        check()

    last_error = None
    for attempt in range(3):
        check()
        try:
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True,
                                        timeout=min(.1, max(0, deadline-time.monotonic())))) as src:
                return backup(src)
        except sqlite3.Error as exc:
            last_error = exc
            pause(0.3 * (attempt + 1))

    def stamp():
        out = []
        for suffix in ("", "-wal"):
            try:
                st = Path(str(db_path) + suffix).stat()
                out.append((st.st_size, st.st_mtime_ns))
            except OSError:
                out.append(None)
        return out

    for attempt in range(3):
        check()
        with private_temp_dir() as tmp:
            before = stamp()
            for suffix in ("", "-wal"):
                source = Path(str(db_path) + suffix)
                if source.exists():
                    copy_file(source, Path(tmp) / (db_path.name + suffix))
            if stamp() != before:  # Loopcloud wrote while we copied: not a consistent point in time
                pause(0.5 * (attempt + 1))
                continue
            try:
                with closing(sqlite3.connect(str(Path(tmp) / db_path.name),
                                            timeout=min(.1, max(0, deadline-time.monotonic())))) as src:
                    return backup(src)
            except sqlite3.Error as exc:
                last_error = exc
                pause(.3 * (attempt+1))
    raise RuntimeError(
        "Could not take a consistent snapshot of the Loopcloud catalogue (Loopcloud is writing to it"
        f"{'; ' + str(last_error) if last_error else ''}). Try again in a moment or close Loopcloud."
    )


def _hex(value) -> str:
    return bytes(value).hex() if value else ""


class Catalogue:
    def __init__(self, database: Path, tags_file: Path, library: Path, roots: list[Path]):
        self.database = Path(database)
        self.tags_file = Path(tags_file)
        self.library = Path(library)
        self.products = self.database.parent.parent / "pid.db"   # Loopcloud's list of all packs
        self.roots = [Path(r) for r in roots]
        self._lock = threading.Lock()
        self._loaded_signature = None
        self._last_check = 0.0
        self._file_index_time = None  # None = never scanned (monotonic() can be < TTL right after boot)
        self._files_by_name: dict[str, list[str]] = {}
        self._pack_folders: dict[str, str] = {}
        self.items: list[dict] = []
        self.by_id: dict[int, dict] = {}
        self.loaded_at = None

    # ---------------------------------------------------------------- loading
    def _signature(self):
        sig = []
        for suffix in ("", "-wal"):
            p = Path(str(self.database) + suffix)
            try:
                st = p.stat()
                sig.append((st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append(None)
        return tuple(sig)

    def ensure_loaded(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self.items and now - self._last_check < REFRESH_CHECK_SECONDS:
                return
            signature = self._signature()
            if self.items and signature == self._loaded_signature:
                self._last_check = now
                return
            self._load()
            self._loaded_signature = signature
            self._last_check = time.monotonic()

    def _load(self) -> None:
        tag_name, tag_parent = {}, {}
        for el in ET.parse(self.tags_file).getroot().iter("LcTag"):
            uid = el.attrib.get("uuid", "").replace("-", "").lower()
            tag_name[uid] = el.attrib.get("name", "")
            tag_parent[uid] = el.attrib.get("parentId", "").replace("-", "").lower()

        def ancestry(uid):
            chain, seen = [], set()
            while uid and uid in tag_name and uid not in seen:
                seen.add(uid)
                chain.append(tag_name[uid])
                uid = tag_parent.get(uid, "")
            if chain and chain[-1] == "System Tags":  # Loopcloud's invisible root
                chain.pop()
            return chain  # [tag, parent, ..., top category]

        db = _snapshot(self.database)
        try:
            tag_chain = {tid: ancestry(_hex(u)) for tid, u in db.execute("SELECT tagId, taguuid FROM TagIdMap")}
            item_tags = defaultdict(list)
            for tid, rid in db.execute("SELECT tagId, itemrowId FROM AssignedTags"):
                if tag_chain.get(tid):
                    item_tags[rid].append(tag_chain[tid])
            attr_names = dict(db.execute("SELECT attributeId, attributeName FROM AttributeIdMap"))
            file_size = {}
            owned = set()
            for rid, aid, value in db.execute("SELECT itemrowId, attributeId, value FROM AssignedAttributes"):
                if attr_names.get(aid) == "file_size":
                    file_size[rid] = value
                elif attr_names.get(aid) == "product_id":
                    owned.add(str(value))
            cols = ", ".join(f"a.{c}" for c in ANALYSIS_FIELDS)
            rows = db.execute(
                f"SELECT c.rowid, c.name, c.bpm, c.parentuuid, c.itemuuid, c.isDirectory, {cols} "
                "FROM CLOUDITEMS c LEFT JOIN audio_attributes a ON a.item_row_id = c.rowid"
            ).fetchall()
        finally:
            db.close()

        dirs = {}
        for r in rows:
            if r[5]:
                dirs[_hex(r[4])] = (r[1], _hex(r[3]))

        def folder_chain(parent_hex):
            chain, seen = [], set()
            while parent_hex and parent_hex in dirs and parent_hex not in seen:
                seen.add(parent_hex)
                name, grand = dirs[parent_hex]
                if not grand:  # catalogue ROOT
                    break
                chain.append((name, parent_hex))
                parent_hex = grand
            return list(reversed(chain))  # [(pack, id), (sub, id), ...]

        items = []
        for r in rows:
            if r[5]:
                continue
            chains = item_tags.get(r[0], [])
            tags = sorted({c[0] for c in chains})
            expanded = {n.casefold() for c in chains for n in c}
            by_category = defaultdict(set)
            for c in chains:
                by_category[c[-1]].add(c[0])
            folders = folder_chain(_hex(r[3]))
            item = {
                "id": r[0],
                "name": r[1],
                "kind": file_kind(r[1]),
                "bpm": r[2] if r[2] and r[2] > 0 else None,
                "tags": tags,
                "genres": sorted(_sub(chains, "Genres")),
                "key": sorted(by_category.get("Key", set())),
                "_keypc": _item_key(by_category.get("Key", set())),
                "instruments": sorted(_sub(chains, "Instruments")),
                "content_type": sorted(by_category.get("Content Types", set())),
                "pack": folders[0][0] if folders else None,
                "_folders": folders,
                "_expanded": expanded,
                "_chains": chains,
                "_size": file_size.get(r[0]),
            }
            for i, col in enumerate(ANALYSIS_FIELDS.values()):
                value = r[6 + i]
                item[col] = round(value, 4) if isinstance(value, float) else value
            kp = item["_keypc"]
            item["key_name"] = (NOTE_NAMES[kp[0]] + (" " + kp[1] if kp[1] else "")) if kp else None
            item["camelot"] = camelot(*kp) if kp and kp[1] else None
            items.append(item)
        self._feature_stats = _feature_stats(items)
        self._owned = owned
        self.items = items
        self.by_id = {i["id"]: i for i in items}
        self.loaded_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self._file_index_time = None  # force rescan with new catalogue

    # ------------------------------------------------------------ local files
    def _refresh_files(self) -> None:
        if self._file_index_time is not None and time.monotonic() - self._file_index_time < FILE_INDEX_TTL_SECONDS:
            return
        by_name = defaultdict(list)
        for root in self.roots:
            if not root.is_dir():
                continue
            for dirpath, _dirs, files in os.walk(root):
                for f in files:
                    if file_kind(f) != "other":
                        by_name[f.casefold()].append(str(Path(dirpath) / f))
        packs = {}
        if self.library.is_dir():
            for entry in os.scandir(self.library):
                if entry.is_dir() and entry.name.endswith(")") and "(" in entry.name:
                    packs[entry.name.rsplit("(", 1)[1][:-1].lower()] = entry.name
        self._files_by_name, self._pack_folders = by_name, packs
        self._file_index_time = time.monotonic()

    def locate(self, item: dict) -> dict:
        """Exact catalogue path first; filename match only as a fallback."""
        folders = item["_folders"]
        if folders:
            pack_name, pack_id = folders[0]
            folder = self._pack_folders.get(pack_id[-12:])  # folder suffix = last 12 hex of pack id
            if folder:
                path = self.library.joinpath(folder, *[n for n, _ in folders[1:]], item["name"])
                if path.is_file():
                    return {"local_path": str(path), "path_match": "catalogue_path",
                            "size_matches_catalogue": _size_ok(str(path), item["_size"]),
                            "other_copies": self._others(item, path)}
        candidates = self._files_by_name.get(item["name"].casefold(), [])
        if item["_size"]:
            sized = [c for c in candidates if _size(c) == item["_size"]]
            if sized:
                return {"local_path": sized[0], "path_match": "filename_and_size", "size_matches_catalogue": True,
                        "other_copies": self._others(item, Path(sized[0]))}
        if candidates:
            return {"local_path": candidates[0], "path_match": "filename_only",
                    "size_matches_catalogue": _size_ok(candidates[0], item["_size"]),
                    "other_copies": self._others(item, Path(candidates[0]))}
        return {"local_path": None, "path_match": "not_downloaded", "size_matches_catalogue": None, "other_copies": []}

    def _others(self, item, path):
        """Other local copies; each flagged when its size differs from the catalogue (edited export)."""
        out = []
        for c in self._files_by_name.get(item["name"].casefold(), []):
            if Path(c) != path:
                out.append({"path": c, "size_matches_catalogue": _size_ok(c, item["_size"])})
        return out

    # ------------------------------------------------------------------- API
    def search(self, query="", tags=(), genre=None, key=None, instrument=None,
               content_type=None, bpm=None, bpm_tolerance=3.0, local_only=True,
               sort_by="bpm_distance", limit=10, compatible_keys=False, allow_half_double=False,
               min_duration_s=None, max_duration_s=None, kind=None) -> dict:
        self.ensure_loaded()
        self._refresh_files()
        limit = max(1, min(int(limit), MAX_LIMIT))
        if sort_by not in SORT_FIELDS:
            raise ValueError(f"sort_by must be one of {sorted(SORT_FIELDS)}")
        wanted = [t for t in list(tags or []) + [genre, instrument, content_type] if t]
        wanted_cf = [t.casefold() for t in wanted]
        wanted_key = parse_key(key) if key else None
        key_cf = key.casefold() if key and wanted_key is None else None  # fallback: raw tag match
        q = (query or "").casefold()
        matches = []
        for item in self.items:
            if q and q not in item["name"].casefold():
                continue
            if kind and item["kind"] != kind:
                continue
            if any(t not in item["_expanded"] for t in wanted_cf):
                continue
            if wanted_key and not key_matches(item["_keypc"], wanted_key, compatible_keys):
                continue
            if key_cf and key_cf not in {k.casefold() for k in item["key"]}:
                continue
            if bpm is not None:
                d = bpm_distance(item["bpm"], bpm, allow_half_double)
                if d is None or d > bpm_tolerance:
                    continue
            dur = item["duration_s"] or None   # 0 = no analysis stored, not a zero-length file
            if min_duration_s is not None and (dur is None or dur < min_duration_s):
                continue
            if max_duration_s is not None and (dur is None or dur > max_duration_s):
                continue
            matches.append(item)
        located = []
        for item in matches:
            loc = self.locate(item)
            if local_only and not loc["local_path"]:
                continue
            located.append((item, loc))
        if sort_by == "bpm_distance":
            located.sort(key=lambda p: (bpm_distance(p[0]["bpm"], bpm, allow_half_double) or 0 if bpm is not None else 0,
                                        p[0]["name"]))
        elif sort_by == "name":
            located.sort(key=lambda p: p[0]["name"].casefold())
        else:
            located.sort(key=lambda p: (p[0][sort_by] is None, -(p[0][sort_by] or 0)))
        local_total = sum(1 for _, l in located if l["local_path"])
        returned = min(limit, len(located))
        reason = None
        if returned < limit:
            if local_only and len(matches) > len(located):
                reason = (f"local_only is true: {len(located)} of the {len(matches)} catalogue matches have a file "
                          f"under the audio roots; pass local_only=false to list the other {len(matches) - len(located)}")
            else:
                reason = f"only {len(located)} items match the filters; fewer than limit={limit} exist"
        elif len(located) > returned:
            reason = f"limit={limit} reached; {len(located) - returned} more matches exist (raise limit, max {MAX_LIMIT})"
        return {
            "catalogue_matches": len(matches),
            "matched_total": len(located),
            "returned": returned,
            "not_returned_reason": reason,
            "filters_applied": {"query": query or None, "tags": list(tags or []), "genre": genre, "key": key,
                                "instrument": instrument, "content_type": content_type, "bpm": bpm,
                                "bpm_tolerance": bpm_tolerance, "local_only": local_only, "sort_by": sort_by,
                                "limit": limit, "compatible_keys": compatible_keys,
                                "allow_half_double": allow_half_double, "min_duration_s": min_duration_s,
                                "max_duration_s": max_duration_s, "kind": kind},
            "count_basis": "catalogue_matches counts items carrying a requested tag or any CHILD tag of it (the tag "
                           "hierarchy is expanded: 'Techno' also matches 'Hard Techno'); samples tags counts only "
                           "items carrying exactly that tag, so the find count can be higher. matched_total is "
                           "catalogue_matches narrowed by local_only.",
            "local_matches": local_total,
            "key_filter": ({"parsed": NOTE_NAMES[wanted_key[0]] + (" " + wanted_key[1] if wanted_key[1] else ""),
                            "camelot": camelot(*wanted_key) if wanted_key[1] else None,
                            "compatible_keys": compatible_keys} if wanted_key else None),
            "results": [self._public(i, l) for i, l in located[:limit]],
            "note": "Loopcloud catalogue metadata and Loopcloud's own analysis; not Jamahook AI search. "
                    "Files are only listed, never modified or downloaded.",
        }

    def similar(self, sample_id: int, limit=10, same_instrument=True, match_bpm=True, bpm_tolerance=3.0,
                allow_half_double=True, local_only=True) -> dict:
        """Nearest neighbours by Loopcloud's audio analysis (a local stand-in for 'find similar sounds')."""
        self.ensure_loaded()
        self._refresh_files()
        ref = self.by_id.get(int(sample_id))
        if ref is None:
            raise ValueError(f"No catalogue item with id {sample_id}")
        ref_vec = _vector(ref, self._feature_stats)
        if ref_vec is None:
            raise ValueError("This item has no usable Loopcloud audio analysis to compare (not audio, e.g. a "
                             "synth preset, or not analysed).")
        limit = max(1, min(int(limit), MAX_LIMIT))
        ref_instr = set(ref["instruments"])
        scored = []
        for item in self.items:
            if item["id"] == ref["id"]:
                continue
            if same_instrument and ref_instr and not (ref_instr & set(item["instruments"])):
                continue
            if match_bpm and ref["bpm"]:
                d = bpm_distance(item["bpm"], ref["bpm"], allow_half_double)
                if d is None or d > bpm_tolerance:
                    continue
            vec = _vector(item, self._feature_stats)
            if vec is None:
                continue
            dist = sum((a - b) ** 2 for a, b in zip(ref_vec, vec)) ** 0.5
            scored.append((dist, item))
        scored.sort(key=lambda p: p[0])
        results = []
        for dist, item in scored:
            loc = self.locate(item)
            if local_only and not loc["local_path"]:
                continue
            out = self._public(item, loc)
            out["distance"] = round(dist, 4)
            results.append(out)
            if len(results) >= limit:
                break
        return {"reference": self._public(ref, self.locate(ref)), "candidates_compared": len(scored),
                "returned": len(results), "results": results,
                "note": "Distance over Loopcloud's analysis features " + ", ".join(SIMILARITY_FEATURES) +
                        " (z-scored). Lower = more similar. Not Jamahook AI."}

    def details(self, sample_id: int) -> dict:
        self.ensure_loaded()
        self._refresh_files()
        item = self.by_id.get(int(sample_id))
        if item is None:
            raise ValueError(f"No catalogue item with id {sample_id}")
        out = self._public(item, self.locate(item))
        out["catalogue_folder"] = "/".join(n for n, _ in item["_folders"])
        out["file_size_bytes"] = item["_size"]
        return out

    def tag_values(self, category=None) -> dict:
        self.ensure_loaded()
        if category:
            cat = category.casefold()
            # count leaf tags whose ancestry contains the category
            counts = Counter()
            for item in self.items:
                for t in {c[0] for c in item["_chains"] if cat in (n.casefold() for n in c[1:])}:
                    counts[t] += 1
            return {"category": category, "values": counts.most_common(200),
                    "count_basis": "[tag, items carrying exactly that tag]; child tags are not added, while "
                                   "samples find expands the hierarchy and can therefore count more"}
        cats = Counter()
        for item in self.items:
            for top in {c[-1] for c in item["_chains"]}:
                cats[top] += 1
        return {"categories_with_item_counts": dict(cats),
                "hint": "Call again with category='Key', 'Genres', 'Techno', 'Drum', 'Content Types', ... to list values."}

    def packs(self, query="", genre=None, content_type=None, in_library=None, limit=10) -> dict:
        """Loopcloud's own list of packs, stored on this computer: what exists, not what is bought."""
        self.ensure_loaded()
        if not self.products.is_file():
            raise RuntimeError("Loopcloud's list of packs (pid.db) is not on this computer; open Loopcloud once")
        limit = max(1, min(int(limit), MAX_LIMIT))
        with closing(sqlite3.connect(f"{self.products.resolve().as_uri()}?mode=ro", uri=True, timeout=3)) as db:
            rows = db.execute("SELECT id, title, labelname, maingenre, genres, contentTypes, enabled, releasedAt "
                              "FROM PRODUCTS").fetchall()
        q, hits = (query or "").casefold(), []
        for pid, title, label, main, genres, contents, enabled, released in rows:
            owned = str(pid) in self._owned
            if not enabled and not owned:       # withdrawn from the shop
                continue
            genres = sorted({g for g in [main, *_xml_values(genres)] if g})
            contents = _xml_values(contents)
            if q and q not in f"{title} {label}".casefold():
                continue
            if genre and not any(genre.casefold() in g.casefold() for g in genres):
                continue
            if content_type and not any(content_type.casefold() in c.casefold() for c in contents):   # also 'Synth Presets +'
                continue
            if in_library is not None and owned != in_library:
                continue
            hits.append({"id": pid, "title": title, "label": label, "genres": genres, "content_types": contents,
                         "in_library": owned, "released": (released or "")[:10]})
        hits.sort(key=lambda h: h["released"], reverse=True)
        return {"matched_total": len(hits), "returned": min(limit, len(hits)), "results": hits[:limit],
                "note": "newest first; in_library = at least one file of the pack is in this account's catalogue. "
                        "Getting files is up to the user, in Loopcloud: nothing is bought or downloaded here."}

    def stats(self) -> dict:
        self.ensure_loaded()
        self._refresh_files()
        local = sum(1 for i in self.items if self.locate(i)["local_path"])
        return {
            "catalogue_files": len(self.items),
            "with_bpm": sum(1 for i in self.items if i["bpm"]),
            "with_analysis": sum(1 for i in self.items if i["duration_s"]),
            "available_locally": local,
            "by_kind": {k: {"catalogue": sum(1 for i in self.items if i["kind"] == k),
                            "available_locally": sum(1 for i in self.items if i["kind"] == k and self.locate(i)["local_path"])}
                        for k in (*KINDS, "other")},
            "audio_files_in_roots": sum(len(v) for n, v in self._files_by_name.items() if file_kind(n) == "audio"),
            "roots": [redact.paths(str(r)) for r in self.roots],
            "catalogue_snapshot": self.loaded_at,
        }

    @staticmethod
    def _public(item: dict, loc: dict) -> dict:
        out = {k: v for k, v in item.items() if not k.startswith("_")}
        out.update(loc)
        return out


def _sub(chains, top):
    """Leaf tags whose top-level category is `top` (e.g. 'Deep House' under Genres)."""
    return {c[0] for c in chains if c[-1] == top}


def _size(path: str):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def _size_ok(path, expected):
    if not expected:
        return None
    return _size(path) == expected


def _item_key(key_tags):
    """Loopcloud stores the tonic ('F', 'D#') and mode ('Minor'/'Major') as separate Key tags."""
    tonic, mode = None, None
    for t in key_tags:
        up = t.strip().upper()
        if up in ("MINOR", "MAJOR"):
            mode = up.lower()
        elif up in NOTE_INDEX:
            tonic = NOTE_INDEX[up]
    return (tonic, mode) if tonic is not None else None


def _feature_value(item, name):
    import math
    v = item.get(name)
    if v is None:
        return None
    if name == "brightness":
        return math.log10(max(float(v), 1.0))
    return float(v)


def has_analysis(item) -> bool:
    """True for audio items with a real Loopcloud analysis.

    Excluded: non-audio files (presets etc.), items missing any feature, and items whose features are ALL
    zero (no analysis stored). A single zero feature (e.g. swing = 0) is a valid value and is kept."""
    ext = os.path.splitext(str(item.get("name") or ""))[1].lower()
    if ext and ext not in AUDIO_EXTENSIONS:
        return False
    raw = [item.get(f) for f in SIMILARITY_FEATURES]
    if any(v is None for v in raw):
        return False
    try:
        return any(float(v) != 0.0 for v in raw)
    except (TypeError, ValueError):
        return False


def _feature_stats(items):
    stats = {}
    items = [i for i in items if has_analysis(i)]   # unanalysed items must not skew the normalisation
    for f in SIMILARITY_FEATURES:
        vals = [x for x in (_feature_value(i, f) for i in items) if x is not None]
        if len(vals) < 2:
            stats[f] = (0.0, 1.0)
            continue
        mean = sum(vals) / len(vals)
        sd = (sum((x - mean) ** 2 for x in vals) / (len(vals) - 1)) ** 0.5 or 1.0
        stats[f] = (mean, sd)
    return stats


def _vector(item, stats):
    if not has_analysis(item):
        return None
    vec = []
    for f in SIMILARITY_FEATURES:
        v = _feature_value(item, f)
        if v is None:
            return None
        mean, sd = stats[f]
        vec.append((v - mean) / sd)
    return vec
