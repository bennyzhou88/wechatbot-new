# -*- coding: utf-8 -*-
"""企业微信：看图解析（假 OCR 结果、合成截图）和助理桥接（假驱动），不需要真的开企业微信。"""
import json
import random
import sys
import types

import pytest

np = pytest.importorskip("numpy")   # 企业微信依赖单独安装（requirements-wecom.txt）

from assistant import settings
from assistant import wecom as W
from drivers import human
from drivers import wecom_vision as V
from drivers.base import UnifiedMessage
from drivers.wecom_driver import is_echo


@pytest.fixture(autouse=True)
def _cfg(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'config', types.ModuleType('config'))
    settings.configure(overrides={
        'ASSISTANT_ENABLE': True,
        'LEADER_LIST': ['王总'],
        'WECOM_GROUP_PREFIXES': ['EWE'],
        'WECOM_STAFF_LIST': ['小李'],
        'CUSTOMER_FORWARD_TARGET': '美杜莎Heidi',
        'CUSTOMER_ACK_MESSAGES': ['收到，马上帮您看'],
        'CUSTOMER_ACK_MODE': 'fixed',
        'ASSISTANT_WORK_DIR': str(tmp_path / 'ws'),
    })
    yield
    settings.configure()


def L(text, x0, y0, x1=None, y1=None):
    return V.Line(text, x0, y0, x1 if x1 is not None else x0 + 12 * len(text), y1 if y1 is not None else y0 + 16)


# ------------------------------------------------------------------ 分区比例
def test_roi_scales_with_window(tmp_path):
    lay = V.load_layout(str(tmp_path / 'none.json'))
    a = V.roi_px(lay, 'chat_area', 986, 650)
    b = V.roi_px(lay, 'chat_area', 1972, 1300)          # 200% 缩放 / 大一倍的窗口
    assert all(abs(2 * p - q) <= 1 for p, q in zip(a, b))


def test_layout_file_overrides_and_rejects_bad_values(tmp_path):
    p = tmp_path / 'lay.json'
    p.write_text(json.dumps({'rois': {'chat_area': [0.3, 0.1, 0.9, 0.7],
                                      'input_box': [0.9, 0.1, 0.2, 0.5],      # 左 > 右，无效
                                      'unknown': [0, 0, 1, 1]}}), encoding='utf-8')
    lay = V.load_layout(str(p))
    assert lay['chat_area'] == [0.3, 0.1, 0.9, 0.7]
    assert lay['input_box'] == V.DEFAULT_LAYOUT['input_box']
    assert 'unknown' not in lay
    V.save_layout(lay, str(tmp_path / 'out.json'))
    assert V.load_layout(str(tmp_path / 'out.json')) == lay


# ------------------------------------------------------------------ 红点
def test_find_badges_only_in_zone():
    img = np.full((650, 986, 3), 245, dtype=np.uint8)
    img[120:136, 105:121] = (250, 80, 80)        # 会话头像角标
    img[300:310, 108:118] = (245, 60, 60)        # 免打扰小红点
    img[125:140, 28:44] = (250, 80, 80)          # 左侧导航栏的角标：不在红点区，不算
    img[400:420, 600:620] = (250, 80, 80)        # 聊天区里的红色图片：不在红点区
    lay = V.load_layout('nope.json')
    got = V.find_badges(img, V.roi_px(lay, 'badge_zone', 986, 650))
    assert [(round(x), round(y)) for x, y in got] == [(112, 128), (112, 304)]


# ------------------------------------------------------------------ 会话列表
def test_parse_sessions_rows_and_unread():
    lines = [L('Ozzder数字助理BOT', 127, 77), L('我是WorkBuddy', 126, 98), L('11/23', 265, 98),
             L('EWE上海客户群', 126, 140), L('[图片]', 127, 161), L('14:13', 269, 162),
             L('行业资讯', 125, 202), L('[58条]青眼', 127, 223)]
    rows = V.parse_sessions(lines, (61, 65, 318, 650), badges=[(114, 138)])
    assert [r.name for r in rows] == ['Ozzder数字助理BOT', 'EWE上海客户群', '行业资讯']
    assert [r.unread for r in rows] == [False, True, False]
    assert rows[1].preview == '[图片]'
    assert rows[0].bottom <= rows[1].top + 1


def test_title_and_prefix_matching():
    assert V.title_matches('EWE上海客户群(23)', 'EWE上海客户群')
    assert V.title_matches('EWE上海客户群-澳洲专线', 'EWE上海客户群...')       # 列表里名字被截断
    assert not V.title_matches('EWE北京', 'EWE上海客户群')
    assert not V.title_matches('', 'EWE')
    assert V.name_matches_prefix('EWE 上海', ['EWE'])
    assert not V.name_matches_prefix('行业资讯', ['EWE'])
    assert V.norm_text('欧 兹 德 商贸') == '欧兹德商贸'


# ------------------------------------------------------------------ 聊天内容
def _chat_img(lines_ink):
    img = np.full((650, 986, 3), 245, dtype=np.uint8)
    for l, ink in lines_ink:
        img[int(l.y0) + 4:int(l.y0) + 10, int(l.x0) + 2:int(l.x0) + 30] = ink
    return img


def test_parse_messages_senders_self_time_and_watermark():
    box = (321, 80, 981, 495)
    spec = [
        (L('14:02', 636, 90), 170),                          # 居中时间
        (L('张三@微信', 380, 110), 150),                     # 灰色名字
        (L('你好，请问这个', 392, 130), 20),
        (L('多少钱', 392, 147), 20),                         # 同一个气泡的第二行
        (L('Benny@欧兹德3065', 700, 200), 235),              # 水印
        (L('收到，马上帮您看', 820, 240, 960, 256), 20),     # 右边：自己
        (L('小李@欧兹德', 380, 280), 150),
        (L('我来回答', 392, 300), 20),
        (L('图片里的字', 440, 330), 120),                    # 明显缩进：图片内容
        (L('图片第二行', 440, 346), 120),
    ]
    img = _chat_img(spec)
    msgs = V.parse_messages([l for l, _ in spec], img, box, 'EWE群')
    got = [(m.sender, m.text, m.is_self) for m in msgs]
    assert got == [('张三@微信', '你好，请问这个多少钱', False),
                   ('我', '收到，马上帮您看', True),
                   ('小李@欧兹德', '我来回答', False),
                   ('小李@欧兹德', '[图片]', False)]
    assert msgs[0].when == '14:02'


def test_new_messages_diff():
    M = V.ChatMsg
    old = [M('a', '1'), M('b', '2'), M('a', '3')]
    now = [M('b', '2'), M('a', '3'), M('c', '4'), M('a', '5')]       # 往上滚了一条，新来两条
    assert [m.text for m in V.new_messages([m.key() for m in old], now)] == ['4', '5']
    assert V.new_messages([m.key() for m in now], now) == []
    # 第一次看这个群（因为红点点进来）：只要最后一条自己的消息之后别人说的
    first = [M('a', '1'), M('我', '好的', True), M('c', '在吗'), M('c', '急')]
    assert [m.text for m in V.new_messages(None, first)] == ['在吗', '急']


def test_echo_tolerates_ocr_errors():
    assert is_echo('@张三 收到，马上帮您看', '@张三收到，马上帮您看')
    assert is_echo('收到，马上帮您看一下哈', '收到，马上帮您着一下哈')
    assert not is_echo('收到，马上帮您看', '价格是 300 元')


# ------------------------------------------------------------------ 拟人化
def test_click_point_random_but_inside_box():
    rng = random.Random(1)
    pts = {human.pick_point((100, 200, 300, 260), rng) for _ in range(200)}
    assert len(pts) > 50                                   # 不每次点同一个点
    assert all(100 < x < 300 and 200 < y < 260 for x, y in pts)
    assert (200, 230) not in pts or len(pts) > 1


def test_mouse_path_smooth_and_ends_on_target():
    pts = human.path((0, 0), (500, 300), random.Random(2))
    assert pts[-1] == (500, 300)
    assert len(pts) >= 8
    assert max(abs(b[0] - a[0]) for a, b in zip(pts, pts[1:])) < 200


def test_dropfiles_bytes():
    data = human.dropfiles_bytes([r'C:\a\订单.xlsx'])
    assert data[:4] == (20).to_bytes(4, 'little')
    assert data[20:].decode('utf-16-le') == 'C:\\a\\订单.xlsx\0\0'


# ------------------------------------------------------------------ 助理桥接
def test_classify_sender():
    assert W.classify_sender('张三@微信') == W.CUSTOMER
    assert W.classify_sender('王总@微信') == W.LEADER          # 领导用个人微信在群里
    assert W.classify_sender('赵六@欧兹德') == W.STAFF         # @公司名 = 内部员工
    assert W.classify_sender('小李') == W.STAFF                # 员工名单
    assert W.classify_sender('美杜莎Heidi') == W.STAFF         # 值班同事
    assert W.classify_sender('无后缀客户') == W.CUSTOMER


class FakeDriver:
    def __init__(self):
        self.sent = []

    def send_text(self, who, text, at=None):
        self.sent.append((who, text, at))
        return True

    def send_file(self, who, path):
        self.sent.append((who, 'FILE:' + path, None))
        return True

    def get_history(self, who, limit=50):
        return ''


class FakePersonal(FakeDriver):
    pass


def _bridge():
    timers = []
    d, p = FakeDriver(), FakePersonal()
    b = W.WecomBridge(d, personal_messenger=p, scheduler=lambda delay, fn: timers.append(fn))
    b.group.rng = random.Random(0)
    return b, d, p, timers


def U(sender, text, group='EWE上海客户群', is_self=False):
    return UnifiedMessage(platform='wecom', chat_id=group, chat_name=group, sender=sender,
                          content=text, is_group=True, is_self=is_self)


def test_bridge_customer_timeout_replies_with_at_and_forwards_to_personal_wechat():
    b, d, p, timers = _bridge()
    assert b.on_message(U('张三@微信', '这个多少钱')) == W.CUSTOMER
    assert len(timers) == 1
    timers[0]()                                     # 30 秒到了，没有员工说话
    assert d.sent == [('EWE上海客户群', '收到，马上帮您看', '张三@微信')]
    assert len(p.sent) == 1 and p.sent[0][0] == '美杜莎Heidi'
    note = p.sent[0][1]
    assert '企微客户群：EWE上海客户群' in note and '张三@微信：这个多少钱' in note and 'SHA' in note


def test_bridge_staff_reply_cancels():
    b, d, p, timers = _bridge()
    b.on_message(U('张三@微信', '在吗'))
    assert b.on_message(U('赵六@欧兹德', '在的，您说')) == W.STAFF
    timers[0]()
    assert d.sent == [] and p.sent == []


def test_bridge_forward_inside_wecom_and_ignores_other_groups():
    settings.configure(overrides={**settings._overrides, 'WECOM_FORWARD_CHANNEL': 'wecom',
                                  'WECOM_FORWARD_TARGET': '客服值班群'})
    b, d, p, timers = _bridge()
    assert b.on_message(U('张三@微信', 'hi', group='行业资讯')) is None
    b.on_message(U('张三@微信', 'hi'))
    timers[0]()
    assert [s[0] for s in d.sent] == ['EWE上海客户群', '客服值班群'] and p.sent == []


def test_bridge_own_echo_is_not_staff():
    b, d, p, timers = _bridge()
    b.on_message(U('张三@微信', '在吗'))
    timers[0]()
    b.on_message(U('李四@微信', '我也问一下'))
    # 机器人自己刚发的那句被读回来，不算员工回复
    assert b.on_message(U('我', '收到，马上帮您看', is_self=True)) == 'self'
    timers[1]()
    assert sum(1 for s in d.sent if s[0] == 'EWE上海客户群') == 2


def test_bridge_leader_task_goes_to_agent_and_replies_in_group(monkeypatch):
    settings.configure(overrides={**settings._overrides, 'LEADER_MERGE_WAIT_SECONDS': 1})
    handled = []

    class FakeAgent:
        def __init__(self, m):
            self.m = m

        def handle(self, who, msgs):
            handled.append((who, msgs))
            self.m.send_file(who, 'C:/ws/订单.xlsx')

    b, d, p, timers = _bridge()
    b.agent_factory = FakeAgent
    started = []
    monkeypatch.setattr(W.threading, 'Timer', lambda wait, fn, args=(): types.SimpleNamespace(
        start=lambda: started.append((fn, args)), cancel=lambda: None, daemon=True))
    assert b.on_message(U('王总@微信', '把今天的订单整理成表')) == W.LEADER
    b.on_message(U('王总@微信', '用上次的模板'))
    fn, args = started[-1]
    fn(*args)
    assert handled == [('EWE上海客户群', ['把今天的订单整理成表', '用上次的模板'])]
    assert d.sent == [('EWE上海客户群', 'FILE:C:/ws/订单.xlsx', None)]
    assert timers == []                              # 领导说话不触发客户应答
