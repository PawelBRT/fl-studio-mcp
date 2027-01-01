"""A plain automation clip to copy from, so that ``new_automation_clips`` needs no project that holds one.

``data/automation_channel.json`` is the channel as FL Studio saves it with no changes. The file made of it lies in
``projects/_prepared`` and is made again when it is missing or another one."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .flp.format import Project

NAME = "Automation"
FILE = Path("projects/_prepared/automation-donor.flp")
DATA = Path(__file__).resolve().parent / "data" / "automation_channel.json"
DONOR_KEYS = {"donor_flp", "donor_channel", "expected_donor_channel_name"}


def _bytes() -> bytes:
    rows = json.loads(DATA.read_text(encoding="utf-8"))["events"]
    events = [(event, (NAME + "\x00").encode("utf-16-le") if event == 203 else bytes.fromhex(value)) for event, value in rows]
    return Project(0, 1, 96, events).serialize()


def donor(root: Path) -> dict:
    """The fields that name the donor, as ``new_automation_clips`` takes them."""
    path, data = root / FILE, _bytes()
    if not path.is_file() or path.read_bytes() != data:
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = path.with_suffix(f".{os.getpid()}.tmp")
        fresh.write_bytes(data)
        os.replace(fresh, path)
    return {"donor_flp": FILE.as_posix(), "donor_channel": 0, "expected_donor_channel_name": NAME}


def expand(request: object, root: Path) -> object:
    """Entries of ``new_automation_clips`` without any donor field get the plain one; everything else stays for the later checks."""
    rows = request.get("new_automation_clips") if isinstance(request, dict) else None
    if not isinstance(rows, list) or not any(isinstance(row, dict) and not DONOR_KEYS & set(row) for row in rows):
        return request
    fields = donor(root)
    return {**request, "new_automation_clips": [{**row, **fields} if isinstance(row, dict) and not DONOR_KEYS & set(row) else row for row in rows]}
