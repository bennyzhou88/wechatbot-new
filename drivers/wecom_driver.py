# -*- coding: utf-8 -*-
"""企业微信驱动（骨架）：不注入、不 Hook，只读界面、模拟键鼠。

2026-12-02 在企业微信 5.0.13 上探测的结论（tools/inspect_wecom.py）：
  * 主窗口类名 WeWorkWindow，消息界面是自绘的。UI 自动化（UIA）只看得到标题栏和阴影
    两个空控件，MSAA 也只有系统菜单、滚动条，会话列表、消息、输入框都读不到。
  * 子窗口里的 Qt（邮件模块）和 CEF（文档/网页）不是聊天界面。
  * PrintWindow 能在窗口被挡住时截到完整画面；Windows 自带 OCR 0.5 秒能读出文字，但中文错字多。
所以读消息只能走「截图 + 识别」或「读本地数据库」，还没定。会话列表、消息解析、发送都没实现。
"""
import ctypes
import logging

from .base import WECOM, ChatDriver

log = logging.getLogger('drivers')

WECOM_PROCESS_NAMES = ('WXWork.exe',)


def _auto():
    import uiautomation as auto   # 只在 Windows 上用到，延迟导入，测试里不需要
    return auto


def _wecom_pids():
    import psutil
    return {p.pid for p in psutil.process_iter(['name'])
            if (p.info.get('name') or '') in WECOM_PROCESS_NAMES}


def describe(c):
    """一个控件的一行摘要：类型、类名、名字、AutomationId、位置大小。"""
    try:
        r = c.BoundingRectangle
        rect = '(%d,%d %dx%d)' % (r.left, r.top, r.width(), r.height())
    except Exception:
        rect = '(?)'
    name = (c.Name or '').replace('\n', '⏎')
    if len(name) > 60:
        name = name[:60] + '…'
    aid = c.AutomationId or ''
    return '%s cls=%r name=%r%s %s' % (c.ControlTypeName, c.ClassName, name,
                                       (' aid=%r' % aid) if aid else '', rect)


def find_wecom_windows():
    """企业微信进程的所有顶层窗口。"""
    auto = _auto()
    pids = _wecom_pids()
    if not pids:
        return []
    return [w for w in auto.GetRootControl().GetChildren() if w.ProcessId in pids]


def pick_main_window(wins):
    """主窗口：优先类名 WeWorkWindow；否则取标题「企业微信」里面积最大、看得见的那个。"""
    def area(w):
        try:
            r = w.BoundingRectangle
            return max(0, r.width()) * max(0, r.height())
        except Exception:
            return 0
    for w in wins:
        if w.ClassName == 'WeWorkWindow':
            return w
    cands = [w for w in wins if '企业微信' in (w.Name or '') and area(w) > 0]
    cands = cands or [w for w in wins if area(w) > 200 * 200]
    return max(cands, key=area) if cands else None


def capture_window(hwnd):
    """后台截图（窗口被别的窗口挡住也行，最小化不行），返回 PIL.Image；失败返回 None。"""
    import win32gui
    import win32ui
    from PIL import Image
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        return None
    hdc = win32gui.GetWindowDC(hwnd)
    src = win32ui.CreateDCFromHandle(hdc)
    mem = src.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    try:
        bmp.CreateCompatibleBitmap(src, w, h)
        mem.SelectObject(bmp)
        # 2 = PW_RENDERFULLCONTENT：自绘/硬件加速的窗口也能截到
        if not ctypes.windll.user32.PrintWindow(hwnd, mem.GetSafeHdc(), 2):
            return None
        info = bmp.GetInfo()
        return Image.frombuffer('RGB', (info['bmWidth'], info['bmHeight']),
                                bmp.GetBitmapBits(True), 'raw', 'BGRX', 0, 1)
    finally:
        win32gui.DeleteObject(bmp.GetHandle())
        mem.DeleteDC()
        src.DeleteDC()
        win32gui.ReleaseDC(hwnd, hdc)


class WecomDriver(ChatDriver):
    platform = WECOM

    def __init__(self):
        self.main = None

    def bind(self):
        """找到企业微信主窗口。找不到返回 False。"""
        self.main = pick_main_window(find_wecom_windows())
        if self.main is None:
            log.warning('[企微] 没找到企业微信主窗口（没登录，或最小化到托盘了）')
            return False
        log.info('[企微] 主窗口：%s', describe(self.main))
        return True

    def screenshot(self):
        """主窗口的后台截图（PIL.Image）；没绑定或截不到返回 None。"""
        if self.main is None and not self.bind():
            return None
        return capture_window(self.main.NativeWindowHandle)

    # 以下等读取方案定下来再实现
    def start(self, on_message):
        raise NotImplementedError('企业微信收消息还没实现：聊天界面是自绘的，UI 自动化读不到')

    def send_text(self, chat_name, text, at=None):
        raise NotImplementedError('企业微信发消息还没实现')

    def send_file(self, chat_name, path):
        raise NotImplementedError('企业微信发文件还没实现')
