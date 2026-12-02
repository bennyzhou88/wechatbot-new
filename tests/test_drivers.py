# -*- coding: utf-8 -*-
"""drivers/ 的单元测试：不需要真的开微信/企业微信。"""
import threading
import time
import types

import pytest

from drivers import base
from drivers.base import WECHAT, UnifiedMessage, ui_operation
from drivers.wechat_driver import WeChatDriver, to_unified
from drivers.wecom_driver import pick_main_window


def test_ui_operation_is_exclusive_across_threads():
    order = []

    def worker(tag):
        with ui_operation(tag):
            order.append(tag + '-in')
            time.sleep(0.05)
            order.append(tag + '-out')

    ts = [threading.Thread(target=worker, args=(t,)) for t in ('a', 'b', 'c')]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    # 每个 in 后面紧跟着自己的 out，没有交叉
    for i in range(0, len(order), 2):
        assert order[i].split('-')[0] == order[i + 1].split('-')[0]


def test_ui_operation_reentrant_and_timeout():
    with ui_operation('外层'):
        with ui_operation('内层'):   # 同一线程套着拿不会卡死
            pass

    got = threading.Event()
    release = threading.Event()

    def holder():
        with ui_operation('占着'):
            got.set()
            release.wait(2)

    t = threading.Thread(target=holder)
    t.start()
    got.wait(2)
    with pytest.raises(TimeoutError):
        with ui_operation('等不到', timeout=0.1):
            pass
    release.set()
    t.join()
    assert base.UI_LOCK.acquire(timeout=1)
    base.UI_LOCK.release()


def test_to_unified_from_wxmessage():
    msg = types.SimpleNamespace(type='image', attr='self', sender='我', content='[图片]')
    u = to_unified(msg, '张三')
    assert isinstance(u, UnifiedMessage)
    assert (u.platform, u.chat_name, u.msg_type, u.is_self) == (WECHAT, '张三', 'image', True)


def test_wechat_driver_send_passes_at():
    calls = []
    wx = types.SimpleNamespace(SendMsg=lambda **kw: calls.append(kw))
    d = WeChatDriver(wx)
    assert d.send_text('群A', '你好', at='李四')
    assert d.send_text('张三', '在的')
    assert calls == [{'msg': '你好', 'who': '群A', 'at': '李四'}, {'msg': '在的', 'who': '张三'}]


class _Rect:
    def __init__(self, w, h):
        self.left, self.top, self._w, self._h = 0, 0, w, h

    def width(self):
        return self._w

    def height(self):
        return self._h


def _win(cls, name, w, h):
    return types.SimpleNamespace(ClassName=cls, Name=name, BoundingRectangle=_Rect(w, h))


def test_pick_main_window():
    preview = _win('FileSecurityPreviewWindow', '预览', 0, 0)
    main = _win('WeWorkWindow', '企业微信', 986, 650)
    assert pick_main_window([preview, main]) is main
    other = _win('Something', '企业微信', 800, 600)
    assert pick_main_window([preview, other]) is other
    assert pick_main_window([preview]) is None
