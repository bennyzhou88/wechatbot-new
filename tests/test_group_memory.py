# -*- coding: utf-8 -*-
"""客户群记忆：补历史、追加、分段整理、档案用在代答和转发里。用假微信、假模型。"""
import os
import sys
import time
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assistant import settings  # noqa: E402
from assistant import group_memory as GM  # noqa: E402

G = '123@chatroom'
GN = '喵249白金客户群'
T0 = time.mktime((2026, 12, 1, 10, 0, 0, 0, 0, -1))


@pytest.fixture(autouse=True)
def _cfg(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'config', types.ModuleType('config'))
    settings.configure(overrides={
        'ASSISTANT_ENABLE': True, 'GROUP_MEMORY_ENABLE': True, 'GROUP_REPLY_PREFIXES': ['喵249'],
        'GROUP_STAFF_LIST': ['悉尼:喵喵生活管家'], 'LEADER_LIST': [], 'DUTY_COLLEAGUE_OPTIONS': [],
        'CUSTOMER_FORWARD_TARGET': '美杜莎Heidi', 'GROUP_MEMORY_CHUNK_CHARS': 1000,
        'GROUP_MEMORY_MIN_NEW': 2, 'GROUP_MEMORY_QUIET_MINUTES': 10,
        'ASSISTANT_WORK_DIR': str(tmp_path / 'ws')})
    yield
    settings.configure()


def it(lid, sender, text, t, kind='text', me=False):
    return {'local_id': lid, 'sender': sender, 'text': text, 'kind': kind, 'time': t, 'self': me,
            'file_name': '', 'url': ''}


class Fake:
    def __init__(self):
        self.items = []
        self.calls = []
        self.now = T0 + 86400

    def recent(self, u, since, limit):
        return [x for x in self.items if x['time'] > since][-limit:]

    def summarize(self, system, user):
        self.calls.append(user)
        n = user.count('\n[2026')
        return ('# 客户档案：%s\n## 客户\n- ada：买奶粉\n## 进行中的事\n- 12-01 ada：问 a2 价格，等报价\n'
                '## 注意事项\n无\n（这次 %d 条）' % (GN, n))


def make(fake, tmp_path):
    return GM.GroupMemory(fake.recent, fake.summarize, root=str(tmp_path / 'mem'), clock=lambda: fake.now)


def scan(mem, last):
    mem.scan([{'username': G, 'last_time': last}, {'username': '9@chatroom', 'last_time': last}],
             lambda u: GN if u == G else '别的群')


def test_backfill_then_summarize_in_chunks(tmp_path):
    f = Fake()
    f.items = [it(i, 'ada' if i % 2 else '悉尼:喵喵生活管家', '第 %d 句话' % i + '字' * 60, T0 + i * 60)
               for i in range(40)]
    f.items.append(it(99, '', '你好，在的', T0 + 3000, me=True))
    mem = make(f, tmp_path)
    scan(mem, T0 + 3000)
    assert list(mem._state) == [G]                       # 别的群不管
    mem.step()                                           # 补历史
    d = GM.group_dir(GN, mem.root)
    rec = open(os.path.join(d, '聊天记录', '2026-12.md'), encoding='utf-8').read()
    assert '（员工）' in rec and 'ada：第 1 句话' in rec
    assert '我方：你好，在的' in rec                     # 没给 is_bot_text 时自己的话也记
    while mem.step():
        pass
    assert len(f.calls) >= 3                             # 1000 字一段，分好几段滚动整理
    assert '（还没有，这是第一次整理）' in f.calls[0] and '【现在的档案】\n# 客户档案' in f.calls[1]
    prof = mem.profile(GN)
    assert '最后更新：' in prof
    assert mem.open_items(GN) == ['- 12-01 ada：问 a2 价格，等报价']
    assert mem._state[G]['pending'] == 0


def test_pull_appends_and_waits_for_quiet(tmp_path):
    f = Fake()
    f.items = [it(1, 'ada', '你好', T0)]
    mem = make(f, tmp_path)
    scan(mem, T0)
    while mem.step():
        pass
    n = len(f.calls)
    f.items += [it(2, 'ada', 'a2 三段多少钱', T0 + 100), it(3, 'ada', '要 6 罐', T0 + 100)]
    scan(mem, T0 + 100)
    mem.step()
    assert mem._state[G]['pending'] == 2
    assert len(f.calls) == n                             # 还没安静 10 分钟
    assert mem.recent_lines(GN, before=T0 + 200)[-1].endswith('ada：要 6 罐')
    f.now += 601
    mem.step()
    assert len(f.calls) == n + 1 and mem._state[G]['pending'] == 0
    scan(mem, T0 + 100)                                  # 没有新消息：不重复记
    mem.step()
    rec = open(os.path.join(GM.group_dir(GN, mem.root), '聊天记录', '2026-12.md'), encoding='utf-8').read()
    assert rec.count('要 6 罐') == 1


def test_model_error_retries_later(tmp_path):
    f = Fake()
    f.items = [it(1, 'ada', '你好', T0)]
    mem = make(f, tmp_path)

    def boom(s, u):
        raise RuntimeError('connection refused')
    mem.summarize = boom
    scan(mem, T0)
    mem.step()
    mem.step()
    assert 'connection refused' in mem._state[G]['error']
    assert mem.step() is False                           # 5 分钟内不再试
    assert GM.status(mem.root)[0]['error']


def test_requests_from_config_page(tmp_path):
    f = Fake()
    f.items = [it(1, 'ada', '你好', T0)]
    mem = make(f, tmp_path)
    scan(mem, T0)
    while mem.step():
        pass
    GM.save_profile(mem.root, GN, '我手改的档案\n## 进行中的事\n- 等发货')
    assert mem.open_items(GN) == ['- 等发货']
    with pytest.raises(ValueError):
        GM.save_profile(mem.root, '../../x', 'a')
    GM.add_request(mem.root, 'rebuild', GN)
    mem.step()
    assert mem.profile(GN) == ''                         # 重读历史时旧档案删掉
    while mem.step():
        pass
    assert mem.profile(GN).startswith('# 客户档案')        # 重新整理：档案重写


def test_tidy_merges_duplicate_customers():
    prof = ('# 客户档案：x\n## 客户\n- 张三：买奶粉，要发票\n- 李四：买裤子\n- 张三：买奶粉，地址杭州\n'
            '## 进行中的事\n- 张三：等发货')
    out = GM.tidy(prof)
    assert '- 张三：买奶粉，要发票，地址杭州' in out and out.count('张三：买') == 1
    assert '## 进行中的事\n- 张三：等发货' in out
    many = '## 客户\n' + '\n'.join('- 客%d：x' % i for i in range(30))
    assert GM.tidy(many, 25).count('- 客') == 25 and '- 客29：x' in GM.tidy(many, 25)


def test_open_items_parsing():
    prof = '# x\n## 进行中的事\n- a\n无关行\n## 注意事项\n- b'
    assert GM.open_items(prof) == ['- a', '- 无关行']
    assert GM.open_items('## 进行中的事\n- 无\n') == []


def test_group_desk_uses_profile(tmp_path):
    from assistant.group import GroupDesk
    f = Fake()
    f.items = [it(1, 'ada', '上次那罐奶粉', T0)]
    mem = make(f, tmp_path)
    scan(mem, T0)
    while mem.step():
        pass
    got = {}

    def writer(ctx, new):
        got['ctx'] = ctx
        return '好的，我帮您跟一下'

    class M:
        def send_text(self, *a, **k):
            return True
    desk = GroupDesk(M(), scheduler=lambda s, fn: None, clock=lambda: T0 + 500)
    desk.ack_writer = writer
    desk.memory = mem
    settings._overrides['CUSTOMER_ACK_MODE'] = 'ai'
    assert desk._ai_text(GN, ['在吗'], first=T0 + 400) == '好的，我帮您跟一下'
    assert got['ctx'][0].startswith('【这个群的客户档案') and 'ada：买奶粉' in got['ctx'][0]
    assert got['ctx'][1].endswith('ada：上次那罐奶粉')


def test_forward_group_adds_open_items(tmp_path):
    from assistant.customer import CustomerDesk

    class M:
        def __init__(self):
            self.sent = []

        def send_text(self, who, text, at=None):
            self.sent.append(text)
            return True

        def send_file(self, *a):
            return True
    f = Fake()
    f.items = [it(1, 'ada', '你好', T0)]
    mem = make(f, tmp_path)
    scan(mem, T0)
    while mem.step():
        pass
    m = M()
    desk = CustomerDesk(m, state_path=str(tmp_path / 'cs.json'))
    desk.memory = mem
    desk.forward_group(GN, 'ada', ['在吗'], T0)
    assert '进行中的事：\n- 12-01 ada：问 a2 价格，等报价\n——' in m.sent[0]
    desk.forward_group(GN, 'ada', ['还在吗'], T0)
    assert '进行中的事' not in m.sent[1]                 # 同一轮第二次不再附
