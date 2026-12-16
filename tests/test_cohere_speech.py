"""Cohere transcription with tiny synthetic graphs. No downloads or speech service."""

import asyncio
import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from freefall.audio import local_speech as speech
from freefall.audio.cohere import CohereTranscribe
from freefall.audio.stt import make_stt
from freefall.cli import build_parser, main, serve_notes
from freefall.config import Config

NANO = "cohere:transcribe-2-nano"
FULL = "cohere:transcribe-2"


@pytest.mark.parametrize("spec", [NANO, FULL])
def test_cohere_is_local_even_with_a_cloud_planner(spec, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    cfg = Config(provider="deepseek:deepseek-flash", decider="local", stt=spec)
    serve_notes(cfg)
    assert cfg.stt == spec  # no automatic switch to DeepSeek ASR
    parser = build_parser()
    assert parser.parse_args(["speech-model", "install", spec]).model == spec
    assert parser.parse_args(["speech-model", "install"]).model == "parakeet:v3"


@pytest.mark.parametrize("spec,mb", [(NANO, 482), (FULL, 3465)])
def test_graphs_keep_their_own_checked_weights(spec, mb, tmp_path, monkeypatch, capsys):
    model = speech.MODELS[spec]
    assert round(sum(size for _, size, _ in model.files.values()) / 1e6) == mb
    paths = {"frontend.f32", "manifest.json", "tokenizer.json"}
    for graph in ("encoder", "cache_init", "decoder"):
        paths.update({f"{graph}/model.onnx", f"{graph}/model.onnx.data"})
    assert set(model.files) == paths
    files = {path: (path, len(path), hashlib.sha256(path.encode()).hexdigest()) for path in paths}
    monkeypatch.setitem(speech.MODELS, spec, replace(model, files=files))
    monkeypatch.setenv("FREEFALL_MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(speech, "python_supported", lambda: True)
    monkeypatch.setattr(speech, "runtime_available", lambda: True)

    def handle(request):
        prefix = f"/{model.repo}/resolve/{model.revision}/"
        assert request.url.path.startswith(prefix)
        name = request.url.path.removeprefix(prefix)
        return httpx.Response(200, content=name.encode())

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        folder = speech.install(spec, copies=[], http=client)
    assert all((folder / path).read_text() == path for path in paths)
    assert main(["speech-model", "status"]) == 0
    assert f"{spec} ready" in capsys.readouterr().out
    (folder / "decoder/model.onnx.data").unlink()
    assert not speech.installed(spec)
    assert main(["speech-model", "remove", spec]) == 0
    assert not folder.exists()


@pytest.mark.parametrize("spec,layers", [(NANO, 4), (FULL, 8)])
def test_prompt_tokens_byte_fallback_and_cache_reset(spec, layers, tmp_path, monkeypatch):
    """Run the decoder without needing numpy or ONNX Runtime in the default install."""
    monkeypatch.setattr(speech, "_model", None)
    monkeypatch.setattr(speech, "problem", lambda _: None)
    monkeypatch.setenv("FREEFALL_MODELS_DIR", str(tmp_path))
    folder = speech.model_dir(spec)
    folder.mkdir()
    config = {
        "prompts": {"auto": {"verbatim": [4, 21]}, "fr": {"verbatim": [4, 69]}},
        "eos_token_id": 3,
        "max_length": 12,
        "window_size": 400,
        "feature_bins": 128,
        "hop_size": 160,
        "max_chunk_samples": 560000,
        "boundary_search_samples": 80000,
        "energy_window_samples": 1600,
    }
    tokenizer = {
        "added_tokens": [{"id": 5, "special": True}],
        "model": {"vocab": {"<|pnc|>": 5, "▁caf": 6, "<0xC3>": 7, "<0xA9>": 8, "▁noir": 9}},
    }
    (folder / "manifest.json").write_text(json.dumps(config))
    (folder / "tokenizer.json").write_text(json.dumps(tokenizer))

    np = MagicMock()
    np.array.side_effect = lambda value, dtype: value
    wave = np.frombuffer.return_value.astype.return_value.__truediv__.return_value
    wave.__len__.return_value = 3200
    chunk, tail = MagicMock(), MagicMock()
    chunk.__len__.return_value = 3200
    tail.__len__.return_value = 0
    wave.__getitem__.side_effect = lambda s: chunk if s.start is None else tail
    monkeypatch.setitem(sys.modules, "numpy", np)
    monkeypatch.setattr(CohereTranscribe, "_features", lambda self, wave: {"features": wave})
    encoder, cache, decoder = MagicMock(), MagicMock(), MagicMock()
    encoder.run.return_value = ("hidden", "mask")
    cache.get_outputs.return_value = [SimpleNamespace(name="cache.cross")]
    cache.run.return_value = ["cross"]
    states = [SimpleNamespace(name=f"output.cache.{i}", shape=[1, 4, "past", 128]) for i in range(layers)]
    decoder.get_outputs.return_value = [SimpleNamespace(name="logits"), *states]
    inputs = []

    def step(_, feed):
        i = len(inputs) % 7
        inputs.append(feed["decoder_input_ids"][0][0])
        assert feed["input.cache.cross"] == "cross"
        assert feed["encoder_outputs.attention_mask"] == "mask"
        for layer in range(layers):
            assert feed[f"input.cache.{layer}"] == (np.empty.return_value if i == 0 else (i, layer))
        scores = MagicMock()
        scores[0, -1].argmax.return_value = [0, 5, 6, 7, 8, 9, 3][i]
        return [scores, *((i + 1, layer) for layer in range(layers))]

    decoder.run.side_effect = step
    runtime = MagicMock()
    runtime.InferenceSession.side_effect = [encoder, cache, decoder]
    monkeypatch.setitem(sys.modules, "onnxruntime", runtime)
    for code, language_token in [("fr-FR", 69), ("auto", 21), ("hi", 21)]:
        stt = make_stt(spec, Config(stt_language=code))
        assert asyncio.run(stt.transcribe(bytes(6400), 16000)) == "café noir"
        assert inputs[-7:] == [4, language_token, 5, 6, 7, 8, 9]
    calls = runtime.InferenceSession.call_args_list
    assert [Path(c.args[0]).parent.name for c in calls] == ["encoder", "cache_init", "decoder"]
    assert all(c.kwargs["providers"] == ["CPUExecutionProvider"] for c in calls)
    assert cache.run.call_count == 3


def test_mel_frames_and_bounded_chunks(monkeypatch):
    np = pytest.importorskip("numpy")
    model = CohereTranscribe.__new__(CohereTranscribe)
    model.config = {
        "hop_size": 160,
        "fft_size": 512,
        "dither": 1e-5,
        "preemphasis": 0.97,
        "max_chunk_samples": 560000,
        "boundary_search_samples": 80000,
        "energy_window_samples": 1600,
        "prompts": {"auto": {"verbatim": [4]}},
    }
    model.window = np.hanning(400).astype(np.float32)
    model.filters = np.eye(128, 257, dtype=np.float32)
    wave = np.random.default_rng(42).standard_normal(16000, dtype=np.float32)
    features = model._features(wave)
    mel = features["input_features"]
    assert mel.shape == (1, 101, 128) and mel.dtype == np.float32
    assert features["input.attention_mask"].tolist() == [[True] * 100 + [False]]
    assert np.allclose(mel[0, :-1].mean(axis=0), 0, atol=1e-5) and not mel[0, -1].any()

    lengths = []

    def decode(chunk, prompt):
        lengths.append(len(chunk))
        return str(len(lengths))

    monkeypatch.setattr(model, "_decode", decode)
    audio = np.ones(640000, dtype=np.float32)
    audio[512000:513600] = 0
    assert model.recognize(audio, "") == "1 2"
    assert lengths == [512800, 127200]
    assert model.recognize(np.zeros(16000, dtype=np.float32), "") == ""
