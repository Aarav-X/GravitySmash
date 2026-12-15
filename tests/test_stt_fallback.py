import asyncio
import httpx
from freefall.audio import stt
from freefall.config import Config


def test_openrouter_fallback_sends_audio_and_correct_model(monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'router-test-key')
    requests = []
    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={'text': 'hello'})
    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(stt, 'client', lambda base_url: http)
    async def run():
        try:
            return await stt.make_stt(Config().stt, Config()).transcribe(bytes(4800), 24000)
        finally:
            await http.aclose()
    assert asyncio.run(run()) == 'hello'
    request = requests[0]
    assert str(request.url) == 'https://openrouter.ai/api/v1/audio/transcriptions'
    assert request.headers['authorization'] == 'Bearer router-test-key'
    assert b'openai/gpt-4o-mini-transcribe' in request.content
    assert b'audio.wav' in request.content


def test_openai_key_takes_precedence(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'openai-test-key')
    monkeypatch.setenv('OPENROUTER_API_KEY', 'router-test-key')
    recognizer = stt.make_stt(Config().stt, Config())
    assert recognizer.name == 'openai:gpt-4o-mini-transcribe'
    assert recognizer.base_url == 'https://api.openai.com/v1'
    assert recognizer._key == 'openai-test-key'


def test_other_openai_models_do_not_fallback(monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'router-test-key')
    assert stt.make_stt('openai:other', Config()).name == 'openai:other'


def test_missing_keys_remains_clear(monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.delenv('OPENROUTER_API_KEY', raising=False)
    recognizer = stt.make_stt(Config().stt, Config())
    try:
        asyncio.run(recognizer.transcribe(b'', 24000))
    except RuntimeError as exc:
        assert 'no API key for STT' in str(exc)
    else:
        assert False


def test_language_and_doctor_follow_effective_provider(monkeypatch):
    from freefall.cli import serve_notes, voice_check
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'router-test-key')
    cfg = Config(stt_language='fr')
    recognizer = stt.make_stt(cfg.stt, cfg)
    assert recognizer.form()['language'] == 'fr'
    line, fix = voice_check(cfg)
    assert 'openrouter:openai/gpt-4o-mini-transcribe' in line
    assert 'https://openrouter.ai/api/v1' in line
    assert fix is None
    assert any('using openrouter:openai/gpt-4o-mini-transcribe' in note for note in serve_notes(cfg))


def test_explicit_openrouter_and_local_stt(monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'router-test-key')
    cfg = Config()
    assert stt.make_stt('openrouter:openai/whisper-1', cfg).model == 'openai/whisper-1'
    assert stt.make_stt('whisper-local', cfg).name.startswith('whisper-local:')
