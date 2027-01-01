"""The logic behind the "First steps" tab and the Windows uninstaller, without any window.

``python -m fl_studio.setup_steps close-window`` asks the running settings window to end itself;
``python -m fl_studio.setup_steps remove-entries`` takes this folder's ``fl-studio`` entry out of the assistants.
``state`` only reads: no MIDI port is opened and FL is not contacted. Standard library only, apart from the MIDI port list.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from . import client_setup, diagnose
from .bridge import host_config, install
from .control import store, texts

ROOT = Path(__file__).resolve().parents[1]
STEPS = ("port", "bridge", "fl_midi", "assistants", "restart")
WINDOW_OPEN = 3                                          # exit code; 1 is any failure of Python itself
OPENING_STEPS = ("port", "bridge", "assistants")         # while one of these is not done, the window opens on the tab
LOOPMIDI_URL = "https://www.tobias-erichsen.de/software/loopmidi.html"
_UNREADABLE = (client_setup.SetupError, OSError, ValueError, AttributeError, RecursionError)


class StepError(Exception):
    """A refused step: ``code`` picks the sentence the window shows."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


# ------------------------------------------------------------------ the five steps

def wanted_port() -> str:
    """The port name an assistant's entry already has, else the default one."""
    for client in client_setup.CLIENTS:
        with contextlib.suppress(client_setup.SetupError, OSError):
            port = client_setup.configured_port(client)
            if port:
                return port
    return client_setup.DEFAULT_MIDI_PORT


def _plain(name: str) -> str:
    return re.sub(r" \d+$", "", name).casefold()          # rtmidi adds the position of the port


def _port_exists(port: str, list_ports: Callable) -> bool:
    inputs, outputs = list_ports()
    try:
        host_config.match_midi_port(port, inputs, direction="input")
        host_config.match_midi_port(port, outputs, direction="output")
    except host_config.MidiPortMatchError:
        return False
    return True


def user_data_override(root: Path) -> str | None:
    """FL's data folder as saved in the settings window; the environment wins, as for the server."""
    if os.environ.get("FL_STUDIO_USER_DATA_DIR"):
        return None
    return store.load_settings(Path(root) / "state").get("FL_STUDIO_USER_DATA_DIR")


def _bridge_current(root: Path) -> bool:
    target = install.target_path(user_data_override(root))
    if not target.is_file():
        return False
    expected = install.expected_bridge_deployment()[0]
    return target.read_bytes().replace(b"\r\n", b"\n") == expected.replace(b"\r\n", b"\n")


def _fl_has_port(port: str, fl_ports: Callable, list_ports: Callable) -> bool:
    """Only FL's inputs with the bridge script can be read (as diagnose does); the output cannot."""
    rows = fl_ports()
    with contextlib.suppress(Exception):                 # ports that are gone must not count as sharing a number
        here = {_plain(name) for name in list_ports()[0]}
        rows = [(name, number) for name, number in rows if _plain(name) in here]
    mine = [number for name, number in rows if _plain(port) in _plain(name)]
    return bool(mine) and all([number for _name, number in rows].count(one) == 1 for one in mine)


def _entry(client: str) -> dict | None:
    """The client's ``fl-studio`` entry; raises when its file cannot be judged."""
    return _entry_in(client, client_setup._file_state(client_setup.resolve_client_path(client))[0])


def _entry_in(client: str, raw: bytes | None) -> dict | None:
    text = (raw or b"").removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    if not text.strip():
        return None
    if client_setup.CLIENTS[client].fmt == "json":
        servers = json.loads(text).get("mcpServers", {})
    else:
        servers = tomllib.loads(text).get("mcp_servers", {})
    entry = servers.get(client_setup.SERVER_NAME)
    return entry if isinstance(entry, dict) else None


def _inside(path: object, root: Path) -> bool:
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    base = os.path.normcase(os.path.realpath(root)).rstrip(os.sep) + os.sep
    return os.path.normcase(os.path.realpath(path)).startswith(base)


def _serves(entry: dict, root: Path) -> bool:
    """The entry runs the server of this folder: its Python is in it, or its PYTHONPATH is it."""
    env = entry.get("env")
    where = env.get("PYTHONPATH") if isinstance(env, dict) else None
    same = isinstance(where, str) and os.path.normcase(os.path.realpath(where)) == os.path.normcase(os.path.realpath(root))
    return same or _inside(entry.get("command"), root)


def _registered(root: Path) -> bool | None:
    unsure = False
    for client in client_setup.CLIENTS:
        try:
            entry = _entry(client)
        except _UNREADABLE:
            unsure = True
            continue
        if entry and _serves(entry, root):
            return True
    return None if unsure else False


def sentence(language: str, step: str, done: bool | None, port: str) -> str:
    kind = "unknown" if step == "restart" else {True: "done", False: "todo", None: "unknown"}[done]
    return texts.text(language, f"step_{step}_{kind}", port=port, url=LOOPMIDI_URL)


def state(root: Path, *, list_ports: Callable | None = None, fl_ports: Callable | None = None) -> list[dict]:
    """The ordered steps: ``{"step", "done", "port", "text"}``; ``done`` is None when it cannot be told. Never raises."""
    ports, port = list_ports or diagnose._list_ports, wanted_port()
    probes = {
        "port": lambda: _port_exists(port, ports), "bridge": lambda: _bridge_current(root),
        "fl_midi": lambda: _fl_has_port(port, fl_ports or diagnose._fl_ports, ports), "assistants": lambda: _registered(root),
    }
    rows = []
    for step in STEPS:
        try:
            done = probes[step]() if step in probes else None
        except Exception:  # noqa: BLE001 - one check must never stop the others
            done = None
        rows.append({"step": step, "done": done, "port": port, "text": sentence("en", step, done, port)})
    return rows


def needs_attention(rows: list[dict]) -> bool:
    return any(row["done"] is False for row in rows if row["step"] in OPENING_STEPS)


def install_bridge(root: Path, *, fl_running: Callable[[], bool] | None = None, deploy: Callable | None = None) -> dict:
    """``fl_studio.bridge.install.deploy``, refused while FL runs (any doubt counts as running)."""
    if fl_running is None:
        from .providers.render import fl_is_running as fl_running
    if fl_running():
        raise StepError("fl_running")
    try:
        return (deploy or install.deploy)(user_data_override(root))
    except (install.BridgeInstallError, host_config.HostConfigurationError, OSError) as exc:
        raise StepError("bridge", str(exc)) from None


# ------------------------------------------------------------------ for the uninstaller

def _without_entry(fmt: str, raw: bytes) -> bytes:
    """The file without ``fl-studio``; every other byte stays. Refused when that cannot be proved."""
    cs, name = client_setup, client_setup.SERVER_NAME
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    text = raw[len(bom):].decode("utf-8")
    unsafe = cs.SetupError("UNSUPPORTED_FORMAT", f"the '{name}' entry cannot be removed safely; remove it by hand")
    if fmt == "json":
        expected = json.loads(text)
        del expected["mcpServers"][name]
        start = cs._skip_ws(text, 0)
        outer = cs._object_members(text, start, cs._scan_value(text, start))
        servers = next((m for m in outer if m[0] == "mcpServers"), None)
        if servers is None:
            raise unsafe
        members = cs._object_members(text, servers[3], servers[4])
        at = next((i for i, m in enumerate(members) if m[0] == name), None)
        if at is None:
            raise unsafe
        if at + 1 < len(members):
            cut = members[at][1], members[at + 1][1]
        elif at:
            cut = members[at - 1][4], members[at][4]
        else:
            cut = servers[3] + 1, servers[4] - 1
        updated = text[:cut[0]] + text[cut[1]:]
        if json.loads(updated) != expected:
            raise unsafe
    else:
        expected = tomllib.loads(text)
        del expected["mcp_servers"][name]
        updated = text
        for path, begin, end in reversed(cs._toml_table_spans(text)):
            if path[:2] == ["mcp_servers", name]:
                updated = updated[:begin] + updated[end:]
        check = tomllib.loads(updated)
        for data in (check, expected):
            if not data.get("mcp_servers", True):
                del data["mcp_servers"]
        if check != expected:
            raise unsafe
    return bom + updated.encode("utf-8")


def _remove(client: str, root: Path, backup_dir: Path) -> bool:
    """Backup and undo record as client_setup writes them, so that its ``--undo`` brings the entry back."""
    cs = client_setup
    target = cs.resolve_client_path(client)
    with cs._one_at_a_time(backup_dir, client):
        raw, before = cs._file_state(target)
        entry = _entry_in(client, raw)                  # judged on the very bytes that are changed
        if entry is None or not _inside(entry.get("command"), root):
            return False
        new = _without_entry(cs.CLIENTS[client].fmt, raw)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = f"{client}-{stamp}-{before[:8]}.bak"
        pending, record = backup_dir / f"{client}.pending", cs._manifest_path(backup_dir, client)
        cs._save_new(backup_dir / backup, raw)
        cs._save_new(pending, new)
        earlier = record.read_bytes() if record.is_file() else None
        manifest = {"client": client, "target_id": cs._target_id(target), "display_path": cs.CLIENTS[client].display_path,
                    "target_sha256_before": before, "target_sha256_after": cs._sha256_bytes(new), "created_new": False,
                    "backup_name": backup, "stamp_utc": stamp}
        cs._save_new(record, (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
        try:
            cs._change(target, new, before)
        except BaseException:
            if earlier is None:
                record.unlink(missing_ok=True)
            else:
                cs._save_new(record, earlier)
            raise
        pending.unlink(missing_ok=True)
    return True


def remove_entries(root: Path, clients: Iterable[str]) -> list[dict]:
    """Removes ``fl-studio`` only where its command points into ``root``. One row per client, never raises for a file."""
    rows = []
    for client in clients:
        row = {"client": client, "ok": True, "action": "kept", "message": ""}
        try:
            entry = _entry(client)
            if entry is not None and _inside(entry.get("command"), root) \
                    and _remove(client, Path(root), Path(root) / client_setup.DEFAULT_BACKUP_SUBDIR):
                row["action"] = "removed"
        except _UNREADABLE as exc:
            row.update(ok=False, action="refused", message=getattr(exc, "message", type(exc).__name__))
        rows.append(row)
    return rows


def close_window(root: Path, wait_s: float = 30.0) -> bool:
    """True when no settings window runs (any more). It stays open when the user keeps unsaved text."""
    from .control.__main__ import take_lock

    control = Path(root) / "state" / "control"
    if not (control / "window.lock").exists():
        return True
    request = control / "quit.request"

    def free() -> bool:
        handle = take_lock(control)
        if handle is None:
            return False
        handle.close()
        return True

    closed = free()
    if not closed:
        request.write_text("quit", encoding="utf-8")
        end = time.monotonic() + wait_s
        while not closed and time.monotonic() < end:
            time.sleep(0.25)
            closed = free()
    request.unlink(missing_ok=True)             # left over, it would close the next window at once
    return closed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m fl_studio.setup_steps", description="Helpers of the installer.")
    parser.add_argument("command", choices=("close-window", "remove-entries"))
    command = parser.parse_args(argv).command
    if command == "close-window":
        return 0 if close_window(ROOT) else WINDOW_OPEN
    rows = remove_entries(ROOT, client_setup.CLIENTS)
    for row in rows:
        print(f"[{row['client']}] {row['action']} {row['message']}".rstrip())
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
