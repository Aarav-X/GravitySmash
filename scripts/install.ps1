# From a fresh clone to a working Freefall CLI on Windows (terminal-first support).
#
#   scripts\install.ps1            Python brain in .venv
#   scripts\install.ps1 -Voice     also install the live microphone extra
#   scripts\install.ps1 -Dev       also install test dependencies (pytest)
#
# Needs Windows 10/11 and Python 3.11+ (or uv, which fetches Python for you).
# Installs pinned dependencies only, into .venv inside this folder. Nothing is
# installed system-wide and no key is asked for here.
param(
    [switch]$Voice,
    [switch]$Dev
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

function Fail([string]$Message) {
    Write-Host ""
    Write-Host "error: $Message" -ForegroundColor Red
    exit 1
}

$Venv = Join-Path $Root ".venv"
$VenvPython = Join-Path $Venv "Scripts\python.exe"

function Test-PythonOk([string]$Exe) {
    if (-not (Test-Path $Exe)) { return $false }
    & $Exe -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
    return ($LASTEXITCODE -eq 0)
}

$extras = @()
if ($Dev) { $extras += "dev" }
if ($Voice) { $extras += "voice" }
$spec = "."
if ($extras.Count -gt 0) { $spec = ".[" + ($extras -join ",") + "]" }

Write-Host ""
Write-Host "==> Python brain (.venv)"

if (-not (Test-PythonOk $VenvPython)) {
    if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv }
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) {
        & uv venv --quiet --python ">=3.11" $Venv
        if ($LASTEXITCODE -ne 0) { Fail "uv could not create a Python 3.11+ environment." }
    } else {
        $created = $false
        if (Get-Command py -ErrorAction SilentlyContinue) {
            & py -3 -m venv $Venv 2>$null
            if ($LASTEXITCODE -eq 0 -and (Test-PythonOk $VenvPython)) { $created = $true }
        }
        if (-not $created) {
            if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv }
            if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
                Fail "Python 3.11+ is missing. Install uv (https://docs.astral.sh/uv/) or Python from python.org."
            }
            & python -m venv $Venv
            if ($LASTEXITCODE -ne 0) { Fail "could not create .venv." }
        }
        if (-not (Test-PythonOk $VenvPython)) {
            Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue
            Fail "Python 3.11 or newer is needed. Install uv (https://docs.astral.sh/uv/) or Python 3.11+."
        }
    }
}
Write-Host "    $(& $VenvPython --version) at $Venv"

$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) {
    & uv pip install --quiet --python $VenvPython -e $spec
} else {
    & $VenvPython -m pip install --quiet --disable-pip-version-check -e $spec
}
if ($LASTEXITCODE -ne 0) { Fail "the brain did not install; see the pip output above." }
& $VenvPython -m freefall.cli --version | Out-Null
if ($LASTEXITCODE -ne 0) { Fail "the brain did not import; see the output above." }
$extraNote = "none"
if ($extras.Count -gt 0) { $extraNote = $extras -join ", " }
Write-Host "    brain installed (pinned dependencies, extras: $extraNote)"

Write-Host ""
Write-Host "==> Ready"
Write-Host "    $Venv\Scripts\freefall.exe doctor"
Write-Host "    $Venv\Scripts\freefall.exe run --provider fake:demo --decider local --text `"show me a dry run`""
Write-Host "    (or activate first: .venv\Scripts\Activate.ps1, then: freefall doctor)"
