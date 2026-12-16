"""Link commands use the normal gate. No browser, mail app or provider is run."""

import asyncio

import pytest

from freefall import instant
from freefall.commands import Command, Rejected, parse_line, quote
from freefall.open_links import has_scheme, instant_link, link_error
from freefall.safety.gate import SafetyGate
from test_brain import make
from test_instant import ack, client, send, until
from brain_host import as_brain_host


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    # The gates in this file name macOS: the brain reads key names like a Mac
    # on every runner (tests/conftest.py).
    as_brain_host(monkeypatch, "macos")


@pytest.mark.parametrize(
    "request_text, address",
    [
        ("open example.com", "https://example.com"),
        ("Open github.com/trending", "https://github.com/trending"),
        ('please open "example.com/path?q=one&sort=two#top"', "https://example.com/path?q=one&sort=two#top"),
        ("open http://example.org:8080/a", "http://example.org:8080/a"),
        ("open https://example.org/a!", "https://example.org/a!"),
        ("open HTTPS://example.org", "HTTPS://example.org"),
        ("open example.org:8443/path", "https://example.org:8443/path"),
        (
            "open mailto:me@example.org?subject=Hi%20there&body=Hello",
            "mailto:me@example.org?subject=Hi%20there&body=Hello",
        ),
    ],
)
def test_instant_link_is_one_gated_command(request_text, address):
    lines = instant.plan(instant.match(request_text), 640, 400)
    assert lines == ["open " + quote(address)]
    command = parse_line(lines[0])
    assert isinstance(command, Command) and command.args["text"] == address
    assert SafetyGate(platform="macos").needs_risk_check(command)


@pytest.mark.parametrize("address", ["file:///tmp/test", "ftp://example.org", "custom:abc", "data:text/plain,hello"])
def test_unknown_scheme_never_falls_back_to_a_planner(address):
    cmd = parse_line("open " + quote(address))
    assert isinstance(cmd, Rejected) and "open_scheme_refused" in cmd.reason
    with pytest.raises(instant.InstantError, match="open_scheme_refused"):
        instant.plan(instant.match("open " + address), 640, 400)


@pytest.mark.parametrize(
    "address",
    [
        "https:///missing",
        "http://user@example.org",
        "https://example.org:99999",
        "https://example.org/%00",
        "https://example.org/%zz",
        "https://example.org/a b",
        "mailto://other@example.org",
        "mailto:a@example.org?attach=example",
        "mailto:a@example.org?subject=test%0D%0Aheader",
        "mailto:missing",
    ],
)
def test_malformed_link_is_rejected(address):
    assert isinstance(parse_line("open " + quote(address)), Rejected)


def test_app_folder_and_longer_tasks_keep_their_meaning():
    for name in ["Safari.app", "com.apple.Safari", "README.md", "Downloads", "~/example.com", "/tmp/example.org"]:
        assert instant.match("open " + name).text == name
    assert instant.match("open example.com and find the docs") is None


def test_url_is_not_compared_to_the_frontmost_app_name():
    brain, _, backend, _ = make('open "https://example.org"\ndone "opened"\n', dry_run=False, verify_done=False)
    brain.frontmost_app = lambda: "Safari"
    result = asyncio.run(brain.run("show the site"))
    assert result.timings[0].command == 'open "https://example.org"'
    assert result.timings[0].extra["verdict"] == "allow"
    assert brain._app_check() is None
    assert not backend.posted


def test_wire_opens_without_planner_and_refuses_unknown_scheme():
    async def run():
        async with client("dry-run", decider="local") as (ws, session):
            await send(ws, "input.text.append", text="open example.com")
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["line"] == 'open "https://example.com"' and command["mode"] == "dry-run"
            await ack(ws, command)
            await asyncio.wait_for(session.job, 2)
            await send(ws, "input.text.append", text="open custom:unknown")
            assert "open_scheme_refused" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(session.job, 2)

    asyncio.run(asyncio.wait_for(run(), 6))


@pytest.mark.parametrize(
    "path",
    [
        "C:\\Users\\me\\Documents",
        "c:\\Users\\me\\report.txt",
        "D:/Projects/sample",
        "C:\\",
        "C:",
        "c:/",
    ],
)
def test_windows_drive_path_is_a_path_not_a_scheme(path):
    # A drive letter looks like a one-letter scheme ("c:"). It names a folder or
    # file on Windows, so the client resolves it like any other path.
    assert link_error(path) is None
    assert not has_scheme(path)
    cmd = parse_line("open " + quote(path))
    assert isinstance(cmd, Command) and cmd.args["text"] == path
    assert instant_link(path) is None
    # Never refused as a scheme on the instant path; the planner sends it as a path.
    assert instant.match("open " + quote(path)) is None


def test_drive_path_with_surrounding_spaces_is_still_a_path():
    assert not has_scheme("  C:\\Users\\me  ")
    assert link_error("  C:\\Users\\me  ") is None


@pytest.mark.parametrize("address", ["c:foo", "cd:/x", "x-y:/z", "file:///C:/Users"])
def test_scheme_rules_still_refuse_real_schemes(address):
    assert has_scheme(address)
    assert link_error(address) is not None


def test_drive_path_open_reaches_the_client_and_records_the_path_as_opened():
    script = 'open "C:\\\\Users\\\\me\\\\Documents"\ndone "opened"\n'
    brain, _, _, _ = make(script, dry_run=False, verify_done=False)
    result = asyncio.run(brain.run("open my documents folder"))
    assert result.timings[0].command == 'open "C:\\\\Users\\\\me\\\\Documents"'
    assert "error" not in result.timings[0].extra
    assert brain._opened == "C:\\Users\\me\\Documents"
