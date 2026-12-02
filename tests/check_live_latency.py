"""Synthetic real-time latency regression: live frames must precede replay segments."""
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import ReplayRecorder


def main():
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
        recorder = ReplayRecorder(Path(directory), fps=50, input_args=[
            "-re", "-f", "lavfi", "-i",
            "testsrc2=size=320x180:rate=50[out0];sine=frequency=440:sample_rate=48000[out1]"])
        began = time.monotonic()
        recorder.start()
        live = recorder.live
        subscription = live.subscribe()
        first = None
        first_pts = 0.0
        delays = []
        try:
            while time.monotonic() - began < 5:
                frame, version, received_at, audio, error = subscription.poll()
                assert not error, error
                assert recorder.snapshot().phase != "error", recorder.snapshot().error
                if frame is not None:
                    if first is None:
                        first = time.monotonic() - began
                        first_pts = float(frame.time)
                        assert not recorder.preview_segments(), "Live path waited for completed replay files"
                    delays.append(time.monotonic() - began - first - (float(frame.time) - first_pts))
                time.sleep(0.005)
            assert first is not None
            assert max(delays[-100:]) < 0.8, delays[-100:]
            print({"first_live_frame_seconds": round(first, 3),
                   "max_additional_backlog_seconds": round(max(0, max(delays[-100:])), 3),
                   "received_before_first_replay_segment": True}, flush=True)
        finally:
            live.unsubscribe(subscription)
            recorder.stop()


if __name__ == "__main__":
    main()
