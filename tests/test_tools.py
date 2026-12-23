"""Tests for fl_studio.tools and the server's tool list. No FL, no MCP transport."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import asyncio
import json
import shutil
import tempfile
import unittest
import wave
from datetime import datetime, timezone
from pathlib import Path

from fl_studio import server, tools
from _paths import HAS_M1, M1_PLAN, TEMPLATE_FLP, needs_m1, needs_template
from test_pipeline import FakeRenderer, np

ALL_OK = {"always": lambda: True, "fl_closed": lambda: True, "fl_running": lambda: False,
          "render_backend_importable": lambda: True, "bridge_importable": lambda: True}
FL_RUNS = ALL_OK | {"fl_closed": lambda: False}
STAMP = lambda: datetime(2026, 11, 13, 8, 5, 9, tzinfo=timezone.utc)  # noqa: E731


class ToolCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        # The m1 plan is read only by tests that need it (they are skipped without it).
        self.plan = json.loads(M1_PLAN.read_text(encoding="utf-8")) if HAS_M1 else None

    def put_template(self):
        target = self.root / "projects" / "rhythm-techno-01" / TEMPLATE_FLP.name
        target.parent.mkdir(parents=True)
        shutil.copy(TEMPLATE_FLP, target)


class _NoLatchWriter:
    def latch(self):
        return None


class TestSlug(unittest.TestCase):
    def test_slug_rules(self):
        self.assertEqual(tools.slugify("Hello, World! 01"), "hello-world-01")
        self.assertEqual(tools.slugify("!!!"), "run")
        self.assertEqual(tools.slugify(None), "run")
        self.assertEqual(len(tools.slugify("a" * 100)), 40)
        self.assertFalse(tools.slugify("a" * 39 + " b").endswith("-"))


class TestSimpleTools(ToolCase):
    def test_capabilities(self):
        result = tools.capabilities(predicates=ALL_OK, writer=_NoLatchWriter())
        json.dumps(result)
        self.assertTrue(result["ok"])
        by_tool = {entry["tool"]: entry for entry in result["tools"]}
        self.assertIn("music.run", by_tool["music_run"]["operations"])
        self.assertEqual(len(by_tool["fl_state"]["operations"]), 28)
        self.assertEqual(by_tool["fl_state"]["usable_now"], 0)  # ALL_OK: FL closed
        self.assertEqual(result["write_latch"], {"present": False})
        rows = {row["name"]: row for row in tools.capabilities(tool="fl_state", predicates=ALL_OK)["operations"]}
        self.assertEqual(rows["project"]["command"], "project.info")
        self.assertEqual(rows["project"]["unmet"], ["fl_running"])
        live = tools.capabilities(predicates=ALL_OK | {"fl_running": lambda: True}, writer=_NoLatchWriter())
        self.assertEqual({e["tool"]: e for e in live["tools"]}["fl_state"]["blocked"], [])

    @needs_template
    @needs_m1
    def test_validate_ok_and_errors(self):
        good = tools.music_validate(self.plan)
        self.assertEqual((good["ok"], good["errors"]), (True, []))
        bad = tools.music_validate(dict(self.plan, bpm=-1))
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["errors"])
        self.assertEqual(tools.music_validate(dict(self.plan, template="../evil"))["errors"][0]["code"], "TEMPLATE_MISMATCH")
        self.assertEqual(tools.music_validate(dict(self.plan, template="nope"))["errors"][0]["code"], "TEMPLATE_MISSING")
        self.assertFalse(tools.music_validate("not a plan")["ok"])

    def test_kb(self):
        found = tools.kb("search", "groove")
        self.assertTrue(found["ok"])
        self.assertTrue(found["results"])
        self.assertTrue(tools.kb("read", found["results"][0]["path"])["ok"])
        for result in (tools.kb("read", "../AGENTS.md"), tools.kb("search", "  "), tools.kb("write", "x")):
            self.assertFalse(result["ok"])
            self.assertIn("code", result)


@unittest.skipIf(np is None, "numpy not installed")
class TestMeasureTool(ToolCase):
    def write_wav(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(8000)
            handle.writeframes(b"\x00\x00" * 8000)

    def test_inside_workspace(self):
        self.write_wav(self.root / "a" / "x.wav")
        result = tools.music_measure("a/x.wav", 120.0, 1, root=self.root)
        self.assertTrue(result["ok"], result)
        self.assertIn("measurement", result)

    def test_path_escape_is_refused(self):
        outside = self.root.parent / "outside.wav"
        for path in ("../outside.wav", str(outside), "a/../../outside.wav"):
            result = tools.music_measure(path, 120.0, 1, root=self.root)
            self.assertEqual(result["code"], "PATH_OUTSIDE_WORKSPACE", path)

    def test_missing_file_and_bad_input(self):
        self.assertEqual(tools.music_measure("nope.wav", 120.0, 1, root=self.root)["code"], "FILE_NOT_FOUND")
        self.write_wav(self.root / "x.wav")
        self.assertEqual(tools.music_measure("x.wav", -5.0, 1, root=self.root)["code"], "INVALID_ARGUMENT")
        self.assertEqual(tools.music_measure("x.wav", 120.0, 0, root=self.root)["code"], "INVALID_ARGUMENT")
        self.assertEqual(tools.music_measure("", 120.0, 1, root=self.root)["code"], "INVALID_ARGUMENT")


@unittest.skipIf(np is None, "numpy not installed")
class TestMusicRun(ToolCase):
    def test_refused_when_fl_runs(self):
        renderer = FakeRenderer(self.plan)
        result = tools.music_run(self.plan, root=self.root, renderer=renderer,
                                 fl_running=lambda: False, predicates=FL_RUNS, now=STAMP)
        self.assertEqual((result["ok"], result["code"], result["unmet"]), (False, "NO_ROUTE", ["fl_closed"]))
        self.assertEqual(renderer.calls, [])
        self.assertFalse((self.root / "projects").exists())

    @needs_template
    @needs_m1
    def test_run_directory_and_record(self):
        self.put_template()
        renderer = FakeRenderer(self.plan)
        result = tools.music_run(self.plan, root=self.root, renderer=renderer,
                                 fl_running=lambda: False, predicates=ALL_OK, now=STAMP)
        self.assertTrue(result["ok"], result)
        run_dir = Path(result["run_dir"])
        title_slug = tools.slugify(self.plan["title"])
        self.assertEqual(run_dir, self.root / "projects" / "_runs" / f"{title_slug}-20261113T080509")
        self.assertRegex(run_dir.name, r"^[a-z0-9-]{1,40}-\d{8}T\d{6}$")
        self.assertEqual(json.loads((run_dir / "plan.json").read_text(encoding="utf-8")), self.plan)
        self.assertTrue((run_dir / "run.json").is_file())
        self.assertEqual(result["record"]["status"], "ok")
        self.assertEqual(renderer.calls, ["mix.flp"])
        json.dumps(result)

    @needs_template
    @needs_m1
    def test_same_second_gets_a_new_directory(self):
        self.put_template()
        kwargs = dict(root=self.root, fl_running=lambda: False, predicates=ALL_OK, now=STAMP)
        first = tools.music_run(self.plan, renderer=FakeRenderer(self.plan), **kwargs)
        second = tools.music_run(self.plan, renderer=FakeRenderer(self.plan), **kwargs)
        self.assertNotEqual(first["run_dir"], second["run_dir"])
        self.assertTrue(second["ok"], second)

    @needs_template
    @needs_m1
    def test_rejected_plan_is_reported_not_raised(self):
        self.put_template()
        result = tools.music_run(dict(self.plan, bpm=-1), root=self.root, renderer=FakeRenderer(self.plan),
                                 fl_running=lambda: False, predicates=ALL_OK, now=STAMP)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "rejected")

    def test_non_object_plan(self):
        result = tools.music_run([], root=self.root, predicates=ALL_OK)
        self.assertEqual(result["code"], "INVALID_PLAN")


class TestServer(unittest.TestCase):
    def test_tool_names_registered(self):
        names = {tool.name for tool in asyncio.run(server.build_server().list_tools())}
        self.assertEqual(names, {"capabilities", "music_validate", "music_run", "music_measure", "kb", "fl_state",
                         "samples_find", "audio_prepare", "fl_write_mode", "fl_set", "fl_patterns", "fl_transport",
                         "fl_save_version", "fl_write_ack", "gopher_ask", "flp", "plan_check", "audio_analyze",
                         "fl_open_project", "fl_edit_project", "sound_bank", "fl_save_project", "project_render",
                         "fl_apply"})

    def test_new_file_tools_annotations(self):
        listed = {tool.name: tool for tool in asyncio.run(server.build_server().list_tools())}
        self.assertTrue(listed["samples_find"].annotations.read_only_hint)
        self.assertFalse(listed["audio_prepare"].annotations.read_only_hint)
        self.assertFalse(listed["audio_prepare"].annotations.destructive_hint)
        self.assertEqual(listed["audio_prepare"].input_schema["required"], ["request"])

    def test_d2_tools_take_one_request_object(self):
        listed = {tool.name: tool for tool in asyncio.run(server.build_server().list_tools())}
        for name in ("gopher_ask", "flp", "plan_check", "audio_analyze"):
            self.assertEqual(listed[name].input_schema["required"], ["request"], name)
        self.assertTrue(listed["plan_check"].annotations.read_only_hint)
        self.assertTrue(listed["audio_analyze"].annotations.read_only_hint)
        self.assertFalse(listed["flp"].annotations.read_only_hint)  # build writes a new file
        self.assertFalse(listed["flp"].annotations.destructive_hint)
        self.assertTrue(listed["gopher_ask"].annotations.destructive_hint)
        self.assertIn("gopher_ask", server.INSTRUCTIONS)

    def test_fl_state_is_read_only_and_documented(self):
        listed = {tool.name: tool for tool in asyncio.run(server.build_server().list_tools())}
        annotations = listed["fl_state"].annotations
        self.assertTrue(annotations.read_only_hint)
        self.assertFalse(annotations.destructive_hint)
        self.assertEqual(listed["fl_state"].input_schema["required"], ["scope"])
        self.assertIn("fl_state", server.INSTRUCTIONS)
        self.assertIn("PostFader", server.INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()
