"""Cross-build the per-user Windows x64 installer with Python 3.12, uv and NSIS 3."""

import hashlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PureWindowsPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
URL = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-x86_64-pc-windows-msvc-install_only.tar.gz"
SHA256 = "b5bd28026facbca690b9bd546d98e638a1fa9351298de0896f0d31073c4e7a81"


def build(work, archive):
    if not archive.exists():
        subprocess.run(["curl", "-fLsS", URL, "-o", archive], check=True)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise ValueError("Windows runtime checksum mismatch")
    with tarfile.open(archive) as source:
        source.extractall(work, filter="data")
    stage = work / "python"
    for folder in ("include", "libs", "Scripts", "Lib/site-packages"):
        shutil.rmtree(stage / folder)
    for symbol in stage.rglob("*.pdb"):
        symbol.unlink()
    site = stage / "Lib/site-packages"
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--target",
            site,
            "--python-platform",
            "windows",
            "--python-version",
            "3.12",
            "--only-binary",
            ":all:",
            "-r",
            ROOT / "pyproject.toml",
            "--extra",
            "voice",
            "pywin32==312",
        ],
        check=True,
    )
    shutil.rmtree(site / "bin", ignore_errors=True)
    shutil.copytree(ROOT / "src/freefall", site / "freefall", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copyfile(HERE.parent / "desktop.py", site / "freefall_desktop.py")
    for doc in ("LICENSE", "START-WINDOWS.md"):
        shutil.copyfile(ROOT / doc, stage / doc)
    for required in (
        "pythonw.exe",
        "python.exe",
        "DLLs/_tkinter.pyd",
        "tcl/tk8.6/tk.tcl",
        "Lib/site-packages/_sounddevice_data/portaudio-binaries/libportaudio64bit.dll",
    ):
        if not (stage / required).is_file():
            raise ValueError(f"Missing {required}")
    manifest = work / "remove.nsh"
    with manifest.open("w", encoding="utf-8-sig") as out:
        for path in sorted(stage.rglob("*"), reverse=True):
            target = str(PureWindowsPath(path.relative_to(stage))).replace("$", "$$")
            print(f'{"RMDir" if path.is_dir() else "Delete"} "$INSTDIR\\{target}"', file=out)
    output = HERE / "out" / "Freefall-Setup-x64.exe"
    output.parent.mkdir(exist_ok=True)
    subprocess.run(
        ["makensis", "-V2", f"-DSTAGE={stage}", f"-DMANIFEST={manifest}", f"-DOUTPUT={output}", HERE / "desktop.nsi"],
        check=True,
    )
    print(output, hashlib.sha256(output.read_bytes()).hexdigest())


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        build(work, Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else work / "python.tar.gz")
