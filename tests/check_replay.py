"""Opt-in real FFmpeg integration check using generated video and audio."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay import ReplayRecorder, CREATE_NO_WINDOW


def probe(path):
    result = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_streams", "-show_format",
                             "-of", "json", str(path)], capture_output=True, text=True, timeout=15,
                            creationflags=CREATE_NO_WINDOW, check=True)
    return json.loads(result.stdout)


def main():
    with tempfile.TemporaryDirectory(prefix="replay-test-", dir=Path(__file__).resolve().parent) as folder:
        root = Path(folder)
        recorder = ReplayRecorder(root, root / "clips", fps=30, input_args=[
            "-re", "-f", "lavfi", "-i",
            "testsrc2=size=640x360:rate=30[out0];sine=frequency=440:sample_rate=48000[out1]"])
        with patch("replay.REPLAY_SECONDS", 6.0):
            recorder.start()
            try:
                deadline = time.monotonic() + 20
                while recorder._media_time < 8.4:
                    state = recorder.snapshot()
                    assert state.phase != "error", state.error
                    assert time.monotonic() < deadline, state
                    time.sleep(0.05)
                endpoint = recorder._media_time
                clip = recorder.save().result(timeout=25)
                metadata = probe(clip)
                video = next(stream for stream in metadata["streams"] if stream["codec_type"] == "video")
                audio = next(stream for stream in metadata["streams"] if stream["codec_type"] == "audio")
                assert abs(float(metadata["format"]["duration"]) - 6) < 0.15, metadata
                assert abs(float(video["duration"]) - float(audio["duration"])) < 0.12, metadata
                assert (video["width"], video["height"]) == (640, 360)
                assert recorder._media_time > endpoint, "Recording stalled during export"
                check = subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-i", str(clip),
                                        "-f", "null", "-"], capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW)
                assert check.returncode == 0 and not check.stderr, check.stderr
                print(json.dumps({"duration": metadata["format"]["duration"],
                                  "video_duration": video["duration"], "audio_duration": audio["duration"],
                                  "frozen_end": endpoint, "capture_continued_to": recorder._media_time,
                                  "fully_decoded": True}), flush=True)
            finally:
                recorder.stop()
            assert not list((root / ".replay_buffer").glob("session-*")), "Buffer not cleaned on exit"


if __name__ == "__main__":
    main()
