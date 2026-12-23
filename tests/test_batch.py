"""fl_apply (fl_studio.batch): fake client only, no MIDI, no FL."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import unittest
from unittest import mock

from fl_studio import tools, write
from test_write import SESSION, TRACK_ID, WriterCase, seq


def volume(value=0.5, before=0.8):
    return {"operation": "mixer.volume", "args": {"track": 3, "value": value},
            "expected_before": {"value": before, "mixer_target": TRACK_ID}}


class TestApply(WriterCase):
    def apply(self, steps, **kwargs):
        return tools.fl_apply(steps, SESSION, writer=self.writer, **kwargs)

    def sent(self):
        return self.client.sent("mixer.set_volume")

    def reads(self, *values):
        self.client.reads["mixer.track"] = seq(*({"volume": value} for value in values))

    def test_all_steps_applied_and_logged_once_each(self):
        self.reads(0.8, 0.5, 0.5, 0.6)
        result = self.apply([volume(), volume(0.6, 0.5)])
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["applied"], result["stopped"], result["not_sent"]), (2, None, []))
        self.assertEqual([row["verified"] for row in result["steps"]], [True, True])
        self.assertEqual(len(self.sent()), 2)
        self.assertEqual(len(self.log), 2)

    def test_a_bad_step_anywhere_sends_nothing(self):
        bad = [({"operation": "nothing.here", "args": {}}, "UNKNOWN_OPERATION"),
               ({"operation": "project.save_new_version", "args": {}}, "NOT_BATCHABLE"),
               ({"operation": "project.save", "args": {}}, "NOT_BATCHABLE"),
               ({"operation": "session.set_write_mode", "args": {}}, "UNKNOWN_OPERATION"),
               ({"operation": "channel.solo_safe", "args": {}}, "UNKNOWN_OPERATION"),
               ({"operation": "channel.solo", "args": {}}, "EVIDENCE_TOO_LOW"),
               (dict(volume(), args={"track": 3, "value": 7}), "INVALID_ARGUMENT"),
               ({"operation": "mixer.volume", "args": {"track": 3, "value": 0.5}}, "GUARD_MISSING"),
               (dict(volume(), min_evidence="documented"), "INVALID_ARGUMENT")]
        for step, code in bad:
            result = self.apply([volume(), step])
            self.assertEqual((result["code"], result["step"]), (code, 1), result)
        self.assertEqual(self.client.calls, [])

    def test_list_size_and_flag_type(self):
        for steps in ([], [volume()] * 33, "x"):
            self.assertEqual(self.apply(steps)["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.apply([volume()], allow_unverifiable="yes")["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.client.calls, [])

    def test_stale_expectation_stops_without_latch(self):
        self.reads(0.8, 0.5, 0.2)
        result = self.apply([volume(), volume(0.6, 0.5), volume()])
        self.assertEqual(result["stopped"], {"index": 1, "reason": "refused"})
        self.assertEqual(result["steps"][1]["code"], "STALE_EXPECTATION")
        self.assertEqual([item["index"] for item in result["not_sent"]], [2])
        self.assertEqual(len(self.sent()), 1)
        self.assertFalse(self.latch_file.exists())

    def test_disagreeing_read_latches_and_stops_even_when_unverifiable_is_allowed(self):
        self.reads(0.8, 0.8)
        result = self.apply([volume(), volume()], allow_unverifiable=True)
        self.assertEqual(result["stopped"], {"index": 0, "reason": "verified_false"})
        self.assertIn("latch_id", result["steps"][0])
        self.assertEqual(len(self.sent()), 1)
        again = self.apply([volume()])
        self.assertEqual(again["steps"][0]["code"], "WRITES_LATCHED")

    def test_unverified_result_stops_unless_allowed(self):
        note = {"operation": "channel.trigger_note", "expected_before": None,
                "args": {"channel": 0, "index_scope": "global", "note": 60, "velocity": 100}}
        note["expected_before"] = {"channel_fingerprint": "a" * 64}
        stopped = self.apply([note, note])
        if "steps" not in stopped:
            self.fail(stopped)
        self.assertEqual(stopped["stopped"], {"index": 0, "reason": "unverifiable"})
        self.assertEqual(len(self.client.sent("channel.trigger_note")), 1)
        allowed = self.apply([note, note], allow_unverifiable=True)
        self.assertTrue(allowed["ok"], allowed)
        self.assertEqual(len(self.client.sent("channel.trigger_note")), 3)

    def test_write_mode_off_is_not_switched(self):
        self.client.write_mode = False
        result = self.apply([volume(), volume()])
        self.assertEqual(result["steps"][0]["code"], "WRITE_MODE_OFF")
        self.assertEqual(self.client.sent("session.set_write_mode"), [])
        self.assertEqual(self.sent(), [])

    def test_busy_lock_refuses_the_whole_batch(self):
        with mock.patch.object(self.writer, "mutation", side_effect=write.MutationBusy("held")):
            self.assertEqual(self.apply([volume()])["code"], "BUSY")
        self.assertEqual(self.client.calls, [])


if __name__ == "__main__":
    unittest.main()
