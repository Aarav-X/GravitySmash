"""Offline link checker for local documentation under docs/ (#1132)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SITE_PREFIX = "https://walidboulanouar.github.io/freefall"


class _AttrParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for key, value in attrs:
            if key in {"href", "src"} and value:
                self.refs.append(value)


def _resolve_local(source: Path, raw_url: str) -> bool:
    """Return True if raw_url resolves to an existing file or directory index under docs/."""
    url = raw_url.strip()
    if not url or url.startswith(("#", "mailto:", "tel:", "data:", "javascript:")):
        return True

    if url.startswith(SITE_PREFIX):
        rel = url[len(SITE_PREFIX) :]
        base_dir = DOCS
    elif "://" in url or url.startswith("//"):
        return True
    else:
        parsed = urlparse(url)
        rel = parsed.path
        if rel.startswith("/freefall/"):
            rel = rel[len("/freefall") :]
        base_dir = DOCS if rel.startswith("/") else source.parent

    rel = rel.split("#", 1)[0].split("?", 1)[0]
    if not rel or rel == "/":
        return (DOCS / "index.html").is_file()

    target = (base_dir / rel.lstrip("/")) if rel.startswith("/") else (base_dir / rel)
    target = target.resolve()
    try:
        target.relative_to(DOCS.resolve())
    except ValueError:
        return False

    if target.is_file():
        return True
    if target.is_dir() and (target / "index.html").is_file():
        return True
    return False


def test_local_docs_links_resolve():
    broken: list[tuple[str, str]] = []

    for html_file in sorted(DOCS.rglob("*.html")):
        parser = _AttrParser()
        parser.feed(html_file.read_text(encoding="utf-8"))
        for ref in parser.refs:
            if not _resolve_local(html_file, ref):
                broken.append((str(html_file.relative_to(ROOT)), ref))

    sitemap = DOCS / "sitemap.xml"
    if sitemap.is_file():
        tree = ET.fromstring(sitemap.read_text(encoding="utf-8"))
        for loc in tree.iter():
            if loc.tag.endswith("loc") and loc.text:
                if not _resolve_local(sitemap, loc.text):
                    broken.append((str(sitemap.relative_to(ROOT)), loc.text))

    llms = DOCS / "llms.txt"
    if llms.is_file():
        for match in re.findall(r"https://walidboulanouar\.github\.io/freefall[^\s)>\"']*", llms.read_text(encoding="utf-8")):
            if not _resolve_local(llms, match):
                broken.append((str(llms.relative_to(ROOT)), match))

    assert not broken, f"Broken local documentation links: {broken}"
