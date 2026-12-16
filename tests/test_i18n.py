"""Internationalization (i18n) catalog integrity, locale detection, and CLI localization."""

from __future__ import annotations

import asyncio
import plistlib
import re
import string
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from freefall import cli
from freefall.commands import parse_line
from freefall.config import Config, ConfigError, load_config
from freefall.i18n import (
    LOCALES_DIR,
    detect_system_locale,
    fallback_chain,
    format_message,
    get_locale,
    load_catalog,
    locale_context,
    locale_metadata,
    normalize_locale,
    resolve_locale,
    set_locale,
    supported_locales,
    t,
)
from freefall.safety.gate import Verdict, terminal_confirm


def _placeholders(template: str) -> set[str]:
    fields: set[str] = set()
    for _, field_name, _, _ in string.Formatter().parse(template):
        if field_name is not None:
            fields.add(field_name)
    return fields


# ------------------------------------------------------------ catalog integrity
def test_supported_locales_includes_en_and_zh_cn():
    locales = supported_locales()
    assert locales[0] == "en"
    assert "zh-CN" in locales
    meta = {m["code"]: m for m in locale_metadata()}
    assert meta["en"]["name"] == "English"
    assert meta["zh-CN"]["name"] == "简体中文"


def test_every_locale_catalog_matches_en_keys_and_placeholders():
    en = load_catalog("en")
    assert en, "en.json must not be empty"
    for path in sorted(LOCALES_DIR.glob("*.json")):
        code = path.stem
        cat = load_catalog(code)
        assert cat.get("meta.code") == code, f"{path.name}: meta.code must equal {code!r}"
        missing = sorted(set(en) - set(cat))
        extra = sorted(set(cat) - set(en))
        assert not missing, f"{path.name}: missing keys: {missing}"
        assert not extra, f"{path.name}: unknown keys: {extra}"
        for key, en_val in en.items():
            val = cat[key]
            assert isinstance(val, str) and val.strip(), f"{path.name}: empty translation for {key!r}"
            assert _placeholders(val) == _placeholders(en_val), (
                f"{path.name}: placeholder mismatch for {key!r}: got {_placeholders(val)}, expected {_placeholders(en_val)}"
            )


# -------------------------------------------------- normalization & resolution
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ""),
        ("", ""),
        ("auto", ""),
        ("AUTO", ""),
        ("system", ""),
        ("C", "en"),
        ("POSIX", "en"),
        ("C.UTF-8", "en"),
        ("en_US.UTF-8", "en"),
        ("en-GB", "en"),
        ("zh", "zh-CN"),
        ("zh_CN", "zh-CN"),
        ("zh_CN.UTF-8", "zh-CN"),
        ("zh-Hans", "zh-CN"),
        ("zh-Hans-CN", "zh-CN"),
        ("zh_SG.UTF-8", "zh-CN"),
        ("zh_TW.UTF-8", "zh-TW"),
        ("zh-Hant-HK", "zh-TW"),
        ("ja_JP.UTF-8@euro", "ja-JP"),
    ],
)
def test_normalize_locale(raw, expected):
    assert normalize_locale(raw) == expected


def test_normalize_locale_strict_rejects_invalid():
    with pytest.raises(ValueError, match="unknown ui_language"):
        normalize_locale("not a valid locale!", strict=True)
    assert normalize_locale("not a valid locale!", strict=False) == ""


def test_fallback_chain_orders_variants_then_english():
    assert fallback_chain("zh-TW") == ("zh-TW", "zh-CN", "en")
    assert fallback_chain("zh-CN") == ("zh-CN", "en")
    assert fallback_chain("en") == ("en",)
    assert fallback_chain("fr-CA") == ("fr-CA", "fr", "en")


def test_resolve_locale_precedence():
    supported = ("en", "zh-CN")
    # Explicit flag wins over env, config, and OS locale.
    assert (
        resolve_locale(
            explicit="zh-CN",
            config_lang="en",
            env={"FREEFALL_UI_LANGUAGE": "en", "LANG": "en_US.UTF-8"},
            supported=supported,
        )
        == "zh-CN"
    )
    # FREEFALL_UI_LANGUAGE wins over FREEFALL_LANG and config.
    assert (
        resolve_locale(
            config_lang="en",
            env={"FREEFALL_UI_LANGUAGE": "zh_CN.UTF-8", "FREEFALL_LANG": "en", "LANG": "en_US.UTF-8"},
            supported=supported,
        )
        == "zh-CN"
    )
    # FREEFALL_LANG alias wins over config.
    assert (
        resolve_locale(
            config_lang="en",
            env={"FREEFALL_LANG": "zh-Hans", "LANG": "en_US.UTF-8"},
            supported=supported,
        )
        == "zh-CN"
    )
    # Config wins over OS locale.
    assert resolve_locale(config_lang="zh-CN", env={"LANG": "en_US.UTF-8"}, supported=supported) == "zh-CN"
    # OS locale used when config is auto/empty; zh-TW falls back to zh-CN.
    assert resolve_locale(config_lang="auto", env={"LANG": "zh_TW.UTF-8"}, supported=supported) == "zh-CN"
    # Unsupported locale falls back to en.
    assert resolve_locale(explicit="de-DE", env={}, supported=supported) == "en"


def test_detect_system_locale_checks_lc_all_then_lc_messages_then_lang():
    assert detect_system_locale({"LC_ALL": "zh_CN.UTF-8", "LANG": "en_US.UTF-8"}) == "zh-CN"
    assert detect_system_locale({"LC_MESSAGES": "zh_CN.UTF-8", "LANG": "en_US.UTF-8"}) == "zh-CN"
    assert detect_system_locale({"LANG": "zh_CN.UTF-8"}) == "zh-CN"
    assert detect_system_locale({}) == "en"


def test_locale_context_and_safe_formatting():
    assert get_locale() == "en"
    with locale_context("zh-CN") as active:
        assert active == "zh-CN"
        assert get_locale() == "zh-CN"
        assert "环境诊断" in t("doctor.header", version="0.2.0")
    assert get_locale() == "en"
    # Unknown key falls back gracefully to default or key itself.
    assert t("nonexistent.key", default="fallback text") == "fallback text"
    assert t("nonexistent.key") == "nonexistent.key"
    # Missing placeholder never crashes at runtime.
    out = format_message("doctor.header", "zh-CN", wrong_arg="x")
    assert "{version}" in out


# -------------------------------------------------------------- config & CLI
def test_config_ui_language_validation(tmp_path, monkeypatch):
    monkeypatch.delenv("FREEFALL_UI_LANGUAGE", raising=False)
    ok_toml = tmp_path / "ok.toml"
    ok_toml.write_text('ui_language = "zh_CN"\n', encoding="utf-8")
    assert load_config(ok_toml).ui_language == "zh-CN"

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text('ui_language = "12345"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown ui_language"):
        load_config(bad_toml)


def test_cli_help_localized_via_lang_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--lang", "zh-CN", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "语音与屏幕桌面智能体" in out
    assert "检查权限" in out


def test_cli_doctor_localized_in_zh_cn(monkeypatch, capsys, tmp_path):
    cfg = Config(provider="fake:demo", decider="local", ui_language="zh-CN")
    monkeypatch.setattr(cli, "_config_from_args", lambda args: (set_locale("zh-CN"), cfg)[1])
    monkeypatch.setattr(cli, "_perm_checks", lambda: [])
    monkeypatch.setattr(
        cli, "_local_servers", AsyncMock(return_value=[("ollama", "已连通 http://127.0.0.1:11434/v1（1 个模型）")])
    )
    monkeypatch.setattr(cli, "_port_open", lambda *args: True)
    monkeypatch.setattr(cli, "app_selection", lambda: (None, None))
    monkeypatch.setattr(cli, "pointer_check", lambda c: ("未启用", None))
    monkeypatch.setattr(cli, "voice_check", lambda c: ("fake:hi", None))
    monkeypatch.setattr(cli, "chatgpt_plan_check", lambda c: ("未找到", None))
    monkeypatch.setattr(cli, "agent_accounts_check", lambda: [])

    from freefall.capture import displays

    monkeypatch.setattr(displays, "list_displays", lambda: [])
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))

    assert cli.main(["--lang", "zh-CN", "doctor"]) == 0
    out = capsys.readouterr().out
    assert "环境诊断" in out
    assert "系统权限" in out
    assert "一切就绪" in out


def test_cli_local_up_recognizes_localized_reachable_strings():
    with locale_context("zh-CN"):
        local = [
            ("ollama", t("doctor.local_reachable", url="http://127.0.0.1:11434/v1", count=0)),
            ("lmstudio", t("doctor.local_reachable", url="http://127.0.0.1:1234/v1", count=2)),
            ("vllm", t("doctor.local_not_running", url="http://127.0.0.1:8000/v1")),
        ]
        assert cli._local_up(local) == {"lmstudio"}


def test_cli_run_notes_and_replay_in_zh_cn(monkeypatch, capsys, tmp_path):
    assert cli.main(["run", "--lang", "zh-CN"]) == 2
    assert "未指定任务" in capsys.readouterr().out

    cfg_path = tmp_path / "freefall.toml"
    cfg_path.write_text(f'data_dir = "{tmp_path.as_posix()}"\nui_language = "zh-CN"\n', encoding="utf-8")
    monkeypatch.delenv("FREEFALL_UI_LANGUAGE", raising=False)
    assert cli.main(["notes", "--config", str(cfg_path)]) == 0
    assert "尚无应用备注" in capsys.readouterr().out

    empty_runs = tmp_path / "empty_runs"
    empty_runs.mkdir()
    assert cli.main(["replay", "--lang", "zh-CN", str(empty_runs)]) == 1
    assert "没有运行记录" in capsys.readouterr().out


def test_terminal_confirm_prompt_localized_and_safe(monkeypatch):
    prompts: list[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return "y"

    monkeypatch.setattr("builtins.input", fake_input)
    cmd = parse_line("press cmd+q")
    assert cmd is not None
    verdict = Verdict("confirm", "quits or closes: cmd+q")
    with locale_context("zh-CN"):
        assert asyncio.run(terminal_confirm(cmd, verdict)) is True
    assert prompts and "[安全确认]" in prompts[0] and "[y/N]" in prompts[0]


# ------------------------------------------------------------ macOS Swift catalog parity

_SWIFT_ENTRY = re.compile(r'^\s*"([^"]+)"\s*:\s*"((?:\\.|[^"\\])*)"\s*,?\s*$')
_SWIFT_LOOKUP = re.compile(r'(?:\bstate\.t|\bself\.t|\bL10n\.string|\bL10n\.format|\bt)\(\s*"([a-z][a-zA-Z0-9_.-]*)"')
_PLIST_STRINGS_KEY = re.compile(r'^\s*"([^"]+)"\s*=\s*"((?:\\.|[^"\\])*)"\s*;\s*$')


def _parse_swift_catalog(path: Path) -> tuple[dict[str, str], list[str]]:
    entries: dict[str, str] = {}
    duplicates: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _SWIFT_ENTRY.match(line)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if key in entries:
            duplicates.append(key)
        entries[key] = val
    return entries, duplicates


def test_swift_locale_catalogs_have_full_parity_and_valid_references() -> None:
    root = Path(__file__).resolve().parent.parent
    locales_dir = root / "app" / "Sources" / "FreefallCore" / "Locales"
    en_file = locales_dir / "LocaleEn.swift"
    zh_file = locales_dir / "LocaleZhHans.swift"
    assert en_file.is_file() and zh_file.is_file()

    en, en_dups = _parse_swift_catalog(en_file)
    zh, zh_dups = _parse_swift_catalog(zh_file)
    assert not en_dups, f"duplicate keys in LocaleEn.swift: {en_dups}"
    assert not zh_dups, f"duplicate keys in LocaleZhHans.swift: {zh_dups}"
    assert en, "LocaleEn.swift must not be empty"
    assert set(zh.keys()) == set(en.keys()), (
        f"Swift catalog mismatch: missing={sorted(set(en) - set(zh))}, extra={sorted(set(zh) - set(en))}"
    )

    placeholder_re = re.compile(r"(?<!\\u)\{([a-zA-Z0-9_]+)\}")
    for key, en_val in en.items():
        zh_val = zh[key]
        assert zh_val.strip(), f"empty zh-CN translation for {key}"
        assert set(placeholder_re.findall(zh_val)) == set(placeholder_re.findall(en_val)), (
            f"placeholder mismatch in Swift catalog for {key}: en={en_val!r}, zh={zh_val!r}"
        )

    # Every static key referenced via state.t / L10n.string / L10n.format must exist in both catalogs.
    missing_refs: list[str] = []
    for swift_file in (root / "app" / "Sources").rglob("*.swift"):
        if swift_file.parent == locales_dir:
            continue
        text = swift_file.read_text(encoding="utf-8")
        for m in _SWIFT_LOOKUP.finditer(text):
            key = m.group(1)
            if "." not in key:
                continue
            if key not in en:
                missing_refs.append(f"{swift_file.relative_to(root)}: {key}")
    assert not missing_refs, f"missing Swift localization keys: {missing_refs}"


def test_macos_info_plist_and_lproj_strings_are_consistent() -> None:
    root = Path(__file__).resolve().parent.parent
    resources = root / "app" / "Resources"
    plist = plistlib.loads((resources / "Freefall-Info.plist").read_bytes())
    assert "en" in plist.get("CFBundleLocalizations", [])
    assert "zh-Hans" in plist.get("CFBundleLocalizations", [])

    def load_strings(path: Path) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            m = _PLIST_STRINGS_KEY.match(line)
            if m:
                out[m.group(1)] = m.group(2)
        return out

    en_strings = load_strings(resources / "en.lproj" / "InfoPlist.strings")
    zh_strings = load_strings(resources / "zh-Hans.lproj" / "InfoPlist.strings")
    assert set(en_strings.keys()) == set(zh_strings.keys())
    for key in (
        "NSScreenCaptureUsageDescription",
        "NSMicrophoneUsageDescription",
        "NSAppleEventsUsageDescription",
        "NSAccessibilityUsageDescription",
    ):
        assert key in en_strings and zh_strings[key].strip()
