"""Gemini's generated Select All shortcut belongs to the client keyboard."""

import asyncio
from types import SimpleNamespace

import pytest

from freefall import platforms
from freefall.config import Config
from freefall.providers import Message, gemini_computer_use
from freefall.server.session import Session


@pytest.mark.parametrize(
    ("host", "platform", "shortcut"),
    [
        ("darwin", "windows", "ctrl+a"),
        ("darwin", "linux", "ctrl+a"),
        ("win32", "macos", "cmd+a"),
        ("win32", None, "ctrl+a"),
        ("darwin", None, "cmd+a"),
    ],
)
def test_clear_before_typing_uses_the_session_keyboard(monkeypatch, host, platform, shortcut):
    async def events(*args, **kwargs):
        call = {"name": "type_text_at", "args": {"text": "new", "clear_before_typing": True}}
        yield {"candidates": [{"content": {"parts": [{"functionCall": call}]}}]}

    brain_os = SimpleNamespace(platform=host)
    monkeypatch.setattr(platforms, "sys", brain_os)
    monkeypatch.setattr(gemini_computer_use, "sys", brain_os, raising=False)
    monkeypatch.setattr(gemini_computer_use, "sse_json", events)
    monkeypatch.setattr(Config, "api_key", lambda *_: "offline")

    async def commands():
        session = Session(Config(provider="gemini-computer-use:test", decider="fake"))
        try:
            client = {"platform": platform} if platform else {}
            await session.create({"mode": "dry-run", **client})
            provider = session.brain(planning=True).provider
            return [line.strip() async for line in provider.stream([Message("user", "replace the text")])]
        finally:
            session.tasks.close()

    assert asyncio.run(commands()) == [f"press {shortcut}", "press delete", 'type "new"']
