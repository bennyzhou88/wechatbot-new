# -*- coding: utf-8 -*-
"""企业微信驱动：截图 + 本地 OCR 读界面，拟人化键鼠收发。不注入、不 Hook。

为什么不用 UI 自动化：2026-12-02 在企业微信 5.0.13 上探测（tools/inspect_wecom.py），
聊天界面是自绘的，UIA/MSAA 都读不到会话、消息和输入框。

工作方式：
  1. 不缓存窗口句柄：每次操作前重新枚举 WXWork.exe 的可见 WeWorkWindow，取面积最大的，
     以它当前的 GetWindowRect 为坐标基准（多屏、改窗口大小、DPI 缩放都没关系）。
  2. 所有区域按窗口宽高比例裁剪（drivers/wecom_vision.py，workspace/wecom_layout.json 可校准）。
  3. 轮询：先用像素颜色找未读红点（几毫秒），红点有变化才 OCR 会话列表；只处理群名前缀匹配的群。
     点进去后先 OCR 标题确认进对了群，再读消息。当前打开的群画面有变化才 OCR 聊天区。
  4. 发送：拿全局界面锁 → 激活窗口 → 确认标题 → 点输入框 → 剪贴板粘贴 → OCR 校验输入框 → 回车。
"""
import ctypes
import difflib
import hashlib
import logging
import os
import threading
import time
from dataclasses import dataclass

from . import wecom_vision as vision
from .base import WECOM, ChatDriver, UnifiedMessage, ui_operation

log = logging.getLogger('drivers')

WECOM_PROCESS_NAMES = ('WXWork.exe',)
MAIN_CLASS = 'WeWorkWindow'
_ECHO_SECONDS = 300


# ============================================================ 窗口
_dpi_done = False


def _ensure_dpi_aware():
    """让坐标都是物理像素（截图、点击、GetWindowRect 一致）。已设置过时调用会失败，忽略。"""
    global _dpi_done
    if _dpi_done:
        return
    _dpi_done = True
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def _wecom_pids():
    import psutil
    return {p.pid for p in psutil.process_iter(['name'])
            if (p.info.get('name') or '') in WECOM_PROCESS_NAMES}


def find_main_hwnd():
    """现找现用：WXWork.exe 的可见主窗口里面积最大的那个；没有返回 None。"""
    import win32gui
    import win32process
    _ensure_dpi_aware()
    pids = _wecom_pids()
    if not pids:
        return None
    found = []

    def cb(h, _):
        try:
            if not win32gui.IsWindowVisible(h) or win32gui.GetClassName(h) != MAIN_CLASS:
                return True
            if win32process.GetWindowThreadProcessId(h)[1] not in pids:
                return True
            l, t, r, b = win32gui.GetWindowRect(h)
            area = (r - l) * (b - t) if not win32gui.IsIconic(h) else 1
            found.append((area, h))
        except Exception:
            pass
        return True
    win32gui.EnumWindows(cb, None)
    return max(found)[1] if found else None


def capture_window(hwnd):
    """后台截图（窗口被别的窗口挡住也行，最小化不行），返回 PIL.Image；失败返回 None。"""
    import win32gui
    import win32ui
    from PIL import Image
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0 or win32gui.IsIconic(hwnd):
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


# ---- 探测脚本用（UI 自动化看控件树）
def _auto():
    import uiautomation as auto
    return auto


def describe(c):
    """一个 UIA 控件的一行摘要。"""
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
    """企业微信进程的所有顶层窗口（UIA 控件）。"""
    auto = _auto()
    pids = _wecom_pids()
    if not pids:
        return []
    return [w for w in auto.GetRootControl().GetChildren() if w.ProcessId in pids]


def pick_main_window(wins):
    """UIA 控件列表里的主窗口：优先类名 WeWorkWindow；否则取标题含「企业微信」、面积最大的。"""
    def area(w):
        try:
            r = w.BoundingRectangle
            return max(0, r.width()) * max(0, r.height())
        except Exception:
            return 0
    for w in wins:
        if w.ClassName == MAIN_CLASS:
            return w
    cands = [w for w in wins if '企业微信' in (w.Name or '') and area(w) > 0]
    cands = cands or [w for w in wins if area(w) > 200 * 200]
    return max(cands, key=area) if cands else None


# ============================================================ 一次截图
@dataclass
class Snap:
    hwnd: int
    rect: tuple            # 窗口在屏幕上的 (左, 上, 右, 下)
    img: object            # numpy RGB
    layout: dict

    @property
    def size(self):
        return self.img.shape[1], self.img.shape[0]

    def box(self, name):
        w, h = self.size
        return vision.roi_px(self.layout, name, w, h)

    def to_screen(self, box):
        l, t = self.rect[0], self.rect[1]
        return (box[0] + l, box[1] + t, box[2] + l, box[3] + t)


def _area_signature(img, box):
    a = vision.crop(img, box)[::6, ::6, :3]
    return hashlib.md5(((a.sum(axis=2) // 3) >> 4).astype('uint8').tobytes()).hexdigest()


def is_echo(sent_text, seen_text):
    """OCR 读回来的自己的消息，和机器人刚发的那句是不是同一句（容忍识别误差）。"""
    a, b = vision.norm_text(sent_text), vision.norm_text(seen_text)
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.6


# ============================================================ 驱动
class WecomDriver(ChatDriver):
    platform = WECOM

    def __init__(self, ocr=None, layout_path=None, prefixes=None, enabled=None,
                 poll_seconds=None, real_at=None):
        self.ocr = ocr or vision.LocalOcr()
        self.layout_path = layout_path or vision.LAYOUT_FILE
        self.prefixes = prefixes or (lambda: [])
        self.enabled = enabled or (lambda: True)
        self.poll_seconds = poll_seconds or (lambda: 3.0)
        self.real_at = real_at or (lambda: False)
        self._layout, self._layout_mtime = None, None
        self._seen = {}                 # 群名 -> 上次读到的消息 key 列表
        self._area_sig = None
        self._badge_sig = None
        self._rows, self._rows_at = [], 0.0
        self._sent = []                 # [(时间, 群, 文字)]，认出自己发的消息回流
        self._stop = threading.Event()
        self._thread = None
        self._warned_at = 0.0

    # ------------------------------------------------------------ 基础
    def layout(self):
        """比例配置；workspace/wecom_layout.json 改了会自动重新读，不用重启。"""
        try:
            mtime = os.path.getmtime(self.layout_path)
        except OSError:
            mtime = None
        if self._layout is None or mtime != self._layout_mtime:
            self._layout = vision.load_layout(self.layout_path)
            self._layout_mtime = mtime
        return self._layout

    def snapshot(self):
        """现找窗口、现截图。找不到窗口或截不到返回 None。"""
        import numpy as np
        import win32gui
        hwnd = find_main_hwnd()
        if not hwnd:
            self._warn('没找到企业微信主窗口（没登录，或关到托盘了）')
            return None
        if win32gui.IsIconic(hwnd):
            with ui_operation('企微还原窗口'):
                win32gui.ShowWindow(hwnd, 4)        # SW_SHOWNOACTIVATE：还原但不抢焦点
            time.sleep(0.5)
        img = capture_window(hwnd)
        if img is None:
            self._warn('企业微信窗口截图失败')
            return None
        return Snap(hwnd, win32gui.GetWindowRect(hwnd), np.array(img), self.layout())

    def _warn(self, text):
        if time.time() - self._warned_at > 600:
            self._warned_at = time.time()
            log.warning('[企微] %s', text)

    def _ocr_box(self, snap, name):
        box = snap.box(name)
        return box, self.ocr.read(vision.crop(snap.img, box), box[0], box[1])

    def read_sessions(self, snap, badges=None):
        if badges is None:
            badges = vision.find_badges(snap.img, snap.box('badge_zone'))
        _box, lines = self._ocr_box(snap, 'session_text')
        return vision.parse_sessions(lines, snap.box('session_list'), badges)

    def read_title(self, snap):
        _box, lines = self._ocr_box(snap, 'chat_title')
        if not lines:
            return ''
        return vision.norm_text(max(lines, key=lambda l: l.h).text)

    def read_chat(self, snap, chat_name=''):
        box, lines = self._ocr_box(snap, 'chat_area')
        return vision.parse_messages(lines, snap.img, box, chat_name)

    # ------------------------------------------------------------ 切换会话
    def _verify_title(self, target, tries=3):
        for _ in range(tries):
            snap = self.snapshot()
            if snap and vision.title_matches(self.read_title(snap), target):
                return snap
            time.sleep(0.4)
        return None

    def open_chat(self, name, row=None):
        """切到某个会话，并用标题 OCR 确认切对了。成功返回 Snap，失败 None。"""
        from . import human
        with ui_operation('企微打开会话'):
            snap = self.snapshot()
            if snap is None:
                return None
            if vision.title_matches(self.read_title(snap), name):
                return snap
            human.activate(snap.hwnd)
            if row is not None:
                human.click_box(snap.to_screen(row.click_box))
                human.pause(0.6, 0.15, 0.3)
                ok = self._verify_title(name)
                if ok:
                    return ok
                log.warning('[企微] 点了会话「%s」但标题对不上，改用搜索', name)
            # 用搜索框找
            snap = self.snapshot() or snap
            human.click_box(snap.to_screen(snap.box('search_box')))
            human.pause(0.4, 0.1, 0.2)
            human.set_clipboard_text(name)
            human.paste()
            human.pause(1.2, 0.2, 0.8)
            human.press(human.VK_RETURN)
            human.pause(0.8, 0.15, 0.5)
            ok = self._verify_title(name)
            if not ok:
                human.press(0x1B)          # Esc 关掉搜索
                log.warning('[企微] 找不到会话「%s」', name)
            return ok

    # ------------------------------------------------------------ 发送
    def _input_has(self, snap, text):
        _box, lines = self._ocr_box(snap, 'input_box')
        seen = vision.norm_text(''.join(l.text for l in lines)).replace(' ', '')
        want = vision.norm_text(text).replace(' ', '')[:12]
        if not want:
            return True
        if not seen:
            return False
        if want[:6] in seen:
            return True
        return difflib.SequenceMatcher(None, want, seen[:len(want) + 6]).ratio() >= 0.5

    def send_text(self, chat_name, text, at=None):
        """发一条文字。at = 要 @ 的群成员（群里显示的名字）。成功返回 True。"""
        from . import human
        text = (text or '').strip()
        if not text:
            return False
        with ui_operation('企微发消息'):
            snap = self.open_chat(chat_name)
            if snap is None:
                return False
            human.activate(snap.hwnd)
            human.click_box(snap.to_screen(snap.box('input_box')))
            human.pause(0.3, 0.08, 0.15)
            body = text
            if at:
                base = at.split('@')[0].strip() or at
                if self.real_at():
                    human.type_char('@')
                    human.pause(0.5, 0.1, 0.3)
                    human.set_clipboard_text(base)
                    human.paste()
                    human.pause(0.9, 0.15, 0.6)
                    human.press(human.VK_RETURN)       # 选中成员列表里的第一个
                    human.pause(0.3, 0.08, 0.15)
                else:
                    body = f'@{base} {text}'
            human.set_clipboard_text(body)
            human.paste()
            human.pause(0.45, 0.1, 0.25)
            check = self.snapshot()
            if check is None or not self._input_has(check, text):
                log.warning('[企微] 输入框里没看到要发的字，取消发送（%s）', chat_name)
                human.hotkey(human.VK_CONTROL, human.VK_A)
                human.press(human.VK_BACK)
                return False
            human.press(human.VK_RETURN)
            self._sent.append((time.time(), vision._strip_title(chat_name), body))
            log.info('[企微] 已发到「%s」：%s', chat_name, body[:80])
            human.pause(0.4, 0.1, 0.2)
            return True

    def send_file(self, chat_name, path):
        from . import human
        path = os.path.abspath(path)
        if not os.path.exists(path):
            log.error('[企微] 文件不存在：%s', path)
            return False
        with ui_operation('企微发文件'):
            snap = self.open_chat(chat_name)
            if snap is None:
                return False
            human.activate(snap.hwnd)
            human.click_box(snap.to_screen(snap.box('input_box')))
            human.pause(0.3, 0.08, 0.15)
            human.set_clipboard_files([path])
            human.paste()
            human.pause(1.0, 0.2, 0.6)
            human.press(human.VK_RETURN)
            log.info('[企微] 已发文件到「%s」：%s', chat_name, path)
            human.pause(0.8, 0.15, 0.5)
            return True

    def get_history(self, chat_name, limit=50):
        """当前打开的就是这个会话时，返回屏幕上能看到的聊天记录；否则空（不为了读记录去切会话）。"""
        snap = self.snapshot()
        if snap is None or not vision.title_matches(self.read_title(snap), chat_name):
            return ''
        msgs = self.read_chat(snap, chat_name)[-limit:]
        return '\n'.join(f'{m.when + " " if m.when else ""}{m.sender}：{m.text}' for m in msgs)

    # ------------------------------------------------------------ 收消息
    def _is_echo(self, group, text):
        now = time.time()
        self._sent = [s for s in self._sent if now - s[0] < _ECHO_SECONDS]
        return any(g == group and is_echo(t, text) for _ts, g, t in self._sent)

    def _emit_new(self, group, msgs, on_message, from_badge):
        prev = self._seen.get(group)
        keys = [m.key() for m in msgs]
        if prev is None and not from_badge:
            self._seen[group] = keys[-80:]          # 第一次看到这个群：只记基线
            return []
        new = vision.new_messages(prev, msgs)
        self._seen[group] = keys[-80:]
        out = []
        for m in new:
            if m.is_self and self._is_echo(group, m.text):
                continue
            u = UnifiedMessage(platform=WECOM, chat_id=group, chat_name=group, sender=m.sender,
                               content=m.text, msg_type='image' if m.text == '[图片]' else 'text',
                               is_group=True, is_external=m.sender.endswith('@微信'),
                               is_self=m.is_self, ts=time.time(), raw=m)
            out.append(u)
            try:
                on_message(u)
            except Exception:
                log.exception('[企微] 处理消息出错')
        return out

    def poll_once(self, on_message):
        """轮询一次。返回这次发现的新消息列表。"""
        snap = self.snapshot()
        if snap is None:
            return []
        prefixes = self.prefixes()
        out = []
        badges = vision.find_badges(snap.img, snap.box('badge_zone'))
        sig = tuple(int(y) // 8 for _x, y in badges)
        if badges and (sig != self._badge_sig or time.time() - self._rows_at > 20):
            self._rows, self._rows_at = self.read_sessions(snap, badges), time.time()
        self._badge_sig = sig
        targets = [r for r in self._rows if r.unread and vision.name_matches_prefix(r.name, prefixes)] if badges else []
        for r in targets[:3]:
            opened = self.open_chat(r.name, row=r)
            if opened is None:
                continue
            title = vision._strip_title(self.read_title(opened)) or r.name
            out += self._emit_new(title, self.read_chat(opened, title), on_message, from_badge=True)
            self._area_sig = _area_signature(opened.img, opened.box('chat_area'))
            self._rows_at = 0                       # 红点变了，下次重新认会话列表
        if targets:
            snap = self.snapshot() or snap
        # 当前打开的群：画面有变化才 OCR
        sig = _area_signature(snap.img, snap.box('chat_area'))
        if sig != self._area_sig:
            self._area_sig = sig
            title = vision._strip_title(self.read_title(snap))
            if title and vision.name_matches_prefix(title, prefixes):
                out += self._emit_new(title, self.read_chat(snap, title), on_message, from_badge=False)
        return out

    def start(self, on_message):
        if self._thread and self._thread.is_alive():
            return

        def loop():
            import random
            log.info('[企微] 开始轮询企业微信')
            while not self._stop.is_set():
                if self.enabled():
                    try:
                        self.poll_once(on_message)
                    except Exception:
                        log.exception('[企微] 轮询出错')
                self._stop.wait(max(1.0, float(self.poll_seconds())) * random.uniform(0.8, 1.25))
        self._stop.clear()
        self._thread = threading.Thread(target=loop, name='wecom-poll', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
