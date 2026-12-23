"""Tests for fl_studio.providers.gopher and the gopher_ask tool. A fake runner replaces the PowerShell adapter:
no FL Studio, no UI Automation, no process is started."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fl_studio import registry, tools, write
from fl_studio.providers import gopher

UP = {"fl_running": lambda: True, "gopher_backend_available": lambda: True}


class FakeRunner:
    """Scripted adapter: ``replies`` maps an action to a dict or an exception to raise."""

    def __init__(self, **replies):
        self.replies = {"send": {"ok": True, "status": "pending", "input_method": "value_pattern"},
                        "read": {"ok": True, "status": "completed", "complete": True,
                                 "answer_lines": ["Gopher says https://x.test/a?token=SECRET#frag"]},
                        "status": {"ok": True, "panel_open": True}, "newchat": {"ok": True}} | replies
        self.calls: list[tuple] = []

    def __call__(self, action, message="", timeout_s=30, request_id="", force=False, deadline=None, expected_prompt=""):
        self.calls.append((action, message, timeout_s, request_id))
        self.prompts = getattr(self, "prompts", []) + ([expected_prompt] if expected_prompt else [])
        reply = self.replies[action]
        if isinstance(reply, Exception):
            raise reply
        return dict(reply)

    def actions(self):
        return [call[0] for call in self.calls]


class PanelCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.paths = gopher.Paths.under(self.dir / "state", self.dir / "gopher_uia.ps1", self.dir / "log.jsonl")
        self.latched: list[tuple] = []
        self.latch_state: dict | None = None

    def panel(self, runner=None, **kwargs):
        self.runner = runner or FakeRunner()

        def on_unknown(receipt, reason):
            self.latched.append((receipt, reason))
            return {"latch_id": "L1"}
        return gopher.GopherPanel(self.paths, runner=self.runner, on_unknown=on_unknown,
                                  write_latch=lambda: self.latch_state, **kwargs)

    def write_state(self, status="pending", request_id="r1"):
        self.paths.state.parent.mkdir(parents=True, exist_ok=True)
        self.paths.state.write_text(json.dumps({"request_id": request_id, "status": status, "sent_at": "t",
                                                "fl_pid": 1, "fl_title": "FL"}), encoding="utf-8")


class TestAsk(PanelCase):
    def test_question_is_prefixed_framed_sent_once_and_read(self):
        panel = self.panel()
        result = panel.ask("What is the tempo?")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.runner.actions(), ["send", "read"])
        sent = self.runner.calls[0][1]
        self.assertIn(gopher.QUESTION_PREFIX + "What is the tempo?", sent)
        request_id = self.runner.calls[0][3]
        self.assertTrue(sent.startswith(f"STUDIO REQUEST BEGIN {request_id}\n"))
        self.assertTrue(sent.endswith(f"STUDIO REQUEST END {request_id}"))
        self.assertEqual((result["mode"], result["status"], result["untrusted_reply"]), ("question", "completed", True))
        self.assertIn("untrusted", result["note"])
        self.assertEqual(self.latched, [])

    def test_action_needs_the_confirmation_flag_and_sends_the_bare_message(self):
        panel = self.panel()
        for flag in (False, "yes", 1):
            result = panel.ask("Load a plug-in", mode="action", confirm_user_requested_change=flag)
            self.assertEqual(result["code"], "CONFIRMATION_REQUIRED")
        self.assertEqual(self.runner.calls, [])
        done = panel.ask("Load a plug-in", mode="action", confirm_user_requested_change=True)
        self.assertTrue(done["ok"], done)
        sent = self.runner.calls[0][1]
        self.assertNotIn(gopher.QUESTION_PREFIX, sent)
        self.assertIn("Load a plug-in", sent)

    def test_argument_errors_send_nothing(self):
        panel = self.panel()
        for kwargs in ({"message": ""}, {"message": "  "}, {"message": "x" * 2001}, {"message": 5},
                       {"message": "a", "mode": "bold"}, {"message": "a", "timeout_s": "5"},
                       {"message": "a", "timeout_s": True}):
            self.assertEqual(panel.ask(**kwargs)["code"], "INVALID_ARGUMENT", kwargs)
        self.assertEqual(self.runner.calls, [])

    def test_action_is_refused_while_the_write_latch_is_set_but_a_question_is_not(self):
        panel = self.panel()
        self.latch_state = {"latch_id": "L0"}
        refused = panel.ask("Do it", mode="action", confirm_user_requested_change=True)
        self.assertEqual((refused["code"], refused["latch_id"]), ("WRITES_LATCHED", "L0"))
        self.assertEqual(self.runner.calls, [])
        self.assertTrue(panel.ask("Just asking")["ok"])

    def test_timeout_is_capped_and_a_short_budget_skips_the_read(self):
        panel = self.panel()
        panel.ask("q", timeout_s=35)
        self.assertEqual(self.runner.calls[1][2], 35)
        panel.ask("q", timeout_s=0)
        self.assertEqual(self.runner.calls[3][2], 0)
        panel2 = self.panel()
        with mock.patch.object(gopher, "CALL_BUDGET_S", 1):
            result = panel2.ask("q")
        self.assertEqual(self.runner.actions(), ["send"])
        self.assertEqual((result["status"], result["complete"], result["read_skipped"]), ("pending", False, True))
        self.assertIn("reply", result["note"])

    def test_read_failure_keeps_the_pending_request(self):
        panel = self.panel(FakeRunner(read=gopher.OutOfTime("deadline")))
        result = panel.ask("q")
        self.assertEqual((result["ok"], result["status"], result["read_error"]), (True, "pending", "deadline"))

    def test_panel_missing_is_not_executed_and_does_not_block_a_retry_later(self):
        refused = {"ok": False, "status": "not_executed", "code": "PANEL_UNAVAILABLE", "error": "Gopher panel unavailable."}
        panel = self.panel(FakeRunner(send=refused))
        result = panel.ask("q", mode="action", confirm_user_requested_change=True)
        self.assertEqual((result["ok"], result["code"], result["status"]), (False, "PANEL_UNAVAILABLE", "not_executed"))
        self.assertIn("unavailable", result["message"])
        self.assertEqual(self.latched, [])
        self.runner.replies["send"] = {"ok": True, "status": "pending"}
        self.assertTrue(panel.ask("q")["ok"])  # the refusal was a clean not_executed

    def test_busy_means_nothing_was_sent(self):
        panel = self.panel(FakeRunner(send=gopher.Busy("another assistant")))
        result = panel.ask("q", mode="action", confirm_user_requested_change=True)
        self.assertEqual((result["code"], result["outcome"]), ("BUSY", "not_executed"))
        self.assertEqual(self.latched, [])


class TestUnknownSend(PanelCase):
    def test_unknown_action_latches_writes_and_blocks_any_resend(self):
        panel = self.panel(FakeRunner(send=gopher.OutOfTime("stopped at the deadline")))
        result = panel.ask("Load it", mode="action", confirm_user_requested_change=True)
        self.assertEqual((result["ok"], result["code"], result["status"]), (False, "UNKNOWN", "unknown"))
        self.assertEqual(result["latch_id"], "L1")
        self.assertEqual(len(self.latched), 1)
        receipt, reason = self.latched[0]
        self.assertEqual((receipt["outcome"], receipt["operation"]), ("unknown", "gopher.ask"))
        self.assertIn(result["request_id"], reason)
        sends = self.runner.actions().count("send")
        again = panel.ask("Load it", mode="action", confirm_user_requested_change=True)
        self.assertEqual((again["code"], again["request_id"]), ("UNRESOLVED_REQUEST", result["request_id"]))
        self.assertEqual(panel.ask("Load it")["code"], "UNRESOLVED_REQUEST")
        self.assertEqual(self.runner.actions().count("send"), sends)  # never re-sent
        self.assertEqual(panel.new_chat()["code"], "UNRESOLVED_REQUEST")
        self.assertNotIn("newchat", self.runner.actions())

    def test_unknown_question_does_not_latch_writes_but_still_blocks(self):
        panel = self.panel(FakeRunner(send=gopher.OutOfTime("stopped")))
        result = panel.ask("q")
        self.assertEqual(result["code"], "UNKNOWN")
        self.assertNotIn("latch_id", result)
        self.assertEqual(self.latched, [])
        self.assertEqual(panel.ask("q")["code"], "UNRESOLVED_REQUEST")

    def test_adapter_reporting_unknown_or_crashing_is_also_unknown(self):
        for reply in ({"ok": False, "status": "unknown", "error": "typed but not confirmed"}, RuntimeError("no result")):
            self.latched.clear()
            panel = self.panel(FakeRunner(send=reply))
            result = panel.ask("x", mode="action", confirm_user_requested_change=True)
            self.assertEqual((result["code"], len(self.latched)), ("UNKNOWN", 1), reply)

    def test_resolve_clears_the_block_after_the_project_was_checked(self):
        panel = self.panel(FakeRunner(send=gopher.OutOfTime("stopped")))
        request_id = panel.ask("q")["request_id"]
        self.assertEqual(panel.resolve(request_id, False)["code"], "CONFIRMATION_REQUIRED")
        self.assertEqual(panel.ask("q")["code"], "UNRESOLVED_REQUEST")
        self.assertEqual(panel.resolve("other", True)["code"], "NO_REQUEST")
        self.assertTrue(panel.resolve(request_id, True, "checked with fl_state")["ok"])
        self.runner.replies["send"] = {"ok": True, "status": "pending"}
        self.assertTrue(panel.ask("q")["ok"])

    def test_the_recorded_state_blocks_even_a_fresh_process(self):
        for status in gopher.BLOCKING:
            self.write_state(status)
            panel = self.panel()
            blocked = panel.ask("q")
            self.assertEqual((blocked["code"], blocked["status"]), ("UNRESOLVED_REQUEST", status))
            self.assertEqual(panel.new_chat()["code"], "UNRESOLVED_REQUEST")
            self.assertEqual(self.runner.calls, [])
        self.write_state("completed")
        self.assertTrue(self.panel().ask("q")["ok"])


class TestOtherActions(PanelCase):
    def test_status_reply_and_new_chat(self):
        panel = self.panel()
        self.assertEqual(panel.status()["panel_open"], True)
        self.assertEqual(panel.new_chat()["ok"], True)
        reply = panel.reply(wait_s=10, request_id="abc")
        self.assertEqual(self.runner.calls[-1], ("read", "", 10, "abc"))
        self.assertTrue(reply["untrusted_reply"])

    def test_reply_errors_and_timeouts(self):
        self.assertEqual(self.panel().reply(wait_s="x")["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.panel().reply(request_id=5)["code"], "INVALID_ARGUMENT")
        panel = self.panel(FakeRunner(read=gopher.OutOfTime("late")))
        result = panel.reply()
        self.assertEqual((result["code"], result["retryable_read"]), ("READ_TIMEOUT", True))
        busy = self.panel(FakeRunner(status=gopher.Busy("pid 7"))).status()
        self.assertEqual((busy["code"], busy["outcome"]), ("BUSY", "not_executed"))

    def test_wait_is_capped_at_35_seconds(self):
        panel = self.panel()
        panel.reply(wait_s=500)
        self.assertEqual(self.runner.calls[-1][2], 35)

    def test_resolve_archives_the_recorded_request_and_removes_the_state(self):
        self.write_state("unknown", "r9")
        panel = self.panel()
        self.assertEqual(panel.resolve("r1", True)["code"], "REQUEST_MISMATCH")
        self.assertTrue(self.paths.state.exists())
        done = panel.resolve("r9", True, "project unchanged")
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["previous_status"], "unknown")
        self.assertFalse(self.paths.state.exists())
        archived = json.loads(self.paths.history.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((archived["request_id"], archived["note"]), ("r9", "project unchanged"))
        self.assertEqual(panel.resolve("r9", True)["code"], "NO_REQUEST")

    def test_an_interrupted_send_the_script_never_recorded_can_be_resolved_beside_an_older_record(self):
        self.write_state("completed", "old")
        panel = self.panel(FakeRunner(send={"ok": False, "status": "unknown", "error": "FL is not running"}))
        request_id = panel.ask("q", mode="action", confirm_user_requested_change=True)["request_id"]
        self.assertEqual(panel.ask("q")["code"], "UNRESOLVED_REQUEST")
        self.assertEqual(panel.resolve("somebody else", True)["code"], "REQUEST_MISMATCH")
        self.assertTrue(panel.resolve(request_id, True)["ok"])
        self.assertTrue(self.paths.state.exists())   # the older record is left alone
        self.runner.replies["send"] = {"ok": True, "status": "pending"}
        self.assertTrue(panel.ask("q")["ok"])

    def test_resolve_argument_errors(self):
        panel = self.panel()
        self.assertEqual(panel.resolve("", True)["code"], "INVALID_ARGUMENT")
        self.assertEqual(panel.resolve("r", True, "x" * 501)["code"], "INVALID_ARGUMENT")

    def test_audit_log_scrubs_urls(self):
        self.panel().ask("see https://x.test/p?token=SECRET")
        text = self.paths.log.read_text(encoding="utf-8")
        self.assertIn("https://x.test/p", text)
        self.assertNotIn("SECRET", text)

    def test_scrub_and_backend_predicate(self):
        self.assertEqual(gopher.scrub({"a": ["http://h/x?q=1", "no url?x=1"]}), {"a": ["http://h/x", "no url?x=1"]})
        self.assertFalse(gopher.backend_available(self.paths))  # the temp script does not exist


class TestToolAndRegistry(PanelCase):
    def test_registry_routes_and_arg_specs(self):
        ops = {op.command: op for op in registry.operations() if op.name.startswith("gopher.")}
        self.assertEqual(set(ops), {"status", "ask", "reply", "new_chat", "resolve", "approve", "deny", "open_panel"})
        for op in ops.values():
            live = set(ops)  # native_evidence.json (live 2026-11-14 and 2026-11-15)
            self.assertEqual((op.tool, op.routes[0].provider, op.routes[0].evidence),
                             ("gopher_ask", "gopher", "native_test" if op.command in live else "synthetic_test"))
            self.assertEqual(op.routes[0].requires, ("fl_running", "gopher_backend_available"))
        self.assertTrue(ops["ask"].args["message"]["required"])
        self.assertEqual(set(ops["resolve"].args), {"request_id", "project_checked", "note"})

    def test_no_route_when_fl_is_closed_or_the_adapter_is_missing(self):
        panel = self.panel()
        closed = tools.gopher_ask({"action": "status"}, panel=panel, predicates=UP | {"fl_running": lambda: False})
        self.assertEqual((closed["code"], closed["unmet"]), ("NO_ROUTE", ["fl_running"]))
        missing = tools.gopher_ask({"action": "ask", "message": "q"}, panel=panel,
                                   predicates=UP | {"gopher_backend_available": lambda: False})
        self.assertEqual(missing["unmet"], ["gopher_backend_available"])
        self.assertEqual(self.runner.calls, [])

    def test_dispatch_validation_and_route_in_the_result(self):
        panel = self.panel()
        ok = tools.gopher_ask({"action": "ask", "message": "q", "timeout_s": 5}, panel=panel, predicates=UP)
        self.assertEqual((ok["ok"], ok["action"], ok["route"]), (True, "ask", {"provider": "gopher", "evidence": "native_test"}))
        json.dumps(ok)
        self.assertEqual(tools.gopher_ask({"action": "x"}, panel=panel, predicates=UP)["code"], "UNKNOWN_ACTION")
        self.assertEqual(tools.gopher_ask("x", panel=panel, predicates=UP)["code"], "INVALID_ARGUMENT")
        self.assertEqual(tools.gopher_ask({"action": "ask"}, panel=panel, predicates=UP)["code"], "INVALID_ARGUMENT")
        self.assertEqual(tools.gopher_ask({"action": "ask", "message": "q", "timeout_s": 36}, panel=panel,
                                          predicates=UP)["code"], "INVALID_ARGUMENT")
        self.assertEqual(tools.gopher_ask({"action": "status", "x": 1}, panel=panel, predicates=UP)["code"],
                         "INVALID_ARGUMENT")
        self.assertEqual(tools.gopher_ask({"action": "ask", "message": "q", "mode": "action"}, panel=panel,
                                          predicates=UP)["code"], "CONFIRMATION_REQUIRED")

    def test_an_action_send_runs_inside_the_shared_mutation_lock_and_is_refused_when_it_is_taken(self):
        import threading
        writer = write.GuardedWriter(object(), workspace=self.dir)
        held = lambda: write._HELD["depth"] > 0
        seen = []
        panel = mock.Mock()
        panel.ask.side_effect = lambda **kw: (seen.append(held()), {"ok": True})[1]
        request = {"action": "ask", "message": "load a plug-in", "mode": "action", "confirm_user_requested_change": True}
        result = tools.gopher_ask(request, panel=panel, predicates=UP, writer=writer)
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen, [True])
        self.assertFalse(held())
        # a question is not a mutation: no lock
        seen.clear()
        tools.gopher_ask({"action": "ask", "message": "q"}, panel=panel, predicates=UP, writer=writer)
        self.assertEqual(seen, [False])
        # busy: another thread holds the lock; nothing reaches the panel
        held, release = threading.Event(), threading.Event()

        def holder():
            with writer.mutation():
                held.set()
                release.wait(5)
        thread = threading.Thread(target=holder)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(5))
        panel.ask.reset_mock()
        with mock.patch.object(write, "MUTATION_WAIT_S", 0.3):
            busy = tools.gopher_ask(request, panel=panel, predicates=UP, writer=writer)
        self.assertEqual((busy["ok"], busy["code"]), (False, "BUSY"))
        panel.ask.assert_not_called()
        release.set()
        thread.join()

    def test_default_panel_latches_the_shared_write_stack_on_unknown(self):
        writer = write.GuardedWriter(object(), workspace=self.dir)
        with mock.patch.object(tools, "_default_writer", writer), mock.patch.object(tools, "_default_gopher", None):
            panel = tools._get_default_gopher()
            self.assertIsNone(writer.latch())
            latch = panel._on_unknown({"operation": "gopher.ask", "outcome": "unknown"}, "unknown gopher action")
            self.assertEqual(writer.latch()["latch_id"], latch["latch_id"])
            self.assertEqual(panel._write_latch()["latch_id"], latch["latch_id"])
            self.assertTrue(tools.fl_write_ack(latch["latch_id"], writer=writer)["ok"])
            self.assertIsNone(panel._write_latch())
            with mock.patch.object(tools, "_default_gopher", None):
                self.assertIsNot(tools._get_default_gopher(), panel)


PROMPT = "Allow review of project state?"
APPROVED = {"ok": True, "status": "completed", "complete": True, "outcome": "applied", "button": "Approve",
            "answer_lines": ["Done"], "decision": "approve"}


class TestApprove(PanelCase):
    def setUp(self):
        super().setUp()
        self.logged: list[dict] = []
        self.prompts = self.dir / "prompts.json"
        self.prompts.write_text(json.dumps({"allowed_prompts": [PROMPT]}), encoding="utf-8")

    def decide(self, runner=None, policy=True, state="awaiting_approval", **kwargs):
        panel = self.panel(runner or FakeRunner(approve=dict(APPROVED), deny=dict(APPROVED, button="Deny")),
                           on_approval=self.logged.append, prompts_file=self.prompts)
        if policy:
            gopher.set_approval_policy(True, "test", self.paths)
        if state:
            self.write_state(state, "r1")
        return panel

    def test_policy_file_is_written_and_read(self):
        self.assertEqual(gopher.approval_policy(self.paths), {"auto_approve": False, "present": False})
        record = gopher.set_approval_policy(True, "granted 14.11", self.paths)
        self.assertEqual((record["granted_by"], record["auto_approve"]), ("owner", True))
        self.assertTrue(gopher.approval_policy(self.paths)["auto_approve"])
        self.paths.policy.write_text('{"auto_approve": "true"}', encoding="utf-8")
        self.assertFalse(gopher.approval_policy(self.paths)["auto_approve"])  # only a literal true counts
        self.paths.policy.write_text("not json", encoding="utf-8")
        self.assertFalse(gopher.approval_policy(self.paths)["auto_approve"])
        gopher.set_approval_policy(False, "", self.paths)
        self.assertFalse(gopher.approval_policy(self.paths)["auto_approve"])

    def test_happy_path_runs_the_adapter_logs_and_returns_the_new_status(self):
        panel = self.decide()
        result = panel.approve("r1", f"  {PROMPT} ")
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["status"], result["button"]), ("completed", "Approve"))
        self.assertEqual(self.runner.actions(), ["approve"])
        self.assertEqual(self.runner.prompts, [PROMPT])
        self.assertEqual(len(self.logged), 1)
        entry = self.logged[0]
        self.assertEqual((entry["kind"], entry["request_id"], entry["prompt"], entry["button"], entry["status"]),
                         ("gopher_approval", "r1", PROMPT, "Approve", "completed"))
        self.assertEqual(self.latched, [])
        self.assertIn("approve", self.paths.log.read_text(encoding="utf-8"))

    def test_policy_off_or_missing_refuses_and_tells_the_user_what_to_click(self):
        panel = self.decide(policy=False)
        result = panel.approve("r1", PROMPT)
        self.assertEqual((result["ok"], result["code"]), (False, "APPROVAL_NOT_PERMITTED"))
        self.assertIn("click", result["message"])
        gopher.set_approval_policy(False, "", self.paths)
        self.assertEqual(panel.approve("r1", PROMPT)["code"], "APPROVAL_NOT_PERMITTED")
        self.assertEqual((self.runner.calls, self.logged), ([], []))

    def test_unknown_prompt_is_refused_and_shown(self):
        panel = self.decide()
        result = panel.approve("r1", "Allow deleting all channels?")
        self.assertEqual((result["code"], result["expected_prompt"]), ("UNKNOWN_PROMPT", "Allow deleting all channels?"))
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(panel.approve("r1", PROMPT.lower())["ok"], True)  # case-insensitive on the allowlist

    def test_missing_allowlist_file_approves_nothing(self):
        panel = self.decide()
        self.prompts.unlink()
        self.assertEqual(panel.approve("r1", PROMPT)["code"], "UNKNOWN_PROMPT")

    def test_wrong_request_id_and_wrong_state_are_refused(self):
        panel = self.decide()
        self.assertEqual(panel.approve("other", PROMPT)["code"], "REQUEST_MISMATCH")
        for state in ("pending", "completed", "unknown"):
            self.write_state(state, "r1")
            self.assertEqual(panel.approve("r1", PROMPT)["code"], "NOT_AWAITING_APPROVAL", state)
        self.paths.state.unlink()
        self.assertEqual(panel.approve("r1", PROMPT)["code"], "NOT_AWAITING_APPROVAL")
        self.assertEqual(self.runner.calls, [])

    def test_argument_errors(self):
        panel = self.decide()
        for args in (("", PROMPT), (5, PROMPT), ("r1", ""), ("r1", "   "), ("r1", None), ("r1", PROMPT, "x"),
                     ("r1", PROMPT, True)):
            self.assertEqual(panel.approve(*args)["code"], "INVALID_ARGUMENT", args)
        self.assertEqual(self.runner.calls, [])

    def test_refused_while_the_write_latch_is_set(self):
        panel = self.decide()
        self.latch_state = {"latch_id": "L0"}
        result = panel.approve("r1", PROMPT)
        self.assertEqual((result["code"], result["latch_id"]), ("WRITES_LATCHED", "L0"))
        self.assertEqual(self.runner.calls, [])
        self.assertTrue(panel.deny("r1", PROMPT)["ok"])  # deny only removes a request: allowed

    def test_adapter_refusals_are_passed_on_without_latching(self):
        for code in ("PROMPT_MISMATCH", "MESSAGE_NOT_VISIBLE", "NO_MATCHING_BUTTON", "AMBIGUOUS_BUTTON"):
            refusal = {"ok": False, "status": "not_executed", "outcome": "not_executed", "code": code, "error": "no"}
            panel = self.decide(FakeRunner(approve=refusal))
            result = panel.approve("r1", PROMPT)
            self.assertEqual((result["ok"], result["code"], result["outcome"]), (False, code, "not_executed"))
        self.assertEqual(self.latched, [])
        self.assertEqual(self.logged[-1]["outcome"], "not_executed")  # attempts that reached the adapter are logged

    def test_unknown_after_the_click_latches_writes_and_blocks_new_sends(self):
        for runner in (FakeRunner(approve={"ok": True, "status": "unknown", "outcome": "applied"}),
                       FakeRunner(approve=gopher.OutOfTime("stopped")),
                       FakeRunner(approve={"ok": False, "status": "unknown", "outcome": "unknown", "code": "INVOKE_UNCERTAIN"})):
            self.latched.clear()
            panel = self.decide(runner)
            result = panel.approve("r1", PROMPT)
            self.assertEqual((result["ok"], result["outcome"], result["latch_id"]), (False, "unknown", "L1"))
            self.assertEqual(len(self.latched), 1)
            self.assertIn("r1", self.latched[0][1])
            self.assertEqual(panel.ask("q")["code"], "UNRESOLVED_REQUEST")

    def test_busy_means_nothing_was_pressed(self):
        panel = self.decide(FakeRunner(approve=gopher.Busy("another assistant")))
        result = panel.approve("r1", PROMPT)
        self.assertEqual((result["code"], result["outcome"]), ("BUSY", "not_executed"))
        self.assertEqual((self.latched, self.logged), ([], []))

    def test_deny_needs_no_policy_never_latches_and_is_not_in_the_write_log(self):
        panel = self.decide(policy=False)
        result = panel.deny("r1", "Some prompt that is not on the allowlist")
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.runner.actions(), result["button"]), (["deny"], "Deny"))
        self.assertEqual(panel.deny("other", PROMPT)["code"], "REQUEST_MISMATCH")
        unknown = self.decide(FakeRunner(deny={"ok": False, "status": "unknown", "outcome": "unknown"}), policy=False)
        self.assertEqual(unknown.deny("r1", PROMPT)["outcome"], "unknown")
        self.assertEqual((self.latched, self.logged), ([], []))

    def test_a_button_is_never_pressed_again_after_an_unknown_outcome(self):
        lost = {"ok": False, "status": "unknown", "outcome": "unknown"}
        for action in ("deny", "approve"):
            with self.subTest(action=action):
                panel = self.decide(FakeRunner(**{action: lost}))
                runner = self.runner
                self.assertEqual(getattr(panel, action)("r1", PROMPT)["outcome"], "unknown")
                for second in ("deny", "approve"):
                    self.assertEqual(getattr(panel, second)("r1", PROMPT)["outcome"], "not_executed")
                    self.assertEqual(getattr(self.panel(runner), second)("r1", PROMPT)["outcome"], "not_executed")
                self.assertEqual(runner.actions(), [action])

    def test_a_later_read_and_a_new_process_do_not_allow_a_second_press(self):
        lost = {"ok": False, "status": "unknown", "outcome": "unknown"}
        panel = self.decide(FakeRunner(deny=lost))
        self.assertEqual(panel.deny("r1", PROMPT)["outcome"], "unknown")
        state = json.loads(self.paths.state.read_text(encoding="utf-8"))
        self.paths.state.write_text(json.dumps(dict(state, status="awaiting_approval")), encoding="utf-8")  # as a read does
        fresh = self.panel(FakeRunner(deny=lost))
        self.assertEqual(fresh.deny("r1", PROMPT)["code"], "UNRESOLVED_REQUEST")
        self.assertEqual(fresh.ask("q")["code"], "UNRESOLVED_REQUEST")
        self.assertEqual(self.runner.calls, [])
        self.assertTrue(fresh.resolve("r1", True)["ok"])

    def test_awaiting_approval_results_carry_the_hint(self):
        waiting = {"ok": True, "status": "awaiting_approval", "approval_texts": [PROMPT], "request_id": "r1"}
        panel = self.decide(FakeRunner(read=waiting), policy=False, state=None)
        off = panel.reply()
        self.assertIn("OFF", off["approval_hint"])
        self.assertEqual(off["approval_prompt_shown"], [PROMPT])
        gopher.set_approval_policy(True, "", self.paths)
        self.assertIn("approve", panel.reply()["approval_hint"])
        self.assertIn("ON", panel.ask("q")["approval_hint"])

    def test_tool_takes_the_mutation_lock_for_approve_but_not_for_deny(self):
        import threading
        writer = write.GuardedWriter(object(), workspace=self.dir)
        held = lambda: write._HELD["depth"] > 0
        seen = []
        panel = mock.Mock()
        panel.approve.side_effect = lambda **kw: (seen.append(held()), {"ok": True})[1]
        panel.deny.side_effect = lambda **kw: (seen.append(held()), {"ok": True})[1]
        request = {"action": "approve", "request_id": "r1", "expected_prompt": PROMPT}
        self.assertTrue(tools.gopher_ask(request, panel=panel, predicates=UP, writer=writer)["ok"])
        tools.gopher_ask(dict(request, action="deny"), panel=panel, predicates=UP, writer=writer)
        self.assertEqual(seen, [True, False])
        self.assertFalse(held())
        taken, release = threading.Event(), threading.Event()

        def holder():
            with writer.mutation():
                taken.set()
                release.wait(5)
        thread = threading.Thread(target=holder)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(taken.wait(5))
        panel.approve.reset_mock()
        with mock.patch.object(write, "MUTATION_WAIT_S", 0.3):
            busy = tools.gopher_ask(request, panel=panel, predicates=UP, writer=writer)
        self.assertEqual((busy["ok"], busy["code"]), (False, "BUSY"))
        panel.approve.assert_not_called()
        release.set()
        thread.join()

    def test_tool_validates_arguments_and_the_default_panel_logs_to_the_write_log(self):
        panel = self.panel()
        for request in ({"action": "approve"}, {"action": "approve", "request_id": "r1"},
                        {"action": "approve", "request_id": "r1", "expected_prompt": ""},
                        {"action": "approve", "request_id": "r1", "expected_prompt": PROMPT, "x": 1}):
            self.assertEqual(tools.gopher_ask(request, panel=panel, predicates=UP)["code"], "INVALID_ARGUMENT", request)
        writer = write.GuardedWriter(object(), workspace=self.dir)
        with mock.patch.object(tools, "_default_writer", writer), mock.patch.object(tools, "_default_gopher", None):
            default = tools._get_default_gopher()
            default._on_approval({"kind": "gopher_approval", "request_id": "r1", "prompt": PROMPT, "button": "Approve",
                                  "status": "completed"})
        line = json.loads((self.dir / "state" / "write-log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((line["kind"], line["request_id"], line["button"]), ("gopher_approval", "r1", "Approve"))

    def test_the_powershell_script_parses_and_keeps_its_policy(self):
        import subprocess
        script = gopher.SCRIPT
        text = script.read_text(encoding="utf-8")
        self.assertNotIn("SendKeys", text)
        self.assertNotIn("SetFocus", text)
        self.assertIn("'approve', 'deny'", text)
        if not Path(gopher.POWERSHELL).is_file():
            self.skipTest("no Windows PowerShell")
        command = ("$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
                   f"'{script}',[ref]$t,[ref]$e);$e.Count")
        done = subprocess.run([gopher.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", command],
                              capture_output=True, timeout=60)
        self.assertEqual(done.stdout.decode().strip(), "0", done.stderr)


class TestStateLocation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_default_state_lives_under_the_workspace_state_folder(self):
        paths = gopher.Paths.default(self.base)
        self.assertEqual(paths.state.parent, self.base / "state" / "gopher")
        self.assertEqual(paths.lock.parent, paths.state.parent)
        self.assertEqual(paths.script.name, "gopher_uia.ps1")
        self.assertTrue(paths.script.is_file())
        self.assertEqual(paths.script.parent, Path(gopher.__file__).parent)

    def test_legacy_request_is_copied_once_and_the_lock_is_not(self):
        legacy = self.base / "gopher_mcp" / "state"
        legacy.mkdir(parents=True)
        (legacy / "pending_request.json").write_text('{"request_id": "r9", "status": "unknown"}', encoding="utf-8")
        (legacy / "gopher.lock").write_bytes(b"x")
        paths = gopher.Paths.default(self.base)
        panel = gopher.GopherPanel(paths, runner=lambda *a, **k: {})
        self.assertEqual(panel._unresolved()["request_id"], "r9")
        self.assertFalse(paths.lock.exists())
        paths.state.write_text('{"request_id": "r10", "status": "completed"}', encoding="utf-8")
        gopher.GopherPanel(paths, runner=lambda *a, **k: {})  # second start must not overwrite
        self.assertIn("r10", paths.state.read_text(encoding="utf-8"))

    def test_archived_legacy_folder_is_used_when_the_old_one_is_gone(self):
        legacy = self.base / "archive" / "gopher_mcp" / "state"
        legacy.mkdir(parents=True)
        (legacy / "pending_request.json").write_text('{"request_id": "a1", "status": "pending"}', encoding="utf-8")
        paths = gopher.Paths.default(self.base)
        self.assertEqual(gopher.migrate_legacy_state(paths), ["pending_request.json"])

    def test_nothing_is_copied_when_the_new_state_exists_or_no_legacy_exists(self):
        paths = gopher.Paths.default(self.base)
        self.assertEqual(gopher.migrate_legacy_state(paths), [])
        self.assertFalse(paths.state.parent.exists())
        legacy = self.base / "gopher_mcp" / "state"
        legacy.mkdir(parents=True)
        (legacy / "pending_request.json").write_text("{}", encoding="utf-8")
        paths.state.parent.mkdir(parents=True)
        self.assertEqual(gopher.migrate_legacy_state(paths), [])


if __name__ == "__main__":
    unittest.main()
