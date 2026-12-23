"""The maintained fork of the FL-side bridge script (docs/VENDORED.md): hash pinning, host handling of an
older installed copy, and the three read scopes. Fake bridge only: no MIDI port, no FL."""
import _paths  # noqa: F401
import ast
import hashlib
import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from fl_studio import registry, tools, write, write_rules
from fl_studio.providers import midi
from test_midi_provider import (BRIDGE_SOURCE, LIVE, SESSION, BridgeError, FakeClient, bridge_constant,
                                bridge_constant_client, make_bridge)

UPSTREAM_SHA256 = "22fcaeed08f40b18e60db48274dbb02bb0bc5dece1f59e4e1852a5932d72b79c"
NEW = {"api.inventory", "arrangement.markers", "general.main_shuffle_rec", "channel.swing_get", "channels.get", "sequencer.step_get", "playlist.get"}
DATA = BRIDGE_SOURCE.parents[2] / "data"


class TestHashPinning(unittest.TestCase):
    def setUp(self):
        self.body = BRIDGE_SOURCE.read_bytes()
        self.contracts = json.loads((DATA / "bridge_write_contracts.json").read_text(encoding="utf-8"))
        self.rules = json.loads((DATA / "write_rules.json").read_text(encoding="utf-8"))

    def test_script_is_lf_ascii_with_the_empty_install_marker(self):
        self.assertNotIn(b"\r", self.body)
        self.body.decode("ascii")
        self.assertEqual(self.body.count(b'BRIDGE_SOURCE_SHA256 = ""  # injected-by-install'), 1)

    def test_catalogue_and_rules_pin_the_script_in_the_repository(self):
        digest = hashlib.sha256(self.body).hexdigest()
        self.assertEqual(self.contracts["source_sha256"], digest)
        self.assertEqual(self.rules["contracts_source_sha256"], digest)
        self.assertEqual(write_rules.source_sha256(), digest)

    def test_accepted_hashes_are_this_script_and_its_listed_predecessor(self):
        lf = hashlib.sha256(self.body).hexdigest()
        crlf = hashlib.sha256(self.body.replace(b"\n", b"\r\n")).hexdigest()
        self.assertEqual(write_rules.accepted_source_hashes(), frozenset({lf, crlf, *self.contracts["compatible_source_sha256"]}))
        self.assertEqual(self.contracts["compatible_source_sha256"], [])
        # any other script change: empty compatible_source_sha256 in the catalogue, then update this pin
        self.assertEqual(lf, "d1bcb0eb2ed0dbcf3c85360fd0a1a926fe0b9f4611fc64a9c3de7c44ad96d2ab")
        self.assertNotIn(UPSTREAM_SHA256, write_rules.accepted_source_hashes())

    def test_installer_stamp_hashes_the_unstamped_source(self):
        from fl_studio.bridge import stamp
        stamped, digest = stamp.stamp_bridge_source(self.body)
        self.assertEqual(digest, write_rules.source_sha256())
        self.assertIn(f'BRIDGE_SOURCE_SHA256 = "{digest}"'.encode(), stamped)

    def test_writer_refuses_the_old_installed_script_and_explains_it(self):
        class OldBridge:
            def read(self, command, args=None):
                return {"result": {"pong": True}, "session": {"session_fingerprint": SESSION,
                                                              "bridge_source_sha256": UPSTREAM_SHA256}}
        with tempfile.TemporaryDirectory() as raw:
            writer = write.GuardedWriter(OldBridge(), workspace=Path(raw))
            pre, bad = writer._preread(SESSION)
        self.assertEqual(bad[0], "BRIDGE_SOURCE_MISMATCH")
        self.assertIn("restart FL", bad[1])
        self.assertIn("docs/BRIDGE-INSTALL.md", bad[1])
        self.assertIn("nothing was sent", bad[1])
        self.assertEqual(pre["bridge_source_sha256"], UPSTREAM_SHA256)


class TestCommandParity(unittest.TestCase):
    def test_new_reads_are_known_everywhere(self):
        self.assertTrue(NEW <= midi.READ_COMMANDS)
        self.assertEqual(midi.EXTENSION_READ_COMMANDS, NEW)
        self.assertTrue(NEW <= bridge_constant("READ_ONLY_COMMANDS"))
        self.assertTrue(NEW <= bridge_constant_client())
        self.assertEqual(NEW & midi.WRITE_COMMANDS, set())

    def test_inventory_module_list_equals_the_script_allow_list(self):
        tree = ast.parse(BRIDGE_SOURCE.read_text(encoding="ascii"))
        found = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "API_INVENTORY_MODULES" for t in node.targets):
                found = tuple(el.value for el in node.value.elts)
        self.assertEqual(found, registry.API_INVENTORY_MODULES)
        spec = next(op.args for op in registry.operations() if op.name == "fl.state.api_inventory")
        self.assertEqual(spec["module"]["enum"], list(found))

    def test_scopes_are_synthetic_until_proven_live(self):
        # api_inventory and markers were proven live on 15.11.2026; shuffle, shuffle_rec and channel_swing on 16.11.2026
        for scope, level in (("api_inventory", "native_test"), ("markers", "native_test"),
                             ("shuffle", "native_test"), ("shuffle_rec", "native_test"),
                             ("channel_swing", "native_test")):
            op = next(op for op in registry.operations() if op.name == f"fl.state.{scope}")
            self.assertEqual([r.evidence for r in op.routes], [level], scope)


class TestFlStateNewScopes(unittest.TestCase):
    def test_arguments_pass_through_and_are_validated_before_sending(self):
        bridge, client = make_bridge()
        args = {"module": "midi", "offset": 200, "limit": 100}
        self.assertTrue(tools.fl_state("api_inventory", args, bridge=bridge, predicates=LIVE)["ok"])
        self.assertEqual(client.calls[-1], ("api.inventory", args))
        sent = len(client.calls)
        for bad in ({}, {"module": "os"}, {"module": "midi", "limit": 501}, {"module": "midi", "offset": -1},
                    {"module": "midi", "x": 1}):
            with self.subTest(bad=bad):
                out = tools.fl_state("api_inventory", bad, bridge=bridge, predicates=LIVE)
                self.assertEqual(out["code"], "INVALID_ARGUMENT")
        self.assertEqual(len(client.calls), sent)

    def test_no_arg_scopes_refuse_arguments(self):
        for scope in ("markers", "shuffle_rec"):
            self.assertEqual(tools.fl_state(scope, {"x": 1}, bridge=make_bridge()[0], predicates=LIVE)["code"],
                             "INVALID_ARGUMENT")

    def test_large_inventory_comes_back_as_a_view_not_cut_silently(self):
        names = [{"name": f"NAME_{i:04d}", "callable": False, "value": i} for i in range(500)]
        client = FakeClient({"api.inventory": {"command": "api.inventory", "names": names, "total": 500}})
        out = tools.fl_state("api_inventory", {"module": "midi", "limit": 500}, 2000,
                             bridge=make_bridge(client)[0], predicates=LIVE)
        self.assertTrue(out["ok"])
        self.assertTrue(out["truncated"])
        self.assertIn("limit 1..500", out["hint"])

    def test_older_installed_script_gives_an_explaining_refusal(self):
        template = ("BridgeError: bridge is locked read-only for project edits; editor navigation is available; "
                    "command '%s' is prohibited\navailable commands: ping, project.info")
        for scope, command in (("api_inventory", "api.inventory"), ("markers", "arrangement.markers"),
                               ("shuffle_rec", "general.main_shuffle_rec")):
            with self.subTest(scope=scope):
                client = FakeClient(fail={command: BridgeError(template % command)})
                args = {"module": "midi"} if scope == "api_inventory" else {}
                out = tools.fl_state(scope, args, bridge=make_bridge(client)[0], predicates=LIVE)
                self.assertEqual((out["ok"], out["code"], out["outcome"]), (False, "BRIDGE_SCRIPT_OUTDATED", "refused"))
                self.assertIn("older installed copy", out["message"])
                self.assertIn("docs/BRIDGE-INSTALL.md", out["message"])

    def test_a_loading_refusal_is_not_an_outdated_script(self):
        loading = "BridgeError: FL Studio is loading a project; wait for loading to finish and read the connection again"
        for scope, command in (("api_inventory", "api.inventory"), ("markers", "arrangement.markers"),
                               ("shuffle_rec", "general.main_shuffle_rec"), ("channel_swing", "channel.swing_get")):
            with self.subTest(scope=scope):
                client = FakeClient(fail={command: BridgeError(loading)})
                args = {"module": "midi"} if scope == "api_inventory" else (
                    {"channel": 0, "index_scope": "global"} if scope == "channel_swing" else {})
                out = tools.fl_state(scope, args, bridge=make_bridge(client)[0], predicates=LIVE)
                self.assertEqual(out["code"], "BRIDGE_REJECTED")
                self.assertNotEqual(out["code"], "BRIDGE_SCRIPT_OUTDATED")

    def test_an_unknown_command_refusal_is_outdated_for_every_extension_scope(self):
        template = ("BridgeError: bridge is locked read-only for project edits; editor navigation is available; "
                    "command '%s' is prohibited\navailable commands: ping, project.info")
        self.assertEqual(midi.EXTENSION_READ_COMMANDS, NEW)
        for command in sorted(NEW):
            self.assertTrue(midi.unknown_command_refusal(template % command, command))
        self.assertFalse(midi.unknown_command_refusal("FL Studio is loading a project; wait for loading to finish", "x"))

    def test_an_old_reported_hash_is_outdated_even_without_the_gate_text(self):
        client = FakeClient(fail={"arrangement.markers": BridgeError("ValueError: something else")})
        bridge = make_bridge(client)[0]
        old = {"result": {"pong": True}, "session": {"session_fingerprint": SESSION,
                                                     "bridge_source_sha256": UPSTREAM_SHA256}}
        with mock.patch.object(bridge, "read", side_effect=[BridgeError("x"), old]) as read:
            read.side_effect = lambda command, args=None: (old if command == "ping" else (_ for _ in ()).throw(
                midi.BridgeError("BRIDGE_REJECTED", "ValueError: something else", "refused")))
            out = tools.fl_state("markers", bridge=bridge, predicates=LIVE)
        self.assertEqual((out["code"], out["outcome"]), ("BRIDGE_SCRIPT_OUTDATED", "refused"))
        good = dict(old, session=dict(old["session"], bridge_source_sha256=write_rules.source_sha256()))
        with mock.patch.object(bridge, "read") as read:
            read.side_effect = lambda command, args=None: (good if command == "ping" else (_ for _ in ()).throw(
                midi.BridgeError("BRIDGE_REJECTED", "ValueError: something else", "refused")))
            out = tools.fl_state("markers", bridge=bridge, predicates=LIVE)
        self.assertEqual(out["code"], "BRIDGE_REJECTED")

    def test_other_bridge_rejections_keep_their_own_code(self):
        client = FakeClient(fail={"api.inventory": BridgeError("ValueError: module must be one of: midi")})
        out = tools.fl_state("api_inventory", {"module": "midi"}, bridge=make_bridge(client)[0], predicates=LIVE)
        self.assertEqual(out["code"], "BRIDGE_REJECTED")


class TestSingleChannelRead(unittest.TestCase):
    """channels.get for single-channel writes; channels.list only when the running script does not know it."""

    PROHIBITED = ("BridgeError: bridge exposes only read commands, session control, and verified writes; command "
                  "'channels.get' is prohibited\navailable commands: ping, channels.list")

    def bound(self, failure=None):
        client = FakeClient({"ping": {"pong": True, "session_fingerprint": SESSION,
                                      "bridge_source_sha256": write_rules.source_sha256()}},
                            fail={"channels.get": failure} if failure else None,
                            peer=(SESSION, write_rules.source_sha256()))
        bridge = make_bridge(client)[0]
        with tempfile.TemporaryDirectory() as raw:
            out = write.GuardedWriter(bridge, workspace=Path(raw))._bound_read("channels.get", {"index": 3}, SESSION)
        return out, [(cmd, args) for cmd, args in client.calls if cmd != "ping"]

    def test_the_single_channel_writes_read_one_channel(self):
        rules = json.loads((DATA / "write_rules.json").read_text(encoding="utf-8"))["operations"]
        for command in ("channel.set_mix", "channel.set_solo", "channel.set_pitch", "channel.set_identity",
                        "channel.route_to_mixer"):
            self.assertEqual(rules[command]["verify"]["read"],
                             {"command": "channels.get", "args": {"index": {"arg": "channel"}}}, command)
        self.assertEqual(rules["channel.select"]["verify"]["read"]["command"], "channels.list")

    def test_new_script_answers_with_one_read(self):
        (answer, bad), calls = self.bound()
        self.assertIsNone(bad)
        self.assertEqual(calls, [("channels.get", {"index": 3})])

    def test_older_script_falls_back_to_the_list(self):
        (answer, bad), calls = self.bound(BridgeError(self.PROHIBITED))
        self.assertIsNone(bad)
        self.assertEqual(calls, [("channels.get", {"index": 3}), ("channels.list", {})])

    def test_any_other_failure_does_not_fall_back(self):
        (answer, bad), calls = self.bound(BridgeError("ValueError: something else"))
        self.assertEqual((answer, bad[0]), (None, "READ_FAILED"))
        self.assertEqual(calls, [("channels.get", {"index": 3})])


class TestSinglePlaylistTrackRead(unittest.TestCase):
    """playlist.get for the single-track playlist writes; playlist.list only when the running script does not know it."""

    def bound(self, failure=None):
        client = FakeClient({"ping": {"pong": True, "session_fingerprint": SESSION,
                                      "bridge_source_sha256": write_rules.source_sha256()}},
                            fail={"playlist.get": failure} if failure else None,
                            peer=(SESSION, write_rules.source_sha256()))
        bridge = make_bridge(client)[0]
        with tempfile.TemporaryDirectory() as raw:
            out = write.GuardedWriter(bridge, workspace=Path(raw))._bound_read("playlist.get", {"index": 3}, SESSION)
        return out, [(cmd, args) for cmd, args in client.calls if cmd != "ping"]

    def test_the_playlist_writes_read_one_track(self):
        rules = json.loads((DATA / "write_rules.json").read_text(encoding="utf-8"))["operations"]
        for command in ("playlist.set_identity", "playlist.set_state"):
            self.assertEqual(rules[command]["verify"]["read"],
                             {"command": "playlist.get", "args": {"index": {"arg": "track"}}}, command)

    def test_new_script_answers_with_one_read(self):
        (answer, bad), calls = self.bound()
        self.assertIsNone(bad)
        self.assertEqual(calls, [("playlist.get", {"index": 3})])
        self.assertNotIn("read_fallback", answer)

    def test_older_script_falls_back_to_the_list_and_says_so(self):
        (answer, bad), calls = self.bound(BridgeError(TestSingleChannelRead.PROHIBITED.replace("channels.", "playlist.")))
        self.assertIsNone(bad)
        self.assertEqual(calls, [("playlist.get", {"index": 3}), ("playlist.list", {})])
        self.assertEqual(write._read_made(answer, "playlist.get", {"index": 3}),
                         {"read": "playlist.list", "args": {}, "fallback_from": "playlist.get"})

    def test_any_other_failure_does_not_fall_back(self):
        (answer, bad), calls = self.bound(BridgeError("ValueError: something else"))
        self.assertEqual((answer, bad[0]), (None, "READ_FAILED"))
        self.assertEqual(calls, [("playlist.get", {"index": 3})])


class TestSwingSurface(unittest.TestCase):
    """16.11.2026: the swing reads are enabled and describe their unit; the swing writes and pattern.move are listed."""

    def test_swing_read_scopes_are_no_longer_disabled_and_name_their_unit(self):
        described = {item["name"]: item["summary"] for item in registry.describe(LIVE)}
        for scope in ("shuffle", "shuffle_rec", "channel_swing"):
            self.assertNotIn("DISABLED", described[f"fl.state.{scope}"], scope)
            self.assertIn("128", described[f"fl.state.{scope}"], scope)
        self.assertIn("raw_value", described["fl.state.channel_swing"])
        self.assertIn("get_swing", described["fl.state.shuffle_rec"])
        self.assertIn("getSwing", described["fl.state.shuffle"])

    def test_shuffle_scope_passes_through(self):
        client = FakeClient({"channels.main_shuffle": {"shuffle_normalized": 0.75,
                                                       "observation_basis": "two_equal_immediate_getSwing_reads"}})
        out = tools.fl_state("shuffle", bridge=make_bridge(client)[0], predicates=LIVE)
        self.assertEqual((out["ok"], out["result"]["shuffle_normalized"]), (True, 0.75))

    def test_capabilities_list_the_new_operation_and_arguments(self):
        from fl_studio import capability_view
        view = capability_view.capabilities(operation="general.main_swing", predicates=LIVE)["operation"]
        self.assertEqual((view["tool"], view["name"], view["command"]),
                         ("fl_set", "fl.write.general.main_swing", "general.main_shuffle_set"))
        self.assertEqual(set(view["args"]), {"swing"})
        self.assertEqual(view["expected_before"]["keys"], {"swing_raw": {"type": "int", "min": 0, "max": 128}})
        move = capability_view.capabilities(operation="pattern.move", predicates=LIVE)["operation"]
        self.assertEqual(set(move["args"]), {"pattern", "direction"})
        self.assertEqual(move["args"]["direction"]["enum"], [1, -1])
        swing = capability_view.capabilities(operation="channel.swing", predicates=LIVE)["operation"]
        self.assertEqual(set(swing["args"]), {"channel", "index_scope", "swing"})
        self.assertEqual(set(swing["expected_before"]["keys"]), {"swing_raw"})
        listing = capability_view.capabilities(tool="fl_set", predicates=LIVE)["operations"]
        self.assertIn("general.main_swing", {item["name"] for item in listing})


if __name__ == "__main__":
    unittest.main()
