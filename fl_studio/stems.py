"""Routing-based stem isolation and WAV null-test helpers for saved FLP projects.

Disconnects non-selected audio sends (event 235 + event 225 ``b5=0x20``) on scratch copies
under ``projects/_runs/`` while preserving sidechain-only sends (``level_raw == 0``) and
leaving the source ``.flp`` untouched. Pure standard library, faster with ``numpy``.
"""
from __future__ import annotations

import array
import hashlib
import math
import re
import struct
import sys
from collections import deque
from pathlib import Path
from typing import Any

from .flp.format import (
    AUTOMATION_CLIP_CHANNEL_TYPE,
    MIXER_CURRENT_INSERT,
    MIXER_SEND_KIND,
    REMOTE_LINK_EVENT,
    REMOTE_LINK_SIZE,
    FlpError,
    Project,
    mixer_slot_address,
)

MAX_STEMS = 16
NULL_TEST_THRESHOLD_DB = -60.0
STEM_NAME_MAX = 40


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _slugify_stem(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "stem"


def validate_stems_arg(stems: Any) -> list[dict]:
    """Validate the ``stems`` argument and return normalized ``[{name, slug, inserts}]`` specs."""
    if not isinstance(stems, list) or not 1 <= len(stems) <= MAX_STEMS:
        raise ValueError(f"stems must be a list of 1..{MAX_STEMS} objects")
    normalized: list[dict] = []
    seen_slugs: set[str] = set()
    seen_inserts: dict[int, str] = {}
    for idx, item in enumerate(stems):
        if not isinstance(item, dict) or set(item) != {"name", "inserts"}:
            raise ValueError(f"stems[{idx}] must be an object with exact keys ['inserts', 'name']")
        name = item["name"]
        if not isinstance(name, str) or not 1 <= len(name) <= STEM_NAME_MAX or "\x00" in name or name != name.strip():
            raise ValueError(
                f"stems[{idx}].name must be stripped non-empty text of 1..{STEM_NAME_MAX} characters without NUL"
            )
        slug = _slugify_stem(name)
        if not slug:
            raise ValueError(f"stems[{idx}].name produces an empty slug")
        if slug == "mix":
            raise ValueError(f"stems[{idx}].name cannot use reserved slug 'mix'")
        if slug in seen_slugs:
            raise ValueError(f"stems[{idx}].name duplicates slug {slug!r}")
        seen_slugs.add(slug)

        inserts = item["inserts"]
        if not isinstance(inserts, list) or not inserts:
            raise ValueError(f"stems[{idx}].inserts must be a non-empty list of mixer insert integers >= 1")
        stem_inserts: list[int] = []
        stem_set: set[int] = set()
        for j, ins in enumerate(inserts):
            if isinstance(ins, bool) or not isinstance(ins, int):
                raise ValueError(f"stems[{idx}].inserts[{j}] must be an integer")
            if ins == 0:
                raise ValueError(f"stems[{idx}].inserts[{j}]: Master insert 0 cannot be a stem insert")
            if ins < 1:
                raise ValueError(f"stems[{idx}].inserts[{j}] must be >= 1")
            if ins in stem_set:
                raise ValueError(f"stems[{idx}].inserts repeats insert {ins}")
            if ins in seen_inserts:
                raise ValueError(
                    f"stems[{idx}].inserts: insert {ins} is already assigned to stem {seen_inserts[ins]!r}"
                )
            stem_set.add(ins)
            seen_inserts[ins] = name
            stem_inserts.append(ins)
        normalized.append({"name": name, "slug": slug, "inserts": stem_inserts})
    return normalized


def _bfs_audio_reachable(start: set[int], audio_sends: dict[int, list[int]], blocked: set[int]) -> set[int]:
    """Return all non-zero inserts reachable from ``start`` along audio sends without entering 0 or ``blocked``."""
    visited: set[int] = set()
    queue = deque(sorted(start))
    while queue:
        src = queue.popleft()
        for dst in audio_sends.get(src, ()):
            if dst == 0 or dst in blocked or dst in visited:
                continue
            visited.add(dst)
            queue.append(dst)
    return visited


def _has_path_to_master(start: int, audio_sends: dict[int, list[int]], allowed: set[int]) -> bool:
    """True when ``start`` can reach Master (0) via audio sends staying inside ``allowed``."""
    if start not in allowed:
        return False
    seen = {start}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for dst in audio_sends.get(node, ()):
            if dst == 0:
                return True
            if dst in allowed and dst not in seen:
                seen.add(dst)
                queue.append(dst)
    return False


def _remote_link_hits(project: Project, send_control_ids: set[int]) -> tuple[list[dict], list[str]]:
    hits: list[dict] = []
    unrecognized: list[str] = []
    for eid, value in project.events:
        if eid != REMOTE_LINK_EVENT:
            continue
        if len(value) != REMOTE_LINK_SIZE:
            unrecognized.append(
                f"event {REMOTE_LINK_EVENT} has unexpected length {len(value)} (expected {REMOTE_LINK_SIZE})"
            )
            continue
        cid = struct.unpack_from("<I", value, 8)[0]
        if cid in send_control_ids:
            hits.append({"source": str(REMOTE_LINK_EVENT), "control_id": cid})
    return hits, unrecognized


def analyze_stem_plan(project: Project, stem_specs: list[dict], *, master_effects: bool) -> dict:
    """Analyze mixer routing, sidechains, Master FX and automation for isolating ``stem_specs``.

    Raises ``FlpError`` if the mixer layout is unsupported, a requested insert is out of range,
    Master FX slots cannot be disabled when requested, or any send to disconnect is automated/linked.
    """
    if not isinstance(master_effects, bool):
        raise FlpError("master_effects must be a boolean")
    mixer = project.mixer_info(include_empty=True)
    if not mixer["supported"]:
        raise FlpError(mixer["reason"])

    inserts_by_num = {r["insert"]: r for r in mixer["inserts"] if r["insert"] != MIXER_CURRENT_INSERT}
    if 0 not in inserts_by_num:
        raise FlpError("mixer has no Master insert (0)")
    max_insert = max(inserts_by_num)
    for spec in stem_specs:
        for ins in spec["inserts"]:
            if not 1 <= ins <= max_insert:
                raise FlpError(f"stem {spec['name']!r}: mixer insert {ins} is out of range 1..{max_insert}")

    # Non-automation channels routed to each insert (default insert is 0 when event 104 is omitted).
    channels_by_insert: dict[int, list[dict]] = {}
    for ch_idx, meta in sorted(project.channel_info().items()):
        if meta.get("type") == AUTOMATION_CLIP_CHANNEL_TYPE:
            continue
        ins = meta.get("mixer_insert", 0)
        channels_by_insert.setdefault(ins, []).append(
            {"channel": ch_idx, "name": meta.get("name", ""), "type": meta.get("type")}
        )
    master_direct_channels = channels_by_insert.get(0, [])

    # Audio vs sidechain-only send graphs.
    audio_sends: dict[int, list[int]] = {}
    sidechain_sends: dict[int, list[int]] = {}
    incoming_audio: dict[int, list[int]] = {}
    preserved_sidechains: list[dict] = []
    for src, row in sorted(inserts_by_num.items()):
        a_dsts: list[int] = []
        s_dsts: list[int] = []
        for send in row["sends"]:
            dst = send["to_insert"]
            if dst not in inserts_by_num:
                continue
            if send["sidechain_only"]:
                s_dsts.append(dst)
                preserved_sidechains.append({"from_insert": src, "to_insert": dst})
            else:
                a_dsts.append(dst)
                if src >= 1:
                    incoming_audio.setdefault(dst, []).append(src)
        audio_sends[src] = sorted(a_dsts)
        sidechain_sends[src] = sorted(s_dsts)
    for dst in incoming_audio:
        incoming_audio[dst].sort()

    # Master FX analysis.
    master_row = inserts_by_num[0]
    master_active_slots = [
        s for s in master_row["slots"]
        if s["enabled"] is not False and (s["mix_raw"] is None or s["mix_raw"] > 0)
    ]
    master_fx_active = bool(master_row["slots_enabled"] is not False and master_active_slots)
    disable_master_slots = (not master_effects) and (master_row["slots_enabled"] is not False)
    if disable_master_slots and master_row["slots_enabled"] is None and master_active_slots:
        raise FlpError("cannot disable Master FX slots: Master event 236 is shorter than 8 bytes")

    # Per-stem isolation plan.
    claimed_all: set[int] = {ins for spec in stem_specs for ins in spec["inserts"]}
    all_inserts_nonzero = {ins for ins in inserts_by_num if ins >= 1}
    stem_plans: list[dict] = []
    unclaimed_users: dict[int, list[str]] = {}
    all_downstream_unclaimed: set[int] = set()
    routed_into_other_stem: list[dict] = []
    all_disconnects: set[tuple[int, int]] = set()

    for spec in stem_specs:
        group = set(spec["inserts"])
        other_claimed = claimed_all - group
        downstream_raw = _bfs_audio_reachable(group, audio_sends, other_claimed)
        downstream = sorted(b for b in downstream_raw if b not in claimed_all)
        for bus in downstream:
            unclaimed_users.setdefault(bus, []).append(spec["name"])
            all_downstream_unclaimed.add(bus)
        keep_to_master = group | set(downstream)

        disconnect: list[tuple[int, int]] = []
        # Disconnect Master audio sends from inserts outside keep_to_master.
        for src in sorted(all_inserts_nonzero):
            if 0 in audio_sends.get(src, ()) and src not in keep_to_master:
                disconnect.append((src, 0))
        # Disconnect audio sends from outside keep_to_master into any unclaimed downstream bus.
        for bus in downstream:
            for src in sorted(all_inserts_nonzero):
                if bus in audio_sends.get(src, ()) and src not in keep_to_master:
                    disconnect.append((src, bus))
        disconnect = sorted(set(disconnect))
        all_disconnects.update(disconnect)

        for ins in spec["inserts"]:
            if not _has_path_to_master(ins, audio_sends, keep_to_master):
                routed_into_other_stem.append({"stem": spec["name"], "insert": ins})

        stem_plans.append({
            "name": spec["name"],
            "slug": spec["slug"],
            "inserts": list(spec["inserts"]),
            "downstream_unclaimed": downstream,
            "disconnect_sends": disconnect,
        })

    # Refuse if any send to disconnect is automated or remote-linked, or automation clips are unrecognized.
    if all_disconnects:
        send_cids: dict[int, tuple[int, int]] = {}
        for src, dst in sorted(all_disconnects):
            hits, unrec = project.mixer_automation_targets(src, send_to=dst)
            if unrec:
                raise FlpError("project has automation clip(s) with unrecognized target: " + "; ".join(unrec))
            if hits:
                raise FlpError(
                    f"cannot isolate stems: send {src} -> {dst} has automation "
                    f"{[hex(m['control_id']) for m in hits]}"
                )
            cid = (mixer_slot_address(src, 0) << 16) | (MIXER_SEND_KIND << 8) | dst
            send_cids[cid] = (src, dst)
        rl_hits, rl_unrec = _remote_link_hits(project, set(send_cids))
        if rl_unrec:
            raise FlpError("project has unrecognized remote link event(s): " + "; ".join(rl_unrec))
        if rl_hits:
            first = send_cids[rl_hits[0]["control_id"]]
            raise FlpError(
                f"cannot isolate stems: send {first[0]} -> {first[1]} is remote-linked (event {REMOTE_LINK_EVENT})"
            )

    # Informational volume automation detection (routing disconnection is immune to fader automation).
    volume_automation_inserts: list[int] = []
    for ins in sorted(inserts_by_num):
        vol_hits, _ = project.mixer_automation_targets(ins, include_volume=True)
        if vol_hits:
            volume_automation_inserts.append(ins)

    # Diagnostics & honest sum_can_match assessment.
    empty_inserts = sorted(
        ins for ins in claimed_all
        if not channels_by_insert.get(ins) and not incoming_audio.get(ins)
    )
    uncovered_active_inserts = sorted(
        ins for ins in all_inserts_nonzero
        if ins not in claimed_all
        and ins not in all_downstream_unclaimed
        and channels_by_insert.get(ins)
        and _has_path_to_master(ins, audio_sends, all_inserts_nonzero)
    )
    unclaimed_buses_with_channels = sorted(
        bus for bus in all_downstream_unclaimed if channels_by_insert.get(bus)
    )
    shared_unclaimed_returns: list[dict] = []
    for bus, stems_using in sorted(unclaimed_users.items()):
        if len(stems_using) < 2:
            continue
        row = inserts_by_num[bus]
        has_active_fx = row["slots_enabled"] is not False and any(
            s["enabled"] is not False and (s["mix_raw"] is None or s["mix_raw"] > 0) for s in row["slots"]
        )
        if has_active_fx:
            shared_unclaimed_returns.append({"insert": bus, "stems": list(stems_using)})

    sum_cannot_match_reasons: list[str] = []
    if master_effects and master_fx_active:
        sum_cannot_match_reasons.append(
            "master_effects is true and Master has enabled FX slots (non-linear master processing breaks additivity)"
        )
    if master_direct_channels:
        names = [c["name"] or f"ch{c['channel']}" for c in master_direct_channels]
        sum_cannot_match_reasons.append(
            f"non-automation channel(s) routed directly to Master (insert 0): {names}"
        )
    if uncovered_active_inserts:
        sum_cannot_match_reasons.append(
            f"active mixer insert(s) with channels and a path to Master are not covered by any stem: "
            f"{uncovered_active_inserts}"
        )
    if unclaimed_buses_with_channels:
        sum_cannot_match_reasons.append(
            f"unclaimed downstream bus insert(s) have channels routed directly to them: {unclaimed_buses_with_channels}"
        )
    sum_can_match = len(sum_cannot_match_reasons) == 0

    warnings: list[str] = list(sum_cannot_match_reasons)
    if empty_inserts:
        warnings.append(f"requested insert(s) have no routed channels or incoming audio sends: {empty_inserts}")
    if routed_into_other_stem:
        desc = ", ".join(f"{r['stem']}:insert {r['insert']}" for r in routed_into_other_stem)
        warnings.append(f"insert(s) have no audio path to Master inside their own stem: {desc}")
    if shared_unclaimed_returns:
        desc = ", ".join(f"insert {r['insert']} ({'/'.join(r['stems'])})" for r in shared_unclaimed_returns)
        warnings.append(
            f"shared unclaimed return(s) with active FX ({desc}): sum only matches if those effects are strictly linear"
        )

    return {
        "master_effects": master_effects,
        "master_fx_active": master_fx_active,
        "master_active_slot_count": len(master_active_slots),
        "disable_master_slots": disable_master_slots,
        "stems": stem_plans,
        "master_direct_channels": master_direct_channels,
        "uncovered_active_inserts": uncovered_active_inserts,
        "unclaimed_buses_with_channels": unclaimed_buses_with_channels,
        "empty_inserts": empty_inserts,
        "routed_into_other_stem": routed_into_other_stem,
        "shared_unclaimed_returns": shared_unclaimed_returns,
        "preserved_sidechains": preserved_sidechains,
        "volume_automation_inserts": volume_automation_inserts,
        "sum_can_match": sum_can_match,
        "sum_cannot_match_reasons": sum_cannot_match_reasons,
        "warnings": warnings,
    }


def _verify_isolated_flp(
    data: bytes,
    *,
    expect_master_disabled: bool,
    disconnected_sends: list[tuple[int, int]],
    preserved_sidechains: list[dict],
) -> None:
    """Re-parse a built scratch FLP and verify routing, sidechains and Master FX toggle."""
    check = Project.parse(data)
    info = check.mixer_info(include_empty=True)
    if not info["supported"]:
        raise FlpError(f"built scratch FLP mixer could not be verified: {info['reason']}")
    by_num = {r["insert"]: r for r in info["inserts"] if r["insert"] != MIXER_CURRENT_INSERT}
    if expect_master_disabled and by_num[0]["slots_enabled"] is not False:
        raise FlpError("built scratch FLP failed verification: Master slots_enabled is not False")
    send_map = {
        (src, s["to_insert"]): s
        for src, row in by_num.items()
        for s in row["sends"]
    }
    for src, dst in disconnected_sends:
        if (src, dst) in send_map:
            raise FlpError(f"built scratch FLP failed verification: send {src} -> {dst} is still enabled")
    for sc in preserved_sidechains:
        key = (sc["from_insert"], sc["to_insert"])
        if key not in send_map or not send_map[key]["sidechain_only"]:
            raise FlpError(
                f"built scratch FLP failed verification: sidechain {key[0]} -> {key[1]} was altered"
            )


def build_stem_flps(source_bytes: bytes, plan: dict, run_dir: Path) -> dict:
    """Write scratch mix/stem FLPs strictly inside ``run_dir`` and verify each after re-parsing."""
    run_dir = Path(run_dir).resolve()
    stems_dir = run_dir / "stems"
    stems_dir.mkdir(parents=True, exist_ok=False)

    disable_master = bool(plan["disable_master_slots"])
    preserved_sc = plan["preserved_sidechains"]

    mix_flp: Path | None = None
    mix_sha256: str | None = None
    if disable_master:
        mix_proj = Project.parse(source_bytes)
        mix_proj.set_mixer_params_raw(0, slots_enabled=False, allow_master=True)
        mix_data = mix_proj.serialize()
        _verify_isolated_flp(
            mix_data,
            expect_master_disabled=True,
            disconnected_sends=[],
            preserved_sidechains=preserved_sc,
        )
        mix_flp = run_dir / "mix.flp"
        mix_flp.write_bytes(mix_data)
        mix_sha256 = _sha256(mix_data)

    stem_entries: list[dict] = []
    for sp in plan["stems"]:
        proj = Project.parse(source_bytes)
        if disable_master:
            proj.set_mixer_params_raw(0, slots_enabled=False, allow_master=True)
        for src, dst in sp["disconnect_sends"]:
            proj.set_mixer_send_raw(src, dst, enabled=False)
        data = proj.serialize()
        _verify_isolated_flp(
            data,
            expect_master_disabled=disable_master,
            disconnected_sends=sp["disconnect_sends"],
            preserved_sidechains=preserved_sc,
        )
        flp_path = stems_dir / f"{sp['slug']}.flp"
        flp_path.write_bytes(data)
        stem_entries.append({
            "name": sp["name"],
            "slug": sp["slug"],
            "inserts": list(sp["inserts"]),
            "flp": flp_path,
            "sha256": _sha256(data),
            "disconnected_send_count": len(sp["disconnect_sends"]),
            "disconnected_sends": [list(pair) for pair in sp["disconnect_sends"]],
            "downstream_unclaimed": list(sp["downstream_unclaimed"]),
        })

    return {
        "mix_flp": mix_flp,
        "mix_sha256": mix_sha256,
        "stems": stem_entries,
    }


def _wav_layout(path: Path) -> tuple[int, int, int, int, int, int]:
    """``(format tag, channels, sample rate, bits, data offset, data size)`` of a RIFF WAVE file, without reading the audio."""
    path = Path(path)
    with path.open("rb") as handle:
        if handle.read(4) != b"RIFF" or len(handle.read(4)) != 4 or handle.read(4) != b"WAVE":
            raise ValueError("not a RIFF WAVE file")
        fmt = None
        while len(head := handle.read(8)) == 8:
            cid, size = head[:4], struct.unpack("<I", head[4:])[0]
            at = handle.tell()
            if cid == b"fmt ":
                fmt = handle.read(size)
            elif cid == b"data":
                if fmt is None or len(fmt) < 16:
                    raise ValueError("no usable fmt chunk")
                tag, channels, rate = struct.unpack_from("<HHI", fmt, 0)
                bits = struct.unpack_from("<H", fmt, 14)[0]
                if tag == 0xFFFE and len(fmt) >= 26:
                    tag = struct.unpack_from("<H", fmt, 24)[0]
                if (tag, bits) not in ((1, 16), (1, 24), (1, 32), (3, 32)) or not channels or not rate:
                    raise ValueError(f"unsupported WAV format tag={tag} bits={bits}")
                if size > path.stat().st_size - at or size % (channels * bits // 8):
                    raise ValueError("the WAV is cut off: it holds less audio than it states")
                return tag, channels, rate, bits, at, size
            handle.seek(at + size + (size & 1))
    raise ValueError("no data chunk")


def read_wav_frames(path: Path):
    """``(sample_rate, channels, frame_count, interleaved samples)``; a numpy array, or an ``array('d')`` without numpy."""
    path = Path(path)
    tag, channels, rate, bits, at, size = _wav_layout(path)
    width = bits // 8
    frames = size // (width * channels)
    with path.open("rb") as handle:
        handle.seek(at)
        raw = handle.read(frames * channels * width)
    if width == 3:   # widen to 32 bits: the low byte is zero
        wide = bytearray(len(raw) // 3 * 4)
        wide[1::4], wide[2::4], wide[3::4] = raw[0::3], raw[1::3], raw[2::3]
        raw = bytes(wide)
    code, scale = ("f", 1.0) if tag == 3 else ("h", 1 / 32768) if width == 2 else ("i", 1 / 2147483648)
    try:
        import numpy as np  # type: ignore[import-not-found]
    except ImportError:
        values = array.array(code)
        values.frombytes(raw)
        if sys.byteorder != "little":
            values.byteswap()
        return rate, channels, frames, array.array("d", (v * scale for v in values))
    return rate, channels, frames, np.frombuffer(raw, dtype={"f": "<f4", "h": "<i2", "i": "<i4"}[code]) * np.float64(scale)


def pad_wav(path: Path, frames: int) -> int:
    """Append silence to a WAV of this run until it has ``frames`` frames; returns the number of frames added."""
    path = Path(path)
    _tag, channels, _rate, bits, at, size = _wav_layout(path)
    block = channels * bits // 8
    have = size // block
    if have >= frames:
        return 0
    data = path.read_bytes()
    body = data[at:at + have * block] + bytes((frames - have) * block)
    if at + len(body) + 1 > 0xFFFFFFFF:
        raise ValueError("the padded WAV would be too large")
    head = bytearray(data[:at])
    struct.pack_into("<I", head, at - 4, len(body))
    out = head + body + bytes(len(body) & 1) + data[at + size + (size & 1):]
    struct.pack_into("<I", out, 4, len(out) - 8)
    pos = 12
    while pos + 12 <= len(out):   # a float WAV may state its length once more in a "fact" chunk
        cid, length = bytes(out[pos:pos + 4]), struct.unpack_from("<I", out, pos + 4)[0]
        if cid == b"fact" and length >= 4:
            struct.pack_into("<I", out, pos + 8, frames)
        pos += 8 + length + (length & 1)
    fresh = path.with_suffix(".padding")
    fresh.write_bytes(out)
    if _wav_layout(fresh)[5] != frames * block:
        raise ValueError("the padded WAV did not verify")
    fresh.replace(path)
    return frames - have


def _db_ratio(num: float, den: float) -> float | None:
    if den <= 0.0 or num <= 0.0:
        return None
    return round(20.0 * math.log10(num / den), 2)


def _rms_peak(values) -> tuple[float, float]:
    if not len(values):
        return 0.0, 0.0
    if isinstance(values, array.array):
        return math.sqrt(math.fsum(v * v for v in values) / len(values)), max(max(values), -min(values))
    return float((values @ values / len(values)) ** 0.5), float(abs(values).max())


def null_test(
    mix_wav: Path,
    stem_wavs: dict[str, Path],
    *,
    sum_can_match: bool,
    sum_cannot_match_reasons: list[str],
    threshold_db: float = NULL_TEST_THRESHOLD_DB,
) -> dict:
    """Compare ``sum(stem_wavs)`` against ``mix_wav`` and report an honest null-test verdict.

    FL ends each render when its own tail has died away, so files may differ in length: a missing end counts as silence.
    One stem is held in memory at a time. ``passed`` follows the measurement; ``sum_can_match`` False only names the cause
    of a difference (``cannot_match``).
    """
    layouts = {name: _wav_layout(Path(path)) for name, path in {"mix": mix_wav, **stem_wavs}.items()}
    files_meta = {
        name: {"sample_rate": rate, "channels": ch, "frames": size // (ch * bits // 8),
               "duration_s": round(size // (ch * bits // 8) / rate, 6)}
        for name, (_tag, ch, rate, bits, _at, size) in layouts.items()
    }
    lengths = [row["frames"] for row in files_meta.values()]
    result: dict[str, Any] = {
        "verdict": "format_mismatch", "passed": False, "expected_to_match": bool(sum_can_match),
        "reasons": list(sum_cannot_match_reasons),
        "sample_rate_equal": len({row["sample_rate"] for row in files_meta.values()}) == 1,
        "channels_equal": len({row["channels"] for row in files_meta.values()}) == 1,
        "length_equal": len(set(lengths)) == 1, "max_frame_diff": max(lengths) - min(lengths),
        "threshold_db": threshold_db, "compared_frames": 0, "mix_rms": None, "mix_peak": None,
        "residual_rms": None, "residual_peak": None, "exact_null": False, "residual_db": None,
        "peak_residual_db": None, "files": files_meta,
    }
    if not result["sample_rate_equal"] or not result["channels_equal"]:
        result["reasons"].append("WAV sample rates or channel counts do not match across mix and stems")
        return result

    total = max(lengths) * files_meta["mix"]["channels"]
    mix = read_wav_frames(mix_wav)[3]
    mix_rms, mix_peak = _rms_peak(mix)
    plain = isinstance(mix, array.array)
    if plain:
        rest = mix
        rest.extend([0.0] * (total - len(rest)))
    else:
        import numpy as np  # type: ignore[import-not-found]
        rest = np.zeros(total)
        rest[:len(mix)] = mix
    mix_rms *= math.sqrt(len(mix) / total) if total and not plain else 1.0
    for path in stem_wavs.values():
        part = read_wav_frames(path)[3]
        if plain:
            for i, v in enumerate(part):
                rest[i] -= v
        else:
            rest[:len(part)] -= part
    residual_rms, residual_peak = _rms_peak(rest)
    residual_db = _db_ratio(residual_rms, mix_rms)
    exact_null = residual_rms == 0.0 and mix_rms > 0.0
    if mix_rms == 0.0:
        verdict = "mix_silent"
        result["reasons"].append("mix WAV is completely silent; null test cannot verify cancellation")
    elif exact_null or (residual_db is not None and residual_db <= threshold_db):
        verdict = "matched"   # measured; the reasons why it might have failed stay listed
    elif not sum_can_match:
        verdict = "cannot_match"
    else:
        verdict = "residual_too_high"
        result["reasons"].append(f"residual {residual_db} dB exceeds threshold {threshold_db} dB")
    result.update(
        verdict=verdict, passed=verdict == "matched", compared_frames=max(lengths), mix_rms=round(mix_rms, 8),
        mix_peak=round(mix_peak, 8), residual_rms=round(residual_rms, 8), residual_peak=round(residual_peak, 8),
        exact_null=exact_null, residual_db=residual_db, peak_residual_db=_db_ratio(residual_peak, mix_peak),
    )
    return result
