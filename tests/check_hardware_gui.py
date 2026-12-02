"""Opt-in end-to-end check of the actual GUI start/stop path, with muted output."""
import json
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import VolumeApp, SETTINGS_PATH


def main():
    errors = []
    results = []
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as folder:
        settings = Path(folder) / "settings.json"
        if SETTINGS_PATH.exists():
            settings.write_bytes(SETTINGS_PATH.read_bytes())
        app = VolumeApp(settings, replay_enabled=False)
        app.withdraw()

        def pump_until(predicate, timeout=8):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                app.update()
                if errors:
                    raise AssertionError(errors)
                if predicate():
                    return
                time.sleep(0.01)
            raise TimeoutError(app.status.get())

        try:
            assert "USB2 Digital Audio" in app.input_selector.get(), "Expected capture device missing"
            assert app.volume.get() == app._restored_volume()
            app.engine.muted = True  # Keep hardware checks silent without a UI mute button.
            assert app.engine.muted
            with patch("controller.messagebox.showerror", side_effect=lambda *a, **kw: errors.append(a)):
                for cycle in range(2):
                    if cycle:
                        app.play_button.invoke()  # The first cycle starts automatically.
                    pump_until(lambda: app.pending is None and app.playing)
                    pump_until(lambda: app.engine.callback_count >= 200)
                    results.append({"cycle": cycle + 1, "running": app.engine.running,
                                    "callbacks": app.engine.callback_count,
                                    "input_peak": app.engine.input_peak,
                                    "latency_ms": app.engine.latency_ms,
                                    "muted": app.engine.muted})
                    for volume in (0, 200, 100):
                        app._set_volume(volume)
                        assert app.engine.volume == volume
                    app.play_button.invoke()
                    pump_until(lambda: app.pending is None and not app.playing)
                    assert app.engine._com is None
                # Also exercise closing the window while audio is running.
                app.play_button.invoke()
                pump_until(lambda: app.pending is None and app.playing)
        finally:
            app.close()
            closed = False
            deadline = time.monotonic() + 8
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
            assert closed, "GUI did not close"
            assert not app.engine.running
            assert app.engine._com is None
        print(json.dumps({"gui_hardware_checks": results, "closed_cleanly": True}, ensure_ascii=True))


if __name__ == "__main__":
    main()
