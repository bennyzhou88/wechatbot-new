# -*- coding: utf-8 -*-
"""导入本目录即运行「启动.bat」（Windows 启动脚本：需要时装依赖、打开配置网页）。

用绝对路径调用，不依赖调用者的当前工作目录；非 Windows 或文件不存在时安静跳过，
不影响正常 `import`。（以前是原作者的 Run.exe，里面是加密过的同类脚本，v2026.12.4.11 换掉。）
"""
import os
import subprocess
import sys

_BAT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "启动.bat")

# 跑单元测试时 pytest 会导入本目录，此时不能启动（否则测试会卡住，还会真的拉起配置页）
_UNDER_PYTEST = "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ

if sys.platform == "win32" and os.path.exists(_BAT) and not _UNDER_PYTEST:
    subprocess.call(["cmd", "/c", _BAT], cwd=os.path.dirname(_BAT))
