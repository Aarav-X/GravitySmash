<#
.SYNOPSIS
  Install the built Freefall MSI, check what a user sees, then remove it.

.DESCRIPTION
  For a throwaway Windows machine (the msi CI job), run as administrator. It
  installs the MSI silently and checks:
  - Apps and features lists Freefall (an uninstall entry named Freefall, with
    its version and the uninstall command);
  - the Start menu entry "Freefall" points at freefall.cmd in the install folder;
  - the installed files are there, and the client and the bundled Python are
    native to the MSI's architecture (x64 or arm64);
  - when this machine can run them: the installed brain imports, with the
    parts of pywin32 that mcp uses, and the installed client connects to the
    installed brain (fake backends: no input hooks, nothing captured);
  - removing it takes away the entry, the Start menu entry and the folder;
  - then the same for the setup .exe around it, when this machine can run it:
    a quiet install lists one visible Freefall in Apps and features (the
    bundle; the MSI inside it is hidden), puts Freefall in place, and a quiet
    uninstall removes all of it.
  Both msiexec logs are written next to the MSI.

.EXAMPLE
  pwsh clients/windows/packaging/check-msi.ps1 -Msi clients/windows/packaging/out/Freefall-0.2.0-x64.msi
#>
param(
  [Parameter(Mandatory = $true)] [string] $Msi,
  # Default: the version in the file name build-msi.ps1 gives it.
  [string] $Version = "",
  # Default: the architecture in that file name.
  [ValidateSet("", "x64", "arm64")] [string] $Arch = "",
  # The setup .exe built with it. Default: Freefall-Setup-<version>-<arch>.exe
  # next to the MSI, checked when it is there.
  [string] $Setup = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Msi = (Resolve-Path -LiteralPath $Msi).Path
$NameMatch = (Split-Path -Leaf $Msi) -match '^Freefall-(\d+\.\d+\.\d+)-(x64|arm64)\.msi$'
if (-not $Version) {
  if (-not $NameMatch) { throw "pass -Version: no version in the file name $Msi" }
  $Version = $Matches[1]
}
if (-not $Arch) {
  if (-not $NameMatch) { throw "pass -Arch: no architecture in the file name $Msi" }
  $Arch = $Matches[2]
}
$HostArch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
# An ARM64 Windows runs ARM64 and (emulated) x64 programs; an x64 one x64 only.
$CanRun = ($Arch -eq "x64") -or ($HostArch -eq "Arm64")
Write-Host "checking the $Arch MSI on a $HostArch machine"

# The machine field of a PE file's header: 0x8664 x64, 0xAA64 arm64.
function Get-PeMachine([string] $Path) {
  $fs = [IO.File]::OpenRead($Path)
  try {
    $br = New-Object IO.BinaryReader($fs)
    if ($fs.Length -lt 0x40 -or $br.ReadUInt16() -ne 0x5A4D) { return -1 }
    $fs.Position = 0x3C
    $pe = $br.ReadInt32()
    if ($pe -lt 0 -or $pe + 6 -gt $fs.Length) { return -1 }
    $fs.Position = $pe
    if ($br.ReadUInt32() -ne 0x00004550) { return -1 }
    return [int] $br.ReadUInt16()
  } finally {
    $fs.Dispose()
  }
}
$Logs = Split-Path -Parent $Msi
$InstallDir = Join-Path $env:ProgramFiles "Freefall"
$Shortcut = Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\Freefall.lnk"
$UninstallKeys = @(
  "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
  "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
)

function Get-AppsEntry {
  @(Get-ItemProperty -Path $UninstallKeys -ErrorAction SilentlyContinue |
    Where-Object { $_.PSObject.Properties["DisplayName"] -and $_.DisplayName -ceq "Freefall" })
}

function Invoke-Msiexec([string[]] $Arguments) {
  $p = Start-Process -FilePath "msiexec.exe" -ArgumentList $Arguments -Wait -PassThru
  # 3010: done, a restart is needed to finish; 1641: done, a restart was started.
  if ($p.ExitCode -notin @(0, 3010, 1641)) { throw "msiexec $($Arguments -join ' ') exited with $($p.ExitCode)" }
}

if (Get-AppsEntry) { throw "Freefall is already installed on this machine; this check needs a clean one" }

Write-Host "install"
Invoke-Msiexec @("/i", "`"$Msi`"", "/qn", "/norestart", "/l*v", "`"$(Join-Path $Logs 'install.log')`"")

$Entry = @(Get-AppsEntry)
if ($Entry.Count -ne 1) { throw "Apps and features: expected one Freefall entry, found $($Entry.Count)" }
$Entry = $Entry[0]
if ($Entry.DisplayVersion -ne $Version) { throw "Apps and features: version $($Entry.DisplayVersion), expected $Version" }
if ($Entry.Publisher -ne "Freefall") { throw "Apps and features: publisher '$($Entry.Publisher)'" }
if (-not ($Entry.UninstallString -match "MsiExec\.exe")) { throw "Apps and features: no uninstall command ($($Entry.UninstallString))" }
Write-Host "Apps and features: $($Entry.DisplayName) $($Entry.DisplayVersion)"

foreach ($f in @("freefall.cmd", "freefall-brain.cmd", "bin\freefall-brain.cmd", "bin\freefall-windows.exe", "brain\python\python.exe", "LICENSE.txt")) {
  if (-not (Test-Path -LiteralPath (Join-Path $InstallDir $f))) { throw "missing after install: $f" }
}
# Updates compare the release against this file (freefall.winupdate).
$Stamped = [IO.File]::ReadAllText((Join-Path $InstallDir "version.txt")).Trim()
if ($Stamped -ne $Version) { throw "version.txt says '$Stamped', expected $Version" }
Write-Host "version.txt: $Stamped"
$WantMachine = @{ "x64" = 0x8664; "arm64" = 0xAA64 }[$Arch]
foreach ($f in @("bin\freefall-windows.exe", "brain\python\python.exe", "brain\python\python313.dll", "brain\ant\ant.exe")) {
  $m = Get-PeMachine (Join-Path $InstallDir $f)
  if ($m -ne $WantMachine) { throw ("{0} is machine 0x{1:X4}, not {2}" -f $f, $m, $Arch) }
}
Write-Host "native ${Arch}: the client and the bundled Python"

# What a user types in a new CMD window finds both commands on PATH (public
# #1105: freefall-brain.cmd was only in the install folder, not on PATH). A new
# terminal reads PATH from the registry; this process still has the old one.
$OldPath = $env:Path
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
try {
  foreach ($Name in @("freefall-brain.cmd", "freefall-windows.exe")) {
    $Found = @(& where.exe $Name 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $Found) { throw "$Name is not on PATH after install" }
    Write-Host "on PATH: $Name -> $($Found[0])"
  }
  if ($CanRun) {
    # By name, through the bin\ launcher, to the brain: it answers --help.
    $Help = & cmd.exe /d /c "freefall-brain.cmd --help" | Out-String
    if ($LASTEXITCODE -ne 0 -or $Help -notmatch "usage") { throw "freefall-brain.cmd --help by name failed: $Help" }
    Write-Host "freefall-brain.cmd by name: starts the brain"
  }
} finally {
  $env:Path = $OldPath
}
# The launchers keep CRLF line ends (cmd can miss a goto label in LF-only files).
$Launcher = [IO.File]::ReadAllText((Join-Path $InstallDir "freefall.cmd"))
if ($Launcher -match "[^\r]`n") { throw "freefall.cmd was installed with LF-only line ends" }

if (-not (Test-Path -LiteralPath $Shortcut)) { throw "no Start menu entry at $Shortcut" }
$Link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
$Want = Join-Path $InstallDir "freefall.cmd"
if ($Link.TargetPath -ne $Want) { throw "the Start menu entry points at '$($Link.TargetPath)', expected '$Want'" }
Write-Host "Start menu: Freefall -> $($Link.TargetPath)"

$Python = Join-Path $InstallDir "brain\python\python.exe"
if ($CanRun) {
  & $Python -I -B -c "import freefall.cli, pywintypes, win32api, win32con, win32job, mcp.os.win32.utilities; print('installed brain imports')"
  if ($LASTEXITCODE -ne 0) { throw "the installed brain does not import" }
  # The Claude Console sign-in: the bundled ant.exe runs, and the brain finds
  # it (freefall.claude_signin.ant_path) next to its Python.
  & (Join-Path $InstallDir "brain\ant\ant.exe") --version
  if ($LASTEXITCODE -ne 0) { throw "the installed ant.exe does not run" }
  $Found = & $Python -I -B -c "from freefall import claude_signin; print(claude_signin.ant_path())"
  if ($LASTEXITCODE -ne 0 -or "$Found".Trim() -ne (Join-Path $InstallDir "brain\ant\ant.exe")) {
    throw "the installed brain does not find its ant.exe (found '$Found')"
  }

  # The installed client reaches the installed brain, as the Start menu
  # entry's connection check does: --fake (no input hooks, no capture) and no
  # task, so it only connects. A port of its own, so a brain already running
  # on 8765 cannot answer in its place.
  $Port = 8799
  $Client = Join-Path $InstallDir "bin\freefall-windows.exe"
  $Brain = Start-Process -FilePath $Python -ArgumentList @("-I", "-B", "-m", "freefall.cli", "serve", "--port", "$Port") `
    -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $Logs "brain.out.log") -RedirectStandardError (Join-Path $Logs "brain.err.log")
  try {
    $Connected = $false
    for ($i = 0; $i -lt 60 -and -not $Connected; $i++) {
      Start-Sleep -Seconds 1
      if ($Brain.HasExited) { throw "the installed brain exited with $($Brain.ExitCode): see brain.err.log next to the MSI" }
      & $Client --fake --brain "ws://127.0.0.1:$Port/v1/session" *> $null
      $Connected = ($LASTEXITCODE -eq 0)
    }
    if (-not $Connected) { throw "the installed client did not connect to the installed brain within a minute" }
    Write-Host "the installed client connects to the installed brain"
  } finally {
    if (-not $Brain.HasExited) { Stop-Process -Id $Brain.Id -Force }
  }
} else {
  Write-Warning "this $HostArch machine cannot run $Arch programs: the brain and client were not started (run this on an $Arch machine)"
}

Write-Host "uninstall"
Invoke-Msiexec @("/x", "`"$Msi`"", "/qn", "/norestart", "/l*v", "`"$(Join-Path $Logs 'uninstall.log')`"")
if (Get-AppsEntry) { throw "Apps and features still lists Freefall after uninstall" }
if (Test-Path -LiteralPath $Shortcut) { throw "the Start menu entry is still there after uninstall" }
if (Test-Path -LiteralPath $InstallDir) { throw "$InstallDir is still there after uninstall" }

$SetupAsked = [bool]$Setup
if (-not $Setup) { $Setup = Join-Path $Logs "Freefall-Setup-$Version-$Arch.exe" }
if (-not (Test-Path -LiteralPath $Setup)) {
  if ($SetupAsked) { throw "no setup .exe at $Setup" }
  Write-Host "no setup .exe at ${Setup}: only the MSI was checked"
} elseif (-not $CanRun) {
  Write-Warning "this $HostArch machine cannot run the $Arch setup .exe: it was not checked"
} else {
  $WantMachine = @{ "x64" = 0x8664; "arm64" = 0xAA64 }[$Arch]
  if ((Get-PeMachine $Setup) -ne $WantMachine) { throw "the setup .exe is not an $Arch program" }
  function Invoke-Setup([string[]] $Arguments) {
    $p = Start-Process -FilePath $Setup -ArgumentList $Arguments -Wait -PassThru
    if ($p.ExitCode -notin @(0, 3010, 1641)) { throw "setup $($Arguments -join ' ') exited with $($p.ExitCode)" }
  }
  # Apps and features shows entries without SystemComponent=1.
  function Get-VisibleEntry {
    @(Get-AppsEntry | Where-Object { -not ($_.PSObject.Properties["SystemComponent"] -and $_.SystemComponent -eq 1) })
  }
  Write-Host "setup .exe: install"
  Invoke-Setup @("/quiet", "/norestart", "/log", "`"$(Join-Path $Logs 'setup-install.log')`"")
  $Visible = @(Get-VisibleEntry)
  if ($Visible.Count -ne 1) { throw "setup .exe: expected one visible Freefall in Apps and features, found $($Visible.Count)" }
  if ($Visible[0].DisplayVersion -ne $Version) { throw "setup .exe: version $($Visible[0].DisplayVersion), expected $Version" }
  foreach ($f in @("freefall.cmd", "bin\freefall-windows.exe", "brain\python\python.exe")) {
    if (-not (Test-Path -LiteralPath (Join-Path $InstallDir $f))) { throw "setup .exe: missing after install: $f" }
  }
  if (-not (Test-Path -LiteralPath $Shortcut)) { throw "setup .exe: no Start menu entry" }
  Write-Host "setup .exe: Apps and features: $($Visible[0].DisplayName) $($Visible[0].DisplayVersion)"
  Write-Host "setup .exe: uninstall"
  Invoke-Setup @("/uninstall", "/quiet", "/norestart", "/log", "`"$(Join-Path $Logs 'setup-uninstall.log')`"")
  if (Get-AppsEntry) { throw "setup .exe: Apps and features still lists Freefall after uninstall" }
  if (Test-Path -LiteralPath $InstallDir) { throw "setup .exe: $InstallDir is still there after uninstall" }
  Write-Host "setup .exe: PASS"
}
Write-Host "install check: PASS"
