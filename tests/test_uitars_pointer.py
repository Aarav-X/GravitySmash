import asyncio
import json

import httpx
import pytest

from freefall.cli import pointer_check
from freefall.config import Config
from freefall.point import PointerError, UITarsPointer, get_pointer, pointer_url
from freefall.point.uitars import parse_uitars_action, probe
from freefall.providers.base import Frame


class _Ring:
    def __init__(self, frame: Frame | None):
        self._frame = frame

    def newest(self) -> Frame | None:
        return self._frame


FRAME = Frame(b"\xff\xd8\xff\xd9", 756, 949, 0.0)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("click(start_box='(377,478)')", "click 377 478"),
        ("click(start_box='(377,478)<|box_end|>')", "click 377 478"),
        ("click(start_box='<|box_start|>(634,668)<|box_end|>')", "click 634 668"),
        ("Thought: clicking\nAction: click(start_box='(100,200,140,260)')", "click 120 230"),
        ("left_double(start_box='(50,60)')", "double 50 60"),
        ("right_single(start_box='(50,60)')", "click 50 60 right"),
        ("drag(start_box='(100,20)', end_box='(250,20)')", "drag 100 20 250 20"),
        ("scroll(start_box='(300,400)', direction='down')", "scroll 300 400 0 240"),
        ("scroll(start_box='(300,400)', direction='up')", "scroll 300 400 0 -240"),
        ("scroll(start_box='(300,400)', direction='left')", "scroll 300 400 -240 0"),
        ("scroll(start_box='(300,400)', direction='right')", "scroll 300 400 240 0"),
        ("click(start_box='(756,949)')", "click 755 948"),
    ],
)
def test_parse_uitars_action_valid(raw, expected):
    assert parse_uitars_action(raw, 756, 949) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "no action here",
        "click(start_box='(900,100)')",
        "click(start_box='(-5,100)')",
        "drag(start_box='(10,10)')",
        "scroll(start_box='(10,10)', direction='diagonal')",
    ],
)
def test_parse_uitars_action_invalid(raw):
    assert parse_uitars_action(raw, 756, 949) is None


def test_uitars_pointer_dispatches_translated_click():
    async def run():
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "click(start_box='<|box_start|>(377,478)<|box_end|>')"}}]},
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        dispatched: list[str] = []

        async def dispatch(line: str) -> bool:
            dispatched.append(line)
            return True

        ptr = UITarsPointer(
            "UI-TARS-1.5-7B-4bit",
            "http://127.0.0.1:19762/v1",
            api_key="sub-secret",
            client_factory=lambda _: client,
        )
        res = await ptr.point("Click Redeem code", frames=_Ring(FRAME), dispatch=dispatch)
        assert res.status == "done"
        assert res.lines == ["click 377 478"]
        assert dispatched == ["click 377 478"]
        assert seen["url"] == "http://127.0.0.1:19762/v1/chat/completions"
        assert seen["auth"] == "Bearer sub-secret"
        assert seen["body"]["model"] == "UI-TARS-1.5-7B-4bit"

        res_dry = await ptr.point("Click Redeem code", frames=_Ring(FRAME), dispatch=dispatch, stop_after_press=True)
        assert res_dry.status == "pressed"
        await client.aclose()

    asyncio.run(run())


def test_uitars_pointer_guard_stop_missing_and_refused():
    async def run():
        called = False

        def handler(_: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, json={"choices": [{"message": {"content": "click(start_box='(10,10)')"}}]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        async def noop(_: str) -> bool:
            return True

        def fail_guard(_: bytes) -> None:
            raise RuntimeError("lit outside box")

        ptr = UITarsPointer("m", "http://127.0.0.1:19762/v1", guard=fail_guard, client_factory=lambda _: client)
        res = await ptr.point("Click", frames=_Ring(FRAME), dispatch=noop)
        assert res.status == "error" and "privacy guard" in res.detail
        assert not called

        ptr_open = UITarsPointer("m", "http://127.0.0.1:19762/v1", client_factory=lambda _: client)
        assert (await ptr_open.point("Click", frames=_Ring(None), dispatch=noop)).status == "error"
        assert (
            await ptr_open.point("Click", frames=_Ring(FRAME), dispatch=noop, should_stop=lambda: True)
        ).status == "stopped"

        async def refuse(_: str) -> bool:
            return False

        res_refused = await ptr_open.point("Click", frames=_Ring(FRAME), dispatch=refuse)
        assert res_refused.status == "stopped" and res_refused.lines == ["click 10 10"]
        await client.aclose()

    asyncio.run(run())


def test_uitars_pointer_unparseable_and_http_error_redaction():
    async def run():
        def bad_action(_: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"choices": [{"message": {"content": "I cannot see that"}}]})

        c1 = httpx.AsyncClient(transport=httpx.MockTransport(bad_action))
        ptr1 = UITarsPointer("m", "http://127.0.0.1:19762/v1", client_factory=lambda _: c1)

        async def noop(_: str) -> bool:
            return True

        res = await ptr1.point("Click", frames=_Ring(FRAME), dispatch=noop)
        assert res.status == "impossible"
        await c1.aclose()

        def err_500(_: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="Bearer sk-secret-value")

        c2 = httpx.AsyncClient(transport=httpx.MockTransport(err_500))
        ptr2 = UITarsPointer("m", "http://127.0.0.1:19762/v1", api_key="sk-secret-value", client_factory=lambda _: c2)
        res2 = await ptr2.point("Click", frames=_Ring(FRAME), dispatch=noop)
        assert res2.status == "error"
        assert "sk-secret-value" not in res2.detail
        await c2.aclose()

    asyncio.run(run())


def test_uitars_config_url_and_doctor_check(monkeypatch):
    cfg = Config(pointer="uitars:UI-TARS-1.5-7B-4bit")
    cfg.base_urls["uitars"] = "http://127.0.0.1:19762/v1"
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "test-key")
    assert pointer_url(cfg.pointer, cfg) == "http://127.0.0.1:19762/v1"
    ptr = get_pointer(cfg.pointer, cfg)
    assert isinstance(ptr, UITarsPointer)
    assert ptr.name == "uitars:UI-TARS-1.5-7B-4bit"

    with pytest.raises(PointerError, match="model id"):
        pointer_url("uitars:", cfg)

    cfg_remote = Config(pointer="uitars:m")
    cfg_remote.base_urls["uitars"] = "http://remote.example:8000/v1"
    with pytest.raises(PointerError, match="cleartext"):
        pointer_url(cfg_remote.pointer, cfg_remote)

    async def fake_probe(url: str, key: str | None, model: str) -> str:
        assert url == "http://127.0.0.1:19762/v1"
        assert key == "test-key"
        assert model == "UI-TARS-1.5-7B-4bit"
        return "model UI-TARS-1.5-7B-4bit, probe 12 ms"

    line, fix = pointer_check(cfg, probe=fake_probe)
    assert fix is None and "UI-TARS-1.5-7B-4bit" in line

    async def broken_probe(url: str, key: str | None, model: str) -> str:
        raise PointerError("connection refused")

    line2, fix2 = pointer_check(cfg, probe=broken_probe)
    assert "NOT REACHABLE" in line2 and fix2 is not None


def test_uitars_probe_checks_model(monkeypatch):
    async def run():
        def handler(_: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": [{"id": "UI-TARS-1.5-7B-4bit"}]})

        orig = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: orig(transport=httpx.MockTransport(handler)))
        out = await probe("http://127.0.0.1:19762/v1", "k", "UI-TARS-1.5-7B-4bit")
        assert "UI-TARS-1.5-7B-4bit" in out
        with pytest.raises(PointerError, match="not served"):
            await probe("http://127.0.0.1:19762/v1", "k", "missing-model")

    asyncio.run(run())
