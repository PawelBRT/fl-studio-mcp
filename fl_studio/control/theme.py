"""The dark look: colours, fonts, every ttk style and the few widgets ttk does not have. The only place that styles."""
from __future__ import annotations

import contextlib
import ctypes
import tkinter as tk
from tkinter import font, ttk
from typing import Callable

BG, SIDE, PANEL, PANEL2, RAISED, HOVER, LINE = "#060708", "#0b0c0e", "#111315", "#16181a", "#242627", "#2e3032", "#22252b"
TEXT, GREY, DIM, MAIN, TILE = "#ffffff", "#b5bbbf", "#8d92a5", "#b58cff", "#231a4d"
GREEN, ORANGE, RED = "#2ed47a", "#ffa23a", "#ec5c53"
PADS = {"sound": MAIN, "setup": "#4aa8ff", "sidechain": "#ff7ac0", "mix": "#2fd0c8", "save": GREY, "set": "#2fd0c8", "loudness": "#2fd0c8", "form": "#ffd166", "fade": "#2fd0c8", "curve": "#b48cff", "lay": "#ffd166"}      # the light of a pad: what it does
BACKGROUNDS = (BG, SIDE, PANEL, PANEL2, RAISED, HOVER, LINE, TILE, GREEN, ORANGE, *PADS.values())      # what a widget may be filled with
UI, MONO = "Segoe UI", "Consolas"


def apply(root: tk.Tk, px: Callable[[int], int]) -> None:
    """Before any widget is made: the option database reaches only widgets made after it."""
    for name, family, size in (("TkDefaultFont", UI, 10), ("TkTextFont", UI, 10), ("TkHeadingFont", UI, 10),
                               ("TkMenuFont", UI, 10), ("TkFixedFont", MONO, 10)):
        font.nametofont(name, root=root).configure(family=family, size=size)
    root.configure(background=BG)
    for pattern, value in (("background", BG), ("foreground", TEXT), ("activeBackground", RAISED), ("activeForeground", TEXT),
                           ("selectBackground", TILE), ("selectForeground", TEXT), ("insertBackground", TEXT),
                           ("highlightBackground", BG), ("highlightColor", MAIN), ("disabledForeground", DIM),
                           ("Entry.background", PANEL2), ("Listbox.background", PANEL2), ("Text.background", PANEL),
                           ("Menu.background", PANEL2), ("TCombobox*Listbox.background", PANEL2),
                           ("TCombobox*Listbox.foreground", TEXT), ("TCombobox*Listbox.selectBackground", TILE),
                           ("TCombobox*Listbox.selectForeground", TEXT)):
        root.option_add(f"*{pattern}", value)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=TEXT, fieldbackground=PANEL2, bordercolor=LINE, lightcolor=LINE,
                    darkcolor=LINE, troughcolor=BG, insertcolor=TEXT, selectbackground=TILE, selectforeground=TEXT,
                    focuscolor=MAIN, font="TkDefaultFont")
    for prefix, back in (("", BG), ("Panel.", PANEL2), ("Side.", SIDE)):
        style.configure(f"{prefix}TFrame", background=back)
        style.configure(f"{prefix}TLabel", background=back, foreground=TEXT)
        style.configure(f"{prefix}Grey.TLabel", background=back, foreground=GREY)
        style.configure(f"{prefix}Dim.TLabel", background=back, foreground=DIM, font=(UI, 9))
        style.configure(f"{prefix}Mono.TLabel", background=back, foreground=DIM, font=(MONO, 8))
        style.configure(f"{prefix}Bold.TLabel", background=back, font=(UI, 11, "bold"))
    style.configure("Title.TLabel", font=(UI, 15, "bold"))
    style.configure("TButton", background=RAISED, foreground=TEXT, padding=(px(10), px(3)))
    style.map("TButton", background=[("disabled", PANEL), ("pressed", TILE), ("active", HOVER)],
              foreground=[("disabled", DIM)], bordercolor=[("focus", MAIN)])
    for name in ("TEntry", "TCombobox"):
        style.configure(name, fieldbackground=PANEL2, foreground=TEXT, arrowcolor=GREY, background=RAISED, padding=px(3))
        style.map(name, fieldbackground=[("readonly", PANEL2)], foreground=[("readonly", TEXT)],
                  selectbackground=[("readonly", PANEL2)], bordercolor=[("focus", MAIN)],
                  background=[("active", HOVER), ("readonly", RAISED)])
    for name, back in (("TCheckbutton", BG), ("TRadiobutton", BG), ("Panel.TRadiobutton", PANEL), ("Side.TRadiobutton", SIDE), ("Side.TCheckbutton", SIDE),
                       ("Panel.TCheckbutton", PANEL2)):
        style.configure(name, background=back, foreground=TEXT, indicatorbackground=PANEL2, indicatorforeground=MAIN)
        style.map(name, background=[("active", back)], indicatorbackground=[("pressed", TILE), ("active", RAISED)],
                  foreground=[("focus", MAIN)])
    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    style.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                    rowheight=font.nametofont("TkDefaultFont", root=root).metrics("linespace") + px(8))
    style.map("Treeview", background=[("selected", TILE)], foreground=[("selected", TEXT)])
    style.configure("Treeview.Heading", background=RAISED, foreground=GREY, relief="flat", padding=px(4))
    style.map("Treeview.Heading", background=[("active", HOVER)])
    for name in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        style.configure(name, background=RAISED, troughcolor=PANEL, arrowcolor=GREY, gripcount=0)
        style.map(name, background=[("disabled", PANEL), ("active", HOVER)])
    style.configure("TPanedwindow", background=BG)
    style.configure("Sash", sashthickness=px(8), lightcolor=BG, darkcolor=BG, bordercolor=BG)


def dark_title(window: tk.Tk) -> None:
    with contextlib.suppress(Exception):             # an older Windows keeps its light title bar
        window.update_idletasks()
        handle = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 20, ctypes.byref(value), ctypes.sizeof(value))


def clickable(widget: tk.Misc, command: Callable[[], None]) -> None:
    """The whole widget and its children take a click; Tab reaches it, Enter and Space press it."""
    def bind(part: tk.Misc) -> None:
        part.bind("<Button-1>", lambda _event: command())
        for child in part.winfo_children():
            bind(child)

    bind(widget)
    widget.configure(takefocus=True, cursor="hand2")
    for key in ("<Return>", "<KP_Enter>", "<space>"):
        widget.bind(key, lambda _event: command())


class Card(tk.Frame):
    def __init__(self, parent: tk.Misc, title: str, words: str, command: Callable[[], None], px: Callable[[int], int]):
        super().__init__(parent, background=PANEL2, highlightthickness=1, highlightbackground=LINE, highlightcolor=MAIN,
                         padx=px(12), pady=px(10))
        tk.Label(self, text=title, background=PANEL2, foreground=TEXT, font=(UI, 11, "bold"), anchor="w").pack(fill="x")
        body = tk.Label(self, text=words, background=PANEL2, foreground=GREY, anchor="w", justify="left", width=1)
        body.pack(fill="x")
        body.bind("<Configure>", lambda event: body.configure(wraplength=max(event.width - 4, px(100))))
        clickable(self, command)


class Pad(tk.Frame):
    """A large button like on a controller: a light, a name (up to three lines) and one line below that says what it does or did."""
    EDGES = {"run": MAIN, "ok": GREEN, "bad": ORANGE}

    def __init__(self, parent: tk.Misc, title: str, colour: str, command: Callable[[], None], px: Callable[[int], int]):
        super().__init__(parent, background=RAISED, width=px(60), height=px(102), highlightthickness=2, highlightbackground=LINE,
                         highlightcolor=TEXT)
        self.pack_propagate(False)
        self.colour, self.command, self.enabled = colour, command, True
        self.light = tk.Frame(self, background=colour, height=px(5))
        self.light.pack(fill="x")
        self.words = tk.Label(self, background=RAISED, foreground=GREY, font=(UI, 9), anchor="w", padx=px(8), pady=px(4))
        self.words.pack(side="bottom", fill="x")
        self.title = tk.Label(self, text=title, background=RAISED, foreground=TEXT, font=(UI, 10, "bold"), anchor="nw", justify="left",
                              padx=px(8), pady=px(6), width=1)
        self.title.pack(fill="both", expand=True)
        self.title.bind("<Configure>", lambda event: self.title.configure(wraplength=max(event.width - 2 * px(8), px(60))))
        clickable(self, self.press)
        self.bind("<Enter>", lambda _event: self.fill(HOVER if self.enabled else RAISED))
        self.bind("<Leave>", lambda event: self.inside(event) or self.fill(RAISED))

    def inside(self, event: tk.Event) -> bool:
        """The pointer went from the edge onto the name, not away."""
        under = self.winfo_containing(event.x_root, event.y_root)
        return under is self or under in (self.light, self.words, self.title)

    def fill(self, colour: str) -> None:
        for part in (self, self.words, self.title):
            part.configure(background=colour)

    def press(self) -> None:
        if self.enabled:
            self.command()

    def set(self, state: str, words: str, enabled: bool) -> None:
        """``state``: run, ok, bad or nothing; the words say the same, for those who do not see the colour."""
        self.enabled = enabled
        self.light.configure(background=self.EDGES.get(state, self.colour))
        self.configure(highlightbackground=self.EDGES.get(state, LINE), cursor="hand2" if enabled else "arrow")
        self.title.configure(foreground=TEXT if enabled or state == "run" else DIM)
        self.words.configure(text=words)


class Tab(tk.Frame):
    """The name of a part of a page, with a line under the one that is shown."""

    def __init__(self, parent: tk.Misc, title: str, command: Callable[[], None], px: Callable[[int], int]):
        super().__init__(parent, background=BG, highlightthickness=1, highlightbackground=BG, highlightcolor=MAIN)
        self.title = tk.Label(self, text=title, background=BG, font=(UI, 11, "bold"), padx=px(12), pady=px(5))
        self.title.pack()
        self.line = tk.Frame(self, height=px(3))
        self.line.pack(fill="x")
        clickable(self, command)
        self.set(False)

    def set(self, chosen: bool) -> None:
        self.title.configure(foreground=TEXT if chosen else GREY)
        self.line.configure(background=MAIN if chosen else BG)


class Switch(tk.Canvas):
    """A large on/off switch; ``value`` None shows it dead."""

    def __init__(self, parent: tk.Misc, command: Callable[[], None], px: Callable[[int], int], background: str = PANEL2):
        self.width, self.height = px(68), px(34)
        super().__init__(parent, width=self.width, height=self.height, background=background, highlightthickness=1,
                         highlightbackground=background, highlightcolor=MAIN)
        self.value: bool | None = None
        clickable(self, command)
        self.set(None)

    def set(self, value: bool | None) -> None:
        self.value = value
        w, h, edge = self.width, self.height, max(self.height // 9, 2)
        fill = ORANGE if value else RAISED
        self.delete("all")
        self.create_oval(1, 1, h, h, fill=fill, outline=fill)
        self.create_oval(w - h, 1, w - 1, h, fill=fill, outline=fill)
        self.create_rectangle(h // 2, 1, w - h // 2, h, fill=fill, outline=fill)
        left = w - h + edge if value else edge
        knob = DIM if value is None else TEXT
        self.create_oval(left, edge, left + h - 2 * edge, h - edge, fill=knob, outline=knob)


class Scroll(tk.Frame):
    """A page longer than the window: put the content into ``inner``. Placed, not drawn on a canvas: a canvas that is not
    shown gives its window the wished and the set width in turn, and labels that wrap then never come to rest."""

    def __init__(self, parent: tk.Misc):
        super().__init__(parent, background=BG)
        self.top = 0
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.scroll)
        self.bar.pack(side="right", fill="y")
        self.view = tk.Frame(self, background=BG)
        self.view.pack(side="left", fill="both", expand=True)
        self.inner = ttk.Frame(self.view)
        self.inner.place(x=0, y=0, relwidth=1)
        for part in (self.view, self.inner):
            part.bind("<Configure>", lambda _event: self.move(self.top))

    def move(self, top: int) -> None:
        whole, seen = max(self.inner.winfo_reqheight(), 1), max(self.view.winfo_height(), 1)
        top = max(0, min(top, whole - seen))
        if top != self.top:
            self.top = top
            self.inner.place_configure(y=-top)
        self.bar.set(top / whole, min((top + seen) / whole, 1.0))

    def scroll(self, kind: str, amount: str, unit: str = "") -> None:
        if kind == "moveto":
            self.move(round(float(amount) * self.inner.winfo_reqheight()))
        else:
            step = self.view.winfo_height() * 9 // 10 if unit == "pages" else 40
            self.move(self.top + int(amount) * step)

    def wheel(self, delta: int) -> None:
        self.move(self.top - round(delta / 120 * 60))

    def show(self, widget: tk.Misc) -> None:
        """Brings a widget that got the keyboard into view."""
        at, height = widget.winfo_rooty() - self.inner.winfo_rooty(), widget.winfo_height()
        if at < self.top:
            self.move(at - 10)
        elif at + height > self.top + self.view.winfo_height():
            self.move(at + height - self.view.winfo_height() + 10)


def _page_of(widget: object) -> Scroll | None:
    while isinstance(widget, tk.Misc) and not isinstance(widget, Scroll):
        widget = widget.master
    return widget if isinstance(widget, Scroll) else None


def focus(event: tk.Event) -> None:
    page = _page_of(event.widget)
    if page is not None and event.widget is not page:
        page.show(event.widget)


def wheel(event: tk.Event) -> None:
    """One handler for the whole window: the page under the pointer scrolls, lists and texts scroll themselves."""
    widget = event.widget
    if not isinstance(widget, tk.Misc) or widget.winfo_class() in ("Treeview", "Text", "Listbox", "TCombobox"):
        return
    page = _page_of(widget)
    if page is not None:
        page.wheel(event.delta)
