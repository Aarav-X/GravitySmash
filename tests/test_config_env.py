import pytest

from freefall import config
from freefall.config import Config, _coerce, load_config


@pytest.fixture(autouse=True)
def no_user_config(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_PATHS", [tmp_path / "absent.toml"])
    for name in ("FREEFALL_DRY_RUN", "FREEFALL_MAX_TURNS", "FREEFALL_FPS", "FREEFALL_EXCLUDE_BUNDLE_IDS",
                 "FREEFALL_PROVIDER", "FREEFALL_OPENROUTER_BASE_URL", "FREEFALL_OPENAI_COMPATIBLE_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "Yes", "on"])
def test_bool_accepts_the_usual_truthy_spellings(raw):
    assert _coerce(False, raw) is True


@pytest.mark.parametrize("raw", ["0", "false", "FALSE", "no", "off", ""])
def test_bool_reads_the_usual_falsy_spellings_as_false(raw):
    assert _coerce(True, raw) is False


def test_int_and_float_are_parsed_from_text():
    assert _coerce(6, "12") == 12 and isinstance(_coerce(6, "12"), int)
    assert _coerce(4.0, "2.5") == 2.5
    assert _coerce(4.0, "3") == 3.0 and isinstance(_coerce(4.0, "3"), float)
    assert _coerce(6, " 7 ") == 7


def test_list_splits_on_commas_and_drops_empty_items():
    assert _coerce([], "a.b,c.d") == ["a.b", "c.d"]
    assert _coerce([], "a,,b,") == ["a", "b"]
    assert _coerce([], "") == []


def test_string_is_kept_as_is():
    assert _coerce("x", "openai:gpt") == "openai:gpt"


def test_environment_overrides_each_field_type(monkeypatch):
    monkeypatch.setenv("FREEFALL_DRY_RUN", "false")
    monkeypatch.setenv("FREEFALL_MAX_TURNS", "9")
    monkeypatch.setenv("FREEFALL_FPS", "2.5")
    monkeypatch.setenv("FREEFALL_EXCLUDE_BUNDLE_IDS", "com.a.One,com.b.Two")
    monkeypatch.setenv("FREEFALL_PROVIDER", "fake:demo")
    cfg = load_config()
    assert cfg.dry_run is False and cfg.max_turns == 9 and cfg.fps == 2.5
    assert cfg.exclude_bundle_ids == ["com.a.One", "com.b.Two"]
    assert cfg.provider == "fake:demo"


def test_unset_environment_keeps_the_defaults():
    cfg = load_config()
    assert cfg.max_turns == Config().max_turns and cfg.dry_run is True


def test_environment_beats_the_config_file_and_overrides_beat_both(monkeypatch, tmp_path):
    path = tmp_path / "freefall.toml"
    path.write_text("max_turns = 3\nfps = 1\n", encoding="utf-8")
    assert load_config(path).max_turns == 3
    monkeypatch.setenv("FREEFALL_MAX_TURNS", "8")
    cfg = load_config(path, overrides={"fps": 5, "max_turns": None})
    assert (cfg.max_turns, cfg.fps) == (8, 5.0)


def test_dict_fields_are_not_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("FREEFALL_KEY_ENVS", "x")
    monkeypatch.setenv("FREEFALL_BASE_URLS", "x")
    cfg = load_config()
    assert cfg.key_envs == Config().key_envs and cfg.base_urls == Config().base_urls


def test_pointer_variables_apply_only_when_set(monkeypatch, tmp_path):
    path = tmp_path / "freefall.toml"
    path.write_text('pointer = "dexter"\ndexter_allow_cleartext = true\n', encoding="utf-8")
    assert load_config(path).pointer == "dexter"
    monkeypatch.setenv("FREEFALL_POINTER", "")
    monkeypatch.setenv("FREEFALL_DEXTER_ALLOW_CLEARTEXT", "")
    cfg = load_config(path)
    assert cfg.pointer == "dexter" and cfg.dexter_allow_cleartext is True
    monkeypatch.setenv("FREEFALL_DEXTER_ALLOW_CLEARTEXT", "yes")
    monkeypatch.setenv("FREEFALL_POINTER_GUARD_BOX", "0,0,10,10")
    cfg = load_config()
    assert cfg.dexter_allow_cleartext is True and cfg.pointer_guard_box == "0,0,10,10"


def test_base_url_environment_beats_the_config_and_loses_its_slash(monkeypatch):
    cfg = Config()
    cfg.base_urls["openrouter"] = "https://file.example/v1"
    assert cfg.base_url("openrouter") == "https://file.example/v1"
    monkeypatch.setenv("FREEFALL_OPENROUTER_BASE_URL", "https://env.example/v1/")
    assert cfg.base_url("openrouter") == "https://env.example/v1"


def test_base_url_variable_name_turns_dashes_into_underscores(monkeypatch):
    monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "http://127.0.0.1:9000/v1")
    assert Config().base_url("openai-compatible") == "http://127.0.0.1:9000/v1"


def test_unknown_vendor_without_a_url_has_no_base_url():
    assert Config().base_url("nowhere") == ""
