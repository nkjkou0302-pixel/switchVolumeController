import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audio_engine import AudioMonitor, Device, GainProcessor


class GainTests(TestCase):
    def render(self, value, gain, in_channels=2, out_channels=2):
        processor = GainProcessor(48000)
        source = np.full((960, in_channels), value, dtype=np.float32)
        output = np.empty((960, out_channels), dtype=np.float32)
        processor.process(source, output, gain)  # Finish fade-in.
        clipped = processor.process(source, output, gain)
        return output, clipped

    def test_zero_is_silent(self):
        output, clipped = self.render(0.4, 0)
        np.testing.assert_array_equal(output, 0)
        self.assertFalse(clipped)

    def test_100_preserves_signal(self):
        output, _ = self.render(0.4, 1)
        np.testing.assert_allclose(output, 0.4)

    def test_200_doubles_signal(self):
        output, _ = self.render(-0.4, 2)
        np.testing.assert_allclose(output, -0.8)

    def test_boost_is_bounded_and_flagged(self):
        for sign in (-1, 1):
            output, clipped = self.render(sign * 0.8, 2)
            np.testing.assert_array_equal(output, sign)
            self.assertTrue(clipped)

    def test_stereo_channels_are_preserved(self):
        source = np.tile(np.array([0.2, -0.3], dtype=np.float32), (960, 1))
        output = np.empty_like(source)
        processor = GainProcessor(48000)
        processor.process(source, output, 1)
        processor.process(source, output, 1)
        np.testing.assert_array_equal(output, source)

    def test_mono_is_copied_to_both_channels(self):
        output, _ = self.render(0.2, 1, 1, 2)
        np.testing.assert_allclose(output, 0.2)

    def test_stereo_to_mono_is_averaged(self):
        source = np.tile(np.array([0.2, 0.6], dtype=np.float32), (960, 1))
        output = np.empty((960, 1), dtype=np.float32)
        processor = GainProcessor(48000)
        processor.process(source, output, 1)
        processor.process(source, output, 1)
        np.testing.assert_allclose(output, 0.4)

    def test_mute_finishes_in_10ms_across_small_blocks(self):
        processor = GainProcessor(48000)
        processor.process(np.ones((480, 2), dtype=np.float32), np.empty((480, 2), dtype=np.float32), 1)
        samples = []
        for _ in range(5):
            output = np.empty((120, 2), dtype=np.float32)
            processor.process(np.ones_like(output), output, 0)
            samples.extend(output[:, 0])
        self.assertTrue(np.all(np.diff(samples) <= 0.000001))
        np.testing.assert_array_equal(samples[480:], 0)


class MusicDuckingTests(TestCase):
    def test_disabling_and_enabling_ducking_changes_rendered_audio_smoothly(self):
        monitor = AudioMonitor()
        monitor.volume = 70
        monitor.music_playing = True
        source = np.full((960, 2), 0.5, dtype=np.float32)
        output = np.empty_like(source)
        monitor._callback(source, output, len(source), None, False)
        monitor.music_ducking_enabled = False
        monitor._callback(source, output, len(source), None, False)
        self.assertLess(output[0, 0], 0.071)
        self.assertTrue(np.all(np.diff(output[:, 0]) >= -1e-7))
        np.testing.assert_allclose(output[480:], 0.35)
        monitor.music_ducking_enabled = True
        monitor._callback(source, output, len(source), None, False)
        self.assertGreater(output[0, 0], 0.349)
        self.assertTrue(np.all(np.diff(output[:, 0]) <= 1e-7))
        np.testing.assert_allclose(output[480:], 0.07)
        self.assertEqual(monitor.volume, 70)

    def test_music_reduces_monitoring_and_restores_the_latest_volume(self):
        monitor = AudioMonitor()
        source = np.tile(np.array([0.4, -0.3], dtype=np.float32), (960, 1))
        output = np.empty_like(source)
        for volume, playing, gain in ((100, False, 1), (100, True, 0.2),
                                      (150, True, 0.3), (150, False, 1.5),
                                      (200, True, 0.4), (0, True, 0)):
            with self.subTest(volume=volume, playing=playing):
                monitor.volume = volume
                monitor.music_playing = playing
                monitor._callback(source, output, len(source), None, False)
                np.testing.assert_allclose(output[480:], source[480:] * gain, atol=1e-7)
                self.assertEqual(monitor.volume, volume)
                self.assertAlmostEqual(monitor.effective_volume, gain * 100)
        monitor.volume = 100
        monitor.muted = True
        monitor._callback(source, output, len(source), None, False)
        np.testing.assert_array_equal(output, 0)

    def test_music_volume_change_is_ramped_without_a_click(self):
        monitor = AudioMonitor()
        source = np.full((960, 2), 0.5, dtype=np.float32)
        output = np.empty_like(source)
        monitor._callback(source, output, len(source), None, False)
        monitor.music_playing = True
        monitor._callback(source, output, len(source), None, False)
        self.assertGreater(output[0, 0], 0.49)
        self.assertTrue(np.all(np.diff(output[:, 0]) <= 1e-7))
        np.testing.assert_allclose(output[480:], 0.1)


class FakeStream:
    def __init__(self, fail=False):
        self.fail = fail
        self.active = False
        self.closed = False
        self.latency = (0.01, 0.02)

    def start(self):
        if self.fail:
            raise RuntimeError("unplugged")
        self.active = True

    def abort(self):
        self.active = False

    def close(self):
        self.closed = True


class LifecycleTests(TestCase):
    source = Device(1, "Capture", "Windows WASAPI", 2, 0, 48000)
    output = Device(2, "Headphones", "Windows WASAPI", 0, 2, 48000)

    def test_start_stop_releases_stream_and_can_restart(self):
        monitor = AudioMonitor()
        opened = []
        def factory(**kwargs):
            stream = FakeStream()
            opened.append(stream)
            return stream
        with patch("audio_engine.sd.Stream", side_effect=factory):
            for _ in range(2):
                monitor.start(self.source, self.output)
                self.assertTrue(monitor.running)
                monitor.stop()
                self.assertFalse(monitor.running)
        self.assertTrue(all(s.closed for s in opened))

    def test_failed_streams_are_closed(self):
        opened = []
        def factory(**kwargs):
            stream = FakeStream(fail=True)
            opened.append(stream)
            return stream
        monitor = AudioMonitor()
        with patch("audio_engine.sd.Stream", side_effect=factory):
            with self.assertRaises(RuntimeError):
                monitor.start(self.source, self.output)
        self.assertFalse(monitor.running)
        self.assertTrue(all(s.closed for s in opened))

    def test_worker_initializes_com_before_stream_and_releases_after_close(self):
        events = []
        class FakeCom:
            def initialize(self):
                events.append(("com_init", threading.get_ident()))
            def close(self):
                events.append(("com_close", threading.get_ident()))
        class OrderedStream(FakeStream):
            def start(self):
                events.append(("start", threading.get_ident()))
                super().start()
            def close(self):
                events.append(("close", threading.get_ident()))
                super().close()
        monitor = AudioMonitor()
        with patch("audio_engine.ComApartment", FakeCom), patch("audio_engine.sd.Stream", return_value=OrderedStream()):
            with ThreadPoolExecutor(max_workers=1) as worker:
                worker.submit(monitor.start, self.source, self.output).result()
                self.assertEqual([name for name, _ in events], ["com_init", "start"])
                worker.submit(monitor.stop).result()
        self.assertEqual([name for name, _ in events], ["com_init", "start", "close", "com_close"])
        self.assertEqual(len({thread for _, thread in events}), 1)
        self.assertNotEqual(events[0][1], threading.get_ident())
        self.assertIsNone(monitor._com)

    def test_com_is_released_when_all_stream_attempts_fail(self):
        monitor = AudioMonitor()
        with patch("audio_engine.ComApartment") as apartment, patch("audio_engine.sd.Stream", side_effect=RuntimeError("device unavailable")):
            with self.assertRaises(RuntimeError):
                monitor.start(self.source, self.output)
            apartment.return_value.initialize.assert_called_once()
            apartment.return_value.close.assert_called_once()
        self.assertIsNone(monitor._com)


if __name__ == "__main__":
    main()
