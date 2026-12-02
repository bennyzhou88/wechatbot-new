# -*- coding: utf-8 -*-
"""统一消息接口：个人微信、企业微信各写一个驱动，助理大脑（assistant/）只认这里的东西。

两个客户端开在同一台电脑上时，「激活窗口 → 写剪贴板 → 粘贴 → 回车」这几步会抢鼠标、
键盘和剪贴板。所有会动界面的操作都必须包在 ui_operation() 里，同一时刻只有一个在做。
"""
import contextlib
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

log = logging.getLogger('drivers')

WECHAT = 'wechat'   # 个人微信
WECOM = 'wecom'     # 企业微信

PLATFORM_LABEL = {WECHAT: '个微', WECOM: '企微'}

# 全局界面锁，两层：
#   1. UI_LOCK（RLock）：同一个程序里的多个线程排队；同一线程套着拿不会自己卡死。
#   2. UI_MUTEX（Windows 命名互斥量）：同一台电脑上的多套微信小秘（各管一个微信号）之间排队。
#      wechatauto 自己的 @uilock 也换成它（install_wechatauto_lock），库内部的界面操作同样排队。
UI_LOCK = threading.RLock()
_SLOW_WAIT = 5.0     # 排队超过这么多秒就记一条日志，方便查卡顿
UI_MUTEX_NAME = 'Local\\WechatBot_UI'


class NamedMutex:
    """跨进程互斥量（同一线程可重入）。不是 Windows / 没装 pywin32 时什么都不做。"""

    def __init__(self, name):
        self.name = name
        self._h = None
        self._ok = True

    def _handle(self):
        if self._h is None and self._ok:
            try:
                import win32event
                self._h = win32event.CreateMutex(None, False, self.name)
            except Exception:
                self._ok = False
        return self._h

    def acquire(self, block=True, timeout=None):
        h = self._handle()
        if h is None:
            return True
        import win32event
        ms = win32event.INFINITE if (block and timeout is None) else int(max(0.0, timeout or 0) * 1000)
        r = win32event.WaitForSingleObject(h, ms)
        if r == win32event.WAIT_ABANDONED:
            log.warning('[界面锁] 另一套程序拿着界面锁时退出了，接着用')
        return r in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)

    def release(self):
        h = self._handle()
        if h is not None:
            import win32event
            win32event.ReleaseMutex(h)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


UI_MUTEX = NamedMutex(UI_MUTEX_NAME)


def install_wechatauto_lock():
    """把 wechatauto 的 @uilock 进程锁换成跨程序的命名互斥量。"""
    try:
        from wechatauto.utils.lock import LockManager
    except Exception:
        return False
    LockManager.process_lock = UI_MUTEX
    return True


@contextlib.contextmanager
def ui_operation(what='', timeout=120.0):
    """独占鼠标/键盘/剪贴板。拿不到锁（超时）抛 TimeoutError，不会无限卡住。"""
    t0 = time.monotonic()
    if not UI_LOCK.acquire(timeout=timeout):
        raise TimeoutError('等界面锁超时（%s）' % what)
    left = max(0.0, timeout - (time.monotonic() - t0))
    if not UI_MUTEX.acquire(timeout=left):
        UI_LOCK.release()
        raise TimeoutError('等界面锁超时（%s，另一套程序一直在操作微信）' % what)
    waited = time.monotonic() - t0
    if waited > _SLOW_WAIT:
        log.info('[界面锁] %s 排队了 %.1f 秒', what, waited)
    try:
        yield
    finally:
        UI_MUTEX.release()
        UI_LOCK.release()


@dataclass
class UnifiedMessage:
    """两个平台通用的一条消息。"""
    platform: str                  # WECHAT / WECOM
    chat_id: str                   # 会话标识：个微是 wxid/@chatroom，企微暂用会话显示名
    chat_name: str                 # 会话显示名（发消息时用它找窗口）
    sender: str                    # 发送人显示名
    content: str = ''
    msg_type: str = 'text'         # text / image / voice / video / file / link / emoji / system
    is_group: bool = False
    is_external: bool = False      # 企微：外部联系人（名字后带「@微信」或「@公司名」）
    is_self: bool = False          # 这个账号自己发的
    file_path: Optional[str] = None
    ts: float = 0.0
    raw: Any = field(default=None, repr=False)   # 驱动自己的原始对象


class ChatDriver:
    """驱动要实现的接口。发送类方法内部自己拿 ui_operation 锁。"""

    platform = ''

    def start(self, on_message: Callable[[UnifiedMessage], None]):
        """开始收消息，每来一条调用 on_message。"""
        raise NotImplementedError

    def stop(self):
        pass

    def send_text(self, chat_name: str, text: str, at: Optional[str] = None) -> bool:
        raise NotImplementedError

    def send_file(self, chat_name: str, path: str) -> bool:
        raise NotImplementedError

    def get_history(self, chat_name: str, limit: int = 50) -> str:
        """最近的聊天记录，整理成文字。拿不到返回空字符串。"""
        return ''
