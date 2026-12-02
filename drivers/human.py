# -*- coding: utf-8 -*-
"""拟人化键鼠操作 + 剪贴板。调用方要先拿 drivers.base.ui_operation() 锁。

  * 鼠标走一条带轻微弧度和抖动的平滑轨迹，不瞬移；
  * 点击落点在目标框里随机（偏中间的高斯分布），不每次点正中心；
  * 动作之间的停顿是高斯分布的随机数；
  * 文字和文件一律「写剪贴板 → Ctrl+V」，特殊字符、表情都不会打错。
"""
import ctypes
import math
import random
import struct
import time
from ctypes import wintypes

user32 = ctypes.windll.user32 if hasattr(ctypes, 'windll') else None

VK_CONTROL, VK_MENU, VK_RETURN, VK_V, VK_A, VK_BACK = 0x11, 0x12, 0x0D, 0x56, 0x41, 0x08
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0002, 0x0004
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
INPUT_KEYBOARD = 1


def pause(mean=0.35, sd=0.1, lo=0.05):
    """高斯随机停顿（秒）。"""
    time.sleep(max(lo, random.gauss(mean, sd)))


def pick_point(box, rng=random):
    """在框 (x0, y0, x1, y1) 里随机取一个点：偏向中间，但不落在正中心，也不贴边。"""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    hw, hh = (x1 - x0) / 2, (y1 - y0) / 2
    x = cx + max(-0.7, min(0.7, rng.gauss(0, 0.3))) * hw
    y = cy + max(-0.6, min(0.6, rng.gauss(0, 0.25))) * hh
    return int(round(x)), int(round(y))


def path(start, end, rng=random):
    """鼠标轨迹：二次贝塞尔曲线 + 缓入缓出 + 1 像素左右的抖动。"""
    (sx, sy), (ex, ey) = start, end
    dist = math.hypot(ex - sx, ey - sy)
    steps = max(8, min(40, int(dist / 25) + rng.randint(6, 12)))
    # 控制点偏离直线，形成弧线
    mx, my = (sx + ex) / 2, (sy + ey) / 2
    off = rng.uniform(-0.15, 0.15) * dist
    if dist:
        mx += -(ey - sy) / dist * off
        my += (ex - sx) / dist * off
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)                       # 缓入缓出
        x = (1 - t) ** 2 * sx + 2 * (1 - t) * t * mx + t ** 2 * ex
        y = (1 - t) ** 2 * sy + 2 * (1 - t) * t * my + t ** 2 * ey
        if i < steps:
            x += rng.uniform(-1.2, 1.2)
            y += rng.uniform(-1.2, 1.2)
        pts.append((int(round(x)), int(round(y))))
    pts[-1] = (int(ex), int(ey))
    return pts


def cursor_pos():
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def move_to(x, y):
    for px, py in path(cursor_pos(), (x, y)):
        user32.SetCursorPos(px, py)
        time.sleep(random.uniform(0.006, 0.018))


def click_box(box):
    """移到框里的随机点并左键单击。box 是屏幕坐标。"""
    x, y = pick_point(box)
    move_to(x, y)
    pause(0.12, 0.05, 0.04)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(max(0.03, random.gauss(0.08, 0.025)))
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    return x, y


# ------------------------------------------------------------------ 键盘
def _key(vk, up=False):
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP if up else 0, 0)


def press(vk):
    _key(vk)
    time.sleep(max(0.02, random.gauss(0.06, 0.02)))
    _key(vk, up=True)


def hotkey(mod, vk):
    _key(mod)
    time.sleep(max(0.02, random.gauss(0.05, 0.015)))
    press(vk)
    time.sleep(max(0.02, random.gauss(0.05, 0.015)))
    _key(mod, up=True)


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wintypes.WORD), ('wScan', wintypes.WORD), ('dwFlags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [('ki', _KEYBDINPUT), ('pad', ctypes.c_byte * 32)]
    _anonymous_ = ('u',)
    _fields_ = [('type', wintypes.DWORD), ('u', _U)]


def type_char(ch):
    """打一个字符（按 Unicode 发，和输入法、键盘布局无关）。用来打「@」触发群成员选择。"""
    for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
        inp = _INPUT(type=INPUT_KEYBOARD)
        inp.ki = _KEYBDINPUT(0, ord(ch), flags, 0, 0)
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        time.sleep(0.03)


# ------------------------------------------------------------------ 剪贴板
def _open_clipboard():
    import win32clipboard
    for _ in range(20):
        try:
            win32clipboard.OpenClipboard()
            return win32clipboard
        except Exception:
            time.sleep(0.05)
    raise RuntimeError('剪贴板被别的程序占着')


def set_clipboard_text(text):
    cb = _open_clipboard()
    try:
        cb.EmptyClipboard()
        cb.SetClipboardData(cb.CF_UNICODETEXT, text)
    finally:
        cb.CloseClipboard()


def dropfiles_bytes(paths):
    """CF_HDROP 数据：DROPFILES 头 + UTF-16 文件名列表（双 \\0 结尾）。"""
    header = struct.pack('IiiII', 20, 0, 0, 0, 1)      # pFiles=20, pt=(0,0), fNC=0, fWide=1
    body = ''.join(p + '\0' for p in paths) + '\0'
    return header + body.encode('utf-16-le')


def set_clipboard_files(paths):
    cb = _open_clipboard()
    try:
        cb.EmptyClipboard()
        cb.SetClipboardData(cb.CF_HDROP, dropfiles_bytes(paths))
    finally:
        cb.CloseClipboard()


def paste():
    hotkey(VK_CONTROL, VK_V)


# ------------------------------------------------------------------ 窗口
def activate(hwnd):
    """把窗口拉到前台（最小化的先还原）。Windows 限制后台程序抢焦点，先按一下 Alt 绕过。"""
    import win32con
    import win32gui
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        pause(0.5, 0.1, 0.3)
    if win32gui.GetForegroundWindow() != hwnd:
        press(VK_MENU)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        pause(0.35, 0.08, 0.2)
    return win32gui.GetForegroundWindow() == hwnd
