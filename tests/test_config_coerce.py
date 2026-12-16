from freefall.config import load_config


def test_env_list_strips_whitespace_and_skips_blank_entries(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(
        "FREEFALL_EXCLUDE_BUNDLE_IDS",
        " com.apple.keychainaccess , , com.1password.1password ",
    )
    cfg = load_config()
    assert cfg.exclude_bundle_ids == [
        "com.apple.keychainaccess",
        "com.1password.1password",
    ]
