"""The card "Mixer setups" of the page "Tools", tab "Mix": ready ones and the owner's own, set in the open project with one button."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from .. import setups

WAYS = setups.WAYS


class SetupsPage:
    def start_setups(self) -> None:
        self.setup_rows: list[dict] = []
        self.setup_file: dict | None = None              # {"path", "tracks"} of the project an own setup is taken from
        self.setup_name = tk.StringVar(self.root)

    def make_setups(self, row: ttk.Frame, button: Callable[..., ttk.Button]) -> None:
        def line() -> ttk.Frame:
            frame = ttk.Frame(row.master, style="Panel.TFrame")
            frame.pack(fill="x", before=row, pady=(self.px(6), 0))
            return frame

        both = line()
        for column, weight in enumerate((3, 2)):
            both.columnconfigure(column, weight=weight, uniform="setups")
        left, right = ttk.Frame(both, style="Panel.TFrame"), ttk.Frame(both, style="Panel.TFrame")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, self.px(8)))
        right.grid(row=0, column=1, sticky="nsew")
        self.setup_table = self.table(left, (("tool_col_setup", 130), ("tool_col_effects", 190)))
        self.setup_tracks = self.table(right, (("tool_col_tracks", 200),))
        self.setup_table.configure(height=7)
        self.setup_tracks.configure(height=7, selectmode="extended")
        self.setup_table.bind("<<TreeviewSelect>>", lambda _event: self.setup_chosen())
        how = line()
        ttk.Label(how, text=self.t("tool_how"), style="Panel.Grey.TLabel").pack(side="left", padx=(0, self.px(8)))
        self.way_list = ttk.Combobox(how, state="readonly", values=[self.t(f"tool_way_{way}") for way in WAYS])
        self.way_list.current(0)
        self.way_list.pack(side="left", fill="x", expand=True)
        self.setup_set = button("tool_setup_set", self.ask_setup)
        self.setup_delete = button("tool_setup_delete", self.delete_setup)

        own = ttk.Frame(row.master, style="Panel.TFrame")
        own.pack(fill="x", after=row, pady=(self.px(10), 0))
        self.label(own, self.t("tool_own_about"), style="Panel.Grey.TLabel").pack(fill="x", pady=(0, self.px(4)))
        make = ttk.Frame(own, style="Panel.TFrame")
        make.pack(fill="x")
        choose = ttk.Button(make, text=self.t("tool_own_file"), command=self.choose_setup_file)
        choose.pack(side="left", padx=(0, self.px(8)))
        self.own_track = ttk.Combobox(make, state="readonly", width=20)
        self.own_track.pack(side="left", padx=(0, self.px(8)))
        self.own_track.bind("<<ComboboxSelected>>", lambda _event: self.own_track_chosen())
        ttk.Label(make, text=self.t("col_name"), style="Panel.Grey.TLabel").pack(side="left", padx=(0, self.px(4)))
        ttk.Entry(make, textvariable=self.setup_name, width=16).pack(side="left", fill="x", expand=True, padx=(0, self.px(8)))
        self.own_save = ttk.Button(make, text=self.t("tool_own_save"), command=self.save_setup)
        self.own_save.pack(side="left")
        self.tool_buttons += [choose, self.own_save]
        self.fill_setup_list()

    def fill_setup_list(self, choose: str | None = None) -> None:
        try:
            self.setup_rows = setups.listing()
        except setups.SetupError as exc:
            self.setup_rows = []
            self.tool_failed("setups", {"code": exc.code})
        if "mix" not in self.banks:                      # the language was changed while a setup was saved
            return
        self.empty(self.setup_table)
        for row in self.setup_rows:
            words = self.t("tool_mine_mark", name=row["name"]) if row["own"] else row["name"]
            effects = ", ".join(effect["plugin"].removeprefix("Fruity ") for effect in row["effects"])
            self.setup_table.insert("", "end", iid=row["id"], values=(words, effects))
        if choose and self.setup_table.exists(choose):
            self.setup_table.selection_set(choose)
            self.setup_table.see(choose)

    def fill_setups(self) -> None:
        """Called by ``fill_tools``, after it has set every button."""
        places = {str(row["number"]): self.track_words(row) for row in self.setup_places()}
        shown = {iid: self.setup_tracks.item(iid, "values")[0] for iid in self.setup_tracks.get_children()}
        if shown != places:
            self.empty(self.setup_tracks)
            for number, words in places.items():
                self.setup_tracks.insert("", "end", iid=number, values=(words,))
        if not places:
            self.setup_set.configure(state="disabled")
        setup = self.setup_selected()
        if not setup or not setup["own"]:
            self.setup_delete.configure(state="disabled")
        values = tuple(self.track_words(row) for row in self.setup_file["tracks"]) if self.setup_file else ()
        if tuple(self.own_track.cget("values")) != values:
            self.own_track.set("")
            self.own_track.configure(values=values)
        if not values:
            self.own_save.configure(state="disabled")

    def setup_places(self) -> list[dict]:
        seen = self.tool_seen or {}
        return [row for row in (*seen.get("tracks", []), seen.get("master")) if row]

    def setup_selected(self) -> dict | None:
        chosen = self.setup_table.selection()
        return next((row for row in self.setup_rows if chosen and row["id"] == chosen[0]), None)

    def setup_chosen(self) -> None:
        setup = self.setup_selected()
        if setup:
            self.way_list.current(WAYS.index(setup["way"]))
            self.setup_delete.configure(state="normal" if setup["own"] and self.tool_run is None else "disabled")

    def _setup_says(self, state: str, key: str, **values: Any) -> None:
        self.tool_says["setups"] = [(state, key, values)]
        self.fill_tools()

    # -------- into the open project

    def ask_setup(self) -> None:
        setup, way = self.setup_selected(), WAYS[max(self.way_list.current(), 0)]
        wanted = set(self.setup_tracks.selection())
        tracks = [row for row in self.setup_places() if str(row["number"]) in wanted]
        free = (self.tool_seen or {}).get("free")
        if not setup or not tracks:
            return self._setup_says("look", "tool_setup_choose")
        if way != "tracks" and any(row["number"] == 0 for row in tracks):
            return self._setup_says("look", "tool_setup_master")
        free = setups.standing(setup, (self.tool_seen or {}).get("tracks", []), [row["number"] for row in tracks]) or free
        if way != "tracks" and not free:
            return self._setup_says("look", "tool_code_NO_FREE_INSERT")
        effects = ", ".join(effect["plugin"] for effect in setup["effects"])
        values = {"name": setup["name"], "effects": effects, "tracks": ", ".join(self.track_words(row) for row in tracks),
                  "free": self.track_words(free) if free else ""}
        if not self.agreed("tool_setup_ask_there" if way != "tracks" and free.get("standing") else f"tool_setup_ask_{way}", **values):
            return None

        def done(answer: dict) -> None:
            self.tool_seen = answer.get("seen")
            self.tool_says["setups"] = [("ok", "tool_setup_done", {"name": setup["name"]})]

        self.run_tool("setups", {"action": "setup_put", "session": self.tool_seen["session"], "setup": setup["id"], "way": way,
                                 "tracks": tracks, "free": free if way != "tracks" else None}, done)
        return None

    # -------- the owner's own

    def choose_setup_file(self) -> None:
        path = filedialog.askopenfilename(parent=self.root, title=self.t("tool_own_file"), filetypes=[("FL Studio", "*.flp")])
        if not path:
            return

        def done(answer: dict) -> None:
            self.setup_file = {"path": path, "tracks": answer["tracks"]}
            key = "tool_own_read" if answer["tracks"] else "tool_code_SETUP_EMPTY"
            self.tool_says["setups"] = [("plain", key, {"file": Path(path).name} if answer["tracks"] else {})]

        self.run_tool("setups", {"action": "setup_tracks", "file": path}, done)

    def own_track_chosen(self) -> None:
        if self.setup_file and not self.setup_name.get().strip():
            self.setup_name.set(self.setup_file["tracks"][self.own_track.current()]["name"])

    def save_setup(self) -> None:
        name, at = self.setup_name.get().strip(), self.own_track.current()
        if at < 0 or not name:
            return self._setup_says("look", "tool_own_choose")

        def done(answer: dict) -> None:
            self.fill_setup_list(answer["setup"])
            self.setup_name.set("")
            self.tool_says["setups"] = [("ok", "tool_own_saved", {"name": name})]
            if answer["key_removed"]:
                self.tool_says["setups"].append(("plain", "tool_own_key", {}))

        self.run_tool("setups", {"action": "setup_save", "file": self.setup_file["path"], "track": self.setup_file["tracks"][at]["number"],
                                 "effects": self.setup_file["tracks"][at]["effects"], "name": name, "way": WAYS[max(self.way_list.current(), 0)]}, done)
        return None

    def delete_setup(self) -> None:
        setup = self.setup_selected()
        if not setup or not setup["own"] or not messagebox.askyesno(
                self.t("confirm_title"), self.t("tool_setup_delete_ask", name=setup["name"]), default="no", parent=self.root):
            return
        try:
            setups.delete(setup["id"])
        except (setups.SetupError, OSError) as exc:
            self.tool_says["setups"] = []
            self.tool_failed("setups", {"code": getattr(exc, "code", "SETUP_UNREADABLE")})
            self.fill_tools()
            return
        self.fill_setup_list()
        self._setup_says("ok", "tool_setup_deleted", name=setup["name"])
