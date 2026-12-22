"""Size limits of the capabilities tool (real registry) and of the result guards (synthetic payloads)."""
import collections
import _paths  # noqa: F401  (puts the repo root on sys.path)
import json
import unittest

from fl_studio import capability_view as cv, knowledge, limits, registry, tools

NONE_OK = {name: (lambda: False) for name in registry.DEFAULT_PREDICATES}  # worst case: everything blocked
ALL_OK = {name: (lambda: True) for name in registry.DEFAULT_PREDICATES}
TOOLS = sorted({op.tool for op in registry.operations()})


class _Writer:
    def __init__(self, latch=None):
        self._latch = latch

    def latch(self):
        return self._latch


def caps(predicates=NONE_OK, writer=None, **kwargs):
    return tools.capabilities(predicates=predicates, writer=writer or _Writer(), **kwargs)


class TestSizes(unittest.TestCase):
    def test_overview_limit(self):
        for predicates in (NONE_OK, ALL_OK):
            self.assertLess(len(json.dumps(caps(predicates), indent=None)), cv.OVERVIEW_MAX)

    def test_every_tool_view_limit(self):
        for predicates in (NONE_OK, ALL_OK):
            for tool in TOOLS:
                result = caps(predicates, tool=tool)
                self.assertTrue(result["ok"], tool)
                self.assertLess(len(json.dumps(result, indent=None)), cv.TOOL_VIEW_MAX, tool)

    def test_every_operation_view_is_modest(self):
        for op in registry.operations():
            result = caps(operation=op.name)
            self.assertTrue(result["ok"], op.name)
            self.assertLess(len(json.dumps(result, indent=None)), 8000, op.name)


class TestModes(unittest.TestCase):
    def test_overview_content(self):
        result = caps(ALL_OK, _Writer({"latch_id": "x", "receipt": {"secret": 1}}))
        self.assertEqual(sorted(e["tool"] for e in result["tools"]), TOOLS)
        self.assertEqual(result["write_latch"], {"present": True})  # no receipt in the overview
        self.assertNotIn("secret", json.dumps(result))
        self.assertIn("fl_running", result["predicates"])
        self.assertIn("capabilities(tool=...)", result["how_to"])
        for entry in result["tools"]:
            self.assertEqual(entry["usable_now"] + len(entry["blocked"]), len(entry["operations"]))
        fl_set = next(e for e in caps(NONE_OK)["tools"] if e["tool"] == "fl_set")
        self.assertEqual(fl_set["usable_now"], 0)
        self.assertIn("unmet", fl_set["blocked"][0])

    def test_tool_view_rows(self):
        rows = {row["name"]: row for row in caps(ALL_OK, tool="fl_set")["operations"]}
        row = rows["mixer.volume_db"]
        self.assertEqual(row["command"], "mixer.set_volume_db")
        self.assertEqual(row["evidence"], "native_test")
        self.assertTrue(row["available"])
        self.assertIn("session_fingerprint", row["guards"])
        self.assertEqual(sorted(row["args"]["required"]), ["track", "volume_db"])
        self.assertIn("tolerance_db", row["args"]["optional"])
        self.assertNotIn("max", json.dumps(row["args"]))  # names only, no ranges
        self.assertNotIn("unmet", row)
        self.assertIn("channel.solo_safe", rows)
        blocked = caps(NONE_OK, tool="fl_set")["operations"][0]
        self.assertFalse(blocked["available"])
        self.assertTrue(blocked["unmet"])

    def test_operation_view_short_and_full_name(self):
        short = caps(ALL_OK, operation="mixer.volume_db")
        full = caps(ALL_OK, operation="fl.write.mixer.volume_db")
        self.assertEqual(short, full)
        item = short["operation"]
        self.assertEqual(item["args"]["volume_db"]["max"], 6.0)
        self.assertIn("guards", item)
        self.assertIn("before_checks", item)
        self.assertIn("proof", item)
        self.assertEqual(item["verify"]["read"]["command"], "mixer.track")
        self.assertEqual(item["evidence"]["live_proof"]["date"], "2026-11-13")
        self.assertTrue(item["routes"][0]["available"])
        self.assertEqual(caps(operation="music.run")["operation"]["tool"], "music_run")

    def test_errors(self):
        self.assertEqual(caps(operation="nope")["code"], "UNKNOWN_OPERATION")
        self.assertIn("mixer.volume_db", caps(operation="nope", tool="fl_set")["operations"])
        unknown_tool = caps(tool="nope")
        self.assertEqual((unknown_tool["ok"], unknown_tool["code"]), (False, "UNKNOWN_TOOL"))
        self.assertIn("fl_set", unknown_tool["tools"])
        refused = caps(detail=True)
        self.assertEqual(refused["code"], "DETAIL_NEEDS_FILTER")
        self.assertLess(len(json.dumps(refused)), 1000)
        self.assertTrue(caps(detail=True, tool="kb")["ok"])
        self.assertEqual(caps(tool=5)["code"], "INVALID_ARGUMENT")
        self.assertEqual(caps(tool="fl_set", operation="music.run")["code"], "UNKNOWN_OPERATION")


class TestLimits(unittest.TestCase):
    def test_small_result_untouched(self):
        result = {"ok": True, "result": {"a": [1, 2]}}
        self.assertIs(limits.limit(result, 20000, "h", field="result"), result)

    def test_large_list_is_truncated_visibly(self):
        result = {"ok": True, "scope": "playlist", "session": {"fp": "x"},
                  "result": {"command": "playlist.list", "track_count": 500,
                             "tracks": [{"index": i, "name": f"Track {i}", "pad": "x" * 100} for i in range(500)]}}
        out = limits.limit(result, 5000, "narrow it", field="result")
        self.assertLessEqual(limits.size(out), 5000)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["total_chars"], limits.size(result))
        self.assertEqual(out["hint"], "narrow it")
        self.assertEqual(out["session"], {"fp": "x"})
        tracks = out["result"]["tracks"]
        self.assertEqual(tracks["length"], 500)
        self.assertEqual(tracks["omitted"], 500 - len(tracks["first"]))
        self.assertGreater(len(tracks["first"]), 5)
        self.assertEqual(tracks["first"][0]["index"], 0)
        self.assertEqual(out["result"]["track_count"], 500)

    def test_long_string_cut_with_marker(self):
        out = limits.limit({"ok": True, "action": "reply", "text": "y" * 50000}, 2000, "h", keep=("ok", "action"))
        self.assertTrue(out["truncated"])
        self.assertIn("[+", out["text"])
        self.assertLessEqual(limits.size(out), 2600)

    def test_max_chars_validation(self):
        for bad in (0, 999, 200001, "5000", True, None, 1.5):
            self.assertIsNotNone(limits.check_max_chars(bad), bad)
        self.assertIsNone(limits.check_max_chars(20000))


class _Bridge:
    def __init__(self, payload):
        self.payload = payload

    def read(self, command, args):
        return {"result": self.payload, "session": {"fingerprint": "f"}}


class TestToolGuards(unittest.TestCase):
    PREDICATES = {"always": lambda: True, "fl_running": lambda: True, "bridge_importable": lambda: True,
                  "loopcloud_catalogue_present": lambda: True, "gopher_backend_available": lambda: True}

    def test_fl_state_large_and_small(self):
        big = {"command": "playlist.list", "tracks": [{"i": i, "name": "t" * 120} for i in range(500)]}
        out = tools.fl_state("playlist", bridge=_Bridge(big), predicates=self.PREDICATES)
        self.assertTrue(out["ok"] and out["truncated"])
        self.assertLessEqual(limits.size(out), 20000)
        self.assertIn("no narrowing args", out["hint"])
        wide = tools.fl_state("playlist", max_chars=200000, bridge=_Bridge(big), predicates=self.PREDICATES)
        self.assertNotIn("truncated", wide)
        small = tools.fl_state("playlist", bridge=_Bridge({"tracks": []}), predicates=self.PREDICATES)
        self.assertNotIn("truncated", small)
        self.assertEqual(tools.fl_state("playlist", max_chars=5, predicates=self.PREDICATES)["code"], "INVALID_ARGUMENT")

    def test_internal_callers_get_the_whole_reply_with_max_chars_none(self):
        """Regression (live 2026-11-15): internal signature checks pass max_chars=None and must never get a view."""
        big = {"command": "playlist.list", "track_count": 500,
               "tracks": [{"track": i, "name": "t" * 100} for i in range(500)]}
        self.assertGreater(limits.size(big), 55_000)
        whole = tools.fl_state("playlist", None, None, bridge=_Bridge(big), predicates=self.PREDICATES)
        self.assertTrue(whole["ok"])
        self.assertNotIn("truncated", whole)
        self.assertEqual(whole["result"], big)
        # the same call with the default limit is a view: the two outcomes are what the bug was about
        cut = tools.fl_state("playlist", None, bridge=_Bridge(big), predicates=self.PREDICATES)
        self.assertTrue(cut["truncated"])
        self.assertNotIsInstance(cut["result"]["tracks"], list)

    def test_the_mcp_tool_cannot_pass_none_and_always_passes_an_int(self):
        import asyncio
        from unittest import mock
        from fl_studio import server
        mcp = server.build_server()
        listed = {t.name: t for t in asyncio.run(mcp.list_tools())}
        spec = listed["fl_state"].input_schema["properties"]["max_chars"]
        self.assertEqual(spec["type"], "integer")
        self.assertNotIn("anyOf", spec)
        with mock.patch.object(tools, "fl_state", return_value={"ok": True}) as inner:
            asyncio.run(mcp.call_tool("fl_state", {"scope": "project"}))
            self.assertEqual(inner.call_args.args, ("project", None, 20000))
            inner.reset_mock()
            with self.assertRaises(Exception):
                asyncio.run(mcp.call_tool("fl_state", {"scope": "project", "max_chars": None}))
            inner.assert_not_called()

    def test_fl_state_hint_names_real_args(self):
        big = {"tracks": [{"i": i, "name": "t" * 120} for i in range(500)]}
        out = tools.fl_state("mixer_track", {"track": 1}, bridge=_Bridge(big), predicates=self.PREDICATES, max_chars=3000)
        self.assertTrue(out["truncated"])
        self.assertIn("track", out["hint"])

    def test_samples_find_cap(self):
        rows = [{"id": i, "name": "s" * 200} for i in range(50)]

        class Catalogue:
            def search(self, **kwargs):
                return {"count": 50, "results": rows}

        out = tools.samples_find({"action": "find", "query": "kick", "max_chars": 3000}, catalogue=Catalogue(),
                                 predicates=self.PREDICATES)
        self.assertTrue(out["truncated"])
        self.assertGreater(out["result"]["results"]["omitted"], 0)
        self.assertEqual(tools.samples_find({"action": "find", "max_chars": 3})["code"], "INVALID_ARGUMENT")

    def test_kb_paging(self):
        first = tools.kb("read", "README.md", 0, 1000)
        self.assertTrue(first["ok"])
        if first["truncated"]:
            self.assertEqual(len(first["content"]), 1000)
            second = tools.kb("read", "README.md", first["next_offset"], 1000)
            self.assertEqual(second["offset"], 1000)
            self.assertNotEqual(first["content"], second["content"])
        self.assertFalse(tools.kb("read", "README.md", -1)["ok"])
        self.assertFalse(tools.kb("read", "README.md", 0, 0)["ok"])
        self.assertLessEqual(len(tools.kb("read", "README.md")["content"]), knowledge.DEFAULT_PAGE)

    def test_gopher_reply_cap(self):
        class Panel:
            def reply(self, **kwargs):
                return {"ok": True, "text": "z" * 60000}

        out = tools.gopher_ask({"action": "reply", "max_chars": 4000}, panel=Panel(), predicates=self.PREDICATES)
        self.assertTrue(out["truncated"])
        self.assertLessEqual(limits.size(out), 4600)
        self.assertIn("[+", out["text"])


class TestPredicatesAreEvaluatedOnce(unittest.TestCase):
    def test_one_answer_asks_each_condition_once(self):
        calls = collections.Counter()

        def counted(name, value):
            def check():
                calls[name] += 1
                return value
            return check

        predicates = {name: counted(name, True) for name in registry.DEFAULT_PREDICATES}
        for arguments in ({}, {"tool": "fl_set"}, {"tool": "gopher_ask"}):
            calls.clear()
            self.assertTrue(cv.capabilities(predicates=predicates, **arguments)["ok"])
            self.assertTrue(calls)
            self.assertEqual(max(calls.values()), 1, (arguments, calls))


if __name__ == "__main__":
    unittest.main()
