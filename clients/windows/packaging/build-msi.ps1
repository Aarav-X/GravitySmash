<#
.SYNOPSIS
  Build the Freefall MSI for Windows x64: the client and the bundled brain.

.DESCRIPTION
  1. cargo build --locked --release of freefall-windows.
  2. A standalone CPython (python-build-standalone "install_only" archive for
     x86_64-pc-windows-msvc), checked against the SHA-256 you pass.
  3. The brain installed into it from this checkout with its exactly pinned
     dependencies, wheels only (pip --only-binary=:all:).
  4. WiX Toolset 5 (pinned) builds out\Freefall-<version>-x64.msi.

  It builds a file. It does not sign, upload or publish anything.
  The pinned Windows runtime includes Tcl/Tk for the desktop app.

.EXAMPLE
  pwsh -File clients/windows/packaging/build-msi.ps1
#>
param(
  [string] $PythonUrl = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
  [ValidatePattern('^[0-9a-fA-F]{64}$')] [string] $PythonSha256 = "51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da",
  [ValidatePattern('^\d+\.\d+\.\d+$')] [string] $Version = "0.2.1",
  [string] $WixVersion = "5.0.2"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Here = $PSScriptRoot
$Root = (Resolve-Path -LiteralPath (Join-Path $Here "..\..\..")).Path
$Out = Join-Path $Here "out"
$Stage = Join-Path $Out "stage"

function Remove-FreefallBuildDirectory([string] $Path) {
  if (-not (Test-Path -LiteralPath $Path)) { return }
  $Resolved = (Resolve-Path -LiteralPath $Path).Path
  $Prefix = [IO.Path]::GetFullPath($Stage) + [IO.Path]::DirectorySeparatorChar
  if ($Resolved -ne $Stage -and -not $Resolved.StartsWith($Prefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to clean a folder outside the build stage: $Resolved"
  }
  $Item = Get-Item -LiteralPath $Resolved -Force
  while ($Item -and $Item.FullName -ne $Here) {
    if ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
      throw "Refusing to clean a linked build directory: $($Item.FullName)"
    }
    $Item = $Item.Parent
  }
  if (-not $Item) { throw "Invalid build directory: $Resolved" }
  Remove-Item -LiteralPath $Resolved -Recurse -Force
}

if ((Test-Path -LiteralPath $Out) -and ((Get-Item -LiteralPath $Out -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
  throw "Use a regular directory for build output: $Out"
}
Remove-FreefallBuildDirectory $Stage
New-Item -ItemType Directory -Force -Path (Join-Path $Stage "bin"), (Join-Path $Stage "brain") | Out-Null

Write-Host "1/4 client (release)"
# No build-machine paths in the binary: panic locations name the checkout
# and the cargo registry (which holds the user name); map both to neutral names.
$CargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $HOME ".cargo" }
$PreviousRustFlags = $env:RUSTFLAGS
$PreviousEncodedFlags = $env:CARGO_ENCODED_RUSTFLAGS
try {
  $env:RUSTFLAGS = "--remap-path-prefix=$Root=freefall --remap-path-prefix=$CargoHome=cargo"
  # Cargo splits RUSTFLAGS on spaces, including those in the checkout or user name.
  $env:CARGO_ENCODED_RUSTFLAGS = "--remap-path-prefix=$Root=freefall" + [char]31 + "--remap-path-prefix=$CargoHome=cargo"
  cargo build --locked --release --target-dir (Join-Path $Root "clients\target") --manifest-path (Join-Path $Root "clients\Cargo.toml") -p freefall-windows --bin freefall-windows
  if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }
} finally {
  $env:RUSTFLAGS = $PreviousRustFlags
  $env:CARGO_ENCODED_RUSTFLAGS = $PreviousEncodedFlags
}
Copy-Item -LiteralPath (Join-Path $Root "clients\target\release\freefall-windows.exe") -Destination (Join-Path $Stage "bin")

Write-Host "2/4 standalone Python, checked"
$Archive = Join-Path $Out "python.tar.gz"
if (-not (Test-Path -LiteralPath $Archive) -or (Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash -ne $PythonSha256) {
  Invoke-WebRequest -Uri $PythonUrl -OutFile $Archive -UseBasicParsing
}
$Actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Archive).Hash
if ($Actual -ne $PythonSha256.ToUpperInvariant()) { throw "Python archive SHA-256 is $Actual, expected $PythonSha256" }
tar -xzf $Archive -C (Join-Path $Stage "brain")
if ($LASTEXITCODE -ne 0) { throw "cannot extract the Python archive" }
$Python = Join-Path $Stage "brain\python\python.exe"
if (-not (Test-Path -LiteralPath $Python)) { throw "the archive has no python\python.exe (use an install_only build)" }

Write-Host "3/4 brain and its pinned dependencies (wheels only)"
$PyDir = Join-Path $Stage "brain\python"
& $Python -I -m pip install --disable-pip-version-check --no-compile --no-warn-script-location --only-binary=:all: "$Root[voice]"
if ($LASTEXITCODE -ne 0) { throw "pip install of the brain failed" }
# Strip this machine's paths, as the macOS DMG build does:
# - direct_url.json records the checkout this was installed from (file:///...);
# - console-script launchers in Scripts\ embed the build-time python.exe path
#   (the brain runs as `python.exe -m freefall.cli`, pip as `python -m pip`);
# - byte-code is compiled once here with the stage folder stripped (-s) and a
#   neutral prefix (-p), and unchecked-hash so it stays valid wherever it lands.
#   -B and -f, as the macOS DMG build does: -I ignores PYTHONDONTWRITEBYTECODE,
#   so the modules compileall and its workers import would be cached with full
#   paths first and then skipped as up to date.
Get-ChildItem -LiteralPath (Join-Path $PyDir "Lib\site-packages") -Recurse -Filter "direct_url.json" | Remove-Item -Force
$Scripts = Join-Path $PyDir "Scripts"
Remove-FreefallBuildDirectory $Scripts
Get-ChildItem -LiteralPath $PyDir -Recurse -Directory -Filter "__pycache__" | ForEach-Object {
  Remove-FreefallBuildDirectory $_.FullName
}
& $Python -I -B -m compileall -f -q -j 0 --invalidation-mode unchecked-hash -s $PyDir -p "brain\python" (Join-Path $PyDir "Lib")
if ($LASTEXITCODE -ne 0) { throw "compileall failed" }
if (-not (Test-Path -LiteralPath (Join-Path $PyDir "pythonw.exe"))) { throw "the runtime needs pythonw.exe" }
& $Python -I -B -c "import sys, tkinter, freefall.windows_app as app; assert app.ICON.is_file(); print('Freefall', sys.version, 'Tk', tkinter.TkVersion)"
if ($LASTEXITCODE -ne 0) { throw "the desktop app does not import; use a runtime with Tcl/Tk" }
Copy-Item -LiteralPath (Join-Path $Here "freefall-brain.cmd") -Destination $Stage
Copy-Item -LiteralPath (Join-Path $Here "freefall.cmd") -Destination (Join-Path $Stage "bin")
Copy-Item -LiteralPath (Join-Path $Root "LICENSE") -Destination (Join-Path $Stage "LICENSE.txt")

# Nothing in the package may name the checkout or the stage folder: fail the
# build if any file does. The cargo home (the build user's profile) is checked
# in the files we build ourselves: the client, the brain's own package, its
# dist-info and the launcher. Not in the prebuilt PyPI wheels: their Rust
# extensions (cryptography, pydantic-core, rpds-py) are built by their
# maintainers on GitHub-hosted runners and carry that runner's
# C:\Users\runneradmin\.cargo paths, the same string as this runner's cargo
# home but not this machine.
$Needles = @($Root, $Stage) | ForEach-Object { $_; $_.Replace('\', '/') } | Select-Object -Unique
$CargoNeedles = @($CargoHome) | ForEach-Object { $_; $_.Replace('\', '/') } | Select-Object -Unique
$SitePackages = Join-Path $PyDir "Lib\site-packages"
$Own = @(Get-ChildItem -LiteralPath (Join-Path $Stage "bin") -Recurse -File) +
  @(Get-ChildItem -LiteralPath $SitePackages -Directory | Where-Object { $_.Name -eq "freefall" -or $_.Name -like "freefall-*.dist-info" } |
    Get-ChildItem -Recurse -File) +
  @(Get-Item -LiteralPath (Join-Path $Stage "freefall-brain.cmd"))
if ($Own.Count -lt 3) { throw "the files to check for the cargo home were not found" }
$Hits = @(Get-ChildItem -LiteralPath $Stage -Recurse -File | Select-String -SimpleMatch -Pattern $Needles -List) +
  @($Own | Select-String -SimpleMatch -Pattern $CargoNeedles -List)
if ($Hits) {
  $Hits | ForEach-Object { Write-Host "build path in: $($_.Path)" }
  throw "build-machine paths left in the package (see above)"
}

Write-Host "4/4 MSI (WiX $WixVersion)"
# Keep each pin in its own directory so changing -WixVersion or building
# another release cannot silently reuse the previous wix.exe.
$Tools = Join-Path $Out ("tools\wix-" + [Uri]::EscapeDataString($WixVersion))
if (-not (Test-Path -LiteralPath (Join-Path $Tools "wix.exe"))) {
  dotnet tool install --tool-path $Tools wix --version $WixVersion
  if ($LASTEXITCODE -ne 0) { throw "cannot install WiX $WixVersion" }
}
$Msi = Join-Path $Out "Freefall-$Version-x64.msi"
& (Join-Path $Tools "wix.exe") build (Join-Path $Here "Freefall.wxs") -arch x64 -d "Version=$Version" -d "StageDir=$Stage" -o $Msi
if ($LASTEXITCODE -ne 0) { throw "wix build failed" }

$Hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $Msi).Hash
Write-Host "built $Msi"
Write-Host "sha256 $Hash"
Write-Host "Not signed and not published. Install for a test with: msiexec /i `"$Msi`""
