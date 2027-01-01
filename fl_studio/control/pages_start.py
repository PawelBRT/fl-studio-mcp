"""The pages Start, First steps, What the assistant did and Help me; a part of ``window.App``."""
from __future__ import annotations

import json
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

from .. import setup_steps
from . import history, theme

# (start, pitch row from the top, length) of the banner's piano roll, in sixteenths and rows
_ROLL = ((0, 6, 2), (2, 4, 2), (4, 3, 3), (7, 5, 1), (8, 2, 4), (12, 4, 2), (14, 1, 2), (0, 8, 4), (4, 9, 4), (8, 7, 4),
         (12, 8, 4))
_PERIODS = ("today", "week", "all")
_SENTENCES = ("say_mix", "say_loop", "say_kick", "say_continue")


class StartPages:
    # -------- start

    def make_start(self, page: ttk.Frame) -> None:
        self.banner = tk.Canvas(page, height=self.px(130), background=theme.PANEL2, highlightthickness=0)
        self.banner.pack(fill="x")
        self.banner.bind("<Configure>", lambda _event: self.draw_banner())
        lamps = ttk.Frame(page)
        lamps.pack(fill="x", pady=self.px(10))
        self.lamps = {}
        for index, name in enumerate(("fl", "link", "write")):
            box = ttk.Frame(lamps, style="Panel.TFrame", padding=self.px(10))
            box.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else self.px(8), 0))
            lamps.columnconfigure(index, weight=1, uniform="lamps")
            dot = tk.Canvas(box, width=self.px(14), height=self.px(14), background=theme.PANEL2, highlightthickness=0)
            dot.grid(row=0, column=0, padx=(0, self.px(8)))
            ttk.Label(box, text=self.t(f"lamp_{name}"), style="Panel.Bold.TLabel").grid(row=0, column=1, sticky="w")
            state = ttk.Label(box, style="Panel.Grey.TLabel", wraplength=self.px(150), justify="left")
            state.grid(row=1, column=1, sticky="w")
            self.lamps[name] = (dot, state)
        buttons = ttk.Frame(page)
        buttons.pack(fill="x")
        ttk.Button(buttons, text=self.t("refresh"), command=self.load_lamps).pack(side="left")
        ttk.Button(buttons, text=self.t("check_link"), command=self.load_status).pack(side="left", padx=self.px(8))
        self.label(page, self.t("link_note"), style="Dim.TLabel").pack(fill="x", pady=self.px(4))

        pause = ttk.Frame(page, style="Panel.TFrame", padding=self.px(12))
        pause.pack(fill="x", pady=self.px(6))
        self.pause_switch = theme.Switch(pause, self.toggle_pause, self.px)
        self.pause_switch.pack(side="left", padx=(0, self.px(12)))
        words = ttk.Frame(pause, style="Panel.TFrame")
        words.pack(side="left", fill="x", expand=True)
        ttk.Label(words, text=self.t("pause_title"), style="Panel.Bold.TLabel").pack(anchor="w")
        self.pause_state = self.label(words, "", style="Panel.Grey.TLabel")
        self.pause_state.pack(fill="x")

        card = ttk.Frame(page, style="Panel.TFrame", padding=self.px(12))
        card.pack(fill="x", pady=self.px(6))
        ttk.Label(card, text=self.t("next_title"), style="Panel.Bold.TLabel").pack(anchor="w")
        self.next_words = self.label(card, "", style="Panel.Grey.TLabel")
        self.next_words.pack(fill="x")
        self.next_button = ttk.Button(card)

        cards = ttk.Frame(page)
        cards.pack(fill="x", pady=self.px(6))
        for index, name in enumerate(name for name in self.PAGES if name != "start"):
            tile = theme.Card(cards, self.t(f"page_{name}"), self.t(f"about_{name}"), lambda n=name: self.show_page(n), self.px)
            tile.grid(row=index // 3, column=index % 3, sticky="nsew", padx=self.px(3), pady=self.px(3))
            cards.columnconfigure(index % 3, weight=1, uniform="cards")

        # the doctor's checks, shown once the connection was asked
        self.details = ttk.Frame(page)
        self.ready_label = self.label(self.details, "")
        self.ready_label.pack(fill="x", pady=self.px(6))
        self.step_label = self.label(self.details, "", style="Grey.TLabel")
        self.step_label.pack(fill="x", pady=(0, self.px(6)))
        self.checks = self.table(self.details, (("col_check", 140), ("col_result", 80), ("col_detail", 420)))
        self.fill_start()

    def draw_banner(self) -> None:
        canvas, width, height = self.banner, self.banner.winfo_width(), self.px(130)
        canvas.delete("all")
        first, last = (tuple(int(colour[at:at + 2], 16) for at in (1, 3, 5)) for colour in (theme.TILE, theme.PANEL2))
        step = self.px(6)
        for left in range(0, width, step):
            share = left / max(width, 1)
            colour = "#" + "".join(f"{round(a + (b - a) * share):02x}" for a, b in zip(first, last))
            canvas.create_rectangle(left, 0, left + step, height, fill=colour, outline=colour)
        unit, row = self.px(14), self.px(11)
        origin = width - 16 * unit - self.px(16)
        if origin > self.px(360):                    # no room: no notes, the words come first
            for start, pitch, length in _ROLL:
                canvas.create_rectangle(origin + start * unit, self.px(14) + pitch * row, origin + (start + length) * unit - 2,
                                        self.px(14) + pitch * row + row - 2, fill=theme.MAIN, outline=theme.MAIN)
        canvas.create_text(self.px(20), self.px(46), anchor="w", text=self.t("banner_title"), fill=theme.TEXT,
                           font=(theme.UI, 18, "bold"))
        room = (origin if origin > self.px(360) else width) - self.px(40)
        canvas.create_text(self.px(20), self.px(88), anchor="w", text=self.banner_words(), fill=theme.GREY,
                           font=(theme.UI, 11), width=max(room, self.px(200)))

    def writing(self) -> str:
        if self.latched:
            return "locked"
        if self.pause_value is None:
            return "unknown"
        if self.pause_value:
            return "paused"
        return "unknown" if self.latched is None else "allowed"

    def banner_words(self) -> str:
        fl = {True: "open", False: "closed", None: "unknown"}[self.fl_running]
        return f"{self.t('banner_fl_' + fl)} {self.t('banner_write_' + self.writing())}"

    def load_lamps(self) -> None:
        def done(found: tuple) -> None:
            self.fl_running, self.latched = found
            self.fill_start()

        self.background(lambda: (self.store.fl_open(), self.store.latched()), done)

    def fill_lamp(self, name: str, colour: str, words: str) -> None:
        dot, state = self.lamps[name]
        dot.delete("all")
        dot.create_oval(1, 1, self.px(13), self.px(13), fill=colour, outline=colour)
        state.configure(text=words)

    def fill_start(self) -> None:
        running = self.fl_running
        self.fill_lamp("fl", {True: theme.GREEN, False: theme.DIM, None: theme.DIM}[running],
                       self.t({True: "fl_open", False: "fl_closed", None: "unknown"}[running]))
        data = self.status_data
        answers = data["ready"].get("live_control") if data and data["ok"] else None
        self.fill_lamp("link", {True: theme.GREEN, False: theme.RED, None: theme.DIM}[answers],
                       self.t({True: "link_yes", False: "link_no", None: "link_not_asked"}[answers]))
        writing = self.writing()
        self.fill_lamp("write", {"allowed": theme.GREEN, "paused": theme.ORANGE, "locked": theme.RED, "unknown": theme.DIM}[writing],
                       self.t(f"write_{writing}"))
        self.pause_switch.set(self.pause_value)
        self.pause_state.configure(text=self.t("err_policy_unreadable" if self.pause_value is None else
                                               "pause_on" if self.pause_value else "pause_off"))
        self.draw_banner()
        self.fill_next()

    def next_step(self) -> tuple[str, str | None]:
        """(key of the sentence, where the button leads or None): the first that applies."""
        steps = self.steps_data
        if steps and any(row["done"] is False for row in steps["steps"]):
            return "next_steps", "first_steps"
        if self.latched:
            return "next_latched", "history"
        if self.pause_value:
            return "next_paused", "unpause"
        if self.client_data and not any(row["registered"] for row in self.client_data):
            return "next_assistant", "clients"
        if self.pause_value is None:
            return "err_policy_unreadable", None
        if steps is None or not self.client_data or self.latched is None:
            return "checking", None
        return "next_ready", None

    def fill_next(self) -> None:
        key, where = self.next_step()
        self.next_words.configure(text=self.t(key))
        if where is None:
            self.next_button.pack_forget()
            return
        if where == "unpause":
            self.next_button.configure(text=self.t("unpause"), command=self.toggle_pause)
        else:
            self.next_button.configure(text=self.t("go_to", page=self.t(f"page_{where}")), command=lambda: self.show_page(where))
        self.next_button.pack(anchor="w", pady=(self.px(6), 0))

    def toggle_pause(self) -> None:
        if self.pause_value is None:
            return
        self.guarded(lambda: self.store.set_pause(not self.pause_value))
        self.refresh_local()

    def load_status(self) -> None:
        self.say(self.t("checking"))

        def done(data: dict) -> None:
            self.say("")
            self.status_data = data
            self.fill_status(data)

        self.background(self.store.status, done)

    def fill_status(self, data: dict) -> None:
        self.status_data = data
        answers = {True: "yes", False: "no", None: "unknown"}
        lines = [f"{self.t('ready_' + key)}: {self.t(answers[value])}" for key, value in data["ready"].items()]
        self.ready_label.configure(text="\n".join(lines) if data["ok"] else self.t("status_failed", reason=data["next_step"]))
        self.step_label.configure(text=self.t("next_step", step=data["next_step"]) if data["ok"] else "")
        self.empty(self.checks)
        marks = {True: "check_ok", False: "check_missing", None: "unknown"}
        for row in data["checks"]:
            detail = row["detail"] + (f" -> {row['fix']}" if row["fix"] else "")
            self.checks.insert("", "end", values=(row["check"], self.t(marks[row["ok"]]), detail))
        self.details.pack(fill="x", pady=self.px(6))
        self.fill_start()

    # -------- first steps

    def make_first_steps(self, page: ttk.Frame) -> None:
        ttk.Button(page, text=self.t("refresh"), command=self.load_steps).pack(anchor="w")
        rows = ttk.Frame(page)
        rows.pack(fill="x", pady=self.px(6))
        rows.columnconfigure(1, weight=1)
        buttons = {"port": ("open_loopmidi", lambda: webbrowser.open(setup_steps.LOOPMIDI_URL)),
                   "bridge": ("install_bridge", self.install_bridge),
                   "assistants": ("go_assistants", lambda: self.show_page("clients"))}
        self.step_rows = {}
        for index, name in enumerate(setup_steps.STEPS):
            mark = ttk.Label(rows, text="?", width=3)
            mark.grid(row=index, column=0, sticky="n", pady=self.px(6))
            words = self.label(rows, self.t("checking"))
            words.grid(row=index, column=1, sticky="ew", pady=self.px(6))
            if name in buttons:
                key, command = buttons[name]
                ttk.Button(rows, text=self.t(key), command=command).grid(row=index, column=2, sticky="ne", pady=self.px(4))
            self.step_rows[name] = (mark, words)
        self.ffmpeg_label = self.label(page, "", style="Grey.TLabel")
        self.ffmpeg_label.pack(fill="x", pady=self.px(6))

    def load_steps(self) -> None:
        self.background(self.store.first_steps, self.fill_first_steps)

    def fill_first_steps(self, data: dict) -> None:
        self.steps_data = data
        marks = {True: ("✔", theme.GREEN), False: ("✘", theme.RED), None: ("?", theme.DIM)}
        for number, row in enumerate(data["steps"], 1):
            mark, words = self.step_rows[row["step"]]
            sign, colour = marks[row["done"]]
            mark.configure(text=sign, foreground=colour)
            words.configure(text=f"{number}. " + setup_steps.sentence(self.language, row["step"], row["done"], row["port"]))
        self.ffmpeg_label.configure(text=self.t("ffmpeg_found" if data["ffmpeg"] else "ffmpeg_missing"))
        self.fill_next()
        if self.choose_tab:
            self.choose_tab = False
            if setup_steps.needs_attention(data["steps"]) and self.page == "start":
                self.show_page("first_steps")

    def install_bridge(self) -> None:
        if not messagebox.askyesno(self.t("confirm_title"), self.t("confirm_bridge"), default="no", parent=self.root):
            return

        def done(changed: bool) -> None:
            self.say(self.t("bridge_installed" if changed else "bridge_current"))
            self.load_steps()
            if self.status_data:
                self.load_status()
            self.fill_changes(self.store.changes())

        self.say(self.t("working"))
        self.background(self.store.install_bridge, done, True)

    # -------- what the assistant did

    def make_history(self, page: ttk.Frame) -> None:
        top = ttk.Frame(page)
        top.pack(fill="x", pady=(0, self.px(6)))
        for period in _PERIODS:
            ttk.Radiobutton(top, text=self.t(f"period_{period}"), value=period, variable=self.period,
                            command=self.show_history).pack(side="left", padx=(0, self.px(10)))
        ttk.Checkbutton(top, text=self.t("show_everything"), variable=self.everything,
                        command=self.show_history).pack(side="left", padx=self.px(10))
        ttk.Button(top, text=self.t("refresh"), command=self.load_history).pack(side="right")
        self.detail = tk.Text(page, height=7, wrap="word", font=(theme.MONO, 9), highlightthickness=0, borderwidth=0,
                              padx=self.px(8), pady=self.px(6), state="disabled")
        self.detail.pack(side="bottom", fill="x", pady=(self.px(6), 0))
        self.done_table = self.table(page, (("col_time", 130), ("col_sentence", 330), ("col_outcome", 180)))
        self.done_table.bind("<<TreeviewSelect>>", lambda _event: self.show_detail())
        for result, colour in (("refused", theme.ORANGE), ("unclear", theme.RED)):
            self.done_table.tag_configure(result, foreground=colour)
        self.shown_rows: list[dict] = []
        self.show_history()

    def load_history(self) -> None:
        self.background(self.store.history, self.fill_history)

    def fill_history(self, rows: list[dict]) -> None:
        self.history_rows = rows
        self.show_history()

    def sentence(self, name: str) -> str:
        key = f"op_{name}"
        return self.t(key) if self.has_text(key) else name

    def show_history(self) -> None:
        self.shown_rows = history.select(self.history_rows, self.period.get(), self.everything.get())
        self.empty(self.done_table)
        for index, row in enumerate(self.shown_rows):
            when = row["time"].strftime("%Y-%m-%d %H:%M:%S") if row["time"] else ""
            self.done_table.insert("", "end", iid=str(index), tags=(row["result"],),
                                   values=(when, self.sentence(row["name"]) + (f" ({self.t('by_you')})" if row.get("owner") else ""),
                                           self.t(f"result_{row['result']}")))
        self.show_detail()

    def show_detail(self) -> None:
        selected = self.done_table.selection()
        words = ""
        if selected:
            row = self.shown_rows[int(selected[0])]
            words = "\n".join(part for part in (row["name"], row["code"], json.dumps(row["args"], ensure_ascii=False, indent=1))
                              if part)
        self.set_text(self.detail, words[:6000])

    # -------- help me

    def make_help(self, page: ttk.Frame) -> None:
        ttk.Label(page, text=self.t("report_title"), style="Bold.TLabel").pack(anchor="w")
        self.label(page, self.t("report_note"), style="Grey.TLabel").pack(fill="x")
        buttons = ttk.Frame(page)
        buttons.pack(fill="x", pady=self.px(6))
        ttk.Button(buttons, text=self.t("make_report"), command=self.make_report).pack(side="left")
        ttk.Button(buttons, text=self.t("copy"), command=lambda: self.copy(self.report_text.get("1.0", "end-1c"))).pack(
            side="left", padx=self.px(8))
        self.report_text = tk.Text(page, height=14, width=40, wrap="word", font=(theme.MONO, 9), highlightthickness=0,
                                   borderwidth=0, padx=self.px(8), pady=self.px(6), state="disabled")
        self.report_text.pack(fill="x")
        ttk.Label(page, text=self.t("say_title"), style="Bold.TLabel").pack(anchor="w", pady=(self.px(14), self.px(4)))
        for key in _SENTENCES:
            row = ttk.Frame(page, style="Panel.TFrame", padding=self.px(8))
            row.pack(fill="x", pady=self.px(2))
            ttk.Button(row, text=self.t("copy"), command=lambda k=key: self.copy(self.t(k))).pack(side="right")
            self.label(row, self.t(key), style="Panel.TLabel").pack(side="left", fill="x", expand=True)

    def make_report(self) -> None:
        self.say(self.t("working"))
        language, status = self.language, self.status_data

        def done(words: str) -> None:
            self.say("")
            self.set_text(self.report_text, words)

        self.background(lambda: self.store.report(language, status), done)

    def copy(self, words: str) -> None:
        if not words:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(words)
        self.say(self.t("copied"))
