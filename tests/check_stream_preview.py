"""Opt-in capture hardware check; preview audio is measured then silenced locally."""
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import VolumeApp
from stream_preview import AudioBuffer


def main():
    peaks = []
    original = AudioBuffer.callback

    def silent_callback(self, output, frames, timing, status):
        original(self, output, frames, timing, status)
        peaks.append(float(np.max(np.abs(output))))
        output.fill(0)

    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
        with patch.object(AudioBuffer, "callback", silent_callback):
            app = VolumeApp(Path(directory) / "settings.json", audio_autostart=False)
            app.gather_on_wake.set(False)
            app.hdmi_on_wake.set(False)
            app.replay.output_directory = Path(directory) / "clips"
            playback = None
            try:
                app.stream_button.invoke()
                window = app.stream_preview
                assert window is not None
                playback = window.playback
                deadline = time.monotonic() + 25
                while playback.frames < 250:
                    app.update()
                    assert not playback.error, playback.error
                    assert time.monotonic() < deadline, app.replay.snapshot()
                    time.sleep(0.01)
                assert window._photo is not None, "Video never rendered"
                assert app.engine.muted
                app.stream_button.invoke()
                assert app.stream_preview is window, "Duplicate preview"
                # Find the native top-level wrapper, not Tk's inner child HWND.
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
                user32.FindWindowW.restype = wintypes.HWND
                user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
                user32.GetWindow.restype = wintypes.HWND
                user32.IsWindowVisible.argtypes = [wintypes.HWND]
                hwnd = user32.FindWindowW(None, "Switch 配信画面")
                assert hwnd and user32.IsWindowVisible(hwnd), "Shareable window missing"
                assert not user32.GetWindow(hwnd, 4), "Owned window may be excluded from sharing"
                display_fps = window._render_fps
                future = app.replay.save()
                while not future.done():
                    app.update()
                    assert time.monotonic() < deadline + 30
                    time.sleep(0.01)
                assert future.result().is_file(), "Replay failed during preview"
                window.close()
                while app.stream_preview is not None:
                    app.update()
                    assert time.monotonic() < deadline + 35
                    time.sleep(0.01)
                assert not app.engine.muted
                assert not playback.thread.is_alive()
                export_display_fps = window._render_fps
                app.stream_button.invoke()
                reopened = app.stream_preview
                while reopened.playback.frames < 10:
                    app.update()
                    assert not reopened.playback.error, reopened.playback.error
                    assert time.monotonic() < deadline + 35
                    time.sleep(0.01)
                reopened.close()
                while app.stream_preview is not None:
                    app.update()
                    time.sleep(0.01)
                print({"rendered_frames": playback.frames, "audio_callbacks": len(peaks),
                       "audio_peak": max(peaks, default=0), "visible_unowned_window": True,
                       "source": [playback.source_width, playback.source_height, playback.source_fps],
                       "display_fps": round(display_fps, 1),
                       "export_display_fps": round(export_display_fps, 1),
                       "frame_conversion_ms": round(playback.delivery_delay_ms, 1),
                       "reopen_live": True, "concurrent_replay_save": True, "monitor_restored": True}, flush=True)
            finally:
                app.close()
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    try:
                        app.update()
                        if not app.winfo_exists():
                            break
                    except Exception:
                        break
                    time.sleep(0.01)
                if playback:
                    assert not playback.thread.is_alive()


if __name__ == "__main__":
    main()
