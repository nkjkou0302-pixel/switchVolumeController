"""A normal, shareable Windows window playing the recorder's completed segments."""
from collections import deque
import logging
import threading
import time
import tkinter as tk

import numpy as np
from PIL import ImageOps, ImageTk

from audio_engine import ComApartment, GainProcessor
from live_capture import MAX_AUDIO_FRAMES


class AudioBuffer:
    """Bounded PCM queue consumed by PortAudio without blocking the GUI."""
    def __init__(self, gain=None):
        self.lock = threading.Lock()
        self.chunks = deque()
        self.offset = 0
        self.gain = gain
        self.processor = GainProcessor(48000)

    def clear(self):
        with self.lock:
            self.chunks.clear()
            self.offset = 0

    def append(self, data):
        data = data[-MAX_AUDIO_FRAMES:]
        with self.lock:
            # Never accumulate old game audio if the device stops consuming it.
            if sum(len(chunk) for chunk in self.chunks) - self.offset + len(data) > MAX_AUDIO_FRAMES:
                self.chunks.clear()
                self.offset = 0
            self.chunks.append(data)

    def callback(self, output, frames, timing, status):
        output.fill(0)
        written = 0
        with self.lock:
            while self.chunks and written < frames:
                chunk = self.chunks[0]
                count = min(frames - written, len(chunk) - self.offset)
                output[written:written + count] = chunk[self.offset:self.offset + count]
                written += count
                self.offset += count
                if self.offset == len(chunk):
                    self.chunks.popleft()
                    self.offset = 0
        if self.gain is not None:
            self.processor.process(output, output, self.gain())


class PreviewPlayback:
    def __init__(self, recorder, output_device=None, gain=None):
        self.recorder = recorder
        self.output_device = output_device
        self.stop_event = threading.Event()
        self.audio = AudioBuffer(gain)
        self.lock = threading.Lock()
        self.image = None
        self.error = ""
        self.frames = 0
        self.thread = threading.Thread(target=self._run, daemon=True, name="discord-preview")
        self.source_width = self.source_height = 0
        self.source_fps = recorder.fps
        self.delivery_delay_ms = 0.0
        self.target_size = (1280, 720)

    def start(self):
        self.thread.start()

    def _run(self):
        import sounddevice as sd

        apartment = ComApartment()
        live = self.recorder.live
        subscription = live.subscribe()
        try:
            apartment.initialize()
            with sd.OutputStream(device=self.output_device, samplerate=48000, channels=2,
                                 dtype="float32", latency="low", callback=self.audio.callback) as stream:
                from mixer_volume import restore_before_playback
                restore_before_playback()
                version = 0
                began = time.monotonic()
                while not self.stop_event.is_set():
                    frame, latest, received_at, chunks, error = subscription.poll()
                    if error:
                        raise RuntimeError(error)
                    state = self.recorder.snapshot()
                    if state.phase in ("error", "stopped"):
                        raise RuntimeError(state.error or "リプレイ録画が停止しています。")
                    for samples in chunks:
                        self.audio.append(samples)
                    if frame is not None and latest != version:
                        # Convert only the newest frame. A busy GUI never builds
                        # a backlog of old pictures (or delays audio decoding).
                        with self.lock:
                            width, height = self.target_size
                        ratio = min(width / frame.width, height / frame.height)
                        picture = frame.reformat(width=max(1, round(frame.width * ratio)),
                                                 height=max(1, round(frame.height * ratio)),
                                                 format="rgb24", interpolation="BILINEAR").to_image()
                        with self.lock:
                            self.image = picture
                            self.frames += 1
                            self.source_width, self.source_height = frame.width, frame.height
                            self.delivery_delay_ms = (time.monotonic() - received_at) * 1000
                        version = latest
                    if time.monotonic() - (received_at or began) > 10:
                        raise RuntimeError("ライブ映像が届いていません。接続を確認してください。")
                    self.stop_event.wait(0.002)
        except Exception as exc:
            logging.exception("Discord preview playback failed")
            with self.lock:
                self.error = str(exc)
        finally:
            live.unsubscribe(subscription)
            self.audio.clear()
            apartment.close()

    def stop(self):
        self.stop_event.set()


class StreamPreview(tk.Toplevel):
    def __init__(self, parent, recorder, output_device=None, on_close=None, gain=None, on_status=None):
        super().__init__(parent)
        self.title("Switch 配信画面")
        # Do not make this a transient/tool window: Discord must enumerate it.
        self.geometry("1280x720")
        self.minsize(640, 360)
        self.configure(bg="#111111")
        self.on_close = on_close
        self.on_status = on_status
        self._last_status = None
        self.closed = False
        self._last_image = None
        self._last_size = None
        self._photo = None
        self._rendered_frames = 0
        self._fps_at = time.monotonic()
        self._render_fps = 0.0
        self.playback = PreviewPlayback(recorder, output_device, gain)
        # Everything inside this window is captured by Discord. Keep even
        # loading/error messages and controls in the main controller window.
        self.picture = tk.Label(self, bg="#111111", text="", bd=0, highlightthickness=0, padx=0, pady=0)
        self.picture.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda event: self.close())
        self.playback.start()
        self._job = self.after(5, self._tick)

    def _tick(self):
        with self.playback.lock:
            image, error = self.playback.image, self.playback.error
            source_width, source_height = self.playback.source_width, self.playback.source_height
        size = (max(1, self.picture.winfo_width()), max(1, self.picture.winfo_height()))
        with self.playback.lock:
            self.playback.target_size = size
        now = time.monotonic()
        if now - self._fps_at >= 1:
            self._render_fps = self._rendered_frames / (now - self._fps_at)
            self._rendered_frames = 0
            self._fps_at = now
        status = ("配信画面を再生できません：" + error + "　閉じてから再試行してください。" if error else
                  f"入力 {source_width}×{source_height} / {self.playback.source_fps}fps · "
                  f"共有画面 {size[0]}×{size[1]} / 表示実測 {self._render_fps:.0f}fps（Discord側は別設定）" if image is not None else
                  "Switchの映像を準備しています…")
        if status != self._last_status:
            self._last_status = status
            if self.on_status:
                self.on_status(status)
        if image is not None and (image is not self._last_image or size != self._last_size):
            from PIL import Image
            ratio = min(size[0] / image.width, size[1] / image.height)
            fitted = image if abs(ratio - 1) < 0.001 else ImageOps.contain(image, size, method=Image.Resampling.BILINEAR)
            self._photo = ImageTk.PhotoImage(fitted, master=self)
            self.picture.configure(image=self._photo, text="")
            self._last_image, self._last_size = image, size
            self._rendered_frames += 1
        self._job = self.after(5, self._tick)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.after_cancel(self._job)
        self.playback.stop()
        # Finish audio shutdown before restoring the ordinary monitor output.
        self._finish_close()

    def _finish_close(self):
        if self.playback.thread.is_alive():
            self.after(30, self._finish_close)
            return
        if self.on_close:
            self.on_close()
        self.destroy()
