<#
.SYNOPSIS
  Install and launch the Windows desktop app from this checkout, without admin rights.
  Run Start-Freefall.cmd, or use -SetupOnly, -NoShortcuts or -Repair from a terminal.
#>
param([switch]$SetupOnly, [switch]$NoShortcuts, [switch]$Repair)

$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$Venv = Join-Path $Root '.venv'
$Python = Join-Path $Venv 'Scripts\python.exe'
$Pythonw = Join-Path $Venv 'Scripts\pythonw.exe'
$Stamp = Join-Path $Venv 'freefall-windows.sha256'
$Arguments = '-I -B -X utf8 -m freefall.windows_app'
$Probe = 'import sys, struct, tkinter, venv; assert (3, 11) <= sys.version_info[:2] <= (3, 14) and struct.calcsize(''P'') == 8'

function Find-FreefallPython {
    # The py launcher can default to 3.10 even when a newer interpreter is installed.
    $ErrorActionPreference = 'Continue' # Unavailable versions write to stderr on PowerShell 5.1.
    $Launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($Launcher) {
        foreach ($Version in '3.12', '3.13', '3.11', '3.14') {
            $Path = & $Launcher.Source "-$Version" -I -c "$Probe; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $Path) { return $Path }
        }
    }
    foreach ($Candidate in @(Get-Command python.exe -All -CommandType Application -ErrorAction SilentlyContinue)) {
        if ($Candidate.Source -like '*\Microsoft\WindowsApps\python.exe') { continue }
        & $Candidate.Source -I -c $Probe 2>$null
        if ($LASTEXITCODE -eq 0) { return $Candidate.Source }
    }
    throw 'Install 64-bit Python 3.11 to 3.14 with pip and Tcl/Tk, or use the self-contained Freefall Windows MSI.'
}

function Install-FreefallShortcut([string]$Folder) {
    if (-not $Folder) { return }
    $LinkPath = Join-Path $Folder 'Freefall.lnk'
    $Link = $Shell.CreateShortcut($LinkPath)
    if ((Test-Path -LiteralPath $LinkPath) -and $Link.TargetPath -ne $Pythonw) {
        Write-Warning "Keeping existing shortcut: $LinkPath"
        return
    }
    $Link.TargetPath = $Pythonw
    $Link.Arguments = $Arguments
    $Link.WorkingDirectory = $Root
    $Link.IconLocation = (Join-Path $Root 'src\freefall\freefall.ico') + ',0'
    $Link.Description = 'Freefall for Windows'
    $Link.Save()
}

Push-Location -LiteralPath $Root
try {
    if (-not (Test-Path -LiteralPath $Python)) {
        if (Test-Path -LiteralPath $Venv) {
            throw 'This .venv is incomplete or from another OS. Rename it and run Start-Freefall.cmd again.'
        }
        $Base = Find-FreefallPython
        Write-Host "Creating .venv with $Base"
        & $Base -I -m venv $Venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the local Python environment.' }
    }
    & $Python -I -c $Probe
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $Pythonw)) {
        throw 'The existing .venv needs 64-bit Python 3.11 to 3.14 with Tcl/Tk. Rename it and retry.'
    }
    $Fingerprint = & $Python -I -c "import hashlib, pathlib; print(hashlib.sha256(pathlib.Path('pyproject.toml').read_bytes()).hexdigest())"
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read pyproject.toml in the checkout.' }
    $Ready = (Test-Path -LiteralPath $Stamp) -and (Get-Content -LiteralPath $Stamp -Raw).Trim() -eq $Fingerprint
    $Check = "from pathlib import Path; from freefall.windows_app import ICON; import mss, httpx, sounddevice; assert ICON.is_file() and ICON.resolve().parent == Path('src/freefall').resolve()"
    if ($Ready -and -not $Repair) {
        & $Python -I -B -X utf8 -c $Check
        $Ready = $LASTEXITCODE -eq 0
    }
    if (-not $Ready -or $Repair) {
        Write-Host 'Installing Freefall in .venv (first run or changed dependencies)...'
        & $Python -I -m pip install --disable-pip-version-check --only-binary=:all: -e '.[voice]'
        if ($LASTEXITCODE -ne 0) { throw 'Setup failed. Check your connection to PyPI, then run Start-Freefall.cmd again.' }
        & $Python -I -m pip check
        if ($LASTEXITCODE -ne 0) { throw 'Some Python dependencies are missing or incompatible.' }
        & $Python -I -B -X utf8 -c $Check
        if ($LASTEXITCODE -ne 0) { throw 'The desktop app could not load from this checkout.' }
        Set-Content -LiteralPath $Stamp -Value $Fingerprint -Encoding Ascii
    }
    if (-not $NoShortcuts) {
        try {
            $Shell = New-Object -ComObject WScript.Shell
            Install-FreefallShortcut ([Environment]::GetFolderPath('DesktopDirectory'))
            Install-FreefallShortcut ([Environment]::GetFolderPath('Programs'))
        } catch {
            Write-Warning "Could not create shortcuts. Start-Freefall.cmd still works. $($_.Exception.Message)"
        }
    }
    Write-Host "Freefall is ready in $Root"
    if (-not $SetupOnly) {
        Start-Process -FilePath $Pythonw -WorkingDirectory $Root -ArgumentList $Arguments
    }
} finally {
    Pop-Location
}
