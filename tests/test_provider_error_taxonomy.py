"""Every provider failure arrives as one named error, from every adapter.

Before this, a refused connection or a timeout escaped the shared HTTP path as
a raw `httpx.ConnectError` / `httpx.ReadTimeout`: the planner and the user saw
"ConnectError: nodename nor servname provided" with no provider named and no
way to know whether trying again could help. The matrix below runs the same
five failures through every adapter that streams over `_http.sse_json`.
"""

import asyncio

import httpx
import pytest

from freefall.providers import _http, anthropic, gemini, openai_compatible, openrouter, vercel
from freefall.providers.base import ProviderError
from freefall.server.session import failure_message
from freefall.types import Message

KEY = "sk-taxonomy-0123456789abcdef"
BASE = "https://api.example.test"


class Failing(httpx.AsyncBaseTransport):
    def __init__(self, exc: Exception):
        self.exc = exc

    async def handle_async_request(self, request):
        raise self.exc


def answering(status: int, body: bytes = b'{"error": {"message": "nope", "code": "x"}}'):
    def handler(request):
        return httpx.Response(status, content=body, headers={"content-type": "application/json"})

    return httpx.MockTransport(handler)


ADAPTERS = {
    "anthropic": lambda: anthropic.AnthropicProvider("claude-x", KEY, BASE),
    "openai-compatible": lambda: openai_compatible.OpenAICompatibleProvider("m", KEY, BASE),
    "openrouter": lambda: openrouter.OpenRouterProvider("m", KEY, BASE),
    "vercel": lambda: vercel.VercelProvider("v", KEY, BASE),
    "gemini": lambda: gemini.GeminiProvider("gemini-x", KEY, BASE),
}


def stream_error(monkeypatch, make, transport) -> ProviderError:
    """Run one adapter against `transport` and return the ProviderError it raised."""

    async def run():
        client = httpx.AsyncClient(transport=transport)
        monkeypatch.setattr(_http, "client", lambda base_url="": client)
        try:
            provider = make()
            async for _ in provider.stream([Message("user", "hi")]):
                pass
        finally:
            await client.aclose()
        return None

    with pytest.raises(ProviderError) as excinfo:
        asyncio.run(run())
    return excinfo.value


@pytest.mark.parametrize("name", sorted(ADAPTERS))
@pytest.mark.parametrize(
    ("exc", "retryable"),
    [
        (httpx.ConnectError("nodename nor servname provided"), True),
        (httpx.ReadTimeout("timed out"), True),
        (httpx.RemoteProtocolError("server disconnected"), True),
    ],
)
def test_a_transport_failure_is_named_and_retryable(monkeypatch, name, exc, retryable):
    error = stream_error(monkeypatch, ADAPTERS[name], Failing(exc))
    assert error.retryable is retryable
    assert error.provider == ADAPTERS[name]().name
    assert "api.example.test could not be reached" in str(error)
    assert type(exc).__name__ in str(error)
    assert KEY not in str(error)


@pytest.mark.parametrize("name", sorted(ADAPTERS))
@pytest.mark.parametrize(("status", "retryable"), [(401, False), (404, False), (429, True), (500, True), (503, True)])
def test_a_status_is_classified(monkeypatch, name, status, retryable):
    error = stream_error(monkeypatch, ADAPTERS[name], answering(status))
    assert error.retryable is retryable
    assert error.provider == ADAPTERS[name]().name
    assert f"HTTP {status}" in str(error)
    assert "api.example.test" in str(error)
    assert KEY not in str(error)


def test_a_permanent_transport_error_is_not_retryable(monkeypatch):
    error = stream_error(monkeypatch, ADAPTERS["anthropic"], Failing(httpx.UnsupportedProtocol("ftp")))
    assert error.retryable is False


def test_the_provider_is_named_even_when_the_adapter_raises_its_own_error(monkeypatch):
    # The vendor's own protocol error keeps its message; the name comes from
    # the adapter, so the caller never has to guess which backend failed.
    body = b'data: {"error": {"status": "INVALID_ARGUMENT", "message": "bad model"}}\n\n'
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    error = stream_error(monkeypatch, ADAPTERS["gemini"], transport)
    assert "Gemini error: INVALID_ARGUMENT" in str(error)
    assert KEY not in str(error)


def test_the_user_is_told_when_retrying_can_help():
    class Result:
        status = "error"
        error = "HTTP 429 from api.example.test: slow down"
        failed_model = "openai:gpt-6.1-terra"
        retryable = True
        turns = 1
        summary = ""

    text = failure_message(Result())
    assert text.startswith("Model call failed (openai:gpt-6.1-terra)")
    assert text.endswith(". This can be retried")

    class Permanent(Result):
        retryable = False
        error = "HTTP 401 from api.example.test: invalid_api_key"

    assert "retried" not in failure_message(Permanent())

    class Unknown(Result):
        retryable = None

    assert "retried" not in failure_message(Unknown())


# --------------------------------------------------------------- Codex adapter
def test_the_codex_adapter_names_itself_and_classifies():
    """providers/chatgpt.py raises ProviderError about twenty times; none of
    them named the provider or said whether a retry could help."""
    from freefall.providers import chatgpt

    class Peer(chatgpt.Transport):
        async def send(self, msg):
            raise AssertionError("closed client must not send")

    async def run():
        client = chatgpt.CodexClient(Peer())
        client.closed = True
        with pytest.raises(ProviderError) as excinfo:
            await client.request("thread/start", {}, timeout=1)
        return excinfo.value

    error = asyncio.run(run())
    assert error.provider == "chatgpt"
    assert error.retryable is True  # the CLI died: a new turn can start another
    assert "not running" in str(error)


def test_a_codex_that_cannot_be_locked_down_is_not_retryable():
    from freefall.providers import chatgpt

    from types import SimpleNamespace

    def run(argv, *args, **kwargs):
        # A CLI that answers nothing useful: no feature it needs can be proven.
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    with pytest.raises(ProviderError) as excinfo:
        chatgpt.launch_argv("/usr/local/bin/codex", run=run)
    error = excinfo.value
    assert error.provider == "chatgpt"
    assert error.retryable is False  # the CLI cannot be locked down: update it
    assert "cannot turn off" in str(error)


def test_a_codex_mcp_server_still_on_is_not_retryable():
    from freefall.providers import chatgpt

    async def run():
        class Client:
            async def request(self, method, params, timeout=0):
                return {"data": [{"name": "plugin-server", "tools": ["x"]}]}

        with pytest.raises(ProviderError) as excinfo:
            await chatgpt.verify_no_mcp(Client(), {"other-server"})
        return excinfo.value

    error = asyncio.run(run())
    assert error.provider == "chatgpt"
    assert error.retryable is False
    assert "still on" in str(error)
