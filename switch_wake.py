"""Debounce capture-card frames into console sleep and wake transitions."""
from __future__ import annotations

import math
import re


FRAME_STATS = re.compile(r"pts_time:([\d.eE+-]+).*?mean:\[([\d.]+)\].*?stdev:\[([\d.]+)\]")
FRAME_CHECKSUM = re.compile(r"\bchecksum:([0-9a-fA-F]{8})\b")
# Measured from USB2 Video in standby, with the replay's 32x18 grayscale probe.
# Only this measured standby frame is evidence of sleep by default.
SLEEP_CHECKSUMS = frozenset({"EBE90700"})


class SwitchWakeDetector:
    # This USB2 capture card emits a uniform near-black frame while asleep.
    # Short input renegotiations may emit the SAME standby image as real sleep.
    # Require sustained evidence; arbitrary dark game frames are not sleep.
    def __init__(self, sleep_seconds=None, wake_seconds=2.0, fast_sleep_seconds=8.0):
        self.sleep_seconds = sleep_seconds
        self.wake_seconds = wake_seconds
        self.fast_sleep_seconds = fast_sleep_seconds
        self.reset()

    def reset(self):
        self.blank_since = None
        self.standby_since = None
        self.picture_since = None
        self.previous_time = None
        self.armed = False
        self.sleep_detected = False

    def _confirm_sleep(self):
        if not self.armed:
            self.sleep_detected = True
        self.armed = True

    def observe(self, timestamp: float, mean: float, deviation: float, checksum: str | None = None) -> bool:
        self.sleep_detected = False
        if not all(math.isfinite(value) for value in (timestamp, mean, deviation)):
            self.reset()
            return False
        if self.previous_time is not None and not 0 < timestamp - self.previous_time <= 2:
            # HDMI negotiation may pause frames exactly when the console wakes.
            # Discard unfinished timing evidence, but retain confirmed standby.
            # The new picture must still remain stable for wake_seconds.
            confirmed_standby = self.armed
            self.reset()
            self.armed = confirmed_standby
        self.previous_time = timestamp
        # MJPEG decoding/resizing adds slight variation (measured sleep: 3 / 2.2).
        blank = mean <= 12 and deviation <= 3
        if blank:
            self.picture_since = None
            if self.blank_since is None:
                self.blank_since = timestamp
            if checksum and checksum.upper() in SLEEP_CHECKSUMS:
                if self.standby_since is None:
                    self.standby_since = timestamp
                if timestamp - self.standby_since >= self.fast_sleep_seconds:
                    self._confirm_sleep()
            else:
                self.standby_since = None
            if self.sleep_seconds is not None and timestamp - self.blank_since >= self.sleep_seconds:
                self._confirm_sleep()
            return False
        self.blank_since = None
        self.standby_since = None
        if not self.armed:
            return False
        if self.picture_since is None:
            self.picture_since = timestamp
        if timestamp - self.picture_since < self.wake_seconds:
            return False
        self.armed = False
        self.picture_since = None
        return True

    def read_line(self, line: str) -> bool:
        self.sleep_detected = False
        match = FRAME_STATS.search(line)
        if not match:
            return False
        checksum = FRAME_CHECKSUM.search(line)
        return self.observe(*(float(value) for value in match.groups()),
                            checksum=checksum.group(1) if checksum else None)
