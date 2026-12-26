@echo off
cd /d "%~dp0.."
cd /d "%~dp0"
".venv-crtds\Scripts\python.exe" -X utf8 tools\rail_export.py %*
pause
