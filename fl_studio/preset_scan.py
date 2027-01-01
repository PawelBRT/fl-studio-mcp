"""Read-only scanner for FL Studio .fst plugin and preset files (FL native, VST2, VST3)."""
from __future__ import annotations

import hashlib
import os
import struct
from pathlib import Path
from typing import Any, Mapping

from . import loopcloud_sounds, serum_edit, serum_presets
from .bridge import install as bridge_install
from .flp.format import FlpError, Project
from .sample_paths import factory_root

EXTRA_PRESET_ROOTS_ENV = "FL_EXTRA_PRESET_ROOTS"
DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 200
SOUND_NOTE = "Preset and plugin names do not prove how a preset sounds; audition to evaluate sound."

_META_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


class PresetScanError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def _is_broad_root(path: Path) -> bool:
    """Reject drive roots, the user's home directory and folders above it so scans never expose arbitrary files."""
    try:
        resolved = path.resolve()
    except OSError:
        return True
    if resolved == resolved.parent:
        return True
    try:
        if Path.home().resolve().is_relative_to(resolved):      # the home folder or one above it
            return True
    except (OSError, RuntimeError):
        pass
    return False


def preset_roots(*, factory: Path | None = None, user_data: Path | None = None,
                 environ: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Return existing preset roots as ``[{source, path}]`` without touching disk contents."""
    env = os.environ if environ is None else environ
    fac = Path(factory) if factory is not None else factory_root()
    ud = Path(user_data) if user_data is not None else bridge_install.user_data_dir(environ=env)
    candidates: list[tuple[str, Path]] = [
        ("user_database", ud / "Presets" / "Plugin database"),
        ("user_presets", ud / "Presets" / "Plugin presets"),
        ("factory_presets", fac / "Data" / "Patches" / "Plugin presets"),
        ("factory_database", fac / "Data" / "Patches" / "Plugin database"),
    ]
    extra_idx = 0
    for raw in env.get(EXTRA_PRESET_ROOTS_ENV, "").split(os.pathsep):
        cleaned = raw.strip()
        if not cleaned:
            continue
        extra_path = Path(cleaned)
        if _is_broad_root(extra_path):
            continue
        extra_idx += 1
        candidates.append((f"extra_{extra_idx}", extra_path))
    roots: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for source, path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved.is_dir() and resolved not in seen:
            seen.add(resolved)
            roots.append({"source": source, "path": resolved})
    return roots


def _decode_name(raw: bytes) -> str:
    if len(raw) >= 4 and raw[1] == 0 and raw[-2:] == b"\x00\x00":
        return raw.decode("utf-16-le", errors="replace").rstrip("\x00").strip()
    return raw.rstrip(b"\x00").decode("latin-1", errors="replace").strip()


def _parse_wrapper_tlv(blob: bytes) -> dict[int, bytes]:
    records: dict[int, bytes] = {}
    if len(blob) < 4:
        return records
    pos = 4  # u32 wrapper state version
    while pos + 12 <= len(blob):
        kind, length = struct.unpack_from("<IQ", blob, pos)
        pos += 12
        if pos + length > len(blob):
            break
        records[kind] = blob[pos:pos + length]
        pos += length
    return records


def _text_record(raw: bytes | None) -> str | None:
    if not raw:
        return None
    text = raw.rstrip(b"\x00").decode("utf-8", errors="replace").strip()
    return text or None


def parse_fst_metadata(path: Path) -> dict[str, Any]:
    """Read plugin identity and format metadata from one ``.fst`` file (cached by stat).

    Never returns raw local filesystem paths from wrapper record 55.
    """
    stat = path.stat()
    cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _META_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)
    data = path.read_bytes()
    meta: dict[str, Any] = {
        "plugin": None,
        "vendor": None,
        "format": "unknown",
        "has_plugin_state": False,
        "wrapper_bytes": 0,
        "state_bytes": 0,
    }
    try:
        project = Project.parse(data)
    except (FlpError, ValueError, struct.error, IndexError):
        _META_CACHE[cache_key] = meta
        return dict(meta)
    events = dict(project.events)
    raw_201 = events.get(201)
    raw_212 = events.get(212)
    raw_213 = events.get(213)
    meta["wrapper_bytes"] = len(raw_212) if raw_212 else 0
    meta["state_bytes"] = len(raw_213) if raw_213 else 0
    meta["has_plugin_state"] = raw_212 is not None and raw_213 is not None
    host = _decode_name(raw_201) if raw_201 else ""
    if host.lower() == "fruity wrapper" and raw_213:
        tlv = _parse_wrapper_tlv(raw_213)
        plugin_name = _text_record(tlv.get(54))
        vendor = _text_record(tlv.get(56))
        binary_hint = (_text_record(tlv.get(55)) or "").lower()
        if 52 in tlv or binary_hint.endswith(".vst3"):
            fmt = "vst3"
        elif 51 in tlv or binary_hint.endswith(".dll") or binary_hint.endswith(".vst"):
            fmt = "vst2"
        else:
            fmt = "wrapper"
        meta["plugin"] = plugin_name or path.stem
        meta["vendor"] = vendor
        meta["format"] = fmt
    elif host:
        meta["plugin"] = host
        meta["format"] = "fl_native"
    _META_CACHE[cache_key] = meta
    return dict(meta)


def _kind_from_rel(rel_parts: tuple[str, ...]) -> str:
    lower = [p.lower() for p in rel_parts]
    if "generators" in lower:
        return "generator"
    if "effects" in lower:
        return "effect"
    return "unknown"


def _folder_hints(source: str, rel_parts: tuple[str, ...]) -> tuple[str | None, str | None]:
    """Fast folder-level (plugin_hint, format_hint) used only to narrow large preset trees."""
    lower = [p.lower() for p in rel_parts[:-1]]
    if source.endswith("_presets"):
        if len(rel_parts) >= 3 and lower[0] in ("generators", "effects"):
            return rel_parts[1], "fl_native"
    if "vst3" in lower:
        return None, "vst3"
    if "vst" in lower:
        return None, "vst2"
    if "fruity" in lower:
        return None, "fl_native"
    return None, None


def _sound_roots(only: str | None) -> list[dict[str, Any]]:
    from . import setups                                  # the effects of a mixer setup; found by id only, never in a search
    return loopcloud_sounds.roots(only=only) + serum_presets.roots(only=only) + setups.roots(only=only)


def _sound_metadata(source: str) -> dict[str, Any]:
    return serum_presets.metadata() if source == serum_presets.SOURCE else loopcloud_sounds.metadata(source)


def _active_roots(roots: list[dict[str, Any]] | None, source: str | None) -> list[dict[str, Any]]:
    pool = roots if roots is not None else preset_roots() + _sound_roots(source)
    if source is not None:
        pool = [r for r in pool if r["source"] == source]
    return pool


def collect(*, query: str | None = None, plugin: str | None = None, kind: str | None = None, fmt: str | None = None,
            source: str | None = None, roots: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(matching presets, scanned roots); ``_meta`` is None where the file was not opened yet."""
    active = _active_roots(roots, source)
    q = query.lower() if isinstance(query, str) and query.strip() else None
    p_filter = plugin.lower() if isinstance(plugin, str) and plugin.strip() else None
    k_filter = kind.lower() if isinstance(kind, str) and kind.strip() else None
    f_filter = fmt.lower() if isinstance(fmt, str) and fmt.strip() else None

    matches: list[dict[str, Any]] = []
    for root_entry in active:
        src_name = root_entry["source"]
        if "sounds" in root_entry:              # Loopcloud Play and Drum, Serum 2 / Serum 2 FX: names, not .fst files
            base_meta = _sound_metadata(src_name)
            if f_filter not in (None, base_meta["format"]):
                continue
            for name, path in root_entry["sounds"].items():
                if src_name == serum_presets.SOURCE:
                    info = serum_presets.preset_info(path)
                    item_kind = info["kind"]
                    item_meta = {**base_meta, "plugin": info["plugin"]}
                    if k_filter not in (None, item_kind):
                        continue
                    if p_filter and p_filter not in item_meta["plugin"].lower():
                        continue
                    if q and not serum_presets.matches(name, path, q):
                        continue
                else:
                    item_kind = "generator"
                    item_meta = base_meta
                    if k_filter not in (None, "generator"):
                        continue
                    if p_filter and p_filter not in item_meta["plugin"].lower():
                        continue
                    if q and q not in f"{src_name}/{name} {item_meta['plugin']}".lower():
                        continue
                matches.append({"id": f"{src_name}/{name}", "source": src_name, "kind": item_kind, "name": name.rpartition("/")[2],
                                "category": name.rpartition("/")[0], "_path": path, "_meta": item_meta})
            continue
        base: Path = root_entry["path"]
        for fst in sorted(base.rglob("*.fst")):
            if not fst.is_file():
                continue
            rel = fst.relative_to(base)
            rel_posix = rel.as_posix()
            rel_parts = rel.parts
            item_kind = _kind_from_rel(rel_parts)
            if k_filter and item_kind != k_filter:
                continue
            plugin_hint, fmt_hint = _folder_hints(src_name, rel_parts)
            stem = fst.stem
            category = "" if rel.parent.as_posix() == "." else rel.parent.as_posix()
            preset_id = f"{src_name}/{rel.with_suffix('').as_posix()}"

            # Quick reject for huge factory preset trees only when a hint clearly contradicts the filter.
            if src_name == "factory_presets" and p_filter and plugin_hint and p_filter not in plugin_hint.lower():
                if p_filter not in stem.lower():
                    continue
            if src_name == "factory_presets" and f_filter and fmt_hint and f_filter != fmt_hint:
                continue
            if src_name == "factory_presets" and q:
                haystack_fast = f"{preset_id} {stem} {category} {plugin_hint or ''}".lower()
                if q not in haystack_fast:
                    continue

            # When filtering by plugin/format/query on database/user trees (or on factory hits), parse binary metadata.
            if p_filter or f_filter or (q and src_name != "factory_presets"):
                meta = parse_fst_metadata(fst)
                resolved_plugin = meta["plugin"] or plugin_hint or ""
                resolved_fmt = meta["format"]
                if p_filter and p_filter not in resolved_plugin.lower() and p_filter not in stem.lower():
                    continue
                if f_filter and resolved_fmt != f_filter:
                    continue
                if q:
                    haystack = f"{preset_id} {stem} {category} {resolved_plugin} {resolved_fmt}".lower()
                    if q not in haystack:
                        continue
            else:
                meta = None
            matches.append({
                "id": preset_id,
                "source": src_name,
                "kind": item_kind,
                "name": stem,
                "category": category,
                "_path": fst,
                "_meta": meta,
            })
    return matches, active


def describe_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """One answer row of an entry of ``collect``, with the metadata of its file."""
    meta = entry["_meta"] if entry["_meta"] is not None else parse_fst_metadata(entry["_path"])
    return {
        "id": entry["id"],
        "source": entry["source"],
        "kind": entry["kind"],
        "format": meta["format"],
        "plugin": meta["plugin"],
        "vendor": meta["vendor"],
        "name": entry["name"],
        "category": entry["category"],
        "has_plugin_state": meta["has_plugin_state"],
        **(serum_presets.details(entry["_path"]) if entry["source"] == serum_presets.SOURCE else {}),
    }


def list_presets(*, query: str | None = None, plugin: str | None = None, kind: str | None = None,
                 fmt: str | None = None, source: str | None = None, offset: int = 0,
                 limit: int = DEFAULT_LIST_LIMIT, roots: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """List ``.fst`` files across preset roots with binary-verified metadata on every returned row."""
    if type(offset) is not int or offset < 0:
        raise PresetScanError("INVALID_ARGUMENT", "offset must be a non-negative integer")
    if type(limit) is not int or not 1 <= limit <= MAX_LIST_LIMIT:
        raise PresetScanError("INVALID_ARGUMENT", f"limit must be an integer within 1..{MAX_LIST_LIMIT}")
    matches, active = collect(query=query, plugin=plugin, kind=kind, fmt=fmt, source=source, roots=roots)
    presets = [describe_entry(entry) for entry in matches[offset:offset + limit]]
    end = offset + len(presets)
    return {
        "total": len(matches),
        "returned": len(presets),
        "offset": offset,
        "next_offset": end if end < len(matches) else None,
        "roots_scanned": [r["source"] for r in active],
        "presets": presets,
        "note": SOUND_NOTE,
    }


def locate_preset(preset_id: str, *, roots: list[dict[str, Any]] | None = None,
                  workspace_root: Path | None = None) -> tuple[Path, str, str]:
    """(file, source, path inside the source without suffix) of one ``.fst`` file, by id or workspace-relative path."""
    if not isinstance(preset_id, str) or not preset_id.strip() or "\x00" in preset_id:
        raise PresetScanError("INVALID_ARGUMENT", "id must be a non-empty string")
    raw_id = preset_id.strip().replace("\\", "/")
    if ".." in raw_id.split("/"):
        raise PresetScanError("PATH_OUTSIDE_ALLOWED_ROOTS", "preset id may not contain parent traversal")

    first, _, rest = raw_id.partition("/")
    if rest.startswith("/"):                    # "source///server/share" would leave the folder and call that server
        raise PresetScanError("PATH_OUTSIDE_ALLOWED_ROOTS", "preset id may not leave its source")
    pool = roots if roots is not None else preset_roots() + _sound_roots(first)
    target: Path | None = None
    source_name = ""
    rel_display = raw_id
    matching_root = next((r for r in pool if r["source"] == first), None)
    if matching_root is not None and rest and "sounds" in matching_root:
        name = rest if rest in matching_root["sounds"] else next(
            (n for n in matching_root["sounds"] if n.strip().casefold() == rest.casefold()), None)     # factory names may end with a space
        if name is None:
            raise PresetScanError("FILE_NOT_FOUND", f"preset not found: {preset_id}")
        return matching_root["sounds"][name], first, name
    if matching_root is not None and rest:
        base: Path = matching_root["path"]
        rel_part = rest if rest.lower().endswith(".fst") else rest + ".fst"
        cand = (base / rel_part).resolve()
        if not cand.is_relative_to(base):
            raise PresetScanError("PATH_OUTSIDE_ALLOWED_ROOTS", "preset resolves outside its preset root")
        if not cand.is_file():
            raise PresetScanError("FILE_NOT_FOUND", f"preset not found: {preset_id}")
        target = cand
        source_name = first
        rel_display = cand.relative_to(base).with_suffix("").as_posix()
    elif workspace_root is not None:
        ws = Path(workspace_root).resolve()
        cand = (ws / raw_id).resolve()
        if not cand.is_relative_to(ws):
            raise PresetScanError("PATH_OUTSIDE_ALLOWED_ROOTS", "preset resolves outside workspace and preset roots")
        if cand.suffix.lower() != ".fst":
            raise PresetScanError("INVALID_ARGUMENT", "workspace preset path must end with .fst")
        if not cand.is_file():
            raise PresetScanError("FILE_NOT_FOUND", f"preset not found: {preset_id}")
        target = cand
        source_name = "workspace"
        rel_display = cand.relative_to(ws).with_suffix("").as_posix()
    else:
        raise PresetScanError("FILE_NOT_FOUND", f"preset not found: {preset_id}")
    return target, source_name, rel_display


def preset_bytes(path: Path, source: str, *, roots: list[dict[str, Any]] | None = None) -> bytes:
    """The ``.fst`` content of a located preset. A sound of Loopcloud Play or Drum or of Serum 2 becomes one here, from FL's own entry of the plug-in."""
    if source != serum_presets.SOURCE and source not in loopcloud_sounds.SOURCES:
        return path.read_bytes()
    if source == serum_presets.SOURCE:
        info = serum_presets.preset_info(path)
        plugin = info["plugin"]
        kind = info["kind"]
        own = serum_presets.FX_OWN_NAME if kind == "effect" else serum_presets.OWN_NAME
        accepted_plugins = (plugin, own, serum_presets.OWN_NAME)
    else:
        plugin = _sound_metadata(source)["plugin"]
        kind = "generator"
        own = plugin         # the name in the plug-in itself
        accepted_plugins = (plugin, own)
    page = list_presets(query="Installed/", plugin=plugin, source="user_database", fmt="vst3", kind=kind, limit=MAX_LIST_LIMIT, roots=roots)
    matched = next((row for row in page["presets"] if row["plugin"] in accepted_plugins and row["category"].startswith("Installed/")), None)
    if matched is None:
        raise PresetScanError("PLUGIN_NOT_INSTALLED", f"FL's plugin database has no installed {plugin} (VST3); let FL find installed plug-ins first")
    entry = matched["id"]
    if source == serum_presets.SOURCE and kind == "effect":
        own = matched["plugin"] if matched["plugin"] in (serum_presets.OWN_NAME, serum_presets.FX_OWN_NAME) else serum_presets.OWN_NAME
    try:
        if source == serum_presets.SOURCE:
            return loopcloud_sounds.with_state(locate_preset(entry, roots=roots)[0].read_bytes(), own, serum_presets.state(path))
        return loopcloud_sounds.preset(locate_preset(entry, roots=roots)[0].read_bytes(), loopcloud_sounds.read_kit(path, source), source)
    except loopcloud_sounds.SoundError as exc:
        raise PresetScanError("PRESET_UNSUPPORTED", f"{path.name}: {exc}") from exc


def inspect_preset(preset_id: str, *, roots: list[dict[str, Any]] | None = None,
                   workspace_root: Path | None = None, values: bool = False) -> dict[str, Any]:
    """Inspect one ``.fst`` file by ``<source>/<relative_path>`` or workspace-relative path."""
    target, source_name, rel_display = locate_preset(preset_id, roots=roots, workspace_root=workspace_root)
    sound = source_name in loopcloud_sounds.SOURCES or source_name == serum_presets.SOURCE
    meta = _sound_metadata(source_name) if sound else parse_fst_metadata(target)
    serum_extra: dict[str, Any] = {}
    if source_name == serum_presets.SOURCE:
        info = serum_presets.preset_info(target)
        meta = {**meta, "plugin": info["plugin"]}
        item_kind = info["kind"]
        how_to_use = serum_presets.FX_HOW_TO_USE if item_kind == "effect" else serum_presets.HOW_TO_USE
        serum_extra = {**serum_presets.details(target), "product": info["product"], "how_to_use": how_to_use}
        if values:
            try:
                serum_extra["values"] = serum_edit.values(target)
            except loopcloud_sounds.SoundError as exc:
                raise PresetScanError("PRESET_UNSUPPORTED", str(exc)) from exc
    else:
        if values:
            raise PresetScanError("INVALID_ARGUMENT", "values are readable only for Serum 2 presets (source serum2)")
        item_kind = "generator" if sound else _kind_from_rel(Path(rel_display).with_suffix(".fst").parts)
    rel_path = Path(rel_display)
    category = "" if rel_path.parent.as_posix() == "." else rel_path.parent.as_posix()
    return {
        "id": f"{source_name}/{rel_display}",
        "source": source_name,
        "kind": item_kind,
        "format": meta["format"],
        "plugin": meta["plugin"],
        "vendor": meta["vendor"],
        "name": target.stem,
        "category": category,
        "has_plugin_state": meta["has_plugin_state"],
        "wrapper_bytes": meta["wrapper_bytes"],
        "state_bytes": meta["state_bytes"],
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        **serum_extra,
        "note": SOUND_NOTE,
    }
