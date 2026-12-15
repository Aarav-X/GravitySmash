"""Offline checks for the Mac app's Command Line Tools resource build."""

import json
import plistlib
from pathlib import Path

import pytest

from app.scripts import localize


def test_shipped_tables_round_trip(tmp_path: Path) -> None:
    localize.build(tmp_path)
    for name in ("Localizable", "InfoPlist"):
        catalog = json.loads((localize.RESOURCES / f"{name}.xcstrings").read_text(encoding="utf-8"))
        for language in ("en", "zh-Hans", "zh-Hant"):
            path = tmp_path / f"{language}.lproj" / f"{name}.strings"
            table = plistlib.loads(path.read_bytes())
            assert table.keys() == catalog["strings"].keys()
            for key, entry in catalog["strings"].items():
                unit = entry["localizations"].get(language)
                assert table[key] == (unit["stringUnit"]["value"] if unit else key)


@pytest.mark.parametrize("bad", [None, "", "   ", "只剩 %@", "%lld %@", "%2$lld %2$lld", "%1$@ %lld", "%@ %d"])
def test_reject_missing_or_unsafe_translation(tmp_path: Path, bad: str | None) -> None:
    key = "Freefall requests confirmation for %@. Seconds left: %lld."
    translations = {"zh-Hans": {"stringUnit": {"state": "translated", "value": "请在 %2$lld 秒内确认：%1$@"}}}
    if bad is not None:
        translations["zh-Hant"] = {"stringUnit": {"state": "translated", "value": bad}}
    data = {"sourceLanguage": "en", "strings": {key: {"localizations": translations}}}
    path = tmp_path / "Localizable.xcstrings"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        localize.compile_catalog(path)
    assert f"{path.name} zh-Hant {key!r}" in str(error.value)


def test_invalid_source_format_identifies_english(tmp_path: Path) -> None:
    path = tmp_path / "Localizable.xcstrings"
    key = "Save %d files"
    translations = {
        "zh-Hans": {"stringUnit": {"state": "translated", "value": "保存 %lld 个文件"}},
        "zh-Hant": {"stringUnit": {"state": "translated", "value": "儲存 %lld 個檔案"}},
    }
    data = {"sourceLanguage": "en", "strings": {key: {"localizations": translations}}}
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        localize.compile_catalog(path)
    assert f"{path.name} en {key!r}" in str(error.value)


def test_reject_duplicate_keys(tmp_path: Path) -> None:
    path = tmp_path / "Localizable.xcstrings"
    path.write_text('{"sourceLanguage": "en", "strings": {"Stop": {}, "Stop": {}}}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate key"):
        localize.compile_catalog(path)


@pytest.mark.parametrize("state", ["new", "needs_review", "stale"])
def test_reject_unfinished_translation(tmp_path: Path, state: str) -> None:
    source = localize.RESOURCES / "Localizable.xcstrings"
    data = json.loads(source.read_text(encoding="utf-8"))
    unit = data["strings"]["Cancel"]["localizations"]["zh-Hans"]["stringUnit"]
    unit["state"] = state
    path = tmp_path / source.name
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="zh-Hans.*Cancel"):
        localize.compile_catalog(path)


def test_literal_percent_does_not_consume_an_argument() -> None:
    assert localize.arguments("%@ 100%% %lld") == localize.arguments("100%% %2$lld %1$@")
    assert localize.arguments("%.1f") != localize.arguments("%.2f")


def test_contextual_keys_keep_their_english_defaults() -> None:
    tables = localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings")
    assert tables["en"]["confirmation.now"] == "Now"
    assert tables["en"]["voice.selection"] == "Voice"
    for language in ("zh-Hans", "zh-Hant"):
        assert tables[language]["confirmation.now"] != tables[language]["Now"]
        assert tables[language]["voice.selection"] != tables[language]["Voice"]


def test_countdown_is_a_confirmation_deadline() -> None:
    # BuddyModel declines on timeout. Do not imply that waiting approves an action.
    tables = localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings")
    prompt = "Freefall requests confirmation for %@. Seconds left: %lld."
    assert tables["zh-Hans"]["%lld s left"] == "剩余 %lld 秒"
    assert tables["zh-Hant"]["%lld s left"] == "剩餘 %lld 秒"
    assert "%2$lld 秒内确认" in tables["zh-Hans"][prompt]
    assert "%2$lld 秒內確認" in tables["zh-Hant"][prompt]
