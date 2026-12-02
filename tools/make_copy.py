# -*- coding: utf-8 -*-
"""创建 / 更新「第二套微信小秘」（电脑上开两个个人微信，各由一套程序管）。

在机器人电脑上，主程序文件夹里运行：
    python tools/make_copy.py                      # 副本放在旁边的「<主程序文件夹名>-2」
    python tools/make_copy.py "D:\\另一个文件夹"      # 指定副本位置
    python tools/make_copy.py --port 5002          # 第一次创建时指定副本的配置页端口

第一次：复制程序，副本的 config.py 端口自动 +1、微信号清空。
以后主程序更新了，再运行一次同样的命令：只更新副本的程序代码，
副本的 config.py、客服记录、日志、记忆都不动（更新前请先关掉副本）。
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from program_copy import make_or_update  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description='创建/更新第二套微信小秘')
    ap.add_argument('target', nargs='?', help='副本文件夹（默认：主程序旁边的「文件夹名-2」）')
    ap.add_argument('--port', type=int, help='第一次创建时副本配置页用的端口（默认主程序端口 +1）')
    args = ap.parse_args()
    target = args.target or (ROOT.rstrip('\\/') + '-2')
    try:
        r = make_or_update(ROOT, target, args.port)
    except Exception as e:
        print('失败：%s' % e)
        return 1
    print('%s副本：%s' % ('已创建' if r['creating'] else '已更新', r['dst']))
    print('  复制/更新了 %d 个文件；副本配置页端口 %s' % (r['copied'], r['port']))
    if r['busy']:
        print('  ⚠ 有 %d 个文件正在被占用、没更新（副本是不是还开着？关掉后再运行一次）：' % len(r['busy']))
        for p in r['busy'][:5]:
            print('    ' + p)
    if r['creating']:
        print('\n接下来：')
        print('  1. 双击副本文件夹里的 Run.exe，打开它的配置页（http://localhost:%s/）' % r['port'])
        print('  2. 左侧「微信账号」→「识别电脑上正在运行的微信」→ 选这套要管的号')
        print('  3. 检查「用户列表」、领导、值班同事——这些是从主程序复制来的，改成第二个号的人')
        print('  4. 主程序的配置页也要在「微信账号」里选好它自己的号')
        print('  5. 两套都启动，看各自的黑色窗口标题「微信小秘 - 昵称」是不是对的')
    return 0


if __name__ == '__main__':
    sys.exit(main())
