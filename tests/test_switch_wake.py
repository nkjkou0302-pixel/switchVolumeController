import sys
from pathlib import Path
from unittest import TestCase, main

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from switch_wake import SwitchWakeDetector
from window_layout import Rect, fit_window


class ConfiguredWakeTests(TestCase):
    def setUp(self):
        self.detector = SwitchWakeDetector(sleep_seconds=15, fast_sleep_seconds=1)
        self.t = 0.0

    def feed(self, seconds, mean, deviation, checksum=None):
        events = 0
        for _ in range(round(seconds * 2)):
            events += self.detector.observe(self.t, mean, deviation, checksum)
            self.t += 0.5
        return events

    def test_sleep_then_picture_fires_once_per_wake(self):
        self.assertEqual(self.feed(17, 3, 2.2), 0)
        self.assertEqual(self.feed(30, 80, 24), 1)
        self.assertEqual(self.feed(17, 8, 0.2), 0)
        self.assertEqual(self.feed(10, 50, 30), 1)

    def test_already_playing_and_brief_dark_transitions_do_not_move_windows(self):
        self.assertEqual(self.feed(20, 80, 24), 0)
        for _ in range(3):
            self.assertEqual(self.feed(10, 8, 0.2), 0)
            self.assertEqual(self.feed(3, 80, 24), 0)

    def test_short_confirmed_standby_rearms_on_every_wake(self):
        self.feed(5, 80, 24)
        for cycle in range(5):
            with self.subTest(cycle=cycle):
                self.assertEqual(self.feed(1.5, 3, 2.2, "EBE90700"), 0)
                self.assertTrue(self.detector.armed)
                self.assertEqual(self.feed(3, 80, 24), 1)
                self.assertEqual(self.feed(3, 80, 24), 0)

    def test_similar_dark_frame_or_single_standby_flash_does_not_rearm(self):
        self.assertEqual(self.feed(5, 3, 2.2, "00000700"), 0)
        self.assertEqual(self.feed(3, 80, 24), 0)
        for _ in range(3):
            self.feed(0.5, 3, 2.2, "EBE90700")
            self.feed(0.5, 3, 2.2, "00000700")
        self.assertEqual(self.feed(3, 80, 24), 0)

    def test_real_capture_standby_log_uses_fast_path(self):
        for timestamp in (0, 0.5, 1):
            self.assertFalse(self.detector.read_line(
                f"[Parsed_showinfo_5 @ abc] n:0 pts_time:{timestamp} fmt:gray "
                "checksum:EBE90700 plane_checksum:[EBE90700] mean:[3] stdev:[2.2]"))
        self.assertTrue(self.detector.armed)
        self.assertFalse(self.detector.observe(1.5, 80, 24))
        self.assertFalse(self.detector.observe(2, 80, 24))
        self.assertFalse(self.detector.observe(2.5, 80, 24))
        self.assertFalse(self.detector.observe(3, 80, 24))
        self.assertTrue(self.detector.observe(3.5, 80, 24))

    def test_sleep_transition_fires_once_in_each_short_cycle(self):
        for cycle in range(5):
            sleeps = 0
            for _ in range(10):
                self.feed(0.5, 3, 2.2, "EBE90700")
                sleeps += self.detector.sleep_detected
            self.assertEqual(sleeps, 1, cycle)
            self.assertEqual(self.feed(3, 80, 24), 1)
            self.assertFalse(self.detector.sleep_detected)

    def test_ordinary_dark_fades_and_log_metadata_never_repeat_sleep(self):
        for _ in range(10):
            self.feed(0.5, 3, 2.2, "00000700")
            self.assertFalse(self.detector.sleep_detected)
        self.feed(3, 80, 24)
        self.feed(1.5, 3, 2.2, "EBE90700")
        self.assertTrue(self.detector.sleep_detected)
        self.detector.read_line("[Parsed_showinfo_5 @ abc] color_range:pc")
        self.assertFalse(self.detector.sleep_detected)

    def test_picture_must_stay_present(self):
        self.feed(17, 8, 0.2)
        self.assertEqual(self.feed(1, 80, 24), 0)
        self.assertEqual(self.feed(1, 8, 0.2), 0)
        self.assertEqual(self.feed(2, 80, 24), 0)
        self.assertEqual(self.feed(1, 80, 24), 1)

    def test_dark_game_with_detail_is_not_blank(self):
        self.assertEqual(self.feed(30, 10, 5), 0)
        self.assertEqual(self.feed(10, 80, 24), 0)

    def test_confirmed_sleep_survives_wake_negotiation_and_timestamp_restart(self):
        self.feed(17, 8, 0.2)
        self.t += 5
        self.assertEqual(self.feed(1, 80, 24), 0)
        self.assertEqual(self.feed(9, 80, 24), 1)
        self.feed(17, 8, 0.2)
        self.t = 0
        self.assertEqual(self.feed(10, 80, 24), 1)
        self.assertEqual(self.feed(10, 80, 24), 0)

    def test_frame_gap_without_confirmed_standby_does_not_trigger_wake(self):
        self.feed(5, 80, 24)
        self.t += 5
        self.assertEqual(self.feed(10, 80, 24), 0)

    def test_showinfo_line_is_parsed_without_treating_other_logs_as_frames(self):
        for n in range(35):
            self.assertFalse(self.detector.read_line(
                f"[Parsed_showinfo_5 @ abc] n:{n} pts_time:{n / 2} mean:[8] stdev:[0.2]"))
        self.assertFalse(self.detector.read_line("error: capture stopped"))
        self.assertFalse(self.detector.read_line("[Parsed_showinfo_5 @ abc] color_range:pc"))
        events = [self.detector.read_line(
            f"[Parsed_showinfo_5 @ abc] n:{n} pts_time:{n / 2} mean:[80] stdev:[25.4]")
            for n in range(35, 45)]
        self.assertEqual(sum(events), 1)


class DefaultWakeTests(TestCase):
    def setUp(self):
        self.detector = SwitchWakeDetector()
        self.t = 0.0

    def feed(self, seconds, checksum="EBE90700", mean=3, deviation=2.2):
        sleeps = wakes = 0
        for _ in range(round(seconds * 2)):
            wakes += self.detector.observe(self.t, mean, deviation, checksum)
            sleeps += self.detector.sleep_detected
            self.t += 0.5
        return sleeps, wakes

    def test_brief_real_standby_signal_losses_never_restore_windows(self):
        for duration in (0.5, 1.5, 3, 5, 7.5):
            self.assertEqual(self.feed(duration), (0, 0))
            self.assertEqual(self.feed(3, "12345678", 80, 24), (0, 0))

    def test_even_long_game_black_screens_are_not_sleep(self):
        self.assertEqual(self.feed(180, "00000700"), (0, 0))
        self.assertEqual(self.feed(3, "12345678", 80, 24), (0, 0))

    def test_sustained_confirmed_standby_sleeps_and_wakes_once_per_cycle(self):
        for _ in range(3):
            self.assertEqual(self.feed(8.5), (1, 0))
            self.assertEqual(self.feed(10), (0, 0))
            self.assertEqual(self.feed(3, "12345678", 80, 24), (0, 1))

    def test_different_dark_frames_break_continuous_standby_evidence(self):
        self.feed(6)
        self.feed(0.5, "00000700")
        self.assertEqual(self.feed(6), (0, 0))

    def test_missing_frames_do_not_complete_sleep_confirmation(self):
        self.feed(6)
        self.t += 10
        self.assertEqual(self.feed(6), (0, 0))
        self.assertEqual(self.feed(3, "12345678", 80, 24), (0, 0))


class LayoutTests(TestCase):
    def test_negative_secondary_coordinates_map_into_primary_work_area(self):
        source = Rect(-1920, 121, 0, 1153)
        target = Rect(0, 0, 2560, 1392)
        moved = fit_window(Rect(-1800, 200, -1300, 500), source, target)
        self.assertTrue(target.contains(moved))
        self.assertEqual((moved.width, moved.height), (500, 300))

    def test_oversized_window_is_fitted_inside_taskbar_margins(self):
        target = Rect(50, 40, 1920, 1040)
        moved = fit_window(Rect(-2500, -400, 1000, 1700), Rect(-2560, 0, 0, 1440), target)
        self.assertEqual(moved, target)

    def test_relative_corner_is_retained_across_resolutions(self):
        moved = fit_window(Rect(3000, 600, 4000, 1000), Rect(2000, 0, 4000, 1000), Rect(0, 0, 2560, 1392))
        self.assertEqual(moved, Rect(1560, 992, 2560, 1392))


if __name__ == "__main__":
    main()
