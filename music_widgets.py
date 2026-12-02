"""Now-playing panel with large controls and a live spectrum view."""
import io
import time
import tkinter as tk
from tkinter import font as tkfont

import numpy as np
from PIL import Image, ImageOps, ImageTk

PANEL = "#372E3D"
ART_SIZE = 104


class MarqueeLabel(tk.Canvas):
    """Center short titles and loop overflowing titles with a pause at the start."""

    SPEED = 36  # Pixels per second.
    PAUSE_MS = 500
    FRAME_MS = 16
    GAP = 36

    def __init__(self, parent, *, text, bg, fg, font):
        super().__init__(parent, width=1, bg=bg, highlightthickness=0, bd=0)
        self._font = tkfont.Font(root=self, font=font)
        self.configure(height=self._font.metrics("linespace") + 4)
        self._text = ""
        self._text_width = 0
        self._offset = 0.0
        self._last_time = 0.0
        self._job = None
        self._copies = [self.create_text(0, 0, anchor="w", font=self._font, fill=fg)
                        for _ in range(2)]
        self.bind("<Configure>", lambda event: self._reset_scroll())
        self.set_text(text)

    def get_text(self):
        return self._text

    def set_text(self, text):
        if text == self._text:
            return
        self._text = text
        self._text_width = self._font.measure(text)
        for item in self._copies:
            self.itemconfigure(item, text=text)
        self._reset_scroll()

    def _cancel_animation(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None

    def _reset_scroll(self):
        self._cancel_animation()
        self._offset = 0.0
        width, height = self.winfo_width(), self.winfo_height()
        if self._text_width <= max(0, width - 4):
            self.coords(self._copies[0], (width - self._text_width) / 2, height / 2)
            self.itemconfigure(self._copies[1], state="hidden")
        else:
            self.itemconfigure(self._copies[1], state="normal")
            self._draw_text()
            if width > 4:
                self._last_time = time.monotonic() + self.PAUSE_MS / 1000
                self._job = self.after(self.PAUSE_MS, self._advance)

    def _draw_text(self):
        for index, item in enumerate(self._copies):
            self.coords(item, 2 - self._offset + index * (self._text_width + self.GAP),
                        self.winfo_height() / 2)

    def _advance(self):
        self._job = None
        now = time.monotonic()
        self._offset += self.SPEED * max(0, now - self._last_time)
        self._last_time = max(now, self._last_time)
        delay = self.FRAME_MS
        if self._offset >= self._text_width + self.GAP:
            self._offset = 0.0
            self._last_time = now + self.PAUSE_MS / 1000
            delay = self.PAUSE_MS
        self._draw_text()
        self._job = self.after(delay, self._advance)

    def destroy(self):
        self._cancel_animation()
        super().destroy()


class SpectrumView(tk.Canvas):
    def __init__(self, parent, source):
        super().__init__(parent, width=128, height=144, bg="#1E232D", highlightthickness=0, bd=0)
        self.source = source
        self.enabled = False
        self.levels = np.zeros(source.bands, dtype=np.float32)
        self.bars = [self.create_line(0, 0, 0, 0, fill="#9CDEE9", width=2, capstyle="round")
                     for _ in range(source.bands)]
        self._job = self.after(33, self._draw)

    def _draw(self):
        target = self.source.snapshot() if self.enabled else np.zeros(self.source.bands, dtype=np.float32)
        speed = np.where(target > self.levels, 0.65, 0.16)
        self.levels += (target - self.levels) * speed
        width, height = self.winfo_width(), self.winfo_height()
        center_y = height / 2
        for i, (bar, level) in enumerate(zip(self.bars, self.levels)):
            x = 12 + i * max(1, width - 24) / max(1, len(self.bars) - 1)
            half_height = max(0.5, float(level) * max(0, center_y - 14))
            self.coords(bar, x, center_y - half_height, x, center_y + half_height)
        self._job = self.after(33, self._draw)

    def destroy(self):
        self.after_cancel(self._job)
        super().destroy()


class MiniPlayer(tk.Frame):
    def __init__(self, parent, spectrum, command):
        super().__init__(parent, bg=PANEL, height=144)
        self.columnconfigure(1, weight=1, minsize=190)
        self.rowconfigure((0, 1), weight=1)
        art_frame = tk.Frame(self, bg=PANEL, width=ART_SIZE, height=ART_SIZE)
        art_frame.grid(row=0, column=0, rowspan=2, padx=12, pady=12)
        art_frame.pack_propagate(False)
        self.art = tk.Label(art_frame, text="♫", bg="#54415B", fg="#DCD1E5", font=("Segoe UI", 36), bd=0)
        self.art.pack(fill="both", expand=True)
        text = tk.Frame(self, bg=PANEL)
        text.grid(row=0, column=1, sticky="sew", padx=(0, 12), pady=(10, 4))
        self.title = MarqueeLabel(text, text="曲を選択", bg=PANEL,
                                  fg="#F3EDF6", font=("Yu Gothic UI", 14, "bold"))
        self.title.pack(fill="x")
        self.artist = tk.Label(text, text="YouTube Music", width=1, anchor="center", justify="center", bg=PANEL,
                               fg="#BAB0C3", font=("Yu Gothic UI", 11))
        self.artist.pack(fill="x")
        controls = tk.Frame(self, bg=PANEL)
        controls.grid(row=1, column=1, sticky="n", padx=(0, 12), pady=(4, 10))
        self.previous = self._button(controls, "⏮", lambda: command("previous"))
        self.toggle = self._button(controls, "▶", lambda: command("toggle"), primary=True)
        self.next = self._button(controls, "⏭", lambda: command("next"))
        self.visualizer = SpectrumView(self, spectrum)
        self.visualizer.grid(row=0, column=2, rowspan=2, sticky="ns")
        self._art_data = None
        self._art_photo = None

    def _button(self, parent, text, command, primary=False):
        target = tk.Frame(parent, bg=PANEL, width=72 if primary else 48,
                          height=64 if primary else 56)
        target.pack(side="left", padx=6 if primary else 0)
        target.pack_propagate(False)
        button = tk.Button(target, text=text, command=command, padx=0, pady=0,
                           bg="#E6B5D1" if primary else PANEL,
                           activebackground="#F4D4E7" if primary else "#514257",
                           fg="#35283F" if primary else "#E7DEED",
                           activeforeground="#35283F" if primary else "white",
                           disabledforeground="#957C92" if primary else "#766D7D",
                           font=("Segoe UI Symbol", 28 if primary else 18), relief="flat", bd=0,
                           cursor="hand2", state="disabled")
        button.pack(fill="both", expand=True)
        return button

    def show(self, item, busy=False):
        playing = item is not None and item.status == 4
        self.visualizer.enabled = playing
        self.title.set_text(" ".join(item.title.split()) if item else "曲を選択")
        for widget, text in ((self.artist, (item.artist or item.source) if item else "YouTube Music"),
                             (self.toggle, "Ⅱ" if playing else "▶")):
            if widget.cget("text") != text:
                widget.configure(text=text)
        toggle_enabled = item and (item.can_pause if playing else item.can_play)
        for button, enabled in ((self.previous, item and item.can_previous),
                                (self.toggle, toggle_enabled), (self.next, item and item.can_next)):
            disabled = not enabled or busy
            if (button.cget("state") == "disabled") != bool(disabled):
                # Preserve the active/hover state when a background read changes nothing.
                button.configure(state="disabled" if disabled else "normal")
        data = item.artwork if item else None
        if data != self._art_data:
            self._art_data = data
            self._art_photo = None
            if data:
                try:
                    with Image.open(io.BytesIO(data)) as image:
                        cover = ImageOps.fit(image.convert("RGB"), (ART_SIZE, ART_SIZE), method=Image.Resampling.LANCZOS)
                        self._art_photo = ImageTk.PhotoImage(cover, master=self)
                except (OSError, ValueError):
                    pass
            self.art.configure(image=self._art_photo or "", text="" if self._art_photo else "♫")
