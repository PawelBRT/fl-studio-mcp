"""docs/COVERAGE.md carries a table generated from the registry; it must be regenerated when the registry changes."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import importlib.util
import unittest

from _paths import ROOT


def _generator():
    spec = importlib.util.spec_from_file_location("gen_coverage", ROOT / "scripts" / "gen_coverage.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestCoverageDoc(unittest.TestCase):
    def test_pasted_table_is_up_to_date(self):
        gen = _generator()
        text = gen.DOC.read_text(encoding="utf-8")
        self.assertEqual(gen.current_block(text), gen.block(),
                         "docs/COVERAGE.md is stale: run python scripts/gen_coverage.py --write")

    def test_table_covers_every_operation_and_marks_the_documented_ones(self):
        from fl_studio import registry
        gen = _generator()
        rows = gen.table().splitlines()[2:]
        self.assertEqual(len(rows), len(registry.operations()))
        refused = [row for row in rows if "| no |" in row]
        self.assertEqual(len(refused), 4)
        self.assertTrue(all(row.rstrip().rstrip("|").rstrip() and not row.endswith("|  |") for row in refused))
        summary = gen.summary()
        self.assertEqual(summary["documented"], 4)
        self.assertIn(f"{summary['operations']} operations", gen.DOC.read_text(encoding="utf-8"))
        self.assertIn(f"{summary['native_test']} with `native_test` evidence", gen.DOC.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
