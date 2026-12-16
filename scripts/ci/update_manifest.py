"""Write and sign the update manifest installed apps update from.

    FREEFALL_UPDATE_KEY=<base64 Ed25519 private key> \\
        python3 scripts/ci/update_manifest.py <dist-dir> <tag> <owner/repo>

Writes <dist-dir>/freefall-update.json (schema 1, read by
src/freefall/update.py) naming each Windows setup program in <dist-dir> with
its size and SHA-256, and freefall-update.json.sig, its Ed25519 signature in
base64. The key is the 32 raw private bytes in base64 (a GitHub secret, never
in the tree). Before writing anything it checks that the key's public half is
in src/freefall/update_keys.json, so a release cannot carry a manifest that
the apps it ships cannot verify, and it reads the manifest back the way the
apps do.

Needs `cryptography` (the release job installs the version pyproject pins).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from freefall import update  # noqa: E402  (stdlib only at import time)

KEY_ENV = "FREEFALL_UPDATE_KEY"
# The release file each platform updates from: the setup program, which
# upgrades an install made by it or by the MSI alone.
ASSETS = {
    "windows-x64": "Freefall-windows-x64-setup.exe",
    "windows-arm64": "Freefall-windows-arm64-setup.exe",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def private_key(text: str):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    try:
        raw = base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) != 32:
        raise SystemExit(f"{KEY_ENV} is not a base64 Ed25519 private key (32 bytes)")
    return Ed25519PrivateKey.from_private_bytes(raw)


def build(dist: Path, tag: str, repo: str, now: datetime | None = None) -> bytes:
    m = update.TAG.fullmatch(tag)
    if not m:
        raise SystemExit(f"tag {tag!r} is not vMAJOR.MINOR.PATCH")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise SystemExit(f"{repo!r} is not owner/repo")
    assets = {}
    for platform, name in ASSETS.items():
        path = dist / name
        if path.is_file():
            assets[platform] = {"name": name, "sha256": sha256(path), "size": path.stat().st_size, "publisher": None}
    if not assets:
        raise SystemExit(f"no Windows setup program in {dist}: nothing to update to")
    published = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = {
        "schema": 1,
        "version": tag[1:],
        "tag": tag,
        "published": published,
        "notes_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "assets": assets,
    }
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()


def sign(dist: Path, tag: str, repo: str, key_text: str, keys_file: Path | None = None) -> list[str]:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    key = private_key(key_text)
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    if public not in update.load_keys(keys_file):
        raise SystemExit(
            f"the {KEY_ENV} key's public half ({base64.b64encode(public).decode()}) is not in "
            "src/freefall/update_keys.json, so installed apps could not verify this release"
        )
    manifest = build(dist, tag, repo)
    signature = base64.b64encode(key.sign(manifest))
    # Read back exactly as an installed app does.
    update.verify_signature(manifest, signature, [public])
    parsed = update.parse_manifest(manifest)
    (dist / update.MANIFEST_NAME).write_bytes(manifest)
    (dist / update.SIGNATURE_NAME).write_bytes(signature + b"\n")
    return sorted(parsed.assets)


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("\n".join(ln.strip() for ln in __doc__.strip().splitlines()[2:4]), file=sys.stderr)
        return 2
    key_text = os.environ.get(KEY_ENV, "")
    if not key_text.strip():
        print(f"{KEY_ENV} is not set", file=sys.stderr)
        return 2
    platforms = sign(Path(argv[1]), argv[2], argv[3], key_text)
    print(f"{update.MANIFEST_NAME}: {argv[2]} for {', '.join(platforms)}, signed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
