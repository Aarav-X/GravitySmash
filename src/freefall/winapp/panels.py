"""Memory and Notes panes: everything Freefall remembers or wrote, inspectable and editable."""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox, ttk


def open_memory_notes(app) -> None:
    """Dialog with two tabs. `app` is the FreefallDesktopApp (uses its colours, stores, client)."""
    from . import ui

    dlg = tk.Toplevel(app.root)
    dlg.title("Freefall Memory & Notes")
    dlg.configure(bg=ui.BG)
    dlg.transient(app.root)
    ui._style_win11(dlg, ui.BG)
    nb = ttk.Notebook(dlg)
    nb.pack(fill="both", expand=True, padx=12, pady=12)

    def push() -> None:
        app.client.set_memory(app.memory.render_for_prompt())

    # ---- memory tab
    mem = tk.Frame(nb, bg=ui.BG, padx=10, pady=10)
    nb.add(mem, text="Memory")
    tk.Label(
        mem,
        text="Freefall uses this to personalise answers. It stays on this PC and secrets are scrubbed.",
        bg=ui.BG, fg=ui.FG_MUTED, font=ui.FONT_XS, wraplength=440, justify="left",
    ).pack(anchor="w")
    tk.Label(mem, text="Rules (one per line)", bg=ui.BG, fg=ui.FG, font=ui.FONT_BOLD).pack(anchor="w", pady=(8, 2))
    rules_box = tk.Text(mem, height=6, width=60, bg=ui.SURFACE, fg=ui.FG, insertbackground=ui.FG, relief="flat", font=ui.FONT_SM)
    rules_box.pack(fill="x")
    tk.Label(mem, text="About you (name=value per line)", bg=ui.BG, fg=ui.FG, font=ui.FONT_BOLD).pack(anchor="w", pady=(8, 2))
    prof_box = tk.Text(mem, height=4, width=60, bg=ui.SURFACE, fg=ui.FG, insertbackground=ui.FG, relief="flat", font=ui.FONT_SM)
    prof_box.pack(fill="x")
    summ = tk.Label(mem, text="", bg=ui.BG, fg=ui.FG_DIM, font=ui.FONT_XS, wraplength=440, justify="left")
    summ.pack(anchor="w", pady=(8, 0))

    def load_mem() -> None:
        d = app.memory.snapshot()
        rules_box.delete("1.0", "end")
        rules_box.insert("1.0", "\n".join(r["text"] for r in d["rules"]))
        prof_box.delete("1.0", "end")
        prof_box.insert("1.0", "\n".join(f"{k}={v}" for k, v in d["profile"].items()))
        summ.configure(text=("Recent activity: " + d["summary"]) if d["summary"] else "No recent activity summary yet.")

    def save_mem() -> None:
        try:
            old = app.memory.snapshot()
            for r in old["rules"]:
                app.memory.remove_rule(r["id"])
            app.memory.forget("profile")
            for line in rules_box.get("1.0", "end").splitlines():
                if line.strip():
                    app.memory.add_rule(line.strip())
            for line in prof_box.get("1.0", "end").splitlines():
                k, sep, v = line.partition("=")
                if sep and k.strip() and v.strip():
                    app.memory.set("profile", k.strip(), v.strip())
        except ValueError as exc:
            messagebox.showwarning("Memory", str(exc), parent=dlg)
            return
        push()
        load_mem()

    def forget_all() -> None:
        if messagebox.askyesno("Forget everything?", "Erase all of Freefall's memory on this PC?", parent=dlg):
            app.memory.forget()
            app._turns.clear()
            push()
            load_mem()

    row = tk.Frame(mem, bg=ui.BG)
    row.pack(fill="x", pady=(10, 0))
    tk.Button(row, text="Save", command=save_mem, bg=ui.ACCENT, fg=ui.ON_ACCENT, relief="flat", bd=0, padx=14, pady=5, font=ui.FONT_BOLD).pack(side="right")
    tk.Button(row, text="Forget all", command=forget_all, bg=ui.SURFACE_2, fg=ui.FG_DIM, relief="flat", bd=0, padx=12, pady=5, font=ui.FONT_SM).pack(side="right", padx=8)
    load_mem()

    # ---- notes tab
    notes = tk.Frame(nb, bg=ui.BG, padx=10, pady=10)
    nb.add(notes, text="Notes")
    left = tk.Frame(notes, bg=ui.BG)
    left.pack(side="left", fill="y")
    lst = tk.Listbox(left, width=30, height=14, bg=ui.SURFACE, fg=ui.FG, relief="flat", font=ui.FONT_XS, selectbackground=ui.ACCENT)
    lst.pack(fill="y", expand=True)
    view = tk.Text(notes, width=52, height=16, bg=ui.SURFACE, fg=ui.FG, relief="flat", font=ui.FONT_SM, wrap="word")
    view.pack(side="left", fill="both", expand=True, padx=(8, 0))

    def refresh_notes() -> None:
        lst.delete(0, "end")
        for name in app.notes.list_notes():
            lst.insert("end", name)

    def show_note(_e=None) -> None:
        sel = lst.curselection()
        if not sel:
            return
        view.configure(state="normal")
        view.delete("1.0", "end")
        try:
            view.insert("1.0", app.notes.read_note(lst.get(sel[0])))
        except (OSError, ValueError) as exc:
            view.insert("1.0", f"Cannot open: {exc}")

    def save_note() -> None:
        sel = lst.curselection()
        if not sel:
            return
        name = lst.get(sel[0])
        try:
            app.notes.write_note(name, view.get("1.0", "end").rstrip() + "\n")
        except (OSError, ValueError) as exc:
            messagebox.showwarning("Notes", str(exc), parent=dlg)

    def del_note() -> None:
        sel = lst.curselection()
        if sel and messagebox.askyesno("Delete note", "Delete this note?", parent=dlg):
            app.notes.delete_note(lst.get(sel[0]))
            view.delete("1.0", "end")
            refresh_notes()

    def open_folder() -> None:
        try:
            app.notes.root.mkdir(parents=True, exist_ok=True)
            os.startfile(app.notes.root)  # type: ignore[attr-defined]
        except Exception:
            pass

    lst.bind("<<ListboxSelect>>", show_note)
    brow = tk.Frame(left, bg=ui.BG)
    brow.pack(fill="x", pady=(6, 0))
    for text, cmd in (("Save edits", save_note), ("Delete", del_note), ("Folder", open_folder)):
        tk.Button(brow, text=text, command=cmd, bg=ui.SURFACE_2, fg=ui.FG, relief="flat", bd=0, padx=8, pady=3, font=ui.FONT_XS).pack(side="left", padx=(0, 4))
    refresh_notes()
