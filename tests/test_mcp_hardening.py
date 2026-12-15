import asyncio
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx

import freefall.mcp as fm
from freefall.decide.openai_decisions import OpenAIDecisions
from freefall.providers.base import ProviderError
from freefall.types import Frame  # noqa: F401


class FakeWriter:
    def __init__(self):
        self.sent, self.closed, self.waited = b"", False, False

    def write(self, data):
        self.sent += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def wait_closed(self):
        self.waited = True


def reader(data: bytes):
    r = asyncio.StreamReader()
    r.feed_data(data)
    r.feed_eof()
    return r


class BridgeTests(IsolatedAsyncioTestCase):
    async def exchange(self, data):
        w = FakeWriter()
        return await fm.Bridge()._exchange(reader(data), w, {"op": "x"}), w

    async def test_ok_closes_and_waits(self):
        resp, w = await self.exchange(b'{"value": 1}\n')
        self.assertEqual(resp, {"value": 1})
        self.assertTrue(w.closed and w.waited)
        self.assertEqual(json.loads(w.sent), {"op": "x"})

    async def test_eof_and_garbage(self):
        for data in (b"", b"not json\n", b"[1]\n"):
            with self.assertRaises(ValueError):
                await self.exchange(data)

    async def test_read_timeout(self):
        r = asyncio.StreamReader()  # never fed
        w = FakeWriter()
        with patch.object(fm, "READ_TIMEOUT", 0.05), self.assertRaisesRegex(ValueError, "timed out"):
            await fm.Bridge()._exchange(r, w, {})
        self.assertTrue(w.closed)

    async def test_windows_path_sends_token_and_calls_serialised(self):
        active, peak = 0, 0

        async def fake_open(path):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return reader(b'{"value": 7}\n'), FakeWriter(), "tok"

        b = fm.Bridge()
        with patch.object(fm.sys, "platform", "win32"), patch.object(fm.Bridge, "_open_windows", staticmethod(fake_open)):
            with patch.object(fm, "socket_path", return_value="p"):
                self.assertEqual(await asyncio.gather(b.call("a"), b.call("b")), [7, 7])
        self.assertEqual(peak, 1)

    async def test_tools_use_fake_bridge(self):
        calls = []

        class Fake:
            async def call(self, op, **a):
                calls.append((op, a))
                return ["ok"]

            async def close(self):
                pass

        m = fm.build(Fake())
        await m.call_tool("freefall_point", {"instruction": 'Click "A"\r\nline\\x\ttab'})
        await m.call_tool("freefall_run_task", {"text": "t", "provider": "p", "decider": "fake"})
        self.assertEqual(calls[0][1]["lines"], ['point "Click \\"A\\"\\nline\\\\x\\ttab"'])
        self.assertEqual(calls[1], ("run_task", {"text": "t", "mode": None}))


def mock_http(payload=None, status=200):
    class C:
        async def post(self, *a, **k):
            if isinstance(payload, Exception):
                raise payload
            return httpx.Response(status, json=payload, request=httpx.Request("POST", "http://x"))

    return patch("freefall.decide.openai_decisions.client", return_value=C())


class DecisionsTests(IsolatedAsyncioTestCase):
    async def test_malformed_raises_provider_error(self):
        from freefall.decide.structured import Question

        q = [Question("a", "predicate", "?")]
        d = OpenAIDecisions(api_key="sk-secretsecretsecret123")
        for payload in ({"nope": 1}, [1], None):
            with mock_http(payload), self.assertRaises(ProviderError):
                await d.decide(q)
        with mock_http({}, status=500), self.assertRaises(ProviderError) as cm:
            await d.decide(q)
        self.assertNotIn("secretsecret", str(cm.exception))
        with mock_http(httpx.ConnectError("boom sk-secretsecretsecret123")), self.assertRaises(ProviderError) as cm:
            await d.decide(q)
        self.assertNotIn("secretsecret", str(cm.exception))


class BrainCtlTests(IsolatedAsyncioTestCase):
    async def test_windows_loopback_with_token(self):
        import importlib.util
        import tempfile
        from pathlib import Path

        spec = importlib.util.spec_from_file_location("brain_ctl", Path(__file__).parents[1] / "app/scripts/brain_ctl.py")
        ctl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ctl)
        got = []

        async def handle(r, w):
            got.append(json.loads(await r.readline()))
            w.write(b'{"value": 1}\n')
            await w.drain()
            w.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        home = Path(tempfile.mkdtemp())
        (home / ".freefall").mkdir()
        port = server.sockets[0].getsockname()[1]
        (home / ".freefall" / "control-8765.json").write_text(json.dumps({"port": port, "token": "t0k"}))
        with patch.object(ctl.sys, "platform", "win32"), patch.object(ctl.Path, "home", return_value=home):
            out = await asyncio.to_thread(ctl.call, "tasks")
        server.close()
        self.assertEqual(out, {"value": 1})
        self.assertEqual(got[0], {"op": "tasks", "token": "t0k"})
