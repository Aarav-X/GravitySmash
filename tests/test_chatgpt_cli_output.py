"""What a Codex CLI status command can do to the caller with its output.

`_run` runs `codex login status`, `codex features list` and `codex mcp list
--json`. Its output comes from another program, so it is bytes to be bounded
and decoded leniently, never trusted text: before this, a non-UTF-8 byte raised
UnicodeDecodeError out of the caller, and a CLI that printed without end was
held whole in memory.
"""

from __future__ import annotations

import sys

from freefall.providers import chatgpt


def test_status_output_that_is_not_utf8_does_not_crash_the_caller():
    r = chatgpt._run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'chatgpt \\xff\\xfe')"])
    assert r is not None
    assert r.returncode == 0
    assert "chatgpt" in r.stdout


def test_status_output_past_the_cap_is_refused_instead_of_held():
    # About 5 MB, more than MAX_OUTPUT_BYTES, printed by a CLI that keeps going.
    r = chatgpt._run([sys.executable, "-c", "import sys; sys.stdout.write('x' * (5 * 1024 * 1024))"])
    assert r is None


def test_status_output_within_the_cap_comes_back_whole():
    r = chatgpt._run([sys.executable, "-c", "print('signed in with chatgpt')"])
    assert r is not None
    assert r.returncode == 0
    assert r.stdout.strip() == "signed in with chatgpt"
    assert r.stderr == ""


def test_stderr_stays_separate_so_a_warning_cannot_break_json():
    # `codex mcp list --json` is parsed as JSON from stdout alone.
    r = chatgpt._run(
        [sys.executable, "-c", "import sys; print('[]'); sys.stderr.write('a warning\\n')"],
    )
    assert r is not None
    assert r.stdout.strip() == "[]"
    assert "warning" in r.stderr


def test_a_cli_that_never_answers_gives_up_at_the_timeout():
    r = chatgpt._run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.2)
    assert r is None
