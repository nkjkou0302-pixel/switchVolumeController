import io
import sys
import tempfile
import time
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audio_engine import Device
from controller import VolumeApp, request_media
from media_control import MediaItem
from selection_widgets import Choice
from replay import ReplayState
from window_layout import MoveResult
from monitor_inputs import InputSwitchResult, switch_secondary_to_hdmi1


DEVICES = [Device(1, "USB2 Digital Audio", "Windows WASAPI", 2, 0, 48000),
           Device(2, "Headphones", "Windows WASAPI", 0, 2, 48000)]


class UiTests(TestCase):
    def test_stream_button_opens_once_and_restores_monitor_on_close(self):
        app = self.app
        app.engine.muted = False
        with patch("controller.StreamPreview") as preview, patch.object(app.replay, "start"):
            window = preview.return_value
            window.closed = False
            app.stream_button.invoke()
            self.assertTrue(app.engine.muted)
            app.stream_button.invoke()
            self.assertEqual(preview.call_count, 1)
            window.lift.assert_called_once()
            preview.call_args.args[3]()
            self.assertFalse(app.engine.muted)
            self.assertIsNone(app.stream_preview)

    def test_record_button_toggles_red_border_and_saves(self):
        app = self.app
        app.replay.record_directory = Path(self.temp.name) / "long"
        app.replay._phase = "buffering"
        app.replay._media_time = 5
        app.replay._progress_at = time.monotonic()
        app.toggle_recording()
        self.assertTrue(app.replay.recording)
        self.assertEqual(app.record_animation.cget("highlightbackground"), "#E60026")
        future = Future()
        app.replay._media_time = 7
        with patch.object(app.replay._exporter, "submit", return_value=future):
            app.toggle_recording()
        self.assertFalse(app.replay.recording)
        self.assertNotEqual(app.record_animation.cget("highlightbackground"), "#E60026")
        future.set_result(Path(self.temp.name) / "long" / "clip.mp4")
        app.replay._record_range = None
        app._poll_recording()
        self.assertIn("保存しました", app.record_status.get())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self._open_app()

    def _open_app(self, *, audio_autostart=False):
        with patch("controller.list_devices", return_value=(DEVICES, 2)), patch("controller.LoopbackSpectrum.start"):
            self.app = VolumeApp(Path(self.temp.name) / "settings.json", replay_enabled=False,
                                 audio_autostart=audio_autostart)
        self.app.withdraw()
        self.app.media_next_refresh = float("inf")

    def tearDown(self):
        self._close_app()
        self.temp.cleanup()

    def _close_app(self):
        try:
            self.app.close()
            deadline = time.monotonic() + 3
            while self.app.winfo_exists() and time.monotonic() < deadline:
                self.app.update()
                time.sleep(0.01)
        except Exception:
            pass  # Tk is already destroyed after a successful close.

    def test_launch_starts_audio_once_with_saved_volume_and_manual_stop_stays_stopped(self):
        self.app._set_volume(73)
        self._close_app()
        self._open_app(audio_autostart=True)
        app = self.app
        volumes = []
        def start(*args):
            volumes.append(app.engine.volume)
            app.engine._stream = Mock(active=True)
        with patch.object(app.engine, "start", side_effect=start) as start_audio:
            deadline = time.monotonic() + 2
            while not app.playing and time.monotonic() < deadline:
                app.update()
                time.sleep(0.01)
            self.assertTrue(app.playing)
            self.assertIn("停止する", app.play_button.cget("text"))
            start_audio.assert_called_once_with(DEVICES[0], DEVICES[1], False)
            self.assertEqual(volumes, [73])
            app.play_button.invoke()
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline:
                app.update()
                time.sleep(0.01)
            self.assertFalse(app.playing)
            self.assertIsNone(app._audio_start_job)
            self.assertEqual(start_audio.call_count, 1)

    def test_closing_before_first_idle_cancels_autostart(self):
        self._close_app()
        self._open_app(audio_autostart=True)
        with patch.object(self.app.engine, "start") as start_audio:
            self._close_app()
            start_audio.assert_not_called()

    def test_missing_capture_selection_does_not_start_another_input_on_launch(self):
        self._close_app()
        self._open_app(audio_autostart=True)
        self.app.input_selector.set_choices([])
        with patch.object(self.app.engine, "start") as start_audio:
            self.app.update()
            start_audio.assert_not_called()
            self.assertIn("選んでください", self.app.status.get())

    def test_default_bounds_and_buttons(self):
        app = self.app
        self.assertEqual(app.volume.get(), 100)
        self.assertEqual(app.engine.volume, 100)
        app.plus_button.invoke()
        self.assertEqual(app.volume.get(), 110)
        app.minus_button.invoke()
        self.assertEqual(app.volume.get(), 100)
        app._set_volume(-1)
        self.assertEqual(app.engine.volume, 0)
        app._set_volume(201)
        self.assertEqual(app.engine.volume, 200)

    def test_device_choices_and_volume_are_saved(self):
        app = self.app
        app._set_volume(170)
        app._save_settings()
        saved = app._read_settings()
        self.assertEqual(saved["input_name"], "USB2 Digital Audio")
        self.assertEqual(saved["volume"], 170)

    def test_restart_restores_base_volume_even_when_music_was_playing(self):
        self.app._set_volume(73)
        self._select_music()
        self.assertAlmostEqual(self.app.engine.effective_volume, 14.6)
        # Close before the delayed save runs, as when immediately exiting after a change.
        self._close_app()
        self._open_app()
        self.assertEqual(self.app.volume.get(), 73)
        self.assertEqual(self.app.scale.get(), 73)
        self.assertEqual(self.app.engine.volume, 73)
        self.assertEqual(self.app.value_label.cget("text"), "73")

    def test_volume_changes_save_automatically_without_starting_audio(self):
        self.app.plus_button.invoke()
        first_job = self.app._settings_save_job
        self.app.plus_button.invoke()
        self.assertNotEqual(self.app._settings_save_job, first_job)
        deadline = time.monotonic() + 2
        while self.app._read_settings().get("volume") != 120 and time.monotonic() < deadline:
            self.app.update()
            time.sleep(0.01)
        self.assertEqual(self.app._read_settings()["volume"], 120)
        self.assertFalse(self.app.engine.running)

    def test_volume_saves_without_connected_devices_and_keeps_previous_choices(self):
        self.app._save_settings()
        self.app.input_selector.set_choices([])
        self.app.output_selector.set_choices([])
        self.app._set_volume(64)
        self.app._save_settings()
        saved = self.app._read_settings()
        self.assertEqual(saved["volume"], 64)
        self.assertEqual(saved["input_name"], "USB2 Digital Audio")

    def test_saved_volume_defaults_and_bounds(self):
        for value, expected in ((None, 100), ("invalid", 100), (True, 100),
                                (float("inf"), 100), (float("nan"), 100),
                                (-10, 0), (0, 0), (200, 200), (250, 200), ("73", 73)):
            with self.subTest(value=value):
                settings = SimpleNamespace(_settings={"volume": value})
                self.assertEqual(VolumeApp._restored_volume(settings), expected)

    def _select_music(self):
        item = MediaItem("Brave", "Song", "Artist", 4, True, True, True, True)
        self.app.media_items = [item]
        self.app.music_selector.set_choices([
            Choice(item.title, f"{item.artist} · {item.source}", item.label, summary=item.source)
        ])
        self.app.music_selector.current(0)
        self.app._music_selected()
        return item

    def test_background_refresh_preserves_enabled_and_hover_states(self):
        app = self.app
        item = self._select_music()
        app.music_player.toggle.configure(state="active")
        app.music_refresh.state(["active"])
        for _ in range(3):
            read = Future()
            with patch.object(app.media_executor, "submit", return_value=read) as submit:
                app.media_next_refresh = 0
                app._poll_music()
                app.music_refresh.invoke()  # An in-flight read already covers this request.
                submit.assert_called_once_with(request_media)
                self.assertEqual(app.music_player.toggle.cget("state"), "active")
                self.assertTrue(app.music_refresh.instate(["active", "!disabled"]))
                read.set_result([item])
                app._poll_music()
                self.assertEqual(app.music_player.toggle.cget("state"), "active")
                self.assertTrue(app.music_refresh.instate(["active", "!disabled"]))

    def test_click_during_refresh_keeps_the_clicked_song_and_is_not_lost(self):
        app = self.app
        item = self._select_music()
        read, action = Future(), Future()
        with patch.object(app.media_executor, "submit", side_effect=[read, action]) as submit:
            app.refresh_music()
            app.music_player.toggle.invoke()
            app.music_player.toggle.invoke()  # Prevent a duplicate command while sending.
            self.assertEqual(submit.call_count, 2)
            submit.assert_called_with(request_media, "pause", item.key)
            self.assertEqual(app.music_player.toggle.cget("state"), "disabled")
            read.set_result([replace(item, title="Different tab")])
            app._poll_music()
            self.assertEqual(app.music_player.title.get_text(), item.title)
            action.set_result(True)
            app._poll_music()
            self.assertNotEqual(app.music_player.toggle.cget("state"), "disabled")
            self.assertFalse(app.music_refresh.instate(["disabled"]))

    def test_refresh_still_updates_playback_and_removed_sessions(self):
        app = self.app
        item = self._select_music()
        for result in ([replace(item, status=5)], []):
            read = Future()
            with patch.object(app.media_executor, "submit", return_value=read):
                app.refresh_music()
                read.set_result(result)
                app._poll_music()
            self.assertEqual(app.music_player.toggle.cget("text"), "▶")
            self.assertFalse(app.music_player.visualizer.enabled)
            self.assertEqual(app.music_player.toggle.cget("state") == "disabled", not result)

    def test_music_playback_ducks_switch_and_pause_stop_or_closed_tab_restores_it(self):
        app = self.app
        item = self._select_music()
        self.assertEqual(app.engine.effective_volume, 20)
        self.assertEqual(app.volume.get(), 100)
        self.assertIn("20%", app.volume_heading.cget("text"))
        app.plus_button.invoke()
        self.assertEqual(app.volume.get(), 110)
        self.assertEqual(app.engine.effective_volume, 22)
        for status in (5, 4, 3, 4, None):
            read = Future()
            with patch.object(app.media_executor, "submit", return_value=read):
                app.refresh_music()
                read.set_result([replace(item, status=status)] if status is not None else [])
                app._poll_music()
            self.assertEqual(app.engine.music_playing, status == 4)
            self.assertEqual(app.engine.effective_volume, 22 if status == 4 else 110)
            self.assertEqual(app.volume.get(), 110)
        self.assertEqual(app.volume_heading.cget("text"), "出力音量")

    def test_ducking_follows_selected_music_not_other_browser_tabs(self):
        app = self.app
        item = self._select_music()
        paused = replace(item, source="Chrome", title="Paused song", status=5)
        app.media_items = [item, paused]
        app.music_selector.set_choices([
            Choice(entry.title, entry.artist, entry.label, summary=entry.source)
            for entry in app.media_items
        ])
        app.music_selector.current(1)
        app._music_selected()
        self.assertFalse(app.engine.music_playing)
        self.assertEqual(app.engine.effective_volume, 100)
        app.music_selector.current(0)
        app._music_selected()
        self.assertEqual(app.engine.effective_volume, 20)

    def test_ducking_checkbox_applies_immediately_and_survives_media_refresh(self):
        app = self.app
        item = self._select_music()
        app._set_volume(70)
        self.assertTrue(app.music_ducking.get())
        self.assertEqual(app.engine.effective_volume, 14)
        app.music_ducking_check.invoke()
        self.assertEqual(app.engine.effective_volume, 70)
        self.assertEqual(app.volume_heading.cget("text"), "出力音量")
        for status in (5, 4):
            read = Future()
            with patch.object(app.media_executor, "submit", return_value=read):
                app.refresh_music()
                read.set_result([replace(item, status=status)])
                app._poll_music()
            self.assertEqual(app.engine.effective_volume, 70)
        self.assertTrue(app.music_player.visualizer.enabled)
        app.music_ducking_check.invoke()
        self.assertEqual(app.engine.effective_volume, 14)
        self.assertEqual(app.volume.get(), 70)
        self.assertIn("20%", app.volume_heading.cget("text"))

    def test_disabled_ducking_saves_and_restores_after_restart(self):
        self.app.music_ducking_check.invoke()
        deadline = time.monotonic() + 2
        while self.app._read_settings().get("music_ducking") is not False and time.monotonic() < deadline:
            self.app.update()
            time.sleep(0.01)
        self.assertIs(self.app._read_settings()["music_ducking"], False)
        self._close_app()
        self._open_app()
        self.assertFalse(self.app.music_ducking.get())
        self._select_music()
        self.assertEqual(self.app.engine.effective_volume, 100)
        self.app.music_ducking_check.invoke()
        self._close_app()
        self._open_app()
        self.assertTrue(self.app.music_ducking.get())
        self._select_music()
        self.assertEqual(self.app.engine.effective_volume, 20)

    def test_next_song_cover_updates_after_metadata_without_recreating_unchanged_images(self):
        app = self.app
        current = self._select_music()
        images = []
        for color in ("red", "blue"):
            with io.BytesIO() as data:
                Image.new("RGB", (32, 32), color).save(data, format="PNG")
                images.append(data.getvalue())
        cover_photo = None
        for index, artwork in enumerate((images[0], images[1], images[1])):
            item = replace(current, title="Next song", artwork=artwork)
            read = Future()
            with patch.object(app.media_executor, "submit", return_value=read):
                app.refresh_music()
                read.set_result([item])
                app._poll_music()
            self.assertEqual(app.music_player.title.get_text(), "Next song")
            self.assertEqual(app.music_player._art_data, artwork)
            self.assertIsNotNone(app.music_player._art_photo)
            if index == 1:
                cover_photo = app.music_player._art_photo
            elif index == 2:
                self.assertIs(app.music_player._art_photo, cover_photo)

    def test_failed_action_restores_buttons_and_reports_error(self):
        app = self.app
        self._select_music()
        action = Future()
        with patch.object(app.media_executor, "submit", return_value=action):
            app.music_player.toggle.invoke()
            action.set_exception(RuntimeError("Media session disappeared"))
            app._poll_music()
        self.assertEqual(app.music_status.get(), "Media session disappeared")
        self.assertNotEqual(app.music_player.toggle.cget("state"), "disabled")
        self.assertFalse(app.music_refresh.instate(["disabled"]))

    def test_crab_click_saves_once_and_reports_completion(self):
        app = self.app
        saved = Future()
        state = ReplayState("ready", 45, False, "", None)
        with patch.object(app.replay, "snapshot", return_value=state), patch.object(app.replay, "save", return_value=saved) as save:
            app.deiconify()
            app.update()
            size = (app.winfo_width(), app.winfo_height())
            app.crab_animation.event_generate("<Button-1>", x=30, y=30)
            app.crab_animation.event_generate("<Button-1>", x=30, y=30)
            save.assert_called_once_with()
            self.assertIn("保存中", app.replay_status.get())
            app.update_idletasks()
            self.assertTrue(app.replay_bubble.winfo_ismapped())
            self.assertEqual(app.replay_bubble.itemcget(app.replay_bubble._message, "text"), "保存中…")
            self.assertIsNone(app.replay_bubble._hide_job)
            saved.set_result(Path("clip.mp4"))
            app._poll_replay()
            app.update_idletasks()
            self.assertIn("保存しました", app.replay_status.get())
            self.assertTrue(app.replay_bubble.winfo_ismapped())
            self.assertEqual(app.replay_bubble.itemcget(app.replay_bubble._message, "text"), "保存したよ！")
            self.assertEqual((app.winfo_width(), app.winfo_height()), size)

    def test_replay_bubble_lasts_ten_seconds_and_renews_its_timer(self):
        bubble = self.app.replay_bubble
        with patch.object(bubble, "after", wraps=bubble.after) as schedule:
            bubble.show_saved()
            first_job = bubble._hide_job
            bubble.show_saved()
            schedule.assert_called_with(10_000, bubble.hide)
            self.assertNotEqual(bubble._hide_job, first_job)
            self.assertNotIn(first_job, self.app.tk.call("after", "info"))
            # Run the callback that Tk schedules for the end of the ten seconds.
            schedule.call_args.args[1]()
        self.assertEqual(bubble.winfo_manager(), "")
        self.assertIsNone(bubble._hide_job)

    def test_replay_save_failure_is_visible_and_can_be_retried(self):
        app = self.app
        saved = Future()
        saved.set_exception(OSError("Drive unavailable"))
        app.replay_bubble.show_saving()
        app.replay_pending = saved
        with patch("controller.messagebox.showerror") as show_error, patch("controller.logging.exception"):
            app._poll_replay()
        show_error.assert_called_once()
        self.assertIsNone(app.replay_pending)
        self.assertIn("保存できません", app.replay_status.get())
        self.assertEqual(app.replay_bubble.winfo_manager(), "")

    def test_close_while_starting_finishes(self):
        app = self.app
        app.operation = "start"
        app.pending = app.executor.submit(time.sleep, 0.15)
        app.close()
        deadline = time.monotonic() + 3
        destroyed = False
        while time.monotonic() < deadline:
            try:
                app.update()
                if not app.winfo_exists():
                    destroyed = True
                    break
            except Exception:
                destroyed = True
                break
            time.sleep(0.01)
        self.assertTrue(destroyed, "Window did not finish closing after a pending start")

    def test_switch_wake_gathers_once_and_disabled_events_are_not_replayed(self):
        app = self.app
        state = ReplayState("ready", 45, False, "", None, 1)
        with patch.object(app.replay, "snapshot", return_value=state) as snapshot, \
                patch.object(app.window_layout, "gather", return_value=MoveResult(3)) as gather:
            app._poll_switch_wake()
            app._poll_switch_wake()
            gather.assert_called_once_with()
            self.assertIn("3個", app._window_notice)
            app.gather_check.invoke()
            snapshot.return_value = replace(state, wake_count=2)
            app._poll_switch_wake()
            app.gather_check.invoke()
            app._poll_switch_wake()
            self.assertEqual(gather.call_count, 1)
            snapshot.return_value = replace(state, wake_count=3)
            app._poll_switch_wake()
            self.assertEqual(gather.call_count, 2)

    def test_switch_wake_preference_is_restored_and_closing_never_moves_windows(self):
        self.app.gather_check.invoke()
        self._close_app()
        self._open_app()
        self.assertFalse(self.app.gather_on_wake.get())
        self.app.closing = True
        with patch.object(self.app.window_layout, "gather") as gather:
            self.app._poll_switch_wake()
            gather.assert_not_called()
        self.app.closing = False

    def test_sleep_restores_once_per_cycle_even_if_gathering_was_turned_off(self):
        app = self.app
        state = ReplayState("ready", 45, False, "", None)
        def restore_layout():
            app.window_layout._saved = None
            return MoveResult(3)
        with patch.object(app.replay, "snapshot", return_value=state) as snapshot, \
                patch.object(app.window_layout, "gather", return_value=MoveResult(2)) as gather, \
                patch.object(app.window_layout, "restore", side_effect=restore_layout) as restore:
            for cycle in range(1, 4):
                app.gather_on_wake.set(True)
                snapshot.return_value = replace(state, wake_count=cycle, sleep_count=cycle - 1, switch_asleep=False)
                app._poll_switch_wake()
                app.window_layout._saved = [object()]
                app.gather_on_wake.set(False)
                snapshot.return_value = replace(state, wake_count=cycle, sleep_count=cycle, switch_asleep=True)
                app._poll_switch_wake()
                app._poll_switch_wake()
                self.assertEqual(restore.call_count, cycle)
                self.assertIn("3個を元の位置", app._window_notice)
            self.assertEqual(gather.call_count, 3)

    def test_sleep_without_snapshot_and_late_hdmi_reply_do_not_move_windows(self):
        app = self.app
        pending = Future()
        pending.set_running_or_notify_cancel()
        app.monitor_pending = pending
        with patch.object(app.replay, "snapshot", return_value=ReplayState(
                "ready", 45, False, "", None, sleep_count=1, switch_asleep=True)), \
                patch.object(app.window_layout, "restore") as restore:
            app._window_notice = "元の位置へ戻しました"
            app._poll_switch_wake()
            self.assertIsNone(app.monitor_pending)
            restore.assert_not_called()
            pending.set_result(InputSwitchResult("switched"))
            app._poll_switch_wake()
            self.assertEqual(app._window_notice, "元の位置へ戻しました")

    def test_recovered_sleep_event_keeps_windows_and_original_snapshot(self):
        app = self.app
        app.window_layout._saved = [object()]
        order = []
        with patch.object(app.replay, "snapshot", return_value=ReplayState(
                "ready", 45, False, "", None, wake_count=2, sleep_count=1, switch_asleep=False)), \
                patch.object(app.window_layout, "restore", side_effect=lambda: order.append("restore") or MoveResult(2)), \
                patch.object(app.window_layout, "gather", side_effect=lambda: order.append("gather") or MoveResult(2)):
            app._poll_switch_wake()
            self.assertEqual(order, [])
            self.assertTrue(app.window_layout.has_snapshot)
            app._poll_switch_wake()
            self.assertEqual(order, [])

    def test_switch_wake_gathers_before_async_hdmi_switch_and_runs_once(self):
        app = self.app
        app.hdmi_on_wake.set(True)
        app._settings["hdmi_monitor_id"] = "dell-secondary"
        state = ReplayState("ready", 45, False, "", None, 1)
        pending = Future()
        order = []
        with patch.object(app.replay, "snapshot", return_value=state), \
                patch.object(app.window_layout, "gather", side_effect=lambda: order.append("gather") or MoveResult(2)), \
                patch.object(app.monitor_executor, "submit", side_effect=lambda *args: order.append("hdmi") or pending) as submit:
            app._poll_switch_wake()
            app._poll_switch_wake()
            self.assertEqual(order, ["gather", "hdmi"])
            submit.assert_called_once_with(switch_secondary_to_hdmi1, "dell-secondary")
            self.assertIn("切替中", app._window_notice)
            pending.set_result(InputSwitchResult("switched"))
            app._poll_switch_wake()
            self.assertIsNone(app.monitor_pending)
            self.assertIn("切り替えました", app._window_notice)

    def test_hdmi_can_run_without_gathering_and_failure_keeps_app_usable(self):
        app = self.app
        app.gather_on_wake.set(False)
        app.hdmi_on_wake.set(True)
        pending = Future()
        state = ReplayState("ready", 45, False, "", None, 1)
        with patch.object(app.replay, "snapshot", return_value=state), \
                patch.object(self.app.window_layout, "gather") as gather, \
                patch.object(app.monitor_executor, "submit", return_value=pending), \
                patch("controller.logging.exception"):
            app._poll_switch_wake()
            gather.assert_not_called()
            pending.set_exception(OSError("DDC/CIを確認してください"))
            app._poll_switch_wake()
            self.assertIn("DDC/CI", app._window_notice)
            self.assertIsNone(app.monitor_pending)
            self.assertFalse(app.closing)

    def test_hdmi_preference_and_pinned_monitor_survive_restart(self):
        app = self.app
        app._settings["hdmi_monitor_id"] = "dell-secondary"
        app.hdmi_check.invoke()
        self._close_app()
        self._open_app()
        self.assertTrue(self.app.hdmi_on_wake.get())
        self.assertEqual(self.app._settings["hdmi_monitor_id"], "dell-secondary")
        self.app.hdmi_check.invoke()
        self._close_app()
        self._open_app()
        self.assertFalse(self.app.hdmi_on_wake.get())

    def test_repeated_wake_during_hdmi_switch_is_queued_not_lost(self):
        app = self.app
        app.hdmi_on_wake.set(True)
        app.gather_on_wake.set(False)
        first, second = Future(), Future()
        state = ReplayState("ready", 45, False, "", None, 1)
        with patch.object(app.replay, "snapshot", return_value=state) as snapshot, \
                patch.object(app.monitor_executor, "submit", side_effect=[first, second]) as submit:
            app._poll_switch_wake()
            snapshot.return_value = replace(state, wake_count=2)
            app._poll_switch_wake()
            self.assertEqual(submit.call_count, 2)
            self.assertIs(app.monitor_pending, second)
            first.set_result(InputSwitchResult("switched"))
            app._poll_switch_wake()
            self.assertIn("切替中", app._window_notice)
            second.set_result(InputSwitchResult("already"))
            app._poll_switch_wake()
            self.assertIn("サブはHDMI1", app._window_notice)


if __name__ == "__main__":
    main()
