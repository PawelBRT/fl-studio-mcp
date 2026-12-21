# Ported from PostFader tests/test_bridge_project_save.py (Apache-2.0, pinned commit 480bedd1cde98fe272c5e02f66efd7aa83315d0b);
# changes: import paths, ROOT/path constants and skip markers only. See docs/VENDORED.md.
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE/'fakefl'), str(HERE.parents[1]/'fl_studio/bridge/fl_script')]
import device_UniversalBridge as bridge


class SaveVersionBridge(unittest.TestCase):
    def test_one_global_save_new_with_documented_default_flags(self):
        with patch.object(bridge, '_check_session_precondition'), \
             patch.object(bridge.general, 'safeToEdit', return_value=1), \
             patch.object(bridge.transport, 'isPlaying', return_value=False), \
             patch.object(bridge.transport, 'isRecording', return_value=False), \
             patch.object(bridge.midi, 'FPT_SaveNew', 93, create=True), \
             patch.object(bridge.transport, 'globalTransport', return_value=8) as dispatch:
            gen = bridge.cmd_project_save_new_version({'session_fingerprint': 'a'*32})
            next(gen)
            with self.assertRaises(StopIteration) as stopped: next(gen)
            dispatch.assert_called_once_with(93, 1, bridge.midi.PME_System, bridge.midi.GT_Global)
            self.assertFalse(stopped.exception.value['project_saved'])

    def test_not_safe_to_edit_does_not_dispatch(self):
        with patch.object(bridge, '_check_session_precondition'), \
             patch.object(bridge.general, 'safeToEdit', return_value=0), \
             patch.object(bridge.transport, 'globalTransport') as dispatch:
            with self.assertRaises(ValueError):
                next(bridge.cmd_project_save_new_version({'session_fingerprint':'a'*32}))
            dispatch.assert_not_called()


if __name__ == '__main__': unittest.main()
