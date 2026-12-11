<#
.SYNOPSIS
  Stop the Minitel gateway and modem bridge started by start.ps1.
.DESCRIPTION
  Stops only the processes whose ids start.ps1 recorded in run\. The bridge
  goes first, so no new call is answered while the gateway stops; a call in
  progress is cut off.
#>
$root = Split-Path -Parent $PSScriptRoot
$run = "$root\run"
foreach ($name in 'bridge', 'gateway') {
    $pidFile = "$run\$name.pid"
    if (-not (Test-Path $pidFile)) { Write-Host "$name`: not running"; continue }
    $id = [int](Get-Content $pidFile)
    $p = Get-Process -Id $id -ErrorAction SilentlyContinue
    $expected = if ($name -eq 'bridge') { 'minitel-modem' } else { 'python' }
    if ($p -and $p.ProcessName -eq $expected) {
        Stop-Process -Id $id -Force
        Write-Host "$name`: stopped (pid $id)"
    } else {
        Write-Host "$name`: not running"
    }
    Remove-Item $pidFile -ErrorAction SilentlyContinue
}
