# Ported from PostFader tests/test_midi_handshake.py (Apache-2.0, pinned commit 480bedd1cde98fe272c5e02f66efd7aa83315d0b);
# changes: import paths, ROOT/path constants and skip markers only. See docs/VENDORED.md.
"""Passive negotiation under delayed/missing/unsupported FL heartbeats."""
import unittest
from unittest.mock import patch, Mock
from fl_studio.bridge import client as b


class MidiHandshakeTests(unittest.TestCase):
    def run_wait(self, hello_after=None, wire=None):
        clock=[0.0]
        t=b._MidiTransport('test-only',30)
        t.midi_out=Mock()
        sender=t.midi_out
        def drain():
            if hello_after is not None and clock[0]>=hello_after:
                t.hello_seen=True
                t.hello_payload={'protocol':2,b.MIDI_WIRE_PROTOCOL_FIELD:
                    b.MIDI_WIRE_PROTOCOL_VERSION if wire is None else wire}
        def sleep(seconds): clock[0]+=seconds
        with patch.object(t,'_open',return_value=True), patch.object(t,'_drain',side_effect=drain), \
             patch.object(b.time,'monotonic',side_effect=lambda:clock[0]), \
             patch.object(b.time,'sleep',side_effect=sleep):
            try:
                result=t.available()
            finally:
                # Negotiation must never send a request, even on failure.
                sender.send_message.assert_not_called()
        return t,result,clock[0]

    def test_delayed_hello_is_accepted_without_request_or_reopen(self):
        t,ok,elapsed=self.run_wait(hello_after=4)
        self.assertTrue(ok)
        self.assertEqual(t.availability_reason,'heartbeat_received')
        self.assertGreaterEqual(elapsed,4)
        self.assertLess(elapsed,b.MIDI_HELLO_TIMEOUT_SECONDS)

    def test_absent_heartbeat_is_bounded_and_closes_handles(self):
        t,ok,elapsed=self.run_wait()
        self.assertFalse(ok)
        self.assertEqual(t.availability_reason,'heartbeat_timeout')
        self.assertIsNone(t.midi_in)
        self.assertIsNone(t.midi_out)
        self.assertLess(elapsed,b.MIDI_HELLO_TIMEOUT_SECONDS+.02)

    def test_near_deadline_hello_succeeds_but_late_hello_does_not_send(self):
        self.assertTrue(self.run_wait(hello_after=7.9)[1])
        self.assertFalse(self.run_wait(hello_after=8.1)[1])

    def test_timeout_with_unrelated_midi_is_not_claimed_malformed_hello(self):
        t=b._MidiTransport('test-only',30)
        clock=[0.0]
        def drain(): t.received_midi_messages+=1
        with patch.object(t,'_open',return_value=True),patch.object(t,'_drain',side_effect=drain), \
             patch.object(b.time,'monotonic',side_effect=lambda:clock[0]), \
             patch.object(b.time,'sleep',side_effect=lambda seconds:clock.__setitem__(0,clock[0]+seconds)):
            self.assertFalse(t.available())
        self.assertEqual(t.availability_reason,'heartbeat_timeout_with_midi_data')

    def test_legacy_hello_is_rejected_before_any_send(self):
        with self.assertRaises(b.MidiWireProtocolMismatchError):
            self.run_wait(hello_after=0,wire=1)

    def test_port_open_failure_does_not_wait_for_heartbeat(self):
        t=b._MidiTransport('test-only',30)
        with patch.object(t,'_open',return_value=False),patch.object(t,'_drain') as drain:
            self.assertFalse(t.available())
            drain.assert_not_called()
        self.assertEqual(t.availability_reason,'port_open_failed')


if __name__=='__main__': unittest.main()
