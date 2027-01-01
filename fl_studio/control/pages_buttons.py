"""The tab "Pads" of the page "Tools": ready ones, and own ones made of what was done on the page, for every project."""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from .. import my_buttons, setups
from . import theme

KEPT = 20                                                # of what was done here
A_ROW = 4


class ButtonsPage:
    def start_buttons(self) -> None:
        self.tool_done: list[dict] = []                  # {"request", "made", "name"}, see my_buttons.from_done
        self.button_name = tk.StringVar(self.root)
        self.pad_pressed = ""                            # the pad that shows how its work goes
        self.pad_delete = False                          # own pads are now deleted by a click, not pressed
        self.pads_seen = self.pads_stamp()

    def make_pads(self, page: ttk.Frame) -> None:
        self.label(page, self.t("tool_buttons_about"), style="Grey.TLabel").pack(fill="x", pady=(0, self.px(6)))
        self.tool_answers["buttons"] = ttk.Frame(page)
        self.tool_answers["buttons"].pack(fill="x", pady=(0, self.px(6)))
        ttk.Label(page, text=self.t("tool_pads_ready"), style="Bold.TLabel").pack(anchor="w")
        ready = self.pad_grid(page)
        self.ready_pads = {}
        for at, short in enumerate(my_buttons.READY):
            name = my_buttons.PREFIX + short
            self.ready_pads[name] = self.pad(ready, at, name, my_buttons.READY[short])
        self.ready_pads[my_buttons.GROUP] = self.pad(ready, len(my_buttons.READY), my_buttons.GROUP, [{"do": "setup"}])
        head = ttk.Frame(page)
        head.pack(fill="x", pady=(self.px(8), 0))
        ttk.Label(head, text=self.t("tool_button_mine"), style="Bold.TLabel").pack(side="left")
        self.pad_switch = ttk.Button(head, command=self.switch_delete)
        self.pad_switch.pack(side="right", padx=(0, self.px(8)))
        self.button_grid = self.pad_grid(page)
        self.new_pad = None                              # the part below the pads, once it was opened
        self.pad_page = page
        self.fill_button_grid()

    def pad_grid(self, page: ttk.Frame) -> ttk.Frame:
        grid = ttk.Frame(page)
        grid.pack(fill="x", pady=(self.px(6), 0))
        for column in range(A_ROW):
            grid.columnconfigure(column, weight=1, uniform="pads")
        return grid

    def pad(self, grid: ttk.Frame, at: int, name: str, steps: list[dict], by: str = "") -> theme.Pad:
        kinds = {step["do"] for step in steps}
        kinds = kinds - {"save"} or kinds
        kind = kinds.pop() if len(kinds) == 1 else "mix"
        kind = "mix" if kind in ("set", "loudness") and len(steps) > 1 else kind
        made = theme.Pad(grid, self.button_words(name), theme.PADS[kind], lambda: self.pad_clicked(name), self.px)
        made.about = self.t("tool_pad_about", kind=self.t(f"tool_pad_{kind}"), steps=len(steps)) if len(steps) > 1 else self.t(f"tool_pad_{kind}")
        if by == "assistant":
            made.about = self.t("tool_pad_by", about=made.about)
        self.place_pad(made, at)
        return made

    def place_pad(self, pad: theme.Pad, at: int) -> None:
        pad.grid(row=at // A_ROW, column=at % A_ROW, sticky="ew", padx=(0, self.px(8)), pady=(0, self.px(8)))

    def pads_stamp(self) -> tuple:
        """Changes when somebody else, the assistant or another window, made or took away a pad or a setup."""
        found = []
        for folder in (setups.ROOT / my_buttons.FOLDER, setups.ROOT / setups.FOLDERS[setups.OWN] / "Effects"):
            try:
                found.append(tuple(sorted((entry.name, entry.stat().st_mtime_ns) for entry in os.scandir(folder))))
            except OSError:
                found.append(())
        return tuple(found)

    def check_pads(self) -> None:
        """Called every few seconds: new pads appear without a restart, never while one is being pressed."""
        if self.tool_run is not None or not self.banks:
            return
        now = self.pads_stamp()
        if now == self.pads_seen:
            return
        self.pads_seen = now
        if "pads" in self.banks:
            self.fill_button_grid()
        if "mix" in self.banks:
            chosen = self.setup_table.selection()
            self.fill_setup_list(chosen[0] if chosen else None)
        self.fill_tools()

    def fill_button_grid(self) -> None:
        for child in self.button_grid.winfo_children():
            child.destroy()
        rows = my_buttons.listing()
        self.own_pads = {row["name"]: self.pad(self.button_grid, at, row["name"], row["steps"], row.get("by", "")) for at, row in enumerate(rows)}
        self.pad_delete = self.pad_delete and bool(rows)
        self.pad_new = theme.Pad(self.button_grid, self.t("tool_pad_new"), theme.RAISED, self.open_new_pad, self.px)
        self.place_pad(self.pad_new, len(rows))

    def pad_clicked(self, name: str) -> None:
        if self.pad_delete and name in self.own_pads:
            self.drop_button(name)
        elif name == my_buttons.GROUP:
            self.press_group()
        else:
            self.press_button(name)

    def switch_delete(self) -> None:
        self.pad_delete = not self.pad_delete
        self.fill_tools()

    def open_new_pad(self) -> None:
        """Opens the part in which a pad is made, or closes it."""
        if self.new_pad is not None and self.new_pad.winfo_manager():
            self.new_pad.pack_forget()
            return
        if self.new_pad is None:
            self.make_new_pad()
        self.new_pad.pack(fill="x", pady=(self.px(4), self.px(8)))
        self.root.update_idletasks()                     # so that its height is known
        self.banks["pads"].move(self.banks["pads"].inner.winfo_reqheight())

    def make_new_pad(self) -> None:
        own = self.new_pad = ttk.Frame(self.pad_page, style="Panel.TFrame", padding=self.px(12))
        self.label(own, self.t("tool_button_new"), style="Panel.Grey.TLabel").pack(fill="x", pady=(0, self.px(4)))
        holder = ttk.Frame(own, style="Panel.TFrame")
        holder.pack(fill="x")
        self.steps_table = self.table(holder, (("tool_col_done", 500),))
        self.steps_table.configure(height=4, selectmode="extended")
        make = ttk.Frame(own, style="Panel.TFrame")
        make.pack(fill="x", pady=(self.px(6), 0))
        ttk.Label(make, text=self.t("col_name"), style="Panel.Grey.TLabel").pack(side="left", padx=(0, self.px(4)))
        ttk.Entry(make, textvariable=self.button_name, width=20).pack(side="left", fill="x", expand=True, padx=(0, self.px(8)))
        self.button_make = ttk.Button(make, text=self.t("tool_button_make"), command=self.make_button)
        self.button_make.pack(side="left")
        self.tool_buttons.append(self.button_make)
        self.fill_done()
        self.fill_tools()

    def fill_done(self) -> None:
        if "pads" not in self.banks or self.new_pad is None:
            return
        self.empty(self.steps_table)
        for at, row in enumerate(self.tool_done):
            self.steps_table.insert("", "end", iid=str(at), values=(self.step_words(my_buttons.from_done([row])[0], {}),))

    def pad_state(self, name: str) -> str:
        """Only the pad pressed last shows how it went, and only as long as its answer is on the page."""
        said = self.tool_says["buttons"]
        if name != self.pad_pressed or not said:
            return ""
        if said[0][1] == "working":
            return "run"
        return "ok" if said[0][0] == "ok" else "" if said[0][0] == "plain" else "bad"

    def fill_pads(self) -> None:
        """Called by ``fill_tools``, after it has set every button."""
        free = self.tool_run is None
        for name, pad in (*self.ready_pads.items(), *self.own_pads.items()):
            state = self.pad_state(name)
            delete = self.pad_delete and name in self.own_pads
            pad.set(state, self.t("tool_pad_delete") if delete else self.t(f"tool_pad_{state}") if state else pad.about, free)
        self.pad_new.set("", "", free)
        self.pad_switch.configure(text=self.t("tool_pads_done" if self.pad_delete else "tool_pads_delete"),
                                  state="normal" if free and self.own_pads else "disabled")
        if self.new_pad is not None and not self.tool_done:
            self.button_make.configure(state="disabled")

    def remember(self, request: dict, answer: dict, name: str, free: dict | None) -> None:
        """After a change that went well: it can become a step. ``free``: the free track as it was before."""
        made = None
        if request["action"] == "setup_put":
            made = (answer.get("track") or {}).get("number")
        elif request["action"] == "insert" and free and free["number"] == request["track"]:
            made = free["number"]
        self.tool_done = [*self.tool_done, {"request": request, "made": made, "name": name}][-KEPT:]
        self.fill_done()

    # -------- in words

    def button_words(self, name: str) -> str:
        return self.t(f"tool_ready_{name.removeprefix(my_buttons.PREFIX)}") if name.startswith(my_buttons.PREFIX) else name

    def part_words(self, name: str) -> str:
        return self.t(f"tool_part_{name.removeprefix(my_buttons.ROLE)}") if name.startswith(my_buttons.ROLE) else name

    def pattern_words(self, name: str) -> str:
        return self.t("tool_part_rest") if name == my_buttons.ROLE + "rest" else self.part_words(name)

    def place_words(self, ref: dict, places: dict) -> str:
        if "name" in ref:
            return self.track_words(places[ref["name"]]) if ref["name"] in places else self.part_words(ref["name"])
        if "made" in ref:
            return self.t("tool_place_made", step=ref["made"] + 1)
        return self.t("tool_place_free") if "free" in ref else "Master"

    def step_words(self, step: dict, places: dict, rows: list[dict] | None = None) -> str:
        """``rows``: the tracks of the open project, to say what is there already."""
        def words(ref: dict) -> str:
            return self.place_words(ref, places)
        if step["do"] == "sound":
            what = step["name"] if step["id"].startswith(("loopcloud:", "splice:")) else step["id"].replace("\\", "/").rpartition("/")[2]      # what goes in
            fit = " " + self.t("tool_step_fit") if step["fit"] else ""
            return self.t("tool_step_sound", name=what, track=words(step["track"])) + fit
        if step["do"] == "setup":
            if rows is not None and all("name" in ref for ref in step["tracks"]):
                name, known = step["setup"].partition("/")[2], [places[ref["name"]] for ref in step["tracks"]]
                plan = my_buttons.setup_plan(step, rows, known)
                if plan["there"]:
                    return self.t("tool_step_use", name=name, there=self.track_words(plan["there"]), tracks=", ".join(map(self.track_words, known)))
                if not plan["tracks"]:
                    return self.t("tool_step_there", name=name, tracks=", ".join(map(self.track_words, known)))
                if step.get("plain"):
                    return self.t("tool_step_plain", name=name, tracks=", ".join(map(self.track_words, known)))
                if step["way"] == "tracks":
                    return self.t("tool_step_tracks", name=name, tracks=", ".join(map(self.track_words, plan["tracks"])))
            return self.t(f"tool_step_{step['way']}", name=step["setup"].partition("/")[2], tracks=", ".join(map(words, step["tracks"])))
        if step["do"] == "sidechain":
            return self.t("tool_step_sidechain", track=words(step["track"]), source=words(step["source"]),
                          strength=self.t(f"tool_{step['strength']}"))
        if step["do"] == "set":
            return self.t(f"tool_step_{step['what']}", track=words(step["track"]), value=f"{step['value']:+.1f}" if step["what"] == "level_db" else f"{step['value'] * 100:+.0f}")
        if step["do"] == "form":
            return self.t("tool_step_form", value=", ".join(f"{row['name']} {row['bars']}" for row in step["sections"]), bars=sum(row["bars"] for row in step["sections"]))
        if step["do"] == "fade":
            return self.t("tool_step_fade", track=words(step["track"]), up=step["in"], down=step["out"])
        if step["do"] == "lay":
            return self.t("tool_step_lay", value="; ".join(f"{row['name']} {row['bars']}: {', '.join(map(self.pattern_words, row['patterns']))}" for row in step["sections"]))
        if step["do"] == "curve":
            (kind, value), = step["at"].items()
            return self.t("tool_step_curve", what=self.t(f"tool_curve_{step['of']}"), track=words(step["track"]),
                          where=self.t(f"tool_at_{kind}", value=value, bars=step["bars"])) + ("" if step["repeat"] == "once" else " " + self.t(f"tool_every_{step['repeat']}"))
        return self.t("tool_step_loudness", value=f"{step['lufs']:g}") if step["do"] == "loudness" else self.t("tool_step_save")

    # -------- make and delete

    def _buttons_say(self, state: str, key: str, **values: Any) -> None:
        self.pad_pressed = ""
        self.tool_says["buttons"] = [(state, key, values)]
        self.fill_tools()

    def _buttons_failed(self, exc: setups.SetupError, pad: str = "") -> None:
        self.pad_pressed = pad
        self.tool_says["buttons"] = []
        self.tool_failed("buttons", {"code": exc.code})
        self.fill_tools()

    def make_button(self) -> None:
        name = self.button_name.get().strip()
        chosen = sorted(int(at) for at in self.steps_table.selection()) or range(len(self.tool_done))
        if not name or not self.tool_done:
            self._buttons_say("look", "tool_button_give_name")
            return
        try:
            my_buttons.save(name, my_buttons.from_done([self.tool_done[at] for at in chosen]))
        except setups.SetupError as exc:
            self._buttons_failed(exc)
            return
        self.button_name.set("")
        self.fill_button_grid()
        self.open_new_pad()                              # closes it
        self._buttons_say("ok", "tool_button_made", name=name)

    def drop_button(self, name: str) -> None:
        sha = next((row["sha"] for row in my_buttons.listing() if row["name"] == name), "")
        if not messagebox.askyesno(self.t("confirm_title"), self.t("tool_button_delete_ask", name=name), default="no", parent=self.root):
            return
        try:
            my_buttons.delete(name, sha)
        except setups.SetupError as exc:
            self._buttons_failed(exc)
            return
        self.fill_button_grid()
        self._buttons_say("ok", "tool_button_deleted", name=name)

    # -------- press

    def press_button(self, name: str) -> None:
        self.pad_pressed = name
        try:
            button = my_buttons.get(name)
        except setups.SetupError as exc:
            self._buttons_failed(exc, name)
            return

        def then(seen: dict) -> None:
            if seen["playing"]:
                self._buttons_failed(setups.SetupError("NOT_STOPPED", ""), name)
                return
            rows, places, missing, steps = seen["tracks"], {}, [], button["steps"]
            for wanted in my_buttons.names(steps):
                same = [row for row in rows if row["name"] == wanted]
                if len(same) == 1 and not name.startswith(my_buttons.PREFIX):      # a part of a song is always asked for
                    places[wanted] = same[0]
                else:
                    missing.append(wanted)
            if missing:
                chosen = self.choose_places(missing, rows, my_buttons.optional(steps) if name.startswith(my_buttons.PREFIX) else set()) if rows else None
                if chosen is None:
                    self._buttons_say("look", "tool_button_no_place", names=", ".join(map(self.part_words, missing)))
                    return
                places |= chosen
            skipped = [wanted for wanted in missing if wanted not in places]
            try:
                steps = my_buttons.without(steps, skipped)
            except setups.SetupError as exc:
                self._buttons_failed(exc, name)
                return
            lines = "\n".join(f"{at}. {self.step_words(step, places, rows)}" for at, step in enumerate(steps, 1))
            if not self.agreed("tool_button_ask", name=self.button_words(name), file=seen["file"] or "?", steps=lines):
                return
            pairs.extend((seen["session"], places[step["source"]["name"]]["number"], places[step["track"]["name"]]["number"]) for step in steps
                         if step["do"] == "sidechain" and "name" in step["source"] and "name" in step["track"])
            self.run_tool("buttons", {"action": "press", "session": seen["session"], "name": name, "sha": button["sha"], "places": places,
                                      "skipped": skipped}, done)

        pairs: list[tuple] = []

        def done(answer: dict) -> None:
            self.tool_ducked.update(pairs)
            self.tool_seen = answer.get("seen")
            self.tool_says["buttons"] = [("ok", "tool_button_done", {"name": self.button_words(name), "steps": answer["steps"]})]
            if quieter := answer.get("quieter"):
                self.tool_says["buttons"].append(("look", "tool_button_quieter", {key: f"{quieter[key]:g}" for key in ("heard", "lufs")}))

        self.tool_says["buttons"] = []
        self.look_first("buttons", then)

    # -------- tracks into groups

    def press_group(self) -> None:
        name = self.pad_pressed = my_buttons.GROUP

        def then(seen: dict) -> None:
            if seen["playing"]:
                self._buttons_failed(setups.SetupError("NOT_STOPPED", ""), name)
                return
            chosen = self.choose_groups(seen["tracks"]) if seen["tracks"] else None
            if chosen is None:
                self._buttons_say("look", "tool_group_none")
                return
            groups, plain = chosen
            try:
                steps, places = my_buttons.grouped(groups, plain)
                lines = "\n".join(f"{at}. {self.step_words(step, places, seen['tracks'])}" for at, step in enumerate(steps, 1))
            except setups.SetupError as exc:
                self._buttons_failed(exc, name)
                return
            if self.agreed("tool_group_ask", file=seen["file"] or "?", steps=lines):
                self.run_tool("buttons", {"action": "press", "session": seen["session"], "name": name, "groups": groups, "plain": plain}, done)

        def done(answer: dict) -> None:
            self.tool_seen = answer.get("seen")
            self.tool_says["buttons"] = [("ok", "tool_group_done", {"steps": answer["steps"]})]

        self.tool_says["buttons"] = []
        self.look_first("buttons", then)

    def choose_groups(self, rows: list[dict]) -> tuple[dict, bool] | None:
        """A window with every track and its group; the names give the first proposal. (groups, without effects), or None."""
        top, answer = tk.Toplevel(self.root, background=theme.PANEL, padx=self.px(16), pady=self.px(12)), []
        top.title(self.t("tool_ready_group"))
        top.transient(self.root)
        ttk.Label(top, text=self.t("tool_group_about"), style="Panel.TLabel", wraplength=self.px(460)).pack(anchor="w")
        groups = {row["number"]: my_buttons.group_guess(row["name"]) for row in rows}
        holder = ttk.Frame(top, style="Panel.TFrame")
        holder.pack(fill="both", expand=True, pady=self.px(8))
        table = self.table(holder, (("tool_group_track", 280), ("tool_group_group", 160)))
        table.configure(height=min(14, max(4, len(rows))), selectmode="extended")

        def words(group: str | None) -> str:
            return self.t(f"tool_group_{group}") if group else "\u2013"

        for row in rows:
            table.insert("", "end", iid=str(row["number"]), values=(self.track_words(row), words(groups[row["number"]])))

        def give(group: str | None) -> None:
            for iid in table.selection():
                groups[int(iid)] = group
                table.set(iid, 1, words(group))

        line = ttk.Frame(top, style="Panel.TFrame")
        line.pack(fill="x")
        for group in (*my_buttons.GROUPS, None):
            ttk.Button(line, text=self.t(f"tool_group_{group}") if group else self.t("tool_group_out"), command=lambda group=group: give(group)).pack(side="left", padx=(0, self.px(6)))
        effects = tk.BooleanVar(top, False)
        ttk.Checkbutton(top, text=self.t("tool_group_effects"), variable=effects, style="Panel.TCheckbutton").pack(anchor="w", pady=(self.px(8), 0))
        wrong = ttk.Label(top, style="Panel.TLabel", foreground=theme.ORANGE)
        wrong.pack(anchor="w")

        def finish() -> None:
            found = {group: [{"number": row["number"], "name": row["name"]} for row in rows if groups[row["number"]] == group] for group in my_buttons.GROUPS}
            found = {group: chosen for group, chosen in found.items() if chosen}
            if found:
                answer.append((found, not effects.get()))
                top.destroy()
            else:
                wrong.configure(text=self.t("tool_group_empty"))

        end = ttk.Frame(top, style="Panel.TFrame")
        end.pack(anchor="e", pady=(self.px(8), 0))
        ttk.Button(end, text=self.t("tool_places_ok"), command=finish).pack(side="left", padx=(0, self.px(8)))
        cancel = ttk.Button(end, text=self.t("cancel"), command=top.destroy)
        cancel.pack(side="left")
        cancel.bind("<Return>", lambda _event: top.destroy() or "break")
        top.bind("<Escape>", lambda _event: top.destroy())
        top.grab_set()
        table.focus_set()
        self.root.wait_window(top)
        return answer[0] if answer else None

    def choose_places(self, missing: list[str], rows: list[dict], optional: set[str] = frozenset()) -> dict | None:
        """A small window: which track of this project is meant. None when the owner gives up; an ``optional`` one may be left out."""
        top, answer = tk.Toplevel(self.root, background=theme.PANEL, padx=self.px(16), pady=self.px(12)), {}
        top.title(self.t("tool_places_title"))
        top.transient(self.root)
        ttk.Label(top, text=self.t("tool_places_parts" if missing[0].startswith(my_buttons.ROLE) else "tool_places_about"), style="Panel.TLabel", wraplength=self.px(420)).grid(columnspan=2, sticky="w")
        fields = {}
        for at, wanted in enumerate(missing, 1):
            ttk.Label(top, text=self.part_words(wanted), style="Panel.TLabel").grid(row=at, column=0, sticky="w", pady=self.px(4), padx=(0, self.px(12)))
            none = [self.t("tool_places_none")] if wanted in optional else []
            fields[wanted] = ttk.Combobox(top, state="readonly", width=30, values=[*(self.track_words(row) for row in rows), *none])
            found = my_buttons.guess(wanted, rows)
            if found or none:
                fields[wanted].current(rows.index(found) if found else len(rows))
            fields[wanted].grid(row=at, column=1, sticky="ew")

        def finish() -> None:
            chosen = {wanted: field.current() for wanted, field in fields.items()}
            real = [at for at in chosen.values() if at < len(rows)]
            if min(chosen.values()) >= 0 and real and len(set(real)) == len(real):
                answer.update({wanted: rows[at] for wanted, at in chosen.items() if at < len(rows)})
                top.destroy()
            else:
                wrong.configure(text=self.t("tool_places_wrong"))

        wrong = ttk.Label(top, style="Panel.TLabel", foreground=theme.ORANGE)
        wrong.grid(row=len(missing) + 1, columnspan=2, sticky="w")
        line = ttk.Frame(top, style="Panel.TFrame")
        line.grid(row=len(missing) + 2, columnspan=2, sticky="e", pady=(self.px(10), 0))
        ttk.Button(line, text=self.t("tool_places_ok"), command=finish).pack(side="left", padx=(0, self.px(8)))
        cancel = ttk.Button(line, text=self.t("cancel"), command=top.destroy)
        cancel.pack(side="left")
        cancel.bind("<Return>", lambda _event: top.destroy() or "break")
        top.bind("<Escape>", lambda _event: top.destroy())
        top.bind("<Return>", lambda _event: finish())
        top.grab_set()
        next(iter(fields.values())).focus_set()
        self.root.wait_window(top)
        return answer or None
