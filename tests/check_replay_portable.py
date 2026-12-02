"""Capture and decode a real 45-second clip using the app's bundled FFmpeg."""
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import ReplayRecorder, find_ffmpeg, CREATE_NO_WINDOW


def main():
    recorder = ReplayRecorder(Path(__file__).resolve().parents[1])
    recorder.start()
    try:
        deadline = time.monotonic() + 70
        while recorder.snapshot().seconds < 45:
            state = recorder.snapshot()
            if state.phase == "error":
                raise RuntimeError(state.error)
            if time.monotonic() >= deadline:
                raise TimeoutError(str(state))
            time.sleep(1)
        clip = recorder.save().result(timeout=60)
        result = subprocess.run(
            [find_ffmpeg(), "-v", "error", "-i", str(clip), "-f", "null", "-"],
            capture_output=True, timeout=60, creationflags=CREATE_NO_WINDOW)
        assert result.returncode == 0, result.stderr
        print("45-second hardware replay decoded successfully:", clip, flush=True)
        print("Wake detector:", recorder.snapshot(), flush=True)
    finally:
        recorder.stop()


if __name__ == "__main__":
    main()
