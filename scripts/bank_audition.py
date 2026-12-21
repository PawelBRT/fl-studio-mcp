"""Audition sounds of ``sounds/bank.json`` with the REAL renderer and write the listening sheet. FL must be CLOSED.

Usage:
    python scripts/bank_audition.py --untested [--limit N]     sounds with no audition and no verdict yet
    python scripts/bank_audition.py --ids ID [ID ...]          these sounds
    python scripts/bank_audition.py --untested --dry-run       only print the ids that would be auditioned

One render per sound (about 20-40 s each), sequentially; a failed sound is recorded and the batch goes on, a render in
an unknown state stops it. Output: projects/_bank/ (runs, previews, LISTEN-<date>.md, GROUP-<role>-<date>.*) and the
auditions in sounds/bank.json. Measurements are not an audition: the owner listens and answers with numbers.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fl_studio.bank import audition, store  # noqa: E402


def select_ids(data: dict, ids: list[str] | None, untested: bool, limit: int | None) -> list[str]:
    """The ids to audition, in bank order for ``--untested`` (no audition yet, verdict untested) or as given."""
    if ids:
        chosen = list(dict.fromkeys(ids))
    else:
        chosen = [entry["id"] for entry in data["sounds"]
                  if untested and entry["verdict"]["status"] == "untested" and not entry["auditions"]]
    return chosen[:limit] if limit else chosen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audition sounds of the bank (FL must be closed).")
    parser.add_argument("--ids", nargs="+")
    parser.add_argument("--untested", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not args.ids and not args.untested:
        parser.error("give --ids or --untested")
    data = store.load(store.default_path(ROOT))
    ids = select_ids(data, args.ids, args.untested, args.limit)
    print(f"{len(ids)} sounds: {', '.join(ids)}")
    if args.dry_run or not ids:
        return 0
    try:
        result = audition.audition_batch(ids, root=ROOT)
    except store.BankError as exc:
        print(f"refused: {exc.code}: {exc.message}")
        return 3
    for row in result["results"]:
        print(f"  {row['nr']:>2} {'ok    ' if row['ok'] else 'FAILED'} {row['id']} {row['preview'] or row.get('error_code', '')}")
    print(f"sheet: {result['sheet']}")
    for group in result["groups"]:
        print(f"group {group['role']}: {group['file']}")
    if result["stopped"]:
        print(result["stopped"])
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
