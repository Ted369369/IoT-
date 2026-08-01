<#
.SYNOPSIS
    One-command development environment for Aether on Windows.

.DESCRIPTION
    Creates a virtualenv if needed, installs dependencies, seeds starter rules
    and demo history, then starts the API and the direct-mode simulator in two
    windows. No MQTT broker required.

.EXAMPLE
    .\scripts\dev.ps1
    .\scripts\dev.ps1 -NoSimulator -Port 9000
#>

[CmdletBinding()]
param(
    [int]$Port = 8000,
    [switch]$NoSimulator,
    [switch]$Reinstall
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if ($Reinstall -and (Test-Path (Join-Path $root '.venv'))) {
    Write-Host 'Removing existing virtualenv...' -ForegroundColor Yellow
    Remove-Item -Recurse -Force (Join-Path $root '.venv')
}

if (-not (Test-Path $python)) {
    Write-Host 'Creating virtualenv...' -ForegroundColor Cyan
    python -m venv (Join-Path $root '.venv')
    & $python -m pip install --upgrade pip --quiet
    & $python -m pip install -r (Join-Path $root 'requirements-dev.txt')
}

$env:PYTHONPATH = Join-Path $root 'backend'

Write-Host 'Seeding rules and demo history...' -ForegroundColor Cyan
& $python -m aether.cli seed --history-minutes 60

Write-Host "Starting API on http://127.0.0.1:$Port/ ..." -ForegroundColor Cyan
Start-Process -FilePath $python `
    -ArgumentList @('-m', 'aether.cli', 'serve', '--port', $Port) `
    -WorkingDirectory $root

if (-not $NoSimulator) {
    Start-Sleep -Seconds 2
    Write-Host 'Starting the simulator (HTTP mode, no broker)...' -ForegroundColor Cyan
    Start-Process -FilePath $python `
        -ArgumentList @(
            '-m', 'aether.cli', 'simulate', '--http',
            '--api-url', "http://127.0.0.1:$Port", '--interval', '2'
        ) `
        -WorkingDirectory $root
}

Write-Host ''
Write-Host "Dashboard : http://127.0.0.1:$Port/" -ForegroundColor Green
Write-Host "API docs  : http://127.0.0.1:$Port/docs" -ForegroundColor Green
Write-Host 'Close the spawned windows to stop.' -ForegroundColor DarkGray
