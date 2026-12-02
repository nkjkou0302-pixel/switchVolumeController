"""Opt-in USB2 capture check: crab click, full 45 seconds, sound, bounded buffer."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import VolumeApp, SETTINGS_PATH, APP_DIR
from replay import CLIP_DIRECTORY, CREATE_NO_WINDOW
from check_replay import probe


def main():
    CLIP_DIRECTORY.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="replay-gui-", dir=APP_DIR / "tests") as folder:
        with tempfile.TemporaryDirectory(prefix=".replay-check-", dir=CLIP_DIRECTORY) as destination:
            assert Path(destination).resolve().parent == CLIP_DIRECTORY.resolve()
            settings = Path(folder) / "settings.json"
            if SETTINGS_PATH.exists():
                settings.write_bytes(SETTINGS_PATH.read_bytes())
            app = VolumeApp(settings, audio_autostart=False)
            app.gather_on_wake.set(False)  # Hardware tests must not rearrange the user's desktop.
            app.hdmi_on_wake.set(False)
            app.replay.output_directory = Path(destination)
            errors = []

            def pump_until(predicate, timeout):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    app.update()
                    assert not errors, errors
                    state = app.replay.snapshot()
                    assert state.phase != "error", state.error
                    if predicate():
                        return
                    time.sleep(0.01)
                raise TimeoutError(f"{app.replay.snapshot()} / {app.status.get()}")

            try:
                with patch("controller.messagebox.showerror", side_effect=lambda *args, **kwargs: errors.append(args)):
                    app.engine.muted = True
                    app.play_button.invoke()
                    pump_until(lambda: app.pending is None and app.playing, 15)
                    for target in (10, 20, 30, 40, 50, 60):
                        pump_until(lambda: app.replay._media_time >= target, 20)
                        print(json.dumps({"buffered": app.replay.snapshot().seconds,
                                          "captured": app.replay._media_time,
                                          "audio_monitor_callbacks": app.engine.callback_count}), flush=True)
                    buffer_folder = app.replay._folder
                    buffer_files = list(buffer_folder.glob("segment-*.ts"))
                    assert len(buffer_files) <= 57, len(buffer_files)
                    app.crab_animation.event_generate("<Button-1>", x=30, y=30)
                    assert app.replay_pending is not None, "Crab click did not start saving"
                    app.crab_animation.event_generate("<Button-1>", x=30, y=30)
                    endpoint = app.replay._save_range[1]
                    callbacks = app.engine.callback_count
                    pump_until(lambda: app.replay_pending is None, 50)
                    clip = app.replay.snapshot().last_saved
                    assert clip and clip.is_file(), app.replay_status.get()
                    assert len(list(Path(destination).glob("*.mp4"))) == 1
                    assert app.engine.callback_count > callbacks and app.engine.running
                    metadata = probe(clip)
                    video = next(stream for stream in metadata["streams"] if stream["codec_type"] == "video")
                    audio = next(stream for stream in metadata["streams"] if stream["codec_type"] == "audio")
                    assert abs(float(metadata["format"]["duration"]) - 45) < 0.15, metadata
                    assert abs(float(video["duration"]) - float(audio["duration"])) < 0.12, metadata
                    assert (video["width"], video["height"]) == (1920, 1080)
                    assert video["r_frame_rate"] == "50/1", video
                    result = subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-i", str(clip), "-f", "null", "-"],
                                             capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
                    assert result.returncode == 0 and not result.stderr, result.stderr
                    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-ss", "20", "-i", str(clip),
                                    "-frames:v", "1", str(APP_DIR / "replay-hardware-preview.png")],
                                   check=True, capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW)
                    print(json.dumps({"duration": metadata["format"]["duration"],
                                      "video_duration": video["duration"], "audio_duration": audio["duration"],
                                      "size": metadata["format"]["size"], "fps": video["r_frame_rate"],
                                      "resolution": [video["width"], video["height"]],
                                      "frozen_endpoint": endpoint, "buffer_files": len(buffer_files),
                                      "saved_on_requested_drive": True, "crab_click": "OK", "fully_decoded": True}), flush=True)
            finally:
                app.close()
                deadline = time.monotonic() + 25
                closed = False
                while time.monotonic() < deadline:
                    try:
                        app.update()
                        if not app.winfo_exists():
                            closed = True
                            break
                    except tk.TclError:
                        closed = True
                        break
                    time.sleep(0.01)
                assert closed, "App did not close cleanly"
                assert app.replay._capture is None or app.replay._capture.poll() is not None
                assert app.replay._folder is None, "Replay cache not removed"
                print("Replay GUI closed cleanly; temporary verification clip removed.", flush=True)


if __name__ == "__main__":
    main()
