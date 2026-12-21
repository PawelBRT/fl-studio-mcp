# Ported from PostFader tests/test_startup_recovery.py (Apache-2.0, pinned commit 480bedd1cde98fe272c5e02f66efd7aa83315d0b);
# changes: import paths, ROOT/path constants and skip markers only. See docs/VENDORED.md.
"""Deterministic tests; no live FL, MIDI port, socket, or filesystem transport."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE/'fakefl'), str(HERE.parents[1]/'fl_studio/bridge/fl_script')]
import device_UniversalBridge as bridge


class StartupRecovery(unittest.TestCase):
    def setUp(self):
        bridge._transport = bridge._NullTransport()
        bridge._project_loading = False
        bridge._jobs = []
        bridge._next_midi_retry = 0
        bridge._midi_retry_attempts = 0
        bridge._last_midi_assignment_status = None

    def test_missing_output_and_probe_exception_are_distinct(self):
        with patch.object(bridge.device, 'isAssigned', return_value=False):
            self.assertEqual(bridge._midi_output_assignment(), (False, 'linked_output_unavailable'))
        with patch.object(bridge.device, 'isAssigned', side_effect=RuntimeError('native getter failed')):
            self.assertEqual(bridge._midi_output_assignment(), (False, 'linked_output_probe_failed:RuntimeError'))

    def test_optional_output_integer_zero_is_not_ready(self):
        with patch.object(bridge.device, 'isAssigned', return_value=True), \
             patch.object(bridge.device, 'isMidiOutAssigned', return_value=0):
            self.assertEqual(bridge._midi_output_assignment(), (False, 'midi_output_unavailable'))

    def test_present_optional_probe_attribute_error_is_not_missing_api(self):
        with patch.object(bridge.device, 'isAssigned', return_value=True), \
             patch.object(bridge.device, 'isMidiOutAssigned', side_effect=AttributeError('inside API')):
            self.assertEqual(bridge._midi_output_assignment(), (False, 'midi_output_probe_failed:AttributeError'))

    def test_unexpected_assignment_values_are_not_ready(self):
        for value in (None, -1, 2, '1', 1.0):
            with self.subTest(value=value), patch.object(bridge.device, 'isAssigned', return_value=value):
                self.assertEqual(bridge._midi_output_assignment(), (False, 'linked_output_probe_failed:unexpected_type'))
            with self.subTest(output=value), patch.object(bridge.device, 'isAssigned', return_value=1), \
                 patch.object(bridge.device, 'isMidiOutAssigned', return_value=value):
                self.assertEqual(bridge._midi_output_assignment(), (False, 'midi_output_probe_failed:unexpected_type'))

    def test_exhausted_budget_still_diagnoses_without_restart(self):
        bridge._midi_retry_attempts = 8
        with patch.object(bridge.device, 'isAssigned', side_effect=[False, True]), \
             patch.object(bridge.device, 'isMidiOutAssigned', return_value=True), \
             patch.object(bridge.time, 'monotonic', side_effect=[10, 12]), \
             patch.object(bridge, '_MidiTransport') as factory, patch.object(bridge, '_log') as log:
            bridge._recover_unassigned_midi(); bridge._recover_unassigned_midi()
            factory.assert_not_called()
            self.assertEqual(log.call_count, 2)
            log.assert_called_with('MIDI startup assignment: ready')

    def test_assignment_failure_never_starts_transport_and_logs_once(self):
        with patch.object(bridge.device, 'isAssigned', side_effect=RuntimeError('not ready')), \
             patch.object(bridge.time, 'monotonic', side_effect=[10, 12]), \
             patch.object(bridge, '_MidiTransport') as factory, patch.object(bridge, '_log') as log:
            bridge._recover_unassigned_midi(); bridge._recover_unassigned_midi()
            factory.assert_not_called()
            log.assert_called_once_with('MIDI startup assignment: linked_output_probe_failed:RuntimeError')

    def test_summary_counts_global_group(self):
        with patch.object(bridge.channels, 'channelCount', side_effect=lambda global_count=False: 18 if global_count else 7):
            self.assertEqual(bridge.cmd_project_info({})['channel_count'], 18)

    def test_late_port_recovers_once_without_changing_write_mode(self):
        mode = bridge.LEAN_WRITES_ENABLED
        with patch.object(bridge.device, 'isAssigned', return_value=False) as assigned, \
             patch.object(bridge.time, 'monotonic', return_value=10) as now, \
             patch.object(bridge, '_MidiTransport') as factory:
            factory.return_value.name = 'midi'
            bridge._recover_unassigned_midi()
            factory.assert_not_called()
            assigned.return_value = True
            now.return_value = 12
            bridge._recover_unassigned_midi()
            bridge._recover_unassigned_midi()
            factory.assert_called_once()
            factory.return_value.start.assert_called_once()
            self.assertEqual(bridge.LEAN_WRITES_ENABLED, mode)

    def test_failed_starts_are_bounded_and_closed(self):
        with patch.object(bridge.time, 'monotonic', return_value=10) as now, \
             patch.object(bridge, '_MidiTransport') as factory:
            factory.return_value.start.side_effect = RuntimeError('port not ready')
            for i in range(12):
                now.return_value = 10 + i * 40
                bridge._recover_unassigned_midi()
            self.assertEqual(factory.call_count, 8)
            self.assertEqual(factory.return_value.close.call_count, 8)
            self.assertEqual(bridge._transport.name, 'none')

    def test_no_restart_during_load_pending_work_or_active_transport(self):
        with patch.object(bridge, '_MidiTransport') as factory:
            bridge._project_loading = True
            bridge._recover_unassigned_midi()
            bridge._project_loading = False
            bridge._jobs = [object()]
            bridge._recover_unassigned_midi()
            bridge._jobs = []
            bridge._transport = type('Live', (), {'name': 'midi'})()
            bridge._recover_unassigned_midi()
            factory.assert_not_called()


if __name__ == '__main__': unittest.main()
