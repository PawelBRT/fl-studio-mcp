"""The connection diagnosis: each failed condition names its own cause; nothing real is probed."""
import unittest

from fl_studio import diagnose, tools

ENV = {"FL_BRIDGE_ENABLE_MIDI": "1", "FL_BRIDGE_MIDI_PORT": "FLMCP"}


def run(code=None, env=ENV, ports=(["FLMCP 0"], ["FLMCP 1"]), running=True, script="current", importable=True):
    return diagnose.diagnose(code, environ=env, list_ports=lambda: ports, fl_running=lambda: running,
                             script_state=lambda: script, importable=lambda: importable)


def failed(result):
    return [c["check"] for c in result["checks"] if c["ok"] is False]


class TestDiagnose(unittest.TestCase):
    def test_all_checks_pass_then_the_code_decides(self):
        self.assertEqual(failed(run()), [])
        self.assertIn("does not answer", run("NOT_CONNECTED")["cause"])
        self.assertIn("another process", run("PORT_OWNED")["cause"])

    def test_each_condition_is_named(self):
        for kwargs, check in (({"env": {}}, "midi_enabled"), ({"env": {"FL_BRIDGE_ENABLE_MIDI": "1"}}, "port_configured"),
                              ({"importable": False}, "backend"), ({"ports": (["FLMCP"], [])}, "port_visible"),
                              ({"running": False}, "fl_running"), ({"script": "missing"}, "script_installed"),
                              ({"script": "different"}, "script_installed")):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(failed(run(**kwargs))[0], check)

    def test_a_probe_that_raises_is_reported_as_unchecked(self):
        def boom():
            raise OSError("private path")
        result = diagnose.diagnose(environ=ENV, list_ports=boom, fl_running=lambda: True,
                                   script_state=lambda: "current", importable=lambda: True)
        port = next(c for c in result["checks"] if c["check"] == "port_visible")
        self.assertIsNone(port["ok"])
        self.assertNotIn("private", port["detail"])


class TestFlStateCarriesTheDiagnosis(unittest.TestCase):
    PREDICATES = {"fl_running": lambda: False, "bridge_importable": lambda: True}

    def test_only_the_connection_scope(self):
        seen = []

        def fake(code):
            seen.append(code)
            return {"cause": "x"}

        reply = tools.fl_state("connection", predicates=self.PREDICATES, diagnoser=fake)
        self.assertEqual((reply["code"], reply["diagnosis"]), ("NO_ROUTE", {"cause": "x"}))
        other = tools.fl_state("project", predicates=self.PREDICATES, diagnoser=fake)
        self.assertNotIn("diagnosis", other)
        self.assertEqual(seen, ["NO_ROUTE"])


if __name__ == "__main__":
    unittest.main()
