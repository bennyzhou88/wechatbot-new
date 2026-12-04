# -*- coding: utf-8 -*-
"""「启动.bat」调用的启动器：需要时装依赖，然后打开配置网页。

中文提示都放在这里，不写在 .bat 里：cmd 读含中文的批处理时，UTF-8（chcp 65001）会错位，
把半截注释当命令执行（2026-12-04 机器人电脑实测），GBK 在开了「UTF-8 全球语言支持」的电脑上
又是乱码；Python 用的是 Unicode 控制台接口，两种电脑都正常。
"""
import ctypes
import filecmp
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQ = os.path.join(ROOT, 'requirements.txt')
STAMP = os.path.join(ROOT, 'workspace', 'requirements.installed.txt')
MIRRORS = ['--index-url', 'https://mirrors.aliyun.com/pypi/simple/',
           '--extra-index-url', 'https://pypi.tuna.tsinghua.edu.cn/simple',
           '--trusted-host', 'mirrors.aliyun.com', '--trusted-host', 'pypi.tuna.tsinghua.edu.cn']


def _title(text):
    try:
        ctypes.windll.kernel32.SetConsoleTitleW(text)
    except Exception:
        pass


def deps_changed():
    """requirements.txt 和上次装好时的副本不一样（或第一次运行）。"""
    try:
        return not (os.path.exists(STAMP) and filecmp.cmp(REQ, STAMP, shallow=False))
    except OSError:
        return True


def install_deps():
    print('正在安装/更新依赖，第一次可能要几分钟……', flush=True)
    code = subprocess.call([sys.executable, '-m', 'pip', 'install', '-r', REQ] + MIRRORS, cwd=ROOT)
    if code != 0:
        print('\n依赖安装失败。请检查网络后重新双击「启动.bat」；不要用管理员身份运行。', flush=True)
        return False
    os.makedirs(os.path.dirname(STAMP), exist_ok=True)
    shutil.copyfile(REQ, STAMP)
    return True


def main():
    _title('微信小秘')
    os.chdir(ROOT)
    print('使用 Python %d.%d.%d' % sys.version_info[:3], flush=True)
    if deps_changed() and not install_deps():
        return 1
    print('正在打开配置网页……', flush=True)
    code = subprocess.call([sys.executable, os.path.join(ROOT, 'config_editor.py')], cwd=ROOT)
    if code != 0:
        print('\n配置网页异常退出，上面是出错信息。', flush=True)
    return code


if __name__ == '__main__':
    sys.exit(main())
