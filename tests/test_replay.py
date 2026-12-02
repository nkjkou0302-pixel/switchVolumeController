import subprocess
import io
import sys
import tempfile
import time
from concurrent.futures import Future
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import ReplayRecorder, Segment, capture_devices, read_segments, select_segments


class ReplayTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.root = Path(self.temp.name)
        self.recorder = ReplayRecorder(self.root, self.root / "clips")

    def tearDown(self):
        self.recorder.stop()
        self.temp.cleanup()

    def test_device_detection_never_falls_back_to_webcam_or_microphone(self):
        output = b'"Iriun Webcam" (video)\n"Microphone" (audio)\n'
        with patch("replay.subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", output)):
            with self.assertRaisesRegex(RuntimeError, "USB2"):
                capture_devices("ffmpeg")

    def test_sleep_and_wake_counts_follow_frames_and_survive_detector_restart(self):
        recorder = self.recorder
        def feed(values):
            lines = []
            for timestamp, mean, deviation, checksum in values:
                lines.extend([f"[Parsed_showinfo_5 @ abc] pts_time:{timestamp} checksum:{checksum} "
                              f"mean:[{mean}] stdev:[{deviation}]\n",
                              "[Parsed_showinfo_5 @ abc] color_range:pc\n"])
            recorder._read_capture_errors(SimpleNamespace(stderr=io.StringIO(''.join(lines))), [])
        feed([(t / 2, 3, 2.2, 'EBE90700') for t in range(20)])
        self.assertEqual(recorder.snapshot().sleep_count, 1)
        self.assertIs(recorder.snapshot().switch_asleep, True)
        feed([(t / 2, 80, 24, '12345678') for t in range(20, 30)])
        self.assertEqual(recorder.snapshot().wake_count, 1)
        self.assertIs(recorder.snapshot().switch_asleep, False)
        recorder._wake_detector.reset()
        feed([(t / 2, 3, 2.2, 'EBE90700') for t in range(20)])
        self.assertEqual(recorder.snapshot().sleep_count, 2)
        self.assertEqual(recorder.snapshot().wake_count, 1)

    def test_capture_pair_is_selected_even_with_other_cameras(self):
        output = ('"Iriun Webcam" (video)\n"USB2 Video" (video)\n'
                  '"Digital Audio (USB2 Digital Audio)" (audio)\n"Microphone" (audio)\n').encode()
        with patch("replay.subprocess.run", return_value=subprocess.CompletedProcess([], 1, b"", output)):
            self.assertEqual(capture_devices("ffmpeg"), ("USB2 Video", "Digital Audio (USB2 Digital Audio)"))

    def test_segment_reader_rejects_paths_outside_its_own_buffer(self):
        (self.root / "segment-000000001.ts").write_bytes(b"video")
        (self.root / "segments.csv").write_text(
            "../other.ts,0,1\nsegment-000000001.ts,1,2\nsegment-000000002.ts,2,\n"
            "segment-000000001.ts,nan,3\n", encoding="utf-8")
        self.assertEqual(read_segments(self.root), [Segment(self.root / "segment-000000001.ts", 1, 2)])

    def test_clip_selection_includes_only_segments_covering_the_frozen_interval(self):
        segments = [Segment(self.root / f"{i}.ts", i, i + 1) for i in range(60)]
        chosen = select_segments(segments, 10.4, 55.4)
        self.assertEqual((chosen[0].start, chosen[-1].end), (10, 56))
        with self.assertRaises(RuntimeError):
            select_segments(segments[:55], 10.4, 55.4)
        with self.assertRaises(RuntimeError):
            select_segments(segments[:30] + segments[31:], 10.4, 55.4)

    def test_click_freezes_45_seconds_and_rejects_duplicate_save(self):
        recorder = self.recorder
        recorder._phase, recorder._media_time = "buffering", 60.25
        recorder._progress_at = time.monotonic()
        with patch.object(recorder._exporter, "submit", return_value=Future()) as submit:
            recorder.save()
            recorder._media_time = 62.0
            submit.assert_called_once_with(recorder._export, 15.25, 60.25)
            with self.assertRaisesRegex(RuntimeError, "保存中"):
                recorder.save()
        recorder._save_range = None

    def test_warmup_clip_uses_only_available_history(self):
        recorder = self.recorder
        recorder._phase, recorder._media_time = "buffering", 12.5
        recorder._progress_at = time.monotonic()
        with patch.object(recorder._exporter, "submit", return_value=Future()) as submit:
            recorder.save()
            submit.assert_called_once_with(recorder._export, 0.0, 12.5)
        recorder._save_range = None

    def test_buffer_cleanup_keeps_a_save_snapshot_pinned(self):
        recorder = self.recorder
        recorder._folder = self.root / ".replay_buffer" / "session-test"
        recorder._folder.mkdir(parents=True)
        rows = []
        for i in range(70):
            name = f"segment-{i:09d}.ts"
            (recorder._folder / name).write_bytes(b"video")
            rows.append(f"{name},{i},{i+1}\n")
        manifest = recorder._folder / "segments.csv"
        manifest.write_text("".join(rows), encoding="utf-8")
        recorder._media_time, recorder._save_range = 69.0, (10.5, 55.5)
        recorder._refresh_segments()
        self.assertFalse((recorder._folder / "segment-000000000.ts").exists())
        pinned = recorder._folder / "segment-000000010.ts"
        self.assertTrue(pinned.exists())
        # The live CSV eventually drops the entry, but the active snapshot still owns it.
        manifest.write_text("".join(rows[20:]), encoding="utf-8")
        recorder._refresh_segments()
        self.assertTrue(pinned.exists())
        recorder._save_range = None
        recorder._refresh_segments()
        self.assertFalse(pinned.exists())

    def test_export_failure_releases_the_snapshot_and_writes_no_clip(self):
        recorder = self.recorder
        recorder._segments = [Segment(self.root / "video.ts", 0, 2)]
        recorder._save_range = (0, 1.5)
        with patch("replay.shutil.disk_usage", side_effect=OSError("Drive unavailable")):
            with self.assertRaisesRegex(OSError, "Drive unavailable"):
                recorder._export(0, 1.5)
        self.assertIsNone(recorder._save_range)
        self.assertFalse(list((self.root / "clips").glob("*.mp4")))


if __name__ == "__main__":
    main()
