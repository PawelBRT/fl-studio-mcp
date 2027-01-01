"""The page Tools: buttons for the owner, without an assistant; a part of ``window.App``. The work is in ``owner_tools``."""
from __future__ import annotations

import contextlib
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from .. import owner_tools, setups
from . import theme
from .pages_buttons import ButtonsPage
from .pages_setups import SetupsPage

BANKS = {"pads": ("buttons",), "sounds": ("find",), "mix": ("setups", "sidechain"), "check": ("check", "compare")}      # the tabs and their cards
BAR = "bar"                                              # answers of the row that every tab has
TOOLS = (BAR, *(name for names in BANKS.values() for name in names))
KINDS = ("instrument", "effect", "sample", "mine")
_COLOURS = {"ok": theme.GREEN, "look": theme.ORANGE, "bad": theme.RED, "plain": theme.GREY}


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


class ToolsPage(SetupsPage, ButtonsPage):
    def start_tools(self) -> None:
        """What survives a change of the language, so nothing here is a finished sentence."""
        self.tool_start: Callable[[dict], Any] = owner_tools.Run
        self.tool_run: Any = None                        # the one action that runs now
        self.tool_running = ""
        self.tool_says: dict[str, list[tuple[str, str, dict]]] = {name: [] for name in TOOLS}     # (state, key, values)
        self.tool_latch: str | None = None
        self.tool_bank = "pads"
        self.tool_seen: dict | None = None               # the project as read for the sidechain lists
        self.tool_ducked: set[tuple] = set()             # what was set up here: once more would add a second compressor
        self.tool_pack: dict | None = None               # the files of the blind comparison
        self.tool_chosen: str | None = None
        self.tool_found: dict | None = None              # {"what", "rows", "total"}
        self.tool_heard: str | None = None               # the folder of the sound one hears
        self.start_setups()
        self.start_buttons()
        self.find_words, self.find_fit = tk.StringVar(self.root), tk.BooleanVar(self.root, False)

    # -------- the page

    def make_tools(self, page: ttk.Frame) -> None:
        self.tool_answers, self.tool_buttons, self.banks = {}, [], {}
        tabs = tk.Frame(page, background=theme.BG)
        tabs.pack(fill="x")
        self.bank_tabs = {}
        for name in BANKS:
            self.bank_tabs[name] = theme.Tab(tabs, self.t(f"tool_bank_{name}"), lambda x=name: self.show_bank(x), self.px)
            self.bank_tabs[name].pack(side="left")
        bar = ttk.Frame(page)
        bar.pack(fill="x", pady=(self.px(8), 0))
        for key, command in (("tool_read", self.read_tracks), ("tool_save_now", self.ask_save)):
            made = ttk.Button(bar, text=self.t(key), command=command)
            made.pack(side="left", padx=(0, self.px(8)))
            self.tool_buttons.append(made)
        self.tool_stop = ttk.Button(bar, text=self.t("tool_stop"), command=self.stop_tool)
        self.tool_stop.pack(side="left", padx=(0, self.px(8)))
        self.tool_answers[BAR] = ttk.Frame(bar)
        self.tool_answers[BAR].pack(side="left", fill="x", expand=True)
        self.tool_pause = self.label(page, "", style="Grey.TLabel")
        self.latch_card = ttk.Frame(page, style="Panel.TFrame", padding=self.px(12))
        self.label(self.latch_card, self.t("tool_latched"), style="Panel.TLabel").pack(fill="x")
        self.latch_button = ttk.Button(self.latch_card, text=self.t("tool_looked"), command=self.clear_latch)
        self.latch_button.pack(anchor="w", pady=(self.px(6), 0))
        self.bank_area = ttk.Frame(page)
        self.bank_area.pack(fill="both", expand=True, pady=(self.px(8), 0))
        self.show_bank(self.tool_bank)

    def show_bank(self, name: str) -> None:
        """A tab is built when it is first opened: hundreds of small windows at once are slow."""
        if name not in self.banks:
            self.banks[name] = ttk.Frame(self.bank_area) if name == "sounds" else theme.Scroll(self.bank_area)      # the list of sounds takes the room there is
            getattr(self, f"make_bank_{name}")(getattr(self.banks[name], "inner", self.banks[name]))
        for other, frame in self.banks.items():
            if other != name:
                frame.pack_forget()
        self.banks[name].pack(fill="both", expand=True)
        for other, tab in self.bank_tabs.items():
            tab.set(other == name)
        self.tool_bank = name
        self.fill_tools()

    def tool_card(self, parent: ttk.Frame, name: str, grow: bool = False) -> tuple[ttk.Frame, Callable[..., ttk.Button]]:
        """(its row of buttons, a function that puts a button there)"""
        card = ttk.Frame(parent, style="Panel.TFrame", padding=self.px(12))
        card.pack(fill="both" if grow else "x", expand=grow, pady=(0, self.px(8)))
        ttk.Label(card, text=self.t(f"tool_{name}"), style="Panel.Bold.TLabel").pack(anchor="w")
        self.label(card, self.t(f"tool_{name}_about"), style="Panel.Grey.TLabel").pack(fill="x")
        row = ttk.Frame(card, style="Panel.TFrame")
        row.pack(fill="x", pady=(self.px(6), 0))
        self.tool_answers[name] = ttk.Frame(card, style="Panel.TFrame")
        self.tool_answers[name].pack(fill="x")

        def button(key: str, command: Callable[[], None]) -> ttk.Button:
            made = ttk.Button(row, text=self.t(key), command=command)
            made.pack(side="left", padx=(0, self.px(8)))
            self.tool_buttons.append(made)
            return made

        return row, button

    def make_bank_pads(self, page: ttk.Frame) -> None:
        self.make_pads(page)

    def make_bank_sounds(self, page: ttk.Frame) -> None:
        self.make_find(*self.tool_card(page, "find", grow=True))

    def make_bank_mix(self, page: ttk.Frame) -> None:
        self.make_setups(*self.tool_card(page, "setups"))
        row, button = self.tool_card(page, "sidechain")
        self.tool_set = button("tool_sidechain_set", self.ask_sidechain)
        lists = ttk.Frame(row.master, style="Panel.TFrame")
        lists.pack(fill="x", before=row, pady=(self.px(6), 0))
        self.duck_list, self.under_list, self.strength_list = (
            ttk.Combobox(lists, state="readonly", width=24), ttk.Combobox(lists, state="readonly", width=24),
            ttk.Combobox(lists, state="readonly", width=12, values=(self.t("tool_strong"), self.t("tool_light"))))
        self.strength_list.current(0)
        for column, (key, field) in enumerate((("tool_duck", self.duck_list), ("tool_under", self.under_list),
                                               ("tool_strength", self.strength_list))):
            ttk.Label(lists, text=self.t(key), style="Panel.Grey.TLabel").grid(row=0, column=column, sticky="w")
            field.grid(row=1, column=column, sticky="ew", padx=(0, self.px(8)))
            lists.columnconfigure(column, weight=1)

    def make_bank_check(self, page: ttk.Frame) -> None:
        row, button = self.tool_card(page, "check")
        button("tool_check_song", self.ask_check_song)
        button("tool_check_file", self.ask_check_file)
        self.tool_copy = ttk.Button(row, text=self.t("copy"), command=self.copy_check)
        self.tool_copy.pack(side="left")
        _row, button = self.tool_card(page, "compare")
        button("tool_compare_choose", self.ask_compare)
        self.pack_row = ttk.Frame(self.tool_answers["compare"].master, style="Panel.TFrame")
        self.pack_row.pack(fill="x", before=self.tool_answers["compare"])

    def make_find(self, row: ttk.Frame, button: Callable[..., ttk.Button]) -> None:
        """Above the row of buttons: what to look for and the list; in it: hear, where to, put in."""
        ask = ttk.Frame(row.master, style="Panel.TFrame")
        ask.pack(fill="x", before=row, pady=(self.px(6), 0))
        self.kind_list = ttk.Combobox(ask, state="readonly", width=14, values=[self.t(f"tool_kind_{kind}") for kind in KINDS])
        self.kind_list.current(KINDS.index(self.tool_found["what"]) if self.tool_found else 0)
        self.kind_list.pack(side="left", padx=(0, self.px(8)))
        self.kind_list.bind("<<ComboboxSelected>>", lambda _event: self.kind_chosen())
        words = ttk.Entry(ask, textvariable=self.find_words)
        words.pack(side="left", fill="x", expand=True, padx=(0, self.px(8)))
        words.bind("<Return>", lambda _event: self.search_sounds())
        search = ttk.Button(ask, text=self.t("tool_search"), command=self.search_sounds)
        search.pack(side="left")
        self.tool_buttons.append(search)
        holder = ttk.Frame(row.master, style="Panel.TFrame")
        holder.pack(fill="both", expand=True, before=row, pady=(self.px(6), 0))
        self.found_table = self.table(holder, (("col_name", 220), ("tool_col_from", 100), ("tool_col_more", 165), ("tool_col_bpm", 55)))
        self.found_table.configure(height=4)                    # and all the room that is left
        self.found_table.bind("<Double-1>", lambda _event: self.hear_sound())
        self.found_table.bind("<<TreeviewSelect>>", lambda _event: self.sound_buttons())
        where = ttk.Frame(row.master, style="Panel.TFrame")
        where.pack(fill="x", before=row, pady=(self.px(6), 0))
        ttk.Label(where, text=self.t("tool_where"), style="Panel.Grey.TLabel").pack(side="left", padx=(0, self.px(8)))
        self.where_list = ttk.Combobox(where, state="readonly", width=28)
        self.where_list.pack(side="left", padx=(0, self.px(8)))
        ttk.Checkbutton(where, text=self.t("tool_fit"), variable=self.find_fit, style="Panel.TCheckbutton").pack(side="left")
        self.tool_hear = button("tool_hear", self.hear_sound)
        ttk.Button(row, text=self.t("tool_silence"), command=self.silence).pack(side="left", padx=(0, self.px(8)))
        self.tool_insert = button("tool_insert", self.ask_insert)
        mine = self.tool_found is not None and self.tool_found["what"] == "mine"
        self.tool_mine = button("tool_mine_drop" if mine else "tool_mine_keep", self.keep_sound)
        self.fill_found()

    def fill_found(self) -> None:
        self.empty(self.found_table)
        for index, row in enumerate(self.tool_found["rows"] if self.tool_found else []):
            bpm = f"{row['bpm']:g}" if row["bpm"] else ""
            self.found_table.insert("", "end", iid=str(index), values=(row["name"], row["from"], row["more"].split("/")[-1], bpm))

    def places_for_sound(self) -> list[dict]:
        seen = self.tool_seen or {}
        return [row for row in (seen.get("free"), *seen.get("tracks", []), seen.get("master")) if row]

    def fill_tools(self) -> None:
        """The row on top and every tab that was built."""
        busy = self.tool_run is not None
        if self.pause_value:
            self.tool_pause.configure(text=self.t("tool_paused"))
            self.tool_pause.pack(fill="x", before=self.bank_area, pady=(self.px(6), 0))
        else:
            self.tool_pause.pack_forget()
        if self.tool_latch:
            self.latch_card.pack(fill="x", before=self.bank_area, pady=(self.px(8), 0))
        else:
            self.latch_card.pack_forget()
        for button in (*self.tool_buttons, self.latch_button):
            button.configure(state="disabled" if busy else "normal")
        self.tool_stop.configure(state="normal" if self.tool_running in ("check_song", "press") else "disabled")
        for name in self.banks:
            getattr(self, f"fill_bank_{name}")()
        for name, frame in self.tool_answers.items():
            back = "" if name in (BAR, "buttons") else "Panel."
            for child in frame.winfo_children():
                child.destroy()
            for state, key, values in self.tool_says[name]:
                mark = {"ok": "✔ ", "look": "! ", "bad": "! "}.get(state, "")
                row = self.label(frame, mark + self.tool_words(key, values), style=f"{back}TLabel", foreground=_COLOURS[state])
                row.pack(fill="x", pady=(self.px(4), 0))

    def fill_bank_pads(self) -> None:
        self.fill_pads()

    def fill_bank_sounds(self) -> None:
        places = [self.track_words(row) for row in self.places_for_sound()]
        if tuple(self.where_list.cget("values")) != tuple(places):
            self.where_list.set("")
            self.where_list.configure(values=places)
        self.sound_buttons()

    def fill_bank_mix(self) -> None:
        tracks = [self.track_words(row) for row in (self.tool_seen or {}).get("tracks", [])]
        for field in (self.duck_list, self.under_list):
            if tuple(field.cget("values")) != tuple(tracks):
                field.set("")
                field.configure(values=tracks)
        if not tracks:
            self.tool_set.configure(state="disabled")
        self.fill_setups()

    def fill_bank_check(self) -> None:
        self.tool_copy.configure(state="normal" if any(key.startswith("mark_") for _s, key, _v in self.tool_says["check"]) else "disabled")
        self.fill_pack()

    def fill_pack(self) -> None:
        for child in self.pack_row.winfo_children():
            child.destroy()
        if not self.tool_pack:
            return
        top = ttk.Frame(self.pack_row, style="Panel.TFrame")
        top.pack(fill="x", pady=(self.px(6), 0))
        for letter in self.tool_pack["letters"]:
            ttk.Button(top, text=f"▶ {letter}", width=4, command=lambda x=letter: self.play(x)).pack(side="left", padx=(0, self.px(4)))
        ttk.Button(top, text=self.t("tool_silence"), command=self.silence).pack(side="left", padx=self.px(8))
        if self.tool_chosen:
            return
        best = ttk.Frame(self.pack_row, style="Panel.TFrame")
        best.pack(fill="x", pady=(self.px(6), 0))
        ttk.Label(best, text=self.t("tool_best"), style="Panel.Grey.TLabel").pack(side="left", padx=(0, self.px(8)))
        for letter in self.tool_pack["letters"]:
            ttk.Button(best, text=letter, width=4, command=lambda x=letter: self.choose(x)).pack(side="left", padx=(0, self.px(4)))

    def tool_words(self, key: str, values: dict) -> str:
        if key == "tool_place":
            issue = f"issue_{values['issue']}"
            what = self.t(issue) if self.has_text(issue) else values["issue"]
            return self.t(key, start=clock(values["start_s"]), end=clock(values["end_s"]), what=what)
        return self.t(key, **values)

    @staticmethod
    def track_words(row: dict) -> str:
        return f"{row['number']}: {row['name']}"

    # -------- one action at a time, in its own process

    def run_tool(self, name: str, request: dict, done: Callable[[dict], None], sound: str = "") -> None:
        """``name``: the card that shows the answer; ``done`` gets only a good answer. ``sound``: the name of what is put in."""
        free = (self.tool_seen or {}).get("free")
        if self.tool_run is not None:
            return

        def finished(answer: dict) -> None:
            action, self.tool_run, self.tool_running = self.tool_running, None, ""
            self.tool_says[name] = []
            self.tool_latch = answer.get("latch_id") or self.tool_latch
            if answer.get("ok"):
                done(answer)
                if request["action"] in ("insert", "setup_put", "sidechain", "save"):
                    self.remember(request, answer, sound, free)
            else:
                self.tool_failed(name, answer, action)
            if answer.get("write_mode_left_on"):
                self.tool_says[name].append(("bad", "tool_mode_left", {}))
            self.fill_tools()

        try:
            self.tool_run = self.tool_start(request)
        except OSError as exc:
            self.fail(exc)
            return
        self.tool_running = request["action"]
        self.tool_says[name] = [("plain", "tool_playing" if request["action"] == "check_song" else "working", {})]
        self.fill_tools()
        self.background(self.tool_run.result, finished, True)

    def tool_failed(self, name: str, answer: dict, action: str = "") -> None:
        code, latched = str(answer.get("code")), answer.get("latch_id")
        if answer.get("done"):
            self.tool_says[name].append(("bad", "tool_part", {}))
        if answer.get("step"):
            self.tool_says[name].append(("look", "tool_button_step", {"step": answer["step"], "steps": answer["steps"]}))
        changes = action in ("sidechain", "save", "insert", "setup_put", "press")      # a check of the song changes only the playback
        doubt = (answer.get("outcome") == "unknown" or bool(latched and code != "WRITES_LATCHED")
                 or changes and (answer.get("outcome") == "applied" or code in ("NO_ANSWER", "UNEXPECTED"))
                 or action == "check_song" and code in ("NO_ANSWER", "UNEXPECTED"))
        key = f"tool_code_{code}"
        if self.has_text(key):
            self.tool_says[name].append(("plain" if code == "STOPPED" else "look", key, {}))
        elif not doubt:
            self.tool_says[name].append(("look", "tool_refused", {"code": code}))
        if doubt:
            self.tool_says[name].append(("bad", "tool_unclear", {}))

    def stop_tool(self) -> None:
        if self.tool_run is not None and self.tool_running in ("check_song", "press"):
            self.tool_run.stop()

    def leave_tools(self) -> None:
        """The window ends: a song that is being checked is stopped, the copies of the comparison go."""
        self.stop_tool()
        self.drop_pack()
        self.drop_heard()

    def clear_latch(self) -> None:
        def done(_answer: dict) -> None:
            self.tool_latch = None
            self.tool_says[BAR] = [("ok", "tool_unlocked", {})]
            self.load_lamps()

        if self.tool_latch and messagebox.askyesno(self.t("confirm_title"), self.t("tool_looked_ask"), default="no", parent=self.root):
            self.run_tool(BAR, {"action": "acknowledge", "latch_id": self.tool_latch}, done)

    def look_first(self, name: str, then: Callable[[dict], None]) -> None:
        def done(seen: dict) -> None:
            self.fill_tools()
            self.root.after_idle(lambda: self.guarded(lambda: then(seen)))

        self.run_tool(name, {"action": "look"}, done)

    def agreed(self, key: str, **values: object) -> bool:
        return messagebox.askokcancel(self.t("confirm_title"), self.t(key, **values), default="cancel", parent=self.root)

    # -------- check my song

    def ask_check_song(self) -> None:
        def then(seen: dict) -> None:
            code = "NOT_STOPPED" if seen["playing"] else None if seen["song_mode"] else "NOT_SONG_MODE"
            if code or not seen["seconds"]:
                self.tool_failed("check", {"code": code or "EMPTY_SONG"})
                self.fill_tools()
            elif self.agreed("tool_check_ask", file=seen["file"] or "?", time=clock(seen["seconds"])):
                self.run_tool("check", {"action": "check_song", "session": seen["session"]}, self.show_check)

        self.look_first("check", then)

    def ask_check_file(self) -> None:
        path = filedialog.askopenfilename(parent=self.root, title=self.t("tool_check_file"), filetypes=[("WAV", "*.wav")])
        if path:
            self.run_tool("check", {"action": "check_file", "path": path}, self.show_check)

    def show_check(self, answer: dict) -> None:
        self.tool_says["check"] = [(row["state"], f"mark_{row['key']}", row["values"]) for row in answer["rows"]]
        self.tool_says["check"] += [("plain", "tool_place", row) for row in answer["places"]]

    def copy_check(self) -> None:
        self.copy("\n".join(self.tool_words(key, values) for _state, key, values in self.tool_says["check"]))

    # -------- blind comparison

    def ask_compare(self) -> None:
        paths = filedialog.askopenfilenames(parent=self.root, title=self.t("tool_compare_choose"), filetypes=[("WAV", "*.wav")])
        if not paths:
            return
        if not 2 <= len(paths) <= 8:
            self.tool_says["compare"] = [("look", "tool_two_to_eight", {})]
            self.fill_tools()
            return
        self.drop_pack()

        def done(answer: dict) -> None:
            self.tool_pack, self.tool_chosen = answer, None
            self.tool_says["compare"] = [("plain", "tool_listen", {})]

        self.run_tool("compare", {"action": "compare", "paths": list(paths)}, done)

    def play(self, letter: str) -> None:
        self.play_file(Path(self.tool_pack["folder"]) / f"{letter}.wav")

    def play_file(self, path: Path) -> None:
        import winsound
        try:
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except RuntimeError:
            self.say(self.t("tool_no_sound"))

    @staticmethod
    def silence() -> None:
        with contextlib.suppress(ImportError, RuntimeError):
            import winsound
            winsound.PlaySound(None, 0)

    def choose(self, letter: str) -> None:
        names = owner_tools.names(self.tool_pack["folder"])
        self.tool_chosen = letter
        self.tool_says["compare"] = [("ok" if x == letter else "plain", "tool_chosen" if x == letter else "tool_other",
                                      {"letter": x, "name": name}) for x, name in names.items()]
        self.fill_tools()

    def drop_pack(self) -> None:
        if self.tool_pack:
            self.silence()
            owner_tools.forget(self.tool_pack["folder"])
        self.tool_pack = self.tool_chosen = None

    # -------- find a sound

    def sound_buttons(self) -> None:
        """What can be done with the chosen sound; without a choice the buttons say what is missing."""
        rows = self.tool_found["rows"] if self.tool_found else []
        chosen = self.found_table.selection()
        kinds = {rows[int(chosen[0])]["what"]} if chosen and rows else {row["what"] for row in rows}
        for button, possible in ((self.tool_insert, bool(rows and self.where_list.cget("values"))), (self.tool_hear, "sample" in kinds),
                                 (self.tool_mine, bool(rows))):
            button.configure(state="normal" if possible and self.tool_run is None else "disabled")

    def show_sounds(self, what: str, rows: list[dict], total: int) -> None:
        self.tool_found = {"what": what, "rows": rows, "total": total}
        if "sounds" in self.banks:                       # the language may have been changed during a search
            self.tool_mine.configure(text=self.t("tool_mine_drop" if what == "mine" else "tool_mine_keep"))
            self.fill_found()

    def kind_chosen(self) -> None:
        if KINDS[self.kind_list.current()] == "mine":
            self.search_sounds()

    def my_sounds(self, words: str) -> None:
        try:
            rows = setups.sounds()
        except setups.SetupError as exc:
            self.tool_says["find"] = []
            self.tool_failed("find", {"code": exc.code})
        else:
            shown = [row for row in rows if all(word in f"{row['name']} {row['from']} {row['more']}".casefold()
                                                for word in words.casefold().split())]
            self.show_sounds("mine", shown, len(rows))
            self.tool_says["find"] = [("plain", "tool_found", {"shown": len(shown), "total": len(rows)}) if rows else ("plain", "tool_mine_none", {})]
        self.fill_tools()

    def keep_sound(self) -> None:
        """Into the owner's list, or out of it when that list is shown."""
        row = self.chosen_sound()
        if not row or self.tool_run is not None:
            return
        drop = self.tool_found["what"] == "mine"
        try:
            setups.keep_sound(row, not drop)
        except (setups.SetupError, OSError) as exc:
            self.tool_says["find"] = []
            self.tool_failed("find", {"code": getattr(exc, "code", "SOUNDS_UNREADABLE")})
            self.fill_tools()
            return
        if drop:
            self.my_sounds(self.find_words.get())
        self.tool_says["find"] = [("ok", "tool_mine_dropped" if drop else "tool_mine_kept", {"name": row["name"]})]
        self.fill_tools()

    def search_sounds(self) -> None:
        what, words = KINDS[max(self.kind_list.current(), 0)], self.find_words.get().strip()
        if what == "mine":
            self.my_sounds(words)
            return
        if not words:
            self.tool_says["find"] = [("look", "tool_give_words", {})]
            self.fill_tools()
            return

        def done(answer: dict) -> None:
            self.show_sounds(what, [{**row, "what": what} for row in answer["rows"]], answer["total"])
            self.tool_says["find"] = [("plain", "tool_found", {"shown": len(answer["rows"]), "total": answer["total"]})]
            if answer["rows"] and what != "sample":
                self.tool_says["find"].append(("plain", "tool_not_heard", {}))

        self.run_tool("find", {"action": "find", "what": what, "words": words}, done)

    def chosen_sound(self) -> dict | None:
        chosen = self.found_table.selection()
        if chosen and self.tool_found:
            return self.tool_found["rows"][int(chosen[0])]
        self.tool_says["find"] = [("look", "tool_choose_sound", {})]
        self.fill_tools()
        return None

    def hear_sound(self) -> None:
        if self.tool_run is not None or not self.tool_found:
            return
        row = self.chosen_sound()
        if not row or row["what"] != "sample":
            return

        def done(answer: dict) -> None:
            self.drop_heard()
            self.tool_heard = answer["folder"]
            self.play_file(Path(answer["folder"]) / "sound.wav")
            self.tool_says["find"] = [("plain", "tool_hearing", {"name": row["name"]})]

        self.run_tool("find", {"action": "hear", "id": row["id"]}, done)

    def drop_heard(self) -> None:
        if self.tool_heard:
            self.silence()
            owner_tools.forget(self.tool_heard)
        self.tool_heard = None

    def ask_insert(self) -> None:
        row, places, where = self.chosen_sound(), self.places_for_sound(), self.where_list.current()
        if not row:
            return
        if where < 0:
            self.tool_says["find"] = [("look", "tool_choose_track", {})]
            self.fill_tools()
            return
        what, track = row["what"], places[where]
        fit = what == "sample" and bool(self.find_fit.get())
        values = {"name": row["name"], "track": self.track_words(track)}
        whole = f"{row['name']} ({row['from']}, {row['more'].split('/')[-1]})"            # names repeat from pack to pack
        if not self.agreed("tool_insert_effect_ask" if what == "effect" else "tool_insert_ask", **{**values, "name": whole}):
            return

        def done(answer: dict) -> None:
            self.tool_seen = answer.get("seen")          # without it: read again before the next one
            self.tool_says["find"] = [("ok", "tool_inserted_effect" if what == "effect" else "tool_inserted", values)]

        self.run_tool("find", {"action": "insert", "session": self.tool_seen["session"], "what": what, "id": row["id"], "fit": fit,
                               "track": track["number"], "track_name": track["name"]}, done, row["name"])

    # -------- sidechain and a new version

    def read_tracks(self) -> None:
        def done(seen: dict) -> None:
            self.tool_seen = seen
            self.tool_says[BAR] = [("plain", "tool_tracks_read", {"file": seen["file"] or "?"})]

        self.run_tool(BAR, {"action": "look"}, done)

    def ask_sidechain(self) -> None:
        seen, duck, under = self.tool_seen, self.duck_list.current(), self.under_list.current()
        if not seen or duck < 0 or under < 0 or duck == under:
            self.tool_says["sidechain"] = [("look", "tool_two_tracks", {})]
            self.fill_tools()
            return
        track, source = seen["tracks"][duck], seen["tracks"][under]
        pair = (seen["session"], source["number"], track["number"])
        if pair in self.tool_ducked:
            self.tool_says["sidechain"] = [("look", "tool_already", {})]
            self.fill_tools()
            return
        if not self.agreed("tool_sidechain_ask", track=self.track_words(track), source=self.track_words(source),
                           strength=self.strength_list.get()):
            return
        request = {"action": "sidechain", "session": seen["session"], "source": source["number"], "track": track["number"],
                   "strength": ("strong", "light")[max(self.strength_list.current(), 0)], "source_name": source["name"],
                   "track_name": track["name"]}
        values = {"track": self.track_words(track), "source": self.track_words(source)}

        def done(_answer: dict) -> None:
            self.tool_ducked.add(pair)
            self.tool_says["sidechain"] = [("ok", "tool_sidechain_done", values)]

        self.run_tool("sidechain", request, done)

    def ask_save(self) -> None:
        def then(seen: dict) -> None:
            if self.agreed("tool_save_ask", file=seen["file"] or "?"):
                self.run_tool(BAR, {"action": "save", "session": seen["session"]}, done)

        def done(answer: dict) -> None:
            name = answer.get("saved_as")
            self.tool_says[BAR] = [("ok", "tool_saved", {"file": name}) if name else ("look", "tool_saved_unseen", {})]

        self.look_first(BAR, then)
