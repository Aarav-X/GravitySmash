"""Windows desktop preview. Keep screen capture in the existing CLI process."""

import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from freefall.capture.displays import list_displays

DEMO = "Offline demo"
CUSTOM = "Use a model"


def command(provider, task, display):
    provider, task = provider.strip(), task.strip()
    vendor, _, model = provider.partition(":")
    if not vendor.strip() or not model.strip():
        raise ValueError("Enter a provider and model, such as openai:gpt-4.1.")
    if not task:
        raise ValueError("Enter a task to preview.")
    return [
        sys.executable,
        "-u",
        "-X",
        "utf8",
        "-m",
        "freefall.cli",
        "run",
        "--dry-run",
        "--decider",
        "local",
        f"--display={display}",
        f"--provider={provider}",
        f"--text={task}",
    ]


def stream(process, events):
    with process.stdout as output:
        for line in output:
            events.put(line)
    events.put(process.wait())


class Desktop:
    def __init__(self, root, display_count=1):
        self.root = root
        self.process = None
        self.events = queue.Queue()
        root.title("Freefall for Windows")
        root.minsize(620, 550)
        root.protocol("WM_DELETE_WINDOW", self.close)
        panel = ttk.Frame(root, padding=24)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        panel.rowconfigure(7, weight=1)

        def label(text, row):
            ttk.Label(panel, text=text).grid(row=row, column=0, sticky="w", padx=(0, 20), pady=8)

        ttk.Label(panel, text="Freefall", font=("Segoe UI", 23, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(panel, text="DRY RUN    /    No clicks or typing", foreground="#146953").grid(
            row=0, column=1, sticky="e"
        )
        label("Mode", 1)
        self.mode = ttk.Combobox(panel, values=(DEMO, CUSTOM), state="readonly")
        self.mode.current(0)
        self.mode.grid(row=1, column=1, sticky="ew")
        self.mode.bind("<<ComboboxSelected>>", self.refresh)
        label("Display", 2)
        self.display = ttk.Spinbox(panel, from_=1, to=display_count, width=5, state="readonly")
        self.display.set("1")
        self.display.grid(row=2, column=1, sticky="w")
        ttk.Label(panel, text="1 is your main screen").grid(row=2, column=1, sticky="w", padx=90)
        label("Model", 3)
        self.model = ttk.Entry(panel)
        self.model.insert(0, "openai:gpt-4.1")
        self.model.grid(row=3, column=1, sticky="ew")
        label("Task", 4)
        self.task = ttk.Entry(panel)
        self.task.insert(0, "What can I do in this window?")
        self.task.grid(row=4, column=1, sticky="ew")
        self.notice = ttk.Label(panel, wraplength=545, justify="left")
        self.notice.grid(row=5, columnspan=2, sticky="w", pady=12)
        self.start = ttk.Button(panel, command=self.run)
        self.start.grid(row=6, column=0, sticky="w")
        self.stop = ttk.Button(panel, text="Stop", command=self.cancel)
        self.stop.grid(row=6, column=1, sticky="w")
        self.status = ttk.Label(panel, text="Ready")
        self.status.grid(row=6, column=1, sticky="e")
        self.log = ScrolledText(
            panel,
            width=74,
            height=13,
            bg="#142237",
            fg="#edf5ff",
            font=("Consolas", 10),
            padx=12,
            pady=10,
            wrap="word",
            state="disabled",
        )
        self.log.grid(row=7, columnspan=2, sticky="nsew", pady=(14, 0))
        self.refresh()

    def refresh(self, event=None):
        demo = self.mode.get() == DEMO
        busy = self.process is not None
        for field in (self.mode, self.display):
            field.configure(state="disabled" if busy else "readonly")
        for field in (self.task, self.model):
            field.configure(state="disabled" if busy or demo else "normal")
        self.start.configure(text="Run demo" if demo else "Preview task", state="disabled" if busy else "normal")
        self.stop.configure(state="normal" if busy else "disabled")
        self.notice.configure(
            text=(
                "The demo captures the selected screen locally and shows scripted actions. "
                "It ignores the task and model fields."
                if demo
                else "Your task and full screen images go to the selected provider. Close sensitive windows first. "
                "Set your provider key in the environment before launching."
            )
            + " Freefall saves task history and run logs locally."
        )

    def run(self):
        if self.process is not None:
            return
        demo = self.mode.get() == DEMO
        provider, task = ("fake:demo", "hi") if demo else (self.model.get().strip(), self.task.get())
        display = self.display.get()
        try:
            if sys.platform == "win32" and int(display) > len(list_displays()):
                raise ValueError("Display disconnected. Restart Freefall to refresh the list.")
            args = command(provider, task, display)
            if not demo and not messagebox.askokcancel(
                "Share your screen?",
                f"Send your task and images of display {display} to {provider}?",
                default="cancel",
                parent=self.root,
            ):
                return
            self.process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (ValueError, OSError) as exc:
            messagebox.showerror("Could not start", str(exc), parent=self.root)
            return
        self.stopping = False
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.status.configure(text="Running")
        self.refresh()
        threading.Thread(target=stream, args=(self.process, self.events), daemon=True).start()
        self.root.after(60, self.poll)

    def poll(self):
        while True:
            try:
                item = self.events.get_nowait()
            except queue.Empty:
                self.root.after(60, self.poll)
                return
            if isinstance(item, int):
                self.process = None
                result = "Finished" if item == 0 else f"Failed (exit {item})"
                self.status.configure(text="Stopped" if self.stopping else result)
                self.refresh()
                return
            self.log.configure(state="normal")
            self.log.insert("end", item)
            self.log.see("end")
            self.log.configure(state="disabled")

    def cancel(self):
        if self.process is not None:
            self.stopping = True
            self.process.terminate()

    def close(self):
        self.cancel()
        self.root.destroy()


if __name__ == "__main__":
    count = len(list_displays())
    root = tk.Tk()
    Desktop(root, count)
    root.mainloop()
