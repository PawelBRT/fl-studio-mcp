"""Is there a newer release? One question a day to the public GitHub page of this project, only while the switch in the window is on.

The question carries no name, project or number of this computer; GitHub sees the address it comes from, as with any web page. Nothing is downloaded or installed: the window and ``guide`` only say so."""
from __future__ import annotations

import json
import re
import ssl
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

from . import __version__
from .control import store as st

LATEST = "https://api.github.com/repos/PawelBRT/fl-studio-mcp/releases/latest"
PAGE = "https://github.com/PawelBRT/fl-studio-mcp/releases/latest"          # always this address, never one from the answer
EVERY_S, AGAIN_S, TIMEOUT_S, MAX_BYTES = 24 * 3600, 3600, 6, 2_000_000


def _numbers(version: object) -> tuple[int, ...] | None:
    found = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", version) if isinstance(version, str) else None
    return tuple(int(part) for part in found.groups()) if found else None


def _trust() -> ssl.SSLContext:
    """Windows itself judges the certificate (``truststore`` comes with the MCP package): a fresh Windows fetches some root
    certificates only when it is asked this way, and plain Python would refuse GitHub there."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return ssl.create_default_context()


def ask() -> str | None:
    """The newest released version, or None when GitHub cannot be reached or answers something else."""
    request = urllib.request.Request(LATEST, headers={"User-Agent": "fl-studio-mcp", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S, context=_trust()) as answer:
            version = json.loads(answer.read(MAX_BYTES)).get("tag_name")
    except (OSError, ValueError, AttributeError, RecursionError):
        return None
    return version.lstrip("v") if _numbers(version) else None


def newer(root: Path, current: str = __version__) -> str | None:
    """What the last look found, when it is newer than this program and the user wants to know."""
    store = st.Store(root)
    version = store.update_seen().get("version")
    if store.updates_on() and _numbers(version) and _numbers(current) and _numbers(version) > _numbers(current):
        return version
    return None


def look(root: Path, *, asked: Callable[[], str | None] = ask, now: Callable[[], float] = time.time) -> str | None:
    """Ask at most once a day (an hour after a failure), remember the answer, give a newer version or None."""
    store = st.Store(root)
    if not store.updates_on():
        return None
    seen, moment = store.update_seen(), now()
    due = seen.get("next")
    if not isinstance(due, (int, float)) or moment >= due or due > moment + 2 * EVERY_S:      # the clock was set back: ask
        version = asked()
        store.save_update_seen({"version": version or seen.get("version"), "next": moment + (EVERY_S if version else AGAIN_S)})
    return newer(root)


def in_background(root: Path) -> None:
    """For the server: never delays or breaks its start."""
    def run() -> None:
        try:
            look(root)
        except Exception:  # noqa: BLE001 - a notice is never worth an error
            pass
    threading.Thread(target=run, name="updates", daemon=True).start()


def notice(root: Path) -> dict:
    """For ``guide``: what the assistant may tell the user."""
    try:
        version = newer(root)
    except Exception:  # noqa: BLE001
        return {}
    return {"update": {"version": version, "page": PAGE, "tell_the_user": f"Version {version} is ready; this is {__version__}. The installer from that page goes over the old "
                       "version and keeps settings and projects; FL Studio and this program are started again afterwards. Only the user installs it."}} if version else {}
