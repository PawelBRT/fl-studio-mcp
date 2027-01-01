"""Safe, preview-first registration of the ``fl-studio`` MCP server in local clients.

Supported clients (Windows default user-level config paths; verified against official docs):

- ``claude-desktop``: ``%APPDATA%\\Claude\\claude_desktop_config.json`` (JSON, ``mcpServers``)
  Source: https://modelcontextprotocol.io/docs/develop/connect-local-servers
  Note: Microsoft Store (MSIX) builds use a virtualized AppData package path
  (``%LOCALAPPDATA%\\Packages\\Claude_pzs8sxrjxfjjc\\LocalCache\\Roaming\\Claude\\claude_desktop_config.json``).
  That MSIX path is NOT written automatically because its package ID may vary (unverified).
- ``claude-code``: ``%USERPROFILE%\\.claude.json`` or ``%CLAUDE_CONFIG_DIR%\\.claude.json`` (JSON, ``mcpServers``)
  Source: https://code.claude.com/docs/en/mcp
- ``codex``: ``%USERPROFILE%\\.codex\\config.toml`` or ``%CODEX_HOME%\\config.toml`` (TOML, ``[mcp_servers.fl-studio]``)
  Source: https://developers.openai.com/codex/mcp
- ``cursor``: ``%USERPROFILE%\\.cursor\\mcp.json`` (JSON, ``mcpServers``)
  Source: https://docs.cursor.com/context/model-context-protocol
- ``antigravity``: ``%USERPROFILE%\\.gemini\\config\\mcp_config.json`` (JSON, ``mcpServers``)
  Source: Antigravity customization guide (``agy-customizations/docs/mcp_servers.md``)

CLI usage::

    python -m fl_studio.client_setup                    # preview only (touches nothing)
    python -m fl_studio.client_setup --write            # write with backup and atomic replace
    python -m fl_studio.client_setup --write --replace  # replace a differing fl-studio entry
    python -m fl_studio.client_setup --undo             # restore only if unchanged since --write

Standard library only. Never prints other servers' contents, tokens, or full user paths.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterator

SERVER_NAME = "fl-studio"
ABSENT_SHA = "absent"
DEFAULT_MIDI_PORT = "Selekta MCP Studio FL Community"   # up to 0.9.0 "PostFader"; configured_port() keeps the name an entry already has
DEFAULT_BACKUP_SUBDIR = Path("state") / "client_setup"
REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class ClientSpec:
    name: str
    fmt: str  # "json" or "toml"
    display_path: str
    verified: bool
    source_url: str
    note: str = ""


CLIENTS: dict[str, ClientSpec] = {
    "claude-desktop": ClientSpec(
        name="claude-desktop",
        fmt="json",
        display_path=r"%APPDATA%\Claude\claude_desktop_config.json",
        verified=True,
        source_url="https://modelcontextprotocol.io/docs/develop/connect-local-servers",
        note="A Claude Desktop from the Microsoft Store may keep its own copy of this file. If fl-studio does not appear there after a restart, open "
             "Settings > Developer > Edit Config in Claude Desktop and add the entry to the file it shows.",
    ),
    "claude-code": ClientSpec(
        name="claude-code",
        fmt="json",
        display_path=r"%USERPROFILE%\.claude.json",
        verified=True,
        source_url="https://code.claude.com/docs/en/mcp",
        note="Uses %CLAUDE_CONFIG_DIR%\\.claude.json when CLAUDE_CONFIG_DIR is set.",
    ),
    "codex": ClientSpec(
        name="codex",
        fmt="toml",
        display_path=r"%USERPROFILE%\.codex\config.toml",
        verified=True,
        source_url="https://developers.openai.com/codex/mcp",
        note="Uses %CODEX_HOME%\\config.toml when CODEX_HOME is set.",
    ),
    "cursor": ClientSpec(
        name="cursor",
        fmt="json",
        display_path=r"%USERPROFILE%\.cursor\mcp.json",
        verified=True,
        source_url="https://docs.cursor.com/context/model-context-protocol",
    ),
    "antigravity": ClientSpec(
        name="antigravity",
        fmt="json",
        display_path=r"%USERPROFILE%\.gemini\config\mcp_config.json",
        verified=True,
        source_url="Antigravity documentation: MCP servers",
    ),
}

# Documented alternative that we deliberately refuse to write automatically.
UNVERIFIED_NOTES: tuple[str, ...] = (
    "Claude Desktop (Microsoft Store/MSIX): virtualized AppData package path is unverified and never auto-written.",
)


class SetupError(ValueError):
    """Structured error raised for unsafe, invalid, or mismatched client config operations."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def is_installed(client: str) -> bool:
    """The client has been used here: its configuration file, or the folder that belongs only to it, exists."""
    try:
        target = resolve_client_path(client)
    except SetupError:
        return False
    return target.is_file() or (client != "claude-code" and target.parent.is_dir())


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_state(path: Path) -> tuple[bytes | None, str]:
    if path.is_symlink() or path.is_junction():
        raise SetupError("NOT_A_FILE", "target config path is a link; edit the real file with --config")
    if not path.exists():
        return None, ABSENT_SHA
    if not path.is_file():
        raise SetupError("NOT_A_FILE", "target config path exists but is not a regular file")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SetupError("UNREADABLE", f"cannot read target config ({type(exc).__name__})") from None
    return raw, _sha256_bytes(raw)


def _display_for(spec: ClientSpec, override: Path | None) -> str:
    if override is not None:
        return f"<custom>/{override.name}"
    if spec.name == "claude-code" and os.environ.get("CLAUDE_CONFIG_DIR"):
        return r"%CLAUDE_CONFIG_DIR%\.claude.json"
    if spec.name == "codex" and os.environ.get("CODEX_HOME"):
        return r"%CODEX_HOME%\config.toml"
    return spec.display_path


def store_claude_present(env: dict[str, str] | None = None) -> bool:
    """A Claude Desktop from the Microsoft Store: Windows may give it its own copy of the settings file."""
    base = (os.environ if env is None else env).get("LOCALAPPDATA")
    try:
        return bool(base) and any((Path(base) / "Packages").glob("Claude_*"))
    except OSError:
        return False


def resolve_client_path(client: str, *, env: dict[str, str] | None = None) -> Path:
    """Resolve the default Windows user-level config path for a supported client."""
    if client not in CLIENTS:
        raise SetupError("UNKNOWN_CLIENT", f"unknown client {client!r}")
    e = os.environ if env is None else env
    home = Path(e.get("USERPROFILE") or Path.home())
    if client == "claude-desktop":
        appdata = e.get("APPDATA")
        if not appdata:
            raise SetupError("MISSING_ENV", "APPDATA is not set")
        return Path(appdata) / "Claude" / "claude_desktop_config.json"
    if client == "claude-code":
        cfg_dir = e.get("CLAUDE_CONFIG_DIR")
        return (Path(cfg_dir) if cfg_dir else home) / ".claude.json"
    if client == "codex":
        codex_home = e.get("CODEX_HOME")
        return (Path(codex_home) if codex_home else home / ".codex") / "config.toml"
    if client == "cursor":
        return home / ".cursor" / "mcp.json"
    if client == "antigravity":
        return home / ".gemini" / "config" / "mcp_config.json"
    raise SetupError("UNKNOWN_CLIENT", f"unknown client {client!r}")


def build_entry(
    repo_root: Path | None = None,
    *,
    python_exe: Path | None = None,
    midi_port: str = DEFAULT_MIDI_PORT,
) -> dict[str, Any]:
    """Build the ``fl-studio`` stdio entry described in the README, section "Register the server in your MCP client"."""
    root = (repo_root or REPO_ROOT).resolve()
    if not midi_port or not isinstance(midi_port, str) or "\n" in midi_port or "\r" in midi_port:
        raise SetupError("INVALID_ARGUMENT", "midi_port must be a non-empty single-line string")
    if python_exe is None:
        venv_win = root / ".venv" / "Scripts" / "python.exe"
        venv_posix = root / ".venv" / "bin" / "python"
        bundled = root / "python" / "python.exe"       # an installed copy (installer/) brings its own Python
        found = next((p for p in (venv_win, venv_posix, bundled) if p.is_file()), None)
        py = found or Path(sys.executable)
    else:
        py = python_exe
    own_python = py.parent == root / "python"           # -s: packages the user installed elsewhere must not replace the bundled ones
    return {
        "command": str(py),
        "args": ["-B", *(["-s"] if own_python else []), "-m", "fl_studio.server"],
        "env": {
            "PYTHONPATH": str(root),
            "FL_BRIDGE_ENABLE_MIDI": "1",
            "FL_BRIDGE_MIDI_PORT": midi_port,
            "FL_BRIDGE_ALLOW_DESKTOP_INPUT": "0",
        },
    }


def configured_port(client: str, config_path: Path | None = None) -> str | None:
    """The MIDI port of the client's present ``fl-studio`` entry, so that setting up again never renames a working port.

    A file that cannot be read raises: guessing the default there could rename the port."""
    raw, _sha = _file_state(config_path if config_path is not None else resolve_client_path(client))
    try:
        text = (raw or b"").removeprefix(b"\xef\xbb\xbf").decode("utf-8")
        servers = json.loads(text)["mcpServers"] if CLIENTS[client].fmt == "json" else tomllib.loads(text)["mcp_servers"]
        port = servers[SERVER_NAME]["env"]["FL_BRIDGE_MIDI_PORT"]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None         # no entry, or a file the patch step refuses with its own message
    return port if isinstance(port, str) and port.strip() and not {"\n", "\r"} & set(port) else None


def _safe_entry_summary(entry: dict[str, Any]) -> dict[str, Any]:
    """Redact host-specific absolute paths when displaying the entry to install."""
    return {
        "command": Path(str(entry["command"])).name,
        "args": list(entry["args"]),
        "env": {
            "PYTHONPATH": "<repo-root>",
            "FL_BRIDGE_ENABLE_MIDI": entry["env"]["FL_BRIDGE_ENABLE_MIDI"],
            "FL_BRIDGE_MIDI_PORT": entry["env"]["FL_BRIDGE_MIDI_PORT"],
            "FL_BRIDGE_ALLOW_DESKTOP_INPUT": entry["env"]["FL_BRIDGE_ALLOW_DESKTOP_INPUT"],
        },
    }


# ------------------------------------------------------------------ JSON span editor

def _skip_ws(text: str, pos: int) -> int:
    n = len(text)
    while pos < n and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _scan_string(text: str, pos: int) -> tuple[str, int]:
    """Parse one JSON string starting at ``text[pos] == '\"'``; return ``(decoded, end_pos)``."""
    end = pos + 1
    n = len(text)
    while end < n:
        ch = text[end]
        if ch == "\\":
            end += 2
            continue
        if ch == '"':
            return json.loads(text[pos : end + 1]), end + 1
        end += 1
    raise SetupError("INVALID_JSON", "unterminated JSON string")


def _scan_value(text: str, pos: int) -> int:
    """Return the index immediately after the JSON value starting at ``pos``."""
    pos = _skip_ws(text, pos)
    if pos >= len(text):
        raise SetupError("INVALID_JSON", "unexpected end of JSON")
    ch = text[pos]
    if ch == '"':
        _, end = _scan_string(text, pos)
        return end
    if ch in "{[":
        close = "}" if ch == "{" else "]"
        depth = 0
        i = pos
        n = len(text)
        while i < n:
            c = text[i]
            if c == '"':
                _, i = _scan_string(text, i)
                continue
            if c == ch:
                depth += 1
            elif c == close:
                depth -= 1
                if depth == 0:
                    return i + 1
            i += 1
        raise SetupError("INVALID_JSON", "unterminated JSON container")
    # Primitive: number, true, false, null
    m = re.match(r"true|false|null|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?", text[pos:])
    if not m:
        raise SetupError("INVALID_JSON", "unexpected JSON token")
    return pos + m.end()


def _object_members(text: str, obj_start: int, obj_end: int) -> list[tuple[str, int, int, int, int]]:
    """Return ``(key, key_start, key_end, val_start, val_end)`` for each direct member of an object."""
    members: list[tuple[str, int, int, int, int]] = []
    pos = _skip_ws(text, obj_start + 1)
    close_pos = obj_end - 1
    while pos < close_pos:
        if text[pos] != '"':
            raise SetupError("INVALID_JSON", "expected JSON object key")
        k_start = pos
        key, k_end = _scan_string(text, pos)
        colon = _skip_ws(text, k_end)
        if colon >= close_pos or text[colon] != ":":
            raise SetupError("INVALID_JSON", "expected ':' in JSON object")
        v_start = _skip_ws(text, colon + 1)
        v_end = _scan_value(text, v_start)
        members.append((key, k_start, k_end, v_start, v_end))
        nxt = _skip_ws(text, v_end)
        if nxt < close_pos and text[nxt] == ",":
            pos = _skip_ws(text, nxt + 1)
            continue
        break
    return members


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _indent_lines(formatted: str, prefix: str, newline: str) -> str:
    lines = formatted.split("\n")
    return newline.join(lines[0:1] + [prefix + line for line in lines[1:]])


def _insert_member_into_object(text: str, obj_start: int, obj_end: int, key: str, value: Any, member_indent: str) -> str:
    newline = _detect_newline(text)
    members = _object_members(text, obj_start, obj_end)
    raw_val = _indent_lines(json.dumps(value, indent=2, ensure_ascii=False), member_indent, newline)
    pair = f'{json.dumps(key)}: {raw_val}'
    close_brace = obj_end - 1
    # Preserve the indentation of the closing brace if it sits on its own line.
    line_start = text.rfind("\n", 0, close_brace)
    close_indent = text[line_start + 1 : close_brace] if line_start != -1 and text[line_start + 1 : close_brace].strip() == "" else ""
    if not members:
        insert = f"{newline}{member_indent}{pair}{newline}{close_indent}"
        return text[: obj_start + 1] + insert + text[close_brace:]
    last_val_end = members[-1][4]
    # Preserve any trailing whitespace/comment-free gap between last value and '}' by replacing only what follows last value.
    between = text[last_val_end:close_brace]
    has_newline = "\n" in between
    if has_newline:
        insertion = f",{newline}{member_indent}{pair}{newline}{close_indent}"
        return text[:last_val_end] + insertion + text[close_brace:]
    insertion = f", {pair}"
    return text[:last_val_end] + insertion + text[close_brace:]


def _plan_json_patch(raw: bytes | None, entry: dict[str, Any], *, replace: bool) -> tuple[str, bytes]:
    """Return ``(action, new_bytes)`` where action is ``create|add|replace|unchanged``."""
    if raw is None:
        text = json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2, ensure_ascii=False) + "\n"
        return "create", text.encode("utf-8")

    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    body = raw[len(bom) :]
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SetupError("INVALID_ENCODING", "config file is not valid UTF-8") from exc
    if not text.strip():                          # some programs leave an empty file; there is nothing in it to keep
        return "add", bom + (json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SetupError("INVALID_JSON", f"config file is not valid JSON: {exc.msg}") from None
    if not isinstance(parsed, dict):
        raise SetupError("UNSUPPORTED_FORMAT", "JSON root must be an object")

    servers = parsed.get("mcpServers")
    if "mcpServers" in parsed and not isinstance(servers, dict):
        raise SetupError("UNSUPPORTED_FORMAT", "'mcpServers' must be a JSON object")

    if isinstance(servers, dict) and SERVER_NAME in servers:
        if servers[SERVER_NAME] == entry:
            return "unchanged", raw
        if not replace:
            raise SetupError("ENTRY_EXISTS", f"a different '{SERVER_NAME}' entry already exists (pass --replace)")

    # Locate exact spans so every unrelated entry and whitespace stays byte-identical.
    root_start = _skip_ws(text, 0)
    root_end = _scan_value(text, root_start)
    root_members = _object_members(text, root_start, root_end)
    mcp_member = next((m for m in root_members if m[0] == "mcpServers"), None)
    newline = _detect_newline(text)

    if mcp_member is None:
        updated = _insert_member_into_object(text, root_start, root_end, "mcpServers", {SERVER_NAME: entry}, "  ")
        action = "add"
    else:
        _, _, _, ms_start, ms_end = mcp_member
        ms_members = _object_members(text, ms_start, ms_end)
        # Reuse existing member indentation when present.
        if ms_members:
            first_k = ms_members[0][1]
            ls = text.rfind("\n", 0, first_k)
            mem_indent = text[ls + 1 : first_k] if ls != -1 and text[ls + 1 : first_k].strip() == "" else "    "
        else:
            mem_indent = "    "
        target = next((m for m in ms_members if m[0] == SERVER_NAME), None)
        if target is None:
            updated = _insert_member_into_object(text, ms_start, ms_end, SERVER_NAME, entry, mem_indent)
            action = "add"
        else:
            _, _, _, val_start, val_end = target
            new_val = _indent_lines(json.dumps(entry, indent=2, ensure_ascii=False), mem_indent, newline)
            updated = text[:val_start] + new_val + text[val_end:]
            action = "replace"

    # Independent re-parse verification: only mcpServers["fl-studio"] may differ.
    check = json.loads(updated)
    expected = json.loads(json.dumps(parsed))
    expected.setdefault("mcpServers", {})[SERVER_NAME] = entry
    if check != expected:
        raise SetupError("VERIFY_FAILED", "patched JSON differs outside mcpServers.fl-studio")
    return action, bom + updated.encode("utf-8")


# ------------------------------------------------------------------ TOML span editor

_TOML_HEADER_RE = re.compile(r"^\[([^\[\]]+)\]\s*(?:#.*)?$")
_TOML_ARRAY_HEADER_RE = re.compile(r"^\[\[([^\[\]]+)\]\]\s*(?:#.*)?$")
_TOML_KEY_SEGMENT_RE = re.compile(r'''"([^"\\]*(?:\\.[^"\\]*)*)"|'([^']*)'|([A-Za-z0-9_-]+)''')


def _split_toml_table_path(expr: str) -> list[str] | None:
    parts: list[str] = []
    pos = 0
    n = len(expr)
    while pos < n:
        while pos < n and expr[pos] in " \t":
            pos += 1
        m = _TOML_KEY_SEGMENT_RE.match(expr, pos)
        if not m:
            return None
        if m.group(1) is not None:
            try:
                parts.append(next(iter(tomllib.loads(f'"{m.group(1)}" = 0'))))
            except tomllib.TOMLDecodeError:
                raise SetupError("UNSUPPORTED_FORMAT", "a TOML table name cannot be read safely") from None
        elif m.group(2) is not None:
            parts.append(m.group(2))
        else:
            parts.append(m.group(3))
        pos = m.end()
        while pos < n and expr[pos] in " \t":
            pos += 1
        if pos == n:
            break
        if expr[pos] != ".":
            return None
        pos += 1
    return parts if parts else None


def _toml_quote_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _format_toml_entry(entry: dict[str, Any], newline: str) -> str:
    lines = [
        f"[mcp_servers.{SERVER_NAME}]",
        f"command = {_toml_quote_str(entry['command'])}",
        "args = [" + ", ".join(_toml_quote_str(a) for a in entry["args"]) + "]",
        "",
        f"[mcp_servers.{SERVER_NAME}.env]",
    ]
    for k, v in entry["env"].items():
        lines.append(f"{k} = {_toml_quote_str(str(v))}")
    return newline.join(lines) + newline


def _toml_table_spans(text: str) -> list[tuple[list[str], int, int]]:
    """Return ``(table_path, start_char, end_char)`` for every ``[...]`` / ``[[...]]`` header in ``text``."""
    lines = text.splitlines(keepends=True)
    headers: list[tuple[list[str], int]] = []
    offset = 0
    in_ml_basic = False
    in_ml_literal = False
    for line in lines:
        stripped = line.strip()
        if not in_ml_basic and not in_ml_literal:
            am = _TOML_ARRAY_HEADER_RE.match(stripped)
            hm = _TOML_HEADER_RE.match(stripped) if not am else None
            if am:
                path = _split_toml_table_path(am.group(1))
                if path is not None:
                    headers.append((path, offset))
            elif hm:
                path = _split_toml_table_path(hm.group(1))
                if path is not None:
                    headers.append((path, offset))
        # Track triple-quoted multiline strings to avoid mistaking content lines for headers.
        i = 0
        while i < len(line):
            if in_ml_basic:
                if line[i] == "\\":
                    i += 2
                    continue
                if line.startswith('"""', i):
                    in_ml_basic = False
                    i += 3
                    continue
            elif in_ml_literal:
                if line.startswith("'''", i):
                    in_ml_literal = False
                    i += 3
                    continue
            else:
                if line[i] == "#":
                    break
                if line.startswith('"""', i):
                    in_ml_basic = True
                    i += 3
                    continue
                if line.startswith("'''", i):
                    in_ml_literal = True
                    i += 3
                    continue
                if line[i] == '"':
                    i += 1
                    while i < len(line):
                        if line[i] == "\\":
                            i += 2
                            continue
                        if line[i] == '"':
                            i += 1
                            break
                        i += 1
                    continue
                if line[i] == "'":
                    i += 1
                    while i < len(line) and line[i] != "'":
                        i += 1
                    i += 1
                    continue
            i += 1
        offset += len(line)

    spans: list[tuple[list[str], int, int]] = []
    for idx, (path, start) in enumerate(headers):
        end = headers[idx + 1][1] if idx + 1 < len(headers) else len(text)
        # blank lines and comments after the last value belong to what follows, not to this table
        for line in reversed(text[start:end].splitlines(keepends=True)[1:]):
            if line.strip() and not line.lstrip().startswith("#"):
                break
            end -= len(line)
        spans.append((path, start, end))
    return spans


def _plan_toml_patch(raw: bytes | None, entry: dict[str, Any], *, replace: bool) -> tuple[str, bytes]:
    """Return ``(action, new_bytes)`` where action is ``create|add|replace|unchanged``."""
    if raw is None:
        return "create", _format_toml_entry(entry, "\n").encode("utf-8")

    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    body = raw[len(bom) :]
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SetupError("INVALID_ENCODING", "config file is not valid UTF-8") from exc
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise SetupError("INVALID_TOML", "config file is not valid TOML") from None

    servers = parsed.get("mcp_servers")
    if "mcp_servers" in parsed and not isinstance(servers, dict):
        raise SetupError("UNSUPPORTED_FORMAT", "'mcp_servers' must be a TOML table")

    target_root = ["mcp_servers", SERVER_NAME]
    target_env = ["mcp_servers", SERVER_NAME, "env"]
    newline = _detect_newline(text)

    if isinstance(servers, dict) and SERVER_NAME in servers:
        if servers[SERVER_NAME] == entry:
            return "unchanged", raw
        if not replace:
            raise SetupError("ENTRY_EXISTS", f"a different '{SERVER_NAME}' entry already exists (pass --replace)")
        spans = _toml_table_spans(text)
        matching = [s for s in spans if len(s[0]) >= 2 and s[0][:2] == target_root]
        if not matching or any(s[0] not in (target_root, target_env) for s in matching):
            raise SetupError(
                "UNSUPPORTED_FORMAT",
                f"existing '{SERVER_NAME}' TOML layout cannot be replaced safely without rewriting other lines",
            )
        # Ensure the matching sections are contiguous, or remove both spans and append cleanly.
        main_spans = [s for s in matching if s[0] == target_root]
        env_spans = [s for s in matching if s[0] == target_env]
        if len(main_spans) != 1 or len(env_spans) > 1:
            raise SetupError("UNSUPPORTED_FORMAT", f"ambiguous '{SERVER_NAME}' TOML section layout")
        block = _format_toml_entry(entry, newline)
        if env_spans and env_spans[0][1] >= main_spans[0][2] and not text[main_spans[0][2] : env_spans[0][1]].strip():
            updated = text[: main_spans[0][1]] + block + text[env_spans[0][2] :]
        elif not env_spans:
            updated = text[: main_spans[0][1]] + block + text[main_spans[0][2] :]
        else:
            # Non-adjacent [mcp_servers.fl-studio] and .env: remove both (highest offset first) and append.
            removed = text
            for _p, s, e in sorted(matching, key=lambda x: x[1], reverse=True):
                removed = removed[:s] + removed[e:]
            sep = "" if (not removed or removed.endswith(newline * 2)) else (newline if removed.endswith(newline) else newline * 2)
            updated = removed + sep + block
        action = "replace"
    else:
        sep = "" if (not text or text.endswith(newline * 2)) else (newline if text.endswith(newline) else newline * 2)
        updated = text + sep + _format_toml_entry(entry, newline)
        action = "add"

    try:
        check = tomllib.loads(updated)
    except tomllib.TOMLDecodeError:
        raise SetupError("UNSUPPORTED_FORMAT", "'mcp_servers' is written in a form that cannot be extended safely") from None
    expected = tomllib.loads(text)
    expected.setdefault("mcp_servers", {})[SERVER_NAME] = entry
    if check != expected:
        raise SetupError("VERIFY_FAILED", "patched TOML differs outside mcp_servers.fl-studio")
    return action, bom + updated.encode("utf-8")


# ------------------------------------------------------------------ Core API

def _plan_patch(spec: ClientSpec, raw: bytes | None, entry: dict[str, Any], *, replace: bool) -> tuple[str, bytes]:
    if spec.fmt == "json":
        return _plan_json_patch(raw, entry, replace=replace)
    if spec.fmt == "toml":
        return _plan_toml_patch(raw, entry, replace=replace)
    raise SetupError("UNSUPPORTED_FORMAT", f"unsupported format {spec.fmt!r}")


def _manifest_path(backup_dir: Path, client: str) -> Path:
    return backup_dir / f"{client}.latest.json"


def _target_id(target: Path) -> str:
    """Which file an undo record belongs to, without storing its path."""
    return _sha256_bytes(os.path.normcase(os.path.abspath(target)).encode("utf-8", "surrogatepass"))


def _open_alone(target: Path) -> BinaryIO:
    """Open an existing file so that no other program can write, replace or delete it until it is closed."""
    if os.name != "nt":
        raise SetupError("UNSUPPORTED_SYSTEM", "client configurations are written only on Windows")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    # GENERIC_READ | GENERIC_WRITE | DELETE; others may only read; OPEN_EXISTING; do not follow a link
    handle = create(str(target), 0x80000000 | 0x40000000 | 0x00010000, 0x1, None, 3, 0x00200000 | 0x80, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise SetupError("FILE_BUSY", "another program uses the config file; close that program and try again")
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY), "r+b", buffering=0)


def _delete_open(stream: BinaryIO) -> None:
    """Delete the file behind an exclusively opened stream: what was checked is what goes."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    mark = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    mark.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    mark.restype = wintypes.BOOL
    flag = ctypes.c_ubyte(1)
    if not mark(msvcrt.get_osfhandle(stream.fileno()), 4, ctypes.byref(flag), 1):
        raise SetupError("WRITE_FAILED", "the config file could not be removed")


def _put(stream: BinaryIO, data: bytes) -> None:
    stream.seek(0)
    view = memoryview(data)
    while view:
        view = view[stream.write(view):]
    stream.truncate(len(data))
    os.fsync(stream.fileno())


def _change(target: Path, data: bytes | None, expected_before_sha: str) -> None:
    """Write ``data`` (None = delete) only if the file is still the one that was read. The check and the change happen
    while no other program can write to the file; a failed write puts the old content back."""
    if expected_before_sha == ABSENT_SHA:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data or b"")
                handle.flush()
                os.fsync(handle.fileno())
            os.rename(tmp_name, target)  # on Windows this refuses when the file has appeared meanwhile
        except FileExistsError:
            raise SetupError("FILE_CHANGED", "the config file appeared meanwhile; nothing written") from None
        finally:
            Path(tmp_name).unlink(missing_ok=True)
        return
    _file_state(target)  # refuses links and anything that is not a plain file
    with _open_alone(target) as stream:
        old = stream.readall()
        if _sha256_bytes(old) != expected_before_sha:
            raise SetupError("FILE_CHANGED", "target config changed before the write; nothing written")
        if data is None:
            _delete_open(stream)
            return
        try:
            _put(stream, data)
        except BaseException:
            _put(stream, old)
            raise


@contextmanager
def _one_at_a_time(backup_dir: Path, client: str) -> Iterator[None]:
    """One write or undo per client at a time, across processes; the lock goes away with its process."""
    import msvcrt

    backup_dir.mkdir(parents=True, exist_ok=True)
    with open(backup_dir / f"{client}.lock", "a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SetupError("BUSY", "another run of this program is changing the same client; try again") from None
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def _cut_short(current: bytes, old: bytes, new: bytes) -> bool:
    """``current`` is what an interrupted write of ``new`` over ``old`` leaves: the start of one, the rest of the other."""
    same = len(os.path.commonprefix([current, new]))
    longest = max(len(old), len(new))
    return len(current) <= longest and any(current == new[:cut] + old[cut:] for cut in range(same, -1, -1))


def _save_new(path: Path, data: bytes) -> None:
    """Write a file of our own completely or not at all."""
    part = path.with_name(path.name + ".part")
    with open(part, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)


def preview_client(
    client: str,
    *,
    config_path: Path | None = None,
    entry: dict[str, Any] | None = None,
    replace: bool = False,
) -> dict[str, Any]:
    """Compute a read-only preview for one client without touching any files."""
    if client not in CLIENTS:
        raise SetupError("UNKNOWN_CLIENT", f"unknown client {client!r}")
    spec = CLIENTS[client]
    target = config_path if config_path is not None else resolve_client_path(client)
    desired = entry if entry is not None else build_entry()
    raw, before_sha = _file_state(target)
    action, new_bytes = _plan_patch(spec, raw, desired, replace=replace)
    return {
        "ok": True,
        "client": client,
        "format": spec.fmt,
        "display_path": _display_for(spec, config_path),
        "verified": spec.verified,
        "source_url": spec.source_url,
        "action": action,
        "before_sha256": before_sha,
        "after_sha256": _sha256_bytes(new_bytes),
        "entry": _safe_entry_summary(desired),
        **({"note": spec.note} if spec.note else {}),
    }


def _apply(
    client: str,
    *,
    config_path: Path | None = None,
    entry: dict[str, Any] | None = None,
    replace: bool = False,
    expected_sha256: str | None = None,
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Write ``fl-studio`` into one client config atomically with backup and change detection."""
    if client not in CLIENTS:
        raise SetupError("UNKNOWN_CLIENT", f"unknown client {client!r}")
    spec = CLIENTS[client]
    if not spec.verified:
        raise SetupError("UNVERIFIED_CLIENT", f"client {client!r} is unverified and cannot be written automatically")
    target = config_path if config_path is not None else resolve_client_path(client)
    desired = entry if entry is not None else build_entry()
    bdir = backup_dir if backup_dir is not None else (REPO_ROOT / DEFAULT_BACKUP_SUBDIR)

    raw, before_sha = _file_state(target)
    if expected_sha256 is not None and before_sha != expected_sha256:
        raise SetupError("FILE_CHANGED", "target config changed since preview; re-run preview before --write")

    action, new_bytes = _plan_patch(spec, raw, desired, replace=replace)
    if action == "unchanged":
        return {
            "ok": True,
            "client": client,
            "display_path": _display_for(spec, config_path),
            "action": "unchanged",
            "before_sha256": before_sha,
            "after_sha256": before_sha,
            "backup_created": False,
        }

    bdir.mkdir(parents=True, exist_ok=True)
    backup_name: str | None = None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if raw is not None:
        backup_name = f"{client}-{stamp}-{before_sha[:8]}.bak"
        backup_file = bdir / backup_name
        _save_new(backup_file, raw)
        _save_new(bdir / f"{client}.pending", new_bytes)  # kept only if the write is interrupted

    after_sha = _sha256_bytes(new_bytes)
    manifest = {
        "client": client,
        "target_id": _target_id(target),
        "display_path": _display_for(spec, config_path),
        "target_sha256_before": before_sha,
        "target_sha256_after": after_sha,
        "created_new": raw is None,
        "backup_name": backup_name,
        "stamp_utc": stamp,
    }
    # The undo record is on disk before the config changes; if nothing changed, the earlier record comes back.
    record = _manifest_path(bdir, client)
    earlier = record.read_bytes() if record.is_file() else None
    _save_new(record, (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
    try:
        _change(target, new_bytes, before_sha)
    except BaseException:
        if earlier is None:
            record.unlink(missing_ok=True)
        else:
            _save_new(record, earlier)
        raise
    (bdir / f"{client}.pending").unlink(missing_ok=True)
    return {
        "ok": True,
        "client": client,
        "display_path": _display_for(spec, config_path),
        "action": action,
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "backup_created": backup_name is not None,
    }


def _undo(
    client: str,
    *,
    config_path: Path | None = None,
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Undo the last ``apply_client`` ONLY if the config file has not changed since that write."""
    if client not in CLIENTS:
        raise SetupError("UNKNOWN_CLIENT", f"unknown client {client!r}")
    spec = CLIENTS[client]
    target = config_path if config_path is not None else resolve_client_path(client)
    bdir = backup_dir if backup_dir is not None else (REPO_ROOT / DEFAULT_BACKUP_SUBDIR)
    mpath = _manifest_path(bdir, client)
    if not mpath.is_file():
        raise SetupError("NO_BACKUP", f"no undo record found for '{client}'")
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SetupError("INVALID_BACKUP", f"cannot read undo record for '{client}': {type(exc).__name__}") from None

    new = manifest.get("created_new") if isinstance(manifest, dict) else None
    texts = ("target_id", "target_sha256_before", "target_sha256_after")
    if not isinstance(new, bool) or manifest.get("client") != client or not all(isinstance(manifest.get(k), str) for k in texts) \
            or new != (manifest["target_sha256_before"] == ABSENT_SHA) or new != (manifest.get("backup_name") is None):
        raise SetupError("INVALID_BACKUP", "the undo record is damaged; nothing changed")
    if manifest["target_id"] != _target_id(target):
        raise SetupError("OTHER_FILE", "the undo record belongs to another config file; nothing changed")

    current, current_sha = _file_state(target)
    pending, kept = bdir / f"{client}.pending", bdir / str(manifest.get("backup_name"))
    interrupted = False
    if current_sha != manifest["target_sha256_after"] and not new and Path(kept.name).name == manifest["backup_name"] \
            and pending.is_file() and kept.is_file():
        after = pending.read_bytes()
        interrupted = _sha256_bytes(after) == manifest["target_sha256_after"] and _cut_short(current or b"", kept.read_bytes(), after)
    if current_sha != manifest["target_sha256_after"] and not interrupted:
        raise SetupError("FILE_CHANGED", "config file was modified after our write; refusing to undo")

    if new:
        _change(target, None, current_sha)
        mpath.unlink()
        return {
            "ok": True,
            "client": client,
            "display_path": _display_for(spec, config_path),
            "action": "removed_created_file",
        }

    backup_name = manifest.get("backup_name")
    if not isinstance(backup_name, str) or Path(backup_name).name != backup_name:
        raise SetupError("INVALID_BACKUP", "undo record references an invalid backup file name")
    backup_file = bdir / backup_name
    if not backup_file.is_file():
        raise SetupError("NO_BACKUP", "backup file is missing")
    backup_bytes = backup_file.read_bytes()
    if _sha256_bytes(backup_bytes) != manifest.get("target_sha256_before"):
        raise SetupError("INVALID_BACKUP", "backup checksum does not match recorded pre-write state")

    _change(target, backup_bytes, current_sha)
    mpath.unlink()
    pending.unlink(missing_ok=True)
    return {
        "ok": True,
        "client": client,
        "display_path": _display_for(spec, config_path),
        "action": "restored",
        "restored_sha256": _sha256_bytes(backup_bytes),
    }


def apply_client(client: str, *, backup_dir: Path | None = None, **options: Any) -> dict[str, Any]:
    """Write ``fl-studio`` into one client config with a backup and change detection (options: see ``_apply``)."""
    if client not in CLIENTS:
        raise SetupError("UNKNOWN_CLIENT", f"unknown client {client!r}")
    folder = backup_dir if backup_dir is not None else REPO_ROOT / DEFAULT_BACKUP_SUBDIR
    with _one_at_a_time(folder, client):
        return _apply(client, backup_dir=folder, **options)


def undo_client(client: str, *, config_path: Path | None = None, backup_dir: Path | None = None) -> dict[str, Any]:
    """Undo the last write of one client; refused when the config has changed since. Also repairs an interrupted write."""
    if client not in CLIENTS:
        raise SetupError("UNKNOWN_CLIENT", f"unknown client {client!r}")
    folder = backup_dir if backup_dir is not None else REPO_ROOT / DEFAULT_BACKUP_SUBDIR
    with _one_at_a_time(folder, client):
        return _undo(client, config_path=config_path, backup_dir=folder)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m fl_studio.client_setup",
        description="Preview, write, or undo the 'fl-studio' MCP entry in local AI clients.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Write the entry (preview only when omitted).")
    mode.add_argument("--undo", action="store_true", help="Restore the last backup if unchanged since --write.")
    parser.add_argument(
        "--client",
        action="append",
        choices=sorted(CLIENTS),
        help="Target client(s); repeat to select several. Default: all supported clients.",
    )
    parser.add_argument("--config", type=Path, help="Override config file path (requires exactly one --client).")
    parser.add_argument("--replace", action="store_true", help="Replace a differing existing 'fl-studio' entry.")
    parser.add_argument("--expect-sha256", help="Refuse --write if target SHA-256 differs (requires one --client).")
    parser.add_argument("--repo", type=Path, help="Repository root for PYTHONPATH and default .venv lookup.")
    parser.add_argument("--python", type=Path, dest="python_exe", help="Explicit Python executable path.")
    parser.add_argument("--midi-port", help=f"Virtual MIDI port name (default: the one already in the entry, else {DEFAULT_MIDI_PORT}).")
    parser.add_argument("--backup-dir", type=Path, help="Directory for backups and undo manifests.")
    parser.add_argument("--json", action="store_true", help="Print JSON output.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    selected = args.client or [name for name in CLIENTS if args.config is not None or is_installed(name)]
    if not selected:
        print("No supported MCP client was found on this computer; name one with --client.")
        return 0
    if args.config is not None and len(selected) != 1:
        print("error: --config requires exactly one --client", file=sys.stderr)
        return 2
    if args.expect_sha256 is not None and len(selected) != 1:
        print("error: --expect-sha256 requires exactly one --client", file=sys.stderr)
        return 2

    results: list[dict[str, Any]] = []
    if not args.undo:
        try:
            build_entry(args.repo, python_exe=args.python_exe, midi_port=DEFAULT_MIDI_PORT if args.midi_port is None else args.midi_port)
        except SetupError as exc:
            print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
            return 1

    from .setup_steps import wanted_port      # the port another assistant already uses: FL is set up for that one
    had_error = False
    for name in selected:
        try:
            if not args.undo:
                port = args.midi_port if args.midi_port is not None else configured_port(name, args.config) or wanted_port()
                entry = build_entry(args.repo, python_exe=args.python_exe, midi_port=port)
            if args.undo:
                res = undo_client(name, config_path=args.config, backup_dir=args.backup_dir)
            elif args.write:
                res = apply_client(
                    name,
                    config_path=args.config,
                    entry=entry,
                    replace=args.replace,
                    expected_sha256=args.expect_sha256,
                    backup_dir=args.backup_dir,
                )
            else:
                res = preview_client(name, config_path=args.config, entry=entry, replace=args.replace)
        except (SetupError, OSError) as exc:
            if isinstance(exc, OSError):
                exc = SetupError("WRITE_FAILED", f"the file system refused ({type(exc).__name__})")
            had_error = True
            res = {
                "ok": False,
                "client": name,
                "display_path": _display_for(CLIENTS[name], args.config),
                "code": exc.code,
                "message": exc.message,
            }
        results.append(res)

    if args.json:
        print(json.dumps({"ok": not had_error, "results": results, "unverified": list(UNVERIFIED_NOTES)}, indent=2))
    else:
        mode_label = "UNDO" if args.undo else ("WRITE" if args.write else "PREVIEW (no files changed)")
        print(f"Mode: {mode_label}")
        for r in results:
            if r["ok"]:
                print(f"  [{r['client']}] {r['action']} -> {r['display_path']}")
            else:
                print(f"  [{r['client']}] REFUSED ({r['code']}) -> {r['display_path']}: {r['message']}")
        if not args.undo and not args.write:
            for note in UNVERIFIED_NOTES:
                print(f"Note: {note}")
    return 1 if had_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
