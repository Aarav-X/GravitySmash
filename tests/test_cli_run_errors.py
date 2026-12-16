"""freefall run: an unusable provider or decider is a clear error, not a traceback."""
import asyncio
from types import SimpleNamespace

from freefall import cli
from freefall.config import Config


def run_args(**over):
    args = dict(live=False, no_tap=True, voice=False, voice_file=None, text="hi", quiet=True, no_confirm=False)
    args.update(over)
    return SimpleNamespace(**args)


def test_unknown_provider_is_reported_not_raised(tmp_path, capsys):
    cfg = Config(provider="bogus:x", runs_dir=str(tmp_path / "runs"), data_dir=str(tmp_path))
    assert asyncio.run(cli._run_async(run_args(), cfg)) == 2
    out = capsys.readouterr().out
    assert "unknown provider vendor 'bogus'" in out
    assert "Traceback" not in out


def test_provider_that_cannot_start_is_reported_not_raised(tmp_path, capsys, monkeypatch):
    from freefall.providers import ProviderError

    def broken(*_args, **_kwargs):
        raise ProviderError("no Gemini API key (set GEMINI_API_KEY)")

    monkeypatch.setattr("freefall.providers.get_provider", broken)
    cfg = Config(provider="gemini-live:gemini-4-live", runs_dir=str(tmp_path / "runs"), data_dir=str(tmp_path))
    assert asyncio.run(cli._run_async(run_args(), cfg)) == 2
    out = capsys.readouterr().out
    assert "no Gemini API key" in out
    assert "Traceback" not in out
