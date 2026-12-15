"""Audit perf quick-wins: Frame b64 cache, pooled clients, structured
early-stop, telemetry batching, live thumbnail cache."""
import asyncio
import base64
import json
import threading
from unittest.mock import patch

import httpx
import pytest
from PIL import Image

from freefall.decide.base import Question
from freefall.decide.jev import JevDecider
from freefall.decide.structured import StructuredDecider, _complete_json_object
from freefall.live.agent import diff_box, gray_thumb
from freefall.providers import openai_responses
from freefall.providers.base import Message, ProviderError
from freefall.providers.openai_responses import OpenAIResponses
from freefall.telemetry import FLUSH_EVERY, Telemetry, read_run
from freefall.types import Frame

FRAME = Frame(b"abc", 2, 1, 0)
PRED = [Question("done", "predicate", "Open?")]


# ---------------------------------------------------------------- Frame cache
def test_frame_b64_cached_identity_and_single_encode():
    f = Frame(b"abc\x00def", 2, 1, 0.0)
    with patch("base64.b64encode", wraps=base64.b64encode) as spy:
        first = f.b64()
        second = f.b64()
        url1 = f.data_url()
        url2 = f.data_url()
    assert first == second == base64.b64encode(b"abc\x00def").decode("ascii")
    assert first is second
    assert url1 == url2 == f"data:image/jpeg;base64,{first}"
    assert url1 is url2
    assert spy.call_count == 1  # encoded once, then served from cache


def test_frame_b64_cache_invalidates_on_new_jpeg_object():
    f = Frame(b"one", 1, 1, 0.0)
    assert f.b64() == "b25l"
    f.jpeg = b"two"
    assert f.b64() == "dHdv"
    assert f.data_url() == "data:image/jpeg;base64,dHdv"
    # Caching must not change value semantics.
    assert Frame(b"x", 1, 1, 0.0) == Frame(b"x", 1, 1, 0.0)
    cached = Frame(b"x", 1, 1, 0.0)
    cached.b64()
    assert cached == Frame(b"x", 1, 1, 0.0)


# -------------------------------------------------------------- pooled clients
def _sse_stream(lines):
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for line in lines:
                yield line

    return Stream()


def test_responses_uses_pooled_client_and_keeps_timing():
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(
            200,
            stream=_sse_stream([
                b'data: {"type":"response.output_text.delta","delta":"one"}\n\n',
                b'data: {"type":"response.completed","response":{"usage":{"input_tokens":11,"output_tokens":3}}}\n\n',
            ]),
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))

    async def run():
        provider = OpenAIResponses(api_key="test")
        with patch.object(openai_responses, "client", return_value=mock_client):
            chunks = [c async for c in provider.stream([Message("user", "Hi")], images=[FRAME])]
        return provider, chunks

    provider, chunks = asyncio.run(run())
    assert chunks == ["one"]
    assert provider.timing.first_token_at is not None
    assert (provider.timing.input_tokens, provider.timing.output_tokens) == (11, 3)
    assert seen[0].headers["authorization"] == "Bearer test"
    assert not mock_client.is_closed  # pooled: per-call code must not close it
    t = openai_responses._TIMEOUT
    assert (t.connect, t.read, t.write, t.pool) == (10.0, 60.0, 30.0, 10.0)


def test_responses_premature_end_still_raises():
    def handle(request):
        return httpx.Response(
            200,
            stream=_sse_stream([b'data: {"type":"response.output_text.delta","delta":"one"}\n\n']),
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))

    async def run():
        provider = OpenAIResponses(api_key="test")
        with patch.object(openai_responses, "client", return_value=mock_client):
            return [c async for c in provider.stream([], images=())]

    with pytest.raises(ProviderError, match="prematurely"):
        asyncio.run(run())


def test_jev_uses_pooled_client_with_per_request_auth():
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"answers": {"done": {"type": "noul", "noul": 0.9}}})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    import freefall.decide.jev as jev_mod

    async def run():
        with patch.object(jev_mod, "client", return_value=mock_client):
            return await JevDecider(api_key="test").decide(PRED, images=[FRAME])

    result = asyncio.run(run())
    assert result[0].probability == 0.9
    assert seen[0].headers["authorization"] == "Bearer test"  # per-request, not client-level
    assert json.loads(seen[0].content)["assets"]
    assert not mock_client.is_closed
    t = jev_mod._TIMEOUT
    assert (t.connect, t.read, t.write, t.pool) == (10.0, 30.0, 30.0, 10.0)


# ------------------------------------------------------- structured early stop
def test_complete_json_object_scanner_skips_strings():
    raw = '{"a": "} \\" {", "b": {"c": 1}} trailing'
    assert _complete_json_object(raw) == '{"a": "} \\" {", "b": {"c": 1}}'
    assert _complete_json_object('{"a": [1, 2') is None
    assert _complete_json_object("no object here") is None
    assert _complete_json_object('```json\n{"answers": []}\n```') == '{"answers": []}'


def test_structured_stops_at_complete_json_without_eof():
    closed = []

    class Fake:
        name = "local"

        async def stream(self, messages, *, images, max_tokens):
            try:
                yield '```json\n{"answers":[{"name":"done","type":"predicate","probability":0.2}]}'
                raise AssertionError("stream was read past the complete JSON object")
            finally:
                closed.append(True)

    result = asyncio.run(StructuredDecider(Fake()).decide(PRED, images=[FRAME]))
    assert result[0].probability == 0.2
    assert closed == [True]  # generator was closed, not exhausted


def test_structured_over_responses_ignores_events_after_json():
    def handle(request):
        body = b'data: {"type":"response.output_text.delta","delta":"{\\"answers\\":[{\\"name\\":\\"done\\",\\"type\\":\\"predicate\\",\\"probability\\":0.7}]}"}\n\n'
        fail = b'data: {"type":"response.failed"}\n\n'
        return httpx.Response(200, stream=_sse_stream([body, fail]))

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))

    async def run():
        provider = OpenAIResponses(api_key="test")
        with patch.object(openai_responses, "client", return_value=mock_client):
            return await StructuredDecider(provider).decide(PRED, images=[FRAME])

    result = asyncio.run(run())
    assert result[0].probability == 0.7  # never reached the failed event / EOF


def test_structured_malformed_still_raises_value_error():
    class Fake:
        name = "local"

        async def stream(self, messages, *, images, max_tokens):
            yield "{not json at all"

    with pytest.raises(ValueError):
        asyncio.run(StructuredDecider(Fake()).decide(PRED))


# ------------------------------------------------------------------ telemetry
class _Clock:
    def now(self):
        return 1.0


def test_telemetry_batches_flush_every_32_and_close_loses_nothing(tmp_path):
    tele = Telemetry(tmp_path, _Clock(), session_id="batch")
    for i in range(FLUSH_EVERY - 1):
        tele.event("tick", i=i)
    assert tele._unflushed == FLUSH_EVERY - 1
    assert tele.path.read_bytes() == b""  # buffered, not flushed per event
    tele.event("tick", i=FLUSH_EVERY - 1)
    assert tele._unflushed == 0
    assert len(read_run(tele.path)) == FLUSH_EVERY  # auto-flushed at 32
    for i in range(FLUSH_EVERY, FLUSH_EVERY + 5):
        tele.event("tick", i=i)
    tele.close()
    tele.close()  # idempotent
    rows = read_run(tele.path)
    assert [r["i"] for r in rows] == list(range(FLUSH_EVERY + 5))


def test_telemetry_concurrent_writers_lose_nothing(tmp_path):
    tele = Telemetry(tmp_path, _Clock(), session_id="threads")

    def write(n):
        for i in range(n):
            tele.event("tick", i=i)

    threads = [threading.Thread(target=write, args=(25,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    tele.close()
    assert len(read_run(tele.path)) == 100


# --------------------------------------------------------- live thumbnail cache
def test_diff_box_cached_thumbs_match_plain():
    prev = Image.new("RGB", (320, 200), "black")
    cur = Image.new("RGB", (320, 200), "black")
    for x in range(40, 120):
        for y in range(30, 90):
            cur.putpixel((x, y), (255, 255, 255))
    prev_thumb, cur_thumb = gray_thumb(prev), gray_thumb(cur)
    assert prev_thumb.size == (160, 100)
    assert diff_box(prev, cur) == diff_box(prev, cur, prev_thumb=prev_thumb, cur_thumb=cur_thumb)
    frac, box = diff_box(prev, cur, prev_thumb=prev_thumb, cur_thumb=cur_thumb)
    assert frac > 0 and box is not None


def test_diff_box_cached_identical_and_size_mismatch():
    img = Image.new("RGB", (320, 200), "black")
    thumb = gray_thumb(img)
    assert diff_box(img, img) == (0.0, None)
    assert diff_box(img, img, prev_thumb=thumb, cur_thumb=gray_thumb(img)) == (0.0, None)
    bigger = Image.new("RGB", (640, 400), "black")
    assert diff_box(img, bigger) == (1.0, (0, 0, 640, 400))
    assert diff_box(img, bigger, prev_thumb=thumb, cur_thumb=gray_thumb(bigger)) == (1.0, (0, 0, 640, 400))
    assert diff_box(None, img) == (1.0, (0, 0, 320, 200))
