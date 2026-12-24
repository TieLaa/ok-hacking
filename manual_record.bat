@echo off
rem Launch the standalone manual-record floating tool (kept ASCII: cmd reads CP936).
setlocal
set "ROOT=%~dp0"
start "" "%ROOT%.venv\Scripts\pythonw.exe" -X utf8 "%ROOT%tools\manual_record.py"
endlocal
