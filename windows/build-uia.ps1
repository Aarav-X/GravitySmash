# Build the optional, read-only UI Automation helper. No elevation or package restore.
$ErrorActionPreference = "Stop"
$framework = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319"
$out = Join-Path $PSScriptRoot "build"
New-Item -ItemType Directory -Force -Path $out | Out-Null
& "$framework\csc.exe" /nologo /target:exe /platform:x64 /reference:System.Web.Extensions.dll `
    "/reference:$framework\WPF\WindowsBase.dll" "/reference:$framework\WPF\UIAutomationClient.dll" `
    "/reference:$framework\WPF\UIAutomationTypes.dll" "/out:$out\Freefall.UIA.exe" "$PSScriptRoot\Freefall.UIA.cs"
if ($LASTEXITCODE -ne 0) { throw "Could not build Freefall.UIA.exe" }
