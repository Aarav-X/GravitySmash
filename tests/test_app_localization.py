"""Offline checks for the Mac app's Command Line Tools resource build."""

import json
import plistlib
import re
from pathlib import Path

import pytest

from app.scripts import localize

# Match the literal forms used by the app, including SwiftUI's implicit lookups.
# Swift decides the argument types. Check the surrounding words and positions
# here, and check the actual format types in compile_catalog.
LOOKUP = re.compile(
    r"\b(?:(?:String\s*\(\s*localized:|accessibilityAction\s*\(\s*named:|prompt:)"
    r"|(?:NSLocalizedString|LocalizedStringKey|Text|Button|Label|TextField|SecureField|Toggle|Picker|"
    r"FormHeader|LabeledContent|GroupBox|Menu|Section|Link|confirmationDialog|help|"
    r'accessibilityLabel|accessibilityHint|accessibilityValue)\s*\()\s*"'
)


def swift_key(source: str, start: int) -> str:
    """Read a normal Swift string, collapsing each interpolation to one marker."""
    text = []
    depth = 0
    i = start
    while i < len(source):
        ch = source[i]
        if depth:
            if ch == '"':
                # Nested format strings and separators inside an expression.
                literal = re.match(r'"(?:[^"\\]|\\.)*"', source[i:])
                assert literal, "Unterminated string in interpolation"
                i += literal.end()
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
        elif source.startswith(r"\(", i):
            text.append("%@")
            depth = 1
            i += 2
            continue
        elif source.startswith("\\u{", i):
            end = source.index("}", i + 3)
            text.append(chr(int(source[i + 3 : end], 16)))
            i = end + 1
            continue
        elif ch == "\\":
            text.append(json.loads('"' + source[i : i + 2] + '"'))
            i += 2
            continue
        elif ch == '"':
            return "".join(text)
        else:
            text.append(ch)
        i += 1
    raise AssertionError("Unterminated localized Swift string")


def test_all_app_lookups_have_catalog_entries() -> None:
    root = localize.RESOURCES.parent / "Sources"
    english = localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings")["en"]
    keys = {key.replace("%lld", "%@") for key in english}
    missing = []
    for path in sorted(root.rglob("*.swift")):
        if "FixtureApp" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        for match in LOOKUP.finditer(source):
            if source[source.rfind("\n", 0, match.start()) + 1 : match.start()].lstrip().startswith("//"):
                continue
            key = swift_key(source, match.end())
            # Empty controls, bare values, symbols and branding have no translated text.
            if key in {"", "%@", "+", "!", "F", "Freefall", "FixtureApp"}:
                continue
            if key not in keys:
                line = source.count("\n", 0, match.start()) + 1
                missing.append(f"{path.relative_to(root)}:{line} {key!r}")
    assert not missing, "Missing Localizable.xcstrings keys:\n" + "\n".join(missing)


def test_dynamic_settings_and_step_labels_are_translated() -> None:
    english = localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings")["en"]
    # These values are looked up by rawValue at runtime.
    assert {"General", "Voice", "Models", "Safety", "Shortcuts", "Privacy", "About"} <= english.keys()
    assert {"done", "active", "waiting", "todo", "failed"} <= english.keys()


def test_capture_start_messages_fit_the_overlay() -> None:
    # ClientSession looks these up at runtime. BuddyModel.showError clips after 40 characters.
    messages = (
        "Check Screen Recording permission",
        "Choose an app to share",
        "Show the shared app's window",
        "Screen capture failed. Try reconnecting.",
    )
    for table in localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings").values():
        for message in messages:
            assert len(table[message]) <= 40


def test_client_overlay_errors_use_localized_text() -> None:
    source = (localize.RESOURCES.parent / "Sources/FreefallClient/ClientSession.swift").read_text(encoding="utf-8")
    # A raw literal bypasses the lookup coverage test above.
    assert not re.findall(r'\.showError\(\s*"([^"]+)"', source)
    assert re.search(r"\.showError\(\s*NSLocalizedString\(\s*why\.overlayText\s*,", source)
    messages = (
        "Another program answered as the brain",
        "Allow Accessibility to share the screen",
    )
    for table in localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings").values():
        for message in messages:
            assert len(table[message]) <= 40


def test_screen_sharing_holds_use_distinct_localized_notices() -> None:
    # Hold.overlayText supplies the English keys at runtime, outside the literal lookup scan.
    root = localize.RESOURCES.parent / "Sources/FreefallClient"
    source = (root / "SecureFieldMask.swift").read_text(encoding="utf-8")
    hold, overlay = source.split("enum Hold:", 1)[1].split("var overlayText:", 1)
    cases = set(re.findall(r"\bcase\s+(\w+)\s*=", hold))
    keys = dict(re.findall(r'case\s+\.(\w+):\s*return\s+"([^"]+)"', overlay.split("}", 1)[0]))
    assert keys.keys() == cases
    assert keys["noAccess"] == "Allow Accessibility to share the screen"
    messages = list(keys.values())
    for language, table in localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings").items():
        notices = [table[key] for key in messages]
        assert len(set(notices)) == len(messages)
        if language == "en":
            assert notices == messages
        else:
            assert all(len(notice) <= 40 for notice in notices)


def test_capture_permission_notice_matches_the_system_setting() -> None:
    # The event keeps its English identifier. Only the answer card translates it.
    source = (localize.RESOURCES.parent / "Sources/FreefallClient/Capture.swift").read_text(encoding="utf-8")
    match = re.search(r'\bneedsAccessibility\s*=\s*"([^"]+)"', source)
    assert match
    for table in localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings").values():
        assert table["Accessibility"] in table[match[1]]


def test_onboarding_keeps_progress_counts_and_voiceover_states() -> None:
    tables = localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings")
    assert tables["en"]["manualSetup.open"] == "Open"
    assert tables["en"]["manualSetup.closed"] == "Closed"
    for language, table in tables.items():
        assert table["manualSetup.open"] != table["manualSetup.closed"]
        if language != "en":
            assert table["manualSetup.open"] != table["Open"]
        assert table["Step %lld of %lld: %@, what is sent"]
        assert table["%lld percent"]
        assert table["Downloading %@"]


def test_companion_summaries_fit_without_clipping() -> None:
    path = localize.RESOURCES.parent / "Sources/FreefallCore/CompanionNotice.swift"
    source = path.read_text(encoding="utf-8")
    summaries = re.findall(r'\bshort(?: =|:) String\(localized: "([^"]+)"\)', source)
    assert {"Back online", "Another agent is acting", "Cannot create the acting lock"} <= set(summaries)
    for table in localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings").values():
        for key in summaries:
            assert len(table[key]) <= 40, key


def test_port_is_a_string_in_every_language() -> None:
    key = "Port %@ is taken by another program. Quit it, or change the brain URL in Settings."
    for table in localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings").values():
        assert localize.arguments(table[key]) == (0, [(1, "@")])
        assert localize.arguments(table["port %@"]) == (0, [(1, "@")])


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
    assert tables["en"]["notes.app"] == "App"
    for language in ("zh-Hans", "zh-Hant"):
        assert tables[language]["confirmation.now"] != tables[language]["Now"]
        assert tables[language]["voice.selection"] != tables[language]["Voice"]
        assert tables[language]["notes.app"] != tables[language]["App"]


def test_chinese_private_indicators_keep_the_same_mode_label() -> None:
    tables = localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings")
    for language, label in (("zh-Hans", "隐私模式"), ("zh-Hant", "隱私模式")):
        for key, value in tables[language].items():
            if key.startswith(("Private:", "Private mode:")):
                assert value.startswith(label + "："), (language, key, value)


def test_countdown_is_a_confirmation_deadline() -> None:
    # BuddyModel declines on timeout. Do not imply that waiting approves an action.
    tables = localize.compile_catalog(localize.RESOURCES / "Localizable.xcstrings")
    prompt = "Freefall requests confirmation for %@. Seconds left: %lld."
    assert tables["zh-Hans"]["%lld s left"] == "剩余 %lld 秒"
    assert tables["zh-Hant"]["%lld s left"] == "剩餘 %lld 秒"
    assert "%2$lld 秒内确认" in tables["zh-Hans"][prompt]
    assert "%2$lld 秒內確認" in tables["zh-Hant"][prompt]
