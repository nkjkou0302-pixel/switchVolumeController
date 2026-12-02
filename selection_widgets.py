"""Card-shaped selectors with a searchable, keyboard-accessible choice window."""
from dataclasses import dataclass
import tkinter as tk
from tkinter import font as tkfont, ttk

BG = "#F6F7FA"
INK = "#252934"
MUTED = "#78818F"
ACCENT = "#D93049"
FONT = "Yu Gothic UI"


@dataclass(frozen=True)
class Choice:
    title: str
    subtitle: str
    value: str
    summary: str = ""


def device_choice(name: str) -> Choice:
    # Put the recognizable device/model name first, without changing its identity.
    opening = name.find("(")
    if opening >= 0 and name.endswith(")"):
        return Choice(name[opening + 1:-1], name[:opening].strip(), name)
    return Choice(name, "オーディオデバイス", name)


class SelectionCard(tk.Canvas):
    def __init__(self, parent, caption, dialog_title, kind="input", on_selected=None):
        self.scale_factor = parent.winfo_fpixels("1i") / 96
        super().__init__(parent, height=round(64 * self.scale_factor), width=1,
                         bg=parent.cget("bg"), highlightthickness=0, bd=0,
                         takefocus=True, cursor="hand2")
        self.caption = caption
        self.dialog_title = dialog_title
        self.kind = kind
        self.on_selected = on_selected
        self.choices = []
        self._index = -1
        self._placeholder = "選択してください"
        self._enabled = True
        self._hover = False
        self._dialog = None
        self._small_font = tkfont.Font(self, family=FONT, size=9)
        self._title_font = tkfont.Font(self, family=FONT, size=11, weight="bold")
        self.bind("<Configure>", self._draw)
        self.bind("<Enter>", lambda event: self._set_hover(True))
        self.bind("<Leave>", lambda event: self._set_hover(False))
        self.bind("<FocusIn>", self._draw)
        self.bind("<FocusOut>", self._draw)
        self.bind("<Button-1>", self.open_dialog)
        for key in ("<Return>", "<space>", "<Down>"):
            self.bind(key, self.open_dialog)

    @property
    def is_open(self):
        return self._dialog is not None

    def set_choices(self, choices):
        old = self.get()
        self.close_dialog()
        self.choices = list(choices)
        self._index = next((i for i, item in enumerate(self.choices) if item.value == old), -1)
        self._draw()

    def current(self, index=None):
        if index is None:
            return self._index
        if not 0 <= index < len(self.choices):
            raise IndexError("Choice index out of range")
        self._index = index
        self._draw()

    def get(self):
        return self.choices[self._index].value if self._index >= 0 else self._placeholder

    def set(self, text):
        self._index = next((i for i, item in enumerate(self.choices) if item.value == text), -1)
        self._placeholder = text
        self._draw()

    def set_enabled(self, enabled):
        self._enabled = bool(enabled)
        if not enabled:
            self.close_dialog()
        self.configure(cursor="hand2" if enabled else "", takefocus=bool(enabled))
        self._draw()

    def _set_hover(self, hover):
        self._hover = hover
        self._draw()

    def _fit(self, text, font, width):
        text = " ".join(text.split())
        if font.measure(text) <= width:
            return text
        while text and font.measure(text + "…") > width:
            text = text[:-1]
        return text + "…"

    def _round_rect(self, x1, y1, x2, y2, radius, **kwargs):
        return self.create_polygon(
            x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
            x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
            x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
            smooth=True, splinesteps=24, **kwargs)

    def _draw(self, event=None):
        self.delete("all")
        s = self.scale_factor
        width, height = self.winfo_width(), round(64 * s)
        if width < 10:
            return
        focused = self.focus_get() == self
        active = self._enabled and (self._hover or focused or self.is_open)
        fill = "#FFF5F7" if active else BG
        border = "#ECA3B0" if active else "#E7EAF0"
        self._round_rect(1, 1, width - 1, height - 1, 12 * s, fill=fill, outline=border, width=1)
        self._round_rect(12*s, 13*s, 48*s, 49*s, 10*s, fill="#FCE4EA" if self._enabled else "#ECEEF2", outline="")
        icon_color = ACCENT if self._enabled else "#A9B0BB"
        if self.kind == "output":
            self.create_arc(22*s, 22*s, 39*s, 41*s, start=0, extent=180, style="arc", outline=icon_color, width=2)
            for x in (22, 38):
                self.create_line(x*s, 31*s, x*s, 40*s, fill=icon_color, width=3, capstyle="round")
        elif self.kind == "music":
            self.create_text(30*s, 31*s, text="♫", fill=icon_color, font=("Segoe UI", 19))
        else:
            self.create_rectangle(21*s, 22*s, 39*s, 36*s, outline=icon_color, width=2)
            self.create_line(26*s, 41*s, 34*s, 41*s, fill=icon_color, width=2)
            self.create_line(30*s, 37*s, 30*s, 40*s, fill=icon_color, width=2)
        item = self.choices[self._index] if self._index >= 0 else None
        title = (item.summary or item.title) if item else self._placeholder
        available = max(10, width - 154*s)
        self.create_text(60*s, 20*s, text=self.caption, anchor="w", fill=MUTED, font=self._small_font)
        self.create_text(60*s, 41*s, text=self._fit(title, self._title_font, available),
                         anchor="w", fill=INK if self._enabled else "#98A0AD", font=self._title_font)
        self.create_text(width - 16*s, 32*s, text="変更  →" if self._enabled else "使用中",
                         anchor="e", fill=ACCENT if self._enabled else MUTED, font=self._small_font)

    def open_dialog(self, event=None):
        if not self._enabled:
            return "break"
        if self._dialog is not None:
            self._dialog.lift()
            return "break"
        self.focus_set()
        root = self.winfo_toplevel()
        dialog = self._dialog = tk.Toplevel(root)
        dialog.title(self.dialog_title)
        dialog.configure(bg=BG)
        dialog.transient(root)
        dialog.resizable(False, False)
        dialog.protocol("WM_DELETE_WINDOW", self.close_dialog)
        dialog.bind("<Escape>", lambda event: self.close_dialog())
        s = self.scale_factor
        width = min(round(500*s), root.winfo_screenwidth() - 60)
        height = min(round((210 + min(5, len(self.choices)) * 74)*s), root.winfo_screenheight() - 100)
        x = max(0, min(root.winfo_rootx() + (root.winfo_width() - width)//2, root.winfo_screenwidth() - width))
        y = max(0, min(root.winfo_rooty() + (root.winfo_height() - height)//2, root.winfo_screenheight() - height - 50))
        dialog.geometry(f"{width}x{height}+{x}+{y}")
        outer = tk.Frame(dialog, bg=BG, padx=20, pady=18)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text=self.dialog_title, font=(FONT, 17, "bold"), bg=BG, fg=INK).pack(anchor="w")
        tk.Label(outer, text="使いたいものをクリックして切り替え", font=(FONT, 9), bg=BG, fg=MUTED).pack(anchor="w", pady=(3, 13))
        search_box = tk.Frame(outer, bg="white", highlightbackground="#E0E4EC", highlightthickness=1)
        search_box.pack(fill="x", pady=(0, 12))
        tk.Label(search_box, text="検索", font=(FONT, 9), bg="white", fg=MUTED).pack(side="left", padx=(12, 8))
        query = tk.StringVar(dialog)
        search = tk.Entry(search_box, textvariable=query, font=(FONT, 11), relief="flat",
                          highlightthickness=0, bg="white", fg=INK, insertbackground=ACCENT)
        search.pack(side="left", fill="x", expand=True, padx=(0, 12), pady=9)
        search.bind("<FocusIn>", lambda event: search_box.configure(highlightbackground="#ECA3B0"))
        search.bind("<FocusOut>", lambda event: search_box.configure(highlightbackground="#E0E4EC"))
        pane = tk.Frame(outer, bg=BG)
        pane.pack(fill="both", expand=True)
        canvas = tk.Canvas(pane, bg=BG, highlightthickness=0, width=1)
        style = ttk.Style(self)
        style.layout("Picker.Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": 1, "sticky": "nswe"})
            ]})
        ])
        style.configure("Picker.Vertical.TScrollbar", troughcolor=BG, background="#CDD3DE",
                        bordercolor=BG, lightcolor="#CDD3DE", darkcolor="#CDD3DE", borderwidth=0,
                        arrowsize=8, width=8)
        style.map("Picker.Vertical.TScrollbar", background=[("active", "#B7BECA")])
        scrollbar = ttk.Scrollbar(pane, orient="vertical", command=canvas.yview, style="Picker.Vertical.TScrollbar")
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        rows = tk.Frame(canvas, bg=BG)
        window = canvas.create_window(0, 0, window=rows, anchor="nw")
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        rows.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))

        def scroll(event):
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
            return "break"

        canvas.bind("<MouseWheel>", scroll)
        shown_buttons = []

        def choose(choice):
            if choice not in self.choices:
                self.close_dialog()
                return
            self.current(self.choices.index(choice))
            self.close_dialog()
            if self.on_selected:
                self.on_selected()

        def render(*args):
            for child in rows.winfo_children():
                child.destroy()
            shown_buttons.clear()
            terms = query.get().casefold().split()
            for index, choice in enumerate(self.choices):
                haystack = f"{choice.title} {choice.subtitle} {choice.value}".casefold()
                if not all(term in haystack for term in terms):
                    continue
                selected = index == self._index
                outline = tk.Frame(rows, bg=ACCENT if selected else "#E5E8EE", padx=1, pady=1)
                outline.pack(fill="x", pady=(0, 8), padx=(0, 5))
                text = f"{'✓  ' if selected else ''}{choice.title}\n{choice.subtitle}"
                button = tk.Button(outline, text=text, font=(FONT, 10), fg=INK,
                                   bg="#FFF0F4" if selected else "white", activebackground="#FBE8EE",
                                   activeforeground=INK, relief="flat", bd=0, padx=13, pady=10,
                                   highlightthickness=1, highlightbackground="white", highlightcolor=ACCENT,
                                   anchor="w", justify="left", wraplength=width-110,
                                   cursor="hand2", command=lambda item=choice: choose(item))
                button.pack(fill="x")
                button.bind("<Return>", lambda event, b=button: b.invoke())
                button.bind("<MouseWheel>", scroll)
                shown_buttons.append(button)
            if not shown_buttons:
                tk.Label(rows, text="候補が見つかりません", font=(FONT, 11), bg=BG, fg=MUTED, pady=24).pack()
            canvas.yview_moveto(0)

        query.trace_add("write", render)
        search.bind("<Return>", lambda event: shown_buttons[0].invoke() if shown_buttons else None)
        search.bind("<Down>", lambda event: shown_buttons[0].focus_set() if shown_buttons else None)
        tk.Label(outer, text="Esc で閉じる", font=(FONT, 8), bg=BG, fg=MUTED).pack(anchor="e", pady=(10, 0))
        render()
        dialog.grab_set()
        search.focus_set()
        self._draw()
        return "break"

    def close_dialog(self):
        dialog, self._dialog = self._dialog, None
        if dialog is not None:
            try:
                dialog.grab_release()
                dialog.destroy()
                self.focus_set()
                self._draw()
            except tk.TclError:
                pass

    def destroy(self):
        self.close_dialog()
        super().destroy()
