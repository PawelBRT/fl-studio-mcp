"""The owner's switch: may the server bring FL's window to the front to copy and clear Playlist clips? python scripts/fl_front_switch.py on|off|status"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fl_studio import write  # noqa: E402
from fl_studio.providers import fl_front  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("on", "off", "status"):
        print(__doc__)
        return 2
    if argv[0] != "status":
        with write.mutation_lock(ROOT / "state", 30):       # never in the middle of an operation
            fl_front.set_switch(ROOT / "state", argv[0] == "on")
    print("bring FL to the front:", "on" if fl_front.switched_on(ROOT / "state") else "off")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
