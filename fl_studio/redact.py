"""Exception texts name files; an error answer must not carry the user's profile or the workspace location."""
from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def paths(text: object, root: Path | None = None) -> str:
    """``text`` with the workspace folder shown as ``<workspace>`` and the home folder as ``~`` (any slash, any case;
    also the doubled backslashes of a quoted path)."""
    out = str(text)
    folders = [(Path(root) if root else None, "<workspace>"), (_ROOT, "<workspace>"), (Path.home(), "~")]
    for folder, label in folders:
        if folder is None or len(folder.parts) < 2:
            continue
        pattern = r"[\\/]+".join(re.escape(part.rstrip("\\/")) for part in folder.parts)
        out = re.sub(pattern, lambda _match: label, out, flags=re.IGNORECASE)
    # short (8.3) profile paths and organisation names in OneDrive folders
    # a whole path segment: names may hold spaces and commas
    out = re.sub(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/'\"\n]+", "~", out, flags=re.IGNORECASE)
    return re.sub(r"OneDrive - [^\\/'\"\n]+", "OneDrive", out, flags=re.IGNORECASE)
