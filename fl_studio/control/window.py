"""The tkinter window: the frame with the list of pages. All logic is in ``store``; slow work runs in threads and comes back
through a queue. The pages are in ``pages_*``, the look in ``theme``."""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk
from typing import Any, Callable

from .. import __version__, screen, setup_steps, updates
from . import store as st
from . import texts, theme
from .pages_knowledge import KnowledgePage
from .pages_manage import ManagePages
from .pages_saving import SavingPage
from .pages_start import StartPages
from .pages_tools import ToolsPage

PAGES = ("start", "tools", "first_steps", "history", "saving", "switches", "operations", "clients", "changes", "settings", "knowledge",
         "help")
SCROLLING = ("start", "first_steps", "saving", "switches", "settings", "help")   # the others scroll themselves
SUPPORT_URL = "https://github.com/PawelBRT/fl-studio-mcp#support-the-project"   # the page names the services, so older versions follow a change
CHECK_S, TICK_MS = 5.0, 250


class App(StartPages, ToolsPage, SavingPage, ManagePages, KnowledgePage):
    PAGES = PAGES

    def __init__(self, root: tk.Tk, store: st.Store, tray: Any = None, language: str | None = None, refresh: bool = True):
        self.leaving = False                         # the owner has agreed to close the window
        self.root, self.store, self.tray, self.live = root, store, tray, refresh
        self.language = language or store.language() or texts.system_language()
        self.jobs: queue.Queue = queue.Queue()
        self.writing_jobs: list[threading.Thread] = []
        self.status_data: dict | None = None
        self.client_data: list[dict] = []
        self.steps_data: dict | None = None
        self.history_rows: list[dict] = []
        self.fl_running: bool | None = None
        self.latched: bool | None = None
        self.pause_value: bool | None = None
        self.choose_tab = True                           # once, when the steps are first known
        self.current: tuple[str, str] | None = None      # ("c", chapter) or ("n", note)
        self.loaded: str | None = None                   # text of the note as read; None for a new one
        self.stamps: tuple | None = None
        self.settings_seen: tuple | None = None          # language and folders as they were at the last look
        self.next_check = 0.0
        self.page = "start"
        self.pages: dict[str, ttk.Frame] = {}
        self.scale = max(root.winfo_fpixels("1i") / 96, 1.0)
        theme.apply(root, self.px)
        self.language_var = tk.StringVar(root, self.language)
        self.screen_var = tk.BooleanVar(root, store.screen_on() and screen.hold(True))
        self.updates_var = tk.BooleanVar(root, store.updates_on())
        self.new_version: str | None = None
        self.next_update_look = 0.0
        self.period = tk.StringVar(root, "week")
        self.everything = tk.BooleanVar(root, False)
        width, height = min(self.px(1040), root.winfo_screenwidth()), min(self.px(700), root.winfo_screenheight() - self.px(60))
        root.geometry(f"{width}x{height}")
        root.minsize(min(self.px(900), width), min(self.px(600), height))
        root.report_callback_exception = lambda _type, value, _trace: self.fail(value)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind_all("<MouseWheel>", theme.wheel)
        root.bind_all("<FocusIn>", theme.focus)
        self.start_tools()
        self.body: ttk.Frame | None = None
        self.build()
        theme.dark_title(root)
        if refresh:
            self.refresh_all()
            self.tick()

    def t(self, key: str, **values: object) -> str:
        return texts.text(self.language, key, **values)

    def has_text(self, key: str) -> bool:
        return key in texts.TEXTS[self.language]

    def px(self, pixels: int) -> int:
        return round(pixels * self.scale)

    # -------- frame of the window

    def build(self) -> None:
        if self.body is not None:
            self.body.destroy()
        self.root.title(self.t("title"))
        self.body = ttk.Frame(self.root)
        self.body.pack(fill="both", expand=True)
        side = tk.Frame(self.body, background=theme.SIDE, width=self.px(220))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        self.message = ttk.Label(self.body, anchor="w", padding=(self.px(16), self.px(4)), style="Grey.TLabel")
        self.message.pack(side="bottom", fill="x")
        area = ttk.Frame(self.body)
        area.pack(side="left", fill="both", expand=True)

        name = tk.Label(side, text=self.t("title"), background=theme.SIDE, foreground=theme.TEXT, font=(theme.UI, 11, "bold"),
                        justify="left", anchor="w", wraplength=self.px(196))
        name.pack(fill="x", padx=self.px(12), pady=(self.px(12), 0))
        tk.Label(side, text=__version__, background=theme.SIDE, foreground=theme.DIM, font=(theme.MONO, 9),
                 anchor="w").pack(fill="x", padx=self.px(12), pady=(0, self.px(8)))
        self.update_button = ttk.Button(side, command=lambda: webbrowser.open(updates.PAGE))
        self.update_place = tk.Frame(side, background=theme.SIDE)
        self.update_place.pack(fill="x")
        languages = ttk.Frame(side, style="Side.TFrame", padding=self.px(10))
        languages.pack(side="bottom", fill="x")
        for code, label in (("en", "English"), ("pl", "Polski")):
            ttk.Radiobutton(languages, text=label, value=code, variable=self.language_var, style="Side.TRadiobutton",
                            command=lambda c=code: self.set_language(c)).pack(side="left", padx=(0, self.px(10)))
        more = ttk.Frame(side, style="Side.TFrame", padding=(self.px(10), 0))
        more.pack(side="bottom", fill="x")
        ttk.Checkbutton(more, text=self.t("screen_on"), variable=self.screen_var, style="Side.TCheckbutton",
                        command=self.toggle_screen).pack(anchor="w")
        ttk.Checkbutton(more, text=self.t("updates_on"), variable=self.updates_var, style="Side.TCheckbutton",
                        command=self.toggle_updates).pack(anchor="w")
        ttk.Button(more, text=self.t("support"), command=lambda: webbrowser.open(SUPPORT_URL)).pack(fill="x", pady=(self.px(8), 0))
        self.nav = {}
        for page in PAGES:
            row = tk.Frame(side, background=theme.SIDE, highlightthickness=1, highlightbackground=theme.SIDE,
                           highlightcolor=theme.MAIN)
            row.pack(fill="x", padx=self.px(4))
            bar = tk.Frame(row, background=theme.SIDE, width=self.px(3))
            bar.pack(side="left", fill="y")
            words = tk.Label(row, text=self.t(f"page_{page}"), background=theme.SIDE, foreground=theme.GREY, anchor="w",
                             padx=self.px(10), pady=self.px(4))
            words.pack(side="left", fill="x", expand=True)
            theme.clickable(row, lambda p=page: self.show_page(p))
            self.nav[page] = (row, bar, words)

        self.pages, frames = {}, {}
        for page in PAGES:
            outer = ttk.Frame(area)
            head = ttk.Frame(outer, padding=(self.px(16), self.px(12), self.px(16), self.px(8)))
            head.pack(fill="x")
            ttk.Label(head, text=self.t(f"page_{page}"), style="Title.TLabel").pack(anchor="w")
            self.label(head, self.t(f"about_{page}"), style="Grey.TLabel").pack(fill="x")
            if page in SCROLLING:
                scroll = theme.Scroll(outer)
                scroll.pack(fill="both", expand=True)
                content = ttk.Frame(scroll.inner, padding=(self.px(16), 0, self.px(16), self.px(12)))
                content.pack(fill="both", expand=True)
            else:
                content = ttk.Frame(outer, padding=(self.px(16), 0, self.px(16), self.px(4)))
                content.pack(fill="both", expand=True)
            self.pages[page], frames[page] = outer, content
        # the start page shows what the others know, so it is made last
        for page in PAGES[1:] + PAGES[:1]:
            getattr(self, f"make_{page}")(frames[page])
        self.show_page(self.page)
        self.fill_update()
        if self.tray:
            self.tray.set_labels(self.t("tray_open"), self.t("tray_quit"))

    def show_page(self, name: str) -> None:
        for page, frame in self.pages.items():
            chosen = page == name
            if chosen:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
            row, bar, words = self.nav[page]
            back = theme.RAISED if chosen else theme.SIDE
            row.configure(background=back, highlightbackground=back)
            bar.configure(background=theme.MAIN if chosen else back)
            words.configure(background=back, foreground=theme.TEXT if chosen else theme.GREY)
        self.page = name
        if self.live:
            if name == "start":
                self.load_lamps()
            elif name == "history":
                self.load_history()
            elif name == "saving":
                self.fill_saving()

    def set_language(self, language: str) -> None:
        if language == self.language:
            return
        if not self.may_leave():
            self.language_var.set(self.language)
            return
        self.language, self.current, self.loaded = language, None, None
        self.language_var.set(language)
        self.store.set_language(language)
        self.build()
        if self.steps_data:
            self.fill_first_steps(self.steps_data)
        self.refresh_local()
        if self.status_data:
            self.fill_status(self.status_data)
        self.fill_clients(self.client_data)

    def toggle_screen(self) -> None:
        """This thread lives as long as the window or its icon, and so does the wish."""
        on = self.screen_var.get()
        if not screen.hold(on):
            self.screen_var.set(False)
            self.say(self.t("screen_refused"))
            return
        if not self.guarded(lambda: self.store.set_screen_on(on)):       # not kept: back to what is on the disk
            self.screen_var.set(not on)
            screen.hold(not on)
            return
        self.say(self.t("screen_note" if on else "screen_off"))

    def toggle_updates(self) -> None:
        on = self.updates_var.get()
        if not self.guarded(lambda: self.store.set_updates_on(on)):
            self.updates_var.set(not on)
            return
        self.next_update_look = 0.0
        if not on:
            self.new_version = None
            self.fill_update()
        self.say(self.t("updates_note" if on else "updates_off"))

    def fill_update(self) -> None:
        """The button under the number of this version; there only when a newer one is out."""
        if self.new_version:
            self.update_button.configure(text=self.t("update_button", version=self.new_version))
            self.update_button.pack(fill="x", padx=self.px(12), pady=(0, self.px(8)), before=self.update_place)
        else:
            self.update_button.pack_forget()

    def check_updates(self) -> None:
        """Every hour at most; ``updates.look`` itself asks GitHub once a day. In a thread: no network must not stop the window."""
        if not self.updates_var.get() or time.monotonic() < self.next_update_look:
            return
        self.next_update_look = time.monotonic() + 3600

        def work() -> str | None:
            try:
                return updates.look(self.store.root)
            except Exception:  # noqa: BLE001 - a notice is never worth an error window
                return None

        def done(version: str | None) -> None:
            if not self.updates_var.get() or version == self.new_version:
                return
            self.new_version = version
            self.fill_update()
            if version and self.tray:
                self.tray.notify(self.t("title"), self.t("update_body", version=version))

        self.background(work, done)

    def check_settings(self) -> None:
        """An assistant changed the language or a folder on the user's word: seen here within seconds. Never while something is typed or runs."""
        now = (self.store.language(), st.load_settings(self.store.state))
        if now == self.settings_seen or self.tool_run is not None or self.unsaved():
            return
        before, self.settings_seen = self.settings_seen, now
        if before is None:
            return
        if now[0] and now[0] != self.language:
            self.set_language(now[0])
        if now[1] != before[1]:
            for name, variable in self.settings_vars.items():           # a value that is being typed stays
                if variable.get() == st.hide_home(before[1].get(name, "")):
                    variable.set(st.hide_home(now[1].get(name, "")))
            self.fill_changes(self.store.changes())

    def say(self, words: str) -> None:
        self.message.configure(text=words)

    def fail(self, exc: BaseException) -> None:
        """A short message, never a traceback."""
        if isinstance(exc, st.StoreError):
            words = self.t(f"err_{exc.code}") + (f"\n{exc.detail}" if exc.detail else "")
        else:
            self.store.log_error(exc)
            words = self.t("err_unexpected")
        self.say("")
        messagebox.showerror(self.t("error_title"), words, parent=self.root)

    def guarded(self, work: Callable[[], Any]) -> bool:
        try:
            work()
            return True
        except Exception as exc:  # noqa: BLE001 - shown as a message
            self.fail(exc)
            return False

    def background(self, work: Callable[[], Any], done: Callable[[Any], None], writes: bool = False) -> None:
        """``writes``: the program ends only after this work, so that no file stays half written."""
        def run() -> None:
            try:
                self.jobs.put((done, work(), None))
            except Exception as exc:  # noqa: BLE001 - handed to the window's thread
                self.jobs.put((done, None, exc))

        thread = threading.Thread(target=run, daemon=not writes)
        if writes:
            self.writing_jobs = [job for job in self.writing_jobs if job.is_alive()] + [thread]
        thread.start()

    def label(self, parent: tk.Misc, words: str, **options: Any) -> ttk.Label:
        """A label that wraps to the width it gets. It asks for no width of its own (one letter): a wish that changes with the
        wrapping moves its neighbours, they move it, and the window never comes to rest."""
        label = ttk.Label(parent, text=words, justify="left", width=1, **options)
        label.bind("<Configure>", lambda event: label.configure(wraplength=max(event.width - 4, self.px(100))))
        return label

    def table(self, parent: tk.Misc, columns: tuple[tuple[str, int], ...]) -> ttk.Treeview:
        holder = ttk.Frame(parent)
        holder.pack(fill="both", expand=True)
        tree = ttk.Treeview(holder, columns=[key for key, _width in columns], show="headings", selectmode="browse")
        for key, width in columns:
            tree.heading(key, text=self.t(key), anchor="w")
            tree.column(key, width=self.px(width), minwidth=self.px(50))
        bar = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        return tree

    @staticmethod
    def empty(tree: ttk.Treeview) -> None:
        tree.delete(*tree.get_children())

    @staticmethod
    def set_text(field: tk.Text, words: str) -> None:
        """Into a field the owner only reads."""
        field.configure(state="normal")
        field.delete("1.0", "end")
        field.insert("1.0", words)
        field.configure(state="disabled")

    # -------- refreshing, the tray and the life of the window

    def refresh_local(self) -> None:
        """Everything that is quick to read; typed settings and an edited note stay as they are."""
        def pause() -> None:
            self.pause_value = self.store.paused()
            self.fill_start()
            self.fill_tools()

        def switches() -> None:
            self.fill_switches({name: self.store.switch_on(name) for name in st.SWITCHES})

        def operations() -> None:
            try:
                disabled = st.disabled_operations(self.store.state)
            except st.PolicyUnreadable:
                disabled = None
            self.fill_operations(st.known_operations(), disabled)

        def rest() -> None:
            self.reload_knowledge()
            self.fill_changes(self.store.changes())
            if not any(variable.get() for variable in self.settings_vars.values()):
                self.fill_settings(st.load_settings(self.store.state))

        for part in (pause, switches, operations, rest):
            self.guarded(part)

    def refresh_all(self) -> None:
        self.refresh_local()
        self.load_steps()
        self.load_clients()

    def check_outside(self) -> None:
        stamps = self.store.stamps()
        if stamps == self.stamps:
            return
        self.stamps = stamps
        changes = self.store.outside_changes()
        if changes:
            if self.tray:
                what = ", ".join(change["what"] for change in changes)
                self.tray.notify(self.t("title"), self.t("outside_body", what=what))
            self.refresh_local()

    def tick(self) -> None:
        self.root.after(TICK_MS, self.tick)              # first: an open dialog or an error must not stop the checks
        while not self.jobs.empty():
            done, result, exc = self.jobs.get()
            if exc is None:
                done(result)
            else:
                self.fail(exc)
        while self.tray and not self.tray.events.empty():
            if self.tray.events.get() == "quit":
                self.quit()
                return
            self.show()
        request = self.store.control / "show.request"
        if request.exists():
            request.unlink(missing_ok=True)
            self.show()
        request = self.store.control / "quit.request"    # the installer asks; as safe as Quit
        if request.exists():
            request.unlink(missing_ok=True)
            self.quit()
            return
        if time.monotonic() >= self.next_check:
            self.next_check = time.monotonic() + CHECK_S
            self.check_outside()
            self.check_pads()
            self.check_settings()
            self.check_updates()

    def show(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        if self.live and self.page == "start":
            self.load_lamps()

    def close(self) -> None:
        if self.tray and self.tray.added:
            self.root.withdraw()
        else:
            self.quit()

    def quit(self) -> None:
        if not self.leaving:                         # asked once and before anything is stopped: the owner may stay
            if self.unsaved():
                self.show()
            if not self.may_leave():
                return
            self.leaving = True
        self.stop_tool()
        if any(job.is_alive() for job in self.writing_jobs):     # the lock file must not be free while something is written
            self.say(self.t("working"))
            self.root.after(TICK_MS, self.quit)
            return
        self.leave_tools()
        if self.tray:
            self.tray.stop()
        self.root.withdraw()                         # gone at once; closing hundreds of parts can take seconds
        self.root.destroy()
