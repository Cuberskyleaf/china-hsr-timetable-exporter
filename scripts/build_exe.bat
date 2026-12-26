@echo off
cd /d "%~dp0.."
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  高铁班次数据采集 - exe 打包（图形界面版，首次约 3-5 分钟�?echo ============================================
python -X utf8 -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "高铁班次采集" ^
  --collect-all rich ^
  railspider\gui.py
if errorlevel 1 (
  echo.
  echo 打包失败，请查看上方错误信息
  pause
  exit /b 1
)
echo.
echo 打包完成：dist\高铁班次采集.exe（图形界面版�?echo 双击运行即可；采集、断点续爬与导出逻辑与命令行版完全一�?echo 命令行版仍可用：高铁数据采集.bat（python railspider/cli.py�?echo �?exe 放到任意目录双击运行即可，数据库和导出文件夹会生成在 exe 旁边
pause