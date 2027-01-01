"""What the assistant did, from the end of ``state/write-log.jsonl``, and the report for "Help me". No window here."""
from __future__ import annotations

import contextlib
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import store, texts

TAIL = 1_048_576                                     # at most this much of the log is read
BOOKKEEPING = ("write_mode", "ack")
CHECKS = ("python", "packages", "fl_installed", "ffmpeg", "template", "stem_separation", "connection", "midi_enabled",
          "port_configured", "backend", "port_visible", "fl_running", "script_installed", "port_number")
_CODE = re.compile(r"[A-Z][A-Z0-9_]{1,40}")
_ABSOLUTE = re.compile(r"""(?:\b[A-Za-z]:[\\/]|\\\\|~[\\/]|(?<![\w.…])/(?=[^/\s]+/))[^"'<>|;\n]*""")


def _last_parts(path: str) -> str:
    parts = [part for part in re.split(r"[\\/]+", path) if part]
    home = parts[:1] == ["~"]
    if len(parts) - home <= 2:
        return path
    return ("~/…/" if home else "…/") + "/".join(parts[-2:])


def short_paths(text: str) -> str:
    """The home folder as ``~`` and of every path only its last two parts."""
    text = store.hide_home(text)
    if _ABSOLUTE.search(text):
        return _ABSOLUTE.sub(lambda found: _last_parts(found.group()), text)
    return _last_parts(text) if len(re.findall(r"[\\/]", text)) >= 2 else text


def clean(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "…"
    if isinstance(value, dict):
        return {short_paths(str(key)): clean(item, depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item, depth + 1) for item in value]
    return short_paths(value) if isinstance(value, str) else value


def _when(value: object) -> datetime | None:
    """Local time without a zone; the log has both UTC (``...Z``) and local stamps."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
        return found.astimezone().replace(tzinfo=None) if found.tzinfo else found
    except (ValueError, OverflowError, OSError):
        return None


def _result(row: dict) -> str:
    kind, outcome = row.get("kind"), row.get("outcome")
    if kind == "latch" or outcome == "unknown":
        return "unclear"
    if outcome == "refused" or (outcome is None and row.get("ok") is False):
        return "refused"
    if row.get("verified") is False or row.get("ok") is False:
        return "unclear"
    return "checked" if row.get("verified") is True else "unchecked"


def _row(data: dict) -> dict:
    from .. import registry
    kind = str(data.get("kind", ""))
    name = data.get("operation")
    if not isinstance(name, str) or not name:
        name = {"batch_refused": "batch.apply", "ack": "ack", "latch": "latch"}.get(kind, kind or "?")
    code = data.get("code")
    return {"time": _when(data.get("time")), "kind": kind, "name": registry.short_name(name), "result": _result(data),
            "code": code if isinstance(code, str) else "", "args": clean(data.get("args") or {}),
            "owner": data.get("by") == "owner"}


def read(state_dir: Path, limit: int = TAIL) -> list[dict]:
    """Rows newest first; a damaged line is skipped. Never raises for the file."""
    try:
        with open(Path(state_dir) / "write-log.jsonl", "rb") as handle:
            size = handle.seek(0, 2)
            start = max(size - limit, 0)
            handle.seek(max(start - 1, 0))
            raw = handle.read(limit + 1)
    except OSError:
        return []
    lines = raw.split(b"\n")
    if start:
        lines = lines[1:]                            # a cut line, or the end of the line before the part
    rows = []
    for line in lines:
        with contextlib.suppress(ValueError, RecursionError, TypeError):
            data = json.loads(line.decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                rows.append(_row(data))
    return rows[::-1]


def _steps() -> frozenset[str]:
    """Operations that run only as a part of another one, which has its own row."""
    from .. import registry
    return frozenset(registry.short_name(op.name) for op in registry.operations() if (op.rules or {}).get("only_through"))


def select(rows: list[dict], period: str, everything: bool, now: datetime | None = None) -> list[dict]:
    """``period`` is "today", "week" (7 days) or "all"."""
    first, steps = None, _steps()
    if period != "all":
        first = (now or datetime.now()).replace(hour=0, minute=0, second=0, microsecond=0)
        if period == "week":
            first -= timedelta(days=6)
    return [row for row in rows if (everything or (row["kind"] not in BOOKKEEPING and row["name"] not in steps))
            and (first is None or (row["time"] is not None and row["time"] >= first))]


def report(language: str, version: str, windows: str, steps: list[dict], clients: list[dict], status: dict | None,
           rows: list[dict]) -> str:
    """Only fixed words, names from fixed lists, codes and times: never a path, a name of a person or file, or a message."""
    from .. import client_setup, setup_steps

    def t(key: str, **values: object) -> str:
        return texts.text(language, key, **values)

    answers = {True: t("yes"), False: t("no"), None: t("unknown")}
    lines = [t("report_version", version=version), t("report_windows", windows=windows), "", t("page_first_steps") + ":"]
    lines += [f"  {row['step']}: {answers[row['done']]}" for row in steps if row["step"] in setup_steps.STEPS]
    registered = [row["client"] for row in clients if row["client"] in client_setup.CLIENTS and row["registered"] is True]
    lines += ["", t("report_assistants", names=", ".join(registered) or "-"), "", t("report_checks")]
    checks = [row for row in (status or {}).get("checks", []) if row["check"] in CHECKS]
    lines += [f"  {row['check']}: {answers[row['ok']]}" for row in checks] or ["  " + t("report_not_asked")]
    lines += ["", t("report_refused")]
    doubts = [row for row in rows if row["result"] in ("refused", "unclear") and row["kind"] != "latch"][:10]
    lines += [f"  {row['time'].strftime('%Y-%m-%d %H:%M') if row['time'] else '-'}  {t('result_' + row['result'])}  "
              f"{row['code'] if _CODE.fullmatch(row['code']) else '-'}" for row in doubts] or ["  -"]
    return "\n".join(lines)
