import sys
import tkinter as tk
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_widgets import MarqueeLabel


class MarqueeTests(TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.geometry("180x38")
        self.title = MarqueeLabel(self.root, text="短い曲名", bg="#372E3D",
                                  fg="white", font=("Yu Gothic UI", 14, "bold"))
        self.title.pack(fill="both", expand=True)
        self.root.update()
        self.now = 100.0
        self.clock = patch("music_widgets.time.monotonic", side_effect=lambda: self.now)
        self.clock.start()
        self.long_title = "最後の文字まで表示する長い曲のタイトル / A long song title"

    def tearDown(self):
        self.clock.stop()
        self.root.destroy()

    def advance(self, seconds):
        self.now += seconds
        self.title._cancel_animation()
        self.title._advance()

    def test_short_title_is_centered_and_has_no_timer(self):
        bounds = self.title.bbox(self.title._copies[0])
        self.assertAlmostEqual((bounds[0] + bounds[2]) / 2,
                               self.title.winfo_width() / 2, delta=1)
        self.assertIsNone(self.title._job)
        self.assertEqual(self.title.itemcget(self.title._copies[1], "state"), "hidden")

    def test_scroll_reveals_the_end_and_pauses_half_a_second_each_lap(self):
        self.title.set_text(self.long_title)
        self.advance(0.49)
        self.assertEqual(self.title._offset, 0)
        self.advance(0.21)
        self.assertAlmostEqual(self.title._offset, 7.2)
        distance_to_end = self.title._text_width - self.title.winfo_width() + 8
        self.advance((distance_to_end - self.title._offset) / self.title.SPEED)
        bounds = self.title.bbox(self.title._copies[0])
        self.assertLess(bounds[0], 0)
        self.assertLessEqual(bounds[2], self.title.winfo_width())
        lap = self.title._text_width + self.title.GAP
        self.advance((lap - self.title._offset) / self.title.SPEED + 0.001)
        self.assertEqual(self.title._offset, 0)
        self.advance(0.49)
        self.assertEqual(self.title._offset, 0)
        self.advance(0.02)
        self.assertGreater(self.title._offset, 0)

    def test_identical_metadata_does_not_restart_scrolling(self):
        self.title.set_text(self.long_title)
        self.advance(2)
        offset, job = self.title._offset, self.title._job
        for _ in range(3):
            self.title.set_text(self.long_title)
        self.assertGreater(offset, 0)
        self.assertEqual(self.title._offset, offset)
        self.assertEqual(self.title._job, job)
        self.title.set_text(self.long_title + " 新しい曲")
        self.assertEqual(self.title._offset, 0)
        self.advance(0.49)
        self.assertEqual(self.title._offset, 0)

    def test_resize_and_shorter_title_stop_unneeded_animation(self):
        self.title.set_text(self.long_title)
        self.root.geometry(f"{self.title._text_width + 30}x38")
        self.root.update()
        self.assertIsNone(self.title._job)
        self.root.geometry("180x38")
        self.root.update()
        self.assertIsNotNone(self.title._job)
        self.title.set_text("短い曲名")
        self.assertIsNone(self.title._job)
        self.title.set_text(self.long_title)
        job = self.title._job
        self.title.destroy()
        with self.assertRaises(tk.TclError):
            self.root.tk.call("after", "info", job)


if __name__ == "__main__":
    main()
