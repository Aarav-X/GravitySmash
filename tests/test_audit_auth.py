"""Mutual auth between brain and client: token handshake, session proof,
loopback refusal, session cap, and the no-decode frame dimension fast path.

Mirrors the socket patterns in test_server.py but imports no mcp, so it runs
where the global mcp 2.x breaks that module.
"""

import asyncio
import hashlib
import hmac
import json
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosedError, InvalidStatus

from freefall.cli import build_parser, cmd_serve, is_loopback_host, serve_refusal
from freefall.config import Config, load_config
from freefall.server import MAX_SESSIONS, Hub, serve_refusal as server_serve_refusal
from freefall.server import serve as server_serve
from freefall.server.session import HEADER, Session, _jpeg_dimensions, brain_auth_proof

TOKEN = "0123456789abcdef" * 4  # 64 chars
WRONG_TOKEN = "fedcba9876543210" * 4
NONCE = "00112233445566778899aabbccddeeff"


def expected_proof(token, nonce_hex):
    return hmac.new(token.encode(), bytes.fromhex(nonce_hex), hashlib.sha256).hexdigest()


def jpeg_bytes(width=128, height=96):
    buf = BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, "JPEG")
    return buf.getvalue()


def frame(seq=1, width=128, height=96):
    return HEADER.pack(1, 0.5, seq) + jpeg_bytes(width, height)


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def until(ws, kind):
    async with asyncio.timeout(5):
        while True:
            event = json.loads(await ws.recv())
            if event["type"] == kind:
                return event["data"]


@asynccontextmanager
async def hub_server(cfg, hook=True):
    hub = Hub(cfg)
    kwargs = dict(process_request=hub.process_request) if hook else {}
    async with ws_serve(hub.websocket, "127.0.0.1", 0, origins=[None], **kwargs) as server:
        port = server.sockets[0].getsockname()[1]
        yield hub, f"ws://127.0.0.1:{port}/v1/session"


async def open_session(uri, token=None, nonce=NONCE):
    headers = [("Authorization", f"Bearer {token}")] if token else None
    ws = await connect(uri, additional_headers=headers, proxy=None)
    data = dict(mode="dry-run", modes=["dry-run", "background", "drive"], displays=[])
    if nonce is not None:
        data["auth_nonce"] = nonce
    await send(ws, "session.create", **data)
    created = await until(ws, "session.created")
    await until(ws, "computer.label.updated")
    return ws, created


# --------------------------------------------------------------------- config


def test_brain_token_from_env_and_never_logged(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_BRAIN_TOKEN", TOKEN)
    cfg = load_config(tmp_path / "no-such-config.toml")
    assert cfg.brain_token == TOKEN
    dumped = json.dumps(cfg.public_dict())
    assert TOKEN not in dumped
    assert cfg.public_dict()["brain_token"] == "<redacted>"


def test_hardcoded_proof_vector():
    # Known answer: HMAC-SHA256(b"secret-token", 16 zero bytes), computed
    # independently of brain_auth_proof.
    assert brain_auth_proof("secret-token", "00" * 16) == (
        "9a71232d3e16d0e10ee81a7aa52a1065abe6858db62123de4f99ea83578db7e9"
    )
    assert brain_auth_proof(TOKEN, NONCE) == expected_proof(TOKEN, NONCE)


# ---------------------------------------------------------------- serve refusal


def test_loopback_hosts():
    for host in ("127.0.0.1", "::1", "localhost", "LOCALHOST"):
        assert is_loopback_host(host)
    for host in ("0.0.0.0", "", None, "192.168.1.5", "example.com"):
        assert not is_loopback_host(host)


def test_serve_refusal_cli_and_server():
    for cfg in (Config(), Config(brain_token="short")):
        refusal = serve_refusal("0.0.0.0", cfg)
        assert refusal and "FREEFALL_BRAIN_TOKEN" in refusal
        assert server_serve_refusal("192.168.1.5", cfg)
    assert serve_refusal("0.0.0.0", Config(brain_token="x" * 32)) is None
    assert serve_refusal("127.0.0.1", Config()) is None  # legacy loopback allowed
    assert serve_refusal("localhost", Config()) is None


def test_cmd_serve_refuses_nonloopback_without_token(monkeypatch, capsys):
    monkeypatch.delenv("FREEFALL_BRAIN_TOKEN", raising=False)
    args = build_parser().parse_args(["serve", "--host", "0.0.0.0"])
    assert cmd_serve(args) == 2
    assert "FREEFALL_BRAIN_TOKEN" in capsys.readouterr().err


def test_server_serve_refuses_nonloopback_without_token():
    async def run():
        with pytest.raises(ValueError, match="FREEFALL_BRAIN_TOKEN"):
            await server_serve("0.0.0.0", 0, Config())

    asyncio.run(run())


# ------------------------------------------------------------- Hub.process_request


class FakeConnection:
    def respond(self, status, text):
        return (status, text)


def test_process_request_unit():
    hub = Hub(Config(brain_token=TOKEN))

    def decision(headers):
        return hub.process_request(FakeConnection(), SimpleNamespace(headers=headers, path="/v1/session"))

    assert decision({"Authorization": f"Bearer {TOKEN}"}) is None
    assert decision({"Authorization": f"Bearer {WRONG_TOKEN}"}) == (401, "unauthorized\n")
    assert decision({}) == (401, "unauthorized\n")
    assert decision({"authorization": f"bearer {TOKEN}"}) is None
    # Over the cap: even a correct token gets the generic 503.
    hub.sessions = {object() for _ in range(MAX_SESSIONS)}
    assert decision({"Authorization": f"Bearer {TOKEN}"}) == (503, "too many sessions\n")


# ------------------------------------------------------------------ handshake


def test_token_required_when_configured():
    async def run():
        cfg = Config(provider="fake", decider="fake", stt="fake:search", brain_token=TOKEN)
        async with hub_server(cfg) as (_hub, uri):
            for token in (None, WRONG_TOKEN):
                headers = [("Authorization", f"Bearer {token}")] if token else None
                with pytest.raises(InvalidStatus) as exc:
                    await connect(uri, additional_headers=headers, proxy=None)
                assert exc.value.response.status_code == 401

    asyncio.run(run())


def test_correct_header_accepted_and_proof_verifies():
    async def run():
        cfg = Config(provider="fake", decider="fake", stt="fake:search", brain_token=TOKEN)
        async with hub_server(cfg) as (_hub, uri):
            ws, created = await open_session(uri, token=TOKEN)
            try:
                assert created["auth_proof"] == expected_proof(TOKEN, NONCE)
                assert created["auth_proof"] != expected_proof(WRONG_TOKEN, NONCE)
            finally:
                await ws.close()

    asyncio.run(run())


def test_handler_rejects_without_hook():
    # Servers started as unix_serve(hub.websocket, ...) have no process_request
    # hook; the handler itself must still refuse a bad/absent token.
    async def run():
        cfg = Config(provider="fake", decider="fake", stt="fake:search", brain_token=TOKEN)
        async with hub_server(cfg, hook=False) as (_hub, uri):
            async with connect(uri, proxy=None) as ws:
                with pytest.raises(ConnectionClosedError):
                    await asyncio.wait_for(ws.recv(), 5)
                await ws.wait_closed()
                assert ws.close_code == 1008

    asyncio.run(run())


def test_legacy_loopback_no_token_still_works():
    async def run():
        cfg = Config(provider="fake", decider="fake", stt="fake:search")
        async with hub_server(cfg) as (_hub, uri):
            ws, created = await open_session(uri, token=None)
            try:
                assert created["brain"] == "freefall/0.2"
                assert "auth_proof" not in created  # no token configured: no proof
            finally:
                await ws.close()

    asyncio.run(run())


def test_session_cap_rejects_ninth():
    async def run():
        cfg = Config(provider="fake", decider="fake", stt="fake:search", brain_token=TOKEN)
        async with hub_server(cfg) as (hub, uri):
            clients = []
            try:
                for _ in range(MAX_SESSIONS):
                    ws, _created = await open_session(uri, token=TOKEN)
                    clients.append(ws)
                assert len(hub.sessions) == MAX_SESSIONS
                with pytest.raises(InvalidStatus) as exc:
                    await connect(
                        uri,
                        additional_headers=[("Authorization", f"Bearer {TOKEN}")],
                        proxy=None,
                    )
                assert exc.value.response.status_code == 503
                assert len(hub.sessions) == MAX_SESSIONS
            finally:
                for ws in clients:
                    await ws.close()

    asyncio.run(run())


# ------------------------------------------------------------ Session.create proof


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send(self, msg):
        self.sent.append(msg)


async def created_for(cfg, data):
    ws = FakeWS()
    s = Session(cfg, ws)
    try:
        await s.create(data)
        events = [json.loads(m) for m in ws.sent]
        return next(e["data"] for e in events if e["type"] == "session.created")
    finally:
        s.tasks.close()


def test_session_created_proof_and_wrong_token():
    async def run():
        data = dict(mode="dry-run", modes=["dry-run"], displays=[], auth_nonce=NONCE)
        good = await created_for(Config(brain_token=TOKEN), data)
        assert good["auth_proof"] == expected_proof(TOKEN, NONCE)
        # A brain holding a different token produces a proof that does not
        # verify against ours (and vice versa).
        wrong = await created_for(Config(brain_token=WRONG_TOKEN), data)
        assert wrong["auth_proof"] == expected_proof(WRONG_TOKEN, NONCE)
        assert wrong["auth_proof"] != expected_proof(TOKEN, NONCE)

    asyncio.run(run())


def test_malformed_nonce_no_crash_no_proof():
    async def run():
        for nonce in ("zz", "aa b", "abc", "", "aa" * 65, 123, None, ["aa"]):
            data = dict(mode="dry-run", modes=["dry-run"], displays=[], auth_nonce=nonce)
            created = await created_for(Config(brain_token=TOKEN), data)
            assert "auth_proof" not in created, nonce
            assert brain_auth_proof(TOKEN, nonce) is None

    asyncio.run(run())


# ---------------------------------------------------------------- frame dimensions


def test_jpeg_sof_dimensions():
    assert _jpeg_dimensions(jpeg_bytes(128, 96)) == (128, 96)
    assert _jpeg_dimensions(jpeg_bytes(64, 48)) == (64, 48)
    assert _jpeg_dimensions(b"bad") is None
    assert _jpeg_dimensions(b"\xff\xd8\xff") is None


def test_media_uses_sof_without_pil_decode(monkeypatch):
    payload = frame(1)
    s = Session(Config())

    def boom(*a, **kw):
        raise AssertionError("PIL decode must not run on the SOF path")

    monkeypatch.setattr(Image, "open", boom)
    try:
        s.media(payload)
        newest = s.ring.newest()
        assert (newest.width, newest.height) == (128, 96)
    finally:
        s.tasks.close()


def test_media_meta_dims_before_and_after_frame():
    async def run():
        s = Session(Config())
        try:
            # Meta first: sane client dims win over the encoded size.
            await s.receive(json.dumps(
                {"type": "media.frame.meta",
                 "data": {"seq": 7, "width": 64, "height": 48}}))
            s.media(frame(7))
            assert (s.ring.newest().width, s.ring.newest().height) == (64, 48)
            # Meta after: the already-pushed ring frame is patched.
            s.media(frame(8))
            assert (s.ring.newest().width, s.ring.newest().height) == (128, 96)
            await s.receive(json.dumps(
                {"type": "media.frame.meta",
                 "data": {"seq": 8, "width": 32, "height": 24}}))
            assert (s.ring.newest().width, s.ring.newest().height) == (32, 24)
            # Insane meta dims are ignored in favour of the SOF size.
            await s.receive(json.dumps(
                {"type": "media.frame.meta",
                 "data": {"seq": 9, "width": 99999, "height": 99999}}))
            s.media(frame(9))
            assert (s.ring.newest().width, s.ring.newest().height) == (128, 96)
        finally:
            s.tasks.close()

    asyncio.run(run())


def test_media_oversize_sof_rejected_before_decode(monkeypatch):
    # A hand-built SOF0 segment claiming 5000x4000 (20MP > 16MP cap).
    payload = (
        b"\xff\xd8" + b"\xff\xc0" + (17).to_bytes(2, "big") + bytes([8])
        + (4000).to_bytes(2, "big") + (5000).to_bytes(2, "big") + b"\x03\x01\x22\x00"
    )
    assert _jpeg_dimensions(payload) == (5000, 4000)
    s = Session(Config())
    try:
        with pytest.raises(ValueError, match="frame too large"):
            s.media(HEADER.pack(1, 0.5, 1) + payload)
        assert s.ring.newest() is None
    finally:
        s.tasks.close()
