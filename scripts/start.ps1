<#
.SYNOPSIS
  Start the Minitel gateway: the Python gateway, then the modem bridge.
.PARAMETER Account
  The SIP account (a [section] of BinModem's sip.txt) the bridge answers on.
.PARAMETER Record
  Record every call to logs\calls\*.wav, for diagnosis with replay-call.exe.
.PARAMETER Config
  The gateway's configuration file.
.EXAMPLE
  .\scripts\start.ps1
  .\scripts\start.ps1 -Account freepbx505 -Record
#>
param(
    [string]$Account = 'freepbx504',
    [switch]$Record,
    [string]$Config
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $Config) { $Config = "$root\config\gateway.toml" }
$python = "$root\.venv\Scripts\python.exe"
$bridge = "$root\modem-bridge\target\release\minitel-modem.exe"
$run = "$root\run"
$logs = "$root\logs"
New-Item -ItemType Directory -Force $run, $logs | Out-Null

if (-not (Test-Path $python) -or -not (Test-Path $bridge)) {
    throw "Not installed yet: run scripts\install.ps1 first."
}

function Test-Running($name) {
    $pidFile = "$run\$name.pid"
    if (-not (Test-Path $pidFile)) { return $false }
    $p = Get-Process -Id (Get-Content $pidFile) -ErrorAction SilentlyContinue
    return [bool]$p
}
if ((Test-Running 'gateway') -or (Test-Running 'bridge')) {
    throw "Already running. Use scripts\stop.ps1 first."
}

# A BinModem window registered on the same account would take the calls.
$others = Get-Process -Name binmodem -ErrorAction SilentlyContinue
if ($others) {
    Write-Warning "BinModem itself is running (pid $($others.Id -join ', ')). If it is registered as the same SIP account, calls may go to it instead."
}

$env:PYTHONPATH = "$root\gateway"
$gw = Start-Process -PassThru -WindowStyle Hidden -FilePath $python `
    -ArgumentList '-m', 'minitel_gateway', '--config', "`"$Config`"" `
    -RedirectStandardOutput "$logs\gateway.out.log" -RedirectStandardError "$logs\gateway.err.log"
$gw.Id | Set-Content "$run\gateway.pid"
Start-Sleep -Seconds 2
if ($gw.HasExited) {
    Get-Content "$logs\gateway.err.log" -ErrorAction SilentlyContinue
    throw "The gateway did not start; see logs\gateway.err.log"
}

$bridgeArgs = @('--account', $Account)
if ($Record) { $bridgeArgs += @('--record', "`"$logs\calls`"") }
$br = Start-Process -PassThru -WindowStyle Hidden -FilePath $bridge -ArgumentList $bridgeArgs `
    -RedirectStandardOutput "$logs\bridge.log" -RedirectStandardError "$logs\bridge.err.log"
$br.Id | Set-Content "$run\bridge.pid"

# Wait for the SIP registration.
$deadline = (Get-Date).AddSeconds(10)
do {
    Start-Sleep -Milliseconds 500
    $text = Get-Content "$logs\bridge.log" -Raw -ErrorAction SilentlyContinue
} until (($text -match 'registered=true') -or $br.HasExited -or (Get-Date) -gt $deadline)

if ($br.HasExited) {
    Get-Content "$logs\bridge.log", "$logs\bridge.err.log" -ErrorAction SilentlyContinue
    & "$PSScriptRoot\stop.ps1"
    throw "The modem bridge did not start; see logs\bridge.log"
}
if ($text -match 'registered=true') {
    Write-Host "Running. Gateway pid $($gw.Id), modem bridge pid $($br.Id), registered as [$Account]."
} else {
    Write-Warning "Started, but no SIP registration yet; check logs\bridge.log."
}
Write-Host "Logs: $logs   Stop with scripts\stop.ps1"
