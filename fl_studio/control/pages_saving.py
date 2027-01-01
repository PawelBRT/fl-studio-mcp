"""The page "Saving": what happens to the open project after the assistant's changes, and FL Studio's own copies."""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox, ttk

from ..fl_copies import EVERY
from ..keep_safe import WAYS


class SavingPage:
    def make_saving(self, page: ttk.Frame) -> None:
        box = ttk.Frame(page, style="Panel.TFrame", padding=self.px(12))
        box.pack(fill="x", pady=self.px(4))
        ttk.Label(box, text=self.t("saving_after"), style="Panel.Bold.TLabel").pack(anchor="w")
        self.saving_var = tk.StringVar(self.root, self.store.after_changes())
        for way in WAYS:
            ttk.Radiobutton(box, text=self.t(f"saving_{way}"), value=way, variable=self.saving_var, style="Panel.TRadiobutton",
                            command=self.choose_saving).pack(anchor="w", pady=(self.px(6), 0))
            self.label(box, self.t(f"saving_{way}_help"), style="Panel.Grey.TLabel").pack(fill="x", padx=(self.px(22), 0))
        self.saving_last = self.label(box, "", style="Panel.TLabel")
        self.saving_last.pack(fill="x", pady=(self.px(8), 0))

        box = ttk.Frame(page, style="Panel.TFrame", padding=self.px(12))
        box.pack(fill="x", pady=self.px(4))
        ttk.Label(box, text=self.t("copies_title"), style="Panel.Bold.TLabel").pack(anchor="w")
        self.label(box, self.t("copies_help"), style="Panel.Grey.TLabel").pack(fill="x", pady=self.px(4))
        row = ttk.Frame(box, style="Panel.TFrame")
        row.pack(fill="x")
        self.copies_names = {self.t(f"copies_{every}"): every for every in EVERY}
        self.copies_var = tk.StringVar(self.root)
        self.copies_list = ttk.Combobox(row, textvariable=self.copies_var, values=list(self.copies_names), state="readonly", width=46)
        self.copies_list.pack(side="left")
        self.copies_list.bind("<<ComboboxSelected>>", lambda _event: self.choose_copies())
        self.copies_button = ttk.Button(row, text=self.t("copies_folder"), command=self.open_copies)
        self.copies_button.pack(side="right")
        self.copies_state = self.label(box, "", style="Panel.TLabel")
        self.copies_state.pack(fill="x", pady=(self.px(8), 0))
        self.label(page, self.t("saving_note"), style="Dim.TLabel").pack(fill="x", pady=self.px(8))
        self.fill_saving()

    def fill_saving(self) -> None:
        self.saving_var.set(self.store.after_changes())
        seen = self.store.last_save()
        when = str(seen.get("time", "")).replace("T", " ")
        if not seen:
            words = ""
        elif seen.get("ok") is True:
            words = self.t("saving_done", time=when, file=seen.get("file") or "?")
        else:
            code = str(seen.get("code"))
            why = self.t(f"saving_no_{code}") if self.has_text(f"saving_no_{code}") else code
            words = self.t("saving_not_done", time=when, why=why)
        self.saving_last.configure(text=words)
        copies = self.store.fl_copies()
        every, folder = copies["every"], copies["folder"]
        self.copies_var.set(self.t(f"copies_{every}") if every else "")
        self.copies_list.configure(state="readonly" if every else "disabled")
        self.copies_button.configure(state="normal" if folder else "disabled")
        self.copies_folder = folder
        self.copies_state.configure(text=self.t("copies_off_warning") if every == "never" else self.t("copies_not_known") if not every
                                    else self.t("copies_most", most=copies["maximum"]) if copies["maximum"] else "")

    def choose_saving(self) -> None:
        way = self.saving_var.get()
        if way == "main" and self.store.after_changes() != "main" and not messagebox.askyesno(
                self.t("confirm_title"), self.t("saving_main_confirm"), default="no", parent=self.root):
            self.fill_saving()
            return
        self.guarded(lambda: self.store.set_after_changes(way))
        self.fill_saving()
        self.refresh_local()

    def choose_copies(self) -> None:
        every = self.copies_names.get(self.copies_var.get())
        if every and every != self.store.fl_copies()["every"]:
            self.guarded(lambda: self.store.set_fl_copies(every))
        self.copies_list.selection_clear()
        self.fill_saving()
        self.refresh_local()

    def open_copies(self) -> None:
        if self.copies_folder:
            self.guarded(lambda: os.startfile(self.copies_folder))
