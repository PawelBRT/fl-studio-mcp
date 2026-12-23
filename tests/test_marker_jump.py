"""arrangement.jump_to_marker: the bridge handler against the fake FL API and the host writer against a fake bridge.
No MIDI port, no FL."""
import _paths  # noqa: F401
import tempfile
import unittest
from pathlib import Path

from fl_studio import registry, write, write_rules
from test_midi_provider import SESSION, FakeClient, make_bridge
from test_slot_step import dispatch, load_bridge

CMD = "arrangement.jump_to_marker"


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.bridge, self.state = load_bridge()
        self.state.reset()
        self.state.ARRANGEMENT_MARKERS = [(0, "Intro"), (384, "Drop")]

    def jump(self, **changes):
        args = dict(delta=1, select=True, session_fingerprint=self.bridge.SESSION_FINGERPRINT,
                    expected_before={"song_pos_ticks": self.state.SONG_POS_TICKS})
        args.update(changes)
        return dispatch(self.bridge, CMD, args)

    def test_jumps_and_the_read_reports_the_position(self):
        result = self.jump()["result"]
        self.assertEqual((result["verified"], result["after"]["song_pos_ticks"]), (True, 384))
        read = dispatch(self.bridge, "arrangement.markers", {})["result"]
        self.assertEqual((read["song_pos_ticks"], read["has_markers"], read["playing"], read["names"]),
                         (384, True, False, ["Intro", "Drop"]))

    def test_one_marker_already_there_is_not_verified_and_not_false(self):
        self.state.ARRANGEMENT_MARKERS = [(0, "Intro")]
        self.assertIsNone(self.jump()["result"]["verified"])

    def test_refusals(self):
        self.assertFalse(self.jump(delta=2)["ok"])
        self.assertFalse(self.jump(select=1)["ok"])
        self.assertFalse(self.jump(expected_before={"song_pos_ticks": 7})["ok"])
        self.state.PLAYING = True
        self.assertFalse(self.jump()["ok"])
        self.state.PLAYING, self.state.ARRANGEMENT_MARKERS = False, []
        self.assertFalse(self.jump()["ok"])
        self.assertEqual(self.state.SONG_POS_TICKS, 0)


class Sequence(FakeClient):
    """arrangement.markers answers change once the jump was sent."""

    def __init__(self, before, after, **flags):
        base = dict({"song_pos_ticks": before, "playing": False, "recording": False, "has_markers": True}, **flags)
        sha = write_rules.source_sha256()
        super().__init__({"ping": {"pong": True, "session_fingerprint": SESSION, "verified_writes_enabled": True,
                                   "bridge_source_sha256": sha},
                          "arrangement.markers": base, CMD: {"verified": True if before != after else None}},
                         peer=(SESSION, sha))
        self.after = dict(base, song_pos_ticks=after)

    def call(self, cmd, **args):
        answer = super().call(cmd, **args)
        if cmd == CMD:
            self.replies["arrangement.markers"] = self.after
        return answer


class HostWriterCase(unittest.TestCase):
    ARGS = {"delta": 1, "select": True}

    def run_write(self, client, before=0, **kw):
        with tempfile.TemporaryDirectory() as raw:
            writer = write.GuardedWriter(make_bridge(client)[0], workspace=Path(raw), predicates={
                "fl_running": lambda: True, "bridge_importable": lambda: True})
            return writer.write("transport.marker_jump", self.ARGS, SESSION, {"song_pos_ticks": before}, **kw)

    def test_not_selectable_until_proven_live(self):
        client = Sequence(0, 384)
        receipt = self.run_write(client)
        self.assertEqual((receipt["outcome"], receipt["code"]), ("refused", "EVIDENCE_TOO_LOW"))

    def test_trial_is_verified_only_partially(self):
        receipt = self.run_write(Sequence(0, 384), min_evidence="documented")
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["verified_complete"]),
                         ("applied", True, False), receipt)

    def test_unmoved_playhead_is_null_and_does_not_latch(self):
        receipt = self.run_write(Sequence(0, 0), min_evidence="documented")
        self.assertEqual((receipt["outcome"], receipt["verified"], receipt["latch_id"]), ("applied", None, None))

    def test_stale_or_playing_is_refused_before_the_send(self):
        for client, before in ((Sequence(0, 384), 5), (Sequence(0, 384, playing=True), 0),
                               (Sequence(0, 384, has_markers=False), 0)):
            receipt = self.run_write(client, before, min_evidence="documented")
            self.assertEqual(receipt["code"], "STALE_EXPECTATION", receipt)
            self.assertNotIn(CMD, [name for name, _ in client.calls])

    def test_operation(self):
        op = next(o for o in registry.operations() if o.command == CMD)
        self.assertEqual((op.name, op.tool, op.routes[0].evidence),
                         ("fl.write.transport.marker_jump", "fl_transport", "documented"))


if __name__ == "__main__":
    unittest.main()
