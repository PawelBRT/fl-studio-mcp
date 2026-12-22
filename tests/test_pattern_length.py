"""Pattern length in the FLP (event 164 / 148 in a pattern's property block) and note-less patterns. No FL is started.

Golden tests need the FL-written pair docs/evidence/samples/patlen-*.flp (git-ignored local copies; pattern 6 went from
64 to 32 steps = 1536 -> 768 ticks) and are skipped when absent. docs/FLP-AUTOMATION-EVENTS.md, "Pattern length and the automation lane".
Run: python -B tests/test_pattern_length.py
"""
import copy
import glob
import struct
import unittest

import _paths  # noqa: F401  (puts the repo root on sys.path)
from _paths import PATLEN_AFTER, PATLEN_BEFORE, ROOT, needs_patlen_samples  # noqa: E402
from fl_studio.flp.format import FlpError, Project  # noqa: E402

UNRELATED = {199, 159, 192, 202, 237, 233}   # version stamps, project folder, time stamps, playlist renumbering
BLOCK_IDS = [150, 157, 158, 148, 33, 34, 46, 45, 168, 101, 205, 164, 52, 171, 252, 253]


def fl_files():
    return [Path(p) for p in glob.glob(str(ROOT / "projects" / "**" / "*.flp"), recursive=True)]


from pathlib import Path  # noqa: E402


def block_of(project, pattern):
    (begin, end), = [(b, e) for b, e, number in project._pattern_blocks() if number == pattern]
    return begin, end, project.events[begin:end]


@needs_patlen_samples
class TestGolden(unittest.TestCase):
    def test_reader_on_the_fl_written_files(self):
        self.assertIsNone(Project.parse(PATLEN_BEFORE.read_bytes()).pattern_length(6))
        after = Project.parse(PATLEN_AFTER.read_bytes())
        self.assertEqual(after.pattern_length(6), 768)
        self.assertIsNone(after.pattern_length(1))   # natural length: never stored

    def test_writer_reproduces_the_fl_written_block_at_the_same_position(self):
        project = Project.parse(PATLEN_BEFORE.read_bytes())
        report = project.set_pattern_length(6, 768)
        after = Project.parse(PATLEN_AFTER.read_bytes())
        self.assertEqual(report, {"pattern": 6, "ticks": 768, "block": "inserted", "index": 103})
        self.assertEqual(block_of(project, 6), block_of(after, 6))   # same index, same events, same bytes
        self.assertEqual([eid for eid, _ in block_of(project, 6)[2]], [65] + BLOCK_IDS)

    def test_nothing_else_changes(self):
        before = Project.parse(PATLEN_BEFORE.read_bytes())
        project = Project.parse(PATLEN_BEFORE.read_bytes())
        project.set_pattern_length(6, bars=2)
        after = Project.parse(PATLEN_AFTER.read_bytes())
        self.assertEqual([e for e in project.events if e[0] not in UNRELATED],
                         [e for e in after.events if e[0] not in UNRELATED])
        begin, end, _ = block_of(project, 6)
        rest = project.events[:begin] + project.events[end:]
        self.assertEqual(rest, before.events)                       # removing the block gives the untouched file
        self.assertEqual(Project.parse(project.serialize()).events, project.events)

    def test_update_changes_only_164_and_the_length_word_of_148(self):
        project = Project.parse(PATLEN_AFTER.read_bytes())
        _, _, old = block_of(project, 6)
        self.assertEqual(project.set_pattern_length(6, 1152)["block"], "updated")
        _, _, new = block_of(project, 6)
        changed = [(a[0], a[1], b[1]) for a, b in zip(old, new) if a != b]
        self.assertEqual(changed, [(148, struct.pack("<HH", 768, 1536), struct.pack("<HH", 1152, 1536)),
                                   (164, struct.pack("<I", 768), struct.pack("<I", 1152))])
        self.assertEqual(project.pattern_length(6), 1152)

    def test_block_order_follows_the_pattern_number(self):
        project = Project.parse(PATLEN_AFTER.read_bytes())
        project.set_pattern_length(3, 384)
        project.set_pattern_length(8, 96)
        self.assertEqual([number for _, _, number in project._pattern_blocks()], [3, 6, 8])
        self.assertEqual([project.pattern_length(n) for n in (3, 6, 8)], [384, 768, 96])
        self.assertEqual(Project.parse(project.serialize()).events, project.events)

    def test_name_goes_right_after_the_header(self):
        project = Project.parse(PATLEN_BEFORE.read_bytes())
        project.set_pattern_length(6, 768, name="Automation")
        _, _, events = block_of(project, 6)
        self.assertEqual([eid for eid, _ in events], [65, 193] + BLOCK_IDS)
        self.assertEqual(events[1][1].decode("utf-16-le"), "Automation\x00")

    def test_refusals_change_nothing(self):
        project = Project.parse(PATLEN_BEFORE.read_bytes())
        snapshot = copy.deepcopy(project.events)
        bad = [dict(pattern=6), dict(pattern=6, ticks=768, bars=2), dict(pattern=6, ticks=0), dict(pattern=6, ticks=100),
               dict(pattern=6, ticks=65536 + 24), dict(pattern=6, ticks=True), dict(pattern=6, ticks=768.0),
               dict(pattern=6, bars=0), dict(pattern=6, bars=1.5), dict(pattern=99, ticks=768),
               dict(pattern=6, ticks=768, name=""), dict(pattern=6, ticks=768, name="a\x00b"),
               dict(pattern=6, ticks=768, name="x" * 65)]
        for kwargs in bad:
            with self.assertRaises(FlpError, msg=kwargs):
                project.set_pattern_length(**kwargs)
            self.assertEqual(project.events, snapshot, kwargs)

    def test_incomplete_block_is_not_guessed(self):
        project = Project.parse(PATLEN_AFTER.read_bytes())
        begin, end, _ = block_of(project, 6)
        del project.events[next(k for k in range(begin, end) if project.events[k][0] == 164)]
        snapshot = copy.deepcopy(project.events)
        with self.assertRaises(FlpError):
            project.set_pattern_length(6, 384)
        self.assertEqual(project.events, snapshot)
        self.assertIsNone(project.pattern_length(6))


@needs_patlen_samples
class TestNotelessPattern(unittest.TestCase):
    def test_empty_pattern_is_a_bare_header_and_survives_a_roundtrip(self):
        project = Project.parse(PATLEN_BEFORE.read_bytes())
        before = copy.deepcopy(project.events)
        number = project.add_empty_pattern()
        self.assertEqual(number, 10)
        self.assertEqual(project.patterns()[10], [])
        self.assertEqual(len(project.events), len(before) + 1)
        self.assertEqual(sum(eid == 224 for eid, _ in project.events), sum(eid == 224 for eid, _ in before))
        again = Project.parse(project.serialize())
        self.assertEqual(again.events, project.events)
        self.assertEqual(again.patterns()[10], [])
        with self.assertRaises(FlpError):
            project.add_empty_pattern(10)

    def test_automation_and_length_on_the_empty_pattern(self):
        project = Project.parse(PATLEN_BEFORE.read_bytes())
        number = project.add_empty_pattern()
        project.set_pattern_length(number, 3072, name="Automation")
        project.add_automation_events(0x71801FC0, 12800, [(0, 12800), (1536, 3200)], pattern=number)
        found = project.automation_events()["recorded"]
        self.assertEqual([(r["pattern"], r["tick"], r["value"]) for r in found], [(10, 0, 12800), (10, 1536, 3200)])
        self.assertEqual(project.pattern_length(number), 3072)
        self.assertEqual(Project.parse(project.serialize()).events, project.events)


class TestAllFlWrittenFiles(unittest.TestCase):
    """Every FL-written FLP under projects/ (read-only): the property block layout and the length rule."""

    def test_block_layout_is_the_same_in_every_file(self):
        seen = 0
        for path in fl_files():
            try:
                project = Project.parse(path.read_bytes())
            except FlpError:
                continue
            for begin, end, number in project._pattern_blocks():
                ids = [eid for eid, _ in project.events[begin + 1:end] if eid != 193]
                if ids != BLOCK_IDS:
                    continue   # only blocks written like the golden one (an arrangement block has 205 "marker" etc.)
                seen += 1
                values = {eid: v for eid, v in project.events[begin + 1:end]}
                ticks = struct.unpack("<I", values[164])[0]
                self.assertEqual(struct.unpack("<HH", values[148]), (ticks, 1536), (path.name, number))
                self.assertEqual(ticks % (project.ppq // 4), 0)
                score = project.patterns().get(number, [])
                span = max((n.position + n.length for n in score), default=0)
                self.assertGreaterEqual(ticks, min(span, ticks), (path.name, number))
        if not seen:
            self.skipTest("no FL-written file with a pattern property block under projects/")

    def test_named_block_of_a_default_length_pattern_is_reproduced(self):
        """live-trial2: pattern 1 'Pattern 1', length 1536 (the natural 4 bars), block between the first two channels."""
        for path in fl_files():
            if path.name != "live-trial2-scratch_2.flp":
                continue
            fl = Project.parse(path.read_bytes())
            begin, end, original = block_of(fl, 1)
            built = Project.parse(path.read_bytes())
            del built.events[begin:end]
            self.assertIsNone(built.pattern_length(1))
            built.set_pattern_length(1, 1536, name="Pattern 1")
            self.assertEqual(built.events, fl.events)
            return
        self.skipTest("live-trial2-scratch_2.flp is not available")


if __name__ == "__main__":
    unittest.main()
