"""Put the repository root on sys.path, and describe the user's project files for skipping.

``projects/`` holds the user's music and is not in git, so a clean checkout has no template FLP and
no m1 plan. Tests that need them use the ``needs_*`` decorators below: they are skipped with a reason
when the file is missing and run unchanged when it exists.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEMPLATE_FLP = ROOT / "projects" / "rhythm-techno-01" / "Rhythm-Techno-Extended-v4-hook-fixed.flp"
M1_PLAN = ROOT / "projects" / "m1-eight-bars" / "music-plan.json"
M1_GOLDEN = ROOT / "projects" / "m1-eight-bars" / "r3" / "plan.json"

HAS_TEMPLATE = TEMPLATE_FLP.is_file()
HAS_M1 = M1_PLAN.is_file()
HAS_M1_GOLDEN = M1_GOLDEN.is_file()

_NOT_IN_GIT = "projects/ is the user's music and is not in git"

# Skip decorators: they apply to a test method or to a class (and so to its subclasses).
needs_template = unittest.skipUnless(
    HAS_TEMPLATE, f"needs template FLP {TEMPLATE_FLP.relative_to(ROOT).as_posix()} ({_NOT_IN_GIT})")
needs_m1 = unittest.skipUnless(
    HAS_M1, f"needs m1 plan {M1_PLAN.relative_to(ROOT).as_posix()} ({_NOT_IN_GIT})")
needs_m1_golden = unittest.skipUnless(
    HAS_M1_GOLDEN, f"needs m1 golden plan {M1_GOLDEN.relative_to(ROOT).as_posix()} ({_NOT_IN_GIT})")

PATLEN_BEFORE = ROOT / "docs" / "evidence" / "samples" / "patlen-before-20261115.flp"
PATLEN_AFTER = ROOT / "docs" / "evidence" / "samples" / "patlen-after-20261115.flp"
needs_patlen_samples = unittest.skipUnless(
    PATLEN_BEFORE.is_file() and PATLEN_AFTER.is_file(),
    "needs the FL-written pattern-length samples (docs/evidence/samples, git-ignored)")
