"""Opt-in desktop integration check. Reads media metadata; never changes playback."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import VolumeApp, SETTINGS_PATH


settings_temp = tempfile.TemporaryDirectory(prefix="media-gui-", dir=Path(__file__).resolve().parent)
settings_path = Path(settings_temp.name) / "settings.json"
if SETTINGS_PATH.exists():
    settings_path.write_bytes(SETTINGS_PATH.read_bytes())
app = VolumeApp(settings_path, replay_enabled=False, audio_autostart=False)
app.update()
try:
    app.refresh_music()
    deadline = time.monotonic() + 10
    while app.media_pending is not None and time.monotonic() < deadline:
        app.update()
        time.sleep(0.01)
    assert app.media_pending is None, "Media query timed out"
    assert app.music_refresh.cget("state") != "disabled"
    assert app.winfo_height() < app.winfo_screenheight()
    assert app.music_player.winfo_rooty() + app.music_player.winfo_height() < app.winfo_rooty() + app.winfo_height()
    if app.media_items:
        app.music_selector.current(0)
        app._music_selected()
        item = app.media_items[0]
        assert (app.music_player.toggle.cget("state") != "disabled") == (item.can_pause if item.status == 4 else item.can_play)
        assert app.music_player.visualizer.enabled == (item.status == 4)
    initial_volume = app.volume.get()
    app.plus_button.invoke()
    assert app.engine.volume == min(200, initial_volume + 10)
    app.scale.set(73)
    app.update()
    assert app.engine.volume == 73
    background_control_samples = 0
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        app.update()
        assert app.music_refresh.instate(["!disabled"]), "Background refresh dimmed the refresh button"
        item = app._selected_music()
        can_toggle = bool(item and (item.can_pause if item.status == 4 else item.can_play))
        assert (app.music_player.toggle.cget("state") != "disabled") == can_toggle, "Background refresh dimmed playback"
        background_control_samples += 1
        time.sleep(0.01)
    print({"sessions": len(app.media_items), "source_apps": [item.source for item in app.media_items],
           "window": (app.winfo_width(), app.winfo_height()), "gif_frame": app.crab_animation._frame_index,
           "volume_controls": "OK", "media_buttons": "OK", "playback_changed": False,
           "background_control_samples": background_control_samples,
           "artwork_bytes": [len(item.artwork or b'') for item in app.media_items],
           "spectrum_ready": app.spectrum.ready, "spectrum_callbacks": app.spectrum.callback_count,
           "spectrum_peak": float(app.spectrum.snapshot().max()), "spectrum_error": app.spectrum.error}, flush=True)
    assert app.spectrum.ready and not app.spectrum.error
    if "--preview" in sys.argv:
        from PIL import ImageGrab
        app.attributes("-topmost", True)
        app.lift()
        app.update()
        time.sleep(0.15)
        app.update()
        panel = app.music_player
        bounds = (panel.winfo_rootx(), panel.winfo_rooty(),
                  panel.winfo_rootx() + panel.winfo_width(), panel.winfo_rooty() + panel.winfo_height())
        ImageGrab.grab(bbox=bounds).save(Path(__file__).resolve().parents[1] / "music-player-preview.png")
finally:
    app.close()
    for _ in range(200):
        try:
            app.update()
            if not app.winfo_exists():
                break
        except Exception:
            break
        time.sleep(0.01)
    settings_temp.cleanup()
