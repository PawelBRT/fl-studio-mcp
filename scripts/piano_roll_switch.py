"""The owner's switch for ``fl_set notes.edit``, which presses Ctrl+Alt+Y inside FL: python scripts/piano_roll_switch.py on|off|status"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fl_studio import piano_roll, write  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("on", "off", "status"):
        print(__doc__)
        return 2
    if argv[0] != "status":
        with write.mutation_lock(ROOT / "state", 30):       # never while an edit is running
            piano_roll.set_switch(ROOT / "state", argv[0] == "on")
            desk = piano_roll.default_desk()
            desk.tidy()
            if argv[0] == "on" or desk.script.exists():
                desk.write(None)
    print("notes.edit:", "on" if piano_roll.switched_on(ROOT / "state") else "off")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
