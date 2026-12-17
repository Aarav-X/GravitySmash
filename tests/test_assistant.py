"""Checkout-local assistant. No real model, audio, desktop or network."""

import asyncio
import json
import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from freefall import assistant, instant
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from test_brain import make
from test_instant import client, send, ack, until


@pytest.fixture
def router(monkeypatch, tmp_path):
    shutil.copytree(assistant.ROOT.parent / "scripts/assistant-defaults", tmp_path / "config")
    for d in ("runtime", "logs"):
        (tmp_path / d).mkdir()
    monkeypatch.setattr(assistant, "ROOT", tmp_path)
    monkeypatch.setattr(assistant, "_version", None)
    monkeypatch.setattr(assistant, "_cache", None)
    monkeypatch.setattr(assistant, "config_error", False)
    return assistant.load(tmp_path)


@pytest.mark.parametrize(
    "text,target",
    [
        ("Chat, open ChatGPT", "ChatGPT"),
        ("Yo chat, open GPT.", "ChatGPT"),
        ("Chat, open Blackboard", "https://blackboard.durham.ac.uk/"),
        ("Chat, open Gmail", "https://mail.google.com/mail/u/0/"),
        ("Chat, open G mail", "https://mail.google.com/mail/u/0/"),
        ("Open Safari", "Safari"),
        ("Chat, open the browser", "Firefox"),
        ("Chat open Claude", "Claude"),
        ("open-clawed.", "Claude"),
        ("Yo chat, open clawed.", "Claude"),
        ("Your chair, open blackboard.", "https://blackboard.durham.ac.uk/"),
        ("Your chat, open DaVinci.", "DaVinci Resolve"),
        ("Your chat opened a venti.", "DaVinci Resolve"),
        ("Yo, Chat, open Blackboard.", "https://blackboard.durham.ac.uk/"),
        ("Chat, open Kitty", "kitty"),
        ("Chat, open the calendar", "Calendar"),
        ("Chat, open DaVinci", "DaVinci Resolve"),
        ("Chat, open Da Vinci", "DaVinci Resolve"),
        ("Open up the music folder", "~/Music"),
        ("Hey chat, open music", "~/Music"),
        ("switch to browser", "Firefox"),
        ("bring up gpt", "ChatGPT"),
    ],
)
def test_native(router, text, target):
    router.classify = AsyncMock(side_effect=AssertionError)
    intent, route, _ = asyncio.run(router.route(router.strip(text)))
    assert route == "Native" and intent == instant.Intent("open", text=target)
    assert target not in (assistant.ROOT / "logs/timings.jsonl").read_text()


def test_reload(router, caplog):
    cfg = SimpleNamespace(provider="openai-compatible:holo4-27b")
    before = assistant.current(cfg, "macos")
    path = assistant.ROOT / "config/aliases.json"
    data = json.loads(path.read_text())
    data["phrases"]["draw"] = "open Notes"
    path.write_text(json.dumps(data))
    after = assistant.current(cfg, "macos")
    assert after is not before and after.expand("draw") == "open Notes"
    path.write_text("{")
    assert assistant.current(cfg, "macos") is after and "unchanged" in caplog.text


def test_preserve_text(router):
    assert router.strip("ChatGPT") == "ChatGPT"
    intent, _, _ = asyncio.run(router.route("Type Chat, open Safari"))
    assert intent.text == "Chat, open Safari" and intent.kind == "type"


@pytest.mark.parametrize("answer,route", [("open", "Local"), ("pass", "Spark"), ("rm", "Spark"), ("timeout", "Spark")])
def test_classifier(router, answer, route, monkeypatch):
    (assistant.ROOT / "runtime/router.pid").touch()

    async def respond(self, url, **kwargs):
        assert url == "http://127.0.0.1:18179/v1/chat/completions"
        if answer == "timeout":
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": json.dumps({"action": answer})}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", respond)
    result, actual, _ = asyncio.run(router.route("Bring up the OpenAI application"))
    assert actual == route
    assert (result.text if result else None) == ("ChatGPT" if answer == "open" else None)


def test_fallback(router, monkeypatch):
    assert asyncio.run(router.route("Bring up the OpenAI application"))[1] == "Spark"
    (assistant.ROOT / "runtime/router.pid").touch()
    monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(side_effect=AssertionError))
    for s in ("Open Safari and research laptops", "Find the settings button on this page", "Open Safari or Firefox"):
        assert asyncio.run(router.route(s))[1] == "Spark"


def test_element(router):
    table = SimpleNamespace(truncated=False, elements={2: {"role": "AXButton", "title": "Settings"}})
    assert asyncio.run(router.route("Click the Settings button", table=table))[0].text == "2"
    table.elements[3] = table.elements[2]
    assert asyncio.run(router.route("Click the Settings button", table=table))[0] is None


def test_first_turn(router):
    provider = OpenAICompatibleProvider("holo4-27b", None, "http://127.0.0.1:8002/v1")
    router.tune(provider, "Click the settings button")
    assert provider.payload([], [], 55)["reasoning_effort"] == "none"
    assert "reasoning_effort" not in provider.payload([], [], 55)


def test_cli_direct(router):
    brain, _, backend, _ = make("", dry_run=True)

    async def go():
        text, intent, route = await assistant.cli_route(router, "Chat open GPT", brain, brain.executor)
        assert route == "Native"
        return await brain.run_shortcut(text, intent)

    result = asyncio.run(go())
    assert result.status == "done" and backend.posted == []
    assert result.timings[0].command == 'open "ChatGPT"'


def test_wire(router, monkeypatch):
    monkeypatch.setattr(assistant, "current", lambda *a: router)

    async def go():
        async with client("dry-run") as (ws, s):
            await send(ws, "input.text.append", text="Chat, open the browser")
            await until(ws, "computer.label.updated", label="Working", detail="Native · open")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'open "Firefox"'
            await ack(ws, c)
            await until(ws, "computer.label.updated", label="Listening")
            await s.job
            s.stop = AsyncMock()
            await s.start("Chat, stop", user=True)
            s.stop.assert_awaited_once()

    asyncio.run(asyncio.wait_for(go(), 3))


def test_cli_firefox_dispatch(router, monkeypatch):
    brain, _, backend, _ = make("", dry_run=False)
    brain.executor.live = True
    launch = AsyncMock(return_value=SimpleNamespace(wait=AsyncMock(return_value=0)))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)

    async def go():
        text, intent, route = await assistant.cli_route(router, "Chat, open Gmail", brain, brain.executor)
        assert route == "Native"
        return await brain.run_shortcut(text, intent)

    result = asyncio.run(go())
    assert result.status == "done" and backend.posted == []
    launch.assert_awaited_once_with(
        "/usr/bin/open",
        "-b",
        "org.mozilla.firefox",
        "https://mail.google.com/mail/u/0/",
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert brain.executor.direct_open is None


def test_profile(tmp_path, monkeypatch):
    from freefall.config import load_config

    root = tmp_path / "local"
    monkeypatch.setattr(assistant, "ROOT", root)
    (tmp_path / ".env").write_text(
        "OPENAI_COMPATIBLE_API_KEY=fixture\nOPENAI_API_KEY=do-not-use\nFREEFALL_OPENAI_COMPATIBLE_BASE_URL=https://example.org"
    )
    env = assistant.spark_environment()
    assert "OPENAI_API_KEY" not in env
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    cfg = load_config(overrides=dict(provider="openai-compatible:holo4-27b", stt="whisper-local", decider="local"))
    assert cfg.api_key("openai-compatible") == "fixture"
    assert cfg.base_url("openai-compatible") == "http://127.0.0.1:8002/v1"
    assert cfg.data_dir == str(root / "runtime/brain") and cfg.runs_dir == str(root / "logs/runs")


def test_unsafe_site_edit(router):
    file = assistant.ROOT / "config/aliases.json"
    aliases = json.loads(file.read_text())
    aliases["websites"]["gmail"] = "file:///etc/passwd"
    file.write_text(json.dumps(aliases))
    with pytest.raises(ValueError):
        assistant.load(assistant.ROOT)


def test_remove_and_uninstall_keep_user_config(tmp_path, monkeypatch):
    from freefall.assistant import manage

    model = tmp_path / "models/qwen3-4b/model.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"fixture")
    config = tmp_path / "config/aliases.json"
    config.parent.mkdir()
    config.write_text("personal")
    monkeypatch.setattr(manage, "ROOT", tmp_path)
    monkeypatch.setattr(manage, "MODEL", model)
    monkeypatch.setattr(manage, "ENGINE", tmp_path / "engines/llama.cpp")
    monkeypatch.setattr(manage, "PID", tmp_path / "runtime/router.pid")
    manage.main(["models", "remove", "qwen3-4b"])
    assert not model.exists() and config.read_text() == "personal"
    manage.main(["uninstall"])
    assert config.read_text() == "personal" and (tmp_path / "disabled").exists()


def test_launch_warms_only_when_enabled(router, monkeypatch):
    from freefall.assistant import manage
    from unittest.mock import Mock

    model = assistant.ROOT / "model"
    model.touch()
    monkeypatch.setattr(manage, "ROOT", assistant.ROOT)
    monkeypatch.setattr(manage, "MODEL", model)
    monkeypatch.setattr(manage, "SERVER", model)
    monkeypatch.setattr(manage, "start", Mock())
    monkeypatch.setattr(manage.threading, "Thread", lambda **kwargs: SimpleNamespace(start=kwargs["target"]))
    manage.warm()
    manage.start.assert_called_once()
    model.unlink()
    manage.warm()
    manage.start.assert_called_once()


def test_remember_only_successful_named_app(router, monkeypatch):
    (assistant.ROOT / "runtime/router.pid").touch()
    post = AsyncMock(
        return_value=httpx.Response(
            200,
            request=httpx.Request("POST", "http://127.0.0.1/"),
            json={"choices": [{"message": {"content": '{"action":"open"}'}}]},
        )
    )
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    for phrase in ("Bring up that OpenAI app", "bring up THAT OpenAI app"):
        intent, source, _ = asyncio.run(router.route(phrase))
        assert source == "Local" and intent.text == "ChatGPT"
        router.acknowledge(phrase, intent, True)
    assert post.await_count == 1
    assert "OpenAI" not in repr(router.cache)
    assert not assistant.load(assistant.ROOT).cache


def test_voice_busy_and_stop(router, monkeypatch):
    monkeypatch.setattr(assistant, "current", lambda *a: router)

    async def go():
        async with client("dry-run") as (ws, s):
            s.acting = True
            early = SimpleNamespace(take=AsyncMock(return_value="Your chair, open Blackboard."))
            await s.listen(b"", early)
            msg = await until(ws, "live.transcript")
            assert "Chat, stop" in msg["text"]
            assert s.job is None
            s.stop = AsyncMock()
            early.take.return_value = "Your chat, stop."
            await s.listen(b"", early)
            s.stop.assert_awaited_once()
            s.acting = False

    asyncio.run(asyncio.wait_for(go(), 4))


def test_voice_feedback(router, monkeypatch):
    monkeypatch.setattr(assistant, "current", lambda *a: router)

    async def go():
        async with client("drive") as (ws, s):
            await s.listen(b"", SimpleNamespace(take=AsyncMock(return_value="Your chair, open Blackboard.")))
            await until(ws, "computer.label.updated", label="Working", detail="Transcribing…")
            assert "Your chair" in (await until(ws, "live.transcript"))["text"]
            await until(ws, "computer.label.updated", label="Working", detail="Opening Blackboard…")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'open "https://blackboard.durham.ac.uk/"'
            await ack(ws, c)
            assert (await until(ws, "live.transcript"))["text"] == "Opened Blackboard"
            await s.job

    asyncio.run(asyncio.wait_for(go(), 4))


def test_approve_alias(router, monkeypatch):
    monkeypatch.setattr(assistant, "current", lambda *a: router)

    async def go():
        async with client("drive") as (ws, s):
            s.owner = True
            await s.start("Chat, when I say uni, I mean Blackboard.", user=True)
            offer = await until(ws, "assistant.offer")
            assert offer["action"] == "Save"
            await s.choices.choose({"id": "wrong", "choice": "Save"})
            assert "uni" not in assistant.load(assistant.ROOT).phrases
            await s.choices.choose({"id": offer["id"], "choice": "Save"})
            r = assistant.load(assistant.ROOT)
            for phrase in ("uni", "open uni", "Could you please open Blackboard?"):
                assert (await r.route(phrase))[0].text == r.websites["blackboard"]
            await s.start("open blackbord", user=True)
            assert s.choices.pending[1] == "Open" and not s.job

    asyncio.run(asyncio.wait_for(go(), 5))


def test_uncached_and_denied(router):
    intent = instant.Intent("open", text="Claude")
    router.acknowledge("Show Claude", intent, True)
    assert router.cache
    router.acknowledge("Show Claude", intent, False)
    assert not router.cache


def test_health_conflict(monkeypatch):
    from freefall.assistant import health

    monkeypatch.setattr(health, "owns", lambda *a: False)
    assert health.check(18178, ("1", "wrong"), "", None) == "conflict"
    assert health.check(18178, None, "", None) == "offline"


def test_do_next_only_after_ack(router, monkeypatch):
    monkeypatch.setattr(assistant, "current", lambda *a: router)

    async def go():
        async with client("drive") as (ws, s):
            s.owner = True
            await s.start("open Blackboard", user=True)
            first = (await until(ws, "computer.commands"))["cmds"][0]
            await s.start("open Gmail", user=True)
            offer = await until(ws, "assistant.offer")
            await s.choices.choose({"id": offer["id"], "choice": "Do next"})
            assert s.choices.queued and not s.job.done()
            await ack(ws, first)
            second = (await until(ws, "computer.commands"))["cmds"][0]
            assert "mail.google.com" in second["line"]
            await ack(ws, second)
            await s.job

    asyncio.run(asyncio.wait_for(go(), 5))


@pytest.mark.parametrize(
    "words,first,action",
    [
        ("Yo Chat", True, "awake"),
        ("Your Chair, open Blackboard", True, "command"),
        ("open Gmail", False, "command"),
        ("open Gmail", True, "ignore"),
        ("I was talking about dinner", False, "ignore"),
        ("that's enough", False, "sleep"),
        ("Chat, stop", False, "stop"),
        ("Type Chat, open Safari", False, "command"),
    ],
)
def test_wake_interpretation(router, words, first, action):
    from freefall.assistant.wake import interpret

    assert interpret(router, words, first) == action


def test_wake_buffer_and_expiry():
    from freefall.assistant.wake import Window

    detector = SimpleNamespace(reset=lambda: None, hit=lambda pcm: False)
    w = Window(detector)
    for i in range(100):
        assert w.feed(bytes(1920), i * 0.04) is None
    assert len(w.pre) == 50 and not w.until
    detector.hit = lambda pcm: True
    w.feed(bytes(1920), 4)
    assert w.until == 19
    detector.hit = lambda pcm: False
    w.feed(bytes(1920), 19)
    assert not w.until and len(w.pre) == 1


def test_handsfree_wire(router, monkeypatch):
    from freefall.assistant import wake
    from freefall.server.session import HEADER
    from freefall.audio.stt import LocalWhisper

    monkeypatch.setattr(assistant, "current", lambda *a: router)
    monkeypatch.setattr(wake, "current", lambda *a: router)
    monkeypatch.setenv("FREEFALL_WHISPER_LOCAL_BASE_URL", wake.SPEECH_URL)
    monkeypatch.setattr(wake, "Detector", lambda phrase: SimpleNamespace(reset=lambda: None, hit=lambda pcm: any(pcm)))
    transcribe = AsyncMock(side_effect=["Yo Chat, open Blackboard.", "open Gmail.", "That's enough."])
    monkeypatch.setattr(LocalWhisper, "transcribe", transcribe)

    async def go():
        async with client("drive", stt="whisper-local") as (ws, s):
            s.health = SimpleNamespace(ready=lambda key: key == "speech")
            await send(ws, "assistant.handsfree", enabled="yes", token="test", seconds="30")
            await until(ws, "assistant.state", state="waiting")
            assert s.handsfree.window.seconds == 30
            silence = HEADER.pack(4, 1, 1) + bytes(1920)
            speech = HEADER.pack(4, 1, 2) + b"\x00\x08" * 960
            for _ in range(10):
                s.media(silence)
            assert not s.audio and not transcribe.called
            for target in ("blackboard", "mail.google", "sleep"):
                for _ in range(6):
                    s.media(speech)
                for _ in range(15):
                    s.media(silence)
                if target == "sleep":
                    await until(ws, "assistant.state", state="waiting")
                    break
                cmd = (await until(ws, "computer.commands"))["cmds"][0]
                assert target in cmd["line"]
                await ack(ws, cmd)
                await s.job
            assert not s.handsfree.window.until
            await send(ws, "assistant.handsfree", enabled="no", token="test")
            await until(ws, "assistant.state", state="off")
            s.media(speech)
            assert not s.audio and not s.handsfree.window and transcribe.await_count == 3

    asyncio.run(asyncio.wait_for(go(), 6))


@pytest.mark.parametrize(
    "task",
    [
        "Find why this is broken",
        "Click Send",
        "Press Delete",
        "Click OK then close",
        "Find and compare two hotels",
        "Click it again",
    ],
)
def test_spark_preserves_reasoning(router, task):
    provider = OpenAICompatibleProvider("holo4-27b", None, "http://127.0.0.1:8002/v1")
    router.tune(provider, task)
    payload = provider.payload([], [], 100)
    assert "reasoning_effort" not in payload and payload["cache_prompt"]
    other = OpenAICompatibleProvider("another-model", None, "http://127.0.0.1:8002/v1")
    router.tune(other, task)
    assert "cache_prompt" not in other.payload([], [], 100)


def test_spark_timings_without_content(router, monkeypatch):
    from freefall.providers import openai_compatible as api

    async def fake(url, *, payload, timing, **kw):
        assert payload["reasoning_effort"] == "none" and payload["cache_prompt"]
        timing.mark_headers()
        yield {"choices": [{"delta": {"content": "private answer"}}]}
        yield {
            "timings": {"prompt_ms": 30, "predicted_ms": 12, "cache_n": 7, "prompt": "private"},
            "usage": {"prompt_tokens": 10, "completion_tokens": "private"},
        }

    monkeypatch.setattr(api, "sse_json", fake)
    provider = OpenAICompatibleProvider("holo4-27b", None, "http://127.0.0.1:8002/v1")
    router.tune(provider, "Find the settings button")

    async def run():
        return [
            t
            async for t in provider.stream([api.Message("user", "private")], images=[api.Frame(b"private", 30, 20, 0)])
        ]

    assert asyncio.run(run()) == ["private answer"]
    raw = (assistant.ROOT / "logs/timings.jsonl").read_text()
    assert "private" not in raw
    data = json.loads(raw)
    assert (data["image_pixels"], data["cached_tokens"], data["prefill_ms"], data["generation_ms"]) == (600, 7, 30, 12)
    assert data["first_text_ms"] >= 0 and "reasoning_effort" not in provider.payload([], [], 10)


def test_exact_button_only(router):
    table = SimpleNamespace(truncated=False, elements={4: {"role": "AXButton", "title": "Settings"}})
    for task in ("Click Settings", "Please click on the Settings button", "Tap Settings"):
        assert asyncio.run(router.route(task, table=table))[0] == instant.Intent("element", text="4")
    for task in ("click Settings and close", "click Set", "click Settings then quit"):
        assert asyncio.run(router.route(task, table=table))[0] is None
    table.truncated = True
    assert asyncio.run(router.route("click Settings", table=table))[0] is None


def test_page_references_use_vision(router):
    assert asyncio.run(router.route("Open the second module"))[:2] == (None, "Spark")
    assert asyncio.run(router.route("Open Blackboard"))[1] == "Native"


def test_wake_options_and_clock():
    from freefall.assistant import wake

    async def go():
        session = SimpleNamespace(emit=AsyncMock())
        h = wake.HandsFree(session)
        for seconds, phrase in (("90", "Yo Chat"), ("15", "other")):
            with pytest.raises(ValueError):
                await h.enable("token", seconds, phrase)
        h.window = wake.Window(SimpleNamespace(reset=lambda: None, hit=lambda _: False), seconds=5)
        h.token = "a"
        h.window.extend(wake.time.monotonic())
        await h.report()
        assert session.emit.await_args.kwargs["seconds"] == "5"
        h.window.until = wake.time.monotonic() - 1
        await h.report()
        assert session.emit.await_args.kwargs["state"] == "waiting"
        assert not h.window.until
        await h.disable()

    asyncio.run(go())


def test_new_keyword_prefix(router):
    from freefall.assistant.wake import interpret

    assert interpret(router, "Hey Chat, open Gmail", True) == "command"
    assert interpret(router, "Hey, Chat.", True) == "awake"
