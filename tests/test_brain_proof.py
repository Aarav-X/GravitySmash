"""The app's proof that the program on the brain port is the brain it started."""

import asyncio
import io
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve as listen

from ws_test_server import socket_dir

from freefall import server
from freefall.cli import build_parser
from freefall.config import Config
from freefall.server import proof

SECRET = "ab" * 32
CHALLENGE = "cd" * 32
# BrainProofTests.swift checks the same value: both halves must agree.
EXPECTED = "9897321347a57a92b82c990633f859ca729c63e1766ed3764335ba231cf480c8"


def test_proof_matches_the_swift_client():
    assert proof.prove(SECRET, CHALLENGE) == EXPECTED


def test_secret_is_only_the_first_line():
    stream = io.BytesIO(SECRET.encode() + b"\nrest")
    assert proof.read_secret(stream) == SECRET
    assert stream.read() == b"rest"  # left for exit_with_app


@pytest.mark.parametrize("line", [b"", b"\n", b"short\n", b"AB" * 32 + b"\n", b"ab" * 40 + b"\n"])
def test_a_bad_secret_is_refused_and_never_echoed(line):
    with pytest.raises(ValueError) as error:
        proof.read_secret(io.BytesIO(line))
    assert line.strip() == b"" or line.strip().decode() not in str(error.value)


def upgrade_headers(monkeypatch, app_secret, *challenges):
    """Headers the real server returns on the upgrade."""

    async def run():
        ready = asyncio.get_running_loop().create_future()

        @asynccontextmanager
        async def capture_port(*args, **kwargs):
            async with listen(*args, **kwargs) as listener:
                ready.set_result(listener.sockets[0].getsockname()[1])
                yield listener

        monkeypatch.setattr(server, "listen", capture_port)
        monkeypatch.setattr(server, "socket_path", lambda port: Path(directory) / "test.sock")
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config(), app_secret=app_secret))
        try:
            uri = f"ws://127.0.0.1:{await asyncio.wait_for(ready, 5)}/v1/session"
            headers = [(proof.CHALLENGE_HEADER, c) for c in challenges]
            async with connect(uri, additional_headers=headers, proxy=None) as ws:
                return ws.response.headers
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with socket_dir() as directory:
        return asyncio.run(run())


def test_the_apps_brain_answers_a_challenge(monkeypatch):
    headers = upgrade_headers(monkeypatch, SECRET, CHALLENGE)
    assert headers[proof.PROOF_HEADER] == EXPECTED
    assert SECRET not in str(headers)


@pytest.mark.parametrize(
    "app_secret,challenges",
    [(None, [CHALLENGE]), (SECRET, []), (SECRET, ["short"]), (SECRET, [CHALLENGE, CHALLENGE])],
)
def test_no_proof_without_a_secret_or_one_valid_challenge(monkeypatch, app_secret, challenges):
    assert proof.PROOF_HEADER not in upgrade_headers(monkeypatch, app_secret, *challenges)


class _Stdin:
    def __init__(self, data):
        self.buffer = io.BytesIO(data)


def test_serve_hands_the_secret_to_the_server(monkeypatch):
    seen = {}

    async def fake_serve(*args, **kwargs):
        seen.update(kwargs)

    monkeypatch.setattr("freefall.server.serve", fake_serve)
    args = build_parser().parse_args(["serve", "--provider", "fake:demo", "--decider", "local"])
    monkeypatch.delenv(proof.ENV_FLAG, raising=False)
    assert args.func(args) in (None, 0) and seen["app_secret"] is None  # run by hand: as before

    monkeypatch.setenv(proof.ENV_FLAG, "1")
    monkeypatch.setattr("sys.stdin", _Stdin(SECRET.encode() + b"\n"))
    assert args.func(args) in (None, 0) and seen["app_secret"] == SECRET


def test_serve_stops_when_the_app_sent_no_secret(monkeypatch, capsys):
    monkeypatch.setenv(proof.ENV_FLAG, "1")
    monkeypatch.setattr("sys.stdin", _Stdin(b""))
    args = build_parser().parse_args(["serve", "--provider", "fake:demo", "--decider", "local"])
    assert args.func(args) == 2
    assert "did not send its proof secret" in capsys.readouterr().err
