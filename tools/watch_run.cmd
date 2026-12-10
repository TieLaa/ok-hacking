@echo off
rem Double-click to open a terminal window running the pause monitor.
rem Pass --demo to preview the output style; any other args go to watch_run.py.
cd /d "%~dp0.."
title ok-hacking pause monitor
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" tools\watch_run.py %*
echo.
pause
