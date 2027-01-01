"""Refuses network paths in the arguments of a tool before anything touches them.

Windows signs in to ``\\\\server\\share`` as soon as a program looks at such a path, so a text that talks an assistant into opening one could
send the user's credentials to a stranger's server. Allowed are only the folders the user has set up (workspace, sample and preset folders).
"""
from __future__ import annotations

import ntpath
import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

NETWORK = re.compile(r"\s*[\\/]{2,}[^\\/\s]")
FREE_TEXT = frozenset({"message", "note", "quote", "query", "query_or_id", "details", "title", "text", "words"})
SETTINGS = ("FL_EXTRA_SAMPLE_ROOTS", "FL_EXTRA_PRESET_ROOTS", "FL_LOOPCLOUD_HOME", "FL_FACTORY_DATA_ROOT", "FL_STUDIO_USER_DATA_DIR", "FL_STUDIO_PATH",
            "LOOPCLOUD_MCP_LIBRARY", "LOOPCLOUD_MCP_EXTRA_ROOTS")


def _plain(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path.strip()))


def allowed_roots(workspace: Path) -> list[str]:
    """Network folders the user has named in the settings of the server, or in which it stands."""
    named = [str(workspace)] + [part for name in SETTINGS for part in os.environ.get(name, "").split(os.pathsep)]
    return [_plain(text) for text in named if NETWORK.match(text)]


def network_path(value: Any, allowed: Iterable[str] = (), key: str = "") -> str | None:
    """The name of the argument that holds a network path outside ``allowed``, or None."""
    if isinstance(value, dict):
        rows = [(item, str(name)) for name, item in value.items()] + [(name, key) for name in value if isinstance(name, str)]
    elif isinstance(value, (list, tuple)):
        rows = [(item, key) for item in value]
    elif isinstance(value, str) and key not in FREE_TEXT and NETWORK.match(value):
        plain = _plain(value)
        return None if any(plain == root or plain.startswith(root.rstrip("\\") + "\\") for root in allowed) else key or "argument"
    else:
        return None
    return next((found for item, name in rows if (found := network_path(item, allowed, name))), None)


def refusal(arguments: dict[str, Any], workspace: Path) -> dict[str, Any] | None:
    found = network_path(arguments, allowed_roots(workspace))
    return None if found is None else {
        "ok": False, "code": "NETWORK_PATH_REFUSED", "path": found,
        "message": f"{found}: a network path (\\\\server\\...) is not opened. Copy the file into the workspace, or the user adds its folder to FL_EXTRA_SAMPLE_ROOTS"}
