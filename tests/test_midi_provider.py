"""Tests for fl_studio.providers.midi and fl_state. Fake clients only: no MIDI port, no FL."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import ast
import json
import unittest
from pathlib import Path

from fl_studio import registry, tools
from fl_studio.providers import midi

BRIDGE_SOURCE = (Path(__file__).resolve().parents[1] / "fl_studio" / "bridge" / "fl_script"
                 / "device_UniversalBridge.py")
LIVE = {"always": lambda: True, "fl_running": lambda: True, "bridge_importable": lambda: True}
SESSION = "a" * 32
SOURCE = "b" * 64


def bridge_constant(name):
    """Strings of a top-level ``NAME = frozenset({...})`` in the bridge source, read with ast only."""
    tree = ast.parse(BRIDGE_SOURCE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return {el.value for el in node.value.args[0].elts}
    raise AssertionError(f"{name} not found in the bridge source")


class FakeClient:
    """Stands in for the vendored BridgeClient: records calls, answers from ``replies``."""
    transport = "midi"

    def __init__(self, replies=None, fail=None, peer=None):
        self.calls, self.closed = [], 0
        self.replies = replies or {}
        self.fail = fail or {}
        if peer:
            self._peer_identity = peer

    def call(self, cmd, **args):
        self.calls.append((cmd, args))
        if cmd in self.fail:
            raise self.fail[cmd]
        return self.replies.get(cmd, {"command": cmd, "pong": True} if cmd == "ping" else {"command": cmd})

    def close(self):
        self.closed += 1


def make_bridge(client=None, sleeps=None):
    client = client or FakeClient()
    return midi.MidiBridge(lambda: client, sleep=(sleeps if sleeps is not None else []).append,
                            idle_release_s=0, port_wait_s=0), client


class FlakyPingClient(FakeClient):
    """Fails the first ``failures`` pings with ``error``, then answers."""

    def __init__(self, failures, error=None, **kw):
        super().__init__(**kw)
        self.failures, self.error = failures, error or BridgeUnavailableError("no hello yet")

    def call(self, cmd, **args):
        if cmd == "ping" and self.failures > 0:
            self.calls.append((cmd, args))
            self.failures -= 1
            raise self.error
        return super().call(cmd, **args)


# Same class names as the vendored bridge client exceptions (mapping is by name).
class BridgeError(RuntimeError): pass  # noqa: E701
class BridgeUnavailableError(BridgeError): pass  # noqa: E701
class BridgeStaleTargetError(BridgeError): pass  # noqa: E701
class BridgeResponseIdentityError(BridgeError): pass  # noqa: E701
class MidiTransportOwnedError(BridgeError): pass  # noqa: E701
class MidiWireProtocolMismatchError(BridgeError): pass  # noqa: E701


@unittest.skipUnless(BRIDGE_SOURCE.is_file(), "bridge source not present")
class TestAllowlist(unittest.TestCase):
    def test_read_commands_subset_of_bridge_read_only(self):
        read_only = bridge_constant("READ_ONLY_COMMANDS")
        self.assertTrue(midi.READ_COMMANDS <= read_only, sorted(midi.READ_COMMANDS - read_only))

    def test_no_write_command_is_allowed(self):
        for name in ("LEAN_WRITE_COMMANDS", "SESSION_CONTROL_COMMANDS", "NAVIGATION_COMMANDS"):
            self.assertEqual(midi.READ_COMMANDS & bridge_constant(name), set(), name)

    def test_registry_commands_are_all_allowed(self):
        commands = {op.command for op in registry.operations() if op.name.startswith("fl.state.")}
        self.assertEqual(commands, set(midi.READ_COMMANDS))
        self.assertEqual(len(commands), 28)

    def test_client_replays_only_listed_reads(self):
        replayed = bridge_constant_client()
        self.assertTrue(midi.READ_COMMANDS <= replayed)


def bridge_constant_client():
    """IDEMPOTENT_READ_COMMANDS of the client, read with ast (the client is not imported)."""
    path = BRIDGE_SOURCE.parents[1] / "client.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "IDEMPOTENT_READ_COMMANDS" for t in node.targets):
            return {el.value for el in node.value.args[0].elts}
    raise AssertionError("IDEMPOTENT_READ_COMMANDS not found")


class TestRead(unittest.TestCase):
    def test_lazy_connection(self):
        built = []
        bridge = midi.MidiBridge(lambda: built.append(1) or FakeClient())
        self.assertEqual(built, [])
        bridge.read("project.info")
        bridge.read("project.info")
        self.assertEqual(built, [1])

    def test_ping_handshake_once_then_command(self):
        bridge, client = make_bridge()
        bridge.read("project.info")
        bridge.read("mixer.list", {"only_used": False})
        self.assertEqual(client.calls, [("ping", {}), ("project.info", {}), ("mixer.list", {"only_used": False})])

    def test_ping_read_does_not_double_ping(self):
        bridge, client = make_bridge()
        bridge.read("ping")
        self.assertEqual(client.calls, [("ping", {})])

    def test_non_read_command_refused_and_not_sent(self):
        bridge, client = make_bridge()
        for command in ("mixer.set_volume", "session.set_write_mode", "plugin.set_param", "", "creative.prepare_piano_roll"):
            with self.assertRaises(midi.BridgeError) as caught:
                bridge.read(command, {"track": 1})
            self.assertEqual((caught.exception.code, caught.exception.outcome), ("COMMAND_NOT_ALLOWED", "refused"))
        self.assertEqual(client.calls, [])

    def test_session_from_bound_peer_identity(self):
        client = FakeClient({"ping": {"pong": True, "fl_version": "2026.1", "protocol": 2}},
                            peer=(SESSION, SOURCE))
        out = make_bridge(client)[0].read("project.info")
        self.assertEqual(out["session"], {"session_fingerprint": SESSION, "bridge_source_sha256": SOURCE,
                                          "fl_version": "2026.1", "bridge_protocol": 2, "transport": "midi"})
        json.dumps(out)

    def test_session_falls_back_to_ping_result(self):
        client = FakeClient({"ping": {"pong": True, "session_fingerprint": SESSION, "bridge_source_sha256": SOURCE}})
        session = make_bridge(client)[0].read("channels.list")["session"]
        self.assertEqual((session["session_fingerprint"], session["bridge_source_sha256"]), (SESSION, SOURCE))
        bare = make_bridge(FakeClient())[0].read("channels.list")["session"]
        self.assertIsNone(bare["session_fingerprint"])

    def test_close_closes_client_and_reconnects(self):
        built = []
        bridge = midi.MidiBridge(lambda: built.append(FakeClient()) or built[-1])
        bridge.read("project.info")
        bridge.close()
        self.assertEqual(built[0].closed, 1)
        bridge.close()  # idempotent
        bridge.read("project.info")
        self.assertEqual(len(built), 2)
        self.assertEqual(built[1].calls[0][0], "ping")  # identity bound again

    def test_failed_read_rebinds_identity(self):
        client = FakeClient(fail={"mixer.list": BridgeStaleTargetError("stale")})
        bridge, _ = make_bridge(client)
        with self.assertRaises(midi.BridgeError):
            bridge.read("mixer.list")
        client.fail.clear()
        bridge.read("mixer.list")
        self.assertEqual([c[0] for c in client.calls], ["ping", "mixer.list", "ping", "mixer.list"])

    def test_no_retry_in_provider(self):
        client = FakeClient(fail={"project.info": BridgeUnavailableError("down")})
        bridge, _ = make_bridge(client)
        with self.assertRaises(midi.BridgeError):
            bridge.read("project.info")
        self.assertEqual([c[0] for c in client.calls].count("project.info"), 1)


class WriteClient(FakeClient):
    """FakeClient whose write call can raise and which reports whether the request was transmitted."""

    def __init__(self, error=None, entered=None, **kw):
        super().__init__(**kw)
        self.error, self._request_entered = error, entered

    def call(self, cmd, **args):
        if cmd in midi.WRITE_COMMANDS and self.error is not None:
            self.calls.append((cmd, args))
            raise self.error
        return super().call(cmd, **args)


def with_outcomes(error, mixer=None, parameter=None):
    error.mixer_outcome, error.parameter_outcome = mixer, parameter
    return error


MIXER_REFUSED = {"command": "mixer.set_volume", "request_id": 7, "verified": False, "status": "refused",
                 "outcome": "not_executed", "handler_steps_started": 0, "handler_yields_completed": 0,
                 "stage": "before_handler"}
MIXER_ENTERED = {"command": "mixer.set_volume", "request_id": 7, "verified": False, "status": "interrupted",
                 "outcome": "unknown", "handler_steps_started": 1, "handler_yields_completed": 0,
                 "stage": "handler_entered"}
PARAM_VALIDATION = {"command": "plugin.set_param", "request_id": 7, "verified": False, "stage": "validation",
                    "setter_calls_started": 0, "restore_calls_started": 0}
GATE = ("FL Studio rejected 'mixer.set_volume': bridge is locked read-only for project edits; editor navigation is "
        "available; command 'mixer.set_volume' is prohibited\navailable commands: ping")


@unittest.skipUnless(BRIDGE_SOURCE.is_file(), "bridge source not present")
class TestWriteAllowlist(unittest.TestCase):
    def test_write_commands_are_the_bridge_writes_plus_navigation(self):
        lean, control = bridge_constant("LEAN_WRITE_COMMANDS"), bridge_constant("SESSION_CONTROL_COMMANDS")
        navigation = bridge_constant("NAVIGATION_COMMANDS")
        self.assertEqual(midi.WRITE_COMMANDS, lean | control | navigation)   # navigation: sent only with write mode ON
        self.assertEqual((len(lean), len(control), len(navigation)), (54, 1, 1))
        self.assertTrue({"pattern.clone", "pattern.move", "channel.swing", "project.save",
                         "general.main_shuffle_set"} <= lean)   # fork phase 2 and 16.11.2026
        self.assertEqual(midi.WRITE_COMMANDS & bridge_constant("READ_ONLY_COMMANDS"), set())
        self.assertEqual(midi.WRITE_COMMANDS & midi.READ_COMMANDS, set())

    def test_catalogue_equals_writes_plus_navigation(self):
        from fl_studio import write_rules
        catalogue = set(json.loads(write_rules.CONTRACTS_FILE.read_text(encoding="utf-8"))["commands"])
        self.assertEqual(catalogue, midi.WRITE_COMMANDS | bridge_constant("NAVIGATION_COMMANDS"))

    def test_client_never_replays_a_write(self):
        self.assertEqual(midi.WRITE_COMMANDS & bridge_constant_client(), set())


class TestWritePath(unittest.TestCase):
    def bridge(self, **kw):
        client = WriteClient(**kw)
        bridge = midi.MidiBridge(lambda: client, idle_release_s=0, port_wait_s=0)
        return bridge, client

    def write(self, bridge, command="mixer.set_volume", args=None):
        bridge.read("ping")
        return bridge.write(command, args or {"track": 1, "value": 0.5})

    def test_read_cannot_send_any_write(self):
        bridge, client = self.bridge()
        for command in sorted(midi.WRITE_COMMANDS):
            with self.assertRaises(midi.BridgeError) as caught:
                bridge.read(command, {})
            self.assertEqual(caught.exception.code, "COMMAND_NOT_ALLOWED")
        self.assertEqual(client.calls, [])

    def test_write_cannot_send_a_read_or_unknown_command(self):
        bridge, client = self.bridge()
        bridge.read("ping")
        for command in ("project.info", "creative.piano_roll_target", "ping", "mixer.set_nothing", ""):
            with self.assertRaises(midi.BridgeError) as caught:
                bridge.write(command, {})
            self.assertEqual((caught.exception.code, caught.exception.outcome), ("COMMAND_NOT_ALLOWED", "refused"))
        self.assertEqual([c[0] for c in client.calls], ["ping"])

    def test_write_needs_a_ping_on_this_connection(self):
        bridge, client = self.bridge()
        with self.assertRaises(midi.BridgeError) as caught:
            bridge.write("mixer.set_volume", {"track": 1})
        self.assertEqual((caught.exception.code, caught.exception.outcome), ("NOT_HANDSHAKEN", "refused"))
        self.assertEqual(client.calls, [])

    def test_write_sends_once_and_returns_the_result_with_the_session(self):
        bridge, client = self.bridge(peer=(SESSION, SOURCE))
        out = self.write(bridge)
        self.assertEqual(client.calls, [("ping", {}), ("mixer.set_volume", {"track": 1, "value": 0.5})])
        self.assertEqual(out["result"], {"command": "mixer.set_volume"})
        self.assertEqual(out["session"]["session_fingerprint"], SESSION)

    def test_failure_is_never_retried_and_unbinds_the_identity(self):
        bridge, client = self.bridge(error=TimeoutError("late"))
        with self.assertRaises(midi.BridgeError):
            self.write(bridge)
        self.assertEqual([c[0] for c in client.calls].count("mixer.set_volume"), 1)
        client.error = None
        with self.assertRaises(midi.BridgeError) as caught:  # needs a fresh ping first
            bridge.write("mixer.set_volume", {})
        self.assertEqual(caught.exception.code, "NOT_HANDSHAKEN")

    def classify(self, error, entered=None, command="mixer.set_volume"):
        bridge, _ = self.bridge(error=error, entered=entered)
        with self.assertRaises(midi.BridgeError) as caught:
            self.write(bridge, command)
        return caught.exception

    def test_provably_refused(self):
        cases = (
            ("PORT_OWNED", MidiTransportOwnedError("owned"), None),
            ("PROTOCOL_MISMATCH", MidiWireProtocolMismatchError("wire"), None),
            ("STALE_TARGET", BridgeStaleTargetError("stale"), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=MIXER_REFUSED), None),
            ("BRIDGE_REJECTED", BridgeError(GATE), None),
            ("BRIDGE_REJECTED", BridgeError("FL Studio rejected 'x': FL Studio is loading a project; wait for loading "
                                            "to finish and read the connection again"), None),
            ("NOT_CONNECTED", BridgeUnavailableError("no transport"), False),   # request never transmitted
            ("TRANSPORT_ERROR", OSError("pipe"), False),
            ("BRIDGE_REJECTED", BridgeError("could not lock the port"), False),
        )
        for code, error, entered in cases:
            caught = self.classify(error, entered)
            self.assertEqual((caught.code, caught.outcome), (code, "refused"), (error, caught.details))
            self.assertTrue(caught.details["proof"])
        caught = self.classify(with_outcomes(BridgeError("x"), parameter=PARAM_VALIDATION), command="plugin.set_param")
        self.assertEqual((caught.code, caught.outcome), ("BRIDGE_REJECTED", "refused"))
        self.assertIn("no setter call", caught.details["proof"])

    def test_everything_else_is_unknown(self):
        cases = (
            ("IDENTITY_MISMATCH", BridgeResponseIdentityError("who"), None),
            ("IDENTITY_MISMATCH", BridgeResponseIdentityError("who"), False),     # identity wins over the flag
            ("LINK_LOST", BridgeUnavailableError("not replayed"), None),
            ("LINK_LOST", BridgeUnavailableError("not replayed"), True),
            ("TIMEOUT", TimeoutError("late"), None),
            ("TRANSPORT_ERROR", OSError("pipe"), True),
            ("UNEXPECTED_ERROR", RuntimeError("surprise"), None),
            ("BRIDGE_REJECTED", BridgeError("ValueError: handler said no"), None),
            ("BRIDGE_REJECTED", BridgeError("FL Studio rejected 'x': the project changed while this command was in "
                                            "flight; its outcome is unknown"), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=MIXER_ENTERED), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=dict(MIXER_REFUSED, handler_steps_started=1)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), parameter=dict(PARAM_VALIDATION, stage="undo")), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), parameter=dict(PARAM_VALIDATION, setter_calls_started=1)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), parameter=dict(PARAM_VALIDATION, restore_calls_started=1)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=dict(MIXER_REFUSED, handler_yields_completed=1)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=dict(MIXER_REFUSED, handler_steps_started=False)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=dict(MIXER_REFUSED, handler_yields_completed=False)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer={k: v for k, v in MIXER_REFUSED.items()
                                                                       if k != "handler_yields_completed"}), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=dict(MIXER_REFUSED, command="mixer.set_pan")), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=dict(MIXER_REFUSED, request_id=None)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=dict(MIXER_REFUSED, request_id=True)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=dict(MIXER_REFUSED, verified=None)), None),
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), mixer=["not", "a", "dict"]), None),
            # the structure of the other family proves nothing
            ("BRIDGE_REJECTED", with_outcomes(BridgeError("x"), parameter=PARAM_VALIDATION), None),
            # a handler error that merely mentions the gate words is not the gate
            ("BRIDGE_REJECTED", BridgeError("ValueError: command 'mixer.set_volume' is prohibited"), None),
        )
        for code, error, entered in cases:
            caught = self.classify(error, entered)
            self.assertEqual((caught.code, caught.outcome), (code, "unknown"), (error, caught.details))

    def test_structured_outcomes_are_carried_to_the_caller(self):
        caught = self.classify(with_outcomes(BridgeError("x"), mixer=MIXER_ENTERED))
        self.assertEqual(caught.details["mixer_outcome"]["handler_steps_started"], 1)
        caught = self.classify(with_outcomes(BridgeError("x"), parameter=PARAM_VALIDATION))
        self.assertEqual(caught.details["parameter_outcome"]["stage"], "validation")


class TestFirstPingRetry(unittest.TestCase):
    def test_first_ping_fails_then_succeeds(self):
        sleeps = []
        bridge, client = make_bridge(FlakyPingClient(1), sleeps)
        answer = bridge.read("project.info")
        self.assertEqual([c[0] for c in client.calls], ["ping", "ping", "project.info"])
        self.assertEqual(sleeps, [midi.FIRST_PING_RETRY_DELAY])
        self.assertIn("session", answer)

    def test_explicit_first_ping_is_retried_too(self):
        bridge, client = make_bridge(FlakyPingClient(1))
        bridge.read("ping")
        self.assertEqual([c[0] for c in client.calls], ["ping", "ping"])

    def test_fails_twice_is_not_connected(self):
        sleeps = []
        bridge, client = make_bridge(FlakyPingClient(2), sleeps)
        with self.assertRaises(midi.BridgeError) as caught:
            bridge.read("project.info")
        self.assertEqual(caught.exception.code, "NOT_CONNECTED")
        self.assertEqual([c[0] for c in client.calls], ["ping", "ping"])
        self.assertEqual(len(sleeps), 1)

    def test_other_ping_errors_are_not_retried(self):
        bridge, client = make_bridge(FlakyPingClient(1, error=TimeoutError("budget")))
        with self.assertRaises(midi.BridgeError) as caught:
            bridge.read("project.info")
        self.assertEqual(caught.exception.code, "TIMEOUT")
        self.assertEqual(len(client.calls), 1)

    def test_failing_non_ping_read_is_not_retried(self):
        sleeps = []
        client = FakeClient(fail={"project.info": BridgeUnavailableError("down")})
        bridge, _ = make_bridge(client, sleeps)
        with self.assertRaises(midi.BridgeError):
            bridge.read("project.info")
        self.assertEqual([c[0] for c in client.calls], ["ping", "project.info"])
        self.assertEqual(sleeps, [])

    def test_ping_on_a_bound_connection_is_not_retried(self):
        sleeps = []
        client = FlakyPingClient(0)
        bridge, _ = make_bridge(client, sleeps)
        bridge.read("project.info")
        client.failures = 1
        with self.assertRaises(midi.BridgeError):
            bridge.read("ping")
        self.assertEqual(sleeps, [])
        self.assertEqual([c[0] for c in client.calls].count("ping"), 2)

    def test_write_is_never_retried(self):
        sleeps = []
        client = WriteClient(error=BridgeUnavailableError("down"))
        bridge, _ = make_bridge(client, sleeps)
        bridge.read("ping")
        with self.assertRaises(midi.BridgeError):
            bridge.write("mixer.set_volume", {"track": 1})
        self.assertEqual([c[0] for c in client.calls].count("mixer.set_volume"), 1)
        self.assertEqual(sleeps, [])


class TestErrorMapping(unittest.TestCase):
    CASES = (
        (MidiTransportOwnedError("owned"), "PORT_OWNED", "refused"),
        (BridgeStaleTargetError("stale"), "STALE_TARGET", "refused"),
        (MidiWireProtocolMismatchError("wire"), "PROTOCOL_MISMATCH", "refused"),
        (BridgeResponseIdentityError("who"), "IDENTITY_MISMATCH", "unknown"),
        (BridgeUnavailableError("down"), "NOT_CONNECTED", "failed"),
        (BridgeError("FL rejected 'x': bad"), "BRIDGE_REJECTED", "failed"),
        (TimeoutError("budget"), "TIMEOUT", "unknown"),
        (OSError("pipe"), "TRANSPORT_ERROR", "unknown"),
        (RuntimeError("surprise"), "UNEXPECTED_ERROR", "unknown"),
    )

    def test_call_errors(self):
        for exc, code, outcome in self.CASES:
            with self.subTest(exc=type(exc).__name__):
                bridge, _ = make_bridge(FakeClient(fail={"project.info": exc}))
                with self.assertRaises(midi.BridgeError) as caught:
                    bridge.read("project.info")
                self.assertEqual((caught.exception.code, caught.exception.outcome), (code, outcome))
                self.assertIn(str(exc), caught.exception.message)  # original text kept
                self.assertIn(type(exc).__name__, caught.exception.message)

    def test_handshake_error_is_mapped_too(self):
        bridge, _ = make_bridge(FakeClient(fail={"ping": BridgeUnavailableError("no FL")}))
        with self.assertRaises(midi.BridgeError) as caught:
            bridge.read("project.info")
        self.assertEqual(caught.exception.code, "NOT_CONNECTED")

    def test_factory_errors(self):
        def no_import():
            raise ImportError("No module named 'fl_studio.bridge'")

        def no_port():
            raise BridgeError("FL_BRIDGE_MIDI_PORT must name the endpoint")

        with self.assertRaises(midi.BridgeError) as caught:
            midi.MidiBridge(no_import).read("ping")
        self.assertEqual((caught.exception.code, caught.exception.outcome), ("BRIDGE_IMPORT_FAILED", "refused"))
        with self.assertRaises(midi.BridgeError) as caught:
            midi.MidiBridge(no_port).read("ping")
        self.assertEqual((caught.exception.code, caught.exception.outcome), ("BRIDGE_REJECTED", "failed"))

    @unittest.skipUnless(midi.bridge_importable(), "vendored bridge client is not importable")
    def test_real_client_exception_classes_are_mapped(self):
        from fl_studio.bridge import client as real  # import only: builds no client, opens no port
        expected = {"BridgeUnavailableError": "NOT_CONNECTED", "BridgeStaleTargetError": "STALE_TARGET",
                    "BridgeResponseIdentityError": "IDENTITY_MISMATCH", "BridgeError": "BRIDGE_REJECTED"}
        for name, code in expected.items():
            self.assertEqual(midi._map_error(getattr(real, name)("x")).code, code)
        owned = real.MidiTransportOwnedError("x")
        self.assertEqual(midi._map_error(owned).outcome, "refused")
        self.assertTrue(midi.READ_COMMANDS <= real.IDEMPOTENT_READ_COMMANDS)


def sample_args(operation):
    """Smallest valid args for an operation: its required arguments only."""
    values = {"int": 1, "str": "global", "bool": True, "number": 1.0}
    return {name: (rule["enum"][0] if "enum" in rule else values[rule["type"]])
            for name, rule in operation.args.items() if rule.get("required")}


class TestFlState(unittest.TestCase):
    def state_operations(self):
        return [op for op in registry.operations() if op.name.startswith("fl.state.")]

    def test_every_scope_dispatches_its_command(self):
        operations = self.state_operations()
        self.assertEqual(len(operations), 28)
        for operation in operations:
            with self.subTest(scope=operation.name):
                bridge, client = make_bridge()
                args = sample_args(operation)
                out = tools.fl_state(operation.name[len("fl.state."):], args, bridge=bridge, predicates=LIVE)
                self.assertTrue(out["ok"], out)
                self.assertEqual(client.calls[-1], (operation.command, args))
                expected = "native_test" if operation.name in registry.native_evidence_overrides() else "synthetic_test"
                self.assertEqual(out["route"], {"provider": "midi", "evidence": expected})
                self.assertEqual(out["result"]["command"], operation.command)
                self.assertEqual(out["scope"], operation.name[len("fl.state."):])
                json.dumps(out)

    def test_documented_scope_command_pairs(self):
        expected = {
            "connection": "ping", "project": "project.info", "history": "project.history",
            "selection": "arrangement.selection", "mixer": "mixer.list", "mixer_track": "mixer.track",
            "peaks": "mixer.peaks", "channels": "channels.list", "channel": "channels.get", "patterns": "patterns.list",
            "empty_pattern": "patterns.find_empty", "playlist": "playlist.list", "playlist_track": "playlist.get", "sequencer": "sequencer.get", "sequencer_step": "sequencer.step_get",
            "plugin_params": "plugin.params", "plugin_scan": "plugin.scan_params",
            "preset_count": "plugin.preset_count", "presets": "plugin.presets",
            "current_preset": "plugin.current_preset", "pad_map": "plugin.pad_map",
            "piano_roll_target": "creative.piano_roll_target", "shuffle": "channels.main_shuffle",
            "api_candidates": "api.candidates", "api_inventory": "api.inventory",
            "markers": "arrangement.markers", "channel_swing": "channel.swing_get",
            "shuffle_rec": "general.main_shuffle_rec"}
        actual = {op.name[len("fl.state."):]: op.command for op in self.state_operations()}
        self.assertEqual(actual, expected)

    def test_args_are_passed_through_unchanged(self):
        bridge, client = make_bridge()
        args = {"target_kind": "mixer_effect", "track": 3, "slot": 0, "limit": 64, "filter": "cut", "skip_padding": False}
        self.assertTrue(tools.fl_state("plugin_params", args, bridge=bridge, predicates=LIVE)["ok"])
        self.assertEqual(client.calls[-1], ("plugin.params", args))

    def test_unknown_scope(self):
        out = tools.fl_state("transport", bridge=make_bridge()[0], predicates=LIVE)
        self.assertEqual(out["code"], "UNKNOWN_SCOPE")
        self.assertIn("mixer", out["scopes"])
        self.assertEqual(len(out["scopes"]), 28)
        self.assertEqual(tools.fl_state(None, bridge=make_bridge()[0], predicates=LIVE)["code"], "UNKNOWN_SCOPE")

    def test_argument_validation(self):
        bridge, client = make_bridge()
        cases = (
            ("project", {"x": 1}, "args.x"),                               # unknown key
            ("mixer_track", {}, "args.track"),                              # required missing
            ("mixer_track", {"track": True}, "args.track"),                 # bool is not int
            ("mixer_track", {"track": "1"}, "args.track"),
            ("mixer_track", {"track": 1.0}, "args.track"),
            ("mixer_track", {"track": -1}, "args.track"),                   # min
            ("mixer_track", {"track": 126}, "args.track"),                  # max
            ("mixer", {"only_used": 1}, "args.only_used"),                  # int is not bool
            ("mixer", {"max_tracks": 0}, "args.max_tracks"),
            ("empty_pattern", {"start": 1000}, "args.start"),
            ("plugin_params", {"limit": 513}, "args.limit"),
            ("plugin_params", {"filter": 5}, "args.filter"),
            ("plugin_params", {"target_kind": "nope"}, "args.target_kind"),  # enum
            ("sequencer", {"pattern": 1, "channel": 0}, "args.index_scope"),
            ("sequencer", {"pattern": 0, "channel": 0, "index_scope": "global"}, "args.pattern"),
            ("presets", {"limit": 257}, "args.limit"),
            ("plugin_scan", {"max_indices": 8193}, "args.max_indices"),
            ("project", [], "args"),
            ("project", "x", "args"),
        )
        for scope, args, path in cases:
            with self.subTest(scope=scope, args=args):
                out = tools.fl_state(scope, args, bridge=bridge, predicates=LIVE)
                self.assertEqual((out["ok"], out["code"], out["path"]), (False, "INVALID_ARGUMENT", path), out)
                self.assertIn(path, out["message"])
        self.assertEqual(client.calls, [])  # nothing reached the bridge

    def test_none_args_means_empty(self):
        bridge, client = make_bridge()
        self.assertTrue(tools.fl_state("project", None, bridge=bridge, predicates=LIVE)["ok"])
        self.assertEqual(client.calls[-1], ("project.info", {}))

    def test_no_route_when_fl_not_running(self):
        bridge, client = make_bridge()
        out = tools.fl_state("project", bridge=bridge, predicates=LIVE | {"fl_running": lambda: False})
        self.assertEqual((out["ok"], out["code"], out["unmet"]), (False, "NO_ROUTE", ["fl_running"]))
        out = tools.fl_state("project", bridge=bridge, predicates={"always": lambda: True})
        self.assertEqual(out["unmet"], ["fl_running", "bridge_importable"])
        self.assertEqual(client.calls, [])

    def test_bridge_errors_become_structured_results(self):
        for exc, code, outcome in TestErrorMapping.CASES:
            with self.subTest(code=code):
                bridge, _ = make_bridge(FakeClient(fail={"project.info": exc}))
                out = tools.fl_state("project", bridge=bridge, predicates=LIVE)
                self.assertEqual((out["ok"], out["code"], out["outcome"]), (False, code, outcome))
                json.dumps(out)

    def test_default_bridge_is_lazy_and_shared(self):
        self.assertIs(tools._get_default_bridge(), tools._get_default_bridge())

    def test_unknown_scope_check_precedes_route_check(self):
        out = tools.fl_state("nope", predicates={})
        self.assertEqual(out["code"], "UNKNOWN_SCOPE")



class FakeTimer:
    """Injectable timer: records itself; ``fire()`` runs the callback unless cancelled."""
    instances: list = []

    def __init__(self, interval, function):
        self.interval, self.function, self.cancelled, self.started, self.daemon = interval, function, False, False, False
        FakeTimer.instances.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.function()


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class OwnedClient(FakeClient):
    """Port owned by another process for the first ``owned_calls`` calls."""

    def __init__(self, owned_calls, entered=None, **kw):
        super().__init__(**kw)
        self.owned_calls = owned_calls
        if entered is not None:
            self._request_entered = entered

    def call(self, cmd, **args):
        if self.owned_calls > 0:
            self.owned_calls -= 1
            self.calls.append((cmd, args))
            raise MidiTransportOwnedError("owned by pid 1")
        return super().call(cmd, **args)


class TestIdleRelease(unittest.TestCase):
    def setUp(self):
        FakeTimer.instances = []
        self.client = FakeClient()
        self.bridge = midi.MidiBridge(lambda: self.client, sleep=lambda s: None, idle_release_s=15,
                                      timer_factory=FakeTimer)

    def live(self):
        return [t for t in FakeTimer.instances if not t.cancelled]

    def test_idle_expiry_closes_once_and_reconnects_with_ping(self):
        self.bridge.read("project.info")
        timer = self.live()[0]
        self.assertTrue(timer.started)
        self.assertEqual(timer.interval, 15)
        timer.fire()
        timer.fire()  # a second firing of the same timer does nothing
        self.assertEqual(self.client.closed, 1)
        self.assertIsNone(self.bridge._client)
        self.assertFalse(self.bridge._handshaken)
        self.bridge.read("project.info")  # lazy reconnect: handshake ping again
        self.assertEqual([c for c, _ in self.client.calls], ["ping", "project.info", "ping", "project.info"])

    def test_timer_is_daemon_by_default(self):
        timer = midi._default_timer(1, lambda: None)
        self.assertTrue(timer.daemon)
        bridge = midi.MidiBridge(lambda: self.client, timer_factory=FakeTimer, idle_release_s=3)
        bridge.read("ping")
        self.assertTrue(self.live()[0].daemon)

    def test_call_rearms_and_stale_timer_is_cancelled(self):
        self.bridge.read("ping")
        first = self.live()[0]
        self.bridge.read("project.info")
        self.assertTrue(first.cancelled)
        first.fire()  # stale: cancelled
        self.assertEqual(self.client.closed, 0)
        self.assertEqual(len(self.live()), 1)

    def test_stale_generation_callback_does_nothing(self):
        self.bridge.read("ping")
        old = self.live()[0].function
        self.bridge.read("ping")
        old()  # callback of an earlier generation
        self.assertEqual(self.client.closed, 0)

    def test_timer_during_inflight_call_does_not_close(self):
        bridge = self.bridge
        seen = []

        class Reentrant(FakeClient):
            def call(inner, cmd, **args):
                if cmd == "project.info":
                    bridge._idle_expired(bridge._gen)  # timer firing while the call holds the lock
                    seen.append(inner.closed)
                return super().call(cmd, **args)

        self.client = Reentrant()
        bridge.read("project.info")
        self.assertEqual(seen, [0])
        self.assertEqual(self.client.closed, 0)

    def test_hold_prevents_release_and_resumes_after_exit(self):
        with self.bridge.hold():
            with self.bridge.hold():   # re-entrant
                self.bridge.read("ping")
                self.assertEqual(self.live(), [])
            self.bridge.read("project.info")
            self.assertEqual(self.live(), [])
        timer = self.live()[0]
        timer.fire()
        self.assertEqual(self.client.closed, 1)

    def test_hold_cancels_pending_timer(self):
        self.bridge.read("ping")
        pending = self.live()[0]
        with self.bridge.hold():
            self.assertTrue(pending.cancelled)
            pending.fire()
            self.assertEqual(self.client.closed, 0)

    def test_zero_disables(self):
        bridge = midi.MidiBridge(lambda: self.client, idle_release_s=0, timer_factory=FakeTimer)
        bridge.read("ping")
        self.assertEqual(FakeTimer.instances, [])

    def test_closing_error_is_swallowed(self):
        def boom():
            raise OSError("close failed")
        self.client.close = boom
        self.bridge.read("ping")
        self.live()[0].fire()
        self.assertIsNone(self.bridge._client)
        self.assertFalse(self.bridge._handshaken)
        self.bridge.read("ping")   # reconnects fine

    def test_reconnect_to_a_different_session_is_reported(self):
        self.client._peer_identity = ("a" * 32, "b" * 64)
        first = self.bridge.read("project.info")["session"]["session_fingerprint"]
        self.live()[0].fire()
        self.client._peer_identity = ("c" * 32, "b" * 64)   # FL restarted meanwhile; the ping rebinds
        second = self.bridge.read("project.info")["session"]["session_fingerprint"]
        self.assertEqual((first, second), ("a" * 32, "c" * 32))

    def test_write_after_release_needs_a_new_ping(self):
        self.bridge.read("ping")
        self.live()[0].fire()
        with self.assertRaises(midi.BridgeError) as caught:
            self.bridge.write("transport.stop")
        self.assertEqual(caught.exception.code, "NOT_HANDSHAKEN")

    def test_guarded_writer_mutation_holds_the_bridge(self):
        import tempfile
        from fl_studio import write
        with tempfile.TemporaryDirectory() as tmp:
            writer = write.GuardedWriter(self.bridge, workspace=tmp)
            self.bridge.read("ping")
            with writer.mutation():
                self.assertEqual(self.bridge._holds, 1)
                self.assertEqual(self.live(), [])
            self.assertEqual(self.bridge._holds, 0)
            self.assertEqual(len(self.live()), 1)


class TestPortWait(unittest.TestCase):
    def make(self, client, wait=20, poll=1):
        self.clock = FakeClock()
        return midi.MidiBridge(lambda: client, sleep=self.clock.sleep, idle_release_s=0, port_wait_s=wait,
                               port_poll_s=poll, clock=self.clock)

    def test_read_retries_until_the_owner_releases(self):
        client = OwnedClient(3)
        bridge = self.make(client)
        out = bridge.read("project.info")
        self.assertEqual(out["result"], {"command": "project.info"})
        self.assertEqual(self.clock.now, 3)

    def test_times_out_with_waited_time_in_the_error(self):
        client = OwnedClient(10 ** 6)
        bridge = self.make(client, wait=5)
        with self.assertRaises(midi.BridgeError) as caught:
            bridge.read("project.info")
        self.assertEqual(caught.exception.code, "PORT_OWNED")
        self.assertEqual(caught.exception.outcome, midi.REFUSED)
        self.assertIn("waited 5.0 s", caught.exception.message)
        self.assertEqual(caught.exception.details["waited_s"], 5.0)
        self.assertLessEqual(self.clock.now, 5)

    def test_first_write_step_retries_while_nothing_was_sent(self):
        client = OwnedClient(0, entered=False)
        bridge = self.make(client)
        bridge.read("ping")
        client.owned_calls = 2
        bridge.write("transport.stop")
        self.assertEqual(self.clock.now, 2)

    def test_no_retry_after_a_write_was_sent(self):
        client = OwnedClient(0, entered=True)
        bridge = self.make(client)
        bridge.read("ping")
        client.owned_calls = 5
        with self.assertRaises(midi.BridgeError) as caught:
            bridge.write("transport.stop")
        self.assertEqual(self.clock.now, 0)
        self.assertEqual(caught.exception.code, "PORT_OWNED")
        self.assertEqual(client.owned_calls, 4)   # exactly one attempt, no retry

    def test_other_errors_are_not_waited_for(self):
        client = FakeClient(fail={"project.info": BridgeStaleTargetError("stale")})
        bridge = self.make(client)
        with self.assertRaises(midi.BridgeError):
            bridge.read("project.info")
        self.assertEqual(self.clock.now, 0)

    def test_wait_disabled_with_zero(self):
        client = OwnedClient(1)
        bridge = self.make(client, wait=0)
        with self.assertRaises(midi.BridgeError) as caught:
            bridge.read("ping")
        self.assertEqual(caught.exception.code, "PORT_OWNED")
        self.assertNotIn("waited", caught.exception.message)


if __name__ == "__main__":
    unittest.main()
