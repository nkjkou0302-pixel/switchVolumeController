from pathlib import Path
import io
import subprocess
import sys
import tempfile
from unittest import TestCase

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import find_ffmpeg, CREATE_NO_WINDOW
from stream_preview import AudioBuffer
from live_capture import LiveCapture, LiveSubscription, MAX_AUDIO_FRAMES


class AudioBufferTests(TestCase):
    def test_live_volume_change_is_applied_and_boost_is_clipped(self):
        level = [2.0]
        buffer = AudioBuffer(gain=lambda: level[0])
        buffer.append(np.ones((1920, 2), np.float32))
        output = np.empty((960, 2), np.float32)
        buffer.callback(output, 960, None, None)
        np.testing.assert_array_equal(output[480:], 1.0)
        level[0] = 0.0
        buffer.callback(output, 960, None, None)
        np.testing.assert_array_equal(output[480:], 0.0)

    def test_partial_reads_preserve_order_and_zero_fill_underflow(self):
        buffer = AudioBuffer()
        source = np.arange(14, dtype=np.float32).reshape(7, 2)
        buffer.append(source[:3])
        buffer.append(source[3:])
        first, second = np.empty((5, 2), np.float32), np.empty((5, 2), np.float32)
        buffer.callback(first, 5, None, None)
        buffer.callback(second, 5, None, None)
        np.testing.assert_array_equal(first, source[:5])
        np.testing.assert_array_equal(second[:2], source[5:])
        np.testing.assert_array_equal(second[2:], 0)

    def test_clear_discards_old_audio_even_after_partial_read(self):
        buffer = AudioBuffer()
        buffer.append(np.ones((100, 2), np.float32))
        buffer.callback(np.empty((50, 2), np.float32), 50, None, None)
        buffer.clear()
        buffer.append(np.full((50, 2), 0.25, np.float32))
        output = np.empty((100, 2), np.float32)
        buffer.callback(output, 100, None, None)
        np.testing.assert_array_equal(output[:50], 0.25)
        np.testing.assert_array_equal(output[50:], 0)


class LiveCaptureTests(TestCase):
    def test_slow_listener_keeps_only_latest_video_and_bounded_audio(self):
        subscription = LiveSubscription()
        subscription.push_video("old")
        subscription.push_video("new")
        for value in range(10):
            subscription.push_audio(np.full((2400, 2), value, np.float32))
        video, version, received, chunks, error = subscription.poll()
        self.assertEqual((video, version), ("new", 2))
        self.assertLessEqual(sum(map(len, chunks)), MAX_AUDIO_FRAMES)
        self.assertEqual(chunks[-1][0, 0], 9)
        self.assertFalse(subscription.poll()[3])

    def test_playback_audio_discards_backlog_before_it_becomes_seconds(self):
        buffer = AudioBuffer()
        for value in range(10):
            buffer.append(np.full((2400, 2), value, np.float32))
        self.assertLessEqual(sum(map(len, buffer.chunks)), MAX_AUDIO_FRAMES)
        self.assertEqual(buffer.chunks[-1][0, 0], 9)

    def test_live_pipe_decodes_source_resolution_and_pcm_without_replay_files(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            result = subprocess.run([find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=320x180:rate=25", "-f", "lavfi", "-i",
                            "sine=frequency=440:sample_rate=48000", "-t", "1",
                            "-c:v", "mjpeg", "-threads", "1", "-c:a", "pcm_s16le", "-ac", "2",
                            "-f", "nut", "pipe:1"], check=True, capture_output=True,
                           timeout=20, creationflags=CREATE_NO_WINDOW)
            live = LiveCapture()
            subscription = live.subscribe()
            live.read(io.BytesIO(result.stdout))
            frame, version, received, chunks, error = subscription.poll()
            self.assertEqual(version, 25)
            self.assertEqual((frame.width, frame.height), (320, 180))
            self.assertEqual(chunks[-1].shape[1], 2)
            self.assertGreater(float(np.max(np.abs(chunks[-1]))), 0.01)
            live.unsubscribe(subscription)
            self.assertFalse(live.subscriptions)
