"""Ollama's Qwen tool-call parser can abort a reply Freefall never asked for (issue #1060).

The stream ends with an error event (`XML syntax error` / `tool call parsing failed`)
before any command ran. That turn is planned once more, with a note to answer in
plain command lines. A second failure, any other provider error, and a turn that
already ran a command still stop the task.
"""

import asyncio

from freefall.providers.base import ProviderError, StreamTiming
from freefall.types import Message

from test_brain import make

XML = ProviderError("ollama error: XML syntax error on line 3: unexpected EOF")
PARSE = ProviderError("ollama error: tool call parsing failed")
OTHER = ProviderError("ollama error: connection refused")
NOTE = "Reply with plain command lines only."


class Scripted:
    """One reply per stream() call: a string, chunks, or an exception to raise."""

    def __init__(self, steps, *, name="ollama:qwen", vendor="ollama", base_url="http://127.0.0.1:11434/v1"):
        self.steps = list(steps)
        self.name = name
        self.vendor = vendor
        self.base_url = base_url
        self.calls: list[dict] = []
        self.timing = StreamTiming()

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.timing = StreamTiming()
        self.calls.append({"messages": [Message(m.role, m.content) for m in messages]})
        step = self.steps[min(len(self.calls) - 1, len(self.steps) - 1)]
        self.timing.mark_headers()
        if isinstance(step, BaseException):
            raise step
        parts = step if isinstance(step, list) else [step]
        for part in parts:
            if isinstance(part, BaseException):
                raise part
            self.timing.mark_token()
            yield part
        self.timing.mark_done()


def _run(provider, **cfg):
    brain, _, backend, _ = make('done "unused"\n', verify_done=False, **cfg)
    brain.provider = provider
    return brain, backend, asyncio.run(brain.run("open the note"))


def _user(provider, index):
    return provider.calls[index]["messages"][-1].content


def test_ollama_xml_error_before_any_command_plans_the_turn_once_more():
    provider = Scripted([XML, 'done "opened"\n'])
    _, backend, result = _run(provider)
    assert result.status == "done" and result.turns == 1 and result.error is None
    assert len(provider.calls) == 2
    assert NOTE not in _user(provider, 0)
    assert NOTE in _user(provider, 1)
    assert [t.command for t in result.timings] == ['done "opened"']
    assert backend.posted == []


def test_tool_call_parsing_failed_is_the_same_retry():
    provider = Scripted([PARSE, 'done "opened"\n'])
    _, _, result = _run(provider)
    assert result.status == "done" and len(provider.calls) == 2
    assert NOTE in _user(provider, 1)


def test_an_ollama_port_server_gets_the_same_retry():
    """A compatible spec on Ollama's port on this machine, not only `ollama:`."""
    provider = Scripted(
        [ProviderError("openai-compatible error: XML syntax error on line 3: unexpected EOF"), 'done "opened"\n'],
        name="openai-compatible:qwen",
        vendor="openai-compatible",
        base_url="http://127.0.0.1:11434/v1",
    )
    _, _, result = _run(provider)
    assert result.status == "done" and len(provider.calls) == 2
    assert NOTE in _user(provider, 1)


def test_a_second_parse_error_still_stops_the_task():
    provider = Scripted([XML, XML])
    _, _, result = _run(provider)
    assert result.status == "error" and result.turns == 1
    assert result.error == "ollama error: XML syntax error on line 3: unexpected EOF"
    assert len(provider.calls) == 2
    assert NOTE in _user(provider, 1)


def test_a_parse_error_after_a_command_is_not_retried():
    """The line was already queued. Planning again could run it twice."""
    provider = Scripted([["click 10 10\n", XML], 'done "should not run"\n'])
    _, backend, result = _run(provider)
    assert result.status == "error"
    assert len(provider.calls) == 1
    assert NOTE not in _user(provider, 0)
    assert sum(1 for e in backend.posted if e.kind == "mouse_down") <= 1


def test_a_different_ollama_error_is_not_retried():
    provider = Scripted([OTHER, 'done "opened"\n'])
    _, _, result = _run(provider)
    assert result.status == "error" and result.error == "ollama error: connection refused"
    assert len(provider.calls) == 1


def test_another_provider_with_the_same_xml_error_is_not_retried():
    provider = Scripted(
        [ProviderError("openai error: XML syntax error on line 3: unexpected EOF"), 'done "opened"\n'],
        name="openai:gpt",
        vendor="openai",
        base_url="https://api.openai.com/v1",
    )
    _, _, result = _run(provider)
    assert result.status == "error"
    assert len(provider.calls) == 1


def test_a_remote_host_on_ollamas_port_is_not_retried():
    provider = Scripted(
        [ProviderError("openai-compatible error: XML syntax error on line 3: unexpected EOF"), 'done "opened"\n'],
        name="openai-compatible:qwen",
        vendor="openai-compatible",
        base_url="http://192.168.1.4:11434/v1",
    )
    _, _, result = _run(provider)
    assert result.status == "error"
    assert len(provider.calls) == 1
