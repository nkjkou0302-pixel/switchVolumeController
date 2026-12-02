"""Real FFmpeg telemetry check with generated sleep, wake, then sleep."""
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import ReplayRecorder
from switch_wake import SwitchWakeDetector


def main():
    with tempfile.TemporaryDirectory(prefix="wake-capture-", dir=Path(__file__).resolve().parent) as folder:
        root = Path(folder)
        recorder = ReplayRecorder(root, root / "clips", fps=30, input_args=[
            "-f", "lavfi", "-i",
            "color=black:size=640x360:rate=30,drawbox=x=100:y=80:w=300:h=200:color=red:t=fill:"
            "enable='between(t,16,21)'[out0];sine=frequency=440:sample_rate=48000[out1]"])
        # Synthetic pure black has no capture-card standby fingerprint.
        # Exercise the optional fallback here; production defaults reject it.
        recorder._wake_detector = SwitchWakeDetector(sleep_seconds=15)
        recorder.start()
        try:
            deadline = time.monotonic() + 20
            while recorder._media_time < 40:
                state = recorder.snapshot()
                assert state.phase != "error", state.error
                assert time.monotonic() < deadline, state
                time.sleep(0.05)
            assert recorder.snapshot().wake_count == 1, recorder.snapshot()
            assert recorder.snapshot().sleep_count == 2, recorder.snapshot()
            assert recorder.snapshot().switch_asleep is True, recorder.snapshot()
            print({"wake_events": recorder.snapshot().wake_count, "sleep_events": recorder.snapshot().sleep_count,
                   "video_seconds": recorder._media_time})
        finally:
            recorder.stop()


if __name__ == "__main__":
    main()
