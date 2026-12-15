"""Issue #86: Background mode never plans global shortcuts, and in Drive mode
`done` after `open "App"` is checked against the frontmost app. (The prompt
side, open "Name" for the macOS app client, is in test_background_recovery.)"""

import asyncio
import json

import pytest

from freefall.brain.loop import global_shortcut, same_app
from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.server.session import Session
from freefall.types import Frame

from test_brain import make


def keys_down(backend):
    return [e.key for e in backend.posted if e.kind == "key_down"]


def press(keys):
    return parse_line(f"press {keys}", width=100, height=100)


def test_global_shortcuts_are_recognised_per_platform():
    for keys in ("cmd+space", "cmd+tab", "cmd+shift+tab", "option+cmd+space"):
        assert global_shortcut(press(keys), "macos"), keys
    for keys in ("cmd+l", "space", "ctrl+space"):  # ctrl+space: an editor's completion
        assert not global_shortcut(press(keys), "macos"), keys
    for keys in ("win", "win+s", "win+r", "alt+tab", "alt+shift+tab", "ctrl+esc"):
        assert global_shortcut(press(keys), "windows"), keys
    for keys in ("ctrl+l", "alt+f4", "ctrl+space"):
        assert not global_shortcut(press(keys), "windows"), keys
    for keys in ("super", "super+space", "alt+tab", "alt+f2"):
        assert global_shortcut(press(keys), "linux"), keys
    assert not global_shortcut(press("ctrl+t"), "linux")
    assert not global_shortcut(parse_line('type "cmd+space"', width=100, height=100), "macos")


def test_background_refusal_on_windows_does_not_suggest_open():
    scripts = ['press alt+tab\ndone "switched"\n', 'click 10 10\ndone "ok"\n']
    brain, provider, backend, _ = make(
        scripts,
        background=True,
        platform="windows",
        app_client=True,
        app_response_timeout_s=0.05,
        early_done_threshold=None,
    )
    brain.cfg.dry_run = False
    asyncio.run(brain.run("switch to Notepad"))
    ctx2 = provider.calls[1]["messages"][1].content
    refusal = next(line for line in ctx2.splitlines() if "refused: in Background mode" in line)
    assert "open" not in refusal.split("refused:")[1]


def test_background_refuses_spotlight_and_skips_the_rest_of_the_turn():
    scripts = [
        'press cmd+space\ntype "Google Chrome"\npress return\ndone "Opened Google Chrome."\n',
        'open "Google Chrome"\ndone "Opened Google Chrome."\n',
    ]
    brain, provider, backend, _ = make(
        scripts,
        background=True,
        platform="macos",
        app_client=True,
        app_response_timeout_s=0.05,
        early_done_threshold=None,
    )
    brain.cfg.dry_run = False
    brain.frontmost_app = lambda: "Google Chrome"
    result = asyncio.run(brain.run("Can you open up Google Chrome?"))
    # Nothing from the Spotlight turn reached the app, and its done was not taken.
    assert backend.posted == []
    assert result.status == "done" and result.turns == 2
    ctx2 = provider.calls[1]["messages"][1].content
    assert "refused: in Background mode" in ctx2 and 'open "App Name"' in ctx2
    assert "(skipped: an earlier line was refused)" in ctx2


def test_spotlight_still_runs_outside_background_mode():
    brain, provider, backend, _ = make(['press cmd+space\ndone "ok"\n'])
    asyncio.run(brain.run("t"))
    assert "space" in keys_down(backend)


def test_same_app_matching():
    assert same_app("Google Chrome", "Google Chrome")
    assert same_app("Chrome", "Google Chrome")
    assert same_app("Chrome", "Google Chrome", confirmed_app=True)
    assert same_app("Downloads", "Finder")  # a folder opens in Finder
    assert not same_app("Google Chrome", "Safari")


@pytest.mark.parametrize(
    "target, observed, expected",
    [
        ("Safari", {"open": "app"}, ("unverified", 0.0, 2)),
        ("Path Finder", {"open": "app"}, ("unverified", 0.0, 2)),
        ("Finder.app", {"open": "app"}, ("done", 0.95, 1)),
        ("com.apple.finder", {"open": "app"}, ("done", 0.95, 1)),
        ("com.apple.finder.app", {"open": "app"}, ("unverified", 0.0, 2)),
        ("Downloads", {"open": "folder"}, ("done", 0.95, 1)),
        ("Safari", None, ("done", 0.95, 1)),
        ("Safari", {"open": "unknown"}, ("done", 0.95, 1)),
        ("Safari", "app", ("done", 0.95, 1)),
    ],
)
def test_open_ack_with_finder_in_front(target, observed, expected):
    class Client:
        async def send(self, msg):
            event = json.loads(msg)
            if event["type"] == "computer.commands":
                cmd = event["data"]["cmds"][0]
                ack = dict(cmd_id=cmd["cmd_id"], ok=True, at=1)
                if cmd["line"].startswith("open ") and observed is not None:
                    ack["observed"] = observed
                await s.receive(json.dumps(dict(type="computer.command.results", data=dict(results=[ack]))))

    s = Session(Config(decider="fake", max_turns=2, app_response_timeout_s=0.05, app_notes=False), ws=Client())

    async def run():
        try:
            await s.create(dict(mode="drive", modes=["drive"], drive_consent=True, platform="macos"))
            s.state["frontmost_app"] = "Finder"
            s.ring.push(Frame(b"jpeg", 128, 96, s.clock.now()))
            # Early verification runs after open. Only a refusal lets the explicit done run.
            brain = s.brain(model=FakeProvider(script=[f'open "{target}"\n', 'done "opened"\n']))
            brain.decider.answers.update(risk=0, step_done=0.95)
            return await brain.run(f"Open {target} and bring it to the front")
        finally:
            await s.close()

    result = asyncio.run(run())
    assert (result.status, result.verified_p, result.turns) == expected


def test_done_after_open_is_refused_while_another_app_is_in_front():
    scripts = [
        'open "Google Chrome"\ndone "Opened Google Chrome."\n',
        'open "Google Chrome"\ndone "Opened Google Chrome."\n',
    ]
    decider = FakeDecider({"risk": 0, "step_done": 0.95})  # the pixel judge alone would pass it
    brain, provider, backend, _ = make(
        scripts, decider=decider, max_turns=2, app_response_timeout_s=0.05, early_done_threshold=None
    )
    brain.cfg.dry_run = False
    brain.frontmost_app = lambda: "Safari"
    result = asyncio.run(brain.run("open Google Chrome"))
    assert result.status == "unverified" and result.verified_p == 0.0
    ctx2 = provider.calls[1]["messages"][1].content
    assert '"Google Chrome" is not in front (the frontmost app is "Safari")' in ctx2


def test_background_done_after_open_is_not_checked_against_the_front_app():
    # Background opens the app without bringing it forward: the user's own app
    # stays in front, and that must not fail the task or keep it acting.
    decider = FakeDecider({"risk": 0, "step_done": 0.95})
    brain, provider, backend, _ = make(
        ['open "Google Chrome"\ndone "Opened Google Chrome."\n'],
        decider=decider,
        background=True,
        platform="macos",
        app_client=True,
        max_turns=3,
        app_response_timeout_s=0.05,
        early_done_threshold=None,
    )
    brain.cfg.dry_run = False
    brain.frontmost_app = lambda: "Safari"
    result = asyncio.run(brain.run("open Google Chrome"))
    assert result.status == "done" and result.turns == 1
    assert len(provider.calls) == 1
    assert brain._app_check() is None


def test_done_after_open_passes_when_the_app_is_in_front():
    brain, provider, backend, _ = make(['open "Chrome"\ndone "Opened Chrome."\n'], app_response_timeout_s=0.05)
    brain.cfg.dry_run = False
    brain.frontmost_app = lambda: "Google Chrome"
    result = asyncio.run(brain.run("open Chrome"))
    assert result.status == "done" and result.turns == 1


def test_done_check_is_skipped_when_the_front_app_is_unknown_or_dry_run():
    for dry, front in ((False, None), (True, "Safari")):
        brain, provider, backend, _ = make(['open "Google Chrome"\ndone "ok"\n'], app_response_timeout_s=0.05)
        brain.cfg.dry_run = dry
        brain.frontmost_app = lambda front=front: front
        result = asyncio.run(brain.run("open Google Chrome"))
        assert result.status == "done"


def test_session_brain_knows_background_mode_and_the_reported_front_app():
    s = Session(Config(provider="fake:demo", decider="fake"))
    try:
        s.mode = "background"
        b = s.brain()
        assert b.cfg.background and b.frontmost_app() is None
        s.state["frontmost_app"] = "Google Chrome"
        assert b.frontmost_app() == "Google Chrome"
        s.mode = "drive"
        assert not s.brain().cfg.background
    finally:
        s.tasks.close()
