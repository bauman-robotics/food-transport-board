@echo off
REM Обёртка для Windows: подготовка окружения пульта (обходит ExecutionPolicy).
REM   setup_windows.cmd
REM   setup_windows.cmd -Moon http://192.168.1.50:7125 -Start
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_windows.ps1" %*
endlocal
