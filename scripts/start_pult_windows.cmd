@echo off
REM Обёртка для Windows: запуск пульта наладки (8081).
REM   start_pult_windows.cmd
REM   start_pult_windows.cmd -Moon http://192.168.1.50:7125
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_pult_windows.ps1" %*
endlocal
