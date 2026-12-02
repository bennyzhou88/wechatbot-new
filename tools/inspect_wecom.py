# -*- coding: utf-8 -*-
"""企业微信探测脚本：只读，不点击、不输入、不切换会话。

用法（企业微信要已登录、主窗口别最小化）：
    python tools/inspect_wecom.py            # 控件树默认深 14 层
    python tools/inspect_wecom.py --depth 20

做的事：
  1. 列出企业微信（WXWork.exe）所有顶层窗口的类名、标题、大小；
  2. 挑出主窗口，把它的 UI 控件树写到 workspace/wecom_probe/tree_时间.txt；
  3. 在控件树里找疑似「会话列表」「消息列表」「输入框」的控件，打印摘要。

输出里会有客户名字和聊天内容，文件只留在本机 workspace/（不进 git）。
"""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    import psutil
    import uiautomation as auto
except ImportError as e:
    print('缺少依赖：%s。请先运行  pip install uiautomation psutil' % e)
    sys.exit(1)

from drivers.wecom_driver import (WECOM_PROCESS_NAMES, capture_window,  # noqa: E402
                                  describe, find_wecom_windows, pick_main_window)

MAX_NODES = 6000


def dump_tree(ctrl, depth_limit, out):
    """深度优先写控件树；返回 [(depth, control)] 供后面找关键控件。"""
    seen = []
    stack = [(ctrl, 0)]
    while stack and len(seen) < MAX_NODES:
        c, d = stack.pop()
        seen.append((d, c))
        out.write('  ' * d + describe(c) + '\n')
        if d >= depth_limit:
            continue
        try:
            children = c.GetChildren()
        except Exception as e:
            out.write('  ' * (d + 1) + '!! 读子控件失败: %s\n' % e)
            continue
        for ch in reversed(children):
            stack.append((ch, d + 1))
    if len(seen) >= MAX_NODES:
        out.write('... 控件太多，只写了前 %d 个\n' % MAX_NODES)
    return seen


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--depth', type=int, default=14)
    args = ap.parse_args()
    auto.SetGlobalSearchTimeout(2)

    pids = [p.pid for p in psutil.process_iter(['name'])
            if (p.info.get('name') or '') in WECOM_PROCESS_NAMES]
    print('企业微信进程: %s' % (pids or '没有找到（企业微信没开？）'))
    if not pids:
        return 1

    wins = find_wecom_windows()
    print('\n== 企业微信顶层窗口（共 %d 个）==' % len(wins))
    for w in wins:
        print('  ' + describe(w))

    main_win = pick_main_window(wins)
    if main_win is None:
        print('\n没找到主窗口。请把企业微信主界面打开（不要最小化到托盘）再运行。')
        return 1
    print('\n主窗口: ' + describe(main_win))

    out_dir = os.path.join(ROOT, 'workspace', 'wecom_probe')
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, 'tree_%s.txt' % time.strftime('%Y%m%d_%H%M%S'))
    t0 = time.time()
    with open(path, 'w', encoding='utf-8') as f:
        f.write('主窗口: %s\n\n' % describe(main_win))
        nodes = dump_tree(main_win, args.depth, f)
    print('控件树: %d 个控件，用时 %.1f 秒 → %s' % (len(nodes), time.time() - t0, path))

    print('\n== 疑似关键控件 ==')
    types = {}
    for d, c in nodes:
        t = c.ControlTypeName
        types[t] = types.get(t, 0) + 1
        if t in ('ListControl', 'EditControl', 'DocumentControl', 'PaneControl') and d <= 10:
            try:
                n = len(c.GetChildren()) if t in ('ListControl', 'DocumentControl') else ''
            except Exception:
                n = '?'
            if t != 'PaneControl' or c.Name:
                print('  深度%-2d %s %s' % (d, describe(c), ('子控件 %s 个' % n) if n != '' else ''))
    print('\n控件类型统计: ' + ', '.join('%s=%d' % kv for kv in sorted(types.items(), key=lambda x: -x[1])))
    if len(nodes) < 30:
        print('\n⚠ 控件很少：企业微信的聊天界面是自绘的，UI 自动化读不到会话和消息。')

    # 子窗口（Qt / CEF 等）
    try:
        import win32gui
        kids = []
        win32gui.EnumChildWindows(main_win.NativeWindowHandle,
                                  lambda h, _: kids.append(h) or True, None)
        print('\n== 子窗口（%d 个）==' % len(kids))
        for h in kids[:30]:
            print('  %s %r' % (win32gui.GetClassName(h), win32gui.GetWindowText(h)[:30]))
    except Exception as e:
        print('读子窗口失败: %s' % e)

    # 后台截图：截图 + 文字识别是读自绘界面的备选办法
    img = capture_window(main_win.NativeWindowHandle)
    if img is None:
        print('\n后台截图失败（窗口最小化了？）')
    else:
        shot = path.replace('tree_', 'shot_').replace('.txt', '.png')
        img.save(shot)
        print('\n后台截图 %dx%d → %s' % (img.width, img.height, shot))
    return 0


if __name__ == '__main__':
    sys.exit(main())
