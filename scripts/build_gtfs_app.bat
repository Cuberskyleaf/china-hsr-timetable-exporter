@echo off
cd /d "%~dp0.."
chcp 65001 >nul
".venv-crtds\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed --name "高铁班次导出软件" --paths "tools" --paths "src" --add-data "tools\bundled_assets\prior_candidates.json;tools\bundled_assets" --add-data "tools\bundled_assets\station_map_archive.json;tools\bundled_assets" --add-data "tools\bundled_assets\admin2025.txt;tools\bundled_assets" --add-data "tools\bundled_assets\station.js;tools\bundled_assets" --add-data "tools\bundled_assets\LICENSE;tools\bundled_assets" --add-data "configs\round3_real.yaml;configs" --collect-all crtds --collect-all duckdb --collect-all pyarrow --hidden-import xlsxwriter --hidden-import openpyxl --hidden-import gtfs_archiver --hidden-import gtfs_mapping --hidden-import rail_export --hidden-import station_export --hidden-import build_hsr_db tools\rail_gui.py
if errorlevel 1 exit /b 1
echo [OK] Build succeeded: dist\高铁班次导出软件.exe
