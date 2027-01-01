"""The pages Switches, Operations, Assistants, Settings history and Settings; a part of ``window.App``."""
from __future__ import annotations

import json
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

from . import store as st


class ManagePages:
    # -------- switches

    def make_switches(self, page: ttk.Frame) -> None:
        self.switch_rows = {}
        for name in st.SWITCHES:
            box = ttk.Frame(page, style="Panel.TFrame", padding=self.px(12))
            box.pack(fill="x", pady=self.px(4))
            ttk.Label(box, text=self.t(f"switch_{name}"), style="Panel.Bold.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
            self.label(box, self.t(f"switch_{name}_help"), style="Panel.Grey.TLabel").grid(row=1, column=0, columnspan=2,
                                                                                          sticky="ew", pady=self.px(4))
            state = ttk.Label(box, style="Panel.TLabel")
            state.grid(row=2, column=0, sticky="w")
            button = ttk.Button(box, command=lambda n=name: self.toggle_switch(n))
            button.grid(row=2, column=1, sticky="e")
            box.columnconfigure(0, weight=1)
            self.switch_rows[name] = (state, button)
        self.label(page, self.t("desktop_input_note"), style="Dim.TLabel").pack(fill="x", pady=self.px(8))
        self.switch_values: dict[str, bool] = {}

    def fill_switches(self, values: dict[str, bool]) -> None:
        self.switch_values = dict(values)
        for name, (state, button) in self.switch_rows.items():
            on = values.get(name, False)
            state.configure(text=self.t("on" if on else "off"))
            button.configure(text=self.t("turn_off" if on else "turn_on"))

    def toggle_switch(self, name: str) -> None:
        enable = not self.switch_values.get(name, False)
        question = self.t("confirm_switch", name=self.t(f"switch_{name}"), help=self.t(f"switch_{name}_help"))
        if enable and not messagebox.askyesno(self.t("confirm_title"), question, default="no", parent=self.root):
            return
        self.guarded(lambda: self.store.set_switch(name, enable))
        self.refresh_local()

    # -------- operations

    def make_operations(self, page: ttk.Frame) -> None:
        top = ttk.Frame(page)
        top.pack(fill="x")
        ttk.Label(top, text=self.t("search")).pack(side="left")
        self.search = tk.StringVar(self.root)
        ttk.Entry(top, textvariable=self.search).pack(side="left", fill="x", expand=True, padx=self.px(6))
        ttk.Button(top, text=self.t("toggle"), command=self.toggle_operation).pack(side="right")
        self.label(page, self.t("ops_note"), style="Grey.TLabel").pack(fill="x", pady=self.px(4))
        self.ops_problem = self.label(page, "")
        self.ops_problem.pack(fill="x")
        self.operations = self.table(page, (("col_name", 170), ("col_tool", 110), ("col_what", 280), ("col_state", 90)))
        self.operations.bind("<Double-1>", lambda event: self.operations.identify_row(event.y) and self.toggle_operation())
        self.operation_rows: list[dict] = []
        self.disabled: frozenset[str] | None = frozenset()
        self.search.trace_add("write", lambda *_: self.show_operations())

    def fill_operations(self, rows: list[dict], disabled: frozenset[str] | None) -> None:
        """``disabled`` None: the policy file is damaged."""
        self.operation_rows, self.disabled = rows, disabled
        self.ops_problem.configure(text="" if disabled is not None else self.t("err_policy_unreadable"))
        self.show_operations()

    def show_operations(self) -> None:
        selected, top = self.operations.selection(), self.operations.yview()[0]
        self.empty(self.operations)
        wanted = self.search.get().strip().lower()
        for index, row in enumerate(self.operation_rows):
            if wanted not in f"{row['name']} {row['tool']} {row['summary']}".lower():
                continue
            if not row["changes"]:
                state = self.t("always_on")
            elif self.disabled is None:
                state = self.t("unknown")
            else:
                state = self.t("off" if row["name"] in self.disabled else "on")
            self.operations.insert("", "end", iid=str(index), values=(row["name"], row["tool"], row["summary"], state))
        if selected and self.operations.exists(selected[0]):
            self.operations.selection_set(selected[0])
        self.operations.update_idletasks()
        self.operations.yview_moveto(top)

    def toggle_operation(self) -> None:
        selected = self.operations.selection()
        if not selected or self.disabled is None:
            return
        row = self.operation_rows[int(selected[0])]
        if row["changes"]:
            self.guarded(lambda: self.store.set_operation(row["name"], row["name"] in self.disabled))
            self.refresh_local()

    # -------- settings

    def make_settings(self, page: ttk.Frame) -> None:
        self.label(page, self.t("restart_note"), style="Grey.TLabel").pack(fill="x", pady=(0, self.px(4)))
        self.settings_vars = {}
        for name in st.SETTING_NAMES:
            box = ttk.Frame(page, style="Panel.TFrame", padding=self.px(10))
            box.pack(fill="x", pady=self.px(4))
            box.columnconfigure(0, weight=1)
            ttk.Label(box, text=self.t(f"name_{name}"), style="Panel.Bold.TLabel").grid(row=0, column=0, columnspan=4, sticky="w")
            self.label(box, self.t(f"set_{name}"), style="Panel.Grey.TLabel").grid(row=1, column=0, columnspan=4, sticky="ew")
            ttk.Label(box, text=name, style="Panel.Mono.TLabel").grid(row=2, column=0, columnspan=4, sticky="w")
            value = tk.StringVar(self.root)
            if name == st.BACKEND_SETTING:
                ttk.Combobox(box, textvariable=value, values=st.BACKENDS, state="readonly").grid(row=3, column=0, sticky="w")
            else:
                ttk.Entry(box, textvariable=value).grid(row=3, column=0, sticky="ew")
                ttk.Button(box, text=self.t("browse"), command=lambda n=name: self.browse(n)).grid(row=3, column=1, padx=self.px(4))
            ttk.Button(box, text=self.t("save"), command=lambda n=name: self.save_setting(n, False)).grid(row=3, column=2)
            ttk.Button(box, text=self.t("clear"), command=lambda n=name: self.save_setting(n, True)).grid(row=3, column=3,
                                                                                                        padx=(self.px(4), 0))
            self.settings_vars[name] = value

    def fill_settings(self, values: dict[str, str]) -> None:
        for name, variable in self.settings_vars.items():
            variable.set(st.hide_home(values.get(name, "")))

    def browse(self, name: str) -> None:
        if name in st.FILE_SETTINGS:
            chosen = filedialog.askopenfilename(parent=self.root)
        else:
            chosen = filedialog.askdirectory(parent=self.root, mustexist=True)
        if not chosen:
            return
        chosen = st.hide_home(os.path.normpath(chosen))
        variable = self.settings_vars[name]
        if name == st.LIST_SETTING and variable.get().strip():
            chosen = f"{variable.get().strip().rstrip(';')};{chosen}"
        variable.set(chosen)

    def save_setting(self, name: str, clear: bool) -> None:
        value = None if clear else self.settings_vars[name].get().strip()
        if self.guarded(lambda: self.store.save_setting(name, value)):
            self.settings_vars[name].set(st.hide_home(st.load_settings(self.store.state).get(name, "")))
            self.say(f"{self.t('saved')} {self.t('restart_note')}")
            self.fill_changes(self.store.changes())

    # -------- assistants

    def make_clients(self, page: ttk.Frame) -> None:
        self.label(page, self.t("close_first"), style="Grey.TLabel").pack(fill="x", pady=self.px(4))
        buttons = ttk.Frame(page)
        buttons.pack(side="bottom", fill="x", pady=(0, self.px(6)))
        port_row = ttk.Frame(page)
        port_row.pack(side="bottom", fill="x", pady=self.px(6))
        ttk.Label(port_row, text=self.t("port_label")).pack(side="left")
        self.port = tk.StringVar(self.root)
        ttk.Entry(port_row, textvariable=self.port, width=40).pack(side="left", padx=self.px(6))
        for key, command in (("preview", lambda: self.preview_client(False)), ("register", lambda: self.preview_client(True)),
                             ("undo", self.undo_client), ("refresh", self.load_clients)):
            ttk.Button(buttons, text=self.t(key), command=command).pack(side="left", padx=(0, self.px(6)))
        self.clients = self.table(page, (("col_client", 130), ("col_installed", 90), ("col_registered", 100), ("col_port", 180),
                                         ("col_problem", 140)))
        self.clients.bind("<<TreeviewSelect>>", lambda _event: self.choose_client())

    def load_clients(self) -> None:
        self.background(self.store.clients, self.fill_clients)

    def fill_clients(self, rows: list[dict]) -> None:
        self.client_data = rows
        self.empty(self.clients)
        answers = {True: "yes", False: "no", None: "unknown"}
        for row in rows:
            self.clients.insert("", "end", iid=row["client"], values=(
                row["client"], self.t(answers[row["installed"]]), self.t(answers[row["registered"]]), row["port"] or "", row["problem"]))
        self.fill_next()

    def selected_client(self) -> str | None:
        selected = self.clients.selection()
        if not selected:
            self.say(self.t("select_first"))
        return selected[0] if selected else None

    def choose_client(self) -> None:
        selected = self.clients.selection()
        for row in self.client_data:
            if selected and row["client"] == selected[0]:
                from .. import client_setup
                self.port.set(row["port"] or next((other["port"] for other in self.client_data if other["port"]), client_setup.DEFAULT_MIDI_PORT))

    def preview_client(self, write: bool) -> None:
        client, port = self.selected_client(), self.port.get().strip()
        if not client:
            return
        self.say(self.t("working"))

        def done(preview: dict) -> None:
            self.say("")
            words = self.t("preview_text", client=client, path=preview["display_path"], action=self.t("action_" + preview["action"]),
                           port=preview["port"], entry=json.dumps(preview["entry"], indent=2, ensure_ascii=False))
            if preview["replace"]:
                words += "\n\n" + self.t("replace_warning")
            from .. import client_setup
            if client == "claude-desktop" and client_setup.store_claude_present():
                words += "\n\n" + self.t("store_claude")
            if not write or preview["action"] == "unchanged":
                messagebox.showinfo(self.t("preview"), words, parent=self.root)
            elif messagebox.askyesno(self.t("confirm_title"), self.t("confirm_write", preview=words), default="no", parent=self.root):
                self.background(lambda: self.store.apply(preview), self.client_done, True)

        self.background(lambda: self.store.preview(client, port), done)

    def undo_client(self) -> None:
        client = self.selected_client()
        if client and messagebox.askyesno(self.t("confirm_title"), self.t("confirm_undo", client=client), default="no", parent=self.root):
            self.background(lambda: self.store.undo(client), self.client_done, True)

    def client_done(self, action: str) -> None:
        self.say(self.t("done", what=self.t("action_" + action)))
        self.load_clients()
        self.load_steps()
        self.fill_changes(self.store.changes())

    # -------- settings history

    def make_changes(self, page: ttk.Frame) -> None:
        self.log_table = self.table(page, (("col_time", 140), ("col_item", 170), ("col_before", 120), ("col_after", 120),
                                           ("col_by", 90)))

    def fill_changes(self, rows: list[dict]) -> None:
        def shown(value: Any) -> str:
            if value is None:
                return ""
            if isinstance(value, bool):
                return self.t("on" if value else "off")
            return json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else str(value)

        self.empty(self.log_table)
        for row in rows:
            by = self.t(f"by_{row['by']}" if row.get("by") in ("outside", "assistant") else "by_window")
            self.log_table.insert("", "end", values=(row.get("time", ""), row.get("what", ""), shown(row.get("before")),
                                                     shown(row.get("after")), by))
        if rows:
            self.log_table.see(self.log_table.get_children()[-1])
