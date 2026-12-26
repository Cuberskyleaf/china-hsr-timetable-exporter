@echo off
chcp 65001 >nul
cd /d "%~dp0\.."
if exist ".venv-crtds\Scripts\python.exe" (
    ".venv-crtds\Scripts\python.exe" -X utf8 tools\gtfs_archiver.py --limit 1
) else (
    python -X utf8 tools\gtfs_archiver.py --limit 1
)
if errorlevel 1 (
    echo [ERROR] GTFS 归档失败，请检查网络或输出日志。
    pause
    exit /b 1
)
echo [OK] 最新 GTFS 归档与质检索引已更新。
pause
