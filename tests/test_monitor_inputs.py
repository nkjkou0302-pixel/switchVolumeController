from contextlib import contextmanager
import ctypes as ct
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitor_inputs import Display, MonitorInputs, switch_secondary_to_hdmi1


class FakeInputs:
    def __init__(self, values, *, primary=False, present=True):
        self.values = iter(values)
        self.last_value = None
        self.target = Display(2, "dell-secondary", "Dell G2422HS", primary)
        self.present = present
        self.writes = []
        self.opened = self.closed = 0

    def displays(self):
        return [Display(1, "main", "Main monitor", True)] + ([self.target] if self.present else [])

    @contextmanager
    def physical(self, display):
        self.opened += 1
        try:
            yield display.handle
        finally:
            self.closed += 1

    def read_input(self, handle):
        value = self.last_value = next(self.values, self.last_value)
        if isinstance(value, Exception):
            raise value
        return value

    def write_input(self, handle, value):
        self.writes.append((handle, value))


class MonitorInputTests(TestCase):
    def test_connection_id_change_matches_unique_hardware_model(self):
        api = FakeInputs([0x11])
        api.target = Display(2, r"\\?\DISPLAY#DELA1E7#new-connection", "Dell", False)
        result = switch_secondary_to_hdmi1(r"\\?\DISPLAY#DELA1E7#old-connection", api=api)
        self.assertEqual(result.state, "already")

    def test_ambiguous_hardware_model_is_not_guessed(self):
        api = FakeInputs([])
        api.displays = lambda: [Display(n, f"DISPLAY#DELA1E7#{n}", "Dell", False) for n in (1, 2)]
        with self.assertRaises(OSError):
            switch_secondary_to_hdmi1("DISPLAY#DELA1E7#old", api=api)
        self.assertEqual(api.opened, 0)

    def run_switch(self, api):
        with patch("monitor_inputs.time.sleep"):
            return switch_secondary_to_hdmi1("dell-secondary", api=api)

    def test_only_secondary_is_changed_from_dp_to_hdmi1_and_handle_is_released(self):
        api = FakeInputs([0x0F, 0x0F, 0x11])
        self.assertEqual(self.run_switch(api).state, "switched")
        self.assertEqual(api.writes, [(2, 0x11)])
        self.assertGreater(api.opened, 1)
        self.assertEqual(api.opened, api.closed)

    def test_missing_or_now_primary_target_never_changes_another_display(self):
        for api in (FakeInputs([], present=False), FakeInputs([], primary=True)):
            with self.subTest(api=api), self.assertRaises(OSError):
                self.run_switch(api)
            self.assertEqual(api.opened, 0)
            self.assertEqual(api.writes, [])

    def test_already_hdmi1_and_other_inputs_are_not_written(self):
        for value, state in ((0x11, "already"), (0x12, "other_input")):
            api = FakeInputs([value])
            self.assertEqual(self.run_switch(api).state, state)
            self.assertEqual(api.writes, [])
            self.assertEqual(api.closed, 1)

    def test_lost_reply_after_switch_is_reported_as_requested_not_confirmed(self):
        api = FakeInputs([0x0F, OSError("DP disconnected")])
        self.assertEqual(self.run_switch(api).state, "requested")
        self.assertEqual(api.writes, [(2, 0x11)])
        self.assertEqual(api.closed, api.opened)

    def test_failed_initial_read_never_writes_and_releases_handle(self):
        api = FakeInputs([OSError("DDC unavailable")])
        with self.assertRaises(OSError):
            self.run_switch(api)
        self.assertEqual(api.writes, [])
        self.assertEqual(api.closed, 3)

    def test_transient_read_failure_reopens_and_then_switches(self):
        api = FakeInputs([OSError("busy"), 0x0F, 0x11])
        self.assertEqual(self.run_switch(api).state, "switched")
        self.assertEqual(api.writes, [(2, 0x11)])
        self.assertEqual(api.opened, 3)
        self.assertEqual(api.closed, api.opened)

    def test_retries_revalidate_primary_status_before_writing(self):
        api = FakeInputs([OSError("busy")])
        original_read = api.read_input
        def read(handle):
            api.target = Display(2, "dell-secondary", "Dell", True)
            return original_read(handle)
        api.read_input = read
        with self.assertRaises(OSError):
            self.run_switch(api)
        self.assertEqual(api.writes, [])
        self.assertEqual(api.closed, api.opened)

    def test_failed_write_reopens_and_rechecks_input(self):
        api = FakeInputs([0x0F, 0x11])
        api.write_input = Mock(side_effect=OSError("reply lost"))
        self.assertEqual(self.run_switch(api).state, "already")
        self.assertEqual(api.write_input.call_count, 1)
        self.assertEqual(api.closed, api.opened)

    def test_dell_repeated_byte_reply_is_normalized(self):
        from ctypes import wintypes as wt

        def reply(handle, code, kind, current, maximum):
            ct.cast(current, ct.POINTER(wt.DWORD)).contents.value = 0x0F0F
            return True

        api = MonitorInputs.__new__(MonitorInputs)
        api.dxva2 = SimpleNamespace(GetVCPFeatureAndVCPFeatureReply=Mock(side_effect=reply))
        self.assertEqual(api.read_input(2), 0x0F)
        self.assertEqual(api.dxva2.GetVCPFeatureAndVCPFeatureReply.call_args.args[1], 0x60)


if __name__ == "__main__":
    main()
