<#
.SYNOPSIS
  One-time setup: the Python environment for the gateway and the modem bridge build.
.DESCRIPTION
  Needs Python 3.11+ and Rust (cargo) on PATH, and BinModem checked out in .\BinModem.
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

if (-not (Test-Path "$root\BinModem\crates\modem\Cargo.toml")) {
    throw "BinModem is not in $root\BinModem. Clone https://github.com/CasualArclamp/BinModem there first."
}

if (-not (Test-Path "$root\.venv\Scripts\python.exe")) {
    Write-Host "Creating the Python environment (.venv)..."
    python -m venv "$root\.venv"
}
& "$root\.venv\Scripts\python.exe" -m pip install --quiet --upgrade -r "$root\gateway\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Write-Host "Building the modem bridge (release)..."
Push-Location "$root\modem-bridge"
try {
    cargo build --release
    if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }
} finally { Pop-Location }

$env:PYTHONPATH = "$root\gateway"
& "$root\.venv\Scripts\python.exe" -m minitel_gateway --config "$root\config\gateway.toml" --check | Out-Null
if ($LASTEXITCODE -ne 0) { throw "config\gateway.toml has an error" }
Write-Host "Installed. Start with scripts\start.ps1 (or start.bat)."
