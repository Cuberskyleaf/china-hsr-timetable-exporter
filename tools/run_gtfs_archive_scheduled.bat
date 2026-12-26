@echo off
chcp 65001 >nul
cd /d "%~dp0\.."
set "LOGDIR=reports\gtfs_tracking\archive"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"
echo [%date% %time%] Starting scheduled GTFS archive >> "%LOGDIR%\scheduler.log"
if exist ".venv-crtds\Scripts\python.exe" (
    ".venv-crtds\Scripts\python.exe" -X utf8 tools\gtfs_archiver.py --limit 1 >> "%LOGDIR%\scheduler.log" 2>&1
) else (
    python -X utf8 tools\gtfs_archiver.py --limit 1 >> "%LOGDIR%\scheduler.log" 2>&1
)
echo [%date% %time%] Finished exit=%errorlevel% >> "%LOGDIR%\scheduler.log"
exit /b %errorlevel%
