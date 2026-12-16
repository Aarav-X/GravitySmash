"""The Windows brain's hash lock: every wheel the MSI installs, pinned and hashed.

    python3 scripts/brain_lock.py lock                          regenerate scripts/brain-lock-windows.txt (needs uv)
    python  scripts/brain_lock.py check-lock   --target windows  the lock matches the pins (build-msi.ps1)
    python  scripts/brain_lock.py check-report --target windows --report FILE
                                                                pip installed exact pins only (build-msi.ps1)

The brain's dependencies are the exact pins in pyproject.toml, installed from
scripts/brain-lock-windows.txt with --require-hashes --no-deps from PyPI only;
the build fails if the lock and the pins differ.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOWS_LOCK = ROOT / "scripts" / "brain-lock-windows.txt"
WINDOWS_PY_MINOR = "3.13"
INDEX_URL = "https://pypi.org/simple"
# What the installed brain never runs (build-msi.ps1 leaves these out).
PRUNE_SITE = ["pip", "setuptools", "_distutils_hack", "distutils-precedence.pth"]


def log(msg: str) -> None:
    print(f"[brain-lock] {msg}", file=sys.stderr, flush=True)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


_OPS = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
}


def _for_platform(dep: str, platform: str, py_minor: str) -> bool:
    """Whether a dependency applies on sys.platform `platform` with Python
    `py_minor`. Understood: `sys_platform == / != '...'` and
    `python_version <op> 'X.Y'` clauses joined by `and`; any other marker stops
    the build rather than guess."""
    if ";" not in dep:
        return True
    ok = True
    for clause in re.split(r"\s+and\s+", dep.split(";", 1)[1].strip()):
        m = re.fullmatch(r"(sys_platform|python_version)\s*(==|!=|>=|<=|>|<)\s*['\"]([A-Za-z0-9.]+)['\"]", clause)
        if not m or (m.group(1) == "sys_platform" and m.group(2) not in ("==", "!=")):
            raise SystemExit(f"error: unsupported marker in dependency {dep!r}")
        key, op, value = m.groups()
        if key == "sys_platform":
            ok &= _OPS[op](platform, value)
        else:
            ok &= _OPS[op](tuple(map(int, py_minor.split("."))), tuple(map(int, value.split("."))))
    return ok


def pinned(
    pyproject: Path,
    build: bool = False,
    platform: str = "win32",
    extras: tuple[str, ...] = (),
    py_minor: str = WINDOWS_PY_MINOR,
) -> dict[str, str]:
    """Exact pins of the brain's runtime dependencies and `extras` (name ->
    version) that apply on sys.platform `platform` with Python `py_minor`, or
    with build=True of its build backend (build-system.requires)."""
    import tomllib

    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    if build:
        deps = data["build-system"]["requires"]
    else:
        optional = data["project"].get("optional-dependencies", {})
        deps = data["project"]["dependencies"] + [d for name in extras for d in optional[name]]
    out = {}
    for d in deps:
        if not _for_platform(d, platform, py_minor):
            continue
        spec = d.split(";")[0].strip()
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.+\-]+)", spec)
        if not m:
            raise SystemExit(f"error: dependency {spec!r} is not pinned to an exact version")
        out[_norm(m.group(1))] = m.group(2)
    return out


def parse_lock(text: str, name: str = WINDOWS_LOCK.name) -> dict[str, tuple[str, list[str]]]:
    """A pip hash lock (`name==version \\` then `--hash=sha256:...` lines):
    name -> (version, sha256 hashes)."""
    out: dict[str, tuple[str, list[str]]] = {}
    current = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip().rstrip("\\").strip()
        if not line:
            continue
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.+\-]+)", line)
        if m:
            current = _norm(m.group(1))
            out[current] = (m.group(2), [])
            continue
        h = re.fullmatch(r"--hash=sha256:([0-9a-f]{64})", line)
        if h and current:
            out[current][1].append(h.group(1))
            continue
        raise SystemExit(f"error: unexpected line in {name}: {raw!r}")
    return out


def check_lock(lock: dict[str, tuple[str, list[str]]], pins: dict[str, str], name: str = WINDOWS_LOCK.name) -> None:
    """The lock holds exactly the pins (same versions), each with a hash."""
    problems = [
        f"{n}: lock {lock[n][0] if n in lock else 'missing'}, pinned {v}"
        for n, v in pins.items()
        if lock.get(n, ("",))[0] != v
    ]
    problems += [f"{n}: in the lock but not pinned" for n in lock if n not in pins]
    problems += [f"{n}: no sha256 hash" for n, (_, hashes) in lock.items() if not hashes]
    if problems:
        raise SystemExit(
            f"error: {name} does not match pyproject.toml (run: python3 scripts/brain_lock.py lock): "
            + "; ".join(problems)
        )


# Each hash lock: file, uv's --python-platform, sys.platform for the markers,
# the extras it ships, and the Python minor version it installs into.
TARGETS = {
    "windows": (WINDOWS_LOCK, "x86_64-pc-windows-msvc", "win32", (), WINDOWS_PY_MINOR),
}


def target_pins(target: str, root: Path = ROOT) -> dict[str, str]:
    """Runtime and build-backend pins for one TARGETS entry."""
    _, _, platform, extras, minor = TARGETS[target]
    pyproject = root / "pyproject.toml"
    return pinned(pyproject, platform=platform, extras=extras, py_minor=minor) | pinned(
        pyproject, build=True, platform=platform, extras=extras, py_minor=minor
    )


def check_target_lock(target: str, root: Path = ROOT) -> dict[str, str]:
    """The target's lock file matches its pins; returns the pins."""
    lock_file = root / TARGETS[target][0].relative_to(ROOT)
    pins = target_pins(target, root)
    check_lock(parse_lock(lock_file.read_text(encoding="utf-8"), lock_file.name), pins, lock_file.name)
    return pins


def write_lock(root: Path = ROOT, target: str = "windows") -> None:
    """Regenerate a hash lock from pyproject.toml's exact pins with uv (hashes
    from PyPI only, no config files, no resolution of extra deps)."""
    lock_path, uv_platform, _, _, minor = TARGETS[target]
    lock_file = root / lock_path.relative_to(ROOT)
    pins = target_pins(target, root)
    work = root / "build" / "lock"
    work.mkdir(parents=True, exist_ok=True)
    req = work / f"in-{target}.txt"
    req.write_text("".join(f"{n}=={v}\n" for n, v in sorted(pins.items())), encoding="utf-8")
    env = dict(os.environ, UV_CONFIG_FILE=os.devnull, UV_NO_CONFIG="1")
    subprocess.run(
        [
            "uv",
            "pip",
            "compile",
            str(req),
            "--generate-hashes",
            "--no-deps",
            "--python-version",
            minor,
            "--python-platform",
            uv_platform,
            "--index-url",
            INDEX_URL,
            "--no-header",
            "--no-annotate",
            "--quiet",
            "-o",
            str(lock_file),
        ],
        check=True,
        env=env,
    )
    check_lock(parse_lock(lock_file.read_text(encoding="utf-8"), lock_file.name), pins, lock_file.name)
    log(f"wrote {lock_file.relative_to(root)} ({len(pins)} packages with hashes)")


def check_report(report: dict, pins: dict[str, str], project: str = "freefall") -> list[dict]:
    """Every distribution pip installed must be an exact pin (or the brain
    itself). Returns name, version and archive hash of each."""
    rows, bad = [], []
    for item in report.get("install", []):
        meta = item["metadata"]
        name, version = _norm(meta["name"]), meta["version"]
        if name == project:
            continue
        if pins.get(name) != version:
            bad.append(f"{name}=={version} (pinned: {pins.get(name, 'not pinned')})")
            continue
        hashes = ((item.get("download_info") or {}).get("archive_info") or {}).get("hashes", {})
        rows.append({"name": name, "version": version, "sha256": hashes.get("sha256", "")})
    if bad:
        raise SystemExit("error: pip resolved packages that are not exact pins in pyproject.toml: " + ", ".join(bad))
    return sorted(rows, key=lambda r: r["name"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lock")
    c = sub.add_parser("check-lock")
    c.add_argument("--target", choices=sorted(TARGETS), required=True)
    r = sub.add_parser("check-report")
    r.add_argument("--target", choices=sorted(TARGETS), required=True)
    r.add_argument("--report", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "lock":
        for target in TARGETS:
            write_lock(target=target)
    elif a.cmd == "check-lock":
        pins = check_target_lock(a.target)
        log(f"{TARGETS[a.target][0].name} matches pyproject.toml ({len(pins)} exact pins, each hashed)")
    else:
        rows = check_report(json.loads(a.report.resolve().read_text(encoding="utf-8")), target_pins(a.target))
        log(f"pip installed {len(rows)} packages, every one an exact pin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
