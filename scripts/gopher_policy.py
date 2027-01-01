"""Owner's switch for Gopher approvals (state/gopher/policy.json). Not an MCP tool.

Usage:
  python scripts/gopher_policy.py on [note]    # allow `gopher_ask approve` for allowlisted prompts
  python scripts/gopher_policy.py off
  python scripts/gopher_policy.py status
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fl_studio.providers import gopher  # noqa: E402


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    if command in ("on", "off"):
        note = " ".join(argv[2:]) or ""
        print(json.dumps(gopher.set_approval_policy(command == "on", note), ensure_ascii=False))
        return 0
    if command == "status":
        print(json.dumps(gopher.approval_policy(), ensure_ascii=False))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
