import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from window_layout import DesktopWindows, MoveResult, WindowLayoutSession


class LayoutSessionTests(TestCase):
    def setUp(self):
        self.session = WindowLayoutSession()
        self.api = Mock()
        self.api.primary_monitor.return_value = (1, 'primary')
        self.api.windows.return_value = [101, 102, 103]
        self.api.is_application_window.return_value = True
        self.api.capture_window.side_effect = lambda hwnd: SimpleNamespace(hwnd=hwnd)
        self.api.move_window.return_value = True
        self.api.restore_window.return_value = True

    def test_all_positions_are_captured_before_any_move_and_duplicates_do_not_overwrite(self):
        self.assertEqual(self.session.gather(api=self.api), MoveResult(3))
        calls = [call[0] for call in self.api.mock_calls]
        self.assertLess(max(i for i, name in enumerate(calls) if name == 'capture_window'),
                        min(i for i, name in enumerate(calls) if name == 'move_window'))
        self.assertEqual(self.session.gather(api=self.api), MoveResult())
        self.assertEqual(self.api.capture_window.call_count, 3)
        self.assertEqual(self.session.restore(api=self.api), MoveResult(3))
        self.assertFalse(self.session.has_snapshot)
        self.assertEqual(self.session.restore(api=self.api), MoveResult())
        self.assertEqual(self.api.restore_window.call_count, 3)
        self.session.gather(api=self.api)
        self.assertEqual(self.api.capture_window.call_count, 6)

    def test_capture_failure_never_moves_the_window_and_other_windows_continue(self):
        self.api.capture_window.side_effect = [OSError('closed'), SimpleNamespace(hwnd=102), SimpleNamespace(hwnd=101)]
        self.assertEqual(self.session.gather(api=self.api), MoveResult(2, 1))
        self.assertEqual([call.args[0] for call in self.api.move_window.call_args_list], [102, 101])

    def test_initial_sleep_is_noop_and_closed_or_failed_windows_do_not_block_restoration(self):
        self.session.restore(api=self.api)
        self.api.monitors.assert_not_called()
        self.session.gather(api=self.api)
        self.api.restore_window.side_effect = [False, OSError('missing monitor'), True]
        self.assertEqual(self.session.restore(api=self.api), MoveResult(1, 1))
        self.assertFalse(self.session.has_snapshot)

    def test_closed_or_reused_handles_and_missing_display_are_not_moved(self):
        api = object.__new__(DesktopWindows)
        api.identity = Mock(return_value=(2, 20, 'other'))
        api.is_application_window = Mock(return_value=True)
        saved = SimpleNamespace(hwnd=100, identity=(1, 10, 'old'), monitor_name='secondary')
        self.assertFalse(api.restore_window(saved, []))
        api.identity.return_value = None
        self.assertFalse(api.restore_window(saved, []))
        api.identity.return_value = saved.identity
        with self.assertRaisesRegex(OSError, 'モニター'):
            api.restore_window(saved, [])


if __name__ == '__main__':
    main()
