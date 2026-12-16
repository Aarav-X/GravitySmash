"""Windows desktop preview. Keep screen capture in the existing CLI process."""

import queue
import subprocess
import sys
import threading
import tkinter as tk
import wave
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from freefall.capture.displays import list_displays

DEMO = "Offline demo"
CUSTOM = "Text task"
MIC = "Microphone"
WAV = "WAV file"
SPEECH = ("whisper-local", "openai:gpt-4o-mini-transcribe")
LANGUAGES = {
    "Automatic": "",
    "English": "en",
    "Español": "es",
    "Français": "fr",
    "Deutsch": "de",
    "Português": "pt",
    "Italiano": "it",
}


def command(provider, task, display, mode=CUSTOM, stt=SPEECH[0], language=""):
    provider, task = provider.strip(), task.strip()
    vendor, _, model = provider.partition(":")
    if not vendor.strip() or not model.strip():
        raise ValueError("Enter a provider and model, such as openai:gpt-4.1.")
    if mode in (MIC, WAV):
        if stt not in SPEECH:
            raise ValueError("Select a transcription service.")
        source = ["--voice", f"--stt={stt}", f"--stt-language={language}"]
        if mode == WAV:
            if not task:
                raise ValueError("Choose a 16-bit PCM WAV file.")
            try:
                with wave.open(task, "rb") as audio:
                    if audio.getsampwidth() != 2 or not audio.getnframes():
                        raise ValueError("Choose a non-empty 16-bit PCM WAV file.")
            except (EOFError, wave.Error) as exc:
                raise ValueError("Cannot read this WAV file. Choose a 16-bit PCM recording.") from exc
            source[0] = f"--voice-file={task}"
    else:
        if not task:
            raise ValueError("Enter a task to preview.")
        source = [f"--text={task}"]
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
        *source,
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
        panel.rowconfigure(8, weight=1)

        def label(text, row):
            ttk.Label(panel, text=text).grid(row=row, column=0, sticky="w", padx=(0, 20), pady=8)

        ttk.Label(panel, text="Freefall", font=("Segoe UI", 23, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(panel, text="DRY RUN    /    No clicks or typing", foreground="#146953").grid(
            row=0, column=1, sticky="e"
        )
        label("Mode", 1)
        self.mode = ttk.Combobox(panel, values=(DEMO, CUSTOM, MIC, WAV), state="readonly")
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
        self.task_label = ttk.Label(panel, text="Task")
        self.task_label.grid(row=4, column=0, sticky="w", pady=8)
        self.file_row = ttk.Frame(panel)
        self.file_row.columnconfigure(0, weight=1)
        self.file = ttk.Entry(self.file_row, state="readonly")
        self.file.grid(row=0, column=0, sticky="ew")
        self.browse = ttk.Button(self.file_row, text="Browse…", command=self.choose_audio)
        self.browse.grid(row=0, column=1, padx=(8, 0))
        self.speech = ttk.Frame(panel)
        self.speech.columnconfigure(1, weight=1)
        ttk.Label(self.speech, text="Transcribe with").grid(row=0, column=0, padx=(0, 12))
        self.stt = ttk.Combobox(self.speech, values=SPEECH, state="readonly", width=31)
        self.stt.current(0)
        self.stt.grid(row=0, column=1, sticky="ew")
        self.stt.bind("<<ComboboxSelected>>", self.refresh)
        ttk.Label(self.speech, text="Language").grid(row=0, column=2, padx=10)
        self.language = ttk.Combobox(self.speech, values=tuple(LANGUAGES), state="readonly", width=12)
        self.language.current(0)
        self.language.grid(row=0, column=3)
        self.task = ttk.Entry(panel)
        self.task.insert(0, "What can I do in this window?")
        self.task.grid(row=4, column=1, sticky="ew")
        self.notice = ttk.Label(panel, wraplength=545, justify="left")
        self.notice.grid(row=6, columnspan=2, sticky="w", pady=12)
        self.start = ttk.Button(panel, command=self.run)
        self.start.grid(row=7, column=0, sticky="w")
        self.stop = ttk.Button(panel, text="Stop", command=self.cancel)
        self.stop.grid(row=7, column=1, sticky="w")
        self.status = ttk.Label(panel, text="Ready")
        self.status.grid(row=7, column=1, sticky="e")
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
        self.log.grid(row=8, columnspan=2, sticky="nsew", pady=(14, 0))
        self.save = ttk.Button(panel, text="Save log…", command=self.save_log, state="disabled")
        self.save.grid(row=7, column=1, sticky="w", padx=(100, 0))
        self.refresh()

    def choose_audio(self):
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("WAV audio", "*.wav")])
        if path:
            self.file.configure(state="normal")
            self.file.delete(0, "end")
            self.file.insert(0, path)
            self.file.xview_moveto(1)
            self.file.configure(state="readonly")

    def save_log(self):
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".txt", filetypes=[("Text", "*.txt")])
        if path:
            try:
                Path(path).write_text(self.log.get("1.0", "end-1c"), encoding="utf-8")
            except OSError as exc:
                messagebox.showerror("Could not save log", str(exc), parent=self.root)

    def sharing(self):
        mode = self.mode.get()
        if mode == DEMO:
            return "The demo captures the selected screen locally and shows scripted actions."
        details = f"Full images of display {self.display.get()} and your {'transcript' if mode in (MIC, WAV) else 'task'} go to {self.model.get().strip()}."
        if mode in (MIC, WAV):
            audio = "Microphone audio" if mode == MIC else "Recorded audio"
            service = "your local Whisper server" if self.stt.get() == "whisper-local" else "OpenAI"
            details += f" {audio} goes to {service}."
        return details

    def refresh(self, event=None):
        demo = self.mode.get() == DEMO
        busy = self.process is not None
        mode = self.mode.get()
        for field in (self.mode, self.display, self.stt, self.language):
            field.configure(state="disabled" if busy else "readonly")
        self.model.configure(state="disabled" if busy or demo else "normal")
        self.browse.configure(state="disabled" if busy else "normal")
        self.task.configure(state="disabled" if busy or demo else "normal")
        self.task.grid_remove()
        self.file_row.grid_remove()
        self.speech.grid_remove()
        self.task_label.grid_remove()
        if mode != MIC:
            self.task_label.configure(text="Recording" if mode == WAV else "Task")
            self.task_label.grid()
            if mode == WAV:
                self.file_row.grid(row=4, column=1, sticky="ew")
            else:
                self.task.grid()
        if mode in (MIC, WAV):
            self.speech.grid(row=5, columnspan=2, sticky="ew", pady=6)
        action = {DEMO: "Run demo", MIC: "Start listening"}.get(mode, "Preview task")
        self.start.configure(text=action, state="disabled" if busy else "normal")
        self.stop.configure(state="normal" if busy else "disabled")
        note = "Freefall saves task history and run logs locally."
        if mode in (MIC, WAV):
            note = (
                "Start your local Whisper server first. "
                if self.stt.get() == SPEECH[0]
                else "Audio goes to OpenAI for transcription. "
            ) + note
        self.notice.configure(
            text=("Scripted local preview. " if demo else "Close sensitive windows before sharing your screen. ") + note
        )

    def run(self):
        if self.process is not None:
            return
        demo = self.mode.get() == DEMO
        provider, task = ("fake:demo", "hi") if demo else (self.model.get().strip(), self.task.get())
        mode = self.mode.get()
        if mode == WAV:
            task = self.file.get()
        display = self.display.get()
        try:
            if sys.platform == "win32" and int(display) > len(list_displays()):
                raise ValueError("Display disconnected. Restart Freefall to refresh the list.")
            args = command(provider, task, display, mode, self.stt.get(), LANGUAGES[self.language.get()])
            if not demo and not messagebox.askokcancel(
                "Start preview?",
                self.sharing()
                + (" The microphone stays active until the run ends or you press Stop." if mode == MIC else "")
                + "\n\nContinue?",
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
        self.save.configure(state="disabled")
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
                self.save.configure(state="normal" if self.log.get("1.0", "end-1c") else "disabled")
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
