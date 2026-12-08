# Подготовка окружения пульта на Windows (PowerShell 5.1+ / PowerShell 7).
#
#   .\scripts\setup_windows.ps1                          # только окружение
#   .\scripts\setup_windows.ps1 -Moon http://192.168.1.50:7125
#   .\scripts\setup_windows.ps1 -Moon http://192.168.1.50:7125 -Start
#
# ВАЖНО: klippy и Moonraker работают только на Linux-стенде (там плата).
# На Windows поднимается ТОЛЬКО пульт наладки (8081), который ходит к
# Moonraker по сети — адрес задаётся в -Moon (или переменной JOG_MOON_URL).
#
# Скрипт: проверяет Python, создаёт .venv, ставит requirements.txt,
# сохраняет адрес Moonraker в .env.windows и по -Start запускает пульт.

[CmdletBinding()]
param(
    [string]$Moon = "",
    [switch]$Start,
    [int]$Port = 8081,
    [string]$Bind = "127.0.0.1"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

function Ok([string]$m)   { Write-Host "  ok  $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "  !   $m" -ForegroundColor Yellow }
function Die([string]$m)  { Write-Host "ОШИБКА: $m" -ForegroundColor Red; exit 1 }

Write-Host "=== 1. Python ==="
$py = $null
foreach ($cand in @("py -3.12", "py -3.11", "py -3.10", "python")) {
    $parts = $cand.Split(" ")
    $exe = $parts[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $pyArgs = @()
    if ($parts.Length -gt 1) { $pyArgs = $parts[1..($parts.Length - 1)] }
    try {
        $ver = & $exe @pyArgs -c "import sys; print('%d.%d.%d' % sys.version_info[:3]); raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { $py = $cand; $pyver = $ver; break }
    } catch { }
}
if (-not $py) {
    Die "нужен Python 3.10+ (лучше 3.12). Поставь с https://python.org — при установке отметь 'Add python.exe to PATH'"
}
Ok "Python $pyver ($py)"

Write-Host "=== 2. Окружение .venv ==="
$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (Test-Path $venvPy) {
    & $venvPy -c "import sys" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Warn ".venv создан на другой машине/пути — пересоздаю"
        Remove-Item -Recurse -Force (Join-Path $Root ".venv")
    }
}
if (-not (Test-Path $venvPy)) {
    $parts = $py.Split(" ")
    $exe = $parts[0]; $pyArgs = @()
    if ($parts.Length -gt 1) { $pyArgs = $parts[1..($parts.Length - 1)] }
    & $exe @pyArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { Die "не удалось создать .venv" }
    Ok ".venv создан"
} else {
    Ok ".venv уже есть"
}

& $venvPy -m pip install -q --upgrade pip | Out-Null
& $venvPy -m pip install -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { Die "не удалось поставить requirements.txt (пересоздай .venv)" }
Ok "зависимости пульта установлены"

Write-Host "=== 3. Адрес Moonraker ==="
$envFile = Join-Path $Root ".env.windows"
if ($Moon -ne "") {
    "JOG_MOON_URL=$Moon" | Set-Content -Encoding ASCII $envFile
    Ok "сохранён $Moon (в .env.windows)"
} elseif (Test-Path $envFile) {
    Ok "уже настроен: $(Get-Content $envFile)"
} else {
    Warn "адрес Moonraker не задан — по умолчанию http://127.0.0.1:7125 (только если стенд на этой же машине)"
}

Write-Host "=== 4. Проверка ==="
if (Test-Path (Join-Path $Root "config\printer.cfg")) { Ok "config\printer.cfg на месте" } else { Warn "нет config\printer.cfg" }
if ($Moon -ne "") {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 4 "$($Moon.TrimEnd('/'))/printer/info"
        $state = ($r.Content | ConvertFrom-Json).result.state
        Ok "Moonraker отвечает: $state"
    } catch {
        Warn "Moonraker по адресу $Moon не ответил — проверь сеть и что стенд запущен (2_pult_start.sh)"
    }
} else {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 4 "http://127.0.0.1:7125/printer/info"
        Ok "Moonraker локально: $((($r.Content | ConvertFrom-Json).result.state))"
    } catch {
        Warn "локальный Moonraker не отвечает — это нормально, если стенд на другой машине (укажи -Moon)"
    }
}

Write-Host ""
Write-Host "Готово. Запуск пульта:"
Write-Host "  .\scripts\start_pult_windows.ps1            # порт $Port, адрес из .env.windows"
Write-Host "  .\scripts\start_pult_windows.ps1 -Bind 0.0.0.0   # доступ с других машин"
Write-Host ""

if ($Start) {
    $startScript = Join-Path $Root "scripts\start_pult_windows.ps1"
    & powershell -ExecutionPolicy Bypass -File $startScript -Port $Port -Bind $Bind
}
