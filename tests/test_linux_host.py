"""Linux as a host OS: prompt choice, safety gate rules, key names, doctor."""
from __future__ import annotations

import asyncio
import sys

import pytest

from freefall import cli, host
from freefall.act.keys import normalize_key
from freefall.brain import prompt
from freefall.commands import parse_line
from freefall.live.agent import live_prompt
from freefall.providers.gemini_computer_use import normalize_gemini_key
from freefall.safety.gate import SafetyGate


class _NoDecider:
    name = "none"

    def __init__(self):
        self.calls = 0

    async def decide(self, questions, text="", images=None):
        self.calls += 1
        raise RuntimeError("no decider in tests")


@pytest.fixture
def on(monkeypatch):
    def set_platform(name):
        monkeypatch.setattr(sys, "platform", name)

    return set_platform


@pytest.mark.parametrize("plat,expected,mod,label", [
    ("darwin", "mac", "cmd", "Mac"),
    ("win32", "windows", "ctrl", "Windows PC"),
    ("linux", "linux", "ctrl", "Linux desktop"),
])
def test_host_helper(on, plat, expected, mod, label):
    on(plat)
    assert host.os_name() == expected
    assert host.primary_mod() == mod
    assert host.name() == label


def test_planner_prompt_per_os(on):
    on("darwin")
    assert prompt.system_prompt() == prompt._MAC_PROMPT
    on("win32")
    assert prompt.system_prompt() == prompt._WINDOWS_PROMPT
    on("linux")
    text = prompt.system_prompt()
    assert text == prompt._LINUX_PROMPT
    assert "operates a Linux computer" in text
    assert "press ctrl+l" in text and "super" in text
    for word in ("cmd+", "open Start", "press win", "Notepad", "PowerShell", "Spotlight"):
        assert word not in text, word


def test_guide_and_live_prompts_name_linux(on):
    on("linux")
    assert "on their Linux desktop." in prompt.system_prompt(guide=True)
    live = live_prompt()
    assert "user's Linux desktop" in live and "press ctrl+a" in live and "cmd+" not in live
    on("darwin")
    assert "on their Mac." in prompt.system_prompt(guide=True)
    assert "user's Mac" in live_prompt() and "press cmd+a" in live_prompt()
    on("win32")
    assert "user's Windows PC" in live_prompt() and "press ctrl+a" in live_prompt()


def test_linux_keys_match_windows(on):
    on("linux")
    assert normalize_key("delete") == "forwarddelete"
    assert normalize_key("backspace") == "delete"
    assert normalize_gemini_key("BackSpace") == "backspace"
    assert normalize_gemini_key("Delete") == "forwarddelete"


def _check(line):
    gate = SafetyGate(_NoDecider())
    return asyncio.run(gate.check(parse_line(line)))


@pytest.mark.parametrize("text", [
    "sudo apt remove firefox",
    "rm -rf ~/Documents",
    "pkexec bash",
    "systemctl reboot",
    "ls; shutdown -h now",
    "echo x && /usr/sbin/reboot",
    "cat img > /dev/sda",
    "chmod -R 777 /",
    "kill -9 -1",
    "wipefs -a /dev/nvme0n1",
    "run0",
    "run0 bash",
    "loginctl poweroff",
    "loginctl reboot",
    "loginctl halt",
    "loginctl kexec",
    "loginctl suspend",
    "loginctl hibernate",
    "busybox reboot",
    "busybox poweroff",
    "busybox halt",
])
def test_linux_denies_dangerous_shell_text(on, text):
    on("linux")
    assert _check(f"type {text!r}".replace("'", '"')).action == "deny"


@pytest.mark.parametrize("text", [
    "env shutdown now",
    "env FOO=1 shutdown now",
    "env -i PATH=/bin reboot",
    "env -u HOME su -",
    "/usr/bin/env reboot",
    "nohup reboot",
    "nohup setsid reboot",
    "exec su -",
    "exec -a x su root",
    "time reboot",
    "time sudo -i",
    "time -p poweroff",
    "command -p su -",
    "command reboot",
    "nice -n 10 reboot",
    "nice -5 halt",
    "nice --adjustment=5 loginctl poweroff",
    "setsid -f shutdown -h now",
    "ls; nohup env A=1 nice -n 5 /sbin/reboot",
    "env busybox reboot",
    "nohup run0 bash",
    "FOO=1 reboot",
    "A=1 B=2 shutdown now",
    "x; LANG=C su -",
    "nohup LANG=C reboot",
])
def test_linux_denies_after_wrapper_words(on, text):
    on("linux")
    assert _check(f"type {text!r}".replace("'", '"')).action == "deny"


@pytest.mark.parametrize("text", [
    "please reboot the router after lunch",
    "the halting problem",
    "su casa",
    "the env is ready",
    "nice work, reboot later?",
    "time to reboot the router",
    "command not found: reboot",
    "nohup is a unix tool",
    "exec summary for the team",
    "the run0 tool needs polkit",
    "busybox has many applets",
    "loginctl list-sessions",
])
def test_linux_allows_prose(on, text):
    on("linux")
    assert _check(f'type "{text}"').action != "deny"


def test_linux_deny_rules_only_on_linux(on):
    on("darwin")
    assert _check('type "systemctl reboot"').action != "deny"


@pytest.mark.parametrize("line", ["press shift+delete", "press ctrl+alt+backspace", "press ctrl+alt+del"])
def test_linux_confirm_combos(on, line):
    on("linux")
    assert _check(line).action == "confirm"


def test_linux_safe_combos_skip_decider(on):
    on("linux")
    d = _NoDecider()
    gate = SafetyGate(d)
    for line in ("press ctrl+l", "press ctrl+t", "press ctrl+c", "press alt+tab", "press ctrl+shift+t", "press down"):
        assert asyncio.run(gate.check(parse_line(line))).action == "allow", line
    assert d.calls == 0
    # cmd combos are not safe shortcuts on Linux: they go to the risk check.
    assert gate.needs_risk_check(parse_line("press cmd+l"))
    assert gate.needs_risk_check(parse_line("press super+l"))


def test_linux_capture_and_input_point_to_client(on):
    on("linux")
    from freefall.act.backend import live_backend
    from freefall.capture.backends import CaptureError, make_backend
    from freefall.capture.displays import list_displays

    with pytest.raises(CaptureError, match="freefall-linux"):
        make_backend()
    with pytest.raises(RuntimeError, match="freefall serve"):
        list_displays()
    with pytest.raises(RuntimeError, match="clients/linux"):
        live_backend()


def test_linux_doctor(on, monkeypatch, capsys):
    on("linux")
    for env in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(env, raising=False)

    async def no_servers(cfg, transport=None):
        return []

    monkeypatch.setattr(cli, "_local_servers", no_servers)
    monkeypatch.setattr(cli, "_port_open", lambda h, p: False)
    monkeypatch.setattr(cli, "app_selection", lambda: pytest.fail("no Freefall.app lookup on Linux"))
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "Host: Linux (brain only)" in out
    assert "cargo build --release -p freefall-linux --manifest-path clients/Cargo.toml" in out
    assert "System Settings" not in out and "Displays:" not in out
    assert "not running (start with freefall serve)" in out
