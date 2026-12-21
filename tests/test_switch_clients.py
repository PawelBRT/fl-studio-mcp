"""scripts/switch_clients.py with temporary config files: no real client config is read or written."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from _paths import ROOT

_spec = importlib.util.spec_from_file_location("switch_clients", ROOT / "scripts" / "switch_clients.py")
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)

FAKE_ROOT = Path("C:/fake/repo")


def claude_text(servers) -> str:
    return json.dumps({"theme": "x", "mcpServers": servers})


def toml_text(extra: str = "") -> str:
    return "model = 'm'\n\n[mcp_servers.studio]\ncommand = 'old.exe'\n\n[mcp_servers.studio.env]\nA = '1'\n\n" + extra


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.claude = self.dir / "claude_desktop_config.json"
        self.codex = self.dir / "config.toml"

    def run_action(self, action, now="20261114-100000"):
        return sc.run(action, self.claude, self.codex, FAKE_ROOT, now)

    def backups(self, path):
        return sorted(p.name for p in path.parent.glob(path.name + ".before-fl-studio-*"))


class TestApply(Base):
    def test_first_switch_backs_up_and_sets_the_desired_entry(self):
        self.claude.write_text(claude_text({"studio": {"command": "x"}, "other": {"command": "y"}}), encoding="utf-8")
        self.codex.write_text(toml_text(), encoding="utf-8")
        self.run_action("apply")
        servers = json.loads(self.claude.read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(sorted(servers), ["fl-studio", "other"])
        self.assertEqual(servers["fl-studio"], sc.desired(FAKE_ROOT))
        self.assertEqual(servers["fl-studio"]["env"]["PYTHONPATH"], str(FAKE_ROOT))
        self.assertEqual(self.backups(self.claude), ["claude_desktop_config.json.before-fl-studio-20261114-100000"])
        self.assertEqual(sc.codex_state(self.codex, FAKE_ROOT), (False, True))
        self.assertEqual(len(self.backups(self.codex)), 1)

    def test_current_entry_is_left_alone_without_a_new_backup(self):
        self.claude.write_text(claude_text({}), encoding="utf-8")
        self.codex.write_text("model = 'm'\n", encoding="utf-8")
        self.run_action("apply")
        before = self.claude.read_text(encoding="utf-8")
        lines = self.run_action("apply", now="20261114-110000")
        self.assertTrue(all("already up to date" in line for line in lines), lines)
        self.assertEqual(self.claude.read_text(encoding="utf-8"), before)
        self.assertEqual(len(self.backups(self.claude)), 1)
        self.assertEqual(len(self.backups(self.codex)), 1)

    def test_a_differing_entry_is_rewritten_with_an_update_backup(self):
        stale = {"command": "old-python.exe", "args": ["-m", "fl_studio.server"], "env": {"PYTHONPATH": "a;b"}}
        self.claude.write_text(claude_text({"fl-studio": stale}), encoding="utf-8")
        self.codex.write_text("model = 'm'\n\n[mcp_servers.fl-studio]\ncommand = 'old'\nargs = ['-m', 'fl_studio.server']\n",
                              encoding="utf-8")
        self.run_action("apply")
        self.assertEqual(json.loads(self.claude.read_text(encoding="utf-8"))["mcpServers"]["fl-studio"],
                         sc.desired(FAKE_ROOT))
        self.assertEqual(sc.codex_state(self.codex, FAKE_ROOT), (False, True))
        self.assertEqual(self.backups(self.claude), ["claude_desktop_config.json.before-fl-studio-update-20261114-100000"])
        self.assertEqual(self.backups(self.codex), ["config.toml.before-fl-studio-update-20261114-100000"])

    def test_a_changed_env_value_counts_as_different(self):
        entry = sc.desired(FAKE_ROOT)
        entry["env"]["FL_BRIDGE_ALLOW_DESKTOP_INPUT"] = "1"
        self.claude.write_text(claude_text({"fl-studio": entry}), encoding="utf-8")
        self.assertEqual(sc.claude_state(self.claude, FAKE_ROOT), (False, False))

    def test_codex_rewrite_keeps_other_tables(self):
        self.codex.write_text(toml_text("[mcp_servers.keep]\ncommand = 'k'\n"), encoding="utf-8")
        sc.apply_codex(self.codex, FAKE_ROOT)
        import tomllib
        data = tomllib.loads(self.codex.read_text(encoding="utf-8"))
        self.assertEqual(sorted(data["mcp_servers"]), ["fl-studio", "keep"])
        self.assertEqual(data["model"], "m")

    def test_missing_configs_are_skipped(self):
        lines = sc.run("apply", None, None, FAKE_ROOT)
        self.assertTrue(all("not found" in line for line in lines))


class TestRollback(Base):
    def test_rollback_restores_the_original_not_the_update_backup(self):
        original = claude_text({"studio": {"command": "x"}})
        self.claude.write_text(original, encoding="utf-8")
        self.codex.write_text(toml_text(), encoding="utf-8")
        original_toml = self.codex.read_text(encoding="utf-8")
        self.run_action("apply", now="20261114-100000")
        servers = json.loads(self.claude.read_text(encoding="utf-8"))
        servers["mcpServers"]["fl-studio"]["env"]["PYTHONPATH"] = "stale"
        self.claude.write_text(json.dumps(servers), encoding="utf-8")
        self.run_action("apply", now="20261114-120000")
        self.assertEqual(len(self.backups(self.claude)), 2)
        self.run_action("rollback")
        self.assertEqual(self.claude.read_text(encoding="utf-8"), original)
        self.assertEqual(self.codex.read_text(encoding="utf-8"), original_toml)

    def test_rollback_without_backup_changes_nothing(self):
        self.claude.write_text("{}", encoding="utf-8")
        lines = sc.run("rollback", self.claude, None, FAKE_ROOT)
        self.assertIn("no backup", lines[0])
        self.assertEqual(self.claude.read_text(encoding="utf-8"), "{}")


class TestStatus(Base):
    def test_status_reports_without_writing(self):
        self.claude.write_text(claude_text({"studio": {}}), encoding="utf-8")
        lines = sc.run("status", self.claude, None, FAKE_ROOT)
        self.assertIn("old entries True", lines[0])
        self.assertEqual(self.backups(self.claude), [])


if __name__ == "__main__":
    unittest.main()
