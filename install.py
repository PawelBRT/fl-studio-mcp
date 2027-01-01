"""Guided installation: ``py install.py``. Asks before every step; ``--check`` only shows what is missing.

1. creates ``.venv`` and installs the packages of requirements.txt (downloads them from PyPI);
2. copies the bridge script into FL Studio's user folder (a different older copy is kept as a backup);
3. adds the ``fl-studio`` entry to the MCP clients found on this computer (shows them first, keeps a backup);
4. checks the result and says what is left for you: FFmpeg, the virtual MIDI port and FL's MIDI settings.

Undo step 3: ``.venv\\Scripts\\python.exe -m fl_studio.client_setup --undo``. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"


def run(*args: str) -> int:
    print("  > " + " ".join(["python", *args]), flush=True)
    return subprocess.call([str(PYTHON), *args], cwd=ROOT)


def agreed(question: str) -> bool:
    try:
        return input(f"\n{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def fl_is_open() -> bool | None:
    """None when it cannot be told."""
    try:
        listed = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    names = {line.split(",")[0].strip('"').lower() for line in listed.stdout.splitlines()}
    return bool(names & {"fl64.exe", "fl.exe"}) if listed.returncode == 0 and len(names) > 5 else None


def packages() -> bool:
    if not agreed("1/3 Create .venv and download the required Python packages from PyPI?"):
        return PYTHON.is_file()
    if not PYTHON.is_file() and subprocess.call([sys.executable, "-m", "venv", str(ROOT / ".venv")]) != 0:
        print("  .venv could not be created.")
        return False
    return run("-m", "pip", "install", "--disable-pip-version-check", "-r", "requirements.txt") == 0


def bridge() -> bool:
    if not agreed("2/3 Copy the bridge script into FL Studio's user folder?"):
        return True
    if fl_is_open() is not False:
        print("  Skipped: close FL Studio, then run install.py again.")
        return False
    return run("-m", "fl_studio.bridge.install") == 0


def clients() -> bool:
    print("\n3/3 MCP clients found on this computer:", flush=True)
    tool = [str(PYTHON), "-B", "-m", "fl_studio.client_setup"]
    seen = subprocess.run([*tool, "--json"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    try:
        rows = json.loads(seen.stdout)["results"]
    except (ValueError, KeyError):
        print("  " + (seen.stdout.strip() or "The clients could not be checked."))
        return seen.returncode == 0
    for row in rows:
        print(f"  {row['client']}: " + (row["action"] if row["ok"] else "left as it is, " + row["message"]) + f" ({row['display_path']})")
    todo = [row for row in rows if row["ok"] and row["action"] != "unchanged"]
    if not todo or not agreed("Add the fl-studio entry to: " + ", ".join(row["client"] for row in todo) + "? Close these programs first."):
        return True
    # exactly the clients shown above, and only if their files are still the ones shown
    return all([run("-B", "-m", "fl_studio.client_setup", "--write", "--client", row["client"], "--expect-sha256", row["before_sha256"]) == 0
                for row in todo])


def main() -> int:
    parser = argparse.ArgumentParser(description="Install Selekta MCP Studio FL Community step by step; asks before every step.")
    parser.add_argument("--check", action="store_true", help="only show what is ready and what is missing")
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info < (3, 12):
        print("Selekta MCP Studio FL Community needs Windows and Python 3.12 or newer.")
        return 1
    failed = []
    if not args.check:
        if not packages():
            print("\nStopped: without the packages the next steps cannot run.")
            return 1
        failed = [name for name, step in (("bridge script", bridge), ("MCP clients", clients)) if not step()]
    if not PYTHON.is_file():
        print("Nothing is installed yet: run  py install.py")
        return 1
    print("\nState of this computer:", flush=True)
    code = run("-B", "-m", "fl_studio.doctor")
    print("\nLeft for you: the virtual MIDI port named Selekta MCP Studio FL Community (for example in loopMIDI; an installation that already has a port keeps its old name), FL's Options > MIDI settings and FFmpeg: README.md. "
          "Then restart your MCP client.")
    if failed:
        print("\nNOT finished: " + ", ".join(failed) + ". See the messages above.")
    return code or (1 if failed else 0)


if __name__ == "__main__":
    sys.exit(main())
