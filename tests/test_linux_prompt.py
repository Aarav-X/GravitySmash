"""Platform-specific planner prompt and ChatGPT tool description tests."""
from __future__ import annotations

import sys

from freefall.brain import prompt
from freefall.providers import chatgpt


def test_platform_prompt_selects_linux_shortcuts(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    text = prompt._platform_prompt()
    assert "operates a Linux computer" in text
    assert "ctrl+t" in text
    assert "ctrl+l" in text
    assert "Never press cmd, super, or win" in text
    assert "cmd+t" not in text
    assert "cmd+l" not in text


def test_platform_prompt_preserves_macos_and_windows(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    mac = prompt._platform_prompt()
    assert "operates a macOS computer" in mac
    assert "cmd+t" in mac

    monkeypatch.setattr(sys, "platform", "win32")
    win = prompt._platform_prompt()
    assert "operates a Windows computer" in win
    assert "ctrl+t" in win


def test_chatgpt_tool_description_uses_ctrl_off_macos() -> None:
    mac = chatgpt._tool_description("darwin")
    assert "on the user's Mac" in mac
    assert "press cmd+t" in mac

    for plat in ("linux", "win32"):
        other = chatgpt._tool_description(plat)
        assert "on the user's computer" in other
        assert "press ctrl+t" in other
        assert "press cmd+t" not in other
