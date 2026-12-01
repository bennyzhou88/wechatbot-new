@echo off
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo [!] Python not found. Please install Python 3.12 and tick "Add python.exe to PATH".
  pause
  exit /b 1
)
python "%~dp0tools\update.py" %*
echo.
pause
