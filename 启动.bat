@echo off
rem WeChat assistant launcher. Keep this file ASCII only: cmd misreads Chinese text in .bat files.
rem The real work (installing dependencies, Chinese messages) is in tools\launch.py.
setlocal
cd /d "%~dp0"

set "PY=python"
python --version >nul 2>&1
if errorlevel 1 set "PY=py -3"
%PY% --version >nul 2>&1
if errorlevel 1 (
    echo Python was not found.
    echo Please install Python 3.13 from https://www.python.org/downloads/
    echo and tick "Add Python to PATH" during setup, then double-click this file again.
    pause
    exit /b 1
)

%PY% tools\launch.py
if errorlevel 1 pause