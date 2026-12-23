"""Tests for fl_studio.registry: selection, unmet predicates, evidence threshold, describe."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import json
import unittest

from fl_studio import registry

ALL_OK = {"always": lambda: True, "fl_closed": lambda: True, "fl_running": lambda: False,
          "render_backend_importable": lambda: True, "bridge_importable": lambda: True,
          "loopcloud_catalogue_present": lambda: True}


class TestRegistry(unittest.TestCase):
    def test_registered_operations(self):
        names = [op.name for op in registry.operations()]
        self.assertEqual(names[:5], ["music.validate", "music.run", "music.measure", "kb.search", "kb.read"])
        self.assertEqual(len(names), 35 + 51 + 6 + 22 + 5 + 5 + 3 + 1 + 2 + 1 + 1)  # + fl.batch.apply, 5 bank.* (sound_bank)  # + 5 (fl.project.open, fl.project.edit_notes, fl.composite.channel.solo_safe, fl.composite.automation.record), 46 write operations (tests/test_write.py), 8 gopher (incl. approve, deny, open_panel), 11 file/ears, audio.normalize, flp scan/save_template/list_donor_channels, audio.ab_pack
        self.assertEqual(len(set(names)), 35 + 51 + 6 + 20 + 7 + 5 + 3 + 1 + 2 + 1 + 1)  # +6: fork phase 2 (4 writes, prepare_piano_roll, channel_swing scope); +1 general.main_swing
        self.assertEqual(names[5:12], ["samples.find", "samples.similar", "samples.details", "samples.tags",
                                       "samples.stats", "audio.prepare", "audio.slice"])

    def test_select_route_when_predicates_hold(self):
        route = registry.select_route("music.run", predicates=ALL_OK)
        self.assertEqual((route.provider, route.evidence), ("files+render", "native_test"))

    def test_unmet_predicates_are_listed(self):
        predicates = ALL_OK | {"fl_closed": lambda: False, "render_backend_importable": lambda: False}
        with self.assertRaises(registry.NoRoute) as caught:
            registry.select_route("music.run", predicates=predicates)
        self.assertEqual(caught.exception.unmet, ["fl_closed", "render_backend_importable"])
        self.assertEqual(caught.exception.operation, "music.run")

    def test_raising_or_unknown_predicate_counts_as_unmet(self):
        def boom():
            raise RuntimeError("cannot tell")
        with self.assertRaises(registry.NoRoute) as caught:
            registry.select_route("music.run", predicates=ALL_OK | {"fl_closed": boom})
        self.assertEqual(caught.exception.unmet, ["fl_closed"])
        with self.assertRaises(registry.NoRoute):
            registry.select_route("music.run", predicates={})

    def test_evidence_threshold(self):
        # kb.search was exercised for real on 15.11 (native_evidence.json), so it passes the native threshold;
        # fl.write.channel.solo (documented) is below it
        self.assertEqual(registry.select_route("kb.search", min_evidence="native_test", predicates=ALL_OK).provider, "files")
        live = ALL_OK | {"fl_running": lambda: True}
        self.assertEqual(registry.select_route("fl.state.shuffle", min_evidence="native_test", predicates=live).provider, "midi")
        self.assertEqual(registry.select_route("fl.write.channel.solo", min_evidence="documented", predicates=live).provider, "midi")
        with self.assertRaises(registry.NoRoute) as caught:
            registry.select_route("fl.write.channel.solo", min_evidence="native_test", predicates=live)
        self.assertEqual(caught.exception.unmet, ["evidence:documented<native_test"])
        registry.select_route("kb.search", min_evidence="documented", predicates=ALL_OK)
        with self.assertRaises(ValueError):
            registry.select_route("kb.search", min_evidence="bogus", predicates=ALL_OK)

    def test_unknown_operation(self):
        with self.assertRaises(KeyError):
            registry.select_route("fl.nothing", predicates=ALL_OK)

    def test_describe_is_json_and_evaluates_predicates(self):
        closed = ALL_OK | {"fl_closed": lambda: False}
        described = {item["name"]: item for item in registry.describe(closed)}
        json.dumps(described)
        route = described["music.run"]["routes"][0]
        self.assertEqual((route["available"], route["unmet"]), (False, ["fl_closed"]))
        self.assertEqual(described["music.run"]["tool"], "music_run")
        self.assertTrue(described["kb.read"]["routes"][0]["available"])


class TestFileProviderOperations(unittest.TestCase):
    def test_samples_need_the_catalogue(self):
        self.assertEqual(registry.select_route("samples.find", predicates=ALL_OK).provider, "files")
        with self.assertRaises(registry.NoRoute) as caught:
            registry.select_route("samples.stats", predicates=ALL_OK | {"loopcloud_catalogue_present": lambda: False})
        self.assertEqual(caught.exception.unmet, ["loopcloud_catalogue_present"])

    def test_audio_needs_nothing_and_tools_are_named(self):
        described = {item["name"]: item for item in registry.describe(ALL_OK)}
        json.dumps(described)
        for name in ("audio.prepare", "audio.slice", "audio.normalize"):
            self.assertEqual(described[name]["tool"], "audio_prepare")
            self.assertTrue(described[name]["routes"][0]["available"])
        self.assertEqual(described["samples.find"]["tool"], "samples_find")
        self.assertTrue(described["samples.similar"]["args"]["id"]["required"])

    def test_default_predicate_is_boolean(self):
        self.assertIsInstance(registry.DEFAULT_PREDICATES["loopcloud_catalogue_present"](), bool)


class TestStateOperations(unittest.TestCase):
    STATE = [op for op in registry.operations() if op.name.startswith("fl.state.")]

    def test_one_operation_per_read_scope(self):
        self.assertEqual(len(self.STATE), 28)
        for op in self.STATE:
            self.assertEqual(op.tool, "fl_state")
            self.assertTrue(op.command)
            expected = "native_test" if op.name in registry.native_evidence_overrides() else "synthetic_test"
            self.assertEqual([(r.provider, r.evidence, r.requires) for r in op.routes],
                             [("midi", expected, ("fl_running", "bridge_importable"))])

    def test_arg_specs_are_well_formed(self):
        for op in self.STATE:
            for name, spec in op.args.items():
                self.assertIn(spec["type"], ("int", "str", "bool", "number"), (op.name, name))
                self.assertLessEqual(set(spec), {"type", "required", "min", "max", "enum"}, (op.name, name))
                if spec["type"] in ("bool", "str"):
                    self.assertNotIn("min", spec)

    def test_route_needs_fl_running_and_bridge(self):
        live = ALL_OK | {"fl_running": lambda: True}
        self.assertEqual(registry.select_route("fl.state.mixer", predicates=live).provider, "midi")
        with self.assertRaises(registry.NoRoute) as caught:
            registry.select_route("fl.state.mixer", predicates=ALL_OK | {"bridge_importable": lambda: False})
        self.assertEqual(caught.exception.unmet, ["fl_running", "bridge_importable"])

    def test_default_predicate_exists_and_is_boolean(self):
        self.assertIsInstance(registry.DEFAULT_PREDICATES["bridge_importable"](), bool)

    def test_describe_shows_command_and_args(self):
        described = {item["name"]: item for item in registry.describe(ALL_OK)}
        json.dumps(described)
        self.assertEqual(described["fl.state.mixer_track"]["command"], "mixer.track")
        self.assertTrue(described["fl.state.mixer_track"]["args"]["track"]["required"])
        self.assertNotIn("command", described["kb.read"])


if __name__ == "__main__":
    unittest.main()
