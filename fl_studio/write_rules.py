"""Write operations as data: the bridge catalogue plus ``write_rules.json``, merged at import.

``fl_studio/data/bridge_write_contracts.json`` (extracted from the bridge source, not edited by hand)
gives every command's arguments, guards and native evidence. ``fl_studio/data/write_rules.json`` is the
hand-derived, machine-usable part: which tool serves a command, the expected_before shape, the
independent read and comparison rules (each tolerance cites the catalogue or a bridge source line) and
the deliberate exclusions. Nothing here talks to FL; the registry turns each entry into an Operation and
``fl_studio.write`` executes them.

Run ``python -m fl_studio.write_rules --write`` to regenerate ``docs/WRITE-OPERATIONS.md``.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
CONTRACTS_FILE = DATA_DIR / "bridge_write_contracts.json"
RULES_FILE = DATA_DIR / "write_rules.json"
OPERATIONS_DOC = Path(__file__).resolve().parents[1] / "docs" / "WRITE-OPERATIONS.md"
PREFIX = "fl.write."

# Arguments (top level) or expected_before keys that identify the target; shown as "identity" guards.
IDENTITY_NAMES = frozenset({"mixer_target", "mixer_destination_target", "channel_fingerprint",
                            "target_fingerprint", "parameter_name", "expected_digest"})
_GUARD_ARGS = ("session_fingerprint", "expected_before")  # separate tool parameters, never plain args
_SIMPLE = {"int": "int", "number": "number", "bool": "bool", "str": "str"}


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def short_name(command: str) -> str:
    """``mixer.set_volume_db`` -> ``mixer.volume_db``; names without ``set_`` stay as they are."""
    group, _, leaf = command.partition(".")
    return f"{group}.{leaf[4:] if leaf.startswith('set_') else leaf}"


def _bound(value: Any, kind: str) -> Any:
    """A numeric bound from the catalogue; a text such as 'min(...)' gives none, '(<=999)' gives 999."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    match = re.search(r"<=(\d+)", value) if isinstance(value, str) and kind == "max" else None
    return int(match.group(1)) if match else None


def _derive_arg(name: str, raw: dict) -> dict:
    kind = str(raw["type"])
    if kind.startswith("list[") or "object" in kind:
        raise ValueError(f"argument {name!r} ({kind}) needs an args_override in write_rules.json")
    if kind == "int|str":
        spec: dict = {"type": "int_or_str"}
    else:
        spec = {"type": _SIMPLE[kind.split("|")[0]]}
    if raw.get("required"):
        spec["required"] = True
    for bound in ("min", "max"):
        value = _bound(raw.get(bound), bound)
        if value is not None:
            spec[bound] = value
    enum = raw.get("enum")
    if isinstance(enum, list) and enum and all(isinstance(item, (bool, int, float)) or
                                                (isinstance(item, str) and re.fullmatch(r"[a-z_]+", item))
                                                for item in enum):
        spec["enum"] = list(enum)
    return spec


def derive_args(command: str, contract: dict, rules: dict) -> dict:
    """The operation's argument spec: catalogue args minus the guard parameters, edited by the rules."""
    spec = {name: _derive_arg(name, raw) for name, raw in contract["args"].items()
            if name not in _GUARD_ARGS and name not in rules.get("args_override", {})
            and name not in rules.get("args_drop", [])}
    spec.update(rules.get("args_override", {}))
    return spec


def _guards(rules: dict, args: dict) -> dict:
    before = rules.get("expected_before")
    summary: dict[str, Any] = {"session_fingerprint": True, "expected_before": None, "identity": []}
    if before is not None:
        summary["expected_before"] = {
            "keys": sorted(before["keys"]), "required_keys": list(before["required"]),
            "any_of": list(before["any_of"]), "non_empty": True}
        summary["identity"] += [f"expected_before.{key}" for key in before["required"] if key in IDENTITY_NAMES]
    summary["identity"] += [name for name, spec in args.items() if spec.get("required") and name in IDENTITY_NAMES]
    return summary


def load() -> list[dict]:
    """Every write operation: name, short, command, tool, evidence, args, guards, verify, rules, notes."""
    contracts, rules = _read(CONTRACTS_FILE), _read(RULES_FILE)
    if rules["contracts_source_sha256"] != contracts["source_sha256"]:
        raise ValueError("write_rules.json was derived from a different catalogue source hash")
    covered = set(rules["operations"]) | set(rules["excluded"])
    if covered != set(contracts["commands"]):
        raise ValueError(f"rules and catalogue disagree: {sorted(covered ^ set(contracts['commands']))}")
    entries, seen = [], set()
    for command, entry in rules["operations"].items():
        contract = contracts["commands"][command]
        short = entry.get("short") or short_name(command)
        if short in seen:
            raise ValueError(f"duplicate short name {short}")
        seen.add(short)
        args = derive_args(command, contract, entry)
        entries.append({
            "name": PREFIX + short, "short": short, "command": command, "tool": entry["tool"],
            "evidence": entry["evidence"], "args": args, "guards": _guards(entry, args),
            "verify": entry["verify"], "rules": entry,
            "summary": f"{command}: {contract['effect']}"[:240],
            "native_evidence": contract["native_evidence"], "doubt": contract.get("doubt")})
    return entries


def source_sha256() -> str:
    """sha256 of the bridge script the catalogue was extracted from; the running bridge must report it."""
    return _read(CONTRACTS_FILE)["source_sha256"]


LF, CRLF = bytes([10]), bytes([13, 10])


def accepted_source_hashes(script: Path | None = None) -> frozenset[str]:
    """Hashes of the catalogued bridge script that a running bridge may report.

    The installer stamps the script with the sha256 of the bytes it read, so a copy installed from a
    CRLF checkout reports a different hash than the LF file the catalogue was extracted from although
    the code is identical. When the script on disk still hashes (with LF endings) to the catalogue
    value, the hash of its CRLF form is accepted too. ``compatible_source_sha256`` in the catalogue may list
    hashes of a previous script that is safe to write through; it is emptied on a script change (empty now).
    Nothing else is accepted: a script with different code never matches. ``script`` defaults to the vendored
    bridge script (fl_studio/bridge/fl_script).
    """
    catalogued = source_sha256()
    hashes = {catalogued}
    path = script or Path(__file__).resolve().parent / "bridge" / "fl_script" / "device_UniversalBridge.py"
    try:
        lf = path.read_bytes().replace(CRLF, LF)
    except OSError:
        return frozenset(hashes)
    if hashlib.sha256(lf).hexdigest() == catalogued:
        hashes.add(hashlib.sha256(lf.replace(LF, CRLF)).hexdigest())
        hashes.update(_read(CONTRACTS_FILE).get("compatible_source_sha256", []))
    return frozenset(hashes)


def excluded() -> dict[str, str]:
    """Catalogue commands that are deliberately not registered, with the reason."""
    return dict(_read(RULES_FILE)["excluded"])


# ------------------------------------------------------------------ docs/WRITE-OPERATIONS.md

def _verify_cell(entry: dict) -> str:
    verify = entry["verify"]
    if verify is None:
        return "null: " + entry["rules"]["verify_null_reason"]
    parts = []
    for check in verify["checks"]:
        tol = (f" +-{check['tol']:g}" if "tol" in check else
               f" +-{check['tol_arg']} (default {check['tol_default']:g})" if "tol_arg" in check else "")
        parts.append(f"{check['path']} ({check['kind']}{tol})")
    text = f"{verify['read']['command']}: " + "; ".join(parts)
    if verify["unchecked"]:
        text += "; not compared: " + ", ".join(verify["unchecked"])
    return text


def _guards_cell(entry: dict) -> str:
    guards = entry["guards"]
    parts = ["session_fingerprint"]
    before = guards["expected_before"]
    if before is None:
        parts.append("expected_before: not accepted")
    else:
        need = list(before["required_keys"]) + (["any of " + "/".join(before["any_of"])] if before["any_of"] else [])
        parts.append("expected_before (non-empty" + (", with " + ", ".join(need) if need else "") + ")")
    parts += [name for name in guards["identity"] if not name.startswith("expected_before.")]
    return "; ".join(parts)


# Bridge-side session checks that differ from the shared helper; each statement verified against the script
# (device_UniversalBridge.py: _check_session_precondition L2857, cmd_session_set_write_mode L791-814,
# cmd_project_save_new_version L5283-5287, cmd_sequencer_set L5612-5633).
_SESSION_NOTES = {
    "session.set_write_mode": "required and must equal the live fingerprint (its own check, not the shared helper)",
    "project.save_new_version": "the KEY must be present (the args must be exactly {session_fingerprint}); the shared "
                                "helper then lets an explicit null through",
    "sequencer.set": "optional (shared helper skips a missing/null value); the handler requires expected_digest and "
                     "refuses the generic expected_before",
    "sequencer.step_set": "optional (shared helper skips a missing/null value); the handler requires expected_digest "
                          "and refuses the generic expected_before",
}
_SESSION_DEFAULT = "optional: the shared helper skips a missing or null value"


def _bridge_session_cell(entry: dict) -> str:
    return _SESSION_NOTES.get(entry["command"], _SESSION_DEFAULT)


def _checks_cell(entry: dict) -> str:
    rules, parts = entry["rules"], []
    before = rules.get("before_checks")
    parts.append("pre-check: " + (", ".join(sorted(before["keys"])) if before else "none"))
    proof = rules.get("proof")
    parts.append("proof: " + ("; ".join(sorted({row["key"] for row in proof["requires"]
                                                if row["kind"] in ("int_equals", "int_in")}))
                              if proof else "none"))
    ignored = rules.get("bridge_verified_ignored_when")
    if ignored:
        parts.append("bridge verified=false set aside only when: " + ", ".join(row["key"] for row in ignored["requires"]))
    return "; ".join(parts)


NATIVE_EVIDENCE_FILE = Path(__file__).resolve().parent / "data" / "native_evidence.json"


def _native_overrides() -> dict[str, dict]:
    return _read(NATIVE_EVIDENCE_FILE)


def _effective_evidence(entry: dict, native: dict[str, dict]) -> str:
    """The registry's evidence: native_evidence.json raises ``synthetic_test`` to ``native_test`` (registry._promoted)."""
    if entry["name"] in native and entry["evidence"] == "synthetic_test":
        return "native_test"
    return entry["evidence"]


def _evidence_cell(entry: dict, native: dict[str, dict]) -> str:
    reason = entry["rules"].get("evidence_reason")
    item = native.get(entry["name"])
    if reason:
        reason = " ".join(reason.split())
        if _effective_evidence(entry, native) == "documented":
            return "NOT SELECTABLE: " + reason
        return f"{item['date']}: {reason}" if item else reason
    return item['date'] if item else "-"


def _cell(text: str) -> str:
    return text.replace("|", "/")


def operations_markdown() -> str:
    """The committed docs/WRITE-OPERATIONS.md, generated from the registry data (deterministic)."""
    entries = load()
    native = _native_overrides()
    lines = [
        "# Write operations (generated)",
        "",
        "Generated by `python -m fl_studio.write_rules --write` from "
        "`fl_studio/data/bridge_write_contracts.json` and `fl_studio/data/write_rules.json`. Do not edit by hand; "
        "a test fails when this file is out of date.",
        "",
        "Evidence `documented` operations are not selectable by default. A verify rule of `null` means no independent "
        "comparison is derivable with certainty: the receipt then reports `verified: null` and only the bridge's own "
        "readback counts. The Evidence column is the effective registry level (`fl_studio/data/native_evidence.json` raises "
        "`synthetic_test` to `native_test`); the last column gives the date of the live proof, or `-` when "
        "the operation has none.",
        "",
        f"{len(entries)} operations"
        + ("; deliberately excluded: " + "; ".join(f"`{name}` ({reason})" for name, reason in excluded().items()) if excluded() else "") + ".",
        "",
        "Guard layers (separate; the table has one column for each):",
        "",
        "1. Host guard (this writer, `fl_studio/write.py`): `session_fingerprint` is mandatory for every operation and "
        "must equal the live session from a fresh ping (`SESSION_CHANGED`), the bridge source hash must be an accepted "
        "one, and `expected_before` / the identity values are mandatory as the \"Mandatory guards\" column says. "
        "Every read used as evidence must come from the same session and source.",
        "2. Envelope header `target_session`: added by the vendored client to every non-ping request from the "
        "handshake identity; the bridge answers a previous epoch with `stale_target_session` (handler not entered) "
        "before any handler runs. It is not the `session_fingerprint` argument.",
        "3. Bridge handler session check (column \"Bridge-side session check\"): the shared "
        "`_check_session_precondition` skips a missing or null `session_fingerprint`; only `session.set_write_mode` "
        "requires a matching one, `project.save_new_version` requires the KEY (an explicit null passes the helper) "
        "and `sequencer.set` has its own optional `session_fingerprint` plus a required `expected_digest` and no "
        "`expected_before`.",
        "4. Local pre-check and execution proof (column \"Pre-check / proof\"): `before_checks` compares the "
        "caller's expectation with a fresh read before anything is sent (`STALE_EXPECTATION`, nothing sent, no "
        "latch); `proof` requires the bridge result to carry the operation's execution proof (`PROOF_MISSING` / "
        "`PROOF_MISMATCH` make the outcome unknown).",
        "",
        "| Operation | Tool | Command | Mandatory guards (host) | Bridge-side session check | Pre-check / proof | "
        "Verify rule | Evidence | Live proof (native_evidence.json) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for entry in sorted(entries, key=lambda item: (item["tool"], item["name"])):
        lines.append("| " + " | ".join(_cell(text) for text in (
            f"`{entry['short']}`", f"`{entry['tool']}`", f"`{entry['command']}`", _guards_cell(entry),
            _bridge_session_cell(entry), _checks_cell(entry), _verify_cell(entry),
            _effective_evidence(entry, native), _evidence_cell(entry, native))) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    import sys
    argv = sys.argv[1:] if argv is None else argv
    text = operations_markdown()
    if "--write" in argv:
        OPERATIONS_DOC.write_text(text, encoding="utf-8", newline="\n")
        return 0
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
