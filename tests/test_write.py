"""Tests for the guarded write stack (fl_studio.write, write_rules, the registry's write operations).

Fake clients only: no MIDI port, no FL. The real MidiBridge runs on top of the fake client so the
send-once rule and the failure classification are exercised end to end.
"""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import asyncio
import itertools
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fl_studio import registry, server, tools, write, write_rules
from fl_studio.providers import midi

SESSION, OTHER_SESSION, SOURCE = "a" * 32, "c" * 32, write_rules.source_sha256()
LIVE = {"always": lambda: True, "fl_running": lambda: True, "bridge_importable": lambda: True}
ROOT = Path(__file__).resolve().parents[1]
TRACK_ID = {"track_index": 3, "name": "Kick", "color_rgba": 255}


class BridgeError(RuntimeError):
    def __init__(self, message, mixer_outcome=None, parameter_outcome=None):
        super().__init__(message)
        self.mixer_outcome, self.parameter_outcome = mixer_outcome, parameter_outcome


class BridgeUnavailableError(BridgeError): pass  # noqa: E701
class BridgeStaleTargetError(BridgeError): pass  # noqa: E701


MIXER_COMMANDS = frozenset(command for command in midi.WRITE_COMMANDS
                           if command.startswith("mixer.set_") or command in ("mixer.select_track",
                                                                              "channel.route_to_mixer"))
PARAM_COMMANDS = frozenset({"plugin.set_param", "plugin.set_param_display", "plugin.set_param_option"})


def seq(*values):
    """A read that answers the values in turn (the first read is the pre-check, the next the post-read); the last
    value repeats."""
    state = {"i": 0}

    def read(args):
        value = values[min(state["i"], len(values) - 1)]
        state["i"] += 1
        return value
    return read


def proof_for(command, args):
    """The execution proof a real bridge puts into an ok result (keys as recorded live, see write_rules.json)."""
    before = args.get("expected_before")
    if not isinstance(before, dict):
        return {}
    if command in MIXER_COMMANDS:
        return {"mixer_plan_guard_version": 2, "mixer_plan_precondition_applied": True,
                "mixer_target_at_start": before.get("mixer_target"),
                "mixer_destination_at_start": before.get("mixer_destination_target")}
    if command in PARAM_COMMANDS:
        return {"plugin_parameter_identity_guard_version": 1, "parameter_identity_precondition_applied": True,
                "parameter_identity_stable": True, "parameter_target_fingerprint": before.get("target_fingerprint"),
                "parameter_name_at_write": before.get("parameter_name")}
    return {}


def mixer_outcome(**changes):
    """A bridge mixer_outcome of the explicit before-handler kind (device script _MixerProgress.failure)."""
    return {"schema_version": "1.0", "command": "mixer.set_volume", "verified": False, "status": "refused",
            "outcome": "not_executed", "original_session": SESSION, "request_id": 11, "handler_steps_started": 0,
            "handler_yields_completed": 0, "stage": "before_handler", "message": "planned target changed"} | changes


def parameter_outcome(**changes):
    """A bridge parameter_outcome still at stage validation (device script _ParameterProgress)."""
    return {"schema_version": "1.0", "command": "plugin.set_param", "verified": False, "status": "interrupted",
            "outcome": "unknown", "original_target_state": "unknown", "original_session": SESSION, "request_id": 11,
            "target": None, "target_fingerprint": None, "parameter_index": None, "parameter_name": None,
            "before": None, "last_observed_probe": None, "last_requested_value": None, "setter_calls_started": 0,
            "setter_calls_returned": 0, "restore_calls_started": 0, "restore_attempted": False,
            "restore_verified": None, "undo_point_created": None, "stage": "validation",
            "error_chain": [{"type": "ValueError", "message": "x"}]} | changes


class Client:
    """Scripted stand-in for the vendored BridgeClient (same exception class names, same call shape).

    ``auto_proof`` adds the execution-proof keys a real bridge reports to every ok write result that lacks them."""
    transport = "midi"

    def __init__(self, session=SESSION, source=SOURCE, write_mode=True):
        self.calls, self.write_mode, self._peer_identity = [], write_mode, (session, source)
        self.reads, self.writes = {}, {}
        self.auto_proof = True

    def call(self, cmd, **args):
        self.calls.append((cmd, args))
        if cmd == "ping":
            return {"pong": True, "verified_writes_enabled": self.write_mode, "write_mode_origin": "runtime_request"}
        table = self.writes if cmd in midi.WRITE_COMMANDS else self.reads
        if cmd in table:
            value = table[cmd]
            if isinstance(value, BaseException):
                raise value
            value = value(args) if callable(value) else value
            return self._with_proof(cmd, args, value)
        if cmd == "session.set_write_mode":
            self.write_mode = args["enabled"]
            return {"command": cmd}
        return self._with_proof(cmd, args, {"command": cmd, "verified": True}) if cmd in midi.WRITE_COMMANDS else {}

    def _with_proof(self, cmd, args, value):
        if self.auto_proof and cmd in midi.WRITE_COMMANDS and isinstance(value, dict):
            return {**proof_for(cmd, args), **value}
        return value

    def sent(self, command):
        return [args for name, args in self.calls if name == command]


class WriterCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.client = Client()
        self.writer = self.new_writer()

    def new_writer(self, client=None):
        bridge = midi.MidiBridge(lambda: client or self.client)
        return write.GuardedWriter(bridge, workspace=self.root, predicates=LIVE, expected_source_sha256=SOURCE,
                                   clock=lambda: "2026-11-13T00:00:00.000000Z")

    @property
    def log(self):
        path = self.root / "state" / "write-log.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    @property
    def latch_file(self):
        return self.root / "state" / "write-latch.json"

    def volume(self, **overrides):
        """A valid mixer.volume call; the independent read says the fader sits at 0.5."""
        current = self.client.reads.get("mixer.track")
        if current is None or current is getattr(self, "_default_volume_read", None):
            self._default_volume_read = self.client.reads["mixer.track"] = seq({"volume": 0.8}, {"volume": 0.5})
        call = dict(operation="mixer.volume", args={"track": 3, "value": 0.5}, session_fingerprint=SESSION,
                    expected_before={"value": 0.8, "mixer_target": TRACK_ID})
        call.update(overrides)
        return self.writer.write(**call)


class TestSignedColours(WriterCase):
    def test_a_signed_colour_in_the_target_passes_the_guard_and_is_sent_unsigned(self):
        receipt = self.volume(expected_before={"value": 0.8, "mixer_target": dict(TRACK_ID, color_rgba=-10261391)})
        self.assertNotEqual(receipt.get("code"), "GUARD_INVALID", receipt)
        sent = self.client.sent("mixer.set_volume")
        self.assertEqual(sent[0]["expected_before"]["mixer_target"]["color_rgba"], 4284705905)


# ------------------------------------------------------------------ registry and rules

class TestRegistry(unittest.TestCase):
    OPS = [op for op in registry.operations() if op.name.startswith(write_rules.PREFIX)]

    def test_every_catalogue_command_is_registered_once_or_excluded(self):
        catalogue = set(json.loads(write_rules.CONTRACTS_FILE.read_text(encoding="utf-8"))["commands"])
        commands = [op.command for op in self.OPS]
        self.assertEqual(len(commands), len(set(commands)))
        self.assertEqual(set(commands) | set(write_rules.excluded()), catalogue)
        self.assertEqual(set(commands), midi.WRITE_COMMANDS)
        # 46 + pattern.clone, pattern.move, channel.swing, project.save (fork phase 2) + creative.prepare_piano_roll
        # + general.main_shuffle_set (operation general.main_swing, 16.11.2026)
        self.assertEqual((len(commands), len(write_rules.excluded())), (56, 0))

    def test_operations_per_tool(self):
        counts = {}
        for op in self.OPS:
            counts[op.tool] = counts.get(op.tool, 0) + 1
        self.assertEqual(counts, {"fl_set": 30, "fl_transport": 12, "fl_patterns": 11, "fl_save_version": 1,
                                  "fl_save_project": 1, "fl_write_mode": 1})

    def test_route_and_evidence(self):
        for op in self.OPS:
            self.assertEqual(op.routes[0].provider, "midi")
            self.assertEqual(op.routes[0].requires, ("fl_running", "bridge_importable"))
        documented = {op.command for op in self.OPS if op.routes[0].evidence == "documented"}
        # 16.11.2026: pattern.move, channel.swing, general.main_swing and channel.trigger_note passed the acceptance run
        self.assertEqual(documented, {"automation.record_value", "channels.rerollLoopStarterLoop", "channel.set_solo",
                                      "project.save", "mixer.set_slot_enabled",
                                      "arrangement.jump_to_marker"})
        reasons = {item["name"]: item.get("evidence_reason") for item in registry.describe(LIVE)}
        for op in self.OPS:
            if op.command in documented or op.command in ("arrangement.add_markers", "pattern.clone",
                                                     "creative.prepare_piano_roll", "pattern.move", "channel.swing",
                                                     "general.main_shuffle_set", "channel.trigger_note"):
                # every non-selectable operation says why (live finding or "not tried"); the two operations
                # promoted on 15.11.2026 keep a note about what the live run did not verify
                self.assertTrue(reasons[op.name], op.command)
            else:
                self.assertIsNone(reasons[op.name], op.name)
        self.assertIn("live run 2026-11-14", reasons["fl.write.channel.solo"])
        record = reasons["fl.write.automation.record_value"]
        self.assertIn("2026-11-15", record)
        self.assertIn("active playback", record)
        self.assertIn("recording to be enabled", record)
        live = set(registry.native_evidence_overrides())
        self.assertTrue(all(op.routes[0].evidence == ("native_test" if op.name in live else "synthetic_test")
                            for op in self.OPS if op.command not in documented))

    def test_native_evidence_file_matches_the_live_report(self):
        overrides = registry.native_evidence_overrides()
        writes = {name for name in overrides if name.startswith(write_rules.PREFIX)}
        self.assertEqual(len(writes), 50)   # slot_mix and step_set from 23.12; +4 on 16.11.2026 (pattern.move, channel.swing, general.main_swing, channel.trigger_note); 4 from the 13.11 run, 14.11 runs, plugin.param_option, add_markers, pattern.clone and prepare_piano_roll from 15.11
        # every read scope except shuffle (F48) = 20, plus fl.project.open, fl.project.edit_notes, the composite
        # solo_safe, the composite automation.record, eight gopher operations and the 31 file/analysis operations
        # exercised for real on real workspace data on 15.11 (docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md)
        self.assertEqual(len(overrides) - len(writes), 69)   # +3 on 16.11.2026: shuffle, shuffle_rec, channel_swing
        self.assertEqual(len([n for n in overrides if n.startswith("fl.state.")]), 26)
        by_name = {op.name: op for op in registry.operations()}
        for name, entry in overrides.items():
            self.assertEqual(by_name[name].routes[0].evidence, "native_test", name)
            self.assertIn(entry["date"], ("2026-11-13", "2026-11-14", "2026-11-15", "2026-11-16", "2026-11-19", "2026-12-23"))
        self.assertEqual(by_name["fl.state.shuffle"].routes[0].evidence, "native_test")   # 16.11.2026
        # every write operation is either proven live or documented-only (not selectable); none is merely synthetic
        # project.save awaits the Codex review of its session binding (documented, not selectable)
        for op in registry.operations():
            if op.name.startswith(write_rules.PREFIX):
                self.assertEqual(op.routes[0].evidence == "native_test", op.name in overrides, op.name)
                self.assertIn(op.routes[0].evidence, ("native_test", "documented"), op.name)

    def test_native_evidence_naming_a_missing_operation_fails(self):
        known = {op.name for op in registry.operations()}
        good = {"date": "2026-11-13", "source": "x"}
        registry.check_native_evidence({"fl.write.mixer.volume_db": good}, known)
        with self.assertRaises(ValueError):
            registry.check_native_evidence({"fl.write.mixer.no_such_thing": good}, known)
        with self.assertRaises(ValueError):
            registry.check_native_evidence({"fl.write.mixer.volume_db": {"date": "2026-11-13"}}, known)

    def test_describe_exposes_args_and_guards(self):
        described = {item["name"]: item for item in registry.describe(LIVE)}
        json.dumps(described)
        volume = described["fl.write.mixer.volume"]
        self.assertEqual(volume["tool"], "fl_set")
        self.assertEqual(volume["command"], "mixer.set_volume")
        self.assertTrue(volume["args"]["track"]["required"])
        self.assertEqual(volume["guards"]["identity"], ["expected_before.mixer_target"])
        self.assertTrue(volume["guards"]["session_fingerprint"])
        self.assertEqual(volume["guards"]["expected_before"]["required_keys"], ["value", "mixer_target"])
        self.assertEqual(volume["verify"], {"read": "mixer.track", "checks": ["volume"]})
        send = described["fl.write.mixer.send"]["guards"]["identity"]
        self.assertEqual(send, ["expected_before.mixer_target", "expected_before.mixer_destination_target"])
        self.assertEqual(described["fl.write.sequencer.set"]["guards"]["identity"], ["expected_digest"])
        self.assertIsNone(described["fl.write.sequencer.set"]["guards"]["expected_before"])
        self.assertIsNone(described["fl.write.plugin.param"]["verify"])
        self.assertTrue(described["fl.write.plugin.select_preset"]["args"]["target_fingerprint"]["required"])

    def test_short_names_follow_the_design(self):
        names = {op.name[len(write_rules.PREFIX):] for op in self.OPS}
        for expected in ("mixer.volume_db", "mixer.select_track", "channel.mix", "plugin.select_preset",
                         "pattern.length", "transport.tempo", "transport.stop", "project.undo", "sequencer.set",
                         "project.save_new_version", "session.write_mode"):
            self.assertIn(expected, names)

    def test_rules_file_documents_every_null_verify(self):
        for op in self.OPS:
            if op.verify is None:
                self.assertTrue(op.rules["verify_null_reason"], op.name)
            else:
                self.assertTrue(op.verify["cite"], op.name)

    def test_tolerances_come_from_documented_sources(self):
        by_command = {op.command: op for op in self.OPS}
        tol = lambda command, index=0: by_command[command].verify["checks"][index]  # noqa: E731
        self.assertEqual(tol("mixer.set_volume")["tol"], 1e-4)
        self.assertEqual(tol("mixer.set_stereo_separation")["tol"], 1 / 128 + 1e-6)
        self.assertEqual(tol("transport.set_tempo")["tol"], 1e-3)
        self.assertEqual((tol("mixer.set_volume_db")["tol_arg"], tol("mixer.set_volume_db")["tol_default"]),
                         ("tolerance_db", 0.1))
        for op in self.OPS:  # no check invents a tolerance: each number check has one of the three sources
            for check in (op.verify or {"checks": []})["checks"]:
                if check["kind"] == "number":
                    self.assertTrue("tol" in check or "tol_arg" in check, (op.name, check))

    def test_documented_operations_args_are_typed(self):
        spec = {op.command: op.args for op in self.OPS}
        self.assertEqual(spec["arrangement.add_markers"]["markers"]["type"], "object_list")
        self.assertEqual(spec["sequencer.set"]["updates"]["max"], 256)


class TestOperationsDocument(unittest.TestCase):
    def test_committed_document_is_up_to_date(self):
        committed = (ROOT / "docs" / "WRITE-OPERATIONS.md").read_text(encoding="utf-8")
        self.assertEqual(committed, write_rules.operations_markdown(),
                         "run: python -m fl_studio.write_rules --write")

    def test_document_lists_every_operation(self):
        text = write_rules.operations_markdown()
        for op in TestRegistry.OPS:
            self.assertIn(f"`{op.command}`", text)


# ------------------------------------------------------------------ samples built from the rules

def _sample_value(spec, index=1):
    kind = spec["type"]
    if "enum" in spec:
        return spec["enum"][0]
    if kind == "bool":
        return True
    if kind == "int" or kind == "int_or_str":
        low = spec.get("min", 0)
        return min(max(low, index), spec.get("max", 1 << 30))
    if kind == "number":
        return spec.get("min", 0.0) if spec.get("min", 0.0) == spec.get("max", 1.0) else min(max(0.5, spec.get("min", 0.5)), spec.get("max", 0.5))
    if kind == "str":
        return "a" * 64 if "regex" in spec else "x"
    if kind == "object_list":
        return [{key: _sample_value(rule) for key, rule in spec["items"].items()}]
    if kind == "mixer_identity":
        return {"track_index": index, "name": "n", "color_rgba": 0}
    if kind == "sorted_int_list":
        return [1]
    raise AssertionError(kind)


def sample_call(op):
    """A valid (args, expected_before) pair for the operation, built only from its spec and rules."""
    args = {name: _sample_value(spec) for name, spec in op.args.items() if spec.get("required")}
    for group in op.rules.get("args_any_of", []):
        if not any(name in args for name in group):
            args[group[0]] = _sample_value(op.args[group[0]])
    if op.rules.get("cross") == "plugin_target":
        args.update(track=1, slot=0)
    rule = op.rules.get("expected_before")
    if rule is None:
        return args, None
    names = list(rule["required"]) + ([rule["any_of"][0]] if rule["any_of"] and not any(
        key in rule["required"] for key in rule["any_of"]) else [])
    names = names or [sorted(rule["keys"])[0]]
    index = args.get("track", args.get("destination", 1))
    before = {}
    for name in names:
        spec = rule["keys"][name]
        before[name] = ({"track_index": args.get("to", 1), "name": "n", "color_rgba": 0}
                        if name == "mixer_destination_target" else
                        {"track_index": index, "name": "n", "color_rgba": 0} if name == "mixer_target"
                        else _sample_value(spec))
    return args, before


def _put(data, path, value, args):
    """Create ``a.b[key=@arg].c = value`` inside ``data``."""
    parts = path.split(".")
    for position, segment in enumerate(parts):
        name, _, selector = segment.partition("[")
        if name.startswith("@"):
            name = str(args[name[1:]])
        last = position == len(parts) - 1
        if not selector:
            if last:
                data[name] = value
            else:
                data = data.setdefault(name, {})
            continue
        key, _, argname = selector.rstrip("]").partition("=@")
        rows = data.setdefault(name, [])
        row = next((item for item in rows if item[key] == args[argname]), None)
        if row is None:
            row = {key: args[argname]}
            rows.append(row)
        if last:
            row.update(value if isinstance(value, dict) else {})
            return
        data = row


def build_read(rule, args, before, wrong=False):
    """A read result that satisfies (or, with ``wrong``, contradicts) every applicable check of the rule."""
    data = {}
    for check in rule["checks"]:
        if check["kind"] in ("markers_added", "pattern_moved"):
            continue   # whole-list comparisons against a baseline read: covered by TestBaselineReads
        expected = write._expected(check, args, before)
        if expected is write._MISSING:
            continue
        kind = check["kind"]
        if kind == "exclusive_true":
            data[check["path"]] = [{check["key"]: expected, check["field"]: not wrong},
                                   {check["key"]: expected + 1, check["field"]: wrong}]
        elif kind == "step_updates":
            cells = [0] * (max(item["step_index"] for item in expected) + 1)
            for item in expected:
                cells[item["step_index"]] = int(item["enabled"] != wrong)
            data["cells"] = cells
        elif kind == "present":
            if expected != wrong:
                _put(data, check["path"], {}, args)
        elif kind == "singleton_list":
            _put(data, check["path"], [expected + 1 if wrong else expected], args)
        else:
            value = expected
            if wrong:
                value = (expected + 5.0 if kind == "number" else expected ^ 1 if kind == "color24" else
                         expected + 1 if kind == "exact" else expected + "!" if kind == "text" else not expected)
            _put(data, check["path"], value, args)
    return data


class TestSamples(unittest.TestCase):
    def test_every_sample_passes_local_validation(self):
        for op in TestRegistry.OPS:
            args, before = sample_call(op)
            self.assertIsNone(write._args_problem(op, args), (op.name, args))
            self.assertIsNone(write._guard_problem(op, args, SESSION, before), (op.name, before))

    def test_every_verify_rule_accepts_a_matching_read_and_rejects_a_wrong_one(self):
        checked = 0
        for op in TestRegistry.OPS:
            if op.verify is None or op.verify.get("baseline"):
                continue   # baseline rules (pattern.move, arrangement.add_markers): TestBaselineReads
            args, before = sample_call(op)
            good = write.run_checks(op.verify, build_read(op.verify, args, before), args, before)
            bad = write.run_checks(op.verify, build_read(op.verify, args, before, wrong=True), args, before)
            self.assertTrue(good and all(item["ok"] for item in good), (op.name, good))
            self.assertTrue(bad and not any(item["ok"] for item in bad), (op.name, bad))
            checked += 1
        self.assertEqual(checked, 45)

    def test_tolerance_edges(self):
        op = next(o for o in TestRegistry.OPS if o.command == "mixer.set_volume")
        rule, args = op.verify, {"track": 3, "value": 0.5}
        self.assertTrue(write.run_checks(rule, {"volume": 0.50009}, args, None)[0]["ok"])
        self.assertFalse(write.run_checks(rule, {"volume": 0.50011}, args, None)[0]["ok"])
        self.assertFalse(write.run_checks(rule, {"volume": None}, args, None)[0]["ok"])
        self.assertFalse(write.run_checks(rule, {}, args, None)[0]["ok"])
        db = next(o for o in TestRegistry.OPS if o.command == "mixer.set_volume_db").verify
        self.assertTrue(write.run_checks(db, {"volume_db": -6.05}, {"volume_db": -6.0}, None)[0]["ok"])
        self.assertFalse(write.run_checks(db, {"volume_db": -6.2}, {"volume_db": -6.0}, None)[0]["ok"])
        self.assertTrue(write.run_checks(db, {"volume_db": -6.2}, {"volume_db": -6.0, "tolerance_db": 0.5}, None)[0]["ok"])

    def test_bool_checks_accept_the_zero_one_ints_fl_reports(self):
        """Live 13.11: mixer muted and project playing come back as 0/1 ints, not bools."""
        mute = next(o for o in TestRegistry.OPS if o.command == "mixer.set_mute").verify
        for actual, muted, ok in ((1, True, True), (0, False, True), (0, True, False), (1, False, False),
                                  (True, True, True), (2, True, False), (None, True, False), ("1", True, False)):
            with self.subTest(actual=actual, muted=muted):
                self.assertEqual(write.run_checks(mute, {"muted": actual}, {"track": 3, "muted": muted}, None)[0]["ok"], ok)

    def test_undo_expects_one_step_back(self):
        rule = next(o for o in TestRegistry.OPS if o.command == "project.undo").verify
        self.assertTrue(write.run_checks(rule, {"position": 4}, {}, {"position": 5})[0]["ok"])
        self.assertFalse(write.run_checks(rule, {"position": 5}, {}, {"position": 5})[0]["ok"])


# ------------------------------------------------------------------ guards: nothing is sent without them

class TestGuards(WriterCase):
    def refused(self, receipt, code):
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("refused", code, False), receipt)
        self.assertEqual(self.client.calls, [], "a refusal must send nothing, not even a ping")

    def test_every_operation_refuses_without_each_guard(self):
        attempts = 0
        for op in TestRegistry.OPS:
            if op.rules.get("special") == "write_mode" or op.routes[0].evidence == "documented":
                continue
            args, before = sample_call(op)
            short = op.name[len(write_rules.PREFIX):]
            self.refused(self.writer.write(short, args, None, before, tool=op.tool), "GUARD_MISSING")
            self.refused(self.writer.write(short, args, "", before, tool=op.tool), "GUARD_MISSING")
            self.refused(self.writer.write(short, args, "XYZ", before, tool=op.tool), "GUARD_INVALID")
            attempts += 3
            rule = op.rules["expected_before"]
            if rule is None:
                self.refused(self.writer.write(short, args, SESSION, {"x": 1}, tool=op.tool), "GUARD_FORBIDDEN")
                attempts += 1
            else:
                self.refused(self.writer.write(short, args, SESSION, None, tool=op.tool), "GUARD_MISSING")
                self.refused(self.writer.write(short, args, SESSION, {}, tool=op.tool), "GUARD_MISSING")
                self.refused(self.writer.write(short, args, SESSION, dict(before, bogus=1), tool=op.tool), "GUARD_INVALID")
                attempts += 3
                for key in rule["required"]:  # identity keys and mandatory values, one at a time
                    partial = {k: v for k, v in before.items() if k != key}
                    receipt = self.writer.write(short, args, SESSION, partial, tool=op.tool)
                    self.refused(receipt, "GUARD_MISSING")
                    self.assertEqual(receipt["path"], f"expected_before.{key}" if partial else "expected_before")
                    attempts += 1
            for name, spec in op.args.items():  # identity arguments (target_fingerprint, expected_digest)
                if spec.get("required") and name in write_rules.IDENTITY_NAMES:
                    receipt = self.writer.write(short, {k: v for k, v in args.items() if k != name}, SESSION, before,
                                                tool=op.tool)
                    self.refused(receipt, "GUARD_MISSING")
                    attempts += 1
        self.assertGreater(attempts, 200)
        self.assertEqual(len(self.log), attempts)  # exactly one line per attempt, refusals included

    def test_identity_must_describe_the_addressed_track(self):
        bad = {"value": 0.8, "mixer_target": dict(TRACK_ID, track_index=4)}
        self.refused(self.volume(expected_before=bad), "GUARD_INVALID")
        send = dict(operation="mixer.send", args={"track": 3, "to": 5, "enabled": True}, session_fingerprint=SESSION)
        before = {"value": False, "mixer_target": TRACK_ID, "mixer_destination_target": dict(TRACK_ID, track_index=6)}
        self.refused(self.writer.write(expected_before=before, **send), "GUARD_INVALID")
        self.refused(self.writer.write(expected_before={"value": False, "mixer_target": TRACK_ID}, **send), "GUARD_MISSING")

    def test_tool_check_and_unknown_operation(self):
        receipt = tools.fl_set("pattern.select", {"pattern": 1}, SESSION, {"current_pattern_number": 1},
                               writer=self.writer)
        self.refused(receipt, "WRONG_TOOL")
        self.assertEqual(receipt["correct_tool"], "fl_patterns")
        self.refused(tools.fl_patterns("mixer.volume", {}, SESSION, {}, writer=self.writer), "WRONG_TOOL")
        self.refused(tools.fl_transport("nothing.here", {}, SESSION, {}, writer=self.writer), "UNKNOWN_OPERATION")
        self.refused(tools.fl_set(None, {}, SESSION, {}, writer=self.writer), "UNKNOWN_OPERATION")
        self.refused(self.writer.write("mixer.volume", {}, SESSION, {}, tool="fl_save_version"), "WRONG_TOOL")
        self.refused(self.writer.write("session.write_mode", {"enabled": True}, SESSION, None), "USE_SET_WRITE_MODE")
        self.refused(self.writer.write("creative.no_such_navigation", {}, SESSION, None), "UNKNOWN_OPERATION")
        self.assertEqual(len(self.log), 7)

    def test_argument_validation(self):
        good = {"track": 3, "value": 0.5}
        before = {"value": 0.8, "mixer_target": TRACK_ID}
        for args, path in (({**good, "extra": 1}, "args.extra"), ({"track": 3}, "args.value"),
                           ({"track": "3", "value": 0.5}, "args.track"), ({"track": True, "value": 0.5}, "args.track"),
                           ({"track": 126, "value": 0.5}, "args.track"), ({"track": 3, "value": 1.5}, "args.value"),
                           ({"track": 3, "value": float("nan")}, "args.value"), ("nope", "args"),
                           ({**good, "session_fingerprint": SESSION}, "args.session_fingerprint"),
                           ({**good, "expected_before": 1}, "args.expected_before")):
            receipt = self.writer.write("mixer.volume", args, SESSION, before)
            self.refused(receipt, "INVALID_ARGUMENT")
            self.assertEqual(receipt["path"], path)
        self.refused(self.writer.write("mixer.name", {"track": 3, "name": ""}, SESSION,
                                       {"value": "Kick", "mixer_target": TRACK_ID}), "INVALID_ARGUMENT")
        self.refused(self.writer.write("channel.mix", {"channel": 0, "index_scope": "global"}, SESSION,
                                       {"channel_fingerprint": "a" * 64}), "INVALID_ARGUMENT")  # needs volume/pan/muted
        self.refused(self.writer.write("channel.mix", {"channel": 0, "index_scope": "local", "volume": 0.5}, SESSION,
                                       {"channel_fingerprint": "a" * 64}), "INVALID_ARGUMENT")
        self.refused(self.writer.write("channel.route_to_mixer", {"channel": 0, "index_scope": "global", "destination": -1},
                                       SESSION, {"channel_fingerprint": "a" * 64, "mixer_target": TRACK_ID}),
                     "INVALID_ARGUMENT")

    def test_plugin_target_rules(self):
        before = {"target_fingerprint": "a" * 64, "parameter_name": "Cutoff"}
        base = {"index": 1, "value": 0.5}
        for target in ({"track": 1}, {"track": 1, "slot": 10}, {"track": 1, "slot": 0, "channel": 2},
                       {"target_kind": "channel_generator", "channel": 1},
                       {"target_kind": "channel_generator", "channel": 1, "use_global_index": True, "index_scope": "global",
                        "track": 1}):
            self.refused(self.writer.write("plugin.param", {**base, **target}, SESSION, before), "INVALID_ARGUMENT")

    def test_documented_operations_are_refused_by_default(self):
        for short in ("automation.record_value", "channels.rerollLoopStarterLoop"):
            op = next(o for o in TestRegistry.OPS if o.name == write_rules.PREFIX + short)
            args, before = sample_call(op)
            receipt = self.writer.write(short, args, SESSION, before)
            self.refused(receipt, "EVIDENCE_TOO_LOW")
            self.assertIn("evidence:documented<synthetic_test", receipt["unmet"])

    def test_missing_route_predicate_refuses(self):
        writer = write.GuardedWriter(midi.MidiBridge(lambda: self.client), workspace=self.root,
                                     predicates=LIVE | {"fl_running": lambda: False}, expected_source_sha256=SOURCE)
        receipt = writer.write("mixer.volume", {"track": 3, "value": 0.5}, SESSION,
                               {"value": 0.8, "mixer_target": TRACK_ID})
        self.refused(receipt, "NO_ROUTE")
        self.assertEqual(receipt["unmet"], ["fl_running"])


# ------------------------------------------------------------------ pre-read

class TestPreread(WriterCase):
    def assertNoWrite(self, receipt, code):
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", code), receipt)
        self.assertEqual(self.client.sent("mixer.set_volume"), [])
        self.assertFalse(self.latch_file.exists())

    def test_session_changed(self):
        self.client._peer_identity = (OTHER_SESSION, SOURCE)
        receipt = self.volume()
        self.assertNoWrite(receipt, "SESSION_CHANGED")
        self.assertEqual(receipt["preread"]["session_fingerprint"], OTHER_SESSION)
        self.assertEqual([name for name, _ in self.client.calls], ["ping"])

    def test_write_mode_off(self):
        self.client.write_mode = False
        self.assertNoWrite(self.volume(), "WRITE_MODE_OFF")

    def test_bridge_source_hash_mismatch_and_unknown_hash(self):
        self.client._peer_identity = (SESSION, "d" * 64)
        self.assertNoWrite(self.volume(), "BRIDGE_SOURCE_MISMATCH")
        self.client._peer_identity = (SESSION, None)
        self.assertNoWrite(self.volume(), "BRIDGE_SOURCE_MISMATCH")

    def test_preread_failure_refuses(self):
        self.client.calls = []
        self.client.write_mode = None
        client = self.client
        original = client.call

        def failing(cmd, **args):
            if cmd == "ping":
                raise BridgeUnavailableError("no FL")
            return original(cmd, **args)
        client.call = failing
        self.assertNoWrite(self.volume(), "PREREAD_FAILED")

    def test_unwritable_log_refuses_before_anything_is_sent(self):
        (self.root / "state").mkdir()
        (self.root / "state" / "write-log.jsonl").mkdir()  # a directory: cannot be opened for appending
        receipt = self.volume()
        self.assertEqual(receipt["code"], "LOG_UNWRITABLE")
        self.assertEqual(self.client.calls, [])


# ------------------------------------------------------------------ outcomes, latch, receipts

class TestWrite(WriterCase):
    def test_applied_and_verified(self):
        receipt = self.volume()
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["verified"]), (True, "applied", True))
        self.assertEqual(receipt["evidence"], "native_test")  # fl.write.mixer.volume is in native_evidence.json
        self.assertEqual(self.client.sent("mixer.set_volume"),
                         [{"track": 3, "value": 0.5, "session_fingerprint": SESSION,
                           "expected_before": {"value": 0.8, "mixer_target": TRACK_ID}}])
        self.assertEqual([name for name, _ in self.client.calls], ["ping", "mixer.track", "mixer.set_volume", "mixer.track"])
        self.assertEqual(self.client.sent("mixer.track"), [{"track": 3}, {"track": 3}],
                         "one snapshot read before the write, one independent post-read after it")
        self.assertEqual(receipt["postread"]["checks"][0]["ok"], True)
        self.assertIsNone(self.writer.latch())
        self.assertFalse(self.latch_file.exists())
        json.dumps(receipt)

    def test_signed_colours_from_a_read_are_sent_as_the_same_unsigned_bits(self):
        op = next(o for o in TestRegistry.OPS if o.command == "mixer.set_color")
        before = {"value": -10261391, "mixer_target": {"track_index": 2, "name": "x", "color_rgba": -1}}
        sent = write._unsigned_colours(op, before)
        self.assertEqual((sent["value"], sent["mixer_target"]["color_rgba"]), (4284705905, 4294967295))
        self.assertEqual(before["value"], -10261391)  # the caller's object is left alone

    def test_write_log_has_exactly_one_line_per_attempt(self):
        self.volume()
        self.volume(session_fingerprint=None)
        self.client.reads["mixer.track"] = seq({"volume": 0.8}, {"volume": 0.9})
        self.volume()  # applied but contradicted -> latch
        self.volume()  # latched
        lines = self.log
        self.assertEqual([line["outcome"] for line in lines], ["applied", "refused", "applied", "refused"])
        self.assertEqual([line.get("code") for line in lines], [None, "GUARD_MISSING", None, "WRITES_LATCHED"])
        for line in lines:
            self.assertEqual(line["kind"], "write")
            for key in ("time", "operation", "command", "args", "guards", "outcome", "verified", "latch_id"):
                self.assertIn(key, line)
        self.assertEqual(lines[0]["operation"], "fl.write.mixer.volume")
        self.assertEqual(lines[0]["command"], "mixer.set_volume")
        self.assertEqual(lines[0]["guards"]["session_fingerprint"], SESSION)
        self.assertEqual(lines[0]["preread"]["session_fingerprint"], SESSION)
        self.assertEqual((lines[0]["bridge_result"]["command"], lines[0]["bridge_result"]["verified"]),
                         ("mixer.set_volume", True))
        self.assertTrue(lines[0]["execution_proof"]["ok"])
        self.assertEqual(lines[0]["postread"]["read"], "mixer.track")
        self.assertEqual(lines[2]["latch_id"], self.writer.latch()["latch_id"])

    def test_applied_but_postread_differs_latches(self):
        self.client.reads["mixer.track"] = seq({"volume": 0.8}, {"volume": 0.9})
        receipt = self.volume()
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["verified"]), (False, "applied", False))
        latch = json.loads(self.latch_file.read_text(encoding="utf-8"))
        self.assertEqual(set(latch) >= {"latch_id", "created_at", "reason", "operation", "command", "outcome",
                                        "verified", "receipt"}, True)
        self.assertEqual((latch["latch_id"], latch["operation"], latch["verified"]),
                         (receipt["latch_id"], "fl.write.mixer.volume", False))
        self.assertEqual(latch["receipt"]["guards"]["session_fingerprint"], SESSION)

    def test_postread_failure_counts_as_unverified(self):
        reads = []

        def read(args):  # the pre-write snapshot succeeds; only the post-read fails
            reads.append(args)
            if len(reads) > 1:
                raise BridgeError("read failed")
            return {"volume": 0.8}
        self.client.reads["mixer.track"] = read
        receipt = self.volume()
        self.assertEqual(len(reads), 2)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
        self.assertEqual(receipt["postread"]["code"], "POSTREAD_FAILED")
        self.assertTrue(self.latch_file.exists())

    def test_bridge_verified_false_latches_even_when_the_read_agrees(self):
        self.client.writes["mixer.set_volume"] = {"command": "mixer.set_volume", "verified": False}
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["bridge_verified"]), ("applied", False, False))
        self.assertTrue(self.latch_file.exists())

    def test_timeout_is_unknown_latches_and_is_sent_exactly_once(self):
        self.client.writes["mixer.set_volume"] = TimeoutError("no answer")
        receipt = self.volume()
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["code"]), (False, "unknown", "TIMEOUT"))
        self.assertEqual(len(self.client.sent("mixer.set_volume")), 1)
        self.assertEqual(len(self.client.sent("mixer.track")), 1,
                         "only the pre-check read: no read of any kind after an unknown outcome")
        self.assertTrue(self.latch_file.exists())
        again = self.volume()
        self.assertEqual(again["code"], "WRITES_LATCHED")
        self.assertEqual(len(self.client.sent("mixer.set_volume")), 1, "no second send, ever")

    def test_handler_not_entered_is_refused_without_latch(self):
        self.client.writes["mixer.set_volume"] = BridgeError("FL Studio rejected 'mixer.set_volume': stale",
                                                             mixer_outcome=mixer_outcome())
        receipt = self.volume()
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["code"]), (False, "refused", "BRIDGE_REJECTED"))
        self.assertIn("not_executed", receipt["proof"])
        self.assertEqual(receipt["bridge_error"]["mixer_outcome"]["handler_steps_started"], 0)
        self.assertFalse(self.latch_file.exists())
        self.client.writes["mixer.set_volume"] = {"verified": True}
        self.assertTrue(self.volume()["ok"], "a refusal does not block the next write")

    def test_stale_target_is_refused_and_handler_error_is_unknown(self):
        self.client.writes["mixer.set_volume"] = BridgeStaleTargetError("stale")
        self.assertEqual(self.volume()["outcome"], "refused")
        self.assertFalse(self.latch_file.exists())
        self.client.writes["mixer.set_volume"] = BridgeError("FL Studio rejected 'x': ValueError: plain")
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "BRIDGE_REJECTED"))
        self.assertTrue(self.latch_file.exists())

    def test_select_preset_outcome_must_be_verified(self):
        args = {"track": 1, "slot": 0, "preset_name": "Warm", "target_fingerprint": "a" * 64}
        call = dict(operation="plugin.select_preset", args=args, session_fingerprint=SESSION,
                    expected_before={"name": "Cold"})
        self.client.writes["plugin.select_preset"] = {"outcome": "not_reached", "verified": False}
        receipt = self.writer.write(**call)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "OUTCOME_NOT_VERIFIED"))
        self.assertTrue(self.latch_file.exists())

    def test_select_preset_verified_compares_the_name(self):
        args = {"track": 1, "slot": 0, "preset_name": "Warm", "target_fingerprint": "a" * 64}
        self.client.writes["plugin.select_preset"] = {"outcome": "verified", "verified": True}
        self.client.reads["plugin.current_preset"] = {"current_preset_name": "Warm"}
        receipt = self.writer.write("plugin.select_preset", args, SESSION, {"name": "Cold"})
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))
        self.assertEqual(self.client.sent("plugin.current_preset"), [{"track": 1, "slot": 0}],
                         "before {name} maps onto no field of the read: only the post-read is made")

    def test_null_verify_reports_null_with_reason(self):
        args = {"track": 1, "slot": 0, "index": 4, "value": 0.5}
        before = {"target_fingerprint": "a" * 64, "parameter_name": "Cutoff"}
        receipt = self.writer.write("plugin.param", args, SESSION, before)
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["verified"]), (True, "applied", None))
        self.assertIn("display", receipt["postread"]["note"])
        self.assertEqual([name for name, _ in self.client.calls], ["ping", "plugin.set_param"])
        self.assertFalse(self.latch_file.exists())

    def test_unchecked_arguments_are_reported(self):
        self.client.reads["patterns.list"] = seq({"patterns": [{"pattern": 2, "name": "x"}]},
                                                 {"patterns": [{"pattern": 2, "name": "Verse"}]})
        receipt = self.writer.write("pattern.identity", {"pattern": 2, "name": "Verse", "color": 5}, SESSION, {"name": "x"})
        self.assertEqual((receipt["verified"], receipt["postread"]["not_independently_checked"]), (True, ["color"]))
        self.assertIs(receipt["verified_complete"], False, "color was not read back: only the checked part is verified")
        self.assertIn("partially verified", receipt["summary"])
        self.assertIn("color", receipt["summary"])
        self.client.reads["patterns.list"] = {"patterns": [{"pattern": 2, "name": "Verse"}]}
        color_only = self.writer.write("pattern.identity", {"pattern": 2, "color": 5}, SESSION, {"color": 1})
        self.assertIsNone(color_only["verified"])
        self.assertEqual(color_only["postread"]["note"], "no check applies to the supplied arguments")

    def test_sequencer_set_without_expected_before(self):
        self.client.reads["sequencer.get"] = seq({"cells": [0, 0, 0, 0], "digest": "d"},
                                                 {"cells": [0, 1, 0, 0], "digest": "e"})
        receipt = self.writer.write("sequencer.set", {"pattern": 1, "channel": 0, "index_scope": "global",
                                                       "expected_digest": "d", "updates": [{"step_index": 1, "enabled": True}]},
                                    SESSION, None)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))
        sent = self.client.sent("sequencer.set")[0]
        self.assertNotIn("expected_before", sent)
        self.assertEqual(self.client.sent("sequencer.get"), [{"pattern": 1, "channel": 0, "index_scope": "global"}] * 2,
                         "the pre-check compares expected_digest with the live digest, then the post-read")

    def test_transport_write_through_the_tool(self):
        self.client.reads["project.info"] = seq({"tempo_bpm": 120}, {"tempo_bpm": 128.0005})
        receipt = tools.fl_transport("transport.tempo", {"tempo_bpm": 128}, SESSION, {"tempo_bpm": 120}, writer=self.writer)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))
        self.client.reads["project.info"] = seq({"tempo_bpm": 120}, {"tempo_bpm": 128.01})
        off = tools.fl_transport("transport.tempo", {"tempo_bpm": 128}, SESSION, {"tempo_bpm": 120}, writer=self.writer)
        self.assertEqual((off["outcome"], off["verified"]), ("applied", False))
        self.assertEqual(tools.fl_transport("transport.tempo", {"tempo_bpm": 128}, SESSION, {"tempo_bpm": 120},
                                            writer=self.writer)["code"], "WRITES_LATCHED")

    def test_unexpected_writer_error_before_send_is_a_refusal(self):
        self.writer._verify = None  # not reached before the send; break the preread instead
        self.writer._preread = lambda session: 1 / 0
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "WRITER_ERROR"))
        self.assertEqual(self.client.sent("mixer.set_volume"), [])

    def test_unexpected_writer_error_after_send_is_unknown(self):
        self.writer._verify = lambda *args: 1 / 0
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "WRITER_ERROR"))
        self.assertTrue(self.latch_file.exists())


# ------------------------------------------------------------------ rule 4a: typed proof only

PRE_TEXT = ("FL Studio rejected 'mixer.set_volume_db': ValueError: expected_before precondition failed for mixer "
            "volume dB: expected -20.0, found 0.0; nothing was changed")
# what the bridge really sends for a precondition failure INSIDE the handler (handler entered, first step started)
ENTERED = mixer_outcome(command="mixer.set_volume_db", status="interrupted", outcome="unknown",
                        handler_steps_started=1, stage="handler_entered",
                        message="expected_before precondition failed for mixer volume dB; nothing was changed")
PARAM = {"track": 1, "slot": 0, "index": 4, "value": 0.5}
PARAM_BEFORE = {"target_fingerprint": "a" * 64, "parameter_name": "Cutoff"}


class TestTypedRefusal(WriterCase):
    """A rejection inside the handler is unknown and latches, whatever its text says. Only a typed, correlated
    before-handler structure (or a client/gate proof) makes a failed write 'refused'."""

    def setUp(self):
        super().setUp()
        self.client.reads["mixer.track"] = lambda args: {"volume_db": -20.0}

    def db(self):
        return self.writer.write("mixer.volume_db", {"track": 3, "volume_db": -20.0}, SESSION,
                                 {"volume_db": -20.0, "mixer_target": TRACK_ID})

    def reject(self, outcome=None, text=PRE_TEXT, error=None):
        self.client.writes["mixer.set_volume_db"] = error or BridgeError(text, mixer_outcome=outcome)

    def assertDoubt(self, receipt, code="BRIDGE_REJECTED"):
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", code), receipt)
        self.assertTrue(self.latch_file.exists())
        self.assertEqual(len(self.client.sent("mixer.set_volume_db")), 1)

    def test_text_and_unchanged_reads_without_any_structure_are_unknown(self):
        self.reject(None)
        receipt = self.db()
        self.assertDoubt(receipt)
        self.assertIn("no typed proof", receipt["proof"])

    def test_handler_entered_precondition_failure_stays_unknown_and_latches(self):
        self.reject(ENTERED)
        self.assertDoubt(self.db())

    def test_typed_before_handler_proof_is_a_refusal_without_latch(self):
        self.reject(mixer_outcome(command="mixer.set_volume_db"))
        receipt = self.db()
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["code"]), (False, "refused", "BRIDGE_REJECTED"))
        self.assertIn("typed", receipt["proof"])
        self.assertFalse(self.latch_file.exists())
        self.assertEqual(len(self.client.sent("mixer.set_volume_db")), 1)
        self.assertEqual(self.log[-1]["outcome"], "refused")

    def test_malformed_missing_or_foreign_mixer_structures_are_unknown(self):
        base = mixer_outcome(command="mixer.set_volume_db")
        cases = {
            "not an object": "refused",
            "missing request_id": {k: v for k, v in base.items() if k != "request_id"},
            "null request_id": dict(base, request_id=None),
            "bool request_id": dict(base, request_id=True),
            "other command": dict(base, command="mixer.set_pan"),
            "other session": dict(base, original_session=OTHER_SESSION),
            "no session": {k: v for k, v in base.items() if k != "original_session"},
            "status interrupted": dict(base, status="interrupted"),
            "outcome unknown": dict(base, outcome="unknown"),
            "stage handler_entered": dict(base, stage="handler_entered"),
            "steps missing": {k: v for k, v in base.items() if k != "handler_steps_started"},
            "yields missing": {k: v for k, v in base.items() if k != "handler_yields_completed"},
            "steps bool": dict(base, handler_steps_started=False),
            "yields bool": dict(base, handler_yields_completed=False),
            "steps float": dict(base, handler_steps_started=0.0),
            "yields one": dict(base, handler_yields_completed=1),
            "steps one": dict(base, handler_steps_started=1),
            "verified not false": dict(base, verified=None),
        }
        for label, outcome in cases.items():
            with self.subTest(label):
                self.setUp()
                self.reject(outcome)
                self.assertDoubt(self.db())

    def test_a_request_id_the_client_did_not_send_is_foreign(self):
        self.client._id = 12
        self.reject(mixer_outcome(command="mixer.set_volume_db", request_id=11))
        self.assertDoubt(self.db())
        self.setUp()
        self.client._id = 11
        self.reject(mixer_outcome(command="mixer.set_volume_db", request_id=11))
        self.assertEqual(self.db()["outcome"], "refused")

    def test_a_timeout_stays_unknown(self):
        self.reject(error=TimeoutError("no answer"))
        self.assertDoubt(self.db(), "TIMEOUT")

    def test_the_gate_text_without_a_typed_structure_is_still_a_dispatch_refusal(self):
        text = ("FL Studio rejected 'mixer.set_volume_db': command 'mixer.set_volume_db' is prohibited\n"
                "available commands: ping")
        self.reject(None, text)
        receipt = self.db()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "BRIDGE_REJECTED"))
        self.assertIn("before any handler", receipt["proof"])

    def param(self, outcome):
        self.client.writes["plugin.set_param"] = BridgeError("rejected", parameter_outcome=outcome)
        return self.writer.write("plugin.param", PARAM, SESSION, PARAM_BEFORE)

    def test_parameter_proof_is_no_setter_call(self):
        receipt = self.param(parameter_outcome())
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "BRIDGE_REJECTED"))
        self.assertIn("no setter call", receipt["proof"])
        self.assertNotIn("not entered", receipt["proof"])
        self.assertFalse(self.latch_file.exists())

    def test_parameter_structures_that_do_not_prove_it_are_unknown(self):
        base = parameter_outcome()
        cases = {
            "setter started": dict(base, setter_calls_started=1, setter_calls_returned=1),
            "restore started": dict(base, setter_calls_started=1, restore_calls_started=1),
            "stage setter": dict(base, stage="setter"),
            "setter bool": dict(base, setter_calls_started=False),
            "restore bool": dict(base, restore_calls_started=False),
            "setter missing": {k: v for k, v in base.items() if k != "setter_calls_started"},
            "restore missing": {k: v for k, v in base.items() if k != "restore_calls_started"},
            "other command": dict(base, command="plugin.set_param_display"),
            "other session": dict(base, original_session=OTHER_SESSION),
            "no request id": dict(base, request_id=None),
            "malformed": ["validation"],
        }
        for label, outcome in cases.items():
            with self.subTest(label):
                self.setUp()
                receipt = self.param(outcome)
                self.assertEqual(receipt["outcome"], "unknown", receipt)
                self.assertTrue(self.latch_file.exists())

    def test_a_mixer_structure_on_a_parameter_write_proves_nothing(self):
        self.client.writes["plugin.set_param"] = BridgeError("rejected", mixer_outcome=mixer_outcome())
        receipt = self.writer.write("plugin.param", PARAM, SESSION, PARAM_BEFORE)
        self.assertEqual(receipt["outcome"], "unknown")


class TestStaleExpectation(WriterCase):
    """The caller's expected_before is compared with a fresh read BEFORE anything is sent."""

    def stale(self, operation, args, before, read, session=SESSION):
        command = next(op.verify["read"]["command"] for op in TestRegistry.OPS if op.name.endswith("." + operation))
        self.client.reads[command] = read
        receipt = self.writer.write(operation, args, session, before)
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("refused", "STALE_EXPECTATION", False),
                         receipt)
        self.assertEqual([name for name, _ in self.client.calls if name in midi.WRITE_COMMANDS], [], "nothing sent")
        self.assertFalse(self.latch_file.exists(), "a stale expectation never latches")
        self.assertIsNone(self.writer.latch())
        self.assertTrue(receipt["before_check"]["checks"])
        return receipt

    def test_mixer_volume_shows_expected_and_actual(self):
        receipt = self.stale("mixer.volume", {"track": 3, "value": 0.5}, {"value": 0.8, "mixer_target": TRACK_ID},
                             {"volume": 0.7})
        row = receipt["before_check"]["checks"][0]
        self.assertEqual((row["key"], row["expected"], row["actual"], row["ok"]), ("value", 0.8, 0.7, False))
        self.assertIn("expected 0.8", receipt["message"])
        self.assertIn("0.7", receipt["message"])

    def test_several_operation_kinds(self):
        sha = "b" * 64
        cases = [
            ("mixer.volume_db", {"track": 3, "volume_db": -6.0}, {"volume_db": -20.0, "mixer_target": TRACK_ID},
             {"volume_db": 0.0}),
            ("mixer.mute", {"track": 3, "muted": True}, {"value": True, "mixer_target": TRACK_ID}, {"muted": 0}),
            ("mixer.name", {"track": 3, "name": "Bass"}, {"value": "Kick", "mixer_target": TRACK_ID}, {"name": "Snare"}),
            ("mixer.send", {"track": 3, "to": 5, "enabled": True},
             {"value": True, "mixer_target": TRACK_ID,
              "mixer_destination_target": dict(TRACK_ID, track_index=5)}, {"routes": []}),
            ("channel.mix", {"channel": 0, "index_scope": "global", "muted": True},
             {"channel_fingerprint": sha, "muted": False}, {"channels": [{"index": 0, "muted": True,
                                                                          "channel_fingerprint": sha}]}),
            ("channel.mix", {"channel": 0, "index_scope": "global", "muted": True},
             {"channel_fingerprint": sha}, {"channels": [{"index": 0, "muted": False, "channel_fingerprint": "c" * 64}]}),
            ("pattern.length", {"pattern": 2, "length": 8}, {"length_beats": 4},
             {"patterns": [{"pattern": 2, "length": 16}]}),
            ("pattern.select", {"pattern": 2}, {"current_pattern_number": 1}, {"current_pattern": 3}),
            ("playlist.state", {"track": 1, "muted": True}, {"muted": False},
             {"tracks": [{"track": 1, "muted": 1}]}),
            ("transport.tempo", {"tempo_bpm": 130}, {"tempo_bpm": 120}, {"tempo_bpm": 121}),
            ("transport.loop_mode", {"loop_mode": "song"}, {"loop_mode": "pattern"}, {"loop_mode": 1}),
            ("transport.playing", {"playing": True}, {"playing": False}, {"playing": 1}),
            ("project.time_signature_numerator", {"numerator": 3}, {"numerator": 4},
             {"time_signature_numerator": 6}),
            ("project.undo", {}, {"position": 5}, {"position": 4}),
            ("sequencer.set", {"pattern": 1, "channel": 0, "index_scope": "global", "expected_digest": "d",
                               "updates": [{"step_index": 1, "enabled": True}]}, None,
             {"cells": [0, 0], "digest": "other"}),
        ]
        for operation, args, before, read in cases:
            with self.subTest(operation=operation, read=read):
                self.stale(operation, args, before, read)

    def test_a_matching_before_state_is_not_stale(self):
        self.client.reads["project.info"] = seq({"tempo_bpm": 120.0004}, {"tempo_bpm": 130})
        receipt = self.writer.write("transport.tempo", {"tempo_bpm": 130}, SESSION, {"tempo_bpm": 120})
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))
        self.assertTrue(receipt["before_check"]["checks"][0]["ok"])

    def test_every_before_check_matches_a_fresh_read_and_catches_a_stale_one(self):
        covered = 0
        for op in TestRegistry.OPS:
            spec = op.rules.get("before_checks")
            if not spec:
                continue
            args, base_before = sample_call(op)
            before, expected_args = dict(base_before or {}), dict(args)
            for key, check in spec["keys"].items():
                if "const" in check:
                    continue   # a fixed requirement, neither an argument nor part of expected_before
                if check.get("from") == "arg":
                    expected_args[key] = "d"
                else:
                    before[key] = _sample_value(op.rules["expected_before"]["keys"][key])
            self.assertTrue(spec["cite"], op.name)
            for wrong in (False, True):
                data = {}
                for key, check in spec["keys"].items():
                    expected = (check["const"] if "const" in check else
                                expected_args[key] if check.get("from") == "arg" else before[key])
                    if "map" in check:
                        expected = check["map"][expected]
                    kind = check["kind"]
                    if kind == "present":
                        if bool(expected) != wrong:
                            _put(data, check["path"], {}, expected_args)
                        continue
                    value = expected
                    if wrong:
                        value = (expected + 5.0 if kind == "number" else expected ^ 1 if kind == "color24" else
                                 expected + 1 if kind == "exact" else expected + "!" if kind == "text" else not expected)
                    _put(data, check["path"], value, expected_args)
                rows = write.before_mismatches(spec, data, expected_args, before)
                self.assertEqual(len(rows), len(spec["keys"]), op.name)
                self.assertEqual([row["ok"] for row in rows], [not wrong] * len(rows), (op.name, wrong, rows))
            covered += 1
        self.assertEqual(covered, 44)

    def test_operations_without_a_certain_mapping_skip_the_pre_check(self):
        skipped = {op.command for op in TestRegistry.OPS if not op.rules.get("before_checks")}
        self.assertEqual(skipped, {
            "mixer.select_track", "channel.select", "plugin.set_param", "plugin.set_param_display",
            "project.save_new_version", "session.set_write_mode",
            "arrangement.add_markers", "automation.record_value", "channel.trigger_note",
            "channels.rerollLoopStarterLoop", "project.save", "creative.prepare_piano_roll"})
        self.client.reads["plugin.scan_params"] = RuntimeError("must not be read")
        receipt = self.writer.write("plugin.param", PARAM, SESSION, PARAM_BEFORE)
        self.assertEqual(receipt["outcome"], "applied")
        self.assertEqual([name for name, _ in self.client.calls], ["ping", "plugin.set_param"])

    def test_an_unreadable_field_refuses_with_preread_failed(self):
        self.client.reads["mixer.track"] = {"name": "x"}
        receipt = self.writer.write("mixer.volume", {"track": 3, "value": 0.5}, SESSION,
                                    {"value": 0.8, "mixer_target": TRACK_ID})
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "PREREAD_FAILED"))
        self.assertEqual(self.client.sent("mixer.set_volume"), [])
        self.assertFalse(self.latch_file.exists())

    def test_a_failing_pre_check_read_refuses_without_sending(self):
        self.client.reads["mixer.track"] = BridgeError("read failed")
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "PREREAD_FAILED"))
        self.assertEqual(self.client.sent("mixer.set_volume"), [])
        self.assertFalse(self.latch_file.exists())


class TestReadsAreBoundToTheSession(WriterCase):
    """Every read used as evidence must come from the guarded session and an accepted bridge source."""

    def drift(self, identity):
        return lambda client: setattr(client, "_peer_identity", identity)

    def reads(self, *steps):
        """mixer.track answers; each step is (value, optional change applied to the client before answering)."""
        calls = iter(steps)

        def read(args):
            value, change = next(calls)
            if change:
                change(self.client)
            return value
        self.client.reads["mixer.track"] = read

    def test_session_change_before_the_pre_check_read_refuses_and_sends_nothing(self):
        self.reads(({"volume": 0.8}, self.drift((OTHER_SESSION, SOURCE))))
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "SESSION_CHANGED"))
        self.assertEqual(self.client.sent("mixer.set_volume"), [])
        self.assertFalse(self.latch_file.exists())

    def test_foreign_bridge_source_in_the_pre_check_read_refuses(self):
        self.reads(({"volume": 0.8}, self.drift((SESSION, "d" * 64))))
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "BRIDGE_SOURCE_MISMATCH"))
        self.assertEqual(self.client.sent("mixer.set_volume"), [])

    def test_post_read_from_another_session_is_no_evidence_and_latches(self):
        self.reads(({"volume": 0.8}, None), ({"volume": 0.5}, self.drift((OTHER_SESSION, SOURCE))))
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["ok"]), ("applied", False, False))
        self.assertEqual(receipt["postread"]["code"], "POSTREAD_SESSION_CHANGED")
        self.assertNotIn("checks", receipt["postread"], "the foreign read is not used")
        self.assertTrue(self.latch_file.exists())

    def test_post_read_from_a_foreign_bridge_source_is_no_evidence(self):
        self.reads(({"volume": 0.8}, None), ({"volume": 0.5}, self.drift((SESSION, "d" * 64))))
        receipt = self.volume()
        self.assertEqual((receipt["verified"], receipt["postread"]["code"]), (False, "POSTREAD_BRIDGE_SOURCE_MISMATCH"))

    def test_session_change_during_the_write_is_unknown_and_no_read_follows(self):
        def failing(args):
            self.client._peer_identity = (OTHER_SESSION, SOURCE)  # the client re-handshook while failing
            raise TimeoutError("no answer")
        self.client.writes["mixer.set_volume"] = failing
        self.reads(({"volume": 0.8}, None))
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "TIMEOUT"))
        self.assertEqual(len(self.client.sent("mixer.track")), 1, "no evidence is gathered from the new session")
        self.assertTrue(self.latch_file.exists())

    def test_write_mode_confirmation_read_is_bound_too(self):
        self.client.write_mode = False
        original = self.client.call

        def call(cmd, **args):
            result = original(cmd, **args)
            if cmd == "session.set_write_mode":
                self.client._peer_identity = (OTHER_SESSION, SOURCE)
            return result
        self.client.call = call
        receipt = self.writer.set_write_mode(True, SESSION)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
        self.assertTrue(self.latch_file.exists())


class TestExecutionProof(WriterCase):
    """An ok answer without the execution proof of its operation is unknown (PROOF_MISSING / PROOF_MISMATCH)."""

    def setUp(self):
        super().setUp()
        self.client.auto_proof = False

    def test_mixer_result_without_proof_is_unknown_and_latches(self):
        self.client.writes["mixer.set_volume"] = {"verified": True}
        receipt = self.volume()
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["code"]), (False, "unknown", "PROOF_MISSING"))
        self.assertTrue(self.latch_file.exists())
        self.assertEqual(len(self.client.sent("mixer.track")), 1, "no post-read: the answer is not attributable")
        self.assertFalse(receipt["execution_proof"]["ok"])

    def test_mixer_proof_present_and_matching_is_recorded(self):
        self.client.auto_proof = True
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))
        self.assertTrue(receipt["execution_proof"]["ok"])
        self.assertEqual(len(receipt["execution_proof"]["checks"]), 4)

    def test_mixer_proof_for_another_target_or_version_is_a_mismatch(self):
        good = proof_for("mixer.set_volume", {"expected_before": {"value": 0.8, "mixer_target": TRACK_ID}})
        bad = {
            "other track": dict(good, mixer_target_at_start=dict(TRACK_ID, track_index=4)),
            "other name": dict(good, mixer_target_at_start=dict(TRACK_ID, name="Snare")),
            "other colour": dict(good, mixer_target_at_start=dict(TRACK_ID, color_rgba=0x00FF00)),
            "bool index": dict(good, mixer_target_at_start=dict(TRACK_ID, track_index=True)),
            "version 1": dict(good, mixer_plan_guard_version=1),
            "version bool": dict(good, mixer_plan_guard_version=True),
            "not applied": dict(good, mixer_plan_precondition_applied=False),
            "unexpected destination": dict(good, mixer_destination_at_start=TRACK_ID),
        }
        for label, proof in bad.items():
            with self.subTest(label):
                self.setUp()
                self.client.writes["mixer.set_volume"] = dict(proof, verified=True)
                receipt = self.volume()
                self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "PROOF_MISMATCH"), receipt)
                self.assertTrue(self.latch_file.exists())

    def test_missing_single_keys_are_proof_missing(self):
        good = proof_for("mixer.set_volume", {"expected_before": {"value": 0.8, "mixer_target": TRACK_ID}})
        for key in ("mixer_plan_guard_version", "mixer_plan_precondition_applied", "mixer_target_at_start"):
            with self.subTest(key):
                self.setUp()
                self.client.writes["mixer.set_volume"] = dict({k: v for k, v in good.items() if k != key}, verified=True)
                self.assertEqual(self.volume()["code"], "PROOF_MISSING")

    def test_send_needs_both_ends(self):
        args = {"track": 3, "to": 5, "enabled": True}
        before = {"value": False, "mixer_target": TRACK_ID, "mixer_destination_target": dict(TRACK_ID, track_index=5)}
        self.client.reads["mixer.track"] = seq({"routes": []}, {"routes": []}, {"routes": []}, {"routes": [{"to": 5}]})
        good = proof_for("mixer.set_send", {"expected_before": before})
        self.client.writes["mixer.set_send"] = dict(good, mixer_destination_at_start=None, verified=True)
        self.assertEqual(self.writer.write("mixer.send", args, SESSION, before)["code"], "PROOF_MISSING")
        self.writer.ack(self.writer.latch()["latch_id"])
        self.client.writes["mixer.set_send"] = dict(good, mixer_destination_at_start=dict(TRACK_ID, track_index=6),
                                                    verified=True)
        self.assertEqual(self.writer.write("mixer.send", args, SESSION, before)["code"], "PROOF_MISMATCH")
        self.writer.ack(self.writer.latch()["latch_id"])
        self.client.writes["mixer.set_send"] = dict(good, verified=True)
        receipt = self.writer.write("mixer.send", args, SESSION, before)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True))

    def test_parameter_proof(self):
        self.client.writes["plugin.set_param"] = {"verified": True}
        self.assertEqual(self.writer.write("plugin.param", PARAM, SESSION, PARAM_BEFORE)["code"], "PROOF_MISSING")
        self.writer.ack(self.writer.latch()["latch_id"])
        good = proof_for("plugin.set_param", {"expected_before": PARAM_BEFORE})
        bad = {"other fingerprint": dict(good, parameter_target_fingerprint="b" * 64),
               "other parameter": dict(good, parameter_name_at_write="Resonance"),
               "unstable": dict(good, parameter_identity_stable=False),
               "not applied": dict(good, parameter_identity_precondition_applied=False),
               "version 2": dict(good, plugin_parameter_identity_guard_version=2)}
        for label, proof in bad.items():
            with self.subTest(label):
                self.client.writes["plugin.set_param"] = dict(proof, verified=None)
                receipt = self.writer.write("plugin.param", PARAM, SESSION, PARAM_BEFORE)
                self.assertEqual(receipt["code"], "PROOF_MISMATCH", receipt)
                self.writer.ack(self.writer.latch()["latch_id"])
        self.client.writes["plugin.set_param"] = dict(good)
        receipt = self.writer.write("plugin.param", PARAM, SESSION, PARAM_BEFORE)
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["execution_proof"]["ok"]),
                         ("applied", None, True))

    def test_operations_with_a_proof_section(self):
        names = {op.command for op in TestRegistry.OPS if op.rules.get("proof")}
        self.assertEqual(names, {"mixer.set_" + n for n in ("volume", "volume_db", "pan", "mute", "solo", "arm",
                                                           "color", "name", "stereo_separation", "eq", "send",
                                                           "send_level", "slot_enabled", "slot_mix")}
                         | {"mixer.select_track", "channel.route_to_mixer", "plugin.set_param",
                            "plugin.set_param_display", "plugin.set_param_option"})
        for op in TestRegistry.OPS:
            if op.rules.get("proof"):
                self.assertIn("recorded live", op.rules["proof"]["cite"], op.name)


class TestPartialVerification(WriterCase):
    def test_full_and_partial_flags(self):
        self.client.reads["patterns.list"] = {"patterns": [{"pattern": 2, "name": "Verse"}]}
        full = self.writer.write("pattern.identity", {"pattern": 2, "name": "Verse"}, SESSION, {"color": 1})
        self.assertEqual((full["verified"], full["verified_complete"]), (True, True))
        self.assertIn("verified by an independent read", full["summary"])
        partial = self.writer.write("pattern.identity", {"pattern": 2, "name": "Verse", "color": 5}, SESSION, {"color": 1})
        self.assertEqual((partial["ok"], partial["verified"], partial["verified_complete"]), (True, True, False))
        self.assertIn("partially verified", partial["summary"])
        none = self.writer.write("pattern.identity", {"pattern": 2, "color": 5}, SESSION, {"color": 1})
        self.assertEqual((none["verified"], none["verified_complete"]), (None, False))
        self.assertIn("not independently verified", none["summary"])


class TestMutationLock(WriterCase):
    """One lock for every mutating path; BUSY instead of waiting forever; stale lock files are replaced."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(write, "MUTATION_WAIT_S", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.lock_file = self.root / "state" / write.LOCK_FILE_NAME

    def test_lock_file_stays_and_the_os_lock_is_released_after_use(self):
        with self.writer.mutation():
            self.assertTrue(self.lock_file.exists())
            with self.writer.mutation():          # re-entrant in the same thread: one OS lock, depth counted
                self.assertEqual(write._HELD["depth"], 2)
            self.assertEqual(write._HELD["depth"], 1)
        self.assertEqual((write._HELD["depth"], write._HELD["fd"]), (0, None))
        self.assertTrue(self.lock_file.exists(), "the lock file is never deleted")
        self.assertTrue(self.volume()["ok"])
        self.assertTrue(self.lock_file.exists())

    def test_lock_is_released_after_an_exception(self):
        with self.assertRaises(RuntimeError):
            with self.writer.mutation():
                raise RuntimeError("x")
        self.assertEqual((write._HELD["depth"], write._HELD["fd"]), (0, None))

    def test_every_mutating_path_is_refused_with_busy_while_another_thread_holds_the_lock(self):
        held, release = threading.Event(), threading.Event()

        def holder():
            with self.writer.mutation():
                held.set()
                release.wait(5)
        thread = threading.Thread(target=holder)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(5))
        receipt = self.volume()
        self.assertEqual((receipt["outcome"], receipt["code"], receipt["ok"]), ("refused", "BUSY", False))
        self.assertEqual(self.client.calls, [], "nothing is sent, not even a ping")
        self.assertEqual(self.log[-1]["code"], "BUSY")
        self.assertEqual(self.writer.set_write_mode(True, SESSION)["code"], "BUSY")
        self.assertEqual(self.writer.ack("x" * 32)["code"], "BUSY")
        latch = self.writer.latch_now({"operation": "x"}, "doubt")   # a busy lock never prevents a latch
        self.assertIn("lock was busy", latch["reason"])
        release.set()
        thread.join()

    def test_a_leftover_lock_file_with_arbitrary_content_does_not_block(self):
        self.lock_file.parent.mkdir(parents=True)
        self.lock_file.write_bytes(b'{"pid": 999999, "token": "old"} \xff garbage' * 20)
        self.assertTrue(self.volume()["ok"])
        self.assertTrue(self.lock_file.exists())

    def test_two_threads_never_write_at_the_same_time(self):
        active, overlap = [0], []
        original = self.client.call

        def slow(cmd, **args):
            if cmd == "mixer.set_volume":
                active[0] += 1
                overlap.append(active[0])
                time.sleep(0.05)
                active[0] -= 1
            return original(cmd, **args)
        self.client.call = slow
        with mock.patch.object(write, "MUTATION_WAIT_S", 5.0):
            results = []
            cycle = itertools.cycle([{"volume": 0.8}, {"volume": 0.5}])  # pre-check, post-read, per serialised write
            self.client.reads["mixer.track"] = lambda args: next(cycle)

            def work():
                results.append(self.volume()["outcome"])
            threads = [threading.Thread(target=work) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(max(overlap), 1)
        self.assertEqual(results, ["applied"] * 3)


class TestLatch(WriterCase):
    def make_latch(self):
        self.client.writes["mixer.set_volume"] = TimeoutError("no answer")
        return self.volume()["latch_id"]

    def test_latch_survives_a_new_writer_instance(self):
        latch_id = self.make_latch()
        other = self.new_writer()
        receipt = other.write("mixer.volume", {"track": 3, "value": 0.5}, SESSION, {"value": 0.8, "mixer_target": TRACK_ID})
        self.assertEqual((receipt["code"], receipt["latch_id"]), ("WRITES_LATCHED", latch_id))
        self.assertEqual(other.latch()["latch_id"], latch_id)

    def test_ack_needs_the_right_id(self):
        latch_id = self.make_latch()
        for wrong in ("0" * 32, "", None, latch_id.upper(), 7):
            result = self.writer.ack(wrong)
            self.assertEqual((result["ok"], result["code"]), (False, "LATCH_ID_MISMATCH"))
        self.assertTrue(self.latch_file.exists())
        self.assertEqual(self.writer.ack(latch_id)["ok"], True)
        self.assertFalse(self.latch_file.exists())
        self.assertEqual(self.writer.ack(latch_id)["code"], "NO_LATCH")
        self.client.writes["mixer.set_volume"] = {"verified": True}
        self.assertTrue(self.volume()["ok"])
        self.assertEqual(self.log[-1]["outcome"], "applied")
        self.assertIn("ack", [line["kind"] for line in self.log])

    def test_reads_keep_working_while_latched(self):
        self.make_latch()
        self.client.reads["project.info"] = {"tempo_bpm": 120}
        answer = tools.fl_state("project", predicates=LIVE | {"fl_running": lambda: True},
                                bridge=self.writer._bridge)
        self.assertTrue(answer["ok"])

    def test_corrupt_latch_file_fails_closed_and_cannot_be_acked(self):
        (self.root / "state").mkdir()
        self.latch_file.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.volume()["code"], "WRITES_LATCHED")
        self.assertEqual(self.writer.ack("anything")["code"], "LATCH_UNREADABLE")

    def test_unwritable_latch_location_still_latches_in_memory(self):
        self.client.writes["mixer.set_volume"] = TimeoutError("no answer")
        with mock.patch("fl_studio.write.os.replace", side_effect=OSError("disk full")):
            receipt = self.volume()
        self.assertIn("latch_error", receipt)
        self.assertIsNotNone(self.writer._memory_latch)
        self.assertEqual(self.volume()["code"], "WRITES_LATCHED")
        self.assertEqual(self.new_writer().latch(), None, "only this process knows; the file could not be written")

    def test_latch_now_for_the_caller_who_found_a_doubt(self):
        receipt = self.volume()
        latch = self.writer.latch_now(receipt, "saved file differs")
        self.assertEqual(self.writer.latch()["latch_id"], latch["latch_id"])
        self.assertEqual(self.log[-1]["kind"], "latch")

    def test_ack_tool_inspects_without_clearing(self):
        latch_id = self.make_latch()
        shown = tools.fl_write_ack(writer=self.writer)
        self.assertEqual(shown["latch"]["latch_id"], latch_id)
        self.assertNotIn("receipt", shown["latch"])
        self.assertTrue(self.latch_file.exists())
        self.assertEqual(tools.fl_write_ack("bad", writer=self.writer)["code"], "LATCH_ID_MISMATCH")
        self.assertTrue(tools.fl_write_ack(latch_id, writer=self.writer)["ok"])
        self.assertIsNone(tools.fl_write_ack(writer=self.writer)["latch"])


class TestWriteMode(WriterCase):
    def test_enable_is_confirmed_by_a_second_ping(self):
        self.client.write_mode = False
        receipt = self.writer.set_write_mode(True, SESSION)
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["verified"]), (True, "applied", True))
        self.assertEqual([name for name, _ in self.client.calls], ["ping", "session.set_write_mode", "ping"])
        self.assertEqual(self.client.sent("session.set_write_mode"),
                         [{"enabled": True, "confirm_user_present": True, "session_fingerprint": SESSION}])
        self.assertEqual(self.log[-1]["kind"], "write_mode")

    def test_command_echo_is_not_trusted(self):
        self.client.write_mode = False
        self.client.writes["session.set_write_mode"] = {"enabled": True}  # echo says on, ping says off
        receipt = self.writer.set_write_mode(True, SESSION)
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False))
        self.assertTrue(self.latch_file.exists())

    def test_requires_the_observed_session_and_a_bool(self):
        for session, code in ((None, "GUARD_MISSING"), ("bad", "GUARD_INVALID"), (OTHER_SESSION, "SESSION_CHANGED")):
            receipt = self.writer.set_write_mode(True, session)
            self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", code))
        self.assertEqual(self.writer.set_write_mode("yes", SESSION)["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.client.sent("session.set_write_mode"), [])

    def test_bridge_hash_mismatch_blocks_even_write_mode(self):
        self.client._peer_identity = (SESSION, "d" * 64)
        self.assertEqual(self.writer.set_write_mode(True, SESSION)["code"], "BRIDGE_SOURCE_MISMATCH")

    def test_latch_blocks_enabling_but_not_disabling(self):
        self.client.writes["mixer.set_volume"] = TimeoutError("x")
        self.volume()
        self.assertEqual(self.writer.set_write_mode(True, SESSION)["code"], "WRITES_LATCHED")
        off = self.writer.set_write_mode(False, SESSION)
        self.assertEqual((off["outcome"], off["verified"]), ("applied", True))
        self.assertFalse(self.client.write_mode)
        self.assertEqual(self.client.sent("session.set_write_mode")[0]["confirm_user_present"], False)

    def test_write_never_switches_write_mode(self):
        self.client.write_mode = False
        self.volume()
        self.assertEqual(self.client.sent("session.set_write_mode"), [])

    def test_unknown_result_latches(self):
        self.client.write_mode = False
        self.client.writes["session.set_write_mode"] = TimeoutError("x")
        self.assertEqual(self.writer.set_write_mode(True, SESSION)["outcome"], "unknown")
        self.assertTrue(self.latch_file.exists())


class TestSaveVersion(WriterCase):
    def test_the_save_version_clears_the_session_binding_record_before_the_send(self):
        from fl_studio import session_binding
        session_binding.record(self.writer.state_dir, SESSION, self.root / "a.flp")
        seen = {}

        def send(args):
            seen["record_at_send"] = session_binding.bound_path(self.writer.state_dir, SESSION)
            return {"command": "project.save_new_version", "dispatched": True, "project_saved": False}
        self.client.writes["project.save_new_version"] = send
        tools.fl_save_version(SESSION, writer=self.writer)
        self.assertIsNone(seen["record_at_send"])                      # already gone when the command went out
        self.assertIsNone(session_binding.bound_path(self.writer.state_dir, SESSION))

    def test_the_record_is_cleared_even_when_the_save_version_is_then_refused(self):
        # implemented behaviour: cleared BEFORE the writer decides, so a refusal (write mode off here) still clears it
        from fl_studio import session_binding
        session_binding.record(self.writer.state_dir, SESSION, self.root / "a.flp")
        self.client.write_mode = False
        receipt = tools.fl_save_version(SESSION, writer=self.writer)
        self.assertEqual(receipt["outcome"], "refused")
        self.assertIsNone(session_binding.bound_path(self.writer.state_dir, SESSION))

    def test_applied_save_has_null_content_verification_and_a_reason(self):
        self.client.writes["project.save_new_version"] = {"command": "project.save_new_version", "dispatched": True,
                                                          "project_saved": False}
        receipt = tools.fl_save_version(SESSION, writer=self.writer)
        self.assertEqual((receipt["ok"], receipt["outcome"], receipt["verified"]), (True, "applied", None))
        self.assertIsNone(receipt["content_verified"])
        self.assertIn("path", receipt["content_reason"])
        self.assertEqual(self.client.sent("project.save_new_version"), [{"session_fingerprint": SESSION}])

    def test_reference_without_saved_path_is_still_null(self):
        receipt = tools.fl_save_version(SESSION, reference_flp=str(ROOT / "a.flp"), writer=self.writer)
        self.assertIsNone(receipt["content_verified"])

    def test_unreadable_files_give_null_not_false(self):
        receipt = tools.fl_save_version(SESSION, reference_flp=str(self.root / "missing.flp"),
                                        saved_flp=str(self.root / "missing2.flp"), writer=self.writer)
        self.assertIsNone(receipt["content_verified"])
        self.assertIn("comparison not possible", receipt["content_reason"])

    def test_mismatching_content_latches(self):
        original = tools.flp_verify.compare_projects
        tools.flp_verify.compare_projects = lambda *a, **k: {"verified": False, "status": "mismatch", "checks": {"x": False}}
        self.addCleanup(setattr, tools.flp_verify, "compare_projects", original)
        receipt = tools.fl_save_version(SESSION, reference_flp="ref.flp", saved_flp="new.flp", writer=self.writer)
        self.assertEqual((receipt["content_verified"], receipt["ok"]), (False, False))
        self.assertIsNotNone(self.writer.latch())

    def test_matching_content_is_reported(self):
        original = tools.flp_verify.compare_projects
        tools.flp_verify.compare_projects = lambda *a, **k: {"verified": True, "status": "matched", "checks": {"x": True}}
        self.addCleanup(setattr, tools.flp_verify, "compare_projects", original)
        receipt = tools.fl_save_version(SESSION, reference_flp="ref.flp", saved_flp="new.flp", writer=self.writer)
        self.assertEqual((receipt["content_verified"], receipt["ok"]), (True, True))

    def test_saved_path_from_the_bridge_result_is_used(self):
        self.assertEqual(tools._saved_path({"saved_path": "D:/x/y.flp"}), "D:/x/y.flp")
        self.assertIsNone(tools._saved_path({"path": "notes.txt"}))
        self.assertIsNone(tools._saved_path(None))


class TestServer(unittest.TestCase):
    def test_write_tools_are_registered_with_honest_annotations(self):
        listed = {tool.name: tool for tool in asyncio.run(server.build_server().list_tools())}
        for name in ("fl_write_mode", "fl_set", "fl_patterns", "fl_transport", "fl_save_version"):
            self.assertFalse(listed[name].annotations.read_only_hint, name)
            self.assertTrue(listed[name].annotations.destructive_hint, name)
        self.assertFalse(listed["fl_write_ack"].annotations.read_only_hint)
        self.assertEqual(listed["fl_set"].input_schema["required"], ["operation", "args", "session_fingerprint"])
        self.assertEqual(listed["fl_write_mode"].input_schema["required"], ["enabled", "session_fingerprint"])
        for word in ("latch", "fl_write_mode", "expected_before", "documented"):
            self.assertIn(word, server.INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()


class TestAcceptedSourceHashes(unittest.TestCase):
    """The installer hashes the bytes it read, so the CRLF form of the same script is accepted."""

    def test_crlf_form_of_the_catalogued_script_is_accepted_and_other_code_is_not(self):
        import hashlib
        import tempfile
        from pathlib import Path
        from unittest import mock
        from fl_studio import write_rules
        body = b"line one\nline two\n"
        lf, crlf = hashlib.sha256(body).hexdigest(), hashlib.sha256(body.replace(b"\n", b"\r\n")).hexdigest()
        with tempfile.TemporaryDirectory() as raw, mock.patch.object(write_rules, "source_sha256", return_value=lf):
            script = Path(raw) / "bridge.py"
            script.write_bytes(body.replace(b"\n", b"\r\n"))
            older = write_rules._read(write_rules.CONTRACTS_FILE)["compatible_source_sha256"]
            self.assertEqual(write_rules.accepted_source_hashes(script), frozenset({lf, crlf, *older}))
            script.write_bytes(body + b"extra = 1\n")
            self.assertEqual(write_rules.accepted_source_hashes(script), frozenset({lf}))
            self.assertEqual(write_rules.accepted_source_hashes(Path(raw) / "missing.py"), frozenset({lf}))


# ------------------------------------------------------------------ plugin.param_option (live 2026-11-15)

OPTION = {"target_kind": "channel_generator", "channel": 4, "use_global_index": True, "index_scope": "global",
          "param": 37, "option": "On", "steps": 8}
OPTION_BEFORE = {"target_fingerprint": "a" * 64, "parameter_name": "Delay", "display_text": "Off"}


class TestParamOption(WriterCase):
    def row(self, display, name="Delay", fingerprint="a" * 64):
        return {"target_fingerprint": fingerprint,
                "params": [{"index": 37, "name": name, "value": 0.0, "display": display}]}

    def test_same_display_on_another_plugin_or_parameter_is_not_verified(self):
        # Codex review 15.11: an identical On/Off label under the same index must not verify a foreign target
        for other in (self.row("On", fingerprint="b" * 64), self.row("On", name="Reverb")):
            with self.subTest(other=other):
                self.latch_file.unlink(missing_ok=True)
                self.client.reads["plugin.params"] = seq(self.row("Off"), other)
                receipt = self.option()
                self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False), receipt)
                self.assertTrue(self.latch_file.exists())

    def test_changed_target_before_the_send_refuses(self):
        for stale in (self.row("Off", fingerprint="b" * 64), self.row("Off", name="Reverb")):
            with self.subTest(stale=stale):
                self.client.reads["plugin.params"] = seq(stale)
                self.assertEqual(self.option()["code"], "STALE_EXPECTATION")
        self.assertEqual(self.client.sent("plugin.set_param_option"), [])

    def option(self, **changes):
        return self.writer.write("plugin.param_option", dict(OPTION, **changes), SESSION, OPTION_BEFORE)

    def test_is_selectable_with_native_evidence(self):
        op = next(o for o in registry.operations() if o.name == "fl.write.plugin.param_option")
        self.assertEqual(op.routes[0].evidence, "native_test")

    def test_verified_by_an_independent_display_read(self):
        self.client.reads["plugin.params"] = seq(self.row("Off"), self.row("on"))
        receipt = self.option()
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", True), receipt)
        self.assertTrue(receipt["execution_proof"]["ok"])
        self.assertEqual(receipt["postread"]["args"]["offset"], 37)
        self.assertEqual(self.client.sent("plugin.params")[0]["limit"], 1)

    def test_display_other_than_the_option_is_applied_false_and_latches(self):
        self.client.reads["plugin.params"] = seq(self.row("Off"), self.row("Off"))
        receipt = self.option()
        self.assertEqual((receipt["outcome"], receipt["verified"]), ("applied", False), receipt)
        self.assertTrue(self.latch_file.exists())

    def test_stale_display_expectation_refuses_before_sending(self):
        self.client.reads["plugin.params"] = seq(self.row("On"))
        receipt = self.option()
        self.assertEqual(receipt["code"], "STALE_EXPECTATION", receipt)
        self.assertEqual(self.client.sent("plugin.set_param_option"), [])

    def test_guards_are_mandatory(self):
        for key in ("target_fingerprint", "parameter_name", "display_text"):
            with self.subTest(key):
                before = {k: v for k, v in OPTION_BEFORE.items() if k != key}
                receipt = self.writer.write("plugin.param_option", OPTION, SESSION, before)
                self.assertEqual(receipt["code"], "GUARD_MISSING", receipt)
        self.assertEqual(self.client.sent("plugin.set_param_option"), [])

    def test_text_parameter_selector_is_refused(self):
        receipt = self.option(param="Delay")
        self.assertEqual(receipt["code"], "INVALID_ARGUMENT", receipt)

    def test_missing_proof_is_unknown(self):
        self.client.auto_proof = False
        self.client.reads["plugin.params"] = seq(self.row("Off"), self.row("On"))
        self.client.writes["plugin.set_param_option"] = {"verified": True}
        receipt = self.option()
        self.assertEqual((receipt["outcome"], receipt["code"]), ("unknown", "PROOF_MISSING"), receipt)

    def test_case_insensitive_text_rule(self):
        check = {"kind": "text_ci"}
        self.assertTrue(write._compare(check, " ON ", "on", {}))
        self.assertFalse(write._compare(check, "Off", "On", {}))
        self.assertFalse(write._compare(check, None, "On", {}))
