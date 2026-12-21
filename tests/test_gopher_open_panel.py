"""Tests for gopher_ask action open_panel (Alt+F1). A fake Win32 shim and a fake status runner replace the desktop:
nothing here sends a key, focuses a window or starts FL."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import json
import os
import subprocess
import threading
import unittest
from unittest import mock

import test_gopher
from fl_studio import registry, tools, write
from fl_studio.providers import gopher, gopher_keys

FL_HWND, FL_PID, OTHER_HWND = 100, 7, 55


class World:
    """The fake desktop: one Gopher panel that Alt+F1 TOGGLES (so a second press shows up as a closed panel)."""

    def __init__(self, *, a_works=False, b_works=False, can_focus=True, panel_open=False, dialog=False,
                 document=False, windows=(FL_HWND,)):
        self.a_works, self.b_works, self.can_focus = a_works, b_works, can_focus
        self.panel_open, self.dialog, self.document, self.windows = panel_open, dialog, document, list(windows)
        self.foreground = OTHER_HWND
        self.key_events: list[tuple] = []      # every key-ish call, in order
        self.f1_posts = 0
        self.send_inputs = 0
        self.status_calls = 0
        self.fail_status_after_key = False
        self.open_on_status_call: int | None = None
        self.window_pid = FL_PID
        self.now = 0.0

    # runner (adapter) side
    def runner(self, action, message="", timeout_s=30, request_id="", force=False, deadline=None, expected_prompt=""):
        assert action == "status", f"open_panel may only read status, got {action}"
        self.status_calls += 1
        if self.fail_status_after_key and self.key_events:
            raise RuntimeError("adapter died")
        if self.open_on_status_call == self.status_calls:
            self.panel_open = True
        return {"ok": True, "fl_running": True, "fl_pid": FL_PID, "panel_open": self.panel_open,
                "dialog_open": self.dialog, "gopher_document_present": self.document,
                "fl_main_windows": list(self.windows)}

    # Win32 shim side
    def foreground_window(self):
        return self.foreground

    def window_info(self, hwnd):
        if hwnd == FL_HWND:
            return {"pid": self.window_pid, "class": gopher_keys.MAIN_CLASS}
        return {"pid": 999, "class": "Other"} if hwnd == OTHER_HWND else None

    def is_minimized(self, hwnd):
        return False

    def restore(self, hwnd):
        self.key_events.append(("restore", hwnd))
        return True

    def set_foreground(self, hwnd):
        self.key_events.append(("set_foreground", hwnd))
        if self.can_focus or hwnd == OTHER_HWND:
            self.foreground = hwnd
        return True

    def post_message(self, hwnd, message, wparam, lparam):
        self.key_events.append(("post", hwnd, message, wparam, lparam))
        if message == gopher_keys.WM_SYSKEYDOWN and wparam == gopher_keys.VK_F1:
            self.f1_posts += 1
            if self.a_works:
                self.panel_open = not self.panel_open
        return True

    def send_alt_f1(self):
        self.key_events.append(("sendinput", self.foreground))
        self.send_inputs += 1
        if self.b_works:
            self.panel_open = not self.panel_open
        return 4

    def release_alt_f1(self):
        self.key_events.append(("release",))
        return 2

    def sleep(self, seconds):
        self.now += seconds

    def clock(self):
        return self.now


class OpenPanelCase(test_gopher.PanelCase):
    def setUp(self):
        super().setUp()
        self.logged: list[dict] = []

    def make(self, world, *, held=True, **kwargs):
        self.world = world
        options = dict(keys=world, sleep=world.sleep, clock=world.clock, on_open_panel=self.logged.append,
                       mutation_held=(lambda: True) if held else None)
        options.update(kwargs)
        return self.panel(world.runner, **options)

    def assertNothingSent(self, world=None):
        world = world or self.world
        self.assertEqual([e for e in world.key_events if e[0] in ("post", "sendinput", "release")], [])


class TestOpenPanel(OpenPanelCase):
    def test_already_open_sends_nothing(self):
        result = self.make(World(panel_open=True)).open_panel()
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["already_open"])
        self.assertEqual((result["input_method"], result["tiers_tried"]), ("none", []))
        self.assertEqual(self.world.key_events, [])
        self.assertEqual(self.world.status_calls, 1)

    def test_tier_a_posts_the_exact_message_sequence_once_and_never_touches_the_foreground(self):
        result = self.make(World(a_works=True)).open_panel()
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["tier_opened"], result["tiers_tried"], result["input_method"]),
                         ("A", ["A"], "postmessage"))
        posts = [e for e in self.world.key_events if e[0] == "post"]
        self.assertEqual(posts, [("post", FL_HWND, m, w, l) for m, w, l in gopher_keys.TIER_A_MESSAGES])
        self.assertEqual([(m, w) for _, _, m, w, _ in posts],
                         [(0x104, 0x12), (0x104, 0x70), (0x105, 0x70), (0x105, 0x12)])
        self.assertEqual(self.world.f1_posts, 1)
        self.assertEqual((self.world.send_inputs, self.world.foreground), (0, OTHER_HWND))
        self.assertNotIn("set_foreground", [e[0] for e in self.world.key_events])
        self.assertEqual(result["input_policy"], gopher.OPEN_PANEL_POLICY)
        self.assertNotEqual(result["input_policy"], "accessibility_patterns_only_no_foreground_calls")

    def test_tier_a_fails_tier_b_works_and_the_foreground_is_restored(self):
        result = self.make(World(b_works=True), allow_focus_keys=True).open_panel()
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["tier_opened"], result["tiers_tried"]), ("B", ["A", "B"]))
        self.assertIn("sendinput_foreground", result["input_method"])
        self.assertEqual((self.world.f1_posts, self.world.send_inputs), (1, 1))
        calls = [e for e in self.world.key_events if e[0] != "post"]
        self.assertEqual(calls, [("set_foreground", FL_HWND), ("sendinput", FL_HWND), ("set_foreground", OTHER_HWND)])
        self.assertEqual(self.world.foreground, OTHER_HWND)
        self.assertTrue(result["tiers"][1]["foreground_restored"])
        self.assertFalse(result["tiers"][0]["opened"])
        self.assertTrue(result["tiers"][1]["opened"])

    def test_focus_not_obtained_sends_nothing_in_tier_b(self):
        result = self.make(World(can_focus=False), allow_focus_keys=True).open_panel()
        self.assertEqual((result["ok"], result["code"]), (False, "FOCUS_NOT_OBTAINED"))
        self.assertEqual(self.world.send_inputs, 0)
        self.assertEqual(self.world.f1_posts, 1)         # tier A had its one press
        self.assertEqual(result["tiers_tried"], ["A", "B"])
        self.assertEqual(result["outcome"], "not_opened")

    def test_neither_tier_opens_the_panel_each_pressed_exactly_once(self):
        result = self.make(World(), allow_focus_keys=True).open_panel()
        self.assertEqual((result["ok"], result["code"], result["outcome"]), (False, "PANEL_NOT_OPENED", "not_opened"))
        self.assertEqual((self.world.f1_posts, self.world.send_inputs), (1, 1))
        self.assertEqual(result["tiers_tried"], ["A", "B"])

    def test_focus_tier_can_be_switched_off(self):
        result = self.make(World(), allow_focus_keys=False).open_panel()
        self.assertEqual((result["code"], result["tiers_tried"]), ("PANEL_NOT_OPENED", ["A"]))
        self.assertEqual((self.world.f1_posts, self.world.send_inputs), (1, 0))
        self.assertIn("disabled by default", result["message"])
        env = {k: v for k, v in os.environ.items() if k != gopher.FOCUS_KEYS_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            result = self.make(World()).open_panel()
        self.assertEqual(result["tiers_tried"], ["A"])
        with mock.patch.dict(os.environ, {gopher.FOCUS_KEYS_ENV: "0"}):
            result = self.make(World()).open_panel()
        self.assertEqual(result["tiers_tried"], ["A"])
        with mock.patch.dict(os.environ, {gopher.FOCUS_KEYS_ENV: "1"}):
            self.assertEqual(self.make(World(b_works=True)).open_panel()["tier_opened"], "B")

    def test_status_is_reread_before_tier_b_and_a_late_tier_a_panel_stops_everything(self):
        world = World()
        # call 1 precondition, 8 polls (4 s in 0.5 s steps), call 10 is the re-read right before tier B
        world.open_on_status_call = 10
        result = self.make(world, allow_focus_keys=True).open_panel()
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["tier_opened"], result["tiers_tried"]), ("A", ["A"]))
        self.assertEqual(world.send_inputs, 0)

    def test_dialog_or_unclear_panel_sends_nothing(self):
        result = self.make(World(dialog=True, document=True)).open_panel()
        self.assertEqual((result["ok"], result["code"], result["outcome"]), (False, "PANEL_DIALOG_OPEN", "refused"))
        self.assertNothingSent()
        result = self.make(World(document=True)).open_panel()     # a Gopher document without its input
        self.assertEqual(result["code"], "PANEL_STATE_UNCERTAIN")
        self.assertNothingSent()

    def test_status_failure_before_any_key_sends_nothing(self):
        world = World()
        world.fail_status_after_key = False
        panel = self.make(world, )
        with mock.patch.object(world, "runner", side_effect=RuntimeError("adapter died")):
            panel = self.panel(world.runner, keys=world, sleep=world.sleep, clock=world.clock,
                               mutation_held=lambda: True, on_open_panel=self.logged.append)
            result = panel.open_panel()
        self.assertEqual((result["code"], result["outcome"]), ("STATUS_UNAVAILABLE", "refused"))
        self.assertNothingSent(world)

    def test_status_failure_after_a_key_is_unknown_and_nothing_more_is_sent(self):
        world = World(a_works=True)
        world.fail_status_after_key = True
        result = self.make(world).open_panel()
        self.assertEqual((result["ok"], result["outcome"], result["code"]), (False, "unknown", "UNKNOWN"))
        self.assertEqual((world.f1_posts, world.send_inputs), (1, 0))
        self.assertEqual(result["input_method"], "postmessage")
        self.assertIn("nothing more was sent", result["message"])

    def test_the_window_must_be_unique_and_belong_to_fl(self):
        for windows in ((), (FL_HWND, 101)):
            result = self.make(World(windows=windows)).open_panel()
            self.assertEqual(result["code"], "FL_WINDOW_NOT_UNIQUE", windows)
            self.assertNothingSent()
        world = World()
        world.window_pid = 4242                  # the handle belongs to another process
        self.assertEqual(self.make(world).open_panel()["code"], "FL_WINDOW_NOT_UNIQUE")
        self.assertNothingSent(world)

    def test_latch_pending_request_and_missing_lock_refuse_before_any_status_read(self):
        self.latch_state = {"latch_id": "L9"}
        result = self.make(World()).open_panel()
        self.assertEqual((result["code"], result["latch_id"]), ("WRITES_LATCHED", "L9"))
        self.assertEqual((self.world.status_calls, self.world.key_events), (0, []))
        self.latch_state = None
        self.write_state("pending", "r1")
        result = self.make(World()).open_panel()
        self.assertEqual((result["code"], result["request_id"]), ("UNRESOLVED_REQUEST", "r1"))
        self.assertEqual(self.world.status_calls, 0)
        self.paths.state.unlink()
        result = self.make(World(), held=False).open_panel()
        self.assertEqual(result["code"], "MUTATION_LOCK_NOT_HELD")
        self.assertEqual((self.world.status_calls, self.world.key_events), (0, []))

    def test_every_call_appends_one_log_line_with_the_tiers(self):
        self.make(World(panel_open=True)).open_panel()
        self.make(World(a_works=True)).open_panel()
        self.make(World(dialog=True, document=True)).open_panel()
        self.assertEqual([e["kind"] for e in self.logged], ["gopher_open_panel"] * 3)
        self.assertEqual([(e["outcome"], e["code"]) for e in self.logged],
                         [("not_needed", None), ("applied", None), ("refused", "PANEL_DIALOG_OPEN")])
        self.assertEqual((self.logged[1]["tiers"][0]["tier"], self.logged[1]["input_method"]), ("A", "postmessage"))
        self.assertIn("open_panel", self.paths.log.read_text(encoding="utf-8"))

    def test_ask_with_a_closed_panel_hints_at_open_panel_but_never_opens_it(self):
        runner = test_gopher.FakeRunner(send={"ok": False, "status": "not_executed", "code": "PANEL_UNAVAILABLE",
                                              "error": "Gopher panel unavailable."})
        panel = self.panel(runner, keys=World(), mutation_held=lambda: True)
        result = panel.ask("hello")
        self.assertEqual(result["code"], "PANEL_UNAVAILABLE")
        self.assertIn("open_panel", result["open_panel_hint"])
        self.assertEqual(runner.actions(), ["send"])


class TestOpenPanelTool(OpenPanelCase):
    UP = test_gopher.UP

    def test_registered_validated_and_run_under_the_mutation_lock(self):
        self.assertIn("gopher.open_panel", [op.name for op in registry.operations()])
        writer = write.GuardedWriter(object(), workspace=self.dir)
        seen = []
        panel = mock.Mock()
        panel.open_panel.side_effect = lambda: (seen.append(write.mutation_held()), {"ok": True})[1]
        result = tools.gopher_ask({"action": "open_panel"}, panel=panel, predicates=self.UP, writer=writer)
        self.assertTrue(result["ok"], result)
        self.assertEqual((seen, write.mutation_held()), ([True], False))
        self.assertEqual(tools.gopher_ask({"action": "open_panel", "x": 1}, panel=panel, predicates=self.UP)["code"],
                         "INVALID_ARGUMENT")
        no_fl = tools.gopher_ask({"action": "open_panel"}, panel=panel, predicates=self.UP | {"fl_running": lambda: False})
        self.assertEqual(no_fl["code"], "NO_ROUTE")

    def test_busy_lock_refuses_logs_and_reaches_nothing(self):
        writer = write.GuardedWriter(object(), workspace=self.dir)
        panel = mock.Mock()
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
        with mock.patch.object(write, "MUTATION_WAIT_S", 0.3):
            busy = tools.gopher_ask({"action": "open_panel"}, panel=panel, predicates=self.UP, writer=writer)
        self.assertEqual((busy["ok"], busy["code"]), (False, "BUSY"))
        panel.open_panel.assert_not_called()
        release.set()
        thread.join()
        lines = [json.loads(line) for line in (self.dir / "state" / "write-log.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual([(l["kind"], l["code"]) for l in lines], [("gopher_open_panel", "BUSY")])

    def test_default_panel_is_wired_to_the_lock_probe_and_the_write_log(self):
        writer = write.GuardedWriter(object(), workspace=self.dir)
        with mock.patch.object(tools, "_default_writer", writer), mock.patch.object(tools, "_default_gopher", None):
            panel = tools._get_default_gopher()
            self.assertIs(panel._mutation_held, write.mutation_held)
            panel._on_open_panel({"kind": "gopher_open_panel", "time": "t"})
        text = (self.dir / "state" / "write-log.jsonl").read_text("utf-8")
        self.assertIn("gopher_open_panel", text)


class TestKeysAndScript(unittest.TestCase):
    def test_lparam_values_of_the_tier_a_sequence(self):
        self.assertEqual([hex(l) for _, _, l in gopher_keys.TIER_A_MESSAGES],
                         ["0x20380001", "0x203b0001", "0xe03b0001", "0xc0380001"])

    def test_the_script_parses_and_status_reports_the_open_panel_fields(self):
        script = gopher.SCRIPT
        text = script.read_text(encoding="utf-8")
        for field in ("gopher_document_present", "dialog_open", "fl_main_windows", "Create New Chat"):
            self.assertIn(field, text)
        for forbidden in ("SendKeys", "SendInput", "SetForegroundWindow", "keybd_event", "mouse_event"):
            self.assertNotIn(forbidden, text)   # the adapter itself stays free of desktop input
        if not (os.name == "nt" and os.path.isfile(gopher.POWERSHELL)):
            self.skipTest("Windows PowerShell not available")
        command = ("$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
                   f"'{script}',[ref]$t,[ref]$e);$e.Count")
        done = subprocess.run([gopher.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", command],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "0", done.stderr)


if __name__ == "__main__":
    unittest.main()
