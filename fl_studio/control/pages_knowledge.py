"""The Knowledge page: titles, search, a reader for the shipped chapters and the editor of own notes."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from . import reader, theme
from . import store as st


class KnowledgePage:
    def make_knowledge(self, page: ttk.Frame) -> None:
        panes = ttk.PanedWindow(page, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left, right = ttk.Frame(panes), ttk.Frame(panes)
        panes.add(left, weight=1)
        panes.add(right, weight=3)
        ttk.Label(left, text=self.t("search")).pack(anchor="w")
        self.find = tk.StringVar(self.root)
        ttk.Entry(left, textvariable=self.find, width=20).pack(fill="x", pady=(0, self.px(6)))
        self.files = ttk.Treeview(left, show="tree", selectmode="browse")
        self.files.column("#0", width=self.px(220))
        self.files.pack(fill="both", expand=True)
        self.files.bind("<<TreeviewSelect>>", lambda _event: self.choose_file())
        buttons = ttk.Frame(right)
        buttons.pack(side="bottom", fill="x", pady=(self.px(6), 0))
        ttk.Button(buttons, text=self.t("new"), command=self.new_note).pack(side="left")
        self.save_button = ttk.Button(buttons, text=self.t("save"), command=self.save_note, state="disabled")
        self.save_button.pack(side="left", padx=self.px(4))
        self.delete_button = ttk.Button(buttons, text=self.t("delete"), command=self.delete_note, state="disabled")
        self.delete_button.pack(side="left")
        bar = ttk.Scrollbar(right, orient="vertical")
        self.editor = tk.Text(right, wrap="word", undo=True, font="TkTextFont", state="disabled", yscrollcommand=bar.set, width=40,
                              borderwidth=0, highlightthickness=1, highlightbackground=theme.LINE, padx=self.px(10),
                              pady=self.px(8))
        self.editor.tag_configure("h1", font=(theme.UI, 16, "bold"), spacing1=self.px(6), spacing3=self.px(4))
        self.editor.tag_configure("h2", font=(theme.UI, 13, "bold"), spacing1=self.px(6), spacing3=self.px(2))
        self.editor.tag_configure("h3", font=(theme.UI, 11, "bold"), spacing1=self.px(4))
        self.editor.tag_configure("bold", font=(theme.UI, 10, "bold"))
        self.editor.tag_configure("code", font=(theme.MONO, 10), background=theme.RAISED)
        self.editor.tag_configure("table", font=(theme.MONO, 9), wrap="none")
        self.editor.tag_configure("item", lmargin1=self.px(8), lmargin2=self.px(24))
        bar.configure(command=self.editor.yview)
        bar.pack(side="right", fill="y")
        self.editor.pack(fill="both", expand=True)
        self.index: list[dict] = []
        self.find.trace_add("write", lambda *_: self.show_files())

    def fill_knowledge(self, chapters: list[str], notes: list[str]) -> None:
        self.index = self.store.knowledge_index(chapters, notes)
        self.show_files()

    def show_files(self) -> None:
        self.empty(self.files)
        self.files.insert("", "end", iid="notes", text=self.t("notes"), open=True)
        self.files.insert("", "end", iid="chapters", text=self.t("chapters"), open=True)
        for entry in self.index:
            if reader.matches(entry, self.find.get()):
                self.files.insert("notes" if entry["kind"] == "n" else "chapters", "end",
                                  iid=f"{entry['kind']}:{entry['name']}", text=entry["title"])
        self.mark_current()

    def mark_current(self) -> None:
        iid = ":".join(self.current) if self.current else ""
        if iid and self.files.exists(iid):
            self.files.selection_set(iid)
        else:
            self.files.selection_set(())

    def show_text(self, words: str, editable: bool) -> None:
        self.editor.configure(state="normal")
        self.editor.delete("1.0", "end")
        if editable:
            self.editor.insert("1.0", words)         # a note is edited as it is written
        else:
            self.render(words)
        self.editor.edit_reset()
        self.editor.configure(state="normal" if editable else "disabled")
        self.save_button.configure(state="normal" if editable else "disabled")
        self.delete_button.configure(state="normal" if editable and self.loaded is not None else "disabled")

    def render(self, words: str) -> None:
        def put(text: str, *tags: str) -> None:
            self.editor.insert("end", text, tags)

        for kind, content in reader.blocks(words):
            if kind == "table":
                put("\n".join(reader.table_lines(content)) + "\n", "table")
            elif kind == "code":
                put(f"{content}\n", "code")
            elif kind == "blank":
                put("\n")
            else:
                outer = () if kind == "para" else (kind,)
                for part, style in reader.inline(content):
                    put(part, *outer, *((style,) if style else ()))
                put("\n", *outer)

    def unsaved(self) -> bool:
        return bool(self.current and self.current[0] == "n" and self.editor.get("1.0", "end-1c") != (self.loaded or ""))

    def may_leave(self) -> bool:
        """True when there is nothing to lose: saved now, or given up by the owner."""
        if not self.unsaved():
            return True
        answer = messagebox.askyesnocancel(self.t("confirm_title"), self.t("unsaved", name=self.current[1]), parent=self.root)
        if answer is None:
            return False
        return self.save_note() if answer else True

    def choose_file(self) -> None:
        selected = self.files.selection()
        if not selected or ":" not in selected[0]:
            return
        kind, name = selected[0].split(":", 1)
        if (kind, name) == self.current:
            return
        if not self.may_leave():
            self.mark_current()
            return

        def read() -> None:
            words = self.store.read_note(name) if kind == "n" else self.store.read_chapter(name)
            self.current, self.loaded = (kind, name), words if kind == "n" else None
            self.show_text(words, kind == "n")

        self.guarded(read)
        self.reload_knowledge()

    def reload_knowledge(self) -> None:
        self.fill_knowledge(self.store.chapters(), self.store.note_names())

    def new_note(self) -> None:
        if not self.may_leave():
            return
        name = simpledialog.askstring(self.t("new"), self.t("new_prompt"), parent=self.root)
        if name is None:
            return

        def start() -> None:
            if self.store.note_path(name).exists():
                raise st.StoreError("note_exists")
            self.current, self.loaded = ("n", name), None
            self.mark_current()
            self.show_text("", True)

        self.guarded(start)

    def save_note(self) -> bool:
        if not self.current or self.current[0] != "n":
            return False
        name = self.current[1]

        def save() -> None:
            self.loaded = self.store.save_note(name, self.editor.get("1.0", "end-1c"), self.loaded)

        if not self.guarded(save):
            return False
        self.delete_button.configure(state="normal")
        self.say(self.t("saved"))
        self.reload_knowledge()
        self.fill_changes(self.store.changes())
        return True

    def delete_note(self) -> None:
        if not self.current or self.loaded is None:
            return
        name = self.current[1]
        if not messagebox.askyesno(self.t("confirm_title"), self.t("confirm_delete", name=name), default="no", parent=self.root):
            return
        if self.guarded(lambda: self.store.delete_note(name, self.loaded)):
            self.current, self.loaded = None, None
            self.show_text("", False)
            self.reload_knowledge()
            self.fill_changes(self.store.changes())
