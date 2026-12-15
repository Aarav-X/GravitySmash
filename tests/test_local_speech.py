"""On-device speech-to-text: catalog and install, offline."""
import hashlib
import subprocess
import tomllib
from pathlib import Path

import httpx
import pytest

from freefall.audio import local_speech
from freefall.audio.stt import make_stt
from freefall.cli import main
from freefall.config import Config

SPEC = "whisper:small"


@pytest.fixture
def files(monkeypatch, tmp_path):
    data = {"a.onnx": b"a" * 5000, "vocab.txt": b"b" * 10}
    remote = {"a.onnx": "onnx/a.onnx", "vocab.txt": "vocab.txt"}
    files = {n: (remote[n], len(d), hashlib.sha256(d).hexdigest()) for n, d in data.items()}
    monkeypatch.setitem(local_speech.MODELS, SPEC, local_speech.LocalModel("tiny", "org/tiny", "abc123", files, "whisper", "int8"))
    monkeypatch.setattr(local_speech, "other_copies", lambda: [])
    monkeypatch.setenv("FREEFALL_MODELS_DIR", str(tmp_path / "models"))
    return data


def web(data, seen=None):
    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        if seen is not None:
            seen.append(str(request.url))
        return httpx.Response(200, content=data[name]) if name in data else httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_install_downloads_a_pinned_revision_and_reports_progress(files):
    seen, steps = [], []
    assert not local_speech.installed(SPEC)
    folder = local_speech.install(SPEC, steps.append, http=web(files, seen))
    assert local_speech.installed(SPEC) and (folder / "a.onnx").read_bytes() == files["a.onnx"]
    assert all(u.startswith("https://huggingface.co/org/tiny/resolve/abc123/") for u in seen)
    assert steps == sorted(steps) and steps[-1] == 1.0
    local_speech.remove(SPEC)
    assert not local_speech.installed(SPEC)


def test_a_wrong_or_failed_download_never_looks_installed(files):
    with pytest.raises(local_speech.LocalSpeechError, match="not the expected"):
        local_speech.install(SPEC, http=web({**files, "a.onnx": b"x" * 5000}))
    with pytest.raises(local_speech.LocalSpeechError, match="Download failed"):
        local_speech.install(SPEC, http=web({"a.onnx": files["a.onnx"]}))
    assert not local_speech.installed(SPEC) and not list(local_speech.model_dir(SPEC).glob("*.part"))


def test_install_reuses_a_verified_copy(files, tmp_path):
    other = tmp_path / "other"
    (other / "tiny/onnx").mkdir(parents=True)
    (other / "tiny/onnx/a.onnx").write_bytes(files["a.onnx"])
    (other / "tiny/vocab.txt").write_bytes(b"z" * 10)  # right size, wrong content
    seen = []
    local_speech.install(SPEC, copies=[other], http=web(files, seen))
    assert local_speech.installed(SPEC) and [u.rsplit("/", 1)[-1] for u in seen] == ["vocab.txt"]


def test_speech_model_command(files, monkeypatch, capsys):
    monkeypatch.setattr(local_speech, "python_supported", lambda: True)
    monkeypatch.setattr(local_speech, "runtime_available", lambda: True)
    assert main(["speech-model", "status"]) == 0
    out = capsys.readouterr().out
    assert f"{SPEC} missing\n" in out and "needs-runtime" not in out
    monkeypatch.setattr(local_speech, "installed", lambda spec: True)
    monkeypatch.setattr(local_speech, "runtime_available", lambda: False)
    assert main(["speech-model", "status"]) == 0
    out = capsys.readouterr().out  # a model without the extra cannot run, so it is offered again
    assert out.startswith("needs-runtime\n") and f"{SPEC} missing\n" in out
    monkeypatch.setattr(local_speech, "python_supported", lambda: False)
    assert main(["speech-model", "status"]) == 0 and capsys.readouterr().out == "unavailable\n"
    assert main(["speech-model", "install", SPEC]) == 1 and "error On-device speech needs Python 3.12" in capsys.readouterr().out


@pytest.fixture
def no_extra(monkeypatch):
    """A default install: the extra is missing, and commands are recorded."""
    state = {"have": False, "code": 0, "commands": []}

    def run(cmd, **_):
        state["commands"].append(cmd)
        state["have"] = state["code"] == 0
        return subprocess.CompletedProcess(cmd, state["code"], "", "no route to host\n")

    monkeypatch.setattr(local_speech, "python_supported", lambda: True)
    monkeypatch.setattr(local_speech, "runtime_available", lambda: state["have"])
    monkeypatch.setattr(local_speech, "runtime_pins", lambda: ["onnx-asr==0.13.0", "numpy==2.5.5"])
    monkeypatch.setattr(local_speech.subprocess, "run", run)
    return state


def test_the_first_model_download_installs_the_extra(files, no_extra, monkeypatch, capsys):
    monkeypatch.setattr(local_speech, "install", lambda spec, progress: progress(1.0))
    assert main(["speech-model", "install", SPEC]) == 0
    assert capsys.readouterr().out == "runtime\nprogress 1.00\nready\n"
    assert main(["speech-model", "install", SPEC]) == 0  # already there: not installed again
    assert len(no_extra["commands"]) == 1
    assert no_extra["commands"][0][-4:] == ["--only-binary", ":all:", "onnx-asr==0.13.0", "numpy==2.5.5"]


def test_a_failed_extra_install_says_so_and_downloads_no_model(files, no_extra, monkeypatch, capsys):
    no_extra["code"] = 1
    monkeypatch.setattr(local_speech, "install", lambda *a: pytest.fail("downloaded a model that cannot run"))
    assert main(["speech-model", "install", SPEC]) == 1
    got = capsys.readouterr()
    assert got.out.startswith("runtime\nerror Could not install on-device speech.") and "no route to host" in got.err


def test_without_pip_the_extra_is_installed_with_uv(monkeypatch):
    monkeypatch.setattr(local_speech.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(local_speech.shutil, "which", lambda name, path=None: "/opt/uv" if path else None)
    assert local_speech._installer()[:3] == ["/opt/uv", "pip", "install"]
    monkeypatch.setattr(local_speech.shutil, "which", lambda name, path=None: None)
    with pytest.raises(local_speech.LocalSpeechError, match="needs pip or uv"):
        local_speech._installer()


def test_a_missing_extra_is_explained(files, no_extra, capsys):
    with pytest.raises(local_speech.LocalSpeechError, match=f"local-stt extra.*speech-model install {SPEC}"):
        local_speech._run(SPEC, b"")
    assert main(["run", "--voice-file", "x.wav", "--stt", SPEC, "--provider", "fake:demo"]) == 2
    assert "local-stt" in capsys.readouterr().err


def test_the_extra_stays_out_of_the_default_install():
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    extra = {p.split("==")[0] for p in project["optional-dependencies"]["local-stt"]}
    assert {"onnx-asr", "onnxruntime", "numpy"} <= extra
    assert not extra & {p.split("==")[0] for p in project["dependencies"]}


def test_local_speech_needs_no_key():
    from freefall.cli import serve_notes

    cfg = Config(provider="fake:demo", decider="local", stt="parakeet:v3")
    assert serve_notes(cfg) == [] and cfg.stt == "parakeet:v3"


def test_the_catalog_is_pinned_and_each_spec_makes_a_recognizer():
    for spec, m in local_speech.MODELS.items():
        assert len(m.revision) == 40 and all(len(sha) == 64 and size > 0 for _, size, sha in m.files.values())
        assert make_stt(spec, Config()).name == spec
    assert len({m.folder for m in local_speech.MODELS.values()}) == len(local_speech.MODELS)


def test_language_follows_the_user(monkeypatch):
    monkeypatch.setenv("FREEFALL_SPEECH_LANGUAGE", "fr-FR")
    assert local_speech.language(("en", "de", "es", "fr")) == "fr"
