"""The provider benchmark can run independently of desktop capture."""

import json

import httpx
import pytest

from freefall import cli
from freefall.capture import displays
from freefall.providers import _http


@pytest.mark.parametrize(
    ("statuses", "exit_code"),
    [((200, 200), 0), ((503, 503), 1), ((503, 200), 1)],
)
def test_provider_bench_never_opens_capture(monkeypatch, tmp_path, capsys, statuses, exit_code):
    def no_display(*args):
        pytest.fail("provider benchmark tried to open a display")

    def reply(request):
        status = statuses[len(requests)]
        requests.append(json.loads(request.content))
        if status == 503:
            return httpx.Response(503, text="provider unavailable")
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')

    requests = []
    http = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(displays, "pick_display", no_display)
    monkeypatch.setattr(_http, "client", lambda base_url: http)
    monkeypatch.delenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", raising=False)
    config = tmp_path / "config.toml"
    config.write_text('[base_urls]\nopenai-compatible = "http://127.0.0.1:9988/v1"\n', encoding="utf-8")

    code = cli.main(
        [
            "bench",
            "provider",
            "--provider",
            "openai-compatible:fixture",
            "--provider-n",
            "2",
            "--config",
            str(config),
        ]
    )

    assert code == exit_code
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(requests) == 2
    for line, status in zip(lines, statuses, strict=True):
        assert ("first token" if status == 200 else "HTTP 503") in line
    assert all(
        request["messages"] == [{"role": "user", "content": "Reply with the single word: ok"}] for request in requests
    )


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "requires --provider"),
        (["--provider", "fake:test", "--provider-n", "0"], "--provider-n must be positive"),
    ],
)
def test_provider_bench_rejects_incomplete_requests(args, message, capsys):
    assert cli.main(["bench", "provider", *args]) == 2
    assert message in capsys.readouterr().err
