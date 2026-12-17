import json
import os
import stat
import subprocess
import sys

import pytest

from freefall import linux_desktop as desktop


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_config_round_trip_keeps_unknown_fields_and_tables(home):
    path = desktop.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(
        'provider = "gemini:gemini-3.1-flash-lite"\n'
        "max_turns = 4\n"
        'note = "say \\"hi\\""\n'
        "[ollama]\n"
        "think = true\n"
        "[base_urls]\n"
        'openrouter = "https://example.test/v1"\n'
    )
    desktop.update_config({"provider": "openrouter:google/gemini-3.1-flash-lite", "stt": "whisper:small"})
    data = desktop.load_raw_config()
    assert data["provider"] == "openrouter:google/gemini-3.1-flash-lite"
    assert data["stt"] == "whisper:small"
    assert data["max_turns"] == 4
    assert data["note"] == 'say "hi"'
    assert data["ollama"] == {"think": True}
    assert data["base_urls"] == {"openrouter": "https://example.test/v1"}
    assert desktop.load_raw_config(path) == data


def test_update_config_removes_keys_with_none(home):
    desktop.update_config({"provider": "openrouter:google/gemini-3.1-flash-lite", "stt_language": "es"})
    desktop.update_config({"stt_language": None})
    assert "stt_language" not in desktop.load_raw_config()


def test_missing_config_is_empty(home):
    assert desktop.load_raw_config() == {}


def test_broken_config_is_explained(home):
    path = desktop.config_path()
    path.parent.mkdir(parents=True)
    path.write_text("provider = [")
    with pytest.raises(desktop.DesktopError, match="cannot read config"):
        desktop.load_raw_config()


def test_keys_are_saved_private_and_can_be_removed(home):
    desktop.save_key("OPENROUTER_API_KEY", "  sk-or-v1-test  ")
    path = desktop.keys_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert desktop.load_keys() == {"OPENROUTER_API_KEY": "sk-or-v1-test"}
    desktop.save_key("OPENAI_API_KEY", "sk-openai")
    assert desktop.load_keys()["OPENROUTER_API_KEY"] == "sk-or-v1-test"
    desktop.remove_key("OPENROUTER_API_KEY")
    assert desktop.load_keys() == {"OPENAI_API_KEY": "sk-openai"}
    desktop.remove_key("OPENAI_API_KEY")
    assert desktop.load_keys() == {}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_saving_a_key_rejects_empty_and_bad_names(home):
    with pytest.raises(desktop.DesktopError, match="empty"):
        desktop.save_key("OPENROUTER_API_KEY", "   ")
    with pytest.raises(desktop.DesktopError, match="invalid key name"):
        desktop.save_key("BAD NAME", "secret")


def test_key_info_prefers_saved_then_environment_then_opencode(home):
    auth = home / ".local" / "share" / "opencode" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps({"openrouter": {"key": "sk-or-opencode"}}))
    assert desktop.key_info("openrouter", stored={}, environ={}, home=home)["state"] == "opencode"
    assert desktop.key_info("openrouter", stored={}, environ={}, home=home)["ready"] is True
    from_env = desktop.key_info("openrouter", stored={}, environ={"OPENROUTER_API_KEY": "sk-or-env"}, home=home)
    assert from_env["state"] == "env" and from_env["source"] == "$OPENROUTER_API_KEY"
    from_saved = desktop.key_info(
        "openrouter",
        stored={"OPENROUTER_API_KEY": "sk-or-saved"},
        environ={"OPENROUTER_API_KEY": "sk-or-env"},
        home=home,
    )
    assert from_saved["state"] == "saved" and from_saved["source"] == "saved for Freefall"
    missing = desktop.key_info("openai", stored={}, environ={}, home=home)
    assert missing["state"] == "missing" and missing["env"] == "OPENAI_API_KEY"
    no_key = desktop.key_info("fake", stored={}, environ={}, home=home)
    assert no_key["needed"] is False and no_key["ready"] is True


def test_key_aliases_and_candidates():
    assert desktop.key_info("claude", stored={}, environ={}, home="/nonexistent")["env"] == "ANTHROPIC_API_KEY"
    assert desktop.key_info("google", stored={}, environ={}, home="/nonexistent")["env"] == "GEMINI_API_KEY"
    assert desktop.key_info("ollama", stored={}, environ={}, home="/nonexistent")["needed"] is False


def test_provider_presets_and_specs():
    openrouter = desktop.provider_for("openrouter")
    assert openrouter and openrouter["default_model"] == "google/gemini-3.1-flash-lite"
    assert desktop.provider_spec("openrouter", "") == "openrouter:google/gemini-3.1-flash-lite"
    assert desktop.provider_spec("OpenRouter", "x/y") == "openrouter:x/y"
    assert desktop.provider_spec("ollama", "qwen2.5vl:7b") == "ollama:qwen2.5vl:7b"
    assert "OPENROUTER_API_KEY" in [p["env"] for p in desktop.PROVIDERS if p["vendor"] == "openrouter"]
    assert desktop.provider_for("claude")["vendor"] == "anthropic"


def test_shell_export_is_safe_to_eval(home):
    desktop.save_key("OPENROUTER_API_KEY", "sk-or-it's-a-test")
    script = desktop.shell_export() + '\nprintf "%s" "$OPENROUTER_API_KEY"'
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert proc.returncode == 0
    assert proc.stdout == "sk-or-it's-a-test"


def test_main_export_and_opencode(home, capsys):
    auth = home / ".local" / "share" / "opencode" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps({"openrouter": {"key": "sk-or-opencode"}}))
    assert desktop.main(["opencode"]) == 0
    assert capsys.readouterr().out.strip() == "sk-or-opencode"
    desktop.save_key("OPENAI_API_KEY", "sk-openai")
    assert desktop.main(["export"]) == 0
    assert capsys.readouterr().out.strip() == "export OPENAI_API_KEY=sk-openai"
    assert desktop.main(["bogus"]) == 2


def test_gui_prefs_defaults_clamp_and_survive_corruption(home):
    assert desktop.load_gui_prefs() == desktop.DEFAULT_PREFS
    saved = desktop.save_gui_prefs({"mode": "guide", "private": " firefox ", "seconds": 9999})
    assert saved == {"mode": "guide", "private": "firefox", "seconds": 600, "drive_consent": False}
    assert desktop.load_gui_prefs() == saved
    desktop.prefs_path().write_text("{broken")
    assert desktop.load_gui_prefs() == desktop.DEFAULT_PREFS
    assert desktop.sanitize_prefs({"mode": "drive", "seconds": True}) == desktop.DEFAULT_PREFS
    consent = desktop.sanitize_prefs({"mode": "drive", "drive_consent": True, "seconds": 90})
    assert consent == {"mode": "drive", "private": "", "seconds": 90, "drive_consent": True}


def test_provider_model_choices_include_defaults_and_customs():
    choices = desktop.model_choices("openrouter")
    assert choices[0] == "google/gemini-3.1-flash-lite"
    assert "anthropic/claude-haiku-5-5" in choices
    assert len(choices) == len(set(choices))
    assert desktop.model_choices("unknown") == []
    for provider in desktop.PROVIDERS:
        assert provider["default_model"] in desktop.model_choices(provider["vendor"])


def test_redaction_removes_known_values_and_token_shapes():
    secrets = desktop.known_secret_values(environ={"OPENROUTER_API_KEY": "sk-or-secret-value"})
    text = "key sk-or-secret-value Bearer abcdef12345 AIza" + "a" * 32 + " ?key=abc123"
    redacted = desktop.redact(text, secrets)
    assert "sk-or-secret-value" not in redacted
    assert "sk-or-" not in redacted
    assert "abcdef12345" not in redacted
    assert "a" * 32 not in redacted
    assert "abc123" not in redacted
    assert redacted.count("[redacted]") >= 4


def test_config_cli_shell_export_works_with_the_venv_python(home):
    desktop.save_key("OPENROUTER_API_KEY", "sk-or-value")
    env = dict(os.environ, HOME=str(home), PYTHONPATH=str(desktop.Path(__file__).resolve().parents[1] / "src"))
    proc = subprocess.run(
        [sys.executable, "-m", "freefall.linux_desktop", "export"], capture_output=True, text=True, env=env
    )
    assert proc.returncode == 0
    assert "export OPENROUTER_API_KEY=sk-or-value" in proc.stdout
