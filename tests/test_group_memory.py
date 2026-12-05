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
        'GROUP_MEMORY_BUSY_PAUSE_SECONDS': 0, 'GROUP_MEMORY_REST_SECONDS': 0,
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

    def recent(self, u, since, limit, offset=0):
        rows = sorted(self.items, key=lambda x: x['time'])          # 像微信库：从最新往前数 offset 条再取 limit 条
        end = len(rows) - offset
        rows = rows[max(0, end - limit):max(0, end)]
        return [x for x in rows if x['time'] > since]

    def summarize(self, system, user):
        self.calls.append(user)
        n = user.count('\n[2026')
        return ('# 客户档案：%s\n## 客户\n- ada：买奶粉\n## 进行中的事\n- 12-01 ada：问 a2 价格，等报价\n'
                '## 注意事项\n无\n（这次 %d 条）' % (GN, n))


def make(fake, tmp_path):
    return GM.GroupMemory(fake.recent, fake.summarize, root=str(tmp_path / 'mem'), clock=lambda: fake.now)


def backfill(mem, u=G):
    """补历史现在分页：一步读一页，读到头再拼起来（v2026.12.5.4）。"""
    mem.step()                  # 先走一步：配置页的「重新整理」请求在这一步才取走
    for _ in range(50):
        if mem._state[u].get('backfilled'):
            return
        mem.step()
    raise AssertionError('补历史没做完')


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
    backfill(mem)                                        # 补历史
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
    backfill(mem)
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
    backfill(mem)
    assert mem._state[G]['shadow'] is True
    assert mem.profile(GN).startswith('我手改的档案')       # 重新整理期间旧档案照用
    while mem.step():
        pass
    assert mem.profile(GN).startswith('# 客户档案')        # 整理完换上新档案
    assert not os.path.exists(os.path.join(GM.group_dir(GN, mem.root), GM.PROFILE_NEW))
    assert mem._state[G]['shadow'] is False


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


def test_quiet_group_forwards_without_reply_and_skips_trivial():
    from assistant.group import GroupDesk, trivial
    sent, fwd, timers = [], [], []

    class M:
        def send_text(self, who, text, at=None):
            sent.append((who, text, at))
            return True
    now = [T0]
    desk = GroupDesk(M(), clock=lambda: now[0], scheduler=lambda s, fn: timers.append(fn),
                     on_replied=lambda g, c, texts, first, reply, media=None: fwd.append((c, texts, reply)))
    settings._overrides['CUSTOMER_ACK_MODE'] = 'ai'
    desk.ack_writer = lambda ctx, new: 'AI 不该被调用'
    desk.on_message(GN, 'ada', '绵羊油发货了吗')
    now[0] += 40
    assert timers[-1]() == 'skip:quiet' and sent == []         # 不急：不出声、不问 AI
    assert fwd == [('ada', ['绵羊油发货了吗'], None)]            # 不出声也转给值班同事
    recheck = timers[-1]                                         # 10 分钟后再看一次
    desk.ack_writer = lambda ctx, new: '不回复'
    now[0] += 600
    assert recheck() == 'skip:ai' and len(fwd) == 1             # 再看时不再转
    desk.on_message(GN, 'ada', '好的谢谢')
    now[0] += 40
    timers[-1]()
    assert len(fwd) == 1                                         # 「好的谢谢」不转
    assert trivial(['嗯嗯', '[表情：OK]']) and not trivial(['好的，那明天发吧'])
    # 客户急了，AI 回了：不 @、去掉模型自己写的 @
    got = {}

    def writer(ctx, new):
        got['ctx'] = ctx
        return '@ada 我查下哈'
    desk.ack_writer = writer
    now[0] += 100
    desk.on_message(GN, 'ada', '人呢？？')
    now[0] += 40
    assert timers[-1]() == 'ai_reply' and sent[-1] == (GN, '我查下哈', None)
    assert any(c.startswith('【现在的情况】') and '看起来有点急' in c for c in got['ctx'])


def test_style_examples_skip_bot_lines(tmp_path):
    f = Fake()
    f.items = [it(1, 'ada', '奶粉到了吗', T0), it(2, '悉尼:喵喵生活管家', '明天到哈', T0 + 60),
               it(3, '', '我看下哈', T0 + 120, me=True), it(4, '', '收到，我帮您确认一下，稍等～', T0 + 180, me=True),
               it(5, '', '在的 等我下', T0 + 240, me=True)]
    mem = make(f, tmp_path)
    mem.record_bot_send(GN, '在的 等我下')                         # 机器人发过的
    scan(mem, T0 + 240)
    backfill(mem)
    rec = open(os.path.join(GM.group_dir(GN, mem.root), '聊天记录', '2026-12.md'), encoding='utf-8').read()
    assert '我方（自动回复）：在的 等我下' in rec
    assert mem.style_examples(GN) == ['明天到哈', '我看下哈']      # 客服腔、自动回复都不当例子


def test_model_client_slots(monkeypatch):
    from assistant import integration
    chat = object()
    factory = lambda: (chat, 'chat-model')
    assert integration.model_client('ack', factory) == (chat, 'chat-model')
    settings._overrides['CUSTOMER_ACK_MODEL'] = 'qwen3-8b'
    assert integration.model_client('ack', factory) == (chat, 'qwen3-8b')   # 只换模型名
    settings._overrides['GROUP_MEMORY_BASE_URL'] = 'http://192.168.1.10:8080/v1/chat/completions'
    settings._overrides['GROUP_MEMORY_MODEL'] = 'qwen3-8b'
    client, model = integration.model_client('memory', factory)
    assert client is not chat and model == 'qwen3-8b'
    assert str(client.base_url).rstrip('/') == 'http://192.168.1.10:8080/v1'
    assert integration.no_think_suffix('Qwen3-8B') and not integration.no_think_suffix('deepseek-chat')


def test_clean_drops_stale_items_staff_customers_and_dups():
    prof = ('# 客户档案：群\n## 负责的同事\n主客服（员工）、悉尼:喵喵生活管家（员工）、记得\n\n## 客户\n'
            '- 记得：买奶粉，电话 145\n- 悉尼：喵喵生活管家（员工）：买奶粉\n- 我方：报价\n'
            '- 张三：问价，主客服（员工）已回\n\n## 进行中的事\n'
            '- 2026-11-09 记得：问单号，等确认\n- 11月30日 张三：问价，等报价\n- 12-04 记得：下单，等发货\n'
            '- 没写日期的事\n## 注意事项\n- 不用145\n- 不用145\n## 最近聊天要点\n- 11-09 聊过\n')
    now = time.mktime((2026, 12, 5, 15, 0, 0, 0, 0, -1))
    out = GM.clean(prof, now, ['悉尼:喵喵生活管家', '主客服'], open_days=14)
    assert '主客服（员工）、悉尼:喵喵生活管家（员工）\n' in out          # 客户「记得」从负责的同事里去掉
    assert '- 记得：买奶粉' in out and '- 张三：问价，主客服（员工）已回' in out
    assert '喵喵生活管家（员工）：买奶粉' not in out and '- 我方' not in out
    assert '2026-11-09' not in out                                        # 超过 14 天
    assert '11月30日 张三' in out and '12-04 记得' in out and '没写日期的事' in out
    assert out.count('不用145') == 1
    assert '- 11-09 聊过' in out                                          # 别的段不按日期删
    only_old = GM.clean('## 进行中的事\n- 2026-09-01 甲：等确认\n## 注意事项\n无', now, (), open_days=14)
    assert '## 进行中的事\n无' in only_old
    assert GM.clean(prof, now, (), open_days=0).count('2026-11-09') == 1  # 0 = 不去旧事


def test_wxbot_db_replace_retry(tmp_path, monkeypatch):
    import sqlite3
    pytest.importorskip('wechatauto')
    import wxbot
    from wechatauto import db as wdb
    calls = []
    dst = tmp_path / 'message__message_0.db'
    sqlite3.connect(str(dst)).close()

    class FakeDB:
        workdir = str(tmp_path)

    def boom(self, rel):
        calls.append(rel)
        raise PermissionError(5, '拒绝访问')

    boom._wb_retry = False
    monkeypatch.setattr(wdb.WeChatDB, '_open_unlocked', boom)
    monkeypatch.setattr(wxbot.time, 'sleep', lambda s: None)
    wxbot._install_db_replace_retry()
    conn = wdb.WeChatDB._open_unlocked(FakeDB(), 'message__message_0.db')
    assert len(calls) == 2 and conn is not None                           # 重试一次，再用旧副本
    conn.close()
    os.remove(dst)
    with pytest.raises(PermissionError):                                  # 没有旧副本就照样报错
        wdb.WeChatDB._open_unlocked(FakeDB(), 'message__message_0.db')

def test_full_backfill_pages_rebuild_keeps_old_profile(tmp_path, monkeypatch):
    """全量：BACKFILL_DAYS=0 读全部（分好几页、页之间去重、读的时候来的新消息不重复），
    「全部重新整理」时旧档案照用、整理完再换；有人说话时先不整理；地址只留最近 5 个。"""
    monkeypatch.setattr(GM, 'BACKFILL_PAGE', 7)
    settings.configure(overrides=dict(settings._overrides, GROUP_MEMORY_BACKFILL_DAYS=0))
    f = Fake()
    old = T0 - 400 * 86400                                 # 一年多以前
    f.items = [it(i, 'ada', '老话 %d' % i, old + i * 86400 * 20) for i in range(20)]
    mem = make(f, tmp_path)
    scan(mem, f.items[-1]['time'])
    mem.step()                                             # 第一页
    f.items.append(it(100, 'ada', '读的时候来的新话', T0 + 10))
    backfill(mem)
    d = GM.group_dir(GN, mem.root)
    q = open(os.path.join(d, GM.QUEUE), encoding='utf-8').read()
    assert q.count('老话') == 20 and '新话' not in q        # 全读到、不重复；新的留给 pull
    assert q.index('老话 0') < q.index('老话 19')           # 从旧到新
    assert not os.path.exists(os.path.join(d, GM.PAGES_DIR))
    while mem.step():
        pass
    assert '读的时候来的新话' in open(os.path.join(d, GM.QUEUE), encoding='utf-8').read() or \
        mem._state[G]['pending'] == 0
    GM.save_profile(mem.root, GN, '旧档案')
    GM.add_request(mem.root, 'rebuild', '*')
    backfill(mem)
    assert mem.profile(GN) == '旧档案'
    # 群里刚有人说话：先不整理
    settings.configure(overrides=dict(settings._overrides, GROUP_MEMORY_BUSY_PAUSE_SECONDS=60))
    mem._state[G]['seen'] = f.now - 5
    assert mem.step() is False and mem.profile(GN) == '旧档案'
    mem._state[G]['seen'] = f.now - 100
    while mem.step():
        pass
    assert mem.profile(GN).startswith('# 客户档案')
    st = GM.status(mem.root)[0]
    assert st['done_to'] and st['shadow'] is False


def test_cap_contacts_keeps_latest_five():
    line = '- ada：买奶粉，收货人/地址：A1、A2、A3、A4、A5、A6、A7，电话：1、2、3，偏好：直邮'
    assert GM.cap_contacts(line, 5) == '- ada：买奶粉，收货人/地址：A3、A4、A5、A6、A7，电话：1、2、3，偏好：直邮'
    assert GM.cap_contacts(line, 0) == line
    prof = '## 客户\n' + line + '\n## 进行中的事\n无'
    assert '地址：A3、' in GM.clean(prof, T0, (), open_days=14, max_contacts=5)
