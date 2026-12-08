# Запуск пульта наладки на Windows.
#
#   .\scripts\start_pult_windows.ps1
#   .\scripts\start_pult_windows.ps1 -Port 8081 -Bind 0.0.0.0
#   .\scripts\start_pult_windows.ps1 -Moon http://192.168.1.50:7125
#
# Пульт поднимается на этой машине, а klippy/Moonraker — на Linux-стенде.
# Адрес Moonraker берётся так: параметр -Moon → .env.windows → 127.0.0.1:7125.

[CmdletBinding()]
param(
    [string]$Moon = "",
    [int]$Port = 8081,
    [string]$Bind = "127.0.0.1",
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "ОШИБКА: нет .venv — сначала запусти .\scripts\setup_windows.ps1" -ForegroundColor Red
    exit 1
}

$envFile = Join-Path $Root ".env.windows"
if ($Moon -eq "" -and (Test-Path $envFile)) {
    $line = Get-Content $envFile | Where-Object { $_ -match "^JOG_MOON_URL=" } | Select-Object -First 1
    if ($line) { $Moon = $line.Substring("JOG_MOON_URL=".Length).Trim() }
}
if ($Moon -ne "") {
    $env:JOG_MOON_URL = $Moon
} else {
    $env:JOG_MOON_URL = "http://127.0.0.1:7125"
}

Write-Host "Moonraker: $env:JOG_MOON_URL"
try {
    $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 4 "$($env:JOG_MOON_URL.TrimEnd('/'))/printer/info"
    Write-Host "  klipper: $((($r.Content | ConvertFrom-Json).result.state))" -ForegroundColor Green
} catch {
    Write-Host "  klipper не отвечает — пульт запустится, но данные будут пустыми" -ForegroundColor Yellow
}

$url = "http://$(if ($Bind -eq '0.0.0.0') { '127.0.0.1' } else { $Bind }):$Port"
Write-Host "Пульт: $url" -ForegroundColor Green
if (-not $NoBrowser) {
    Start-Process $url
}

& $venvPy -m uvicorn jog.app:app --host $Bind --port $Port
