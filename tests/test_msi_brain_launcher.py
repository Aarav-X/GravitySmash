"""Exercise the staged PATH entry without compiling, installing or starting a brain."""

import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows MSI launcher")
def test_brain_command_uses_the_installed_path_and_forwards_arguments(tmp_path):
    packaging = Path(__file__).resolve().parents[1] / "clients/windows/packaging"
    wix = ET.parse(packaging / "Freefall.wxs")
    entry = wix.find(".//{*}Environment[@Name='PATH']")
    assert entry is not None and entry.get("Value") == "[INSTALLFOLDER]bin"

    script = tmp_path / "Fake checkout/clients/windows/packaging/build-msi.ps1"
    script.parent.mkdir(parents=True)
    shutil.copyfile(packaging / script.name, script)
    command = r"""
    $ErrorActionPreference = 'Stop'
    function cargo { throw 'stopped before build' }
    function Invoke-WebRequest { throw 'unexpected download' }
    try {
        & $env:BUILD_SCRIPT -PythonUrl offline -PythonSha256 ('0' * 64)
    } catch {
        if ($_.Exception.Message -ne 'stopped before build') { throw }
        exit 0
    }
    exit 1
    """
    subprocess.run(
        [shutil.which("pwsh") or "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        cwd=tmp_path,
        env={**os.environ, "BUILD_SCRIPT": str(script)},
        check=True,
        timeout=30,
    )

    stage = script.parent / "out/stage"
    # Stand in for the root launcher. Only bin is on the caller's PATH.
    (stage / "freefall-brain.cmd").write_text("@echo %*\n@exit /b 23\n", encoding="ascii")
    result = subprocess.run(
        [os.environ["COMSPEC"], "/d", "/c", "freefall-brain", "--port", "9000", "--runs-dir", "my logs"],
        cwd=tmp_path,
        env={**os.environ, "PATH": str(stage / "bin"), "PATHEXT": ".CMD"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 23, result.stderr
    assert result.stdout.strip() == '--port 9000 --runs-dir "my logs"'
