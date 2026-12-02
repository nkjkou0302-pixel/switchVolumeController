import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import av
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import ReplayRecorder, Segment


class RecordingTests(unittest.TestCase):
    def test_long_recording_pins_old_segments_without_blocking_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recorder = ReplayRecorder(root, root / "clips")
            recorder.record_directory = root / "long"
            recorder._folder = root / ".replay_buffer" / "session-test"
            recorder._folder.mkdir(parents=True)
            rows = []
            for i in range(100):
                name = f"segment-{i:09d}.ts"
                (recorder._folder / name).write_bytes(b"test")
                rows.append(f"{name},{i},{i+1}\n")
            (recorder._folder / "segments.csv").write_text("".join(rows))
            recorder._phase = "buffering"
            recorder._media_time = 5.5
            recorder._progress_at = time.monotonic()
            recorder.start_recording()
            recorder._media_time = 99
            recorder._refresh_segments()
            self.assertTrue((recorder._folder / "segment-000000005.ts").exists())
            self.assertFalse((recorder._folder / "segment-000000000.ts").exists())
            with patch.object(recorder._exporter, "submit") as submit:
                recorder.save()
                self.assertEqual(submit.call_args.args[1:], (54, 99))
                recorder.stop_recording()
                self.assertEqual(submit.call_args.args[1:], (5.5, 99))
            recorder._record_range = recorder._record_future = recorder._save_range = None
            recorder.stop()

    def test_stop_without_new_frames_releases_recording_state(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = ReplayRecorder(Path(directory))
            recorder._record_range = (5, None)
            recorder._media_time = 5
            future = recorder.stop_recording()
            self.assertFalse(recorder.recording)
            with self.assertRaises(RuntimeError):
                future.result()
            recorder.stop()

    def test_failed_long_export_preserves_source_after_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recorder = ReplayRecorder(root)
            recorder.record_directory = root / "long"
            folder = root / ".replay_buffer" / "session-test"
            folder.mkdir(parents=True)
            source = folder / "segment-000000000.ts"
            source.write_bytes(b"recoverable")
            (folder / "segments.csv").write_text(f"{source.name},0,2\n")
            recorder._folder = folder
            recorder._segments = [Segment(source, 0, 2)]
            recorder._record_range = (0, 1.5)
            with patch("replay.shutil.disk_usage", side_effect=OSError("disk unavailable")):
                with self.assertRaises(OSError):
                    recorder._export(0, 1.5, recording=True)
            recorder._media_time = 200
            recorder._refresh_segments()
            self.assertTrue(source.exists())
            recorder.stop()
            self.assertTrue(source.exists())

    def test_real_capture_pipeline_saves_audio_video_and_keeps_replay_running(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recorder = ReplayRecorder(root, root / "clips", fps=25, input_args=[
                "-re", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"])
            # The capture command expects both streams in input 0; use a lavfi graph.
            recorder.input_args = ["-re", "-f", "lavfi", "-i",
                "testsrc2=size=320x180:rate=25[out0];sine=frequency=440:sample_rate=48000[out1]"]
            recorder.record_directory = root / "long"
            recorder.start()
            def wait_until(predicate):
                deadline = time.monotonic() + 20
                while not predicate():
                    if time.monotonic() > deadline:
                        self.fail(str(recorder.snapshot()))
                    time.sleep(.05)
            try:
                wait_until(lambda: recorder._media_time > 2.55)
                recorder.start_recording()
                start = recorder._record_range[0]
                wait_until(lambda: recorder._media_time > start + 3)
                end = recorder._media_time
                future = recorder.stop_recording()
                replay_future = recorder.save()
                output = future.result(timeout=30)
                self.assertEqual(output.parent, root / "long")
                with av.open(str(output)) as video:
                    self.assertEqual(len(video.streams.audio), 1)
                    duration = video.duration / av.time_base
                    self.assertAlmostEqual(duration, end - start, delta=.15)
                    frames = iter(video.decode(video=0))
                    self.assertLess(abs(next(frames).time), .1)
                    self.assertGreater(sum(1 for _ in frames), 60)
                with av.open(str(output)) as audio:
                    self.assertLess(abs(next(audio.decode(audio=0)).time), .1)
                self.assertTrue(replay_future.result(timeout=30).is_file())
                self.assertIn(recorder.snapshot().phase, ("buffering", "ready"))
                self.assertFalse(recorder.recording)
            finally:
                recorder.stop()
