"""Japanese desktop volume controller for a Nintendo Switch capture board."""

from __future__ import annotations

import ctypes
import json
import logging
from pathlib import Path
import subprocess
import time
import tkinter as tk
from tkinter import ttk, messagebox
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageSequence, ImageTk

from audio_engine import AudioMonitor, list_devices
from media_control import request_media
from spectrum import LoopbackSpectrum
from music_widgets import MiniPlayer
from selection_widgets import Choice, SelectionCard, device_choice
from replay import ReplayRecorder, REPLAY_SECONDS
from replay_widgets import ReplaySavedBubble
from window_layout import WindowLayoutSession
from monitor_inputs import switch_secondary_to_hdmi1
from stream_preview import StreamPreview

APP_DIR = Path(__file__).resolve().parent
SETTINGS_PATH = APP_DIR / "settings.json"
BG = "#F4F5F7"
INK = "#20252D"
SUBTLE = "#657080"
ACCENT = "#D93049"
FONT = "Yu Gothic UI"


def enable_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


class AnimatedGif(tk.Label):
    """Animate the supplied GIF at its original frame timings on Tk's event loop."""

    def __init__(self, parent, path: Path, *, size=None, **kwargs):
        super().__init__(parent, **kwargs)
        self._frames = []
        self._durations = []
        self._frame_index = 0
        self._animation_job = None
        with Image.open(path) as gif:
            for frame in ImageSequence.Iterator(gif):
                image = frame.convert("RGBA")
                if size:
                    image.thumbnail(size, Image.Resampling.LANCZOS)
                self._frames.append(ImageTk.PhotoImage(image, master=self))
                self._durations.append(max(10, int(frame.info.get("duration", 100) or 100)))
        self.configure(image=self._frames[0])
        if len(self._frames) > 1:
            self._animation_job = self.after(self._durations[0], self._advance)

    def _advance(self):
        self._frame_index = (self._frame_index + 1) % len(self._frames)
        self.configure(image=self._frames[self._frame_index])
        self._animation_job = self.after(self._durations[self._frame_index], self._advance)

    def destroy(self):
        if self._animation_job is not None:
            self.after_cancel(self._animation_job)
            self._animation_job = None
        super().destroy()


class VolumeApp(tk.Tk):
    def __init__(self, settings_path: Path = SETTINGS_PATH, *, replay_enabled=True, audio_autostart=True):
        super().__init__()
        self.title("Switch 音量コントローラー")
        self.configure(bg=BG)
        self.resizable(True, True)
        self.settings_path = settings_path
        self.engine = AudioMonitor()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audio")
        self.media_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="browser-media")
        self.monitor_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="monitor-input")
        self.monitor_pending = None
        self._wake_move_notice = ""
        self.media_pending = None
        self.media_operation = "list"
        self.media_items = []
        self.media_next_refresh = 0.0
        self.spectrum = LoopbackSpectrum()
        self.replay = ReplayRecorder(APP_DIR)
        self.stream_preview = None
        self.stream_status = tk.StringVar(value="")
        self._monitor_muted_before_preview = False
        self.record_pending = None
        self.record_status = tk.StringVar(value="")
        self.replay_pending = None
        self.replay_notice_until = 0.0
        self.replay_status = tk.StringVar(value="リプレイ準備中…")
        self.pending = None
        self.operation = ""
        self.closing = False
        self.playing = False
        self._audio_start_job = None
        self.devices = []
        self.input_devices = []
        self.output_devices = []
        self._settings = self._read_settings()
        self._settings_save_job = None
        self.volume = tk.IntVar(value=self._restored_volume())
        self.music_ducking = tk.BooleanVar(value=self._settings.get("music_ducking") is not False)
        self.engine.music_ducking_enabled = self.music_ducking.get()
        self.gather_on_wake = tk.BooleanVar(value=self._settings.get("gather_on_wake") is not False)
        self.hdmi_on_wake = tk.BooleanVar(value=self._settings.get("hdmi_on_wake") is True)
        self._last_wake_count = 0
        self._last_sleep_count = 0
        self.window_layout = WindowLayoutSession()
        self._window_notice = ""
        self._window_notice_until = 0.0
        self.topmost = tk.BooleanVar(value=False)
        self.stable = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="停止中")
        self.music_status = tk.StringVar(value="未接続")
        self._build_ui()
        self._load_devices()
        self.spectrum.start()
        if replay_enabled:
            self.replay.start()
        self._set_volume(self.volume.get())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.update_idletasks()
        # Scale naturally with Windows display scaling and Japanese font metrics.
        width = max(self.winfo_reqwidth(), round(540 * self.winfo_fpixels("1i") / 96))
        height = self.winfo_reqheight()
        self.geometry(f"{width}x{height}")
        self.minsize(width, height)
        self.after(80, self._tick)
        if audio_autostart:
            self._audio_start_job = self.after_idle(self._start_audio_on_launch)

    def _read_settings(self):
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _restored_volume(self):
        value = self._settings.get("volume", 100)
        if isinstance(value, bool):
            return 100
        try:
            return max(0, min(200, round(float(value))))
        except (TypeError, ValueError, OverflowError):
            return 100

    def _schedule_settings_save(self):
        if self.closing:
            return
        if self._settings_save_job is not None:
            self.after_cancel(self._settings_save_job)
        self._settings_save_job = self.after(400, self._save_settings)

    def _save_settings(self):
        if self._settings_save_job is not None:
            self.after_cancel(self._settings_save_job)
            self._settings_save_job = None
        data = dict(self._settings)
        data.update(volume=self.volume.get(), stable=self.stable.get(),
                    music_ducking=self.music_ducking.get(), gather_on_wake=self.gather_on_wake.get(),
                    hdmi_on_wake=self.hdmi_on_wake.get())
        try:
            source, output = self._selected_devices()
        except ValueError:
            pass  # Volume is still saved when the capture device is disconnected.
        else:
            data.update(input_name=source.name, output_name=output.name, host=source.host)
        try:
            temp = self.settings_path.with_suffix(".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(self.settings_path)
            self._settings = data
        except OSError:
            logging.exception("Could not save settings")

    def _label(self, parent, text, size=10, color=INK, bold=False, **kw):
        return tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"),
                        bg=parent.cget("bg"), fg=color, **kw)

    def _build_ui(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TButton", font=(FONT, 10), padding=(10, 7))
        style.configure("Accent.TButton", foreground="white", background=ACCENT,
                        font=(FONT, 11, "bold"), padding=(14, 7))
        style.map("Accent.TButton", background=[("active", "#B9253C"), ("disabled", "#ABB0B8")])
        body = tk.Frame(self, bg=BG, padx=16, pady=10)
        body.pack(fill="both", expand=True)
        heading = tk.Frame(body, bg=BG)
        heading.pack(fill="x")
        # Share image bounds and border space so recording does not shift the row.
        with Image.open(APP_DIR / "assets" / "crab-rave-time-dance.gif") as crab:
            record_button_size = crab.size
        self.crab_animation = AnimatedGif(
            heading, APP_DIR / "assets" / "crab-rave-time-dance.gif",
            bg=BG, borderwidth=0, highlightthickness=3, highlightbackground=BG,
            highlightcolor=BG, width=record_button_size[0], height=record_button_size[1],
            padx=0, pady=0, cursor="hand2", takefocus=True,
        )
        for event in ("<Button-1>", "<Return>", "<space>"):
            self.crab_animation.bind(event, self.save_replay)
        self.crab_animation.pack(side="right", anchor="ne", padx=(8, 0))
        self.record_animation = AnimatedGif(
            heading, APP_DIR / "assets" / "yuzusoft_ena.gif", size=record_button_size,
            bg=BG, borderwidth=0, highlightthickness=3, highlightbackground=BG,
            highlightcolor=BG, width=record_button_size[0], height=record_button_size[1],
            padx=0, pady=0, cursor="hand2", takefocus=True)
        self.record_animation.pack(side="right", anchor="ne", padx=(8, 0))
        for event in ("<Button-1>", "<Return>", "<space>"):
            self.record_animation.bind(event, self.toggle_recording)
        heading_text = tk.Frame(heading, bg=BG)
        heading_text.pack(side="left", fill="x", expand=True, anchor="n")
        self._label(heading_text, "SWITCH AUDIO", 10, ACCENT, True).pack(anchor="w")
        self._label(heading_text, "音量コントローラー", 22, bold=True).pack(anchor="w", pady=(2, 3))
        self._label(heading_text, "", 9, SUBTLE, textvariable=self.replay_status,
                    justify="left", anchor="w", wraplength=300, height=2).pack(anchor="w")
        self._label(heading_text, "", 9, SUBTLE, textvariable=self.record_status,
                    wraplength=300, anchor="w").pack(anchor="w")
        self.replay_bubble = ReplaySavedBubble(
            heading, self.crab_animation, bg=BG, foreground=INK, accent=ACCENT, font=FONT,
        )

        routing = tk.Frame(body, bg="white", padx=12, pady=8)
        routing.pack(fill="x", pady=(8, 8))
        self.input_selector = SelectionCard(routing, "入力 · キャプチャーボード", "入力デバイスを選ぶ", kind="input")
        self.input_selector.pack(fill="x", pady=(0, 6))
        self.output_selector = SelectionCard(routing, "出力 · イヤホン / スピーカー", "出力デバイスを選ぶ", kind="output")
        self.output_selector.pack(fill="x", pady=(0, 4))
        routing_options = tk.Frame(routing, bg="white")
        routing_options.pack(fill="x")
        self.stable_check = tk.Checkbutton(
            routing_options, text="音切れ対策（遅延が少し増えます）", variable=self.stable,
            bg="white", activebackground="white", fg=SUBTLE, font=(FONT, 9),
        )
        self.stable_check.pack(side="left")
        self.gather_check = tk.Checkbutton(
            routing_options, text="起動時に集める・スリープで戻す", variable=self.gather_on_wake,
            command=self._schedule_settings_save, bg="white", activebackground="white",
            fg=SUBTLE, font=(FONT, 9), cursor="hand2",
        )
        self.gather_check.pack(side="right")
        self.play_button = ttk.Button(body, text="▶  音を聴く", style="Accent.TButton", command=self.toggle_play)
        self.play_button.pack(fill="x", pady=(0, 8))
        stream_actions = tk.Frame(body, bg=BG)
        stream_actions.pack(fill="x")
        self.stream_button = ttk.Button(stream_actions, text="Discord用の配信画面を開く", command=self.open_stream_preview)
        self.stream_button.pack(side="left", fill="x", expand=True)
        ttk.Button(stream_actions, text="配信の選び方", command=self.show_stream_help).pack(side="right", padx=(6, 0))
        self._label(body, "", 9, SUBTLE, textvariable=self.stream_status, wraplength=480,
                    anchor="w", justify="left").pack(fill="x", pady=(3, 8))

        volume_card = tk.Frame(body, bg="white", padx=12, pady=8)
        volume_card.pack(fill="x")
        volume_header = tk.Frame(volume_card, bg="white")
        volume_header.pack(fill="x")
        self.volume_heading = self._label(volume_header, "出力音量", 10, bold=True)
        self.volume_heading.pack(side="left")
        self.music_ducking_check = tk.Checkbutton(
            volume_header, text="音楽中は20%に下げる", variable=self.music_ducking,
            command=self._music_ducking_changed, font=(FONT, 9), fg=SUBTLE,
            bg="white", activebackground="white", cursor="hand2",
        )
        self.music_ducking_check.pack(side="right")
        counter = tk.Frame(volume_card, bg="white")
        counter.pack(fill="x", pady=(0, 2))
        counter.columnconfigure(1, weight=1)
        self.minus_button = tk.Button(
            counter, text="−10", font=(FONT, 20), relief="flat", bg="#F0F2F5", fg=INK,
            activebackground="#E4E7EC", width=4, repeatdelay=350, repeatinterval=180,
            command=lambda: self._set_volume(self.volume.get() - 10),
        )
        self.minus_button.grid(row=0, column=0)
        self.value_label = self._label(counter, "100", 34, bold=True)
        self.value_label.grid(row=0, column=1)
        self.plus_button = tk.Button(
            counter, text="＋10", font=(FONT, 20), relief="flat", bg="#F0F2F5", fg=INK,
            activebackground="#E4E7EC", width=4, repeatdelay=350, repeatinterval=180,
            command=lambda: self._set_volume(self.volume.get() + 10),
        )
        self.plus_button.grid(row=0, column=2)
        self.scale = tk.Scale(
            volume_card, from_=0, to=200, resolution=1, orient="horizontal",
            variable=self.volume, command=self._slider_changed, showvalue=False,
            bg="#E2E6ED", troughcolor="#B9C2CF", activebackground=ACCENT,
            highlightthickness=0, bd=2, relief="flat", sliderrelief="raised",
            sliderlength=30, width=18, cursor="hand2",
        )
        self.scale.pack(fill="x")
        marks = tk.Frame(volume_card, bg="white")
        marks.pack(fill="x")
        for column, (text, anchor) in enumerate((("0 · 消音", "w"), ("100 · 標準", "center"), ("200 · 2倍", "e"))):
            marks.columnconfigure(column, weight=1, uniform="marks")
            self._label(marks, text, 9, SUBTLE, anchor=anchor).grid(row=0, column=column, sticky="ew")

        music = tk.Frame(body, bg="white", padx=10, pady=8)
        music.pack(fill="x", pady=(8, 0))
        music_heading = tk.Frame(music, bg="white")
        music_heading.pack(fill="x")
        self._label(music_heading, "YouTube Music  ·  ブラウザの音楽", 10, bold=True).pack(side="left")
        self.music_refresh = ttk.Button(music_heading, text="更新", width=5, command=self.refresh_music)
        self.music_refresh.pack(side="right")
        self.music_selector = SelectionCard(music, "音楽の再生元", "ブラウザの音楽を選ぶ", kind="music", on_selected=self._music_selected)
        self.music_selector.set("操作する曲を選んでください")
        self.music_selector.pack(fill="x", pady=(4, 4))
        self.music_player = MiniPlayer(music, self.spectrum, self.control_music)
        self.music_player.pack(fill="x")

        self.status_label = self._label(body, "", 9, SUBTLE, textvariable=self.status, anchor="w", justify="left", wraplength=480)
        self.status_label.pack(fill="x", pady=(4, 4))
        footer = tk.Frame(body, bg=BG)
        footer.pack(fill="x", pady=(6, 0))
        tk.Checkbutton(footer, text="常に手前に表示", variable=self.topmost,
                       command=lambda: self.attributes("-topmost", self.topmost.get()),
                       font=(FONT, 9), bg=BG, activebackground=BG, fg=SUBTLE).pack(side="left")
        self.hdmi_check = tk.Checkbutton(
            footer, text="起動時にサブをHDMI1へ", variable=self.hdmi_on_wake,
            command=self._schedule_settings_save, font=(FONT, 9), bg=BG,
            activebackground=BG, fg=SUBTLE, cursor="hand2",
        )
        self.hdmi_check.pack(side="left", padx=(4, 0))
        tk.Button(footer, text="Windowsの録音設定を開く ↗", command=self.open_sound_settings,
                  relief="flat", bg=BG, activebackground=BG, fg=ACCENT, cursor="hand2",
                  font=(FONT, 9)).pack(side="right")

    def _load_devices(self):
        try:
            self.devices, default_output = list_devices()
        except Exception as exc:
            self.status.set(str(exc))
            self.play_button.configure(state="disabled")
            return
        self.input_devices = [d for d in self.devices if d.inputs]
        self.output_devices = [d for d in self.devices if d.outputs]
        self.input_selector.set_choices([device_choice(d.name) for d in self.input_devices])
        self.output_selector.set_choices([device_choice(d.name) for d in self.output_devices])
        source = next((i for i, d in enumerate(self.input_devices) if d.name == self._settings.get("input_name")), None)
        if source is None:
            words = ("usb2 digital audio", "capture", "hdmi", "digital audio", "キャプチャ", "デジタル オーディオ")
            source = next((i for i, d in enumerate(self.input_devices) if any(w in d.name.lower() for w in words)), None)
        if source is not None:
            self.input_selector.current(source)
        else:
            self.input_selector.set("キャプチャーボードを選んでください")
        target = next((i for i, d in enumerate(self.output_devices) if d.name == self._settings.get("output_name")), None)
        if target is None:
            target = next((i for i, d in enumerate(self.output_devices) if d.index == default_output), 0)
        self.output_selector.current(target)
        self.stable.set(bool(self._settings.get("stable", False)))

    def _selected_devices(self):
        source, output = self.input_selector.current(), self.output_selector.current()
        if source < 0 or output < 0:
            raise ValueError("入力のキャプチャーボードと出力先を選んでください。")
        return self.input_devices[source], self.output_devices[output]

    def _set_volume(self, value):
        self.volume.set(max(0, min(200, round(float(value)))))
        self._slider_changed(str(self.volume.get()))

    def _slider_changed(self, value):
        number = max(0, min(200, round(float(value))))
        self.engine.volume = number
        self.value_label.configure(text=str(number), fg=ACCENT if number > 100 else INK)
        self.minus_button.configure(state="disabled" if number == 0 else "normal")
        self.plus_button.configure(state="disabled" if number == 200 else "normal")
        if self._settings.get("volume") != number:
            self._schedule_settings_save()

    def _selected_music(self):
        index = self.music_selector.current()
        return self.media_items[index] if 0 <= index < len(self.media_items) else None

    def toggle_recording(self, event=None):
        if self.closing or self.record_pending is not None:
            return
        try:
            if self.replay.recording:
                self.record_pending = self.replay.stop_recording()
                self.record_status.set("録画を保存中…")
                self.record_animation.configure(highlightbackground=BG, highlightcolor=BG)
            else:
                self.replay.start_recording()
                self.record_status.set("● 録画中 · GIFを押して停止")
                self.record_animation.configure(highlightbackground="#E60026", highlightcolor="#E60026")
        except Exception as exc:
            messagebox.showerror("録画", str(exc), parent=self)

    def _poll_recording(self):
        if self.record_pending is not None and self.record_pending.done():
            future, self.record_pending = self.record_pending, None
            try:
                path = future.result()
                self.record_status.set("録画を保存しました ✓")
            except Exception as exc:
                self.record_status.set("録画の保存に失敗しました")
                messagebox.showerror("録画の保存", str(exc) + "\n復旧用映像は .replay_buffer 内に保持します。", parent=self)
        if self.replay.recording and self.replay.snapshot().phase == "error":
            self.toggle_recording()

    def save_replay(self, event=None):
        if self.closing or self.replay_pending is not None:
            return "break"
        self.replay_bubble.hide()
        state = self.replay.snapshot()
        if state.phase in ("error", "stopped"):
            self.replay.start()
            self.replay_status.set("リプレイを再接続しています…")
            return "break"
        try:
            self.replay_pending = self.replay.save()
            self.replay_status.set("リプレイを保存中…")
            self.replay_bubble.show_saving()
        except RuntimeError as exc:
            self.replay_status.set(str(exc))
            self.replay_notice_until = time.monotonic() + 4
        return "break"

    def _poll_replay(self):
        if self.closing:
            return
        if self.replay_pending is not None and self.replay_pending.done():
            pending, self.replay_pending = self.replay_pending, None
            try:
                pending.result()
                self.replay_status.set("リプレイを保存しました ✓")
                self.replay_bubble.show_saved()
            except Exception as exc:
                logging.exception("Could not save instant replay")
                self.replay_bubble.hide()
                self.replay_status.set("保存できませんでした · カニで再試行")
                messagebox.showerror("リプレイの保存", str(exc), parent=self)
            self.replay_notice_until = time.monotonic() + 10
        if time.monotonic() < self.replay_notice_until:
            return
        state = self.replay.snapshot()
        if state.saving:
            text = "リプレイを保存中…"
        elif state.phase == "ready":
            text = "直前45秒 · カニを押して保存"
        elif state.phase == "buffering":
            text = f"リプレイ {int(state.seconds)} / {int(REPLAY_SECONDS)}秒 · カニで保存"
        elif state.phase == "error":
            text = "リプレイ未接続 · カニで再試行"
        elif state.phase == "stopped":
            text = "リプレイ停止中"
        else:
            text = "リプレイ準備中…"
        if self.replay_status.get() != text:
            self.replay_status.set(text)

    def _update_music_volume(self):
        self.engine.music_ducking_enabled = self.music_ducking.get()
        reducing = self.engine.music_playing and self.engine.music_ducking_enabled
        heading = "出力音量 · 音楽中は20%" if reducing else "出力音量"
        if self.volume_heading.cget("text") != heading:
            self.volume_heading.configure(text=heading)

    def _poll_switch_wake(self):
        if self.closing:
            return
        state = self.replay.snapshot()
        woke = state.wake_count != self._last_wake_count
        slept = state.sleep_count != self._last_sleep_count
        self._last_wake_count = state.wake_count
        self._last_sleep_count = state.sleep_count
        if slept and state.switch_asleep is False and self.window_layout.has_snapshot:
            # The console has already recovered. Never replay an old loss event
            # into the desktop or overwrite the original saved layout.
            return
        if slept:
            if self.monitor_pending is not None:
                self.monitor_pending.cancel()
                self.monitor_pending = None  # An old HDMI reply must not replace the sleep notice.
            if self.window_layout.has_snapshot:
                try:
                    result = self.window_layout.restore()
                    notice = f"Switchスリープ · ウィンドウ{result.moved}個を元の位置へ戻しました"
                    if result.failed:
                        notice += f"（{result.failed}個は戻せませんでした）"
                except OSError:
                    logging.exception("Could not restore windows on Switch sleep")
                    notice = "元の位置へ戻せませんでした。モニターの接続を確認してください。"
                self._window_notice = notice
                self._window_notice_until = time.monotonic() + 10
            if state.switch_asleep is True:
                return
        if self.monitor_pending is not None and self.monitor_pending.done():
            pending, self.monitor_pending = self.monitor_pending, None
            try:
                notice = pending.result().message
            except Exception as exc:
                logging.exception("Could not switch secondary monitor input")
                notice = str(exc) or "サブをHDMI1へ切り替えられませんでした"
            self._window_notice = " · ".join(filter(None, [self._wake_move_notice, notice]))
            self._window_notice_until = time.monotonic() + 10
        if not woke or state.switch_asleep is True:
            return
        # Disabled events are consumed, never replayed later.
        if not self.gather_on_wake.get() and not self.hdmi_on_wake.get():
            return
        notice = "Switch起動"
        if self.gather_on_wake.get():
            try:
                result = self.window_layout.gather()
                notice = f"Switch起動 · ウィンドウ{result.moved}個をメインへ移動"
                if result.failed:
                    notice += f"（{result.failed}個は移動できませんでした）"
            except OSError:
                logging.exception("Could not gather windows on Switch wake")
                notice = "メインモニターへ移動できませんでした。接続を確認してください。"
        if self.hdmi_on_wake.get():
            self._wake_move_notice = notice
            # Queue each distinct wake behind any in-flight DDC operation; only
            # the latest request's result should update the status message.
            self.monitor_pending = self.monitor_executor.submit(
                switch_secondary_to_hdmi1, self._settings.get("hdmi_monitor_id", ""))
            notice += " · サブをHDMI1へ切替中…"
        self._window_notice = notice
        self._window_notice_until = time.monotonic() + 10

    def _music_ducking_changed(self):
        self._update_music_volume()
        self._schedule_settings_save()

    def _music_selected(self, event=None):
        item = self._selected_music()
        self.engine.music_playing = bool(item and item.status == 4)
        self._update_music_volume()
        busy = self.closing or (self.media_pending is not None and self.media_operation != "list")
        self.music_player.show(item, busy=busy)
        if item:
            state = {4: "再生中", 5: "一時停止中", 3: "停止中"}.get(item.status, "接続済み")
            self.music_status.set(state)

    def refresh_music(self):
        if self.closing or self.media_pending is not None:
            return
        self.media_operation = "list"
        self.media_pending = self.media_executor.submit(request_media)

    def control_music(self, action):
        index = self.music_selector.current()
        if self.closing or not 0 <= index < len(self.media_items):
            return
        if self.media_pending is not None and self.media_operation != "list":
            return
        if action == "toggle":
            action = "pause" if self.media_items[index].status == 4 else "play"
        self.media_operation = action
        # The single worker queues this behind any read already in progress.
        # Discard that read's result so it cannot replace the clicked song or UI state.
        self.media_pending = self.media_executor.submit(request_media, action, self.media_items[index].key)
        self.music_status.set("ブラウザに操作を送っています…")
        self.music_player.show(self._selected_music(), busy=True)
        self.music_refresh.configure(state="disabled")

    def _poll_music(self):
        if self.closing or self.music_selector.is_open:
            return
        if self.media_pending is not None and self.media_pending.done():
            pending, self.media_pending = self.media_pending, None
            self.media_next_refresh = time.monotonic() + 1.5
            try:
                result = pending.result()
                if self.media_operation == "list":
                    index = self.music_selector.current()
                    key = self.media_items[index].key if 0 <= index < len(self.media_items) else None
                    self.media_items = result
                    choices = [
                        Choice(item.title or "タイトルなし", " · ".join(filter(None, [item.artist, item.source])),
                               item.label, summary=item.source) for item in result
                    ]
                    if choices != self.music_selector.choices:
                        self.music_selector.set_choices(choices)
                    selected = next((i for i, item in enumerate(result) if item.key == key), None)
                    if selected is None and key is not None:
                        same_browser = [i for i, item in enumerate(result) if item.source == key[0]]
                        if len(same_browser) == 1:
                            selected = same_browser[0]
                    if selected is None and len(result) == 1:
                        selected = 0
                    if selected is not None:
                        if self.music_selector.current() != selected:
                            self.music_selector.current(selected)
                        self._music_selected()
                    else:
                        self.music_selector.set("操作する曲を選んでください" if result else "ブラウザの曲が見つかりません")
                        self.music_status.set("未選択" if result else "未接続")
                        self._music_selected()
                else:
                    self.music_status.set({"play": "再生を要求しました。", "pause": "一時停止を要求しました。",
                                           "previous": "前の曲へ移動しています…", "next": "次の曲へ移動しています…"}[self.media_operation])
                    self.media_next_refresh = time.monotonic() + 0.4
            except Exception as exc:
                self.music_status.set(str(exc) or "ブラウザの音楽に接続できませんでした。")
                self.media_next_refresh = time.monotonic() + 8
            if self.music_refresh.instate(["disabled"]):
                self.music_refresh.state(["!disabled"])
            self.music_player.show(self._selected_music(), busy=False)
        if self.media_pending is None and time.monotonic() >= self.media_next_refresh:
            self.refresh_music()

    def _set_controls(self, busy=False):
        self.input_selector.set_enabled(not (busy or self.playing))
        self.output_selector.set_enabled(not (busy or self.playing))
        self.stable_check.configure(state="disabled" if busy or self.playing else "normal")
        enabled = self.input_devices and self.output_devices and not busy
        self.play_button.configure(state="normal" if enabled else "disabled", text="■  停止する" if self.playing else "▶  音を聴く")

    def _cancel_audio_autostart(self):
        if self._audio_start_job is not None:
            self.after_cancel(self._audio_start_job)
            self._audio_start_job = None

    def _start_audio_on_launch(self):
        self._audio_start_job = None
        if self.closing or self.pending is not None or self.playing:
            return
        if not self.input_devices or not self.output_devices:
            return
        self.toggle_play()

    def toggle_play(self):
        self._cancel_audio_autostart()
        if self.closing or self.pending is not None:
            return
        if self.playing:
            self.status.set("停止しています…")
            self.operation = "stop"
            self.pending = self.executor.submit(self.engine.stop)
        else:
            try:
                source, output = self._selected_devices()
            except ValueError as exc:
                self.status.set(str(exc))
                return
            self._save_settings()
            self.status.set("音声を接続しています…")
            self.operation = "start"
            self.pending = self.executor.submit(self.engine.start, source, output, self.stable.get())
        self._set_controls(busy=True)

    def _tick(self):
        if self.pending is not None and self.pending.done():
            pending, self.pending = self.pending, None
            try:
                pending.result()
                self.playing = self.engine.running
                self.status.set("再生中" if self.playing else "停止しました。")
            except Exception as exc:
                self.playing = False
                logging.exception("Audio operation failed")
                self.status.set("音声を開始・停止できませんでした。接続を確認してください。")
                if not self.closing:
                    messagebox.showerror("音声デバイスの確認", str(exc), parent=self)
            self._set_controls()
            if self.closing:
                self.close()
                if self.pending is not None:
                    self.after(80, self._tick)
                return
        if self.playing and self.pending is None:
            if not self.engine.running:
                self.playing = False
                self.status.set("音声が停止しました。接続を確認して、再度「音を聴く」を押してください。")
                self._set_controls()
            else:
                now = time.monotonic()
                if now - self.engine.clipped_at < 1:
                    self.status.set("音割れの可能性があります。音量を少し下げてください。")
                elif now - self.engine.interrupted_at < 1:
                    self.status.set("音が途切れました。続く場合は停止後に「音切れ対策」をオンにしてください。")
                else:
                    if self.stream_preview is not None:
                        self.status.set("配信画面でゲーム音を再生中 · 音量はこの画面で調整できます")
                    else:
                        muted = "ミュート中" if self.engine.muted or self.engine.volume == 0 else "再生中"
                        self.status.set(f"{muted}  ·  デバイスが報告する遅延 約{self.engine.latency_ms} ms")
        self._poll_music()
        self._poll_recording()
        self._poll_replay()
        self._poll_switch_wake()
        if time.monotonic() < self._window_notice_until:
            self.status.set(self._window_notice)
        elif self._window_notice_until:
            self._window_notice_until = 0.0
            if not self.playing and self.pending is None:
                self.status.set("停止中")
        if self.spectrum.error:
            self.music_status.set("バー未接続 · 出力先を確認してアプリを開き直してください")
        self.after(80, self._tick)

    def open_stream_preview(self):
        if self.closing:
            return
        if self.stream_preview is not None and not self.stream_preview.closed:
            self.stream_preview.deiconify()
            self.stream_preview.lift()
            self.stream_preview.focus_force()
            return
        if self.stream_preview is not None:
            return  # Audio shutdown is still finishing.
        try:
            import av  # Check before muting the existing monitor.
        except ImportError:
            messagebox.showerror("配信画面の準備", "setup.bat を実行して配信画面用ライブラリを追加してください。", parent=self)
            return
        if self.replay.snapshot().phase in ("error", "stopped"):
            self.replay.start()
        index = self.output_selector.current()
        output = self.output_devices[index].index if 0 <= index < len(self.output_devices) else None
        self._monitor_muted_before_preview = self.engine.muted
        self.engine.muted = True
        try:
            self.stream_preview = StreamPreview(
                self, self.replay, output, self._stream_preview_closed,
                gain=lambda: 0.0 if self._monitor_muted_before_preview else self.engine.effective_volume / 100.0,
                on_status=self.stream_status.set)
        except Exception as exc:
            self.engine.muted = self._monitor_muted_before_preview
            logging.exception("Could not open Discord preview")
            messagebox.showerror("配信画面を開けませんでした", str(exc), parent=self)

    def _stream_preview_closed(self):
        self.engine.muted = self._monitor_muted_before_preview
        self.stream_preview = None
        self.stream_status.set("配信画面を閉じました。Discord側でも配信を停止してください。")

    def show_stream_help(self):
        messagebox.showinfo("Discordで配信する", "Discordで通話・ボイスチャンネルに参加し、\n"
                            "「画面を共有」→「アプリ」→「Switch 配信画面」を選びます。\n"
                            "音声の共有をオンにして配信を開始してください。\n\n"
                            "候補に出ない場合は、配信画面を最小化せず共有選択を開き直してください。\n"
                            "必要なら設定の「登録済みのゲーム」からこのアプリを追加します。\n\n"
                            "ゲーム音量はメイン画面で調整できます。録画の完成を待たずライブ再生します。\n"
                            "入力解像度・FPSと実際の表示FPSはメイン画面で確認できます。\n"
                            "Discordの配信解像度とFPSはDiscord側で設定してください。\n"
                            "配信画面を閉じると通常の音声モニターへ戻ります。", parent=self)

    def open_sound_settings(self):
        try:
            subprocess.Popen(["control.exe", "mmsys.cpl,,1"])
        except OSError as exc:
            messagebox.showerror("設定を開けませんでした", str(exc), parent=self)

    def close(self):
        if self.replay.recording:
            self.toggle_recording()
            if self.replay.recording:
                return
        if self.record_pending is not None:
            self.record_status.set("録画を保存してから終了します…")
            self.after(200, self.close)
            return
        self._cancel_audio_autostart()
        if not self.closing:
            self._save_settings()
        self.closing = True
        if self.stream_preview is not None:
            self.stream_preview.close()
        self.replay_bubble.hide()
        self.spectrum.stop()
        if self.pending is not None:
            self.status.set("音声を終了しています…")
            return
        if self.operation != "close":
            self.operation = "close"
            self._set_controls(busy=True)
            self.status.set("保存と録画を終了しています…")
            self.pending = self.executor.submit(self._stop_services)
            return
        self.executor.shutdown(wait=False)
        self.media_executor.shutdown(wait=False, cancel_futures=True)
        self.monitor_executor.shutdown(wait=False, cancel_futures=True)
        self.destroy()

    def _stop_services(self):
        try:
            preview = self.stream_preview
            if preview is not None:
                preview.playback.stop()
                preview.playback.thread.join(timeout=10)
            self.engine.stop()
        finally:
            self.replay.stop()


def main():
    logging.basicConfig(filename=APP_DIR / "app.log", encoding="utf-8", level=logging.WARNING)
    enable_dpi_awareness()
    import mixer_volume
    mixer_volume.start(APP_DIR / "mixer_volume.json")
    try:
        VolumeApp().mainloop()
    finally:
        mixer_volume.stop()


if __name__ == "__main__":
    main()
