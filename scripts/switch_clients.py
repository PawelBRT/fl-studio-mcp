"""Point Claude Desktop and Codex at the single fl_studio MCP server, or roll back.

Usage:
  python scripts/switch_clients.py apply      # backup, add or update "fl-studio", remove studio/gopher/loopcloud
  python scripts/switch_clients.py rollback   # restore the original pre-switch backup
  python scripts/switch_clients.py status

`apply` compares an existing "fl-studio" entry with the desired one (command, args, env) and rewrites it when
they differ. The first switch backs the config up as `<file>.before-fl-studio-<time>` (the rollback point);
a later rewrite of an already switched config is backed up as `<file>.before-fl-studio-update-<time>` and
never replaces the rollback point.

Claude Desktop rewrites its config from memory while it runs, so `apply` only sticks when the app
is fully closed (quit from the tray icon). `scripts/switch_when_claude_closed.ps1` waits for that.

Backups stay next to the config files (they contain private values) and are never copied into
the repository. Restart Claude Desktop and Codex after apply or rollback.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

ROOT = Path(__file__).resolve().parents[1]
NAME = "fl-studio"
OLD = ("studio", "gopher", "loopcloud")
TAG = ".before-fl-studio-"
UPDATE_TAG = ".before-fl-studio-update-"
ARGS = ["-B", "-m", "fl_studio.server"]


def python_path(root: Path = ROOT) -> Path:
    return Path(root) / ".venv" / "Scripts" / "python.exe"


def desired(root: Path = ROOT) -> dict:
    """The entry every client must have: root venv python, module args, PYTHONPATH = repo root only."""
    return {"command": str(python_path(root)), "args": list(ARGS),
            "env": {"PYTHONPATH": str(root), "FL_BRIDGE_ENABLE_MIDI": "1", "FL_BRIDGE_MIDI_PORT": "PostFader",
                    "FL_BRIDGE_ALLOW_DESKTOP_INPUT": "0"}}


def _normal(entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    return {"command": str(entry.get("command", "")), "args": [str(a) for a in entry.get("args", [])],
            "env": {str(k): str(v) for k, v in (entry.get("env") or {}).items()}}


def claude_config(environ=None) -> Path | None:
    environ = os.environ if environ is None else environ
    base = Path(environ.get("LOCALAPPDATA", "")) / "Claude-Data"
    found = sorted(base.glob("*/claude_desktop_config.json")) if base.is_dir() else []
    return found[0] if found else None


def codex_config(environ=None) -> Path | None:
    environ = os.environ if environ is None else environ
    path = Path(environ.get("USERPROFILE", "")) / ".codex" / "config.toml"
    return path if path.is_file() else None


def backup(path: Path, update: bool = False, now: str | None = None) -> Path:
    stamp = now or time.strftime("%Y%m%d-%H%M%S")
    target = path.with_name(path.name + (UPDATE_TAG if update else TAG) + stamp)
    shutil.copy2(path, target)
    return target


def newest_backup(path: Path) -> Path | None:
    """The newest ORIGINAL pre-switch backup (the update backups are never a rollback point)."""
    found = sorted(path.parent.glob(path.name + TAG + "[0-9]*"))
    return found[-1] if found else None


def claude_state(path: Path, root: Path = ROOT) -> tuple[bool, bool]:
    """(has_old_entries, entry_current) for a Claude Desktop config."""
    servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {})
    return any(name in servers for name in OLD), _normal(servers.get(NAME)) == _normal(desired(root))


def codex_state(path: Path, root: Path = ROOT) -> tuple[bool, bool]:
    try:
        servers = tomllib.loads(path.read_text(encoding="utf-8")).get("mcp_servers", {}) if tomllib else {}
    except ValueError:
        servers = {}
    return any(name in servers for name in OLD), _normal(servers.get(NAME)) == _normal(desired(root))


def apply_claude(path: Path, root: Path = ROOT) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    servers = data.setdefault("mcpServers", {})
    removed = [name for name in OLD if servers.pop(name, None) is not None]
    servers[NAME] = desired(root)
    text = json.dumps(data, indent=2, ensure_ascii=False)
    json.loads(text)
    path.write_text(text, encoding="utf-8")
    return f"set {NAME}, removed {removed}; servers now {sorted(servers)}"


def _toml_block(root: Path = ROOT) -> str:
    entry = desired(root)
    lines = [f"[mcp_servers.{NAME}]", f"command = '{entry['command']}'",
             "args = [" + ", ".join(f"'{a}'" for a in entry["args"]) + "]", "", f"[mcp_servers.{NAME}.env]"]
    lines += [f"{key} = '{value}'" for key, value in entry["env"].items()]
    return "\n".join(lines) + "\n"


def apply_codex(path: Path, root: Path = ROOT) -> str:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    names = "|".join(map(re.escape, OLD + (NAME,)))
    pattern = re.compile(r"(?ms)^\[mcp_servers\.(?:%s)(?:\.[^\]]+)?\]\n.*?(?=^\[|\Z)" % names)
    cleaned, count = pattern.subn("", text)
    cleaned = cleaned.rstrip("\n") + "\n\n" + _toml_block(root)
    path.write_text(cleaned, encoding="utf-8")
    return f"replaced {count} table(s) with [mcp_servers.{NAME}]"


def status(path: Path | None, label: str, state, root: Path = ROOT) -> str:
    if path is None:
        return f"{label}: config not found"
    old, current = state(path, root)
    backups = len(list(path.parent.glob(path.name + TAG + "*")))
    return f"{label}: old entries {old}; fl-studio entry current {current}; backups {backups}"


def run(action: str, claude: Path | None, codex: Path | None, root: Path = ROOT, now: str | None = None) -> list[str]:
    """Do ``action`` on the two configs and return the report lines (paths are injectable for tests)."""
    targets = [("Claude Desktop", claude, apply_claude, claude_state), ("Codex", codex, apply_codex, codex_state)]
    out: list[str] = []
    if action == "status":
        return [status(path, label, state, root) for label, path, _, state in targets]
    for label, path, apply, state in targets:
        if path is None:
            out.append(f"{label}: config not found, skipped")
        elif action == "apply":
            has_old, current = state(path, root)
            if current and not has_old:
                out.append(f"{label}: already up to date, left as is")
                continue
            present = NAME in path.read_text(encoding="utf-8")
            saved = backup(path, update=present and not has_old, now=now)
            out.append(f"{label}: backup {saved.name}; {apply(path, root)}")
        else:
            saved = newest_backup(path)
            if saved is None:
                out.append(f"{label}: no backup to restore")
                continue
            shutil.copy2(saved, path)
            out.append(f"{label}: restored {saved.name}")
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    action = argv[0] if argv else "status"
    if action not in ("apply", "rollback", "status"):
        print(__doc__)
        return 2
    if action == "apply" and not python_path().is_file():
        print(f"python not found: {python_path()}")
        return 1
    for line in run(action, claude_config(), codex_config()):
        print(line)
    if action != "status":
        print("Restart Claude Desktop and Codex for the change to take effect.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
