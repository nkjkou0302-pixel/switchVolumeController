"""A temporary speech bubble beside the replay crab."""

import tkinter as tk


class ReplaySavedBubble(tk.Canvas):
    DURATION_MS = 10_000

    def __init__(self, parent, crab, *, bg, foreground, accent, font):
        self._scale = parent.winfo_fpixels("1i") / 96
        super().__init__(parent, width=round(144 * self._scale), height=round(102 * self._scale),
                         bg=bg, highlightthickness=0, bd=0)
        self._crab = crab
        self._hide_job = None
        self.create_polygon(
            16, 3, 111, 3, 125, 3, 125, 17,
            125, 34, 125, 34, 141, 44, 141, 44, 125, 54, 125, 54,
            125, 84, 125, 98, 111, 98, 16, 98, 3, 98, 3, 84, 3, 17, 3, 3,
            smooth=True, splinesteps=24, fill="white", outline=foreground, width=2,
        )
        self._message = self.create_text(64, 28, text="保存したよ！", fill=foreground,
                                         font=(font, 13, "bold"))
        self._detail = self.create_text(64, 82, text="リプレイ保存完了", fill=accent, font=(font, 9))
        # A small crab drawn with the UI, so the notification needs no image files.
        self.create_oval(54, 53, 74, 65, fill=accent, outline=accent)
        for side in (-1, 1):
            for offset in (0, 6):
                self.create_line(64 + side * 8, 59 + offset / 2,
                                 64 + side * 16, 63 + offset, fill=accent, width=2)
            self.create_line(64 + side * 8, 55, 64 + side * 16, 49, fill=accent, width=2)
            self.create_arc(64 + side * 17 - 5, 41, 64 + side * 17 + 5, 51,
                            start=30, extent=280, style="arc", outline=accent, width=2)
        for eye_x in (60, 68):
            self.create_oval(eye_x - 1, 52, eye_x + 1, 54, fill="white", outline="white")
        self.scale("all", 0, 0, self._scale, self._scale)

    def _show(self, message, detail):
        self.hide()
        self.itemconfigure(self._message, text=message)
        self.itemconfigure(self._detail, text=detail)
        self.place(relx=1, x=-self._crab.winfo_width() - round(2 * self._scale),
                   y=round(2 * self._scale), anchor="ne")
        tk.Misc.tkraise(self)

    def show_saving(self):
        self._show("保存中…", "少し待ってね")

    def show_saved(self):
        self._show("保存したよ！", "リプレイ保存完了")
        self._hide_job = self.after(self.DURATION_MS, self.hide)

    def hide(self):
        if self._hide_job is not None:
            self.after_cancel(self._hide_job)
            self._hide_job = None
        self.place_forget()

    def destroy(self):
        self.hide()
        super().destroy()
