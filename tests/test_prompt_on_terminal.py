"""A prompt is drawn on the terminal, not into a log.

`ask_line` wrote the prompt through `input(prompt)`, which writes to stdout.
With stdout redirected (`freefall run --live | tee log`) the question landed
in the pipe: the person at the terminal saw nothing, had nothing to answer,
and the line was refused once its deadline passed. The prompt now goes to the
terminal that is actually attached to the person, and to stdout only when
nothing else is a terminal.

Pseudo-terminals stand in for the user's terminal; no real app is touched.
"""

from __future__ import annotations

import asyncio
import io
import os
import select
import sys
import threading
import time
from unittest.mock import AsyncMock

import pytest

from freefall import cli
from freefall.commands import parse_line
from freefall.safety import terminal, terminal_confirm
from freefall.safety.gate import Verdict

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="pseudo-terminals are POSIX")


@pytest.fixture
def tty(monkeypatch):
    """stdin and stdout on the slave side of a pty; yields a function the test
    calls to attach them, returning the master fd, the keyboard side the test
    types on."""
    master, slave = os.openpty()
    stdin = os.fdopen(slave, "r")
    stdout = os.fdopen(os.dup(slave), "w")

    def attach() -> int:
        monkeypatch.setattr(sys, "stdin", stdin)
        monkeypatch.setattr(sys, "stdout", stdout)
        return master

    yield attach
    monkeypatch.undo()
    stdin.close()
    stdout.close()
    os.close(master)


def answer_when_prompted(master: int, marker: bytes, reply: bytes, wait_s: float = 3.0) -> threading.Thread:
    """Type `reply` on the terminal once `marker` (the prompt) is on screen,
    and type it anyway if the prompt never shows up: a prompt nobody can see
    must fail the assertion, not hang the test."""

    def run() -> None:
        seen = b""
        deadline = time.monotonic() + wait_s
        try:
            while marker not in seen and time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    seen += os.read(master, 1024)
            os.write(master, reply)
        except (OSError, ValueError):
            return  # the test ended and closed the terminal

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def redirect_stdout(monkeypatch) -> io.StringIO:
    """Send the log to a pipe-like sink and leave the terminal on stderr, the
    way `freefall run --live | tee log` looks to the prompt."""
    terminal = sys.stdout
    log = io.StringIO()
    monkeypatch.setattr(sys, "stdout", log)
    monkeypatch.setattr(sys, "stderr", terminal)
    return log


def confirm_send() -> bool:
    cmd = parse_line("press return")
    assert cmd.verb == "press"
    return asyncio.run(terminal_confirm(cmd, Verdict("confirm", reason="sends a message")))


@posix_only
def test_the_confirmation_is_drawn_on_the_terminal_not_in_the_log(tty, monkeypatch):
    master = tty()
    log = redirect_stdout(monkeypatch)
    reader = answer_when_prompted(master, b"[y/N] ", b"y\n")
    assert confirm_send() is True
    reader.join(5)
    assert "[y/N] " not in log.getvalue()


@posix_only
def test_the_live_prompt_is_drawn_on_the_terminal_not_in_the_log(tty, monkeypatch):
    start = AsyncMock(return_value=0)
    monkeypatch.setattr(cli, "_run_async", start)
    master = tty()
    log = redirect_stdout(monkeypatch)
    reader = answer_when_prompted(master, b"to continue: ", b"live\n")
    assert cli.main(["run", "--provider", "ollama:test", "--live", "--text", "hi"]) == 0
    reader.join(5)
    start.assert_awaited_once()
    assert "to continue: " not in log.getvalue()


def test_a_prompt_with_no_terminal_still_goes_to_stdout(monkeypatch):
    stdin = io.StringIO("y\n")
    log = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", log)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    assert confirm_send() is True
    assert "[y/N] " in log.getvalue()


def test_the_prompt_choice_never_raises_on_a_stream_without_isatty(monkeypatch):
    class Bare:
        def write(self, text: str) -> int:
            return len(text)

        def flush(self) -> None:
            return None

    bare = Bare()
    monkeypatch.setattr(sys, "stdout", bare)
    monkeypatch.setattr(sys, "stderr", bare)
    assert terminal.prompt_stream() is bare
