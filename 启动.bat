@echo off
chcp 65001 >nul
setlocal
title 微信小秘
cd /d "%~dp0"

rem ---- 微信小秘启动脚本（可以用记事本打开查看）----
rem 1. 找 Python（需要 3.13 或 3.14）
rem 2. requirements.txt 有变化时才装依赖（第一次运行、或更新代码后依赖变了）
rem 3. 打开配置网页（config_editor.py）

set "PY=python"
%PY% --version >nul 2>&1
if errorlevel 1 (
    set "PY=py -3"
    py -3 --version >nul 2>&1
    if errorlevel 1 (
        echo 没找到 Python。请到 https://www.python.org/downloads/ 安装 Python 3.13，
        echo 安装时勾选 "Add Python to PATH"，装好后重新双击本文件。
        pause
        exit /b 1
    )
)
for /f "tokens=*" %%v in ('%PY% --version 2^>^&1') do echo 使用 %%v

if not exist workspace mkdir workspace
fc /b requirements.txt workspace\requirements.installed.txt >nul 2>&1
if errorlevel 1 (
    echo 正在安装/更新依赖，第一次可能要几分钟……
    %PY% -m pip install -r requirements.txt --index-url https://mirrors.aliyun.com/pypi/simple/ --extra-index-url https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host mirrors.aliyun.com --trusted-host pypi.tuna.tsinghua.edu.cn
    if errorlevel 1 (
        echo.
        echo 依赖安装失败。请检查网络后重新双击本文件；不要用管理员身份运行。
        pause
        exit /b 1
    )
    copy /y requirements.txt workspace\requirements.installed.txt >nul
)

echo 正在打开配置网页……
%PY% config_editor.py
if errorlevel 1 (
    echo.
    echo 配置网页异常退出，上面是出错信息。
    pause
)
