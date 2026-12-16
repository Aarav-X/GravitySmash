"""Compile flat String Catalogs for the Command Line Tools build, without Xcode.

The app uses native bundle lookup. Only the build step reads JSON. Reject
unsupported formats and variations instead of silently dropping translations.
"""

from __future__ import annotations

import json
import plistlib
import re
import sys
from pathlib import Path

RESOURCES = Path(__file__).resolve().parents[1] / "Resources"
LANGUAGES = ("en", "zh-Hans", "zh-Hant")
ARGUMENT = re.compile(r"%(?:([1-9][0-9]*)\$)?(@|lld|\.[0-9]+f)")


def arguments(text: str, *, where: str = "string") -> tuple[int, list[tuple[int, str]]]:
    """Compare by argument position, even if a translator reordered the words."""
    result = []
    numbered = None
    percents = 0
    for match in re.finditer(r"%%|%", text):
        if match[0] == "%%":
            percents += 1
            continue
        arg = ARGUMENT.match(text, match.start())
        if not arg:
            raise ValueError(f"{where}: unsupported format in {text!r}")
        if numbered is not None and numbered != bool(arg[1]):
            raise ValueError(f"{where}: mixed positional and sequential formats in {text!r}")
        numbered = bool(arg[1])
        result.append((int(arg[1]) if arg[1] else len(result) + 1, arg[2]))
    return percents, sorted(result)


def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key {key!r}")
        obj[key] = value
    return obj


def compile_catalog(path: Path) -> dict[str, dict[str, str]]:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if data["sourceLanguage"] != "en" or not data["strings"]:
        raise ValueError(f"{path.name} needs English source strings")
    tables: dict[str, dict[str, str]] = {language: {} for language in LANGUAGES}
    for key, entry in data["strings"].items():
        translations = entry.get("localizations", {})
        if entry.get("extractionState") == "stale":
            raise ValueError(f"{path.name}: stale key {key!r}")
        for language, table in tables.items():
            # Most English keys are their own default value.
            if language == "en" and language not in translations and path.stem == "Localizable":
                table[key] = key
                continue
            item = translations.get(language, {})
            unit = item.get("stringUnit", {})
            value = unit.get("value", "")
            where = f"{path.name} {language} {key!r}"
            if set(item) != {"stringUnit"} or unit.get("state") != "translated" or not value.strip():
                raise ValueError(f"{where}: expected a translated string unit")
            if language != "en" and arguments(value, where=where) != arguments(
                tables["en"][key], where=f"{path.name} en {key!r}"
            ):
                raise ValueError(f"{where}: format arguments differ from English")
            table[key] = value
    return tables


def build(destination: Path) -> None:
    for name in ("Localizable", "InfoPlist"):
        tables = compile_catalog(RESOURCES / f"{name}.xcstrings")
        if name == "InfoPlist":
            info = plistlib.loads((RESOURCES / "Freefall-Info.plist").read_bytes())
            if tables["en"] != {k: v for k, v in info.items() if k.endswith("UsageDescription")}:
                raise ValueError("InfoPlist.xcstrings must match all Freefall permission descriptions")
        for language, table in tables.items():
            directory = destination / f"{language}.lproj"
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{name}.strings").write_bytes(plistlib.dumps(table, fmt=plistlib.FMT_BINARY))


if __name__ == "__main__":
    build(Path(sys.argv[1]))
