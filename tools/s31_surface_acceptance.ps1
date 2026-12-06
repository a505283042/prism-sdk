[CmdletBinding()]
param(
    [string]$Port = "COM3",
    [string]$Console = "",
    [string]$RunId = (Get-Date -Format "yyyyMMdd-HHmmss"),
    [string]$Package = ""
)

$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($Console)) {
    $Console = $Port
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot
$RunDir = Join-Path $RepoRoot ("artifacts\s31-surface-acceptance\" + $RunId)

Write-Host "=== S31 Surface lifecycle acceptance ==="
Write-Host "SDK: $RepoRoot"
Write-Host "Port: $Port"
Write-Host "Console: $Console"
Write-Host "Evidence: $RunDir"

if ([string]::IsNullOrWhiteSpace($Package)) {
    & py -3.13 tools/s31_surface_acceptance.py prepare --out $RunDir
} else {
    & py -3.13 tools/s31_surface_acceptance.py prepare --out $RunDir --package $Package
}
if ($LASTEXITCODE -ne 0) {
    throw "Prepare/build failed. Inspect $RunDir\build.log"
}

& py -3.13 tools/s31_surface_acceptance.py deploy --run-dir $RunDir --port $Port --console $Console
$DeployExit = $LASTEXITCODE

& py -3.13 tools/s31_surface_acceptance.py report --run-dir $RunDir
if ($LASTEXITCODE -ne 0) {
    throw "Report generation failed."
}

Write-Host ""
Write-Host "Evidence report: $RunDir\ACCEPTANCE-REPORT.md"
Write-Host "Machine record:  $RunDir\acceptance.json"
Write-Host "Memory review remains PENDING until the before/after heap snapshots are reviewed."
if ($DeployExit -ne 0) {
    exit $DeployExit
}
